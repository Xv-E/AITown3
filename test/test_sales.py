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

BOWL = "[_{op: has_item, person: 'Oskar', item: 'Bowl1'}]"


def test_buying_off_the_counter_is_getting_that_bowl_for_its_price(packs):
    """买柜台上的一碗 = Marta 让"Oskar 手上有 Bowl1"成立，付它的价钱，在柜台那里成交。"""
    assert answers(diner("Bowl1"), "_{p: P, l: L}", f"once(deal_ok('Oskar', 'Marta', {BOWL}, P, L))") == \
        [{"p": 1, "l": "Diner"}]
    why = f"once(cannot_contract('Oskar', 'Marta', {BOWL}, W))"
    assert answers(diner("Bowl1", offered=False), "W", why) == ["Marta isn't selling Bowl1"]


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

    got = answers(diner("Bowl1"), "_{c: C, x: X, g: G}", "plan_contract('Oskar', C, X, G)")
    assert {"c": "Oskar", "x": "Marta",
            "g": [{"op": "has_item", "person": "Oskar", "item": "kind:bowl_of_stew"}]} in got
    assert answers(diner("Bowl1"), "X", "plan_contract('Marta', 'Marta', X, _)") == [], "not from herself"
    assert not [g for g in answers(diner("Bowl1", offered=False), "X", "plan_contract('Oskar', 'Oskar', X, _)")
                if g != "Marta"], "nobody else"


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
                         "deal", "craft_bowl_of_stew")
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
    goal = "[_{op: has_item, person: 'Lin', item: 'kind:bread'}]"
    assert answers(facts + selling("Mira", "bread") + rel("OWNS", "Mira", "Bread1"), "P",
                   f"once(deal_ok('Lin', 'Mira', {goal}, P, _))") == [10], "no price yet: its value"


def test_no_contract_type_pays_nobody():
    """钱只转手：没有「付给设施、没人收」的合约（以前的 facility / burn）。"""
    import money

    assert not hasattr(money, "spend")


# ---------------------------------------------------------------------
# 商人的货：能再弄到的才补；孤品卖掉就不再卖这个
# ---------------------------------------------------------------------

def _pedlar(*kinds):
    return node("Location", "Market") + person("Milo", trader=True, sells=list(kinds)) + rel("LOCATED_AT", "Milo", "Market")


def _wants(facts):
    return answers(facts, "T", "( want('Milo', W), get_dict(source, W, shop), get_dict(target, W, T) )")


def _new_sells(facts):
    return [e["value"] for e in answers(facts, "E", "after(rest('Milo'), E)") if e.get("prop") == "sells"]


def test_a_one_off_is_not_restocked_and_he_stops_selling_it():
    """跑出来的：Milo 把唯一的银钥匙卖给了 Nora，就一直悬赏把它买回来，全镇都在找。"""
    import content

    content.use_packs(["rpg", "mystery"])
    facts = _pedlar("silver_key", "fish") + selling("Milo", "silver_key")
    held = node("Item", "SilverKey", item_kind="silver_key", archetype="silver_key", value=12)
    assert _wants(facts) == ["kind:fish"], "fish can be caught again; there is only one key"
    assert _new_sells(facts + held + rel("HAS_ITEM", "Nora", "SilverKey")) == [["fish"]]
    assert _new_sells(facts + held + rel("HAS_ITEM", "Milo", "SilverKey")) == [], "still has it"
    assert _new_sells(_pedlar("silver_key")) == [], "never had one to sell yet"


def test_something_in_the_world_that_gives_it_makes_it_restockable():
    import content

    content.use_packs(["rpg", "mystery"])
    facts = _pedlar("moon_dust")
    assert _wants(facts) == []
    assert _wants(facts + node("Item", "Quarry", item_kind="quarry", gives=["moon_dust"])) == ["kind:moon_dust"]
