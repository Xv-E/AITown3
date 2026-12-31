"""谁亏谁：从发生过的事推出来的一笔账。（游戏里用在 agent/helping.py：谁帮了谁多大的忙）

    e = event("Ada", "pick_up", before, after)       一件事 = 谁、做了什么、改了哪些状态（旧值 → 新值）
    owed(now, [e, ...], "Bob", "Ada", goals)         > 0 她亏我，< 0 我亏她（欠她人情也是负的），0 两清

每件事记多少 = 它让对方的目标难了几步（bearing.bearing）。前后的世界不用存：从现在的样子一件件撤回去就是。
now、events、goals 都是记账的人自己知道的：没看见的不算，听错了就记错人。
怨气、愧疚、感激都不单独写，只是这笔账的正负。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

import bearing
from compiler import Snapshot

Key = Tuple[str, ...]


@dataclass
class Event:
    who: str
    action: str
    changes: Dict[Key, Tuple[Any, Any]]  # 哪个状态 -> (旧值, 新值)；没有就是 None


def _flat(s: Snapshot) -> Dict[Key, Any]:
    out: Dict[Key, Any] = {("node", n): label for n, (label, _) in s.objects.items()}
    out.update({("prop", n, k): v for n, (_, props) in s.objects.items() for k, v in props.items()})
    out.update({("at", n): v for n, v in s.location.items()})
    out.update({("held", n): v for n, v in s.holder.items()})
    out.update({("edge", t, a, b): True for t, pairs in s.edges.items() for a, b in pairs})
    return out


def _snap(flat: Dict[Key, Any]) -> Snapshot:
    s = Snapshot()
    s.objects = {k[1]: (v, {}) for k, v in flat.items() if k[0] == "node"}
    for k, v in flat.items():
        if k[0] == "prop" and k[1] in s.objects:
            s.objects[k[1]][1][k[2]] = v
        elif k[0] == "at":
            s.location[k[1]] = v
        elif k[0] == "held":
            s.holder[k[1]] = v
        elif k[0] == "edge":
            s.edges.setdefault(k[1], set()).add((k[2], k[3]))
    return s


def event(who: str, action: str, before: Snapshot, after: Snapshot) -> Event:
    a, b = _flat(before), _flat(after)
    return Event(who, action, {k: (a.get(k), b.get(k)) for k in a.keys() | b.keys() if a.get(k) != b.get(k)})


def undo(snap: Snapshot, e: Event) -> Snapshot:
    """没有这件事会是什么样。后来又被别的事改过的状态不动。"""
    flat = _flat(snap)
    for k, (old, new) in e.changes.items():
        if flat.get(k) == new:
            if old is None:
                flat.pop(k, None)
            else:
                flat[k] = old
    return _snap(flat)


def then(a: Event, b: Event) -> Event:
    """同一个人先后做的两件，合成一件：只剩头和尾；又改回去的就没了。"""
    both = {k: (a.changes.get(k, b.changes.get(k))[0], b.changes.get(k, a.changes.get(k))[1]) for k in {**a.changes, **b.changes}}
    return Event(b.who, b.action, {k: v for k, v in both.items() if v[0] != v[1]})


def redo(snap: Snapshot, e: Event) -> Snapshot:
    """他看见了这件事之后以为的样子：改过的状态都是新的。"""
    flat = _flat(snap)
    for k, (_, new) in e.changes.items():
        if new is None:
            flat.pop(k, None)
        else:
            flat[k] = new
    return _snap(flat)


def owed(now: Snapshot, events: List[Event], me: str, other: str, goals: Dict[str, Any]) -> int:
    """events 按先后；goals：{人: 他想要什么}。"""
    total, after = 0, now
    for e in reversed(events):
        before = undo(after, e)
        if e.who == other and me in goals:
            total += bearing.bearing(before, after, me, goals[me])
        elif e.who == me and other in goals:
            total -= bearing.bearing(before, after, other, goals[other])
        after = before
    return total
