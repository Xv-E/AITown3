"""两层规划：上层只管"用什么办法、按什么顺序"，下层排具体怎么走、怎么做。

    plan_two_level(snap, "Ada", goal, hidden={"craft_kale_stew", ...}) -> TwoLevelResult
    diagnose(snap, "Ada", goal, hidden=...) -> [Gap(...)]

上层 domain 不另写：拿编译器（compiler.py）已经编好的 schema，去掉"她自己在哪"——
  - 删掉 (located-at <她> ?l)、adjacent-to 这两类条件和效果；只剩这些的动作（move、开门……）整个留给下层；
  - 别的东西在哪（甘蓝在 Yard、灶台在 Cottage、Keeper 在 Yard）保留，用来算代价；
  - 每个动作加代价：她现在的位置走到要做的地方的跳数 + 1（problem 里的 (dist ?l)）。
  - 规划器按代价求最省的计划（fast-downward-opt），几种办法（做 / 买 / 捡……）自然在这里比。

借口（只在目标链条上生成，规划器别无办法时才会用，用到哪个就缺哪个）：
  - 没学会的动作：编译时不排除、照样编进来，编译器自己的相关性剪枝（_prune）会把跟目标无关的剪掉，
    剩下的就是链条上的；上层代价 + LEARN_COST。用到了 = "你不会做 X"（只说做出什么，不说配方）。
  - 到不了的地方：她的地图上走不到的地点 dist = UNREACHABLE。用到了 = "你去不了 L"。

下层：上层没用到的办法（别的配方、买卖……）用 exclude_actions 排除，按完整 domain 再求一次；
只剩空间的动作（move 等）永远保留。上层有数值（:numeric-fluents）的问题这一版不处理，返回 None 让调用方走原来的路。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from compiler import Compiled, Eff, Lit, Schema, Snapshot, compile_pddl, load_config

PlanStep = Tuple[str, List[str]]

LEARN_COST = 100  # 用一个还没学会的动作
UNREACHABLE = 99  # 她知道的路走不到的地方


@dataclass
class Gap:
    kind: str  # learn / reach
    what: str  # learn：做出来的东西（stew）；reach：地点
    action: str = ""  # learn：哪个动作（只给程序用，不给 NPC 看）

    def text(self) -> str:
        if self.kind == "learn":
            return f"you don't know how to make {self.what}"
        return f"you can't get to {self.what}"


@dataclass
class TwoLevelResult:
    success: bool
    plan: List[PlanStep] = field(default_factory=list)  # 下层：游戏动作
    upper: List[PlanStep] = field(default_factory=list)  # 上层：抽象动作（schema 名 + 对象 id）
    gaps: List[Gap] = field(default_factory=list)
    error: str = ""
    excluded: List[str] = field(default_factory=list)  # 下层排除掉的办法
    timings: Dict[str, float] = field(default_factory=dict)  # 毫秒
    upper_domain: str = ""
    upper_problem: str = ""
    lower_domain: str = ""
    lower_problem: str = ""


# ---------- 抽象 ----------

def _atom(text: str) -> Tuple[str, List[str]]:
    t = text.strip()
    if t.startswith("(not "):
        t = t[5:-1].strip()
    parts = t.strip("()").split()
    return (parts[0], parts[1:]) if parts else ("", [])


def _hops(snap: Snapshot, start: Optional[str]) -> Dict[str, int]:
    adj: Dict[str, Set[str]] = {}
    for a, b in snap.edges.get("ADJACENT_TO", ()):
        adj.setdefault(a, set()).add(b)
    if not start:
        return {}
    dist, todo = {start: 0}, [start]
    while todo:
        cur = todo.pop(0)
        for n in sorted(adj.get(cur, ())):
            if n not in dist:
                dist[n] = dist[cur] + 1
                todo.append(n)
    return dist


@dataclass
class _Abstract:
    domain: str
    problem: str
    site: Dict[str, Tuple[int, str]]  # 上层 schema 名（小写）-> (地点参数的位置 / -1, 地点常量 id 或 "")
    source: Dict[str, str]  # 上层 schema 名（小写）-> 内容动作名
    base: Dict[str, str]  # 上层 schema 名（小写）-> 排除用的名字
    spatial_only: Set[str]  # 只剩空间的动作（排除用的名字）
    dist: Dict[str, int]  # 地点 id -> 代价
    loc_name: Dict[str, str]  # 地点 id -> 地点名


def _exclude_name(s: Schema) -> str:
    return re.sub(r"--v\d+$", "", s.name)


def _abstract(compiled: Compiled, snap: Snapshot, character: str, hidden: Set[str]) -> Optional[_Abstract]:
    comp = compiled.compiler
    me = comp.by_name.get(character)
    if me is None:
        return None

    def spatial(sym: str, args: List[str]) -> bool:
        return sym == "adjacent-to" or (sym == "located-at" and bool(args) and args[0] == me)

    if any(spatial(*_atom(l.text)) for g in comp.goals for l in g.pre):
        return None  # 目标本身就是"走到某处"：分层没意义，走原来的路

    hops = _hops(snap, snap.location.get(character))
    loc_name = {o.id: o.name for o in comp.objs.values() if o.type == "location"}
    dist = {oid: (hops[n] + 1 if n in hops else UNREACHABLE) for oid, n in loc_name.items()}

    schemas: List[Schema] = []
    site: Dict[str, Tuple[int, str]] = {}
    source: Dict[str, str] = {}
    base: Dict[str, str] = {}
    spatial_only: Set[str] = set()
    for s in comp.schemas:
        pre = [l for l in s.pre if not spatial(*_atom(l.text))]
        eff = [e for e in s.eff if not spatial(*_atom(e.text))]
        if not eff:
            spatial_only.add(_exclude_name(s))
            continue
        where = [_atom(l.text)[1][1] for l in s.pre if spatial(*_atom(l.text)) and _atom(l.text)[0] == "located-at"]
        used = " ".join([l.text for l in pre] + [e.text for e in eff])

        def mentioned(var: str) -> bool:
            return re.search(re.escape(var) + r"(?![\w-])", used) is not None

        seen: Dict[str, str] = {}
        for v, t in s.params:
            seen.setdefault(v, t)
        params = [(v, t) for v, t in seen.items() if t != "location" or mentioned(v)]
        fn = "ldist" if s.source in hidden else "dist"
        pos, const = -1, ""
        if where and where[0].startswith("?") and mentioned(where[0]):
            cost = f"({fn} {where[0]})"
            pos = [v for v, _ in params].index(where[0])
        elif where and not where[0].startswith("?"):
            const = where[0]
            cost = str(dist.get(const, UNREACHABLE) + (LEARN_COST if s.source in hidden else 0))
        else:  # 在哪做都行（比如放下东西）
            cost = str(1 + (LEARN_COST if s.source in hidden else 0))
        eff = eff + [Eff(f"(increase (total-cost) {cost})", "total-cost")]
        key = s.name.lower()
        site[key], source[key], base[key] = (pos, const), s.source, _exclude_name(s)
        schemas.append(replace(s, params=params, pre=pre, eff=eff))

    old = comp.schemas, comp.goals
    comp.schemas = schemas
    comp.goals = [replace(g, pre=[l for l in g.pre if not spatial(*_atom(l.text))]) for g in old[1]]
    try:
        dom = comp.domain("upper")
        prob = comp.problem("upper")
    finally:
        comp.schemas, comp.goals = old
    if ":numeric-fluents" in dom:
        return None  # 数值（金币、库存……）还没换成档位：这一版不分层
    dom = dom.replace("(:requirements ", "(:requirements :action-costs ", 1)
    dom = dom.replace("  (:action", "  (:functions (total-cost) - number (dist ?l - location) - number "
                                    "(ldist ?l - location) - number)\n  (:action", 1)
    lines = [ln for ln in prob.splitlines()
             if not re.match(rf"\s*\((adjacent-to |located-at {re.escape(me)} )", ln)]
    init = " ".join(f"(= (dist {l}) {d}) (= (ldist {l}) {d + LEARN_COST})" for l, d in sorted(dist.items()))
    prob = "\n".join(lines).replace("  (:init\n", f"  (:init\n    (= (total-cost) 0) {init}\n", 1)
    prob = prob.replace("  (:goal (goal-reached)))", "  (:goal (goal-reached))\n  (:metric minimize (total-cost)))")
    return _Abstract(dom, prob, site, source, base, spatial_only, dist, loc_name)


def _made_by(compiled: Compiled, action: str) -> str:
    """一个动作做出什么（报告"你不会做 X"用）：配方的 output，没有就用动作名。"""
    spec = (compiled.compiler.content.actions or {}).get(action) or {}
    out = (spec.get("rpg") or {}).get("output") or {}
    what = out.get("archetype") or out.get("item_kind") or (spec.get("rpg") or {}).get("label")
    return str(what or re.sub(r"^craft_", "", action)).replace("_", " ")


def _gaps(compiled: Compiled, ab: _Abstract, upper: List[PlanStep], hidden: Set[str]) -> List[Gap]:
    out: List[Gap] = []
    for name, args in upper:
        key = name.lower()
        if key not in ab.source:
            continue
        src = ab.source[key]
        if src in hidden:
            gap = Gap("learn", _made_by(compiled, src), src)
            if all(g.action != gap.action for g in out):
                out.append(gap)
        pos, const = ab.site[key]
        loc = const or (args[pos] if 0 <= pos < len(args) else "")
        loc = next((l for l in ab.dist if l.lower() == str(loc).lower()), loc)
        if loc and ab.dist.get(loc, 0) >= UNREACHABLE:
            where = ab.loc_name.get(loc, loc)
            if all(not (g.kind == "reach" and g.what == where) for g in out):
                out.append(Gap("reach", where))
    return out


# ---------- 入口 ----------

def _upper(snap: Snapshot, character: str, goal: Any, hidden: Set[str],
           overrides: Optional[Dict[str, Any]], content=None
           ) -> Tuple[Optional[Compiled], Optional[_Abstract], Dict[str, Any], str]:
    """编译（没学会的动作也编进来）→ 抽象 → 求最省的上层计划。"""
    from solver import solve_cheapest

    cfg = load_config(overrides)
    cfg.exclude_actions = {p for p in cfg.exclude_actions if p not in hidden}
    try:
        compiled = compile_pddl(snap, character, goal, config=cfg, content=content)
    except ValueError as e:
        return None, None, {}, str(e)
    ab = _abstract(compiled, snap, character, hidden)
    if ab is None:
        return compiled, None, {}, ""
    return compiled, ab, solve_cheapest(ab.domain, ab.problem), ""


def diagnose(snap: Snapshot, character: str, goal: Any, *, hidden: Iterable[str] = (),
             overrides: Optional[Dict[str, Any]] = None, content=None) -> List[Gap]:
    """规划失败时：缺的是哪一环（没学会的动作 / 去不了的地方）。只跑上层；找不出来返回 []。"""
    hidden = set(hidden)
    compiled, ab, res, _ = _upper(snap, character, goal, hidden, overrides, content)
    if compiled is None or ab is None or not res.get("success"):
        return []
    return _gaps(compiled, ab, list(res.get("plan") or []), hidden)


def plan_two_level(snap: Snapshot, character: str, goal: Any, *, hidden: Iterable[str] = (),
                   overrides: Optional[Dict[str, Any]] = None, content=None) -> Optional[TwoLevelResult]:
    """两层规划。None = 这个问题不适合分层（目标是走到某处、带数值……），调用方走原来的路。"""
    from solver import solve_pddl

    hidden = set(hidden)
    t0 = time.perf_counter()
    compiled, ab, res, err = _upper(snap, character, goal, hidden, overrides, content)
    t1 = time.perf_counter()
    if compiled is None:
        return TwoLevelResult(False, error=err, timings={"upper": (t1 - t0) * 1000})
    if ab is None:
        return None
    out = TwoLevelResult(False, upper_domain=ab.domain, upper_problem=ab.problem,
                         timings={"upper": (t1 - t0) * 1000})
    if not res.get("success"):
        out.error = f"upper: {res.get('error') or 'no plan'}"
        return out
    out.upper = list(res.get("plan") or [])
    out.gaps = _gaps(compiled, ab, out.upper, hidden)
    if out.gaps:
        out.error = "; ".join(g.text() for g in out.gaps)
        return out

    # 下层：上层没用到的办法都排除（只剩空间的动作永远保留），按完整 domain 求一次
    used = {ab.base[n.lower()] for n, _ in out.upper if n.lower() in ab.base}
    unused = sorted({b for b in ab.base.values() if b not in used} - ab.spatial_only)
    out.excluded = unused
    low_cfg = load_config(overrides)
    low_cfg.exclude_actions = low_cfg.exclude_actions | hidden | set(unused)
    try:
        low = compile_pddl(snap, character, goal, config=low_cfg, content=content)
    except ValueError as e:
        out.error = f"lower: {e}"
        out.timings["lower"] = (time.perf_counter() - t1) * 1000
        return out
    out.lower_domain, out.lower_problem = low.domain, low.problem
    r = solve_pddl(low.domain, low.problem, engines=["unified_planning"])
    out.timings["lower"] = (time.perf_counter() - t1) * 1000
    if not r.get("success"):
        out.error = f"lower: {r.get('error') or 'no plan'}"
        return out
    out.success, out.plan = True, low.decode(r.get("plan") or [])
    return out
