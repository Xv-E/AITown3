"""
规则书：把世界交给内容包的 Prolog 规则，再把规则的回答交回引擎。不认识任何玩法。

  rule_files()                          引擎核心 + 各启用内容包的 rules/*.pl（按包的加载顺序）
  ask(world, template, goal)            问规则：findall(template, goal) 的结果（转成 Python 值）
  after(world, action, params)          动作做完：规则推出的效果交给 graph_ops 写图；note / report 收集起来返回
  tick(world, prev, now)                时间过去：tick/1 的效果同样写图（只在跨过规则声明的周期时才问）
  event(action, params)                 事件项：能力名（没有就用动作名）+ 参数（按动作声明的顺序）
  want(world, me) / context(world, me[, other])   NPC 想做的事 / 提示词里的几行
  const(name, default)                  规则里的常量

效果除了 graph_ops 的写图 op，还有：note / report / announce（新闻）/ remember（记忆）/ extend（Python 扩展）。

世界怎么变成事实见 agent/rules_core.pl 开头：读哪些标签 / 关系由规则自己声明（reads/1）。
"""

from __future__ import annotations

import contextlib
import contextvars
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from prolog_engine import atom, fact, solve, solve_parts

CORE = Path(__file__).resolve().with_name("rules_core.pl")


def rule_files() -> Tuple[str, ...]:
    from content import CONTENT_ROOT, get_content

    content = get_content()
    files = [CORE.as_posix()]
    for pack in content.packs:
        files += [p.as_posix() for p in sorted((CONTENT_ROOT / pack / "rules").glob("*.pl"))]
    data = _data_facts_file(content)
    return tuple(files + ([data] if data else []))


def spawned_kinds(spec: Any) -> List[str]:
    """这份数据（动作、原型、物品的 effects_on / script……）里的 spawn_item 变得出哪几类东西（item_kind 和 archetype，小写）。"""
    from content import apply_archetype

    out, todo = set(), [spec]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            if x.get("op") == "spawn_item":
                full = apply_archetype(dict(x)) if x.get("archetype") else x
                out |= {str(v).strip().lower() for v in (x.get("archetype"), full.get("item_kind")) if v}
            todo += x.values()
        elif isinstance(x, (list, tuple)):
            todo += x
    return sorted(k for k in out if k and not k.startswith("@"))


def _data_facts_file(content) -> str:
    """内容数据给规则看的事实，写成一个规则文件：
      recipe(Id, _{at, needs, makes, skill})  配方只写在 recipes/*.json 一处：规划器从那里展开 craft_<id> 动作，规则从这里读。
      made(Kind)  做得出、采得到、用东西能变出来的种类（item_kind 和 archetype）：不在这里的是孤品，没了就没了。"""
    import hashlib
    import tempfile

    lines = [":- multifile recipe/2.", ":- dynamic made/1."]
    sources = [list(content.actions.values()), list(content.archetypes.values())]
    lines += [f"made({atom(k)})." for k in spawned_kinds(sources)]
    for name in sorted(content.actions):
        rpg = content.actions[name].get("rpg") or {}
        if rpg.get("system") != "craft":
            continue
        needs: Dict[str, int] = {}
        for kind in rpg.get("inputs") or []:
            needs[kind] = needs.get(kind, 0) + 1
        out = rpg.get("output") or {}
        d = {"at": rpg.get("station") or "", "makes": out.get("archetype") or out.get("item_kind") or ""}
        if rpg.get("skill"):
            d["skill"] = rpg["skill"]
        body = ", ".join(f"{k}: {atom(v)}" for k, v in d.items())
        need_list = ", ".join(f"{atom(k)}-{n}" for k, n in needs.items())
        lines.append(f"recipe({atom(rpg['id'])}, _{{{body}, needs: [{need_list}]}}).")
    text = "\n".join(lines) + "\n"
    path = Path(tempfile.gettempdir()) / "aitown3_rules" / f"data_{hashlib.sha1(text.encode()).hexdigest()[:12]}.pl"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return path.as_posix()


_reads_cache: Dict[Any, Any] = {}


def _decls(files: Tuple[str, ...]) -> Dict[str, List[Dict[str, Any]]]:
    """每个规则文件声明的 reads/1：{文件: [声明, ...]}（文件名照 Prolog 记下的写法）。"""
    key = ("decls", files)
    if key not in _reads_cache:
        flist = "[" + ", ".join(atom(f) for f in files) + "]"
        rows = solve_parts(files, None, f"answers_json([F, X], (member(F0, {flist}), absolute_file_name(F0, F), "
                                        "file_reads(F, X)), J)")
        out: Dict[str, List[Dict[str, Any]]] = {}
        for f, d in (json.loads(rows[0]["J"]) if rows else []):
            if isinstance(d, dict):
                out.setdefault(str(f), []).append(d)
        _reads_cache[key] = out
    return _reads_cache[key]


def _reads(files: Tuple[str, ...], needed: Optional[Tuple[Tuple[str, ...], ...]] = None
           ) -> Tuple[List[str], Dict[str, List[str]], List[Tuple[str, Tuple[str, ...]]]]:
    """规则声明要读的 (整个读的标签, {只读部分属性的标签: 属性}, [(关系类型, 只读指向这些标签的)])。
    reads(label(L)) 读全部属性；reads(label(L, [K, ...])) 只读这些属性（如物品只要 damage / armor）。
    reads(rel(T)) 读这种关系的全部边；reads(rel(T, L)) 只读指向 L 的（KNOWS 只要 -> Fact 的，不要每拍都变的物品信念）。
    needed：只要这个问题用得到的（_needed：直接读到的标签、关系、属性，和要照声明读的文件）；None 是全部。"""
    key = (files, needed)
    if key not in _reads_cache:
        by_file = _decls(files)
        decl = [d for f, ds in sorted(by_file.items()) for d in ds]
        full = {d["args"][0] for d in decl if d.get("functor") == "label" and len(d["args"]) == 1}
        some: Dict[str, set] = {}
        for d in decl:
            if d.get("functor") == "label" and len(d["args"]) == 2 and d["args"][0] not in full:
                some.setdefault(d["args"][0], set()).update(d["args"][1])
        targets: Dict[str, Optional[set]] = {}
        for d in decl:
            if d.get("functor") != "rel":
                continue
            t = d["args"][0]
            if len(d["args"]) == 1 or targets.get(t, set()) is None:
                targets[t] = None  # 有一个文件要全部就全读
            else:
                targets.setdefault(t, set()).add(d["args"][1])
        rels = [(t, tuple(sorted(ls)) if ls is not None else ()) for t, ls in sorted(targets.items())]
        out = (sorted(full), {k: sorted(v) for k, v in some.items()}, rels)
        if needed is not None:
            # 只要这个问题直接读到的标签 / 关系（_needed）；每一份读法（属性、指向）照全部声明的并集，
            # 这样不同的问题读到的同一份事实一模一样，引擎不用换。整个读的标签要一个就全给（属性只记在排第一的标签下）
            n_labels, n_types, n_keys, n_files = needed
            mine = [d for f, ds in sorted(by_file.items()) if f in n_files for d in ds]
            labs = set(n_labels) | {d["args"][0] for d in mine if d.get("functor") == "label"}
            types = set(n_types) | {d["args"][0] for d in mine if d.get("functor") == "rel"}
            # 读到的属性：部分读的标签里列了它的，那个标签也要；整个读的标签上可能有，整个读的也要
            labs |= {lab for lab, keys in out[1].items() if set(keys) & set(n_keys)}
            if n_keys:
                labs |= full
            out = (sorted(full) if labs & full else [],
                   {k: v for k, v in out[1].items() if k in labs},
                   [r for r in rels if r[0] in types])
        _reads_cache[key] = out
    return _reads_cache[key]


_needed_cache: Dict[Tuple[Tuple[str, ...], str], Optional[Tuple[Tuple[str, ...], ...]]] = {}
NEEDED_CACHE_MAX = 4096


def _needed(files: Tuple[str, ...], goal: str) -> Optional[Tuple[Tuple[str, ...], ...]]:
    """这个问题会读到什么（rules_core.pl 的 rule_needs/2：从问题出发沿规则走一遍，记下子句里写死的
    标签、关系类型、属性名；写成变量的按那个文件的 reads/1 声明）：(标签, 关系, 属性, 文件)。
    说不清（调用了变量、问题自己直接读图……）答 None：读全部声明。"""
    key = (files, goal)
    if key in _needed_cache:
        return _needed_cache[key]
    try:
        rows = solve_parts(files, None, f"answers_json(O, rule_needs(({goal}), O), J)")
        got = json.loads(rows[0]["J"])[0] if rows else None
    except Exception:  # noqa: BLE001
        got = None
    out = None
    if isinstance(got, dict) and got.get("functor") == "needs":
        out = tuple(tuple(sorted(str(x) for x in a)) for a in got["args"])
    if len(_needed_cache) >= NEEDED_CACHE_MAX:
        _needed_cache.clear()
    _needed_cache[key] = out
    return out


def _value(v: Any) -> Optional[str]:
    """属性值 → Prolog；None 和嵌套结构不进规则。"""
    if v is None or isinstance(v, dict):
        return None
    if isinstance(v, (list, tuple)):
        return atom(list(v)) if all(isinstance(x, (str, int, float, bool)) for x in v) else None
    return atom(v)


# 一拍之内（world.read_cache() 作用域里）：每个标签 / 关系类型的事实各自记着，
# 只有写过这个标签 / 关系类型（或全局的写）之后才重读这一份（缓存代数见 Neo4jWorld.invalidate_cache）
_parts_memo: Dict[Any, Tuple[Any, List[str]]] = {}


# 按范围问规则（规划时：knowledge.rule_scope）：这些名字之外的人、东西、地点不读进事实，
# 只碰到范围外一头的边照读（谁拥有她看得到的东西）；别的标签（约定、阵营……）照旧整个读
SCOPED_LABELS = ("Person", "Item", "Location")
_scope: "contextvars.ContextVar[Optional[frozenset]]" = contextvars.ContextVar("rule_scope", default=None)
_placed: "contextvars.ContextVar[Dict[str, Optional[str]]]" = contextvars.ContextVar("rule_placed", default={})


@contextlib.contextmanager
def scoped(names: Optional[Iterable[str]], at: Optional[Dict[str, Optional[str]]] = None):
    """这段里的 ask 只看 names 这些人、东西、地点（None：照旧整个世界）。
    at：这些人当他在哪（规划的人以为的；None = 不知道他在哪），不看实际的地方。"""
    token = _scope.set(frozenset(names) if names is not None else None)
    placed = _placed.set(dict(at or {}))
    try:
        yield
    finally:
        _scope.reset(token)
        _placed.reset(placed)


def world_facts(world, files: Tuple[str, ...], *, at: Optional[float] = None,
                sees: Iterable[Tuple[str, str]] = (), extra: Iterable[str] = (),
                needed: Optional[Tuple[Tuple[str, ...], ...]] = None) -> List[str]:
    parts = world_parts(world, files, at=at, sees=sees, extra=extra, needed=needed)
    return [f for v in parts.values() for f in v]


def world_parts(world, files: Tuple[str, ...], *, at: Optional[float] = None,
                sees: Iterable[Tuple[str, str]] = (), extra: Iterable[str] = (),
                needed: Optional[Tuple[Tuple[str, ...], ...]] = None) -> Dict[Any, List[str]]:
    """一次提问的事实，分成几份（每个标签 / 关系类型一份，加时钟、看见谁、调用方给的）：
    引擎只换和上一次不一样的那几份。needed：只读这些规则文件声明的（None：全部）。"""
    parts = _graph_parts(world, files, at, needed)
    parts[("sees",)] = [fact("g_sees", w, p) for w, p in sees]
    parts[("extra",)] = list(extra)
    return parts


def _version(world, token: str) -> Any:
    tok_gen, global_gen = getattr(world, "_tok_gen", None), getattr(world, "_global_gen", None)
    if tok_gen is None or global_gen is None or not getattr(world, "_cache_depth", 0):
        return None
    return (id(world), global_gen, tok_gen.get(token, 0))


def _part(world, key: Tuple[Any, ...], token: str, build) -> List[str]:
    version = _version(world, token)
    if version is not None:
        hit = _parts_memo.get(key)
        if hit is not None and hit[0] == version:
            return hit[1]
    facts = build()
    if version is not None:
        _parts_memo[key] = (version, facts)
    return facts


# 上一次交给引擎的那几份（键 → 读的时候的版本）：这次用不到、但还没过时的照样带上，引擎就不用撤了再装
_sent: Dict[Any, Any] = {}


def _graph_parts(world, files: Tuple[str, ...], at: Optional[float],
                 needed: Optional[Tuple[Tuple[str, ...], ...]] = None) -> Dict[Any, List[str]]:
    scope = _scope.get()
    if scope is not None:
        labels, partial, rels = _reads(files, needed)
        _sent.clear()
        return {("scoped",): _scoped_facts(world, labels, partial, rels, scope), ("clock",): _clock_facts(world, at)}
    if needed is not None and _version(world, "") is None:
        needed = None  # 不在一拍的读缓存里：分不清哪份过时了，照旧整个读（同样的内容引擎不重灌）
    labels, partial, rels = _reads(files, needed)
    parts: Dict[Any, List[str]] = {}
    for lab, keys in partial.items():
        k = ("some", lab, tuple(keys))
        parts[k] = _part(world, k, lab, lambda lab=lab, keys=keys: _some_facts(world, lab, keys))
    for lab in labels:
        k = ("label", lab, tuple(labels))
        parts[k] = _part(world, k, lab, lambda lab=lab: _label_facts(world, lab, labels))
    for t, to in rels:
        k = ("rel", t, to)
        parts[k] = _part(world, k, t, lambda t=t, to=to: _rel_facts(world, t, to))
    if needed is not None:  # 上次装着、这次用不到的：没过时就留着（多看到一些真的数据，不改答案）
        for k, token in list(_sent.items()):
            hit = _parts_memo.get(k)
            if k not in parts and hit is not None and hit[0] == _version(world, token):
                parts[k] = hit[1]
    _sent.clear()
    _sent.update({k: k[1] for k in parts})
    parts[("clock",)] = _clock_facts(world, at)
    return parts


def _graph_facts(world, files: Tuple[str, ...], at: Optional[float]) -> List[str]:
    return [f for v in _graph_parts(world, files, at).values() for f in v]


def _clock_facts(world, at: Optional[float]) -> List[str]:
    facts: List[str] = []
    if at is None:
        rows = world.run_query("MATCH (m:WorldMeta {name: 'WorldMeta'}) RETURN m.sim_time AS t LIMIT 1") or []
        at = rows[0]["t"] if rows and rows[0].get("t") is not None else None
    if at is not None:
        facts.append(fact("g_now", float(at)))
    facts.append(_day_fact())
    return facts


def _scoped_facts(world, labels: List[str], partial: Dict[str, List[str]], rels, scope: frozenset) -> List[str]:
    """同 _graph_facts 的那几份，只是人、东西、地点只读范围里的（不进缓存：范围每次不一样）。"""
    names = sorted(scope)
    facts: List[str] = []
    for lab, keys in partial.items():
        facts += _some_facts(world, lab, keys, names if lab in SCOPED_LABELS else None)
    for lab in labels:
        facts += _label_facts(world, lab, labels, names if lab in SCOPED_LABELS else None)
    for t, to in rels:
        facts += _rel_facts(world, t, to, names)
    placed = _placed.get()
    if placed and any(t == "LOCATED_AT" for t, _ in rels):
        moved = tuple(f"g_rel({atom('LOCATED_AT')}, {atom(p)}, " for p in placed)
        facts = [f for f in facts if not f.startswith(moved)]
        facts += [f"g_rel({atom('LOCATED_AT')}, {atom(p)}, {atom(loc)}, [])" for p, loc in placed.items() if loc]
    return facts


def _in_scope(var: str, scope: Optional[List[str]]) -> str:
    return f" AND {var}.name IN $scope" if scope is not None else ""


def _some_facts(world, lab: str, keys: List[str], scope: Optional[List[str]] = None) -> List[str]:
    out: List[str] = []
    for r in world.run_query(
        f"MATCH (n:`{lab}`) WHERE n.name IS NOT NULL{_in_scope('n', scope)} "
        "RETURN n.name AS id, [k IN $keys | [k, n[k]]] AS kv", keys=keys, scope=scope,
    ) or []:
        out.append(fact("g_node", lab, r["id"]))
        for k, v in r["kv"] or []:
            pv = _value(v)
            if pv is not None:
                out.append(f"g_prop({atom(r['id'])}, {atom(k)}, {pv})")
    return out


def _label_facts(world, lab: str, labels: List[str], scope: Optional[List[str]] = None) -> List[str]:
    """整个读的标签：节点和全部属性（一个节点有好几个要读的标签时，属性只在排第一的标签下记一次）。"""
    out: List[str] = []
    for r in world.run_query(
        f"MATCH (n:`{lab}`) WHERE n.name IS NOT NULL{_in_scope('n', scope)} "
        "RETURN labels(n) AS ls, n.name AS id, properties(n) AS props", scope=scope,
    ) or []:
        out.append(fact("g_node", lab, r["id"]))
        if min(x for x in r["ls"] if x in labels) != lab:
            continue
        for k, v in (r["props"] or {}).items():
            pv = _value(v)
            if pv is not None and k != "name":
                out.append(f"g_prop({atom(r['id'])}, {atom(k)}, {pv})")
    return out


def _rel_facts(world, t: str, to: Tuple[str, ...] = (), scope: Optional[List[str]] = None) -> List[str]:
    """这种关系的边；to 不空就只要指向这些标签的（缓存仍按关系类型失效：宁可多读）。
    scope：只要至少一头在范围里的边，或两头都不是人、东西、地点的（约定、阵营之间的）。"""
    out: List[str] = []
    where = f" AND ({' OR '.join(f'b:`{lab}`' for lab in to)})" if to else ""
    if scope is None:
        query = (f"MATCH (a)-[r:`{t}`]->(b) WHERE a.name IS NOT NULL AND b.name IS NOT NULL{where} "
                 "RETURN a.name AS a, b.name AS b, properties(r) AS props")
    else:  # 从范围里的名字出发（按标签的名字索引），不扫这种关系的全部边
        ret = " RETURN a.name AS a, b.name AS b, properties(r) AS props"
        parts = [f"MATCH (a:`{lab}`)-[r:`{t}`]->(b) WHERE a.name IN $scope AND b.name IS NOT NULL{where}{ret}"
                 for lab in SCOPED_LABELS]
        parts += [f"MATCH (a)-[r:`{t}`]->(b:`{lab}`) WHERE b.name IN $scope AND a.name IS NOT NULL{where}{ret}"
                  for lab in SCOPED_LABELS]
        pil = lambda v: " OR ".join(f"{v}:`{lab}`" for lab in SCOPED_LABELS)  # noqa: E731
        parts.append(f"MATCH (a)-[r:`{t}`]->(b) WHERE a.name IS NOT NULL AND b.name IS NOT NULL{where} "
                     f"AND NOT ({pil('a')}) AND NOT ({pil('b')}){ret}")
        query = " UNION ".join(parts)
    for r in world.run_query(query, scope=scope) or []:
        pairs = [f"{atom(k)}-{_value(v)}" for k, v in (r["props"] or {}).items() if _value(v) is not None]
        out.append(f"g_rel({atom(t)}, {atom(r['a'])}, {atom(r['b'])}, [{', '.join(pairs)}])")
    return out


def _day_fact() -> str:
    """一天多长、sim_time = 0 是几点（routine 的时钟）。"""
    try:
        from routine import DAY_HOUR_OFFSET, DAY_LENGTH_SECONDS

        return f"{fact('g_day_length', float(DAY_LENGTH_SECONDS))}, {fact('g_day_start', float(DAY_HOUR_OFFSET))}"
    except Exception:
        return fact("g_day_length", 300.0)


# 记忆（remember 效果写到这里）；游戏循环 / 服务启动时交进来
_memory: List[Any] = [None]


def use_memory(memory) -> None:
    _memory[0] = memory


# extend 效果的处理函数：name -> fn(world, effect) -> 更多效果（可以没有）
EXTENSIONS: Dict[str, Any] = {}


def extension(name: str):
    def deco(fn):
        EXTENSIONS[name] = fn
        return fn
    return deco


def ask(world, template: str, goal: str, *, at: Optional[float] = None,
        sees: Iterable[Tuple[str, str]] = (), extra: Iterable[str] = ()) -> List[Any]:
    """findall(template, goal) 在当下的世界上；复合项变成 {"functor", "args"}，K-V 变成 [K, V]。
    sees：指定谁看得见谁（不给就按需问引擎的感知 perceive）。"""
    files = rule_files()
    parts = world_parts(world, files, at=at, sees=sees, extra=extra, needed=_needed(files, goal))
    rows = solve_parts(files, parts, f"answers_json({template}, ({goal}), J)",
                       callbacks={"sees": lambda p: perceive(world, p)})
    return json.loads(rows[0]["J"]) if rows else []


def perceive(world, actor: str) -> List[str]:
    """引擎的感知：现在看得见 actor 的人（规则的 sees(W, actor) 问到时才算）。"""
    from ownership import witnesses

    return witnesses(world, actor)


def event(action: str, params: Dict[str, Any]) -> str:
    from content import get_content

    content = get_content()
    spec = content.actions.get(action) or {}
    names = [p.get("name") for p in spec.get("params") or []] or list(params)
    head = content.capability_of(action) or action
    return f"{atom(head)}({', '.join(atom(params.get(n, '')) for n in names)})"


def after(world, action: str, params: Dict[str, Any], *, at: float = 0.0) -> Dict[str, Any]:
    """动作做完之后，规则推出的效果：写图的交给 graph_ops；note 收进 notes，report 并进返回值。"""
    effects = ask(world, "E", f"after({event(action, params)}, E)", at=at)
    return apply_effects(world, effects)


def happen(world, name: str, *args: Any, at: Optional[float] = None) -> Dict[str, Any]:
    """不是动作的事（谈完一场话、兑现了人情……）：问 after(name(args...), E)，效果照常生效。"""
    term = f"{atom(name)}({', '.join(atom(a) for a in args)})" if args else atom(name)
    return apply_effects(world, ask(world, "E", f"after({term}, E)", at=at))


def _periods(files: Tuple[str, ...]) -> List[float]:
    key = ("tick_period",) + files
    if key not in _reads_cache:
        rows = solve(files, [_day_fact()], "answers_json(P, tick_period(P), J)")
        _reads_cache[key] = ([float(p) for p in json.loads(rows[0]["J"])] if rows else [], [])
    return _reads_cache[key][0]


MAX_CATCHUP = 8  # 跳时间时最多补算几段（每段跨过一个周期边界）


def tick(world, prev: float, now: float) -> Dict[str, Any]:
    """时间从 prev 走到 now：问规则 tick/1，再按 tick_phase 逐步问 tick/2，效果照常写图。
    规则声明了周期时，没跨过任何周期就不问；一下跨过好几个边界（跳时间）就逐段补算，最多 MAX_CATCHUP 段。"""
    import math

    periods = [p for p in _periods(rule_files()) if p > 0]
    if periods:
        marks = sorted({k * p for p in periods
                        for k in range(math.floor(prev / p) + 1, math.floor(now / p) + 1)})
        if not marks:
            return {}
        marks = marks[-MAX_CATCHUP:]
        starts = [prev] + marks[:-1]
        ends = marks[:-1] + [now]
    else:
        starts, ends = [prev], [now]
    from contextlib import nullcontext

    out: Dict[str, Any] = {}
    read_cache = getattr(world, "read_cache", None)
    with read_cache() if read_cache else nullcontext():  # 没有写的步骤之间复用同一份事实
        for a, b in zip(starts, ends):
            _merge(out, _tick_once(world, a, b))
    return out


# 群体自己演化的那几步（content/base/rules/group_life.pl）：默认停着，AITOWN3_FACTIONS=1 才走
FACTION_PHASES = frozenset({"dissolve", "territory", "control", "tension", "emerge", "recruit", "rise"})


def factions_evolve() -> bool:
    import os

    return os.getenv("AITOWN3_FACTIONS", "0").strip().lower() in ("1", "true", "yes", "on")


def _tick_once(world, prev: float, now: float) -> Dict[str, Any]:
    window = [fact("g_tick", float(prev), float(now))]
    out = apply_effects(world, ask(world, "E", "tick(E)", at=now, extra=window))
    for phase in _phases(rule_files()):  # 每一步之前重读世界：后一步看得到前一步的结果
        if phase in FACTION_PHASES and not factions_evolve():
            continue
        _merge(out, apply_effects(world, ask(world, "E", f"tick({atom(phase)}, E)", at=now, extra=window)))
    return out


def _merge(out: Dict[str, Any], more: Dict[str, Any]) -> None:
    for k, v in more.items():
        if isinstance(v, list) and isinstance(out.get(k), list):
            out[k] += v
        else:
            out[k] = v


def _phases(files: Tuple[str, ...]) -> List[str]:
    key = ("tick_phase",) + files
    if key not in _reads_cache:
        rows = solve_parts(files, None, "answers_json([O, P], tick_phase(O, P), J)")
        _reads_cache[key] = ([p for _, p in sorted(json.loads(rows[0]["J"]) if rows else [])], [])
    return _reads_cache[key][0]


def react(world, me: str, *, at: Optional[float] = None, busy_since: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """这个 NPC 现在要不要丢下手上的事、马上行动（规则 react/2）：
    {"goal", "target", "why", "text", "source", "plan": [(动作名, 参数), ...]}；None = 不用。
    计划里写的是能力名（travel、attack……），这里换成当前内容包的动作名。"""
    from registry import act

    extra = [fact("busy_since", me, float(busy_since))] if busy_since is not None else []
    rows = ask(world, "C", f"once(react({atom(me)}, C))", at=at, extra=extra)
    if not rows or not isinstance(rows[0], dict):
        return None
    choice = dict(rows[0])
    choice["plan"] = [(act(str(cap)) or str(cap), [str(a) for a in args]) for cap, args in choice.get("plan") or []]
    return choice


def want(world, me: str, *, at: Optional[float] = None) -> List[Dict[str, Any]]:
    """这个 NPC 想做的事（规则 want/2）：[{"goal", "target_entity", "reason", "priority", "source"}, ...]。"""
    out = []
    for g in ask(world, "G", f"want({atom(me)}, G)", at=at):
        if isinstance(g, dict) and g.get("goal"):
            g = dict(g)
            g.setdefault("target_entity", g.pop("target", ""))
            g["rules"] = True  # 内容包规则给的：只跑日程的背景 NPC 也照做
            out.append(g)
    return sorted(out, key=lambda g: -float(g.get("priority") or 0))  # 急的在前（各包的规则加载顺序不算数）


def leads(world, me: str, *, at: Optional[float] = None) -> List[Dict[str, Any]]:
    """me 自己挑的事做不了时，规则给的下一步（lead/2，如侦探还没看过的东西、没问过的人），急的在前。"""
    out = []
    for g in ask(world, "G", f"lead({atom(me)}, G)", at=at):
        if isinstance(g, dict) and g.get("goal"):
            g = dict(g)
            g["target_entity"] = g.pop("target", "")
            g["source"] = "lead"
            out.append(g)
    return sorted(out, key=lambda g: -float(g.get("priority") or 0))


def chores(world, me: str, *, at: Optional[float] = None) -> List[Dict[str, Any]]:
    """这个 NPC 分内的杂务（规则 chore/2）：[{"key", "text", "goal", "now"}, ...]，进待办清单（todos.py）。"""
    out = []
    for c in ask(world, "C", f"chore({atom(me)}, C)", at=at):
        if isinstance(c, dict) and c.get("key") and isinstance(c.get("goal"), dict):
            g = dict(c["goal"])
            g.setdefault("target_entity", g.pop("target", ""))
            out.append(dict(c, goal=g))
    return out


def context(world, me: str, other: Optional[str] = None) -> List[str]:
    """规则给 me 的提示词加的几行：context(Me, Text)，或面对 other 时的 context(Me, Other, Text)。"""
    goal = f"context({atom(me)}, T)" if other is None else f"context({atom(me)}, {atom(other)}, T)"
    seen: List[str] = []
    for t in ask(world, "T", goal):
        if str(t) not in seen:
            seen.append(str(t))
    return seen


def keeps(world, me: str) -> set:
    """me 手上还有用、不该随手送人的东西（规则 keeps/2，如种地的人留着种子）。"""
    return {str(i) for i in ask(world, "I", f"keeps({atom(me)}, I)")}


def holds(world, goal: str) -> bool:
    """规则里的 goal 现在成立吗（动作条件的 holds op 用）。"""
    return bool(ask(world, "x", goal))


def pure(template: str, goal: str) -> List[Any]:
    """只用规则、不读世界的提问（如把数值说成词）：不动已装的事实，免得下一次提问整个重灌。"""
    rows = solve_parts(rule_files(), None, f"answers_json({template}, ({goal}), J)")
    return json.loads(rows[0]["J"]) if rows else []


def apply_effects(world, effects: List[Any]) -> Dict[str, Any]:
    from graph_ops import apply_op

    out: Dict[str, Any] = {}
    for e in effects:
        if not isinstance(e, dict):
            continue
        op = e.get("op")
        if op == "note":
            out.setdefault("notes", []).append(str(e.get("text") or ""))
        elif op == "report":
            _merge(out, {k: v for k, v in e.items() if k != "op"})
        elif op == "announce":
            out.setdefault("events", []).append({"type": "announce", "text": str(e.get("text") or ""),
                                                 "source": str(e.get("source") or "rules")})
        elif op == "remember":
            _remember(e)
        elif op == "extend":
            fn = EXTENSIONS.get(str(e.get("name") or ""))
            if fn is None:
                _load_extensions()
                fn = EXTENSIONS.get(str(e.get("name") or ""))
            if fn is not None:
                _merge(out, apply_effects(world, list(fn(world, e) or [])))
        else:
            apply_op(world, e, {})
    return out


def _remember(e: Dict[str, Any]) -> None:
    memory = _memory[0]
    who = str(e.get("who") or "")
    if memory is None or not who:
        return
    meta = {k: v for k, v in e.items() if k not in ("op", "who", "text") and isinstance(v, (str, int, float, bool))}
    meta.setdefault("type", "event")
    try:
        memory.add(who, str(e.get("text") or ""), **meta)
    except Exception:
        pass


def _load_extensions() -> None:
    """扩展写在 agent/rule_extensions.py（引擎能力，如 LLM 写故事）；用到时才导入。"""
    try:
        import rule_extensions  # noqa: F401
    except ImportError:
        pass


def const(name: str, default: Any = None) -> Any:
    files = rule_files()
    rows = solve_parts(files, None, f"answers_json(V, const({atom(name)}, V), J)")  # 不动已装的事实
    values = json.loads(rows[0]["J"]) if rows else []
    return values[0] if values else default
