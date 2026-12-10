"""ENHSP 的 JVM 类归档（AppCDS）：第一次用 ENHSP 时给 JVM 加参数，归档自动生成；能关。"""

from __future__ import annotations

import os

import pytest


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    import solver

    monkeypatch.setenv("AITOWN3_CACHE_DIR", str(tmp_path))
    # 测完还原；之前的测试可能已经加过归档参数（指向默认目录），先去掉
    keep = [o for o in os.environ.get("JAVA_TOOL_OPTIONS", "").split()
            if not o.startswith(("-XX:SharedArchiveFile=", "-XX:+AutoCreateSharedArchive", "-XX:+IgnoreUnrecognizedVMOptions"))]
    monkeypatch.setenv("JAVA_TOOL_OPTIONS", " ".join(keep))
    monkeypatch.delenv("AITOWN3_ENHSP_CDS_FILE", raising=False)
    monkeypatch.setattr(solver, "_cds_ready", False)
    monkeypatch.setattr(solver, "_ENHSP_CDS", True)
    monkeypatch.setattr(solver, "_ENHSP_SERVICE", False)  # 测的是每次新起 JVM 时的归档（常驻服务只起一次）
    solver._UP_CACHE.clear()
    return tmp_path


def test_numeric_problems_get_the_class_archive(fresh):
    pytest.importorskip("up_enhsp")
    from compiler import PlanningConfig, compile_pddl
    from solver import solve_pddl
    from test_pddl_compiler import _village

    cfg = PlanningConfig()
    cfg.unroll_counters = False  # 计数器不展开，才会用到 ENHSP
    c = compile_pddl(_village(), "Kai", [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}],
                     config=cfg)
    res = solve_pddl(c.domain, c.problem, engines=["unified_planning"])
    assert res["success"] and "enhsp" in res["engine"], res.get("error")
    assert "-XX:SharedArchiveFile=" in os.environ["JAVA_TOOL_OPTIONS"]
    assert "-XX:+IgnoreUnrecognizedVMOptions" in os.environ["JAVA_TOOL_OPTIONS"]  # 老 JDK 也起得来
    assert [p.suffix for p in fresh.iterdir()] == [".jsa"]  # JVM 退出时写好了归档


def test_it_can_be_turned_off(fresh, monkeypatch):
    import solver

    monkeypatch.setattr(solver, "_ENHSP_CDS", False)
    before = os.environ.get("JAVA_TOOL_OPTIONS", "")
    assert solver._enhsp_class_cache() is None
    assert os.environ.get("JAVA_TOOL_OPTIONS", "") == before
