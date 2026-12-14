"""合约类型（agent/contract_types.py）：所有交易都成交成一笔约定（deals.py）。

- 规则里写这一笔是什么样（contract/4），成不了说为什么（cannot_contract/4）；
- 一手交钱一手交货的（买、卖、设施上自助买、货郎车）条款写 now: true，成交时当场办完；
- 规划器问规则（plan_contract + contract_would_be），条款翻译成规划动作，计划里还原成 deal。

不连 Neo4j：规则用事实，约定用内存世界（test_deals._Store）。
"""

from __future__ import annotations

import pytest

pytest.importorskip("pyswip")

from test_social_rules import answers, node, person, rel  # noqa: E402


@pytest.fixture
def packs():
    import content

    return content.use_packs(["rpg", "diner"])


def at(p, loc):
    return rel("LOCATED_AT", p, loc)


def selling(seller, kind):
    """一份开着的卖货委托（agent/sales.py）。"""
    return node("Contract", f"sale|{seller}|{kind}|0", kind="sale", status="open", to=seller, item=kind)


def market():
    """集市：商人 Bo 手上有一件标价 6 的苹果（挂着卖苹果的委托）；Lin 手上有一件标价 4 的菜、5 块钱。"""
    return (node("Location", "Market")
            + person("Bo", trader=True) + at("Bo", "Market")
            + person("Lin") + at("Lin", "Market")
            + node("Item", "Apple1", archetype="apple", price=6) + rel("HAS_ITEM", "Bo", "Apple1")
            + selling("Bo", "apple")
            + node("Item", "Produce1", archetype="produce", price=4) + rel("HAS_ITEM", "Lin", "Produce1"))


# ---------------------------------------------------------------------
# 规则：一笔是什么样
# ---------------------------------------------------------------------

def test_buying_is_paying_the_price_and_getting_it_on_the_spot(packs):
    (deal,) = answers(market(), "D", "once(contract(buy, 'Lin', _{item: 'Apple1', seller: 'Bo'}, D))")
    pay, give = deal["terms"]
    assert (pay["kind"], pay["by"], pay["for"], pay["cash"], pay["now"]) == ("pay", "Lin", "Bo", 6, True)
    assert (give["kind"], give["by"], give["for"], give["what"], give["item"], give["now"]) == \
        ("give", "Bo", "Lin", "apple", "Apple1", True)
    assert give["ops"] == [{"op": "unlink", "a": "Bo", "a_label": "Person", "b": "Apple1", "b_label": "Item", "rel": "HAS_ITEM"},
                           {"op": "link", "a": "Lin", "a_label": "Person", "b": "Apple1", "b_label": "Item", "rel": "HAS_ITEM"}]
    assert deal["location"] == "Market"
    # 没挂卖货委托就是不卖
    unlisted = [f for f in market() if f not in selling("Bo", "apple")]
    assert answers(unlisted, "D", "once(contract(buy, 'Lin', _{item: 'Apple1', seller: 'Bo'}, D))") == []
    assert answers(unlisted, "W", "once(cannot_contract(buy, 'Lin', _{item: 'Apple1', seller: 'Bo'}, W))") == \
        ["Bo isn't selling Apple1"]


def test_selling_gets_half_the_price(packs):
    (deal,) = answers(market(), "D", "once(contract(sell, 'Lin', _{item: 'Produce1', buyer: 'Bo'}, D))")
    assert [(t["kind"], t["by"], t.get("cash")) for t in deal["terms"]] == [("pay", "Bo", 2), ("give", "Lin", None)]
    why = answers(market(), "W", "once(cannot_contract(sell, 'Lin', _{item: 'Apple1', buyer: 'Bo'}, W))")
    assert why == ["You don't have Apple1"]


# ---------------------------------------------------------------------
# 成交：当场办完
# ---------------------------------------------------------------------

@pytest.fixture
def store(monkeypatch):
    from test_deals import _Store

    return _Store(monkeypatch, cash={"Lin": 10, "Bo": 0})


def _ops_ran(monkeypatch, fail=""):
    import graph_ops

    ran = []

    def apply_all(world, ops, ctx):
        if fail:
            raise ValueError(fail)
        ran.extend(ops)

    monkeypatch.setattr(graph_ops, "apply_all", apply_all)
    return ran


SALE = {"parties": ["Lin", "Bo"], "location": "Market", "terms": [
    {"kind": "pay", "by": "Lin", "for": "Bo", "cash": 6, "now": True, "step": 1},
    {"kind": "give", "by": "Bo", "for": "Lin", "what": "apple", "item": "Apple1", "now": True, "step": 1,
     "ops": [{"op": "link", "a": "Lin", "b": "Apple1", "rel": "HAS_ITEM"}]}]}


def test_a_sale_is_done_the_moment_it_is_agreed(store, monkeypatch):
    import contract_types

    ran = _ops_ran(monkeypatch)
    deal, said = contract_types.make(None, SALE, now=5.0, type_="buy")
    assert deal["status"] == "done" and deal["contract"] == "buy"
    assert store.cash == {"Lin": 4, "Bo": 6} and ran == SALE["terms"][1]["ops"]
    assert store.todos == {}, "nothing left for anyone to do"
    assert "Lin paid Bo 6 cash" in said


def test_if_the_thing_cant_be_handed_over_the_money_goes_back(store, monkeypatch):
    import contract_types

    _ops_ran(monkeypatch, fail="Bo doesn't have Apple1")
    deal, said = contract_types.make(None, SALE, now=5.0, type_="buy")
    assert deal is None and said == "Bo doesn't have Apple1"
    assert store.cash == {"Lin": 10, "Bo": 0}


def test_a_sale_she_cant_afford_is_not_made(store, monkeypatch):
    import contract_types

    _ops_ran(monkeypatch)
    store.cash["Lin"] = 3
    assert contract_types.make(None, SALE, now=5.0) == (None, "Lin can't pay the 6 cash")


def test_a_buy_step_goes_through_the_contract(monkeypatch):
    import combat
    import contract_types
    import graph_ops

    placed = []
    monkeypatch.setattr(combat, "now", lambda world: 7.0)
    monkeypatch.setattr(contract_types, "place", lambda world, type_, who, args, now: placed.append(
        (type_, who, args)) or ({"id": "d", "status": "done"}, "Deal"))
    op = {"op": "contract", "type": "buy", "args": {"item": "@i", "seller": "@seller"}}
    graph_ops.apply_op(None, op, {"actor": "Lin", "c": "Lin", "i": "Apple1", "seller": "Bo"})
    assert placed == [("buy", "Lin", {"item": "Apple1", "seller": "Bo"})]
    assert contract_types.left_open("Lin") == "", "a sale done on the spot does not cut her plan short"


# ---------------------------------------------------------------------
# 规划：问规则（plan_contract + contract_would_be），条款翻译成规划动作
# ---------------------------------------------------------------------

def test_the_planner_leaves_contract_actions_to_the_rules(packs):
    from compiler import Compiler, PlanningConfig, Snapshot, _planned_effects

    effects = [{"op": "contract", "type": "buy", "args": {}}, {"op": "set_state", "state": "x"}]
    assert _planned_effects(effects) == [{"op": "set_state", "state": "x"}]
    from content import get_content

    comp = Compiler(Snapshot(), "Lin", PlanningConfig(), get_content())
    assert all(comp._excluded(n) for n in ("buy", "sell", "buy_from", "order_bowl_of_stew"))


def test_buying_and_selling_become_planning_steps(packs):
    """Lin 在集市：跟 Bo 按类买苹果（付 6、手上多一个苹果），菜卖给商人 Bo（她交出 Produce1、收 2）。"""
    import contract_types

    got = answers(market(), "_{type: T, args: A, deal: D}",
                  "plan_contract(T, 'Lin', A), once(contract_would_be(T, 'Lin', A, D))")
    specs = {s["name"]: s for s in (contract_types.deal_spec(g["type"], g["args"], g["deal"], "Lin", {"apple": {}})
                                     for g in got)}
    buy, sell = specs["deal--buy--apple--Bo"], specs["deal--sell--Bo--Produce1"]
    assert buy["requires"] == [{"op": "person_at", "person": "@c", "location": "Market"},
                               {"op": "money_gte", "person": "@c", "value": 6}]
    assert buy["effects"] == [{"op": "pay", "from": "@c", "to": "Bo", "amount": 6},
                              {"op": "spawn_item", "held_by": "@c", "archetype": "apple"}]
    assert buy["deal"]["net"] == 6 and contract_types.step_cost("deal", buy["decode_as"]["args"]) == 6.0
    assert sell["requires"] == [{"op": "person_at", "person": "@c", "location": "Market"},
                                {"op": "has_item", "person": "@c", "item": "Produce1"}]
    assert sell["effects"] == [
        {"op": "pay", "from": "Bo", "to": "@c", "amount": 2},
        {"op": "unlink", "a": "@c", "a_label": "Person", "b": "Produce1", "b_label": "Item", "rel": "HAS_ITEM"},
        {"op": "link", "a": "Bo", "a_label": "Person", "b": "Produce1", "b_label": "Item", "rel": "HAS_ITEM"}]
    assert (sell["deal"]["net"], sell["deal"]["gives"]) == (-2, "Produce1")
    assert sell["decode_as"] == {"action": "deal", "args": ["@c", "sell", '{"buyer":"Bo","item":"Produce1"}', "-2"]}


def test_a_planned_deal_is_made_by_kind(packs):
    """计划里那一步按类成交：规则按当时的世界挑一件；卖光了说为什么。"""
    (deal,) = answers(market(), "D", "once(contract(buy, 'Lin', _{kind: apple, seller: 'Bo'}, D))")
    assert deal["terms"][1]["item"] == "Apple1"
    gone = [f for f in market() if "Apple1" not in f] + selling("Bo", "apple")
    assert answers(gone, "W", "once(cannot_contract(buy, 'Lin', _{kind: apple, seller: 'Bo'}, W))") == \
        ["There is no apple left to buy"]
    assert answers(market(), "W", "once(cannot_contract(buy, 'Lin', _{kind: fish}, W))") == ["Nobody is selling fish"]


def test_the_deal_step_places_the_contract_it_names(monkeypatch):
    import combat
    import contract_types
    import graph_ops

    placed = []
    monkeypatch.setattr(combat, "now", lambda world: 5.0)
    monkeypatch.setattr(contract_types, "place", lambda world, type_, who, args, now: placed.append((type_, who, args))
                        or ({"id": "d", "status": "done"}, "ok"))
    op = {"op": "contract", "type": "@type", "args": "@args"}
    graph_ops.apply_op(None, op, {"actor": "Lin", "type": "buy", "args": '{"kind":"apple","seller":"Bo"}'})
    assert placed == [("buy", "Lin", {"kind": "apple", "seller": "Bo"})]


# ---------------------------------------------------------------------
# 委托板：挂委托是一笔还不知道跟谁的合约（type request）
# ---------------------------------------------------------------------

def test_a_request_is_a_contract_with_nobody_yet(packs):
    (deal,) = answers(market(), "D", "once(contract(request, 'Lin', _{kind: fish, why: 'for supper'}, D))")
    assert deal["parties"] == ["Lin", ""] and deal["why"] == "for supper"
    assert [(t["kind"], t["by"], t["for"], t.get("what")) for t in deal["terms"]] == [("give", "", "Lin", "fish")]
    (deal,) = answers(market(), "D", "once(contract(request, 'Lin', _{kind: fish, reward: 3}, D))")
    assert deal["terms"][1] == {"kind": "pay", "by": "Lin", "for": "", "cash": 3, "step": 2}


def test_posting_goes_on_the_board(monkeypatch):
    import contract_types
    import job_board

    posted = []
    monkeypatch.setattr(job_board, "known_kind", lambda world, kind: kind != "unicorn")
    monkeypatch.setattr(job_board, "helping_with", lambda world, who, kind: "")
    monkeypatch.setattr(job_board, "post", lambda world, poster, kind, **k: posted.append((poster, kind, k)) or (
        {"id": "deliver|Lin|fish|5", "poster": poster, "kind": kind, "reward": 4} if len(posted) == 1 else None))
    spec = {"parties": ["Lin", ""], "why": "for supper",
            "terms": [{"kind": "give", "by": "", "for": "Lin", "what": "fish", "step": 1}]}
    deal, said = contract_types.make(None, spec, now=5.0, type_="request")
    assert said == "Posted a request on the board: fish, paying 4" and deal["status"] == "open"
    assert posted == [("Lin", "fish", {"at": 5.0, "reason": "for supper", "reward": None, "contract": "request"})]
    assert contract_types.make(None, spec, now=6.0)[1] == "Your request for fish is already on the board"
    spec["terms"][0]["what"] = "unicorn"
    assert contract_types.make(None, spec, now=6.0)[1] == "There is no such thing as unicorn here to ask for"


def test_the_planner_can_take_a_request_and_post_one():
    import contract_types

    give = {"name": "give", "params": [{"name": "giver", "type": "Person"}, {"name": "i", "type": "Item"},
                                        {"name": "receiver", "type": "Person"}, {"name": "l", "type": "Location"}],
            "requires": [{"op": "person_at", "person": "@receiver", "location": "@l"}],
            "effects": [{"op": "link", "a": "@receiver", "b": "@i", "rel": "HAS_ITEM"}]}
    spec = contract_types._fulfil_spec(give, "Oren", "fish", 7)
    assert spec["name"] == "fulfil_request--Oren--fish" and [p["name"] for p in spec["params"]] == ["giver", "i", "l"]
    assert spec["requires"][0] == {"op": "person_at", "person": "Oren", "location": "@l"}
    assert spec["effects"] == [{"op": "link", "a": "Oren", "b": "@i", "rel": "HAS_ITEM"},
                               {"op": "pay", "from": "Oren", "to": "@giver", "amount": 7}]
    assert spec["decode_as"] == {"action": "give", "args": ["@giver", "@i", "Oren", "@l"]}
    post = contract_types._post_spec("bowl_of_stew", {"bowl_of_stew": {}})
    assert post["effects"] == [{"op": "spawn_item", "held_by": "@c", "archetype": "bowl_of_stew"}]
    assert post["decode_as"] == {"action": "post_request", "args": ["@c", "bowl_of_stew"]}
    assert contract_types._wanted_kinds([{"op": "has_item", "person": "@self", "item": "kind:fish"},
                                         {"op": "has_item", "person": "Bo", "item": "kind:rope"}], "Kai") == ["fish"]


from test_money import AXE, World, camp, every_pack, give_cash  # noqa: E402,F401  （营地：Kai 要一把 8 块的斧子）


def test_short_of_money_she_takes_a_request_on_the_way(camp, monkeypatch):
    """卖东西凑不够：委托板上 Oren 出 7 块要一条鱼，她手上正好有——交给他、拿钱、再买斧子，一个计划。"""
    import compiler
    import goal_planner
    import job_board
    import money

    camp["held"] = {"Fish1": ("fish", 2)}  # 卖给商人只值 1 块
    snap0 = compiler.load_snapshot

    def with_oren(world):
        s = snap0(world)
        s.objects["Oren"] = ("Person", {"hp": 100})
        s.location["Oren"] = "River"
        give_cash(s, "Oren", 10)  # 付得出说好的 7
        return s

    monkeypatch.setattr(compiler, "load_snapshot", with_oren)
    monkeypatch.setattr(job_board, "open_requests", lambda world, exclude=None: [
        {"poster": "Oren", "kind": "fish", "reward": 7}])
    monkeypatch.setattr(job_board, "open_request", lambda world, poster, kind: None)
    monkeypatch.setattr(money, "have", lambda world, who: 10 if who == "Oren" else 2)  # Kai 手上 2 块：挂不出像样的委托
    res = goal_planner._plan_compiled(World(), "Kai", AXE, {})
    assert res.success, res.error
    assert res.plan[1][0] == "give" and res.plan[1][1][1] in ("Fish1", "kind:fish") and res.plan[1][1][2] == "Oren", res.plan
    assert res.plan[-1] == ("deal", ["Kai", "buy", '{"kind":"axe","seller":"Reed"}', "8"]), res.plan
    assert len(res.plan) == 3, "no selling the fish"


# ---------------------------------------------------------------------
# 请人代做（help）：帮手待办上一条，做完她付钱；不做整笔作废
# ---------------------------------------------------------------------

def test_hiring_someone_here_is_a_task_for_them_and_pay_after(packs):
    hire = "once(contract(help, 'Lin', _{helper: 'Bo', do: tend, what: 'Plot1', price: '2'}, D))"
    (deal,) = answers(market(), "D", hire)
    do, pay = deal["terms"]
    assert (do["kind"], do["by"], do["for"], do["do"], do["step"]) == ("do", "Bo", "Lin", {"do": "tend", "what": "Plot1"}, 1)
    assert (pay["kind"], pay["by"], pay["for"], pay["cash"], pay["step"]) == ("pay", "Lin", "Bo", 2, 2)
    why = "once(cannot_contract(help, 'Lin', _{helper: H, do: tend, what: 'Plot1', price: 2}, W))"
    assert answers(market() + person("Ada") + at("Ada", "Field"), "W", why.replace("H", "'Ada'")) == ["Ada is not here"]
    cold = market() + rel("FEELS", "Bo", "Lin", value=-5)
    assert answers(cold, "D", hire) == []
    assert answers(cold, "W", why.replace("H", "'Bo'")) == ["Bo won't do anything for you"]


def test_a_hired_job_pays_when_done_and_is_off_if_dropped(store, monkeypatch):
    import contract_types
    import deals

    store.cash = {"Lin": 10, "Bo": 0}
    spec = {"parties": ["Lin", "Bo"], "terms": [
        {"kind": "do", "by": "Bo", "for": "Lin", "do": {"do": "tend", "what": "Plot1"}, "step": 1},
        {"kind": "pay", "by": "Lin", "for": "Bo", "cash": 2, "step": 2}]}
    deal, said = contract_types.make(None, spec, now=5.0, type_="help")
    assert deal["status"] == "open" and said == "Deal: Bo will tend Plot1 for Lin → Lin pays Bo 2 cash"
    task = store.todo("Bo", 0)
    assert task["goal"] == {"goal": "Perform action", "target_entity": "tend", "args": ["Plot1"]}
    deals.on_settled(None, "Bo", task, "kept")
    assert store.cash == {"Lin": 8, "Bo": 2} and store.deal()["status"] == "done"


# 一个可以请人代做的动作（现在的内容包里没有，写在这里试机制）
TEND = {"name": "tend", "delegable": {"price": 2},
        "params": [{"name": "c", "type": "Person", "source": "self"}, {"name": "p", "type": "Item", "source": "here"},
                   {"name": "l", "type": "Location", "source": "here"}],
        "requires": [{"op": "person_at", "person": "@c", "location": "@l"},
                     {"op": "item_at", "entity": "@p", "location": "@l"},
                     {"op": "prop_gte", "entity": "@c", "label": "Person", "prop": "hp", "value": 1}],
        "effects": [{"op": "set_prop", "entity": "@p", "label": "Item", "prop": "needs_care", "value": False},
                    {"op": "spawn_item", "archetype": "turnip", "held_by": "@c"}]}


def test_the_planner_sees_hiring_as_the_job_done_for_pay():
    import contract_types

    hire = contract_types._hire_spec(TEND)
    assert [p["name"] for p in hire["params"]] == ["hirer", "helper", "meet", "p", "l"]
    assert {"op": "person_at", "person": "@c", "location": "@l"} not in hire["requires"], "the helper walks there"
    assert {"op": "prop_gte", "entity": "@helper", "label": "Person", "prop": "hp", "value": 1} in hire["requires"]
    assert hire["effects"] == [
        {"op": "set_prop", "entity": "@p", "label": "Item", "prop": "needs_care", "value": False},
        {"op": "spawn_item", "archetype": "turnip", "held_by": "@hirer"},  # 收成还是她的
        {"op": "pay", "from": "@hirer", "to": "@helper", "amount": 2}]
    assert hire["decode_as"] == {"action": "hire", "args": ["@hirer", "@helper", "tend", "@p", "2"]}


def test_hire_and_post_request_are_content_actions_kept_out_of_planning():
    import content

    acts = content.use_packs(["diner"]).actions
    assert acts["hire"]["planning"] is False and acts["post_request"]["planning"] is False
    assert content.validate_action_spec(dict(acts["hire"], planning=True)).endswith(
        'a Text param only works in an action with "planning": false')


def test_a_post_request_step_goes_through_the_contract(monkeypatch):
    import combat
    import contract_types
    import graph_ops

    placed = []
    monkeypatch.setattr(combat, "now", lambda world: 7.0)
    monkeypatch.setattr(contract_types, "place", lambda world, type_, who, args, now: placed.append(
        (type_, who, args)) or ({"id": "d", "status": "open"}, "Posted"))
    graph_ops.apply_all(None, [{"op": "contract", "type": "request", "args": {"kind": "@kind"}}],
                        {"actor": "Kai", "c": "Kai", "kind": "fish"})
    assert placed == [("request", "Kai", {"kind": "fish"})]


def test_far_from_the_plot_she_pays_someone_here_to_tend_it():
    """地块在五跳外、帮手就在身边：规划器算作他做了（还原成 hire），不自己走过去。"""
    pytest.importorskip("up_enhsp")
    import content
    import contract_types
    from compiler import Snapshot, plan_compiled

    content.use_packs(["diner"])
    tend = {k: v for k, v in TEND.items() if k != "delegable"}
    tend["effects"] = TEND["effects"][:1]
    hire = contract_types._hire_spec(dict(tend, delegable={"price": 2}))
    s = Snapshot()
    path = ["Yard", "A", "B", "C", "D", "Field"]
    for p in path:
        s.objects[p] = ("Location", {})
    s.edges["ADJACENT_TO"] = {(a, b) for a, b in zip(path, path[1:])} | {(b, a) for a, b in zip(path, path[1:])}
    s.objects.update(Ada=("Person", {"hp": 10}), Bea=("Person", {"hp": 10}),
                     Plot1=("Item", {"item_kind": "plot", "needs_care": True, "portable": False}))
    s.location.update(Ada="Yard", Bea="Yard", Plot1="Field")
    goal = [{"op": "prop_eq", "entity": "Plot1", "prop": "needs_care", "value": False}]
    alone = plan_compiled(None, "Ada", goal, overrides={"extra_actions": [tend]}, snapshot=s)
    assert alone["plan"][-1] == ("tend", ["Ada", "Plot1", "Field"])
    got = plan_compiled(None, "Ada", goal, overrides={"extra_actions": [tend, hire]}, snapshot=s)
    assert got["plan"] == [("hire", ["Ada", "Bea", "tend", "Plot1", "2"])]
