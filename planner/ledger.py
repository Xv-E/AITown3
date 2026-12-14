"""得失：一个计划让她多了 / 少了什么，按价格算。规划的代价（hierarchy.py）和事后算账都用这里。

只算她自己的东西：开头就在她手上、做完不在了的是"失去"（交出去、用掉、卖掉、放下），
做完多出来的是"得到"。路上捡起来又用掉的（田里的甘蓝做成汤）两边都不算：世界里没主的东西不要钱。
钱（钞票）不在这里算：主规划不带钱，花多少、挣多少由 agent/money.py 按计划里的买卖算（cash_out / cash_in）。

    led = trace(compiled.compiler, raw_plan, "Ada")   # 编译器的 schema + 求解器给的原始计划
    led.net, led.text()
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

CASH = "cash"  # 钞票的 item_kind：不在物品里算（见 agent/money.py）


def value(props: Optional[Dict[str, Any]]) -> float:
    """一件东西值多少：市场规则设的 price，还没有就按 value（同 money.price_of）。"""
    props = props or {}
    try:
        return float(props.get("price") or props.get("value") or 0)
    except (TypeError, ValueError):
        return 0.0


def _atom(text: str) -> Tuple[bool, str, List[str]]:
    t = text.strip()
    neg = t.startswith("(not ")
    if neg:
        t = t[5:-1].strip()
    parts = t.strip("()").split()
    return neg, (parts[0] if parts else ""), parts[1:]


def outflow(effects: Iterable[Any], me: str) -> List[str]:
    """一个动作让她交出 / 用掉的东西（效果里 (not (has-item <她> X))，同一个动作又没还给她）：X 的写法（变量或常量）。"""
    gone, back = [], set()
    for e in effects:
        neg, sym, args = _atom(getattr(e, "text", e))
        if sym != "has-item" or len(args) < 2 or args[0] != me:
            continue
        if neg:
            gone.append(args[1])
        else:
            back.add(args[1])
    return [x for x in dict.fromkeys(gone) if x not in back]


def owned_at_start(comp: Any, character: str) -> Set[str]:
    """开头就在她手上的物品（编译器的对象 id），钞票除外。"""
    holder = getattr(comp.snap, "holder", {}) or {}
    return {oid for oid, o in comp.objs.items()
            if o.type == "item" and holder.get(o.name) == character and (o.props or {}).get("item_kind") != CASH}


@dataclass
class Ledger:
    gained: Dict[str, float] = field(default_factory=dict)  # 多出来的东西 -> 值多少
    lost: Dict[str, float] = field(default_factory=dict)  # 少了的东西 -> 值多少
    steps: int = 0  # 游戏里要做几步（走路也算）
    cash_in: float = 0.0
    cash_out: float = 0.0

    @property
    def gain(self) -> float:
        return sum(self.gained.values()) + self.cash_in

    @property
    def loss(self) -> float:
        return sum(self.lost.values()) + self.cash_out

    @property
    def net(self) -> float:
        return self.gain - self.loss

    def text(self) -> str:
        parts = []
        if self.cash_out or self.lost:
            spent = [f"{self.cash_out:g} cash"] if self.cash_out else []
            spent += [f"{n} (worth {v:g})" for n, v in self.lost.items()]
            parts.append("costs you " + ", ".join(spent))
        if self.cash_in or self.gained:
            got = [f"{self.cash_in:g} cash"] if self.cash_in else []
            got += [f"{n} (worth {v:g})" for n, v in self.gained.items()]
            parts.append("gets you " + ", ".join(got))
        parts.append(f"{self.steps} steps")
        return "; ".join(parts)

    def as_dict(self) -> Dict[str, Any]:
        return {"gained": dict(self.gained), "lost": dict(self.lost), "steps": self.steps,
                "cash_in": self.cash_in, "cash_out": self.cash_out, "net": self.net}


def _label(o: Any) -> str:
    if o.pool:
        return str((o.props or {}).get("archetype") or o.pool)
    return o.name


def trace(comp: Any, raw_plan: List[Tuple[str, List[str]]], character: str) -> Ledger:
    """沿着原始计划（schema 名 + 对象 id）走一遍她手上的东西：开头有、最后没了 = 失去；开头没有、最后有 = 得到。"""
    me = comp.by_name.get(character, character)
    by_name = {s.name.lower(): s for s in comp.all_schemas()}
    start = owned_at_start(comp, character)
    held = set(start)
    steps = 0
    for name, args in raw_plan or []:
        s = by_name.get(str(name).lower())
        if s is None or s.goal:
            continue
        steps += 1
        bind: Dict[str, str] = {}
        for (var, _), arg in zip(dict.fromkeys(s.params), args):
            bind.setdefault(var, str(arg))
        for e in s.eff:
            neg, sym, eargs = _atom(e.text)
            if sym != "has-item" or len(eargs) < 2 or eargs[0] != me:
                continue
            x = bind.get(eargs[1], eargs[1])
            x = next((oid for oid in comp.objs if oid.lower() == x.lower()), x)
            (held.discard if neg else held.add)(x)
    led = Ledger(steps=steps)
    for oid in sorted(start - held):
        o = comp.objs.get(oid)
        if o is not None:
            led.lost[_label(o)] = led.lost.get(_label(o), 0.0) + value(o.props)
    for oid in sorted(held - start):
        o = comp.objs.get(oid)
        if o is not None and (o.props or {}).get("item_kind") != CASH:
            led.gained[_label(o)] = led.gained.get(_label(o), 0.0) + value(o.props)
    return led
