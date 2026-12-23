"""
一个 NPC 此刻能跟玩家做的委托（客户端点人 → Commissions）。不另外存东西：全从已有的地方读出来，接 / 交也走原来的路。

  buy      他卖的：挂着的卖货委托、规则里他肯做的（餐馆的菜），付钱他给你；没现成的他去弄（一笔约定，deals.py）
  sell     他收的：商人半价收你手上的东西
  request  他挂在委托板上求的（job_board）：接下（accept）、交货（deliver）、不干了（drop，放回板上给别人接）
  favor    他在对话里求你的（inner_life 的 favor 任务）：交货
  underway 你们之间还没办完的约定（quests.deal_view），只给看

谁肯卖、多少钱、在哪成交都问规则（plan_contract / deal_ok），这里不写死。
每条都带详情（details：谁、为什么、要什么、报酬、哪来的、现在能不能做），都是世界里查得到的事，不编。
view() 列出来，act() 照 id 做其中一件：做之前重新列一遍，已经不在的就说不在了。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

AfterAction = Callable[[str, Dict[str, str]], str]  # (动作, 参数) → 规则要告诉玩家的话


def _here(world: Any, who: str) -> str:
    rows = world.run_query("MATCH (:Person {name: $p})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1", p=who) or []
    return str(rows[0]["l"]) if rows else ""


def _words(kind: str) -> str:
    return str(kind or "").replace("_", " ")


def _holding(world: Any, who: str, kind: str) -> List[str]:
    """who 手上这一类的东西（item_kind 或 archetype 对得上）。"""
    from job_board import IS_KIND

    rows = world.run_query(
        f"MATCH (:Person {{name: $p}})-[:HAS_ITEM]->(i:Item) WHERE {IS_KIND} RETURN i.name AS n ORDER BY n",
        p=who, k=str(kind or "").lower()) or []
    return [str(r["n"]) for r in rows]


def _stock(world: Any, seller: str, kind: str) -> int:
    """他现在拿得出几件：手上的，加上他店面容器里的。"""
    from job_board import IS_KIND

    rows = world.run_query(
        f"MATCH (i:Item) WHERE {IS_KIND} AND (EXISTS {{ MATCH (:Person {{name: $s}})-[:HAS_ITEM]->(i) }} OR EXISTS {{ "
        "MATCH (:Person {name: $s})-[:OWNS]->(b:Item)-[:CONTAINS]->(i) WHERE coalesce(b.shop, false) }) "
        "RETURN sum(coalesce(i.count, 1)) AS n", s=seller, k=str(kind).lower()) or []
    return int((rows[0] or {}).get("n") or 0) if rows else 0


def _deals(world: Any, me: str, npc: str, *, client: str, contractor: str) -> List[Dict[str, Any]]:
    """规则里 client 付钱、contractor 办的那几笔，规则此刻肯的：[{goal, item, price, at}]。"""
    import contract_types
    from prolog_engine import atom
    from rulebook import ask

    if ask(world, "x", f"once(( at_war({atom(me)}, {atom(npc)}) ; at_war({atom(npc)}, {atom(me)}) ))"):
        return []  # 两边在打仗：不做买卖
    out, seen = [], set()
    for g in ask(world, "G", f"plan_contract({atom(me)}, {atom(client)}, {atom(contractor)}, G)"):
        goal = contract_types.parse_goal(g)
        item = str(goal[0].get("item") or "") if len(goal) == 1 and goal[0].get("op") == "has_item" else ""
        if not item or item in seen:
            continue
        seen.add(item)
        got = contract_types._terms(world, client, contractor, goal)  # noqa: SLF001
        if got is not None:
            out.append({"goal": goal, "item": item, "price": int(got["price"]), "at": str(got.get("at") or "")})
    return out


def for_sale(world: Any, me: str, npc: str) -> List[Dict[str, Any]]:
    """npc 肯卖给 me 的，每类一条：{kind, price, at, stock}（stock 0 = 得现弄）。"""
    out = []
    for d in _deals(world, me, npc, client=me, contractor=npc):
        if d["item"].startswith("kind:"):
            kind = d["item"][5:]
            out.append({**d, "kind": kind, "stock": _stock(world, npc, kind)})
    return out


def _offer(id_: str, type_: str, line: str, *, act: str = "", label: str = "", blocked: str = "", why: str = "",
           price: int = 0, details: Any = (), more: Any = ()) -> Dict[str, Any]:
    """act：能做什么（空 = 只能看），label：那个按钮上的字；blocked：现在为什么做不了；
    details：详情面板的 (标题, 内容)，空的不要；more：同一条委托还能做的别的事（放弃）。"""
    return {"id": id_, "type": type_, "line": line, "act": "" if blocked else act, "label": label, "blocked": blocked,
            "why": why, "price": int(price), "details": [{"label": a, "text": b} for a, b in details if b],
            "more": list(more)}


def rows(offers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """能做的每一件，连同挂在别的委托下面的（放弃）。"""
    return [x for o in offers for x in (o, *o["more"])]


def _who(world: Any, npc: str) -> str:
    got = world.run_query("MATCH (p:Person {name: $p}) RETURN coalesce(p.work, '') AS w", p=npc) or []
    work = str((got[0] or {}).get("w") or "") if got else ""
    return f"{npc}, {work}" if work else npc


def _ago(world: Any, since: float) -> str:
    from combat import now
    from routine import DAY_LENGTH_SECONDS

    hours = int(max(0.0, now(world) - since) / (DAY_LENGTH_SECONDS / 24))
    return f"On the commission board for {hours} hours" if hours else "Just put on the commission board"


def request_row(world: Any, me: str, r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """委托板上的一张，给 me 看：能接下 / 交货 / 放弃。自己挂的、别人接了的没有（None）。"""
    import money
    from narration import pretty

    npc, kind = r["poster"], _words(r["kind"])
    if npc == me or r["taker"] not in ("", me):
        return None
    here, id_, mine = _here(world, me), f"request:{r['id']}", r["taker"] == me
    line = f"{npc} needs {kind} - " + (f"pays {r['reward']} cash" if r["reward"] else "no pay, just a favour")
    pay = "Nothing: it would be a favour"
    if r["reward"]:
        has = money.have(world, npc)
        pay = (f"{r['reward']} cash when you hand it over" if has >= r["reward"]
               else f"{r['reward']} cash promised, but {npc} has only {has} now")
    got = _holding(world, me, r["kind"])
    near = bool(here) and here == _here(world, npc)
    act_, label, blocked, now_ = "", "", "", ""
    if got and (near or mine):
        act_, label = "deliver", f"Hand over {pretty(got[0])}"
        blocked = "" if near else f"You have {pretty(got[0])}, but {npc} is not here."
        now_ = blocked or f"You have {pretty(got[0])}: you can hand it over"
        line = f"(taken) {line}" if blocked else f"Hand over {pretty(got[0])}: {line}"
    elif mine:
        blocked = now_ = f"Get some {kind} and bring it to {npc}."
        line = f"(taken) {line}"
    else:
        act_, label, now_ = "accept", "Take it on", "Nobody has taken it on yet"
    drop = _offer(f"{id_}:drop", "request", f"Give up: {npc} needs {kind}", act="drop", label="Give it up")
    return _offer(id_, "request", line, act=act_, label=label, blocked=blocked, why=r["reason"], price=r["reward"],
                  more=[drop] if mine else [], details=[
        ("Who asks", _who(world, npc)), ("Why", r["reason"] or f"{npc} hasn't said why"),
        ("Wants", f"some {kind}"), ("Pay", pay),
        ("Where it comes from", _ago(world, r["created"])), ("Right now", now_)])


def _favor_row(world: Any, me: str, f: Dict[str, Any]) -> Dict[str, Any]:
    from narration import pretty

    npc, kind, why = f["giver"], _words(f.get("item")), str(f.get("why") or "")
    line = f"{npc} asked you for {kind}" + (f" - offers: {f['reward']}" if f.get("reward") else "")
    got, here = _holding(world, me, str(f.get("item") or "")), _here(world, me)
    label, blocked = "", ""
    if not got:
        blocked = f"Get some {kind} and bring it to {npc}."
    else:
        label = f"Hand over {pretty(got[0])}"
        if not here or here != _here(world, npc):
            blocked = f"You have {pretty(got[0])}, but {npc} is not here."
        else:
            line = f"{label}: {line}"
    place = pretty(f.get("location"))
    return _offer(f"favor:{f['name']}", "favor", line, act="deliver", label=label, blocked=blocked, why=why, details=[
        ("Who asks", _who(world, npc)), ("Why", why or f"{npc} hasn't said why"), ("Wants", f"some {kind}"),
        ("Pay", str(f.get("reward") or "") or "Nothing was promised"),
        ("Where it comes from", f"Asked you in a talk at {place}" if place else "Asked you in a talk"),
        ("Right now", blocked or f"You have {pretty(got[0])}: you can hand it over")])


def _seller(world: Any, npc: str) -> Dict[str, Any]:
    """{trader, stalls: {在他店面容器里摆着的类: 容器}}"""
    got = world.run_query("MATCH (p:Person {name: $p}) RETURN coalesce(p.trader, false) AS t", p=npc) or []
    stalls: Dict[str, str] = {}
    for r in world.run_query(
        "MATCH (:Person {name: $p})-[:OWNS]->(b:Item)-[:CONTAINS]->(i:Item) WHERE coalesce(b.shop, false) "
        "RETURN b.name AS b, toLower(coalesce(i.item_kind, '')) AS k, toLower(coalesce(i.archetype, '')) AS a", p=npc) or []:
        stalls.setdefault(str(r["k"]), str(r["b"]))
        stalls.setdefault(str(r["a"]), str(r["b"]))
    return {"trader": bool(got and got[0].get("t")), "stalls": stalls}


def _market_word(world: Any, kind: str) -> str:
    """现在比平时贵还是便宜（market.pl 算的系数）；差不多就不说。"""
    got = world.run_query("MATCH (m:MarketGood {name: $k}) RETURN m.factor AS f", k=kind) or []
    f = float((got[0] or {}).get("f") or 1.0) if got else 1.0
    if f >= 1.1:
        return "dearer than usual: scarce or in demand"
    return "cheaper than usual: there is plenty" if f <= 0.9 else ""


def _buy_row(world: Any, npc: str, d: Dict[str, Any], seller: Dict[str, Any], here: str, mine: int) -> Dict[str, Any]:
    from narration import pretty

    kind, price, stall = _words(d["kind"]), d["price"], seller["stalls"].get(d["kind"])
    blocked = ""
    if d["at"] and d["at"] != here:
        blocked = f"You can only buy that at {pretty(d['at'])}."
    elif mine < price:
        blocked = f"It costs {price} cash and you have {mine}."
    if stall:
        why = f"{npc} owns the {pretty(stall)} and sells what is in it"
    elif not d["stock"]:
        why = f"{npc} makes it for whoever orders it"
    elif seller["trader"]:
        why = f"{npc} is a trader and sells {kind} for a living"
    else:
        why = f"{npc} has some {kind} and put it up for sale"
    how = f"{d['stock']} left" if d["stock"] else "made to order"
    return _offer(f"buy:{d['kind']}", "buy", f"Buy {kind} - {price} cash ({how})", act="buy", label=f"Buy it for {price} cash",
                  blocked=blocked, why=why, price=price, details=[
        ("Who sells", _who(world, npc)), ("Why", why), ("Goods", f"{kind} ({how})"), ("Price", f"{price} cash each"),
        ("Market", _market_word(world, d["kind"])), ("Right now", blocked or f"You have {mine} cash: you can buy it")])


def _sell_row(world: Any, npc: str, d: Dict[str, Any], here: str, theirs: int) -> Dict[str, Any]:
    from narration import pretty

    thing, price = pretty(d["item"]), d["price"]
    blocked = ""
    if d["at"] and d["at"] != here:
        blocked = f"{npc} is not here"
    elif theirs < price:
        blocked = f"{npc} can't pay {price} cash."
    why = f"{npc} is a trader and buys what people bring, at half its worth"
    return _offer(f"sell:{d['item']}", "sell", f"Sell {thing} - {price} cash", act="sell", label=f"Sell it for {price} cash",
                  blocked=blocked, why=why, price=price, details=[
        ("Who buys", _who(world, npc)), ("Why", why), ("Wants", thing), ("Pay", f"{price} cash at once"),
        ("Right now", blocked or f"You have {thing}: you can sell it")])


def view(world: Any, me: str, npc: str) -> Dict[str, Any]:
    """{npc, my_coins, npc_coins, offers: [...], underway: [quests 的一条]}"""
    import inner_life
    import job_board
    import money
    import quests

    mine, theirs, here = money.have(world, me), money.have(world, npc), _here(world, me)
    offers = [row for r in job_board.open_requests(world) if r["poster"] == npc and (row := request_row(world, me, r))]
    offers += [_favor_row(world, me, f) for f in inner_life.open_favors(world, me) if f.get("giver") == npc]
    selling = for_sale(world, me, npc)
    if selling:
        seller = _seller(world, npc)
        offers += [_buy_row(world, npc, d, seller, here, mine) for d in selling]
    offers += [_sell_row(world, npc, d, here, theirs) for d in _deals(world, me, npc, client=npc, contractor=me)
               if not d["item"].startswith("kind:")]
    underway = [quests.deal_view(d, me, world) for d in quests._deals_of(world, me)  # noqa: SLF001
                if d.get("status") == "open" and npc in (d.get("parties") or [])]
    return {"npc": npc, "my_coins": mine, "npc_coins": theirs, "offers": offers, "underway": underway}


# ---------- 做 ----------

def act(world: Any, me: str, npc: str, offer_id: str, *, now: float = 0.0, memory: Any = None,
        after: Optional[AfterAction] = None) -> Dict[str, Any]:
    """做 view 里的一条，返回 {success, message}。"""
    row = next((o for o in rows(view(world, me, npc)["offers"]) if o["id"] == offer_id), None)
    if row is None:
        return {"success": False, "message": f"{npc} no longer offers that."}
    if row["blocked"]:
        return {"success": False, "message": row["blocked"]}
    what, _, key = offer_id.partition(":")
    if row["act"] in ("buy", "sell"):
        return _trade(world, me, npc, what, key, now=now, memory=memory, after=after)
    if what == "favor":
        import inner_life

        fav = next((f for f in inner_life.open_favors(world, me) if f.get("name") == key), {})
        return hand_over(world, me, npc, str(fav.get("item") or ""), now=now, memory=memory, after=after)
    import job_board

    rid = key.removesuffix(":drop")
    req = next((r for r in job_board.open_requests(world) if r["id"] == rid), None)
    if req is None:
        return {"success": False, "message": "That request is no longer open."}
    if row["act"] == "accept":
        import todos

        if todos.add(world, me, npc, req["kind"], now=now) is None:
            return {"success": False, "message": f"You already owe {npc} some {_words(req['kind'])}."}
        return {"success": True, "message": f"You take it on: bring {npc} some {_words(req['kind'])}."}
    if row["act"] == "drop":
        job_board.put_back(world, me, rid)
        return {"success": True, "message": f"You give it up; {npc}'s request is back on the board."}
    return hand_over(world, me, npc, req["kind"], now=now, memory=memory, after=after)


def _trade(world: Any, me: str, npc: str, what: str, key: str, *, now: float, memory: Any,
           after: Optional[AfterAction]) -> Dict[str, Any]:
    import contract_types

    client, contractor = (me, npc) if what == "buy" else (npc, me)
    goal = contract_types.thing_goal(me, key) if what == "buy" else [{"op": "has_item", "person": npc, "item": key}]
    deal, said = contract_types.place(world, client, contractor, goal, now=now, memory=memory)
    contract_types.just_made(client)  # 那是给规划器"等它办成"用的，玩家的计划里没有这一步
    if deal is None:
        return {"success": False, "message": said}
    note = after("deal", {"c": me, "with": npc, "goal": contract_types.goal_text(goal),
                          "cash": "1" if what == "buy" else "-1"}) if after else ""
    if deal.get("status") == "open":  # 没现成的：钱押着，他去弄
        said = f"{npc} takes your order. You'll get your money back if it never comes."
    elif what == "buy":
        said = f"You bought {_words(key)} from {npc}."
    else:
        from narration import pretty

        said = f"You sold {pretty(key)} to {npc}."
    return {"success": True, "message": f"{said} {note}".strip()}


def hand_over(world: Any, me: str, npc: str, kind: str, *, now: float = 0.0, memory: Any = None,
              after: Optional[AfterAction] = None) -> Dict[str, Any]:
    """把手上一件 kind 交给 npc：委托板上的付酬劳，对话里求的了结。"""
    import inner_life
    import job_board
    import money
    from registry import get_registry

    got = _holding(world, me, kind)
    if not got:
        return {"success": False, "message": f"You don't have any {_words(kind)}."}
    ok, reason = get_registry().execute(world, "give", giver=me, i=got[0], receiver=npc, l=_here(world, me))
    if not ok:
        return {"success": False, "message": reason}
    said = job_board.on_give(world, me, npc, got[0], at=now)
    before = money.have(world, me)
    kept = inner_life.settle_favors(world, memory=memory, brought_by=me)
    if kept and not said:
        got_paid = money.have(world, me) - before
        said = f"{npc} thanks you for the {_words(kind)}" + (f" and pays you {got_paid} cash." if got_paid else ".")
    note = after("give", {"giver": me, "i": got[0], "receiver": npc, "l": _here(world, me)}) if after else ""
    return {"success": True, "message": f"{said or f'You give {got[0]} to {npc}.'} {note}".strip()}
