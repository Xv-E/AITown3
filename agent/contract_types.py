"""
合约只有一种：委托人（client）把一个目标（goal：一串条件，写法和规划器的目标一样）交给接活的人（contractor），
付规则定的价钱（成交时押出来，办成了放给他，见 deals.py）。买、卖、点菜、定做、托人带东西、请人帮忙都是它：
  买一碗炖菜 = Marta 让"我手上多一碗炖菜"成立；卖一条鱼给商人 = 我让"商人手上有 Fish1"成立，商人付钱；
  托人带信 = 他让"Bea 手上有 Letter1"成立（信是我的：成交时他得到使用权，deals._auto_rights）。
东西是做的、买的还是本来就有，不管：他的规划器自己找办法。

规则（content/<包>/rules/*.pl）只说：
  deal_ok(Client, Contractor, Goal, Price, Where)   谁肯接、多少钱、在哪成交（Price 进来时可以已经定了：请人帮忙谈好的价）
  cannot_contract(Client, Contractor, Goal, Why)    成不了的原因
  plan_contract(Me, Client, Contractor, Goal)       规划器能考虑的几笔（Me 是委托人或者接活的人）
  const(deal_patience, 秒)                         等多久没办成就撤（contracts.pl 的 tick；默认一天）
Goal 在规则里是条件 dict 的列表：has_item 的 count 写"再多几件"（成交时按委托人手上已有的换成"至少几件"）。

规划（planning_actions）：plan_contract 列出的每一笔翻译成一个规划动作，还原成 deal 动作（DEAL）：
  委托人：要在成交地点、钱够；效果 = 付钱 + 目标成立（compiler 的 achieve），代价 = 钱 × coin_weight + 等人办的时间；
  接活的人：要在成交地点；效果 = 收钱 + 目标成立（他自己当场交过去：deals 成交时能当场交的就交，hand_now）。
执行时 deal 动作按同样的 Goal 跟规则成交（place）；委托人的计划到这一步就算办完，后面的步骤等这一笔办成（game_loop）。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

WAIT_COST = 0.5  # 规划时：托别人办要等的，算几步（总比当场自己办完慢一点）
DEAL = "deal"
AWAIT = "await_deal"
FREE_STEP = -1.0  # 比代价时每一步算 1：成交后那步"等它办成"是成交的一部分，抵掉这 1  # 计划里的一笔还原成的动作（content/base/actions/deal.json）：c、对方、goal（JSON）、cash（c 净付多少）
DEFAULT_PATIENCE = 300.0  # 规则没写 deal_patience 时：等多久（模拟秒，一个游戏日）

_just_made: Dict[str, str] = {}  # 刚成交的：委托人 → 约定 id（game_loop 读了就清，记到计划里等它的那一步）
_step_costs: Dict[Tuple[str, str], float] = {}  # (对方, goal JSON) → 这一笔另加的代价（goal_planner 比计划时用）


def dish_name(word: Any) -> str:
    """东西名 → 类的写法（kind:bowl_of_stew / "Bowl of stew" → bowl_of_stew）。"""
    return str(word or "").strip().lower().removeprefix("kind:").replace(" ", "_")


def contract_ops(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [e for e in spec.get("effects") or [] if isinstance(e, dict) and e.get("op") == "contract"]


def goal_text(goal: List[Dict[str, Any]]) -> str:
    return json.dumps(goal, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def parse_goal(goal: Any) -> List[Dict[str, Any]]:
    if isinstance(goal, str):
        try:
            goal = json.loads(goal)
        except ValueError:
            return []
    if isinstance(goal, dict):
        goal = [goal]
    return [dict(c) for c in goal or [] if isinstance(c, dict) and c.get("op")]


def thing_goal(who: str, kind: str, count: int = 1) -> List[Dict[str, Any]]:
    """"who 手上再多 count 件 kind"。"""
    c: Dict[str, Any] = {"op": "has_item", "person": who, "item": f"kind:{dish_name(kind)}"}
    if count > 1:
        c["count"] = int(count)
    return [c]


# ---------- 问规则 ----------

def _terms(world: Any, client: str, contractor: str, goal: List[Dict[str, Any]], *, price: Optional[int] = None,
           at: Optional[float] = None, extra: Iterable[str] = ()) -> Optional[Dict[str, Any]]:
    """规则肯不肯：{price, at}；不肯返回 None。extra：另外告诉规则的（agent/worth.py：接活的人有多看重那件东西）。"""
    from prolog_engine import atom
    from rulebook import ask

    p = "P" if price is None else atom(int(price))
    got = ask(world, f"_{{price: {p}, at: L}}",
              f"once(deal_ok({atom(client)}, {atom(contractor)}, {atom(goal)}, {p}, L))", at=at, extra=extra)
    if not got or not isinstance(got[0], dict):
        return None
    out = dict(got[0])
    try:
        out["price"] = max(0, int(out.get("price") or 0))
    except (TypeError, ValueError):
        out["price"] = 0
    return out


def own_duty(world: Any, helper: str, client: str, *, at: Optional[float] = None) -> bool:
    """替 client 办事本来就是 helper 分内的（仆人对主人、同一处干活的人）：不收钱（trade.pl 的 own_duty/2）。"""
    from prolog_engine import atom
    from rulebook import ask

    return bool(ask(world, "yes", f"once(own_duty({atom(helper)}, {atom(client)}))", at=at))


def errand_price(world: Any, client: str, helper: str, goal: List[Dict[str, Any]], *, at: Optional[float] = None,
                 full: bool = False) -> int:
    """托没在卖的人去弄一类东西要付多少：跟挂委托板一个价（job_board.fair_reward），看关系减免（full：不减免是多少）；分内的事不收。"""
    import free_help
    import job_board

    wants = [(str(c.get("item") or "").removeprefix("kind:"), int(c.get("count") or 1))
             for c in goal if c.get("op") == "has_item"]
    if not wants or own_duty(world, helper, client, at=at):
        return 0
    price = sum(job_board.fair_reward(world, kind) * n for kind, n in wants)
    return price if full else free_help.off_price(world, helper, client, price, at=at)


def quote(world: Any, client: str, helper: str, goal: List[Dict[str, Any]], *, at: Optional[float] = None,
          sake: str = "") -> int:
    """当面托 helper 办，client 得付多少（规划时算账用，和 talk_tags.decide 报的是同一个价）。"""
    import free_help

    got = _terms(world, client, helper, goal, at=at)
    price = int(got["price"]) if got is not None else errand_price(world, client, helper, goal, at=at)
    if price <= 0 or free_help.why(world, helper, client, goal, sale=free_help.is_sale(world, helper, goal, at=at),
                                   sake=sake, guess=True, at=at):
        return 0
    return price


def why_not(world: Any, client: str, contractor: str, goal: List[Dict[str, Any]], *, at: Optional[float] = None) -> str:
    from prolog_engine import atom
    from rulebook import ask

    why = ask(world, "W", f"once(cannot_contract({atom(client)}, {atom(contractor)}, {atom(goal)}, W))", at=at)
    return str(why[0]) if why else f"{contractor or 'Nobody'} won't take that on"


def patience(world: Any, contractor: str = "") -> float:
    """等多久没办成就撤：规则 deal_patience(接活的人, 秒)，没有就 const(deal_patience)，再没有一天。"""
    from prolog_engine import atom
    from rulebook import ask

    try:
        got = ask(world, "W", f"once(( deal_patience({atom(contractor)}, W) ; const(deal_patience, W) ))")
        return float(got[0]) if got else DEFAULT_PATIENCE
    except Exception:  # noqa: BLE001
        return DEFAULT_PATIENCE


# ---------- 成交 ----------

def absolute(world: Any, goal: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """has_item 某一类的 count 是"再多几件"：按那人手上已有的换成"至少几件"（base 记成交时有几件）。"""
    import stacks

    out = []
    for c in goal:
        c = dict(c)
        item = str(c.get("item") or "")
        if c.get("op") == "has_item" and item.lower().startswith("kind:") and "base" not in c:
            base = stacks.held_any(world, str(c.get("person") or ""), item[5:].lower())
            c["count"] = base + max(1, int(c.get("count") or 1))
            c["base"] = base
        out.append(c)
    return out


def place(world: Any, client: str, contractor: str, goal: Any, *, now: float, memory: Any = None,
          price: Optional[int] = None, why: str = "", booked: Optional[Dict[str, Any]] = None,
          sake: str = "") -> Tuple[Optional[Dict[str, Any]], str]:
    """client 把 goal 交给 contractor：规则同意就成交（钱押出来，能当场交的当场交），返回 (约定, 一句话)；
    不同意返回 (None, 为什么)。booked：说好什么时候交（when.book），没到时候不当场交。contractor 是 "" 的挂上委托板（谁送来都行，job_board）。"""
    import deals

    goal = parse_goal(goal)
    if not goal:
        return None, "Say what should be done"
    if not contractor:
        return _post(world, client, goal, now=now, price=price, why=why, sake=sake)
    if client == contractor:
        return None, "You can't make a deal with yourself"
    got = _terms(world, client, contractor, goal, price=price, at=now)
    if got is None:
        return None, why_not(world, client, contractor, goal, at=now)
    where = str(got.get("at") or "")
    if where and not _at(world, client, where):  # 说话的工夫他走开了，或者她自己不在成交的地方：不成交，也不收钱
        return None, f"{contractor} isn't here any more" if _at(world, contractor, where) else \
            f"That deal is made at {where}, and you aren't there"
    terms = [dict(deals.goal(contractor, client, absolute(world, goal)), **(booked or {}))] + plan_rights(world, client, contractor, goal)
    if got["price"] > 0:
        terms.insert(0, deals.term("pay", client, contractor, cash=got["price"]))
    deal, said = deals.make(world, [client, contractor], terms, now=now, location=str(got.get("at") or ""),
                            memory=memory, deadline=now + patience(world, contractor))
    if deal is None:
        return None, said
    notes = [] if later(booked, now) else hand_now(world, deal, now=now)
    deal = deals.load(world, deal["id"]) or deal
    both = deals.both_sides(world, deal, where, now=now)
    if both:
        notes.append(both)
    _just_made[client] = str(deal["id"])
    return deal, "; ".join([said] + notes)


def order(world: Any, client: str, kind: str, *, now: float, memory: Any = None,
          count: int = 1) -> Tuple[Optional[Dict[str, Any]], str]:
    """点一样东西：在她这里、肯接的人（规则 deal_ok，成交地点就是这里）里挑第一个成交。"""
    from prolog_engine import atom
    from rulebook import ask

    goal = thing_goal(client, kind, count)
    got = ask(world, "X", f"location({atom(client)}, L), deal_ok({atom(client)}, X, {atom(goal)}, _, L)", at=now)
    if not got:
        return None, f"Nobody here can get you {dish_name(kind).replace('_', ' ')}"
    return place(world, client, str(got[0]), goal, now=now, memory=memory)


def plan_rights(world: Any, client: str, contractor: str, goal: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """接活的人要用委托人的哪几样（钱除外）：成交时替他规划一次（委托人的东西都当能用），计划里用到的就给使用权。
    只要东西的（手上再多几件某一类）不用算：他弄来交给她，用不着她的东西。"""
    import deals

    if deals.countable(goal):
        return []
    try:
        from compiler import plan_compiled

        got = plan_compiled(world, contractor, goal, overrides={"usable_from": [client]})
    except Exception:  # noqa: BLE001
        return []
    if not got.get("success"):
        return []
    used = {str(a) for _, args in got.get("plan") or [] for a in args}
    if not used:
        return []
    rows = world.run_query(
        "MATCH (:Person {name: $c})-[:OWNS]->(i:Item) WHERE i.name IN $used AND coalesce(i.item_kind, '') <> 'cash' "
        "RETURN i.name AS n ORDER BY n", c=client, used=sorted(used)) or []
    return [dict(deals.right(client, contractor, item=str(r["n"])), hand=True) for r in rows]


def just_made(who: str) -> str:
    """她刚成交的那笔（读了就清）：计划里后面"等它办成"的那一步（await_deal）按它找约定。"""
    return _just_made.pop(who, "")


def later(booked: Optional[Dict[str, Any]], now: float) -> bool:
    """约的是以后（「今晚八点」「明天上午」），不是从现在起就行的（「天黑前」）。"""
    import when

    win = when.window(booked or {})
    return win is not None and win[0] > float(now)


def hand_now(world: Any, deal: Dict[str, Any], *, now: float = 0.0) -> List[str]:
    """一手交钱一手交货：接活的人手上（或他的店面容器里）就有、跟对方在一处的，成交时当场交过去。"""
    import deals
    from job_board import IS_KIND

    moved = []
    for t in deal.get("terms") or []:
        if t.get("kind") != "goal" or t.get("state") != "open" or t.get("prep"):
            continue
        by = str(t["by"])
        for c in t.get("conditions") or []:
            if c.get("op") != "has_item":
                continue
            to, item = str(c.get("person") or ""), str(c.get("item") or "")
            if item.lower().startswith("kind:"):
                kind = item[5:].lower()
                need = int(c.get("count") or 1) - deals._held(world, to, kind)
                rows = world.run_query(
                    f"MATCH (:Person {{name: $b}})-[:HAS_ITEM]->(i:Item) WHERE {IS_KIND} RETURN i.name AS n, 'held' AS w, "
                    f"head([(o:Person)-[:OWNS]->(i) | o.name]) AS o "
                    f"UNION MATCH (:Person {{name: $b}})-[:OWNS]->(s:Item {{shop: true}})-[:CONTAINS]->(i:Item) "
                    f"WHERE {IS_KIND} RETURN i.name AS n, s.name AS w, head([(o:Person)-[:OWNS]->(i) | o.name]) AS o",
                    b=by, k=kind) or []
                rows = [r for r in rows if not r.get("o") or r["o"] in (by, to)]  # 替别人放着的不给他
                rows.sort(key=lambda r: r.get("o") != to)  # 先给早就归他的那件
                rows = [r for r in rows if _near(world, to, by if r["w"] == "held" else str(r["w"]))]
                for r in rows[:max(0, need)]:
                    _give(world, by, to, str(r["n"]), str(r["w"]))
                    moved.append(str(r["n"]))
            elif deals._holder(world, item) == by and _near(world, to, by):
                _give(world, by, to, item, "held")
                moved.append(item)
            else:  # 他店面容器里的那一件
                rows = world.run_query(
                    "MATCH (:Person {name: $b})-[:OWNS]->(s:Item {shop: true})-[:CONTAINS]->(:Item {name: $i}) "
                    "RETURN s.name AS s LIMIT 1", b=by, i=item) or []
                if rows and _near(world, to, str(rows[0]["s"])):
                    _give(world, by, to, item, str(rows[0]["s"]))
                    moved.append(item)
    if not moved:
        return []
    return deals.check(world, by, now=now)


def _at(world: Any, who: str, where: str) -> bool:
    rows = world.run_query("MATCH (:Person {name: $w})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l", w=who) or []
    return not rows or str(rows[0].get("l") or "") == where


def _near(world: Any, a: str, b: str) -> bool:
    """a 跟 b（人，或者店面容器）在一处。"""
    rows = world.run_query(
        "MATCH ({name: $a})-[:LOCATED_AT]->(l:Location)<-[:LOCATED_AT]-({name: $b}) RETURN count(l) AS n",
        a=a, b=b) or []
    return bool(rows) and int(rows[0].get("n") or 0) > 0


def _give(world: Any, by: str, to: str, item: str, where: str) -> None:
    if where == "held":
        world.run_query("MATCH (:Person {name: $b})-[r:HAS_ITEM]->(i:Item {name: $i}) DELETE r", b=by, i=item)
    else:
        world.run_query("MATCH (:Item {name: $s})-[r:CONTAINS]->(i:Item {name: $i}) DELETE r", s=where, i=item)
    world.run_query("MATCH (i:Item {name: $i}) MATCH (p:Person {name: $t}) MERGE (p)-[:HAS_ITEM]->(i)", i=item, t=to)


def _post(world: Any, client: str, goal: List[Dict[str, Any]], *, now: float,
          price: Optional[int], why: str = "", sake: str = "") -> Tuple[Optional[Dict[str, Any]], str]:
    """还不知道谁来办：挂上委托板（job_board.post）——现在只收"她手上再多一件某一类的"。"""
    import job_board

    kinds = [str(c.get("item"))[5:].lower() for c in goal
             if c.get("op") == "has_item" and c.get("person") == client and str(c.get("item") or "").startswith("kind:")]
    if len(kinds) != 1 or len(goal) != 1:
        return None, "Only asking for a thing can be posted on the board"
    kind = kinds[0]
    if not job_board.known_kind(world, kind):
        return None, f"There is no such thing as {kind} here to ask for"
    helped = job_board.helping_with(world, client, kind)
    if helped:
        return None, (f"{kind} is what {helped} asked for; putting it back on the board won't get it. "
                      f"Get {kind} yourself, or drop the to-do")
    got = job_board.post(world, client, kind, at=now, reason=why, reward=price, contract=DEAL, sake=sake)
    if got is None:
        return None, f"Your request for {kind} is already on the board"
    paying = f", paying {got['reward']}" if got.get("reward") else ", no pay"
    return dict(got, status="open"), f"Posted a request on the board: {kind}{paying}"


# ---------- 规划 ----------

def _ident(text: str) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9_]+", "_", str(text)).strip("_") or "x"


def deal_spec(world: Any, me: str, client: str, contractor: str, goal: List[Dict[str, Any]], *,
              weight: float = 1.0, at: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """规则肯的一笔 → 给规划器看的一个动作（当它一定办得成）。规则不肯返回 None。
    动作带 "deal" = {client, contractor, goal, price, net: me 净付多少（负的是她收钱）, at, cost}。"""
    got = _terms(world, client, contractor, goal, at=at)
    if got is None:
        return None
    price, where = int(got["price"]), str(got.get("at") or "")
    other = contractor if me == client else client
    net = price if me == client else -price

    def swap(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: swap(x) for k, x in v.items()}
        if isinstance(v, list):
            return [swap(x) for x in v]
        return "@c" if v == me else v

    requires: List[Dict[str, Any]] = [{"op": "person_at", "person": "@c", "location": where}] if where else []
    if net > 0:
        requires.append({"op": "money_gte", "person": "@c", "value": int(net)})
    label = "--".join(_ident(str(c.get("item") or c.get("entity") or c.get("op"))) for c in goal)
    name = f"{DEAL}--{_ident(other)}--{label}"
    text = goal_text(goal)
    # 她是委托人：成交这一步只是付钱、记下"有人答应了"；目标成真在后面那步"等它办成"（await_deal），
    # 用到它的步骤排在那步后面，不用的照常先做。她来办的（卖东西）：当场交过去，就在这一步
    waits = me == client
    effects: List[Dict[str, Any]] = ([_promised(name, True)] if waits else [{"op": "achieve", "conditions": swap(goal)}])
    if price > 0:
        effects.insert(0, {"op": "pay", "from": swap(client), "to": swap(contractor), "amount": price})
    gives = ""
    for c in goal:  # 她自己当场交过去的：手上得先有
        if me == contractor and c.get("op") == "has_item" and not str(c.get("item") or "").startswith("kind:"):
            requires.append({"op": "has_item", "person": "@c", "item": str(c["item"])})
            gives = str(c["item"])
    cost = max(0.0, net) * weight + (WAIT_COST if me == client else 0.0)
    _step_costs[(other, text)] = cost
    return {"name": name,
            "params": [{"name": "c", "type": "Person", "source": "self"}],
            "requires": requires, "effects": effects,
            "decode_as": {"action": DEAL, "args": ["@c", other, text, f"{net:g}"]},
            "deal": {"client": client, "contractor": contractor, "goal": goal, "price": price, "net": net,
                     "at": where, "gives": gives, "cost": cost},
            **({"then": {"name": f"await--{name}",
                         "params": [{"name": "c", "type": "Person", "source": "self"}],
                         "requires": [_promised(name, True, cond=True)],
                         "effects": [_promised(name, False), {"op": "achieve", "conditions": swap(goal)}],
                         "decode_as": {"action": AWAIT, "args": ["@c", other, text]}}} if waits else {})}


def _promised(deal_name: str, value: bool, *, cond: bool = False) -> Dict[str, Any]:
    """规划里"这一笔成交了、还没办成"的记号（她身上一个只在规划里有的属性）。"""
    prop = "promised_" + _ident(deal_name)
    return ({"op": "prop_eq", "entity": "@c", "prop": prop, "value": value} if cond
            else {"op": "set_prop", "entity": "@c", "label": "Person", "prop": prop, "value": value})


def planning_deals(world: Any, who: str, *, weight: float = 1.0) -> List[Dict[str, Any]]:
    """她这次规划能考虑的几笔（规则的 plan_contract），每一笔翻译成一个规划动作。"""
    from prolog_engine import atom
    from rulebook import ask

    try:
        got = ask(world, "_{client: C, contractor: X, goal: G}", f"plan_contract({atom(who)}, C, X, G)")
    except Exception:  # noqa: BLE001
        return []
    out, seen = [], set()
    for row in got or []:
        if not isinstance(row, dict):
            continue
        goal = parse_goal(row.get("goal"))
        client, contractor = str(row.get("client") or ""), str(row.get("contractor") or "")
        if not goal or who not in (client, contractor) or client == contractor or not client or not contractor:
            continue
        try:
            spec = deal_spec(world, who, client, contractor, goal, weight=weight)
        except Exception:  # noqa: BLE001
            spec = None
        if spec is not None and spec["name"] not in seen:
            seen.add(spec["name"])
            out.append(spec)
    return out


def awaiting(world: Any, who: str) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
    """她在等的约定：她付钱、或者目标是替她办的，还开着的那几条目标 → [(约定, 还差的条件)]。
    has_item 某一类的换回"再多几件"（规划里 count 是这个意思），已经够了的不算。"""
    import deals
    import stacks

    out = []
    for deal in deals.open_deals(world):
        for t in deal.get("terms") or []:
            if t.get("kind") != "goal" or t.get("state") != deals.OPEN or t.get("task") or t.get("by") == who \
                    or t.get("prep"):
                continue
            if t.get("for") != who and (deal.get("parties") or [""])[0] != who:
                continue
            conds = []
            for c in t.get("conditions") or []:
                c = {k: v for k, v in c.items() if k != "base"}
                item = str(c.get("item") or "")
                if c.get("op") == "has_item" and item.lower().startswith("kind:"):
                    left = int(c.get("count") or 1) - stacks.held_any(world, str(c.get("person") or ""), item[5:].lower())
                    if left <= 0:
                        continue
                    c["count"] = left
                conds.append(c)
            if conds:
                out.append((deal, conds))
    return out


UNRELIABLE_COST = 1.5  # 答应的人违约过一次，等他的那份多算几步（靠不住的人答应的东西，宁可自己去弄）
UNRELIABLE_MAX = 3


def broken_by(world: Any, who: str) -> int:
    """who 违约过几笔约定（没办完就放下的）。"""
    try:
        rows = world.run_query("MATCH (c:Contract {kind: 'deal', status: 'broken'}) WHERE c.data CONTAINS $w "
                               "RETURN c.data AS d", w=f'"broken_by": "{who}"') or []
    except Exception:  # noqa: BLE001
        return 0
    return len(rows)


def wait_cost(world: Any, deal: Dict[str, Any], who: str) -> float:
    """等这笔办成算几步：答应的人违约过的，多算。"""
    import deals

    by = {str(t.get("by")) for t in deal.get("terms") or []
          if t.get("kind") == "goal" and t.get("state") == deals.OPEN and t.get("by") != who}
    worst = max((broken_by(world, b) for b in by), default=0)
    return WAIT_COST + UNRELIABLE_COST * min(worst, UNRELIABLE_MAX)


def await_specs(world: Any, who: str, *, besides: str = "") -> List[Dict[str, Any]]:
    """已经成交、还在等的约定 → 给规划器看的"等它办成"：没有前提，效果就是约定的目标（东西到手、力量到 6……）。
    用到它的步骤排在它后面，不用的照常先做；比再下一单省（WAIT_COST），所以不会重复下单。还原成 await_deal。
    她清单上别的一条已经指望着的那笔不再给（同一份东西不排两件事；besides：正在规划的那条）。"""
    import deals
    import deps

    taken = deps.claimed(world, who, besides=besides)
    out = []
    for deal, conds in awaiting(world, who):
        if str(deal["id"]) in taken:
            continue
        there = deals.pick_up_at(deal, who)  # 备好了：不是干等，走过去就拿到
        out.append({"name": f"await--{_ident(str(deal['id']))}", "cost": wait_cost(world, deal, who),
                    "params": [{"name": "c", "type": "Person", "source": "self"}],
                    "requires": [{"op": "person_at", "person": "@c", "location": there}] if there else [], "effects": [{"op": "achieve", "conditions": conds}],
                    "decode_as": {"action": AWAIT, "args": ["@c", str(deal["id"])]},
                    "awaits": str(deal["id"])})
    return out


def await_status(world: Any, who: str, deal_id: str) -> str:
    """计划走到 await_deal 那一步：她等的那几条办成了 → "done"；还开着 → "open"；撤了 / 作废了 → 别的。"""
    import deals

    deal = deals.load(world, str(deal_id))
    if not deal:
        return "gone"
    if deal.get("status") == deals.DONE:
        return "done"
    if deal.get("status") != deals.OPEN:
        return str(deal.get("status"))
    return "open" if any(d["id"] == deal["id"] for d, _ in awaiting(world, who)) else "done"


def step_cost(action: str, args: List[Any]) -> Optional[float]:
    """计划里一步 deal 的另加代价（规划时算的）；不是 deal 返回 None。"""
    if action == AWAIT:
        return FREE_STEP if len(args) >= 3 else WAIT_COST  # 计划里刚成交那笔的：算在成交那步；早先成交的：等的代价
    if action != DEAL or len(args) < 3:
        return None
    return _step_costs.get((str(args[1]), str(args[2])), 0.0)


def planning_actions(world: Any, who: str, conditions: List[Dict[str, Any]], *,
                     weight: float = 1.0, ask: bool = False, ask_from: Optional[str] = None,
                     now: Optional[float] = None, todo_key: str = "") -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
    """这次规划临时加的合约动作和它们另加的代价：
      规则说她能做的那几笔（planning_deals）；
      ask=True 时托人弄她要的东西（asking.py：当面托某人 / 挂委托板，各带一步"等它办成"；ask_from 只托这个人）；
      接委托板上别人的有偿委托（交那类东西给挂的人、拿到酬劳——挣钱和花钱排进同一个计划）。"""
    from content import get_content

    content = get_content()
    specs: List[Dict[str, Any]] = []
    costs: Dict[str, float] = {}
    if DEAL in content.actions:
        import deps

        for spec in planning_deals(world, who, weight=weight):
            d = spec.get("deal") or {}
            other = str(d.get("contractor") or "") if d.get("client") == who else str(d.get("client") or "")
            mine = d.get("goal") if d.get("client") == who else []
            if todo_key and mine and deps.would_refuse(world, who, todo_key, other, mine):
                continue  # 为这条待办去跟他成交会绕回来（买他的东西再交给他）/ 托得太深：不给规划器
            specs.append(spec)
            costs[spec["name"]] = spec["deal"]["cost"]
            if spec.get("then") and AWAIT in content.actions:
                specs.append(spec["then"])
                costs[spec["then"]["name"]] = FREE_STEP  # 等的代价算在成交那一步里，这步连"一步"都不算
    if AWAIT in content.actions:
        for spec in await_specs(world, who, besides=todo_key):
            specs.append(spec)
            costs[spec["name"]] = float(spec.get("cost") or WAIT_COST)
    import asking

    if ask:  # 点名了要托人（Get + method ask）才给：不然平面规划按步数会事事托人
        asked, ask_costs = asking.planning_specs(world, who, conditions, now=now, ask_from=ask_from,
                                                 todo_key=todo_key)
        specs += asked
        costs.update(ask_costs)
    give = content.actions.get("give")
    if give:
        import money

        for job in money.paid_jobs(world, who):
            spec = _fulfil_spec(give, str(job["poster"]), str(job["kind"]), int(job["reward"]))
            if spec is not None:
                specs.append(spec)
    return specs, costs


def _fulfil_spec(give: Dict[str, Any], poster: str, kind: str, reward: int) -> Optional[Dict[str, Any]]:
    """接委托 = 把那类东西交给挂委托的人（give 动作）、拿到酬劳：给规划器看的一个动作，还原成 give。"""
    import copy

    names = [str(p.get("name")) for p in give.get("params") or []]
    if len(names) < 3:
        return None
    giver, item, receiver = names[0], names[1], names[2]

    def fix(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: fix(x) for k, x in v.items()}
        if isinstance(v, list):
            return [fix(x) for x in v]
        return poster if v == f"@{receiver}" else v

    spec = {"name": f"fulfil_request--{_ident(poster)}--{_ident(kind)}",
            "params": [copy.deepcopy(p) for p in give["params"] if p.get("name") != receiver],
            "requires": fix(copy.deepcopy(give.get("requires") or []))
            + [{"op": "any", "of": [{"op": "prop_eq", "entity": f"@{item}", "prop": "item_kind", "value": kind},
                                     {"op": "prop_eq", "entity": f"@{item}", "prop": "archetype", "value": kind}]}],
            "plan_requires": fix(copy.deepcopy(give.get("plan_requires") or [])),
            "effects": fix(copy.deepcopy(give.get("effects") or [])),
            "decode_as": {"action": str(give["name"]), "args": [f"@{n}" if n != receiver else poster for n in names]}}
    if reward > 0:
        spec["effects"].append({"op": "pay", "from": poster, "to": f"@{giver}", "amount": int(reward)})
    return spec
