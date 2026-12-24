"""
局部子图 — 一个人此刻「够得着」的世界：能提到、能开口要的东西都从这里来。

从已知的种子出发（说话人、听话人、所在地点、挂着的任务、对方话里点到的名字），
沿几条有含义的路线各走有限几步，不做通用的 -[*1..n]- 扩展（派系、城镇这类枢纽节点会把整张图拉回来）：

  持有  自己 / 对方 / 在场的人 -[:HAS_ITEM]-> 物品
  空间  所在地点 -[:ADJACENT_TO*0..2]- 地点 <-[:LOCATED_AT]- 物品（belief 模式只看眼前这一处）
  认知  自己 -[:KNOWS]-> 物品（以为它在哪就算在哪，可能已过时）
  任务  自己 -[:GIVES_QUEST|ACCEPTED_QUEST]-> 任务 -[:INVOLVES]-> 物品
  社会  自己 -[:REGARD]-> 盟友（档案里好恶够高的）-[:HAS_ITEM]-> 物品

每条路线有上限、按距离打分。两个集合：
  options()  小、排好序：写进 prompt，favor.item 只能从这里挑
  allows()   大：校验台词里索要的东西（对方话里点名的物品、任何人和地点也算数）

开销只随种子附近的密度增长，与世界总大小无关；同一段对话里的重复调用走短时缓存。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

SPATIAL_HOPS = 2
PER_ROUTE_LIMIT = 24
OPTIONS_LIMIT = 16
CACHE_SECONDS = 3.0

# 路线 → 距离分（越小越近）
_ROUTE_SCORE = {"held": 0.0, "here": 0.5, "quest": 1.0, "saw": 1.5, "near": 2.0, "known": 2.5, "mentioned": 3.0}


def norm(text: Any) -> str:
    """名字 / 种类比对用的键：只留字母，去掉复数 s。"""
    t = re.sub(r"[^a-z]", "", str(text or "").lower())
    return t[:-1] if len(t) > 3 and t.endswith("s") else t


@dataclass
class Thing:
    label: str  # 写进 prompt 的叫法：archetype / item_kind / 名字
    score: float
    portable: bool = True
    keys: Set[str] = field(default_factory=set)


@dataclass
class Subgraph:
    things: Dict[str, Thing] = field(default_factory=dict)  # 物品名 → Thing
    names: Set[str] = field(default_factory=set)  # 人 / 地点的规范化名字

    def add(self, row: Dict[str, Any], route: str) -> None:
        name = row.get("name")
        if not name:
            return
        score = _ROUTE_SCORE.get(route, 3.0) + float(row.get("d") or 0)
        label = row.get("archetype") or row.get("kind") or name
        cur = self.things.get(name)
        if cur is None or score < cur.score:
            keys = {norm(v) for v in (name, row.get("archetype"), row.get("kind")) if v}
            self.things[name] = Thing(str(label), score, bool(row.get("portable", True)), keys)
        # 采集点（水龙头、浆果丛）够得着，它采出来的东西也就够得着：「从水龙头打水」不算凭空要水
        got = _yields().get(str(row.get("kind") or "").lower()) if not row.get("portable", True) else None
        if got:
            key = f"{name}>{got}"
            cur = self.things.get(key)
            if cur is None or score < cur.score:
                self.things[key] = Thing(got, score, True, {norm(got)})

    def options(self, limit: int = OPTIONS_LIMIT) -> List[str]:
        """可开口要的东西（可携带物品的叫法），近的在前，去重。"""
        out: List[str] = []
        for t in sorted(self.things.values(), key=lambda t: (t.score, t.label)):
            if t.portable and t.label not in out:
                out.append(t.label)
            if len(out) >= limit:
                break
        return out

    def option_for(self, key: str) -> Optional[str]:
        """叫法对上的东西（返回它在世界里的种类）。整词对不上时按词的各段再试一次：
        「canned_food」对上种类 canned（段要够长，免得 of 之类误中）。"""
        k = norm(key)
        things = sorted(self.things.values(), key=lambda t: t.score)
        for t in things:
            if t.portable and k in t.keys:
                return t.label
        parts = [norm(p) for p in re.split(r"[^A-Za-z]+", str(key or ""))]
        parts = [p for p in parts if len(p) >= 4 and p != k]
        for p in parts:
            for t in things:
                if t.portable and p in t.keys:
                    return t.label
        return None

    def allows(self, key: str) -> bool:
        k = norm(key)
        if not k:
            return False
        if k in self.names or any(k in t.keys for t in self.things.values()):
            return True
        # 「water」对上 dirty_water：词是某个叫法的末尾（够长才算，免得 ny 之类误中）
        return len(k) >= 4 and any(tk.endswith(k) for t in self.things.values() for tk in t.keys)


_yield_cache: Dict[int, Dict[str, str]] = {}


def _yields() -> Dict[str, str]:
    """采集点种类 → 采出来的种类；按当前内容包记一份（换了内容包重新算）。"""
    try:
        from content import get_content
        from rpg_content import gather_yields

        key = id(get_content())
        if key not in _yield_cache:
            _yield_cache.clear()
            _yield_cache[key] = gather_yields()
        return _yield_cache[key]
    except Exception:  # noqa: BLE001
        return {}


_cache: Dict[Tuple, Tuple[float, Subgraph]] = {}


def local_subgraph(world, me: str, other: str = "", location: str = "", text: str = "") -> Subgraph:
    if world is None or not me:
        return Subgraph()
    key = (id(world), me, other or "", location or "", (text or "")[:200])
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    sg = _build(world, me, other, location, text)
    if len(_cache) > 256:
        _cache.clear()
    _cache[key] = (now, sg)
    return sg


def _rows(world, query: str, **params) -> List[Dict[str, Any]]:
    try:
        return world.run_query(query, **params) or []
    except Exception:  # noqa: BLE001
        return []


_ITEM_RET = """
    RETURN DISTINCT i.name AS name, nullif(i.archetype, '') AS archetype, nullif(i.item_kind, '') AS kind,
           coalesce(i.portable, true) AS portable{extra}
    LIMIT $lim
"""


def _ret(extra: str = "") -> str:
    return _ITEM_RET.format(extra=extra)


def _build(world, me: str, other: str, location: str, text: str) -> Subgraph:
    from knowledge import knowledge_mode

    sg = Subgraph()
    lim = PER_ROUTE_LIMIT
    if not location:
        rows = _rows(world, "MATCH (:Person {name: $me})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1", me=me)
        location = rows[0]["l"] if rows else ""
    people = [p for p in (me, other) if p]
    if location:
        people += [r["n"] for r in _rows(
            world, "MATCH (p:Person)-[:LOCATED_AT]->(:Location {name: $loc}) WHERE coalesce(p.invisible, false) = false "
                   "RETURN p.name AS n LIMIT $lim",
            loc=location, lim=lim,
        ) if r.get("n")]
    sg.names |= {norm(p) for p in people}

    for r in _rows(world, "UNWIND $people AS n MATCH (:Person {name: n})-[:HAS_ITEM]->(i:Item)" + _ret(),
                   people=people, lim=lim):
        sg.add(r, "held")

    omniscient = knowledge_mode() == "omniscient"
    if location:
        hops = SPATIAL_HOPS if omniscient else 0
        rows = _rows(
            world,
            f"""
            MATCH path = (:Location {{name: $loc}})-[:ADJACENT_TO*0..{hops}]-(m:Location)
            WITH m, min(length(path)) AS d
            OPTIONAL MATCH (i:Item)-[:LOCATED_AT]->(m)
            WITH m, d, i
            """ + _ret(", d, m.name AS place"),
            loc=location, lim=lim * 2,
        )
        for r in rows:
            if r.get("place"):
                sg.names.add(norm(r["place"]))
            sg.add(r, "here" if not r.get("d") else "near")

    for r in _rows(world, "MATCH (:Person {name: $me})-[:KNOWS]->(i:Item)" + _ret(), me=me, lim=lim):
        sg.add(r, "saw")
    for r in _rows(world, "MATCH (:Person {name: $me})-[:GIVES_QUEST|ACCEPTED_QUEST]->(:Quest)-[:INVOLVES]->(i:Item)"
                   + _ret(), me=me, lim=lim):
        sg.add(r, "quest")
    for r in _rows(world, "MATCH (:Person {name: $me})-[r:REGARD]->(:Person)-[:HAS_ITEM]->(i:Item) "
                   "WHERE r.h__history__with IS NOT NULL OR coalesce(r.label, '') <> ''" + _ret(),
                   me=me, lim=lim):
        sg.add(r, "known")

    # 她挂在委托板上求的：哪怕没见过哪里有，也能开口要
    for r in _rows(world, "MATCH (c:Contract {kind: 'deliver', status: 'open', from: $me}) WHERE c.to <> $me "
                   "RETURN DISTINCT c.item AS k LIMIT $lim", me=me, lim=lim):
        if r.get("k"):
            sg.add({"name": r["k"], "archetype": r["k"], "kind": r["k"], "portable": True}, "quest")

    # 对方话里点名的东西：按词点查（走名字索引），不扫全表
    words = _candidate_words(text)
    if words:
        for r in _rows(
            world,
            """
            UNWIND $words AS w
            MATCH (i:Item) WHERE toLower(i.name) = w OR toLower(i.archetype) = w OR toLower(i.item_kind) = w
            """ + _ret(),
            words=words, lim=lim,
        ):
            sg.add(r, "mentioned")
    return sg


def _candidate_words(text: str) -> List[str]:
    """1–2 词的小写片段（含下划线连写），用于点查名字。"""
    toks = re.findall(r"[a-z][a-z_\-]*", str(text or "").lower())
    out: List[str] = []
    for i, t in enumerate(toks):
        out.append(t)
        if t.endswith("s") and len(t) > 3:
            out.append(t[:-1])
        if i + 1 < len(toks):
            out.append(f"{t}_{toks[i + 1]}")
            out.append(f"{t}{toks[i + 1]}")
    return sorted(set(out))[:64]


def exists_named(world, key: str) -> bool:
    """人或地点：点查是否存在（「把 Kofi 带来」「去 Greenhouse」不算索要物品）。"""
    if world is None or not key:
        return False
    rows = _rows(
        world,
        "MATCH (n) WHERE (n:Person OR n:Location) AND toLower(n.name) = $k RETURN n.name AS n LIMIT 1",
        k=str(key).lower(),
    )
    return bool(rows)
