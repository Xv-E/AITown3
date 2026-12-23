"""门锁是信念（agent/knowledge.py）：没见过的锁门当它开着，走到跟前才发现；看到锁着的，再规划时
就去拿钥匙开门，或者绕开。用快照和假世界，不连 Neo4j。"""

from __future__ import annotations

import json

import pytest



@pytest.fixture
def packs():
    import content

    return content.use_packs(["diner"])


def _vault():
    """Yard — Hall —(锁着的门，钥匙在 Yard)— Vault，金子在 Vault。"""
    from compiler import Snapshot

    effect = {"target": "VaultDoor", "consume": False,
              "preconditions": [{"op": "prop_eq", "entity": "VaultDoor", "label": "Item", "prop": "locked", "value": True},
                                {"op": "has_item", "person": "@actor", "item": "@tool"}],
              "ops": [{"op": "set_prop", "entity": "VaultDoor", "label": "Item", "prop": "locked", "value": False},
                      {"op": "link", "a": "Hall", "a_label": "Location", "b": "Vault", "b_label": "Location",
                       "rel": "ADJACENT_TO", "bidirectional": True}]}
    snap = Snapshot()
    snap.objects.update(
        Yard=("Location", {}), Hall=("Location", {}), Vault=("Location", {}), Ada=("Person", {"hp": 100}),
        Key1=("Item", {"portable": True, "item_kind": "key", "value": 1, "effects_on": json.dumps([effect])}),
        VaultDoor=("Item", {"portable": False, "item_kind": "door", "locked": True, "connects_to": "Vault",
                            "accepts_from": json.dumps(["Key1"])}),
        Gold=("Item", {"portable": True, "item_kind": "gold", "value": 50}))
    snap.edges["ADJACENT_TO"] = {("Yard", "Hall"), ("Hall", "Yard")}
    snap.edges["LOCKED_ADJACENT_TO"] = {("Hall", "Vault"), ("Vault", "Hall")}
    snap.location.update(Ada="Yard", Key1="Yard", VaultDoor="Hall", Gold="Vault")
    return snap


def _knows(**doors):
    from knowledge import Knowledge

    return Knowledge(places={"Yard", "Hall", "Vault"}, items={"Gold": ("Vault", None), "Key1": ("Yard", None)},
                     doors=dict(doors))


GOLD = [{"op": "has_item", "person": "Ada", "item": "Gold"}]


def _plan(snap):
    from compiler import plan_compiled

    res = plan_compiled(None, "Ada", GOLD, snapshot=snap)
    assert res["success"], res["error"]
    return res["plan"]


def test_a_door_she_has_never_seen_is_taken_to_be_open(packs):
    pytest.importorskip("unified_planning")
    from knowledge import filter_snapshot

    snap = filter_snapshot(_vault(), "Ada", _knows())
    assert snap.objects["VaultDoor"][1]["locked"] is False and ("Hall", "Vault") in snap.edges["ADJACENT_TO"]
    # 她以为门开着：直接走过去拿（到了 Hall 才会发现锁着）
    assert _plan(snap) == [("move", ["Ada", "Yard", "Hall"]), ("move", ["Ada", "Hall", "Vault"]),
                           ("pick_up", ["Ada", "Gold", "Vault"])]


def test_once_she_has_seen_it_locked_she_fetches_the_key_first(packs):
    pytest.importorskip("unified_planning")
    from knowledge import filter_snapshot

    snap = filter_snapshot(_vault(), "Ada", _knows(VaultDoor=True))
    assert ("Hall", "Vault") not in snap.edges.get("ADJACENT_TO", set())
    plan = _plan(snap)
    assert [n for n, _ in plan] == ["pick_up", "move", "use_on", "move", "pick_up"]
    assert plan[2] == ("use_on", ["Ada", "Key1", "VaultDoor", "Hall", "Hall"])


def test_a_door_she_last_saw_locked_stays_locked_in_her_mind_after_someone_opens_it(packs):
    from knowledge import filter_snapshot

    snap = _vault()
    snap.objects["VaultDoor"] = ("Item", {**snap.objects["VaultDoor"][1], "locked": False})
    snap.edges["ADJACENT_TO"] |= {("Hall", "Vault"), ("Vault", "Hall")}
    seen = filter_snapshot(snap, "Ada", _knows(VaultDoor=True))
    assert seen.objects["VaultDoor"][1]["locked"] is True and ("Hall", "Vault") not in seen.edges["ADJACENT_TO"]


def test_someone_who_knows_everything_sees_the_truth(packs):
    from knowledge import Knowledge, filter_snapshot

    snap = _vault()
    assert filter_snapshot(snap, "Ada", Knowledge(omniscient=True)) is snap


# ---------- 寻路（只有 move）和看门：假世界 ----------

class Doors:
    """一扇门 VaultDoor 在 Hall，通 Vault；locked 是真相，saw 是 Ada 的 KNOWS.locked（None = 没见过）。"""

    def __init__(self, locked=True, saw=None):
        self.locked, self.saw, self.writes = locked, saw, []

    def run_query(self, q, **k):
        if "MERGE (p)-[s:KNOWS]->(d)" in q:
            self.writes += k["rows"]
            for r in k["rows"]:
                self.saw = r["locked"]
            return []
        if "OPTIONAL MATCH (:Person {name: $me})-[s:KNOWS]->(d)" in q:
            if k["loc"] not in ("Hall", "Vault"):
                return []
            return [{"door": "VaultDoor", "here": "Hall", "there": "Vault", "locked": self.locked, "believed": self.saw}]
        if "toLower(coalesce(d.item_kind, '')) = 'door'" in q:
            return [{"door": "VaultDoor", "here": "Hall", "there": "Vault", "locked": self.locked}]
        return []


def test_she_finds_the_door_locked_when_she_gets_there():
    from knowledge import see_doors

    w = Doors(locked=True)
    assert see_doors(w, "Ada", "Yard") == []  # 在 Yard 看不到
    assert see_doors(w, "Ada", "Hall", t=5) == ["The door to Vault (VaultDoor) is locked."]
    assert w.saw is True and w.writes[0]["loc"] == "Hall"
    w.writes.clear()
    assert see_doors(w, "Ada", "Hall", t=6) == [] and w.writes == []  # 没变不写库
    w.locked = False
    assert see_doors(w, "Ada", "Vault") == ["The door to Hall (VaultDoor) is open now."]  # 从另一边看也算


def test_seeing_an_open_door_for_the_first_time_is_not_news():
    from knowledge import see_doors

    w = Doors(locked=False)
    assert see_doors(w, "Ada", "Hall") == [] and w.saw is False  # 记下来，但跟她以为的一样


def test_pathfinding_goes_by_what_she_believes():
    from knowledge import Knowledge, door_pairs
    from pddl import _with_adjacency

    # 没见过的锁门：她以为通（要加上）；见过锁着、其实开了：她以为不通（要去掉）
    assert door_pairs(Doors(locked=True), "Ada", Knowledge()) == ({("Hall", "Vault"), ("Vault", "Hall")}, set())
    assert door_pairs(Doors(locked=False), "Ada", Knowledge(doors={"VaultDoor": True})) == \
        (set(), {("Hall", "Vault"), ("Vault", "Hall")})
    assert door_pairs(Doors(locked=True), "Ada", Knowledge(omniscient=True)) == (set(), set())

    problem = "(define (problem p)\n  (:init\n    (adjacent Yard Hall)\n    (adjacent Hall Vault))\n  (:goal (x)))\n"
    out = _with_adjacency(problem, {("Vault", "Hall")}, {("Hall", "Vault")})
    assert "(adjacent Vault Hall)" in out and "(adjacent Hall Vault)" not in out and "(adjacent Yard Hall)" in out
