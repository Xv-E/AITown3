"""
物品交互 — 物品上能做的动作（声明式 requires / effects，见 ephemeral_action_dsl.py）。

来源（优先级从高到低）：
  1. 作者写在物品脚本 script.actions 里的 —— 可预期，玩家每次看到的都一样
  2. 之前发明并存在物品上的
  3. 当场让 LLM 发明（AITOWN3_INVENT_ACTIONS=1 才开；默认关闭）

PDDL 编译器把这些动作和内容包动作一样编进规划。
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

logger = logging.getLogger(__name__)

_LAST_RESULT: Optional[Dict[str, Any]] = None
FORCE_MOCK: bool = False

# 并行规划时多个 NPC 可能同时为同一物品生成临时 actions：每个物品只生成一次
_item_locks: Dict[str, threading.Lock] = {}
_item_locks_guard = threading.Lock()


def _item_lock(item: str) -> threading.Lock:
    with _item_locks_guard:
        return _item_locks.setdefault(item, threading.Lock())


def invention_enabled() -> bool:
    """是否允许 LLM 当场为物品发明动作（默认关：世界要可预期）。"""
    return os.environ.get("AITOWN3_INVENT_ACTIONS", "0") == "1"


def take_last_interact_result() -> Optional[Dict[str, Any]]:
    global _LAST_RESULT
    r = _LAST_RESULT
    _LAST_RESULT = None
    return r


def peek_last_interact_result() -> Optional[Dict[str, Any]]:
    return _LAST_RESULT


def is_interactive_item(world: "Neo4jWorld", name: str) -> bool:
    from item_scripts import load_item_script

    script = load_item_script(world, name)
    if not script:
        return False
    if script.get("actions"):
        return True
    if script.get("interactive") is True:
        return True
    if (script.get("behavior") or "").strip():
        return True
    kind = str(script.get("kind") or "").lower()
    return kind in ("interactive", "puzzle", "mechanism", "device", "tree")


def item_state_snapshot(world: "Neo4jWorld", name: str) -> Dict[str, Any]:
    from action import get_property
    from item_scripts import load_item_script

    script = load_item_script(world, name)
    props = list(script.get("state_props") or [])
    for p in ("fuel", "lit", "locked", "solved", "facing", "steps", "phase", "unlocked"):
        if p not in props:
            props.append(p)
    snap: Dict[str, Any] = {"name": name}
    rows = world.run_query(
        """
        MATCH (i:Item {name: $n})
        RETURN coalesce(i.item_kind, '') AS item_kind,
               coalesce(i.description, '') AS description
        LIMIT 1
        """,
        n=name,
    )
    if rows:
        snap["item_kind"] = rows[0].get("item_kind")
        snap["description"] = rows[0].get("description")
    for p in props:
        snap[p] = get_property(world, name, "Item", p)
    snap["lore"] = (script.get("lore") or "").strip()
    snap["behavior"] = (script.get("behavior") or script.get("lore") or "").strip()
    return snap


def generate_interaction_options(
    world: "Neo4jWorld",
    actor: str,
    item: str,
    *,
    force_mock: bool = False,
    memory=None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """
    发现/刷新该物品上的临时 actions（类代码），返回选项列表。
    兼容旧 API：options[].id / label；并附带 actions[].source_code。
    """
    from ephemeral_action_dsl import load_actions_from_item
    from trace_util import record_trace

    if not is_interactive_item(world, item):
        return {"ok": False, "error": f"{item} isn't something you can interact with", "options": [], "actions": []}

    existing = load_actions_from_item(world, item)
    if (existing and not refresh) or not invention_enabled():
        return {
            "ok": True,
            "options": action_options(world, actor, item, existing),
            "actions": [a.to_dict() for a in existing],
            "source": "authored_or_cached" if existing else "none",
            "state": item_state_snapshot(world, item),
        }

    bundled = synthesize_ephemeral_actions(
        world, actor, item, force_mock=force_mock or FORCE_MOCK, memory=memory
    )
    actions = bundled.get("actions") or []
    options = [
        {"id": a["id"], "label": a.get("label") or a["id"], "hint": "", "source_code": a.get("source_code")}
        for a in actions
        if a.get("id")
    ]
    record_trace(
        kind="item_ephemeral_actions",
        prompt=f"synthesize actions for {item}",
        raw=(bundled.get("raw_code") or "")[:4000],
        ok=bool(actions),
        error=bundled.get("error") or "",
        meta={"actor": actor, "item": item, "source": bundled.get("source"), "n": len(actions)},
    )
    return {
        "ok": True,
        "options": options,
        "actions": actions,
        "source": bundled.get("source"),
        "raw_code": bundled.get("raw_code"),
        "state": item_state_snapshot(world, item),
        "error": bundled.get("error"),
    }


def action_options(world: "Neo4jWorld", actor: str, item: str, actions: List[Any]) -> List[Dict[str, Any]]:
    """给 UI 的选项：每个动作此刻能不能做、为什么不能。"""
    from ephemeral_action_dsl import check_ephemeral

    out = []
    for a in actions:
        ok, why = check_ephemeral(world, a, actor=actor, target=item) if actor else (True, "ok")
        out.append({
            "id": a.id,
            "label": a.label,
            "available": ok,
            "reason": "" if ok else why,
            "source_code": a.source_code,
        })
    return out


def ensure_ephemeral_actions(
    world: "Neo4jWorld",
    actor: str,
    item: str,
    *,
    force_mock: bool = False,
    memory=None,
    refresh: bool = False,
) -> List[Any]:
    """物品能做的动作：作者写的 / 已存的；都没有且允许发明时才让 LLM 当场写。"""
    from ephemeral_action_dsl import EphemeralAction, load_actions_from_item

    with _item_lock(item):
        if not refresh or not invention_enabled():
            existing = load_actions_from_item(world, item)
            if existing or not invention_enabled():
                return existing
        synth = synthesize_ephemeral_actions(
            world, actor, item, force_mock=force_mock or FORCE_MOCK, memory=memory
        )
    return [
        EphemeralAction.from_dict(a)
        for a in (synth.get("actions") or [])
        if a.get("id")
    ]


def ephemeral_action_goal_candidates(
    world: "Neo4jWorld",
    actor: str,
    *,
    force_mock: bool = False,
    memory=None,
    same_location_only: bool = True,
    prune: bool = True,
    max_per_item: int = 2,
    max_total: int = 4,
    context: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    每个临时 action 变成一条规划候选；默认剪枝，避免同地动作爆炸。
    """
    from action import get_person_location

    actor_loc = get_person_location(world, actor)
    if same_location_only:  # 只看她这里的东西（按地点查），不把全世界的物品逐个过一遍
        names = [r["name"] for r in world.run_query(
            "MATCH (:Location {name: $loc})<-[:LOCATED_AT]-(i:Item) RETURN DISTINCT i.name AS name ORDER BY name",
            loc=actor_loc) or [] if r.get("name")] if actor_loc else []
    else:
        names = world.list_entities("Item") or []
    items = [name for name in names if is_interactive_item(world, name)]

    ctx = dict(context or {})
    ctx.setdefault("actor", actor)
    ctx.setdefault("location", actor_loc)
    need_hints = _actor_need_hints(world, actor, ctx)

    out: List[Dict[str, Any]] = []
    for item in items:
        try:
            actions = ensure_ephemeral_actions(
                world,
                actor,
                item,
                force_mock=force_mock or FORCE_MOCK,
                memory=memory,
            )
        except Exception as e:
            logger.warning("ensure ephemeral for %s failed: %s", item, e)
            continue
        for a in actions:
            aid = getattr(a, "id", None) or (a.get("id") if isinstance(a, dict) else "")
            label = getattr(a, "label", None) or (a.get("label") if isinstance(a, dict) else "") or aid
            if not aid:
                continue
            if any(e.get("op") == "set_prop" and e.get("prop") == "locked" for e in getattr(a, "effects", None) or []):
                continue  # 开锁、上锁的机关：要过那扇门的人才去动，不当随手的事做
            pri, tags = _score_ephemeral_action(
                aid=str(aid),
                label=str(label),
                item=item,
                need_hints=need_hints,
            )
            out.append(
                {
                    "goal": "Interact with",
                    "target_entity": item,
                    "interact_action": aid,
                    "priority": pri,
                    "confidence": 0.75,
                    "source": "ephemeral_action",
                    "reason": f"{label} — temporary action on {item}",
                    "reasoning": f"{label} — temporary action on {item}",
                    "metadata": {
                        "interact_action": aid,
                        "action_label": label,
                        "host_item": item,
                        "prune_tags": tags,
                    },
                }
            )

    if prune:
        out = prune_ephemeral_candidates(
            out,
            max_per_item=max_per_item,
            max_total=max_total,
            need_hints=need_hints,
        )
    return out


# 实用 / 观赏 动词
_UTIL_KEYS = (
    "chop", "harvest", "gather", "cut", "fuel", "solve", "unlock", "open",
    "cook", "roast", "light", "feed", "fill", "craft", "repair", "turn",
    "rotate", "press", "pull", "push", "activate", "use",
)
_FLAVOR_KEYS = ("examine", "look", "inspect", "study", "observe", "read", "admire")


def _actor_need_hints(
    world: "Neo4jWorld",
    actor: str,
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    """从目标 / 篝火 / 背包抽一点剪枝信号（不跑 LLM）。"""
    from action import get_property

    hints: Dict[str, Any] = {
        "want_wood": False,
        "want_puzzle": False,
        "want_food": False,
        "text": "",
    }
    texts: List[str] = []
    for key in ("goal", "current_goal", "reason", "routine_activity"):
        v = ctx.get(key)
        if v:
            texts.append(str(v))
    try:
        g = get_property(world, actor, "Person", "goal")
        if g:
            texts.append(str(g))
    except Exception:
        pass

    blob = " ".join(texts).lower()
    hints["text"] = blob
    if any(k in blob for k in ("wood", "柴", "砍", "伐", "fuel", "fire", "篝火", "campfire", "chop")):
        hints["want_wood"] = True
    if any(k in blob for k in ("dial", "puzzle", "solve", "unlock", "机关", "谜")):
        hints["want_puzzle"] = True
    if any(k in blob for k in ("food", "meal", "berry", "吃", "餐", "hunger")):
        hints["want_food"] = True

    # 火势紧急 → 偏向取木 / 有用交互
    try:
        from world_systems import get_campfire_status

        st = get_campfire_status(world)
        if st and (st.get("low") or st.get("out")):
            hints["want_wood"] = True
            hints["fire_urgent"] = True
    except Exception:
        pass

    # 已有木头则略降 chop 优先级（仍可保留）
    try:
        rows = world.run_query(
            """
            MATCH (p:Person {name: $n})-[:HAS_ITEM]->(i:Item)
            WHERE toLower(coalesce(i.item_kind, '')) = 'wood'
               OR toLower(i.name) CONTAINS 'wood'
            RETURN count(i) AS n
            """,
            n=actor,
        )
        if rows and int(rows[0].get("n") or 0) > 0:
            hints["has_wood"] = True
    except Exception:
        pass
    return hints


def _score_ephemeral_action(
    *,
    aid: str,
    label: str,
    item: str,
    need_hints: Dict[str, Any],
) -> tuple:
    low = f"{aid} {label} {item}".lower()
    tags: List[str] = []
    pri = 0.55

    is_util = any(k in low for k in _UTIL_KEYS)
    is_flavor = any(k in low for k in _FLAVOR_KEYS) and not is_util
    if is_util:
        pri = 0.68
        tags.append("util")
    if is_flavor:
        pri = 0.40
        tags.append("flavor")

    if any(k in low for k in ("chop", "harvest", "gather", "cut", "wood")):
        tags.append("wood")
        if need_hints.get("want_wood"):
            pri += 0.18
        if need_hints.get("has_wood") and not need_hints.get("fire_urgent"):
            pri -= 0.08
    if any(k in low for k in ("turn", "rotate", "solve", "unlock", "dial")):
        tags.append("puzzle")
        if need_hints.get("want_puzzle"):
            pri += 0.14
    if need_hints.get("fire_urgent") and "wood" in tags:
        pri += 0.08

    # 文本里直接出现 action id
    blob = need_hints.get("text") or ""
    if aid and aid.lower() in blob:
        pri += 0.12
        tags.append("goal_match")

    pri = max(0.15, min(0.95, pri))
    return pri, tags


def prune_ephemeral_candidates(
    candidates: List[Dict[str, Any]],
    *,
    max_per_item: int = 2,
    max_total: int = 4,
    need_hints: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    剪枝规则：
    1) 同物品有实用动作时，丢掉 examine/look 等观赏类
    2) 每物品最多 max_per_item（按 priority）
    3) 全局最多 max_total
    """
    if not candidates:
        return []

    by_item: Dict[str, List[Dict[str, Any]]] = {}
    for c in candidates:
        item = str(c.get("target_entity") or "")
        by_item.setdefault(item, []).append(c)

    kept: List[Dict[str, Any]] = []
    for item, rows in by_item.items():
        has_util = any(
            "util" in (r.get("metadata") or {}).get("prune_tags") or []
            or _is_util_id(str(r.get("interact_action") or ""))
            for r in rows
        )
        filtered = []
        for r in rows:
            aid = str(r.get("interact_action") or "").lower()
            tags = (r.get("metadata") or {}).get("prune_tags") or []
            flavor = "flavor" in tags or _is_flavor_id(aid)
            if has_util and flavor:
                continue
            filtered.append(r)
        if not filtered:
            filtered = list(rows)  # 全是 flavor 时至少留
        filtered.sort(
            key=lambda x: float(x.get("priority") or 0),
            reverse=True,
        )
        kept.extend(filtered[: max(1, max_per_item)])

    kept.sort(key=lambda x: float(x.get("priority") or 0), reverse=True)
    return kept[: max(1, max_total)]


def _is_util_id(aid: str) -> bool:
    low = aid.lower()
    return any(k in low for k in _UTIL_KEYS)


def _is_flavor_id(aid: str) -> bool:
    low = aid.lower()
    return any(k in low for k in _FLAVOR_KEYS) and not _is_util_id(low)


def synthesize_ephemeral_actions(
    world: "Neo4jWorld",
    actor: str,
    item: str,
    *,
    force_mock: bool = False,
    memory=None,
) -> Dict[str, Any]:
    """让 LLM（或 mock）为物品发明声明式临时 action（requires / effects），校验后挂到物品上。"""
    from ephemeral_action_dsl import parse_action_json, store_actions_on_item
    from item_scripts import load_item_script

    script = load_item_script(world, item)
    state = item_state_snapshot(world, item)
    names = _world_entity_names(world)
    archetypes = _archetype_names()

    errors: List[str] = []
    actions: List[Any] = []
    code, source = "", "mock"
    if not force_mock:
        feedback = ""
        # 校验不过的地方原样告诉 LLM，再让它改一次
        for attempt in range(2):
            code, source, err = _llm_action_code(
                world,
                actor=actor,
                item=item,
                script=script,
                state=state,
                feedback=feedback,
            )
            if err:
                errors.append(err)
                break
            parsed, bad = parse_action_json(
                code, host_item=item, entity_names=names, archetypes=archetypes
            )
            kept = {a.id for a in actions}
            actions += [a for a in parsed if a.id not in kept]
            if not bad:
                break
            errors += bad
            feedback = (
                "Your previous answer had problems; these actions were rejected:\n- "
                + "\n- ".join(bad[:6])
                + f"\nAlready accepted: {sorted(a.id for a in actions) or 'none'}. "
                "Return the full corrected JSON again.\n\n"
            )
            source = "llm_repaired"
        if not actions:
            source = "error_fallback" if errors else "parse_fallback"
    if not actions:
        code = json.dumps({"actions": _mock_action_specs(script, state)}, ensure_ascii=False)
        actions, bad = parse_action_json(
            code, host_item=item, entity_names=names, archetypes=archetypes
        )
        errors += bad

    store_actions_on_item(world, item, actions)
    return {
        "ok": True,
        "actions": [a.to_dict() for a in actions],
        "raw_code": code,
        "source": source,
        "error": "; ".join(errors[:4]),
    }


def resolve_interaction(
    world: "Neo4jWorld",
    actor: str,
    item: str,
    option_id: str,
    *,
    option_label: str = "",
    force_mock: bool = False,
    memory=None,
    pick_if_auto: bool = True,
) -> Dict[str, Any]:
    """执行临时 action：必要时先合成脚本，再按 id 跑 DSL。"""
    global _LAST_RESULT
    from ephemeral_action_dsl import (
        EphemeralAction,
        execute_ephemeral,
        find_action,
        load_actions_from_item,
    )
    from trace_util import record_trace

    if not is_interactive_item(world, item):
        out = {"ok": False, "error": f"{item} isn't something you can interact with"}
        _LAST_RESULT = out
        return out

    force = force_mock or FORCE_MOCK
    actions = load_actions_from_item(world, item)
    if not actions and not invention_enabled():
        out = {"ok": False, "error": f"There is nothing to do with {item}", "options": []}
        _LAST_RESULT = out
        return out
    if not actions:
        synth = synthesize_ephemeral_actions(
            world, actor, item, force_mock=force, memory=memory
        )
        actions = [
            EphemeralAction.from_dict(a)
            for a in (synth.get("actions") or [])
            if a.get("id")
        ]
        for a in actions:
            a.host_item = item

    opt_id = (option_id or "").strip()
    if opt_id in ("", "auto", "_", "-"):
        if not pick_if_auto:
            out = {
                "ok": False,
                "error": "say which thing to do with it",
                "options": [{"id": a.id, "label": a.label} for a in actions],
            }
            _LAST_RESULT = out
            return out
        if invention_enabled() and not force:
            chosen = _pick_action_id(world, actor, item, actions, force_mock=force, memory=memory)
        else:
            chosen = _first_doable(world, actor, item, actions)
        opt_id = chosen or (actions[0].id if actions else "")
    action = find_action(actions, opt_id)
    if action is None:
        out = {
            "ok": False,
            "error": f"there's no '{opt_id}' to do with it",
            "options": [{"id": a.id, "label": a.label} for a in actions],
        }
        _LAST_RESULT = out
        return out

    result = execute_ephemeral(world, action, actor=actor, target=item)
    out = {
        "ok": result.ok,
        "error": result.error,
        "narrative": result.narrative,
        "memory": result.memory,
        "option_id": action.id,
        "option_label": action.label or option_label or action.id,
        "ops": result.ops,
        "source_code": action.source_code,
        "source": "ephemeral_dsl",
        "state_after": item_state_snapshot(world, item),
    }
    _LAST_RESULT = out

    if memory is not None and out.get("memory") and result.ok:
        try:
            memory.add(
                actor,
                out["memory"],
                type="interaction",
                location=_item_loc(world, item) or "",
                success=True,
                result=out["narrative"],
            )
        except Exception:
            pass

    record_trace(
        kind="item_ephemeral_exec",
        prompt=action.source_code,
        ok=bool(result.ok),
        raw=json.dumps(
            {"ok": result.ok, "narrative": result.narrative, "ops": result.ops},
            ensure_ascii=False,
        )[:3000],
        meta={"actor": actor, "item": item, "action_id": action.id},
    )
    return out


def interaction_success(world: "Neo4jWorld", item: str) -> bool:
    from action import get_property
    from item_scripts import load_item_script

    script = load_item_script(world, item)
    when = script.get("success_when")
    if isinstance(when, dict) and when:
        try:
            from item_scripts import _when_true

            return bool(_when_true(world, item, when))
        except Exception:
            pass
    if get_property(world, item, "Item", "solved") is True:
        return True
    if get_property(world, item, "Item", "unlocked") is True:
        return True
    return False


# ----- LLM / mock code gen -----

_ACTION_SYSTEM = """You invent temporary interaction ACTIONS for one object in a simulated world.
Actions are data, not code: each one lists what must be true (requires) and what changes (effects),
using ONLY the primitives below. A planner chains these actions with everyone else's, so effects must
say exactly what changes in the world.

Placeholders: @actor (the person acting), @target (this object), @here (where this object is).
The engine already requires that @actor is alive and standing at @here next to @target.
Values may read properties: "@target.<prop>" / "@actor.<prop>".

Conditions (requires, and optional "when" on an effect):
  {"op": "prop_eq"|"prop_neq", "entity": E, "label": "Item"|"Person", "prop": P, "value": V}
  {"op": "prop_gte"|"prop_lte", "entity": E, "label": ..., "prop": P, "value": number}
  {"op": "prop_in", "entity": E, "prop": P, "values": [..]}
  {"op": "has_item", "person": E, "item": E}           {"op": "not_held", "item": E}
  {"op": "person_at", "person": E, "location": L}      {"op": "item_at", "entity": E, "location": L}
  {"op": "any", "of": [conditions]}
Effects:
  {"op": "set_prop", "entity": E, "label": ..., "prop": P, "value": V}
  {"op": "add_prop", "entity": E, "label": ..., "prop": P, "delta": number, "min": n, "max": n}
  {"op": "spawn_item", "archetype": A, "held_by": "@actor"}   (or "located_at": "@here";
       without an archetype give "name", "item_kind", "value")
  {"op": "delete_entity", "entity": E}
  {"op": "relocate", "entity": E, "to": L}
  {"op": "link"|"unlink", "a": E, "b": E, "rel": "ADJACENT_TO", "bidirectional": true}

Rules:
- 2-4 actions that make sense for THIS object's behaviour and lore; snake_case ids. Do not invent
  actions the object could not support.
- The actions belong to the object and must work for anyone: never require something about the
  acting person's mood, personality or name (holding a tool with has_item is fine).
- Where something is, is a relation, not a property: never test "location" or "name" with prop_*.
  Do not re-check that @actor is next to @target; the engine does that.
- Values are plain JSON numbers / strings / booleans. There are no expressions; use add_prop to count.
- When an action produces something that matches an archetype listed below, spawn that archetype so
  it works with the rest of the world.
- Keep state in the object's own properties (see "Current properties"); add a counter property if an
  action should not be repeatable forever.
- A pure flavour action (looking, listening) may have no effects.
- Only use entity names listed in the prompt or the placeholders.

Respond with JSON only:
{"actions": [{"id": "...", "label": "...", "requires": [...], "effects": [...],
              "narrative": "@actor ... @target ..."}]}
"""


def _llm_action_code(
    world: "Neo4jWorld",
    *,
    actor: str,
    item: str,
    script: Dict[str, Any],
    state: Dict[str, Any],
    feedback: str = "",
) -> tuple:
    try:
        from llm_router import invoke_primary

        prompt = f"""{feedback}Object: {item}
Behavior: {state.get('behavior') or script.get('behavior') or ''}
Lore: {state.get('lore') or script.get('lore') or ''}
Current properties: {json.dumps(state, ensure_ascii=False)}

Archetypes you can spawn:
{_archetype_catalog()}

Places: {', '.join(world.list_entities('Location') or [])}

Write the actions for THIS object now.
"""
        from model_instances import creative_model_name

        raw = invoke_primary(prompt, system=_ACTION_SYSTEM, max_tokens=1200, model=creative_model_name())
        return str(raw or ""), "llm", ""
    except Exception as e:
        logger.warning("synthesize ephemeral actions failed: %s", e)
        return "", "error", str(e)


def _mock_action_specs(script: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """无 LLM 时的兜底：只有「仔细看看」。引擎不替物品编动作（不认识树、转盘这些具体东西）；
    要别的玩法，写进内容包的动作 / 原型，或者交给 LLM 现编。"""
    return [{
        "id": "examine",
        "label": "Examine closely",
        "requires": [],
        "effects": [],
        "narrative": "@actor examines @target carefully",
    }]


def _world_entity_names(world: "Neo4jWorld") -> set:
    names: set = set()
    for label in ("Location", "Item", "Person"):
        names.update(world.list_entities(label) or [])
    return names


def _archetype_names() -> set:
    try:
        from content import get_content

        return set(get_content().archetypes)
    except Exception:
        return set()


def _archetype_catalog(limit: int = 30) -> str:
    try:
        from content import get_content

        archetypes = get_content().archetypes
    except Exception:
        return "- (none)"
    lines = []
    for name, spec in sorted(archetypes.items())[:limit]:
        if spec.get("portable") is False:
            continue  # 建筑 / 固定设施不由临时动作生成
        uses = sorted({str(e.get("target")) for e in spec.get("effects_on") or [] if isinstance(e, dict)})
        extra = f" (can be used on {', '.join(uses)})" if uses else ""
        desc = str(spec.get("description") or "")[:70]
        lines.append(f"- {name}: kind {spec.get('item_kind') or '?'}; {desc}{extra}")
    return "\n".join(lines) or "- (none)"


def _first_doable(world: "Neo4jWorld", actor: str, item: str, actions: List[Any]) -> str:
    """可预期的 auto：第一个此刻能做的「有用」动作；没有就第一个能做的。"""
    from ephemeral_action_dsl import check_ephemeral

    doable = [a for a in actions if check_ephemeral(world, a, actor=actor, target=item)[0]]
    useful = [a for a in doable if a.effects]
    pick = (useful or doable or actions)
    return pick[0].id if pick else ""


def _pick_state(world: "Neo4jWorld", actor: str, item: str) -> Dict[str, Any]:
    """decision-model 挑动作时看的处境：谁、什么性格、身体怎样、现在想干什么。查不到的就不写。"""
    state: Dict[str, Any] = {"person": actor, "thing": item}
    if world is None:
        return state
    try:
        from dossier import _persona
        from survival import describe_needs

        state["personality"] = _persona(world, actor) or "-"
        needs = describe_needs(world, actor)
        if needs:
            state["body"] = needs
        rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.goal AS g", n=actor) or []
        goal = rows[0].get("g") if rows else None
        if goal:
            state["current_goal"] = str(goal)[:300]
    except Exception:  # noqa: BLE001
        pass
    return state


def _action_text(a: Any) -> str:
    """一个临时动作给 decision-model 看的说明：叫什么、会怎样。"""
    bits = [str(a.label or a.id)]
    if getattr(a, "narrative", ""):
        bits.append(str(a.narrative)[:160])
    effects = getattr(a, "effects", None) or []
    if effects:
        bits.append("effects: " + json.dumps(effects, ensure_ascii=False)[:200])
    return "; ".join(bits)


def _pick_action_id(
    world: "Neo4jWorld",
    actor: str,
    item: str,
    actions: List[Any],
    *,
    force_mock: bool,
    memory=None,
) -> str:
    if not actions:
        return ""
    if force_mock:
        # 优先 chop
        for a in actions:
            if "chop" in a.id:
                return a.id
        return actions[0].id
    ids = [a.id for a in actions]
    labels = [{"id": a.id, "label": a.label} for a in actions]
    try:
        import decision_model

        oid = decision_model.choose(
            _pick_state(world, actor, item),
            f"Which of these is {actor} most likely to do with {item} right now, given who they are, "
            "what their body needs and what each action does?",
            {a.id: _action_text(a) for a in actions},
        )
        if oid in ids:
            return oid
    except Exception:  # noqa: BLE001
        pass
    prompt = f"""Pick ONE temporary action for {actor} on {item}.
Actions: {json.dumps(labels, ensure_ascii=False)}
Respond JSON only: {{"id": "one_id"}}
Allowed: {ids}
"""
    try:
        from llm_router import invoke_primary

        raw = invoke_primary(prompt, system="Choose one action id. JSON only.", max_tokens=60)
        data = _parse_json_obj(raw)
        oid = str((data or {}).get("id") or "").strip()
        if oid in ids:
            return oid
    except Exception:
        pass
    for a in actions:
        if "chop" in a.id:
            return a.id
    return actions[0].id


def _item_loc(world: "Neo4jWorld", item: str) -> Optional[str]:
    rows = world.run_query(
        "MATCH (i:Item {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS loc LIMIT 1",
        n=item,
    )
    return rows[0]["loc"] if rows else None


def _parse_json_obj(raw: str) -> Dict[str, Any]:
    text = (raw or "").strip()
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception:
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            return {}
        try:
            data = json.loads(m.group(0))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
