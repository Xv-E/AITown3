"""几日几点：记忆、待办、约定上带日期；对话里约的「第 3 天 9 点去集市」到点前不办。不连 Neo4j。"""

from __future__ import annotations

import pytest

from routine import dated, memory_line, parse_when, sim_time_of, stamp
from test_todos import Town


def test_stamp_and_parse_round_trip():
    now = sim_time_of(2, 10.5)
    assert stamp(now) == "Day 2 10:30"
    assert stamp(parse_when("day 3 14:00", now)) == "Day 3 14:00"
    assert stamp(parse_when("Day 3 at 2pm", now)) == "Day 3 14:00"
    assert stamp(parse_when("tomorrow morning", now)) == "Day 3 09:00"
    assert stamp(parse_when("tomorrow at 7", now)) == "Day 3 07:00"
    assert stamp(parse_when("明天 9点", now)) == "Day 3 09:00"
    assert stamp(parse_when("in 2 hours", now)) == "Day 2 12:30"
    # 没说哪天：今天还没到那个钟点就是今天，过了就是明天
    assert stamp(parse_when("14:00", now)) == "Day 2 14:00"
    assert stamp(parse_when("8am", now)) == "Day 3 08:00"
    assert parse_when("whenever", now) is None and parse_when("", now) is None


def test_memories_carry_their_day_and_time():
    t = sim_time_of(2, 8.5)
    assert dated("Bea asked me for water.", t) == "[Day 2 08:30] Bea asked me for water."
    assert memory_line({"text": "Saw Bob.", "metadata": {"t": t}}) == "[Day 2 08:30] Saw Bob."
    assert memory_line({"text": "Old one.", "metadata": {}}) == "Old one."  # 世界还没跑时记的：没有时间


def test_will_do_keeps_the_time_it_was_set_for():
    from dialogue_service import will_do_list

    assert will_do_list([{"do": "go", "what": "market", "at": "day 3 09:00"}]) == [
        {"do": "go", "what": "market", "at": "day 3 09:00"}]
    assert will_do_list([{"do": "go", "what": "market"}]) == [{"do": "go", "what": "market"}]


class Clocked(Town):
    """带模拟时钟的假世界（combat.now 读 WorldMeta.sim_time）。"""

    def __init__(self):
        super().__init__()
        self.sim_time = 0.0
        self.routines = {}

    def run_query(self, q, **k):
        if "WorldMeta" in q and "sim_time" in q:
            return [{"t": self.sim_time}]
        if "RETURN p.routine AS routine" in q:
            return [{"routine": self.routines.get(k["n"])}]
        return super().run_query(q, **k)


@pytest.fixture
def town():
    return Clocked()


def test_a_booked_errand_waits_until_near_the_time(town):
    import todos

    town.sim_time = sim_time_of(1, 10)
    at = sim_time_of(2, 9)  # 第 2 天 9 点去集市
    todos.add_task(town, "Ada", "Bea", {"goal": "Go to location", "target_entity": "Market"}, now=town.sim_time,
                   text_="go to Market", extra={"at_t": at})
    line = todos.lines(town, "Ada", now=town.sim_time)[0]
    assert "you promised Bea on Day 1 10:00" in line and "booked at Day 2 09:00, in 23 h" in line
    assert "not yet" in line
    assert todos.candidates(town, "Ada") == [] and todos.pick(town, "Ada", ["1"]) is None
    assert todos.on_action(town, "Ada", "move", ["Market"], capability="travel") == []  # 去早了不算

    town.sim_time = sim_time_of(2, 8.5)  # 到点前半个钟头：该动身了
    assert "not yet" not in todos.lines(town, "Ada", now=town.sim_time)[0]
    got = todos.candidates(town, "Ada")
    assert got and got[0]["target_entity"] == "Market" and "at Day 2 09:00" in got[0]["reason"]
    assert todos.pick(town, "Ada", ["1"])["target_entity"] == "Market"
    assert todos.on_action(town, "Ada", "move", ["Market"], capability="travel")
    t = todos.load(town, "Ada")[0]
    assert todos.memory_note(t, done=True) == "I did what I told Bea I would: go to Market (booked for Day 2 09:00)."


def test_a_booked_visit_is_not_done_by_already_being_there_early(town, monkeypatch):
    import todos

    town.sim_time = sim_time_of(1, 10)
    todos.add_task(town, "Ada", "Bea", {"goal": "Go to location", "target_entity": "Market"}, now=town.sim_time,
                   text_="go to Market", extra={"at_t": sim_time_of(2, 9)})
    monkeypatch.setattr(todos, "_already_there", lambda *a, **k: True)
    assert todos.review(town, "Ada") == []


HANDOVER = {"goal": "Achieve", "conditions": [
    {"op": "has_item", "person": "Bea", "item": "kind:bread", "count": 3, "base": 1}]}


def test_a_booked_handover_is_got_ready_first_then_handed_over(town, monkeypatch):
    """约好第 2 天 9 点给 Bea 两个面包：之前 6 小时内先备在自己手上，到点前一小时再交。"""
    import todos

    ready = {"Ada": False}
    monkeypatch.setattr(todos, "_conditions_hold",
                        lambda world, conds: conds[0]["person"] == "Ada" and ready["Ada"])
    town.sim_time = sim_time_of(1, 10)
    todos.add_task(town, "Ada", "Bea", HANDOVER, now=town.sim_time, text_="see that Bea has 2 bread",
                   extra={"at_t": sim_time_of(2, 9)})
    t = todos.load(town, "Ada")[0]
    assert todos.prep_goal(t, "Ada") == {"goal": "Achieve", "conditions": [
        {"op": "has_item", "person": "Ada", "item": "kind:bread", "count": 2}]}

    # 还早：不备也不交
    assert todos.candidates(town, "Ada") == [] and todos.pick(town, "Ada", ["1"]) is None
    assert "not yet, get it ready nearer the time" in todos.lines(town, "Ada", now=town.sim_time)[0]

    # 交之前 6 小时内：先去备
    town.sim_time = sim_time_of(2, 4)
    got = todos.candidates(town, "Ada")
    assert len(got) == 1 and got[0]["prep"] and got[0]["conditions"][0]["person"] == "Ada"
    assert "Get it ready" in got[0]["reason"] and "at Day 2 09:00" in got[0]["reason"]
    assert todos.pick(town, "Ada", ["1"])["conditions"][0]["person"] == "Ada"
    assert "get it ready first" in todos.lines(town, "Ada", now=town.sim_time)[0]

    # 备好了：等到点
    ready["Ada"] = True
    assert todos.candidates(town, "Ada") == [] and todos.pick(town, "Ada", ["1"]) is None
    assert "you have it ready, hand it over nearer the time" in todos.lines(town, "Ada", now=town.sim_time)[0]

    # 到点前一小时：交
    town.sim_time = sim_time_of(2, 8.25)
    got = todos.candidates(town, "Ada")
    assert len(got) == 1 and not got[0].get("prep") and got[0]["conditions"][0]["person"] == "Bea"


def test_a_handover_deed_keeps_its_time_into_the_deal_term():
    from dialogue_service import deed_term

    t = deed_term("Ada", "Bea", {"do": "give", "what": "bread", "at": "tonight"}, step=1)
    assert t["kind"] == "give" and t["at"] == "tonight"


TAVERN = [{"start": 8, "end": 17, "location": "Tavern", "activity": "run the tavern"}]


def _go(town, at, place="Market", who="Bea"):
    import todos

    return todos.add_task(town, "Ada", who, {"goal": "Go to location", "target_entity": place},
                          now=town.sim_time, text_=f"go to {place}", extra={"at_t": at})


def test_a_booked_errand_during_her_shift_is_marked_as_a_clash(town):
    import todos

    town.routines["Ada"] = TAVERN
    town.sim_time = sim_time_of(1, 18)
    _go(town, sim_time_of(2, 9))  # 第 2 天 9 点去集市：她 8–17 点在酒馆上班
    line = todos.lines(town, "Ada", now=town.sim_time)[0]
    assert "clashes with your shift at Tavern (run the tavern), Day 2 08:00–17:00" in line


def test_two_bookings_at_once_in_different_places_point_at_each_other(town):
    import todos

    town.sim_time = sim_time_of(1, 18)
    _go(town, sim_time_of(2, 9))
    _go(town, sim_time_of(2, 9.5), place="Well", who="Cid")
    _go(town, sim_time_of(2, 12), place="Well", who="Dee")  # 不重叠
    got = todos.lines(town, "Ada", now=town.sim_time)
    assert got[0].endswith("— clashes with #2") and got[1].endswith("— clashes with #1")
    assert "clashes" not in got[2]


def test_same_place_or_unknown_place_is_no_clash(town):
    import todos

    town.routines["Ada"] = [{"start": 8, "end": 17, "location": "Market"}]
    town.sim_time = sim_time_of(1, 18)
    _go(town, sim_time_of(2, 9))  # 本来就在集市上班
    todos.add_task(town, "Ada", "Bea", HANDOVER, now=town.sim_time, text_="see that Bea has 2 bread",
                   extra={"at_t": sim_time_of(2, 9)})  # 交东西：在哪儿交说不准
    assert not any("clashes" in x for x in todos.lines(town, "Ada", now=town.sim_time))


def test_in_talk_she_sees_her_schedule_when_a_time_comes_up(town):
    from dialogue_service import schedule_brief

    town.routines["Ada"] = TAVERN
    town.sim_time = sim_time_of(1, 18)
    assert schedule_brief(town, "Ada", "Nice weather.", town.sim_time) == []  # 没说到时间、也没约过：不列
    got = schedule_brief(town, "Ada", "Can you meet me at the market tomorrow at 9?", town.sim_time)
    assert got[0].startswith("Your schedule") and "- your shift at Tavern (run the tavern), Day 2 08:00–17:00" in got
    assert "They are asking about Day 2 09:00: you are busy then — your shift at Tavern" in " ".join(got)
    assert "offer a time that suits you" in got[-1]
    got = schedule_brief(town, "Ada", "How about tomorrow at 6pm then?", town.sim_time)
    assert "They are asking about Day 2 18:00: you have nothing on then" in " ".join(got)

    _go(town, sim_time_of(2, 9))  # 约过了：不说时间也列，冲突标出来
    got = schedule_brief(town, "Ada", "Nice weather.", town.sim_time)
    assert any(x.startswith("- Day 2 09:00: go to Market for Bea — clashes with your shift at Tavern") for x in got)


def test_a_shift_she_said_she_would_skip_is_free_time(town):
    import todos

    town.routines["Ada"] = TAVERN
    town.sim_time = sim_time_of(2, 7.5)
    from routine import parse_routine

    todos.sync_shifts(town, "Ada", parse_routine(TAVERN), now=town.sim_time, here="Home")
    todos.drop(town, "Ada", ["1"], why="day off")
    _go(town, sim_time_of(2, 9))
    assert not any("clashes" in x for x in todos.lines(town, "Ada", now=town.sim_time))


def test_a_time_that_cant_be_read_is_still_shown_not_taken_as_any_time(town):
    import todos

    town.sim_time = sim_time_of(1, 10)
    todos.add_task(town, "Ada", "Bea", {"goal": "Go to location", "target_entity": "Market"}, now=town.sim_time,
                   text_="go to Market", extra={"at_said": "after work"})
    assert 'they wanted it "after work" (no clock time set' in todos.lines(town, "Ada", now=town.sim_time)[0]


def test_she_can_look_up_her_schedule_with_a_tool(town):
    from npc_tools import NpcToolbox

    town.routines["Ada"] = TAVERN
    town.sim_time = sim_time_of(1, 18)
    box = NpcToolbox(town, "Ada", phase="talk", can_act=False)
    got = box.call("check_schedule", {"when": "tomorrow at 9"})
    assert got.get("ok", True) is not False, got
    res = got.get("result", got)
    assert "your shift at Tavern (run the tavern), Day 2 08:00–17:00" in res["schedule"]
    assert res["at_that_time"].startswith("Day 2 09:00: you are busy then")
    res = box.call("check_schedule", {"when": "tomorrow 7pm"})
    assert "you have nothing on then" in res.get("result", res)["at_that_time"]
