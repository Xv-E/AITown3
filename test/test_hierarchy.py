"""两层规划（planner/hierarchy.py）：上层是编译器 schema 去掉"她在哪"、按路程算代价；
借口找缺口（没学会的动作 / 去不了的地方）；下层排除没选中的办法再求一次。用 lab 的快照，不连 Neo4j。"""

from __future__ import annotations

import json
import re

import pytest


STEW = [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}]


# ---------- 接进 goal_planner ----------

# ---------- 计数类目标：上层只迈一步，挑的办法不够就说出来 ----------

@pytest.fixture
def every_pack():
    pytest.importorskip("unified_planning")
    import content

    return content.use_packs(None)


def _village_needing(n, logs=0, tree=0, axe_on_ground=False):
    from test_pddl_compiler import _item, _village

    s = _village()
    s.objects["Site"] = _item("house_site", need_log=n)
    for i in range(3, logs + 1):
        s.objects[f"Log{i}"] = _item("log")
        s.location[f"Log{i}"] = "Forest"
    if tree:
        s.objects["Oak"] = ("Item", {"item_kind": "tree", "portable": False, "logs": tree, "value": 0})
        s.location["Oak"] = "Forest"
    if axe_on_ground:
        s.objects["Axe1"] = _item("axe")
        s.location["Axe1"] = "Forest"
    return s


NEED_NO_LOGS = [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}]


def test_for_a_count_the_upper_level_takes_one_step():
    import hierarchy as h
    from compiler import Snapshot

    snap = Snapshot()
    snap.objects["Site"] = ("Item", {"need_log": 6})
    snap.objects["Kai"] = ("Person", {"coins": 3})
    assert h.one_step(NEED_NO_LOGS, snap, "Kai") == [dict(NEED_NO_LOGS[0], value=5)]
    assert h.one_step([{"op": "prop_gte", "entity": "@self", "prop": "coins", "value": 10}], snap, "Kai")[0]["value"] == 4
    assert h.one_step([{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 5}], snap, "Kai")[0]["value"] == 5


def test_six_logs_are_planned_as_one_by_the_upper_level_and_all_by_the_lower(every_pack):
    import hierarchy as h

    res = h.plan_two_level(_village_needing(6, logs=8), "Kai", NEED_NO_LOGS)
    assert res.success, res.error
    assert [n.split("--n")[0] for n, _ in res.upper].count("use_on--log--site") == 1  # 上层只想一根
    assert [a for a, _ in res.plan].count("use_on") == 6 and len(res.plan) <= 17  # 下层一趟拿完


def test_when_the_picked_way_cant_finish_it_she_is_told_not_rescued(every_pack):
    import hierarchy as h

    # 地上只有两根，另外两根得去砍树；上层只看一步，挑了"捡"
    res = h.plan_two_level(_village_needing(4, tree=3, axe_on_ground=True), "Kai", NEED_NO_LOGS)
    assert not res.success
    # 地上两根就是这个办法能做到的：说出还差多少
    assert [(g.kind, g.what) for g in res.gaps] == [("method", "pick up then use on, enough for 2 of 4")]
    assert "gather_fell_log" in res.excluded  # 排除用的是原名（不是 gather_fell_log--n1 这种档位名）
    assert res.gaps[0].text() == "the way you picked (pick up then use on, enough for 2 of 4) can't get it all done"


def test_plan_mode_hands_it_to_the_agent_instead_of_planning_flat(every_pack, monkeypatch):
    import compiler
    import goal_planner
    import knowledge

    monkeypatch.setitem(every_pack.planning, "hierarchy", "plan")
    monkeypatch.setattr(compiler, "load_snapshot", lambda world: _village_needing(4, tree=3, axe_on_ground=True))
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(omniscient=True))

    class World:
        def run_query(self, q, **k):
            return [{"loc": "Village"}] if "RETURN l.name AS loc" in q else []

    res = goal_planner._plan_compiled(World(), "Kai", NEED_NO_LOGS, {})
    assert not res.success
    assert res.error.startswith("What's missing: the way you picked (pick up then use on, enough for 2 of 4) "
                                "can't get it all done.")
    assert res.gaps == [{"kind": "method", "what": "pick up then use on, enough for 2 of 4"}]
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in res.error)  # 进提示词的话里没有中文的内部报错


# ---------- 下层照上层计划补走路，不再求解 ----------

PLANK = [{"op": "has_item", "person": "@self", "item": "kind:plank"}]


def test_the_lower_level_is_the_upper_plan_with_the_walking_filled_in(every_pack, monkeypatch):
    import hierarchy as h
    import solver
    from test_pddl_compiler import _village

    res = h.plan_two_level(_village(), "Kai", PLANK)
    assert res.success and res.refined, res.error
    assert res.plan == [("move", ["Kai", "Village", "Forest"]), ("pick_up", ["Kai", "kind:log", "Forest"]),
                        ("move", ["Kai", "Forest", "Village"]), ("use_on", ["Kai", "kind:log", "Workshop", "Village", "Village"])]
    assert res.ledger is not None and res.lower_problem
    # 跟按完整 domain 再求一次得到的一样
    monkeypatch.setattr(h, "REFINE", False)
    solver._UP_CACHE.clear()
    solved = h.plan_two_level(_village(), "Kai", PLANK)
    assert solved.success and not solved.refined and solved.plan == res.plan


@pytest.mark.parametrize("engine", ["fd", "enhsp"])
def test_the_lower_level_can_also_leave_the_walking_out(every_pack, monkeypatch, engine):
    import hierarchy as h
    import solver

    # 下层也不排走路（默认）：完整目标按两地的代价查表求，再补走路；跟带 move 求出来的一样短（一趟拿完）。
    # 数量不多交 Fast Downward（本进程翻译），多了交常驻 ENHSP
    monkeypatch.setattr(h, "LOWER_NO_WALK", True)
    monkeypatch.setattr(h, "LOWER_ENGINE", engine)
    solver._UP_CACHE.clear()
    sent = []
    name = "solve_numeric_cheapest" if engine == "enhsp" else "solve_cheapest"
    real = getattr(solver, name)
    monkeypatch.setattr(solver, name, lambda d, p, **k: sent.append(d) or real(d, p, **k))
    res = h.plan_two_level(_village_needing(6, logs=8), "Kai", NEED_NO_LOGS)
    assert res.success and res.refined, res.error
    assert len(sent) == (1 if engine == "enhsp" else 2)  # fd：上层一次、下层一次
    assert all("(:action move" not in d for d in sent)  # 交出去的问题里没有走路
    assert [a for a, _ in res.plan].count("use_on") == 6 and len(res.plan) == 14
    assert [a for a, _ in res.plan].count("move") == 2
    # 办法做不完照样说出来（还差多少也一样算得出）
    solver._UP_CACHE.clear()
    res = h.plan_two_level(_village_needing(4, tree=3, axe_on_ground=True), "Kai", NEED_NO_LOGS)
    assert not res.success and [g.what for g in res.gaps] == ["pick up then use on, enough for 2 of 4"]


def test_a_count_goal_still_has_its_lower_level_solved(every_pack, monkeypatch):
    import hierarchy as h

    # 计数类的目标上层只迈一步，补不出整件事；下层不排走路关掉时：照旧按完整 domain 求一次
    monkeypatch.setattr(h, "LOWER_NO_WALK", False)
    res = h.plan_two_level(_village_needing(6, logs=8), "Kai", NEED_NO_LOGS)
    assert res.success and not res.refined


def test_a_step_that_gets_stuck_has_what_it_needs_planned_in_front_of_it(every_pack):
    import hierarchy as h
    from test_pddl_compiler import _village

    snap = _village()
    compiled, ab, res, _ = h._upper(snap, "Kai", PLANK, set(), None)
    upper = [st for st in res["plan"] if st[0] != h.JUMP]  # 直接过去的那几步不要：走路本来就由下面补
    whole = h._refine(compiled, ab, upper)
    assert whole is not None
    # 上层计划漏了"捡木头"：做木板那一步卡住，单独规划一段（去森林捡一根回来）接在前面
    assert h._refine(compiled, ab, upper[1:]) == whole
    # 最后目标没达成（上层计划只剩捡木头）：也单独补一段
    assert h._refine(compiled, ab, upper[:1]) == whole
    # 单独规划只能用给的动作：不许捡东西就补不出来
    allowed = {"move", "use_on--log--workbench"}
    assert h._refine(compiled, ab, upper[1:], allowed=allowed) is None
    assert h._refine(compiled, ab, [("no_such_action", [])]) is None


# ---------- 上层不走路：两地的代价查表，按上一步在哪算 ----------

def test_travel_table_has_the_cost_between_every_two_places():
    import hierarchy as h
    from compiler import Snapshot

    snap = Snapshot()
    snap.edges["ADJACENT_TO"] = {("A", "B"), ("B", "A"), ("B", "C"), ("C", "B")}
    snap.edges["LOCKED_ADJACENT_TO"] = {("C", "D")}
    table, locked = h.travel_table(snap, ["A", "B", "C", "D", "E"])
    assert table[("A", "A")] == 0 and table[("A", "B")] == 1 and table[("C", "A")] == 2
    assert table[("A", "D")] == 3 + h.DOOR_COST and ("A", "D") in locked
    assert table[("D", "A")] == h.UNREACHABLE and table[("A", "E")] == h.UNREACHABLE


@pytest.mark.parametrize("travel", ["jump", "from"])
def test_the_upper_level_has_no_walking_and_counts_the_way_from_the_last_place(every_pack, monkeypatch, travel):
    import hierarchy as h
    from test_pddl_compiler import _item, _village

    monkeypatch.setattr(h, "TRAVEL", travel)
    snap = _village()
    compiled, ab, res, _ = h._upper(snap, "Kai", PLANK, set(), None)
    assert res["success"] and "(:action move" not in ab.domain and "adjacent-to" not in ab.domain
    steps = [(n.split("--")[0], a) for n, a in res["plan"] if not n.startswith("reach-goal")]
    # 先从 Village 到 Forest 捡木头，再从 Forest 回 Village 做木板
    if travel == "jump":  # 两处之间直接过去一步，代价查表
        assert [(n, a) for n, a in steps if n == h.JUMP] == [(h.JUMP, ["Village", "Forest"]), (h.JUMP, ["Forest", "Village"])]
        assert [n for n, _ in steps if n != h.JUMP] == ["pick_up", "use_on"]
    else:  # 每个动作带上从哪来
        assert [(n, a[-1]) for n, a in steps] == [("pick_up", "Village"), ("use_on", "Forest")]
    # 森林里也有一张工作台：捡完就地做（只算一次路），不再回村子
    snap.objects["Bench2"] = _item("workbench")
    snap.location["Bench2"] = "Forest"
    res = h.plan_two_level(snap, "Kai", PLANK)
    assert res.success and res.refined, res.error
    assert [(n, a[-1]) for n, a in res.plan] == [("move", "Forest"), ("pick_up", "Forest"), ("use_on", "Forest")]
    assert "Bench2" in res.plan[-1][1]


def test_empty_places_dont_blow_up_the_upper_level(every_pack):
    import hierarchy as h

    # 村子到森林中间一条路、路边一堆空地方：代价表还是按整张地图算路程，
    # 但"从哪来、到哪去"只在她停得着的地方（她在的、有东西的）之间取，空地方不用两两展开
    snap = _village_needing(6, logs=8)
    road = ["Village", "R1", "R2", "R3", "Forest"]
    edges = set()
    for a, b in zip(road, road[1:]):
        edges |= {(a, b), (b, a)}
    for i, r in enumerate(road):
        snap.objects.setdefault(r, ("Location", {}))
        for j in range(4):
            snap.objects[f"S{i}_{j}"] = ("Location", {})
            edges |= {(r, f"S{i}_{j}"), (f"S{i}_{j}", r)}
    snap.edges["ADJACENT_TO"] = edges
    compiled, ab, res, _ = h._upper(snap, "Kai", NEED_NO_LOGS, set(), None)
    assert res["success"]
    assert ab.travel[("Village", "Forest")] == 4  # 路程按整张地图
    rows = [ln for ln in ab.problem.splitlines() if "(= (cost-" in ln or "(= (travel-cost" in ln]
    assert rows and not any(re.search(r"\bS\d+_\d+\b", ln) for ln in rows)  # 空地方不进代价表
    assert len(rows) <= 60  # 25 个地点两两展开要上千行
    res = h.plan_two_level(snap, "Kai", NEED_NO_LOGS)
    assert res.success and len(res.plan) == 6 + 6 + 8  # 一趟：走 4 步过去、捡 6 根、走 4 步回来、交 6 根


# ---------- 锁着的门：上层当它走得到，下层单独规划开锁，再接着做 ----------

@pytest.fixture
def diner_pack():
    pytest.importorskip("unified_planning")
    import content

    return content.use_packs(["diner"])


def _locked_vault(key=True):
    from knowledge import filter_snapshot
    from test_door_beliefs import _knows, _vault

    snap = _vault()
    if not key:
        snap.objects.pop("Key1")
        snap.location.pop("Key1")
    return filter_snapshot(snap, "Ada", _knows(VaultDoor=True))


GOLD = [{"op": "has_item", "person": "Ada", "item": "Gold"}]


@pytest.mark.parametrize("refine", [True, False])
def test_behind_a_locked_door_she_fetches_the_key_and_carries_on(diner_pack, monkeypatch, refine):
    import hierarchy as h

    monkeypatch.setattr(h, "REFINE", refine)
    res = h.plan_two_level(_locked_vault(), "Ada", GOLD)
    assert res.success and res.refined == refine, res.error
    # 上层只管拿金子（从 Yard 直接到 Vault）；开锁是下层的事
    assert [st for st in res.upper if st[0] != h.JUMP][0] == ("pick_up", ["Gold", "Vault"])
    assert res.plan == [("pick_up", ["Ada", "Key1", "Yard"]), ("move", ["Ada", "Yard", "Hall"]),
                        ("use_on", ["Ada", "Key1", "VaultDoor", "Hall", "Hall"]), ("move", ["Ada", "Hall", "Vault"]),
                        ("pick_up", ["Ada", "Gold", "Vault"])]


def test_with_no_key_she_is_told_she_cant_get_there(diner_pack):
    import hierarchy as h

    res = h.plan_two_level(_locked_vault(key=False), "Ada", GOLD)
    assert not res.success
    assert [(g.kind, g.what) for g in res.gaps] == [("reach", "Vault")]
    # diagnose（平面规划已经失败）：锁门后面的地方照旧是去不了
    assert [(g.kind, g.what) for g in h.diagnose(_locked_vault(), "Ada", GOLD)] == [("reach", "Vault")]


def test_the_upper_level_tries_without_drop_first_and_still_puts_things_down_when_asked(every_pack):
    import hierarchy as h
    import solver
    from test_pddl_compiler import _village

    assert "drop" in h.UPPER_TRY_WITHOUT
    # 平常不用放下东西：上层的问题里没有 drop（动作少一半多）
    _, ab, res, _ = h._upper(_village(), "Kai", PLANK, set(), None)
    assert res["success"] and "(:action drop" not in ab.domain
    # 目标就是把木头摆到村子里：不带 drop 求不出来，带上再求一次
    solver._UP_CACHE.clear()
    goal = [{"op": "item_at", "entity": "Log1", "location": "Village"}]
    res = h.plan_two_level(_village(), "Kai", goal)
    assert res.success, res.error
    assert [a for a, _ in res.plan] == ["move", "pick_up", "move", "drop"]


# ---------- 一个大一点的镇子（26 个地点，真实内容：餐厅、村子、钓鱼、锁着的金库） ----------

@pytest.mark.parametrize("scenario, steps", [
    ("site needs 6 (2 Sawmill+4 Forest)", 22),  # 计数类：下层不排走路（常驻 ENHSP），一趟两处拿齐
    ("stew pot (pantry + garden)", 9),
    ("gold in locked vault (key at Pier)", 12),  # 锁着的门：拿钥匙、开锁由下层补
])
def test_a_bigger_town_plans_as_short_as_before_and_the_upper_level_stays_small(every_pack, scenario, steps):
    import hierarchy as h
    from big_town import SCENARIOS, town

    name, who, goal, kw = next(sc for sc in SCENARIOS if sc[0] == scenario)
    _, ab, res, _ = h._upper(town(**kw), who, goal, set(), None)
    assert res["success"]
    # 两地的代价只在一个动作上（不是每个动作都按"每两处"展开：那样这里是几千行，上层慢好几倍）
    assert ab.problem.count("(= (") <= 400
    out = h.plan_two_level(town(**kw), who, goal)
    assert out.success, out.error
    assert len(out.plan) == steps


def test_people_no_action_can_use_dont_become_stops_of_the_upper_level(every_pack):
    import hierarchy as h
    from big_town import SCENARIOS, town

    # 炖菜用不着别人：认识的人再多，她们站的地方也不进上层（以前每个人的位置都算停得着的地方，代价表按人数平方涨）
    _, who, goal, kw = next(sc for sc in SCENARIOS if sc[0].startswith("stew"))
    snap = town(**kw)
    places = sorted(n for n, (lab, _) in snap.objects.items() if lab == "Location")
    for i in range(300):
        snap.objects[f"Npc{i}"] = ("Person", {"hp": 100})
        snap.location[f"Npc{i}"] = places[i % len(places)]
    compiled, ab, res, _ = h._upper(snap, who, goal, set(), None)
    assert res["success"]
    assert not any(o.name.startswith("Npc") for o in compiled.compiler.objs.values())
    assert sum(1 for ln in ab.problem.splitlines() if "(= (travel-cost" in ln) <= 60
    out = h.plan_two_level(snap, who, goal)
    assert out.success and len(out.plan) == 9


def test_travel_table_from_a_few_places_only(every_pack):
    import hierarchy as h
    from compiler import Snapshot

    snap = Snapshot()
    snap.edges["ADJACENT_TO"] = {("A", "B"), ("B", "A"), ("B", "C"), ("C", "B")}
    snap.edges["LOCKED_ADJACENT_TO"] = {("C", "D")}
    table, locked = h.travel_table(snap, ["A", "B", "C", "D"], ["A"])
    assert set(table) == {("A", x) for x in "ABCD"}
    assert table[("A", "C")] == 2 and table[("A", "D")] == 3 + h.DOOR_COST and ("A", "D") in locked


# ---------- 近处确定、远处先去看看（horizon） ----------

def _walk_legs(snap, who, goal, horizon, max_legs=6):
    """一段一段规划：计划只到远处那个地方就停（lookahead），粗略地照做（走、捡），到了再规划下一段。"""
    import hierarchy as h

    legs = []
    for _ in range(max_legs):
        r = h.plan_two_level(snap, who, goal, overrides={"horizon": horizon})
        assert r is not None and r.success, r and r.error
        legs.append(r)
        if not r.lookahead:
            return legs
        assert r.plan[-1][1][-1] == r.lookahead and r.later  # 走到那里为止，后面的留着
        for a, args in r.plan:
            if a == "move":
                snap.location[who] = args[-1]
            else:
                assert a == "pick_up", a
                snap.location.pop(args[1], None)
                snap.holder[args[1]] = who
    raise AssertionError("too many legs")


def test_far_away_she_only_walks_there_and_plans_the_rest_on_arrival(every_pack):
    from big_town import SCENARIOS, town

    _, who, goal, kw = next(sc for sc in SCENARIOS if sc[0].startswith("a fish"))
    legs = _walk_legs(town(**kw), who, goal, horizon=2)
    # 鱼竿在 4 跳外的 Alley3：先走过去；到了捡起来，钓鱼的 Pier 又在远处：走过去；到了再钓
    assert [r.lookahead for r in legs] == ["Alley3", "Pier", ""]
    assert all(a == "move" for a, _ in legs[0].plan)
    assert [a for a, _ in legs[2].plan] == ["gather_fish"]
    assert sum(len(r.plan) for r in legs) == 13  # 跟一次排完一样长


def test_a_counting_goal_is_only_cut_before_the_first_far_step(every_pack):
    from big_town import SCENARIOS, town

    _, who, goal, kw = next(sc for sc in SCENARIOS if sc[0].startswith("site needs 6"))
    legs = _walk_legs(town(**kw), who, goal, horizon=2)
    # 到了锯木厂就把剩下的一次排完（两根都拿上），不会每拿一根就往回走
    assert [r.lookahead for r in legs] == ["Sawmill", ""]
    assert sum(len(r.plan) for r in legs) == 22


def test_nearby_or_behind_a_locked_door_it_is_planned_in_one_go(every_pack):
    import hierarchy as h
    from big_town import SCENARIOS, town

    _, who, goal, kw = next(sc for sc in SCENARIOS if sc[0].startswith("gold"))
    # 金库隔着锁着的门，开着的路走不到：照原来一次排完（拿钥匙、开门）
    r = h.plan_two_level(town(**kw), who, goal, overrides={"horizon": 2})
    assert r.success and not r.lookahead and len(r.plan) == 12
    # 视野够大：跟不分远近一样
    _, who, goal, kw = next(sc for sc in SCENARIOS if sc[0].startswith("a fish"))
    r = h.plan_two_level(town(**kw), who, goal, overrides={"horizon": 20})
    assert r.success and not r.lookahead and len(r.plan) == 13
