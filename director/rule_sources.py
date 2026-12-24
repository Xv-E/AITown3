"""
要学的规则（Fact.rules，agent/rules_known.py）学不学得到：规则藏起来以后，没人知道、也没处写的谜题就解不开了。

problems(蓝图) 从每个玩法起点往外走，查三样：
  - 指的规则世界里真有（works_on 有对应的 effects_on × accepts_from，causes 有这个机关动作）；
  - 至少有一处学得到：有人知道那件事，或者有东西写着，或者看一眼就明白（plain）；
  - 学的地方不全在它自己那扇门后面：不靠这条规则也走得到其中一处。
只查规则和路，不管东西弄不弄得到（那是 solvability 的事）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple

from .blueprint import EventBlueprint


def _plain(word: Any) -> str:
    return "".join(ch for ch in str(word or "").lower().removeprefix("kind:") if ch.isalnum())


def _key(rule: Dict[str, Any]) -> Tuple[str, str, str]:
    if rule.get("op") == "works_on":
        return "works_on", _plain(rule.get("tool")), str(rule.get("target") or "")
    item, _, act = str(rule.get("do") or "").partition(".")
    return str(rule.get("op") or ""), item, act


def _opens(ops: Any) -> List[str]:
    return [str(o.get("entity")) for o in ops or [] if isinstance(o, dict) and o.get("op") == "set_prop"
            and o.get("prop") == "locked" and o.get("value") is False]


def _rules(bp: EventBlueprint) -> Dict[Tuple[str, str, str], List[str]]:
    """世界里真有的规则：{规则: 它打开的门}。"""
    from content import get_content

    archetypes = get_content().archetypes or {}
    items = {i.name: i for i in bp.items}
    takers = {**{p.name: p for p in bp.persons}, **items}
    out: Dict[Tuple[str, str, str], List[str]] = {}

    def add(names: Set[str], effects: Any) -> None:
        for e in effects or []:
            want = str((e or {}).get("target") or "")
            for name, t in takers.items():
                kind = _plain(getattr(t, "item_kind", "") or (archetypes.get(getattr(t, "archetype", "") or "") or {}).get("item_kind"))
                if want != name and not (want.lower().startswith("kind:") and _plain(want) == kind):
                    continue
                accepts = list(getattr(t, "accepts_from", None) or []) or [getattr(t, "key_item", "")]
                doors = [name if d == "@target" else d for d in _opens(e.get("ops"))]
                for a in accepts:
                    if a and _plain(a) in names:
                        out.setdefault(("works_on", _plain(a), name), []).extend(doors)

    for i in bp.items:
        arch = archetypes.get(i.archetype or "") or {}
        add({_plain(x) for x in (i.name, i.item_kind, i.archetype, arch.get("item_kind")) if x},
            list(i.effects_on or []) + list(arch.get("effects_on") or []))
        for a in (i.script or {}).get("actions") or []:
            out.setdefault(("causes", i.name, str(a.get("id"))), []).extend(_opens(a.get("effects")))
    for name, arch in archetypes.items():
        add({_plain(name), _plain(arch.get("item_kind"))} - {""}, arch.get("effects_on"))
    return out


def _place(bp: EventBlueprint, name: str) -> str:
    """一样东西在哪：手里的算拿着的人那里，箱子里的算箱子那里。"""
    items, people = {i.name: i for i in bp.items}, {p.name: p.located_at for p in bp.persons}
    for _ in range(len(items) + 1):
        i = items.get(name)
        if i is None:
            return ""
        if i.located_at:
            return i.located_at
        if getattr(i, "held_by", None):
            return people.get(i.held_by, "")
        name = getattr(i, "contained_in", None) or ""
    return ""


def _reach(bp: EventBlueprint, start: Set[str], shut: Set[str]) -> Set[str]:
    doors = [(i.located_at, i.connects_to) for i in bp.items
             if (i.item_kind or "").lower() == "door" and i.locked and i.name not in shut]
    links = [(e.a, e.b) for e in bp.adjacencies if not e.locked] + doors
    out, grew = set(start), True
    while grew:
        new = {b for a, b in links if a in out} | {a for a, b in links if b in out}
        grew = not new <= out
        out |= new
    return out


def problems(bp: EventBlueprint) -> List[str]:
    from content import get_content

    rules: Dict[Tuple[str, str, str], List[Any]] = {}
    for f in bp.facts:
        for r in getattr(f, "rules", None) or []:
            rules.setdefault(_key(r), []).append((f, r))
    if not rules:
        return []
    archetypes = get_content().archetypes or {}
    real, out = _rules(bp), []
    people = {p.name: p.located_at for p in bp.persons}
    where = {k: set() for k in rules}  # 每条规则在哪些地方学得到
    for k, said in rules.items():
        label = " ".join(x for x in k if x)
        if k not in real:
            out.append(f"{said[0][0].name}: no such rule in the world: {label}")
            continue
        for f, r in said:
            where[k] |= {people[p] for p in f.known_by if people.get(p)}
            for i in bp.items:
                own = getattr(i, "teaches", None) or {}
                also = (archetypes.get(i.archetype or "") or {}).get("teaches") or {}
                if f.name in [*(own.get("facts") or []), *(also.get("facts") or [])]:
                    where[k].add(_place(bp, i.name))
            if r.get("plain"):
                where[k].add(_place(bp, k[1] if k[0] == "causes" else k[2]))
        where[k].discard("")
        if not where[k]:
            out.append(f"{said[0][0].name}: nobody knows it and nothing says it: {label}")
    # 能学到的规则一条条加进来，门跟着一扇扇开；到头了还学不到的，就是绕回自己身后了
    players = [p.located_at for p in bp.persons if (p.role or "").lower() == "player" and p.located_at]
    starts = set(players or [p.located_at for p in bp.persons if p.located_at][:1])
    left = {k for k in rules if k in real and where[k]}
    opened_by: Dict[str, Set[Any]] = {}
    for k, doors in real.items():
        for d in doors:
            opened_by.setdefault(d, set()).add(k)
    while left:
        shut = {d for d, by in opened_by.items() if by <= left}
        got = {k for k in left if where[k] & _reach(bp, starts, shut)}
        if not got:
            break
        left -= got
    out += [f"{rules[k][0][0].name}: only learned behind what it opens: {' '.join(x for x in k if x)}" for k in sorted(left)]
    return out
