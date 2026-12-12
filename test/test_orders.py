"""跟店员点菜：对话里答应 + 价钱 → 一份带价钱的交货委托，交到手上时买的人付钱（不依赖 Neo4j）。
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


def test_the_prompt_asks_for_the_price_and_payment_on_handover():
    assert '"price"' in ds.PROMISE_NOTE and "hand it over" in ds.PROMISE_NOTE


# ---------- 记成一份带价钱的委托 ----------

def _keep(monkeypatch, dialogue, *, handed=False, paid=None):
    import combat
    import job_board
    import money
    import todos

    added = []

    def _add(world, who, for_whom, what, *, now, why="", source="asked", pay=0):
        todo = {"type": "deliver", "for": for_whom, "kind": "food", "what": what}
        if pay:
            todo["pay"] = pay
        added.append(todo)
        return todo

    monkeypatch.setattr(todos, "add", _add)
    monkeypatch.setattr(combat, "now", lambda world: 10.0)
    monkeypatch.setattr(job_board, "known_kind", lambda world, kind: True)
    monkeypatch.setattr(ds, "_handed_over_already", lambda world, d, to, kind: handed)
    payments = []

    def _pay(world, frm, to, n):
        payments.append((frm, to, n))
        return n if paid is None else paid

    monkeypatch.setattr(money, "pay", _pay)
    memory = _Memory()
    ds._keep_promise(_World(), memory, dialogue, "Traveller", "Ren", "Diner")
    return added, payments, memory


def test_an_order_becomes_a_delivery_the_buyer_pays_for_on_handover(monkeypatch):
    dialogue = {"promise": "bowl_of_stew", "price": 1}
    added, payments, memory = _keep(monkeypatch, dialogue)
    assert added == [{"type": "deliver", "for": "Traveller", "kind": "food", "what": "bowl_of_stew", "pay": 1}]
    assert payments == []  # 还没交货：不先收钱
    assert dialogue["order"] == {"what": "bowl_of_stew", "price": 1, "from": "Ren"}
    assert "Order placed: Ren will bring Traveller the bowl of stew, 1 cash on handover" in dialogue["aside"]
    said = dict(memory.notes)
    assert "for 1 cash" in said["Ren"] and "I pay when I get it" in said["Traveller"]


def test_one_price_for_the_whole_order(monkeypatch):
    added, _, _ = _keep(monkeypatch, {"promise": "bowl_of_stew, water", "price": 2})
    assert [t.get("pay") for t in added] == [2, None]


def test_a_free_promise_stays_a_plain_promise(monkeypatch):
    dialogue = {"promise": "water"}
    added, payments, memory = _keep(monkeypatch, dialogue)
    assert "pay" not in added[0] and "order" not in dialogue and "aside" not in dialogue
    assert all("cash" not in text for _, text in memory.notes)


def test_handed_over_in_the_same_reply_is_paid_on_the_spot(monkeypatch):
    dialogue = {"promise": "bowl_of_stew", "price": 1, "aside": "Ren handed BowlOfStew to Traveller"}
    added, payments, memory = _keep(monkeypatch, dialogue, handed=True)
    assert added == [] and payments == [("Traveller", "Ren", 1)]
    assert dialogue["order"]["paid"] == 1
    assert dialogue["aside"] == "Ren handed BowlOfStew to Traveller; Traveller paid Ren 1 cash for the bowl of stew"
    assert ("Traveller", "I paid Ren 1 cash for bowl_of_stew at Diner.") in memory.notes


def test_short_of_cash_pays_what_they_have(monkeypatch):
    dialogue = {"promise": "bowl_of_stew", "price": 2}
    _, _, memory = _keep(monkeypatch, dialogue, handed=True, paid=1)
    assert ("Ren", "Traveller paid me 1 cash of the 2 agreed for bowl_of_stew at Diner.") in memory.notes


# ---------- 待办 / 契约上的价钱 ----------

def test_todo_carries_the_price(monkeypatch):
    import job_board
    import todos

    saved = {}
    monkeypatch.setattr(todos, "_kind", lambda world, word: "food")
    monkeypatch.setattr(todos, "_held", lambda world, who, kind: 0)
    monkeypatch.setattr(todos, "load", lambda world, who: [])
    monkeypatch.setattr(todos, "save", lambda world, who, items: saved.setdefault(who, items))
    monkeypatch.setattr(job_board, "known_kind", lambda world, kind: True)
    monkeypatch.setattr(job_board, "offer_for", lambda world, who, kind: None)
    todo = todos.add(None, "Ren", "Traveller", "bowl_of_stew", now=1.0, source="promise", pay=1)
    assert todo["pay"] == 1 and saved["Ren"] == [todo]
    free = todos.add(None, "Ren", "Traveller", "water", now=1.0)
    assert "pay" not in free


def test_the_buyer_sees_they_pay_on_handover(monkeypatch):
    import contracts
    import todos

    monkeypatch.setattr(contracts, "owed_to", lambda world, me: [
        {"type": "deliver", "owed_by": "Ren", "for": "Traveller", "what": "bowl_of_stew", "pay": 1, "status": "open"},
    ])
    monkeypatch.setattr(todos, "_deliver_progress", lambda t: "not yet")
    line = todos.owed_lines(None, "Traveller")[0]
    assert "Ren promised to get you bowl_of_stew, you pay 1 cash when you get it" in line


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
    assert lines == ["Here at Diner: buy a bowl of stew (1 cash) at the Counter. If someone orders that from you, "
                     "you can buy one yourself and hand it over; they pay you when they get it."]


def test_nothing_on_sale_says_nothing(monkeypatch):
    import world_interactions as wi

    monkeypatch.setattr(wi, "list_interactions", lambda: [])
    assert ds.on_sale_here(_World(), "Ren") == []
