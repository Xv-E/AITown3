"""日程上的班（shift）进待办清单：开工前一个钟头记上，到岗记几点到的，收工时拿掉；没去的记一笔。
去不去由大模型看着清单定（也能 Drop 说不去），代码不拽她过去。不连 Neo4j。"""

from __future__ import annotations

import json

import pytest

from fake_contracts import contract_query, contracts_of  # noqa: F401

from routine import DAY_LENGTH_SECONDS, RoutineSlot

HOUR = DAY_LENGTH_SECONDS / 24.0


def at(hour: float, day: int = 0) -> float:
    """第 day 天（从 0 算）几点的模拟时间（sim_time=0 是 6:00）。"""
    return day * DAY_LENGTH_SECONDS + (hour - 6.0) * HOUR


class World:
    def __init__(self):
        self.props = {}
        self.routines = {}
        self.coins = {}

    def run_query(self, q, **k):
        got = contract_query(self, q, k)
        if got is not None:
            return got
        if "RETURN p.todos AS v" in q:
            return [{"v": self.props.get(k["n"])}]
        if "SET p.todos = $v" in q:
            self.props[k["n"]] = k["v"]
            return []
        if "p.routine CONTAINS $m" in q:
            return [{"n": n} for n, r in self.routines.items() if k["m"] in (r or "")]
        if "RETURN p.routine AS r" in q:
            return [{"r": self.routines.get(k["n"])}]
        if "SET p.routine = $r" in q:
            self.routines[k["n"]] = k["r"]
            return []
        if "stacks:held" in q:
            return [{"n": self.coins.get(k["w"], 0)}]
        if "stacks:move" in q:  # money.pay：钞票转手（一叠减、一叠加）
            n = min(k["n"], self.coins.get(k["f"], 0))
            self.coins[k["f"]] = self.coins.get(k["f"], 0) - n
            self.coins[k["t"]] = self.coins.get(k["t"], 0) + n
            return [{"n": n}]
        return []


TAVERN = RoutineSlot(start=8, end=17, location="Tavern", activity="run the tavern", action="work")
HOME = RoutineSlot(start=21, end=6, location="Home", action="sleep")


@pytest.fixture
def world():
    return World()


def _items(world):
    """还欠着的班（契约里 open 的；长期约定不算）。"""
    return [c for c in contracts_of(world) if c["status"] == "open" and c["kind"] != "arrangement"]


def _statuses(world):
    return [c["status"] for c in contracts_of(world) if c["kind"] != "arrangement"]


def test_a_shift_goes_on_the_list_an_hour_before_it_starts(world):
    import todos

    assert todos.sync_shifts(world, "Ada", [TAVERN], now=at(6.5), here="Home")["new"] == []
    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(7.25), here="Home")
    assert [t["location"] for t in got["new"]] == ["Tavern"]
    lines = todos.lines(world, "Ada", now=at(7.25))
    assert lines == ["1. Be at Tavern (run the tavern) (Day 1 08:00–17:00, starts in 45 min)"]
    # 再过一遍不重复记
    assert todos.sync_shifts(world, "Ada", [TAVERN], now=at(7.5), here="Home")["new"] == []
    assert len(_items(world)) == 1


def test_the_shift_is_a_fallback_goal_not_a_forced_one(world):
    import todos

    todos.sync_shifts(world, "Ada", [TAVERN], now=at(7.5), here="Home")
    c = todos.candidates(world, "Ada")
    assert c[0]["goal"] == "Perform action" and c[0]["target_entity"] == "work" and c[0]["at_location"] == "Tavern"
    assert c[0]["source"] == "todo"
    assert todos.pick(world, "Ada", ["1"])["target_entity"] == "work"


def test_arriving_late_is_noted_and_the_shift_leaves_the_list(world):
    import todos

    todos.sync_shifts(world, "Ada", [TAVERN], now=at(7.5), here="Home")
    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(8.5), here="Tavern")
    assert len(got["arrived"]) == 1 and todos.lateness(got["arrived"][0]) == "30 min late"
    assert todos.lines(world, "Ada", now=at(8.5)) == [] and todos.candidates(world, "Ada") == []
    # 收工：算到过岗，拿掉
    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(17.1), here="Square")
    assert len(got["kept"]) == 1 and got["missed"] == [] and _items(world) == []
    assert _statuses(world) == ["done"]


def test_on_time_when_she_is_there_before_it_starts(world):
    import todos

    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(7.5), here="Tavern")
    assert todos.lateness(got["arrived"][0]) == "on time"


def test_a_shift_she_never_went_to_is_missed(world):
    import todos

    todos.sync_shifts(world, "Ada", [TAVERN], now=at(9), here="Home")
    assert "started 1 h ago" in todos.lines(world, "Ada", now=at(9))[0]
    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(17.2), here="Home")
    assert len(got["missed"]) == 1 and _statuses(world) == ["broken"]
    note = todos.memory_note(got["missed"][0], done=False)
    assert note == "I didn't go to Tavern to run the tavern."
    # 第二天照样记上新的一班
    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(7.5, day=1), here="Home")
    assert len(got["new"]) == 1


def test_she_can_say_she_is_not_going_and_it_does_not_come_back(world):
    import todos

    todos.sync_shifts(world, "Ada", [TAVERN], now=at(7.5), here="Home")
    t, why_not = todos.drop(world, "Ada", ["1"])
    assert t is not None and why_not == ""
    assert todos.memory_note(t, done=False, why="my mother is ill") == (
        "I didn't go to Tavern to run the tavern, because my mother is ill.")
    assert todos.sync_shifts(world, "Ada", [TAVERN], now=at(8), here="Home")["new"] == []
    assert todos.lines(world, "Ada", now=at(8)) == [] and todos.candidates(world, "Ada") == []
    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(17.1), here="Home")
    assert _statuses(world) == ["dropped"]
    assert got["missed"] == [] and _items(world) == []  # 说过不去：收工时悄悄拿掉，不再记「没去」


def test_shifts_across_midnight_and_numbering_skips_hidden_ones(world):
    import todos

    todos.sync_shifts(world, "Ada", [HOME], now=at(20.5), here="Tavern")
    todos.add_task(world, "Ada", "Keeper", {"goal": "Go to location", "target_entity": "Ford"}, now=at(20.5), text_="go Ford")
    got = todos.sync_shifts(world, "Ada", [HOME], now=at(22), here="Home")
    assert len(got["arrived"]) == 1
    # 到了家的那班不列，Ford 那件变成第 1 条
    assert todos.lines(world, "Ada", now=at(22))[0].startswith("1. Go Ford")
    assert todos.pick(world, "Ada", ["1"])["target_entity"] == "Ford"
    # 第二天 6 点收工
    got = todos.sync_shifts(world, "Ada", [HOME], now=at(6.2, day=1), here="Home")
    assert len(got["kept"]) == 1


# ---------- 契约：请她的人看得到 ----------

def test_her_own_shifts_are_owed_to_nobody(world):
    import todos

    todos.sync_shifts(world, "Ada", [TAVERN], now=at(7.5), here="Home")
    todos.sync_shifts(world, "Ada", [TAVERN], now=at(8.5), here="Tavern")
    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(10.5), here="Field")
    assert len(got["left"]) == 1
    got = todos.sync_shifts(world, "Ada", [TAVERN], now=at(11.5), here="Tavern")
    assert len(got["back"]) == 1
    assert todos.owed_lines(world, "Mara", now=at(11.5)) == [] and todos.owed_lines(world, "Ada", now=at(11.5)) == []


def test_a_promise_shows_on_the_side_of_whoever_was_promised(world):
    import todos

    goal = {"goal": "Go to location", "target_entity": "Ford"}
    todos.add_task(world, "Ada", "Keeper", goal, now=at(9), text_="go Ford")
    assert todos.owed_lines(world, "Keeper", now=at(11)) == ["- Ada promised to go Ford (on Day 1 09:00, 2 hours ago) — not done yet"]
    todos.on_action(world, "Ada", "move", ["Ada", "Lane", "Ford"], capability="travel")
    assert todos.review(world, "Ada")  # 她这边记了「办成」
    assert todos.owed_lines(world, "Keeper", now=at(12)) == ["- Ada promised to go Ford (on Day 1 09:00, 3 hours ago) — done"]
    assert _statuses(world) == ["done"]


def test_old_saves_move_their_promises_into_contracts(world):
    import todos

    old = {"type": "task", "for": "Keeper", "goal": {"goal": "Go to location", "target_entity": "Ford"},
           "text": "go Ford", "since": at(9)}
    world.props["Ada"] = json.dumps([old])
    assert [t["text"] for t in todos.load(world, "Ada")] == ["go Ford"]
    todos.save(world, "Ada", todos.load(world, "Ada"))
    assert world.props["Ada"] is None and _statuses(world) == ["open"]  # 搬完了，身上不再记
    assert [t["text"] for t in todos.load(world, "Ada")] == ["go Ford"]  # 搬过去了，不会读出两份
