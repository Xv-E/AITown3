"""契约了结的后果：引擎把事实报给规则（after(contract(...))），好感、记忆、群体声望由 content/base/rules/contracts.pl 定。
不连 Neo4j（规则用 pure 直接问；引擎那头用假的 happen 看报了什么）。"""

from __future__ import annotations

import pytest


def _ask(out, kind, late, away, owner="Mara"):
    from rulebook import pure

    return pure("E", f"after(contract({out}, 'Ada', '{owner}', {kind}, {late}, {away}, 'be at Orchard'), E)")


def _feel(effects):
    return [e["delta"] for e in effects if e.get("op") == "feel"]


def _memory(effects):
    return [e["text"] for e in effects if e.get("op") == "remember" and e.get("who") == "Mara"]


def test_on_time_is_liked_late_or_wandering_off_is_not():
    assert _feel(_ask("kept", "shift", 0.0, 0.0)) == [1]
    assert _memory(_ask("kept", "shift", 0.0, 0.0)) == ["Ada came for the shift (be at Orchard) on time"]
    assert _feel(_ask("kept", "shift", 0.5, 0.0)) == [-1]  # 晚了半小时：来了也倒扣
    assert _memory(_ask("kept", "shift", 0.5, 0.0)) == ["Ada came for the shift (be at Orchard), 30 min late"]
    assert _feel(_ask("kept", "shift", 0.2, 0.0)) == [1]  # 晚了不到一刻钟：不算
    assert _feel(_ask("kept", "shift", 0.5, 2.0)) == [-3]


def test_not_coming_is_worse_than_saying_so():
    assert _feel(_ask("broken", "shift", 0, 0)) == [-4]
    assert _memory(_ask("broken", "shift", 0, 0)) == ["Ada never came for the shift (be at Orchard)"]
    assert _feel(_ask("dropped", "shift", 0, 0)) == [-1]
    assert _feel(_ask("kept", "task", 0, 0)) == [1]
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
