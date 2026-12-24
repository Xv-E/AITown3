"""同一样东西的几种写法认作一样（agent/refer.py）：一次谈话里答应一样东西只记一条，真要几件的照记几件。
在 Neo4j 测试库上跑（diner 世界，另放上几样东西）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import refer


@pytest.fixture
def town(world):
    p = str(Path(__file__).resolve().parents[1] / "scripts")
    if p not in sys.path:
        sys.path.insert(0, p)
    import npc_lab
    from director import build_from_blueprint

    build_from_blueprint(world, npc_lab.load_blueprint("diner", None), clear=True)
    world.run_query("MATCH (o:Person {name: 'Oskar'}) UNWIND $items AS x "
                    "CREATE (o)-[:HAS_ITEM]->(:Item {name: x[0], item_kind: x[1], archetype: x[1], portable: true})",
                    items=[["BronzeSphere", "bronze_sphere"], ["RyeLoaf", "rye_bread"],
                           ["LastLetter", "letter"], ["UnsentLetter", "letter"]])
    return world


def _give(what, step=1, **k):
    import deals

    return dict(deals.term("give", "Oskar", "Traveller", what=what, step=step, count=k.pop("count", 1)), **k)


@pytest.mark.parametrize("a, b, one", [
    ("bronze_sphere", "BronzeSphere", True), ("bronze sphere", "bronzesphere", True), ("rye_bread", "RyeLoaf", True),
    ("LastLetter", "UnsentLetter", False), ("letter", "LastLetter", True), ("RyeLoaf", "BronzeSphere", False),
    ("", "BronzeSphere", False)])
def test_two_ways_to_say_one_thing(town, a, b, one):
    assert refer.same(town, a, b) is one and refer.same(town, b, a) is one


@pytest.mark.parametrize("said, named", [("bronze_sphere", "bronzesphere"), ("rye_bread", "ryeloaf")])
def test_one_promise_said_two_ways_is_one_term_and_ends_when_it_is_handed_over(town, said, named):
    """跑出来的：她答应一个青铜球，记成了 bronze_sphere 和 bronzesphere 两条，交了一个还欠一个，一直找第二个。"""
    import deals
    import todos
    from dialogue_service import _make_deal

    deal = _make_deal(town, None, {}, "Traveller", "Oskar", "Diner", [_give(said), _give(named, step=2)])
    assert [t["conditions"][0]["count"] for t in deal["terms"] if t["kind"] == "goal"] == [1]
    item = {"bronze_sphere": "BronzeSphere", "rye_bread": "RyeLoaf"}[said]
    town.run_query("MATCH (:Person {name: 'Oskar'})-[r:HAS_ITEM]->(i:Item {name: $i}) MATCH (t:Person {name: 'Traveller'}) "
                   "DELETE r MERGE (t)-[:HAS_ITEM]->(i)", i=item)
    deals.check(town, "Oskar", now=5)
    assert deals.load(town, deal["id"])["status"] == deals.DONE
    assert not [t for t in todos.load(town, "Oskar") if t.get("deal") == deal["id"]]


def test_what_was_heard_and_what_she_wrote_are_one(town):
    from dialogue_service import reply_terms, with_reply

    own = reply_terms(town, {"promise": "BronzeSphere"}, "Traveller", "Oskar")
    got = with_reply(town, [_give("bronze_sphere")], own, "Traveller", "Oskar")
    assert [(t["what"], t["step"]) for t in got] == [("bronze_sphere", 1)]
    both = reply_terms(town, {"promise": "bronze_sphere", "will_do": [{"do": "give", "what": "BronzeSphere"}]},
                       "Traveller", "Oskar")
    assert len(both) == 1


def test_what_really_is_more_than_one_stays(town):
    from dialogue_service import merge_terms

    assert merge_terms(town, [_give("rye_bread", count=2), _give("RyeLoaf")])[0]["count"] == 2
    assert len(merge_terms(town, [_give("LastLetter"), _give("UnsentLetter")])) == 2
    assert len(merge_terms(town, [_give("rye_bread", at="day 2 9am"), _give("rye_bread", at="day 3 9am")])) == 2
    go = {"kind": "do", "by": "Oskar", "for": "Traveller"}
    trip = [dict(go, step=i, do={"do": "go", "what": w}) for i, w in enumerate(["Market", "Farm", "Market"], 1)]
    assert len(merge_terms(town, trip)) == 3, "there and back again is not said twice"
    assert len(merge_terms(town, [trip[0], dict(trip[0], step=2)])) == 1


def test_wanting_one_thing_in_other_words_is_the_same_to_do(town):
    import intents
    import todos

    k = intents.ensure(town, "Oskar", {"goal": "Collect item", "target_entity": "RyeLoaf"}, now=1)
    again = {"goal": "Achieve", "conditions": [{"op": "has_item", "person": "@self", "item": "kind:rye_bread"}]}
    assert intents.ensure(town, "Oskar", again, now=2) == k and len(todos.load(town, "Oskar")) == 1
    two = {"goal": "Achieve", "conditions": [dict(again["conditions"][0], count=2)]}
    assert intents.ensure(town, "Oskar", two, now=3) != k
