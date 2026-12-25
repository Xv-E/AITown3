"""做法是图里的实体（:Method）：前提和结果从物品数据推出来，知识跟它对上，问得到、教得会，学会了就排得进计划。"""

from __future__ import annotations

import pytest

import methods
from knowledge import load_knowledge
from test_talk_tags import _ask_about, star  # noqa: F401

WINCH = "OldWinch.turn"


def _claims(world, fact):
    got = methods.of_facts(world, [fact])[fact]
    return [m["name"] for m in got["ways"]], [tuple(x) for x in got["places"]]


def test_every_door_has_a_way_to_open_it_derived_from_the_items(star):  # noqa: F811
    rows = star.run_query("MATCH (d:Item {item_kind: 'door'}) "
                          "RETURN d.name AS d, [(m:Method)-[c:CHANGES]->(d) WHERE c.prop = 'locked' AND c.value = false | m.name] AS m")
    assert {r["d"]: r["m"] for r in rows} == {
        "LampDoor": [WINCH], "EstateGate": ["IronKey>EstateGate"], "LibraryDoor": ["BrassKey>LibraryDoor"],
        "TunnelGrate": ["BoneKey>TunnelGrate"], "TerraceDoor": ["silver_key>TerraceDoor"],
        "ObservatoryDoor": ["bronze_sphere>StonePedestal"],
        "StarDoor": ["star_lantern>StarDoor"]}  # 世界里还没有星灯
    assert methods.add_methods(star) == 0


@pytest.mark.parametrize("fact, ways, places", [
    ("WhatWaitsInTheStarRoom", [], []),
    ("IronKeyAtTheMill", ["IronKey>EstateGate"], [("IronKey", "Mill", "")]),
    ("BrassKeyDownTheWell", ["BrassKey>LibraryDoor"], [("BrassKey", "OldWell", "")]),
    ("SilverKeySold", ["silver_key>TerraceDoor"], [("SilverKey", "", "Milo")]),
    ("SphereInTheGreenhouse", ["bronze_sphere>StonePedestal"], [("BronzeSphere", "Greenhouse", "")]),
    ("DesignInTheArchive", ["star_lantern>StarDoor"], [("StarLanternDesign", "Archive", "")]),
    ("LensInTheLampRoom", [], [("StarLens", "LampRoom", "")]),
    ("FramesAtTheSmithy", ["star_lantern>StarDoor"], [("LampBench", "Smithy", ""), ("LanternFrame", "Smithy", "")]),
    ("WinchInTheGraveyard", [WINCH], [("OldWinch", "Graveyard", "")]),
    ("TunnelUnderTheEstate", ["BoneKey>TunnelGrate"], []),
    ("HermitHasTheBoneKey", ["BoneKey>TunnelGrate"], [("BoneKey", "", "Osric")]),
])
def test_a_fact_is_matched_to_what_it_says_and_nothing_else(star, fact, ways, places):  # noqa: F811
    got = _claims(star, fact)
    assert (got[0], sorted(got[1])) == (ways, sorted(places))


def test_a_rumour_is_not_checked_against_the_truth(star):  # noqa: F811
    from knowledge import add_fact

    add_fact(star, "Gossip", "The BrassKey for the LibraryDoor is in the OldWell.", rumor=True)
    assert _claims(star, "Gossip") == ([], [])


def test_what_was_said_stays_as_it_was_when_the_thing_moves(star):  # noqa: F811
    star.run_query("MATCH (i:Item {name: 'IronKey'})-[r:LOCATED_AT]->() MATCH (l:Location {name: 'Inn'}) "
                   "DELETE r CREATE (i)-[:LOCATED_AT]->(l)")
    _ask_about(star, "Nora", "Hanna", "node:EstateGate")
    assert load_knowledge(star, "Nora").items["IronKey"] == ("Mill", None)


def _to_the_lamp_room(world):
    from goal_planner import plan_for_goal

    return plan_for_goal(world, "Nora", {"goal": "Go to location", "target_entity": "LampRoom"})


def test_told_of_the_winch_her_next_step_is_the_winch(star):  # noqa: F811
    import knowledge

    for place in ("Crossroads", "Lighthouse"):
        knowledge.observe(star, "Nora", place, places=True)
    knowledge.know_places(star, "Nora", ["LampRoom"])
    assert not _to_the_lamp_room(star).success
    _ask_about(star, "Nora", "Pell", "node:LampDoor")
    got = _to_the_lamp_room(star)
    assert got.success, got.error
    assert any("OldWinch" in a for _, a in got.plan) or got.plan[-1][1][-1] == "Graveyard", got.plan


def test_knowing_what_opens_it_she_asks_for_that_thing(star):  # noqa: F811
    import knowledge

    knowledge.observe(star, "Nora", "Courtyard", places=True)
    knowledge.know_places(star, "Nora", ["Library"])
    methods.learn(star, "Nora", ["BrassKey>LibraryDoor"])  # 知道靠哪把钥匙，不知道它在哪
    from goal_planner import _way_leads

    asks = [g for g in _way_leads(star, "Nora", ["LibraryDoor"], []) if g["kind"] == "ask"]
    assert all(g["about"] == "node:BrassKey" for g in asks), asks


def test_who_did_it_can_tell_others_how(star):  # noqa: F811
    methods.did(star, "Milo", ["Milo", "OldWinch", "turn"])
    dlg = _ask_about(star, "Nora", "Milo", "node:LampDoor")
    assert dlg["lines"][1]["text"].startswith("way · OldWinch · Turn the winch · result: LampDoor unlocked")
    assert [m["name"] for m in methods.known(star, "Nora", "LampDoor", "locked", own=True)] == [WINCH]
    assert not any(m["act"] == "tell" for m in _ask_about(star, "Nora", "Milo", "node:LampDoor")["tags"])


def test_a_secret_way_does_not_slip_out(star):  # noqa: F811
    star.run_query("MATCH (f:Fact {name: 'TunnelUnderTheEstate'}) SET f.secret_level = 1")  # 世界里现在没有秘密
    methods.did(star, "Osric", ["Osric", "BoneKey", "TunnelGrate"])
    dlg = _ask_about(star, "Nora", "Osric", "node:TunnelGrate")
    assert "BoneKey" not in " ".join(x["text"] for x in dlg["lines"][1:])
    assert not methods.known(star, "Nora", "TunnelGrate")


def test_the_way_in_chinese(star, monkeypatch):  # noqa: F811
    import game_lang

    monkeypatch.setattr(game_lang, "_current", "zh")
    monkeypatch.setattr(game_lang, "_world_id", "lab_star_room")
    dlg = _ask_about(star, "Nora", "Pell", "node:LampDoor")
    said = dlg["lines"][0]["text"], dlg["lines"][1]["text"]
    assert said[0].startswith("问 · ")
    assert said[1].startswith("做法 · 旧绞盘 · 转动绞盘 · 结果: ") and "未锁 · 在: " in said[1]


def test_knowing_who_has_the_key_she_looks_for_him_not_for_the_key(star):  # noqa: F811
    import leads
    from graph_ops import learn_from

    learn_from(star, "Nora", "EstateLedger")
    way = methods.known(star, "Nora", "TerraceDoor", "locked")[0]
    assert methods.where(star, "Nora", way) == ["SilverKey", "", "Milo"]
    star.run_query("MATCH (:Person {name: 'Nora'})-[s:LAST_SAW]->(:Person {name: 'Milo'}) DELETE s")
    assert methods.missing_piece(star, "Nora", way) == leads.node("Milo")
    leads.saw_people(star, "Nora", "Market", t=1.0)
    star.run_query("MATCH (n:Person {name: 'Nora'}), (m:Person {name: 'Milo'}) MERGE (n)-[s:LAST_SAW]->(m) SET s.loc = 'Market', s.t = 1.0")
    assert methods.missing_piece(star, "Nora", way) == ""  # 都知道了：直接去买


def test_when_she_lost_him_she_looks_where_he_is_said_to_be(star):  # noqa: F811
    import knowledge
    import leads
    from graph_ops import learn_from

    learn_from(star, "Nora", "EstateLedger")  # "... sold to Milo, who trades in the Market"
    knowledge.observe(star, "Nora", "Market", places=True)  # 去看过集市，也还是会回去找他
    star.run_query("MATCH (n:Person {name: 'Nora'}), (m:Person {name: 'Milo'}) MERGE (n)-[s:LAST_SAW]->(m) SET s.loc = '', s.t = 1.0")
    first = leads.gaps(star, "Nora", [leads.node("Milo")], now=2.0)[0]
    assert (first["kind"], first["what"], first.get("look_for")) == ("explore", "Market", "Milo")


def test_a_way_someone_taught_her_is_a_rule_she_knows(star):
    """rules_known.py 藏起来的规则：别人当面教了那个做法，规划器就能用了。"""
    import methods
    import rules_known

    winch, silver = ("causes", "OldWinch", "turn"), ("works_on", "silverkey", "TerraceDoor")
    assert {winch, silver} <= rules_known.hidden(star, "Nora")
    methods.learn(star, "Nora", ["OldWinch.turn", "silver_key>TerraceDoor"], source="told:Pell")
    assert not {winch, silver} & rules_known.hidden(star, "Nora")
