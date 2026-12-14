"""得失（planner/ledger.py）：规划的代价算上交出 / 用掉的自己的东西，事后算账给接委托用。
用 lab 的快照，不连 Neo4j。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


STEW = [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}]


def test_ledger_reads_out_what_it_costs():
    from ledger import Ledger

    led = Ledger(lost={"MyStew": 16.0}, steps=3, cash_out=2, cash_in=5)
    assert led.net == -13
    assert led.text() == "costs you 2 cash, MyStew (worth 16); gets you 5 cash; 3 steps"


# ---------- 挣钱：卖东西的代价、委托的实付 ----------

def test_selling_counts_what_she_gives_up(monkeypatch):
    import money

    snap = SimpleNamespace(
        objects={"Ada": ("Person", {}), "Tam": ("Person", {"trader": True}),
                 "Ring": ("Item", {"price": 20}), "Pebble": ("Item", {"price": 2})},
        holder={"Ring": "Ada", "Pebble": "Ada"}, location={"Ada": "Yard", "Tam": "Yard"},
        edges={"ADJACENT_TO": set()})
    sell = money.MoneyAction("sell", ["c", "i", "buyer", "l"], item="i", scale=0.5, others={"buyer": {"trader": True}})
    opts = {o.item: o for o in money.earning_options(snap, "Ada", {"sell": sell})}
    assert (opts["Ring"].amount, opts["Ring"].cost) == (10, 21)  # 走 0 跳 + 1，加上戒指本身 20
    assert (opts["Pebble"].amount, opts["Pebble"].cost) == (1, 3)
    free = {o.item: o.cost for o in money.earning_options(snap, "Ada", {"sell": sell}, coin_weight=0)}
    assert free == {"Ring": 1, "Pebble": 1}


def test_a_job_pays_only_what_the_poster_has(monkeypatch):
    import job_board
    import money

    monkeypatch.setattr(job_board, "open_requests", lambda world, exclude="": [
        {"poster": "Bo", "kind": "stew", "reward": 6}, {"poster": "Cy", "kind": "soup", "reward": 5},
        {"poster": "Di", "kind": "pie", "reward": 9}])
    monkeypatch.setattr(money, "have", lambda world, who: {"Bo": 10, "Cy": 2, "Di": 0}[who])
    jobs = money.paid_jobs(object(), "Ada")
    assert [(j["poster"], j["reward"]) for j in jobs] == [("Bo", 6), ("Cy", 2)]  # Di 一分钱没有：不列
    assert jobs[1]["text"] == "Cy pays 2 for soup (promised 5, has only 2)"
    assert jobs[0]["goal"]["reward"] == 6


# ---------- 接委托：算账 ----------

def _earn(monkeypatch, outcomes):
    """GameLoop._earn_first，假世界：每件委托的评估结果由 outcomes 给（poster -> (计划, Ledger)）。"""
    import goal_feasibility
    from game_loop import GameLoop

    def assess(world, name, goal, engines=None):
        plan, led = outcomes[goal["target_entity"]]
        return SimpleNamespace(ok=True, plan=plan, already_satisfied=False, ledger=led, goal_data=goal)

    monkeypatch.setattr(goal_feasibility, "assess_goal", assess)
    logs = []
    loop = SimpleNamespace(world=None, plan_engines=None, _log=lambda st, kind, text, reason="": logs.append((text, reason)))
    jobs = [{"goal": "Fulfil request", "target_entity": p, "args": ["kind:stew"], "reward": r} for p, r in
            (("Bo", 1), ("Cy", 6), ("Di", 7))]
    parked = SimpleNamespace(gaps=[{"kind": "money", "what": 5, "next": jobs}])
    state = SimpleNamespace(agent=SimpleNamespace(name="Ada"))
    return GameLoop._earn_first(loop, state, parked), logs


def test_she_skips_a_job_that_loses_money_and_picks_the_best_per_step(monkeypatch):
    from ledger import Ledger

    step = [("move", ["Ada", "Yard", "Cottage"])]
    got, logs = _earn(monkeypatch, {
        "Bo": (step, Ledger(steps=2, cash_out=5)),     # 买一碗 5 块交出去，只给 1：亏 4
        "Cy": (step, Ledger(steps=2)),                 # 田里的甘蓝做：净得 6，每步 3
        "Di": (step, Ledger(steps=7)),                 # 远：净得 7，每步 1
    })
    assert got.goal_data["target_entity"] == "Cy"
    assert [t for t, _ in logs if t.startswith("Not worth it")] == [t for t, _ in logs if "Bo" in t]
    assert any("costs you 5 cash" in r and r.endswith("→ -4") for _, r in logs)


def test_when_every_job_loses_she_takes_none(monkeypatch):
    from ledger import Ledger

    step = [("move", ["Ada", "Yard", "Cottage"])]
    got, _ = _earn(monkeypatch, {p: (step, Ledger(steps=1, cash_out=9)) for p in ("Bo", "Cy", "Di")})
    assert got is None
