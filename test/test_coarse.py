"""先按印象粗排去哪，走到了再精排（agent/coarse.py），在真的 Neo4j 上（测试库，diner 世界）。"""

from __future__ import annotations

import pytest

from test_deal_deps import _paths, town  # noqa: F401  (fixture)
from test_leads import ME, small  # noqa: F401  (fixture)

WANT = {"goal": "Collect item", "target_entity": "kind:produce", "source": "llm"}


def _plan(w, goal=WANT):
    from goal_planner import plan_for_goal

    return plan_for_goal(w, ME, dict(goal))


def _told(w, place, conf=0.7, kind="produce"):
    import leads

    leads._expect(w, ME, place, kind, "told", strength=1.0, conf=conf, t=0, source="told:Abe")  # noqa: SLF001


def _put(w, name, place):
    w.run_query("MATCH (l:Location {name: $l}) CREATE (:Item {name: $n, item_kind: 'produce', archetype: 'produce', "
                "portable: true})-[:LOCATED_AT]->(l)", n=name, l=place)


def test_a_rumour_is_enough_to_set_out_and_the_rest_waits_until_she_is_there(small):
    from goal_planner import LOOK

    assert not _plan(small).success
    _told(small, "P2")
    got = _plan(small)
    assert got.success and got.engine.endswith(LOOK), got.error
    assert [a for a, _ in got.plan] == ["move", "move"] and got.plan[-1][1][-1] == "P2"
    assert "guess__" not in str(got.plan) + str(got.outline)


def test_once_there_the_real_thing_is_planned_for(small):
    import knowledge
    from goal_planner import LOOK

    _told(small, "P2")
    _put(small, "Basket1", "P2")
    small.run_query("MATCH (p:Person {name: $m})-[r:LOCATED_AT]->() MATCH (l:Location {name: 'P2'}) "
                    "DELETE r CREATE (p)-[:LOCATED_AT]->(l)", m=ME)
    knowledge.observe(small, ME, "P2", t=1, places=True)
    got = _plan(small)
    assert got.success and not got.engine.endswith(LOOK)
    assert got.plan[0][0] == "pick_up" and "Basket1" in got.plan[0][1]


def test_an_empty_place_is_crossed_off_and_the_next_one_tried(small):
    import knowledge

    _told(small, "P1")
    _told(small, "P3", conf=0.3)
    assert _plan(small).plan[-1][1][-1] == "P1"
    knowledge.observe(small, ME, "P1", t=1, places=True)
    assert _plan(small).plan[-1][1][-1] == "P3"
    knowledge.observe(small, ME, "P3", t=2, places=True)
    assert not _plan(small).success


@pytest.mark.parametrize("conf, where", [(0.9, "P3"), (0.1, "P1")])
def test_doubt_counts_as_distance(small, conf, where):
    """P1 有把握 conf_near，P3 更远却更可靠。"""
    near = {0.9: 0.1, 0.1: 0.9}[conf]
    _told(small, "P1", conf=near)
    _told(small, "P3", conf=conf)
    assert _plan(small).plan[-1][1][-1] == where


def test_guesses_never_reach_the_world(small):
    _told(small, "P2")
    _plan(small)
    assert not small.run_query("MATCH (n) WHERE n.name STARTS WITH 'guess__' RETURN n.name AS n")


def test_with_too_much_in_mind_only_what_the_goal_needs_is_kept(small, monkeypatch):
    import coarse
    import knowledge

    monkeypatch.setattr(coarse, "BIG", 10)
    for i in range(20):
        _put(small, f"B{i}", "P1" if i < 10 else "P3")
    small.run_query("MATCH (l:Location {name: 'P1'}) UNWIND range(1, 30) AS i "
                    "CREATE (:Item {name: 'S' + i, item_kind: 'stone', portable: true})-[:LOCATED_AT]->(l)")
    for p in ("P1", "P3"):
        knowledge.observe(small, ME, p, t=1, places=True)
    know = knowledge.load_knowledge(small, ME)
    kept = coarse.narrow(small, ME, know, [{"op": "has_item", "item": "kind:produce"}]).items
    assert len(kept) == coarse.PER_KIND and {f"B{i}" for i in range(10)} <= set(kept), "近的先留"
    got = _plan(small)
    assert got.success and got.plan[-1][0] == "pick_up"


def test_a_tip_says_what_is_really_there(small):
    """来问 dish，Abe 知道的是 P2 有灶台：记成灶台，不是说那里有现成的菜。"""
    import leads

    leads._expect(small, "Abe", "P2", "stove", "told", strength=1.0, conf=0.9, t=0, source="seen")  # noqa: SLF001
    small.run_query("MATCH (p:Person {name: 'Abe'}), (l:Location {name: 'P2'}) MERGE (p)-[:KNOWS]->(l)")
    assert "P2 has to do with stove" in leads.tell_all(small, "Abe", ME, "dish", t=1)
