"""homestead 包的玩法规则：季节和天气、种地、配方、委托板、政令、意外和货郎、恋爱成家、志向。

一天 300 模拟秒、sim_time = 0 是第 0 天早上 6 点；每季 7 天（第 0–6 天春，7–13 夏，14–20 秋，21–27 冬）。
"""

from __future__ import annotations

import pytest

pytest.importorskip("pyswip")

from test_homestead import at, home, ops, phase, wants  # noqa: E402
from test_social_rules import answers, node, person, rel  # noqa: E402

DAY = 300.0
HOUR = DAY / 24


def t(day, hour):
    """第 day 天 hour 点的模拟时间（6 点 = 一天的开始）。"""
    return day * DAY + (hour - 6) * HOUR


def without(facts, *needles):
    return [f for f in facts if not any(n in f for n in needles)]


def plot(name="Plot1", **props):
    return node("Item", name, item_kind="plot", **props) + at(name, "Fields")


def find(effs, **match):
    return [e for e in effs if all(e.get(k) == v for k, v in match.items())]


# ---------------------------------------------------------------------
# 季节和天气
# ---------------------------------------------------------------------

def test_seasons_turn_every_week_and_weather_follows_the_season():
    assert answers([], "S", "season(S)", now=t(0, 8)) == ["spring"]
    assert answers([], "S", "season(S)", now=t(7, 8)) == ["summer"]
    assert answers([], "S", "season(S)", now=t(27, 8)) == ["winter"]
    assert answers([], "S", "season(S)", now=t(28, 8)) == ["spring"], "a new year"
    for d in range(21, 28):
        (w,) = answers([], "W", f"weather_on({d}, W)")
        assert w in {"snow", "frost", "fair", "storm"}
    assert answers([], "W", "weather_on(3, W)") == answers([], "W", "weather_on(3, W)"), "reproducible"


def test_a_new_day_makes_the_news():
    effs = phase([], "calendar", t(1, 5.5), t(1, 6.5))
    (news,) = find(effs, op="announce")
    assert news["text"].startswith("Day 2 of spring, year 1.")
    assert phase([], "calendar", t(1, 8), t(1, 9)) == []


def winter_day(kind):
    """冬天里第一个天气是 kind 的日子。"""
    for d in range(21, 28):
        if answers([], "W", f"weather_on({d}, W)") == [kind]:
            return d
    pytest.skip(f"no {kind} day this winter")


def test_cold_nights_burn_firewood_or_leave_people_shivering():
    d = next(d for d in range(21, 28) if answers([], "W", f"weather_on({d}, W)")[0] in ("snow", "frost"))
    wood = home() + node("Item", "Log1", item_kind="firewood") + at("Log1", "Yard")
    effs = phase(wood, "calendar", t(d, 21.5), t(d, 22.5))
    assert {"op": "delete_entity", "entity": "Log1", "label": "Item"} in effs
    assert {"op": "set_prop", "entity": "Hollowbrook", "label": "Faction", "prop": "warm_day", "value": d} in effs
    cold = without(home(state="asleep"), "'Wren', 'Fields'") + at("Wren", "House")
    assert ("add_prop", "fatigue", 3) in ops(phase(cold, "needs", t(d, 23.5), t(d, 24.1)), "Wren"), "no fire: sleep badly"
    warm = cold + node("Faction", "Hollowbrook", warm_day=d)
    assert ("add_prop", "fatigue", 3) not in ops(phase(warm, "needs", t(d, 23.5), t(d, 24.1)), "Wren")


# ---------------------------------------------------------------------
# 种地
# ---------------------------------------------------------------------

def tend(facts, who="Keeper", p="Plot1", now=t(1, 9)):
    return answers(facts, "E", f"after(tend('{who}', '{p}'), E)", now=now)


def test_tending_a_plot_does_the_next_thing_it_needs():
    facts = home()
    assert find(tend(facts), op="set_prop", prop="stage") == [
        {"op": "set_prop", "entity": "Plot1", "label": "Item", "prop": "stage", "value": "tilled"}], "fallow: till"
    tilled = without(facts, "'Plot1'") + plot(stage="tilled")
    assert find(tend(tilled), op="set_prop", prop="stage") == [], "no seed in hand: nothing to sow"
    seed = tilled + node("Item", "Seed1", item_kind="seed", crop="turnip") + rel("HAS_ITEM", "Keeper", "Seed1")
    effs = tend(seed)
    assert {"op": "set_prop", "entity": "Plot1", "label": "Item", "prop": "crop", "value": "turnip"} in effs
    assert {"op": "delete_entity", "entity": "Seed1", "label": "Item"} in effs
    assert {"op": "set_prop", "entity": "Plot1", "label": "Item", "prop": "watered_day", "value": 1} in effs
    winter = seed[:]
    assert find(tend(winter, now=t(22, 9)), prop="crop") == [], "turnips don't go in in winter"
    dry = without(facts, "'Plot1'") + plot(stage="sown", crop="turnip", growth=1, watered_day=0)
    dry_day = next(d for d in range(1, 7) if not answers([], "W", f"weather_on({d}, W)")[0] in ("rain", "storm"))
    assert find(tend(dry, now=t(dry_day, 9)), prop="watered_day")[0]["value"] == dry_day


def test_ripe_plots_are_harvested_into_your_hands():
    ripe = without(home(), "'Plot1'") + plot(stage="ripe", crop="turnip", sown_skill=4)
    effs = tend(ripe)
    assert len(find(effs, op="spawn_item", archetype="turnip", held_by="Keeper")) == 4, "yield 3 + skill 4 / 4"
    assert {"op": "set_prop", "entity": "Plot1", "label": "Item", "prop": "stage", "value": "tilled"} in effs
    (rep,) = find(effs, op="report")
    assert rep["harvest"] == {"plot": "Plot1", "crop": "turnip", "count": 4}


def test_plots_grow_when_watered_and_wither_when_dry():
    d = next(d for d in range(2, 7) if answers([], "W", f"weather_on({d - 1}, W)")[0] not in ("rain", "storm"))
    watered = without(home(), "'Plot1'") + plot(stage="sown", crop="turnip", growth=2, watered_day=d - 1)
    effs = phase(watered, "fields", t(d, 5.5), t(d, 6.5))
    assert {"op": "set_prop", "entity": "Plot1", "label": "Item", "prop": "growth", "value": 3} in effs
    assert {"op": "set_prop", "entity": "Plot1", "label": "Item", "prop": "stage", "value": "ripe"} in effs, "3 days: ripe"
    dry = without(home(), "'Plot1'") + plot(stage="sown", crop="turnip", growth=1, watered_day=d - 3, dry_days=1)
    effs = phase(dry, "fields", t(d, 5.5), t(d, 6.5))
    assert {"op": "set_prop", "entity": "Plot1", "label": "Item", "prop": "stage", "value": "withered"} in effs
    late = without(home(), "'Plot1'") + plot(stage="sown", crop="wheat", growth=1, watered_day=13)
    effs = phase(late, "fields", t(14, 5.5), t(14, 6.5))
    assert {"op": "set_prop", "entity": "Plot1", "label": "Item", "prop": "stage", "value": "withered"} in effs, \
        "wheat dies when autumn comes"


def test_farmers_at_work_tend_the_neediest_plots_from_the_stockpile():
    facts = (without(home(state="working"), "'Plot1'")
             + plot("Plot1", stage="tilled") + plot("Plot2", stage="ripe", crop="turnip")
             + node("Item", "Seed1", item_kind="seed", crop="turnip") + at("Seed1", "Yard"))
    effs = phase(facts, "fields", t(1, 9.5), t(1, 10.1))
    assert find(effs, op="spawn_item", archetype="turnip", located_at="Yard", near="Stockpile"), "harvest first"
    assert not find(effs, entity="Seed1"), "one job an hour at efficiency 1.17"
    keen = (without(home(state="working", skills='{"farming": 9}'), "'Plot1'")
            + plot("Plot1", stage="tilled") + plot("Plot2", stage="ripe", crop="turnip")
            + node("Item", "Seed1", item_kind="seed", crop="turnip") + at("Seed1", "Yard"))
    effs = phase(keen, "fields", t(1, 9.5), t(1, 10.1))
    assert {"op": "delete_entity", "entity": "Seed1", "label": "Item"} in effs, "efficiency ≥ 1.5: two plots an hour"


# ---------------------------------------------------------------------
# 配方
# ---------------------------------------------------------------------

def test_crafting_makes_the_first_recipe_you_have_everything_for():
    facts = (home() + node("Item", "Hearth", item_kind="kitchen_hearth") + at("Hearth", "House")
             + node("Item", "W1", archetype="wheat") + node("Item", "W2", archetype="wheat")
             + rel("HAS_ITEM", "Keeper", "W1") + at("W2", "House"))
    effs = answers(facts, "E", "after(craft('Keeper', 'Hearth'), E)")
    assert {"op": "spawn_item", "archetype": "bread", "held_by": "Keeper"} in effs
    assert len(find(effs, op="delete_entity")) == 2
    pie = facts + node("Item", "P1", archetype="pumpkin") + rel("HAS_ITEM", "Keeper", "P1")
    effs = answers(pie, "E", "after(craft('Keeper', 'Hearth'), E)")
    assert {"op": "spawn_item", "archetype": "pie", "held_by": "Keeper"} in effs, "pie comes before bread"
    nothing = without(facts, "'W1'", "'W2'")
    (note,) = answers(nothing, "E", "after(craft('Keeper', 'Hearth'), E)")
    assert "bread (missing [wheat-2])" in note["text"]


# ---------------------------------------------------------------------
# 委托板
# ---------------------------------------------------------------------

def test_residents_post_requests_for_what_the_household_lacks():
    effs = phase(home(), "requests", t(1, 5.5), t(1, 6.5))
    (req,) = find(effs, op="merge_node")
    assert req["props"]["who"] == "Wren" and req["props"]["wants"] == "food" and req["props"]["due"] == 4
    assert find(effs, op="announce")


def request(**props):
    p = dict(who="Wren", wants="food", count=2, got=0, posted=1, due=4, state="open", why="low on food")
    p.update(props)
    return node("Request", "Req1", **p)


def test_bringing_what_was_asked_for_wins_gratitude_and_renown():
    facts = home() + request(got=1) + node("Item", "T1", item_kind="food") + rel("HAS_ITEM", "Wren", "T1")
    effs = answers(facts, "E", "after(give('Keeper', 'T1', 'Wren', 'Fields'), E)")
    assert {"op": "set_prop", "entity": "Req1", "label": "Request", "prop": "state", "value": "done"} in effs
    assert find(effs, op="feel", a="Wren", b="Keeper", delta=3)
    assert find(effs, op="add_prop", entity="Keeper", prop="renown", delta=1)
    assert {"op": "relocate", "entity": "T1", "label": "Item", "to": "Yard"} in effs, "food goes into the stockpile"
    first = home() + request() + node("Item", "T1", item_kind="food") + at("T1", "Yard")
    effs = answers(first, "E", "after(drop('Keeper', 'T1', 'Yard'), E)")
    assert {"op": "set_prop", "entity": "Req1", "label": "Request", "prop": "got", "value": 1} in effs, "or drop it in the stockpile"


def test_unanswered_requests_sour_the_asker():
    effs = phase(home() + request(due=2), "requests", t(3, 5.5), t(3, 6.5))
    assert {"op": "set_prop", "entity": "Req1", "label": "Request", "prop": "state", "value": "failed"} in effs
    assert find(effs, op="feel", a="Wren", b="Keeper", delta=-2)
    (row,) = answers(home() + request(), "R", "panel(_, board, R)")
    assert row[0]["who"] == "Wren" and row[0]["wants"] == "food"


# ---------------------------------------------------------------------
# 政令
# ---------------------------------------------------------------------

def edict(name, policy):
    return node("Item", name, item_kind="edict", policy=policy) + at(name, "Yard")


def test_edicts_take_effect_up_to_the_slots_renown_buys():
    facts = home() + edict("E1", "rations") + edict("E2", "rest_day") + edict("E3", "work_songs")
    (card,) = answers(facts, "C", "panel(_, policies, C)")
    assert card["slots"] == 2 and [a["policy"] for a in card["active"]] == ["rations", "rest_day"]
    assert [i["policy"] for i in card["idle"]] == ["work_songs"]
    famous = facts + node("Person", "Keeper", renown=5)
    (card,) = answers(famous, "C", "panel(_, policies, C)")
    assert len(card["active"]) == 3


def test_rations_and_rest_days_and_work_songs():
    rations = home() + edict("E1", "rations")
    assert ("add_prop", "hunger", -1) in ops(phase(rations, "needs", t(1, 9.5), t(1, 10.1)), "Wren")
    assert answers(rations, "E", "efficiency('Wren', work, E)") == [1.11], "1.17 × 0.95"
    rest = home() + edict("E1", "rest_day")
    assert all(w["target"] != "work" for w in wants(rest, "Wren", t(6, 9))), "day 6: the seventh day"
    assert any(w["target"] == "work" for w in wants(rest, "Wren", t(5, 9)))
    songs = home() + edict("E1", "work_songs")
    assert answers(songs, "E", "efficiency('Wren', work, E)") == [1.29]


def test_market_day_sells_the_surplus_for_coins():
    goods = sum((node("Item", f"T{i}", item_kind="food", archetype="turnip", value=6, portable=True) + at(f"T{i}", "Yard")
                 for i in range(8)), [])
    facts = home() + edict("E1", "market_day") + goods
    effs = phase(facts, "homestead", t(3, 5.5), t(3, 6.5))
    assert len(find(effs, op="delete_entity")) == 3, "keep 5"
    assert len(find(effs, op="spawn_item", archetype="coin")) == 9, "3 × 6 / 2"


def test_a_feast_at_the_end_of_autumn():
    stew = sum((node("Item", f"S{i}", item_kind="meal") + at(f"S{i}", "Yard") for i in range(2)), [])
    effs = phase(home() + stew, "homestead", t(20, 17.5), t(20, 18.5))
    assert find(effs, op="set_prop", entity="Wren", prop="mood", value="cheerful")
    assert len(find(effs, op="delete_entity")) == 1, "one resident, one meal"
    meagre = phase(home(), "homestead", t(20, 17.5), t(20, 18.5))
    assert find(meagre, op="feel", a="Wren", b="Keeper", delta=-1)


# ---------------------------------------------------------------------
# 意外和货郎
# ---------------------------------------------------------------------

def test_pests_spare_plots_with_a_scarecrow_or_a_night_watch():
    plots = sum((plot(f"P{i}", stage="ripe", crop="turnip") for i in range(40)), [])
    facts = without(home(), "'Plot1'") + plots
    hits = find(phase(facts, "events", t(2, 1.5), t(2, 2.5)), op="set_prop", value="withered")
    assert hits, "some of forty ripe plots get eaten"
    guarded = facts + node("Item", "Straw", item_kind="scarecrow") + at("Straw", "Fields")
    assert find(phase(guarded, "events", t(2, 1.5), t(2, 2.5)), value="withered") == []
    watched = facts + edict("E1", "night_watch") + node("Faction", "Hollowbrook", watch_day=1)   # 2 点还算前一天的夜里
    assert find(phase(watched, "events", t(2, 1.5), t(2, 2.5)), value="withered") == []


def test_the_peddler_sells_one_thing_after_another_for_coins():
    cart = node("Item", "Cart", item_kind="peddler_cart", offers="toy,turnip_seed", sold=0, leaves=3) + at("Cart", "Yard")
    coins = sum((node("Item", f"C{i}", item_kind="coin") + rel("HAS_ITEM", "Keeper", f"C{i}") for i in range(7)), [])
    effs = answers(home() + cart + coins, "E", "after(barter('Keeper', 'Cart'), E)")
    assert {"op": "spawn_item", "archetype": "toy", "held_by": "Keeper"} in effs
    assert len(find(effs, op="delete_entity")) == 6
    assert {"op": "set_prop", "entity": "Cart", "label": "Item", "prop": "sold", "value": 1} in effs
    (note,) = answers(home() + cart, "E", "after(barter('Keeper', 'Cart'), E)")
    assert "wants 6 coins" in note["text"]
    leaving = phase(home() + cart, "events", t(3, 5.5), t(3, 6.5))
    assert {"op": "delete_entity", "entity": "Cart", "label": "Item"} in leaving


# ---------------------------------------------------------------------
# 恋爱成家
# ---------------------------------------------------------------------

def couple(fond=None):
    facts = (home() + person("Tobin", hunger=10, fatigue=10, compat='{"Wren": 0.9}', **{"work": ""})
             + rel("MEMBER_OF", "Tobin", "Hollowbrook") + at("Tobin", "Fields")
             + node("Person", "Wren", compat='{"Tobin": 0.9}'))
    for (a, b), v in (fond or {}).items():
        facts += rel("FOND", a, b, value=v)
    return facts


def test_time_together_grows_fondness_and_sweethearts_come_of_it():
    effs = phase(couple(), "hearts", t(1, 18.5), t(1, 19.1))
    assert find(effs, op="add_rel_prop", rel="FOND", a="Tobin", b="Wren", delta=1)
    effs = phase(couple(), "hearts", t(1, 18.5), t(1, 19.1))
    lovers = couple({("Wren", "Tobin"): 25, ("Tobin", "Wren"): 25})
    got = [phase(lovers, "hearts", t(d, 18.5), t(d, 19.1)) for d in range(1, 7)]
    formed = [e for effs in got for e in effs if e.get("rel") == "PARTNER"]
    assert formed, "an evening together sooner or later ends in a confession"


def test_sweethearts_marry_into_a_family_of_their_own():
    wed = (couple({("Wren", "Tobin"): 45, ("Tobin", "Wren"): 45})
           + rel("PARTNER", "Tobin", "Wren", since=1) + rel("PARTNER", "Wren", "Tobin", since=1))
    effs = phase(wed, "hearts", t(6, 5.5), t(6, 6.5))
    (fam,) = find(effs, op="merge_node", label="Faction")
    assert fam["name"] == "Tobin-Wren household" and fam["props"]["kind"] == "family"
    assert find(effs, op="link", rel="PART_OF", b="Hollowbrook")
    assert len(find(effs, op="link", rel="MEMBER_OF")) == 2


# ---------------------------------------------------------------------
# 志向
# ---------------------------------------------------------------------

def test_residents_take_up_an_ambition_and_rejoice_when_it_comes_true():
    effs = phase(home(), "ambitions", t(1, 5.5), t(1, 6.5))
    (amb,) = find(effs, prop="ambition")
    assert amb["value"] in {"master_trade", "fine_bed", "sweetheart", "well_liked", "full_larder", "belong", "prosper"}
    master = home(ambition="master_trade", ambition_since=0, skills='{"farming": 6.2}')
    effs = phase(master, "ambitions", t(2, 5.5), t(2, 6.5))
    assert find(effs, op="set_prop", entity="Wren", prop="mood", value="proud")
    assert find(effs, op="feel", a="Wren", b="Keeper", delta=2)


def test_a_long_frustrated_ambition_ends_in_leaving():
    stuck = home(ambition="prosper", ambition_since=0) + [
        f for f in rel("MEMBER_OF", "Wren", "Hollowbrook", loyalty=1.6)]
    stuck = [f for f in stuck if f != rel("MEMBER_OF", "Wren", "Hollowbrook")[0]]
    effs = phase(stuck + node("Location", "Brookside"), "ambitions", t(12, 5.5), t(12, 6.5))
    assert find(effs, op="unlink", rel="MEMBER_OF", a="Wren")
    assert find(effs, op="relocate", entity="Wren", to="Brookside")
    restless = home(ambition="prosper", ambition_since=0)
    effs = phase(restless, "ambitions", t(12, 5.5), t(12, 6.5))
    assert find(effs, op="set_prop", entity="Wren", prop="mood", value="restless")


def test_a_better_bed_for_someone_who_dreams_of_one():
    facts = home(ambition="fine_bed") + node("Item", "Slats", item_kind="furnishing") + rel("HAS_ITEM", "Wren", "Slats")
    effs = answers(facts, "E", "after(give('Keeper', 'Slats', 'Wren', 'Fields'), E)")
    assert {"op": "set_prop", "entity": "WrenBed", "label": "Item", "prop": "quality", "value": 4} in effs


# ---------------------------------------------------------------------
# 点菜：找料、做、端过去
# ---------------------------------------------------------------------

def kitchen(where_food="Yard"):
    return (home(skills='{"cooking": 2}') + node("Person", "Keeper", order="cabbage_soup") + at("Keeper", "Yard")
            + node("Item", "Hearth", item_kind="kitchen_hearth") + at("Hearth", "House")
            + node("Item", "Cab", archetype="cabbage", item_kind="food", value=3) + at("Cab", where_food)
            + node("Item", "Tur", archetype="turnip", item_kind="food", value=2) + at("Tur", where_food))


def order_wants(facts, now=t(1, 7)):
    return [g for g in wants(facts, "Wren", now) if g.get("source") == "order"]


def test_an_order_is_fetched_cooked_and_brought_over():
    (g,) = order_wants(kitchen())
    assert (g["target"], g["args"], g["at_location"]) == ("pick_up", ["Cab", "Yard"], "Yard")
    holding = [f for f in kitchen() if "'Cab'" not in f and "'Tur'" not in f] \
        + node("Item", "Cab", archetype="cabbage", item_kind="food") + rel("HAS_ITEM", "Wren", "Cab") \
        + node("Item", "Tur", archetype="turnip", item_kind="food") + rel("HAS_ITEM", "Wren", "Tur")
    (g,) = order_wants(holding)
    assert (g["target"], g["args"], g["at_location"]) == ("craft", ["Hearth"], "House")
    cooked = kitchen() + node("Item", "Soup1", archetype="soup", item_kind="meal") + rel("HAS_ITEM", "Wren", "Soup1")
    (g,) = order_wants(cooked)
    assert (g["target"], g["args"], g["at_location"]) == ("give", ["Soup1", "Keeper", "Yard"], "Yard")
    assert g["priority"] > max(w["priority"] for w in wants(cooked, "Wren", t(1, 9)) if w.get("source") == "work")


def test_ingredients_by_the_hearth_need_no_fetching_and_missing_ones_are_explained():
    (g,) = order_wants(kitchen(where_food="House"))
    assert g["target"] == "craft"
    none = [f for f in kitchen() if "'Tur'" not in f]
    assert order_wants(none) == []
    lines = answers(none, "T", "context('Wren', T)")
    assert any("missing [turnip-1]" in x for x in lines)


def test_the_cook_does_not_eat_what_is_meant_for_the_order():
    facts = [f for f in kitchen() if "'Cab'" not in f] \
        + node("Item", "Cab", archetype="cabbage", item_kind="food") + rel("HAS_ITEM", "Wren", "Cab")
    hungry = [f for f in facts if "hunger" not in f] + node("Person", "Wren", hunger=70)
    eats = [g for g in wants(hungry, "Wren", t(1, 7)) if g["goal"] == "Use item"]
    assert all(g["target"] != "Cab" for g in eats)


def test_handing_over_the_dish_closes_the_order():
    facts = kitchen() + node("Item", "Soup1", archetype="soup", item_kind="meal")
    effs = answers(facts, "E", "after(give('Wren', 'Soup1', 'Keeper', 'Yard'), E)")
    assert find(effs, op="set_prop", entity="Keeper", prop="order", value="")
    assert find(effs, op="feel", a="Wren", b="Keeper", delta=1)
    assert find(effs, op="announce")
    other = answers(facts + node("Item", "Stew9", archetype="stew", item_kind="meal"),
                    "E", "after(give('Wren', 'Stew9', 'Keeper', 'Yard'), E)")
    assert not find(other, op="set_prop", prop="order"), "the wrong dish does not count"


def test_in_a_talk_the_cook_can_agree_to_what_she_can_make():
    no_order = [f for f in kitchen() if "order" not in f] + node("Person", "Keeper")
    offers = dict(answers(no_order, "I-T", "talk_offer('Wren', 'Keeper', I, T)"))
    assert set(offers) == {"cabbage_soup"}, "only what the hearth and the yard allow"
    assert "1 cabbage, 1 turnip" in offers["cabbage_soup"]
    lines = answers(no_order, "T", "context('Wren', 'Keeper', T)")
    assert any("can't make now" in x and "kale_stew (no 2 kale" in x for x in lines)
    assert answers(kitchen(), "I", "talk_offer('Wren', 'Keeper', I, _)") == [], "one order at a time"


def test_agreeing_in_a_talk_places_the_order():
    no_order = [f for f in kitchen() if "order" not in f] + node("Person", "Keeper")
    effs = answers(no_order, "E", "after(agreed('Wren', 'Keeper', cabbage_soup), E)")
    assert find(effs, op="set_prop", entity="Keeper", prop="order", value="cabbage_soup")
    assert find(effs, op="set_prop", entity="Keeper", prop="order_from", value="Wren")
    assert answers(no_order, "E", "after(agreed('Wren', 'Keeper', no_such_dish), E)") == []
