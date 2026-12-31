"""
碰见：她路过一个地方，撞见了自己正在找的东西或人（不用专门去找，被动遇到）。

  wanted   她在找什么：卡着的打算缺的东西 / 要找的人、待办里答应给人弄的东西（手上已经有了的话，收东西的人也算）、
           委托板上别人出钱求的东西（还没人接的，或她自己接下的）
  here     这个地方眼下有什么：地上的东西（item_kind / archetype）、在场的人
  meet     两边一对：撞见了哪几件（每件带着要办的目标、为什么、来源）

game_loop 每次看一眼周围（走到了 / 定时扫描）就对一次：自己的打算和待办，做得成就当场接手（原来手上的事记成打算）；
委托板上的，算过账划算就叫她想一想要不要接（不替她做主）。

内容无关：东西用种类对，人用名字对；能不能做、做了得失多少都交给规划器和账本（planner/ledger.py）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

OWN = ("todo", "intent")  # 自己的事：碰见了做得成就接手
BOARD = "board"           # 别人的委托：叫她想一想


@dataclass
class Want:
    source: str                     # intent | todo | board
    goal: Dict[str, Any]            # 碰见了就去办的目标
    why: str                        # 说给她听的：为什么在找
    kind: str = ""                  # 找的是这类东西
    person: str = ""                # 找的是这个人（或点名的那一样东西）
    reward: int = 0                 # 委托板：他现在付得出的酬劳


@dataclass
class Hit:
    want: Want
    thing: str                      # 撞见的那样东西 / 那个人
    kinds: Tuple[str, ...] = field(default_factory=tuple)

    def key(self) -> str:
        g = self.want.goal
        args = ",".join(str(a) for a in g.get("args") or [])
        return f"{self.want.source}|{g.get('goal')}|{g.get('target_entity') or ''}|{args}|{self.thing}".lower()

    def text(self) -> str:
        w = self.want
        if w.person:
            return f"Ran into {self.thing}: {w.why}"
        return f"Found {self.thing} here: {w.why}"


def here(world: Any, me: str, loc: Optional[str]) -> Tuple[Dict[str, Tuple[str, ...]], List[str]]:
    """loc 眼下地上的东西 {名字: (种类, 原型)} 和在场的人（不含自己）。"""
    if not loc:
        return {}, []
    rows = world.run_query(
        """
        MATCH (i:Item)-[:LOCATED_AT]->(:Location {name: $loc})
        RETURN i.name AS item, toLower(coalesce(i.item_kind, '')) AS kind,
               toLower(coalesce(i.archetype, '')) AS arch, null AS person
        UNION ALL
        MATCH (p:Person)-[:LOCATED_AT]->(:Location {name: $loc}) WHERE coalesce(p.invisible, false) = false
        RETURN null AS item, null AS kind, null AS arch, p.name AS person
        """,
        loc=loc,
    ) or []
    items: Dict[str, Tuple[str, ...]] = {}
    people: List[str] = []
    for r in rows:
        if r.get("item"):
            items[r["item"]] = tuple(k for k in (r.get("kind"), r.get("arch")) if k)
        elif r.get("person") and r["person"] != me and r["person"] not in people:
            people.append(r["person"])
    return items, people


def _intent_wants(world: Any, me: str) -> List[Want]:
    import intents

    out: List[Want] = []
    for it in intents.load(world, me):
        goal = dict(it["goal_data"], source="intent")
        why = f"you wanted to {intents.text(it)}"
        for k in intents.wants(world, it):
            out.append(Want("intent", goal, why, kind=k))
        to = str(it["goal_data"].get("target_entity") or "")
        if to and not to.startswith("kind:"):
            out.append(Want("intent", goal, why, person=to))
    return out


def _todo_wants(world: Any, me: str) -> List[Want]:
    import todos

    out: List[Want] = []
    for t in todos.load(world, me):
        if not todos.is_deliver(t) or not todos.doable_now(t) or not t.get("kind"):
            continue
        goal = dict(todos.goal_of(t), source="todo", todo_key=todos.key(t), reason=f"I said I'd {todos.text(t)}")
        why = f"you promised to {todos.text(t)}"
        kind = str(t["kind"]).lower()
        out.append(Want("todo", goal, why, kind=kind))
        if t.get("for") and todos._held(world, me, kind) > 0:
            out.append(Want("todo", goal, f"you have the {kind} you promised them", person=str(t["for"])))
    return out


def _board_wants(world: Any, me: str) -> List[Want]:
    import money
    from job_board import open_requests

    out: List[Want] = []
    for r in open_requests(world, exclude=me):
        if r.get("taker") not in ("", None, me) or not r.get("kind"):
            continue
        promised = int(r.get("reward") or 0)
        pay = min(promised, money.have(world, r["poster"]))
        kind = str(r["kind"]).lower()
        if pay <= 0:
            import free_help

            free = "" if promised else free_help.board(world, me, r)
            if free:
                because = f"{r['poster']} needs {kind} and can't pay, but {free_help.WHY[free]}"
                out.append(Want(BOARD, {"goal": "Fulfil request", "target_entity": r["poster"], "args": [f"kind:{kind}"],
                                        "source": "board", "free": free, "reason": because}, because, kind=kind))
            continue
        goal = {"goal": "Fulfil request", "target_entity": r["poster"], "args": [f"kind:{kind}"],
                "reward": pay, "source": "board", "reason": f"{r['poster']} pays {pay} cash for {kind}"}
        out.append(Want(BOARD, goal, f"{r['poster']} pays {pay} cash for {kind} on the board", kind=kind, reward=pay))
    return out


def wanted(world: Any, me: str, *, board: bool = True) -> List[Want]:
    """她在找的（先自己的待办，再打算，最后委托板）。查不了的那一类就跳过。"""
    out: List[Want] = []
    for part in (_todo_wants, _intent_wants) + ((_board_wants,) if board else ()):
        try:
            out += part(world, me)
        except Exception:  # noqa: BLE001
            continue
    return out


def meet(wants: List[Want], items: Dict[str, Tuple[str, ...]], people: List[str]) -> List[Hit]:
    """对上的：每个目标只算一次（先对上的那样东西）。"""
    out: List[Hit] = []
    done = set()
    for w in wants:
        gk = (w.source, str(w.goal.get("goal")), str(w.goal.get("target_entity") or ""),
              ",".join(str(a) for a in w.goal.get("args") or []))
        if gk in done:
            continue
        hit = None
        if w.person and (w.person in people or w.person in items):  # 点名要的人 / 那一样东西
            hit = Hit(w, w.person)
        elif w.kind:
            name = next((n for n in sorted(items) if w.kind in items[n]), None)
            if name:
                hit = Hit(w, name, items[name])
        if hit is not None:
            done.add(gk)
            out.append(hit)
    return out
