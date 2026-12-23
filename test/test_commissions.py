"""点人 → Commissions（agent/commissions.py）：在委托实验室的世界上买、卖、接委托、交货、放弃，对话里求的也算。"""

from __future__ import annotations

import pytest

ME = "Keeper"


@pytest.fixture
def lab(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("lab_commissions"), clear=True)
    return world


def offers(world, npc):
    import commissions

    return {o["id"].split(":")[0] + ("!" if o["blocked"] else ""): o for o in commissions.view(world, ME, npc)["offers"]}


def do(world, npc, offer_id):
    import commissions

    return commissions.act(world, ME, npc, offer_id)


def cash(world, who):
    import money

    return money.have(world, who)


def give_me(world, item):
    world.run_query("MATCH (i:Item {name: $i})-[r:LOCATED_AT]->() DELETE r WITH i MATCH (p:Person {name: $p}) "
                    "MERGE (p)-[:HAS_ITEM]->(i)", i=item, p=ME)


def test_a_trader_sells_from_the_first_moment_and_buys(lab):
    assert do(lab, "Mara", "buy:fish")["success"]
    assert (cash(lab, ME), cash(lab, "Mara")) == (26, 24)
    assert do(lab, "Mara", "sell:Plank1")["success"]
    assert cash(lab, ME) == 29


def test_what_you_cannot_pay_for_is_shown_but_not_done(lab):
    import money

    money.pay(lab, ME, "Tom", 25)
    row = offers(lab, "Bea")["buy!"]
    assert "you have 5" in row["blocked"]
    assert not do(lab, "Bea", "buy:bread")["success"]
    assert cash(lab, ME) == 5


def test_you_can_only_buy_where_the_goods_are(lab):
    lab.run_query("MATCH (p:Person {name: $p})-[r:LOCATED_AT]->() DELETE r WITH p MATCH (l:Location {name: 'Grove'}) "
                  "MERGE (p)-[:LOCATED_AT]->(l)", p=ME)
    assert not do(lab, "Bea", "buy:bread")["success"]
    assert cash(lab, ME) == 30


def test_a_request_is_taken_given_up_taken_and_paid(lab):
    import quests

    rid = offers(lab, "Tom")["request"]["id"]
    assert do(lab, "Tom", rid)["success"]
    assert [q["title"] for q in quests.for_player(lab, ME)] == ["get wood for Tom"]
    assert do(lab, "Tom", rid + ":drop")["success"]
    assert quests.for_player(lab, ME) == []
    assert do(lab, "Tom", rid)["success"], "back on the board: it can be taken again"
    give_me(lab, "Wood1")
    assert do(lab, "Tom", rid)["success"]
    assert (cash(lab, ME), cash(lab, "Tom")) == (39, 6)
    assert not do(lab, "Tom", rid)["success"], "paid once"


def talk(world, npc, favor):
    from dialogue_service import apply_talk_dialogue

    return apply_talk_dialogue(world, {
        "source": "scripted", "lines": [{"speaker": npc, "text": "Could you help me?"}], "favor": favor,
    }, ME, npc, "Square", player_message="What's wrong?")


def test_what_someone_asks_for_in_a_talk_is_a_commission(lab):
    import quests

    out = talk(lab, "Iris", {"item": "herbs", "why": "a fever", "reward": "2 cash"})
    assert out["aside"] == "Commission: Iris needs herbs"
    assert [q["title"] for q in quests.for_player(lab, ME)] == ["get herbs for Iris"]
    row = offers(lab, "Iris")["favor!"]
    give_me(lab, "Herbs1")
    assert do(lab, "Iris", row["id"])["success"]
    assert (cash(lab, ME), cash(lab, "Iris")) == (32, 1)
    assert offers(lab, "Iris") == {} and not quests.for_player(lab, ME)


def test_asking_for_what_is_on_the_board_does_not_make_a_second_one(lab):
    out = talk(lab, "Tom", {"item": "wood", "why": "the hearth", "reward": ""})
    assert out["aside"] == "Commission: Tom needs wood - pays 9 cash"
    assert not out.get("quests_created")
    assert list(offers(lab, "Tom")) == ["request"]


def test_cash_offered():
    from inner_life import cash_offered

    assert [cash_offered(x) for x in ("3 cash", "my thanks", "5 coins and a hug", None)] == [3, 0, 5, 0]


def test_two_orders_at_the_same_moment_are_two_deals(lab):
    """表停着时玩家连着谈两笔：第二笔不能盖掉第一笔（押着的钱会跟着没了）。"""
    import deals

    for what in ("fish", "wood"):
        got, said = deals.make(lab, [ME, "Bea"], [deals.term("pay", ME, "Bea", cash=2),
                                                  deals.term("give", "Bea", ME, what=what, step=2)], now=0.0)
        assert got, said
    assert len(deals.open_deals(lab)) == 2
    for d in deals.open_deals(lab):
        deals.call_off(lab, d["id"], ME)
    assert cash(lab, ME) == 30


def told(offer):
    return {d["label"]: d["text"] for d in offer["details"]}


def test_every_commission_says_who_why_and_for_how_much(lab):
    wood = told(offers(lab, "Tom")["request"])
    assert wood["Who asks"] == "Tom, hearth keeper"
    assert "knee" in wood["Why"]
    assert wood["Pay"].startswith("9 cash")
    fish = told(offers(lab, "Mara")["buy"])
    assert "trader" in fish["Why"] and fish["Price"] == "4 cash each"
    assert "Stall" in told(offers(lab, "Bea")["buy"])["Why"]


def test_a_poster_who_cannot_pay_any_more_is_not_hidden(lab):
    import money

    money.pay(lab, "Tom", "Bea", 12)
    assert "has only 3" in told(offers(lab, "Tom")["request"])["Pay"]


def test_the_board_offers_the_same_and_not_what_others_took(lab):
    import job_board
    import todos

    row = job_board.requests_view(lab, ME)[0]
    assert (row["offer"]["act"], "knee" in told(row["offer"])["Why"]) == ("accept", True)
    assert job_board.requests_view(lab, "Tom")[0]["offer"] is None, "his own"
    todos.add(lab, "Bea", "Tom", "wood", now=0.0)
    assert job_board.requests_view(lab, ME)[0]["offer"] is None, "Bea is on it"
