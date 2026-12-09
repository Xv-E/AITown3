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


# ---------- 计数类目标：上层只迈一步，挑的办法不够就说出来 ----------

@pytest.fixture
def every_pack():
    pytest.importorskip("unified_planning")
    import content

    return content.use_packs(None)


def _village_needing(n, logs=0, tree=0, axe_on_ground=False):
    from test_pddl_compiler import _item, _village

    s = _village()
    s.objects["Site"] = _item("house_site", need_log=n)
    for i in range(3, logs + 1):
        s.objects[f"Log{i}"] = _item("log")
        s.location[f"Log{i}"] = "Forest"
    if tree:
        s.objects["Oak"] = ("Item", {"item_kind": "tree", "portable": False, "logs": tree, "value": 0})
        s.location["Oak"] = "Forest"
    if axe_on_ground:
        s.objects["Axe1"] = _item("axe")
        s.location["Axe1"] = "Forest"
    return s


NEED_NO_LOGS = [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}]


def test_for_a_count_the_upper_level_takes_one_step():
    import hierarchy as h
    from compiler import Snapshot

    snap = Snapshot()
    snap.objects["Site"] = ("Item", {"need_log": 6})
    snap.objects["Kai"] = ("Person", {"coins": 3})
    assert h.one_step(NEED_NO_LOGS, snap, "Kai") == [dict(NEED_NO_LOGS[0], value=5)]
    assert h.one_step([{"op": "prop_gte", "entity": "@self", "prop": "coins", "value": 10}], snap, "Kai")[0]["value"] == 4
    assert h.one_step([{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 5}], snap, "Kai")[0]["value"] == 5


def test_six_logs_are_planned_as_one_by_the_upper_level_and_all_by_the_lower(every_pack):
    import hierarchy as h

    res = h.plan_two_level(_village_needing(6, logs=8), "Kai", NEED_NO_LOGS)
    assert res.success, res.error
    assert [n.split("--n")[0] for n, _ in res.upper].count("use_on--log--site") == 1  # 上层只想一根
    assert [a for a, _ in res.plan].count("use_on") == 6 and len(res.plan) <= 17  # 下层一趟拿完


def test_when_the_picked_way_cant_finish_it_she_is_told_not_rescued(every_pack):
    import hierarchy as h

    # 地上只有两根，另外两根得去砍树；上层只看一步，挑了"捡"
    res = h.plan_two_level(_village_needing(4, tree=3, axe_on_ground=True), "Kai", NEED_NO_LOGS)
    assert not res.success
    # 地上两根就是这个办法能做到的：说出还差多少
    assert [(g.kind, g.what) for g in res.gaps] == [("method", "pick up then use on, enough for 2 of 4")]
    assert "gather_fell_log" in res.excluded  # 排除用的是原名（不是 gather_fell_log--n1 这种档位名）
    assert res.gaps[0].text() == "the way you picked (pick up then use on, enough for 2 of 4) can't get it all done"


def test_plan_mode_hands_it_to_the_agent_instead_of_planning_flat(every_pack, monkeypatch):
    import compiler
    import goal_planner
    import knowledge

    monkeypatch.setitem(every_pack.planning, "hierarchy", "plan")
    monkeypatch.setattr(compiler, "load_snapshot", lambda world: _village_needing(4, tree=3, axe_on_ground=True))
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(omniscient=True))

    class World:
        def run_query(self, q, **k):
            return [{"loc": "Village"}] if "RETURN l.name AS loc" in q else []

    res = goal_planner._plan_compiled(World(), "Kai", NEED_NO_LOGS, {})
    assert not res.success
    assert res.error.startswith("What's missing: the way you picked (pick up then use on, enough for 2 of 4) "
                                "can't get it all done.")
    assert res.gaps == [{"kind": "method", "what": "pick up then use on, enough for 2 of 4"}]
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in res.error)  # 进提示词的话里没有中文的内部报错
