"""还没展开的目标：要去远处的记在清单上、走一段展开一段；半路被打断接着走；打转了叫她想想；
先放下、有了由头再提醒。不连 Neo4j。"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from test_intents import People

FISH = {"goal": "Collect item", "target_entity": "kind:fish", "reason": "supper", "source": "llm"}


def _far(place, *before):
    from goal_planner import LOOK

    return NS(ok=True, already_satisfied=False, reason="ok", gaps=[], ledger=None, engine="two-level" + LOOK,
              plan=[*before, ("move", ["Ada", "Here", place])], outline=[f"gather_fish at {place}"], goal_data=dict(FISH))


def _near(*steps):
    return NS(ok=True, already_satisfied=False, reason="ok", gaps=[], ledger=None, engine="two-level", outline=[],
              plan=list(steps), goal_data=dict(FISH))


class Knows(People):
    """再加上她手上有什么、以为哪里有什么（防打转看的）。"""

    def __init__(self):
        super().__init__()
        self.held, self.beliefs = [], {}

    def run_query(self, q, **k):
        if "[:HAS_ITEM]->(i:Item) RETURN i.name AS i" in q:
            return [{"i": i} for i in self.held]
        if "r.loc = $l RETURN i.name AS i" in q:
            return [{"i": i} for i in self.beliefs.get(k["l"], [])]
        if "[:LOCATED_AT]->(l:Location) RETURN l.name AS l" in q:
            return [{"l": self.at}] if getattr(self, "at", None) else []
        if "IN $ks" in q:
            return [{"i": i} for got in self.beliefs.values() for i in got]
        return super().run_query(q, **k)


@pytest.fixture
def loop(monkeypatch):
    import goal_feasibility
    from game_loop import AgentState, GameLoop

    lp = GameLoop.__new__(GameLoop)
    lp.world, lp.sim_time, lp.plan_engines, lp.verbose, lp.memory = Knows(), 100.0, None, False, None
    monkeypatch.setattr(GameLoop, "trigger_driven", True)
    lp.logged, lp.pushed, lp.plan = [], [], None
    lp._log = lambda st, kind, text, **d: lp.logged.append(text)
    lp._push_triggers = lambda st, new: lp.pushed.extend(new)
    lp._is_player = lp._routine_only = lambda st: False
    lp._sync_quest_ui = lambda st: None
    lp._remaining_plan = lambda st: []
    lp._settle = lambda *a: None
    state = AgentState(agent=NS(name="Ada", location="Here", set_current_goal=lambda g: None))
    monkeypatch.setattr(goal_feasibility, "assess_goal", lambda w, who, g, engines=None: lp.plan)
    return lp, state


def _adopt(lp, state, res):
    lp._adopt_planned_goal(state, res, reason="test")


def _arrive(lp, state):
    state.plan_index = len(state.current_plan)
    assert lp._look_again(state)
    assert lp.pushed.pop().kind == "leg_done"  # 到站就接着想，不在原地干站


def _go_on(lp, state, res):
    """做决定前接着展开：规划器这次给出 res。"""
    lp.plan = res
    got = lp._resume_intent(state)
    if got is not None:
        lp._take_up_intent(state, got)
        _adopt(lp, state, got)
    return got


def _list(lp):
    import todos

    return todos.load(lp.world, "Ada")


def test_a_far_goal_is_unfolded_one_leg_at_a_time(loop):
    import todos

    lp, state = loop
    _adopt(lp, state, _far("Alley"))
    fish, leg = sorted(_list(lp), key=lambda t: t["source"], reverse=True)
    assert fish["own"] and leg["parent_todo"] == todos.key(fish) == state.last_goal["todo_key"]
    [line] = todos.lines(lp.world, "Ada")  # 路上的一段写在上一级那条里，不单占一行
    assert line == ("1. Get kind:fish (your own idea: supper) — on the way to Alley first, "
                    "then roughly: gather_fish at Alley")
    _arrive(lp, state)
    assert [t["source"] for t in _list(lp)] == ["own"]
    lp.world.held.append("Rod")
    assert _go_on(lp, state, _far("Pier"))
    assert [t["goal"]["target_entity"] for t in _list(lp) if t["source"] == "leg"] == ["Pier"]
    _arrive(lp, state)
    assert _go_on(lp, state, _near(("gather_fish", ["Ada", "Pier"])))
    assert "on the way" not in todos.lines(lp.world, "Ada")[0]
    lp._drop_done_intent(state)
    assert _list(lp) == []


def test_interrupted_on_the_way_she_goes_on_from_where_she_is(loop):
    lp, state = loop
    _adopt(lp, state, _far("Pier"))
    state.current_plan, state.last_goal = None, {"goal": "Use item", "target_entity": "kind:water"}  # 半路去喝水了
    got = _go_on(lp, state, _far("Pier"))
    assert got is not None and state.last_goal["target_entity"] == "kind:fish"
    assert lp.pushed == [] and len(_list(lp)) == 2  # 没到过：不是打转；还是那一条加一段路


def test_going_back_with_nothing_changed_stops_and_asks_her(loop):
    lp, state = loop
    _adopt(lp, state, _far("Mine"))
    _arrive(lp, state)
    assert _go_on(lp, state, _far("Hill"))  # 换个地方：不算
    _arrive(lp, state)
    assert _go_on(lp, state, _far("Mine")) is None  # 又回矿洞，什么都没变
    [t] = lp.pushed
    assert t.kind == "intent_stuck" and "I already went to Mine" in t.text and "set it aside" in t.text
    assert _go_on(lp, state, _far("Mine")) is None and len(lp.pushed) == 1  # 只说一次
    lp.world.beliefs["Mine"] = ["Fish1"]  # 听说那里又有了：再去一趟有道理
    assert _go_on(lp, state, _far("Mine")) is not None


def test_called_away_before_she_could_start_there_she_may_come_back(loop):
    lp, state = loop
    _adopt(lp, state, _far("Shed"))
    _arrive(lp, state)
    lp.world.at = "Shed"
    pick = ("pick_up", ["Ada", "Rod", "Shed"])
    assert _go_on(lp, state, _far("Pier", pick))  # 要在这里拿鱼竿，再去码头
    state.current_plan, lp.world.at = None, "Here"  # 还没拿就被叫走了
    assert _go_on(lp, state, _far("Shed")) is not None and lp.pushed == []


def test_getting_somewhere_clears_where_she_has_been(loop):
    lp, state = loop
    _adopt(lp, state, _far("Pier"))
    _arrive(lp, state)
    _go_on(lp, state, _near(("gather_fish", ["Ada", "Pier"])))  # 到了就做得成
    state.current_plan = None  # 刚要动手被叫走了，后来又离得很远
    assert _go_on(lp, state, _far("Pier")) is not None


def test_passing_needs_are_not_kept(loop):
    lp, state = loop
    _adopt(lp, state, NS(**{**vars(_far("Well")), "goal_data": dict(FISH, source="survival")}))
    assert _list(lp) == []
    _arrive(lp, state)
    assert _list(lp) == [] and state.current_plan is None


def test_set_aside_keeps_it_but_leaves_it_alone(loop):
    import todos

    lp, state = loop
    _adopt(lp, state, _far("Pier"))
    lp._set_aside_todo(state, {"args": ["1"], "reason": "too far today"})
    assert state.current_plan is None and "Set aside for now: Get kind:fish" in lp.logged
    assert todos.lines(lp.world, "Ada") == ["Set aside for now: 1. Get kind:fish (too far today)"]
    assert len(_list(lp)) == 1  # 走到一半的那段不要了
    assert _go_on(lp, state, _far("Pier")) is None
    [c] = lp._todo_from_llm(state, [{"goal": "Do to-do", "args": ["1"], "source": "llm"}])  # 又想做了
    assert c["target_entity"] == "kind:fish" and not _list(lp)[0].get("aside")
    assert _go_on(lp, state, _far("Pier")) is not None


def test_what_others_do_for_it_goes_on_when_she_sets_it_aside(loop):
    import deps
    import intents
    import todos

    lp, _ = loop
    k = intents.ensure(lp.world, "Ada", FISH, now=0)
    deps.block(lp.world, "Ada", k, {"deal": "d1", "for": "Ada"}, kind="sub")
    deps.add_bridge(lp.world, "Ada", k, {"goal": "Go to location", "target_entity": "Shop"}, now=1)
    todos.put_aside(lp.world, "Ada", k, now=2)
    [t] = _list(lp)
    assert t["blocked_by"] == [{"deal": "d1", "for": "Ada", "kind": "sub"}]


def test_set_aside_comes_back_to_mind_once_when_it_matters(loop, monkeypatch):
    import intents
    import todos

    lp, state = loop
    monkeypatch.setattr(intents, "wants", lambda w, it: ["fish"])
    k = intents.ensure(lp.world, "Ada", FISH, now=0)
    todos.put_aside(lp.world, "Ada", k, now=1)
    lp._remind_aside(state)
    assert lp.pushed == []
    lp.world.beliefs["Pier"] = ["Fish1"]
    lp._remind_aside(state)
    lp._remind_aside(state)
    [t] = lp.pushed
    assert t.kind == "aside_reminder" and "you now know of Fish1" in t.text


def test_an_idea_of_her_own_can_wait_on_a_step_of_her_own(loop):
    import deps
    import intents

    lp, state = loop
    intents.park(lp.world, "Ada", FISH, missing="6 cash short", now=0)
    job = NS(goal_data={"goal": "Go to location", "target_entity": "Shop", "reason": "to earn"})
    lp._bridge(state, dict(FISH), job)
    fish = next(t for t in _list(lp) if t.get("own"))
    assert job.goal_data["todo_key"] and deps.blocked(fish)
    state.last_goal = job.goal_data
    lp._end_bridge(state, done=True)
    got = deps.sweep(lp.world, "Ada")
    assert [s["status"] for s in got["settled"]] == ["done"]
    assert not deps.blocked(next(t for t in _list(lp) if t.get("own")))


@pytest.fixture
def every_pack():
    pytest.importorskip("unified_planning")
    import content

    return content.use_packs(None)


def test_the_rest_of_a_far_plan_is_said_in_words(every_pack):
    import hierarchy as h
    from big_town import SCENARIOS, town

    _, who, goal, kw = next(sc for sc in SCENARIOS if sc[0].startswith("a fish"))
    r = h.plan_two_level(town(**kw), who, goal, overrides={"horizon": 2})
    assert r.lookahead == "Alley3" and len(r.outline) == 2
    assert r.outline[0].startswith("pick_up") and r.outline[0].endswith("at Alley3")
    assert r.outline[1].startswith("gather_fish") and r.outline[1].endswith("at Pier")
