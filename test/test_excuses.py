"""误了事，是谁害的：说出来、信不信、改账（agent/excuses.py，规则在 contracts.pl）。"""

from __future__ import annotations

import pytest

import excuses
import todos
import when
from test_appointments import _ask_for, _clock, _go, _kais, _talk, _tick, village  # noqa: F401
from test_conflict_owed import LAMP, _give, _put, _scene, _take
from test_purpose import loop, town  # noqa: F401
from test_star_room import bp  # noqa: F401


def _heat(world, a, b, kind):
    rows = world.run_query("MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) RETURN properties(r) AS p", a=a, b=b)
    return (rows[0]["p"] if rows else {}).get(f"h__{kind}__to_me", 0)


def _acts(dlg):
    return [m["act"] for m in dlg["tags"]]


def _booked(world, late=0.3, by="Tove", **more):
    """Kai 答应给 Lia 弄石头，by 拿走了他要用的东西，误了 late。返回说好的时间。"""
    _ask_for(world)
    _talk(world, 0.0)
    t = _kais(world)
    held = {"by": by, "item": "Pick", "place": "Quarry", "t": 1.0, "late": late, "late_was": 0.0, **more}
    assert excuses.note(world, "Kai", todos.key(t), held)
    return when.window(t)[1]


def _pick(world):
    world.run_query("MATCH (l:Location {name: 'Quarry'}) CREATE (:Item {name: 'Pick', portable: true})-[:LOCATED_AT]->(l)")


def _hand_over_late(world, at):
    """Kai 迟着把石头交给 Lia。"""
    _clock(world, at)
    k = todos.key(_kais(world))
    t = todos.by_key(world, "Kai", k)
    todos.close(world, "Kai", k, status="done")
    todos.settle(world, "Kai", t, "kept")


def test_told_and_believed_the_blame_moves_by_share(village):
    due = _booked(village, late=0.3)
    _hand_over_late(village, due + 25)  # 迟了 0.5
    assert _heat(village, "Lia", "Kai", "late_word") == 1.0 and _heat(village, "Lia", "Tove", "held_up") == 0
    dlg = _talk(village, due + 25)
    assert _acts(dlg)[:2] == ["excuse", "accept"], dlg
    assert "Tove" in dlg["lines"][0]["text"] and "Pick" in dlg["lines"][0]["text"]
    assert _heat(village, "Lia", "Kai", "late_word") == pytest.approx(0.4, abs=0.02)
    assert _heat(village, "Lia", "Tove", "held_up") == pytest.approx(0.15, abs=0.01)
    assert "excuse" not in _acts(_talk(village, due + 26)), "said once"


def test_what_would_have_been_late_anyway_is_still_his(village):
    due = _booked(village, late=0.5, late_was=0.4)
    _hand_over_late(village, due + 25)
    _talk(village, due + 25)
    assert _heat(village, "Lia", "Kai", "late_word") == pytest.approx(0.8, abs=0.02)


def test_on_time_after_all_there_is_nothing_to_explain(village):
    due = _booked(village)
    _hand_over_late(village, due - 1)
    assert "excuse" not in _acts(_talk(village, due + 1))


def test_no_longer_held_up_it_is_struck_out(village):
    due = _booked(village)
    k = todos.key(_kais(village))
    assert excuses.note(village, "Kai", k, {"by": "Tove", "item": "Pick", "late": 0.0})
    _hand_over_late(village, due + 25)
    assert "excuse" not in _acts(_talk(village, due + 25))


def test_a_broken_promise_is_only_half_excused(village):
    due = _booked(village, late=1.0)
    _tick(village, 6.25 * ((due + 50) // 6.25 + 1))
    assert _heat(village, "Lia", "Kai", "broke_word") == 1.0
    now = 6.25 * ((due + 50) // 6.25 + 1)
    assert _acts(_talk(village, now))[:2] == ["excuse", "accept"]
    assert _heat(village, "Lia", "Kai", "broke_word") == pytest.approx(0.5, abs=0.02)


@pytest.mark.parametrize("why", ["he often breaks his word", "she saw it still there"])
def test_not_believed_nothing_changes(village, why):
    import dossier
    import knowledge

    due = _booked(village)
    if why.startswith("he"):
        dossier.record(village, "Lia", "Kai", "broke_word", "to_me", at=due)
    else:
        _pick(village)
        knowledge.learn(village, "Lia", {"Pick": ("Quarry", None)}, t=5.0)
    _hand_over_late(village, due + 25)
    assert _acts(_talk(village, due + 25))[:2] == ["excuse", "doubt"]
    assert _heat(village, "Lia", "Kai", "late_word") == pytest.approx(1.0, abs=0.02)
    assert _heat(village, "Lia", "Tove", "held_up") == 0
    assert "excuse" not in _acts(_talk(village, due + 26))


@pytest.mark.parametrize("t, source", [(0.5, "seen"), (5.0, "told:Mira")])
def test_seen_before_it_was_taken_or_only_heard_of_he_is_believed(village, t, source):
    import knowledge

    due = _booked(village)
    _pick(village)
    knowledge.learn(village, "Lia", {"Pick": ("Quarry", None)}, t=t, source=source)
    _hand_over_late(village, due + 25)
    assert _acts(_talk(village, due + 25))[:2] == ["excuse", "accept"]


def test_if_she_took_it_herself_she_has_no_one_else_to_blame(village):
    due = _booked(village, late=1.0, by="Lia")
    _hand_over_late(village, due + 25)
    dlg = _talk(village, due + 25)
    assert _acts(dlg)[:2] == ["excuse", "accept"]
    assert _heat(village, "Lia", "Kai", "late_word") == pytest.approx(0.0, abs=0.02)


def test_held_up_he_may_put_it_off_once_more(village):
    due = _booked(village)
    k = todos.key(_kais(village))
    todos.set_time(village, "Kai", k, when.by_time(due, 0.0), delayed=True)  # 已经拖过一回
    assert _acts(_talk(village, due - 5))[:3] == ["delay", "excuse", "allow"]
    t = _kais(village)
    assert when.window(t)[1] > due and "held_up" not in t
    assert _heat(village, "Lia", "Tove", "held_up") == pytest.approx(0.15, abs=0.01)
    assert _acts(_talk(village, when.window(t)[1] - 5))[:2] == ["delay", "insist"]


# ---------- 从东西被拿走起，走真的动作和游戏循环 ----------

def _nora_promised(lp, due):
    t = todos.add_task(lp.world, "Nora", "Milo", dict(LAMP), now=lp.sim_time, text_="get a lantern",
                       extra=when.by_time(due, lp.sim_time))
    lp.get_agent_state("Nora").last_goal = dict(LAMP, todo_key=todos.key(t))
    return todos.key(t)


def test_what_was_taken_is_noted_on_the_promise(loop):  # noqa: F811
    _scene(loop)
    k = _nora_promised(loop, loop.sim_time + 40)
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    held = todos.by_key(loop.world, "Nora", k)["held_up"]
    assert (held["by"], held["item"], held["late"]) == ("Tess", "Lantern1", 1.0) and held["place"]


@pytest.mark.parametrize("wait", [0, 60])
def test_given_back_in_time_it_is_no_excuse_and_too_late_it_is_for_what_it_cost(loop, wait):  # noqa: F811
    here = _scene(loop)
    k = _nora_promised(loop, loop.sim_time + 40)
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    loop.sim_time += wait
    loop.world.run_query("MATCH (:Person {name: 'Nora'})-[k:KNOWS]->(:Item {name: 'Lantern1'}) SET k.loc = $l, k.holder = null", l=here)
    _give(loop, "Lantern1", action="drop")
    loop._flush_conflicts()
    held = todos.by_key(loop.world, "Nora", k).get("held_up")
    assert held is None if not wait else 0.4 < held["late"] < 0.8, held


def test_nothing_is_noted_when_nobody_is_waiting(loop):  # noqa: F811
    _scene(loop)
    t = todos.add_self_task(loop.world, "Nora", dict(LAMP), now=0.0, extra=dict(when.by_time(40.0, 0.0), own=True))
    loop.get_agent_state("Nora").last_goal = dict(LAMP, todo_key=todos.key(t))
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    assert "held_up" not in todos.by_key(loop.world, "Nora", todos.key(t))


def test_from_the_taking_to_who_is_blamed(loop):  # noqa: F811
    """Tess 拿走了灯 → 时间过去，规则判 Nora 对 Milo 失约 → 见面说清楚 → 怪 Nora 的少一半，Tess 也记上一笔。"""
    from dialogue_service import handle_talk_dialogue

    here = _scene(loop)
    w = loop.world
    _nora_promised(loop, loop.sim_time + 40)
    _take(loop, "Lantern1")
    for _ in range(40):
        loop.tick(5.0, characters=[], instant=True, auto_plan=False)
        if _heat(w, "Milo", "Nora", "broke_word"):
            break
    before = _heat(w, "Milo", "Nora", "broke_word")
    assert before == 1.0 and _heat(w, "Milo", "Tess", "held_up") == 0, "he doesn't know why yet"
    _go(w, "Milo", here)
    dlg = handle_talk_dialogue(w, "Nora", "Milo", here, force_mock=True, loop=loop)
    assert [m["act"] for m in dlg["tags"]][:2] == ["excuse", "accept"], dlg
    assert _heat(w, "Milo", "Nora", "broke_word") == pytest.approx(0.5, abs=0.05)
    assert _heat(w, "Milo", "Tess", "held_up") == pytest.approx(0.5, abs=0.05)


def test_the_words_are_there_in_chinese(monkeypatch):
    import game_lang
    import talk_raw

    zh = game_lang.tables("zh")
    monkeypatch.setattr(game_lang, "tables", lambda *_a: zh)
    said = talk_raw.text_of({"act": "excuse", "by": "Kai", "to": "Lia", "about": "Pick", "who": "Tove"}, 0)
    assert "被耽误了" in said and "拿走的人" in said and "Tove" in said
