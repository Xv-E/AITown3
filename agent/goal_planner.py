"""
目标规划器 — 将 LLM 目标转为 PDDL 计划或规则计划。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from goal_to_pddl import GoalToPDDLConverter
from registry import act
from trace_util import record_trace

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

PlanStep = Tuple[str, List[str]]


@dataclass
class PlanResult:
    success: bool
    plan: List[PlanStep] = field(default_factory=list)
    engine: str = ""
    error: Optional[str] = None
    goal_facts: List[str] = field(default_factory=list)
    used_rule_based: bool = False
    domain_str: str = ""
    problem_str: str = ""
    # 缺的那几环，一种形状：{"kind", "what"}，能直接去补的再带 "next"（要去做的目标）。
    #   learn / stew，reach / Cottage，unread / Cookbook（每件一条），money / 6（差几枚，next = 有偿委托）
    gaps: List[Dict[str, Any]] = field(default_factory=list)
    # 换了目标才做得成（点名的那件弄不到，换成同类随便一件 kind:<种类>）：新的 target_entity，
    # 采纳这个计划的人（goal_feasibility.assess_goal）把目标也改过去，办成没有按新的算
    retarget: str = ""
    # 这个计划的得失（planner/ledger.py 的 Ledger：交出 / 用掉 / 得到的东西 + 付出 / 收进的钱、几步）；
    # 编译 PDDL 规划出来的才有，规则规划的是 None
    ledger: Optional[Any] = None
    # 只排到走到远处时（engine 以 LOOK 结尾）：到了以后大致还要做什么
    outline: List[str] = field(default_factory=list)
    # 记得的东西太多，只拿了跟目标有关的一部分来规划（agent/coarse.py narrow）
    narrowed: bool = False


def _get_person_location(world: "Neo4jWorld", person: str) -> Optional[str]:
    rows = world.run_query(
        "MATCH (p:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS loc LIMIT 1",
        n=person,
    )
    return rows[0]["loc"] if rows else None


def _get_entity_location(world: "Neo4jWorld", label: str, name: str) -> Optional[str]:
    if label == "Person":
        return _get_person_location(world, name)
    rows = world.run_query(
        f"MATCH (e:{label} {{name: $n}})-[:LOCATED_AT]->(l:Location) RETURN l.name AS loc LIMIT 1",
        n=name,
    )
    return rows[0]["loc"] if rows else None


def _item_pickability(world: "Neo4jWorld", item: str) -> Tuple[bool, str, Optional[str]]:
    rows = world.run_query(
        "MATCH (p:Person)-[:HAS_ITEM]->(i:Item {name: $n}) RETURN p.name AS holder LIMIT 1",
        n=item,
    )
    if rows and rows[0].get("holder"):
        return False, f"{item} is held by {rows[0]['holder']}", None

    meta = world.run_query(
        """
        MATCH (i:Item {name: $n})
        RETURN coalesce(i.item_kind, '') AS kind, coalesce(i.portable, true) AS portable
        LIMIT 1
        """,
        n=item,
    )
    if meta:
        kind = str(meta[0].get("kind") or "").lower()
        portable = meta[0].get("portable")
        if kind == "door" or portable is False:
            return False, f"{item} is not pickable", None

    item_loc = _get_entity_location(world, "Item", item)
    if item_loc:
        return True, "", item_loc

    boxes = world.run_query(
        "MATCH (b:Item)-[:CONTAINS]->(i:Item {name: $n}) RETURN b.name AS box LIMIT 1",
        n=item,
    )
    if boxes and boxes[0].get("box"):
        return False, f"{item} is in {boxes[0]['box']}; it has to be taken out, not picked up", None

    rows = world.run_query(
        "MATCH (p:Person)-[:OWNS]->(i:Item {name: $n}) RETURN p.name AS owner LIMIT 1",
        n=item,
    )
    if rows and rows[0].get("owner"):
        return False, f"{item} is not on the ground ({rows[0]['owner']} owns it); cannot pick up", None
    return False, f"{item} is not at any location; cannot pick up", None


def _plan_collect_item(
    world: "Neo4jWorld",
    character: str,
    item: str,
) -> PlanResult:
    from pddl import build_pathfinding_pddl
    from solver import solve_pddl

    held = world.run_query(
        "MATCH (p:Person {name: $c})-[:HAS_ITEM]->(i:Item {name: $i}) RETURN i.name AS n",
        c=character,
        i=item,
    )
    if held:
        return PlanResult(success=True, plan=[], engine="rule:collect", used_rule_based=True)

    from knowledge import load_knowledge

    # 点了名不等于知道在哪：她不知道的照实说不知道（真实位置、在谁手上都不透露），
    # 以为在别处的也不走这条，后面按她以为的排
    know = load_knowledge(world, character)
    if not know.omniscient and item not in know.items:
        return PlanResult(success=False, error=_as_far_as_known(f"you don't know where {item} is"),
                          used_rule_based=True)
    ok, reason, item_loc = _item_pickability(world, item)
    if not know.omniscient and " is held by " in reason and not reason.endswith(f" {know.items[item][1]}"):
        reason = _as_far_as_known(f"{item} may not be where you think")  # 在谁手上她没看见：不说
    if not ok or item_loc is None:
        return PlanResult(success=False, error=reason, used_rule_based=True)
    if not know.omniscient and know.items[item][0] != item_loc:
        return PlanResult(success=False, error=_as_far_as_known(f"{item} may not be where you think"),
                          used_rule_based=True)

    cur = _get_person_location(world, character)
    plan: List[PlanStep] = []

    domain_str = ""
    problem_str = ""
    if cur != item_loc:
        domain_str, problem_str = build_pathfinding_pddl(world, character, item_loc)
        # 纯寻路优先 BFS，避免 Fast Downward 挂起导致无 PDDL 日志、角色卡住
        result = solve_pddl(domain_str, problem_str, engines=["bfs"])
        if not result["success"]:
            return PlanResult(
                success=False,
                error=result.get("error", "Pathfinding to item location failed"),
                used_rule_based=True,
            )
        plan.extend(result["plan"])

    plan.append((act("take"), [character, item, item_loc]))
    return PlanResult(
        success=True,
        plan=plan,
        engine="rule:collect",
        used_rule_based=True,
        domain_str=domain_str,
        problem_str=problem_str,
    )


def _end_location(plan: List[PlanStep], start: Optional[str]) -> Optional[str]:
    """计划走完时人在哪：最后一步移动的终点；没移动就还在原地。"""
    travel = act("travel")
    loc = start
    for name, args in plan:
        if name == travel and args:
            loc = args[-1]
    return loc


def _wanted_change(goal_data: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """目标里写的「想让它的哪个属性往哪边变」（物品告警给的），没有就是 None。"""
    want = (goal_data or {}).get("wants") or {}
    prop, direction = str(want.get("prop") or ""), str(want.get("dir") or "")
    return (prop, direction) if prop and direction in ("up", "down", "set") else None


def _same_kind_instead(
    world: "Neo4jWorld",
    character: str,
    target: str,
    goal_data: Optional[Dict[str, Any]],
    *,
    engines: Optional[List[str]] = None,
    buf: Optional[Dict[str, str]] = None,
) -> Optional[PlanResult]:
    """点名要的那件弄不到（在别人手上、根本没见过），而它跟同类的一模一样（agent/alike.py）：
    换成「这类随便一件」——储藏柜里的、摊上卖的、现摘的。Marta 要 Produce3（在 Oskar 手上）卡了半天，
    储藏柜里明明有两筐。独一份的东西（只开一扇门的钥匙）不换。返回成了的计划，换不了 / 也弄不到是 None。"""
    from alike import interchangeable, kind_ref

    kind = interchangeable(world).get(target)
    if not kind:
        return None
    data = dict(goal_data or {})
    data["target_entity"] = kind_ref(kind)
    data["instead_of"] = target
    got = _plan_for_goal_impl(world, character, data, engines=engines, pddl_buf=buf)
    if not got.success:
        return None
    got.retarget = kind_ref(kind)
    return got


def _with_alert_wants(world: "Neo4jWorld", target: str, goal_data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """「对 X 用点什么」没说要往哪边变（大模型挑的目标常这样），而 X 正在告警：照告警要的方向来。
    不然手上随便哪件能用的都行 — 老板想补柜台，结果掏一张钞票自己买走一碗，越补越空。"""
    data = dict(goal_data or {})
    if _wanted_change(data) is not None:
        return data
    try:
        from item_scripts import alert_wants

        want = alert_wants(world, target)
    except Exception:  # noqa: BLE001
        want = None
    if want:
        data["wants"] = want
    return data


def _plan_use_on_compiled(
    world: "Neo4jWorld",
    character: str,
    target: str,
    prefer_kind: str,
    buf: Dict[str, str],
    goal_data: Optional[Dict[str, Any]] = None,
    *,
    max_tools: int = 3,
) -> PlanResult:
    """规则链拿不到工具时：编译 PDDL 规划「手上有这件工具」（箱子里取、买、采集、做都算），
    再接上规则链的「走到目标处 + use_on」。use_on 的效果各式各样，不必写成 PDDL 目标。"""
    from item_chain import ChainPlanner, load_world_view, parse_kind_ref, tool_options

    view = load_world_view(world, viewer=character)
    options = tool_options(view, target, prefer_kind, _wanted_change(goal_data))
    if not options:
        return PlanResult(success=False, error=f"Nothing can be used on {target}")
    errors: List[str] = []
    for ref in options[:max_tools]:
        got = _plan_compiled(world, character, [{"op": "has_item", "person": "@self", "item": ref}], buf, goal_data)
        if not got.success:
            errors.append(f"{ref}: {got.error}")
            continue
        if got.engine.endswith(LOOK):
            return got  # 先去远处看看：到了整件事（拿到再用）重新规划，后面那段不接
        tail = ChainPlanner(view, character)
        tail.loc = _end_location(list(got.plan), tail.loc)
        tail.held.append((ref, parse_kind_ref(ref) or view.kind_of(ref)))
        if not tail.use_on(ref, target, 0):
            errors.append(f"{ref}: {tail.error}")
            continue
        return PlanResult(
            success=True,
            plan=list(got.plan) + tail.steps,
            engine=f"{got.engine}+rule:use-on",
            domain_str=got.domain_str,
            problem_str=got.problem_str,
        )
    return PlanResult(success=False, error="; ".join(errors) or f"No usable tool for {target}")


def _plan_interact_with(
    world: "Neo4jWorld",
    character: str,
    target: str,
    *,
    interact_action: Optional[str] = None,
) -> PlanResult:
    """寻路到脚本机关 + interact(具体临时 action id，缺省才 auto)。"""
    try:
        from item_interact import (
            FORCE_MOCK,
            ensure_ephemeral_actions,
            interaction_success,
            is_interactive_item,
        )
    except Exception:
        return PlanResult(success=False, error="item_interact unavailable", used_rule_based=True)

    if not is_interactive_item(world, target):
        return PlanResult(
            success=False,
            error=f"{target} has no interactive script",
            used_rule_based=True,
        )

    option = (interact_action or "").strip()
    # 绑定了具体临时 action：视为一次性步骤，不因 puzzle solved 提前空计划
    if not option and interaction_success(world, target):
        return PlanResult(success=True, plan=[], engine="rule:interact-done", used_rule_based=True)

    # 若指定了 id，确保已合成；校验 id 存在
    if option and option not in ("auto", "_", "-"):
        try:
            actions = ensure_ephemeral_actions(
                world, character, target, force_mock=bool(FORCE_MOCK)
            )
            ids = {getattr(a, "id", "") for a in actions}
            if option not in ids:
                from item_scripts import match_action

                hit = match_action([(a.id, a.label) for a in actions], option)
                if hit:
                    option = hit
                else:
                    return PlanResult(
                        success=False,
                        error=f"{target} has no ephemeral action '{option}' (available: {sorted(ids)})",
                        used_rule_based=True,
                    )
            # 声明式动作自己的条件现在就不满足（走过去也没用）：别把做不了的目标交给执行
            from ephemeral_action_dsl import check_requires, find_action

            chosen = find_action(actions, option)
            if chosen is not None:
                ok, why = check_requires(world, chosen, actor=character, target=target)
                if not ok:
                    return PlanResult(
                        success=False,
                        error=f"Cannot {option} {target}: {why}",
                        used_rule_based=True,
                    )
        except Exception as e:
            return PlanResult(
                success=False,
                error=f"Failed to load ephemeral actions: {e}",
                used_rule_based=True,
            )
    else:
        option = "auto"

    target_loc = _get_entity_location(world, "Item", target)
    if not target_loc:
        return PlanResult(success=False, error=f"{target} is not at any location", used_rule_based=True)

    cur = _get_person_location(world, character)
    plan: List[PlanStep] = []
    domain_str = ""
    problem_str = ""
    if cur != target_loc:
        from pddl import build_pathfinding_pddl
        from solver import solve_pddl

        domain_str, problem_str = build_pathfinding_pddl(world, character, target_loc)
        result = solve_pddl(domain_str, problem_str, engines=["bfs"])
        if not result["success"]:
            return PlanResult(
                success=False,
                error=result.get("error", "Pathfinding to mechanism failed"),
                used_rule_based=True,
            )
        plan.extend(result["plan"])

    plan.append(("interact", [character, target, option]))
    return PlanResult(
        success=True,
        plan=plan,
        engine=f"rule:interact:{option}",
        used_rule_based=True,
        domain_str=domain_str,
        problem_str=problem_str,
    )


def _plan_defeat_enemy(
    world: "Neo4jWorld",
    character: str,
    target: str,
) -> PlanResult:
    """规则计划：寻路到目标 + attack。"""
    from pddl import build_pathfinding_pddl
    from solver import solve_pddl

    target_loc = _get_entity_location(world, "Person", target)
    if target_loc is None:
        return PlanResult(success=False, error=f"Cannot find location of {target}", used_rule_based=True)

    cur = _get_person_location(world, character)
    plan: List[PlanStep] = []

    if cur != target_loc:
        domain, problem = build_pathfinding_pddl(world, character, target_loc)
        result = solve_pddl(domain, problem, engines=["bfs"])
        if not result["success"]:
            return PlanResult(
                success=False,
                error=result.get("error", "Pathfinding failed"),
                used_rule_based=True,
            )
        plan.extend(result["plan"])

    plan.append((act("attack"), [character, target, target_loc]))
    return PlanResult(success=True, plan=plan, engine="rule:defeat", used_rule_based=True)


def _already_knows(world: "Neo4jWorld", a: str, b: str) -> bool:
    rows = world.run_query(
        "MATCH (x:Person {name: $a})-[:REGARD]->(y:Person {name: $b}) RETURN y.name AS n LIMIT 1",  # 有档案 = 认识
        a=a,
        b=b,
    )
    return bool(rows)


def _plan_gain_information(
    world: "Neo4jWorld",
    character: str,
    target: Optional[str],
    about: str = "",
    sure: bool = False,
) -> PlanResult:
    """规则计划：寻路到目标角色 + talk（避免 PDDL 将 talk 绑定为同一人）。
    去她以为他在的地方找，不看他真的在哪；不知道他在哪就是一环缺口：去问谁、去哪找（leads.py）。
    about：顺着线索去打听一样东西。sure：交代她去的（剧情、日程），没印象时按实际的地方。"""
    from pddl import build_pathfinding_pddl
    from solver import solve_pddl

    persons = [p for p in world.list_entities("Person") if p != character]

    if not target:
        from inner_life import is_player_name, knows_player

        # 自己挑人聊：不去找还不认识的玩家（玩家想聊会自己过来）
        persons = [p for p in persons if not is_player_name(world, p) or knows_player(world, character, p)]
        persons = [p for p in persons if _believed_at(world, character, p)] or persons  # 先挑知道在哪的
        for p in persons:
            if not _already_knows(world, character, p):
                target = p
                break
        if not target and persons:
            target = persons[0]

    if not target:
        return PlanResult(success=False, error="Gain information requires a conversation target", used_rule_based=True)

    if target == character:
        return PlanResult(success=False, error="Cannot talk to yourself for information", used_rule_based=True)

    locations = world.list_entities("Location") or []
    if target in locations:
        cur = _get_person_location(world, character)
        if cur == target:
            return PlanResult(success=True, plan=[], engine="rule:gain-info", used_rule_based=True)
        domain, problem = build_pathfinding_pddl(world, character, target)
        result = solve_pddl(domain, problem, engines=["bfs"])
        if not result["success"]:
            return PlanResult(success=False, error=result.get("error", "Pathfinding failed"), used_rule_based=True)
        return PlanResult(success=True, plan=result["plan"], engine="rule:gain-info", used_rule_based=True)

    if target not in persons:
        return PlanResult(success=False, error=f"Unknown conversation target: {target}", used_rule_based=True)

    # 相识（有关系档案）≠已问到线索；仍可再次 talk
    target_loc = _get_entity_location(world, "Person", target)
    if target_loc is None:
        return PlanResult(success=False, error=f"Cannot find location of {target}", used_rule_based=True)

    cur = _get_person_location(world, character)
    if target_loc != cur:  # 就在眼前的不用想
        at = _believed_at(world, character, target)
        if not at and not sure:
            return PlanResult(success=False, error=f"You don't know where {target} is now", used_rule_based=True,
                              gaps=[] if about else _node_leads(world, character, target))
        target_loc = at or target_loc
    plan: List[PlanStep] = []

    domain_str = ""
    problem_str = ""
    if cur != target_loc:
        domain_str, problem_str = build_pathfinding_pddl(world, character, target_loc)
        result = solve_pddl(domain_str, problem_str, engines=["bfs"])
        if not result["success"]:
            return PlanResult(
                success=False,
                error=result.get("error", "Pathfinding to conversation target failed"),
                used_rule_based=True,
            )
        plan.extend(result["plan"])

    plan.append((act("converse"), [character, target, target_loc]))
    return PlanResult(
        success=True,
        plan=plan,
        engine="rule:gain-info",
        used_rule_based=True,
        domain_str=domain_str,
        problem_str=problem_str,
    )


def _believed_at(world: "Neo4jWorld", character: str, who: str) -> str:
    """她以为 who 在哪；没印象、或去找过不在，是 ""。"""
    try:
        import leads

        return leads.whereabouts(world, character, who)[1]
    except Exception:  # noqa: BLE001
        return _get_entity_location(world, "Person", who) or ""


def _node_leads(world: "Neo4jWorld", character: str, name: str) -> List[Dict[str, Any]]:
    """不知道图里这个节点（人、地方……）在哪：去问谁、去哪看。"""
    try:
        import leads
        from combat import now as _now

        return leads.gaps(world, character, [leads.node(name)], now=_now(world))
    except Exception:  # noqa: BLE001
        logger.debug("node leads failed", exc_info=True)
        return []


def _plan_to_know(world: "Neo4jWorld", character: str, cond: Dict[str, Any], *, engines: Any, buf: Dict[str, str]) -> PlanResult:
    """想多知道一点 cond["about"]：写着字的就去读；别的排不出步骤，缺口里给去问谁、去哪看、有什么没读。"""
    from graph_ops import check_condition
    from knowledge import writings

    about = str(cond["about"])
    if check_condition(world, dict(cond, person=character), {})[0]:
        return PlanResult(success=True, plan=[], engine="satisfied")
    if (writings(world, character, [about]).get(about) or {}).get("unread"):
        return _plan_for_goal_impl(world, character, {"goal": "Perform action", "target_entity": "read", "args": [about]},
                                   engines=engines, pddl_buf=buf)
    return PlanResult(success=False, error=f"nothing new about {about} yet",
                      gaps=_with_unread(world, character, _node_leads(world, character, about)))


def _never_heard_of(world: "Neo4jWorld", character: str, place: str) -> bool:
    try:
        import leads

        x = leads.place_of(world, character, place)
        return bool(x) and not x["known"]
    except Exception:  # noqa: BLE001
        return False


# 别人 / 日程 / 剧情交代她去的：去哪、找谁都说清楚了
SENT = frozenset({"story", "routine", "social_interrupt", "survival", "fire_emergency", "item_script", "shop"})


def _visited_locations(world: "Neo4jWorld", character: str) -> set:
    rows = world.run_query(
        "MATCH (p:Person {name: $n})-[:VISITED]->(l:Location) RETURN l.name AS loc",
        n=character,
    )
    return {r["loc"] for r in rows if r.get("loc")}


def _suggest_location(
    world: "Neo4jWorld",
    character: str,
    *,
    explore: bool = False,
) -> Optional[str]:
    """从图中选取默认地点（无硬编码别名）。"""
    locations = world.list_entities("Location") or []
    if not locations:
        return None
    cur = _get_person_location(world, character)
    visited = _visited_locations(world, character)

    if explore:
        try:
            import leads

            near = next((x["where"] for x in leads.suggest(world, character, []) if "where" in x), None)
        except Exception:  # noqa: BLE001
            near = next((loc for loc in locations if loc not in visited and loc != cur), None)
        if near:
            return near  # 她知道、还没去看过的，最近的那个
        rows = world.run_query(
            """
            MATCH (p:Person {name: $n})-[:LOCATED_AT]->(l:Location)-[:ADJACENT_TO]->(adj:Location)
            WHERE NOT (p)-[:VISITED]->(adj)
            RETURN adj.name AS loc LIMIT 1
            """,
            n=character,
        )
        if rows and rows[0].get("loc"):
            return rows[0]["loc"]
    elif cur:
        rows = world.run_query(
            """
            MATCH (l:Location {name: $loc})-[:ADJACENT_TO]->(adj:Location)
            RETURN adj.name AS loc ORDER BY loc LIMIT 1
            """,
            loc=cur,
        )
        if rows and rows[0].get("loc"):
            return rows[0]["loc"]

    return locations[0]


def _locked_doors_known(world: "Neo4jWorld", character: str) -> List[str]:
    """她看到过锁着的门（按信念，不是真相）："VaultDoor (Hall–Vault)"。"""
    try:
        from knowledge import load_knowledge

        k = load_knowledge(world, character)
    except Exception:  # noqa: BLE001
        return []
    names = sorted(d for d, locked in k.doors.items() if locked)
    if not names:
        return []
    rows = world.run_query(
        "MATCH (d:Item)-[:LOCATED_AT]->(l:Location) WHERE d.name IN $n "
        "RETURN d.name AS d, l.name AS a, coalesce(d.connects_to, '') AS b", n=names,
    ) or []
    return [f"{r['d']} ({r['a']}–{r['b']})" if r.get("b") else str(r["d"]) for r in rows if r.get("d")]


READ_HOPS = 3  # 这么近的没读过的东西先去读；再远的，等别的线索都试过了再说


def _with_unread(world: "Neo4jWorld", character: str, gaps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """去一个地方卡住了：没读过的东西按远近插进线索里——手边的在前，远的在最后（先把附近没看过的地方看了）。"""
    unread = _unread_gaps(world, character)
    near = [{"kind": "unread", "what": n} for n, hops in unread if hops <= READ_HOPS]
    far = [{"kind": "unread", "what": n} for n, hops in unread if hops > READ_HOPS]
    gaps = [g for g in gaps if g.get("kind") != "unread"]
    return near + gaps + far


def _unread_gaps(world: "Neo4jWorld", character: str) -> List[Tuple[str, int]]:
    """不知道要去的地方在哪：她知道的东西里，写着她还不知道的地方或事情的（信、地图）：[(哪样, 离她几步)]，近的在前。
    只说有这么一样没读过，不说写了什么。这个世界没有 read 动作就不提。"""
    try:
        from content import get_content
        from knowledge import facts_of, load_knowledge, news_for

        if "read" not in get_content().actions:
            return []
        know = load_knowledge(world, character)
        if know.omniscient:
            return []
        rows = world.run_query(
            "MATCH (i:Item) WHERE i.teaches IS NOT NULL "
            "OPTIONAL MATCH (h:Person)-[:HAS_ITEM]->(i) "
            "WITH i, h WHERE i.name IN $known OR h.name = $me "
            "OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location) "
            "RETURN i.name AS n, h.name AS holder, l.name AS at, properties(i) AS p ORDER BY n",
            known=sorted(know.items), me=character) or []
        facts = [f["name"] for f in facts_of(world, character)]
        news = [(r, news_for(r["p"], None, places=know.places, facts=facts)) for r in rows
                if r.get("holder") in (None, character)]
        new = [r for r, n in news if n["places"] or n["facts"]]
        far = _hops_from(world, _get_person_location(world, character) or "")
        return sorted(((str(r["n"]), 0 if r.get("holder") else far.get(str(r.get("at")), FAR_AWAY)) for r in new),
                      key=lambda x: (x[1], x[0]))[:UNREAD_LIMIT]
    except Exception:  # noqa: BLE001
        logger.debug("unread leads failed", exc_info=True)
        return []


FAR_AWAY = 99


def _hops_from(world: "Neo4jWorld", here: str) -> Dict[str, int]:
    """从 here 走到各处要几步（现在走得通的路）。"""
    near: Dict[str, List[str]] = {}
    for r in world.run_query("MATCH (a:Location)-[:ADJACENT_TO]->(b:Location) RETURN a.name AS a, b.name AS b") or []:
        near.setdefault(str(r["a"]), []).append(str(r["b"]))
    out, ring = {here: 0}, [here]
    while ring:
        ahead = []
        for a in ring:
            for b in near.get(a, []):
                if b not in out:
                    out[b] = out[a] + 1
                    ahead.append(b)
        ring = ahead
    return out


def _doors_in_the_way(world: "Neo4jWorld", character: str, place: str, believed: Any) -> List[Tuple[str, str, str]]:
    """去 place 的路上，她知道锁着的门里先开哪扇：[(门, 她过去时的这边, 那边)]。开了这一扇就走得通的（没见过的门当它开着）；
    一扇都不够（一路上锁着好几扇），就是所有门都开着时那条路上的，先碰到的在前。跟这趟路无关的锁门不算。"""
    from knowledge import load_knowledge
    from pddl import build_pathfinding_pddl
    from solver import solve_pddl

    try:
        shut = sorted(d for d, locked in load_knowledge(world, character).doors.items() if locked)
        rows = world.run_query(
            "MATCH (d:Item)-[:LOCATED_AT]->(l:Location) WHERE d.name IN $n AND coalesce(d.connects_to, '') <> '' "
            "RETURN d.name AS d, l.name AS a, d.connects_to AS b ORDER BY d", n=shut) or []
        known = [(str(r["d"]), str(r["a"]), str(r["b"])) for r in rows if r.get("d")]
        open_, closed = believed or (set(), set())

        def path(opened: List[Tuple[str, str, str]]) -> Optional[List[PlanStep]]:
            pairs = {p for _, a, b in opened for p in ((a, b), (b, a))}
            res = solve_pddl(*build_pathfinding_pddl(world, character, place,
                                                     doors=(set(open_) | pairs, set(closed) - pairs)), engines=["bfs"])
            return list(res["plan"]) if res["success"] else None

        def met(opened: List[Tuple[str, str, str]]) -> List[Tuple[str, str, str]]:
            """开着这几扇时，路上先后穿过的那几扇，按她走的方向写。"""
            pair = {p: d for d, a, b in opened for p in ((a, b), (b, a))}
            steps = [(str(args[1]), str(args[2])) for _, args in path(opened) or []]
            return [(pair[p], *p) for p in steps if p in pair]

        enough = [x for d in known for x in met([d])]
        return enough if enough or len(known) < 2 else met(known)
    except Exception:  # noqa: BLE001
        logger.debug("doors in the way failed", exc_info=True)
        return []


def _open_a_door(world: "Neo4jWorld", character: str, way: List[Tuple[str, str, str]]) -> Optional[PlanResult]:
    """门后面的路她还不知道，整条排不出来：先去打开挡路的一扇、走过去，到了那边再接着规划。
    几扇都开得了就挑步数少的；都开不了就是 None。"""
    best: Optional[PlanResult] = None
    for door, here, there in way[:DOORS_TRIED]:
        got = _plan_to_open(world, character, door, here, there)
        if got is not None and (best is None or len(got.plan) < len(best.plan)):
            best = got
    return best


def _plan_to_open(world: "Neo4jWorld", character: str, door: str, here: str, there: str) -> Optional[PlanResult]:
    """目标只写"这扇门开着、人在门前"：靠什么开（钥匙、别处的绞盘、摆上去的东西……）由规划器从她见过的东西里找，这里不管。"""
    try:
        got = _plan_compiled(world, character, [
            {"op": "prop_eq", "entity": door, "label": "Item", "prop": "locked", "value": False},
            {"op": "person_at", "person": character, "location": here}], {}, None)
    except Exception:  # noqa: BLE001
        logger.debug("open %s failed", door, exc_info=True)
        return None
    if not (got.success and got.plan):
        return None
    if got.engine.endswith(LOOK):
        return got  # 只排到走到远处：照它走，到了再规划
    got.plan = list(got.plan) + [(act("travel"), [character, here, there])]
    got.engine = f"rule:open-door+{got.engine}{LOOK}"
    return got


def _lacks(snap: Any, character: str, conditions: List[Dict[str, Any]],
           overrides: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """缺的是哪几条前提（planner/missing.py），写成缺口：needs = [缺的条件, 它是为了让哪条成立, ……]。只看她知道的。"""
    try:
        import missing

        return [{"kind": "need", "what": missing.text(x.cond), "needs": [x.cond, *x.above]}
                for x in missing.explain(snap, character, conditions, overrides=overrides)]
    except Exception:  # noqa: BLE001  说不出来就照旧只说线索
        logger.debug("missing preconditions failed", exc_info=True)
        return []


def _to_get(clues: List[Dict[str, Any]], needs: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """这几条线索（去读、去问、去看）是为了哪几条缺的前提：都成立了，线索也就不用跟了（purpose.py）。"""
    return [dict(g, **{"for": needs}) if needs and g.get("kind") in CLUES and not g.get("for") else g for g in clues]


def _unlocked(door: str) -> Dict[str, Any]:
    return {"op": "prop_eq", "entity": door, "label": "Item", "prop": "locked", "value": False}


def _who_can(world: "Neo4jWorld", snap: Any, character: str, conditions: List[Dict[str, Any]],
             lacks: List[Dict[str, Any]], goal_data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """缺的前提（说不出更细的就是目标本身）她知道谁能办到：去托他（asking.who_can）。已经是在托人的不再另指一个。"""
    if (goal_data or {}).get("method"):
        return []
    try:
        import asking

        return asking.who_can(world, character, snap, [g["needs"] for g in lacks] or [[c] for c in conditions],
                              now=_sim_now(world))
    except Exception:  # noqa: BLE001
        logger.debug("who can help failed", exc_info=True)
        return []


CLUES = ("ask", "explore", "unread")  # 不是缺的东西，是可以去试试的


def _way_leads(world: "Neo4jWorld", character: str, shut: List[str], gaps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """被 shut 挡住、不知道怎么打开：围着挡路的那样东西本身打听（她知道的事里跟它一起提到的人、地方和东西），
    不假定它要钥匙，也不说缺的是什么。说得出缘由的在前；一条都没有就问问附近的熟人。换掉 gaps 里没头绪的 ask / explore。"""
    try:
        import leads
        import methods
        from combat import now as _now

        # 知道靠什么打开、却没有那样东西：打听的就是它，不再问门怎么过
        for door in shut:
            for m in methods.known(world, character, door, "locked"):
                piece = methods.missing_piece(world, character, m)
                if piece:
                    found = [dict(g, **{"for": [[_unlocked(door)]]})
                             for g in leads.gaps(world, character, [piece], now=_now(world))]
                    if found:
                        return [g for g in gaps if g.get("kind") not in ("ask", "explore")] + found
        found = [dict(g, **{"for": [[_unlocked(door)]]}, **({"topic": f"how to get past {door}"} if g.get("kind") == "ask" else {}))
                 for door in shut for g in leads.gaps(world, character, leads.subjects_of(world, character, door),
                                                      now=_now(world))]
    except Exception:  # noqa: BLE001
        logger.debug("way leads failed", exc_info=True)
        return gaps
    good = [g for g in found if g.get("why")]
    # 有缘由的都在锁着的门后面：等于没有，别的地方、附近的熟人也列上
    found = good if any(not g.get("behind") for g in good) else good + [g for g in found if not g.get("why")]
    if not found:
        return gaps
    return [g for g in gaps if g.get("kind") not in ("ask", "explore")] + found


def _plan_go_to_location(
    world: "Neo4jWorld",
    character: str,
    target_loc: Optional[str],
    *,
    explore: bool = False,
    sure: bool = False,
) -> PlanResult:
    """规则寻路：Go to location / Explore unknown location。没听说过的地方去不了（sure：交代她去的除外）。"""
    from pddl import build_pathfinding_pddl
    from solver import solve_pddl

    locations = world.list_entities("Location") or []
    if target_loc and target_loc not in locations:
        return PlanResult(
            success=False,
            error=f"Unknown location '{target_loc}'. Valid locations: {', '.join(locations)}",
            used_rule_based=True,
        )

    resolved = target_loc or _suggest_location(world, character, explore=explore)
    if not resolved:
        return PlanResult(success=False, error="A valid location is required", used_rule_based=True)

    if explore:
        rows = world.run_query(
            """
            MATCH (p:Person {name: $n})-[:VISITED]->(l:Location {name: $loc})
            RETURN l.name AS loc LIMIT 1
            """,
            n=character,
            loc=resolved,
        )
        if rows:
            return PlanResult(success=True, plan=[], engine="rule:explore", used_rule_based=True)

    cur = _get_person_location(world, character)
    if cur == resolved:
        return PlanResult(success=True, plan=[], engine="rule:goto", used_rule_based=True)
    if target_loc and not sure and _never_heard_of(world, character, resolved):
        return PlanResult(success=False, error=f"You don't know where {resolved} is", used_rule_based=True,
                          gaps=_with_unread(world, character, _node_leads(world, character, resolved)))

    # 门按她的信念：没见过的锁门当它开着（走到跟前才发现），看到锁着的就不走那儿（knowledge.door_pairs）
    try:
        from knowledge import door_pairs

        doors = door_pairs(world, character)
    except Exception:  # noqa: BLE001
        doors = None
    domain, problem = build_pathfinding_pddl(world, character, resolved, doors=doors)
    result = solve_pddl(domain, problem, engines=["bfs"])
    if not result["success"]:
        # 光走走不到：可能隔着她知道锁着的门。交给编译规划（能先去拿钥匙、开门再过去），按她知道的
        there = [{"op": "person_at", "person": character, "location": resolved}]
        way = _doors_in_the_way(world, character, resolved, doors)
        try:
            via = _plan_compiled(world, character, there, {}, None)
        except Exception as e:  # noqa: BLE001
            logger.debug("go-to via compiled planner failed", exc_info=True)
            via = PlanResult(success=False, error=str(e))
        if via.success and via.plan:
            via.engine = f"rule:goto+{via.engine}"
            return via
        first = _open_a_door(world, character, way)
        if first is not None:
            return first
        locked = _locked_doors_known(world, character)
        why = result.get("error", "Pathfinding failed")
        if locked:
            why = f"{why}. Locked doors you know of: {', '.join(locked)}"
        return PlanResult(
            success=False,
            error=why,
            used_rule_based=True,
            gaps=[{"kind": "locked", "what": d} for d in locked]
            + _to_get(_with_unread(world, character, _way_leads(world, character, [d for d, _, _ in way], list(via.gaps or []))),
                      [[_unlocked(d)] for d, _, _ in way]),
        )
    engine = "rule:explore" if explore else "rule:goto"
    return PlanResult(
        success=True,
        plan=result["plan"],
        engine=engine,
        used_rule_based=True,
        domain_str=domain,
        problem_str=problem,
    )


def _held_items(world: "Neo4jWorld", character: str) -> List[str]:
    rows = world.run_query(
        "MATCH (p:Person {name: $c})-[:HAS_ITEM]->(i:Item) RETURN i.name AS n",
        c=character,
    )
    return [r["n"] for r in rows if r.get("n")]


def _person_hp(world: "Neo4jWorld", character: str) -> int:
    rows = world.run_query(
        "MATCH (p:Person {name: $n}) RETURN coalesce(p.hp, 0) AS hp LIMIT 1",
        n=character,
    )
    return int(rows[0]["hp"]) if rows else 0


def _find_potion(world: "Neo4jWorld", character: str) -> Optional[str]:
    for item in _held_items(world, character):
        if item.lower().startswith("potion") or item == "Potion":
            return item
    return None


def _maybe_prepend_heal(
    world: "Neo4jWorld",
    character: str,
    plan: List[PlanStep],
    *,
    hp_threshold: int = 40,
) -> List[PlanStep]:
    """低 HP 且持有药水时，在计划前插入 use_item。"""
    if _person_hp(world, character) >= hp_threshold:
        return plan
    potion = _find_potion(world, character)
    if not potion:
        return plan
    consume = act("consume")
    if any(step[0] == consume and potion in step[1] for step in plan):
        return plan
    return [(consume, [character, potion])] + list(plan)


def _maybe_append_give(
    world: "Neo4jWorld",
    character: str,
    target: Optional[str],
    plan: List[PlanStep],
) -> List[PlanStep]:
    """Gain information 后若背包有非药水小礼物，可附加 give。"""
    if not target or not plan:
        return plan
    if not any(step[0] == act("converse") for step in plan):
        return plan
    held = _held_items(world, character)
    try:
        from world_interactions import list_interactions

        working_tools = {it.tool for it in list_interactions()}
    except Exception:
        working_tools = set()
    try:
        from rpg_content import craft_input_kinds, gather_tool_kinds

        tool_kinds = gather_tool_kinds() | craft_input_kinds()
    except Exception:
        tool_kinds = set()
    rows = world.run_query(
        """
        MATCH (:Person {name: $c})-[:HAS_ITEM]->(i:Item)
        RETURN i.name AS n, toLower(coalesce(i.item_kind, '')) AS kind,
               coalesce(i.damage, 0) AS damage, coalesce(i.armor, 0) AS armor,
               i.teaches IS NOT NULL AS written,
               (coalesce(i.satiety, 0) > 0 OR coalesce(i.hydration, 0) > 0 OR coalesce(i.cure_power, 0) > 0
                OR toLower(coalesce(i.item_kind, '')) IN ['food', 'meal', 'cooked', 'potion']) AS sustains
        """,
        c=character,
    ) or []
    keep = {
        r["n"] for r in rows
        if r.get("kind") in tool_kinds or (r.get("damage") or 0) > 0 or (r.get("armor") or 0) > 0
        or r.get("sustains") or r.get("kind") == "cash" or r.get("written")
    }
    # 钱不当随手礼物（跑出来的毛病：聊完一句就把自己的一叠钞票送掉）；
    # 有用途的物品（干活的工具、武器、护甲）不当随手礼物——送掉了明天就没法干活；
    # 写着东西的（信、地图）也不送：可能是给她的线索，还没读呢
    # 吃的、喝的、药也不送：她自己要靠它活（跑出来的毛病：每聊一次就把自己的水送掉一瓶）
    # 内容包规则也能说哪些还有用（keeps/2：种地的人留着种子……）
    try:
        from rulebook import keeps

        keep |= keeps(world, character)
    except Exception:  # noqa: BLE001
        pass
    gifts = [
        i for i in held
        if not (i.lower().startswith("potion") or i == "Potion") and i not in working_tools and i not in keep
    ]
    if not gifts:
        return plan
    gift = gifts[0]
    loc = _get_entity_location(world, "Person", target) or _get_person_location(world, character)
    if not loc:
        return plan
    give = act("give")
    if any(step[0] == give for step in plan):
        return plan
    return list(plan) + [(give, [character, gift, target, loc])]


def _plan_perform_action(
    world: "Neo4jWorld",
    character: str,
    goal_data: Dict[str, Any],
) -> PlanResult:
    """先走到 at_location（可选），再执行一个内容动作：执行者自己是第一个参数，其余参数由 args 给
    （规则的 want 用它点名做什么：craft 哪台灶、give 哪件东西给谁……）。"""
    from registry import get_registry

    name = str(goal_data.get("target_entity") or "").strip()
    action = get_registry().get(name)
    if action is None:
        return PlanResult(success=False, error=f"Unknown action: {name}")
    args = [str(a) for a in (goal_data.get("args") or [])]
    where = str(goal_data.get("at_location") or "").strip()
    args = _spare_args(character, name, args)
    if len(action.parameters) != 1 + len(args):
        filled = _fill_auto_args(world, character, name, args, where)
        if filled is None:
            return PlanResult(success=False, error=_wrong_args(name, args))
        args, where = filled
    args = _real_names(world, character, action, args)
    plan: List[PlanStep] = []
    if where and _get_person_location(world, character) != where:
        route = _plan_go_to_location(world, character, where, explore=False)
        if not route.success:
            return route
        plan.extend(route.plan)
    why_not = _cannot_perform(world, character, action, args, on_the_spot=not plan)
    if why_not:
        return PlanResult(success=False, error=why_not, used_rule_based=True)
    plan.append((name, [character] + args))
    return PlanResult(success=True, plan=plan, engine="rule:perform", used_rule_based=True)


def _named_params(name: str) -> List[Dict[str, Any]]:
    """一个内容动作里要点名的参数（做的人自己、自动补的除外）。"""
    from content import get_content
    from goal_terms import auto_param

    return [p for p in ((get_content().actions.get(name) or {}).get("params") or [])[1:] if not auto_param(p)]


def _spare_args(character: str, name: str, args: List[str]) -> List[str]:
    """写多了的参数：同一样东西写了两遍、把自己也写进去了（sell [SilverKey, Hanna, Milo]），去掉。没写多就不动。
    动作除了自己什么都不带（work）：写了什么都不算（work [cook]）。"""
    from content import get_content

    if len((get_content().actions.get(name) or {}).get("params") or []) == 1:
        return []
    if len(args) <= len(_named_params(name)):
        return args
    out: List[str] = []
    for a in args:
        if a != character and a.lower() not in (x.lower() for x in out):
            out.append(a)
    return out


def _wrong_args(name: str, args: List[str]) -> str:
    """参数对不上时的说法：要点名哪几样、她给了什么（只说个数，大模型看不出缺的是哪样）。"""
    need = " ".join(f"<{p['name']}: {str(p.get('type') or 'thing').lower()}>" for p in _named_params(name))
    return f"{name} needs args [{need}], got [{', '.join(args)}]"


def _real_names(world: "Neo4jWorld", character: str, action: Any, args: List[str]) -> List[str]:
    """Item 参数写的是种类（silver_key、kind:silver_key）而手上正好有一件：换成那件的名字。"""
    if not any(p.type == "Item" for p in action.parameters[1:]):
        return args
    out = list(args)
    for i, (p, a) in enumerate(zip(action.parameters[1:], args)):
        if p.type != "Item":
            continue
        kind = a.lower().removeprefix("kind:")
        rows = world.run_query(
            "MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) WHERE toLower(coalesce(i.item_kind, '')) = $k "
            "AND NOT EXISTS { (:Item {name: $said}) } RETURN i.name AS held ORDER BY held LIMIT 1",
            n=character, k=kind, said=a) or []
        if rows and rows[0].get("held"):
            out[i] = str(rows[0]["held"])
    return out


def _cannot_perform(world: "Neo4jWorld", character: str, action: Any, args: List[str], *, on_the_spot: bool) -> str:
    """这个动作现在做不成的缘由（内容里的 requires），做得成就是 ""。
    人已经在那里：全部核对。还要走过去的：只看自己知道的（东西在不在自己手上、对象是不是自己、
    那是什么东西——炉子到哪都不是乐器），那边的情况到了才知道。"""
    from graph_ops import check_all

    requires = getattr(action, "requires", None)
    if not requires:
        return ""
    names = [p.name for p in action.parameters]
    kwargs = dict(zip(names, [character] + args))
    if on_the_spot:
        ok, why = action.check(world, **kwargs)
        return "" if ok else why
    me = ("@actor", f"@{names[0]}")
    mine = [c for c in requires if c.get("op") == "neq" or (c.get("op") == "has_item" and c.get("person") in me)
            or (c.get("op") in ("prop_eq", "prop_in") and c.get("prop") in ("archetype", "item_kind"))]
    ok, why = check_all(world, mine, dict(kwargs, actor=character))
    return "" if ok else why


def _just_refused(world: Any, character: str, conditions: List[Dict[str, Any]], goal_data: Optional[Dict[str, Any]]) -> str:
    """点名要托的那个人刚拒绝过这件事（所以没有托他这一步）：告诉她的话；不是就是 ""。"""
    import asking

    who = str((goal_data or {}).get("ask_from") or "")
    what = next((asking.subject(c) for c in conditions or []
                 if who and asking.refused_lately(world, character, who, asking.subject(c), now=_sim_now(world))), "")
    return (f"{who} didn't agree to help with {what} when you asked; asking them again so soon won't help. "
            "Find another way, or ask someone else") if what else ""


def asked_kind(goal_data: Dict[str, Any], world: Optional["Neo4jWorld"] = None) -> str:
    """Fulfil request 的 args[0]：对方当面要的那类东西（"stew" / "kind:stew"）。
    给了 world 就把口头说法对到真的物品种类上（"beans" → canned）。"""
    args = goal_data.get("args") or []
    word = str(args[0]).strip().lower().removeprefix("kind:") if args else ""
    return resolve_item_kind(world, word) if world is not None and word else word


_FILLER_WORDS = frozenset({"a", "an", "the", "some", "any", "of", "few", "more", "my", "your", "one", "two"})


def _word_forms(word: str) -> Set[str]:
    """一个词的单复数写法：beans → {beans, bean}，berries → {berries, berry}。"""
    forms = {word}
    if word.endswith("ies") and len(word) > 4:
        forms.add(word[:-3] + "y")
    elif word.endswith("es") and len(word) > 3:
        forms.update({word[:-2], word[:-1]})
    elif word.endswith("s") and len(word) > 2:
        forms.add(word[:-1])
    else:
        forms.update({word + "s", word + "es"})
    return forms


def _name_tokens(text: str) -> Set[str]:
    """名字 / 描述拆成小写词：CannedFood → canned, food；Beans1 → beans；water_tap → water, tap。"""
    import re as _re

    spaced = _re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))
    return {t for t in _re.split(r"[^a-z]+", spaced.lower()) if t}


def resolve_item_kind(world: Optional["Neo4jWorld"], word: str) -> str:
    """玩家口头说要的东西（"beans"、"some bread"）对到世界里的 item_kind。
    已经是种类名就原样返回；否则依次比物品名、原型名、描述（世界里的物品优先于内容包里的原型），
    找到唯一一个种类就用它；对不上原样返回，交给规划器去报"做不到"。"""
    word = str(word or "").strip().lower().removeprefix("kind:")
    return item_kind_of(world, word) or word


def item_kind_of(world: Optional["Neo4jWorld"], word: str, *, descriptions: bool = True) -> Optional[str]:
    """一个说法确定是哪种物品就返回那个 item_kind，对不上或有歧义返回 None。
    descriptions=False：只认种类名、物品名、原型名，不看描述（查台词里"我有 X"时用，宁可漏不可错）。"""
    word = str(word or "").strip().lower().removeprefix("kind:")
    import re as _re

    words = [w for w in _re.split(r"[^a-z]+", word) if w and w not in _FILLER_WORDS]  # 保持原句顺序
    if not words:
        return None
    head = words[-1]  # "some tins of beans" 里要的是最后那个词
    forms = _word_forms(head)

    candidates: List[Dict[str, str]] = []  # name / kind / archetype / description
    if world is not None:
        try:
            rows = world.run_query(
                "MATCH (i:Item) WHERE coalesce(i.item_kind, '') <> '' "
                "RETURN i.name AS name, i.item_kind AS kind, coalesce(i.archetype, '') AS archetype, "
                "coalesce(i.description, '') AS description, "
                "coalesce(i.satiety, 0) + coalesce(i.hydration, 0) AS nourishes"
            ) or []
            candidates.extend({**{k: str(r.get(k) or "") for k in ("name", "kind", "archetype", "description")},
                               "edible": _positive(r.get("nourishes"))}
                              for r in rows)
        except Exception:
            pass
    try:
        from content import get_content

        for key, spec in (get_content().archetypes or {}).items():
            if spec.get("item_kind"):
                props = spec.get("props") if isinstance(spec.get("props"), dict) else {}
                nourishes = [spec.get(k, props.get(k)) for k in ("satiety", "hydration")]
                candidates.append({"name": str(spec.get("name") or ""), "kind": str(spec["item_kind"]),
                                   "archetype": str(key), "description": str(spec.get("description") or ""),
                                   "edible": any(_positive(v) for v in nourishes)})
    except Exception:
        pass

    kinds = {c["kind"].lower() for c in candidates if c["kind"]}
    if word in kinds:
        return word
    # 整个说法正好是一种东西的原型名 / 物品名（"bowl of stew" = 原型 bowl_of_stew = 物品 BowlOfStew）：就是它，
    # 不只看最后那个词（"stew" 一词既是一碗也是一锅，说不准）
    joined = "_".join(_re.split(r"[^a-z0-9]+", word)).strip("_")
    squashed = joined.replace("_", "")
    whole = {c["kind"].lower() for c in candidates
             if c["kind"] and (c["archetype"].lower() == joined
                               or _re.sub(r"[^a-z0-9]", "", c["name"].lower()) == squashed)}
    if len(whole) == 1:
        return whole.pop()
    exact = forms & kinds
    if exact:
        return sorted(exact)[0]
    # 名字 / 原型名里有这个词，比只在描述里提到更可信
    layers = (("name", "archetype"), ("description",)) if descriptions else (("name", "archetype"),)
    for fields in layers:
        found = {c["kind"].lower() for c in candidates
                 if c["kind"] and any(forms & _name_tokens(c[f]) for f in fields)}
        if len(found) == 1:
            return found.pop()
        if len(found) > 1 and len(words) > 1:
            # 说法里的每个词都对上名字的那种（"pot of stew" → StewPot，不是一碗）
            every = {c["kind"].lower() for c in candidates
                     if c["kind"].lower() in found
                     and all(any(_word_forms(w) & _name_tokens(c[f]) for f in fields) for w in words)}
            if len(every) == 1:
                return every.pop()
        if found and descriptions:
            # 好几种都沾边，只有一种能吃（"stew"：一碗 food 能吃，一锅 dish 是给柜台补货的）：要的是吃的那种
            edible = {c["kind"].lower() for c in candidates
                      if c.get("edible") and c["kind"].lower() in found
                      and any(forms & _name_tokens(c[f]) for f in fields)}
            if len(edible) == 1:
                return edible.pop()
        if found:  # 好几种都沾边：说不准要哪种，不替他猜
            return None
    return None


def _positive(value: Any) -> bool:
    try:
        return float(value or 0) > 0
    except (TypeError, ValueError):
        return False


def _fill_auto_args(world: "Neo4jWorld", character: str, name: str, args: List[str],
                    where: str) -> Optional[Tuple[List[str], str]]:
    """只点名了要点名的参数（read 的 Cookbook）时补全其余的：source=self 是自己，source=here 是做的地方。
    点名的东西放在别处的地上、点名的人在别处（按她以为的地方），又没给 at_location，就先走到那儿再做。对不上返回 None。
    点名的东西已经有一样在眼前：不为另一样走开，就在这儿核对做不做得成，不然两处来回走，永远说不出做不成。"""
    from content import get_content
    from goal_terms import auto_param

    params = ((get_content().actions.get(name) or {}).get("params") or [])[1:]
    named = [p for p in params if not auto_param(p)]
    if not params or len(named) != len(args):
        return None
    if not where:
        spots = {a: _get_entity_location(world, "Item", a) for p, a in zip(named, args) if p.get("type") == "Item"}  # 拿在手上的没有 LOCATED_AT
        at_hand = _get_person_location(world, character) in spots.values()
        for p, a in zip(named, args):
            if p.get("type") == "Item":
                spot = spots[a]
                if spot and not at_hand:
                    where = spot
                    break
            elif p.get("source") == "people_here":  # 要当面做的：人不在这里，就去她以为那人在的地方找
                mine = _get_person_location(world, character)
                if _get_person_location(world, a) != mine:
                    spot = _believed_at(world, character, a)
                    if spot and spot != mine:
                        where = spot
                        break
    here = where or _get_person_location(world, character) or ""
    given = iter(args)
    full = [next(given) if not auto_param(p) else character if p.get("source") == "self" else here for p in params]
    return full, where


def wait_plan(character: str) -> PlanResult:
    """无可行动作时的显式等待。"""
    return PlanResult(
        success=True,
        plan=[(act("idle"), [character])],
        engine="rule:wait",
        used_rule_based=True,
    )


def _format_plan_steps(plan: List[PlanStep]) -> str:
    if not plan:
        return "(empty plan)"
    lines = []
    for i, (action, args) in enumerate(plan, 1):
        lines.append(f"{i}. {action}({', '.join(args)})")
    return "\n".join(lines)


def _record_plan_trace(
    *,
    character: str,
    goal_data: Dict[str, Any],
    result: PlanResult,
    elapsed_ms: float,
    domain_str: str = "",
    problem_str: str = "",
) -> None:
    goal_term = goal_data.get("goal", "")
    target = goal_data.get("target_entity")
    plan_text = _format_plan_steps(result.plan) if result.success else ""
    err = result.error or ""
    domain = domain_str or result.domain_str or ""
    problem = problem_str or result.problem_str or ""
    mode = "rule" if result.used_rule_based else "pddl-solver"
    prompt_parts = [
        "# Action plan request (not an LLM prompt)",
        f"mode: {mode}",
        f"engine: {result.engine or '(none)'}",
        f"character: {character}",
        f"goal: {goal_term}",
        f"target: {target}",
        f"goal_facts: {result.goal_facts or []}",
        "",
        "# Planned steps",
        plan_text if result.success else f"(failed) {err or 'Planning failed'}",
    ]
    if domain:
        prompt_parts.append("")
        prompt_parts.append("--- domain.pddl ---")
        prompt_parts.append(domain[:6000])
    if problem:
        prompt_parts.append("")
        prompt_parts.append("--- problem.pddl ---")
        prompt_parts.append(problem[:8000])
    elif result.used_rule_based and result.success:
        prompt_parts.append("")
        prompt_parts.append(
            "(rule path: no full PDDL domain/problem; steps come from BFS pathfinding + action append)"
        )
    record_trace(
        kind="pddl_plan",
        prompt="\n".join(prompt_parts),
        raw=plan_text if result.success else (err or "Planning failed"),
        ok=bool(result.success),
        error="" if result.success else (err or "Planning failed"),
        meta={
            "character": character,
            "goal": goal_term,
            "target_entity": target,
            "engine": result.engine or "",
            "used_rule_based": bool(result.used_rule_based),
            "mode": mode,
            "provider": "pddl",
            "plan_len": len(result.plan or []),
        },
        parsed={
            "plan": [{"action": a, "args": args} for a, args in (result.plan or [])],
            "goal_facts": list(result.goal_facts or []),
            "engine": result.engine,
            "error": result.error,
        },
        elapsed_ms=elapsed_ms,
    )


def plan_for_goal(
    world: "Neo4jWorld",
    character: str,
    goal_data: Dict[str, Any],
    *,
    engines: Optional[List[str]] = None,
) -> PlanResult:
    """
    根据目标数据生成可执行计划。

    Returns:
        PlanResult(success, plan, engine, error, ...)
    """
    # LLM 原始字段 final_goal → 内部 goal
    data = dict(goal_data or {})
    if not data.get("goal") and data.get("final_goal"):
        data["goal"] = data.get("final_goal")

    t0 = time.perf_counter()
    pddl_buf: Dict[str, str] = {}
    result = PlanResult(success=False, error="Planning incomplete")
    try:
        result = _plan_for_goal_impl(
            world, character, data, engines=engines, pddl_buf=pddl_buf
        )
        if result.domain_str and not pddl_buf.get("domain"):
            pddl_buf["domain"] = result.domain_str
        if result.problem_str and not pddl_buf.get("problem"):
            pddl_buf["problem"] = result.problem_str
    except Exception as e:
        result = PlanResult(success=False, error=f"Planning error: {e}")
    finally:
        _record_plan_trace(
            character=character,
            goal_data=data,
            result=result,
            elapsed_ms=(time.perf_counter() - t0) * 1000,
            domain_str=pddl_buf.get("domain", ""),
            problem_str=pddl_buf.get("problem", ""),
        )
    return result


def hierarchy_mode() -> str:
    """planning.json 的 hierarchy：plan（默认，先走两层规划）/ diagnose（平面规划，失败时用上层找缺口）/ off。"""
    try:
        from content import get_content

        m = str(get_content().planning.get("hierarchy") or "plan").strip().lower()
    except Exception:  # noqa: BLE001
        return "plan"
    return m if m in ("diagnose", "plan", "off") else "plan"


UNREAD_LIMIT = 3  # 规划失败时最多提几样没读的东西
UNREAD_FALLBACK = 2  # 一样都跟目标对不上时留几样


def _sim_now(world: Any) -> Optional[float]:
    """模拟时间（托人时看谁最近拒绝过）；读不到是 None（就不按时间排除）。"""
    try:
        from combat import now

        return float(now(world))
    except Exception:  # noqa: BLE001
        return None


def _plan_compiled(
    world: "Neo4jWorld",
    character: str,
    conditions: List[Dict[str, Any]],
    buf: Dict[str, str],
    goal_data: Optional[Dict[str, Any]] = None,
) -> PlanResult:
    """编译 PDDL 规划。目标点名了办法（goal_data["method"]，一个动作名，比如 buy）时，计划里一定要用上它
    （编译器的 require_actions）；用不上就做不成，如实说。"""
    method = _method_action(goal_data)
    res = _plan_compiled_once(world, character, conditions, buf, goal_data, require=method)
    if not res.success and res.narrowed:  # 只拿了跟目标有关、最近的几件：放宽了再试，别误说做不到
        res = _plan_compiled_once(world, character, conditions, buf, goal_data, require=method, wide=True)
    if method and not res.success:
        res.error = f"Can't do it by {method}: {res.error}"
    return res


def _method_action(goal_data: Optional[Dict[str, Any]]) -> str:
    """目标点名的办法：内容动作名（buy、craft_kale_stew）或能力名（take → pick_up）；认不出来就当没点名。"""
    raw = str((goal_data or {}).get("method") or "").strip()
    if not raw or raw.lower() in ("null", "none", "-", "any"):
        return ""
    try:
        from content import get_content

        content = get_content()
    except Exception:  # noqa: BLE001
        return ""
    name = raw if raw in content.actions else content.action_for(raw)
    if name not in content.actions:
        return ""
    import contract_types

    # 买、卖都是成交（效果是 contract 的动作不进规划）：点名 buy 就是要计划里有一笔 deal
    return contract_types.DEAL if contract_types.contract_ops(content.actions[name]) else name


LOOK = ":look"  # 计划的 engine 以它结尾：只排到走到远处那个地方，到了看清楚再接着规划


def _ready_to_hand(snap: Any, character: str, conditions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """要交给一个这会儿不知道在哪的人：先弄到自己手上，碰见了再交。手上已经有了、不是交东西的照旧。"""
    import re

    mine, away = [], False
    for c in conditions or []:
        to, item = str(c.get("person") or ""), str(c.get("item") or "")
        if c.get("op") != "has_item" or to in ("", "@self", character) or to in snap.objects:
            return conditions
        if not re.fullmatch(r"kind:\w+", item):
            return conditions
        kind = item.split(":", 1)[1].lower()
        need = max(1, int(c.get("count") or 1) - int(c.get("base") or 0))
        mine.append(dict({k: v for k, v in c.items() if k != "base"}, person=character, count=need))
        away = away or _count_held(snap, character, kind) < need
    return mine if away else conditions


def _pay_by_hand(snap: Any, character: str, conditions: List[Dict[str, Any]]) -> Optional[Tuple[str, str, int, int]]:
    """目标是"某人手上至少有几张钞票"：(给谁, 自己的哪一叠, 还差几张, 自己有几张)；不是这种目标就 None。
    钱不进主规划（agent/money.py），一叠在规划器眼里又只是一件，几张几张地给它排不出来。"""
    from money import KIND
    from stacks import count_of

    if len(conditions or []) != 1:
        return None
    c = conditions[0]
    to = str(c.get("person") or "")
    if c.get("op") != "has_item" or str(c.get("item") or "").lower() != f"kind:{KIND}" \
            or to in ("", "@self", character) or not snap.location.get(to):
        return None
    due = int(c.get("count") or 1) - _count_held(snap, to, KIND)
    if due <= 0:
        return None
    mine = {n: count_of((snap.objects.get(n) or ("", {}))[1]) for n, h in sorted(snap.holder.items())
            if h == character and ((snap.objects.get(n) or ("", {}))[1] or {}).get("item_kind") == KIND}
    stack = max(mine, key=lambda n: mine[n], default="")
    return to, stack, due, mine.get(stack, 0)


def _count_held(snap: Any, who: str, kind: str) -> int:
    from stacks import count_of

    held = [(snap.objects.get(n) or ("", {}))[1] or {} for n, h in snap.holder.items() if h == who]
    return sum(count_of(p) for p in held if kind in {str(p.get(k) or "").lower() for k in ("item_kind", "archetype")})


def _plan_compiled_once(
    world: "Neo4jWorld",
    character: str,
    conditions: List[Dict[str, Any]],
    buf: Dict[str, str],
    goal_data: Optional[Dict[str, Any]] = None,
    require: str = "",
    wide: bool = False,
) -> PlanResult:
    """从内容数据自动编译的 PDDL（planner/compiler.py）。

    只按她知道的规划：地方、东西用信念（filter_snapshot），没读过的书里的配方不给规划器。
    连不通就如实说缺什么；去读、去找、去问由她自己（决策的大模型）决定，规划器不替她选。"""
    from compiler import load_config, plan_compiled
    from content import get_content
    from knowledge import facts_of, filter_snapshot, load_knowledge, load_known_snapshot, news_for, rule_scope, \
        unknown_actions

    import money

    know = load_knowledge(world, character)
    everything = know
    try:
        import coarse

        know = coarse.narrow(world, character, know, conditions, wide=wide)
    except Exception:  # noqa: BLE001
        logger.debug("narrow beliefs failed", exc_info=True)
    # 钱数（手上几张钞票）在过滤前算：别人有没有钱买得起，和以前看得到的一样
    # 按范围读（她知道的那些），不读整个世界：结果跟读整个再过滤一样（knowledge.load_known_snapshot）
    raw = load_known_snapshot(world, character, know)
    snap = filter_snapshot(money.with_cash_counts(raw), character, know)
    conditions = _ready_to_hand(snap, character, conditions)
    pay = None if require else _pay_by_hand(snap, character, conditions)
    if pay is not None:
        to, stack, due, have = pay
        if have < due:
            return PlanResult(success=False, error=f"{due - have} cash short", gaps=[{"kind": "money", "what": float(due - have)}])
        where, res = snap.location[to], PlanResult(success=True, plan=[], engine="compiled")
        if snap.location.get(character) != where:
            res = _plan_compiled_once(world, character, [{"op": "person_at", "person": character, "location": where}],
                                      buf, wide=wide)
        if res.success and not str(res.engine or "").endswith(LOOK):
            res.plan = list(res.plan or []) + [("give", [character, stack, to, where])] * due  # 给一次是一张
        return res
    # 问规则（能做哪几笔交易）也只看这个范围：范围外的人在她不知道的地方，在那里成交本来就排不进计划
    scope = None if know.omniscient else rule_scope(world, raw)
    props = (snap.objects.get(character) or ("", {}))[1]
    hidden = set() if know.omniscient else unknown_actions(props, get_content())
    # 钱单独算（agent/money.py）：主规划去掉 coins、不带挣钱的动作；规划完再算账，不够再挑挣钱的办法
    spend, earn = money.money_actions(get_content())
    use_money = bool(spend) and not money.about_money(conditions)
    pay = {n: (a.params.index(a.item), abs(a.scale)) for n, a in spend.items() if a.item} if use_money else {}
    weight = _coin_weight(props)
    must = {"require_actions": [require]} if require else {}
    # 固定价的花钱动作进上层代价：价钱 × coin_weight
    import contract_types

    extra = {n: -a.fixed * weight for n, a in spend.items() if not a.item and a.fixed < 0} if use_money else {}
    # 这次规划临时加的合约动作（contract_types.planning_actions）：规则说她能做的交易（买、卖、点菜：
    # 代价 = 净付的钱 × coin_weight + 她要办的 + 要等别人办的）、接委托板上的有偿委托（交东西、拿酬劳）、
    # 挂委托求她要的东西（代价 = 酬劳 + 要等人接）、请人代做
    try:
        import asking

        import rulebook

        gd = goal_data or {}
        # 别人在哪按她以为的（snap），不按实际的
        placed = {n: snap.location.get(n) for n, (lab, _) in raw.objects.items() if lab == "Person" and n != character}
        with rulebook.scoped(scope, placed):
            offered, offer_costs = contract_types.planning_actions(
                world, character, conditions, weight=weight, ask=require in (asking.ASK, asking.POST),
                ask_from=(gd.get("ask_from") or None) if require == asking.ASK else None, now=_sim_now(world),
                todo_key=str(gd.get("todo_key") or ""))
    except Exception:  # noqa: BLE001
        offered, offer_costs = [], {}
    # 成交的地方她不知道在哪：去不了，这一笔不算（规划器不认得的地点会被当成没有这个前提，变成隔空成交）
    far = {a["name"] for a in offered if (a.get("deal") or {}).get("at") and a["deal"]["at"] not in snap.objects}
    offered = [a for a in offered if a["name"] not in far and a["name"].removeprefix("await--") not in far]
    if offered:
        extra.update(offer_costs)
        for a in offered:  # 计划里写的是还原后的动作名（post_request）：代价也记在它名下（交易按那一步另算）
            src = str((a.get("decode_as") or {}).get("action") or "")
            if src and src != contract_types.DEAL and a["name"] in offer_costs:
                extra[src] = max(extra.get(src, 0.0), offer_costs[a["name"]])
        # 她收钱的交易（卖东西给商人）是挣钱的办法：主规划不带，钱不够时再挑
        earn = {**earn, **money.earning_deals(offered)}
        must = dict(must, extra_actions=offered)
    # 两层规划自己处理没学会的动作，所以它的覆盖里不排除 hidden
    upper_over = money.main_overrides(earn, must) if use_money else (must or None)
    base: Optional[Dict[str, Any]] = dict(must)
    if hidden:
        base["exclude_actions"] = sorted(load_config().exclude_actions | hidden)
    base = base or None
    overrides = money.main_overrides(earn, base) if use_money else base
    mode = hierarchy_mode()
    gaps = None
    if mode == "plan":
        # 两层规划（planner/hierarchy.py）：上层挑办法、下层排步骤；不适合分层（None）或下层失败就走原来的路
        import hierarchy

        # 先粗排：她觉得有、却没见过的地方摆上假想的东西（agent/coarse.py）；用上了就只排到走到那里，到了再精排
        guess, made = (snap, {})
        if not know.omniscient:
            try:
                guess, made = coarse.guesses(world, character, snap, conditions)
            except Exception:  # noqa: BLE001
                logger.debug("guesses failed", exc_info=True)
        two = None
        if made:
            two = hierarchy.plan_two_level(guess, character, conditions, hidden=hidden, overrides=upper_over,
                                           pay=pay, coin_weight=weight, extra=extra)
            head = coarse.cut(list(two.plan), made) if two is not None and two.success else None
            if head is None:
                two = None  # 有假想的也排不出来：照她真知道的来，缺什么按那个说
            else:
                if len(head) < len(two.plan):
                    two.lookahead, two.ledger = head[-1][1][-1], None
                    two.plan = head
                two.outline = coarse.told(two.outline, made)
                snap = guess
        if two is None:
            two = hierarchy.plan_two_level(snap, character, conditions, hidden=hidden, overrides=upper_over,
                                           pay=pay, coin_weight=weight, extra=extra)
        if two is not None and two.success:
            buf["domain"], buf["problem"] = two.lower_domain, two.lower_problem
            # 视野外的一步（planner/hierarchy.py _look_first）：计划只排到走过去，到了再规划（game_loop._look_again）
            done = PlanResult(success=True, plan=list(two.plan), engine="two-level" + (LOOK if two.lookahead else ""),
                              domain_str=two.lower_domain, problem_str=two.lower_problem, outline=list(two.outline),
                              ledger=money.settle_ledger(two.ledger, two.plan, snap, spend, earn))
            return _settle_money(world, snap, character, conditions, done, spend, earn, base, buf, extra) \
                if use_money else done
        if two is not None and any(g.kind == "method" for g in two.gaps):
            # 挑的办法做不完整件事：不悄悄换一种更复杂的做法（平面规划），说出来让她自己想
            found = [{"kind": g.kind, "what": g.what} for g in two.gaps]
            return PlanResult(success=False, gaps=found, narrowed=know is not everything and not wide,
                              error=f"What's missing: {'; '.join(g.text() for g in two.gaps)}. ({two.error})")
        if two is not None and two.gaps:
            gaps = two.gaps
    result = plan_compiled(world, character, conditions, overrides=overrides, snapshot=snap)
    buf["domain"] = result.get("domain") or ""
    buf["problem"] = result.get("problem") or ""
    if not result["success"]:
        if know is not everything and not wide:
            return PlanResult(success=False, error=str(result.get("error")), narrowed=True)
        err = f"Compiled PDDL: {result.get('error')}"
        found: List[Dict[str, Any]] = []
        if gaps is None and mode != "off":
            # 缺哪一环：上层加借口（没学会的动作、去不了的地方）再求一次；只说做出什么 / 去哪，不说配方
            import hierarchy

            try:
                gaps = hierarchy.diagnose(snap, character, conditions, hidden=hidden, overrides=upper_over,
                                          pay=pay, coin_weight=weight, extra=extra)
            except Exception:  # noqa: BLE001
                gaps = []
        content = get_content()
        places = know.places if not know.omniscient else ()
        facts = [f["name"] for f in facts_of(world, character)] if not know.omniscient else ()

        def _news(p: Dict[str, Any]) -> bool:
            n = news_for(p, props, places=places, facts=facts, content=content)
            return bool(n["actions"]) or (not know.omniscient and bool(n["places"] or n["facts"]))

        # 没读过、读了能学到东西的：没学会的动作，或者她还不知道的地方、事情（信、地图、告示）
        unread = [(n, p) for n, (label, p) in sorted(snap.objects.items()) if label == "Item" and _news(p)]
        if hidden or unread:
            # 不说缺的是哪条（那等于知道书里写了什么），只说哪些知道的东西里还有没学的。
            # 东西多了只提跟这件事有关的几样（recall：关键词 / 语义），带上说明；
            # 放在最前面，存成卡住的打算时被截断的是后面的 PDDL 错误，不是书名。
            import recall

            query = recall.goal_query(goal_data, conditions)
            picked = recall.rank(query, [((n, p), recall.item_text(n, p, content)) for n, p in unread],
                                 limit=UNREAD_LIMIT, fallback=UNREAD_FALLBACK)
            note = ("There are things you haven't learned how to do yet" if hidden
                    else "There may be places you don't know about yet")
            if picked:
                note += f"; you haven't read: {'; '.join(recall.describe(n, p, content) for n, p in picked)}"
                found += [{"kind": "unread", "what": n} for n, _ in picked]
            err = f"{note}. {err}"
        if gaps:
            err = f"What's missing: {'; '.join(g.text() for g in gaps)}. {err}"
        no = _just_refused(world, character, conditions, goal_data)
        if no:
            err = no
        lacks = _lacks(snap, character, conditions, overrides)
        if lacks:
            err = f"What it takes: {'; '.join(g['what'] for g in lacks)}. {err}"
        able = _who_can(world, snap, character, conditions, lacks, goal_data)
        if able:
            err = f"{'; '.join(_lead_text(g) for g in able)}. {err}"
        found = [{"kind": g.kind, "what": g.what} for g in gaps or []] + lacks + able \
            + _to_get(found, [g["needs"] for g in lacks])
        if not know.omniscient:
            leads = _to_get(_leads(world, character, conditions), [g["needs"] for g in lacks])
            if leads:
                err = f"{'; '.join(_lead_text(g) for g in leads)}. {err}"
                found += leads
        return PlanResult(success=False, error=err, gaps=found)
    result = _cheaper_without(world, character, conditions, overrides, snap, result, extra)
    done = PlanResult(
        success=True,
        plan=list(result["plan"]),
        engine=f"compiled:{result.get('engine', '')}",
        domain_str=result.get("domain") or "",
        problem_str=result.get("problem") or "",
        ledger=money.settle_ledger(result.get("ledger"), result["plan"], snap, spend, earn),
    )
    return _settle_money(world, snap, character, conditions, done, spend, earn, base, buf, extra) if use_money else done


def _cheaper_without(world, character: str, conditions: List[Dict[str, Any]],
                     overrides: Optional[Dict[str, Any]], snap: Any, result: Dict[str, Any],
                     extra: Dict[str, float]) -> Dict[str, Any]:
    """平面规划不比代价（只求办得成）：计划里用了另有代价的动作（点菜：净付的钱 × coin_weight + 转交几步），
    就再求一次不用它们的，两份按"步数 + 另加的代价"取省的。没用到、或不用就办不成，照原计划。"""
    from compiler import load_config, plan_compiled

    import contract_types

    def more(n: str, args: Any) -> float:
        got = contract_types.step_cost(n, list(args))  # 交易：那一笔规划时算的代价
        return extra.get(n, 0.0) if got is None else got

    used = {n for n, args in result.get("plan") or [] if more(n, args)}
    if not used:
        return result

    def cost(plan) -> float:
        return sum(1.0 + more(n, args) for n, args in plan)

    cfg = load_config(overrides)
    # 临时加的动作（post_request--stew）还原成 post_request：不用它们要把这些也排除掉
    over = dict(overrides or {}, exclude_actions=sorted(cfg.exclude_actions | used | {f"{n}--*" for n in used}))
    try:
        alt = plan_compiled(world, character, conditions, overrides=over, snapshot=snap)
    except Exception:  # noqa: BLE001
        return result
    if alt.get("success") and cost(alt["plan"]) < cost(result["plan"]):
        return alt
    return result


DOORS_TRIED = 3  # 挡路的锁门最多试几扇（每扇要规划一次）


def _lead_text(gap: Dict[str, Any]) -> str:
    if gap["kind"] == "find":
        return f"You don't know where to find {gap['what']}"
    import leads

    return leads.lead_text(gap, "You")


def _leads(world: "Neo4jWorld", character: str, conditions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按她知道的做不成时，还能说的线索（只描述，去不去找由她决定）：
    ask / explore：跟要的东西有关的人和地方，最该先去的在前（leads.py）。只凭她知道的，不照实情告诉她差的是什么。"""
    try:
        import leads
        from combat import now as _now

        return leads.gaps(world, character, leads.sought(world, character, conditions), now=_now(world))
    except Exception:  # noqa: BLE001
        logger.debug("explore leads failed", exc_info=True)
        return []


def _coin_weight(props: Dict[str, Any]) -> float:
    """一枚金币顶走几步（比较买和自己做时用）：人物的 coin_weight，默认 1。"""
    try:
        return max(0.0, float(props.get("coin_weight", 1.0)))
    except (TypeError, ValueError):
        return 1.0


def _settle_money(world, snap, character: str, conditions: List[Dict[str, Any]], done: PlanResult,
                  spend, earn, base: Optional[Dict[str, Any]], buf: Dict[str, str],
                  extra: Optional[Dict[str, float]] = None) -> PlanResult:
    """算账：钱够就照原计划；不够就挑挣钱的办法（不动计划要用的东西），带上钱整个再求一次，
    先挣后花的顺序交给规划器。挣不够就如实说差多少、她知道的挣钱门路。"""
    import money
    from compiler import load_config, plan_compiled

    b = money.budget(done.plan, snap, character, spend)
    if b.need <= 0:
        return done
    items = {n for n, (label, _) in snap.objects.items() if label == "Item"}
    reserved = {a for _, args in done.plan for a in args if a in items}
    weight = _coin_weight((snap.objects.get(character) or ("", {}))[1] or {})
    picked = money.choose(money.earning_options(snap, character, earn, reserved, weight), b.need)
    jobs = money.paid_jobs(world, character)
    short = money.short_text(b, [j["text"] for j in jobs])
    gap: Dict[str, Any] = {"kind": "money", "what": b.need}
    if jobs:
        gap["next"] = [j["goal"] for j in jobs]  # 去做就有钱的委托
    cfg = load_config(base)
    jobs_planned = any(str(a.get("name", "")).startswith("fulfil_request--") for a in cfg.extra_actions)
    if picked is None and not jobs_planned:
        return PlanResult(success=False, error=f"What's missing: {short}.", gaps=[gap])
    # 卖东西凑不够、但委托板上有能接的有偿委托：带上钱再求一次，接委托挣钱也排进计划（规划器自己算够不够）
    only_jobs = picked is None
    picked = picked or []
    sold = {o.item for o in picked if o.item}
    wanted = {str(j["kind"]).lower() for j in jobs} if jobs_planned else set()  # 委托板上有人出钱要的：可以交过去

    def _for_a_job(i: str) -> bool:
        p = (snap.objects.get(i) or ("", {}))[1] or {}
        return bool(wanted & {str(p.get("item_kind") or "").lower(), str(p.get("archetype") or "").lower()})

    keep_out = sorted(i for i, h in snap.holder.items()
                      if h == character and i not in reserved and i not in sold and not _for_a_job(i))
    over = {
        "exclude_actions": sorted(cfg.exclude_actions | (set(earn) - {o.action for o in picked})),
        "exclude_items": sorted(cfg.exclude_items | set(keep_out)),
        "keep_items": sorted(cfg.keep_items | sold),  # 要卖的东西：类别没被别的动作用到也不能剪掉
        "require_actions": sorted(cfg.require_actions),
        "extra_actions": list(cfg.extra_actions),
    }
    result = plan_compiled(world, character, conditions, overrides=over, snapshot=snap)
    if result["success"]:
        result = _cheaper_without(world, character, conditions, over, snap, result, extra or {})
    buf["domain"] = result.get("domain") or ""
    buf["problem"] = result.get("problem") or ""
    if not result["success"]:
        if only_jobs:  # 只是试了试接委托：办不成就照实说差多少钱、有哪些门路
            return PlanResult(success=False, error=f"What's missing: {short}.", gaps=[gap])
        return PlanResult(success=False, gaps=[gap],
                          error=f"What's missing: {short}. Compiled PDDL (earning first): {result.get('error')}")
    return PlanResult(
        success=True,
        plan=list(result["plan"]),
        engine=f"money:{result.get('engine', '')}",
        domain_str=result.get("domain") or "",
        problem_str=result.get("problem") or "",
        ledger=money.settle_ledger(result.get("ledger"), result["plan"], snap, spend, earn),
    )


def _as_far_as_known(err: str) -> str:
    from knowledge import knowledge_mode

    if knowledge_mode() == "omniscient" or not err:
        return err
    return f"{err} (as far as you know; explore or ask others)"


def _compiled_fallback(
    world: "Neo4jWorld",
    character: str,
    goal_term: str,
    conditions: List[Dict[str, Any]],
    failed: PlanResult,
    buf: Dict[str, str],
    goal_data: Optional[Dict[str, Any]] = None,
) -> PlanResult:
    """planning.json 的 fallback 里列出的目标：规则规划失败后再用编译 PDDL 试一次。"""
    from compiler import load_config

    if goal_term not in load_config().fallback:
        return failed
    result = _plan_compiled(world, character, conditions, buf, goal_data)
    if result.success:
        return result
    failed.error = f"{failed.error}; {result.error}"
    failed.gaps = list(failed.gaps or []) + list(result.gaps or [])  # 缺的那几环也带上：线索（leads.py）、托人都看它
    return failed


def _plan_for_goal_impl(
    world: "Neo4jWorld",
    character: str,
    goal_data: Dict[str, Any],
    *,
    engines: Optional[List[str]] = None,
    pddl_buf: Optional[Dict[str, str]] = None,
) -> PlanResult:
    from pddl import build_domain, build_problem
    from solver import solve_pddl

    goal_term = goal_data.get("goal", "")
    target = goal_data.get("target_entity")
    converter = GoalToPDDLConverter(world)
    buf = pddl_buf if pddl_buf is not None else {}

    def _finalize(result: PlanResult) -> PlanResult:
        if not result.success:
            return result
        plan = _maybe_prepend_heal(world, character, list(result.plan))
        # 只有闲聊才顺手送点什么；专门去打听、有话要说的，和大模型定的（要送她自己会说），不替她送
        if goal_term == "Gain information" and not (
                goal_data.get("topic") or goal_data.get("about") or goal_data.get("source") == "llm"):
            plan = _maybe_append_give(world, character, target, plan)
        result.plan = plan
        return result

    if goal_term == "Defeat enemy":
        if not target:
            persons = world.list_entities("Person")
            others = [p for p in persons if p != character]
            target = others[0] if others else None
        if not target:
            return PlanResult(success=False, error="Defeat enemy requires target_entity")
        return _finalize(_plan_defeat_enemy(world, character, target))

    if goal_term == "Fulfil request":
        from job_board import open_requests

        reqs = [r for r in open_requests(world, exclude=character) if not target or r["poster"] == target]
        reqs = [r for r in reqs if r.get("taker") in ("", None, character)]  # 别人接了的不归她
        reqs.sort(key=lambda r: r.get("taker") != character)  # 自己答应过的先办
        asked = asked_kind(goal_data, world)
        if not reqs and not (target and asked):
            return PlanResult(success=False, error=f"{target or 'Nobody'} has no open request")
        # 没挂委托、只是当面问过（args 写着要什么）：照样弄来交给他
        poster, kind = (reqs[0]["poster"], reqs[0]["kind"]) if reqs else (str(target), asked)
        # 弄一件他要的那类东西，交到他手上（采集 / 制造 / 购买都行，交给规划器）
        want = [{"op": "has_item", "person": poster, "item": f"kind:{kind}"}]
        return _finalize(_plan_compiled(world, character, want, buf, goal_data))

    if goal_term == "Achieve":
        conditions = goal_data.get("conditions") or []
        if not conditions:
            return PlanResult(success=False, error="Achieve requires conditions")
        if conditions[0].get("op") == "knows_about":
            return _plan_to_know(world, character, conditions[0], engines=engines, buf=buf)
        if goal_data.get("ask_from"):
            import asking

            if asking.lent(world, character, conditions):  # 托的人答应借她了：去拿，不用再托一遍
                goal_data = {k: v for k, v in goal_data.items() if k not in ("method", "ask_from")}
        return _finalize(_plan_compiled(world, character, list(conditions), buf, goal_data))

    if goal_term in ("Collect item", "Accumulate items") and target and str(target).startswith("kind:"):
        from item_chain import load_world_view, plan_obtain

        steps, err = plan_obtain(load_world_view(world, viewer=character, wants=str(target)),
                                  character, str(target))
        if steps is None:
            failed = PlanResult(success=False, error=_as_far_as_known(err), used_rule_based=True)
            want = [{"op": "has_item", "person": "@self", "item": str(target)}]
            return _finalize(_compiled_fallback(world, character, goal_term, want, failed, buf, goal_data))
        return _finalize(PlanResult(
            success=True, plan=steps, engine="rule:chain", used_rule_based=True
        ))

    if goal_term == "Use item":
        from item_chain import kind_ref, load_world_view, parse_kind_ref, plan_use_self

        ref = target or (kind_ref(goal_data["item_kind"]) if goal_data.get("item_kind") else "")
        if not ref:
            return PlanResult(success=False, error="Use item requires an item or item_kind")
        view = load_world_view(world, viewer=character, wants=str(ref))
        kind = parse_kind_ref(str(ref))
        others = 0
        if kind:  # 只说了哪一类：手上替别人放着的不算她的（点名要用那一件的随她）
            import deals
            import ownership

            for n in ownership.others_in_hand(world, character):
                view.items.pop(n, None)
            others = deals._others_held(world, character, kind)  # noqa: SLF001
        steps, err = plan_use_self(view, character, str(ref), craft=bool(goal_data.get("craft")))
        if steps is None:
            # 规则链只认地上现成的物品和交互配方；箱子里的、采集来的（打水、摘浆果……）要靠编译 PDDL
            # 先弄到手再用。采集一直这样；其余看 planning.json 的 fallback 有没有 Use item
            from compiler import load_config
            from rpg_content import gather_yield_kinds

            gather = bool(goal_data.get("craft") and kind and kind in gather_yield_kinds())
            if gather or goal_term in load_config().fallback:
                want = {"op": "has_item", "person": "@self", "item": str(ref), **({"count": others + 1} if others else {})}
                got = _plan_compiled(world, character, [want], buf)
                if got.success:
                    if not got.engine.endswith(LOOK):  # 先去远处看看的那段：到了再规划，吃 / 用那步不接
                        got.plan = list(got.plan) + [(act("consume"), [character, str(ref)])]
                    return _finalize(got)
                err = f"{err}; {got.error}"
        if steps is None:
            return PlanResult(success=False, error=_as_far_as_known(err), used_rule_based=True)
        return _finalize(PlanResult(
            success=True, plan=steps, engine="rule:chain", used_rule_based=True
        ))

    if goal_term in ("Collect item", "Accumulate items", "Strengthen abilities", "Enhance capabilities"):
        if not target:
            items = world.list_entities("Item")
            target = items[0] if items else None
        if not target:
            return PlanResult(success=False, error=f"{goal_term} requires target_entity")
        collected = _plan_collect_item(world, character, target)
        if collected.success:
            return _finalize(collected)
        # 规则只会捡地上的；箱子里的、要先做出来的，交给编译 PDDL 想办法（planning.json fallback）
        want = [{"op": "has_item", "person": "@self", "item": str(target)}]
        got = _compiled_fallback(world, character, goal_term, want, collected, buf, goal_data)
        if not got.success and goal_term in ("Collect item", "Accumulate items"):
            same = _same_kind_instead(world, character, str(target), goal_data, engines=engines, buf=buf)
            if same is not None:
                return same  # 已经 _finalize 过
        return _finalize(got)

    if goal_term == "Use item on":
        if not target:
            try:
                from rules_known import interactions

                held = set(_held_items(world, character))
                for inter in interactions(world, character):
                    if inter.tool in held:
                        target = inter.target
                        break
            except Exception:
                target = None
        if not target:
            return PlanResult(success=False, error="Use item on requires an interaction target")
        goal_data = _with_alert_wants(world, str(target), goal_data)
        from compiler import load_config
        from item_chain import load_world_view, plan_use_on

        prefer_kind = str(
            goal_data.get("item_kind")
            or (goal_data.get("metadata") or {}).get("item_kind")
            or ""
        )
        tool_hint = goal_data.get("tool_hint")
        view = load_world_view(world, viewer=character, **({"try_out": True} if tool_hint else {}))
        if tool_hint and not prefer_kind:
            prefer_kind = view.kind_of(str(tool_hint))
        steps, chain_err = plan_use_on(view, character, target, prefer_kind=prefer_kind,
                                       want=_wanted_change(goal_data))
        if steps is not None:
            return _finalize(PlanResult(success=True, plan=steps, engine="rule:chain", used_rule_based=True))
        failed = PlanResult(success=False, error=chain_err, used_rule_based=True)
        if goal_term not in load_config().fallback:
            return _finalize(failed)
        # 规则链只会捡地上的、现做的；工具在箱子里、要买要采集的，交给编译 PDDL 去拿，最后一段照旧走过去用
        got = _plan_use_on_compiled(world, character, target, prefer_kind, buf, goal_data)
        if got.success:
            return _finalize(got)
        failed.error = f"{chain_err}; {got.error}"
        return _finalize(failed)

    if goal_term == "Interact with":
        if not target:
            try:
                from item_interact import is_interactive_item

                for name in world.list_entities("Item") or []:
                    if is_interactive_item(world, name):
                        target = name
                        break
            except Exception:
                target = None
        if not target:
            return PlanResult(success=False, error="Interact with requires a scripted item/mechanism")
        option = (
            goal_data.get("interact_action")
            or (goal_data.get("metadata") or {}).get("interact_action")
            or goal_data.get("option")
            or ""
        )
        return _finalize(
            _plan_interact_with(
                world, character, target, interact_action=str(option or "")
            )
        )

    if goal_term == "Gain information":
        if target:
            from inner_life import is_player_name, knows_player

            import todos

            # 不主动去缠不熟的玩家；答应过回去跟他说的（约定里的 tell）不算缠
            if (is_player_name(world, str(target)) and not knows_player(world, character, str(target))
                    and not todos.owes_talk(world, character, str(target))):
                return PlanResult(
                    success=False,
                    error=f"{target} is still a stranger; wait for them to come and talk",
                    used_rule_based=True,
                )
        return _finalize(_plan_gain_information(world, character, target, str(goal_data.get("about") or ""),
                                                sure=goal_data.get("source") in SENT))

    if goal_term == "Perform action":
        return _finalize(_plan_perform_action(world, character, goal_data))

    if goal_term == "Go to location":
        return _finalize(_plan_go_to_location(world, character, target, explore=False,
                                              sure=goal_data.get("source") in SENT))

    if goal_term == "Explore unknown location":
        return _finalize(_plan_go_to_location(world, character, target, explore=True,
                                              sure=goal_data.get("source") in SENT))

    goal_facts = converter.convert_goal_to_pddl(goal_data, character)
    action_names, include_predicates = converter.get_actions_for_goal(goal_term)

    # Explore: 目标为 visited，domain 仍用 move
    domain_name = f"aitown3-{goal_term.replace(' ', '-').lower()}"
    problem_name = f"{character}-goal".lower()

    domain_str = build_domain(action_names, domain_name=domain_name)
    problem_str = build_problem(
        world,
        problem_name=problem_name,
        domain_name=domain_name,
        goal_facts=goal_facts,
        include_predicates=include_predicates,
    )
    buf["domain"] = domain_str
    buf["problem"] = problem_str

    result = solve_pddl(domain_str, problem_str, engines=engines)
    if result["success"]:
        return _finalize(PlanResult(
            success=True,
            plan=result["plan"],
            engine=result.get("engine", ""),
            goal_facts=goal_facts,
        ))

    # 回退：Go to location / Explore 用纯寻路
    if goal_term in ("Go to location", "Explore unknown location") and target:
        from pddl import build_pathfinding_pddl

        domain, problem = build_pathfinding_pddl(world, character, target)
        buf["domain"] = domain
        buf["problem"] = problem
        pf = solve_pddl(domain, problem, engines=engines)
        if pf["success"]:
            return _finalize(PlanResult(
                success=True,
                plan=pf["plan"],
                engine=pf.get("engine", ""),
                goal_facts=goal_facts,
            ))
        return PlanResult(
            success=False,
            error=pf.get("error"),
            goal_facts=goal_facts,
        )

    return PlanResult(
        success=False,
        error=result.get("error", "Planning failed"),
        goal_facts=goal_facts,
    )
