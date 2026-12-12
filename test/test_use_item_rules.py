"""use_item 只能用掉能吃、能喝、能当药的东西：钱、工具、材料不会被「用掉」（玩家在背包里右键也走它）。"""

from __future__ import annotations

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeWorld:
    def __init__(self, items):
        self.items = items

    def run_query(self, query, **params):
        props = self.items.get(params.get("name"))
        return [{"p": props}] if props is not None else []


def _consumable_rule():
    with open(os.path.join(ROOT, "content", "base", "actions", "use_item.json"), encoding="utf-8") as f:
        action = json.load(f)
    return next(c for c in action["requires"] if c.get("op") == "any")


def test_only_things_you_can_eat_drink_or_take_are_used_up():
    from graph_ops import check_condition

    world = FakeWorld({
        "Cash3": {"item_kind": "cash", "value": 1},
        "Plank1": {"item_kind": "plank", "value": 2},
        "Axe": {"item_kind": "tool", "value": 5},
        "Bread1": {"item_kind": "food", "value": 10},
        "Stew": {"item_kind": "meal"},
        "Water1": {"item_kind": "water", "hydration": 35},
        "Kale2": {"item_kind": "produce", "satiety": 5},
        "Herbs": {"item_kind": "medicine", "cure_power": 30},
        "Potion": {"value": 60},
    })
    rule = _consumable_rule()
    for item in ("Bread1", "Stew", "Water1", "Kale2", "Herbs", "Potion"):
        ok, why = check_condition(world, rule, {"c": "Ada", "i": item})
        assert ok, (item, why)
    for item in ("Cash3", "Plank1", "Axe"):
        ok, why = check_condition(world, rule, {"c": "Ada", "i": item})
        assert not ok and why == f"{item} can't be eaten, drunk or taken as medicine", (item, why)
