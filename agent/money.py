"""钱：世界里的钞票（item_kind = cash），谁手上有几张就是有多少钱。
每个人 / 地方的钞票是一叠：一个节点，count = 几张（agent/stacks.py）；旧存档一张一个节点的 migrate 时合成一叠。
付钱、查钱、发钱只走这里：have(world, 谁)、pay(world, 谁, 给谁, 几张)、mint(world, 谁, 几张)。
动作里写 {"op": "money_gte", "person": "@c", "value": "@i.price"} 和 {"op": "pay", "from": .., "to": .., "amount": ..}。

钱在规划里单独处理：主规划不管钱从哪来，只把要花的算出来；不够再单独挑挣钱的办法。

为什么：卖东西能卖"任何有价的东西"，钱一进主规划，相关性剪枝就失效（几乎什么都能做来卖），
问题也变成数值的。钱又是可以互相替代的：主规划只要知道花多少、手上多少。

    acts = money_actions(content)           # 哪些动作花钱 / 挣钱（从内容数据认，不写死 buy / sell）
    overrides = main_overrides(acts, base)   # 主规划：去掉 coins、排除挣钱的动作
    b = budget(plan, snap, "Ada", acts)      # 算账：花多少、有多少、差多少
    picked = choose(earning_options(snap, "Ada", acts, reserved), b.need)   # 差的从哪来

挣钱的办法 = 任何让本人 coins 增加的内容动作：不带东西、每次挣固定数目的（打零工、卖艺……可以做好几次）；
或者规则说她能做、她收钱的交易（卖东西给商人：contract_types.planning_deals 翻译的 deal--sell--…，earning_deals）。
计划里的交易还原成 deal 动作，它的 cash 参数就是她这一笔净付多少（负的是收钱）。
有偿的委托（委托板）另算：做那件事要另外规划，这一版只当线索告诉她（paid_requests）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

MONEY = "coins"  # 旧存档里人身上的钱数（只在 migrate 里换成钞票）
KIND = "cash"  # 钱：item_kind = cash 的物品，一张一块；所有付钱、查钱都走下面的 have / pay / mint
BASE_NAME = "Cash"  # 一叠钞票的节点名：Cash、Cash_2……（每个持有者一叠，数量在 count 上，见 agent/stacks.py）
LEGACY_KINDS = ("coin",)  # 旧的铜板：migrate 时改成钞票


@dataclass
class MoneyAction:
    name: str
    params: List[str]  # 参数名（按顺序；第一个是本人）
    item: str = ""  # 按哪件东西的价格算（"@i.price" 里的 i）；空 = 固定数目
    scale: float = 1.0  # 价格的几倍（卖：0.5；买：-1）
    fixed: float = 0.0  # 不按价格时每次多少
    others: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # 别的人参数 -> 他得满足的属性（trader = true）
    cash_arg: int = -1  # 计划里这一步的第几个参数就是她净付多少（deal 动作；负的是收钱）
    quoted: bool = False  # 托人（ask_help）：付多少是规划时问好的价（asking.quoted）
    at: str = ""  # 交易：要到哪去做（挣钱的交易）
    gives: str = ""  # 交易：她交出去的那件（卖的东西）

    def amount(self, price: float) -> float:
        return (price * self.scale) if self.item else self.fixed


def money_actions(content: Any) -> Tuple[Dict[str, MoneyAction], Dict[str, MoneyAction]]:
    """(花钱的, 挣钱的)：效果里有 pay、本人（第一个参数）付出 / 收到钞票的动作。"""
    from asking import ASK
    from contract_types import DEAL

    spend: Dict[str, MoneyAction] = {}
    earn: Dict[str, MoneyAction] = {}
    for spec in (getattr(content, "actions", None) or {}).values():
        params = [str(p.get("name")) for p in spec.get("params") or []]
        if not params:
            continue
        if spec.get("name") == DEAL and "cash" in params:
            # 规划出来的交易（contract_types.planning_deals）：这一步她净付多少写在 cash 参数里
            spend[DEAL] = MoneyAction(DEAL, params, cash_arg=params.index("cash"))
            continue
        if spec.get("name") == ASK:
            spend[ASK] = MoneyAction(ASK, params, cash_arg=len(params) - 1, quoted=True)
            continue
        actor = f"@{params[0]}"
        # 合约（买、卖、点菜）不在这里认：规划用规则翻译的交易，钱数在计划那一步的 cash 参数里
        effects = [e for e in spec.get("effects") or [] if e.get("op") != "contract"]
        for e in effects:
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
    from stacks import count_of

    counts: Dict[str, int] = {}
    for i, h in snap.holder.items():
        props = (snap.objects.get(i) or ("", {}))[1] or {}
        if props.get("item_kind") == KIND:
            counts[h] = counts.get(h, 0) + count_of(props)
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
    from stacks import count_of

    return float(sum(count_of((snap.objects.get(i) or ("", {}))[1]) for i, h in snap.holder.items()
                     if h == who and ((snap.objects.get(i) or ("", {}))[1] or {}).get("item_kind") == KIND))


@dataclass
class Budget:
    spend: float
    have: float

    @property
    def need(self) -> float:
        return max(0.0, self.spend - self.have)


def earning_deals(deals: Iterable[Dict[str, Any]]) -> Dict[str, MoneyAction]:
    """规划动作里她收钱的交易（contract_types.deal_spec，"deal" 的 net < 0）→ 挣钱的办法（按动作名）。"""
    out: Dict[str, MoneyAction] = {}
    for spec in deals:
        d = spec.get("deal") if isinstance(spec, dict) else None
        if isinstance(d, dict) and float(d.get("net") or 0) < 0:
            out[str(spec["name"])] = MoneyAction(str(spec["name"]), ["c"], fixed=-float(d["net"]),
                                                 at=str(d.get("at") or ""), gives=str(d.get("gives") or ""))
    return out


def _cash_arg(act: MoneyAction, args: List[str]) -> float:
    if act.quoted:
        from asking import quoted

        return quoted(args)
    try:
        return float(args[act.cash_arg])
    except (IndexError, TypeError, ValueError):
        return 0.0


def _amount(act: MoneyAction, args: List[str], snap: Any) -> float:
    if act.cash_arg >= 0:
        return abs(_cash_arg(act, args))
    if act.item:
        i = act.params.index(act.item)
        item = args[i] if i < len(args) else ""
        return abs(act.amount(price_of((snap.objects.get(item) or ("", {}))[1])))
    return abs(act.fixed)


def cash_flow(plan: List[Tuple[str, List[str]]], snap: Any, spend: Dict[str, MoneyAction],
              earn: Optional[Dict[str, MoneyAction]] = None) -> Tuple[float, float]:
    """计划里本人付出去、收进来的钱（按那件东西的价格；交易按那一步写的净付）：(出, 进)。"""
    out = got = 0.0
    for n, args in plan:
        act = spend.get(n)
        if act is not None and act.cash_arg >= 0:
            v = _cash_arg(act, list(args))
            out, got = out + max(v, 0.0), got + max(-v, 0.0)
        elif act is not None:
            out += _amount(act, list(args), snap)
        if n in (earn or {}):
            got += _amount(earn[n], list(args), snap)
    return out, got


def budget(plan: List[Tuple[str, List[str]]], snap: Any, who: str, spend: Dict[str, MoneyAction]) -> Budget:
    """计划里要花的钱（按那件东西的价格）和手上的钱。"""
    return Budget(cash_flow(plan, snap, spend)[0], coins_of(snap, who))


def settle_ledger(led: Any, plan: List[Tuple[str, List[str]]], snap: Any,
                  spend: Dict[str, MoneyAction], earn: Optional[Dict[str, MoneyAction]] = None) -> Any:
    """规划器给的得失（planner/ledger.py，只有东西）补上计划里的钱：付出去的、卖东西收进来的。"""
    if led is not None:
        led.cash_out, led.cash_in = cash_flow(plan, snap, spend, earn)
    return led


@dataclass
class Option:
    action: str
    amount: float  # 一次挣多少
    cost: float  # 估计的代价：走过去的跳数 + 1，卖东西再加那件东西本身的价值 × coin_weight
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
                    reserved: Iterable[str] = (), coin_weight: float = 1.0) -> List[Option]:
    """她知道的挣钱办法：手上不用留着的东西卖给知道的人，或者固定挣钱的动作。按她的快照（信念）。
    代价跟规划的一样算（planner/ledger.py）：路程，加上交出去的自己的东西值多少（卖了就没了）。"""
    reserved = set(reserved)
    hops = _hops(snap, snap.location.get(who))
    held = sorted(i for i, h in snap.holder.items() if h == who and i not in reserved
                  and ((snap.objects.get(i) or ("", {}))[1] or {}).get("item_kind") != KIND)  # 钱不拿去卖
    out: List[Option] = []
    for act in earn.values():
        if act.gives or act.at:  # 交易（卖东西给商人）：到那里去，交出那一件
            if act.gives and act.gives not in held:
                continue
            reach = hops.get(act.at, -1) if act.at else 0
            if reach < 0:
                continue
            worth = price_of((snap.objects.get(act.gives) or ("", {}))[1]) if act.gives else 0.0
            out.append(Option(act.name, act.fixed, reach + 1 + worth * coin_weight, item=act.gives))
            continue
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
                worth = price_of(snap.objects[i][1])
                amount = act.amount(worth)
                if amount > 0:
                    out.append(Option(act.name, amount, reach + 1 + worth * coin_weight, item=i))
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
    """委托板上别人挂的、给钱的委托，实付高的在前：做完拿钱也是挣钱的门路。
    报酬是挂的时候说好的，付的时候只能付他手上有的：pay = min(说好的, 他现在有的)，付不出的不列。
    带着去做它的目标（goal，原因里写着给多少；reward = pay，game_loop 拿去跟计划的得失比），
    缺口的 next 就是这些，游戏循环可以直接接下来。"""
    try:
        from job_board import open_requests

        reqs = [r for r in open_requests(world, exclude=who) if r.get("taker") in ("", None, who)]
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in reqs:
        promised = int(r.get("reward") or 0)
        try:
            pay = min(promised, have(world, r["poster"]))
        except Exception:  # noqa: BLE001
            pay = promised
        if pay <= 0:
            continue
        short = f" (promised {promised}, has only {pay})" if pay < promised else ""
        out.append({"poster": r["poster"], "kind": r["kind"], "reward": pay, "promised": promised,
                    "text": f"{r['poster']} pays {pay} for {r['kind']}{short}",
                    "goal": {"goal": "Fulfil request", "target_entity": r["poster"], "args": [f"kind:{r['kind']}"],
                             "reward": pay, "reason": f"{r['poster']} pays {pay} cash for it"}})
    out.sort(key=lambda j: -j["reward"])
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


def fold(pairs: Iterable[Tuple[Any, ...]]) -> List[str]:
    """(名字, item_kind[, 几张]) 列成清单：钞票不一张张列，合成一项 "N cash"（一叠按 count 算）。"""
    names, cash = [], 0
    for pair in pairs:
        name, kind = pair[0], pair[1]
        if str(kind or "") == KIND:
            cash += int(pair[2]) if len(pair) > 2 and pair[2] is not None else 1
        elif name:
            names.append(str(name))
    return names + ([text(cash)] if cash else [])


def have(world: Any, who: str) -> int:
    """who 手上几张钞票（那一叠的 count；旧存档一张一个节点也照数）。"""
    import stacks

    return stacks.held(world, who, KIND)


def pay(world: Any, frm: str, to: str, n: Any) -> int:
    """frm 给 to 至多 n 张钞票（手上不够就给有的那些）；返回给了几张。
    一条查询做完：frm 那叠减掉、to 那叠加上（没有就新建），减到 0 的那叠删掉。"""
    import stacks

    try:
        n = int(math.floor(float(n or 0)))
    except (TypeError, ValueError):
        return 0
    if n <= 0 or not frm or not to or frm == to:
        return 0
    return stacks.move_units(world, frm, to, KIND, n, base=BASE_NAME)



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


def hold(world: Any, who: str, n: Any) -> int:
    """押出 who 的 n 张钞票（约定成交时，agent/deals.py）：从她那叠里拿走，记在约定上，办成了放给对方、没办成退回。
    返回押了几张（她有多少押多少；成交前已查过够不够）。"""
    import stacks

    try:
        n = int(math.floor(float(n or 0)))
    except (TypeError, ValueError):
        return 0
    if n <= 0 or not who:
        return 0
    rows = world.run_query(
        f"MATCH (:Person {{name: $w}})-[:HAS_ITEM]->(i:Item) WHERE {stacks.kind_expr('i')} = $k "
        "RETURN i.name AS n ORDER BY coalesce(i.count, 1) DESC", w=who, k=KIND) or []
    got = 0
    for r in rows:
        if got >= n:
            break
        got += stacks.consume(world, str(r["n"]), n - got)
    return got


def release(world: Any, who: str, n: Any) -> int:
    """押着的钱放出来给 who（办成的人，或者退回给付钱的人）。"""
    return mint(world, who, n)


def mint(world: Any, who: str, n: Any) -> int:
    """凭空给 who n 张钞票（建世界时的起始钱、旧存档换算）：加到她那一叠上。平时付钱用 pay，钱不会凭空多出来。"""
    import stacks

    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return 0
    if n <= 0 or not who:
        return 0
    return stacks.add(world, who, n, _cash_props(), base=BASE_NAME)


def migrate(world: Any) -> Dict[str, int]:
    """旧存档：铜板物品改成钞票；人身上的 coins 数换成同样多张钞票，coins 属性去掉；
    一张一个节点的钞票合成一叠（count）。可以反复调用。"""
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
    import stacks

    folded = stacks.normalize(world, [KIND])  # 一张一个节点的旧存档：每人 / 每处合成一叠
    return {"coins_items": coins, "people": len(people), "minted": minted, "merged": folded["merged"]}
