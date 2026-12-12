"""
长期约定：日程上的每一段都是一份契约（:Contract {kind: 'arrangement'}），每天照它生成一班 shift（todos.sync_shifts）。

  (:Contract {kind: 'arrangement', from, to, status, data})
    to      照这段过日子的人
    from    这段是给谁的：雇主（给人干活）；"" = 她自己的安排（睡觉、吃饭、串门……）
    status  open | ended（不干了 / 被辞了）
    data    这一段：{start, end, location, activity, social, action, for, pay, since, order}

硬约定 / 软约定：from 不为空的是答应别人的（上班），失约有后果；自己的安排只是习惯，不去也没有契约后果。

Person.routine 是只读镜像：约定一变就照还有效的那几段重写一遍，给旧的读取方用
（routine.load_person_routine、内容规则 prop(P, routine, _)、网页、存档）。改日程要改约定，不要直接写 Person.routine。
世界文件里照旧写 routine：建世界、读存档时（migrate），以及第一次用到某人的约定时，没有约定的人照 Person.routine 记上。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

TERMS = ("start", "end", "location", "activity", "social", "action", "for", "pay")


def _slot(terms: Dict[str, Any]) -> Any:
    from routine import parse_routine

    got = parse_routine([terms])
    return got[0] if got else None


def _key(terms: Dict[str, Any]) -> str:
    slot = _slot(terms)
    return slot.key if slot is not None else ""


def terms_of(raw: Dict[str, Any]) -> Dict[str, Any]:
    """日程一段（世界文件 / Person.routine 的写法）只留约定里的那几项，空的不写。"""
    return {k: raw[k] for k in TERMS if raw.get(k) not in (None, "", False, 0) or k in ("start", "end")}


def is_hard(a: Dict[str, Any]) -> bool:
    """答应别人的（上班）：失约有后果。"""
    return bool(str(a.get("for") or "").strip())


def _raw_routine(world: Any, who: str) -> List[Dict[str, Any]]:
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.routine AS r", n=who) or []
    raw = rows[0].get("r") if rows else None
    try:
        items = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except (TypeError, ValueError):
        return []
    return [s for s in items if isinstance(s, dict)] if isinstance(items, list) else []


def _all(world: Any, who: str) -> List[Dict[str, Any]]:
    import contracts

    rows = world.run_query(
        "MATCH (c:Contract {to: $to, kind: 'arrangement'}) RETURN c.data AS d, c.status AS s ORDER BY c.since",
        to=who,
    ) or []
    out = contracts._parse(rows)
    out.sort(key=lambda a: (float(a.get("since") or 0), int(a.get("order") or 0)))
    return out


def put(world: Any, who: str, a: Dict[str, Any], *, status: Optional[str] = None) -> Dict[str, Any]:
    import contracts

    a["type"] = contracts.ARRANGEMENT
    contracts.put(world, who, a, key=a.get("key") or _key(a), status=status or a.get("status") or contracts.OPEN)
    return a


def add(world: Any, who: str, raw: Dict[str, Any], *, since: float = 0.0, order: int = 0,
        mirror_now: bool = True) -> Optional[Dict[str, Any]]:
    """记一份约定（日程上新的一段）。写不成一段的（没地点、时间不对）返回 None。"""
    terms = terms_of(raw)
    key = _key(terms)
    if not key:
        return None
    if mirror_now:
        ensure(world, who)  # 还只有 Person.routine 的人：先把原来的日程记上，新的这段才不会把它们挤掉
    a = dict(terms, since=float(since), order=int(order), key=key)
    put(world, who, a)
    if mirror_now:
        mirror(world, who)
    return a


def ensure(world: Any, who: str) -> List[Dict[str, Any]]:
    """她名下的约定（不管结局）；还一份都没有、Person.routine 里写着日程的（新建的世界 / 旧存档），照日程记上。"""
    got = _all(world, who)
    if got:
        return got
    for i, raw in enumerate(_raw_routine(world, who)):
        a = add(world, who, raw, order=i, mirror_now=False)
        if a is not None:
            a["status"] = "open"
            got.append(a)
    return got


def of(world: Any, who: str) -> List[Dict[str, Any]]:
    """她还有效的约定，按日程的先后。"""
    return [a for a in ensure(world, who) if (a.get("status") or "open") == "open"]


def mirror(world: Any, who: str) -> None:
    """Person.routine 照还有效的约定重写（只读镜像）。"""
    slots = [terms_of(a) for a in of(world, who)]
    world.run_query("MATCH (p:Person {name: $n}) SET p.routine = $r", n=who,
                    r=json.dumps(slots, ensure_ascii=False))


def end(world: Any, who: str, items: List[Dict[str, Any]], *, by: str, now: Optional[float] = None) -> None:
    """结束这几份约定（ended），镜像跟着改。"""
    for a in items:
        a["ended_by"] = by
        if now is not None:
            a["ended_t"] = float(now)
        put(world, who, a, status="ended")
    mirror(world, who)


def employers_of(world: Any, who: str) -> List[str]:
    return sorted({str(a.get("for")) for a in of(world, who) if is_hard(a)})


def workers_of(world: Any, me: str) -> List[str]:
    """谁有给 me 干活的约定（me 雇着的人）。还没记成约定的人（日程里写着 me）也先记上再看。"""
    rows = world.run_query(
        "MATCH (c:Contract {from: $frm, kind: 'arrangement', status: 'open'}) RETURN c.to AS to", frm=me,
    ) or []
    names = {str(r.get("to")) for r in rows if r.get("to")}
    rows = world.run_query(
        "MATCH (p:Person) WHERE p.routine CONTAINS $m RETURN p.name AS n", m=f'"{me}"',
    ) or []
    names |= {str(r.get("n")) for r in rows if r.get("n")}
    return sorted(n for n in names if any(str(a.get("for") or "").lower() == me.lower() for a in of(world, n)))


def sync_from(world: Any, who: str, raw: List[Dict[str, Any]], *, now: float = 0.0, by: str = "") -> None:
    """照一份写好的日程（世界文件 / 蓝图）对齐她的约定：日程里没有了的结束，新的记上，没变的不动。"""
    want = [terms_of(r) for r in raw if isinstance(r, dict)]
    have = of(world, who)
    gone = [a for a in have if terms_of(a) not in want]
    if gone:
        end(world, who, gone, by=by)
    kept = [terms_of(a) for a in have if a not in gone]
    for i, t in enumerate(want):
        if t not in kept:
            add(world, who, t, since=now, order=i, mirror_now=False)
    mirror(world, who)


def migrate(world: Any) -> int:
    """建世界 / 读存档之后：日程写着、还没有约定的人都记上。返回记了几个人。"""
    rows = world.run_query(
        "MATCH (p:Person) WHERE p.routine IS NOT NULL AND p.routine <> '[]' AND p.routine <> '' "
        "AND NOT EXISTS { MATCH (c:Contract {to: p.name, kind: 'arrangement'}) } RETURN p.name AS n",
    ) or []
    n = 0
    for r in rows:
        if r.get("n") and ensure(world, str(r["n"])):
            n += 1
    return n
