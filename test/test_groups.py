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


def standing(facts, p, g):
    return answers(facts, "V", f"standing('{p}', '{g}', V)")[0]


def loyalty(facts, p, g):
    return answers(facts, "L", f"loyalty('{p}', '{g}', L)")[0]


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

def test_kinds_are_trait_bundles_and_own_traits_add_to_them():
    facts = group("Lau", kind="family") + group("Tigers", kind="gang", traits='[{"id": "militant", "why": "x"}]')
    assert answers(facts, "x", "has('Lau', closed), has('Lau', feud)") == ["x"]
    assert answers(facts, "M", "mult('Tigers', escalate, M)") == [1.25]
    assert answers(facts, "[P, T]", "entry('Tigers', P, T)") == [["sponsor", 4.0]], "no trial item: falls back to sponsor"
    assert answers(group("Odd", kind="whatever"), "[P, T]", "entry('Odd', P, T)") == [["sponsor", 4.0]]
    wolves = group("Wolves", kind="beast")
    assert answers(wolves, "x", "has('Wolves', attacks_on_sight), has('Wolves', roving)") == ["x"]


# ---------------------------------------------------------------------
# 亲疏
# ---------------------------------------------------------------------

def test_family_outweighs_rival_crews():
    # 对同一家人的好恶 4 → 在 Lau 的忠诚 6 + 4/2 = 8；Reds 里没别人，忠诚 6
    facts = (person("Ash") + person("Bram") + group("Lau", kind="family") + group("Reds", kind="crew") + group("Blues", kind="crew")
             + member("Ash", "Lau") + member("Bram", "Lau") + regard("Ash", "Bram", 4)
             + member("Ash", "Reds") + member("Bram", "Blues")
             + rel("FACTION_REL", "Reds", "Blues", stance="rival"))
    score, reasons = attitude(facts, "Ash", "Bram")
    assert score > 1.5 and reasons[0] == "both of Lau (family)"
    assert "your Reds is rival with their Blues" in reasons


def test_rival_gangs_lean_away_and_turf_makes_it_worse():
    facts = (person("Ash") + person("Bram") + group("Reds", kind="gang", scale="small") + group("Blues", kind="gang")
             + member("Ash", "Reds") + member("Bram", "Blues")
             + rel("FACTION_REL", "Blues", "Reds", stance="hostile"))
    score, _ = attitude(facts, "Ash", "Bram")
    assert score == -2.4, "hostile -4 × loyalty 6/10"
    turf = facts + at("Ash", "Square") + node("Location", "Square", controlled_by="Reds")
    score, reasons = attitude(turf, "Ash", "Bram")
    assert score == -3.4 and reasons[-1] == "they are on your Reds's ground"


def test_a_groups_view_of_someone_is_how_its_members_feel():
    facts = (person("Ash") + person("Bram") + person("Cole") + group("Reds", scale="small")
             + member("Ash", "Reds") + member("Cole", "Reds"))
    assert standing(facts, "Bram", "Reds") == 0.0, "nobody there knows Bram"
    one = facts + regard("Ash", "Bram", 6)
    assert standing(one, "Bram", "Reds") == 3.0, "one friend is not the whole group: 6 / (1 + 1)"
    both = one + regard("Cole", "Bram", 6)
    assert standing(both, "Bram", "Reds") == 4.0, "(6 + 6) / (2 + 1)"
    assert attitude(both, "Ash", "Bram")[1] == ["Reds thinks of them as welcome"]


def test_loyalty_is_how_you_feel_about_the_others():
    facts = (person("Ash") + person("Bram") + person("Cole") + group("Reds")
             + member("Ash", "Reds") + member("Bram", "Reds") + member("Cole", "Reds"))
    assert loyalty(facts, "Ash", "Reds") == 6.0, "no dealings with the others yet"
    mixed = facts + regard("Ash", "Bram", 4) + regard("Ash", "Cole", -8)
    assert loyalty(mixed, "Ash", "Reds") == 5.0, "6 + average(4, -8) / 2"


def test_belonging_is_inherited_up_the_tree():
    facts = (person("Ash") + group("Lau", kind="family") + group("Town", kind="town") + rel("PART_OF", "Lau", "Town")
             + member("Ash", "Lau"))
    assert answers(facts, "[G, L, V]", "member('Ash', G, L, V)") == [["Lau", 6.0, ""], ["Town", 3.0, "Lau"]]


def test_prompt_lines_name_groups_relations_and_the_rule_of_loyalty():
    facts = (person("Ash") + person("Bram") + group("Lau", kind="family", goal="Keep the stall")
             + member("Ash", "Lau") + member("Bram", "Lau") + regard("Ash", "Bram", 4))
    lines = answers(facts, "T", "context('Ash', 'Bram', T)")
    assert lines[0] == "Your factions:"
    assert lines[1] == "- Lau (family, medium; member, loyalty 8/10) — goal: Keep the stall"
    assert "You and Bram are both of Lau." in lines
    assert lines[-1].startswith("Faction loyalty shapes this talk")
    situation = answers(facts + at("Ash", "Yard") + at("Bram", "Yard"), "T", "context('Ash', T)")
    assert situation[0].startswith("Your factions (their goals are yours too")
    assert any(t.startswith("Bram: you lean friendly — both of Lau") for t in situation)
    assert answers(person("Ash") + person("Bram"), "T", "context('Ash', 'Bram', T)") == [], "no groups, nothing to say"


# ---------------------------------------------------------------------
# 对人做的事只记在当事人的档案里，群体的看法跟着变
# ---------------------------------------------------------------------

def _rivals():
    return (person("Ash") + person("Bram") + group("Reds", scale="small") + group("Blues", scale="small")
            + member("Bram", "Blues") + rel("FACTION_REL", "Reds", "Blues", stance="hostile"))


def test_deeds_write_no_standing_the_victims_dossier_carries_it():
    effs = effects(_rivals(), "attack('Ash', 'Bram', 'Square')")
    assert not [e for e in effs if e.get("rel") == "STANDING"]
    assert any(e["op"] == "interact" and e["a"] == "Bram" and e["b"] == "Ash" for e in effs)
    hated = _rivals() + regard("Bram", "Ash", -8)
    assert standing(hated, "Ash", "Blues") == -4.0


def test_recruits_are_promoted_once_the_group_likes_them():
    recruit = (_rivals() + person("Cole") + member("Cole", "Blues") + member("Ash", "Blues", role="recruit")
               + regard("Bram", "Ash", 8) + regard("Cole", "Ash", 8))
    effs = phase(recruit, "promote")
    assert any(e["op"] == "set_rel_prop" and e["prop"] == "role" and e["value"] == "member" for e in effs)
    assert "Ash is now a full member of Blues" in notes(effs)
    cold = _rivals() + member("Ash", "Blues", role="recruit") + regard("Bram", "Ash", 2)
    assert phase(cold, "promote") == []


# ---------------------------------------------------------------------
# 入会
# ---------------------------------------------------------------------

def _join(facts, who="Hero", g="Guild", via=""):
    return effects(facts, f"ask_to_join('{who}', '{g}', '{via}')")


def _hall(kind="guild", mira=0, bo=0, **gprops):
    """Mira 在大厅里；Bo 也是成员但不在。mira / bo：他们对 Hero 的好恶（群体对 Hero 的看法由此而来）。"""
    return (person("Hero", is_player=True) + person("Mira") + person("Bo")
            + (regard("Mira", "Hero", mira) if mira else []) + (regard("Bo", "Hero", bo) if bo else [])
            + group("Guild", kind=kind, **gprops)
            + member("Mira", "Guild", role="master") + member("Bo", "Guild")
            + at("Hero", "Hall") + at("Mira", "Hall") + at("Bo", "Docks"))


def test_an_open_group_needs_standing_and_a_member_here():
    town = _hall("town")
    assert report(_join(town))["notes"] == ["standing +0.0 is below the +1.0 they require"]
    ok = _join(_hall("town", mira=3))
    assert report(ok)["outcome"] == "joined", "Mira likes Hero: 3 / (1 + 1) = 1.5"
    link = next(e for e in ok if e["op"] == "link" and e["rel"] == "MEMBER_OF")
    assert link["props"] == {"role": "recruit", "sponsor": ""}
    away = [f for f in _hall("town", bo=4) if f != at("Mira", "Hall")[0]]
    assert report(_join(away))["notes"] == ["no member of Guild is here to ask"]


def test_a_family_is_closed():
    assert "Guild is a family; outsiders cannot simply join" in report(_join(_hall("family")))["notes"]


def test_a_sponsor_must_like_you_and_rivals_raise_the_bar():
    hall = _hall(mira=1, bo=10, join_standing=3.0)  # 群体的看法 (10 + 1) / 3 够了，在场的 Mira 却不怎么喜欢他
    assert report(_join(hall))["notes"] == ["nobody here is willing to vouch for you"]
    liked = _hall(mira=3, bo=10)
    got = _join(liked)
    assert report(got)["outcome"] == "joined" and "Hero joined Guild as a recruit (sponsored by Mira)" in notes(got)
    rival = liked + group("Blues") + member("Hero", "Blues") + rel("FACTION_REL", "Guild", "Blues", stance="rival")
    assert report(_join(rival))["check"]["threshold"] == 6.0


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


def test_those_who_stay_remember_who_walked_out():
    town = _hall("town", mira=3)
    left = effects(town + member("Hero", "Guild"), "leave_group('Hero', 'Guild')")
    assert report(left)["ok"] is True
    assert sorted((e["a"], e["kind"]) for e in left if e["op"] == "interact") == [("Bo", "left_us"), ("Mira", "left_us")]
    assert report(effects(town, "leave_group('Hero', 'Guild')"))["ok"] is False


# ---------------------------------------------------------------------
# 群体演化（每 6 个游戏小时；默认一天 300 模拟秒 → 一轮 75 秒）
# ---------------------------------------------------------------------

def phase(facts, name, prev=70.0, now=80.0):
    from prolog_engine import fact

    return answers(facts + [fact("g_tick", prev, now)], "E", f"tick({name}, E)", now=now)


def strengths(effs):
    return {(e["a"], e["b"]): e["value"] for e in effs if e["op"] == "set_rel_prop" and e["rel"] == "CONTROLS"}


def test_presence_strengthens_ground_and_absence_lets_it_slip():
    facts = (person("Ash") + group("Reds", kind="gang") + member("Ash", "Reds") + at("Ash", "Square")
             + node("Location", "Square") + node("Location", "Market") + rel("CONTROLS", "Reds", "Market", strength=2.0))
    # 在场力量 = 忠诚 6 / 10；× claim_rate 0.6
    assert strengths(phase(facts, "territory")) == {("Reds", "Square"): 0.36, ("Reds", "Market"): 1.7}
    assert phase(facts, "territory", 80.0, 90.0) == [], "only once every six game hours"
    fast = [f for f in facts if "g_node('Faction'" not in f] + group("Reds", kind="gang", traits='["expansionist"]')
    assert strengths(phase(fast, "territory"))[("Reds", "Square")] == 0.54
    flat = facts + node("Location", "Flat", tags="home", parent="Square")
    moved = [f for f in flat if f != at("Ash", "Square")[0]] + at("Ash", "Flat")
    assert ("Reds", "Flat") not in strengths(phase(moved, "territory")), "a flat someone sleeps in is not turf"


def test_rivals_wear_each_other_down_and_control_changes_hands():
    facts = (person("Ash") + person("Bram") + group("Reds") + group("Blues") + node("Location", "Square")
             + member("Ash", "Reds") + member("Bram", "Blues") + at("Ash", "Square") + at("Bram", "Square")
             + rel("CONTROLS", "Reds", "Square", strength=5.0) + rel("CONTROLS", "Blues", "Square", strength=5.0)
             + rel("FACTION_REL", "Reds", "Blues", stance="hostile"))
    assert strengths(phase(facts, "territory")) == {("Reds", "Square"): 4.76, ("Blues", "Square"): 4.76}
    held = (group("Reds") + group("Blues") + node("Location", "Square", controlled_by="Blues")
            + rel("CONTROLS", "Reds", "Square", strength=4.0) + rel("CONTROLS", "Blues", "Square", strength=2.0))
    effs = phase(held, "control")
    assert any(e["op"] == "set_prop" and e["value"] == "Reds" for e in effs)
    assert {"op": "announce", "text": "Reds drove Blues out of Square.", "source": "factions"} in effs


def test_shared_ground_turns_rivals_hostile_unless_they_are_kin():
    base = (group("Reds") + group("Blues") + rel("CONTROLS", "Reds", "Square", strength=3.0)
            + rel("CONTROLS", "Blues", "Square", strength=3.0))
    rivals = base + rel("FACTION_REL", "Reds", "Blues", stance="rival", tension=5.0)
    effs = phase(rivals, "tension")
    assert any(e["op"] == "link" and e["props"]["stance"] == "hostile" for e in effs)
    calm = [f for f in rivals if "g_node('Faction', 'Reds')" not in f] + group("Reds", traits='["pacifist"]')
    assert [e["value"] for e in phase(calm, "tension")] == [5.75], "pacifists escalate slower"
    nested = rivals + rel("PART_OF", "Reds", "Blues")
    assert phase(nested, "tension") == [], "a family inside its town never builds tension"


def test_the_disloyal_splinter_and_friends_from_both_sides_band_together():
    # 忠诚从对同伙的好恶来：Ash 讨厌 Cole（忠诚 2），Bram 也不太喜欢（4）
    facts = (person("Ash") + person("Bram") + person("Cole") + group("Reds", kind="gang")
             + member("Ash", "Reds") + member("Bram", "Reds") + member("Cole", "Reds")
             + regard("Ash", "Cole", -8) + regard("Bram", "Cole", -4) + at("Ash", "Square"))
    ext = [e for e in phase(facts, "emerge") if e["op"] == "extend"]
    assert ext and ext[0]["ctx"]["type"] == "splinter" and ext[0]["ctx"]["founders"] == ["Ash", "Bram"]
    cooled = facts + node("WorldMeta", "WorldMeta", group_last_emerge_at=10.0)
    assert phase(cooled, "emerge") == [], "a new group only every few rounds"
    pact = (person("Ash") + person("Bram") + person("Dan") + person("Eve") + group("Reds") + group("Blues")
            + member("Ash", "Reds") + member("Dan", "Reds") + member("Bram", "Blues") + member("Eve", "Blues")
            + regard("Ash", "Dan", -4) + regard("Bram", "Eve", -4)
            + at("Ash", "Square") + at("Bram", "Square") + regard("Bram", "Ash", 4) + regard("Ash", "Bram", 4))
    ctx = [e for e in phase(pact, "emerge") if e["op"] == "extend"][0]["ctx"]
    assert ctx["type"] == "coalition" and ctx["from"] == ["Blues", "Reds"]


def test_the_rule_written_story_ties_traits_to_what_happened():
    got = answers(group("Reds"), "S", "story(_{type: splinter, parent: 'Reds', parent_kind: gang, founders: ['Ash', 'Bram'], "
                                      "location: 'Square'}, S)")[0]
    assert got["name"] == "FreeReds" and got["kind"] == "gang"
    assert got["traits"][0] == {"id": "vengeful", "why": "born from Ash's grudge against Reds"}


def test_a_controlling_group_recruits_the_drifting_and_grows():
    facts = (person("Cole") + group("Reds", kind="gang") + at("Cole", "Square") + node("Location", "Square", controlled_by="Reds"))
    effs = phase(facts, "recruit")
    assert effs[0]["op"] == "link" and effs[0]["a"] == "Cole" and effs[0]["b"] == "Reds"
    three = group("Reds", kind="gang", scale="small") + sum((person(p) + member(p, "Reds") for p in ("A", "B", "C")), [])
    assert any(e.get("value") == "medium" for e in phase(three, "rise"))


# ---------------------------------------------------------------------
# 真实世界
# ---------------------------------------------------------------------


def _money(world):
    return world.run_query("MATCH (c:Item {item_kind: 'cash'}) RETURN count(c) AS n")[0]["n"]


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
