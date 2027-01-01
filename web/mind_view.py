"""
人物的「脑子里有什么」：记忆（可按类型筛、按意思搜）+ 知道的事（事实 / 流言、地点、
以为东西在哪、和谁有矛盾、对玩家的信任）+ 日程、待办和契约、规划（planning_view.py）。只读，给客户端 NPC 选项卡的几页。
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional


def _short_time(ts: Any) -> str:
    text = str(ts or "")
    return text.replace("T", " ")[5:16] if len(text) >= 16 else text


def _recency(m: Dict[str, Any]):
    """新旧排序键：现实时间到秒，同一秒内按写入顺序 seq。"""
    meta = m.get("metadata") or {}
    return (str(meta.get("timestamp") or ""), meta.get("seq") or 0)


def _memory_time(meta: Dict[str, Any]) -> str:
    """有游戏时间就显示「Day 2 08:30」，否则退回现实时间。"""
    t = meta.get("t")
    if isinstance(t, (int, float)):
        try:
            from routine import format_clock

            return format_clock(float(t)).split(" (")[0]
        except Exception:
            pass
    return _short_time(meta.get("timestamp"))


def memories_view(memory, name: str, *, query: str = "", kind: str = "", limit: int = 80) -> Dict[str, Any]:
    if memory is None:
        return {"available": False, "total": 0, "types": {}, "memories": []}
    every = memory.list(name)
    types = Counter(str((m.get("metadata") or {}).get("type") or "other") for m in every)
    where = {"type": kind} if kind else None
    if query.strip():
        hits = memory.search(name, query.strip(), top_k=max(1, min(limit, 50)), where=where) or []
    else:
        hits = [m for m in every if not kind or (m.get("metadata") or {}).get("type") == kind]
        hits.sort(key=_recency, reverse=True)
        hits = hits[:limit]
    out = []
    for m in hits:
        meta = m.get("metadata") or {}
        out.append({
            "text": str(m.get("text") or ""),
            "type": str(meta.get("type") or "other"),
            "location": str(meta.get("location") or ""),
            "time": _memory_time(meta),
        })
    return {"available": True, "total": len(every), "types": dict(types), "memories": out}


def knows_view(world, name: str) -> Dict[str, Any]:
    from narration import pretty

    from knowledge import facts_of

    known = facts_of(world, name)
    facts: List[Dict[str, str]] = [{"kind": k, "text": f["text"]} for k in ("fact", "rumor")
                                   for f in known if f["kind"] == k]

    places: List[str] = []
    seen: List[str] = []
    omniscient = False
    try:
        from knowledge import load_knowledge

        k = load_knowledge(world, name, _seed_missing=False)
        omniscient = k.omniscient
        places = sorted(pretty(p) for p in k.places)
        for item, (loc, holder) in sorted(k.items.items()):
            where = f"held by {pretty(holder)}" if holder else f"at {pretty(loc)}" if loc else "somewhere"
            seen.append(f"{pretty(item)} - {where}")
    except Exception:  # noqa: BLE001
        pass

    player = ""
    rows = world.run_query(
        """
        MATCH (me:Person {name: $n})
        OPTIONAL MATCH (p:Person) WHERE coalesce(p.is_player, false) OR p.role = 'player'
        RETURN collect(p.name)[0] AS player, coalesce(me.is_player, false) OR me.role = 'player' AS me_player
        """,
        n=name,
    ) or []
    if rows and not rows[0].get("me_player"):
        player = str(rows[0].get("player") or "")
    toward_player = ""  # 玩家对他来说是谁（关系档案的称呼）
    relations: List[str] = []
    dossiers: List[Dict[str, Any]] = []  # 人物面板：每个打过交道的人一张档案卡
    try:
        import dossier

        if player:
            toward_player = str((dossier.read(world, name, player) or {}).get("label") or "")
        for other in dossier.known(world, name, 10):
            c = dossier.card(world, name, other)
            if c:
                dossiers.append(dict(c, who=pretty(other)))
                why = f" - {c['summary']}" if c.get("summary") else ""
                relations.append(f"{pretty(other)}: {c['label']}{why}")
    except Exception:  # noqa: BLE001
        pass
    # 想做却还做不成的事（intents）：卡在哪说成一句话，另附结构化的缺口（gaps）给别的界面用
    stuck: List[Dict[str, Any]] = []
    try:
        import intents

        for it in intents.load(world, name):
            stuck.append({"goal": intents.text(it), "missing": intents.short(it), "gaps": list(it.get("gaps") or [])})
    except Exception:  # noqa: BLE001
        pass
    return {
        "stuck": stuck,
        "relations": relations,
        "dossiers": dossiers,
        "facts": facts,
        "places": places,
        "seen": seen,
        "omniscient": omniscient,
        "toward_player": toward_player,
        "player": player,
    }


# 人物设定里给玩家看的字段（顺序即显示顺序）
PROFILE_FIELDS = (
    ("role", "Role"),
    ("personality", "Personality"),
    ("values", "Values"),
    ("background", "Background"),
    ("goal", "Long-term goal"),
    ("mood", "Mood"),
    ("speech_style", "Speech style"),
    ("verbal_tic", "Verbal tic"),
)


def _grouped(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """同一种、同样说明的并成一行（Berry1、Berry2 → Berry ×2）；叠在一起的（钱）按 count 算。
    looks：客户端照着挑图标的几个词（跟背包里用的一样）。"""
    from narration import pretty

    out: Dict[tuple, Dict[str, Any]] = {}
    for r in rows:
        name = str(r["name"])
        label = pretty(name.rstrip("0123456789").rstrip("_ -#") or name)
        row = out.setdefault((label, r["note"]), {
            "name": label, "count": 0, "note": r["note"],
            "looks": " ".join(str(x) for x in (name, r.get("kind"), r.get("archetype")) if x)})
        row["count"] += max(1, int(r.get("count") or 1))
    return list(out.values())


def belongings(world, name: str) -> Dict[str, List[Dict[str, Any]]]:
    """held：带在身上的（包里的也算），别人的注明是谁的；owned：归他所有的（OWNS），注明现在在哪。
    两份会重叠：自己的东西带在身上，两边都有。"""
    from narration import pretty

    held = world.run_query(
        """
        MATCH (:Person {name: $n})-[:HAS_ITEM]->(top:Item)
        MATCH path = (top)-[:CONTAINS*0..3]->(i:Item)
        RETURN DISTINCT i.name AS name, i.item_kind AS kind, i.archetype AS archetype, i.count AS count, [(o:Person)-[:OWNS]->(i) | o.name][0] AS owner,
               CASE WHEN length(path) = 0 THEN null ELSE nodes(path)[-2].name END AS box
        ORDER BY name
        """, n=name) or []
    owned = world.run_query(
        """
        MATCH (:Person {name: $n})-[:OWNS]->(i:Item)
        RETURN DISTINCT i.name AS name, i.item_kind AS kind, i.archetype AS archetype, i.count AS count, [(p:Person)-[:HAS_ITEM]->(i) | p.name][0] AS holder,
               [(b:Item)-[:CONTAINS]->(i) | b.name][0] AS box, [(i)-[:LOCATED_AT]->(l:Location) | l.name][0] AS loc
        ORDER BY name
        """, n=name) or []

    def held_note(r: Dict[str, Any]) -> str:
        if r.get("owner") and r["owner"] != name:
            return f"belongs to {pretty(r['owner'])}"
        return f"kept in {pretty(r['box'])}" if r.get("box") else ""

    def owned_note(r: Dict[str, Any]) -> str:
        if r.get("holder"):
            return "on them" if r["holder"] == name else f"carried by {pretty(r['holder'])}"
        if r.get("box"):
            return f"kept in {pretty(r['box'])}"
        return f"lying at {pretty(r['loc'])}" if r.get("loc") else ""

    return {"held": _grouped([dict(r, note=held_note(r)) for r in held]),
            "owned": _grouped([dict(r, note=owned_note(r)) for r in owned])}


def profile_view(world, name: str) -> Dict[str, Any]:
    """作者 / 导演给这个人写的设定，加上此刻的状态（在哪、血量）、持有和拥有的东西。"""
    from narration import pretty

    rows = world.run_query(
        """
        MATCH (p:Person {name: $n})
        OPTIONAL MATCH (p)-[:LOCATED_AT]->(l:Location)
        RETURN properties(p) AS props, l.name AS loc
        """,
        n=name,
    ) or []
    if not rows:
        return {"fields": [], "status": []}
    props = dict(rows[0].get("props") or {})
    fields = []
    for key, label in PROFILE_FIELDS:
        value = props.get(key) if key != "goal" else (props.get("goal") or props.get("initial_goal"))
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        text = str(value or "").strip()
        if text:
            fields.append({"label": label, "value": text})
    try:
        from group_views import summary

        factions = summary(world, name)
    except Exception:  # noqa: BLE001
        factions = ""
    if factions:
        fields.append({"label": "Factions", "value": factions})
    status = [f"At {pretty(rows[0].get('loc'))}" if rows[0].get("loc") else "Somewhere unknown"]
    if props.get("hp") is not None:
        status.append(f"HP {props.get('hp')}")
    if props.get("alive") is False:
        status.append("down")
    from game_loop import normalize_brain

    player = bool(props.get("is_player")) or props.get("role") == "player"
    brain = "" if player else normalize_brain(props.get("brain"))
    return {"fields": fields, "status": status, "brain": brain, **belongings(world, name)}


def _hours(h: float) -> str:
    h = float(h) % 24
    return f"{int(h):02d}:{int(round((h - int(h)) * 60)) % 60:02d}"


def _booked_slots(world, name: str, now: float) -> List[Dict[str, Any]]:
    """和人约了时间的事：今天的（办完了的也留着，写上结果）、以后的（带 day）、过了还没办的。"""
    import contracts
    import todos
    import when
    from narration import pretty
    from routine import day_index, hour_of_day, sim_time_of, stamp

    today = day_index(now)
    out = []
    try:
        found = contracts.booked(world, name, since=sim_time_of(today, 0))
    except Exception:  # noqa: BLE001  （读不出来也不挡住日程）
        return []
    for t in found:
        win = when.window(t)
        if not win:
            continue
        start, end = win
        if start == end:
            end = start + todos._hours(todos.BOOKED_HOURS)
        day, status = day_index(start + 1e-6), str(t.get("status") or contracts.OPEN)
        notes = [f"promised {t['for']}" if t.get("for") else ""]
        if t.get("arrived_t") is not None:
            notes.append(f"got there {stamp(t['arrived_t'])}")
        if status != contracts.OPEN:
            notes.append(contracts.OUTCOMES.get(status, status))
        elif now >= end:
            notes.append("overdue")
        out.append({
            "hours": f"{_hours(hour_of_day(start + 1e-6))}-{_hours(hour_of_day(end + 1e-6))}",
            "where": pretty(todos._place(world, name, t)),
            "what": str(t.get("text") or todos.text(t)),
            "notes": ", ".join(n for n in notes if n),
            "now": status == contracts.OPEN and start <= now < end,
            "day": "" if day == today else f"Day {day}",
        })
    return out


def routine_view(world, name: str, loop: Any = None) -> Dict[str, Any]:
    """一天的日程：每段几点到几点、去哪做什么；现在是哪一段、今天做完了没有。"""
    from narration import pretty
    from routine import _in_slot, hour_of_day, load_person_routine

    slots = load_person_routine(world, name)
    state = loop.get_agent_state(name) if loop is not None else None
    sim_time = loop.sim_time if loop is not None else None
    hour = hour_of_day(sim_time) if sim_time is not None else None
    out = []
    for slot in slots:
        what = slot.activity or slot.action or ""
        extra = []
        if slot.social:
            extra.append("chats with people around")
        out.append({
            "hours": f"{_hours(slot.start)}-{_hours(slot.end)}",
            "where": pretty(slot.location),
            "what": what,
            "notes": ", ".join(extra),
            "now": hour is not None and _in_slot(hour, slot.start, slot.end),
        })
    if sim_time is not None:
        out += _booked_slots(world, name, sim_time)
    held = getattr(state, "held_state", None) if state is not None else None
    return {"slots": out, "state": pretty(held) if held else ""}


def _todo_row(t: Dict[str, Any], now: Optional[float]) -> Dict[str, Any]:
    import todos

    label = todos.text(t)
    pay = f"pays {t['pay']} cash" if t.get("pay") else ""
    if todos.is_shift(t):
        kind = "shift"
        parts = [todos.shift_when(t, now)]
    elif todos.is_chore(t):
        kind = "chore"
        parts = ["their work", "" if todos.doable_now(t) else "not now: outside working hours"]
    elif todos.is_own(t):
        import deps
        import intents

        kind = "task"
        leg = next((r for r in t.get("blocked_by") or [] if r.get("kind") == deps.LEG), None)
        c = deps.clue(t)
        parts = ["their own idea", "set aside for now" if t.get("aside") else "",
                 f"on the way to {leg['place']}" if leg and not t.get("aside") else "", intents.short(c) if c else ""]
    else:
        kind = "task" if todos.is_task(t) else "deliver"
        parts = [f"promised {t.get('for')}" if t.get("for") else "", todos._age(t.get("since"), now), pay,
                 f"not yet: {t['waiting']}" if t.get("waiting") else ""]  # 约定里后面的一步：等前面的办成
    return {
        "kind": kind,
        "text": label[:1].upper() + label[1:],
        "detail": ", ".join(p for p in parts if p),
        "for": str(t.get("for") or ""),
    }


def agenda_view(world, name: str, loop: Any = None) -> Dict[str, Any]:
    """待办和契约：她手上该办的事（杂务、答应别人的、日程上的班），别人欠她的。"""
    import todos

    now = loop.sim_time if loop is not None else None
    out: Dict[str, Any] = {"todos": [], "owed": [], "error": ""}
    try:
        out["todos"] = [_todo_row(t, now) for t in todos.listed(todos.load(world, name))]
        out["owed"] = [line[2:] if line.startswith("- ") else line for line in todos.owed_lines(world, name, now=now)]
    except Exception as e:  # noqa: BLE001  （读不出来也不挡住其余几页）
        out["error"] = str(e)
    return out


def mind_view(world, memory, name: str, *, query: str = "", kind: str = "", limit: int = 80,
              loop: Any = None) -> Dict[str, Any]:
    from planning_view import planning_view

    return {
        "name": name,
        **memories_view(memory, name, query=query, kind=kind, limit=limit),
        "query": query,
        "kind": kind,
        "knows": knows_view(world, name),
        "profile": profile_view(world, name),
        "routine": routine_view(world, name, loop),
        "agenda": agenda_view(world, name, loop),
        "planning": planning_view(world, name, loop),
    }
