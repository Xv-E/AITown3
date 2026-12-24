"""群体（content/base/rules/groups.pl、group_life.pl）和街头经济（content/streets/rules/street.pl）。

大部分直接喂图形状的事实给规则（不需要 Neo4j）；最后几个在真实世界里跑。
"""

from __future__ import annotations

import pytest

pytest.importorskip("pyswip")

from test_social_rules import answers, node, rel, person, regard  # noqa: E402


def group(name, **props):
    return node("Faction", name, **props)


def member(p, g, **props):
    return rel("MEMBER_OF", p, g, **props)


def at(p, loc):
    return rel("LOCATED_AT", p, loc)


def attitude(facts, me, other):
    got = answers(facts, "[S, R]", f"attitude('{me}', '{other}', S, R)")
    return got[0][0], got[0][1]


def effects(facts, event, now=100.0):
    return answers(facts, "E", f"after({event}, E)", now=now)


def notes(effs):
    return [e["text"] for e in effs if e["op"] == "note"]


def report(effs):
    out = {}
    for e in effs:
        if e["op"] == "report":
            out.update({k: v for k, v in e.items() if k != "op"})
    return out


# ---------------------------------------------------------------------
# 种类只是默认特性
# ---------------------------------------------------------------------

# ---------------------------------------------------------------------
# 亲疏
# ---------------------------------------------------------------------

def test_family_outweighs_rival_crews():
    # 只看结构：同一家人（family 的 bond 很重）压过两个对立的小帮
    facts = (person("Ash") + person("Bram") + group("Lau", kind="family") + group("Reds", kind="crew") + group("Blues", kind="crew")
             + member("Ash", "Lau") + member("Bram", "Lau") + regard("Ash", "Bram", 4)
             + member("Ash", "Reds") + member("Bram", "Blues")
             + rel("FACTION_REL", "Reds", "Blues", stance="rival"))
    score, reasons = attitude(facts, "Ash", "Bram")
    assert score > 1.5 and reasons[0] == "both of Lau (family)"
    assert "your Reds is rival with their Blues" in reasons


def test_belonging_is_inherited_up_the_tree():
    facts = (person("Ash") + group("Lau", kind="family") + group("Town", kind="town") + rel("PART_OF", "Lau", "Town")
             + member("Ash", "Lau"))
    assert answers(facts, "[G, L, V]", "member('Ash', G, L, V)") == [["Lau", 10.0, ""], ["Town", 5.0, "Lau"]]


# ---------------------------------------------------------------------
# 对人做的事只记在当事人的档案里
# ---------------------------------------------------------------------

# ---------------------------------------------------------------------
# 入会
# ---------------------------------------------------------------------

def _join(facts, who="Hero", g="Guild", via=""):
    return effects(facts, f"ask_to_join('{who}', '{g}', '{via}')")


def _hall(kind="guild", mira=0, bo=0, **gprops):
    """Mira 在大厅里；Bo 也是成员但不在。mira / bo：他们档案里对 Hero 的一笔往事（入会不看这个）。"""
    return (person("Hero", is_player=True) + person("Mira") + person("Bo")
            + (regard("Mira", "Hero", mira) if mira else []) + (regard("Bo", "Hero", bo) if bo else [])
            + group("Guild", kind=kind, **gprops)
            + member("Mira", "Guild", role="master") + member("Bo", "Guild")
            + at("Hero", "Hall") + at("Mira", "Hall") + at("Bo", "Docks"))


def test_a_sponsor_is_a_member_here_and_enemies_are_turned_away():
    got = _join(_hall())
    assert report(got)["outcome"] == "joined" and "Hero joined Guild (sponsored by Mira)" in notes(got)
    assert report(_join(_hall(), via="Bo"))["notes"] == ["Bo is not a member of Guild here"]
    enemy = _hall() + group("Blues") + member("Hero", "Blues") + rel("FACTION_REL", "Guild", "Blues", stance="hostile")
    assert report(_join(enemy))["notes"] == ["you belong to Blues, which Guild is hostile to"]


def test_a_trial_starts_a_quest_and_handing_it_over_admits():
    gang = _hall("gang", mira=3, bo=10, trial='{"item": "cash", "text": "Bring a red packet."}')
    got = _join(gang)
    assert report(got)["outcome"] == "trial_started" and report(got)["giver"] == "Mira"
    assert {(e["op"], e.get("rel")) for e in got} >= {("merge_node", None), ("link", "GIVES_QUEST"), ("link", "ACCEPTED_QUEST")}
    quest = (node("Quest", "TrialGuild", kind="trial", faction="Guild", helper="Hero", item="cash", state="active")
             + rel("GIVES_QUEST", "Mira", "TrialGuild") + node("Item", "Cash1", item_kind="cash"))
    done = effects(gang + quest, "give('Hero', 'Cash1', 'Mira', 'Hall')")
    assert any(e["op"] == "set_prop" and e.get("value") == "completed" for e in done)
    assert any(e["op"] == "link" and e["rel"] == "MEMBER_OF" and e["b"] == "Guild" for e in done)
    assert "your trial is already under way" in report(_join(gang + quest))["notes"]


# ---------------------------------------------------------------------
# 群体演化（每 6 个游戏小时；默认一天 300 模拟秒 → 一轮 75 秒）
# ---------------------------------------------------------------------

def phase(facts, name, prev=70.0, now=80.0):
    from prolog_engine import fact

    return answers(facts + [fact("g_tick", prev, now)], "E", f"tick({name}, E)", now=now)


def strengths(effs):
    return {(e["a"], e["b"]): e["value"] for e in effs if e["op"] == "set_rel_prop" and e["rel"] == "CONTROLS"}


def test_rivals_wear_each_other_down_and_control_changes_hands():
    facts = (person("Ash") + person("Bram") + group("Reds") + group("Blues") + node("Location", "Square")
             + member("Ash", "Reds") + member("Bram", "Blues") + at("Ash", "Square") + at("Bram", "Square")
             + rel("CONTROLS", "Reds", "Square", strength=5.0) + rel("CONTROLS", "Blues", "Square", strength=5.0)
             + rel("FACTION_REL", "Reds", "Blues", stance="hostile"))
    assert strengths(phase(facts, "territory")) == {("Reds", "Square"): 4.6, ("Blues", "Square"): 4.6}
    held = (group("Reds") + group("Blues") + node("Location", "Square", controlled_by="Blues")
            + rel("CONTROLS", "Reds", "Square", strength=4.0) + rel("CONTROLS", "Blues", "Square", strength=2.0))
    effs = phase(held, "control")
    assert any(e["op"] == "set_prop" and e["value"] == "Reds" for e in effs)
    assert {"op": "announce", "text": "Reds drove Blues out of Square.", "source": "factions"} in effs


def test_a_controlling_group_recruits_the_drifting_and_grows():
    facts = (person("Cole") + group("Reds", kind="gang") + at("Cole", "Square") + node("Location", "Square", controlled_by="Reds"))
    effs = phase(facts, "recruit")
    assert effs[0]["op"] == "link" and effs[0]["a"] == "Cole" and effs[0]["b"] == "Reds"
    taken = facts + group("Blues") + member("Cole", "Blues")
    assert phase(taken, "recruit") == [], "only people who belong nowhere yet"
    three = group("Reds", kind="gang", scale="small") + sum((person(p) + member(p, "Reds") for p in ("A", "B", "C")), [])
    assert any(e.get("value") == "medium" for e in phase(three, "rise"))


def test_factions_only_evolve_when_switched_on(monkeypatch):
    import rulebook

    asked = []
    monkeypatch.setattr(rulebook, "ask", lambda world, var, goal, **kw: asked.append(goal) or [])
    monkeypatch.setattr(rulebook, "apply_effects", lambda world, effects: {})
    everything = set(rulebook._phases(rulebook.rule_files()))
    assert rulebook.FACTION_PHASES <= everything, "a renamed phase would slip past the switch"

    def phases():
        asked.clear()
        rulebook._tick_once(None, 0.0, 500.0)
        return {p for p in everything if f"tick({rulebook.atom(p)}, E)" in asked}

    monkeypatch.delenv("AITOWN3_FACTIONS", raising=False)
    assert phases() == everything - rulebook.FACTION_PHASES
    assert "tick(E)" in asked, "healing and the rest still happen"
    monkeypatch.setenv("AITOWN3_FACTIONS", "1")
    assert phases() == everything


# ---------------------------------------------------------------------
# 真实世界
# ---------------------------------------------------------------------


# ---------------------------------------------------------------------
# 世界数据里的群体
# ---------------------------------------------------------------------


def test_normalize_drops_dangling_refs_and_keeps_any_kind():
    from director.blueprint import EventBlueprint

    bp = EventBlueprint.from_dict({
        "locations": [{"name": "Camp"}],
        "persons": [{"name": "Ash", "located_at": "Camp"}],
        "factions": [
            {"name": "Kin", "kind": "family", "parent": "Nowhere",
             "members": [{"name": "Ash", "loyalty": 99}, {"name": "Ghost"}],
             "relations": [{"with": "Nobody", "stance": "hostile"}, {"with": "Pack", "stance": "weird"}]},
            {"name": "Pack", "kind": "Wolf Pack"},
        ],
    })
    kin = next(f for f in bp.factions if f.name == "Kin")
    assert kin.scale == "small" and kin.parent is None
    assert [m["name"] for m in kin.members] == ["Ash"] and kin.members[0]["loyalty"] == 10
    assert kin.relations == [{"with": "Pack", "stance": "neutral", "reason": ""}]
    assert next(f for f in bp.factions if f.name == "Pack").kind == "wolf_pack", "kinds come from content, not a fixed list"
