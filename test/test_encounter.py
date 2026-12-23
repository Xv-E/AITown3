"""碰见：路过时撞见正在找的东西 / 人（自己的待办和打算当场接手；委托板上的算过账叫她想一想）。不连 Neo4j。"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest


class Scene:
    """够 encounter.here 用：一个地方地上的东西和在场的人。"""

    def __init__(self, items=None, people=None):
        self.items = items or {}  # 名字 -> (item_kind, archetype)
        self.people = people or []
        self.queries = 0

    def run_query(self, q, **k):
        self.queries += 1
        rows = [{"item": n, "kind": kind, "arch": arch, "person": None} for n, (kind, arch) in self.items.items()]
        return rows + [{"item": None, "kind": None, "arch": None, "person": p} for p in self.people]


def _wants(monkeypatch, *, intents_=(), todos_=(), board=(), held=None, cash=None):
    import intents
    import job_board
    import money
    import todos

    monkeypatch.setattr(intents, "load", lambda world, who: [dict(i) for i in intents_])
    monkeypatch.setattr(intents, "wants", lambda world, it: list(it.get("_kinds") or []))
    monkeypatch.setattr(todos, "load", lambda world, who: [dict(t) for t in todos_])
    monkeypatch.setattr(todos, "_held", lambda world, who, kind: (held or {}).get(kind, 0))
    monkeypatch.setattr(job_board, "open_requests", lambda world, exclude="": [dict(r) for r in board if r["poster"] != exclude])
    monkeypatch.setattr(money, "have", lambda world, who: (cash or {}).get(who, 10))


STEW_TODO = {"type": "deliver", "for": "Oren", "kind": "stew", "what": "stew", "since": 0.0}
KALE_INTENT = {"goal_data": {"goal": "Collect item", "target_entity": "kind:kale"}, "_kinds": ["kale"]}
BOB_INTENT = {"goal_data": {"goal": "Give item", "target_entity": "Bob", "args": ["Letter"], "todo_key": "own|bob"}}


def test_here_lists_things_on_the_ground_and_other_people():
    import encounter

    items, people = encounter.here(Scene({"Stew1": ("food", "stew")}, ["Ada", "Oren"]), "Ada", "Yard")
    assert items == {"Stew1": ("food", "stew")} and people == ["Oren"]
    assert encounter.here(Scene(), "Ada", None) == ({}, [])


def test_what_she_is_looking_for(monkeypatch):
    import encounter

    _wants(monkeypatch, intents_=[KALE_INTENT, BOB_INTENT], todos_=[STEW_TODO], held={"stew": 0},
           board=[{"poster": "Mo", "kind": "fish", "reward": 5, "taker": ""},
                  {"poster": "Lu", "kind": "fish", "reward": 5, "taker": "Kit"},   # 别人接下了
                  {"poster": "Vi", "kind": "rope", "reward": 4, "taker": ""}],
           cash={"Mo": 3, "Vi": 0})                                               # Vi 付不出
    got = encounter.wanted(object(), "Ada")
    assert [(w.source, w.kind, w.person) for w in got] == [
        ("todo", "stew", ""), ("intent", "kale", ""), ("intent", "", "Bob"), ("board", "fish", "")]
    board = got[-1]
    assert board.reward == 3 and board.goal["target_entity"] == "Mo" and board.goal["reward"] == 3  # 只付得出 3
    assert board.goal["args"] == ["kind:fish"]
    todo = got[0]
    assert todo.goal["goal"] == "Fulfil request" and todo.goal["todo_key"] == "Oren|stew"
    assert [w.source for w in encounter.wanted(object(), "Ada", board=False)] == ["todo", "intent", "intent"]


def test_holding_what_she_promised_makes_the_recipient_a_find(monkeypatch):
    import encounter

    _wants(monkeypatch, todos_=[STEW_TODO], held={"stew": 1})
    got = encounter.wanted(object(), "Ada")
    assert [(w.kind, w.person) for w in got] == [("stew", ""), ("", "Oren")]
    [hit] = encounter.meet(got, {}, ["Oren"])
    assert hit.thing == "Oren" and hit.text().startswith("Ran into Oren")


def test_meet_matches_kind_or_archetype_once_per_goal(monkeypatch):
    import encounter

    _wants(monkeypatch, intents_=[KALE_INTENT, BOB_INTENT], todos_=[STEW_TODO])
    wants = encounter.wanted(object(), "Ada", board=False)
    hits = encounter.meet(wants, {"Bowl2": ("food", "stew"), "Bowl1": ("food", "stew"), "Rock": ("stone", "")}, [])
    assert [(h.want.source, h.thing) for h in hits] == [("todo", "Bowl1")]  # 名字排序取第一个；没有甘蓝、Bob
    hits = encounter.meet(wants, {"Kale3": ("vegetable", "kale")}, ["Bob"])
    assert [(h.want.source, h.thing) for h in hits] == [("intent", "Kale3"), ("intent", "Bob")]
    assert hits[0].text() == "Found Kale3 here: you wanted to Collect item -> kind:kale"


# ---------- 游戏循环：碰见了怎么办 ----------

def _loop(monkeypatch, scene, *, brain="llm", outcome=None, last_goal=None, in_plan=False):
    import game_loop
    from game_loop import GameLoop

    calls = {"assess": [], "adopted": [], "triggers": [], "logs": [], "parked": [], "taken": []}

    def assess(world, name, goal, engines=None):
        calls["assess"].append(goal)
        plan, led = (outcome or {}).get(goal.get("source"), (None, None))
        return NS(ok=bool(plan), plan=plan, engine="", already_satisfied=False, ledger=led, goal_data=goal, reason="")

    monkeypatch.setattr(game_loop, "assess_goal", assess)
    import intents
    import knowledge

    monkeypatch.setattr(intents, "ensure", lambda w, who, g, **k: calls["parked"].append(g) or "k")
    monkeypatch.setattr(intents, "take_up", lambda w, who, key, **k: calls["taken"].append(key))
    monkeypatch.setattr(knowledge, "mark", lambda w, who: "m")
    loop = GameLoop.__new__(GameLoop)
    loop.__dict__.update(
        world=scene, sim_time=100.0, plan_engines=None, memory=None, force_mock=False, verbose=False)
    loop._is_player = lambda st: False
    loop._is_dead = lambda st: False
    loop._rule_based = lambda st: False
    loop._person_flags = lambda st: {"brain": brain}
    loop._log = lambda st, kind, text, reason="", **k: calls["logs"].append((text, reason))
    loop._push_triggers = lambda st, new: calls["triggers"].extend(new)
    loop._adopt_planned_goal = lambda st, res, reason: calls["adopted"].append((res.goal_data, reason))
    plan = [("move", ["Ada", "Yard", "Mill"])] if in_plan else None
    state = NS(agent=NS(name="Ada", location="Yard"), pending_action=None, enc_here=None, enc_seen={},
               current_plan=plan, plan_index=0, last_goal=last_goal)
    return loop, state, calls


STEP = [("pick_up", ["Ada", "Bowl1", "Yard"])]


def test_she_takes_up_her_promise_when_she_finds_it_and_sets_aside_what_she_was_doing(monkeypatch):
    _wants(monkeypatch, todos_=[STEW_TODO])
    walk = {"goal": "Go to location", "target_entity": "Mill", "source": "llm"}
    loop, state, calls = _loop(monkeypatch, Scene({"Bowl1": ("food", "stew")}),
                               outcome={"todo": (STEP, None)}, last_goal=walk, in_plan=True)
    loop._encounter(state)
    [(goal, why)] = calls["adopted"]
    assert goal["todo_key"] == "Oren|stew" and why.startswith("Found Bowl1 here: you promised to get stew for Oren")
    assert calls["parked"] == [walk]  # 手上的事记在清单上，办完这件再接着做
    # 眼前没变：不再对
    loop._encounter(state)
    assert len(calls["assess"]) == 1


def test_a_parked_intent_is_picked_back_up(monkeypatch):
    _wants(monkeypatch, intents_=[BOB_INTENT])
    loop, state, calls = _loop(monkeypatch, Scene(people=["Bob"]), outcome={"intent": (STEP, None)})
    loop._encounter(state)
    assert [g["target_entity"] for g, _ in calls["adopted"]] == ["Bob"]
    assert calls["taken"] == ["own|bob"] and calls["adopted"][0][0]["todo_key"] == "own|bob"
    assert calls["parked"] == []  # 手上没在做事：没什么要放一放的


def test_nothing_happens_when_it_still_cannot_be_done_and_it_waits_before_asking_again(monkeypatch):
    _wants(monkeypatch, intents_=[BOB_INTENT])
    loop, state, calls = _loop(monkeypatch, Scene(people=["Bob"]), outcome={})
    loop._encounter(state)
    assert calls["adopted"] == [] and len(calls["assess"]) == 1
    state.enc_here = None  # 走开又回来
    loop.sim_time += 1.0
    loop._encounter(state)
    assert len(calls["assess"]) == 1  # 刚碰见过：隔几个小时才再算


def test_doing_it_already_is_not_news(monkeypatch):
    _wants(monkeypatch, todos_=[STEW_TODO])
    doing = {"goal": "Fulfil request", "target_entity": "Oren", "args": ["stew"], "source": "todo"}
    loop, state, calls = _loop(monkeypatch, Scene({"Bowl1": ("food", "stew")}),
                               outcome={"todo": (STEP, None)}, last_goal=doing, in_plan=True)
    loop._encounter(state)
    assert calls["assess"] == [] and calls["adopted"] == []


def test_a_paid_request_she_walks_past_wakes_her_up_if_it_pays(monkeypatch):
    from ledger import Ledger
    from triggers import INTERRUPT_PRIORITY

    _wants(monkeypatch, board=[{"poster": "Mo", "kind": "fish", "reward": 5, "taker": ""}])
    loop, state, calls = _loop(monkeypatch, Scene({"Fish1": ("fish", "")}),
                               outcome={"board": (STEP, Ledger(steps=3))})
    loop._encounter(state)
    [t] = calls["triggers"]
    assert t.kind == "encounter" and t.priority >= INTERRUPT_PRIORITY
    assert "Mo pays 5 cash for fish" in t.text and "+5" in t.text and "target Mo" in t.text
    assert calls["adopted"] == []  # 接不接她自己定


def test_a_paid_request_that_loses_money_is_ignored(monkeypatch):
    from ledger import Ledger

    _wants(monkeypatch, board=[{"poster": "Mo", "kind": "fish", "reward": 2, "taker": ""}])
    loop, state, calls = _loop(monkeypatch, Scene({"Fish1": ("fish", "")}),
                               outcome={"board": (STEP, Ledger(steps=3, cash_out=4))})
    loop._encounter(state)
    assert calls["triggers"] == []
    assert any(t.startswith("Not worth it") and r == "net -2" for t, r in calls["logs"])


def test_background_npcs_do_not_take_outside_work(monkeypatch):
    from ledger import Ledger

    _wants(monkeypatch, board=[{"poster": "Mo", "kind": "fish", "reward": 5, "taker": ""}])
    loop, state, calls = _loop(monkeypatch, Scene({"Fish1": ("fish", "")}), brain="routine",
                               outcome={"board": (STEP, Ledger(steps=3))})
    loop._encounter(state)
    assert calls["triggers"] == [] and calls["assess"] == []


def test_mid_step_or_mid_fight_she_does_not_look(monkeypatch):
    _wants(monkeypatch, todos_=[STEW_TODO])
    loop, state, calls = _loop(monkeypatch, Scene({"Bowl1": ("food", "stew")}), outcome={"todo": (STEP, None)})
    state.pending_action = object()
    loop._encounter(state)
    state.pending_action = None
    loop.__dict__["_react_until"] = {"Ada": 200.0}
    loop._encounter(state)
    assert loop.world.queries == 0 and calls["adopted"] == []
