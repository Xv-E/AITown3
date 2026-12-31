"""误了事，是谁害的：答应别人的事被人耽误了，记在那条待办上；见到等他的人说出来，对方信了才改账。

  held_up = {"by": 拿走东西的人, "item", "place": 从哪拿的, "t": 什么时候拿的, "late": 误了多少（规则 lateness 的尺度）,
             "late_was": 就算没被拿走也要迟的, "how": 不是拿走、是弄成了什么样（"Chest is locked now"）, "back": 晚了才还回来的时候}
  excuse  = held_up + {"kind": 等的人记下的那笔（late_word / broke_word）, "at": 什么时候记的, "actual": 实际迟了多少}

  note     被人拿走了要用的东西，误了期限（conflicts.harm 的 late）：记上 held_up；还得及时就划掉（late = 0）
  settled  那件事迟着办成、或者失约了结：held_up 变成 excuse，等见了面说
  waiting  见面时有什么要说的（talk_tags 的 excuse 标签），对方信不信（规则 believes_excuse）。只读
  tell     说了：信了就把怪他的那部分减掉，转到害他的人头上（规则 shift_blame）。一件事只说一回

只说真记下来的原因，不编；只追一层，不问那个人又是为什么拿的。在主线程里写（待办是整份读写的）。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

KINDS = {"late": "late_word", "broken": "broke_word"}


def _write(world: Any, todo: Dict[str, Any]) -> None:
    """只改这一份契约里记的话，开没开着、办没办成都不动。"""
    world.run_query("MATCH (c:Contract {id: $id}) SET c.data = $d", id=str(todo.get("cid") or ""),
                    d=json.dumps(todo, ensure_ascii=False))


def note(world: Any, who: str, todo_key: str, held: Dict[str, Any]) -> bool:
    """who 答应别人的那条（已经了结、或者是自己的事就不记）。late <= 0：不碍事了，划掉。同一条里留误得多的那次。"""
    import todos

    t = todos.by_key(world, who, todo_key)
    if t is None or not t.get("for") or t["for"] == who:
        return False
    was = t.get("held_up") or {}
    same = was.get("by") == held["by"] and was.get("item") == held["item"]
    if held["late"] <= 0:
        if not same:
            return False
        del t["held_up"]
    elif was and not same and float(was["late"]) >= held["late"]:
        return False
    else:
        t["held_up"] = dict(held)
    _write(world, t)
    return True


def settled(world: Any, who: str, todo: Dict[str, Any], outcome: str) -> None:
    """了结了（outcome：todos.settle 报给规则的）：迟了、失约了，又真是被人耽误的，留着见面说。"""
    import when
    from combat import now as _now
    from rulebook import ask

    held, win = todo.pop("held_up", None), when.window(todo)
    if not held or outcome not in KINDS or win is None:
        return
    at = _now(world)
    done = float(todo["arrived_t"]) if todo.get("arrived_t") is not None else at
    got = ask(world, "H", f"once(lateness({win[1]}, {done}, H))", at=at)
    if got and float(got[0]) > 0:
        todo["excuse"] = {**held, "kind": KINDS[outcome], "at": at, "actual": float(got[0])}
    _write(world, todo)


def _believed(world: Any, by: str, to: str, x: Dict[str, Any], *, now: float) -> bool:
    from prolog_engine import atom
    from rulebook import ask

    if x["by"] == to:
        return True  # 就是她自己拿的
    # 那段时间里她亲眼见过东西还好好地在原处
    seen = world.run_query(
        "MATCH (:Person {name: $n})-[k:KNOWS]->(:Item {name: $i}) "
        "WHERE k.t > $a AND k.t < $b AND coalesce(k.holder, '') = '' AND k.loc = $l "
        "AND coalesce(k.source, 'seen') = 'seen' RETURN 1 AS ok",
        n=to, i=x["item"], a=float(x["t"]), b=float(x.get("back") or now), l=str(x.get("place") or ""))
    own = 1 if x.get("kind") == "broke_word" else 0  # 这回的失约不拿来说他一向不可信
    return bool(ask(world, "yes", f"once(believes_excuse({atom(to)}, {atom(by)}, {own}, {'yes' if seen else 'no'}))", at=now))


def _msg(world: Any, by: str, to: str, t: Dict[str, Any], x: Dict[str, Any], *, now: float) -> Dict[str, Any]:
    return {"act": "excuse", "by": by, "to": to, "about": x["item"], "who": x["by"], "cid": str(t["cid"]),
            "believed": _believed(world, by, to, x, now=now), **({"how": x["how"]} if x.get("how") else {})}


def for_delay(world: Any, by: str, to: str, t: Dict[str, Any], *, now: float) -> Optional[Dict[str, Any]]:
    """by 要跟 to 说这件得晚些：是被人耽误的就说出来；不是就 None。只读。"""
    x = t.get("held_up")
    return {**_msg(world, by, to, t, x, now=now), "early": True} if x else None


def waiting(world: Any, by: str, to: str, *, now: float) -> List[Dict[str, Any]]:
    """by 有一件误了 to 的事还没解释：说一件，to 回一句信不信。只读。"""
    rows = world.run_query("MATCH (c:Contract {to: $by, from: $to}) WHERE c.status <> 'open' AND c.data CONTAINS '\"excuse\":' "
                           "RETURN c.data AS d ORDER BY c.since", by=by, to=to) or []
    for r in rows:
        t = json.loads(r["d"])
        if t.get("excuse"):
            m = _msg(world, by, to, t, t["excuse"], now=now)
            return [m, {"act": "accept" if m["believed"] else "doubt", "by": to, "to": by, "about": ""}]
    return []


def tell(world: Any, m: Dict[str, Any], *, now: float, allowed: bool = False) -> None:
    """说出口了。还没办完的（early）：对方准他拖了，或者不信，这个原因就用掉了；信了却不准，留着以后算。"""
    import dossier
    from rulebook import ask

    rows = world.run_query("MATCH (c:Contract {id: $id}) RETURN c.data AS d", id=m["cid"]) or []
    t = json.loads(rows[0]["d"]) if rows else {}
    slot = "held_up" if m.get("early") else "excuse"
    x = t.get(slot)
    if not x or (m.get("early") and m["believed"] and not allowed):
        return
    del t[slot]
    _write(world, t)
    if not m["believed"]:
        return
    kind = str(x.get("kind") or "none")
    got = ask(world, "[Off, On]", f"once(shift_blame({kind}, {float(x['late'])}, {float(x.get('late_was') or 0)}, "
                                  f"{float(x.get('actual') or 0)}, Off, On))", at=now)
    if not got:
        return
    off, on = map(float, got[0])
    if off > 0:
        dossier.settle(world, m["to"], m["by"], kind, "to_me", off, since=float(x["at"]), at=now)
    if on > 0:  # 是她自己拿的：不记（dossier.record 不记自己）
        dossier.record(world, m["to"], x["by"], "held_up", "to_me", amount=on, at=now,
                       text=f"{x['by']} got in {m['by']}'s way ({x['how']}), so what {m['by']} promised me came late" if x.get("how")
                       else f"{x['by']} took the {x['item']} {m['by']} needed, so what {m['by']} promised me came late")
