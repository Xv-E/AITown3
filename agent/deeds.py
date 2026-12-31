"""是谁做的：一次改动记成一个 :Deed 节点，看见的人连着它；没看见的，问到了才知道。

    (:Deed {id, who, thing, words, place, t, event})             谁把什么变成了什么样（event：owing.Event 写成 JSON）
    (:Person)-[:SAW_DEED {t, src}]->(:Deed)                      知道是谁做的：亲眼看见（seen）、自己做的（self）、听说的（told:谁）
    (:Person)-[:WONDERS {amount, goal, noticed, asked}]->(:Deed) 这件事帮了 / 碍了他，可他还不知道是谁：
        量好的先存着（amount，尺度同 helping.weigh）；到了那儿发现变了样（noticed）才会问人，问过谁记在 asked；
        知道了是谁（told）才入账，之前谁也不谢、谁也不怪。

谁帮了谁、碍了谁在 helping.py 算；这里只管谁知道。没人看见、也没碍着谁的事不记；过了 KEEP_DAYS 就忘了。
"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional

if TYPE_CHECKING:
    from owing import Event

KEEP_DAYS = 5

Msg = Dict[str, Any]


def _pack(e: "Event") -> str:
    return json.dumps({"who": e.who, "action": e.action, "changes": [[list(k), *v] for k, v in e.changes.items()]},
                      ensure_ascii=False, default=str)


def _unpack(raw: str) -> "Event":
    from owing import Event

    d = json.loads(raw)
    return Event(d["who"], d["action"], {tuple(k): (old, new) for k, old, new in d["changes"]})


def note(world: Any, e: "Event", thing: str, words: Iterable[str], place: str, seen: Iterable[str], *, t: float) -> str:
    """记下这件事和看见的人（做的人自己当然知道）。返回 id。"""
    from routine import DAY_LENGTH_SECONDS

    did = uuid.uuid4().hex[:12]
    world.run_query("MATCH (d:Deed) WHERE d.t < $old DETACH DELETE d", old=float(t) - KEEP_DAYS * DAY_LENGTH_SECONDS)
    world.run_query(
        "CREATE (d:Deed {id: $id, who: $who, thing: $thing, words: $words, place: $place, t: $t, event: $event}) "
        "WITH d MATCH (p:Person) WHERE p.name = $who OR p.name IN $seen "
        "CREATE (p)-[:SAW_DEED {t: $t, src: CASE WHEN p.name = $who THEN 'self' ELSE 'seen' END}]->(d)",
        id=did, who=e.who, thing=thing, words=sorted({w.lower() for w in words}), place=place or "", t=float(t),
        event=_pack(e), seen=sorted(seen))
    return did


def wonder(world: Any, who: str, deed: str, amount: float, goal: Dict[str, Any]) -> None:
    """这件事帮了 / 碍了 who，他不知道是谁做的：先挂着。"""
    world.run_query("MATCH (p:Person {name: $p}), (d:Deed {id: $d}) MERGE (p)-[w:WONDERS]->(d) "
                    "SET w.amount = $a, w.goal = $g, w.noticed = false, w.asked = []",
                    p=who, d=deed, a=float(amount), g=json.dumps(goal, ensure_ascii=False, default=str))


def puzzled(world: Any) -> List[str]:
    """心里有这种事的人。"""
    return [str(r["p"]) for r in world.run_query("MATCH (p:Person)-[:WONDERS]->(:Deed) RETURN DISTINCT p.name AS p") or []]


def stands(world: Any, e: "Event") -> bool:
    """它改的还没改回去。"""
    names = sorted({k[1] for k in e.changes if k[0] != "edge"})
    now = {str(r["n"]): r for r in world.run_query(
        "MATCH (i:Item) WHERE i.name IN $ns RETURN i.name AS n, properties(i) AS p, "
        "head([(i)-[:LOCATED_AT]->(l:Location) | l.name]) AS l, head([(h:Person)-[:HAS_ITEM]->(i) | h.name]) AS h", ns=names) or []}

    def value(k: Any) -> Any:
        r = now.get(k[1])
        if r is None:
            return None
        return {"node": "Item", "at": r.get("l"), "held": r.get("h")}.get(k[0]) if k[0] != "prop" else (r["p"] or {}).get(k[2])

    return any(value(k) != old for k, (old, _) in e.changes.items() if k[0] != "edge")


def notice(world: Any, who: str, loc: Optional[str]) -> None:
    """who 到了 loc，看见东西变了样 / 不见了：从这时起才会问是谁。"""
    if not loc:
        return
    rows = world.run_query(
        "MATCH (:Person {name: $p})-[w:WONDERS]->(d:Deed) WHERE NOT w.noticed AND "
        "(d.place = $l OR exists { (:Item {name: d.thing})-[:LOCATED_AT]->(:Location {name: $l}) }) "
        "RETURN d.id AS id, d.event AS e", p=who, l=loc) or []
    ids = [r["id"] for r in rows if stands(world, _unpack(r["e"]))]
    if ids:
        world.run_query("MATCH (:Person {name: $p})-[w:WONDERS]->(d:Deed) WHERE d.id IN $ids SET w.noticed = true", p=who, ids=ids)


def learn(world: Any, who: str, deed: str, *, src: str, t: float) -> bool:
    """who 知道了是谁做的。早知道的返回 False。"""
    return bool(world.run_query(
        "MATCH (p:Person {name: $p}), (d:Deed {id: $d}) WHERE NOT (p)-[:SAW_DEED]->(d) "
        "CREATE (p)-[:SAW_DEED {t: $t, src: $src}]->(d) RETURN 1 AS ok", p=who, d=deed, t=float(t), src=src))


def saw_with(world: Any, who: str, culprit: str, thing: str, *, t: float) -> None:
    """东西就在 culprit 手里，who 亲眼看见了：不用问也知道是谁拿的。"""
    for r in world.run_query("MATCH (:Person {name: $p})-[:WONDERS]->(d:Deed {who: $c}) WHERE $i IN d.words RETURN d.id AS id",
                             p=who, c=culprit, i=thing.lower()) or []:
        learn(world, who, r["id"], src="seen", t=t)


def knows(world: Any, who: str, culprit: str, thing: str) -> bool:
    return bool(world.run_query("MATCH (:Person {name: $p})-[:SAW_DEED]->(d:Deed {who: $c}) WHERE $i IN d.words RETURN 1 AS ok LIMIT 1",
                                p=who, c=culprit, i=thing.lower()))


def told(world: Any, who: str) -> List[Dict[str, Any]]:
    """挂着的里头，已经知道是谁做的那几件：取下来，好入账。[{by, thing, event, amount, goal}]"""
    rows = world.run_query(
        "MATCH (p:Person {name: $p})-[w:WONDERS]->(d:Deed) WHERE (p)-[:SAW_DEED]->(d) "
        "WITH w, d, w.amount AS amount, w.goal AS goal DELETE w "
        "RETURN d.who AS by, d.thing AS thing, d.event AS event, amount, goal, d.t AS t ORDER BY t", p=who) or []
    return [{**r, "event": _unpack(r["event"]), "goal": json.loads(r["goal"])} for r in rows]


# ---------- 说起来 ----------

def _msg(r: Dict[str, Any]) -> Msg:
    from conflicts import took
    from helping import how

    e, thing = _unpack(r["event"]), r["thing"]
    gone = took(e, thing)
    held, at = e.changes.get(("held", thing), (None, None))[1], e.changes.get(("at", thing), (None, None))[1]
    did = ("how" if not gone else "took" if held == e.who else "gave" if held else "put" if at else "used")
    return {"about": thing, "label": "Deed", "deed": r["id"], "who": e.who, "did": did, "t": float(r["t"]),
            "how": how(e, thing) if not gone else "", "to_whom": held or "", "loc": at or "", "place": r.get("place") or ""}


_ROW = "d.id AS id, d.thing AS thing, d.event AS event, d.place AS place, d.t AS t"


def known(world: Any, by: str, *, words: Optional[Iterable[str]] = None, besides: str = "", limit: int = 1) -> List[Msg]:
    """by 知道是谁做的那些事，新的在前。words：说的是这几样东西 / 这几类的；besides：这个人已经知道的不算。"""
    rows = world.run_query(
        "MATCH (:Person {name: $by})-[s:SAW_DEED]->(d:Deed) WHERE ($ws IS NULL OR any(w IN d.words WHERE w IN $ws)) "
        f"AND NOT exists {{ (:Person {{name: $to}})-[:SAW_DEED]->(d) }} RETURN {_ROW}, s.src AS src ORDER BY t DESC LIMIT $n",
        by=by, to=besides, ws=None if words is None else [w.lower() for w in words], n=int(limit)) or []
    return [{**_msg(r), "src": r["src"] if str(r["src"]).startswith("told:") else ""} for r in rows]


def question(world: Any, by: str, to: str) -> List[Msg]:
    """by 发现了变化、不知道是谁：问 to 一声（一次见面问一件，同一个人不问两遍），连同 to 的回答。只读。"""
    rows = world.run_query(
        f"MATCH (:Person {{name: $p}})-[w:WONDERS]->(d:Deed) WHERE w.noticed AND NOT $to IN w.asked RETURN {_ROW} "
        "ORDER BY abs(w.amount) DESC, t DESC", p=by, to=to) or []
    row = next((r for r in rows if stands(world, _unpack(r["event"]))), None)
    if row is None:
        return []
    ask = {**_msg(row), "act": "who", "by": by, "to": to}
    ask.pop("who")  # 问的人不知道
    ask.pop("t")
    ask.pop("label")
    hit = [m for m in known(world, to, words=[row["thing"]], besides=by, limit=20) if m["deed"] == row["id"]]
    return [ask] + [{**m, "act": "tell", "by": to, "to": by} for m in hit] + (
        [] if hit else [{"act": "dunno", "by": to, "to": by, "about": row["thing"]}])


def asked(world: Any, who: str, deed: str, to: str) -> None:
    world.run_query("MATCH (:Person {name: $p})-[w:WONDERS]->(:Deed {id: $d}) WHERE NOT $to IN w.asked SET w.asked = w.asked + $to",
                    p=who, d=deed, to=to)


def line(m: Msg, ago: str = "") -> str:
    """一句话：谁做了什么。by 自己做的说 I，听的人做的说 You。"""
    who = "I" if m["who"] == m.get("by") else "You" if m["who"] == m.get("to") else m["who"]
    x = m["about"]
    text = {"took": f"{who} took {x}", "gave": f"{who} gave {x} to {'you' if m['to_whom'] == m.get('to') else m['to_whom']}",
            "put": f"{who} put {x} at {m['loc']}", "used": f"{who} used {x} up",
            "how": f"{who} did it: {m['how']}"}[m["did"]]
    src = str(m.get("src") or "").removeprefix("told:")
    return text + (f", {ago}" if ago else "") + "." + (f" {src} told me." if src else "")


def ask_line(m: Msg) -> str:
    if m["did"] in ("took", "used", "gave"):
        return f"{m['about']} is gone from {m['place']}. Do you know who took it?" if m.get("place") else \
            f"{m['about']} is gone. Do you know who took it?"
    return f"{m['how'] or m['about'] + ' has been moved'}. Do you know who did it?"
