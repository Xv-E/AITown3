"""钱在规划里单独处理：主规划不管钱从哪来，只把要花的算出来；不够再单独挑挣钱的办法。

为什么：卖东西能卖"任何有价的东西"，钱一进主规划，相关性剪枝就失效（几乎什么都能做来卖），
问题也变成数值的。钱又是可以互相替代的：主规划只要知道花多少、手上多少。

    acts = money_actions(content)           # 哪些动作花钱 / 挣钱（从内容数据认，不写死 buy / sell）
    overrides = main_overrides(acts, base)   # 主规划：去掉 coins、排除挣钱的动作
    b = budget(plan, snap, "Ada", acts)      # 算账：花多少、有多少、差多少
    picked = choose(earning_options(snap, "Ada", acts, reserved), b.need)   # 差的从哪来

挣钱的办法 = 任何让本人 coins 增加的内容动作：卖东西（按那件东西的价格）、
或者不带东西、每次挣固定数目的（打零工、卖艺……可以做好几次）。
有偿的委托（委托板）另算：做那件事要另外规划，这一版只当线索告诉她（paid_requests）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

MONEY = "coins"


@dataclass
class MoneyAction:
    name: str
    params: List[str]  # 参数名（按顺序；第一个是本人）
    item: str = ""  # 按哪件东西的价格算（"@i.price" 里的 i）；空 = 固定数目
    scale: float = 1.0  # 价格的几倍（卖：0.5；买：-1）
    fixed: float = 0.0  # 不按价格时每次多少
    others: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # 别的人参数 -> 他得满足的属性（trader = true）

    def amount(self, price: float) -> float:
        return (price * self.scale) if self.item else self.fixed


def money_actions(content: Any) -> Tuple[Dict[str, MoneyAction], Dict[str, MoneyAction]]:
    """(花钱的, 挣钱的)：效果里改了本人（第一个参数）coins 的动作。"""
    spend: Dict[str, MoneyAction] = {}
    earn: Dict[str, MoneyAction] = {}
    for spec in (getattr(content, "actions", None) or {}).values():
        params = [str(p.get("name")) for p in spec.get("params") or []]
        if not params:
            continue
        actor = f"@{params[0]}"
        for e in spec.get("effects") or []:
            if e.get("op") != "add_prop" or e.get("prop") != MONEY or e.get("entity") != actor:
                continue
            delta = e.get("delta")
            scale = float(e.get("scale", 1) or 1)
            act = MoneyAction(str(spec["name"]), params)
            if isinstance(delta, str) and delta.startswith("@") and delta.endswith(".price"):
                act.item, act.scale = delta[1:-len(".price")], scale
                sign = scale
            else:
                try:
                    act.fixed = float(delta) * scale
                except (TypeError, ValueError):
                    continue
                sign = act.fixed
            for p in spec.get("params") or []:
                if p.get("type") == "Person" and str(p.get("name")) != params[0]:
                    need = {r["prop"]: r.get("value") for r in spec.get("requires") or []
                            if r.get("op") == "prop_eq" and r.get("entity") == f"@{p['name']}"}
                    act.others[str(p["name"])] = need
            if sign < 0:
                spend[act.name] = act
            elif sign > 0:
                earn[act.name] = act
    return spend, earn


def about_money(conditions: Iterable[Dict[str, Any]]) -> bool:
    """目标本身就是钱（攒够多少）：不拆出去。"""
    return any(str(c.get("prop") or "") == MONEY for c in conditions or ())


def main_overrides(earn: Dict[str, MoneyAction], base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """主规划：coins 不参与，挣钱的动作不进来（相关性剪枝就不会被"什么都能卖"撑大）。"""
    from compiler import load_config

    cfg = load_config(base)
    return {
        **(base or {}),
        "exclude_actions": sorted(cfg.exclude_actions | set(earn)),
        "drop_props": sorted(cfg.drop_props | {MONEY}),
    }


def price_of(props: Optional[Dict[str, Any]]) -> float:
    """价格：市场规则设的 price，还没有就按 value（界面上也这么估）。"""
    props = props or {}
    try:
        return float(props.get("price") or props.get("value") or 0)
    except (TypeError, ValueError):
        return 0.0


def coins_of(snap: Any, who: str) -> float:
    props = (snap.objects.get(who) or ("", {}))[1] or {}
    try:
        return float(props.get(MONEY) or 0)
    except (TypeError, ValueError):
        return 0.0


@dataclass
class Budget:
    spend: float
    have: float

    @property
    def need(self) -> float:
        return max(0.0, self.spend - self.have)


def budget(plan: List[Tuple[str, List[str]]], snap: Any, who: str, spend: Dict[str, MoneyAction]) -> Budget:
    """计划里要花的钱（按那件东西的价格）和手上的钱。"""
    total = 0.0
    for name, args in plan:
        act = spend.get(name)
        if act is None:
            continue
        if act.item:
            i = act.params.index(act.item)
            item = args[i] if i < len(args) else ""
            total += abs(act.amount(price_of((snap.objects.get(item) or ("", {}))[1])))
        else:
            total += abs(act.fixed)
    return Budget(total, coins_of(snap, who))


@dataclass
class Option:
    action: str
    amount: float  # 一次挣多少
    cost: float  # 估计要花的力气（走过去的跳数 + 1）
    item: str = ""  # 卖哪件（固定数目的为空）
    repeat: bool = False  # 能不能做好几次

    def label(self) -> str:
        what = f" {self.item}" if self.item else ""
        return f"{self.action}{what} (+{self.amount:g})"


def _hops(snap: Any, start: Optional[str]) -> Dict[str, int]:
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


def earning_options(snap: Any, who: str, earn: Dict[str, MoneyAction],
                    reserved: Iterable[str] = ()) -> List[Option]:
    """她知道的挣钱办法：手上不用留着的东西卖给知道的人，或者固定挣钱的动作。按她的快照（信念）。"""
    reserved = set(reserved)
    hops = _hops(snap, snap.location.get(who))
    held = sorted(i for i, h in snap.holder.items() if h == who and i not in reserved)
    out: List[Option] = []
    for act in earn.values():
        reach = 0
        for need in act.others.values():
            near = [hops[snap.location[p]] for p, (label, props) in snap.objects.items()
                    if label == "Person" and p != who and p in snap.location and snap.location[p] in hops
                    and all((props or {}).get(k) == v for k, v in need.items())]
            if not near:
                reach = -1
                break
            reach = max(reach, min(near))
        if reach < 0:
            continue  # 没有她知道、又走得到的买家 / 雇主
        if act.item:
            for i in held:
                amount = act.amount(price_of(snap.objects[i][1]))
                if amount > 0:
                    out.append(Option(act.name, amount, reach + 1, item=i))
        elif act.fixed > 0:
            out.append(Option(act.name, act.fixed, reach + 1, repeat=True))
    return out


def choose(options: List[Option], need: float) -> Optional[List[Option]]:
    """凑够 need：先挑每块钱最省力的；能做好几次的按需要做几次。凑不够返回 None。"""
    if need <= 0:
        return []
    picked: List[Option] = []
    got = 0.0
    for o in sorted(options, key=lambda o: (o.cost / o.amount, -o.amount, o.item)):
        times = math.ceil((need - got) / o.amount) if o.repeat else 1
        picked += [o] * times
        got += o.amount * times
        if got >= need:
            return picked
    return None


def paid_jobs(world: Any, who: str) -> List[Dict[str, Any]]:
    """委托板上别人挂的、给钱的委托，报酬高的在前：做完拿钱也是挣钱的门路。
    带着去做它的目标（goal，原因里写着给多少），缺口的 next 就是这些，游戏循环可以直接接下来。"""
    try:
        from job_board import open_requests

        reqs = open_requests(world, exclude=who)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in sorted(reqs, key=lambda r: -int(r.get("reward") or 0)):
        pay = int(r.get("reward") or 0)
        if pay <= 0:
            continue
        out.append({"poster": r["poster"], "kind": r["kind"], "reward": pay,
                    "text": f"{r['poster']} pays {pay} for {r['kind']}",
                    "goal": {"goal": "Fulfil request", "target_entity": r["poster"], "args": [f"kind:{r['kind']}"],
                             "reason": f"{r['poster']} pays {pay} coins for it"}})
    return out


def paid_requests(world: Any, who: str) -> List[str]:
    return [j["text"] for j in paid_jobs(world, who)]


def short_text(b: Budget, hints: List[str]) -> str:
    out = f"you're short {b.need:g} coins (this costs {b.spend:g}, you have {b.have:g})"
    if hints:
        out += "; ways to earn you know of: " + "; ".join(hints[:3])
    return out
