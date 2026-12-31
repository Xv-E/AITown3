"""小验证：没有"归还 / 补偿"的规则，只有"对他的目标有什么影响"和"多在意他"，会不会自己想到补救
（planner/bearing.py）。不连 Neo4j。"""

from __future__ import annotations

import copy

import bearing
from compiler import Snapshot

LOG = {"op": "has_item", "person": "@self", "item": "kind:log"}


def _item(kind, **props):
    return "Item", {"item_kind": kind, "archetype": kind, "portable": True, "value": 5, **props}


def _town():
    """斧头在村里，树在两步外的林子里；Bob 要一根原木。"""
    s = Snapshot()
    s.objects = {**{p: ("Location", {}) for p in ("Village", "Path", "Forest")},
                 **{p: ("Person", {"hp": 100}) for p in ("Ada", "Bob", "Carl")},
                 "Oak": ("Item", {"item_kind": "tree", "portable": False, "logs": 3, "value": 0}),
                 "Axe1": _item("axe"), "Cup1": _item("cup")}
    s.edges["ADJACENT_TO"] = {("Village", "Path"), ("Path", "Village"), ("Path", "Forest"), ("Forest", "Path")}
    s.location = {n: "Village" for n in ("Ada", "Bob", "Carl", "Axe1", "Cup1")} | {"Oak": "Forest"}
    return s


def _held(snap, **items):
    s = copy.deepcopy(snap)
    for item, who in items.items():
        s.location.pop(item, None)
        s.holder[item] = who
    return s


def _gone(snap, item):
    s = copy.deepcopy(snap)
    for d in (s.objects, s.location, s.holder):
        d.pop(item, None)
    return s


def _mend(before, after, me="Ada", care=0.5, own=()):
    got = bearing.mend(after, me, "Bob", LOG, bearing.bearing(before, after, "Bob", LOG), care, own)
    return [a for a, _ in got.plan] if got else None


def test_only_what_bears_on_his_goal_counts():
    s = _town()
    assert bearing.bearing(s, _held(s, Axe1="Ada"), "Bob", LOG) > 0
    assert bearing.bearing(s, _held(s, Cup1="Ada"), "Bob", LOG) == 0
    assert bearing.bearing(_held(s, Axe1="Ada"), _held(s, Axe1="Bob"), "Bob", LOG) < 0, "handing it over helps"


def test_she_gives_the_axe_back_though_no_rule_says_so():
    s = _town()
    assert _mend(s, _held(s, Axe1="Ada")) == ["give"]


def test_if_she_does_not_care_or_did_no_harm_nothing_happens():
    s = _town()
    assert _mend(s, _held(s, Axe1="Ada"), care=0) is None
    assert _mend(s, _held(s, Cup1="Ada")) is None


def test_with_the_axe_gone_she_makes_it_good_another_way():
    s = _town()
    s.objects["Log1"] = _item("log")
    s = _held(s, Log1="Ada")
    assert _mend(s, _gone(s, "Axe1")) == ["give"], "the log he wanted it for"
    s = _town()
    s.objects.update(Stone1=_item("stone"), Wood1=_item("wood"))
    s = _held(s, Stone1="Ada", Wood1="Ada")
    assert _mend(s, _gone(s, "Axe1")) in (["craft_stone_axe", "give"], ["give", "give"]), "a new axe, or all he needs for one"


def test_needing_it_herself_she_still_gets_her_own_log():
    s = _town()
    plan = _mend(s, _held(s, Axe1="Ada"), own=[LOG])
    assert plan and "gather_fell_log" in plan and plan[-1] == "give", plan


def test_someone_who_did_nothing_helps_just_the_same():
    """还缺的一块：在意他的旁人反应一样。这是好心，不是愧疚；结构里没有"是我造成的"这一项。"""
    s = _town()
    s.objects["Axe2"] = _item("axe")
    s = _held(s, Axe2="Carl")
    after = _held(s, Axe1="Ada")
    assert _mend(s, after, me="Carl") == _mend(s, after, me="Ada") == ["give"]
