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
        self.where = {}  # 人 -> 在哪儿（没写的不知道在哪）

    def run_query(self, q, **k):
        if "RETURN p.intents AS v" in q:
            return [{"v": self.props.get(("intents", k["n"]))}]
        if "SET p.intents = $v" in q:
            self.props[("intents", k["n"])] = k["v"]
            return []
        if "-[:LOCATED_AT]->(l) RETURN l.name AS l" in q:
            return [{"l": self.where[k["n"]]}] if k["n"] in self.where else []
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
    assert line.endswith("— someone could get you water (Ask for help)")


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


def test_asking_a_person_right_here_means_going_to_talk_to_them(town):
    import intents

    _stuck(town)
    town.where.update(Ada="Yard", Bea="Yard")
    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help", "target_entity": "Bea", "args": []}, now=1)
    # 没写东西：用卡着的打算缺的那样
    assert goal["goal"] == "Gain information" and goal["target_entity"] == "Bea"
    assert goal["reason"].startswith("Ask Bea to get me water: I need it to")
    assert said == "Going to ask Bea to get water"
    assert contracts_of(town) == []  # 他还没答应：没有契约


def test_asking_someone_elsewhere_waits_until_she_runs_into_them(town):
    """不在身边的人：不专门跑去找，记成碰上了再问（被动的待办），碰上了才进候选。"""
    import intents
    import todos

    _stuck(town)
    town.where.update(Ada="Yard", Bea="Mill")
    goal, said = intents.ask(town, "Ada", {"goal": "Ask for help", "target_entity": "Bea", "args": ["water"]}, now=1)
    assert goal is None and said == "Will ask Bea to get water next time you run into them"
    [t] = todos.meets(town, "Ada")
    assert t["meet"] == "Bea" and t["goal"] == {"goal": "Gain information", "target_entity": "Bea"}
    assert t["topic"].startswith("Ask Bea to get me water")
    assert todos.candidates(town, "Ada") == []  # 被动：平常不进候选
    [line] = todos.lines(town, "Ada", now=1)
    assert "when you next run into Bea; no need to go looking" in line
    # 同一件不重复记
    _, said = intents.ask(town, "Ada", {"goal": "Ask for help", "target_entity": "Bea", "args": ["water"]}, now=2)
    assert said == "You are already waiting to ask Bea for water when you meet"

    # 碰上了：标上，进候选；走开了又摘掉
    [met] = todos.on_meet(town, "Ada", ["Bea"])
    assert met["meet"] == "Bea"
    assert todos.on_meet(town, "Ada", ["Bea"]) == []  # 已经标过了
    [c] = todos.candidates(town, "Ada")
    assert c["goal"] == "Gain information" and c["target_entity"] == "Bea" and c["reason"].startswith("Bea is right here")
    assert "Bea is here now" in todos.lines(town, "Ada", now=2)[0]
    todos.on_meet(town, "Ada", [])
    assert todos.candidates(town, "Ada") == []

    # 跟她说上话就办成了
    assert todos.on_action(town, "Ada", "talk", ["Ada", "Bea", "Yard"])
    [done] = todos.review(town, "Ada")
    assert done["meet"] == "Bea" and todos.meets(town, "Ada") == []


def test_waiting_for_a_thing(town):
    import todos

    t = todos.add_meet(town, "Ada", "herb_patch", {"goal": "Collect item", "target_entity": "kind:herbs"},
                       now=0, text_="pick herbs when you pass a herb patch", thing=True)
    assert t["meet_type"] == "thing"
    assert todos.on_meet(town, "Ada", ["herb_patch"]) == []  # 人名不算东西
    [met] = todos.on_meet(town, "Ada", [], ["Patch1", "herb_patch"])
    assert met["key"] == t["key"]
    # 想主动去也行：Do to-do 照样换成那条的目标
    goal = todos.pick(town, "Ada", ["1"])
    assert goal["goal"] == "Collect item"
    removed, _ = todos.drop(town, "Ada", ["1"], why="no time")
    assert removed["key"] == t["key"] and todos.meets(town, "Ada") == []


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
    town.where.update(Ada="Yard", Oren="Yard")
    goal, _ = intents.ask(town, "Ada", {"goal": "Ask for help", "target_entity": "Oren", "args": ["water"]}, now=4)
    assert goal["target_entity"] == "Oren"
