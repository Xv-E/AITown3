"""委托板和「答应给东西」都是契约（kind = deliver）：挂委托、接下、送到、付酬劳、撤下、旧存档换过来。
不连 Neo4j：用 test_todos 的假世界加 fake_contracts。"""

from __future__ import annotations

import json

import pytest

from fake_contracts import contracts_of
from test_todos import Town


class Board(Town):
    """再加上钱：谁有几张钞票、付钱记下来；还有旧存档里的 :Request 节点。"""

    def __init__(self):
        super().__init__()
        self.cash = {"Oren": 10}
        self.paid = []
        self.old_requests = []

    def run_query(self, q, **k):
        if "MATCH (r:Request) WHERE r.poster IS NOT NULL RETURN" in q:
            return [{"r": r} for r in self.old_requests]
        if "MATCH (r:Request) WHERE r.poster IS NOT NULL DETACH DELETE" in q:
            self.old_requests = []
            return []
        if "(m:MarketGood {name: $k})" in q:
            return [{"p": 3}]
        return super().run_query(q, **k)


@pytest.fixture
def board(monkeypatch):
    import money

    w = Board()
    monkeypatch.setattr(money, "have", lambda world, who: world.cash.get(who, 0))

    def pay(world, frm, to, n):
        n = min(int(n), world.cash.get(frm, 0))
        world.cash[frm] = world.cash.get(frm, 0) - n
        world.cash[to] = world.cash.get(to, 0) + n
        world.paid.append((frm, to, n))
        return n

    monkeypatch.setattr(money, "pay", pay)
    return w


def _status(world):
    return [(c["from"], c["to"], c["status"]) for c in contracts_of(world)]


def test_a_posted_request_is_an_offer_nobody_has_taken(board):
    import job_board

    got = job_board.post(board, "Oren", "water", at=0, reason="the well is dry")
    assert got["reward"] == 4  # 市价 3 × 1.2，不超过他手上的 10
    assert job_board.post(board, "Oren", "water", at=1) is None  # 同一人同一类只挂一张
    assert _status(board) == [("Oren", "", "open")]
    assert job_board.open_requests(board)[0]["taker"] == ""
    assert "Oren needs water (pays 4 cash; one is worth about 3)" in job_board.prompt_text(board, "Ada")
    assert job_board.prompt_text(board, "Oren") == ""  # 自己挂的不给自己看


def test_someone_getting_it_for_another_does_not_post_it_again(board):
    """Lin 决定去办 Oren 的委托（Fulfil request），自己弄不到：不能把同一类东西再挂一张——那只是原样转发。"""
    import contract_types
    import job_board
    import todos

    board.cash["Lin"] = 5
    job_board.post(board, "Oren", "water", at=0)
    todos.add_goal(board, "Lin", {"goal": "Fulfil request", "target_entity": "Oren"}, now=3)
    assert job_board.helping_with(board, "Lin", "water") == "Oren"
    assert job_board.post(board, "Lin", "water", at=5) is None
    deal, said = contract_types._post(board, "Lin", [{"op": "has_item", "person": "Lin", "item": "kind:water"}],
                                      now=5, price=None)
    assert deal is None and "Oren asked for" in said
    assert job_board.helping_with(board, "Lin", "bread") == ""  # 别的东西照样能求人
    assert job_board.helping_with(board, "Ada", "water") == ""  # 没接的人也照样能求
    assert [c["from"] for c in contracts_of(board)] == ["Oren"]


def test_taking_it_claims_the_offer_with_its_pay(board):
    import job_board
    import todos

    job_board.post(board, "Oren", "water", at=0)
    t = todos.add(board, "Ada", "Oren", "water", now=10)
    assert t["pay"] == 4 and t["source"] == "board"
    assert _status(board) == [("Oren", "Ada", "open")]  # 同一份契约，换成她在办
    assert job_board.prompt_text(board, "Bo") == ""  # 接下了就不再招人
    assert todos.lines(board, "Ada", now=10)[0].endswith("pays 4 cash)")
    assert "Ada promised to get you water, you pay 4 cash when you get it" in todos.owed_lines(board, "Oren", now=10)[0]


def test_bringing_it_closes_it_and_pays(board):
    import job_board
    import todos

    job_board.post(board, "Oren", "water", at=0)
    todos.add(board, "Ada", "Oren", "water", now=10)
    board.give("Ada", "Water")
    said = job_board.on_give(board, "Ada", "Oren", "Water")
    assert "Ada brought Oren the water" in said
    done = todos.review(board, "Ada")
    assert len(done) == 1 and done[0]["given"] == "Water"
    todos.settle(board, "Ada", done[0], "kept")
    assert board.paid == [("Oren", "Ada", 4)]
    assert "brought it, paid 4" in todos.owed_lines(board, "Oren", now=20)[0]


def test_someone_who_never_took_it_can_just_bring_it(board):
    import job_board
    import todos

    job_board.post(board, "Oren", "water", at=0)
    assert job_board.on_give(board, "Bo", "Oren", "Water")
    assert _status(board) == [("Oren", "Bo", "open")]
    assert todos.review(board, "Bo")[0]["pay"] == 4


def test_a_promise_in_dialogue_is_a_contract_without_pay(board):
    import todos

    todos.add(board, "Ada", "Oren", "beans", now=0, source="promise")
    (c,) = contracts_of(board)
    assert (c["from"], c["to"], c["kind"], c["status"]) == ("Oren", "Ada", "deliver", "open")
    assert "Ada promised to get you beans (on Day 1 06:00, just now) — not brought yet" in todos.owed_lines(board, "Oren", now=0)[0]
    todos.drop(board, "Ada", ["1"], why="no tins left")
    assert "gave up (no tins left)" in todos.owed_lines(board, "Oren", now=0)[0]


def test_untaken_offers_are_taken_down_but_taken_ones_stay(board):
    import job_board
    import todos

    job_board.post(board, "Oren", "water", at=0)
    board.cash["Pip"] = 5
    job_board.post(board, "Pip", "canned", at=0)
    todos.add(board, "Ada", "Pip", "beans", now=1)
    assert len(job_board.tidy(board, now=job_board.EXPIRE_AFTER + 1)) == 1
    assert sorted(_status(board)) == [("Oren", "", "withdrawn"), ("Pip", "Ada", "open")]
    assert "taken down (nobody came)" in todos.owed_lines(board, "Oren", now=400)[0]


def test_old_request_nodes_become_contracts(board):
    import job_board

    board.old_requests = [
        {"id": "r1", "poster": "Oren", "kind": "water", "reward": 4, "status": "open", "created": 5.0, "taker": ""},
        {"id": "r2", "poster": "Pip", "kind": "canned", "reward": 2, "status": "done", "created": 1.0, "taker": "Ada",
         "paid": 2},
        {"id": "r3", "poster": "Bo", "kind": "water", "reward": 0, "status": "open", "created": 2.0, "taker": "Ada"},
    ]
    assert job_board.migrate(board) == 3 and board.old_requests == []
    got = sorted((c["from"], c["to"], c["status"], json.loads(c["data"]).get("pay")) for c in contracts_of(board))
    # r3 是对话里答应的：她身上本来就记着一条，不重复
    assert got == [("Oren", "", "open", 4), ("Pip", "Ada", "done", 2)]


def test_when_a_request_comes_down_those_still_looking_stop_too(board):
    """跑出来的：Milo 的悬赏撤了，Pell 和 Osric 还在替他找。没接下那张、只是记在心里的，也一起作废。"""
    import intents
    import job_board
    import todos

    job_board.post(board, "Oren", "water", at=0)
    want = {"goal": "Fulfil request", "target_entity": "Oren"}
    intents.park(board, "Ada", dict(want, args=["Water"]), missing="no water", now=1)
    intents.park(board, "Lin", dict(want, args=["canned"]), missing="no cans", now=1)
    intents.park(board, "Pip", {"goal": "Collect item", "target_entity": "kind:water"}, missing="no water", now=1)
    job_board.tidy(board, now=2)
    assert len(todos.load(board, "Ada")) == 1, "still up: she keeps looking"
    job_board.tidy(board, now=job_board.EXPIRE_AFTER + 1)
    assert todos.load(board, "Ada") == []
    assert ("Ada", "Ada", "cancelled") in _status(board)
    assert len(todos.load(board, "Lin")) == 1, "something else for him"
    assert len(todos.load(board, "Pip")) == 1, "for himself"


# ---------- 一张只能一个人接 ----------

WANT = {"goal": "Fulfil request", "target_entity": "Oren"}


def test_only_one_can_take_a_request(board):
    """A 接下了，B 接不了，也不会变成一条没有酬劳的承诺；A 放回去了 B 才能接。"""
    import job_board
    import money
    import todos

    job_board.post(board, "Oren", "water", at=0)
    assert job_board.taken_from(board, "Bo", "Oren", "water") == ""
    mine = todos.add_goal(board, "Ada", WANT, now=1)
    assert mine["pay"] == 4 and job_board.taken_from(board, "Ada", "Oren", "water") == ""
    for goal in (WANT, dict(WANT, args=["kind:water"])):
        assert todos.add_goal(board, "Bo", goal, now=2) is None
    assert todos.load(board, "Bo") == [] and _status(board) == [("Oren", "Ada", "open")]
    assert job_board.taken_from(board, "Bo", "Oren", "water") == job_board.taken_from(board, "Bo", "Oren") == "Ada"
    assert money.paid_jobs(board, "Bo") == [], "no way to earn either"
    job_board.put_back(board, "Ada", mine["cid"])
    assert todos.add_goal(board, "Bo", WANT, now=3)["pay"] == 4


def test_the_other_request_of_the_same_person_can_still_be_taken(board):
    import job_board
    import todos

    job_board.post(board, "Oren", "water", at=0)
    job_board.post(board, "Oren", "canned", at=0)
    todos.add(board, "Ada", "Oren", "water", now=1)
    assert todos.add_goal(board, "Bo", WANT, now=2)["kind"] == "canned"


def test_those_still_thinking_about_it_stop_once_it_is_taken(board):
    import intents
    import job_board
    import todos

    job_board.post(board, "Oren", "water", at=0)
    for who in ("Ada", "Bo"):
        intents.park(board, who, dict(WANT, args=["Water"]), missing="no water", now=1)
    todos.add_goal(board, "Ada", WANT, now=2)
    assert todos.load(board, "Bo") == [] and len(todos.load(board, "Ada")) == 2


def test_what_was_promised_face_to_face_stays_but_only_who_brought_it_did_it(board):
    """Bo 当面答应过 Oren，Ada 接了委托先送到：Ada 办成、拿钱；Bo 那条不用办了，不算他办成，也没有酬劳。"""
    import job_board
    import todos

    job_board.post(board, "Oren", "water", at=0)
    todos.add(board, "Ada", "Oren", "water", now=1)
    assert todos.add(board, "Bo", "Oren", "water", now=2, source="promise")
    assert job_board.taken_from(board, "Bo", "Oren", "water") == "", "he gave his word: he may go on with it"
    job_board.on_give(board, "Ada", "Oren", "Water")
    board.give("Oren", "Water")
    assert todos.review(board, "Bo") == [] and todos.not_needed(board, "Ada") == []
    [t] = todos.not_needed(board, "Bo")
    assert t["note"] == "got it another way" and todos.load(board, "Bo") == []
    [done] = todos.review(board, "Ada")
    todos.settle(board, "Ada", done, "kept")
    assert board.paid == [("Oren", "Ada", 4)]
    assert ("Oren", "Bo", "withdrawn") in _status(board)


def test_she_is_told_who_took_it(board):
    from types import SimpleNamespace as NS

    import job_board
    import todos
    from game_loop import GameLoop

    lp = GameLoop.__new__(GameLoop)
    lp.world, lp.verbose = board, False
    job_board.post(board, "Oren", "water", at=0)
    state = NS(agent=NS(name="Bo"))
    assert lp._already_taken(state, WANT) == ""
    todos.add(board, "Ada", "Oren", "water", now=1)
    assert lp._unasked(state, WANT).startswith("Ada has already taken on Oren's request")
