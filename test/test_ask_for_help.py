"""托人帮忙：卡住的打算缺一样东西，Ask for help 当面问人或挂委托板（都是 deliver 契约）；
有人答应了 / 挂着，打算写上在等谁、不过期。不连 Neo4j：用委托板测试的假世界。"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from fake_contracts import contracts_of
from test_board_contracts import Board, board  # noqa: F401


class Stuck(Board):
    """再加上人身上的 intents，和谁是人。"""

    def __init__(self):
        super().__init__()
        self.cash["Ada"] = 5
        self.people = {"Ada", "Oren", "Bea"}

    def run_query(self, q, **k):
        if "RETURN p.intents AS v" in q:
            return [{"v": self.props.get(("intents", k["n"]))}]
        if "SET p.intents = $v" in q:
            self.props[("intents", k["n"])] = k["v"]
            return []
        if "MATCH (p:Person {name: $n}) RETURN p.name AS n" in q:
            return [{"n": k["n"]}] if k["n"] in self.people else []
        return super().run_query(q, **k)


@pytest.fixture
def town(board, monkeypatch):  # noqa: F811
    import money

    w = Stuck()
    monkeypatch.setattr(money, "have", lambda world, who: world.cash.get(who, 0))
    return w


WATER = {"goal": "Collect item", "target_entity": "kind:water", "reason": "for the soup"}


def _stuck(world, goal=WATER, gaps=None):
    import intents

    intents.park(world, "Ada", goal, missing="you don't know where to find water", now=0, gaps=gaps)
    return intents.load(world, "Ada")[0]


def test_what_she_is_stuck_on(town):
    import intents

    it = _stuck(town)
    assert intents.wants(town, it) == ["water"]
    # 缺口里说的东西也算；世界里没有的种类不算
    other = {"goal_data": {"goal": "Perform action", "target_entity": "cook"},
             "gaps": [{"kind": "find", "what": "beans"}, {"kind": "learn", "what": "unicorn"},
                      {"kind": "reach", "what": "Hill"}]}
    assert intents.wants(town, other) == ["canned"]
    [line] = intents.lines(town, "Ada")
    assert line.endswith("— someone could get you water (Get with method 'ask')")


def test_asking_with_no_one_named_posts_it_on_the_board(town):
    import intents

    _stuck(town)
    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help", "args": ["water"]}, now=1)
    assert goal is None and said == "Posted a request on the board: water, paying 4"
    [c] = contracts_of(town)
    assert (c["from"], c["to"], c["kind"], c["status"]) == ("Ada", "", "deliver", "open")
    assert "I need it to Collect item -> kind:water" in c["data"]
    [line] = intents.lines(town, "Ada")
    assert line.endswith("— waiting: you asked for water on the board, nobody has taken it yet")
    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help", "args": ["water"]}, now=2)
    assert goal is None and said == "Your request for water is already on the board"
    assert len(contracts_of(town)) == 1


def test_asking_a_person_means_going_to_talk_to_them(town):
    import intents

    _stuck(town)
    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help", "target_entity": "Bea", "args": []}, now=1)
    # 没写东西：用卡着的打算缺的那样
    assert goal["goal"] == "Gain information" and goal["target_entity"] == "Bea"
    assert goal["reason"].startswith("Ask Bea to get me water: I need it to")
    assert said == "Going to ask Bea to get water"
    assert contracts_of(town) == []  # 他还没答应：没有契约


def test_unknown_things_and_not_a_person(town):
    import intents

    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help", "args": ["unicorn"]}, now=1)
    assert goal is None and "no such thing as unicorn" in said
    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help"}, now=1)
    assert goal is None and "needs args" in said
    # target 不是人：挂委托板
    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help", "target_entity": "Well", "args": ["water"]}, now=1)
    assert goal is None and said.startswith("Posted a request")


def test_a_promise_makes_her_wait_and_not_ask_again(town):
    import intents
    import todos

    it = _stuck(town)
    intents.ask(town, "Ada", {"goal": "Ask for help", "args": ["water"]}, now=1)
    t = todos.add(town, "Bea", "Ada", "water", now=2, why="I promised Ada")  # 当面答应：接下委托板上那张
    assert t["pay"] == 4
    [line] = intents.lines(town, "Ada")
    assert line.endswith("— waiting: Bea promised to get you water")
    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help", "target_entity": "Oren", "args": ["water"]}, now=3)
    assert goal is None and said == "Bea already promised to get you water"

    # 等着的时候不过期
    blocked = NS(ok=False, plan=[], already_satisfied=False, reason="no water yet")
    far = intents._hours(intents.KEEP_HOURS * 3)
    _, _, gone = intents.resume(town, "Ada", lambda g: blocked, now=far)
    assert not gone and intents.load(town, "Ada")[0]["since"] == far

    # 她放弃了：就又是单纯卡着，可以再托别人
    todos.drop(town, "Bea", ["1"], why="the well is dry")
    assert not intents.waiting_on(town, "Ada", it)
    goal, _ = intents.ask(town, "Ada", {"goal": "Ask for help", "target_entity": "Oren", "args": ["water"]}, now=4)
    assert goal["target_entity"] == "Oren"
