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
    "AND (EXISTS { MATCH (:Person {name: sale.to})-[:HAS_ITEM]->(i) "
    "WHERE NOT EXISTS { MATCH (own:Person)-[:OWNS]->(i) WHERE own.name <> sale.to } } "
    "OR EXISTS { MATCH (:Person {name: sale.to})-[:OWNS]->(sb:Item)-[:CONTAINS]->(i) WHERE coalesce(sb.shop, false) }) }"
)


def known_goods(world: Any, me: str) -> List[Dict[str, Any]]:
    """me 知道的商人在卖的东西：[{trader, goods: ["SilverKey (12 cash)"]}]。
    知道 = 见过 / 听说过那一件在他手上，或者上次见他时他卖这一类（补了货的也算）；全知的人什么都知道。
    没见过的商人在卖什么不写：不然人还没下船就知道市场里有把银钥匙。"""
    from knowledge import load_knowledge

    k = load_knowledge(world, me)
    rows = world.run_query(
        f"""
        MATCH (t:Person)-[:HAS_ITEM]->(i:Item)
        WHERE coalesce(t.trader, false) AND {ON_SALE_CYPHER} AND t.name <> $n
        OPTIONAL MATCH (:Person {{name: $n}})-[s:LAST_SAW]->(t)
        RETURN t.name AS trader, i.name AS item, toString(coalesce(i.price, i.value, 0)) AS price,
               toLower(coalesce(i.item_kind, '')) AS kind, toLower(coalesce(i.archetype, '')) AS arch, s.sig AS sig
        ORDER BY trader, item
        """,
        n=me,
    ) or []
    out: Dict[str, List[str]] = {}
    for r in rows:
        if not k.omniscient and (k.items.get(r["item"]) or (None, None))[1] != r["trader"] \
                and not {r["kind"], r["arch"]} & _seen_selling(r.get("sig")):
            continue
        out.setdefault(r["trader"], []).append(f"{r['item']} ({r['price']} cash)")
    return [{"trader": t, "goods": g} for t, g in out.items()]


def _seen_selling(sig: Any) -> set:
    """上次见到他时看得出他卖哪几类（leads.meet 记的 LAST_SAW.sig）。"""
    try:
        return {str(x[1]).lower() for x in json.loads(sig or "[]") if x[0] == "sells"}
    except (TypeError, ValueError, IndexError):
        return set()


def sold_for_good(world: Any, who: str) -> List[Dict[str, str]]:
    """who 卖掉了、不会再有的那几类：[{kind, to: 卖给了谁（记得的话）}]。
    挂过、卖光撤下了，手上没有，也不在 sells 里了（孤品卖掉时规则拿掉的，content/rpg/rules/market.pl）。
    有店面容器的（柜台）不算：卖光了还会再做。"""
    rows = world.run_query(
        """
        MATCH (p:Person {name: $n}) WHERE coalesce(p.trader, false)
          AND NOT EXISTS { MATCH (p)-[:OWNS]->(b:Item) WHERE coalesce(b.shop, false) }
        MATCH (c:Contract {kind: 'sale', to: $n, status: 'withdrawn'}) WHERE c.why = 'sold out'
          AND NOT c.item IN [x IN coalesce(p.sells, []) | toLower(x)]
          AND NOT EXISTS { MATCH (o:Contract {kind: 'sale', to: $n, status: 'open'}) WHERE o.item = c.item }
          AND NOT EXISTS { MATCH (p)-[:HAS_ITEM]->(i:Item)
                           WHERE c.item IN [toLower(coalesce(i.item_kind, '')), toLower(coalesce(i.archetype, ''))] }
        RETURN c.item AS kind, max(c.sold_to) AS to ORDER BY kind
        """,
        n=who,
    ) or []
    return [{"kind": str(r["kind"]), "to": str(r.get("to") or "")} for r in rows if r.get("kind")]


def gone(world: Any, who: str, goal: Optional[Dict[str, Any]]) -> str:
    """这个打算要用手上的一样东西（卖掉它、送出它），而它早卖掉了、不会再有：返回那一类；不是就是 ""。"""
    goal = goal or {}
    if goal.get("goal") != "Perform action" or not goal.get("args"):
        return ""
    from content import get_content
    import refer

    spec = get_content().actions.get(str(goal.get("target_entity") or "")) or {}
    if not any(p.get("source") == "held" for p in spec.get("params") or []):
        return ""
    sold = {refer.plain(s["kind"]): s["kind"] for s in sold_for_good(world, who)}
    if not sold:
        return ""
    return next((sold[k] for k in (refer.thing(world, a)[0] for a in goal["args"]) if k in sold), "")


def note_sold(world: Any, seller: str, buyer: str, items: List[str], cash: int) -> None:
    """卖出去了：挂着的那份上记下卖给了谁（卖光以后还说得出来），卖的人也记得这件事。"""
    if not items:
        return
    world.run_query(
        "MATCH (i:Item) WHERE i.name IN $i "
        "MATCH (c:Contract {kind: 'sale', to: $s, status: 'open'}) "
        "WHERE c.item IN [toLower(coalesce(i.item_kind, '')), toLower(coalesce(i.archetype, ''))] SET c.sold_to = $b",
        s=seller, i=items, b=buyer,
    )
    from rulebook import apply_effects

    apply_effects(world, [{"op": "remember", "who": seller, "type": "trade", "actor": seller, "target": buyer,
                           "text": f"You sold {', '.join(items)} to {buyer} for {cash} cash."}])
