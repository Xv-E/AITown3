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


def test_a_witness_asked_about_that_night_tells_what_they_know(manor):
    from talk_tags import answers

    told = [m for m in answers(manor, "Clara", ME, "murder_night") if m["act"] == "tell"]
    assert [m["about"] for m in told] == ["ClarasWill", "VictorAsleep"]


def test_in_voice_mode_what_the_model_said_is_what_was_told(manor, monkeypatch):
    """voice 里大模型替证人答：说了什么算什么，不再由规则把他知道的全倒出来；没说上话的才照实告诉。"""
    import asking
    import leads

    told = []
    monkeypatch.setattr(leads, "tell_all", lambda _w, speaker, *_a, **_k: told.append(speaker) or [])
    loop, state = _loop(manor, "voice")
    for lines, want in (([{"speaker": ME, "text": "What did you see?"}, {"speaker": "Clara", "text": "Nothing."}], []), ([], ["Clara"])):
        asking.set_topic(manor, ME, "Clara", "the night of the murder", now=0.0, about="murder_night")
        loop._after_talk(state, "Clara", lines)
        assert told == want




def test_a_goal_can_end_in_doing_something(manor):
    import ambition
    import todos

    know = ambition.known(manor, ME)
    know["people"] |= {"Victor"}
    stage, why = ambition.clean({"of": ME, "state": "does", "value": "accuse", "args": ["victor"]}, know)
    assert not why and ambition.text(stage) == "Quill · does · accuse Victor"
    assert ambition.clean({"of": ME, "state": "does", "value": "accuse", "args": ["Nobody"]}, know)[0] is None
    assert ambition.clean({"of": ME, "state": "does", "value": "accuse"}, know)[0] is None
    assert ambition.clean({"of": ME, "state": "does", "value": "fly"}, know)[0] is None
    assert ambition.clean({"of": "Victor", "state": "does", "value": "accuse", "args": [ME]}, know)[0] is None

    ambition.adopt(manor, ME, {"want": "Name the murderer", "why": "", "stages": [stage]}, now=0.0)
    goal = todos.load(manor, ME)[0]["goal"]
    assert (goal["goal"], goal["target_entity"], goal["args"]) == ("Perform action", "accuse", ["Victor"])
    assert ambition.advance(manor, ME, now=1.0) == "", "not done yet"
    ambition.did(manor, ME, "accuse", [ME, "Clara", "Hall"], "no")
    assert ambition.advance(manor, ME, now=1.0) == "", "that was someone else"
    ambition.did(manor, ME, "accuse", [ME, "Victor", "Hall"], "It doesn't hold up")
    assert ambition.advance(manor, ME, now=2.0).startswith("Goal reached")
    assert "It doesn't hold up" in ambition._prompt(manor, ME, know, "", []), "she remembers how it went"


def test_an_action_turned_down_is_thought_over_and_one_already_done_is_not_waited_for(manor):
    import ambition
    import intents
    from registry import get_registry

    accuse = {"of": ME, "state": "does", "value": "accuse", "args": ["Victor"]}
    ambition.adopt(manor, ME, {"want": "w", "why": "", "stages": [accuse]}, now=0.0)
    late = ambition.ASK_AGAIN + 1
    assert ambition.due(manor, ME, now=late) == ""
    intents.park(manor, ME, ambition.goal_of(manor, ME, accuse), missing="you can't say how the killer got out", now=1.0)
    assert ambition.due(manor, ME, now=2.0) == "", "not over and over"
    assert "how the killer got out" in ambition.due(manor, ME, now=late)

    read = {"of": ME, "state": "does", "value": "read", "args": ["CaseLetter"]}
    assert not ambition.met(manor, ME, read)
    here = manor.run_query("MATCH (:Person {name: $n})-[:LOCATED_AT]->(l) RETURN l.name AS l", n=ME)[0]["l"]
    ok, why = get_registry().execute(manor, "read", c=ME, b="CaseLetter", l=here)
    assert ok, why
    assert ambition.met(manor, ME, read)


def test_what_is_closely_linked_is_warmer_and_a_crowd_says_little(manor):
    import leads

    _learn(manor, "TheCase", "HowTheKillerLeft", "ClockOpensTheBookcase")
    hot = leads.heat(manor, ME, ["Location:Passage"])
    assert hot["Location:Passage"] == 1.0
    assert hot["Item:Bookcase"] > hot["Item:StudyClock"] > 0, "the clock is linked through the bookcase"
    assert hot["Location:Study"] > hot["Person:Clara"] > 0, "one of six in the same sentence"
    assert "Item:DoctorsCoat" not in hot, "she never heard of it"
    assert leads.heat(manor, ME, []) == {}


def test_a_goal_can_be_to_ask_someone(manor):
    import ambition
    import todos

    know = ambition.known(manor, ME)
    know["people"] |= {"Clara"}
    know["places"] |= {"Study"}
    stage, why = ambition.clean({"of": ME, "state": "asks", "value": "clara", "about": "study"}, know)
    assert not why and ambition.text(stage) == "Quill · asks · Clara about Study"
    assert ambition.clean({"of": ME, "state": "asks", "value": "Clara", "about": "Moon"}, know)[0] is None
    assert ambition.clean({"of": ME, "state": "asks", "value": ME, "about": "Study"}, know)[0] is None
    assert ambition.clean({"of": "Clara", "state": "asks", "value": ME, "about": "Study"}, know)[0] is None

    ambition.adopt(manor, ME, {"want": "Hear Clara out", "why": "", "stages": [stage]}, now=0.0)
    goal = todos.load(manor, ME)[0]["goal"]
    assert (goal["goal"], goal["target_entity"], goal["about"]) == ("Gain information", "Clara", "node:Study")
    ambition.asked(manor, ME, "Clara", "node:Garden")
    assert ambition.advance(manor, ME, now=1.0) == "", "that was about something else"
    ambition.asked(manor, ME, "Clara", "node:Study")
    assert ambition.advance(manor, ME, now=2.0).startswith("Goal reached")


def test_with_nowhere_new_to_go_nobody_walks_back_and_forth(manor):
    import profile_planner

    manor.run_query("MATCH (p:Person {name: $n}), (l:Location) MERGE (p)-[:VISITED]->(l) MERGE (p)-[:KNOWS]->(l)", n=ME)
    first = profile_planner._pick_explore(manor, ME, prefer_unvisited=True)["target_entity"]
    _put(manor, ME, first)
    assert profile_planner._pick_explore(manor, ME, prefer_unvisited=True)["target_entity"] == first


def test_a_step_refused_on_the_spot_waits_for_something_new(manor):
    """拨钟要先知道建馆的时刻：被挡回来以后不再一遍遍试，学到新的事才再试。"""
    import ambition
    from knowledge import know_places, observe

    loop, state = _loop(manor, "voice")
    _put(manor, ME, "Study")
    _learn(manor, "ClockOpensTheBookcase")
    observe(manor, ME, "Study", places=True)
    know_places(manor, ME, ["Study", "Passage"])
    door = {"of": "Bookcase", "state": "locked", "value": False}
    ambition.adopt(manor, ME, {"want": "Open it", "why": "", "stages": [door]}, now=0.0)
    res = loop._resume_intent(state)
    assert res and [s[1][1] for s in res.plan] == ["StudyClock"]
    state.last_goal, state.current_plan, state.false_starts = dict(res.goal_data), list(res.plan), 9
    from game_loop import _goal_key

    state.false_start_of = _goal_key(state.last_goal)
    loop._failure_replan(state, reason="You don't know the hour")
    assert loop._resume_intent(state) is None
    assert ambition._in_the_way(manor, ME, ambition.load(manor, ME))["missing"] == "You don't know the hour"
    _learn(manor, "FoundingHour")
    assert loop._resume_intent(state) is not None


def test_a_later_step_waits_its_turn_only_behind_one_that_tells_something_new(manor, monkeypatch):
    """「去看脚印，再指认」现在还指认不了也留着；「干活，再指认」补不上缺的，照旧退回并说为什么。"""
    import json

    import ambition
    import llm_router

    _learn(manor, "TheCase")
    _put(manor, "Lorn", "Garden")
    manor.run_query("MATCH (a:Person {name: $me}), (b:Person {name: 'Lorn'}) MERGE (a)-[:LAST_SAW {loc: 'Garden', t: 0.0}]->(b)", me=ME)
    asked, said = [], []
    monkeypatch.setattr(llm_router, "invoke_primary", lambda p, **_k: (asked.append(p), json.dumps({"goal": "g", "stages": said.pop(0)}))[1])
    monkeypatch.setattr(ambition, "_hopeless", lambda _w, _me, s, _e: "not yet" if s["value"] == "accuse" else "")
    accuse = {"of": ME, "state": "does", "value": "accuse", "args": ["Lorn"]}
    read = {"of": ME, "state": "does", "value": "read", "args": ["CaseLetter"]}
    said += [[{"of": ME, "state": "work"}, accuse], [read, accuse]]
    got = ambition.think(manor, ME, "x")
    assert [s["value"] for s in got["stages"]] == ["read", "accuse"]
    assert "not yet" in asked[1]


def test_the_rules_go_on_until_there_are_as_many_as_wanted(manor, monkeypatch):
    """自己要两件：手上有了一件不算办完，接着去拿第二件。"""
    import ambition
    import knowledge

    monkeypatch.setenv("AITOWN3_AMBITION", "0")  # 大模型不插手：只看规则拿不拿得够
    _put(manor, ME, "Passage")
    knowledge.know_places(manor, ME, ["Passage"])
    ambition.adopt(manor, ME, {"want": "Secure the traces", "why": "", "stages": [
        {"of": ME, "state": "has", "value": "kind:trace", "count": 2}]}, now=0.0)
    loop, _ = _loop(manor, "rules")
    said = ""
    for _ in range(80):
        loop.tick(0.5)
        said = ambition.advance(manor, ME, now=loop.sim_time)
        if said:
            break
    held = manor.run_query("MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item {item_kind: 'trace'}) RETURN count(i) AS n", n=ME)[0]["n"]
    assert (said, held) == ("Goal reached: Secure the traces", 2)


def test_what_can_not_be_done_here_is_not_walked_after_back_and_forth(manor):
    """从钟里拿基石：两样东西各在一处。到了一处就说得出做不成，记在清单上，过一个钟头就换个目标。"""
    import ambition
    import knowledge

    for place in ("Study", "Garden", "Hall", "Courtyard"):
        knowledge.know_places(manor, ME, [place])
        knowledge.observe(manor, ME, place, places=True)
    loop, state = _loop(manor, "voice")
    step = {"of": ME, "state": "does", "value": "take_out", "args": ["StudyClock", "FoundationStone"]}
    ambition.adopt(manor, ME, {"want": "w", "why": "", "stages": [step]}, now=0.0)
    _put(manor, ME, "Study")
    res = loop._resume_intent(state)
    assert res is None
    missing = ambition._in_the_way(manor, ME, ambition.load(manor, ME))["missing"]
    assert "FoundationStone is not here" in missing
    assert ambition.due(manor, ME, now=1.0) == "", "not at once"
    assert missing in ambition.due(manor, ME, now=ambition.NEXT + 1)


def test_with_nothing_in_hand_the_next_goal_is_not_far_off(manor):
    import ambition

    done = {"want": "w", "why": "", "stages": [{"of": ME, "state": "at", "value": "Courtyard"}]}
    ambition.adopt(manor, ME, done, now=0.0)
    assert ambition.load(manor, ME)["done"]
    ambition.adopt(manor, ME, None, now=0.0)  # 想过一次没想出来
    assert ambition.due(manor, ME, now=ambition.NEXT + 1) == "" != ambition.due(manor, ME, now=2 * ambition.NEXT + 1)


def test_the_idle_ask_those_not_asked_yet_and_leave_people_alone_otherwise(manor):
    import ambition
    import leads
    import profile_planner

    _learn(manor, "TheCase", "DoorBrokenIn")
    for who in ("Clara", "Pike"):
        manor.run_query("MATCH (a:Person {name: $me}), (b:Person {name: $w})-[:LOCATED_AT]->(l) "
                        "MERGE (a)-[s:LAST_SAW]->(b) SET s.loc = l.name, s.t = 0.0", me=ME, w=who)
    manor.run_query("MATCH (m {name: 'WorldMeta'}) SET m.sim_time = 400.0")
    assert profile_planner._pick_social(manor, ME) is None, "nothing to find out, nothing to tell"
    ambition.adopt(manor, ME, {"want": "Find out who was in the Study", "why": "", "stages": [
        {"of": ME, "state": "at", "value": "Study"}]}, now=400.0)
    seen = []
    while (goal := profile_planner._pick_social(manor, ME)) and len(seen) < 30:
        seen.append((goal["target_entity"], goal["about"]))
        assert goal["topic"]
        leads.asked(manor, ME, *seen[-1], t=400.0, useful=False)
    assert seen[:2] == [("Clara", "murder_night"), ("Pike", "murder_night")], seen
    assert len(seen) == len(set(seen)) <= 2 * (1 + profile_planner.TOPICS), "each thing once, then no more"


def test_a_plan_that_is_too_long_keeps_what_it_is_for(manor, monkeypatch):
    """步数超了：已经成了的不占名额，还超就省中间的，最后那步（目标本身）留着。"""
    import json

    import ambition
    import knowledge
    import llm_router

    _learn(manor, "TheCase")
    knowledge.know_places(manor, ME, [r["n"] for r in manor.run_query("MATCH (l:Location) RETURN l.name AS n")])
    here = {"of": ME, "state": "at", "value": manor.run_query(
        "MATCH (:Person {name: $n})-[:LOCATED_AT]->(l) RETURN l.name AS l", n=ME)[0]["l"]}
    known = sorted(ambition.known(manor, ME)["places"] - {here["value"]})
    go = [{"of": ME, "state": "at", "value": x} for x in known]
    said = [[here, here, *go[:5]], go[:7]]
    assert len(go) >= 7
    monkeypatch.setattr(llm_router, "invoke_primary", lambda _p, **_k: json.dumps({"goal": "g", "stages": said.pop(0)}))
    monkeypatch.setattr(ambition, "_hopeless", lambda *_: "")
    assert ambition.think(manor, ME, "x")["stages"] == go[:5]
    assert ambition.think(manor, ME, "x")["stages"] == [*go[:4], go[6]]


def test_nobody_goes_visiting_for_want_of_anything_to_do(manor):
    """闲着不专程去找人：熟人很久没见也一样，再爱交朋友也一样。"""
    import profile_planner
    from types import SimpleNamespace

    manor.run_query("MATCH (p:Person {name: $n}), (l:Location) MERGE (p)-[:VISITED]->(l) MERGE (p)-[:KNOWS]->(l)", n=ME)
    manor.run_query("MATCH (a:Person {name: $n}), (b:Person) WHERE b.name <> $n MERGE (a)-[s:LAST_SAW]->(b) SET s.loc = 'Kitchen', s.t = -500.0", n=ME)
    who = SimpleNamespace(name=ME, personality="friendly, social", background="Loves to talk", values=["friends"], parent_goal="")
    assert profile_planner.profile_aware_pick_goal(manor, who)["goal"] in ("Go to location", "Explore unknown location")
