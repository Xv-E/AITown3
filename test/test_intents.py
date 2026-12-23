"""打算：想做却缺线索做不成的事记在待办清单上，去找线索；能做了就接着做，办成了才划掉，不会过期。不连 Neo4j。"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from fake_contracts import contract_query


class People:
    """够 intents 用：待办清单（契约）的读写。"""

    def __init__(self):
        self.props = {}

    def run_query(self, q, **k):
        got = contract_query(self, q, k)
        return got if got is not None else []


STEW = {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["stew"], "reason": "Keeper wants stew"}
KALE = {"goal": "Collect item", "target_entity": "kind:kale", "reason": "for the stew"}


def test_park_remembers_what_is_missing_once():
    import intents
    import todos

    w = People()
    assert intents.park(w, "Ada", STEW, missing="no kale (as far as you know; explore or ask others)", now=0)
    assert not intents.park(w, "Ada", dict(STEW), missing="still no kale", now=5)  # 同一件只更新
    [it] = intents.load(w, "Ada")
    assert it["goal_data"] == {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["stew"], "todo_key": it["key"]}
    assert it["why"] == "Keeper wants stew" and it["missing"] == "still no kale"
    assert todos.lines(w, "Ada") == ["1. Get stew for Keeper (your own idea: Keeper wants stew) — can't yet, still no kale"]
    # 去找人聊不算打算
    assert not intents.park(w, "Ada", {"goal": "Gain information", "target_entity": "Keeper"}, missing="x", now=0)


def test_too_many_ideas_sets_the_oldest_aside_and_loses_none():
    import intents
    import todos

    w, full = People(), 2 * todos.MAX_WISHES
    for i in range(full + 1):
        intents.park(w, "Ada", {"goal": "Go to location", "target_entity": f"Place{i}"}, missing="?", now=i)
    assert len(intents.load(w, "Ada")) == full
    assert [it["goal_data"]["target_entity"] for it in intents.aside(w, "Ada")] == ["Place0"]
    assert "set one aside" in todos.lines(w, "Ada")[-1]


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


def test_done_ones_are_crossed_off_and_old_ones_stay():
    import intents

    w = People()
    intents.park(w, "Ada", STEW, missing="no kale", now=0)
    intents.park(w, "Ada", KALE, missing="?", now=1)

    def assess(g):
        done = g["goal"] == "Collect item"
        return NS(ok=done, plan=[], already_satisfied=done, reason="no kale")

    it, res, said = intents.resume(w, "Ada", assess, now=1e9)
    assert it is None and [(g["goal_data"]["goal"], g["outcome"]) for g in said] == [("Collect item", "done")]
    assert [g["goal_data"]["goal"] for g in intents.load(w, "Ada")] == ["Fulfil request"]  # 过了多久都还在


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
    import todos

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
    assert intents.load(lp.world, "Ada") == []  # 不卡着了，但还在清单上，办完才划掉
    assert [t["goal"]["target_entity"] for t in todos.load(lp.world, "Ada")] == ["Keeper"]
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
    assert pb._get_todos_text(NS(name="Ada")) == (
        "1. Get stew for Keeper (your own idea: Keeper wants stew) — can't yet, "
        "no kale (as far as you know; explore or ask others)")


def test_a_stuck_promise_tells_her_what_she_doesnt_know(loop, monkeypatch):
    import goal_feasibility
    import todos

    lp, state = loop
    why = "Compiled PDDL: no plan (there are things you haven't learned how to do yet; you haven't read: Cookbook)"
    monkeypatch.setattr(goal_feasibility, "assess_goal", lambda w, c, g, engines=None:
                        goal_feasibility.FeasibilityResult(ok=False, goal_data=g, reason=why))
    promise = {"goal": "Fulfil request", "target_entity": "Keeper", "source": "promise",
               "reason": "I promised Keeper I would get them stew"}
    lp._park_intent(state, promise)
    # 决策提示词里写着卡在哪；读不读、什么时候读，由她自己选
    assert todos.lines(lp.world, "Ada") == [
        "1. Get what Keeper asked for (your own idea: I promised Keeper I would get them stew) — can't yet, " + why]
