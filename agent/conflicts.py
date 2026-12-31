"""
计划冲突 — 谁碍了我的事：拿走我要的东西，或者把门锁上、机器关了。谁亏谁多少（harm）记进双方的关系档案
（agent/dossier.py 的 took_needed / set_back）。跟帮忙（helping.py）是同一笔账的两头：一件事改了什么，让他要办的事更难还是更容易。

只看图状态：物品现在在谁手里 / 是否已被用掉；不含具体玩法。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

# 冲突给输家的触发器优先级：高于 INTERRUPT_PRIORITY，会打断 / 促成重新决策
CONFLICT_PRIORITY = 0.85
# 给赢家的：只作为下次决策的背景
RIVAL_PRIORITY = 0.5


def item_names(world: "Neo4jWorld", names: Iterable[str]) -> Set[str]:
    """names 中哪些是图里的 Item。"""
    wanted = sorted({str(n) for n in names if n and not str(n).startswith("kind:")})
    if not wanted:
        return set()
    rows = world.run_query(
        "MATCH (i:Item) WHERE i.name IN $names RETURN i.name AS name", names=wanted
    ) or []
    return {r["name"] for r in rows if r.get("name")}


def item_holder(world: "Neo4jWorld", item: str) -> Optional[str]:
    """物品现在被谁拿着；没人拿 / 物品已不存在都返回 None。"""
    rows = world.run_query(
        "MATCH (h:Person)-[:HAS_ITEM]->(:Item {name: $i}) RETURN h.name AS holder LIMIT 1",
        i=item,
    ) or []
    return rows[0]["holder"] if rows else None


def item_exists(world: "Neo4jWorld", item: str) -> bool:
    return bool(world.run_query("MATCH (i:Item {name: $i}) RETURN 1 AS ok LIMIT 1", i=item))


# ---------- 亏了多少 ----------

def wants(world: "Neo4jWorld", who: str, goal: Dict[str, Any]) -> List[Dict[str, Any]]:
    """他正在办的目标写成条件；写不成的（聊天、打听……）是 []。"""
    import purpose
    from goal_planner import asked_kind
    from todos import wanted_thing

    target = str(goal.get("target_entity") or "")
    if goal.get("conditions"):
        return [{k: who if v == "@self" else v for k, v in c.items()} for c in goal["conditions"]]
    thing = wanted_thing(goal)
    if thing:
        want = {"op": "has_item", "person": who, "item": thing}
        if thing.startswith("kind:"):  # 说的是「再弄一件」
            want["count"] = purpose.had(world, who, {"conditions": [want]})[0] + 1
        return [want]
    if goal.get("goal") == "Go to location" and target:
        return [{"op": "person_at", "person": who, "location": target}]
    if goal.get("goal") == "Fulfil request" and target and asked_kind(goal, world):
        return [{"op": "has_item", "person": target, "item": f"kind:{asked_kind(goal, world)}"}]
    return []


def _own_want(world: "Neo4jWorld", who: str, goal: Dict[str, Any], item: str) -> List[Dict[str, Any]]:
    """拿走 item 的人自己图什么：要的就是这类东西的，是「手上留得住」，不是「再弄一件」。"""
    import purpose
    import refer
    from todos import wanted_thing

    thing = wanted_thing(goal)
    if not thing or not refer.same(world, thing, item):
        return wants(world, who, goal)
    want = {"op": "has_item", "person": who, "item": thing}
    if thing.startswith("kind:"):
        want["count"] = max(1, purpose.had(world, who, {"conditions": [want]})[0])
    return [want]


def amends(world: "Neo4jWorld", culprit: str, loser: str, item: str, want: List[Dict[str, Any]], owed: float,
           goal: Dict[str, Any], *, back: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """亏了 loser 的 culprit 能替他办成什么（条件），把账还上：还原物、赔一件、替他把事办了，哪样省事用哪样；
    只按 culprit 知道的算，不耽误他自己的事（goal），费的事不比亏的多。没办法、不值得是 []。want 为空（当时说不准）只有还原物一条路。
    back：改了状态的（锁上了），还原是改回去。"""
    import bearing

    snap, over = _believed(world, culprit)
    back = back or [{"op": "has_item", "person": loser, "item": item}]
    got = bearing.mend(snap, culprit, loser, want or back, 0, 0, own=_own_want(world, culprit, goal, item),
                       owe=owed * bearing.BLOCKED, also=[back], overrides=over)
    return got.cond if got else []


def _believed(world: "Neo4jWorld", who: str) -> Any:
    """(他以为的世界, 规划时的覆盖：他没学会的动作不算)。"""
    from content import get_content
    from knowledge import filter_snapshot, load_knowledge, load_known_snapshot, unknown_actions

    know = load_knowledge(world, who)
    snap = filter_snapshot(load_known_snapshot(world, who, know), who, know)
    hidden = set() if know.omniscient else unknown_actions(snap.objects[who][1], get_content())
    return snap, ({"exclude_actions": sorted(hidden)} if hidden else None)


def _harder(plan: Optional[List[Any]], was: int) -> float:
    import bearing

    return 1.0 if plan is None else min(1.0, max(0, len(plan) - was) / bearing.BLOCKED)


class Harm(NamedTuple):
    amount: float  # 亏了多少：难了多少（steps）和误了多少（late）里大的那个；0 = 不碍事，1 = 办不成了 / 迟到算失约的地步
    was: int       # 本来要几步
    late: float    # 其中因为误了期限的；有期限、现在办不成了，算全误了
    late_was: float  # 就算没被拿走也要迟的那部分：不怪他


def due_of(world: "Neo4jWorld", who: str, goal: Dict[str, Any]) -> Tuple[Optional[float], str]:
    """who 正在办的这件事最晚什么时候要办完，和约了这个时间的是清单上哪条（key）；自己没约时间、是替别的事补的一步，
    就看那件事的。没有期限是 (None, "")。"""
    import todos
    import when

    items = {todos.key(t): t for t in todos.load(world, who)}
    k, seen = str(goal.get("todo_key") or ""), set()
    while k in items and k not in seen:
        seen.add(k)
        win = when.window(items[k])
        if win:
            return win[1], k
        k = str(items[k].get("parent_todo") or "")
    return None, ""


def _late(world: "Neo4jWorld", who: str, plan: Optional[List[Any]], due: Optional[float], now: float,
          near: Iterable[str] = ()) -> float:
    """现在（now）照这份计划办，误期误到什么地步（规则 lateness）。没有期限、已经办成了、估不出要多久都是 0。"""
    from action_timing import plan_seconds
    from rulebook import ask

    if due is None or not plan:
        return 0.0
    try:
        got = ask(world, "H", f"once(lateness({float(due)}, {now + plan_seconds(world, who, plan, near=near)}, H))", at=now)
        return float(got[0]) if got else 0.0
    except Exception:  # noqa: BLE001  估不出就只比步数
        return 0.0


def take_event(culprit: str, item: str, place: Optional[str]) -> Any:
    """只知道 culprit 从 place 拿走了 item 时，这件事改了什么。"""
    from owing import Event

    return Event(culprit, "take", {("at", item): (place, None), ("held", item): (None, culprit)})


def took(event: Any, item: str) -> bool:
    """这件事是不是把 item 拿走、用掉了（不是只改了它的样子）。"""
    return any(k[0] in ("held", "node") and k[1] == item for k in event.changes)


def before_after(world: "Neo4jWorld", who: str, event: Any) -> Tuple[Any, Any, Any]:
    """(没有这件事的样子, 有了这件事的样子, 规划时的覆盖)：别的都按 who 知道的。帮忙和碍事都从这两个样子比出来。"""
    import owing

    snap, over = _believed(world, who)
    names = {n for k in event.changes for n in (k[2:] if k[0] == "edge" else k[1:2])}
    moved = {k[3] if k[0] == "edge" else k[1] for k in event.changes if k[0] in ("at", "held", "edge")}
    for r in world.run_query("MATCH (i:Item) WHERE i.name IN $ns RETURN i.name AS n, properties(i) AS p", ns=sorted(names)) or []:
        snap.objects.setdefault(str(r["n"]), ("Item", dict(r["p"] or {})))
    for n in moved:  # 他印象里它在哪可能是旧的：按这件事说的
        snap.location.pop(n, None)
        snap.holder.pop(n, None)
        snap.edges["CONTAINS"] = {(a, b) for a, b in snap.edges.get("CONTAINS", ()) if b != n}
    after = owing.redo(snap, event)
    before = owing.undo(after, event)
    for s in (before, after):  # 在他不知道的人手上、不知道的地方：对他来说就是没了
        for n in moved:
            if s.holder.get(n, who) not in s.objects or (n in s.location and s.location[n] not in s.objects):
                for d in (s.objects, s.location, s.holder):
                    d.pop(n, None)
    return before, after, over


def harm(world: "Neo4jWorld", loser: str, event: Any, want: List[Dict[str, Any]], *,
         due: Optional[float] = None, now: float = 0.0) -> Optional[Harm]:
    """这件事（owing.Event）让 loser 想要的（want，见 wants）难了多少、误了多少：0 = 不碍事，1 = 本来办得成、现在办不成了。
    due：这件事的期限（due_of），now：什么时候发生的。步数一样，可来得及变成来不及，也算亏了他。
    没有这件事的样子和现在比，规划器各排一次；只按 loser 知道的算。说不准（目标写不成条件、本来就办不成）是 None。
    要规划，别在主线程里调。"""
    import bearing

    if not want or not event.changes:
        return None
    before, after, over = before_after(world, loser, event)
    was = bearing.plan_of(before, loser, want, over)
    if was is None:
        return None
    then = bearing.plan_of(after, loser, want, over)
    late_was = _late(world, loser, was, due, now, near=sorted({str(k[1]) for k in event.changes if k[0] != "edge"}))
    late = max(0.0, (1.0 if then is None and due is not None else _late(world, loser, then, due, now)) - late_was)
    return Harm(max(_harder(then, len(was)), late), len(was), late, late_was)


def still_harder(world: "Neo4jWorld", loser: str, item: str, want: List[Dict[str, Any]], was: int, *,
                 due: Optional[float] = None, now: float = 0.0, late_was: float = 0.0,
                 state: bool = False) -> Tuple[float, float]:
    """那件事现在还比本来难多少（尺度同 harm）：东西还回来了、赔了一件同样能用的，又还来得及，就是 0；还晚了、误了期限的那部分还在。
    返回 (还亏多少, 其中误了期限的)。
    item 被拿走他是知道的：还在别人手上，就别当它还在原来的地方（他的印象可能没更新）。
    state：碍事的是它的状态（锁上了）：按它现在的样子算。"""
    import bearing

    snap, over = _believed(world, loser)
    if state and item in snap.objects:
        rows = world.run_query("MATCH (i:Item {name: $i}) RETURN properties(i) AS p", i=item) or []
        snap.objects[item] = ("Item", dict(rows[0]["p"] if rows else {}))
    holder = item_holder(world, item)
    if holder and holder != loser:
        snap.location.pop(item, None)
        snap.holder.pop(item, None)
        if holder in snap.objects and item in snap.objects:
            snap.holder[item] = holder
        else:
            snap.objects.pop(item, None)
    plan = bearing.plan_of(snap, loser, want, over)
    late = max(0.0, (1.0 if plan is None and due is not None else _late(world, loser, plan, due, now)) - late_was)
    return max(_harder(plan, was), late), late
