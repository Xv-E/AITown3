"""闲聊：主动说起对方多半还不知道的事，按熟悉程度由浅入深；多半找熟人，偶尔找不熟的人。

说什么只看写了深浅（Fact.depth）的那些事，世界文件的 facts 里写 "depth"：
  1 谁都能听的    2 跟自己有关的    3 不轻易说的
没写 depth 的事（线索、公告……）从不主动说起；一件都没有的世界（庄园侦探）什么都不变。

社会渗透（Altman & Taylor）：跟一个人说过 OPEN 件第 d 层以上的事，又比一般人熟（NEAR），才跟他说第 d+1 层的（_level）。
一来一回：对方说了多深，我最多回多深。一对人一天只这样聊一回，所以熟起来要好几天。
别人告诉我的事也照同样的深浅转告，所以深的事多半留在熟人之间，偶尔漏出去。
弱关系（Granovetter）：每 100 次里有 WEAK 次去找最不熟的人，那时只说得出浅的，新鲜事就这样传到别的圈子。

不读心：对方知不知道，只凭我自己的根据（circles.py 记的 shared_with）；猜错了就是说了件他早知道的，那也算说起过。
"""

from __future__ import annotations

import random
import zlib
from typing import Any, Dict, List, Optional, Tuple

from routine import DAY_LENGTH_SECONDS

OPEN = 3                        # 说过这么多件这一层的，才说下一层
NEAR = {2: 1.0, 3: 1.5}         # 说到这一层，得比跟一般人熟几倍
WEAK = 15                       # 每 100 次有几次去找不熟的人
ONCE = DAY_LENGTH_SECONDS / 2   # 刚聊过的，隔这么久才再聊
AGAIN = 2 * DAY_LENGTH_SECONDS  # 都说过的事，隔这么久才又提起
Row = Dict[str, Any]


def _mind(world: Any, me: str, now: float) -> Tuple[List[Row], Dict[str, float]]:
    """我知道的、写了深浅的事，连同我以为谁也知道；我跟每个人比一般人熟几倍。"""
    import circles

    rows = [{**r, "with": dict(zip(r["who"], r["at"]))} for r in world.run_query(
        "MATCH (:Person {name: $me})-[k:KNOWS]->(f:Fact) WHERE f.depth IS NOT NULL "
        "RETURN f.name AS n, f.text AS text, f.depth AS depth, coalesce(f.rumor, false) AS rumor, coalesce(f.mentions, []) AS mentions, "
        "coalesce(k.shared_with, []) AS who, coalesce(k.shared_t, []) AS at ORDER BY n", me=me) or []]
    return rows, circles.closeness(world, me, now) if rows else {}


def _level(rows: List[Row], close: Dict[str, float], to: str) -> int:
    d = 1
    while d < 3 and sum(r["depth"] >= d and to in r["with"] for r in rows) >= OPEN and close.get(to, 0.0) >= NEAR[d + 1]:
        d += 1
    return d


def level(world: Any, me: str, to: str, now: float) -> int:
    """我跟 to 说得到多深（1～3）。"""
    return _level(*_mind(world, me, now), to)


def _chatted(rows: List[Row], to: str, now: float) -> bool:
    return any(now - r["with"][to] < ONCE for r in rows if to in r["with"])


def _bring_up(rows: List[Row], close: Dict[str, float], to: str, now: float, *, deepest: int = 3) -> Optional[Row]:
    """跟 to 说哪件：他多半不知道的，先说够得着的里面最深的、我以为最少人知道的；没有新的，就又提起说过的一件。"""
    if _chatted(rows, to, now):
        return None
    can = [r for r in rows if r["depth"] <= min(_level(rows, close, to), deepest)]
    new = [r for r in can if to not in r["with"] and f"Person:{to}" not in r["mentions"]]
    if new:
        return min(new, key=lambda r: (-r["depth"], len(r["with"]), r["n"]))
    old = [r for r in can if to in r["with"] and now - r["with"][to] >= AGAIN]
    return {**min(old, key=lambda r: (len(r["with"]), r["with"][to], r["n"])), "again": True} if old else None


def pick(world: Any, me: str, others: List[str], now: float) -> Optional[str]:
    """眼前这些人里找谁聊：多半挑熟的，偶尔挑最不熟的。挑中的今天聊过了、没话说，就不聊（""）。
    我没有可闲聊的事是 None：由别的规则定。"""
    rows, close = _mind(world, me, now)
    if not rows or not others:
        return None
    others = sorted(others)
    dice = random.Random(zlib.crc32(f"{me}|{now:.0f}".encode()))  # 同一时刻同样的骰子：长跑能重来
    if dice.randrange(100) < WEAK:
        who = min(others, key=lambda o: (close.get(o, 0.0), dice.random()))
    else:
        who = dice.choices(others, [(0.3 + close.get(o, 0.0)) ** 2 for o in others])[0]
    return who if _bring_up(rows, close, who, now) else ""


def exchange(world: Any, a: str, b: str, now: float) -> List[Row]:
    """a 找 b 闲聊，两个人各说起一件（标签 tell）。不写世界。"""
    out: List[Row] = []
    for by, to in ((a, b), (b, a)):
        said = _bring_up(*_mind(world, by, now), to, now, deepest=out[0]["depth"] if out else 3)
        if said and not (out and said["n"] == out[0]["about"]):
            out.append({"act": "tell", "by": by, "to": to, "about": said["n"], "label": "Fact", "text": str(said["text"]),
                        "faction": "", "rumor": bool(said["rumor"]), "kinds": [], "mentions": list(said["mentions"]),
                        "depth": int(said["depth"]), **({"again": True} if said.get("again") else {})})
    return out
