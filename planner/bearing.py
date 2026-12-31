"""一件事对谁的目标有什么影响，和在意他的人会为此做什么。（游戏里用在 agent/conflicts.py 的 harm / amends）

    bearing(before, after, "Bob", goal)          > 0 更难了，< 0 更容易了，0 没影响
    mend(after, "Ada", "Bob", goal, harm, care)  Ada 会替他做什么：Mend(条件, 计划)；不值得、没办法就是 None

难不难 = 规划器给他排的计划有几步，排不出来算 BLOCKED 步。
替他做什么也交给规划器：让他的目标直接成立，或者把他缺的前提都补上（missing.explain），哪样省事做哪样。
值不值得 = 在意程度 × 他的难处 + 我亏他的 > 自己要多花的步数。

这里没有任何情绪、归还、补偿的规则。快照应该是当事人知道的样子（现在由调用方给）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import missing
from compiler import Snapshot, _as_goal, plan_compiled

BLOCKED = missing.ASSUME

Plan = List[Tuple[str, List[str]]]


@dataclass
class Mend:
    cond: List[Dict[str, Any]]
    plan: Plan


def _for(who: str, goal: Any) -> List[Dict[str, Any]]:
    return [{k: who if v == "@self" else v for k, v in c.items()} for c in _as_goal(goal)]


def plan_of(snap: Snapshot, who: str, goal: Any, overrides: Optional[Dict[str, Any]] = None) -> Optional[Plan]:
    """排不出来是 None；规划器自己出错、超时不算排不出来：抛 RuntimeError。"""
    from solver import TIMEOUT_MARK

    got = plan_compiled(None, who, _for(who, goal), snapshot=snap, overrides=overrides)
    error = str(got["error"] or "")
    if not got["success"] and (error.startswith("planner error") or TIMEOUT_MARK in error):
        raise RuntimeError(error)
    return list(got["plan"]) if got["success"] else None


def cost(snap: Snapshot, who: str, goal: Any) -> int:
    plan = plan_of(snap, who, goal)
    return BLOCKED if plan is None else len(plan)


def bearing(before: Snapshot, after: Snapshot, who: str, goal: Any) -> int:
    return cost(after, who, goal) - cost(before, who, goal)


def mend(snap: Snapshot, me: str, other: str, goal: Any, harm: float, care: float, own: Any = (),
         owe: float = 0, also: Any = (), overrides: Optional[Dict[str, Any]] = None) -> Optional[Mend]:
    """own：我自己正要办的事。两件一起排，代价只算为他多花的步数；顾不过来就不做。
    owe：我亏他多少（owing.owed 的负数取正）。不在意他，亏了他的也会还。
    also：另外想到的办法（几组条件，如把原物还他），一样省事时先用。"""
    mine = _for(me, own)
    base = len(plan_of(snap, me, mine, overrides) or []) if mine else 0
    lacks = [lack.cond for lack in missing.explain(snap, other, goal)]  # 缺几样就得一起补上，只补一样他还是做不成
    ways = list(also) + [_for(other, goal)] + ([lacks] if lacks else [])
    found = [Mend(w, p) for w in ways if (p := plan_of(snap, me, mine + w, overrides))]
    best = min(found, key=lambda m: len(m.plan), default=None)
    return best if best and care * harm + owe > len(best.plan) - base else None
