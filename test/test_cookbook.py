"""学来的知识：东西（书、信、地图……）上写着能教什么（原型的 teaches），人记着学会了哪些动作
（Person.known_actions）。lab 的食谱教几道菜；Ada 一开始一道都不会，读了（动作 read → learn）才会。
不连 Neo4j。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COOKBOOK = ["craft_bread", "craft_cabbage_soup", "craft_herbal_tonic", "craft_kale_stew", "craft_pumpkin_pie"]


@pytest.fixture
def homestead():
    import content

    return content.use_packs(["homestead"])


def test_the_cookbook_teaches_dishes_and_recipes_know_nothing_of_books(homestead):
    from knowledge import learnable_actions, teaches

    assert teaches({"archetype": "cookbook"}, homestead) == {"actions": COOKBOOK, "places": [], "facts": []}
    assert learnable_actions(homestead) == set(COOKBOOK)
    # 配方本身不提书；要学的动作自动多一条 knows 条件
    assert "book" not in homestead.actions["craft_kale_stew"]["rpg"]
    need = [r for r in homestead.actions["craft_kale_stew"]["requires"] if r.get("op") == "knows"]
    assert need == [{"op": "knows", "person": "@c", "action": "craft_kale_stew",
                     "message": "You don't know how to make kale stew yet: you have to learn it first"}]
    assert not any(r.get("op") == "knows" for r in homestead.actions["craft_scarecrow"]["requires"])
    # 东西自己也可以写（一封信教一个地方、一件事）
    letter = {"teaches": json.dumps({"places": ["Cave"], "facts": ["Secret"]})}
    assert teaches(letter, homestead) == {"actions": [], "places": ["Cave"], "facts": ["Secret"]}


class Graph:
    """够 graph_ops 用：properties(n) 和写 known_actions / KNOWS_*。"""

    def __init__(self, props):
        self.props = props
        self.links = []

    def run_query(self, q, **p):
        if "RETURN properties(n) AS p" in q:
            return [{"p": dict(self.props.get(p["name"], {}))}]
        if "SET p.known_actions = $v" in q:
            self.props.setdefault(p["n"], {})["known_actions"] = p["v"]
        elif "MERGE (p)-[:KNOWS_" in q:
            self.links.append((p["n"], p.get("l") or p.get("f")))
        return []


def test_only_who_has_learned_it_can_cook(homestead):
    from graph_ops import check_condition

    need = next(r for r in homestead.actions["craft_kale_stew"]["requires"] if r.get("op") == "knows")
    ctx = {"c": "Ada", "actor": "Ada"}
    ok, why = check_condition(Graph({"Ada": {"known_actions": "[]"}}), need, ctx)
    assert not ok and why == "You don't know how to make kale stew yet: you have to learn it first"
    assert check_condition(Graph({"Ada": {"known_actions": '["craft_kale_stew"]'}}), need, ctx)[0]
    assert check_condition(Graph({"Ada": {}}), need, ctx)[0]  # 没这个属性（玩家、别的世界）照常会做


def test_reading_learns_whatever_it_carries(homestead):
    from graph_ops import apply_op, check_condition

    read = homestead.actions["read"]
    assert read["effects"] == [{"op": "learn", "person": "@c", "from": "@b"}]
    g = Graph({"Ada": {"known_actions": '["craft_scarecrow"]'}, "Cookbook": {"archetype": "cookbook"},
               "Letter": {"teaches": json.dumps({"places": ["Cave"]})}, "Rock": {"archetype": "stone"}})
    ctx = {"c": "Ada", "b": "Cookbook", "actor": "Ada"}
    assert check_condition(g, read["requires"][1], ctx)[0]
    assert not check_condition(g, read["requires"][1], dict(ctx, b="Rock"))[0]  # 石头上没什么可学
    apply_op(g, read["effects"][0], ctx)
    assert json.loads(g.props["Ada"]["known_actions"]) == sorted(COOKBOOK + ["craft_scarecrow"])
    apply_op(g, read["effects"][0], dict(ctx, b="Letter"))
    assert g.links == [("Ada", "Cave")]


def test_reading_teaches_nothing_new_to_who_knew_it_all(homestead):
    from graph_ops import learn_from

    g = Graph({"Keeper": {}, "Cookbook": {"archetype": "cookbook"}})
    assert learn_from(g, "Keeper", "Cookbook")["actions"] == []
    assert "known_actions" not in g.props["Keeper"]


class LabWorld:
    """lab 的缩小版：Ada 在 Yard，甘蓝在院子里；灶台和食谱在屋里，食谱她见过。"""

    def __init__(self, known="[]"):
        self.known = known

    def run_query(self, q, **k):
        if "collect(DISTINCT l.name) AS places" in q:
            return [{"p": {"name": "Ada", "known_actions": self.known}, "places": ["Yard", "Cottage"],
                     "facts": ["CookbookInCottage"]}]
        if "OPTIONAL MATCH (p)-[s:SAW]->(a:Item)" in q:
            return [{"n": "Cookbook", "p": {"archetype": "cookbook"}, "at": "Cottage", "by": None},
                    {"n": "Kale1", "p": {"archetype": "kale"}, "at": "Yard", "by": None}]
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
        return []


def test_what_she_hasnt_learned_stays_out_of_talk(homestead):
    import dialogue_service as ds

    brief = ds.surroundings_brief(LabWorld(), "Ada")
    assert "Kale stew" not in brief
    # 带上书的说明（封面上看得到的），但不列它教哪几道菜
    assert ("You know of Cookbook at Cottage (a stained, dog-eared cookbook: soups, stews, bread, pies, a tonic "
            "or two), but you haven't read it, so you don't know what it teaches yet.") in brief
    assert "promise" not in brief  # 答不答应是通用规则
    assert "cookbook" not in brief.split("haven't read it")[1].lower()  # 不点名书的种类、不教她怎么做
    after = ds.surroundings_brief(LabWorld(known=json.dumps(COOKBOOK)), "Ada")
    assert "Recipes you know" in after and "Kale stew (stew) = 2 kale at a kitchen hearth" in after
    assert "haven't read it" not in after


def test_lab_starts_knowing_none_of_the_cookbook():
    world = json.loads((ROOT / "worlds" / "lab.json").read_text(encoding="utf-8"))
    ada = json.loads((ROOT / "worlds" / "lab" / "npc.json").read_text(encoding="utf-8"))
    book = next(i for i in world["items"] if i["name"] == "Cookbook")
    assert book == {"name": "Cookbook", "archetype": "cookbook", "located_at": "Cottage"}
    assert ada["props"]["known_actions"] == []
    # 事实只说书在哪，读没读过由 known_actions 说了算（不会读完还写着"从没打开过"）
    assert world["facts"][0]["text"] == "There is an old cookbook on the shelf in the cottage."


def _lab_snapshot(known):
    from compiler import Snapshot
    from content import apply_archetype

    def item(arch):
        spec = apply_archetype({"archetype": arch})
        props = {k: v for k, v in spec.items() if k not in ("script", "blueprint", "footprint", "teaches")}
        props.update(((spec.get("script") or {}).get("initial_state") or {}))
        return ("Item", props)

    snap = Snapshot()
    snap.objects.update(
        Yard=("Location", {}), Cottage=("Location", {}),
        Ada=("Person", {"hp": 100, "known_actions": known}), Keeper=("Person", {"hp": 100}),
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

    state = {"known": "[]"}
    monkeypatch.setattr(compiler, "load_snapshot", lambda world: _lab_snapshot(state["known"]))
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(
        places={"Yard", "Cottage"},
        items={"Kale1": ("Yard", None), "Kale2": ("Yard", None), "Cookbook": ("Cottage", None)}))
    monkeypatch.setattr(goal_planner, "_plan_go_to_location", lambda w, c, where, explore=False:
                        goal_planner.PlanResult(success=True, plan=[("move", [c, "Yard", where])]))
    return state


def test_unknown_actions_are_not_in_her_head(homestead):
    from knowledge import unknown_actions

    hidden = unknown_actions({"known_actions": "[]"}, homestead)
    assert hidden == set(COOKBOOK) and "read" not in hidden
    assert unknown_actions({"known_actions": json.dumps(COOKBOOK)}, homestead) == set()
    assert unknown_actions({}, homestead) == set()


def test_without_the_recipe_there_is_no_plan_until_she_reads(lab_planner):
    import goal_planner

    want = [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}]
    res = goal_planner._plan_compiled(AdaInYard(), "Ada", want, {})
    # 不会做就连不通，如实说：还有没学会的，哪些东西她还没读；不说缺的是哪条，也不替她决定去读
    assert not res.success and not res.plan
    assert res.error.startswith("What's missing: you don't know how to make stew. "
                                "There are things you haven't learned how to do yet; you haven't read: Cookbook "
                                "(a stained, dog-eared cookbook: soups, stews, bread, pies, a tonic or two). "
                                "Compiled PDDL:"), res.error

    # 她自己读过了：学会了，整条路连通
    lab_planner["known"] = json.dumps(COOKBOOK)
    res = goal_planner._plan_compiled(AdaInYard(), "Ada", want, {})
    assert res.success, res.error
    steps = [name for name, _ in res.plan]
    assert "craft_kale_stew" in steps and "read" not in steps and steps[-1] == "give"


def test_reading_again_is_nothing_to_do(homestead):
    from goal_feasibility import idle_note

    g = Graph({"Ada": {"known_actions": "[]"}, "Cookbook": {"archetype": "cookbook"}})
    assert idle_note(g, "Ada", "read", ["Cookbook"]) == ""
    g.props["Ada"]["known_actions"] = json.dumps(COOKBOOK)
    assert idle_note(g, "Ada", "read", ["Cookbook"]) == "There is nothing new for Ada to learn from Cookbook"


def test_lab_orchard_is_out_of_sight_and_the_note_tells_where(homestead):
    from graph_ops import learn_from

    world = json.loads((ROOT / "worlds" / "lab.json").read_text(encoding="utf-8"))
    links = {frozenset((a["a"], a["b"])) for a in world["adjacencies"]}
    # 从院子（她开局在那儿）和田里（她干活的地方）都看不到果园：得走过小路，或看纸条
    assert frozenset(("Field", "Lane")) in links and frozenset(("Lane", "Orchard")) in links
    assert not any("Orchard" in l and ("Yard" in l or "Field" in l) for l in links)
    items = {i["name"]: i for i in world["items"]}
    assert items["Pumpkin1"]["located_at"] == "Orchard" and items["Wheat1"]["located_at"] == "Yard"
    assert items["Note"] == {"name": "Note", "archetype": "note", "located_at": "Yard",
                             "teaches": {"places": ["Orchard"]}}
    g = Graph({"Ada": {"known_actions": "[]"}, "Note": {"archetype": "note", "teaches": json.dumps(
        items["Note"]["teaches"])}})
    assert learn_from(g, "Ada", "Note")["places"] == ["Orchard"] and g.links == [("Ada", "Orchard")]
