"""决策的几道关：没写对象的目标不收、不记成打算；剧情关了旧差事不驱使人；
求助的叫法对到世界里的种类。不连 Neo4j。"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest


def test_a_goal_without_a_target_is_sent_back_not_planned():
    from goal_terms import missing_target

    assert "needs a target_entity" in missing_target({"final_goal": "Use item", "target_entity": None})
    assert missing_target({"goal": "Use item", "target_entity": "null"})
    assert missing_target({"goal": "Fulfil request", "args": ["beans"]})
    assert not missing_target({"goal": "Use item", "item_kind": "water"})
    assert not missing_target({"goal": "Use item", "target_entity": "kind:canned"})
    assert not missing_target({"goal": "Explore", "target_entity": None})  # 不需要对象的目标照常
    assert not missing_target({"goal": "Do to-do", "args": ["1"]})


class People:
    def __init__(self, intents=None):
        self.props = {"Ada": json.dumps(intents)} if intents else {}

    def run_query(self, q, **k):
        if "RETURN p.intents AS v" in q:
            return [{"v": self.props.get(k["n"])}]
        if "SET p.intents = $v" in q:
            self.props[k["n"]] = k["v"]
        return []


def test_a_target_less_goal_is_not_kept_as_an_intent_and_old_ones_are_dropped():
    import intents

    w = People()
    assert not intents.park(w, "Ada", {"goal": "Use item", "target_entity": None}, missing="x", now=0)
    assert intents.load(w, "Ada") == []
    # 之前存进去的（修之前留下的）读出来就不算了
    old = People([{"goal_data": {"goal": "Use item"}, "missing": "Use item requires an item or item_kind"},
                  {"goal_data": {"goal": "Collect item", "target_entity": "kind:kale"}, "missing": "no kale"}])
    assert [i["goal_data"]["goal"] for i in intents.load(old, "Ada")] == ["Collect item"]


@pytest.fixture
def loop():
    from game_loop import AgentState, GameLoop

    lp = GameLoop.__new__(GameLoop)
    lp.world, lp.sim_time, lp.storyteller = None, 0.0, None
    return lp, AgentState(agent=NS(name="Ada"))


def test_with_the_storyteller_off_old_errands_drive_nobody(loop, monkeypatch):
    import storyteller

    lp, state = loop
    monkeypatch.setattr(storyteller, "read_errand", lambda w, who: {"to": "Keeper", "topic": "the lights"})
    assert lp._story_errand_goal(state) is None
    assert lp._story_talk("Ada", "Keeper") is False
    lp.storyteller = object()
    assert lp._story_errand_goal(state)["target_entity"] == "Keeper"


def test_an_asked_for_thing_is_matched_to_the_kind_in_the_world():
    from local_subgraph import Subgraph, Thing

    sg = Subgraph()
    sg.things = {"Beans1": Thing("canned", 1, True, {"beans1", "canned"}),
                 "Water": Thing("water", 2, True, {"water"})}
    assert sg.option_for("canned_food") == "canned"
    assert sg.option_for("canned") == "canned"
    assert sg.option_for("cooking pot") is None
    assert sg.option_for("of_food") is None
