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
    if "{to: $to, status: 'open'}" in q:
        return [{"d": c["data"], "s": c["status"]} for c in rows if c["to"] == k["to"] and c["status"] == "open"]
    if "c.key IN $keys" in q:
        return [{"k": c["key"]} for c in rows if c["to"] == k["to"] and c["key"] in k["keys"]]
    if "{from: $frm}" in q:
        return [{"d": c["data"], "s": c["status"], "to": c["to"]} for c in rows if c["from"] == k["frm"]]
    raise AssertionError(f"fake_contracts: unknown query {q}")


def contracts_of(world: Any) -> List[Dict[str, Any]]:
    return sorted(_store(world).values(), key=lambda c: c["since"])
