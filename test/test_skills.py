"""技能书（content/skills、worlds/riverbend_skills.json）：活要学过才做得了，开局会的写在人身上，别的读书学。"""

from __future__ import annotations

import json

import pytest

SKILLS = {"gather_haul_deadwood": "Kai", "gather_collect_stone": "Tove", "gather_harvest_wheat": "Lia",
          "saw_planks": "Oren", "cook_meals": "Mira", "bake_bread": "Mira"}


@pytest.fixture
def village(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("riverbend_skills"), clear=True)
    return world


def _have(world, who, item, archetype):
    from content import get_content

    a = get_content().archetype(archetype)
    world.run_query("MATCH (p:Person {name: $p}) CREATE (p)-[:HAS_ITEM]->(i:Item {name: $i, archetype: $a, item_kind: $k, "
                    "portable: true, effects_on: $e}) CREATE (p)-[:OWNS]->(i)",
                    p=who, i=item, a=archetype, k=a["item_kind"], e=json.dumps(a.get("effects_on") or []))


def _plan(world, who, thing):
    from goal_planner import plan_for_goal

    return plan_for_goal(world, who, {"goal": "Achieve", "conditions": [
        {"op": "has_item", "person": who, "item": f"kind:{thing}", "count": 1}]})


def test_everyone_has_what_the_world_says_and_no_trade(village):
    from content import get_content
    from knowledge import learnable_actions, unknown_actions

    assert learnable_actions() == set(SKILLS) and not [e for e in get_content().errors if "teaches" in e]
    for r in village.run_query("MATCH (p:Person) WHERE NOT coalesce(p.is_player, false) RETURN properties(p) AS p"):
        p = r["p"]
        assert set(SKILLS) - unknown_actions(p) == {s for s, who in SKILLS.items() if who == p["name"]}, p["name"]
        assert not p.get("work") and not p.get("trader")


@pytest.mark.parametrize("who, able", [("Mira", True), ("Kai", False)])
def test_using_a_thing_on_a_fixture_can_be_a_skill_too(village, who, able):
    from registry import get_registry

    _have(village, who, "Cabbage", "vegetable")
    ok, why = get_registry().execute(village, "use_on", c=who, i="Cabbage", target="Stove", **{"from": "Village", "to": "Village"})
    assert ok is able, why
    if not able:
        assert "hasn't learned how to cook meals" in why
    got = _plan(village, who, "meal")
    assert not able or got.success


def test_reading_the_book_is_learning_it(village):
    from graph_ops import learn_from
    from registry import get_registry

    w = village
    _have(w, "Kai", "Cabbage", "vegetable")
    _have(w, "Kai", "Carrot", "vegetable")
    before = _plan(w, "Kai", "meal")
    assert not any(s[0] == "use_on" for s in before.plan or []), "he does not know how"
    assert learn_from(w, "Kai", "Cookbook")["actions"] == ["cook_meals"]
    after = _plan(w, "Kai", "meal")
    assert after.success and [s[0] for s in after.plan] == ["use_on"], after
    ok, why = get_registry().execute(w, "use_on", c="Kai", i="Carrot", target="Stove", **{"from": "Village", "to": "Village"})
    assert ok, why


def test_the_other_worlds_are_as_they_were(world):
    from director import build_from_blueprint, load_world
    from knowledge import learnable_actions

    build_from_blueprint(world, load_world("riverbend"), clear=True)
    assert not learnable_actions()


def test_the_vegetable_rows_are_lias(village):
    from ownership import owner_of
    from registry import get_registry

    w = village
    assert owner_of(w, "VegetableRows") == "Lia"
    mine, theirs = _plan(w, "Lia", "vegetable"), _plan(w, "Kai", "vegetable")
    assert mine.success and "gather_pick_vegetables" in [s[0] for s in mine.plan]
    assert "gather_pick_vegetables" not in [s[0] for s in theirs.plan or []], "he does not plan to steal"

    for who in ("Lia", "Kai"):
        w.run_query("MATCH (p:Person {name: $p})-[r:LOCATED_AT]->() DELETE r WITH DISTINCT p "
                    "MATCH (l:Location {name: 'Field'}) MERGE (p)-[:LOCATED_AT]->(l)", p=who)
        ok, why = get_registry().execute(w, "gather_pick_vegetables", c=who, node="VegetableRows", l="Field")
        assert ok, why
        from rulebook import after

        after(w, "gather_pick_vegetables", {"c": who, "node": "VegetableRows", "l": "Field"}, at=10.0)
        got = w.run_query("MATCH (:Person {name: $p})-[:HAS_ITEM]->(i:Item {archetype: 'vegetable'}) RETURN i.name AS i", p=who)
        assert len(got) == 1 and owner_of(w, got[0]["i"]) == "Lia", (who, got)
    crimes = w.run_query("MATCH (p:Person) WHERE coalesce(p.crimes, 0) > 0 RETURN p.name AS n") or []
    assert {r["n"] for r in crimes} <= {"Kai"}
    assert w.run_query("MATCH (:Person {name: 'Lia'})-[r:WITNESSED {crime: 'theft'}]->(:Person {name: 'Kai'}) RETURN r")


def test_a_hungry_man_knows_whom_to_ask(village):
    """菜地是 Lia 的、饭只有 Mira 会做：她们没挂单，弄不到的人也想得到去托她们。"""
    village.run_query("MATCH (p:Person) REMOVE p.to_order")
    asks = {}
    for thing in ("vegetable", "meal"):
        got = _plan(village, "Kai", thing)
        asks[thing] = [g["what"] for g in got.gaps or [] if g.get("kind") == "helper"]
    assert asks == {"vegetable": ["Lia"], "meal": ["Mira"]}, asks


def test_a_meal_is_cooked_once_it_is_ordered(village):
    """挂单不用有现货：Kai 饿了直接跟 Mira 订，Mira 再跟 Lia 订菜；钱先押着。"""
    import contract_types as ct
    import money

    w = village
    for who, thing, by in (("Kai", "meal", "Mira"), ("Mira", "vegetable", "Lia")):
        got = _plan(w, who, thing)
        assert got.success and [(s[0], s[1][1]) for s in got.plan if s[0] == "deal"] == [("deal", by)], got
    whole = _plan(w, "Mira", "meal")
    assert whole.success and [s[0] for s in whole.plan if s[0] != "move"] == ["deal", "await_deal", "use_on"], whole

    had = money.have(w, "Kai")
    deal, said = ct.place(w, "Kai", "Mira", ct.thing_goal("Kai", "meal"), now=10.0)
    assert deal, said
    assert money.have(w, "Kai") == had - 5 and money.have(w, "Mira") == had, "held until it is handed over"
    again, why = ct.place(w, "Kai", "Mira", ct.thing_goal("Kai", "meal"), now=11.0)
    assert again is None and "already has a meal coming" in why, why


def test_nobody_stands_about_until_the_meal_is_ready(village):
    """饭订好了还是饿：不守着等，先去干别的；等的人里就有要去拔菜的。"""
    import contract_types as ct
    from survival import survival_goal_candidates

    w = village
    w.run_query("MATCH (p:Person) SET p.satiety = 30.0, p.hydration = 90.0")
    assert "kind:meal" in [g["target_entity"] for g in survival_goal_candidates(w, "Kai")]
    deal, said = ct.place(w, "Kai", "Mira", ct.thing_goal("Kai", "meal"), now=10.0)
    assert deal, said
    assert not survival_goal_candidates(w, "Kai")
    w.run_query("MATCH (p:Person {name: 'Kai'}) SET p.hydration = 10.0")
    assert {g["survival_need"] for g in survival_goal_candidates(w, "Kai")} == {"hydration"}, "still thirsty"


def test_a_paid_order_comes_before_the_common_work(village):
    """收了菜钱的 Lia 先去拔菜，工地缺料先放一放；要命的（饿、着火）照旧在前。"""
    from types import SimpleNamespace

    import contract_types as ct
    from game_loop import GameLoop

    w = village
    deal, said = ct.place(w, "Mira", "Lia", ct.thing_goal("Mira", "vegetable"), now=10.0)
    assert deal, said
    loop = SimpleNamespace(world=w)
    hungry, fire = {"source": "survival"}, {"source": "item_script", "script_signal": "critical"}
    site, home = {"source": "item_script", "script_signal": "urgent"}, {"source": "routine"}

    def order(who):
        got = GameLoop._with_todos(loop, SimpleNamespace(agent=SimpleNamespace(name=who)), [hungry, fire, site, home])
        return ["paid" if c.get("paid") else c.get("script_signal") or c["source"] for c in got]

    assert order("Lia")[:4] == ["survival", "critical", "paid", "urgent"] and order("Lia")[-1] == "routine"
    assert "paid" not in order("Mira"), "she is the one who pays"


def test_common_work_does_not_break_into_a_paid_order(village):
    from types import SimpleNamespace

    import contract_types as ct
    import game_loop

    w = village
    loop = SimpleNamespace(world=w)
    assert not game_loop.GameLoop._owes_paid(loop, "Lia")
    assert ct.place(w, "Mira", "Lia", ct.thing_goal("Mira", "vegetable"), now=10.0)[0]
    assert game_loop.GameLoop._owes_paid(loop, "Lia") and not game_loop.GameLoop._owes_paid(loop, "Mira")
    assert game_loop._just_waits([("await_deal", ["Kai"]), ("use_on", [])]) and not game_loop._just_waits([("use_on", [])])
