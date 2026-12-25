"""约定在真的图上走一遍（agent/contract_types.py、agent/deals.py）：钱押出来、当场交货、东西归属、使用权。
碰 Neo4j：会清空开发库（都是测试场景）。"""

from __future__ import annotations

import pytest

pytest.importorskip("pyswip")


@pytest.fixture
def diner(neo4j_world):
    import content

    content.use_packs(["diner"])
    w = neo4j_world
    w.clear_all()
    w.run_query("""
        CREATE (d:Location {name: 'Diner'}), (sq:Location {name: 'Square'})
        CREATE (m:Person {name: 'Marta', work: 'diner owner', hp: 100})-[:LOCATED_AT]->(d)
        CREATE (o:Person {name: 'Oskar', hp: 100})-[:LOCATED_AT]->(d)
        CREATE (r:Person {name: 'Ren', hp: 100})-[:LOCATED_AT]->(d)
        CREATE (b:Person {name: 'Bea', hp: 100})-[:LOCATED_AT]->(sq)
        CREATE (c:Item {name: 'Counter', item_kind: 'diner_counter', shop: true, container: true})-[:LOCATED_AT]->(d)
        CREATE (m)-[:OWNS]->(c)
        CREATE (b1:Item {name: 'Bowl1', archetype: 'bowl_of_stew', item_kind: 'food', value: 1})
        CREATE (c)-[:CONTAINS]->(b1), (m)-[:OWNS]->(b1)
        CREATE (o)-[:HAS_ITEM]->(:Item {name: 'Cash1', item_kind: 'cash', archetype: 'cash', count: 9})
        CREATE (l:Item {name: 'Letter1', item_kind: 'letter'})
        CREATE (o)-[:HAS_ITEM]->(l), (o)-[:OWNS]->(l)
    """)
    import sales

    sales.offer(w, "Marta", "bowl_of_stew", at=0.0)
    return w


def _cash(world, who):
    import money

    return money.have(world, who)


def _owner(world, item):
    rows = world.run_query("MATCH (p:Person)-[:OWNS]->(:Item {name: $i}) RETURN p.name AS p", i=item) or []
    return [r["p"] for r in rows]


def test_buying_the_bowl_on_the_counter_is_done_on_the_spot(diner):
    import contract_types

    deal, said = contract_types.place(diner, "Oskar", "Marta",
                                      [{"op": "has_item", "person": "Oskar", "item": "Bowl1"}], now=10.0)
    assert deal is not None and deal["status"] == "done", said
    assert (_cash(diner, "Oskar"), _cash(diner, "Marta")) == (8, 1)
    assert _owner(diner, "Bowl1") == ["Oskar"], "bought: hers"
    assert contract_types.just_made("Oskar") == deal["id"]


def test_an_order_waits_with_the_money_held_until_the_owner_hands_it_over(diner):
    import contract_types
    import deals
    import todos

    diner.run_query("MATCH (:Item {name: 'Counter'})-[r:CONTAINS]->(:Item {name: 'Bowl1'}) DELETE r")  # 柜台空了
    deal, said = contract_types.place(diner, "Oskar", "Marta", contract_types.thing_goal("Oskar", "bowl_of_stew"),
                                      now=10.0)
    assert deal is not None and deal["status"] == "open", said
    assert deal["deadline"] == 35.0, "the diner's patience"
    assert (_cash(diner, "Oskar"), _cash(diner, "Marta")) == (5, 0), "4 held"
    assert sorted(bool(t.get("waiting")) for t in todos.load(diner, "Marta")) == [False, True], "get it ready, then hand it over"
    assert [bool(t.get("waiting")) for t in todos.load(diner, "Oskar")] == [True], "come for it, once it's ready"
    diner.run_query("""MATCH (m:Person {name: 'Marta'}), (o:Person {name: 'Oskar'})
                       CREATE (m)-[:OWNS]->(:Item {name: 'Bowl2', archetype: 'bowl_of_stew', item_kind: 'food'})<-[:HAS_ITEM]-(o)""")
    deals.check(diner, "Marta", now=20.0)
    assert deals.load(diner, deal["id"])["status"] == "done"
    assert (_cash(diner, "Oskar"), _cash(diner, "Marta")) == (5, 4)
    assert _owner(diner, "Bowl2") == ["Oskar"]
    assert todos.load(diner, "Marta") == [] and todos.load(diner, "Oskar") == [], "met elsewhere: nobody needs to come"


def test_the_customer_comes_back_for_it_once_it_is_ready(diner):
    """点完就走开了：做好了他的待办才轮到，回到店里当场交到手上，钱也付了。"""
    import contract_types
    import deals
    import todos

    def goes(who, where):
        diner.run_query("MATCH (:Person {name: $w})-[r:LOCATED_AT]->() DELETE r", w=who)
        diner.run_query("MATCH (p:Person {name: $w}), (l:Location {name: $l}) CREATE (p)-[:LOCATED_AT]->(l)", w=who, l=where)

    diner.run_query("MATCH (:Item {name: 'Counter'})-[r:CONTAINS]->(:Item {name: 'Bowl1'}) DELETE r")
    deal, _ = contract_types.place(diner, "Oskar", "Marta", contract_types.thing_goal("Oskar", "bowl_of_stew"), now=10.0)
    goes("Oskar", "Square")
    deals.check(diner, "Oskar", now=12.0)
    assert todos.load(diner, "Oskar")[0].get("waiting")
    diner.run_query("""MATCH (m:Person {name: 'Marta'})
                       CREATE (m)-[:OWNS]->(:Item {name: 'Bowl2', archetype: 'bowl_of_stew', item_kind: 'food'})<-[:HAS_ITEM]-(m)""")
    deals.check(diner, "Marta", now=20.0)
    [come] = todos.load(diner, "Oskar")
    assert not come.get("waiting") and come["goal"]["conditions"] == [
        {"op": "person_at", "person": "Oskar", "location": "Diner"}]
    assert (_cash(diner, "Oskar"), _cash(diner, "Marta")) == (5, 0)
    goes("Oskar", "Diner")
    notes = deals.check(diner, "Oskar", now=25.0)
    assert any("Marta did what they promised" in n and "in return Oskar pays Marta 4 cash" in n for n in notes), notes
    assert deals.load(diner, deal["id"])["status"] == "done"
    assert (_cash(diner, "Oskar"), _cash(diner, "Marta")) == (5, 4) and _owner(diner, "Bowl2") == ["Oskar"]
    assert todos.load(diner, "Marta") == [] and todos.load(diner, "Oskar") == []
    assert deals.how_got(diner, "Oskar", "Bowl2") == (
        "it is what you agreed with Marta (Oskar pays Marta 4 cash; Marta will see that Oskar has 1 bowl of stew). "
        "Everyone has done their part: that deal is finished.")


def test_called_off_the_held_money_goes_back(diner):
    import contract_types
    import deals

    diner.run_query("MATCH (:Item {name: 'Counter'})-[r:CONTAINS]->(:Item {name: 'Bowl1'}) DELETE r")
    deal, _ = contract_types.place(diner, "Oskar", "Marta", contract_types.thing_goal("Oskar", "bowl_of_stew"), now=10.0)
    assert _cash(diner, "Oskar") == 5
    deals.call_off(diner, deal["id"], "Oskar", "Oskar got tired of waiting")
    assert _cash(diner, "Oskar") == 9 and deals.load(diner, deal["id"])["status"] == "off"


def test_nobody_but_the_owner_can_lend_it_and_one_deal_never_takes_back_anothers_right(diner):
    import contract_types
    import deals

    diner.run_query("MATCH (o:Person {name: 'Oskar'}) CREATE (o)-[:OWNS]->(:Item {name: 'Key1', item_kind: 'key'})")
    diner.run_query("MATCH (r:Person {name: 'Ren'}), (k:Item {name: 'Key1'}) CREATE (r)-[:HAS_ITEM]->(k)")  # 借给 Ren 拿着
    # Ren 拿着却不是他的：他借不出去，也卖不掉
    lent, _ = deals.make(diner, ["Ren", "Bea"], [deals.term("lend", "Ren", "Bea", item="Key1"),
                                                 deals.term("do", "Bea", "Ren", do={"do": "wait", "what": ""})], now=1.0)
    assert lent is None or not deals.may_use(diner, "Bea", "Key1")
    assert contract_types.place(diner, "Marta", "Ren", [{"op": "has_item", "person": "Marta", "item": "Key1"}],
                                now=1.0, price=1)[0] is None or not deals.may_use(diner, "Marta", "Key1")
    # 主人给的两笔：一笔了结只收回它自己那一条
    goal = [{"op": "has_item", "person": "Bea", "item": "Letter1"}]
    d1, _ = contract_types.place(diner, "Oskar", "Ren", goal, now=2.0, price=1)
    d2, _ = contract_types.place(diner, "Oskar", "Ren", goal, now=3.0, price=1)
    assert d1 and d2
    deals.call_off(diner, d2["id"], "Oskar", "changed my mind")
    assert deals.may_use(diner, "Ren", "Letter1"), "the first deal's right is still there"
