"""lab 的食谱：Ada 一开始只知道屋里有本食谱，没读过就不会做菜；读了（动作 read）才会。不连 Neo4j。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def homestead():
    import content

    return content.use_packs(["homestead"])


def test_kitchen_recipes_are_in_the_cookbook(homestead):
    stew = homestead.actions["craft_kale_stew"]
    need = [r for r in stew["requires"] if r.get("prop") == "unread_cookbook"]
    assert need == [{"op": "prop_neq", "entity": "@c", "label": "Person", "prop": "unread_cookbook", "value": True,
                     "message": "You don't know how to make kale stew yet: it's in the cookbook"}]
    assert stew["rpg"]["book"] == "cookbook"
    # 不在灶台上做的不需要书
    assert not any(r.get("prop") == "unread_cookbook" for r in homestead.actions["craft_scarecrow"]["requires"])


class Graph:
    """够 graph_ops 读属性用：properties(n)。"""

    def __init__(self, props):
        self.props = props

    def run_query(self, q, **p):
        if "RETURN properties(n) AS p" in q:
            return [{"p": dict(self.props.get(p["name"], {}))}]
        return []


def test_cooking_needs_the_book_read_only_for_who_has_not(homestead):
    from graph_ops import check_condition

    need = next(r for r in homestead.actions["craft_kale_stew"]["requires"] if r.get("prop") == "unread_cookbook")
    ctx = {"c": "Ada", "actor": "Ada"}
    ok, why = check_condition(Graph({"Ada": {"unread_cookbook": True}}), need, ctx)
    assert not ok and "it's in the cookbook" in why
    assert check_condition(Graph({"Ada": {"unread_cookbook": False}}), need, ctx)[0]
    assert check_condition(Graph({"Ada": {}}), need, ctx)[0]  # 没这个属性（别的世界、玩家）照常会做


def test_read_teaches_the_cookbook(homestead):
    read = homestead.actions["read"]
    assert read["effects"] == [{"op": "set_prop", "entity": "@c", "label": "Person", "prop": "unread_cookbook",
                                "value": False}]
    assert [p["name"] for p in read["params"]] == ["c", "b", "l"]


def test_she_plans_to_read_before_she_cooks(homestead):
    from compiler import PlanningConfig, Snapshot, compile_pddl
    from content import apply_archetype
    from solver import solve_pddl

    def item(arch):
        spec = apply_archetype({"archetype": arch})
        props = {k: v for k, v in spec.items() if k not in ("script", "blueprint", "footprint")}
        props.update(((spec.get("script") or {}).get("initial_state") or {}))
        return ("Item", props)

    snap = Snapshot()
    snap.objects.update(
        Yard=("Location", {}), Cottage=("Location", {}),
        Ada=("Person", {"hp": 100, "unread_cookbook": True}),
        Kale1=item("kale"), Kale2=item("kale"), KitchenHearth=item("kitchen_hearth"), Cookbook=item("cookbook"),
    )
    snap.edges["ADJACENT_TO"] = {("Yard", "Cottage"), ("Cottage", "Yard")}
    snap.location.update(Ada="Yard", Kale1="Yard", Kale2="Yard", KitchenHearth="Cottage", Cookbook="Cottage")
    goal = [{"op": "has_item", "person": "@self", "item": "kind:stew"}]
    compiled = compile_pddl(snap, "Ada", goal, config=PlanningConfig(), content=homestead)
    result = solve_pddl(compiled.domain, compiled.problem, engines=["unified_planning"])
    assert result["success"], result.get("error")
    steps = [name for name, _ in compiled.decode(result["plan"])]
    assert "read" in steps and "craft_kale_stew" in steps
    assert steps.index("read") < steps.index("craft_kale_stew")


class LabWorld:
    """lab 的缩小版：Ada 在 Yard，甘蓝在院子里，灶台和食谱在屋里。"""

    def __init__(self, unread=True):
        self.unread = unread

    def run_query(self, q, **k):
        if "RETURN properties(p) AS p" in q:
            return [{"p": {"name": "Ada", "unread_cookbook": self.unread}}]
        if "-[:LOCATED_AT]->(l:Location) RETURN l.name AS l " in q:
            return [{"l": "Yard"}]
        if "UNWIND [here] + nexts" in q:
            return [
                {"l": "Yard", "n": "Kale1", "k": "kale", "is_here": True},
                {"l": "Cottage", "n": "KitchenHearth", "k": "kitchen_hearth", "is_here": False},
                {"l": "Cottage", "n": "Cookbook", "k": "cookbook", "is_here": False},
            ]
        if "portable, true) = false" in q:
            return [{"k": "kitchen_hearth"}]
        if "toLower(coalesce(b.item_kind, '')) = $k" in q:
            return [{"b": "Cookbook", "l": "Cottage", "h": None}] if k.get("k") == "cookbook" else []
        return []


def test_unread_cookbook_hides_its_recipes_in_talk(homestead):
    import dialogue_service as ds

    brief = ds.surroundings_brief(LabWorld(unread=True), "Ada")
    assert "Kale stew" not in brief
    assert ("You know there is a cookbook (Cookbook at Cottage), but you haven't read it, "
            "so you don't know its recipes yet.") in brief
    assert 'you can agree to read it and then cook it for them (set "promise" to the dish)' in brief
    after = ds.surroundings_brief(LabWorld(unread=False), "Ada")
    assert "Recipes you know" in after and "Kale stew (stew) = 2 kale at a kitchen hearth" in after
    assert "haven't read it" not in after


def test_lab_starts_with_an_unread_cookbook():
    world = json.loads((ROOT / "worlds" / "lab.json").read_text(encoding="utf-8"))
    ada = json.loads((ROOT / "worlds" / "lab" / "npc.json").read_text(encoding="utf-8"))
    book = next(i for i in world["items"] if i["name"] == "Cookbook")
    assert book == {"name": "Cookbook", "archetype": "cookbook", "located_at": "Cottage"}
    assert ada["props"]["unread_cookbook"] is True
    assert world["facts"][0]["known_by"] == ["Ada"] and "cookbook" in world["facts"][0]["text"]


def _lab_snapshot(unread=True):
    from compiler import Snapshot
    from content import apply_archetype

    def item(arch):
        spec = apply_archetype({"archetype": arch})
        props = {k: v for k, v in spec.items() if k not in ("script", "blueprint", "footprint")}
        props.update(((spec.get("script") or {}).get("initial_state") or {}))
        return ("Item", props)

    snap = Snapshot()
    snap.objects.update(
        Yard=("Location", {}), Cottage=("Location", {}),
        Ada=("Person", {"hp": 100, "unread_cookbook": unread}), Keeper=("Person", {"hp": 100}),
        Kale1=item("kale"), Kale2=item("kale"), KitchenHearth=item("kitchen_hearth"), Cookbook=item("cookbook"),
    )
    snap.edges["ADJACENT_TO"] = {("Yard", "Cottage"), ("Cottage", "Yard")}
    snap.location.update(Ada="Yard", Keeper="Yard", Kale1="Yard", Kale2="Yard", KitchenHearth="Cottage",
                         Cookbook="Cottage")
    return snap


class AdaInYard:
    def run_query(self, q, **k):
        if "MATCH (p:Person {name: $n})-[:LOCATED_AT]" in q:
            return [{"loc": "Yard"}]
        return []


@pytest.fixture
def lab_planner(homestead, monkeypatch):
    import compiler
    import goal_planner
    import knowledge

    state = {"unread": True}
    monkeypatch.setattr(compiler, "load_snapshot", lambda world: _lab_snapshot(state["unread"]))
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(
        places={"Yard", "Cottage"},
        items={"Kale1": ("Yard", None), "Kale2": ("Yard", None), "Cookbook": ("Cottage", None)}))
    monkeypatch.setattr(goal_planner, "_plan_go_to_location", lambda w, c, where, explore=False:
                        goal_planner.PlanResult(success=True, plan=[("move", [c, "Yard", where])]))
    return state


def test_unknown_recipes_are_not_in_her_head(homestead):
    from knowledge import unknown_actions

    hidden = unknown_actions({"unread_cookbook": True}, homestead.actions)
    assert "craft_kale_stew" in hidden and "craft_scarecrow" not in hidden and "read" not in hidden
    assert unknown_actions({"unread_cookbook": False}, homestead.actions) == set()


def test_without_the_recipe_the_plan_stops_at_reading_the_book(lab_planner):
    import goal_planner

    want = [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}]
    res = goal_planner._plan_compiled(AdaInYard(), "Ada", want, {})
    # 不知道配方就连不通；手边有本没读的食谱：计划只到读它为止
    assert res.success and goal_planner.is_clue_plan(res.engine), res.error
    assert res.engine == "clue:read Cookbook"
    assert res.plan == [("move", ["Ada", "Yard", "Cottage"]), ("read", ["Ada", "Cookbook", "Cottage"])]

    # 读过了：配方在脑子里了，整条路连通
    lab_planner["unread"] = False
    res = goal_planner._plan_compiled(AdaInYard(), "Ada", want, {})
    assert res.success and not goal_planner.is_clue_plan(res.engine), res.error
    steps = [name for name, _ in res.plan]
    assert "craft_kale_stew" in steps and "read" not in steps and steps[-1] == "give"


def test_no_book_to_read_means_no_plan(lab_planner, monkeypatch):
    import goal_planner

    monkeypatch.setattr(goal_planner, "_learning_action", lambda book: "")
    res = goal_planner._plan_compiled(AdaInYard(), "Ada", [{"op": "has_item", "person": "Keeper",
                                                            "item": "kind:stew"}], {})
    assert not res.success and "you don't know the recipes in your unread cookbook yet" in res.error
