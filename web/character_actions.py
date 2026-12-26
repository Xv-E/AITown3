"""
Generate available actions and parameter options from character context.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from data_action import DataAction
from registry import get_registry
from sales import ON_SALE_CYPHER


def _person_state(world, name: str) -> Optional[Dict[str, Any]]:
    rows = world.run_query(
        """
        MATCH (p:Person {name: $name})
        OPTIONAL MATCH (p)-[:LOCATED_AT]->(l:Location)
        OPTIONAL MATCH (p)-[:HAS_ITEM]->(i:Item)
        RETURN p.name AS name,
               coalesce(p.hp, 0) AS hp,
               coalesce(p.power_level, 0) AS power_level,
               coalesce(p.dead, false) AS dead,
               coalesce(p.is_player, false) AS is_player,
               coalesce(p.role, 'npc') AS role,
               l.name AS location,
               collect(DISTINCT CASE WHEN coalesce(i.item_kind, '') <> 'cash' THEN i.name END) AS held_items,
               reduce(t = 0, x IN [(p)-[:HAS_ITEM]->(c:Item {item_kind: 'cash'}) | coalesce(c.count, 1)] | t + x) AS coins,
               p.personality AS personality,
               p.background AS background,
               p.parent_goal AS parent_goal,
               coalesce(p.goal, '') AS goal,
               p.values AS values,
               p.mood AS mood,
               coalesce(p.trader, false) AS trader,
               p.satiety AS satiety, p.hydration AS hydration,
               coalesce(p.disease, '') AS disease,
               coalesce(p.disease_severity, 0) AS severity,
               p.max_hp AS max_hp,
               coalesce(p.invisible, false) AS invisible,
               coalesce(p.state, '') AS state
        """,
        name=name,
    )
    if not rows:
        return None
    r = rows[0]
    held = [x for x in (r.get("held_items") or []) if x]
    hp = int(r.get("hp") or 0)
    dead = bool(r.get("dead"))
    alive = hp > 0 and not dead
    role = str(r.get("role") or "npc")
    is_player = bool(r.get("is_player")) or role == "player"
    return {
        "name": r["name"],
        "hp": hp,
        "power_level": int(r.get("power_level") or 0),
        "dead": dead,
        "alive": alive,
        "is_player": is_player,
        "role": "player" if is_player else role,
        "location": r.get("location"),
        "held_items": held,
        "personality": r.get("personality") or "",
        "background": r.get("background") or "",
        "parent_goal": r.get("parent_goal") or "",
        "goal": r.get("goal") or "",
        "values": r.get("values") or "",
        "mood": r.get("mood") or "",
        "coins": int(float(r.get("coins") or 0)),
        "trader": bool(r.get("trader")),
        "state": r.get("state") or "",
        "invisible": bool(r.get("invisible")),  # 调试：NPC 看不见他（agent/stealth.py）
        "survival": _survival_of(world, r),
    }


def _survival_of(world, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Survival needs (satiety / hydration / disease) when the world uses them."""
    try:
        from survival import survival_enabled, survival_from_row

        return survival_from_row(row) if survival_enabled(world) else None
    except Exception:
        return None


_CONSUMABLE_PROPS = ("satiety", "hydration", "risk", "disease", "cure_power")


def _adjacent_locations(world, loc: str) -> List[str]:
    rows = world.run_query(
        """
        MATCH (l:Location {name: $loc})-[:ADJACENT_TO]->(n:Location)
        RETURN n.name AS name ORDER BY name
        """,
        loc=loc,
    )
    return [r["name"] for r in rows if r.get("name")]


def _locked_exits(world, loc: str) -> List[Dict[str, str]]:
    """Destinations behind locked doors at the current location (requires use_on to unlock)."""
    if not loc:
        return []
    out = []
    for door in _doors_at_location(world, loc):
        if not door.get("locked"):
            continue
        to = door.get("connects_to") or ""
        if not to:
            continue
        out.append({
            "to": to,
            "key": door.get("key_item") or "",
            "door": door.get("name") or "",
        })
    return out


def _label_toward(world, who: str, viewer: str) -> str:
    """看的人（viewer）对 who 来说是谁（关系档案的称呼；没打过交道是 ""）。"""
    try:
        import dossier

        return str((dossier.read(world, who, viewer) or {}).get("label") or "")
    except Exception:  # noqa: BLE001
        return ""


def _summary_of(world, who: str, viewer: str) -> str:
    """who 的关系档案里对看的人的总结（没打过交道是 ""）。"""
    try:
        import dossier

        return str(dossier.read(world, who, viewer).get("summary") or "")
    except Exception:  # noqa: BLE001
        return ""


def _people_at_location(world, loc: str, exclude: Optional[str] = None) -> List[Dict[str, Any]]:
    rows = world.run_query(
        """
        MATCH (p:Person)-[:LOCATED_AT]->(l:Location {name: $loc})
        RETURN p.name AS name,
               coalesce(p.hp, 0) AS hp,
               coalesce(p.dead, false) AS dead,
               coalesce(p.power_level, 0) AS power_level,
               coalesce(p.is_player, false) AS is_player,
               coalesce(p.role, 'npc') AS role,
               coalesce(p.mood, '') AS mood,
               coalesce(p.personality, '') AS personality,
               coalesce(p.speech_style, '') AS speech_style,
               coalesce(p.secret_policy, 'share_gossip') AS secret_policy,
               p.satiety AS satiety, p.hydration AS hydration,
               coalesce(p.disease, '') AS disease,
               coalesce(p.disease_severity, 0) AS severity, p.max_hp AS max_hp
        ORDER BY name
        """,
        loc=loc,
    )
    out = []
    for r in rows:
        n = r.get("name")
        if not n or n == exclude:
            continue
        hp = int(r.get("hp") or 0)
        dead = bool(r.get("dead"))
        role = str(r.get("role") or "npc")
        is_player = bool(r.get("is_player")) or role == "player"
        personality = (r.get("personality") or "")[:80]
        out.append({
            "name": n,
            "hp": hp,
            "power_level": int(r.get("power_level") or 0),
            "alive": hp > 0 and not dead,
            "is_player": is_player,
            "role": "player" if is_player else role,
            "mood": r.get("mood") or "",
            "personality": personality,
            "you_are": _label_toward(world, n, exclude) if exclude and not is_player else "",
            "about_you": _summary_of(world, n, exclude) if exclude and not is_player else "",
            "speech_style": r.get("speech_style") or "",
            "secret_policy": r.get("secret_policy") or "share_gossip",
            "survival": _survival_of(world, r),
        })
    return out


def _enrich_item_interaction(item: Dict[str, Any]) -> Dict[str, Any]:
    """Enrich key_item / connects_to from session interaction table (overrides graph properties)."""
    name = item.get("name") or ""
    if not name:
        return item
    try:
        from world_interactions import (
            destination_from_interaction,
            find_interaction,
            tools_for_target,
        )

        tools = tools_for_target(name)
        if tools:
            item = dict(item)
            item["key_item"] = tools[0]
            inter = find_interaction(tools[0], name)
            loc = item.get("_loc")  # optional
            if inter:
                # connects_to: other end of link; caller must pass loc when door side is ambiguous
                pair_dest = None
                if loc:
                    pair_dest = destination_from_interaction(inter, from_loc=loc)
                if not pair_dest:
                    from world_interactions import link_pair

                    pair = link_pair(inter)
                    if pair:
                        a, b = pair
                        # If from is unknown, keep existing connects_to or use b
                        pair_dest = item.get("connects_to") or b
                if pair_dest:
                    item["connects_to"] = pair_dest
    except Exception:
        pass
    return item


def _items_at_location(world, loc: str) -> List[Dict[str, Any]]:
    """Ground items not held by anyone (including doors and fixtures)."""
    rows = world.run_query(
        """
        MATCH (i:Item)-[:LOCATED_AT]->(l:Location {name: $loc})
        WHERE NOT (:Person)-[:HAS_ITEM]->(i)
        RETURN i.name AS name,
               coalesce(i.value, 0) AS value,
               coalesce(i.description, '') AS description,
               coalesce(i.quest_flag, '') AS quest_flag,
               coalesce(i.item_kind, '') AS item_kind,
               coalesce(i.locked, false) AS locked,
               coalesce(i.key_item, '') AS key_item,
               coalesce(i.connects_to, '') AS connects_to,
               coalesce(i.portable, true) AS portable,
               coalesce(i.container, false) AS container,
               i.script AS script,
               i.x AS x, i.y AS y,
               coalesce(i.footprint_w, 1) AS w, coalesce(i.footprint_h, 1) AS h,
               coalesce(i.archetype, '') AS archetype,
               [k IN keys(i) WHERE k STARTS WITH 'need_' AND i[k] > 0 | substring(k, 5) + ' ' + toString(i[k])] AS needs,
               i.stock AS stock, coalesce(i.count, 1) AS count,
               i.satiety AS satiety, i.hydration AS hydration, i.risk AS risk,
               i.disease AS disease, i.cure_power AS cure_power
        ORDER BY name
        """,
        loc=loc,
    )
    out = []
    for r in rows:
        if not r.get("name"):
            continue
        script_raw = r.get("script")
        script_obj = None
        if isinstance(script_raw, str) and script_raw.strip():
            try:
                import json

                script_obj = json.loads(script_raw)
            except Exception:
                script_obj = {"lore": script_raw}
        elif isinstance(script_raw, dict):
            script_obj = script_raw
        item = {
            "name": r["name"],
            "value": int(r.get("value") or 0),
            "needs": list(r.get("needs") or []),
            "stock": int(float(r["stock"])) if r.get("stock") is not None else None,
            "description": r.get("description") or "",
            "quest_flag": r.get("quest_flag") or "",
            "item_kind": r.get("item_kind") or "",
            "locked": bool(r.get("locked")),
            "key_item": r.get("key_item") or "",
            "connects_to": r.get("connects_to") or "",
            "portable": False if r.get("portable") is False else True,
            "container": bool(r.get("container")),
            "script": script_obj,
            "x": r.get("x"),
            "y": r.get("y"),
            "w": int(r.get("w") or 1),
            "h": int(r.get("h") or 1),
            "archetype": r.get("archetype") or "",
            "count": int(r.get("count") or 1),  # 一叠钞票有几张（agent/stacks.py）
            "_loc": loc,
        }
        for k in _CONSUMABLE_PROPS:
            if r.get(k) not in (None, ""):
                item[k] = r[k]
        out.append(_enrich_item_interaction(item))
    return out



_ITEM_DETAIL = f"""
               i.name AS name,
               coalesce(i.item_kind, '') AS item_kind,
               coalesce(i.archetype, '') AS archetype,
               coalesce(i.description, '') AS description,
               coalesce(i.value, 0) AS value,
               {ON_SALE_CYPHER} AS for_sale,
               i.price AS price, coalesce(i.count, 1) AS count,
               [(o:Person)-[:OWNS]->(i) | o.name][0] AS owner,
               i.satiety AS satiety, i.hydration AS hydration, i.risk AS risk,
               i.disease AS disease, i.cure_power AS cure_power
"""


def _item_detail(r: Dict[str, Any]) -> Dict[str, Any]:
    d = {
        "name": r["name"],
        "item_kind": r.get("item_kind") or "",
        "archetype": r.get("archetype") or "",
        "description": r.get("description") or "",
        "value": int(float(r.get("value") or 0)),
        "owner": r.get("owner") or "",  # "" = 没主，谁拿归谁
        "count": int(r.get("count") or 1),  # 成叠的（钞票）有几件
    }
    if r.get("for_sale"):
        d["for_sale"] = True
        d["price"] = int(float(r.get("price") or 0))
    # Eating / drinking it (survival HUD hotbar)
    for k in _CONSUMABLE_PROPS:
        if r.get(k) not in (None, ""):
            d[k] = r[k]
    return d


def held_item_details(world, person: str) -> List[Dict[str, Any]]:
    """某人身上的东西，带类别、价值、主人（以及在卖的标价）。"""
    rows = world.run_query(
        "MATCH (:Person {name: $p})-[:HAS_ITEM]->(i:Item) RETURN " + _ITEM_DETAIL + " ORDER BY name",
        p=person,
    ) or []
    return [_item_detail(r) for r in rows if r.get("name")]


def containers_at_location(world, loc: str) -> List[Dict[str, Any]]:
    """这里的容器（箱子……）和里面装的东西：(:Item {container: true})-[:CONTAINS]->(:Item)。"""
    if not loc:
        return []
    rows = world.run_query(
        """
        MATCH (b:Item)-[:LOCATED_AT]->(:Location {name: $loc})
        WHERE coalesce(b.container, false) = true
        OPTIONAL MATCH (b)-[:CONTAINS]->(i:Item)
        WITH b, i ORDER BY i.name
        RETURN b.name AS box, coalesce(b.locked, false) AS locked,
               [(o:Person)-[:OWNS]->(b) | o.name][0] AS box_owner,
               collect(CASE WHEN i IS NULL THEN NULL ELSE {
                   name: i.name, item_kind: coalesce(i.item_kind, ''),
                   description: coalesce(i.description, ''), value: coalesce(i.value, 0),
                   for_sale: """ + ON_SALE_CYPHER + """, price: i.price, count: coalesce(i.count, 1),
                   owner: [(o:Person)-[:OWNS]->(i) | o.name][0]
               } END) AS items
        ORDER BY box
        """,
        loc=loc,
    ) or []
    out = []
    for r in rows:
        if not r.get("box"):
            continue
        out.append({
            "name": r["box"],
            "locked": bool(r.get("locked")),
            "owner": r.get("box_owner") or "",
            "items": [_item_detail(x) for x in (r.get("items") or []) if x and x.get("name")],
        })
    return out


def taking_forecasts(world, me: str, loc: str, takes: List[Tuple[str, str, str]]) -> Dict[str, Dict[str, Any]]:
    """内容包规则对「me 拿走这件东西」怎么看：{物品: {"stealing": 算不算偷, "forecast": [规则的提示句]}}。

    takes：[(动作, 物品, 从哪拿)]，动作是 take_out（箱子）或 loot（尸体）。算偷、谁会翻脸都由
    content/*/rules 决定（social.pl 的 taking/3、theft/3、forecast/2），客户端只照着显示。"""
    if not takes or not me or not loc:
        return {}
    try:
        from prolog_engine import atom
        from rulebook import ask

        events = [f"{act}({atom(me)}, {atom(i)}, {atom(src)}, {atom(loc)})" for act, i, src in takes]
        names = [i for _, i, _ in takes]
        # 两次问：每件东西算不算偷；以及做之前的提示句（谁会翻脸……）
        stolen = ask(world, "I", f"member(I, {atom(names)}), theft({atom(me)}, I, _)")
        lines = ask(world, "[I, T]", f"member(I-Ev, [{', '.join(f'{atom(i)}-{e}' for i, e in zip(names, events))}]), forecast(Ev, T)")
    except Exception as e:  # noqa: BLE001  规则出问题时不挡着出 play state
        print(f"[WARN] taking forecasts: {e}")
        return {}
    out: Dict[str, Dict[str, Any]] = {i: {"stealing": False, "forecast": []} for i in names}
    for i in stolen:
        if i in out:
            out[i]["stealing"] = True
    for i, text in lines:
        if i in out and str(text) not in out[i]["forecast"]:
            out[i]["forecast"].append(str(text))
    return out


def _item_names_at_location(world, loc: str) -> List[str]:
    return [x["name"] for x in _items_at_location(world, loc)]


def _pickable_names_at_location(world, loc: str) -> List[str]:
    return [
        x["name"]
        for x in _items_at_location(world, loc)
        if x.get("item_kind") != "door" and x.get("portable", True)
    ]


def _doors_at_location(world, loc: str) -> List[Dict[str, Any]]:
    return [
        x for x in _items_at_location(world, loc)
        if (x.get("item_kind") or "").lower() == "door"
    ]


def _is_interactable_item(item: Dict[str, Any]) -> bool:
    """Doors / fixtures / devices with interactive scripts."""
    if (item.get("item_kind") or "").lower() == "door":
        return True
    if item.get("portable") is False:
        return True
    script = item.get("script")
    if isinstance(script, str) and script.strip():
        try:
            import json

            script = json.loads(script)
        except Exception:
            script = {"lore": script}
    if isinstance(script, dict):
        if script.get("interactive") or script.get("behavior"):
            return True
    return False


def _split_ground_items(
    items: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Split into (pickable items, interactables)."""
    pickable: List[Dict[str, Any]] = []
    interactables: List[Dict[str, Any]] = []
    for it in items:
        if _is_interactable_item(it):
            interactables.append(it)
        else:
            pickable.append(it)
    return pickable, interactables


def _field(
    name: str,
    typ: str,
    *,
    value: str = "",
    options: Optional[List[str]] = None,
    readonly: bool = False,
    label: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "name": name,
        "type": typ,
        "label": label or name,
        "value": value,
        "options": options or [],
        "readonly": readonly,
    }


def _build_action_entries(world, person: str, state: Dict[str, Any]) -> List[Dict[str, Any]]:
    reg = get_registry()
    loc = state.get("location")
    held = state.get("held_items") or []
    alive = state.get("alive", True)
    adjacent = _adjacent_locations(world, loc) if loc else []
    people_here = _people_at_location(world, loc, exclude=person) if loc else []
    alive_here = [p["name"] for p in people_here if p["alive"]]
    items_here = _pickable_names_at_location(world, loc) if loc else []
    doors_here = _doors_at_location(world, loc) if loc else []
    locked_doors = [
        d for d in doors_here
        if d.get("locked") and d.get("key_item")
    ]
    # Session interactions: any target (item/person) at current location × held tools
    interact_matches: List[Dict[str, Any]] = []
    catalog: Dict[str, Any] = {}
    try:
        from world_interactions import (
            destination_from_interaction,
            list_interactions,
            use_on_catalog,
        )

        catalog = use_on_catalog()
        ground_names = {x["name"] for x in (_items_at_location(world, loc) if loc else [])}
        people_names = set(alive_here)
        present = ground_names | people_names
        for inter in list_interactions():
            if inter.target not in present:
                continue
            if inter.tool not in held:
                continue
            to = destination_from_interaction(inter, from_loc=loc) if loc else None
            if not to:
                to = loc or ""
            interact_matches.append({
                "name": inter.target,
                "key_item": inter.tool,
                "connects_to": to,
                "consume": inter.consumes_tool,
            })
    except Exception:
        pass
    if not interact_matches:
        interact_matches = [
            d for d in locked_doors if d.get("key_item") in held
        ]
    # All clickable targets at current location (for UI target selection)
    target_opts = sorted(
        {x["name"] for x in (_items_at_location(world, loc) if loc else [])}
        | set(alive_here)
    )
    boxes = containers_at_location(world, loc) if loc else []
    dead_here = [p["name"] for p in people_here if not p["alive"]]
    corpse_items: List[str] = []
    for body in dead_here:
        corpse_items += [x["name"] for x in held_item_details(world, body)]
    entries: List[Dict[str, Any]] = []
    sources: Dict[str, List[str]] = {
        "self": [person],
        "here": [loc] if loc else [],
        "adjacent": adjacent,
        "held": list(held),
        "ground": items_here,
        "people_here": alive_here,
        "containers_here": [b["name"] for b in boxes if not b["locked"]],
        "contained_here": [x["name"] for b in boxes if not b["locked"] for x in b["items"]],
        # 这里的店面容器（diner 柜台）的主人：不在场也算（钱付给他）
        "shop_owners": [str(r["o"]) for r in world.run_query(
            "MATCH (o:Person)-[:OWNS]->(b:Item)-[:LOCATED_AT]->(:Location {name: $l}) "
            "WHERE coalesce(b.shop, false) RETURN DISTINCT o.name AS o ORDER BY o", l=loc) or []] if loc else [],
        "dead_here": dead_here,
        "corpse_items": corpse_items,
    }

    for action in reg.all():
        fields: List[Dict[str, Any]] = []
        available = False
        defaults: Dict[str, str] = {}

        if isinstance(action, DataAction):
            available, defaults, fields = _data_action_form(action, sources) if alive else (False, {}, [])

        elif action.name == "use_on":
            # Has inventory + someone/something nearby: can "use on target"; feasibility from world interaction table
            matching = interact_matches
            if alive and loc and held and target_opts:
                available = True
                if matching:
                    hit = matching[0]
                    tool = hit["key_item"]
                    tgt = hit["name"]
                    to = hit.get("connects_to") or loc
                    tool_opts = list({m["key_item"] for m in matching})
                    tgt_opts = list({m["name"] for m in matching}) or target_opts
                else:
                    tool = held[0]
                    tgt = target_opts[0]
                    to = loc
                    tool_opts = list(held)
                    tgt_opts = target_opts
                defaults = {
                    "c": person,
                    "i": tool,
                    "target": tgt,
                    "from": loc,
                    "to": to,
                }
                fields = [
                    _field("c", "Person", value=person, readonly=True, label="Character"),
                    _field("i", "Item", value=tool, options=tool_opts, label="Tool"),
                    _field("target", "Item", value=tgt, options=tgt_opts, label="Target"),
                    _field("from", "Location", value=loc, readonly=True, label="Current location"),
                    _field("to", "Location", value=to, readonly=True, label="Ref location"),
                ]

        elif action.name == "interact":
            scripted = []
            _, interactables_here = _split_ground_items(
                _items_at_location(world, loc) if loc else []
            )
            for it in interactables_here:
                sc = it.get("script") if isinstance(it, dict) else None
                if isinstance(sc, dict) and (sc.get("interactive") or sc.get("behavior")):
                    scripted.append(it["name"])
                elif (it.get("item_kind") or "").lower() in ("puzzle", "mechanism", "tree"):
                    scripted.append(it["name"])
            if alive and loc and scripted:
                available = True
                defaults = {"c": person, "target": scripted[0], "option": "auto"}
                fields = [
                    _field("c", "Person", value=person, readonly=True, label="Character"),
                    _field("target", "Item", value=scripted[0], options=scripted, label="Device"),
                    _field(
                        "option",
                        "Item",
                        value="auto",
                        options=["auto"],
                        label="Choice (auto=LLM)",
                    ),
                ]

        if available:
            # Mark whether the first default combination is feasible via check
            feasible, reason = action.check(world, **defaults)
            entries.append({
                "name": action.name,
                "description": action.description,
                "category": action.category,
                "available": True,
                "feasible": feasible,
                "feasible_hint": reason if not feasible else "Feasible",
                "defaults": defaults,
                "fields": fields,
            })

    # Also list unavailable actions (grayed out) so users understand constraints
    available_names = {e["name"] for e in entries}
    for action in reg.all():
        if action.name not in available_names:
            if isinstance(action, DataAction):
                reason = _data_action_missing(action, sources, loc=loc, alive=alive)
            else:
                reason = _unavailable_reason(action.name, loc, held, alive)
            entries.append({
                "name": action.name,
                "description": action.description,
                "category": action.category,
                "available": False,
                "feasible": False,
                "feasible_hint": reason,
                "defaults": {},
                "fields": [],
            })

    # Available actions first
    entries.sort(key=lambda x: (not x["available"], x["name"]))
    return entries


_SOURCE_MISSING = {
    "here": "Character has no current location",
    "adjacent": "No adjacent locations to go to",
    "held": "Not holding any items",
    "ground": "No pickable items at current location",
    "people_here": "No other living characters at this location",
    "containers_here": "No open container here",
    "contained_here": "Nothing in the containers here",
    "shop_owners": "No shop counter here",
    "dead_here": "No bodies here",
    "corpse_items": "Nothing to take from the bodies here",
}


def _param_source(action: DataAction, index: int, name: str) -> str:
    return action.param_sources.get(name) or ("self" if index == 0 else "")


def _data_action_form(
    action: DataAction, sources: Dict[str, List[str]]
) -> Tuple[bool, Dict[str, str], List[Dict[str, Any]]]:
    """按参数的 source（self / here / adjacent / held / ground / people_here）填表单。"""
    defaults: Dict[str, str] = {}
    fields: List[Dict[str, Any]] = []
    for idx, p in enumerate(action.parameters):
        src = _param_source(action, idx, p.name)
        opts = sources.get(src) or []
        if not opts:
            return False, {}, []
        fixed = src in ("self", "here")
        defaults[p.name] = opts[0]
        fields.append(_field(
            p.name, p.type, value=opts[0], options=None if fixed else opts, readonly=fixed,
        ))
    return True, defaults, fields


def _data_action_missing(
    action: DataAction, sources: Dict[str, List[str]], *, loc: Optional[str], alive: bool
) -> str:
    if not alive:
        return "Character is dead"
    if not loc:
        return _SOURCE_MISSING["here"]
    for idx, p in enumerate(action.parameters):
        src = _param_source(action, idx, p.name)
        if not sources.get(src):
            return _SOURCE_MISSING.get(src) or f"No value available for '{p.name}'"
    return "Not available"


def _unavailable_reason(action_name: str, loc: Optional[str], held: List[str], alive: bool) -> str:
    if not loc:
        return "Character has no current location"
    if action_name == "use_on":
        if not held:
            return "Not holding any items"
        if not alive:
            return "Character is dead"
        return "No selectable targets at this location"
    return "Not available"


def list_characters(world) -> List[Dict[str, Any]]:
    names = world.list_entities("Person")
    out = []
    for name in names:
        state = _person_state(world, name)
        if state:
            out.append({
                "name": state["name"],
                "location": state["location"],
                "hp": state["hp"],
                "power_level": state["power_level"],
                "alive": state["alive"],
                "held_items": state["held_items"],
                "is_player": state["is_player"],
                "role": state["role"],
                "state": state["state"],
                "survival": state["survival"],
            })
    return out


def get_player(world) -> Optional[Dict[str, Any]]:
    """Return is_player / role=player character; first match if multiple."""
    rows = world.run_query(
        """
        MATCH (p:Person)
        WHERE coalesce(p.is_player, false) = true OR coalesce(p.role, '') = 'player'
        RETURN p.name AS name
        ORDER BY p.name
        LIMIT 1
        """
    )
    if rows and rows[0].get("name"):
        return _person_state(world, rows[0]["name"])
    # Fallback: character named Traveler
    for name in world.list_entities("Person") or []:
        if name == "Traveler":
            return _person_state(world, name)
    return None


def get_location_info(world, loc: str) -> Optional[Dict[str, Any]]:
    rows = world.run_query(
        """
        MATCH (l:Location {name: $loc})
        RETURN l.name AS name,
               coalesce(l.description, '') AS description,
               coalesce(l.tags, '') AS tags,
               coalesce(l.indoor, false) AS indoor,
               coalesce(l.parent, '') AS parent
        """,
        loc=loc,
    )
    if not rows:
        return None
    r = rows[0]
    from spatial import zone_grid

    grid_w, grid_h = zone_grid(world, loc)
    return {
        "name": r["name"],
        "description": r.get("description") or "",
        "tags": r.get("tags") or "",
        "grid_w": grid_w,
        "grid_h": grid_h,
        "indoor": bool(r.get("indoor")),
        "parent": r.get("parent") or "",
    }


def list_locations_graph(world) -> Dict[str, Any]:
    """All locations + adjacency edges for room map layout.

    Each location returns separately:
      - persons: characters present
      - items: pickable ground items
      - interactables: doors and other interactables
    """
    loc_rows = world.run_query(
        """
        MATCH (l:Location)
        OPTIONAL MATCH (p:Person)-[:LOCATED_AT]->(l)
        OPTIONAL MATCH (l)-[:ADJACENT_TO]->(adj:Location)
        RETURN l.name AS name,
               coalesce(l.description, '') AS description,
               coalesce(l.tags, '') AS tags,
               l.map_x AS map_x, l.map_y AS map_y, l.controlled_by AS controlled_by,
               collect(DISTINCT p.name) AS persons,
               collect(DISTINCT adj.name) AS adjacent
        ORDER BY name
        """
    )
    edge_rows = world.run_query(
        """
        MATCH (a:Location)-[:ADJACENT_TO]->(b:Location)
        WHERE a.name < b.name
        RETURN a.name AS a, b.name AS b
        ORDER BY a, b
        """
    )
    locations = []
    for r in loc_rows:
        name = r.get("name")
        if not name:
            continue
        persons = [x for x in (r.get("persons") or []) if x]
        adjacent = [x for x in (r.get("adjacent") or []) if x]
        pickable, interactables = _split_ground_items(_items_at_location(world, name))
        locations.append({
            "name": name,
            "description": r.get("description") or "",
            "tags": r.get("tags") or "",
            "map_x": r.get("map_x"),
            "map_y": r.get("map_y"),
            "controlled_by": r.get("controlled_by") or "",
            "persons": persons,
            "items": [x["name"] for x in pickable],
            "interactables": [
                {
                    "name": x["name"],
                    "item_kind": x.get("item_kind") or "",
                    "locked": bool(x.get("locked")),
                    "key_item": x.get("key_item") or "",
                    "connects_to": x.get("connects_to") or "",
                }
                for x in interactables
            ],
            "adjacent": adjacent,
        })
    edges = [{"a": r["a"], "b": r["b"]} for r in edge_rows if r.get("a") and r.get("b")]
    return {"locations": locations, "edges": edges}


def _with_item_actions(world, person: str, item: Dict[str, Any]) -> Dict[str, Any]:
    """可交互物品附上它的动作（作者写的 / 已有的），以及此刻对 person 能不能做。"""
    try:
        from ephemeral_action_dsl import load_actions_from_item
        from item_interact import action_options

        options = action_options(world, person, item["name"], load_actions_from_item(world, item["name"]))
    except Exception:
        options = []
    return {**item, "actions": [{k: o[k] for k in ("id", "label", "available", "reason")} for o in options]}


def get_character_actions(world, person: str) -> Dict[str, Any]:
    state = _person_state(world, person)
    if state is None:
        return {"found": False, "name": person}

    loc = state.get("location")
    people_here = _people_at_location(world, loc, exclude=person) if loc else []
    all_ground = _items_at_location(world, loc) if loc else []
    pickable, interactables = _split_ground_items(all_ground)
    interactables = [_with_item_actions(world, person, it) for it in interactables]
    adjacent = _adjacent_locations(world, loc) if loc else []
    locked = _locked_exits(world, loc) if loc else []

    actions = _build_action_entries(world, person, state)
    available_count = sum(1 for a in actions if a["available"])

    return {
        "found": True,
        "character": state,
        "context": {
            "adjacent_locations": adjacent,
            "locked_exits": locked,
            "people_here": people_here,
            "items_here": [x["name"] for x in pickable],
            "items_here_detail": pickable,
            "interactables_here": interactables,
            # Compatibility: all ground entities (including doors)
            "ground_all_detail": all_ground,
        },
        "actions": actions,
        "available_action_count": available_count,
    }


def world_view(world, viewer: Optional[str]) -> Dict[str, Any]:
    """无缝世界的全貌（世界格子坐标）：地形、各地点的地、地上的东西、所有人站在哪。"""
    from spatial import person_cell, region_areas, region_shapes, shape_rows, terrain_of
    from rpg_content import gather_options, gather_node_kinds

    terrain = terrain_of(world)
    areas = region_areas(world)
    node_kinds = gather_node_kinds()
    try:
        from spatial import place_doors

        place_doors(world, areas)  # 门要在门洞里（老存档 / 手摆的世界也对得上）
    except Exception:  # noqa: BLE001
        pass
    shapes = region_shapes(world, areas)
    # 谁控制这块地（势力；地图按它上色）
    controlled = {
        r["n"]: r["c"]
        for r in world.run_query("MATCH (l:Location) WHERE l.controlled_by IS NOT NULL RETURN l.name AS n, l.controlled_by AS c") or []
    }
    regions = []
    items: List[Dict[str, Any]] = []
    owners = {
        r["i"]: r["p"]
        for r in world.run_query("MATCH (p:Person)-[:OWNS]->(i:Item) RETURN i.name AS i, p.name AS p") or []
    }
    for name, (ax, ay, aw, ah) in sorted(areas.items()):
        info = get_location_info(world, name) or {}
        mid = terrain.anchor(name) if terrain else None
        regions.append({
            "name": name, "x": ax, "y": ay, "w": aw, "h": ah,
            # 这个地点自己的地：每行一串 '#'（地）/ '.'（不是：墙、别的地点、嵌在里面的房子）
            "rows": shape_rows(shapes.get(name, set()), (ax, ay, aw, ah)),
            "description": info.get("description") or "",
            "tags": info.get("tags") or "",
            "indoor": bool(terrain and name in terrain.indoor),
            "parent": (terrain.parents.get(name, "") if terrain else ""),
            "controlled_by": controlled.get(name) or "",
            # 标签 / 走过去的落脚处：地点中间的一格
            "cx": mid[0] if mid else None,
            "cy": mid[1] if mid else None,
        })
        for it in _items_at_location(world, name):
            if it.get("x") is None or it.get("y") is None:
                continue
            entry = {k: it.get(k) for k in ("name", "item_kind", "portable", "locked", "description", "w", "h", "container")}
            # 工地还缺什么（"3 log, 2 stone"）、采集点还剩多少
            entry["needs"] = ", ".join(it.get("needs") or [])
            if it.get("stock") is not None:
                entry["stock"] = int(float(it.get("stock") or 0))
            entry.update(region=name, x=ax + int(it["x"]), y=ay + int(it["y"]))
            entry["owner"] = owners.get(it["name"], "")  # 谁的东西（"" = 没主，谁捡归谁）
            if _is_interactable_item(it) and viewer:
                entry["actions"] = _with_item_actions(world, viewer, it)["actions"]
            if viewer and str(it.get("item_kind") or "").lower() in node_kinds:
                # 采集点：采集动作（砍、采、钓……）和作者写的动作并列
                entry["actions"] = list(entry.get("actions") or []) + gather_options(world, viewer, it["name"])
            items.append(entry)
    persons = []
    from combat import hostilities

    characters = list_characters(world)
    # 这个人为什么把看的人当敌人（没有 = 不是敌人）：一次算完所有人
    against_viewer = hostilities(world, [(c["name"], viewer) for c in characters]) if viewer else {}
    for c in characters:
        cell = person_cell(world, c["name"])
        why = against_viewer.get((c["name"], viewer))
        persons.append({**c, "x": cell[0] if cell else None, "y": cell[1] if cell else None,
                        "hostile": why["label"] if why else "", "hostile_why": why["text"] if why else ""})
    if terrain is not None:
        width, height = terrain.width, terrain.height
        # 整张地形的格子种类：'.' 室外地 ',' 室内地板 '+' 门洞 '#' 墙 '%' 篱笆 '~' 水 ' ' 荒野
        tiles = terrain.kind_rows()
        decor = list(terrain.decor)
    else:
        width = max((x + w for x, _, w, _ in areas.values()), default=0)
        height = max((y + h for _, y, _, h in areas.values()), default=0)
        tiles = []
        decor = []
    # decor：装饰层（土路、石板、麦田……只管好看），和 tiles 一样每行一串
    # art_version：这个世界有美术贴图（Tiled 画的，GET /api/art）；变了客户端就重新取
    art = world.run_query("MATCH (a:TileArt {name: 'world'}) RETURN a.version AS v LIMIT 1") or []
    return {"width": width, "height": height, "regions": regions, "items": items, "persons": persons,
            "tiles": tiles, "decor": decor, "art_version": str(art[0]["v"] or "") if art else "",
            "can_accuse": _can_accuse(world, viewer)}


def _can_accuse(world, viewer: str) -> bool:
    """看的人在查案、案子还没结（manor 包的 accuse 动作）：点人时菜单里多一项「指认」。"""
    from content import get_content

    if not viewer or "accuse" not in get_content().actions:
        return False
    return bool(world.run_query(
        "MATCH (p:Person {name: $n}) WHERE p.detective AND NOT coalesce(p.case_solved, false) RETURN 1 AS ok", n=viewer))


def get_play_state(world) -> Dict[str, Any]:
    """Fetch full play state in one call."""
    player = get_player(world)
    if player is None:
        return {
            "found": False,
            "message": "No player character in the current world. Load a template world, or create an event with the Director.",
            "map": list_locations_graph(world),
        }

    name = player["name"]
    loc = player.get("location")
    actions_data = get_character_actions(world, name)
    context = actions_data.get("context") or {}
    loc_info = get_location_info(world, loc) if loc else None
    quests = []
    try:
        # Only the player's own quests: the world's goals, favors / trials the player was asked to do,
        # and questlines the player has come across. Dormant questlines and favors between NPCs stay hidden.
        qrows = world.run_query(
            """
            MATCH (q:Quest)
            WHERE NOT coalesce(q.state, '') IN ['dormant', 'closed']
              AND (NOT coalesce(q.kind, '') IN ['favor', 'trial'] OR coalesce(q.helper, '') = $me)
            RETURN q.name AS name,
                   coalesce(q.description, '') AS description,
                   coalesce(q.stage, '') AS stage,
                   coalesce(q.state, '') AS state,
                   coalesce(q.objective, '') AS objective
            ORDER BY name
            """,
            me=name,
        )
        quests = [
            {
                "name": r["name"],
                "description": r.get("description") or "",
                "stage": r.get("stage") or "",
                "state": r.get("state") or "",
                "objective": r.get("objective") or "",
            }
            for r in qrows
            if r.get("name")
        ]
    except Exception:
        quests = []

    known_clues = _player_known_clues(world, name)
    try:
        from group_views import cards

        faction_rows = cards(world, name)
    except Exception:
        faction_rows = []
    try:
        from group_views import chronicle

        faction_chronicle = chronicle(world, 8)
    except Exception:
        faction_chronicle = []
    try:
        from prolog_engine import atom
        from rulebook import ask

        # 内容包规则给的面板（规则 panel/3 给的），名字 → 内容。
        # 一张一张问：某张面板的规则出错只丢那一张（错误打到服务器终端），不会让整行面板消失
        panels = {}
        names = ask(world, "Ns", "findall(N, clause(panel(_, N, _), _), Ns0), sort(Ns0, Ns)")
        for n in (names[0] if names else []):
            if not isinstance(n, str):
                continue
            try:
                for card in ask(world, "C", f"once(panel({atom(name)}, {atom(n)}, C))"):
                    panels.setdefault(n, card)
            except Exception as e:  # noqa: BLE001
                print(f"[PANEL] {n}: {e}")
        economy = panels.get("economy") or {}
    except Exception as e:  # noqa: BLE001
        print(f"[PANEL] {e}")
        panels, economy = {}, {}
    containers = containers_at_location(world, loc) if loc else []
    people = [p for p in (context.get("people_here") or []) if p.get("name")]
    person_items = {p["name"]: held_item_details(world, p["name"]) for p in people}
    # 拿走箱子里 / 尸体上的东西之前，规则怎么说（算不算偷、谁会翻脸）：附在每件东西上
    takes = [("take_out", it["name"], box["name"]) for box in containers if not box["locked"] for it in box["items"]]
    takes += [("loot", it["name"], p["name"]) for p in people if not p.get("alive", True)
              for it in person_items.get(p["name"], [])]
    told = taking_forecasts(world, name, loc, takes)
    for it in [x for box in containers for x in box["items"]] + [x for items in person_items.values() for x in items]:
        if it["name"] in told:
            it.update(told[it["name"]])

    inventory_detail = held_item_details(world, name)
    seen_world = world_view(world, name)
    # 写着字的东西（信、书、告示）：没读过的能读，读过的看得到写了什么
    here_items = list(context.get("items_here_detail") or []) + list(context.get("interactables_here") or [])
    with_writing = (inventory_detail + here_items + seen_world["items"]
                    + [x for box in containers for x in box["items"]] + [x for items in person_items.values() for x in items])
    try:
        from knowledge import writings

        written = writings(world, name, [it["name"] for it in with_writing])
    except Exception as e:  # noqa: BLE001  查不了只是少了「阅读」，不挡着出 play state
        print(f"[WARN] writings: {e}")
        written = {}
    for it in with_writing:
        it.update(written.get(it["name"], {}))

    return {
        "found": True,
        "player": player,
        "current_location": loc_info or {"name": loc, "description": "", "tags": ""},
        "adjacent": context.get("adjacent_locations") or [],
        "locked_exits": context.get("locked_exits") or [],
        "here": {
            "persons": context.get("people_here") or [],
            "items": context.get("items_here_detail")
            or [{"name": n} for n in (context.get("items_here") or [])],
            "interactables": context.get("interactables_here") or [],
        },
        "inventory": player.get("held_items") or [],
        # 身上东西的详情（类别 / 价值 / 主人），容器面板和背包用
        "inventory_detail": inventory_detail,
        # 这里的容器和里面装的东西（放入 put_in / 取出 take_out）
        "containers": containers,
        # 这里的人身上带着什么（送 give / 买 buy / 搜尸体 loot）
        "person_items": person_items,
        "use_on_by_target": _use_on_catalog_safe(),
        "known_clues": known_clues,
        "available_actions": [
            a for a in (actions_data.get("actions") or []) if a.get("available")
        ],
        "all_actions": actions_data.get("actions") or [],
        "quests": quests,
        "factions": faction_rows,
        "faction_chronicle": faction_chronicle,
        "economy": economy,
        "panels": panels,
        "map": list_locations_graph(world),
        "world": seen_world,
        "simulation": _play_simulation_snapshot(world),
        "characters": list_characters(world),
    }


def _player_known_clues(world, person: str) -> List[Dict[str, Any]]:
    """What the player knows (facts first, then rumors), for the clues panel."""
    try:
        from knowledge import facts_of

        known = facts_of(world, person)
    except Exception:
        return []
    return [
        {"kind": k, "name": f["name"], "text": f.get("text") or "",
         "secret_level": int(f.get("secret_level") or 0) if k == "fact" else 0}
        for k in ("fact", "rumor") for f in known if f["kind"] == k
    ]


def _use_on_catalog_safe() -> Dict[str, Any]:
    try:
        from world_interactions import use_on_catalog

        return use_on_catalog()
    except Exception:
        return {}


def _play_simulation_snapshot(world) -> Dict[str, Any]:
    """NPC activity summary for the play page."""
    try:
        from world_simulator import get_world_simulator

        sim = get_world_simulator()
        loop = sim._game_loop  # noqa: SLF001
        return {
            "sim_time": sim.sim_time,
            # 世界停表的原因（和玩家聊着天、等玩家做选择）；"" = 照常走
            "held": loop.time_held() if loop is not None else "",
            "tick": sim.tick_count,
            "clock": _clock_safe(sim.sim_time),
            "npc_activity": sim.npc_activity_summary(world),
            "chronicle": sim.chronicle(limit=12),
            "conflicts": sim.conflicts(limit=8),
            "conversations": sim.conversations(limit=8),
            "mutters": sim.mutters(limit=8),
        }
    except Exception:
        return {"sim_time": 0, "tick": 0, "clock": _clock_safe(0.0), "npc_activity": []}


def _clock_safe(sim_time: float) -> Dict[str, Any]:
    try:
        from routine import clock_info

        return clock_info(float(sim_time or 0.0))
    except Exception:
        return {}
