"""延误往下传：答应了别人的事，要等第三个人的东西才能接着做；那边说好的时间往后挪了，自己这件也跟着晚。

  Cara 答应 Bob 的豆子晚了 → Bob 重算自己什么时候办得完 → 赶不上答应 Ada 的时间：
    还有别的办法来得及（买别人的、自己去弄）→ 撤掉 Cara 那笔，换那个办法
    没有 → 早早去跟 Ada 说一声，说得出新的时间（talk_tags 的 delay）；Ada 准了，等着 Ada 的人又照样往下算

只按本人知道的算：对方亲口说好的时间（约定上的 win），过了点还没来的按现在算；不去看对方实际办得怎样。
等到手以后自己再办一个钟头（跟托人时把期限往前提一个钟头是同一个数，game_loop._needed_by）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

SOURCE = "ripple"  # 去说一声的那条待办
MAX_DEPTH = 4


def _promised(world: Any, who: str, ref: Dict[str, Any], depth: int) -> Optional[float]:
    """who 等的这一样，说好最晚什么时候来；没说过时间的是 None。"""
    import deals
    import deps
    import todos
    import when

    if ref.get("deal"):
        deal = deals.load(world, str(ref["deal"])) or {}
        ends = [when.window(t) for t in deal.get("terms") or []
                if t.get("kind") == "goal" and t.get("by") != who and t.get("state") == deals.OPEN]
        return max((float(w[1]) for w in ends if w), default=None)
    step = todos.by_key(world, who, str(ref.get("todo") or "")) if depth < MAX_DEPTH else None
    got = [_promised(world, who, r, depth + 1) for r in deps.hard(step or {})]  # 先补的一步，它自己又在等的
    return max((x for x in got if x is not None), default=None)


def promised(world: Any, who: str, todo: Dict[str, Any]) -> Optional[float]:
    """这一条在等的几样里，说好最晚来的那样是什么时候。"""
    import deps

    got = [_promised(world, who, r, 0) for r in deps.hard(todo)]
    return max((x for x in got if x is not None), default=None)


def finish(world: Any, who: str, todo: Dict[str, Any], *, now: float) -> Optional[float]:
    """照对方说好的时间，这一条最快什么时候办得完；没在等有时间的东西是 None。"""
    import when

    comes = promised(world, who, todo)
    return None if comes is None else max(comes, now) + when.HOUR


def late(world: Any, who: str, todo: Dict[str, Any], *, now: float) -> Optional[float]:
    """等着的东西来得太晚，这一条要迟：返回最快什么时候办得完；不迟（或看不出来）是 None。"""
    import when
    from rulebook import ask

    win = when.window(todo)
    done = finish(world, who, todo, now=now) if win else None
    return done if done is not None and ask(world, "yes", f"is_late({win[1]}, {done})", at=now) else None


def news(world: Any, who: str, waiting: List[Dict[str, Any]], *, now: float) -> List[Dict[str, Any]]:
    """等着的几条里，刚知道要迟的。每条只报一次，对方又改了时间才再报（记在待办的 ripple 上）。"""
    import excuses

    out = []
    for t in waiting:
        if t.get("told_late") or late(world, who, t, now=now) is None:
            continue
        mark = promised(world, who, t)
        if t.get("ripple") == mark:
            continue
        t["ripple"] = mark
        excuses._write(world, t)  # noqa: SLF001
        out.append(t)
    return out


def other_way(world: Any, who: str, todo: Dict[str, Any], *, now: float) -> bool:
    """不等那笔了，照她知道的还有别的办法、而且来得及。只读（要规划一次，放后台）。"""
    import deps
    import goal_planner
    import todos
    import when
    from action_timing import plan_seconds
    from rulebook import ask

    if any(r.get("kind") != "sub" for r in deps.hard(todo)):
        return False  # 不是她托出去的，撤不了
    goal = {k: v for k, v in todos.goal_of(todo).items() if k != "todo_key"}
    res = goal_planner.plan_for_goal(world, who, goal)
    if not res.success or not res.plan or getattr(res, "outline", None):
        return False
    held_by = {p for r in deps.hard(todo) for p in _others(world, who, r)}
    for name, args in res.plan:
        if name == "await_deal" or (name in ("deal", "ask_help") and held_by & set(map(str, args))):
            return False  # 还是等，或者又去找同一个人
    takes = plan_seconds(world, who, res.plan)
    return bool(ask(world, "yes", f"once(still_in_time({float(now)}, {takes}, {when.window(todo)[1]}))", at=now))


def _others(world: Any, who: str, ref: Dict[str, Any]) -> List[str]:
    import deals

    return [p for p in (deals.load(world, str(ref.get("deal") or "")) or {}).get("parties") or [] if p != who]


def switch(world: Any, who: str, todo: Dict[str, Any]) -> List[str]:
    """不等了：她为这条托出去的几笔撤掉（不算谁违约，押着的钱退回），deps.sweep 会叫她另想办法。"""
    import deals
    import deps

    return [n for r in deps.hard(todo) if r.get("deal")
            for n in deals.call_off(world, str(r["deal"]), who, why="it would come too late")]


def go_and_say(world: Any, who: str, todo: Dict[str, Any], *, now: float) -> bool:
    """记一条：去跟等着的人说一声要晚。记上了返回 True。"""
    import todos

    thing = _thing(todo)
    goal = {"goal": "Gain information", "target_entity": str(todo["for"]), "topic": f"the {thing} will be late",
            "telling": True}
    return bool(todos.add_self_task(world, who, goal, now=now, why="so they need not wait for nothing",
                                    extra={"parent_todo": todos.key(todo), "source": SOURCE}))


def _thing(todo: Dict[str, Any]) -> str:
    conds = (todo.get("goal") or {}).get("conditions") or []
    item = next((str(c["item"]) for c in conds if c.get("op") == "has_item" and c.get("item")), "")
    return item.removeprefix("kind:").replace("_", " ") or "thing I promised"


def told(world: Any, who: str, other: str, deal_id: str, *, allowed: bool) -> None:
    """跟 other 说过了：专门去说的那条就办成了。不准的，记着别每回见面都问。"""
    import excuses
    import todos

    for t in todos.load(world, who):
        if str(t.get("deal") or "") == str(deal_id) and not allowed and not t.get("told_late"):
            t["told_late"] = True
            excuses._write(world, t)  # noqa: SLF001
    for t in todos.load(world, who):
        if t.get("source") == SOURCE and (t.get("goal") or {}).get("target_entity") == other and not t.get("done"):
            todos.mark_done(world, who, todos.key(t))


def helpers(world: Any, who: str, todo: Dict[str, Any]) -> List[str]:
    """说得出在等谁（直接托的那几个人）。"""
    import deps

    return sorted({p for r in deps.hard(todo) if r.get("deal") for p in _others(world, who, r)})
