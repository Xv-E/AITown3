"""待办：答应了别人的事记在身上，直到东西交到对方手上或者过期放下；替人办事只办他要过的东西。不连 Neo4j。"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace as NS

import pytest


class Town:
    """够 todos 用的假世界：人身上的 todos、谁手上有什么、物品种类、委托板。"""

    def __init__(self):
        self.props = {}
        # 名字 -> (item_kind, archetype, description)
        self.items = {"Beans1": ("canned", "", "A tin of beans"), "Beans2": ("canned", "", "A tin of beans"),
                      "Water": ("water", "", "Fresh water")}
        self.held = {}  # 人 -> [物品名]
        self.requests = []
        self.memories = []  # (owner, actor, text, t)

    def give(self, who, item):
        self.held.setdefault(who, []).append(item)

    def _kind_of(self, name):
        k, a, _ = self.items[name]
        return {k.lower(), a.lower()} - {""}

    def run_query(self, q, **k):
        if "RETURN p.todos AS v" in q:
            return [{"v": self.props.get(k["n"])}]
        if "SET p.todos = $v" in q:
            self.props[k["n"]] = k["v"]
            return []
        if "-[:HAS_ITEM]->(i:Item)" in q and "count(i)" in q:
            return [{"n": sum(1 for i in self.held.get(k["p"], []) if k["k"] in self._kind_of(i))}]
        if q.startswith("MATCH (i:Item) WHERE") and "count(i)" in q:
            return [{"n": sum(1 for i in self.items if k["k"] in self._kind_of(i))}]
        if "RETURN i.name AS name, i.item_kind AS kind" in q:
            return [{"name": n, "kind": v[0], "archetype": v[1], "description": v[2]} for n, v in self.items.items()]
        if "MATCH (i:Item {name: $n})" in q:
            v = self.items.get(k["n"])
            return [{"k": v[0], "a": v[1]}] if v else []
        if "MATCH (r:Request {status: 'open'})" in q:
            return [{"r": r} for r in self.requests]
        if "MATCH (m:Memory" in q:
            return [{"text": text} for owner, actor, text, t in reversed(self.memories)
                    if owner == k["me"] and actor == k["o"] and t >= k["since"]]
        return []


@pytest.fixture
def town():
    return Town()


# ---------- 待办本身 ----------

def test_a_todo_is_kept_once_and_shown_as_the_goal_to_choose(town):
    import todos

    t = todos.add(town, "Ada", "Keeper", "beans", now=0, why="Keeper asked at the Yard")
    assert t["kind"] == "canned" and t["what"] == "beans" and t["had"] == 0
    assert todos.add(town, "Ada", "Keeper", "kind:canned", now=5) is None  # 同一件不重复
    assert todos.add(town, "Ada", "Keeper", "pot", now=5) is None  # 世界里没有锅：答应不了
    assert todos.add(town, "Ada", "Ada", "beans", now=5) is None  # 不给自己记
    assert todos.lines(town, "Ada") == ['- Get beans for Keeper: goal Fulfil request, target Keeper, args ["canned"]']
    [c] = todos.candidates(town, "Ada")
    assert c["goal"] == "Fulfil request" and c["target_entity"] == "Keeper" and c["args"] == ["canned"]
    assert c["source"] == "todo" and "I said I'd get beans for Keeper" in c["reason"]


def test_handing_it_over_finishes_it(town):
    import todos

    todos.add(town, "Ada", "Keeper", "beans", now=0)
    assert todos.on_give(town, "Ada", "Keeper", "Water") == []  # 不是他要的那类
    assert todos.on_give(town, "Oren", "Keeper", "Beans1") == []  # 别人送的不算她的
    [t] = todos.on_give(town, "Ada", "Keeper", "Beans1")
    assert t["given"] == "Beans1"
    done, gone = todos.review(town, "Ada", now=1)
    assert [d["kind"] for d in done] == ["canned"] and gone == []
    assert todos.load(town, "Ada") == []


def test_it_counts_as_done_when_they_end_up_with_more_than_before(town):
    import todos

    town.give("Keeper", "Beans2")  # 他本来就有一罐：不能一记下就算办成
    todos.add(town, "Ada", "Keeper", "beans", now=0)
    assert todos.review(town, "Ada", now=1) == ([], [])
    town.give("Keeper", "Beans1")
    done, _ = todos.review(town, "Ada", now=2)
    assert len(done) == 1


def test_a_day_without_doing_it_she_gives_up_and_it_leaves_the_list(town):
    import todos

    todos.add(town, "Ada", "Keeper", "beans", now=0)
    day = todos._hours(todos.KEEP_HOURS)
    assert todos.review(town, "Ada", now=day - 1) == ([], [])
    done, gone = todos.review(town, "Ada", now=day + 1)
    assert done == [] and [g["for"] for g in gone] == ["Keeper"]
    assert todos.candidates(town, "Ada") == []


def test_choosing_fulfil_request_records_what_was_named_or_the_posted_request(town):
    import todos

    assert todos.add_goal(town, "Ada", {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["beans"]}, now=0)
    town.requests = [{"poster": "Oren", "kind": "water", "status": "open", "taker": ""}]
    t = todos.add_goal(town, "Ada", {"goal": "Fulfil request", "target_entity": "Oren"}, now=0)
    assert t["for"] == "Oren" and t["kind"] == "water"
    assert todos.add_goal(town, "Ada", {"goal": "Collect item", "target_entity": "Beans1"}, now=0) is None


# ---------- 对方真要过没有 ----------

def test_only_what_they_asked_for_counts(town):
    import todos

    heard = ["take me  some beans"]
    assert todos.asked_for(town, "Ada", "Keeper", "beans", heard)
    assert todos.asked_for(town, "Ada", "Keeper", "bean", heard)  # 单复数
    assert todos.asked_for(town, "Ada", "Keeper", "kind:canned", heard)  # 说法不同，种类相同
    assert not todos.asked_for(town, "Ada", "Keeper", "pot", heard)  # 锅是她自己说的
    assert not todos.asked_for(town, "Ada", "Keeper", "water", heard)
    assert not todos.asked_for(town, "Ada", "Keeper", "beans", [])
    town.requests = [{"poster": "Keeper", "kind": "water", "status": "open", "taker": ""}]
    assert todos.asked_for(town, "Ada", "Keeper", "water", [])  # 委托板上挂着


# ---------- 游戏循环 ----------

@pytest.fixture
def loop(town, monkeypatch):
    import game_loop
    from game_loop import AgentState, GameLoop

    lp = GameLoop.__new__(GameLoop)
    lp.world, lp.sim_time, lp.plan_engines, lp.verbose, lp.force_mock = town, 100.0, None, False, False
    lp.conversations = []
    lp.logged, lp.remembered = [], []
    lp.memory = NS(add=lambda who, text, **m: lp.remembered.append((who, text)))
    lp._log = lambda state, kind, text, **d: lp.logged.append((kind, text))
    state = AgentState(agent=NS(name="Ada"))
    monkeypatch.setattr(lp, "_is_player", lambda s: False)
    return lp, state


def test_what_they_said_comes_from_the_talk_and_from_memory(loop):
    lp, _ = loop
    lp.conversations = [{"t": 90.0, "a": "Keeper", "b": "Ada", "lines": [
        {"speaker": "Keeper", "text": "take me some beans"}, {"speaker": "Ada", "text": "Need a pot though."}]}]
    lp.world.memories = [("Ada", "Keeper", "Keeper said to you at Yard: and some water", 95.0),
                         ("Ada", "Keeper", "Keeper said to you at Yard: long ago", -1000.0)]
    assert lp.heard_from("Ada", "Keeper") == ["take me some beans", "and some water"]


def test_an_unasked_thing_is_refused_with_a_reason(loop):
    lp, state = loop
    lp.conversations = [{"t": 90.0, "a": "Keeper", "b": "Ada", "lines": [
        {"speaker": "Keeper", "text": "take me some beans"}, {"speaker": "Ada", "text": "Need a pot though."}]}]
    assert lp._unasked(state, {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["beans"]}) == ""
    why = lp._unasked(state, {"final_goal": "Fulfil request", "target_entity": "Keeper", "args": ["pot"]})
    assert why.startswith("Keeper never asked you for pot.")
    assert lp._unasked(state, {"goal": "Collect item", "target_entity": "Beans1"}) == ""


def test_todos_queue_after_urgent_needs_and_before_the_routine(loop):
    import todos

    lp, state = loop
    todos.add(lp.world, "Ada", "Keeper", "beans", now=0)
    cands = [{"goal": "Use item", "source": "survival"}, {"goal": "Go to location", "source": "routine"}]
    assert [c["source"] for c in lp._with_todos(state, cands)] == ["survival", "todo", "routine"]


def test_done_and_given_up_todos_are_logged_and_remembered(loop):
    import todos

    lp, state = loop
    todos.add(lp.world, "Ada", "Keeper", "beans", now=lp.sim_time)
    todos.add(lp.world, "Ada", "Oren", "water", now=lp.sim_time - todos._hours(todos.KEEP_HOURS) - 1)
    todos.on_give(lp.world, "Ada", "Keeper", "Beans1")
    lp._review_todos(state)
    assert ("todo", "Done: get beans for Keeper") in lp.logged
    assert ("todo", "Gave up on: get water for Oren") in lp.logged
    assert ("Ada", "I got Keeper the beans I said I would.") in lp.remembered
    assert ("Ada", "I never got Oren the water I said I would.") in lp.remembered
    assert todos.load(lp.world, "Ada") == []


def test_taking_up_a_fulfil_request_puts_it_on_the_list(loop):
    import todos

    lp, state = loop
    lp._add_todo(state, {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["beans"]})
    lp._add_todo(state, {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["beans"]})
    assert lp.logged == [("todo", "To do: get beans for Keeper")]
    assert len(todos.load(lp.world, "Ada")) == 1


def test_the_decision_prompt_asks_for_the_outcome_not_a_step():
    import multi_step_decider

    src = open(multi_step_decider.__file__, encoding="utf-8").read()
    assert "the OUTCOME you want, not a step toward it" in src
    assert "best immediate next step" not in src
