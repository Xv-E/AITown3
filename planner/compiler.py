"""
PDDL 自动编译 —— 把内容数据翻译成 domain / problem，不再手写 pddl_preconditions。

来源（全是数据）：
  - content/<pack>/actions/*.json 的 params / requires / effects / enter_state
  - 物品的 effects_on（use_on 的效果）；spawn 出来的原型会递归带入
  - 世界快照（位置、持有、关系边、属性）

翻译规则：
  LOCATED_AT / HAS_ITEM / 其他关系边      → 谓词 located-at / has-item / <rel>
  会被效果改写的数值属性（add_prop …）     → 数值函数 (hp ?x)
  会被改写的布尔 / 枚举属性               → 谓词 is-<prop> / <prop>-is-<value>
  从不被改写的属性条件                     → 静态谓词，事实在 problem 里预先算好
  spawn_item                               → 预分配的「未出生」对象池（隐藏参数）
  any / when                               → 拆成多个动作变体
翻译不了的（count、读同一动作前面效果的 when …）丢掉并写进 report；
content/<pack>/planning.json 用来手动剪枝。另外按目标做相关性剪枝：
只保留能影响目标（及其前提）的动作和效果。
"""

from __future__ import annotations

import copy
import itertools
import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set, Tuple

PlanStep = Tuple[str, List[str]]

TYPE_OF = {"Person": "person", "Item": "item", "Location": "location"}
_MEMBERS = {
    "person": {"person"},
    "item": {"item"},
    "location": {"location"},
    "thing": {"person", "item"},
    "object": {"person", "item", "location"},
}
_PROP_CONDS = {"prop_eq", "prop_neq", "prop_gte", "prop_lte", "prop_in"}
_NUM_NEG = {">=": "<", "<=": ">", ">": "<=", "<": ">="}
_RESERVED = {
    "and", "or", "not", "either", "object", "when", "forall", "exists", "increase",
    "decrease", "assign", "define", "domain", "problem", "thing", "person", "item", "location",
}
_ID_BAD = re.compile(r"[^A-Za-z0-9_-]")


class Unsupported(Exception):
    """这段数据没有 PDDL 形式。"""


def _ident(raw: str) -> str:
    s = _ID_BAD.sub("_", str(raw)).strip("_-") or "x"
    if not s[0].isalpha() or s.lower() in _RESERVED:
        s = "o_" + s
    return s


def _num(v: Any) -> str:
    f = float(v)
    return str(int(f)) if f.is_integer() else repr(f)


def _int_value(v: Any) -> Optional[int]:
    """整数（或写成小数的整数，如 6.0）就返回 int；别的（没有、小数、文字）返回 None。没有当 0。"""
    if v is None or v == "":
        return 0
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f == int(f) else None


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _widen(a: str, b: str) -> str:
    if a == b:
        return a
    if {a, b} <= {"person", "item", "thing"}:
        return "thing"
    return "object"


def _units(obj: "Obj") -> int:
    """这个对象算几件：一叠（count，agent/stacks.py）按数量，别的 1 件；预留的生成位 1 件。"""
    if obj.pool:
        return 1
    try:
        return max(1, int((obj.props or {}).get("count") or 1))
    except (TypeError, ValueError):
        return 1


# ---------- 手动剪枝配置 ----------

@dataclass
class PlanningConfig:
    exclude_actions: Set[str] = field(default_factory=set)
    actions: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    drop_props: Set[str] = field(default_factory=set)
    drop_relations: Set[str] = field(default_factory=set)
    exclude_items: Set[str] = field(default_factory=set)
    exclude_kinds: Set[str] = field(default_factory=set)
    keep_items: Set[str] = field(default_factory=set)  # 对象剪枝永远留着的物品（例如挑中要卖掉换钱的）
    require_actions: Set[str] = field(default_factory=set)  # 计划里一定要用到的动作（点名的办法，如 buy）
    unroll_counters: bool = True  # 小整数计数器（缺几根木头、树上还有几根）展开成档位，问题变回经典规划
    count_items: bool = True  # 一模一样的东西（同类、没有区别、没被点名）只记"某处有几个"，不一个个算
    count_min: int = 3  # 至少几个才按数量算
    count_as: str = "numbers"  # numbers：数量是数值变量（交常驻 ENHSP，要 Java）；levels：档位对象（经典规划，Fast Downward）
    max_levels: int = 50  # 安全上限：数量 / 计数器最多表示到几。实际建到几按问题算（要多少建多少），超过才不展开
    people: Any = "all"
    spawn_pool: int = 2
    spawn_pool_by: Dict[str, int] = field(default_factory=dict)
    max_variants: int = 8
    relevance: bool = True
    fallback: List[str] = field(default_factory=list)
    narrow_types: bool = True
    negative_needs: str = "initial"
    prune_objects: bool = True
    max_hops: Optional[int] = None
    max_per_kind: Optional[int] = None
    # 视野（跳数）：这么近的地方按她知道的排到每一步；更远的只当"大概在那里"，计划排到走过去为止，
    # 到了看清楚再接着规划（hierarchy._look_first）。None = 不分远近，整件事一次排完
    horizon: Optional[int] = None
    # 这次规划临时加的动作（同内容包格式；可带 decode_as = {"action", "args"} 还原成哪个游戏动作），
    # 如委托板上的委托（agent/contract_types.py 的 planning_actions）
    extra_actions: List[Dict[str, Any]] = field(default_factory=list)
    # 可以用这几个人的东西（钱除外）：成交前给接活的人规划一次，看他要用委托人的哪几样（agent/contract_types.py）
    usable_from: Set[str] = field(default_factory=set)

    @staticmethod
    def from_dict(d: Optional[Dict[str, Any]]) -> "PlanningConfig":
        d = d or {}

        def strs(key: str) -> Set[str]:
            return {str(x).strip() for x in d.get(key) or [] if str(x).strip()}

        return PlanningConfig(
            exclude_actions=strs("exclude_actions"),
            actions={str(k): dict(v) for k, v in (d.get("actions") or {}).items() if isinstance(v, dict)},
            drop_props=strs("drop_props"),
            drop_relations={x.upper() for x in strs("drop_relations")},
            exclude_items=strs("exclude_items"),
            exclude_kinds={x.lower() for x in strs("exclude_kinds")},
            keep_items=strs("keep_items"),
            require_actions=strs("require_actions"),
            usable_from=strs("usable_from"),
            unroll_counters=bool(d.get("unroll_counters", True)),
            count_items=bool(d.get("count_items", True)),
            count_min=int(d.get("count_min", 3)),
            count_as=str(d.get("count_as", "numbers")),
            max_levels=int(d.get("max_levels", 50)),
            people=d.get("people", "all"),
            spawn_pool=int(d.get("spawn_pool", 2)),
            spawn_pool_by={str(k).lower(): int(v) for k, v in (d.get("spawn_pool_by") or {}).items()},
            max_variants=int(d.get("max_variants", 8)),
            relevance=bool(d.get("relevance", True)),
            fallback=[str(x) for x in d.get("fallback") or []],
            narrow_types=bool(d.get("narrow_types", True)),
            negative_needs=str(d.get("negative_needs", "initial")),
            prune_objects=bool(d.get("prune_objects", True)),
            max_hops=None if d.get("max_hops") is None else int(d["max_hops"]),
            max_per_kind=None if d.get("max_per_kind") is None else int(d["max_per_kind"]),
            horizon=None if d.get("horizon") is None else int(d["horizon"]),
            extra_actions=[dict(a) for a in d.get("extra_actions") or [] if isinstance(a, dict) and a.get("name")],
        )


def load_config(overrides: Optional[Dict[str, Any]] = None) -> PlanningConfig:
    """内容包 planning.json（按包顺序合并）+ 调用方临时覆盖。"""
    from content import _deep_merge, get_content

    merged = copy.deepcopy(get_content().planning)
    if overrides:
        merged = _deep_merge(merged, overrides)
    return PlanningConfig.from_dict(merged)


# ---------- 世界快照 ----------

@dataclass
class Snapshot:
    objects: Dict[str, Tuple[str, Dict[str, Any]]] = field(default_factory=dict)  # name -> (label, props)
    location: Dict[str, str] = field(default_factory=dict)
    holder: Dict[str, str] = field(default_factory=dict)
    edges: Dict[str, Set[Tuple[str, str]]] = field(default_factory=dict)
    # 没把握的地方 -> 当作再远几跳（agent/coarse.py：那里的东西是猜的，可能白跑）
    doubt: Dict[str, int] = field(default_factory=dict)


def load_snapshot(world) -> Snapshot:
    snap = Snapshot()
    for label in ("Location", "Person", "Item"):
        for r in world.run_query(
            f"MATCH (n:{label}) RETURN n.name AS name, properties(n) AS props"
        ) or []:
            if r.get("name"):
                snap.objects[str(r["name"])] = (label, dict(r.get("props") or {}))
    for r in world.run_query(
        "MATCH (n)-[:LOCATED_AT]->(l:Location) WHERE n:Person OR n:Item RETURN n.name AS n, l.name AS l"
    ) or []:
        snap.location[r["n"]] = r["l"]
    for r in world.run_query(
        "MATCH (p:Person)-[:HAS_ITEM]->(i:Item) RETURN p.name AS p, i.name AS i"
    ) or []:
        snap.holder[r["i"]] = r["p"]
    for r in world.run_query(
        """
        MATCH (a)-[r]->(b)
        WHERE (a:Person OR a:Item OR a:Location) AND (b:Person OR b:Item OR b:Location)
          AND NOT type(r) IN ['LOCATED_AT', 'HAS_ITEM', 'KNOWS', 'READ', 'EXPECTS', 'LAST_SAW']
        RETURN type(r) AS t, a.name AS a, b.name AS b
        """
    ) or []:
        snap.edges.setdefault(str(r["t"]), set()).add((r["a"], r["b"]))
    return snap


def mark_theirs(snap: Snapshot, me: str, usable_from: Any = ()) -> Snapshot:
    """规划用：归别人（还活着的人）的东西记 theirs = true。拿东西的动作（take_out / pick_up / loot）
    的 plan_requires 不拿 theirs 的：规划器不替她计划去偷；她自己（大模型）要拿照样能拿，后果走偷窃规则。
    她有使用权的（约定里 ENTRUSTED 给她的，agent/deals.py；或者 usable_from 里那几个人的东西，钱除外——
    成交前算她要用委托人的哪几样）不算别人的，记 usable = true：在别人手上的可以跟主人要（ask_for）。
    返回新的快照（objects 是新的 dict），不改传进来的。"""
    owner = {b: a for a, b in snap.edges.get("OWNS", ())}
    lent = {i for i, p in snap.edges.get("ENTRUSTED", ()) if p == me}
    usable_from = set(usable_from or ())
    objects = dict(snap.objects)
    for item, who in list(owner.items()) + [(i, "") for i in lent if i not in owner]:
        if who == me or item not in objects or objects[item][0] != "Item":
            continue
        props = objects[item][1] or {}
        if item in lent or (who in usable_from and str(props.get("item_kind") or "") != "cash"):
            objects[item] = ("Item", {**props, "usable": True})
            continue
        label, pprops = objects.get(who) or ("", {})
        if label != "Person" or float((pprops or {}).get("hp", 1) or 0) <= 0:
            continue
        objects[item] = ("Item", {**props, "theirs": True})
    return Snapshot(objects=objects, location=snap.location, holder=snap.holder, edges=snap.edges)


# ---------- 中间表示 ----------

@dataclass(frozen=True)
class Lit:
    text: str
    sym: str
    neg: bool = False
    numeric: bool = False

    def negate(self) -> "Lit":
        return replace(self, neg=not self.neg)

    def args(self) -> List[str]:
        return self.text.strip("()").split()[1:]

    def needs(self) -> Set[str]:
        """满足这个条件需要哪种方向的变化：+ / - / inc / dec。"""
        if self.numeric:
            op = self.text[1:3].strip()
            if op.startswith("="):
                return {"inc", "dec"}
            up = op.startswith(">")
            return {"inc" if up != self.neg else "dec"}
        negative = self.neg != self.text.startswith("(not")
        return {"-" if negative else "+"}

    def pddl(self) -> str:
        if not self.neg:
            return self.text
        if self.numeric:
            m = re.match(r"\(\s*(>=|<=|>|<)", self.text)
            if m:
                return "(" + _NUM_NEG[m.group(1)] + self.text[m.end():]
        return f"(not {self.text})"


Alts = List[List[Lit]]  # 析取范式：任一合取成立即可
TRUE: Alts = [[]]
FALSE: Alts = []


def _and(a: Alts, b: Alts) -> Alts:
    return [x + y for x in a for y in b]


def _not(alts: Alts) -> Alts:
    out: Alts = [[]]
    for conj in alts:
        if not conj:
            return []
        out = [x + [lit.negate()] for x in out for lit in conj]
    return out


@dataclass(frozen=True)
class Term:
    text: str
    type: str
    const: bool = False


@dataclass(frozen=True)
class Eff:
    text: str
    sym: str
    reads: FrozenSet[str] = frozenset()

    def gives(self) -> Set[str]:
        head = self.text[1:].split(None, 1)[0] if self.text.startswith("(") else ""
        return {
            "not": {"-"}, "increase": {"inc"}, "decrease": {"dec"}, "assign": {"inc", "dec"},
        }.get(head, {"+"})


@dataclass
class Obj:
    id: str
    name: str
    type: str
    props: Dict[str, Any]
    pool: str = ""
    ptype: str = ""  # PDDL 类型：物品按类别细分为 k-<kind>，其余同 type


@dataclass
class Schema:
    name: str
    source: str
    params: List[Tuple[str, str]]
    decode: List[str]
    pre: List[Lit]
    eff: List[Eff]
    goal: bool = False
    skill: str = ""  # 要学会这一项才做得了（effects_on 的 skill）；空的就看 source


@dataclass
class Variant:
    pre: List[Lit]
    eff: List[Eff] = field(default_factory=list)
    params: List[Tuple[str, str]] = field(default_factory=list)

    def with_pre(self, lits: List[Lit]) -> "Variant":
        pre = list(self.pre)
        for lit in lits:
            if lit not in pre:
                pre.append(lit)
        return Variant(pre, list(self.eff), list(self.params))

    def consistent(self) -> bool:
        seen = {(l.text, l.neg) for l in self.pre}
        return not any((t, not n) in seen for t, n in seen)


@dataclass
class CompileReport:
    rows: List[Tuple[str, str, str]] = field(default_factory=list)

    def add(self, action: str, part: str, note: str) -> None:
        self.rows.append((action, part, note))

    def text(self) -> str:
        if not self.rows:
            return "(nothing dropped)"
        grouped: Dict[str, List[str]] = {}
        for action, part, note in self.rows:
            grouped.setdefault(action, []).append(f"  - {part}: {note}" if part else f"  - {note}")
        return "\n".join(f"{a}:\n" + "\n".join(lines) for a, lines in grouped.items())


def _selected(selectors: Any, idx: int, spec: Dict[str, Any]) -> bool:
    """planning.json 选择器：下标，或 "op" / "op:<prop|rel|archetype|state>"。"""
    for sel in selectors or []:
        if isinstance(sel, int):
            if sel == idx:
                return True
            continue
        op, _, key = str(sel).partition(":")
        if spec.get("op") != op:
            continue
        if not key:
            return True
        keys = {str(spec.get(k) or "").lower() for k in ("prop", "rel", "archetype", "item_kind", "state")}
        if key.lower() in keys:
            return True
    return False


def _kind_cond(kind: str) -> Dict[str, Any]:
    """kind:<x>：item_kind（大类）或 archetype（具体是什么）是 x。"""
    return {"op": "any", "of": [{"op": "prop_in", "prop": p, "values": [kind]} for p in ("item_kind", "archetype")]}


def _static_test(cond: Dict[str, Any]) -> Callable[[str, Dict[str, Any]], bool]:
    """把属性条件预先变成判断函数，和 _eval_static 同义：编译时一个条件要对每个对象判断一遍，
    prop_in（物品类别 / 原型名）先把取值转成小写集合，any 先把子条件都变好。其余照旧交给 _eval_static。"""
    op = cond.get("op")
    if op == "any":
        tests = [_static_test(c) for c in cond.get("of") or []]
        return lambda name, props: any(t(name, props) for t in tests)
    if op == "prop_in" and not cond.get("prefix"):
        prop = cond.get("prop")
        values = frozenset(str(v).lower() for v in cond.get("values") or [])
        if prop == "name":
            return lambda name, props: str(name or "").lower() in values
        return lambda name, props: str(props.get(prop) or "").lower() in values
    if op in ("prop_eq", "prop_neq"):
        prop, want = cond.get("prop"), cond.get("value")

        def get(name: str, props: Dict[str, Any]) -> Any:
            return name if prop == "name" else props.get(prop)

        if isinstance(want, bool) and (op == "prop_eq" or not cond.get("strict")):
            if op == "prop_eq":
                return lambda name, props: bool(get(name, props)) == want
            return lambda name, props: bool(get(name, props)) != want
        if _is_number(want):
            w = float(want)

            def same(name: str, props: Dict[str, Any]) -> bool:
                got = get(name, props)
                return float(got) == w if _is_number(got) else got == want
        else:
            def same(name: str, props: Dict[str, Any]) -> bool:
                return get(name, props) == want
        return same if op == "prop_eq" else (lambda name, props: not same(name, props))
    return lambda name, props: _eval_static(cond, name, props)


def _eval_static(cond: Dict[str, Any], name: str, props: Dict[str, Any]) -> bool:
    """与 graph_ops 的属性条件同义，只是读快照里的 props。"""
    op = cond.get("op")
    if op == "any":
        return any(_eval_static(s, name, props) for s in cond.get("of") or [])
    prop = cond.get("prop")
    got = name if prop == "name" else props.get(prop)
    want = cond.get("value")

    def same(a: Any, b: Any) -> bool:
        if _is_number(a) and _is_number(b):
            return float(a) == float(b)
        return a == b

    if op == "prop_eq":
        return bool(got) == want if isinstance(want, bool) else same(got, want)
    if op == "prop_neq":
        if isinstance(want, bool) and not cond.get("strict"):
            return bool(got) != want
        return not same(got, want)
    if op in ("prop_gte", "prop_lte"):
        try:
            n = float(got if got is not None else 0)
        except (TypeError, ValueError):
            return False
        w = float(want or 0)
        return n >= w if op == "prop_gte" else n <= w
    if op == "prop_in":
        got_s = str(got or "").lower()
        values = [str(v).lower() for v in cond.get("values") or []]
        return any(got_s.startswith(v) for v in values) if cond.get("prefix") else got_s in values
    return False


def _static_name(cond: Dict[str, Any]) -> str:
    op = cond.get("op")
    if op == "any":
        return "any-" + "-or-".join(_static_name(s) for s in cond.get("of") or [])
    prop = str(cond.get("prop"))
    if op == "prop_in":
        tail = "-".join(str(v) for v in cond.get("values") or [])
        return f"{prop}-{'prefix' if cond.get('prefix') else 'in'}-{tail}"
    word = {"prop_eq": "is", "prop_neq": "not", "prop_gte": "gte", "prop_lte": "lte"}[op]
    return f"{prop}-{word}-{str(cond.get('value')).lower()}"


def _strip_cond(cond: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in cond.items() if k not in ("entity", "label", "message")}
    if cond.get("op") == "any":
        out["of"] = [_strip_cond(s) for s in cond.get("of") or []]
    return out


_FLUENT_RE = re.compile(r"\(\s*(?:increase|decrease|assign|>=|<=|>|<|=)\s+\(([^()]*)\)")


def _atom_args(text: str) -> List[str]:
    """`(p a b)` / `(not (p a b))` / `(increase (f a) …)` / `(>= (f a) 1)` → 参数列表。"""
    t = text.strip()
    if t.startswith("(not "):
        t = t[5:-1].strip()
    m = _FLUENT_RE.match(t)
    if m:
        return m.group(1).split()[1:]
    return t.strip("()").split()[1:]


def _parse_json(raw: Any) -> Any:
    """图里 JSON 以字符串存；坏的 / 空的当作没有。"""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _as_planned(op: Dict[str, Any]) -> Dict[str, Any]:
    """规划时的近似：strike（一击，真实伤害还算武器和护甲）≈ 目标 HP 减掉打人者的力量。"""
    if op.get("op") == "strike":
        return {"op": "add_prop", "entity": op["target"], "label": "Person", "prop": "hp",
                "delta": f"{op['attacker']}.power_level", "scale": -1, "min": 0}
    return op


def _planned_effects(effects: Any) -> List[Dict[str, Any]]:
    """规划器眼里的效果：合约（contract）不算——交易由规则说的条款另外翻译成规划动作
    （agent/contract_types.py 的 planning_deals，extra_actions 带进来）。其余原样。"""
    return [e for e in effects or [] if not (isinstance(e, dict) and e.get("op") == "contract")]


def achieve_ops(conditions: List[Dict[str, Any]], archetypes: Any = ()) -> List[List[Dict[str, Any]]]:
    """效果 achieve 的规划形式：让这些条件成立（别人答应替她办的事，agent/contract_types.py），
    翻译成一般的效果；有"或"（any）时是几种做法，返回每一种的效果列表。
      has_item P kind:x [count n]   P 手上多 n 件那一类的（新的：东西怎么来的不管）
      has_item P 某件                那一件到了 P 手上
      item_at / person_at            挪到那里
      prop_eq / prop_gte / prop_lte  属性变成那个值（布尔的 prop_neq 取反）
      has_rel / not_has_rel          连上 / 断开
      neq                            只是约束，没有效果
    其余的条件没有效果形式：Unsupported。"""
    alts: List[List[Dict[str, Any]]] = [[]]
    for c in conditions or []:
        mine = _achieve_one(c, archetypes)
        alts = [a + b for a in alts for b in mine]
    return alts


def _achieve_one(c: Dict[str, Any], archetypes: Any) -> List[List[Dict[str, Any]]]:
    op = c.get("op")
    if op == "any":
        out: List[List[Dict[str, Any]]] = []
        for sub in c.get("of") or []:
            out += _achieve_one(sub, archetypes)
        if not out:
            raise Unsupported("any with nothing in it")
        return out
    if op == "neq":
        return [[]]
    if op == "has_item":
        item = str(c.get("item") or "")
        if item.lower().startswith("kind:"):
            kind = item[len("kind:"):].strip().lower()
            n = max(1, _int_value(c.get("count")) or 1)
            spawn = {"op": "spawn_item", "held_by": c["person"], ("archetype" if kind in archetypes else "item_kind"): kind}
            return [[dict(spawn) for _ in range(n)]]
        return [[{"op": "hand", "item": item, "to": c["person"]}]]
    if op == "item_at":
        return [[{"op": "relocate", "entity": c["entity"], "to": c["location"]}]]
    if op == "person_at":
        return [[{"op": "relocate", "entity": c["person"], "to": c["location"]}]]
    if op in ("prop_eq", "prop_gte", "prop_lte"):
        return [[{"op": "set_prop", "entity": c["entity"], "label": c.get("label") or "Item", "prop": c["prop"],
                  "value": c.get("value")}]]
    if op == "prop_neq" and isinstance(c.get("value"), bool):
        return [[{"op": "set_prop", "entity": c["entity"], "label": c.get("label") or "Item", "prop": c["prop"],
                  "value": not c["value"]}]]
    if op in ("has_rel", "not_has_rel"):
        base = {k: c[k] for k in ("a", "b", "rel", "a_label", "b_label") if k in c}
        if op == "has_rel":
            return [[dict(base, op="link")]]
        return [[dict(base, op="unlink", bidirectional=True)]]
    raise Unsupported(f"condition '{op}' has no effect form")


def expand_achieve(spec: Dict[str, Any], archetypes: Any = ()) -> List[Dict[str, Any]]:
    """动作里的 achieve 效果换成一般的效果（achieve_ops）；有几种做法就是几个动作（--a1、--a2…，还原成同一个）。"""
    effects = list(spec.get("effects") or [])
    if not any(isinstance(e, dict) and e.get("op") == "achieve" for e in effects):
        return [spec]
    alts: List[List[Dict[str, Any]]] = [[]]
    for e in effects:
        if isinstance(e, dict) and e.get("op") == "achieve":
            mine = achieve_ops(list(e.get("conditions") or []), archetypes)
            alts = [a + b for a in alts for b in mine]
        else:
            alts = [a + [e] for a in alts]
    if len(alts) == 1:
        return [dict(spec, effects=alts[0])]
    return [dict(spec, name=f"{spec['name']}--a{i}", effects=a) for i, a in enumerate(alts, 1)]


_MONEY = "coins"  # 规划里钱数的名字：手上几张钞票（agent/money.py 的 with_cash_counts 写进快照）


def _effects_on(props: Dict[str, Any]) -> List[Dict[str, Any]]:
    from world_interactions import _parse_json_field, normalize_effect

    data = _parse_json_field(props.get("effects_on"))
    out = [normalize_effect(e) for e in data or [] if isinstance(e, dict)]
    for e in out:  # 规划器眼里：合约不算（见 _planned_effects）
        e["ops"] = _planned_effects(e.get("ops"))
    return out


# ---------- 编译器 ----------

class Compiler:
    def __init__(
        self,
        snap: Snapshot,
        character: str,
        cfg: PlanningConfig,
        content,
        extra_actions: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.snap = snap
        self.character = character
        self.cfg = cfg
        self.content = content
        # 调用方额外给的动作（同内容包格式），例如任务线验证里的「完成第 k 阶段」
        self.report = CompileReport()
        self.extra_actions = []
        for spec in list(extra_actions or []) + list(getattr(cfg, "extra_actions", None) or []):
            try:
                self.extra_actions += expand_achieve(spec, getattr(content, "archetypes", {}) or {})
            except Unsupported as e:
                self.report.add(str(spec.get("name")), "achieve", f"skipped: {e}")
        self.objs: Dict[str, Obj] = {}
        self.by_name: Dict[str, str] = {}
        self.preds: Dict[str, List[str]] = {}
        self.fluents: Dict[str, Tuple[str, str]] = {}  # fluent -> (type, prop)
        self.prop_kind: Dict[str, str] = {}  # 会被改写的属性 -> num / bool / sym
        self.sym_values: Dict[str, Set[str]] = {}
        self.facts: Dict[str, Any] = {}  # 谓词 -> 事实来源
        self.pools: Dict[str, Dict[str, Any]] = {}
        self.entries: Dict[str, Tuple[Dict[str, Any], List[str]]] = {}
        self.accepts: Set[Tuple[str, str]] = set()
        self.schemas: List[Schema] = []
        self.goals: List[Schema] = []
        self._members: Dict[str, Optional[Set[str]]] = {}
        self._fact_cache: Dict[str, List[Tuple[str, ...]]] = {}
        self._ids = itertools.count(1)
        self._where = ""

    # ----- 入口 -----

    def compile(self, goal: List[Dict[str, Any]]) -> None:
        self._add_world_objects()
        self._discover(goal)
        self._pool_floor = self._count_needed(goal)
        self._supply = 0  # 计数器展开时记下：生成东西的来源一共还能出几个（树上的木头）
        self._add_pool_objects()
        self._collect_entries()
        for spec in list(self.content.actions.values()) + self.extra_actions:
            self._compile_action(spec)
        self._compile_ephemeral()
        self._compile_use_on()
        self._compile_goal(goal)
        self._require_actions()
        self._drop_impossible()
        if self.cfg.narrow_types:
            self._narrow()
        if self.cfg.relevance:
            self._prune()
            if self._simplify_numeric():
                self._prune()
        else:
            self.schemas = [s for s in self.schemas if s.eff]
        if self.cfg.unroll_counters and not self._counts_as_numbers():
            self._unroll_counters()  # 数量按数值算时计数器也留着数值：ENHSP 直接算，不用拆成档位
        self._fold_ground_statics()
        if self.cfg.prune_objects:
            self._prune_objects()
        if self.cfg.count_items:
            # 在对象剪枝之后：太远（max_hops）、超出每类上限（max_per_kind）的东西不算进数量
            self._collapse_counts()

    # ----- 对象 -----

    def _add_obj(self, name: str, typ: str, props: Dict[str, Any], pool: str = "") -> str:
        base = _ident(name)
        oid, n = base, 1
        # 用过的 id（小写）：一路记着，不是每加一个都把全部对象过一遍（上万件东西时那是平方级）。
        # objs 在别处增删过（剪枝、数量档位）就重建一次，跟每次现算的结果一样
        taken = self.__dict__.get("_taken")
        if taken is None or len(taken) != len(self.objs):
            taken = self._taken = {o.lower() for o in self.objs}
        while oid.lower() in taken:
            n += 1
            oid = f"{base}_{n}"
        taken.add(oid.lower())
        kind = str(props.get("item_kind") or "").strip().lower() if typ == "item" else ""
        ptype = _ident(f"k-{kind}").lower() if kind else typ
        self.objs[oid] = Obj(oid, name, typ, props, pool, ptype)
        if not pool:
            self.by_name[name] = oid
        return oid

    def _add_world_objects(self) -> None:
        cfg = self.cfg
        allowed_people = None
        if cfg.people != "all":
            allowed_people = {self.character} | set(cfg.people if isinstance(cfg.people, list) else [])
        for name, (label, props) in sorted(self.snap.objects.items()):
            if label == "Item":
                kind = str(props.get("item_kind") or "").lower()
                if name in cfg.exclude_items or kind in cfg.exclude_kinds:
                    continue
            if label == "Person" and allowed_people is not None and name not in allowed_people:
                continue
            self._add_obj(name, TYPE_OF[label], props)
        if self.character not in self.by_name:
            raise ValueError(f"Unknown character: {self.character}")

    def _of_type(self, typ: str) -> List[Obj]:
        members = _MEMBERS[typ]
        return [o for o in self.objs.values() if o.type in members]

    def _kind(self, obj: Obj) -> str:
        return str(obj.props.get("item_kind") or "").strip().lower()

    # ----- 发现：哪些属性会变、要预留哪些 spawn 对象 -----

    def _active_actions(self) -> List[Dict[str, Any]]:
        out = [s for n, s in self.content.actions.items() if not self._excluded(n)]
        out += [s for s in self.extra_actions if not self._excluded(str(s["name"]))]
        if not self._excluded("interact"):
            out += [spec for _, spec in self._ephemeral()]
        return out

    def _ephemeral(self) -> List[Tuple[Obj, Dict[str, Any]]]:
        """物品上 LLM 发明的声明式临时动作（旧 Cypher 版本规划器看不懂，跳过）。"""
        cached = getattr(self, "_ephemeral_cache", None)
        if cached is not None:
            return cached
        from ephemeral_action_dsl import validate_action_spec

        out: List[Tuple[Obj, Dict[str, Any]]] = []
        for obj in list(self.objs.values()):
            if obj.type != "item" or obj.pool:
                continue
            # 作者写在 script.actions 里的优先（运行时也是这个顺序）
            script = _parse_json(obj.props.get("script"))
            authored = script.get("actions") if isinstance(script, dict) else None
            if isinstance(authored, list) and authored:
                for raw in authored:
                    action, err = validate_action_spec(raw, host_item=obj.name)
                    if action is None:
                        self.report.add(f"interact:{obj.name}", "", f"authored action rejected: {err}")
                    else:
                        out.append((obj, action.spec()))
                continue
            data = _parse_json(obj.props.get("ephemeral_actions"))
            for row in data or []:
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                if str(row.get("cypher") or "").strip():
                    self.report.add(f"interact:{obj.name}:{row['id']}", "", "not compiled: legacy Cypher action")
                    continue
                out.append((obj, row))
        self._ephemeral_cache = out
        return out

    def _discover(self, goal: List[Dict[str, Any]]) -> None:
        queue: List[Dict[str, Any]] = []
        conds: List[Dict[str, Any]] = list(goal)
        for spec in self._active_actions():
            queue += _planned_effects(spec.get("effects"))
            if spec.get("enter_state"):
                queue.append({"op": "set_state", "entity": "@actor", "state": spec["enter_state"]})
            conds += list(spec.get("requires") or []) + list(spec.get("plan_requires") or [])
        use_on = not self._excluded("use_on")
        if use_on:
            for obj in list(self.objs.values()):
                for e in _effects_on(obj.props):
                    queue += e.get("ops") or []
                    conds += e.get("preconditions") or []
        while queue:
            op = _as_planned(queue.pop())
            conds += op.get("when") or []
            self._scan_op(op)
            if op.get("op") != "spawn_item":
                continue
            key, props = self._pool_spec(op)
            if key in self.pools:
                continue
            self.pools[key] = props
            if use_on:
                for e in _effects_on(props):
                    queue += e.get("ops") or []
                    conds += e.get("preconditions") or []
        while conds:
            c = conds.pop()
            if c.get("op") == "any":
                conds += c.get("of") or []
            elif c.get("op") in ("prop_eq", "prop_neq") and self.prop_kind.get(c.get("prop")) == "sym":
                if c.get("value") not in (None, ""):
                    self.sym_values.setdefault(c["prop"], set()).add(str(c["value"]))
            elif c.get("op") == "prop_in" and self.prop_kind.get(c.get("prop")) == "sym":
                self.sym_values.setdefault(c["prop"], set()).update(str(v) for v in c.get("values") or [])

    def _scan_op(self, op: Dict[str, Any]) -> None:
        op = _as_planned(op)
        kind = op.get("op")
        prop = op.get("prop")
        if kind == "pay" and _MONEY not in self.cfg.drop_props:
            self.prop_kind[_MONEY] = "num"
            return
        if prop in self.cfg.drop_props:
            return
        if kind == "add_prop":
            self.prop_kind[prop] = "num"
        elif kind == "set_prop":
            value = op.get("value")
            if _is_number(value):
                self.prop_kind[prop] = "num"
            elif isinstance(value, bool):
                self.prop_kind.setdefault(prop, "bool")
            else:
                self.prop_kind.setdefault(prop, "sym")
                if value not in (None, "") and not str(value).startswith("@"):
                    self.sym_values.setdefault(prop, set()).add(str(value))
        elif kind == "set_state" and "state" not in self.cfg.drop_props:
            self.prop_kind.setdefault("state", "sym")
            if op.get("state"):
                self.sym_values.setdefault("state", set()).add(str(op["state"]))

    def _pool_spec(self, op: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        spec = dict(op)
        if spec.get("archetype"):
            from content import apply_archetype

            spec = apply_archetype(spec)
        key = _ident(str(spec.get("archetype") or spec.get("name") or "item")).lower()
        props: Dict[str, Any] = {"portable": True}
        for k in ("item_kind", "portable", "value", "description", "archetype", "effects_on", "accepts_from"):
            if spec.get(k) is not None:
                props[k] = spec[k]
        script = spec.get("script")
        for k, v in ((script or {}).get("initial_state") or {}).items() if isinstance(script, dict) else []:
            if k not in props and isinstance(v, (str, int, float, bool)):
                props[k] = v
        props["name"] = str(spec.get("name") or key)
        return key, props

    def _counts_as_numbers(self) -> bool:
        return bool(self.cfg.count_items) and str(self.cfg.count_as).lower() == "numbers"

    def _count_needed(self, goal: List[Dict[str, Any]]) -> int:
        """目标是计数类（工地还缺 6 根）时还差几个（最多 max_levels）：要生成的东西至少预留这么多个，
        不然只预留 spawn_pool（2）个时，规划器以为最多只能砍两根木头。"""
        need = 0
        for c in goal or []:
            if c.get("op") == "has_item" and _int_value(c.get("count")):
                need = max(need, int(_int_value(c.get("count")) or 0))
                continue
            if c.get("op") not in ("prop_lte", "prop_gte"):
                continue
            who = self.character if c.get("entity") in ("@self", "@actor") else str(c.get("entity") or "")
            props = (self.snap.objects.get(who) or ("", {}))[1] or {}
            cur, want = _int_value(props.get(c.get("prop"))), _int_value(c.get("value"))
            if cur is not None and want is not None:
                need = max(need, abs(cur - want))
        return min(need, int(self.cfg.max_levels))

    def _add_pool_objects(self) -> None:
        for key, props in self.pools.items():
            # 配置的数目（spawn_pool / spawn_pool_by）是平时的大小；计数类目标要得更多时，至少给够
            size = max(self.cfg.spawn_pool_by.get(key, self.cfg.spawn_pool), getattr(self, "_pool_floor", 0))
            for i in range(1, size + 1):
                self._add_obj(f"new-{key}-{i}", "item", dict(props), pool=key)

    def _collect_entries(self) -> None:
        for obj in self.objs.values():
            if obj.type != "item":
                continue
            for e in _effects_on(obj.props):
                key = json.dumps(e, sort_keys=True, ensure_ascii=False)
                self.entries.setdefault(key, (e, []))[1].append(obj.id)

    # ----- 词汇表 -----

    def _declare(self, pred: str, types: List[str], facts: Any) -> None:
        old = self.preds.get(pred)
        self.preds[pred] = [_widen(a, b) for a, b in zip(old, types)] if old else list(types)
        self.facts.setdefault(pred, facts)

    def _rel(self, rel: str, a: Term, b: Term) -> Lit:
        rel = rel.upper()
        if rel == "LOCATED_AT":
            pred, types = "located-at", ["thing", "location"]
        elif rel == "HAS_ITEM":
            pred, types = "has-item", ["person", "item"]
        else:
            pred, types = _ident(rel.lower().replace("_", "-")), [a.type, b.type]
        self._declare(pred, types, ("rel", rel))
        return Lit(f"({pred} {a.text} {b.text})", pred)

    def _held(self, t: Term) -> Lit:
        self._declare("held", ["item"], ("held",))
        return Lit(f"(held {t.text})", "held")

    def _fluent(self, prop: str, typ: str) -> str:
        name = _ident(prop).lower()
        old = self.fluents.get(name)
        self.fluents[name] = (_widen(old[0], typ) if old else typ, prop)
        return name

    def _bool_lit(self, prop: str, t: Term) -> Lit:
        pred = _ident(f"is-{prop}").lower()
        self._declare(pred, [t.type], ("bool", prop))
        return Lit(f"({pred} {t.text})", pred)

    def _sym_lit(self, prop: str, value: str, t: Term) -> Lit:
        pred = _ident(f"{prop}-is-{value}").lower()
        self._declare(pred, [t.type], ("sym", prop, value))
        return Lit(f"({pred} {t.text})", pred)

    def _static(self, cond: Dict[str, Any], t: Term) -> Alts:
        key = _strip_cond(cond)
        if t.const:
            obj = self.objs[t.text]
            return TRUE if _eval_static(key, obj.name, obj.props) else FALSE
        pred = _ident(_static_name(key)).lower()[:60]
        while pred in self.facts and self.facts[pred] != ("static", key):
            pred = f"{pred}-{next(self._ids)}"
        self._declare(pred, [t.type], ("static", key))
        return [[Lit(f"({pred} {t.text})", pred)]]

    def _term(self, token: Any, env: Dict[str, Term]) -> Term:
        if isinstance(token, str) and token.startswith("@"):
            key = token[1:]
            if "." in key:
                raise Unsupported(f"{token} is a property, not an entity")
            if key in env:
                return env[key]
            raise Unsupported(f"unknown placeholder {token}")
        oid = self.by_name.get(str(token))
        if oid is None:
            raise Unsupported(f"unknown entity {token}")
        return Term(oid, self.objs[oid].type, const=True)

    # ----- 条件 -----

    def _cond(self, cond: Dict[str, Any], env: Dict[str, Term]) -> Alts:
        op = cond.get("op")
        cfg = self.cfg
        if op in _PROP_CONDS:
            prop = cond.get("prop")
            if prop in cfg.drop_props:
                return TRUE
            t = self._term(cond.get("entity"), env)
            kind = self.prop_kind.get(prop) if prop != "name" else None
            return self._static(cond, t) if kind is None else self._dyn_prop(cond, t, kind, env)
        if op == "any":
            subs = cond.get("of") or []
            if subs and all(
                s.get("op") in _PROP_CONDS
                and s.get("entity") == subs[0].get("entity")
                and self.prop_kind.get(s.get("prop")) is None
                for s in subs
            ):
                return self._static(cond, self._term(subs[0].get("entity"), env))
            out: Alts = []
            for s in subs:
                out += self._cond(s, env)
            return out
        if op == "has_item":
            return [[self._rel("HAS_ITEM", self._term(cond["person"], env), self._term(cond["item"], env))]]
        if op == "person_at":
            return [[self._rel("LOCATED_AT", self._term(cond["person"], env), self._term(cond["location"], env))]]
        if op == "item_at":
            return [[self._rel("LOCATED_AT", self._term(cond["entity"], env), self._term(cond["location"], env))]]
        if op == "not_held":
            return [[self._held(self._term(cond["item"], env)).negate()]]
        if op == "may_use":
            # 约定给的使用权（mark_theirs 记的 usable）；执行时问 deals.may_use
            return self._cond({"op": "prop_eq", "entity": cond["item"], "label": "Item", "prop": "usable",
                               "value": True}, env)
        if op == "money_gte":
            # 钱（agent/money.py）：主规划不管（coins 在 drop_props 里）；带钱再求一次时比手上钞票数（快照里的 coins）
            if _MONEY in cfg.drop_props:
                return TRUE
            want = cond.get("value")
            if cond.get("scale") not in (None, 1, 1.0):
                raise Unsupported("money_gte with scale has no PDDL form")
            return self._cond({"op": "prop_gte", "entity": cond["person"], "label": "Person",
                               "prop": _MONEY, "value": want}, env)
        if op in ("has_rel", "not_has_rel"):
            rel = str(cond.get("rel") or "ADJACENT_TO").upper()
            if rel in cfg.drop_relations:
                return TRUE
            a, b = self._term(cond["a"], env), self._term(cond["b"], env)
            ab, ba = self._rel(rel, a, b), self._rel(rel, b, a)
            if op == "not_has_rel":
                return [[ab.negate(), ba.negate()]]
            return [[ab]] if cond.get("directed") else [[ab], [ba]]
        if op == "neq":
            a, b = self._term(cond["a"], env), self._term(cond["b"], env)
            if a.const and b.const:
                return TRUE if a.text != b.text else FALSE
            return [[Lit(f"(= {a.text} {b.text})", "=").negate()]]
        raise Unsupported(f"condition '{op}' has no PDDL form")

    def _dyn_prop(self, cond: Dict[str, Any], t: Term, kind: str, env: Optional[Dict[str, Term]] = None) -> Alts:
        op, prop, want = cond["op"], cond["prop"], cond.get("value")
        if kind == "num":
            expr = f"({self._fluent(prop, t.type)} {t.text})"
            f = _ident(prop).lower()
            if op in ("prop_gte", "prop_lte"):
                sign = ">=" if op == "prop_gte" else "<="
                if isinstance(want, str) and want.startswith("@"):
                    # 和另一个实体的属性比：(>= (coins ?c) (value ?i))
                    ent, _, p2 = want[1:].partition(".")
                    if not p2:
                        raise Unsupported(f"value {want} is not a property")
                    src = self._term("@" + ent, env or {})
                    g = self._fluent(p2, src.type)
                    rhs = f"({g} {src.text})"
                    # 第二个字面量恒真，只为让 (value ?i) 这个函数被声明、被赋初值
                    return [[Lit(f"({sign} {expr} {rhs})", f, numeric=True),
                             Lit(f"(>= {rhs} {rhs})", g, numeric=True)]]
                return [[Lit(f"({sign} {expr} {_num(want or 0)})", f, numeric=True)]]
            if op in ("prop_eq", "prop_neq") and _is_number(want):
                if op == "prop_eq":
                    return [[Lit(f"(= {expr} {_num(want)})", f, numeric=True)]]
                return [[Lit(f"(< {expr} {_num(want)})", f, numeric=True)],
                        [Lit(f"(> {expr} {_num(want)})", f, numeric=True)]]
            raise Unsupported(f"{op} on numeric property '{prop}'")
        if kind == "bool":
            lit = self._bool_lit(prop, t)
            if op == "prop_eq" and isinstance(want, bool):
                return [[lit if want else lit.negate()]]
            if op == "prop_neq" and isinstance(want, bool):
                return [[lit.negate() if want else lit]]
            raise Unsupported(f"{op} on boolean property '{prop}'")
        if op in ("prop_eq", "prop_neq"):
            if want in (None, ""):
                lits = [self._sym_lit(prop, v, t).negate() for v in sorted(self.sym_values.get(prop, ()))]
                return [lits] if op == "prop_eq" else [[l.negate()] for l in lits]
            lit = self._sym_lit(prop, str(want), t)
            return [[lit]] if op == "prop_eq" else [[lit.negate()]]
        if op == "prop_in" and not cond.get("prefix"):
            return [[self._sym_lit(prop, str(v), t)] for v in cond.get("values") or []]
        raise Unsupported(f"{op} on property '{prop}'")

    # ----- 效果 -----

    def _op(self, v: Variant, op: Dict[str, Any], env: Dict[str, Term]) -> Variant:
        op = _as_planned(op)
        kind = op.get("op")
        w = Variant(list(v.pre), list(v.eff), list(v.params))
        if kind in ("set_prop", "add_prop"):
            prop = op["prop"]
            if prop in self.cfg.drop_props:
                raise Unsupported(f"property '{prop}' is in drop_props")
            t = self._term(op["entity"], env)
            if kind == "add_prop":
                w.eff.append(self._add_prop(op, prop, t, env))
            else:
                self._set_prop(w, prop, op.get("value"), t)
            return w
        if kind == "pay":
            # 付钱：主规划不管；带钱再求一次时就是两边的钞票数（coins）一减一加
            if _MONEY in self.cfg.drop_props:
                return w
            for who, sign in (("from", -1.0), ("to", 1.0)):
                spec = {"op": "add_prop", "entity": op[who], "label": "Person", "prop": _MONEY,
                        "delta": op.get("amount", 0), "scale": sign * float(op.get("scale", 1) or 1)}
                w.eff.append(self._add_prop(spec, _MONEY, self._term(op[who], env), env))
            return w
        if kind == "set_state":
            if "state" in self.cfg.drop_props:
                raise Unsupported("property 'state' is in drop_props")
            self._set_sym(w, "state", op.get("state"), self._term(op["entity"], env))
            return w
        if kind == "interact":
            # 记进 a 的关系档案：规划只关心「a 有一份关于 b 的档案」（REGARD 边；如 talk 之后认识了）
            if "REGARD" in self.cfg.drop_relations:
                raise Unsupported("relation REGARD is in drop_relations")
            lit = self._rel("REGARD", self._term(op["a"], env), self._term(op["b"], env))
            w.eff.append(Eff(lit.text, lit.sym))
            return w
        if kind in ("link", "unlink"):
            rel = str(op.get("rel") or "ADJACENT_TO").upper()
            if rel in self.cfg.drop_relations:
                raise Unsupported(f"relation {rel} is in drop_relations")
            a, b = self._term(op["a"], env), self._term(op["b"], env)
            pairs = [(a, b)] + ([(b, a)] if op.get("bidirectional") else [])
            for x, y in pairs:
                lit = self._rel(rel, x, y)
                w.eff.append(Eff(lit.text if kind == "link" else f"(not {lit.text})", lit.sym))
                if rel == "HAS_ITEM":
                    held = self._held(y)
                    w.eff.append(Eff(held.text if kind == "link" else f"(not {held.text})", "held"))
            return w
        if kind == "relocate":
            e, to = self._term(op["entity"], env), self._term(op["to"], env)
            old = [l.args()[1] for l in w.pre if not l.neg and l.sym == "located-at" and l.args()[0] == e.text]
            if not old and e.type == "person":
                var = f"?from{next(self._ids)}"
                w.params.append((var, "location"))
                w.pre.append(self._rel("LOCATED_AT", e, Term(var, "location")))
                old = [var]
            for loc in old:
                w.eff.append(Eff(f"(not (located-at {e.text} {loc}))", "located-at"))
            if e.type == "item":
                self._drop_holder(w, e)
            w.eff.append(Eff(self._rel("LOCATED_AT", e, to).text, "located-at"))
            return w
        if kind == "hand":
            # 那一件到了 to 手上（achieve 的 has_item）：先从原来的人手上拿掉
            e, to = self._term(op["item"], env), self._term(op["to"], env)
            self._drop_holder(w, e)
            w.eff.append(Eff(self._rel("HAS_ITEM", to, e).text, "has-item"))
            w.eff.append(Eff(self._held(e).text, "held"))
            return w
        if kind == "delete_entity":
            e = self._term(op["entity"], env)
            if e.type != "item":
                raise Unsupported("only items can be deleted")
            found = False
            for l in w.pre:
                if l.neg:
                    continue
                if l.sym == "located-at" and l.args()[0] == e.text:
                    w.eff.append(Eff(f"(not {l.text})", "located-at"))
                    found = True
                if l.sym == "has-item" and l.args()[1] == e.text:
                    w.eff.append(Eff(f"(not {l.text})", "has-item"))
                    found = True
            w.eff.append(Eff(f"(not {self._held(e).text})", "held"))
            if not found:
                self.report.add(self._where, "delete_entity", "approx: no known location/holder to clear")
            return w
        if kind == "spawn_item":
            key, _ = self._pool_spec(op)
            var = f"?new{next(self._ids)}"
            w.params.append((var, "item"))
            self._declare("unspawned", ["item"], ("unspawned",))
            self._declare(f"pool-{key}", ["item"], ("pool", key))
            w.pre += [Lit(f"(unspawned {var})", "unspawned"), Lit(f"(pool-{key} {var})", f"pool-{key}")]
            w.eff.append(Eff(f"(not (unspawned {var}))", "unspawned"))
            new = Term(var, "item")
            if op.get("held_by"):
                holder = self._term(op["held_by"], env)
                w.eff.append(Eff(self._rel("HAS_ITEM", holder, new).text, "has-item"))
                w.eff.append(Eff(self._held(new).text, "held"))
            elif op.get("in"):  # 放进容器（柜台里多一碗）
                box = self._term(op["in"], env)
                w.eff.append(Eff(self._rel("CONTAINS", box, new).text, "contains"))
            elif op.get("located_at"):
                loc = self._term(op["located_at"], env)
                w.eff.append(Eff(self._rel("LOCATED_AT", new, loc).text, "located-at"))
            return w
        raise Unsupported(f"operation '{kind}' has no PDDL form")

    def _drop_holder(self, w: Variant, e: Term) -> None:
        holders = [l for l in w.pre if not l.neg and l.sym == "has-item" and l.args()[1] == e.text]
        for l in holders:
            w.eff.append(Eff(f"(not {l.text})", "has-item"))
        w.eff.append(Eff(f"(not {self._held(e).text})", "held"))
        if not holders and Lit(f"(held {e.text})", "held", neg=True) not in w.pre:
            self.report.add(self._where, "relocate", "approx: previous holder not cleared")

    def _add_prop(self, op: Dict[str, Any], prop: str, t: Term, env: Dict[str, Term]) -> Eff:
        f = self._fluent(prop, t.type)
        expr = f"({f} {t.text})"
        scale = float(op.get("scale", 1))
        delta = op.get("delta", 0)
        reads: Set[str] = set()
        if isinstance(delta, str) and delta.startswith("@"):
            ent, _, p2 = delta[1:].partition(".")
            if not p2:
                raise Unsupported(f"delta {delta} is not a property")
            src = self._term("@" + ent, env)
            g = self._fluent(p2, src.type)
            reads.add(g)
            amount = f"({g} {src.text})"
            if scale == 1:
                text = f"(increase {expr} {amount})"
            elif scale == -1:
                text = f"(decrease {expr} {amount})"
            else:
                text = f"(increase {expr} (* {_num(scale)} {amount}))"
        else:
            try:
                d = float(delta) * scale
            except (TypeError, ValueError):
                raise Unsupported(f"delta {delta!r} is not a number")
            text = f"(increase {expr} {_num(d)})" if d >= 0 else f"(decrease {expr} {_num(-d)})"
        if op.get("min") is not None or op.get("max") is not None:
            self.report.add(self._where, f"add_prop {prop}", "approx: min/max clamp ignored")
        return Eff(text, f, frozenset(reads))

    def _set_prop(self, w: Variant, prop: str, value: Any, t: Term) -> None:
        if isinstance(value, str) and value.startswith("@"):
            raise Unsupported(f"value {value} comes from a placeholder")
        kind = self.prop_kind[prop]
        if kind == "num":
            if not _is_number(value):
                raise Unsupported(f"non-numeric value for numeric '{prop}'")
            f = self._fluent(prop, t.type)
            w.eff.append(Eff(f"(assign ({f} {t.text}) {_num(value)})", f))
        elif kind == "bool":
            lit = self._bool_lit(prop, t)
            w.eff.append(Eff(lit.text if value else f"(not {lit.text})", lit.sym))
        else:
            self._set_sym(w, prop, value, t)

    def _set_sym(self, w: Variant, prop: str, value: Any, t: Term) -> None:
        for v in sorted(self.sym_values.get(prop, ())):
            if value is not None and str(v) == str(value):
                continue
            lit = self._sym_lit(prop, v, t)
            w.eff.append(Eff(f"(not {lit.text})", lit.sym))
        if value not in (None, ""):
            lit = self._sym_lit(prop, str(value), t)
            w.eff.append(Eff(lit.text, lit.sym))

    # ----- 动作 -----

    def _me(self, t: Term) -> Lit:
        self._declare("is-me", ["person"], ("me",))
        return Lit(f"(is-me {t.text})", "is-me")

    def _build(
        self,
        name: str,
        source: str,
        env: Dict[str, Term],
        params: List[Tuple[str, str]],
        decode: List[str],
        requires: List[Dict[str, Any]],
        effects: List[Dict[str, Any]],
        over: Dict[str, Any],
        extra: Optional[List[Lit]] = None,
    ) -> None:
        self._where = name
        effects = _planned_effects(effects)
        variants = [Variant([self._me(env["actor"])] + list(extra or []))]
        for idx, cond in enumerate(requires):
            part = f"requires[{idx}] {cond.get('op')}"
            if _selected(over.get("drop_requires"), idx, cond):
                self.report.add(name, part, "dropped by planning.json")
                continue
            try:
                alts = self._cond(cond, env)
            except Unsupported as e:
                self.report.add(name, part, f"ignored (assumed true): {e}")
                continue
            variants = [x for v in variants for alt in alts for x in [v.with_pre(alt)] if x.consistent()]
        written: Set[str] = set()
        for idx, op in enumerate(effects):
            part = f"effects[{idx}] {op.get('op')}"
            if _selected(over.get("drop_effects"), idx, op):
                self.report.add(name, part, "dropped by planning.json")
                continue
            try:
                when = op.get("when")
                when_alts: Alts = TRUE
                for c in when or []:
                    when_alts = _and(when_alts, self._cond(c, env))
                if when and {l.sym for alt in when_alts for l in alt} & written:
                    raise Unsupported("`when` reads a value changed earlier in the same action")
                new: List[Variant] = []
                for v in variants:
                    for alt in when_alts:
                        x = v.with_pre(alt)
                        if x.consistent():
                            new.append(self._op(x, op, env))
                    if when:
                        for alt in _not(when_alts):
                            x = v.with_pre(alt)
                            if x.consistent():
                                new.append(x)
                if len(new) > self.cfg.max_variants:
                    raise Unsupported(f"too many variants ({len(new)} > max_variants)")
                for x in new:
                    written |= {e.sym for e in x.eff}
                variants = new
            except Unsupported as e:
                self.report.add(name, part, f"ignored: {e}")
        if not variants:
            self.report.add(name, "", "never applicable (conditions contradict)")
            return
        if not any(v.eff for v in variants):
            self.report.add(name, "", "no state change to plan with")
            return
        if source != name and self._excluded(name):
            self.report.add(name, "", "excluded by planning.json")
            return
        for i, v in enumerate(variants, 1):
            sname = name if len(variants) == 1 else f"{name}--v{i}"
            self.schemas.append(Schema(_ident(sname), source, params + v.params, decode, v.pre, v.eff))

    def _excluded(self, name: str) -> bool:
        from fnmatch import fnmatchcase

        spec = self.content.actions.get(name) if hasattr(self.content, "actions") else None
        if isinstance(spec, dict) and spec.get("planning") is False:
            return True  # 动作自己声明不给规划器用（如 loot：别为了搜身去杀人）
        if isinstance(spec, dict) and any(isinstance(e, dict) and e.get("op") == "contract"
                                          for e in spec.get("effects") or []):
            return True  # 合约动作（买、卖、点菜）：规划器用规则翻译的交易（contract_types.planning_deals）
        return any(fnmatchcase(name, pat) for pat in self.cfg.exclude_actions)

    def _compile_action(self, spec: Dict[str, Any]) -> None:
        name = str(spec["name"])
        if self._excluded(name):
            self.report.add(name, "", "excluded by planning.json")
            return
        over = self.cfg.actions.get(name) or {}
        env: Dict[str, Term] = {}
        params: List[Tuple[str, str]] = []
        for p in spec["params"]:
            t = Term("?" + _ident(p["name"]).lower(), TYPE_OF[p["type"]])
            env[p["name"]] = t
            params.append((t.text, t.type))
        env["actor"] = env[spec["params"][0]["name"]]
        decode = [v for v, _ in params]
        source = name
        how = spec.get("decode_as")
        if isinstance(how, dict) and how.get("skip"):
            source, decode = "", []  # 只在规划里有的一步（约定办成、收钱），计划里不出现
        elif isinstance(how, dict) and how.get("action"):
            # 临时加的动作还原成游戏里的哪个动作、哪些参数（@x = 这个动作的参数，别的原样）
            source = str(how["action"])
            decode = [env[a[1:]].text if isinstance(a, str) and a.startswith("@") and a[1:] in env else str(a)
                      for a in how.get("args") or []]
        effects = list(spec.get("effects") or [])
        if spec.get("enter_state"):
            effects.append({"op": "set_state", "entity": "@actor", "state": spec["enter_state"]})
        n = len(self.schemas)
        # plan_requires：只在规划时加的条件（规划器不替她去偷：拿东西的动作不拿别人的，见 mark_theirs）
        requires = list(spec.get("requires") or []) + list(spec.get("plan_requires") or [])
        self._build(name, source, env, params, decode, requires, effects, over)
        if over.get("pddl"):
            # 自动版本只用来登记谓词词汇，随后换成手写的
            del self.schemas[n:]
            self.report.rows = [r for r in self.report.rows if r[0] != name]
            self._manual(name, params, decode, env, over["pddl"])

    def _manual(self, name: str, params, decode, env, pddl: Dict[str, Any]) -> None:
        """planning.json 里手写的 pre / eff（用本编译器的谓词名）。"""
        sym_re = re.compile(r"\(\s*(?:not\s*\(\s*)?([A-Za-z][\w-]*)")

        def sym(text: str) -> str:
            m = sym_re.match(text)
            return m.group(1) if m else ""

        pre = [self._me(env["actor"])] + [Lit(str(t), sym(str(t))) for t in pddl.get("pre") or []]
        eff = [Eff(str(t), sym(str(t))) for t in pddl.get("eff") or []]
        self.report.add(name, "", "hand-written PDDL from planning.json")
        self.schemas.append(Schema(_ident(name), name, list(params), decode, pre, eff))

    def _compile_ephemeral(self) -> None:
        """每个声明式临时动作 → 一个 PDDL 动作，解码回游戏里的 interact(actor, 物品, id)。"""
        if self._excluded("interact"):
            self.report.add("interact", "", "excluded by planning.json")
            return
        from ephemeral_action_dsl import IMPLICIT_REQUIRES

        over = self.cfg.actions.get("interact") or {}
        for obj, spec in self._ephemeral():
            actor, here = Term("?actor", "person"), Term("?here", "location")
            env = {"actor": actor, "target": Term(obj.id, obj.type, const=True), "here": here}
            params = [("?actor", "person"), ("?here", "location")]
            requires = list(IMPLICIT_REQUIRES) + list(spec.get("requires") or [])
            name = f"interact--{obj.name}--{spec['id']}"
            # 解码：非对象 token 原样输出 → 第三个参数就是临时动作 id
            decode = ["?actor", obj.id, str(spec["id"])]
            self._build(name, "interact", env, params, decode, requires, list(spec.get("effects") or []), over)

    def _compile_use_on(self) -> None:
        if self._excluded("use_on"):
            self.report.add("use_on", "", "excluded by planning.json")
            return
        from world_interactions import _parse_json_field, _tool_accepted

        over = self.cfg.actions.get("use_on") or {}
        for n, (effect, tools) in enumerate(self.entries.values(), 1):
            skill = str(effect.get("skill") or "")
            if skill and self._excluded(skill):
                self.report.add(skill, "", "not learned")
                continue
            target = str(effect.get("target") or "").strip()
            actor, tool, here = Term("?actor", "person"), Term("?tool", "item"), Term("?here", "location")
            params = [("?actor", "person"), ("?tool", "item")]
            tool_pred = f"tool-{n}"
            self._declare(tool_pred, ["item"], ("tools", set(tools)))
            extra = [Lit(f"({tool_pred} ?tool)", tool_pred)]
            if target.lower().startswith("kind:"):
                kind = target[5:].strip().lower()
                tgt = Term("?target", "item")
                params.append(("?target", "item"))
                extra += self._static(_kind_cond(kind), tgt)[0]
                is_kind = _static_test(_kind_cond(kind))
                targets = [o for o in self.objs.values() if o.type == "item" and is_kind(o.name, o.props)]
                label = kind
            else:
                oid = self.by_name.get(target)
                if oid is None:
                    continue
                tgt = Term(oid, self.objs[oid].type, const=True)
                targets = [self.objs[oid]]
                label = target
            params.append(("?here", "location"))
            pairs = set()
            for t in targets:
                accepts = _parse_json_field(t.props.get("accepts_from"))
                accepts = [str(x) for x in accepts] if isinstance(accepts, list) else []
                if not accepts and t.props.get("key_item"):
                    accepts = [str(t.props["key_item"])]
                for tid in tools:
                    tool_obj = self.objs[tid]
                    if _tool_accepted(tool_obj.name, accepts, tool_kind=self._kind(tool_obj)):
                        pairs.add((t.id, tid))
            first = self.objs[tools[0]]
            name = f"use_on--{self._kind(first) or first.name}--{label}"
            if not pairs:
                self.report.add(name, "", "skipped: no target accepts these tools")
                continue
            self.accepts |= pairs
            self._declare("accepts", ["thing", "item"], ("accepts",))
            extra.append(Lit(f"(accepts {tgt.text} ?tool)", "accepts"))
            extra.append(self._rel("LOCATED_AT", tgt, here))
            env = {"actor": actor, "tool": tool, "target": tgt, "here": here, "target_loc": here}
            requires = [
                {"op": "has_item", "person": "@actor", "item": "@tool"},
                {"op": "prop_gte", "entity": "@actor", "label": "Person", "prop": "hp", "value": 1},
                {"op": "person_at", "person": "@actor", "location": "@here"},
            ] + list(effect.get("preconditions") or [])
            decode = ["?actor", "?tool", tgt.text, "?here", "?here"]
            had = len(self.schemas)
            self._build(name, "use_on", env, params, decode, requires, list(effect.get("ops") or []), over, extra)
            for s in self.schemas[had:]:
                s.skill = skill

    # ----- 目标 -----

    def _require_actions(self) -> None:
        """一定要用到的动作：它多一个效果 (used-<名>)，目标里要求它成立。内容里没有 / 编不出来就做不成。"""
        for name in sorted(self.cfg.require_actions):
            pred = "used-" + _ident(name).lower()
            mine = [s for s in self.schemas if s.source == name]
            if not mine:
                raise ValueError(f"{name} can't be done here")
            self._declare(pred, [], ("goal",))
            for s in mine:
                s.eff.append(Eff(f"({pred})", pred))
            self.goals = [replace(g, pre=g.pre + [Lit(f"({pred})", pred)]) for g in self.goals]

    def _compile_goal(self, goal: List[Dict[str, Any]]) -> None:
        self._where = "goal"
        me = self.by_name[self.character]
        env: Dict[str, Term] = {"self": Term(me, "person", const=True), "actor": Term(me, "person", const=True)}
        params: List[Tuple[str, str]] = []
        extra: List[Lit] = []

        def bind(value: Any) -> Any:
            if isinstance(value, str) and value.lower().startswith("kind:"):
                var = f"g{len(params) + 1}"
                t = Term(f"?{var}", "item")
                env[var] = t
                params.append((t.text, "item"))
                extra.extend(self._static(_kind_cond(value[5:].strip().lower()), t)[0])
                return f"@{var}"
            return value

        conds = []
        for c in goal:
            n = _int_value(c.get("count")) if c.get("op") == "has_item" else None
            c = {k: v for k, v in c.items() if k != "count"} if c.get("op") == "has_item" else c
            item = str(c.get("item") or "")
            if n is None or n <= 1 or not item.lower().startswith("kind:"):
                conds.append({k: bind(v) for k, v in c.items()})
                continue
            # 某类东西至少 n 件：n 件两两不同的（一模一样的东西之后按数量算：_collapse_counts）
            mine = [{k: bind(v) for k, v in c.items()} for _ in range(n)]
            conds += mine
            vs = [m["item"] for m in mine]
            conds += [{"op": "neq", "a": x, "b": y} for k, x in enumerate(vs) for y in vs[k + 1:]]
        alts: Alts = [list(extra)]
        for c in conds:
            try:
                alts = _and(alts, self._cond(c, env))
            except Unsupported as e:
                raise ValueError(f"Goal condition {c.get('op')} cannot be planned: {e}") from e
        alts = [a for a in alts if Variant(a).consistent()]
        if not alts:
            raise ValueError("Goal is impossible in this world")
        self._declare("goal-reached", [], ("goal",))
        for i, alt in enumerate(alts, 1):
            self.goals.append(Schema(
                f"reach-goal--v{i}" if len(alts) > 1 else "reach-goal",
                "", list(params), [], alt, [Eff("(goal-reached)", "goal-reached")], goal=True,
            ))

    # ----- 相关性剪枝 -----

    def _helps(self, s: Schema, e: Eff, needs: Dict[Tuple[str, str], Set[Tuple[Any, ...]]]) -> bool:
        """效果 e 能否满足某个所需事实：谓词、方向一致，且参数能对上（常量相等 / 变量类型容得下且没被 ≠ 排除）。
        所需事实的参数：常量、"*"（任意），或一组对象（frozenset：只有这些对象才有用，见 _bindings）。"""
        eargs = _atom_args(e.text)
        types: Dict[str, str] = {}
        for var, typ in s.params:
            types.setdefault(var, typ)
        neq = {tuple(l.args()) for l in s.pre if l.sym == "=" and l.neg}

        def fits(ea: str, na: str) -> bool:
            obj = self.objs.get(na)
            return (obj is not None and self._fits(obj, types.get(ea, "object"))
                    and (ea, na) not in neq and (na, ea) not in neq)

        def match(nargs: Tuple[Any, ...]) -> bool:
            if len(nargs) != len(eargs):
                return True
            for ea, na in zip(eargs, nargs):
                if na == "*":
                    continue
                if isinstance(na, frozenset):
                    if not (any(fits(ea, o) for o in na) if ea.startswith("?") else ea in na):
                        return False
                elif ea.startswith("?"):
                    if not fits(ea, na):
                        return False
                elif ea != na:
                    return False
            return True

        def covers(nargs: Tuple[Any, ...], fact: Tuple[str, ...]) -> bool:
            return len(nargs) != len(fact) or all(
                na == "*" or (fa in na if isinstance(na, frozenset) else fa == na) for na, fa in zip(nargs, fact))

        for p in e.gives():
            wanted = [n for n in needs.get((e.sym, p), ()) if match(n)]
            if not wanted:
                continue
            # 松弛：否定前提只为「初始就为真」的事实去找删除它的动作（不考虑先做出来再撤销）；
            # 那个事实还得落在需要它的范围里（例如只有还没拿到手的东西，"没被拿着"才有用）
            if p == "-" and self.cfg.negative_needs == "initial" and e.sym in self.facts:
                if not any(match(f) and any(covers(n, f) for n in wanted) for f in self._facts(e.sym)):
                    continue
            return True
        return False

    def _bindings(self, s: Schema, helpful: List[Eff],
                  needs: Dict[Tuple[str, str], Set[Tuple[Any, ...]]]) -> Dict[str, frozenset]:
        """动作因为这些效果才有用：每个参数只取真用得上的对象——
        需要这个效果的那些需要能接受的（交木头要"拿着木头"，所以捡起来的 ?i 只取木头），
        再去掉效果本来就成立的（已经拿在手里的东西，捡起来什么也得不到）。
        有用的效果里有一个不含这个参数，就不收窄。松弛语义（不看删除）下这样剪不会丢掉有用的动作。"""
        types: Dict[str, str] = {}
        for var, typ in s.params:
            types.setdefault(var, typ)
        out: Dict[str, frozenset] = {}
        for var, typ in types.items():
            allowed: Set[str] = set()
            for e in helpful:
                args = _atom_args(e.text)
                if var not in args:
                    allowed = set()
                    break
                pos = args.index(var)
                fitting = {o.id for o in self.objs.values() if self._fits(o, typ)}
                got: Set[str] = set()
                for p in e.gives():
                    for n in needs.get((e.sym, p), ()):
                        if len(n) != len(args) or any(
                                not a.startswith("?") and na != "*"
                                and not (a in na if isinstance(na, frozenset) else a == na)
                                for a, na in zip(args, n)):
                            continue  # 常量位置对不上这条需要
                        na = n[pos]
                        got |= fitting if na == "*" else (fitting & set(na) if isinstance(na, frozenset)
                                                          else fitting & {na})
                single = all(a == var or not a.startswith("?") for a in args)
                if single and e.gives() == {"+"} and e.sym in self.facts:
                    true_now = set(self._facts(e.sym))
                    got = {o for o in got if tuple(o if a == var else a for a in args) not in true_now}
                if not got:
                    allowed = set()
                    break
                allowed |= got
            else:
                if allowed:
                    out[var] = frozenset(allowed)
        return out

    def _add_needs(self, needs: Dict[Tuple[str, str], Set[Tuple[Any, ...]]], s: Schema,
                   bound: Optional[Dict[str, frozenset]] = None) -> None:
        """s 的前提要什么。变量记成它能取的对象（参数类型容得下的，或 _bindings 收窄过的），
        不记成"任意"：交木头要的是"拿着一根木头"，做出一把矛帮不上。"""
        bound = bound or {}
        types: Dict[str, str] = {}
        for var, typ in s.params:
            types.setdefault(var, typ)
        objs: Dict[str, Any] = {}

        def of(var: str) -> Any:
            if var in bound:
                return bound[var]
            typ = types.get(var, "object")
            if typ == "object":
                return "*"
            if typ not in objs:
                objs[typ] = frozenset(o.id for o in self.objs.values() if self._fits(o, typ))
            return objs[typ]

        for l in s.pre:
            args = tuple(of(a) if a.startswith("?") else a for a in _atom_args(l.text))
            for p in l.needs():
                needs.setdefault((l.sym, p), set()).add(args)

    @staticmethod
    def _uses_up(s: Schema, e: Eff) -> bool:
        """东西被吃掉、用掉了："没人拿着它了"，可它也不在任何地方，谁都捡不起来——不算帮了"捡起来"的忙。
        （不然每道要捡东西的题都会带上吃喝动作，跟着带上饥饿这种数值，只能交给慢得多的数值求解器。）"""
        if e.sym != "held" or e.gives() != {"-"}:
            return False
        thing = _atom_args(e.text)[0]
        return not any(o is not e and o.gives() == {"+"} and thing in _atom_args(o.text) for o in s.eff)

    def _prune(self) -> None:
        """只保留能把某个所需事实往需要的方向推的动作；保留动作里所有涉及相关符号的效果。
        动作引出的需要按它真正有用的对象收窄（_bindings）；后来又因为别的效果、对别的对象有用了，
        就放宽再推一遍，不会漏掉。"""
        needs: Dict[Tuple[str, str], Set[Tuple[Any, ...]]] = {}
        for g in self.goals:
            self._add_needs(needs, g)
        active: Dict[int, Dict[str, frozenset]] = {}
        changed = True
        while changed:
            changed = False
            for i, s in enumerate(self.schemas):
                helpful = [e for e in s.eff if not self._uses_up(s, e) and self._helps(s, e, needs)]
                if not helpful:
                    continue
                bound = self._bindings(s, helpful, needs)
                if i in active:
                    old = active[i]
                    bound = {v: old[v] | b for v, b in bound.items() if v in old}  # 只会放宽
                    if bound == old:
                        continue
                active[i] = bound
                changed = True
                self._add_needs(needs, s, bound)
                for e in s.eff:
                    for r in e.reads:
                        for p in ("inc", "dec"):
                            needs.setdefault((r, p), set()).add(("*",))
        relevant = {sym for sym, _ in needs}
        kept: List[Schema] = []
        for i, s in enumerate(self.schemas):
            if i not in active:
                self.report.add(s.name, "", "pruned: cannot help reach the goal")
                continue
            kept.append(replace(s, eff=[e for e in s.eff if e.sym in relevant]))
        self.schemas = kept

    def _fold_ground_statics(self) -> None:
        """剩下的动作都不会改、且参数全是常量的条件：编译期按初始状态求值。

        真 → 删掉这个条件；假 → 动作永远做不了，删掉动作。问题更小，而且 ENHSP 会把
        「谓词从不变化 + 全常量参数」的前置条件误判成无解（例：(mood-is-focused Rowan)）。
        """
        changed = {e.sym for s in self.schemas for e in s.eff}

        def fold(schemas: List[Schema]) -> List[Schema]:
            out: List[Schema] = []
            for s in schemas:
                pre: List[Lit] = []
                alive = True
                for lit in s.pre:
                    args = lit.args()
                    if lit.sym == "=" and len(args) == 2 and not any(a.startswith("?") for a in args):
                        # 两个常量相不相等编译时就知道（ENHSP 读到 (not (= Kai Reed)) 会把整个问题判成无解）
                        if (args[0] == args[1]) == lit.neg:
                            alive = False
                            break
                        continue
                    if (
                        lit.numeric or lit.sym in changed or lit.sym not in self.preds
                        or any(a.startswith("?") for a in args)
                    ):
                        pre.append(lit)
                        continue
                    if (tuple(args) in set(self._facts(lit.sym))) == lit.neg:
                        alive = False
                        self.report.add(s.name, "", f"never applicable: {lit.pddl()} is false and never changes")
                        break
                if alive:
                    out.append(replace(s, pre=pre))
            return out

        self.schemas = fold(self.schemas)
        self.goals = fold(self.goals)
        self._fact_cache.clear()

    # ----- 一模一样的东西按数量算 -----

    _PLACE_PREDS = ("located-at", "has-item", "held", "unspawned")

    def _collapse_counts(self) -> None:
        """一模一样的东西（同一类、不变的属性全一样、没被动作 / 目标点名、会变的只有"在哪"）
        不再一个个当对象，只记"某处有几个"：地上某地 / 某人手上 / 还没生成（预留）。
        用到它们的动作改成"从哪儿少一个、到哪儿多一个"；要两个就少两个；只是用一下（斧头）就只要求至少一个。
        8 根一样的木头不会再有"先捡哪根"的组合，也不用再预留生成的空位：交 12 根木头从 60 秒解不出到 0.2 秒。
        计划里这些东西写成 kind:<类>，执行时绑定到真的那件（item_chain.resolve_step_args）。"""
        dynamic = {e.sym for sch in self.all_schemas() for e in sch.eff}
        named: Set[str] = set()
        for sch in self.all_schemas():
            for text in [l.text for l in sch.pre] + [e.text for e in sch.eff] + list(sch.decode):
                named |= {tok for tok in re.findall(r"[A-Za-z][\w-]*", text) if tok in self.objs}
        classes: Dict[str, List[Obj]] = {}
        for o in self.objs.values():
            if o.type == "item" and o.ptype not in _MEMBERS:
                classes.setdefault(o.ptype, []).append(o)
        for cls, members in list(classes.items()):
            # 一叠（钞票，count = 几张，agent/stacks.py）一个节点就是好几件：不够 count_min 也按数量算，不然一叠只当一件
            stacked = any(_units(m) > 1 for m in members)
            if ((sum(_units(m) for m in members) < self.cfg.count_min and not stacked)
                    or any(m.id in named for m in members) or not self._uniform(members, dynamic)):
                classes.pop(cls)
        if not classes:
            return
        out_schemas: List[Schema] = []
        out_goals: List[Schema] = []
        bad: Set[str] = set()
        for _ in range(len(classes) + 1):  # 改写不了的类别去掉，再来一遍
            out_schemas, out_goals, bad = [], [], set()
            for sch in self.schemas:
                out_schemas += self._count_schema(sch, classes, bad)
            for g in self.goals:
                out_goals += self._count_schema(g, classes, bad)
            if not bad:
                break
            for cls in bad:
                classes.pop(cls, None)
            if not classes:
                return
        self._count_classes = {cls: members for cls, members in classes.items()}
        self._count_cap = self._levels_needed(classes, out_schemas + out_goals)
        self._count_start = self._count_places(classes)
        self._taken = None  # objs 下面要改（_add_obj 的 id 集重建）
        for cls, members in classes.items():
            for m in members:
                self.objs.pop(m.id, None)
                if not m.pool:
                    self.by_name.pop(m.name, None)
            self.report.add(cls, "", f"{sum(_units(m) for m in members)} interchangeable items counted instead of listed")
        if not self._counts_as_numbers():
            for i in range(self._count_cap + 1):
                self.objs[f"n{i}"] = Obj(f"n{i}", f"n{i}", "num", {}, "", "num")
            self._declare("succ", ["num", "num"], ("succ",))
        self.schemas, self.goals = out_schemas, out_goals
        if not self.goals:
            raise ValueError("Goal is impossible in this world")
        self._fact_cache.clear()

    def _levels_needed(self, classes: Dict[str, List[Obj]], schemas: List[Schema]) -> int:
        """数量档位建到几：要多少建多少——目标还差几个、每类现有的总数再加上来源最多能生成的
        （树上还有几根；没有已知来源就按目标要几个）、一个动作一次要几个；max_levels 只是安全上限。"""
        need = max(1, getattr(self, "_pool_floor", 0))
        supply = getattr(self, "_supply", 0) or need
        top = need
        made = getattr(self, "_spawned", set())
        for cls, members in classes.items():
            real = sum(_units(m) for m in members if not m.pool)
            top = max(top, real + (supply if cls in made else 0))  # 有动作会生成它，才加上能生成的
        for sch in schemas:
            for lit in sch.pre:
                m = re.match(r"\(not \(cnt-\S+ \S+ n(\d+)\)\)", lit.pddl())
                if m:
                    top = max(top, int(m.group(1)) + 1)
        return min(int(self.cfg.max_levels), top)

    def _uniform(self, members: List[Obj], dynamic: Set[str]) -> bool:
        """这一类东西能不能互换：会变的谓词只有"在哪"那几个；不变的谓词对每一件都一样（预留池的标记除外）。"""
        for pred, types in self.preds.items():
            if pred.startswith("pool-") or pred in self._PLACE_PREDS or pred in ("succ", "goal-reached"):
                continue
            positions = [j for j, t in enumerate(types) if self._fits(members[0], t)]
            if not positions:
                continue
            if pred in dynamic and self._may_change(pred, positions, members):
                return False
            facts = self._facts(pred)
            sig = None
            for m in members:
                mine = frozenset((j, tuple("*" if a == m.id else a for a in f)) for f in facts
                                 for j in positions if f[j] == m.id)
                if sig is None:
                    sig = mine
                elif mine != sig:
                    return False
        return True

    def _may_change(self, pred: str, positions: List[int], members: List[Obj]) -> bool:
        """有没有动作会改这一类东西的这个谓词：效果里那个位置是其中一件，或者是能填它们的变量。
        （工地还缺几根展开成的 need_log-n3 类型是泛泛的 item，但只有 Site 的会变，木头的不会。）"""
        ids = {m.id for m in members}
        for sch in self.all_schemas():
            types: Dict[str, str] = {}
            for var, typ in sch.params:
                types.setdefault(var, typ)
            for e in sch.eff:
                if e.sym != pred:
                    continue
                args = _atom_args(e.text)
                for j in positions:
                    if j >= len(args):
                        continue
                    a = args[j]
                    if a in ids or (a.startswith("?") and self._fits(members[0], types.get(a, "object"))):
                        return True
        return False

    def _count_places(self, classes: Dict[str, List[Obj]]) -> Dict[Tuple[str, str, str], int]:
        """开局每类东西在哪、各几个：(类, at / held / pool, 地点或人)。"""
        held = {f[1]: f[0] for f in self._facts("has-item")} if "has-item" in self.preds else {}
        at = {f[0]: f[1] for f in self._facts("located-at")} if "located-at" in self.preds else {}
        out: Dict[Tuple[str, str, str], int] = {}
        for cls, members in classes.items():
            for m in members:
                if m.id in held:
                    key = (cls, "held", held[m.id])
                elif m.id in at:
                    key = (cls, "at", at[m.id])
                elif m.pool:
                    key = (cls, "pool", "")
                else:
                    continue
                out[key] = out.get(key, 0) + _units(m)  # 一叠按 count 算
            if any(m.pool for m in members):
                out[(cls, "pool", "")] = self._count_cap  # 能生成多少就生成多少，不再受预留个数限制
        return out

    def _count_facts(self, cls: str, where: str) -> List[Tuple[str, ...]]:
        cap = self._count_cap

        def n(c: int) -> str:
            return f"n{min(c, cap)}"

        start = self._count_start
        if where == "pool":
            return [(n(start.get((cls, "pool", ""), 0)),)]
        typ = "location" if where == "at" else "person"
        return [(o.id, n(start.get((cls, where, o.id), 0))) for o in self._of_type(typ)]

    def _count_schema(self, sch: Schema, classes: Dict[str, List[Obj]], bad: Set[str]) -> List[Schema]:
        """把用到"按数量算"的东西的动作改写；参数是泛泛的 item 时，原样一份（管别的东西）+ 每类一份。"""
        types: Dict[str, str] = {}
        for var, typ in sch.params:
            types.setdefault(var, typ)
        options: List[List[Optional[str]]] = []
        vars_: List[str] = []
        for var, typ in types.items():
            fit = [cls for cls, ms in classes.items() if self._fits(ms[0], typ)]
            if not fit:
                continue
            vars_.append(var)
            options.append(([None] if typ != fit[0] or len(fit) > 1 or typ in _MEMBERS else []) + fit)
        if not vars_:
            return [sch]
        if len(vars_) > 3:
            bad.update(c for o in options for c in o if c)
            return [sch]
        out: List[Schema] = []
        for k, combo in enumerate(itertools.product(*options)):
            pick = {v: c for v, c in zip(vars_, combo) if c}
            if not pick:
                out.append(sch)
                continue
            made = self._count_variant(sch, pick, types, classes, bad, k)
            if made is not None:
                out.append(made)
        return out

    def _count_variant(self, sch: Schema, pick: Dict[str, str], types: Dict[str, str],
                       classes: Dict[str, List[Obj]], bad: Set[str], k: int) -> Optional[Schema]:
        start_of: Dict[str, Optional[Tuple[str, str]]] = {v: None for v in pick}
        end_of: Dict[str, Optional[Tuple[str, str]]] = {v: None for v in pick}
        removed: Dict[str, bool] = {v: False for v in pick}
        pre: List[Lit] = []
        rep_obj = {v: classes[c][0] for v, c in pick.items()}
        pool_keys = {c: {m.pool for m in classes[c] if m.pool} for c in set(pick.values())}

        def fail(var: str) -> None:
            bad.add(pick[var])

        def uses(text: str) -> List[str]:
            return [v for v in pick if re.search(re.escape(v) + r"(?![\w-])", text)]

        def item_values(text: str) -> str:
            """`(satiety ?i)` → 这一类东西的那个数（同类东西都一样）。"""
            def one(m: "re.Match[str]") -> str:
                f, var = m.group(1), m.group(2)
                if var not in pick or f not in self.fluents:
                    return m.group(0)
                raw = rep_obj[var].props.get(self.fluents[f][1])
                try:
                    return _num(raw if raw not in (None, "") else 0)
                except (TypeError, ValueError):
                    return m.group(0)
            return re.sub(r"\(([^\s()]+) (\?[\w-]+)\)", one, text)

        for lit in sch.pre:
            nested = uses(lit.text)
            if lit.numeric and nested and not [a for a in lit.args() if a in pick]:
                # 数值条件里用到这件东西自己的数（饱食度……）：换成这一类的数；两边都是数就当场算
                text = item_values(lit.pddl())
                if uses(text):
                    fail(nested[0])
                    return None
                m = re.fullmatch(r"\(\s*(>=|<=|>|<|=)\s+(\S+)\s+(\S+)\s*\)", text)
                if m:
                    try:
                        a, b = float(m.group(2)), float(m.group(3))
                    except ValueError:
                        pre.append(Lit(text, lit.sym, numeric=True))
                        continue
                    ok = {">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b, "=": a == b}[m.group(1)]
                    if not ok:
                        return None  # 这一类东西不满足：这一份做不了
                    continue
                pre.append(Lit(text, lit.sym, numeric=True))
                continue
            args = lit.args()
            mine = [a for a in args if a in pick]
            if not mine:
                pre.append(lit)
                continue
            v = mine[0]
            sym = lit.sym
            if sym == "=":
                continue  # 两件不同的同类东西：数量够就行
            if lit.numeric or len(set(mine)) > 1:
                fail(v)
                return None
            if sym == "located-at" and args[0] == v and not lit.neg:
                start_of[v] = ("at", args[1])
            elif sym == "has-item" and args[1] == v and not lit.neg:
                start_of[v] = ("held", args[0])
            elif sym == "unspawned" and not lit.neg:
                start_of[v] = ("pool", "")
                self._spawned = getattr(self, "_spawned", set()) | {pick[v]}
            elif sym == "held":
                continue  # 跟"在谁手上"一致，数量里已经有了
            elif sym.startswith("pool-"):
                if lit.neg or sym[5:] not in pool_keys[pick[v]]:
                    return None  # 这一类不是那个预留池生成的
            elif sym in self._PLACE_PREDS:
                fail(v)
                return None
            else:
                if not lit.neg and self._never_holds_for(sym, args.index(v), classes[pick[v]]):
                    # 这一类东西从来不在这种关系里，也没有动作能让它进去（比如没有一根木头装在箱子里）：
                    # 这一份做不了，但这一类照样按数量算
                    return None
                if any(a.startswith("?") and a != v for a in args):
                    fail(v)
                    return None
                ground = tuple(rep_obj[v].id if a == v else a for a in args)
                if (ground in set(self._facts(sym))) == lit.neg:
                    return None  # 这一类东西不满足这个不变的条件：这一份做不了
        eff: List[Eff] = []
        for e in sch.eff:
            args = _atom_args(e.text)
            mine = [a for a in args if a in pick]
            if not mine:
                nested = uses(e.text)
                if nested:
                    # `(increase (satiety Kai) (satiety ?i))`：加的是这一类东西的数
                    text = item_values(e.text)
                    if uses(text):
                        fail(nested[0])
                        return None
                    e = replace(e, text=text)
                eff.append(e)
                continue
            v = mine[0]
            neg = e.text.startswith("(not ")
            if e.sym == "located-at" and args[0] == v:
                if neg:
                    removed[v] = True
                else:
                    end_of[v] = ("at", args[1])
            elif e.sym == "has-item" and args[1] == v:
                if neg:
                    removed[v] = True
                else:
                    end_of[v] = ("held", args[0])
            elif e.sym == "unspawned":
                if neg:
                    removed[v] = True
                else:
                    end_of[v] = ("pool", "")
            elif e.sym == "held":
                continue
            else:
                fail(v)
                return None
        delta: Dict[Tuple[str, str, str], int] = {}
        need: Dict[Tuple[str, str, str], int] = {}
        for v, cls in pick.items():
            if start_of[v] is None:
                fail(v)
                return None
            src = (cls,) + start_of[v]
            need[src] = need.get(src, 0) + 1
            if removed[v] or end_of[v] is not None:
                delta[src] = delta.get(src, 0) - 1
            if end_of[v] is not None:
                dst = (cls,) + end_of[v]
                delta[dst] = delta.get(dst, 0) + 1
        params = [(v, t) for v, t in types.items() if v not in pick]
        counter = itertools.count()

        def fresh() -> str:
            var = f"?q{next(counter)}"
            params.append((var, "num"))
            return var

        for place in sorted(set(need) | set(delta)):
            cls, where, arg = place
            if where == "pool":
                # 预留池当作取之不尽：能生成几个由来源决定（树上还有几根），不再多一个"池里剩几个"的参数
                continue
            pred = f"cnt-{cls}-{where}"
            d, r = delta.get(place, 0), need.get(place, 0)
            if self._counts_as_numbers():
                # 数量就是数值：至少有几个、加几减几，都直接写（不用档位、不多参数）
                self.fluents[pred] = ("location" if where == "at" else "person", f"#count:{cls}:{where}")
                fl = f"({pred} {arg})"
                low = max(r, -d if d < 0 else 0)
                if low:
                    pre.append(Lit(f"(>= {fl} {low})", pred, numeric=True))
                if d:
                    eff.append(Eff(f"({'increase' if d > 0 else 'decrease'} {fl} {abs(d)})", pred))
                continue
            self._declare(pred, ["location" if where == "at" else "person", "num"], ("count", cls, where))
            head = f"({pred} {arg} "
            # 至少 r 个：每处只有一个档位成立，"不是 n0 … n(r-1)" 就是至少 r 个，不用多一个参数
            # （只是用一下的工具：斧头"不是 n0" 就行；以前多一个 0..12 的参数，砍树的动作被展开成上万个）
            for i in range(r if d == 0 else 0):
                pre.append(Lit(f"{head}n{i})", pred, neg=True))
            if d == 0:
                continue
            cur = fresh()
            pre.append(Lit(f"{head}{cur})", pred))
            new = cur
            if d < 0:
                for _ in range(-d):  # 往下数 |d| 步：数得出来就是够
                    nxt = fresh()
                    pre.append(Lit(f"(succ {nxt} {new})", "succ"))
                    new = nxt
            else:
                for _ in range(d):
                    nxt = fresh()
                    pre.append(Lit(f"(succ {new} {nxt})", "succ"))
                    new = nxt
            eff += [Eff(f"(not {head}{cur}))", pred), Eff(f"{head}{new})", pred)]
        decode = [f"kind:{self._class_kind(pick[t])}" if t in pick else t for t in sch.decode]
        return replace(sch, name=f"{sch.name}--k{k}", params=params, pre=pre, eff=eff, decode=decode)

    def _class_kind(self, cls: str) -> str:
        ms = (getattr(self, "_count_classes", None) or {}).get(cls) or []
        for o in self.objs.values():
            if o.ptype == cls:
                ms = [o]
                break
        o = ms[0] if ms else None
        if o is not None:
            return str(o.props.get("archetype") or self._kind(o) or cls[2:]).lower()
        return cls[2:] if cls.startswith("k-") else cls

    # ----- 计数器展开成档位 -----

    _EFF_RE = re.compile(r"^\((increase|decrease|assign)\s+\((\S+)\s+([^\s()]+)\)\s+(-?[\d.]+)\)$")
    _CMP_RE = re.compile(r"^\((>=|<=|>|<|=)\s+\((\S+)\s+([^\s()]+)\)\s+(-?[\d.]+)\)$")
    MAX_LEVEL_VARIANTS = 64  # 一个动作按档位最多拆成几份；超过就不展开那个计数器

    def _unroll_counters(self) -> None:
        """小整数计数器（例如工地还缺几根木头）换成档位谓词 (<f>-n<k> ?x)：
        改它的动作按"现在是几"拆成几份，条件在拆的时候就算掉，目标里的比较换成对应的档位。
        只展开这样的：初始值都是 0..max_levels 的整数，动作只把它加 / 减 / 设成整数常量，
        条件只拿它和常量比。展开完没有数值了，就是经典规划，用 Fast Downward 而不是 ENHSP。"""
        cap_all = int(self.cfg.max_levels)
        schemas = self.schemas + self.goals
        ok: Dict[str, int] = {}
        for f, (typ, prop) in self.fluents.items():
            values = [_int_value(o.props.get(prop)) for o in self._of_type(typ)]
            if any(v is None or v < 0 or v > cap_all for v in values):
                continue
            ok[f] = max([0] + [v for v in values if v is not None])
        if not ok:
            return
        grows: Set[str] = set()
        step: Dict[str, int] = {}
        bound: Dict[str, int] = {}
        spawns: Set[str] = set()
        for s in schemas:
            for e in s.eff:
                syms = {e.sym} | set(e.reads)
                hit = [f for f in ok if f in syms]
                if not hit:
                    continue
                m = self._EFF_RE.match(e.text)
                if not m or m.group(2) not in ok or e.reads or _int_value(m.group(4)) is None:
                    for f in hit:
                        ok.pop(f, None)
                    continue
                if m.group(1) == "increase" or (m.group(1) == "assign"):
                    grows.add(m.group(2))
                    step[m.group(2)] = max(step.get(m.group(2), 0), abs(_int_value(m.group(4)) or 0))
                if m.group(1) == "decrease" and any(x.text.startswith("(not (unspawned") for x in s.eff):
                    spawns.add(m.group(2))  # 生成东西时减它：它就是来源（树上还有几根）
            for lit in s.pre:
                if not lit.numeric:
                    continue
                m = self._CMP_RE.match(lit.pddl())
                named = set(re.findall(r"\((\S+)\s", lit.text)) & set(ok)
                if not m or m.group(2) not in ok or len(named) > 1:
                    for f in named:
                        ok.pop(f, None)
                    continue
                bound[m.group(2)] = max(bound.get(m.group(2), 0), int(abs(float(m.group(4)))) + 1)
        if not ok:
            return
        # 要多少建多少：只会减的，最多就是开局的数；会加的，最多到它要比的那个数（或开局的数）再加一步
        cap = {f: (min(cap_all, max(top, bound.get(f, 0)) + step.get(f, 1)) if f in grows else top)
               for f, top in ok.items()}
        for f in spawns & set(ok):
            typ, prop = self.fluents[f]
            self._supply += sum(_int_value(o.props.get(prop)) or 0 for o in self._of_type(typ))

        def slots(sch: Schema) -> List[Tuple[str, str]]:
            out: List[Tuple[str, str]] = []
            for lit in sch.pre:
                m = self._CMP_RE.match(lit.pddl()) if lit.numeric else None
                if m and m.group(2) in ok and (m.group(2), m.group(3)) not in out:
                    out.append((m.group(2), m.group(3)))
            for e in sch.eff:
                m = self._EFF_RE.match(e.text)
                if m and m.group(2) in ok and (m.group(2), m.group(3)) not in out:
                    out.append((m.group(2), m.group(3)))
            return out

        for sch in schemas:
            n = 1
            for f, _ in slots(sch):
                n *= cap[f] + 1
            if n > self.MAX_LEVEL_VARIANTS:
                for f, _ in slots(sch):
                    ok.pop(f, None)
        if not ok:
            return

        def holds(op: str, v: int, bound: float) -> bool:
            return {">=": v >= bound, "<=": v <= bound, ">": v > bound, "<": v < bound, "=": v == bound}[op]

        def unroll(sch: Schema) -> List[Schema]:
            mine = [(f, a) for f, a in slots(sch) if f in ok]
            if not mine:
                return [sch]
            out: List[Schema] = []
            for combo in itertools.product(*[range(cap[f] + 1) for f, _ in mine]):
                level = dict(zip(mine, combo))
                pre: List[Lit] = []
                good = True
                for lit in sch.pre:
                    m = self._CMP_RE.match(lit.pddl()) if lit.numeric else None
                    if m and (m.group(2), m.group(3)) in level:
                        if not holds(m.group(1), level[(m.group(2), m.group(3))], float(m.group(4))):
                            good = False
                            break
                        continue
                    pre.append(lit)
                if not good:
                    continue
                after = dict(level)
                eff: List[Eff] = []
                for e in sch.eff:
                    m = self._EFF_RE.match(e.text)
                    if m and (m.group(2), m.group(3)) in level:
                        key, c = (m.group(2), m.group(3)), int(float(m.group(4)))
                        after[key] = c if m.group(1) == "assign" else after[key] + (c if m.group(1) == "increase" else -c)
                        continue
                    eff.append(e)
                if any(not 0 <= v <= cap[k[0]] for k, v in after.items()):
                    continue  # 越出能表示的范围：这一份不要
                for (f, a), v in level.items():
                    pre.append(Lit(f"({f}-n{v} {a})", f"{f}-n{v}"))
                    if after[(f, a)] != v:
                        eff += [Eff(f"(not ({f}-n{v} {a}))", f"{f}-n{v}"),
                                Eff(f"({f}-n{after[(f, a)]} {a})", f"{f}-n{after[(f, a)]}")]
                tag = "_".join(str(v) for v in combo)
                out.append(replace(sch, name=f"{sch.name}--n{tag}", pre=pre, eff=eff))
            return out

        for f in ok:
            typ, prop = self.fluents[f]
            for v in range(cap[f] + 1):
                self._declare(f"{f}-n{v}", [typ], ("level", prop, v))
        before = len(self.schemas)
        self.schemas = [u for sch in self.schemas for u in unroll(sch)]
        self.goals = [u for g in self.goals for u in unroll(g)]
        for f in ok:
            self.fluents.pop(f, None)
            self.report.add(f, "", f"counter unrolled into levels 0..{cap[f]}")
        if not self.goals:
            raise ValueError("Goal is impossible in this world")
        self._fact_cache.clear()
        if len(self.schemas) != before:
            self.report.add("", "", f"{before} actions became {len(self.schemas)} after unrolling counters")

    # ----- 单调数值化简 -----

    _NUM_RE = re.compile(r"^\((>=|<=|>|<)\s+\((\S+)((?:\s+[^\s()]+)*)\)\s+(-?[\d.]+)\)$")

    def _numeric_verdict(self, lit: Lit, dirs: Dict[str, Set[str]]) -> Optional[bool]:
        """剩下的动作只会让它往有利方向变、且现在已成立 → 恒真；只会往不利方向变、且现在不成立 → 恒假。"""
        if not lit.numeric:
            return None
        m = self._NUM_RE.match(lit.pddl())
        if not m or m.group(2) not in self.fluents:
            return None
        op, f, args, bound = m.group(1), m.group(2), m.group(3).split(), float(m.group(4))
        if len(args) != 1:
            return None
        typ, prop = self.fluents[f]
        objs = [self.objs[args[0]]] if args[0] in self.objs else self._of_type(typ)

        def holds(o: Obj) -> bool:
            try:
                v = float(o.props.get(prop) or 0)
            except (TypeError, ValueError):
                v = 0.0
            return {">=": v >= bound, "<=": v <= bound, ">": v > bound, "<": v < bound}[op]

        truth = {holds(o) for o in objs}
        changes = dirs.get(f, set())
        helpful = changes & lit.needs()
        if truth == {True} and changes <= lit.needs():
            return True
        if truth == {False} and not helpful:
            return False
        return None

    def _simplify_numeric(self) -> bool:
        dirs: Dict[str, Set[str]] = {}
        for s in self.schemas:
            for e in s.eff:
                if e.sym in self.fluents:
                    dirs.setdefault(e.sym, set()).update(e.gives())
        changed = False

        def simplify(s: Schema) -> Optional[Schema]:
            nonlocal changed
            pre: List[Lit] = []
            for lit in s.pre:
                verdict = self._numeric_verdict(lit, dirs)
                if verdict is False:
                    return None
                if verdict is True:
                    changed = True
                    continue
                pre.append(lit)
            return replace(s, pre=pre)

        kept: List[Schema] = []
        for s in self.schemas:
            n = simplify(s)
            if n is None:
                changed = True
                self.report.add(s.name, "", "pruned: a numeric condition can never become true")
            else:
                kept.append(n)
        goals = [g for g in (simplify(g) for g in self.goals) if g is not None]
        if not goals:
            raise ValueError("Goal can never be reached (numeric condition)")
        self.schemas, self.goals = kept, goals
        return changed

    # ----- 类型收窄 -----

    def _fits(self, o: Obj, t: str) -> bool:
        return o.type in _MEMBERS[t] if t in _MEMBERS else o.ptype == t

    @staticmethod
    def _narrower(t: str, cur: str) -> bool:
        if t == cur or cur not in _MEMBERS:
            return False
        if t in _MEMBERS:
            return _MEMBERS[t] < _MEMBERS[cur]
        return "item" in _MEMBERS[cur]

    def _unary_members(self, pred: str) -> Optional[Set[str]]:
        """静态一元谓词成立的对象；会变的谓词返回 None。"""
        if pred in self._members:
            return self._members[pred]
        src = self.facts.get(pred)
        types = self.preds.get(pred) or []
        out: Optional[Set[str]] = None
        if src and len(types) == 1:
            if src[0] == "static":
                test = _static_test(src[1])
                out = {o.id for o in self._of_type(types[0]) if test(o.name, o.props)}
            elif src[0] == "tools":
                out = set(src[1])
            elif src[0] == "pool":
                out = {o.id for o in self.objs.values() if o.pool == src[1]}
            elif src[0] == "me":
                out = {self.by_name[self.character]}
        self._members[pred] = out
        return out

    def _drop_impossible(self) -> None:
        """要某种关系成立、可开局一条都没有、也没有动作加得出来（没有箱子的世界里的 take_out）：动作删掉。"""
        added = {e.sym for sch in self.schemas for e in sch.eff if not e.text.startswith("(not ")}
        kept: List[Schema] = []
        for sch in self.schemas:
            dead = next((l.sym for l in sch.pre if not l.neg and not l.numeric and l.sym not in added
                         and (self.facts.get(l.sym) or ("",))[0] == "rel" and not self._facts(l.sym)), None)
            if dead:
                self.report.add(sch.name, "", f"pruned: nothing is ever {dead}")
            else:
                kept.append(sch)
        self.schemas = kept

    def _narrow(self) -> None:
        """静态一元条件 → 收窄参数类型（物品类别）/ 只剩一个对象就代入常量 / 删掉恒真条件。"""
        self._fitting: Dict[str, FrozenSet[str]] = {}
        kept: List[Schema] = []
        for s in self.schemas:
            n = self._narrow_schema(s)
            if n is None:
                self.report.add(s.name, "", "pruned: no object satisfies its static conditions")
            else:
                kept.append(n)
        self.schemas = kept
        goals = [g for g in (self._narrow_schema(g) for g in self.goals) if g is not None]
        if not goals:
            raise ValueError("Goal is impossible in this world")
        self.goals = goals

    def _ids_fitting(self, typ: str) -> FrozenSet[str]:
        """属于这个类型的对象。收窄时每个动作的每个参数都要问一遍：_narrow 期间对象表不变，按类型缓存。"""
        hit = self._fitting.get(typ)
        if hit is None:
            hit = self._fitting[typ] = frozenset(o.id for o in self.objs.values() if self._fits(o, typ))
        return hit

    def _narrow_schema(self, s: Schema) -> Optional[Schema]:
        types: Dict[str, str] = {}
        for var, typ in s.params:
            types.setdefault(var, typ)
        static_on: Dict[str, List[Tuple[Lit, Set[str]]]] = {}
        rest: List[Lit] = []
        for lit in s.pre:
            args = lit.args()
            members = None
            if not lit.neg and len(args) == 1 and args[0] in types:
                members = self._unary_members(lit.sym)
            if members is None:
                rest.append(lit)
            else:
                static_on.setdefault(args[0], []).append((lit, members))
        subst: Dict[str, str] = {}
        for var, lits in static_on.items():
            allowed = set(self._ids_fitting(types[var]))
            for _, members in lits:
                allowed &= members
            if not allowed:
                return None
            if len(allowed) == 1:
                subst[var] = next(iter(allowed))
                continue
            ptypes = {self.objs[i].ptype for i in allowed}
            if len(ptypes) == 1 and self._narrower(next(iter(ptypes)), types[var]):
                types[var] = ptypes.pop()
            fitting = self._ids_fitting(types[var])
            rest += [lit for lit, members in lits if not fitting <= members]

        def sub(text: str) -> str:
            for var, const in subst.items():
                text = re.sub(re.escape(var) + r"(?![\w-])", const, text)
            return text

        return replace(
            s,
            params=[(v, types[v]) for v in types if v not in subst],
            pre=[replace(l, text=sub(l.text)) for l in rest],
            eff=[replace(e, text=sub(e.text)) for e in s.eff],
            decode=[subst.get(t, t) for t in s.decode],
        )

    # ----- 对象剪枝 -----

    def _never_holds_for(self, pred: str, pos: int, members: List[Obj]) -> bool:
        """pred 在 pos 位置上从来不会是这些东西：开局没有，也没有动作加得出来。"""
        ids = {m.id for m in members}
        if any(len(f) > pos and f[pos] in ids for f in self._facts(pred)):
            return False
        return not any(e.sym == pred and not e.text.startswith("(not ")
                       for s in self.schemas for e in s.eff)

    def _pairs_rel(self, pred: str) -> bool:
        """图里的关系（不算位置、持有、相邻这些处处都有的）。"""
        src = self.facts.get(pred) or ("",)
        return src[0] == "rel" and src[1] not in ("LOCATED_AT", "HAS_ITEM", "ADJACENT_TO")

    def _selective(self, pred: str) -> bool:
        """「属于某几类」这种挑对象的静态条件（不算 portable ≠ false 这类宽泛条件）。"""
        src = self.facts.get(pred) or ("",)
        if src[0] in ("tools", "pool"):
            return True

        def picks(c: Dict[str, Any]) -> bool:
            if c.get("op") == "any":
                return all(picks(x) for x in c.get("of") or [])
            return c.get("op") == "prop_in" or (c.get("op") == "prop_eq" and c.get("prop") == "item_kind")

        return src[0] == "static" and picks(src[1])

    def _hops(self, start: Optional[str]) -> Dict[str, int]:
        adj: Dict[str, List[str]] = {}
        for a, b in self.snap.edges.get("ADJACENT_TO", ()):
            adj.setdefault(a, []).append(b)
        dist = {start: 0} if start else {}
        queue = [start] if start else []
        while queue:
            cur = queue.pop(0)
            for nxt in adj.get(cur, []):
                if nxt not in dist:
                    dist[nxt] = dist[cur] + 1
                    queue.append(nxt)
        return dist

    def _prune_objects(self) -> None:
        """只留可能用得上的对象：被动作 / 目标点名的、类别被用到的、在范围内的。"""
        cfg = self.cfg
        schemas = self.all_schemas()
        consts: Set[str] = {self.by_name[self.character]}
        consts |= {self.by_name[n] for n in cfg.keep_items if n in self.by_name}
        for s in schemas:
            for text in [l.text for l in s.pre] + [e.text for e in s.eff] + list(s.decode):
                consts |= {tok for tok in re.findall(r"[A-Za-z][\w-]*", text) if tok in self.objs}
        kinds: Set[str] = set()
        for s in schemas:
            kinds |= {t for _, t in s.params if t not in _MEMBERS}
            for l in s.pre:
                args = l.args()
                if not l.neg and len(args) == 1 and args[0].startswith("?") and self._selective(l.sym):
                    kinds |= {self.objs[i].ptype for i in self._unary_members(l.sym) or () if i in self.objs}
                elif not l.neg and len(args) == 2 and self._pairs_rel(l.sym):
                    # 东西之间的关系（箱子 CONTAINS 罐头）：参数只写泛泛的 item 时，关系里出现的东西都留着
                    for pair in self._facts(l.sym):
                        kinds |= {self.objs[i].ptype for a, i in zip(args, pair) if a.startswith("?") and i in self.objs}

        snap = self.snap
        dist = self._hops(snap.location.get(self.character))
        far = 10 ** 6

        def item_dist(o: Obj) -> int:
            holder = snap.holder.get(o.name)
            if holder == self.character:
                return -1
            loc = snap.location.get(o.name) or snap.location.get(holder or "")
            return dist.get(loc, far)

        limit = far if cfg.max_hops is None else cfg.max_hops
        # 没有哪个动作 / 目标能把别人当参数（交给谁、跟谁买……都剪掉了）：别人跟这次规划无关。
        # 不去掉的话，她们在哪（located-at）还写进问题，每个人站的地方都成了上层停得着的地方（hierarchy._stops），
        # 认识的人一多，两地代价表按停得着的地方两两展开，问题大小随人数平方涨
        takes_people = any(t in ("person", "thing", "object") for s in schemas for _, t in s.params)
        drop: Dict[str, str] = {}
        for o in self.objs.values():
            if o.id in consts:
                continue
            if o.type == "location":
                if dist.get(o.name, far) > limit:
                    drop[o.id] = "range"
            elif o.type == "person":
                if not takes_people:
                    drop[o.id] = "kind"
                elif dist.get(snap.location.get(o.name), far) > limit:
                    drop[o.id] = "range"
            elif o.ptype not in kinds:
                drop[o.id] = "kind"
            elif not o.pool and item_dist(o) > limit:
                drop[o.id] = "range"
        if cfg.max_per_kind is not None:
            groups: Dict[str, List[Obj]] = {}
            for o in self.objs.values():
                if o.type == "item" and not o.pool and o.id not in consts and o.id not in drop:
                    groups.setdefault(o.ptype, []).append(o)
            for items in groups.values():
                items.sort(key=lambda o: (item_dist(o), o.name))
                for o in items[max(cfg.max_per_kind, getattr(self, "_pool_floor", 0)):]:  # 目标要几个至少留几个
                    drop[o.id] = "cap"
        self._fact_cache.clear()  # 上面看关系时记下的事实里还有要去掉的东西
        before = len(self.objs)
        self._taken = None  # objs 下面要改（_add_obj 的 id 集重建）
        for oid in drop:
            obj = self.objs.pop(oid)
            if not obj.pool:
                self.by_name.pop(obj.name, None)
        if drop:
            counts = {r: sum(1 for v in drop.values() if v == r) for r in ("kind", "range", "cap")}
            self.report.add(
                "objects", "",
                f"kept {len(self.objs)} of {before}: dropped {counts['kind']} of unused kinds, "
                f"{counts['range']} beyond max_hops, {counts['cap']} over max_per_kind",
            )

    # ----- 输出 -----

    def all_schemas(self) -> List[Schema]:
        return self.schemas + self.goals

    def _used(self) -> Set[str]:
        used: Set[str] = set()
        for s in self.all_schemas():
            used |= {l.sym for l in s.pre} | {e.sym for e in s.eff}
            for e in s.eff:
                used |= e.reads
        return used

    def domain(self, name: str = "aitown3-compiled") -> str:
        used = self._used()
        numeric = any(f in used for f in self.fluents)
        reqs = ":typing :negative-preconditions :equality" + (" :numeric-fluents" if numeric else "")
        by_type: Dict[str, List[str]] = {}
        for o in self.objs.values():
            by_type.setdefault(o.ptype, []).append(o.id)
        consts = "\n    ".join(f"{' '.join(ids)} - {t}" for t, ids in sorted(by_type.items()))
        kinds = set(by_type) | {t for s in self.all_schemas() for _, t in s.params}
        kind_types = " ".join(sorted(t for t in kinds if t not in _MEMBERS and t != "num"))
        types = "thing location - object person item - thing" + (f" {kind_types} - item" if kind_types else "")
        if "num" in kinds:
            types += " num - object"
        preds = "\n    ".join(
            f"({p}" + "".join(f" ?a{i} - {t}" for i, t in enumerate(types)) + ")"
            for p, types in sorted(self.preds.items()) if p in used
        )
        funcs = "\n    ".join(f"({f} ?x - {t})" for f, (t, _) in sorted(self.fluents.items()) if f in used)
        out = [
            f"(define (domain {name})",
            f"  (:requirements {reqs})",
            f"  (:types {types})",
            f"  (:constants\n    {consts})",
            f"  (:predicates\n    {preds})",
        ]
        if funcs:
            out.append(f"  (:functions\n    {funcs})")
        for s in self.all_schemas():
            seen: Dict[str, str] = {}
            for var, typ in s.params:
                seen.setdefault(var, typ)
            params = " ".join(f"{v} - {t}" for v, t in seen.items())
            pre = " ".join(l.pddl() for l in s.pre)
            eff = " ".join(dict.fromkeys(e.text for e in s.eff))
            out.append(
                f"  (:action {s.name}\n    :parameters ({params})\n"
                f"    :precondition (and {pre})\n    :effect (and {eff}))"
            )
        return "\n".join(out) + ")\n"

    def _facts(self, pred: str) -> List[Tuple[str, ...]]:
        """谓词在初始状态里成立的参数组（对象 id）。"""
        if pred in self._fact_cache:
            return self._fact_cache[pred]
        src = self.facts.get(pred) or ("",)
        kind = src[0]
        typ = self.preds[pred][0] if self.preds.get(pred) else ""
        snap, ids = self.snap, self.by_name
        out: List[Tuple[str, ...]] = []
        if kind == "rel":
            rel = src[1]
            if rel == "LOCATED_AT":
                pairs = list(snap.location.items())
            elif rel == "HAS_ITEM":
                pairs = [(h, i) for i, h in snap.holder.items()]
            else:
                pairs = list(snap.edges.get(rel, ()))
            out = [(ids[a], ids[b]) for a, b in sorted(pairs) if a in ids and b in ids]
        elif kind == "held":
            out = [(ids[i],) for i, h in sorted(snap.holder.items()) if i in ids and h in ids]
        elif kind == "bool":
            out = [(o.id,) for o in self._of_type(typ) if o.props.get(src[1])]
        elif kind == "sym":
            out = [(o.id,) for o in self._of_type(typ) if str(o.props.get(src[1]) or "").lower() == str(src[2]).lower()]
        elif kind == "static":
            test = _static_test(src[1])
            out = [(o.id,) for o in self._of_type(typ) if test(o.name, o.props)]
        elif kind == "tools":
            out = [(i,) for i in sorted(src[1]) if i in self.objs]
        elif kind == "pool":
            out = [(o.id,) for o in self.objs.values() if o.pool == src[1]]
        elif kind == "unspawned":
            out = [(o.id,) for o in self.objs.values() if o.pool]
        elif kind == "accepts":
            out = [(t, i) for t, i in sorted(self.accepts) if t in self.objs and i in self.objs]
        elif kind == "me":
            out = [(ids[self.character],)]
        elif kind == "succ":  # 数量档位：n0 → n1 → …
            out = [(f"n{i}", f"n{i + 1}") for i in range(self._count_cap) if f"n{i + 1}" in self.objs]
        elif kind == "count":  # 按数量算的东西：某处现在有几个（没有的地方是 n0）
            _, cls, where = src
            out = self._count_facts(cls, where)
        elif kind == "level":  # 展开的计数器：这个属性现在正好等于几
            _, prop, value = src
            out = [(o.id,) for o in self._of_type(typ) if _int_value(o.props.get(prop)) == value]
        elif kind == "goal":
            out = []
        self._fact_cache[pred] = out
        return out

    def problem(self, domain_name: str = "aitown3-compiled") -> str:
        self._fact_cache.clear()
        used = self._used()
        init: List[str] = []
        for p in sorted(self.preds):
            if p in used:
                init += [f"({p} {' '.join(args)})" for args in self._facts(p)]
        for f, (typ, prop) in sorted(self.fluents.items()):
            if f not in used:
                continue
            if str(prop).startswith("#count:"):  # 按数量算的东西：开局某处有几个
                _, cls, where = str(prop).split(":", 2)
                for o in self._of_type(typ):
                    init.append(f"(= ({f} {o.id}) {self._count_start.get((cls, where, o.id), 0)})")
                continue
            for o in self._of_type(typ):
                try:
                    value = float(o.props.get(prop) or 0)
                except (TypeError, ValueError):
                    value = 0.0
                init.append(f"(= ({f} {o.id}) {_num(value)})")
        body = "\n    ".join(init)
        return (
            f"(define (problem {self.character.lower()}-goal)\n"
            f"  (:domain {domain_name})\n"
            f"  (:init\n    {body})\n"
            f"  (:goal (goal-reached)))\n"
        )

    def decode(self, plan: List[PlanStep]) -> List[PlanStep]:
        """规划结果 → 游戏动作；尚未出生的池对象写成 kind:<kind>，执行时绑定。"""
        by_name = {s.name.lower(): s for s in self.all_schemas()}
        by_id = {oid.lower(): o for oid, o in self.objs.items()}
        out: List[PlanStep] = []
        for name, args in plan:
            s = by_name.get(str(name).lower())
            if s is None or s.goal or not s.source:
                continue
            bind: Dict[str, str] = {}
            for (var, _), arg in zip(dict.fromkeys(s.params), args):
                bind.setdefault(var, str(arg))
            real: List[str] = []
            for t in s.decode:
                obj = by_id.get(bind.get(t, t).lower())
                if obj is None:
                    real.append(bind.get(t, t))
                elif obj.pool:
                    real.append(f"kind:{str(obj.props.get('archetype') or '').lower() or self._kind(obj) or obj.name}")
                else:
                    real.append(obj.name)
            out.append((s.source, real))
        return out


# ---------- 对外 API ----------

@dataclass
class Compiled:
    domain: str
    problem: str
    report: CompileReport
    compiler: Compiler

    def decode(self, plan: List[PlanStep]) -> List[PlanStep]:
        return self.compiler.decode(plan)

    def action_names(self) -> List[str]:
        return [s.name for s in self.compiler.schemas]


def _as_goal(goal: Any) -> List[Dict[str, Any]]:
    if isinstance(goal, dict):
        return [goal]
    return [dict(c) for c in goal or []]


def compile_pddl(
    snap: Snapshot,
    character: str,
    goal: Any,
    *,
    config: Optional[PlanningConfig] = None,
    content=None,
    extra_actions: Optional[List[Dict[str, Any]]] = None,
) -> Compiled:
    from content import get_content

    cfg = config or load_config()
    comp = Compiler(mark_theirs(snap, character, cfg.usable_from), character, cfg, content or get_content(),
                    extra_actions)
    comp.compile(_as_goal(goal))
    return Compiled(comp.domain(), comp.problem(), comp.report, comp)


def plan_compiled(
    world,
    character: str,
    goal: Any,
    *,
    overrides: Optional[Dict[str, Any]] = None,
    snapshot: Optional[Snapshot] = None,
) -> Dict[str, Any]:
    """读世界 → 编译 → 求解 → 还原为游戏动作。"""
    from solver import solve_pddl

    try:
        compiled = compile_pddl(
            snapshot or load_snapshot(world), character, goal, config=load_config(overrides)
        )
    except ValueError as e:
        return {"success": False, "error": str(e), "plan": [], "domain": "", "problem": "", "report": ""}
    result = solve_pddl(compiled.domain, compiled.problem, engines=["unified_planning"])
    led = None
    if result.get("success"):
        try:
            from ledger import trace

            led = trace(compiled.compiler, list(result.get("plan") or []), character)
        except Exception:  # noqa: BLE001  （算不出账不影响计划）
            led = None
    return {
        "ledger": led,
        "success": bool(result.get("success")),
        "error": result.get("error"),
        "engine": result.get("engine", ""),
        "plan": compiled.decode(result.get("plan") or []) if result.get("success") else [],
        "raw_plan": result.get("plan") or [],
        "domain": compiled.domain,
        "problem": compiled.problem,
        "report": compiled.report.text(),
    }
