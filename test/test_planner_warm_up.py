"""规划引擎的启动预热（solver.warm_up）：真的加载了；哪个引擎坏了都不抛。"""

import solver


def test_warm_up_loads_both_engines():
    got = solver.warm_up()
    assert got["fast-downward"]["ok"], got
    assert solver._fd_translator
    if solver._ENHSP_SERVICE:
        assert got["enhsp"]["ok"], got
        assert solver._SERVICE.proc is not None and solver._SERVICE.proc.poll() is None


def test_one_broken_engine_does_not_stop_the_other(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("no engine")

    monkeypatch.setattr(solver, "solve_cheapest", broken)
    monkeypatch.setattr(solver, "_ENHSP_SERVICE", True)
    monkeypatch.setattr(solver, "_solve_numeric_service", lambda *a, **k: {"success": True})
    got = solver.warm_up()
    assert not got["fast-downward"]["ok"] and "no engine" in got["fast-downward"]["error"]
    assert got["enhsp"]["ok"]


def test_no_resident_enhsp_nothing_to_warm(monkeypatch):
    monkeypatch.setattr(solver, "_ENHSP_SERVICE", False)
    monkeypatch.setattr(solver, "solve_cheapest", lambda *a, **k: {"success": True})
    assert set(solver.warm_up()) == {"fast-downward"}
