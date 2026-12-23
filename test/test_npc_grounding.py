"""NPC 说话和送礼要贴着世界：回话知道身边真有什么、能做什么；还要用的东西不当随手礼物送掉。不连 Neo4j。"""

from __future__ import annotations

import pytest


class World:
    """lab 世界的缩小版：Ada 在 Yard，手上一包萝卜种子；院子里有甘蓝，隔壁屋里有灶台。"""

    def __init__(self, held=None):
        self.held = held if held is not None else [{"n": "TurnipSeed1", "k": "turnip_seed"}]

    def run_query(self, q, **k):
        if "p.doing" in q:
            return [{"doing": "", "trader": False}]
        if "-[:LOCATED_AT]->(l:Location) RETURN l.name AS loc" in q:
            return [{"loc": "Yard"}]
        if "-[:LOCATED_AT]->(l:Location) RETURN l.name AS l " in q:
            return [{"l": "Yard"}]
        if "-[:HAS_ITEM]->(i:Item)" in q and "RETURN i.name AS n, coalesce" in q:
            return list(self.held)
        if "-[:HAS_ITEM]->(i:Item) RETURN i.name AS n" in q:
            return [{"n": h["n"]} for h in self.held]
        if "-[:HAS_ITEM]->(i:Item)" in q and "AS kind" in q:
            return [{"n": h["n"], "kind": "seed", "damage": 0, "armor": 0} for h in self.held]
        if "UNWIND [here] + nexts" in q:
            return [
                {"l": "Yard", "n": "Kale1", "k": "kale", "is_here": True},
                {"l": "Yard", "n": "Kale2", "k": "kale", "is_here": True},
                {"l": "Cottage", "n": "KitchenHearth", "k": "kitchen_hearth", "is_here": False},
            ]
        if "portable, true) = false" in q:
            return [{"k": "kitchen_hearth"}, {"k": "bed"}]
        return []


def test_reply_knows_what_is_really_around():
    import dialogue_service as ds

    brief = ds.situation_brief(World(), "Ada")
    assert "You hold: TurnipSeed1 (turnip seed)" in brief
    assert "At Yard (here): Kale1 (kale), Kale2 (kale)" in brief
    assert "At Cottage: KitchenHearth (kitchen hearth)" in brief
    assert "Don't invent others" in brief


def test_recipes_listed_only_for_stations_that_exist(monkeypatch):
    import dialogue_service as ds

    class Content:
        actions = {
            "craft_kale_stew": {"rpg": {"system": "craft", "inputs": ["kale", "kale"], "station": "kitchen_hearth",
                                        "output": {"archetype": "stew"}, "label": "Kale stew"}},
            "craft_toy": {"rpg": {"system": "craft", "inputs": ["carving", "carving"], "station": "whittling_bench",
                                  "output": {"archetype": "toy"}, "label": "Toy"}},
            "move": {},
        }

    import content

    monkeypatch.setattr(content, "get_content", lambda: Content())
    assert ds._known_recipes({"kitchen_hearth"}) == ["Kale stew (stew) = 2 kale at a kitchen hearth"]
    brief = ds.surroundings_brief(World(), "Ada")
    assert "Recipes you know (you can make these yourself" in brief
    assert "Kale stew (stew) = 2 kale at a kitchen hearth" in brief
    assert "Toy" not in brief


def test_holding_nothing_is_said_plainly():
    import dialogue_service as ds

    assert "You hold: nothing" in ds.surroundings_brief(World(held=[]), "Ada")


def test_things_she_still_needs_are_not_handed_out_after_a_chat(monkeypatch):
    import goal_planner
    import rulebook
    from registry import act

    talk = [(act("converse"), ["Ada", "Keeper", "Yard"])]
    monkeypatch.setattr(rulebook, "keeps", lambda world, me: {"TurnipSeed1"})
    assert goal_planner._maybe_append_give(World(), "Ada", "Keeper", talk) == talk
    monkeypatch.setattr(rulebook, "keeps", lambda world, me: set())
    plan = goal_planner._maybe_append_give(World(), "Ada", "Keeper", talk)
    assert plan[-1] == (act("give"), ["Ada", "TurnipSeed1", "Keeper", "Yard"]), "nothing kept: the old gift"


def test_food_and_drink_are_not_chat_gifts(monkeypatch):
    """跑出来的毛病：Ada 每跟 Keeper 聊一次就把自己的水送掉一瓶，渴着也送。"""
    import goal_planner
    import rulebook
    from registry import act

    class Thirsty(World):
        def run_query(self, q, **k):
            if "-[:HAS_ITEM]->(i:Item)" in q and "AS sustains" in q:
                return [{"n": "Water", "kind": "water", "damage": 0, "armor": 0, "sustains": True}]
            return super().run_query(q, **k)

    talk = [(act("converse"), ["Ada", "Keeper", "Yard"])]
    monkeypatch.setattr(rulebook, "keeps", lambda world, me: set())
    assert goal_planner._maybe_append_give(Thirsty(held=[{"n": "Water", "k": "water"}]), "Ada", "Keeper", talk) == talk


def test_money_is_not_a_chat_gift(monkeypatch):
    """跑出来的毛病：Oskar 跟玩家说完话，计划后面接了一步把自己那叠钞票送给玩家。"""
    import goal_planner
    import rulebook
    from registry import act

    class Broke(World):
        def run_query(self, q, **k):
            if "-[:HAS_ITEM]->(i:Item)" in q and "AS sustains" in q:
                return [{"n": "Cash_6", "kind": "cash", "damage": 0, "armor": 0, "sustains": False}]
            return super().run_query(q, **k)

    talk = [(act("converse"), ["Oskar", "Traveller", "Square"])]
    monkeypatch.setattr(rulebook, "keeps", lambda world, me: set())
    assert goal_planner._maybe_append_give(Broke(held=[{"n": "Cash_6", "k": "cash"}]), "Oskar", "Traveller", talk) == talk
