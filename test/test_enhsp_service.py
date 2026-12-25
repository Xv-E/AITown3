"""常驻 ENHSP：数值问题交给一个一直开着的 JVM；起不来就报错，不悄悄换别的办法。"""

from __future__ import annotations

import logging

import pytest

from compiler import PlanningConfig, compile_pddl
from test_pddl_compiler import _village

NEED = [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}]


def _numeric():
    cfg = PlanningConfig()
    cfg.unroll_counters = False  # 留着数值，才会走 ENHSP
    cfg.count_items = False
    c = compile_pddl(_village(), "Kai", NEED, config=cfg)
    assert ":numeric-fluents" in c.domain
    return c


def test_when_the_service_cannot_start_planning_fails_loudly(monkeypatch, caplog):
    import solver

    monkeypatch.setattr(solver, "_SERVICE", solver._EnhspService())
    monkeypatch.setattr(solver, "_SERVICE_DIR", "/nonexistent")
    c = _numeric()
    solver._UP_CACHE.clear()
    with caplog.at_level(logging.ERROR, logger="solver"):
        res = solver.solve_pddl(c.domain, c.problem, engines=["unified_planning"])
    assert not res["success"]
    assert res["error"].startswith("planner error: the ENHSP service failed to start:")
    assert "EnhspServer.class is missing" in res["error"]
    assert any("ENHSP service failed to start" in r.message for r in caplog.records)
    # 没有悄悄换成每次新起 JVM
    assert res["engine"] == "enhsp-service"


def test_different_problems_in_a_row_dont_leak_into_each_other():
    # ENHSP 有静态状态：同一个类加载器里先解别的问题，再解这个，会解错（"no plan found"）。
    # 服务每次重新装 ENHSP 自己的类，所以连着解不同的问题也对。
    pytest.importorskip("up_enhsp")
    import solver
    from test_pddl_compiler import _camp, _item

    def village():
        return _numeric()

    def oren_wants_a_log():
        return compile_pddl(_village(), "Oren", [{"op": "has_item", "person": "@self", "item": "kind:log"}],
                            config=PlanningConfig.from_dict({"drop_props": ["hp"]}))

    def camp_buy():
        s = _camp()
        for k in ("Rock", "Stick"):
            del s.objects[k]
            s.location.pop(k)
        s.objects["Kai"] = ("Person", {"hp": 100, "coins": 20})
        s.objects["Axe1"] = _item("axe", price=8)
        s.holder["Axe1"] = "Reed"
        from rule_facts import deals_for  # 买是规则说的一笔：Reed 挂着卖斧子

        return compile_pddl(s, "Kai", [{"op": "has_item", "person": "@self", "item": "kind:axe"}],
                            config=PlanningConfig(extra_actions=deals_for(s, "Kai", offers=[("Reed", "axe")])))

    for make in (village, camp_buy, oren_wants_a_log, village, camp_buy, oren_wants_a_log):
        c = make()
        solver._UP_CACHE.clear()
        res = solver.solve_pddl(c.domain, c.problem, engines=["unified_planning"])
        assert res["success"], (make.__name__, res.get("error"))


def test_killing_the_launcher_also_ends_the_program_it_started(tmp_path):
    # Windows 上 java 是个启动壳，真正的 JVM 是它的子进程：超时只杀壳，JVM 会一直占着 CPU
    import os
    import subprocess
    import sys
    import time

    import solver

    if os.name != "nt":
        pytest.skip("only the Windows java launcher starts the JVM as a child")
    beat = tmp_path / "beat"
    child = f"import time\nwhile True:\n    open({str(beat)!r}, 'a').write('x'); time.sleep(0.05)"
    parent = subprocess.Popen([sys.executable, "-c",
                               f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"])
    until = time.time() + 20
    while not beat.exists() and time.time() < until:
        time.sleep(0.05)
    assert beat.exists()
    solver._kill_tree(parent)
    time.sleep(0.3)
    size = beat.stat().st_size
    time.sleep(0.5)
    assert beat.stat().st_size == size
