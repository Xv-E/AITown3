"""找人说话、托人办事（agent/asking.py）：话题进开口那句、聊完记下说到没有；托人那一步换成一次真的聊天，
对方答应了就等，不答应就记下、重新规划。不连 Neo4j。"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

TEXT = '[{"item":"kind:stew","op":"has_item","person":"Ada"}]'


class World:
    """人身上的属性（talk_about / asked_no）、谁在哪、开着的约定。"""

    def __init__(self):
        self.props = {}
        self.where = {"Ada": "Yard", "Bea": "Yard", "Cid": "Mill"}
        self.deals = []

    def run_query(self, q, **k):
        if q.startswith("MATCH (p:Person {name: $n}) RETURN p."):
            prop = q.split("RETURN p.")[1].split(" ")[0]
            return [{"v": self.props.get((k["n"], prop))}]
        if q.startswith("MATCH (p:Person {name: $n}) SET p."):
            prop = q.split("SET p.")[1].split(" ")[0]
            self.props[(k["n"], prop)] = k["v"]
            return []
        if "LOCATED_AT]->(l:Location) WHERE p.name <> $me" in q:
            return [{"p": p, "l": l} for p, l in sorted(self.where.items()) if p != k["me"]]
        if "c:Contract {kind: $k, status: 'open'}" in q:
            return [{"d": json.dumps(d)} for d in self.deals]
        return []


@pytest.fixture
def world(monkeypatch):
    import contract_types
    import decision_model
    import inner_life

    monkeypatch.setattr(decision_model, "available", lambda: False)
    monkeypatch.setattr(inner_life, "is_player_name", lambda w, name: False)
    monkeypatch.setattr(contract_types, "patience", lambda w, who="": 300.0)
    return World()


def test_a_topic_goes_into_her_opening_line_and_is_done_once_raised(world):
    import asking

    asking.set_topic(world, "Ada", "Bea", "what the letter says", now=10)
    assert asking.topic_line(world, "Ada", "Cid") == ""  # 不是冲着他的
    assert "about this: what the letter says" in asking.topic_line(world, "Ada", "Bea")
    assert asking.after_talk(world, "Ada", "Cid", [], now=20) == {}
    got = asking.after_talk(world, "Ada", "Bea", [{"speaker": "Ada", "text": "The letter says..."}], now=20)
    assert got["raised"] and not got["kept"] and asking.topic_of(world, "Ada") is None


def test_a_topic_not_raised_is_kept_for_one_more_try(world, monkeypatch):
    import asking
    import decision_model

    monkeypatch.setattr(decision_model, "available", lambda: True)
    monkeypatch.setattr(decision_model, "yes_prob", lambda state, q: 0.1)
    asking.set_topic(world, "Ada", "Bea", "the letter", now=10)
    assert asking.after_talk(world, "Ada", "Bea", [], now=20)["kept"]
    assert asking.topic_of(world, "Ada")["tries"] == 1
    assert not asking.after_talk(world, "Ada", "Bea", [], now=30)["kept"]  # 第二次还没说到：不再惦记
    assert asking.topic_of(world, "Ada") is None


def test_who_can_be_asked_leaves_out_those_who_just_said_no(world):
    import asking

    assert asking.askable(world, "Ada", "stew", now=0) == [("Bea", "Yard"), ("Cid", "Mill")]
    asking.note_refused(world, "Ada", "Bea", "stew", now=0)
    assert asking.askable(world, "Ada", "stew", now=10) == [("Cid", "Mill")]
    assert asking.askable(world, "Ada", "bread", now=10) == [("Bea", "Yard"), ("Cid", "Mill")]  # 别的事照样能托
    assert asking.askable(world, "Ada", "stew", now=400) == [("Bea", "Yard"), ("Cid", "Mill")]  # 过了一阵
    assert asking.askable(world, "Ada", "stew", now=0, only="Cid") == [("Cid", "Mill")]


def test_the_deal_made_in_the_talk_is_the_one_she_waits_for(world):
    import asking

    world.deals = [{"id": "old", "parties": ["Ada", "Bea"], "since": 1,
                    "terms": [{"kind": "goal", "by": "Bea", "for": "Ada", "what": "stew"}]},
                   {"id": "new", "parties": ["Ada", "Bea"], "since": 12,
                    "terms": [{"kind": "goal", "by": "Bea", "for": "Ada",
                               "conditions": [{"op": "has_item", "person": "Ada", "item": "kind:stew"}]}]}]
    assert asking.deal_from_talk(world, "Ada", "Bea", "stew", since=10) == "new"
    assert asking.deal_from_talk(world, "Ada", "Bea", "bread", since=0) == ""
    assert asking.thing_of(TEXT) == "stew"


@pytest.fixture
def loop(world, monkeypatch):
    from game_loop import AgentState, GameLoop

    lp = GameLoop.__new__(GameLoop)
    lp.world, lp.sim_time, lp.verbose = world, 10.0, False
    lp.mode = "rules"
    lp.logged = []
    lp._log = lambda state, kind, text, **d: lp.logged.append((kind, text))
    state = AgentState(agent=NS(name="Ada", location="Yard"))
    state.current_plan = [("ask_help", ["Ada", "Bea", TEXT]), ("await_deal", ["Ada", "Bea", TEXT])]
    started = []
    monkeypatch.setattr(lp, "_start_next_step", lambda s, instant=False: started.append(s.current_plan[s.plan_index]))
    return lp, state, started


def test_the_ask_step_is_a_talk_about_getting_the_thing(loop):
    import asking

    lp, state, started = loop
    lp._ask_step(state, "ask_help", ["Ada", "Bea", TEXT])
    assert started == [("talk", ["Ada", "Bea", "Yard"])]
    assert "ask them to get you stew" in asking.topic_line(lp.world, "Ada", "Bea")


def test_a_yes_is_waited_for_and_a_no_means_planning_again(loop):
    import asking

    lp, state, _ = loop
    lp._ask_step(state, "ask_help", ["Ada", "Bea", TEXT])
    state.plan_index = 1
    lp.world.deals = [{"id": "d1", "parties": ["Ada", "Bea"], "since": 11,
                       "terms": [{"kind": "goal", "by": "Bea", "for": "Ada", "what": "stew"}]}]
    lp._after_talk(state, "Bea", [])
    assert state.made_deals[("Bea", TEXT)] == "d1" and ("todo", "Bea agreed to get you stew") in lp.logged

    lp.world.deals = []
    lp._ask_step(state, "ask_help", ["Ada", "Bea", TEXT])
    lp._after_talk(state, "Bea", [])
    assert state.asked_no[("Bea", TEXT)] == "Bea didn't agree to get you stew"
    assert asking.askable(lp.world, "Ada", "stew", now=20) == [("Cid", "Mill")]
    lp._await_step(state, ["Ada", "Bea", TEXT])
    assert state.status == "failed" and state.replan_reason == "Bea didn't agree to get you stew"


def test_choosing_talk_with_a_topic_writes_it_down(loop):
    import asking

    lp, state, _ = loop
    lp._remember_doing(state, {"goal": "Gain information", "target_entity": "Bea", "topic": "the letter"}, "she knows")
    assert asking.topic_of(lp.world, "Ada")["topic"] == "the letter"
