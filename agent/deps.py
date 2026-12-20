"""
依赖：一件事要等另一件办成才接着做。只有一种记法——待办上的一条 blocked_by 一串"它在等的东西"：

  {"deal": id}   一笔约定（她托出去的：sub；别人答应给她的：promise）
  {"todo": key}  她自己的一条待办（为补上缺的一环自己先去办的小目标：bridge，from = to = 她）

谁在等什么，存在等的那条待办上（todo["blocked_by"]）；被等的那笔约定上记着它是为谁办的（deal["parent"]：
{who, todo, deal, term}），任务面板按它把子约定挂在父那一步下面。

  link      她为一条待办成交了一笔（托人、点单、请人代做）：子约定记上 parent，那条待办等它
  block     她计划里要等的（别人答应给她的东西、她自己补的一步）：那条待办等它
  sweep     每拍看一遍：等的办成了 / 黄了 → 从 blocked_by 拿掉，报给游戏循环叫醒她；
            她不再需要的（父那条已经办完 / 撤了 / 放下）→ 子约定撤掉（不算谁违约，办了的照比例付）、
            补的那一步拿掉。往下一层由子约定那边的人自己的 sweep 接着撤。
  depth / cycle  托出去的链最多 MAX_DEPTH 层；链上已经有同一对人为同一个目标的，不再托（A 托 B、B 又托回 A）。

期限：没有（约定一直开着，等办完）。钱：子约定的钱从办事的人自己口袋押，跟父约定不联动。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

MAX_DEPTH = 3
MAX_FAILS = 3  # 同一条待办补了几次都黄了：提示她放下或者告诉对方


# ---------- 等的是什么 ----------

def _ref_key(ref: Dict[str, Any]) -> str:
    return f"deal:{ref['deal']}" if ref.get("deal") else f"todo:{ref.get('todo')}"


def _status(world: Any, who: str, ref: Dict[str, Any]) -> str:
    """open / done / 别的（黄了）。"""
    if ref.get("deal"):
        import deals

        d = deals.load(world, str(ref["deal"]))
        if not d:
            return "gone"
        st = str(d.get("status") or "open")
        if st != deals.OPEN:
            return "done" if st == deals.DONE else st
        if ref.get("for"):  # 她只等这笔里替她办的那几条（别的条款不关她的事）
            mine = [t for t in d.get("terms") or [] if t.get("kind") == "goal" and t.get("for") == ref["for"]
                    and t.get("by") != ref["for"]]
            if mine and all(t.get("state") in (deals.DONE, deals.MOOT) for t in mine):
                return "done"
        return "open"
    import contracts
    import todos

    k = str(ref.get("todo") or "")
    if any(todos.key(t) == k for t in todos.load(world, who)):
        return "open"
    rows = world.run_query("MATCH (c:Contract {to: $w, key: $k}) RETURN c.status AS s LIMIT 1", w=who, k=k) or []
    st = str(rows[0].get("s") or "") if rows else ""
    return "done" if st in ("done", "kept") else (st or "gone")


def text(world: Any, who: str, ref: Dict[str, Any]) -> str:
    """提示词里的说法：在等什么。"""
    if ref.get("deal"):
        import deals

        d = deals.load(world, str(ref["deal"]))
        if not d:
            return "a deal"
        mine = deals.waiting_for(d, who)
        if mine:
            return "; ".join(f"{m['by']}: {m['kind']}" for m in mine)
        return deals.summary(d)
    import todos

    t = next((x for x in todos.load(world, who) if todos.key(x) == ref.get("todo")), None)
    return f"first {todos.text(t)}" if t else "a step of your own"


def blocked(todo: Dict[str, Any]) -> bool:
    return bool(todo.get("blocked_by"))


# ---------- 记上 ----------

def block(world: Any, who: str, todo_key: str, ref: Dict[str, Any], *, kind: str) -> bool:
    """她那条待办等 ref（{"deal": id} 或 {"todo": key}）。已经在等就不重复记。返回记上没有。"""
    import todos

    items = todos.load(world, who)
    t = next((x for x in items if todos.key(x) == todo_key), None)
    if t is None:
        return False
    ref = dict(ref, kind=kind)
    have = t.setdefault("blocked_by", [])
    if any(_ref_key(r) == _ref_key(ref) for r in have):
        return False
    have.append(ref)
    todos.save(world, who, items)
    return True


def _parent_of(world: Any, who: str, todo_key: str) -> Dict[str, Any]:
    """她那条待办是哪笔约定的哪一条（没有就只记待办）。"""
    import todos

    t = next((x for x in todos.load(world, who) if todos.key(x) == todo_key), None)
    if t is None:
        return {}
    out = {"who": who, "todo": todo_key}
    if t.get("deal"):
        out.update(deal=str(t["deal"]), term=int(t.get("term") or 0))
    elif t.get("parent_todo"):  # 补的那一步本身也在为别的待办办
        out["via"] = str(t["parent_todo"])
    return out


def chain(world: Any, deal_id: str) -> List[Dict[str, Any]]:
    """这笔约定往上的一串父约定（近的在前）。"""
    import deals

    out, seen = [], set()
    d = deals.load(world, str(deal_id)) if deal_id else None
    while d and d.get("id") not in seen:
        seen.add(d.get("id"))
        out.append(d)
        up = (d.get("parent") or {}).get("deal")
        d = deals.load(world, str(up)) if up else None
    return out


def _goal_sig(deal: Dict[str, Any]) -> Tuple[frozenset, str]:
    """同一对人、为同样的东西 / 同一件事（不管谁欠谁：A 托 B 弄菜、B 又托 A 弄菜算一样）。"""
    import deals

    goals = sorted(deals._thing(t) or json.dumps(t.get("task") or {}, sort_keys=True)
                   for t in deal.get("terms") or [] if t.get("kind") == "goal")
    return frozenset(deal.get("parties") or []), "|".join(goals)


def refuse_link(world: Any, who: str, todo_key: str, child: Dict[str, Any]) -> str:
    """这笔不该挂到那条待办下面的原因（太深 / 绕回来了）；可以就是 ""。"""
    parent = _parent_of(world, who, todo_key)
    up = chain(world, parent.get("deal", "")) if parent.get("deal") else []
    if len(up) >= MAX_DEPTH:
        return f"that would be the {len(up) + 1}th hand down the line of favours"
    sig = _goal_sig(child)
    for d in up:
        if _goal_sig(d) == sig:
            return "that goes round in a circle (the same people, the same thing)"
    return ""


def would_refuse(world: Any, who: str, todo_key: str, other: str, goal: List[Dict[str, Any]]) -> str:
    """规划时：为那条待办跟 other 成交 goal（她要的条件）会不会绕回来 / 太深（不该排进计划的就别给规划器）。"""
    if not todo_key or not other:
        return ""
    terms = [{"kind": "goal", "by": other, "for": who, "conditions": list(goal or [])}]
    return refuse_link(world, who, todo_key, {"parties": [who, other], "terms": terms})


def link(world: Any, who: str, todo_key: str, deal_id: str) -> str:
    """她为那条待办成交了 deal_id（她托人办 / 点单）：子约定记上为谁办，那条待办等它。
    返回不该这么挂的原因（调用方撤掉那笔）；挂上了返回 ""。"""
    import deals

    child = deals.load(world, str(deal_id))
    if not child or child.get("parent"):
        return ""
    why = refuse_link(world, who, todo_key, child)
    if why:
        return why
    parent = _parent_of(world, who, todo_key)
    if not parent:
        return ""
    child["parent"] = parent
    deals.save(world, child)
    block(world, who, todo_key, {"deal": str(deal_id), "for": who}, kind="sub")
    return ""


def add_bridge(world: Any, who: str, todo_key: str, goal: Dict[str, Any], *, now: float,
               why: str = "") -> Optional[Dict[str, Any]]:
    """那条待办卡住了：她自己先去补一步（挣钱、读一样东西、去看一个地方），记成一条自己给自己的待办，
    原来那条等它办完。返回新记的那条（已经在补同一步就返回 None）。"""
    import todos

    parent = next((x for x in todos.load(world, who) if todos.key(x) == todo_key), None)
    if parent is None:
        return None
    t = todos.add_self_task(world, who, goal, now=now, why=why or f"so I can {todos.text(parent)}",
                            extra={"parent_todo": todo_key})
    if t is None:
        return None
    block(world, who, todo_key, {"todo": todos.key(t)}, kind="bridge")
    return t


# ---------- 每拍看一遍 ----------

def sweep(world: Any, who: str) -> Dict[str, List[Dict[str, Any]]]:
    """等的东西有了结果的：从 blocked_by 拿掉，返回 {"settled": [{todo, ref, status, text}], "dropped": [...]}；
    她不再需要的子约定撤掉、补的那一步拿掉（"dropped" 里是撤掉的说法）。"""
    import todos

    out: Dict[str, List[Dict[str, Any]]] = {"settled": [], "dropped": []}
    items = todos.load(world, who)
    changed = False
    for t in items:
        refs = t.get("blocked_by") or []
        if not refs:
            continue
        keep = []
        for r in refs:
            st = _status(world, who, r)
            if st == "open":
                keep.append(r)
                continue
            if st != "done":
                t["bridge_fails"] = int(t.get("bridge_fails") or 0) + 1
            out["settled"].append({"todo": t, "ref": r, "status": st, "text": _settled_text(world, r)})
        if len(keep) != len(refs):
            changed = True
            if keep:
                t["blocked_by"] = keep
            else:
                t.pop("blocked_by", None)
    if changed:
        todos.save(world, who, items)
    out["dropped"] = _drop_unneeded(world, who)
    return out


def _settled_text(world: Any, ref: Dict[str, Any]) -> str:
    if ref.get("deal"):
        import deals

        d = deals.load(world, str(ref["deal"]))
        return deals.summary(d) if d else "the deal"
    return "your own step"


def _drop_unneeded(world: Any, who: str) -> List[Dict[str, Any]]:
    """父那条已经不在她清单上（办完 / 撤了 / 放下）：为它托出去的约定撤掉，为它补的那一步拿掉。"""
    import deals
    import todos

    items = todos.load(world, who)
    open_keys = {todos.key(t) for t in items}
    out = []
    for d in deals.open_deals(world):
        p = d.get("parent") or {}
        if p.get("who") != who or not p.get("todo") or p["todo"] in open_keys:
            continue
        notes = deals.call_off(world, str(d["id"]), who, why=f"{who} no longer needs it")
        out.append({"deal": str(d["id"]), "text": deals.summary(d), "notes": notes})
    for t in items:
        up = t.get("parent_todo")
        if up and up not in open_keys:
            todos.close(world, who, todos.key(t), status="cancelled")
            out.append({"todo": todos.key(t), "text": todos.text(t), "notes": []})
    return out


# ---------- 别处用的 ----------

def children(world: Any, deal_id: str) -> List[Dict[str, Any]]:
    """为这笔约定里的某一条托出去的约定（还开着的、办完的都算），按成交先后。"""
    import deals

    try:
        rows = world.run_query("MATCH (c:Contract {kind: $k}) WHERE c.data CONTAINS $id RETURN c.data AS d",
                               k=deals.KIND, id=str(deal_id)) or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in rows:
        try:
            d = json.loads(r.get("d") or "")
        except (TypeError, ValueError):
            continue
        if isinstance(d, dict) and (d.get("parent") or {}).get("deal") == str(deal_id):
            out.append(d)
    return sorted(out, key=lambda d: float(d.get("since") or 0))


def claimed(world: Any, who: str, *, besides: str = "") -> set:
    """她别的待办已经指望着的约定（同一份东西不拿来排两件事）。besides：正在规划的那条待办，不算。"""
    import todos

    out = set()
    try:
        items = todos.load(world, who)
    except Exception:  # noqa: BLE001  查不了就不排除
        return out
    for t in items:
        if todos.key(t) == besides:
            continue
        for r in t.get("blocked_by") or []:
            if r.get("deal"):
                out.add(str(r["deal"]))
    return out


def wait_lines(world: Any, who: str, todo: Dict[str, Any]) -> str:
    refs = todo.get("blocked_by") or []
    return "; ".join(text(world, who, r) for r in refs)
