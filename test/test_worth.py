"""同一样东西，各人要价不一样：自己的事要靠它的最贵，知道它有什么用的贵一些，别人只当普通东西（agent/worth.py、trade.pl）。
在 Neo4j 测试库上跑（lab_star_room 世界）。"""

from __future__ import annotations

import pytest

import talk_tags
from test_talk_tags import _acts, _cash, _holder, _loop, _talk, star  # noqa: F401

ROOM = {"goal": "Go to location", "target_entity": "StarRoom", "reason": "x"}


def _own(world, who, item):
    world.run_query("MATCH (i:Item {name: $i}) OPTIONAL MATCH (i)-[l:LOCATED_AT]->() OPTIONAL MATCH ()-[h:HAS_ITEM|OWNS]->(i) "
                    "DELETE l, h WITH DISTINCT i MATCH (p:Person {name: $p}) CREATE (p)-[:HAS_ITEM]->(i), (p)-[:OWNS]->(i)",
                    p=who, i=item)


def _asks(world, seller, item, *, buyer="Nora"):
    from contract_types import goal_text

    got = talk_tags.decide(world, buyer, seller, goal_text([{"op": "has_item", "person": buyer, "item": item}]), now=1.0)
    return got["price"] if got["act"] == "agree" else got["why"]


@pytest.fixture()
def rich(star):  # noqa: F811
    star.run_query("MATCH (:Person {name: 'Nora'})-[:HAS_ITEM]->(i:Item {item_kind: 'cash'}) SET i.count = 500")
    star.run_query("MATCH (i:Item {name: 'BoneKey'}) SET i.value = 4 REMOVE i.price")
    return star


def _stuck_at_the_tunnel(world, who):
    import intents

    intents.park(world, who, ROOM, missing="shut", now=1, gaps=[{"kind": "locked", "what": "TunnelGrate (Cave–Tunnel)"}])


def test_the_same_key_costs_more_from_whoever_has_more_use_for_it(rich):
    _own(rich, "Tess", "BoneKey")
    assert _asks(rich, "Tess", "BoneKey") == 4  # 不知道它能开什么
    _own(rich, "Osric", "BoneKey")
    assert _asks(rich, "Osric", "BoneKey") == 8  # 知道它开得了隧道
    _stuck_at_the_tunnel(rich, "Osric")
    assert _asks(rich, "Osric", "BoneKey") == 20  # 自己正等着用


def test_once_the_door_is_open_the_key_is_just_a_key(rich):
    import knowledge

    rich.run_query("MATCH (i:Item {name: 'TunnelGrate'}) SET i.locked = false")
    rich.run_query("MATCH (p:Person {name: 'Osric'})-[r:LOCATED_AT]->(), (c:Location {name: 'Cave'}) "
                   "DELETE r CREATE (p)-[:LOCATED_AT]->(c)")
    assert _asks(rich, "Osric", "BoneKey") == 8  # 开着，可他还没看见
    knowledge.see_doors(rich, "Osric", "Cave", t=1.0)
    assert _asks(rich, "Osric", "BoneKey") == 4


def test_what_a_recipe_they_know_calls_for_is_worth_more(rich):
    rich.run_query("MATCH (i:Item {name: 'LanternFrame'}) SET i.value = 3 REMOVE i.price")
    _own(rich, "Tess", "LanternFrame")
    assert _asks(rich, "Tess", "LanternFrame") == 3
    _own(rich, "Bram", "LanternFrame")
    assert _asks(rich, "Bram", "LanternFrame") == 6  # 他会做星灯


def test_a_key_the_plan_still_counts_on_is_dear_even_when_nothing_is_stuck(rich):
    import intents

    _own(rich, "Osric", "BoneKey")
    intents.ensure(rich, "Osric", {"goal": "Go to location", "target_entity": "Tunnel", "reason": "x"}, now=0)
    assert _asks(rich, "Osric", "BoneKey") == 8  # 他以为大门开着，绕得过去：用不着这把钥匙
    rich.run_query("MATCH (p:Person {name: 'Osric'}), (d:Item {name: 'EstateGate'}) MERGE (p)-[k:KNOWS]->(d) "
                   "SET k.locked = true, k.t = 1.0")
    assert _asks(rich, "Osric", "BoneKey") == 20


def test_a_trader_gets_no_bargain_on_what_the_owner_needs(rich):
    rich.run_query("MATCH (:Person {name: 'Milo'})-[:HAS_ITEM]->(i:Item {item_kind: 'cash'}) SET i.count = 500")
    _stuck_at_the_tunnel(rich, "Osric")
    assert _asks(rich, "Osric", "BoneKey", buyer="Milo") == 20


def test_she_pays_exactly_what_was_said(rich):
    import asking
    from contract_types import goal_text

    _stuck_at_the_tunnel(rich, "Osric")
    rich.run_query("MATCH (n:Person {name: 'Nora'})-[r:LOCATED_AT]->(), (:Person {name: 'Osric'})-[:LOCATED_AT]->(l) "
                   "DELETE r CREATE (n)-[:LOCATED_AT]->(l)")
    asking.set_topic(rich, "Nora", "Osric", "buy", now=1.0, kind="BoneKey",
                     ask=goal_text([{"op": "has_item", "person": "Nora", "item": "BoneKey"}]))
    had = _cash(rich, "Nora")
    dlg = _talk(rich, "Nora", "Osric", _loop(1.0))
    assert _acts(dlg)[1] == ("agree", "Osric") and dlg["tags"][1]["price"] == 20
    assert _cash(rich, "Nora") == had - 20 and _holder(rich, "BoneKey") == "Nora"
