"""疑问和结论（agent/inquiry.py）：跟哪个案子无关，谁心里挂着个问题都一样。"""

from __future__ import annotations

import json

import pytest

import inquiry

ME = "Nora"
FACTS = [{"name": "Mud", "text": "Mud on the boots."}, {"name": "Rain", "text": "It rained."}]
KNOWN = {"people": {"Lia", "Max"}, "things": {"Boots": {}}, "places": {"Mill"}, "person": {}}


@pytest.mark.parametrize("raw, answer, sure", [
    ({"answer": "Lia", "because": ["Mud", "Rain"], "sure": True}, "Lia", True),
    ({"answer": "Doctor Max", "because": ["mud", "Rain", "Invented"], "sure": True}, "Max", True),
    ({"answer": "Mill", "because": ["Mud"], "sure": True}, "Mill", False),  # 只凭一件事不算有把握
    ({"answer": None, "look_into": ["Boots", "Nowhere"]}, "", False),
])
def test_an_answer_is_checked_against_what_is_known(raw, answer, sure):
    got, why = inquiry.clean(raw, KNOWN, FACTS, [])
    assert got and not why and (got["answer"], got["sure"]) == (answer, sure)
    assert set(got["because"]) <= {"Mud", "Rain"} and set(got["look_into"]) <= {"Boots"}


@pytest.mark.parametrize("raw", [{"answer": "Zed", "because": ["Mud"]}, {"answer": "Lia", "because": ["Invented"]},
                                 {"answer": "Max", "because": ["Mud"]}, None])
def test_what_does_not_hold_together_is_sent_back(raw):
    got, why = inquiry.clean(raw, KNOWN, FACTS, ["Max"])
    assert got is None and why


@pytest.fixture
def star(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("lab_star_room"), clear=True)
    world.run_query("MATCH (p:Person {name: $n}) SET p.question = 'Who keeps the star lamp?'", n=ME)
    return world


def _told(world, *texts):
    from knowledge import add_fact, learn_facts

    names = [f"Told{i}" for i in range(len(texts))]
    for n, t in zip(names, texts):
        add_fact(world, n, t)
    learn_facts(world, ME, names)
    return names


def test_anyone_with_a_question_thinks_when_there_is_news(star, monkeypatch):
    import llm_router

    names = _told(star, "One.", "Two.", "Three.", "Four.", "Five.")
    who = star.run_query("MATCH (p:Person) WHERE p.name <> $n RETURN p.name AS n ORDER BY n", n=ME)[0]["n"]
    asked = []

    def model(prompt, **_k):
        asked.append(prompt)
        return json.dumps({"answer": who, "because": names[:2], "sure": True, "why": "it fits"})

    monkeypatch.setattr(llm_router, "invoke_primary", model)
    import ambition

    known = ambition.known(star, ME)
    monkeypatch.setattr(ambition, "known", lambda *_a: {**known, "people": {who}})
    assert inquiry.due(star, ME, now=0.0)
    got = inquiry.think(star, ME)
    assert "Who keeps the star lamp?" in asked[0] and "Three." in asked[0]
    assert "none of the facts" in asked[1], "facts that never mention the answer are sent back once"
    assert "Suspects" in inquiry.adopt(star, ME, got, now=0.0), "the first idea is not yet a conclusion"
    assert any(who in x for x in inquiry.lines(star, ME))
    assert not inquiry.due(star, who, now=0.0), "no question, nothing to think about"


def test_an_idea_becomes_a_conclusion_when_it_still_holds_after_more_news(star, monkeypatch):
    import ambition
    import llm_router

    names = _told(star, "Lia has the lamp oil.", "Lia was at the mill.")
    known = ambition.known(star, ME)
    monkeypatch.setattr(ambition, "known", lambda *_a: {**known, "people": {"Lia"}})
    monkeypatch.setattr(inquiry, "_open_ends", lambda *_a: [{"about": "Mill"}])
    monkeypatch.setattr(llm_router, "invoke_primary",
                        lambda *_a, **_k: json.dumps({"answer": "Lia", "because": names, "sure": True}))
    first = inquiry.think(star, ME)
    assert first["answer"] == "Lia" and not first["sure"]
    inquiry.adopt(star, ME, first, now=0.0)
    assert inquiry.think(star, ME)["sure"]
