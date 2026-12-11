"""homestead 包：需求（饿、困）和床（rules/needs.pl），居民的职业和爱好（rules/jobs.pl）。

一天 300 模拟秒、sim_time = 0 是早上 6 点：T = 25 是 8 点，T = 137.5 是 17 点，T = 200 是 22 点。
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pyswip")

from test_social_rules import answers, node, rel, person  # noqa: E402


def at(p, loc):
    return rel("LOCATED_AT", p, loc)


def phase(facts, name, prev, now):
    from prolog_engine import fact

    return answers(facts + [fact("g_tick", prev, now)], "E", f"tick({name}, E)", now=now)


def ops(effs, entity=None):
    return [(e["op"], e.get("prop") or e.get("state") or "", e.get("delta", e.get("value")))
            for e in effs if entity is None or e.get("entity") == entity]


def wants(facts, who, now):
    got = answers(facts, "G", f"want('{who}', G)", now=now)
    return sorted(got, key=lambda g: -g["priority"])


def home(**wren):
    """Hollowbrook 的缩小版：院子（储物处），屋里一张 Wren 的床，地里一块地。"""
    w = dict(hunger=20, fatigue=10, work="farmer", hobby="gardening", skills='{"farming": 3}')
    w.update(wren)
    return (person("Keeper", is_player=True) + person("Wren", **w)
            + node("Faction", "Hollowbrook", kind="homestead") + rel("MEMBER_OF", "Keeper", "Hollowbrook", role="keeper")
            + rel("MEMBER_OF", "Wren", "Hollowbrook")
            + node("Location", "Yard", controlled_by="Hollowbrook") + node("Location", "Fields", controlled_by="Hollowbrook")
            + node("Location", "House", indoor=True, parent="Yard")
            + node("Item", "Stockpile", item_kind="stockpile") + at("Stockpile", "Yard")
            + node("Item", "Plot1", item_kind="plot") + at("Plot1", "Fields")
            + node("Item", "WrenBed", item_kind="bed", owner="Wren", quality=3) + at("WrenBed", "House")
            + at("Wren", "Fields"))


# ---------------------------------------------------------------------
# 需求
# ---------------------------------------------------------------------

# 天气按日子定（seasons.pl：term_hash(weather(D))）。第 0 天是暴风雨：户外更累、户外的活停下。
# 只看需求的测试放在第 1 天（晴天，T = 300 是第 1 天早上 6 点）。
FAIR_DAY = 300.0


def test_only_people_who_track_needs_get_hungry_and_tired():
    facts = home() + person("Stranger") + at("Stranger", "Yard")
    effs = phase(facts, "needs", FAIR_DAY + 20.0, FAIR_DAY + 30.0)
    assert ops(effs, "Wren") == [("add_prop", "hunger", 3), ("add_prop", "fatigue", 5)]
    assert ops(effs, "Stranger") == [] and wants(facts, "Stranger", 30.0) == []


def test_a_proper_bed_rests_faster_and_the_rested_wake_with_the_sun():
    in_bed = [f for f in home(state="asleep", fatigue=40) if f != at("Wren", "Fields")[0]] + at("Wren", "House")
    assert ops(phase(in_bed, "needs", 195.0, 205.0), "Wren") == [("add_prop", "hunger", 1), ("add_prop", "fatigue", -17)], \
        "6 + 3 × quality 3 + 2 for the roof"
    on_ground = home(state="asleep", fatigue=40)
    assert ("add_prop", "fatigue", -4) in ops(phase(on_ground, "needs", 195.0, 205.0), "Wren"), "away from your bed you sleep badly"
    rested = [f for f in home(state="asleep", fatigue=12) if f != at("Wren", "Fields")[0]] + at("Wren", "House")
    assert ("set_state", "", None) in ops(phase(rested, "needs", 20.0, 30.0), "Wren"), "rested and it's morning: up"
    assert ("set_state", "", None) not in ops(phase(rested, "needs", 220.0, 230.0), "Wren"), "but not in the middle of the night"


def test_the_hungry_put_down_their_work_only_if_there_is_food():
    working = home(state="working", hunger=65)
    t0, t1 = FAIR_DAY + 45.0, FAIR_DAY + 55.0
    assert ("set_state", "", None) not in ops(phase(working, "needs", t0, t1), "Wren"), "nothing to eat: keep going"
    fed = working + node("Item", "Turnip1", item_kind="food", value=6) + at("Turnip1", "Yard")
    assert ("set_state", "", None) in ops(phase(fed, "needs", t0, t1), "Wren")


def test_a_storm_tires_people_outdoors_and_stops_outdoor_work():
    working = home(state="working")
    assert answers(working, "W", "weather(W)", now=30.0) == ["storm"]
    effs = ops(phase(working, "needs", 20.0, 30.0), "Wren")  # 第 0 天，Wren 在地里
    assert ("add_prop", "fatigue", 2) in effs and ("set_state", "", None) in effs
    indoors = [f for f in working if f != at("Wren", "Fields")[0]] + at("Wren", "House")
    effs = ops(phase(indoors, "needs", 20.0, 30.0), "Wren")
    assert ("add_prop", "fatigue", 2) not in effs and ("set_state", "", None) not in effs


def test_bedless_residents_claim_a_free_bed_on_their_own_ground():
    facts = home() + person("Pell", hunger=10) + rel("MEMBER_OF", "Pell", "Hollowbrook") \
        + node("Item", "Spare", item_kind="bed", owner="") + at("Spare", "House") \
        + node("Item", "FarBed", item_kind="bed") + at("FarBed", "Elsewhere")
    claims = [e for e in phase(facts, "needs", 20.0, 30.0) if e.get("prop") == "owner"]
    assert claims == [{"op": "set_prop", "entity": "Spare", "label": "Item", "prop": "owner", "value": "Pell"}]


def test_hungry_people_eat_what_is_at_hand_then_the_best_in_the_stockpile():
    facts = (home(hunger=60) + node("Item", "Turnip1", item_kind="food", value=6) + at("Turnip1", "Yard")
             + node("Item", "Stew1", item_kind="meal", value=16) + at("Stew1", "Yard")
             + node("Item", "TheirPie", item_kind="food", value=30) + at("TheirPie", "Yard") + rel("OWNS", "Keeper", "TheirPie"))
    top = wants(facts, "Wren", 60.0)[0]
    assert top["goal"] == "Use item" and top["target"] == "Stew1", "the stew fills you most; someone else's pie is not yours"
    held = facts + node("Item", "Crust", item_kind="food", value=1) + rel("HAS_ITEM", "Wren", "Crust")
    assert wants(held, "Wren", 60.0)[0]["target"] == "Crust"


def test_the_tired_go_to_their_own_bed_and_the_starving_or_exhausted_act_at_once():
    sleepy = wants(home(fatigue=75), "Wren", 60.0)
    assert sleepy[0]["target"] == "sleep" and sleepy[0]["at_location"] == "House"
    starving = home(hunger=90) + node("Item", "Crust", item_kind="food", value=1) + rel("HAS_ITEM", "Wren", "Crust")
    (choice,) = answers(starving, "C", "react('Wren', C)", now=60.0)
    assert choice["plan"] == [["consume", ["Wren", "Crust"]]]
    (choice,) = answers(home(fatigue=96), "C", "react('Wren', C)", now=60.0)
    assert choice["plan"] == [["sleep", ["Wren"]]]


# ---------------------------------------------------------------------
# 职业和爱好
# ---------------------------------------------------------------------

def blockers(facts, who="Wren", kind="work"):
    got = answers(facts, "B", f"blockers('{who}', {kind}, B)")
    return got[0] if got else None


def test_residents_work_once_they_have_a_bed_and_a_stockpile():
    assert blockers(home()) == []
    no_bed = [f for f in home() if "WrenBed" not in f]
    assert blockers(no_bed) == ["has no bed of their own under a roof"]
    outdoor_bed = [f for f in home() if f != at("WrenBed", "House")[0]] + at("WrenBed", "Yard")
    assert blockers(outdoor_bed) == ["has no bed of their own under a roof"], "the bed must be under a roof"
    no_store = [f for f in home() if "'Stockpile'" not in f]
    assert blockers(no_store) == ["no stockpile to put things in"]
    # 职业不写要用哪个设施、要什么料：缺了什么，规划的时候自然会发现
    cook = home(work="cook")
    assert blockers(cook) == []


def test_efficiency_comes_from_skill_bed_and_how_they_feel_about_the_keeper():
    assert answers(home(), "E", "efficiency('Wren', work, E)") == [1.17], "(1 + 3/10) × (0.7 + 0.3) × (0.9 + 0)"
    assert answers(home(trust_toward_player=5), "E", "efficiency('Wren', work, E)") == [1.43], "× (0.9 + 0.04 × 5)"


def chores(facts, now=30.0):
    return answers(facts, "C", "chore('Wren', C)", now=now)


def work_wants(facts, now=30.0):
    """上工时间里能去办的杂务（进待办清单，见 todos.py）。"""
    return [c["goal"] for c in chores(facts, now) if c["now"]]


def test_residents_keep_hours_on_their_own():
    (morning,) = chores(home())
    assert morning["key"] == "work:plots" and morning["now"] is True and morning["importance"] == 3
    assert morning["goal"]["goal"] == "Achieve" and morning["goal"]["conditions"] == [
        {"op": "prop_eq", "entity": "Plot1", "prop": "needs_care", "value": False}], "the field lies fallow"
    (night,) = chores(home(), now=200.0)
    assert night["now"] is False, "still on the list after work, just not now"
    assert all(w.get("source") != "work" for w in wants(home(), "Wren", 30.0)), "work is a to-do, not a want"
    facts = home() + node("Item", "HerbBed", item_kind="herb_bed") + at("HerbBed", "Yard")
    evening = wants(facts, "Wren", 150.0)
    assert evening[0]["target"] == "pastime" and evening[0]["at_location"] == "Yard"
    assert wants(facts, "Wren", 10.0)[0]["target"] == "wait", "before work: stay around home"
    routine = home(routine='[{"start": 8, "end": 17, "location": "Fields"}]')
    assert work_wants(routine) == [], "a written routine decides the hours"
    off = phase(home(state="working"), "jobs", 140.0, 150.0)
    assert ("set_state", "", None) in ops(off, "Wren"), "17:00: knock off"


def test_a_job_says_what_she_cares_about_and_the_planner_finds_how():
    """职业不是生产线：在乎的事没做到就想去办（Achieve），做到了就不想；规则自己不变出任何东西。"""
    cutter = home(work="woodcutter", skills='{"woodcutting": 3}', state="working")
    (want,) = work_wants(cutter)
    assert want["conditions"] == [{"op": "item_at", "entity": "kind:firewood", "location": "Yard"}]
    assert "no firewood in the stockpile" in want["reason"]
    assert not find_spawns(phase(cutter + node("Item", "Block", item_kind="chopping_block") + at("Block", "Fields"),
                                 "jobs", 45.0, 55.0))
    assert not find_spawns(phase(cutter, "jobs", 45.0, 55.0)), "standing at work makes nothing by itself"
    stocked = cutter + node("Item", "Wood1", item_kind="firewood") + at("Wood1", "Yard")
    assert work_wants(stocked) == []
    carried = cutter + node("Item", "Wood1", item_kind="firewood") + at("Wood1", "Yard") + rel("HAS_ITEM", "Wren", "Wood1")
    assert len(work_wants(carried)) == 1, "in someone's hands is not in the stockpile"

    cook = home(work="cook", skills='{"cooking": 5}')
    (want,) = work_wants(cook)
    assert want["conditions"] == [{"op": "item_at", "entity": "kind:meal", "location": "Yard"}]
    fed = cook + node("Item", "Stew1", item_kind="meal") + at("Stew1", "Yard")
    assert work_wants(fed) == []
    (line,) = [c for c in answers(fed, "T", "context('Wren', T)") if "Your work" in c]
    assert "All in order" in line


def find_spawns(effs):
    return [e for e in effs if e.get("op") == "spawn_item"]


def test_the_home_panel_lists_residents_and_the_stockpile():
    facts = home() + node("Item", "Turnip1", item_kind="food", portable=True) + at("Turnip1", "Yard")
    (card,) = answers(facts, "C", "panel('Keeper', home, C)")
    assert card["homestead"] == "Hollowbrook" and [r["name"] for r in card["residents"]] == ["Wren"]
    assert card["residents"][0]["working"] is True and card["stockpile"] == [{"kind": "food", "count": 1}]


# ---------------------------------------------------------------------
# 真实世界：Hollowbrook 过一天
# ---------------------------------------------------------------------





def test_a_hobby_is_how_she_likes_to_spend_the_evening_not_a_workshop():
    """爱好不凭空出东西：一晚上在药草床边，种花的手艺见长（效率越高长得越多），储物处里不多出药草。"""
    evening = (home(state="at_leisure", skills='{"gardening": 2}')
               + node("Item", "HerbBed", item_kind="herb_bed") + at("HerbBed", "Fields"))
    effs = phase(evening, "jobs", 130.0, 140.0)
    assert not find_spawns(effs)
    (skills,) = [e["value"] for e in effs if e.get("prop") == "skills"]
    assert json.loads(skills)["gardening"] == 2.05, "+0.05 × efficiency 1.08 = 0.054, kept to two places"
    (line,) = [c for c in answers(evening, "T", "context('Wren', T)") if "hobby" in c]
    assert "in the evening you like to potter about the herb bed" in line
    # 奏乐：在场的人高兴
    music = ([f for f in home(state="at_leisure", hobby="music") if f != at("Wren", "Fields")[0]]
             + at("Wren", "Yard") + person("Pell") + at("Pell", "Yard"))  # 没有设施的爱好在家（储物处那块地）
    effs = phase(music, "jobs", 130.0, 140.0)
    assert {"op": "set_prop", "entity": "Pell", "label": "Person", "prop": "mood", "value": "cheerful"} in effs


def test_carvings_come_from_a_recipe_now():
    (r,) = answers([], "D", "recipe(whittle_figure, D)")
    assert r == {"at": "whittling_bench", "makes": "carving", "needs": [["firewood", 1]], "skill": "crafting"}
