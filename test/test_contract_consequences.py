"""契约了结的后果：引擎把事实报给规则（after(contract(...))），关系档案、记忆、群体声望由 content/base/rules/contracts.pl 定。
不连 Neo4j（规则用 pure 直接问；引擎那头用假的 happen 看报了什么）。"""

from __future__ import annotations

import pytest


def _ask(out, kind, owner="Mara"):
    from rulebook import pure

    return pure("E", f"after(contract({out}, 'Ada', '{owner}', {kind}, 'go Ford'), E)")


def _feel(effects):
    """记进被欠的人关系档案的来往：[(kind, key)]。"""
    return [(e["kind"], e["key"]) for e in effects if e.get("op") == "interact" and e.get("a") == "Mara"]


def _memory(effects):
    return [e["text"] for e in effects if e.get("op") == "remember" and e.get("who") == "Mara"]


def test_not_doing_it_is_worse_than_saying_so():
    assert _feel(_ask("kept", "task")) == [("kept_word", False)]
    assert _memory(_ask("kept", "task")) == ["Ada did what they promised (go Ford)"]
    assert _feel(_ask("broken", "task")) == [("broke_word", True)], "a broken promise is a key event"
    assert _memory(_ask("broken", "task")) == ["Ada never did what they promised (go Ford)"]
    assert _feel(_ask("dropped", "task")) == [("dropped_word", False)]


def test_no_owner_no_consequence():
    assert _ask("broken", "task", owner="") == []


def test_the_engine_reports_the_facts(monkeypatch):
    import rulebook
    import todos

    seen = []
    monkeypatch.setattr(rulebook, "happen", lambda world, name, *a, **k: seen.append((name,) + a) or {"notes": ["n"]})
    task = {"type": "task", "for": "Keeper", "goal": {"goal": "Go to location", "target_entity": "Ford"}, "text": "go Ford"}
    assert todos.settle(None, "Ada", task, "dropped") == ["n"]
    assert seen == [("contract", "dropped", "Ada", "Keeper", "task", "go Ford")]
    shift = {"type": "shift", "text": "be at Orchard", "start_t": 25.0, "end_t": 75.0, "location": "Orchard",
             "key": "k", "goal": {}}
    assert todos.settle(None, "Ada", shift, "broken") == [] and len(seen) == 1  # 日程上的班是自己的安排：不报


def test_bringing_what_was_asked_for_counts_more():
    from rulebook import pure

    def ask(out):
        return pure("E", f"after(contract({out}, 'Ada', 'Mara', deliver, stew), E)")

    assert _feel(ask("kept")) == [("delivered", False)]
    assert _memory(ask("kept")) == ["Ada brought me the stew I asked for"]
    assert _memory(ask("dropped")) == ["Ada said they would not get me the stew after all"]
    assert _feel(ask("broken")) == [("broke_word", True)]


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
