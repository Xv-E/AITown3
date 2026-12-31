"""说好了时间的事：迟到、失约、约好见面等人、当面拖后（规则 contracts.pl，标签 talk_tags.py）。"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

import deals
import talk_tags
import todos
import when

HOUR = when.HOUR


@pytest.fixture
def village(world, monkeypatch):
    from director import build_from_blueprint, load_world
    import llm_router

    def refuse(*_a, **_k):
        raise AssertionError("a model was called")

    monkeypatch.setattr(llm_router, "invoke_primary", refuse)
    build_from_blueprint(world, load_world("riverbend"), clear=True)
    _clock(world, 0.0)
    return world


def _clock(world, t):
    world.run_query("MERGE (m:WorldMeta {name: 'WorldMeta'}) SET m.sim_time = $t", t=float(t))


def _go(world, who, place):
    world.run_query("MATCH (p:Person {name: $p})-[r:LOCATED_AT]->() DELETE r", p=who)
    world.run_query("MATCH (p:Person {name: $p}), (l:Location {name: $l}) MERGE (p)-[:LOCATED_AT]->(l)", p=who, l=place)


def _tick(world, t):
    """时间到 t，过一个检查周期。"""
    import rulebook

    _clock(world, t)
    return rulebook.tick(world, t - 6.25, t) or {}


def _regard(world, me, other):
    rows = world.run_query("MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) RETURN properties(r) AS p", a=me, b=other)
    return json.dumps(rows[0]["p"], default=str) if rows else ""


def _meet(world, at=100.0):
    terms = [{"kind": "do", "by": "Kai", "for": "Lia", "do": {"do": "meet", "what": "Forest"}}]
    real = deals._book
    deals._book = lambda *_a: {"when": when._at(at), "win": [at, at]}
    try:
        deal, said = deals.make(world, ["Kai", "Lia"], terms, now=0.0)
    finally:
        deals._book = real
    assert deal, said
    return deal


def _statuses(world):
    return {r["to"]: r["s"] for r in world.run_query(
        "MATCH (c:Contract {kind: 'task'}) WHERE c.deal IS NOT NULL RETURN c.to AS to, c.status AS s")}


def test_a_meeting_is_on_both_lists(village):
    _meet(village)
    assert [t["meet"] for w in ("Kai", "Lia") for t in todos.load(village, w)] == ["Lia", "Kai"]


def test_arriving_is_not_meeting_and_the_first_one_waits(village):
    deal = _meet(village)
    _go(village, "Kai", "Forest")
    _go(village, "Lia", "Village")
    _clock(village, 95)
    assert todos.review(village, "Kai") == []
    (t,) = todos.load(village, "Kai")
    assert t["arrived_t"] == 95 and todos.goal_of(t)["target_entity"] == "wait"
    _tick(village, 106.25)
    assert _statuses(village) == {"Kai": "open", "Lia": "open"}
    _go(village, "Lia", "Forest")
    _tick(village, 112.5)
    assert _statuses(village) == {"Kai": "done", "Lia": "done"}
    assert deals.load(village, deal["id"])["status"] == deals.DONE
    assert "late_word" in _regard(village, "Kai", "Lia") and "late_word" not in _regard(village, "Lia", "Kai")


def test_whoever_never_comes_broke_their_word_not_the_one_who_waited(village):
    _meet(village)
    _go(village, "Kai", "Forest")
    _go(village, "Lia", "Village")
    _clock(village, 100)
    todos.review(village, "Kai")
    _tick(village, 118.75)
    assert _statuses(village) == {"Kai": "done", "Lia": "broken"}
    assert "broke_word" in _regard(village, "Kai", "Lia") and "broke_word" not in _regard(village, "Lia", "Kai")


def _ask_for(world, kind="stone", need=None, now=0.0):
    import asking
    from contract_types import goal_text, thing_goal

    asking.set_topic(world, "Lia", "Kai", f"get me {kind}", now=now, ask=goal_text(thing_goal("Lia", kind)), kind=kind, need=need)


def _talk(world, now):
    import asking
    from dialogue_service import handle_talk_dialogue

    _clock(world, now)
    got = handle_talk_dialogue(world, "Lia", "Kai", "Village", force_mock=True,
                               loop=NS(sim_time=now, talk_plan=lambda n: None))
    asking.clear_topic(world, "Lia")  # 平时由 game_loop._after_talk 清
    return got


def _kais(world):
    return next(t for t in todos.load(world, "Kai") if t.get("deal") and not t.get("waiting"))


def test_a_helper_says_when_and_it_is_booked(village):
    _ask_for(village)
    dlg = _talk(village, 0.0)
    assert [m["act"] for m in dlg["tags"]][:2] == ["request", "agree"], dlg
    start, due = dlg["tags"][1]["booked"]["win"]
    assert start == 0.0 and 37.5 < due < 75.0, "a stone from next door: some hours, not the whole day"
    assert f"by {when.stamp(due)}" in dlg["lines"][1]["text"]
    assert when.window(_kais(village)) == (0.0, due)


def test_a_helper_at_work_does_it_after_the_shift_or_says_no(village):
    village.run_query("MATCH (p:Person {name: 'Kai'}) SET p.routine = $r",
                      r=json.dumps([{"start": 6, "end": 10, "location": "Village", "action": "work"}]))
    _ask_for(village, need=40.0)
    assert [m["act"] for m in _talk(village, 10.0)["tags"]][:2] == ["request", "refuse"]
    _ask_for(village, need=80.0)
    dlg = _talk(village, 10.0)
    assert "by Day 1 12:24" in dlg["lines"][0]["text"]
    assert dlg["tags"][1]["booked"]["win"] == [50.0, 80.0]


def test_a_longer_job_is_promised_for_later_and_refused_when_it_cannot_make_it(village):
    def due(takes, need=None):
        got = when.offer(village, "Kai", 0.0, need, takes)
        return got and got["win"][1]

    assert due(5) < due(40) < due(100)
    assert due(None) == 75.0
    assert due(40, need=30.0) is None and due(5, need=30.0) == 30.0


def test_after_the_shift_is_not_said_of_a_job_that_takes_longer(village):
    village.run_query("MATCH (p:Person {name: 'Kai'}) SET p.routine = $r",
                      r=json.dumps([{"start": 6, "end": 10, "location": "Village", "action": "work"}]))
    assert when.offer(village, "Kai", 10.0, takes=5.0)["when"]["k"] == "after"
    assert when.offer(village, "Kai", 10.0, takes=60.0)["win"] == [50.0, 50 + 2 * 60 + 37.5]


def test_the_time_a_plan_takes_counts_every_step_and_the_way_there(village):
    from action_timing import get_action_duration, plan_seconds
    from contract_types import absolute, thing_goal
    from goal_feasibility import assess_goal

    _go(village, "Kai", "Village")
    res = assess_goal(village, "Kai", {"goal": "Achieve", "conditions": absolute(village, thing_goal("Lia", "stone"))})
    assert res.ok, res.reason
    whole = plan_seconds(village, "Kai", res.plan)
    assert whole > plan_seconds(village, "Kai", res.plan[:-1]) > 0
    still = sum(get_action_duration(n, args=list(a), world=village) for n, a in res.plan if n != "move")
    assert whole > still, (whole, res.plan)
    assert plan_seconds(village, "Kai", res.plan, ["cook it"]) == whole + 1.0


def test_late_is_put_off_once_by_asking(village):
    _ask_for(village)
    _talk(village, 0.0)
    assert "delay" not in [m["act"] for m in _talk(village, 30.0)["tags"]]
    due = when.window(_kais(village))[1]
    dlg = _talk(village, due - 5)
    assert [m["act"] for m in dlg["tags"]][:2] == ["delay", "allow"], dlg
    later = when.window(_kais(village))[1]
    assert later > due + 30
    assert [m["act"] for m in _talk(village, later - 5)["tags"]][:2] == ["delay", "insist"]


def test_long_past_its_time_it_is_broken(village):
    _ask_for(village)
    _talk(village, 0.0)
    due = when.window(_kais(village))[1]
    _tick(village, 6.25 * ((due + 50) // 6.25))
    assert _kais(village)
    _tick(village, 6.25 * ((due + 50) // 6.25 + 1))
    assert not [t for t in todos.load(village, "Kai") if t.get("deal")]
    assert "broke_word" in _regard(village, "Lia", "Kai")


def test_done_late_is_late_not_broken(village):
    _ask_for(village)
    _talk(village, 0.0)
    t = _kais(village)
    due = when.window(t)[1]
    _clock(village, due + 5)
    assert not todos.was_late(village, t), "half an hour's grace"
    _clock(village, due + 15)
    assert todos.was_late(village, t)


def test_the_times_have_chinese_words(monkeypatch):
    import game_lang
    import talk_raw

    zh = game_lang.tables("zh")
    monkeypatch.setattr(game_lang, "tables", lambda *_a: zh)
    say = {"by": "Kai", "to": "Lia", "about": ""}
    assert "第 1 天 12:00 前" in talk_raw.text_of({**say, "act": "agree", "booked": when.by_time(75, 0)}, 0)
    after = {"when": {"k": "after", "of": {"k": "shift", "who": "Kai", "day": 1}}, "win": [50, 87.5]}
    assert "第 1 天Kai下班后" in talk_raw.text_of({**say, "act": "agree", "booked": after}, 0)
    assert "第 1 天 10:00 到 12:00" in talk_raw.text_of({**say, "act": "delay", "booked": when.between(50, 75)}, 0)
