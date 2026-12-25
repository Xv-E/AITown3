"""设施的状态、人的位置按上次看到的算（agent/knowledge.py）：没人能隔空知道树林采光了、商人走开了。"""

from __future__ import annotations

import pytest

from knowledge import Knowledge, believed_props, expected_state, load_knowledge, note_state, state_keys

GROW = {"op": "add_prop", "prop": "stock", "delta_per_sec": 0.01, "max": 4}
WOOD = {"portable": False, "item_kind": "woodlot", "stock": 0,
        "script": {"initial_state": {"stock": 4}, "on_tick": [GROW]}}


# ---------- 纯逻辑 ----------

def test_only_fixtures_have_a_state_that_changes():
    assert state_keys(WOOD) == {"stock"}
    assert state_keys(dict(WOOD, portable=True)) == set()
    assert state_keys(dict(WOOD, item_kind="door")) == set()
    assert state_keys({"portable": False}) == set()


def test_what_she_saw_moves_on_by_its_own_rule():
    assert expected_state(WOOD, {"stock": 0}, 150)["stock"] == 1.5
    assert expected_state(WOOD, {"stock": 3}, 1000)["stock"] == 4
    fire = {"script": {"on_tick": [{"op": "add_prop", "prop": "fuel", "delta_per_sec": -1, "min": 0},
                                   {"op": "derive_bool", "prop": "lit", "from_prop": "fuel", "gt": 0.05}]}}
    assert expected_state(fire, {"fuel": 10, "lit": True}, 5) == {"fuel": 5, "lit": True}
    assert expected_state(fire, {"fuel": 10, "lit": True}, 20) == {"fuel": 0, "lit": False}


def test_never_seen_means_as_it_started():
    assert believed_props("Woodlot", WOOD, Knowledge())["stock"] == 4
    seen = Knowledge(states={"Woodlot": ({"stock": 2}, 10.0)}, now=10.0)
    assert believed_props("Woodlot", WOOD, seen)["stock"] == 2


def test_the_switch_goes_back_to_the_truth(monkeypatch):
    monkeypatch.setenv("AITOWN3_TRUE_STATE", "1")
    assert believed_props("Woodlot", WOOD, Knowledge())["stock"] == 0


def test_where_someone_is():
    k = Knowledge(people={"Bo": "Market", "Lin": ""})
    assert k.where_is("Bo", "Square", "Garden") == "Market"  # 上次见到他在那
    assert k.where_is("Bo", "Square", "Square") == "Square"  # 就在跟前
    assert k.where_is("Bo", "Market", "Garden") is None      # 来了，不在
    assert k.where_is("Lin", "Square", "Garden") is None
    assert k.where_is("Ren", "Square", "Garden") == "Garden"  # 没留意过


# ---------- 图 ----------

@pytest.fixture
def village(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("riverbend"), clear=True)
    return world


def _stock(world, who):
    from item_chain import load_world_view
    from knowledge import filter_snapshot, load_known_snapshot

    k = load_knowledge(world, who)
    snap = filter_snapshot(load_known_snapshot(world, who, k), who, k)
    view = load_world_view(world, viewer=who)
    assert snap.objects["Woodlot"][1]["stock"] == view.items["Woodlot"].props["stock"]  # 两种规划看到的一样
    return snap.objects["Woodlot"][1]["stock"]


def test_an_empty_woodlot_is_news_until_she_goes_there(village):
    village.run_query("MATCH (i:Item {name: 'Woodlot'}) SET i.stock = 0")
    assert _stock(village, "Kai") == 4
    village.run_query("MATCH (p:Person {name: 'Kai'})-[r:LOCATED_AT]->() DELETE r WITH p "
                      "MATCH (l:Location {name: 'Forest'}) CREATE (p)-[:LOCATED_AT]->(l)")
    assert _stock(village, "Kai") == 0
    note_state(village, "Kai", "Forest", t=0.0)  # 走的时候记下
    village.run_query("MATCH (p:Person {name: 'Kai'})-[r:LOCATED_AT]->() DELETE r WITH p "
                      "MATCH (l:Location {name: 'Village'}) CREATE (p)-[:LOCATED_AT]->(l)")
    village.run_query("MATCH (i:Item {name: 'Woodlot'}) SET i.stock = 3")
    assert _stock(village, "Kai") == 0
    assert _stock(village, "Oren") == 4  # 别人还不知道


def test_walking_away_remembers_what_was_there(village):
    import leads

    village.run_query("MATCH (i:Item {name: 'Woodlot'}) SET i.stock = 1")
    leads.after_action(village, "Kai", "move", "travel", {"from": "Forest", "to": "Village"}, t=0.0)
    assert load_knowledge(village, "Kai").states["Woodlot"] == ({"stock": 1}, 0.0)


def test_a_trader_who_walked_off_is_looked_for_where_she_was(village):
    """商人走开了，没看见她走的人照旧去原来的地方找；交易规则也按这个算。"""
    import rulebook
    from knowledge import filter_snapshot, load_known_snapshot, rule_scope

    village.run_query("MATCH (p:Person {name: 'Mira'})-[r:LOCATED_AT]->() DELETE r WITH p "
                      "MATCH (l:Location {name: 'Quarry'}) CREATE (p)-[:LOCATED_AT]->(l)")
    village.run_query("MATCH (p:Person {name: 'Kai'})-[r:LOCATED_AT]->() DELETE r WITH p "
                      "MATCH (l:Location {name: 'Field'}) CREATE (p)-[:LOCATED_AT]->(l)")
    k = load_knowledge(village, "Kai")
    raw = load_known_snapshot(village, "Kai", k)
    snap = filter_snapshot(raw, "Kai", k)
    assert snap.location["Mira"] == "Village"
    with rulebook.scoped(rule_scope(village, raw), {"Mira": snap.location["Mira"], "Oren": None}):
        assert rulebook.ask(village, "L", "location('Mira', L)") == ["Village"]
        assert rulebook.ask(village, "L", "location('Oren', L)") == []
