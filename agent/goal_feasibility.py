"""
目标可行性门闩 — 校验实体类型、已满足、可规划性后再选目标。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from goal_planner import plan_for_goal

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

SOCIAL_GOALS = frozenset({"Gain information", "Defeat enemy"})
LOCATION_GOALS = frozenset({"Go to location", "Explore unknown location"})
ITEM_GOALS = frozenset({
    "Collect item",
    "Accumulate items",
    "Strengthen abilities",
    "Enhance capabilities",
})
USE_ON_GOALS = frozenset({"Use item on"})
USE_SELF_GOALS = frozenset({"Use item"})
INTERACT_GOALS = frozenset({"Interact with"})
# target_entity = 内容包里只需本人参与的动作名（如 sleep）
PERFORM_GOALS = frozenset({"Perform action"})


@dataclass
class FeasibilityResult:
    ok: bool
    goal_data: Dict[str, Any]
    reason: str = ""
    already_satisfied: bool = False
    plan: Optional[List[Tuple[str, List[str]]]] = None
    engine: str = ""
    gaps: List[Dict[str, Any]] = field(default_factory=list)  # 做不成时缺的那几环（goal_planner.PlanResult.gaps）
    ledger: Optional[Any] = None  # 计划的得失（goal_planner.PlanResult.ledger）
    outline: List[str] = field(default_factory=list)  # 先去远处看看时，到了以后大致做什么


def _entity_exists(world: "Neo4jWorld", name: str, label: str) -> bool:
    # 按名字查（名字有索引），不把这个标签的全部名字列出来
    return bool(world.run_query(f"MATCH (n:{label} {{name: $n}}) RETURN 1 AS x LIMIT 1", n=name))


def _is_dead(world: "Neo4jWorld", person: str) -> bool:
    rows = world.run_query(
        """
        MATCH (p:Person {name: $n})
        RETURN coalesce(p.dead, false) AS dead, coalesce(p.hp, 0) AS hp
        LIMIT 1
        """,
        n=person,
    )
    if not rows:
        return True
    return bool(rows[0].get("dead")) or int(rows[0].get("hp") or 0) <= 0


def _person_location(world: "Neo4jWorld", person: str) -> Optional[str]:
    rows = world.run_query(
        "MATCH (p:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS loc LIMIT 1",
        n=person,
    )
    return rows[0]["loc"] if rows else None


def _holds_item(world: "Neo4jWorld", person: str, item: str) -> bool:
    rows = world.run_query(
        "MATCH (p:Person {name: $c})-[:HAS_ITEM]->(i:Item {name: $i}) RETURN i.name AS n LIMIT 1",
        c=person,
        i=item,
    )
    return bool(rows)


def get_accepts_from(world: "Neo4jWorld", name: str, label: str) -> List[str]:
    rows = world.run_query(
        f"MATCH (e:{label} {{name: $n}}) RETURN e.accepts_from AS a LIMIT 1",
        n=name,
    )
    raw = rows[0].get("a") if rows else None
    if isinstance(raw, str):
        try:
            import json

            raw = json.loads(raw)
        except Exception:
            raw = []
    return [str(x) for x in (raw or []) if x]


def _holds_kind(world: "Neo4jWorld", person: str, kind: str) -> bool:
    rows = world.run_query(
        """
        MATCH (p:Person {name: $c})-[:HAS_ITEM]->(i:Item)
        WHERE toLower(coalesce(i.item_kind, '')) = $k
        RETURN i.name AS n LIMIT 1
        """,
        c=person,
        k=kind.lower(),
    )
    return bool(rows)


def _visited(world: "Neo4jWorld", person: str, loc: str) -> bool:
    rows = world.run_query(
        "MATCH (p:Person {name: $n})-[:VISITED]->(l:Location {name: $loc}) RETURN l.name AS n LIMIT 1",
        n=person,
        loc=loc,
    )
    return bool(rows)


def sanitize_goal_target(
    world: "Neo4jWorld",
    character: str,
    goal: str,
    target_entity: Optional[str],
) -> Tuple[Optional[str], Optional[str]]:
    """
    校验并修正 target_entity。
    Returns: (sanitized_target_or_None, error_or_None)
    """
    if not target_entity:
        return None, None
    t = target_entity.strip()
    if not t:
        return None, None

    if goal in SOCIAL_GOALS:
        if t == character:
            return None, "Social/combat goals cannot target yourself"
        if not _entity_exists(world, t, "Person"):
            # 尝试地点（Gain information 允许探索地点）
            if goal == "Gain information" and _entity_exists(world, t, "Location"):
                return t, None
            return None, f"Unknown person: {t}"
        if _is_dead(world, t) and goal == "Defeat enemy":
            return None, f"{t} is dead and cannot be a defeat target"
        if _is_dead(world, t) and goal == "Gain information":
            return None, f"{t} is dead and cannot be talked to"
        return t, None

    if goal in LOCATION_GOALS:
        if not _entity_exists(world, t, "Location"):
            return None, f"Unknown location: {t}"
        return t, None

    if t.startswith("kind:") and goal in ITEM_GOALS | USE_SELF_GOALS:
        return t, None

    if goal in PERFORM_GOALS:
        from registry import get_registry

        action = get_registry().get(t)
        if action is None:
            return None, f"Unknown action: {t}"
        # 参数个数由规划器对照 args 检查（执行者 + args）
        return t, None

    if goal in USE_SELF_GOALS:
        if not _entity_exists(world, t, "Item"):
            return None, f"Unknown item: {t}"
        rows = world.run_query(
            "MATCH (i:Item {name: $n}) RETURN coalesce(i.portable, true) AS portable LIMIT 1", n=t,
        )
        if rows and rows[0].get("portable") is False:
            # 固定的东西拿不起来，"用"它只能是从它那儿取东西（水龙头 → 用一份水）；
            # 照原样规划会卡在"拿不起来"，还会被当成缺线索记成打算，一直挂着
            from rpg_content import gather_yield_kind

            made = gather_yield_kind(world, t)
            if made:
                return f"kind:{made}", None
            return None, f"{t} is fixed in place and can't be used up; use Use item on or Interact instead"
        return t, None

    if goal in ITEM_GOALS:
        if not _entity_exists(world, t, "Item"):
            return None, f"Unknown item: {t}"
        rows = world.run_query(
            """
            MATCH (i:Item {name: $n})
            RETURN coalesce(i.item_kind, '') AS kind, coalesce(i.portable, true) AS portable
            LIMIT 1
            """,
            n=t,
        )
        if rows:
            kind = str(rows[0].get("kind") or "").lower()
            if kind == "door" or rows[0].get("portable") is False:
                return None, f"{t} is not pickable; use Use item on instead"
        return t, None

    if goal in USE_ON_GOALS:
        # 世界交互表中的目标（门 / 人物 / 物品）优先
        try:
            from world_interactions import tools_for_target

            if tools_for_target(t):
                if _entity_exists(world, t, "Person") or _entity_exists(world, t, "Item"):
                    return t, None
        except Exception:
            pass
        for label in ("Item", "Person"):
            if _entity_exists(world, t, label) and get_accepts_from(world, t, label):
                return t, None
        if not _entity_exists(world, t, "Item"):
            return None, f"Unknown interaction target: {t}"
        rows = world.run_query(
            """
            MATCH (i:Item {name: $n})
            RETURN coalesce(i.item_kind, '') AS kind
            LIMIT 1
            """,
            n=t,
        )
        if not rows or str(rows[0].get("kind") or "").lower() != "door":
            return None, f"{t} is not a valid interaction target (no effects_on / accepts_from)"
        return t, None

    if goal in INTERACT_GOALS:
        if not _entity_exists(world, t, "Item"):
            return None, f"Unknown mechanism/item: {t}"
        try:
            from item_interact import is_interactive_item

            if not is_interactive_item(world, t):
                return None, f"{t} has no interactive script (behavior/interactive)"
        except Exception:
            return None, f"{t} interaction script unavailable"
        return t, None

    # 通用：任一类实体
    for label in ("Person", "Location", "Item"):
        if _entity_exists(world, t, label):
            if label == "Person" and t == character and goal in SOCIAL_GOALS:
                return None, "Cannot target yourself"
            return t, None
    return None, f"Unknown entity: {t}"


def _already_done(world: "Neo4jWorld", item: str, action: str) -> bool:
    """机关的这个动作已经做过、现在做不了了：它要改的那样已经是改完的样子（绞盘转过了，闸门已经开着）。"""
    from graph_ops import get_property
    from item_scripts import load_item_script, match_action

    specs = [a for a in load_item_script(world, item).get("actions") or [] if isinstance(a, dict)]
    action = match_action([(a.get("id"), a.get("label")) for a in specs], action)
    spec = next((a for a in specs if action and a.get("id") == action), {})
    after = {(e.get("entity"), e.get("prop")): (e.get("label") or "Item", e.get("value"))
             for e in spec.get("effects") or [] if e.get("op") == "set_prop"}
    for need in spec.get("requires") or []:
        label, value = after.get((need.get("entity"), need.get("prop")), ("", None))
        entity = str(need.get("entity") or "")
        if need.get("op") != "prop_eq" or not label or entity.startswith("@") or need.get("value") == value:
            continue
        if get_property(world, entity, label, need["prop"]) == value:
            return True
    return False


def is_goal_satisfied(
    world: "Neo4jWorld",
    character: str,
    goal: str,
    target_entity: Optional[str],
    *,
    interact_action: Optional[str] = None,
    args: Optional[List[Any]] = None,
    check_idle: bool = True,
) -> bool:
    if goal in LOCATION_GOALS and target_entity:
        if goal == "Go to location":
            return _person_location(world, character) == target_entity
        if goal == "Explore unknown location":
            return _visited(world, character, target_entity)
    if goal in ITEM_GOALS and target_entity:
        if target_entity.startswith("kind:"):
            return _holds_kind(world, character, target_entity[len("kind:"):])
        return _holds_item(world, character, target_entity)
    if goal in USE_ON_GOALS and target_entity:
        # 人物目标：交互仍可用则未满足（例如尚未用药）
        try:
            from world_interactions import tools_for_target

            tools = tools_for_target(target_entity)
        except Exception:
            tools = []
        if tools and _entity_exists(world, target_entity, "Person"):
            return False
        rows = world.run_query(
            """
            MATCH (i:Item {name: $n})
            RETURN coalesce(i.locked, false) AS locked,
                   coalesce(i.item_kind, '') AS kind
            LIMIT 1
            """,
            n=target_entity,
        )
        if not rows:
            return False
        return str(rows[0].get("kind") or "").lower() == "door" and not bool(rows[0].get("locked"))
    if goal in INTERACT_GOALS and target_entity:
        # 具体临时 action（chop / turn_…）是一次性候选，不当作「谜题已解」
        opt = (interact_action or "").strip()
        if opt and opt not in ("auto", "_", "-"):
            return _already_done(world, target_entity, opt)
        try:
            from item_interact import interaction_success

            return bool(interaction_success(world, target_entity))
        except Exception:
            return False
    if goal == "Gain information" and target_entity:
        # 地点目标：已到达即满足
        if _entity_exists(world, target_entity, "Location"):
            return _person_location(world, character) == target_entity
        # 人物目标：不能偷看 NPC 私有知识图来判断「还有没有情报」。
        # 是否再问，交给情境（记忆 / 已知线索）由 LLM 决定；此处永不预判满足。
        if _entity_exists(world, target_entity, "Person"):
            return False
        return False
    if goal == "Fulfil request" and target_entity:
        from job_board import open_requests

        if any(r["poster"] == target_entity for r in open_requests(world)):
            return False
        # 没挂委托、只是当面要过：他手上有了那类东西才算办成
        from goal_planner import asked_kind

        asked = asked_kind({"args": list(args or [])}, world)
        return not asked or _holds_kind(world, target_entity, asked)
    if goal == "Defeat enemy" and target_entity:
        return _is_dead(world, target_entity)
    if goal in PERFORM_GOALS and target_entity:
        # 进入持续状态的动作：已在该状态即满足
        from action import get_property
        from registry import get_registry

        enter = getattr(get_registry().get(target_entity), "enter_state", None)
        if bool(enter) and get_property(world, character, "Person", "state") == enter:
            return True
        return check_idle and bool(idle_note(world, character, target_entity, args))
    return False


def _changes_nothing(world: "Neo4jWorld", effect: Dict[str, Any], ctx: Dict[str, str]) -> bool:
    """动作声明的这条效果现在做了也不变（把已经是 false 的 needs_care 再设成 false）。没属性当 false / 0。"""
    if not isinstance(effect, dict) or effect.get("op") != "set_prop":
        return False
    from action import get_property

    ref = str(effect.get("entity") or "")
    name = ctx.get(ref[1:], ref) if ref.startswith("@") else ref
    now = get_property(world, name, str(effect.get("label") or "Item"), str(effect.get("prop") or ""))
    want = effect.get("value")
    return now == want or (now is None and want in (False, 0, "", None))


def idle_note(world: "Neo4jWorld", character: str, action: str, args: Optional[List[Any]] = None) -> str:
    """做了也什么都不会变：动作自己没有效果，规则（after/2）推出来的又全是 note
    （如"Plot1 里的萝卜浇过水了，在长"）。返回那句话；有事可做 / 说不准返回 ""。"""
    try:
        from content import get_content
        from goal_terms import auto_param
        from rulebook import ask, event

        spec = get_content().actions.get(action) or {}
        if not spec:
            return ""
        given = [str(a) for a in (args or [])]
        params: Dict[str, Any] = {}
        for i, p in enumerate(spec.get("params") or []):
            if i == 0 and p.get("type") == "Person":
                params[p["name"]] = character
            elif auto_param(p):
                params[p["name"]] = character if p.get("type") == "Person" else _person_location(world, character)
            elif given:
                params[p["name"]] = given.pop(0)
            else:
                return ""  # 没点名要做在哪件东西上：说不准
        # 学东西的动作：那件东西里已经没有她没学到的了（读过的书再读一遍）
        from graph_ops import check_condition, render_text

        ctx = {k: str(v) for k, v in params.items()}
        for cond in spec.get("requires") or []:
            if cond.get("op") == "teaches" and cond.get("person"):
                ok, why = check_condition(world, cond, ctx)
                if not ok:
                    return why or render_text(str(cond.get("message") or "nothing new to learn"), ctx)
        if not all(_changes_nothing(world, e, ctx) for e in spec.get("effects") or []):
            return ""
        effects = ask(world, "E", f"after({event(action, params)}, E)")
    except Exception:  # noqa: BLE001
        return ""
    if not effects or not all(isinstance(e, dict) and e.get("op") == "note" for e in effects):
        return ""
    return " ".join(str(e.get("text") or "").strip() for e in effects).strip() or "nothing would change"


def assess_goal(
    world: "Neo4jWorld",
    character: str,
    goal_data: Dict[str, Any],
    *,
    engines: Optional[List[str]] = None,
    skip_plan: bool = False,
) -> FeasibilityResult:
    """校验目标并可选预规划。目标或排出来的计划要用到隐身的人（stealth.py）：做不成。"""
    from stealth import blocked

    why = blocked(world, character, goal_data)
    if why:
        return FeasibilityResult(ok=False, goal_data=dict(goal_data or {}), reason=why)
    res = _assess_goal(world, character, goal_data, engines=engines, skip_plan=skip_plan)
    why = blocked(world, character, res.goal_data, res.plan) if res.ok else ""
    return FeasibilityResult(ok=False, goal_data=res.goal_data, reason=why) if why else res


def _assess_goal(
    world: "Neo4jWorld",
    character: str,
    goal_data: Dict[str, Any],
    *,
    engines: Optional[List[str]] = None,
    skip_plan: bool = False,
) -> FeasibilityResult:
    cleaned = dict(goal_data or {})
    if not cleaned.get("goal") and cleaned.get("final_goal"):
        cleaned["goal"] = cleaned.get("final_goal")
    # 规范化 interact_action
    ia = (
        cleaned.get("interact_action")
        or (cleaned.get("metadata") or {}).get("interact_action")
        or cleaned.get("option")
        or ""
    )
    ia = str(ia or "").strip()
    if ia:
        cleaned["interact_action"] = ia
        meta = dict(cleaned.get("metadata") or {})
        meta["interact_action"] = ia
        cleaned["metadata"] = meta

    goal = (cleaned.get("goal") or "").strip()
    if not goal:
        return FeasibilityResult(ok=False, goal_data=cleaned, reason="Missing goal")

    raw_target = cleaned.get("target_entity")
    target, err = sanitize_goal_target(world, character, goal, raw_target)
    cleaned["target_entity"] = target
    if err and raw_target:
        cleaned["confidence"] = float(cleaned.get("confidence") or 0.5) * 0.5
        if goal in (
            SOCIAL_GOALS | LOCATION_GOALS | ITEM_GOALS | USE_ON_GOALS | USE_SELF_GOALS
            | INTERACT_GOALS | PERFORM_GOALS
        ):
            return FeasibilityResult(ok=False, goal_data=cleaned, reason=err)

    idle = idle_note(world, character, str(target or ""), cleaned.get("args")) if goal in PERFORM_GOALS else ""
    if idle or is_goal_satisfied(
        world, character, goal, target, interact_action=cleaned.get("interact_action"),
        args=cleaned.get("args"), check_idle=False,
    ):
        return FeasibilityResult(
            ok=True,
            goal_data=cleaned,
            reason=f"Nothing to do there now: {idle}" if idle else "Goal already satisfied",
            already_satisfied=True,
            plan=[],
            engine="satisfied",
        )

    if skip_plan:
        return FeasibilityResult(ok=True, goal_data=cleaned, reason="ok")

    plan_result = plan_for_goal(
        world,
        character,
        cleaned,
        engines=engines or ["unified_planning", "bfs"],
    )
    if not plan_result.success:
        return FeasibilityResult(
            ok=False,
            goal_data=cleaned,
            reason=plan_result.error or "Planning failed",
            engine=plan_result.engine,
            gaps=list(getattr(plan_result, "gaps", None) or []),
        )
    retarget = str(getattr(plan_result, "retarget", "") or "")
    if retarget and retarget != cleaned.get("target_entity"):
        # 点名的那件弄不到，规划器换成了同类随便一件：目标跟着改（办成没有按这类算，不再盯着那一件）
        cleaned["instead_of"] = cleaned.get("target_entity")
        cleaned["target_entity"] = retarget
    return FeasibilityResult(
        ok=True,
        goal_data=cleaned,
        reason="ok",
        already_satisfied=not plan_result.plan,
        plan=list(plan_result.plan),
        engine=plan_result.engine,
        ledger=getattr(plan_result, "ledger", None),
        outline=list(getattr(plan_result, "outline", None) or []),
    )


def _candidate_score(cand: Dict[str, Any]) -> float:
    return (
        float(cand.get("priority") or 0.5) * 0.6
        + float(cand.get("confidence") or 0.5) * 0.4
    )


def goal_key(goal_data: Optional[Dict[str, Any]]) -> str:
    """一个目标的键：同一件事（动作、对象、参数、条件都一样）键就一样。记失败、排除失败过的都用它。"""
    if not goal_data:
        return ""
    ia = goal_data.get("interact_action") or (goal_data.get("metadata") or {}).get("interact_action") or ""
    args = ",".join(str(a) for a in goal_data.get("args") or [])
    conds = json.dumps(goal_data["conditions"], sort_keys=True) if goal_data.get("conditions") else ""
    return f"{goal_data.get('goal')}|{goal_data.get('target_entity')}|{ia}|{args}" + (f"|{conds}" if conds else "")


def filter_feasible_candidates(
    world: "Neo4jWorld",
    character: str,
    candidates: List[Dict[str, Any]],
    *,
    engines: Optional[List[str]] = None,
    exclude_goals: Optional[List[str]] = None,
    stop_after_first: bool = False,
) -> List[FeasibilityResult]:
    """按分数从高到低做可行性规划。

    stop_after_first=True 时找到第一个可执行计划即停（避免 3 个候选各跑一遍 PDDL）。
    """
    exclude = set(exclude_goals or [])
    normalized: List[Dict[str, Any]] = []
    for cand in candidates:
        c = dict(cand or {})
        if not c.get("goal") and c.get("final_goal"):
            c["goal"] = c.get("final_goal")
        # 只写了 "目标|对象" 的 exclude 键：不管参数，都排除
        if goal_key(c) in exclude or f"{c.get('goal')}|{c.get('target_entity')}" in exclude:
            continue
        normalized.append(c)
    normalized.sort(key=_candidate_score, reverse=True)

    out: List[FeasibilityResult] = []
    for c in normalized:
        result = assess_goal(world, character, c, engines=engines)
        if goal_key(result.goal_data) in exclude:
            continue  # 对象换成真名以后，正是刚失败过的那件
        if result.ok and not result.already_satisfied:
            out.append(result)
            if stop_after_first:
                break
        elif result.ok and result.already_satisfied:
            continue
    return out


def pick_best_feasible(
    world: "Neo4jWorld",
    character: str,
    candidates: List[Dict[str, Any]],
    *,
    engines: Optional[List[str]] = None,
    exclude_goals: Optional[List[str]] = None,
) -> Optional[FeasibilityResult]:
    feasible = filter_feasible_candidates(
        world,
        character,
        candidates,
        engines=engines,
        exclude_goals=exclude_goals,
        stop_after_first=True,
    )
    return feasible[0] if feasible else None
