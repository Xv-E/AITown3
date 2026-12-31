"""约定 = 谁答应让一个目标成立、谁付钱（agent/deals.py）。
钱成交时押出来；目标在办的人的动作之后成立了就是他办成的，按办成的比例放钱；别人让它成立的：能累加的还欠着、状态类的不用办了。
（不依赖 Neo4j：约定、钱、待办、谁手上有什么都换成内存里的。）"""

from __future__ import annotations

import pytest

import deals


class _Store:
    """内存里的世界：手上几件什么、钱、约定、待办、使用权。"""

    def __init__(self, monkeypatch, cash=None, held=None):
        import money
        import todos

        self.deals, self.todos, self.closed, self.rights = {}, {}, [], []
        self.cash = dict(cash or {"Traveller": 10, "Ren": 0})
        self.held = dict(held or {})  # (人, 类) → 几件
        self.at = {}  # 人 → 地方
        self.holder = {}  # 点名的东西 → 谁拿着
        self.owner = {}
        self.shop = {}  # (店主, 类) → 柜台里的那几件
        mp = monkeypatch
        mp.setattr(deals, "save", lambda world, d: self.deals.__setitem__(d["id"], d))
        mp.setattr(deals, "load", lambda world, i: self.deals.get(i))
        mp.setattr(deals, "open_deals", lambda world: [d for d in self.deals.values() if d.get("status") == "open"])
        mp.setattr(deals, "_held", lambda world, who, kind: self.held.get((who, kind), 0))
        mp.setattr(deals, "_holder", lambda world, item: self.holder.get(item, ""))
        mp.setattr(deals, "_owner", lambda world, item: self.owner.get(item, ""))
        mp.setattr(deals, "_shop_goods", lambda world, o, k: list(self.shop.get((o, k), [])))
        mp.setattr(deals, "_grant", lambda world, d: self.rights.extend(t for t in d["terms"] if t["kind"] == "right"))
        mp.setattr(deals, "_release", lambda world, d: None)
        mp.setattr(deals, "_transfer", lambda world, t: None)
        mp.setattr(deals, "_use_up", lambda world, d: None)
        mp.setattr(deals, "_holds", self._holds)
        mp.setattr(deals, "_others_held", lambda world, who, kind: 0)
        mp.setattr(deals, "_keep_for", lambda world, by, to, item, n: [])  # 归谁见 test_deal_graph.py
        mp.setattr(money, "have", lambda world, who: self.cash.get(who, 0))
        mp.setattr(money, "hold", self._hold)
        mp.setattr(money, "release", self._release)
        mp.setattr(todos, "_kind", lambda world, w: str(w).lower())
        mp.setattr(todos, "task_goal", lambda world, who, do, what, **kw: (
            {"goal": "Perform action", "target_entity": do, "args": [what]}, f"{do} {what}"))
        mp.setattr(todos, "add_task", self._add_task)
        mp.setattr(todos, "set_waiting", self._wait)
        mp.setattr(todos, "update_goal", self._update)
        mp.setattr(todos, "close", self._close)
        mp.setattr(todos, "settle", lambda world, who, todo, outcome: deals.on_settled(world, who, todo, outcome))
        mp.setattr(todos, "key", lambda t: f"{t['for']}|{t.get('deal', '')}#{t.get('term', t.get('text'))}")

    def _holds(self, world, t):
        for c in t.get("conditions") or []:
            if c["op"] == "person_at":
                if self.at.get(c["person"]) != c["location"]:
                    return False
                continue
            item = str(c["item"])
            if item.startswith("kind:"):
                if self.held.get((c["person"], item[5:]), 0) < int(c.get("count") or 1):
                    return False
            elif self.holder.get(item) != c["person"]:
                return False
        return True

    def _hold(self, world, who, n):
        n = min(n, self.cash.get(who, 0))
        self.cash[who] -= n
        return n

    def _release(self, world, who, n):
        self.cash[who] = self.cash.get(who, 0) + n
        return n

    def _add_task(self, world, who, for_whom, goal, *, now, text_="", why="", source="", extra=None):
        t = {"type": "task", "for": for_whom, "goal": goal, "text": text_, "source": source, **(extra or {})}
        import todos

        self.todos[(who, todos.key(t))] = t
        return t

    def _wait(self, world, who, key, waiting):
        if (who, key) in self.todos:
            self.todos[(who, key)]["waiting"] = waiting

    def _update(self, world, who, key, goal):
        self.todos[(who, key)]["goal"] = goal

    def _close(self, world, who, key, status="cancelled"):
        t = self.todos.pop((who, key), None)
        if t is not None:
            self.closed.append((who, key, status))
        return t

    def give(self, who, kind, n=1):
        self.held[(who, kind)] = self.held.get((who, kind), 0) + n

    def todo(self, who, n):
        return next(t for (w, _), t in self.todos.items() if w == who and t.get("term") == n)

    def deal(self):
        (d,) = self.deals.values()
        return d


@pytest.fixture
def store(monkeypatch):
    return _Store(monkeypatch)


T = deals.term


def _make(terms, **kw):
    return deals.make(None, ("Traveller", "Ren"), terms, now=5.0, location="Diner", **kw)


def test_the_money_is_held_when_the_deal_is_made(store):
    deal, said = _make([T("pay", "Traveller", "Ren", cash=3), T("give", "Ren", "Traveller", what="bowl_of_stew")])
    assert said.startswith("Deal: Traveller pays Ren 3 cash")
    assert store.cash == {"Traveller": 7, "Ren": 0}, "the money is out of her hands, not yet his"
    owed = store.todo("Ren", 1)
    assert owed["goal"] == {"goal": "Achieve", "conditions": [
        {"op": "has_item", "person": "Traveller", "item": "kind:bowl_of_stew", "count": 1, "base": 0}]}


def test_no_cash_no_deal(store):
    deal, why = _make([T("pay", "Traveller", "Ren", cash=30), T("give", "Ren", "Traveller", what="bowl_of_stew")])
    assert deal is None and why == "Traveller can't pay the 30 cash" and store.cash["Traveller"] == 10


def test_when_his_action_makes_it_true_he_is_paid(store):
    _make([T("pay", "Traveller", "Ren", cash=3), T("give", "Ren", "Traveller", what="bowl_of_stew")])
    store.give("Traveller", "bowl_of_stew")
    notes = deals.check(None, "Ren")
    assert "Traveller paid Ren 3 cash" in notes
    assert store.cash == {"Traveller": 7, "Ren": 3} and store.deal()["status"] == "done"


def test_getting_it_elsewhere_means_he_still_owes_one(store):
    _make([T("pay", "Traveller", "Ren", cash=3), T("give", "Ren", "Traveller", what="bowl_of_stew")])
    store.give("Traveller", "bowl_of_stew")
    deals.check(None, "Bea")  # Bea 送了她一碗：不是 Ren 办的
    cond = store.todo("Ren", 1)["goal"]["conditions"][0]
    assert cond["count"] == 2 and store.deal()["status"] == "open", "the bar moves up: he still owes her one"
    store.give("Traveller", "bowl_of_stew", 1)
    deals.check(None, "Bea")
    cond = store.todo("Ren", 1)["goal"]["conditions"][0]
    assert (cond["count"], cond["base"]) == (3, 2), "still one, however often she finds her own"
    store.give("Traveller", "bowl_of_stew")
    deals.check(None, "Ren")
    assert store.cash["Ren"] == 3


def test_a_state_someone_else_brings_about_is_no_longer_needed(store):
    g = deals.goal("Ren", "Traveller", [{"op": "has_item", "person": "Bea", "item": "Letter1"}])
    _make([T("pay", "Traveller", "Ren", cash=2), g])
    store.holder["Letter1"] = "Bea"
    notes = deals.check(None, "Kai")
    assert store.deal()["status"] == "done" and store.cash == {"Traveller": 10, "Ren": 0}, "nobody's fault, money back"
    assert ("Ren", "Traveller|deal|Traveller|Ren|5#1", "cancelled") in store.closed
    assert notes == []


def test_the_buyer_may_take_it_from_his_counter_herself(store):
    store.shop[("Ren", "bowl_of_stew")] = ["Bowl1", "Bowl2"]
    deal, _ = _make([T("pay", "Traveller", "Ren", cash=1), T("give", "Ren", "Traveller", what="bowl_of_stew")])
    right = next(t for t in deal["terms"] if t["kind"] == "right")
    assert (right["by"], right["for"], right["what"], right["count"]) == ("Ren", "Traveller", "bowl_of_stew", 1)
    store.give("Traveller", "bowl_of_stew")
    deals.check(None, "Traveller")  # 她自己从柜台拿了：他准她自取，算他办成的
    assert store.cash == {"Traveller": 9, "Ren": 1}


def test_carrying_her_letter_lets_him_use_it(store):
    store.owner["Letter1"] = "Traveller"
    g = deals.goal("Ren", "Traveller", [{"op": "has_item", "person": "Bea", "item": "Letter1"}])
    deal, _ = _make([T("pay", "Traveller", "Ren", cash=2), g])
    right = next(t for t in deal["terms"] if t["kind"] == "right")
    assert (right["by"], right["for"], right["item"]) == ("Traveller", "Ren", "Letter1"), "he may carry her letter"
    store.holder["Letter1"] = "Bea"
    deals.check(None, "Ren")
    assert store.cash["Ren"] == 2


def test_his_subcontractor_doing_it_counts_as_his(store):
    store.cash["Ren"] = 5
    _make([T("pay", "Traveller", "Ren", cash=3), T("give", "Ren", "Traveller", what="fish")])
    deals.make(None, ("Ren", "Kai"), [T("pay", "Ren", "Kai", cash=2),
                                      deals.goal("Kai", "Ren", [{"op": "has_item", "person": "Traveller",
                                                                 "item": "kind:fish", "count": 1}])], now=6.0)
    store.give("Traveller", "fish")
    deals.check(None, "Kai")
    assert store.cash == {"Traveller": 7, "Ren": 6, "Kai": 2}, "Kai is paid by Ren, Ren by the Traveller"


def test_later_steps_wait_for_earlier_ones(store):
    deal, _ = _make([T("pay", "Traveller", "Ren", cash=1),
                     T("give", "Traveller", "Ren", what="produce", step=1),
                     T("give", "Ren", "Traveller", what="bowl_of_stew", step=2)])
    assert store.todo("Ren", 2).get("waiting", "").startswith("first Traveller will see that Ren has 1 produce")
    store.give("Ren", "produce")
    deals.check(None, "Traveller")
    assert store.todo("Ren", 2).get("waiting") == ""


def test_giving_up_gives_the_money_back(store):
    _make([T("pay", "Traveller", "Ren", cash=3), T("give", "Ren", "Traveller", what="bowl_of_stew")])
    notes = deals.on_settled(None, "Ren", store.todo("Ren", 1), "dropped")
    assert notes[0] == "The deal is off (Ren didn't keep their part)"
    assert store.cash == {"Traveller": 10, "Ren": 0} and store.deal()["status"] == "broken"


def test_calling_off_pays_for_what_was_done(store):
    _make([T("pay", "Traveller", "Ren", cash=4), T("give", "Ren", "Traveller", what="fish"),
           T("give", "Ren", "Traveller", what="bread")])
    store.give("Traveller", "fish")
    deals.check(None, "Ren")
    notes = deals.call_off(None, store.deal()["id"], "Traveller", "Traveller got tired of waiting")
    assert notes[0] == "The deal is off (Traveller got tired of waiting)"
    assert store.cash == {"Traveller": 8, "Ren": 2}, "one of two done: half the money"
    assert deals.call_off(None, store.deal()["id"], "Traveller") == [], "already off"


def test_a_term_already_done_in_the_reply_is_not_owed(store):
    deal, _ = _make([T("give", "Ren", "Traveller", what="bread")], done={0: "Bread1"})
    assert deal["status"] == "done" and not store.todos


def test_nothing_but_money_is_no_deal(store):
    assert _make([T("pay", "Traveller", "Ren", cash=3)]) == (None, "nothing to be done")


def test_a_deal_that_goes_round_in_a_circle_is_spotted():
    terms = [T("give", "Ren", "Pia", what="bowl"), T("give", "Pia", "Ren", what="bowl", step=2)]
    assert deals.circular(terms) == "Ren"


def test_lending_is_a_right_to_use(store):
    deal, _ = _make([T("lend", "Traveller", "Ren", what="letter"), T("do", "Ren", "Traveller", do={"do": "read", "what": "letter"})])
    kinds = sorted(t["kind"] for t in deal["terms"])
    assert kinds == ["goal", "right"] and store.todo("Ren", 1)["goal"]["goal"] == "Perform action"


def test_only_the_owner_gives_a_right_to_use_it(store):
    """托人带的东西：只有主人是约定的一方时才给使用权；拿着的人（借来的）、第三个人的都不行。"""
    store.holder["Letter1"] = "Traveller"  # 她拿着，但信是 Bea 的
    store.owner["Letter1"] = "Bea"
    g = deals.goal("Ren", "Traveller", [{"op": "has_item", "person": "Kai", "item": "Letter1"}])
    deal, _ = _make([T("pay", "Traveller", "Ren", cash=2), g])
    assert not [t for t in deal["terms"] if t["kind"] == "right"], "Bea isn't in the deal: nobody can lend her letter"


def test_a_hand_over_set_for_a_time_is_booked_and_counts_if_brought_early(store, monkeypatch):
    import combat
    from routine import stamp

    monkeypatch.setattr(combat, "now", lambda world: 5.0)
    t = T("give", "Ren", "Traveller", what="bowl_of_stew")
    t["at"] = "day 2 09:00"
    deal, said = _make([T("pay", "Traveller", "Ren", cash=3), t])
    assert said.endswith("Ren will see that Traveller has 1 bowl of stew at Day 2 09:00")
    assert stamp(store.todo("Ren", 1)["win"][0]) == "Day 2 09:00"
    store.give("Traveller", "bowl_of_stew")  # 他早早端来了：东西到了对方手上，就算办成
    assert "Traveller paid Ren 3 cash" in deals.check(None, "Ren") and store.deal()["status"] == "done"


# ---------------------------------------------------------------------
# 双方各做一点：当场交不了的，备好 → 来取 → 交
# ---------------------------------------------------------------------

@pytest.fixture
def order(store, monkeypatch):
    """Traveller 跟 Ren 要一碗，没有现成的；来取的时候 Ren 手上有就当场交。"""
    import contract_types
    import inner_life

    store.players = set()
    monkeypatch.setattr(inner_life, "is_player_name", lambda world, n: n in store.players)

    def hand(world, deal, now=0.0):
        if store.held.get(("Ren", "bowl_of_stew"), 0) and store.at.get("Ren") == store.at.get("Traveller"):
            store.give("Ren", "bowl_of_stew", -1)
            store.give("Traveller", "bowl_of_stew")
            return deals.check(None, "Ren", now=now)
        return []

    monkeypatch.setattr(contract_types, "hand_now", hand)
    store.at.update(Ren="Diner", Traveller="Diner")

    def go():
        _make([T("pay", "Traveller", "Ren", cash=3), T("give", "Ren", "Traveller", what="bowl_of_stew")])
        return deals.both_sides(None, store.deal(), "Diner", now=5.0)
    return go


def _waits(store):
    return {n: bool(store.todo(w, n).get("waiting")) for w, n in (("Ren", 2), ("Traveller", 3), ("Ren", 1))}


def test_both_sides_have_something_to_do(store, order):
    assert order() == "Ren will have 1 bowl of stew ready at Diner, then Traveller will come to Diner for it"
    assert _waits(store) == {2: False, 3: True, 1: True}, "nobody comes before it's ready"
    store.at["Traveller"] = "Garden"
    store.give("Ren", "bowl_of_stew")
    deals.check(None, "")
    assert store.todo("Traveller", 3).get("waiting") == "" and store.cash["Ren"] == 0, "ready: come and get it"
    store.at["Traveller"] = "Diner"
    notes = deals.check(None, "Traveller")
    assert store.held[("Traveller", "bowl_of_stew")] == 1 and store.deal()["status"] == "done"
    assert "Traveller paid Ren 3 cash" in notes and store.cash["Ren"] == 3, "the whole price, paid once"
    assert store.todos == {}


def test_handed_over_somewhere_else_first_is_fine_too(store, order):
    order()
    store.give("Traveller", "bowl_of_stew")
    deals.check(None, "Ren")
    assert store.deal()["status"] == "done" and store.cash["Ren"] == 3 and store.todos == {}


def test_not_coming_for_it_breaks_nothing(store, order):
    order()
    store.at["Traveller"] = "Garden"
    store.give("Ren", "bowl_of_stew")
    deals.check(None, "")
    deals.on_settled(None, "Traveller", store.todo("Traveller", 3), "dropped")
    assert store.deal()["status"] == "open" and store.todo("Ren", 1).get("waiting") == "", "then he brings it over"
    assert store.cash == {"Traveller": 7, "Ren": 0}


def test_giving_up_on_making_it_still_calls_it_off(store, order):
    order()
    deals.on_settled(None, "Ren", store.todo("Ren", 2), "dropped")
    assert store.deal()["status"] == "broken" and store.cash["Traveller"] == 10


def test_what_was_given_in_return(store, order):
    order()
    d = store.deal()["id"]
    assert deals.in_return(None, d, "Ren", "Traveller") == "Traveller pays Ren 3 cash"
    assert deals.in_return(None, d, "Traveller", "Ren").startswith("Ren will see that Traveller has 1")
    assert "ready at" not in deals.in_return(None, d, "Traveller", "Ren")


def test_a_player_is_not_told_to_come(store, order):
    store.players = {"Traveller"}
    assert order() == "" and len(store.deal()["terms"]) == 2


def test_what_you_received_says_which_deal_it_came_from():
    import json

    deal = {"parties": ["Traveller", "Ren"], "status": "done", "terms": [
        {"kind": "pay", "by": "Traveller", "for": "Ren", "cash": 3},
        {"kind": "goal", "by": "Ren", "for": "Traveller", "moved": ["Bowl7"], "conditions": [
            {"op": "has_item", "person": "Traveller", "item": "kind:bowl_of_stew", "count": 5, "base": 4}]}]}

    class World:
        def run_query(self, q, **kw):
            d = json.dumps(deal)
            return [{"d": d}] if kw["piece"] in d else []

    assert deals.how_got(World(), "Traveller", "Bowl7") == (
        "it is what you agreed with Ren (Traveller pays Ren 3 cash; Ren will see that Traveller has 1 more bowl of stew). "
        "Everyone has done their part: that deal is finished.")
    assert deals.how_got(World(), "Traveller", "Bowl8") == "" and deals.how_got(World(), "Ren", "Bowl7") == ""
