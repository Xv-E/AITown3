"""
契约：两个人之间「谁欠谁一件事」，存在图里（:Contract），双方都看得到。

  (:Contract {id, from, to, kind, key, status, since, data})
    from    请她办事的人（答应了谁 / 雇主）；自己的日程安排没有 from
    to      要去办的人
    kind    task（对话里答应做的事）| shift（日程上的一班）
    status  open | done | dropped（她说不办了）| broken（到期没办：没去上班）| ended（不干了 / 被辞了，没上完的班作废）
    data    待办那一条的全部内容（JSON：目标、时段、几点到岗、离岗记录……）

办的人这边：待办清单（todos.py）里的 task / shift 就是从这里读的，写回也写到这里。
请人办事的那边：owed_to 列出别人欠她的，进她的决策提示词（谁答应了什么、来没来、几点到、几点走的）。
办没办成由代码判定（todos.py），不由大模型说了算。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional

KINDS = ("task", "shift")
OPEN = "open"
SHOW_CLOSED = 4  # 别人欠我的：最近了结的列几件


def is_contract(todo: Dict[str, Any]) -> bool:
    return todo.get("type") in KINDS


def status_of(todo: Dict[str, Any]) -> str:
    """还在清单上的这一条算什么：说了不办 → dropped（马上了结）；其余 open。
    办成了的（task 做成、班收了工）要等清单拿掉它时才了结，好让调用方先记日志 / 记忆。"""
    return "dropped" if todo.get("dropped") else OPEN


def closed_status(todo: Dict[str, Any]) -> str:
    """从清单上拿掉时（办成 / 收工 / 放下）它的结局。"""
    if todo.get("ended"):
        return "ended"
    if todo.get("dropped"):
        return "dropped"
    if todo.get("done") or todo.get("arrived"):
        return "done"
    return "broken"


def contract_id(who: str, todo: Dict[str, Any], key: str) -> str:
    # 班一天一份（key 里带着第几天）；答应的事同一件可以办完再答应一次，带上答应的时间
    return f"{who}|{key}" if todo.get("type") == "shift" else f"{who}|{key}|{float(todo.get('since') or 0):g}"


def _parse(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for r in rows or []:
        try:
            d = json.loads(r.get("d") or "")
        except (TypeError, ValueError):
            continue
        if isinstance(d, dict):
            if r.get("s"):
                d["status"] = r["s"]
            out.append(d)
    return out


def open_for(world: Any, to: str) -> List[Dict[str, Any]]:
    """她还欠着的（open）。"""
    rows = world.run_query(
        "MATCH (c:Contract {to: $to, status: 'open'}) RETURN c.data AS d, c.status AS s ORDER BY c.since",
        to=to,
    )
    return _parse(rows)


def known_keys(world: Any, to: str, keys: List[str]) -> set:
    """这些 key 里哪些已经有过契约（不管结局）：说了不去的班不会被日程再记上。"""
    if not keys:
        return set()
    rows = world.run_query(
        "MATCH (c:Contract {to: $to}) WHERE c.key IN $keys RETURN c.key AS k", to=to, keys=list(keys),
    ) or []
    return {str(r.get("k")) for r in rows}


def put(world: Any, who: str, todo: Dict[str, Any], *, key: str, status: Optional[str] = None) -> None:
    """记下 / 更新一份契约（待办那一条原样存进 data）。"""
    todo.setdefault("cid", contract_id(who, todo, key))
    st = status or status_of(todo)
    world.run_query(
        "MERGE (c:Contract {id: $id}) "
        "SET c.from = $frm, c.to = $to, c.kind = $kind, c.key = $key, c.status = $status, "
        "c.since = $since, c.data = $data",
        id=todo["cid"], frm=str(todo.get("for") or ""), to=who, kind=str(todo.get("type")), key=key,
        status=st, since=float(todo.get("since") or 0), data=json.dumps(todo, ensure_ascii=False),
    )


def owed_to(world: Any, frm: str) -> List[Dict[str, Any]]:
    """别人欠 frm 的：还没了结的全列，了结了的列最近几件。每件带 to（谁欠的）和 status。"""
    if not frm:
        return []
    rows = world.run_query(
        "MATCH (c:Contract {from: $frm}) RETURN c.data AS d, c.status AS s, c.to AS to ORDER BY c.since",
        frm=frm,
    ) or []
    items = []
    for r in rows:
        for d in _parse([r]):
            d["owed_by"] = str(r.get("to") or "")
            items.append(d)
    still = [d for d in items if d.get("status") == OPEN]
    closed = [d for d in items if d.get("status") != OPEN][-SHOW_CLOSED:]
    return still + closed
