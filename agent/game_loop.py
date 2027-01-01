"""
游戏主循环 — 持续时钟 tick：决策 → 规划 → 带耗时执行 → 评估/重规划。
"""

from __future__ import annotations

import os
import threading
import time
import json
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from action_timing import get_action_duration, step_seconds
from agent_profile import AgentProfile
from goal_feasibility import assess_goal, goal_key, pick_best_feasible, sanitize_goal_target
from goal_planner import plan_for_goal, wait_plan
from registry import act

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

PlanStep = Tuple[str, List[str]]

HARD_INTERRUPT_HP = 20
DECISION_COOLDOWN = 5.0
REPLAN_BACKOFF = 3.0
LEADS_TRIED = 3  # 卡住时顺着线索最多试几条（去问谁、去看哪里）
WAKE_TRIGGER_PRIORITY = 0.7  # 等着的约定了结了：接着做那件事（不打断手上的事）
FALSE_STARTS = 3  # 同一个目标连着这么多回第一步就做不成：换别的，叫她重新想
WAIT_REMIND_AFTER = 300.0  # 等别人办的约定，等了这么久（仿真秒，一天）还没影就提醒她一次
STUCK_TRIGGER_PRIORITY = 0.6  # 新卡住的打算：下次决策时先想想（低于打断线，不打断手上的事）
EARN_JOBS_TRIED = 3  # 钱不够时最多试几件有偿委托（每件规划一次、算账，挑每步赚得最多的）
ENCOUNTER_REMIND_HOURS = 6.0  # 同一样东西 / 同一个人对同一件事：碰见一次后隔多久再算（她没接，别每拍都提）
ENCOUNTER_PRIORITY = 0.85  # 路过委托板上有人出钱求的东西：叫她想一想（打断手上的事）
# LLM 模式下闲置多久（游戏小时）没有任何触发，就主动想一次
IDLE_REDECIDE_HOURS = 2.0
# 决策阶段并行规划的 NPC 数（LLM 选目标 + PDDL 求解）；1 = 串行
PLAN_WORKERS = int(os.environ.get("AITOWN3_PLAN_WORKERS", "4"))
# 一拍最多等决策（PDDL / LLM）这么多真实秒；默认不等：决策在后台算，做完后的下一拍再收，别人照常行动
DECISION_WAIT_SEC = float(os.environ.get("AITOWN3_DECISION_WAIT", "0"))

def _enters_state(action_name: Any) -> bool:
    """这个动作做了会进入一个持续状态（内容包 actions/*.json 的 enter_state）。"""
    from registry import get_registry

    action = get_registry().get(str(action_name or ""))
    return bool(getattr(action, "enter_state", None))


PERSON_FLAGS_QUERY = """
MATCH (p:Person {name: $n})
RETURN coalesce(p.is_player, false) AS is_player,
       coalesce(p.role, '') AS role,
       coalesce(p.dead, false) AS dead, coalesce(p.hp, 0) AS hp,
       coalesce(p.brain, 'llm') AS brain
LIMIT 1
"""
# 物品被别人动过多久之内（模拟秒），自己因它失败算作「被抢」；同一冲突在此期间不重复记
CONFLICT_MEMORY = 30.0
# 客户端拿得到的最近对话条数
CONVERSATION_LIMIT = 12
# 每两个人之间留多少句聊天记录（聊天框往回翻看的就是这份）
CHAT_LOG_LINES = 300


def chat_key(a: str, b: str) -> str:
    return "|".join(sorted((str(a), str(b))))


# 被搭话的人：等对方走到身边的余量；对方手头有事时最多等多久（秒，模拟时间）
ENGAGE_MARGIN = 3.0
ENGAGE_WAIT = 20.0
# 和玩家聊天：NPC 站着等玩家回话（每说一句重新计时；玩家关掉对话框就放开）
PLAYER_REPLY_WAIT = 45.0
# NPC 和玩家聊着天时整个世界停表；玩家多少真实秒没再说话（走开了没关对话框）就不再停（0 = 不停表）
CHAT_PAUSE_SECONDS = float(os.environ.get("AITOWN3_CHAT_PAUSE_SECONDS", "60"))
# 对话台词在出发搭话时就丢到后台生成；走到了还没写好就站着等，最多等这么久（真实秒）再作罢
TALK_PREFETCH_TIMEOUT = float(os.environ.get("AITOWN3_TALK_PREFETCH_TIMEOUT", "60"))
TALK_PREFETCH_WORKERS = int(os.environ.get("AITOWN3_TALK_WORKERS", "4"))
# 等台词时每拍往后顺延的模拟秒
TALK_WAIT_STEP = 0.25
# 聊完之后要不要改主意：玩家说的话能打断计划（≥ INTERRUPT_PRIORITY），NPC 之间的闲聊等手上这步做完
TALK_PRIORITY = 0.55
PLAYER_TALK_PRIORITY = 0.85
# 决策时「刚才说过的话」看多久以内的（模拟秒；一天 = 300）
RECENT_TALK_WINDOW = 25.0
# 两种人：llm（用大模型想要做什么）/ routine（背景 NPC：只照日程行动，从不调用大模型做决策）
BRAINS = ("llm", "routine")
# 卡住：日程 / 店里要做的事连着做不成几次就挂委托、再多就临时请大模型想办法
REQUEST_AFTER = 2
# 模拟秒：失败过的目标过这么久（一个游戏小时）再拿出来试
RETRY_GOAL_AFTER = 12.5
# 大模型连着几回选了同一件办不成的事、情况又一点没变：先替她放下，过 DEAD_END_REST（模拟秒，四个游戏小时）再让她试；
# 隔了 DEAD_END_FORGET 才又失败一次的，重新数
DEAD_END_LIMIT = 3
DEAD_END_REST = 50.0
DEAD_END_FORGET = 100.0
# 光走路、什么也没办成（没做别的事、没跟人说话、没知道新东西）又回到同一个地方：第 PACING_LIMIT 回走到时告诉她白跑了，
# 这几个地方过 DEAD_END_REST 再说
PACING_LIMIT = 2
STUCK_LIMIT = 3
# 背景 NPC 临时用大模型想事情多久（模拟秒；两个游戏小时）
ESCALATE_FOR = 25.0


def _alike(world: Any) -> Dict[str, str]:
    """一模一样能互换的东西（agent/alike.py）；查不到就空着，照旧一件件写。"""
    try:
        from alike import interchangeable

        return interchangeable(world)
    except Exception:  # noqa: BLE001
        return {}


def normalize_brain(value: Any) -> str:
    text = str(value or "").strip().lower()
    return "routine" if text in ("routine", "npc", "rules", "rule") else "llm"


def reading_seconds(text: str) -> float:
    """读完一句台词要几秒（真实时间）；客户端 speech.rs 的 line_secs + 间隔与此一致。"""
    return min(6.0, max(2.0, 1.2 + len(text) * 0.055)) + 0.25


def _llm_configured() -> bool:
    try:
        from model_instances import is_primary_configured

        return is_primary_configured()
    except Exception:
        return False
# 规则模式下多久（仿真秒）看一次自己饿不饿
SURVIVAL_CHECK_INTERVAL = 2.0
# 某类吃喝规划不出来：这么久（仿真秒，一个游戏小时）内不再试；一次检查最多花这么多真实秒
SURVIVAL_RETRY_AFTER = 12.5
SURVIVAL_BUDGET_SEC = 1.5


@dataclass
class ActionResult:
    success: bool
    message: str
    agent_name: str
    action_type: str
    target: Optional[str] = None
    should_interrupt: bool = False
    interrupt_reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PendingAction:
    name: str
    args: List[str]
    started_at: float
    duration: float
    completes_at: float
    # 动作前要走的路（世界格子，含起点）；客户端照着它在 duration 内走完
    path: Optional[List[Tuple[int, int]]] = None
    travel: bool = False
    # 路上要走多久（模拟秒）；客户端按它匀速走，不按整个动作时长压缩
    walk_seconds: float = 0.0
    # 只是站着把话说完：到点就结束，不执行动作、不推进计划
    hold: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "args": list(self.args),
            "started_at": self.started_at,
            "duration": self.duration,
            "completes_at": self.completes_at,
            "path": [list(c) for c in self.path] if self.path else None,
            "walk_seconds": self.walk_seconds,
        }


@dataclass
class AgentState:
    agent: AgentProfile
    current_plan: Optional[List[PlanStep]] = None
    plan_index: int = 0
    last_action_result: Optional[ActionResult] = None
    last_goal: Optional[Dict[str, Any]] = None
    is_interrupted: bool = False
    interrupt_count: int = 0
    plan_engine: str = ""
    plan_outline: List[str] = field(default_factory=list)  # 计划只排到走到远处时：到了以后大致做什么
    plan_error: Optional[str] = None
    plan_from: Any = None  # (这份计划, 刚开始时目标成了没有, 各有几件)：半路上成了就不接着做；不存档
    # 持续时钟字段
    sim_busy_until: float = 0.0
    pending_action: Optional[PendingAction] = None
    replan_backoff_until: float = 0.0
    decision_cooldown_until: float = 0.0
    status: str = "idle"  # idle | acting | deciding | planning | failed
    tried_goal_keys: List[str] = field(default_factory=list)
    # 每个试过（失败）的目标是什么时候失败的：过了 RETRY_GOAL_AFTER 就可以再试
    tried_goal_at: Dict[str, float] = field(default_factory=dict)
    # 做到那一步断了的目标 → (断在什么上, 那时知道和拿着的 _what_i_have, 什么时候)：情况没变之前，清单上的这一件先不再试
    broke_on: Dict[str, Tuple[str, str, float]] = field(default_factory=dict)
    replan_reason: Optional[str] = None
    mission_complete: bool = False
    mission_complete_reason: str = ""
    # UI overlay 缓存
    decision_mode: Optional[str] = None
    decision_process: Optional[Dict[str, Any]] = None
    candidate_goals: List[Dict[str, Any]] = field(default_factory=list)
    decision_steps: List[Dict[str, Any]] = field(default_factory=list)
    # 日常日程 / 社交打断
    routine_slot_key: Optional[str] = None
    # 遇见人停下来聊时手上的计划 (剩下的步骤, 目标)：聊的时候说得出自己正要干什么（talk_tags.py）
    set_aside: Optional[Tuple[List[Any], Dict[str, Any]]] = None
    last_social_at: float = -1e9
    recent_talk_targets: List[str] = field(default_factory=list)
    made_deals: Dict[Tuple[str, str], str] = field(default_factory=dict)  # 计划里成交的：(对方, 目标) → 约定 id
    false_starts: int = 0  # 同一个目标连着几回一步都没走成就断了
    false_start_of: Any = None
    # 大模型选了却办不成的事：{_dead_end_key: {"n" 几回, "t" 最近一回, "sit" 当时的情况}}（_dead_end）
    dead_ends: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # 光走路白跑的：{"places": 大模型选着去的地方（按先后）, "sit" 当时知道什么, "t" 最近一回,
    # "rest" 告诉过她别再去的地方 → 什么时候说的}（_paced）
    pacing: Dict[str, Any] = field(default_factory=dict)
    left_alone: bool = False  # 这拍大模型选的是正放着的死路：不用，照没主意时那样随便找件事做
    waited_told: Dict[str, float] = field(default_factory=dict)  # 等了很久的约定 → 上次提醒她的时间
    asked_no: Dict[Tuple[str, str], str] = field(default_factory=dict)  # 计划里托人被拒了：(对方, 目标) → 他怎么说的
    # once 槽位已完成："<day>:<slot key>"
    # 持续状态（内容包 states/，如 asleep）：名字 / 进入时的日程段 / 进入时刻
    held_state: Optional[str] = None
    state_slot: Optional[str] = None
    state_since: float = 0.0
    # 决策触发器（日程换段 / 突发事件）
    observation: Optional[Any] = None
    pending_triggers: List[Any] = field(default_factory=list)
    last_triggers: List[Dict[str, Any]] = field(default_factory=list)
    next_scan_at: float = 0.0
    last_decision_at: float = -1e9
    # 被人叫住：有人正朝这边走来说话，在此之前原地等着（不开始新步骤 / 不做新决策）
    engaged_by: Optional[str] = None
    engaged_until: float = 0.0
    # 被玩家叫住（在聊天）时的墙钟（time.monotonic）：聊着天时世界停表；不存档
    chat_wall: float = 0.0
    # 想找谁说话但对方正忙：在等谁（给 UI 看）
    waiting_for: Optional[str] = None
    # 卡住了几次、卡在什么上；背景 NPC 临时改用大模型想事情到什么时候
    stuck_count: int = 0
    stuck_on: str = ""
    escalated_until: float = 0.0
    # 上次观察（knowledge.observe）时所在地点；换地点时才更新「知道的地点」
    seen_loc: Optional[str] = None
    seen_todos: Optional[set] = None  # 清单上已经告诉过她的那几条（新来的约定步骤叫醒她一次）
    # 碰见（encounter.py）：上次对照时眼前有什么（没变就不再对）；碰见过的 -> 仿真时刻
    enc_here: Optional[tuple] = None
    enc_seen: Dict[str, float] = field(default_factory=dict)
    # 下次检查饥渴 / 生病的时刻（规则模式打断用）
    survival_check_at: float = 0.0
    # 规划失败的吃喝目标 -> 到这个仿真时刻之前不再试（PDDL 一次要一两秒，别每拍重算）
    survival_failed: Dict[str, float] = field(default_factory=dict)
    # 眼下办不到的物品告警（(物品, 想改的属性) -> 到这个时刻之前不再试）：先办同一处别的告警
    alert_failed: Dict[Tuple[str, str], float] = field(default_factory=dict)
    # 行为日志：决策 / 动作开始与结果 / 打断（最近 HISTORY_LIMIT 条）
    history: List[Dict[str, Any]] = field(default_factory=list)


HISTORY_LIMIT = 120


def _goal_text(goal_data: Optional[Dict[str, Any]]) -> str:
    if not goal_data:
        return "(no goal)"
    goal = goal_data.get("goal") or goal_data.get("final_goal") or "?"
    target = goal_data.get("target_entity")
    ia = goal_data.get("interact_action") or (goal_data.get("metadata") or {}).get("interact_action")
    text = f"{goal} -> {target}" if target else str(goal)
    if goal_data.get("args"):
        text += f"({', '.join(str(a) for a in goal_data['args'])})"
    return f"{text} [{ia}]" if ia else text


def _step_text(step: Any) -> str:
    try:
        name, args = step
        return f"{name}({', '.join(str(a) for a in args)})"
    except (TypeError, ValueError):
        return str(step)


_goal_key = goal_key


def _alert_key(goal: Dict[str, Any]) -> Tuple[str, str]:
    """一条物品告警：哪件东西、想改它的哪个属性（同一个工地缺木头和缺石头是两件事）。"""
    return str(goal.get("target_entity") or ""), str((goal.get("wants") or {}).get("prop") or "")


def _todo_key_of(goal: Optional[Dict[str, Any]]) -> str:
    return str((goal or {}).get("todo_key") or "")


def _can_wait(goal: Dict[str, Any]) -> bool:
    """物品告警里不要命的（工地缺料）：signal 是 urgent 不是 critical。"""
    return goal.get("source") == "item_script" and goal.get("script_signal") != "critical"


def _just_waits(plan: Optional[List[Any]]) -> bool:
    """这份计划眼下只是等订的东西送来：没有现在能做的，别占着她。"""
    return bool(plan) and plan[0][0] == "await_deal"


def _idle_wait(goal_data: Optional[Dict[str, Any]]) -> bool:
    """干等（没事做时待在家附近）：比它好的事都可以顶掉它。"""
    g = goal_data or {}
    return str(g.get("goal") or "") == "Perform action" and str(g.get("target_entity") or "") == "wait"


def waits_on_deal(goal: Dict[str, Any], rest: List[Tuple[str, List[str]]]) -> bool:
    """计划做到一半成交了一笔要人办的约定，后面的步骤要不要等它办完再接着做（记成打算）。
    找吃的（生存目标）不用：东西到手，饿了自然会吃。"""
    # 只剩等这一步、又是清单上的事：也要记成在等，不然过一会儿又从头"接着做"，来来回回只是等
    return bool(rest or _todo_key_of(goal)) and bool(goal.get("goal")) and goal.get("source") != "survival"


class GameLoop:
    def __init__(
        self,
        world: "Neo4jWorld",
        *,
        decider_factory: Optional[Callable] = None,
        memory=None,
        max_turns: Optional[int] = None,
        verbose: bool = True,
        plan_engines: Optional[List[str]] = None,
        decision_cooldown: float = DECISION_COOLDOWN,
        replan_backoff: float = REPLAN_BACKOFF,
        plan_workers: int = PLAN_WORKERS,
    ):
        self.world = world
        self.memory = memory
        if memory is not None:
            try:
                from rulebook import use_memory

                use_memory(memory)  # 规则的 remember 效果写到这里
            except Exception:
                pass
        self.agents: List[AgentState] = []
        self.turn_count = 0  # 兼容：等同 tick_count
        self.tick_count = 0
        self.sim_time = 0.0
        # 远近分级：这一拍要模拟的人（WorldSimulator 每拍按玩家位置算，agent/lod.py）；None 是所有人
        self.active_people: Optional[set] = None
        self.max_turns = max_turns
        self.verbose = verbose
        self.plan_engines = plan_engines or ["unified_planning", "bfs"]
        self.decider_factory = decider_factory or self._default_decider_factory
        self.force_mock = False  # 规则拿主意（decision_mode.py）
        self.voice = False  # 规则拿主意时，说话归大模型（decision_mode.py）
        self.decision_cooldown = decision_cooldown
        self.replan_backoff = replan_backoff
        # 世界大事记：物品脚本 rule 的 announce（建成、解锁……）
        self.chronicle: List[Dict[str, Any]] = []
        self.plan_workers = max(1, int(plan_workers))
        self._plan_pool: Optional[ThreadPoolExecutor] = None
        # 还在后台决策的角色：name -> (state, future)；决策线程独占这个 AgentState，别的阶段先跳过
        self._inflight: Dict[str, Tuple[AgentState, Future]] = {}
        # 计划冲突：谁抢走了谁要的东西（最近 HISTORY_LIMIT 条，给 UI）
        self.conflicts: List[Dict[str, Any]] = []
        # 并行决策线程里发现的冲突先排队，主线程统一生效（会改别人的状态）
        self._conflict_queue: List[Dict[str, Any]] = []
        self._conflict_lock = threading.Lock()
        # 物品最近被谁动过：item -> (agent, action, sim_time)
        self._touched: Dict[str, Tuple[str, str, float]] = {}
        self._events: Dict[str, Tuple[Any, bool]] = {}  # 每样东西最后动它的人改了什么（owing.Event，几下合成一件）、是不是他自己的
        self._puzzled: Optional[set] = None  # 谁的事被动过、还不知道是谁做的（deeds.py）；None = 还没从库里读
        self._did: Dict[Any, Tuple[str, Any, Any]] = {}  # 哪个状态最后是谁改的：(谁, 旧值, 新值)（_note_help）
        self._owed_lock = threading.Lock()  # 记账、清账一笔一笔来
        self._amends: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []  # 后台想好的补救 (哪一笔, 条件)，主线程放上清单
        self._ripples: List[Tuple[str, str, bool]] = []  # 等的东西要晚了：(谁, 待办 key, 有没有别的办法)（agent/ripple.py）
        self._held_up: List[Tuple[str, str, Dict[str, Any]]] = []  # 谁答应的哪条被人耽误了 (谁, 待办 key, excuses.note 的 held)
        self._taken_at: Dict[str, Optional[str]] = {}  # 物品 -> 最后一次被人动时那人在哪（算亏了谁多少用）
        # 预生成的对话：发起人 -> {"key": converse 参数, "future", "t0": 提交时刻, "timed_out"}
        # （不挂在 PendingAction 上：存档会 asdict 它，Future 拷不了）
        self._talk_pool: Optional[ThreadPoolExecutor] = None
        self._ambition_pool: Optional[ThreadPoolExecutor] = None  # 大模型在想大目标的（ambition.py）
        self._ambitions: Dict[str, Future] = {}
        self._talk_prefetch: Dict[str, Dict[str, Any]] = {}
        # 每拍回调（例如任务线进度）：对象实现 on_tick(loop)；出错只记日志，不影响模拟
        self.hooks: List[Any] = []
        # 最近的对话（逐句台词），给客户端在头顶一句一句地放气泡
        self.conversations: List[Dict[str, Any]] = []
        # 每两个人之间的聊天记录：{"A|B"（名字排序）: [{t, location, lines}]}，存档里也有
        self.chat_logs: Dict[str, List[Dict[str, Any]]] = {}
        # 实时运行时，真实 1 秒对应多少模拟秒（服务端按模拟节奏设置），用来让说话的人站够时间
        self.sim_per_wall: float = 1.0

    def _record_announcements(self, world_report: Dict[str, Any]) -> None:
        from routine import format_clock
        from triggers import Trigger

        for ev in world_report.get("events") or []:
            if isinstance(ev, dict) and ev.get("type") in ("fell_ill", "recovered"):
                state = self.get_agent_state(str(ev.get("person") or ""))
                if state is not None:
                    verb = "fell ill with" if ev["type"] == "fell_ill" else "recovered from"
                    self._log(state, "state", f"{verb} {ev.get('disease')}")
                continue
            if not isinstance(ev, dict) or ev.get("type") != "announce" or not ev.get("text"):
                continue
            clock = format_clock(self.sim_time)
            self.chronicle.append({"t": round(self.sim_time, 2), "clock": clock, "text": ev["text"]})
            del self.chronicle[:-HISTORY_LIMIT]
            if self.verbose:
                print(f"[NEWS] {ev['text']}")
            for state in self.agents:
                self._log(state, "news", ev["text"])
                self._push_triggers(state, [Trigger(
                    "event", "news", f"{clock}: {ev['text']}", 0.5, self.sim_time,
                )])

    def _default_decider_factory(self, world, memory=None, force_mock=False):
        from multi_step_decider import MultiStepDecider

        return MultiStepDecider(world, memory=memory, force_mock=force_mock)

    def add_agent(
        self,
        agent: AgentProfile,
        decider=None,
        *,
        force_mock: bool = False,
    ) -> None:
        if self.get_agent_state(agent.name) is not None:
            return
        if self.memory:
            agent.set_memory(self.memory)
        if decider is None:
            decider = self.decider_factory(self.world, memory=self.memory, force_mock=force_mock)
        agent._decider = decider  # noqa: SLF001
        self.agents.append(AgentState(agent=agent))
        if self.verbose:
            print(f"[+] Added agent: {agent.name}")

    def get_agent_state(self, name: str) -> Optional[AgentState]:
        for state in self.agents:
            if state.agent.name == name:
                return state
        return None

    def _person_flags(self, state: AgentState) -> Optional[Dict[str, Any]]:
        # 同一条查询：tick 读缓存下 _is_player / _is_dead 共用一次读取
        rows = self.world.run_query(PERSON_FLAGS_QUERY, n=state.agent.name)
        return rows[0] if rows else None

    def preload_tick_reads(self, characters: Optional[List[str]] = None) -> None:
        """tick 开头几条批量查询，把这一拍要处理的人、和他们身边的物品最常读的几条单条查询预先填进读缓存。
        characters：这一拍只处理这几个人（None：所有人）。

        要在 world.read_cache() 作用域里调用（WorldSimulator.tick）。之后谁写了 Person / Item，
        对应的缓存按标签失效，再读就照常单条查库。失败只打印，不影响这一拍。
        """
        try:
            self._preload_tick_reads(characters)
        except Exception as e:
            if self.verbose:
                print(f"[WARN] tick preload: {e}")

    def _preload_tick_reads(self, characters: Optional[List[str]] = None) -> None:
        seed = getattr(self.world, "seed_cache", None)
        if seed is None:
            return
        from action import properties_query
        from agent_profile import HP_QUERY, LOCATION_QUERY
        from neo4j_world import entity_query

        person_qs = (entity_query("Person"), properties_query("Person"), HP_QUERY, LOCATION_QUERY, PERSON_FLAGS_QUERY)
        ver = {q: self.world.cache_version(q) for q in (*person_qs, properties_query("Item"))}
        people = self.world.run_query(
            """
            MATCH (p:Person) WHERE $everyone OR p.name IN $names
            OPTIONAL MATCH (p)-[:LOCATED_AT]->(l:Location)
            WITH p, collect(l.name) AS locs
            RETURN p.name AS name, properties(p) AS props, locs
            """, everyone=characters is None, names=list(characters or []),
        ) or []
        # 物品只读这些人身边的：手上的、所在地方的、和这些里面装的（别处的东西用到时照常单查）
        names = [r["name"] for r in people if r.get("name")]
        places = sorted({loc for r in people for loc in (r.get("locs") or [])[:1] if loc})
        items = self.world.run_query(
            """
            CALL {
              MATCH (p:Person)-[:HAS_ITEM]->(i:Item) WHERE p.name IN $names RETURN i
              UNION
              MATCH (l:Location)<-[:LOCATED_AT]-(i:Item) WHERE l.name IN $places RETURN i
            }
            OPTIONAL MATCH (i)-[:CONTAINS*1..]->(c:Item)
            WITH collect(DISTINCT i) + collect(DISTINCT c) AS all
            UNWIND all AS n
            WITH DISTINCT n WHERE n IS NOT NULL
            RETURN n.name AS name, properties(n) AS props
            """, names=names, places=places,
        ) or []

        def _or(props: Dict[str, Any], key: str, default: Any) -> Any:
            v = props.get(key)
            return default if v is None else v

        for row in people:
            name, props = row["name"], row["props"] or {}
            if name is None:
                continue
            seed(entity_query("Person"), [{"n": props}], version=ver[entity_query("Person")], name=name)
            seed(properties_query("Person"), [{"p": props}], version=ver[properties_query("Person")], name=name)
            seed(HP_QUERY, [{"hp": _or(props, "hp", 0)}], version=ver[HP_QUERY], n=name)
            locs = row["locs"] or []
            seed(LOCATION_QUERY, [{"loc": locs[0]}] if locs else [], version=ver[LOCATION_QUERY], n=name)
            seed(PERSON_FLAGS_QUERY, [{
                "is_player": _or(props, "is_player", False),
                "role": _or(props, "role", ""),
                "dead": _or(props, "dead", False),
                "hp": _or(props, "hp", 0),
                "brain": _or(props, "brain", "llm"),
            }], version=ver[PERSON_FLAGS_QUERY], n=name)
        for row in items:
            if row["name"] is not None:
                seed(properties_query("Item"), [{"p": row["props"] or {}}],
                     version=ver[properties_query("Item")], name=row["name"])

    def _routine_only(self, state: AgentState) -> bool:
        """背景 NPC：只照日程行动（Person.brain = routine）——除非遇到急事或卡住了，暂时请大模型想办法。"""
        row = self._person_flags(state)
        if not (bool(row) and normalize_brain(row.get("brain")) == "routine"):
            return False
        if self.sim_time < state.escalated_until:
            return False
        from triggers import INTERRUPT_PRIORITY

        urgent = [t for t in state.pending_triggers if t.priority >= INTERRUPT_PRIORITY]
        if urgent and not self.force_mock and _llm_configured():
            self._escalate(state, f"something urgent: {urgent[0].text}")
            return False
        return True

    def _escalate(self, state: AgentState, why: str) -> None:
        """背景 NPC 临时改用大模型做决策（急事 / 卡住），过一阵自动回到只照日程。"""
        if self.sim_time < state.escalated_until:
            return
        state.escalated_until = self.sim_time + ESCALATE_FOR
        self._log(state, "state", f"Thinks it over properly ({why})", reason=why)
        from triggers import Trigger

        self._push_triggers(state, [Trigger("event", "stuck", f"You need to think: {why}", 0.7, self.sim_time)])

    def _note_progress(self, state: AgentState, wanted: Optional[Dict[str, Any]], picked: Any) -> None:
        """想做的事（日程 / 店 / 大模型的目标）做不成：记一次；够次数就挂委托，再多就请大模型。"""
        if wanted is None or self._is_player(state):
            return
        if picked is not None and _goal_key(picked.goal_data) == _goal_key(wanted):
            state.stuck_count, state.stuck_on = 0, ""
            return
        try:
            from goal_feasibility import assess_goal

            done = assess_goal(self.world, state.agent.name, wanted, engines=self.plan_engines)
            if getattr(done, "already_satisfied", False) is True:
                # 已经有了（手上就有条鱼）：不算卡住，不用挂委托
                state.stuck_count, state.stuck_on = 0, ""
                return
        except Exception:  # noqa: BLE001
            pass
        what = _goal_text(wanted)
        state.stuck_count = state.stuck_count + 1 if state.stuck_on == what else 1
        state.stuck_on = what
        target = str(wanted.get("target_entity") or "")
        if state.stuck_count >= REQUEST_AFTER and target.startswith("kind:"):
            self._post_request(state, target[len("kind:"):], str(
                wanted.get("reason") or f"I keep trying to get some {target[len('kind:'):]} and can't find any"))
        if state.stuck_count >= STUCK_LIMIT and not self.force_mock and _llm_configured():
            row = self._person_flags(state) or {}
            if normalize_brain(row.get("brain")) == "routine":
                self._escalate(state, f"stuck on {what}")

    def _resume_intent(self, state: AgentState, *, free: bool = True) -> Any:
        """记着的打算里第一件现在能展开的（评估结果）；顺手划掉已经成了的。free=False：「有空再办」的先不看。"""
        import intents
        from goal_feasibility import assess_goal

        name = state.agent.name

        def assess(g: Dict[str, Any]) -> Any:
            """走到那一步才知道做不了的，情况一点没变就不再试：照旧算卡着，去办别的。"""
            res = assess_goal(self.world, name, g, engines=self.plan_engines)
            why, sit, at = state.broke_on.get(_goal_key(res.goal_data)) or ("", "", 0.0)
            if res.ok and res.plan and why and self.sim_time - at < DEAD_END_FORGET and sit == self._what_i_have(name):
                res.ok, res.reason, res.gaps = False, why, []
            return res

        try:
            it, res, gone = intents.resume(self.world, name, assess, now=self.sim_time, free=free)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] intents {name}: {e}")
            return None
        for g in gone:
            if g.get("outcome") == "circles":  # 去过了、什么都没变又要去：不自己接着做了，叫她想想
                self._going_in_circles(state, g)
                continue
            self._log(state, "intent", f"Done: {intents.text(g)}")
        self._remind_aside(state)
        if it is None:
            self._new_leads(state)
            return None
        res.intent = it
        if getattr(res, "goal_data", None) is not None:
            res.goal_data = dict(res.goal_data, todo_key=it["key"])  # 替清单上那条办（托人、补的一步都挂在它下面）
        return res

    def _thinkers(self) -> ThreadPoolExecutor:
        if self._ambition_pool is None:
            self._ambition_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="npc-ambition")
        return self._ambition_pool

    def _big_goal(self, state: AgentState, triggers: List[Any]) -> None:
        """规则 + 大模型说话那档：大目标和阶段由大模型想（ambition.py，在后台），想好了放上清单，照样由规则去办。"""
        import ambition

        name = state.agent.name
        if not ambition.enabled(name):
            return
        try:
            said = ambition.advance(self.world, name, now=self.sim_time)
            if said:
                self._log(state, "intent", said)
            future = self._ambitions.get(name)
            if future is None:
                why = ambition.due(self.world, name, now=self.sim_time,
                                   events=[t.text for t in triggers if t.kind in ambition.EVENTS])
                if not why:
                    return
                from llm_router import primary_available

                if not primary_available():
                    return
                self._ambitions[name] = self._thinkers().submit(
                    ambition.think, self.world, name, why, engines=self.plan_engines, memory=self.memory)
            elif future.done():
                del self._ambitions[name]
                got = future.result()
                if ambition.adopt(self.world, name, got, now=self.sim_time):
                    self._log(state, "intent", f"New goal: {got['want']}", reason=got["why"],
                              stages=[ambition.text(s) for s in got["stages"]])
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] ambition {name}: {e}")

    def _remind_aside(self, state: AgentState) -> None:
        """先放下的事有了相关的由头（人到了那里、知道了哪里有它缺的东西）：提醒一句，捡不捡由她定。"""
        if not getattr(self, "trigger_driven", False) or self._is_player(state):
            return
        import intents
        from triggers import Trigger

        try:
            got = intents.reminders(self.world, state.agent.name, getattr(state.agent, "location", None))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] set aside {state.agent.name}: {e}")
            return
        self._push_triggers(state, [Trigger(
            "event", "aside_reminder",
            f"You had set aside \"{intents.text(it, decision_words=True)}\", and {why}. "
            f"Pick it up again (Do to-do) if you want to.", STUCK_TRIGGER_PRIORITY, self.sim_time) for it, why in got])

    def _going_in_circles(self, state: AgentState, it: Dict[str, Any]) -> None:
        """打转了（intents.resume）：告诉她去过哪里、没有变化，换个办法、问人、先放下还是放弃由她定。"""
        import intents
        from triggers import Trigger

        why = intents.short(it)
        self._log(state, "intent", f"Going in circles: {intents.text(it)}", reason=why)
        if getattr(self, "trigger_driven", False) and not self._is_player(state):
            self._push_triggers(state, [Trigger(
                "event", "intent_stuck",
                f"You still want to {intents.text(it, decision_words=True)}, but {why}. Try another way, ask someone, "
                f"set it aside or give it up?", STUCK_TRIGGER_PRIORITY, self.sim_time)])

    def _new_leads(self, state: AgentState) -> None:
        """还卡着的打算，她却又知道了新东西（读到的地方、看到的东西、学会的做法）：再想想怎么补上。
        只在知识变了的时候提醒一次，不每拍都问。"""
        if not getattr(self, "trigger_driven", False) or self._is_player(state):
            return
        import intents
        from knowledge import mark
        from triggers import Trigger

        name = state.agent.name
        try:
            fresh = intents.new_leads(self.world, name, mark(self.world, name))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] new leads {name}: {e}")
            return
        if not fresh:
            return
        it = fresh[0]
        self._log(state, "intent", f"New leads: {intents.text(it)}", reason=str(it.get("missing") or ""))
        self._push_triggers(state, [Trigger(
            "event", "intent_stuck",
            f"You learned something new, but you still can't {intents.text(it)}: {intents.short(it)}. "
            f"What will you do about it?", STUCK_TRIGGER_PRIORITY, self.sim_time)])

    def _drop_done_intent(self, state: AgentState) -> None:
        """一份计划做完了：清单上同一件自己的念头也就办成了，划掉。"""
        import intents

        goal = dict(state.last_goal or {})
        if not goal.get("goal"):
            return
        try:
            target, bad = sanitize_goal_target(self.world, state.agent.name, str(goal["goal"]), goal.get("target_entity"))
            if target and not bad:
                goal["target_entity"] = target
            if intents.finish(self.world, state.agent.name, goal):
                self._settle_done_todos(state)
        except Exception:  # noqa: BLE001
            pass

    def _take_up_intent(self, state: AgentState, res: Any) -> None:
        """真的接着做了：不再算卡着的；还留在清单上，办完才划掉（半路被打断，下次从那里接着展开）。"""
        import intents

        it = getattr(res, "intent", None) or {}
        key = it.get("key") or str((res.goal_data or {}).get("todo_key") or "")
        try:
            intents.take_up(self.world, state.agent.name, key, whole=not intents.far_place(res.plan, res.engine))
        except Exception:  # noqa: BLE001
            pass
        why = f"Earlier it couldn't be done ({it['missing']}); now it can" if it.get("missing") else "Going on with it"
        self._log(state, "intent", f"Picking it back up: {intents.text(it) if it else _goal_text(res.goal_data)}",
                  reason=why)

    def _pick_from_list(self, state: AgentState, goal: Dict[str, Any]) -> None:
        """大模型自己又选了清单上已有的一件（没用 Do to-do）：就是那件，记上 todo_key（改 goal 本身），重新试一次。"""
        import intents
        import todos

        try:
            key = intents.find(self.world, state.agent.name, goal)
            if key:
                goal["todo_key"] = key
                todos.take_back(self.world, state.agent.name, key)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] pick from list {state.agent.name}: {e}")

    def _track_leg(self, state: AgentState) -> None:
        """刚采纳的计划只排到走到远处那里：把目标记在清单上，这一段路记成它下面的一步。
        半路被别的事打断，目标还在，下次从眼下的地方接着展开。"""
        import intents

        place = intents.far_place(state.current_plan, state.plan_engine)
        if not place or not state.last_goal or self._is_player(state) or self._routine_only(state):
            return
        import deps

        name = state.agent.name
        try:
            key = intents.ensure(self.world, name, state.last_goal, now=self.sim_time)
            if key:
                state.last_goal = dict(state.last_goal, todo_key=key)
                deps.add_leg(self.world, name, key, place, now=self.sim_time, outline=state.plan_outline)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] leg {name}: {e}")

    # ---------- 待办（todos.py）：答应了的事、分内的活，代码记着，办成 / 放弃都有个交代 ----------

    def _review_todos(self, state: AgentState) -> None:
        """做决定前过一遍待办：按规则更新分内的活（chore/2），办成的、过期的拿掉，各记一笔（日志 + 自己的记忆）。"""
        import todos

        name = state.agent.name
        try:
            from rulebook import chores

            for t in todos.sync_chores(self.world, name, chores(self.world, name, at=self.sim_time), now=self.sim_time):
                self._log(state, "todo", f"Done: {todos.text(t)}")
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] chores {name}: {e}")
        if not self._rule_based(state):
            self._sync_shifts(state)
        self._settle_done_todos(state)

    def _settle_done_todos(self, state: AgentState) -> None:
        """办成了的待办当场了结（约定往下走一步、付钱），不等下一次做决定（跑出来的：最后一步办完一个钟头才结账）。"""
        import todos

        name = state.agent.name
        try:
            done = todos.review(self.world, name)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] todos {name}: {e}")
            return
        for t in done:
            if t.get("source") == "leg":
                continue  # 路上的一段：不值得记
            self._log(state, "todo", f"Done: {todos.text(t)}")
            self._remember_todo(name, t, todos.memory_note(t, done=True))
            self._settle(state, t, "kept")
        try:
            gone = todos.not_needed(self.world, name)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] todos {name}: {e}")
            return
        for t in gone:
            self._log(state, "todo", f"No longer needed: {todos.text(t)} ({t['for']} got it another way)")
            if self.memory is not None:
                self._remember_todo(name, t, f"{t['for']} got the {t.get('what') or t.get('kind')} another way, "
                                             "so I didn't need to bring it.")

    def _sync_shifts(self, state: AgentState) -> Dict[str, List[Dict[str, Any]]]:
        """日程上的班进清单（用大模型的人）：快开工记上，到岗记几点到的，收工时没去的记一笔（日志 + 记忆）。
        去不去由她看着清单自己定，代码不拽她过去。"""
        import todos
        from routine import load_person_routine

        name = state.agent.name
        try:
            got = todos.sync_shifts(self.world, name, load_person_routine(self.world, name),
                                    now=self.sim_time, here=state.agent.location)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] shifts {name}: {e}")
            return {}
        for t in got["arrived"]:
            self._log(state, "todo", f"Arrived: {todos.text(t)}", reason=todos.lateness(t))
        for t in got.get("left", []):
            self._log(state, "todo", f"Left the post: {todos.text(t)}")
        for t in got.get("back", []):
            self._log(state, "todo", f"Back at the post: {todos.text(t)}")
        for t in got["kept"]:
            self._log(state, "todo", f"Done: {todos.text(t)}")
            self._settle(state, t, "kept")
        for t in got["missed"]:
            self._log(state, "todo", f"Missed: {todos.text(t)}")
            self._remember_todo(name, t, todos.memory_note(t, done=False))
            self._settle(state, t, "broken")
        return got

    def _settle(self, state: AgentState, todo: Dict[str, Any], outcome: str) -> None:
        """契约了结：后果（对方的好感、他记住这件事、群体声望）由内容规则 after(contract(...)) 定。"""
        import todos

        try:
            for n in todos.settle(self.world, state.agent.name, todo, outcome):
                self._log(state, "todo", n)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] settle {state.agent.name}: {e}")

    def _remember_todo(self, name: str, todo: Dict[str, Any], note: str) -> None:
        if self.memory is not None:
            try:
                who = todo.get("for") or name
                self.memory.add(name, note, type="todo", actor=who, target=who)
            except Exception:  # noqa: BLE001
                pass

    def _drop_todo(self, state: AgentState, cand: Dict[str, Any], shown: Optional[List[Dict[str, Any]]] = None) -> None:
        """大模型选了 "Drop to-do"（args=[序号]，reason=为什么）：拿掉那条，日志和记忆里各记一笔。"""
        import todos

        name = state.agent.name
        try:
            t, why_not = todos.drop(self.world, name, list(cand.get("args") or []), shown=shown,
                                    why=str(cand.get("reason") or "").strip())
        except Exception as e:  # noqa: BLE001
            t, why_not = None, str(e)
        if t is None:
            self._log(state, "decision", f"Can't drop that to-do: {why_not}")
            return
        why = str(cand.get("reason") or "").strip()
        self._log(state, "todo", f"Gave up on: {todos.text(t)}", reason=why or None)
        self._remember_todo(name, t, todos.memory_note(t, done=False, why=why))
        self._settle(state, t, "dropped")

    def _set_aside_todo(self, state: AgentState, cand: Dict[str, Any], shown: Optional[List[Dict[str, Any]]] = None) -> None:
        """大模型选了 "Set aside to-do"（args=[序号]，reason=为什么）：先不管那件，手上正在办它就停下。"""
        import todos

        why = str(cand.get("reason") or "").strip()
        try:
            t, why_not = todos.set_aside(self.world, state.agent.name, list(cand.get("args") or []),
                                         now=self.sim_time, why=why, shown=shown)
        except Exception as e:  # noqa: BLE001
            t, why_not = None, str(e)
        if t is None:
            self._log(state, "decision", f"Can't set that aside: {why_not}")
            return
        self._log(state, "todo", f"Set aside for now: {todos.text(t)}", reason=why or None)
        if state.pending_action is None and _todo_key_of(state.last_goal) == todos.key(t):
            state.current_plan = None
            state.plan_index = 0

    # ---------- 死路：选来选去都是同一件办不成的事 ----------

    def _dead_end_key(self, state: AgentState, goal: Dict[str, Any]) -> str:
        """同一件事的各种写法算一件：参数里的自己、眼下的地方、写重的不算，SilverKey 和 kind:silver_key 一样。"""
        def plain(v: Any) -> str:
            return "".join(ch for ch in str(v or "").lower().removeprefix("kind:") if ch.isalnum())

        skip = {plain(state.agent.name), plain(getattr(state.agent, "location", "")), ""}
        args = sorted({plain(a) for a in goal.get("args") or []} - skip)
        return _goal_key(dict(goal, goal=goal.get("goal") or goal.get("final_goal"),
                              target_entity=plain(goal.get("target_entity")), args=args))

    def _what_i_have(self, name: str) -> str:
        """知道几件事、会哪些动作、手上有什么：走到跟前被挡回来的一步，这些变了才值得再试（多认识一个地方不算）。"""
        rows = self.world.run_query(
            "MATCH (p:Person {name: $n}) RETURN COUNT { (p)-[:KNOWS]->(:Fact) } AS f, p.known_actions AS a, "
            "COLLECT { MATCH (p)-[:HAS_ITEM]->(i:Item) RETURN i.name ORDER BY i.name } AS i", n=name) or [{}]
        return json.dumps(rows[0], ensure_ascii=False, default=str)

    def _situation(self, name: str) -> str:
        """跟"再试一次有没有用"有关的情况：知道的地方和动作、手上的东西、读过什么。一点没变，再试也是白试。"""
        import intents

        # type(r) = 'READ'：还没人读过东西时库里没这种关系，直接写 [:READ] 会报警告
        rows = self.world.run_query("MATCH (:Person {name: $n})-[r]->() WHERE type(r) = 'READ' RETURN count(r) AS c", n=name) or []
        return f"{intents.sign(self.world, name, '')}/{(rows[0].get('c') or 0) if rows else 0}"

    def _dead_end(self, state: AgentState, goal: Dict[str, Any], why: str) -> int:
        """她选的事又没办成：记一回，返回情况没变时连着几回了。够 DEAD_END_LIMIT 回就先替她放下、告诉她另挑一件。"""
        if self._is_player(state) or self._rule_based(state):
            return 0
        import intents
        import todos
        from triggers import Trigger

        name, key = state.agent.name, self._dead_end_key(state, goal)
        try:
            sit = self._situation(name)
            was = state.dead_ends.get(key) or {}
            same = was.get("sit") == sit and self.sim_time - float(was.get("t") or 0) < DEAD_END_FORGET
            n = int(was.get("n") or 0) + 1 if same else 1
            state.dead_ends[key] = {"n": n, "t": self.sim_time, "sit": sit}
            if n < DEAD_END_LIMIT:
                return n
            goal = dict(goal, goal=goal.get("goal") or goal.get("final_goal"))
            what = _goal_text(goal)
            todo_key = intents.find(self.world, name, goal)
            mine = next((t for t in todos.load(self.world, name) if todos.key(t) == todo_key), None)
            if mine is not None and todos.is_own(mine):  # 答应别人的不替她放下，只是先不接着试
                todos.put_aside(self.world, name, todo_key, now=self.sim_time, why=f"tried {n} times: {why}")
            self._log(state, "decision", f"Leaves it for now: {what}", reason=f"tried {n} times: {why}")
            if self.trigger_driven:
                self._push_triggers(state, [Trigger(
                    "event", "dead_end",
                    f"You have tried {n} times to do this and it keeps failing: {what} ({why}). "
                    f"Trying again now won't help; you are leaving it for a few hours. Choose something else.",
                    STUCK_TRIGGER_PRIORITY, self.sim_time)])
            return n
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] dead end {name}: {e}")
            return 0

    def _resting(self, state: AgentState, goal: Dict[str, Any]) -> bool:
        """这件事刚因为屡试不成放下，情况也没变：这拍不接（不再催她，免得又问又选）。"""
        was = state.dead_ends.get(self._dead_end_key(state, goal)) or {}
        if int(was.get("n") or 0) < DEAD_END_LIMIT or self.sim_time - float(was.get("t") or 0) >= DEAD_END_REST:
            return False
        try:
            if was.get("sit") != self._situation(state.agent.name):
                return False
        except Exception:  # noqa: BLE001
            return False
        state.left_alone = True
        self._log(state, "decision", f"Not again yet: {_goal_text(goal)}", reason="it kept failing and nothing has changed")
        return True

    # ---------- 来回踱步：每趟都走到了，可什么也没办成 ----------

    def _learned(self, name: str) -> str:
        """她知道的地方和动作、手上的东西、读过什么。碰见谁、谁手上换了东西不算：路过的人不是再去一趟的理由。"""
        from knowledge import mark

        rows = self.world.run_query(
            "MATCH (p:Person {name: $n}) RETURN [(p)-[:HAS_ITEM]->(i:Item) | i.name] AS held, "
            "size([(p)-[r]->(x) WHERE type(r) = 'READ' | 1]) AS c", n=name) or [{}]
        return f"{mark(self.world, name)}/{sorted(rows[0].get('held') or [])}/{rows[0].get('c') or 0}"

    def _paced(self, state: AgentState) -> str:
        """大模型选的 "去某处" 走到了：光走路又回到来过的地方，就是在来回踱步。
        返回要告诉她的话（替掉 "You finished"），不是就返回 ""。"""
        goal = state.last_goal or {}
        place = str(goal.get("target_entity") or "")
        if self._is_player(state) or self._rule_based(state) or not place \
                or goal.get("goal") != "Go to location" or goal.get("source") != "llm" or _todo_key_of(goal):
            return ""
        name = state.agent.name
        try:
            sit, was = self._learned(name), state.pacing
            same = was.get("sit") == sit and self.sim_time - float(was.get("t") or 0) < DEAD_END_FORGET
            places = (list(was.get("places") or []) if same else []) + [place]
            state.pacing = {"places": places, "sit": sit, "t": self.sim_time, "rest": dict(was.get("rest") or {}) if same else {}}
            if places.count(place) < PACING_LIMIT:
                return ""
            state.pacing["rest"].update({p: self.sim_time for p in places})
            here = self.world.run_query(
                "MATCH (i:Item)-[:LOCATED_AT]->(:Location {name: $l}) RETURN i.name AS n ORDER BY n LIMIT 12", l=place) or []
            things = ", ".join(str(r["n"]) for r in here) or "nothing"
            walk, spots = " -> ".join(places[-6:]), " or ".join(sorted(set(places)))
            self._log(state, "decision", f"Walking back and forth: {walk}", reason="nothing came of it")
            if self.memory is not None:
                self.memory.add(name, f"I walked back and forth ({walk}) and nothing came of it. All there is at {place}: "
                                      f"{things}.", type="observation", location=place)
            return (f"You walked {walk} and nothing came of it: you did nothing there and learned nothing new. "
                    f"All there is at {place}: {things}. Going to {spots} again won't help; you are leaving that for a few "
                    "hours. If what you are after is not among the things you have seen or been told of as a fact, it may "
                    "not exist: ask someone about it or let it go, and choose something else.")
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] pacing {name}: {e}")
            return ""

    def _pacing_again(self, state: AgentState, goal: Dict[str, Any]) -> bool:
        """刚告诉过她白跑，又要去那几个地方，情况也没变：这拍不接。"""
        was = state.pacing
        told = (was.get("rest") or {}).get(goal.get("target_entity"))
        if told is None or (goal.get("goal") or goal.get("final_goal")) != "Go to location" \
                or self.sim_time - float(told) >= DEAD_END_REST:
            return False
        try:
            if was.get("sit") != self._learned(state.agent.name):
                return False
        except Exception:  # noqa: BLE001
            return False
        state.left_alone = True
        self._log(state, "decision", f"Not again yet: {_goal_text(goal)}", reason="walking there came to nothing")
        return True

    def _ask_for_help(self, state: AgentState, cand: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """大模型选了 "Ask for help"（args=[那类东西]，target=人或不写）：托人给她弄来（intents.ask）。
        当面问：返回去找他聊的目标；挂委托板：当场挂上，返回 None。"""
        import intents

        try:
            goal, said = intents.ask(self.world, state.agent.name, cand, now=self.sim_time)
        except Exception as e:  # noqa: BLE001
            goal, said = None, f"Can't ask for help: {e}"
        self._log(state, "todo" if goal is not None or said.startswith("Posted") else "decision", said,
                  reason=str(cand.get("reason") or "").strip() or None)
        return goal

    def _order(self, state: AgentState, cand: Dict[str, Any]) -> None:
        """大模型选了 "Order"（args=[东西名]）：跟这里肯给她弄来的人成交一笔（contract_types.order）。"""
        import contract_types

        args = list(cand.get("args") or []) or [cand.get("target_entity")]
        dish = contract_types.dish_name(args[0])
        try:
            if not dish:
                raise ValueError("Order needs args naming a dish from the menu")
            deal, said = contract_types.order(self.world, state.agent.name, dish, now=self.sim_time,
                                              memory=self.memory)
            contract_types.just_made(state.agent.name)
        except Exception as e:  # noqa: BLE001
            deal, said = None, f"Can't order: {e}"
        self._log(state, "todo" if deal else "decision", said, reason=str(cand.get("reason") or "").strip() or None)

    def _with_todos(self, state: AgentState, cands: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """待办排进候选（大模型这拍的选择之后，兜底用）：急事（吃喝、火情、物品告警）之后、日程之前，
        按记下的先后。哪件先办由大模型看清单决定，这里不排轻重。
        只有一样例外：收了钱、人家在等的，排在大家的活（工地缺料这类不要命的告警）前面。"""
        import todos

        try:
            mine = todos.candidates(self.world, state.agent.name)
        except Exception:  # noqa: BLE001
            mine = []
        if not mine:
            return cands
        urgent = ("survival", "item_script", "fire_emergency")
        n = 0
        while n < len(cands) and (cands[n] or {}).get("source") in urgent:
            n += 1
        paid = [c for c in mine if c.get("paid")]
        if paid:
            now_ = [c for c in cands[:n] if not _can_wait(c)]
            cands = now_ + paid + [c for c in cands[:n] if _can_wait(c)] + list(cands[n:])
            mine, n = [c for c in mine if not c.get("paid")], n + len(paid)
        rest = list(cands[n:])
        at = next((i for i, c in enumerate(rest) if (c or {}).get("source") == "routine"), len(rest))
        return list(cands[:n]) + rest[:at] + mine + rest[at:]

    def _owes_work(self, who: str) -> bool:
        """她清单上有现在就能办的事（客人点的菜、答应别人的）：先办这些，不停下来闲聊。"""
        import todos

        try:
            return bool(todos.candidates(self.world, who))
        except Exception:  # noqa: BLE001
            return False

    def _owes_paid(self, who: str) -> bool:
        """她收了钱的活里有现在就能办的。"""
        import todos

        try:
            return any(c.get("paid") for c in todos.candidates(self.world, who))
        except Exception:  # noqa: BLE001
            return False

    def _todo_from_llm(self, state: AgentState, cands: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """大模型选了 "Do to-do"（args=[序号]）就换成清单上那条的目标；序号对不上的这拍不用。
        一次点名几样东西的 Fulfil request 拆成一样一件。"""
        import todos

        name = state.agent.name
        try:
            shown = todos.listed(todos.load(self.world, name))  # 序号按大模型看到的那份算：同一拍先放下一条，后面的不错位
        except Exception:  # noqa: BLE001
            shown = []
        out = []
        for c in cands:
            term = str(c.get("goal") or c.get("final_goal") or "")
            args = [a for a in c.get("args") or [] if str(a).strip()]
            when_done = c.pop("when_done", None)  # 只用来核对，不跟着目标走
            if term not in (todos.DROP_TODO, todos.ASIDE_TODO, todos.DO_TODO) \
                    and self._made_up(state, c, when_done):
                continue
            if term == "Fulfil request" and len(args) > 1:
                # 一次要了几样（豆子和水）：一样一件，每件都核对、都记进待办，先办第一件，其余空闲时接着办
                out.extend(dict(c, args=[a], also_asked=[x for x in args if x != a]) for a in args)
                continue
            if term == todos.DROP_TODO:
                self._drop_todo(state, c, shown)  # 放下一件不是这拍要做的事：拿掉就完，不进候选
                continue
            if term == todos.ASIDE_TODO:
                self._set_aside_todo(state, c, shown)
                continue
            if self._resting(state, c) or self._pacing_again(state, c):
                continue
            if term == "Ask for help":
                if self._dead_end(state, c, "you asked, and nothing came of it") >= DEAD_END_LIMIT:
                    continue
                asked = self._ask_for_help(state, c)  # 托人：去找他聊（候选），或挂上委托板（当场办完）
                if asked is not None:
                    out.append(asked)
                continue
            if term == "Order":
                self._order(state, c)  # 点菜：跟店里成交一笔约定，当场办完；之后等着上菜（规则的 want 让她待着）
                continue
            if term != todos.DO_TODO:
                out.append(c)
                continue
            try:
                goal = todos.pick(self.world, name, list(c.get("args") or []), shown=shown)
            except Exception:  # noqa: BLE001
                goal = None
            if goal is None:
                why = self._todo_not_now(state, c.get("args"))
                self._log(state, "decision", why or f"No such to-do: {c.get('args')}")
                if why and not any(why in str(t.get("text") or "") for t in state.last_triggers if isinstance(t, dict)):
                    from triggers import Trigger  # 告诉她为什么办不了，让她另挑（同一个原因不连着催）

                    self._push_triggers(state, [Trigger("event", "todo_waits", f"{why}. What will you do meanwhile?",
                                                        STUCK_TRIGGER_PRIORITY, self.sim_time)])
                continue
            if self._resting(state, goal):
                continue
            if todos.take_back(self.world, name, goal["todo_key"]):
                self._log(state, "todo", f"Picked back up: {_goal_text(goal)}")
            merged = dict(c)
            merged.update(goal)
            merged.update(source=c.get("source") or "llm", reason=c.get("reason") or goal.get("reason") or "")
            merged.pop("final_goal", None)
            if "args" not in goal:
                merged.pop("args", None)  # "Do to-do" 的序号不是目标的参数
            out.append(merged)
        return out

    def _made_up(self, state: AgentState, goal: Dict[str, Any], when_done: Any) -> bool:
        """这个目标要的东西世界里没有（claims.why_not）：这拍不接，告诉她为什么（同一句话不连着催）。"""
        import claims

        try:
            why = claims.why_not(self.world, state.agent.name, goal, when_done)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] claims {state.agent.name}: {e}")
            return False
        if not why:
            return False
        state.left_alone = True
        self._log(state, "decision", f"Nothing to go on: {_goal_text(dict(goal, goal=goal.get('goal') or goal.get('final_goal')))}",
                  reason=why)
        if not any(t.get("kind") == "made_up" for t in state.last_triggers if isinstance(t, dict)):
            from triggers import Trigger

            self._push_triggers(state, [Trigger("event", "made_up", f"{why}.", STUCK_TRIGGER_PRIORITY, self.sim_time)])
        return True

    def _add_todo(self, state: AgentState, goal_data: Dict[str, Any]) -> None:
        """决定去办一个 Fulfil request：记成待办（已经记着就不重复）。"""
        import todos

        try:
            todo = todos.add_goal(self.world, state.agent.name, goal_data, now=self.sim_time)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] add todo {state.agent.name}: {e}")
            return
        if todo:
            self._log(state, "todo", f"To do: {todos.text(todo)}")

    def heard_from(self, me: str, other: str) -> List[str]:
        """other 最近（一天内）亲口对 me 说过的话：这次运行里的对话 + 记忆里存的。"""
        from routine import DAY_LENGTH_SECONDS

        since = self.sim_time - DAY_LENGTH_SECONDS
        out: List[str] = []
        for c in self.conversations:
            if me in (c.get("a"), c.get("b")) and other in (c.get("a"), c.get("b")) and float(c.get("t") or 0) >= since:
                out += [str(ln.get("text") or "") for ln in c.get("lines") or [] if ln.get("speaker") == other]
        try:
            rows = self.world.run_query(
                "MATCH (m:Memory {owner: $me, type: 'dialogue', actor: $o}) WHERE coalesce(m.t, 0) >= $since "
                "RETURN m.text AS text ORDER BY m.seq DESC LIMIT 20",
                me=me, o=other, since=float(since),
            ) or []
        except Exception:  # noqa: BLE001
            rows = []
        for r in rows:
            said = str(r.get("text") or "")
            out.append(said.split(": ", 1)[1] if ": " in said else said)  # "Keeper said to you at Yard: ..."
        return out

    def _already_taken(self, state: AgentState, goal: Dict[str, Any]) -> str:
        """这张委托别人已经接了（一张只能一个人接）：返回告诉她的话，还能接就是 ""。"""
        import job_board

        poster, args = str(goal.get("target_entity") or ""), goal.get("args") or []
        if not poster:
            return ""
        what = str(args[0]) if args else ""
        try:
            taker = job_board.taken_from(self.world, state.agent.name, poster, what)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] taken {state.agent.name}: {e}")
            return ""
        thing = f" for {what.removeprefix('kind:')}" if what else ""
        return f"{taker} has already taken on {poster}'s request{thing}; only one person can take a request on." if taker else ""

    def _unasked(self, state: AgentState, goal: Dict[str, Any]) -> str:
        """大模型选了 Fulfil request，可那张委托别人已经接了，或者点名要送的东西对方没要过：返回告诉她的话（没问题就是 ""）。"""
        if str(goal.get("goal") or goal.get("final_goal") or "") != "Fulfil request":
            return ""
        taken = self._already_taken(state, goal)
        if taken:
            return taken
        args = goal.get("args") or []
        target = str(goal.get("target_entity") or "")
        if target:
            import free_help

            try:
                unpaid = free_help.unpaid_for_nothing(
                    self.world, state.agent.name, target, str(args[0]).lower().removeprefix("kind:") if args else "",
                    at=self.sim_time)
            except Exception as e:  # noqa: BLE001  查不了就不拦
                unpaid = ""
                if self.verbose:
                    print(f"[WARN] unpaid {state.agent.name}: {e}")
            if unpaid:
                return unpaid
        if not args or not target:
            return ""  # 没点名东西：照委托板上他的委托办（没有委托规划器会说办不了）
        import todos

        me = state.agent.name
        what = str(args[0])
        try:
            if todos.asked_for(self.world, me, target, what, self.heard_from(me, target)):
                return ""
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] asked_for {me}: {e}")
            return ""  # 查不了就不拦
        thing = what.removeprefix("kind:")
        return (f"{target} never asked you for {thing}. Getting something for someone is only for what they asked for "
                f"(or a request they posted); if you need {thing} yourself, get it for yourself.")

    def _await_step(self, state: AgentState, args: List[str], *, instant: bool = False) -> Optional[Dict[str, Any]]:
        """计划走到"等那笔约定办成"（contract_types.await_specs）：
          办成了 → 这步过去，接着做下一步；
          还开着 → 后面的步骤记成在等这笔的打算（同成交后那样），这件事先放下，她去做别的；
          撤了 / 作废了 → 当这步做不成，重新规划（规划器里没有它了，会另想办法）。"""
        import contract_types

        if len(args) >= 3:  # 这份计划里成交的那笔：(对方, 目标) 找成交时记下的 id
            refused = state.asked_no.pop((str(args[1]), str(args[2])), None)
            if refused is not None:  # 托的人没答应：重新规划（这段时间不会再规划去托他这件事）
                state.replan_reason = state.plan_error = refused
                state.status = "failed"
                return None
            deal_id = state.made_deals.get((str(args[1]), str(args[2])), "")
        else:  # 早先就成交了的
            deal_id = str(args[1]) if len(args) > 1 else ""
        try:
            status = contract_types.await_status(self.world, state.agent.name, deal_id)
        except Exception as e:  # noqa: BLE001
            status = f"unknown ({e})"
        if status == "done":
            state.plan_index += 1
            if state.plan_index < len(state.current_plan or []):
                return self._start_next_step(state, instant=instant)
            self._plan_finished(state, "You got what you were waiting for.")
            return None
        if status == "open":
            rest = (state.current_plan or [])[state.plan_index + 1:]
            goal = dict(state.last_goal or {})
            if waits_on_deal(goal, rest) and self._block_on_deal(state, deal_id):
                self._log(state, "intent", f"Waiting on a deal before going on: {_goal_text(goal)}",
                          reason=", ".join(a for a, _ in rest[:3]))
            self._plan_finished(state, f"The rest of {_goal_text(goal)} waits until the deal comes through.")
            return None
        state.replan_reason = state.plan_error = f"The deal you were waiting on is {status}"
        state.status = "failed"
        return None

    def _ask_step(self, state: AgentState, action_name: str, args: List[str], *,
                  instant: bool = False) -> Optional[Dict[str, Any]]:
        """计划走到"托人办"（asking.py）：
          ask_help [她, 对方, 目标]：换成一次真的 talk，话题就是托他办这件事（聊完 _after_talk 看他答应没有）；
          post_request [她, 目标]：当场挂上委托板，计划到此为止，记成在等的打算（东西到手再接着做）。"""
        import asking
        import intents

        name = state.agent.name
        goal_json = str(args[-1]) if args else ""
        kind = asking.thing_of(goal_json)
        if action_name == asking.POST:
            import contract_types

            why = str((state.last_goal or {}).get("reason") or "")
            try:
                posted, said = contract_types.place(self.world, name, "", goal_json, now=self.sim_time, why=why,
                                                   sake=self._for_whom(state))
            except Exception as e:  # noqa: BLE001
                posted, said = None, f"Can't post a request: {e}"
            self._log(state, "todo" if posted else "decision", said)
            if posted is None:
                state.replan_reason = state.plan_error = said
                state.status = "failed"
                return None
            goal = dict(state.last_goal or {})
            try:
                intents.park(self.world, name, goal, missing=f"waiting for someone to bring {kind or 'it'} "
                             "(you posted it on the job board)", now=self.sim_time)
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] park after post {name}: {e}")
            self._plan_finished(state, f"You posted a request for {kind or 'it'}; someone may bring it.")
            return None
        other = str(args[1]) if len(args) > 1 else ""
        here = str(state.agent.location or "")
        if not other or not here:
            state.replan_reason = state.plan_error = "Nobody to ask"
            state.status = "failed"
            return None
        words = f"get me {kind or 'something'}" if asking.is_thing(goal_json) else f"help with {kind}"
        asking.set_topic(self.world, name, other, words, now=self.sim_time,
                         ask=goal_json, kind=kind, need=self._needed_by(state), sake=self._for_whom(state))
        state.current_plan[state.plan_index] = (act("converse"), [name, other, here])
        return self._start_next_step(state, instant=instant)

    def _for_whom(self, state: AgentState) -> str:
        """她手上这件事是为了替谁办的（deps.sake）。"""
        import deps

        try:
            return deps.sake(self.world, state.agent.name, _todo_key_of(state.last_goal))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] for whom {state.agent.name}: {e}")
            return ""

    def _needed_by(self, state: AgentState) -> Optional[float]:
        """她手上这件事是答应了别人、说好了时间的：托人弄的东西最晚什么时候得到手（留一个钟头自己去办）。"""
        import todos
        import when

        try:
            t = todos.by_key(self.world, state.agent.name, _todo_key_of(state.last_goal))
            win = when.window(t) if t else None
            return win[1] - when.HOUR if win and win[1] - when.HOUR > self.sim_time else None
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] needed by {state.agent.name}: {e}")
            return None

    def talk_plan(self, name: str) -> Optional[Tuple[List[Any], Dict[str, Any]]]:
        """name 眼下打算做的（talk_tags.py）：为了聊天放下的那份，没有就是手上剩下的步骤。"""
        state = self.get_agent_state(name)
        if state is None or self._is_player(state):
            return None
        at = (state.current_plan or [])[state.plan_index:state.plan_index + 1]
        if state.set_aside is not None and at and at[0][0] == act("converse"):
            return state.set_aside
        return (list(state.current_plan[state.plan_index:]), dict(state.last_goal or {})) if state.current_plan else None

    def _drop_bare_plan(self, state: Optional[AgentState]) -> None:
        """聊完知道要去的地方已经没得采了（或让给别人了）：不白跑，重新想。"""
        if state is None or not state.current_plan or state.pending_action is not None and not state.pending_action.hold \
                or self._is_player(state):
            return
        import talk_tags

        try:
            node, kind = talk_tags.bare_ahead(self.world, state.agent.name, state.current_plan[state.plan_index:],
                                              str(state.agent.location or ""))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] bare plan {state.agent.name}: {e}")
            return
        if node:
            self._log(state, "decision", f"Not going to {node} after all: no {kind} to be had there")
            self._plan_finished(state, f"You heard there is no {kind} to be had at {node} now.")

    def _after_talk(self, state: AgentState, other: str, lines: List[Dict[str, Any]], *, sure: bool = False,
                    taught: bool = False) -> None:
        """她找 other 聊完：来说的话题说到了没有；是来托他办事的，看他答应没有（对话里成了一笔约定）。
        sure：这段话是标签写成的（talk_tags.py），话题一定说到了，问的也已经答了
        （taught：答出了她原来不知道的）。"""
        import asking

        name = state.agent.name
        spoke = self.mode == "voice" and any(ln.get("speaker") == other and ln.get("text") for ln in lines)
        try:
            about = asking.topic_of(self.world, name) or {}
            got = asking.after_talk(self.world, name, other, lines, now=self.sim_time,
                                    sure=sure)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] after talk {name}: {e}")
            return
        if not got:
            return
        if got.get("about") and got.get("kept") and self._rule_based(state):  # 没有台词的，当说到了
            asking.clear_topic(self.world, name)
            got.update(raised=True, kept=False)
        if got.get("about") and not got.get("kept"):
            self._asked_around(state, other, got, answered=sure or spoke, taught=taught)  # 大模型替他答了：说了什么算什么
        if not got["ask"]:
            if got["raised"]:
                self._log(state, "done", f"Talked with {other} about: {got['topic']}")
                import todos  # 答应过回来告诉他的：说到了就办成了，当场了结

                if todos.on_talked(self.world, name, other):
                    self._settle_done_todos(state)
            elif got.get("kept"):
                self._log(state, "decision", f"Didn't get to talk with {other} about: {got['topic']}")
            return
        kind = got["kind"] or "it"
        deal_id = asking.deal_from_talk(self.world, name, other, got["kind"], since=float(about.get("since") or 0),
                                        goal=got["ask"])
        if deal_id:
            state.made_deals[(other, got["ask"])] = deal_id
            self._log(state, "todo", f"{other} agreed to get you {kind}")
            self._link_deal(state, deal_id)
            return
        import contract_types
        import purpose

        asked = contract_types.parse_goal(got["ask"])
        if asked and all(purpose.believes(self.world, name, c) for c in asked):
            nxt = (state.current_plan or [])[state.plan_index:state.plan_index + 1]
            if nxt and nxt[0][0] == "await_deal" and list(nxt[0][1])[1:3] == [other, got["ask"]]:
                state.current_plan.pop(state.plan_index)  # 当场就给了：不用等
            self._log(state, "done", f"{other} gave you {kind}")
            return
        if asking.lent(self.world, name, asked):  # 肯借：照"去跟主人拿"重新排
            state.asked_no[(other, got["ask"])] = f"{other} lets you use {kind}: get it from them"
            self._log(state, "todo", f"{other} agreed to let you use {kind}")
            return
        asking.note_refused(self.world, name, other, got["kind"], now=self.sim_time)
        state.asked_no[(other, got["ask"])] = f"{other} didn't agree to get you {kind}"
        self._log(state, "decision", f"{other} didn't agree to get you {kind}")

    def _asked_around(self, state: AgentState, other: str, got: Dict[str, Any], *, answered: bool = False,
                      taught: bool = False) -> None:
        """她去打听一类东西，问完了：有没有问出什么（记下来，没用的不再去问）；为它记的那一步了结，卡着的事接着想。"""
        import leads

        name, kind = state.agent.name, str(got["about"])
        useful = False
        try:
            if self._rule_based(state) and not answered:  # 不用大模型时没有人真的回话：对方知道什么就照实说
                for note in leads.tell_all(self.world, other, name, kind, t=self.sim_time):
                    self._log(state, "event", f"{other} told you: {note}")
            useful = taught or leads.told_by(self.world, name, other) != got.get("told")
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] told {name}: {e}")
        try:  # 不管问出什么没有都记上问过了，不然会一直去问同一个人
            b = self.get_agent_state(other)
            # 玩家随口打的字认不全，不算他没用；可也记上问过了，一天内不再拿同一件事缠着他
            leads.asked(self.world, name, other, kind, t=self.sim_time,
                        useful=useful or (b is not None and self._is_player(b)))
            self._close_ask(name, other, "done")
            import ambition

            ambition.asked(self.world, name, other, kind)
            if not useful:
                self._log(state, "decision", f"{other} couldn't help with: {got['topic']}")
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] asked around {name}: {e}")

    def _close_ask(self, name: str, other: str, status: str) -> None:
        import todos

        for t in todos.load(self.world, name):
            g = t.get("goal") or {}
            if g.get("about") and g.get("target_entity") == other and t.get("source") == "bridge":
                todos.close(self.world, name, todos.key(t), status=status)

    def _not_there(self, state: AgentState) -> bool:
        """她去找人，走到以为那人在的地方，他不在（刚看过一圈）：别对着空气说话，这一步作罢，另想办法。
        有话要说的，记成卡着的事：接着去打听他在哪（leads.py，对象就是这个人）。"""
        goal = state.last_goal or {}
        if goal.get("goal") != "Gain information" or not state.current_plan:
            return False
        import leads

        name, other = state.agent.name, str(goal.get("target_entity") or "")
        try:
            known, at = leads.whereabouts(self.world, name, other)
            if not known or at:
                return False
            if goal.get("about"):
                self._close_ask(name, other, "cancelled")
            elif not self._is_player(state):
                self._park_intent(state, dict(goal))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] not there {name}: {e}")
            return False
        self._log(state, "decision", f"{other} isn't here any more: {_goal_text(goal)}")
        state.current_plan = None
        state.plan_index = 0
        state.status = "idle"
        state.last_goal = None
        state.decision_cooldown_until = self.sim_time
        if self.trigger_driven:
            from triggers import Trigger

            self._push_triggers(state, [Trigger("event", "plan_failed", f"{other} isn't here any more.",
                                                STUCK_TRIGGER_PRIORITY, self.sim_time)])
        return True

    def _look_again(self, state: AgentState) -> bool:
        """计划只排到走到远处那个地方（engine 以 goal_planner.LOOK 结尾：远处的东西是信念、不一定还在）：
        到了。这一段路办完，目标还在清单上，下次决策前 _resume_intent 按亲眼看到的展开下一段（东西不在了就另想办法）。
        不当作做完了（不 complete_current_goal、不放下打算）。返回是不是这样收的尾。"""
        from goal_planner import LOOK

        if not str(state.plan_engine or "").endswith(LOOK):
            return False
        import intents

        name = state.agent.name
        goal = dict(state.last_goal or {})
        here = (state.current_plan or [((), [""])])[-1][1][-1] if state.current_plan else ""
        if self._routine_only(state) or self._is_player(state) or goal.get("source") in intents.PASSING:
            parked = True  # 日程 / 饿了会再给出同一件事，那时从这里重新规划
        else:
            try:
                import deps

                k = intents.ensure(self.world, name, goal, now=self.sim_time)
                if k:
                    deps.end_leg(self.world, name, k, here, intents.sign(self.world, name, here))
                parked = bool(k)
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] look again {name}: {e}")
                parked = False
        if not parked:
            return False  # 记不成打算（目标不该记）：照做完了收尾
        self._log(state, "intent", f"Here now: {here}. Looking around before going on", reason=_goal_text(goal))
        state.current_plan = None
        state.plan_index = 0
        state.status = "idle"
        state.decision_cooldown_until = self.sim_time  # 马上接着想，不等冷却
        state.replan_reason = f"arrived at {here}"
        if getattr(self, "trigger_driven", False):  # 大模型模式只在有触发器时才想：不推这个，她会在原地干站着
            from triggers import Trigger

            self._push_triggers(state, [Trigger("event", "leg_done", f"You have come to {here}, on the way to: "
                                                f"{_goal_text(goal)}.", 0.4, self.sim_time)])
        self._sync_quest_ui(state)
        return True

    def _plan_finished(self, state: AgentState, said: str) -> None:
        """计划到此为止（等着的约定接手了后面的事）：同做完一份计划那样收尾。"""
        if self.verbose:
            print(f"[DONE] [{state.agent.name}] {said}")
        state.agent.complete_current_goal()
        if self.trigger_driven:
            from triggers import Trigger

            self._push_triggers(state, [Trigger("event", "plan_done", said, 0.4, self.sim_time)])
        state.current_plan = None
        state.plan_index = 0
        state.status = "idle"
        state.decision_cooldown_until = self.sim_time + self.decision_cooldown
        state.replan_reason = None
        self._sync_quest_ui(state)

    def _goal_came_through(self, state: AgentState) -> bool:
        """这份计划要的结果，半路上已经有了（东西有人送来了）：剩下的步骤白做。
        从计划开始时算起：那时候就成立的不算。清单上的按清单上现在写的目标看（约定里要几件会变）。"""
        import purpose
        import todos

        plan, goal = state.current_plan, dict(state.last_goal or {})
        if not plan or goal.get("goal") not in purpose.RESULTS + purpose.STEPS:
            return False
        name = state.agent.name
        try:
            if goal["goal"] in purpose.STEPS:  # 跟着线索去问、去看：想弄成的事已经成了，就不用去了
                if state.plan_from is None or state.plan_from[0] is not plan:
                    state.plan_from = (plan, purpose.clue_for(self.world, name, goal))
                    return False
                return bool(state.plan_from[1]) and not self._is_player(state) \
                    and purpose.settled(self.world, name, state.plan_from[1])
            if self._is_player(state):
                return False
            key = str(goal.get("todo_key") or "")
            mine = next((t for t in todos.load(self.world, name) if todos.key(t) == key), None) if key else None
            if mine is not None and mine.get("goal") and not goal.get("prep"):  # 先备好的那步：目标是到自己手上
                goal = dict(mine["goal"])
            if state.plan_from is None or state.plan_from[0] is not plan:
                before = purpose.had(self.world, name, goal)
                state.plan_from = (plan, purpose.reached(self.world, name, goal, before), before)
                return False
            _, already, before = state.plan_from
            return not already and purpose.reached(self.world, name, goal, before)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] came through {name}: {e}")
            return False

    def _stop_no_need(self, state: AgentState) -> None:
        """要的已经有了：剩下的步骤不做，去托人的话也不用说了；照办成了收尾。"""
        import asking

        name = state.agent.name
        self._log(state, "todo", f"No need to go on: {_goal_text(state.last_goal)} (it has already come through)")
        if (asking.topic_of(self.world, name) or {}).get("ask"):
            asking.clear_topic(self.world, name)
        state.waiting_for = None
        self._drop_done_intent(state)
        self._end_bridge(state, done=True)
        self._settle_done_todos(state)
        self._plan_finished(state, f"No need any more: what you wanted from it has already come about ({_goal_text(state.last_goal)}).")

    def _todo_withdrawn(self, state: AgentState) -> bool:
        """她正替清单上的一条办着，那条却被撤了（约定作废、托她的人不要了）：计划停下，不接着做（别白交东西）。"""
        import contracts
        import todos

        key = str((state.last_goal or {}).get("todo_key") or "")
        if not key:
            return False
        name = state.agent.name
        try:
            mine = next((t for t in todos.load(self.world, name) if todos.key(t) == key), None)
            if mine is not None:
                if not mine.get("aside"):
                    return False
                state.current_plan = None  # 先放下了：停下来，想想接着做什么
                state.plan_index = 0
                state.status = "idle"
                state.decision_cooldown_until = 0.0
                return True
            rows = self.world.run_query("MATCH (c:Contract {to: $w, key: $k}) RETURN c.status AS s "
                                        "ORDER BY c.since DESC LIMIT 1", w=name, k=key) or []
        except Exception:  # noqa: BLE001
            return False
        st = str(rows[0].get("s") or "") if rows else ""
        if st not in ("cancelled", "withdrawn", "dropped", "broken"):
            return False  # 办成了（拿掉了）或者查不到：照常
        self._log(state, "todo", f"Stopped: {_goal_text(state.last_goal)} (no longer wanted)")
        state.current_plan = None
        state.plan_index = 0
        state.status = "idle"
        state.decision_cooldown_until = 0.0
        return True

    def _new_deal_steps(self, state: AgentState, clock: str) -> List[Any]:
        """别人刚托给她的一步（约定里轮到她的、点的单）：叫醒她一次（上班中也叫：working 的 wake_priority 是 0.8）。
        不叫的话，正在班上的人要等班上完才看得到清单，托她的人一直干等。"""
        import todos
        from triggers import Trigger

        if self._is_player(state) or not self.trigger_driven:
            return []
        try:
            items = [t for t in todos.load(self.world, state.agent.name) if t.get("for")]
        except Exception:  # noqa: BLE001
            return []
        # 约了几日几点、还没到点的不算见过：快到点时当新来的叫醒她一次
        # 约好几点交东西、该先去备的：另记一个「|prep」，进备货的时段时也叫醒一次
        name = state.agent.name
        prep = {todos.key(t) + "|prep": t for t in items if todos.prep_now(self.world, name, t, self.sim_time)}
        keys = {todos.key(t) for t in items if not todos.too_early(t, self.sim_time)} | set(prep)
        if state.seen_todos is None:  # 第一次看：开局就在清单上的不算新来的
            state.seen_todos = keys
            return []
        # 新记上的、现在就能办的（还没轮到 / 在等东西的那条记作见过了：轮到时另有叫醒）
        fresh = [t for t in items if todos.key(t) not in state.seen_todos and todos.doable_now(t, self.sim_time)]
        fresh += [dict(t, _prep=True) for k, t in prep.items() if k not in state.seen_todos]
        state.seen_todos = keys

        def _say(t: Dict[str, Any]) -> str:
            if t.get("_prep"):
                return (f"{clock}: get it ready — you told {t['for']} you would {todos.text(t)}, "
                        f"{todos.when_text(t, self.sim_time)}.")
            if todos.due_at(t) is not None:
                return (f"{clock}: time to {todos.text(t)} — you told {t['for']} you would, "
                        f"{todos.when_text(t, self.sim_time)}.")
            return f"{clock}: {t['for']} is counting on you: {todos.text(t)} (now on your to-do list)."

        return [Trigger("event", "todo_new", _say(t), 0.85, self.sim_time, data={"todo": todos.key(t)})
                for t in fresh[:2]]

    def _todo_not_now(self, state: AgentState, args: Any) -> str:
        """选了清单上的一条、却办不了：还没轮到 / 在等东西（说清楚为什么，日志里不写成"没有这一条"）。"""
        import deps
        import todos

        try:
            items = todos.listed(todos.load(self.world, state.agent.name))
            t = todos._numbered(items, list(args or []))
        except Exception:  # noqa: BLE001
            return ""
        if t is None:
            return ""
        if deps.blocked(t):
            return f"To-do {args[0]} has to wait: {deps.wait_lines(self.world, state.agent.name, t)}"
        if t.get("waiting"):
            return f"To-do {args[0]} isn't up yet: {t['waiting']}"
        if todos.too_early(t, self.sim_time):
            if todos.prep_goal(t, state.agent.name) is not None:
                return (f"To-do {args[0]} is booked {todos.when_text(t, self.sim_time)}: "
                        "you have it ready, or it is too early to get it ready")
            return f"To-do {args[0]} is booked {todos.when_text(t, self.sim_time)}: not yet"
        return ""

    def _link_deal(self, state: AgentState, deal_id: str) -> None:
        """她为清单上的一条成交了一笔（托人、点单）：子约定记上为谁办，那条等它（deps.link）。
        挂上去会太深、或者绕回来了：当场撤掉这笔（不算谁违约），这步重新规划。"""
        import deals
        import deps

        todo_key = str((state.last_goal or {}).get("todo_key") or "")
        if not todo_key:
            return
        name = state.agent.name
        try:
            why = deps.link(self.world, name, todo_key, deal_id)
            if why:
                d = deals.load(self.world, deal_id) or {}
                started = d.get("status") != deals.OPEN or any(
                    t.get("state") == deals.DONE for t in d.get("terms") or [] if t.get("kind") == "goal")
                if not started:  # 已经当场交了货的不撤（撤了钱退、东西却留着）：只是不挂
                    deals.call_off(self.world, deal_id, name, why=why)
                    self._log(state, "decision", f"Called off the deal: {why}")
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] link deal {name}: {e}")

    def _block_on_deal(self, state: AgentState, deal_id: str) -> bool:
        """计划走到等一笔约定（她托出去的、或者别人答应给她的东西）：让清单上那条等它（还没在清单上就记上），
        等到了 deps.sweep 叫醒她。返回记上没有。"""
        import deps
        import intents

        if not deal_id:
            return False
        name = state.agent.name
        try:
            import deals

            fresh = not _todo_key_of(state.last_goal)
            todo_key = intents.ensure(self.world, name, dict(state.last_goal or {}), now=self.sim_time)
            if not todo_key:
                return False
            state.last_goal = dict(state.last_goal or {}, todo_key=todo_key)
            if fresh and deal_id in state.made_deals.values():
                self._link_deal(state, deal_id)  # 这份计划里她自己成交的：挂在这件事下面
            d = deals.load(self.world, deal_id) or {}
            kind = "sub" if (d.get("parent") or {}).get("todo") == todo_key else "promise"
            deps.block(self.world, name, todo_key, {"deal": deal_id, "for": name}, kind=kind)
            return True
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] block on deal {name}: {e}")
            return False

    def _bridge(self, state: AgentState, stuck: Dict[str, Any], res: Any) -> Any:
        """清单上的一条卡住了、她先去补一步（挣钱、读、去看）：记成自己给自己的一条，原来那条等它办完。"""
        import deps
        import todos

        if not stuck or res is None or not getattr(res, "goal_data", None):
            return res
        try:
            import intents

            todo_key = intents.find(self.world, state.agent.name, stuck)
            if not todo_key:
                return res
            t = deps.add_bridge(self.world, state.agent.name, todo_key, dict(res.goal_data), now=self.sim_time,
                                why=str(res.goal_data.get("reason") or ""))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] bridge {state.agent.name}: {e}")
            return res
        if t is not None:
            res.goal_data = dict(res.goal_data, todo_key=todos.key(t))
            self._log(state, "todo", f"First, a step of my own: {todos.text(t)}", reason=f"so I can go on with a to-do")
        return res

    def _ask_stuck(self, state: AgentState, goal: Dict[str, Any], res: Any) -> None:
        """刚卡住、又没有线索可跟：下次决策时让她自己先想想怎么办（不打断手上正在做的）。"""
        import intents
        from triggers import Trigger

        if self.trigger_driven and not self._is_player(state):
            why = intents.short({"missing": str(getattr(res, "reason", "") or "no plan"),
                                 "gaps": list(getattr(res, "gaps", None) or [])})
            self._push_triggers(state, [Trigger(
                "event", "intent_stuck", f"You can't {_goal_text(goal)} yet: {why}. What will you do about it?",
                STUCK_TRIGGER_PRIORITY, self.sim_time)])

    def _park_intent(self, state: AgentState, goal: Dict[str, Any], *, ask: bool = True) -> Any:
        """大模型想做的事这一拍做不成（不是已经成了）：记成打算，找到线索再接着做。
        新记下的：推一个触发器，下次决策时她会先想想怎么补上（不打断手上正在做的）；
        ask=False：先不问，调用方看有没有线索可跟（没有再 _ask_stuck）。
        返回这次的评估（带 gaps），没记就返回 None。"""
        import intents
        from goal_feasibility import assess_goal

        name = state.agent.name
        try:
            target, bad = sanitize_goal_target(self.world, name, str(goal.get("goal") or ""), goal.get("target_entity"))
            if bad:
                return None  # 目标本身写错了（没这个东西 / 不是人），不是缺线索
            if target and target != goal.get("target_entity"):
                goal = dict(goal, target_entity=target)  # 按规划时的说法记（水龙头 → kind:water），做成了才对得上号
            res = assess_goal(self.world, name, goal, engines=self.plan_engines)
            if getattr(res, "already_satisfied", False) or (res.ok and res.plan):
                return None
            missing = str(res.reason or "no plan")
            gaps = list(getattr(res, "gaps", None) or [])
            from knowledge import mark

            if intents.park(self.world, name, goal, missing=missing, now=self.sim_time, gaps=gaps,
                            mark=mark(self.world, name)):
                self._log(state, "intent", f"Can't yet: {_goal_text(goal)}", reason=missing)
                if ask:
                    self._ask_stuck(state, goal, res)
                else:
                    res.newly_stuck = True
            return res
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] park intent {name}: {e}")
            return None

    def _earn_first(self, state: AgentState, parked: Any) -> Any:
        """做不成是因为钱不够、委托板上又有她做得了的有偿委托：先接下来挣钱（原来的事记在打算里，
        钱够了 resume 会接着做）。返回那件委托的评估；没有就 None。

        算账再接：净得 = 报酬（他现在付得出的）+ 计划本身的得失（planner/ledger.py：花的钱、交出 / 用掉的
        自己的东西）。不赚的不接；几件都赚就挑每步赚得最多的。"""
        from goal_feasibility import assess_goal

        name = state.agent.name
        best: Optional[Tuple[float, float, Any, Dict[str, Any], str]] = None
        for gap in getattr(parked, "gaps", None) or []:
            if gap.get("kind") != "money":
                continue
            short = float(gap.get("what") or 0)
            for goal in (gap.get("next") or [])[:EARN_JOBS_TRIED]:
                goal = dict(goal or {})
                if not goal:
                    continue
                try:
                    res = assess_goal(self.world, name, goal, engines=self.plan_engines)
                except Exception:  # noqa: BLE001
                    continue
                if not (res.ok and res.plan and not res.already_satisfied):
                    continue
                led = getattr(res, "ledger", None)
                steps = max(1, led.steps if led is not None else len(res.plan))
                if goal.get("reward") is None:
                    # 旧存档里记下的缺口没写报酬：只知道是有偿的（缺口里只列给钱的），那就只看计划本身亏不亏
                    net = led.net if led is not None else 0.0
                    why = f"{short:g} cash short; pays something" + (f", {led.text()}" if led is not None else "")
                    if net >= 0:
                        net = max(net, 1.0)
                else:
                    net = float(goal["reward"]) + (led.net if led is not None else 0.0)
                    why = f"{short:g} cash short; pays {float(goal['reward']):g}" + \
                        (f", {led.text()}" if led is not None else "")
                if net <= 0:
                    self._log(state, "intent", f"Not worth it: {_goal_text(goal)}", reason=f"{why} → {net:+g}")
                    continue
                if best is None or net / steps > best[0]:
                    best = (net / steps, net, res, goal, why)
        if best is None:
            return None
        _, net, res, goal, why = best
        self._log(state, "intent", f"Earning first: {_goal_text(goal)}", reason=f"{why} → {net:+g}")
        return res

    def _stuck_before(self, state: AgentState, besides: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], Any]]:
        """清单上早先就卡着、又不在等什么的事：[(目标, 带 gaps 的东西)]，给 _follow_lead 用。"""
        from types import SimpleNamespace

        import deps
        import intents

        if self._is_player(state) or self._routine_only(state):
            return []
        try:
            return [(it["goal_data"], SimpleNamespace(gaps=it["gaps"]))
                    for it in intents.load(self.world, state.agent.name)
                    if it["gaps"] and not deps.blocked(it) and it["goal_data"] not in besides]
        except Exception:  # noqa: BLE001
            return []

    def _follow_lead(self, state: AgentState, parked: Any) -> Any:
        """卡住的事的缺口里有现在就能做的一步：读一样没读过的东西；去问最有关的人、去看最有关的地方（leads.py 排好的先后）。
        哪一步做不了，先看它自己卡在哪（要去看的地方也过不去，就去打听那扇门），只往下追一层，再试后面的。
        返回那一步的评估；没有就 None。只是线索，不保证读了 / 去了就做得成。
        固定的先后，只在没有大模型替她拿主意时用；有的话线索列在清单上由她自己挑（todos.lines）。"""
        import leads
        from goal_feasibility import assess_goal

        name = state.agent.name
        seen: List[Tuple[Any, Any, Any]] = []

        def attempt(goals: List[Dict[str, Any]], deeper: bool) -> Any:
            for goal in goals:
                key = (goal["goal"], goal["target_entity"] or goal.get("ask_from"), str(goal.get("args")))
                if key in seen:
                    continue
                seen.append(key)
                try:
                    res = assess_goal(self.world, name, goal, engines=self.plan_engines)
                except Exception:  # noqa: BLE001
                    continue
                if res.already_satisfied:
                    continue
                if res.ok and res.plan:
                    self._log(state, "intent", f"Following a lead: {_goal_text(goal)}", reason=goal["reason"])
                    return res
                # 说得出缘由的才往下追；没读过的东西上一层的单子里已经有，没头绪地乱走不算线索
                below = [g for g in getattr(res, "gaps", None) or [] if g.get("why")] if deeper else []
                found = attempt(leads.goals(below, LEADS_TRIED), False)
                if found is not None:
                    return found
            return None

        gaps = getattr(parked, "gaps", None) or []
        if self._rule_based(state) and self.mode != "voice" and self.talk_style == "free":  # 不用标签又没有大模型，就没有人能答应：不去托，照旧打听
            gaps = [g for g in gaps if g.get("kind") != "helper"]
        return attempt(leads.goals(gaps, LEADS_TRIED), True)

    def _picked_lead(self, state: AgentState, picked: Any) -> Any:
        """大模型这拍选的，正好是清单上哪件卡住的事列出来的一条路：挂到那件下面，办完了接着做那件。"""
        import deps
        import intents
        import leads

        if picked is None or picked.already_satisfied or (picked.goal_data or {}).get("source") != "llm":
            return picked
        try:
            for it in intents.load(self.world, state.agent.name):
                if deps.blocked(it):
                    continue
                for goal in leads.goals(it["gaps"]):
                    if leads.same_step(goal, picked.goal_data):
                        if goal.get("ask_from"):  # 去托人：按托人那样走，答应了才会等他
                            from goal_feasibility import assess_goal

                            res = assess_goal(self.world, state.agent.name, goal, engines=self.plan_engines)
                            if not (res.ok and res.plan):
                                continue
                            picked = res
                        if goal.get("about"):  # 去打听的：问的是什么跟着线索走，话怎么说由她
                            picked.goal_data = dict(goal, **{k: v for k, v in picked.goal_data.items() if v})
                        return self._bridge(state, it["goal_data"], picked)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] picked lead {state.agent.name}: {e}")
        return picked

    def _post_request(self, state: AgentState, kind: str, why: str) -> None:
        from job_board import post

        try:
            req = post(self.world, state.agent.name, kind, at=self.sim_time, reason=why, sake=self._for_whom(state))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] request {state.agent.name}: {e}")
            return
        if not req:
            return
        pay = f", paying {req['reward']} cash" if req["reward"] else ""
        text = f"{state.agent.name} is asking for {kind}{pay}."
        self._log(state, "event", f"Posted a request: need {kind}{pay}", reason=why)
        # 公告：所有人（包括玩家）都听得到，谁能帮就来
        self._record_announcements({"events": [{"type": "announce", "text": text}]})

    def _rule_based(self, state: AgentState) -> bool:
        """这个人这一拍不用大模型做决策：规则模式，或者他本来就是只照日程的 NPC。"""
        return self.force_mock or self._routine_only(state)

    def _rule_based_name(self, agent: AgentProfile) -> bool:
        state = self.get_agent_state(agent.name)
        return self.force_mock if state is None else self._rule_based(state)


    def _is_player(self, state: AgentState) -> bool:
        row = self._person_flags(state)
        if not row:
            return False
        return bool(row.get("is_player")) or str(row.get("role") or "") == "player"

    def _is_dead(self, state: AgentState) -> bool:
        row = self._person_flags(state)
        if not row:
            return True
        return bool(row.get("dead")) or int(row.get("hp") or 0) <= 0

    def run_turn(
        self,
        *,
        auto_plan: bool = True,
        characters: Optional[List[str]] = None,
        include_player: bool = False,
    ) -> Dict[str, Any]:
        """兼容旧回合 API：一次 tick，动作立即完成（instant）。"""
        return self.tick(
            1.0,
            auto_plan=auto_plan,
            characters=characters,
            instant=True,
            include_player=include_player,
        )

    def tick(
        self,
        dt: float = 0.25,
        *,
        auto_plan: bool = True,
        characters: Optional[List[str]] = None,
        instant: bool = False,
        include_player: bool = False,
        max_decisions_per_tick: Optional[int] = None,
    ) -> Dict[str, Any]:
        # 一拍内各角色反复读同样的图数据；写操作会自动让缓存失效
        read_cache = getattr(self.world, "read_cache", None)
        with read_cache() if read_cache else nullcontext():
            return self._tick(
                dt,
                auto_plan=auto_plan,
                characters=characters,
                instant=instant,
                include_player=include_player,
                max_decisions_per_tick=max_decisions_per_tick,
            )

    def _tick(
        self,
        dt: float,
        *,
        auto_plan: bool,
        characters: Optional[List[str]],
        instant: bool,
        include_player: bool,
        max_decisions_per_tick: Optional[int],
    ) -> Dict[str, Any]:
        try:  # 关系档案的总结：规则档不调大模型；规则 + 大模型说话那档由它写，但规则不看它给的称呼
            import dossier

            dossier.configure(use_llm=self.mode != "rules", names=self.mode == "llm")
        except Exception:  # noqa: BLE001
            pass
        # 时间停住：玩家正在和人聊天，或钩子要停（比如一局里的对决：等玩家做选择）
        held = self.time_held()
        if held:
            return {"turn": self.tick_count, "tick": self.tick_count, "sim_time": self.sim_time,
                    "world": {}, "agents": [], "held": held}
        self.sim_time += max(0.0, float(dt))
        self.tick_count += 1
        self.turn_count = self.tick_count
        world_report: Dict[str, Any] = {}
        try:
            from world_systems import tick_world_systems

            world_report = tick_world_systems(
                self.world, float(dt), self.sim_time, memory=self.memory, people=self.active_people
            ) or {}
        except Exception as e:
            if self.verbose:
                print(f"[WARN] world_systems: {e}")
        self._record_announcements(world_report)
        self._rules_step()
        self._economy_step()
        self._run_hooks()
        if self.verbose:
            print(f"\n{'=' * 60}")
            clock = world_report.get("clock") or f"t={self.sim_time:.2f}"
            print(f"[TICK] #{self.tick_count} {clock} dt={dt}")
            alerts = world_report.get("alerts") or []
            if alerts:
                a0 = alerts[0]
                print(f"   script alert: [{a0.get('signal')}] {a0.get('item')}: {a0.get('message')}")
            print(f"{'=' * 60}\n")

        results = {
            "turn": self.tick_count,
            "tick": self.tick_count,
            "sim_time": self.sim_time,
            "world": world_report,
            "agents": [],
        }
        targets = self.agents
        if characters is not None:
            char_set = set(characters)
            targets = [s for s in self.agents if s.agent.name in char_set]
        if self.active_people is not None:  # 远近分级：离玩家远的人这一拍不动（agent/lod.py）
            targets = [s for s in targets if s.agent.name in self.active_people]

        if auto_plan:
            for state in targets:
                if state.agent.name in self._inflight:
                    continue
                if not self._may_auto_plan(state, include_player=include_player):
                    continue
                try:
                    self._scan_triggers(state, world_report.get("alerts") or [])
                except Exception as e:
                    if self.verbose:
                        print(f"[WARN] trigger scan {state.agent.name}: {e}")

        # 两阶段：先推进所有到期动作/计划步骤，再做决策。
        # 避免某个角色的 LLM/PDDL 卡住整拍，导致其他人的 move 永远完不成。
        by_name: Dict[str, Dict[str, Any]] = {}
        for state in targets:
            if state.agent.name in self._inflight:
                continue
            try:
                by_name[state.agent.name] = self._process_agent_tick(
                    state,
                    auto_plan=False,
                    instant=instant,
                    include_player=include_player,
                )
            except Exception as e:
                if self.verbose:
                    print(f"[ERR] Agent {state.agent.name} tick failed: {e}")
                state.status = "failed"
                # 防止执行异常后 pending 永远挂起
                if state.pending_action and self.sim_time >= state.pending_action.completes_at:
                    state.pending_action = None
                    state.sim_busy_until = 0.0
                by_name[state.agent.name] = {
                    "agent": state.agent.name,
                    "error": str(e),
                }

        # 刚落地的动作可能让别人的计划失效：先通知 / 打断他们，本拍就能重规划
        self._flush_conflicts()

        if auto_plan:
            limit = self.plan_workers if max_decisions_per_tick is None else max(0, int(max_decisions_per_tick))
            if not instant and self.plan_workers > 1:
                # 后台还在算的占着线程；没有空位就这拍不派新决策（_pick_deciders 的 limit=0 是不限）
                free = self.plan_workers - len(self._inflight)
                limit = min(limit, free) if limit else free
                deciders = (
                    self._pick_deciders(targets, include_player=include_player, limit=limit)
                    if limit > 0
                    else []
                )
            else:
                deciders = self._pick_deciders(targets, include_player=include_player, limit=limit)
            by_name.update(self._run_decisions(deciders, instant=instant, include_player=include_player))
        self._flush_conflicts()

        results["agents"] = [by_name[s.agent.name] for s in targets if s.agent.name in by_name]
        return results

    def _pick_deciders(
        self,
        targets: List[AgentState],
        *,
        include_player: bool,
        limit: int,
    ) -> List[AgentState]:
        """本拍需要决策 / 重规划的角色（最多 limit 个；0 = 不限）。"""
        out: List[AgentState] = []
        for state in targets:
            if limit and len(out) >= limit:
                break
            if state.agent.name in self._inflight:
                continue
            if state.pending_action or self._engaged(state):
                continue
            if self.__dict__.get("_react_until", {}).get(state.agent.name, -1.0) > self.sim_time:
                continue  # 正在做规则给的反应（打 / 逃……）：反应说了算
            in_plan = bool(state.current_plan and state.plan_index < len(state.current_plan))
            # 第一轮里下一步预检失败（status=failed）的计划也要在这一轮重规划
            if in_plan and not self._wants_interrupt(state) and state.status != "failed":
                continue
            if not in_plan and not self._wants_decision(state):
                continue
            if not self._may_auto_plan(state, include_player=include_player):
                continue
            urgent = self._wants_interrupt(state) or in_plan
            if self.sim_time < state.replan_backoff_until and not urgent:
                continue
            if (
                self.sim_time < state.decision_cooldown_until
                and not state.is_interrupted
                and not urgent
            ):
                continue
            out.append(state)
        return out

    def _decide_one(self, state: AgentState, *, instant: bool, include_player: bool) -> Dict[str, Any]:
        try:
            return self._process_agent_tick(
                state,
                auto_plan=True,
                instant=instant,
                include_player=include_player,
            )
        except Exception as e:
            if self.verbose:
                print(f"[ERR] Agent {state.agent.name} decision tick failed: {e}")
            state.status = "failed"
            return {"agent": state.agent.name, "error": str(e)}

    def _run_decisions(
        self,
        deciders: List[AgentState],
        *,
        instant: bool,
        include_player: bool,
    ) -> Dict[str, Dict[str, Any]]:
        """各角色的决策 + PDDL 规划互不依赖，并行跑；每个线程只改自己的 AgentState。

        instant 模式下决策后会立刻执行动作（写世界），为避免两人同时改同一物品，仍串行。
        非 instant 模式只启动动作，真正落地在下一拍第一阶段串行完成，冲突由预检 + 重规划处理。
        """
        if instant or self.plan_workers <= 1:
            return {
                s.agent.name: self._decide_one(s, instant=instant, include_player=include_player)
                for s in deciders
            }
        # 慢的规划（ENHSP 子进程要 1–3 秒）不卡整拍：最多等 DECISION_WAIT_SEC，
        # 没做完的留在 _inflight，之后哪一拍做完了就在哪一拍收结果
        pool = self._pool()
        for s in deciders:
            self._inflight[s.agent.name] = (
                s,
                pool.submit(self._decide_one, s, instant=instant, include_player=include_player),
            )
        if DECISION_WAIT_SEC > 0:
            wait([f for _, f in self._inflight.values()], timeout=DECISION_WAIT_SEC)
        out: Dict[str, Dict[str, Any]] = {}
        for name, (_, f) in list(self._inflight.items()):
            if f.done():
                del self._inflight[name]
                out[name] = f.result()  # _decide_one 自己兜住异常
        return out

    def wait_decisions(self, timeout: Optional[float] = None) -> None:
        """等后台决策做完（存档 / 读档前调用，免得存下改了一半的 AgentState）；结果仍由下一拍收。"""
        if self._inflight:
            wait([f for _, f in self._inflight.values()], timeout=timeout)

    def close(self) -> None:
        self._inflight.clear()
        if self._plan_pool is not None:
            self._plan_pool.shutdown(wait=False)
            self._plan_pool = None
        self._talk_prefetch.clear()
        if self._talk_pool is not None:
            self._talk_pool.shutdown(wait=False)
            self._talk_pool = None
        if self._ambition_pool is not None:
            self._ambition_pool.shutdown(wait=False, cancel_futures=True)
            self._ambition_pool = None
            self._ambitions.clear()

    def run(self, max_turns: Optional[int] = None) -> Dict[str, Any]:
        limit = max_turns if max_turns is not None else self.max_turns
        game_result = {"total_turns": 0, "turns": [], "final_state": {}}
        while True:
            if limit and self.tick_count >= limit:
                if self.verbose:
                    print(f"\n[END] Reached max tick count {limit}, stopping")
                break
            turn = self.run_turn()
            game_result["turns"].append(turn)
            game_result["total_turns"] = self.tick_count
        game_result["final_state"] = {
            s.agent.name: {
                "location": s.agent.location,
                "hp": s.agent.hp,
                "plan_remaining": len(s.current_plan or []) - s.plan_index
                if s.current_plan
                else 0,
                "status": s.status,
                "sim_busy_until": s.sim_busy_until,
            }
            for s in self.agents
        }
        return game_result

    def _may_auto_plan(self, state: AgentState, *, include_player: bool) -> bool:
        if self._is_dead(state):
            return False
        if self._is_player(state) and not include_player:
            return False
        return True

    def _process_agent_tick(
        self,
        state: AgentState,
        *,
        auto_plan: bool = True,
        instant: bool = False,
        include_player: bool = False,
    ) -> Dict[str, Any]:
        agent = state.agent
        result: Dict[str, Any] = {
            "agent": agent.name,
            "character": agent.name,
            "phase": None,
            "goal": None,
            "action": None,
            "interrupted": False,
            "skipped": False,
            "sim_time": self.sim_time,
            "status": state.status,
        }
        can_plan = auto_plan and self._may_auto_plan(state, include_player=include_player)

        if not state.pending_action and self._state_gate(state):
            state.status = state.held_state or "idle"
            result["skipped"] = True
            result["reason"] = f"state:{state.held_state}"
            result["status"] = state.status
            return result

        if not auto_plan and not state.current_plan and not state.pending_action:
            result["skipped"] = True
            result["reason"] = "idle"
            state.status = "idle"
            return result

        agent.refresh_from_world()

        # 反应：挨打了 / 敌人就在眼前 → 先打或先逃（内容包规则 react/2，不等大模型）
        if (
            not instant
            and not self._is_player(state)
            and not self._is_dead(state)
            and self._may_auto_plan(state, include_player=include_player)
            and self._react_step(state)
        ):
            result["phase"] = "react"
            result["goal"] = state.last_goal
            result["status"] = state.status
            return result

        # 硬中断：死亡 / 极低 HP — 可取消进行中动作（不 apply）
        if self._hard_interrupt(state):
            result["interrupted"] = True
            result["phase"] = "hard_interrupt"
            if can_plan and not self._is_dead(state):
                self._failure_replan(state, reason=state.replan_reason or "Hard interrupt", instant=instant)
                result["goal"] = state.last_goal
            result["status"] = state.status
            return result

        # 软打断（规则模式）：日程换段 / 同地遇见他人 → 改计划（不取消进行中动作）
        # LLM 模式下这些都是触发器，交给 LLM 决策
        if (
            can_plan
            and self._rule_based(state)
            and not state.pending_action
            and not self._is_dead(state)
            and not self._engaged(state)
            and self._soft_opportunity_interrupt(state, instant=instant)
        ):
            result["interrupted"] = True
            result["phase"] = "opportunity_interrupt"
            result["goal"] = state.last_goal
            result["replan_reason"] = state.replan_reason
            result["status"] = state.status
            # 打断后立刻开跑新计划第一步
            if state.current_plan and state.plan_index < len(state.current_plan):
                started = self._start_next_step(state, instant=instant)
                if started:
                    result["phase"] = "started"
                    result["action"] = started
                    if instant and state.pending_action:
                        action_entry = self._complete_pending(state)
                        result["phase"] = "executing"
                        result["action"] = action_entry
                        result["success"] = action_entry.get("success") if action_entry else None
                        result["message"] = action_entry.get("message") if action_entry else None
            return result

        # 完成到期动作（搭话的台词还没写好就先站着等，不卡这一拍）
        if (
            state.pending_action
            and self.sim_time >= state.pending_action.completes_at
            and not self._awaiting_lines(state)
        ):
            result["phase"] = "completing"
            action_entry = self._complete_pending(state)
            result["action"] = action_entry
            result["success"] = action_entry.get("success") if action_entry else None
            result["message"] = action_entry.get("message") if action_entry else None
            if action_entry and action_entry.get("dialogue"):
                result["dialogue"] = action_entry["dialogue"]

            if state.last_action_result and not state.last_action_result.success:
                if can_plan:
                    self._failure_replan(
                        state,
                        reason=state.last_action_result.message,
                        instant=instant,
                    )
                    result["goal"] = state.last_goal
                    result["interrupted"] = True
                result["status"] = state.status
                return result

        # 仍在忙碌
        if state.pending_action and self.sim_time < state.pending_action.completes_at:
            state.status = "acting"
            result["skipped"] = True
            result["reason"] = "busy"
            result["phase"] = "acting"
            result["pending"] = state.pending_action.to_dict()
            result["busy_remaining"] = max(0.0, state.sim_busy_until - self.sim_time)
            result["status"] = state.status
            return result

        # 被叫住：等来找自己说话的人走过来
        if self._engaged(state):
            state.status = "waiting"
            result["skipped"] = True
            result["reason"] = "engaged"
            result["phase"] = "waiting"
            result["waiting_for"] = state.engaged_by
            result["status"] = state.status
            return result

        # 有剩余计划：步骤间隙若有紧急事件，先让 LLM 决定要不要改主意
        if (
            state.current_plan
            and state.plan_index < len(state.current_plan)
            and self._wants_interrupt(state)
        ):
            if not can_plan:
                state.status = "deciding"
                result["skipped"] = True
                result["reason"] = "awaiting_decision"
                result["status"] = state.status
                return result
            decided = self._decide_and_plan(state, instant=instant)
            result["decided"] = True
            result["interrupted"] = not decided.get("kept")
            result["goal"] = state.last_goal

        # 有剩余计划：启动下一步
        if state.current_plan and state.plan_index < len(state.current_plan):
            started = self._start_next_step(state, instant=instant)
            if started is None and state.current_plan:
                # 预检失败 → 重规划（计划交给等着的约定、收了尾的不算）
                if can_plan:
                    self._failure_replan(
                        state,
                        reason=state.replan_reason or "Next step precheck failed",
                        instant=instant,
                    )
                    result["goal"] = state.last_goal
                    result["interrupted"] = True
                result["status"] = state.status
                return result
            result["phase"] = "started"
            result["action"] = started
            # instant：同 tick 内立即完成
            if instant and state.pending_action:
                action_entry = self._complete_pending(state)
                result["phase"] = "executing"
                result["action"] = action_entry
                result["success"] = action_entry.get("success") if action_entry else None
                result["message"] = action_entry.get("message") if action_entry else None
                if action_entry and action_entry.get("dialogue"):
                    result["dialogue"] = action_entry["dialogue"]
                if state.last_action_result and not state.last_action_result.success:
                    if can_plan:
                        self._failure_replan(
                            state,
                            reason=state.last_action_result.message,
                            instant=instant,
                        )
                        result["interrupted"] = True
            result["status"] = state.status
            result["goal"] = state.last_goal
            return result

        # 空闲：决策 + 规划（默认跳过玩家，除非 include_player）
        if not auto_plan:
            state.status = "idle"
            result["skipped"] = True
            result["reason"] = "idle"
            result["status"] = state.status
            return result

        if self._is_dead(state):
            state.status = "idle"
            result["skipped"] = True
            result["reason"] = "player_or_dead"
            result["status"] = state.status
            return result

        if self._is_player(state) and not include_player:
            state.status = "idle"
            result["skipped"] = True
            result["reason"] = "player_or_dead"
            result["status"] = state.status
            return result

        # 任务节点仅软同步 UI；不因「任务完成」硬停自动规划
        self._sync_quest_ui(state)

        if not self._wants_decision(state):
            state.status = "idle"
            result["skipped"] = True
            result["reason"] = "awaiting_trigger"
            result["status"] = state.status
            return result

        urgent = self._wants_interrupt(state)
        if self.sim_time < state.replan_backoff_until and not urgent:
            state.status = "idle"
            result["skipped"] = True
            result["reason"] = "backoff"
            result["status"] = state.status
            return result

        if self.sim_time < state.decision_cooldown_until and not state.is_interrupted and not urgent:
            state.status = "idle"
            result["skipped"] = True
            result["reason"] = "decision_cooldown"
            result["status"] = state.status
            return result

        decided = self._decide_and_plan(state, instant=instant)
        result["phase"] = "deciding"
        result["goal"] = state.last_goal
        result.update(decided)
        result["status"] = state.status

        # 决策后立即启动第一步（若有计划）
        if state.current_plan and state.plan_index < len(state.current_plan):
            started = self._start_next_step(state, instant=instant)
            if started:
                result["phase"] = "started"
                result["action"] = started
                if instant and state.pending_action:
                    action_entry = self._complete_pending(state)
                    result["phase"] = "executing"
                    result["action"] = action_entry
                    result["success"] = action_entry.get("success") if action_entry else None
                    result["message"] = action_entry.get("message") if action_entry else None
        return result

    def _hard_interrupt(self, state: AgentState) -> bool:
        agent = state.agent
        if self._is_dead(state):
            self._cancel_pending(state, apply=False)
            state.current_plan = None
            state.plan_index = 0
            state.is_interrupted = True
            state.interrupt_count += 1
            state.status = "failed"
            state.replan_reason = "Character is dead"
            return True
        if agent.hp < HARD_INTERRUPT_HP and (state.pending_action or state.current_plan):
            # 进行中才硬打断
            if state.pending_action:
                self._cancel_pending(state, apply=False)
            state.current_plan = None
            state.plan_index = 0
            state.is_interrupted = True
            state.interrupt_count += 1
            state.replan_reason = "HP too low"
            state.status = "failed"
            return True
        return False

    def _cancel_pending(self, state: AgentState, *, apply: bool) -> None:
        if apply and state.pending_action:
            self._complete_pending(state)
            return
        if state.pending_action is not None and state.pending_action.path:
            # 路走到一半不走了：停在走到的地方（不退回出发点）
            from spatial import stop_walk_here

            try:
                stop_walk_here(self.world, state.agent.name, self.sim_time)
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] stop walk {state.agent.name}: {e}")
        state.pending_action = None
        state.sim_busy_until = 0.0

    def _walk_started(self, state: AgentState) -> None:
        """动作前要走路：记下路线和出发时刻，别处（死了、被打断）才知道他走到哪了。"""
        pending = state.pending_action
        if pending is None or not pending.path or pending.walk_seconds <= 0:
            return
        from spatial import start_walk

        try:
            start_walk(self.world, state.agent.name, list(pending.path), pending.started_at, pending.walk_seconds)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] start walk {state.agent.name}: {e}")

    def _start_next_step(
        self,
        state: AgentState,
        *,
        instant: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if not state.current_plan or state.plan_index >= len(state.current_plan):
            return None
        if state.plan_index > 0 and self._todo_withdrawn(state):
            return None
        action_name, args = state.current_plan[state.plan_index]
        if action_name != "await_deal" and self._goal_came_through(state):
            self._stop_no_need(state)
            return None
        if action_name == "await_deal":
            return self._await_step(state, list(args), instant=instant)
        import asking

        if action_name in (asking.ASK, asking.POST):
            return self._ask_step(state, action_name, list(args), instant=instant)
        if any(str(a).startswith("kind:") for a in args):
            from item_chain import resolve_step_args

            args = resolve_step_args(self.world, state.agent.name, list(args), action_name)
            state.current_plan[state.plan_index] = (action_name, args)
        ok, reason = self._check_plan_step(state.agent, action_name, args)
        if not ok:
            state.replan_reason = reason
            state.plan_error = reason
            state.status = "failed"
            if self.verbose:
                print(f"[WARN] [{state.agent.name}] precheck failed: {reason}")
            self._queue_failure_conflict(state, action_name, args, reason)
            return None

        partner = None if instant else self._talk_partner(state, action_name, list(args))
        if partner is not None and (partner.pending_action or self._engaged(partner, besides=state.agent.name)):
            return self._wait_for_partner(state, partner)

        duration = get_action_duration(
            action_name, instant=instant, args=list(args), world=self.world
        )
        walk, travel = self._plan_walk(state.agent.name, action_name, list(args),
                                       after=state.current_plan[state.plan_index + 1:])
        if walk is not None and not instant:
            duration = step_seconds(duration, walk, travel)
        pending = PendingAction(
            name=action_name,
            args=list(args),
            started_at=self.sim_time,
            duration=duration,
            completes_at=self.sim_time + duration,
            path=list(walk.path) if walk else None,
            travel=travel,
            walk_seconds=min(walk.seconds, duration) if walk is not None and not instant else 0.0,
        )
        state.pending_action = pending
        state.sim_busy_until = pending.completes_at
        state.status = "acting"
        state.waiting_for = None
        self._walk_started(state)
        if partner is not None:
            # 对方站着等我走过去，说完（或超时）就放开
            partner.engaged_by = state.agent.name
            partner.engaged_until = pending.completes_at + ENGAGE_MARGIN
        if not instant:
            self._prefetch_talk(state, action_name, list(args))
        if action_name != act("idle") and not self._is_player(state) and not instant:
            # 做事时说一句短话（代替头顶显示目标）
            try:
                from mutter import say_action

                say_action(self, state.agent.name, action_name, list(args),
                           goal=str((state.last_goal or {}).get("goal") or ""))
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] action line {state.agent.name}: {e}")
        if action_name != act("idle"):
            self._log(
                state,
                "start",
                _step_text((action_name, args)),
                goal=_goal_text(state.last_goal) if state.last_goal else None,
                step=f"{state.plan_index + 1}/{len(state.current_plan)}",
                action=action_name,
                args=list(args),
            )
        if self.verbose:
            print(
                f"[START] [{state.agent.name}] {action_name}({', '.join(args)}) "
                f"duration={duration:.2f} until={pending.completes_at:.2f}"
            )
        return {
            "action": action_name,
            "args": args,
            "started": True,
            "duration": duration,
            "completes_at": pending.completes_at,
            "step": state.plan_index + 1,
        }

    def _complete_pending(self, state: AgentState) -> Optional[Dict[str, Any]]:
        pending = state.pending_action
        if not pending:
            return None
        if pending.hold:
            state.pending_action = None
            state.sim_busy_until = 0.0
            state.status = "idle"
            if pending.path:
                # 只是走过去（跟着队长）：走到了就站在那里
                from spatial import end_walk, set_person_cell

                set_person_cell(self.world, state.agent.name, tuple(pending.path[-1]))
                end_walk(self.world, state.agent.name)
            return None
        agent = state.agent
        action_name, args = pending.name, pending.args
        if not pending.travel and self._goal_came_through(state):  # 正要做的时候，要的已经有了
            state.pending_action = None
            state.sim_busy_until = 0.0
            if pending.path:
                from spatial import end_walk, set_person_cell

                set_person_cell(self.world, agent.name, tuple(pending.path[-1]))
                end_walk(self.world, agent.name)
            if action_name == act("converse"):
                for name in args[:2]:
                    talker = self.get_agent_state(name)
                    if talker is not None and talker.engaged_by in args[:2]:
                        talker.engaged_by, talker.engaged_until = None, 0.0
            self._stop_no_need(state)
            return None
        if self.verbose:
            print(
                f"[EXEC] [{agent.name}] completed {state.plan_index + 1}/"
                f"{len(state.current_plan or [])}: {action_name}({', '.join(args)})"
            )
        inventory_before = None
        if state.observation is not None:
            from triggers import held_items

            inventory_before = held_items(self.world, agent.name)
        from conflicts import item_names

        item_args = item_names(self.world, args)
        looked = self._look_before(state, action_name, item_args)
        try:
            action_result = self._execute_plan_step(agent, action_name, args)
        except Exception as e:
            action_result = ActionResult(
                success=False,
                message=f"Execution error: {e}",
                agent_name=agent.name,
                action_type=action_name,
            )
        finally:
            # 无论 apply 是否抛错，都必须清掉 pending，否则会永远卡在「执行 move」
            state.pending_action = None
            state.sim_busy_until = 0.0
        try:
            self._absorb_own_changes(state, inventory_before)
        except Exception:
            pass
        if action_result.success:
            self._feelings_after(agent, action_name, args)
            try:
                import ambition
                import rules_known

                ambition.did(self.world, agent.name, action_name, args, action_result.message)

                if rules_known.tried(self.world, agent.name, action_name, [str(a) for a in args]):
                    self._log(state, "event", f"Now knows what it does: {_step_text((action_name, args))}")
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] rule learned {agent.name}: {e}")
        if pending.path:
            from spatial import end_walk, set_person_cell

            if action_result.success or not pending.travel:
                # 走到了（赶路失败的人还留在原区域，不挪）
                set_person_cell(self.world, agent.name, tuple(pending.path[-1]))
            end_walk(self.world, agent.name)
        self._observe(state, places=True)

        state.last_action_result = action_result
        state.plan_index += 1
        self._remember_action(agent, action_name, args, action_result)
        if action_result.success:
            if action_name not in (act("travel"), act("idle")):  # 办了点别的事：不算光走路
                state.pacing = {}
            self._note_help(state, action_name, item_args, looked)
            self._note_items_taken(agent.name, action_name, item_args)
            if not self._is_player(state):
                self._settle_done_todos(state)
        else:
            self._queue_failure_conflict(state, action_name, args, action_result.message)

        entry = {
            "action": action_name,
            "args": args,
            "type": action_result.action_type,
            "target": action_result.target,
            "success": action_result.success,
            "message": action_result.message,
            "step": state.plan_index,
        }
        if action_result.metadata.get("dialogue"):
            entry["dialogue"] = action_result.metadata["dialogue"]
        if action_result.metadata.get("interaction"):
            entry["interaction"] = action_result.metadata["interaction"]
        dialogue = action_result.metadata.get("dialogue")
        lines = dialogue.get("lines") if isinstance(dialogue, dict) else None
        said = [
            f"{ln.get('speaker')}: {ln.get('text')}"
            for ln in lines or []
            if isinstance(ln, dict) and ln.get("text")
        ]
        if not said and action_name == act("converse") and action_result.success and len(args) >= 2:
            said = [f"({args[0]} and {args[1]} exchanged a few words.)"]
        if action_name != act("idle") or not action_result.success:
            self._log(
                state,
                "done" if action_result.success else "failed",
                _step_text((action_name, args)),
                message=action_result.message,
                dialogue=said,
                action=action_name,
                args=list(args),
            )
        if action_name == act("converse"):
            for name in args[:2]:
                talker = self.get_agent_state(name)
                if talker is not None and talker.engaged_by in args[:2]:
                    talker.engaged_by, talker.engaged_until = None, 0.0
        if action_name == act("converse") and action_result.success and len(args) >= 2 and lines:
            self.record_conversation(args[0], args[1], args[2] if len(args) > 2 else "", lines)
            if pending.duration > 0:  # instant 模式（旧回合 API）不等
                self._hold_while_talking([args[0], args[1]], lines)
        if action_name == act("converse") and action_result.success and len(args) >= 2:
            # 被搭话的人也记下这段对话（他的历史里同样要看得到说了什么）
            listener = self.get_agent_state(args[1] if args[0] == agent.name else args[0])
            if listener is not None and listener is not state:
                self._log(
                    listener, "done", _step_text((action_name, args)),
                    message=action_result.message, dialogue=said, action=action_name, args=list(args),
                    own_step=False, why=f"{agent.name} came over to talk",
                )

        if action_name == act("converse") and action_result.success and len(args) >= 2:
            # 两个人聊完都想一想要不要改主意（对方是玩家时等玩家回话，回了再说）
            a_name, b_name = args[0], args[1]
            b_state = self.get_agent_state(b_name)
            to_player = b_state is not None and self._is_player(b_state)
            if not to_player:
                no_deal = str(dialogue.get("no_deal") or "") if isinstance(dialogue, dict) else ""
                self.heard(a_name, b_name, lines or [], no_deal)
                self.heard(b_name, a_name, lines or [], no_deal)
        if action_name == act("converse") and action_result.success and len(args) >= 2 and args[0] == agent.name:
            self._after_talk(state, str(args[1]), lines or [],
                             sure=isinstance(dialogue, dict) and dialogue.get("source") == "tags",
                             taught=isinstance(dialogue, dict)
                             and bool((dialogue.get("knowledge_gained") or {}).get(agent.name)))
        if action_name == act("converse"):
            state.set_aside = None
            for n in args[:2]:
                self._drop_bare_plan(self.get_agent_state(n))
        if action_name == act("converse") and action_result.success and len(args) >= 2:
            other = args[1] if args[0] == agent.name else args[0]
            if other and other != agent.name:
                state.recent_talk_targets = [
                    t for t in state.recent_talk_targets if t != other
                ][-4:]
                state.recent_talk_targets.append(other)
                state.last_social_at = self.sim_time

        if self.verbose:
            icon = "OK" if action_result.success else "FAIL"
            print(f"   {icon} {action_result.message}")

        from content import get_content

        spec = get_content().actions.get(action_name) or {}
        import contract_types

        if action_result.success and contract_types.contract_ops(spec):
            # 成交了：记下是哪一笔，计划里后面"等它办成"（await_deal）的那一步按它找
            made = contract_types.just_made(agent.name)
            if made and len(args) >= 3:
                state.made_deals[(str(args[1]), str(args[2]))] = made
            if made:
                self._link_deal(state, made)
        if action_result.success and state.current_plan and state.plan_index >= len(state.current_plan) \
                and self._look_again(state):
            pass  # 先去看看的那段路走完了：目标还没办，下次决策按眼前看到的接着规划
        elif action_result.success and state.current_plan and state.plan_index >= len(state.current_plan):
            if self.verbose:
                print(f"[DONE] [{agent.name}] plan complete")
            agent.complete_current_goal()
            self._drop_done_intent(state)
            self._end_bridge(state, done=True)
            last_actions = {a for a, _ in state.current_plan}
            if self.trigger_driven and last_actions != {"wait"}:
                from triggers import Trigger

                goal = state.last_goal or {}
                done_text = f"You finished: {goal.get('goal')} -> {goal.get('target_entity')}."
                vain = self._paced(state)
                self._push_triggers(state, [
                    Trigger("event", "pacing", vain, STUCK_TRIGGER_PRIORITY, self.sim_time) if vain
                    else Trigger("event", "plan_done", done_text, 0.4, self.sim_time)])
            state.current_plan = None
            state.plan_index = 0
            state.status = "idle"
            state.decision_cooldown_until = self.sim_time + self.decision_cooldown
            if last_actions != {"wait"}:  # 只是等了一会儿：什么都没变，刚失败过的照样先不选
                state.tried_goal_keys.clear()
                state.tried_goal_at.clear()
            state.replan_reason = None
            self._sync_quest_ui(state)
        elif self._not_there(state):
            pass  # 去找人打听，到了那里人不在：这一步作罢
        elif action_result.success:
            state.status = "idle"
            self._sync_quest_ui(state)
        else:
            state.status = "failed"
            state.is_interrupted = True
        if action_result.success:
            # 走到一站 / 做完一步：看看眼前有没有她正在找的（多段路的中间站也算）
            self._encounter(state)

        return entry

    def _sync_quest_ui(self, state: AgentState) -> None:
        """更新 Quest stage 供 UI；不设置 mission_complete 硬停。"""
        agent = state.agent
        try:
            from mission import sync_quest_progress

            note = sync_quest_progress(self.world, agent.name, memory=self.memory)
            if note and self.verbose:
                print(f"[QUEST] [{agent.name}] {note}")
        except Exception:
            pass
        # 兼容字段：不再用于跳过 tick
        state.mission_complete = False
        state.mission_complete_reason = ""

    def all_auto_agents_mission_complete(
        self,
        *,
        include_player: bool = False,
        characters: Optional[List[str]] = None,
    ) -> bool:
        """不再自动停仿真；由玩家停止，或由角色自行改目标。"""
        return False

    def _refresh_mission_complete(self, state: AgentState) -> bool:
        """兼容旧名：只做 UI 同步，永不返回「应停规划」。"""
        self._sync_quest_ui(state)
        return False

    def _plan_walk(self, actor: str, action_name: str, args: List[str], after: Any = ()):
        """(Walk | None, 是否赶路动作)；没有布局 / 不用走 / 出错都当不用走。"""
        try:
            from content import get_content
            from spatial import plan_walk

            travel = get_content().capability_of(action_name) == "travel"
            return plan_walk(self.world, actor, action_name, args, after=after), travel
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] plan_walk {actor} {action_name}: {e}")
            return None, False

    def _check_plan_step(
        self,
        agent: AgentProfile,
        action_name: str,
        args: List[str],
    ) -> Tuple[bool, str]:
        from registry import get_registry

        registry = get_registry()
        action = registry.get(action_name)
        if action is None:
            if action_name in ("noop",):
                return True, "ok"
            return False, f"Unknown action: {action_name}"
        from stealth import blocked

        why = blocked(self.world, agent.name, None, [args])
        if why:
            return False, why
        kwargs = {p.name: v for p, v in zip(action.parameters, args)}
        return action.check(self.world, **kwargs)

    def _soft_opportunity_interrupt(
        self,
        state: AgentState,
        *,
        instant: bool = False,
    ) -> bool:
        """篝火告急 / 日程换段 / 同地遇见 → 清空当前计划并立刻采纳新目标。"""
        from routine import (
            current_slot,
            load_person_routine,
            SOCIAL_INTERRUPT_COOLDOWN,
            pick_social_target,
            routine_goal_candidate,
            should_social_interrupt,
            social_interrupt_goal,
        )

        agent = state.agent

        # 0) 饿 / 渴 / 生病：先顾自己的身体
        if self.sim_time >= state.survival_check_at:
            state.survival_check_at = self.sim_time + SURVIVAL_CHECK_INTERVAL
            if self._adopt_survival_goal(state):
                return True

        # 1) 物品脚本告警（缺货 / 有订单 / 燃料不足…）；是否分内事由 alert.audience 决定
        alerts = self._alert_goals(state)
        if any(_can_wait(g) for g in alerts) and self._owes_paid(agent.name):
            alerts = [g for g in alerts if not _can_wait(g)]  # 收了钱、人家在等的先办完
        for alert_goal in alerts:
            last = state.last_goal or {}
            if (state.current_plan and last.get("goal") == alert_goal.get("goal")
                    and _alert_key(last) == _alert_key(alert_goal)):
                break  # 正在办的就是这件
            assessed = assess_goal(self.world, agent.name, alert_goal, engines=self.plan_engines)
            self._note_alert_result(state, alert_goal, assessed)
            if assessed.ok and not assessed.already_satisfied and assessed.plan and not _just_waits(assessed.plan):
                if self.verbose:
                    print(f"[SCRIPT] [{agent.name}] {alert_goal.get('reason')}")
                self._adopt_planned_goal(state, assessed, reason=alert_goal.get("reason") or "Item script alert")
                return True

        slots = load_person_routine(self.world, agent.name)
        if not slots:
            return False
        slot = current_slot(slots, self.sim_time)
        if slot is None:
            return False

        slot_changed = state.routine_slot_key is not None and state.routine_slot_key != slot.key
        state.routine_slot_key = slot.key

        # 1) 同地社交机会（优先级高于「继续旧日程」）。这会儿不是聊天的时候就不用挑人
        social_target = pick_social_target(
            self.world,
            agent.name,
            agent.location,
            recent_talk_targets=state.recent_talk_targets,
        ) if slot.social and self.sim_time >= state.last_social_at + SOCIAL_INTERRUPT_COOLDOWN else None
        if should_social_interrupt(
            slot=slot,
            current_goal=state.last_goal,
            social_target=social_target,
            last_social_at=state.last_social_at,
            sim_time=self.sim_time,
        ) and not self._owes_work(agent.name):
            goal = social_interrupt_goal(social_target or "", activity=slot.activity)
            assessed = assess_goal(self.world, agent.name, goal, engines=self.plan_engines)
            if assessed.ok and not assessed.already_satisfied and assessed.plan:
                if self.verbose:
                    print(f"[MEET] [{agent.name}] met {social_target}; switching to talk")
                if state.current_plan:
                    state.set_aside = (list(state.current_plan[state.plan_index:]), dict(state.last_goal or {}))
                self._adopt_planned_goal(state, assessed, reason=goal.get("reason") or "Met someone to talk to")
                state.last_social_at = self.sim_time
                return True

        # 2) 日程时段切换：离开旧计划，跟随新槽位
        if not slot_changed:
            return False
        if not state.current_plan and not state.last_goal:
            return False
        cand = routine_goal_candidate(
            slot,
            character=agent.name,
            current_location=agent.location,
        )
        # 社交槽位已到场但尚无对象：不必打断
        if cand.get("goal") == "Gain information" and not cand.get("target_entity"):
            social_target = pick_social_target(
                self.world,
                agent.name,
                agent.location,
                recent_talk_targets=state.recent_talk_targets,
            )
            if social_target:
                cand = social_interrupt_goal(social_target, activity=slot.activity)
            else:
                cand = {
                    "goal": "Go to location",
                    "target_entity": slot.location,
                    "reason": f"Routine slot change: go to {slot.location}",
                    "priority": 0.72,
                    "confidence": 0.8,
                    "source": "routine",
                }

        # 与当前目标相同则不打断
        if (
            state.last_goal
            and state.last_goal.get("goal") == cand.get("goal")
            and state.last_goal.get("target_entity") == cand.get("target_entity")
        ):
            return False

        assessed = assess_goal(self.world, agent.name, cand, engines=self.plan_engines)
        if not assessed.ok or assessed.already_satisfied:
            return False
        if not assessed.plan:
            return False
        if self.verbose:
            print(
                f"[ROUTINE] [{agent.name}] routine slot change → "
                f"{cand.get('goal')}->{cand.get('target_entity')} ({slot.activity})"
            )
        self._adopt_planned_goal(
            state,
            assessed,
            reason=cand.get("reason") or "Routine slot change",
        )
        return True

    # ----- 决策触发器 -----

    @property
    def mode(self) -> str:
        """谁拿主意：rules / voice（decision_mode.py；写 llm 就是 voice）。跑着也能换。"""
        import decision_mode as dm

        return dm.LLM if not self.force_mock else dm.VOICE if self.voice else dm.RULES

    @mode.setter
    def mode(self, mode: str) -> None:
        import decision_mode as dm

        mode = dm.parse(mode)
        self.force_mock, self.voice = mode != dm.LLM, mode == dm.VOICE

    @property
    def talk_style(self) -> str:
        import decision_mode as dm

        return dm.talk_style(self.mode)

    @property
    def trigger_driven(self) -> bool:
        """LLM 模式：只在触发器出现时决策；规则模式沿用每拍规则判断。"""
        return not self.force_mock

    def _wants_decision(self, state: AgentState) -> bool:
        if self._rule_based(state):
            return True
        return bool(state.pending_triggers)

    def _wants_interrupt(self, state: AgentState) -> bool:
        if self._rule_based(state):
            return False
        from triggers import INTERRUPT_PRIORITY

        return any(t.priority >= INTERRUPT_PRIORITY for t in state.pending_triggers)

    def _push_triggers(self, state: AgentState, new: List[Any]) -> None:
        from triggers import MAX_QUEUE

        if not new:
            return
        queue = {t.key(): t for t in state.pending_triggers}
        for t in new:
            queue[t.key()] = t
            if self.verbose:
                print(f"[TRIGGER] [{state.agent.name}] ({t.source}/{t.kind}) {t.text}")
        state.pending_triggers = sorted(queue.values(), key=lambda t: (-t.priority, -t.at))[:MAX_QUEUE]

    def _how_got(self, name: str, item: str) -> str:
        """手上多出来的这一件是哪笔约定换来的（deals.how_got）。"""
        import deals

        try:
            return deals.how_got(self.world, name, item)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] how got {item}: {e}")
            return ""

    def _scan_triggers(self, state: AgentState, alerts: List[Dict[str, Any]]) -> None:
        from routine import DAY_LENGTH_SECONDS, format_clock
        from triggers import SCAN_INTERVAL, Trigger, diff_triggers, observe

        if self.sim_time < state.next_scan_at:
            return
        state.next_scan_at = self.sim_time + SCAN_INTERVAL
        agent = state.agent
        agent.refresh_from_world()
        self._observe(state, agent.location)
        self._encounter(state, agent.location)  # 有人走过来 / 东西放到了她跟前
        clock = format_clock(self.sim_time)
        obs, mine, slot = observe(
            self.world,
            agent.name,
            location=agent.location,
            hp=agent.hp,
            sim_time=self.sim_time,
            alerts=alerts,
        )
        new = diff_triggers(
            state.observation, obs, alerts=mine, slot=slot, clock=clock, sim_time=self.sim_time,
            got=lambda item: self._how_got(agent.name, item),
        )
        if not self._rule_based(state) and not self._is_player(state):
            # 快开工的班记进清单，叫她想一想（去不去、什么时候动身由她定）
            import todos

            got = self._sync_shifts(state) or {}
            for t in got.get("new", []):
                new.append(Trigger(
                    "routine", "shift",
                    f"{clock}: on your to-do list now: {todos.text(t)} ({todos.shift_when(t, self.sim_time)}).",
                    0.6, self.sim_time,
                ))
            for t in got.get("kept", []) + got.get("missed", []):
                # 收工了要说一声：不然她以为还在班上，接着干
                new.append(Trigger(
                    "routine", "shift_over",
                    f"{clock}: your shift is over ({todos.text(t)}, until {todos.shift_when(t, None)[-5:]}); "
                    "the time is yours again.",
                    0.85, self.sim_time,
                ))
        new += self._new_deal_steps(state, clock)
        held = self._held_state_def(state)
        if held is not None and state.observation is not None:
            from dataclasses import replace

            new = [t for t in new if t.priority >= held.wake_priority]
            # 状态中错过的换段 / 信号，结束后再触发
            obs = replace(obs, slot=state.observation.slot, alerts=state.observation.alerts)
        state.observation = obs
        idle_for = self.sim_time - state.last_decision_at
        if (
            self.trigger_driven
            and not new
            and not state.pending_triggers
            and not state.current_plan
            and not state.pending_action
            and held is None
            and idle_for > IDLE_REDECIDE_HOURS * DAY_LENGTH_SECONDS / 24.0
        ):
            new = [Trigger("event", "idle", f"{clock}: nothing has happened for a while.",
                           0.3, self.sim_time)]
        self._push_triggers(state, new)

    def _observe(self, state: AgentState, location: Optional[str] = None, *, places: bool = False) -> None:
        """更新人物对当前地点的信念；有变化时写一条 observation 记忆。

        places：顺带刷新「知道的地点」（换了地点，或刚做完动作，可能打开了新通路）。
        """
        from knowledge import current_location, describe_sighting, knowledge_mode, observe

        if knowledge_mode() == "omniscient":
            return
        name = state.agent.name
        try:
            loc = location or current_location(self.world, name)
            doors: List[str] = []  # 门跟她以为的不一样（走到跟前才发现锁着）
            new, gone, kinds = observe(
                self.world, name, loc, t=self.sim_time, places=places or loc != state.seen_loc, doors=doors
            )
            state.seen_loc = loc
            if name in self._wondering():
                import deeds

                deeds.notice(self.world, name, loc)
        except Exception as e:
            if self.verbose:
                print(f"[KNOW] [{name}] observe failed: {e}")
            return
        if (new or gone) and self.memory:
            self.memory.add(
                name,
                describe_sighting(loc, new, gone, kinds, _alike(self.world)),
                type="observation",
                location=loc or "",
            )
        for note in doors:
            self._log(state, "event", note, reason="saw it")
            if self.memory:
                self.memory.add(name, note, type="observation", location=loc or "")

    def _encounter(self, state: AgentState, location: Optional[str] = None) -> None:
        """碰见（encounter.py）：眼前有她正在找的东西 / 人。
        自己的待办、卡着的打算：做得成就当场接手（手上原来的事记成打算，回头接着做）；
        委托板上别人出钱求的：算过账划算，叫她想一想要不要接（只给用大模型的人；背景 NPC 不接外活）。"""
        if self._is_player(state) or state.pending_action is not None or self._is_dead(state):
            return
        name = state.agent.name
        if self.__dict__.get("_react_until", {}).get(name, -1.0) > self.sim_time:
            return  # 正在打 / 逃：先顾这个
        import encounter

        loc = location or state.agent.location
        try:
            items, people = encounter.here(self.world, name, loc)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] encounter {name}: {e}")
            return
        seen = (loc, frozenset(items), frozenset(people))
        if seen == state.enc_here:
            return  # 跟上次一样：已经对过了
        state.enc_here = seen
        if not items and not people:
            return
        row = self._person_flags(state) or {}
        board = (self.trigger_driven and not self._rule_based(state)
                 and normalize_brain(row.get("brain")) != "routine")
        try:
            hits = encounter.meet(encounter.wanted(self.world, name, board=board), items, people)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] encounter {name}: {e}")
            return
        from routine import DAY_LENGTH_SECONDS

        in_plan = bool(state.current_plan and state.plan_index < len(state.current_plan))
        now_doing = _goal_key(state.last_goal) if in_plan else ""
        for hit in hits:
            k = hit.key()
            if self.sim_time - state.enc_seen.get(k, -1e18) < ENCOUNTER_REMIND_HOURS * DAY_LENGTH_SECONDS / 24.0:
                continue
            if now_doing and _goal_key(hit.want.goal) == now_doing:
                continue  # 正在办的就是这件
            state.enc_seen[k] = self.sim_time
            if hit.want.source in encounter.OWN:
                if self._take_encounter(state, hit, in_plan=in_plan):
                    return
            elif self._offer_encounter(state, hit):
                return

    def _take_encounter(self, state: AgentState, hit: Any, *, in_plan: bool) -> bool:
        """自己的事碰见了线索：现在做得成就接手。返回接没接。"""
        import intents

        name = state.agent.name
        goal = dict(hit.want.goal)
        try:
            res = assess_goal(self.world, name, goal, engines=self.plan_engines)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] encounter assess {name}: {e}")
            return False
        if getattr(res, "already_satisfied", False) or not (res.ok and res.plan):
            return False
        old = state.last_goal if in_plan else None
        try:
            if old and str(old.get("source") or "") in ("llm", "intent") and not old.get("reactive"):
                # 手上的事先放一放：记成打算，这件办完下次做决定时接着做
                intents.ensure(self.world, name, old, now=self.sim_time)
            if hit.want.source == "intent" and goal.get("todo_key"):
                res.goal_data = dict(res.goal_data, todo_key=goal["todo_key"])
                intents.take_up(self.world, name, goal["todo_key"], whole=not intents.far_place(res.plan, res.engine))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] encounter intents {name}: {e}")
        self._log(state, "event", hit.text(), reason="came across it")
        if self.memory:
            self.memory.add(name, f"{hit.text()} ({state.agent.location or ''})", type="observation",
                            location=state.agent.location or "")
        self._adopt_planned_goal(state, res, reason=hit.text())
        return True

    def _offer_encounter(self, state: AgentState, hit: Any) -> bool:
        """路过委托板上有人出钱求的东西：规划一下、算账（酬劳 + 计划本身的得失），赚就叫她想一想。"""
        from triggers import Trigger

        name = state.agent.name
        try:
            res = assess_goal(self.world, name, dict(hit.want.goal), engines=self.plan_engines)
        except Exception:  # noqa: BLE001
            return False
        if getattr(res, "already_satisfied", False) or not (res.ok and res.plan):
            return False
        led = getattr(res, "ledger", None)
        net = hit.want.reward + (float(led.net) if led is not None else 0.0)
        free = bool(hit.want.goal.get("free"))  # 白帮也肯的（free_help.py）：不算赚不赚
        if net <= 0 and not free:
            self._log(state, "event", f"Not worth it: {hit.want.why}", reason=f"net {net:+g}")
            return False
        poster = str(hit.want.goal.get("target_entity") or "")
        cost = f"; {led.text()}" if led is not None and led.text() else ""
        self._log(state, "event", hit.text(), reason=f"net {net:+g}")
        self._push_triggers(state, [Trigger(
            "event", "encounter",
            f"You came across {hit.thing} here, and {hit.want.why}{'' if free else f' (about +{net:g} for you{cost})'}. "
            f"Take it on? (goal Fulfil request, target {poster})",
            ENCOUNTER_PRIORITY, self.sim_time, {"item": hit.thing, "poster": poster})])
        return True

    def _absorb_own_changes(self, state: AgentState, before: Optional[frozenset]) -> None:
        """自己动作造成的背包变化不算「收到」事件；别人给的仍会被下次扫描发现。"""
        if state.observation is None or before is None:
            return
        from dataclasses import replace

        from triggers import held_items

        after = held_items(self.world, state.agent.name)
        inv = (state.observation.inventory - (before - after)) | (after - before)
        state.observation = replace(state.observation, inventory=frozenset(inv))

    def _has_routine(self, state: AgentState) -> bool:
        from routine import load_person_routine

        return bool(load_person_routine(self.world, state.agent.name))

    # ----- 持续状态（内容包 states/） -----

    def _current_slot_key(self, state: AgentState) -> Optional[str]:
        from routine import current_slot, load_person_routine

        slots = load_person_routine(self.world, state.agent.name)
        slot = current_slot(slots, self.sim_time) if slots else None
        return slot.key if slot else None

    def _held_state_def(self, state: AgentState):
        from content import get_content

        return get_content().state(state.held_state)

    def _state_gate(self, state: AgentState) -> bool:
        """角色处于持续状态时暂停决策；日程换段 / 足够紧急的触发器会结束状态。返回是否仍被挡住。"""
        from action import get_property
        from content import get_content
        from routine import DAY_LENGTH_SECONDS

        name = get_property(self.world, state.agent.name, "Person", "state")
        sdef = get_content().state(name)
        if sdef is None:
            state.held_state = None
            return False
        if state.held_state != name:
            state.held_state = name
            state.state_slot = self._current_slot_key(state)
            state.state_since = self.sim_time
            state.pending_triggers = []
            if self.verbose:
                print(f"[STATE] [{state.agent.name}] enters '{name}'")
        reason = None
        if sdef.ends_on_routine_change and self._current_slot_key(state) != state.state_slot:
            reason = "the routine moved on"
        elif (sdef.max_hours and state.state_slot is None
              and self.sim_time - state.state_since >= sdef.max_hours * DAY_LENGTH_SECONDS / 24.0):
            # 没有日程管着：到了内容包写的时长就结束，不然开工 / 睡下就再也不结束
            reason = f"{sdef.max_hours:g} hours have passed"
        else:
            urgent = [t for t in state.pending_triggers if t.priority >= sdef.wake_priority]
            if urgent:
                reason = urgent[0].text
        if reason is None:
            return True
        self._exit_state(state, sdef, reason)
        return False

    def _exit_state(self, state: AgentState, sdef, reason: str) -> None:
        from graph_ops import apply_all
        from routine import format_clock
        from triggers import Trigger

        agent = state.agent
        ctx = {"actor": agent.name}
        apply_all(self.world, [{"op": "set_state", "entity": "@actor", "state": None}] + sdef.on_exit, ctx)
        state.held_state = None
        state.state_slot = None
        state.decision_cooldown_until = 0.0
        state.replan_backoff_until = 0.0
        self._log(state, "state", f"No longer {sdef.name}", reason=reason)
        if self.verbose:
            print(f"[STATE] [{agent.name}] leaves '{sdef.name}': {reason}")
        self._push_triggers(state, [Trigger(
            "routine", "state_end",
            f"{format_clock(self.sim_time)}: you are no longer {sdef.name} ({reason}).",
            0.6, self.sim_time,
        )])

    def _adopt_planned_goal(
        self,
        state: AgentState,
        assessed,
        *,
        reason: str,
    ) -> None:
        state.replan_reason = reason
        state.interrupt_count += 1
        state.is_interrupted = False
        state.current_plan = list(assessed.plan or [])
        state.plan_index = 0
        state.plan_engine = assessed.engine
        state.plan_error = None
        state.last_goal = dict(assessed.goal_data)
        state.plan_outline = list(getattr(assessed, "outline", None) or [])
        self._track_leg(state)
        state.last_decision_at = self.sim_time
        state.agent.set_current_goal(state.last_goal)
        state.status = "ready" if state.current_plan else "idle"
        state.decision_cooldown_until = 0.0
        self._log(
            state,
            "decision",
            _goal_text(state.last_goal),
            reason=reason,
            source=state.last_goal.get("source"),
            mode="interrupt",
            plan=self._remaining_plan(state),
            goal=dict(state.last_goal),
            outcome="chosen",
        )

    def _survival_candidates(self, state: AgentState) -> List[Dict[str, Any]]:
        """生存目标候选，去掉最近规划失败过的（一个游戏小时后再试）。"""
        from survival import survival_goal_candidates

        failed = state.survival_failed
        for k in [k for k, until in failed.items() if until <= self.sim_time]:
            del failed[k]
        import decision_model

        with decision_model.switched_off(self._rule_based(state)):  # 规则模式一个模型都不问，小的也不问
            found = survival_goal_candidates(self.world, state.agent.name)
        return [g for g in found if g["target_entity"] not in failed]

    def _note_survival_result(self, state: AgentState, goal: Dict[str, Any], assessed) -> None:
        if goal.get("source") != "survival":
            return
        if assessed.ok and assessed.plan:
            state.survival_failed.pop(goal["target_entity"], None)
        else:
            state.survival_failed[goal["target_entity"]] = self.sim_time + SURVIVAL_RETRY_AFTER

    def _alert_goals(self, state: AgentState) -> List[Dict[str, Any]]:
        """分内的物品告警目标，去掉刚发现办不到的（过 RETRY_GOAL_AFTER 再试）。"""
        from world_systems import urgent_alert_goals

        failed = state.alert_failed
        for k in [k for k, until in failed.items() if until <= self.sim_time]:
            del failed[k]
        return [g for g in urgent_alert_goals(self.world, state.agent.name, sim_time=self.sim_time)
                if _alert_key(g) not in failed]

    def _note_alert_result(self, state: AgentState, goal: Dict[str, Any], assessed) -> None:
        if goal.get("source") != "item_script":
            return
        if assessed.ok and (assessed.plan or assessed.already_satisfied):
            state.alert_failed.pop(_alert_key(goal), None)
        else:
            state.alert_failed[_alert_key(goal)] = self.sim_time + RETRY_GOAL_AFTER

    def _adopt_survival_goal(self, state: AgentState) -> bool:
        if (state.last_goal or {}).get("source") == "survival" and state.current_plan:
            return False
        started = time.monotonic()
        for goal in self._survival_candidates(state):
            if time.monotonic() - started > SURVIVAL_BUDGET_SEC:
                break  # 剩下的下次再试，别让一个人卡住整拍
            assessed = assess_goal(self.world, state.agent.name, goal, engines=self.plan_engines)
            self._note_survival_result(state, goal, assessed)
            if assessed.ok and not assessed.already_satisfied and assessed.plan:
                if self.verbose:
                    print(f"[SURVIVAL] [{state.agent.name}] {goal.get('reason')}")
                self._adopt_planned_goal(state, assessed, reason=goal.get("reason") or "Survival need")
                return True
        return False

    def _routine_candidates(self, state: AgentState) -> List[Dict[str, Any]]:
        from routine import (
            current_slot,
            load_person_routine,
            pick_social_target,
            routine_goal_candidate,
            social_interrupt_goal,
        )

        out: List[Dict[str, Any]] = list(self._survival_candidates(state))
        out.extend(self._alert_goals(state))
        # 规则里「想做的事」（want/2：商店缺货去补货……），和日程一起排
        try:
            from rulebook import want

            out.extend(want(self.world, state.agent.name, at=self.sim_time))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] want {state.agent.name}: {e}")

        slots = load_person_routine(self.world, state.agent.name)
        if not slots:
            return out
        slot = current_slot(slots, self.sim_time)
        if slot is None:
            return out
        state.routine_slot_key = slot.key
        if not self._rule_based(state):
            return out  # 用大模型的人：日程是清单上的班（_sync_shifts），兜底照清单办，不再另塞一个日程目标
        cand = routine_goal_candidate(
            slot,
            character=state.agent.name,
            current_location=state.agent.location,
        )
        if cand.get("goal") == "Gain information" and not cand.get("target_entity"):
            target = pick_social_target(
                self.world,
                state.agent.name,
                state.agent.location,
                recent_talk_targets=state.recent_talk_targets,
            )
            if target and not self._owes_work(state.agent.name):
                out.append(social_interrupt_goal(target, activity=slot.activity))
            elif not target:
                out.append(
                    {
                        "goal": "Go to location",
                        "target_entity": slot.location,
                        "reason": f"Routine: go to {slot.location} to meet others",
                        "priority": 0.72,
                        "confidence": 0.8,
                        "source": "routine",
                    }
                )
            return out
        out.append(cand)
        if cand.get("goal") != "Go to location" and state.agent.location != slot.location:
            # 目标暂时做不成时，至少先去日程地点
            out.append({
                "goal": "Go to location",
                "target_entity": slot.location,
                "reason": f"Routine: head to {slot.location} ({slot.activity})",
                "priority": 0.7,
                "confidence": 0.8,
                "source": "routine",
            })
        return out

    def _ephemeral_action_candidates(self, state: AgentState) -> List[Dict[str, Any]]:
        """同地临时 Cypher action → 候选（带剪枝）。"""
        try:
            from item_interact import ephemeral_action_goal_candidates

            ctx = {
                "goal": (state.last_goal or {}).get("goal"),
                "current_goal": getattr(state.agent, "goal", None),
                "reason": (state.last_goal or {}).get("reason"),
                "routine_activity": getattr(state, "routine_slot_key", None),
            }
            return ephemeral_action_goal_candidates(
                self.world,
                state.agent.name,
                force_mock=bool(self.force_mock),
                memory=self.memory,
                same_location_only=True,
                prune=True,
                max_per_item=2,
                max_total=4,
                context=ctx,
            )
        except Exception as e:
            if self.verbose:
                print(f"[WARN] ephemeral candidates: {e}")
            return []

    # ----- 计划冲突 -----

    def _look_before(self, state: AgentState, action_name: str, items: Any) -> Any:
        """动手之前记下东西的样子（helping.py）；没动东西就是 None。"""
        if not items or action_name in (act("travel"), act("idle"), act("converse")):
            return None
        import helping

        try:
            return state.agent.location, helping.look(self.world, state.agent.name)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] look before {state.agent.name}: {e}")
            return None

    def _note_help(self, state: AgentState, action_name: str, items: Any, looked: Any) -> None:
        """做完了：从改变的东西找帮了谁、碍了谁，后台量一量、记进档案（helping.py）。要在 _note_items_taken 清账之前。"""
        if looked is None:
            return
        import helping

        me = state.agent.name

        def undone(e: Any) -> List[Any]:  # 他自己改过、现在又改回去的
            return [k for k, (old, new) in e.changes.items() if self._did.get(k) == (me, new, old)]

        try:
            owes = {c["loser"] for c in self.conflicts if c["culprit"] == me and c.get("owed", 0) != 0}
            others = [s for s in self.agents if s is not state and not self._is_player(s) and not self._is_dead(s)]
            doing = {s.agent.name: (dict(s.last_goal or {}), (s.current_plan or [])[s.plan_index:]) if s.current_plan else ({}, [])
                     for s in others}
            hidden = self.world.run_query("MATCH (p:Person {name: $n}) RETURN coalesce(p.invisible, false) AS h", n=me) or [{}]
            from knowledge import knowledge_mode

            all_know = knowledge_mode() == "omniscient"
            present = {s.agent.name for s in others if all_know or (s.agent.location == looked[0] and not hidden[0].get("h"))}
            e, found, seen = helping.done(self.world, looked[1], me, set(items), doing, here=looked[0], action=action_name,
                                          present=present, undone=undone, owes=owes)
            if seen is not None and (present or any(not h.known for h in found)):  # 没人看见、也没碍着谁的不用记
                import deeds

                thing = helping.main_thing(seen, items)
                deed = deeds.note(self.world, seen, thing, helping.words_of(self.world, seen), looked[0] or "", present, t=self.sim_time)
                for h in found:
                    h.deed = deed
        except Exception as err:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] help {me}: {err}")
            return
        if e is not None:
            self._did.update({k: (me, old, new) for k, (old, new) in e.changes.items()})
            self._keep_event(e, looked[1].mine)
        for h in found:
            self._think_owed(self._weigh, h, self.sim_time)

    def _keep_event(self, e: Any, mine: Any) -> None:
        """每样东西是怎么变成现在这样的：别人后来才发现碍了事，照这个算（_record_owed）。"""
        from owing import Event, then

        parts: Dict[str, Dict[Any, Any]] = {}
        for k, v in e.changes.items():
            parts.setdefault(k[3] if k[0] == "edge" else k[1], {})[k] = v
        for thing, changes in parts.items():
            last, own = self._events.get(thing, (None, False))
            new = Event(e.who, e.action, changes)
            same = last is not None and last.who == e.who
            self._events[thing] = (then(last, new), own) if same else (new, thing in mine)

    def _weigh(self, h: Any, at: float) -> None:
        """帮了多少就谢多少；碍了事的排队，当一次冲突记（_flush_conflicts）。在后台跑。"""
        import helping
        from conflicts import took

        amount, goal = helping.weigh(self.world, h, at)
        if not h.known:  # 不知道是谁：先挂着，问到了再说
            if amount and h.deed:
                import deeds

                deeds.wonder(self.world, h.to, h.deed, amount, goal)
                self._wondering().add(h.to)
        elif amount > 0:
            helping.thank(self.world, h, amount, at)
        elif amount < 0:
            things = sorted({k[1] for k in h.event.changes if k[0] != "edge"})
            thing = next((n for n in things if took(h.event, n)), h.named)
            with self._conflict_lock:
                self._conflict_queue.append({
                    "type": "set_back", "loser": h.to, "culprit": h.by, "item": thing, "goal": goal,
                    "how": f"{h.by} took it" if took(h.event, thing) else helping.how(h.event, thing)})

    def _wondering(self) -> set:
        """心里有事不知道是谁做的那些人。"""
        if self._puzzled is None:
            import deeds

            self._puzzled = set(deeds.puzzled(self.world))
        return self._puzzled

    def _found_out(self, name: str) -> None:
        """name 刚听说（看见）了是谁做的：帮了的谢，碍了的、到现在还没改回去的，当一次冲突记。"""
        if name not in self._wondering():
            return
        import deeds
        import helping
        from conflicts import took

        try:
            for d in deeds.told(self.world, name):
                e, thing = d["event"], d["thing"]
                if d["amount"] > 0:
                    helping.thank(self.world, helping.Effect(d["by"], name, e, [], named=thing), d["amount"], self.sim_time)
                elif deeds.stands(self.world, e):
                    with self._conflict_lock:
                        self._conflict_queue.append({
                            "type": "set_back", "loser": name, "culprit": d["by"], "item": thing, "goal": d["goal"], "event": e,
                            "how": f"{d['by']} took it" if took(e, thing) else helping.how(e, thing)})
            if name not in deeds.puzzled(self.world):
                self._wondering().discard(name)
        except Exception as err:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] found out {name}: {err}")

    def _note_items_taken(self, actor: str, action_name: str, items: Any) -> None:
        """actor 刚成功动了这些物品；被拿走 / 用掉的，排队检查谁的计划因此落空。"""
        from conflicts import item_exists, item_holder

        for item in items:
            self._touched[item] = (actor, action_name, self.sim_time)
            taker = self.get_agent_state(actor)
            self._taken_at[item] = taker.agent.location if taker is not None else None
            holder = item_holder(self.world, item)
            for c in self.conflicts:  # 拿走过别人要的，现在还了 / 赔了：看账清了多少（owed：None = 还在算，0 = 清了）
                if c["culprit"] == actor and c.get("owed", 0) != 0 and holder != actor and (
                        c["item"] == item or c["loser"] == holder):
                    self._think_owed(self._settle_owed, c, item, holder, self.sim_time)
            if holder == actor or (holder is None and not item_exists(self.world, item)):
                with self._conflict_lock:
                    self._conflict_queue.append(
                        {"type": "taken", "culprit": actor, "item": item, "action": action_name,
                         "t": self.sim_time}
                    )

    def _queue_failure_conflict(self, state: AgentState, action_name: str, args: List[str], reason: str) -> None:
        """动作失败时：如果是因为别人拿走了涉及的物品，记成一次冲突。可在决策线程里调用。"""
        from conflicts import item_exists, item_holder, item_names

        me = state.agent.name
        for item in item_names(self.world, args):
            if f"{me} is not holding {item}" in (reason or ""):
                continue  # 计划以为自己拿着，其实从没拿到：是规划失误，不是被抢
            # 只算「我定下计划之后」才被别人拿走的：照着过时信息做的计划不怪别人
            who, _, at = self._touched.get(item, (None, None, -1e9))
            if not who or who == me or at < state.last_decision_at:
                continue
            if self.sim_time - at > CONFLICT_MEMORY:
                continue
            # 只有东西真被对方拿走 / 用掉才算；只是被碰过（砍过的树还在原地）不算
            holder = item_holder(self.world, item)
            taken = holder == who or (holder is None and not item_exists(self.world, item))
            culprit = who if taken else None
            if culprit and not self._knows_who(state, culprit, item, holder):
                continue  # 只知道东西没了，不知道是谁：问到了再怪他（deeds.py）
            if culprit:
                with self._conflict_lock:
                    self._conflict_queue.append({
                        "type": "failed", "loser": me, "culprit": culprit, "item": item,
                        "how": f"{action_name} failed: {reason}",
                    })

    def _knows_who(self, state: AgentState, culprit: str, item: str, holder: Optional[str]) -> bool:
        """东西没了，她知不知道是 culprit：当时看见的、听说的，或者眼下就看见在他手里。"""
        import deeds

        me, taker = state.agent.name, self.get_agent_state(culprit)
        if holder == culprit and taker is not None and taker.agent.location == state.agent.location:
            deeds.saw_with(self.world, me, culprit, item, t=self.sim_time)
            deeds.told(self.world, me)  # 这就当场记了，不用再入一次账
            return True
        return deeds.knows(self.world, me, culprit, item)

    def _flush_conflicts(self) -> None:
        """主线程：让排队的冲突生效（打断落空的计划、触发器、记矛盾）。"""
        with self._conflict_lock:
            queue, self._conflict_queue = self._conflict_queue, []
            amends, self._amends = self._amends, []
            held_up, self._held_up = self._held_up, []
            ripples, self._ripples = self._ripples, []
        self._note_held_up(held_up)
        self._act_on_ripples(ripples)
        for c, cond in amends:
            self._plan_amends(c, cond)
        for c in queue:
            if c["type"] == "taken":
                for other in self.agents:
                    if other.agent.name == c["culprit"] or not self._plan_mentions(other, c["item"]):
                        continue
                    seen_by = self.get_agent_state(c["culprit"])
                    if seen_by is not None and seen_by.agent.location != other.agent.location:
                        continue  # 不在场的不知道：走到了才发现，或者有人告诉他
                    if other.agent.name in self._inflight:
                        continue  # 正在重新决策；新计划的预检会发现东西没了
                    if other.last_decision_at > c["t"]:
                        continue  # 计划是在东西被拿走之后才定的
                    if other.pending_action is not None:
                        continue  # 进行中的动作完成时会失败，到时再记
                    other.status = "failed"
                    other.replan_reason = f"{c['culprit']} took {c['item']}"
                    other.plan_error = other.replan_reason
                    self._record_conflict(
                        other, c["culprit"], c["item"], f"{c['culprit']} took it before you got there"
                    )
            else:
                state = self.get_agent_state(c["loser"])
                if state is not None:
                    self._record_conflict(state, c["culprit"], c["item"], c["how"], goal=c.get("goal"), event=c.get("event"))

    def _plan_mentions(self, state: AgentState, item: str) -> bool:
        steps = (state.current_plan or [])[state.plan_index:]
        return any(item in (args or []) for _, args in steps)

    def _record_conflict(self, loser: AgentState, culprit: str, item: str, how: str, *,
                         goal: Optional[Dict[str, Any]] = None, event: Any = None) -> None:
        """culprit 碍了 loser 的事：拿走了 item，或者把它弄成了别的样子（back：改回去的条件）。goal：碍的是哪件；不给就是手上这件。
        event：是哪件事（事后才知道的）；不给就是最后动它的那次。"""
        import helping
        from conflicts import CONFLICT_PRIORITY, RIVAL_PRIORITY, take_event
        from routine import format_clock
        from triggers import Trigger

        name = loser.agent.name
        recent = [
            c for c in self.conflicts[-12:]
            if (c["loser"], c["culprit"], c["item"]) == (name, culprit, item)
            and self.sim_time - c["t"] <= CONFLICT_MEMORY
        ]
        if recent:
            return
        entry = {
            "t": round(self.sim_time, 2),
            "clock": format_clock(self.sim_time),
            "loser": name,
            "culprit": culprit,
            "item": item,
            "how": how,
            "place": self._taken_at.get(item) or "",
            "owed": None,  # 亏了多少，后台算好填上
        }
        event, mine = (event, False) if event is not None else self._events.get(item, (None, False))
        if event is None or event.who != culprit:
            event, mine = take_event(culprit, item, self._taken_at.get(item)), False
        back = helping.put_right(event, item)
        if back:
            entry["back"] = back
        self.conflicts.append(entry)
        del self.conflicts[:-HISTORY_LIMIT]
        taker = self.get_agent_state(culprit)
        self._think_owed(self._record_owed, entry, dict(goal or loser.last_goal or {}), None if mine else event,
                         dict(taker.last_goal or {}) if taker is not None and not self._is_player(taker) else None)
        self._push_triggers(loser, [Trigger(
            "event", "conflict",
            f"{culprit} got in your way: {how}." if back else f"{culprit} took {item}, which you needed ({how}).",
            CONFLICT_PRIORITY, self.sim_time, {"with": culprit, "item": item},
        )])
        self._log(loser, "conflict", f"Held back by {culprit}" if back else f"Lost {item} to {culprit}", reason=how)
        rival = self.get_agent_state(culprit)
        if rival is not None:
            self._push_triggers(rival, [Trigger(
                "event", "rival", f"{name} is upset with you: {how}." if back else f"{name} wanted {item} too and is upset with you.",
                RIVAL_PRIORITY, self.sim_time, {"with": name, "item": item},
            )])
            self._log(rival, "conflict", f"Got in {name}'s way" if back else f"Took {item} that {name} wanted")
        if self.verbose:
            print(f"[CONFLICT] {culprit} took {item} from {name}")

    def _think_owed(self, fn: Any, *args: Any) -> None:
        """记账、清账都要规划一两次：放后台，别卡住这一拍。"""
        def run() -> None:
            with self._owed_lock:
                try:
                    fn(*args)
                except Exception as e:  # noqa: BLE001
                    if self.verbose:
                        print(f"[WARN] {fn.__name__}: {e}")

        if self.plan_workers > 1:
            self._thinkers().submit(run)
        else:
            run()

    def _record_owed(self, c: Dict[str, Any], goal: Dict[str, Any], event: Any,
                     own: Optional[Dict[str, Any]] = None) -> None:
        """谁亏谁：让他的事难了多少、误了多少期限就记多少（conflicts.harm），双方各记一笔；不碍事就不记，说不准的照记 1。
        event：他做的那件事（owing.Event）；None 是他用自己的东西，不亏谁。own：拿走的人自己在办的事（玩家是 None，补不补由玩家自己）；想得出补救的，排队放上他的清单。"""
        import dossier
        from conflicts import amends, due_of, harm, wants

        loser, culprit, item = c["loser"], c["culprit"], c["item"]
        if event is None:  # 用的是他自己的东西
            c["owed"] = 0.0
            return
        got = None
        try:
            want = wants(self.world, loser, goal)
            due, promise = due_of(self.world, loser, goal)
            got = harm(self.world, loser, event, want, due=due, now=c["t"])
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] how much {culprit} set {loser} back: {e}")
        if got is not None:
            c.update(want=want, was=got.was, due=due, late_was=got.late_was)
            if got.late > 0:
                c["held"] = (loser, promise, {"by": culprit, "item": item, "place": c.get("place") or "", "t": self._touched[item][2]
                                              if item in self._touched else c["t"], "late": got.late, "late_was": got.late_was,
                                              **({"how": c["how"]} if c.get("back") else {})})
                with self._conflict_lock:
                    self._held_up.append(c["held"])
        amount = c["owed"] = 1.0 if got is None else got.amount
        if amount <= 0:
            return
        late = got is not None and got.late > 0  # 步数没多多少，是误了时候
        kind = "set_back" if c.get("back") else "took_needed"
        did, i_did = (f"{culprit} got in my way: {c['how']}", f"I got in {loser}'s way: {c['how']}") if c.get("back") else (
            f"{culprit} took the {item} I needed", f"I took the {item} {loser} needed")
        dossier.record(self.world, loser, culprit, kind, "to_me",
                       text=did + (", and it made me late" if late else ""), amount=amount, at=c["t"])
        dossier.record(self.world, culprit, loser, kind, "by_me",
                       text=i_did + (", and it made them late" if late else ""), amount=amount, at=c["t"])
        cond = [] if own is None else amends(self.world, culprit, loser, item, c.get("want") or [], amount, own, back=c.get("back"))
        if cond:
            with self._conflict_lock:
                self._amends.append((c, cond))

    def _note_held_up(self, held_up: List[Tuple[str, str, Dict[str, Any]]]) -> None:
        """答应别人的事被人耽误了（或者不碍事了）：记在那条待办上，见了面好说（excuses.py）。"""
        import excuses

        for who, key, held in held_up:
            try:
                excuses.note(self.world, who, key, held)
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] held up {who}: {e}")

    def _plan_amends(self, c: Dict[str, Any], cond: List[Dict[str, Any]]) -> None:
        """补救记成他自己的一个念头：怎么办交给规划器，有空才办。cond 空 = 账清了，那个念头拿掉。"""
        import intents
        import todos

        who = c["culprit"]
        try:
            if not cond:
                todos.close(self.world, who, c.pop("amends", ""), status="done")
            elif c.get("owed"):
                c["amends"] = intents.ensure(self.world, who, {
                    "goal": "Achieve", "conditions": cond, "reason": f"I got in {c['loser']}'s way: {c['how']}" if c.get("back")
                    else f"I took the {c['item']} {c['loser']} needed",
                }, now=self.sim_time, when_free=True)
                state = self.get_agent_state(who)
                if c["amends"] and state is not None:
                    self._log(state, "intent", f"Wants to make it up to {c['loser']}", reason=c["how"] if c.get("back") else f"took {c['item']}")
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] amends {who}: {e}")

    def _settle_owed(self, c: Dict[str, Any], item: str, holder: Optional[str], at: float) -> None:
        """拿走东西的人后来还了、赔了：那件事不比本来难、也还来得及，账就清；还差一点就清一部分。
        当时说不准亏多少的，原物回到他手上才算。"""
        import dossier
        from conflicts import still_harder

        owed = c.get("owed")
        if not owed:
            return
        if "want" in c:
            left, late = still_harder(self.world, c["loser"], c["item"], c["want"], c["was"],
                                      due=c.get("due"), now=at, late_was=c.get("late_was") or 0.0, state=bool(c.get("back")))
            left = min(owed, left)
            if c.get("held"):  # 还了：来得及就不能拿它当理由；晚了的，误了多少按现在的算
                name, promise, held = c["held"]
                c["held"] = (name, promise, dict(held, late=min(held["late"], late), **({"back": at} if left < owed else {})))
                with self._conflict_lock:
                    self._held_up.append(c["held"])
        else:
            left = 0.0 if item == c["item"] and holder == c["loser"] else owed
        if left >= owed:
            return
        for a, b, role in ((c["loser"], c["culprit"], "to_me"), (c["culprit"], c["loser"], "by_me")):
            dossier.settle(self.world, a, b, "set_back" if c.get("back") else "took_needed", role, owed - left, since=c["t"], at=at)
        c["owed"] = left
        if not left and c.get("amends"):
            with self._conflict_lock:
                self._amends.append((c, []))

    # ----- 剧情 -----

    def _economy_step(self) -> None:
        """每个游戏小时：过期的委托撤下（价格、商店缺货、上架是内容包规则，见 content/rpg/rules/market.pl）。"""
        from job_board import tidy
        from routine import DAY_LENGTH_SECONDS

        due = getattr(self, "_next_economy_at", None)
        if due is not None and self.sim_time < due:
            return
        self._next_economy_at = self.sim_time + DAY_LENGTH_SECONDS / 24.0
        try:
            tidy(self.world, now=self.sim_time)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] job board: {e}")

    def _react_step(self, state: AgentState) -> bool:
        """要不要丢下手上的事马上行动（内容包规则 react/2，如打、追、逃）。接手了这个人这一拍就返回 True。

        正在做别的事：规则拿到 busy_since 自己决定打不打断；正在做上一个反应：让它做完这一下。
        """
        from rulebook import react

        name = state.agent.name
        checks = self.__dict__.setdefault("_react_checks", {})
        until = self.__dict__.setdefault("_react_until", {})
        pending = state.pending_action
        reacting = bool((state.last_goal or {}).get("reactive"))
        if pending is not None and reacting:
            return False
        if pending is None and reacting and state.current_plan and state.plan_index < len(state.current_plan):
            return False  # 反应的计划还有下一步（先走过去再打）：照常推进
        if self.sim_time < checks.get(name, -1.0):
            return False
        checks[name] = self.sim_time + 1.0  # 环顾四周不用每拍都做
        try:
            choice = react(self.world, name, at=self.sim_time,
                           busy_since=pending.started_at if pending is not None else None)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] react {name}: {e}")
            return False
        if not choice or not choice.get("plan"):
            return False
        if pending is not None:
            self._cancel_pending(state, apply=False)
        state.current_plan, state.plan_index = list(choice["plan"]), 0
        state.last_goal = {
            "goal": choice.get("goal") or "",
            "target_entity": choice.get("target") or "",
            "reason": choice.get("why") or "",
            "source": choice.get("source") or "react",
            "reactive": True,
        }
        until[name] = self.sim_time + 3.0
        self._log(state, "event", choice.get("text") or str(choice.get("goal") or ""), reason=choice.get("why") or "")
        self._start_next_step(state)
        return True

    def _rules_step(self) -> None:
        """时间过去：问内容包规则 tick/1 和分步的 tick/2（好感回落、回血、结盟……见 content/*/rules）。"""
        prev = getattr(self, "_rules_tick_at", None)
        self._rules_tick_at = self.sim_time
        if prev is None:
            return
        try:
            from rulebook import tick

            self._record_announcements(tick(self.world, prev, self.sim_time) or {})
            import deals

            deals.check(self.world, "", now=self.sim_time)  # 时间改了世界（不是谁的动作）：成立了的目标不算谁办成的
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] rules tick: {e}")
        for state in self.agents:
            if self.active_people is not None and state.agent.name not in self.active_people:
                continue  # 远处的人时间停住：走近了再叫醒（agent/lod.py）
            self._wake_waiting(state)

    def _wake_waiting(self, state: AgentState) -> None:
        """她做到一半在等别人办的约定了结了（东西送到 / 撤了）：叫醒她，接着做那件事（或另想办法）。
        不叫的话，靠触发器决策的人要等到别的事把她叫起来才会想起来。"""
        if self._is_player(state):
            return
        self._sweep_deps(state)

    def _end_bridge(self, state: AgentState, *, done: bool) -> None:
        """她自己补的那一步（deps.add_bridge）：计划做完了就算办成（挣钱、读、去看不一定有对得上的动作核销）；
        规划不出来 / 做不成就拿掉，等它的那条下一拍知道这条路没走通。"""
        import todos

        todo_key = str((state.last_goal or {}).get("todo_key") or "")
        if not todo_key:
            return
        name = state.agent.name
        try:
            t = next((x for x in todos.load(self.world, name) if todos.key(x) == todo_key), None)
            if t is None or not t.get("parent_todo"):
                return
            if done:
                todos.mark_done(self.world, name, todo_key)
                self._settle_done_todos(state)
            else:
                todos.close(self.world, name, todo_key, status="broken")
                self._log(state, "todo", f"That didn't work: {todos.text(t)}")
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] bridge end {name}: {e}")

    def _sweep_deps(self, state: AgentState) -> None:
        """清单上在等的（deps.sweep）：等到了 / 黄了就叫醒她；不再需要的子约定、补的那一步撤掉。"""
        import deps
        import todos
        from triggers import Trigger

        name = state.agent.name
        try:
            got = deps.sweep(self.world, name)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] deps {name}: {e}")
            return
        new = []
        for s in got["settled"]:
            what = todos.text(s["todo"])
            if s["status"] == "done":
                said = f"What you were waiting for came through ({s['text']}): go on with {what}."
            else:
                said = f"What you were waiting for fell through ({s['text']}): find another way to {what}."
            self._log(state, "todo", said)
            new.append(Trigger("event", "deal_settled", said, WAKE_TRIGGER_PRIORITY, self.sim_time,
                               data={"todo": todos.key(s["todo"]), "status": s["status"]}))
        for d in got["dropped"]:
            self._log(state, "todo", f"No longer needed, called off: {d['text']}")
            for n in d.get("notes") or []:
                self._log(state, "todo", n)
        self._push_triggers(state, new + self._tired_of_waiting(state))
        if got["waiting"]:
            self._see_ripples(name, got["waiting"])

    def _see_ripples(self, name: str, waiting: List[Dict[str, Any]]) -> None:
        """她等的东西要晚了、连累她答应别人的事：后台看还有没有别的办法（agent/ripple.py）。"""
        import ripple
        import todos

        def look(todo: Dict[str, Any], now: float) -> None:
            try:
                way = ripple.other_way(self.world, name, todo, now=now)
            except Exception as e:  # noqa: BLE001  看不出来就当没有：去说一声总不会错
                way = False
                if self.verbose:
                    print(f"[WARN] other way {name}: {e}")
            with self._conflict_lock:
                self._ripples.append((name, todos.key(todo), way))

        try:
            for t in ripple.news(self.world, name, waiting, now=self.sim_time):
                self._think_owed(look, t, self.sim_time)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] ripple {name}: {e}")

    def _act_on_ripples(self, ripples: List[Tuple[str, str, bool]]) -> None:
        """主线程：有别的办法就不等了（撤掉那笔，_sweep_deps 叫醒她另想办法），没有就去跟等着的人说一声。"""
        import deps
        import ripple
        import todos
        from triggers import Trigger

        for name, todo_key, way in ripples:
            state = self.get_agent_state(name)
            try:
                t = todos.by_key(self.world, name, todo_key)
                if state is None or t is None or not deps.blocked(t) \
                        or ripple.late(self.world, name, t, now=self.sim_time) is None:
                    continue  # 想的工夫里已经等到了、说过了
                if way:
                    notes = ripple.switch(self.world, name, t)
                    self._log(state, "decision", f"Can't wait any longer to {todos.text(t)}: finding another way")
                    for n in notes:
                        self._log(state, "todo", n)
                elif ripple.go_and_say(self.world, name, t, now=self.sim_time):
                    said = f"You will be late to {todos.text(t)}: go and tell {t['for']} before they wait for nothing."
                    self._log(state, "todo", said)
                    self._push_triggers(state, [Trigger("event", "late_ahead", said, WAKE_TRIGGER_PRIORITY, self.sim_time,
                                                        data={"todo": todo_key})])
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] act on ripple {name}: {e}")

    def _tired_of_waiting(self, state: AgentState) -> List[Any]:
        """清单上等别人办的约定，等了一天还没影：提醒她一句（以后每多等一天再提一次），接着等、去催还是换个办法由她定。"""
        import deals
        import deps
        import todos
        from triggers import Trigger

        if getattr(self, "force_mock", True) or self._is_player(state):  # 规则模式不看触发器
            return []
        name, out = state.agent.name, []
        try:
            for t in todos.load(self.world, name):
                for ref in deps.hard(t):
                    deal = deals.load(self.world, str(ref["deal"])) if ref.get("deal") else None
                    if not deal:
                        continue
                    since = max(float(deal.get("since") or 0), state.waited_told.get(str(ref["deal"]), 0.0))
                    if self.sim_time - since < WAIT_REMIND_AFTER:
                        continue
                    state.waited_told[str(ref["deal"])] = self.sim_time
                    said = (f"You are still waiting ({deps.text(self.world, name, ref)}) so you can {todos.text(t)}, and "
                            f"nothing has come of it for a day or more. Keep waiting, go and ask them, or find another way?")
                    self._log(state, "todo", said)
                    out.append(Trigger("event", "still_waiting", said, STUCK_TRIGGER_PRIORITY, self.sim_time))
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] waiting {name}: {e}")
        return out

    def record_conversation(self, a: str, b: str, location: str, lines: List[Any]) -> None:
        from sources import LINE_KEYS

        said = [
            {"speaker": str(ln.get("speaker") or ""), "text": str(ln.get("text") or ""),
             **{k: ln[k] for k in LINE_KEYS if ln.get(k)}}  # 话题、用到的语料
            for ln in lines or []
            if isinstance(ln, dict) and ln.get("text")
        ]
        if not said:
            return
        self._conversation_seq = getattr(self, "_conversation_seq", 0) + 1
        self.conversations.append({
            "id": f"{self._conversation_seq}:{a}:{b}",
            "t": round(self.sim_time, 2),
            "a": a,
            "b": b,
            "location": location,
            "lines": said,
        })
        del self.conversations[:-CONVERSATION_LIMIT]
        log = self.chat_logs.setdefault(chat_key(a, b), [])
        log.append({"t": round(self.sim_time, 2), "location": location, "lines": said})
        while len(log) > 1 and sum(len(c["lines"]) for c in log) > CHAT_LOG_LINES:
            log.pop(0)
        for hook in list(self.hooks):
            if hasattr(hook, "on_conversation"):
                try:
                    hook.on_conversation(self, a, b)
                except Exception as e:  # noqa: BLE001
                    if self.verbose:
                        print(f"[WARN] conversation hook {type(hook).__name__}: {e}")

    def _feelings_after(self, agent: AgentProfile, action_name: str, args: List[str]) -> None:
        """送东西、做成买卖之类的事会改变别人对他的好感（见 relations.py）。"""
        try:
            from registry import get_registry
            from relations import after_action

            action = get_registry().get(action_name)
            if action is None:
                return
            params = {p.name: str(v) for p, v in zip(action.parameters, args)}
            out = after_action(self.world, agent.name, action_name, params, at=self.sim_time) or {}
            state = self.get_agent_state(agent.name)
            for note in out.get("notes") or []:  # 规则要告诉做的人的话（收了多少数、上架了什么……）
                if state is not None and note:
                    self._log(state, "event", note)
            self._record_announcements(out)  # 规则发的新闻（announce）：进大事记，大家都听说
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] feelings after {action_name}: {e}")

    def heard(self, name: str, other: str, lines: List[Any], no_deal: str = "") -> bool:
        """name 刚和 other 说完话：推一个「要不要因此改主意」的触发器（带上说了什么）。"""
        from triggers import Trigger

        self._found_out(name)
        state = self.get_agent_state(name)
        if state is None or self._is_player(state) or self._routine_only(state):
            return False  # 玩家自己拿主意；背景 NPC 只照日程，聊什么都不改主意
        state.pacing = {}  # 聊过了：有新的话头，再去一趟说得过去
        other_state = self.get_agent_state(other)
        from_player = other_state is not None and self._is_player(other_state)
        said = [
            f'{ln.get("speaker")}: "{ln.get("text")}"'
            for ln in (lines or [])[-6:]
            if isinstance(ln, dict) and ln.get("text")
        ]
        if said:
            text = f"You just talked with {other}: " + " / ".join(said)
        else:
            text = f"You just talked with {other}."
        if no_deal:  # 嘴上说了却办不到的（ability.cannot）：没立约，别干等
            text += f" But nothing was agreed: {no_deal}. Don't wait for it."
        if from_player:
            text += f" If {other} asked you for something, decide whether to do it."
        # 同一个人的新一轮对话替换旧的（别让聊天把触发器队列塞满）
        state.pending_triggers = [
            t for t in state.pending_triggers
            if not (t.kind == "conversation" and (t.data or {}).get("with") == other)
        ]
        prio = PLAYER_TALK_PRIORITY if from_player else TALK_PRIORITY
        self._push_triggers(state, [Trigger("event", "conversation", text[:600], prio, self.sim_time, {"with": other})])
        return True

    def said_to(self, name: str, other: str, limit: int = 4) -> List[str]:
        """name 在之前的对话里对 other 说过的话（最近 limit 句，旧的在前）。"""
        out: List[str] = []
        for c in reversed(self.conversations):
            if {c.get("a"), c.get("b")} != {name, other}:
                continue
            mine = [str(ln.get("text") or "") for ln in c.get("lines") or [] if ln.get("speaker") == name]
            out = mine + out
            if len(out) >= limit:
                break
        return out[-limit:]

    def chat_log(self, a: str, b: str) -> List[Dict[str, Any]]:
        """a 和 b 之间聊过的话（一段一段，旧的在前），每段带上那时的钟点。"""
        from routine import format_clock

        return [{**c, "clock": format_clock(float(c.get("t") or 0.0))}
                for c in self.chat_logs.get(chat_key(a, b)) or []]

    def recent_talk(self, name: str) -> str:
        """决策用：最近和谁说过什么（逐句原话）。"""
        out = []
        for c in reversed(self.conversations):
            if self.sim_time - float(c.get("t") or 0.0) > RECENT_TALK_WINDOW:
                break
            if name not in (c.get("a"), c.get("b")):
                continue
            other = c["b"] if c.get("a") == name else c.get("a")
            said = "\n".join(f'  {ln.get("speaker")}: "{ln.get("text")}"' for ln in c.get("lines") or [])
            out.append(f"With {other} at {c.get('location') or 'here'}:\n{said}")
            if len(out) >= 2:
                break
        return "\n".join(reversed(out))

    def engage(self, name: str, by: str, seconds: float) -> bool:
        """让 name 站着陪 by 说话 seconds 模拟秒（不开始新步骤 / 不做新决策）。"""
        state = self.get_agent_state(name)
        if state is None or self._is_player(state):
            return False
        state.engaged_by = by
        state.engaged_until = max(state.engaged_until, self.sim_time + max(0.0, seconds))
        other = self.get_agent_state(by)
        if self._is_player(other) if other is not None else self._name_is_player(by):
            state.chat_wall = time.monotonic()
        return True

    def release(self, name: str, by: str) -> None:
        """by 不聊了：name 可以走了。"""
        state = self.get_agent_state(name)
        if state is not None and state.engaged_by == by:
            state.engaged_by, state.engaged_until, state.chat_wall = None, 0.0, 0.0
        try:  # 这段话说完了：双方的关系档案各总结一次
            import dossier

            dossier.flush(self.world, name, by)
        except Exception:  # noqa: BLE001
            pass

    def lose_sight(self, name: str) -> List[str]:
        """name 刚隐身（stealth.py）：NPC 手上跟他有关的事当场放下，不再等他、不再想他。返回放下了事的人。"""
        from stealth import about

        out = []
        for state in self.agents:
            if state.agent.name == name or self._is_player(state):
                continue
            state.pending_triggers = [
                t for t in state.pending_triggers if name not in (t.data or {}).values() and name not in t.text]
            if state.engaged_by == name:
                self.release(state.agent.name, name)
            plan = [args for _, args in (state.current_plan or [])[state.plan_index:]]
            doing = [state.pending_action.args] if state.pending_action is not None else []
            if not about([name], state.last_goal if plan or doing else None, plan + doing):
                continue
            self._cancel_pending(state, apply=False)
            state.current_plan, state.plan_index, state.last_goal = None, 0, None
            state.waiting_for = None
            state.status = "idle"
            self._log(state, "event", f"Lost sight of {name}", reason="nowhere to be seen")
            out.append(state.agent.name)
        return out

    def _name_is_player(self, name: str) -> bool:
        try:
            rows = self.world.run_query(
                "MATCH (p:Person {name: $n}) RETURN coalesce(p.is_player, false) OR p.role = 'player' AS pl", n=name
            ) or []
        except Exception:  # noqa: BLE001
            return False
        return bool(rows and rows[0].get("pl"))

    def chatting_with_player(self) -> Optional[str]:
        """正在和玩家聊天的 NPC（玩家最近 CHAT_PAUSE_SECONDS 真实秒内还在说话）；没有返回 None。"""
        if CHAT_PAUSE_SECONDS <= 0:
            return None
        now = time.monotonic()
        for state in self.agents:
            if not state.chat_wall or not state.engaged_by:
                continue
            if now - state.chat_wall > CHAT_PAUSE_SECONDS:
                state.chat_wall = 0.0  # 玩家走开了：不再停表（NPC 照常等到 engaged_until）
                continue
            return state.agent.name
        return None

    def time_held(self) -> str:
        """世界停表的原因（"" = 照常走）。"""
        who = self.chatting_with_player()
        if who:
            return f"talking with {who}"
        if any(getattr(h, "holds_time", None) and h.holds_time(self) for h in list(self.hooks)):
            return "waiting for your choice"
        return ""

    def _engaged(self, state: AgentState, *, besides: Optional[str] = None) -> bool:
        """有人叫住了 state（besides 本人叫的不算）且还没超时。"""
        if not state.engaged_by or state.engaged_by == besides:
            return False
        if self.sim_time >= state.engaged_until:
            state.engaged_by, state.engaged_until = None, 0.0
            return False
        return True

    def _talk_partner(self, state: AgentState, action_name: str, args: List[str]) -> Optional[AgentState]:
        """搭话对象（由本循环驱动的 NPC）；玩家 / 非对话动作返回 None。"""
        if action_name != act("converse") or len(args) < 2:
            return None
        other = args[1] if args[0] == state.agent.name else args[0]
        partner = self.get_agent_state(other) if other and other != state.agent.name else None
        if partner is None or self._is_player(partner):
            return None
        return partner

    def _wait_for_partner(self, state: AgentState, partner: AgentState) -> Dict[str, Any]:
        """对方手头有事：叫住他（这一步做完就别走），自己原地等到那时再出发。"""
        busy_until = partner.pending_action.completes_at if partner.pending_action else partner.engaged_until
        if not self._engaged(partner):
            partner.engaged_by = state.agent.name
            partner.engaged_until = busy_until + ENGAGE_WAIT
        wait = min(max(0.2, busy_until - self.sim_time + 0.05), ENGAGE_WAIT)
        state.pending_action = PendingAction(
            name=act("idle"), args=[state.agent.name], started_at=self.sim_time,
            duration=wait, completes_at=self.sim_time + wait, hold=True,
        )
        state.sim_busy_until = state.pending_action.completes_at
        state.status = "waiting"
        state.waiting_for = partner.agent.name
        return {"action": act("idle"), "args": [state.agent.name], "started": True, "waiting_for": partner.agent.name,
                "duration": wait, "completes_at": state.pending_action.completes_at, "step": state.plan_index + 1}

    def _hold_while_talking(self, names: List[str], lines: List[Any]) -> None:
        """两人站着把这段话说完（台词的阅读时间）再各干各的；手头有事的人不打断。"""
        wall = sum(reading_seconds(str(ln.get("text") or "")) for ln in lines if isinstance(ln, dict))
        hold = wall * max(0.0, self.sim_per_wall)
        if hold <= 0:
            return
        for name in names:
            state = self.get_agent_state(name)
            if state is None or state.pending_action is not None:
                continue
            state.pending_action = PendingAction(
                name=act("idle"), args=[name], started_at=self.sim_time,
                duration=hold, completes_at=self.sim_time + hold, hold=True,
            )
            state.sim_busy_until = state.pending_action.completes_at
            state.status = "talking"

    def _prefetch_talk(self, state: AgentState, action_name: str, args: List[str]) -> None:
        """出发去搭话时就在后台写台词（只生成不写图），走到了直接说。"""
        name = state.agent.name
        old = self._talk_prefetch.pop(name, None)
        if old is not None:
            old["future"].cancel()
        # Rule-based NPCs (rule mode, or routine-only people) talk without the LLM: nothing to write ahead,
        # unless the LLM puts their lines into words (voice mode).
        if action_name != act("converse") or len(args) < 3 or (
                self._rule_based_name(state.agent) and self.mode != "voice"):
            return
        from dialogue_service import generate_talk_dialogue

        listener = self.get_agent_state(args[1])
        to_player = listener is not None and self._is_player(listener)
        if self._talk_pool is None:
            self._talk_pool = ThreadPoolExecutor(
                max_workers=max(1, TALK_PREFETCH_WORKERS), thread_name_prefix="npc-talk"
            )
        future = self._talk_pool.submit(
            generate_talk_dialogue, self.world, args[0], args[1], args[2],
            memory=self.memory, listener_speaks=not to_player, apply_trust=False,
            # 预生成的台词可能用不上：工具只查不做（不递东西）
            loop=self, tool_actions=False, talk=self.talk_style,
        )
        self._talk_prefetch[name] = {"key": tuple(args), "future": future, "t0": time.monotonic()}

    def _awaiting_lines(self, state: AgentState) -> bool:
        """到点的搭话台词还在后台写：把动作往后顺延一点、叫住对方，返回 True。超时就不等了。"""
        pending = state.pending_action
        if pending is None or pending.hold or pending.name != act("converse"):
            return False
        entry = self._talk_prefetch.get(state.agent.name)
        if entry is None or entry["key"] != tuple(pending.args) or entry["future"].done():
            return False
        if time.monotonic() - entry["t0"] > TALK_PREFETCH_TIMEOUT:
            entry["timed_out"] = True
            return False
        pending.completes_at = self.sim_time + TALK_WAIT_STEP
        state.sim_busy_until = pending.completes_at
        for other in pending.args[:2]:
            if other != state.agent.name:
                self.engage(other, state.agent.name, TALK_WAIT_STEP + ENGAGE_MARGIN)
        return True

    def _take_prefetched_talk(self, name: str, args: List[str]) -> Optional[Dict[str, Any]]:
        """取出预生成的台词；没有预生成（instant / 规则角色）返回 None，由调用方当场生成。"""
        entry = self._talk_prefetch.pop(name, None)
        if entry is None or entry["key"] != tuple(args):
            if entry is not None:
                entry["future"].cancel()
            return None
        from dialogue_service import unavailable_dialogue

        future = entry["future"]
        if entry.get("timed_out") and not future.done():
            future.cancel()
            return unavailable_dialogue(args[0], args[1], args[2], "dialogue generation timed out")
        try:
            # 正常路径上已经写好；只有被强制结束动作（_cancel_pending apply=True）时才可能在这里等
            left = max(1.0, TALK_PREFETCH_TIMEOUT - (time.monotonic() - entry["t0"]))
            return future.result(timeout=left)
        except Exception as e:  # noqa: BLE001
            return unavailable_dialogue(args[0], args[1], args[2], f"dialogue generation failed: {e}")

    def _run_hooks(self) -> None:
        for hook in list(self.hooks):
            try:
                hook.on_tick(self)
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] tick hook {type(hook).__name__}: {e}")

    def _pool(self) -> ThreadPoolExecutor:
        if self._plan_pool is None:
            self._plan_pool = ThreadPoolExecutor(
                max_workers=self.plan_workers, thread_name_prefix="npc-plan"
            )
        return self._plan_pool

    def _log(self, state: AgentState, kind: str, text: str, **detail: Any) -> None:
        from routine import format_clock

        entry: Dict[str, Any] = {
            "t": round(self.sim_time, 2),
            "clock": format_clock(self.sim_time),
            "kind": kind,
            "text": text,
        }
        # 每一步都记下是为了哪个目标、当时为什么这么决定（历史里每条都看得到理由）
        own_step = detail.pop("own_step", True)
        goal = state.last_goal or {}
        if kind in ("start", "done", "failed") and own_step and goal:
            entry["for_goal"] = {k: goal.get(k) for k in ("goal", "target_entity", "interact_action") if goal.get(k)}
            why = goal.get("reason") or goal.get("reasoning")
            if why:
                entry["why"] = str(why)
            if goal.get("source"):
                entry["goal_source"] = goal.get("source")
        entry.update({k: v for k, v in detail.items() if v not in (None, "", [], {})})
        last = state.history[-1] if state.history else None
        if (
            last is not None
            and last.get("kind") == kind
            and last.get("text") == text
            and last.get("message") == entry.get("message")
            and not entry.get("dialogue")
        ):
            # 同一件事连着记（"没事可做，等着" × 7）：合成一条，记次数和最后一次的时间，历史不被刷屏
            entry["count"] = int(last.get("count") or 1) + 1
            entry["first_clock"] = last.get("first_clock") or last.get("clock")
            state.history[-1] = entry
            return
        state.history.append(entry)
        if len(state.history) > HISTORY_LIMIT:
            del state.history[:-HISTORY_LIMIT]

    def _remaining_plan(self, state: AgentState) -> List[str]:
        if not state.current_plan:
            return []
        return [_step_text(s) for s in state.current_plan[state.plan_index:]]

    def _decide_and_plan(
        self,
        state: AgentState,
        *,
        instant: bool = False,
    ) -> Dict[str, Any]:
        out = self._decide_and_plan_core(state, instant=instant)
        triggers = [t.get("text") for t in state.last_triggers if isinstance(t, dict) and t.get("text")]
        goal = state.last_goal or {}
        if out.get("kept"):
            text, reason, outcome = f"Keeps current plan: {_goal_text(goal)}", None, "kept"
        elif out.get("fallback") == "wait":
            text, reason, outcome = "Nothing actionable — waits", goal.get("reason"), "wait"
        elif out.get("goal"):
            g = out["goal"]
            goal = g
            text = _goal_text(g)
            outcome = "chosen"
            if not state.current_plan:
                text += " (already satisfied)"
                outcome = "satisfied"
            reason = g.get("reason") or g.get("reasoning")
        else:
            text, reason, outcome = "Could not decide", state.plan_error, "none"
        self._log(
            state,
            "decision",
            text,
            reason=reason,
            source=(out.get("goal") or {}).get("source"),
            mode=state.decision_mode,
            triggers=triggers,
            plan=self._remaining_plan(state),
            goal=dict(goal) if goal else None,
            outcome=outcome,
        )
        self._remember_doing(state, goal if outcome == "chosen" else None, reason)
        return out

    def _remember_doing(self, state: AgentState, goal: Optional[Dict[str, Any]], reason: Any) -> None:
        """把「正在做什么、为什么」写在人身上：聊天时他说得出自己在忙什么、缺什么。
        选了 Talk + topic（Gain information 带 topic）：话题也记上，她开口时会说起它（asking.py）。"""
        if goal and goal.get("topic") and goal.get("goal") == "Gain information" and goal.get("target_entity"):
            try:
                import asking

                about = str(goal.get("about") or "")
                if not about and not goal.get("telling"):  # 她自己决定去问的：是不是为了卡着的那件事
                    import intents
                    import leads

                    about = leads.topic_about([g for it in intents.load(self.world, state.agent.name)
                                               for g in it["gaps"]], str(goal["target_entity"]), str(goal["topic"]))
                    about = about or leads.subject_in(self.world, goal["topic"],
                                                      besides=(state.agent.name, str(goal["target_entity"])))
                asking.set_topic(self.world, state.agent.name, str(goal["target_entity"]), str(goal["topic"]),
                                 now=self.sim_time, about=about)
            except Exception as e:  # noqa: BLE001
                if self.verbose:
                    print(f"[WARN] talk topic {state.agent.name}: {e}")
        try:
            from narration import goal_phrase

            text = ""
            if goal:
                text = goal_phrase(goal, self.world)
                if reason:
                    text += f" (because {str(reason)[:160]})"
            self.world.run_query("MATCH (p:Person {name: $n}) SET p.doing = $d", n=state.agent.name, d=text)
        except Exception:  # noqa: BLE001
            pass

    def _decide_and_plan_core(
        self,
        state: AgentState,
        *,
        instant: bool = False,
    ) -> Dict[str, Any]:
        agent = state.agent
        decider = getattr(agent, "_decider", None)
        out: Dict[str, Any] = {"decided": False}

        state.status = "deciding"
        if self.verbose:
            print(f"[THINK] [{agent.name}] deciding | location: {agent.location} | HP: {agent.hp}")

        # 供 PromptBuilder 显示正确的一日时段
        agent._sim_time = self.sim_time  # noqa: SLF001

        # 消费触发器：告诉 LLM「为什么现在要做决定」
        from triggers import describe_triggers

        triggers = list(state.pending_triggers)
        state.pending_triggers = []
        state.last_triggers = [t.to_dict() for t in triggers]
        state.last_decision_at = self.sim_time
        agent._trigger_context = describe_triggers(triggers)  # noqa: SLF001
        agent._recent_talk = self.recent_talk(agent.name)  # noqa: SLF001
        # 开了工具的人（npc_tools）决策时可以翻自己的行为日志
        agent._tool_loop = self  # noqa: SLF001
        in_plan = bool(state.current_plan and state.plan_index < len(state.current_plan))
        if self.verbose and triggers:
            print(f"   triggered by: {', '.join(t.kind for t in triggers)}")

        # 清空旧候选，重新生成
        agent.goal_manager.clear_all()
        routine_only = self._routine_only(state)
        routine_cands = self._routine_candidates(state)
        if not self._is_player(state):
            # 答应了的事：办成 / 过期的先交代掉，还没办的排进候选（大模型这拍没想起来，代码也会接着办）
            self._review_todos(state)
            routine_cands = self._with_todos(state, routine_cands)
        if routine_only:
            # 背景 NPC：只看日程（含日程里的「和周围的人聊聊」），不管物品动作、不随性格找事做；答应了的事照办
            routine_cands = [c for c in routine_cands
                             if (c or {}).get("source") in ("routine", "social_interrupt", "shop", "todo")
                             or (c or {}).get("rules")]
        ephemeral_cands = [] if routine_only else self._ephemeral_action_candidates(state)
        done_already = ""  # 大模型选的动作已经做过了（同一封信再读一遍）：告诉她，不随便派她去走走
        turned_down = False  # 大模型选了，可这拍办不了（清单上在等别人的、对方没要过的）：也不替她随便派一件
        has_routine = self._has_routine(state)
        # 先前卡住的打算：线索找到了（现在规划得出来）就接着做，这一拍不用再问大模型
        resumed = None
        if self.mode == "voice" and not routine_only and not self._is_player(state):
            self._big_goal(state, triggers)
        if not routine_only and not in_plan and not self._is_player(state):
            resumed = self._resume_intent(state, free=not any(
                (c or {}).get("source") in ("survival", "item_script", "fire_emergency", "todo", "promise")
                for c in routine_cands))
        # 不用大模型的：自己清单上有卡着的事，先顺着线索想办法；一条路都走不了才随便找事做
        pursuing = self._rule_based(state) and resumed is None and bool(self._stuck_before(state, []))
        if pursuing:
            ephemeral_cands = []
        if routine_only:
            candidates = list(routine_cands)
            state.decision_mode = "routine"
            state.decision_process = {
                "planner": "routine",
                "note": "Background NPC: follows the daily routine only (no LLM decisions)",
                "routine": routine_cands[0] if routine_cands else None,
            }
        elif self.force_mock:
            from profile_planner import profile_aware_pick_goal

            # 有日程的人：日程满足后就待在原地，不随机找事做
            fallback = [] if has_routine or pursuing else [profile_aware_pick_goal(self.world, agent)]
            candidates = list(routine_cands) + list(ephemeral_cands) + fallback
            state.decision_mode = "mock"
            state.decision_process = {
                "planner": "profile_aware",
                "settings": agent.get_settings_summary(),
                "note": "Rule-based decision: routine + ephemeral interact actions + personality",
                "routine": routine_cands[0] if routine_cands else None,
                "ephemeral_n": len(ephemeral_cands),
            }
        else:
            candidates = [] if resumed is not None else agent.generate_candidate_goals(
                decider=decider,
                parent_goal=None,
                current_goal=(
                    (state.last_goal.get("goal") if state.last_goal else None)
                    or agent.goal
                    or None
                ),
                last_action_result=state.last_action_result.message
                if state.last_action_result
                else None,
                last_action_success=state.last_action_result.success
                if state.last_action_result
                else True,
                num_candidates=1,
                verbose=self.verbose,
            )
            llm_cands = [dict(c or {}, source=(c or {}).get("source") or "llm") for c in candidates or []]
            state.left_alone = False
            llm_cands = self._todo_from_llm(state, llm_cands)
            # 替人办事只办他要过的东西：大模型点名的东西对方没要过，这拍不用，下次决策时告诉她为什么；
            # 没写对象的目标（"Use item" 没说用什么）同样退回
            from goal_terms import missing_target

            kept_cands = []
            for c in llm_cands:
                why_not = missing_target(c) or self._unasked(state, c)
                if not why_not:
                    if c.pop("also_asked", None) is not None:
                        # 几样里的一样：现在就记进待办，这拍只办得了一件，别的也不会忘
                        self._add_todo(state, dict(c, goal=c.get("goal") or c.get("final_goal")))
                    kept_cands.append(c)
                    continue
                c.pop("also_asked", None)
                label = "No target" if missing_target(c) else "Not asked for"
                self._log(state, "decision", f"{label}: {_goal_text(dict(c, goal=c.get('goal') or c.get('final_goal')))}",
                          reason=why_not)
                from triggers import Trigger

                self._push_triggers(state, [Trigger("event", "not_asked", why_not, 0.6, self.sim_time)])
            llm_cands = kept_cands
            turned_down = bool(candidates) and not llm_cands and not state.left_alone
            candidates = (
                list(routine_cands)
                + list(ephemeral_cands)
                + llm_cands
            )
            state.decision_mode = "llm"
            state.decision_process = {
                "force_mock": False,
                "settings": agent.get_settings_summary(),
                "note": "Triggered LLM decision; routine / item signals are fallbacks",
                "triggers": state.last_triggers,
                "routine": routine_cands[0] if routine_cands else None,
                "ephemeral_n": len(ephemeral_cands),
            }
        state.candidate_goals = list(candidates)
        state.decision_steps = []

        # 刚失败过的目标先不选；过了一阵（东西长回来了、拿到工具了）再试，别永远拉黑
        expired = [k for k in state.tried_goal_keys
                   if self.sim_time - state.tried_goal_at.get(k, self.sim_time) >= RETRY_GOAL_AFTER]
        for k in expired:
            state.tried_goal_keys.remove(k)
            state.tried_goal_at.pop(k, None)
        exclude = list(state.tried_goal_keys)
        llm_goal = None
        llm_chose = False  # llm_goal 真是大模型这拍选的（不是待办、规则排出来的）
        if candidates:
            # 展示「非日程」的首个 LLM/规则候选，便于 UI 对比
            for c in candidates:
                if (c or {}).get("source") in (
                    "routine",
                    "social_interrupt",
                    "item_script",
                    "fire_emergency",
                    "ephemeral_action",
                    "survival",
                ):
                    continue
                c0 = dict(c or {})
                if not c0.get("goal") and c0.get("final_goal"):
                    c0["goal"] = c0.get("final_goal")
                llm_goal = {
                    "goal": c0.get("goal"),
                    "target_entity": c0.get("target_entity"),
                    "interact_action": c0.get("interact_action"),
                    **{k: c0[k] for k in ("todo_key", "method", "at_location", "ask_from") if c0.get(k)},
                    **({"args": list(c0["args"])} if c0.get("args") else {}),
                    **({"conditions": list(c0["conditions"])} if c0.get("conditions") else {}),  # Achieve
                    "reason": c0.get("reason") or "",
                }
                llm_chose = c0.get("source") == "llm"
                break

        picked = None
        # 日程里到点进入持续状态的动作（上班、睡觉……哪些算由内容里动作的 enter_state 决定）：到点就去，
        # 之后只有急事打断，不让临时起意（看到有人来、听到新闻）把人从岗位上一趟趟叫走
        if picked is None and not any(
            (rc or {}).get("source") in ("item_script", "fire_emergency") for rc in routine_cands
        ):
            for rc in routine_cands:
                if (rc or {}).get("source") != "routine" or rc.get("goal") != "Perform action" \
                        or not _enters_state(rc.get("target_entity")):
                    continue
                assessed = assess_goal(self.world, agent.name, rc, engines=self.plan_engines)
                if assessed.ok and not assessed.already_satisfied and assessed.plan:
                    picked = assessed
                    break
        if picked is None and resumed is not None:
            picked = resumed
            self._take_up_intent(state, resumed)
            state.decision_mode = "intent"
            state.decision_process = {"planner": "intent", "note": "Resumed an earlier plan: what was missing is found",
                                      "goal": _goal_text(resumed.goal_data)}
        if picked is None and not self._rule_based(state):
            # LLM 自己的选择优先；与当前目标相同则继续原计划
            for c in candidates:
                if (c or {}).get("source") != "llm":
                    continue
                c0 = dict(c)
                if not c0.get("goal") and c0.get("final_goal"):
                    c0["goal"] = c0.get("final_goal")
                if in_plan and _goal_key(c0) == _goal_key(state.last_goal):
                    state.status = "ready"
                    out.update({"decided": True, "kept": True})
                    if self.verbose:
                        print(f"[GOAL] [{agent.name}] keeps current plan")
                    return out
                assessed = assess_goal(self.world, agent.name, c0, engines=self.plan_engines)
                if _goal_key(assessed.goal_data) in exclude:
                    continue
                if assessed.ok and not assessed.already_satisfied and assessed.plan:
                    picked = assessed
                    break
                if assessed.ok and assessed.already_satisfied and c0.get("goal") == "Perform action":
                    done_already = _goal_text(c0)
            if picked is None and in_plan:
                # 被打断但 LLM 没给出更好的可行目标：继续原计划
                state.status = "ready"
                out.update({"decided": True, "kept": True})
                return out

        # 物品脚本告警 / 日程优先（规则模式，或 LLM 目标不可行时的兜底）
        for rc in ([] if picked is not None else routine_cands):
            if rc.get("source") not in ("survival", "item_script", "fire_emergency") and not rc.get("paid"):
                continue
            assessed = assess_goal(
                self.world,
                agent.name,
                rc,
                engines=self.plan_engines,
            )
            self._note_survival_result(state, rc, assessed)
            self._note_alert_result(state, rc, assessed)
            key = _goal_key(assessed.goal_data)
            if key in exclude:
                continue
            if rc.get("source") == "item_script" and _just_waits(assessed.plan):
                continue
            if assessed.ok and not assessed.already_satisfied and assessed.plan:
                picked = assessed
                break

        if picked is None:
            for rc in routine_cands:
                need_travel = (
                    rc.get("goal") == "Go to location"
                    and rc.get("target_entity")
                    and rc.get("target_entity") != agent.location
                )
                if not need_travel and rc.get("source") == "routine":
                    continue
                if rc.get("source") in ("item_script", "fire_emergency"):
                    continue
                assessed = assess_goal(
                    self.world,
                    agent.name,
                    rc,
                    engines=self.plan_engines,
                )
                key = _goal_key(assessed.goal_data)
                if key in exclude:
                    continue
                if assessed.ok and not assessed.already_satisfied and assessed.plan:
                    picked = assessed
                    break

        if picked is None:
            picked = pick_best_feasible(
                self.world,
                agent.name,
                candidates,
                engines=self.plan_engines,
                exclude_goals=exclude,
            )

        def by_profile() -> Any:
            """没有别的事可做：按性格随便找一件。"""
            try:
                from profile_planner import profile_aware_pick_goal

                fallback = profile_aware_pick_goal(self.world, agent)
                state.decision_mode = "profile"
                state.decision_process = {
                    "planner": "profile_aware",
                    "settings": agent.get_settings_summary(),
                    "note": "Rule fallback after all candidates infeasible or already satisfied",
                    "llm_goal_overridden": llm_goal,
                    "fallback_goal": {
                        "goal": fallback.get("goal"),
                        "target_entity": fallback.get("target_entity"),
                    },
                }
                state.candidate_goals = [fallback]
                if self.verbose and llm_goal:
                    print(
                        f"[GOAL] [{agent.name}] LLM goal overridden: "
                        f"{llm_goal.get('goal')}->{llm_goal.get('target_entity')} "
                        f"=> {fallback.get('goal')}->{fallback.get('target_entity')}"
                    )
                picked = assess_goal(
                    self.world,
                    agent.name,
                    fallback,
                    engines=self.plan_engines,
                )
                if not picked.ok:
                    picked = None
            except Exception:
                picked = None
            return picked

        # 大模型定了目标的先不兜底：卡住了下一步由她挑，别抢在前面随便派一件
        by_whim = not has_routine and not routine_only and not turned_down
        if picked is None and by_whim and not pursuing and (self._rule_based(state) or not llm_goal):
            picked = by_profile()

        # 想做的事做成了没有：卡住就挂委托 / 请大模型（只看最想做的那一件）
        wanted = None
        if routine_only:
            wanted = routine_cands[0] if routine_cands else None
        elif llm_goal and llm_goal.get("goal"):
            wanted = llm_goal
        try:
            self._note_progress(state, wanted, picked)
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"[WARN] progress {agent.name}: {e}")
        import intents

        stuck: List[Any] = []
        just_told = False
        if done_already and picked is None:
            from decision_goals import unread_at
            from triggers import Trigger

            unread = unread_at(self.world, agent.name, str(agent.location or ""))
            if unread and any(t.get("kind") == "done_already" for t in state.last_triggers):
                # 告诉过她还是选同一件：替她走一步，看这里没看过的
                step = assess_goal(self.world, agent.name, {
                    "goal": "Perform action", "target_entity": "read", "args": unread[:1], "source": "lead",
                    "reason": f"{unread[0]} is right here and not looked at yet"}, engines=self.plan_engines)
                picked = step if step.ok and step.plan else None
            elif unread or not any(t.get("kind") == "done_already" for t in state.last_triggers):
                just_told = True
                here = f" Here you haven't looked at yet: {', '.join(unread)}." if unread else ""
                self._push_triggers(state, [Trigger(
                    "event", "done_already", f"You chose {done_already}, but you have already done that and there is "
                    f"nothing more to get from it.{here} Choose something else.", STUCK_TRIGGER_PRIORITY, self.sim_time)])
        elif llm_goal and llm_goal.get("goal") and (picked is None or _goal_key(picked.goal_data) != _goal_key(llm_goal)):
            parked = self._park_intent(state, llm_goal, ask=False)
            job = self._earn_first(state, parked)
            if job is not None:
                picked = self._bridge(state, llm_goal, job)  # 先去挣钱，不退回日常目标
            else:
                # 不用大模型的：去哪找由线索带着走，直接去问最有关的人、去看最有关的地方。
                # 正经事（日程、饿了、答应别人的）不让路。用大模型的：有哪几条路告诉她，走哪条由她自己挑
                duty = picked is not None and (picked.goal_data or {}).get("source") in (*intents.PASSING, "promise", "story")
                lead = None if parked is None or duty or not self._rule_based(state) else self._follow_lead(state, parked)
                if lead is not None:
                    picked = self._bridge(state, llm_goal, lead)
                else:
                    tries = 0
                    if llm_chose and parked is not None:
                        tries = self._dead_end(state, llm_goal, str(getattr(parked, "reason", "") or "no plan"))
                    if tries >= DEAD_END_LIMIT:
                        just_told = True  # 放下了，也告诉她了：下次决策另挑一件
                    else:
                        stuck.append((llm_goal, parked))
                    # 只问一次，不每次都催（选 "Do to-do" 会抹掉卡在哪，看着像刚卡住：按选了几回算）
                    if tries < 2 and getattr(parked, "newly_stuck", False):
                        self._ask_stuck(state, llm_goal, parked)
                        just_told = not self._rule_based(state)
        # 答应了别人的事办不成：同样记成打算，决策提示词里写着卡在哪，下一步（读、找、问）由她自己定
        for rc in routine_cands:
            if (rc or {}).get("source") == "promise" and (picked is None or _goal_key(picked.goal_data) != _goal_key(rc)):
                stuck.append((rc, self._park_intent(state, rc)))
        idle = picked is None or _idle_wait(picked.goal_data)
        if picked is None or (self._rule_based(state) and (idle or picked.already_satisfied)):
            # 没有别的事：清单上早就卡着的（不在等别人的）也接着想。大模型自己选了等，就随她等
            idle = True
            stuck += self._stuck_before(state, [g for g, _ in stuck])
        if idle and not just_told:
            # 想做的事卡住了、手上又只剩干等：顺着缺口里现成的线索走一步（读没读过的、去没看过的地方）。
            # 大模型刚知道卡住了的等她自己挑；看过有哪几条路还是没挑（又选了同一件、没回话）的，才替她走一步
            for goal_of_it, parked in stuck:
                lead = self._follow_lead(state, parked)
                if lead is not None:
                    picked = self._bridge(state, goal_of_it, lead)
                    break

        if picked is None and by_whim and not just_told and (pursuing or (llm_goal and not self._rule_based(state))):
            picked = by_profile()
        if not self._rule_based(state) and not self._is_player(state):
            picked = self._picked_lead(state, picked)

        if picked is not None and picked.goal_data.get("goal") == "Fulfil request":
            taken = self._already_taken(state, picked.goal_data)
            if taken:  # 想的这会儿工夫，别人先接下了
                from triggers import Trigger

                self._log(state, "todo", taken)
                self._push_triggers(state, [Trigger("event", "request_taken", taken, STUCK_TRIGGER_PRIORITY, self.sim_time)])
                picked = None

        if picked is None:
            # wait + backoff
            wp = wait_plan(agent.name)
            state.last_goal = {
                "goal": "Go to location",
                "target_entity": agent.location,
                "reason": "No actionable goal; waiting",
                "priority": 0.1,
                "confidence": 0.1,
            }
            state.current_plan = list(wp.plan)
            state.plan_index = 0
            state.plan_engine = wp.engine
            state.plan_error = None
            state.is_interrupted = False
            state.status = "planning"
            state.replan_backoff_until = self.sim_time + self.replan_backoff
            state.decision_cooldown_until = self.sim_time + self.decision_cooldown
            out["decided"] = True
            out["fallback"] = "wait"
            return out

        goal_data = picked.goal_data
        target, _ = sanitize_goal_target(
            self.world,
            agent.name,
            goal_data.get("goal", ""),
            goal_data.get("target_entity"),
        )
        goal_data = dict(goal_data)
        goal_data["target_entity"] = target
        if goal_data.get("goal") == "Fulfil request" and not self._is_player(state) \
                and not (picked.already_satisfied or not picked.plan):
            self._add_todo(state, goal_data)  # 记在身上：半路被别的事打断，回头还会接着办
        if goal_data.get("source") == "llm":
            self._pick_from_list(state, goal_data)
        state.last_goal = goal_data
        agent.set_current_goal(goal_data)
        out["goal"] = goal_data
        out["decided"] = True

        if self.verbose:
            ia = goal_data.get("interact_action") or ""
            extra = f" [{ia}]" if ia else ""
            print(
                f"[GOAL] [{agent.name}] selected: {goal_data.get('goal')} -> "
                f"{goal_data.get('target_entity')}{extra}"
            )

        state.status = "planning"
        if picked.already_satisfied or not picked.plan:
            agent.complete_current_goal()
            state.current_plan = None
            state.plan_index = 0
            state.is_interrupted = False
            state.plan_engine = picked.engine or "satisfied"
            state.plan_error = None
            state.status = "idle"
            state.decision_cooldown_until = self.sim_time + self.decision_cooldown
            self._remember_action(
                agent,
                "noop",
                [],
                ActionResult(
                    success=True,
                    message=f"Goal already satisfied: {goal_data.get('goal')}",
                    agent_name=agent.name,
                    action_type="noop",
                ),
            )
            return out

        state.current_plan = list(picked.plan or [])
        state.plan_index = 0
        state.plan_engine = picked.engine
        state.plan_outline = list(getattr(picked, "outline", None) or [])
        self._track_leg(state)
        state.plan_error = None
        state.is_interrupted = False
        state.status = "ready" if state.current_plan else "idle"
        # 有待执行计划时不进入决策冷却，否则同 tick/下一 tick 容易看起来像「只决策不动」
        if not state.current_plan:
            state.decision_cooldown_until = self.sim_time + self.decision_cooldown
        state.replan_reason = None
        if self.verbose:
            print(f"   plan {len(state.current_plan)} steps (engine={state.plan_engine})")
            for i, step in enumerate(state.current_plan, 1):
                print(f"     {i}. {step[0]}({', '.join(step[1])})")
        return out

    def _failure_replan(
        self,
        state: AgentState,
        *,
        reason: str,
        instant: bool = False,
    ) -> None:
        agent = state.agent
        self._log(
            state, "replan", f"Plan broke: {_goal_text(state.last_goal)}", reason=reason,
            goal=dict(state.last_goal) if state.last_goal else None,
        )
        state.replan_reason = reason
        state.interrupt_count += 1
        state.is_interrupted = True
        self._cancel_pending(state, apply=False)
        walked = state.plan_index > 0
        state.current_plan = None
        state.plan_index = 0
        state.plan_error = reason
        state.status = "failed"

        if self._is_dead(state):
            return

        key = _goal_key(state.last_goal)
        if self.verbose:
            print(f"[REPLAN] [{agent.name}] failure replan: {reason}")

        def give_up() -> None:
            """这个目标先不选了；大模型自己选的，还记一回死路。"""
            if key and key not in state.tried_goal_keys:
                state.tried_goal_keys.append(key)
                state.tried_goal_at[key] = self.sim_time
            state.broke_on[key] = (str(reason or ""), self._what_i_have(agent.name), self.sim_time)
            self._end_bridge(state, done=False)
            if (state.last_goal or {}).get("source") in ("llm", "intent"):
                self._dead_end(state, state.last_goal, reason)

        # 1) 同目标再规划一次（一步都没走成就断了几回的，不再硬试）
        state.false_starts = state.false_starts + 1 if state.false_start_of == key and not walked else int(not walked)
        state.false_start_of = key
        if state.last_goal and state.false_starts >= FALSE_STARTS:
            give_up()
        elif state.last_goal:
            retry = assess_goal(
                self.world,
                agent.name,
                state.last_goal,
                engines=self.plan_engines,
            )
            if retry.ok and not retry.already_satisfied and retry.plan:
                state.current_plan = list(retry.plan)
                state.plan_index = 0
                state.plan_engine = retry.engine
                state.plan_error = None
                state.is_interrupted = False
                state.status = "idle"
                state.last_goal = retry.goal_data
                state.plan_outline = list(getattr(retry, "outline", None) or [])
                self._track_leg(state)
                if self.verbose:
                    print(f"   same-goal replan succeeded: {len(state.current_plan)} steps")
                return
            give_up()

        # 2) 换次优候选 / 重新决策
        state.decision_cooldown_until = 0.0  # 允许立即决策
        if self.trigger_driven:
            from triggers import Trigger

            goal = state.last_goal or {}
            self._push_triggers(state, [Trigger(
                "event", "plan_failed",
                f"Your plan ({goal.get('goal')} -> {goal.get('target_entity')}) failed: {reason}",
                0.8, self.sim_time,
            )])
        decided = self._decide_and_plan(state, instant=instant)
        if state.current_plan:
            state.is_interrupted = False
            if self.verbose:
                print(f"   alternate-goal replan succeeded (fallback={decided.get('fallback')})")
            return

        # 3) wait + backoff
        wp = wait_plan(agent.name)
        state.current_plan = list(wp.plan)
        state.plan_index = 0
        state.plan_engine = wp.engine
        state.is_interrupted = False
        state.status = "idle"
        state.replan_backoff_until = self.sim_time + self.replan_backoff
        if self.verbose:
            print(f"   replan failed; waiting backoff={self.replan_backoff}s")

    def _execute_plan_step(
        self,
        agent: AgentProfile,
        action_name: str,
        args: List[str],
    ) -> ActionResult:
        if action_name == "noop":
            return ActionResult(
                success=True,
                message="noop",
                agent_name=agent.name,
                action_type="noop",
            )
        from registry import get_registry

        registry = get_registry()
        action = registry.get(action_name)
        if action is None:
            return ActionResult(
                success=False,
                message=f"Unknown action: {action_name}",
                agent_name=agent.name,
                action_type=action_name,
            )
        kwargs = {p.name: v for p, v in zip(action.parameters, args)}
        if action_name == "interact":
            try:
                import item_interact as _ii

                _ii.FORCE_MOCK = self._rule_based_name(agent)
            except Exception:
                pass
        ok, reason = registry.execute(self.world, action_name, **kwargs)
        target = args[-1] if args else None
        metadata: Dict[str, Any] = {}
        if ok and action_name == act("converse") and len(args) >= 3:
            try:
                from dialogue_service import handle_talk_dialogue

                listener = self.get_agent_state(args[1])
                to_player = listener is not None and self._is_player(listener)
                ready = self._take_prefetched_talk(agent.name, args)
                if ready is not None:
                    from dialogue_service import apply_talk_dialogue

                    dialogue = apply_talk_dialogue(
                        self.world, ready, args[0], args[1], args[2], memory=self.memory
                    )
                else:
                    dialogue = handle_talk_dialogue(
                        self.world,
                        args[0],
                        args[1],
                        args[2],
                        memory=self.memory,
                        # 规则模式不调用大模型（LLM 模式下背景 NPC 也照常说话，只是不用大模型做决定）
                        force_mock=self.mode == "rules",
                        talk=self.talk_style,
                        # 跟玩家说话：只说自己这句，不替玩家回答
                        listener_speaks=not to_player,
                        loop=self,
                    )
                metadata["dialogue"] = dialogue
                if to_player and dialogue.get("awaiting_reply"):
                    self.engage(args[0], args[1], PLAYER_REPLY_WAIT)
            except Exception:
                pass
        if ok and action_name == "interact":
            try:
                from item_interact import take_last_interact_result

                inter = take_last_interact_result()
                if inter:
                    metadata["interaction"] = inter
                    if inter.get("narrative"):
                        reason = inter["narrative"]
            except Exception:
                pass
        return ActionResult(
            success=ok,
            message=reason,
            agent_name=agent.name,
            action_type=action_name,
            target=target,
            metadata=metadata,
        )

    def _remember_action(
        self,
        agent: AgentProfile,
        action_name: str,
        args: List[str],
        result: ActionResult,
    ) -> None:
        if self.memory is None:
            return
        text = f"{action_name}({', '.join(args)}) -> {result.message}"
        self.memory.add(
            agent.name,
            text,
            type="action",
            location=agent.location or "",
            success=result.success,
            result=result.message,
        )
