"""说话前按她知道的事核对（agent/saying.py）：问自己手上的、说的跟见过的不符、编出来的障碍都要退回；
说不准的、故意骗人的放过。在 Neo4j 测试库上跑（lab_star_room 世界）。"""

from __future__ import annotations

import pytest

import saying
from test_purpose import _hand, _knows_door, town  # noqa: F401
from test_star_room import bp  # noqa: F401
from test_who_can import _knows


def _says(world, *says, me="Nora", to="Milo"):
    return saying.problems(world, me, to, saying.parse(list(says)))


def test_what_is_on_her_is_not_asked_about(town):
    _hand(town, "BronzeSphere", "Nora")
    for word in ("bronze sphere", "BronzeSphere"):
        assert "you have it on you" in _says(town, {"k": "where", "what": word})[0]
        assert "you have it on you" in _says(town, {"k": "want", "what": word})[0]
    assert _says(town, {"k": "has", "what": "bronze sphere", "who": "me"}) == []


def test_what_she_says_goes_with_what_she_saw(town):
    """跑出来的：她见过钥匙在 Tess 手上，还说钥匙在井里。"""
    _hand(town, "BrassKey", "Tess")
    in_well = {"k": "at", "what": "brass key", "where": "OldWell"}
    assert _says(town, in_well) == [] and _says(town, {"k": "where", "what": "BrassKey"}) == [], "she hasn't seen it"
    _knows(town, "Nora", "BrassKey", "Tess")
    assert _says(town, in_well) == ["you said BrassKey is at OldWell, but Tess has it"]
    assert "ask them for it" in _says(town, {"k": "where", "what": "BrassKey"}, to="Tess")[0]
    assert _says(town, {"k": "has", "what": "BrassKey", "who": "Milo"})
    assert _says(town, dict(in_well, lie=True)) == [], "she may lie on purpose"


def test_a_door_is_as_she_last_saw_it(town):
    assert _says(town, {"k": "locked", "what": "LibraryDoor"}) == []
    _knows_door(town, "Nora", "LibraryDoor", False)
    assert _says(town, {"k": "locked", "what": "LibraryDoor"}) and not _says(town, {"k": "open", "what": "LibraryDoor"})


@pytest.mark.parametrize("what, for_", [
    ("lantern", "OldWell"), ("bronze sphere", "OldWell"), ("a rope", "BrassKey"), ("silver key", "LibraryDoor")])
def test_an_obstacle_nothing_says_is_made_up(town, what, for_):
    """跑出来的：井有梯子，谁都能下，他们却说要球当坠子、要灯。"""
    assert "don't make up" in _says(town, {"k": "needs", "what": what, "for": for_})[0]


@pytest.mark.parametrize("what, for_", [
    ("brass key", "LibraryDoor"), ("BrassKey", "Library"), ("OldWinch", "LampRoom"), ("ladder", "OldWell"),
    ("lantern frame", "star lantern"), ("money", "BrassKey"), ("courage", "the truth"), ("Osric", "TunnelGrate")])
def test_what_the_rules_ask_for_may_be_said(town, what, for_):
    assert _says(town, {"k": "needs", "what": what, "for": for_}) == []


def test_what_she_was_told_may_be_said(town):
    s = {"k": "needs", "what": "blue candle", "for": "Crypt"}
    assert _says(town, s)
    town.run_query("MATCH (p:Person {name: 'Nora'}) MERGE (f:Fact {name: 'Candle'}) "
                   "SET f.text = 'No one gets into the Crypt without a blue candle.' MERGE (p)-[:KNOWS]->(f)")
    assert _says(town, s) == []


def test_a_line_that_does_not_fit_is_said_again(town, monkeypatch):
    """开口那句：第一次问自己手上的东西，退回，第二次换了说法。"""
    import dialogue_service as ds

    _hand(town, "BronzeSphere", "Nora")
    got = iter(['{"text":"Have you seen a bronze sphere?","mood":"calm","says":[{"k":"where","what":"bronze sphere"}]}',
                '{"text":"Do you know what this weight opens?","mood":"calm","says":[]}'])
    prompts = []
    monkeypatch.setattr(ds, "_tool_turn", lambda *a, **k: None)
    monkeypatch.setattr(ds, "_invoke_dialogue_primary", lambda p: (prompts.append(p), (next(got), {}))[1])
    text, meta = ds._llm_speaker_utterance(town, "Nora", "Milo", "Market")
    assert text == "Do you know what this weight opens?" and "says" not in meta
    assert len(prompts) == 2 and "you have it on you" in prompts[1]


def test_unreadable_says_are_left_out():
    assert saying.parse(None) == saying.parse("x") == saying.parse([{"k": "nope", "what": "x"}, 3, {"k": "where"}]) == []
