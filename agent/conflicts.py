"""
计划冲突 — 谁抢走了我要的东西。由此积下的怨记进关系档案（agent/dossier.py 的 took_needed）。

只看图状态：物品现在在谁手里 / 是否已被用掉；不含具体玩法。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

# 冲突给输家的触发器优先级：高于 INTERRUPT_PRIORITY，会打断 / 促成重新决策
CONFLICT_PRIORITY = 0.85
# 给赢家的：只作为下次决策的背景
RIVAL_PRIORITY = 0.5


def item_names(world: "Neo4jWorld", names: Iterable[str]) -> Set[str]:
    """names 中哪些是图里的 Item。"""
    wanted = sorted({str(n) for n in names if n and not str(n).startswith("kind:")})
    if not wanted:
        return set()
    rows = world.run_query(
        "MATCH (i:Item) WHERE i.name IN $names RETURN i.name AS name", names=wanted
    ) or []
    return {r["name"] for r in rows if r.get("name")}


def item_holder(world: "Neo4jWorld", item: str) -> Optional[str]:
    """物品现在被谁拿着；没人拿 / 物品已不存在都返回 None。"""
    rows = world.run_query(
        "MATCH (h:Person)-[:HAS_ITEM]->(:Item {name: $i}) RETURN h.name AS holder LIMIT 1",
        i=item,
    ) or []
    return rows[0]["holder"] if rows else None


def item_exists(world: "Neo4jWorld", item: str) -> bool:
    return bool(world.run_query("MATCH (i:Item {name: $i}) RETURN 1 AS ok LIMIT 1", i=item))
