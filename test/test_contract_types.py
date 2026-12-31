"""合约只有一种（agent/contract_types.py）：委托人把一个目标交给接活的人，付规则定的价钱。

- 规则说谁肯接、多少钱、在哪（deal_ok/5），成不了说为什么（cannot_contract/4）；
- 成交时钱押出来，接活的人手上（店面容器里）就有、又在一处的当场交过去；
- 规划器问规则（plan_contract/4），一笔翻译成规划动作（付钱 + 目标成立），计划里还原成 deal。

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
# 规则：谁肯接、多少钱、在哪
# ---------------------------------------------------------------------

def _ok(facts, client, contractor, goal):
    return answers(facts, "_{p: P, l: L}", f"once(deal_ok('{client}', '{contractor}', {goal}, P, L))")


APPLES = "[_{op: has_item, person: 'Lin', item: 'kind:apple', count: 2}]"
APPLE1 = "[_{op: has_item, person: 'Lin', item: 'Apple1'}]"
PRODUCE_TO_BO = "[_{op: has_item, person: 'Bo', item: 'Produce1'}]"


def test_buying_is_a_goal_the_seller_sees_to_at_his_price(packs):
    assert _ok(market(), "Lin", "Bo", APPLES) == [{"p": 12, "l": "Market"}], "two apples: twice the price"
    assert _ok(market(), "Lin", "Bo", APPLE1) == [{"p": 6, "l": "Market"}]
    unlisted = [f for f in market() if f not in selling("Bo", "apple")]
    assert _ok(unlisted, "Lin", "Bo", APPLES) == [], "not on sale: no deal"
    assert answers(unlisted, "W", f"once(cannot_contract('Lin', 'Bo', {APPLE1}, W))") == ["Bo isn't selling Apple1"]


def test_selling_is_seeing_that_the_trader_has_it_for_half_the_price(packs):
    assert _ok(market(), "Bo", "Lin", PRODUCE_TO_BO) == [{"p": 2, "l": "Market"}]
    assert answers(market(), "W", "once(cannot_contract('Bo', 'Lin', [_{op: has_item, person: 'Bo', item: 'Apple1'}], W))") \
        == ["Lin doesn't have Apple1"]


def test_anyone_willing_takes_on_a_job_at_the_price_agreed(packs):
    job = "[_{op: has_item, person: 'Ren', item: 'Letter1'}]"
    facts = market() + person("Ren") + at("Ren", "Mill")
    assert answers(facts, "L", f"once(deal_ok('Lin', 'Bo', {job}, 3, L))") == ["Market"], "agreed price"
    assert _ok(facts, "Lin", "Bo", job) == [{"p": 2, "l": "Market"}], "not agreed: by the size of the job"
    assert _ok(facts + person("Pia", player=True), "Lin", "Pia", job) == [], "a player decides for themselves"


def test_what_she_only_holds_is_not_hers_to_sell(packs):
    facts = market() + person("Ivy") + rel("OWNS", "Ivy", "Produce1")  # Lin 拿着 Ivy 的菜
    assert _ok(facts, "Bo", "Lin", PRODUCE_TO_BO) == [], "not hers"
    assert answers(facts, "W", f"once(cannot_contract('Bo', 'Lin', {PRODUCE_TO_BO}, W))") == ["Produce1 is Ivy's: only Ivy can say where it goes"]
    assert not [g for g in answers(facts, "G", "plan_contract('Lin', 'Bo', 'Lin', G)")], "the planner doesn't sell it either"


def test_the_planner_sees_buying_and_selling(packs):
    got = answers(market(), "_{c: C, x: X, g: G}", "plan_contract('Lin', C, X, G)")
    assert {"c": "Lin", "x": "Bo", "g": [{"op": "has_item", "person": "Lin", "item": "kind:apple"}]} in got
    assert {"c": "Bo", "x": "Lin", "g": [{"op": "has_item", "person": "Bo", "item": "Produce1"}]} in got


# ---------------------------------------------------------------------
# 成交
# ---------------------------------------------------------------------

@pytest.fixture
def store(monkeypatch):
    import contract_types
    from test_deals import _Store

    st = _Store(monkeypatch, cash={"Lin": 10, "Bo": 0})
    monkeypatch.setattr(contract_types, "absolute", lambda world, goal: goal)
    monkeypatch.setattr(contract_types, "patience", lambda world, x="": 100.0)
    monkeypatch.setattr(contract_types, "plan_rights", lambda world, c, x, g: [])
    monkeypatch.setattr(contract_types, "_at", lambda world, who, where: True)
    return st


def _rules(monkeypatch, facts):
    import rulebook

    monkeypatch.setattr(rulebook, "ask", lambda world, template, goal, **k: answers(facts, template, goal))


def _hands(monkeypatch, store, gives=True):
    import contract_types
    import deals

    def hand_now(world, deal, now=0.0):
        if not gives:
            return []
        store.give("Lin", "apple")
        return deals.check(world, "Bo", now=now)

    monkeypatch.setattr(contract_types, "hand_now", hand_now)


def test_a_sale_holds_the_money_and_is_done_when_the_thing_is_handed_over(packs, store, monkeypatch):
    import contract_types

    _rules(monkeypatch, market())
    _hands(monkeypatch, store)
    goal = [{"op": "has_item", "person": "Lin", "item": "kind:apple", "count": 1}]
    deal, said = contract_types.place(None, "Lin", "Bo", goal, now=5.0)
    assert deal["status"] == "done" and store.cash == {"Lin": 4, "Bo": 6}
    assert said.startswith("Deal: Lin pays Bo 6 cash") and "Lin paid Bo 6 cash" in said
    assert contract_types.just_made("Lin") == deal["id"], "the wait step after it finds it done and goes on"


def test_a_job_left_open_holds_the_money_until_it_is_done(packs, store, monkeypatch):
    import contract_types
    import deals

    _rules(monkeypatch, market())
    _hands(monkeypatch, store, gives=False)
    goal = [{"op": "has_item", "person": "Lin", "item": "kind:apple", "count": 1}]
    deal, _ = contract_types.place(None, "Lin", "Bo", goal, now=5.0)
    assert deal["status"] == "open" and deal["deadline"] == 105.0 and store.cash == {"Lin": 4, "Bo": 0}
    assert contract_types.just_made("Lin") == deal["id"]
    store.give("Lin", "apple")
    deals.check(None, "Bo")
    assert store.cash == {"Lin": 4, "Bo": 6}


def test_no_money_no_deal_and_the_rules_say_why(packs, store, monkeypatch):
    import contract_types

    _rules(monkeypatch, market())
    _hands(monkeypatch, store)
    store.cash["Lin"] = 3
    goal = [{"op": "has_item", "person": "Lin", "item": "kind:apple", "count": 1}]
    assert contract_types.place(None, "Lin", "Bo", goal, now=5.0) == (None, "Lin can't pay the 6 cash")
    assert contract_types.place(None, "Lin", "Lin", goal, now=5.0)[1] == "You can't make a deal with yourself"
    unlisted = [f for f in market() if f not in selling("Bo", "apple")]
    _rules(monkeypatch, unlisted)
    assert contract_types.place(None, "Lin", "Bo", goal, now=5.0) == (None, "Bo isn't selling apple")


def test_the_deal_step_says_who_pays_by_the_sign_of_cash(monkeypatch):
    import combat
    import contract_types
    import graph_ops

    placed = []
    monkeypatch.setattr(combat, "now", lambda world: 7.0)
    monkeypatch.setattr(contract_types, "place", lambda world, client, contractor, goal, now, price=None: placed.append(
        (client, contractor, goal, price)) or ({"id": "d", "status": "done"}, "Deal"))
    buy = {"op": "contract", "with": "@seller", "cash": "1", "goal": [{"op": "has_item", "person": "@c", "item": "@i"}]}
    graph_ops.apply_op(None, buy, {"actor": "Lin", "c": "Lin", "i": "Apple1", "seller": "Bo"})
    sell = {"op": "contract", "with": "@with", "goal": "@goal", "cash": "@cash"}
    graph_ops.apply_op(None, sell, {"actor": "Lin", "with": "Bo", "cash": "-2",
                                    "goal": '[{"op":"has_item","person":"Bo","item":"Produce1"}]'})
    assert placed == [("Lin", "Bo", [{"op": "has_item", "person": "Lin", "item": "Apple1"}], None),
                      ("Bo", "Lin", [{"op": "has_item", "person": "Bo", "item": "Produce1"}], None)]


def test_posting_goes_on_the_board(monkeypatch):
    import contract_types
    import job_board

    posted = []
    monkeypatch.setattr(job_board, "known_kind", lambda world, kind: kind != "unicorn")
    monkeypatch.setattr(job_board, "helping_with", lambda world, who, kind: "")
    monkeypatch.setattr(job_board, "post", lambda world, poster, kind, **k: posted.append((poster, kind, k)) or (
        {"id": "deliver|Lin|fish|5", "poster": poster, "kind": kind, "reward": 4} if len(posted) == 1 else None))
    goal = contract_types.thing_goal("Lin", "fish")
    deal, said = contract_types.place(None, "Lin", "", goal, now=5.0, why="for supper")
    assert said == "Posted a request on the board: fish, paying 4" and deal["status"] == "open"
    assert posted == [("Lin", "fish", {"at": 5.0, "reason": "for supper", "reward": None, "contract": "deal", "sake": ""})]
    assert contract_types.place(None, "Lin", "", goal, now=6.0)[1] == "Your request for fish is already on the board"
    assert contract_types.place(None, "Lin", "", contract_types.thing_goal("Lin", "unicorn"), now=6.0)[1] == \
        "There is no such thing as unicorn here to ask for"


# ---------------------------------------------------------------------
# 规划：一笔翻译成一个规划动作
# ---------------------------------------------------------------------

def test_a_deal_plans_as_paying_and_the_goal_coming_true(packs, monkeypatch):
    import contract_types

    _rules(monkeypatch, market())
    buy = contract_types.deal_spec(None, "Lin", "Lin", "Bo", [{"op": "has_item", "person": "Lin", "item": "kind:apple"}])
    assert buy["requires"] == [{"op": "person_at", "person": "@c", "location": "Market"},
                               {"op": "money_gte", "person": "@c", "value": 6}]
    promised = {"op": "set_prop", "entity": "@c", "label": "Person", "prop": "promised_deal_Bo_kind_apple"}
    assert buy["effects"] == [{"op": "pay", "from": "@c", "to": "Bo", "amount": 6}, dict(promised, value=True)]
    # 东西到手在后面那步"等它办成"：用到它的步骤排在那步后面
    wait = buy["then"]
    assert wait["requires"] == [{"op": "prop_eq", "entity": "@c", "prop": promised["prop"], "value": True}]
    assert wait["effects"] == [dict(promised, value=False),
                               {"op": "achieve", "conditions": [{"op": "has_item", "person": "@c", "item": "kind:apple"}]}]
    assert wait["decode_as"] == {"action": "await_deal", "args": ["@c", "Bo", '[{"item":"kind:apple","op":"has_item","person":"Lin"}]']}
    assert contract_types.step_cost("await_deal", wait["decode_as"]["args"]) == contract_types.FREE_STEP
    assert buy["decode_as"]["args"] == ["@c", "Bo", '[{"item":"kind:apple","op":"has_item","person":"Lin"}]', "6"]
    assert contract_types.step_cost("deal", buy["decode_as"]["args"]) == 6.0 + contract_types.WAIT_COST
    sell = contract_types.deal_spec(None, "Lin", "Bo", "Lin", [{"op": "has_item", "person": "Bo", "item": "Produce1"}])
    assert sell["requires"][-1] == {"op": "has_item", "person": "@c", "item": "Produce1"}, "she hands it over herself"
    assert sell["effects"][0] == {"op": "pay", "from": "Bo", "to": "@c", "amount": 2}
    assert sell["deal"]["net"] == -2 and sell["deal"]["gives"] == "Produce1"
    assert "then" not in sell and sell["effects"][1]["op"] == "achieve", "she hands it over in that step"
    assert contract_types.deal_spec(None, "Lin", "Lin", "Lin", []) is None


def test_contract_actions_are_left_out_of_planning(packs):
    import content
    from compiler import Compiler, PlanningConfig, Snapshot

    comp = Compiler(Snapshot(), "Lin", PlanningConfig(), content.get_content())
    for name in ("buy", "sell", "buy_from", "deal"):
        assert comp._excluded(name), name


# ---------------------------------------------------------------------
# 委托板
# ---------------------------------------------------------------------

def test_the_planner_can_take_a_request_on_the_board():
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
    assert res.plan[-2:] == [("deal", ["Kai", "Reed", '[{"item":"kind:axe","op":"has_item","person":"Kai"}]', "8"]),
                             ("await_deal", ["Kai", "Reed", '[{"item":"kind:axe","op":"has_item","person":"Kai"}]'])], res.plan
    assert len(res.plan) == 4, "no selling the fish"
