"""内容包规则（content/base/rules/social.pl）经引擎核心（agent/rules_core.pl）运行。

前半部分直接喂图形状的事实（g_node / g_prop / g_rel，不需要 Neo4j）；
后半部分在真实世界里：推演 == 真做之后；以及「只加一个 .pl 文件就能加规则」。
"""

from __future__ import annotations

import pytest

pytest.importorskip("pyswip")


def node(label, name, **props):
    from prolog_engine import atom, fact

    return [fact("g_node", label, name)] + [f"g_prop({atom(name)}, {atom(k)}, {atom(v)})" for k, v in props.items()]


def rel(t, a, b, **props):
    from prolog_engine import atom

    pairs = ", ".join(f"{atom(k)}-{atom(v)}" for k, v in props.items())
    return [f"g_rel({atom(t)}, {atom(a)}, {atom(b)}, [{pairs}])"]


def regard(a, b, value):
    """a 对 b 的好恶正好是 value：关系档案里一笔不会淡的往事（history，喜爱 ×1）。"""
    return rel("REGARD", a, b, h__history__with=value, t__history__with=0.0)


def person(name, **props):
    return node("Person", name, hp=props.pop("hp", 50), **props)


def answers(facts, template, goal, now=100.0):
    import json

    from prolog_engine import fact, solve
    from rulebook import rule_files

    rows = solve(rule_files(), list(facts) + [fact("g_now", now)], f"answers_json({template}, ({goal}), J)")
    return json.loads(rows[0]["J"])


def why(facts, a, b):
    got = answers(facts, "L", f"hostility('{a}', '{b}', W), label(W, L)")
    return got[0] if got else ""


def test_reasons_come_in_priority_order():
    hit = person("Ash", attacked_by="Bram", attacked_at=95.0, fighting="Bram", fighting_at=95.0) + person("Bram")
    assert why(hit, "Ash", "Bram") == "attacked me", "being attacked outranks fighting"
    stale = person("Ash", attacked_by="Bram", attacked_at=10.0) + person("Bram")
    assert why(stale, "Ash", "Bram") == "", "an old attack is forgotten"
    assert why(hit, "Bram", "Ash") == "", "hostility is one-way"


def test_a_grudge_in_the_dossier_is_not_a_reason_to_fight():
    """没有好感分：档案里记着多少仇都不会自己变成敌对；要不要动手是 NPC 自己看档案决定。"""
    grudge = person("Ash") + person("Bram") + rel("REGARD", "Ash", "Bram", h__theft__to_me=5, t__theft__to_me=0.0,
                                                    label="a sworn enemy")
    assert why(grudge, "Ash", "Bram") == ""


def test_monsters_fight_everyone_and_the_dead_fight_nobody():
    pack = node("Faction", "Wolves", kind="monster") + rel("MEMBER_OF", "Wolf", "Wolves")
    facts = person("Wolf") + person("Sage") + pack
    assert why(facts, "Wolf", "Sage") == "faction" and why(facts, "Sage", "Wolf") == "faction"
    assert why(facts + person("Cub") + rel("MEMBER_OF", "Cub", "Wolves"), "Wolf", "Cub") == "", "not their own"
    assert why(person("Wolf", dead=True) + person("Sage") + pack, "Sage", "Wolf") == ""


def test_feuding_groups_at_war():
    facts = (person("Ash") + person("Bram") + node("Faction", "Lau", kind="family") + node("Faction", "Chan", kind="guild")
             + rel("MEMBER_OF", "Ash", "Lau") + rel("MEMBER_OF", "Bram", "Chan") + rel("FACTION_REL", "Chan", "Lau", stance="hostile"))
    assert why(facts, "Ash", "Bram") == "war", "a family takes enmity personally"
    assert why(facts, "Bram", "Ash") == "", "a guild does not"


def test_theft_needs_a_living_owner():
    facts = person("Sage") + person("Ash") + rel("OWNS", "Sage", "Knife")
    goal = "theft('Ash', 'Knife', O)"
    assert answers(facts, "O", goal) == ["Sage"]
    assert answers(facts + regard("Sage", "Ash", 6), "O", goal) == ["Sage"], "an old friend's things are still theirs"
    assert answers(person("Sage", dead=True) + person("Ash") + rel("OWNS", "Sage", "Knife"), "O", goal) == []
    assert answers(facts, "O", "theft('Sage', 'Knife', O)") == [], "your own things"


def test_taking_what_the_owner_entrusted_to_you_is_not_theft():
    # 约定里主人借给 / 准他拿（deals.py 写的 (:Item)-[:ENTRUSTED]->(:Person)）
    facts = person("Sage") + person("Ash") + person("Bram") + rel("OWNS", "Sage", "Knife")
    lent = facts + rel("ENTRUSTED", "Knife", "Ash", deal="d1")
    assert answers(lent, "O", "theft('Ash', 'Knife', O)") == []
    assert answers(lent, "O", "theft('Bram', 'Knife', O)") == ["Sage"], "only the one it was entrusted to"
    assert answers(lent, "T", "forecast(take('Ash', 'Knife', 'Grove'), T)")[0] == "you may take it (not stealing)"


def test_handing_over_a_lent_thing_keeps_it_the_owners():
    facts = person("Sage") + person("Ash") + rel("OWNS", "Sage", "Letter")
    goal = "after(give('Sage', 'Letter', 'Ash', 'Grove'), E)"
    gift = [(e["op"], e.get("rel") or e.get("kind")) for e in answers(facts, "E", goal)]
    assert gift == [("unlink", "OWNS"), ("link", "OWNS"), ("interact", "gift"), ("interact", "gift")], \
        "a plain gift changes hands"
    assert answers(facts + rel("ENTRUSTED", "Letter", "Ash", deal="d1"), "E", goal) == [], \
        "a loan stays the owner's and is not a gift"


def test_forecast_names_who_would_turn_hostile_and_leaves_no_trace():
    from prolog_engine import fact

    facts = (person("Ash") + person("Sage") + person("Rowan", guard=True) + person("Hero", is_player=True)
             + rel("OWNS", "Sage", "Knife")
             + [fact("g_sees", w, "Ash") for w in ("Rowan", "Sage", "Hero")])
    lines = answers(facts, "T", "forecast(take('Ash', 'Knife', 'Grove'), T)")
    assert lines[0] == "taking it is stealing"
    # 守卫看见了就当罪犯；失主只记一笔（怎么看由他自己定，不推演）；玩家的感受也不替他推演
    assert any(t.startswith("then Rowan would turn hostile (Rowan is a guard and saw Ash commit theft") for t in lines)
    assert not any("Sage would" in t or "Hero" in t for t in lines)
    assert answers(facts, "x", "\\+ hyp(_)") == ["x"], "the assumptions are gone afterwards"


def test_after_a_theft_the_effects_are_plain_graph_ops():
    from prolog_engine import fact

    facts = person("Ash") + person("Sage") + rel("OWNS", "Sage", "Knife") + [fact("g_sees", "Sage", "Ash")]
    effects = answers(facts, "E", "after(take('Ash', 'Knife', 'Grove'), E)")
    ops = sorted(e["op"] for e in effects)
    assert ops == ["add_prop", "interact", "link", "note", "report"]
    link = next(e for e in effects if e["op"] == "link")
    assert link["rel"] == "WITNESSED" and link["props"] == {"crime": "theft", "victim": "Sage", "item": "Knife", "at": 100.0}


# ---------------------------------------------------------------------
# 真实世界
# ---------------------------------------------------------------------


def _forecast(world, me, item, loc):
    from rulebook import ask

    return ask(world, "T", f"forecast(take('{me}', '{item}', '{loc}'), T)")


# ---------------------------------------------------------------------
# 东西易手、送礼、买卖、打人之后（content/base/rules/ownership.pl、combat.pl）
# ---------------------------------------------------------------------

def _effects(facts, event):
    return answers(facts, "E", f"after({event}, E)")


def _feels(effects):
    """记进关系档案的：(谁记, 关于谁, 哪种来往, 角色)。"""
    return sorted((e["a"], e["b"], e["kind"], e["role"]) for e in effects if e["op"] == "interact")


def test_what_you_hold_and_nobody_owns_becomes_yours():
    facts = person("Ash") + rel("HAS_ITEM", "Ash", "Axe") + rel("HAS_ITEM", "Ash", "Knife") + rel("OWNS", "Sage", "Knife")
    owns = [e for e in _effects(facts, "wait('Ash')") if e["op"] == "link"]
    assert [(e["a"], e["b"], e["rel"]) for e in owns] == [("Ash", "Axe", "OWNS")]


def test_gifts_hand_over_what_is_yours_and_warm_the_receiver():
    facts = person("Ash") + person("Sage") + rel("OWNS", "Ash", "Pie")
    eff = _effects(facts, "give('Ash', 'Pie', 'Sage', 'Camp')")
    assert [(e["op"], e["a"]) for e in eff if e["op"] in ("link", "unlink")] == [("unlink", "Ash"), ("link", "Sage")]
    assert _feels(eff) == [("Ash", "Sage", "gift", "by_me"), ("Sage", "Ash", "gift", "to_me")]
    # 偷来的东西转手还是原主的；还给失主是 returned，不算礼物
    back = _effects(person("Ash") + person("Sage") + rel("OWNS", "Sage", "Pie"), "give('Ash', 'Pie', 'Sage', 'Camp')")
    assert not [e for e in back if e["op"] in ("link", "unlink")]
    assert _feels(back) == [("Sage", "Ash", "returned", "to_me")]


def test_a_players_gift_is_a_gift_like_anyone_elses():
    facts = person("Hero", is_player=True) + person("Sage")
    eff = _effects(facts, "give('Hero', 'Pie', 'Sage', 'Camp')")
    assert ("Sage", "Hero", "gift", "to_me") in _feels(eff)  # 玩家自己那笔（by_me）引擎不记


def test_a_deal_moves_the_thing_and_both_sides_like_it():
    facts = person("Ash") + person("Reed") + rel("OWNS", "Reed", "Axe")
    eff = _effects(facts, "buy('Ash', 'Axe', 'Reed', 'Market')")
    assert [(e["op"], e["a"], e["b"]) for e in eff if e["op"] in ("link", "unlink")] == [
        ("unlink", "Reed", "Axe"), ("link", "Ash", "Axe")]
    assert _feels(eff) == [("Ash", "Reed", "trade", "with"), ("Reed", "Ash", "trade", "with")]


def test_an_unprovoked_attack_is_seen_and_remembered():
    from prolog_engine import fact

    facts = (person("Ash") + person("Bram", hp=30) + person("Cole") + person("Dana")
             + regard("Bram", "Cole", 6) + regard("Cole", "Bram", 6) + [fact("g_sees", "Dana", "Ash")])
    eff = _effects(facts, "attack('Ash', 'Bram', 'Camp')")
    # 只记挨打的人和看见的人；没看见的朋友不记（他听说了自己会怎么想，是对话里的事）
    assert _feels(eff) == [("Bram", "Ash", "assault", "to_me"), ("Dana", "Ash", "assault", "seen")]
    assert sorted(e["a"] for e in eff if e["op"] == "link") == ["Bram", "Dana"]
    report = next(e for e in eff if e["op"] == "report")
    assert report == {"op": "report", "crime": True, "witnesses": ["Dana"]}
    assert [e["text"] for e in eff if e["op"] == "note"] == [
        "Bram has 30 HP left", "an unprovoked attack: witnesses will remember"]
    # 被惹了才还手：不算犯罪
    provoked = person("Ash", strike_provoked="attacked me") + person("Bram", hp=30)
    eff = _effects(provoked, "attack('Ash', 'Bram', 'Camp')")
    assert next(e for e in eff if e["op"] == "report")["crime"] is False
    assert not [e for e in eff if e["op"] == "link"]


# ---------------------------------------------------------------------
# 时间过去（content/base/rules/time.pl）
# ---------------------------------------------------------------------

def _tick(facts, prev, now):
    from prolog_engine import fact

    return answers(facts + [fact("g_tick", prev, now)], "E", "tick(E)", now=now)


def test_time_does_not_write_the_dossier_it_fades_when_read():
    facts = person("Ash") + person("Bram") + rel("REGARD", "Ash", "Bram", h__gift__to_me=2, t__gift__to_me=0.0)
    assert not [e for e in _tick(facts, 20.0, 26.0) if e["op"] == "add_rel_prop"]
    assert answers(facts, "V", "on_mind('Ash', 'Bram', V)", now=0.0) == [2]
    assert answers(facts, "V", "on_mind('Ash', 'Bram', V)", now=8 * 300.0) == [1.0], "gifts fade by half in 8 days"


def test_people_heal_unless_they_were_just_hit():
    facts = (person("Ash", hp=40, max_hp=100) + person("Bram", hp=40, attacked_at=24.0)
             + person("Cole", hp=100, max_hp=100))
    heal = [(e["entity"], e["delta"], e["max"]) for e in _tick(facts, 20.0, 26.0) if e["op"] == "add_prop"]
    assert heal == [("Ash", 8, 100)]


# ---------------------------------------------------------------------
# 结伙（content/base/rules/group_life.pl）
# ---------------------------------------------------------------------

def _phase(facts, phase, prev=20.0, now=26.0):
    from prolog_engine import fact

    return answers(facts + [fact("g_tick", prev, now)], "E", f"tick({phase}, E)", now=now)


def _ops(effects):
    return [(e["op"], e.get("a") or e.get("entity") or e.get("name"), e.get("b"),
             e.get("value") if "value" in e else (e.get("props") or {}).get("stance")) for e in effects]


def band(name):
    return node("Faction", name, kind="band")


def test_liking_each_other_no_longer_forms_or_breaks_bands():
    """没有好感分：互相喜欢不会自动结伙，不喜欢同伴也不会退伙，两伙的立场也不跟着成员的好恶走。"""
    from rulebook import pure

    phases = {str(p) for p in pure("P", "tick_phase(_, P)")}
    assert not phases & {"bonds", "leave", "mood", "promote"}
    facts = (person("Ash") + person("Bram") + band("Reds") + rel("MEMBER_OF", "Ash", "Reds")
             + rel("MEMBER_OF", "Bram", "Reds") + regard("Ash", "Bram", -7) + regard("Bram", "Ash", -7))
    assert _phase(facts, "dissolve") == [], "two members who fell out are still a band"


def test_a_band_without_members_dissolves_quietly():
    lonely = person("Ash") + band("Reds") + rel("MEMBER_OF", "Ash", "Reds")
    assert _ops(_phase(lonely, "dissolve"))[:2] == [("set_prop", "Reds", None, "dissolved"), ("set_prop", "Reds", None, 26.0)]
    assert all(e["op"] == "set_prop" for e in _phase(lonely, "dissolve")), "bands are informal: no chronicle"
    gang = person("Ash") + node("Faction", "Axemen", kind="gang") + rel("MEMBER_OF", "Ash", "Axemen")
    assert _phase(gang, "dissolve") == [], "a one-man gang is still a gang"


def test_hostile_bands_feud():
    at_war = (person("Ash") + person("Bram") + band("Reds") + band("Blues") + rel("MEMBER_OF", "Ash", "Reds")
              + rel("MEMBER_OF", "Bram", "Blues") + rel("FACTION_REL", "Reds", "Blues", value=-7, stance="hostile"))
    assert answers(at_war, "x", "at_war('Ash', 'Bram')") == ["x"]
    assert answers(at_war, "x", "at_war('Ash', 'Ash')") == []
    assert why(at_war, "Ash", "Bram") == "war", "bands feud: members of a hostile band are enemies"


# ---------------------------------------------------------------------
# NPC 看到敌人时（content/base/rules/react.pl）
# ---------------------------------------------------------------------

def _react(facts, me, **extra):
    from prolog_engine import fact

    more = [fact("busy_since", me, extra["busy_since"])] if "busy_since" in extra else []
    got = answers(facts + more, "C", f"once(react('{me}', C))")
    return got[0] if got else None


def _arena(**ash):
    from prolog_engine import fact

    return (person("Ash", **ash) + person("Bram", hp=50)
            + rel("LOCATED_AT", "Ash", "Camp") + rel("LOCATED_AT", "Bram", "Camp")
            + rel("ADJACENT_TO", "Camp", "Woods") + [fact("g_sees", "Bram", "Ash")])


def test_hit_back_when_attacked():
    c = _react(_arena(hp=50, attacked_by="Bram", attacked_at=99.0), "Ash")
    assert c["goal"] == "Defeat enemy" and c["target"] == "Bram" and c["why"] == "attacked me"
    assert c["plan"] == [["attack", ["Ash", "Bram", "Camp"]]] and c["text"] == "Fights Bram (attacked me)"


def test_a_mere_feud_only_fights_when_clearly_stronger():
    feud = (node("Faction", "Lau", kind="family") + node("Faction", "Chan", kind="guild")
            + rel("MEMBER_OF", "Ash", "Lau") + rel("MEMBER_OF", "Bram", "Chan") + rel("FACTION_REL", "Chan", "Lau", stance="hostile"))
    assert _react(_arena(hp=50) + feud, "Ash") is None, "as strong as Bram: keeps away"
    assert _react(_arena(hp=50, power_level=5) + feud, "Ash")["goal"] == "Defeat enemy"


def test_run_when_losing_and_hurt():
    c = _react(_arena(hp=10, max_hp=100, attacked_by="Bram", attacked_at=99.0), "Ash")
    assert c["goal"] == "Flee" and c["target"] == "Woods" and c["plan"] == [["travel", ["Ash", "Camp", "Woods"]]]


def test_busy_people_only_drop_things_when_hit_after_starting():
    facts = _arena(hp=50, attacked_by="Bram", attacked_at=99.0)
    assert _react(facts, "Ash", busy_since=99.5) is None
    assert _react(facts, "Ash", busy_since=98.0)["goal"] == "Defeat enemy"
