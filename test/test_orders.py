"""买东西：回话里答应 + 价钱 → 一笔约定（先付钱、再交货，见 test_deals.py）（不依赖 Neo4j）。
还有交互菜单的说法：「Buy a bowl of stew (1 cash)」，不是「Use Cash on Counter」。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("agent", "actions"):
    sys.path.insert(0, str(ROOT / sub))

import dialogue_service as ds  # noqa: E402


class _Memory:
    def __init__(self):
        self.notes = []

    def add(self, who, text, **meta):
        self.notes.append((who, text))


class _World:
    def run_query(self, query, **params):
        return []


# ---------- 回话里的价钱 ----------

def test_price_is_a_whole_number_of_cash_or_free():
    assert [ds.promise_price(x) for x in (1, "1", "2 cash", None, "", "free", -3, 500)] == [1, 1, 2, 0, 0, 0, 0, 99]


def test_price_only_counts_with_something_promised():
    assert ds._parse_heart_extras({"promise": "bowl of stew", "price": 1}) == \
        {"promise": "bowl_of_stew", "price": 1}
    assert "price" not in ds._parse_heart_extras({"promise": "", "price": 2})
    assert "price" not in ds._parse_heart_extras({"promise": "bowl of stew", "price": 0})


def test_the_prompt_asks_for_the_price_paid_up_front():
    assert '"price"' in ds.PROMISE_NOTE and "pay you right away" in ds.PROMISE_NOTE


# ---------- 回话里填的 → 约定的条款（怎么记、先付、退钱见 test_deals.py） ----------

def test_an_order_is_pay_first_then_give():
    terms = ds.reply_terms(None, {"promise": "bowl_of_stew", "price": 1}, "Traveller", "Ren")
    assert [(t["kind"], t["by"], t["for"], t["step"]) for t in terms] == [
        ("pay", "Traveller", "Ren", 1), ("give", "Ren", "Traveller", 2)]
    assert terms[0]["cash"] == 1 and terms[1]["what"] == "bowl_of_stew"


def test_a_free_promise_and_a_deed_are_one_step():
    terms = ds.reply_terms(None, {"promise": "water", "will_do": [{"do": "go", "what": "market"}]}, "Traveller", "Ren")
    assert [(t["kind"], t["step"]) for t in terms] == [("give", 1), ("do", 1)]


def test_a_price_alone_is_no_deal():
    assert ds.reply_terms(None, {"price": 2}, "Traveller", "Ren") == []


# ---------- 说法对到东西 ----------

def test_the_whole_name_picks_the_thing():
    from goal_planner import item_kind_of

    assert item_kind_of(None, "bowl of stew") == "food"
    assert item_kind_of(None, "bowl_of_stew") == "food"
    assert item_kind_of(None, "BowlOfStew") == "food"
    assert item_kind_of(None, "stew pot") == "dish"


# ---------- 交互菜单的说法 ----------

def _inter(tool, target, ops, *, consume=None, label="", kind=""):
    from world_interactions import WorldInteraction

    return WorldInteraction(tool=tool, target=target, ops=ops, consume=consume, label=label, tool_kind=kind)


BUY = [
    {"op": "add_prop", "entity": "@target", "label": "Item", "prop": "stock", "delta": -1},
    {"op": "unlink", "a": "@actor", "a_label": "Person", "b": "@tool", "b_label": "Item", "rel": "HAS_ITEM"},
    {"op": "link", "a": "@target.owner", "a_label": "Person", "b": "@tool", "b_label": "Item", "rel": "HAS_ITEM"},
    {"op": "spawn_item", "archetype": "bowl_of_stew", "held_by": "@actor"},
]


def test_paying_cash_for_a_new_thing_reads_as_buying_it():
    from world_interactions import use_label

    assert use_label(_inter("Cash_13", "Counter", BUY, consume=False, kind="cash")) == "Buy a bowl of stew (1 cash)"
    assert use_label(_inter("Shell_2", "Counter", BUY, consume=False, kind="shell")) == \
        "Trade shell for a bowl of stew"


def test_using_up_a_thing_to_fill_a_target_reads_as_putting_it_there():
    from world_interactions import use_label

    fill = [{"op": "add_prop", "entity": "@target", "label": "Item", "prop": "stock", "delta": 4},
            {"op": "delete_entity", "entity": "@tool", "label": "Item"}]
    assert use_label(_inter("StewPot", "Counter", fill, consume=True)) == "Put the stew pot on the counter"


def test_unclear_uses_keep_the_old_wording_and_authored_labels_win():
    from world_interactions import use_label

    unlock = [{"op": "set_prop", "entity": "@target", "label": "Item", "prop": "locked", "value": False}]
    heal = [{"op": "add_prop", "entity": "@target", "label": "Person", "prop": "hp", "delta": 5},
            {"op": "delete_entity", "entity": "@tool", "label": "Item"}]
    assert use_label(_inter("Key", "Door", unlock)) == ""
    assert use_label(_inter("Bandage", "Ada", heal, consume=True)) == ""
    assert use_label(_inter("Cash_1", "Counter", BUY, kind="cash", label="Order a bowl")) == "Order a bowl"


def test_the_catalog_sends_the_labels_to_the_client():
    import world_interactions as wi

    before = wi.list_interactions()
    try:
        wi.set_interactions([_inter("Cash_13", "Counter", BUY, consume=False, kind="cash"),
                             _inter("Key", "Door", [{"op": "set_prop", "entity": "@target", "prop": "locked"}])])
        cat = wi.use_on_catalog()
        assert cat["Counter"]["label_by_tool"] == {"Cash_13": "Buy a bowl of stew (1 cash)"}
        assert cat["Door"]["label_by_tool"] == {}
    finally:
        wi.set_interactions(before)


def test_diner_content_names_its_uses():
    import json

    cash = json.loads((ROOT / "content/diner/archetypes/cash.json").read_text(encoding="utf-8"))
    pot = json.loads((ROOT / "content/diner/archetypes/stew_pot.json").read_text(encoding="utf-8"))
    labels = {e["target"]: e.get("label") for e in cash["effects_on"]}
    assert labels["kind:diner_counter"] == "Buy a bowl of stew (1 cash)"
    assert pot["effects_on"][0]["label"] == "Put the pot of stew on the counter"


# ---------- 点「stew」也落得成一单 ----------

def test_a_kind_from_content_is_known_even_with_none_in_the_world():
    """一碗刚吃完、世界里眼下一碗都没有：food 还是能答应的东西（内容里 bowl_of_stew 的种类）。"""
    from job_board import known_kind

    assert known_kind(_World(), "food") is True
    assert known_kind(_World(), "no_such_kind_anywhere") is False


def test_an_ambiguous_food_word_means_the_edible_one(monkeypatch):
    """"stew"：一碗（food，能吃）和一锅（dish，给柜台补货）都沾边 → 点菜要的是一碗。"""
    import content
    import goal_planner

    specs = {
        "bowl_of_stew": {"name": "BowlOfStew", "item_kind": "food", "props": {"satiety": 45}},
        "stew_pot": {"name": "StewPot", "item_kind": "dish", "description": "A full pot of stew"},
        "lantern": {"name": "Lantern", "item_kind": "light"},
    }

    class _C:
        archetypes = specs

    monkeypatch.setattr(content, "get_content", lambda: _C())
    assert goal_planner.item_kind_of(None, "stew") == "food"
    assert goal_planner.item_kind_of(None, "some hot stew") == "food"
    # 每个词都对上名字的那种优先：一锅就是一锅
    assert goal_planner.item_kind_of(None, "pot of stew") == "dish"
    assert goal_planner.item_kind_of(None, "stew pot") == "dish"
    # 「我手上有 X」的严格查法不替人猜
    assert goal_planner.item_kind_of(None, "stew", descriptions=False) is None


def test_two_edible_kinds_stay_ambiguous(monkeypatch):
    import content
    import goal_planner

    class _C:
        archetypes = {
            "fish_stew": {"name": "FishStew", "item_kind": "meal", "props": {"satiety": 30}},
            "bowl_of_stew": {"name": "BowlOfStew", "item_kind": "food", "props": {"satiety": 45}},
        }

    monkeypatch.setattr(content, "get_content", lambda: _C())
    assert goal_planner.item_kind_of(None, "stew") is None


# ---------- 卖东西的人知道就近能买到 ----------

def test_the_seller_is_told_what_can_be_bought_where_they_stand(monkeypatch):
    import world_interactions as wi

    class _Here(_World):
        def run_query(self, query, **params):
            if "LOCATED_AT" in query:
                return [{"l": "Diner"}]
            return []

    monkeypatch.setattr(wi, "list_interactions", lambda: [
        _inter("Cash_13", "Counter", BUY, consume=False, kind="cash"),
        _inter("Cash_14", "Counter", BUY, consume=False, kind="cash"),  # 同一样不重复说
        _inter("Cash_15", "Stall", BUY, consume=False, kind="cash"),
        _inter("Key", "Door", [{"op": "set_prop", "entity": "@target", "prop": "locked"}]),
    ])
    monkeypatch.setattr(wi, "target_location", lambda world, t: {"Counter": "Diner", "Stall": "Market"}.get(t))
    lines = ds.on_sale_here(_Here(), "Ren")
    assert lines == ["Here at Diner: buy a bowl of stew (1 cash) at the Counter."]


def test_nothing_on_sale_says_nothing(monkeypatch):
    import world_interactions as wi

    monkeypatch.setattr(wi, "list_interactions", lambda: [])
    assert ds.on_sale_here(_World(), "Ren") == []


