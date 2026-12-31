"""当面托人弄东西要钱：跟委托板一个价，付不起就不成，分内的事不收。会清空并重建测试库。"""

from __future__ import annotations

import asking
import contract_types
import deals
import job_board
import money
import talk_tags
from test_appointments import village as town  # noqa: F401

NOW = 60.0


def _stone(w):
    return contract_types.goal_text(contract_types.thing_goal("Lia", "stone"))


def _cash(w, who, n):
    money.pay(w, who, "Oren", money.have(w, who))
    money.mint(w, who, n)


def test_getting_her_a_thing_costs_what_the_board_would_pay(town):  # noqa: F811
    fair = job_board.fair_reward(town, "stone")
    _cash(town, "Lia", fair + 5)
    had = money.have(town, "Kai")
    m = talk_tags.decide(town, "Lia", "Kai", _stone(town), now=NOW)
    assert m["act"] == "agree" and m["price"] == fair > 0, m
    assert talk_tags._strike(town, m, now=NOW)[1] == ""
    assert money.have(town, "Lia") == 5 and money.have(town, "Kai") == had  # 先押着，办成了才给
    town.run_query("CREATE (i:Item {name: 'S1', item_kind: 'stone', archetype: 'stone', portable: true}) WITH i "
                   "MATCH (p:Person {name: 'Lia'}) CREATE (p)-[:HAS_ITEM]->(i)")
    deals.check(town, "Kai", now=NOW + 5)
    assert money.have(town, "Kai") == had + fair and not deals.open_deals(town)


def test_without_the_money_there_is_no_deal(town):  # noqa: F811
    _cash(town, "Lia", job_board.fair_reward(town, "stone") - 1)
    m = talk_tags.decide(town, "Lia", "Kai", _stone(town), now=NOW)
    assert m["act"] == "refuse" and "can't pay" in m["why"]


def test_a_planned_ask_knows_what_it_will_cost(town):  # noqa: F811
    conds = contract_types.thing_goal("Lia", "stone")
    asking.planning_specs(town, "Lia", conds, now=NOW, ask_from="Kai")
    step = ("ask_help", ["Lia", "Kai", contract_types.goal_text(conds)])
    from content import get_content

    spend, _ = money.money_actions(get_content())
    out, _ = money.cash_flow([step], None, spend)
    assert out == talk_tags.decide(town, "Lia", "Kai", _stone(town), now=NOW).get("price", out) \
        == job_board.fair_reward(town, "stone")


def test_what_is_his_duty_is_free(town, monkeypatch):  # noqa: F811
    monkeypatch.setattr(contract_types, "own_duty", lambda *a, **k: True)
    _cash(town, "Lia", 0)
    m = talk_tags.decide(town, "Lia", "Kai", _stone(town), now=NOW)
    assert m["act"] == "agree" and m["price"] == 0, m


def test_asking_the_player_says_what_she_pays(town):  # noqa: F811
    _cash(town, "Lia", 1)  # 不够一整份：给得起多少说多少，跟挂委托一样
    assert talk_tags._offered(town, "Lia", "Traveler", _stone(town), now=NOW) == {"price": 1}
    assert talk_tags._offered(town, "Lia", "Kai", _stone(town), now=NOW) == {}
