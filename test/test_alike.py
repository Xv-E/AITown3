"""一模一样的东西给大模型按种类说；点名的那件弄不到就换同类一件（不依赖 Neo4j）。

那局：Marta / Ren 的决策挑了 "Collect item -> Produce3"（在 Oskar 手上），卡住、求人、挂委托——
储藏柜里明明有两筐，Bo 摊上也在卖。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

import alike  # noqa: E402


class _World:
    def __init__(self, rows):
        self.rows = rows

    def run_query(self, query, **params):
        return list(self.rows)


def _row(name, kind, archetype="", portable=True, accepts=None, key=None):
    return {"name": name, "kind": kind, "archetype": archetype, "portable": portable, "accepts": accepts, "key": key}


DINER = [
    _row("Produce1", "produce", "produce"), _row("Produce2", "produce", "produce"),
    _row("Produce3", "produce", "produce"),
    _row("Cash_13", "cash", "cash"), _row("Cash_14", "cash", "cash"),
    _row("Counter", "diner_counter", "diner_counter", portable=False, accepts='["kind:cash", "kind:dish"]'),
    _row("Pantry", "chest", "chest", portable=False),
    _row("BrassKey", "key", "key"), _row("IronKey", "key", "key"),
    _row("Door", "door", "door", portable=False, accepts='["BrassKey"]'),
    _row("Letter", "letter"),  # 没有原型：作者手写的独一份
]


def test_which_things_are_interchangeable():
    got = alike.interchangeable(_World(DINER))
    assert {n for n, k in got.items() if k == "produce"} == {"Produce1", "Produce2", "Produce3"}
    assert got["Cash_13"] == "cash"
    assert "Counter" not in got and "Pantry" not in got  # 搬不走的设施
    assert "BrassKey" not in got  # 门点名要它：独一份
    assert got.get("IronKey") == "key"  # 没人点名的钥匙可以互换
    assert "Letter" not in got  # 没有原型
    assert alike.interchangeable(None) == {}


def test_fold_lists_alike_things_by_kind():
    m = alike.interchangeable(_World(DINER))
    assert alike.fold(["Produce1", "Counter", "Produce2", "Cash_13"], m) == ["2 produce", "Counter", "1 cash"]
    assert alike.fold(["Produce1", "Produce2"], m, tags={"Produce2": "Bo's"}) == ["1 produce", "1 produce (Bo's)"]


def test_entity_refs_offer_kind_targets():
    m = alike.interchangeable(_World(DINER))
    assert alike.entity_refs(["Produce1", "Produce2", "Produce3", "Counter", "BrassKey"], m) == \
        ["kind:produce (x3)", "Counter", "BrassKey"]
    assert "kind:<kind>" in alike.TARGET_NOTE


def test_sightings_say_how_many_not_each_one():
    from knowledge import describe_sighting

    m = alike.interchangeable(_World(DINER))
    new = {"Cash_13": "Lin", "Cash_14": "Lin", "Produce1": None, "Produce2": None, "Counter": None}
    kinds = {"Cash_13": "cash", "Cash_14": "cash", "Produce1": "produce", "Produce2": "produce",
             "Counter": "diner_counter"}
    text = describe_sighting("Diner", new, ["Produce3"], kinds, m)
    assert text == ("Saw at Diner: 2 produce, Counter (diner_counter). Saw Lin holding 2 cash at Diner. "
                    "No longer at Diner: 1 produce.")
    # 不给 alike 照旧一件件
    assert "Cash_13 (cash)" in describe_sighting("Diner", {"Cash_13": "Lin"}, [], kinds)


# ---------- 点名的那件弄不到：换同类一件 ----------

def _collect(monkeypatch, target, *, alike_map, kind_ok=True):
    import goal_planner
    import item_chain

    monkeypatch.setattr(alike, "interchangeable", lambda world: alike_map)
    monkeypatch.setattr(goal_planner, "_plan_collect_item",
                        lambda world, who, t: goal_planner.PlanResult(success=False, error=f"{t} is held by Oskar"))
    monkeypatch.setattr(goal_planner, "_compiled_fallback",
                        lambda *a, **k: goal_planner.PlanResult(success=False, error="no plan found"))
    monkeypatch.setattr(goal_planner, "_maybe_prepend_heal", lambda world, who, plan: plan)
    monkeypatch.setattr(item_chain, "load_world_view", lambda world, viewer=None, **_: object())
    take = [("take_out", ["Ren", "kind:produce", "Pantry", "Diner"])]
    monkeypatch.setattr(item_chain, "plan_obtain",
                        lambda view, who, ref: (take, "") if kind_ok else (None, "none anywhere"))
    return goal_planner._plan_for_goal_impl(_World([]), "Ren", {"goal": "Collect item", "target_entity": target})


def test_someone_elses_basket_becomes_any_basket(monkeypatch):
    res = _collect(monkeypatch, "Produce3", alike_map={"Produce3": "produce"})
    assert res.success and res.retarget == "kind:produce"
    assert res.plan[0][0] == "take_out"


def test_a_one_of_a_kind_thing_is_not_swapped(monkeypatch):
    res = _collect(monkeypatch, "BrassKey", alike_map={})
    assert not res.success and res.retarget == ""
    assert "held by" in (res.error or "") or "no plan" in (res.error or "")


def test_none_of_that_kind_anywhere_keeps_the_original_failure(monkeypatch):
    res = _collect(monkeypatch, "Produce3", alike_map={"Produce3": "produce"}, kind_ok=False)
    assert not res.success and res.retarget == ""


def test_the_adopted_goal_follows_the_swap(monkeypatch):
    """采纳计划时目标改成 kind:produce：办没办成按「手上有一筐」算，不再盯着 Produce3 来回拿。"""
    import goal_feasibility
    from goal_planner import PlanResult

    monkeypatch.setattr(goal_feasibility, "sanitize_goal_target", lambda world, who, goal, t: (t, None))
    monkeypatch.setattr(goal_feasibility, "is_goal_satisfied", lambda *a, **k: False)
    monkeypatch.setattr(goal_feasibility, "plan_for_goal", lambda world, who, data, engines=None: PlanResult(
        success=True, plan=[("take_out", ["Ren", "kind:produce", "Pantry", "Diner"])], retarget="kind:produce"))
    got = goal_feasibility.assess_goal(_World([]), "Ren", {"goal": "Collect item", "target_entity": "Produce3"})
    assert got.ok and got.goal_data["target_entity"] == "kind:produce"
    assert got.goal_data["instead_of"] == "Produce3"


def test_collect_item_says_kinds_are_fine():
    from goal_terms import get_goal_definition

    assert "kind:" in get_goal_definition("Collect item").description
