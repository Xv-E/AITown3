"""开口那方自己说的价钱、数量为准（dialogue_service.as_asker_said）：抽出来的条款把付钱方向、办事的人、数量弄错时纠正。
场景回归里跑出来的几种错法。不连 Neo4j。"""

from __future__ import annotations


def _t(kind, by, for_, **k):
    return {"kind": kind, "by": by, "for": for_, "step": k.pop("step", 1), **k}


def test_reading_the_price_and_the_count_from_what_she_said():
    from dialogue_service import asked_count, offered_pay

    assert offered_pay("Oskar，帮我弄两筐菜来，我付你3块钱。") == 3
    assert offered_pay("给你十五块，帮我跑一趟") == 15
    assert offered_pay("I'll pay you 4 if you bring me two bowls") == 4
    assert offered_pay("帮我弄两筐菜来") == 0
    assert asked_count("Oskar，帮我弄两筐菜来，我付你3块钱。") == 2
    assert asked_count("I'll pay you 4 if you bring me two bowls") == 2
    assert asked_count("买一碗炖菜和两瓶水") == 0  # 好几个数：说不准是哪一样的
    assert asked_count("帮我跑一趟，我付你3块钱") == 0


def test_money_the_wrong_way_round_and_the_count_are_put_right():
    """跑出来的：'Oskar pays Traveller 3 cash; Oskar will see that Traveller has 1 produce'。"""
    from dialogue_service import as_asker_said

    got = as_asker_said([_t("pay", "Oskar", "Traveller", cash=3), _t("give", "Oskar", "Traveller", what="produce", step=2)],
                        "Traveller", "Oskar", "Oskar，帮我弄两筐菜来，我付你3块钱。")
    assert got == [_t("pay", "Traveller", "Oskar", cash=3),
                   _t("give", "Oskar", "Traveller", what="produce", count=2, step=2)]


def test_she_pays_so_the_work_is_not_hers():
    """跑出来的：'Traveller pays Oskar 3 cash; Traveller will see that Oskar has 1 produce'。"""
    from dialogue_service import as_asker_said

    got = as_asker_said([_t("pay", "Traveller", "Oskar", cash=3), _t("give", "Traveller", "Oskar", what="stew", count=1),
                         _t("do", "Traveller", "Oskar", do={"do": "tell", "what": "Oskar", "about": "the price"})],
                        "Traveller", "Oskar", "帮我去饭馆买一碗炖菜带过来给我，回来告诉我多少钱，我付你3块钱。")
    assert [(t["kind"], t["by"], t["for"]) for t in got] == [("pay", "Traveller", "Oskar"), ("give", "Oskar", "Traveller"),
                                                            ("do", "Oskar", "Traveller")]
    assert got[2]["do"]["what"] == "Traveller" and got[1]["count"] == 1


def test_a_missing_price_is_added_and_a_right_deal_is_left_alone():
    from dialogue_service import as_asker_said

    terms = [_t("give", "Oskar", "Traveller", what="produce", count=2)]
    got = as_asker_said(terms, "Traveller", "Oskar", "帮我弄两筐菜来，我付你3块钱")
    assert got[0] == _t("pay", "Traveller", "Oskar", cash=3) and got[1] == terms[0]
    right = [_t("pay", "Traveller", "Oskar", cash=3), _t("give", "Oskar", "Traveller", what="produce", count=2, step=2)]
    assert as_asker_said(right, "Traveller", "Oskar", "帮我弄两筐菜来，我付你3块钱") == right
    # 没说价钱：付钱的、办事的都不动（她也可能是答应替对方办事、对方付她）
    other = [_t("pay", "Oskar", "Traveller", cash=2), _t("do", "Traveller", "Oskar", do={"do": "go", "what": "Market"})]
    assert as_asker_said(other, "Traveller", "Oskar", "好，我替你去趟市场") == other
