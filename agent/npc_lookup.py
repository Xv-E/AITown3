"""
NPC 说话前查东西的只读工具（NPC_TOOLS=1，dialogue_service._invoke_dialogue_agentic）。

全部只读，而且只查「这个人会知道的」：
  - 眼前（所在地点、在场的人、他们手上看得见的东西）总是知道；
  - 别处的东西按信念（SAW）走，belief 模式下看不到真相；omniscient 模式才看真实位置；
  - 事实 / 传闻只列她自己知道的，并标出对眼前这人能不能说（秘密等级 vs 信任）；
  - 记忆只搜她自己的。
检索范围复用 local_subgraph，开销只随身边的密度增长。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from tool_loop import Tool, _params


def _rows(world, query: str, **params) -> List[Dict[str, Any]]:
    try:
        return world.run_query(query, **params) or []
    except Exception:  # noqa: BLE001
        return []


def _is_player(world, name: str) -> bool:
    rows = _rows(
        world,
        "MATCH (p:Person {name: $n}) RETURN coalesce(p.is_player, false) AS ip, coalesce(p.role, '') AS role",
        n=name,
    )
    return bool(rows) and (bool(rows[0].get("ip")) or rows[0].get("role") == "player")


def _here(world, me: str) -> str:
    rows = _rows(world, "MATCH (:Person {name: $me})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1", me=me)
    return rows[0]["l"] if rows else ""


def _label(r: Dict[str, Any]) -> str:
    kind = r.get("archetype") or r.get("kind")
    return f"{r['name']} ({kind})" if kind and str(kind).lower() != str(r["name"]).lower() else str(r["name"])


def build_npc_tools(world, me: str, other: str = "", *, memory=None, location: str = "",
                    include: Optional[List[str]] = None) -> List[Tool]:
    """me 的工具箱。include：只要其中几样（None = 全部对话用工具）。"""
    from knowledge import knowledge_mode
    from local_subgraph import local_subgraph, norm

    loc = location or _here(world, me)
    omniscient = knowledge_mode() == "omniscient"

    def look_around() -> str:
        if not loc:
            return "You don't know where you are."
        people = _rows(
            world,
            """
            MATCH (p:Person)-[:LOCATED_AT]->(:Location {name: $loc}) WHERE p.name <> $me
            RETURN p.name AS name, coalesce(p.doing, '') AS doing LIMIT 20
            """,
            loc=loc, me=me,
        )
        items = _rows(
            world,
            """
            MATCH (i:Item)-[:LOCATED_AT]->(:Location {name: $loc})
            RETURN i.name AS name, nullif(i.archetype, '') AS archetype, nullif(i.item_kind, '') AS kind
            LIMIT 30
            """,
            loc=loc,
        )
        exits = _rows(
            world,
            "MATCH (:Location {name: $loc})-[:ADJACENT_TO]-(m:Location) RETURN DISTINCT m.name AS n ORDER BY n LIMIT 20",
            loc=loc,
        )
        lines = [f"You are at {loc}."]
        lines.append("People here: " + (", ".join(
            p["name"] + (f" ({p['doing']})" if p.get("doing") else "") for p in people) or "nobody else"))
        lines.append("Things here: " + (", ".join(_label(i) for i in items) or "nothing notable"))
        lines.append("Exits: " + (", ".join(e["n"] for e in exits) or "none"))
        return "\n".join(lines)

    def inventory(person: str = "") -> str:
        who = (person or me).strip()
        if who != me:
            same = _rows(
                world,
                "MATCH (:Person {name: $a})-[:LOCATED_AT]->(l:Location)<-[:LOCATED_AT]-(:Person {name: $b}) RETURN l.name AS l",
                a=me, b=who,
            )
            if not same:
                return f"{who} isn't here; you can't see what they carry."
        rows = _rows(
            world,
            """
            MATCH (:Person {name: $p})-[:HAS_ITEM]->(i:Item) WHERE coalesce(i.item_kind, '') <> 'cash'
            RETURN i.name AS name, nullif(i.archetype, '') AS archetype, nullif(i.item_kind, '') AS kind LIMIT 30
            """,
            p=who,
        )
        import money as _money

        cash = _money.have(world, who) if who == me else 0
        rows = [r for r in rows if r.get("kind") != _money.KIND]
        owner = "You carry" if who == me else f"{who} carries"
        items = ", ".join(_label(r) for r in rows) or "nothing"
        money = f"; {_money.text(cash)}" if cash else ""
        return f"{owner}: {items}{money}."

    def _known_places() -> List[str]:
        rows = _rows(world, "MATCH (:Person {name: $me})-[:KNOWS_PLACE]->(l:Location) RETURN l.name AS n", me=me)
        return sorted({r["n"] for r in rows if r.get("n")} | ({loc} if loc else set()))

    def _where_place(thing: str) -> str:
        """地点：知道的话给出路线（belief 模式只走知道的地点）。"""
        key = norm(thing.replace("the ", ""))
        if omniscient:
            rows = _rows(world, "MATCH (l:Location) WHERE toLower(l.name) = $t RETURN l.name AS n LIMIT 1",
                         t=thing.strip().lower().removeprefix("the "))
            target = rows[0]["n"] if rows else None
            known: Optional[List[str]] = None
        else:
            known = _known_places()
            target = next((p for p in known if norm(p) == key), None)
            if target is None:
                # 真有这个地点但她不知道；不是地点就交给人 / 物品去查
                exists = _rows(world, "MATCH (l:Location) WHERE toLower(l.name) = $t RETURN l.name AS n LIMIT 1",
                               t=thing.strip().lower().removeprefix("the "))
                return f"{exists[0]['n']} is a place you've never been and don't know the way to." if exists else ""
        if not target:
            return ""
        if target == loc:
            return f"You are at {target} right now."
        if not loc:
            return f"{target} is a place you know."
        route = _route(loc, target, known)
        if route:
            return f"{target}: the way from here is " + " -> ".join(route) + "."
        return f"{target} is a place you know, but you don't know a way there from {loc}."

    def _route(start: str, goal: str, known: Optional[List[str]]) -> List[str]:
        """BFS。belief 模式只取知道的地点之间的边（小集合）；omniscient 用库里的 shortestPath。"""
        if known is None:
            rows = _rows(
                world,
                """
                MATCH p = shortestPath((a:Location {name: $a})-[:ADJACENT_TO*..12]-(b:Location {name: $b}))
                RETURN [n IN nodes(p) | n.name] AS route
                """,
                a=start, b=goal,
            )
            return list(rows[0]["route"]) if rows and rows[0].get("route") else []
        edges = _rows(
            world,
            """
            MATCH (a:Location)-[:ADJACENT_TO]-(b:Location) WHERE a.name IN $known AND b.name IN $known
            RETURN a.name AS a, b.name AS b
            """,
            known=known,
        )
        nbrs: Dict[str, List[str]] = {}
        for e in edges:
            nbrs.setdefault(e["a"], []).append(e["b"])
        prev: Dict[str, Optional[str]] = {start: None}
        queue = [start]
        while queue:
            cur = queue.pop(0)
            if cur == goal:
                path = [cur]
                while prev[path[-1]] is not None:
                    path.append(prev[path[-1]])  # type: ignore[arg-type]
                return list(reversed(path))
            for n in sorted(nbrs.get(cur, [])):
                if n not in prev:
                    prev[n] = cur
                    queue.append(n)
        return []

    def _where_person(thing: str) -> str:
        rows = _rows(
            world,
            "MATCH (p:Person) WHERE toLower(p.name) = $t OPTIONAL MATCH (p)-[:LOCATED_AT]->(l:Location) "
            "RETURN p.name AS n, l.name AS l LIMIT 1",
            t=thing.strip().lower(),
        )
        if not rows:
            return ""
        r = rows[0]
        if r.get("l") and r["l"] == loc:
            return f"{r['n']} is here with you at {loc}."
        if omniscient and r.get("l"):
            return f"{r['n']} is at {r['l']}."
        return f"You're not sure where {r['n']} is right now."

    def where_is(thing: str) -> str:
        key = norm(thing)
        if not key:
            return "Say what you're looking for."
        place = _where_place(thing)
        if place:
            return place
        person = _where_person(thing)
        if person:
            return person
        if omniscient:
            rows = _rows(
                world,
                """
                MATCH (i:Item) WHERE toLower(i.name) = $t OR toLower(i.archetype) = $t OR toLower(i.item_kind) = $t
                OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location)
                OPTIONAL MATCH (h:Person)-[:HAS_ITEM]->(i)
                RETURN i.name AS name, l.name AS loc, h.name AS holder LIMIT 8
                """,
                t=thing.strip().lower(),
            )
        else:
            rows = _rows(
                world,
                """
                MATCH (:Person {name: $me})-[s:SAW]->(i:Item)
                RETURN i.name AS name, nullif(i.archetype, '') AS archetype, nullif(i.item_kind, '') AS kind,
                       s.loc AS loc, s.holder AS holder LIMIT 60
                """,
                me=me,
            )
            rows = [r for r in rows if key in {norm(r.get("name")), norm(r.get("archetype")), norm(r.get("kind"))}]
        mine = _rows(
            world,
            """
            MATCH (:Person {name: $me})-[:HAS_ITEM]->(i:Item)
            WHERE toLower(i.name) = $t OR toLower(i.archetype) = $t OR toLower(i.item_kind) = $t
            RETURN i.name AS name LIMIT 3
            """,
            me=me, t=thing.strip().lower(),
        )
        out = [f"You have {r['name']} yourself." for r in mine]
        for r in rows[:6]:
            where = f"held by {r['holder']}" if r.get("holder") else f"at {r.get('loc') or 'somewhere unknown'}"
            out.append(f"{r['name']}: {where}" + ("" if omniscient else " (last you knew)"))
        return "\n".join(out) or f"You don't know of any {thing} anywhere."

    def check_item(name: str) -> str:
        sg = local_subgraph(world, me, other, loc)
        label = sg.option_for(name)
        rows = _rows(
            world,
            """
            MATCH (i:Item) WHERE toLower(i.name) = $t OR toLower(i.archetype) = $t OR toLower(i.item_kind) = $t
            RETURN i.name AS name, coalesce(i.description, '') AS d, coalesce(i.portable, true) AS portable,
                   nullif(i.archetype, '') AS archetype, nullif(i.item_kind, '') AS kind LIMIT 1
            """,
            t=name.strip().lower(),
        )
        if not sg.allows(name):
            return (f"You know of no {name} around here. Don't ask anyone for it or talk as if it exists. "
                    f"Things within reach: {', '.join(sg.options()) or 'nothing'}.")
        if not rows:
            return f"{name}: within reach."
        r = rows[0]
        bits = [_label(r), "can be carried" if r.get("portable") else "fixed in place"]
        if label:
            bits.append("someone could bring it to you")
        if r.get("d"):
            bits.append(str(r["d"])[:200])
        return "; ".join(bits)

    def recall(query: str) -> str:
        if memory is None:
            return "You can't recall anything specific."
        try:
            hits = memory.search(me, query, top_k=4) or []
        except Exception as e:  # noqa: BLE001
            return f"error: {e}"
        texts = [str(h.get("text") or "").strip() for h in hits if h.get("text")]
        return "\n".join(f"- {t[:200]}" for t in texts) or f"Nothing comes to mind about {query}."

    def what_i_know(topic: str = "") -> str:
        from npc_knowledge import Clue, can_reveal_clue, get_trust

        facts = _rows(
            world,
            """
            MATCH (:Person {name: $me})-[:KNOWS_FACT]->(f:Fact)
            RETURN f.name AS name, coalesce(f.text, f.name) AS text, coalesce(f.secret_level, 0) AS lvl LIMIT 40
            """,
            me=me,
        )
        rumors = _rows(
            world,
            "MATCH (:Person {name: $me})-[:BELIEVES]->(r:Rumor) RETURN coalesce(r.text, r.name) AS text LIMIT 20",
            me=me,
        )
        words = {w for w in re.findall(r"[a-z]{3,}", (topic or "").lower())}

        def relevant(text: str) -> bool:
            return not words or bool(words & set(re.findall(r"[a-z]{3,}", text.lower())))

        policy_rows = _rows(world, "MATCH (p:Person {name: $me}) RETURN coalesce(p.secret_policy, 'share_gossip') AS sp", me=me)
        policy = policy_rows[0]["sp"] if policy_rows else "share_gossip"
        trust = get_trust(world, me) if other and _is_player(world, other) else 5
        lines = []
        for f in facts:
            if not relevant(f["text"]):
                continue
            ok = can_reveal_clue(Clue("fact", f["name"], f["text"], int(f["lvl"] or 0)), trust=trust, secret_policy=policy)
            lines.append(f"- {f['text']}" + ("" if ok else f"  [keep this from {other or 'them'} for now]"))
        lines += [f"- (rumor) {r['text']}" for r in rumors if relevant(r["text"])]
        return "\n".join(lines[:10]) or f"You don't know anything about {topic or 'that'}."

    def relationship(person: str) -> str:
        who = person.strip()
        if not who or who == me:
            return "Name someone else."
        feel = _rows(
            world,
            """
            MATCH (a:Person {name: $me}), (b:Person {name: $who})
            OPTIONAL MATCH (a)-[r1:FEELS]->(b)
            OPTIONAL MATCH (b)-[r2:FEELS]->(a)
            RETURN coalesce(r1.value, 0) AS mine, coalesce(r1.reason, '') AS why,
                   coalesce(r2.value, 0) AS theirs, EXISTS { MATCH (a)-[:ALLY]->(b) } AS ally
            """,
            me=me, who=who,
        )
        if not feel:
            return f"You don't know anyone called {who}."
        f = feel[0]
        lines = [f"You feel {int(round(float(f['mine'] or 0))):+d}/10 about {who}" + (f" ({f['why']})" if f.get("why") else "") + "."]
        if f.get("ally"):
            lines.append(f"{who} is your ally.")
        if _is_player(world, who):
            from npc_knowledge import get_trust

            lines.append(f"Your trust toward {who}: {get_trust(world, me)}.")
        try:
            from prolog_engine import atom
            from rulebook import ask

            rows = ask(world, "[L, R]", f"attitude({atom(me)}, {atom(who)}, S, R), attitude_label(S, L)")
            if rows:
                label, reasons = rows[0]
                lines.append(f"Faction-wise you lean {label} ({', '.join(map(str, reasons or [])) or 'no ties'}).")
        except Exception:  # noqa: BLE001
            pass
        return "\n".join(lines)

    def my_quests() -> str:
        from inner_life import open_favors

        rows = _rows(
            world,
            """
            MATCH (:Person {name: $me})-[rel:GIVES_QUEST|ACCEPTED_QUEST]->(q:Quest)
            WHERE toLower(coalesce(q.state, 'active')) = 'active'
            RETURN q.name AS name, type(rel) AS rel, coalesce(q.objective, q.description, '') AS what LIMIT 10
            """,
            me=me,
        )
        lines = [f"- {'You asked for' if r['rel'] == 'GIVES_QUEST' else 'You took on'}: {r['what'] or r['name']}"
                 for r in rows]
        for f in open_favors(world, me):
            line = f"- favor: {f['giver']} asked {f['helper']} for {f['item']}"
            if line not in lines:
                lines.append(line)
        return "\n".join(lines) or "Nothing outstanding."

    tools = [
        Tool("look_around", "See where you are: who is here, what is lying around, and the exits.", _params(), look_around),
        Tool("inventory", "What you (or someone standing here with you) are carrying.",
             _params({"person": "whose belongings; leave empty for yourself"}, required=[]), inventory),
        Tool("where_is", "Where a thing, place or person is, as far as you know (items: last place you saw them; places: the way there).",
             _params({"thing": "item name or kind, a place, or a person"}), where_is),
        Tool("check_item", "Check whether a thing exists within your reach before mentioning or asking for it.",
             _params({"name": "item name or kind"}), check_item),
        Tool("recall", "Search your own memories (what happened, what people told you).",
             _params({"query": "what to remember, in a few words"}), recall),
        Tool("what_i_know", "Facts and rumours you know about a topic, and which ones to keep to yourself.",
             _params({"topic": "a few words; empty for everything"}, required=[]), what_i_know),
        Tool("relationship", "How you feel about a person, alliances and faction leanings.",
             _params({"person": "their name"}), relationship),
        Tool("my_quests", "Favors and tasks you have asked for or taken on.", _params(), my_quests),
    ]
    if include is not None:
        tools = [t for t in tools if t.name in include]
    return tools


TOOL_HINT = (
    "You can call tools to check things before you answer (what you carry, whether something exists, "
    "what you remember, how you feel about someone). Look up only what this reply needs; usually one or two "
    "calls or none. Never mention or ask for a thing check_item says is not around. "
    "When done, reply with the JSON only."
)
