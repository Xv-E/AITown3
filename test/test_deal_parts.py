"""同一笔约定里，给的东西有一样是另一样的原料或工具：去掉（agent/dialogue_service.py 的 without_parts）。
用真的 diner 内容包（一碗炖菜 = 灶台上用一篮菜做）；不碰 Neo4j。"""

from __future__ import annotations

import pytest

import deals
from dialogue_service import thing_parts, without_parts

T = deals.term


@pytest.fixture(autouse=True)
def diner():
    import content

    content.use_packs(["diner"])
    yield
    content.use_packs(None)


def _talk(*lines):
    return {"lines": [{"speaker": who, "text": text} for who, text in lines]}


STEW = [T("pay", "Player", "Oskar", cash=3, step=1),
        T("give", "Oskar", "Player", what="bowl of stew", step=2),
        T("give", "Oskar", "Player", what="produce", step=2)]


def test_a_bowl_of_stew_is_made_from_produce_on_a_stove():
    assert {"produce", "stove"} <= thing_parts({"arch": "bowl_of_stew", "kind": "food"})


def test_the_produce_it_is_cooked_from_is_not_handed_over_too():
    talk = _talk(("Player", "Get me a bowl of stew from the diner, I'll pay you 3."), ("Oskar", "Sure, 3 it is."))
    got = without_parts(None, [dict(t) for t in STEW], talk)
    assert [t.get("what") for t in got if t["kind"] == "give"] == ["bowl of stew"]
    assert any(t["kind"] == "pay" for t in got)


def test_produce_the_asker_named_is_kept():
    talk = _talk(("Player", "A bowl of stew, and a basket of produce too, please."), ("Oskar", "Sure."))
    got = without_parts(None, [dict(t) for t in STEW], talk)
    assert [t.get("what") for t in got if t["kind"] == "give"] == ["bowl of stew", "produce"]


def test_only_what_the_maker_himself_names_does_not_count():
    talk = _talk(("Player", "Get me a bowl of stew."), ("Oskar", "I'll grab some produce and cook it."))
    got = without_parts(None, [dict(t) for t in STEW], talk)
    assert [t.get("what") for t in got if t["kind"] == "give"] == ["bowl of stew"]


def test_produce_handed_the_other_way_is_left_alone():
    """菜是对方给厨子的（托他做）：不是同一个人给同一个人，不动。"""
    terms = [T("give", "Player", "Oskar", what="produce", step=1),
             T("give", "Oskar", "Player", what="bowl of stew", step=2)]
    assert without_parts(None, [dict(t) for t in terms], _talk(("Player", "Cook this for me."))) == terms


def test_unrelated_things_are_both_kept():
    terms = [T("give", "Oskar", "Player", what="bowl of stew"), T("give", "Oskar", "Player", what="letter")]
    assert without_parts(None, [dict(t) for t in terms], _talk(("Player", "Stew please."))) == terms


def test_the_stew_errand_from_talk_to_deal(monkeypatch):
    """抽取把钱记反、又多给一篮菜；回话填了价钱和一碗炖菜：成交的是"玩家付 3，Oskar 给一碗炖菜"。"""
    import agreements
    import dialogue_service as ds

    class _World:
        def run_query(self, query, **params):
            return []

    found = [[T("pay", "Oskar", "Player", cash=3, step=1),
              T("give", "Oskar", "Player", what="bowl_of_stew", step=2),
              T("give", "Oskar", "Player", what="produce", step=2)]]
    made = []
    monkeypatch.setattr(agreements, "extract", lambda d, a, b, loc, invoke=None: found)
    monkeypatch.setattr(ds, "_is_player_name", lambda world, name: name == "Player")
    monkeypatch.setattr(ds, "_make_deal", lambda world, memory, d, a, b, loc, terms: made.append(
        [(t["kind"], t["by"], t.get("what") or t.get("cash")) for t in terms]))
    d = {"source": "llm", "promise": "bowl_of_stew", "price": 3,
         "lines": [{"speaker": "Player", "text": "Go to the diner, buy me a bowl of stew and bring it here. I'll pay you 3."},
                   {"speaker": "Oskar", "text": "Deal, 3 cash and I'll bring it over."}]}
    ds._keep_agreements(_World(), None, d, "Player", "Oskar", "Square")
    assert made == [[("pay", "Player", 3), ("give", "Oskar", "bowl_of_stew")]]
