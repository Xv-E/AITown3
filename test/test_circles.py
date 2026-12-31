"""圈子（agent/circles.py）：说起过的事记下根据，从根据里看出圈子。后几个碰 Neo4j：会清空测试库。"""

from __future__ import annotations

from itertools import combinations

import pytest

PEOPLE = [f"P{i}" for i in range(12)]
TEXTS = {"Seam": "A silver seam runs behind the mill.", "Map": "Grandfather hid his old map under the chapel floor.",
         "Ring": "Someone dropped a wedding ring in the well.", "Wolf": "Wolves were heard near the northern pasture."}
OURS = ["map", "ring", "seam", "wolf"]


def _told(grounds, who, things, t=0.0):
    for x in things:
        for a, b in combinations(who, 2):
            grounds.setdefault((a, x), {})[b] = t
            grounds.setdefault((b, x), {})[a] = t
    return grounds


def _view(grounds, knowers=None, now=0.0):
    from circles import work_out

    known = {}
    for (p, x) in grounds:
        known.setdefault(x, set()).add(p)
    return work_out(PEOPLE, grounds, {**known, **(knowers or {})}, now)


def test_three_who_told_each_other_things_of_their_own_are_a_circle():
    got = _view(_told({}, PEOPLE[:3], OURS))
    assert [(c["members"], [o["name"] for o in c["ours"]]) for c in got["circles"]] == [(["P0", "P1", "P2"], OURS)]
    assert not got["almost"]


def test_what_everyone_knows_brings_nobody_closer():
    assert _view(_told({}, PEOPLE, ["bell", "feast"]))["circles"] == []
    assert _view(_told({}, PEOPLE, ["bell", "feast"]))["pairs"] == []


def test_close_but_with_too_little_of_their_own_is_not_yet_a_circle():
    three = _view(_told({}, PEOPLE[:3], OURS[:3]))
    assert not three["circles"] and three["almost"][0]["members"] == ["P0", "P1", "P2"]
    one = _view(_told({}, PEOPLE[:3], OURS[:1]))
    assert not one["circles"] and not one["almost"], "one thing in common is nothing to speak of"
    out = _view(_told({}, PEOPLE[:3], OURS), {"map": set(PEOPLE)})
    assert not out["circles"], "once most outsiders know the map it is not theirs any more"


def test_two_people_are_friends_and_a_shared_friend_is_in_both_circles():
    assert _view(_told({}, PEOPLE[:2], OURS))["circles"] == []
    g = _told(_told({}, ["P0", "P1", "P2"], list("abcd")), ["P2", "P3", "P4"], list("efgh"))
    assert [c["members"] for c in _view(g)["circles"]] == [["P0", "P1", "P2"], ["P2", "P3", "P4"]]


def test_a_circle_that_stops_talking_is_gone():
    from circles import RECENT

    g = _told({}, PEOPLE[:3], OURS)
    assert _view(g, now=RECENT)["circles"] and not _view(g, now=RECENT + 1)["circles"]


# ---------- 图里 ----------

@pytest.fixture
def town(neo4j_world):
    from knowledge import add_fact

    w = neo4j_world
    w.clear_all()
    w.run_query("CREATE (l:Location {name: 'Square'}) WITH l UNWIND $n AS n CREATE (:Person {name: n, hp: 100})-[:LOCATED_AT]->(l)", n=PEOPLE)
    for f, text in TEXTS.items():
        add_fact(w, f, text, known_by=["P0"])
    return w


def _grounds(w, me, x):
    r = w.run_query("MATCH (:Person {name: $m})-[k:KNOWS]->({name: $x}) RETURN k.shared_with AS w, k.shared_t AS t", m=me, x=x)
    return dict(zip(r[0]["w"] or [], r[0]["t"] or [])) if r else None


def _tell(w, a, b, x, t):
    import talk_tags

    talk_tags.apply(w, {"tags_t": t, "tags": [{"act": "tell", "by": a, "to": b, "about": x, "label": "Fact", "text": x}]})


def test_telling_leaves_both_with_grounds_and_nobody_else(town):
    _tell(town, "P0", "P1", "Seam", 5.0)
    assert _grounds(town, "P0", "Seam") == {"P1": 5.0} and _grounds(town, "P1", "Seam") == {"P0": 5.0}
    _tell(town, "P0", "P2", "Seam", 6.0)
    _tell(town, "P1", "P0", "Seam", 9.0)  # 早知道的又说起：只改时间，不重复记
    assert _grounds(town, "P0", "Seam") == {"P2": 6.0, "P1": 9.0}
    assert _grounds(town, "P1", "Seam") == {"P0": 9.0}, "P1 has no way to know that P2 was told"


def test_free_talk_counts_too_even_when_the_listener_knew(town):
    from knowledge import learn_facts
    from npc_knowledge import transfer_facts_from_dialogue

    learn_facts(town, "P1", ["Seam"])
    line = [{"speaker": "P0", "text": TEXTS["Seam"]}]
    assert transfer_facts_from_dialogue(town, "P0", "P1", line) == [], "nothing new for P1"
    assert set(_grounds(town, "P0", "Seam")) == {"P1"} and set(_grounds(town, "P1", "Seam")) == {"P0"}


def test_the_debug_view_shows_the_circle_and_what_is_theirs(town):
    from circles import view

    for x in TEXTS:
        for a, b in (("P0", "P1"), ("P0", "P2"), ("P1", "P2")):
            _tell(town, a, b, x, 1.0)
    got = view(town, 1.0)
    assert (got["people"], got["shared"]) == (12, 4)
    assert got["circles"] == [{"members": ["P0", "P1", "P2"], "ours": [
        {"name": n, "outside": 0, "label": "Fact", "text": TEXTS[n]} for n in sorted(TEXTS)]}]
    assert all(p["linked"] for p in got["pairs"]) and len(got["pairs"]) == 3
