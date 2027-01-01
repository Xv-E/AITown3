"""
契约（委托）：「谁欠谁一件事」，存在图里（:Contract），双方都看得到。
一个人手上该办的事全是委托：待办清单（todos.py）就是 to = 她、还开着的那些，不另外存。
委托人可以是她自己（from = to）：分内的杂务、自己日程上的班——没有对方，不付钱，了结了也不报给规则（没有好感、名声的后果）。

  (:Contract {id, name, from, to, kind, key, status, since, item, data})
    from    请她办事的人（答应了谁 / 挂委托的人）；自己给自己的（杂务、自己的日程）from = to
    to      要去办的人；委托板上还没人接的委托为 ""
    kind    task（对话里答应做的事）| shift（日程上的一班）| deliver（给他弄一样东西：对话里答应的，或委托板上的）
            | chore（分内的杂务：内容规则 chore/2 这一刻列出来的；规则不再列出就算办成。同一件杂务一直用同一个节点）
            | arrangement（长期约定：日程上的一段，每天照它生成一班 shift；见 arrangements.py）
            | deal（两个人谈成的一笔：一串条款，要人办的条款各是一份 deliver / task；见 deals.py）
            | sale（卖货委托：to 卖这一类东西 item，谁买都行；挂着就是在卖。见 sales.py）
    status  open | done | dropped（她说不办了）| broken（到期没办）
            | withdrawn（委托板上没人接、撤下了）| cancelled（约定作废了，这一条撤掉，不算她违约；见 deals.py）
            arrangement 只有 open / ended（日程改了）
    item    deliver：要的那类东西（规则里读）
    data    待办那一条的全部内容（JSON：目标、时段、几点到、酬劳……）
    deal / waiting  约定里的一条：属于哪笔（deals.py）、还没轮到时在等什么（"" = 轮到了；规则读它）

委托板（job_board.py）上的委托就是 to 为空的 deliver：谁决定去办（或直接把东西交过去）就成了他的。

办的人这边：待办清单（todos.py）里的 task / shift 就是从这里读的，写回也写到这里。
请人办事的那边：owed_to 列出别人欠她的，进她的决策提示词（谁答应了什么、办得怎么样）。
办没办成由代码判定（todos.py），不由大模型说了算。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional

KINDS = ("task", "shift", "deliver", "chore")
ARRANGEMENT = "arrangement"  # 长期约定（不在待办清单上：清单上的是它每天生成的 shift）
OFFER = ""  # 委托板上还没人接：to 为空
OPEN = "open"
OUTCOMES = {"open": "still to do", "done": "done", "dropped": "gave it up", "broken": "didn't do it",
            "withdrawn": "called off", "cancelled": "called off"}
SHOW_CLOSED = 4  # 别人欠我的：最近了结的列几件


def is_contract(todo: Dict[str, Any]) -> bool:
    return todo.get("type") in KINDS


def is_self(contract: Dict[str, Any]) -> bool:
    """自己给自己的委托（杂务、自己日程上的班）：data 里没写委托人（for）。"""
    return not contract.get("for")


def is_deliver(todo: Dict[str, Any]) -> bool:
    return todo.get("type") == "deliver"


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
    if todo.get("done") or todo.get("arrived") or todo.get("given"):
        return "done"  # given：交到了的东西（on_give 记的；review 拿掉时存着的那份没有 done）
    if todo.get("withdrawn"):
        return "withdrawn"
    return "broken"


def contract_id(who: str, todo: Dict[str, Any], key: str) -> str:
    # 班一天一份（key 里带着第几天）；答应的事同一件可以办完再答应一次，带上答应的时间
    if todo.get("type") in ("shift", "chore"):  # 杂务：同一件一直是这一个节点（规则再列出时重新打开）
        return f"{who}|{key}"
    if todo.get("type") == ARRANGEMENT:  # 同一段可以结束了以后再约一次：带上约定的时间
        return f"arrangement|{who}|{key}|{float(todo.get('since') or 0):g}"
    if todo.get("type") == "deliver":  # 不带办的人：委托板上的委托被人接了还是同一份
        return f"deliver|{todo.get('for')}|{todo.get('kind')}|{float(todo.get('since') or 0):g}"
    return f"{who}|{key}|{float(todo.get('since') or 0):g}"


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
    """她还欠着的（open），待办清单上的那几种（长期约定不算）。"""
    rows = world.run_query(
        "MATCH (c:Contract {to: $to, status: 'open'}) WHERE NOT c.kind IN ['arrangement', 'deal', 'sale'] "
        "RETURN c.data AS d, c.status AS s ORDER BY c.since",
        to=to,
    )
    return _parse(rows)


def booked(world: Any, to: str, *, since: float) -> List[Dict[str, Any]]:
    """她约了时间的事（班不算），带 status：还开着的都列，了结了的只列约在 since 以后的。日程页用。"""
    rows = world.run_query(
        "MATCH (c:Contract {to: $to}) WHERE c.kind IN ['task', 'deliver'] AND c.from_t IS NOT NULL "
        "AND (c.status = 'open' OR c.due_t >= $since) RETURN c.data AS d, c.status AS s ORDER BY c.from_t",
        to=to, since=float(since),
    )
    return _parse(rows)


def promised(world: Any, to: str, frm: str = "", *, limit: int = 8) -> List[Dict[str, Any]]:
    """她答应过别人（或 frm 一个人）的事，不管结局，新的在前。自己给自己的不算。"""
    rows = world.run_query(
        "MATCH (c:Contract {to: $to}) WHERE c.kind IN ['task', 'deliver'] AND c.from <> $to "
        "AND ($frm = '' OR c.from = $frm) RETURN c.data AS d, c.status AS s ORDER BY c.since DESC LIMIT $n",
        to=to, frm=frm, n=int(limit),
    )
    return _parse(rows)


def past_shifts(world: Any, to: str, *, now: float, limit: int = 3) -> List[Dict[str, Any]]:
    """她已经过去的班，带 status（去了 / 没去），新的在前。"""
    rows = world.run_query(
        "MATCH (c:Contract {to: $to, kind: 'shift'}) WHERE c.status <> 'open' "
        "RETURN c.data AS d, c.status AS s ORDER BY c.since DESC LIMIT 20",
        to=to,
    )
    past = [d for d in _parse(rows) if float(d.get("end_t") or 0) <= now]
    return sorted(past, key=lambda d: -float(d.get("end_t") or 0))[:limit]


def known_keys(world: Any, to: str, keys: List[str]) -> set:
    """这些 key 里哪些已经有过契约（不管结局）：说了不去的班不会被日程再记上。"""
    if not keys:
        return set()
    rows = world.run_query(
        "MATCH (c:Contract {to: $to}) WHERE c.key IN $keys RETURN c.key AS k", to=to, keys=list(keys),
    ) or []
    return {str(r.get("k")) for r in rows}


def put(world: Any, who: str, todo: Dict[str, Any], *, key: str, status: Optional[str] = None) -> None:
    """记下 / 更新一份契约（待办那一条原样存进 data）。没写委托人（for）的是她自己给自己的：from = to。"""
    import when

    todo.setdefault("cid", contract_id(who, todo, key))
    win = when.window(todo) or (None, None)  # 约好的时间：规则据此看迟没迟到（contracts.pl）
    st = status or status_of(todo)
    world.run_query(
        "MERGE (c:Contract {id: $id}) "
        "SET c.name = $id, c.from = $frm, c.to = $to, c.kind = $kind, c.key = $key, c.status = $status, "
        "c.since = $since, c.item = $item, c.data = $data, c.waiting = $waiting, c.deal = $deal, "
        "c.from_t = $from_t, c.due_t = $due_t, c.meet = $meet, c.place = $place",
        from_t=win[0], due_t=win[1], meet=todo.get("meet"),
        place=str((todo.get("goal") or {}).get("target_entity") or "") if todo.get("meet") else None,
        waiting=str(todo.get("waiting") or ""), deal=str(todo.get("deal") or ""),
        id=todo["cid"], frm=str(todo.get("for") or who or ""), to=who, kind=str(todo.get("type")), key=key,
        status=st, since=float(todo.get("since") or 0), item=str(todo.get("kind") or "") if is_deliver(todo) else "",
        data=json.dumps(todo, ensure_ascii=False),
    )


def deliveries(world: Any, *, status: Optional[str] = OPEN, limit: int = 0) -> List[Dict[str, Any]]:
    """deliver 契约（委托板用）：每件带 to（谁在办，"" = 还没人接）、status。status=None 不限，新的在前。"""
    where = "c.kind = 'deliver'" + (" AND c.status = $st" if status else "")
    order = "c.since" if status else "c.since DESC"
    rows = world.run_query(
        f"MATCH (c:Contract) WHERE {where} RETURN c.data AS d, c.status AS s, c.to AS to ORDER BY {order}"
        + (" LIMIT $n" if limit else ""),
        st=status or "", n=int(limit),
    ) or []
    out = []
    for r in rows:
        for d in _parse([r]):
            d["owed_by"] = str(r.get("to") or "")
            out.append(d)
    return out


def owed_to(world: Any, frm: str) -> List[Dict[str, Any]]:
    """别人欠 frm 的：还没了结的全列，了结了的列最近几件。每件带 to（谁欠的）和 status。自己给自己的不算。"""
    if not frm:
        return []
    rows = world.run_query(
        "MATCH (c:Contract {from: $frm}) WHERE NOT c.kind IN ['arrangement', 'deal', 'sale'] AND c.to <> $frm "
        "RETURN c.data AS d, c.status AS s, c.to AS to ORDER BY c.since",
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
