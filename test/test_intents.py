"""打算：想做却缺线索做不成的事先记下，去找线索；能做了就接着做，成了 / 太久就放下。不连 Neo4j。"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest


class People:
    """够 intents 用：Person.intents 的读写。"""

    def __init__(self):
        self.props = {}

    def run_query(self, q, **k):
        if "RETURN p.intents AS v" in q:
            return [{"v": self.props.get(k["n"])}]
        if "SET p.intents = $v" in q:
            self.props[k["n"]] = k["v"]
        return []


STEW = {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["stew"], "reason": "Keeper wants stew"}
KALE = {"goal": "Collect item", "target_entity": "kind:kale", "reason": "for the stew"}


def test_park_remembers_what_is_missing_once():
    import intents

    w = People()
    assert intents.park(w, "Ada", STEW, missing="no kale (as far as you know; explore or ask others)", now=0)
    assert not intents.park(w, "Ada", dict(STEW), missing="still no kale", now=5)  # 同一件只更新
    [it] = intents.load(w, "Ada")
    assert it["goal_data"] == {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["stew"]}
    assert it["why"] == "Keeper wants stew" and it["missing"] == "still no kale"
    assert intents.lines(w, "Ada") == ["- Fulfil request -> Keeper (stew) (why: Keeper wants stew): can't yet, still no kale"]
    # 去找人聊不算打算
    assert not intents.park(w, "Ada", {"goal": "Gain information", "target_entity": "Keeper"}, missing="x", now=0)


def test_keeps_only_the_latest_few():
    import intents

    w = People()
    for i in range(intents.MAX_INTENTS + 2):
        intents.park(w, "Ada", {"goal": "Go to location", "target_entity": f"Place{i}"}, missing="?", now=i)
    names = [it["goal_data"]["target_entity"] for it in intents.load(w, "Ada")]
    assert names == [f"Place{i}" for i in range(2, intents.MAX_INTENTS + 2)]


def test_resume_when_the_clue_turns_up():
    import intents

    w = People()
    intents.park(w, "Ada", STEW, missing="no kale", now=0)
    intents.park(w, "Ada", KALE, missing="no kale anywhere you know", now=1)
    blocked = NS(ok=False, plan=[], already_satisfied=False, reason="still no kale")
    it, res, gone = intents.resume(w, "Ada", lambda g: blocked, now=10)
    assert it is None and not gone
    assert [i["missing"] for i in intents.load(w, "Ada")] == ["still no kale", "still no kale"]

    # 找到甘蓝了：第一件能做了，就接着做
    def assess(g):
        assert g["source"] == "intent" and g["reason"]
        return NS(ok=True, plan=[("pick_up", ["Ada", "Kale1", "Yard"])], already_satisfied=False, reason="ok",
                  goal_data=g)

    it, res, gone = intents.resume(w, "Ada", assess, now=20)
    assert it["goal_data"]["target_entity"] == "Keeper" and res.plan


def test_done_and_stale_intents_are_let_go(monkeypatch):
    import intents

    w = People()
    intents.park(w, "Ada", STEW, missing="no kale", now=0)
    intents.park(w, "Ada", KALE, missing="?", now=intents._hours(intents.KEEP_HOURS) + 50)
    later = intents._hours(intents.KEEP_HOURS) + 60
    done = NS(ok=True, plan=[], already_satisfied=True, reason="Goal already satisfied")
    it, res, gone = intents.resume(w, "Ada", lambda g: done, now=later)
    assert it is None
    assert [(g["goal_data"]["goal"], g["outcome"]) for g in gone] == [("Fulfil request", "expired"),
                                                                     ("Collect item", "done")]
    assert intents.load(w, "Ada") == []


@pytest.fixture
def loop(monkeypatch):
    import game_loop
    from game_loop import AgentState, GameLoop

    lp = GameLoop.__new__(GameLoop)
    lp.world, lp.sim_time, lp.plan_engines, lp.verbose = People(), 100.0, None, False
    lp.logged = []
    lp._log = lambda state, kind, text, **d: lp.logged.append((kind, text))
    state = AgentState(agent=NS(name="Ada"))
    monkeypatch.setattr(game_loop, "sanitize_goal_target", lambda w, c, g, t: (t, None))
    return lp, state


def test_loop_parks_a_goal_it_cannot_plan_and_picks_it_up_later(loop, monkeypatch):
    import goal_feasibility
    import intents

    lp, state = loop
    world_has_kale = {"v": False}

    def assess(world, who, goal, engines=None):
        if world_has_kale["v"]:
            return goal_feasibility.FeasibilityResult(ok=True, goal_data=dict(goal), plan=[("pick_up", [who, "Kale1"])])
        return goal_feasibility.FeasibilityResult(ok=False, goal_data=dict(goal), reason="no kale (as far as you know)")

    monkeypatch.setattr(goal_feasibility, "assess_goal", assess)
    lp._park_intent(state, STEW)
    assert lp.logged == [("intent", "Can't yet: Fulfil request -> Keeper(stew)")]
    assert lp._resume_intent(state) is None

    world_has_kale["v"] = True
    res = lp._resume_intent(state)
    assert res is not None and res.plan
    assert intents.load(lp.world, "Ada")  # 只是能做了；真接手才拿掉
    lp._take_up_intent(state, res)
    assert intents.load(lp.world, "Ada") == []
    assert lp.logged[-1] == ("intent", "Picking it back up: Fulfil request -> Keeper (stew)")


def test_loop_does_not_park_goals_that_work_or_are_misspelled(loop, monkeypatch):
    import game_loop
    import goal_feasibility
    import intents

    lp, state = loop
    monkeypatch.setattr(goal_feasibility, "assess_goal", lambda w, c, g, engines=None:
                        goal_feasibility.FeasibilityResult(ok=True, goal_data=g, plan=[("wait", [c])]))
    lp._park_intent(state, STEW)
    monkeypatch.setattr(game_loop, "sanitize_goal_target", lambda w, c, g, t: (None, "Unknown item: Kael"))
    lp._park_intent(state, {"goal": "Collect item", "target_entity": "Kael"})
    assert intents.load(lp.world, "Ada") == [] and lp.logged == []


def test_decision_prompt_lists_what_is_stuck():
    import intents
    from prompt_builder import PromptBuilder

    w = People()
    intents.park(w, "Ada", STEW, missing="no kale (as far as you know; explore or ask others)", now=0)
    pb = PromptBuilder.__new__(PromptBuilder)
    pb.world = w
    assert pb._get_intents_text(NS(name="Ada")) == (
        "- Fulfil request -> Keeper (stew) (why: Keeper wants stew): can't yet, "
        "no kale (as far as you know; explore or ask others)")


def test_a_clue_plan_keeps_the_intent_until_the_real_plan(loop):
    import goal_feasibility
    import intents

    lp, state = loop
    reading = goal_feasibility.FeasibilityResult(ok=True, goal_data=dict(STEW), engine="clue:read Cookbook",
                                                 plan=[("read", ["Ada", "Cookbook", "Cottage"])])
    lp._keep_intent_while_looking(state, reading)
    assert lp.logged == [("intent", "Looking for what's missing first: read Cookbook")]
    [it] = intents.load(lp.world, "Ada")
    assert it["missing"] == "don't know how yet; going to read Cookbook first"

    # 被打断后再接手：还是去读书，打算不拿掉
    reading.intent = it
    lp._take_up_intent(state, reading)
    assert intents.load(lp.world, "Ada")
    # 读完了，真正的计划：接手就拿掉
    cooking = goal_feasibility.FeasibilityResult(ok=True, goal_data=dict(STEW), engine="compiled:up",
                                                 plan=[("craft_kale_stew", ["Ada"])])
    cooking.intent = it
    lp._keep_intent_while_looking(state, cooking)
    lp._take_up_intent(state, cooking)
    assert intents.load(lp.world, "Ada") == []
