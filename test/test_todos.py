"""待办：答应了别人的事记在身上，直到东西交到对方手上或者过期放下；替人办事只办他要过的东西。不连 Neo4j。"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace as NS

import pytest

from fake_contracts import contract_query, contracts_of, post_offer  # noqa: F401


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
        got = contract_query(self, q, k)
        if got is not None:
            return got
        if "RETURN p.todos AS v" in q:
            return [{"v": self.props.get(k["n"])}]
        if "SET p.todos = $v" in q:
            self.props[k["n"]] = k["v"]
            return []
        if "-[:HAS_ITEM]->(i:Item)" in q and "i.count" in q:
            return [{"n": sum(1 for i in self.held.get(k["p"], []) if k["k"] in self._kind_of(i))}]
        if q.startswith("MATCH (i:Item) WHERE") and ("count(i)" in q or "i.count" in q):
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
    assert todos.add(town, "Ada", "Keeper", "anvil", now=5) is None  # 世界里没有铁砧：答应不了
    assert todos.add(town, "Ada", "Ada", "beans", now=5) is None  # 不给自己记
    assert todos.lines(town, "Ada") == ["1. Get beans for Keeper (you promised Keeper)"]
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
    done = todos.review(town, "Ada")
    assert [d["kind"] for d in done] == ["canned"]
    assert todos.load(town, "Ada") == []


def test_it_counts_as_done_when_they_end_up_with_more_than_before(town):
    import todos

    town.give("Keeper", "Beans2")  # 他本来就有一罐：不能一记下就算办成
    todos.add(town, "Ada", "Keeper", "beans", now=0)
    assert todos.review(town, "Ada") == []
    town.give("Keeper", "Beans1")
    done = todos.review(town, "Ada")
    assert len(done) == 1


def test_nothing_lapses_by_itself_the_list_says_how_long_ago(town):
    import todos

    todos.add(town, "Ada", "Keeper", "beans", now=0)
    assert todos.review(town, "Ada") == []  # 多久都不会自己过期：放不放弃由大模型定
    assert todos.lines(town, "Ada", now=todos._hours(3.5)) == ["1. Get beans for Keeper (you promised Keeper on Day 1 06:00, 3 hours ago)"]
    assert todos.lines(town, "Ada", now=todos._hours(50)) == ["1. Get beans for Keeper (you promised Keeper on Day 1 06:00, 2 days ago)"]
    assert todos.lines(town, "Ada", now=1) == ["1. Get beans for Keeper (you promised Keeper on Day 1 06:00, just now)"]


def test_drop_takes_a_promise_off_but_not_her_work(town):
    import todos

    todos.add(town, "Ada", "Keeper", "beans", now=0)
    todos.sync_chores(town, "Ada", [MEAL], now=1)
    assert todos.drop(town, "Ada", ["9"])[0] is None
    t, why_not = todos.drop(town, "Ada", ["2"])
    assert t is None and "your work" in why_not
    t, _ = todos.drop(town, "Ada", ["#1"])
    assert t["for"] == "Keeper" and [x.get("key") for x in todos.load(town, "Ada")] == [MEAL["key"]]


def test_choosing_fulfil_request_records_what_was_named_or_the_posted_request(town):
    import todos

    assert todos.add_goal(town, "Ada", {"goal": "Fulfil request", "target_entity": "Keeper", "args": ["beans"]}, now=0)
    post_offer(town, "Oren", "water")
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
    post_offer(town, "Keeper", "water")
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


def test_done_todos_are_logged_and_remembered_and_old_ones_stay(loop):
    import todos

    lp, state = loop
    todos.add(lp.world, "Ada", "Keeper", "beans", now=lp.sim_time)
    todos.add(lp.world, "Ada", "Oren", "water", now=lp.sim_time - todos._hours(500))
    todos.on_give(lp.world, "Ada", "Keeper", "Beans1")
    lp._review_todos(state)
    assert ("todo", "Done: get beans for Keeper") in lp.logged
    assert ("Ada", "I got Keeper the beans I said I would.") in lp.remembered
    assert [todos.text(t) for t in todos.load(lp.world, "Ada")] == ["get water for Oren"]


def test_the_llm_gives_up_a_promise_with_a_reason(loop):
    import todos

    lp, state = loop
    todos.add(lp.world, "Ada", "Oren", "water", now=0)
    todos.sync_chores(lp.world, "Ada", [MEAL], now=1)
    got = lp._todo_from_llm(state, [{"goal": "Drop to-do", "args": ["1"], "reason": "Oren left town", "source": "llm"},
                                    {"goal": "Drop to-do", "args": ["2"], "source": "llm"},
                                    {"goal": "Go to location", "target_entity": "Yard", "source": "llm"},
                                    {"goal": "Do to-do", "args": ["2"], "source": "llm"}])
    # 放下不是一个要去做的目标；放下 1 以后 "Do to-do 2" 仍是她看到的第 2 条（做饭），没错位
    assert [c["goal"] for c in got] == ["Go to location", "Achieve"]
    assert any(e[:2] == ("todo", "Gave up on: get water for Oren") for e in lp.logged)
    assert ("Ada", "I gave up on getting Oren the water I said I would, because Oren left town.") in lp.remembered
    assert any(e[0] == "decision" and "is your work" in e[1] for e in lp.logged)
    assert [t.get("key") for t in todos.load(lp.world, "Ada")] == [MEAL["key"]]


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


# ---------- 分内的活、重要程度、空闲时挑下一件 ----------

MEAL = {"key": "work:stock:meal", "text": "keep a meal ready (cook): no meal in the stockpile",
        "goal": {"goal": "Achieve", "conditions": [{"op": "item_at", "entity": "kind:meal", "location": "Yard"}]},
        "now": True}
PLOTS = {"key": "work:plots", "text": "keep the plots tended (farmer): plots need tending",
         "goal": {"goal": "Achieve", "conditions": [{"op": "prop_eq", "entity": "Plot1", "prop": "needs_care",
                                                     "value": False}]},
         "now": False}


def test_work_comes_onto_the_list_and_off_it_once_seen_to(town):
    import todos

    todos.add(town, "Ada", "Keeper", "beans", now=0)
    assert todos.sync_chores(town, "Ada", [MEAL, PLOTS], now=10) == []
    assert [todos.text(t) for t in todos.load(town, "Ada")] == [
        "get beans for Keeper", MEAL["text"], PLOTS["text"]]
    # 清单不排轻重：按记下的先后；下了工的活不进候选
    assert [c.get("todo_key") for c in todos.candidates(town, "Ada")] == ["Keeper|canned", "chore|work:stock:meal"]
    meal = todos.candidates(town, "Ada")[1]
    assert meal["goal"] == "Achieve" and meal["conditions"] == MEAL["goal"]["conditions"]
    assert "priority" not in meal and all("importance" not in t for t in todos.load(town, "Ada"))
    # 做好了饭：规则不再列它 → 办成，拿掉
    (done,) = todos.sync_chores(town, "Ada", [PLOTS], now=30)
    assert done["key"] == "work:stock:meal" and len(todos.load(town, "Ada")) == 2
    # "Do to-do" + 序号 → 那条的目标
    assert todos.pick(town, "Ada", ["2"])["conditions"] == PLOTS["goal"]["conditions"]
    assert todos.pick(town, "Ada", ["7"]) is None
    assert todos.lines(town, "Ada") == [
        "1. Get beans for Keeper (you promised Keeper)",
        f"2. {PLOTS['text'][0].upper()}{PLOTS['text'][1:]} (your work) — not now: outside your working hours"]


def test_her_work_is_a_contract_she_gives_herself(town):
    import todos

    todos.sync_chores(town, "Ada", [MEAL], now=1)
    [c] = contracts_of(town)
    assert (c["kind"], c["from"], c["to"], c["status"]) == ("chore", "Ada", "Ada", "open")
    assert town.props.get("Ada") is None  # 不再记在她身上
    assert todos.owed_lines(town, "Ada") == []  # 自己给自己的不算别人欠她的
    todos.sync_chores(town, "Ada", [], now=5)  # 做到了：同一个节点记成 done
    assert [(c["status"]) for c in contracts_of(town)] == ["done"] and todos.load(town, "Ada") == []
    todos.sync_chores(town, "Ada", [MEAL], now=9)  # 规则再列出来：还是那个节点，重新打开
    [c] = contracts_of(town)
    assert c["status"] == "open" and [t["key"] for t in todos.load(town, "Ada")] == [MEAL["key"]]


def test_work_kept_on_her_in_an_old_save_moves_into_contracts(town):
    import todos

    old = {"type": "chore", "key": MEAL["key"], "text": MEAL["text"], "goal": MEAL["goal"], "since": 1}
    town.props["Ada"] = json.dumps([old])
    assert [t["key"] for t in todos.load(town, "Ada")] == [MEAL["key"]]
    todos.save(town, "Ada", todos.load(town, "Ada"))
    assert town.props["Ada"] is None and [c["kind"] for c in contracts_of(town)] == ["chore"]
    assert [t["key"] for t in todos.load(town, "Ada")] == [MEAL["key"]]  # 搬过去了，不会读出两份


def test_the_llm_picks_a_todo_by_number(loop):
    import todos

    lp, state = loop
    todos.add(lp.world, "Ada", "Keeper", "beans", now=0)
    todos.sync_chores(lp.world, "Ada", [MEAL], now=1)
    got = lp._todo_from_llm(state, [{"goal": "Do to-do", "args": ["2"], "reason": "the hearth is cold", "source": "llm"},
                                    {"goal": "Do to-do", "args": ["5"], "source": "llm"}])
    assert len(got) == 1 and got[0]["goal"] == "Achieve" and got[0]["reason"] == "the hearth is cold"
    assert ("decision", "No such to-do: ['5']") in lp.logged


def test_the_list_is_synced_from_the_rules_before_deciding(loop, monkeypatch):
    import rulebook
    import todos

    lp, state = loop
    monkeypatch.setattr(rulebook, "chores", lambda w, me, at=None: [MEAL])
    lp._review_todos(state)
    assert [t["key"] for t in todos.load(lp.world, "Ada")] == ["work:stock:meal"]
    monkeypatch.setattr(rulebook, "chores", lambda w, me, at=None: [])
    lp._review_todos(state)
    assert ("todo", f"Done: {MEAL['text']}") in lp.logged and todos.load(lp.world, "Ada") == []


def test_todos_wait_behind_urgent_needs_and_go_before_the_routine(loop):
    import todos

    lp, state = loop
    todos.sync_chores(lp.world, "Ada", [MEAL], now=1)
    cands = [{"goal": "Use item", "source": "survival"},
             {"goal": "Perform action", "target_entity": "sleep", "priority": 0.8, "source": "needs"},
             {"goal": "Go to location", "source": "routine"}]
    assert [c["source"] for c in lp._with_todos(state, cands)] == ["survival", "needs", "todo", "routine"]


# ---------- 一次要了几样 ----------

def test_beans_and_water_are_two_things_to_do_not_one(town):
    import todos

    first = todos.add_goal(town, "Ada", {"goal": "Fulfil request", "target_entity": "Keeper",
                                         "args": ["beans", "water"]}, now=0)
    assert todos.text(first) == "get beans for Keeper"
    assert [todos.text(t) for t in todos.load(town, "Ada")] == ["get beans for Keeper", "get water for Keeper"]
    # 豆子给了，水还在清单上
    town.give("Keeper", "Beans1")
    todos.on_give(town, "Ada", "Keeper", "Beans1")
    todos.review(town, "Ada")
    assert [todos.text(t) for t in todos.load(town, "Ada")] == ["get water for Keeper"]


def test_the_llm_asking_for_two_things_gets_both_on_the_list(loop, monkeypatch):
    import todos

    lp, state = loop
    town = lp.world
    town.memories.append(("Ada", "Keeper", "Keeper said to you at Yard: take some beans to me and some water", 99.0))
    got = lp._todo_from_llm(state, [{"goal": "Fulfil request", "target_entity": "Keeper",
                                     "args": ["beans", "water"], "source": "llm"}])
    assert [c["args"] for c in got] == [["beans"], ["water"]]
    for c in got:  # 决策时核对过的每一件都记下
        assert not lp._unasked(state, c)
        lp._add_todo(state, dict(c))
    assert [todos.text(t) for t in todos.load(town, "Ada")] == ["get beans for Keeper", "get water for Keeper"]


def test_a_promise_can_name_several_things():
    from dialogue_service import promised_things

    assert promised_things("beans, water") == ["beans", "water"]
    assert promised_things("some beans and water") == ["beans", "water"]
    assert promised_things(["stew"]) == ["stew"]
    assert promised_things("cooked fish") == ["cooked_fish"]
    assert promised_things("") == [] and promised_things("!!") == []
