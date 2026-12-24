"""
导演系统单元测试 — 蓝图规范化 + 模板世界（不依赖 LLM）。

可选：连接 Neo4j 时跑物化构建（无库则跳过）。
"""

from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
_UTIL = os.path.join(_ROOT, "utility")
_NEO4J = os.path.join(_ROOT, "neo4j")
for p in (_UTIL, _NEO4J):
    if p not in sys.path:
        sys.path.insert(0, p)

from director import (  # noqa: E402
    EventBlueprint,
    ItemSpec,
    LocationSpec,
    PersonSpec,
    QuestSpec,
    build_from_blueprint,
    default_world_id,
    list_worlds,
    load_world,
    plan_event,
)


class TestDirectorBlueprint(unittest.TestCase):
    def test_normalize_fills_adjacency_chain(self):
        bp = EventBlueprint(
            title="T",
            premise="P",
            locations=[
                LocationSpec("A", "a"),
                LocationSpec("B", "b"),
                LocationSpec("C", "c"),
            ],
            persons=[PersonSpec("Hero", located_at="MissingPlace", role="player")],
            items=[ItemSpec("Gem", located_at=None, held_by=None)],
            quests=[QuestSpec("Q1", involves=["Gem", "Hero"])],
            source="test",
        ).normalized()
        self.assertEqual(bp.persons[0].located_at, "A")
        self.assertTrue(bp.adjacencies)
        self.assertEqual(bp.items[0].located_at, "A")
        self.assertIn("Hero", bp.persons[0].name)

    def test_from_dict_roundtrip(self):
        raw = {
            "title": "Demo",
            "premise": "test premise",
            "locations": [{"name": "Town Square", "description": "hub"}],
            "persons": [{"name": "Traveler", "located_at": "Town Square", "role": "player"}],
            "items": [{"name": "Key", "value": 10, "located_at": "Town Square"}],
            "quests": [{"name": "Find Key", "involves": ["Key"]}],
            "adjacencies": [],
            "social": [],
        }
        bp = EventBlueprint.from_dict(raw)
        self.assertEqual(bp.locations[0].name, "Town_Square")
        d = bp.to_dict()
        self.assertEqual(d["counts"]["locations"], 1)
        self.assertEqual(d["counts"]["persons"], 1)

    def test_locked_adjacency_roundtrip(self):
        bp = EventBlueprint.from_dict(
            {
                "title": "Lock",
                "premise": "need key",
                "locations": [
                    {"name": "Hall", "description": "hub"},
                    {"name": "Vault", "description": "goal"},
                ],
                "persons": [
                    {"name": "Traveler", "located_at": "Hall", "role": "player"},
                ],
                "items": [
                    {"name": "DoorKey", "located_at": "Hall", "quest_flag": "main_macguffin"},
                ],
                "adjacencies": [
                    {"a": "Hall", "b": "Vault", "locked": True, "key": "DoorKey"},
                ],
                "quests": [{"name": "Open", "involves": ["DoorKey"]}],
            }
        )
        locked = [e for e in bp.adjacencies if e.locked]
        self.assertEqual(len(locked), 1)
        self.assertEqual(locked[0].key, "DoorKey")
        d = bp.to_dict()
        self.assertTrue(any(e.get("locked") for e in d["adjacencies"]))

    def test_dangling_involves_becomes_item(self):
        """quest.involves 引用不存在的实体时，规范化应物化为 Item。"""
        bp = EventBlueprint.from_dict(
            {
                "title": "Ledger Theft",
                "premise": "Someone stole the town ledger",
                "locations": [
                    {"name": "TownSquare", "description": "hub"},
                    {"name": "Market", "description": "shops"},
                ],
                "persons": [
                    {"name": "Traveler", "located_at": "TownSquare", "role": "player"},
                    {"name": "Merchant", "located_at": "Market", "role": "antagonist"},
                    {"name": "Elder", "located_at": "TownSquare", "role": "npc"},
                ],
                "items": [],
                "quests": [
                    {
                        "name": "RecoverLedger",
                        "description": "Recover the stolen ledger",
                        "involves": ["StolenLedger", "Merchant", "Elder"],
                        "objective": "Return StolenLedger to Elder",
                    }
                ],
            }
        )
        names = {i.name for i in bp.items}
        self.assertIn("StolenLedger", names)
        ledger = next(i for i in bp.items if i.name == "StolenLedger")
        self.assertTrue(ledger.held_by or ledger.located_at)
        self.assertTrue(any("StolenLedger" in (q.involves or []) for q in bp.quests))

    def test_quest_without_items_derives_macguffin(self):
        """有任务却零物品时，应从任务标识推导主线道具。"""
        bp = EventBlueprint.from_dict(
            {
                "title": "Relic Hunt",
                "premise": "A relic vanished from the shrine",
                "locations": [{"name": "TownSquare", "description": "hub"}],
                "persons": [
                    {"name": "Traveler", "located_at": "TownSquare", "role": "player"},
                    {"name": "Priest", "located_at": "TownSquare", "role": "npc"},
                ],
                "items": [],
                "quests": [
                    {
                        "name": "FindMoonRelic",
                        "description": "Find what was taken",
                        "involves": ["Priest"],
                        "objective": "Recover MoonRelic",
                    }
                ],
            }
        )
        self.assertTrue(bp.items, "quests require at least one item after repair")
        mac = [i for i in bp.items if (i.quest_flag or "") == "main_macguffin"]
        self.assertTrue(mac)
        self.assertTrue(any(mac[0].name in (q.involves or []) for q in bp.quests))


class TestWorldTemplates(unittest.TestCase):


    def test_mock_plan_falls_back_to_world(self):
        bp = plan_event("fetch key and open door", force_mock=True)
        self.assertTrue(bp.locations)
        self.assertTrue(any(p.role == "player" for p in bp.persons))

    def test_the_diner_is_the_default_world(self):
        self.assertEqual(default_world_id(), "diner")
        self.assertEqual([w["id"] for w in list_worlds()], ["diner", "lab_commissions", "lab_journey", "lab_star_room", "lab_survival",
                                                              "tiled_demo"])

    def test_a_world_is_read_with_its_own_packs_whatever_is_loaded(self):
        """在游戏里从别的世界切过来：鱼塘还是鱼塘（跑出来的毛病：没了类型，被当成普通东西捡走）。"""
        import content

        content.use_packs(["base"])
        running = content.get_content()
        for world in list_worlds():
            bp = load_world(world["id"])
            known = content.content_for(bp.packs).archetypes
            for item in bp.items:
                if item.archetype:
                    self.assertIn(item.archetype, known, world["id"])
        pool, rod = (next(i for i in load_world("lab_journey").items if i.name == n) for n in ("FishPool", "Rod"))
        self.assertEqual((pool.item_kind, pool.portable, rod.item_kind), ("fishing_spot", False, "rod"))
        self.assertIs(content.get_content(), running)  # 只是读文件：不换掉正在跑的世界的内容

    def test_unknown_world(self):
        with self.assertRaises(ValueError):
            plan_event("x", world_id="no_such_world")


class TestPlayabilityAndMechanics(unittest.TestCase):
    def test_ensure_playable_mechanics_wires_key_door(self):
        from director import ensure_playable_mechanics, validate_blueprint
        from director.blueprint import AdjacencySpec

        bp = EventBlueprint(
            title="KeyDoor",
            premise="Open the vault",
            locations=[
                LocationSpec("Hall", "hub", "hub"),
                LocationSpec("Storage", "items", "item"),
                LocationSpec("Vault", "goal", "goal,secret"),
            ],
            adjacencies=[AdjacencySpec("Hall", "Storage")],
            persons=[PersonSpec("Traveler", located_at="Hall", role="player")],
            items=[
                ItemSpec(
                    name="DoorKey",
                    located_at="Storage",
                    quest_flag="main_macguffin",
                    item_kind="key",
                    portable=True,
                ),
                ItemSpec(
                    name="VaultDoor",
                    located_at="Hall",
                    item_kind="door",
                    locked=True,
                    portable=False,
                    connects_to="Vault",
                    accepts_from=["DoorKey"],
                ),
            ],
            quests=[
                QuestSpec(
                    "OpenTheVault",
                    involves=["DoorKey", "VaultDoor", "Traveler", "Vault"],
                    objective="Use DoorKey on VaultDoor",
                )
            ],
            source="test",
        )
        fixed = ensure_playable_mechanics(bp)
        key = next(i for i in fixed.items if i.name == "DoorKey")
        door = next(i for i in fixed.items if i.name == "VaultDoor")
        self.assertIn("DoorKey", door.accepts_from)
        self.assertTrue(key.effects_on)
        self.assertEqual(key.effects_on[0].get("target"), "VaultDoor")
        ops = key.effects_on[0].get("ops") or []
        self.assertTrue(any(o.get("op") == "set_prop" for o in ops))
        self.assertTrue(any(o.get("op") == "link" for o in ops))
        issues = validate_blueprint(fixed)
        self.assertNotIn("door_without_interaction", issues)
        self.assertNotIn("unplayable_interactions", issues)


    def test_normalize_skeleton_defaults_key_door(self):
        from director.planner import _normalize_skeleton

        sk = _normalize_skeleton(
            {
                "title": "T",
                "premise": "locked vault",
                "player_name": "Hero",
                "quest": {"name": "Q", "objective": "open vault", "macguffin": ""},
                "puzzle_kind": "key_door",
            },
            "locked vault",
        )
        self.assertEqual(sk["player_name"], "Hero")
        self.assertEqual(sk["key_name"], "DoorKey")
        self.assertEqual(sk["door_name"], "VaultDoor")
        self.assertEqual(sk["goal_location"], "Vault")

    def test_normalize_skeleton_builds_cast_and_informant(self):
        from director.planner import _normalize_skeleton

        sk = _normalize_skeleton(
            {
                "title": "Gossip",
                "premise": "Ask the innkeeper about the missing ledger",
                "player_name": "Traveler",
                "cast": [
                    {"name": "Traveler", "role": "player", "function": "hero"},
                    {
                        "name": "InnkeeperMara",
                        "role": "npc",
                        "function": "Knows ledger rumor",
                    },
                ],
                "quest": {
                    "name": "FindLedger",
                    "objective": "Learn where StolenLedger is",
                    "macguffin": "StolenLedger",
                },
                "puzzle_kind": "talk_info",
                "start_location": "Tavern",
            },
            "Ask innkeeper",
        )
        names = {c["name"] for c in sk["cast"]}
        self.assertIn("Traveler", names)
        self.assertIn("InnkeeperMara", names)
        self.assertEqual(sk["npc_names"], ["InnkeeperMara"])

        sk2 = _normalize_skeleton(
            {
                "title": "Gossip2",
                "premise": "Need a lead",
                "player_name": "Traveler",
                "quest": {"name": "Q", "objective": "Find a lead", "macguffin": "Clue"},
                "puzzle_kind": "talk_info",
            },
            "Need a lead",
        )
        self.assertTrue(any(c["role"] == "npc" for c in sk2["cast"]))

    def test_ensure_cast_quality_fills_profiles_and_social(self):
        from director import ensure_cast_quality
        from director.blueprint import AdjacencySpec

        bp = EventBlueprint(
            title="Cast",
            premise="Ask around",
            locations=[
                LocationSpec("Tavern", "hub", "social"),
                LocationSpec("Square", "outdoors", "hub"),
            ],
            adjacencies=[AdjacencySpec("Tavern", "Square")],
            persons=[
                PersonSpec("Traveler", located_at="Square", role="player"),
                PersonSpec("InnkeeperMara", located_at="Tavern", role="npc"),
            ],
            items=[ItemSpec("StolenLedger", located_at="Tavern", quest_flag="main_macguffin")],
            quests=[
                QuestSpec(
                    "FindLedger",
                    involves=["StolenLedger", "InnkeeperMara", "Traveler"],
                    objective="Learn where StolenLedger is",
                )
            ],
            source="test",
        )
        fixed = ensure_cast_quality(bp, puzzle_kind="talk_info")
        mara = next(p for p in fixed.persons if p.name == "InnkeeperMara")
        self.assertTrue(mara.personality)
        self.assertTrue(mara.background)
        self.assertTrue(mara.speech_style)
        self.assertTrue(mara.secret_policy)
        self.assertTrue(
            any(
                (a == "Traveler" and b == "InnkeeperMara")
                or (a == "InnkeeperMara" and b == "Traveler")
                for a, _r, b in fixed.social
            )
        )
        self.assertTrue(fixed.facts)
        self.assertTrue(
            any(
                "Traveler" not in (f.known_by or []) and "InnkeeperMara" in (f.known_by or [])
                for f in fixed.facts
            )
        )


    def test_broken_door_without_key_unsolvable(self):
        from director import check_solvable, ensure_playable_mechanics

        bp = EventBlueprint(
            title="Broken",
            premise="Door but key elsewhere unreachable",
            locations=[
                LocationSpec("Hall", "hub", "hub"),
                LocationSpec("Vault", "goal", "goal,secret"),
                LocationSpec("Island", "isolated", "item"),
            ],
            adjacencies=[],  # Island 与 Hall 断开，钥匙不可达
            persons=[PersonSpec("Traveler", located_at="Hall", role="player")],
            items=[
                ItemSpec(
                    name="DoorKey",
                    located_at="Island",
                    item_kind="key",
                    quest_flag="main_macguffin",
                    portable=True,
                    effects_on=[
                        {
                            "target": "VaultDoor",
                            "consume": True,
                            "ops": [
                                {
                                    "op": "set_prop",
                                    "entity": "VaultDoor",
                                    "label": "Item",
                                    "prop": "locked",
                                    "value": False,
                                },
                                {
                                    "op": "link",
                                    "a": "Hall",
                                    "a_label": "Location",
                                    "b": "Vault",
                                    "b_label": "Location",
                                    "rel": "ADJACENT_TO",
                                    "bidirectional": True,
                                },
                            ],
                        }
                    ],
                ),
                ItemSpec(
                    name="VaultDoor",
                    located_at="Hall",
                    item_kind="door",
                    locked=True,
                    portable=False,
                    connects_to="Vault",
                    accepts_from=["DoorKey"],
                ),
            ],
            quests=[QuestSpec("Open", involves=["DoorKey", "VaultDoor", "Vault"])],
            source="test",
        )
        bp = ensure_playable_mechanics(bp)
        res = check_solvable(bp, puzzle_kind="key_door")
        self.assertFalse(res.ok)
        self.assertIn("key_unreachable", res.reason)


if __name__ == "__main__":
    unittest.main()


class TestFixedMaps(unittest.TestCase):
    """导演只用手动配置的地图。"""

    def _sk(self, puzzle="key_door", start="Nowhere", goal="Moon"):
        from director.planner import _normalize_skeleton

        return _normalize_skeleton(
            {
                "title": "T", "premise": "p", "player_name": "Traveler",
                "cast": [{"name": "Traveler", "role": "player", "function": "hero"},
                         {"name": "Mira", "role": "npc", "function": "helper"}],
                "quest": {"name": "Q", "objective": "o", "macguffin": "DoorKey"},
                "puzzle_kind": puzzle, "key_name": "DoorKey", "door_name": "VaultDoor",
                "goal_location": goal, "start_location": start,
            },
            "p",
        )


    def test_door_replaces_the_edge_into_a_dead_end(self):
        from director.planner import _apply_fixed_map, _fit_skeleton_to_map

        m = {
            "id": "t", "locations": [{"name": "Hub", "tags": "hub"}, {"name": "Yard"}, {"name": "Crypt"}],
            "adjacencies": [{"a": "Hub", "b": "Yard"}, {"a": "Yard", "b": "Crypt"}],
        }
        sk = _fit_skeleton_to_map(self._sk(goal="Crypt"), m)
        self.assertEqual((sk["start_location"], sk["goal_location"]), ("Hub", "Crypt"))
        out = _apply_fixed_map({"persons": [], "items": [{"name": "VaultDoor", "located_at": "Hub"}]}, m, sk)
        self.assertEqual(out["adjacencies"], [{"a": "Hub", "b": "Yard"}])
        door = out["items"][0]
        self.assertEqual((door["located_at"], door["connects_to"]), ("Yard", "Crypt"))
