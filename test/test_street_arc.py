"""一局「三夜」（agent/street_arc.py）：生存、活路、场景选择、欠债、对决、结局。

全部离线：用内存里的假 Port 代替 Neo4j，规则直接读生成好的 worlds/triad_streets.json。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("agent", "utility", "actions", "director", ""):
    p = str(ROOT / sub) if sub else str(ROOT)
    if p not in sys.path:
        sys.path.insert(0, p)

import street_arc  # noqa: E402
from street_arc import Run, day_hour  # noqa: E402

WORLD = json.loads((ROOT / "worlds" / "triad_streets.json").read_text(encoding="utf-8"))
CFG = WORLD["arc"]
ME = CFG["player"]


def t(day: int, hour: float) -> float:
    """第 day 天 hour 点的模拟秒（第 1 天从 6 点开始，一天 300 秒）。"""
    return ((day - 1) * 24 + hour - 6) * 300.0 / 24.0


class FakePort:
    def __init__(self):
        self.player = ME
        self.cash_ = {p["name"]: 0 for p in WORLD["persons"]}
        for item in WORLD["items"]:
            if item.get("archetype") == "cash":
                self.cash_[item["held_by"]] += 1
        self.trust_ = {p["name"]: int(p.get("trust_toward_player") or 0) for p in WORLD["persons"]}
        self.standing_ = {}
        self.members = set()
        self.loc = {p["name"]: p["located_at"] for p in WORLD["persons"]}
        self.hp_ = {p["name"]: 100 for p in WORLD["persons"]}
        self.sent, self.told, self.notes, self.threads, self.smashed, self.turf = [], [], [], [], [], {}
        self.trials, self.food, self.gathered, self.feelings = [], [], [], []

    # 读
    def cash(self, who):
        return self.cash_.get(who, 0)

    def trust(self, npc):
        return self.trust_.get(npc, 0)

    def standing(self, f):
        return self.standing_.get(f, 0.0)

    def memberships(self):
        return sorted(self.members)

    def location(self, who):
        return self.loc.get(who, "")

    def hp(self, who):
        return self.hp_.get(who, 100)

    def open_trial(self, f):
        return f"trial for {f}" if f in self.trials else ""

    def join_threshold(self, f):
        return 2.0

    # 写
    def transfer(self, frm, to, n):
        moved = max(0, min(int(n), self.cash_.get(frm, 0)))
        if not to or frm == to:
            return 0
        self.cash_[frm] = self.cash_.get(frm, 0) - moved
        self.cash_[to] = self.cash_.get(to, 0) + moved
        return moved

    def adjust_trust(self, npc, d):
        self.trust_[npc] = self.trust_.get(npc, 0) + int(d)
        return self.trust_[npc]

    def adjust_standing(self, f, d):
        self.standing_[f] = round(self.standing_.get(f, 0.0) + float(d), 2)
        return self.standing_[f]

    def adjust_hp(self, who, d, mood=""):
        self.hp_[who] = max(1, min(120, self.hp_.get(who, 100) + int(d)))
        return self.hp_[who]

    def feel(self, a, b, d, why=""):
        self.feelings.append((a, b, d))

    def give_food(self, stall, archetype):
        self.food.append((stall, archetype))
        return True

    def smash(self, business, gang):
        self.smashed.append((business, gang))
        return "BigMa"

    def start_trial(self, f):
        self.trials.append(f)
        return f"hand something to the boss of {f}"

    def admit(self, f, via=""):
        self.members.add(f)

    def tell(self, npc, text):
        self.told.append((npc, text))

    def announce(self, text):
        pass

    def set_turf(self, f, loc, s):
        self.turf[(f, loc)] = s

    def send(self, scene):
        self.sent.append(scene["id"])
        return True

    def note(self, thread, text):
        self.notes.append((thread, text))

    def open_threads(self, threads):
        self.threads += [th["id"] for th in threads]

    def gather(self, names, location):
        self.gathered = list(names)
        for n in names:
            self.loc[n] = location


def new_run():
    port = FakePort()
    return Run(json.loads(json.dumps(CFG)), None, port), port


def offer_now(run, sid, when):
    """把某个场景直接弹出来（跳过 NPC 走过来那一段）。"""
    run.state["scenes"][sid] = {"status": "sent", "at": when}
    run._offer(sid, late=False)


# ---------------------------------------------------------------------------
# 规则本身：引用的人、地方、势力、生意都真的存在
# ---------------------------------------------------------------------------

def test_arc_only_names_things_that_exist_in_the_world():
    people = {p["name"] for p in WORLD["persons"]}
    places = {loc["name"] for loc in WORLD["locations"]}
    factions = {f["name"] for f in WORLD["factions"]}
    items = {i["name"] for i in WORLD["items"]}
    assert CFG["player"] in people
    for sc in CFG["scenes"]:
        assert sc["who"] in people, sc["id"]
        assert sc["options"], sc["id"]
    for a in CFG["actions"]:
        assert set(a["at"]) <= places, a["id"]
        for e in a["effects"]:
            if "stall" in e:
                assert e["stall"] in items
            if "standing" in e:
                assert e["standing"] in factions
    for b in CFG["sleep"]["beds"]:
        assert b["location"] in places
    sd = CFG["showdown"]
    assert sd["location"] in places and set(sd["gather"]) <= people and set(sd["sides"]) <= factions
    endings = {e["id"] for e in CFG["endings"]}
    for o in sd["options"]:
        assert {o.get("ending"), o.get("win"), o.get("lose")} - {None} <= endings, o["id"]
    for d in CFG["debts"]:
        assert d["business"] in items and d["creditor"] in factions and d["debtor"] in people
    assert len(endings) >= 5


def test_blueprint_keeps_the_arc_through_normalisation():
    from director.blueprint import EventBlueprint

    bp = EventBlueprint.from_dict(WORLD).normalized()
    assert bp.arc and bp.arc["id"] == CFG["id"]
    assert bp.to_dict()["arc"]["showdown"]["id"] == "Showdown"


# ---------------------------------------------------------------------------
# 开局与生存
# ---------------------------------------------------------------------------

def test_start_seeds_both_threads_the_debt_and_whispers():
    run, port = new_run()
    run.tick(t(1, 6.1))
    assert set(port.threads) == {"BigMasDebt", "KitAndFai"}
    assert run.state["debts"]["BigMasDebt"] == {"owed": 5.0, "paid": 0, "status": "open"}
    assert {"BigMa", "AhFai", "AhKit"} <= {n for n, _ in port.told}
    assert run.state["log"][0]["kind"] == "start"
    view = run.view(t(1, 6.1))
    assert view["cash"] == 4 and view["day"] == 1 and view["days"] == 3
    assert [n["label"] for n in view["needs"]] == ["Eat today", "A bed tonight"]
    assert not any(n["done"] for n in view["needs"])
    assert {p["id"] for p in view["paths"]} == {"wharf", "dragons", "tigers", "merchants", "both"}


def test_a_day_without_food_hurts_and_eating_prevents_it():
    run, port = new_run()
    run.tick(t(1, 8))
    run.tick(t(2, 0.5))
    assert port.hp(ME) == 100 - CFG["hunger"]["hp"]
    assert run.state["log"][-1]["kind"] == "need"
    run.on_player_action(t(2, 9), "use_item", "consume", [ME, "Noodles_2"], item_kind="food")
    assert run.view(t(2, 9))["needs"][0]["done"]
    run.tick(t(3, 0.5))
    assert port.hp(ME) == 100 - CFG["hunger"]["hp"]


def test_rented_bed_means_a_good_night_and_no_bed_means_sleeping_rough():
    run, port = new_run()
    run.tick(t(1, 7))
    run.state["ate"].update({"1": True, "2": True})  # 只看睡觉，不算挨饿
    port.loc[ME] = "Tenements"
    assert run.act("rent_bed", t(1, 22))["ok"]
    assert port.cash(ME) == 3 and port.cash("DragonLeung") >= 1
    assert run.view(t(1, 23))["needs"][1]["done"]
    hp = port.hp(ME)
    run.tick(t(2, 2.5))
    assert run.state["nights"]["1"] == "Tenements" and port.hp(ME) >= hp
    # 第二晚没租床、睡在街上：被赶
    port.loc[ME] = "FishMarket"
    hp = port.hp(ME)
    run.tick(t(3, 2.5))
    assert run.state["nights"]["2"] == "rough"
    assert port.hp(ME) == hp - CFG["sleep"]["moved_on"]["hp"]


def test_paying_for_a_bed_after_midnight_counts_for_last_night():
    run, port = new_run()
    run.tick(t(1, 7))
    port.loc[ME] = "Tenements"
    run.act("rent_bed", t(2, 1))
    run.tick(t(2, 2.5))
    assert run.state["nights"]["1"] == "Tenements"


# ---------------------------------------------------------------------------
# 活路
# ---------------------------------------------------------------------------

def test_hauling_crates_pays_from_hos_pocket_twice_a_day_then_he_takes_you_on():
    run, port = new_run()
    run.tick(t(1, 7))
    port.loc[ME] = port.loc["DockerHo"] = "Wharf"
    ho = port.cash("DockerHo")
    assert run.act("haul", t(1, 8))["ok"] and run.act("haul", t(1, 9))["ok"]
    third = run.act("haul", t(1, 10))
    assert not third["ok"] and "two loads" in third["error"]
    assert port.cash(ME) == 6 and port.cash("DockerHo") == ho - 2
    assert run.act("haul", t(2, 8))["ok"]  # 新的一天又能搬
    # 夜里不开工
    night = next(a for a in run.actions_here(t(2, 20)) if a["id"] == "haul")
    assert not night["available"]
    assert run.act("sign_on", t(2, 9))["ok"]
    assert "DockCrew" in port.members
    assert any(e["kind"] == "join" for e in run.state["log"])
    assert any(b["ok"] and b["location"] == "DockOffice" for b in run.beds(t(2, 22)))


def test_working_a_stall_feeds_you_and_pleases_the_owner_but_needs_them_there():
    run, port = new_run()
    run.tick(t(1, 7))
    port.loc[ME] = "NoodleAlley"
    port.loc["MrsLau"] = "LauFlat"
    res = run.act("wash_bowls", t(1, 9))
    assert not res["ok"] and "isn't at her stall" in res["error"]
    port.loc["MrsLau"] = "NoodleAlley"
    before = port.trust("MrsLau")
    assert run.act("wash_bowls", t(1, 9))["ok"]
    assert port.food == [("LauNoodleStall", "noodles")]
    assert port.trust("MrsLau") == before + 1 and port.standing("StreetMerchants") == 0.5
    assert port.standing("SilverDragons") < 0


# ---------------------------------------------------------------------------
# 场景：NPC 找上门，说完话弹出选择
# ---------------------------------------------------------------------------

def test_scene_goes_out_as_a_conversation_and_opens_when_they_talk():
    run, port = new_run()
    run.tick(t(1, 9.1))
    assert "MaAsks" in port.sent and "YanWharf" in port.sent
    assert run.state["scenes"]["MaAsks"]["status"] == "sent"
    assert run.view(t(1, 9.2))["choice"] is None
    run.on_conversation("BigMa", ME)
    choice = run.view(t(1, 9.3))["choice"]
    assert choice and choice["scene"] == "MaAsks" and choice["who"] == "BigMa"
    assert [o["id"] for o in choice["options"]] == ["give", "promise", "refuse"]


def test_a_scene_nobody_delivered_still_opens_later_as_word_on_the_street():
    run, port = new_run()
    run.tick(t(1, 9.1))
    run.tick(t(1, 9.1 + street_arc.LATE_HOURS + 0.1))
    assert "MaAsks" in run.state["pending"] and run.state["scenes"]["MaAsks"]["late"]
    run.state["pending"] = ["MaAsks"]
    assert run.view(t(1, 13))["choice"]["prompt"].startswith("Word reaches you")


def test_scene_with_unmet_requirements_waits_then_is_dropped():
    run, port = new_run()
    run.tick(t(2, 11.1))  # BonesRound 要求是 Dragons 成员
    assert run.state["scenes"]["BonesRound"]["status"] == "waiting"
    run.tick(t(3, 0))
    assert run.state["scenes"]["BonesRound"]["status"] == "skipped"


def test_choosing_to_help_big_ma_moves_money_trust_and_the_debt_and_is_logged():
    run, port = new_run()
    run.tick(t(1, 6.1))
    offer_now(run, "MaAsks", t(1, 9))
    leung = port.cash("DragonLeung")
    res = run.choose("MaAsks", "give", t(1, 9.5))
    assert res["ok"]
    assert port.cash(ME) == 3 and port.cash("DragonLeung") == leung + 1
    assert run.state["debts"]["BigMasDebt"]["owed"] == 4
    assert port.trust("BigMa") == 4 + 2
    entry = run.state["log"][-1]
    assert entry["kind"] == "choice" and entry["thread"] == "BigMasDebt"
    assert any("Big Ma +2 trust" in e for e in entry["effects"])
    assert "promised_bigma" in run.state["flags"]
    assert not run.choose("MaAsks", "give", t(1, 9.6))["ok"]  # 选过了


def test_an_option_you_cannot_afford_is_shown_greyed_with_the_reason():
    run, port = new_run()
    run.tick(t(1, 6.1))
    port.cash_[ME] = 0
    offer_now(run, "MaAsks", t(1, 9))
    give = run.view(t(1, 9))["choice"]["options"][0]
    assert not give["available"] and give["reason"] == "needs $1"
    assert not run.choose("MaAsks", "give", t(1, 9))["ok"]


def test_kit_puts_in_a_word_and_starts_the_dragons_trial():
    run, port = new_run()
    run.tick(t(1, 6.1))
    offer_now(run, "KitRecruits", t(1, 13))
    run.choose("KitRecruits", "word", t(1, 13.2))
    assert port.standing("SilverDragons") == 2 and port.trials == ["SilverDragons"]
    status = next(p for p in run.view(t(1, 14))["paths"] if p["id"] == "dragons")["status"]
    assert status.startswith("Trial")


def test_gifts_of_cash_count_toward_the_debt_and_the_boat_fare():
    run, port = new_run()
    run.tick(t(1, 6.1))
    port.transfer(ME, "BigMa", 1)  # 给的动作已经执行完：钱在大妈手里
    run.on_player_action(t(1, 10), "give", "give", [ME, "Cash3", "BigMa", "FishMarket"], item_kind="cash")
    assert run.state["debts"]["BigMasDebt"]["owed"] == 4
    assert run.state["debts"]["BigMasDebt"]["by_player"] == 1
    port.transfer(ME, "AhFai", 1)
    run.on_player_action(t(1, 20), "give", "give", [ME, "Cash2", "AhFai", "FerryPier"], item_kind="cash")
    assert run.state["counters"]["fai_fare"] == 1


# ---------------------------------------------------------------------------
# 欠债到期
# ---------------------------------------------------------------------------

def test_unpaid_debt_gets_the_cart_smashed_on_night_two():
    run, port = new_run()
    run.tick(t(1, 6.1))
    run.state["flags"].append("promised_bigma")
    run.tick(t(2, 21.9))
    assert run.state["debts"]["BigMasDebt"]["status"] == "open"
    run.tick(t(2, 22.1))
    assert run.state["debts"]["BigMasDebt"]["status"] == "defaulted"
    assert port.smashed == [("MaFishballCart", "SilverDragons")]
    assert "ma_smashed" in run.state["flags"]
    last = [e for e in run.state["log"] if e["kind"] == "debt"][-1]
    assert "you didn't come through in time" in last["effects"]


def test_paid_debt_saves_the_cart():
    run, port = new_run()
    run.tick(t(1, 6.1))
    port.cash_[ME] = 10
    port.loc[ME] = port.loc["BigMa"] = "FishMarket"
    for _ in range(5):
        assert run.act("pay_ma_debt", t(1, 10))["ok"]
    assert run.state["debts"]["BigMasDebt"]["status"] == "paid"
    assert not next(a for a in run.actions_here(t(1, 11)) if a["id"] == "pay_ma_debt")["available"]
    run.tick(t(2, 22.1))
    assert port.smashed == [] and "ma_saved" in run.state["flags"]


def test_uncle_wings_rally_puts_the_merchants_money_in():
    run, port = new_run()
    run.tick(t(1, 6.1))
    port.standing_["StreetMerchants"] = 1
    offer_now(run, "WingRally", t(2, 12.5))
    wing = port.cash("UncleWing")
    assert run.choose("WingRally", "walk", t(2, 13))["ok"]
    assert port.cash("UncleWing") == wing - 3
    assert run.state["debts"]["BigMasDebt"]["owed"] == 2
    assert "merchants_rallying" in run.state["flags"]


# ---------------------------------------------------------------------------
# 第三晚：对决与结局
# ---------------------------------------------------------------------------

def _to_showdown(run):
    run.tick(t(1, 6.1))
    run.state["scenes"] = {sc["id"]: {"status": "done"} for sc in CFG["scenes"]}
    run.state["debts"]["BigMasDebt"]["status"] = "paid"
    run.tick(t(3, 21.05))


def test_night_three_stops_time_gathers_both_gangs_and_asks_you():
    run, port = new_run()
    _to_showdown(run)
    assert run.holds_time()
    assert set(port.gathered) == set(CFG["showdown"]["gather"])
    assert port.location("AhKit") == "TeaHouseRow"
    choice = run.view(t(3, 21.05))["choice"]
    assert choice["showdown"] and choice["scene"] == "Showdown"
    avail = {o["id"]: o["available"] for o in choice["options"]}
    # 什么都没做：只能走开
    assert avail == {"dragons": False, "tigers": False, "friends": False, "lanterns": False, "truce": False,
                     "walk": True}
    assert all(o["reason"] for o in choice["options"] if not o["available"])
    assert len(choice["odds"]) == 2


def test_standing_with_the_dragons_who_saw_it_coming_wins_the_street():
    run, port = new_run()
    port.members.add("SilverDragons")
    _to_showdown(run)
    run.state["flags"] += ["kit_warned", "ma_saved"]
    res = run.choose("Showdown", "dragons", t(3, 21.1))
    assert res["ok"] and res["ending"]["id"] == "dragon"
    assert not run.holds_time()
    assert port.turf[("SilverDragons", "TeaHouseRow")] == 8.0 and port.turf[("BlackTigers", "TeaHouseRow")] == 0.0
    assert run.state["showdown"]["fight"]["won"]
    assert any("Ah Kit never walked into BackAlley" in ep for ep in run.state["ending"]["epilogue"])


def test_backing_a_side_the_last_three_days_turned_against_loses():
    run, port = new_run()
    port.members.add("SilverDragons")
    _to_showdown(run)
    # 大妈的档被砸、阿辉被出卖、茶楼被吓过：老虎这边 4+2+2+1=9，龙这边 4+2(你)=6
    run.state["flags"] += ["ma_smashed", "fai_betrayed", "leaned_on_wing"]
    res = run.choose("Showdown", "dragons", t(3, 21.1))
    assert res["ending"]["id"] == "beaten"
    assert port.turf[("BlackTigers", "TeaHouseRow")] == 8.0


def test_getting_ah_fai_out_needs_trust_and_a_boat():
    run, port = new_run()
    _to_showdown(run)
    run.state["flags"].append("fai_confided")
    friends = next(o for o in run.view(t(3, 21.1))["choice"]["options"] if o["id"] == "friends")
    assert not friends["available"] and "boat" in friends["reason"]
    run.state["counters"]["fai_fare"] = 3
    run.state["flags"].append("promised_lau")
    res = run.choose("Showdown", "friends", t(3, 21.1))
    assert res["ending"]["id"] == "ferry"
    assert any("as you promised her" in ep for ep in res["ending"]["epilogue"])
    assert not any("didn't bring Ah Kit home" in ep for ep in res["ending"]["epilogue"])


def test_lanterns_need_the_merchants_and_end_with_the_street_together():
    run, port = new_run()
    _to_showdown(run)
    run.state["flags"].append("merchants_united")
    assert run.choose("Showdown", "lanterns", t(3, 21.1))["ending"]["id"] == "merchants"


def test_playing_both_sides_needs_both_gangs_no_membership_and_a_secret():
    run, port = new_run()
    _to_showdown(run)
    port.standing_.update({"SilverDragons": 1, "BlackTigers": 1})
    truce = next(o for o in run.view(t(3, 21.1))["choice"]["options"] if o["id"] == "truce")
    assert not truce["available"] and "neither boss knows" in truce["reason"]
    run.state["flags"].append("knows_truth")
    assert run.choose("Showdown", "truce", t(3, 21.1))["ending"]["id"] == "double"


def test_walking_away_with_money_is_not_the_same_as_walking_away_broke():
    for cash, want in ((0, "broke"), (5, "walkaway")):
        run, port = new_run()
        _to_showdown(run)
        port.cash_[ME] = cash
        assert run.choose("Showdown", "walk", t(3, 21.1))["ending"]["id"] == want


def test_collapsing_from_hunger_and_cold_ends_the_run_early():
    run, port = new_run()
    run.tick(t(1, 7))
    port.hp_[ME] = 1
    run.tick(t(1, 8))
    assert run.state["ending"]["id"] == CFG["fail_ending"]
    assert run.tick(t(1, 9)) == []  # 结束了就不再推进


def test_the_view_tells_the_player_what_matters_today():
    run, port = new_run()
    run.tick(t(1, 6.1))
    port.loc[ME] = port.loc["DockerHo"] = "Wharf"
    v = run.view(t(1, 14))
    assert v["needs"][0]["urgent"]  # 下午了还没吃
    ids = {a["id"] for a in v["actions"]}
    assert {"haul", "sign_on"} <= ids
    assert next(a for a in v["actions"] if a["id"] == "sign_on")["reason"] == "haul a couple of loads first"
    assert v["debts"][0]["owed"] == 5 and v["debts"][0]["due"] == "Day 2 22:00"
    assert v["showdown_at"] == "Day 3 21:00"
    both = next(p for p in v["paths"] if p["id"] == "both")
    assert "Silver Dragons +0.0" in both["status"]


def test_the_merchants_only_light_lanterns_for_someone_they_trust():
    run, port = new_run()
    run.tick(t(1, 6.1))
    run.state["flags"].append("merchants_rallying")
    offer_now(run, "WingStand", t(3, 14))
    stand = next(o for o in run.view(t(3, 14))["choice"]["options"] if o["id"] == "stand")
    assert not stand["available"] and "trust 5+" in stand["reason"]
    for npc in ("MrsLau", "BigMa", "MrChow"):
        port.trust_[npc] = 5
    assert run.choose("WingStand", "stand", t(3, 14.2))["ok"]
    assert "merchants_united" in run.state["flags"]


@pytest.mark.parametrize("pick", ["first", "last"])
def test_a_whole_run_plays_through_to_an_ending(pick):
    """三天里每半个游戏小时走一拍，谁来找都当面说上话，每张卡都选（第一个 / 最后一个能选的）。"""
    run, port = new_run()
    port.loc[ME] = "Wharf"
    hour = 6.0
    while not run.state.get("ending") and hour < 24 * 3:
        when = t(1, hour)
        run.tick(when)
        for sid in list(port.sent):
            sc = run.scene(sid)
            run.on_conversation(sc["who"], ME)
        port.sent.clear()
        while run.state["pending"] and not run.state.get("ending"):
            sid = run.state["pending"][0]
            opts = [o for o in run.view(when)["choice"]["options"] if o["available"]]
            assert opts, f"{sid}: no way forward"
            choice = opts[0] if pick == "first" else opts[-1]
            assert run.choose(sid, choice["id"], when)["ok"]
        hour += 0.5
    ending = run.state["ending"]
    assert ending and ending["id"] in {e["id"] for e in CFG["endings"]}
    assert run.state["showdown"]["status"] == "done"
    assert len(run.state["log"]) > 10
    done = {sid for sid, s in run.state["scenes"].items() if s.get("status") == "done"}
    assert {"MaAsks", "FaiConfides", "KitWorries", "LauPleads"} <= done


def test_day_hour_lines_up_with_the_game_clock():
    from routine import format_clock

    assert day_hour(0.0) == (1, 6.0)
    assert format_clock(t(2, 22)).startswith("Day 2 22:00")
    assert format_clock(t(3, 21)).startswith("Day 3 21:00")


# ---------------------------------------------------------------------------
# 和 storyteller 的接口
# ---------------------------------------------------------------------------

def test_pinned_story_threads_are_never_faded_out_by_new_ones():
    from storyteller import MAX_OPEN_THREADS, Storyteller

    st = Storyteller(interval=1.0)
    st.merge_threads([{"id": "BigMasDebt", "title": "Big Ma's debt", "pinned": True}], t=0.0)
    for i in range(MAX_OPEN_THREADS + 2):
        st.merge_threads([{"id": f"Other{i}", "title": f"other {i}"}], t=float(i + 1))
    assert st.thread("BigMasDebt")["status"] == "open"


def test_conversation_hook_reaches_the_arc(monkeypatch):
    """GameLoop.record_conversation → 钩子的 on_conversation（不需要数据库）。"""
    from game_loop import GameLoop

    seen = []

    class Hook:
        def on_tick(self, loop):
            pass

        def on_conversation(self, loop, a, b):
            seen.append((a, b))

    loop = GameLoop.__new__(GameLoop)
    loop.conversations, loop.hooks, loop.storyteller, loop.sim_time, loop.verbose = [], [Hook()], None, 0.0, False
    loop.record_conversation("BigMa", ME, "FishMarket", [{"speaker": "BigMa", "text": "Five dollars."}])
    assert seen == [("BigMa", ME)]


def test_talking_with_the_player_stops_the_clock_until_they_go_quiet(monkeypatch):
    import game_loop
    from game_loop import AgentState, GameLoop

    class Prof:
        def __init__(self, name):
            self.name = name

    loop = GameLoop.__new__(GameLoop)
    loop.hooks, loop.sim_time, loop.tick_count = [], 10.0, 3
    npc, me = AgentState(agent=Prof("BigMa")), AgentState(agent=Prof(ME))
    loop.agents = [npc, me]
    loop._is_player = lambda s: s.agent.name == ME
    clock = [100.0]
    monkeypatch.setattr(game_loop.time, "monotonic", lambda: clock[0])
    assert loop.engage("BigMa", ME, game_loop.PLAYER_REPLY_WAIT)
    assert loop.time_held() == "talking with BigMa"
    res = loop._tick(5.0, auto_plan=False, characters=None, instant=True, include_player=False,
                     max_decisions_per_tick=None)
    assert res["held"] and loop.sim_time == 10.0
    # 玩家走开、一直没关对话框：过了 CHAT_PAUSE_SECONDS 真实秒就不再停表
    clock[0] += game_loop.CHAT_PAUSE_SECONDS + 1
    assert loop.time_held() == ""
    # 关掉对话框：马上放开
    clock[0] += 1
    loop.engage("BigMa", ME, game_loop.PLAYER_REPLY_WAIT)
    assert loop.time_held()
    loop.release("BigMa", ME)
    assert loop.time_held() == ""


def test_holds_time_hook_stops_the_clock():
    from game_loop import GameLoop

    class Hold:
        def on_tick(self, loop):
            raise AssertionError("should not tick while held")

        def holds_time(self, loop):
            return True

    loop = GameLoop.__new__(GameLoop)
    loop.hooks, loop.sim_time, loop.tick_count, loop.agents = [Hold()], 42.0, 7, []
    res = loop._tick(5.0, auto_plan=False, characters=None, instant=True, include_player=False,
                     max_decisions_per_tick=None)
    assert res["held"] and loop.sim_time == 42.0
