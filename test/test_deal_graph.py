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
    assert _owner(diner, "Bowl2") == ["Oskar"], "his the moment it's made, in her keeping"
    goes("Oskar", "Diner")
    notes = deals.check(diner, "Oskar", now=25.0)
    assert any("Marta did what they promised" in n and "in return Oskar pays Marta 4 cash" in n for n in notes), notes
    assert deals.load(diner, deal["id"])["status"] == "done"
    assert (_cash(diner, "Oskar"), _cash(diner, "Marta")) == (5, 4) and _owner(diner, "Bowl2") == ["Oskar"]
    assert todos.load(diner, "Marta") == [] and todos.load(diner, "Oskar") == []
    assert deals.how_got(diner, "Oskar", "Bowl2") == (
        "it is what you agreed with Marta (Oskar pays Marta 4 cash; Marta will see that Oskar has 1 bowl of stew). "
        "Everyone has done their part: that deal is finished.")


def _cooks(world, bowl, who="Marta"):
    import deals

    world.run_query("MATCH (m:Person {name: $w}) CREATE (m)-[:HAS_ITEM]->(:Item {name: $b, archetype: 'bowl_of_stew', "
                    "item_kind: 'food', satiety: 45, value: 1, portable: true})<-[:OWNS]-(m)", w=who, b=bowl)
    return deals.check(world, who, now=20.0)


def _orders(world, who, *, now=10.0, away=True):
    import contract_types

    world.run_query("MATCH (:Item {name: 'Counter'})-[r:CONTAINS]->(:Item {name: 'Bowl1'}) DELETE r")
    world.run_query("MATCH (p:Person {name: $w}) WHERE NOT (p)-[:HAS_ITEM]->(:Item {item_kind: 'cash'}) "
                    "CREATE (p)-[:HAS_ITEM]->(:Item {name: 'Cash' + $w, item_kind: 'cash', archetype: 'cash', count: 9})", w=who)
    deal, said = contract_types.place(world, who, "Marta", contract_types.thing_goal(who, "bowl_of_stew"), now=now)
    assert deal and deal["status"] == "open", said
    if away:
        world.run_query("MATCH (p:Person {name: $w})-[r:LOCATED_AT]->(), (l:Location {name: 'Square'}) DELETE r "
                        "CREATE (p)-[:LOCATED_AT]->(l)", w=who)
    return deal


def _holds(world, who):
    rows = world.run_query("MATCH (:Person {name: $w})-[:HAS_ITEM]->(i:Item {item_kind: 'food'}) RETURN i.name AS n ORDER BY n",
                           w=who) or []
    return [r["n"] for r in rows]


def test_what_she_keeps_for_one_customer_never_goes_to_another(diner):
    import contract_types
    import deals
    import ownership
    import survival

    d1 = _orders(diner, "Oskar")
    d2 = _orders(diner, "Ren", now=11.0, away=False)
    assert any("BowlA is Oskar's now; Marta keeps it" in n for n in _cooks(diner, "BowlA"))
    assert _owner(diner, "BowlA") == ["Oskar"] and _holds(diner, "Marta") == ["BowlA"]
    assert contract_types.hand_now(diner, deals.load(diner, d2["id"]), now=21.0) == [] and _holds(diner, "Ren") == []
    assert ownership.held_for_others(diner, "Marta") == "BowlA (Oskar's)"
    assert not next(k for k in survival._consumable_kinds(diner, "satiety", "Marta") if k["kind"] == "food")["held"]
    _cooks(diner, "BowlB")
    assert _owner(diner, "BowlB") == ["Ren"] and _owner(diner, "BowlA") == ["Oskar"]
    deals.check(diner, "Ren", now=22.0)
    assert _holds(diner, "Ren") == ["BowlB"] and deals.load(diner, d2["id"])["status"] == "done"
    assert deals.load(diner, d1["id"])["status"] == "open"


def test_two_orders_one_bowl_each_and_the_second_never_grows(diner):
    """跑出来的：Oskar 下单时 Marta 还欠 Ren 一碗，记成了"手上要有 2 碗"；Ren 取走以后没减回来，一天多没给他做。"""
    import deals
    import todos

    d1 = _orders(diner, "Ren")
    d2 = _orders(diner, "Oskar", now=11.0)

    def need():
        [t] = [t for t in todos.load(diner, "Marta") if t["for"] == "Oskar" and t["goal"]["conditions"][0]["person"] == "Marta"]
        return t["goal"]["conditions"][0]["count"]

    assert need() == 1
    _cooks(diner, "BowlA")
    assert _owner(diner, "BowlA") == ["Ren"] and need() == 2, "that one is spoken for: one more"
    diner.run_query("MATCH (p:Person {name: 'Ren'})-[r:LOCATED_AT]->(), (l:Location {name: 'Diner'}) DELETE r "
                    "CREATE (p)-[:LOCATED_AT]->(l)")
    deals.check(diner, "Ren", now=25.0)
    assert deals.load(diner, d1["id"])["status"] == "done" and need() == 1, "Ren's is gone: still just one"
    _cooks(diner, "BowlB")
    assert _owner(diner, "BowlB") == ["Oskar"] and deals.load(diner, d2["id"])["status"] == "open"


def test_what_is_someone_elses_is_not_planned_as_food_or_makings(diner):
    from goal_feasibility import assess_goal
    from item_chain import resolve_step_args

    _orders(diner, "Oskar")
    _cooks(diner, "BowlA")
    diner.run_query("MATCH (m:Person {name: 'Marta'}) SET m.satiety = 10")
    eat = {"goal": "Use item", "target_entity": "kind:food"}
    assert "BowlA" not in str(assess_goal(diner, "Marta", eat).plan), "that bowl is Oskar's"
    assert not any(n == "use_item" for n, _ in assess_goal(diner, "Marta", eat).plan or []), "and there is nothing else to eat"
    diner.run_query("MATCH (m:Person {name: 'Marta'}) CREATE (m)-[:HAS_ITEM]->(:Item {name: 'BowlZ', "
                    "archetype: 'bowl_of_stew', item_kind: 'food', satiety: 45, portable: true})<-[:OWNS]-(m)")
    assert assess_goal(diner, "Marta", eat).plan == [("use_item", ["Marta", "BowlZ"])], "her own"
    assert resolve_step_args(diner, "Marta", ["Marta", "kind:food"], "use_item") == ["Marta", "BowlZ"]
    diner.run_query("MATCH (i:Item {name: 'BowlZ'}) DETACH DELETE i")
    assert resolve_step_args(diner, "Marta", ["Marta", "kind:food"], "use_item") == ["Marta", "kind:food"], "never Oskar's"


def test_hungry_with_a_bowl_ready_he_goes_and_gets_it(diner):
    """跑出来的：Oskar 的菜早做好了，他饿到 0 还在原地"等那一单"。"""
    from goal_feasibility import assess_goal

    diner.run_query("MATCH (a:Location {name: 'Diner'}), (b:Location {name: 'Square'}) "
                    "CREATE (a)-[:ADJACENT_TO]->(b), (b)-[:ADJACENT_TO]->(a)")
    diner.run_query("MATCH (o:Person {name: 'Oskar'}), (l:Location) MERGE (o)-[:KNOWS]->(l) MERGE (o)-[:VISITED]->(l)")
    d = _orders(diner, "Oskar")
    eat = {"goal": "Use item", "target_entity": "kind:food"}
    first = [n for n, _ in assess_goal(diner, "Oskar", eat).plan or []]
    assert "move" not in first, "not ready yet: no use walking over"
    _cooks(diner, "BowlA")
    plan = assess_goal(diner, "Oskar", eat).plan
    assert [n for n, _ in plan] == ["move", "await_deal", "use_item"], plan
    assert plan[1][1] == ["Oskar", d["id"]]


def test_he_brings_each_their_own_whatever_they_got_meanwhile(diner):
    """跑出来的：Ren 替 Bo 打的水给了 Oskar（他也欠 Oskar 一份），Bo 等到脱水；Oskar 中间自己喝过一份，Ren 就得送两份。"""
    import deals
    import todos
    from goal_feasibility import assess_goal

    d1 = _orders(diner, "Oskar", away=False)
    d2 = _orders(diner, "Ren", now=11.0)
    _cooks(diner, "Mine", who="Oskar")  # 他自己弄了一碗，又吃了
    diner.run_query("MATCH (i:Item {name: 'Mine'}) DETACH DELETE i")
    diner.run_query("MATCH (o:Person {name: 'Oskar'})-[r:LOCATED_AT]->(), (l:Location {name: 'Square'}) DELETE r "
                    "CREATE (o)-[:LOCATED_AT]->(l)")
    _cooks(diner, "BowlA")
    _cooks(diner, "BowlB")
    whose = {i: _owner(diner, i)[0] for i in ("BowlA", "BowlB")}
    assert set(whose.values()) == {"Oskar", "Ren"}, whose
    mine = next(i for i, o in whose.items() if o == "Oskar")
    diner.run_query("MATCH (o:Person {name: 'Oskar'})-[r:LOCATED_AT]->(), (l:Location {name: 'Diner'}) DELETE r "
                    "CREATE (o)-[:LOCATED_AT]->(l)")
    [bring] = [t for t in todos.load(diner, "Marta") if t["for"] == "Oskar" and not t.get("prep")]
    assert bring["goal"]["conditions"] == [{"op": "has_item", "person": "Oskar", "item": mine}]
    assert assess_goal(diner, "Marta", bring["goal"]).plan == [("give", ["Marta", mine, "Oskar", "Diner"])]
    other = next(i for i in whose if i != mine)
    wrong = {"goal": "Achieve", "conditions": [{"op": "has_item", "person": "Oskar", "item": other}]}
    assert not any(n == "give" for n, _ in assess_goal(diner, "Marta", wrong).plan or []), "that one is Ren's"
    diner.run_query("MATCH (:Person)-[r:HAS_ITEM]->(i:Item {name: $i}), (o:Person {name: 'Oskar'}) DELETE r "
                    "CREATE (o)-[:HAS_ITEM]->(i)", i=mine)
    deals.check(diner, "Marta", now=30.0)
    assert deals.load(diner, d1["id"])["status"] == "done" and deals.load(diner, d2["id"])["status"] == "open"
    marked = diner.run_query("MATCH (i:Item) WHERE i.kept RETURN i.name AS n")
    assert [r["n"] for r in marked] == [other], "handed over: an ordinary bowl again"


def test_called_off_or_replaced_the_bowl_is_hers_again(diner):
    import deals

    d = _orders(diner, "Oskar")
    _cooks(diner, "BowlA")
    deals.call_off(diner, d["id"], "Oskar", "changed my mind")
    assert _owner(diner, "BowlA") == ["Marta"] and _cash(diner, "Oskar") == 9


def test_lost_while_in_her_keeping_she_makes_another(diner):
    import deals

    d = _orders(diner, "Oskar")
    _cooks(diner, "BowlA")
    diner.run_query("MATCH (i:Item {name: 'BowlA'}) DETACH DELETE i")
    deals.on_settled(diner, "Oskar", {"deal": d["id"], "term": 3}, "dropped")  # 不来取了：她送去
    _cooks(diner, "BowlB")
    assert _owner(diner, "BowlB") == ["Oskar"] and deals.load(diner, d["id"])["status"] == "open"


def test_a_players_order_is_the_players_too(diner):
    diner.run_query("MATCH (o:Person {name: 'Oskar'}) SET o.is_player = true")
    d = _orders(diner, "Oskar")
    assert not any(t.get("prep") for t in d["terms"]), "nobody tells a player to come"
    _cooks(diner, "BowlA")
    assert _owner(diner, "BowlA") == ["Oskar"] and _holds(diner, "Marta") == ["BowlA"]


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
