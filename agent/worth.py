"""一件东西在它主人眼里值多少：同一把钥匙，自己等着用的人要价高，不知道能开什么的人便宜就卖。

只算"多看重"，贵多少由规则定（content/base/rules/trade.pl 的 own_price）：
  relies(who, item)    他自己清单上的事要靠它（卡着的那一步要它，或排好的计划用得到它）
  has_use(who, item)   他知道它有什么用：知道的做法靠它，而他以为那件事还没成；或会做的配方要它
都按他自己知道的算：他不知道的用处，不会算进价钱里。只读。"""

from __future__ import annotations

import re
from typing import Any, List

MAX_TODOS = 3  # 清单上还走得通的事，最多看几件的计划


def facts(world: Any, who: str, item: str) -> List[str]:
    """给规则的事实；没什么特别的就是 []。"""
    from prolog_engine import fact

    if relies(world, who, item):
        return [fact("relies", who, item)]
    return [fact("has_use", who, item)] if has_use(world, who, item) else []


def relies(world: Any, who: str, item: str) -> bool:
    import deps
    import todos

    going = []
    for t in todos.load(world, who):
        gaps = (deps.clue(t) or {}).get("gaps") or []
        if any(_closes(world, g, item) for g in gaps):
            return True
        if not gaps and t.get("goal"):
            going.append(t["goal"])
    return any(_plan_uses(world, who, g, item) for g in going[:MAX_TODOS])


def _closes(world: Any, gap: Any, item: str) -> bool:
    """卡着的这一环要的就是它：缺的是它，或它开得了挡路的那扇门。"""
    import purpose
    import refer
    from world_interactions import list_interactions

    if any(c.get("op") == "has_item" and refer.same(world, str(c.get("item") or ""), item)
           for chain in gap.get("for") or [] for c in chain):
        return True
    if gap.get("kind") != "locked":
        return False
    cond = {"op": "prop_eq", "entity": str(gap.get("what") or "").split(" (")[0], "label": "Item",
            "prop": "locked", "value": False}
    return any(i.tool == item and purpose.brings(world, dict(o, entity=i.target) if o.get("entity") == "@target" else o, cond)
               for i in list_interactions() for o in i.planned_ops if isinstance(o, dict))


def _plan_uses(world: Any, who: str, goal: Any, item: str) -> bool:
    """照他知道的，这件事现在排出来的计划用不用得到它（远处的步骤只在大纲里）。"""
    import goal_planner

    res = goal_planner.plan_for_goal(world, who, goal)
    if not res.success:
        return False
    return any(item in args for _, args in res.plan or []) or any(
        item in re.split(r"\s+", line) for line in res.outline or [])


def has_use(world: Any, who: str, item: str) -> bool:
    import knowledge

    rows = world.run_query("MATCH (i:Item {name: $i}) RETURN toLower(coalesce(i.item_kind, '')) AS k", i=item) or []
    kind = str(rows[0]["k"]) if rows else ""
    if kind and any(kind in [str(n).lower() for n in r["needs"] or []] for r in world.run_query(
            "MATCH (:Person {name: $p})-[:KNOWS]->(r:Recipe) RETURN r.needs AS needs", p=who) or []):
        return True
    ways = world.run_query(
        "MATCH (m:Method)-[c:CHANGES]->(x:Item) WHERE m.tool IN $t AND (exists { (:Person {name: $p})-[:KNOWS]->(m) } "
        "OR exists { (:Person {name: $p})-[:KNOWS]->(:Fact)-[:TELLS]->(m) }) "
        "RETURN x.name AS x, c.prop AS prop, c.value AS value", p=who, t=[item, f"kind:{kind}"]) or []
    if not ways:
        return False
    k = knowledge.load_knowledge(world, who)
    known = knowledge.filter_snapshot(knowledge.load_known_snapshot(world, who, k), who, k).objects
    return any((known.get(w["x"]) or ("", {}))[1].get(w["prop"]) != w["value"] for w in ways)
