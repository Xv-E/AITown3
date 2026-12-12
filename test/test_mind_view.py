"""NPC 记忆页：按时间列、按类型筛、按意思搜；没有记忆库时也不报错。"""

from __future__ import annotations


class FakeMemory:
    def __init__(self, items):
        self.items = items
        self.searched = None

    def list(self, npc):
        return list(self.items)

    def search(self, npc, q, top_k=5, where=None):
        self.searched = (q, where)
        return [m for m in self.items if "wood" in m["text"]]


def _m(text, kind, ts):
    return {"id": text, "text": text, "metadata": {"type": kind, "timestamp": ts, "location": "Camp"}}


def test_memories_newest_first_filtered_and_searched():
    from mind_view import memories_view

    mem = FakeMemory([
        _m("Ash asked for wood.", "dialogue", "2026-10-17T08:00:00"),
        _m("Picked up Wood1.", "action", "2026-10-17T09:00:00"),
        _m("Learned: the key is in the shed.", "fact", "2026-10-17T07:00:00"),
    ])
    view = memories_view(mem, "Sage")
    assert [m["text"] for m in view["memories"]] == ["Picked up Wood1.", "Ash asked for wood.",
                                                      "Learned: the key is in the shed."]
    assert view["types"] == {"dialogue": 1, "action": 1, "fact": 1} and view["total"] == 3
    assert view["memories"][0]["time"] == "10-17 09:00"

    only = memories_view(mem, "Sage", kind="dialogue")
    assert [m["text"] for m in only["memories"]] == ["Ash asked for wood."]

    found = memories_view(mem, "Sage", query="wood", kind="dialogue")
    assert mem.searched == ("wood", {"type": "dialogue"}) and len(found["memories"]) == 1
    assert memories_view(None, "Sage")["available"] is False


def test_routine_marks_the_current_slot_and_what_is_done():
    import json
    from unittest.mock import MagicMock

    from game_loop import AgentState, GameLoop
    from mind_view import routine_view

    raw = [
        {"start": 6, "end": 12, "location": "Forest", "activity": "gather wood"},
        {"start": 12, "end": 14, "location": "CampfireClearing", "activity": "eat", "social": True},
        {"start": 21, "end": 6, "location": "Shelter", "action": "sleep"},
    ]
    world = MagicMock()
    world.run_query = lambda *a, **k: [{"routine": json.dumps(raw)}]

    class Who:
        name = "Sage"

    loop = GameLoop(MagicMock(), verbose=False)
    state = AgentState(agent=Who())
    loop.agents = [state]
    loop.sim_time = 25.0  # 08:00 on day 1
    view = routine_view(world, "Sage", loop)
    first, lunch, night = view["slots"]
    assert first == {"hours": "06:00-12:00", "where": "Forest", "what": "gather wood", "notes": "", "now": True,
                     "for": "", "pay": 0.0}
    assert not lunch["now"] and lunch["notes"] == "chats with people around"
    assert night["hours"] == "21:00-06:00" and night["what"] == "sleep"


def test_memories_show_game_time_when_they_have_it():
    from mind_view import memories_view
    from routine import format_clock

    mem = FakeMemory([
        {"id": "a", "text": "Old one.", "metadata": {"type": "action", "timestamp": "2026-10-17T08:00:00", "seq": 1}},
        {"id": "b", "text": "Same second, later.", "metadata": {"type": "action", "timestamp": "2026-10-17T08:00:00",
                                                               "seq": 2, "t": 90.0}},
    ])
    view = memories_view(mem, "Sage")
    assert [m["text"] for m in view["memories"]] == ["Same second, later.", "Old one."]
    assert view["memories"][0]["time"] == format_clock(90.0).split(" (")[0]
    assert view["memories"][1]["time"] == "10-17 08:00"


def test_agenda_lists_todos_and_contracts_both_ways(monkeypatch):
    from unittest.mock import MagicMock

    import arrangements
    import todos
    from mind_view import agenda_view

    hour = todos._hours(1)
    items = [
        {"type": "chore", "key": "feed", "text": "cook for the household", "since": 0},
        {"type": "deliver", "for": "Bo", "what": "kale", "pay": 3, "since": 0},
        {"type": "shift", "key": "s1", "text": "wait tables at Diner", "for": "Marta", "pay": 5,
         "start_t": 10 * hour, "end_t": 14 * hour, "since": 0},
    ]
    monkeypatch.setattr(todos, "load", lambda world, who: [dict(t) for t in items])
    monkeypatch.setattr(todos, "doable_now", lambda t: True)
    monkeypatch.setattr(todos, "owed_lines", lambda world, me, now=None: ["- Lin promised to get you eggs — not brought yet"])
    monkeypatch.setattr(arrangements, "employers_of", lambda world, who: ["Marta"])
    monkeypatch.setattr(arrangements, "workers_of", lambda world, me: [])
    loop = MagicMock()
    loop.sim_time = 26 * hour
    view = agenda_view(MagicMock(), "Ren", loop)
    assert view["error"] == ""
    kinds = [t["kind"] for t in view["todos"]]
    assert kinds == ["chore", "deliver", "shift"]
    assert view["todos"][0]["text"] == "Cook for the household" and view["todos"][0]["detail"] == "their work"
    assert view["todos"][1]["text"] == "Get kale for Bo" and "promised Bo" in view["todos"][1]["detail"]
    assert "pays 3 cash" in view["todos"][1]["detail"]
    assert "told Marta they'd be there" in view["todos"][2]["detail"] and "pays 5 cash" in view["todos"][2]["detail"]
    assert view["owed"] == ["Lin promised to get you eggs — not brought yet"]
    assert view["works_for"] == ["Marta"] and view["employs"] == []


def test_agenda_errors_do_not_break_the_page(monkeypatch):
    from unittest.mock import MagicMock

    import todos
    from mind_view import agenda_view

    def boom(world, who):
        raise RuntimeError("db down")

    monkeypatch.setattr(todos, "load", boom)
    view = agenda_view(MagicMock(), "Ren", None)
    assert view["todos"] == [] and "db down" in view["error"]
