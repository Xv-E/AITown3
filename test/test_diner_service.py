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
        facts += owes("Oskar", "bowl_of_stew")
    return facts


def owes(client, kind, state="open"):
    """Marta 跟 client 一笔开着的约定：她让他手上有一件 kind。"""
    import json

    data = {"terms": [{"kind": "goal", "by": "Marta", "for": client, "state": state,
                       "conditions": [{"op": "has_item", "person": client, "item": f"kind:{kind}", "count": 1}]}]}
    return node("Contract", f"deal|{client}|Marta|90", **{"from": client}, to="Marta", kind="deal", status="open",
                data=json.dumps(data))


# 计划里的一单：deal 动作，按规则说的那一笔成交（她净付 4）
ORDER_STEP = ("deal", ["Oskar", "Marta", '[{"item":"kind:bowl_of_stew","op":"has_item","person":"Oskar"}]', "4"])
WAIT_STEP = ("await_deal", ORDER_STEP[1][:3])  # 成交以后"等它办成"：碗到手在这一步


def ask(facts, template, goal, now=100.0):
    return answers(facts, template, goal, now=now)


ORDER = [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}]
STEW = "[_{op: has_item, person: 'Oskar', item: 'kind:bowl_of_stew'}]"


# ---------------------------------------------------------------------
# 规则：一单是怎样的一笔，什么时候点不了，客人自己点
# ---------------------------------------------------------------------

def test_why_she_cannot_order(diner):
    def why(who="Oskar", goal=STEW, **kw):
        got = ask(cafe(**kw), "W", f"once(cannot_contract('{who}', 'Marta', {goal}, W))")
        return got[0] if got else ""

    assert why(owner_in=False) == "The diner is closed", "the cook alone doesn't open it"
    assert why("Marta") in ("You can't make a deal with yourself",
                            "You run the diner yourself: there is nobody to order from")
    assert why(goal="[_{op: has_item, person: 'Oskar', item: 'kind:pie'}]") == "pie is not on the menu (menu: bowl_of_stew)"


def test_hungry_with_food_in_hand_he_eats_it(diner):
    """跑出来的：Oskar 买了 8 碗炖菜，一碗没吃。答应给别人的那份不吃。"""
    def first(who, facts):
        got = ask(facts, "[A, T]", f"want('{who}', G), get_dict(source, G, diner), get_dict(goal, G, A), get_dict(target, G, T)")
        return got

    def bowl(who):
        return node("Item", "Bowl1", item_kind="food", archetype="bowl_of_stew") + rel("HAS_ITEM", who, "Bowl1")

    assert first("Oskar", cafe() + bowl("Oskar")) == [["Use item", "Bowl1"]], "eats, doesn't buy another"
    assert first("Oskar", cafe(satiety=80) + bowl("Oskar")) == [], "not hungry"
    hungry = [f for f in cafe(ordered=True) + bowl("Marta")] + node("Person", "Marta", satiety=20)
    assert first("Marta", hungry) == [], "that one is Oskar's"


def test_an_order_is_a_promise_like_any_other(diner):
    """点了菜、别人许了菜：不再要一份，也不守着；欠着别的（钱、菜料）不耽误他饿了去吃。"""
    def wants(who, facts):
        return [g.get("source") for g in ask(facts, "G", f"want('{who}', G)")]

    assert "diner" in wants("Oskar", cafe())
    assert wants("Oskar", cafe(ordered=True)) == [], "it's coming: neither asks again nor stands and waits"
    for kind in ("cash", "produce"):
        assert "diner" in wants("Oskar", cafe() + owes("Oskar", kind)), kind
    assert "diner" in wants("Oskar", cafe() + owes("Oskar", "bowl_of_stew", state="done")), "that one was served"


def test_the_owner_never_goes_round_asking(diner):
    """跑出来的：Ren 没钱，Marta 每半小时过来问一次，问了 79 次，他走不开。点不点是客人自己的事。"""
    for cash in (0, 3, 4, 9):
        facts = cafe(cash=cash)
        assert ask(facts, "E", "react('Marta', E)") == [], cash
        assert ask(facts, "E", "after(converse('Marta', 'Oskar', 'Diner'), E), get_dict(name, E, make_deal)") == [], cash
        wants = ask(facts, "C", "want('Oskar', G), get_dict(source, G, diner), get_dict(conditions, G, C)")
        assert bool(wants) == (cash >= 4), "orders for himself, once he can pay"


def test_carrying_someone_elses_dinner_doesnt_fill_him(diner):
    bowl = node("Item", "Bowl1", item_kind="food", archetype="bowl_of_stew") + rel("HAS_ITEM", "Oskar", "Bowl1")
    facts = cafe() + bowl + rel("OWNS", "Ren", "Bowl1")
    assert ask(facts, "A", "want('Oskar', G), get_dict(source, G, diner), get_dict(goal, G, A)") == ["Achieve"], "Ren's: orders his own"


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
    monkeypatch.setattr(contract_types, "_at", lambda world, who, where: True)
    monkeypatch.setattr(contract_types, "hand_now", lambda world, deal, now=0.0: [])  # 柜台空着：现做
    _rules_see(monkeypatch, cafe())
    return st


def test_the_order_goes_through_and_the_owner_is_paid(store):
    import contract_types
    import deals

    deal, said = contract_types.order(None, "Oskar", "bowl_of_stew", now=100.0)
    assert said == "Deal: Oskar pays Marta 4 cash; Marta will see that Oskar has 1 bowl of stew; " \
                   "Marta will have 1 bowl of stew ready at Diner, then Oskar will come to Diner for it"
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


def test_nobody_orders_at_a_place_they_dont_know(kitchen, monkeypatch):
    """跑出来的：Lin 没去过餐馆，计划里少了"走过去"，站在菜园里连着成交了 9 次都没成。"""
    import goal_planner

    _rules_see(monkeypatch, cafe(oskar_at="Square"))
    _customer_kitchen(kitchen, coin_weight=0.1)
    kitchen.edges["CONTAINS"] = set()
    kitchen.objects["Square"] = ("Location", {})
    kitchen.location["Oskar"] = "Square"
    del kitchen.objects["Diner"]
    res = goal_planner._plan_compiled(Here(), "Oskar", [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}], {})
    assert not res.success, res.plan


@pytest.mark.parametrize("had, wants, gives", [(4, 5, 1), (4, 7, 3), (0, 2, 2)])
def test_money_is_handed_over_note_by_note(kitchen, monkeypatch, had, wants, gives):
    """跑出来的：Marta 有 20 块，"让 Ren 有 5 块"（他有 4 块）却排不出来，到处去问哪里有钱。"""
    import goal_planner

    _rules_see(monkeypatch, cafe())
    note = {"item_kind": "cash", "archetype": "cash", "portable": True}
    kitchen.objects["Cash_2"] = ("Item", dict(note, count=20))
    kitchen.holder["Cash_2"] = "Oskar"
    if had:
        kitchen.objects["Cash_3"] = ("Item", dict(note, count=had))
        kitchen.holder["Cash_3"] = "Ren"
    goal = [{"op": "has_item", "person": "Ren", "item": "kind:cash", "count": wants}]
    give = ("give", ["Oskar", "Cash_2", "Ren", "Diner"])
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert res.success and res.plan == [give] * gives, res.error
    kitchen.objects["Square"] = ("Location", {})
    kitchen.location["Oskar"] = "Square"
    kitchen.edges.setdefault("ADJACENT_TO", set()).update({("Square", "Diner"), ("Diner", "Square")})
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
    assert res.success and res.plan == [("move", ["Oskar", "Square", "Diner"])] + [give] * gives, "walks over first"
    kitchen.objects["Cash_2"] = ("Item", dict(note, count=gives - 1 or 1))
    if gives > 1:
        res = goal_planner._plan_compiled(Here(), "Oskar", goal, {})
        assert not res.success and res.gaps == [{"kind": "money", "what": 1.0}]


def test_insisting_on_buying_is_a_deal(kitchen, monkeypatch):
    """跑出来的：点名 "method": "buy"，规划器说 "buy can't be done here"，Marta 整天没进到菜。"""
    import goal_planner

    _rules_see(monkeypatch, cafe())
    _customer_kitchen(kitchen)  # 自己做更省，可她就是要买
    goal = [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}]
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {}, {"method": "buy"})
    assert res.success and res.plan == [ORDER_STEP, WAIT_STEP], res.error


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


def _bowl_deal():
    return {"id": "d1", "status": "open", "parties": ["Oskar", "Marta"], "terms": [
        {"kind": "pay", "by": "Oskar", "for": "Marta", "cash": 4, "state": "open"},
        {"kind": "goal", "by": "Marta", "for": "Oskar", "state": "open",
         "conditions": [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew", "count": 1}]}]}


def _waiting_loop(monkeypatch, deal):
    """Oskar 的计划走到等那碗炖菜：不连库的世界里一个够用的游戏循环。"""
    import deals
    import intents
    from game_loop import AgentState, GameLoop
    from test_intents import People

    monkeypatch.setattr(intents, "helpers", lambda world, who: [])
    monkeypatch.setattr(deals, "load", lambda world, i: deal if i == "d1" else None)
    monkeypatch.setattr(deals, "open_deals", lambda world: [])
    loop = GameLoop.__new__(GameLoop)
    loop.verbose, loop.sim_time, loop.world = False, 10.0, People()
    loop.logged, loop.pushed = [], []
    loop._is_player = lambda st: False
    loop._log = lambda st, kind, text, **k: loop.logged.append(text)
    loop._push_triggers = lambda st, new: loop.pushed.extend(new)
    state = AgentState(agent=type("A", (), {"name": "Oskar"})())
    state.last_goal = {"goal": "Collect item", "target_entity": "kind:pie", "reason": "a gift", "source": "llm"}
    return loop, state


def test_a_parked_plan_waits_for_the_order_then_carries_on(monkeypatch):
    import intents
    import todos

    deal = _bowl_deal()
    loop, state = _waiting_loop(monkeypatch, deal)
    assert loop._block_on_deal(state, "d1") and state.last_goal["todo_key"]
    assessed = []

    def assess(g):
        assessed.append(g)
        return type("R", (), {"ok": True, "plan": [("give", ["Oskar"])], "already_satisfied": False, "engine": ""})()

    assert intents.resume(loop.world, "Oskar", assess, now=500.0) == (None, None, []) and not assessed, "wait"
    [it] = intents.load(loop.world, "Oskar")
    assert intents.waiting_on(loop.world, "Oskar", it) == [{"kind": "bowl_of_stew", "by": "Marta"}]
    assert "waiting on: Marta: bowl_of_stew" in todos.lines(loop.world, "Oskar")[0]
    loop._wake_waiting(state)
    assert loop.pushed == [], "still open: nobody to wake"
    deal["status"] = "done"
    loop._wake_waiting(state)
    [t] = loop.pushed
    assert t.kind == "deal_settled" and "go on with Get kind:pie" in t.text and t.priority < 0.8
    loop._wake_waiting(state)
    assert len(loop.pushed) == 1, "woken once"
    it, res, _ = intents.resume(loop.world, "Oskar", assess, now=510.0)
    assert it["goal_data"]["target_entity"] == "kind:pie" and len(assessed) == 1, "the bowl came: go on"


def test_the_one_waiting_is_told_when_the_deal_falls_through(monkeypatch):
    deal = _bowl_deal()
    loop, state = _waiting_loop(monkeypatch, deal)
    loop._block_on_deal(state, "d1")
    deal["status"] = "cancelled"
    loop._wake_waiting(state)
    assert "find another way to Get kind:pie" in loop.pushed[0].text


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
    loop._block_on_deal = lambda st, deal: parked.append(deal) or True
    loop._log = lambda *a, **k: None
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
    assert parked == ["d1"] and st.current_plan is None
    st = at_wait("off")
    assert st.status == "failed" and "off" in st.replan_reason and st.current_plan, "replans"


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
    broke = goal_planner._plan_compiled(Here(), "Oskar", goal, {}, {"method": "ask_help", "ask_from": "Marta"})
    assert not broke.success and "short" in broke.error, "she would ask to be paid, and he has nothing"
    monkeypatch.setattr("contract_types.quote", lambda *a, **k: 0)
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {}, {"method": "ask_help", "ask_from": "Marta"})
    assert res.success, res.error
    assert res.plan == [("move", ["Oskar", "Square", "Diner"]), ("ask_help", ["Oskar", "Marta", text]),
                        ("await_deal", ["Oskar", "Marta", text])]
    res = goal_planner._plan_compiled(Here(), "Oskar", goal, {}, {"method": "post_request"})
    assert res.success and res.plan == [("post_request", ["Oskar", text]), ("await_deal", ["Oskar", "", text])]
