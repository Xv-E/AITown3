"""契约了结的后果：引擎把事实报给规则（after(contract(...))），关系档案、记忆、群体声望由 content/base/rules/contracts.pl 定。
不连 Neo4j（规则用 pure 直接问；引擎那头用假的 happen 看报了什么）。"""

from __future__ import annotations

import pytest


def _ask(out, kind, late, away, owner="Mara"):
    from rulebook import pure

    return pure("E", f"after(contract({out}, 'Ada', '{owner}', {kind}, {late}, {away}, 'be at Orchard'), E)")


def _kinds(effects):
    return sorted(e["kind"] for e in effects if e.get("op") == "interact" and e.get("a") == "Mara" and e.get("b") == "Ada")


def _memory(effects):
    return [e["text"] for e in effects if e.get("op") == "remember" and e.get("who") == "Mara"]


def test_on_time_is_liked_late_or_wandering_off_is_not():
    assert _kinds(_ask("kept", "shift", 0.0, 0.0)) == ["kept_word"]
    assert _memory(_ask("kept", "shift", 0.0, 0.0)) == ["Ada came for the shift (be at Orchard) on time"]
    assert _kinds(_ask("kept", "shift", 0.5, 0.0)) == ["kept_word", "late"]  # 晚了半小时：来了，也迟到了
    assert _memory(_ask("kept", "shift", 0.5, 0.0)) == ["Ada came for the shift (be at Orchard), 30 min late"]
    assert _kinds(_ask("kept", "shift", 0.2, 0.0)) == ["kept_word"]  # 晚了不到一刻钟：不算
    assert _kinds(_ask("kept", "shift", 0.5, 2.0)) == ["kept_word", "late", "slacked"]


def test_not_coming_is_worse_than_saying_so():
    assert _kinds(_ask("broken", "shift", 0, 0)) == ["broke_word"]
    assert [e["key"] for e in _ask("broken", "shift", 0, 0) if e.get("op") == "interact"] == [True]  # 失约是关键的事
    assert _memory(_ask("broken", "shift", 0, 0)) == ["Ada never came for the shift (be at Orchard)"]
    assert _kinds(_ask("dropped", "shift", 0, 0)) == ["dropped_word"]
    assert _kinds(_ask("kept", "task", 0, 0)) == ["kept_word"]
    assert _memory(_ask("kept", "task", 0, 0)) == ["Ada did what they promised (be at Orchard)"]


def test_no_owner_no_consequence():
    assert _ask("broken", "shift", 0, 0, owner="") == []


def test_the_engine_reports_the_facts(monkeypatch):
    import rulebook
    import todos

    seen = []
    monkeypatch.setattr(rulebook, "happen", lambda world, name, *a, **k: seen.append((name,) + a) or {"notes": ["n"]})
    shift = {"type": "shift", "for": "Mara", "text": "be at Orchard", "start_t": 25.0, "end_t": 75.0,
             "arrived_t": 25.0 + todos._hours(0.5), "away_h": 1.25, "location": "Orchard", "key": "k", "goal": {}}
    assert todos.settle(None, "Ada", shift, "kept") == ["n"]
    assert seen == [("contract", "kept", "Ada", "Mara", "shift", 0.5, 1.25, "be at Orchard")]
    assert todos.settle(None, "Ada", dict(shift, **{"for": ""}), "broken") == []  # 自己的安排：不报
    task = {"type": "task", "for": "Keeper", "goal": {"goal": "Go to location", "target_entity": "Ford"}, "text": "go Ford"}
    todos.settle(None, "Ada", task, "dropped")
    assert seen[-1] == ("contract", "dropped", "Ada", "Keeper", "task", 0.0, 0.0, "go Ford")


def _ended(by):
    from rulebook import pure

    return pure("E", f"after(arrangement_ended('{by}', 'Ada', 'Mara', 'pick apples at Orchard', 'always late'), E)")


def test_being_let_go_and_quitting():
    fired = _ended("Mara")
    assert [(e["a"], e["b"], e["kind"]) for e in fired if e["op"] == "interact"] == [("Ada", "Mara", "dismissed")]
    assert sorted(e["who"] for e in fired if e["op"] == "remember") == ["Ada", "Mara"]
    assert "Mara let me go from the work (pick apples at Orchard) (always late)" in [e.get("text") for e in fired]
    quit_ = _ended("Ada")
    assert [(e["a"], e["b"], e["kind"]) for e in quit_ if e["op"] == "interact"] == [("Mara", "Ada", "quit")]
    assert "Ada quit working for me (pick apples at Orchard) (always late)" in [e.get("text") for e in quit_]


def test_the_loop_ends_it_at_once_and_tells_the_other_side(monkeypatch):
    from unittest.mock import MagicMock

    import todos
    from game_loop import AgentState, GameLoop

    class P:
        def __init__(self, n):
            self.name = n

    loop = GameLoop(MagicMock(), verbose=False)
    mara, ada = AgentState(agent=P("Mara")), AgentState(agent=P("Ada"))
    loop.agents = [mara, ada]
    loop.get_agent_state = lambda n: {"Mara": mara, "Ada": ada}.get(n)
    logs = []
    loop._log = lambda state, kind, text, **k: logs.append((state.agent.name, kind, text, k.get("reason")))
    monkeypatch.setattr(todos, "load", lambda *a, **k: [])
    monkeypatch.setattr(todos, "end_arrangement", lambda w, me, other, now=None: (
        {"debtor": other, "owner": me, "by": me, "fired": True, "work": "pick apples at Orchard"}, ""))
    monkeypatch.setattr(todos, "announce_end", lambda w, info, why: ["Mara let Ada go"])
    out = loop._todo_from_llm(mara, [{"goal": "End arrangement", "args": ["Ada"], "reason": "always late"},
                                     {"goal": "Go to location", "target_entity": "Lane"}])
    assert [c["goal"] for c in out] == ["Go to location"]  # 不进候选
    assert ("Mara", "todo", "Let Ada go (pick apples at Orchard)", "always late") in logs
    assert [t.kind for t in ada.pending_triggers] == ["arrangement_ended"]
    assert "let you go" in ada.pending_triggers[0].text and "always late" in ada.pending_triggers[0].text


def test_bringing_what_was_asked_for_counts_more():
    from rulebook import pure

    def ask(out):
        return pure("E", f"after(contract({out}, 'Ada', 'Mara', deliver, 0, 0, stew), E)")

    assert _kinds(ask("kept")) == ["delivered"]
    assert _memory(ask("kept")) == ["Ada brought me the stew I asked for"]
    assert _memory(ask("dropped")) == ["Ada said they would not get me the stew after all"]
    assert _kinds(ask("broken")) == ["broke_word"]


def test_the_promise_rule_reads_open_deliveries():
    import json

    from prolog_engine import fact, solve
    from rulebook import rule_files

    facts = [fact("g_node", "Contract", "c1")] + [fact("g_prop", "c1", k, v) for k, v in (
        ("kind", "deliver"), ("status", "open"), ("to", "Ada"), ("from", "Mara"), ("item", "stew"))]
    facts += [fact("g_node", "Contract", "c2")] + [fact("g_prop", "c2", k, v) for k, v in (  # 还没人接的：不算谁答应的
        ("kind", "deliver"), ("status", "open"), ("to", ""), ("from", "Mara"), ("item", "fish"))]
    rows = solve(rule_files(), facts, "answers_json(K, promised('Ada', 'Mara', K), J)")
    assert json.loads(rows[0]["J"]) == ["stew"]
    rows = solve(rule_files(), facts, "answers_json(K, promised('', 'Mara', K), J)")
    assert json.loads(rows[0]["J"]) == []
