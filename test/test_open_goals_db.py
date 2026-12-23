"""还没展开的目标在真的 Neo4j 上（测试库，diner 世界）：看情况变没变、先放下的提醒、旧存档搬家、同一段路走过几回。"""

from __future__ import annotations

import json

import pytest

from test_deal_deps import _paths, town  # noqa: F401  (fixture)

FISH = {"goal": "Collect item", "target_entity": "kind:produce", "reason": "supper", "source": "llm"}


def _a_belief(world):
    """Oskar 以为某处有一筐菜：返回 (菜, 地方)。"""
    [r] = world.run_query("MATCH (p:Person {name: 'Oskar'}) MATCH (i:Item {name: 'Produce3'}) MATCH (l:Location) "
                          "WITH p, i, l ORDER BY l.name LIMIT 1 MERGE (p)-[k:KNOWS]->(i) "
                          "SET k.loc = l.name REMOVE k.holder RETURN i.name AS i, l.name AS l")
    return r["i"], r["l"]


def test_the_situation_changes_with_what_she_has_and_believes(town):
    import intents

    place = _a_belief(town)[1]
    before = intents.sign(town, "Oskar", place)
    assert before and before == intents.sign(town, "Oskar", place)
    town.run_query("MATCH (:Person {name: 'Oskar'})-[k:KNOWS]->(:Item {name: 'Produce3'}) DELETE k")
    gone = intents.sign(town, "Oskar", place)
    assert gone and gone != before
    town.run_query("MATCH (p:Person {name: 'Oskar'}) CREATE (p)-[:HAS_ITEM]->(:Item {name: 'Oddment'})")
    assert intents.sign(town, "Oskar", place) not in (before, gone)


def test_set_aside_is_brought_up_when_she_learns_where_it_is(town):
    import intents
    import todos

    town.run_query("MATCH (:Person {name: 'Oskar'})-[k:KNOWS]->(:Item) DELETE k")
    k = intents.ensure(town, "Oskar", FISH, now=0)
    todos.put_aside(town, "Oskar", k, now=1)
    assert intents.reminders(town, "Oskar", None) == []
    town.run_query("MATCH (p:Person {name: 'Oskar'}) MATCH (i:Item {name: 'Produce3'}) "
                   "MERGE (p)-[k:KNOWS]->(i) SET k.loc = '', k.holder = ''")  # 只听说有这东西，不知道在哪：不算
    assert intents.reminders(town, "Oskar", None) == []
    item, _ = _a_belief(town)
    assert [why for _, why in intents.reminders(town, "Oskar", None)] == [f"you now know of {item}"]
    assert intents.reminders(town, "Oskar", None) == []


def test_old_saves_move_to_the_list(town):
    import intents

    old = [{"goal_data": FISH, "missing": "no produce", "since": 3, "mark": "m"}]
    town.run_query("MATCH (p:Person {name: 'Oskar'}) SET p.intents = $v", v=json.dumps(old))
    assert intents.migrate(town) == 1 and intents.migrate(town) == 0
    [it] = [i for i in intents.load(town, "Oskar") if i["goal_data"]["target_entity"] == "kind:produce"]
    assert it["missing"] == "no produce"
    assert town.run_query("MATCH (p:Person) WHERE p.intents IS NOT NULL RETURN p") == []


def test_the_same_leg_twice_goes_by_the_latest(town):
    import deps
    import intents
    import todos

    k = intents.ensure(town, "Oskar", FISH, now=0)
    leg = deps.add_leg(town, "Oskar", k, "Yard", now=1)
    todos.close(town, "Oskar", leg, status="cancelled")
    assert deps.add_leg(town, "Oskar", k, "Yard", now=2) == leg
    assert deps._status(town, "Oskar", {"todo": leg}) == "open"
    deps.end_leg(town, "Oskar", k, "Yard", "s")
    assert deps._status(town, "Oskar", {"todo": leg}) == "done"
    [t] = [t for t in todos.load(town, "Oskar") if todos.is_own(t)]
    assert t["tried"] == [{"place": "Yard", "sign": "s"}] and not t.get("blocked_by")
