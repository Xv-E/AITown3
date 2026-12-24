"""
调试用的隐身：主角（Person.invisible = true）在场，NPC 却当他不存在。

看不见：查"谁在这里 / 谁在附近"的地方都用 SEEN 把隐身的人滤掉（身边的人、碰见、上次见到、目击、提示词……），
        内容包规则里也没人跟隐身的人敌对（content/base/rules/social.pl）。
不去找：牵涉到他的目标一律做不成（blocked，goal_feasibility.assess_goal）；开关打开时手上跟他有关的事当场放下
        （GameLoop.lose_sight）。答应过他的事还在清单上，现身以后照常接着做。
玩家自己照样能走、能看、能拿东西；只是跟人说话没人理。
"""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, Iterable


def seen(var: str) -> str:
    """Cypher 条件：var 这个人看得见。"""
    return f"coalesce({var}.invisible, false) = false"


def hidden(world: Any) -> FrozenSet[str]:
    """现在隐身的人。"""
    try:
        rows = world.run_query("MATCH (p:Person) WHERE p.invisible = true RETURN p.name AS invisible_name") or []
        return frozenset(r["invisible_name"] for r in rows if r.get("invisible_name"))
    except Exception:  # noqa: BLE001
        return frozenset()


def set_invisible(world: Any, name: str, on: bool) -> None:
    world.run_query("MATCH (p:Person {name: $n}) SET p.invisible = $on", n=name, on=True if on else None)


def _names(x: Any) -> Iterable[str]:
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _names(v)
    elif isinstance(x, (list, tuple, set, frozenset)):
        for v in x:
            yield from _names(v)


def about(who: Iterable[str], goal: Dict[str, Any] | None, plan: Any = ()) -> str:
    """目标或计划牵涉到 who 里的谁（"" = 都没有）。"""
    who = set(who)
    if not who:
        return ""
    g = goal or {}
    parts = [g.get(k) for k in ("target_entity", "args", "conditions", "with", "for")]
    return next((n for n in _names([parts, list(plan or [])]) if n in who), "")


def blocked(world: Any, me: str, goal: Dict[str, Any] | None, plan: Any = ()) -> str:
    """me 的目标 / 计划要用到一个她看不见的人：返回原因；没有就是 ""。"""
    who = hidden(world) - {me}
    name = about(who, goal, plan) if who else ""
    return f"{name} is nowhere to be seen" if name else ""
