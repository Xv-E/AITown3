"""
圈子：不是谁宣布的，是从知识的传播里看出来的（模型和取这些数的理由见 scripts/circles_lab.py）。闲聊找谁看熟不熟（small_talk.py），圈子本身只给调试界面看。

根据：我凭什么以为你也知道这件事——我告诉过你，或者你告诉过我。记在我自己的那条 KNOWS 上，不另加关系：
  (我)-[:KNOWS {shared_with: ["Bo", ...], shared_t: [120.0, ...]}]->(事实 | 东西 | 地方 | 配方 | 做法)
只记说话的两个人之间发生过的；你其实早从别处知道了，我没有根据，就不算（不读心）。

熟不熟（closeness）：我有根据以为你也知道的事加起来，越少人知道越重（我以为人人都知道的是 0）、越久越轻；
再除以我跟所有人的平均，得到"几倍"。双方都到 LINK 倍才算连上。
圈子：至少三人两两连上，共用两个人的三人组并成一个（可以重叠）；还得有 OWN 件自己的事：
圈里多数人都有根据以为其他人过半知道，圈外知道的人不到一半，近来还提过。
"""

from __future__ import annotations

from itertools import combinations
from typing import Any, Dict, Iterable, List, Set, Tuple

from routine import DAY_LENGTH_SECONDS

LABELS = ("Fact", "Item", "Location", "Recipe", "Method")
LINK = 2.0
OWN = 4                             # 随便凑的人碰巧也有 2 件的占两三成，4 件的一两成；再高，真圈子也站不稳
ALMOST = 2                          # 够熟、也有这么多件自己的事，才值得说"还不算"
MOST, SETTLED = 0.5, 0.6            # 以为其他人过半知道；圈里六成人都这样以为
HALF = 1.5 * DAY_LENGTH_SECONDS     # 共同知识的分量多久减半
RECENT = 3.0 * DAY_LENGTH_SECONDS   # 这么久没提的，不算圈子眼下的事
PAIRS = 12                          # 给界面看最熟的几对


def shared(world: Any, a: str, b: str, name: str, label: str, *, t: float) -> None:
    """a 和 b 刚说起 name：两人从此都有根据以为对方知道。谁自己不知道（没有 KNOWS），就不记谁的。"""
    if world is None or not a or not b or a == b or label not in LABELS:
        return
    world.run_query(
        f"""
        UNWIND [[$a, $b], [$b, $a]] AS pair
        MATCH (:Person {{name: pair[0]}})-[k:KNOWS]->(:{label} {{name: $x}})
        WITH k, pair[1] AS other, coalesce(k.shared_with, []) AS who, coalesce(k.shared_t, []) AS at
        WITH k, other, who, at, [i IN range(0, size(who) - 1) WHERE who[i] <> other] AS keep
        SET k.shared_with = [i IN keep | who[i]] + [other], k.shared_t = [i IN keep | at[i]] + [$t]
        """, a=a, b=b, x=name, t=float(t))


def cliques(linked: Set[Tuple[str, str]], people: List[str]) -> List[List[str]]:
    """两两相连的三人组，共用两个人的并起来。linked 里的一对按名字排好序。"""
    merged: List[Tuple[Set[str], Set[Tuple[str, str]]]] = []
    for trio in combinations(sorted(people), 3):
        pairs = set(combinations(trio, 2))
        if not pairs <= linked:
            continue
        who = set(trio)
        for m in [m for m in merged if m[1] & pairs]:
            merged.remove(m)
            who, pairs = who | m[0], pairs | m[1]
        merged.append((who, pairs))
    return sorted((sorted(w) for w, _ in merged), key=lambda w: (-len(w), w))


def _weigh(things: Iterable[Dict[str, float]], n: int, now: float) -> Dict[str, float]:
    """我的每件事 {我以为知道的人: 什么时候说起的} → {他: 共同知识有多重}。"""
    out: Dict[str, float] = {}
    for others in things:
        rare = 1 - len(others) / max(n - 1, 1)
        for o, t in others.items():
            out[o] = out.get(o, 0.0) + rare * 0.5 ** (max(now - t, 0.0) / HALF)
    return out


def _times(raw: Dict[str, float], n: int) -> Dict[str, float]:
    total = sum(raw.values())
    return {o: v * (n - 1) / total for o, v in raw.items()} if total > 0 else {}


def closeness(world: Any, me: str, now: float) -> Dict[str, float]:
    """我觉得跟每个人比一般人熟几倍（没说起过什么的不在里面）。"""
    people = {r["n"] for r in world.run_query("MATCH (p:Person) WHERE coalesce(p.dead, false) = false RETURN p.name AS n") or []}
    rows = world.run_query("MATCH (:Person {name: $me})-[k:KNOWS]->() WHERE size(coalesce(k.shared_with, [])) > 0 "
                           "RETURN k.shared_with AS who, k.shared_t AS at", me=me) or []
    return _times(_weigh(({o: t for o, t in zip(r["who"], r["at"]) if o in people} for r in rows), len(people), now), len(people))


def work_out(people: List[str], grounds: Dict[Tuple[str, str], Dict[str, float]],
             knowers: Dict[str, Set[str]], now: float) -> Dict[str, Any]:
    """grounds：{(我, 事): {他: 什么时候}}；knowers：{事: 真知道的人}（只用来看圈外知不知道）。"""
    n, alive = len(people), set(people)
    mine: Dict[str, List[Dict[str, float]]] = {}
    for (me, _), others in grounds.items():
        mine.setdefault(me, []).append({o: t for o, t in others.items() if o in alive})
    times = {(me, o): v for me, things in mine.items() for o, v in _times(_weigh(things, n, now), n).items()}
    mutual = {(a, b): min(times.get((a, b), 0.0), times.get((b, a), 0.0)) for a, b in combinations(sorted(people), 2)}
    linked = {p for p, v in mutual.items() if v >= LINK}

    circles, almost = [], []
    for who in cliques(linked, people):
        out, ours = alive - set(who), []
        for x in sorted({x for _, x in grounds}):
            sure = sum(sum(now - t <= RECENT for o, t in grounds.get((p, x), {}).items() if o in who and o != p)
                       >= MOST * (len(who) - 1) for p in who)
            outside = len(knowers.get(x, set()) & out)
            if sure >= SETTLED * len(who) and out and outside < 0.5 * len(out):
                ours.append({"name": x, "outside": outside})
        if len(ours) >= ALMOST:
            (circles if len(ours) >= OWN else almost).append({"members": who, "ours": ours})
    pairs = [{"a": a, "b": b, "ab": round(times.get((a, b), 0.0), 1), "ba": round(times.get((b, a), 0.0), 1),
              "linked": (a, b) in linked} for (a, b), v in sorted(mutual.items(), key=lambda x: (-x[1], x[0])) if v > 0]
    return {"circles": circles, "almost": almost, "pairs": pairs[:PAIRS]}


def view(world: Any, now: float) -> Dict[str, Any]:
    """眼下的圈子，给调试界面（GET /api/circles）。只读。"""
    people = [r["n"] for r in world.run_query(
        "MATCH (p:Person) WHERE coalesce(p.dead, false) = false RETURN p.name AS n ORDER BY n") or []]
    rows = world.run_query(
        "MATCH (p:Person)-[k:KNOWS]->(x) WHERE size(coalesce(k.shared_with, [])) > 0 AND coalesce(p.dead, false) = false "
        "RETURN p.name AS p, x.name AS x, labels(x)[0] AS label, coalesce(x.text, x.description, '') AS text, "
        "k.shared_with AS who, k.shared_t AS at") or []
    grounds = {(r["p"], r["x"]): dict(zip(r["who"], r["at"])) for r in rows}
    things = {r["x"]: {"label": r["label"], "text": r["text"]} for r in rows}
    knowers = {r["x"]: set(r["who"]) for r in world.run_query(
        "MATCH (p:Person)-[:KNOWS]->(x) WHERE x.name IN $xs RETURN x.name AS x, collect(DISTINCT p.name) AS who",
        xs=sorted(things)) or []}
    out = work_out(people, grounds, knowers, now)
    for c in out["circles"] + out["almost"]:
        for o in c["ours"]:
            o.update(things[o["name"]])
    return {**out, "people": len(people), "shared": len(things), "link": LINK, "own": OWN}
