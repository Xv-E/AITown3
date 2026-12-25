"""做法：世界里特有的动作也是图里的实体（:Method），写明前提和结果，别人能引用它来问、来教。

  (:Method {name, label, act, tool, on, by})-[:CHANGES {prop, value}]->(:Item)      结果：做完谁的哪个属性变成什么
  (:Method)-[:REQUIRES {as: 'tool' | 'at'}]->(:Item)                               前提：手上要有它 / 要在它旁边

结果只有"哪个属性变成什么"一种写法：打开、点燃、修好都是它，不另立关系。做东西的动作是 :Recipe（knowledge.py），
前提和结果是类别，写在属性里。走路、拿东西这种人人会的不收。

不用手写：从物品的 effects_on × accepts_from、script.actions、原型（世界里还没有的东西，如没做出来的星灯）推出来。
只是索引：门到底开没开、能不能做，还是由动作本身的前提和效果说了算。

知识（Fact）跟图对上：一句话里同时提到了某个做法的工具和它改变的东西，就是在说这个做法，(:Fact)-[:TELLS]->(:Method)；
同时提到一样东西和它所在的地方（拿着它的人），就把这个位置抄一份在 Fact.places 上。抄的是当时的样子：
村民只看得到自己知道的那条知识，看不到图里的实情；东西后来挪走了，这份就过时了。传言（rumor）不对：可能是假的。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

MANY = 3  # 同一类东西多过这么多件：说的是这一类，不是某一件在哪

Method = Dict[str, Any]


def _results(ops: Iterable[Any], target: str) -> List[Dict[str, Any]]:
    """这些效果改了谁的哪个属性：[{x, prop, value}]；一加一减的只记往哪边变。"""
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for op in ops or []:
        if not isinstance(op, dict) or op.get("op") not in ("set_prop", "add_prop") or not op.get("prop"):
            continue
        if str(op.get("label") or "Item") != "Item":
            continue
        x = str(op.get("entity") or "")
        x = target if x in ("@target", "@item", "") else x
        if x.startswith("@"):
            continue
        value = op.get("value")
        if op["op"] == "add_prop":
            try:
                value = "more" if float(op.get("delta") or 0) > 0 else "less"
            except (TypeError, ValueError):
                continue
        if isinstance(value, (bool, int, float, str)):
            out[(x, str(op["prop"]))] = {"x": x, "prop": str(op["prop"]), "value": value}
    return list(out.values())


def derive(world: Any) -> List[Method]:
    """从物品数据推出世界里特有的做法。只读。"""
    from content import get_content
    from item_scripts import parse_script
    from world_interactions import _parse_json_field, _tool_accepted, expand_target, normalize_effect

    rows = world.run_query(
        "MATCH (i:Item) RETURN i.name AS n, toLower(coalesce(i.item_kind, '')) AS k, i.effects_on AS e, "
        "i.accepts_from AS a, coalesce(i.key_item, '') AS key, i.script AS s ORDER BY n") or []
    kinds = {str(r["n"]): str(r["k"]) for r in rows}
    accepts = {str(r["n"]): [str(x) for x in _parse_json_field(r["a"]) or []] or ([r["key"]] if r["key"] else [])
               for r in rows}
    out: Dict[str, Method] = {}

    def use(tool: str, kind: str, raw: Any) -> None:
        for e in raw if isinstance(raw, list) else []:
            if not isinstance(e, dict):
                continue
            e = normalize_effect(e)
            for on in expand_target(str(e.get("target") or ""), kinds):
                if not _tool_accepted(tool, accepts.get(on) or [], tool_kind=kind):
                    continue
                named = bool(tool) and tool in accepts[on]
                got = _results(e.get("ops"), on)
                if got:
                    means = tool if named else f"kind:{kind}"
                    name = f"{means.removeprefix('kind:')}>{on}"
                    out.setdefault(name, {"name": name, "label": str(e.get("label") or "Use"), "act": "use_on",
                                          "tool": means, "on": on, "changes": got})

    for r in rows:
        use(str(r["n"]), kinds[r["n"]], _parse_json_field(r["e"]))
        for a in parse_script(r["s"]).get("actions") or []:
            got = _results(a.get("effects"), str(r["n"])) if isinstance(a, dict) else []
            if got:
                name = f"{r['n']}.{a.get('id') or len(out)}"
                out[name] = {"name": name, "label": str(a.get("label") or a.get("id") or "Use"), "act": "interact",
                             "tool": "", "on": str(r["n"]), "changes": got}
    for spec in get_content().archetypes.values():  # 世界里还没有、做得出来的
        use("", str((spec or {}).get("item_kind") or "").lower(), (spec or {}).get("effects_on"))
    return list(out.values())


def add_methods(world: Any) -> int:
    """图里补上还没有的做法，跟说到它们的知识连上。都有了就不写。返回补了几个。"""
    have = {r["n"] for r in world.run_query("MATCH (m:Method) RETURN m.name AS n") or []}
    new = [m for m in derive(world) if m["name"] not in have]
    if new:
        world.run_query(
            """
            UNWIND $rows AS row
            MERGE (m:Method {name: row.name})
            SET m.label = row.label, m.act = row.act, m.tool = row.tool, m.on = row.on
            WITH m, row
            CALL (m, row) { UNWIND row.changes AS c MATCH (x:Item {name: c.x})
                            MERGE (m)-[e:CHANGES {prop: c.prop}]->(x) SET e.value = c.value }
            CALL (m, row) { MATCH (x:Item {name: row.on}) MERGE (m)-[:REQUIRES {as: 'at'}]->(x) }
            CALL (m, row) { MATCH (x:Item {name: row.tool}) MERGE (m)-[:REQUIRES {as: 'tool'}]->(x) }
            """, rows=new)
    old = world.run_query("MATCH (f:Fact) WHERE $all OR f.places IS NULL RETURN f.name AS n", all=bool(new)) or []
    for r in old:
        ground(world, str(r["n"]))
    return len(new)


def ground(world: Any, fact: str) -> None:
    """一条知识说的是图里哪些关系：连上它说的做法，抄下它说的位置。"""
    import leads

    rows = world.run_query("MATCH (f:Fact {name: $n}) RETURN coalesce(f.mentions, []) AS m, coalesce(f.kinds, []) AS k, "
                           "coalesce(f.rumor, false) AS rumor", n=fact) or []
    if not rows:
        return
    said: Dict[str, set] = {}
    for x in rows[0]["m"]:
        label, _, name = str(x).partition(":")
        said.setdefault(label, set()).add(name)
    items, kinds = said.get("Item", set()), set(rows[0]["k"])
    places: List[List[str]] = []
    if not rows[0]["rumor"]:
        def told(name: str, kind: str) -> bool:
            return name in items or bool(kind) and leads.canon(kind) in kinds

        by_kind: Dict[str, List[List[str]]] = {}
        for r in world.run_query(
                "MATCH (i:Item) WHERE coalesce(i.item_kind, '') <> 'door' "
                "OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location) OPTIONAL MATCH (h:Person)-[:HAS_ITEM]->(i) "
                "WITH i, l, h WHERE l.name IN $l OR h.name IN $h "
                "RETURN i.name AS n, coalesce(i.archetype, i.item_kind, '') AS k, l.name AS loc, h.name AS holder "
                "ORDER BY n", l=sorted(said.get("Location", ())), h=sorted(said.get("Person", ()))) or []:
            if told(str(r["n"]), str(r["k"])):
                by_kind.setdefault("" if r["n"] in items else str(r["k"]), []).append(
                    [str(r["n"]), str(r["loc"] or ""), str(r["holder"] or "")])
        places = [x for k, xs in by_kind.items() if not k or len(xs) <= MANY for x in xs]
        ways = []
        for m in world.run_query(
                "MATCH (m:Method)-[:CHANGES]->(x:Item) WHERE x.name IN $i "
                "OPTIONAL MATCH (t:Item {name: CASE WHEN m.act = 'interact' THEN m.on ELSE m.tool END}) "
                "RETURN DISTINCT m.name AS n, m.tool AS tool, t.name AS item, "
                "coalesce(t.archetype, t.item_kind, '') AS k", i=sorted(items)) or []:
            tool = str(m["tool"] or "")
            if told(str(m["item"] or ""), tool[5:] if tool.startswith("kind:") else str(m["k"])):
                ways.append(m["n"])
        if ways:
            world.run_query("MATCH (f:Fact {name: $f}) MATCH (m:Method) WHERE m.name IN $w MERGE (f)-[:TELLS]->(m)",
                            f=fact, w=ways)
    world.run_query("MATCH (f:Fact {name: $f}) SET f.places = $p", f=fact, p=json.dumps(places))


def of_facts(world: Any, facts: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """这几条知识对上了什么：{知识: {ways: [做法], places: [[东西, 地方, 谁拿着]]}}。"""
    out = {}
    for r in world.run_query(
            "MATCH (f:Fact) WHERE f.name IN $n RETURN f.name AS n, coalesce(f.places, '[]') AS p, "
            "[(f)-[:TELLS]->(m:Method) | m.name] AS w", n=sorted(set(facts))) or []:
        out[r["n"]] = {"ways": _load(world, sorted(r["w"])), "places": json.loads(r["p"])}
    return out


def _load(world: Any, names: List[str]) -> List[Method]:
    if not names:
        return []
    return [dict(r["m"], changes=sorted(r["c"], key=lambda c: (c["x"], c["prop"]))) for r in world.run_query(
        "MATCH (m:Method) WHERE m.name IN $n RETURN properties(m) AS m, "
        "[(m)-[c:CHANGES]->(x) | {x: x.name, prop: c.prop, value: c.value}] AS c ORDER BY m.name", n=names) or []]


def known(world: Any, me: str, entity: str, prop: str = "", *, own: bool = False) -> List[Method]:
    """me 知道的、能改变 entity（的 prop）的做法。own：只要不靠某条知识、自己就知道的（做过、别人教过）。"""
    rows = world.run_query(
        "MATCH (m:Method)-[c:CHANGES]->(:Item {name: $x}) WHERE $prop IN ['', c.prop] AND ("
        "exists { (:Person {name: $me})-[:KNOWS]->(m) } OR "
        "(NOT $own AND exists { (:Person {name: $me})-[:KNOWS]->(:Fact)-[:TELLS]->(m) })) "
        "RETURN DISTINCT m.name AS n", me=me, x=entity, prop=prop, own=own) or []
    return _load(world, sorted(r["n"] for r in rows))


def learn(world: Any, me: str, names: Iterable[str], *, source: str = "") -> bool:
    """记住这几个做法。返回有没有新的（从知识里已经知道的不算新）。"""
    return bool(world.run_query(
        "MATCH (p:Person {name: $me}) MATCH (m:Method) WHERE m.name IN $n AND NOT (p)-[:KNOWS]->(m) "
        "WITH p, m, exists { (p)-[:KNOWS]->(:Fact)-[:TELLS]->(m) } AS had "
        "CREATE (p)-[:KNOWS {source: $s}]->(m) WITH had WHERE NOT had RETURN 1 AS ok",
        me=me, n=sorted(set(names)), s=source))


def did(world: Any, who: str, args: Iterable[Any]) -> None:
    """who 刚做成了一件事：是图里的哪个做法，就记住了。args：这个动作的参数（工具、对象、哪一样）。"""
    args = [str(a) for a in args if a]
    if args:
        learn(world, who, [r["n"] for r in world.run_query(
            "MATCH (m:Method) WHERE m.on IN $a AND (m.tool IN $a OR m.act = 'interact' OR exists { "
            "MATCH (i:Item) WHERE i.name IN $a AND m.tool = 'kind:' + toLower(coalesce(i.item_kind, '')) }) "
            "RETURN m.name AS n", a=args) or []], source="did")


def believe(world: Any, me: str, facts: Iterable[str], *, source: str = "") -> None:
    """me 知道了这几条知识：里面说的东西在哪、在谁手上，成了她的印象。自己有印象的、去看过那里的，信自己的。"""
    import knowledge

    told = [x for v in of_facts(world, facts).values() for x in v["places"]]
    if not told:
        return
    k = knowledge.load_knowledge(world, me)
    if k.omniscient:
        return
    looked = {r["l"] for r in world.run_query(
        "MATCH (:Person {name: $me})-[s:KNOWS]->(l:Location) WHERE s.seen RETURN l.name AS l", me=me) or []}
    knowledge.learn(world, me, {i: (loc or None, holder or None) for i, loc, holder in told
                                if i not in k.items and loc not in looked and holder != me},
                    t=0.0, source=source or "fact")


def means(m: Method) -> str:
    """靠什么：工具（一件，或 kind:一类），没有工具就是那个机关。"""
    return str(m.get("tool") or m["on"])


def missing_piece(world: Any, me: str, m: Method) -> str:
    """要照这个做法办，me 眼下该打听什么（leads 的写法）：不知道那样东西在哪，就是它；在一个人手上，
    却不知道那人在哪，就是那个人；都知道就是 ""。"""
    import leads

    at = where(world, me, m)
    if at is None:
        return subject(m)
    return leads.node(at[2]) if at[2] and at[2] != me and not leads.whereabouts(world, me, at[2])[1] else ""


def subject(m: Method) -> str:
    """打听它靠的那样东西时用的对象（leads 的写法）。"""
    import leads

    x = means(m)
    return leads.canon(x[5:]) if x.startswith("kind:") else leads.node(x)


def where(world: Any, me: str, m: Method) -> Optional[List[str]]:
    """me 以为它靠的那样东西在哪：[东西, 地方, 谁拿着]。"""
    import leads

    x = means(m)
    if x.startswith("kind:"):  # 这一类里她有印象的一件
        rows = world.run_query(
            "MATCH (:Person {name: $me})-[s:KNOWS]->(i:Item) WHERE toLower(coalesce(i.item_kind, '')) = $k "
            "AND coalesce(s.loc, '') + coalesce(s.holder, '') <> '' RETURN i.name AS n ORDER BY s.t DESC, n LIMIT 1",
            me=me, k=x[5:]) or []
        if not rows:
            return None
        x = str(rows[0]["n"])
    got = leads.place_of(world, me, x)
    return [x, got["loc"] or "", got["holder"] or ""] if got and (got["loc"] or got["holder"]) else None
