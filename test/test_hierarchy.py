"""两层规划（planner/hierarchy.py）：上层是编译器 schema 去掉"她在哪"、按路程算代价；
借口找缺口（没学会的动作 / 去不了的地方）；下层排除没选中的办法再求一次。用 lab 的快照，不连 Neo4j。"""

from __future__ import annotations

import json

import pytest

from test_cookbook import COOKBOOK, AdaInYard, _lab_snapshot, homestead, lab_planner  # noqa: F401  (fixtures)

STEW = [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}]


@pytest.fixture
def hierarchy(homestead):  # noqa: F811
    pytest.importorskip("unified_planning")
    import hierarchy as h

    return h


def _add_stew(snap, where, hops):
    """一份现成的炖菜放在离 Yard hops 跳的地方（中间串起几块地）。"""
    from content import apply_archetype

    prev = "Yard"
    for i in range(hops - 1):
        snap.objects[f"Lane{i}"] = ("Location", {})
        snap.edges["ADJACENT_TO"] |= {(prev, f"Lane{i}"), (f"Lane{i}", prev)}
        prev = f"Lane{i}"
    snap.objects[where] = ("Location", {})
    snap.edges["ADJACENT_TO"] |= {(prev, where), (where, prev)}
    spec = apply_archetype({"archetype": "stew"})
    snap.objects["Stew9"] = ("Item", {k: v for k, v in spec.items() if k not in ("script", "teaches")})
    snap.location["Stew9"] = where
    return snap


def test_before_reading_the_missing_piece_is_the_recipe(hierarchy):
    res = hierarchy.plan_two_level(_lab_snapshot("[]"), "Ada", STEW, hidden=set(COOKBOOK))
    assert not res.success and not res.plan
    assert [(g.kind, g.what, g.action) for g in res.gaps] == [("learn", "stew", "craft_kale_stew")]
    assert res.error == "you don't know how to make stew"  # 只说做出什么，不说要甘蓝、要灶台
    # 只有链条上的借口：别的菜做不出 stew，相关性剪枝剪掉了
    assert {n for n, _ in res.upper} <= {"pick_up", "craft_kale_stew", "give", "reach-goal"}
    assert "craft_cabbage_soup" not in res.upper_domain and "move" not in res.upper_domain
    assert [g.text() for g in hierarchy.diagnose(_lab_snapshot("[]"), "Ada", STEW, hidden=set(COOKBOOK))] == \
        ["you don't know how to make stew"]


def test_after_reading_the_upper_level_picks_the_way_and_the_lower_level_walks_it(hierarchy):
    res = hierarchy.plan_two_level(_lab_snapshot(json.dumps(COOKBOOK)), "Ada", STEW)
    assert res.success, res.error
    assert [n for n, _ in res.upper] == ["pick_up", "pick_up", "craft_kale_stew", "give", "reach-goal"]
    assert "(located-at Ada" not in res.upper_domain
    # 每个动作一个代价函数：做菜在 Cottage，离 Yard 1 跳，代价 2
    assert "(increase (total-cost) (cost-" in res.upper_domain and " Cottage) 2)" in res.upper_problem
    assert res.plan == [
        ("pick_up", ["Ada", "Kale1", "Yard"]),
        ("pick_up", ["Ada", "Kale2", "Yard"]),
        ("move", ["Ada", "Yard", "Cottage"]),
        ("craft_kale_stew", ["Ada", "Kale1", "Kale2", "KitchenHearth", "Cottage"]),
        ("move", ["Ada", "Cottage", "Yard"]),
        ("give", ["Ada", "kind:stew", "Keeper", "Yard"]),
    ]
    assert "move" not in res.excluded  # 只剩空间的动作留给下层


def test_cost_decides_between_making_it_and_fetching_one(hierarchy):
    near = hierarchy.plan_two_level(_add_stew(_lab_snapshot(json.dumps(COOKBOOK)), "Porch", 1), "Ada", STEW)
    assert near.success and "craft_kale_stew" not in [n for n, _ in near.upper]
    assert "craft_kale_stew" in near.excluded and ("pick_up", ["Ada", "Stew9", "Porch"]) in near.plan

    far = hierarchy.plan_two_level(_add_stew(_lab_snapshot(json.dumps(COOKBOOK)), "FarField", 6), "Ada", STEW)
    assert far.success and "craft_kale_stew" in [n for n, _ in far.upper]
    assert not any(a[1:2] == ["Stew9"] for _, a in far.plan)


def test_a_place_she_cant_get_to_is_the_missing_piece(hierarchy):
    snap = _lab_snapshot(json.dumps(COOKBOOK))
    snap.edges["ADJACENT_TO"] = set()  # 她知道 Cottage 在那儿，但不知道怎么过去
    res = hierarchy.plan_two_level(snap, "Ada", STEW)
    assert not res.success and [(g.kind, g.what) for g in res.gaps] == [("reach", "Cottage")]
    assert res.error == "you can't get to Cottage"


def test_what_only_an_unlearned_recipe_would_need_is_not_told(hierarchy):
    snap = _lab_snapshot("[]")
    for k in ("Kale1", "Kale2"):
        del snap.objects[k]
        del snap.location[k]
    # 没见过甘蓝：报"缺甘蓝"就等于说出了配方；不报，也不说不会做（连学会了都做不成）
    assert hierarchy.diagnose(snap, "Ada", STEW, hidden=set(COOKBOOK)) == []


def test_walking_goals_are_left_to_the_flat_planner(hierarchy):
    assert hierarchy.plan_two_level(_lab_snapshot("[]"), "Ada",
                                    [{"op": "person_at", "person": "Ada", "location": "Cottage"}]) is None


# ---------- 接进 goal_planner ----------

def test_planner_failure_says_whats_missing_first(lab_planner):  # noqa: F811
    import goal_planner

    res = goal_planner._plan_compiled(AdaInYard(), "Ada", STEW, {})
    assert res.error.startswith("What's missing: you don't know how to make stew. "
                                "There are things you haven't learned how to do yet; you haven't read: Cookbook"), res.error


def test_plan_mode_uses_two_levels(lab_planner, monkeypatch):  # noqa: F811
    import goal_planner
    from content import get_content

    monkeypatch.setitem(get_content().planning, "hierarchy", "plan")
    lab_planner["known"] = json.dumps(COOKBOOK)
    res = goal_planner._plan_compiled(AdaInYard(), "Ada", STEW, {})
    assert res.success and res.engine == "two-level"
    assert res.plan[3] == ("craft_kale_stew", ["Ada", "Kale1", "Kale2", "KitchenHearth", "Cottage"])
    # 关掉：不分层，也不诊断
    monkeypatch.setitem(get_content().planning, "hierarchy", "off")
    lab_planner["known"] = "[]"
    res = goal_planner._plan_compiled(AdaInYard(), "Ada", STEW, {})
    assert not res.success and "What's missing" not in res.error
