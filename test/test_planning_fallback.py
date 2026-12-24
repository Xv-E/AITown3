"""拿东西 / 用东西：规则路径排不出来时交给编译 PDDL（planning.json 的 fallback）。
起因：lab_survival 里 Ada 答应拿豆子，目标 Collect item Beans1，规则只会捡地上的，豆子在箱子里，报
"Beans1 is not at any location"，再也没去拿。不连 Neo4j，编译 PDDL 用假的代替。"""

from __future__ import annotations

import pytest

TAKE_OUT = [("move", ["Ada", "Yard", "Cottage"]), ("take_out", ["Ada", "Beans1", "Chest", "Cottage"])]


@pytest.fixture
def base_pack():
    import content

    return content.use_packs(["base"])


class BeansInChest:
    """Ada 在 Yard，手上什么也没有；Beans1 在 Cottage 的箱子里，地上没有别的豆子。"""

    def run_query(self, q, **k):
        if "MATCH (b:Item)-[:CONTAINS]->(i:Item {name: $n})" in q:
            return [{"box": "Chest"}] if k.get("n") == "Beans1" else []
        if "RETURN coalesce(i.item_kind, '') AS kind, coalesce(i.portable, true) AS portable" in q:
            return [{"kind": "canned", "portable": True}]
        if "MATCH (p:Person {name: $n})-[:LOCATED_AT]" in q:
            return [{"loc": "Yard"}]
        return []

    def list_entities(self, label):
        return ["Ada", "Keeper"] if label == "Person" else ["Beans1", "Chest"]


@pytest.fixture
def compiled(monkeypatch):
    """假的编译 PDDL：记下要它达成什么，排出"走过去、从箱子取出"。"""
    import goal_planner

    seen = []

    def fake(world, character, want, buf, goal_data=None):
        seen.append(want)
        return goal_planner.PlanResult(success=True, plan=list(TAKE_OUT), engine="compiled:test")

    monkeypatch.setattr(goal_planner, "_plan_compiled", fake)
    monkeypatch.setattr(goal_planner, "_maybe_prepend_heal", lambda w, c, plan: plan)
    return seen


def _fallback(monkeypatch, goals):
    import compiler

    real = compiler.load_config
    monkeypatch.setattr(compiler, "load_config", lambda overrides=None: real({"fallback": list(goals)}))


def test_collecting_a_named_item_from_a_chest_is_planned_by_pddl(base_pack, compiled):
    import goal_planner

    res = goal_planner._plan_for_goal_impl(BeansInChest(), "Ada", {"goal": "Collect item", "target_entity": "Beans1"})
    assert res.success and res.plan == TAKE_OUT
    assert compiled == [[{"op": "has_item", "person": "@self", "item": "Beans1"}]]


def test_without_the_fallback_the_rule_error_is_plain(base_pack, compiled, monkeypatch):
    import goal_planner

    _fallback(monkeypatch, [])
    res = goal_planner._plan_for_goal_impl(BeansInChest(), "Ada", {"goal": "Collect item", "target_entity": "Beans1"})
    assert not res.success and compiled == []
    assert "Beans1 is in Chest" in res.error


def test_when_pddl_fails_too_both_reasons_are_kept(base_pack, monkeypatch):
    import goal_planner

    monkeypatch.setattr(goal_planner, "_plan_compiled", lambda *a, **k: goal_planner.PlanResult(
        success=False, error="Goal is impossible in this world"))
    res = goal_planner._plan_for_goal_impl(BeansInChest(), "Ada", {"goal": "Collect item", "target_entity": "Beans1"})
    assert not res.success
    assert "Beans1 is in Chest" in res.error and "Goal is impossible in this world" in res.error


# ----- 对某物使用东西：工具在箱子里 -----

FETCH_BUCKET = [("move", ["Ada", "Yard", "Cottage"]), ("take_out", ["Ada", "Bucket", "Chest", "Cottage"])]


def _garden_view(accepts_kind=""):
    """Ada 在 Yard；水桶在 Cottage 的箱子里（规则链拿不到）；花园在 Field，用水桶浇。"""
    from item_chain import ItemInfo, Recipe, WorldView

    garden = ItemInfo("Garden", kind="garden", portable=False, location="Field")
    if accepts_kind:
        garden.props["accepts_from"] = [f"kind:{accepts_kind}"]
    return WorldView(
        adjacency={"Yard": ["Cottage", "Field"], "Cottage": ["Yard"], "Field": ["Yard"]},
        items={"Bucket": ItemInfo("Bucket", kind="bucket"), "Garden": garden},
        person_loc={"Ada": "Yard"},
        recipes=[] if accepts_kind else [Recipe("Bucket", "Garden")],
    )


@pytest.fixture
def garden(monkeypatch):
    import goal_planner
    import item_chain

    seen = []

    def fake(world, character, want, buf, goal_data=None):
        seen.append(want)
        return goal_planner.PlanResult(success=True, plan=list(FETCH_BUCKET), engine="compiled:test")

    monkeypatch.setattr(goal_planner, "_plan_compiled", fake)
    monkeypatch.setattr(goal_planner, "_maybe_prepend_heal", lambda w, c, plan: plan)
    monkeypatch.setattr(item_chain, "load_world_view", lambda world, viewer=None, **_: _garden_view())
    return seen


def test_a_kind_the_target_accepts_is_fetched_as_a_kind(base_pack, garden, monkeypatch):
    import goal_planner
    import item_chain

    monkeypatch.setattr(item_chain, "load_world_view", lambda world, viewer=None, **_: _garden_view("water"))
    res = goal_planner._plan_for_goal_impl(BeansInChest(), "Ada", {"goal": "Use item on", "target_entity": "Garden"})
    assert res.success, res.error
    assert garden == [[{"op": "has_item", "person": "@self", "item": "kind:water"}]]
    assert res.plan[-1] == ("use_on", ["Ada", "kind:water", "Garden", "Field", "Field"])


def test_use_on_without_the_fallback_stays_a_rule_failure(base_pack, garden, monkeypatch):
    import goal_planner

    _fallback(monkeypatch, [])
    res = goal_planner._plan_for_goal_impl(BeansInChest(), "Ada", {"goal": "Use item on", "target_entity": "Garden"})
    assert not res.success and garden == []
    assert "Bucket cannot be picked up" in res.error


def test_use_on_keeps_both_reasons_when_pddl_fails_too(base_pack, garden, monkeypatch):
    import goal_planner

    monkeypatch.setattr(goal_planner, "_plan_compiled", lambda *a, **k: goal_planner.PlanResult(
        success=False, error="Goal is impossible in this world"))
    res = goal_planner._plan_for_goal_impl(BeansInChest(), "Ada", {"goal": "Use item on", "target_entity": "Garden"})
    assert not res.success
    assert "Bucket cannot be picked up" in res.error and "Goal is impossible in this world" in res.error


def test_nothing_usable_means_no_pddl_call(base_pack, garden, monkeypatch):
    import goal_planner
    import item_chain
    from item_chain import WorldView

    monkeypatch.setattr(item_chain, "load_world_view", lambda world, viewer=None, **_: WorldView(person_loc={"Ada": "Yard"}))
    res = goal_planner._plan_for_goal_impl(BeansInChest(), "Ada", {"goal": "Use item on", "target_entity": "Garden"})
    assert not res.success and garden == []
    assert "Nothing can be used on Garden" in res.error
