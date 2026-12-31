"""
计划冲突 — 谁抢走了我要的东西。谁亏谁多少（harm）记进双方的关系档案（agent/dossier.py 的 took_needed）。

只看图状态：物品现在在谁手里 / 是否已被用掉；不含具体玩法。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set, Tuple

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
           goal: Dict[str, Any]) -> List[Dict[str, Any]]:
    """亏了 loser 的 culprit 能替他办成什么（条件），把账还上：还原物、赔一件、替他把事办了，哪样省事用哪样；
    只按 culprit 知道的算，不耽误他自己的事（goal），费的事不比亏的多。没办法、不值得是 []。want 为空（当时说不准）只有还原物一条路。"""
    import bearing

    snap, over = _believed(world, culprit)
    back = [{"op": "has_item", "person": loser, "item": item}]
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


def harm(world: "Neo4jWorld", loser: str, culprit: str, item: str, want: List[Dict[str, Any]],
         place: Optional[str]) -> Optional[Tuple[float, int]]:
    """culprit 从 place 拿走 item，让 loser 想要的（want，见 wants）难了多少，和本来要几步：0 = 不碍事，1 = 本来办得成、现在办不成了。
    拿东西没被拿走的样子和现在比，规划器各排一次；只按 loser 知道的算。说不准（目标写不成条件、东西已经用掉了、
    本来就办不成）是 None。要规划，别在主线程里调。"""
    import copy

    import bearing

    rows = world.run_query("MATCH (i:Item {name: $i}) RETURN properties(i) AS p", i=item) or []
    if not want or not rows or not place:
        return None
    now, over = _believed(world, loser)
    if place not in now.objects:
        return None
    before, after = copy.deepcopy(now), copy.deepcopy(now)
    for s in (before, after):
        s.location.pop(item, None)
        s.holder.pop(item, None)
        s.objects.pop(item, None)
    before.objects[item] = ("Item", dict(rows[0]["p"]))
    before.location[item] = place
    if culprit in after.objects:
        after.objects[item] = before.objects[item]
        after.holder[item] = culprit
    was = bearing.plan_of(before, loser, want, over)
    if was is None:
        return None
    return _harder(bearing.plan_of(after, loser, want, over), len(was)), len(was)


def still_harder(world: "Neo4jWorld", loser: str, item: str, want: List[Dict[str, Any]], was: int) -> float:
    """那件事现在还比本来难多少（尺度同 harm）：东西还回来了、赔了一件同样能用的，就是 0。
    item 被拿走他是知道的：还在别人手上，就别当它还在原来的地方（他的印象可能没更新）。"""
    import bearing

    now, over = _believed(world, loser)
    holder = item_holder(world, item)
    if holder and holder != loser:
        now.location.pop(item, None)
        now.holder.pop(item, None)
        if holder in now.objects and item in now.objects:
            now.holder[item] = holder
        else:
            now.objects.pop(item, None)
    return _harder(bearing.plan_of(now, loser, want, over), was)
