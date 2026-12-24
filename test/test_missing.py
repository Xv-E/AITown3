"""做不成时说得出缺哪一条前提（planner/missing.py）：照内容里写的前提倒着推，不分是门、机器还是配料。
前半不连 Neo4j；后半在测试库上跑（lab_star_room 世界）：缺口、线索和"为了哪件事"都用它。"""

from __future__ import annotations

import json

import missing
from compiler import Snapshot
from test_purpose import _goals, _hand, _knows_door, loop, town  # noqa: F401
from test_star_room import bp  # noqa: F401

ADA = "Ada"
OPEN = {"op": "set_prop", "entity": "Door", "label": "Item", "prop": "locked", "value": False}
KEY = ("Item", {"item_kind": "key", "portable": True, "effects_on": json.dumps([{"target": "Door", "ops": [
    OPEN, {"op": "link", "a": "Yard", "a_label": "Location", "b": "Vault", "b_label": "Location",
           "rel": "ADJACENT_TO", "bidirectional": True}]}])})


def _is(entity, prop, value):
    return {"op": "prop_eq", "entity": entity, "label": "Item", "prop": prop, "value": value}


def _machine(name, needs, makes, kind="mill", **props):
    act = {"id": "run", "label": "Run", "requires": needs,
           "effects": [{"op": "set_prop", "entity": name, "label": "Item", "prop": makes, "value": True}]}
    return "Item", {"item_kind": kind, "portable": False, "script": json.dumps({"actions": [act]}), **props}


def _snap(items, held=()):
    s = Snapshot()
    s.objects = {"Yard": ("Location", {}), "Vault": ("Location", {}), ADA: ("Person", {"hp": 10}),
                 "Tess": ("Person", {"hp": 10}), **items}
    s.holder = dict(held)
    s.location = {n: "Yard" for n, (label, _) in s.objects.items() if label != "Location" and n not in s.holder}
    return s


DOOR = {"Door": ("Item", {"item_kind": "door", "portable": False, "locked": True, "connects_to": "Vault",
                          "accepts_from": '["Key"]'})}


def _lacks(snap, goal):
    return [(missing.text(x.cond), [missing.text(a) for a in x.above]) for x in missing.explain(snap, ADA, [goal])]


def test_a_machine_without_power_lacks_power():
    """程序里没有"通电"这个词：内容写了要通电才能用，缺的就是通电。"""
    items = {"Mill": _machine("Mill", [_is("Mill", "powered", True)], "ground", powered=False)}
    assert _lacks(_snap(items), _is("Mill", "ground", True)) == [("Mill powered", [])]
    items["Mill"][1]["powered"] = True
    assert _lacks(_snap(items), _is("Mill", "ground", True)) == []


def test_it_is_traced_back_as_far_as_she_knows_a_way():
    """发电机能给磨坊通电，发电机缺油：缺的是油，为的是通电。"""
    gen = {"id": "start", "label": "Start", "requires": [_is("Gen", "fuelled", True)],
           "effects": [{"op": "set_prop", "entity": "Mill", "label": "Item", "prop": "powered", "value": True}]}
    items = {"Mill": _machine("Mill", [_is("Mill", "powered", True)], "ground", powered=False),
             "Gen": ("Item", {"item_kind": "engine", "portable": False, "fuelled": False,
                              "script": json.dumps({"actions": [gen]})})}
    assert _lacks(_snap(items), _is("Mill", "ground", True)) == [("Gen fuelled", ["Mill powered"])]


def test_behind_a_door_it_is_the_key_only_if_she_knows_of_one():
    there = {"op": "person_at", "person": "@self", "location": "Vault"}
    assert _lacks(_snap(DOOR), there) == [("Door not locked", [])], "no key she knows of: none is named"
    assert _lacks(_snap({**DOOR, "Key": KEY}, {"Key": "Tess"}), there) == [("Key", ["Door not locked"])]
    assert _lacks(_snap({**DOOR, "Key": KEY}), there) == [], "it lies right there"


def test_more_than_one_thing_can_be_missing():
    items = {"Mill": _machine("Mill", [_is("Mill", "powered", True), _is("Mill", "clean", True)], "ground",
                              powered=False, clean=False)}
    assert {t for t, _ in _lacks(_snap(items), _is("Mill", "ground", True))} == {"Mill powered", "Mill clean"}


# ---------- 要 Neo4j ----------

STAR = {"goal": "Go to location", "target_entity": "StarRoom"}


def _stuck(world, gaps, who="Nora"):
    import intents

    intents.park(world, who, STAR, missing="shut", now=1, gaps=gaps)


def test_a_part_is_not_needed_once_the_whole_came_true_another_way(town):  # noqa: F811
    """要油是为了让绞盘动起来：绞盘已经好了，油就不用找了。跟门锁没有关系。"""
    import deps
    import intents

    town.run_query("MATCH (i:Item {name: 'OldWinch'}) SET i.rusty = true")
    town.run_query("MATCH (p:Person {name: 'Nora'})-[r:LOCATED_AT]->() DELETE r WITH p "
                   "MATCH (:Item {name: 'OldWinch'})-[:LOCATED_AT]->(l) MERGE (p)-[:LOCATED_AT]->(l)")
    _stuck(town, [{"kind": "need", "what": "bronze sphere", "needs": [
        {"op": "has_item", "person": "Nora", "item": "kind:bronze_sphere"}, _is("OldWinch", "rusty", False)]}])
    intents.ensure(town, "Nora", {"goal": "Collect item", "target_entity": "BronzeSphere"}, now=2)
    assert not deps.sweep(town, "Nora")["dropped"]
    town.run_query("MATCH (i:Item {name: 'OldWinch'}) SET i.rusty = false")
    assert len(deps.sweep(town, "Nora")["dropped"]) == 1 and _goals(town, "Nora") == ["StarRoom"]


def test_the_planner_says_whose_key_and_what_for(town):  # noqa: F811
    from goal_planner import plan_for_goal

    _knows_door(town, "Nora", "EstateGate", True)
    town.run_query("MATCH (p:Person {name: 'Nora'})-[r:LOCATED_AT]->() DELETE r WITH p "
                   "MATCH (l:Location {name: 'GateRoad'}) MERGE (p)-[:LOCATED_AT]->(l)")
    goal = {"goal": "Achieve", "conditions": [_is("EstateGate", "locked", False)]}

    def needs():
        res = plan_for_goal(town, "Nora", goal)
        assert not res.success
        return [g["needs"] for g in res.gaps if g["kind"] == "need"]

    assert not any("IronKey" in json.dumps(n) for n in needs()), "she has never heard of the key"
    _hand(town, "IronKey", "Tess")
    town.run_query("MATCH (t:Person {name: 'Tess'})-[r:LOCATED_AT]->() DELETE r WITH t MATCH (l:Location {name: 'GateRoad'}) "
                   "MERGE (t)-[:LOCATED_AT]->(l) WITH t MATCH (p:Person {name: 'Nora'}), (i:Item {name: 'IronKey'}) "
                   "MERGE (p)-[k:KNOWS]->(i) SET k.holder = 'Tess', k.loc = null")
    assert needs() == [[{"op": "has_item", "person": "Nora", "item": "IronKey"}]]


def test_she_does_not_go_and_ask_about_what_is_settled(loop):  # noqa: F811
    """去问 Osric 图书馆的门怎么过，路上看见门开了：不用问了。"""
    import leads

    w, st = loop.world, loop.get_agent_state("Nora")
    _knows_door(w, "Nora", "LibraryDoor", True)
    ask = {"kind": "ask", "what": "Osric", "about": "node:LibraryDoor", "for": [[_is("LibraryDoor", "locked", False)]]}
    _stuck(w, [ask])
    st.last_goal = leads.goals([ask])[0]
    st.current_plan, st.plan_index = [("talk", ["Nora", "Osric", "HermitHut"])], 0
    assert not loop._goal_came_through(st) and not loop._goal_came_through(st)
    _knows_door(w, "Nora", "LibraryDoor", False)
    assert loop._goal_came_through(st)
    st.last_goal, st.current_plan = {"goal": "Gain information", "target_entity": "Milo", "topic": "the weather"}, [
        ("talk", ["Nora", "Milo", "Market"])]
    assert not loop._goal_came_through(st) and not loop._goal_came_through(st), "nothing to do with the door"


def test_lacking_a_thing_someone_can_be_asked_for_it(town):  # noqa: F811
    import intents

    gaps = [{"kind": "need", "what": "bronze sphere", "needs": [
        {"op": "has_item", "person": "Nora", "item": "kind:bronze_sphere"}]}]
    assert intents.wants(town, {"goal_data": STAR, "gaps": gaps}) == ["bronze_sphere"]
    assert "it takes bronze sphere" in intents.short({"gaps": gaps})
