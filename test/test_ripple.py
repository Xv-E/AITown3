"""延误往下传（agent/ripple.py）：Tove 晚了 → Kai 也要晚 → 早早告诉 Lia，或者换个办法 → 等着 Lia 的人又跟着晚。"""

from __future__ import annotations

import pytest

import contract_types
import deals
import deps
import excuses
import ripple
import todos
import when
from test_appointments import _clock, _talk, village  # noqa: F401
from test_purpose import loop, town  # noqa: F401
from test_star_room import bp  # noqa: F401


def _promise(world, helper, client, kind="stone", due=100.0):
    goal = contract_types.absolute(world, contract_types.thing_goal(client, kind))
    deal, said = deals.make(world, [client, helper], [deals.goal(helper, client, goal)], now=0.0, deadline=900.0)
    assert deal, said
    assert deals.set_time(world, deal, helper, when.by_time(due, 0.0))
    return deal["id"]


def _todo(world, who, deal_id):
    return next(t for t in todos.load(world, who) if t.get("deal") == deal_id)


def _chain(world, due=100.0, child_due=87.5):
    """Kai 答应 Lia，为它托了 Tove。"""
    top = _promise(world, "Kai", "Lia", due=due)
    sub = _promise(world, "Tove", "Kai", due=child_due)
    assert deps.link(world, "Kai", todos.key(_todo(world, "Kai", top)), sub) == ""
    return top, sub


def _put_off(world, deal_id, helper, due):
    deals.set_time(world, deals.load(world, deal_id), helper, when.by_time(due, 0.0), delayed=True)


def _acts(dlg):
    return [m["act"] for m in dlg["tags"]]


def test_in_time_nothing_is_said(village):  # noqa: F811
    top, _ = _chain(village)
    assert ripple.late(village, "Kai", _todo(village, "Kai", top), now=10.0) is None
    assert "delay" not in _acts(_talk(village, 10.0))


def test_told_it_comes_later_he_warns_her_long_before(village):  # noqa: F811
    top, sub = _chain(village)
    _put_off(village, sub, "Tove", 150.0)
    dlg = _talk(village, 10.0)
    assert _acts(dlg)[:2] == ["delay", "allow"], dlg
    text = dlg["lines"][0]["text"]
    assert "Tove" in text, text
    t = _todo(village, "Kai", top)
    assert when.window(t)[1] >= 150 + when.HOUR
    assert ripple.late(village, "Kai", t, now=10.0) is None
    assert "delay" not in _acts(_talk(village, 12.0))


def test_past_its_time_with_no_word_it_counts_as_late_from_now(village):  # noqa: F811
    top, _ = _chain(village, due=100.0, child_due=50.0)
    t = _todo(village, "Kai", top)
    assert ripple.late(village, "Kai", t, now=80.0) is None
    assert ripple.late(village, "Kai", t, now=97.0) == 97.0 + when.HOUR


def test_if_she_will_not_wait_he_does_not_ask_every_time(village):  # noqa: F811
    top, sub = _chain(village)
    t = _todo(village, "Kai", top)
    t["delays"] = 1  # 已经拖过一回
    excuses._write(village, t)
    _put_off(village, sub, "Tove", 150.0)
    assert _acts(_talk(village, 10.0))[:2] == ["delay", "insist"]
    assert "delay" not in _acts(_talk(village, 12.0))
    assert when.window(_todo(village, "Kai", top))[1] == 100.0


def test_it_goes_on_to_whoever_waits_for_her(village):  # noqa: F811
    far = _promise(village, "Lia", "Mira", due=112.5)
    top, sub = _chain(village)
    assert deps.link(village, "Lia", todos.key(_todo(village, "Lia", far)), top) == ""
    _put_off(village, sub, "Tove", 150.0)
    lias = lambda: ripple.late(village, "Lia", _todo(village, "Lia", far), now=10.0)  # noqa: E731
    assert lias() is None, "nobody told her yet"
    _talk(village, 10.0)
    assert lias() > 150


def test_another_way_counts_only_if_there_is_time_for_it(village):  # noqa: F811
    top, sub = _chain(village, due=100.0)
    t = _todo(village, "Kai", top)
    assert ripple.other_way(village, "Kai", t, now=10.0), "he can break stone himself"
    assert not ripple.other_way(village, "Kai", t, now=99.0)
    ripple.switch(village, "Kai", t)
    assert deals.load(village, sub)["status"] != deals.OPEN and deals.load(village, top)["status"] == deals.OPEN


@pytest.mark.parametrize("way", [True, False])
def test_in_the_game_he_switches_or_goes_to_say_so_once(loop, monkeypatch, way):  # noqa: F811
    w = loop.world
    top = _promise(w, "Nora", "Milo", "lantern", due=100.0)
    sub = _promise(w, "Tess", "Nora", "lantern", due=87.5)
    assert deps.link(w, "Nora", todos.key(_todo(w, "Nora", top)), sub) == ""
    monkeypatch.setattr(ripple, "other_way", lambda *a, **k: way)
    nora = loop.get_agent_state("Nora")

    def said():
        return [t for t in todos.load(w, "Nora") if t.get("source") == ripple.SOURCE]

    loop._sweep_deps(nora)
    loop._flush_conflicts()
    assert not said() and deals.load(w, sub)["status"] == deals.OPEN
    _put_off(w, sub, "Tess", 150.0)
    for _ in range(2):
        loop._sweep_deps(nora)
        loop._flush_conflicts()
    if way:
        assert not said() and deals.load(w, sub)["status"] != deals.OPEN
        assert not _todo(w, "Nora", top).get("blocked_by")
    else:
        (t,) = said()
        assert t["goal"]["target_entity"] == "Milo" and "lantern" in t["goal"]["topic"]
        assert deals.load(w, sub)["status"] == deals.OPEN
        ripple.told(w, "Nora", "Milo", top, allowed=False)
        assert todos.review(w, "Nora") and _todo(w, "Nora", top)["told_late"]


def test_the_words_are_there_in_chinese(monkeypatch):
    import game_lang
    import talk_raw

    zh = game_lang.tables("zh")
    monkeypatch.setattr(game_lang, "tables", lambda *_a: zh)
    m = {"act": "delay", "by": "Kai", "to": "Lia", "about": "stone", "booked": when.by_time(150, 0), "waiting_on": ["Tove"]}
    assert "在等" in talk_raw.text_of(m, 0)


def test_she_goes_and_tells_him_herself(loop, monkeypatch):  # noqa: F811
    from agent_profile import AgentProfile

    w = loop.world
    loop.add_agent(AgentProfile.from_world(w, "Milo"), force_mock=True)
    top = _promise(w, "Nora", "Milo", "lantern", due=100.0)
    sub = _promise(w, "Tess", "Nora", "lantern", due=87.5)
    assert deps.link(w, "Nora", todos.key(_todo(w, "Nora", top)), sub) == ""
    monkeypatch.setattr(ripple, "other_way", lambda *a, **k: False)
    _put_off(w, sub, "Tess", 150.0)
    loop._sweep_deps(loop.get_agent_state("Nora"))
    loop._flush_conflicts()
    loop.force_mock = True  # 不用大模型拿主意：照清单办
    for _ in range(25):
        loop.tick(2.0)
        t = _todo(w, "Nora", top)
        if int(t.get("delays") or 0):
            break
    assert t["delays"] == 1 and when.window(t)[1] > 150 and loop.sim_time < 87.5, (t, loop.sim_time)
    assert not [x for x in todos.load(w, "Nora") if x.get("source") == ripple.SOURCE and not x.get("done")]
