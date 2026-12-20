"""一串差事（「先去市场看看，再打一瓶水带回来，最后告诉我 Bo 卖什么」）：每一步都记下、按说的先后、记在办事的人头上。
这几组是场景回归（diner 世界里 Oskar 跑腿）里跑出来的毛病，不连 Neo4j。"""

from __future__ import annotations

import pytest

from fake_contracts import contract_query  # noqa: F401
from test_will_do import Town, can_read  # noqa: F401


@pytest.fixture
def town():
    t = Town()
    t.entities["Item"].append("WaterTap")
    return t


def _steps(terms):
    out = []
    for t in terms:
        d = t.get("do") or {}
        out.append((t["kind"], t["by"], t.get("step"), t.get("what") or (f"{d['do']} {d['what']}" if d else "")))
    return out


def test_getting_them_a_thing_keeps_its_place_in_the_errand():
    from dialogue_service import reply_terms

    dialogue = {"price": 2, "promise": "water",
                "will_do": [{"do": "go", "what": "Ford"}, {"do": "bring", "what": "a bottle of water"},
                            {"do": "tell", "what": "you", "about": "what Bo sells"}]}
    got = _steps(reply_terms(None, dialogue, "Keeper", "Ada"))
    assert got == [("pay", "Keeper", 1, ""), ("do", "Ada", 2, "go Ford"), ("give", "Ada", 3, "bottle_of_water"),
                   ("do", "Ada", 4, "tell you")], "water is promised once, in its own step"


def test_the_extractor_is_filled_in_from_what_she_said_herself(town):
    """旁人转述把「去市场」记到了托她的人头上、漏了水和价钱：用她自己回话里那份补齐。"""
    import deals
    from dialogue_service import reply_terms, with_reply

    found = [deals.term("do", "Keeper", "Ada", do={"do": "go", "what": "Ford"}, step=1),
             deals.term("do", "Ada", "Keeper", do={"do": "tell", "what": "Keeper", "about": "what Bo sells"}, step=2)]
    own = reply_terms(None, {"price": 2, "will_do": [
        {"do": "go", "what": "Ford"}, {"do": "give", "what": "water"},
        {"do": "tell", "what": "you", "about": "what Bo sells"}]}, "Keeper", "Ada")
    got = _steps(with_reply(town, found, own, "Keeper", "Ada"))
    assert got == [("pay", "Keeper", 1, ""), ("do", "Ada", 1, "go Ford"), ("give", "Ada", 2, "water"),
                   ("do", "Ada", 3, "tell Keeper")], "the money is held when the deal is made: its step doesn't matter"


def test_a_go_and_get_step_is_the_thing_she_promised(town):
    """场景回归里跑出来的：旁人记成「去水龙头（about: get water）」，她自己说的是给你一瓶水，但漏了回来告诉你。"""
    import deals
    from dialogue_service import reply_terms, with_reply

    found = [deals.term("do", "Ada", "Keeper", do={"do": "go", "what": "Ford", "about": "Bo's stall"}, step=1),
             deals.term("do", "Ada", "Keeper", do={"do": "go", "what": "water龙头", "about": "get water"}, step=2),
             deals.term("do", "Ada", "Keeper", do={"do": "tell", "what": "Keeper", "about": "what Bo sells"}, step=3),
             deals.term("pay", "Keeper", "Ada", cash=2, step=4)]
    own = reply_terms(None, {"price": 2, "promise": "bottle of water", "will_do": [
        {"do": "go", "what": "market"}, {"do": "give", "what": "bottle of water"}]}, "Keeper", "Ada")
    got = _steps(with_reply(town, found, own, "Keeper", "Ada"))
    assert [g for g in got if g[0] != "pay"] == [("do", "Ada", 1, "go Ford"), ("give", "Ada", 2, "bottle_of_water"),
                                                 ("do", "Ada", 3, "tell Keeper")]
    assert sum(g[0] == "pay" for g in got) == 1


def test_a_go_step_she_is_already_at_is_done_when_its_turn_comes(town):
    """轮到「去 Ford」时她已经站在 Ford：没有走路这一步，以前永远核销不了，后面几步一直等着。"""
    import todos

    real = town.run_query
    town.run_query = lambda q, **k: ([{"l": "Ford"}] if "LOCATED_AT]->(l:Location) RETURN l.name AS l" in q
                                     and k.get("n") == "Ada" else real(q, **k))
    todos.add_task(town, "Ada", "Keeper", {"goal": "Go to location", "target_entity": "Ford"}, now=0.0, text_="go to Ford")
    todos.add_task(town, "Ada", "Keeper", {"goal": "Go to location", "target_entity": "Cabin"}, now=0.0, text_="go to Cabin")
    assert [todos.text(t) for t in todos.review(town, "Ada")] == ["go to Ford for Keeper"]


def test_her_lending_and_the_extractors_extra_steps_stay(town):
    """对方先借出信（她自己那份写不出来），再是她读、她回来说：借出那一步留着，她的几步排在后面。"""
    import deals
    from dialogue_service import reply_terms, with_reply

    found = [deals.term("lend", "Keeper", "Ada", what="letter", step=1),
             deals.term("do", "Ada", "Keeper", do={"do": "read", "what": "letter"}, step=2)]
    own = reply_terms(None, {"will_do": [{"do": "read", "what": "letter"},
                                         {"do": "tell", "what": "you", "about": "what it says"}]}, "Keeper", "Ada")
    got = _steps(with_reply(town, found, own, "Keeper", "Ada"))
    assert got == [("lend", "Keeper", 1, "letter"), ("do", "Ada", 2, "read letter"), ("do", "Ada", 3, "tell you")]


def test_her_own_steps_that_cant_be_done_are_not_added(town):
    import deals
    from dialogue_service import reply_terms, with_reply

    found = [deals.term("do", "Ada", "Keeper", do={"do": "go", "what": "Ford"}, step=1),
             deals.term("do", "Ada", "Keeper", do={"do": "tell", "what": "Keeper", "about": "the ford"}, step=2)]
    own = reply_terms(None, {"will_do": [{"do": "go", "what": "the moon"}]}, "Keeper", "Ada")
    assert with_reply(town, found, own, "Keeper", "Ada") == found, "what can't be done isn't added"


def test_going_to_a_fixed_thing_is_going_where_it_is(town):
    import todos

    real = town.run_query

    def run_query(q, **k):
        if "LOCATED_AT]->(l:Location)" in q and k.get("i") == "WaterTap":
            return [{"l": "Ford"}]
        return real(q, **k)

    town.run_query = run_query
    assert todos.task_goal(town, "Ada", "go", "the water tap")[0] == {"goal": "Go to location", "target_entity": "Ford"}


def test_a_promised_talk_to_the_player_is_not_pestering_a_stranger(town):
    import todos

    assert not todos.owes_talk(town, "Ada", "Keeper")
    todos.add_task(town, "Ada", "Keeper", {"goal": "Gain information", "target_entity": "Keeper", "topic": "the ford"},
                   now=0.0, text_="tell Keeper about the ford")
    assert todos.owes_talk(town, "Ada", "Keeper") and not todos.owes_talk(town, "Ada", "Bea")


def test_what_a_tap_gives_is_within_reach():
    """「从水龙头打水」不是凭空要水：采集点在身边，它采出来的东西也算够得着。"""
    from local_subgraph import Subgraph

    sg = Subgraph()
    sg.add({"name": "WaterTap", "kind": "water_tap", "portable": False}, "here")
    assert sg.allows("water") and "water" in sg.options() and "water_tap" not in sg.options()


def test_an_errand_she_is_paid_for_keeps_its_price():
    from dialogue_service import _parse_heart_extras

    got = _parse_heart_extras({"promise": "", "price": 2, "will_do": [{"do": "go", "what": "market"}]})
    assert got["price"] == 2 and got["will_do"] == [{"do": "go", "what": "market"}]
    assert "price" not in _parse_heart_extras({"price": 2})  # 光报价、没答应什么：不算


def test_money_the_extractor_turned_round_and_the_go_to_fetch_step(town):
    """场景回归里跑出来的：旁人记成「她付对方 2」、另记一步「去水龙头弄水」又记一条给水。"""
    import deals
    from dialogue_service import reply_terms, with_reply

    found = [deals.term("pay", "Ada", "Keeper", cash=2, step=1),
             deals.term("do", "Ada", "Keeper", do={"do": "go", "what": "Ford", "about": "Bo's stall"}, step=2),
             deals.term("do", "Ada", "Keeper", do={"do": "go", "what": "water龙头", "about": "get water"}, step=3),
             deals.term("give", "Ada", "Keeper", what="water", step=4),
             deals.term("do", "Ada", "Keeper", do={"do": "tell", "what": "Keeper", "about": "what Bo sells"}, step=5)]
    own = reply_terms(None, {"price": 2, "will_do": [{"do": "go", "what": "market"}, {"do": "give", "what": "water"}]},
                      "Keeper", "Ada")
    got = _steps(with_reply(town, found, own, "Keeper", "Ada"))
    assert got == [("pay", "Keeper", 1, ""), ("do", "Ada", 2, "go Ford"), ("give", "Ada", 4, "water"),
                   ("do", "Ada", 5, "tell Keeper")]
