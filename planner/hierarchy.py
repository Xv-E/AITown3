"""两层规划：上层只管"用什么办法、按什么顺序"，下层排具体怎么走、怎么做。

    plan_two_level(snap, "Ada", goal, hidden={"craft_kale_stew", ...}) -> TwoLevelResult
    diagnose(snap, "Ada", goal, hidden=...) -> [Gap(...)]

上层 domain 不另写：拿编译器（compiler.py）已经编好的 schema，上层不排走路——
  - 走路的动作（move、开门……：只剩 adjacent-to / 她自己的 located-at 的）整个留给下层，执行时再接上；
  - adjacent-to 条件和效果删掉（不按相邻一步一步走）；别的东西在哪（甘蓝在 Yard、灶台在 Cottage）保留；
  - 两地之间的代价是一张表（travel_table：每两个地点之间的跳数，锁着的门后面另加 DOOR_COST，
    走不到 UNREACHABLE）；只在她停得着的地方（她在的、有东西的、点名的：_stops）之间用。
  - TRAVEL=jump（默认）：一个 travel-jump 动作，停得着的两处之间直接过去一步，代价查表；别的动作只要她在那里、代价 1。
    TRAVEL=from：没有改变她位置的单独动作，每个动作带上"上一步在哪"，代价 = 表里 (从哪来 → 这里) + 1（慢，见 TRAVEL）。
    两种都是：别处的东西 = 那里的动作代价 + 两地的代价，连着几步在不同地方按实际顺路算。
  - 规划器按代价求最省的计划（fast-downward-opt），几种办法（做 / 买 / 捡……）自然在这里比。

借口（只在目标链条上生成，规划器别无办法时才会用，用到哪个就缺哪个）：
  - 没学会的动作：编译时不排除、照样编进来，编译器自己的相关性剪枝（_prune）会把跟目标无关的剪掉，
    剩下的就是链条上的；上层代价 + LEARN_COST。用到了 = "你不会做 X"（只说做出什么，不说配方）。
  - 到不了的地方：她的地图上走不到的地点 dist = UNREACHABLE。用到了 = "你去不了 L"。
  - 锁着的门后面（她知道锁着）：上层当作走得到，代价多加 DOOR_COST；拿钥匙、开锁由下层单独补一段
    （跟别的卡住的步骤一样，_enable），开不了才是"你去不了 L"。开路的动作（开锁）跟走路一样不排除。

下层：上层解的是整个目标时（不是计数类只迈一步），上层计划就是答案，只差走路：在完整 schema 上
照着模拟、每一步前广度优先补上走路（_refine），不再求解（省掉几百毫秒）；AITOWN3_REFINE=0 关掉。
计数类：上层没用到的办法排除，整个目标也不排走路求一次（交常驻 ENHSP），再按地图补走路（_lower_no_walk）。
都补不出来，上层没用到的办法（别的配方、买卖……）用 exclude_actions 排除，按完整 domain 再求一次；
只剩空间的动作（move 等）永远保留。上层有数值（:numeric-fluents）的问题这一版不处理，返回 None 让调用方走原来的路。
"""

from __future__ import annotations

import copy
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from compiler import Compiled, Eff, Lit, Schema, Snapshot, compile_pddl, load_config
from ledger import Ledger, outflow, owned_at_start, trace
from ledger import value as ledger_value

PlanStep = Tuple[str, List[str]]

# 上层先不带这些动作求（放下东西：不排走路时放下再捡回来从来不省，只在有东西要摆在某处时才用得着）；
# 求不出来再带上求一次。不带 drop，每件东西只在它原来在的地方捡得起：上层的动作少一半多，翻译快一倍（计划一样）。
UPPER_TRY_WITHOUT = {a for a in os.environ.get("AITOWN3_UPPER_TRY_WITHOUT", "drop").split(",") if a.strip()}
LEARN_COST = 100  # 用一个还没学会的动作
# 上层（和不排走路的下层）怎么算两地的代价：
#   jump：一个"直接过去"的动作 travel-jump（任意两处停得着的地方之间一步，代价查表），别的动作只要她在那里；
#   from：每个动作带上"上一步在哪"，代价 = 表里 (从哪来 → 这里) + 1，没有任何改变她位置的单独动作。
# 默认 jump：量过（26 个地点的镇子，真实内容），from 让每个动作都按"每两处停得着的地方"展开一遍（13 处 → 每个动作 169 种），
# 上层比原来慢 3–5 倍；jump 只展开那一个动作，跟原来一样快、小地图上还快一些。计划一样。
TRAVEL = os.environ.get("AITOWN3_TRAVEL", "jump")
JUMP = "travel-jump"
UNREACHABLE = 99  # 她知道的路走不到的地方
DOOR_COST = 5  # 要穿过她知道锁着的门才到得了：另加的代价（去拿钥匙、开锁，大概几步）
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
    refined: bool = False  # 下层是照上层计划补走路得来的（没有再求解）
    # 先去看看（视野外的一步，_look_first）：plan 只排到走到 lookahead 这个地方为止，
    # later 是上层计划剩下的（到了那里按亲眼看到的再规划）
    lookahead: str = ""
    later: List[PlanStep] = field(default_factory=list)
    outline: List[str] = field(default_factory=list)  # later 说成人话（大致思路，给她看的）："pick_up Rod at Alley3"


# ---------- 抽象 ----------

def _atom(text: str) -> Tuple[str, List[str]]:
    t = text.strip()
    if t.startswith("(not "):
        t = t[5:-1].strip()
    parts = t.strip("()").split()
    return (parts[0], parts[1:]) if parts else ("", [])


def _adjacency(snap: Snapshot, rels: Tuple[str, ...] = ("ADJACENT_TO",)) -> Dict[str, Set[str]]:
    adj: Dict[str, Set[str]] = {}
    for rel in rels:
        for a, b in snap.edges.get(rel, ()):
            adj.setdefault(a, set()).add(b)
    return adj


def _bfs(adj: Dict[str, Set[str]], start: Optional[str]) -> Dict[str, int]:
    if not start:
        return {}
    dist, todo = {start: 0}, deque([start])
    while todo:
        cur = todo.popleft()
        d = dist[cur] + 1
        for n in adj.get(cur, ()):
            if n not in dist:
                dist[n] = d
                todo.append(n)
    return dist


def _hops(snap: Snapshot, start: Optional[str], rels: Tuple[str, ...] = ("ADJACENT_TO",)) -> Dict[str, int]:
    return _bfs(_adjacency(snap, rels), start)


def travel_table(snap: Snapshot, places: Iterable[str], sources: Optional[Iterable[str]] = None,
                 ) -> Tuple[Dict[Tuple[str, str], int], Set[Tuple[str, str]]]:
    """两地之间的代价表：(从, 到) -> 步数（地点名）。同一个地方 0；走得到的按跳数；
    只有穿过锁着的门才到得了的，跳数 + DOOR_COST（那一对另记进第二个返回值）；走不到 UNREACHABLE。
    sources：只从这几处出发算（默认 places 每一处）。大地图上只要从停得着的地方算：
    每一处一次广度优先，是 停得着的地方数 ×（地点 + 边），不是 地点数²。"""
    places = list(dict.fromkeys(places))
    sources = places if sources is None else list(dict.fromkeys(sources))
    adj_open = _adjacency(snap)
    adj_thru = _adjacency(snap, ("ADJACENT_TO", "LOCKED_ADJACENT_TO"))
    table: Dict[Tuple[str, str], int] = {}
    locked: Set[Tuple[str, str]] = set()
    for a in sources:
        open_ = _bfs(adj_open, a)
        thru = _bfs(adj_thru, a)
        for b in places:
            if b in open_:
                table[(a, b)] = open_[b]
            elif b in thru:
                table[(a, b)] = thru[b] + DOOR_COST
                locked.add((a, b))
            else:
                table[(a, b)] = UNREACHABLE
            if a != b and snap.doubt.get(b) and table[(a, b)] < UNREACHABLE:
                table[(a, b)] += snap.doubt[b]
    return table, locked


def _stops(comp: Any, me: str, here_id: str) -> Set[str]:
    """上层她会停的地方（地点 id）：她现在在的地方、有东西的地方（谁 / 什么在那里，按数量算的东西数量不是 0），
    动作和目标里点名的地方。不排走路的上层用不着停在空地方（在哪放下东西也只放在这几处），
    所以"从哪来、到哪去"只在这几处之间取：两地的代价还是按整张地图算，但动作不用对每两个空地方都展开一遍。"""
    locs = {oid for oid, o in comp.objs.items() if o.type == "location"}
    prob = comp.problem()
    m = re.search(r"\(:init(.*?)\)\s*\(:goal", prob, re.S)
    lines = [ln.strip() for ln in (m.group(1) if m else "").splitlines() if ln.strip()]
    succ = [tuple(ln.strip("()").split()[1:3]) for ln in lines if ln.startswith("(succ ")]
    zero = {a for a, _ in succ} - {b for _, b in succ}  # 档位的 0
    stops = {here_id}
    for ln in lines:
        if ln.startswith(("(adjacent-to ", f"(located-at {me} ", "(succ ")):
            continue
        if ln.startswith("(="):
            mm = re.match(r"\(=\s*\((.*?)\)\s*(\S+)\)$", ln)
            if not mm:
                continue
            try:
                if float(mm.group(2)) == 0:
                    continue
            except ValueError:
                pass
            toks = mm.group(1).split()
        else:
            toks = ln.strip("()").split()
        if any(t in zero for t in toks):
            continue
        stops |= {t for t in toks[1:] if t in locs}
    for sch in comp.all_schemas():
        for text in [l.text for l in sch.pre] + [e.text for e in sch.eff]:
            stops |= {t for t in _TOK.findall(text) if t in locs}
    return stops


@dataclass
class _Abstract:
    domain: str
    problem: str
    site: Dict[str, Tuple[int, str]]  # 上层 schema 名（小写）-> (地点参数的位置 / -1, 地点常量 id 或 "")
    source: Dict[str, str]  # 上层 schema 名（小写）-> 内容动作名
    base: Dict[str, str]  # 上层 schema 名（小写）-> 排除用的名字
    spatial_only: Set[str]  # 只剩空间的动作（排除用的名字）
    dist: Dict[str, int]  # 地点 id -> 从她现在的位置过去再做一步的代价（找缺口用）
    loc_name: Dict[str, str]  # 地点 id -> 地点名
    params: Dict[str, List[str]] = field(default_factory=dict)  # 上层 schema 名（小写）-> 参数（上层计划的参数按这个顺序）
    behind_lock: Set[str] = field(default_factory=set)  # 只有穿过锁着的门才到得了的地点 id
    opens_way: Set[str] = field(default_factory=set)  # 会开出路来的动作（开锁：效果里有 adjacent-to；排除用的名字）
    travel: Dict[Tuple[str, str], int] = field(default_factory=dict)  # 两地的代价表：(地点 id, 地点 id) -> 步数
    orig: Dict[str, str] = field(default_factory=dict)  # 上层 schema 名（小写）-> 编译器里的 schema 名
    skill: Dict[str, str] = field(default_factory=dict)  # 上层 schema 名（小写）-> 要学会哪一项（没写 skill 的就是动作名）
    skipped: Set[str] = field(default_factory=set)  # 上层没带的动作（UPPER_TRY_WITHOUT，上层不带它们也排出来了）


def _exclude_name(s: Schema) -> str:
    """排除用的名字：去掉编译器加的后缀（变体 --v2、计数器档位 --n3 / --n3_1、按数量算的 --k1），
    exclude_actions 认的是原名。"""
    return re.sub(r"(--v\d+)?(--n[\d_]+)?(--k\d+)?$", "", s.name)


def _abstract(compiled: Compiled, snap: Snapshot, character: str, hidden: Set[str],
              pay: Optional[Dict[str, Tuple[int, float]]] = None, coin_weight: float = 1.0,
              extra: Optional[Dict[str, float]] = None, numeric: bool = False) -> Optional[_Abstract]:
    """numeric：带数值（数量是数值变量）也照样写（交常驻 ENHSP）；不给就遇到数值返回 None（上层交 Fast Downward）。
    pay：花钱的动作 -> (付钱的那件东西是第几个参数, 付价格的几倍)；代价里再加 价格 × 倍数 × coin_weight。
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

    here = snap.location.get(character)
    loc_name = {o.id: o.name for o in comp.objs.values() if o.type == "location"}
    here_id = next((oid for oid, n in loc_name.items() if n == here), None)
    if here_id is None:
        return None  # 不知道她在哪：没法按两地算代价，走原来的路
    # 两地的代价表（锁着的门后面：上层当作走得到、多算开门的代价；拿钥匙、开锁由下层单独规划，_refine）
    # 只从停得着的地方算（她在的、有东西的、点名的）：上层的代价只用到这几处之间的路程，
    # 找缺口（dist、behind_lock）只看从她这里到每一处
    stops = _stops(comp, me, here_id) & set(loc_name)
    by_name, locked_pairs = travel_table(snap, loc_name.values(), [loc_name[s] for s in sorted(stops)])
    travel = {(a, b): by_name[(loc_name[a], loc_name[b])] for a in stops for b in stops}
    dist = {oid: min(UNREACHABLE, by_name[(here, loc_name[oid])] + 1) for oid in loc_name}
    behind_lock = {oid for oid in loc_name if (here, loc_name[oid]) in locked_pairs}

    def leg(a: str, b: str) -> int:
        """从 a 到 b 再做一步的代价。"""
        return min(UNREACHABLE, travel.get((a, b), UNREACHABLE)) + 1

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
    skill: Dict[str, str] = {}
    spatial_only: Set[str] = set()
    upper_params: Dict[str, List[str]] = {}
    orig: Dict[str, str] = {}  # 上层 schema 名（小写）-> 编译器里的 schema 名（拆出来的 --here 对回原来那个）
    funcs: List[str] = []  # 每个动作一个代价函数的声明
    values: List[str] = []  # 以及它在 problem 里的取值
    own = owned_at_start(comp, character)

    def kept(oid: str) -> float:
        """交出 / 用掉这件的代价：她自己本来的东西按价格；路上捡的、做出来的不算（ledger.py）。"""
        return price(oid) if oid in own else 0.0

    opens_way = {_exclude_name(s) for s in comp.schemas
                 if any(_atom(e.text)[0] == "adjacent-to" and not e.text.startswith("(not") for e in s.eff)}
    for s in comp.schemas:
        pre = [l for l in s.pre if not spatial(*_atom(l.text))]
        eff = [e for e in s.eff if not spatial(*_atom(e.text))]
        if not eff:
            spatial_only.add(_exclude_name(s))
            continue
        where = [_atom(l.text)[1][1] for l in s.pre
                 if not l.neg and not l.text.startswith("(not") and spatial(*_atom(l.text))
                 and _atom(l.text)[0] == "located-at"]
        used = " ".join([l.text for l in pre] + [e.text for e in eff])

        def mentioned(var: str) -> bool:
            return re.search(re.escape(var) + r"(?![\w-])", used) is not None

        seen: Dict[str, str] = {}
        for v, t in s.params:
            seen.setdefault(v, t)
        site_var = where[0] if where and where[0].startswith("?") and where[0] in seen else ""
        params = [(v, t) for v, t in seen.items() if t != "location" or mentioned(v) or v == site_var]
        names = [v for v, _ in params]
        # 代价 = 两地的代价（上一步在哪 → 这里）+ 1 + 没学会的加价 + (付的钱 + 交出 / 用掉的自己的东西) × coin_weight；
        # 变量参数进代价函数，常量直接算
        pos, const = -1, ""
        args: List[Tuple[str, str, str]] = []  # (变量, 类型, 用途 from / site / pay)
        # 另加的代价按动作名找（临时加的交易 deal--buy--…：每一笔不一样），没有再按还原成的动作名
        fixed = float(LEARN_COST if (s.skill or s.source) in hidden else 0) + float(extra.get(_exclude_name(s), extra.get(s.source, 0.0)))
        # ENHSP 先加后删（同一个事实又删又加，结果是删掉）：原地做的时候 (located-at 她 ?from) 被删掉、她就"不在哪"了。
        # 交给它时拆成两个：原地做（--here，不动、代价 1），从别处来（?from 不等于这里、代价查表）
        jump = TRAVEL == "jump"
        modes = ["jump"] if jump else (["here", "go"] if (numeric and where) else ["go"])
        params0, names0, args0, fixed0, pre0, eff0 = params, names, args, fixed, pre, eff
        for mode in modes:
            params, names, args, fixed, pre, eff = list(params0), list(names0), list(args0), fixed0, list(pre0), list(eff0)
            pos, const = -1, ""
            if where and mode == "jump":  # 只要她在那里（过去由 travel-jump 负责）
                if site_var:
                    pos = names.index(site_var)
                    pre = pre + [Lit(f"(located-at {me} {site_var})", "located-at"), Lit(f"(stop {site_var})", "stop")]
                else:
                    const = where[0]
                    pre = pre + [Lit(f"(located-at {me} {const})", "located-at")]
                fixed += 1
            elif where and mode == "here":
                if site_var:
                    pos = names.index(site_var)
                else:
                    const = where[0]
                pre = pre + [Lit(f"(located-at {me} {site_var or const})", "located-at")]
                fixed += 1
            elif where:
                # 她得在那里做：不走路，从上一步在的地方（?from）直接到这里，代价查表
                frm = "?at-from"
                while frm in seen:
                    frm += "_"
                params.append((frm, "location"))
                names.append(frm)
                args.append((frm, "location", "from"))
                if site_var:
                    pos = names.index(site_var)
                    args.append((site_var, "location", "site"))
                    to = site_var
                else:
                    const = where[0]
                    to = const
                pre = pre + [Lit(f"(located-at {me} {frm})", "located-at"), Lit(f"(stop {frm})", "stop")]
                if site_var:
                    pre.append(Lit(f"(stop {site_var})", "stop"))
                if len(modes) > 1:
                    pre.append(Lit(f"(= {frm} {to})", "=", neg=True))
                eff = eff + [Eff(f"(not (located-at {me} {frm}))", "located-at"), Eff(f"(located-at {me} {to})", "located-at")]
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
                pools = [[o.id for o in comp.objs.values() if comp._fits(o, t) and (use not in ("from", "site") or o.id in stops)]
                         for _, t, use in args]
                for combo in _product(pools):
                    v = fixed
                    frm_at = to_at = ""
                    for (_, _, use), oid in zip(args, combo):
                        if use == "from":
                            frm_at = oid
                        elif use == "site":
                            to_at = oid
                        elif use == "pay":
                            v += price(oid) * pay[s.source][1] * coin_weight
                        else:
                            v += kept(oid) * coin_weight
                    if frm_at:
                        v += leg(frm_at, to_at or const)
                    values.append(f"(= ({fn} {' '.join(combo)}) {_num(v)})")
                cost = f"({fn} {' '.join(v for v, _, _ in args)})"
            else:
                cost = _num(fixed)
            eff = eff + [Eff(f"(increase (total-cost) {cost})", "total-cost")]
            name = s.name + ("--here" if mode == "here" and len(modes) > 1 else "")
            key = name.lower()
            orig[key] = s.name
            site[key], source[key], base[key] = (pos, const), s.source, _exclude_name(s)
            skill[key] = s.skill or s.source
            upper_params[key] = names
            schemas.append(replace(s, name=name, params=params, pre=pre, eff=eff))

    if TRAVEL == "jump":  # 两处停得着的地方之间直接过去，代价查表（不按相邻一步一步走）
        funcs.append("(travel-cost ?x0 - location ?x1 - location) - number")
        values += [f"(= (travel-cost {a} {b}) {_num(min(UNREACHABLE, travel.get((a, b), UNREACHABLE)))})"
                   for a in sorted(stops) for b in sorted(stops) if a != b]
        schemas.append(Schema(JUMP, "", [("?a", "location"), ("?b", "location")], [],
                              [Lit(f"(located-at {me} ?a)", "located-at"), Lit("(stop ?a)", "stop"),
                               Lit("(stop ?b)", "stop"), Lit("(= ?a ?b)", "=", neg=True)],
                              [Eff(f"(not (located-at {me} ?a))", "located-at"), Eff(f"(located-at {me} ?b)", "located-at"),
                               Eff("(increase (total-cost) (travel-cost ?a ?b))", "total-cost")]))
    old = comp.schemas, comp.goals
    comp.schemas = schemas
    comp.goals = [replace(g, pre=[l for l in g.pre if not spatial(*_atom(l.text))]) for g in old[1]]
    try:
        dom = comp.domain("upper")
        prob = comp.problem("upper")
    finally:
        comp.schemas, comp.goals = old
    if ":numeric-fluents" in dom and not numeric:
        return None  # 数值（金币、库存……）还没换成档位：这一版不分层
    dom = dom.replace("(:requirements ", "(:requirements :action-costs ", 1)
    if "(stop " in dom:
        dom = dom.replace("  (:predicates\n", "  (:predicates\n    (stop ?a0 - location)\n", 1)
    decl = " ".join(["(total-cost) - number"] + funcs)
    if "  (:functions" in dom:  # 编译器已经有数值函数（数量）：代价函数并进去
        dom = dom.replace("  (:functions", f"  (:functions {decl}", 1)
    else:
        dom = dom.replace("  (:action", f"  (:functions {decl})\n  (:action", 1)
    lines = [ln for ln in prob.splitlines() if not re.match(r"\s*\(adjacent-to ", ln)]
    # 她在哪（上层"上一步在哪"的起点）：编译器剪枝掉了就补上
    me_at = [] if any(re.match(rf"\s*\(located-at {re.escape(me)} ", ln) for ln in lines) \
        else [f"(located-at {me} {here_id})"]
    stop_facts = [f"(stop {l})" for l in sorted(stops)] if "(stop " in dom else []
    init = "\n    ".join(["(= (total-cost) 0)"] + me_at + stop_facts + values)
    prob = "\n".join(lines).replace("  (:init\n", f"  (:init\n    {init}\n", 1)
    prob = prob.replace("  (:goal (goal-reached)))", "  (:goal (goal-reached))\n  (:metric minimize (total-cost)))")
    return _Abstract(dom, prob, site, source, base, spatial_only, dist, loc_name, upper_params, behind_lock, opens_way,
                     travel, orig, skill)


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
        if LOWER_NO_WALK:  # 只问做不做得到：不排走路的问题有解 = 真的有解（开着的路；锁着的门当作走得到）
            try:
                if _lower_no_walk(snap, character, trial, copy.deepcopy(cfg), set(), content) is not None:
                    return True
            except _NoPlan:
                return False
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
    rpg = spec.get("rpg") or {}
    out = rpg.get("output") or rpg.get("yield") or {}
    if not spec:  # effects_on 里写的 skill：看它做出什么
        out = next((op for e, _ in compiled.compiler.entries.values() if e.get("skill") == action
                    for op in e.get("ops") or [] if op.get("op") == "spawn_item"), {})
    what = out.get("archetype") or out.get("item_kind") or (spec.get("rpg") or {}).get("label")
    return str(what or re.sub(r"^craft_", "", action)).replace("_", " ")


def _gaps(compiled: Compiled, ab: _Abstract, upper: List[PlanStep], hidden: Set[str],
          past_locks: bool = False) -> List[Gap]:
    """past_locks：锁着的门后面的地方先不算缺口（两层规划：下层会去拿钥匙开门，开不了再说）。
    diagnose 时平面规划已经失败（能开的门它会开），锁门后面的地方就是去不了。"""
    out: List[Gap] = []
    for name, args in upper:
        key = name.lower()
        if key not in ab.source:
            continue
        src = ab.skill.get(key) or ab.source[key]
        if src in hidden:
            gap = Gap("learn", _made_by(compiled, src), src)
            if all(g.action != gap.action for g in out):
                out.append(gap)
        pos, const = ab.site[key]
        loc = const or (args[pos] if 0 <= pos < len(args) else "")
        loc = next((l for l in ab.dist if l.lower() == str(loc).lower()), loc)
        if loc and (ab.dist.get(loc, 0) >= UNREACHABLE or (loc in ab.behind_lock and not past_locks)):
            where = ab.loc_name.get(loc, loc)
            if all(not (g.kind == "reach" and g.what == where) for g in out):
                out.append(Gap("reach", where))
    return out


# ---------- 下层：照上层计划补走路（不再求解） ----------
#
# 上层只去掉了"她在哪"，别的都在：上层计划本身就是答案，缺的只是每一步前走过去。
# 走路（只剩空间的动作：move、开锁门……）在编译好的完整 schema 上按状态广度优先搜，到"这一步做得了"为止。
# 某一步走路也做不了（门锁着、缺一样东西……）：单独规划一段"让这一步做得了"接在前面，再接着照上层计划做；
# 最后目标没达成也这样补。整个计划在完整 schema 上模拟一遍，每一步的条件都成立、最后目标成立才算数；
# 补不出来就返回 None，调用方照原来那样按完整 domain 再求一次。
# 省掉的是下层那次求解（ENHSP / Fast Downward，几百毫秒）；卡住要补的时候补一段也是一次求解，问题小一些。

REFINE = os.environ.get("AITOWN3_REFINE", "1") != "0"
REFINE_MAX_STATES = 5000  # 走路的广度优先搜最多看几个状态


class _NoRefine(Exception):
    """这一份计划补不出来（有数值、条件不成立、走不到……）：退回求解。"""


_TOK = re.compile(r"[^\s()]+")


def _ground(text: str, bind: Dict[str, str]) -> str:
    return _TOK.sub(lambda m: bind.get(m.group(0), m.group(0)), text.lower())


def _fact(text: str) -> Tuple[str, Tuple[str, ...]]:
    parts = text.strip("()").split()
    return parts[0], tuple(parts[1:])


class _Sim:
    """编译好的完整 schema 上的经典状态：事实的集合（一律小写）。"""

    def __init__(self, comp: Any) -> None:
        self.comp = comp
        self.ids = {oid.lower(): oid for oid in comp.objs}
        self.types: Dict[str, List[str]] = {}  # 类型 -> 对象（小写），按需算
        self._indexed: Tuple[Optional[frozenset], Dict[str, List[Tuple[str, ...]]]] = (None, {})
        # 状态 -> (谓词 -> 排好序的 (事实, 参数组))：走路的广度优先每一步只差她在哪，
        # 子状态从父状态的索引改几个谓词就是（_parent 记着 apply 是从哪个状态、删了加了什么），
        # 不用每个状态把几千条事实重新排一遍（大地图上那是下层的大头）
        self._full: Dict[frozenset, Dict[str, Tuple[List[str], List[Tuple[str, ...]]]]] = {}
        self._parent: Dict[frozenset, Tuple[frozenset, frozenset]] = {}

    def _full_index(self, state: frozenset) -> Dict[str, Tuple[List[str], List[Tuple[str, ...]]]]:
        """谓词 -> (排好序的事实, 对应的参数组)。"""
        got = self._full.get(state)
        if got is not None:
            return got
        link = self._parent.get(state)
        base = self._full.get(link[0]) if link else None
        if base is not None:
            full = dict(base)  # 没改到的谓词共用父状态的列表
            for p in {_fact(f)[0] for f in link[1]}:
                facts = {f for f in base.get(p, ((), ()))[0] if f in state}
                facts |= {f for f in link[1] if f in state and _fact(f)[0] == p}
                if facts:
                    ordered = sorted(facts)
                    full[p] = (ordered, [_fact(f)[1] for f in ordered])
                else:
                    full.pop(p, None)
        else:
            full = {}
            for f in sorted(state):
                p, a = _fact(f)
                row = full.setdefault(p, ([], []))
                row[0].append(f)
                row[1].append(a)
        if len(self._full) < 4 * REFINE_MAX_STATES:
            self._full[state] = full
        return full

    def _by_first(self, rows: List[Tuple[str, ...]]) -> Dict[str, List[Tuple[str, ...]]]:
        """参数组按第一个参数分好（顺序不变）；同一张列表（没改到的谓词各状态共用）只分一次。"""
        cache = self.__dict__.setdefault("_first", {})
        got = cache.get(id(rows))
        if got is None or got[0] is not rows:
            out: Dict[str, List[Tuple[str, ...]]] = {}
            for a in rows:
                if a:
                    out.setdefault(a[0], []).append(a)
            got = cache[id(rows)] = (rows, out)
        return got[1]

    def _index(self, state: frozenset) -> Dict[str, List[Tuple[str, ...]]]:
        """谓词 -> 成立的参数组（排好序，结果每次一样）；同一个状态连着问只算一次。"""
        if self._indexed[0] is not state:
            self._indexed = (state, {p: rows[1] for p, rows in self._full_index(state).items()})
        return self._indexed[1]

    def initial(self, problem: str) -> frozenset:
        m = re.search(r"\(:init(.*?)\)\s*\(:goal", problem, re.S)
        if not m:
            raise _NoRefine("no init")
        facts = set()
        for line in m.group(1).splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("(="):
                raise _NoRefine("numeric")
            facts.add(line.lower())
        return frozenset(facts)

    def _of_type(self, typ: str) -> List[str]:
        if typ not in self.types:
            self.types[typ] = sorted(o.id.lower() for o in self.comp.objs.values() if self.comp._fits(o, typ))
        return self.types[typ]

    def groundings(self, s: Schema, bind: Dict[str, str], state: frozenset):
        """s 在 state 里做得了的参数取值（变量 -> 对象，小写）：按正的条件去对事实，剩下的按类型枚举。"""
        lits = []
        for l in s.pre:
            if l.numeric:
                raise _NoRefine("numeric")
            lits.append(l)
        pos = [l for l in lits if not l.neg and l.sym != "=" and not l.text.startswith("(not")]
        rest = [l for l in lits if l not in pos]
        index = self._index(state)
        types: Dict[str, str] = {}
        for v, t in s.params:
            types.setdefault(v.lower(), t)

        def holds(l: Lit, b: Dict[str, str]) -> bool:
            g = _ground(l.text, b)
            if l.sym == "=":
                neg = l.neg
                if g.startswith("(not "):
                    g, neg = g[5:-1].strip(), not neg
                a = _fact(g)[1]
                return len(a) == 2 and (a[0] == a[1]) != neg
            if g.startswith("(not "):  # 写成 (not (p ...)) 的条件
                return (g[5:-1].strip() in state) == l.neg
            return (g in state) != l.neg

        def match(i: int, b: Dict[str, str]):
            if i == len(pos):
                free = [v for v in types if v not in b]
                for combo in _product([self._of_type(types[v]) for v in free]):
                    full = dict(b, **dict(zip(free, combo)))
                    if all(holds(l, full) for l in rest):
                        yield full
                return
            p, want = _fact(_ground(pos[i].text, b))
            rows = index.get(p, ())
            if want and not want[0].startswith("?"):
                rows = self._by_first(rows).get(want[0], ())  # 第一个参数已定（她在的地方的相邻地点）：不扫整张表
            for args in rows:
                if len(args) != len(want):
                    continue
                nb = dict(b)
                ok = True
                for w, a in zip(want, args):
                    if w.startswith("?"):
                        if nb.setdefault(w, a) != a:
                            ok = False
                            break
                    elif w != a:
                        ok = False
                        break
                if ok:
                    yield from match(i + 1, nb)

        yield from match(0, {k.lower(): v.lower() for k, v in bind.items()})

    def apply(self, s: Schema, b: Dict[str, str], state: frozenset) -> frozenset:
        dels, adds = set(), set()
        for e in s.eff:
            g = _ground(e.text, b)
            if g.startswith("(not "):
                dels.add(g[5:-1].strip())
            elif g.startswith(("(increase", "(decrease", "(assign", "(when", "(forall")):
                raise _NoRefine("effect")
            else:
                adds.add(g)
        nxt = frozenset((state - dels) | adds)
        if nxt not in self._parent and len(self._parent) < 4 * REFINE_MAX_STATES:
            self._parent[nxt] = (state, frozenset(dels | adds))  # 改到的事实：子状态的索引只重排这几个谓词
        return nxt

    def step(self, s: Schema, b: Dict[str, str]) -> PlanStep:
        args = []
        for v in dict.fromkeys(v.lower() for v, _ in s.params):
            if v not in b:
                raise _NoRefine("unbound")
            args.append(self.ids.get(b[v], b[v]))
        return s.name, args


MAX_REPAIRS = 3  # 一份计划最多单独补几段（再多不如整个求一次）


def _refine(compiled: Compiled, ab: _Abstract, upper: List[PlanStep],
            blocked: Optional[List[str]] = None, allowed: Optional[Set[str]] = None,
            prefix: bool = False, end: Optional[List[str]] = None) -> Optional[List[PlanStep]]:
    """上层计划 → 完整 domain 上的原始计划（schema 名 + 对象 id），补上走路；补不出来 None。

    某一步走路也做不了（门锁着、缺一样东西……）：单独规划"让这一步做得了"（_enable），接在它前面，
    再接着照上层计划做；最后目标还没达成，同样单独补一段。单独规划只用 allowed 里的动作
    （排除用的名字；下层能用的那些：上层挑中的办法、走路、开路），不给就都能用。
    要去的地方怎么都到不了，地点 id 记进 blocked（调用方说"你去不了 L"）。"""
    comp = compiled.compiler
    by_name = {s.name.lower(): s for s in comp.all_schemas()}
    walk = [s for s in comp.schemas if _exclude_name(s) in ab.spatial_only]
    usable = [s for s in comp.schemas if allowed is None or _exclude_name(s) in allowed]
    sim = _Sim(comp)
    me = comp.by_name.get(comp.character, comp.character).lower()
    repairs = 0

    def walk_to(state: frozenset, s: Schema, bind: Dict[str, str], target: str):
        """广度优先：走到 s 做得了为止（原地做得了就不走）。返回 ((状态, 走的路, 参数) 或 None, 走没走到过 target)。"""
        at = f"(located-at {me} {target})" if target else ""
        seen, frontier, reached = {state}, deque([(state, [])]), False
        while frontier:
            cur, path = frontier.popleft()
            reached = reached or (bool(at) and at in cur)
            b = next(sim.groundings(s, bind, cur), None)
            if b is not None:
                return (cur, path, b), True
            for w in walk:
                for wb in sim.groundings(w, {}, cur):
                    nxt = sim.apply(w, wb, cur)
                    if nxt not in seen:
                        if len(seen) >= REFINE_MAX_STATES:
                            raise _NoRefine("too many states")
                        seen.add(nxt)
                        frontier.append((nxt, path + [(w, wb)]))
        return None, reached

    def doable(state: frozenset, s: Schema, bind: Dict[str, str], target: str):
        """走过去就做得了 → 那样；不然单独规划一段让它做得了，接在前面。返回 (补上的步骤, (状态, 走的路, 参数)) 或 None。"""
        nonlocal repairs
        hit, reached = walk_to(state, s, bind, target)
        if hit is not None:
            return [], hit
        if repairs >= MAX_REPAIRS:
            return None
        repairs += 1
        got = _enable(compiled, sim, by_name, usable, state, s, bind)
        if got is None:
            if target and not reached and blocked is not None:
                blocked.append(sim.ids.get(target, target))
            return None
        steps, state = got
        hit, _ = walk_to(state, s, bind, target)
        return (steps, hit) if hit is not None else None

    try:
        state = sim.initial(compiled.problem)
        out: List[PlanStep] = []
        for name, args in upper:
            key = str(name).lower()
            if key == JUMP:  # 直接过去：走路下面照样补
                continue
            s = by_name.get(key)
            if s is None:
                return None
            names = ab.params.get(key) if not s.goal else list(dict.fromkeys(v for v, _ in s.params))
            if names is None or len(names) != len(args):
                return None
            bind = {v: str(a) for v, a in zip(names, args)}
            pos, const = ab.site.get(key, (-1, ""))
            target = (const or (str(args[pos]) if 0 <= pos < len(args) else "")).lower()
            got = doable(state, s, bind, target)
            if got is None:
                return None
            steps, (state, path, b) = got
            out += steps + [sim.step(w, wb) for w, wb in path]
            if s.goal:
                return out
            out.append(sim.step(s, b))
            state = sim.apply(s, b, state)
        if prefix:  # 只要前面这几步（往后的到了远处再规划）：记下做完时她在哪
            if end is not None:
                end += [_fact(f)[1][1] for f in state if f.startswith(f"(located-at {me} ")][:1]
            return out
        # 上层计划里没写到达目标那一步：目标要是还没达成，也单独补一段
        for g in comp.goals:
            got = doable(state, g, {}, "")
            if got is not None:
                steps, (state, path, _) = got
                return out + steps + [sim.step(w, wb) for w, wb in path]
        return None
    except _NoRefine:
        return None


def _walker(comp: Any, ab: "_Abstract") -> Optional[Tuple[Schema, str, str]]:
    """走路的动作：条件里 (located-at 她 ?a) (adjacent-to ?a ?b)，效果 (located-at 她 ?b)。返回 (动作, ?a, ?b)。"""
    me = comp.by_name.get(comp.character, comp.character)
    for s in comp.schemas:
        if _exclude_name(s) not in ab.spatial_only:
            continue
        pre = [_atom(l.text) for l in s.pre if not l.neg and not l.text.startswith("(not")]
        adj = [a for p, a in pre if p == "adjacent-to" and len(a) == 2]
        at = [a[1] for p, a in pre if p == "located-at" and a[:1] == [me]]
        if len(s.pre) == 2 and adj and at and adj[0][0] == at[0]:
            return s, adj[0][0], adj[0][1]
    return None


def _route(snap: Snapshot, a: str, b: str) -> Optional[List[str]]:
    """她知道的开着的路上从 a 到 b 最短的一条（地点名，含两头）；走不到 None。"""
    adj = _adjacency(snap)
    prev: Dict[str, Optional[str]] = {a: None}
    todo = deque([a])
    while todo:
        cur = todo.popleft()
        if cur == b:
            out = []
            while cur is not None:
                out.append(cur)
                cur = prev[cur]
            return out[::-1]
        for n in sorted(adj.get(cur, ())):
            if n not in prev:
                prev[n] = cur
                todo.append(n)
    return None


def _look_first(compiled: Compiled, ab: _Abstract, snap: Snapshot, character: str, upper: List[PlanStep],
                horizon: Optional[int], allowed: Set[str], first_only: bool = False,
                ) -> Optional[Tuple[List[PlanStep], str, List[PlanStep]]]:
    """近处确定、远处不确定：上层计划里第一件要在视野（horizon 跳）以外做的事，计划就排到"走到那里"为止。
    远处的东西是信念（knowledge.py：上次看到 / 听说在那里），可能早就不在了；到了亲眼看过再接着规划，
    下层也不用在整张大地图上补走路、开锁。返回 (原始计划, 那个地方, 上层计划剩下的)；不用分（都在近处、
    路走不通……）返回 None，照原来整件事一次排完。
    first_only（计数类：上层只排了一件）：只有第一件就在远处才先过去；已经在做了就不在半路截断，
    不然一趟只拿上层排的那一件（那里有两根木头也只拿一根就往回走）。"""
    if horizon is None or horizon < 0:
        return None
    here = snap.location.get(character)
    if not here:
        return None
    hops = _hops(snap, here, ("ADJACENT_TO", "LOCKED_ADJACENT_TO"))
    comp = compiled.compiler
    by_name = {s.name.lower(): s for s in comp.all_schemas()}
    loc = {oid.lower(): name for oid, name in ab.loc_name.items()}
    for i, (name, args) in enumerate(upper):
        key = str(name).lower()
        if key == JUMP:
            continue
        s = by_name.get(key)
        if s is None or s.goal:
            return None
        pos, const = ab.site.get(key, (-1, ""))
        site = loc.get(str(const or (args[pos] if 0 <= pos < len(args) else "")).lower(), "")
        if not site or hops.get(site, UNREACHABLE) <= horizon:
            if first_only:
                return None
            continue
        end: List[str] = []
        raw = _refine(compiled, ab, upper[:i], allowed=allowed, prefix=True, end=end) if i else []
        if raw is None:
            return None
        start = loc.get(end[0], here) if end else here
        way = _route(snap, start, site)  # 只走她知道开着的路；路上有没见过的锁，走到跟前会发现、再规划
        walk = _walker(comp, ab)
        ids = {o.name: oid for oid, o in comp.objs.items() if o.type == "location"}
        if not way or len(way) < 2 or walk is None or any(p not in ids for p in way):
            return None
        sch, a_var, b_var = walk
        for a, b in zip(way, way[1:]):
            bind = {a_var: ids[a], b_var: ids[b]}
            names = list(dict.fromkeys(v for v, _ in sch.params))
            if any(v not in bind for v in names):
                return None
            raw.append((sch.name, [bind[v] for v in names]))
        return raw, site, list(upper[i:])
    return None


def _outline(compiled: Compiled, ab: _Abstract, steps: List[PlanStep]) -> List[str]:
    """上层计划的几步说成短话：做什么、对什么、在哪。直接过去的那几步不说（地点写在要做的事后面）。"""
    comp = compiled.compiler
    objs = {oid.lower(): o for oid, o in comp.objs.items()}
    schemas = {s.name.lower(): s for s in comp.schemas}
    out: List[str] = []
    for name, args in steps:
        key = str(name).lower()
        action = ab.source.get(key)
        if key == JUMP or not action:
            continue
        pos, const = ab.site.get(key, (-1, ""))
        site = ab.loc_name.get(const) or ""
        if not site and 0 <= pos < len(args):
            o = objs.get(str(args[pos]).lower())
            site = o.name if o is not None else ""
        what: List[str] = []
        for a in args:
            o = objs.get(str(a).lower())
            if o is None or o.type in ("location", "num") or o.name == comp.character:
                continue
            label = str(o.props.get("archetype") or o.props.get("item_kind") or o.name).lower() if o.pool else o.name
            if label not in what:
                what.append(label)
        sch = schemas.get(str(ab.orig.get(key, key)).lower())
        for t in (sch.decode if sch is not None else None) or []:  # 按数量算的那类不是对象，写在 decode 里：kind:<类>
            if str(t).startswith("kind:") and str(t)[5:] not in what:
                what.append(str(t)[5:])
        out.append(" ".join([str(action), *what]) + (f" at {site}" if site else ""))
    return out


def _stitch(compiled: Compiled, ab: _Abstract, snap: Snapshot, plan: List[PlanStep]) -> Optional[List[PlanStep]]:
    """不排走路的计划 → 完整 domain 上的原始计划：每一步前按地图补上走路（最短的路，只走开着的路）。
    不模拟状态（数值的计划也行）：不排走路的计划除了"她在哪"跟完整 domain 一样，每一步在哪做、从哪来都写在参数里。
    走路的动作对不上、要穿过锁着的门（拿钥匙开门要规划）、参数补不全：返回 None。"""
    comp = compiled.compiler
    me = comp.by_name.get(comp.character, comp.character)
    by_name = {s.name.lower(): s for s in comp.all_schemas()}
    walk = _walker(comp, ab)
    if walk is None:
        return None
    ids = {o.name: oid for oid, o in comp.objs.items() if o.type == "location"}
    names = {oid: o.name for oid, o in comp.objs.items()}
    adj: Dict[str, Set[str]] = {}
    for a, b in snap.edges.get("ADJACENT_TO", ()):
        adj.setdefault(a, set()).add(b)

    def path(a: str, b: str) -> Optional[List[str]]:
        prev: Dict[str, Optional[str]] = {a: None}
        todo = deque([a])
        while todo:
            cur = todo.popleft()
            if cur == b:
                out = []
                while cur is not None:
                    out.append(cur)
                    cur = prev[cur]
                return out[::-1]
            for n in sorted(adj.get(cur, ())):
                if n not in prev:
                    prev[n] = cur
                    todo.append(n)
        return None

    def step(s: Schema, bind: Dict[str, str]) -> Optional[PlanStep]:
        args = []
        for v in dict.fromkeys(v for v, _ in s.params):
            if v not in bind:
                return None
            args.append(bind[v])
        return s.name, args

    here = snap.location.get(comp.character)
    canon = {oid.lower(): oid for oid in comp.objs}
    out: List[PlanStep] = []
    for name, args in plan:
        key = str(name).lower()
        if key == JUMP:  # 直接过去：走路按地图补
            continue
        s = by_name.get(ab.orig.get(key, key).lower())
        if s is None:
            return None
        if s.goal:
            break
        upper = ab.params.get(key)
        if upper is None or len(upper) != len(args):
            return None
        bind = {v: canon.get(str(a).lower(), str(a)) for v, a in zip(upper, args)}
        pos, const = ab.site.get(key, (-1, ""))
        site = const or (bind.get(upper[pos], "") if 0 <= pos < len(upper) else "")
        if site:
            # 她得在那里的条件里没写进上层参数的地点变量（同一个地方写了两遍）：就是那里
            for l in s.pre:
                p, a = _atom(l.text)
                if p == "located-at" and a[:1] == [me] and len(a) == 2 and a[1].startswith("?"):
                    bind.setdefault(a[1], site)
            to = names.get(site, site)
            if to != here:
                way = path(here, to) if here else None
                if way is None:
                    return None
                for a, b in zip(way, way[1:]):
                    st = step(walk[0], {walk[1]: ids.get(a, a), walk[2]: ids.get(b, b)})
                    if st is None:
                        return None
                    out.append(st)
                here = to
        st = step(s, bind)
        if st is None:
            return None
        out.append(st)
    return out


def _bind_text(text: str, bind: Dict[str, str]) -> str:
    return _TOK.sub(lambda m: bind.get(m.group(0), m.group(0)), text)


def _enable(compiled: Compiled, sim: "_Sim", by_name: Dict[str, Schema], usable: List[Schema],
            state: frozenset, s: Schema, bind: Dict[str, str]) -> Optional[Tuple[List[PlanStep], frozenset]]:
    """单独规划"从这个状态到 s 做得了"：用编译器同一套 schema（只留 usable），初始状态换成模拟到这里的，
    目标换成一个临时的到达动作，条件就是 s 的条件（上层定了的参数代进去，没定的留作参数）。
    计划在模拟里照做一遍核对。规划不出来 None。"""
    from solver import solve_pddl

    comp = compiled.compiler
    orig = {k: sim.ids.get(str(v).lower(), str(v)) for k, v in bind.items()}  # 变量 -> 对象 id（原来的写法）
    params, seen = [], set()
    for v, t in s.params:
        if v not in orig and v not in seen:
            seen.add(v)
            params.append((v, t))
    goal = Schema("enable-step", "", params, [],
                  [replace(l, text=_bind_text(l.text, orig)) for l in s.pre],
                  [Eff("(goal-reached)", "goal-reached")], goal=True)
    old = comp.schemas, comp.goals
    comp.schemas, comp.goals = usable, [goal]
    try:
        domain = comp.domain()
        used = {pred.lower(): pred for pred in comp._used() if pred in comp.preds}  # 子 domain 里声明了的谓词
    finally:
        comp.schemas, comp.goals = old
    head = re.match(r"\(define \(domain (\S+)\)", domain)
    facts = []
    for f in sorted(state):
        p, a = _fact(f)
        if p in used and p != "goal-reached":
            facts.append("(" + " ".join([used[p]] + [sim.ids.get(x, x) for x in a]) + ")")
    problem = (f"(define (problem enable-{s.name.lower()})\n  (:domain {head.group(1) if head else 'aitown3-compiled'})\n"
               "  (:init\n    " + "\n    ".join(facts) + ")\n"
               "  (:goal (goal-reached)))\n")
    res = solve_pddl(domain, problem, engines=["unified_planning"])
    if not res.get("success"):
        return None
    steps: List[PlanStep] = []
    for name, args in res.get("plan") or []:
        if str(name).lower() == "enable-step":
            break
        sch = by_name.get(str(name).lower())
        if sch is None:
            raise _NoRefine("unknown step")
        names = list(dict.fromkeys(v.lower() for v, _ in sch.params))
        if len(names) != len(args):
            raise _NoRefine("arity")
        b = next(sim.groundings(sch, dict(zip(names, (str(a).lower() for a in args))), state), None)
        if b is None:
            raise _NoRefine("sub-plan doesn't hold")
        steps.append(sim.step(sch, b))
        state = sim.apply(sch, b, state)
    return steps, state


# ---------- 下层也不走路：按完整目标求一次（没有 move、两地的代价查表），再补走路 ----------
#
# 计数类目标（还缺 6 根）上层只迈了一步，照上层计划补不出整件事。以前按完整 domain（带 move）再求一次；
# 现在下层用上层同一套写法（_abstract）：完整目标、只留上层挑中的办法，没有 move，两地的代价查表；
# 交给常驻 ENHSP（数量按数值，不展开档位），求出来按地图补走路（_stitch：每一步在哪、从哪来都在参数里）。
# ENHSP 同一个事实又删又加时结果是删掉，所以每个要在某处做的动作拆成"原地做"和"从别处来"两个（_abstract numeric）。
# 不排走路是放宽（真计划去掉走路就是它的解）：它说没有解（不是超时、出错），真的也没有，不再按完整 domain 求。
# 补不出来（要穿过锁着的门、参数对不上……）就照原来按完整 domain 求。
# 量过（村子交木头，下层，热的，中位数）：跟原来（带 move）计划一样（6 根 14 步一趟拿完），时间也差不多：
#   6 根 107 / 111 ms，20 根 173 / 148 ms，40 根 228 / 225 ms；办法做不完的 235–326 ms，跟原来一样。
# AITOWN3_LOWER_NO_WALK=0 关掉；AITOWN3_LOWER_ENGINE=fd 改交 Fast Downward（数量展开成档位，20 根约 380 ms，慢）。

LOWER_NO_WALK = os.environ.get("AITOWN3_LOWER_NO_WALK", "1") != "0"
# fd 用的搜索：w=1 跟最优搜索计划一样短、快一些（交 10 根 331 / 534 ms）；w=3 / greedy 会一根一根来回跑
LOWER_SEARCH = os.environ.get("AITOWN3_LOWER_SEARCH", "eager_wastar([ff()],w=1)")
# 交给谁：auto（默认：要的数量不超过 LOWER_FD_MAX 用 fd，多了用 enhsp）/ enhsp（常驻 ENHSP，数量按数值）/
# fd（Fast Downward，本进程翻译，数量展开成档位）。量过（26 个地点的镇子 / 村子，下层）：
#   交 4–10 根 fd 约 160–330 ms、enhsp 约 310–715 ms；交 40 根 fd 734 ms（档位越多越慢）、enhsp 444 ms。
LOWER_ENGINE = os.environ.get("AITOWN3_LOWER_ENGINE", "auto")
LOWER_FD_MAX = int(os.environ.get("AITOWN3_LOWER_FD_MAX", "20"))
LOWER_ENHSP_PARAMS = os.environ.get("AITOWN3_LOWER_ENHSP_PARAMS", "-h hadd -s WAStar")


class _NoPlan(Exception):
    """不排走路的问题确定没有解：真的问题也没有（不排走路是放宽：真计划去掉走路就是它的一个解）。"""


def _lower_no_walk(snap: Snapshot, character: str, goal: Any, cfg: Any, hidden: Set[str], content=None,
                   pay: Optional[Dict[str, Tuple[int, float]]] = None, coin_weight: float = 1.0,
                   extra: Optional[Dict[str, float]] = None
                   ) -> Optional[Tuple[Compiled, _Abstract, List[PlanStep]]]:
    """完整目标、不排走路求一次，再补走路。返回 (编译结果, 抽象, 原始计划)；做不了 None（调用方照原来求）；
    规划器确定说没有解（不是超时、出错）就抛 _NoPlan，调用方不用再按完整 domain 求一次。"""
    from solver import solve_cheapest, solve_numeric_cheapest

    engine = LOWER_ENGINE
    if engine == "auto":
        engine = "fd" if _count_size(goal, snap, character) <= LOWER_FD_MAX else "enhsp"
    enhsp = engine == "enhsp"
    if not enhsp:
        cfg.count_as = "levels"  # 交 Fast Downward（经典规划 + 代价）
    try:
        compiled = compile_pddl(snap, character, goal, config=cfg, content=content)
    except ValueError:
        return None
    ab = _abstract(compiled, snap, character, hidden, pay, coin_weight, extra, numeric=enhsp)
    if ab is None:
        return None
    if enhsp:
        res = solve_numeric_cheapest(ab.domain, ab.problem, params=LOWER_ENHSP_PARAMS)
    else:
        res = solve_cheapest(ab.domain, ab.problem, search=LOWER_SEARCH)
    if not res.get("success"):
        if res.get("error") == "no plan found":
            raise _NoPlan()
        return None
    plan = list(res.get("plan") or [])
    raw = _stitch(compiled, ab, snap, plan) if enhsp else _refine(compiled, ab, plan)
    return (compiled, ab, raw) if raw is not None else None


# ---------- 入口 ----------

def _goal_list(goal: Any) -> List[Dict[str, Any]]:
    return [dict(c) for c in ([goal] if isinstance(goal, dict) else list(goal or []))]


def _count_size(goal: Any, snap: Snapshot, character: str) -> int:
    """计数类目标还差几个（工地缺 6 根 → 6）；好几个计数条件取最大，没有就 0。"""
    most = 0
    for c in _goal_list(goal):
        if c.get("op") not in ("prop_lte", "prop_gte"):
            continue
        who = character if c.get("entity") in ("@self", "@actor") else str(c.get("entity") or "")
        props = (snap.objects.get(who) or ("", {}))[1] or {}
        try:
            most = max(most, int(abs(float(props.get(c.get("prop")) or 0) - float(c.get("value")))))
        except (TypeError, ValueError):
            continue
    return most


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

    got: Tuple[Optional[Compiled], Optional[_Abstract], Dict[str, Any], str] = (None, None, {}, "")
    for skip in ([UPPER_TRY_WITHOUT, set()] if UPPER_TRY_WITHOUT else [set()]):
        cfg = load_config(overrides)
        cfg.exclude_actions = {p for p in cfg.exclude_actions if p not in hidden} | skip
        cfg.count_as = "levels"  # 上层要经典规划（Fast Downward 按代价求最省）：数量用档位，计数器展开
        try:
            compiled = compile_pddl(snap, character, one_step(goal, snap, character), config=cfg, content=content)
        except ValueError as e:
            got = (None, None, {}, str(e))
        else:
            ab = _abstract(compiled, snap, character, hidden, pay, coin_weight, extra)
            if ab is not None:
                ab.skipped = set(skip)  # 下层也不用（上层没它们就排出来了）
            got = (compiled, ab, solve_cheapest(ab.domain, ab.problem) if ab is not None else {}, "")
            if ab is None or got[2].get("success"):
                return got
    return got  # 带上全部动作那一次的结果（失败的原因、找缺口都按它）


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
    out.gaps = _gaps(compiled, ab, out.upper, hidden, past_locks=True)
    if out.gaps:
        out.error = "; ".join(g.text() for g in out.gaps)
        return out

    # 下层：上层没用到的办法都排除（只剩空间的动作永远保留），按完整 domain 求一次
    used = {ab.base[n.lower()] for n, _ in out.upper if n.lower() in ab.base}
    # 开路的动作（开锁）跟走路一样留给下层：上层看不见路，挑不中它
    unused = sorted(({b for b in ab.base.values() if b not in used} | ab.skipped) - ab.spatial_only - ab.opens_way)
    out.excluded = unused
    look = _look_first(compiled, ab, snap, character, out.upper, load_config(overrides).horizon,
                       (set(used) | ab.spatial_only | ab.opens_way) - hidden,
                       first_only=one_step(goal, snap, character) != _goal_list(goal))
    if look is not None:
        raw, out.lookahead, out.later = look
        out.outline = _outline(compiled, ab, out.later)
        comp = compiled.compiler
        out.lower_domain, out.lower_problem = compiled.domain, compiled.problem
        out.success, out.refined, out.plan = True, True, comp.decode(raw)
        try:
            out.ledger = trace(comp, raw, character)
        except Exception:  # noqa: BLE001  （算不出账不影响计划）
            out.ledger = None
        out.timings["lower"] = (time.perf_counter() - t1) * 1000
        return out
    # 上层解的就是整个目标（不是计数类只迈一步）：照上层计划补上走路就是下层，不用再求一次
    if REFINE and one_step(goal, snap, character) == _goal_list(goal):
        blocked: List[str] = []
        allowed = (set(used) | ab.spatial_only | ab.opens_way) - hidden  # 跟下面按完整 domain 求解时能用的一样
        raw = _refine(compiled, ab, out.upper, blocked, allowed)
        if raw is None and blocked:
            # 锁着的门开不了（没有钥匙……）：跟以前一样说去不了那里
            out.gaps = [Gap("reach", ab.loc_name.get(blocked[0], blocked[0]))]
            out.error = out.gaps[0].text()
            out.timings["lower"] = (time.perf_counter() - t1) * 1000
            return out
        if raw is not None:
            comp = compiled.compiler
            out.lower_domain, out.lower_problem = compiled.domain, compiled.problem
            out.success, out.refined, out.plan = True, True, comp.decode(raw)
            try:
                out.ledger = trace(comp, raw, character)
            except Exception:  # noqa: BLE001  （算不出账不影响计划）
                out.ledger = None
            out.timings["lower"] = (time.perf_counter() - t1) * 1000
            return out
    low_cfg = load_config(overrides)
    low_cfg.exclude_actions = low_cfg.exclude_actions | hidden | set(unused)
    if LOWER_NO_WALK and REFINE:
        cfg = load_config(overrides)
        cfg.exclude_actions = set(low_cfg.exclude_actions)
        try:
            got = _lower_no_walk(snap, character, goal, cfg, hidden, content, pay, coin_weight, extra)
        except _NoPlan:
            out.error = "lower: no plan found"
            out.gaps = [_method_gap(ab, out.upper, _progress(snap, character, goal, low_cfg, content))]
            out.timings["lower"] = (time.perf_counter() - t1) * 1000
            return out
        if got is not None:
            low_c, _, raw = got
            comp = low_c.compiler
            out.lower_domain, out.lower_problem = low_c.domain, low_c.problem
            out.success, out.refined, out.plan = True, True, comp.decode(raw)
            try:
                out.ledger = trace(comp, raw, character)
            except Exception:  # noqa: BLE001  （算不出账不影响计划）
                out.ledger = None
            out.timings["lower"] = (time.perf_counter() - t1) * 1000
            return out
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
