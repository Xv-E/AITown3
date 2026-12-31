"""是谁做的（agent/deeds.py）：看见的人记得，没看见的问到了才知道，知道了才谢他、怪他。
在 Neo4j 测试库上跑（lab_star_room 世界）。Milo 在场看着，Nora 不在。"""

from __future__ import annotations

import pytest

import deeds
import talk_raw
import talk_tags
import todos
from test_conflict_owed import LAMP, _scene
from test_helping import _account, _do, _helped
from test_purpose import loop, town  # noqa: F401
from test_star_room import bp  # noqa: F401


def _move(lp, who, to):
    lp.world.run_query("MATCH (p:Person {name: $p})-[r:LOCATED_AT]->() DELETE r WITH p MATCH (l:Location {name: $l}) "
                       "CREATE (p)-[:LOCATED_AT]->(l)", p=who, l=to)


@pytest.fixture
def quay(loop):  # noqa: F811
    from agent_profile import AgentProfile

    here = _scene(loop)
    w = loop.world
    if loop.get_agent_state("Milo") is None:
        loop.add_agent(AgentProfile.from_world(w, "Milo"), force_mock=True)
    _move(loop, "Milo", here)
    away = w.run_query("MATCH (:Location {name: $l})-[:ADJACENT_TO]->(x) RETURN x.name AS x ORDER BY x LIMIT 1", l=here)[0]["x"]
    _move(loop, "Nora", away)
    todos.save(w, "Tess", [])
    nora = loop.get_agent_state("Nora")
    nora.last_goal, nora.current_plan = dict(LAMP), [("wait", ["Nora"])]
    loop.here, loop.away = here, away
    return loop


def _took(lp):
    return _account(lp.world, "Nora", "Tess", "took_needed")


def _back(lp):
    """Nora 回来看一眼；Tess 已经走了。"""
    _move(lp, "Tess", lp.away)
    _move(lp, "Nora", lp.here)
    lp._observe(lp.get_agent_state("Nora"), lp.here, places=True)


def _talk(lp, a="Nora", b="Milo"):
    from dialogue_service import handle_talk_dialogue

    tags = handle_talk_dialogue(lp.world, a, b, lp.here, force_mock=True, loop=lp)["tags"]
    lp.heard(a, b, [])
    lp.heard(b, a, [])
    lp._flush_conflicts()
    return tags


def test_who_took_it_is_found_out_by_asking_someone_who_saw(quay):
    w = quay.world
    _do(quay, "Tess", "pick_up", ["Tess", "Lantern1", quay.here])
    assert _took(quay) == 0 and not quay.conflicts, "she was not there"
    assert not deeds.question(w, "Nora", "Milo"), "she has not noticed yet"
    _back(quay)
    assert _took(quay) == 0, "it is gone, but who took it?"
    tags = _talk(quay)
    ask = next(m for m in tags if m["act"] == "who")
    said = next(m for m in tags if m.get("label") == "Deed")
    assert ask["by"] == "Nora" and "Tess" not in talk_tags.line_of(ask, 0.0) + talk_raw.text_of(ask, 0.0)
    assert talk_tags.line_of(said, quay.sim_time).startswith("Tess took Lantern1") and "Tess" in talk_raw.text_of(said, 0.0)
    assert _took(quay) == 1.0
    c = quay.conflicts[-1]
    assert (c["loser"], c["culprit"], c["item"], c["owed"]) == ("Nora", "Tess", "Lantern1", 1.0)
    assert not [m for m in _talk(quay) if m["act"] == "who"] and _took(quay) == 1.0, "once is enough"


def test_one_who_did_not_see_is_not_asked_twice_and_nobody_is_blamed(quay):
    w = quay.world
    _move(quay, "Milo", quay.away)
    _do(quay, "Tess", "pick_up", ["Tess", "Lantern1", quay.here])
    _back(quay)
    _move(quay, "Milo", quay.here)
    assert [m["act"] for m in _talk(quay) if m["act"] in ("who", "dunno")] == ["who", "dunno"]
    assert not [m for m in _talk(quay) if m["act"] == "who"]
    assert _took(quay) == 0 and not quay.conflicts
    assert deeds.question(w, "Nora", "Tess")[1]["who"] == "Tess", "whoever did it can say so"


def test_what_was_put_back_before_she_heard_is_held_against_nobody(quay):
    _do(quay, "Tess", "pick_up", ["Tess", "Lantern1", quay.here])
    _back(quay)
    _move(quay, "Tess", quay.here)
    _do(quay, "Tess", "drop", ["Tess", "Lantern1", quay.here])
    _talk(quay)
    assert _took(quay) == 0 and not quay.conflicts


def test_seeing_it_in_their_hands_is_knowing(quay):
    _do(quay, "Tess", "pick_up", ["Tess", "Lantern1", quay.here])
    nora = quay.get_agent_state("Nora")
    nora.last_decision_at = -1.0
    _move(quay, "Nora", quay.here)
    quay._queue_failure_conflict(nora, "pick_up", ["Nora", "Lantern1", quay.here], "not there")
    quay._flush_conflicts()
    assert _took(quay) == 1.0
    _talk(quay)
    assert len(quay.conflicts) == 1, "not counted again"


def test_finding_it_gone_does_not_tell_her_who(quay):
    _do(quay, "Tess", "pick_up", ["Tess", "Lantern1", quay.here])
    nora = quay.get_agent_state("Nora")
    nora.last_decision_at = -1.0
    _back(quay)
    quay._queue_failure_conflict(nora, "pick_up", ["Nora", "Lantern1", quay.here], "not there")
    quay._flush_conflicts()
    assert _took(quay) == 0 and not quay.conflicts


@pytest.mark.parametrize("locked", [True, False])
def test_help_and_harm_wait_for_the_name_alike(quay, monkeypatch, locked):
    """Nora 不在时箱子被打开 / 锁上了，辗转听说是谁：开的谢，锁的怪；听来的也能再告诉别人。"""
    import helping

    w = quay.world
    w.run_query("MATCH (l:Location {name: $l}) CREATE (:Item {name: 'Chest', item_kind: 'chest', portable: false, locked: $v})"
                "-[:LOCATED_AT]->(l)", l=quay.here, v=not locked)
    want = [{"op": "prop_eq", "entity": "Chest", "label": "Item", "prop": "locked", "value": False}]
    quay.get_agent_state("Nora").last_goal = {"goal": "Achieve", "conditions": want}
    pre = helping.look(w, "Tess")
    w.run_query("MATCH (c:Item {name: 'Chest'}) SET c.locked = $v", v=locked)
    quay._note_help(quay.get_agent_state("Tess"), "use", ["Chest"], (quay.here, pre))
    _back(quay)
    assert _helped(w) == _account(w, "Nora", "Tess", "set_back") == 0
    quay._puzzled = None  # 读档之后：从库里认回来
    _talk(quay)
    assert (_helped(w), _account(w, "Nora", "Tess", "set_back")) == ((0, 1.0) if locked else (1.0, 0))
    m = deeds.known(w, "Nora", words=["Chest"], besides="Lena")[0]
    assert m["who"] == "Tess" and m["src"] == "told:Milo" and "Milo told me" in deeds.line({**m, "by": "Nora"})


def test_anyone_who_asks_about_the_thing_is_told(quay):
    """不管关不关他的事：问起这样东西（这一类），看见的人就说得出；查案的也这么问。"""
    w = quay.world
    _do(quay, "Tess", "pick_up", ["Tess", "Lantern1", quay.here])
    for subject in ("lantern", "item:Lantern1"):
        import leads

        got = talk_tags.answers(w, "Milo", "Nora", "lantern" if subject == "lantern" else leads.node("Lantern1"))
        assert [m["who"] for m in got if m.get("label") == "Deed"] == ["Tess"], subject
    assert not [m for m in talk_tags.answers(w, "Milo", "Tess", "lantern") if m.get("label") == "Deed"], "she knows that herself"


def test_nobody_saw_and_nobody_minds_is_not_kept_and_old_ones_are_forgotten(quay):
    w = quay.world
    count = lambda: w.run_query("MATCH (d:Deed) RETURN count(d) AS n")[0]["n"]  # noqa: E731
    _move(quay, "Milo", quay.away)
    w.run_query("MATCH (l:Location {name: $l}) CREATE (:Item {name: 'Spoon1', item_kind: 'spoon', portable: true})-[:LOCATED_AT]->(l)",
                l=quay.here)
    _do(quay, "Tess", "pick_up", ["Tess", "Spoon1", quay.here])
    assert count() == 0
    _do(quay, "Tess", "pick_up", ["Tess", "Lantern1", quay.here])
    assert count() == 1
    quay.sim_time += 6 * 300
    _move(quay, "Milo", quay.here)
    _do(quay, "Tess", "drop", ["Tess", "Spoon1", quay.here])
    assert w.run_query("MATCH (d:Deed) RETURN d.thing AS x") == [{"x": "Spoon1"}]


def test_what_did_not_exist_before_is_nothing_to_one_who_was_away(quay, monkeypatch):
    import helping

    w, weighed = quay.world, []
    monkeypatch.setattr(helping, "weigh", lambda _w, h, now: (weighed.append(h.to) or 0.0, {}))
    pre = helping.look(w, "Tess")
    w.run_query("MATCH (t:Person {name: 'Tess'}) CREATE (t)-[:HAS_ITEM]->(:Item {name: 'Lantern7', item_kind: 'lantern', portable: true})")
    quay._note_help(quay.get_agent_state("Tess"), "craft", ["Lantern7"], (quay.here, pre))
    assert weighed == []


def test_the_words_are_there_in_chinese(monkeypatch):
    import game_lang

    zh = game_lang.tables("zh")
    monkeypatch.setattr(game_lang, "tables", lambda *_a: zh)
    m = {"by": "Kai", "to": "Lia", "about": "Pick", "how": "", "did": "took", "to_whom": "Tove", "loc": "", "place": "Mill", "t": 0.0}
    asked = talk_raw.text_of({**m, "act": "who"}, 0)
    said = talk_raw.text_of({**m, "act": "tell", "label": "Deed", "who": "Tove", "src": ""}, 0)
    assert "问是谁做的" in asked and "不见了" in asked and "Tove" not in asked
    assert "是谁做的" in said and "做的人" in said and "Tove" in said and "taken" not in said, said
    assert "不知道是谁" in talk_raw.text_of({**m, "act": "dunno"}, 0)
