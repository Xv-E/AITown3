"""
为了什么：一件事办到一半，先看还需不需要办。

  reached   目标已经成了没有（别人送来了、门已经开着）。计划每走一步之前看一次（game_loop._goal_came_through）
  aim_of    她自己起的一个念头，是为了哪件卡住的事：那件事卡在某样东西的状态上（门锁着……），
            而她要的东西 / 要动的机关正好能把它变过来。记在待办上：so_that = {todo: 那件事, conditions: 要变成的样子}
  needless  so_that 里的样子已经成了（按她知道的，不看真相），或者那件事已经不在清单上：不用办了，deps.sweep 拿掉

为别的待办补的一步（parent_todo）本来就跟着那条走（deps._drop_unneeded），不在这里记。
连不上哪件事的念头没有 so_that，照旧由她自己决定放不放弃。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

RESULTS = ("Collect item", "Accumulate items", "Achieve")  # 说的是要什么结果、不是要做什么的目标


# ---------- 目标成了没有 ----------

def _mine(who: str, cond: Dict[str, Any]) -> Dict[str, Any]:
    return {k: who if v == "@self" else v for k, v in cond.items()}


def _counted(cond: Dict[str, Any]) -> bool:
    return cond.get("op") == "has_item" and str(cond.get("item") or "").lower().startswith("kind:")


def had(world: Any, who: str, goal: Dict[str, Any]) -> List[int]:
    """定下目标时，条件里要的几类东西各已经有几件（目标说的是「再多几件」）。"""
    import stacks

    return [stacks.held_any(world, str(c.get("person") or ""), str(c["item"])[5:].lower())
            for c in (_mine(who, x) for x in goal.get("conditions") or []) if _counted(c)]


def reached(world: Any, who: str, goal: Dict[str, Any], before: Optional[List[int]] = None) -> bool:
    """这个目标已经成了：要的东西到手了、要的条件都成立。before：had 记下的（没有就当一件都没有过）。
    别的目标（去找人聊、做一个动作……）不在这里判断，一律 False。"""
    import stacks
    from graph_ops import check_condition

    conds = [_mine(who, c) for c in goal.get("conditions") or []]
    if goal.get("goal") in RESULTS[:2] and goal.get("target_entity"):
        conds = [{"op": "has_item", "person": who, "item": str(goal["target_entity"])}]
    elif goal.get("goal") != "Achieve" or not conds:
        return False
    before, n = list(before or []), 0
    for c in conds:
        if _counted(c):
            base = int(c["base"]) if c.get("base") is not None else None
            start = before[n] if n < len(before) else 0
            n += 1
            need = int(c.get("count") or 1) if base is not None else start + int(c.get("count") or 1)
            if stacks.held_any(world, str(c.get("person") or ""), str(c["item"])[5:].lower()) < need:
                return False
            continue
        try:
            if not check_condition(world, c, {})[0]:
                return False
        except Exception:  # noqa: BLE001
            return False
    return True


# ---------- 为了哪件事 ----------

def _changes(world: Any, goal: Dict[str, Any]) -> List[Dict[str, Any]]:
    """这个目标要的东西、要动的机关能把世界上的什么变成什么样：[prop_eq 条件]。"""
    import refer
    import todos
    from item_scripts import load_item_script
    from world_interactions import list_interactions

    ops: List[Dict[str, Any]] = []
    thing = todos.wanted_thing(goal)
    if thing:
        for inter in list_interactions():
            if refer.same(world, thing, inter.tool):
                ops += inter.planned_ops
    elif goal.get("goal") in ("Interact with", "Use item on") and goal.get("target_entity"):
        target = str(goal["target_entity"])
        if goal["goal"] == "Interact with":
            for a in load_item_script(world, target).get("actions") or []:
                if isinstance(a, dict) and goal.get("interact_action") in (None, "", "auto", a.get("id")):
                    ops += a.get("effects") or []
        else:
            for inter in list_interactions():
                if inter.target == target:
                    ops += inter.planned_ops
    return [{"op": "prop_eq", "entity": str(o.get("entity")), "label": str(o.get("label") or "Item"),
             "prop": str(o.get("prop")), "value": o.get("value")}
            for o in ops if isinstance(o, dict) and o.get("op") == "set_prop" and o.get("entity") and o.get("prop")]


def _obstacles(todo: Dict[str, Any]) -> List[str]:
    """这条待办卡在哪几样东西的状态上（缺口里锁着的门）。"""
    import deps

    return [str(g.get("what") or "").split(" (")[0] for g in (deps.clue(todo) or {}).get("gaps") or []
            if g.get("kind") == "locked"]


def aim_of(world: Any, who: str, goal: Dict[str, Any], items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """goal 是为了 items 里哪件卡住的事：{todo, conditions}；看不出来就是 None。"""
    import todos

    stuck = [(t, _obstacles(t)) for t in items if todos.goal_key(t.get("goal") or {}) != todos.goal_key(goal)]
    stuck = [(t, names) for t, names in stuck if names]
    if not stuck:
        return None
    try:
        changes = _changes(world, goal)
    except Exception:  # noqa: BLE001  看不出来就当没有
        return None
    for t, names in stuck:
        conds = [c for c in changes if c["entity"] in names and not believes(world, who, c)]
        if conds:
            return {"todo": todos.key(t), "conditions": conds}
    return None


def believes(world: Any, who: str, cond: Dict[str, Any]) -> bool:
    """按 who 知道的，这个条件成立：门锁没锁看她上次见到的；别的状态要东西就在她眼前（或手上）才看得到。"""
    from graph_ops import check_condition

    if cond.get("op") != "prop_eq":
        return False
    if cond.get("prop") == "locked":
        rows = world.run_query("MATCH (:Person {name: $n})-[r:KNOWS]->(:Item {name: $i}) RETURN r.locked AS locked",
                               n=who, i=cond["entity"]) or []
        return bool(rows) and rows[0].get("locked") is not None and bool(rows[0]["locked"]) == bool(cond.get("value"))
    here = world.run_query(
        "MATCH (p:Person {name: $n}), (i:Item {name: $i}) WHERE (p)-[:HAS_ITEM]->(i) "
        "OR EXISTS { MATCH (p)-[:LOCATED_AT]->(:Location)<-[:LOCATED_AT]-(i) } RETURN i.name AS i",
        n=who, i=cond["entity"]) or []
    try:
        return bool(here) and bool(check_condition(world, cond, {})[0])
    except Exception:  # noqa: BLE001
        return False


def needless(world: Any, who: str, todo: Dict[str, Any], open_keys: set) -> bool:
    """她自己的这个念头不用办了：为的那件事已经不在清单上，或者要变的已经是那样了。"""
    aim = todo.get("so_that") or {}
    if not aim:
        return False
    if aim.get("todo") not in open_keys:
        return True
    conds = aim.get("conditions") or []
    return bool(conds) and all(believes(world, who, c) for c in conds)


def needs(world: Any, who: str, item: str) -> bool:
    """who 自己正需要这样东西：清单上就要它，或者它能帮上一件卡住的事。"""
    import refer
    import todos

    items = todos.load(world, who)
    if any(todos.is_own(t) and todos.wanted_thing(t["goal"]) and refer.same(world, todos.wanted_thing(t["goal"]), item)
           for t in items):
        return True
    return aim_of(world, who, {"goal": "Collect item", "target_entity": item}, items) is not None
