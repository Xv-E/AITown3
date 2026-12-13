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


def _town(where: dict, **things) -> Snapshot:
    """things：名字 -> (原型, 在哪 / 谁手上, 额外属性)。where：人 -> 地点。"""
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
    return snap


COUNTER = ("diner_counter", "Diner", {"owner": "Marta", "stock": 1})


def _plan(snap, who, goal):
    _, plan = _solve(compile_pddl(snap, who, goal, config=PlanningConfig()))
    return plan


def test_a_hungry_customer_pays_a_note_at_the_counter_for_a_bowl():
    snap = _town({"Oskar": "Square", "Marta": "Diner"}, Counter=COUNTER, Note1=("cash", "Oskar", {}))
    plan = _plan(snap, "Oskar", [{"op": "has_item", "person": "@self", "item": "kind:food"}])
    assert plan[0] == ("move", ["Oskar", "Square", "Diner"]), plan
    assert plan[-1][0] == "use_on" and plan[-1][1][1:3] == ["Note1", "Counter"], plan


def test_the_cook_refills_the_counter_from_the_pantry():
    snap = _town({"Ren": "Diner"}, Counter=COUNTER, Stove=("stove", "Diner", {}), Pantry=("chest", "Diner", {}),
                 P1=("produce", "Pantry", {}), P2=("produce", "Pantry", {}))
    plan = _plan(snap, "Ren", [{"op": "prop_gte", "entity": "Counter", "prop": "stock", "value": 5}])
    names = [a for a, _ in plan]
    assert names.count("take_out") == 2 and "craft_stew_pot" in names, plan
    assert plan[-1][0] == "use_on" and plan[-1][1][2] == "Counter", plan


def test_the_grocer_picks_produce_in_the_garden():
    snap = _town({"Bo": "Market"}, Patch=("produce_patch", "Garden", {}))
    plan = _plan(snap, "Bo", [{"op": "has_item", "person": "@self", "item": "kind:produce"}])
    assert plan == [("move", ["Bo", "Market", "Garden"]), ("gather_pick_produce", ["Bo", "Patch", "Garden"])], plan


def test_the_owner_walks_to_the_market_and_buys_produce():
    snap = _town({"Marta": "Diner", "Bo": "Market"}, Note1=("cash", "Marta", {}),
                 P3=("produce", "Bo", {"for_sale": True, "price": 1}))
    plan = _plan(snap, "Marta", [{"op": "has_item", "person": "@self", "item": "kind:produce"}])
    assert plan[-1] == ("buy", ["Marta", "P3", "Bo", "Market"]), plan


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
    ren = [s for s in people["Ren"].routine if s.get("for")]
    assert [(s["start"], s["end"], s["location"], s["for"], s["pay"]) for s in ren] == [(9, 20, "Diner", "Marta", 3)]
    assert sum(p.coins for p in bp.persons) == 58  # 钱只转手：这就是世上全部的钱


def test_the_world_file_uses_its_own_packs_even_after_another_world():
    """上一个世界的包还加载着（没有 diner）：读 diner 的世界文件，原型照样按 diner 自己的包展开。
    不然菜园成了能揣走的普通东西，produce 也没了种类，谁都弄不到 produce。"""
    sys.path.insert(0, str(ROOT))
    from content import get_content
    from director.world_loader import load_world

    use_packs(["streets"])
    try:
        bp = load_world("diner")
        assert get_content().packs == ["base", "streets"]  # 只是解析，不换掉眼下加载的
    finally:
        use_packs(["rpg", "diner"])
    items = {i.name: i for i in bp.items}
    assert items["ProducePatch"].archetype == "produce_patch" and items["ProducePatch"].portable is False
    assert items["Produce3"].item_kind == "produce"
    assert items["Counter"].item_kind == "diner_counter"
