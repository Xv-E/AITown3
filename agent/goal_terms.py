"""
目标术语定义 — 可转换为 PDDL 目标的预定义词汇。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class GoalTerm(Enum):
    STRENGTHEN_ABILITIES = "Strengthen abilities"
    GAIN_INFORMATION = "Gain information"
    EXPLORE_UNKNOWN_LOCATION = "Explore unknown location"
    ACCUMULATE_ITEMS = "Accumulate items"
    GO_TO_LOCATION = "Go to location"
    DEFEAT_ENEMY = "Defeat enemy"
    COLLECT_ITEM = "Collect item"
    ENHANCE_CAPABILITIES = "Enhance capabilities"
    USE_ITEM_ON = "Use item on"
    USE_ITEM = "Use item"
    INTERACT_WITH = "Interact with"
    PERFORM_ACTION = "Perform action"
    FULFIL_REQUEST = "Fulfil request"
    DO_TODO = "Do to-do"
    DROP_TODO = "Drop to-do"
    ASIDE_TODO = "Set aside to-do"
    ASK_HELP = "Ask for help"
    ORDER = "Order"


@dataclass
class GoalDefinition:
    term: GoalTerm
    description: str
    pddl_predicates: List[Dict[str, object]]
    example: str


GOAL_DEFINITIONS: Dict[GoalTerm, GoalDefinition] = {
    GoalTerm.STRENGTHEN_ABILITIES: GoalDefinition(
        term=GoalTerm.STRENGTHEN_ABILITIES,
        description="增强角色的能力（如提升等级、装备物品）",
        pddl_predicates=[
            {"predicate": "has-item", "args": ["?character", "?item"]},
        ],
        example="增强Hero的能力，提升等级或装备更好的物品",
    ),
    GoalTerm.GAIN_INFORMATION: GoalDefinition(
        term=GoalTerm.GAIN_INFORMATION,
        description="获取信息（如与NPC对话、探索知识）",
        pddl_predicates=[
            {"predicate": "knows", "args": ["?character", "?other"]},
            {"predicate": "visited", "args": ["?character", "?location"]},
        ],
        example="与NPC对话获取任务线索",
    ),
    GoalTerm.EXPLORE_UNKNOWN_LOCATION: GoalDefinition(
        term=GoalTerm.EXPLORE_UNKNOWN_LOCATION,
        description="探索未知位置",
        pddl_predicates=[
            {"predicate": "visited", "args": ["?character", "?location"]},
            {"predicate": "at", "args": ["?character", "?location"]},
        ],
        example="探索Forest位置",
    ),
    GoalTerm.ACCUMULATE_ITEMS: GoalDefinition(
        term=GoalTerm.ACCUMULATE_ITEMS,
        description="积累物品",
        pddl_predicates=[
            {"predicate": "has-item", "args": ["?character", "?item"]},
        ],
        example="收集Sword和Shield",
    ),
    GoalTerm.GO_TO_LOCATION: GoalDefinition(
        term=GoalTerm.GO_TO_LOCATION,
        description="前往指定位置",
        pddl_predicates=[
            {"predicate": "at", "args": ["?character", "?location"]},
        ],
        example="前往Castle位置",
    ),
    GoalTerm.DEFEAT_ENEMY: GoalDefinition(
        term=GoalTerm.DEFEAT_ENEMY,
        description="击败敌人",
        pddl_predicates=[],
        example="击败Guard",
    ),
    GoalTerm.COLLECT_ITEM: GoalDefinition(
        term=GoalTerm.COLLECT_ITEM,
        description="弄到一件东西：点名一件，或 kind:<种类>（这类哪件都行，规划器去拿最近的）",
        pddl_predicates=[
            {"predicate": "has-item", "args": ["?character", "?item"]},
        ],
        example="收集Sword",
    ),
    GoalTerm.ENHANCE_CAPABILITIES: GoalDefinition(
        term=GoalTerm.ENHANCE_CAPABILITIES,
        description="增强能力（同Strengthen abilities）",
        pddl_predicates=[
            {"predicate": "has-item", "args": ["?character", "?item"]},
        ],
        example="通过装备物品增强能力",
    ),
    GoalTerm.USE_ITEM_ON: GoalDefinition(
        term=GoalTerm.USE_ITEM_ON,
        description="对可交互目标使用持有物品（效果由世界临时交互 / effects_on 决定）",
        pddl_predicates=[
            {"predicate": "unlocked", "args": ["?target"]},
        ],
        example="Use DoorKey on VaultDoor (ops from world JSON); missing tools are fetched or crafted first",
    ),
    GoalTerm.USE_ITEM: GoalDefinition(
        term=GoalTerm.USE_ITEM,
        description="自己使用 / 食用手上或附近的物品（target_entity 可为物品名或 kind:<类别>）",
        pddl_predicates=[],
        example="Use item kind:meal",
    ),
    GoalTerm.INTERACT_WITH: GoalDefinition(
        term=GoalTerm.INTERACT_WITH,
        description="与可交互物品执行某个临时 action（interact_action=chop 等）；每个临时 action 是独立规划候选",
        pddl_predicates=[
            {"predicate": "at", "args": ["?character", "?location"]},
        ],
        example="Interact with OakTree (interact_action=chop)",
    ),
    GoalTerm.PERFORM_ACTION: GoalDefinition(
        term=GoalTerm.PERFORM_ACTION,
        description="执行一个内容动作（target_entity=动作名，如 sleep；可选 at_location 先走过去；可选 args 给要点名的东西，如 read 的 [Cookbook]；地方和自己不用给，东西不在身边会先走过去）",
        pddl_predicates=[],
        example="Perform action sleep at Cottages",
    ),
    GoalTerm.FULFIL_REQUEST: GoalDefinition(
        term=GoalTerm.FULFIL_REQUEST,
        description="帮别人弄到他要的东西交给他（target_entity=那个人）：他挂了委托就办委托（会付酬劳）；只是当面问过你（比如想要一锅汤），用 args 写那类东西，如 [\"stew\"]，采集 / 制作 / 购买由规划器排",
        pddl_predicates=[],
        example="Fulfil request of Reed",
    ),
    GoalTerm.DO_TODO: GoalDefinition(
        term=GoalTerm.DO_TODO,
        description="做自己待办清单上的一件（args=[序号]，如 [\"2\"]）：答应别人的事、分内的活；具体条件代码记着，规划器排步骤",
        pddl_predicates=[],
        example="Do to-do 2",
    ),
    GoalTerm.ASIDE_TODO: GoalDefinition(
        term=GoalTerm.ASIDE_TODO,
        description="待办清单上的一件先不管（args=[序号]，reason 写为什么）：还留着，想做了用 Do to-do 再拿起来；托给别人的照常进行",
        pddl_predicates=[],
        example="Set aside to-do 3",
    ),
    GoalTerm.DROP_TODO: GoalDefinition(
        term=GoalTerm.DROP_TODO,
        description="不再办自己待办清单上答应别人的一件（args=[序号]，reason 写为什么）：放不放弃由你定，不会自己过期；分内的活不能放下",
        pddl_predicates=[],
        example="Drop to-do 1",
    ),
    GoalTerm.ASK_HELP: GoalDefinition(
        term=GoalTerm.ASK_HELP,
        description="托别人给你弄一样你卡住的东西（args=[那类东西]，如 [\"stew\"]）：target_entity 写一个人就去当面问他（他答应了算他欠你的）；不写就挂上委托板，谁送来你付酬劳",
        pddl_predicates=[],
        example="Ask for help Reed (stew)",
    ),
    GoalTerm.ORDER: GoalDefinition(
        term=GoalTerm.ORDER,
        description="在店里点菜单上的一样（args=[菜名]，如 [\"bowl_of_stew\"]）：和店里成交一笔，做好送到你手上再付钱（菜单和价钱见处境里的 Menu）",
        pddl_predicates=[],
        example="Order (bowl_of_stew)",
    ),
}


def get_all_goal_terms() -> List[str]:
    return [term.value for term in GoalTerm]


def get_goal_definition(term: str) -> Optional[GoalDefinition]:
    for goal_term, definition in GOAL_DEFINITIONS.items():
        if goal_term.value == term:
            return definition
    return None


def goal_term_exists(term: str) -> bool:
    return get_goal_definition(term) is not None


ARG_GOALS = ("Perform action", "Fulfil request", "Do to-do", "Set aside to-do", "Drop to-do", "Ask for help", "Order")  # 决策里可以带 args 的目标
# 没有 target_entity 就没法办的目标（Use item 写了 item_kind 也行）
NEEDS_TARGET = ("Use item", "Collect item", "Go to location", "Fulfil request", "Defeat enemy")


def missing_target(goal: Dict[str, Any]) -> str:
    """目标没写对象、自己又补不上（"Use item" 却没说用什么）：返回告诉决策者的话；没问题返回 ""。"""
    term = str(goal.get("goal") or goal.get("final_goal") or "")
    if term not in NEEDS_TARGET:
        return ""
    target = str(goal.get("target_entity") or "").strip()
    if target and target.lower() not in ("null", "none"):
        return ""
    if term == "Use item" and str(goal.get("item_kind") or "").strip():
        return ""
    said = str((goal.get("decision") or {}).get("final_goal") or term)  # 她选的是 Get / Go……：用她的说法
    return (f'"{said}" needs a target_entity (what or who it is about); you gave none. '
            "If there is nothing you need right now, choose something else to do.")


def auto_param(p: Dict[str, Any]) -> bool:
    """规划时自己补的参数：做的人自己（self）、做的地方（here 的 Location）。here 的 Item 是"这里的某件东西"，要点名。"""
    src = str(p.get("source") or "")
    return src == "self" or (src == "here" and p.get("type") == "Location")


def performable_actions() -> List[Dict[str, Any]]:
    """"Perform action" 能点名的内容动作：第一个参数是做的人自己；走路、给、拿、攻击这类有专门的目标，
    做东西（配方）走 Collect item / Fulfil request，都不在这里。args 是要点名的其余参数（自动补的除外）。"""
    try:
        from content import get_content

        content = get_content()
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for name, spec in sorted(content.actions.items()):
        params = spec.get("params") or []
        if not params or (params[0].get("source") or "") != "self":
            continue
        if content.capability_of(name) or spec.get("rpg") or spec.get("planning") is False:
            continue  # planning: false 的（成交、等约定办成）只是规划器排出来的步骤，不是能选的事
        rest = [p for p in params[1:] if not auto_param(p)]
        out.append({
            "name": name,
            "args": [(str(p["name"]), str(p.get("type") or "thing")) for p in rest],
            "description": str(spec.get("description") or "").strip().rstrip("."),
        })
    return out


def performable_actions_text(indent: str = "      ") -> str:
    """提示词里 Perform action 下面那几行：有哪些动作、各要点名什么。"""
    lines = []
    for a in performable_actions():
        what = " ".join(f"<{kind.lower()}>" for _, kind in a["args"])
        call = f'target_entity="{a["name"]}"' + (f', args=[{what}]' if what else "")
        lines.append(f"{indent}- {call}: {a['description'] or a['name']}")
    return "\n".join(lines)


def normalize_goal(goal: str, target: Optional[str], args: Optional[List[Any]] = None,
                   interact_action: Optional[str] = None) -> Tuple[str, Optional[str], List[str]]:
    """模型常把内容动作直接写成目标（"Read item" + Cookbook）：动词是一个能做的动作时，
    改写成 "Perform action"（target_entity=动作名，原来的目标放进 args）。别的原样返回。"""
    goal = str(goal or "").strip()
    rest = [str(a) for a in (args or []) if str(a).strip()]
    names = {a["name"] for a in performable_actions()}
    if goal == GoalTerm.PERFORM_ACTION.value:
        t = str(target or "").strip()
        if t and t not in names:
            ia = str(interact_action or "").strip().lower()
            if ia in names:  # Perform action Cookbook (interact_action=read)
                return goal, ia, [t] + rest
        return goal, target, rest
    if goal_term_exists(goal) or not goal:
        return goal, target, rest
    words = goal.lower().replace("_", " ").split()
    for name in (goal.lower().replace(" ", "_"), words[0] if words else ""):
        if name in names:
            t = str(target or "").strip()
            lead = [t] if t and t.lower() not in ("null", "none", name) else []
            if lead and t.lower() in (a.strip().lower() for a in rest):
                lead = []  # sell + silver_key + args [silver_key, Keeper]：同一样东西写了两遍，只算一次
            return GoalTerm.PERFORM_ACTION.value, name, lead + rest
    return goal, target, rest
