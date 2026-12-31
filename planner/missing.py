"""做不成时，到底是哪一条前提不满足（按给进来的快照，也就是她知道的）。

    explain(snap, "Ada", goal, overrides=...) -> [Lack(cond, above)]

从目标倒着推（松弛：不看动作会破坏什么）：不成立的条件，有动作能让它成立就接着推那个动作的前提；
哪个动作都推不下去，它就是缺的那一条。几种办法里取缺得最少、步数最少的。
  cond   缺的条件，写法跟内容里的一样：{"op": "prop_eq", "entity": "Mill", "prop": "powered", "value": true}
  above  缺它是为了让哪几条成立（近的在前，不含目标本身）：要钥匙 ← 门开着。上面的成立了，缺的这条也就不用管了

内容里写了什么前提就说得出什么，不分种类。跟规划器用同一个编译器（compiler.py），只是不剪掉眼下做不成的动作。
没学会的动作由调用方排除（exclude_actions）：不替她说出她不知道的配方。说不出来就是 []。
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from compiler import Alts, Compiler, Lit, Schema, Snapshot, Term, _as_goal, load_config, mark_theirs

ASSUME = 100  # 缺一条前提抵多少步：先比缺几条，再比步数
OPTIONS = 6  # 一个参数最多试几样东西
MAX_DEPTH = 14
BUDGET = 0.25  # 秒；想不完就不说
# 东西本来是什么、归谁：不是"让它变成那样"就行的，不算缺的前提（归到"她手上有这样东西"上说）
FIXED = {"name", "item_kind", "archetype", "portable", "theirs", "usable", "kept"}
PROP_OPS = {"prop_eq", "prop_neq", "prop_gte", "prop_lte"}


@dataclass
class Lack:
    cond: Dict[str, Any]
    above: List[Dict[str, Any]] = field(default_factory=list)


Found = Optional[Tuple[int, List[Lack]]]  # (代价, 缺的)；None = 这条路走不通


class _TooLong(Exception):
    pass


class _Open(Compiler):
    """不剪枝的编译：点名的东西不满足的静态条件也留着（照原样编译会把整个动作删掉，看不出缺什么）。"""

    def compile(self, goal: List[Dict[str, Any]]) -> None:
        self._add_world_objects()
        self._discover(goal)
        self._pool_floor = self._count_needed(goal)
        self._supply = 0
        self._add_pool_objects()
        self._collect_entries()
        for spec in list(self.content.actions.values()) + self.extra_actions:
            self._compile_action(spec)
        self._compile_ephemeral()
        self._compile_use_on()
        self._compile_goal(goal)
        self._require_actions()

    def _static(self, cond: Dict[str, Any], t: Term) -> Alts:
        got = super()._static(cond, t)
        if got or not t.const:
            return got
        return super()._static(cond, Term(t.text, t.type))


def _args(text: str) -> List[str]:
    return text.strip("()").split()[1:]


def _kind_of(key: Dict[str, Any]) -> str:
    """静态条件说的是"某一类东西"：哪一类；不是就 ""。"""
    subs = key.get("of") or [key] if key.get("op") == "any" else [key]
    vals = {str(v).lower() for c in subs if c.get("op") == "prop_in" and c.get("prop") in ("item_kind", "archetype")
            for v in c.get("values") or []}
    vals |= {str(c.get("value")).lower() for c in subs if c.get("op") == "prop_eq" and c.get("prop") in ("item_kind", "archetype")}
    return vals.pop() if len(vals) == 1 else ""


class _Search:
    def __init__(self, comp: Compiler, snap: Snapshot, character: str) -> None:
        self.c, self.snap = comp, snap
        self.me = comp.by_name[character]
        self.until = time.perf_counter() + BUDGET
        self.truth: Dict[str, Set[Tuple[str, ...]]] = {}
        self.memo: Dict[Any, Found] = {}
        self.gives: Dict[Tuple[str, str], List[Tuple[Schema, str]]] = {}
        for s in comp.schemas:
            for e in s.eff:
                for way in e.gives():
                    text = e.text[5:-1].strip() if way == "-" else e.text
                    self.gives.setdefault((e.sym, way), []).append((s, text))
        self.free, self.via = self._reach(snap.location.get(character))

    # ----- 她走得到哪儿 -----

    def _reach(self, start: Optional[str]) -> Tuple[Set[str], Dict[str, List[str]]]:
        """(不开门就到得了的地方, {要开门才到得了的地方: 路上锁着的门})。穿过的门尽量少。"""
        open_: Dict[str, Set[str]] = {}
        for a, b in self.snap.edges.get("ADJACENT_TO", ()):
            open_.setdefault(a, set()).add(b)
        shut: Dict[str, List[Tuple[str, str]]] = {}
        for name, (label, props) in self.snap.objects.items():
            here, there = self.snap.location.get(name), str(props.get("connects_to") or "")
            if label == "Item" and props.get("locked") and here and there:
                shut.setdefault(here, []).append((there, name))
                shut.setdefault(there, []).append((here, name))
        doors: Dict[str, List[str]] = {start: []} if start else {}
        queue = deque(doors)
        while queue:
            at = queue.popleft()
            for nxt in open_.get(at, ()):
                if nxt not in doors or len(doors[nxt]) > len(doors[at]):
                    doors[nxt] = doors[at]
                    queue.appendleft(nxt)
            for nxt, door in shut.get(at, ()):
                if nxt not in doors or len(doors[nxt]) > len(doors[at]) + 1:
                    doors[nxt] = doors[at] + [door]
                    queue.append(nxt)
        return {p for p, d in doors.items() if not d}, {p: d for p, d in doors.items() if d}

    # ----- 现在成不成立 -----

    def _facts(self, pred: str) -> Set[Tuple[str, ...]]:
        if pred not in self.truth:
            self.truth[pred] = set(self.c._facts(pred)) if pred in self.c.preds else set()
        return self.truth[pred]

    def _value(self, text: str) -> float:
        text = text.strip()
        if not text.startswith("("):
            return float(text)
        f, oid = text.strip("()").split()
        try:
            return float(self.c.objs[oid].props.get(self.c.fluents[f][1]) or 0)
        except (TypeError, ValueError):
            return 0.0

    def holds(self, lit: Lit) -> bool:
        if lit.numeric:
            m = re.match(r"\(\s*(>=|<=|>|<|=)\s+(\([^()]*\)|\S+)\s+(\([^()]*\)|[^\s()]+)\s*\)", lit.text)
            if not m:
                return True
            a, b = self._value(m.group(2)), self._value(m.group(3))
            ok = {">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b, "=": a == b}[m.group(1)]
        elif lit.sym == "=":
            a, b = lit.args()
            ok = a == b
        else:
            ok = tuple(lit.args()) in self._facts(lit.sym)
        return ok != lit.neg

    # ----- 说成内容里的条件 -----

    def cond(self, lit: Lit) -> Optional[Dict[str, Any]]:
        """这条字面量说成条件；不是"让它变成那样"就行的（东西归谁、是什么）→ None。"""
        c = self.c
        if lit.numeric:
            m = re.match(r"\(\s*(>=|<=|>|<|=)\s+\((\S+) ([^()\s]+)\)\s+([^\s()]+)\s*\)", lit.text)
            op = {(">=", False): "prop_gte", ("<=", False): "prop_lte", ("=", False): "prop_eq"}.get(
                (m.group(1), lit.neg)) if m else None
            if not op:
                return None
            v = float(m.group(4))
            return self._prop(op, m.group(3), c.fluents[m.group(2)][1], int(v) if v == int(v) else v)
        args, src = lit.args(), c.facts.get(lit.sym) or ("",)
        if lit.sym == "has-item":
            if lit.neg or args[0] != self.me:
                return None
            o = c.objs[args[1]]
            kind = str(o.props.get("archetype") or o.props.get("item_kind") or "").lower()
            return {"op": "has_item", "person": c.objs[self.me].name, "item": f"kind:{kind}" if o.pool else o.name}
        if lit.sym == "located-at" and not lit.neg and args[0] == self.me:
            return {"op": "person_at", "person": c.objs[self.me].name, "location": c.objs[args[1]].name}
        if src[0] == "bool":
            return self._prop("prop_eq", args[0], src[1], not lit.neg)
        if src[0] == "sym":
            return self._prop("prop_neq" if lit.neg else "prop_eq", args[0], src[1], src[2])
        if src[0] == "static" and not lit.neg and src[1].get("op") in PROP_OPS:
            return self._prop(src[1]["op"], args[0], src[1].get("prop"), src[1].get("value"))
        return None

    def _prop(self, op: str, oid: str, prop: Any, value: Any) -> Optional[Dict[str, Any]]:
        o = self.c.objs[oid]
        if o.pool or prop in FIXED:
            return None
        return {"op": op, "entity": o.name, "label": {"item": "Item", "person": "Person"}.get(o.type, "Location"),
                "prop": prop, "value": value}

    # ----- 倒着推 -----

    def need(self, lit: Lit, path: Tuple[Any, ...]) -> Found:
        """让这条成立要缺什么。"""
        if self.holds(lit):
            return 0, []
        if time.perf_counter() > self.until:
            raise _TooLong
        key = (lit.text, lit.neg)
        if key in path or len(path) >= MAX_DEPTH:
            return None
        if key in self.memo:
            return self.memo[key]
        mine = self.cond(lit)
        best: Found = None
        if lit.sym == "located-at" and lit.args()[0] == self.me:
            best = self._go(self.c.objs[lit.args()[1]].name, path + (key,))
        else:
            for way in lit.needs() if lit.sym != "=" else ():
                for s, text in self.gives.get((lit.sym, way), ()):
                    bind = self._unify(s, text, lit)
                    got = self._pre(s, bind, path + (key,)) if bind is not None else None
                    if got is not None and (best is None or got[0] + 1 < best[0]):
                        best = got[0] + 1, got[1]
        if best is not None and mine is not None:
            best = best[0], [Lack(x.cond, x.above + [mine]) for x in best[1]]
        if best is None and mine is not None:
            best = ASSUME, [Lack(mine)]
        if best is not None or not path:  # 走不通可能只是绕回了来路：不记
            self.memo[key] = best
        return best

    def _go(self, place: str, path: Tuple[Any, ...]) -> Found:
        """走过去：路上锁着的门得是开着的。"""
        if place in self.free:
            return 1, []
        if place not in self.via:
            return None
        cost, lacks = 1, []
        for door in self.via[place]:
            got = self.need(self.c._bool_lit("locked", Term(self.c.by_name[door], "item", const=True)).negate(), path)
            if got is None:
                return None
            cost, lacks = cost + got[0], lacks + got[1]
        return cost, lacks

    def _unify(self, s: Schema, text: str, lit: Lit) -> Optional[Dict[str, str]]:
        if lit.numeric:
            m = re.match(r"\(\S+\s+\((\S+) ([^()\s]+)\)", text)
            want = re.match(r"\(\s*\S+\s+\((\S+) ([^()\s]+)\)", lit.text)
            if not m or not want:
                return None
            have, need = [m.group(2)], [want.group(2)]
        else:
            have, need = _args(text), lit.args()
        types, bind = dict(s.params), {}
        for a, b in zip(have, need):
            if not a.startswith("?"):
                if a != b:
                    return None
            elif bind.setdefault(a, b) != b or (b in self.c.objs and not self.c._fits(self.c.objs[b], types.get(a, "object"))):
                return None
        return bind

    def _pre(self, s: Schema, bind: Dict[str, str], path: Tuple[Any, ...]) -> Found:
        """这个动作的前提都成立要缺什么：参数怎么取最省就怎么取。"""
        types = dict(s.params)
        can: Dict[str, List[str]] = {}  # 参数 -> 按"是哪类东西"能取的
        kinds: Dict[str, str] = {}
        for var, typ in types.items():
            ids = {o.id for o in self.c.objs.values() if self.c._fits(o, typ)} if typ != "object" else set(self.c.objs)
            for l in s.pre:
                if l.neg or l.numeric or l.args() != [var]:
                    continue
                src = self.c.facts.get(l.sym) or ("",)
                if self.c._selective(l.sym) or src[0] in ("me", "unspawned") or self._fixed(src):
                    ids &= {f[0] for f in self._facts(l.sym)}
                if src[0] == "static":
                    kinds[var] = kinds.get(var) or _kind_of(src[1])
            if var in bind:
                if bind[var] not in ids:
                    return None
                continue
            can[var] = sorted(ids)
        mine = [l.args()[1] for l in s.pre if l.sym == "has-item" and not l.neg and l.args()[1].startswith("?")]
        lacks: List[Lack] = []
        gone: Set[str] = set()  # 她一样都不知道的那类东西：缺的就是它
        for var, ids in can.items():
            if ids:
                continue
            if var not in mine or not kinds.get(var):
                return None
            gone.add(var)
            lacks.append(self._some(kinds[var], sum(kinds.get(v) == kinds[var] for v in mine)))
        pre = [l for l in s.pre if not gone & set(re.findall(r"\?[\w-]+", l.text))]
        got = self._choose(pre, dict(bind), {v: ids for v, ids in can.items() if v not in gone}, kinds, mine, path)
        return None if got is None else (got[0] + ASSUME * len(lacks), got[1] + lacks)

    @staticmethod
    def _fixed(src: Tuple[Any, ...]) -> bool:
        return src[0] == "static" and not (src[1].get("op") in PROP_OPS and src[1].get("prop") not in FIXED)

    def _some(self, kind: str, n: int) -> Lack:
        cond = {"op": "has_item", "person": self.c.objs[self.me].name, "item": f"kind:{kind}"}
        return Lack(dict(cond, count=n) if n > 1 else cond)

    def _choose(self, pre: List[Lit], bind: Dict[str, str], can: Dict[str, List[str]], kinds: Dict[str, str],
                mine: List[str], path: Tuple[Any, ...]) -> Found:
        """挨个定参数：先看哪条前提眼下就有东西对得上，照它取。"""
        def left(l: Lit) -> List[str]:
            return [a for a in dict.fromkeys(re.findall(r"\?[\w-]+", l.text)) if a not in bind]

        open_vars = [v for v in can if v not in bind]
        if not open_vars:
            cost, out = 0, []
            for l in pre:
                text = re.sub(r"\?[\w-]+", lambda m: bind[m.group(0)], l.text)
                got = self.need(Lit(text, l.sym, l.neg, l.numeric), path)
                if got is None:
                    return None
                lacks = got[1]
                var = l.args()[1] if l.sym == "has-item" and not l.neg else ""
                if kinds.get(var) and len(lacks) == 1 and lacks[0].cond.get("op") == "has_item" and not lacks[0].above \
                        and got[0] == ASSUME:  # 哪一件都行：别说成非要那一件
                    lacks = [self._some(kinds[var], sum(kinds.get(v) == kinds[var] for v in mine))]
                cost, out = cost + got[0], out + lacks
            return cost, out
        pick: Optional[Tuple[int, str, List[str]]] = None
        for l in pre:
            free = left(l)
            if len(free) != 1 or l.neg or l.numeric or l.sym == "=" or len(l.args()) < 2:
                continue
            var, args = free[0], [bind.get(a, a) for a in l.args()]
            if args[0] == self.me and l.sym == "located-at":
                continue  # 她在哪不限定在哪做
            at = args.index(var)
            hit = sorted({f[at] for f in self._facts(l.sym) if len(f) == len(args)
                          and all(i == at or a == f[i] for i, a in enumerate(args))} & set(can[var]))
            if hit and (pick is None or len(hit) < pick[0]):
                more = [o for o in can[var] if o not in hit] if l.sym == "has-item" else []
                pick = len(hit), var, hit + more
        _, var, options = pick or min(((len(can[v]), v, can[v]) for v in open_vars), key=lambda x: x[:2])
        best: Found = None
        for oid in options[:OPTIONS]:
            got = self._choose(pre, dict(bind, **{var: oid}), can, kinds, mine, path)
            if got is not None and (best is None or got[0] < best[0]):
                best = got
                if best[0] == 0:
                    break
        return best


def _same(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    drop = ("label", "count", "base")
    return {k: v for k, v in a.items() if k not in drop} == {k: v for k, v in b.items() if k not in drop}


def explain(snap: Snapshot, character: str, goal: Any, *, overrides: Optional[Dict[str, Any]] = None,
            content=None) -> List[Lack]:
    """这个目标做不成，缺的是哪几条前提；说不出比目标本身更多的就是 []。"""
    from content import get_content

    conds = [{k: character if v in ("@self", "@actor") else v for k, v in c.items()} for c in _as_goal(goal)]
    cfg = load_config(overrides)
    comp = _Open(mark_theirs(snap, character, cfg.usable_from), character, cfg, content or get_content())
    try:
        comp.compile(conds)
        search = _Search(comp, snap, character)
        found = [got for got in (search._pre(g, {}, ()) for g in comp.goals) if got is not None]
    except (ValueError, _TooLong):
        return []
    out: List[Lack] = []
    for lack in min(found, key=lambda x: x[0])[1] if found else []:
        if any(_same(lack.cond, c) for c in conds) or any(_same(lack.cond, x.cond) for x in out):
            continue
        out.append(Lack(lack.cond, [a for a in lack.above if not any(_same(a, c) for c in conds)]))
    return out


def text(cond: Dict[str, Any]) -> str:
    """一条条件说成短语："LibraryDoor not locked"、"2 kale"、"Mill power at least 3"。"""
    op = cond.get("op")
    if op == "has_item":
        item, n = str(cond.get("item") or ""), int(cond.get("count") or 1)
        what = item[5:].replace("_", " ") if item.lower().startswith("kind:") else item
        return f"{n} {what}" if n > 1 else what
    if op == "person_at":
        return f"a way to {cond.get('location')}"
    prop, v = str(cond.get("prop") or "").replace("_", " "), cond.get("value")
    if isinstance(v, bool):
        return f"{cond.get('entity')} {'' if v == (op == 'prop_eq') else 'not '}{prop}"
    word = {"prop_eq": "to be", "prop_neq": "not to be", "prop_gte": "at least", "prop_lte": "at most"}.get(str(op), "")
    return f"{cond.get('entity')} {prop} {word} {v}"
