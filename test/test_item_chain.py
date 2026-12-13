"""通用获取链规划（不依赖 Neo4j）：在 WorldView 快照上反推工具 / 合成链。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from item_chain import (  # noqa: E402
    ItemInfo,
    Recipe,
    WorldView,
    describe_recipes,
    plan_obtain,
    plan_use_on,
    plan_use_self,
    tool_options,
)


def _town() -> WorldView:
    adj = {
        "TownSquare": ["Market", "Tavern", "Warehouse"],
        "Market": ["TownSquare"],
        "Tavern": ["TownSquare"],
        "Warehouse": ["TownSquare", "Farm"],
        "Farm": ["Warehouse"],
    }
    items = {
        "Stove": ItemInfo("Stove", "stove", False, "Tavern",
                          props={"accepts_from": '["kind:ingredient"]'}),
        "OrderBoard": ItemInfo("OrderBoard", "counter", False, "Tavern",
                               props={"accepts_from": '["kind:coin", "kind:meal"]', "orders": 1}),
        "MarketStall": ItemInfo("MarketStall", "stall", False, "Market",
                                props={"accepts_from": '["kind:coin", "kind:crate"]', "stock": 0}),
        "Vegetable1": ItemInfo("Vegetable1", "ingredient", True, "Farm"),
        "Crate1": ItemInfo("Crate1", "crate", True, "Warehouse"),
        "Coin1": ItemInfo("Coin1", "coin", True, None, holder="Tilda"),
    }
    stock_ok = [{"op": "prop_gte", "entity": "@target", "prop": "stock", "value": 1}]
    recipes = [
        Recipe("Vegetable1", "Stove", produces=["meal"], consumes=True),
        Recipe("Crate1", "MarketStall", consumes=True),
        Recipe("Coin1", "OrderBoard", consumes=True),
        Recipe("Coin1", "MarketStall", preconditions=stock_ok, produces=["food"], consumes=True),
    ]
    return WorldView(
        adjacency=adj,
        items=items,
        person_loc={"Bruno": "Tavern", "Mira": "Market", "Tilda": "Tavern"},
        recipes=recipes,
    )


def test_cook_crafts_meal_then_serves():
    steps, err = plan_use_on(_town(), "Bruno", "OrderBoard", prefer_kind="meal")
    assert steps is not None, err
    names = [s[0] for s in steps]
    assert ("pick_up", ["Bruno", "Vegetable1", "Farm"]) in steps
    assert ("use_on", ["Bruno", "Vegetable1", "Stove", "Tavern", "Tavern"]) in steps
    assert steps[-1] == ("use_on", ["Bruno", "kind:meal", "OrderBoard", "Tavern", "Tavern"])
    assert names.index("pick_up") < names.index("use_on")


def test_merchant_restocks_from_warehouse():
    steps, err = plan_use_on(_town(), "Mira", "MarketStall", prefer_kind="crate")
    assert steps is not None, err
    assert steps[0] == ("move", ["Mira", "Market", "TownSquare"])
    assert ("pick_up", ["Mira", "Crate1", "Warehouse"]) in steps
    assert steps[-1] == ("use_on", ["Mira", "Crate1", "MarketStall", "Market", "Market"])


def test_customer_uses_held_coin_without_walking():
    steps, err = plan_use_on(_town(), "Tilda", "OrderBoard", prefer_kind="coin")
    assert steps == [("use_on", ["Tilda", "Coin1", "OrderBoard", "Tavern", "Tavern"])], err


def test_preconditions_block_sold_out_stall():
    steps, err = plan_use_on(_town(), "Tilda", "MarketStall", prefer_kind="coin")
    assert steps is None and err


def test_obtain_kind_by_crafting_and_use_self_needs_holding():
    steps, err = plan_obtain(_town(), "Bruno", "kind:meal")
    assert steps is not None, err
    assert steps[-1][0] == "use_on" and steps[-1][1][2] == "Stove"
    steps, _ = plan_use_self(_town(), "Tilda", "kind:meal")
    assert steps is None


def test_use_self_can_craft_when_allowed():
    steps, err = plan_use_self(_town(), "Bruno", "kind:meal", craft=True)
    assert steps is not None, err
    names = [s[0] for s in steps]
    assert "use_on" in names and steps[-1][1] == ["Bruno", "kind:meal"]


def test_describe_recipes_is_generic():
    lines = describe_recipes(_town())
    assert any("ingredient on Stove" in ln and "meal" in ln for ln in lines)


if __name__ == "__main__":
    for fn in list(globals().values()):
        if callable(fn) and getattr(fn, "__name__", "").startswith("test_"):
            fn()
    print("ok")


# ---------- 执行时把 kind:<类> 绑到真的那件 ----------

class _Things:
    """够 resolve_step_args 用：Kai 手上两颗甘蓝；脚下地上三根木头。"""

    held = {"Kai": ["Kale1", "Kale2"]}
    ground = ["Log1", "Log2", "Log3"]

    def run_query(self, q, **k):
        kind, skip = k["k"], set(k["skip"])
        if "HAS_ITEM]->(i:Item)" in q and "LOCATED_AT" not in q:
            pool = [i for i in self.held.get(k["n"], []) if i.lower().startswith(kind)]
        else:
            pool = [i for i in self.ground if i.lower().startswith(kind)]
        return [{"name": i} for i in pool if i not in skip][:1]


def test_kind_placeholders_bind_by_where_the_action_takes_them():
    from item_chain import resolve_step_args

    w = _Things()
    # pick_up 的东西从地上来；use_on 先看手上
    assert resolve_step_args(w, "Kai", ["Kai", "kind:log", "Forest"], "pick_up") == ["Kai", "Log1", "Forest"]
    assert resolve_step_args(w, "Kai", ["Kai", "kind:kale", "Site"], "use_on")[1] == "Kale1"
    # 一步里两个同类占位：两件不同的
    assert resolve_step_args(w, "Kai", ["Kai", "kind:kale", "kind:kale", "Cottage"], "craft_kale_stew") == \
        ["Kai", "Kale1", "Kale2", "Cottage"]
    # 没有就留着占位（预检查会说找不到）
    assert resolve_step_args(w, "Kai", ["Kai", "kind:fish", "Forest"], "pick_up")[1] == "kind:fish"


def test_an_alert_names_the_change_and_the_planner_picks_the_tool():
    """告警只说「orders 要减下去」：能做到的是饭（effects_on 把 orders 减 1），不是硬币（加 1）。"""
    view = _town()
    view.recipes = [
        Recipe("Vegetable1", "Stove", produces=["meal"], consumes=True),
        Recipe("Coin1", "OrderBoard", consumes=True,
               ops=[{"op": "add_prop", "entity": "@target", "prop": "orders", "delta": 1}]),
        Recipe("Crate1", "MarketStall", consumes=True,
               ops=[{"op": "add_prop", "entity": "@target", "prop": "stock", "delta": 3}]),
    ]
    import item_chain

    real = item_chain._kind_moves
    item_chain._kind_moves = lambda kind, target, tkind, want: kind == "meal" and want == ("orders", "down")
    try:
        assert tool_options(view, "OrderBoard", want=("orders", "down")) == ["kind:meal"]
        assert tool_options(view, "OrderBoard", want=("orders", "up")) == ["Coin1", "kind:coin"]
        steps, err = plan_use_on(view, "Bruno", "OrderBoard", want=("orders", "down"))
        assert steps is not None, err
        assert steps[-1] == ("use_on", ["Bruno", "kind:meal", "OrderBoard", "Tavern", "Tavern"])
        # 货摊缺货：想把 stock 调高 → 一箱货
        assert tool_options(view, "MarketStall", want=("stock", "up")) == ["Crate1", "kind:crate"]
        assert tool_options(view, "MarketStall", want=("stock", "down")) == []
    finally:
        item_chain._kind_moves = real


def test_alert_conditions_turn_into_the_change_wanted():
    from item_scripts import wanted_change

    assert wanted_change({"prop_lte": ["fuel", 0]}) == {"prop": "fuel", "dir": "up"}
    assert wanted_change({"prop_gt": ["need_log", 0]}) == {"prop": "need_log", "dir": "down"}
    assert wanted_change({"prop_false": "lit"}) == {"prop": "lit", "dir": "up"}
    assert wanted_change({}) is None


def test_kind_placeholders_can_share_one_stack():
    """成叠的（钞票，agent/stacks.py）：一叠 3 张能绑两个占位；一张的那叠只够绑一个。"""
    from item_chain import resolve_step_args

    class Wallet:
        def __init__(self, units):
            self.units = units

        def run_query(self, q, **k):
            return [{"name": "Cash", "units": self.units}] if "Cash" not in k["skip"] else []

    assert resolve_step_args(Wallet(3), "Kai", ["Kai", "kind:cash", "kind:cash", "Stall"], "use_on") == \
        ["Kai", "Cash", "Cash", "Stall"]
    assert resolve_step_args(Wallet(1), "Kai", ["Kai", "kind:cash", "kind:cash", "Stall"], "use_on") == \
        ["Kai", "Cash", "kind:cash", "Stall"]
