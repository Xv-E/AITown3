"""闲聊（agent/small_talk.py）：由浅入深、一来一回、不读心、偶尔找不熟的人。会清空测试库。"""

from __future__ import annotations

import pytest

DAY = 300.0
FOLK = ["Ada", "Bo", "Cleo", "Dan"]


@pytest.fixture
def town(neo4j_world):
    from knowledge import add_fact

    w = neo4j_world
    w.clear_all()
    w.run_query("CREATE (:WorldMeta {name: 'WorldMeta', sim_time: 0.0}) CREATE (l:Location {name: 'Square'}) "
                "WITH l UNWIND $n AS n CREATE (:Person {name: n, hp: 100})-[:LOCATED_AT]->(l)", n=FOLK)
    for who in ("Ada", "Bo"):
        for d in (1, 2, 3):
            for i in range(4):
                add_fact(w, f"{who}{d}{i}", f"Topic {who.lower()}-{d}-{i}.", known_by=[who], depth=d)
    add_fact(w, "Clue", "The spare key hangs behind the mill.", known_by=["Ada"])
    return w


def _chat(w, a, b, now):
    import small_talk
    import talk_tags

    tags = small_talk.exchange(w, a, b, now)
    talk_tags.apply(w, {"tags_t": now, "tags": tags})
    return tags


def test_they_open_up_a_layer_at_a_time_and_each_gives_something_back(town):
    deep = []
    for day in range(6):
        tags = _chat(town, "Ada", "Bo", day * DAY)
        assert [m["by"] for m in tags] == ["Ada", "Bo"]
        assert tags[1]["depth"] <= tags[0]["depth"], "nobody answers with more than they were given"
        deep.append(tags[0]["depth"])
    assert deep[0] == 1 and deep == sorted(deep) and deep[-1] == 3, deep
    assert deep.index(3) >= 3, "what is private takes days"


def test_once_an_evening_and_never_a_clue(town):
    said = _chat(town, "Ada", "Bo", 0.0)
    assert said and _chat(town, "Ada", "Bo", 20.0) == [] and _chat(town, "Bo", "Ada", 20.0) == []
    told = {m["about"] for day in range(1, 30) for m in _chat(town, "Ada", "Bo", day * DAY)}
    assert "Clue" not in told, "a fact without a depth is never brought up"


def test_nobody_reads_minds(town):
    """Bo 早就知道，可 Ada 没有根据知道这一点：照样会说起，说过才算两人都知道。"""
    from knowledge import learn_facts

    learn_facts(town, "Bo", [f"Ada1{i}" for i in range(4)])
    assert _chat(town, "Ada", "Bo", 0.0)[0]["about"].startswith("Ada1")


def test_private_things_are_not_told_to_a_stranger_who_asks(town):
    import leads
    from talk_tags import answers

    assert [m["act"] for m in answers(town, "Ada", "Cleo", leads.node("Ada30"))] == ["answer"]
    assert [m["act"] for m in answers(town, "Ada", "Cleo", leads.node("Ada10"))] == ["tell"]


def test_mostly_the_closest_sometimes_the_least_known(town):
    import small_talk

    for day in range(3):
        _chat(town, "Ada", "Bo", day * DAY)
    got = [small_talk.pick(town, "Ada", ["Bo", "Cleo", "Dan"], 5 * DAY + i) for i in range(60)]
    assert got.count("Bo") > 30, got
    assert 3 <= sum(x in ("Cleo", "Dan") for x in got) < 30, got
    assert small_talk.pick(town, "Cleo", ["Ada"], 0.0) is None, "with nothing of her own the old rule decides"


def test_where_nothing_has_a_depth_nothing_changes():
    """庄园侦探里没有闲聊的事：不加新机制。"""
    from director import load_world

    assert not [f.name for f in load_world("manor").facts if f.depth]
    assert len([f for f in load_world("riverbend").facts if f.depth]) == 25
