"""谁帮了谁多大的忙：没有刚才那件事，他想办的事会难多少（planner/owing.py）。不管有没有人开口，也不看做的是什么。

    pre = look(world, "Kai", others, items)      做之前：东西什么样、在场的人各想办什么
    ...                                          Kai 做了一件事
    for one in done(world, pre, "Kai", ...):     做之后：改了什么、可能帮到谁
        measure(world, one, now)                 帮了多少（0–1，尺度同 conflicts.harm），记进双方档案的 helped

不算帮忙的：收了钱、拿东西换的（两清）；分内的事；还他自己的东西；拿走了他要的、还欠着的（那是 conflicts 的账）；
把自己刚改过的又改回去（锁上再打开）。不在场的不知道是谁做的，不记。
要紧的是「本来办不成，现在办得成了」和「本来要误期，现在赶得上了」；省几步路只有一点点。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set, Tuple

if TYPE_CHECKING:
    from compiler import Snapshot
    from owing import Event, Key

Goals = List[Dict[str, Any]]


@dataclass
class Before:
    items: "Snapshot"
    wants: Dict[str, Goals]          # 在场的人 -> 他想办的事
    minds: Dict[str, str]            # 在场的人 -> 他的目标、计划、缺口写成的一段字（粗筛：提到这样东西没有）
    jobs: List[Dict[str, Any]]       # 做事的人清单上替别人办的


@dataclass
class Help:
    by: str
    to: str
    event: "Event"
    goals: Goals
    given: List[str] = field(default_factory=list)  # 到了他手上的
    named: str = ""                                 # 动的是哪样东西


def _items(world: Any) -> "Snapshot":
    from compiler import Snapshot

    snap = Snapshot()
    for r in world.run_query(
            "MATCH (i:Item) RETURN i.name AS n, properties(i) AS p, head([(l:Location)<-[:LOCATED_AT]-(i) | l.name]) AS l, "
            "head([(h:Person)-[:HAS_ITEM]->(i) | h.name]) AS h, [(b:Item)-[:CONTAINS]->(i) | b.name] AS b") or []:
        n = str(r["n"])
        snap.objects[n] = ("Item", dict(r["p"] or {}))
        if r.get("l"):
            snap.location[n] = r["l"]
        if r.get("h"):
            snap.holder[n] = r["h"]
        for box in r.get("b") or []:
            snap.edges.setdefault("CONTAINS", set()).add((box, n))
    return snap


def look(world: Any, by: str, others: Dict[str, Tuple[Dict[str, Any], Any]]) -> Before:
    """others：在场的人 -> (他手上的目标, 剩下的计划)。"""
    import todos

    wants: Dict[str, Goals] = {}
    minds: Dict[str, str] = {}
    for who, (goal, plan) in others.items():
        mine = [t for t in todos.load(world, who) if not t.get("done") and not t.get("aside")]
        goals = ([dict(goal)] if goal else []) + [todos.goal_of(t) for t in mine if t.get("goal")]
        wants[who] = [g for i, g in enumerate(goals) if todos.goal_key(g) not in {todos.goal_key(x) for x in goals[:i]}]
        minds[who] = json.dumps([goal, plan, mine], ensure_ascii=False, default=str).lower()
    return Before(_items(world), wants, minds, [t for t in todos.load(world, by) if t.get("for") and t["for"] != by])


def _paid(world: Any, job: Dict[str, Any]) -> bool:
    import deals

    return int(job.get("pay") or 0) > 0 or bool(
        job.get("deal") and deals.in_return(world, str(job["deal"]), str(job.get("owed_by") or ""), str(job["for"])))


def _hired(world: Any, by: str, to: str, jobs: List[Dict[str, Any]], names: Iterable[str]) -> bool:
    """这些东西正是 by 收了 to 的钱（或者拿东西换的）在办的。"""
    import refer
    import todos
    from conflicts import wants

    for job in jobs:
        if job["for"] != to:
            continue
        about = [str(c.get("item") or c.get("entity") or "") for c in wants(world, by, todos.goal_of(job))]
        if any(refer.same(world, a, n) for a in about for n in names) and _paid(world, dict(job, owed_by=by)):
            return True
    return False


def done(world: Any, pre: Before, by: str, args: Set[str], *, here: str, action: str = "", undone: Any = (),
         owes: Iterable[str] = ()) -> Tuple[Optional["Event"], List[Help]]:
    """by 做完了：(改了什么, 可能帮到谁)。args：动作点名的东西；undone：他把自己刚改过的又改回去的那几条状态；
    owes：他拿走过这些人要的东西、还没清账。"""
    import contract_types
    from owing import Event, event

    now = _items(world)
    e = event(by, action, pre.items, now)
    if not e.changes:
        return None, []
    out: List[Help] = []
    fresh = {k: v for k, v in e.changes.items() if k not in set(undone(e) if callable(undone) else undone)}
    for to, goals in pre.wants.items():
        if to in owes or not goals:
            continue
        mine: Dict[Any, Any] = {}
        for k, v in fresh.items():
            n = k[3] if k[0] == "edge" else k[1]
            if n not in now.objects or now.holder.get(n) == by:
                continue  # 用掉了、归了自己：帮不了别人（碍了别人的事归 conflicts）
            if n not in args and now.holder.get(n) != to and now.location.get(n) != here:
                continue  # 别处跟着变的，在场的人也看不见
            kinds = {str(now.objects[n][1].get(x) or "").lower() for x in ("item_kind", "archetype")} - {""}
            if n.lower() not in pre.minds[to] and not any(x in pre.minds[to] for x in kinds):
                continue
            mine[k] = v
        names = {k[3] if k[0] == "edge" else k[1] for k in mine}
        names -= {str(r["n"]) for r in world.run_query(
            "MATCH (:Person {name: $p})-[:OWNS]->(i:Item) WHERE i.name IN $ns RETURN i.name AS n", p=to, ns=sorted(names)) or []} \
            if names else set()
        mine = {k: v for k, v in mine.items() if (k[3] if k[0] == "edge" else k[1]) in names}
        if not mine or contract_types.own_duty(world, by, to) or _hired(world, by, to, pre.jobs, names):
            continue
        out.append(Help(by, to, Event(by, action, mine), goals,
                        [n for n in sorted(names) if now.holder.get(n) == to], sorted(names)[0]))
    return e, out


def measure(world: Any, h: Help, now: float) -> float:
    """帮了多少：0 = 没用，1 = 本来办不成的办成了 / 本来要失约的赶上了。几件事都帮到的，算最大的那件。要规划，别在主线程里调。"""
    import bearing
    import owing
    from conflicts import _believed, _late, _own_want, due_of, wants

    snap, over = _believed(world, h.to)
    for r in world.run_query("MATCH (i:Item) WHERE i.name IN $ns RETURN i.name AS n, properties(i) AS p",
                             ns=sorted({n for k in h.event.changes for n in k[1:] if k[0] != "prop"} |
                                       {k[1] for k in h.event.changes if k[0] == "prop"})) or []:
        snap.objects.setdefault(str(r["n"]), ("Item", dict(r["p"] or {})))
    after = owing.redo(snap, h.event)
    before = owing.undo(after, h.event)
    best = 0.0
    for goal in h.goals:
        want = _own_want(world, h.to, goal, h.given[0]) if h.given else wants(world, h.to, goal)
        if not want:
            continue
        was, then = bearing.plan_of(before, h.to, want, over), bearing.plan_of(after, h.to, want, over)
        if then is None:
            continue
        saved = ((bearing.BLOCKED if was is None else len(was)) - len(then)) / bearing.BLOCKED
        due, _ = due_of(world, h.to, goal)
        sooner = 0.0 if was is None else _late(world, h.to, was, due, now) - _late(world, h.to, then, due, now)
        best = max(best, 1.0 if was is None else saved, sooner)
    return min(1.0, best)


def note(world: Any, h: Help, now: float) -> float:
    """量一量，双方各记一笔；没帮上什么就不记。"""
    import dossier

    amount = measure(world, h, now)
    if amount <= 0:
        return 0.0
    what = (f"gave {{}} the {h.given[0]}" if h.given else f"saw to the {h.named} for {{}}")
    dossier.record(world, h.to, h.by, "helped", "to_me", text=f"{h.by} {what.format('me')} when I needed it", amount=amount, at=now)
    dossier.record(world, h.by, h.to, "helped", "by_me", text=f"I {what.format(h.to)} when they needed it", amount=amount, at=now)
    return amount
