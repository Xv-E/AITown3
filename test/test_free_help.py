"""什么情况下不要钱、看关系减多少（agent/free_help.py，规则在 trade.pl 的 free_help/4、discount/3）。"""

from __future__ import annotations

import pytest

import contract_types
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


@pytest.fixture
def place(village):  # noqa: F811
    _clock(village, NOW)
    village.run_query("MATCH (p:Person) SET p.satiety = 90, p.hydration = 90")
    _cash(village, "Lia", 50)
    return village


FULL = 100


def _off(world, helper="Kai", client="Lia"):
    return FULL - free_help.off_price(world, helper, client, FULL, at=NOW)


def _been(world, kind, role="to_me", n=1):
    dossier.record(world, "Kai", "Lia", kind, role, amount=float(n), at=NOW, text=kind)


def test_a_stranger_pays_in_full(place):
    m = _ask(place)
    assert (m["act"], m["price"], m.get("free")) == ("agree", job_board.fair_reward(place, "stone"), None)
    assert _off(place) == 0


def test_what_they_have_been_through_adds_up_to_free(place):
    _kin(place, "guild")
    assert _off(place) == 0
    place.run_query("MATCH (g:Faction {name: 'House'}) SET g.kind = 'family'")
    assert _off(place) == 60
    _been(place, "helped", n=0.4)
    assert _off(place) == 80 and _ask(place).get("off")
    _cash(place, "Lia", 0)
    assert "can't pay" in _ask(place)["why"], "what is left has to be paid"
    _been(place, "helped", n=0.5)
    m = _ask(place)
    assert (m["act"], m["price"], m["free"]) == ("agree", 0, "bond")
    assert "won't take your money" in talk_tags.line_of({**m, "about": "stone"}, NOW)
    goal = contract_types.thing_goal("Lia", "stone")
    assert contract_types.quote(place, "Lia", "Kai", goal, at=NOW) == 0


def test_it_goes_by_how_much_she_helped_not_how_often(place):
    for kind, role in (("trade", "with"), ("delivered", "to_me"), ("gift", "to_me"), ("talk", "with")):
        _been(place, kind, role, 5)
    assert _off(place) == 0, "paid for, or no use to him: nothing is owed"
    for _ in range(5):
        _been(place, "helped", n=0.02)
    assert _off(place) == 5
    _been(place, "helped", n=1)
    assert _off(place) == 55
    _been(place, "helped", "by_me", n=0.5)
    assert _off(place) == 30, "he has helped her back"
    _been(place, "took_needed", n=1)
    assert _off(place) == 0, "and she took what he needed"


def test_nothing_off_for_someone_who_hit_him(place):
    _kin(place)
    _took(place)
    _hit(place)
    assert _off(place) == 0


def test_goods_for_sale_are_never_free(place):
    place.run_query("MATCH (p:Person {name: 'Kai'}) CREATE (p)-[:HAS_ITEM]->(:Item {name: 'Loaf', item_kind: 'loaf', "
                    "archetype: 'loaf', portable: true, price: 10, value: 10})<-[:OWNS]-(p)")
    assert sales.offer(place, "Kai", "loaf", at=NOW)
    goal = contract_types.thing_goal("Lia", "loaf")
    assert _ask(place, "loaf")["price"] == contract_types.quote(place, "Lia", "Kai", goal, at=NOW) == 10
    _kin(place)
    _took(place)
    m = _ask(place, "loaf")
    assert m["price"] == contract_types.quote(place, "Lia", "Kai", goal, at=NOW) == 5 and m["off"] == 50
    assert "50% off" in talk_tags.line_of({**m, "about": "loaf"}, NOW)
    before = money.have(place, "Kai")
    assert talk_tags._strike(place, m, now=NOW)[1] == "" and money.have(place, "Kai") == before + 5


def test_small_state_favours_are_free_between_friends(place):
    place.run_query("CREATE (:Item {name: 'Gate', locked: true})")
    door = contract_types.goal_text([{"op": "prop_eq", "entity": "Gate", "label": "Item", "prop": "locked", "value": False}])
    assert talk_tags.decide(place, "Lia", "Kai", door, now=NOW)["price"] == 2
    _kin(place)
    _took(place)
    m = talk_tags.decide(place, "Lia", "Kai", door, now=NOW)
    assert (m["price"], m["free"]) == (0, "bond")


def test_what_helps_him_too_is_free(place):
    _cash(place, "Lia", 0)
    assert _ask(place, sake="Kai")["free"] == "gain"
    assert "can't pay" in _ask(place, sake="Tove")["why"]
    place.run_query("CREATE (:Item {name: 'Gate', locked: true})")
    door = [{"op": "prop_eq", "entity": "Gate", "label": "Item", "prop": "locked", "value": False}]
    assert not free_help.gains(place, "Kai", door)
    assert todos.add_self_task(place, "Kai", {"goal": "Achieve", "conditions": door}, now=NOW, extra={"own": True})
    assert free_help.gains(place, "Kai", door)
    assert free_help.why(place, "Kai", "Lia", door) == "gain"
    assert free_help.why(place, "Kai", "Lia", door, guess=True) == "", "she can't know what he is after"


def test_an_unpaid_request_is_for_those_it_helps_too(place):
    import encounter

    _cash(place, "Lia", 0)
    assert job_board.post(place, "Lia", "stone", at=NOW)["reward"] == 0
    _took(place)
    assert free_help.board(place, "Kai", job_board.open_request(place, "Lia", "stone")) == "", "half off is not free"
    assert "Lia needs stone" not in job_board.prompt_text(place, "Kai")
    assert "no reason to do it for nothing" in free_help.unpaid_for_nothing(place, "Kai", "Lia", "stone")
    assert not encounter._board_wants(place, "Kai")
    place.run_query("MATCH (c:Contract {status: 'open'}) DETACH DELETE c")
    assert job_board.post(place, "Lia", "stone", at=NOW, sake="Kai")["reward"] == 0
    assert "no pay, but it helps you too" in job_board.prompt_text(place, "Kai")
    assert free_help.unpaid_for_nothing(place, "Kai", "Lia", "stone") == ""
    (w,) = encounter._board_wants(place, "Kai")
    assert w.goal["free"] == "gain"
    _kin(place)
    place.run_query("MATCH (c:Contract {status: 'open'}) DETACH DELETE c")
    job_board.post(place, "Lia", "stone", at=NOW)
    assert "you would not take their money" in job_board.prompt_text(place, "Kai")


def test_the_game_stops_a_model_that_works_for_nothing(loop):  # noqa: F811
    w = loop.world
    money.pay(w, "Milo", "Tess", money.have(w, "Milo"))
    assert job_board.post(w, "Milo", "lantern", at=0.0)["reward"] == 0
    pick = {"goal": "Fulfil request", "target_entity": "Milo", "args": ["kind:lantern"]}
    nora = loop.get_agent_state("Nora")
    assert "no reason to do it for nothing" in loop._unasked(nora, pick)
    w.run_query("MATCH (c:Contract {status: 'open'}) DETACH DELETE c")
    job_board.post(w, "Milo", "lantern", at=0.0, sake="Nora")
    assert loop._unasked(nora, pick) == ""
