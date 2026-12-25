"""办不到时，直接去找她知道能办到的人（agent/asking.py who_can）：谁拿着、谁会做、是谁的；不知道有谁才去打听。
在 Neo4j 测试库上跑（lab_star_room 世界）。"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from test_purpose import _hand, _knows_door, town  # noqa: F401
from test_star_room import bp  # noqa: F401


def _knows(world, who, item, holder):
    world.run_query("MATCH (p:Person {name: $p}), (i:Item {name: $i}) MERGE (p)-[r:KNOWS]->(i) "
                    "SET r.holder = $h, r.loc = null, r.t = 1.0", p=who, i=item, h=holder)
    world.run_query("MATCH (p:Person {name: $p}), (h:Person {name: $h})-[:LOCATED_AT]->(l) "
                    "MERGE (p)-[s:LAST_SAW]->(h) SET s.loc = l.name, s.t = 1.0 MERGE (p)-[:KNOWS]->(l)", p=who, h=holder)
    world.run_query("MATCH (p:Person {name: $p}), (l:Location) MERGE (p)-[:KNOWS]->(l)", p=who)  # 认识路


def _fail(world, who, goal):
    import goal_planner

    res = goal_planner.plan_for_goal(world, who, goal)
    assert not res.success
    return res


def _helpers(res):
    return [(g["what"], g["cond"].get("item") or g["cond"].get("entity")) for g in res.gaps if g["kind"] == "helper"]


def _stand_with(world, who, other):
    world.run_query("MATCH (p:Person {name: $p})-[r:LOCATED_AT]->(), (:Person {name: $o})-[:LOCATED_AT]->(l) "
                    "DELETE r CREATE (p)-[:LOCATED_AT]->(l)", p=who, o=other)


KEY = {"goal": "Collect item", "target_entity": "BrassKey"}


def test_she_goes_to_whoever_she_saw_with_it(town):
    import goal_planner
    import leads

    _hand(town, "BrassKey", "Tess")
    _knows(town, "Nora", "BrassKey", "Tess")
    res = _fail(town, "Nora", KEY)
    assert _helpers(res) == [("Tess", "BrassKey")]
    [step, *_] = leads.goals(res.gaps)
    assert (step["ask_from"], step["method"]) == ("Tess", "ask_help")
    assert not any(g["goal"] == "Gain information" for g in leads.goals(res.gaps)), "no asking around for it"
    got = goal_planner.plan_for_goal(town, "Nora", step)  # 离得远：先走过去，托的事在大纲里
    assert got.success and {a for a, _ in got.plan} == {"move"} and got.outline == ["ask_help at Garden", "await_deal"]
    assert got.plan[-1][1][-1] == "Garden"
    _stand_with(town, "Nora", "Tess")
    got = goal_planner.plan_for_goal(town, "Nora", step)
    assert got.success and [a for a, _ in got.plan] == ["ask_help", "await_deal"] and got.plan[0][1][1] == "Tess"


def test_who_has_it_is_not_told_if_she_never_saw(town):
    _hand(town, "BrassKey", "Tess")
    res = _fail(town, "Nora", KEY)
    assert _helpers(res) == [] and "Tess" not in str(res.error)
    _knows(town, "Nora", "BrassKey", "Milo")  # 以为在 Milo 手上：去找 Milo，不说破
    res = _fail(town, "Nora", KEY)
    assert _helpers(res) == [("Milo", "BrassKey")] and "held by Tess" not in str(res.error)


def test_what_opens_the_way_is_asked_of_who_has_it(town):
    """想进图书馆：门锁着，缺的是钥匙，钥匙在 Tess 手上。"""
    _hand(town, "BrassKey", "Tess")
    _knows(town, "Nora", "BrassKey", "Tess")
    _knows_door(town, "Nora", "LibraryDoor", True)
    res = _fail(town, "Nora", {"goal": "Go to location", "target_entity": "Library"})
    assert ("Tess", "BrassKey") in _helpers(res)


def test_after_a_no_she_asks_around_again(town):
    import asking

    _hand(town, "BrassKey", "Tess")
    _knows(town, "Nora", "BrassKey", "Tess")
    asking.note_refused(town, "Nora", "Tess", "BrassKey", now=0)
    assert _helpers(_fail(town, "Nora", KEY)) == []


def test_talking_to_the_right_person_about_it_is_that_step(town):
    import asking
    import leads

    gap = {"kind": "helper", "what": "Tess", "why": "has BrassKey", "for": [],
           "cond": {"op": "has_item", "person": "@self", "item": "BrassKey"}}
    step = asking.step(gap)
    talk = {"goal": "Gain information", "target_entity": "Tess", "topic": "whether I can have the brass key"}
    assert leads.same_step(step, talk) and leads.same_step(step, step)
    assert not leads.same_step(step, dict(talk, topic="the weather"))
    assert not leads.same_step(step, dict(talk, target_entity="Milo"))
    assert "Get BrassKey with method 'ask' from Tess" in leads.choices([gap])
    door = dict(gap, cond={"op": "prop_eq", "entity": "Mill", "label": "Item", "prop": "powered", "value": True})
    assert "Talk Tess, topic \"ask for help: Mill powered\"" in leads.choices([door])


@pytest.mark.parametrize("terms, agreed", [
    ([{"kind": "give", "by": "Tess", "for": "Nora", "what": "brass key"}], True),
    ([{"kind": "give", "by": "Tess", "for": "Nora", "what": "silver key"}], False)])
def test_a_yes_to_the_named_thing_is_a_deal_she_waits_for(town, terms, agreed):
    import asking
    import contract_types
    import deals

    _hand(town, "BrassKey", "Tess")
    goal = contract_types.goal_text([{"op": "has_item", "person": "Nora", "item": "BrassKey"}])
    deal = deals.make(town, ["Nora", "Tess"], terms, now=5)
    assert deal
    assert bool(asking.deal_from_talk(town, "Nora", "Tess", asking.thing_of(goal), since=1, goal=goal)) is agreed


def test_lent_means_go_and_get_it(town):
    """肯借：不再托一遍，照规则去跟主人拿。"""
    import asking
    import deals
    import goal_planner

    _hand(town, "BrassKey", "Tess")
    town.run_query("MATCH (p:Person {name: 'Tess'}), (i:Item {name: 'BrassKey'}) MERGE (p)-[:OWNS]->(i)")
    _knows(town, "Nora", "BrassKey", "Tess")
    gap = {"what": "Tess", "why": "", "cond": {"op": "has_item", "person": "@self", "item": "BrassKey"}}
    deals.make(town, ["Nora", "Tess"], [
        {"kind": "lend", "by": "Tess", "for": "Nora", "item": "BrassKey"},
        {"kind": "do", "by": "Nora", "for": "Tess", "do": {"do": "go", "what": "Library"}}], now=5)
    assert asking.lent(town, "Nora", [gap["cond"]])
    got = goal_planner.plan_for_goal(town, "Nora", asking.step(gap))
    assert got.success and got.outline == ["ask_for Tess at Garden"] and got.plan[-1][1][-1] == "Garden"
    _stand_with(town, "Nora", "Tess")
    got = goal_planner.plan_for_goal(town, "Nora", asking.step(gap))
    assert got.success and [a for a, _ in got.plan][-1] == "ask_for"


def test_who_is_asked_knows_he_has_it(town):
    import asking

    _hand(town, "BrassKey", "Tess")
    note = asking.asked_note(town, "Tess", "Nora", {"kind": "BrassKey", "ask": '[{"op":"has_item","person":"Nora","item":"BrassKey"}]'})
    assert "You have BrassKey on you" in note
    assert "on you" not in asking.asked_note(town, "Milo", "Nora", {"kind": "BrassKey", "ask": '[{"op":"has_item","person":"Nora","item":"BrassKey"}]'})


def test_handed_over_on_the_spot_there_is_nothing_to_wait_for(town):
    import asking
    import contract_types
    from game_loop import AgentState, GameLoop

    lp = GameLoop.__new__(GameLoop)
    lp.world, lp.sim_time, lp.verbose, lp.force_mock = town, 10.0, False, False
    logged = []
    lp._log = lambda state, kind, text, **d: logged.append(text)
    lp._start_next_step = lambda s, instant=False: None
    state = AgentState(agent=NS(name="Nora", location="Garden"))
    ask = contract_types.goal_text([{"op": "has_item", "person": "Nora", "item": "BrassKey"}])
    state.current_plan = [("ask_help", ["Nora", "Tess", ask]), ("await_deal", ["Nora", "Tess", ask])]
    lp._ask_step(state, "ask_help", ["Nora", "Tess", ask])
    assert "ask them to get you BrassKey" in asking.topic_line(town, "Nora", "Tess")
    _hand(town, "BrassKey", "Nora")
    state.plan_index = 1
    lp._after_talk(state, "Tess", [])
    assert logged[-1] == "Tess gave you BrassKey" and len(state.current_plan) == 1 and not state.asked_no


@pytest.mark.parametrize("opening", ["topic", "favor"])
def test_i_ll_give_it_to_you_becomes_a_promise_he_can_keep(town, monkeypatch, opening):
    """跑出来的：「银钥匙在这儿，我给你」被当成了不肯。现在记成约定，他的清单上就有这件事，排得出交给她的一步。"""
    import agreements
    import asking
    import contract_types
    import decision_model
    import dialogue_service as ds
    import goal_planner
    import todos

    _hand(town, "SilverKey", "Hanna")
    town.run_query("MATCH (p:Person)-[r:LOCATED_AT]->() WHERE p.name IN ['Nora', 'Hanna'] DELETE r "
                   "WITH DISTINCT p MATCH (l:Location {name: 'Market'}) MERGE (p)-[:LOCATED_AT]->(l)")
    ask = contract_types.goal_text([{"op": "has_item", "person": "Nora", "item": "kind:silver_key"}])
    talk = {"source": "llm", "lines": [{"speaker": "Nora", "text": "把银钥匙给我好吗？"},
                                       {"speaker": "Hanna", "text": "银钥匙在这儿，我给你。不过星室门在哪？"}]}
    if opening == "topic":
        asking.set_topic(town, "Nora", "Hanna", "get me silver_key", now=1, ask=ask, kind="silver_key")
    else:
        talk["speaker_favor"] = {"item": "silver_key", "why": "I need it", "reward": ""}
    monkeypatch.setattr(decision_model, "available", lambda: True)
    monkeypatch.setattr(decision_model, "yes_prob", lambda t, q: 0.99 if "for this: silver key" in q else 0.4)
    monkeypatch.setattr(agreements, "_invoke", lambda prompt: '{"deals": [{"terms": '
                        '[{"step": 1, "by": "Hanna", "gives": "silver key", "count": 1}]}]}')
    ds._keep_agreements(town, None, talk, "Nora", "Hanna", "Market")
    assert asking.deal_from_talk(town, "Nora", "Hanna", "silver_key", since=-1, goal=ask)
    [todo] = [t for t in todos.load(town, "Hanna") if t.get("for") == "Nora"]
    got = goal_planner.plan_for_goal(town, "Hanna", todos.goal_of(todo))
    assert got.success and any("Nora" in args for _, args in got.plan), got.error


def test_right_after_a_no_she_is_told_that_not_that_it_cant_be_done(town):
    import asking

    _hand(town, "BrassKey", "Tess")
    _knows(town, "Nora", "BrassKey", "Tess")
    step = asking.step({"what": "Tess", "why": "", "cond": {"op": "has_item", "person": "@self", "item": "BrassKey"}})
    asking.note_refused(town, "Nora", "Tess", "BrassKey", now=1e9)
    err = str(_fail(town, "Nora", step).error)
    assert "Tess didn't agree to help with BrassKey" in err and "can't be done here" not in err


def test_asking_in_chinese_counts_as_asking(town, monkeypatch):
    """跑出来的：诺拉说的是「银钥匙」，汉娜要给她送 silver_key，被当成了没人要过。"""
    import game_lang
    import todos

    monkeypatch.setattr(game_lang, "_current", "zh")
    monkeypatch.setattr(game_lang, "_world_id", "lab_star_room")
    heard = ["现在需要你帮我把银钥匙拿来。"]
    for word in ("kind:silver_key", "silver_key", "SilverKey"):
        assert todos.asked_for(town, "Hanna", "Nora", word, heard), word
    assert not todos.asked_for(town, "Hanna", "Nora", "kind:star_lens", heard)
    monkeypatch.setattr(game_lang, "_current", "en")
    assert not todos.asked_for(town, "Hanna", "Nora", "kind:silver_key", heard)
