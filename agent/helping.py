"""一件事帮了谁、碍了谁：没有它，他想办的事会难多少（planner/owing.py）。不管有没有人开口，也不看做的是什么。

从改变的东西出发：
    pre = look(world, "Kai")             做之前东西什么样
    ...                                  Kai 做了一件事
    for h in done(world, pre, "Kai", ..) 1. 改了什么 → 谁的事提到它（affected：一条查询反过来找，不管人在哪）
                                         2. 他知不知道是 Kai 做的：在场看见的，或者就是他托 Kai 办的；不知道的
                                         （known=False）量好了先挂着，问到是谁再入账（deeds.py）
        weigh(world, h, now)             3. 更容易了多少（> 0）还是更难了多少（< 0），尺度同 conflicts.harm
帮了的 thank 记进双方档案的 helped；碍了的交给游戏循环当一次冲突：记账、想补救、还清、迟到时说得出原因（conflicts.py）。

不算帮忙（credit）：收了钱、拿东西换的（两清）；分内的事；还他自己的东西；还欠着他的；把自己刚改过的又改回去（锁上再打开）。
不算碍事（blame）：用的是自己的东西；正是在替他办的；采了一份、用了一点（数目少了，东西还在）；差那么几步（LEAST）。
要紧的是「本来办不成，现在办得成了」和「本来要误期，现在赶得上了」，反过来也一样。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set, Tuple

if TYPE_CHECKING:
    from compiler import Snapshot
    from owing import Event

Goals = List[Dict[str, Any]]
LEAST = 0.05  # 碍的事比这小（几步路）就不提了


@dataclass
class Before:
    items: "Snapshot"
    jobs: List[Dict[str, Any]]  # 做事的人清单上替别人办的
    mine: Set[str]              # 本来就是他的东西


@dataclass
class Effect:
    by: str
    to: str
    event: "Event"
    goals: Goals
    given: List[str] = field(default_factory=list)  # 到了他手上的
    named: str = ""                                 # 动的是哪样东西
    credit: bool = True                             # 要是帮了，算不算数
    blame: bool = True                              # 要是碍了，算不算数
    known: bool = True                              # 他知不知道是 by 做的
    deed: str = ""                                  # 不知道的：哪件事（deeds.py）


def _items(world: Any) -> "Snapshot":
    from compiler import Snapshot

    snap = Snapshot()
    for r in world.run_query(
            "MATCH (i:Item) RETURN i.name AS n, properties(i) AS p, head([(l:Location)<-[:LOCATED_AT]-(i) | l.name]) AS l, "
            "head([(h:Person)-[:HAS_ITEM]->(i) | h.name]) AS h, [(b:Item)-[:CONTAINS]->(i) | b.name] AS b, "
            "[(o:Person)-[:OWNS]->(i) | o.name] AS o") or []:
        n = str(r["n"])
        snap.objects[n] = ("Item", dict(r["p"] or {}))
        if r.get("l"):
            snap.location[n] = r["l"]
        if r.get("h"):
            snap.holder[n] = r["h"]
        for box in r.get("b") or []:
            snap.edges.setdefault("CONTAINS", set()).add((box, n))
        for who in r.get("o") or []:  # 捡起来就归他了：没这件事的话，还是没主的
            snap.edges.setdefault("OWNS", set()).add((who, n))
    return snap


def look(world: Any, by: str) -> Before:
    import todos

    items = _items(world)
    return Before(items, [t for t in todos.load(world, by) if t.get("for") and t["for"] != by], _owned(items, by))


def _owned(items: "Snapshot", who: str) -> Set[str]:
    return {n for p, n in items.edges.get("OWNS", ()) if p == who}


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


def in_sight(n: str, args: Iterable[str], here: str, was: "Snapshot", now: "Snapshot") -> bool:
    """在场（here）的人看得见 n 变了：别处跟着变的看不见。"""
    return n in args or here in (now.location.get(n), was.location.get(n))


def main_thing(e: "Event", args: Iterable[str]) -> str:
    """这件事说的是哪样东西：先看拿走 / 用掉了的，再看点名的。"""
    from conflicts import took

    things = sorted({_thing(k) for k in e.changes})
    return next((n for n in things if took(e, n)), None) or next((n for n in things if n in set(args)), things[0])


def words_of(world: Any, e: "Event") -> List[str]:
    """问起什么的时候会想到这件事：东西的名字和种类。"""
    things = {_thing(k) for k in e.changes}
    kinds = {str(old if new is None else new) for k, (old, new) in e.changes.items()
             if k[0] == "prop" and k[2] in ("item_kind", "archetype")}
    for r in world.run_query("MATCH (i:Item) WHERE i.name IN $ns RETURN i.item_kind AS k, i.archetype AS a", ns=sorted(things)) or []:
        kinds |= {str(v) for v in (r.get("k"), r.get("a")) if v}
    return sorted(things | kinds)


def done(world: Any, pre: Before, by: str, args: Set[str], doing: Dict[str, Tuple[Dict[str, Any], Any]], *,
         present: Iterable[str], here: str, action: str = "", undone: Any = None,
         owes: Iterable[str] = ()) -> Tuple[Optional["Event"], List[Effect], Optional["Event"]]:
    """by 做完了：(改了什么, 帮到了谁、碍了谁——待量, 其中别人会问起的——数目少了一点的不算；没有是 None)。doing：别的人 -> (手上的目标, 剩下的计划)；present：其中在场的。
    args：动作点名的东西；undone(e)：他把自己刚改过的又改回去的那几条状态；owes：他拿走过这些人要的东西、还没清账。"""
    import contract_types
    from owing import Event, event

    now = _items(world)
    e = event(by, action, pre.items, now)
    if not e.changes:
        return None, [], None
    again = set(undone(e)) if undone else set()

    def number(x: Any) -> bool:
        return isinstance(x, (int, float)) and not isinstance(x, bool)

    fresh = {k: v for k, v in e.changes.items()
             if not (_thing(k) in now.objects and k[0] == "prop" and number(v[0]) and number(v[1]) and v[1] < v[0])
             and not (_thing(k) in pre.mine and (_thing(k) not in now.objects or now.holder.get(_thing(k)) == by))}
    things = {n: (now.objects.get(n) or pre.items.objects[n])[1] for n in map(_thing, fresh)}
    out: List[Effect] = []
    present = set(present)
    for to in affected(world, [w for n in sorted(things) for w in _words(n, things[n])], doing) if fresh else []:
        saw = {n for n in things if to in present and (
            now.holder.get(n) == to or in_sight(n, args, here, pre.items, now))}
        job = _asked(world, by, to, pre.jobs, things)
        known = bool(job or saw)
        # 不知情的人：刚造出来、采出来的，他还不知道有，谈不上帮了他还是碍了他
        names = set(things) if job else saw or {n for n in things if n in pre.items.objects}
        if not names:
            continue
        mine = {k: v for k, v in fresh.items() if _thing(k) in names}
        his = _owned(pre.items, to)
        credit = not (to in owes or set(mine) <= again or names <= his
                      or (job and _paid(world, job)) or contract_types.own_duty(world, by, to))
        blame = not job and not names <= pre.mine
        goals = _goals(world, to, doing[to][0]) if credit or blame else []
        if goals:
            out.append(Effect(by, to, Event(by, action, mine), goals,
                              [n for n in sorted(names) if now.holder.get(n) == to], sorted(names)[0], credit, blame, known))
    return e, out, Event(by, action, fresh) if fresh else None


def weigh(world: Any, h: Effect, now: float) -> Tuple[float, Dict[str, Any]]:
    """(更容易了多少（> 0）/ 更难了多少（< 0），影响到的是哪件事)。1 = 本来办不成的办成了 / 本来要失约的赶上了，-1 反过来。
    影响到几件的，算最大的那件。不算数的那一头是 0。要规划，别在主线程里调。"""
    import bearing
    from conflicts import _late, _own_want, before_after, due_of, wants

    before, after, over = before_after(world, h.to, h.event)
    best: Tuple[float, Dict[str, Any]] = (0.0, {})
    for goal in h.goals:
        want = _own_want(world, h.to, goal, h.given[0]) if h.given else wants(world, h.to, goal)
        if not want:
            continue
        was, then = bearing.plan_of(before, h.to, want, over), bearing.plan_of(after, h.to, want, over)
        if was is None or then is None:
            got = float((was is None) - (then is None))
        else:
            due, _ = due_of(world, h.to, goal)
            got = max((len(was) - len(then)) / bearing.BLOCKED,
                      _late(world, h.to, was, due, now) - _late(world, h.to, then, due, now), key=abs)
        got = max(-1.0, min(1.0, got))
        if (h.credit if got > 0 else h.blame and got <= -LEAST) and abs(got) > abs(best[0]):
            best = (got, goal)
    return best


def thank(world: Any, h: Effect, amount: float, now: float) -> None:
    """帮了：双方各记一笔。"""
    import dossier

    what = (f"gave {{}} the {h.given[0]}" if h.given else f"saw to the {h.named} for {{}}")
    dossier.record(world, h.to, h.by, "helped", "to_me", text=f"{h.by} {what.format('me')} when I needed it", amount=amount, at=now)
    dossier.record(world, h.by, h.to, "helped", "by_me", text=f"I {what.format(h.to)} when they needed it", amount=amount, at=now)


def put_right(e: "Event", thing: str) -> List[Dict[str, Any]]:
    """把 thing 改回原来的样子（条件）；是拿走了、用掉了的就是 []。"""
    from conflicts import took

    if took(e, thing):
        return []
    return [{"op": "prop_eq", "entity": thing, "label": "Item", "prop": k[2], "value": old}
            for k, (old, _) in sorted(e.changes.items(), key=str) if k[0] == "prop" and k[1] == thing and isinstance(old, (bool, str))]


def how(e: "Event", thing: str) -> str:
    """thing 现在成了什么样，一句话："Chest is locked now"。"""
    said = [f"is {k[2].replace('_', ' ')} now" if new is True else f"is no longer {k[2].replace('_', ' ')}" if new is False or new is None
            else f"has {k[2].replace('_', ' ')} {new} now"
            for k, (_, new) in sorted(e.changes.items(), key=str) if k[0] == "prop" and k[1] == thing]
    return f"{thing} {' and '.join(said) or 'is not the way it was'}"
