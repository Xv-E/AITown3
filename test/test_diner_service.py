"""diner 包：坐下来点菜的餐馆。点一道菜 = 客人跟店主成交一笔两个人的约定（agent/deals.py）：
店主给客人一碗 → 客人收到时付店主。店主自己做、自己端；别人的职业（cook）只是个说法。

不连 Neo4j：规则用事实，约定用内存世界，规划用快照。
一天 300 模拟秒、sim_time = 0 是早上 6 点：T = 100 是下午 2 点，T = 260 是夜里 2 点多。
"""

from __future__ import annotations

import pytest

pytest.importorskip("pyswip")

from test_social_rules import answers, node, person, rel  # noqa: E402


@pytest.fixture
def diner():
    import content

    return content.use_packs(["diner"])


def at(p, loc):
    return rel("LOCATED_AT", p, loc)


def cafe(*, oskar_at="Diner", satiety=30, cash=5, owner_in=True, ordered=False):
    """一间餐馆：柜台；店主 Marta；Ren 是个厨子（职业），也在店里；客人 Oskar 饿着，手上 5 块。"""
    facts = (node("Location", "Diner") + node("Location", "Square")
             + node("Item", "Counter", item_kind="diner_counter") + at("Counter", "Diner")
             + person("Marta", work="diner owner") + at("Marta", "Diner" if owner_in else "Square")
             + person("Ren", work="cook") + at("Ren", "Diner")
             + person("Oskar", satiety=satiety) + at("Oskar", oskar_at)
             + node("Item", "Cash1", item_kind="cash", count=cash) + rel("HAS_ITEM", "Oskar", "Cash1"))
    if ordered:
        facts += node("Contract", "deal|Oskar|Marta|90", **{"from": "Oskar"}, to="Marta", kind="deal", status="open")
    return facts


# 计划里的一单：deal 动作，按规则说的那一笔成交（她净付 4）
ORDER_STEP = ("deal", ["Oskar", "order", '{"dish":"bowl_of_stew"}', "4"])


def ask(facts, template, goal, now=100.0):
    return answers(facts, template, goal, now=now)


ORDER = {"parties": ["Oskar", "Marta"], "location": "Diner", "terms": [
    {"kind": "give", "by": "Marta", "for": "Oskar", "what": "bowl_of_stew", "step": 1},
    {"kind": "pay", "by": "Oskar", "for": "Marta", "cash": 4, "step": 2}]}


# ---------------------------------------------------------------------
# 规则：一单是怎样的一笔，什么时候点不了，店主去问
# ---------------------------------------------------------------------

def test_an_order_is_a_deal_with_the_owner(diner):
    (d,) = ask(cafe(), "D", "order_deal('Oskar', bowl_of_stew, D)")
    assert d == ORDER
    assert ask(cafe(owner_in=False), "D", "order_deal('Oskar', bowl_of_stew, D)") == [], "the owner is out: closed"


def test_the_menu_comes_from_the_order_actions(diner):
    """价钱只写在点菜动作里（actions/order_bowl_of_stew.json 的 price）：菜单由它生成。"""
    from content import get_content

    (price,) = [e["price"] for e in get_content().actions["order_bowl_of_stew"]["effects"] if e["op"] == "contract"]
    assert ask([], "D-P", "menu(D, P)") == [{"functor": "-", "args": ["bowl_of_stew", price]}] or \
        ask([], "[D, P]", "menu(D, P)") == [["bowl_of_stew", price]]


def test_why_she_cannot_order(diner):
    def why(who="Oskar", **kw):
        got = ask(cafe(**kw), "W", f"once(cannot_order('{who}', bowl_of_stew, W))")
        return got[0] if got else ""

    assert why() == ""
    assert why(owner_in=False) == "You have to be in the diner to order", "the cook alone doesn't open it"
    assert why(oskar_at="Square") == "You have to be in the diner to order"
    assert why(cash=3) == "bowl_of_stew costs 4 cash and you have 3"
    assert why(ordered=True) == "You already have an order on the way"
    assert why("Marta") == "You run the diner yourself: there is nobody to order from"
    (w,) = ask(cafe(), "W", "once(cannot_order('Oskar', pie, W))")
    assert w == "pie is not on the menu (menu: bowl_of_stew)"


def test_anyone_but_the_owner_may_order(diner):
    facts = cafe() + node("Item", "CashR", item_kind="cash", count=6) + rel("HAS_ITEM", "Ren", "CashR")
    (d,) = ask(facts, "D", "order_deal('Ren', bowl_of_stew, D)")
    assert d["parties"] == ["Ren", "Marta"]


def test_the_owner_asks_and_the_customer_picks_what_he_can_afford(diner):
    from prolog_engine import fact

    (r,) = ask(cafe(), "C", "once(react('Marta', C))")
    assert r["plan"] == [["converse", ["Marta", "Oskar", "Diner"]]] and r["goal"] == "Take order"
    assert ask(cafe(), "C", "once(react('Ren', C))") == [], "the cook is not the diner"
    assert ask(cafe() + [fact("busy_since", "Marta", 90.0)], "C", "once(react('Marta', C))") == []
    assert ask(cafe(ordered=True), "C", "once(react('Marta', C))") == [], "already ordered"
    (e,) = ask(cafe(), "E", "after(converse('Marta', 'Oskar', 'Diner'), E)")
    assert e == {"op": "extend", "name": "make_deal", "deal": ORDER, "at": 100.0}
    assert ask(cafe(cash=2), "E", "after(converse('Marta', 'Oskar', 'Diner'), E)") == [], "can't afford anything"
    assert ask(cafe(), "E", "after(converse('Ren', 'Oskar', 'Diner'), E)") == [], "only the owner takes orders"


def test_customers_see_the_menu_come_and_wait(diner):
    (line,) = [t for t in ask(cafe(), "T", "context('Oskar', T)") if t.startswith("Menu")]
    assert line == ("Menu at Diner: bowl_of_stew (4 cash). To order there, choose goal Order with args [dish]; "
                    "you pay when it reaches you.")
    assert "You have an order on the way at Diner." in ask(cafe(ordered=True), "T", "context('Oskar', T)")
    (g,) = ask(cafe(oskar_at="Square"), "G", "want('Oskar', G)")
    assert g["target"] == "wait" and g["at_location"] == "Diner"
    (w,) = ask(cafe(ordered=True), "G", "want('Oskar', G)")
    assert w["reason"] == "waiting for my order" and w["priority"] == 0.8
    assert ask(cafe(oskar_at="Square", owner_in=False), "G", "want('Oskar', G)") == []


# ---------------------------------------------------------------------
# 约定：店主欠一碗；递过去了客人付钱，店主不办了整单作废
# ---------------------------------------------------------------------

@pytest.fixture
def store(monkeypatch):
    from test_deals import _Store

    return _Store(monkeypatch, cash={"Oskar": 5, "Marta": 0, "Ren": 0})


def test_the_order_goes_through_and_the_owner_is_paid(store):
    import contract_types
    import deals

    deal, said = contract_types.make(None, ORDER, now=100.0, type_="order")
    assert said == "Deal: Marta gives Oskar bowl of stew → Oskar pays Marta 4 cash"
    owed = store.todo("Marta", 0)
    assert owed["for"] == "Oskar" and store.cash == {"Oskar": 5, "Marta": 0, "Ren": 0}, "nobody pays before it arrives"
    deals.on_settled(None, "Marta", dict(owed, given="Bowl1"), "kept")
    assert store.cash == {"Oskar": 1, "Marta": 4, "Ren": 0}
    assert store.deal()["status"] == "done"


def test_if_the_owner_gives_up_the_order_is_off(store):
    import contract_types
    import deals

    contract_types.make(None, ORDER, now=100.0, type_="order")
    notes = deals.on_settled(None, "Marta", store.todo("Marta", 0), "dropped")
    assert notes[0] == "The deal is off (Marta didn't keep their part)" and store.deal()["status"] == "broken"


def test_place_asks_the_rules_and_says_why_not(monkeypatch):
    import contract_types
    import rulebook

    def fake_ask(world, template, goal, *, at=None, **k):
        if goal.startswith("once(contract('order'") and "bowl_of_stew" in goal:
            return [ORDER]
        if goal.startswith("once(cannot_contract('order'"):
            return ["pie is not on the menu (menu: bowl_of_stew)"]
        return []

    made = []
    monkeypatch.setattr(rulebook, "ask", fake_ask)
    monkeypatch.setattr(contract_types, "make", lambda world, spec, now, memory=None, type_="":
                        made.append((spec, type_)) or ({"id": "d", "status": "open"}, "Deal"))
    got = contract_types.place(None, "order", "Oskar", {"dish": "bowl_of_stew"}, now=100.0)
    assert got == ({"id": "d", "status": "open"}, "Deal") and made == [(ORDER, "order")]
    assert contract_types.left_open("Oskar") == "d" and contract_types.left_open("Oskar") == "", "read once"
    assert contract_types.place(None, "order", "Oskar", {"dish": "pie"}, now=100.0) == \
        (None, "pie is not on the menu (menu: bowl_of_stew)")


def test_the_rules_take_orders_through_the_generic_contract(diner, monkeypatch):
    import rulebook

    _rules_see(monkeypatch, cafe())
    got = rulebook.ask(None, "D", "once(contract(order, 'Oskar', _{dish: bowl_of_stew}, D))")
    assert [(t["kind"], t["by"]) for t in got[0]["terms"]] == [("give", "Marta"), ("pay", "Oskar")]
    assert rulebook.ask(None, "W", "once(cannot_contract(order, 'Oskar', _{dish: pie}, W))") == \
        ["pie is not on the menu (menu: bowl_of_stew)"]


# ---------------------------------------------------------------------
# 规划：会做的人自己做；客人的计划里点菜是一步，之后的事她不管
# ---------------------------------------------------------------------

class Here:
    def run_query(self, q, **k):
        if "MATCH (p:Person {name: $n})-[:LOCATED_AT]" in q:
            return [{"loc": "Diner"}]
        return []


@pytest.fixture
def kitchen(diner, monkeypatch):
    import compiler
    import knowledge
    from compiler import Snapshot
    from content import apply_archetype

    def item(arch):
        spec = apply_archetype({"archetype": arch})
        props = {k: v for k, v in spec.items() if k not in ("script", "blueprint", "footprint", "teaches")}
        props.update(((spec.get("script") or {}).get("initial_state") or {}))
        return ("Item", props)

    snap = Snapshot()
    snap.objects.update(Diner=("Location", {}), Ren=("Person", {"hp": 50, "work": "cook"}),
                        Oskar=("Person", {"hp": 50}), Stove=item("stove"), Pantry=item("chest"),
                        Produce1=item("produce"))
    snap.location.update(Ren="Diner", Oskar="Diner", Stove="Diner", Pantry="Diner")
    snap.edges["CONTAINS"] = {("Pantry", "Produce1")}
    monkeypatch.setattr(compiler, "load_snapshot", lambda world: snap)
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(omniscient=True))
    return snap


def _rules_see(monkeypatch, facts):
    import rulebook

    monkeypatch.setattr(rulebook, "ask", lambda world, template, goal, **k: ask(facts, template, goal))


def _counter(kitchen):
    from content import apply_archetype

    counter = {k: v for k, v in apply_archetype({"archetype": "diner_counter"}).items() if k not in ("script", "effects_on")}
    kitchen.objects["Counter"] = ("Item", counter)
    kitchen.location["Counter"] = "Diner"


def test_a_cook_with_cash_still_cooks_it_himself(kitchen, monkeypatch):
    import goal_planner

    _rules_see(monkeypatch, cafe())
    kitchen.objects["CashRen"] = ("Item", {"item_kind": "cash", "archetype": "cash", "count": 9, "portable": True})
    kitchen.holder["CashRen"] = "Ren"  # 有钱、有柜台也不点：4 块比自己做贵
    _counter(kitchen)
    res = goal_planner._plan_compiled(Here(), "Ren", [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}], {})
    assert res.success, res.error
    assert [n for n, _ in res.plan] == ["take_out", "craft_bowl_of_stew", "give"], res.plan
    assert res.plan[-1][1][:1] == ["Ren"] and "Oskar" in res.plan[-1][1]


def test_the_customer_plans_to_walk_in_and_order(kitchen, monkeypatch):
    import goal_planner

    _rules_see(monkeypatch, cafe(oskar_at="Square"))
    _counter(kitchen)
    kitchen.objects["Square"] = ("Location", {})
    kitchen.location["Oskar"] = "Square"
    kitchen.edges.setdefault("ADJACENT_TO", set()).update({("Square", "Diner"), ("Diner", "Square")})
    kitchen.edges["CONTAINS"] = set()  # 没菜料：自己做不了
    goal = [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}]
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert not res.success and res.gaps == [{"kind": "money", "what": 4.0}], "no cash: says she's 4 short"

    kitchen.objects["Cash1"] = ("Item", {"item_kind": "cash", "archetype": "cash", "count": 5, "portable": True})
    kitchen.holder["Cash1"] = "Oskar"
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert res.success, res.error
    assert res.plan == [("move", ["Oskar", "Square", "Diner"]), ORDER_STEP], "the order is a deal the rules spell out"


def test_nobody_minding_the_diner_means_no_ordering_in_the_plan(kitchen, monkeypatch):
    import goal_planner

    _rules_see(monkeypatch, cafe(owner_in=False))
    _customer_kitchen(kitchen, coin_weight=0.1)
    kitchen.edges["CONTAINS"] = set()
    res = goal_planner._plan_compiled(Here(), "Oskar", [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}], {})
    assert not res.success or "deal" not in [n for n, _ in res.plan], res.plan


def test_ordering_is_spending_the_menu_price(diner):
    """计划里的一单是 deal 那一步，钱数写在它的 cash 参数上（她净付多少）；点菜动作本身不进规划。"""
    import money
    from content import get_content

    spend, earn = money.money_actions(get_content())
    assert "order_bowl_of_stew" not in spend and "order_bowl_of_stew" not in earn
    assert money.cash_flow([ORDER_STEP], None, spend) == (4.0, 0.0)


def test_the_order_step_places_the_order_or_fails(monkeypatch):
    import combat
    import contract_types
    import graph_ops

    placed = []
    monkeypatch.setattr(combat, "now", lambda world: 100.0)
    monkeypatch.setattr(contract_types, "place", lambda world, type_, who, args, now: placed.append((type_, who, args, now)) or (
        ({"id": "d"}, "Deal") if who == "Oskar" else (None, "You have to be in the diner to order")))
    op = {"op": "contract", "type": "order", "args": {"dish": "bowl_of_stew", "at": "@k"}, "price": 4}
    graph_ops.apply_op(None, op, {"actor": "Oskar", "k": "Counter"})
    assert placed == [("order", "Oskar", {"dish": "bowl_of_stew", "at": "Counter"}, 100.0)]
    with pytest.raises(ValueError, match="in the diner"):
        graph_ops.apply_op(None, op, {"actor": "Bo", "k": "Counter"})


def test_what_one_order_costs_whoever_places_it(diner, monkeypatch):
    """规则说的一单（plan_contract + contract_would_be）翻译成规划动作：到店里、菜到手、付菜价；代价 = 菜价 + 等店主端来。"""
    import contract_types

    def deals(who):
        return {s["name"]: s for s in contract_types.planning_deals(None, who)}

    _rules_see(monkeypatch, cafe())
    wait = contract_types.WAIT_COST  # 等店主端过来
    (spec,) = deals("Oskar").values()
    assert spec["requires"] == [{"op": "person_at", "person": "@c", "location": "Diner"},
                                {"op": "money_gte", "person": "@c", "value": 4}]
    assert spec["effects"] == [{"op": "spawn_item", "held_by": "@c", "archetype": "bowl_of_stew"},
                               {"op": "pay", "from": "@c", "to": "Marta", "amount": 4}]
    assert spec["deal"]["cost"] == 4.0 + wait
    assert spec["decode_as"] == {"action": "deal", "args": ["@c", "order", '{"dish":"bowl_of_stew"}', "4"]}
    assert [s["deal"]["cost"] for s in deals("Ren").values()] == [4.0 + wait], "a cook pays like anyone"
    assert deals("Marta") == {}, "nobody to order from"
    _rules_see(monkeypatch, cafe(owner_in=False))
    assert deals("Oskar") == {}, "the owner is out"
    _rules_see(monkeypatch, cafe(ordered=True))
    assert deals("Oskar") == {}, "one order at a time"


def test_a_deal_that_goes_round_in_a_circle_is_spotted():
    import deals

    T = deals.term
    assert deals.circular([T("give", "Ren", "Pia", what="bowl_of_stew"), T("give", "Pia", "Ren", what="bowl_of_stew")]) == "Ren"
    assert deals.circular([T("give", "Ren", "Pia", what="stew_pot"), T("give", "Pia", "Ren", what="produce")]) == "", \
        "a swap is not a circle"


def _customer_kitchen(kitchen, who="Oskar", cash=5, coin_weight=1.0):
    """柜台在店里，她有钱；箱子里有菜料、有灶（自己做得了）。"""
    _counter(kitchen)
    kitchen.objects["Cash1"] = ("Item", {"item_kind": "cash", "archetype": "cash", "count": cash, "portable": True})
    kitchen.holder["Cash1"] = who
    kind, props = kitchen.objects[who]
    kitchen.objects[who] = (kind, dict(props, coin_weight=coin_weight))


@pytest.mark.parametrize("mode", ["diagnose", "plan"])  # 平面规划（默认）、两层规划（上层按代价）
def test_a_customer_who_can_cook_weighs_the_price_against_the_work(kitchen, monkeypatch, mode):
    import goal_planner

    monkeypatch.setattr(goal_planner, "hierarchy_mode", lambda: mode)
    _rules_see(monkeypatch, cafe())
    goal = [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}]
    _customer_kitchen(kitchen)
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert res.success and "deal" not in [n for n, _ in res.plan], res.plan  # 4 块 > 自己做几步
    _customer_kitchen(kitchen, coin_weight=0.1)
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert res.success and res.plan == [ORDER_STEP], res.plan  # 不在乎钱：点
    assert res.engine.startswith("two-level" if mode == "plan" else "compiled"), res.engine
