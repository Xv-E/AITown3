"""规划结果的缓存（planner/solver.py）：引擎出一次错，不能当成这题永远无解。"""

from __future__ import annotations

import pytest

import solver

OK = {"success": True, "engine": "e", "plan": [("move", ["A"])], "raw": "", "error": None}


def _fail(error):
    return {"success": False, "engine": "e", "plan": [], "raw": "", "error": error}


@pytest.fixture
def engine(monkeypatch):
    """依次给出这几个结果的引擎，记下被叫了几次；时钟自己拨。"""
    solver._UP_CACHE.clear()
    state = {"results": [], "calls": 0, "now": 100.0}

    def solve(*_a, **_k):
        state["calls"] += 1
        return dict(state["results"].pop(0))

    monkeypatch.setattr(solver, "_solve_with_unified_planning", solve)
    monkeypatch.setattr(solver.time, "monotonic", lambda: state["now"])
    yield state
    solver._UP_CACHE.clear()


def _ask():
    return solver._solve_with_unified_planning_timeout("(domain)", "(problem)")


def test_a_broken_engine_is_tried_again_after_a_moment(engine):
    engine["results"] = [_fail("planner error: INTERNAL_ERROR"), OK]
    assert not _ask()["success"] and not _ask()["success"]
    assert engine["calls"] == 1, "not started again and again within one decision"
    engine["now"] += solver._ERROR_KEEP_SEC
    assert _ask()["success"]


@pytest.mark.parametrize("settled", [OK, _fail(solver.NO_PLAN)])
def test_a_plan_and_a_real_no_are_kept(engine, settled):
    engine["results"] = [settled]
    first = _ask()
    engine["now"] += 1e6
    assert _ask() == first and engine["calls"] == 1


def test_a_timeout_is_not_kept(engine):
    engine["results"] = [_fail(f"the planner {solver.TIMEOUT_MARK} (over 20s)"), OK]
    assert not _ask()["success"] and _ask()["success"]
