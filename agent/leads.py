"""
按联系找人、找地方：她以为谁、哪里跟某样东西有关（鱼 → 码头、钓鱼的 Bob、卖鱼的 Marta）。
要找的（对象）可以是一类东西（"fish"），也可以是图里任意一个有名字的节点（"node:Finn"：某个人、某个地方、某件物品、
某条知识、某个任务、某个势力……），都是同一种边、同一套找法。不知道怎么办时，按这个决定去哪看、去问谁。全是结构化的字段，不存句子；是她的印象，未必对。

存在图里的，都是"她 + 哪个对象 → 谁 / 哪里"，按 (who, kind) 建了索引：要找鱼，直接翻到她名下"鱼"和相关几类的那几条，
不用把认识的人、知道的地方都算一遍。有事发生时顺手写，一次动一两条；分数（路程、刚问过谁）查的时候现算。
  (她)-[:EXPECTS {who, kind, rel, strength, conf, t, source, n}]->(人 | 地点)
    has    她以为他手上、那里有（n = 几件：两百条鱼也只有一条边）
    sells  见到他时他卖这个           owns   是他的东西（她知道的那些）
    skill  他的手艺、学会的动作做得出   does   见过他弄这个
    knows  他懂（他知道的事 Fact 的标签）：退休的老渔夫手上没有鱼竿，可他懂鱼
    fact   她自己知道的事里，跟这类东西一起提到的人和地方
    tag    地点的标签写着的           told   别人指点的
    works  "node:<地点>"：他在那里干活，沾上那个地方的联系；找他也先去那里看
    close  "node:<人>"：跟那个人亲近       tie    "node:<别的节点>"：图里有关系连着（势力、任务……）
    asked  问过他（strength 1 有用 / 0 没用）；指着地点的 = 去那里找过，没有
  (她)-[:LAST_SAW {loc, t, sig}]->(人)     上次见到他在哪；loc 为 "" = 去那里找过、他不在，不知道去哪了
人的几样（sells、owns、skill、knows、works、手上有什么）见到他时一起更新，没再见到就还是老印象，可能过时。
全知的人没有印象，查真相。

类别之间的关系（related）从内容包的采集、配方推出来：鱼要鱼竿、要鱼塘；鱼竿要木头。隔得越远越弱。
"""

from __future__ import annotations

import json
import re
from collections import deque
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

UP, DOWN = 0.6, 0.3  # 要用到的（鱼 → 鱼竿）/ 拿它做的（鱼 → 熏鱼）：每隔一步乘一次
MAX_STEPS, MIN_WEIGHT = 2, 0.15
SELLS, SKILL, KNOWS, FACT, OWNS, TAG, HERE, HAS = 0.9, 0.7, 0.6, 0.6, 0.5, 0.6, 0.6, 0.4
CLOSE, TIE, HAUNT = 0.5, 0.6, 0.6  # 跟那个人亲近；图里别的关系连着；他常在那里
WORKS = 0.5  # 在一个地方干活：沾上那里联系的几成
TOLD, HEARSAY, GUESS = 0.7, 0.3, 0.1  # 听说的：说的人自己也这么以为 / 只是随口一说 / 说明了是猜的
SEEN_DOING, SEEN_AGAIN = 0.5, 0.15  # 见过一次；每多见一次
ANYONE = 0.1  # 找一个具体的人 / 地方 / 东西：没有任何联系的熟人也可能知道
UNKNOWN_PLACE = 0.08  # 没去看过、也没有任何联系的地方
FAR_HOPS = 10.0  # 路程每多这么多跳，分数减半、再减到三分之一……
WEAK = 0.1  # 联系比这还弱的人：不值得专门去问
ASK_AGAIN = 300.0  # 问过的人这么久（一天）之内不再为同一类东西去问
LIMIT = 3
MAX_HOPS = 60


# ---------- 类别 ----------

def _names(content: Any) -> Dict[str, str]:
    """各种叫法 → 同一个类别名：一个种类只有一个原型时用种类名（fishing_rod → rod），几个原型共用的用原型名。"""
    by_kind: Dict[str, List[str]] = {}
    for a, spec in content.archetypes.items():
        by_kind.setdefault(str(spec.get("item_kind") or a).strip().lower(), []).append(str(a).lower())
    return {a: (k if len(names) == 1 else a) for k, names in by_kind.items() for a in names}


NODE = "node:"
# 这些节点是内部记账，不是世界里能打听的东西
PRIVATE = ("Contract", "Memory", "Dossier", "FactionEvent", "Request", "Meta", "WorldMeta", "SaveStamp", "Terrain",
           "TileArt")


def node(name: Any) -> str:
    """图里一个节点当对象时的写法。"""
    return NODE + str(name or "").strip()


def is_node(word: Any) -> bool:
    return str(word or "").strip().startswith(NODE)


def said(subject: Any) -> str:
    """对象说给人听的叫法：node:Finn → Finn，fishing_rod → fishing rod。"""
    w = str(subject or "").strip()
    return w[len(NODE):] if is_node(w) else w.replace("_", " ")


def canon(word: Any, content: Any = None) -> str:
    from content import get_content

    if is_node(word):
        return node(str(word).strip()[len(NODE):])
    w = str(word or "").strip().lower().removeprefix("kind:")
    return _names(content or get_content()).get(w, w)


def _graph(content: Any) -> Dict[str, Dict[str, float]]:
    names = _names(content)

    def c(w: Any) -> str:
        w = str(w or "").strip().lower()
        return names.get(w, w)

    out: Dict[str, Dict[str, float]] = {}
    for spec in content.actions.values():
        rpg = spec.get("rpg") or {}
        made = rpg.get("yield") or rpg.get("output") or {}
        product = c(made.get("archetype") or made.get("item_kind"))
        if not product:
            continue
        needs = [rpg.get("node"), rpg.get("tool"), rpg.get("station")]
        needs += [k for i in rpg.get("inputs") or [] for k in str(i).split("/")]
        for n in {c(x) for x in needs if x} - {product}:
            out.setdefault(product, {})[n] = UP
            out.setdefault(n, {}).setdefault(product, DOWN)
    return out


def needs(content: Any) -> Dict[str, Set[str]]:
    """弄到一类东西直接要用到哪几类：{fish: {fishing_spot, rod}}。"""
    return {k: {n for n, w in v.items() if w == UP} for k, v in _graph(content).items()}


_GRAPHS: Dict[int, Tuple[Any, Dict[str, Dict[str, float]]]] = {}


def related(kinds: Iterable[str], content: Any = None) -> Dict[str, float]:
    """跟这几类有关的类别 → 多有关（自己是 1）。"""
    from content import get_content

    content = content or get_content()
    if id(content) not in _GRAPHS or _GRAPHS[id(content)][0] is not content:
        _GRAPHS.clear()
        _GRAPHS[id(content)] = (content, _graph(content))
    graph = _GRAPHS[id(content)][1]
    out = {canon(k, content): 1.0 for k in kinds if k}
    todo = deque((k, 0) for k in out)
    while todo:
        k, n = todo.popleft()
        if n >= MAX_STEPS:
            continue
        for other, w in graph.get(k, {}).items():
            w *= out[k]
            if w >= MIN_WEIGHT and w > out.get(other, 0.0):
                out[other] = w
                todo.append((other, n + 1))
    return out


_WORDS: Dict[int, Tuple[Any, Dict[str, str]]] = {}


def _plain(name: Any) -> str:
    """OldShed / fishing_rod → old shed / fishing rod：话里的写法。"""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name or "")).replace("_", " ").strip().lower()


def kinds_in(text: Any, content: Any = None) -> List[str]:
    """一段话里提到了哪几类东西（内容包里的类别和原型，说它的名字就算）：给 Fact 打标签用。"""
    from content import get_content
    from knowledge import _mentions

    content = content or get_content()
    if id(content) not in _WORDS or _WORDS[id(content)][0] is not content:
        names = _names(content)
        words = {_plain(w): names.get(str(w).lower(), str(w).lower())
                 for a, spec in content.archetypes.items() for w in (spec.get("item_kind") or a, a)}
        _WORDS.clear()
        _WORDS[id(content)] = (content, words)
    said = str(text or "").lower()
    return sorted({k for w, k in _WORDS[id(content)][1].items() if _mentions(said, w, plural=True)})


def _made_with(skill: str, content: Any) -> List[str]:
    out = []
    for spec in content.actions.values():
        rpg = spec.get("rpg") or {}
        if skill and str(rpg.get("skill") or "").lower() == skill:
            made = rpg.get("output") or rpg.get("yield") or {}
            out.append(made.get("archetype") or made.get("item_kind"))
    return out


def _made_on_fixture(skill: str, content: Any) -> List[str]:
    """effects_on 里写的一项技能（cook_meals……）做得出什么。"""
    return [op.get("archetype") or op.get("item_kind") for body in content.archetypes.values()
            for e in body.get("effects_on") or [] if isinstance(e, dict) and e.get("skill") == skill
            for op in e.get("ops") or [] if op.get("op") == "spawn_item"]


def _grows(kind: str, content: Any) -> List[str]:
    """这种采集点（菜地、果树）产什么：地是谁的，就跟谁要。"""
    out = []
    for spec in content.actions.values():
        rpg = spec.get("rpg") or {}
        if rpg.get("system") == "gather" and rpg.get("node") == kind:
            made = rpg.get("yield") or {}
            out.append(made.get("archetype") or made.get("item_kind"))
    return [k for k in out if k]


def _can_make(person: Dict[str, Any], content: Any) -> List[str]:
    """这个人的手艺、学会的动作做得出哪几类东西。"""
    from knowledge import _as_list

    skills = person.get("skills")
    try:
        skills = json.loads(skills) if isinstance(skills, str) else skills
    except ValueError:
        skills = None
    out = [k for s in skills or {} for k in _made_with(str(s).lower(), content)]
    for a in _as_list(person.get("acts")):
        rpg = (content.actions.get(a) or {}).get("rpg") or {}
        made = rpg.get("yield") or rpg.get("output") or {}
        out.append(made.get("archetype") or made.get("item_kind"))
        out += _made_on_fixture(a, content)
    out += [k for k in person.get("recipes") or [] if k not in out]  # 学过做法的（什么都会做的人没有 acts）
    return [k for k in out if k]


def _workplaces(person: Dict[str, Any]) -> List[str]:
    """他白天在哪干活（睡觉的地方不算）。"""
    try:
        slots = json.loads(person.get("routine") or "[]")
    except (TypeError, ValueError):
        slots = []
    out = [person.get("works_at")] + [s.get("location") for s in slots
                                      if isinstance(s, dict) and s.get("action") != "sleep"]
    return list(dict.fromkeys(str(x) for x in out if x))


def place_of(world: Any, me: str, name: str) -> Optional[Dict[str, Any]]:
    """me 对图里这个节点本身知道多少：{name, label, known, loc, holder, kind}；世界里没有就是 None。
    known：知道去哪找它（人 / 东西有个以为在的地方，地方听说过，知识自己就知道）。"""
    find = " UNION ALL ".join(f"MATCH (x:{label}) WHERE x.name = $n RETURN x, '{label}' AS label"
                              for label in ("Person", "Location", "Item", "Fact"))
    ask = """
        OPTIONAL MATCH (:Person {name: $me})-[k:KNOWS]->(x)
        OPTIONAL MATCH (:Person {name: $me})-[s:LAST_SAW]->(x)
        OPTIONAL MATCH (h:Person)-[:HAS_ITEM]->(x)
        OPTIONAL MATCH (x)-[:LOCATED_AT]->(l:Location)
        RETURN x.name AS name, label, k IS NOT NULL AS heard, k.loc AS loc, k.holder AS holder, s.loc AS seen,
               h.name AS has, l.name AS real, coalesce(x.archetype, x.item_kind) AS kind, x.kinds AS kinds,
               x.mentions AS m LIMIT 1
        """
    rows = _rows(world, f"CALL () {{ {find} }} WITH x, label LIMIT 1 {ask}", me=me, n=name) or _rows(
        world, "MATCH (x) WHERE x.name = $n AND NOT any(l IN labels(x) WHERE l IN $p) "
               f"WITH x, labels(x)[0] AS label LIMIT 1 {ask}", me=me, n=name, p=list(PRIVATE))
    if not rows:
        return None
    x, every = rows[0], _knows_all(world, me)
    loc = holder = None
    if x["label"] == "Person":
        loc = x.get("real") if every else x.get("seen")
    elif x["label"] == "Item":
        holder = x.get("has") if every or x.get("has") == me else x.get("holder")
        loc = None if holder else x.get("real") if every else x.get("loc")
    elif x["label"] == "Location":
        loc = name if every or x.get("heard") else None
    known = bool(loc or holder) or (x["label"] == "Fact" and bool(every or x.get("heard")))
    return {"name": x["name"], "label": x["label"], "known": known, "loc": loc or None, "holder": holder or None,
            "kind": x.get("kind"), "kinds": x.get("kinds") or [], "mentions": x.get("m") or []}


_NOT_NAMES = {"op", "prop", "label", "rel", "value", "effect"}


def sought(world: Any, me: str, conditions: Iterable[Dict[str, Any]], goal: Optional[Dict[str, Any]] = None) -> List[str]:
    """目标缺的是哪几个对象：要哪几类东西，和条件里点了名、她却不知道在哪的节点（哪种节点都行）。"""
    out = wanted(conditions, goal)
    names = dict.fromkeys(str(v) for c in conditions or [] for k, v in c.items()
                          if isinstance(v, str) and v and k not in _NOT_NAMES and not k.endswith("_label")
                          and v != me and not v.startswith("@") and not v.lower().startswith("kind:"))
    for n in names:
        at = place_of(world, me, n)
        if at and not at["known"]:
            out.append(node(at["name"]))
    return out


_ASKING = re.compile(r"\b(where|find|finding|looking for|seen|who (knows|has|can))\b|哪|找|谁", re.I)


def subject_in(world: Any, text: Any, besides: Iterable[str] = ()) -> str:
    """她要去问的这句话打听的是哪个对象（不是在打听就是 ""）：点了名的节点优先，其次是一类东西。"""
    if not _ASKING.search(str(text or "")):
        return ""
    names = [x.partition(":")[2] for x in mentions(world, text)]
    names = sorted((n for n in names if n not in set(besides)), key=len, reverse=True)
    return node(names[0]) if names else next(iter(kinds_in(text)), "")


def wanted(conditions: Iterable[Dict[str, Any]], goal: Optional[Dict[str, Any]] = None) -> List[str]:
    """目标要的是哪几类东西。"""
    words = [str(c.get("item") or "") for c in conditions or [] if c.get("op") == "has_item"]
    target = str((goal or {}).get("target_entity") or "")
    if target.lower().startswith("kind:"):
        words.append(target)
    return list(dict.fromkeys(canon(w) for w in words if w.lower().startswith("kind:")))


# ---------- 上次见到谁在哪 ----------

def _rows(world: Any, q: str, **kw: Any) -> List[Dict[str, Any]]:
    return world.run_query(q, **kw) or []


def saw_people(world: Any, me: str, loc: str, *, t: float = 0.0) -> None:
    """站在 loc 看一圈：谁在这里；以为在这里的人不在，就不知道他去哪了。没变化不写库。"""
    rows = _rows(world, """
        MATCH (p:Person)-[:LOCATED_AT]->(:Location {name: $loc}) WHERE p.name <> $me AND coalesce(p.invisible, false) = false
        OPTIONAL MATCH (:Person {name: $me})-[s:LAST_SAW]->(p)
        RETURN p.name AS who, true AS here, s.loc AS believed
        UNION
        MATCH (:Person {name: $me})-[s:LAST_SAW]->(p:Person)
        WHERE s.loc = $loc AND (NOT (p)-[:LOCATED_AT]->(:Location {name: $loc}) OR p.invisible = true)
        RETURN p.name AS who, false AS here, s.loc AS believed
        """, me=me, loc=loc)
    new = [{"who": r["who"], "loc": loc if r.get("here") else ""} for r in rows
           if r.get("who") and (r.get("believed") != loc if r.get("here") else r.get("believed") == loc)]
    if new:
        _rows(world, """
            MATCH (me:Person {name: $me}) UNWIND $rows AS r MATCH (p:Person {name: r.who})
            MERGE (me)-[s:LAST_SAW]->(p) SET s.loc = r.loc, s.t = $t
            """, me=me, rows=new, t=float(t))


def saw_move(world: Any, who: str, a: str, b: str, *, t: float = 0.0) -> None:
    """who 从 a 走到 b：两头的人都看见他去了哪。"""
    _rows(world, """
        MATCH (p:Person {name: $who}) WHERE coalesce(p.invisible, false) = false
        MATCH (w:Person)-[:LOCATED_AT]->(l:Location) WHERE l.name IN [$a, $b] AND w.name <> $who
        MERGE (w)-[s:LAST_SAW]->(p) SET s.loc = $b, s.t = $t
        """, who=who, a=a, b=b, t=float(t))


def whereabouts(world: Any, me: str, who: str) -> Tuple[bool, str]:
    """(有没有印象, 她以为 who 在哪)。("" = 去找过、不在，不知道去哪了)。全知的人看真相。"""
    rows = _rows(world, """
        MATCH (me:Person {name: $me}) MATCH (p:Person {name: $who})
        OPTIONAL MATCH (me)-[s:LAST_SAW]->(p) OPTIONAL MATCH (p)-[:LOCATED_AT]->(l:Location)
        RETURN coalesce(me.knows_all, false) AS every, s.loc AS loc, l.name AS real
        """, me=me, who=who)
    if not rows:
        return False, ""
    r = rows[0]
    if r.get("every") or _omniscient():
        return True, str(r.get("real") or "")
    return r.get("loc") is not None, str(r.get("loc") or "")


def believed_places(world: Any, me: str, *, now: float = 0.0) -> Dict[str, str]:
    """她见过的每个人 → 以为他在哪。去找过、不在的：他常待的地方里最近没白找过的；没有就是 ""（不知道）。"""
    out: Dict[str, str] = {}
    lost = []
    for r in _rows(world, "MATCH (:Person {name: $me})-[s:LAST_SAW]->(p:Person) WHERE s.loc IS NOT NULL "
                          "RETURN p.name AS who, s.loc AS loc", me=me):
        out[r["who"]] = str(r["loc"])
        if not r["loc"]:
            lost.append(r["who"])
    if lost:
        for r in _rows(world, """
            MATCH (me:Person {name: $me})-[e:EXPECTS {rel: 'works'}]->(p:Person) WHERE p.name IN $lost
            MATCH (l:Location) WHERE $node + l.name = e.kind
              AND NOT EXISTS { MATCH (me)-[a:EXPECTS {rel: 'asked', kind: $node + p.name}]->(l) WHERE a.t >= $since }
            RETURN p.name AS who, min(l.name) AS loc
            """, me=me, lost=lost, node=NODE, since=now - ASK_AGAIN):
            out[r["who"]] = str(r["loc"])
    return out


def _omniscient() -> bool:
    from knowledge import knowledge_mode

    return knowledge_mode() == "omniscient"


# ---------- 记下联系 ----------

def after_action(world: Any, who: str, action: str, cap: str, params: Dict[str, str], *, t: float = 0.0) -> None:
    """who 做完一个动作，在场的人记住了什么：他往哪走了，他会弄什么。"""
    if _omniscient():
        return
    if cap == "travel":
        if params.get("from") and params.get("to"):
            saw_move(world, who, params["from"], params["to"], t=t)
            from knowledge import note_state

            note_state(world, who, params["from"], t=t)  # 离开时那里是什么样
        return
    import methods
    from knowledge import current_location

    methods.did(world, who, list(params.values()))
    if ((_content().actions.get(action) or {}).get("rpg") or {}).get("system") in ("gather", "craft"):
        saw_doing(world, who, action, current_location(world, who) or "", t=t)


def _content() -> Any:
    from content import get_content

    return get_content()


def _expect(world: Any, me: str, target: str, kind: str, rel: str, *, strength: float, conf: float, t: float,
            source: str, more: float = 0.0) -> None:
    _rows(world, """
        MATCH (me:Person {name: $me}) MATCH (x) WHERE x.name = $x AND (x:Person OR x:Location)
        MERGE (me)-[e:EXPECTS {who: $me, kind: $kind, rel: $rel}]->(x)
        ON CREATE SET e.strength = $s, e.conf = $c
        ON MATCH SET e.strength = CASE WHEN $more > 0 THEN
                CASE WHEN e.strength + $more > 1 THEN 1.0 ELSE e.strength + $more END ELSE $s END,
            e.conf = CASE WHEN $rel = 'told' AND e.conf > $c THEN e.conf ELSE $c END
        SET e.t = $t, e.source = $source
        """, me=me, x=target, kind=kind, rel=rel, s=float(strength), c=float(conf), t=float(t), source=source,
          more=float(more))


VALUE = {"has": HAS, "sells": SELLS, "owns": OWNS, "skill": SKILL, "knows": KNOWS, "works": 0.8, "tag": TAG, "fact": FACT,
         "close": CLOSE, "tie": TIE}
PERSON_RELS = ("has", "sells", "owns", "skill", "knows", "works", "close", "tie")
PLACE_RELS = ("has", "tag")


def _put(world: Any, me: str, label: str, name: str, links_: Dict[Tuple[str, str], int], *, t: float,
         source: str = "seen", replace: Iterable[str] = (), add: bool = False) -> None:
    """记下 me 对 name 的几条联系 {(rel, kind): 几件}；replace 里的几种 rel，这次没有的删掉。
    add：是又多了几件，不是一共几件。"""
    rows = [{"rel": rel, "kind": kind, "n": int(n), "s": HERE if rel == "has" and label == "Location" else VALUE[rel]}
            for (rel, kind), n in links_.items() if kind]
    if replace:
        _rows(world, f"""
            MATCH (:Person {{name: $me}})-[e:EXPECTS]->(:{label} {{name: $x}})
            WHERE e.rel IN $rels AND NOT (e.rel + '|' + e.kind) IN $keep DELETE e
            """, me=me, x=name, rels=list(replace), keep=[f"{r['rel']}|{r['kind']}" for r in rows])
    if rows:
        _rows(world, f"""
            MATCH (me:Person {{name: $me}}) MATCH (x:{label} {{name: $x}}) UNWIND $rows AS r
            MERGE (me)-[e:EXPECTS {{who: $me, kind: r.kind, rel: r.rel}}]->(x)
            SET e.strength = r.s, e.conf = 1.0, e.n = r.n + CASE WHEN $add THEN coalesce(e.n, 0) ELSE 0 END,
                e.t = $t, e.source = $source
            """, me=me, x=name, rows=rows, t=float(t), source=source, add=add)


def _count(pairs: Iterable[Tuple[str, Any]]) -> Dict[Tuple[str, str], int]:
    names = _names(_content())
    out: Dict[Tuple[str, str], int] = {}
    for rel, word in pairs:
        w = str(word or "").strip()
        w = w if is_node(w) else w.lower()
        if w:
            k = (rel, names.get(w, w))
            out[k] = out.get(k, 0) + 1
    return out


def _sig(links_: Dict[Tuple[str, str], int]) -> str:
    return json.dumps(sorted([r, k, n] for (r, k), n in links_.items()), ensure_ascii=False)


def _people(world: Any, me: str, names: Optional[List[str]]) -> List[Dict[str, Any]]:
    """这几个人看得出跟哪几类东西有关：[{who, sig, links}]。owns 只算 me 知道的那些东西。names 为 None = 所有人（全知）。"""
    content, out = _content(), []
    for r in _rows(world, """
        MATCH (p:Person) WHERE p.name <> $me AND ($names IS NULL OR p.name IN $names)
        OPTIONAL MATCH (:Person {name: $me})-[s:LAST_SAW]->(p)
        RETURN p.name AS who, s.sig AS sig, p.sells AS sells, p.skills AS skills, p.known_actions AS acts,
               [(p)-[:KNOWS]->(k:Recipe) | k.makes] AS recipes, p.routine AS routine, head([(p)-[:WORKS_AT]->(w:Location) | w.name]) AS works_at,
               [(p)-[:HAS_ITEM]->(i:Item) | coalesce(i.archetype, i.item_kind)] AS held,
               [(p)-[:OWNS]->(i:Item) WHERE $names IS NULL OR (:Person {name: $me})-[:KNOWS]->(i)
                | coalesce(i.archetype, i.item_kind)] AS owned,
               [(p)-[:KNOWS]->(f:Fact) | {name: f.name, text: f.text, kinds: f.kinds, m: f.mentions}] AS facts,
               [(p)-[g:REGARD]->(o:Person) WHERE coalesce(g.label, '') <> '' | o.name] AS close,
               [(p)-[:!KNOWS&!HAS_ITEM&!OWNS&!LOCATED_AT&!VISITED&!REGARD&!LAST_SAW&!EXPECTS&!READ]->(n)
                WHERE n.name IS NOT NULL AND NOT (n:Person OR n:Item OR n:Location OR n:Fact)
                  AND NOT any(l IN labels(n) WHERE l IN $private) | n.name] AS ties
        """, me=me, names=names, private=list(PRIVATE)):
        if not r.get("who"):
            continue
        got = [("has", k) for k in r.get("held") or []] + [("owns", k) for k in r.get("owned") or []]
        got += [("owns", g) for k in r.get("owned") or [] for g in _grows(k, content)]
        got += [("sells", k) for k in r.get("sells") or []] + [("skill", k) for k in _can_make(r, content)]
        got += [("knows", k) for f in r.get("facts") or [] for k in _fact_kinds(f)]
        got += [("knows", k) for f in r.get("facts") or [] for k in _fact_nodes(f) if k != node(r["who"])]
        got += [("close", node(o)) for o in r.get("close") or []] + [("tie", node(n)) for n in r.get("ties") or []]
        links_ = _count(got)
        links_.update({("works", node(p)): 1 for p in _workplaces(r)})
        out.append({"who": r["who"], "sig": r.get("sig"), "links": links_})
    return out


def _fact_kinds(f: Dict[str, Any]) -> List[str]:
    return kinds_in(f.get("text")) if f.get("kinds") is None else list(f["kinds"])  # 旧存档没打标签


def _fact_nodes(f: Dict[str, Any]) -> List[str]:
    """一条知识说到的节点：它自己，和话里提到的。"""
    return [node(x) for x in [f.get("name")] + [str(m).partition(":")[2] for m in f.get("m") or []] if x]


def meet(world: Any, me: str, names: Iterable[str], *, t: float = 0.0) -> None:
    """见到这几个人（认识的人开局也算）：他们跟什么有关，记成现在的样子。没变的不写库。"""
    names = sorted({n for n in names if n and n != me})
    if not names or _omniscient():
        return
    for p in _people(world, me, names):
        sig = _sig(p["links"])
        if p["sig"] == sig:
            continue
        _put(world, me, "Person", p["who"], p["links"], t=t, replace=PERSON_RELS)
        _rows(world, "MATCH (:Person {name: $me})-[s:LAST_SAW]->(:Person {name: $p}) SET s.sig = $sig",
              me=me, p=p["who"], sig=sig)


def saw_place(world: Any, me: str, loc: str, *, t: float = 0.0) -> None:
    """亲眼看过 loc：那里有哪几类东西、各几件，记成现在的样子。没变的不写库。"""
    if _omniscient():
        return
    rows = _rows(world, """
        MATCH (l:Location {name: $l}) OPTIONAL MATCH (:Person {name: $me})-[k:KNOWS]->(l)
        RETURN l.tags AS tags, k.sig AS sig, k IS NOT NULL AS known,
               [(i:Item)-[:LOCATED_AT]->(l) | coalesce(i.archetype, i.item_kind)] AS items
        """, me=me, l=loc)
    if not rows:
        return
    r = rows[0]
    links_ = _count([("has", k) for k in r.get("items") or []] + [("tag", k) for k in _tag_kinds(r.get("tags"))])
    sig = _sig(links_)
    if r.get("sig") == sig:
        return
    _put(world, me, "Location", loc, links_, t=t, replace=PLACE_RELS)
    if r.get("known"):
        _rows(world, "MATCH (:Person {name: $me})-[k:KNOWS]->(:Location {name: $l}) SET k.sig = $sig",
              me=me, l=loc, sig=sig)


def _tag_kinds(tags: Any) -> List[str]:
    """地点标签里是东西类别的那几个（home、outdoor 这类用途不算）。"""
    names = _names(_content())
    known = set(names) | set(names.values())
    return [w for w in (x.strip().lower() for x in str(tags or "").split(",")) if w in known]


def know_of(world: Any, me: str, places: Iterable[str], *, t: float = 0.0) -> None:
    """刚知道有这几个地方（还没去过）：标签写着的先记上。"""
    for r in _rows(world, "MATCH (l:Location) WHERE l.name IN $p AND coalesce(l.tags, '') <> '' "
                          "RETURN l.name AS l, l.tags AS tags", p=sorted(set(places))):
        links_ = _count([("tag", k) for k in _tag_kinds(r.get("tags"))])
        if links_:
            _put(world, me, "Location", r["l"], links_, t=t, source="told")


def heard_of(world: Any, me: str, beliefs: Dict[str, Tuple[Optional[str], Optional[str]]], *, t: float = 0.0,
             source: str = "told") -> None:
    """听说这几件东西在哪、在谁手上（没亲眼看见）：那里、那人就跟这类东西有关。"""
    if not beliefs or _omniscient():
        return
    kinds = {r["i"]: r["k"] for r in _rows(world, "MATCH (i:Item) WHERE i.name IN $n RETURN i.name AS i, "
                                                  "coalesce(i.archetype, i.item_kind) AS k", n=sorted(beliefs))}
    to: Dict[Tuple[str, str], List[Tuple[str, Any]]] = {}
    for i, (loc, holder) in beliefs.items():
        if holder or loc:
            to.setdefault(("Person", holder) if holder else ("Location", str(loc)), []).append(("has", kinds.get(i)))
    for (label, name), got in to.items():
        _put(world, me, label, str(name), _count(got), t=t, source=source, add=True)


def lost(world: Any, me: str, items: Iterable[str]) -> None:
    """这几件她原来以为在别处的，现在见到了（或者知道没了）：原来那里少一件，一件不剩就删掉那条。
    在改信念之前调。那里 / 那人下次见到时会整个重记一遍。"""
    rows = _rows(world, """
        MATCH (:Person {name: $me})-[s:KNOWS]->(i:Item) WHERE i.name IN $n
        RETURN s.loc AS loc, s.holder AS holder, coalesce(i.archetype, i.item_kind) AS k
        """, me=me, n=sorted(set(items)))
    left: Dict[Tuple[str, str], int] = {}
    for r in rows:
        name, w = r.get("holder") or r.get("loc"), str(r.get("k") or "").lower()
        if name and w:
            left[(name, canon(w))] = left.get((name, canon(w)), 0) + 1
    if not left:
        return
    _rows(world, """
        MATCH (me:Person {name: $me}) UNWIND $rows AS r
        MATCH ()-[e:EXPECTS]->(x) WHERE e.who = $me AND e.kind = r.kind AND e.rel = 'has' AND x.name = r.x
        OPTIONAL MATCH (me)-[k:KNOWS|LAST_SAW]->(x) SET k.sig = null
        WITH DISTINCT e, r SET e.n = coalesce(e.n, 1) - r.n
        WITH e WHERE e.n <= 0 DELETE e
        """, me=me, rows=[{"x": x, "kind": k, "n": n} for (x, k), n in left.items()])


def learned(world: Any, me: str, facts: Iterable[str], *, t: float = 0.0) -> None:
    """她知道了这几件事：话里提到的人和地方，跟这件事说的几类东西有关。"""
    for r in _rows(world, "MATCH (f:Fact) WHERE f.name IN $n RETURN f.name AS name, f.text AS text, "
                          "f.kinds AS kinds, f.mentions AS m",
                   n=sorted(set(facts))):
        if r.get("m") is None:
            r["m"] = mentions(world, r.get("text"))
        about = [("fact", k) for k in _fact_kinds(r) + _fact_nodes(r)]
        for x in r["m"]:
            label, _, name = str(x).partition(":")
            if name != me and label in ("Person", "Location"):
                _put(world, me, label, name, _count(a for a in about if a[1] != node(name)), t=t, source="fact")


def mentions(world: Any, text: Any) -> List[str]:
    """话里提到的节点：["Person:Bo", "Location:Market", "Item:Rod"]。建 Fact 时算一次，记在它上面。"""
    from knowledge import _mentions

    low = str(text or "").lower()
    return sorted({f"{r['label']}:{r['n']}" for r in _rows(
        world, "MATCH (x) WHERE x.name IS NOT NULL AND NOT any(l IN labels(x) WHERE l IN $p) "
               "RETURN x.name AS n, CASE WHEN x:Person THEN 'Person' WHEN x:Location THEN 'Location' "
               "ELSE labels(x)[0] END AS label", p=list(PRIVATE))
        if r.get("n") and (_mentions(low, str(r["n"])) or _mentions(low, _plain(r["n"])))})


def acquaintances(world: Any, me: str) -> List[str]:
    return [r["n"] for r in _rows(world, "MATCH (:Person {name: $me})-[:REGARD|LAST_SAW]->(p:Person) "
                                         "RETURN DISTINCT p.name AS n", me=me) if r.get("n")]


LINKS_V = 1


def backfill(world: Any) -> int:
    """旧存档没有这些边：照每个人已有的信念补一遍，只补一次。返回补了几个人。"""
    from knowledge import current_location

    rows = _rows(world, "MATCH (m {name: 'WorldMeta'}) RETURN max(coalesce(m.links_v, 0)) AS v")
    if rows and int(rows[0].get("v") or 0) >= LINKS_V:
        return 0
    people = [r["n"] for r in _rows(world, "MATCH (p:Person) WHERE NOT coalesce(p.knows_all, false) "
                                           "RETURN p.name AS n") if r.get("n")]
    for me in people:
        got: Dict[Tuple[str, str], List[Tuple[str, Any]]] = {}
        for r in _rows(world, "MATCH (:Person {name: $me})-[s:KNOWS]->(i:Item) RETURN s.loc AS loc, s.holder AS holder, "
                              "coalesce(i.archetype, i.item_kind) AS k", me=me):
            if r.get("holder") or r.get("loc"):
                key = ("Person", r["holder"]) if r.get("holder") else ("Location", r["loc"])
                got.setdefault(key, []).append(("has", r.get("k")))
        for (label, name), ks in got.items():
            _put(world, me, label, name, _count(ks), t=0.0)
        know_of(world, me, [r["l"] for r in _rows(
            world, "MATCH (:Person {name: $me})-[:KNOWS]->(l:Location) RETURN l.name AS l", me=me)])
        learned(world, me, [r["f"] for r in _rows(
            world, "MATCH (:Person {name: $me})-[:KNOWS]->(f:Fact) RETURN f.name AS f", me=me)])
        here = current_location(world, me)
        if here:
            saw_people(world, me, here)
        meet(world, me, acquaintances(world, me))
    _rows(world, "MATCH (m {name: 'WorldMeta'}) SET m.links_v = $v", v=LINKS_V)
    return len(people)


def saw_doing(world: Any, who: str, action: str, loc: str, *, t: float = 0.0) -> None:
    """who 在 loc 采集 / 做了一样东西：在场的人记住他会弄这个。"""
    from content import get_content

    content = get_content()
    rpg = (content.actions.get(action) or {}).get("rpg") or {}
    made = rpg.get("yield") or rpg.get("output") or {}
    kind = canon(made.get("archetype") or made.get("item_kind"), content)
    if not kind or not loc:
        return
    for r in _rows(world, "MATCH (w:Person)-[:LOCATED_AT]->(:Location {name: $l}) WHERE w.name <> $who "
                          "AND NOT EXISTS { MATCH (:Person {name: $who, invisible: true}) } RETURN w.name AS w", l=loc, who=who):
        if r.get("w"):
            _expect(world, r["w"], who, kind, "does", strength=SEEN_DOING, conf=0.9, t=t, source="seen",
                    more=SEEN_AGAIN)


def asked(world: Any, me: str, who: str, kind: str, *, t: float, useful: bool) -> None:
    _expect(world, me, who, canon(kind), "asked", strength=1.0 if useful else 0.0, conf=1.0, t=t, source="seen")


def told_by(world: Any, me: str, by: str) -> str:
    """by 告诉过她的（东西在哪、谁和哪里跟什么有关）的指纹：聊之前、之后各取一次，变了就是问得有用。"""
    rows = _rows(world, "MATCH (:Person {name: $me})-[r:KNOWS|EXPECTS]->() WHERE r.source = $s "
                        "RETURN count(r) AS n, sum(coalesce(r.t, 0)) AS t", me=me, s=f"told:{by}")
    return f"{rows[0].get('n') or 0}/{rows[0].get('t') or 0}" if rows else ""


# ---------- 她觉得哪些人、哪些地方有关 ----------

def _knows_all(world: Any, me: str) -> bool:
    return _omniscient() or bool((_rows(
        world, "MATCH (p:Person {name: $me}) RETURN coalesce(p.knows_all, false) AS a", me=me) or [{}])[0].get("a"))


def _entries(world: Any, me: str, kinds: Iterable[str]) -> List[Dict[str, Any]]:
    """她名下这几类的那几条联系（走索引）。"""
    return _rows(world, """
        MATCH ()-[e:EXPECTS]->(x)
        WHERE e.who = $me AND e.kind IN $kinds
        RETURN x.name AS n, x:Person AS person, e.kind AS kind, e.rel AS rel, e.strength AS s, e.conf AS c, e.t AS t
        """, me=me, kinds=sorted(kinds))


def impressions(world: Any, me: str, kinds: Iterable[str]) -> List[Dict[str, Any]]:
    """她觉得哪些地方有这几类东西，却未必见过：别人说的、知道的事里提到的、地点标签写着的（agent/coarse.py）。"""
    return _rows(world, """
        MATCH ()-[e:EXPECTS]->(l:Location)
        WHERE e.who = $me AND e.kind IN $kinds AND e.rel IN ['told', 'fact', 'tag'] AND e.conf > 0
        OPTIONAL MATCH (:Person {name: $me})-[k:KNOWS]->(l)
        RETURN l.name AS n, e.kind AS kind, e.rel AS rel, e.strength AS s, e.conf AS c, coalesce(k.seen, false) AS looked
        """, me=me, kinds=sorted(kinds))


def _truth(world: Any, me: str, kinds: Iterable[str]) -> List[Dict[str, Any]]:
    """全知的人：同样的几条，照实情现查（不存印象）。"""
    kinds, names = set(kinds), _names(_content())
    words = sorted({a for a, k in names.items() if k in kinds} | kinds)
    out = [{"n": p["who"], "person": True, "kind": k, "rel": rel, "s": VALUE[rel], "c": 1.0}
           for p in _people(world, me, None) for (rel, k) in p["links"] if k in kinds]
    out += [{"n": r["l"], "person": False, "kind": names.get(r["k"], r["k"]), "rel": "has", "s": HERE, "c": 1.0}
            for r in _rows(world, "MATCH (i:Item)-[:LOCATED_AT]->(l:Location) "
                                  "WHERE toLower(coalesce(i.archetype, i.item_kind)) IN $w "
                                  "RETURN DISTINCT l.name AS l, toLower(coalesce(i.archetype, i.item_kind)) AS k", w=words)]
    return out + [r for r in _entries(world, me, kinds) if r["rel"] in ("asked", "told", "does")]


def _weights(world: Any, me: str, subjects: Iterable[str]) -> Dict[str, float]:
    """要翻哪几个对象名下的联系、各有多有关：一类东西 → 相关的几类；一个节点 → 它自己，
    物品再加上它那一类的，她知道的知识再加上它说的几样。"""
    out: Dict[str, float] = {}

    def add(more: Dict[str, float], by: float) -> None:
        for k, w in more.items():
            out[k] = max(out.get(k, 0.0), w * by)

    add(related([k for k in subjects if not is_node(k)], _content()), 1.0)
    for k in subjects:
        if not is_node(k):
            continue
        add({k: 1.0}, 1.0)
        x = place_of(world, me, said(k)) or {}
        if x.get("kind"):
            add(related([x["kind"]], _content()), 0.5)
        elif x.get("label") == "Fact" and x["known"]:
            add(related(x["kinds"], _content()), 0.5)
            add({node(str(m).partition(":")[2]): 1.0 for m in x["mentions"]}, 0.6)
    return out


def _haunts(world: Any, me: str, who: str) -> List[str]:
    """她以为 who 常在哪：他干活的地方，和她知道的事里跟他一起提到的地方（"Milo 在集市做生意"）。"""
    return list(dict.fromkeys(said(r["k"]) for r in _rows(world, """
        MATCH (:Person {name: $me})-[e:EXPECTS {rel: 'works'}]->(:Person {name: $p}) RETURN e.kind AS k
        UNION ALL
        MATCH (:Person {name: $p}) MATCH (:Person {name: $me})-[e:EXPECTS {rel: 'fact', kind: $node}]->(l:Location)
        RETURN l.name AS k
        """, me=me, p=who, node=node(who))))


def links(world: Any, me: str, kinds: Iterable[str]) -> List[Dict[str, Any]]:
    """跟这几个对象有关的人和地方：[{who | where, kind, rel, score（0–1，不算路程）, at, looked, told, asked}]。
    对象是一类东西（"fish"）或图里任意一个节点（"node:Finn"）。
    从对象出发：只看她名下跟它们连着的那几条，没有联系的人和地方碰都不碰。
    几条路都通到他，分数叠加；kind / rel 是最强的那条。who 的 at 是她以为他在哪（None = 没印象）。"""
    kinds, content = list(dict.fromkeys(canon(k) for k in kinds if k)), _content()
    weight = _weights(world, me, kinds)
    if not weight:
        return []
    themselves = {said(k) for k in kinds if is_node(k)}
    asking, everyone = {canon(k, content) for k in kinds}, _knows_all(world, me)
    read = _truth if everyone else _entries
    ways: Dict[Tuple[str, str], Dict[str, Tuple[float, str]]] = {}  # 每个 → {rel: (多强, 类别)}
    asked_at: Dict[str, Tuple[float, bool]] = {}

    def put(key: Tuple[str, str], rel: str, value: float, kind: str) -> None:
        got = ways.setdefault(key, {})
        if value > got.get(rel, (0.0, ""))[0]:
            got[rel] = (value, kind)

    def total(key: Tuple[str, str]) -> float:
        left = 1.0
        for s, _ in ways.get(key, {}).values():
            left *= 1.0 - min(s, 1.0)
        return 1.0 - left

    for r in read(world, me, weight):
        if r["rel"] == "asked":
            if r["kind"] in asking:
                asked_at[r["n"]] = (float(r.get("t") or 0), bool(r.get("s")))
            continue
        put(("who" if r.get("person") else "where", r["n"]), r["rel"],
            float(r.get("s") or 0) * float(r.get("c") or 0) * weight[r["kind"]], r["kind"])
    for k in kinds:
        if is_node(k):  # 找一个人：他常在的地方（不是人的，没有这种边）
            for place in _haunts(world, me, said(k)):
                put(("where", place), "haunt", HAUNT, k)
    ways = {key: got for key, got in ways.items() if key[1] not in themselves}  # 打听的就是它
    places = {node(n): n for (what, n) in ways if what == "where" and total((what, n)) > 0}
    for r in read(world, me, places) if places else []:  # 再走一步：在这些地方干活的人
        if r["rel"] == "works":
            place = ("where", places[r["kind"]])
            put(("who", r["n"]), "near", WORKS * total(place), max(ways[place].values())[1])
    friends = {node(n): (total((what, n)), max(ways[(what, n)].values())[1]) for (what, n) in ways if what == "who"}
    for r in read(world, me, friends) if friends else []:  # 跟这些人亲近的：渔夫的好朋友多半也知道点鱼的事
        if r["rel"] == "close" and r["n"] not in themselves:
            hot, kind = friends[r["kind"]]
            put(("who", r["n"]), "friend", CLOSE * hot, kind)
    info = {(r["what"], r["n"]): r for r in _rows(world, """
        MATCH (me:Person {name: $me})
        MATCH (x:Person) WHERE x.name IN $who AND x.name <> $me AND coalesce(x.hp, 1) >= 1
        OPTIONAL MATCH (me)-[s:LAST_SAW]->(x)
        OPTIONAL MATCH (x)-[:LOCATED_AT]->(l:Location)
        RETURN 'who' AS what, x.name AS n, CASE WHEN $all THEN l.name ELSE s.loc END AS at, false AS looked
        UNION ALL
        MATCH (me:Person {name: $me}) MATCH (x:Location) WHERE x.name IN $where
        OPTIONAL MATCH (me)-[k:KNOWS]->(x)
        RETURN 'where' AS what, x.name AS n, x.name AS at, $all OR coalesce(k.seen, false) AS looked
        """, me=me, all=everyone, who=[n for w, n in ways if w == "who"], where=[n for w, n in ways if w == "where"])}
    out = []
    for key, got in ways.items():
        row, score = info.get(key), total(key)
        if row is None or score <= 0:
            continue
        rel, (_, kind) = max(got.items(), key=lambda kv: kv[1])
        x = {key[0]: key[1], "rel": rel, "kind": kind, "at": row.get("at"), "score": score}
        if key[0] == "where":
            x.update(looked=bool(row.get("looked")), told=got.get("told", (0.0, ""))[0] > 0,
                     haunt="haunt" in got)
        if key[1] in asked_at:
            x["asked"], useful = asked_at[key[1]]
            x["score"] *= 1.0 if useful else 0.5
        x["score"] = round(x["score"], 4)
        out.append(x)
    return sorted(out, key=lambda x: (-x["score"], x.get("who") or x.get("where")))


def _next_ring(world: Any, me: str, every: bool, ring: List[str], before: List[str]) -> List[Dict[str, Any]]:
    """这一圈地方再往外一跳、她知道的地方：[{n, looked}]。"""
    return _rows(world, """
        MATCH (a:Location)-[:ADJACENT_TO]-(b:Location) WHERE a.name IN $ring AND NOT b.name IN $before
        WITH DISTINCT b OPTIONAL MATCH (:Person {name: $me})-[k:KNOWS]->(b)
        WITH b, k WHERE $all OR k IS NOT NULL
        RETURN b.name AS n, $all OR coalesce(k.seen, false) AS looked ORDER BY n
        """, me=me, all=every, ring=ring, before=before)


def _anyone(world: Any, me: str, ring: List[str], subjects: List[str], since: float) -> List[str]:
    """她以为在这一圈地方的熟人（最近没为这个问过的）。"""
    return [r["n"] for r in _rows(world, """
        MATCH (me:Person {name: $me})-[s:LAST_SAW]->(p:Person)
        WHERE s.loc IN $ring AND coalesce(p.hp, 1) >= 1 AND NOT p.name IN $not AND NOT EXISTS {
            MATCH (me)-[e:EXPECTS]->(p) WHERE e.rel = 'asked' AND e.kind IN $k AND e.t > $since }
        RETURN p.name AS n ORDER BY n LIMIT 5
        """, me=me, ring=ring, k=subjects, since=since, **{"not": [said(k) for k in subjects]})]


def suggest(world: Any, me: str, kinds: Iterable[str], *, now: float = 0.0, limit: int = LIMIT,
            skip: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """眼下最该去看的地方、最该去问的人（联系强弱算上路程），排好序。
    不给：看过了的地方（那里的东西她已经知道、规划过了）、走不到的（只隔着锁着的门的除外）、找不着人的、刚问过的、还不认识的玩家。
    一条线索都没有（或者说不出要什么）才给没去看过的地方，近的在前；找的是具体一个节点时，附近的熟人也可以问问。
    路程：从她在的地方一圈圈往外走，找齐了、剩下的再近也比不过了就停，不走遍她知道的整张图。"""
    from inner_life import is_player_name, knows_player
    from knowledge import current_location

    here = current_location(world, me)
    if not here:
        return []
    kinds = [canon(k) for k in kinds if k]
    nodes = [k for k in kinds if is_node(k)]
    want: Dict[str, List[Dict[str, Any]]] = {}
    for x in links(world, me, kinds):
        if "where" in x:
            if x["where"] == here or x["where"] in skip or (x["looked"] and not x["told"] and not x["haunt"]) or (
                    "asked" in x and now - x["asked"] < ASK_AGAIN):
                continue
        elif not x["at"] or x["score"] < WEAK or ("asked" in x and now - x["asked"] < ASK_AGAIN) or (
                is_player_name(world, x["who"]) and not knows_player(world, me, x["who"])):
            continue
        want.setdefault(str(x["at"]), []).append(x)
    out: List[Dict[str, Any]] = []
    fresh: List[Dict[str, Any]] = []
    every = _knows_all(world, me)
    ring, before, d = [here], [], 0
    while ring and d <= MAX_HOPS:
        for place in ring:
            out += [dict(x, hops=d, score=round(x["score"] / (1.0 + d / FAR_HOPS), 4)) for x in want.pop(place, [])]
        out.sort(key=lambda x: (-x["score"], x["hops"], x.get("who") or x.get("where")))
        if want:
            most = max(x["score"] for xs in want.values() for x in xs) / (1.0 + (d + 1) / FAR_HOPS)
            if len(out) >= limit and out[limit - 1]["score"] >= most:
                break
        elif out or len(fresh) >= limit:
            break
        if nodes and not out and not want:
            fresh += [{"who": p, "at": ring[0], "hops": d, "kind": nodes[0], "score": round(ANYONE / (1.0 + d / FAR_HOPS), 4)}
                      for p in _anyone(world, me, ring, nodes, now - ASK_AGAIN)
                      if not is_player_name(world, p) or knows_player(world, me, p)]
        got = _next_ring(world, me, every, ring, before + ring)
        d += 1
        fresh += [{"where": r["n"], "at": r["n"], "looked": False, "hops": d,
                   "score": round(UNKNOWN_PLACE / (1.0 + d / FAR_HOPS), 4)} for r in got if not r["looked"]]
        ring, before = [r["n"] for r in got], ring
    # 有联系却走不到的地方，要是只隔着锁着的门：不丢掉，当它再远一步（去不了时，看的人会接着去打听那扇门）
    shut = [p for p, xs in want.items() if any("where" in x for x in xs)]
    if shut and not ring:
        behind = {r["n"] for r in _rows(world, "MATCH (l:Location)-[:LOCKED_ADJACENT_TO]-() WHERE l.name IN $p "
                                               "RETURN DISTINCT l.name AS n", p=shut)}
        only = not out
        out += [dict(x, hops=d, score=round(x["score"] / (1.0 + d / FAR_HOPS), 4), behind=True)
                for p in sorted(behind) for x in want[p] if "where" in x]
        out.sort(key=lambda x: (-x["score"], x["hops"], x.get("who") or x.get("where")))
        if only and out:  # 只剩锁着的门后面的地方（多半就是她要过的那扇门）：别处也去看看、问问，不然就在这里死等
            out = out[:1] + suggest(world, me, kinds, now=now, limit=max(1, limit - 1), skip=[*skip, *behind])
    return (out or sorted(fresh, key=lambda x: -x["score"]))[:limit]


def looked_for(world: Any, me: str, loc: str, *, t: float = 0.0) -> None:
    """到了一个地方看过一圈：听说这里有的，传闻用过了（有的话，看见的已经记下），不再拿它当线索；
    她在找的人（去过以为他在的地方、不在）常来这里却不在：记上来这里找过，一天内不再为他来。"""
    if _rows(world, "MATCH (:Person {name: $me})-[e:EXPECTS {rel: 'told'}]->(:Location {name: $l}) WHERE e.conf > 0 "
                    "RETURN e.kind AS kind", me=me, l=loc):
        _rows(world, "MATCH (:Person {name: $me})-[e:EXPECTS {rel: 'told'}]->(:Location {name: $l}) SET e.conf = 0.0",
              me=me, l=loc)
    for r in _rows(world, """
        MATCH (me:Person {name: $me})-[s:LAST_SAW]->(p:Person) WHERE s.loc = ''
        MATCH (me)-[:EXPECTS {rel: 'works', kind: $at}]->(p)
        OPTIONAL MATCH (me)-[e:EXPECTS {rel: 'asked', kind: $node + p.name}]->(:Location {name: $l})
        WITH p, e WHERE e IS NULL OR e.t < $since RETURN p.name AS p
        """, me=me, l=loc, at=node(loc), node=NODE, since=t - ASK_AGAIN):
        _expect(world, me, loc, node(r["p"]), "asked", strength=0.0, conf=1.0, t=t, source="seen")


# ---------- 说出来、传给别人 ----------

def why(x: Dict[str, Any]) -> str:
    """这条联系说成半句话。"""
    kind = said(x.get("kind"))
    return {"haunt": f"{kind} is often there", "close": f"close to {kind}", "tie": f"has to do with {kind}",
            "seen": f"{kind} was there when last seen", "holds": f"has {kind}", "way": "you know the way",
            "sells": f"sells {kind}", "does": f"seen getting or making {kind}",
            "has": f"had {kind} when last seen" if "who" in x else f"{kind} there",
            "told": f"said to have to do with {kind}",
            "owns": f"owns {kind}", "skill": f"can make {kind}", "knows": f"knows about {kind}",
            "fact": f"goes with {kind}, from what you know", "tag": f"a place for {kind}",
            "works": f"works at {kind}", "near": f"works where there is {kind}",
            "friend": f"close to someone who has to do with {kind}"}.get(str(x.get("rel") or ""), "")


def gaps(world: Any, me: str, kinds: Iterable[str], *, now: float = 0.0) -> List[Dict[str, Any]]:
    """卡住时的线索，写成缺口（goal_planner 的 gaps）：ask 去问谁，explore 去看哪里；先后就是推荐的先后。
    没有线索的：给没去看过的地方，近的在前。"""
    kinds = [k for k in kinds if k]
    out: List[Dict[str, Any]] = []
    for x in suggest(world, me, kinds, now=now):
        if "who" in x:
            out.append({"kind": "ask", "what": x["who"], "about": kinds[0], "why": why(x)})
        else:
            out.append({"kind": "explore", "what": x["where"], **({"why": why(x)} if x.get("rel") else {}),
                        **({"behind": True} if x.get("behind") else {}),
                        **({"look_for": said(x["kind"])} if x.get("haunt") else {})})
    return out


def lead_text(gap: Dict[str, Any], i: str = "I") -> str:
    """ask / explore / helper 这几种缺口说成一句话。i："I" 或 "You"。"""
    because = f" ({gap['why']})" if gap.get("why") else ""
    if gap.get("kind") == "helper":
        import asking

        return f"{gap.get('what')}{because} could help with {asking.subject(gap['cond'])}"
    if gap.get("kind") == "ask":
        return f"{gap.get('what')}{because} may know about {said(gap.get('about'))}"
    if gap.get("look_for"):
        return f"{i} could look for {gap['look_for']} at {gap.get('what')}{because}"
    return f"{i} haven't looked around {gap.get('what')} yet{because}"


def goals(gaps_: Iterable[Dict[str, Any]], limit: int = 0) -> List[Dict[str, Any]]:
    """缺口里现在就能试的几步，写成目标，先后不变。limit：去问、去看的最多几条（0 = 都要）。
    知道谁能办到（helper）就先去托他，为同一件事去打听的那几条不用了。"""
    import asking

    gaps_ = open_ways(gaps_)
    out: List[Dict[str, Any]] = [asking.step(g) for g in gaps_ if g.get("kind") == "helper"]
    led = 0
    for gap in gaps_:
        if not gap.get("what"):
            continue
        if gap.get("kind") == "unread":
            out.append({"goal": "Perform action", "target_entity": "read", "args": [str(gap["what"])],
                        "reason": f"It might tell me how to get on: I haven't read {gap['what']} yet"})
        if gap.get("kind") not in ("ask", "explore") or (limit and led >= limit):
            continue
        led += 1
        if gap["kind"] == "ask":
            out.append({"goal": "Gain information", "target_entity": str(gap["what"]),
                        "topic": gap.get("topic") or topic(gap["about"]), "about": str(gap["about"]),
                        "reason": lead_text(gap)})
            continue
        for place in str(gap["what"]).split(", "):  # 旧存档里几个地方写成一条
            out.append({"goal": "Go to location", "target_entity": place,
                        "reason": lead_text(dict(gap, what=place))
                        + ("" if gap.get("look_for") else "; what I need might be there")})
    return out


def open_ways(gaps_: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """缺口里还该列出来的：缺的那条已经知道谁能办到，就不再为它去问别人。"""
    gaps_ = list(gaps_)
    sure = [c for g in gaps_ if g.get("kind") == "helper" for chain in g.get("for") or [] for c in chain]
    if not sure:
        return gaps_
    return [g for g in gaps_ if g.get("kind") != "ask"
            or not all(any(c in sure for c in chain) for chain in g.get("for") or [])]


def same_step(lead: Dict[str, Any], goal: Dict[str, Any]) -> bool:
    """她选的 goal 就是 lead 这一步（话怎么说、为什么不算）。去托人的：直接去找他说这件事也算。"""
    if lead.get("ask_from"):
        import asking
        import refer

        if goal.get("goal") == "Achieve":
            return goal.get("ask_from") == lead["ask_from"] and goal.get("conditions") == lead["conditions"]
        said_, cond = refer.plain(goal.get("topic")), lead["conditions"][0]
        what = str(cond.get("entity") or "") if cond.get("op") != "has_item" else asking.subject(cond)
        return (goal.get("goal") == "Gain information" and goal.get("target_entity") == lead["ask_from"]
                and bool(refer.plain(what)) and refer.plain(what) in said_)
    return (lead["goal"] == goal.get("goal") and lead["target_entity"] == goal.get("target_entity")
            and (not lead.get("args") or lead["args"] == [str(a) for a in goal.get("args") or []]))


def choices(gaps_: Iterable[Dict[str, Any]]) -> str:
    """决策提示词：卡住的事有哪几条路可试，照决策的写法写，走哪条（或者别的办法）由她自己定。"""
    from decision_goals import phrase

    import asking

    out = []
    for gap in open_ways(gaps_):
        for g in goals([gap]):
            if g.get("ask_from"):
                what = asking.subject(g["conditions"][0])
                how = (f"Get {what} with method 'ask' from {g['ask_from']}" if g["conditions"][0].get("op") == "has_item"
                       else f"Talk {g['ask_from']}, topic \"ask for help: {what}\"")
                out.append(how + (f" ({gap['why']})" if gap.get("why") else ""))
                continue
            how = phrase({k: v for k, v in g.items() if k in ("goal", "target_entity", "args")})
            if g.get("topic"):
                how += f", topic \"{g['topic']}\""
            out.append(how + (f" ({gap['why']})" if gap.get("why") else ""))
    return "; ".join(dict.fromkeys(out))


def topic_about(gaps_: Iterable[Dict[str, Any]], who: str, words: str) -> str:
    """她去找 who 说 words：是不是为了卡着的那件事去打听的。是就返回打听哪类东西。"""
    asks = [g for g in gaps_ if g.get("kind") == "ask" and g.get("about")]
    for g in asks:
        if g.get("what") == who or said(g["about"]).lower() in str(words or "").lower():
            return str(g["about"])
    return ""


def topic(kind: str) -> str:
    return f"where to find {said(kind)}, or who would know" if is_node(kind) else f"where or how to get {said(kind)}"


def _firsthand(world: Any, me: str, subject: str) -> List[Dict[str, Any]]:
    """问的就是这个节点，而她自己知道它在哪 / 在谁手上 / 怎么走。"""
    x = place_of(world, me, said(subject)) if is_node(subject) else None
    if not x or not x["known"] or not (x["loc"] or x["holder"]) or x["kind"] == "door":
        return []  # 门在哪不用问：来问的是怎么过去
    out = {"kind": subject, "score": 1.0, "rel": "way" if x["label"] == "Location" else "holds" if x["holder"] else "seen"}
    return [dict(out, who=x["holder"]) if x["holder"] else dict(out, where=x["loc"])]


def subjects_of(world: Any, me: str, name: str) -> List[str]:
    """打听 name 这样东西时该翻哪几个对象：它自己，和 me 知道的事里跟它一起说到的几样东西。"""
    out = [node(name)]
    for r in _rows(world, "MATCH (:Person {name: $me})-[:KNOWS]->(f:Fact) WHERE $x IN f.mentions "
                          "RETURN f.text AS text, f.kinds AS kinds, f.mentions AS m ORDER BY f.name",
                   me=me, x=f"Item:{name}"):
        out += _fact_kinds(r) + [node(str(m)[len("Item:"):]) for m in r["m"] if str(m).startswith("Item:")]
    return list(dict.fromkeys(out))


def answers(world: Any, me: str, kinds: Iterable[str], *, asker: str = "", limit: int = LIMIT) -> List[Dict[str, Any]]:
    """别人来问这个对象，她说得出的几条：自己就知道的在前，再是最有关的。"""
    kinds = [canon(k) for k in kinds if k]
    out = [x for k in kinds for x in _firsthand(world, me, k)]
    kinds = list(dict.fromkeys(x for k in kinds for x in ([canon(s) for s in subjects_of(world, me, said(k))]
                                                          if is_node(k) else [k])))
    have = {x.get("who") or x.get("where") for x in out}
    out += [x for x in links(world, me, kinds) if (x.get("who") or x.get("where")) not in have]
    return [x for x in out if x["score"] > 0 and x.get("who") != asker][:limit]


def tip_about(x: Dict[str, Any], subject: str) -> str:
    """指点 x 时说的是哪一类：来问鱼，她知道的是塔里有鱼竿，就说鱼竿。问的是一个节点就还是那个节点。"""
    return subject if is_node(subject) or is_node(x.get("kind")) else str(x.get("kind") or subject)


def is_guess(x: Dict[str, Any], subject: str) -> bool:
    """指点去看的这个地方是不是猜的：只有自己见过那里有、知道路、知道那人常在那儿，说的又正是问的这样，才算有把握；
    听来的事里一起提到的、看着像的、跟它有关的别的东西，都是猜的。指点去问谁的不算猜。"""
    return "where" in x and not (x.get("rel") in ("seen", "way", "has", "haunt") and canon(x.get("kind")) == canon(subject))


def _last_seen(world: Any, me: str, who: Optional[str]) -> str:
    """指给别人的那个人在哪：她说得出就说，不知道就写明不知道（不写，大模型会编一个地方，让人白跑）。"""
    if not who or who == me:
        return ""
    at = whereabouts(world, me, who)[1]
    return f"; you last saw them at {at}" if at else "; you don't know where they are now: say you don't"


def answer_note(world: Any, me: str, asker: str, kind: str, about: str = "") -> str:
    """asker 是来打听 kind 的：她知道什么（给回话的提示词），和怎么把说出口的那条写进 JSON 的 "tips"。"""
    known = [f"{x.get('who') or x.get('where')} ({why(x)}{_last_seen(world, me, x.get('who'))}; "
             f"about: {tip_about(x, kind)})" for x in answers(world, me, [kind], asker=asker)]
    body = (f"What you know about it: {'; '.join(known)}." if known
            else "You don't know of any person or place that has to do with it: say so plainly.")
    return (f"{asker} wants to know {about or topic(kind)}. {body} Never make up a person or a place, or where someone is. For each person or place "
            f'you point them to, add {{"about": "<about>", "who": "<person>"}} or {{"about": "<about>", "where": "<place>"}} '
            f'to a "tips" list in the JSON (the exact names and "about" words above); no tips if you point them nowhere.')


def tips_list(raw: Any) -> List[Dict[str, str]]:
    out = []
    for x in raw if isinstance(raw, list) else []:
        if isinstance(x, dict) and x.get("about") and (x.get("who") or x.get("where")):
            out.append({k: str(x[k]).strip()[:80] for k in ("about", "who", "where") if x.get(k)})
    return out[:LIMIT]


def spoken_tips(world: Any, speaker: str, listener: str, lines: Iterable[Dict[str, Any]]) -> List[Dict[str, str]]:
    """listener 是来打听的（asking.py 的话题）：speaker 台词里点到名的、他确实觉得有关的人和地方。
    大模型说出口了却漏写 "tips" 时靠这个。"""
    import asking
    from knowledge import _mentions

    about = asking.topic_of(world, listener) or {}
    if about.get("to") != speaker or not about.get("about"):
        return []
    said = " ".join(str(x.get("text") or "") for x in lines if x.get("speaker") == speaker).lower()
    out = []
    for x in answers(world, speaker, [about["about"]], asker=listener):
        key = "who" if "who" in x else "where"
        if _mentions(said, x[key]):
            out.append({"about": tip_about(x, str(about["about"])), key: x[key]})
    return out


def pass_on(world: Any, speaker: str, listener: str, tips: Iterable[Dict[str, str]], *, t: float = 0.0) -> List[str]:
    """speaker 说出口的指点记成 listener 的印象。只收世界里真有、speaker 也认识的人和地方，和真有的类别；
    编出来的不算。返回记下的几句话。"""
    from content import get_content
    from job_board import known_kind
    from knowledge import know_places

    content, noted, subjects = get_content(), [], {}
    if _omniscient():
        return []
    for tip in tips:
        kind = canon(tip.get("about"), content)
        if not is_node(kind) and not known_kind(world, kind) and place_of(world, speaker, str(tip.get("about"))):
            kind = node(tip["about"])  # 直接写了名字
        name = str(tip.get("who") or tip.get("where") or "").strip()
        if not kind or not name:
            continue
        if is_node(kind):
            if kind not in subjects:
                subjects[kind] = place_of(world, speaker, said(kind))
            if subjects[kind] is None:
                continue
        elif not known_kind(world, kind):
            continue
        label = "Person" if tip.get("who") else "Location"
        rows = _rows(world, f"""
            MATCH (me:Person {{name: $me}}) MATCH (x:{label}) WHERE toLower(x.name) = toLower($n)
            OPTIONAL MATCH (me)-[r:KNOWS|REGARD|LAST_SAW]->(x)
            WITH x, coalesce(me.knows_all, false) AS every, count(r) AS n,
                 head(collect(CASE WHEN type(r) = 'LAST_SAW' THEN r.loc END)) AS at
            RETURN x.name AS n, n > 0 OR every AS known, at LIMIT 1
            """, me=speaker, n=name)
        first = subjects.get(kind) or {}
        sure = bool(first.get("known")) and name.lower() in (
            str(first.get("loc") or "").lower(), str(first.get("holder") or "").lower())  # 问的就是它，speaker 知道在哪
        mine = label == "Person" and first.get("holder") == speaker and name.lower() == speaker.lower()  # 就在我手上
        if not rows or not (rows[0].get("known") or sure) or rows[0]["n"] == listener or (
                rows[0]["n"] == speaker and not mine):
            continue
        name = rows[0]["n"]
        if sure:
            noted.append(_pass_place(world, speaker, listener, first, t=t))
            if first["label"] == "Location":
                continue
        backed = any((x.get("who") or x.get("where")) == name and x["score"] > 0 for x in links(world, speaker, [kind]))
        _expect(world, listener, name, kind, "told", strength=1.0, conf=GUESS if tip.get("guess") else TOLD if backed else HEARSAY, t=t,
                source=f"told:{speaker}")
        if label == "Location":
            know_places(world, listener, [name])
        elif rows[0].get("at"):  # 顺带说了上次在哪见到他：她自己没印象才用
            know_places(world, listener, [rows[0]["at"]])
            _rows(world, """
                MATCH (me:Person {name: $me}) MATCH (p:Person {name: $p}) MERGE (me)-[s:LAST_SAW]->(p)
                SET s.t = CASE WHEN coalesce(s.loc, '') = '' THEN $t ELSE s.t END,
                    s.loc = CASE WHEN coalesce(s.loc, '') = '' THEN $loc ELSE s.loc END
                """, me=listener, p=name, loc=rows[0]["at"], t=float(t))
        if not sure:
            noted.append(f"{name} has to do with {said(kind)}")
    return noted


def _pass_place(world: Any, speaker: str, listener: str, x: Dict[str, Any], *, t: float) -> str:
    """speaker 知道 x 在哪，告诉了 listener：记成她的信念（人 → LAST_SAW，东西 → KNOWS，地方 → 连同去那里的路）。"""
    from knowledge import know_places, learn

    name = x["name"]
    if x["label"] == "Person":
        know_places(world, listener, [x["loc"]])
        _rows(world, """
            MATCH (me:Person {name: $me}) MATCH (p:Person {name: $p}) MERGE (me)-[s:LAST_SAW]->(p)
            SET s.loc = $loc, s.t = $t
            """, me=listener, p=name, loc=x["loc"], t=float(t))
        return f"{name} was last seen at {x['loc']}"
    if x["label"] == "Item":
        learn(world, listener, {name: (x["loc"], x["holder"])}, t=t, source=f"told:{speaker}")
        return f"{x['holder']} has {name}" if x["holder"] else f"{name} is at {x['loc']}"
    way = _rows(world, """
        MATCH (:Person {name: $me})-[:LOCATED_AT]->(a:Location) MATCH (b:Location {name: $n}) WHERE a <> b
        MATCH p = shortestPath((a)-[:ADJACENT_TO*..60]-(b))
        UNWIND nodes(p) AS l MATCH (:Person {name: $me})-[:KNOWS]->(l) RETURN l.name AS n
        """, me=speaker, n=name)
    know_places(world, listener, [name] + [r["n"] for r in way])
    return f"how to get to {name}"


def tell_all(world: Any, speaker: str, listener: str, kind: str, *, t: float = 0.0) -> List[str]:
    """不用大模型时：speaker 把自己知道的几条照实告诉 listener。"""
    return pass_on(world, speaker, listener, [
        {"about": tip_about(x, kind), **({"who": x["who"]} if "who" in x else {"where": x["where"]})}
        for x in answers(world, speaker, [kind], asker=listener)], t=t)


HEAT_STEP, HEAT_LAYERS = 0.5, 3  # 隔一层打几折；最多走几层


def seeds(world: Any, texts: Iterable[Any]) -> List[str]:
    """几段话（她想要什么、眼下的目标）里提到的节点和类别：heat 从这些出发。"""
    said_ = " ".join(str(x) for x in texts if x)
    return [*mentions(world, said_), *(f"kind:{canon(k)}" for k in kinds_in(said_))] if said_.strip() else []


def heat(world: Any, me: str, start: Iterable[str]) -> Dict[str, float]:
    """她知道的东西跟 start 关系多近，间接的也算：{"Person:Bo" | "Item:Rod" | "Location:Market" | "Fact:X" | "kind:fish": 0–1}。
    同一件事里提到的、东西和它在的地方、人和上次见到他的地方、东西和它那一类，都算挨着；她记着的联系（EXPECTS：谁会弄、
    卖、懂这个，在哪干活，跟谁亲近）也算：要了解鱼，鱼竿、渔夫都热，渔夫的好朋友也有一点。每隔一层打折，几条路都通到的叠加。
    一件事提到的越多，传过去的越少（"那晚在场的有六个人"说明不了谁更有关）。只走她知道的，用的时候算，不存。"""
    start = [x for x in start if x]
    if not start:
        return {}
    groups: List[Tuple[str, List[str]]] = []
    for r in _rows(world, "MATCH (:Person {name: $me})-[:KNOWS]->(f:Fact) RETURN f.name AS n, f.mentions AS m, f.kinds AS k "
                          "ORDER BY n", me=me):
        groups.append((f"Fact:{r['n']}", [*(r["m"] or []), *(f"kind:{canon(k)}" for k in r["k"] or [])]))
    for r in _rows(world, "MATCH (:Person {name: $me})-[b:KNOWS]->(i:Item) RETURN i.name AS n, b.loc AS l, b.holder AS h, "
                          "i.item_kind AS k ORDER BY n", me=me):
        item = f"Item:{r['n']}"
        groups += [("", [item, x]) for x in (r["l"] and f"Location:{r['l']}", r["h"] and f"Person:{r['h']}",
                                             r["k"] and f"kind:{canon(r['k'])}") if x]
    for r in _rows(world, "MATCH (:Person {name: $me})-[s:LAST_SAW]->(p:Person) WHERE coalesce(s.loc, '') <> '' "
                          "RETURN p.name AS n, s.loc AS l ORDER BY n", me=me):
        groups.append(("", [f"Person:{r['n']}", f"Location:{r['l']}"]))
    near: Dict[str, List[Tuple[str, float]]] = {}
    for _, group in groups:
        group = [x for x in dict.fromkeys(group) if x != f"Person:{me}"]
        w = HEAT_STEP / max(1, len(group) - 1) ** 0.5
        for a in group:
            near.setdefault(a, []).extend((b, w) for b in group if b != a)
    for r in _rows(world, "MATCH ()-[e:EXPECTS]->(x) WHERE e.who = $me AND NOT e.rel IN ['fact', 'asked'] "  # fact：上面算过了
                          "OPTIONAL MATCH (y) WHERE e.kind STARTS WITH $node AND y.name = substring(e.kind, size($node)) "
                          "AND (y:Person OR y:Location OR y:Item OR y:Fact) "
                          "WITH e, x, head(collect(y)) AS y "
                          "RETURN x.name AS n, x:Person AS person, e.kind AS kind, e.strength * e.conf AS w, y.name AS y, "
                          "CASE WHEN y:Person THEN 'Person' WHEN y:Location THEN 'Location' WHEN y:Item THEN 'Item' ELSE 'Fact' END AS label "
                          "ORDER BY n, kind", me=me, node=NODE):
        if is_node(r["kind"]) and not r["y"]:
            continue
        a, b = f"{'Person' if r['person'] else 'Location'}:{r['n']}", f"{r['label']}:{r['y']}" if r["y"] else f"kind:{canon(r['kind'])}"
        if a != b and f"Person:{me}" not in (a, b):
            near.setdefault(a, []).append((b, float(r["w"] or 0)))
            near.setdefault(b, []).append((a, float(r["w"] or 0)))
    out = {x: 1.0 for x in start}
    for k, w in related([x[5:] for x in start if x.startswith("kind:")], _content()).items():
        out.setdefault(f"kind:{k}", w)
    ring = dict(out)
    for _ in range(HEAT_LAYERS):
        cold: Dict[str, float] = {}
        for a, h in ring.items():
            kin = related([a[5:]], _content()).items() if a.startswith("kind:") else ()
            for b, w in [*near.get(a, []), *((f"kind:{k}", w) for k, w in kin)]:
                if b not in out:
                    cold[b] = cold.get(b, 1.0) * (1.0 - h * w)
        ring = {b: 1.0 - c for b, c in cold.items()}
        out.update(ring)
    for fact, group in groups:
        if fact:  # 一件事有多热：看它提到的里最热的那个，跟出发点直接有关的在前
            out[fact] = max([out.get(x, 0.0) for x in group] or [0.0])
    return out
