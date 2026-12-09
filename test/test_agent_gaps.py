"""大模型和规划器怎么互动：缺口带结构（gaps）、新卡住的打算推触发器、缺钱先接有偿委托、
大模型点名办法（method）、对话里知道自己卡在哪。不连 Neo4j。"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from test_cookbook import COOKBOOK, AdaInYard, homestead, lab_planner  # noqa: F401  (fixtures)
from test_intents import STEW, People

AXE = {"goal": "Collect item", "target_entity": "kind:axe", "reason": "to fell the oak"}
MONEY_GAP = {"kind": "money", "what": 6,
             "next": [{"goal": "Fulfil request", "target_entity": "Oren", "args": ["kind:fish"],
                       "reason": "Oren pays 5 coins for it"}]}


@pytest.fixture
def loop(monkeypatch):
    import game_loop
    from game_loop import AgentState, GameLoop

    lp = GameLoop.__new__(GameLoop)
    lp.world, lp.sim_time, lp.plan_engines, lp.verbose, lp.force_mock = People(), 100.0, None, False, False
    lp.logged = []
    lp._log = lambda state, kind, text, **d: lp.logged.append((kind, text))
    lp._person_flags = lambda state: {}
    state = AgentState(agent=NS(name="Ada"))
    monkeypatch.setattr(game_loop, "sanitize_goal_target", lambda w, c, g, t: (t, None))
    return lp, state


# ---------- 缺口带结构 ----------

def test_gaps_are_kept_with_the_intent_and_said_in_a_few_words():
    import intents

    w = People()
    gaps = [{"kind": "learn", "what": "stew"}, {"kind": "unread", "what": "Cookbook"}, {"kind": "unread", "what": "Letter"}]
    intents.park(w, "Ada", STEW, missing="What's missing: you don't know how to make stew. ...", now=0, gaps=gaps)
    it = intents.load(w, "Ada")[0]
    assert it["gaps"] == gaps
    assert intents.short(it) == "I don't know how to make stew; I haven't read Cookbook, Letter yet"
    assert intents.short({"gaps": [MONEY_GAP]}) == "I'm 6 coins short"
    assert intents.short({"missing": "no kale (as far as you know)"}) == "no kale (as far as you know)"


def test_the_planner_hands_back_structured_gaps(lab_planner):  # noqa: F811
    import goal_planner

    res = goal_planner._plan_compiled(AdaInYard(), "Ada", [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}],
                                      {})
    assert not res.success
    assert res.gaps == [{"kind": "learn", "what": "stew"}, {"kind": "unread", "what": "Cookbook"}]
    assert all(set(g) <= {"kind", "what", "next"} for g in res.gaps)


# ---------- 游戏循环 ----------

def test_a_newly_stuck_goal_makes_her_think_about_it_next(loop, monkeypatch):
    import goal_feasibility
    from game_loop import STUCK_TRIGGER_PRIORITY

    lp, state = loop
    monkeypatch.setattr(goal_feasibility, "assess_goal", lambda w, c, g, engines=None: goal_feasibility.FeasibilityResult(
        ok=False, goal_data=g, reason="What's missing: you don't know how to make stew.",
        gaps=[{"kind": "learn", "what": "stew"}]))
    lp._park_intent(state, STEW)
    [t] = state.pending_triggers
    assert t.kind == "intent_stuck" and t.priority == STUCK_TRIGGER_PRIORITY < 0.8  # 不打断手上的事
    assert "I don't know how to make stew" in t.text
    lp._park_intent(state, STEW)  # 还是那件：不再推
    assert len(state.pending_triggers) == 1


def test_short_of_coins_she_takes_a_paid_job_first(loop, monkeypatch):
    import goal_feasibility
    import intents

    lp, state = loop

    def assess(world, who, goal, engines=None):
        if goal.get("target_entity") == "Oren":  # 那件委托她做得了
            return goal_feasibility.FeasibilityResult(ok=True, goal_data=dict(goal), plan=[("give", [who, "Fish1", "Oren"])])
        return goal_feasibility.FeasibilityResult(ok=False, goal_data=dict(goal), reason="short", gaps=[MONEY_GAP])

    monkeypatch.setattr(goal_feasibility, "assess_goal", assess)
    job = lp._earn_first(state, lp._park_intent(state, AXE))
    assert job.ok and job.goal_data["target_entity"] == "Oren"
    assert ("intent", "Earning first: Fulfil request -> Oren(kind:fish)") in lp.logged
    assert [it["goal_data"]["target_entity"] for it in intents.load(lp.world, "Ada")] == ["kind:axe"]  # 斧头还记着

    # 委托也做不了：不接
    monkeypatch.setattr(goal_feasibility, "assess_goal", lambda w, c, g, engines=None: goal_feasibility.FeasibilityResult(
        ok=False, goal_data=g, reason="short", gaps=[MONEY_GAP]))
    assert lp._earn_first(state, lp._park_intent(state, AXE)) is None


# ---------- 大模型点名办法 ----------

def test_the_decider_can_name_a_method():
    from multi_step_decider import MultiStepDecider

    d = MultiStepDecider.__new__(MultiStepDecider)
    r = d._parse_synthesis_result({"final_goal": "Collect item", "target_entity": "kind:axe", "method": "buy"})
    assert r.method == "buy"
    assert d._parse_synthesis_result({"final_goal": "Collect item", "method": "null"}).method == ""


def _stew_nearby(snap):
    from content import apply_archetype

    spec = apply_archetype({"archetype": "stew"})
    snap.objects["Stew9"] = ("Item", {k: v for k, v in spec.items() if k not in ("script", "teaches")})
    snap.location["Stew9"] = "Yard"
    return snap


def test_a_named_method_must_be_used(lab_planner, monkeypatch):  # noqa: F811
    import compiler
    import goal_planner
    import knowledge
    from test_cookbook import _lab_snapshot

    monkeypatch.setattr(compiler, "load_snapshot", lambda world: _stew_nearby(_lab_snapshot(json.dumps(COOKBOOK))))
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(
        places={"Yard", "Cottage"},
        items={"Kale1": ("Yard", None), "Kale2": ("Yard", None), "Cookbook": ("Cottage", None),
               "Stew9": ("Yard", None)}))  # 她看见院子里有一份炖菜
    want = [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}]
    easy = goal_planner._plan_compiled(AdaInYard(), "Ada", want, {}, {"goal": "Fulfil request"})
    assert easy.success and "craft_kale_stew" not in [a for a, _ in easy.plan]  # 地上就有一份：捡了给
    made = goal_planner._plan_compiled(AdaInYard(), "Ada", want, {}, {"goal": "Fulfil request",
                                                                       "method": "craft_kale_stew"})
    assert made.success and "craft_kale_stew" in [a for a, _ in made.plan], made.error
    nope = goal_planner._plan_compiled(AdaInYard(), "Ada", want, {}, {"goal": "Fulfil request", "method": "sleep"})
    assert not nope.success and nope.error.startswith("Can't do it by sleep: ")
    # 认不出的办法当没点名
    assert goal_planner._method_action({"method": "teleport"}) == ""


# ---------- 对话 ----------

def test_in_talk_she_knows_what_she_is_stuck_on():
    import dialogue_service as ds
    import intents

    w = People()
    intents.park(w, "Ada", AXE, missing="What's missing: you're short 6 coins ...", now=0, gaps=[MONEY_GAP])
    brief = ds.situation_brief(w, "Ada")
    assert "You meant to Collect item -> kind:axe but can't yet: I'm 6 coins short." in brief
    assert "bring it up" in brief


def test_the_mind_view_shows_what_she_is_stuck_on():
    import intents
    from mind_view import knows_view

    w = People()
    intents.park(w, "Ada", AXE, missing="What's missing: you're short 6 coins ...", now=0, gaps=[MONEY_GAP])
    [s] = knows_view(w, "Ada")["stuck"]
    assert s["goal"] == "Collect item -> kind:axe" and s["missing"] == "I'm 6 coins short"
    assert s["gaps"] == [MONEY_GAP]


def test_a_way_that_couldnt_finish_it_is_said_in_her_words():
    import intents

    assert intents.short({"gaps": [{"kind": "method", "what": "pick up then use on"}]}) == \
        "the way I picked (pick up then use on) can't get it all done"
