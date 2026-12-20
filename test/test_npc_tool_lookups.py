"""NPC 工具里按她知道的去查的那几样（agent/npc_tools.py）：东西 / 地点 / 人在哪、够不够得着、
知道哪些事、在场的人带着什么。在真的图上走一遍；碰 Neo4j：会清空测试库。"""

from __future__ import annotations

import pytest


@pytest.fixture
def town(neo4j_world):
    w = neo4j_world
    w.clear_all()
    w.run_query("""
        CREATE (sq:Location {name: 'Square'}), (mill:Location {name: 'Mill'}), (cave:Location {name: 'Cave'})
        CREATE (sq)-[:ADJACENT_TO]->(mill), (mill)-[:ADJACENT_TO]->(cave)
        CREATE (a:Person {name: 'Ada', hp: 100, secret_policy: 'share_gossip'})-[:LOCATED_AT]->(sq)
        CREATE (b:Person {name: 'Bo', hp: 100})-[:LOCATED_AT]->(sq)
        CREATE (c:Person {name: 'Cy', hp: 100})-[:LOCATED_AT]->(cave)
        CREATE (b)-[:HAS_ITEM]->(:Item {name: 'Lute1', item_kind: 'lute'})
        CREATE (:Item {name: 'Sack1', item_kind: 'sack', portable: true})-[:LOCATED_AT]->(mill)
    """)
    from knowledge import add_fact, learn, know_places

    know_places(w, "Ada", ["Square", "Mill"])
    learn(w, "Ada", {"Sack1": ("Square", None)})  # 以为麻袋在广场（其实在磨坊）
    add_fact(w, "MillFire", "The mill burned down years ago.", known_by=["Ada"])
    add_fact(w, "MillDebt", "The miller owes the guild money.", secret_level=3, known_by=["Ada"])
    add_fact(w, "MillGhost", "A ghost walks the mill at night.", rumor=True, known_by=["Ada"])
    return w


def _box(world, **kw):
    from npc_tools import NpcToolbox

    return NpcToolbox(world, "Ada", partner="Bo", **kw)


def test_where_is_answers_from_what_she_knows(town):
    box = _box(town, phase="open")
    assert box.call("where_is", {"thing": "sack"})["answer"] == "Sack1: at Square (last you knew)"
    assert box.call("where_is", {"thing": "Mill"})["answer"] == "Mill: the way from here is Square -> Mill."
    assert "never been" in box.call("where_is", {"thing": "Cave"})["answer"], "a place she doesn't know"
    assert box.call("where_is", {"thing": "Bo"})["answer"] == "Bo is here with you at Square."
    assert "not sure" in box.call("where_is", {"thing": "Cy"})["answer"]
    assert "don't know of any" in box.call("where_is", {"thing": "anvil"})["answer"]


def test_what_she_knows_marks_what_to_keep_to_herself(town):
    got = _box(town, phase="talk").call("what_i_know", {"topic": "mill guild"})["known"]
    by_text = {k["text"]: k for k in got}
    assert by_text["A ghost walks the mill at night."]["kind"] == "rumor"
    assert "private" not in by_text["The mill burned down years ago."]
    assert "tell Bo only if" in by_text["The miller owes the guild money."]["private"]
    assert _box(town, phase="talk").call("what_i_know", {"topic": "dragons"})["known"] == []


def test_check_item_and_what_someone_here_carries(town):
    box = _box(town, phase="decide")
    assert box.call("check_item", {"name": "anvil"})["within_reach"] is False
    assert box.call("check_bag", {"person": "Bo"})["items"] == [{"name": "Lute1", "kind": "lute"}]
    assert "isn't here" in box.call("check_bag", {"person": "Cy"})["error"]
