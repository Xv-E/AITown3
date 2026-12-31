"""问起她看到过、做过什么时，提示词里要有真的答案（黑荆庄园那次：她进过密室、见过戒指，却说里面空荡荡的）。
碰 Neo4j：会清空测试库；不用大模型。"""

from __future__ import annotations

import pytest


@pytest.fixture
def zh_estate():
    import game_lang

    before = (game_lang.current(), game_lang.world_id())
    game_lang.set_language("zh")
    game_lang.set_world("estate")
    yield game_lang
    game_lang.set_language(before[0])
    game_lang.set_world(before[1])


def test_a_chinese_question_finds_the_ids(zh_estate):
    assert "Vault" in zh_estate.ids_in("密室里你看到了什么")
    assert "BlackthornRing" in zh_estate.ids_in("你知道有一枚很珍贵的戒指吗"), "people shorten names"
    assert zh_estate.ids_in("好无聊") == [] and zh_estate.ids_in("the Vault") == []


class Memory:
    """聊过的话总是最像问句。"""

    def __init__(self):
        self.queries = []

    def search(self, npc, query, top_k=5, where=None):
        self.queries.append(query)
        if where == {"type": "observation"}:
            return [{"text": "Saw at Vault: 1 letter, 1 blackthorn_ring.", "metadata": {"type": "observation"}}]
        return [{"text": f"Master said to you: {i}", "metadata": {"type": "dialogue"}} for i in range(top_k)]

    def lately(self, npc, limit=8):
        return [{"text": "I did what I told Master I would: go to Vault.", "metadata": {"type": "todo"}}]


def test_what_she_saw_is_not_crowded_out_by_what_was_said(zh_estate):
    import dialogue_service as ds
    from npc_knowledge import recall_hits

    mem = Memory()
    hits = recall_hits(mem, "Mia", "密室里你看到了什么", 5)
    assert hits[0]["text"].startswith("Saw at Vault") and len(hits) == 5
    assert all("Vault" in q for q in mem.queries)
    block = ds._memory_block(["a", "b", "c", "d", "e", "f"], ["went to Vault"])
    assert "a; b; c; d; e\n" in block and "went to Vault" in block


@pytest.fixture
def house(neo4j_world):
    w = neo4j_world
    w.clear_all()
    w.run_query("""
        CREATE (hall:Location {name: 'Hall'}), (lib:Location {name: 'Library'}), (v:Location {name: 'Vault'})
        CREATE (hall)-[:ADJACENT_TO]->(lib), (lib)-[:ADJACENT_TO]->(v)
        CREATE (:Person {name: 'Mia', hp: 100})-[:LOCATED_AT]->(hall)
        CREATE (:Person {name: 'Elsie', hp: 100})-[:LOCATED_AT]->(hall)
        CREATE (:Person {name: 'Tobias', hp: 100})-[:LOCATED_AT]->(lib)
        CREATE (:Person {name: 'Master', hp: 100, is_player: true, role: 'player'})-[:LOCATED_AT]->(hall)
        CREATE (:Item {name: 'BlackthornRing', item_kind: 'blackthorn_ring', portable: true})-[:LOCATED_AT]->(v)
        CREATE (:Item {name: 'HiddenGem', item_kind: 'gem', portable: true})-[:LOCATED_AT]->(v)
    """)
    from knowledge import add_fact, know_places, learn

    know_places(w, "Mia", ["Hall", "Library", "Vault"])
    learn(w, "Mia", {"BlackthornRing": ("Vault", None)})
    add_fact(w, "FoundersSecret", "The first master won the estate at cards.", known_by=["Mia"])
    return w


def test_the_prompt_says_what_she_saw_in_another_room(house, zh_estate):
    import dialogue_service as ds

    brief = ds.surroundings_brief(house, "Mia", "密室里你看到了什么")
    assert "Vault: BlackthornRing (blackthorn ring)" in brief
    assert "HiddenGem" not in brief, "only what she knows of"
    assert "BlackthornRing" not in ds.surroundings_brief(house, "Elsie", "密室里你看到了什么")


def test_what_i_know_takes_a_facts_name_or_a_thing(house, zh_estate):
    from npc_tools import NpcToolbox

    box = NpcToolbox(house, "Mia", partner="Master", phase="talk")
    assert [k["text"] for k in box.call("what_i_know", {"topic": "FoundersSecret"})["known"]] == [
        "The first master won the estate at cards."]
    assert any("BlackthornRing" in k["text"] and "Vault" in k["text"]
               for k in box.call("what_i_know", {"topic": "戒指"})["known"])


def test_she_is_told_who_is_not_the_player(house):
    from talk_agent import _not_player

    assert "Elsie is not Master" in _not_player(house, "Mia", "Elsie")
    assert _not_player(house, "Mia", "Master") == ""


def test_notes_about_one_person_do_not_name_another(house, zh_estate):
    from dossier import _strangers

    given = "You keep Mia's private notes about Master."
    assert _strangers(house, "你对托拜亚斯的忠诚无可动摇。", given) == ["Tobias"]
    assert _strangers(house, "你对主人的忠诚无可动摇。", given) == []


def test_lately_skips_walking_and_talk(neo4j_world):
    from neo4j_memory import Neo4jMemory

    neo4j_world.clear_all()
    Neo4jMemory._instance = None
    mem = Neo4jMemory.get_instance(neo4j_world.driver, embedder=lambda texts: [[1.0, 0.0, 0.5]] * len(texts))
    mem._schema_ready = True
    try:
        for text, kind in (("read(Mia, Letter, Vault) -> ok", "action"), ("move(Mia, Vault, Hall) -> ok", "action"),
                           ("Master said: hi", "dialogue"), ("Saw at Hall: Piano.", "observation")):
            mem.add("Mia", text, type=kind)
        assert [m["text"] for m in mem.lately("Mia")] == ["read(Mia, Letter, Vault) -> ok", "Saw at Hall: Piano."]
    finally:
        mem.close()
