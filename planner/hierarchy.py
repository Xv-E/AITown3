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
from ledger import Ledger, outflow, owned_at_start, trace
from ledger import value as ledger_value

PlanStep = Tuple[str, List[str]]

LEARN_COST = 100  # 用一个还没学会的动作
UNREACHABLE = 99  # 她知道的路走不到的地方
MAX_COST_ROWS = 4096  # 一个代价函数最多写几行取值；交出的东西组合太多就不按件区分（省掉这一项）


@dataclass
class Gap:
    kind: str  # learn / reach
    what: str  # learn：做出来的东西（stew）；reach：地点
    action: str = ""  # learn：哪个动作（只给程序用，不给 NPC 看）

    def text(self) -> str:
        if self.kind == "learn":
            return f"you don't know how to make {self.what}"
        if self.kind == "method":
            return f"the way you picked ({self.what}) can't get it all done"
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
    ledger: Optional[Ledger] = None  # 下层计划的得失（ledger.py；钱由调用方补）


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
    """排除用的名字：去掉编译器加的后缀（变体 --v2、计数器档位 --n3 / --n3_1、按数量算的 --k1），
    exclude_actions 认的是原名。"""
    return re.sub(r"(--v\d+)?(--n[\d_]+)?(--k\d+)?$", "", s.name)


def _abstract(compiled: Compiled, snap: Snapshot, character: str, hidden: Set[str],
              pay: Optional[Dict[str, Tuple[int, float]]] = None, coin_weight: float = 1.0,
              extra: Optional[Dict[str, float]] = None) -> Optional[_Abstract]:
    """pay：花钱的动作 -> (付钱的那件东西是第几个参数, 付价格的几倍)；代价里再加 价格 × 倍数 × coin_weight。
    extra：动作 -> 另加的代价（已折成步数），如固定价的点菜：她这一单净付的钱 × coin_weight + 她要转交的几步。"""
    comp = compiled.compiler
    me = comp.by_name.get(character)
    if me is None:
        return None
    pay = pay or {}
    extra = extra or {}

    def spatial(sym: str, args: List[str]) -> bool:
        return sym == "adjacent-to" or (sym == "located-at" and bool(args) and args[0] == me)

    if any(spatial(*_atom(l.text)) for g in comp.goals for l in g.pre):
        return None  # 目标本身就是"走到某处"：分层没意义，走原来的路

    hops = _hops(snap, snap.location.get(character))
    loc_name = {o.id: o.name for o in comp.objs.values() if o.type == "location"}
    dist = {oid: (hops[n] + 1 if n in hops else UNREACHABLE) for oid, n in loc_name.items()}

    def price(oid: str) -> float:
        o = comp.objs.get(oid)
        props = (o.props if o else {}) or {}
        try:
            return float(props.get("price") or props.get("value") or 0)
        except (TypeError, ValueError):
            return 0.0

    schemas: List[Schema] = []
    site: Dict[str, Tuple[int, str]] = {}
    source: Dict[str, str] = {}
    base: Dict[str, str] = {}
    spatial_only: Set[str] = set()
    funcs: List[str] = []  # 每个动作一个代价函数的声明
    values: List[str] = []  # 以及它在 problem 里的取值
    own = owned_at_start(comp, character)

    def kept(oid: str) -> float:
        """交出 / 用掉这件的代价：她自己本来的东西按价格；路上捡的、做出来的不算（ledger.py）。"""
        return price(oid) if oid in own else 0.0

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
        names = [v for v, _ in params]
        # 代价 = 走过去（跳数 + 1）+ 没学会的加价 + (付的钱 + 交出 / 用掉的自己的东西) × coin_weight；
        # 变量参数进代价函数，常量直接算
        pos, const = -1, ""
        args: List[Tuple[str, str, str]] = []  # (变量, 类型, 用途 site / pay)
        # 另加的代价按动作名找（临时加的交易 deal--buy--…：每一笔不一样），没有再按还原成的动作名
        fixed = float(LEARN_COST if s.source in hidden else 0) + float(extra.get(_exclude_name(s), extra.get(s.source, 0.0)))
        if where and where[0].startswith("?") and where[0] in names:
            pos = names.index(where[0])
            args.append((where[0], seen[where[0]], "site"))
        elif where and not where[0].startswith("?"):
            const = where[0]
            fixed += dist.get(const, UNREACHABLE)
        else:  # 在哪做都行（比如放下东西）
            fixed += 1
        if s.source in pay:
            idx, scale = pay[s.source]
            tok = s.decode[idx] if idx < len(s.decode) else ""
            if tok in names:
                args.append((tok, seen[tok], "pay"))
            elif tok in comp.objs:
                fixed += price(tok) * scale * coin_weight
        lose: List[Tuple[str, str, str]] = []
        for tok in outflow(eff, me):
            if tok in names:
                pool = [o.id for o in comp.objs.values() if comp._fits(o, seen[tok])]
                worth = {kept(oid) for oid in pool}
                if len(worth) > 1:
                    lose.append((tok, seen[tok], "lose"))
                else:  # 每一件都一样（多半都是 0：不是她的）：直接算进常量
                    fixed += (worth.pop() if worth else 0.0) * coin_weight
            elif tok in comp.objs:
                fixed += kept(tok) * coin_weight
        if lose:
            sizes = [sum(1 for o in comp.objs.values() if comp._fits(o, t)) for _, t, _ in args + lose]
            total = 1
            for n in sizes:
                total *= max(1, n)
            if total <= MAX_COST_ROWS:
                args += [a for a in lose if a[0] not in {v for v, _, _ in args}]
        if args:
            fn = f"cost-{len(funcs)}"
            funcs.append(f"({fn}" + "".join(f" ?x{i} - {t}" for i, (_, t, _) in enumerate(args)) + ") - number")
            pools = [[o.id for o in comp.objs.values() if comp._fits(o, t)] for _, t, _ in args]
            for combo in _product(pools):
                v = fixed
                for (_, _, use), oid in zip(args, combo):
                    if use == "site":
                        v += dist.get(oid, UNREACHABLE)
                    elif use == "pay":
                        v += price(oid) * pay[s.source][1] * coin_weight
                    else:
                        v += kept(oid) * coin_weight
                values.append(f"(= ({fn} {' '.join(combo)}) {_num(v)})")
            cost = f"({fn} {' '.join(v for v, _, _ in args)})"
        else:
            cost = _num(fixed)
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
    decl = " ".join(["(total-cost) - number"] + funcs)
    dom = dom.replace("  (:action", f"  (:functions {decl})\n  (:action", 1)
    lines = [ln for ln in prob.splitlines()
             if not re.match(rf"\s*\((adjacent-to |located-at {re.escape(me)} )", ln)]
    init = "\n    ".join(["(= (total-cost) 0)"] + values)
    prob = "\n".join(lines).replace("  (:init\n", f"  (:init\n    {init}\n", 1)
    prob = prob.replace("  (:goal (goal-reached)))", "  (:goal (goal-reached))\n  (:metric minimize (total-cost)))")
    return _Abstract(dom, prob, site, source, base, spatial_only, dist, loc_name)


def _method_gap(ab: "_Abstract", upper: List[PlanStep], progress: Optional[Tuple[int, int]] = None) -> Gap:
    """下层排不出来：上层挑的办法（只看了一步）不够把整件事做完，比如附近只有两根木头。
    不再自己换办法、也不退回平面规划：说出来，让她（大模型）想想，就像人发现不够了再想办法。
    计数类的目标再说这个办法能做到多少（"enough for 3 of 4"），她才知道还差多少。"""
    ways: List[str] = []
    for name, _ in upper:
        src = ab.source.get(name.lower())
        if src and src.replace("_", " ") not in ways:
            ways.append(src.replace("_", " "))
    what = " then ".join(ways) or "what you planned"
    if progress:
        done, total = progress
        what += f", enough for {done} of {total}" if done else f", not even 1 of {total}"
    return Gap("method", what)


def _progress(snap: Snapshot, character: str, goal: Any, cfg: Any, content=None) -> Optional[Tuple[int, int]]:
    """计数类目标（工地缺 4 根）：同样的办法、同样的排除，最多能做到几个。二分查找，只在下层失败时才算；
    缺得最多 max_levels 个，最多再求四五次。不是计数类、或者有好几个计数条件，就 None。"""
    from solver import solve_pddl

    conds = [dict(c) for c in ([goal] if isinstance(goal, dict) else list(goal or []))]
    found: List[Tuple[int, float, float]] = []
    for i, c in enumerate(conds):
        if c.get("op") not in ("prop_lte", "prop_gte"):
            continue
        who = character if c.get("entity") in ("@self", "@actor") else str(c.get("entity") or "")
        props = (snap.objects.get(who) or ("", {}))[1] or {}
        try:
            cur, want = float(props.get(c.get("prop")) or 0), float(c.get("value"))
        except (TypeError, ValueError):
            continue
        if abs(cur - want) >= 1:
            found.append((i, cur, want))
    if len(found) != 1:
        return None
    i, cur, want = found[0]
    total = int(abs(cur - want))
    step = -1 if conds[i]["op"] == "prop_lte" else 1

    def can(k: int) -> bool:
        trial = [dict(c) for c in conds]
        trial[i]["value"] = cur + step * k
        try:
            c = compile_pddl(snap, character, trial, config=cfg, content=content)
        except ValueError:
            return False
        return bool(solve_pddl(c.domain, c.problem, engines=["unified_planning"]).get("success"))

    lo, hi = 0, total - 1  # 全部做到已经知道不行
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if can(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo, total


def _product(pools: List[List[str]]) -> List[Tuple[str, ...]]:
    out: List[Tuple[str, ...]] = [()]
    for pool in pools:
        out = [c + (x,) for c in out for x in pool]
    return out


def _num(v: float) -> str:
    """PDDL 代价写成整数（Fast Downward 只收整数代价），四舍五入、至少 0。"""
    return str(max(0, int(round(v))))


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

def one_step(goal: Any, snap: Snapshot, character: str) -> List[Dict[str, Any]]:
    """上层只往目标迈一步：计数类的条件（工地还缺 6 根，目标缺 ≤ 0）放宽成"缺 ≤ 5"。
    上层只挑办法（怎么弄到一根、交到哪），第二根到第六根办法一样；全部交给下层一次排（能一趟拿完）。
    一模一样的东西一多，上层排全部要试很多种组合：交 6 根木头的上层 2.0 秒 → 0.26 秒，挑出的办法一样。"""
    out: List[Dict[str, Any]] = []
    for c in ([goal] if isinstance(goal, dict) else list(goal or [])):
        c = dict(c)
        op = c.get("op")
        if op in ("prop_lte", "prop_gte"):
            who = character if c.get("entity") in ("@self", "@actor") else str(c.get("entity") or "")
            props = (snap.objects.get(who) or ("", {}))[1] or {}
            try:
                cur, want = float(props.get(c.get("prop")) or 0), float(c.get("value"))
            except (TypeError, ValueError):
                out.append(c)
                continue
            if op == "prop_lte" and cur > want + 1:
                c["value"] = cur - 1
            elif op == "prop_gte" and cur < want - 1:
                c["value"] = cur + 1
        out.append(c)
    return out


def _upper(snap: Snapshot, character: str, goal: Any, hidden: Set[str],
           overrides: Optional[Dict[str, Any]], content=None,
           pay: Optional[Dict[str, Tuple[int, float]]] = None, coin_weight: float = 1.0,
           extra: Optional[Dict[str, float]] = None
           ) -> Tuple[Optional[Compiled], Optional[_Abstract], Dict[str, Any], str]:
    """编译（没学会的动作也编进来）→ 抽象 → 求最省的上层计划。"""
    from solver import solve_cheapest

    cfg = load_config(overrides)
    cfg.exclude_actions = {p for p in cfg.exclude_actions if p not in hidden}
    cfg.count_as = "levels"  # 上层要经典规划（Fast Downward 按代价求最省）：数量用档位，计数器展开
    try:
        compiled = compile_pddl(snap, character, one_step(goal, snap, character), config=cfg, content=content)
    except ValueError as e:
        return None, None, {}, str(e)
    ab = _abstract(compiled, snap, character, hidden, pay, coin_weight, extra)
    if ab is None:
        return compiled, None, {}, ""
    return compiled, ab, solve_cheapest(ab.domain, ab.problem), ""


def diagnose(snap: Snapshot, character: str, goal: Any, *, hidden: Iterable[str] = (),
             overrides: Optional[Dict[str, Any]] = None, content=None,
             pay: Optional[Dict[str, Tuple[int, float]]] = None, coin_weight: float = 1.0,
             extra: Optional[Dict[str, float]] = None) -> List[Gap]:
    """规划失败时：缺的是哪一环（没学会的动作 / 去不了的地方）。只跑上层；找不出来返回 []。"""
    hidden = set(hidden)
    compiled, ab, res, _ = _upper(snap, character, goal, hidden, overrides, content, pay, coin_weight, extra)
    if compiled is None or ab is None or not res.get("success"):
        return []
    return _gaps(compiled, ab, list(res.get("plan") or []), hidden)


def plan_two_level(snap: Snapshot, character: str, goal: Any, *, hidden: Iterable[str] = (),
                   overrides: Optional[Dict[str, Any]] = None, content=None,
                   pay: Optional[Dict[str, Tuple[int, float]]] = None, coin_weight: float = 1.0,
                   extra: Optional[Dict[str, float]] = None
                   ) -> Optional[TwoLevelResult]:
    """两层规划。None = 这个问题不适合分层（目标是走到某处、带数值……），调用方走原来的路。
    pay / coin_weight：花钱的动作代价里加上 价格 × 倍数 × coin_weight（钱本身由调用方单独算，见 agent/money.py）。"""
    from solver import solve_pddl

    hidden = set(hidden)
    t0 = time.perf_counter()
    compiled, ab, res, err = _upper(snap, character, goal, hidden, overrides, content, pay, coin_weight, extra)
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
    # 下层不看代价：她自己值钱的东西、上层没挑中的，先不给下层用（不然它照样就近交出口袋里那碗）；
    # 这样排不出来（计数类的目标上层只排了一步……）再照原样求一次
    comp = compiled.compiler
    picked = {str(a).lower() for _, args in out.upper for a in args}
    spare = sorted(comp.objs[oid].name for oid in owned_at_start(comp, character)
                   if oid.lower() not in picked and ledger_value(comp.objs[oid].props) > 0)
    low, r = None, {}
    for extra in ([spare, []] if spare else [[]]):
        cfg = load_config(overrides)
        cfg.exclude_actions = set(low_cfg.exclude_actions)
        cfg.exclude_items = cfg.exclude_items | set(extra)
        try:
            low = compile_pddl(snap, character, goal, config=cfg, content=content)
        except ValueError as e:
            low, r = None, {"error": str(e), "compile": True}
            continue
        r = solve_pddl(low.domain, low.problem, engines=["unified_planning"])
        if r.get("success"):
            break
    if low is None:
        out.error = f"lower: {r.get('error')}"
        out.gaps = [_method_gap(ab, out.upper, _progress(snap, character, goal, low_cfg, content))]
        out.timings["lower"] = (time.perf_counter() - t1) * 1000
        return out
    out.lower_domain, out.lower_problem = low.domain, low.problem
    if not r.get("success"):
        out.error = f"lower: {r.get('error') or 'no plan'}"
        out.gaps = [_method_gap(ab, out.upper, _progress(snap, character, goal, low_cfg, content))]
        out.timings["lower"] = (time.perf_counter() - t1) * 1000
        return out
    out.timings["lower"] = (time.perf_counter() - t1) * 1000
    out.success, out.plan = True, low.decode(r.get("plan") or [])
    try:
        out.ledger = trace(low.compiler, list(r.get("plan") or []), character)
    except Exception:  # noqa: BLE001  （算不出账不影响计划）
        out.ledger = None
    return out
