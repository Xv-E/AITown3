"""规则模式的村庄（worlds/riverbend.json）：不靠大模型也有活干。整整 30 天的验收是 scripts/growth_lab.py，这里只跑开头。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1] / "scripts"))


@pytest.fixture
def run(world, monkeypatch):
    import decision_model
    import game_loop
    import growth_lab
    import llm_router
    import trace_util
    from director import build_from_blueprint, load_world

    # block_llm 改的是模块本身：先让 monkeypatch 记住原样，测完还原
    for mod, names in ((llm_router, ("invoke_primary", "invoke_local_gbnf", "invoke_structured", "primary_available")),
                       (decision_model, ("available", "ask")), (trace_util, ("record_trace",)),
                       (game_loop, ("SURVIVAL_BUDGET_SEC",))):
        for name in names:
            monkeypatch.setattr(mod, name, getattr(mod, name))
    calls = growth_lab.block_llm()
    build_from_blueprint(world, load_world("riverbend"), clear=True)
    r = growth_lab.Run(world)
    r.calls = calls
    yield r
    r.loop.close()


def _until(run, seconds):
    done = []
    while run.loop.sim_time < seconds:
        run.done.clear()
        res = run.loop.tick(run.step(seconds - run.loop.sim_time), auto_plan=True, max_decisions_per_tick=0)
        assert not [a for a in res["agents"] if a.get("error")]
        done += [(who, a["action"], [str(x) for x in a.get("args") or []]) for who, a in run.done if a.get("success")]
    return done


def test_the_village_works_on_rules_alone(run):
    done = _until(run, 25)
    assert {who for who, act, _ in done if act not in ("wait", "talk")} == set(run.names), done
    assert [d for d in done if "WorkshopSite" in d[2]], done
    assert run.calls == []


def test_when_the_logs_run_out_they_bring_the_stone(run):
    """工地缺木头又缺石头，木头采光了：以前只看第一条告警，全村干等着。"""
    run.world.run_query("MATCH (i:Item {name: 'Woodlot'}) SET i.stock = 0")
    done = _until(run, 25)
    assert [d for d in done if d[1] == "gather_collect_stone"], done
    assert [d for d in done if "WorkshopSite" in d[2]], done
