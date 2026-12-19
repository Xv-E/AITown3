"""diner 包：坐下来点菜的餐馆。点一道菜 = 客人把"我手上再多一碗"交给店主（agent/contract_types.py）：
菜钱成交时押出来，菜到手时放给店主。店主自己做、自己端；别人的职业（cook）只是个说法。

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
ORDER_STEP = ("deal", ["Oskar", "Marta", '[{"item":"kind:bowl_of_stew","op":"has_item","person":"Oskar"}]', "4"])
WAIT_STEP = ("await_deal", ORDER_STEP[1][:3])  # 成交以后"等它办成"：碗到手在这一步


def ask(facts, template, goal, now=100.0):
    return answers(facts, template, goal, now=now)


ORDER = [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}]
STEW = "[_{op: has_item, person: 'Oskar', item: 'kind:bowl_of_stew'}]"


# ---------------------------------------------------------------------
# 规则：一单是怎样的一笔，什么时候点不了，店主去问
# ---------------------------------------------------------------------

def test_an_order_is_the_owner_seeing_that_she_has_a_bowl(diner):
    assert ask(cafe(), "_{p: P, l: L}", f"once(deal_ok('Oskar', 'Marta', {STEW}, P, L))") == [{"p": 4, "l": "Diner"}]
    assert ask(cafe(owner_in=False), "P", f"deal_ok('Oskar', 'Marta', {STEW}, P, _)") == [], "the owner is out: closed"
    assert ask([], "[D, P]", "dish(D, P)") == [["bowl_of_stew", 4]], "the menu"


def test_why_she_cannot_order(diner):
    def why(who="Oskar", goal=STEW, **kw):
        got = ask(cafe(**kw), "W", f"once(cannot_contract('{who}', 'Marta', {goal}, W))")
        return got[0] if got else ""

    assert why(owner_in=False) == "The diner is closed", "the cook alone doesn't open it"
    assert why("Marta") in ("You can't make a deal with yourself",
                            "You run the diner yourself: there is nobody to order from")
    assert why(goal="[_{op: has_item, person: 'Oskar', item: 'kind:pie'}]") == "pie is not on the menu (menu: bowl_of_stew)"


def test_anyone_but_the_owner_may_order(diner):
    stew = STEW.replace("Oskar", "Ren")
    assert ask(cafe(), "P", f"deal_ok('Ren', 'Marta', {stew}, P, _)") == [4]


def test_the_owner_asks_and_the_customer_picks_what_he_can_afford(diner):
    from prolog_engine import fact

    (r,) = ask(cafe(), "C", "once(react('Marta', C))")
    assert r["plan"] == [["converse", ["Marta", "Oskar", "Diner"]]] and r["goal"] == "Take order"
    assert ask(cafe(), "C", "once(react('Ren', C))") == [], "the cook is not the diner"
    assert ask(cafe() + [fact("busy_since", "Marta", 90.0)], "C", "once(react('Marta', C))") == []
    assert ask(cafe(ordered=True), "C", "once(react('Marta', C))") == [], "already ordered"
    (e,) = ask(cafe(), "E", "after(converse('Marta', 'Oskar', 'Diner'), E)")
    assert e == {"op": "extend", "name": "make_deal", "client": "Oskar", "contractor": "Marta", "goal": ORDER, "at": 100.0}
    assert ask(cafe(cash=2), "E", "after(converse('Marta', 'Oskar', 'Diner'), E)") == [], "can't afford anything"
    assert ask(cafe(), "E", "after(converse('Ren', 'Oskar', 'Diner'), E)") == [], "only the owner takes orders"


def test_customers_see_the_menu_come_and_wait(diner):
    (line,) = [t for t in ask(cafe(), "T", "context('Oskar', T)") if t.startswith("Menu")]
    assert line == ("Menu at Diner: bowl_of_stew (4 cash). To order there, choose goal Order with args [dish]; "
                    "you pay up front and get the money back if it never comes.")
    assert "You have an order on the way at Diner." in ask(cafe(ordered=True), "T", "context('Oskar', T)")
    (g,) = ask(cafe(oskar_at="Square"), "G", "want('Oskar', G)")  # 饿了：想要手上有一碗，怎么得到规划器找
    assert g["goal"] == "Achieve" and g["conditions"] == ORDER and g["reason"] == "hungry: get a bowl_of_stew at Diner"
    assert ask(cafe(oskar_at="Square", cash=2), "G", "want('Oskar', G)") == [], "can't afford anything on the menu"
    (w,) = ask(cafe(ordered=True), "G", "want('Oskar', G)")
    assert w["reason"] == "waiting for my order" and w["priority"] == 0.8
    assert ask(cafe(oskar_at="Square", owner_in=False), "G", "want('Oskar', G)") == []


# ---------------------------------------------------------------------
# 约定：店主欠一碗；递过去了客人付钱，店主不办了整单作废
# ---------------------------------------------------------------------

@pytest.fixture
def store(diner, monkeypatch):
    import contract_types
    from test_deals import _Store

    st = _Store(monkeypatch, cash={"Oskar": 5, "Marta": 0, "Ren": 0})
    monkeypatch.setattr(contract_types, "absolute", lambda world, goal: goal)
    monkeypatch.setattr(contract_types, "plan_rights", lambda world, c, x, g: [])
    monkeypatch.setattr(contract_types, "hand_now", lambda world, deal, now=0.0: [])  # 柜台空着：现做
    _rules_see(monkeypatch, cafe())
    return st


def test_the_order_goes_through_and_the_owner_is_paid(store):
    import contract_types
    import deals

    deal, said = contract_types.order(None, "Oskar", "bowl_of_stew", now=100.0)
    assert said == "Deal: Oskar pays Marta 4 cash; Marta will see that Oskar has 1 bowl of stew"
    assert deal["deadline"] == 125.0, "the diner's patience"
    assert store.cash == {"Oskar": 1, "Marta": 0, "Ren": 0}, "the money is held"
    assert contract_types.just_made("Oskar") == deal["id"]
    store.give("Oskar", "bowl_of_stew")
    deals.check(None, "Marta")
    assert store.cash == {"Oskar": 1, "Marta": 4, "Ren": 0} and store.deal()["status"] == "done"


def test_if_the_owner_gives_up_the_order_is_off(store):
    import contract_types
    import deals

    contract_types.order(None, "Oskar", "bowl_of_stew", now=100.0)
    notes = deals.on_settled(None, "Marta", store.todo("Marta", 1), "dropped")
    assert notes[0] == "The deal is off (Marta didn't keep their part)" and store.deal()["status"] == "broken"
    assert store.cash["Oskar"] == 5, "money back"


def test_ordering_where_nobody_sells_it(store, monkeypatch):
    import contract_types

    assert contract_types.order(None, "Oskar", "pie", now=100.0) == (None, "Nobody here can get you pie")
    _rules_see(monkeypatch, cafe(oskar_at="Square"))
    assert contract_types.order(None, "Oskar", "bowl_of_stew", now=100.0)[0] is None, "not in the diner"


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
    assert res.plan == [("move", ["Oskar", "Square", "Diner"]), ORDER_STEP, WAIT_STEP], "the order is a deal the rules spell out"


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


def test_what_one_order_costs_whoever_places_it(diner, monkeypatch):
    """规则说的一单（plan_contract + deal_ok）翻译成规划动作：到店里、付菜价、菜到手；代价 = 菜价 + 等店主端来。"""
    import contract_types

    def deals(who):
        return {s["name"]: s for s in contract_types.planning_deals(None, who)}

    _rules_see(monkeypatch, cafe())
    wait = contract_types.WAIT_COST  # 等店主端过来
    (spec,) = deals("Oskar").values()
    assert spec["requires"] == [{"op": "person_at", "person": "@c", "location": "Diner"},
                                {"op": "money_gte", "person": "@c", "value": 4}]
    assert spec["effects"] == [{"op": "pay", "from": "@c", "to": "Marta", "amount": 4},
                               {"op": "set_prop", "entity": "@c", "label": "Person",
                                "prop": "promised_deal_Marta_kind_bowl_of_stew", "value": True}]
    assert spec["then"]["effects"][1] == {"op": "achieve", "conditions": [{"op": "has_item", "person": "@c",
                                                                          "item": "kind:bowl_of_stew"}]}
    assert spec["deal"]["cost"] == 4.0 + wait
    assert spec["decode_as"] == {"action": "deal", "args": ["@c", *ORDER_STEP[1][1:]]}
    assert [s["deal"]["cost"] for s in deals("Ren").values()] == [4.0 + wait], "a cook pays like anyone"
    assert deals("Marta") == {}, "nobody to order from"
    _rules_see(monkeypatch, cafe(owner_in=False))
    assert deals("Oskar") == {}, "the owner is out"
    _rules_see(monkeypatch, cafe(ordered=True))
    assert deals("Oskar") == {}, "one order at a time"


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
    assert res.success and res.plan == [ORDER_STEP, WAIT_STEP], res.plan  # 不在乎钱：点
    assert res.engine.startswith("two-level" if mode == "plan" else "compiled"), res.engine


# ---------------------------------------------------------------------
# 等菜：等太久就撤单；点菜后面还有步骤的，那件事等菜到了接着做
# ---------------------------------------------------------------------

def _waiting(since, **oskar):
    return (cafe(ordered=False) + person("Kai") + at("Kai", "Diner")
            + node("Contract", "deal|Oskar|Marta|0", **{"from": "Oskar"}, to="Marta", kind="deal", status="open",
                   since=since, deadline=since + 25.0)
            + (node("Person", "Oskar", **oskar) if oskar else []))


def _call_offs(facts, prev, now, on=True):
    from prolog_engine import fact

    goal = "overdue(R, C, W), E = _{op: call_off, deal: R, by: C, why: W}" if on else "tick(E)"
    got = answers(list(facts) + [fact("g_tick", prev, now)], "E", goal, now=now)
    return [e for e in got if e.get("op") == "call_off"]


def test_a_customer_who_waits_too_long_calls_the_order_off(diner):
    # 每半个游戏小时（6.25）看一次；点了 25 以上还没上菜就不等了
    assert _call_offs(_waiting(90.0), 118.0, 119.0) == [
        {"op": "call_off", "deal": "deal|Oskar|Marta|0", "by": "Oskar", "why": "Oskar got tired of waiting"}]
    assert _call_offs(_waiting(100.0), 118.0, 119.0) == [], "not long enough yet"
    assert _call_offs(_waiting(90.0), 119.0, 119.5) == [], "only when the check comes round"
    assert _call_offs(_waiting(90.0, is_player=True), 118.0, 119.0) == [], "a player decides for herself"
    assert _call_offs(_waiting(90.0), 118.0, 119.0, on=False) == [], "off by default: the order stays open"


def test_calling_an_order_off_cancels_what_is_left(store):
    import contract_types
    import deals

    deal, _ = contract_types.order(None, "Oskar", "bowl_of_stew", now=100.0)
    notes = deals.call_off(None, deal["id"], "Oskar", "Oskar got tired of waiting")
    assert notes == ["The deal is off (Oskar got tired of waiting)"]
    assert store.deal()["status"] == "off" and store.closed and store.closed[0][0] == "Marta"
    assert store.cash == {"Oskar": 5, "Marta": 0, "Ren": 0}, "the held money goes back"
    assert deals.call_off(None, deal["id"], "Oskar") == [], "already off"


def test_the_rest_of_a_plan_waits_on_an_order_but_eating_does_not():
    from game_loop import waits_on_deal

    rest = [("move", ["Oskar", "Diner", "Square"]), ("give", ["Oskar", "kind:bowl_of_stew", "Kai", "Square"])]
    assert waits_on_deal({"goal": "Give item", "target_entity": "Kai", "source": "llm"}, rest)
    assert not waits_on_deal({"goal": "Use item", "target_entity": "kind:food", "source": "survival"}, rest)
    assert not waits_on_deal({"goal": "Give item", "target_entity": "Kai"}, [])


def test_a_parked_plan_waits_for_the_order_then_carries_on(monkeypatch):
    import deals
    import intents

    saved, deal = [], {"id": "d1", "status": "open", "terms": [
        {"kind": "pay", "by": "Oskar", "for": "Marta", "cash": 4, "state": "open"},
        {"kind": "goal", "by": "Marta", "for": "Oskar", "state": "open",
         "conditions": [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew", "count": 1}]}]}
    monkeypatch.setattr(intents, "load", lambda world, who: [dict(i) for i in saved])
    monkeypatch.setattr(intents, "save", lambda world, who, items: saved.__setitem__(slice(None), items))
    monkeypatch.setattr(intents, "helpers", lambda world, who: [])
    monkeypatch.setattr(deals, "load", lambda world, i: deal if i == "d1" else None)
    goal = {"goal": "Give item", "target_entity": "Kai", "args": ["kind:bowl_of_stew"], "reason": "a gift"}
    assert intents.park(None, "Oskar", goal, missing="waiting", now=100.0, deal="d1")
    assessed = []

    def assess(g):
        assessed.append(g)
        return type("R", (), {"ok": True, "plan": [("give", [])], "already_satisfied": False})()

    it, res, gone = intents.resume(None, "Oskar", assess, now=500.0)
    assert (it, assessed, gone) == (None, [], []), "the order is still open: wait, don't look for another way"
    assert saved[0]["since"] == 500.0, "waiting does not count towards giving up"
    assert intents.waiting_on(None, "Oskar", saved[0]) == [{"kind": "bowl_of_stew", "by": "Marta"}]
    assert "Marta promised to get you bowl_of_stew" in intents.lines(None, "Oskar")[0]
    assert intents.settled_waits(None, "Oskar") == [], "still open: nobody to wake"
    deal["status"] = "done"
    woke = intents.settled_waits(None, "Oskar")
    assert [w["deal_status"] for w in woke] == ["done"] and "bowl of stew" in woke[0]["deal_text"]
    assert intents.settled_waits(None, "Oskar") == [], "woken once"
    it, res, gone = intents.resume(None, "Oskar", assess, now=510.0)
    assert it is not None and it["goal_data"]["target_entity"] == "Kai" and len(assessed) == 1, "the bowl came: go on"
    assert "deal" not in saved[0]


def test_the_one_waiting_is_woken_when_the_deal_settles(monkeypatch):
    import intents
    from game_loop import GameLoop

    loop = GameLoop.__new__(GameLoop)
    loop.verbose, loop.sim_time, loop.world = False, 10.0, None
    logged, pushed = [], []
    loop._is_player = lambda st: False
    loop._log = lambda st, kind, text, **k: logged.append(text)
    loop._push_triggers = lambda st, new: pushed.extend(new)
    state = type("S", (), {"agent": type("A", (), {"name": "Oskar"})()})()
    monkeypatch.setattr(intents, "settled_waits", lambda world, who: [
        {"goal_data": {"goal": "Give item", "target_entity": "Kai"}, "deal": "d1", "deal_status": "done", "deal_text": "Oskar pays Marta 4 cash"},
        {"goal_data": {"goal": "Use item", "target_entity": "Stove"}, "deal": "d2", "deal_status": "off", "deal_text": ""}])
    loop._wake_waiting(state)
    assert [t.kind for t in pushed] == ["deal_settled", "deal_settled"]
    assert "go on with Give item -> Kai" in pushed[0].text and "find another way to Use item -> Stove" in pushed[1].text
    assert pushed[0].priority < 0.8, "doesn't break off what she's doing"


# ---------------------------------------------------------------------
# 已经成交、还在等的约定：规划里是一步"等它办成"（效果 = 约定的目标），用到它的步骤排在后面
# ---------------------------------------------------------------------

def _waiting_on(monkeypatch, conds, deal_id="d1"):
    import contract_types

    monkeypatch.setattr(contract_types, "awaiting", lambda world, who: [({"id": deal_id}, conds)] if who == "Oskar" else [])


def test_what_is_on_order_is_waited_for_not_ordered_again(kitchen, monkeypatch):
    import goal_planner

    _rules_see(monkeypatch, cafe())
    _customer_kitchen(kitchen, coin_weight=0.1)  # 点得起、也愿意点
    kitchen.edges["CONTAINS"] = set()
    _waiting_on(monkeypatch, [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew", "count": 1}])
    goal = [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}]
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert res.success and res.plan == [("await_deal", ["Oskar", "d1"])], res.plan


def test_the_steps_that_need_it_come_after_the_wait(kitchen, monkeypatch):
    import goal_planner

    _rules_see(monkeypatch, cafe(ordered=True))
    _customer_kitchen(kitchen)
    kitchen.edges["CONTAINS"] = set()
    kitchen.objects["Kai"] = ("Person", {"hp": 50})
    kitchen.location["Kai"] = "Diner"
    _waiting_on(monkeypatch, [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew", "count": 1}])
    goal = [{"op": "has_item", "person": "Kai", "item": "kind:bowl_of_stew"}]
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert res.success, res.error
    assert [n for n, _ in res.plan] == ["await_deal", "give"], res.plan


def test_any_state_a_deal_promises_can_be_waited_for(kitchen, monkeypatch):
    """不止东西：约定办成后力量到 6，要力量 6 的事等它。"""
    import goal_planner

    _rules_see(monkeypatch, cafe(ordered=True))
    kind, props = kitchen.objects["Oskar"]
    kitchen.objects["Oskar"] = (kind, dict(props, strength=5))
    _waiting_on(monkeypatch, [{"op": "prop_gte", "entity": "Oskar", "label": "Person", "prop": "strength", "value": 6}])
    goal = [{"op": "prop_gte", "entity": "Oskar", "label": "Person", "prop": "strength", "value": 6}]
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert res.success and res.plan == [("await_deal", ["Oskar", "d1"])], res.plan


def test_waiting_counts_only_what_is_still_to_come(monkeypatch):
    import contract_types
    import deals
    import stacks

    deal = {"id": "d1", "parties": ["Oskar", "Marta"], "status": "open", "terms": [
        {"kind": "pay", "by": "Oskar", "for": "Marta", "cash": 4, "state": "open"},
        {"kind": "goal", "by": "Marta", "for": "Oskar", "state": "open",
         "conditions": [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew", "count": 3, "base": 1}]}]}
    monkeypatch.setattr(deals, "open_deals", lambda world: [deal])
    held = {"n": 2}
    monkeypatch.setattr(stacks, "held_any", lambda world, who, kind: held["n"])
    monkeypatch.setattr(deals, "load", lambda world, i: deal if i == "d1" else None)
    assert contract_types.awaiting(None, "Oskar") == [(deal, [{"op": "has_item", "person": "Oskar",
                                                               "item": "kind:bowl_of_stew", "count": 1}])]
    assert contract_types.awaiting(None, "Marta") == [], "she's the one doing it"
    (spec,) = contract_types.await_specs(None, "Oskar")
    assert spec["decode_as"] == {"action": "await_deal", "args": ["@c", "d1"]}
    assert contract_types.await_status(None, "Oskar", "d1") == "open"
    held["n"] = 3
    assert contract_types.await_status(None, "Oskar", "d1") == "done", "her part came, even if the deal isn't closed yet"
    deal["status"] = "off"
    assert contract_types.await_status(None, "Oskar", "d1") == "off"


def test_at_the_wait_step_she_goes_on_parks_or_replans(monkeypatch):
    import contract_types
    from game_loop import GameLoop

    loop = GameLoop.__new__(GameLoop)
    loop.verbose, loop.sim_time, loop.world = False, 10.0, None
    parked, finished = [], []
    loop._wait_on_deal = lambda st, goal, deal, rest: parked.append((deal, rest))
    loop._plan_finished = lambda st, said: (finished.append(said), setattr(st, "current_plan", None))
    loop._check_plan_step = lambda agent, n, a: (False, "stop here")  # 走到下一步就停：只看 await 这一步
    loop._queue_failure_conflict = lambda *a, **k: None

    def at_wait(status):
        monkeypatch.setattr(contract_types, "await_status", lambda world, who, d: status)
        st = type("S", (), {})()
        st.agent = type("A", (), {"name": "Oskar"})()
        st.current_plan = [("await_deal", ["Oskar", "d1"]), ("give", ["Oskar", "Bowl1", "Kai", "Diner"])]
        st.plan_index, st.last_goal, st.status = 0, {"goal": "Give item", "target_entity": "Kai"}, "idle"
        st.replan_reason = st.plan_error = None
        loop._start_next_step(st)
        return st

    st = at_wait("done")
    assert st.plan_index == 1 and st.plan_error == "stop here", "went on to the give"
    st = at_wait("open")
    assert parked == [("d1", [("give", ["Oskar", "Bowl1", "Kai", "Diner"])])] and st.current_plan is None
    st = at_wait("off")
    assert st.status == "failed" and "off" in st.replan_reason and st.current_plan, "replans"


def test_goals_that_are_conditions_keep_them_and_tell_apart_by_them(monkeypatch):
    """Achieve 的目标就是那几个条件：记打算时留着，不同条件是不同的事。"""
    import intents
    from game_loop import _goal_key

    stew = {"goal": "Achieve", "target_entity": "", "conditions": ORDER}
    pie = dict(stew, conditions=[{"op": "has_item", "person": "Oskar", "item": "kind:pie"}])
    assert intents.key(stew) != intents.key(pie) and _goal_key(stew) != _goal_key(pie)
    assert _goal_key({"goal": "Go to location", "target_entity": "Diner"}) == "Go to location|Diner||", "others as before"
    saved = []
    monkeypatch.setattr(intents, "load", lambda world, who: [dict(i) for i in saved])
    monkeypatch.setattr(intents, "save", lambda world, who, items: saved.__setitem__(slice(None), items))
    assert intents.park(None, "Oskar", stew, missing="no money", now=1.0)
    assert saved[0]["goal_data"]["conditions"] == ORDER


def test_hungry_enough_to_eat_anything_she_orders_waits_and_eats(kitchen, monkeypatch):
    """饿了找吃的（survival：吃一个 kind:food）：身边没有现成的，规划器也会想到点菜：成交 → 等菜 → 吃。"""
    from goal_feasibility import assess_goal

    _rules_see(monkeypatch, cafe())
    _customer_kitchen(kitchen, coin_weight=0.1)
    kitchen.edges["CONTAINS"] = set()  # 没菜料：自己做不了
    goal = {"goal": "Use item", "target_entity": "kind:food", "item_kind": "food", "craft": True, "source": "survival"}
    res = assess_goal(Here(), "Oskar", goal)
    assert res.ok and res.plan == [ORDER_STEP, WAIT_STEP, ("use_item", ["Oskar", "kind:food"])], res.plan


def test_asking_someone_is_a_way_the_planner_takes_only_when_told(kitchen, monkeypatch):
    """Get + method ask：规划器的 ask_help（走到她那儿托她）/ post_request（挂委托板），各带一步等它办成。
    没点名要托人时规划器不给这两种办法（平面规划按步数，托人总是更少几步）。"""
    import asking
    import goal_planner

    _rules_see(monkeypatch, cafe(oskar_at="Square"))
    _counter(kitchen)
    kitchen.objects["Square"] = ("Location", {})
    kitchen.location["Oskar"] = "Square"
    kitchen.edges.setdefault("ADJACENT_TO", set()).update({("Square", "Diner"), ("Diner", "Square")})
    kitchen.edges["CONTAINS"] = set()  # 没菜料、没钱：自己做不了，也点不起
    monkeypatch.setattr(asking, "askable", lambda w, who, kind, now=None, only="":
                        [p for p in [("Marta", "Diner")] if not only or p[0] == only])
    goal = [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}]
    text = '[{"item":"kind:bowl_of_stew","op":"has_item","person":"Oskar"}]'
    assert not goal_planner._plan_compiled(Here(), "Oskar", goal, {}).success  # 没让她托人
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {}, {"method": "ask_help", "ask_from": "Marta"})
    assert res.success, res.error
    assert res.plan == [("move", ["Oskar", "Square", "Diner"]), ("ask_help", ["Oskar", "Marta", text]),
                        ("await_deal", ["Oskar", "Marta", text])]
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {}, {"method": "post_request"})
    assert res.success and res.plan == [("post_request", ["Oskar", text]), ("await_deal", ["Oskar", "", text])]
