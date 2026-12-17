"""餐厅世界（worlds/diner.json + content/diner）：经济循环里的每一环规划器都排得出来。
快照 + 真实规划器，不连 Neo4j。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("actions", "planner", "agent", "test"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from compiler import PlanningConfig, Snapshot, compile_pddl  # noqa: E402
from content import use_packs  # noqa: E402
from test_pddl_compiler import _item, _solve  # noqa: E402

LINKS = [("Square", "Diner"), ("Square", "Market"), ("Market", "Garden"), ("Square", "Lodgings")]


def _town(where: dict, owns=(), **things) -> Snapshot:
    """things：名字 -> (原型, 在哪 / 谁手上, 额外属性)。where：人 -> 地点。owns：(人, 东西) 归谁。"""
    use_packs(["rpg", "diner"])
    snap = Snapshot()
    for loc in ("Square", "Diner", "Market", "Garden", "Lodgings"):
        snap.objects[loc] = ("Location", {})
    for who, loc in where.items():
        snap.objects[who] = ("Person", {"hp": 100, **({"trader": True} if who == "Bo" else {})})
        snap.location[who] = loc
    for name, (arch, at, extra) in things.items():
        snap.objects[name] = _item(arch, **extra)
        if at in where:
            snap.holder[name] = at
        elif at in snap.objects and snap.objects[at][0] == "Item":
            snap.edges.setdefault("CONTAINS", set()).add((at, name))
        else:
            snap.location[name] = at
    for who in where:  # 手上几张钞票（真实世界里 money.with_cash_counts 写进快照）
        snap.objects[who][1]["coins"] = sum(1 for n, h in snap.holder.items() if h == who and things[n][0] == "cash")
    snap.edges["ADJACENT_TO"] = {(a, b) for a, b in LINKS} | {(b, a) for a, b in LINKS}
    if owns:
        snap.edges["OWNS"] = set(owns)
    return snap


# 柜台是 Marta 的店面容器，里面一碗炖菜（她的；挂没挂着卖看卖货委托，规划时问规则：rule_facts.deals_for）
COUNTER = ("diner_counter", "Diner", {})
BOWL = ("bowl_of_stew", "Counter", {"price": 1})
MARTAS = (("Marta", "Counter"), ("Marta", "Bowl1"))


def _plan(snap, who, goal):
    _, plan = _solve(compile_pddl(snap, who, goal, config=PlanningConfig()))
    return plan


def _plan_without(snap, who, goal, *exclude):
    _, plan = _solve(compile_pddl(snap, who, goal, config=PlanningConfig(exclude_actions=set(exclude))))
    return plan


FOOD = [{"op": "has_item", "person": "@self", "item": "kind:food"}]


def test_a_hungry_customer_buys_a_bowl_off_the_counter():
    """柜台上的碗是 Marta 的、她挂着卖：规划出来是跟她按类买一碗（到店里、付 1），不是白拿（take_out 是偷）。"""
    from rule_facts import deals_for
    from solver import solve_pddl

    snap = _town({"Oskar": "Square", "Marta": "Diner"}, owns=MARTAS, Counter=COUNTER, Bowl1=BOWL,
                 Note1=("cash", "Oskar", {}))
    deals = deals_for(snap, "Oskar", offers=[("Marta", "bowl_of_stew")])
    _, plan = _solve(compile_pddl(snap, "Oskar", FOOD, config=PlanningConfig(extra_actions=deals)))
    assert plan == [("move", ["Oskar", "Square", "Diner"]),
                    ("deal", ["Oskar", "Marta", '[{"item":"kind:bowl_of_stew","op":"has_item","person":"Oskar"}]', "1"]),
                    ("await_deal", ["Oskar", "Marta", '[{"item":"kind:bowl_of_stew","op":"has_item","person":"Oskar"}]'])], plan
    assert deals_for(snap, "Oskar") == [], "not on sale: nothing to buy"
    c = compile_pddl(snap, "Oskar", FOOD, config=PlanningConfig(exclude_actions={"craft_bowl_of_stew"}))
    assert not solve_pddl(c.domain, c.problem, engines=["unified_planning"])["success"], "and taking it is stealing"


def test_the_owner_takes_her_own_bowl_out():
    snap = _town({"Marta": "Diner"}, owns=MARTAS, Counter=COUNTER, Bowl1=BOWL)
    plan = _plan(snap, "Marta", FOOD)
    assert plan == [("take_out", ["Marta", "Bowl1", "Counter", "Diner"])]


def test_the_cook_refills_the_counter_from_the_pantry():
    """柜台快空了（告警 contains_lt）：往柜台里放东西的用法是锅（4 碗进柜台）；规划器排得出做锅、放上柜台。"""
    from item_chain import Recipe, _kind_moves

    import content

    pot = content.apply_archetype({"archetype": "stew_pot"})["effects_on"][0]
    assert Recipe(tool="kind:dish", target="Counter", ops=pot["ops"]).moves("contents", "up")
    assert _kind_moves("dish", "Counter", "diner_counter", ("contents", "up"))
    snap = _town({"Ren": "Diner"}, Counter=COUNTER, Stove=("stove", "Diner", {}), Pantry=("chest", "Diner", {}),
                 P1=("produce", "Pantry", {}), P2=("produce", "Pantry", {}))
    plan = _plan(snap, "Ren", [{"op": "has_item", "person": "@self", "item": "kind:dish"}])
    names = [a for a, _ in plan]
    assert names.count("take_out") == 2 and names[-1] == "craft_stew_pot", plan


def test_the_grocer_picks_produce_in_the_garden():
    snap = _town({"Bo": "Market"}, Patch=("produce_patch", "Garden", {}))
    plan = _plan(snap, "Bo", [{"op": "has_item", "person": "@self", "item": "kind:produce"}])
    assert plan == [("move", ["Bo", "Market", "Garden"]), ("gather_pick_produce", ["Bo", "Patch", "Garden"])], plan


def test_the_owner_walks_to_the_market_and_buys_produce():
    from rule_facts import deals_for

    snap = _town({"Marta": "Diner", "Bo": "Market"}, Note1=("cash", "Marta", {}), P3=("produce", "Bo", {"price": 1}))
    deals = deals_for(snap, "Marta", offers=[("Bo", "produce")])
    _, plan = _solve(compile_pddl(snap, "Marta", [{"op": "has_item", "person": "@self", "item": "kind:produce"}],
                                  config=PlanningConfig(extra_actions=deals)))
    assert plan == [("move", ["Marta", "Diner", "Square"]), ("move", ["Marta", "Square", "Market"]),
                    ("deal", ["Marta", "Bo", '[{"item":"kind:produce","op":"has_item","person":"Marta"}]', "1"]),
                    ("await_deal", ["Marta", "Bo", '[{"item":"kind:produce","op":"has_item","person":"Marta"}]'])], plan


def test_the_world_file_loads_and_validates():
    sys.path.insert(0, str(ROOT))
    from director.validate import validate_blueprint
    from director.world_loader import load_world

    use_packs(["rpg", "diner"])
    bp = load_world("diner")
    assert validate_blueprint(bp) == []
    people = {p.name: p for p in bp.persons}
    assert people["Bo"].trader and people["Bo"].sells == ["produce"]
    # 上班的段写着给谁、付多少：每天照它生成一班，到过岗就发工钱
    ren = [s for s in people["Ren"].routine if s.get("location") == "Diner"]
    assert [(s["start"], s["end"], s["activity"]) for s in ren] == [(9, 20, "cook")]
    assert not any("for" in s or "pay" in s for p in people.values() for s in p.routine), "no employment"
    assert sum(p.coins for p in bp.persons) == 58  # 钱只转手：这就是世上全部的钱


def test_the_world_file_uses_its_own_packs_even_after_another_world():
    """上一个世界的包还加载着（没有 diner）：读 diner 的世界文件，原型照样按 diner 自己的包展开。
    不然菜园成了能揣走的普通东西，produce 也没了种类，谁都弄不到 produce。"""
    sys.path.insert(0, str(ROOT))
    from content import get_content
    from director.world_loader import load_world

    use_packs(["village"])
    try:
        bp = load_world("diner")
        assert get_content().packs == ["base", "village"]  # 只是解析，不换掉眼下加载的
    finally:
        use_packs(["rpg", "diner"])
    items = {i.name: i for i in bp.items}
    assert items["ProducePatch"].archetype == "produce_patch" and items["ProducePatch"].portable is False
    assert items["Produce3"].item_kind == "produce"
    assert items["Counter"].item_kind == "diner_counter"
