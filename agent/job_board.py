"""
委托板：NPC 卡在「缺某样东西」上时挂出委托，谁送来就从他自己的钱里付酬劳。

委托就是契约（contracts.py）：kind = deliver，from = 挂委托的人，to = 谁在办（还没人接为 ""）。
对话里答应给人弄东西也是一份 deliver 契约（to = 答应的人，没有酬劳），所以两边都在同一张表上：

- 卡住的人自动挂：日程 / 店里要的东西连着几次弄不到，就挂一张「需要 1 件 <类别>，付 N 钱」。
  酬劳 ≈ 市价 × 1.2，但不超过他手上的钱（守恒：钱只是转手）。同一人同一类只挂一张。
- 有人决定去办（Fulfil request，todos.add）就接下了：契约的 to 换成他，进他的待办清单。
- 谁把这类东西交给挂委托的人（give）就办成了：先找交东西的人自己接下的，再找还没人接的。
  付酬劳、好感这些后果在了结时由 todos.settle 和内容规则 after(contract(...)) 处理。
- 一张只能一个人接：接下了，别人就接不了（taken_from），也不会变成没有酬劳的承诺；当面答应他的另算。
- 没人接的一天后撤下（withdrawn）；他自己弄到了也撤下。接下了的不撤：放不放弃由办的人决定（Drop to-do）。
- LLM 角色在决策 prompt 里看得到还没人接的委托，可以选目标 Fulfil request（target = 挂委托的人）。

旧存档里的 (:Request {poster, kind, ...}) 节点由 migrate 换成契约。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

EXPIRE_AFTER = 300.0      # 模拟秒（= 一天）
# 物品是不是这类：item_kind（大类，如 meal）或 archetype（具体是什么，如 stew）
IS_KIND = "(toLower(coalesce(i.item_kind, '')) = $k OR toLower(coalesce(i.archetype, '')) = $k)"
REWARD_MARKUP = 1.2


def _price(world, kind: str) -> int:
    got = world.run_query("MATCH (m:MarketGood {name: $k}) RETURN m.price AS p", k=kind) or []
    if got and got[0].get("p"):
        return int(got[0]["p"])
    rows = world.run_query(
        f"MATCH (i:Item) WHERE {IS_KIND} RETURN avg(toFloat(coalesce(i.value, 1))) AS v",
        k=kind,
    ) or []
    return max(1, round(float((rows[0] or {}).get("v") or 3))) if rows else 3


def _coins(world, name: str) -> int:
    import money

    return money.have(world, name)


def _held(world, who: str, kind: str) -> int:
    rows = world.run_query(
        f"MATCH (:Person {{name: $p}})-[:HAS_ITEM]->(i:Item) WHERE {IS_KIND} RETURN sum(coalesce(i.count, 1)) AS n", p=who, k=kind,
    ) or []
    return int((rows[0] or {}).get("n") or 0) if rows else 0


def _view(c: Dict[str, Any]) -> Dict[str, Any]:
    """契约 → 委托板上的一张（给调用方的老样子：poster / kind / reward / taker / status ……）。"""
    status = c.get("status") or "open"
    return {"id": c.get("cid") or "", "poster": c.get("for") or "", "kind": c.get("kind") or "",
            "reward": int(c.get("pay") or 0), "reason": c.get("why") or "", "created": float(c.get("since") or 0),
            "taker": c.get("owed_by") or "", "status": "cancelled" if status == "withdrawn" else status,
            "note": c.get("note") or "", "paid": c.get("paid"),
            "urgent": bool(c.get("urgent")), "sake": c.get("sake") or ""}


def open_requests(world, *, exclude: str = "") -> List[Dict[str, Any]]:
    """还没了结的委托（接没接下都算），挂的人不是 exclude 的。"""
    import contracts

    return [_view(c) for c in contracts.deliveries(world) if c.get("for") and c.get("for") != exclude]


def open_request(world, poster: str, kind: str) -> Optional[Dict[str, Any]]:
    return next((r for r in open_requests(world) if r["poster"] == poster and r["kind"] == kind), None)


def offer_for(world, poster: str, kind: str) -> Optional[Dict[str, Any]]:
    """poster 挂着、还没人接的那类委托（契约那一条，接下时用）。"""
    import contracts

    for c in contracts.deliveries(world):
        if c.get("for") == poster and c.get("kind") == kind and not c.get("owed_by"):
            c.pop("owed_by", None)
            c.pop("status", None)
            return c
    return None


def taken_from(world, who: str, poster: str, what: str = "") -> str:
    """who 想接 poster 挂的那类委托（what 不写 = 他挂的随便哪张）：已经是别人的了就返回那人，还能接就是 ""。
    who 自己本来就欠着他这类东西的（当面答应过），照样去办。"""
    import contracts
    import todos

    word = str(what or "").strip().lower().removeprefix("kind:")
    kinds = {word, todos._kind(world, word)} - {"", None} if word else set()
    rows = [c for c in contracts.deliveries(world)
            if c.get("for") == poster and (not kinds or str(c.get("kind") or "").lower() in kinds)]
    if any(c.get("owed_by") == who or (c.get("source") == "board" and not c.get("owed_by")) for c in rows):
        return ""
    return next((str(c["owed_by"]) for c in rows if c.get("source") == "board"), "")


def helping_with(world, who: str, kind: str) -> str:
    """who 正在替谁弄这类东西：别人的这类委托 / 对话里答应的，在 who 名下还开着（决定去办 Fulfil request
    就是接下了那张）。返回那人的名字（没有 = ""）。"""
    kind = (kind or "").strip().lower()
    if not who or not kind:
        return ""
    return next((r["poster"] for r in open_requests(world, exclude=who) if r["kind"] == kind and r["taker"] == who), "")


def put_back(world, taker: str, rid: str) -> bool:
    """接了又不干了（玩家）：那张放回委托板，谁都能再接。不算违约。返回放没放回。"""
    import contracts

    for c in contracts.deliveries(world):
        if c.get("cid") == rid and c.get("owed_by") == taker and c.get("source") == "board":
            for k in ("owed_by", "status", "taken_t"):
                c.pop(k, None)
            contracts.put(world, contracts.OFFER, c, key=f"{c['for']}|{c['kind']}")
            return True
    return False


def fair_reward(world, kind: str) -> int:
    """像样的酬劳：市价 × 1.2（不看谁出）。"""
    return max(1, round(_price(world, kind) * REWARD_MARKUP))


def reward_for(world, poster: str, kind: str) -> int:
    """挂委托给多少酬劳：市价 × 1.2，不超过他手上的钱（守恒）；没钱也能求人，只是没酬劳。"""
    have = _coins(world, poster)
    return max(1, min(have, fair_reward(world, kind))) if have > 0 else 0


def post(world, poster: str, kind: str, *, at: float = 0.0, reason: str = "",
         reward: Optional[int] = None, contract: str = "request",
         sake: str = "") -> Optional[Dict[str, Any]]:
    """挂一张委托（同一人同一类已经有就不再挂）：一份还没人接的 deliver 契约。返回新挂的（或 None）。
    这是一种合约（agent/contract_types.py 的 request：谁送来、他付酬劳），由 contract_types.make 调来；
    reward 不给就按 reward_for 算。正在替别人弄这类东西的不挂：那只是把别人的委托原样再挂一遍。"""
    import contracts

    kind = (kind or "").strip().lower()
    if not kind or open_request(world, poster, kind) or helping_with(world, poster, kind):
        return None
    reward = reward_for(world, poster, kind) if reward is None else max(0, min(int(reward), _coins(world, poster)))
    import free_help
    from contract_types import thing_goal

    more = {"urgent": True} if reward <= 0 and free_help.urgent(world, poster, thing_goal(poster, kind)) else {}
    more.update({"sake": sake} if sake else {})  # 没有酬劳的，看的人凭这些决定白不白帮（free_help.board）
    todo = {"type": "deliver", "for": poster, "kind": kind, "what": kind, "why": str(reason or "")[:200],
            "since": float(at), "source": "board", "pay": int(reward), "had": _held(world, poster, kind),
            "contract": contract, **more}
    contracts.put(world, contracts.OFFER, todo, key=f"{poster}|{kind}")
    return {"id": todo["cid"], "poster": poster, "kind": kind, "reward": reward, "reason": reason}


def known_kind(world, kind: str) -> bool:
    """世界里有这类东西（现有的物品，或内容里的原型 / 配方产物）：承诺得是能指认的东西。"""
    kind = (kind or "").strip().lower()
    if not kind:
        return False
    from content import get_content

    content = get_content()
    if kind in content.archetypes or any(
        kind in ((s.get("rpg") or {}).get("output") or {}).values() for s in content.actions.values()
    ):
        return True
    # 原型的种类（bowl_of_stew 是 food）：一碗刚吃完、眼下世界里一碗都没有，也还是能弄到的东西
    if any(str(spec.get("item_kind") or "").strip().lower() == kind for spec in content.archetypes.values()):
        return True
    rows = world.run_query(f"MATCH (i:Item) WHERE {IS_KIND} RETURN sum(coalesce(i.count, 1)) AS n", k=kind) or []
    return bool(rows and int(rows[0]["n"] or 0) > 0)


def recent_requests(world, limit: int = 12) -> List[Dict[str, Any]]:
    import contracts

    return [_view(c) for c in contracts.deliveries(world, status=None, limit=limit) if c.get("for")]


def on_give(world, giver: str, receiver: str, item: str, *, at: float = 0.0) -> str:
    """有人把东西交给 receiver：是 receiver 要的那类（giver 答应他的，或委托板上还没人接的），就算送到了
    （todos.on_give）。了结（付酬劳、后果）：giver 是由游戏循环管的 NPC，下次过待办时了结（会记进他的记忆）；
    玩家没有待办清单，当场了结。返回一句话（没对上就是 ""）。"""
    import inner_life
    import todos

    inner_life.favor_given(world, giver, receiver, item)  # 对话里求过他的：记下是谁送来的
    got = todos.on_give(world, giver, receiver, item)
    if not got:
        return ""
    todo = got[0]
    if _is_player(world, giver):
        items = [t for t in todos.load(world, giver) if todos.key(t) != todos.key(todo)]
        todo["done"] = True
        todos.settle(world, giver, todo, "kept")  # 先付钱（付了多少记在契约上），再拿掉
        todos.save(world, giver, items)
        import contracts

        contracts.put(world, giver, todo, key=todos.key(todo), status="done")
    pay = int(todo.get("pay") or 0)
    tail = f"; {giver} gets {todo['paid'] if todo.get('paid') is not None else pay} cash" if pay else ""
    return f"{giver} brought {receiver} the {todo.get('what') or todo.get('kind')} {receiver} asked for{tail}."


def _is_player(world, who: str) -> bool:
    rows = world.run_query(
        "MATCH (p:Person {name: $n}) RETURN coalesce(p.is_player, false) OR coalesce(p.role, '') = 'player' AS p", n=who,
    ) or []
    return bool(rows and rows[0].get("p"))


def tidy(world, *, now: float) -> List[str]:
    """撤下没人接、过期的，和挂委托的人自己已经弄到的（还没人接的那些）；还惦记着替他弄的人也不用再找了。返回撤下的 id。"""
    import contracts
    import todos

    closed = []
    for c in contracts.deliveries(world):
        if c.get("owed_by") or c.get("source") != "board":
            continue  # 接下了的由办的人决定（Drop to-do）
        got = _held(world, c["for"], c["kind"]) > int(c.get("had") or 0)
        if got or now - float(c.get("since") or 0) > EXPIRE_AFTER:
            c.pop("owed_by", None)
            c.pop("status", None)
            c["withdrawn"], c["note"] = True, "got it themselves" if got else "nobody came"
            contracts.put(world, contracts.OFFER, c, key=f"{c['for']}|{c['kind']}", status="withdrawn")
            todos.call_off(world, c["for"], c["kind"])
            closed.append(c["cid"])
    return closed


def requests_view(world, viewer: str = "") -> List[Dict[str, Any]]:
    """给客户端：委托列表；viewer 手上有没有能交的。"""
    from narration import pretty

    held = {}
    if viewer:
        for r in world.run_query(
            """
            MATCH (:Person {name: $v})-[:HAS_ITEM]->(i:Item)
            UNWIND [toLower(coalesce(i.item_kind, '')), toLower(coalesce(i.archetype, ''))] AS k
            WITH k, i WHERE k <> ''
            RETURN k, collect(i.name) AS items
            """,
            v=viewer,
        ) or []:
            held[r["k"]] = r["items"]
    import commissions

    out = []
    for req in recent_requests(world, 20):
        out.append({
            "id": req["id"],
            "poster": req["poster"],
            "kind": req["kind"],
            "reward": int(req.get("reward") or 0),
            "status": req.get("status") or "open",
            "reason": req.get("reason") or "",
            "taker": req.get("taker") or "",
            "note": req.get("note") or "",
            # 点开看的详情和能做的事（和点人 → Commissions 里的那一条一样）；做不了什么的没有
            "offer": commissions.request_row(world, viewer, req) if viewer and req.get("status") == "open" else None,
            "you_have": [pretty(i) for i in held.get(req["kind"], [])],
            "line": f"{pretty(req['poster'])} needs {req['kind']}"
                    + (f" - pays {int(req.get('reward') or 0)} cash" if req.get("reward") else " - no pay, just a favour"),
        })
    return out


def prompt_text(world, me: str) -> str:
    """决策 prompt：别人在求什么、还没人接的（自己接下的在待办清单上，不重复）。
    带上算账要的数：那类东西市价多少、他现在付不付得出说好的报酬、她手上有没有现成的（交出去就没了）。"""
    lines = []
    for r in open_requests(world, exclude=me):
        if r.get("taker"):
            continue
        promised = int(r.get("reward") or 0)
        if promised:
            can = min(promised, _coins(world, r["poster"]))
            pay = f"pays {promised} cash" + (f", but has only {can}" if can < promised else "")
        else:
            import free_help

            free = free_help.board(world, me, r)
            if not free:
                continue  # 没有酬劳，他也没有白帮的道理
            pay = f"no pay, but {free_help.WHY[free]}"
        worth = f"; one is worth about {_price(world, r['kind'])}"
        mine = f"; you have {_held(world, me, r['kind'])}" if _held(world, me, r["kind"]) else ""
        lines.append(f"- {r['poster']} needs {r['kind']} ({pay}{worth}{mine}). "
                     f"Help with goal Fulfil request, target {r['poster']}.")
    return "\n".join(lines[:6])


def migrate(world) -> int:
    """旧存档：(:Request {poster, kind, ...}) 节点换成 deliver 契约，然后删掉。
    只认引擎委托板的那种（有 poster）。"""
    import contracts

    rows = world.run_query("MATCH (r:Request) WHERE r.poster IS NOT NULL RETURN properties(r) AS r") or []
    for row in rows:
        r = dict(row.get("r") or {})
        status = {"open": "open", "done": "done", "cancelled": "withdrawn"}.get(str(r.get("status") or ""), "withdrawn")
        taker = str(r.get("taker") or "")
        if taker and str(r.get("status") or "") == "open":
            continue  # 对话里答应的：答应的人身上本来就记着一条（下次写回时成了契约），不重复
        todo = {"type": "deliver", "for": str(r.get("poster") or ""), "kind": str(r.get("kind") or ""),
                "what": str(r.get("kind") or ""), "why": str(r.get("reason") or ""),
                "since": float(r.get("created") or 0), "source": "promise" if taker and status == "open" else "board",
                "pay": int(r.get("reward") or 0), "had": 0}
        if r.get("paid") is not None:
            todo["paid"] = int(r.get("paid") or 0)
        if not todo["for"] or not todo["kind"]:
            continue
        contracts.put(world, taker, todo, key=f"{todo['for']}|{todo['kind']}", status=status)
    if rows:
        world.run_query("MATCH (r:Request) WHERE r.poster IS NOT NULL DETACH DELETE r")
    return len(rows)
