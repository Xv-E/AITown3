"""规则 + 大模型说话：玩家说了时间、约了见面，照样落成约定（agent/player_talk.py）。"""

from __future__ import annotations

import json

import pytest

import decision_mode as dm
import deals
import when
from routine import sim_time_of

ME, NOW = "Traveller", sim_time_of(1, 10)


@pytest.fixture
def say(world, monkeypatch):
    """say(npc, 玩家的话, 大模型听成的事…)；大模型不改写，照用固定句式。"""
    import llm_router
    from dialogue_service import handle_talk_dialogue
    from director import build_from_blueprint, load_world

    monkeypatch.setattr("llm_service.get_llm_status", lambda: {"available": True})
    build_from_blueprint(world, load_world("diner"), clear=True)
    world.run_query("MERGE (m:WorldMeta {name: 'WorldMeta'}) SET m.sim_time = $t", t=NOW)

    def go(npc, text, *acts):
        seen = []

        def model(prompt, **_k):
            if "Turn what" not in prompt:
                return "no"
            seen.append(prompt)
            return json.dumps({"acts": list(acts)})

        monkeypatch.setattr(llm_router, "invoke_primary", model)
        world.run_query("MATCH (me:Person {name: $me})-[r:LOCATED_AT]->(), (:Person {name: $n})-[:LOCATED_AT]->(l) DELETE r "
                        "MERGE (me)-[:LOCATED_AT]->(l)", me=ME, n=npc)
        out = handle_talk_dialogue(world, ME, npc, "Diner", player_message=text, talk=dm.REWORDED)
        out["prompt"] = seen[0]
        return out
    go.world = world
    return go


def _terms(say, by):
    return [t for d in deals.open_deals(say.world) for t in d["terms"] if t["kind"] == "goal" and t["by"] == by]


def test_a_favour_is_booked_for_the_time_the_player_said(say):
    out = say("Oskar", "明天上午帮我打点水来", {"act": "get", "about": "water", "at": "明天上午"})
    assert "water," in out["prompt"]  # 水是采得出来的东西：世界里还没有也说得上
    assert out["tags"][0]["act"] == "offer" and out["tags"][0]["price"] > 0 and not _terms(say, "Oskar")
    say("Oskar", "好", {"act": "yes"})  # 要钱的先报价，说了好才算
    [t] = _terms(say, "Oskar")
    assert when.window(t) == (sim_time_of(2, 6), sim_time_of(2, 12))
    assert "Day 2, morning" in out["lines"][1]["text"]


def test_asking_for_the_tap_is_asking_for_water(say):
    out = say("Oskar", "帮我打点水来", {"act": "get", "about": "water_tap"})
    assert [(m["act"], m["about"]) for m in out["tags"]] == [("offer", "water")]


def test_a_meeting_is_on_both_lists_at_that_time(say):
    out = say("Oskar", "明天早上9点集市见", {"act": "meet", "place": "Market", "at": "明天早上9点"})
    assert "Market at Day 2 09:00" in out["lines"][1]["text"]
    assert out["lines"][-1]["deals"] == [
        f"New commission\nOskar will meet {ME} at Market\n{ME} will meet Oskar at Market\nat Day 2 09:00"]
    for who, other in (("Oskar", ME), (ME, "Oskar")):
        [t] = _terms(say, who)
        assert t["task"]["meet"] == other and when.window(t) == (sim_time_of(2, 9),) * 2


def test_no_time_is_asked_for_and_a_shift_is_a_no(say):
    assert [m["act"] for m in say("Oskar", "改天集市见", {"act": "meet", "place": "Market"})["tags"]] == ["ask_time"]
    assert not any(ln.get("deals") for ln in say("Oskar", "改天集市见", {"act": "meet", "place": "Market"})["lines"])
    out = say("Bo", "明天上午10点来花园见我", {"act": "meet", "place": "Garden", "at": "明天上午10点"})
    assert out["tags"][0]["why"] == "I'm busy then"
    assert not deals.open_deals(say.world)
    out = say("Bo", "明天上午10点集市见", {"act": "meet", "place": "Market", "at": "明天上午10点"})  # 他就在集市
    assert out["tags"][0]["act"] == "agree"


def test_a_bowl_bought_for_tonight_is_handed_over_tonight(say):
    held = "MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) WHERE i.item_kind = 'food' OR i.archetype = 'bowl_of_stew' RETURN i.name AS n"
    out = say("Marta", "今晚八点给我留一碗", {"act": "get", "about": "bowl_of_stew", "at": "今晚八点"})
    assert out["tags"][0]["act"] == "offer" and "Day 1 20:00" in out["lines"][1]["text"]
    say("Marta", "好", {"act": "yes"})
    assert not say.world.run_query(held, n=ME), "not yet: it is for tonight"
    assert when.window(_terms(say, "Marta")[0]) == (sim_time_of(1, 20),) * 2


def test_every_morning_is_not_one_time(say):
    say("Oskar", "以后每天早上给我送水", {"act": "get", "about": "water", "at": "每天早上"})
    say("Oskar", "好", {"act": "yes"})  # 要钱的先报价，说了好才算
    [t] = _terms(say, "Oskar")
    assert sim_time_of(1, 10) < when.window(t)[1] < sim_time_of(1, 24)  # 照旧：自己说个时间，先送一回


def test_a_time_the_model_forgot_to_copy_still_counts(say):
    say("Oskar", "Could you bring me some water before dark?", {"act": "get", "about": "water"})
    say("Oskar", "好", {"act": "yes"})  # 要钱的先报价，说了好才算
    [t] = _terms(say, "Oskar")
    assert t["when"]["k"] == "before" and when.window(t)[1] == sim_time_of(1, 21)


def test_a_place_with_its_translation_is_known_and_an_unknown_one_is_asked(say):
    out = say("Oskar", "明天9点菜园见", {"act": "meet", "place": "Garden (菜园)", "at": "明天9点"})
    assert out["tags"][0]["meet"] == "Garden"
    out = say("Lin", "明天9点月球见", {"act": "meet", "place": "Moon", "at": "明天9点"})
    assert [m["act"] for m in out["tags"]] == ["ask_place"]


def test_the_tags_say_times_in_chinese(monkeypatch):
    import game_lang
    import talk_raw

    zh = game_lang.tables("zh")
    monkeypatch.setattr(game_lang, "tables", lambda *_a: zh)
    m = {"act": "agree", "by": "Oskar", "to": ME, "about": "water"}
    for tag, said in (({"k": "part", "day": 2, "part": "morning"}, "第 2 天上午 06:00–12:00"),
                      ({"k": "part", "day": 2, "part": "day"}, "第 2 天白天 07:00–19:00"),
                      ({"k": "at", "day": 1, "hour": 20.0}, "第 1 天 20:00"),
                      ({"k": "before", "of": {"k": "at", "day": 1, "hour": 21.0}, "from": NOW}, "第 1 天 21:00 前")):
        booked = {"when": tag, "win": list(when.span(tag, lambda *_a: None))}
        assert said in talk_raw.text_of({**m, "booked": booked}, NOW)


def test_the_shown_name_of_a_thing_is_that_thing(say):
    import game_lang

    old = game_lang.current(), game_lang.world_id()
    game_lang.set_language("zh")
    game_lang.set_world("diner")
    try:
        for word in ("Bowl", "一碗炖菜", "bowl of stew"):
            out = say("Marta", "来碗炖菜", {"act": "get", "about": word})
            assert [(m["act"], m["about"]) for m in out["tags"]] == [("offer", "bowl of stew")], word
    finally:
        game_lang.set_language(old[0])
        game_lang.set_world(old[1])
