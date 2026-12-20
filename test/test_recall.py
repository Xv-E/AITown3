"""记忆多了只想起有关的：recall（关键词 / 语义）挑规划失败提示、台词上下文、决策提示词里的东西，
物品带说明。不连 Neo4j。"""

from __future__ import annotations

import json

import pytest

import recall


@pytest.fixture(autouse=True)
def keyword_mode(monkeypatch):
    monkeypatch.delenv("AITOWN_RECALL", raising=False)
    recall.set_embedder(None)
    yield
    recall.set_embedder(None)


def test_keywords_match_kinds_names_and_plurals():
    assert {"stew", "kale"} <= recall.keywords("craft_kale_stew kind:stew")
    assert "fish" in recall.keywords("FishBalls1") and "ball" in recall.keywords("FishBalls1")
    assert recall.keywords("soups, stews, bread, pies") == {"soup", "stew", "bread", "pie"}
    # 目标术语、虚词不算
    assert recall.keywords("Fulfil request for the Keeper") == {"keeper"}


def test_rank_keeps_what_bears_on_the_goal():
    books = [("Atlas", "Atlas map: roads, rivers and the old mine"),
             ("Cookbook", "cookbook: soups, stews, bread, pies"),
             ("Ledger", "ledger of debts and coins"),
             ("Herbal", "herbal: which leaves heal, a tonic for fever")]
    q = recall.goal_query({"goal": "Fulfil request", "target_entity": "Keeper"},
                          [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}])
    assert recall.rank(q, books) == ["Cookbook"]
    assert recall.rank("make a tonic or a stew", books) == ["Cookbook", "Herbal"]
    # 一样都对不上：按原顺序留 fallback 样，不至于全忘
    assert recall.rank("build a boat", books, fallback=2) == ["Atlas", "Cookbook"]
    # 不多的时候全留，只排序
    assert recall.rank("stew", books, keep_all=4) == ["Cookbook", "Atlas", "Ledger", "Herbal"]


def test_semantic_mode_uses_the_embedder_and_falls_back(monkeypatch):
    monkeypatch.setenv("AITOWN_RECALL", "semantic")
    # 假的嵌入：含 "hungry" / "food" 的都指向同一方向
    recall.set_embedder(lambda texts: [[1.0, 0.0] if ("hungry" in t or "food" in t) else [0.0, 1.0]
                                       for t in texts])
    items = [("Atlas", "a map of roads"), ("Cookbook", "food for the table")]
    assert recall.rank("I am hungry", items) == ["Cookbook"]  # 没有共同的词，靠语义对上

    def broken(texts):
        raise RuntimeError("no model")

    recall.set_embedder(broken)
    assert recall.rank("roads", items) == ["Atlas"]  # 模型坏了只用关键词


# ---------- 用在规划失败提示里 ----------

def test_parked_reason_keeps_the_book_when_the_pddl_error_is_long():
    import intents

    class W:
        props = {}

        def run_query(self, q, **k):
            if "SET p.intents" in q:
                self.props["intents"] = k["v"]
            elif "RETURN p.intents" in q:
                return [{"v": self.props.get("intents")}]
            return []

    w = W()
    why = ("There are things you haven't learned how to do yet; you haven't read: Cookbook at Cottage (a stained, "
           "dog-eared cookbook: soups, stews, bread, pies, a tonic or two). Compiled PDDL: " + "x" * 600)
    intents.park(w, "Ada", {"goal": "Fulfil request", "target_entity": "Keeper"}, missing=why, now=0)
    assert "a tonic or two)" in intents.lines(w, "Ada")[0]


# ---------- 用在台词上下文里 ----------

# ---------- 用在决策提示词的已知事实里 ----------

class FactsWorld:
    def __init__(self, n):
        self.facts = [{"name": f"F{i}", "text": f"The miller's cousin {i} lives by the river."} for i in range(n)]
        self.facts.append({"name": "StewSecret", "text": "Old Bess puts kale in her stew."})

    def run_query(self, q, **k):
        if "-[:KNOWS]->(f:Fact)" in q:
            return [{**f, "kind": "fact"} for f in self.facts]
        return []


def test_known_facts_are_filtered_when_there_are_many():
    from prompt_builder import FACTS_LIMIT, PromptBuilder

    class Agent:
        name = "Ada"
        goal = "Bring Keeper a stew"
        parent_goal = ""

    small = PromptBuilder(world=FactsWorld(3))._get_known_facts_text(Agent())
    assert small.count("- [fact]") == 4  # 不多就全放

    text = PromptBuilder(world=FactsWorld(20))._get_known_facts_text(Agent())
    assert "kale in her stew" in text and "miller" not in text
    assert "(and 20 more you know that don't seem to bear on this)" in text

    class Idle(Agent):
        goal = "Rest"

    text = PromptBuilder(world=FactsWorld(20))._get_known_facts_text(Idle())
    assert text.count("- [fact]") == 4 and f"(and {21 - 4} more" in text
    assert FACTS_LIMIT >= 4
