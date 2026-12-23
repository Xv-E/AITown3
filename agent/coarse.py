"""
粗规划：按印象定"大概去哪"，走到了再按亲眼看到的东西精确规划。

她听说瞭望塔有鱼竿，却没见过是哪一根：规划时先在那里摆一件假想的鱼竿（guesses），规划器照常排整件事，
把握低的地方当作更远（snap.doubt，planner/hierarchy.py 的 travel_table）。计划一碰到假想的东西就截断（cut）：
只做到走到那里，engine 以 goal_planner.LOOK 结尾。到了看一圈，有就换成真的那件接着精排；没有，那条印象就作废
（leads.looked_for），下次规划自然换下一处。假想的东西只在这一次规划里存在，从不写进世界，也从不照着动手。

记得的东西太多时（narrow），规划只拿跟目标有关的几类、每类离她最近的几件：规划的量跟着目标走，不跟着世界走。
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import replace
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import leads

DOUBT_HOPS = 8.0  # 扑空一次大约多走这么多跳：没把握的地方按 (1 - 把握) × 它 当作更远
GUESS_CONF = {"told": 1.0, "fact": 0.5, "tag": 0.5}  # 印象本身的强弱再乘上它：别人明说的 / 只是一起提到、标签写着的
PLACES_PER_KIND = 3  # 每类最多摆这么多处
BIG = 400  # 记得的东西超过这么多才筛
PER_KIND = 12  # 筛的时候每类留最近的几件
WIDE = 1500  # 筛完排不出来：不分类别，留最近的这么多件再试一次


def needed(conditions: Iterable[Dict[str, Any]]) -> Set[str]:
    """弄到目标要的那几类东西，一路要用到的所有类别（鱼 → 鱼塘、鱼竿 → 木头……）。说不出要哪类就是空的。"""
    graph = leads.needs(leads._content())  # noqa: SLF001
    out: Set[str] = set()
    todo = deque(leads.wanted(conditions))
    while todo:
        k = todo.popleft()
        if k not in out:
            out.add(k)
            todo.extend(graph.get(k, ()))
    return out


# ---------- 假想的东西 ----------

def _props(kind: str) -> Optional[Dict[str, Any]]:
    """这类东西的一件样品有哪些属性（内容包里的原型）。"""
    from content import apply_archetype

    content = leads._content()  # noqa: SLF001
    name = kind if content.archetype(kind) else next(
        (a for a, spec in sorted(content.archetypes.items()) if str(spec.get("item_kind") or a).lower() == kind), None)
    if not name:
        return None
    spec = apply_archetype({"archetype": name}, content)
    out = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, dict) or
               isinstance(v, list) and any(isinstance(x, (dict, list)) for x in v) else v)
           for k, v in spec.items() if k not in ("script", "blueprint", "footprint")}
    out.update((spec.get("script") or {}).get("initial_state") or {})
    return out


def guesses(world: Any, me: str, snap: Any, conditions: Iterable[Dict[str, Any]]) -> Tuple[Any, Dict[str, Tuple[str, str]]]:
    """在她觉得有、却没见过的地方摆上假想的东西。返回 (加了它们的快照, {假想的名字: (哪类, 地点)})；没有就是 (snap, {})。"""
    kinds = needed(conditions)
    if not kinds:
        return snap, {}
    here = snap.location.get(me)
    names = leads._names(leads._content())  # noqa: SLF001
    there = set()
    for n, (label, p) in snap.objects.items():
        if label == "Item" and n in snap.location:
            w = str((p or {}).get("archetype") or (p or {}).get("item_kind") or "").lower()
            there.add((names.get(w, w), snap.location[n]))
    best: Dict[Tuple[str, str], float] = {}
    for r in leads.impressions(world, me, kinds):
        place, kind = r["n"], r["kind"]
        conf = float(r.get("s") or 0) * float(r.get("c") or 0) * GUESS_CONF.get(r["rel"], 0.0)
        if (conf <= 0 or place == here or (kind, place) in there or place not in snap.objects
                or (r["rel"] != "told" and r.get("looked"))):
            continue  # 已经看过的地方：标签、传闻里提到的不如亲眼看到的
        best[kind, place] = max(best.get((kind, place), 0.0), conf)
    out, made, count = None, {}, {}
    for (kind, place), conf in sorted(best.items(), key=lambda x: (-x[1], x[0])):
        props = _props(kind) if count.get(kind, 0) < PLACES_PER_KIND else None
        if props is None:
            continue
        count[kind] = count.get(kind, 0) + 1
        if out is None:
            out = replace(snap, objects=dict(snap.objects), location=dict(snap.location), doubt=dict(snap.doubt))
        name = f"guess__{kind}__{place}"
        out.objects[name] = ("Item", props)
        out.location[name] = place
        more = round((1.0 - min(conf, 1.0)) * DOUBT_HOPS)
        out.doubt[place] = min(out.doubt.get(place, more), more)
        made[name] = (kind, place)
    return (out, made) if made else (snap, {})


def cut(plan: List[Tuple[str, List[str]]], made: Dict[str, Tuple[str, str]]) -> Optional[List[Tuple[str, List[str]]]]:
    """计划做到第一次要动假想的东西为止，也就是走到那里。没碰到假想的：原样。截不成（不是走过去的）：None。"""
    archetypes = leads._content().archetypes  # noqa: SLF001
    for i, (_, args) in enumerate(plan):
        hit = next((made[a] for a in args if a in made), None)
        if hit is None:  # 计划里也会写成"随便一件"（kind:fish）：在那个地方，那一类只有假想的
            refs = {str(a)[5:].lower() for a in args if str(a).lower().startswith("kind:")}
            hit = next(((k, p) for k, p in made.values() if p in args and any(
                leads.canon(x) == k or x == str((archetypes.get(k) or {}).get("item_kind") or "").lower() for x in refs)),
                None)
        if hit is not None:
            from registry import act

            head = list(plan[:i])
            return head if head and head[-1][0] == act("travel") and head[-1][1][-1] == hit[1] else None
    return list(plan)


def told(outline: Iterable[str], made: Dict[str, Tuple[str, str]]) -> List[str]:
    """后面大致要做的几步：假想的东西说成那一类。"""
    out = []
    for line in outline:
        for name, (kind, _) in made.items():
            line = line.replace(name, leads.said(kind))
        out.append(line)
    return out


# ---------- 记得的东西太多时 ----------

def narrow(world: Any, me: str, know: Any, conditions: List[Dict[str, Any]], *, wide: bool = False) -> Any:
    """只留跟这个目标有关的信念（knowledge.Knowledge）；用不着筛就原样返回。
    wide：不分类别，留最近的 WIDE 件。"""
    if know.omniscient or len(know.items) <= BIG:
        return know
    kinds = needed(conditions)
    if not kinds and not wide:
        return narrow(world, me, know, conditions, wide=True)
    from knowledge import current_location

    content = leads._content()  # noqa: SLF001
    names = leads._names(content)  # noqa: SLF001
    kinds |= {str((content.archetypes.get(k) or {}).get("item_kind") or k).lower() for k in kinds}
    here = current_location(world, me)
    adj: Dict[str, List[str]] = {}
    for r in world.run_query(
            "MATCH (:Person {name: $me})-[:KNOWS]->(a:Location)-[:ADJACENT_TO]->(b:Location) "
            "RETURN a.name AS a, b.name AS b", me=me) or []:
        adj.setdefault(r["a"], []).append(r["b"])
    dist, todo = {here: 0}, deque([here])
    while todo:
        x = todo.popleft()
        for y in adj.get(x, ()):
            if y not in dist:
                dist[y] = dist[x] + 1
                todo.append(y)
    said = {str(v) for c in conditions for v in c.values() if isinstance(v, str)}
    keep = {i for i in know.items if i in said or i in know.doors}
    left: Dict[str, int] = {}
    for i in sorted(know.items, key=lambda i: (dist.get(know.items[i][0] or here, 10 ** 6), i)):
        k = know.kinds.get(i, "")
        k = "" if wide else names.get(k, k)
        if (wide or k in kinds or know.kinds.get(i, "") in kinds) and left.get(k, 0) < (WIDE if wide else PER_KIND):
            left[k] = left.get(k, 0) + 1
            keep.add(i)
    return replace(know, items={i: b for i, b in know.items.items() if i in keep})
