"""规则 + 大模型说话：玩家打的字由大模型翻成标签，怎么答由规则定（agent/player_talk.py）。"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

import decision_mode as dm
import money
import player_talk
from knowledge import knows_fact, load_knowledge

ME = "Keeper"


@pytest.fixture
def star(world, monkeypatch):
    from director import build_from_blueprint, load_world

    monkeypatch.setattr("llm_service.get_llm_status", lambda: {"available": True})
    build_from_blueprint(world, load_world("lab_star_room"), clear=True)
    return world


@pytest.fixture
def say(star, monkeypatch):
    """say(npc, 玩家的话, 大模型听成的事…)：换说法的那次不改写，照用固定句式。"""
    import llm_router
    from dialogue_service import handle_talk_dialogue

    def go(npc, text, *acts, now=1.0, broken=False):
        def model(prompt, **_k):
            if "Turn what" not in prompt:
                return "no"
            assert "WinchInTheGraveyard" not in prompt  # 知识的名字不给它看
            return "??" if broken else json.dumps({"acts": list(acts)})

        monkeypatch.setattr(llm_router, "invoke_primary", model)
        star.run_query("MERGE (m:WorldMeta {name: 'WorldMeta'}) SET m.sim_time = $t", t=now)
        star.run_query("MATCH (me:Person {name: $me})-[r:LOCATED_AT]->(), (:Person {name: $n})-[:LOCATED_AT]->(l) DELETE r "
                       "MERGE (me)-[:LOCATED_AT]->(l)", me=ME, n=npc)  # 站到他跟前：不在一处不成交
        dlg = handle_talk_dialogue(star, ME, npc, "Graveyard", player_message=text, loop=NS(sim_time=now),
                                   talk=dm.talk_style(dm.VOICE))
        assert dlg["source"] == "tags" and dlg["lines"][0] == {"speaker": ME, "text": text}
        assert [ln["speaker"] for ln in dlg["lines"][1:]] == [npc]  # 不替玩家说话
        return dlg
    return go


def _acts(dlg):
    return [(m["act"], m["by"]) for m in dlg["tags"]]


def _holder(world, item):
    rows = world.run_query("MATCH (p:Person)-[:HAS_ITEM]->(:Item {name: $i}) RETURN p.name AS n", i=item)
    return rows[0]["n"] if rows else None


def test_a_question_is_answered_from_what_they_know(star, say):
    dlg = say("Pell", "how do I open the lamp door?", {"act": "ask", "about": "LampDoor"})
    assert "WinchInTheGraveyard" in [m["about"] for m in dlg["tags"]]
    assert knows_fact(star, ME, "WinchInTheGraveyard")


def test_a_secret_stays_a_secret(star, say):
    star.run_query("MATCH (f:Fact {name: 'TunnelUnderTheEstate'}) SET f.secret_level = 1")  # 世界里现在没有秘密
    dlg = say("Osric", "what about the tunnel?", {"act": "ask", "about": "TunnelGrate"})
    assert ("withhold", "Osric") in _acts(dlg)
    assert not knows_fact(star, ME, "TunnelUnderTheEstate")


def test_a_price_is_named_first_and_paid_only_on_a_yes(star, say):
    had = money.have(star, ME)
    dlg = say("Osric", "sell me the bone key", {"act": "get", "about": "BoneKey"})
    assert _acts(dlg) == [("offer", "Osric")]
    price = dlg["tags"][0]["price"]
    assert price > 0 and str(price) in dlg["lines"][1]["text"]
    assert _holder(star, "BoneKey") == "Osric" and money.have(star, ME) == had
    assert _acts(say("Osric", "ok", {"act": "yes"}, now=2.0)) == [("agree", "Osric")]
    assert _holder(star, "BoneKey") == ME and money.have(star, ME) == had - price
    assert _acts(say("Osric", "yes", {"act": "yes"}, now=3.0)) == [("unclear", "Osric")]  # 成交一次就了结


@pytest.mark.parametrize("answer, later", [("no", 2.0), ("yes", 200.0)])
def test_a_no_or_a_late_yes_buys_nothing(star, say, answer, later):
    say("Osric", "sell me the bone key", {"act": "get", "about": "BoneKey"})
    say("Osric", answer, {"act": answer}, now=later)
    assert _holder(star, "BoneKey") == "Osric" and player_talk.pending(star, "Osric", ME) is None


def test_what_the_player_says_is_remembered_as_hearsay(star, say):
    dlg = say("Pell", "the bone key is at the mill", {"act": "tell", "about": "BoneKey", "place": "Mill"})
    assert _acts(dlg)[-1] == ("noted", "Pell")
    assert load_knowledge(star, "Pell").items["BoneKey"][0] == "Mill"


def test_names_the_world_does_not_have_and_small_talk_change_nothing(star, say):
    assert _acts(say("Pell", "where is Atlantis?", {"act": "ask", "about": "Atlantis"})) == [("unclear", "Pell")]
    assert _acts(say("Pell", "windy today")) == [("unclear", "Pell")]
    assert _acts(say("Pell", "hi", {"act": "greet"})) == [("greet", "Pell")]


def test_when_the_model_fails_the_names_in_the_text_still_count(star, say):
    dlg = say("Pell", "tell me about LampDoor", broken=True)
    assert "WinchInTheGraveyard" in [m["about"] for m in dlg["tags"]]


def test_someone_who_comes_asking_waits_for_the_players_yes(star, say, monkeypatch):
    import asking
    import contract_types
    import deals
    import llm_router
    from dialogue_service import handle_talk_dialogue

    goal = contract_types.goal_text(contract_types.thing_goal("Pell", "bread"))
    asking.set_topic(star, "Pell", ME, "get me bread", now=1.0, ask=goal, kind="bread")
    monkeypatch.setattr(llm_router, "invoke_primary", lambda *a, **k: "no")
    dlg = handle_talk_dialogue(star, "Pell", ME, "Graveyard", listener_speaks=False, loop=NS(
        sim_time=1.0, talk_plan=lambda n: None), talk=dm.talk_style(dm.VOICE))
    assert _acts(dlg) == [("request", "Pell")] and dlg["awaiting_reply"]
    assert not deals.open_deals(star)
    assert _acts(say("Pell", "sure", {"act": "yes"}, now=2.0)) == [("agree", ME), ("thanks", "Pell")]
    assert any(t.get("by") == ME for d in deals.open_deals(star) for t in d["terms"])


def test_lines_the_model_could_not_word_are_shown_in_the_games_language(star, say):
    import game_lang

    old = game_lang.current()
    game_lang.set_language("zh")
    try:
        said = say("Osric", "卖我骨钥匙", {"act": "get", "about": "BoneKey"})["lines"][1]["text"]
    finally:
        game_lang.set_language(old)
    assert said.startswith("报价 · ")
