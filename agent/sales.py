"""
卖货委托：商人（或店主）挂着的「这一类东西我卖」，谁来买都行。挂着就是在卖，撤下就是不卖了。

  (:Contract {kind: 'sale', to: 卖的人, from: '', item: 那一类, status: open | withdrawn, since, data})

  那一类：物品的 item_kind 或 archetype（"fish"、"bowl_of_stew"）。按类挂，不按件：他手上（或他店面容器里）
  这一类的哪一件都能买；卖光了、不卖这类了由规则撤下（content/base/rules/trade.pl、content/rpg/rules/market.pl）。

  他的货：手上拿着的，或者他拥有（OWNS）的店面容器（shop: true，如 diner 柜台）里装着的。

谁挂、什么时候撤由规则定（图操作 offer / withdraw_offer，见 actions/graph_ops.py）；买的时候合约规则
（trade.pl 的 buy）查这一类挂着没有，规划时也是问规则（plan_contract：跟挂着的人按类买）。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

KIND = "sale"
OPEN = "open"


def _kind(k: Any) -> str:
    return str(k or "").strip().lower()


def _id(seller: str, kind: str, since: float) -> str:
    return f"sale|{seller}|{kind}|{float(since):g}"


def is_open(world: Any, seller: str, kind: str) -> bool:
    rows = world.run_query(
        "MATCH (c:Contract {kind: 'sale', to: $s, item: $k, status: 'open'}) RETURN c.id AS id LIMIT 1",
        s=seller, k=_kind(kind),
    ) or []
    return bool(rows)


def offer(world: Any, seller: str, kind: str, *, at: float = 0.0) -> bool:
    """挂上（已经挂着就不动）。返回这次是不是新挂的。"""
    kind = _kind(kind)
    if not seller or not kind or is_open(world, seller, kind):
        return False
    cid = _id(seller, kind, at)
    data = {"type": KIND, "seller": seller, "kind": kind, "since": float(at)}
    world.run_query(
        "MERGE (c:Contract {id: $id}) "
        "SET c.name = $id, c.kind = 'sale', c.from = '', c.to = $s, c.key = $key, c.item = $k, "
        "c.status = 'open', c.since = $t, c.data = $d, c.waiting = '', c.deal = ''",
        id=cid, s=seller, key=f"{seller}|{kind}", k=kind, t=float(at), d=json.dumps(data, ensure_ascii=False),
    )
    return True


def withdraw(world: Any, seller: str, kind: str, why: str = "") -> bool:
    """撤下（没挂着就不动）。返回撤没撤。"""
    rows = world.run_query(
        "MATCH (c:Contract {kind: 'sale', to: $s, item: $k, status: 'open'}) "
        "SET c.status = 'withdrawn', c.why = $why RETURN c.id AS id",
        s=seller, k=_kind(kind), why=str(why or ""),
    ) or []
    return bool(rows)


def offers(world: Any, seller: Optional[str] = None) -> List[Dict[str, str]]:
    """开着的卖货委托：[{seller, kind}]，可只看一个人的。"""
    q = "MATCH (c:Contract {kind: 'sale', status: 'open'})" + (" WHERE c.to = $s" if seller else "")
    rows = world.run_query(q + " RETURN c.to AS s, c.item AS k ORDER BY c.since", s=seller or "") or []
    return [{"seller": str(r.get("s") or ""), "kind": str(r.get("k") or "")} for r in rows]


# Cypher 表达式：查询里的物品 i 在卖（卖家——拿着它的人或装着它的店面容器的主人——挂着这一类）。
# 界面、API、提示词用（返回给客户端的字段照旧叫 for_sale）
ON_SALE_CYPHER = (
    "EXISTS { MATCH (sale:Contract {kind: 'sale', status: 'open'}) "
    "WHERE sale.item IN [toLower(coalesce(i.item_kind, '')), toLower(coalesce(i.archetype, ''))] "
    "AND (EXISTS { MATCH (:Person {name: sale.to})-[:HAS_ITEM]->(i) } "
    "OR EXISTS { MATCH (:Person {name: sale.to})-[:OWNS]->(sb:Item)-[:CONTAINS]->(i) WHERE coalesce(sb.shop, false) }) }"
)
