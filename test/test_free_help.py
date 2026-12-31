"""什么情况下白帮忙（agent/free_help.py，规则在 trade.pl 的 free_help/4）：当面托人和委托板同一套。"""

from __future__ import annotations

import pytest

import contract_types
import deals
import dossier
import free_help
import job_board
import money
import sales
import talk_tags
import todos
from test_appointments import _clock, village  # noqa: F401
from test_errand_price import _cash
from test_purpose import loop, town  # noqa: F401
from test_star_room import bp  # noqa: F401

NOW = 60.0


def _ask(world, kind="stone", **more):
    goal = contract_types.goal_text(contract_types.thing_goal("Lia", kind))
    return talk_tags.decide(world, "Lia", "Kai", goal, now=NOW, **more)


def _kin(world, kind="family"):
    world.run_query("CREATE (g:Faction {name: 'House', kind: $k, status: 'active'}) WITH g MATCH (p:Person) "
                    "WHERE p.name IN ['Lia', 'Kai'] CREATE (p)-[:MEMBER_OF {role: 'member'}]->(g)", k=kind)


def _took(world, amount=1.0):
    dossier.record(world, "Kai", "Lia", "took_needed", "by_me", amount=amount, at=NOW, text="I took it")
    dossier.record(world, "Lia", "Kai", "took_needed", "to_me", amount=amount, at=NOW, text="Kai took it")


def _hit(world):
    dossier.record(world, "Kai", "Lia", "assault", "to_me", amount=1.0, at=NOW, text="Lia hit me")


def _bread(world, holder="Kai", price=6):
    world.run_query("MATCH (p:Person {name: $h}) CREATE (p)-[:HAS_ITEM]->(i:Item {name: 'Loaf', item_kind: 'loaf', "
                    "archetype: 'loaf', portable: true, satiety: 40, price: $p, value: $p})<-[:OWNS]-(p)", h=holder, p=price)


def _starving(world, level=2.0):
    world.run_query("MATCH (p:Person {name: 'Lia'}) SET p.satiety = $v, p.hydration = 80", v=level)


@pytest.fixture
def place(village):  # noqa: F811
    _clock(village, NOW)
    village.run_query("MATCH (p:Person) SET p.satiety = 90, p.hydration = 90")
    return village


def test_nobody_in_particular_pays(place):
    m = _ask(place)
    assert m["act"] == "refuse" or m["price"] > 0 and not m.get("free"), m


def test_family_is_not_charged_but_the_same_town_is(place):
    _cash(place, "Lia", 0)
    _kin(place, "guild")
    assert "can't pay" in _ask(place)["why"]
    place.run_query("MATCH (g:Faction {name: 'House'}) SET g.kind = 'family'")
    m = _ask(place)
    assert (m["act"], m["price"], m["free"]) == ("agree", 0, "kin"), m
    assert "family" in talk_tags.line_of({**m, "about": "stone"}, NOW)


def test_who_took_what_she_needed_makes_up_for_it_once(place):
    _cash(place, "Lia", 0)
    _took(place)
    m = _ask(place)
    assert m["free"] == "amends", m
    assert talk_tags._strike(place, m, now=NOW) == ""
    assert free_help.why(place, "Kai", "Lia", [], price=5) == "amends", "not made up for until it is done"
    place.run_query("CREATE (i:Item {name: 'S1', item_kind: 'stone', archetype: 'stone', portable: true}) WITH i "
                   "MATCH (p:Person {name: 'Lia'}) CREATE (p)-[:HAS_ITEM]->(i)")
    deals.check(place, "Kai", now=NOW)
    assert not deals.open_deals(place) and "can't pay" in _ask(place)["why"]


@pytest.mark.parametrize("change", ["", "not hungry", "has money", "hit him"])
def test_the_starving_are_fed_if_they_cannot_pay(place, change):
    _bread(place)
    _starving(place, 60.0 if change == "not hungry" else 2.0)
    _cash(place, "Lia", 50 if change == "has money" else 0)
    if change == "hit him":
        _hit(place)
    m = _ask(place, "loaf")
    if change:
        assert not m.get("free"), m
    else:
        assert m["free"] == "rescue" and talk_tags._strike(place, m, now=NOW) == ""
        assert place.run_query("MATCH (:Person {name: 'Lia'})-[:HAS_ITEM]->(i {name: 'Loaf'}) RETURN i.name AS n")


def test_goods_for_sale_are_given_only_to_the_starving(place):
    _bread(place)
    assert sales.offer(place, "Kai", "loaf", at=NOW)
    goal = contract_types.thing_goal("Lia", "loaf")
    assert free_help.is_sale(place, "Kai", goal)
    _kin(place)
    _cash(place, "Lia", 0)
    assert "can't pay" in _ask(place, "loaf")["why"], "family pays in the shop"
    _starving(place)
    m = _ask(place, "loaf")
    assert m["free"] == "rescue" and talk_tags._strike(place, m, now=NOW) == ""
    assert place.run_query("MATCH (:Person {name: 'Lia'})-[:HAS_ITEM]->(i {name: 'Loaf'}) RETURN i.name AS n")


def test_what_helps_him_too_is_free(place):
    _cash(place, "Lia", 0)
    assert _ask(place, sake="Kai")["free"] == "gain"
    assert "can't pay" in _ask(place, sake="Tove")["why"]
    place.run_query("CREATE (:Item {name: 'Gate', locked: true})")
    door = [{"op": "prop_eq", "entity": "Gate", "label": "Item", "prop": "locked", "value": False}]
    assert not free_help.gains(place, "Kai", door)
    assert todos.add_self_task(place, "Kai", {"goal": "Achieve", "conditions": door}, now=NOW, extra={"own": True})
    assert free_help.gains(place, "Kai", door)
    assert free_help.why(place, "Kai", "Lia", door, price=2) == "gain"
    assert free_help.why(place, "Kai", "Lia", door, price=2, guess=True) == "", "she can't know what he is after"


def test_no_trouble_is_quick_and_cheap(place):
    def free(takes, price):
        return free_help.why(place, "Kai", "Lia", [], price=price, takes=takes)

    assert free(3.0, 1) == "trifle" and not free(20.0, 1) and not free(3.0, 9) and not free(None, 1)
    _hit(place)
    assert not free(3.0, 1)


def test_the_planner_expects_what_he_will_say(place):
    goal = contract_types.thing_goal("Lia", "stone")
    _cash(place, "Lia", 0)
    assert contract_types.quote(place, "Lia", "Kai", goal, at=NOW) == job_board.fair_reward(place, "stone")
    _kin(place)
    assert contract_types.quote(place, "Lia", "Kai", goal, at=NOW) == 0


def test_an_unpaid_request_is_for_those_with_a_reason(place):
    import encounter

    _cash(place, "Lia", 0)
    assert job_board.post(place, "Lia", "stone", at=NOW)["reward"] == 0
    assert "Lia needs stone" not in job_board.prompt_text(place, "Kai")
    assert "no reason to do it for nothing" in free_help.unpaid_for_nothing(place, "Kai", "Lia", "stone")
    assert not encounter._board_wants(place, "Kai")
    _took(place)
    assert "no pay, but you took something" in job_board.prompt_text(place, "Kai")
    assert free_help.unpaid_for_nothing(place, "Kai", "Lia", "stone") == ""
    (w,) = encounter._board_wants(place, "Kai")
    assert w.goal["free"] == "amends"
    t = todos.add_goal(place, "Kai", {"goal": "Fulfil request", "target_entity": "Lia", "args": ["kind:stone"]}, now=NOW)
    assert t["source"] == "board"
    todos.settle(place, "Kai", dict(t, given="S1"), "kept")
    assert not free_help.why(place, "Kai", "Lia", [], price=5), "made up for"


def test_a_request_says_it_is_urgent_and_whom_it_is_for(place):
    _cash(place, "Lia", 0)
    _bread(place)
    _starving(place)
    job_board.post(place, "Lia", "loaf", at=NOW)
    job_board.post(place, "Lia", "stone", at=NOW, sake="Kai")
    got = {r["kind"]: free_help.board(place, "Kai", r) for r in job_board.open_requests(place)}
    assert got == {"loaf": "rescue", "stone": "gain"}
    assert money.have(place, "Lia") == 0


def test_the_game_stops_a_model_that_works_for_nothing(loop):  # noqa: F811
    w = loop.world
    money.pay(w, "Milo", "Tess", money.have(w, "Milo"))
    assert job_board.post(w, "Milo", "lantern", at=0.0)["reward"] == 0
    pick = {"goal": "Fulfil request", "target_entity": "Milo", "args": ["kind:lantern"]}
    nora = loop.get_agent_state("Nora")
    assert "no reason to do it for nothing" in loop._unasked(nora, pick)
    dossier.record(w, "Nora", "Milo", "took_needed", "by_me", amount=1.0, at=0.0, text="I took it")
    assert loop._unasked(nora, pick) == ""
