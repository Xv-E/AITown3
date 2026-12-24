"""对话里托的人情按实际是谁办的算（agent/inner_life.py settle_favors）：求的那个人送来的才是他的功劳；
自己弄到的、别人给的，只记东西怎么来的。在 Neo4j 测试库上跑（lab_star_room 世界）。"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from test_purpose import _hand, town  # noqa: F401
from test_star_room import bp  # noqa: F401


@pytest.fixture
def asked(town, monkeypatch):
    """Tess 求 Nora 弄青铜球。"""
    import dossier
    import inner_life

    kept = []
    monkeypatch.setattr(dossier, "record", lambda w, me, other, what, *a, **k: kept.append((me, other, what)))
    name = inner_life.register_favor(town, "Tess", "Nora", {"item": "bronze_sphere", "why": "a present"})
    mind = []
    return NS(world=town, name=name, kept=kept, mind=mind,
              memory=NS(add=lambda who, text, **m: mind.append((who, text))))


def _state(a):
    return a.world.run_query("MATCH (q:Quest {name: $n}) RETURN q.state AS s", n=a.name)[0]["s"]


def _give(a, by, to, item="BronzeSphere"):
    import relations

    _hand(a.world, item, to)
    relations.after_action(a.world, by, "give", {"giver": by, "i": item, "receiver": to})


def _settle(a, **k):
    import inner_life

    a.kept.clear()
    return inner_life.settle_favors(a.world, a.memory, **k)


def test_picked_up_herself_is_nobodys_credit(asked):
    """跑出来的：Tess 自己在井边捡到了，却记成"Nora 没忘记你"。"""
    _hand(asked.world, "BronzeSphere", "Tess")
    assert _settle(asked)
    assert asked.kept == [] and _state(asked) == "closed"
    assert asked.mind[0] == ("Tess", "You have the bronze sphere now: you got it yourself. "
                                     "Nora doesn't need to get it for you any more.")
    assert not any("did not forget" in t for _, t in asked.mind)


def test_brought_by_the_one_asked(asked):
    _give(asked, "Nora", "Tess")
    assert _settle(asked)
    assert asked.kept == [("Tess", "Nora", "delivered")] and _state(asked) == "completed"
    assert any("Nora did not forget you" in t for _, t in asked.mind)


def test_brought_by_someone_else(asked):
    asked.world.run_query("MATCH (p:Person {name: 'Nora'})-[r:LOCATED_AT]->() DELETE r WITH p "
                          "MATCH (l:Location {name: 'Mill'}) MERGE (p)-[:LOCATED_AT]->(l)")
    _give(asked, "Milo", "Tess")
    assert _settle(asked, brought_by="Milo")
    assert asked.kept == [] and _state(asked) == "closed"
    assert [who for who, _ in asked.mind] == ["Tess"], "Nora is elsewhere: she can't know"
    assert "Milo gave it to you" in asked.mind[0][1]


def test_something_else_he_gave_does_not_count(asked):
    _give(asked, "Nora", "Tess", "SilverKey")
    _hand(asked.world, "BronzeSphere", "Tess")
    _settle(asked)
    assert asked.kept == [] and _state(asked) == "closed"
