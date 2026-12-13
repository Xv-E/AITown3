"""给玩家的委托：委托板上没人接的、对话里求玩家帮的忙，按 NPC 分好；要说的话提前写好；接受 / 拒绝。
不连 Neo4j：用委托板测试的假世界。"""

from __future__ import annotations

import pytest

from fake_contracts import contracts_of
from test_board_contracts import Board, board  # noqa: F401


class Memory:
    def __init__(self):
        self.notes = []

    def add(self, owner, text, **k):
        self.notes.append((owner, text))


@pytest.fixture
def town(board, monkeypatch):  # noqa: F811
    import commissions

    commissions.reset()
    monkeypatch.setattr(commissions, "_pretty", lambda n: n)
    yield board
    commissions.reset()


SOUP = {"item": "Water", "why": "the soup pot is dry", "reward": "a bowl of soup"}


def test_board_requests_and_asked_favours_are_offered_by_npc(town):
    import commissions
    import job_board

    job_board.post(town, "Oren", "water", at=0, reason="the well is dry")
    job_board.post(town, "Hero", "canned", at=0)  # 玩家自己挂的不算
    card = commissions.offer_favor("Bea", "Hero", SOUP, location="Yard")
    assert commissions.offer_favor("Bea", "Hero", SOUP) == card  # 同一件不重复
    got = commissions.by_npc(town, "Hero")
    assert set(got) == {"Oren", "Bea"}
    [board_card] = got["Oren"]
    assert board_card["source"] == "board" and board_card["title"] == "Bring water to Oren"
    assert (board_card["why"], board_card["reward"]) == ("the well is dry", "4 cash")
    assert (card["what"], card["why"], card["reward"]) == ("Water", "the soup pot is dry", "a bowl of soup")
    assert commissions.offers_for(town, "Hero", "Bea") == [card]
    assert commissions.offers_for(town, "Ada", "Bea") == []  # 求的是玩家，不是别人


def test_accepting_a_board_request_takes_it_on(town):
    import commissions
    import job_board

    job_board.post(town, "Oren", "water", at=0, reason="the well is dry")
    [card] = commissions.offers_for(town, "Hero")
    mem = Memory()
    ok, msg = commissions.accept(town, "Hero", card["id"], at=5, memory=mem)
    assert ok and msg == "You took on Oren's request: Bring water to Oren (4 cash)."
    [c] = contracts_of(town)
    assert (c["from"], c["to"], c["status"]) == ("Oren", "Hero", "open")  # 委托板上那张，换成玩家在办
    assert commissions.offers_for(town, "Hero") == []  # 接下了就不再是能接的
    assert [o for o, _ in mem.notes] == ["Oren", "Hero"]
    assert commissions.accept(town, "Hero", card["id"])[0] is False


def test_accepting_a_favour_registers_it_and_declining_hides_it(town, monkeypatch):
    import commissions
    import dialogue_service

    made = []
    monkeypatch.setattr(dialogue_service, "register_favor_outcome",
                        lambda world, memory, giver, helper, favor, location: made.append((giver, helper, favor["item"], location)) or "Favor: Water")
    card = commissions.offer_favor("Bea", "Hero", SOUP, location="Yard")
    ok, msg = commissions.accept(town, "Hero", card["id"])
    assert ok and made == [("Bea", "Hero", "Water", "Yard")]
    assert commissions.offers_for(town, "Hero") == []

    card = commissions.offer_favor("Bea", "Hero", {"item": "Beans1", "why": "hungry"})
    mem = Memory()
    ok, msg = commissions.decline(town, "Hero", card["id"], memory=mem)
    assert ok and msg.startswith("You turned down Bea's request")
    assert mem.notes == [("Bea", "Hero turned down your request: Bring Beans1 to Bea.")]
    assert commissions.offers_for(town, "Hero") == []


def test_declined_board_request_stays_off_the_menu(town):
    import commissions
    import job_board

    job_board.post(town, "Oren", "water", at=0)
    [card] = commissions.offers_for(town, "Hero")
    assert commissions.decline(town, "Hero", card["id"])[0]
    assert commissions.offers_for(town, "Hero") == []
    assert len(commissions.offers_for(town, "Ada")) == 1  # 别人还能接


def test_pitch_uses_the_prepared_lines_or_falls_back_to_the_card(town, monkeypatch):
    import commissions
    import llm_service

    monkeypatch.setattr(llm_service, "get_llm_status", lambda: {"available": True})
    calls = []

    def gen(world, card, player, location, memory):
        calls.append(card["id"])
        return [{"speaker": card["from"], "text": "The pot's dry and the kids are hungry. Water? Soup's on me."}]

    monkeypatch.setattr(commissions, "_generate", gen)
    card = commissions.offer_favor("Bea", "Hero", SOUP)
    assert commissions.warm(town, "Hero", ["Bea"], "Yard") == 1
    assert commissions.warm(town, "Hero", ["Bea"], "Yard") == 0  # 已经在写 / 写好了
    lines, source = commissions.pitch(town, "Hero", card, "Yard")
    assert source == "prepared" and lines[0]["text"].startswith("The pot's dry")
    assert calls == [card["id"]]

    monkeypatch.setattr(commissions, "_generate", lambda *a: [])
    other = commissions.offer_favor("Oren", "Hero", {"item": "Beans1", "why": "the larder is empty", "reward": "2 cash"})
    lines, source = commissions.pitch(town, "Hero", other, "Yard")
    assert source == "template"
    assert lines == [{"speaker": "Oren", "text": "Could you get me Beans1? The larder is empty. I can offer 2 cash."}]
