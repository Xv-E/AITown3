"""测试用：假世界里的契约节点（agent/contracts.py 那几句查询），存在一个 dict 里。

假世界的 run_query 开头加一句：
    got = contract_query(self, q, k)
    if got is not None:
        return got
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _store(world: Any) -> Dict[str, Dict[str, Any]]:
    if not hasattr(world, "_contracts"):
        world._contracts = {}
    return world._contracts


def contract_query(world: Any, q: str, k: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    if ":Contract" not in q:
        return None
    store = _store(world)
    rows = sorted(store.values(), key=lambda c: c["since"])
    if q.startswith("MERGE (c:Contract {id: $id})"):
        store[k["id"]] = {"id": k["id"], "from": k["frm"], "to": k["to"], "kind": k["kind"], "key": k["key"],
                          "status": k["status"], "since": k["since"], "data": k["data"]}
        return []
    if "{to: $to, kind: 'arrangement'}" in q:  # arrangements：她名下的长期约定（不管结局）
        return [{"d": c["data"], "s": c["status"]} for c in rows if c["to"] == k["to"] and c["kind"] == "arrangement"]
    if "{from: $frm, kind: 'arrangement', status: 'open'}" in q:  # 谁给 frm 干活
        return [{"to": c["to"]} for c in rows
                if c["from"] == k["frm"] and c["kind"] == "arrangement" and c["status"] == "open"]
    if "{to: $to, kind: 'shift'}" in q:  # contracts.past_shifts
        return [{"d": c["data"], "s": c["status"]} for c in reversed(rows)
                if c["to"] == k["to"] and c["kind"] == "shift" and c["status"] != "open"]
    if "$frm = '' OR c.from = $frm" in q:  # contracts.promised
        return [{"d": c["data"], "s": c["status"]} for c in reversed(rows)
                if c["to"] == k["to"] and c["kind"] in ("task", "deliver") and c["from"] != k["to"]
                and k["frm"] in ("", c["from"])][:k["n"]]
    if "{to: $to, status: 'open'}" in q:
        return [{"d": c["data"], "s": c["status"]} for c in rows
                if c["to"] == k["to"] and c["status"] == "open" and c["kind"] not in ("arrangement", "deal")]
    if "{kind: $k}) WHERE c.from = $p OR c.to = $p" in q:  # quests：玩家参与的约定（不管结局）
        return [{"d": c["data"], "s": c["status"]} for c in rows
                if c["kind"] == k["k"] and k["p"] in (c["from"], c["to"])]
    if q.startswith("MATCH (c:Contract {id: $id}) RETURN c.data"):  # deals.load
        return [{"d": store[k["id"]]["data"]}] if k["id"] in store else []
    if "{kind: $k, status: 'open'}) RETURN c.data" in q:  # deals.open_deals
        return [{"d": c["data"]} for c in rows if c["kind"] == k["k"] and c["status"] == "open"]
    if "{to: $w, key: $k}" in q:  # deps._status：最近那一份怎么了结的
        return [{"s": c["status"]} for c in reversed(rows) if c["to"] == k["w"] and c["key"] == k["k"]][:1]
    if "{kind: 'task', status: 'open'}) WHERE c.from = c.to" in q:  # todos.call_off
        return [{"to": c["to"], "d": c["data"]} for c in rows
                if c["kind"] == "task" and c["status"] == "open" and c["from"] == c["to"]]
    if "c.key IN $keys" in q:
        return [{"k": c["key"]} for c in rows if c["to"] == k["to"] and c["key"] in k["keys"]]
    if "{from: $frm}" in q:
        return [{"d": c["data"], "s": c["status"], "to": c["to"]} for c in rows
                if c["from"] == k["frm"] and c["to"] != k["frm"] and c["kind"] not in ("arrangement", "deal")]
    if "c.kind = 'deliver'" in q:  # contracts.deliveries（委托板）
        got = [c for c in rows if c["kind"] == "deliver" and (not k.get("st") or c["status"] == k["st"])]
        if "DESC" in q:
            got = list(reversed(got))
        if k.get("n"):
            got = got[:k["n"]]
        return [{"d": c["data"], "s": c["status"], "to": c["to"]} for c in got]
    raise AssertionError(f"fake_contracts: unknown query {q}")


def contracts_of(world: Any) -> List[Dict[str, Any]]:
    return sorted(_store(world).values(), key=lambda c: c["since"])


def post_offer(world: Any, poster: str, kind: str, *, reward: int = 0, taker: str = "", since: float = 0.0) -> None:
    """委托板上挂一张（taker 为空 = 还没人接）：和 job_board.post 记下的一样。"""
    import json

    data = {"type": "deliver", "for": poster, "kind": kind, "what": kind, "why": "", "since": since,
            "source": "board", "pay": reward, "had": 0}
    cid = f"deliver|{poster}|{kind}|{since:g}"
    data["cid"] = cid
    _store(world)[cid] = {"id": cid, "from": poster, "to": taker, "kind": "deliver", "key": f"{poster}|{kind}",
                          "status": "open", "since": since, "data": json.dumps(data)}
