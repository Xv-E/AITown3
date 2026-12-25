"""
为了什么：一件事办到一半，先看还需不需要办。

  reached   目标已经成了没有（别人送来了、门已经开着）。计划每走一步之前看一次（game_loop._goal_came_through）
  aim_of    她自己起的一个念头，是为了哪件卡住的事：那件事缺一条前提（规划器说的缺口，planner/missing.py），
            而这个念头办成了正好能让它成立。记在待办上：so_that = {todo: 那件事, conditions: 要成立的条件}
  clue_for  跟着线索去问、去看、去读的一步：是为了弄成哪条前提。已经成立了，半路上就不去了
  needless  so_that 里的样子已经成了（按她知道的，不看真相），或者那件事已经不在清单上：不用办了，deps.sweep 拿掉

为别的待办补的一步（parent_todo）本来就跟着那条走（deps._drop_unneeded），不在这里记。
连不上哪件事的念头没有 so_that，照旧由她自己决定放不放弃。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

RESULTS = ("Collect item", "Accumulate items", "Achieve")  # 说的是要什么结果、不是要做什么的目标
STEPS = ("Gain information", "Go to location", "Perform action")  # 跟着线索走的一步会是这几种（leads.goals）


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
    """按 who 知道的，这个目标已经成了：要的东西到手了、要的条件都成立。before：had 记下的（没有就当一件都没有过）。
    别的目标（去找人聊、做一个动作……）不在这里判断，一律 False。"""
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
            if _held(world, who, c) < need:
                return False
        elif not believes(world, who, c):
            return False
    return True


# ---------- 为了哪件事 ----------

def changes(world: Any, who: str, goal: Dict[str, Any]) -> List[Dict[str, Any]]:
    """办成这个目标，能让哪些条件成立：要的东西到手、它用得上的地方、机关会改的状态、人到了那里。"""
    import todos
    import refer
    from item_scripts import load_item_script
    from rules_known import hidden, interactions

    out: List[Dict[str, Any]] = [_mine(who, c) for c in goal.get("conditions") or []]
    ops: List[Dict[str, Any]] = []
    target = str(goal.get("target_entity") or "")
    thing = todos.wanted_thing(goal)
    if thing:
        out.append({"op": "has_item", "person": who, "item": thing})
        for inter in interactions(world, who):
            if refer.same(world, thing, inter.tool):
                ops += inter.planned_ops
    elif goal.get("goal") == "Go to location" and target:
        out.append({"op": "person_at", "person": who, "location": target})
    elif goal.get("goal") == "Interact with" and target:
        for a in load_item_script(world, target).get("actions") or []:
            if isinstance(a, dict) and ("causes", target, str(a.get("id"))) in hidden(world, who):
                continue  # 转了会怎样，她还不知道
            if isinstance(a, dict) and goal.get("interact_action") in (None, "", "auto", a.get("id")):
                ops += a.get("effects") or []
    elif goal.get("goal") == "Use item on" and target:
        for inter in interactions(world, who):
            if inter.target == target:
                ops += inter.planned_ops
    for o in ops:
        if isinstance(o, dict) and o.get("op") in ("set_prop", "add_prop") and o.get("entity") and o.get("prop"):
            entity = {"@target": target, "@actor": who}.get(str(o["entity"]), str(o["entity"]))
            out.append({**o, "entity": entity})
    return out


def brings(world: Any, change: Dict[str, Any], cond: Dict[str, Any]) -> bool:
    """change 成了，cond 就成立（或者更近一步）。"""
    import refer
    from compiler import _eval_static

    op = cond.get("op")
    if op == "has_item":
        return change.get("op") == op and change.get("person") == cond.get("person") and refer.same(
            world, str(change.get("item") or ""), str(cond.get("item") or ""))
    if op == "person_at":
        return change.get("op") == op and all(change.get(k) == cond.get(k) for k in ("person", "location"))
    if change.get("entity") != cond.get("entity") or change.get("prop") != cond.get("prop"):
        return False
    if change.get("op") == "add_prop":
        try:
            up = float(change.get("delta") or 0) * float(change.get("scale") or 1)
        except (TypeError, ValueError):
            return False
        return up > 0 if op == "prop_gte" else up < 0 if op == "prop_lte" else False
    return change.get("op") in ("set_prop", "prop_eq") and _eval_static(
        cond, str(cond["entity"]), {str(cond["prop"]): change.get("value")})


def lack(who: str, gap: Dict[str, Any]) -> List[Dict[str, Any]]:
    """这条缺口缺的条件：[缺的, 它是为了让哪条成立, ……]。去问、去看这些线索不是缺的东西：[]。"""
    kind, what = gap.get("kind"), str(gap.get("what") or "")
    if kind == "need":
        return list(gap.get("needs") or [])
    if kind == "locked":
        return [{"op": "prop_eq", "entity": what.split(" (")[0], "label": "Item", "prop": "locked", "value": False}]
    if kind == "learn":
        return [{"op": "has_item", "person": who, "item": f"kind:{what.replace(' ', '_')}"}]
    if kind == "reach":
        return [{"op": "person_at", "person": who, "location": what}]
    return []


def _gaps(todo: Dict[str, Any]) -> List[Dict[str, Any]]:
    import deps

    return list((deps.clue(todo) or {}).get("gaps") or [])


def aim_of(world: Any, who: str, goal: Dict[str, Any], items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """goal 是为了 items 里哪件卡住的事：{todo, conditions}；看不出来就是 None。
    conditions：一组一组的，一组里有一条成立，这一组就不用再管（要钥匙 ← 门开着：门开了，钥匙也不用要了）。"""
    import todos

    stuck = [(t, _gaps(t)) for t in items if todos.goal_key(t.get("goal") or {}) != todos.goal_key(goal)]
    stuck = [(t, gaps) for t, gaps in stuck if gaps]
    if not stuck:
        return None
    try:
        would = changes(world, who, goal)
        own = [c for c in would if c.get("op") in ("has_item", "person_at")] + [
            _mine(who, c) for c in goal.get("conditions") or []]
        for t, gaps in stuck:
            chains: List[List[Dict[str, Any]]] = []
            for chain in (lack(who, g) for g in gaps):
                at = next((i for i, c in enumerate(chain) if any(brings(world, x, c) for x in would)), None)
                if at is None or any(believes(world, who, c) for c in chain[at:]):
                    continue
                # 目标本身就是这一条：成没成由目标自己看（reached），这里只记它上面的
                rest = [c for c in chain[at:] if not any(brings(world, x, c) for x in own)]
                if rest not in chains:
                    chains.append(rest)
            if chains:
                return {"todo": todos.key(t), "conditions": [c for c in chains if c] if all(chains) else []}
    except Exception:  # noqa: BLE001  看不出来就当没有
        return None
    return None


def clue_for(world: Any, who: str, goal: Dict[str, Any]) -> List[Any]:
    """她要走的这一步是跟着哪条线索（去问、去看、去读）：那条线索是为了哪几组条件；不是跟线索就是 []。"""
    import leads
    import todos

    for t in todos.load(world, who):
        for g in _gaps(t):
            if g.get("for") and any(leads.same_step(x, goal) for x in leads.goals([g])):
                return list(g["for"])
    return []


def settled(world: Any, who: str, chains: List[Any]) -> bool:
    """这几组条件按她知道的都不用再管了。"""
    return bool(chains) and all(any(believes(world, who, c) for c in (x if isinstance(x, list) else [x])) for x in chains)


def believes(world: Any, who: str, cond: Dict[str, Any]) -> bool:
    """按 who 知道的，这个条件成立。说到的都在她眼前（她自己、手上的、同一个地方的）：看得到，照实；
    不在眼前的只凭记得的：东西上次见到在谁手上 / 在哪、门上次见到锁没锁。别人在哪一会儿就变，不在眼前不算。
    说不准就是 False：别人在远处办成了，她没看见就不知道。"""
    from graph_ops import check_condition

    try:
        if _in_sight(world, who, cond):
            if _counted(cond):
                return _held(world, who, cond) >= int(cond.get("count") or 1)
            return bool(check_condition(world, cond, {})[0])
        return _recalls(world, who, cond)
    except Exception:  # noqa: BLE001
        return False


def _in_sight(world: Any, who: str, cond: Dict[str, Any]) -> bool:
    """条件说到的人、东西、地方都在 who 眼前（全知的人什么都算在眼前）。
    「某人有某样东西」「某人在某处」只看那个人：他就在这儿，有没有、在哪一看就知道。"""
    import leads

    if leads._knows_all(world, who):
        return True
    op = cond.get("op")
    if op in ("has_item", "person_at"):
        names = [cond.get("person")]
        if op == "person_at" and cond["person"] != who and _here(world, who) == cond.get("location"):
            return True  # 她就在那个地方：他在不在一看就知道
    elif op == "item_at":
        names = [cond.get("location")]
    else:
        subs = [cond, *(c for c in cond.get("of") or [] if isinstance(c, dict))]
        names = [c.get(k) for c in subs for k in ("entity", "person", "item", "location", "a", "b") if c.get(k)]
        if not names:
            return True  # 没点名谁、哪样东西（一共有几件、一条规则成不成立）：说不出要去哪里看，照实
    if not all(names):
        return False
    rows = world.run_query(
        """
        MATCH (me:Person {name: $me}) OPTIONAL MATCH (me)-[:LOCATED_AT]->(l:Location)
        UNWIND $names AS n
        MATCH (x {name: n}) WHERE (x:Person OR x:Item OR x:Location)
            AND (x = me OR coalesce(x.invisible, false) = false)
        RETURN n, x = me OR x = l OR (x)-[:LOCATED_AT]->(l) OR (me)-[:HAS_ITEM]->(x)
            OR EXISTS { MATCH (x)<-[:HAS_ITEM]-(:Person)-[:LOCATED_AT]->(l) } AS seen
        """, me=who, names=list(dict.fromkeys(map(str, names)))) or []
    return {r["n"] for r in rows if r.get("seen")} == set(map(str, names))


def _here(world: Any, who: str) -> Optional[str]:
    import knowledge

    return knowledge.current_location(world, who)


def _held(world: Any, who: str, cond: Dict[str, Any]) -> int:
    """按 who 知道的，条件里那个人手上这一类有几件：人在眼前就照实，不在就数上次见到在他手上的。"""
    import stacks

    owner, kind = str(cond.get("person") or ""), str(cond["item"])[5:].lower()
    if _in_sight(world, who, cond):
        return stacks.held_any(world, owner, kind)
    rows = world.run_query(
        "MATCH (:Person {name: $me})-[r:KNOWS]->(i:Item) WHERE r.holder = $o "
        "AND (toLower(coalesce(i.item_kind, '')) = $k OR toLower(coalesce(i.archetype, '')) = $k) "
        f"RETURN sum({stacks.units('i')}) AS n", me=who, o=owner, k=kind) or []
    return int(rows[0].get("n") or 0) if rows else 0


def _recalls(world: Any, who: str, cond: Dict[str, Any]) -> bool:
    op = cond.get("op")
    if _counted(cond):
        return _held(world, who, cond) >= int(cond.get("count") or 1)
    name = cond.get("item") if op == "has_item" else cond.get("entity")
    if op not in ("has_item", "item_at") and (op != "prop_eq" or cond.get("prop") != "locked"):
        return False
    rows = world.run_query("MATCH (:Person {name: $n})-[r:KNOWS]->(:Item {name: $i}) "
                           "RETURN r.locked AS locked, r.holder AS holder, r.loc AS loc", n=who, i=name) or []
    if not rows:
        return False
    if op == "has_item":
        return rows[0].get("holder") == cond.get("person")
    if op == "item_at":
        return bool(rows[0].get("loc")) and rows[0]["loc"] == cond.get("location")
    return rows[0].get("locked") is not None and bool(rows[0]["locked"]) == bool(cond.get("value"))


def needless(world: Any, who: str, todo: Dict[str, Any], open_keys: set) -> bool:
    """她自己的这个念头不用办了：为的那件事已经不在清单上，或者要变的已经是那样了。"""
    aim = todo.get("so_that") or {}
    if not aim:
        return False
    if aim.get("todo") not in open_keys:
        return True
    return settled(world, who, aim.get("conditions") or [])


def needs(world: Any, who: str, item: str) -> bool:
    """who 自己正需要这样东西：清单上就要它，或者它能帮上一件卡住的事。"""
    import refer
    import todos

    items = todos.load(world, who)
    if any(todos.is_own(t) and todos.wanted_thing(t["goal"]) and refer.same(world, todos.wanted_thing(t["goal"]), item)
           for t in items):
        return True
    return aim_of(world, who, {"goal": "Collect item", "target_entity": item}, items) is not None
