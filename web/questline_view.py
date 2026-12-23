"""
任务线草稿的预览：标题、梗概，以及每样新东西的详情。只整理文字，不读写世界。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _hook_text(patch: Dict[str, Any]) -> str:
    """开场那句 + 玩家接下任务的途径（听说 / 捡到 / 走到）。"""
    start = patch.get("start") or {}
    ways = [f"{verb} {', '.join(start.get(k) or [])}"
            for k, verb in (("hear", "hears"), ("find", "finds"), ("visit", "reaches")) if start.get(k)]
    if start.get("when"):
        ways.append("makes something true (" + str(len(start["when"])) + " condition(s))")
    if start.get("pattern"):
        steps = " -> ".join(
            f"{s.get('event')} {s.get('what')}" + (f" x{s['times']}" if int(s.get("times") or 1) > 1 else "")
            for s in start["pattern"]
        )
        within = f" within {start['within_hours']}h" if start.get("within_hours") else ""
        ways.append(f"does {steps}{within}")
    hook = str(patch.get("hook") or "")
    if not ways:
        return hook
    at = f" at {start['at']}" if start.get("at") else ""
    omen = f" Then: {start['omen'].get('text')}" if (start.get("omen") or {}).get("text") else ""
    return f"{hook} (starts when the player {'; or '.join(ways)}{at}).{omen}".strip()


def _effect_text(e: Dict[str, Any]) -> str:
    op = e.get("op")
    if op == "spawn_item":
        return f"gets a new {e.get('name')}"
    if op == "link" and e.get("rel") == "HAS_ITEM":
        return f"gets {e.get('b')}"
    if op == "link" and e.get("rel") == "ADJACENT_TO":
        return f"opens a way between {e.get('a')} and {e.get('b')}"
    if op in ("set_prop", "add_prop"):
        return f"{e.get('entity')}.{e.get('prop')} {'=' if op == 'set_prop' else '+'} {e.get('value', e.get('delta'))}"
    if op == "relocate":
        return f"{e.get('entity')} moves to {e.get('to')}"
    if op == "unlink":
        return ""
    return str(op or "")


def draft_sections(patch: Dict[str, Any]) -> List[Dict[str, Any]]:
    """任务包里每样东西的详情：地点、人物（设定 + 日程）、物品、线索、阶段。"""
    sections: List[Dict[str, Any]] = []
    places = [
        f"{r.get('name')} (next to {r.get('next_to')}): {r.get('description') or ''}".strip()
        for r in patch.get("regions") or []
    ]
    if places:
        sections.append({"title": "New places", "lines": places})
    people = []
    for p in patch.get("persons") or []:
        people.append(f"{p.get('name')} - at {p.get('located_at')}. {p.get('personality') or ''}".strip())
        for label, key in (("Goal", "goal"), ("Background", "background")):
            if p.get(key):
                people.append(f"    {label}: {p[key]}")
        slots = [
            f"{int(float(s.get('start', 0))):02d}-{int(float(s.get('end', 0))):02d} {s.get('activity') or ''} @ {s.get('location')}"
            for s in p.get("routine") or [] if isinstance(s, dict)
        ]
        if slots:
            people.append("    Day: " + "; ".join(slots))
    if people:
        sections.append({"title": "New people", "lines": people})
    changed = [
        f"{u.get('name')}: " + "; ".join(f"{k} -> {u[k]}" for k in ("goal", "background") if u.get(k))
        for u in patch.get("person_updates") or []
    ]
    if changed:
        sections.append({"title": "Changes to people already here", "lines": changed})
    things = []
    for it in patch.get("items") or []:
        where = f"held by {it['held_by']}" if it.get("held_by") else f"at {it.get('located_at')}"
        kind = it.get("item_kind") or it.get("archetype") or "thing"
        fixed = "" if it.get("portable", True) else ", fixed in place"
        things.append(f"{it.get('name')} ({kind}{fixed}) - {where}. {it.get('description') or ''}".strip())
        for a in it.get("actions") or []:
            things.append(f"    can: {a.get('label') or a.get('id')}")
    if things:
        sections.append({"title": "New items", "lines": things})
    clues = [
        f"[{c.get('kind') or 'fact'}] {c.get('text')} (known by {', '.join(c.get('known_by') or []) or 'nobody yet'})"
        for c in patch.get("clues") or []
    ]
    if clues:
        sections.append({"title": "Clues", "lines": clues})
    stages = []
    for i, st in enumerate(patch.get("stages") or [], 1):
        giver = f" (from {st.get('giver')})" if st.get("giver") else ""
        stages.append(f"{i}. {st.get('title')}{giver}: {st.get('objective')}")
        rewards = [t for t in (_effect_text(e) for e in st.get("reward") or [] if isinstance(e, dict)) if t]
        if rewards:
            stages.append("    Reward: " + "; ".join(rewards))
        if st.get("news"):
            stages.append(f"    Then everyone hears: {st['news']}")
    if stages:
        sections.append({"title": "Stages", "lines": stages})
    listens = []
    for ls in patch.get("listeners") or []:
        if not isinstance(ls, dict):
            continue
        heard = _listen_text(ls)
        then = ls.get("then") or {}
        does = [t for t in (
            f'says "{then["say"]}"' if then.get("say") else "",
            "; ".join(t for t in (_effect_text(e) for e in then.get("effects") or [] if isinstance(e, dict)) if t),
            "starts the questline" if then.get("start") else "",
            f"{then['nudge'].get('who')} reacts" if isinstance(then.get("nudge"), dict) else "",
        ) if t]
        active = ls.get("active") or ("dormant" if then.get("start") else "active")
        listens.append(f"{ls.get('id')} [{active}]: when {heard} -> {', '.join(does) or 'nothing'}")
    if listens:
        sections.append({"title": "Listeners", "lines": listens})
    return sections


def _listen_text(ls: Dict[str, Any]) -> str:
    def one(e: Dict[str, Any]) -> str:
        who = str(e.get("who") or "anyone").replace("@player", "player")
        what = e.get("what") or e.get("contains") or ""
        times = f" x{e['times']}" if int(e.get("times") or 1) > 1 else ""
        return f"{who} {e.get('event')} {what}".strip() + times

    if ls.get("sequence"):
        text = " -> ".join(one(e) for e in ls["sequence"])
    elif ls.get("on"):
        count = int(ls.get("count") or 1)
        text = one(ls["on"]) + (f" {count} times" if count > 1 else "")
    else:
        text = f"{len(ls.get('when') or [])} condition(s) become true"
    if ls.get("within_hours"):
        text += f" within {ls['within_hours']}h"
    if ls.get("at"):
        text += f" at {ls['at']}"
    return text


def draft_summary(body: Dict[str, Any]) -> Dict[str, Any]:
    """起草结果 → 选项卡里预览：标题、梗概，以及每样新东西的详情。"""
    patch: Optional[Dict[str, Any]] = body.get("patch") or None
    lines: List[str] = []
    if patch:
        lines.append(patch.get("title") or "(untitled)")
        if patch.get("premise"):
            lines.append(patch["premise"])
        new = [x.get("name") for k in ("regions", "persons", "items") for x in patch.get(k) or [] if x.get("name")]
        if new:
            lines.append("Adds: " + ", ".join(new))
        for i, st in enumerate(patch.get("stages") or [], 1):
            giver = f" (from {st.get('giver')})" if st.get("giver") else ""
            lines.append(f"{i}. {st.get('title')}{giver}: {st.get('objective')}")
    for p in body.get("problems") or []:
        lines.append(f"Problem: {p}")
    return {
        "ok": bool(body.get("ok")),
        "lines": lines,
        "attempts": body.get("attempts"),
        "title": (patch or {}).get("title") or "",
        "premise": (patch or {}).get("premise") or "",
        "hook": _hook_text(patch or {}),
        "sections": draft_sections(patch or {}),
        "problems": [str(p) for p in body.get("problems") or []],
    }
