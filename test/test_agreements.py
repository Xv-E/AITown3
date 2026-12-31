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


def test_a_maybe_is_not_a_deal(monkeypatch):
    _fake_decision(monkeypatch, 0.62)  # 试玩里「谁拿菜来我出 4 张」这种还没人接的开价
    assert not agreements.need_extract(_talk(("Lin", "Morning!"), ("Bo", "I'm paying 4 cash for produce.")), "Lin", "Bo")
    monkeypatch.setenv("AGREEMENT_DECIDE_MIN", "0.5")
    assert agreements.need_extract(_talk(("Lin", "Morning!"), ("Bo", "I'm paying 4 cash for produce.")), "Lin", "Bo")


# ---------- 专门来要一样东西的 ----------

HANDED = _talk(("Nora", "现在需要你帮我把银钥匙拿来。"), ("Hanna", "银钥匙在这儿，我给你。不过星室门在哪？你真知道怎么去吗？"))


def test_a_yes_to_what_she_came_for_counts_even_without_a_bargain(monkeypatch):
    """跑出来的：他说「我给你」又反问了一句，不像谈成了一笔交易（0.43），就被记成了不肯。"""
    import decision_model

    asked = []
    monkeypatch.setattr(decision_model, "available", lambda: True)
    monkeypatch.setattr(decision_model, "yes_prob",
                        lambda talk, q: asked.append(q) or (0.99 if "silver key" in q else 0.43))
    assert agreements.need_extract(HANDED, "Nora", "Hanna", asked="kind:silver_key")
    assert len(asked) == 1 and "Nora asked Hanna for this: silver key" in asked[0]
    assert not agreements.need_extract(HANDED, "Nora", "Hanna")


def test_dodging_the_question_is_still_not_a_yes(monkeypatch):
    import decision_model

    monkeypatch.setattr(decision_model, "available", lambda: True)
    monkeypatch.setattr(decision_model, "yes_prob", lambda talk, q: 0.01)
    assert not agreements.need_extract(HANDED, "Nora", "Hanna", asked="silver_key")


# ---------- 约的时间：以说过的话为准 ----------

def _gives(at):
    return {"kind": "give", "by": "Ren", "for": "Traveller", "what": "water", "step": 1, "at": at}


def _right(monkeypatch, at, *said, hour=10.0):
    import combat
    from routine import sim_time_of

    monkeypatch.setattr(combat, "now", lambda _w: sim_time_of(1, hour))
    talk = _talk(*[(who, s) for who, s in zip(("Traveller", "Ren"), said)])
    return agreements.right_times(None, [_gives(at)], talk)[0]["at"]


def test_a_day_nobody_named_is_not_believed(monkeypatch):
    """真模型跑出来的：「明天早上9点」写成 day 1 09:00，「今晚八点」写成 day 0 20:00，都已经过去了。"""
    from routine import parse_when, sim_time_of

    now = sim_time_of(1, 10)
    at = _right(monkeypatch, "day 1 09:00", "明天早上9点我们在集市见，好吗？", "行，明天早上九点，集市见。我不会迟到。")
    assert parse_when(at, now) == sim_time_of(2, 9)
    at = _right(monkeypatch, "day 0 20:00", "今晚八点给我留一碗炖菜，我来取，行吗？", "八点我正忙，不过可以给你留一碗。")
    assert parse_when(at, now) == sim_time_of(1, 20)
    assert parse_when(_right(monkeypatch, "day 5 20:00", "Come at 8pm.", "Fine."), now) == sim_time_of(1, 20)  # 去掉瞎猜的那天


def test_a_day_that_was_named_or_words_that_say_it_all_stay(monkeypatch):
    assert _right(monkeypatch, "day 3 09:00", "Day 3 at 9?", "Sure.") == "day 3 09:00"
    assert _right(monkeypatch, "第3天 9点", "第三天九点行吗", "行") == "第3天 9点"
    assert _right(monkeypatch, "after work", "After work?", "Sure.") == "after work"
    assert _right(monkeypatch, "09:00", "明天早上9点", "好", hour=8.0) == "明天早上9点"  # 漏了哪天的补上


def test_the_time_on_the_going_is_the_time_of_the_bringing():
    """真模型爱写成一条：去水龙头（after work）+ 给水，时间在去上。"""
    raw = json.dumps({"deals": [{"terms": [
        {"step": 1, "by": "Ren", "does": {"do": "go", "what": "WaterTap", "at": "after work"}, "gives": "water"}]}]})
    [[t]] = agreements.parse(raw, "Traveller", "Ren")
    assert (t["kind"], t["at"]) == ("give", "after work")
    go = {"kind": "do", "by": "Ren", "for": "Traveller", "step": 1, "do": {"do": "go", "what": "WaterTap", "at": "after work"}}
    bare = {k: v for k, v in _gives("").items() if k != "at"}
    assert agreements.share_times([go, dict(bare, step=2)])[1]["at"] == "after work"
    walk = dict(go, do={"do": "go", "what": "Market"})
    assert agreements.share_times([walk, _gives("before dark")])[0]["do"]["at"] == "before dark"
    late = dict(go, do={"do": "go", "what": "Market", "at": "at 9"})  # 去集市是另一件事
    assert "at" not in agreements.share_times([late, dict(bare, step=2)])[1]
    assert ds.with_reply(_World(), [go], [bare], "Traveller", "Ren")[0].get("at") == "after work"


def test_a_time_in_the_talk_makes_a_shaky_yes_worth_asking(monkeypatch):
    monkeypatch.setattr(agreements, "decided_agreed", lambda *a: 0.6)
    assert agreements.need_extract(_talk(("A", "Meet me tomorrow at 9?"), ("B", "I'll be there.")), "A", "B")
    assert not agreements.need_extract(_talk(("A", "Nice bread."), ("B", "Two cash.")), "A", "B")


def test_eight_o_clock_is_the_evening_that_was_said(monkeypatch):
    at = _right(monkeypatch, "8 o'clock", "今晚八点给我留一碗炖菜，行吗？", "八点我正忙，不过可以给你留一碗。")
    from routine import parse_when, sim_time_of

    assert parse_when(at, sim_time_of(1, 10)) == sim_time_of(1, 20)


def test_things_named_in_chinese_are_still_things(monkeypatch):
    import game_lang

    zh = game_lang.tables("zh")
    monkeypatch.setattr(game_lang, "tables", lambda *_a: zh)
    assert game_lang.id_of("水") == "water" and game_lang.id_of("广场的水龙头").lower().replace("_", "") == "watertap"
    assert game_lang.id_of("water") == "water" and game_lang.id_of("独角兽") == "独角兽"
    [[t]] = agreements.parse('{"deals":[{"terms":[{"step":1,"by":"Ren","gives":"水","at":"下班后"}]}]}', "Traveller", "Ren")
    assert (t["what"], t["at"]) == ("water", "下班后")


def test_a_meeting_with_a_person_for_a_place_takes_the_place_they_named():
    class Town:
        def run_query(self, q, **_k):
            return [{"n": "Garden"}, {"n": "Market"}]

    meet = {"kind": "do", "by": "Oskar", "for": "Lin", "step": 1, "do": {"do": "meet", "what": "Lin", "at": "tomorrow at 9"}}
    talk = _talk(("Lin", "Meet me at the market tomorrow at 9?"), ("Oskar", "I'll be there."))
    assert agreements.right_places(Town(), [meet], talk, ("Lin", "Oskar"))[0]["do"]["what"] == "Market"


# ---------- 还价 ----------

def _left(monkeypatch, at, *said, more=(), hour=10.0):
    import combat
    from routine import sim_time_of

    monkeypatch.setattr(combat, "now", lambda _w: sim_time_of(1, hour))
    talk = _talk(*said[-1:])
    talk["_history"] = [{"speaker": w, "text": s} for w, s in said[:-1]]
    return agreements.without_counter_offers(_World(), [_gives(at), *more], talk)


ASK = ("Traveller", "今晚八点给我留一碗炖菜，我来取，行吗？")
COUNTER = ("Ren", "八点我正忙，没法留。要不你七点半来？那时候我刚开完锅。")


def test_another_time_is_not_agreed_until_the_other_says_yes(monkeypatch):
    for at in ("seven thirty", "七点半", "7:30pm"):
        assert _left(monkeypatch, at, ASK, COUNTER) == [], at
    en = [("Traveller", "Meet me tomorrow at 9?"), ("Ren", "Can't at 9. How about half past ten tomorrow?")]
    assert _left(monkeypatch, "half past ten tomorrow", *en) == []
    # 又坚持了一遍原来的时间：还是没谈拢
    assert _left(monkeypatch, "七点半", ASK, COUNTER, ("Traveller", "不行，就今晚八点。"), ("Ren", "只能七点半。")) == []


def test_a_yes_to_the_other_time_is_a_deal(monkeypatch):
    for yes in ("好", "行，那就七点半", "好，我八点前走"):
        assert len(_left(monkeypatch, "七点半", ASK, COUNTER, ("Traveller", yes), ("Ren", "那七点半见。"))) == 1, yes


def test_saying_when_more_exactly_is_not_a_counter_offer(monkeypatch):
    for at, *said in (
            ("tomorrow around 8:00", ("Traveller", "明天上午帮我打点水来？"), ("Ren", "行，明早八点左右。")),
            ("天黑前", ("Traveller", "帮我打点水来？"), ("Ren", "行，天黑前给你。")),
            ("今晚八点", ASK, ("Ren", "八点我正忙，不过可以给你留一碗。")),
            ("今晚八点", ASK, ("Ren", "行。我七点半就开锅了。")),
            ("9pm", ("Traveller", "今晚八点或者九点来取？"), ("Ren", "九点吧。"))):
        assert len(_left(monkeypatch, at, *said)) == 1, at


def test_only_the_part_still_open_is_left_out(monkeypatch):
    water = _gives("明天上午")
    said = (("Traveller", "明天上午打点水来，今晚八点留碗菜，行吗？"), ("Ren", "水行，明天上午。菜要不七点半？"))
    assert _left(monkeypatch, "七点半", *said, more=[water]) == [water]


def test_the_time_agreed_keeps_the_evening_they_were_talking_about(monkeypatch):
    import combat
    from routine import parse_when, sim_time_of, stamp

    now = sim_time_of(1, 10)
    monkeypatch.setattr(combat, "now", lambda _w: now)
    for asked, other, at, want in (
            ("今晚八点给我留一碗炖菜，行吗？", "要不你七点半来？", "7:30", "Day 1 19:30"),
            ("明天晚上八点给我留一碗，行吗？", "要不你七点半来？", "7:30", "Day 2 19:30"),
            ("Stew for me at 8 tonight?", "How about half past seven?", "half past seven", "Day 1 19:30"),
            ("明天早上九点见？", "十点吧？", "10:00", "Day 2 10:00"),
            ("给我留一碗，行吗？", "你七点半来。", "7:30", "Day 1 19:30"),
            ("给我留一碗，行吗？", "你早上七点半来。", "7:30", "Day 2 07:30")):
        talk = _talk(("Traveller", asked), ("Ren", other), ("Traveller", "好。"), ("Ren", "行，等你。"))
        [t] = agreements.right_times(None, [_gives(at)], talk)
        assert stamp(parse_when(t["at"], now)) == want, (asked, other)
