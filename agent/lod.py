"""远近分级（最简单的一版）：只模拟玩家附近的人。

玩家所在的地方往外 ACTIVE_HOPS 步以内（沿地点的真实连通，锁着的门也算）的人照常模拟；更远的人这一拍完全跳过——
不同步、不预读、不决策、不饿。对他们来说时间停住了：玩家走近时从停下的地方接着过，不补算。
回血、地盘、市场这些全局规则照旧。镜头跟着别人时（watch），那个人附近也算。

AITOWN3_ACTIVE_HOPS：几步以内算附近（默认 6）；写 off / all / 0 以下关掉（所有人都模拟）。
没有玩家的世界（测试、纯 NPC 模拟）所有人都模拟。
"""

from __future__ import annotations

import os
from typing import Any, Optional, Set

DEFAULT_HOPS = 6
_watched = ""  # 调试时镜头跟着的人（web/server.py /api/player/watch）：他附近也照常模拟


def watch(name: str) -> None:
    """镜头跟着 name（"" = 回到玩家身上）。"""
    global _watched
    _watched = str(name or "").strip()


def active_hops() -> Optional[int]:
    raw = os.environ.get("AITOWN3_ACTIVE_HOPS", str(DEFAULT_HOPS)).strip().lower()
    if raw in ("", "off", "all", "none"):
        return None
    try:
        hops = int(raw)
    except ValueError:
        return DEFAULT_HOPS
    return hops if hops >= 0 else None


def active_people(world: Any) -> Optional[Set[str]]:
    """这一拍要模拟的人（玩家附近的，和玩家自己）；None：所有人。"""
    hops = active_hops()
    if hops is None:
        return None
    from knowledge import area_places

    players = [r["name"] for r in world.run_query(
        "MATCH (p:Person) WHERE coalesce(p.is_player, false) OR p.role = 'player' RETURN p.name AS name"
    ) or [] if r.get("name")]
    if not players:
        return None
    places: Set[str] = set()
    for p in players + ([_watched] if _watched else []):
        places |= area_places(world, p, hops, locked=True)  # 隔着锁着的门也算附近
    rows = world.run_query(
        """
        MATCH (p:Person)-[:LOCATED_AT]->(l:Location) WHERE l.name IN $places RETURN p.name AS name
        UNION
        MATCH (p:Person) WHERE NOT (p)-[:LOCATED_AT]->(:Location) RETURN p.name AS name
        """, places=sorted(places)) or []  # 不在任何地方的（路上、刚建的）照常模拟
    return set(players) | {r["name"] for r in rows if r.get("name")}
