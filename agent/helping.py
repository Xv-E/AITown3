"""谁帮了谁多大的忙：没有刚才那件事，他想办的事会难多少（planner/owing.py）。不管有没有人开口，也不看做的是什么。

从改变的东西出发，三步：
    pre = look(world, "Kai")             做之前东西什么样
    ...                                  Kai 做了一件事
    for h in done(world, pre, "Kai", ..) 1. 改了什么 → 谁的事提到它（affected：一条查询反过来找，不管人在哪）
                                         2. 他知不知道是 Kai 做的：在场看见的，或者就是他托 Kai 办的；不知道就不记
        note(world, h, now)              3. 帮了多少（0–1，尺度同 conflicts.harm），记进双方档案的 helped

不算帮忙的：收了钱、拿东西换的（两清）；分内的事；还他自己的东西；拿走了他要的、还欠着的（那是 conflicts 的账）；
把自己刚改过的又改回去（锁上再打开）。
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
    jobs: List[Dict[str, Any]]  # 做事的人清单上替别人办的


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


def look(world: Any, by: str) -> Before:
    import todos

    return Before(_items(world), [t for t in todos.load(world, by) if t.get("for") and t["for"] != by])


def _words(name: str, props: Dict[str, Any]) -> List[str]:
    """清单、目标写成 JSON 之后，提到这样东西是什么样子（粗筛用，宁可多找）。"""
    kinds = {str(props.get(x) or "").lower() for x in ("item_kind", "archetype")} - {""}
    return [name.lower()] + [w for k in sorted(kinds) for w in (f'kind:{k}"', f': "{k}"', f'["{k}"', f', "{k}"')]


def affected(world: Any, words: List[str], doing: Dict[str, Any]) -> List[str]:
    """谁的事提到了它：清单上的（目标、卡在哪），和手上正办的（doing：人 -> 目标和剩下的计划）。"""
    rows = world.run_query("MATCH (c:Contract {status: 'open'}) WHERE c.to <> '' AND "
                           "any(w IN $ws WHERE toLower(c.data) CONTAINS w) RETURN DISTINCT c.to AS p", ws=words) or []
    now = {who for who, x in doing.items() if any(
        w in json.dumps(x, ensure_ascii=False, default=str).lower() for w in words)}
    return sorted((now | {str(r["p"]) for r in rows}) & set(doing))


def _goals(world: Any, who: str, now: Dict[str, Any]) -> Goals:
    import todos

    goals = ([dict(now)] if now else []) + [todos.goal_of(t) for t in todos.load(world, who)
                                            if t.get("goal") and not t.get("done") and not t.get("aside")]
    keys = [todos.goal_key(g) for g in goals]
    return [g for i, g in enumerate(goals) if keys[i] not in keys[:i]]


def _paid(world: Any, job: Dict[str, Any]) -> bool:
    import deals

    return int(job.get("pay") or 0) > 0 or bool(
        job.get("deal") and deals.in_return(world, str(job["deal"]), str(job.get("owed_by") or ""), str(job["for"])))


def _asked(world: Any, by: str, to: str, jobs: List[Dict[str, Any]], names: Iterable[str]) -> Optional[Dict[str, Any]]:
    """这些东西正是 to 托 by 办的那件事：清单上那条；没托过是 None。"""
    import refer
    import todos
    from conflicts import wants

    for job in jobs:
        about = [str(c.get("item") or c.get("entity") or "") for c in wants(world, by, todos.goal_of(job))] \
            if job["for"] == to else []
        if any(refer.same(world, a, n) for a in about for n in names):
            return dict(job, owed_by=by)
    return None


def _thing(k: Any) -> str:
    return k[3] if k[0] == "edge" else k[1]


def done(world: Any, pre: Before, by: str, args: Set[str], doing: Dict[str, Tuple[Dict[str, Any], Any]], *,
         present: Iterable[str], here: str, action: str = "", undone: Any = None,
         owes: Iterable[str] = ()) -> Tuple[Optional["Event"], List[Help]]:
    """by 做完了：(改了什么, 帮到了谁——待量)。doing：别的人 -> (手上的目标, 剩下的计划)；present：其中在场的。
    args：动作点名的东西；undone(e)：他把自己刚改过的又改回去的那几条状态；owes：他拿走过这些人要的东西、还没清账。"""
    import contract_types
    from owing import Event, event

    now = _items(world)
    e = event(by, action, pre.items, now)
    if not e.changes:
        return None, []
    again = set(undone(e)) if undone else set()
    # 用掉了、归了自己的帮不了别人（碍了别人的事归 conflicts）
    fresh = {k: v for k, v in e.changes.items()
             if k not in again and _thing(k) in now.objects and now.holder.get(_thing(k)) != by}
    out: List[Help] = []
    for to in affected(world, [w for n in sorted({_thing(k) for k in fresh}) for w in _words(n, now.objects[n][1])],
                       doing) if fresh else []:
        if to in owes:
            continue
        saw = {n for n in map(_thing, fresh) if to in present and (
            n in args or now.holder.get(n) == to or now.location.get(n) == here)}  # 别处跟着变的，在场的人也看不见
        job = _asked(world, by, to, pre.jobs, {_thing(k) for k in fresh})
        names = {_thing(k) for k in fresh} if job else saw
        if not names or (job and _paid(world, job)) or contract_types.own_duty(world, by, to):
            continue
        names -= {str(r["n"]) for r in world.run_query(
            "MATCH (:Person {name: $p})-[:OWNS]->(i:Item) WHERE i.name IN $ns RETURN i.name AS n", p=to, ns=sorted(names)) or []}
        mine = {k: v for k, v in fresh.items() if _thing(k) in names}
        goals = _goals(world, to, doing[to][0]) if mine else []
        if goals:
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
