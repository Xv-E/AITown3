"""NPC 之间的交流是标签（agent/talk_tags.py）：不用大模型也能传信息、谈约定；大模型只换说法。"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

import talk_tags
from knowledge import hear_plan, load_knowledge, note_state

HAUL = "gather_haul_deadwood"


@pytest.fixture
def village(world, monkeypatch):
    from director import build_from_blueprint, load_world
    import llm_router

    def refuse(*_a, **_k):
        raise AssertionError("a model was called")

    monkeypatch.setattr(llm_router, "invoke_primary", refuse)
    build_from_blueprint(world, load_world("riverbend"), clear=True)
    return world


def _saw(world, who, stock, t):
    """who 在 t 时看到树林还剩 stock 根，然后离开。"""
    world.run_query("MATCH (i:Item {name: 'Woodlot'}) SET i.stock = $s", s=stock)
    note_state(world, who, "Forest", t=t)
    world.run_query("MERGE (m:WorldMeta {name: 'WorldMeta'}) SET m.sim_time = $t", t=t)


def _loop(now, **plans):
    return NS(sim_time=now, talk_plan=lambda n: ([(HAUL, [n, "Woodlot", "Forest"])], {}) if n in plans else None)


def _thinks(world, who):
    from knowledge import filter_snapshot, load_known_snapshot

    k = load_knowledge(world, who)
    return filter_snapshot(load_known_snapshot(world, who, k), who, k).objects["Woodlot"][1]["stock"]


def _talk(world, a, b, loop, **kw):
    from dialogue_service import handle_talk_dialogue

    return handle_talk_dialogue(world, a, b, "Village", force_mock=True, loop=loop, **kw)


def _acts(dlg):
    return [(m["act"], m["by"]) for m in dlg["tags"]]


def test_a_plan_brings_out_the_news_that_spoils_it(village):
    _saw(village, "Lia", 0, 5.0)
    assert _thinks(village, "Kai") == 4
    dlg = _talk(village, "Kai", "Lia", _loop(6.0, Kai=1))
    assert _acts(dlg) == [("plan", "Kai"), ("tell", "Lia")]
    assert "saw · Woodlot · log 0" in dlg["lines"][1]["text"]
    assert _thinks(village, "Kai") < 1
    assert talk_tags.bare_ahead(village, "Kai", [(HAUL, ["Kai", "Woodlot", "Forest"])], "Village") == ("Woodlot", "log")
    assert load_knowledge(village, "Kai").states["Woodlot"][1] == 5.0  # 记的是看到的时间，不是听说的时间


def test_news_is_told_once_and_old_news_never_wins(village):
    _saw(village, "Lia", 0, 5.0)
    _talk(village, "Kai", "Lia", _loop(6.0))
    assert _acts(_talk(village, "Kai", "Lia", _loop(7.0))) == [("greet", "Kai"), ("greet", "Lia")]
    _saw(village, "Oren", 4, 8.0)  # Oren 看得更晚
    dlg = _talk(village, "Lia", "Oren", _loop(9.0))
    assert _acts(dlg) == [("tell", "Oren")]
    assert _thinks(village, "Lia") == 4
    dlg = _talk(village, "Kai", "Lia", _loop(9.0))  # 转述：说得出是听谁说的
    assert "from: Oren" in dlg["lines"][0]["text"]


def test_the_last_log_is_left_to_whoever_spoke_first(village):
    for who in ("Kai", "Lia"):
        _saw(village, who, 1, 5.0)
    dlg = _talk(village, "Kai", "Lia", _loop(5.0, Kai=1, Lia=1))
    assert _acts(dlg) == [("plan", "Kai"), ("yield", "Lia")]
    assert _thinks(village, "Lia") == 0 and _thinks(village, "Kai") == 1


def test_a_claim_is_forgotten_after_a_while_or_a_look(village):
    _saw(village, "Lia", 2, 5.0)
    hear_plan(village, "Lia", "Woodlot", "Forest", "Kai", 1, t=5.0)
    hear_plan(village, "Lia", "Woodlot", "Forest", "Kai", 1, t=6.0)  # 再说一遍不算两次
    assert _thinks(village, "Lia") == 1
    _saw(village, "Lia", 2, 7.0)
    assert _thinks(village, "Lia") == 2


def _ask_for(village, who, other, kind):
    import asking
    from contract_types import goal_text, thing_goal

    goal = goal_text(thing_goal(who, kind))
    asking.set_topic(village, who, other, f"get me {kind}", now=1.0, ask=goal, kind=kind)
    return goal


def test_a_request_becomes_a_deal_without_a_model(village):
    import asking

    goal = _ask_for(village, "Lia", "Kai", "stone")
    dlg = _talk(village, "Lia", "Kai", _loop(1.0))
    assert _acts(dlg)[:2] == [("request", "Lia"), ("agree", "Kai")], dlg
    assert asking.deal_from_talk(village, "Lia", "Kai", "stone", since=1.0, goal=goal)


def test_a_busy_helper_says_no_and_why(village):
    import asking

    village.run_query("MATCH (p:Person {name: 'Kai'}) SET p.satiety = 1")
    goal = _ask_for(village, "Lia", "Kai", "stone")
    dlg = _talk(village, "Lia", "Kai", _loop(1.0))
    assert _acts(dlg)[:2] == [("request", "Lia"), ("refuse", "Kai")]
    assert not asking.deal_from_talk(village, "Lia", "Kai", "stone", since=1.0, goal=goal)


def test_a_question_gets_what_the_other_knows(village):
    import asking
    import leads

    asking.set_topic(village, "Kai", "Lia", leads.topic("vegetable"), now=1.0, about="vegetable")
    dlg = _talk(village, "Kai", "Lia", _loop(1.0))
    assert _acts(dlg)[:2] == [("ask", "Kai"), ("answer", "Lia")]
    assert dlg["lines"][1]["text"]


@pytest.mark.parametrize("text", ["Is there anything left at Woodlot?", "woodlot"])
def test_the_player_is_answered_from_tags_too(village, text):
    _saw(village, "Lia", 0, 5.0)
    dlg = _talk(village, "Traveler", "Lia", _loop(6.0), player_message=text)
    assert dlg["lines"][0] == {"speaker": "Traveler", "text": text}
    assert "saw · Woodlot · log 0" in dlg["lines"][1]["text"]
    dlg = _talk(village, "Traveler", "Lia", _loop(6.0), player_message="hm")
    assert _acts(dlg) == [("unclear", "Lia")]


# ---------- 大模型只换说法 ----------

LINES = [{"speaker": "Kai", "text": "I'm going to Woodlot for 1 log."}, {"speaker": "Lia", "text": "Hello, Kai."}]


@pytest.mark.parametrize("said, kept", [
    (["Off to Woodlot, 1 log will do.", "Kai! Good to see you."], [True, True]),
    (["Off to Quarry, 1 log will do.", "Kai! Good to see you."], [False, True]),   # 换了地方
    (["Off to Woodlot, 3 logs will do.", "Kai! Mira has bread."], [False, False]),  # 改了数目、多了人
    (["Off to Woodlot, 1 log."], [False, False]),                                   # 少一句
])
def test_a_rewording_that_changes_a_fact_is_thrown_away(village, monkeypatch, said, kept):
    import llm_router

    monkeypatch.setattr(llm_router, "invoke_primary", lambda *a, **k: json.dumps({"lines": said}))
    out = talk_tags.translate(village, LINES)
    assert [ln["text"] for ln in out] == [s if ok else ln["text"] for s, ok, ln in
                                          zip(said + [""] * 2, kept, LINES)]


def test_a_dead_model_leaves_the_plain_lines(village):
    assert talk_tags.translate(village, LINES) == LINES


# ---------- 规则模式不问小模型 ----------

def test_the_decision_model_can_be_switched_off(monkeypatch):
    import decision_model

    monkeypatch.setattr(decision_model, "endpoint", lambda: "http://x")
    monkeypatch.setenv("DECISION_MODEL", "1")
    import model_instances

    monkeypatch.setattr(model_instances, "get_dashscope_api_key", lambda: "k")
    assert decision_model.available()
    with decision_model.switched_off():
        assert not decision_model.available()
    assert decision_model.available()


# ---------- 引用图里的任何实体 ----------

@pytest.fixture
def star(world, monkeypatch):
    from director import build_from_blueprint, load_world
    import llm_router

    def refuse(*_a, **_k):
        raise AssertionError("a model was called")

    monkeypatch.setattr(llm_router, "invoke_primary", refuse)
    build_from_blueprint(world, load_world("lab_star_room"), clear=True)
    return world


def _ask_about(world, who, other, subject):
    import asking
    import leads

    asking.set_topic(world, who, other, leads.topic(subject), now=1.0, about=subject)
    return _talk(world, who, other, _loop(1.0))


def test_knowledge_is_passed_as_the_very_node(star):
    from knowledge import knows_fact

    dlg = _ask_about(star, "Nora", "Pell", "node:LampDoor")
    assert [m["about"] for m in dlg["tags"] if m["act"] == "tell"] == ["WinchInTheGraveyard"]
    assert dlg["lines"][1]["text"] == "way · OldWinch · Turn the winch · result: LampDoor unlocked · at: Graveyard"
    assert knows_fact(star, "Nora", "WinchInTheGraveyard")
    assert "Graveyard" in load_knowledge(star, "Nora").places  # 话里引用的地方也认得了
    dlg = _ask_about(star, "Milo", "Nora", "node:LampDoor")  # 原样转告
    assert dlg["lines"][1]["text"] == "way · OldWinch · Turn the winch · result: LampDoor unlocked · at: Graveyard"
    assert knows_fact(star, "Milo", "WinchInTheGraveyard")


def test_a_secret_is_kept_from_strangers_and_told_to_friends(star):
    from knowledge import knows_fact

    dlg = _ask_about(star, "Nora", "Osric", "node:TunnelGrate")
    assert ("withhold", "Osric") in _acts(dlg) and "Cave" not in dlg["lines"][1]["text"]
    assert not knows_fact(star, "Nora", "TunnelUnderTheEstate")
    star.run_query("MATCH (a:Person {name: 'Osric'}), (b:Person {name: 'Nora'}) MERGE (a)-[r:REGARD]->(b) "
                   "SET r.label = 'an old friend'")
    dlg = _ask_about(star, "Nora", "Osric", "node:TunnelGrate")
    assert "TunnelUnderTheEstate" in [m["about"] for m in dlg["tags"]]
    assert knows_fact(star, "Nora", "TunnelUnderTheEstate")


def _tell(world, by, to, name, now=9.0):
    got = talk_tags.refer(world, by, name)
    assert got, name
    m = {"act": "tell", "by": by, "to": to, **got}
    assert talk_tags.line_of(m, now)
    return talk_tags.hear(world, to, m, now=now)


def test_any_entity_can_be_told_of(star):
    import deals
    import leads
    from contract_types import thing_goal

    star.run_query("CREATE (:Faction {name: 'Ferrymen', description: 'They run the ferry.'})")
    star.run_query("MATCH (p:Person {name: 'Pell'}), (f:Faction {name: 'Ferrymen'}) CREATE (p)-[:MEMBER_OF]->(f)")
    deal, _ = deals.make(star, ["Pell", "Milo"], [deals.goal("Milo", "Pell", thing_goal("Pell", "bread"))], now=1.0)
    star.run_query("MATCH (a:Person {name: 'Pell'}), (b:Person {name: 'Osric'}) MERGE (a)-[s:LAST_SAW]->(b) "
                   "SET s.loc = 'HermitHut', s.t = 5.0")
    for name in ("Osric", "LampRoom", "OldWinch", "WinchInTheGraveyard", "Ferrymen"):
        assert _tell(star, "Pell", "Hanna", name), name
    assert leads.whereabouts(star, "Hanna", "Osric") == (True, "HermitHut")
    assert "LampRoom" in load_knowledge(star, "Hanna").places
    assert talk_tags.refer(star, "Hanna", "Ferrymen")  # 她也说得出了
    assert not _tell(star, "Pell", "Hanna", "Ferrymen")  # 说过的不算新
    assert talk_tags.refer(star, "Pell", deal["id"])["label"] == "Contract"
    assert talk_tags.refer(star, "Hanna", deal["id"]) is None  # 别人的约定她说不出


def test_nothing_that_is_not_in_the_world_can_be_told_of(star):
    assert talk_tags.refer(star, "Pell", "GoldenDragon") is None
    assert talk_tags.refer(star, "Nora", "WinchInTheGraveyard") is None  # 有，可她不知道


# ---------- 借东西 ----------

KEY = {"op": "has_item", "person": "Nora", "item": "BoneKey"}


def _buy_the_key(world, *, now=1.0):
    import asking
    from contract_types import goal_text

    world.run_query("MATCH (n:Person {name: 'Nora'})-[r:LOCATED_AT]->(), (:Person {name: 'Osric'})-[:LOCATED_AT]->(l) "
                    "DELETE r CREATE (n)-[:LOCATED_AT]->(l)")
    asking.set_topic(world, "Nora", "Osric", "buy the key", now=now, ask=goal_text([KEY]), kind="BoneKey")
    return _talk(world, "Nora", "Osric", _loop(now))


def _holder(world, item):
    return world.run_query("MATCH (p:Person)-[:HAS_ITEM]->(:Item {name: $i}) RETURN p.name AS p", i=item)[0]["p"]


def _cash(world, who):
    return world.run_query("MATCH (:Person {name: $p})-[:HAS_ITEM]->(i:Item {item_kind: 'cash'}) "
                           "RETURN coalesce(sum(coalesce(i.count, 1)), 0) AS n", p=who)[0]["n"]


def test_a_key_is_bought_for_what_it_is_worth_and_is_hers_for_good(star):
    import deals
    import todos

    star.run_query("MATCH (i:Item {name: 'BoneKey'}) SET i.value = 5")
    had = _cash(star, "Nora"), _cash(star, "Osric")
    dlg = _buy_the_key(star)
    assert _acts(dlg)[:2] == [("request", "Nora"), ("agree", "Osric")] and dlg["lines"][0]["text"] == "buy · BoneKey"
    assert _holder(star, "BoneKey") == "Nora" and deals._owner(star, "BoneKey") == "Nora"
    assert (_cash(star, "Nora"), _cash(star, "Osric")) == (had[0] - 5, had[1] + 5)
    assert not deals.open_deals(star) and not [t for t in todos.load(star, "Nora") if t.get("deal")]


def test_no_money_no_key(star):
    star.run_query("MATCH (i:Item {name: 'BoneKey'}) SET i.value = 500")
    dlg = _buy_the_key(star)
    assert _acts(dlg)[:2] == [("request", "Nora"), ("refuse", "Osric")]
    assert "can't pay the 500 cash" in dlg["lines"][1]["text"] and _holder(star, "BoneKey") == "Osric"


def test_money_buys_a_service_too(star):
    """请人办事也是买：钱先押着，办成了才付。"""
    import deals

    import asking
    from contract_types import goal_text

    star.run_query("MATCH (n:Person {name: 'Nora'})-[r:LOCATED_AT]->(), (:Person {name: 'Osric'})-[:LOCATED_AT]->(l) "
                   "DELETE r CREATE (n)-[:LOCATED_AT]->(l)")
    had = _cash(star, "Nora"), _cash(star, "Osric")
    opened = {"op": "prop_eq", "entity": "TunnelGrate", "label": "Item", "prop": "locked", "value": False}
    asking.set_topic(star, "Nora", "Osric", "open it", now=1.0, ask=goal_text([opened]), kind="TunnelGrate not locked")
    dlg = _talk(star, "Nora", "Osric", _loop(1.0))
    price = dlg["tags"][1]["price"]
    assert _acts(dlg)[:2] == [("request", "Nora"), ("agree", "Osric")] and price > 0
    assert (_cash(star, "Nora"), _cash(star, "Osric")) == (had[0] - price, had[1]) and len(deals.open_deals(star)) == 1
    star.run_query("MATCH (d:Item {name: 'TunnelGrate'}) SET d.locked = false")
    deals.check(star, "Osric", now=2.0)
    assert _cash(star, "Osric") == had[1] + price and not deals.open_deals(star)


def test_what_the_owner_needs_themselves_is_not_for_sale(star):
    import intents

    intents.park(star, "Osric", {"goal": "Go to location", "target_entity": "StarRoom", "reason": "x"},
                 missing="shut", now=1, gaps=[{"kind": "locked", "what": "TunnelGrate (Cave–Tunnel)"}])
    dlg = _buy_the_key(star)
    assert ("refuse", "Osric") in _acts(dlg) and _holder(star, "BoneKey") == "Osric"


# ---------- 规则模式不造句，直接摆标签 ----------

def test_rule_mode_lays_the_tags_out_and_voice_mode_gives_the_model_sentences(star):
    import asking
    import leads

    asking.set_topic(star, "Nora", "Hanna", "how to get past EstateGate", now=1.0, about=leads.node("EstateGate"))
    raw = talk_tags.dialogue(star, "Nora", "Hanna", "Inn", loop=_loop(1.0), raw=True)
    said = talk_tags.dialogue(star, "Nora", "Hanna", "Inn", loop=_loop(1.0))
    assert raw["tags"] == said["tags"]  # 内容一样，只是写法不同
    assert raw["lines"][0]["text"] == "ask · EstateGate · want: unlocked"
    assert raw["lines"][1]["text"] == "way · IronKey · Unlock · result: EstateGate unlocked · at: Mill"
    assert said["lines"][0]["text"] == "Do you know how to get past EstateGate?"


def test_the_tags_are_written_in_the_language_being_played(star, monkeypatch):
    import game_lang
    import talk_raw

    monkeypatch.setattr(game_lang, "_current", "zh")
    monkeypatch.setattr(game_lang, "_world_id", "lab_star_room")
    ask = {"act": "ask", "by": "Nora", "to": "Bram", "about": "star_lens", "topic": "x", "want": "", "for": "StarRoom"}
    text = talk_raw.text_of(ask, 0.0)
    assert text.startswith("问 · 星形镜片 · 想要: 在哪 · 为了: ") and "StarRoom" not in text
    seen = {"act": "tell", "by": "A", "to": "B", "about": "Bram", "label": "Person", "loc": "Smithy", "holder": "", "t": 0.0}
    assert talk_raw.text_of(seen, 25.0) == "见过 · 布拉姆 · 在: 铁匠铺 · 时间: 2 小时前"
    no = {"act": "refuse", "by": "A", "to": "B", "why": "Bram can't pay the 2 cash"}
    assert talk_raw.text_of(no, 0.0) == "拒绝 · 布拉姆付不起 2 块钱"
