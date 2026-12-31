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


@pytest.mark.parametrize("said, at", [
    ("下午3点", "Day 2 15:00"), ("下午三点半", "Day 2 15:30"), ("明天下午3点20分", "Day 3 15:20"),
    ("今晚", "Day 2 20:00"), ("今晚八点", "Day 2 20:00"), ("晚上十点", "Day 2 22:00"), ("今晚12点", "Day 3 00:00"),
    ("明早", "Day 3 09:00"), ("明早七点", "Day 3 07:00"), ("明晚9点", "Day 3 21:00"), ("凌晨两点", "Day 3 02:00"),
    ("中午12点", "Day 2 12:00"), ("中午", "Day 2 12:00"), ("后天傍晚", "Day 4 18:00"), ("大后天上午十点", "Day 5 10:00"),
    ("第三天14点", "Day 3 14:00"), ("第十二天早上8点", "Day 12 08:00"), ("三点", "Day 2 15:00"), ("03:00", "Day 3 03:00"), ("5 am", "Day 3 05:00"),
    ("两小时后", "Day 2 12:30"), ("半个小时后", "Day 2 11:00"), ("一个半小时后", "Day 2 12:00"), ("20分钟后", "Day 2 10:50"),
    ("我每天都在，明天9点来吧", "Day 3 09:00"),
    ("tonight at 8", "Day 2 20:00"), ("3 o'clock at 3 in the afternoon", "Day 2 15:00"),
    ("tomorrow evening at 5", "Day 3 17:00"), ("tonight at 8pm", "Day 2 20:00"),
])
def test_a_time_said_with_its_part_of_the_day(said, at):
    assert stamp(parse_when(said, sim_time_of(2, 10.5))) == at


@pytest.mark.parametrize("said", ["每天早上", "早一点来", "快点", "下班后", "天黑前"])
def test_what_is_not_one_moment_stays_unparsed(said):
    assert parse_when(said, sim_time_of(2, 10.5)) is None


def test_tonight_said_after_midnight_is_this_night():
    assert stamp(parse_when("今晚两点", sim_time_of(2, 1))) == "Day 2 02:00"


def test_every_hour_has_one_clock_part_and_typical_hours_fit():
    from dayparts import CLOCK_ORDER, PARTS, clock_part, in_part

    assert {clock_part(h / 4) for h in range(96)} == set(CLOCK_ORDER)  # 没有空档（空档会 StopIteration）
    assert all(in_part(p.typical, name) for name, p in PARTS.items())


def test_rules_and_quests_use_the_same_clock_and_parts():
    """规则、任务线、Python 对「第几天」「什么时段」说法一致；凌晨也算新的一天。"""
    import json

    from dayparts import PARTS, in_part
    from prolog_engine import fact, solve
    from quest.spec import TIMES_OF_DAY
    from routine import day_index
    from rulebook import _day_fact, rule_files

    assert all(TIMES_OF_DAY[p] == PARTS[p][:2] for p in TIMES_OF_DAY)
    for hour in (2, 5.5, 6, 10, 12.5, 17.5, 23.5):
        t = sim_time_of(2, hour)
        rows = solve(rule_files(), [fact("g_now", t), _day_fact()],
                     "answers_json([D, Ps], (now(T), day(T, D), findall(P, in_part(P), Ps)), J)")
        [[day, parts]] = json.loads(rows[0]["J"])
        assert day + 1 == day_index(t) == 2
        assert set(parts) == {p for p in PARTS if in_part(hour, p)}


# ---------- 时间标签（when.py）----------

def _book(town, said, *, by="Ada", to="Bea", now=None):
    import when

    return when.book(town, said, town.sim_time if now is None else now, by=by, to=to)


FARM = [{"start": 10, "end": 14, "location": "Farm", "activity": "dig"},
        {"start": 21, "end": 6, "location": "Home", "action": "sleep"}]


@pytest.mark.parametrize("said, start, end", [
    ("tomorrow morning", (3, 6), (3, 12)), ("明早", (3, 6), (3, 12)), ("今晚", (2, 18), (2, 23)),
    ("today", (2, 0), (3, 0)), ("tomorrow", (3, 7), (3, 19)), ("the day after tomorrow", (4, 7), (4, 19)),
    ("before dark", (2, 10.5), (2, 21)), ("天黑前", (2, 10.5), (2, 21)), ("before 5pm", (2, 10.5), (2, 17)),
    ("5点前", (2, 10.5), (2, 17)), ("明天之前", (2, 10.5), (3, 0)), ("by tomorrow", (2, 10.5), (4, 0)),
    ("after lunch", (2, 14), (2, 17)), ("午饭后", (2, 14), (2, 17)), ("明天下午3点以后", (3, 15), (3, 18)),
    ("between 2 and 4", (2, 14), (2, 16)), ("明天下午2点到4点", (3, 14), (3, 16)), ("10-2pm tomorrow", (3, 10), (3, 14)),
    ("after work", (2, 17), (2, 20)), ("下班后", (2, 17), (2, 20)), ("明天下班后", (3, 17), (3, 20)),
    ("我下班后", (2, 14), (2, 17)), ("after my shift", (2, 14), (2, 17)), ("after your shift", (2, 17), (2, 20)),
    ("上班前", (2, 10.5), (3, 8)), ("下班前", (2, 10.5), (2, 17)),
    ("tonight at 8", (2, 20), (2, 20)), ("after work, at 8pm", (2, 20), (2, 20)), ("然后明天9点来", (3, 9), (3, 9)),
])
def test_a_time_said_becomes_a_span(town, said, start, end):
    """Ada 8–17 点在酒馆，Bea 10–14 点在田里；话是 Bea 说的，Ada 去办。现在是第 2 天 10:30。"""
    import when

    town.routines = {"Ada": TAVERN, "Bea": FARM}
    town.sim_time = sim_time_of(2, 10.5)
    got = when.window(_book(town, said))
    assert got == pytest.approx((sim_time_of(*start), sim_time_of(*end)))


@pytest.mark.parametrize("said", ["every morning", "每天早上", "whenever", "from 2 to 4 loaves"])
def test_what_names_no_time_keeps_the_words(town, said):
    assert _book(town, said) == {"at_said": said}


def test_after_work_without_any_shift_keeps_the_words(town):
    assert _book(town, "after work") == {"at_said": "after work"}


def _errand(town, said, place="Market"):
    import todos

    return todos.add_task(town, "Ada", "Bea", {"goal": "Go to location", "target_entity": place}, now=town.sim_time,
                          text_=f"go to {place}", extra=_book(town, said))


def test_after_work_moves_with_the_shift(town):
    import todos

    town.routines["Ada"] = TAVERN
    town.sim_time = sim_time_of(2, 10)
    _errand(town, "after work")
    assert "after Ada's shift on Day 2 (Day 2 17:00), in 7 h" in todos.lines(town, "Ada", now=town.sim_time)[0]
    town.routines["Ada"] = [dict(TAVERN[0], end=13)]  # 班改到 13 点下
    town.sim_time = sim_time_of(2, 13.5)
    assert "(Day 2 13:00), any time now" in todos.lines(town, "Ada", now=town.sim_time)[0]
    assert todos.candidates(town, "Ada")[0]["target_entity"] == "Market"
    town.routines["Ada"] = []  # 班没了：照原来算好的
    assert todos.due_at(todos.load(town, "Ada")[0]) is not None


def test_a_morning_is_the_whole_morning_and_before_dark_is_from_now(town):
    import todos

    town.sim_time = sim_time_of(1, 10)
    _errand(town, "tomorrow morning")
    town.sim_time = sim_time_of(2, 5.5)
    assert todos.candidates(town, "Ada") == []  # 约的是一段：没到不提前算
    town.sim_time = sim_time_of(2, 11)
    assert "any time now, 1 h left" in todos.lines(town, "Ada", now=town.sim_time)[0]
    assert len(todos.candidates(town, "Ada")) == 1
    _errand(town, "before dark", place="Well")
    assert len(todos.candidates(town, "Ada")) == 2


def test_a_loose_time_clashes_only_when_no_free_hour_is_left(town):
    import todos

    town.routines["Ada"] = TAVERN
    town.sim_time = sim_time_of(1, 18)
    _errand(town, "tomorrow morning")  # 6–8 点有空
    assert "clashes" not in todos.lines(town, "Ada", now=town.sim_time)[0]
    _errand(town, "tomorrow afternoon", place="Well")  # 12–18 点：17 点下班后还有一个钟头
    assert "clashes" not in " ".join(todos.lines(town, "Ada", now=town.sim_time))
    _errand(town, "between 1pm and 3pm tomorrow", place="Mill")  # 都在上班
    assert "clashes with your shift at Tavern" in todos.lines(town, "Ada", now=town.sim_time)[2]


def test_asked_about_a_span_she_says_when_she_is_free(town):
    from dialogue_service import schedule_brief

    town.routines["Ada"] = TAVERN
    town.sim_time = sim_time_of(1, 18)
    got = " ".join(schedule_brief(town, "Ada", "Come by tomorrow afternoon?", town.sim_time))
    assert "you have some time then, from Day 2 17:00" in got
    assert "you are busy then" in " ".join(schedule_brief(town, "Ada", "明天下午2点到4点来？", town.sim_time))
    assert "you have nothing on then" in " ".join(schedule_brief(town, "Ada", "下班后来一趟？", town.sim_time))


def test_an_old_save_with_a_single_moment_reads_as_an_exact_time():
    import todos

    t = {"type": "task", "for": "Bea", "goal": {"goal": "Go to location"}, "at_t": sim_time_of(2, 9)}
    assert todos.exact(t) and todos.when_text(t, sim_time_of(2, 8)) == "at Day 2 09:00, in 1 h"


@pytest.mark.parametrize("said, day, hour", [
    ("8 tonight", 1, 20), ("9 tomorrow", 2, 9), ("9 tomorrow morning", 2, 9), ("8 o'clock tonight", 1, 20),
    ("2 stews at 8 tonight", 1, 20), ("bring 2 stews, 7pm", 1, 19)])
def test_a_bare_number_next_to_the_day_is_the_hour(said, day, hour):
    from routine import parse_when

    assert parse_when(said, sim_time_of(1, 10)) == pytest.approx(sim_time_of(day, hour))


@pytest.mark.parametrize("said, day, hour", [
    ("seven thirty", 1, 19.5), ("Seven-thirty tomorrow", 2, 7.5), ("half past seven", 1, 19.5), ("half past 7 tonight", 1, 19.5),
    ("a quarter to eight tonight", 1, 19.75), ("quarter past three", 1, 15.25), ("twenty past six in the evening", 1, 18 + 1 / 3),
    ("ten to eight tonight", 1, 19 + 50 / 60), ("seven forty-five pm", 1, 19.75), ("seven oh five a.m. tomorrow", 2, 7 + 5 / 60),
    ("eight", 1, 20), ("eight o'clock tonight", 1, 20), ("eight o’clock tonight", 1, 20), ("at eight tonight", 1, 20),
    ("tomorrow at nine", 2, 9), ("nine tomorrow morning", 2, 9), ("two bowls at eight tonight", 1, 20),
    ("How about seven thirty? I'll have two bowls ready.", 1, 19.5), ("twelve thirty tonight", 2, 0.5), ("at three", 1, 15)])
def test_a_clock_time_in_english_words(said, day, hour):
    assert parse_when(said, sim_time_of(1, 10)) == pytest.approx(sim_time_of(day, hour))


@pytest.mark.parametrize("said", ["bring me two bowls", "at one point", "one by one", "after one more try", "thirty notes",
                                  "I need one or two", "seven thirty-cash orders" , "for two hours", "you and I at one table"])
def test_a_number_that_is_not_a_clock_time(said):
    assert parse_when(said, sim_time_of(1, 10)) is None


@pytest.mark.parametrize("said, now, at", [
    ("七点半", (1, 10), "Day 1 19:30"), ("8点", (1, 10), "Day 1 20:00"), ("at 8", (1, 7), "Day 1 08:00"),
    ("seven thirty", (1, 21), "Day 2 07:30"), ("07:30", (1, 10), "Day 2 07:30"), ("7:30am", (1, 10), "Day 2 07:30"),
    ("明天七点半", (1, 10), "Day 2 07:30")])
def test_an_hour_with_no_am_or_pm_is_the_next_one_to_come(said, now, at):
    assert stamp(parse_when(said, sim_time_of(*now))) == at


def test_a_count_next_to_the_day_is_not_the_hour():
    from routine import read_when

    for said in ("bring me one tomorrow", "I'll take two tomorrow"):
        got = read_when(said, sim_time_of(1, 10))
        assert (got.day, got.hour) == (2, None), said


def test_spans_and_deadlines_in_english_words():
    import when

    now = sim_time_of(1, 10)
    sh = lambda _w, _d: None
    for said, digits in (("before eight tonight", "before 8 tonight"), ("by half past seven", "by 7:30pm"),
                         ("between two and four", "between 2 and 4"), ("after seven thirty", "after 7:30pm")):
        a, b = (when.parse(x, now, shifts=sh) for x in (said, digits))
        assert a and when.span(a, sh) == pytest.approx(when.span(b, sh)), said


def test_the_day_is_said_as_today_or_tomorrow():
    import when

    now = sim_time_of(1, 10)
    sh = lambda _w, d: (sim_time_of(d, 9), sim_time_of(d, 20))

    def spoken(text):
        tag = when.parse(text, now, shifts=sh, by="Ren")
        return when.spoken({"when": tag, "win": list(when.span(tag, sh))}, now)

    assert spoken("by 4pm") == "by 16:00 today"
    assert spoken("tomorrow at 9") == "at 09:00 tomorrow"
    assert spoken("tomorrow morning") == "tomorrow, in the morning"
    assert spoken("after work") == "after Ren's shift today (20:00)"
    assert spoken("day 5 9am") == "at 09:00 on Day 5"
    assert "between 14:00 and 16:00 tomorrow" == spoken("tomorrow between 2pm and 4pm")
