"""内容 JSON → PDDL 自动编译（不依赖 Neo4j）：手工快照 + 真实规划器求解。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("actions", "planner", "agent"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from compiler import PlanningConfig, Snapshot, compile_pddl  # noqa: E402
from content import apply_archetype, use_packs  # noqa: E402
from solver import solve_pddl  # noqa: E402


def _item(arch: str, **extra):
    spec = apply_archetype({"archetype": arch, **extra})
    props = {
        k: (json.dumps(v) if k in ("effects_on", "accepts_from") else v)
        for k, v in spec.items()
        if k not in ("script", "blueprint", "footprint")
    }
    props.update(((spec.get("script") or {}).get("initial_state") or {}))
    props.update(extra)
    return ("Item", props)


def _village() -> Snapshot:
    snap = Snapshot()
    snap.objects.update(
        Village=("Location", {}),
        Forest=("Location", {}),
        Kai=("Person", {"hp": 100}),
        Oren=("Person", {"hp": 100}),
        Log1=_item("log"),
        Log2=_item("log"),
        Workshop=_item("workbench"),
        Site=_item("house_site", need_log=2),
    )
    snap.edges["ADJACENT_TO"] = {("Village", "Forest"), ("Forest", "Village")}
    snap.location.update(
        Kai="Village", Oren="Village", Log1="Forest", Log2="Forest", Workshop="Village", Site="Village"
    )
    return snap


def _levels(**kw) -> PlanningConfig:
    """数量用档位、计数器展开（经典规划）：看这条路时用。默认是数量按数值（交常驻 ENHSP）。"""
    return PlanningConfig.from_dict({"count_as": "levels", **kw})


def _solve(compiled):
    result = solve_pddl(compiled.domain, compiled.problem, engines=["unified_planning"])
    assert result["success"], result.get("error")
    return result, compiled.decode(result["plan"])


def test_actions_compile_from_requires_and_effects():
    c = compile_pddl(_village(), "Kai", [{"op": "has_item", "person": "@self", "item": "kind:plank"}],
                     config=PlanningConfig())
    assert "(:action move" in c.domain and "(:action pick_up" in c.domain
    assert "(adjacent-to ?from ?to)" in c.domain
    assert "(not (held ?i))" in c.domain
    assert "use_on--log--workbench" in c.domain


def test_relevance_prunes_actions_that_cannot_help():
    c = compile_pddl(_village(), "Kai", [{"op": "has_item", "person": "@self", "item": "kind:plank"}],
                     config=PlanningConfig())
    names = c.action_names()
    assert "attack" not in names and "talk" not in names and "sleep" not in names
    assert "pruned: cannot help reach the goal" in c.report.text()


def test_relevance_keeps_only_what_the_goal_can_use():
    # Kai 拿着斧头，工地缺 4 根木头。以前：捡起来要"东西没被拿着"，于是"吃掉手里的斧头"也算有用（饥饿是数值，
    # 整个问题变成数值的）；交木头要"拿着某样东西"没记类型，于是做矛、装箱也算有用。现在需要按对象收窄。
    snap = _village()
    snap.objects["Site"] = _item("house_site", need_log=4)
    snap.objects["Oak"] = ("Item", {"item_kind": "tree", "portable": False, "logs": 3, "value": 0})
    snap.location["Oak"] = "Forest"
    snap.objects["Axe1"] = _item("axe")
    snap.holder["Axe1"] = "Kai"
    c = compile_pddl(snap, "Kai", [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}],
                     config=_levels())
    names = {n.split("--")[0] for n in c.action_names()}
    # craft_stone_axe 留着没错：砍树要斧头，石斧配方的木料也认 firewood（能捡能砍），多做一把也算一条路
    assert names <= {"move", "pick_up", "drop", "gather_fell_log", "use_on", "craft_stone_axe"}, names
    assert not names & {"craft_spear", "craft_pack_crate", "craft_fishing_rod", "use_item"}, names
    assert ":numeric-fluents" not in c.domain
    _, plan = _solve(c)
    names = [a for a, _ in plan]
    assert names.count("use_on") == 4 and names.count("gather_fell_log") + names.count("pick_up") >= 4


def test_a_count_gets_enough_spawned_things_to_reach_it():
    # 只有一棵能砍 3 根的树、手上一把斧头，工地缺 3 根：平时每种生成物只预留 2 个（rpg 给 log 配的也是 2），
    # 计数类目标要几个就至少给几个，不然规划器以为最多只能砍两根
    snap = _village()
    for k in ("Log1", "Log2"):
        del snap.objects[k]
        del snap.location[k]
    snap.objects["Site"] = _item("house_site", need_log=3)
    snap.objects["Oak"] = ("Item", {"item_kind": "tree", "portable": False, "logs": 3, "value": 0})
    snap.location["Oak"] = "Forest"
    snap.objects["Axe1"] = _item("axe")
    snap.holder["Axe1"] = "Kai"
    # 看的是一个个预留的空位（按数量算时预留池只是一个数）
    c = compile_pddl(snap, "Kai", [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}],
                     config=PlanningConfig.from_dict({"spawn_pool_by": {"log": 2}, "count_items": False}))
    assert len([o for o in c.compiler.objs if o.startswith("new-log")]) == 3
    _, plan = _solve(c)
    assert [a for a, _ in plan].count("gather_fell_log") == 3


def test_planner_errors_are_plain_english():
    from solver import solve_pddl

    cfg = PlanningConfig()
    cfg.count_items = False  # 删掉木头的位置做成没有解（按数量算时没有这两行）
    c = compile_pddl(_village(), "Kai", [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}],
                     config=cfg)
    impossible = c.problem.replace("(located-at Log1 Forest)", "").replace("(located-at Log2 Forest)", "")
    res = solve_pddl(c.domain, impossible, engines=["unified_planning"])
    assert not res["success"] and res["error"] == "no plan found"


def test_crafting_chain_through_spawn_pool():
    c = compile_pddl(_village(), "Kai", [{"op": "has_item", "person": "@self", "item": "kind:plank"}],
                     config=PlanningConfig())
    _, plan = _solve(c)
    assert plan[0] == ("move", ["Kai", "Village", "Forest"])
    assert plan[1][0] == "pick_up"
    assert plan[-1][0] == "use_on" and plan[-1][1][2] == "Workshop"


def test_numeric_goal_delivers_materials():
    # 小计数器（工地还缺几根木头）展开成档位：经典规划，Fast Downward 解，不用 ENHSP
    c = compile_pddl(_village(), "Kai", [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}],
                     config=_levels())
    assert ":numeric-fluents" not in c.domain and "(need_log-n2 Site)" in c.problem
    assert "counter unrolled into levels 0..2" in c.report.text()
    result, plan = _solve(c)
    assert "enhsp" not in result["engine"]
    delivered = [s for s in plan if s[0] == "use_on" and s[1][2] == "Site"]
    assert len(delivered) == 2


def test_numeric_goal_without_unrolling_goes_to_enhsp():
    cfg = PlanningConfig()
    cfg.unroll_counters = False
    c = compile_pddl(_village(), "Kai", [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}],
                     config=cfg)
    assert ":numeric-fluents" in c.domain
    result, plan = _solve(c)
    assert "enhsp" in result["engine"]
    assert len([s for s in plan if s[0] == "use_on" and s[1][2] == "Site"]) == 2


def test_counters_are_unrolled_as_far_as_needed_up_to_a_safety_limit():
    goal = [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}]
    big = _village()
    big.objects["Site"] = _item("house_site", need_log=40)  # 要多少建多少：40 也展开
    assert ":numeric-fluents" not in compile_pddl(big, "Kai", goal, config=_levels()).domain
    huge = _village()
    huge.objects["Site"] = _item("house_site", need_log=60)  # 超过安全上限 max_levels（50）：照旧是数值
    assert ":numeric-fluents" in compile_pddl(huge, "Kai", goal, config=_levels()).domain


def test_spawned_items_decode_to_kind_placeholders():
    goal = [{"op": "prop_lte", "entity": "Site", "prop": "need_plank", "value": 3}]
    c = compile_pddl(_village(), "Kai", goal, config=PlanningConfig())
    _, plan = _solve(c)
    assert plan[-1] == ("use_on", ["Kai", "kind:plank", "Site", "Village", "Village"])


def test_manual_pruning_turns_problem_into_strips():
    cfg = PlanningConfig.from_dict({
        "exclude_actions": ["give", "use_item", "drop", "use_on--*--site", "craft_*", "gather_*", "buy", "sell"],
        "drop_props": ["hp"],
    })
    c = compile_pddl(_village(), "Kai", [{"op": "has_item", "person": "@self", "item": "kind:plank"}], config=cfg)
    assert ":numeric-fluents" not in c.domain
    assert set(c.action_names()) == {"move", "pick_up", "use_on--log--workbench"}
    assert "excluded by planning.json" in c.report.text()
    result, plan = _solve(c)
    assert "enhsp" not in result["engine"]
    assert plan[-1][0] == "use_on"


def test_drop_selectors_and_hand_written_override():
    cfg = PlanningConfig.from_dict({
        "actions": {
            "use_item": {"drop_effects": ["set_prop:mood"]},
            "move": {"pddl": {
                "pre": ["(located-at ?c ?from)", "(adjacent-to ?from ?to)"],
                "eff": ["(not (located-at ?c ?from))", "(located-at ?c ?to)"],
            }},
        },
        "relevance": False,
    })
    c = compile_pddl(_village(), "Kai", [{"op": "person_at", "person": "@self", "location": "Forest"}], config=cfg)
    report = c.report.text()
    assert "effects[6] set_prop: dropped by planning.json" in report  # use_item: the mood effect, after the survival ones
    assert "hand-written PDDL from planning.json" in report
    _, plan = _solve(c)
    assert plan == [("move", ["Kai", "Village", "Forest"])]


PLANK = [{"op": "has_item", "person": "@self", "item": "kind:plank"}]


def test_kinds_become_types_and_actor_becomes_constant():
    cfg = PlanningConfig()
    cfg.count_items = False  # 看的是一件件东西的类型（按数量算时木头就不是一个个参数了）
    c = compile_pddl(_village(), "Kai", PLANK, config=cfg)
    assert "k-log k-plank" in c.domain or ("k-log" in c.domain and "k-plank" in c.domain)
    assert "?tool - k-log" in c.domain
    assert "(has-item Kai ?" in c.domain
    assert "is-me" not in c.domain


def test_monotone_hp_condition_drops_numbers():
    c = compile_pddl(_village(), "Kai", PLANK, config=_levels())
    assert ":numeric-fluents" not in c.domain
    assert "use_item" not in " ".join(c.action_names())


def test_negative_needs_only_for_initially_true_facts():
    names = compile_pddl(_village(), "Kai", PLANK, config=PlanningConfig()).action_names()
    assert "give" not in names and "use_on--log--site" not in names
    relaxed = compile_pddl(_village(), "Kai", PLANK, config=PlanningConfig.from_dict({"negative_needs": "all"}))
    assert "give" in relaxed.action_names()


def test_objects_of_unused_kinds_are_dropped():
    snap = _village()
    for i in range(5):
        snap.objects[f"Flower{i}"] = ("Item", {"item_kind": "flower", "portable": True})
        snap.location[f"Flower{i}"] = "Forest"
    c = compile_pddl(snap, "Kai", PLANK, config=PlanningConfig())
    assert "Flower0" not in c.domain
    assert "dropped 5 of unused kinds" in c.report.text() or "of unused kinds" in c.report.text()
    _solve(c)


def test_max_per_kind_keeps_the_nearest():
    snap = _village()
    snap.objects["Far"] = ("Location", {})
    snap.edges["ADJACENT_TO"] |= {("Forest", "Far"), ("Far", "Forest")}
    snap.objects["LogFar"] = _item("log")
    snap.location["LogFar"] = "Far"
    c = compile_pddl(snap, "Kai", PLANK, config=PlanningConfig.from_dict({"max_per_kind": 2, "count_items": False}))
    assert "LogFar" not in c.domain and "Log1" in c.domain
    # 按数量算时也只算留下的：Forest 两根，Far 没有
    c = compile_pddl(snap, "Kai", PLANK, config=PlanningConfig.from_dict({"max_per_kind": 2}))
    assert "(= (cnt-k-log-at Forest) 2)" in c.problem and "(= (cnt-k-log-at Far) 1)" not in c.problem
    c = compile_pddl(snap, "Kai", PLANK, config=PlanningConfig.from_dict({"max_hops": 1}))
    assert "LogFar" not in c.domain and " Far " not in c.domain


def test_only_the_planning_character_acts():
    c = compile_pddl(_village(), "Oren", [{"op": "has_item", "person": "@self", "item": "kind:log"}],
                     config=PlanningConfig.from_dict({"drop_props": ["hp"]}))
    _, plan = _solve(c)
    assert plan and all(args[0] == "Oren" for _, args in plan)


def _with_ephemeral(snap: Snapshot, item: str, actions) -> Snapshot:
    label, props = snap.objects[item]
    snap.objects[item] = (label, dict(props, ephemeral_actions=json.dumps(actions)))
    return snap


def test_llm_invented_actions_are_planned_with():
    """物品上的声明式临时动作 = 普通 PDDL 动作：规划器能把它串进链里，解码回 interact。"""
    snap = _village()
    snap.objects["Tree"] = ("Item", {"item_kind": "tree", "portable": False, "logs": 2})
    snap.location["Tree"] = "Forest"
    del snap.location["Log1"], snap.location["Log2"]
    del snap.objects["Log1"], snap.objects["Log2"]
    _with_ephemeral(snap, "Tree", [
        {"id": "chop", "requires": [{"op": "prop_gte", "entity": "@target", "prop": "logs", "value": 1}],
         "effects": [{"op": "spawn_item", "archetype": "log", "held_by": "@actor"},
                     {"op": "add_prop", "entity": "@target", "prop": "logs", "delta": -1}]},
        {"id": "old_style", "cypher": "MATCH (n) RETURN n"},
    ])
    c = compile_pddl(snap, "Kai", [{"op": "has_item", "person": "@self", "item": "kind:plank"}],
                     config=PlanningConfig())
    assert "interact--Tree--chop" in c.domain
    assert "legacy Cypher" in c.report.text()
    _, plan = _solve(c)
    assert ("interact", ["Kai", "Tree", "chop"]) in plan
    assert plan[-1][0] == "use_on"


def test_unchanging_ground_conditions_are_folded_away():
    """全常量、且没有动作会改的条件编译期求值（ENHSP 会把它误判成无解）。"""
    snap = _village()
    snap.objects["Kai"] = ("Person", dict(snap.objects["Kai"][1], mood="calm"))
    snap.objects["Tree"] = ("Item", {"item_kind": "tree", "portable": False})
    snap.location["Tree"] = "Village"
    _with_ephemeral(snap, "Tree", [
        {"id": "hug", "requires": [{"op": "prop_eq", "entity": "@actor", "label": "Person",
                                    "prop": "mood", "value": "calm"}],
         "effects": [{"op": "set_prop", "entity": "@target", "prop": "hugged", "value": True}]},
    ])
    goal = [{"op": "prop_eq", "entity": "Tree", "prop": "hugged", "value": True}]
    c = compile_pddl(snap, "Kai", goal, config=PlanningConfig())
    assert "mood-is" not in c.domain.split("(:action interact")[1]
    _, plan = _solve(c)
    assert plan == [("interact", ["Kai", "Tree", "hug"])]


# ----- RPG systems: gathering, crafting, trading are planned like any other action

def _camp() -> Snapshot:
    # 和 adventurer_town 一样只加载 rpg 包（及其依赖）。全部包一起加载时 homestead 把
    # firewood 改成 item_kind=firewood，就不再是石斧配方要的 wood 了；没有世界同时用这两个包。
    # conftest 的 default_content_packs 在测试结束后换回默认。
    use_packs(["rpg"])
    snap = Snapshot()
    snap.objects.update(
        Forest=("Location", {}),
        River=("Location", {}),
        Kai=("Person", {"hp": 100, "coins": 0}),
        Reed=("Person", {"hp": 100, "coins": 30, "trader": True}),
        Rock=_item("rock_outcrop"),
        Oak=("Item", {"item_kind": "tree", "portable": False, "logs": 3, "value": 0}),
        Stick=_item("firewood"),
    )
    snap.edges["ADJACENT_TO"] = {("Forest", "River"), ("River", "Forest")}
    snap.location.update(Kai="Forest", Reed="River", Rock="Forest", Oak="Forest", Stick="Forest")
    return snap


def test_an_npc_gathers_and_crafts_a_tool_it_needs():
    c = compile_pddl(_camp(), "Kai", [{"op": "has_item", "person": "@self", "item": "kind:axe"}],
                     config=PlanningConfig())
    _, plan = _solve(c)
    names = [a for a, _ in plan]
    assert "gather_collect_stone" in names and "craft_stone_axe" in names, plan
    assert names.index("gather_collect_stone") < names.index("craft_stone_axe")


def test_a_log_needs_an_axe_first():
    c = compile_pddl(_camp(), "Kai", [{"op": "has_item", "person": "@self", "item": "kind:log"}],
                     config=PlanningConfig())
    _, plan = _solve(c)
    names = [a for a, _ in plan]
    assert names.index("craft_stone_axe") < names.index("gather_fell_log"), plan


def test_with_coins_buying_is_a_way_to_get_things():
    """买是规则说的一笔（Reed 挂着卖斧子）：规划动作 = 到河边、付 8、手上多一把斧子；带钱规划时钱够才行。"""
    from rule_facts import deals_for

    snap = _camp()
    del snap.objects["Rock"], snap.objects["Stick"]
    snap.location.pop("Rock"), snap.location.pop("Stick")
    snap.objects["Kai"] = ("Person", {"hp": 100, "coins": 20})
    snap.objects["Axe1"] = _item("axe", price=8)
    snap.holder["Axe1"] = "Reed"
    deals = deals_for(snap, "Kai", offers=[("Reed", "axe")])
    assert [d["name"] for d in deals] == ["deal--Reed--kind_axe", "await--deal--Reed--kind_axe"]
    want = [{"op": "has_item", "person": "@self", "item": "kind:axe"}]
    c = compile_pddl(snap, "Kai", want, config=PlanningConfig(extra_actions=deals))
    _, plan = _solve(c)
    assert plan == [("move", ["Kai", "Forest", "River"]),
                    ("deal", ["Kai", "Reed", '[{"item":"kind:axe","op":"has_item","person":"Kai"}]', "8"]),
                    ("await_deal", ["Kai", "Reed", '[{"item":"kind:axe","op":"has_item","person":"Kai"}]'])], plan
    assert "(>= (coins kai) 8)" in c.domain.lower()
    snap.objects["Kai"] = ("Person", {"hp": 100, "coins": 5})
    c = compile_pddl(snap, "Kai", want, config=PlanningConfig(extra_actions=deals))
    assert not solve_pddl(c.domain, c.problem, engines=["unified_planning"])["success"], "5 coins don't buy it"


def test_an_npc_walks_over_to_propose_an_alliance():
    snap = _camp()
    want = [{"op": "has_rel", "a": "@self", "b": "Reed", "rel": "ALLY", "a_label": "Person", "b_label": "Person",
             "directed": True}]
    c = compile_pddl(snap, "Kai", want, config=PlanningConfig())
    _, plan = _solve(c)
    assert plan[0] == ("move", ["Kai", "Forest", "River"]), plan
    assert plan[-1] == ("propose_alliance", ["Kai", "Reed", "River"]), plan
    assert "holds" in c.report.text(), "whether they agree (a rule) is only known face to face"


# ---------- 一模一样的东西按数量算 ----------

def _logs_needed(need, ground, tree=0, axe=False):
    snap = _village()
    for k in ("Log1", "Log2"):
        del snap.objects[k]
        del snap.location[k]
    snap.objects["Site"] = _item("house_site", need_log=need)
    for i in range(1, ground + 1):
        snap.objects[f"Log{i}"] = _item("log")
        snap.location[f"Log{i}"] = "Forest"
    if tree:
        snap.objects["Oak"] = ("Item", {"item_kind": "tree", "portable": False, "logs": tree, "value": 0})
        snap.location["Oak"] = "Forest"
    if axe:
        snap.objects["Axe1"] = _item("axe")
        snap.holder["Axe1"] = "Kai"
    return snap


NO_LOGS_NEEDED = [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}]


def test_alike_items_are_counted_not_listed():
    # 14 根一样的木头、要交 12 根：一根根算时 20 秒都解不出（先捡哪根的组合太多），按数量算一秒内
    c = compile_pddl(_logs_needed(12, 14), "Kai", NO_LOGS_NEEDED, config=PlanningConfig())
    assert "(= (cnt-k-log-at Forest) 14)" in c.problem and "Log1" not in c.problem  # 有几根算几根，数量就是数值
    lv = compile_pddl(_logs_needed(12, 14), "Kai", NO_LOGS_NEEDED, config=_levels())
    assert "(cnt-k-log-at Forest n14)" in lv.problem and "(succ n13 n14)" in lv.problem and "n15" not in lv.problem
    assert "interchangeable items counted instead of listed" in c.report.text()
    _, plan = _solve(c)
    names = [a for a, _ in plan]
    assert names.count("use_on") == 12 and names.count("pick_up") == 12
    assert all(args[1] == "kind:log" for a, args in plan if a in ("pick_up", "use_on"))


def test_a_stack_counts_as_many_as_it_holds():
    # 一叠（count，agent/stacks.py；先给钞票用）：一个节点算 count 件，少于 count_min 个节点也按数量算
    snap = _logs_needed(12, 0)
    snap.objects["Logs"] = _item("log", count=14)
    snap.location["Logs"] = "Forest"
    c = compile_pddl(snap, "Kai", NO_LOGS_NEEDED, config=PlanningConfig())
    assert "(= (cnt-k-log-at Forest) 14)" in c.problem and "Logs" not in c.problem
    assert "interchangeable items counted" in c.report.text()


def test_a_counted_tool_is_only_needed_not_used_up():
    c = compile_pddl(_logs_needed(4, 1, tree=3, axe=True), "Kai", NO_LOGS_NEEDED, config=PlanningConfig())
    _, plan = _solve(c)
    fell = [args for a, args in plan if a == "gather_fell_log"]
    assert len(fell) == 3 and all(args[2] == "kind:axe" for args in fell)  # 斧头砍三次还在
    assert [a for a, _ in plan].count("use_on") == 4


def test_a_count_bigger_than_the_kind_cap_still_sees_enough_items():
    # 每类只留最近 12 件（max_per_kind），但工地缺 20 根：以前只看得到 12 根，以为做不到
    c = compile_pddl(_logs_needed(20, 25), "Kai", NO_LOGS_NEEDED, config=PlanningConfig.from_dict({"max_per_kind": 12}))
    assert "(= (cnt-k-log-at Forest) 20)" in c.problem
    _, plan = _solve(c)
    assert [a for a, _ in plan].count("use_on") == 20


def test_counting_can_be_turned_off():
    cfg = PlanningConfig()
    cfg.count_items = False
    c = compile_pddl(_logs_needed(2, 3), "Kai", NO_LOGS_NEEDED, config=cfg)
    assert "(located-at Log1 Forest)" in c.problem and "cnt-" not in c.problem


# ---------- 合约用的：某类至少几件、让条件成立的效果（achieve） ----------

def _deal(name, effects, requires=()):
    return {"name": name, "params": [{"name": "c", "type": "Person", "source": "self"}], "requires": list(requires),
            "effects": effects, "decode_as": {"action": "deal", "args": ["@c", name]}}


def test_a_goal_can_ask_for_several_of_a_kind_even_for_someone_else():
    snap = _camp()
    for n in ("F1", "F2"):
        snap.objects[n] = _item("firewood")
        snap.location[n] = "Forest"
    c = compile_pddl(snap, "Kai", [{"op": "has_item", "person": "Reed", "item": "kind:firewood", "count": 2}],
                     config=PlanningConfig())
    _, plan = _solve(c)
    assert [a for a, _ in plan].count("give") == 2 and plan[0][0] == "pick_up", plan


def test_achieve_turns_what_someone_promises_into_planning_effects():
    from compiler import Unsupported, achieve_ops

    snap = _camp()
    snap.objects["Note1"] = _item("firewood")
    snap.holder["Note1"] = "Kai"
    carry = _deal("carry", [{"op": "achieve", "conditions": [{"op": "has_item", "person": "Reed", "item": "Note1"}]}],
                  [{"op": "person_at", "person": "@c", "location": "Forest"}])
    c = compile_pddl(snap, "Kai", [{"op": "has_item", "person": "Reed", "item": "Note1"}],
                     config=PlanningConfig(extra_actions=[carry]))
    assert _solve(c)[1] == [("deal", ["Kai", "carry"])], "someone else walks it over"
    two = _deal("two", [{"op": "achieve", "conditions": [
        {"op": "has_item", "person": "@c", "item": "kind:axe", "count": 2}]}])
    c = compile_pddl(snap, "Kai", [{"op": "has_item", "person": "@self", "item": "kind:axe", "count": 2}],
                     config=PlanningConfig(extra_actions=[two]))
    assert _solve(c)[1] == [("deal", ["Kai", "two"])]
    either = {"op": "any", "of": [{"op": "has_item", "person": "@c", "item": "kind:axe"},
                                  {"op": "item_at", "entity": "Rock", "location": "River"}]}
    assert len(achieve_ops([either])) == 2, "one action per way it could come true"
    try:
        achieve_ops([{"op": "money_gte", "person": "@c", "value": 3}])
    except Unsupported:
        pass
    else:
        raise AssertionError("money_gte has no effect form")
