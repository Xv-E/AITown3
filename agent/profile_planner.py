"""
根据角色人设（personality / background / values）做规则化目标选择。

LLM 不可用时的回退；不变的动机写在人设里，不单独依赖 parent_goal。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from agent_profile import AgentProfile
    from neo4j_world import Neo4jWorld


def _text_hints(*parts: Optional[str]) -> str:
    return " ".join(p.lower() for p in parts if p)


def _goal_priorities(agent: "AgentProfile") -> List[str]:
    """根据人设（personality / background / values）排出目标类型优先级。"""
    blob = _text_hints(
        agent.personality,
        agent.background,
        ",".join(agent.values) if agent.values else "",
        agent.parent_goal,  # 兼容旧世界字段，新世界应为空
    )

    scores: Dict[str, int] = {
        "unlock": 0,
        "explore": 0,
        "social": 0,
        "collect": 0,
        "combat": 0,
    }

    # 背景里提到钥匙、门，不等于爱收集、爱开锁：这两样只看性格和看重什么
    nature = _text_hints(agent.personality, ",".join(agent.values) if agent.values else "", agent.parent_goal)

    explore_kw = ("explore", "探索", "visit", "unknown", "mystery", "秘密", "角落")
    social_kw = ("meet", "talk", "social", "friend", "information", "交谈", "结识", "信息")
    collect_kw = ("collect", "item", "gather", "pick", "收集", "物品", "钥匙", "装备", "key")
    unlock_kw = ("unlock", "door", "vault", "开门", "开锁", "门", "金库", "use it on")
    combat_kw = ("defeat", "fight", "enemy", "attack", "guard", "击败", "战斗", "敌人")

    for kw in explore_kw:
        if kw in blob:
            scores["explore"] += 2
    for kw in social_kw:
        if kw in blob:
            scores["social"] += 2
    for kw in collect_kw:
        if kw in nature:
            scores["collect"] += 2
    for kw in unlock_kw:
        if kw in nature:
            scores["unlock"] += 2
    for kw in combat_kw:
        if kw in blob:
            scores["combat"] += 2

    personality = (agent.personality or "").lower()
    if any(w in personality for w in ("curious", "explorer", "好奇", "冒险")):
        scores["explore"] += 3
    if any(w in personality for w in ("friendly", "social", "友善", "外向")):
        scores["social"] += 3
    if any(w in personality for w in ("greedy", "collector", "贪心", "囤积")):
        scores["collect"] += 3
    if any(w in personality for w in ("aggressive", "warrior", "brave", "好战", "勇敢")):
        scores["combat"] += 3
    if any(w in personality for w in ("focused", "practical", "practical", "专注")):
        scores["unlock"] += 2
        scores["collect"] += 1

    # 捡东西、开锁、打架要合性子才会随便去做：不然谁闲着都去捡，别人要用的钥匙就没了
    return sorted((k for k in scores if scores[k] or k in ("explore", "social")), key=lambda k: scores[k], reverse=True)


def _known_only(world: "Neo4jWorld", character: str, items: List[str]) -> List[str]:
    """这些东西里她知道在某个地方放着的：没见过、没听说过的不拿来当目标。"""
    from knowledge import load_knowledge

    k = load_knowledge(world, character)
    return [i for i in items if k.omniscient or (k.items.get(i) or (None, None))[0]]


def _heat(world: "Neo4jWorld", character: str) -> Dict[str, float]:
    """她知道的东西跟她眼下要弄清的那样东西多近（ambition.heat）。"""
    import ambition

    try:
        return ambition.heat(world, character)
    except Exception:  # noqa: BLE001
        return {}


def _pick_explore(world: "Neo4jWorld", character: str, *, prefer_unvisited: bool) -> Optional[Dict[str, Any]]:
    from knowledge import load_knowledge

    k = load_knowledge(world, character)
    locations = [loc for loc in world.list_entities("Location") or [] if k.omniscient or loc in k.places]
    rows = world.run_query(
        "MATCH (p:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS loc LIMIT 1",
        n=character,
    )
    cur = rows[0]["loc"] if rows else None
    rows2 = world.run_query(
        "MATCH (p:Person {name: $n})-[:VISITED]->(l:Location) RETURN l.name AS loc",
        n=character,
    )
    visited = {r["loc"] for r in rows2}
    unvisited = [loc for loc in locations if loc not in visited and loc != cur]
    # 闲逛只走开着的路：不为了逛一眼去找钥匙开门
    if cur:
        roads: Dict[str, List[str]] = {}
        for r in world.run_query("MATCH (a:Location)-[:ADJACENT_TO]-(b:Location) RETURN a.name AS a, b.name AS b") or []:
            roads.setdefault(r["a"], []).append(r["b"])
        near, todo = {cur}, [cur]
        while todo:
            new = [n for n in roads.get(todo.pop(), []) if n not in near]
            near.update(new)
            todo += new
        locations = [loc for loc in locations if loc in near]
        unvisited = [loc for loc in unvisited if loc in near]
    hot = _heat(world, character)
    if prefer_unvisited and unvisited:
        goal, pool = "Explore unknown location", sorted(unvisited, key=lambda x: -hot.get(f"Location:{x}", 0.0))
    elif locations:  # 都去过了：轮着逛，六个钟头换一处；已经在那儿就待着，不来回走
        ranked = sorted(locations, key=lambda x: -hot.get(f"Location:{x}", 0.0))
        goal, pool = "Go to location", [ranked[int(k.now // STROLL_EVERY) % len(ranked)]]
    else:
        return None
    return {
        "goal": goal,
        "target_entity": pool[0],
        "reason": f"Based on profile: {'explore unknown area' if goal.startswith('Explore') else 'go to location'} {pool[0]}",
        "priority": 0.9,
        "confidence": 0.75,
    }


STROLL_EVERY = 75.0  # 仿真秒（6 小时）：都去过了，隔这么久才换一处走走
SEEN_LATELY = 75.0  # 仿真秒（6 小时）：这么久没见的熟人才专程去告诉他新鲜事
TOPICS = 3  # 没别的事时，拿跟眼下的大目标最近的几样东西去问人


def _to_ask(world: "Neo4jWorld", character: str) -> List[str]:
    """闲着时想跟人打听的（leads 的对象），要紧的在前：她听说过的那件事（知识的标签，像「案发那晚」），
    再是跟大目标最近的几样。没有大目标就没有要打听的。"""
    import ambition
    import leads
    from content import get_content

    a = ambition.load(world, character)
    if not (ambition.running(a) or a.get("past")):
        return []
    hot = _heat(world, character)
    things = set(leads._names(get_content()).values())  # noqa: SLF001  一类东西不算一件事：不去问「房子」
    tags = world.run_query("MATCH (:Person {name: $n})-[:KNOWS]->(f:Fact) WHERE ('Fact:' + f.name) IN $hot "
                           "UNWIND coalesce(f.kinds, []) AS tag WITH DISTINCT tag WHERE NOT tag IN $things RETURN tag ORDER BY tag",
                           n=character, hot=[x for x in hot if x.startswith("Fact:")], things=sorted(things)) or []
    near = sorted((x for x in hot if x.startswith(("Person:", "Location:", "Item:")) and x != f"Person:{character}"),
                  key=lambda x: (-hot[x], x))[:TOPICS]
    return [leads.canon(r["tag"]) for r in tags] + [leads.node(x.split(":", 1)[1]) for x in near]


def _pick_social(world: "Neo4jWorld", character: str) -> Optional[Dict[str, Any]]:
    """有话要说才去找人：先问大目标里想弄清的事（没问过的人在前），再是去告诉他他不知道的。没有就不去打扰。"""
    import leads
    from knowledge import current_location, load_knowledge
    from talk_tags import _news

    k = load_knowledge(world, character)
    people = world.run_query(
        "MATCH (me:Person {name: $me})-[s:LAST_SAW]->(p:Person) WHERE coalesce(s.loc, '') <> '' AND coalesce(p.hp, 1) > 0 "
        "AND NOT coalesce(p.is_player, false) "
        "RETURN p.name AS n, s.loc AS loc, s.t AS t, "
        "[(me)-[e:EXPECTS]->(p) WHERE e.rel = 'asked' AND e.t > $since | e.kind] AS asked ORDER BY s.t, n",
        me=character, since=k.now - leads.ASK_AGAIN) or []
    subjects = _to_ask(world, character)
    left = [(len(r["asked"]), i, n, r["n"], x) for n, r in enumerate(people) for i, x in enumerate(subjects)
            if x not in r["asked"] and leads.said(x) != r["n"]]
    goal = {"goal": "Gain information", "priority": 0.8, "confidence": 0.7}
    if left:
        *_, who, about = min(left)
        return {**goal, "target_entity": who, "about": about, "topic": f"anything about {leads.said(about)}",
                "reason": f"Based on profile: {who} may know something about {leads.said(about)}"}
    here = current_location(world, character) or ""
    for r in people:
        if r["t"] <= k.now - SEEN_LATELY and _news(world, character, r["n"], k, load_knowledge(world, r["n"]), here, ""):
            return {**goal, "target_entity": r["n"], "reason": f"Based on profile: has news for {r['n']}"}
    return None


def _pick_collect(world: "Neo4jWorld", character: str) -> Optional[Dict[str, Any]]:
    rows = world.run_query(
        """
        MATCH (i:Item)-[:LOCATED_AT]->(:Location)
        WHERE NOT (:Person)-[:HAS_ITEM]->(i)
          AND coalesce(i.item_kind, '') <> 'door'
          AND coalesce(i.portable, true) <> false
        RETURN i.name AS name ORDER BY name
        """
    )
    pickable = _known_only(world, character, [r["name"] for r in rows if r.get("name")])
    if not pickable:
        return None
    return {
        "goal": "Collect item",
        "target_entity": pickable[0],
        "reason": f"Based on profile: collect item {pickable[0]}",
        "priority": 0.75,
        "confidence": 0.65,
    }


def _pick_unlock(world: "Neo4jWorld", character: str) -> Optional[Dict[str, Any]]:
    """持有匹配工具时优先 Use item on；否则先去捡工具（来自世界临时交互）。"""
    try:
        from world_interactions import list_interactions
    except Exception:
        list_interactions = None  # type: ignore

    candidates: List[Dict[str, Any]] = []
    if list_interactions is not None:
        held_rows = world.run_query(
            """
            MATCH (p:Person {name: $c})-[:HAS_ITEM]->(i:Item)
            RETURN i.name AS n
            """,
            c=character,
        )
        held = {r["n"] for r in held_rows if r.get("n")}
        for inter in list_interactions():
            door = inter.target
            key = inter.tool
            rows = world.run_query(
                """
                MATCH (d:Item {name: $d})
                RETURN coalesce(d.locked, false) AS locked,
                       coalesce(d.item_kind, '') AS kind
                LIMIT 1
                """,
                d=door,
            )
            if not rows:
                continue
            if rows[0].get("kind") == "door" and not rows[0].get("locked"):
                continue
            candidates.append({"door": door, "key": key, "held": key in held})
    else:
        rows = world.run_query(
            """
            MATCH (d:Item)
            WHERE coalesce(d.item_kind, '') = 'door' AND coalesce(d.locked, false) = true
            OPTIONAL MATCH (p:Person {name: $c})-[:HAS_ITEM]->(k:Item {name: d.key_item})
            RETURN d.name AS door, d.key_item AS key, k.name AS held
            ORDER BY door
            """,
            c=character,
        )
        for r in rows:
            if r.get("door") and r.get("key"):
                candidates.append({
                    "door": r["door"],
                    "key": r["key"],
                    "held": bool(r.get("held")),
                })

    for r in candidates:
        if r.get("held"):
            return {
                "goal": "Use item on",
                "target_entity": r["door"],
                "reason": f"Based on profile: use {r['key']} on {r['door']}",
                "priority": 0.95,
                "confidence": 0.85,
            }
    for r in candidates:
        key = r.get("key")
        if not key:
            continue
        on_ground = world.run_query(
            """
            MATCH (i:Item {name: $k})-[:LOCATED_AT]->(:Location)
            WHERE NOT (:Person)-[:HAS_ITEM]->(i)
            RETURN i.name AS n LIMIT 1
            """,
            k=key,
        )
        if on_ground and _known_only(world, character, [key]):
            return {
                "goal": "Collect item",
                "target_entity": key,
                "reason": f"Based on profile: collect {key} first",
                "priority": 0.92,
                "confidence": 0.8,
            }
    return None


def _pick_combat(world: "Neo4jWorld", character: str) -> Optional[Dict[str, Any]]:
    rows = world.run_query(
        """
        MATCH (p:Person {name: $n})-[:LOCATED_AT]->(l:Location)<-[:LOCATED_AT]-(e:Person)
        WHERE e.name <> $n AND coalesce(e.hp, 0) > 0 AND coalesce(e.invisible, false) = false
        RETURN e.name AS name, coalesce(e.power_level, 0) AS pl
        ORDER BY pl
        LIMIT 1
        """,
        n=character,
    )
    if rows and rows[0].get("name"):
        target = rows[0]["name"]
        return {
            "goal": "Defeat enemy",
            "target_entity": target,
            "reason": f"Based on profile: defeat enemy {target}",
            "priority": 0.85,
            "confidence": 0.6,
        }
    persons = [p for p in (world.list_entities("Person") or []) if p != character]
    if not persons:
        return None
    return {
        "goal": "Defeat enemy",
        "target_entity": persons[0],
        "reason": f"Based on profile: challenge {persons[0]}",
        "priority": 0.7,
        "confidence": 0.5,
    }


_PICKERS = {
    "unlock": _pick_unlock,
    "explore": lambda w, c: _pick_explore(w, c, prefer_unvisited=True),
    "social": _pick_social,
    "collect": _pick_collect,
    "combat": _pick_combat,
}


def profile_aware_pick_goal(world: "Neo4jWorld", agent: "AgentProfile") -> Dict[str, Any]:
    """根据 AgentProfile 设定选择下一个目标。"""
    # 锁着的门：爱开锁的人才会闲着去开、去捡钥匙；别人要过那扇门时自然会去开（自己的打算）
    kinds = _goal_priorities(agent)
    unlock_first = _pick_unlock(world, agent.name) if "unlock" in kinds else None
    if unlock_first:
        return unlock_first
    stroll = None
    for kind in kinds:
        if kind == "unlock":
            continue
        picker = _PICKERS.get(kind)
        if picker is None:
            continue
        result = picker(world, agent.name)
        if result and kind == "explore" and result["goal"] == "Go to location":
            stroll = result  # 没有新地方了，只是走走：先看有没有别的事
        elif result:
            return result
    if stroll:
        return stroll

    return {  # 没有合性子的事：待在原地
        "goal": "Go to location",
        "target_entity": getattr(agent, "location", None),
        "reason": "Based on profile: nothing in particular to do",
        "priority": 0.5,
        "confidence": 0.5,
    }
