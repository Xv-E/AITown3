"""一个人知道的一切都是 (:Person)-[:KNOWS]->(x)（agent/knowledge.py）：地点、物品信念、事实和传言。
在真的图上走一遍：事实的读写、建世界、旧存档迁移、规则只读指向 Fact 的那些。
碰 Neo4j：会清空测试库。"""

from __future__ import annotations

import pytest


@pytest.fixture
def town(neo4j_world):
    w = neo4j_world
    w.clear_all()
    w.run_query("""
        CREATE (sq:Location {name: 'Square'}), (mill:Location {name: 'Mill'})
        CREATE (sq)-[:ADJACENT_TO]->(mill)
        CREATE (a:Person {name: 'Ada', hp: 100})-[:LOCATED_AT]->(sq)
        CREATE (b:Person {name: 'Bo', hp: 100})-[:LOCATED_AT]->(sq)
        CREATE (:Item {name: 'Sack1', item_kind: 'sack', portable: true})-[:LOCATED_AT]->(mill)
    """)
    return w


def _rels(world, who):
    rows = world.run_query(
        "MATCH (:Person {name: $n})-[r]->(x) WHERE NOT type(r) IN ['LOCATED_AT', 'HAS_ITEM', 'EXPECTS', 'LAST_SAW'] "
        "RETURN type(r) AS t, labels(x)[0] AS l, x.name AS x ORDER BY t, l, x", n=who,
    ) or []
    return [(r["t"], r["l"], r["x"]) for r in rows]


def test_facts_and_rumors_are_known_the_same_way(town):
    from knowledge import add_fact, facts_of, knowers, knows_fact, learn_facts

    add_fact(town, "MillFire", "The mill burned down years ago.", secret_level=2, known_by=["Ada"])
    add_fact(town, "MillGhost", "A ghost walks the mill at night.", rumor=True, about="MillFire", known_by=["Ada"])
    assert [(f["name"], f["kind"], f["secret_level"]) for f in facts_of(town, "Ada")] == \
        [("MillFire", "fact", 2), ("MillGhost", "rumor", 0)]
    assert [f["name"] for f in facts_of(town, "Ada", kind="rumor")] == ["MillGhost"]
    assert town.run_query("MATCH (:Fact {name: 'MillGhost'})-[:ABOUT_FACT]->(f:Fact) RETURN f.name AS n") == \
        [{"n": "MillFire"}]

    assert not knows_fact(town, "Bo", "MillGhost")
    assert learn_facts(town, "Bo", ["MillGhost", "NoSuchFact"], source="told:Ada") == ["MillGhost"]
    assert learn_facts(town, "Bo", ["MillGhost"]) == [], "already known: nothing new"
    assert knows_fact(town, "Bo", "MillGhost")
    assert [k["person"] for k in knowers(town, "MillGhost", besides="Bo")] == ["Ada"]
    assert _rels(town, "Bo") == [("KNOWS", "Fact", "MillGhost")], "one relation, no Rumor label"


def test_places_items_and_facts_all_hang_off_knows(town):
    from knowledge import add_fact, learn_facts, load_knowledge, observe

    add_fact(town, "MillFire", "The mill burned down years ago.")
    observe(town, "Ada", "Mill", places=True)
    learn_facts(town, "Ada", ["MillFire"])
    assert _rels(town, "Ada") == [
        ("KNOWS", "Fact", "MillFire"), ("KNOWS", "Item", "Sack1"),
        ("KNOWS", "Location", "Mill"), ("KNOWS", "Location", "Square"),
    ]
    k = load_knowledge(town, "Ada", _seed_missing=False)
    assert k.places == {"Mill", "Square"} and k.items == {"Sack1": ("Mill", None)}, "facts are not places or items"


def test_an_old_world_is_migrated_once(town):
    from knowledge import facts_of, load_knowledge, migrate

    town.run_query("""
        MATCH (a:Person {name: 'Ada'}), (sq:Location {name: 'Square'}), (s:Item {name: 'Sack1'})
        CREATE (a)-[:KNOWS_PLACE {seen: true}]->(sq)
        CREATE (a)-[:SAW {loc: 'Mill', holder: '', t: 3.0, source: 'seen'}]->(s)
        CREATE (f:Fact {name: 'MillFire', text: 'The mill burned.'}), (a)-[:KNOWS_FACT]->(f)
        CREATE (r:Rumor {name: 'MillGhost', text: 'A ghost.'})-[:ABOUT_FACT]->(f), (a)-[:BELIEVES]->(r)
    """)
    got = migrate(town)
    assert got == {"rumors": 1, "KNOWS_PLACE": 1, "SAW": 1, "KNOWS_FACT": 1, "BELIEVES": 1}
    assert _rels(town, "Ada") == [
        ("KNOWS", "Fact", "MillFire"), ("KNOWS", "Fact", "MillGhost"),
        ("KNOWS", "Item", "Sack1"), ("KNOWS", "Location", "Square"),
    ]
    assert not town.run_query("MATCH (r:Rumor) RETURN r")
    k = load_knowledge(town, "Ada", _seed_missing=False)
    assert k.items == {"Sack1": ("Mill", None)} and k.times["Sack1"] == 3.0, "the belief keeps its properties"
    assert [(f["name"], f["kind"]) for f in facts_of(town, "Ada")] == [("MillFire", "fact"), ("MillGhost", "rumor")]
    assert set(migrate(town).values()) == {0}, "nothing old left: a second run changes nothing"


def test_rules_read_only_the_facts_someone_knows(town):
    pytest.importorskip("pyswip")
    from knowledge import add_fact, observe
    from rulebook import ask

    add_fact(town, "MillFire", "The mill burned.", known_by=["Ada"])
    observe(town, "Ada", "Mill", places=True)  # 地点、物品信念也是 KNOWS，但规则只读 -> Fact 的
    assert ask(town, "F", "rel('KNOWS', 'Ada', F)") == ["MillFire"]


def test_a_built_world_writes_facts_and_rumors_as_knows(neo4j_world):
    from director import build_from_blueprint, load_world
    from director.blueprint import RumorSpec
    from knowledge import facts_of

    bp = load_world("diner")
    fact = next((f for f in bp.facts if f.known_by), None)
    if fact is None:
        pytest.skip("nobody in the diner world knows a fact")
    who = fact.known_by[0]
    bp.rumors = [RumorSpec(name="DinerGhost", text="The diner is haunted.", about=fact.name, believed_by=[who])]
    build_from_blueprint(neo4j_world, bp)
    got = {f["name"]: f["kind"] for f in facts_of(neo4j_world, who)}
    assert got[fact.name] == "fact" and got["DinerGhost"] == "rumor"
    assert neo4j_world.run_query("MATCH (:Fact {name: 'DinerGhost'})-[:ABOUT_FACT]->(f:Fact) RETURN f.name AS n") == \
        [{"n": fact.name}]
    assert not neo4j_world.run_query("MATCH ()-[r:KNOWS_FACT|BELIEVES|KNOWS_PLACE|SAW]->() RETURN r LIMIT 1")
    assert not neo4j_world.run_query("MATCH (r:Rumor) RETURN r LIMIT 1")
