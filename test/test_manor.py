"""山庄命案（worlds/manor.json + content/manor）。
前半不连 Neo4j：线索对得上、谜底没写进别人的提示词。后半要 Neo4j（会清空并重建测试库）：
密室的机关要先查出时辰才拨得动，指认要说得出手法、拿得出证据。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ME, KILLER = "Quill", "Lorn"
RULES = (Path(__file__).resolve().parents[1] / "content/manor/rules/case.pl").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def bp():
    from director import load_world

    return load_world("manor")


def test_only_the_detective_thinks_with_the_llm(bp):
    brains = {p.name: p.brain for p in bp.persons if p.role != "player"}
    assert brains.pop(ME) == "llm"
    assert len(brains) == 6 and set(brains.values()) == {"routine"}


def test_every_fact_of_the_case_can_be_found(bp):
    facts, places = {f.name: f for f in bp.facts}, {x.name for x in bp.locations}
    shown = {f for i in bp.items for f in (i.teaches or {}).get("facts", [])}
    assert shown <= set(facts)
    assert not [n for n, f in facts.items() if n not in shown and not f.known_by]
    assert all(set((i.teaches or {}).get("places", [])) <= places for i in bp.items)
    assert not [n for n in facts if f"'{n}'" in RULES and n not in shown and not facts[n].known_by]


def test_nothing_the_others_read_or_know_says_who_did_it(bp):
    others = [json.dumps([p.background, p.goal, p.personality]) for p in bp.persons if p.name != KILLER]
    told = [f.text for f in bp.facts] + [i.description for i in bp.items] + [bp.premise]
    assert not [t for t in others + told if KILLER in t and "murderer" in t.lower()]


def test_every_name_and_text_has_a_translation(bp):
    zh = json.loads((Path(__file__).resolve().parents[1] / "lang/zh/worlds/manor.json").read_text(encoding="utf-8"))
    need = [x.name for x in [*bp.locations, *bp.persons, *bp.items]]
    need += [x.description for x in [*bp.locations, *bp.items]] + [f.text for f in bp.facts] + [bp.title, bp.premise]
    assert not [n for n in need if n not in zh]


def test_a_told_fact_counts_whatever_language_it_was_told_in(monkeypatch):
    import knowledge
    import npc_knowledge as nk

    monkeypatch.setattr(nk, "person_knows_fact", lambda *_a: False)
    monkeypatch.setattr(knowledge, "learn_facts", lambda _w, _me, names, source="": list(names))
    kb = nk.NpcKnowledge("Pike", facts=[nk.Clue("fact", "PikeSawLorn", "At ten to eleven Pike saw Lorn on the stairs.")])
    lines = [{"speaker": "Pike", "text": "十点五十，我看见洛恩医生从酒窖上来。"}]

    def learned(told):
        return nk.transfer_facts_from_dialogue(object(), "Pike", ME, lines, knowledge=kb, told=told)

    assert learned(["PikeSawLorn", "SomethingMadeUp"]) == ["PikeSawLorn"]
    assert learned(None) == []


# ---------- 要 Neo4j ----------

@pytest.fixture
def manor(world, bp):
    from director import build_from_blueprint

    build_from_blueprint(world, bp, clear=True)
    return world


def _put(world, who, place):
    world.run_query("MATCH (p:Person {name: $w})-[r:LOCATED_AT]->() MATCH (l:Location {name: $l}) DELETE r "
                    "CREATE (p)-[:LOCATED_AT]->(l) REMOVE p.x, p.y", w=who, l=place)


def _learn(world, *facts):
    from knowledge import learn_facts

    learn_facts(world, ME, facts)


def _prop(world, name, prop):
    return world.run_query(f"MATCH (n {{name: $n}}) RETURN n.{prop} AS v", n=name)[0]["v"]


def _do(world, action, **kw):
    from registry import get_registry
    from relations import consequences

    ok, why = get_registry().execute(world, action, **kw)
    return ok, why, (consequences(world, ME, action, kw) or {}) if ok else {}


def _accuse(world, who):
    place = world.run_query("MATCH (:Person {name: $w})-[:LOCATED_AT]->(l) RETURN l.name AS l", w=who)[0]["l"]
    _put(world, ME, place)
    return _do(world, "accuse", c=ME, w=who, l=place)


def test_the_map_has_the_secret_way_shut(manor):
    shut = {frozenset((r["a"], r["b"])) for r in manor.run_query(
        "MATCH (a:Location)-[:LOCKED_ADJACENT_TO]->(b:Location) RETURN a.name AS a, b.name AS b")}
    assert shut == {frozenset(x) for x in (("Study", "Passage"), ("Passage", "Cellar"), ("Library", "Strongroom"))}


def test_the_clock_needs_the_founding_hour(manor):
    _put(manor, ME, "Study")
    ok, why, _ = _do(manor, "interact", c=ME, target="StudyClock", option="set")
    assert not ok and "hour" in why and _prop(manor, "Bookcase", "locked")
    _learn(manor, "FoundingHour")
    ok, why, _ = _do(manor, "interact", c=ME, target="StudyClock", option="set")
    assert ok, why
    assert not _prop(manor, "Bookcase", "locked")


def test_nobody_is_accused_before_the_bolted_room_is_explained(manor):
    ok, why, _ = _accuse(manor, KILLER)
    assert not ok and "bolted" in why


def test_the_wrong_name_the_thin_case_and_the_closed_case(manor):
    _learn(manor, "HowTheKillerLeft")
    ok, _, out = _accuse(manor, "Victor")
    assert ok and "doesn't hold up" in " ".join(out.get("notes") or [])
    assert _prop(manor, ME, "wrong_accusations") == 1 and not _prop(manor, ME, "case_solved")

    ok, why, _ = _accuse(manor, "Victor")
    assert not ok and "already accused" in why, "the same name again needs something new"

    _learn(manor, "LornsMotive")
    ok, _, out = _accuse(manor, KILLER)
    assert ok and "enough proof" in " ".join(out.get("notes") or []) and not _prop(manor, ME, "case_solved")

    _learn(manor, "PikeSawLorn")
    ok, _, out = _accuse(manor, KILLER)
    assert ok and _prop(manor, ME, "case_solved") and _prop(manor, "Assistant", "case_solved")
    assert not _accuse(manor, KILLER)[0]


def test_only_who_is_on_the_case_can_accuse(manor):
    from registry import get_registry

    _put(manor, "Barrow", "GuestRoom")
    ok, why = get_registry().execute(manor, "accuse", c="Barrow", w=KILLER, l="GuestRoom")
    assert not ok and "investigating" in why


def test_the_case_notes_hold_what_the_detective_found_and_nothing_else(manor):
    from rulebook import context

    before = "\n".join(context(manor, ME))
    assert "Not questioned yet" in before and "HOW the killer got out" in before and "Passage" not in before
    _learn(manor, "WindowLatched", "HowTheKillerLeft")
    after = "\n".join(context(manor, ME))
    assert "latched on the inside" in after and "Now WHO" in after
    assert not [t for t in context(manor, "Pike") if "CASE NOTES" in t]


def test_what_is_still_to_look_into_is_only_what_she_came_across(manor):
    from inquiry import leads

    _put(manor, ME, "Study")
    _learn(manor, "TheCase")
    manor.run_query("MATCH (p:Person {name: $n}), (l:Location {name: 'Study'}) MERGE (p)-[:VISITED]->(l)", n=ME)
    steps = leads(manor, ME)
    assert steps[0]["target_entity"] == "read"
    assert steps[0]["args"][0] in {"Body", "BrokenBolt", "StudyWindow", "GutteredCandle", "StudyClock"}
    assert "DustyFootprints" not in json.dumps(steps)
    assert not [s for s in steps if s["target_entity"] == "accuse"], "nothing is concluded yet"
    assert leads(manor, KILLER) == [], "no question on their mind"


def test_accusing_someone_elsewhere_starts_with_the_walk(manor):
    from goal_feasibility import assess_goal
    from knowledge import observe

    _learn(manor, "HowTheKillerLeft")
    _put(manor, ME, "GuestRoom")
    observe(manor, ME, "GuestRoom", places=True)
    _put(manor, ME, "Hall")
    res = assess_goal(manor, ME, {"goal": "Perform action", "target_entity": "accuse", "args": [KILLER], "source": "llm"})
    assert res.ok, res.reason
    assert [s[0] for s in res.plan] == ["move", "accuse"]


@pytest.mark.parametrize("said", ["Doctor Lorn", "洛恩医生"])
def test_a_title_before_the_name_is_still_that_person(manor, said):
    import game_lang
    from decision_goals import to_internal

    game_lang.set_world("manor")
    try:
        if not said.isascii():
            said = game_lang.glossary("zh")[KILLER] + "医生"
        out = to_internal({"final_goal": "Do", "target_entity": "accuse", "args": [said],
                           "when_done": [{"op": "person_at", "person": said, "location": "GuestRoom"}]}, world=manor, me=ME)
        assert out["target_entity"] == "accuse" and out["args"] == [KILLER]
        assert out["when_done"][0]["person"] == KILLER
    finally:
        game_lang.set_world("")


def _loop(world, mode):
    from agent_profile import AgentProfile
    from game_loop import GameLoop

    loop = GameLoop(world, verbose=False, plan_workers=1)
    loop.mode = mode
    loop.add_agent(AgentProfile.from_world(world, ME), force_mock=mode != "llm")
    return loop, loop.get_agent_state(ME)


def test_what_lies_in_a_room_never_seen_is_no_hint(manor):
    from knowledge import filter_snapshot, load_known_snapshot, load_knowledge, know_places

    know_places(manor, ME, ["Passage", "Garden"])
    know = load_knowledge(manor, ME)
    seen = filter_snapshot(load_known_snapshot(manor, ME, know), ME, know)
    assert "Passage" in seen.objects and "DustyFootprints" not in seen.objects


def test_a_step_turned_down_waits_for_something_new(manor):
    loop, state = _loop(manor, "voice")
    step = ("interact", [ME, "StudyClock", "set"])
    state.current_plan, state.plan_index = [step], 0
    loop._note_refused(state)
    assert loop._would_be_refused(state, [("move", [ME, "Hall", "Study"]), step])
    _learn(manor, "FoundingHour")
    assert not loop._would_be_refused(state, [step])


def test_a_greeting_is_not_a_question(manor):
    import asking

    loop, _ = _loop(manor, "voice")
    loop._note_asked(ME, "Barrow", tagged=True)
    assert not _prop(manor, ME, "asked_people")
    asking.set_topic(manor, ME, "Barrow", "the night of the murder", now=0.0, about="murder_night")
    loop._note_asked(ME, "Barrow", tagged=True)
    assert _prop(manor, ME, "asked_people") == ["Barrow"]


def test_a_witness_asked_about_that_night_tells_what_they_know(manor):
    from talk_tags import answers

    told = [m for m in answers(manor, "Clara", ME, "murder_night") if m["act"] == "tell"]
    assert [m["about"] for m in told] == ["ClarasWill", "VictorAsleep"]


def test_she_acts_on_her_own_conclusion_and_not_twice_on_the_same_facts(manor):
    import inquiry

    _learn(manor, "HowTheKillerLeft", "QuarrelAtTen")
    inquiry.adopt(manor, ME, {"answer": "Victor", "because": ["QuarrelAtTen"], "sure": False, "why": "", "look_into": [],
                              "facts": 2, "final": False}, now=0.0)
    assert not [s for s in inquiry.leads(manor, ME) if s["target_entity"] == "accuse"], "only a suspicion"
    inquiry.adopt(manor, ME, {"answer": "Victor", "because": ["QuarrelAtTen", "HowTheKillerLeft"], "sure": True, "why": "",
                              "look_into": [], "facts": 2, "final": False}, now=0.0)
    first = inquiry.leads(manor, ME)[0]
    assert (first["target_entity"], first["args"]) == ("accuse", ["Victor"]), "right or wrong, it is hers"
    place = manor.run_query("MATCH (:Person {name: 'Victor'})-[:LOCATED_AT]->(l) RETURN l.name AS l")[0]["l"]
    ok, _, _ = _accuse(manor, "Victor")
    inquiry.acted(manor, ME, "accuse", [ME, "Victor", place], ok, "It doesn't hold up")
    _learn(manor, "LornsMotive", "PikeSawLorn")
    assert not [s for s in inquiry.leads(manor, ME) if s["target_entity"] == "accuse"], "not before thinking again"
    assert _accuse(manor, KILLER)[0] and not inquiry.question(manor, ME)[0], "the question is answered"
    assert inquiry.leads(manor, ME) == [] and inquiry.due(manor, ME, now=9.0) == ""
