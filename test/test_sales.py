"""卖货委托（agent/sales.py）和 diner 柜台（店面容器）：

- 「在卖」就是卖家挂着这一类的卖货委托；卖光了撤下，撤下就是不卖了（content/base/rules/trade.pl）；
- 柜台是 Marta 的店面容器（shop: true），碗是她的、摆在里面卖：买（buy_from）钱给她，白拿就是偷；
- 规划器问规则在卖什么（plan_contract：跟挂着的人按类买），不替她计划去偷（theirs + plan_requires）。

不连 Neo4j：规则用事实，规划用快照。
"""

from __future__ import annotations

import pytest

pytest.importorskip("pyswip")

from test_social_rules import answers, node, person, rel  # noqa: E402


@pytest.fixture
def packs():
    import content

    return content.use_packs(["rpg", "diner"])


def selling(seller, kind):
    return node("Contract", f"sale|{seller}|{kind}|0", kind="sale", status="open", to=seller, item=kind)


def diner(*bowls, owned=True, offered=True, who_owns="Marta"):
    """Diner 里：Marta 的柜台（店面容器），里面几碗炖菜；Oskar 在场。"""
    facts = (node("Location", "Diner") + person("Marta") + person("Oskar")
             + rel("LOCATED_AT", "Marta", "Diner") + rel("LOCATED_AT", "Oskar", "Diner")
             + node("Item", "Counter", item_kind="diner_counter", container=True, shop=True)
             + rel("LOCATED_AT", "Counter", "Diner") + rel("OWNS", who_owns, "Counter"))
    for b in bowls:
        facts += node("Item", b, archetype="bowl_of_stew", item_kind="food", price=1) + rel("CONTAINS", "Counter", b)
        if owned:
            facts += rel("OWNS", "Marta", b)
    if offered:
        facts += selling("Marta", "bowl_of_stew")
    return facts


# ---------------------------------------------------------------------
# 挂、撤
# ---------------------------------------------------------------------

def test_what_sits_in_a_shop_is_offered_and_sold_out_is_withdrawn(packs):
    after = "after(rest('Marta'), E)"
    assert {"op": "offer", "seller": "Marta", "kind": "bowl_of_stew"} in answers(diner("Bowl1", offered=False), "E", after)
    assert not [e for e in answers(diner("Bowl1"), "E", after) if e.get("op") == "offer"], "already offered"
    gone = answers(diner(), "E", after)  # 柜台空了
    assert {"op": "withdraw_offer", "seller": "Marta", "kind": "bowl_of_stew", "why": "sold out"} in gone


def test_a_new_bowl_on_the_counter_is_the_owners(packs):
    got = answers(diner("Bowl1", owned=False), "E", "after(rest('Ren'), E)")
    assert {"op": "link", "a": "Marta", "a_label": "Person", "b": "Bowl1", "b_label": "Item", "rel": "OWNS"} in got


# ---------------------------------------------------------------------
# 买、偷
# ---------------------------------------------------------------------

def test_buying_off_the_counter_pays_the_owner_and_takes_it_out(packs):
    (deal,) = answers(diner("Bowl1"), "D", "once(contract(buy, 'Oskar', _{item: 'Bowl1', box: 'Counter'}, D))")
    pay, give = deal["terms"]
    assert (pay["by"], pay["for"], pay["cash"]) == ("Oskar", "Marta", 1)
    assert give["ops"] == [
        {"op": "unlink", "a": "Counter", "a_label": "Item", "b": "Bowl1", "b_label": "Item", "rel": "CONTAINS"},
        {"op": "link", "a": "Oskar", "a_label": "Person", "b": "Bowl1", "b_label": "Item", "rel": "HAS_ITEM"}]
    why = "once(cannot_contract(buy, 'Oskar', _{item: 'Bowl1', seller: 'Marta'}, W))"
    assert answers(diner("Bowl1", offered=False), "W", why) == ["Marta isn't selling Bowl1"]


def test_bought_it_is_hers(packs):
    facts = diner() + node("Item", "Bowl1", archetype="bowl_of_stew", price=1) \
        + rel("HAS_ITEM", "Oskar", "Bowl1") + rel("OWNS", "Marta", "Bowl1")
    got = answers(facts, "E", "after(buy_from('Oskar', 'Bowl1', 'Counter', 'Diner'), E)")
    assert {"op": "unlink", "a": "Marta", "a_label": "Person", "b": "Bowl1", "b_label": "Item", "rel": "OWNS"} in got
    assert {"op": "link", "a": "Oskar", "a_label": "Person", "b": "Bowl1", "b_label": "Item", "rel": "OWNS"} in got


def test_taking_a_bowl_without_paying_is_stealing_but_not_for_marta(packs):
    took = "after(take_out('Oskar', 'Bowl1', 'Counter', 'Diner'), E)"
    from prolog_engine import fact

    facts = diner("Bowl1") + rel("HAS_ITEM", "Oskar", "Bowl1") + [fact("g_sees", "Marta", "Oskar")]  # 她看见了
    got = answers(facts, "E", took)
    assert any(e.get("op") == "interact" and e["a"] == "Marta" and e["b"] == "Oskar" and e["kind"] == "theft"
               for e in got), "she saw it: it goes in her dossier on Oskar"
    assert any(e.get("op") == "note" and "you stole from Marta; seen by Marta" == e["text"] for e in got)
    assert answers(facts, "F", "forecast(take_out('Oskar', 'Bowl1', 'Counter', 'Diner'), F)")[0] == \
        "taking it is stealing"
    mine = answers(diner("Bowl1") + rel("HAS_ITEM", "Marta", "Bowl1"), "E",
                   "after(take_out('Marta', 'Bowl1', 'Counter', 'Diner'), E)")
    assert not any(e.get("op") == "note" and "stole" in str(e.get("text")) for e in mine)


# ---------------------------------------------------------------------
# 规划：在卖的、别人的
# ---------------------------------------------------------------------

def _snap():
    from compiler import Snapshot

    s = Snapshot()
    s.objects.update(Diner=("Location", {}), Marta=("Person", {"hp": 10}), Oskar=("Person", {"hp": 10}),
                     Counter=("Item", {"shop": True, "container": True}), Bowl1=("Item", {"archetype": "bowl_of_stew"}),
                     Bowl2=("Item", {"item_kind": "food"}), Spoon=("Item", {}))
    s.edges["CONTAINS"] = {("Counter", "Bowl1"), ("Counter", "Bowl2")}
    s.edges["OWNS"] = {("Marta", "Counter"), ("Marta", "Bowl1"), ("Marta", "Spoon")}
    return s


def test_the_planner_buys_off_the_counter_by_kind(packs):
    """规划问规则：跟挂着卖炖菜的 Marta 按类买（到柜台那里、付 1、手上多一碗）；她不卖食物这一大类。"""
    import contract_types

    got = answers(diner("Bowl1"), "_{type: T, args: A, deal: D}",
                  "plan_contract(T, 'Oskar', A), once(contract_would_be(T, 'Oskar', A, D))")
    (spec,) = [contract_types.deal_spec(g["type"], g["args"], g["deal"], "Oskar", {"bowl_of_stew": {}}) for g in got]
    assert spec["requires"][0] == {"op": "person_at", "person": "@c", "location": "Diner"}
    assert spec["effects"] == [{"op": "pay", "from": "@c", "to": "Marta", "amount": 1},
                               {"op": "spawn_item", "held_by": "@c", "archetype": "bowl_of_stew"}]
    assert answers(diner("Bowl1"), "A", "plan_contract(buy, 'Marta', A)") == [], "not from herself"
    assert answers(diner("Bowl1", offered=False), "A", "plan_contract(buy, 'Oskar', A)") == [], "not on sale"


def test_whats_someone_elses_is_marked_theirs_for_the_planner():
    from compiler import mark_theirs

    snap = _snap()
    s = mark_theirs(snap, "Oskar")
    assert s.objects["Bowl1"][1]["theirs"] is True and s.objects["Spoon"][1]["theirs"] is True
    assert "theirs" not in s.objects["Bowl2"][1], "nobody's"
    assert "theirs" not in snap.objects["Bowl1"][1], "the snapshot passed in is left alone"
    assert "theirs" not in mark_theirs(snap, "Marta").objects["Bowl1"][1], "her own"
    snap.objects["Marta"] = ("Person", {"hp": 0})
    assert "theirs" not in mark_theirs(snap, "Oskar").objects["Bowl1"][1], "a dead woman's things are not stealing"


def test_taking_actions_plan_only_what_is_not_someone_elses(packs):
    import content

    acts = content.get_content().actions
    for name in ("take_out", "pick_up", "loot"):
        assert acts[name]["plan_requires"] == [{"op": "prop_neq", "entity": "@i", "prop": "theirs", "value": True}]
    assert content.validate_action_spec(acts["buy_from"]) is None


def test_a_pot_on_the_counter_puts_four_bowls_in_it_and_the_owner_can_serve_one():
    """计划里锅用在柜台上 = 柜台里多 4 碗（spawn in）；店主自己的柜台，拿出来不算偷。"""
    pytest.importorskip("unified_planning")
    from test_diner_world import COUNTER, _plan_without, _town

    snap = _town({"Marta": "Diner"}, owns=(("Marta", "Counter"),), Counter=COUNTER,
                 Pot=("stew_pot", "Marta", {}))
    plan = _plan_without(snap, "Marta", [{"op": "has_item", "person": "@self", "item": "kind:food"}],
                         "order_bowl_of_stew", "craft_bowl_of_stew")
    assert [a for a, _ in plan] == ["use_on", "take_out"], plan


# ---------------------------------------------------------------------
# 柜台快空了：告警
# ---------------------------------------------------------------------

class Counted:
    def __init__(self, n):
        self.n = n

    def run_query(self, q, **k):
        if "CONTAINS" in q and "count(i)" in q:
            assert k == {"n": "Counter", "k": "bowl_of_stew"}
            return [{"c": self.n}]
        return []


def test_the_counter_alert_fires_below_two_bowls_and_wants_more_in_it():
    from item_scripts import _when_true, wanted_change

    when = {"contains_lt": ["bowl_of_stew", 2]}
    assert _when_true(Counted(1), "Counter", when) and not _when_true(Counted(2), "Counter", when)
    assert wanted_change(when) == {"prop": "contents", "dir": "up"}


# ---------------------------------------------------------------------
# 摊子：也是店面容器（base 的 shop_stall），一箱货 = 摊子上多三个面包
# ---------------------------------------------------------------------

def test_a_stall_is_a_shop_and_a_crate_puts_three_loaves_on_it(packs):
    import content

    stall = content.apply_archetype({"archetype": "shop_stall"})
    assert stall["container"] and stall["shop"] and "stock" not in stall.get("script", {}).get("initial_state", {})
    crate = content.apply_archetype({"archetype": "crate"})["effects_on"][0]
    assert crate["ops"] == [{"op": "spawn_item", "archetype": "bread", "in": "@target"}] * 3
    facts = (node("Location", "Market") + person("Mira") + person("Lin")
             + rel("LOCATED_AT", "Mira", "Market") + rel("LOCATED_AT", "Lin", "Market")
             + node("Item", "Stall", item_kind="stall", container=True, shop=True)
             + rel("LOCATED_AT", "Stall", "Market") + rel("OWNS", "Mira", "Stall")
             + node("Item", "Bread1", archetype="bread", item_kind="food", value=10) + rel("CONTAINS", "Stall", "Bread1"))
    got = answers(facts, "E", "after(rest('Mira'), E)")
    assert {"op": "offer", "seller": "Mira", "kind": "bread"} in got
    assert {"op": "link", "a": "Mira", "a_label": "Person", "b": "Bread1", "b_label": "Item", "rel": "OWNS"} in got
    (deal,) = answers(facts + selling("Mira", "bread") + rel("OWNS", "Mira", "Bread1"), "D",
                      "once(contract(buy, 'Lin', _{item: 'Bread1', box: 'Stall'}, D))")
    assert [(t["kind"], t["by"], t["for"], t.get("cash")) for t in deal["terms"]] == \
        [("pay", "Lin", "Mira", 10), ("give", "Mira", "Lin", None)], "no price yet: its value"


def test_no_contract_type_pays_nobody():
    """钱只转手：没有「付给设施、没人收」的合约（以前的 facility / burn）。"""
    import money

    assert not hasattr(money, "spend")
