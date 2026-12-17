"""对话里谈成的都成约定：问一次「谈成了哪几笔、各是哪些条款」，双方的都算；问不到用回话自己填的
（不依赖 Neo4j / 大模型）。"""

from __future__ import annotations

import json

import agreements
import dialogue_service as ds


class _World:
    def run_query(self, query, **params):
        return []


def _talk(*pairs):
    return {"source": "llm", "lines": [{"speaker": who, "text": text} for who, text in pairs]}


# ---------- 要不要问 ----------

def test_a_yes_or_a_filled_promise_is_asked():
    d = _talk(("Traveller", "Could you look at my cart?"), ("Ren", "Sure, I'll check it after my shift."))
    assert agreements.need_extract(d, "Traveller", "Ren")
    assert agreements.need_extract({"lines": [], "promise": "stew_pot"}, "Traveller", "Ren")
    d = _talk(("Traveller", "Here's my produce, cook it for me."), ("Ren", "Mm."))
    assert agreements.need_extract(d, "Traveller", "Ren")  # 先开口的那方交东西


def test_small_talk_is_not_asked():
    assert not agreements.need_extract(_talk(("Traveller", "Nice day."), ("Ren", "Mm.")), "Traveller", "Ren")


# ---------- 问出来的条款 ----------

def test_the_answer_becomes_deals_of_terms():
    raw = json.dumps({"deals": [
        {"terms": [{"step": 1, "by": "Traveller", "gives": "produce", "count": 2},
                   {"step": 2, "by": "Ren", "gives": "pot of stew"}]},
        {"terms": [{"step": 1, "by": "Traveller", "pays": 1}]},  # 只有钱：不是一笔
        {"terms": [{"step": 1, "by": "Traveller", "lends": "letter"},
                   {"step": 2, "by": "Ren", "does": {"do": "read", "what": "letter"}},
                   {"step": 1, "by": "Somebody", "gives": "gold"}]},
    ]})
    got = agreements.parse(raw, "Traveller", "Ren")
    assert [[(t["kind"], t["by"], t["for"], t["step"]) for t in d] for d in got] == [
        [("give", "Traveller", "Ren", 1), ("give", "Ren", "Traveller", 2)],
        [("lend", "Traveller", "Ren", 1), ("do", "Ren", "Traveller", 2)],
    ]
    assert got[0][0]["count"] == 2 and got[0][1]["what"] == "pot_of_stew"
    assert got[1][1]["do"] == {"do": "read", "what": "letter"}
    assert agreements.parse("not json", "Traveller", "Ren") == []


def test_the_prompt_reads_earlier_lines_and_names_the_term_kinds():
    seen = []
    d = _talk(("Ren", "Fine, one cash."))
    d["_history"] = [{"speaker": "Traveller", "text": "I'd like a bowl."}]
    agreements.extract(d, "Traveller", "Ren", "Diner", invoke=lambda p: seen.append(p) or '{"deals": []}')
    assert "I'd like a bowl." in seen[0] and "Fine, one cash." in seen[0]
    assert all(k in seen[0] for k in ('"pays"', '"gives"', '"does"', '"lends"', '"lets_take"'))

    def _boom(prompt):
        raise RuntimeError("down")

    assert agreements.extract(d, "Traveller", "Ren", "Diner", invoke=_boom) == []


# ---------- 对话 → 约定 ----------

def _keep(monkeypatch, dialogue, found, *, players=()):
    made = []
    monkeypatch.setattr(agreements, "extract", lambda d, a, b, loc, invoke=None: found)
    monkeypatch.setattr(ds, "_is_player_name", lambda world, name: name in players)
    monkeypatch.setattr(ds, "_make_deal", lambda world, memory, d, a, b, loc, terms: made.append(
        [(t["kind"], t["by"]) for t in terms]))
    ds._keep_agreements(_World(), None, dialogue, "Traveller", "Ren", "Diner")
    return made


def test_the_asked_terms_win_over_the_reply_fields(monkeypatch):
    import deals

    d = _talk(("Traveller", "Here's my produce, cook it for me."), ("Ren", "Alright."))
    d["promise"] = "stew_pot"
    found = [[deals.term("give", "Traveller", "Ren", what="produce", count=2, step=1),
              deals.term("give", "Ren", "Traveller", what="stew_pot", step=2)]]
    assert _keep(monkeypatch, d, found) == [[("give", "Traveller"), ("give", "Ren")]]


def test_without_an_answer_the_reply_fields_make_the_deal(monkeypatch):
    d = _talk(("Traveller", "A bowl, please."), ("Ren", "One cash."))
    d.update(promise="bowl_of_stew", price=1)
    assert _keep(monkeypatch, d, []) == [[("pay", "Traveller"), ("give", "Ren")]]


def test_mock_replies_are_not_asked(monkeypatch):
    d = _talk(("Traveller", "Will you?"), ("Ren", "I'll do it."))
    d["source"] = "mock"
    asked = []
    monkeypatch.setattr(agreements, "extract", lambda *a, **k: asked.append(1) or [])
    ds._keep_agreements(_World(), None, d, "Traveller", "Ren", "Diner")
    assert asked == []


def test_a_player_saying_they_will_do_something_is_left_out(monkeypatch):
    import deals

    made = []
    monkeypatch.setattr(ds, "_is_player_name", lambda world, name: name == "Traveller")
    monkeypatch.setattr(deals, "make", lambda world, parties, terms, **k: made.append(terms) or (None, ""))
    terms = [deals.term("do", "Traveller", "Ren", do={"do": "go", "what": "market"}, step=1),
             deals.term("pay", "Ren", "Traveller", cash=2, step=2)]
    assert ds._make_deal(_World(), None, {}, "Traveller", "Ren", "Diner", terms) is None
    assert made == []  # 只剩钱：不成


def test_a_deal_reports_back_to_the_dialogue(monkeypatch):
    import combat
    import deals

    monkeypatch.setattr(combat, "now", lambda world: 1.0)
    monkeypatch.setattr(ds, "_is_player_name", lambda world, name: False)
    monkeypatch.setattr(ds, "_handed_item", lambda world, d, to, kind: "")

    def _make(world, parties, terms, **k):
        for n, t in enumerate(terms):
            t.update(n=n, todo=f"k{n}" if t["kind"] != "pay" else None)
        return {"id": "deal|x", "terms": terms}, "Deal: Traveller pays Ren 1 cash (done) → Ren gives Traveller bowl of stew"

    monkeypatch.setattr(deals, "make", _make)
    d = {}
    ds._make_deal(_World(), None, d, "Traveller", "Ren", "Diner",
                  [deals.term("pay", "Traveller", "Ren", cash=1, step=1),
                   deals.term("give", "Ren", "Traveller", what="bowl_of_stew", step=2)])
    assert d["promised"] == "bowl_of_stew" and d["deals"] == ["deal|x"]
    assert d["aside"].startswith("Deal: Traveller pays Ren 1 cash")


def test_no_cash_says_no_deal(monkeypatch):
    import combat
    import deals

    monkeypatch.setattr(combat, "now", lambda world: 1.0)
    monkeypatch.setattr(ds, "_is_player_name", lambda world, name: False)
    monkeypatch.setattr(ds, "_handed_item", lambda world, d, to, kind: "")
    monkeypatch.setattr(deals, "make", lambda world, parties, terms, **k: (None, "Traveller can't pay the 1 cash"))
    d = {}
    ds._make_deal(_World(), None, d, "Traveller", "Ren", "Diner",
                  [deals.term("pay", "Traveller", "Ren", cash=1, step=1),
                   deals.term("give", "Ren", "Traveller", what="bowl_of_stew", step=2)])
    assert d["aside"] == "No deal: Traveller can't pay the 1 cash"


# ---------- decision-model 判断要不要问 ----------

def _fake_decision(monkeypatch, p):
    import decision_model

    seen = []
    monkeypatch.setattr(decision_model, "available", lambda: True)
    monkeypatch.setattr(decision_model, "yes_prob", lambda state, q: (seen.append(state) or p))
    return seen


def test_decision_model_says_whether_a_deal_was_struck(monkeypatch):
    seen = _fake_decision(monkeypatch, 0.9)
    assert agreements.need_extract(_talk(("Traveller", "Nice day."), ("Ren", "Mm.")), "Traveller", "Ren")
    assert "Ren: Mm." in seen[0]
    _fake_decision(monkeypatch, 0.1)
    d = _talk(("Traveller", "Could you look at my cart?"), ("Ren", "Sure, I'll check it after my shift."))
    assert not agreements.need_extract(d, "Traveller", "Ren")  # 模型说没谈成，台词像也不问


def test_a_filled_promise_skips_the_decision_model(monkeypatch):
    seen = _fake_decision(monkeypatch, 0.0)
    assert agreements.need_extract({"lines": [], "promise": "stew_pot"}, "Traveller", "Ren")
    assert not seen


def test_no_decision_answer_falls_back_to_the_wording(monkeypatch):
    _fake_decision(monkeypatch, None)
    assert not agreements.need_extract(_talk(("Traveller", "Nice day."), ("Ren", "Mm.")), "Traveller", "Ren")
    d = _talk(("Traveller", "Could you look at my cart?"), ("Ren", "Sure, I'll check it after my shift."))
    assert agreements.need_extract(d, "Traveller", "Ren")


def test_a_maybe_is_not_a_deal(monkeypatch):
    _fake_decision(monkeypatch, 0.62)  # 试玩里「谁拿菜来我出 4 张」这种还没人接的开价
    assert not agreements.need_extract(_talk(("Lin", "Morning!"), ("Bo", "I'm paying 4 cash for produce.")), "Lin", "Bo")
    monkeypatch.setenv("AGREEMENT_DECIDE_MIN", "0.5")
    assert agreements.need_extract(_talk(("Lin", "Morning!"), ("Bo", "I'm paying 4 cash for produce.")), "Lin", "Bo")
