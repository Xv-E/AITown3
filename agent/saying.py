"""
说话前按她知道的事核对：台词旁边让模型一并填写这句话在问什么、要什么、声称了什么（"says"），
代码拿它跟她知道的比，对不上就退回重写一次（dialogue_service._line_problems）。不靠句式猜；模型没填就不核对。

  {"k": "where",  "what": 东西}               问它在哪、谁有、见过没有   → 就在自己手上 / 已经知道在哪：不用问
  {"k": "want",   "what": 东西}               开口要它                   → 已经在自己手上：不用要
  {"k": "has",    "what": 东西, "who": 人}     说某人有它（"me" = 自己）  → 跟她知道的不符
  {"k": "at",     "what": 东西, "where": 地点}  说它在某处                 → 跟她知道的不符
  {"k": "locked" / "open", "what": 门}        说门锁着 / 开着            → 跟她上次看到的不符
  {"k": "needs",  "what": 东西, "for": 事物}    说要有它才能弄到 / 打开 / 去到 → 规则里、她知道的事里都没有：是编的

故意骗人的（"lie": true）不管：人可以撒谎，不该的是忘了、编了。
说不准的一律放过：东西对不上世界的、同类有好几件分不清是哪件的、她自己也不知道的。
只说"跟你知道的不符"和她知道的是什么，不透露她不知道的真相。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)

KINDS = ("where", "want", "has", "at", "locked", "open", "needs")
MAX_SAYS = 6
DEPTH = 5  # 要什么才能到：最多往回推几层（星室 ← 门 ← 钥匙 ← 钥匙在的地方……）
_MONEY = {"cash", "money", "coin", "coins", "note", "notes"}

NOTE = (
    'In "says", list what the line asks or claims about things, using their own names: '
    '{"k":"where","what":"X"} you ask where X is or who has it; {"k":"want","what":"X"} you ask to be given X; '
    '{"k":"has","what":"X","who":"P"} you say P (or "me") has X; {"k":"at","what":"X","where":"L"} you say X is at L; '
    '{"k":"locked","what":"D"} / {"k":"open","what":"D"} you say a door is; '
    '{"k":"needs","what":"X","for":"Y"} you say X is needed to get, open or reach Y. '
    'Add "lie":true to one you know is untrue and say on purpose. [] if none. '
    "Don't make up obstacles or tools: only say something is needed if you know it is."
)


def parse(raw: Any) -> List[Dict[str, Any]]:
    out = []
    for x in raw if isinstance(raw, list) else []:
        if isinstance(x, dict) and x.get("k") in KINDS and str(x.get("what") or "").strip():
            out.append({**{k: str(x[k]).strip()[:80] for k in ("k", "what", "who", "where", "for") if x.get(k)},
                        **({"lie": True} if x.get("lie") is True else {})})
    return out[:MAX_SAYS]


def problems(world: Any, me: str, listener: str, says: List[Dict[str, Any]]) -> List[str]:
    """这句话里跟她知道的对不上的地方（写给她自己看，好重说）。"""
    out: List[str] = []
    for s in says or [] if world is not None else []:
        if s.get("lie"):
            continue
        try:
            why = _needs(world, me, s) if s["k"] == "needs" else _about(world, me, listener, s)
        except Exception:  # noqa: BLE001  核对坏了不能让人说不出话
            logger.debug("saying check failed: %s", s, exc_info=True)
            continue
        if why and why not in out:
            out.append(why)
    return out


# ---------- 东西在哪、在谁手上、门锁没锁 ----------

def the_one(world: Any, said: str) -> str:
    """说的是世界里哪一件：点了名的，或者这类只有一件的；分不清是 ""。"""
    import refer

    kind, name = refer.thing(world, said)
    if name or not kind:
        return name
    rows = world.run_query(
        "MATCH (i:Item) WHERE replace(toLower(coalesce(i.item_kind, '')), '_', '') = $k "
        "OR replace(toLower(coalesce(i.archetype, '')), '_', '') = $k RETURN i.name AS n LIMIT 2", k=kind) or []
    return str(rows[0]["n"]) if len(rows) == 1 else ""


def _about(world: Any, me: str, listener: str, s: Dict[str, Any]) -> str:
    import leads
    import purpose

    x = the_one(world, s["what"])
    if not x:
        return ""
    k = s["k"]
    if k in ("locked", "open"):
        other = {"op": "prop_eq", "entity": x, "label": "Item", "prop": "locked", "value": k == "open"}
        return f"you said {x} is {k}, but from what you saw it is {'locked' if k == 'open' else 'open'}" \
            if purpose.believes(world, me, other) else ""
    at = leads.place_of(world, me, x) or {}
    holder, loc = at.get("holder"), at.get("loc")
    if not holder and not loc:
        return "" if k != "has" or not _me(s.get("who"), me) else f"you said you have {x}, but you don't"
    known = "you have it on you" if holder == me else f"{'they have' if holder == listener else f'{holder} has'} it" \
        if holder else f"you know it is at {loc}"
    if k == "where":
        hint = "; ask them for it instead" if holder == listener else ""
        return f"you asked where {x} is, but {known}{hint}"
    if k == "want":
        return f"you asked for {x}, but {known}" if holder == me else ""
    if k == "has":
        who = me if _me(s.get("who"), me) else listener if str(s.get("who")).lower() == "you" else _name(world, "Person", s.get("who"))
        return f"you said {'you have' if who == me else f'{who} has'} {x}, but {known}" if who and who != holder else ""
    place = _name(world, "Location", s.get("where"))
    return f"you said {x} is at {place}, but {known}" if place and place != loc else ""


def _me(who: Any, me: str) -> bool:
    return str(who or "").strip().lower() in ("me", "i", "myself", me.lower())


def _name(world: Any, label: str, said: Any) -> str:
    from todos import resolve_name

    return resolve_name(world, label, str(said or "")) or ""


# ---------- 要有什么才行 ----------

def _needs(world: Any, me: str, s: Dict[str, Any]) -> str:
    import refer

    what, for_ = s["what"], str(s.get("for") or "")
    if refer.plain(what) in _MONEY or _name(world, "Person", what) or _name(world, "Location", what):
        return ""  # 钱、要找谁、要先去哪：不在这里判
    place = _name(world, "Location", for_)
    thing = "" if place else refer.thing(world, for_)[0]
    item = "" if place else the_one(world, for_)
    if not place and not item and not _is_kind(world, thing):
        return ""  # 说的不是世界里的东西（"胆子"、"运气"）：不管
    if _heard(world, me, what, for_) or _stuck_on(world, me, what) or _by_rules(world, what, place, item, thing):
        return ""
    return (f"you said {what} is needed for {place or item or for_}, but nothing you know says so; "
            "don't make up what it takes")


def _is_kind(world: Any, kind: str) -> bool:
    from content import get_content
    import refer

    if not kind:
        return False
    c = get_content()
    if any(refer.plain(a) == kind or refer.plain(spec.get("item_kind")) == kind for a, spec in c.archetypes.items()):
        return True
    return bool(world.run_query("MATCH (i:Item) WHERE replace(toLower(coalesce(i.item_kind, '')), '_', '') = $k "
                                "RETURN 1 AS ok LIMIT 1", k=kind))


def _heard(world: Any, me: str, what: str, for_: str) -> bool:
    """她知道的哪件事里两样一起说到了。"""
    import refer
    from knowledge import facts_of

    a, b = refer.plain(what), refer.plain(for_)
    return any(a in t and b in t for t in (refer.plain(f.get("text")) for f in facts_of(world, me)))


def _stuck_on(world: Any, me: str, what: str) -> bool:
    """她自己卡着的事正缺它（规划器说的）。"""
    import purpose
    import refer
    import todos

    for t in todos.load(world, me):
        for g in purpose._gaps(t):  # noqa: SLF001
            said = [g.get("what")] + [c.get(k) for c in purpose.lack(me, g) for k in ("item", "entity")]
            if any(x and refer.same(world, x, what) for x in said):
                return True
    return False


def _by_rules(world: Any, what: str, place: str, item: str, kind: str) -> bool:
    """内容里写着：弄到 / 打开 / 去到它的路上用得着 what。从要的那样往回推，途中碰到的东西都算。"""
    import refer
    from content import get_content
    from world_interactions import list_interactions

    rows = world.run_query(
        "MATCH (i:Item) OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location) "
        "RETURN i.name AS n, coalesce(i.item_kind, '') AS k, coalesce(i.archetype, '') AS a, l.name AS l, "
        "i.connects_to AS to, coalesce(i.script, '') + coalesce(i.accepts_from, '') AS s, i.description AS d") or []
    items = {str(r["n"]): r for r in rows}
    want = {refer.plain(what), *(x for x in (refer.thing(world, what)[0],) if x)}

    def is_it(*names: Any) -> bool:
        return any(refer.plain(n) in want for n in names if n)

    if place:
        about = (world.run_query("MATCH (l:Location {name: $l}) RETURN l.description AS d", l=place) or [{}])[0].get("d")
    else:
        about = (items.get(item) or {}).get("d")
    if refer.plain(what) in refer.plain(about):
        return True
    tools = [(i.tool, i.target, json.dumps([i.planned_ops, getattr(i, "preconditions", [])], default=str))
             for i in list_interactions()]
    recipes = list(get_content().actions.values())
    ring: Set[Any] = {("at", place)} if place else {("item", item)} if item else {("kind", kind)}
    seen: Set[Any] = set()
    for _ in range(DEPTH):
        nxt: Set[Any] = set()
        for how, n in ring - seen:
            if how == "at":
                nxt |= {("item", x) for x, r in items.items() if r.get("to") == n}
                nxt |= {("item", x) for x, r in items.items() if r.get("l") == n and r.get("to")}
                continue
            r = items.get(n) or {}
            if how == "item":
                if r.get("l"):
                    nxt.add(("at", r["l"]))
                nxt |= {("item", t) for t, target, _ in tools if target == n}
                nxt |= {("item", x) for x, o in items.items() if f'"{n}"' in o["s"] and x != n}
                nxt |= {("item", x) for x in items if f'"{x}"' in str(r.get("s") or "")
                        or any(target == n and f'"{x}"' in ops for _, target, ops in tools)}
                kinds = {refer.plain(r.get("k")), refer.plain(r.get("a"))} - {""}
            else:
                kinds = {n}
                nxt |= {("item", x) for x, o in items.items() if {refer.plain(o["k"]), refer.plain(o["a"])} & kinds}
            for spec in recipes:
                rpg = spec.get("rpg") or {}
                made = rpg.get("output") or {}
                if {refer.plain(made.get("archetype")), refer.plain(made.get("item_kind"))} & kinds:
                    nxt |= {("kind", refer.plain(x)) for x in [*(rpg.get("inputs") or []), rpg.get("station"), rpg.get("tool")] if x}
                elif any(refer.plain(e.get(f)) in kinds for e in spec.get("effects") or [] if isinstance(e, dict)
                         for f in ("archetype", "item_kind") if e.get(f)):
                    nxt |= {("kind", refer.plain(v)) for c in spec.get("requires") or [] if isinstance(c, dict)
                            for sub in [c, *(o for o in c.get("of") or [] if isinstance(o, dict))]
                            for v in [*(sub.get("values") or []), sub.get("value"), sub.get("item")]
                            if isinstance(v, str)}
        seen |= ring
        if any(is_it(n, *((items.get(n) or {}).get(f) for f in ("k", "a"))) if how == "item" else is_it(n)
               for how, n in nxt if how != "at"):
            return True
        ring = nxt
    return False
