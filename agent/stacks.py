"""成叠的东西：一个持有者（人 / 地点 / 容器）手上同一种东西只有一个节点，数量记在 count 上。

先只给钞票用（cash.json 原型里 "stackable": true）；别的种类（菜、木头）还是一件一个节点。
以后要叠的种类在原型里加 "stackable": true 就行，下面的拆分 / 合并都是通用的。

    (:Item {item_kind:'cash', archetype:'cash', count:12})   人：HAS_ITEM，地点：LOCATED_AT，容器：CONTAINS
    count 没写 = 1（旧存档一张一个节点）；数到 0 就删掉节点。

通用动作（give / drop / pick_up / put_in / loot / use_on 里的 unlink+link）一次挪一份：
unlink 一叠时先拆出一份（split），link 到新地方后跟那里的同类合成一叠（merge）。
付钱这种按数目挪的走 move_units（一条查询：这边减、那边加，减到 0 删掉）。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

PROP = "count"
FALLBACK = frozenset({"cash"})  # 内容包读不到时（测试、旧世界）至少钞票是成叠的

_KIND_OF = "toLower(coalesce({v}.item_kind, {v}.archetype, ''))"


def kind_expr(var: str = "i") -> str:
    """Cypher：物品的种类（item_kind，没有就 archetype），小写。"""
    return _KIND_OF.format(v=var)


def units(var: str = "i") -> str:
    """Cypher：这个节点算几件（叠的 count；一件一个节点的 = 1）。数东西都用 sum(units) 而不是 count(节点)。"""
    return f"coalesce({var}.{PROP}, 1)"


_cache: Dict[int, Set[str]] = {}


def stackable_kinds() -> Set[str]:
    """哪些种类成叠：当前内容包里原型写了 "stackable": true 的（原型名和它的 item_kind）。"""
    try:
        from content import get_content

        reg = get_content()
    except Exception:  # noqa: BLE001
        return set(FALLBACK)
    key = id(reg)
    if key not in _cache:
        kinds: Set[str] = set()
        for name, body in (getattr(reg, "archetypes", None) or {}).items():
            if isinstance(body, dict) and body.get("stackable"):
                kinds.add(str(name).lower())
                if body.get("item_kind"):
                    kinds.add(str(body["item_kind"]).lower())
        _cache.clear()
        _cache[key] = kinds or set(FALLBACK)
    return set(_cache[key])


def is_stackable(props: Optional[Dict[str, Any]]) -> bool:
    props = props or {}
    kind = str(props.get("item_kind") or props.get("archetype") or "").lower()
    return bool(kind) and kind in stackable_kinds()


def count_of(props: Optional[Dict[str, Any]]) -> int:
    """快照 / 查询结果里这一项算几件。"""
    try:
        return max(0, int((props or {}).get(PROP) if (props or {}).get(PROP) is not None else 1))
    except (TypeError, ValueError):
        return 1


def _props(world: Any, name: str) -> Optional[Dict[str, Any]]:
    rows = world.run_query("// stacks:props\nMATCH (i:Item {name: $n}) RETURN properties(i) AS p LIMIT 1", n=name) or []
    return dict(rows[0].get("p") or {}) if rows else None


def stack_props(world: Any, name: str) -> Optional[Dict[str, Any]]:
    """name 是成叠的东西就给它的属性，不是（或没这个节点）就 None。"""
    try:
        props = _props(world, name)
    except Exception:  # noqa: BLE001
        return None
    return props if props is not None and is_stackable(props) else None


def fresh_name(world: Any, base: str) -> str:
    """新一叠的名字：base、base_2、base_3……没被占的第一个。"""
    base = base or "Stack"
    rows = world.run_query(
        "// stacks:names\nMATCH (i:Item) WHERE i.name = $b OR i.name STARTS WITH $p RETURN i.name AS name",
        b=base, p=f"{base}_",
    ) or []
    taken = {str(r.get("name")) for r in rows}
    k = 1
    while True:
        name = base if k == 1 else f"{base}_{k}"
        if name not in taken:
            return name
        k += 1


def _base_of(props: Dict[str, Any]) -> str:
    arch = str(props.get("archetype") or props.get("item_kind") or "")
    try:
        from content import get_content

        spec = get_content().archetype(arch) if arch else None
        if spec and spec.get("name"):
            return str(spec["name"])
    except Exception:  # noqa: BLE001
        pass
    return arch[:1].upper() + arch[1:] if arch else "Stack"


def split(world: Any, name: str, n: int = 1) -> str:
    """从 name 这一叠拆出 n 件：原来的节点留在原处（少 n 件），拆出来的是一个新节点、哪儿都不挂。
    返回拆出来的那个的名字；不是叠、或者整叠不超过 n 件就返回 name 本身（整叠拿走）。"""
    props = stack_props(world, name)
    if props is None or n <= 0 or count_of(props) <= n:
        return name
    new = fresh_name(world, _base_of(props))
    rows = world.run_query(
        """
        // stacks:split
        MATCH (i:Item {name: $n}) WHERE coalesce(i.count, 1) > $k
        SET i.count = coalesce(i.count, 1) - $k
        CREATE (j:Item)
        SET j = properties(i), j.name = $new, j.count = $k
        RETURN j.name AS name
        """,
        n=name, k=int(n), new=new,
    ) or []
    return str(rows[0]["name"]) if rows and rows[0].get("name") else name


def _holder(world: Any, name: str) -> Optional[Dict[str, str]]:
    rows = world.run_query(
        """
        // stacks:holder
        MATCH (i:Item {name: $n})
        OPTIONAL MATCH (p:Person)-[:HAS_ITEM]->(i)
        OPTIONAL MATCH (b:Item)-[:CONTAINS]->(i)
        OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location)
        RETURN head(collect(DISTINCT p.name)) AS person, head(collect(DISTINCT b.name)) AS box,
               head(collect(DISTINCT l.name)) AS loc
        """,
        n=name,
    ) or []
    if not rows:
        return None
    r = rows[0]
    if r.get("person"):
        return {"rel": "person", "at": str(r["person"])}
    if r.get("box"):
        return {"rel": "box", "at": str(r["box"])}
    if r.get("loc"):
        return {"rel": "loc", "at": str(r["loc"])}
    return None


_SAME_PLACE = {
    "person": "MATCH (:Person {name: $at})-[:HAS_ITEM]->(o:Item)",
    "box": "MATCH (:Item {name: $at})-[:CONTAINS]->(o:Item)",
    "loc": "MATCH (o:Item)-[:LOCATED_AT]->(:Location {name: $at}) WHERE NOT ()-[:HAS_ITEM]->(o) AND NOT (:Item)-[:CONTAINS]->(o)",
}


def merge(world: Any, name: str) -> str:
    """name 挪到新地方以后：那里已经有同类的一叠就合进去（数量加上去、name 这个节点删掉），返回留下的那叠的名字。"""
    props = stack_props(world, name)
    if props is None:
        return name
    where = _holder(world, name)
    if where is None:
        if props.get(PROP) is None:
            world.run_query("// stacks:mark\nMATCH (i:Item {name: $n}) SET i.count = 1", n=name)
        return name
    kind = str(props.get("item_kind") or props.get("archetype") or "").lower()
    match = _SAME_PLACE[where["rel"]]
    glue = " AND " if " WHERE " in match else " WHERE "
    rows = world.run_query(
        f"// stacks:peer\n{match}{glue}o.name <> $n AND {kind_expr('o')} = $k RETURN o.name AS name ORDER BY name LIMIT 1",
        at=where["at"], n=name, k=kind,
    ) or []
    if not rows or not rows[0].get("name"):
        if props.get(PROP) is None:
            world.run_query("// stacks:mark\nMATCH (i:Item {name: $n}) SET i.count = 1", n=name)
        return name
    keep = str(rows[0]["name"])
    world.run_query(
        """
        // stacks:combine
        MATCH (k:Item {name: $keep}), (x:Item {name: $gone})
        SET k.count = coalesce(k.count, 1) + coalesce(x.count, 1)
        DETACH DELETE x
        """,
        keep=keep, gone=name,
    )
    return keep


def consume(world: Any, name: str, n: int = 1) -> int:
    """用掉 n 件（delete_entity 碰到一叠时）：数量减下去，减到 0 删掉。返回真用掉几件。"""
    rows = world.run_query(
        """
        // stacks:consume
        MATCH (i:Item {name: $n})
        WITH i, coalesce(i.count, 1) AS had
        WITH i, had, CASE WHEN had < $k THEN had ELSE $k END AS used
        SET i.count = had - used
        WITH i, used, had - used AS rest
        FOREACH (x IN CASE WHEN rest <= 0 THEN [i] ELSE [] END | DETACH DELETE x)
        RETURN used
        """,
        n=name, k=int(n),
    ) or []
    return int(rows[0].get("used") or 0) if rows else 0


def held_any(world: Any, who: str, kind: str) -> int:
    """who 手上算作这一类的有几件：item_kind 或 archetype 是它（目标里的 kind:x 这样认，同规划器和规则）。"""
    rows = world.run_query(
        f"""
        MATCH (:Person {{name: $w}})-[:HAS_ITEM]->(i:Item)
        WHERE toLower(coalesce(i.item_kind, '')) = $k OR toLower(coalesce(i.archetype, '')) = $k
        RETURN sum({units('i')}) AS n
        """,
        w=who, k=str(kind).lower(),
    ) or []
    return int(rows[0].get("n") or 0) if rows else 0


def held(world: Any, who: str, kind: str) -> int:
    """who 手上这一种有几件（几叠加起来；旧存档一件一个节点也照数）。"""
    rows = world.run_query(
        f"""
        // stacks:held
        MATCH (:Person {{name: $w}})-[:HAS_ITEM]->(i:Item) WHERE {kind_expr('i')} = $k
        RETURN sum({units('i')}) AS n
        """,
        w=who, k=str(kind).lower(),
    ) or []
    return int(rows[0].get("n") or 0) if rows else 0


def move_units(world: Any, frm: str, to: str, kind: str, n: Any, *, base: str = "") -> int:
    """frm 手上的 kind 给 to 至多 n 件（不够就给有的），一条查询做完：
    frm 的几叠先合成一叠、减掉给出去的（减到 0 删掉）；to 有这一叠就加上去，没有就新建一叠（整叠给光就直接递过去）。
    返回给了几件。"""
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return 0
    if n <= 0 or not frm or not to or frm == to:
        return 0
    kind = str(kind).lower()
    new = fresh_name(world, base or kind[:1].upper() + kind[1:])
    rows = world.run_query(
        f"""
        // stacks:move
        MATCH (a:Person {{name: $f}})-[:HAS_ITEM]->(s:Item) WHERE {kind_expr('s')} = $k
        WITH a, s ORDER BY s.name
        WITH a, collect(s) AS ss
        WITH a, ss, head(ss) AS src, reduce(t = 0, x IN ss | t + coalesce(x.count, 1)) AS have
        WITH a, ss, src, have, CASE WHEN have < $n THEN have ELSE $n END AS moved
        WHERE moved > 0
        MATCH (b:Person {{name: $t}})
        OPTIONAL MATCH (b)-[:HAS_ITEM]->(d:Item) WHERE {kind_expr('d')} = $k
        WITH a, ss, src, have, moved, b, d ORDER BY d.name
        WITH a, ss, src, have, moved, b, head(collect(d)) AS dst
        FOREACH (x IN tail(ss) | DETACH DELETE x)
        SET src.count = have - moved
        FOREACH (x IN CASE WHEN dst IS NOT NULL THEN [dst] ELSE [] END |
            SET x.count = coalesce(x.count, 1) + moved)
        FOREACH (x IN CASE WHEN dst IS NULL AND have > moved THEN [1] ELSE [] END |
            CREATE (b)-[:HAS_ITEM]->(j:Item)
            SET j = properties(src), j.name = $new, j.count = moved)
        WITH a, src, have, moved, b, dst
        OPTIONAL MATCH (a)-[h:HAS_ITEM]->(src)
        FOREACH (x IN CASE WHEN have = moved AND dst IS NULL THEN [h] ELSE [] END | DELETE x)
        FOREACH (x IN CASE WHEN have = moved AND dst IS NULL THEN [1] ELSE [] END |
            SET src.count = moved
            MERGE (b)-[:HAS_ITEM]->(src))
        FOREACH (x IN CASE WHEN have = moved AND dst IS NOT NULL THEN [src] ELSE [] END | DETACH DELETE x)
        RETURN moved AS n
        """,
        f=frm, t=to, k=kind, n=n, new=new,
    ) or []
    return int(rows[0].get("n") or 0) if rows else 0


def add(world: Any, who: str, n: int, props: Dict[str, Any], *, base: str = "") -> int:
    """凭空给 who n 件（起始的钱、旧存档换算）：有这一叠就加上去，没有就新建一叠。"""
    if n <= 0 or not who:
        return 0
    kind = str(props.get("item_kind") or props.get("archetype") or "").lower()
    new = fresh_name(world, base or _base_of(props))
    world.run_query(
        f"""
        // stacks:add
        MATCH (p:Person {{name: $w}})
        OPTIONAL MATCH (p)-[:HAS_ITEM]->(d:Item) WHERE {kind_expr('d')} = $k
        WITH p, d ORDER BY d.name
        WITH p, head(collect(d)) AS dst
        FOREACH (x IN CASE WHEN dst IS NOT NULL THEN [dst] ELSE [] END | SET x.count = coalesce(x.count, 1) + $n)
        FOREACH (x IN CASE WHEN dst IS NULL THEN [1] ELSE [] END |
            CREATE (p)-[:HAS_ITEM]->(j:Item)
            SET j = $props, j.name = $new, j.count = $n)
        """,
        w=who, k=kind, n=int(n), props=dict(props), new=new,
    )
    return int(n)


def normalize(world: Any, kinds: Optional[Iterable[str]] = None) -> Dict[str, int]:
    """旧存档（一件一个节点）：同一个持有者 / 地点 / 容器的同类合成一叠，没写 count 的补上。可以反复调用。"""
    kinds = sorted({str(k).lower() for k in (kinds if kinds is not None else stackable_kinds())})
    if not kinds:
        return {"stacks": 0, "merged": 0}
    rows = world.run_query(
        f"""
        // stacks:all
        MATCH (i:Item) WHERE {kind_expr('i')} IN $kinds
        OPTIONAL MATCH (p:Person)-[:HAS_ITEM]->(i)
        OPTIONAL MATCH (b:Item)-[:CONTAINS]->(i)
        OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location)
        RETURN i.name AS name, {kind_expr('i')} AS kind, i.count AS count,
               head(collect(DISTINCT p.name)) AS person, head(collect(DISTINCT b.name)) AS box,
               head(collect(DISTINCT l.name)) AS loc
        """,
        kinds=kinds,
    ) or []
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for r in rows:
        if not r.get("name"):
            continue
        where = (("person", r["person"]) if r.get("person") else ("box", r["box"]) if r.get("box")
                 else ("loc", r["loc"]) if r.get("loc") else ("none", r["name"]))
        groups.setdefault((str(r.get("kind") or ""), *where), []).append(r)
    stacks = merged = 0
    for members in groups.values():
        members.sort(key=lambda r: _name_key(str(r["name"])))
        keep, rest = members[0], members[1:]
        total = sum(count_of({PROP: r.get("count")}) for r in members)
        if not rest and keep.get("count") is not None:
            stacks += 1
            continue
        world.run_query(
            """
            // stacks:fold
            MATCH (k:Item {name: $keep}) SET k.count = $total
            WITH k
            OPTIONAL MATCH (x:Item) WHERE x.name IN $gone
            DETACH DELETE x
            """,
            keep=str(keep["name"]), total=int(total), gone=[str(r["name"]) for r in rest],
        )
        stacks += 1
        merged += len(rest)
    return {"stacks": stacks, "merged": merged}


def _name_key(name: str):
    """Cash 在 Cash_2 前面，Cash_2 在 Cash_10 前面（留下的那叠用最早的名字）。"""
    head, _, tail = name.rpartition("_")
    if head and tail.isdigit():
        return (head, int(tail))
    return (name, 1)
