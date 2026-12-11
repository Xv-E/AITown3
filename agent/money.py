"""钱：世界里一张张的钞票（item_kind = cash），谁手上有几张就是有多少钱。
付钱、查钱、发钱只走这里：have(world, 谁)、pay(world, 谁, 给谁, 几张)、mint(world, 谁, 几张)。
动作里写 {"op": "money_gte", "person": "@c", "value": "@i.price"} 和 {"op": "pay", "from": .., "to": .., "amount": ..}。

钱在规划里单独处理：主规划不管钱从哪来，只把要花的算出来；不够再单独挑挣钱的办法。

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

MONEY = "coins"  # 旧存档里人身上的钱数（只在 migrate 里换成钞票）
KIND = "cash"  # 钱：item_kind = cash 的物品，一张一块；所有付钱、查钱都走下面的 have / pay / mint
LEGACY_KINDS = ("coin",)  # 旧的铜板：migrate 时改成钞票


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
    """(花钱的, 挣钱的)：效果里有 pay、本人（第一个参数）付出 / 收到钞票的动作。"""
    spend: Dict[str, MoneyAction] = {}
    earn: Dict[str, MoneyAction] = {}
    for spec in (getattr(content, "actions", None) or {}).values():
        params = [str(p.get("name")) for p in spec.get("params") or []]
        if not params:
            continue
        actor = f"@{params[0]}"
        for e in spec.get("effects") or []:
            if e.get("op") != "pay" or actor not in (e.get("from"), e.get("to")):
                continue
            delta = e.get("amount")
            scale = abs(float(e.get("scale", 1) or 1)) * (-1 if e.get("from") == actor else 1)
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


def with_cash_counts(snap: Any) -> Any:
    """规划用：每个人手上几张钞票写成快照里的 coins（只在规划里用，不写回世界）。
    主规划把 coins 去掉不管；钱不够时带上钱再求一次，规划器就按这个数排"先挣后花"。"""
    counts: Dict[str, int] = {}
    for i, h in snap.holder.items():
        if ((snap.objects.get(i) or ("", {}))[1] or {}).get("item_kind") == KIND:
            counts[h] = counts.get(h, 0) + 1
    for name, (label, props) in list(snap.objects.items()):
        if label == "Person":
            snap.objects[name] = (label, {**(props or {}), MONEY: counts.get(name, 0)})
    return snap


def about_money(conditions: Iterable[Dict[str, Any]]) -> bool:
    """目标本身就是钱（攒够多少张钞票）：不拆出去。"""
    return any(str(c.get("prop") or "") == MONEY or KIND in [str(k) for k in _kinds(c.get("kind"))]
               for c in conditions or ())


def _kinds(raw: Any) -> List[Any]:
    return raw if isinstance(raw, list) else ([raw] if raw else [])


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
    """快照里 who 手上几张钞票。"""
    return float(sum(1 for i, h in snap.holder.items()
                     if h == who and ((snap.objects.get(i) or ("", {}))[1] or {}).get("item_kind") == KIND))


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
    held = sorted(i for i, h in snap.holder.items() if h == who and i not in reserved
                  and ((snap.objects.get(i) or ("", {}))[1] or {}).get("item_kind") != KIND)  # 钱不拿去卖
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
                             "reason": f"{r['poster']} pays {pay} cash for it"}})
    return out


def paid_requests(world: Any, who: str) -> List[str]:
    return [j["text"] for j in paid_jobs(world, who)]


def short_text(b: Budget, hints: List[str]) -> str:
    out = f"you're short {b.need:g} cash (this costs {b.spend:g}, you have {b.have:g})"
    if hints:
        out += "; ways to earn you know of: " + "; ".join(hints[:3])
    return out


# ---------- 钞票：查钱、付钱、发钱 ----------

def text(n: Any) -> str:
    """钱数怎么写给人看。"""
    return f"{int(n or 0)} cash"


def fold(pairs: Iterable[Tuple[str, Any]]) -> List[str]:
    """(名字, item_kind) 列成清单：钞票不一张张列，合成一项 "N cash"。"""
    names, cash = [], 0
    for name, kind in pairs:
        if str(kind or "") == KIND:
            cash += 1
        elif name:
            names.append(str(name))
    return names + ([text(cash)] if cash else [])


def have(world: Any, who: str) -> int:
    """who 手上几张钞票。"""
    rows = world.run_query(
        "MATCH (:Person {name: $w})-[:HAS_ITEM]->(i:Item {item_kind: $k}) RETURN count(i) AS n", w=who, k=KIND,
    ) or []
    return int(rows[0].get("n") or 0) if rows else 0


def pay(world: Any, frm: str, to: str, n: Any) -> int:
    """frm 给 to 至多 n 张钞票（手上不够就给有的那些）；返回给了几张。"""
    try:
        n = int(math.floor(float(n or 0)))
    except (TypeError, ValueError):
        return 0
    if n <= 0 or not frm or not to or frm == to:
        return 0
    rows = world.run_query(
        """
        MATCH (a:Person {name: $f})-[h:HAS_ITEM]->(i:Item {item_kind: $k})
        WITH h, i ORDER BY i.name LIMIT $n
        MATCH (b:Person {name: $t})
        DELETE h
        MERGE (b)-[:HAS_ITEM]->(i)
        RETURN count(i) AS n
        """,
        f=frm, t=to, k=KIND, n=n,
    ) or []
    return int(rows[0].get("n") or 0) if rows else 0


def _cash_props() -> Dict[str, Any]:
    import json

    try:
        from content import apply_archetype

        spec = apply_archetype({"archetype": KIND})
    except Exception:  # noqa: BLE001
        spec = {}
    props: Dict[str, Any] = {"item_kind": KIND, "archetype": KIND, "portable": True,
                             "value": int(spec.get("value") or 1)}
    if spec.get("description"):
        props["description"] = str(spec["description"])
    for key in ("effects_on", "accepts_from"):
        if spec.get(key) is not None:
            raw = spec[key]
            props[key] = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    return props


def _fresh_names(world: Any, n: int) -> List[str]:
    rows = world.run_query(
        "MATCH (i:Item) WHERE i.name = 'Cash' OR i.name STARTS WITH 'Cash_' RETURN i.name AS name",
    ) or []
    taken = {str(r.get("name")) for r in rows}
    out: List[str] = []
    k = 1
    while len(out) < n:
        name = "Cash" if k == 1 else f"Cash_{k}"
        if name not in taken:
            out.append(name)
        k += 1
    return out


def mint(world: Any, who: str, n: Any) -> int:
    """凭空给 who n 张钞票（建世界时的起始钱、旧存档换算）。平时付钱用 pay，钱不会凭空多出来。"""
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return 0
    if n <= 0 or not who:
        return 0
    world.run_query(
        """
        MATCH (p:Person {name: $w})
        UNWIND $names AS nm
        CREATE (i:Item {name: nm})
        SET i += $props
        CREATE (p)-[:HAS_ITEM]->(i)
        """,
        w=who, names=_fresh_names(world, n), props=_cash_props(),
    )
    return n


def migrate(world: Any) -> Dict[str, int]:
    """旧存档：铜板物品改成钞票；人身上的 coins 数换成同样多张钞票，coins 属性去掉。可以反复调用。"""
    rows = world.run_query(
        "MATCH (i:Item) WHERE i.item_kind IN $old SET i.item_kind = $k, i.archetype = $k RETURN count(i) AS n",
        old=list(LEGACY_KINDS), k=KIND,
    ) or []
    coins = int(rows[0].get("n") or 0) if rows else 0
    people = world.run_query(
        "MATCH (p:Person) WHERE p.coins IS NOT NULL RETURN p.name AS name, p.coins AS c",
    ) or []
    minted = 0
    for r in people:
        try:
            n = int(math.floor(float(r.get("c") or 0)))
        except (TypeError, ValueError):
            n = 0
        minted += mint(world, str(r["name"]), n)
        world.run_query("MATCH (p:Person {name: $w}) REMOVE p.coins", w=str(r["name"]))
    return {"coins_items": coins, "people": len(people), "minted": minted}
