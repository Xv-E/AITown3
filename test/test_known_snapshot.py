"""按范围读规划快照（knowledge.load_known_snapshot）：过滤以后跟读整个世界再过滤一模一样。
随机建几个世界（人、箱子里的箱子、别人的箱子、门、钱、过时的信念），每个人比一遍。碰 Neo4j：会清空测试库。"""

from __future__ import annotations

import random

import pytest


SEEDS = range(int(__import__("os").environ.get("AITOWN3_SNAPSHOT_SEEDS", "2")))  # 改了按范围读的代码，调大多跑几个
VIEWERS = 3  # 人多的世界里只拿这几个人的眼睛比


def _build(world, seed, crowd=6):
    rnd = random.Random(seed)
    world.clear_all()
    places = [f"P{i}" for i in range(14)]
    people = [f"N{i}" for i in range(crowd)]
    q = []
    for p in places:
        q.append(f"CREATE (:Location {{name: '{p}', quiet: {rnd.random() < 0.5}}})")
    world.run_query(" ".join(q))
    for i, p in enumerate(places[1:], 1):
        world.run_query("MATCH (a:Location {name: $a}), (b:Location {name: $b}) "
                        "CREATE (a)-[:ADJACENT_TO]->(b), (b)-[:ADJACENT_TO]->(a)", a=places[rnd.randrange(i)], b=p)
    for n in people:
        world.run_query("MATCH (l:Location {name: $l}) CREATE (:Person {name: $n, hp: 100})-[:LOCATED_AT]->(l)",
                        n=n, l=rnd.choice(places))
    items = []
    for i in range(40):
        name = f"I{i}"
        kind = rnd.choice(["log", "stone", "chest", "cash", "tree", "door"])
        portable = kind in ("log", "stone", "cash")
        props = {"name": name, "item_kind": kind, "portable": portable, "value": 1}
        if kind == "cash":
            props["count"] = rnd.randint(1, 5)
        if kind == "door":
            props["connects_to"] = rnd.choice(places)
        if kind == "chest" and rnd.random() < 0.3:
            props["shop"] = True
        where = rnd.random()
        if where < 0.25 and portable:
            world.run_query("MATCH (p:Person {name: $p}) CREATE (p)-[:HAS_ITEM]->(:Item $props)",
                            p=rnd.choice(people), props=props)
        elif where < 0.45 and items:
            world.run_query("MATCH (b:Item {name: $b}) CREATE (b)-[:CONTAINS]->(:Item $props)",
                            b=rnd.choice(items), props=props)
        else:
            world.run_query("MATCH (l:Location {name: $l}) CREATE (:Item $props)-[:LOCATED_AT]->(l)",
                            l=rnd.choice(places), props=props)
        items.append(name)
        if rnd.random() < 0.3:
            world.run_query("MATCH (o:Person {name: $o}), (i:Item {name: $i}) CREATE (o)-[:OWNS]->(i)",
                            o=rnd.choice(people), i=name)
    for n in people:  # 知道的地方、信念（有的过时：东西其实在别处）、门锁的信念
        for p in rnd.sample(places, rnd.randint(1, 6)):
            world.run_query("MATCH (a:Person {name: $n}), (l:Location {name: $l}) CREATE (a)-[:KNOWS {seen: true}]->(l)",
                            n=n, l=p)
        for i in rnd.sample(items, rnd.randint(0, 12)):
            if rnd.random() < 0.5:
                world.run_query("MATCH (a:Person {name: $n}), (x:Item {name: $i}) "
                                "CREATE (a)-[:KNOWS {loc: $l, t: 1.0, locked: $locked}]->(x)",
                                n=n, i=i, l=rnd.choice(places), locked=rnd.random() < 0.5)
            else:
                world.run_query("MATCH (a:Person {name: $n}), (x:Item {name: $i}) CREATE (a)-[:KNOWS {holder: $h, t: 1.0}]->(x)",
                                n=n, i=i, h=rnd.choice(people))
    return people


def _same(a, b):
    assert a.objects == b.objects
    assert a.location == b.location
    assert a.holder == b.holder
    assert a.edges == b.edges


@pytest.mark.parametrize("seed, crowd", [(s, 6) for s in SEEDS] + [(0, 40)])
def test_reading_only_what_she_knows_plans_the_same_as_reading_the_world(neo4j_world, seed, crowd):
    # crowd = 40：人多、箱子套得深（深到五六层的都有）
    import money
    from compiler import load_snapshot
    from knowledge import filter_snapshot, load_knowledge, load_known_snapshot

    people = _build(neo4j_world, seed, crowd)
    for me in people[:VIEWERS]:
        k = load_knowledge(neo4j_world, me, _seed_missing=False)
        full = filter_snapshot(money.with_cash_counts(load_snapshot(neo4j_world)), me, k)
        part = filter_snapshot(money.with_cash_counts(load_known_snapshot(neo4j_world, me, k)), me, k)
        _same(full, part)


def test_names_are_indexed(neo4j_world):
    rows = neo4j_world.run_query("SHOW INDEXES YIELD labelsOrTypes, properties RETURN labelsOrTypes AS l, properties AS p")
    have = {(r["l"][0], tuple(r["p"])) for r in rows if r["l"]}
    for label in ("Person", "Item", "Location", "Fact"):
        assert (label, ("name",)) in have


@pytest.mark.parametrize("seed, crowd", [(s, 6) for s in SEEDS] + [(0, 40)])
def test_the_item_chain_view_by_range_is_the_same_too(neo4j_world, seed, crowd):
    import item_chain
    from knowledge import filter_view, load_knowledge

    people = _build(neo4j_world, seed, crowd)
    for me in people[:VIEWERS]:
        k = load_knowledge(neo4j_world, me, _seed_missing=False)
        full = filter_view(item_chain._load_true_view(neo4j_world), me, k)
        part = item_chain.load_world_view(neo4j_world, viewer=me)
        assert full.adjacency == part.adjacency
        assert full.items == part.items
        assert full.person_loc.get(me) == part.person_loc.get(me)
        for x in people + list(full.items):  # 问到谁 / 什么在哪：一样（别人按需单查）
            assert full.location_of(x) == part.location_of(x)
    assert item_chain.describe_recipes(item_chain.load_recipe_view(neo4j_world)) == \
        item_chain.describe_recipes(item_chain._load_true_view(neo4j_world))


def _market(world, seed, people):
    """在 _build 的世界上加买卖：有人挂卖货委托（按类）、有人是商人，东西有价钱。"""
    import sales

    rnd = random.Random(seed + 1000)
    for r in world.run_query("MATCH (i:Item) RETURN i.name AS n") or []:
        if rnd.random() < 0.7:
            world.run_query("MATCH (i:Item {name: $n}) SET i.price = $p", n=r["n"], p=rnd.randint(1, 6))
    for n in people:
        x = rnd.random()
        if x < 0.6:
            for kind in ["log"] + rnd.sample(["stone", "chest", "tree"], rnd.randint(0, 2)):
                sales.offer(world, n, kind)
            # 卖家手上有货（不然一笔也成不了）
            world.run_query("MATCH (p:Person {name: $n}) CREATE (p)-[:HAS_ITEM]->(:Item $props)",
                            n=n, props={"name": f"G{n}", "item_kind": "log", "portable": True, "value": 1, "price": 3})
        elif x < 0.8:
            world.run_query("MATCH (p:Person {name: $n}) SET p.trader = true", n=n)
    for n in people:  # 每个人都认识一个卖家 / 商人在的地方
        world.run_query("MATCH (a:Person {name: $n}), (o:Person)-[:LOCATED_AT]->(l:Location) "
                        "WHERE o <> a AND (o.trader OR exists { (o)-[:HAS_ITEM]->(:Item {price: 3}) }) "
                        "WITH a, l ORDER BY l.name LIMIT 1 MERGE (a)-[:KNOWS {seen: true}]->(l)", n=n)


def _usable(specs, snap, me):
    """规划用得上的那几笔：成交地点她知道（不知道的地方 person_at 成立不了，规划器排不进），
    另一方在她知道的地方（读整个世界时，远处不知在哪的商人也会"来她这儿收东西"——那是看穿了全图）。"""
    places = {n for n, (lab, _) in snap.objects.items() if lab == "Location"}
    near = {n for n, (lab, _) in snap.objects.items() if lab == "Person" and snap.location.get(n) in places}

    def far(d):
        other = d.get("contractor") if d.get("client") == me else d.get("client")
        return (d.get("at") and d["at"] not in places) or other not in near

    far = {s["name"] for s in specs if s.get("deal") and far(s["deal"])}
    return sorted(
        (s["name"], repr(s.get("deal")), repr(s.get("requires")), repr(s.get("effects")))
        for s in specs if s["name"] not in far and s["name"].removeprefix("await--") not in far)


@pytest.mark.parametrize("seed, crowd", [(s, 6) for s in SEEDS] + [(0, 40)])
def test_rules_asked_by_range_offer_the_same_deals(neo4j_world, seed, crowd):
    # 规划时问规则（能做哪几笔交易）只看她这一片（rulebook.scoped + knowledge.rule_scope）：
    # 用得上的那几笔和问整个世界时一样
    import contract_types
    import money
    import rulebook
    from knowledge import filter_snapshot, load_knowledge, load_known_snapshot, rule_scope

    people = _build(neo4j_world, seed, crowd)
    _market(neo4j_world, seed, people)
    seen = 0
    for me in people[:VIEWERS]:
        k = load_knowledge(neo4j_world, me, _seed_missing=False)
        raw = load_known_snapshot(neo4j_world, me, k)
        snap = filter_snapshot(money.with_cash_counts(raw), me, k)
        full, _ = contract_types.planning_actions(neo4j_world, me, [])
        with rulebook.scoped(rule_scope(neo4j_world, raw)):
            part, _ = contract_types.planning_actions(neo4j_world, me, [])
        assert _usable(full, snap, me) == _usable(part, snap, me), me
        seen += len(_usable(full, snap, me))
    assert seen  # 真比到了交易（不是两边都空）


@pytest.mark.parametrize("seed", list(SEEDS))
def test_the_true_area_covering_everything_is_the_whole_world(neo4j_world, seed):
    # 线索（goal_planner._leads）读她附近的真实情况（knowledge.load_area_snapshot）：范围盖住全图时跟整个读一样
    from compiler import load_snapshot
    from knowledge import area_places, load_area_snapshot

    people = _build(neo4j_world, seed, 6)
    places = area_places(neo4j_world, people[0], 100)
    assert len(places) == 14
    _same(load_snapshot(neo4j_world), load_area_snapshot(neo4j_world, people[0], places))
    near = area_places(neo4j_world, people[0], 1)
    assert 1 < len(near) < 14
