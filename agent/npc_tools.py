"""
NPC 工具调用 — 决策 / 说话时让 NPC 自己查、自己动手，而不是把一切都塞进一个 prompt。

一轮（一次决策 / 一句回话）是一个有上限的循环：
  模型 → 要调用工具 → 执行、把结果给它 → …… → 模型给出最终答复（格式和原来的 prompt 要求一样）

工具分两种：
  查（look）：最近做了什么、为什么；记忆检索；包里有什么、多少钱；周围有谁有什么；
             对谁什么感觉；在哪个势力、声望如何；未了的人情 / 委托
  做（act）：把东西 / 钱交给在场的人 —— 一律走动作注册表（registry.execute 的检查），
             成功后跑和正常路径一样的后果（relations.after_action：委托 / 承诺、规则 after/2；人情结算）。
             规则不允许的事，模型怎么说都做不成。

调用方式：模型支持就用原生 function calling（OpenAI 兼容 tools 参数）；不支持就退到
JSON 协议（模型回 {"tool": ..., "args": {...}}）。每次调用都记进 NPC 的行为日志（History 面板）
和 LLM trace（kind=npc_tools）。

开关：
  AITOWN3_NPC_TOOLS          off（默认）| on / all | talk | decide
  Person.tools               每个人自己的设置，覆盖环境变量（true / false / talk / decide）
  AITOWN3_NPC_TOOL_CALLS     每轮最多几次工具调用（默认 4）
  AITOWN3_NPC_TOOLS_NATIVE   auto（默认：先试原生，不支持就退 JSON）| 1 | 0
没有配置大模型时根本不会走到这里：规则模式照旧。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

PHASES = ("decide", "talk")
MAX_CALLS = int(os.environ.get("AITOWN3_NPC_TOOL_CALLS", "4"))
# 聊天回话时最多几次（每次都多一轮模型调用，玩家在等）；回话 prompt 里已经写了身边有什么
TALK_CALLS = int(os.environ.get("AITOWN3_NPC_TOOL_CALLS_TALK", "2"))
# 回话 prompt 里已有「身上带着什么、这里和隔壁有什么」（dialogue_service.surroundings_brief）：聊天时不给这两个
TALK_REDUNDANT = ("check_bag", "look_around")
# 一轮里「做」类工具最多几次（查的不限，只受 MAX_CALLS 管）
MAX_ACTS = 2
# 一次最多掏多少张钞票
GIVE_CASH_MAX = 20
# 结果太长就截断：喂回模型的每个工具结果最多这么多字
RESULT_CHARS = 1200

# 内容包动作 JSON 里写 "talk": true：NPC 聊天回话时可以亲手做（工具 do_<动作名>）。
# 这些参数来源由引擎填：self = 这个 NPC，here = 她所在的地方。其余的让模型给名字。
AUTO_SOURCES = ("self", "here")
SOURCE_HINTS = {
    "held": "exact name of an item you carry (see check_bag)",
    "ground": "exact name of an item lying here (see look_around)",
    "people_here": "exact name of someone here",
    "adjacent": "a place next to here (see look_around)",
}


def talk_action_specs() -> List[Dict[str, Any]]:
    """当前内容包里标了 talk 的动作（第一个参数得是做的人自己；give 已有 give_item / give_cash）。"""
    from content import get_content

    content = get_content()
    out = []
    for name, spec in sorted(content.actions.items()):
        params = spec.get("params") or []
        if not spec.get("talk") or not params or (params[0].get("source") or "") != "self":
            continue
        if content.capability_of(name) == "give":
            continue
        out.append(spec)
    return out

# 原生 function calling 用不了（provider 报错）就记住，之后直接走 JSON 协议
_native_broken = False
# 测试 / 调试：换掉模型调用（签名同 openai_chat 的前两个参数）
CHAT: Optional[Callable[..., Dict[str, Any]]] = None


def _rows(world, query: str, **params) -> List[Dict[str, Any]]:
    try:
        return list(world.run_query(query, **params) or [])
    except Exception as e:  # noqa: BLE001
        logger.debug("npc_tools query failed: %s", e)
        return []


# ---------------------------------------------------------------------------
# 开关
# ---------------------------------------------------------------------------

def _phases_from(value: Any) -> Optional[Tuple[str, ...]]:
    """'on' / 'talk' / 'decide,talk' / True / False → 打开的阶段；认不出来返回 None。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return PHASES if value else ()
    text = str(value).strip().lower()
    if text in ("1", "on", "all", "true", "yes"):
        return PHASES
    if text in ("0", "off", "none", "false", "no"):
        return ()
    picked = tuple(p for p in PHASES if p in re.split(r"[,\s|+]+", text))
    return picked or None


def tools_wanted(world, name: str, phase: str) -> bool:
    """这个人在这个阶段（decide / talk）要不要用工具。Person.tools 优先，其次环境变量。"""
    own = None
    if world is not None and name:
        rows = _rows(world, "MATCH (p:Person {name: $n}) RETURN p.tools AS t LIMIT 1", n=name)
        if rows:
            own = _phases_from(rows[0].get("t"))
    if own is None:
        own = _phases_from(os.environ.get("AITOWN3_NPC_TOOLS", "off")) or ()
    return phase in own


# ---------------------------------------------------------------------------
# 工具定义 + 参数校验
# ---------------------------------------------------------------------------

@dataclass
class Tool:
    name: str
    description: str
    run: Callable[..., Any]
    # 参数名 → {"type": "string" | "integer", "description": ..., "enum"?: [...]}
    params: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    required: List[str] = field(default_factory=list)
    acts: bool = False

    def schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.params,
                    "required": list(self.required),
                    "additionalProperties": False,
                },
            },
        }

    def signature(self) -> str:
        args = ", ".join(
            f"{k}: {v.get('type', 'string')}" + ("" if k in self.required else "?")
            for k, v in self.params.items()
        )
        return f"{self.name}({args}) — {self.description}"

    def validate(self, args: Any) -> Tuple[Optional[Dict[str, Any]], str]:
        """返回 (干净的参数, 错误)。字符串形式的 JSON 也收；多余的参数直接报错。"""
        if args is None or args == "":
            args = {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                return None, "arguments must be a JSON object"
        if not isinstance(args, dict):
            return None, "arguments must be a JSON object"
        extra = [k for k in args if k not in self.params]
        if extra:
            return None, f"unknown argument(s): {', '.join(map(str, extra))}"
        clean: Dict[str, Any] = {}
        for key, spec in self.params.items():
            if key not in args or args[key] in (None, ""):
                if key in self.required:
                    return None, f"missing argument: {key}"
                continue
            value = args[key]
            kind = spec.get("type", "string")
            if kind == "integer":
                try:
                    if isinstance(value, bool):
                        raise ValueError
                    value = int(str(value).strip())
                except ValueError:
                    return None, f"{key} must be an integer"
            else:
                if isinstance(value, (dict, list)):
                    return None, f"{key} must be a string"
                value = str(value).strip()
            if spec.get("enum") and value not in spec["enum"]:
                return None, f"{key} must be one of {spec['enum']}"
            clean[key] = value
        return clean, ""


# ---------------------------------------------------------------------------
# 动作：一律走注册表 + 正常路径的后果
# ---------------------------------------------------------------------------

def perform_action(
    world,
    actor: str,
    action_name: str,
    args: List[str],
    *,
    memory=None,
    at: float = 0.0,
    loop=None,
) -> Tuple[bool, str, List[str]]:
    """像计划里的一步一样执行动作：规则检查（registry.execute）→ 规则后果（relations.after_action：
    job_board.on_give 交委托 / 兑现承诺，内容包 after/2 的好感、群体、买卖……）→ 人情结算。

    返回 (成功, 说明, 后果说明)。规则不允许时什么都不改。
    loop 给了就把规则发的新闻（announce）记进大事记，和 GameLoop._feelings_after 一样。"""
    from content import get_content
    from registry import get_registry

    registry = get_registry()
    action = registry.get(action_name)
    if action is None:
        return False, f"Unknown action: {action_name}", []
    kwargs = {p.name: v for p, v in zip(action.parameters, args)}
    try:
        ok, reason = registry.execute(world, action_name, **kwargs)
    except Exception as e:  # noqa: BLE001
        return False, f"Execution error: {e}", []
    if not ok:
        return False, reason, []
    notes: List[str] = []
    capability = get_content().capability_of(action_name)
    try:
        from relations import after_action

        # 委托完成（job_board.on_give，含对话里答应的）、规则 after/2 的一切后果
        out = after_action(world, actor, action_name, {k: str(v) for k, v in kwargs.items()}, at=at) or {}
        notes += [str(n) for n in out.get("notes") or [] if n]
        if loop is not None and hasattr(loop, "_record_announcements"):
            loop._record_announcements(out)  # noqa: SLF001
    except Exception as e:  # noqa: BLE001
        logger.debug("consequences of %s: %s", action_name, e)
    if capability == "give":
        try:
            from inner_life import settle_favors

            notes += settle_favors(world, memory=memory) or []
        except Exception as e:  # noqa: BLE001
            logger.debug("settle favors: %s", e)
    if memory is not None:
        try:
            memory.add(actor, f"{action_name}({', '.join(map(str, args))}) -> {reason}",
                       type="action", success=True, result=reason)
        except Exception:  # noqa: BLE001
            pass
    return True, reason, notes


# ---------------------------------------------------------------------------
# 一个人的工具箱
# ---------------------------------------------------------------------------

class NpcToolbox:
    """me 这一轮能用的工具。phase=talk 且 can_act 时才有「做」类工具。"""

    def __init__(
        self,
        world,
        me: str,
        *,
        phase: str = "talk",
        memory=None,
        loop=None,
        partner: str = "",
        can_act: bool = True,
    ) -> None:
        self.world = world
        self.me = me
        self.phase = phase
        self.memory = memory
        self.loop = loop
        self.partner = partner
        self.can_act = bool(can_act and phase == "talk")
        self.acts_used = 0
        self.done: List[Dict[str, Any]] = []  # 做成的动作
        self._kept_cache: Optional[set] = None
        self.tools: Dict[str, Tool] = {t.name: t for t in self._build()}

    # ----- 定义 -----

    def _build(self) -> List[Tool]:
        s = {"type": "string"}
        n = {"type": "integer"}
        tools = [
            Tool("recent_history", "What you did lately and why (your own decisions and actions, newest first).",
                 self.recent_history, {"limit": dict(n, description="how many entries, 1-12")}),
            Tool("search_memory", "Search your memories by meaning (things you saw, heard, said, did).",
                 self.search_memory,
                 {"query": dict(s, description="what to look for"),
                  "top_k": dict(n, description="how many memories, 1-8")}, ["query"]),
            Tool("check_bag", "What you are carrying: items and how much cash.", self.check_bag),
            Tool("look_around", "Where you are, who is here, items lying here, and where you can go.",
                 self.look_around),
            Tool("relationships", "How you feel about people (and they about you). Optionally one person.",
                 self.relationships, {"person": dict(s, description="exact name, or omit for everyone")}),
            Tool("faction_standing", "Which groups you belong to, and how your groups incline you toward someone.",
                 self.faction_standing, {"person": dict(s, description="exact name, or omit")}),
            Tool("open_favors", "Open favors, requests and errands that involve you.", self.open_favors),
        ]
        if self.phase == "talk":
            tools = [t for t in tools if t.name not in TALK_REDUNDANT]
        if self.can_act:
            tools += [
                Tool("give_item", "Hand one item you carry to someone standing here. It really moves the item; "
                     "the rules may refuse (not yours, they are not here).",
                     self.give_item,
                     {"item": dict(s, description="exact name of an item you carry"),
                      "to": dict(s, description="exact name of the person"),
                      "they_asked": dict(s, enum=["yes"], description="yes only if they asked you for this very "
                                         "thing (needed for items marked still_needed)")},
                     ["item", "to"], acts=True),
                Tool("give_cash", f"Hand some of your cash ($1 notes, at most {GIVE_CASH_MAX}) to someone here.",
                     self.give_cash,
                     {"amount": dict(n, description="dollars"),
                      "to": dict(s, description="exact name of the person")}, ["amount", "to"], acts=True),
            ]
            try:
                tools += [t for t in (self._action_tool(spec) for spec in talk_action_specs()) if t is not None]
            except Exception as e:  # noqa: BLE001
                logger.debug("talk actions unavailable: %s", e)
        return tools

    def _action_tool(self, spec: Dict[str, Any]) -> Optional[Tool]:
        """内容包里一个 talk 动作 → 工具 do_<名字>：self / here 自动填，其余参数让模型给。"""
        name = str(spec["name"])
        rest = [p for p in (spec.get("params") or [])[1:] if (p.get("source") or "") not in AUTO_SOURCES]
        people = [p for p in rest if p.get("type") == "Person"]
        params: Dict[str, Dict[str, Any]] = {}
        required: List[str] = []
        for p in rest:
            pname, kind = str(p["name"]), str(p.get("type") or "thing")
            hint = SOURCE_HINTS.get(str(p.get("source") or ""), f"exact name of a {kind.lower()}")
            if kind == "Person" and self.partner and len(people) == 1:
                hint += f"; omit for {self.partner}"  # 一般就是对正在说话的人做
            else:
                required.append(pname)
            params[pname] = {"type": "string", "description": hint}
        description = str(spec.get("description") or name).rstrip(".")

        def run(**given: Any) -> Dict[str, Any]:
            return self.do_action(name, given)

        return Tool(f"do_{name}", f"{description}. It really happens; the rules may refuse.",
                    run, params, required, acts=True)

    def schemas(self) -> List[Dict[str, Any]]:
        return [t.schema() for t in self.tools.values()]

    def catalog(self) -> str:
        return "\n".join(f"- {t.signature()}" for t in self.tools.values())

    # ----- 调用 -----

    def call(self, name: str, args: Any) -> Dict[str, Any]:
        tool = self.tools.get(str(name or ""))
        if tool is None:
            return {"ok": False, "error": f"unknown tool: {name}. Available: {', '.join(self.tools)}"}
        clean, err = tool.validate(args)
        if clean is None:
            return {"ok": False, "error": err}
        if tool.acts:
            if self.acts_used >= MAX_ACTS:
                return {"ok": False, "error": f"you already acted {MAX_ACTS} times this turn"}
            self.acts_used += 1
        try:
            out = tool.run(**clean)
        except Exception as e:  # noqa: BLE001
            logger.warning("npc tool %s failed: %s", name, e)
            return {"ok": False, "error": f"tool failed: {e}"}
        if not isinstance(out, dict):
            out = {"result": out}
        out.setdefault("ok", True)
        return out

    # ----- 查 -----

    def _state(self):
        loop = self.loop
        if loop is None:
            return None
        try:
            return loop.get_agent_state(self.me)
        except Exception:  # noqa: BLE001
            return None

    def _location(self, who: Optional[str] = None) -> str:
        from action import get_person_location

        return get_person_location(self.world, who or self.me) or ""

    def recent_history(self, limit: int = 8) -> Dict[str, Any]:
        limit = max(1, min(12, int(limit)))
        state = self._state()
        if state is not None:
            out = []
            for e in reversed(state.history):
                if e.get("kind") not in ("decision", "start", "done", "failed", "replan", "tool", "news", "story"):
                    continue
                if e.get("kind") == "tool" and not e.get("acted"):
                    continue
                item = {"when": e.get("clock"), "what": e.get("text")}
                why = e.get("why") or e.get("reason")
                if why:
                    item["why"] = str(why)[:160]
                if e.get("message") and e.get("kind") in ("done", "failed"):
                    item["result"] = str(e["message"])[:160]
                out.append(item)
                if len(out) >= limit:
                    break
            return {"entries": out}
        rows = _rows(self.world, "MATCH (p:Person {name: $n}) RETURN coalesce(p.doing, '') AS d", n=self.me)
        doing = rows[0]["d"] if rows else ""
        return {"entries": [], "doing_now": doing or "nothing in particular"}

    def search_memory(self, query: str, top_k: int = 5) -> Dict[str, Any]:
        if self.memory is None:
            return {"memories": [], "note": "no memory store"}
        hits = self.memory.search(self.me, query, top_k=max(1, min(8, int(top_k)))) or []
        if not hits:
            # 空结果别让她以为自己「不会」：会做的东西、身边有什么写在 prompt 里，不在记忆里
            return {"memories": [], "note": "nothing remembered about that; what you can make and what is around "
                                            "you are listed in your situation, not in memory"}
        return {"memories": [
            {"text": str(h.get("text") or "")[:200], "type": (h.get("metadata") or {}).get("type", "")}
            for h in hits if h.get("text")
        ]}

    def check_bag(self) -> Dict[str, Any]:
        rows = _rows(
            self.world,
            """
            MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item)
            RETURN i.name AS name, coalesce(i.item_kind, '') AS kind, coalesce(i.count, 1) AS count
            """,
            n=self.me,
        )
        cash = sum(int(r.get("count") or 1) for r in rows if r.get("kind") == "cash")  # 一叠按 count
        kept = self._kept()
        items = [
            {"name": r["name"], "kind": r.get("kind") or "", **({"still_needed": True} if r["name"] in kept else {})}
            for r in rows if r.get("kind") != "cash"
        ]
        return {"cash": cash, "items": items[:20]}

    def _kept(self) -> set:
        """手上还有用、不该随手送人的东西（规则 keeps/2，如种地的人留着要种的种子）。"""
        if self._kept_cache is None:
            try:
                from rulebook import keeps

                self._kept_cache = set(keeps(self.world, self.me))
            except Exception:  # noqa: BLE001
                self._kept_cache = set()
        return self._kept_cache

    def look_around(self) -> Dict[str, Any]:
        loc = self._location()
        if not loc:
            return {"location": "", "people": [], "items_here": [], "exits": []}
        people = _rows(
            self.world,
            """
            MATCH (p:Person)-[:LOCATED_AT]->(:Location {name: $l})
            WHERE p.name <> $me AND coalesce(p.dead, false) = false
            RETURN p.name AS name, coalesce(p.role, '') AS role, coalesce(p.doing, '') AS doing,
                   coalesce(p.is_player, false) AS is_player
            """,
            l=loc, me=self.me,
        )
        items = _rows(
            self.world,
            """
            MATCH (i:Item)-[:LOCATED_AT]->(:Location {name: $l})
            RETURN i.name AS name, coalesce(i.item_kind, '') AS kind LIMIT 20
            """,
            l=loc,
        )
        exits = _rows(
            self.world,
            "MATCH (:Location {name: $l})-[:ADJACENT_TO]->(o:Location) RETURN o.name AS name",
            l=loc,
        )
        return {
            "location": loc,
            "people": [
                {k: v for k, v in (("name", r["name"]), ("role", "player" if r.get("is_player") else r.get("role")),
                                   ("doing", str(r.get("doing") or "")[:100])) if v}
                for r in people
            ],
            "items_here": [r["name"] for r in items],
            "exits": sorted({r["name"] for r in exits}),
        }

    def relationships(self, person: str = "") -> Dict[str, Any]:
        from relations import feeling, relations_of, you_feel

        if person:
            out: Dict[str, Any] = {
                "person": person,
                "you": you_feel(feeling(self.world, self.me, person)),
                "they": you_feel(feeling(self.world, person, self.me)).replace("feel", "feels", 1),
            }
            rows = _rows(self.world, "MATCH (p:Person {name: $n}) RETURN coalesce(p.is_player, false) AS pl", n=person)
            if rows and rows[0].get("pl"):
                from npc_knowledge import get_trust

                out["trust_toward_player"] = get_trust(self.world, self.me)
            return out
        return {"people": [
            {"name": r["other"], "you": you_feel(int(r["value"])), **({"why": r["reason"]} if r.get("reason") else {}),
             **({"tags": r["tags"]} if r.get("tags") else {})}
            for r in relations_of(self.world, self.me)[:8]
        ]}

    def faction_standing(self, person: str = "") -> Dict[str, Any]:
        # 群体是内容包规则（content/base/rules/groups.pl），读法见 group_views
        from group_views import attitude, summary

        out: Dict[str, Any] = {"your_groups": summary(self.world, self.me) or "none"}
        if person:
            att = attitude(self.world, self.me, person)
            out["toward_them"] = {"score": round(float(att.get("score") or 0.0), 2),
                                  "because": list(att.get("reasons") or [])[:4]}
        return out

    def open_favors(self) -> Dict[str, Any]:
        from inner_life import open_favors

        favors = []
        for f in open_favors(self.world, self.me):
            who = {"you_asked": f.get("helper")} if f.get("giver") == self.me else {"asked_you": f.get("giver")}
            favors.append({**who, "item": f.get("item"), "why": f.get("why"),
                           **({"reward": f["reward"]} if f.get("reward") else {})})
        out: Dict[str, Any] = {"favors": favors}
        try:
            from job_board import open_requests

            out["requests"] = [
                {"poster": r.get("poster"), "needs": r.get("kind"), "reward": r.get("reward") or 0}
                for r in open_requests(self.world)[:6]
            ]
        except Exception:  # noqa: BLE001
            pass
        try:
            from storyteller import read_errand

            errand = read_errand(self.world, self.me)
            if errand:
                out["errand"] = {k: errand.get(k) for k in ("to", "topic", "ask") if errand.get(k)}
        except Exception:  # noqa: BLE001
            pass
        return out

    # ----- 做 -----

    def _sim_time(self) -> float:
        return float(getattr(self.loop, "sim_time", 0.0) or 0.0)

    def _give(self, item: str, to: str) -> Tuple[bool, str, List[str]]:
        from registry import act

        return perform_action(
            self.world, self.me, act("give"), [self.me, item, to, self._location()],
            memory=self.memory, at=self._sim_time(), loop=self.loop,
        )

    def give_item(self, item: str, to: str, they_asked: str = "") -> Dict[str, Any]:
        if item in self._kept() and they_asked != "yes":
            # 规则 keeps/2：还要用的东西不随手送。没碰世界，不算一次出手
            self.acts_used = max(0, self.acts_used - 1)
            return {"ok": False, "refused": f"you still need {item}; hand it over only if they asked for it "
                                            "(then pass they_asked=\"yes\")"}
        ok, reason, notes = self._give(item, to)
        self._record_act("give", [self.me, item, to, self._location()], ok, reason, notes)
        if not ok:
            return {"ok": False, "refused": reason}
        if self.memory is not None:
            try:
                self.memory.add(to, f"{self.me} gave you {item}", type="action", actor=self.me, target=to)
            except Exception:  # noqa: BLE001
                pass
        self.done.append({"action": "give", "item": item, "to": to, "notes": notes})
        return {"ok": True, "gave": item, "to": to, **({"notes": notes} if notes else {})}

    def give_cash(self, amount: int, to: str) -> Dict[str, Any]:
        amount = int(amount)
        if amount <= 0:
            return {"ok": False, "refused": "amount must be at least 1"}
        if amount > GIVE_CASH_MAX:
            return {"ok": False, "refused": f"at most ${GIVE_CASH_MAX} at a time"}
        import money

        have = money.have(self.world, self.me)
        if have < amount:
            return {"ok": False, "refused": f"you only have ${have}"}
        given, reason, notes = 0, "", []
        for _ in range(amount):
            # 钞票是一叠（agent/stacks.py）：每次 give 那一叠，动作从里面拆一张递过去
            bill = next((r["name"] for r in _rows(
                self.world,
                """
                MATCH (:Person {name: $n})-[:HAS_ITEM]->(c:Item) WHERE c.item_kind = 'cash'
                RETURN c.name AS name ORDER BY name LIMIT 1
                """,
                n=self.me,
            )), None)
            if bill is None:
                reason = "no cash left"
                break
            ok, reason, more = self._give(bill, to)
            if not ok:
                break
            given += 1
            notes += more
        args = [self.me, f"${given}", to, self._location()]
        self._record_act("give", args, given == amount, reason if given < amount else f"gave ${given}", notes)
        if not given:
            return {"ok": False, "refused": reason}
        if self.memory is not None:
            try:
                self.memory.add(to, f"{self.me} gave you ${given}", type="action", actor=self.me, target=to)
            except Exception:  # noqa: BLE001
                pass
        self.done.append({"action": "give", "item": f"${given}", "to": to, "notes": notes})
        out: Dict[str, Any] = {"ok": True, "gave": f"${given}", "to": to}
        if given < amount:
            out["stopped"] = reason
        return out

    def do_action(self, name: str, given: Dict[str, Any]) -> Dict[str, Any]:
        """做内容包里的一个 talk 动作：规则检查 + 和计划里一样的后果（perform_action）。"""
        from content import get_content

        spec = get_content().actions.get(name) or {}
        args: List[str] = []
        shown: Dict[str, str] = {}
        for p in spec.get("params") or []:
            source, pname = str(p.get("source") or ""), str(p["name"])
            if source == "self":
                value = self.me
            elif source == "here":
                value = self._location()
            else:
                value = str(given.get(pname) or (self.partner if p.get("type") == "Person" else ""))
                shown[pname] = value
            args.append(value)
        ok, reason, notes = perform_action(
            self.world, self.me, name, args, memory=self.memory, at=self._sim_time(), loop=self.loop,
        )
        self._record_act(name, args, ok, reason, notes)
        if not ok:
            return {"ok": False, "refused": reason}
        if self.memory is not None and self.partner and self.partner in shown.values():
            try:
                self.memory.add(self.partner, reason or f"{self.me} did {name} with you", type="action",
                                actor=self.me, target=self.partner)
            except Exception:  # noqa: BLE001
                pass
        self.done.append({"action": name, "args": shown, "result": reason, "notes": notes})
        return {"ok": True, "did": name, "with": shown, "result": reason, **({"notes": notes} if notes else {})}

    # ----- 记日志 -----

    def _record_act(self, action: str, args: List[str], ok: bool, message: str, notes: List[str]) -> None:
        state = self._state()
        if state is None:
            return
        try:
            self.loop._log(  # noqa: SLF001
                state, "done" if ok else "failed", f"{action}({', '.join(args)})",
                own_step=False, action=action, args=list(args), success=ok,
                message=message + (f" ({'; '.join(notes)})" if notes else ""),
                source="tools", mode=self.phase,
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("tool act log failed: %s", e)

    def record_call(self, name: str, args: Dict[str, Any], result: Dict[str, Any]) -> None:
        """查类工具记一条 kind=tool；做类已经在 _record_act 里记成 done / failed。"""
        tool = self.tools.get(name)
        if tool is not None and tool.acts:
            return
        state = self._state()
        if state is None:
            return
        shown = ", ".join(f"{k}={v}" for k, v in (args or {}).items()) if isinstance(args, dict) else ""
        try:
            self.loop._log(  # noqa: SLF001
                state, "tool", f"Checked {name}({shown})",
                tool=name, message=_clip(result, 300), source="tools", mode=self.phase,
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("tool log failed: %s", e)


def _clip(value: Any, n: int = RESULT_CHARS) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= n else text[: n - 1] + "…"


# ---------------------------------------------------------------------------
# 模型调用：原生 tools 或 JSON 协议
# ---------------------------------------------------------------------------

# chat(messages, tools) → {"content": str, "tool_calls": [{"id", "name", "arguments"}]}
ChatFn = Callable[[List[Dict[str, Any]], Optional[List[Dict[str, Any]]]], Dict[str, Any]]


def openai_chat(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]],
    *,
    max_tokens: Optional[int] = None,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """OpenAI 兼容 chat.completions（和 model_instances.chat_completion 同样的参数），带 tools。"""
    from model_instances import _message_content_to_text, get_openai_instance, primary_model_name

    params: Dict[str, Any] = {
        "model": primary_model_name(),
        "messages": messages,
        "temperature": float(os.getenv("OPENAI_TEMPERATURE", "0.3")),
    }
    if tools:
        params["tools"] = tools
    if max_tokens is not None:
        params["max_tokens"] = max_tokens
    if timeout is not None:
        params["timeout"] = timeout
    if os.getenv("QWEN_ENABLE_THINKING", "0").strip() not in ("1", "true", "yes"):
        params["extra_body"] = {"enable_thinking": False}
    resp = get_openai_instance().chat.completions.create(**params)
    msg = resp.choices[0].message
    calls = []
    for c in getattr(msg, "tool_calls", None) or []:
        fn = getattr(c, "function", None)
        calls.append({
            "id": getattr(c, "id", "") or "",
            "name": getattr(fn, "name", "") or "",
            "arguments": getattr(fn, "arguments", "") or "{}",
        })
    return {"content": _message_content_to_text(getattr(msg, "content", None)), "tool_calls": calls}


def _native_setting() -> str:
    text = os.environ.get("AITOWN3_NPC_TOOLS_NATIVE", "auto").strip().lower()
    if text in ("1", "on", "true", "yes", "native"):
        return "native"
    if text in ("0", "off", "false", "no", "json"):
        return "json"
    return "auto"


def _looks_unsupported(err: Exception) -> bool:
    text = str(err).lower()
    return any(k in text for k in ("tool", "function", "400", "unsupported", "not support", "invalid"))


def _first_json_object(text: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                    except ValueError:
                        break
                    return obj if isinstance(obj, dict) else None
        start = text.find("{", start + 1)
    return None


def json_tool_request(text: str) -> Optional[Tuple[str, Any]]:
    """JSON 协议：{"tool": name, "args": {...}} → (name, args)；最终答复（没有 tool 键）返回 None。"""
    obj = _first_json_object(text)
    if not obj or "tool" not in obj:
        return None
    return str(obj.get("tool") or ""), obj.get("args", obj.get("arguments", {}))


@dataclass
class ToolRun:
    final: str = ""
    mode: str = ""  # native | json
    calls: List[Dict[str, Any]] = field(default_factory=list)
    rounds: int = 0
    hit_limit: bool = False
    error: str = ""
    done: List[Dict[str, Any]] = field(default_factory=list)  # 做成的动作
    trace_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# 给玩家看的一句旁白：NPC 回话前查了什么、递了什么（客户端在回话上方用灰色小字显示）
_ASIDE_LOOKUPS = {
    "recent_history": "thought back over what they did lately",
    "check_bag": "checked their bag",
    "look_around": "looked around",
    "faction_standing": "weighed up group ties",
    "open_favors": "went over open favors and requests",
}


def _aside_step(call: Dict[str, Any], partner: str) -> str:
    name = str(call.get("tool") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    result = call.get("result") if isinstance(call.get("result"), dict) else {}
    if result.get("error"):
        return ""  # 参数不对 / 次数用完：没真的做
    if name in _ASIDE_LOOKUPS:
        return _ASIDE_LOOKUPS[name]
    if name == "search_memory":
        found = "" if result.get("memories") else " (nothing came to mind)"
        return f'tried to remember "{_clip(str(args.get("query") or ""), 40)}"{found}'
    if name == "relationships":
        who = str(args.get("person") or "")
        return f"thought about how they stand with {'you' if who == partner else who or 'people'}"
    if name.startswith("do_"):
        words = name[3:].replace("_", " ")
        filled = result.get("with") if isinstance(result.get("with"), dict) else args  # 引擎补上的参数也算
        vals = ["you" if str(v) == partner else str(v) for v in filled.values() if v]
        what = f"{words} ({', '.join(vals)})" if vals else words
        if result.get("ok"):
            return f"did {what}"
        return f"tried to {what} but couldn't ({_clip(str(result.get('refused') or 'refused'), 60)})"
    if name in ("give_item", "give_cash"):
        what = args.get("item") if name == "give_item" else f"${args.get('amount')}"
        to = str(args.get("to") or "")
        to = "you" if to == partner else to
        if result.get("ok"):
            return f"handed {to} {result.get('gave') or what}"
        return f"tried to hand {to} {what} but couldn't ({_clip(str(result.get('refused') or 'refused'), 60)})"
    return ""


def aside_text(me: str, calls: List[Dict[str, Any]], partner: str = "") -> str:
    """把一轮工具调用说成一句旁白，比如 "Ada checked their bag, then handed you FishBalls1."；没做什么就是 ""。"""
    steps: List[str] = []
    for call in calls or []:
        step = _aside_step(call, partner)
        if step and step not in steps:
            steps.append(step)
    if not steps:
        return ""
    return f"{me} " + ", then ".join(steps) + "."


def tools_intro(box: NpcToolbox, max_calls: int, *, native: bool) -> str:
    acting = (
        "To actually hand something over (give_item / give_cash) or do something (do_* tools), call that tool: "
        "it really happens, and the rules may refuse. Only say you did it if the tool said it worked. "
        "Something you already handed over needs no \"promise\".\n" if box.can_act else ""
    )
    known = (
        "What you carry, what is here and next door, the recipes you know, your situation and memory hints are "
        "already written below: "
        "never call a tool to re-check them. " if box.phase == "talk" else ""
    )
    head = (
        "=== Tools (optional) ===\n"
        + known
        + "Most of the time you need no tool at all: just answer. Call one only when your answer really depends "
        "on something not shown below (an older memory, an open favor, how you stand with someone). "
        f"At most {max_calls}; one is usually enough.\n" + acting
    )
    if native:
        return head + "Then answer exactly in the format asked below.\n\n"
    return (
        head
        + "Tools:\n" + box.catalog() + "\n"
        + 'To call a tool, reply with ONLY {"tool": "<name>", "args": {...}} and nothing else; '
        + "you will get the result back. Otherwise reply with your final answer in the format "
        + 'asked below (no "tool" key).\n\n'
    )


def run_tool_loop(
    prompt: str,
    box: NpcToolbox,
    *,
    chat: Optional[ChatFn] = None,
    native: Optional[bool] = None,
    max_calls: Optional[int] = None,
    system: Optional[str] = None,
    trace_kind: str = "npc_tools",
    meta: Optional[Dict[str, Any]] = None,
    max_tokens: Optional[int] = None,
    timeout: Optional[float] = None,
) -> ToolRun:
    """有上限的工具循环。chat 不给就用主模型；native=None 按 AITOWN3_NPC_TOOLS_NATIVE（auto）。"""
    global _native_broken

    max_calls = MAX_CALLS if max_calls is None else max(0, int(max_calls))
    if chat is None:
        chat = CHAT or (lambda m, t: openai_chat(m, t, max_tokens=max_tokens, timeout=timeout))
    setting = _native_setting()
    if native is None:
        native = setting == "native" or (setting == "auto" and not _native_broken)
    t0 = time.perf_counter()
    run = _loop(prompt, box, chat, native=native, max_calls=max_calls, system=system)
    if run.error and native and not run.rounds and setting == "auto" and run.error.startswith("unsupported"):
        # provider 不认 tools 参数：记住，改用 JSON 协议重来
        _native_broken = True
        logger.info("native tool calling unavailable (%s); using JSON tool protocol", run.error)
        run = _loop(prompt, box, chat, native=False, max_calls=max_calls, system=system)
    run.done = list(box.done)
    try:
        from trace_util import record_trace

        run.trace_id = record_trace(
            kind=trace_kind,
            prompt=prompt,
            raw=run.final,
            ok=bool(run.final) and not run.error,
            error=run.error,
            meta={**(meta or {}), "character": box.me, "phase": box.phase, "mode": run.mode,
                  "tool_calls": len(run.calls), "hit_limit": run.hit_limit, "provider": f"tools:{run.mode}"},
            parsed={"calls": run.calls, "done": run.done},
            elapsed_ms=(time.perf_counter() - t0) * 1000,
        )
    except Exception:  # noqa: BLE001
        pass
    return run


def _loop(
    prompt: str,
    box: NpcToolbox,
    chat: ChatFn,
    *,
    native: bool,
    max_calls: int,
    system: Optional[str],
) -> ToolRun:
    run = ToolRun(mode="native" if native else "json")
    messages: List[Dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": tools_intro(box, max_calls, native=native) + prompt})
    schemas = box.schemas() if native else None
    used = 0
    # 每轮至少消耗一次调用，所以 max_calls + 1 轮之内必有最终答复（最后一轮不再给工具）
    for _ in range(max_calls + 2):
        allow = used < max_calls
        try:
            resp = chat(messages, schemas if (native and allow) else None)
        except Exception as e:  # noqa: BLE001
            run.error = ("unsupported: " if native and _looks_unsupported(e) else "") + str(e)
            return run
        run.rounds += 1
        content = str((resp or {}).get("content") or "")
        if native:
            calls = list((resp or {}).get("tool_calls") or [])
        else:
            req = json_tool_request(content)
            calls = [{"id": "", "name": req[0], "arguments": req[1]}] if req else []
        if not calls:
            run.final = content
            return run
        if not allow:
            # 叫它别再调用了还在调用：没有最终答复
            run.hit_limit = True
            run.error = "kept calling tools after the limit"
            return run
        ids = [c.get("id") or f"call_{run.rounds}_{i}" for i, c in enumerate(calls)]
        if native:
            messages.append({
                "role": "assistant",
                "content": content or "",
                "tool_calls": [
                    {"id": ids[i], "type": "function",
                     "function": {"name": c.get("name") or "",
                                  "arguments": c["arguments"] if isinstance(c.get("arguments"), str)
                                  else json.dumps(c.get("arguments") or {}, ensure_ascii=False)}}
                    for i, c in enumerate(calls)
                ],
            })
        else:
            messages.append({"role": "assistant", "content": content})
        replies = []
        for i, c in enumerate(calls):
            name = str(c.get("name") or "")
            if used >= max_calls:
                result: Dict[str, Any] = {"ok": False, "error": "tool limit reached"}
                run.hit_limit = True
            else:
                used += 1
                result = box.call(name, c.get("arguments"))
                args = c.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        pass
                run.calls.append({"tool": name, "args": args, "result": result})
                box.record_call(name, args if isinstance(args, dict) else {}, result)
            if native:
                messages.append({
                    "role": "tool",
                    "tool_call_id": ids[i],
                    "content": _clip(result),
                })
            else:
                replies.append(f"Result of {name}: {_clip(result)}")
        left = max_calls - used
        nudge = (
            f"Now give your final answer unless you truly need one more tool ({left} left)." if left > 0
            else "No more tool calls: give your final answer now, in the format asked."
        )
        if native:
            if left <= 0:
                messages.append({"role": "user", "content": nudge})
        else:
            messages.append({"role": "user", "content": "\n".join(replies) + "\n" + nudge})
    run.error = "no final answer"
    return run
