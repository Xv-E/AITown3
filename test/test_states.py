"""持续状态（working / asleep）什么时候结束：日程换段，或者没有日程管着时到了内容包写的时长（max_hours）。不连 Neo4j。"""

from __future__ import annotations

from unittest.mock import MagicMock

from routine import DAY_LENGTH_SECONDS

HOUR = DAY_LENGTH_SECONDS / 24.0


class Who:
    name = "Mara"


def _loop(monkeypatch, slot_key):
    import action
    from game_loop import AgentState, GameLoop

    monkeypatch.setattr(action, "get_property", lambda *a, **k: "working")
    loop = GameLoop(MagicMock(), verbose=False)
    loop._current_slot_key = lambda state: slot_key
    ended = []
    loop._exit_state = lambda state, sdef, reason: ended.append(reason)
    return loop, AgentState(agent=Who()), ended


def test_work_with_no_schedule_ends_after_max_hours(monkeypatch):
    from content import get_content

    assert get_content().state("working").max_hours == 4
    loop, mara, ended = _loop(monkeypatch, None)
    loop.sim_time = 10 * HOUR
    assert loop._state_gate(mara)  # 刚开工：挡着，不做决定
    loop.sim_time = 13.9 * HOUR
    assert loop._state_gate(mara) and ended == []
    loop.sim_time = 14 * HOUR
    assert not loop._state_gate(mara) and ended == ["4 hours have passed"]


def test_work_inside_a_schedule_slot_waits_for_the_slot_to_end(monkeypatch):
    loop, mara, ended = _loop(monkeypatch, "8-17:Tavern:")
    loop.sim_time = 9 * HOUR
    assert loop._state_gate(mara)
    loop.sim_time = 15 * HOUR  # 6 小时了，日程那一段还没完：不按时长结束
    assert loop._state_gate(mara) and ended == []
    loop._current_slot_key = lambda state: None
    assert not loop._state_gate(mara) and ended == ["the routine moved on"]
