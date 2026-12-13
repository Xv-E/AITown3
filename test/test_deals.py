"""约定 = 一串条款：谁给谁什么、做什么、借什么、准拿什么，有先有后；办成一条往前走一步，有人不办整笔作废、退钱还东西。
（不依赖 Neo4j：存取、钱、待办都换成内存里的。）"""

from __future__ import annotations

import pytest

import deals


class _Store:
    """内存里的世界：约定、钱、待办、ENTRUSTED、还回去的东西。"""

    def __init__(self, monkeypatch, cash=None):
        import money
        import stacks
        import todos

        self.deals, self.cash, self.todos = {}, dict(cash or {"Traveller": 10, "Ren": 0}), {}
        self.entrusted, self.returned, self.closed = [], [], []
        monkeypatch.setattr(deals, "save", lambda world, d: self.deals.__setitem__(d["id"], d))
        monkeypatch.setattr(deals, "load", lambda world, i: self.deals.get(i))
        monkeypatch.setattr(deals, "_owned", lambda world, owner, what, count: [f"{what}_of_{owner}"])
        monkeypatch.setattr(deals, "_release", lambda world, d: self.entrusted.clear())
        monkeypatch.setattr(deals, "_entrust", self._entrust)
        monkeypatch.setattr(money, "have", lambda world, who: self.cash.get(who, 0))
        monkeypatch.setattr(money, "pay", self._pay)
        monkeypatch.setattr(stacks, "move_units", lambda world, frm, to, kind, n, **k: self.returned.append(
            (frm, to, kind, n)) or n)
        monkeypatch.setattr(todos, "_kind", lambda world, w: w)
        monkeypatch.setattr(todos, "task_goal", lambda world, who, do, what: (
            {"goal": "Perform action", "target_entity": do, "args": [what]}, f"{do} {what}"))
        monkeypatch.setattr(todos, "add", self._add)
        monkeypatch.setattr(todos, "add_task", self._add_task)
        monkeypatch.setattr(todos, "set_waiting", self._wait)
        monkeypatch.setattr(todos, "close", lambda world, who, k, status="cancelled": self.closed.append((who, k, status)))
        monkeypatch.setattr(todos, "key", lambda t: (f"task|{t['for']}|{t.get('text')}|{t['deal']}#{t['term']}"
                                                      if t["type"] == "task"
                                                      else f"{t['for']}|{t['kind']}|{t['deal']}#{t['term']}"))

    def _entrust(self, world, deal):
        for t in deal["terms"]:
            if t["kind"] in ("lend", "let_take"):
                t["items"] = [f"{t['what']}_of_{t['by']}"]
                self.entrusted.append((t["items"][0], t["for"]))

    def _pay(self, world, frm, to, n):
        n = min(n, self.cash.get(frm, 0))
        self.cash[frm] = self.cash.get(frm, 0) - n
        self.cash[to] = self.cash.get(to, 0) + n
        return n

    def _add(self, world, who, for_whom, what, *, now, why="", source="", extra=None, pay=0):
        t = {"type": "deliver", "for": for_whom, "kind": what, "what": what, **(extra or {})}
        self.todos[(who, f"{for_whom}|{what}|{t['deal']}#{t['term']}")] = t
        return t

    def _add_task(self, world, who, for_whom, goal, *, now, text_="", why="", source="", extra=None):
        t = {"type": "task", "for": for_whom, "goal": goal, "text": text_, **(extra or {})}
        self.todos[(who, f"task|{for_whom}|{text_}|{t['deal']}#{t['term']}")] = t
        return t

    def _wait(self, world, who, key, waiting):
        for (w, k), t in self.todos.items():
            if w == who and k == key:
                t["waiting"] = waiting

    def todo(self, who, n):
        return next(t for (w, _), t in self.todos.items() if w == who and t.get("term") == n)

    def deal(self):
        (d,) = self.deals.values()
        return d


def _make(store, terms, **kw):
    return deals.make(None, ("Traveller", "Ren"), terms, now=5.0, location="Diner", **kw)


T = deals.term


# ---------- 买一碗汤：先付钱，再给汤 ----------

def test_buying_pays_first_and_then_the_seller_owes_the_bowl(monkeypatch):
    store = _Store(monkeypatch)
    deal, note = _make(store, [T("pay", "Traveller", "Ren", cash=1, step=1),
                               T("give", "Ren", "Traveller", what="bowl_of_stew", step=2)])
    assert store.cash == {"Traveller": 9, "Ren": 1}
    assert note == ("Deal: Traveller pays Ren 1 cash (done) → Ren gives Traveller bowl of stew; "
                    "Traveller paid Ren 1 cash")
    bowl = store.todo("Ren", 1)
    assert bowl["deal"] == deal["id"] and not bowl.get("waiting")  # 钱付了：轮到她
    deals.on_settled(None, "Ren", dict(bowl, given="BowlOfStew"), "kept")
    assert store.deal()["status"] == "done"


def test_no_cash_no_deal(monkeypatch):
    store = _Store(monkeypatch, cash={"Traveller": 0})
    deal, why = _make(store, [T("pay", "Traveller", "Ren", cash=1, step=1),
                              T("give", "Ren", "Traveller", what="bowl_of_stew", step=2)])
    assert deal is None and why == "Traveller can't pay the 1 cash" and store.todos == {}


def test_paying_after_the_handover(monkeypatch):
    store = _Store(monkeypatch)
    _make(store, [T("give", "Ren", "Traveller", what="bowl_of_stew", step=1),
                  T("pay", "Traveller", "Ren", cash=2, step=2)])
    assert store.cash["Ren"] == 0  # 还没交货：不付
    deals.on_settled(None, "Ren", dict(store.todo("Ren", 0), given="BowlOfStew"), "kept")
    assert store.cash == {"Traveller": 8, "Ren": 2} and store.deal()["status"] == "done"


# ---------- 帮我炖：我先把 produce 给你，你再给我一锅 ----------

def test_the_cook_waits_for_the_produce(monkeypatch):
    store = _Store(monkeypatch)
    _make(store, [T("give", "Traveller", "Ren", what="produce", count=2, step=1),
                  T("give", "Ren", "Traveller", what="stew_pot", step=2)])
    pot = store.todo("Ren", 1)
    assert pot["waiting"] == "first Traveller gives Ren 2 produce"
    deals.on_settled(None, "Traveller", dict(store.todo("Traveller", 0), given="Produce2"), "kept")
    assert pot["waiting"] == ""  # 材料到了：轮到她
    deals.on_settled(None, "Ren", dict(pot, given="StewPot1"), "kept")
    assert store.deal()["status"] == "done"


# ---------- 帮我读信：借给你、你读、你还 ----------

def test_lending_adds_the_return_after_the_use(monkeypatch):
    store = _Store(monkeypatch)
    deal, note = _make(store, [T("lend", "Traveller", "Ren", what="letter", step=1),
                               T("do", "Ren", "Traveller", do={"do": "read", "what": "letter"}, step=2)])
    kinds = [(t["kind"], t["by"], t["step"]) for t in deal["terms"]]
    assert kinds == [("lend", "Traveller", 1), ("do", "Ren", 2), ("give", "Ren", 3)]
    assert deal["terms"][2]["returns"] is True
    assert store.entrusted == [("letter_of_Traveller", "Ren")]  # 拿着不算偷、交过去还是他的（规则读）
    assert "Ren gives back Traveller letter" in note
    deals.on_settled(None, "Traveller", dict(store.todo("Traveller", 0), given="Letter"), "kept")
    deals.on_settled(None, "Ren", store.todo("Ren", 1), "kept")
    assert store.todo("Ren", 2)["waiting"] == ""
    deals.on_settled(None, "Ren", dict(store.todo("Ren", 2), given="Letter"), "kept")
    assert store.deal()["status"] == "done" and store.entrusted == []


def test_letting_someone_take_is_done_at_once(monkeypatch):
    store = _Store(monkeypatch)
    deal, _ = _make(store, [T("let_take", "Traveller", "Ren", what="produce", count=2, step=1),
                            T("give", "Ren", "Traveller", what="stew_pot", step=2)])
    assert deal["terms"][0]["state"] == "done" and store.entrusted == [("produce_of_Traveller", "Ren")]
    assert not store.todo("Ren", 1).get("waiting")


# ---------- 有人不办：整笔作废 ----------

def test_dropping_your_part_gives_the_money_back_and_cancels_the_rest(monkeypatch):
    store = _Store(monkeypatch)
    _make(store, [T("pay", "Traveller", "Ren", cash=1, step=1),
                  T("give", "Ren", "Traveller", what="bowl_of_stew", step=2),
                  T("do", "Ren", "Traveller", do={"do": "go", "what": "market"}, step=2)])
    notes = deals.on_settled(None, "Ren", store.todo("Ren", 1), "dropped")
    assert store.cash == {"Traveller": 10, "Ren": 0}
    assert notes == ["The deal is off (Ren didn't keep their part)", "Ren gave Traveller back 1 cash"]
    assert [(w, s) for w, _, s in store.closed] == [("Ren", "cancelled")]  # 另一条也撤掉（报来的那条由调用方拿掉）
    assert store.deal()["status"] == "broken"


def test_things_handed_over_go_back_when_the_cook_gives_up(monkeypatch):
    store = _Store(monkeypatch)
    _make(store, [T("give", "Traveller", "Ren", what="produce", count=2, step=1),
                  T("give", "Ren", "Traveller", what="stew_pot", step=2)])
    deals.on_settled(None, "Traveller", dict(store.todo("Traveller", 0), given="Produce2"), "kept")
    notes = deals.on_settled(None, "Ren", store.todo("Ren", 1), "dropped")
    assert store.returned == [("Ren", "Traveller", "produce", 2)]
    assert "Ren gave Traveller back the produce" in notes


def test_getting_it_elsewhere_ends_the_deal_without_blame(monkeypatch):
    store = _Store(monkeypatch)
    _make(store, [T("pay", "Traveller", "Ren", cash=1, step=1),
                  T("give", "Ren", "Traveller", what="bowl_of_stew", step=2)])
    notes = deals.on_settled(None, "Ren", store.todo("Ren", 1), "kept")  # 没有 given：对方自己弄到了
    assert notes[0] == "The deal is off (the deal is no longer needed)" and store.cash["Traveller"] == 10


def test_a_term_already_done_in_the_reply_is_not_owed(monkeypatch):
    store = _Store(monkeypatch)
    give = T("give", "Ren", "Traveller", what="bowl_of_stew", step=2)
    give.update(state="done", given="BowlOfStew")
    deal, _ = _make(store, [T("pay", "Traveller", "Ren", cash=1, step=1), give])
    assert store.todos == {} and deal["status"] == "done" and store.cash["Ren"] == 1


def test_nothing_but_money_is_no_deal(monkeypatch):
    _Store(monkeypatch)
    assert deals.make(None, ("Traveller", "Ren"), [T("pay", "Traveller", "Ren", cash=1)], now=0)[0] is None
    assert deals.make(None, ("Traveller", "Ren"), [T("give", "Oskar", "Ren", what="x")], now=0)[0] is None


# ---------- 待办这边 ----------

def test_a_waiting_term_is_not_a_candidate_and_shows_what_it_waits_for():
    import todos

    t = {"type": "deliver", "for": "Traveller", "kind": "stew_pot", "what": "stew_pot", "deal": "d1", "term": 1,
         "waiting": "first Traveller gives Ren 2 produce", "since": 0}
    assert not todos.doable_now(t)
    assert todos.key(t) == "Traveller|stew_pot|d1#1"


def test_settling_a_deal_term_reports_to_the_deal(monkeypatch):
    import rulebook
    import todos

    seen = []
    monkeypatch.setattr(rulebook, "happen", lambda *a, **k: {})
    monkeypatch.setattr(deals, "on_settled", lambda world, who, todo, outcome: seen.append((who, outcome)) or ["n"])
    todo = {"type": "deliver", "for": "Traveller", "kind": "food", "deal": "d1", "term": 1}
    assert todos.settle(None, "Ren", todo, "dropped") == ["n"] and seen == [("Ren", "dropped")]


# ---------- 真的库：约定、契约节点、ENTRUSTED、规则都在 Neo4j 里走一遍（会清空库） ----------

@pytest.fixture
def town(world, monkeypatch):
    pytest.importorskip("pyswip")
    import money

    monkeypatch.delenv("AITOWN_CONTENT_PACKS", raising=False)
    world.run_query("MATCH (n) DETACH DELETE n")
    world.run_query(
        "CREATE (d:Location {name: 'Diner'}), "
        "(t:Person {name: 'Traveller', is_player: true, role: 'player', hp: 50})-[:LOCATED_AT]->(d), "
        "(r:Person {name: 'Ren', role: 'npc', hp: 50})-[:LOCATED_AT]->(d), "
        "(t)-[:HAS_ITEM]->(l:Item {name: 'Letter1', item_kind: 'letter', archetype: 'letter', portable: true}), "
        "(t)-[:OWNS]->(l), "
        "(t)-[:HAS_ITEM]->(p:Item {name: 'Produce1', item_kind: 'produce', archetype: 'produce', portable: true}), "
        "(t)-[:OWNS]->(p), "
        "(r)-[:HAS_ITEM]->(:Item {name: 'Spoon1', item_kind: 'spoon', archetype: 'spoon', portable: true})"
    )
    money.mint(world, "Traveller", 5)
    world.invalidate_cache() if hasattr(world, "invalidate_cache") else None
    return world


def _deal_row(world):
    rows = world.run_query("MATCH (c:Contract {kind: 'deal'}) RETURN c.status AS s, c.data AS d")
    import json as _json

    return rows[0]["s"], _json.loads(rows[0]["d"])


def _promise_wants(world):
    import rulebook

    return [g for g in rulebook.want(world, "Ren") if g.get("source") == "promise"]


def test_real_purchase_refunded_when_dropped(town):
    import money
    import todos

    deal, _ = deals.make(town, ("Traveller", "Ren"), [T("pay", "Traveller", "Ren", cash=2, step=1),
                                                     T("give", "Ren", "Traveller", what="spoon", step=2)], now=1.0)
    assert deal is not None and (money.have(town, "Traveller"), money.have(town, "Ren")) == (3, 2)
    (todo,) = todos.load(town, "Ren")
    assert todo["deal"] == deal["id"] and not todo.get("waiting")
    assert _promise_wants(town)  # 钱付了：规则让她去办
    t, _ = todos.drop(town, "Ren", ["1"])
    notes = todos.settle(town, "Ren", t, "dropped")
    assert "Ren gave Traveller back 2 cash" in notes
    assert (money.have(town, "Traveller"), money.have(town, "Ren")) == (5, 0)
    assert _deal_row(town)[0] == "broken" and todos.load(town, "Ren") == []


def test_real_cook_waits_for_the_produce_then_the_rules_send_her(town):
    import job_board
    import todos

    deals.make(town, ("Traveller", "Ren"), [T("give", "Traveller", "Ren", what="produce", step=1),
                                           T("give", "Ren", "Traveller", what="spoon", step=2)], now=1.0)
    (mine,) = todos.load(town, "Ren")
    assert mine["waiting"] == "first Traveller gives Ren produce"
    assert _promise_wants(town) == []  # 还没轮到：规则不让她去办
    town.run_query("MATCH (t:Person {name: 'Traveller'})-[h:HAS_ITEM]->(p:Item {name: 'Produce1'}), "
                   "(r:Person {name: 'Ren'}) DELETE h CREATE (r)-[:HAS_ITEM]->(p)")
    job_board.on_give(town, "Traveller", "Ren", "Produce1")  # 玩家交过去：当场了结他那条
    (mine,) = todos.load(town, "Ren")
    assert not mine.get("waiting") and _promise_wants(town)


def test_real_lending_is_not_theft_until_the_deal_ends(town):
    import rulebook
    import todos

    deal, _ = deals.make(town, ("Traveller", "Ren"), [T("lend", "Traveller", "Ren", what="letter", step=1),
                                                     T("give", "Ren", "Traveller", what="spoon", step=2)], now=1.0)
    rel = town.run_query("MATCH (:Item {name: 'Letter1'})-[r:ENTRUSTED]->(p:Person) RETURN p.name AS p, r.deal AS d")
    assert rel == [{"p": "Ren", "d": deal["id"]}]
    assert not rulebook.holds(town, "theft('Ren', 'Letter1', _)")
    (lend,) = [t for t in todos.load(town, "Traveller") if t.get("deal")]
    todos.settle(town, "Traveller", lend, "dropped")  # 主人反悔：整笔作废
    assert town.run_query("MATCH ()-[r:ENTRUSTED]->() RETURN count(r) AS n") == [{"n": 0}]
    assert rulebook.holds(town, "theft('Ren', 'Letter1', _)")


def test_real_working_on_a_deal_term_does_not_add_a_free_copy(town):
    import todos

    deals.make(town, ("Traveller", "Ren"), [T("pay", "Traveller", "Ren", cash=1, step=1),
                                           T("give", "Ren", "Traveller", what="spoon", step=2)], now=1.0)
    # 她决定去办（Fulfil request → Traveller）：add_goal 记的那条就是约定里那条，不再记一份白给的
    assert todos.add(town, "Ren", "Traveller", "spoon", now=2.0, source="asked") is None
    assert len(todos.load(town, "Ren")) == 1


def test_a_delivered_thing_closes_as_done_not_broken():
    import contracts

    assert contracts.closed_status({"type": "deliver", "given": "BowlOfStew"}) == "done"
    assert contracts.closed_status({"type": "deliver"}) == "broken"
