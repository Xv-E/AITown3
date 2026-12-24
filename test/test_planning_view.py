"""人物面板「规划」页（web/planning_view.py）：依赖排成树，跟到别人的清单里；缺线索、走一段路、先放下的都看得出来。"""

from __future__ import annotations

import pytest

from test_deal_deps import _oskar_asks_bo, _oskar_owes_produce, _paths, town  # noqa: F401  (fixtures)

FISH = {"goal": "Collect item", "target_entity": "kind:fish", "reason": "no fish in months"}


def _rows(world, name):
    from planning_view import planning_view

    view = planning_view(world, name)
    assert view["error"] == ""
    return view["rows"]


def test_the_chain_of_favours_is_followed_into_other_peoples_lists(town):  # noqa: F811
    import deps

    parent, key = _oskar_owes_produce(town)
    child = _oskar_asks_bo(town)
    assert deps.link(town, "Oskar", key, child["id"]) == ""

    top, deal, term = _rows(town, "Oskar")[:3]
    assert (top["depth"], top["kind"], top["state"]) == (0, "todo", "waiting")
    assert (deal["depth"], deal["kind"], deal["text"]) == (1, "deal", "Oskar & Bo")
    assert (term["depth"], term["kind"], term["state"]) == (2, "term", "open") and term["text"].startswith("Bo will")
    # 从 Bo 那边看：这件事是为了 Oskar 的哪件事
    bo = _rows(town, "Bo")[0]
    assert bo["state"] == "open" and any(n.startswith("Oskar needs it to: ") for n in bo["notes"])


def test_a_later_step_of_a_deal_shows_the_steps_before_it(town):  # noqa: F811
    import deals

    def has(who, kind):
        return [{"op": "has_item", "person": who, "item": f"kind:{kind}", "count": 1}]

    d, why = deals.make(town, ["Oskar", "Bo"], [deals.goal("Bo", "Oskar", has("Oskar", "produce"), step=1),
                                                deals.goal("Oskar", "Bo", has("Bo", "bowl_of_stew"), step=2)], now=0)
    assert d, why
    rows = _rows(town, "Oskar")
    assert rows[0]["state"] == "waiting"
    assert rows[1]["kind"] == "term" and rows[1]["depth"] == 1 and rows[1]["text"].startswith("Bo will")


def _own(**extra):
    return {"type": "task", "for": "", "own": True, "goal": dict(FISH), "text": "get fish", "since": 0,
            "why": "no fish in months", **extra}


@pytest.fixture
def lists(monkeypatch):
    import todos

    got = {}
    monkeypatch.setattr(todos, "load", lambda world, who: [dict(t) for t in got.get(who, [])])
    return got


def test_legs_steps_and_clues_hang_under_the_goal(lists):
    import todos

    leg = {"type": "task", "for": "", "source": "leg", "parent_todo": "x", "since": 1, "text": "go to OldShed",
           "goal": {"goal": "Go to location", "target_entity": "OldShed"}}
    lists["Ada"] = [_own(blocked_by=[{"todo": todos.key(leg), "kind": "leg", "place": "OldShed"}],
                         outline=["pick up Rod", "go to Pier"], tried=[{"place": "Hill", "sign": ""}]), leg]
    rows = _rows(None, "Ada")
    assert [(r["depth"], r["kind"], r["text"]) for r in rows] == [
        (0, "todo", "Get fish"), (1, "leg", "Go to OldShed"), (1, "then", "Pick up Rod"), (1, "then", "Go to Pier")]
    assert rows[0]["notes"] == ["why: no fish in months", "already went to: Hill"]
    lists["Ada"] = [_own(outline=["pick up Rod"])]  # 那段走完了：之前的大致步骤作废
    assert [r["kind"] for r in _rows(None, "Ada")] == ["todo"]


def test_stuck_and_set_aside_are_marked(lists, monkeypatch):
    import intents

    monkeypatch.setattr(intents, "waiting_on", lambda *a: [{"by": "Bea", "kind": "rod"}])
    lists["Ada"] = [_own(blocked_by=[{"kind": "clue", "clue": "", "missing": "", "gaps": [{"kind": "find", "what": "rod"}]}])]
    rows = _rows(None, "Ada")
    assert [(r["kind"], r["state"]) for r in rows] == [("todo", "stuck"), ("clue", "stuck"), ("promise", "waiting")]
    assert rows[1]["text"] == "I don't know where to find rod" and rows[2]["text"] == "Bea promised to bring rod"
    lists["Ada"] = [_own(aside={"t": 1, "why": "too far today"})]
    assert _rows(None, "Ada")[0]["state"] == "aside"


def test_steps_that_wait_on_each_other_do_not_loop_or_vanish(lists):
    import todos

    a = _own()
    b = dict(_own(), goal={"goal": "Go to location", "target_entity": "Pier"}, text="go to Pier")
    a["blocked_by"], b["blocked_by"] = [{"todo": todos.key(b), "kind": "bridge"}], [{"todo": todos.key(a), "kind": "bridge"}]
    lists["Ada"] = [a, b]
    assert [(r["depth"], r["text"]) for r in _rows(None, "Ada")] == [(0, "Get fish"), (1, "Go to Pier")]


def test_the_last_decision_and_the_goal_in_hand(lists):
    from unittest.mock import MagicMock

    import todos
    from game_loop import AgentState, GameLoop
    from planning_view import planning_view

    class Who:
        name = "Ada"

    lists["Ada"] = [_own()]
    loop = GameLoop(MagicMock(), verbose=False)
    loop.agents = [AgentState(agent=Who(), last_goal=dict(FISH, todo_key=todos.key(_own())), decision_mode="llm",
                              current_plan=[("move", ["Ada", "Hill", "Pier"])], plan_outline=["pick_up rod"],
                              candidate_goals=[dict(FISH, source="llm"), {"goal": "Go to location", "target_entity": "Well"}],
                              last_triggers=[{"text": "The bell rang"}])]
    view = planning_view(MagicMock(), "Ada", loop)
    assert view["error"] == "" and view["rows"][0]["state"] == "current"
    assert view["decision"]["triggers"] == ["The bell rang"]
    assert [(o["text"], o["picked"]) for o in view["decision"]["options"]] == [("Get some fish", True), ("Go to Well", False)]
    assert view["decision"]["later"] == ["pick up rod"]
    loop.agents[0].plan_index = 1  # 计划走完了：不再算正在办
    done = planning_view(MagicMock(), "Ada", loop)
    assert done["rows"][0]["state"] == "open" and done["decision"]["later"] == []


def test_unreadable_lists_do_not_break_the_panel(monkeypatch):
    import todos
    from planning_view import planning_view

    def boom(world, who):
        raise RuntimeError("db down")

    monkeypatch.setattr(todos, "load", boom)
    assert "db down" in planning_view(None, "Ada")["error"]


def test_a_long_reason_is_shown_whole_but_prompts_get_only_its_start(lists):
    import intents
    import todos

    why = "because " * 50
    lists["Ada"] = [_own(why=why.strip())]
    assert _rows(None, "Ada")[0]["notes"] == [f"why: {why.strip()}"]
    assert intents._view(lists["Ada"][0])["why"] == why[:todos.PROMPT_WHY]
    missing = "x" * 300
    assert intents.short({"missing": missing}) == missing[:120]
    lists["Ada"] = [_own(blocked_by=[{"kind": "clue", "clue": "", "missing": missing, "gaps": []}])]
    assert _rows(None, "Ada")[1]["text"] == missing.capitalize()
