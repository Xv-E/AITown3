"""一模一样、可以互换的东西：给大模型看的时候按种类说，不一件件点名。

图里每件东西还是各自一个节点（谁拿着、谁的、在不在卖、偷没偷，规则都按一件件算），
但 Produce1..Produce5 对要做饭的人来说没有分别：提示词里列五个名字，大模型就会挑一个
（"我要 Produce3"），那件在别人手上就卡住，去求人、挂委托——明明储藏柜里就有。

能互换（interchangeable）：能拿走的（portable）、有种类和原型、而且没被谁点名要
（门只认 BrassKey 这种：别的物品的 accepts_from / key_item 里写着它的名字）。
跟规划器的 count_items 一个意思（planner/compiler.py _collapse_counts），只是看图、不看 PDDL。
提示词里写成 kind:<种类>（Collect item / Use item 的目标就能这么写，规划器去找最近的一件）。

成叠的东西（钞票，agent/stacks.py）一个节点就是好几件：interchangeable 给的表带着 counts（名字 -> 几件），
fold / entity_refs 按它数——"12 cash"、"Saw Lin holding 12 cash"，不是"1 cash"。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

KIND_PREFIX = "kind:"


def kind_ref(kind: str) -> str:
    return f"{KIND_PREFIX}{kind}"


def _names_in(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return [raw]
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if x]
    return [str(raw)]


class Alike(dict):
    """{物品名: 种类}，外加 counts：成叠的那几个节点各算几件（没列的 = 1 件）。"""

    def __init__(self, *args: Any, counts: Optional[Dict[str, int]] = None, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.counts: Dict[str, int] = dict(counts or {})


def units_of(alike: Dict[str, str], name: str) -> int:
    """这个名字算几件：成叠的按 count，别的 1 件。"""
    return int(getattr(alike, "counts", {}).get(name, 1))


def interchangeable(world: Any) -> Dict[str, str]:
    """{物品名: 种类}：可以按种类说、拿哪件都行的那些。查不到就是空的（照旧一件件点名）。
    返回的是 Alike：成叠的（钞票）还带着 counts。"""
    if world is None:
        return Alike()
    try:
        rows = world.run_query(
            """
            MATCH (i:Item)
            RETURN i.name AS name, toLower(coalesce(i.item_kind, '')) AS kind,
                   coalesce(i.archetype, '') AS archetype, coalesce(i.portable, true) AS portable,
                   i.accepts_from AS accepts, i.key_item AS key, i.count AS count
            """
        ) or []
    except Exception:  # noqa: BLE001
        return Alike()
    named = set()
    for r in rows:
        named.update(n for n in _names_in(r.get("accepts")) if not n.startswith(KIND_PREFIX))
        named.update(_names_in(r.get("key")))
    out = Alike()
    for r in rows:
        name, kind = str(r.get("name") or ""), str(r.get("kind") or "")
        if name and kind and r.get("archetype") and r.get("portable") is not False and name not in named:
            out[name] = kind
            if r.get("count") is not None:
                try:
                    out.counts[name] = max(0, int(r["count"]))
                except (TypeError, ValueError):
                    pass
    return out


def fold(names: Iterable[str], alike: Dict[str, str], *, tags: Optional[Dict[str, str]] = None) -> List[str]:
    """一串物品名列成清单：能互换的按（种类, 标注）合成一项 "2 produce"，别的照旧点名，次序按第一次出现。
    tags：每件的标注（"Bo's"、"for sale"……），标注不同的不合在一起。"""
    tags = tags or {}
    out: List[Any] = []
    groups: Dict[Tuple[str, str], List[int]] = {}
    for name in names:
        if not name:
            continue
        kind = alike.get(name)
        if not kind:
            out.append(str(name))
            continue
        key = (kind, tags.get(name, ""))
        if key in groups:
            groups[key][0] += units_of(alike, name)
        else:
            groups[key] = [units_of(alike, name)]
            out.append(key)
    lines: List[str] = []
    for x in out:
        if isinstance(x, tuple):
            n = groups[x][0]
            lines.append(f"{n} {x[0]}" + (f" ({x[1]})" if x[1] else ""))
        else:
            lines.append(x)
    return lines


def entity_refs(names: Sequence[str], alike: Dict[str, str]) -> List[str]:
    """给决策提示词的「能当目标的物品」：能互换的写成 kind:<种类> (×几件)，别的照旧点名。"""
    counts: Dict[str, int] = {}
    order: List[str] = []
    for name in names:
        kind = alike.get(name)
        if not kind:
            order.append(name)
        elif kind not in counts:
            counts[kind] = units_of(alike, name)
            order.append(kind_ref(kind))
        else:
            counts[kind] += units_of(alike, name)
    return [f"{x} (x{counts[x[len(KIND_PREFIX):]]})" if x.startswith(KIND_PREFIX) else x for x in order]


TARGET_NOTE = (
    'For "Collect item" and "Use item", target_entity may be kind:<kind> (e.g. kind:produce): any one of '
    "that kind will do and the planner gets the nearest (from a container, a shop, picking, making). "
    "Prefer kind:<kind>; name one particular item only when it has to be that very one."
)
