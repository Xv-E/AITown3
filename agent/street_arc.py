"""
一局「三夜」 — 把模拟变成一局有压力、有选择、有结局的游戏。整局的内容全写在世界 JSON 的 "arc" 段里
（生成器 scripts/make_triad_streets.py），这里只是通用的执行器：

  生存     每天要吃一顿、晚上要有地方睡；没吃到 → 扣血、心情变差；没床 → 露宿、被差人赶
  活路     arc.actions：在某地、某段时间能做的事（搬货、帮摊档、租床位、替人还债……），每样都讨好一些人、得罪另一些人
  场景     arc.scenes：到点让某个 NPC 去找玩家（storyteller 的 talk / ask），当面说完弹出选择卡；
           选项的条件 / 后果都是数据（好感、声望、钱、标记、入会考验……）
  债       arc.debts：到期由收数的人来收，钱不够就砸档
  对决     arc.showdown：第三晚两帮对峙，时间停住，等玩家选边 / 选出路；胜负看三天里做过的事
  结局     arc.endings：按对决的选择 / 胜负 / 中途倒下决定，附带后日谈
  因为你   每个选择、每笔钱、每次入会都记进「因为你」日志，写明影响了谁

状态存在图里的 (:Arc {name: 'Run'}) 节点（config / state 两个 JSON 属性），存档读档自然带上。
世界没有 arc 段时整个模块什么都不做。

核心逻辑只通过 Port 读写世界（GraphPort 用 Neo4j；测试用内存里的假 Port），所以能离线测试。
"""

from __future__ import annotations

import json
import re
import threading
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple

if TYPE_CHECKING:
    from game_loop import GameLoop

ARC_NODE = "Run"
LOG_LIMIT = 80
# 场景的 NPC 一直没走到玩家跟前：过这么多游戏小时也照样弹出选择（「话传到你耳朵里」）
LATE_HOURS = 3.0
# 场景到点时条件不满足：等这么多游戏小时还不满足就作罢
UNTIL_HOURS = 12.0
FOOD_KINDS = {"food", "meal", "cooked"}

_lock = threading.RLock()


def pretty(name: Any) -> str:
    """BigMa → Big Ma，SilverDragons → Silver Dragons。"""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(name or ""))


def abs_hours(sim_time: float) -> float:
    from routine import DAY_HOUR_OFFSET, DAY_LENGTH_SECONDS

    return max(0.0, float(sim_time)) / DAY_LENGTH_SECONDS * 24.0 + DAY_HOUR_OFFSET


def day_hour(sim_time: float) -> Tuple[int, float]:
    h = abs_hours(sim_time)
    return int(h // 24) + 1, h % 24


def at_hours(at: Dict[str, Any]) -> float:
    """{"day": 2, "hour": 22} → 从第 1 天 0 点起的小时数。"""
    return (int(at.get("day") or 1) - 1) * 24.0 + float(at.get("hour") or 0)


def night_of(sim_time: float) -> int:
    """凌晨 0–6 点还算前一天的夜里。"""
    day, hour = day_hour(sim_time)
    return day if hour >= 6 else day - 1


def clock_of(at: Dict[str, Any]) -> str:
    h = float(at.get("hour") or 0)
    return f"Day {int(at.get('day') or 1)} {int(h):02d}:{int(round((h - int(h)) * 60)):02d}"


def _clock(sim_time: float) -> str:
    day, hour = day_hour(sim_time)
    return f"Day {day} {int(hour):02d}:{int((hour - int(hour)) * 60):02d}"


def new_state() -> Dict[str, Any]:
    return {
        "started": False, "day_seen": 1, "ate": {}, "bed": {}, "nights": {}, "flags": [], "counters": {},
        "debts": {}, "scenes": {}, "pending": [], "done_today": {}, "warned": {}, "log": [],
        "members": [], "showdown": {"status": "idle"}, "ending": None,
    }


# ---------------------------------------------------------------------------
# Port：核心逻辑读写世界的唯一途径
# ---------------------------------------------------------------------------

class GraphPort:
    """真实世界（Neo4j）。loop 可选：有它才能派 NPC 去说话、发公告、把人叫到对决现场。"""

    def __init__(self, world, player: str, loop: Optional["GameLoop"] = None, memory=None) -> None:
        self.world = world
        self.player = player
        self.loop = loop
        self.memory = memory if memory is not None else getattr(loop, "memory", None)

    def _q(self, query: str, **params) -> List[Dict[str, Any]]:
        return [dict(r) for r in (self.world.run_query(query, **params) or [])]

    # 读
    def cash(self, who: str) -> int:
        """手上几张钞票（item_kind = cash，一张一元；见 content/streets）。"""
        rows = self._q(
            "MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) WHERE i.item_kind = 'cash' RETURN count(i) AS c", n=who)
        return int(rows[0]["c"]) if rows else 0

    def _ask(self, template: str, goal: str) -> List[Any]:
        """群体的事都在内容包规则里（content/base/rules/groups.pl）。"""
        from rulebook import ask

        return ask(self.world, template, goal)

    def trust(self, npc: str) -> int:
        from npc_knowledge import get_trust

        return get_trust(self.world, npc)

    def standing(self, faction: str) -> float:
        from prolog_engine import atom

        rows = self._ask("V", f"standing({atom(self.player)}, {atom(faction)}, V)")
        return float(rows[0]) if rows else 0.0

    def memberships(self) -> List[str]:
        rows = self._q("MATCH (:Person {name: $p})-[:MEMBER_OF]->(f:Faction) RETURN f.name AS f ORDER BY f", p=self.player)
        return [str(r["f"]) for r in rows if r.get("f")]

    def _join_check(self, faction: str) -> Dict[str, Any]:
        from prolog_engine import atom

        rows = self._ask("C", f"check_dict({atom(self.player)}, {atom(faction)}, '', C)")
        return dict(rows[0]) if rows and isinstance(rows[0], dict) else {}

    def location(self, who: str) -> str:
        rows = self._q("MATCH (:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1", n=who)
        return str(rows[0]["l"]) if rows else ""

    def hp(self, who: str) -> int:
        rows = self._q("MATCH (p:Person {name: $n}) RETURN coalesce(p.hp, 100) AS hp", n=who)
        return int(rows[0]["hp"]) if rows else 0

    def open_trial(self, faction: str) -> str:
        rows = self._q(
            "MATCH (q:Quest {kind: 'trial', faction: $f, helper: $p}) WHERE toLower(coalesce(q.state, '')) = 'active' "
            "RETURN q.objective AS o LIMIT 1", f=faction, p=self.player)
        return str(rows[0]["o"] or "") if rows else ""

    def join_threshold(self, faction: str) -> float:
        return float(self._join_check(faction).get("threshold") or 0.0)

    # 写
    def transfer(self, frm: str, to: str, amount: int) -> int:
        """frm 给 to 至多 amount 张钞票，返回实际给了几张（钱只换手，见 content/streets）。"""
        from graph_ops import apply_op

        before = self.cash(to)
        apply_op(self.world, {"op": "transfer", "from": "@a", "to": "@b", "kind": "cash", "count": int(amount)},
                 {"a": frm, "b": to})
        return self.cash(to) - before

    def adjust_trust(self, npc: str, delta: int) -> int:
        from npc_knowledge import adjust_trust

        return adjust_trust(self.world, npc, int(delta))

    def adjust_standing(self, faction: str, delta: float) -> float:
        """在某群体眼里的声望 -10..10：(:Person)-[:STANDING {value}]->(:Faction)。"""
        from graph_ops import apply_op

        apply_op(self.world, {"op": "add_rel_prop", "a": "@p", "a_label": "Person", "b": "@f", "b_label": "Faction",
                              "rel": "STANDING", "prop": "value", "delta": float(delta), "min": -10, "max": 10},
                 {"p": self.player, "f": faction})
        return self.standing(faction)

    def adjust_hp(self, who: str, delta: int, mood: str = "") -> int:
        rows = self._q(
            """
            MATCH (p:Person {name: $n})
            SET p.hp = CASE WHEN coalesce(p.hp, 100) + $d < 1 THEN 1
                            WHEN coalesce(p.hp, 100) + $d > 120 THEN 120 ELSE coalesce(p.hp, 100) + $d END,
                p.mood = CASE WHEN $m = '' THEN p.mood ELSE $m END
            RETURN p.hp AS hp
            """,
            n=who, d=int(delta), m=mood,
        )
        return int(rows[0]["hp"]) if rows else 0

    def feel(self, a: str, b: str, delta: int, why: str = "") -> None:
        from relations import adjust

        adjust(self.world, a, b, int(delta), reason=why)

    def give_food(self, stall: str, archetype: str) -> bool:
        from graph_ops import apply_op

        rows = self._q("MATCH (i:Item {name: $s}) RETURN coalesce(i.stock, 0) AS s", s=stall)
        if stall and (not rows or int(rows[0]["s"] or 0) < 1):
            return False
        if stall:
            self._q("MATCH (i:Item {name: $s}) SET i.stock = coalesce(i.stock, 0) - 1", s=stall)
        apply_op(self.world, {"op": "spawn_item", "archetype": archetype, "held_by": "@c"}, {"c": self.player})
        return True

    def smash(self, business: str, gang: str) -> str:
        rows = self._q(
            "MATCH (i:Item {name: $i}) SET i.stock = 0, i.smashed_by = $g RETURN i.owner AS o", i=business, g=gang)
        return str(rows[0]["o"] or "") if rows else ""

    def start_trial(self, faction: str) -> str:
        """入会考验（和规则 ask_to_join 出的一样的任务），不要求成员此刻在场：场景里已经谈好了。"""
        from prolog_engine import atom

        check = self._join_check(faction)
        trial_item = str(check.get("trial_item") or "")
        if not trial_item:
            return ""
        leaders = self._ask("L", f"leader_of({atom(faction)}, L)")
        giver = str(leaders[0]) if leaders else ""
        objective = f"Hand {trial_item} to {giver} yourself to be accepted into {faction}"
        self._q(
            """
            MERGE (q:Quest {name: $q})
            SET q.kind = 'trial', q.faction = $f, q.helper = $p, q.item = $item,
                q.state = 'active', q.stage = 'asked', q.objective = $obj, q.description = $text
            WITH q
            MATCH (g:Person {name: $g}), (p:Person {name: $p})
            MERGE (g)-[:GIVES_QUEST]->(q)
            MERGE (p)-[:ACCEPTED_QUEST]->(q)
            """,
            q=f"Trial{faction}", f=faction, p=self.player, item=trial_item, obj=objective,
            text=str(check.get("trial_text") or "") or f"{faction} wants proof before they take you in.", g=giver,
        )
        return objective

    def admit(self, faction: str, via: str = "") -> None:
        """入会：效果由规则 admit/4 给出（成员关系、知道的内情、记忆……），照常写图。"""
        from prolog_engine import atom
        from rulebook import apply_effects, use_memory

        if self.memory is not None:
            use_memory(self.memory)
        effects = self._ask("E", f"admit({atom(self.player)}, {atom(faction)}, {atom(via or '')}, Es), member(E, Es)")
        apply_effects(self.world, effects)

    def tell(self, npc: str, text: str) -> None:
        """挂在 NPC 心上（之后的对话会带出来）；有 GameLoop 就再推一个触发器。"""
        from storyteller import set_concern

        set_concern(self.world, npc, text)
        if self.loop is not None:
            from triggers import Trigger

            state = self.loop.get_agent_state(npc)
            if state is not None:
                self.loop._push_triggers(state, [Trigger("event", "story", text, 0.6, self.loop.sim_time)])

    def announce(self, text: str) -> None:
        if self.loop is not None:
            self.loop._record_announcements({"events": [{"type": "announce", "text": text}]})

    def set_turf(self, faction: str, location: str, strength: float) -> None:
        from faction_sim import refresh_control, set_strength

        set_strength(self.world, faction, location, strength)
        refresh_control(self.world)

    def send(self, scene: Dict[str, Any]) -> bool:
        """让场景里的 NPC 去找玩家（storyteller 的 talk / ask beat）。"""
        loop = self.loop
        st = getattr(loop, "storyteller", None)
        if loop is None or st is None or loop.get_agent_state(scene.get("who") or "") is None:
            return False
        if scene.get("op") == "ask":
            beat = {"op": "ask", "who": scene["who"], "item": scene.get("item") or "cash",
                    "why": scene.get("why") or scene.get("topic") or "", "reward": scene.get("reward") or ""}
        else:
            beat = {"op": "talk", "who": scene["who"], "to": self.player, "topic": scene.get("topic") or ""}
        if scene.get("thread"):
            beat["thread"] = scene["thread"]
        beat["seek"] = True  # 写好的场景：就是要上门来找玩家
        return bool(st.apply(loop, {"beats": [beat]}))

    def note(self, thread: str, text: str) -> None:
        st = getattr(self.loop, "storyteller", None)
        if st is not None and thread:
            st.note(thread, text, _clock(self.loop.sim_time), self.loop.sim_time)

    def open_threads(self, threads: List[Dict[str, Any]]) -> None:
        st = getattr(self.loop, "storyteller", None)
        if st is not None and threads:
            st.merge_threads([dict(t, pinned=True) for t in threads], _clock(self.loop.sim_time), self.loop.sim_time)
            for t in threads:
                th = st.thread(t.get("id") or "")
                if th is not None:
                    th["pinned"] = True

    def gather(self, names: List[str], location: str) -> None:
        """对决：把两帮的人叫到现场（停下手头的事，站到那块地上）。"""
        import spatial

        loop = self.loop
        for name in names:
            if loop is not None:
                state = loop.get_agent_state(name)
                if state is not None:
                    try:
                        loop._cancel_pending(state, apply=False)
                    except Exception:  # noqa: BLE001
                        pass
                    state.current_plan, state.plan_index = [], 0
            self._q(
                """
                MATCH (p:Person {name: $n}) OPTIONAL MATCH (p)-[r:LOCATED_AT]->() DELETE r
                WITH DISTINCT p MATCH (l:Location {name: $l}) MERGE (p)-[:LOCATED_AT]->(l)
                REMOVE p.x, p.y, p.walk_path, p.walk_t0, p.walk_secs
                """,
                n=name, l=location,
            )
            try:
                spatial.person_cell(self.world, name)
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# 条件
# ---------------------------------------------------------------------------

def check(cond: Optional[Dict[str, Any]], state: Dict[str, Any], port, ctx: Optional[Dict[str, Any]] = None
          ) -> Tuple[bool, str]:
    """条件成立？不成立时给一句玩家看得懂的理由。"""
    if not cond:
        return True, ""
    ctx = ctx or {}
    me = port.player
    for key, want in cond.items():
        ok, why = True, ""
        if key == "all":
            for c in want:
                ok, why = check(c, state, port, ctx)
                if not ok:
                    break
        elif key == "any":
            results = [check(c, state, port, ctx) for c in want]
            ok = any(r[0] for r in results)
            why = " or ".join(r[1] for r in results if r[1])
        elif key == "cash":
            ok, why = port.cash(me) >= int(want), f"needs ${int(want)}"
        elif key == "flag":
            ok, why = want in state["flags"], f"needs: {want.replace('_', ' ')}"
        elif key == "not_flag":
            ok, why = want not in state["flags"], cond.get("why") or "already done"
        elif key == "member":
            ok, why = want in port.memberships(), f"only for a {pretty(want)} member"
        elif key == "not_member":
            ok, why = want not in port.memberships(), f"not while you're with {pretty(want)}"
        elif key == "standing":
            for f, n in want.items():
                if port.standing(f) < float(n):
                    ok, why = False, f"needs standing {float(n):+.0f} with {pretty(f)}"
                    break
        elif key == "trust":
            for npc, n in want.items():
                if port.trust(npc) < int(n):
                    ok, why = False, f"{pretty(npc)} doesn't trust you enough yet"
                    break
        elif key == "trusting":
            people, n, need = want.get("people") or [], int(want.get("min") or 3), int(want.get("count") or 1)
            have = sum(1 for p in people if port.trust(p) >= n)
            ok, why = have >= need, f"{have}/{need} of them trust you"
        elif key == "debt_paid":
            d = state["debts"].get(want) or {}
            ok, why = d.get("status") == "paid", "the debt isn't paid"
        elif key == "debt_open":
            d = state["debts"].get(want) or {}
            ok, why = d.get("status") == "open" and float(d.get("owed") or 0) > 0, "nothing owed"
        elif key == "counter":
            for k, n in want.items():
                if float(state["counters"].get(k, 0)) < float(n):
                    ok, why = False, f"{state['counters'].get(k, 0)}/{n}"
                    break
        elif key == "present":
            ok, why = port.location(want) == port.location(me), f"{pretty(want)} isn't here"
        elif key == "present_any":
            here = port.location(me)
            ok, why = any(port.location(p) == here for p in want), \
                "none of " + ", ".join(pretty(p) for p in want) + " is here"
        elif key == "at":
            places = [want] if isinstance(want, str) else list(want)
            ok, why = port.location(me) in places, "only at " + " / ".join(pretty(p) for p in places)
        elif key == "ending":
            ok, why = ctx.get("ending") in ([want] if isinstance(want, str) else want), ""
        elif key == "hours":
            hour = float(ctx.get("hour", 12.0))
            a, b = float(want[0]), float(want[1])
            ok = a <= hour < b if a <= b else (hour >= a or hour < b)
            why = f"only between {int(a):02d}:00 and {int(b):02d}:00"
        elif key == "why":
            continue
        if not ok:
            return False, cond.get("why") or why
    return True, ""


# ---------------------------------------------------------------------------
# 后果
# ---------------------------------------------------------------------------

def apply_effects(effects: Iterable[Dict[str, Any]], state: Dict[str, Any], port, cfg: Dict[str, Any],
                  ctx: Optional[Dict[str, Any]] = None) -> List[str]:
    """执行一串后果，返回「影响了谁」的短句（进因为你日志）。"""
    ctx = ctx or {}
    me = port.player
    out: List[str] = []
    for e in effects or []:
        if "trust" in e:
            new = port.adjust_trust(e["trust"], int(e.get("delta") or 0))
            out.append(f"{pretty(e['trust'])} {int(e.get('delta') or 0):+d} trust (now {new})")
        elif "standing" in e:
            new = port.adjust_standing(e["standing"], float(e.get("delta") or 0))
            out.append(f"{pretty(e['standing'])} {float(e.get('delta') or 0):+g} standing (now {new:+.1f})")
        elif "debt" in e:  # 先于 "pay"：{"debt": id, "pay": n}
            out += pay_debt(e["debt"], int(e.get("pay") or 0), state, port, cfg, payer=e.get("from") or me)
        elif "pay" in e:
            moved = port.transfer(me, e["pay"], int(e.get("amount") or 1))
            ctx["moved"] = moved
            if moved:
                out.append(f"you paid {pretty(e['pay'])} ${moved}")
                if e.get("counter"):
                    _bump(state, e["counter"], moved)
        elif "earn" in e:
            moved = port.transfer(e.get("from") or "", me, int(e["earn"]))
            ctx["moved"] = moved
            out.append(f"{pretty(e.get('from'))} paid you ${moved}" if moved else f"{pretty(e.get('from'))} had no cash to pay you")
        elif "flag" in e:
            if e["flag"] not in state["flags"]:
                state["flags"].append(e["flag"])
        elif "unflag" in e:
            state["flags"] = [f for f in state["flags"] if f != e["unflag"]]
        elif "counter" in e:
            _bump(state, e["counter"], float(e.get("add") or 1))
        elif "food" in e:
            if port.give_food(e.get("stall") or "", e["food"]):
                out.append(f"you got {pretty(e['food']).lower()}")
            else:
                out.append(f"{pretty(e.get('stall'))} had nothing left to give")
        elif "trial" in e:
            objective = port.start_trial(e["trial"])
            if objective:
                out.append(f"trial: {objective}")
        elif "admit" in e:
            if e["admit"] not in port.memberships():
                port.admit(e["admit"], e.get("via") or "")
                out.append(f"you joined {pretty(e['admit'])}")
        elif "feel" in e:
            a, b = e["feel"]
            port.feel(a, b, int(e.get("delta") or 0), e.get("why") or "")
            out.append(f"{pretty(a)} {'warmer' if int(e.get('delta') or 0) > 0 else 'colder'} toward {pretty(b)}")
        elif "tell" in e:
            port.tell(e["tell"], e.get("text") or "")
        elif "note" in e:
            port.note(e.get("thread") or ctx.get("thread") or "", e["note"])
        elif "hp" in e:
            new = port.adjust_hp(me, int(e["hp"]), e.get("mood") or "")
            out.append(f"you {int(e['hp']):+d} HP (now {new})")
        elif "announce" in e:
            port.announce(e["announce"])
        elif "turf" in e:
            port.set_turf(e["turf"], e.get("at") or "", float(e.get("strength") or 0))
        elif "bed" in e:
            state["bed"][str(ctx.get("night", 0))] = e["bed"]
    return out


def _bump(state: Dict[str, Any], key: str, by: float) -> None:
    v = float(state["counters"].get(key, 0)) + float(by)
    state["counters"][key] = int(v) if v.is_integer() else v


def pay_debt(did: str, amount: int, state: Dict[str, Any], port, cfg: Dict[str, Any], *, payer: str) -> List[str]:
    """替欠债的人还钱：钱直接到收债帮派的老大手里。"""
    spec = next((d for d in cfg.get("debts") or [] if d["id"] == did), None)
    d = state["debts"].get(did)
    if spec is None or d is None or d.get("status") != "open":
        return []
    want = min(int(amount), int(float(d.get("owed") or 0)))
    if want <= 0:
        return []
    moved = port.transfer(payer, spec.get("boss") or spec.get("collector") or "", want)
    if not moved:
        return [f"{pretty(payer)} had no cash for {pretty(spec['debtor'])}'s debt"]
    d["owed"] = round(float(d["owed"]) - moved, 2)
    d["paid"] = int(d.get("paid") or 0) + moved
    if payer == port.player:
        d["by_player"] = int(d.get("by_player") or 0) + moved
    out = [f"{pretty(spec['debtor'])}'s debt -${moved} ({pretty(payer)} paid; ${d['owed']:.0f} left)"]
    if d["owed"] <= 0:
        d["status"] = "paid"
        out.append(f"{pretty(spec['debtor'])}'s debt is cleared")
    return out


# ---------------------------------------------------------------------------
# 一局
# ---------------------------------------------------------------------------

class Run:
    """一局的规则（config）+ 进度（state）+ 世界（port）。所有方法都是同步、可测的。"""

    def __init__(self, cfg: Dict[str, Any], state: Optional[Dict[str, Any]], port) -> None:
        self.cfg = cfg
        self.state = state if state else new_state()
        for k, v in new_state().items():
            self.state.setdefault(k, v)
        self.port = port

    # ----- 日志 -----

    def log(self, sim_time: float, text: str, effects: Optional[List[str]] = None, kind: str = "",
            thread: str = "") -> None:
        day, _ = day_hour(sim_time)
        self.state["log"].append({"t": round(float(sim_time), 2), "clock": _clock(sim_time), "day": day,
                                  "text": text, "effects": [e for e in effects or [] if e], "kind": kind,
                                  "thread": thread})
        del self.state["log"][:-LOG_LIMIT]

    # ----- 开局 -----

    def start(self, sim_time: float) -> None:
        if self.state["started"]:
            return
        self.state["started"] = True
        for d in self.cfg.get("debts") or []:
            self.state["debts"][d["id"]] = {"owed": float(d["amount"]), "paid": 0, "status": "open"}
        self.port.open_threads(self.cfg.get("threads") or [])
        for w in self.cfg.get("seed_whispers") or []:
            self.port.tell(w["to"], w["text"])
        for t in self.cfg.get("threads") or []:
            if t.get("note"):
                self.port.note(t["id"], t["note"])
        self.state["members"] = sorted(self.port.memberships())
        self.log(sim_time, self.cfg.get("opening") or "The run begins.", kind="start")

    # ----- 每拍 -----

    def tick(self, sim_time: float) -> List[str]:
        """推进一局；返回这拍发生的大事（给公告）。"""
        if self.state.get("ending"):
            return []
        self.start(sim_time)
        news: List[str] = []
        day, hour = day_hour(sim_time)
        now_h = abs_hours(sim_time)
        news += self._roll_days(sim_time, day)
        news += self._nights(sim_time, day, hour)
        news += self._debts(sim_time, now_h)
        self._scenes(sim_time, now_h, hour)
        self._memberships(sim_time)
        news += self._showdown(sim_time, now_h)
        if not self.state.get("ending") and self.port.hp(self.port.player) <= 1:
            self.end(sim_time, self.cfg.get("fail_ending") or "broke", reason="You collapsed on the street.")
        return news

    def _roll_days(self, sim_time: float, day: int) -> List[str]:
        """跨过午夜：前一天没吃东西就挨饿。"""
        news = []
        hunger = self.cfg.get("hunger") or {}
        while self.state["day_seen"] < day:
            past = self.state["day_seen"]
            self.state["day_seen"] = past + 1
            if not self.state["ate"].get(str(past)):
                hp = int(hunger.get("hp") or 15)
                new = self.port.adjust_hp(self.port.player, -hp, hunger.get("mood") or "starving")
                self.log(sim_time, hunger.get("text") or f"You went a whole day without eating.",
                         [f"you -{hp} HP (now {new})"], kind="need")
                news.append(f"{pretty(self.port.player)} went hungry on day {past}.")
        return news

    def _nights(self, sim_time: float, day: int, hour: float) -> List[str]:
        """凌晨查一次睡在哪：有资格的床 → 睡好；否则露宿 / 被赶。第 n 晚 = 第 n 天的夜里（第 n+1 天凌晨查）。"""
        sleep = self.cfg.get("sleep") or {}
        check_at = float(sleep.get("check_hour") or 2)
        night = day - 1
        if night < 1 or hour < check_at or hour >= 6 or str(night) in self.state["nights"]:
            return []
        if night >= int(self.cfg.get("days") or 3):
            return []
        here = self.port.location(self.port.player)
        bed = next((b for b in self.beds(sim_time, night=night) if b["ok"] and b["location"] == here), None)
        if bed is not None:
            self.state["nights"][str(night)] = here
            gain = int(sleep.get("rest_hp") or 0)
            effects = [f"you +{gain} HP"] if gain and self.port.adjust_hp(self.port.player, gain, "rested") else []
            self.log(sim_time, f"Night {night}: you slept at {pretty(here)} — {bed['label']}.", effects, kind="need")
            return []
        rough = sleep.get("rough") or {}
        shelter = here in (rough.get("locations") or [])
        hp = int(rough.get("hp") or 5) if shelter else int((sleep.get("moved_on") or {}).get("hp") or 10)
        new = self.port.adjust_hp(self.port.player, -hp, "exhausted")
        self.state["nights"][str(night)] = "rough"
        text = (rough.get("text") if shelter else (sleep.get("moved_on") or {}).get("text")) or "You slept rough."
        self.log(sim_time, f"Night {night}: {text}", [f"you -{hp} HP (now {new})"], kind="need")
        return [f"{pretty(self.port.player)} slept rough on night {night}."]

    def beds(self, sim_time: float, night: Optional[int] = None) -> List[Dict[str, Any]]:
        """今晚能睡哪：每张床的条件写在 sleep.beds 里（付了床位钱、是某帮的人、某人够信你……）。"""
        if night is None:
            night = night_of(sim_time)
        out = []
        for b in (self.cfg.get("sleep") or {}).get("beds") or []:
            cond = dict(b.get("requires") or {})
            paid = cond.pop("paid", None)
            ok, why = check(cond, self.state, self.port)
            if paid and self.state["bed"].get(str(night)) != b["location"]:
                ok, why = False, b.get("unpaid") or "not paid for tonight"
            out.append({"location": b["location"], "label": b.get("label") or pretty(b["location"]),
                        "ok": ok, "why": why})
        return out

    def _debts(self, sim_time: float, now_h: float) -> List[str]:
        news = []
        for spec in self.cfg.get("debts") or []:
            d = self.state["debts"].get(spec["id"])
            if d is None or d.get("closed"):
                continue
            due = now_h >= at_hours(spec["due"])
            if d.get("status") == "open" and not due:
                continue
            debtor, collector = spec["debtor"], spec.get("collector") or ""
            # 收债的人来了；debtor_pays：先拿欠债人自己口袋里的（默认不拿：她的进账都花在进货和每天的保护费上了）
            self_paid = (pay_debt(spec["id"], int(float(d["owed"])), self.state, self.port, self.cfg, payer=debtor)
                         if spec.get("debtor_pays") and d.get("status") == "open" else [])
            d["closed"] = True
            if d["status"] == "paid":
                text = (spec.get("paid_text") if due else spec.get("paid_early_text")) or                     f"{pretty(debtor)}'s debt to {pretty(spec['creditor'])} is paid."
                effects = self_paid + apply_effects(spec.get("on_paid") or [], self.state, self.port, self.cfg)
                if d.get("by_player"):
                    effects.insert(0, f"you put in ${d['by_player']}")
                self.log(sim_time, text, effects, kind="debt", thread=spec.get("thread") or "")
                self.port.note(spec.get("thread") or "", text)
                news.append(text)
                continue
            d["status"] = "defaulted"
            owner = self.port.smash(spec["business"], spec["creditor"]) if spec.get("business") else ""
            if owner:
                self.port.adjust_hp(owner, -10, "afraid")
            text = spec.get("smash_text") or f"{pretty(collector)} smashed {pretty(debtor)}'s stall."
            effects = apply_effects(spec.get("on_default") or [], self.state, self.port, self.cfg)
            if "promised_" + debtor.lower() in self.state["flags"] or d.get("by_player"):
                effects.insert(0, "you didn't come through in time")
            self.log(sim_time, text, effects, kind="debt", thread=spec.get("thread") or "")
            self.port.note(spec.get("thread") or "", text)
            news.append(text)
        return news

    # ----- 场景 -----

    def _scenes(self, sim_time: float, now_h: float, hour: float) -> None:
        for sc in self.cfg.get("scenes") or []:
            s = self.state["scenes"].setdefault(sc["id"], {"status": "waiting"})
            if s["status"] == "waiting":
                due = at_hours(sc["at"])
                if now_h < due:
                    continue
                ok, _ = check(sc.get("requires"), self.state, self.port, {"hour": hour})
                if not ok:
                    if now_h > due + float(sc.get("until_hours") or UNTIL_HOURS):
                        s["status"] = "skipped"
                    continue
                if sc.get("op") in ("talk", "ask") and self.port.send(sc):
                    s.update(status="sent", at=round(sim_time, 2))
                else:
                    self._offer(sc["id"], late=False)
            elif s["status"] == "sent":
                if now_h - abs_hours(float(s.get("at") or 0)) >= float(sc.get("late_hours") or LATE_HOURS):
                    self._offer(sc["id"], late=True)

    def _offer(self, sid: str, *, late: bool) -> None:
        s = self.state["scenes"].setdefault(sid, {"status": "waiting"})
        if s["status"] in ("offered", "done"):
            return
        s.update(status="offered", late=late)
        if sid not in self.state["pending"]:
            self.state["pending"].append(sid)

    def on_conversation(self, a: str, b: str) -> None:
        """玩家和场景里的 NPC 说上了话：弹出这个场景的选择。"""
        me = self.port.player
        if me not in (a, b):
            return
        other = b if a == me else a
        for sc in self.cfg.get("scenes") or []:
            s = self.state["scenes"].get(sc["id"]) or {}
            if s.get("status") == "sent" and sc.get("who") == other:
                self._offer(sc["id"], late=False)

    def scene(self, sid: str) -> Optional[Dict[str, Any]]:
        if sid == (self.cfg.get("showdown") or {}).get("id"):
            return self.cfg["showdown"]
        return next((sc for sc in self.cfg.get("scenes") or [] if sc["id"] == sid), None)

    def choose(self, sid: str, option: str, sim_time: float) -> Dict[str, Any]:
        sc = self.scene(sid)
        if sc is None or sid not in self.state["pending"]:
            return {"ok": False, "error": "That choice isn't open"}
        opt = next((o for o in sc.get("options") or [] if o["id"] == option), None)
        if opt is None:
            return {"ok": False, "error": "No such option"}
        ok, why = check(opt.get("requires"), self.state, self.port, {"hour": day_hour(sim_time)[1]})
        if not ok:
            return {"ok": False, "error": why}
        self.state["pending"].remove(sid)
        if sc is self.cfg.get("showdown"):
            return self._resolve_showdown(opt, sim_time)
        self.state["scenes"].setdefault(sid, {})["status"] = "done"
        self.state["scenes"][sid]["choice"] = option
        ctx = {"thread": sc.get("thread") or ""}
        effects = apply_effects(opt.get("effects") or [], self.state, self.port, self.cfg, ctx)
        text = opt.get("log") or f"{sc.get('title') or sid}: {opt.get('label')}"
        self.log(sim_time, text, effects, kind="choice", thread=sc.get("thread") or "")
        if sc.get("thread"):
            self.port.note(sc["thread"], f"{pretty(self.port.player)} chose: {opt.get('label')}. {opt.get('log') or ''}".strip())
        return {"ok": True, "text": text, "effects": effects}

    # ----- 活路（在某地能做的事）-----

    def actions_here(self, sim_time: float) -> List[Dict[str, Any]]:
        day, hour = day_hour(sim_time)
        here = self.port.location(self.port.player)
        out = []
        for a in self.cfg.get("actions") or []:
            if here not in (a.get("at") or []):
                continue
            ok, why = check(a.get("requires"), self.state, self.port, {"hour": hour})
            if ok and a.get("hours"):
                ok, why = check({"hours": a["hours"]}, self.state, self.port, {"hour": hour})
            used = int(self.state["done_today"].get(f"{day}:{a['id']}", 0))
            if ok and a.get("per_day") and used >= int(a["per_day"]):
                ok, why = False, a.get("done_text") or "done for today"
            out.append({"id": a["id"], "label": a.get("label") or a["id"], "available": ok, "reason": why,
                        "hint": a.get("hint") or ""})
        return out

    def act(self, aid: str, sim_time: float) -> Dict[str, Any]:
        spec = next((a for a in self.cfg.get("actions") or [] if a["id"] == aid), None)
        if spec is None:
            return {"ok": False, "error": "Unknown action"}
        mine = next((a for a in self.actions_here(sim_time) if a["id"] == aid), None)
        if mine is None:
            return {"ok": False, "error": "You can't do that here"}
        if not mine["available"]:
            return {"ok": False, "error": mine["reason"]}
        day, _ = day_hour(sim_time)
        key = f"{day}:{aid}"
        self.state["done_today"][key] = int(self.state["done_today"].get(key, 0)) + 1
        ctx = {"night": night_of(sim_time), "thread": spec.get("thread") or ""}
        effects = apply_effects(spec.get("effects") or [], self.state, self.port, self.cfg, ctx)
        text = spec.get("log") or spec.get("label") or aid
        self.log(sim_time, text, effects, kind="action", thread=spec.get("thread") or "")
        if spec.get("thread"):
            self.port.note(spec["thread"], f"{pretty(self.port.player)}: {text}")
        self._memberships(sim_time)
        return {"ok": True, "text": text, "effects": effects}

    # ----- 玩家自己做的事（吃、送东西、收数、动手）-----

    def on_player_action(self, sim_time: float, action: str, capability: str, args: List[str],
                         item_kind: str = "", notes: Optional[List[str]] = None) -> List[str]:
        day, _ = day_hour(sim_time)
        effects: List[str] = []
        if capability == "consume" and item_kind in FOOD_KINDS:
            if not self.state["ate"].get(str(day)):
                self.state["ate"][str(day)] = True
                self.log(sim_time, f"You ate (day {day}).", kind="need")
        elif capability == "give" and len(args) >= 3:
            _giver, item, receiver = args[:3]
            for g in self.cfg.get("gifts") or []:
                if g.get("to") != receiver or (g.get("item_kind") and g["item_kind"] != item_kind):
                    continue
                if g.get("debt"):
                    # 给欠债的人钱：她马上拿去还（钱从她手里到收债的老大那儿）
                    effects += pay_debt(g["debt"], 1, self.state, self.port, self.cfg, payer=receiver)
                    d = self.state["debts"].get(g["debt"]) or {}
                    d["by_player"] = int(d.get("by_player") or 0) + 1
                if g.get("counter"):
                    _bump(self.state, g["counter"], 1)
                effects += apply_effects(g.get("effects") or [], self.state, self.port, self.cfg)
                self.log(sim_time, g.get("log") or f"You gave {pretty(receiver)} {pretty(item)}.",
                         [f"{pretty(receiver)} +2 trust"] + effects, kind="gift", thread=g.get("thread") or "")
                self.port.note(g.get("thread") or "", f"{pretty(self.port.player)} gave {pretty(receiver)} {item_kind or item}.")
                break
            else:
                thing = re.sub(r"_?\d+$", "", item)
                self.log(sim_time, f"You gave {pretty(receiver)} {pretty(thing)}.",
                         [f"{pretty(receiver)} +2 trust"], kind="gift")
            self._memberships(sim_time)
        elif action == "collect_dues":
            paid = [n for n in notes or [] if " paid $" in n]
            if paid:
                hurt = self.cfg.get("collect_angers") or {}
                for note in paid:
                    owner = note.split(" paid $", 1)[0].strip()
                    if owner:
                        effects.append(f"{pretty(owner)} -1 trust (now {self.port.adjust_trust(owner, -1)})")
                for e in apply_effects(hurt.get("effects") or [], self.state, self.port, self.cfg):
                    effects.append(e)
                self.log(sim_time, "You collected protection money from the stalls.", effects, kind="action")
        elif capability == "attack" and len(args) >= 2:
            self.log(sim_time, f"You hit {pretty(args[1])}.", [f"{pretty(args[1])} will remember it"], kind="action")
        return effects

    def _memberships(self, sim_time: float) -> None:
        now = sorted(self.port.memberships())
        before = set(self.state.get("members") or [])
        for f in now:
            if f not in before:
                text = (self.cfg.get("joined_text") or {}).get(f) or f"You joined {pretty(f)}."
                self.log(sim_time, text, [f"{pretty(f)}: you're one of them now"], kind="join")
        for f in before - set(now):
            self.log(sim_time, f"You left {pretty(f)}.", [f"{pretty(f)} won't forget it"], kind="join")
        self.state["members"] = now

    # ----- 对决 -----

    def _showdown(self, sim_time: float, now_h: float) -> List[str]:
        sd = self.cfg.get("showdown")
        if not sd or self.state["showdown"].get("status") != "idle" or now_h < at_hours(sd["at"]):
            return []
        self.state["showdown"] = {"status": "held", "at": round(sim_time, 2)}
        self.port.gather(sd.get("gather") or [], sd.get("location") or "")
        if sd["id"] not in self.state["pending"]:
            self.state["pending"].insert(0, sd["id"])
        self.log(sim_time, sd.get("log") or sd.get("title") or "The showdown.", kind="showdown")
        return [sd.get("announce") or sd.get("title") or "The two gangs face off."]

    def holds_time(self) -> bool:
        return self.state["showdown"].get("status") == "held"

    def side_score(self, side: str) -> Tuple[int, List[str]]:
        spec = ((self.cfg.get("showdown") or {}).get("sides") or {}).get(side) or {}
        score, why = int(spec.get("base") or 0), []
        for b in spec.get("bonus") or []:
            ok, _ = check(b.get("if"), self.state, self.port)
            if ok:
                score += int(b.get("add") or 0)
                if b.get("why"):
                    why.append(f"{int(b.get('add') or 0):+d} {b['why']}")
        return score, why

    def _resolve_showdown(self, opt: Dict[str, Any], sim_time: float) -> Dict[str, Any]:
        sd = self.cfg["showdown"]
        effects = apply_effects(opt.get("effects") or [], self.state, self.port, self.cfg)
        ending, detail = opt.get("ending") or "", ""
        for alt in opt.get("ending_if") or []:
            if check(alt.get("if"), self.state, self.port)[0]:
                ending = alt["ending"]
                break
        if opt.get("fight"):
            side, other = opt["fight"], opt.get("against") or ""
            mine, why_mine = self.side_score(side)
            theirs, why_theirs = self.side_score(other)
            mine += int(sd.get("player_weight") or 2)
            why_mine.append(f"+{int(sd.get('player_weight') or 2)} you stood with them")
            won = mine >= theirs
            ending = opt.get("win") if won else opt.get("lose")
            loc = sd.get("location") or ""
            winner, loser = (side, other) if won else (other, side)
            for place in [loc] + list(sd.get("prize") or []):
                if place:
                    self.port.set_turf(winner, place, 8.0)
                    self.port.set_turf(loser, place, 0.0)
            detail = (f"{pretty(side)} {mine} vs {pretty(other)} {theirs}: "
                      + ("; ".join(why_mine[:4])) + (" — against: " + "; ".join(why_theirs[:3]) if why_theirs else ""))
            effects.append(f"{pretty(winner)} hold {pretty(loc)}")
            self.state["showdown"]["fight"] = {"side": side, "against": other, "mine": mine, "theirs": theirs, "won": won}
        self.state["showdown"].update(status="done", choice=opt["id"])
        text = opt.get("log") or opt.get("label") or "You made your choice."
        self.log(sim_time, text + (f" ({detail})" if detail else ""), effects, kind="showdown")
        self.end(sim_time, ending or self.cfg.get("fail_ending") or "broke", reason=detail)
        return {"ok": True, "text": text, "effects": effects, "ending": self.state["ending"]}

    # ----- 结局 -----

    def end(self, sim_time: float, ending_id: str, reason: str = "") -> None:
        if self.state.get("ending"):
            return
        spec = next((e for e in self.cfg.get("endings") or [] if e["id"] == ending_id), None) or {
            "id": ending_id, "title": pretty(ending_id), "text": ""}
        ctx = {"ending": spec["id"]}
        epilogue = [ep["text"] for ep in spec.get("epilogue") or [] if check(ep.get("if"), self.state, self.port, ctx)[0]]
        for ep in self.cfg.get("epilogue") or []:
            if check(ep.get("if"), self.state, self.port, ctx)[0]:
                epilogue.append(ep["text"])
        self.state["ending"] = {"id": spec["id"], "title": spec.get("title") or pretty(spec["id"]),
                                "text": spec.get("text") or "", "reason": reason, "epilogue": epilogue,
                                "clock": _clock(sim_time), "cash": self.port.cash(self.port.player)}
        if self.holds_time():
            self.state["showdown"]["status"] = "done"
        self.state["pending"] = []
        self.log(sim_time, f"Ending: {self.state['ending']['title']}.", kind="ending")

    # ----- 给玩家看 -----

    def view(self, sim_time: float) -> Dict[str, Any]:
        cfg, st, port = self.cfg, self.state, self.port
        me = port.player
        day, hour = day_hour(sim_time)
        days = int(cfg.get("days") or 3)
        ate = bool(st["ate"].get(str(day)))
        beds = self.beds(sim_time)
        bed_ok = [b for b in beds if b["ok"]]
        food = cfg.get("food_hint") or "Buy a bowl for $1 at a stall, then eat it from your bag."
        needs = [
            {"label": "Eat today", "done": ate, "hint": "Fed for today." if ate else food,
             "urgent": not ate and hour >= float((cfg.get("hunger") or {}).get("warn_hour") or 13)},
            {"label": "A bed tonight", "done": bool(bed_ok),
             "hint": ("Sleep at " + " or ".join(pretty(b["location"]) for b in bed_ok) + " after midnight.") if bed_ok
             else (cfg.get("sleep") or {}).get("hint") or "Nowhere to sleep yet.",
             "urgent": not bed_ok and (hour >= 20 or hour < 6)},
        ]
        paths = []
        members = set(port.memberships())
        for p in cfg.get("paths") or []:
            status = ""
            f = p.get("faction")
            if f and f in members:
                status = "You're in."
            elif f and port.open_trial(f):
                status = "Trial: " + port.open_trial(f)
            elif f:
                status = f"Standing {port.standing(f):+.1f} (they want {port.join_threshold(f):+.0f})"
            if p.get("watch"):
                status = " · ".join(f"{pretty(w)} {port.standing(w):+.1f}" for w in p["watch"])
            paths.append({"id": p["id"], "title": p.get("title") or p["id"], "how": p.get("how") or "",
                          "pleases": [pretty(x) for x in p.get("pleases") or []],
                          "angers": [pretty(x) for x in p.get("angers") or []], "status": status})
        debts = []
        for spec in cfg.get("debts") or []:
            d = st["debts"].get(spec["id"]) or {"owed": spec["amount"], "status": "open"}
            debts.append({"id": spec["id"], "label": spec.get("label") or spec["id"], "owed": d.get("owed"),
                          "due": clock_of(spec["due"]), "status": d.get("status"), "paid_by_you": d.get("by_player", 0)})
        threads = []
        for t in cfg.get("threads") or []:
            latest = next((e["text"] for e in reversed(st["log"]) if t["id"] in (e.get("thread") or "")), "")
            threads.append({"id": t["id"], "title": t.get("title") or t["id"], "stakes": t.get("stakes") or "",
                            "latest": latest})
        choice = None
        if st["pending"] and not st.get("ending"):
            sid = st["pending"][0]
            sc = self.scene(sid) or {}
            opts = []
            for o in sc.get("options") or []:
                ok, why = check(o.get("requires"), st, port, {"hour": hour})
                opts.append({"id": o["id"], "label": o.get("label") or o["id"], "available": ok, "reason": why,
                             "hint": o.get("hint") or ""})
            s = st["scenes"].get(sid) or {}
            prompt = sc.get("prompt") or ""
            if s.get("late") and sc.get("late_prompt"):
                prompt = sc["late_prompt"]
            choice = {"scene": sid, "title": sc.get("title") or pretty(sid), "who": sc.get("who") or "",
                      "prompt": prompt, "options": opts, "showdown": sc is cfg.get("showdown"),
                      "odds": self._odds() if sc is cfg.get("showdown") else []}
        return {
            "active": True, "title": cfg.get("title") or "", "day": day, "days": days,
            "clock": _clock(sim_time), "hour": round(hour, 2), "cash": port.cash(me), "hp": port.hp(me),
            "needs": needs, "beds": beds, "paths": paths, "actions": self.actions_here(sim_time),
            "debts": debts, "threads": threads, "choice": choice, "held": self.holds_time(),
            "log": list(reversed(st["log"][-14:])), "ending": st.get("ending"),
            "showdown_at": clock_of((cfg.get("showdown") or {}).get("at") or {"day": days, "hour": 21}),
            "flags": list(st["flags"]),
            "world": cfg.get("world") or "",
        }

    def _odds(self) -> List[str]:
        sides = list(((self.cfg.get("showdown") or {}).get("sides") or {}).keys())
        out = []
        for s in sides:
            score, why = self.side_score(s)
            out.append(f"{pretty(s)}: {score}" + (f" ({'; '.join(why[:3])})" if why else ""))
        return out


# ---------------------------------------------------------------------------
# 图里的存取 + 给服务器 / GameLoop 用的入口
# ---------------------------------------------------------------------------

def load(world) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    rows = world.run_query("MATCH (a:Arc {name: $n}) RETURN a.config AS c, a.state AS s LIMIT 1", n=ARC_NODE) or []
    if not rows or not rows[0].get("c"):
        return None, {}
    try:
        cfg = json.loads(rows[0]["c"])
        state = json.loads(rows[0].get("s") or "{}") or {}
    except (TypeError, ValueError):
        return None, {}
    return cfg, state


def save(world, state: Dict[str, Any]) -> None:
    world.run_query("MATCH (a:Arc {name: $n}) SET a.state = $s", n=ARC_NODE, s=json.dumps(state, ensure_ascii=False))


def install(world, cfg: Dict[str, Any]) -> None:
    """建世界时写进图（director.builder 调用）。"""
    world.run_query("MERGE (a:Arc {name: $n}) SET a.config = $c, a.state = '{}'",
                    n=ARC_NODE, c=json.dumps(cfg, ensure_ascii=False))


def _player_name(world, cfg: Dict[str, Any]) -> str:
    if cfg.get("player"):
        return str(cfg["player"])
    rows = world.run_query(
        "MATCH (p:Person) WHERE coalesce(p.is_player, false) OR p.role = 'player' RETURN p.name AS n LIMIT 1") or []
    return str(rows[0]["n"]) if rows else ""


def _run(world, loop=None, memory=None) -> Optional[Run]:
    cfg, state = load(world)
    if cfg is None:
        return None
    return Run(cfg, state, GraphPort(world, _player_name(world, cfg), loop, memory))


def _loop():
    try:
        from world_simulator import get_world_simulator

        return get_world_simulator()._game_loop  # noqa: SLF001
    except Exception:  # noqa: BLE001
        return None


def view(world, sim_time: float) -> Optional[Dict[str, Any]]:
    with _lock:
        run = _run(world)
        return None if run is None else run.view(sim_time)


def choose(world, scene: str, option: str, sim_time: float, memory=None) -> Dict[str, Any]:
    with _lock:
        run = _run(world, _loop(), memory)
        if run is None:
            return {"ok": False, "error": "This world has no story run"}
        res = run.choose(scene, option, sim_time)
        save(world, run.state)
        return res


def act(world, action_id: str, sim_time: float, memory=None) -> Dict[str, Any]:
    with _lock:
        run = _run(world, _loop(), memory)
        if run is None:
            return {"ok": False, "error": "This world has no story run"}
        res = run.act(action_id, sim_time)
        save(world, run.state)
        return res


def before_player_action(world, capability: Optional[str], params: Dict[str, str]) -> str:
    """动作执行前记下物品种类（吃掉之后物品就没了）。"""
    item = params.get("i") or ""
    if not item or capability not in ("consume", "give"):
        return ""
    rows = world.run_query("MATCH (i:Item {name: $n}) RETURN toLower(coalesce(i.item_kind, '')) AS k", n=item) or []
    return str(rows[0]["k"]) if rows else ""


def on_player_action(world, sim_time: float, action: str, capability: Optional[str], args: List[str],
                     item_kind: str = "", notes: Optional[List[str]] = None, memory=None) -> List[str]:
    with _lock:
        run = _run(world, _loop(), memory)
        if run is None or run.state.get("ending") or not args or args[0] != run.port.player:
            return []
        out = run.on_player_action(sim_time, action, capability or "", args, item_kind, notes)
        save(world, run.state)
        return out


class StreetArc:
    """GameLoop 钩子：每拍推进一局；对决时停住时间；对话里遇到场景 NPC 就弹出选择。"""

    def on_tick(self, loop: "GameLoop") -> None:
        with _lock:
            run = _run(loop.world, loop)
            if run is None:
                return
            news = run.tick(loop.sim_time)
            save(loop.world, run.state)
        for text in news:
            loop._record_announcements({"events": [{"type": "announce", "text": text}]})

    def holds_time(self, loop: "GameLoop") -> bool:
        try:
            cfg, state = load(loop.world)
        except Exception:  # noqa: BLE001
            return False
        return bool(cfg) and (state.get("showdown") or {}).get("status") == "held" and not state.get("ending")

    def on_conversation(self, loop: "GameLoop", a: str, b: str) -> None:
        with _lock:
            run = _run(loop.world, loop)
            if run is None:
                return
            run.on_conversation(a, b)
            save(loop.world, run.state)
