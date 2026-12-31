"""
约定（deal）：只有一种——谁答应让一个目标成立（goal：一串条件，写法和规划器的目标一样），谁付钱。

  条款：
    goal   by 答应让 conditions 成立（for 是得到好处的人）：进 by 的待办，目标就是 Achieve conditions，
           他的规划器自己找办法（做、买、采、走过去递……）。对话里答应"做一件事"（do）的，目标是那个动作（task）。
    pay    by 付 for 几张钞票：成交时就从 by 手上押出来（钱得一开始就准备好），
           for 办成了 by 要的那些目标时放给他（按办成的比例），没办成的退回给 by。
    right  使用权：for 可以为这笔约定用 by 的东西（item 那一件，或 what 那一类最多 count 件）。
           图里是 (:Item)-[:ENTRUSTED {deal}]->(:Person)：拿着、用着不算偷，交过去也还是主人的（social.pl / ownership.pl）。
  双方各做一点（both_sides）：当场交不了的，接活的人先备好（prep），备好了对方来成交的地方取（prep + come），
    人到了当场交；提前在别处碰上交掉了，前两步就不用了。
  备好的归委托人（_put_by）：东西做出来那一刻就是她的，只是还在办的人手上放着（记在条款的 kept）；
    他不能拿去卖、用、给别人。没交成（撤了、作废了）、或者交的是另一件，剩在他手上的又归他。
  step：一个目标要等更早一步的目标都了结了才进待办（"先把信给他、他再送去"）。

  对话、规则里说的老写法成交时换成这几种（agreements.py / dialogue_service.py 照旧用 term()）：
    give what×count → goal：for 手上那一类比成交时多 count 件（或者点名的那一件到了 for 手上）
    do             → goal：那个动作（todos.task_goal）
    lend / let_take → right

谁办成的（check，每个动作之后）：
  - 目标在某人的动作之后成立了：是 by 的动作（或者 by 准对方从他那里自取、对方自己拿了）→ 记成 by 办成的。
    转包算本人的：他在另一笔里替别人办成的，那个人欠的目标此刻也成立了，也算那个人办成的。
  - 不是 by 让它成立的：能累加的（手上多几件）基准往上挪，他还欠着；状态类的（在某处、修好了……）就不用办了（moot），谁也没违约。

了结：
  - 目标都了结了：押着的钱按办成的比例放给办的人，其余退回；使用权收回——卖家的东西到了买的人手上就归买的人，
    借出去还在用的人手上的，他的待办上加一条"还给主人"。
  - 办的人放下 / 没办成（todos.settle 报来）：整笔作废，押着的钱退回，借出去的东西直接还回去。
  - 撤单（call_off，如等太久：规则 tick 里按 deadline 撤）：办成的照比例付，没办的撤掉，其余同上。
存：一个 :Contract（kind = deal，from = 第一个人（付钱的那方），to = 第二个人，deadline，data = 整笔）。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

KIND = "deal"
KINDS = ("pay", "give", "do", "lend", "let_take", "goal", "right")
ENTRUSTED = "ENTRUSTED"
MAX_TERMS = 8
OPEN, DONE, MOOT = "open", "done", "moot"


# ---------- 条款 ----------

def term(kind: str, by: str, for_whom: str, *, what: str = "", count: int = 1, cash: int = 0,
         do: Optional[Dict[str, str]] = None, step: int = 1, item: str = "") -> Dict[str, Any]:
    """老写法的一条（对话里谈的）：pay / give / do / lend / let_take，成交时换成 goal / pay / right。"""
    t: Dict[str, Any] = {"kind": kind, "by": by, "for": for_whom, "step": max(1, int(step or 1))}
    if kind == "pay":
        t["cash"] = max(0, int(cash or 0))
    elif kind == "do":
        t["do"] = dict(do or {})
    else:
        t["what"] = str(what or "")
        t["count"] = max(1, int(count or 1))
        if item:
            t["item"] = str(item)
    return t


def goal(by: str, for_whom: str, conditions: List[Dict[str, Any]], *, step: int = 1) -> Dict[str, Any]:
    return {"kind": "goal", "by": by, "for": for_whom, "conditions": list(conditions), "step": max(1, int(step or 1))}


def right(owner: str, user: str, *, item: str = "", what: str = "", count: int = 1) -> Dict[str, Any]:
    t: Dict[str, Any] = {"kind": "right", "by": owner, "for": user, "count": max(1, int(count or 1))}
    if item:
        t["item"] = item
    else:
        t["what"] = str(what or "")
    return t


def circular(terms: List[Dict[str, Any]]) -> str:
    """一样东西在约定里转了一圈回到自己手上（Ren 给 Pia、Pia 又给 Ren）：返回转圈的那个人，没有返回 ""。"""
    gives = [(str(t.get("by")), str(t.get("for")), _thing(t)) for t in terms if _thing(t)]
    for what in {w for _, _, w in gives}:
        nxt: Dict[str, List[str]] = {}
        for a, b, w in gives:
            if w == what:
                nxt.setdefault(a, []).append(b)
        for start in nxt:
            seen, todo = set(), list(nxt[start])
            while todo:
                p = todo.pop()
                if p == start:
                    return start
                if p not in seen:
                    seen.add(p)
                    todo += nxt.get(p, [])
    return ""


def _thing(t: Dict[str, Any]) -> str:
    """这一条让 for 得到的那类东西（give 的 what；goal 里 has_item for kind:x 的 x）。"""
    if t.get("kind") == "give":
        return str(t.get("what") or "").lower().removeprefix("kind:")
    if t.get("kind") == "goal":
        for c in t.get("conditions") or []:
            if c.get("op") == "has_item" and c.get("person") == t.get("for"):
                return str(c.get("item") or "").lower().removeprefix("kind:")
    return ""


def countable(conditions: List[Dict[str, Any]]) -> bool:
    """能累加的目标：全是"手上某类东西至少几件"——别人让它成立了，基准往上挪，还欠着。"""
    return bool(conditions) and all(
        c.get("op") == "has_item" and str(c.get("item") or "").lower().startswith("kind:") for c in conditions)


def describe(t: Dict[str, Any]) -> str:
    """一条条款的大白话（英文，进提示词和客户端灰字）。"""
    by, to = t["by"], t["for"]
    k = t["kind"]
    if t.get("text"):
        return str(t["text"])
    if k == "pay":
        return f"{by} pays {to} {t['cash']} cash"
    if k == "right":
        thing = t.get("item") or f"{t.get('count', 1)} {str(t.get('what') or '').replace('_', ' ')}"
        return f"{to} may use {by}'s {thing}"
    import when

    at = f" ({t['at_said']})" if t.get("at_said") else ""
    if when.window(t):
        at = f" {when.say(t)}"
    if t.get("task"):
        said = str(t.get("said") or t["task"].get("target_entity"))
        if said.startswith((f"tell {to} ", f"meet {to} ")):
            return f"{by} will {said}{at}"  # 回去告诉他：不说两遍他
        return f"{by} will {said} for {to}{at}"
    return f"{by} will see that {_conds_text(t.get('conditions') or [])}{at}"


def _conds_text(conds: List[Dict[str, Any]]) -> str:
    out = []
    for c in conds:
        op = c.get("op")
        if op == "has_item":
            item = str(c.get("item") or "")
            if item.lower().startswith("kind:"):
                n, base = int(c.get("count") or 1), int(c.get("base") or 0)  # "至少几件"说成"再多几件"
                out.append(f"{c.get('person')} has {n - base} more {item[5:].replace('_', ' ')}" if 0 < base < n
                           else f"{c.get('person')} has {n} {item[5:].replace('_', ' ')}")
            else:
                out.append(f"{c.get('person')} has {item}")
        elif op in ("item_at", "person_at"):
            out.append(f"{c.get('entity') or c.get('person')} is at {c.get('location')}")
        elif op in ("prop_eq", "prop_gte", "prop_lte"):
            out.append(f"{c.get('entity')}'s {c.get('prop')} is {c.get('value')}")
        else:
            out.append(str(op))
    return " and ".join(out) or "it is done"


def summary(deal: Dict[str, Any]) -> str:
    """整笔：一步一步（同一步用 and，先后用 then），办完的带 (done)。钱和使用权放在最前面。"""
    head = [describe(t) for t in deal.get("terms") or [] if t["kind"] in ("pay", "right")]
    steps: Dict[int, List[str]] = {}
    for t in deal.get("terms") or []:
        if t["kind"] != "goal":
            continue
        mark = {DONE: " (done)", MOOT: " (no longer needed)"}.get(t.get("state"), "")
        steps.setdefault(int(t.get("step") or 1), []).append(describe(t) + mark)
    body = " → ".join(" and ".join(v) for _, v in sorted(steps.items()))
    return "; ".join(x for x in ["; ".join(head), body] if x)


def shown(deal: Dict[str, Any]) -> List[str]:
    """聊天框里的小字：一条条款一行，约了时间的另起一行写在后面（几条同一个时间只写一次）。"""
    import when

    out: List[str] = []
    terms = deal.get("terms") or []
    for n, t in enumerate(terms):
        out.append(describe({k: v for k, v in t.items() if k not in ("when", "win", "at_t", "at_said")}))
        at = when.say(t) or str(t.get("at_said") or "")
        after = terms[n + 1] if n + 1 < len(terms) else {}
        if at and at != (when.say(after) or str(after.get("at_said") or "")):
            out.append(at)
    return out


def _goals(deal: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [t for t in deal.get("terms") or [] if t.get("kind") == "goal"]


def _ready(deal: Dict[str, Any], t: Dict[str, Any]) -> bool:
    s = int(t.get("step") or 1)
    return all(x.get("state") in (DONE, MOOT) for x in _goals(deal) if int(x.get("step") or 1) < s)


def waiting_text(deal: Dict[str, Any], t: Dict[str, Any]) -> str:
    s = int(t.get("step") or 1)
    first = [describe(x) for x in _goals(deal) if int(x.get("step") or 1) < s and x.get("state") == OPEN]
    return "first " + "; ".join(first) if first else ""


def pick_up_at(deal: Dict[str, Any], who: str) -> str:
    """替 who 做的已经备好了，等他来取：在哪儿；还没好、不用来取的是 ""。"""
    for t in _goals(deal):
        if t.get("come") and t.get("by") == who and t.get("state") == OPEN and _ready(deal, t):
            return str(t["conditions"][0].get("location") or "")
    return ""


def waiting_for(deal: Dict[str, Any], who: str) -> List[Dict[str, str]]:
    """这笔里别人还没替 who 办成的：[{kind: 那类东西或那件事, by}]。"""
    out = []
    for t in _goals(deal):
        if t.get("for") == who and t.get("by") != who and t.get("state") == OPEN and not t.get("prep"):
            out.append({"kind": _thing(t) or describe(t), "by": str(t.get("by") or "")})
    return out


# ---------- 存取 ----------

def _id(deal: Dict[str, Any]) -> str:
    return f"deal|{'|'.join(deal['parties'])}|{float(deal.get('since') or 0):g}"


def save(world: Any, deal: Dict[str, Any]) -> None:
    deal.setdefault("id", _id(deal))
    a, b = (list(deal["parties"]) + [""])[:2]
    world.run_query(
        "MERGE (c:Contract {id: $id}) SET c.name = $id, c.from = $frm, c.to = $to, c.kind = $kind, c.key = $key, "
        "c.status = $status, c.since = $since, c.deadline = $deadline, c.item = '', c.data = $data",
        id=deal["id"], frm=a, to=b, kind=KIND, key=deal["id"], status=deal.get("status") or OPEN,
        since=float(deal.get("since") or 0), deadline=float(deal.get("deadline") or 0),
        data=json.dumps(deal, ensure_ascii=False),
    )


def load(world: Any, deal_id: str) -> Optional[Dict[str, Any]]:
    rows = world.run_query("MATCH (c:Contract {id: $id}) RETURN c.data AS d LIMIT 1", id=deal_id) or []
    try:
        d = json.loads(rows[0]["d"]) if rows else None
    except (TypeError, ValueError, KeyError):
        return None
    return d if isinstance(d, dict) else None


def open_deals(world: Any) -> List[Dict[str, Any]]:
    rows = world.run_query("MATCH (c:Contract {kind: $k, status: 'open'}) RETURN c.data AS d", k=KIND) or []
    out = []
    for r in rows:
        try:
            d = json.loads(r["d"])
        except (TypeError, ValueError, KeyError):
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


# ---------- 谈成 ----------

def _translate(world: Any, t: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """老写法 → goal / pay / right；认不得的返回 None。"""
    kind = t.get("kind")
    if kind in ("goal", "pay", "right"):
        return dict(t)
    by, to, step = str(t["by"]), str(t["for"]), int(t.get("step") or 1)
    if kind in ("lend", "let_take"):
        r = right(by, to, item=str(t.get("item") or ""), what=str(t.get("what") or ""), count=int(t.get("count") or 1))
        if kind == "lend":
            r["hand"] = True  # 借给他：他来要的时候主人递过去（ask_for），之后还回来
        return r
    if kind == "give":
        item = str(t.get("item") or "")
        if item:
            conds = [{"op": "has_item", "person": to, "item": item}]
        else:
            from todos import _kind

            what = str(t.get("what") or "")
            k = _kind(world, what) or what.lower().removeprefix("kind:")
            if not k:
                return None
            n = max(1, int(t.get("count") or 1))
            base = _held(world, to, k)
            conds = [{"op": "has_item", "person": to, "item": f"kind:{k}", "count": base + n, "base": base}]
        g = goal(by, to, conds, step=step)
        g["what"] = str(t.get("what") or item)
        g.update(_book(world, by, to, t.get("at")))  # 约好几日几点交：之前先把东西备在自己手上，到点再交（todos.prep_goal）
        for k2 in ("state", "given"):
            if t.get(k2):
                g[k2] = t[k2]
        return g
    if kind == "do":
        d = t.get("do") or {}
        import todos

        try:
            task, said = todos.task_goal(world, by, d.get("do", ""), d.get("what", ""), for_whom=to,
                                         about=d.get("about", ""))
        except Exception as e:  # noqa: BLE001
            logger.debug("deal do %r failed: %s", d, e)
            return None
        if task is None:
            logger.info("deal do %r ignored: %s", d, said)
            return None
        g = goal(by, to, [], step=step)
        g.update(task=task, said=said)
        booked = dict(d.get("booked") or {}) or _book(world, by, to, d.get("at"))
        if task.get("meet"):
            import when

            booked = when.pin(booked)  # 见面得有个准点
            if when.window(booked) is None:
                task.pop("meet")  # 没说什么时候：去一趟就是了
        g.update(booked)  # 约了几日几点办（「第 3 天 9 点去集市」）：进待办时带上，到点前不办
        return g
    return None


def _book(world: Any, by: str, to: str, said: Any) -> Dict[str, Any]:
    """约的时间 → 记到目标上的：认得出的是标签和一段时间（when.py）；认不出的（"when I feel like it"）原话记成
    at_said，清单上照样写出来，免得当成随时都行。"""
    if said in (None, ""):
        return {}
    import when
    from combat import now

    return when.book(world, said, now(world), by=by, to=to)


def _held(world: Any, who: str, kind: str) -> int:
    import stacks

    return stacks.held_any(world, who, kind)


def _named_items(conditions: List[Dict[str, Any]]) -> List[str]:
    out = []
    for c in conditions or []:
        for key in ("item", "entity"):
            v = str(c.get(key) or "")
            if v and not v.startswith("kind:") and not v.startswith("@"):
                out.append(v)
        for sub in c.get("of") or []:
            out += _named_items([sub])
    return list(dict.fromkeys(out))


def _owner(world: Any, item: str) -> str:
    """东西的主人（OWNS）；没主的是 ""。拿着的人不算：借来的、捡来的都不是他的，他给不了别人使用权。"""
    rows = world.run_query("MATCH (o:Person)-[:OWNS]->(:Item {name: $i}) RETURN o.name AS o LIMIT 1", i=item) or []
    return str(rows[0].get("o") or "") if rows else ""


def _shop_goods(world: Any, owner: str, kind: str) -> List[str]:
    """owner 的店面容器（shop: true）里那一类的东西（准买的人自取）。"""
    from job_board import IS_KIND

    rows = world.run_query(
        f"MATCH (:Person {{name: $o}})-[:OWNS]->(b:Item {{shop: true}})-[:CONTAINS]->(i:Item) WHERE {IS_KIND} "
        "RETURN i.name AS n ORDER BY i.name", o=owner, k=kind) or []
    return [str(r["n"]) for r in rows]


def _auto_rights(world: Any, terms: List[Dict[str, Any]], parties: Sequence[str] = ()) -> List[Dict[str, Any]]:
    """不用谁说的使用权（只有主人给得出，而且主人得是这笔约定的一方）：
      目标里点名的东西是约定里另一方的（托人带信：信是她的）→ 办的人可以用它；
      办的人要给对方某类东西、他的店面容器里就摆着 → 对方可以自取那么多件（店主不在也能买）。
    别人的东西（第三个人的、办的人自己借来的）不在这里给：那得主人自己答应。"""
    have = {(t["by"], t["for"], t.get("item") or t.get("what")) for t in terms if t["kind"] == "right"}
    out = []
    for t in terms:
        if t["kind"] != "goal" or t.get("task"):
            continue
        for item in _named_items(t["conditions"]):
            owner = _owner(world, item)
            if owner and owner != t["by"] and owner in parties and (owner, t["by"], item) not in have:
                r = right(owner, t["by"], item=item)
                r["hand"] = True
                out.append(r)
                have.add((owner, t["by"], item))
        thing = _thing(t)
        if thing and _shop_goods(world, t["by"], thing) and (t["by"], t["for"], thing) not in have:
            n = 1
            for c in t["conditions"]:
                if c.get("op") == "has_item" and c.get("count"):
                    n = max(1, int(c["count"]) - _held(world, t["for"], thing))
            out.append(right(t["by"], t["for"], what=thing, count=n))
            have.add((t["by"], t["for"], thing))
    return out


def make(world: Any, parties: Sequence[str], terms: List[Dict[str, Any]], *, now: float, location: str = "",
         memory: Any = None, done: Optional[Dict[int, str]] = None, type_: str = "",
         deadline: Optional[float] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """记一笔约定。返回 (约定, 给人看的一句)；记不成返回 (None, 原因)。
    钱成交时就押出来：付钱的人拿不出这么多，这笔不成。"""
    import money

    parties = [str(p) for p in parties if str(p)]
    who = set(parties)
    out: List[Dict[str, Any]] = []
    for t in terms or []:
        if not isinstance(t, dict) or t.get("kind") not in KINDS:
            continue
        by, to = str(t.get("by") or ""), str(t.get("for") or "")
        if by == to or by not in who or to not in who:
            continue
        x = _translate(world, t)
        if x is None:
            continue
        if x["kind"] == "pay" and int(x.get("cash") or 0) <= 0:
            continue
        if x["kind"] == "goal" and not x.get("conditions") and not x.get("task"):
            continue
        out.append(x)
    _meet_both(out)
    for n, item in (done or {}).items():
        if 0 <= n < len(out) and out[n]["kind"] == "goal":
            out[n].update(state=DONE, given=item, done_by=out[n]["by"])
    if not any(t["kind"] == "goal" for t in out):
        return None, "nothing to be done"
    loop = circular(out)
    if loop:
        return None, f"It would come straight back to {loop}: that deal goes round in a circle"
    out += _auto_rights(world, out, parties)
    out = out[:MAX_TERMS]
    owe: Dict[str, int] = {}
    for t in out:
        if t["kind"] == "pay":
            owe[t["by"]] = owe.get(t["by"], 0) + int(t["cash"])
    for payer, n in owe.items():
        if money.have(world, payer) < n:
            return None, f"{payer} can't pay the {n} cash"
    deal: Dict[str, Any] = {"type": KIND, "parties": list(parties), "since": float(now), "at": location,
                            "status": OPEN, "terms": out}
    if type_:
        deal["contract"] = type_
    if deadline:
        deal["deadline"] = float(deadline)
    deal["id"] = base = _id(deal)
    again = 2
    while (load(world, deal["id"]) or {}).get("status") == OPEN:  # 同一刻又谈一笔（表停着时玩家连着买）：别盖掉还没办完的，押着的钱会丢
        deal["id"], again = f"{base}|{again}", again + 1
    for n, t in enumerate(out):
        t["n"] = n
        t.setdefault("state", OPEN)
    for t in out:
        if t["kind"] == "pay":
            t["held"] = money.hold(world, t["by"], int(t["cash"]))
    _grant(world, deal)
    notes = _advance(world, deal, now=now)
    save(world, deal)
    text = "Deal: " + summary(deal)
    if memory is not None:
        for me in parties:
            others = [p for p in parties if p != me]
            try:
                memory.add(me, f"I made a deal with {' and '.join(others)}" + (f" at {location}" if location else "")
                           + ": " + summary(deal) + ".", type="promise", location=location, actor=others[0])
            except Exception:  # noqa: BLE001
                pass
    return deal, "; ".join([text] + notes)


def _meet_both(terms: List[Dict[str, Any]]) -> None:
    """约好见面是两个人的事：一个人答应去，另一个也得去（没单独说的补上一条）。就地改。"""
    for t in [t for t in terms if (t.get("task") or {}).get("meet")]:
        place = t["task"].get("target_entity")
        same = next((x for x in terms if x is not t and x.get("by") == t["for"] and x.get("task")
                     and x["task"].get("goal") == "Go to location" and x["task"].get("target_entity") == place), None)
        if same is None:
            terms.append(dict(t, by=t["for"], **{"for": t["by"]}, task=dict(t["task"], meet=t["by"]),
                              said=f"meet {t['by']} at {place}"))
        elif not same["task"].get("meet"):
            same["task"] = dict(same["task"], meet=t["by"])
            same.update({k: t[k] for k in ("when", "win") if k in t}, said=f"meet {t['by']} at {place}")


def set_time(world: Any, deal: Dict[str, Any], who: str, booked: Dict[str, Any], *, delayed: bool = False) -> bool:
    """说好 who 什么时候办完：记在他眼下该办的那一条上（备好、或者直接交），约定和待办一起改。"""
    import todos

    t = next((t for t in _goals(deal) if t["by"] == who and t.get("state") == OPEN and t.get("todo") and _ready(deal, t)), None)
    if t is None:
        return False
    for k in ("when", "win", "at_t", "at_said"):
        t.pop(k, None)
    t.update(booked)
    if deal.get("deadline") and booked.get("win"):
        deal["deadline"] = max(float(deal["deadline"]), float(booked["win"][1]))  # 说好了时间的，等到那时候
    save(world, deal)
    return todos.set_time(world, who, t["todo"], booked, delayed=delayed)


def both_sides(world: Any, deal: Dict[str, Any], where: str, *, now: float = 0.0) -> str:
    """当场没交成的一样东西，两边都记上要做的事：by 在 where 备好 → for 到 where 来取 → 交给他。
    玩家自己定去不去，不给他派事；有好几件要办的、不是东西的，照旧。返回给人看的一句（没加就是 ""）。"""
    import when
    from inner_life import is_player_name

    todo = [t for t in _goals(deal) if t.get("state") == OPEN]
    if deal.get("status") != OPEN or not where or len(todo) != 1 or len(todo[0].get("conditions") or []) != 1:
        return ""
    t = todo[0]
    by, to, c = str(t["by"]), str(t["for"]), dict(t["conditions"][0])
    if t.get("task") or t.get("prep") or c.get("op") != "has_item" or c.get("person") != to \
            or when.window(t) or t.get("at_said") or is_player_name(world, by) or is_player_name(world, to):
        return ""
    item = str(c.get("item") or "")
    ready = {"op": "has_item", "person": by, "item": item}
    thing = item
    if item.lower().startswith("kind:"):
        n = max(1, int(c.get("count") or 1) - int(c.get("base") or 0))
        ready["count"] = n + _others_held(world, by, item[5:].lower())  # 替别人放着的不算；之后跟着变（_recount）
        thing = f"{n} {item[5:].replace('_', ' ')}"
    first = goal(by, to, [ready, {"op": "person_at", "person": by, "location": where}], step=1)
    first.update(prep=True, item=item, units=n if item.lower().startswith("kind:") else 0,
                 text=f"{by} will have {thing} ready at {where}")
    come = goal(to, by, [{"op": "person_at", "person": to, "location": where}], step=2)
    come.update(prep=True, come=True, text=f"{to} will come to {where} for it")
    t["step"] = 3
    for x in (first, come):
        x.update(n=len(deal["terms"]), state=OPEN)
        deal["terms"].append(x)
    _advance(world, deal, now=now)
    save(world, deal)
    return f"{first['text']}, then {come['text']}"


def _others_held(world: Any, who: str, kind: str) -> int:
    """who 手上这一类里归别人的有几件。"""
    from job_board import IS_KIND

    rows = world.run_query(f"MATCH (:Person {{name: $w}})-[:HAS_ITEM]->(i:Item) WHERE {IS_KIND} "
                           "AND EXISTS { MATCH (o:Person)-[:OWNS]->(i) WHERE o.name <> $w } RETURN count(i) AS n",
                           w=who, k=kind) or []
    return int(rows[0].get("n") or 0) if rows else 0


def _recount(world: Any, deal: Dict[str, Any], t: Dict[str, Any]) -> None:
    """备好那一步的件数 = 要的 + 手上此刻替别人放着的：别人的多了、取走了，跟着改。"""
    import todos

    if not t.get("units") or t.get("state") != OPEN:
        return
    want = int(t["units"]) + _others_held(world, t["by"], str(t["item"])[5:].lower())
    if int(t["conditions"][0].get("count") or 1) == want:
        return
    t["conditions"] = [dict(t["conditions"][0], count=want)] + list(t["conditions"][1:])
    if t.get("todo"):
        todos.update_goal(world, t["by"], t["todo"], {"goal": "Achieve", "conditions": list(t["conditions"])})
    save(world, deal)


def _recount_all(world: Any, by: str) -> None:
    for d in open_deals(world):
        for t in _goals(d):
            if t.get("prep") and t["by"] == by:
                _recount(world, d, t)


def _keep_for(world: Any, by: str, to: str, item: str, n: int) -> List[str]:
    """by 手上他自己的（或没主的）这样东西，划 n 件归 to，还放在 by 手上。返回划了哪几件。
    那几件记着 kept：替人放着的，规划时只递给主人（动作 give 的 plan_requires）。
    成叠的（钱）不划：一叠里分不出哪张是谁的。玩家手上的不动：他自己定给哪一件。"""
    import stacks
    from inner_life import is_player_name
    from job_board import IS_KIND

    kind = item[5:].lower() if item.lower().startswith("kind:") else ""
    if n <= 0 or kind in stacks.stackable_kinds() or is_player_name(world, by):
        return []
    which = IS_KIND if kind else "i.name = $i"
    rows = world.run_query(
        f"MATCH (:Person {{name: $b}})-[:HAS_ITEM]->(i:Item) WHERE {which} "
        "AND NOT EXISTS { MATCH (o:Person)-[:OWNS]->(i) WHERE o.name <> $b } "
        "WITH i ORDER BY i.name LIMIT $n MATCH (t:Person {name: $t}) OPTIONAL MATCH (:Person)-[r:OWNS]->(i) DELETE r "
        "MERGE (t)-[:OWNS]->(i) SET i.kept = true RETURN DISTINCT i.name AS n", b=by, t=to, n=int(n), **({"k": kind} if kind else {"i": item})) or []
    return [str(r["n"]) for r in rows]


def _put_by(world: Any, deal: Dict[str, Any], t: Dict[str, Any]) -> List[str]:
    """t.by 替 t.for 弄的东西到手了：归 t.for，先放在 t.by 身上（t.kept）。返回记进日志的话。
    备齐了，他的待办就改成把这几件交到她手上（不再按类数件数：她中间自己弄到、用掉几件都不相干）。"""
    import todos

    conds = t.get("conditions") or []
    if len(conds) != 1 or conds[0].get("op") != "has_item" or conds[0].get("person") != t["for"]:
        return []
    c = conds[0]
    had = list(t.get("kept") or [])
    kept = [i for i in had if _holder(world, i) in (t["by"], t["for"])]  # 丢了、被偷了的：还得再弄
    _let_go(world, [i for i in had if i not in kept])
    want = max(1, int(c.get("count") or 1) - int(c.get("base") or 0))
    new = _keep_for(world, t["by"], t["for"], str(c.get("item") or ""), want - len(kept))
    t["kept"] = kept + new
    if t["kept"] != had and t.get("todo"):
        exact = [{"op": "has_item", "person": t["for"], "item": i} for i in t["kept"]]
        todos.update_goal(world, t["by"], t["todo"],
                          {"goal": "Achieve", "conditions": exact if len(exact) >= want else list(conds)})
    return [f"{', '.join(new)} is {t['for']}'s now; {t['by']} keeps it for them"] if new else []


def _handed(world: Any, t: Dict[str, Any]) -> bool:
    """替她放着的那几件都到她手上了。"""
    kept = t.get("kept") or []
    c = (t.get("conditions") or [{}])[0]
    return bool(kept) and len(kept) >= int(c.get("count") or 1) - int(c.get("base") or 0) \
        and all(_holder(world, i) == t["for"] for i in kept)


def _let_go(world: Any, items: List[str]) -> None:
    if items:
        world.run_query("MATCH (i:Item) WHERE i.name IN $items REMOVE i.kept", items=items)


def _unkeep(world: Any, deal: Dict[str, Any]) -> None:
    """了结了还剩在办的人手上的：不是交过去的那件，又归他。"""
    for t in _goals(deal):
        _let_go(world, list(t.get("kept") or []))
        left = [i for i in t.get("kept") or [] if _holder(world, i) == t["by"]]
        if left:
            world.run_query("MATCH (:Person {name: $o})-[r:OWNS]->(i:Item) WHERE i.name IN $items DELETE r "
                            "WITH i MATCH (b:Person {name: $b}) MERGE (b)-[:OWNS]->(i)", o=t["for"], b=t["by"], items=left)


def _no_need(world: Any, deal: Dict[str, Any], t: Dict[str, Any]) -> None:
    """东西已经交到了：备好、来取那两步不用做了。"""
    import todos

    if t.get("prep"):
        return
    for x in _goals(deal):
        if x.get("prep") and x.get("state") == OPEN:
            x.update(state=MOOT, why="handed over already")
            if x.get("todo"):
                todos.close(world, x["by"], x["todo"], status="cancelled")


def in_return(world: Any, deal_id: str, by: str, to: str) -> str:
    """这笔里 to 拿什么换 by 办的事（付钱、替他办的事）；白帮忙的是 ""。"""
    deal = load(world, deal_id) or {}
    return "; ".join(describe(t) for t in deal.get("terms") or []
                     if t["kind"] in ("pay", "goal") and not t.get("prep") and t["by"] == to and t["for"] == by)


def how_got(world: Any, who: str, item: str) -> str:
    """这一件是哪笔约定换来的：照约定写清楚；不是约定来的（捡的、送的）是 ""。"""
    rows = world.run_query("MATCH (c:Contract {kind: $k}) WHERE c.data CONTAINS $piece RETURN c.data AS d "
                           "ORDER BY c.since DESC LIMIT 5", k=KIND, piece=json.dumps(str(item), ensure_ascii=False)) or []
    for r in rows:
        try:
            deal = json.loads(r["d"])
        except (TypeError, ValueError, KeyError):
            continue
        if any(item in (t.get("moved") or []) and t.get("for") == who for t in _goals(deal)):
            others = " and ".join(p for p in deal.get("parties") or [] if p != who)
            terms = "; ".join(describe(t) for t in deal["terms"] if t["kind"] in ("pay", "goal") and not t.get("prep"))
            state = "Everyone has done their part: that deal is finished" if deal.get("status") == DONE else "The deal is still open"
            return f"it is what you agreed with {others} ({terms}). {state}."
    return ""


# ---------- 使用权 ----------

def _grant(world: Any, deal: Dict[str, Any]) -> None:
    """使用权落到图里：点名的那一件；某一类的，主人名下（或店面容器里）这一类的每一件都挂上，用够数再收回。"""
    from job_board import IS_KIND

    for t in deal["terms"]:
        if t["kind"] != "right":
            continue
        if t.get("item"):  # 只有主人给得出：不是 by 的东西，这一条不算数
            items = [t["item"]] if _owner(world, t["item"]) == t["by"] else []
            if not items:
                t["refused"] = f"{t['item']} is not {t['by']}'s to lend"
        else:
            kind = str(t.get("what") or "").lower().removeprefix("kind:")
            rows = world.run_query(
                f"MATCH (:Person {{name: $o}})-[:OWNS]->(i:Item) WHERE {IS_KIND} AND coalesce(i.item_kind, '') <> 'cash' "
                "RETURN i.name AS n ORDER BY i.name", o=t["by"], k=kind) or []
            items = [str(r["n"]) for r in rows]
        t["items"] = items
        t["had"] = {i: _holder(world, i) for i in items}
        if items:
            world.run_query(
                f"MATCH (i:Item) WHERE i.name IN $items MATCH (p:Person {{name: $to}}) "
                f"MERGE (i)-[r:{ENTRUSTED} {{deal: $deal}}]->(p)",  # 每笔约定各一条：不动别的约定给的
                items=items, to=t["for"], deal=deal["id"])


def _holder(world: Any, item: str) -> str:
    rows = world.run_query("MATCH (h:Person)-[:HAS_ITEM]->(:Item {name: $i}) RETURN h.name AS h LIMIT 1", i=item) or []
    return str(rows[0]["h"]) if rows else ""


def _release(world: Any, deal: Dict[str, Any]) -> None:
    world.run_query(f"MATCH (:Item)-[r:{ENTRUSTED} {{deal: $deal}}]->(:Person) DELETE r", deal=deal["id"])


def _use_up(world: Any, deal: Dict[str, Any]) -> None:
    """某一类的使用权：用的人手上已经拿到那么多件了，剩下的收回（准拿一碗就只能拿一碗）。"""
    for t in deal["terms"]:
        if t["kind"] != "right" or t.get("item") or t.get("spent"):
            continue
        items = list(t.get("items") or [])
        taken = [i for i in items if _holder(world, i) == t["for"] and (t.get("had") or {}).get(i) != t["for"]]
        if len(taken) >= int(t.get("count") or 1):
            rest = [i for i in items if i not in taken]
            world.run_query(f"MATCH (i:Item)-[r:{ENTRUSTED} {{deal: $deal}}]->(:Person) WHERE i.name IN $rest DELETE r",
                            deal=deal["id"], rest=rest)
            t["spent"] = True
            t["taken"] = taken


def may_use(world: Any, user: str, item: str) -> bool:
    rows = world.run_query(
        f"MATCH (:Item {{name: $i}})-[r:{ENTRUSTED}]->(:Person {{name: $u}}) RETURN count(r) AS n", i=item, u=user) or []
    return bool(rows) and int(rows[0].get("n") or 0) > 0


def rights_of(world: Any, user: str) -> List[str]:
    """user 现在有使用权的东西（规划时不算"别人的"）。"""
    rows = world.run_query(f"MATCH (i:Item)-[:{ENTRUSTED}]->(:Person {{name: $u}}) RETURN i.name AS n", u=user) or []
    return [str(r["n"]) for r in rows]


# ---------- 往前走 ----------

def _add_todo(world: Any, deal: Dict[str, Any], t: Dict[str, Any], *, now: float) -> bool:
    import todos
    import when

    tag = {"deal": deal["id"], "term": t["n"]}
    tag.update(when.carried(t))  # 约好的时间
    if (t.get("task") or {}).get("meet"):
        tag["meet"] = t["task"]["meet"]
    why = f"our deal: {summary(deal)}"[:200]
    if t.get("task"):
        task, text_ = t["task"], t.get("said") or ""
    else:
        task = {"goal": "Achieve", "conditions": list(t["conditions"])}
        text_ = "see that " + _conds_text(t["conditions"])
    todo = todos.add_task(world, t["by"], t["for"], task, now=now, text_=text_, why=why, source="deal", extra=tag)
    if not todo:
        return False
    t["todo"] = todos.key(todo)
    return True


def _advance(world: Any, deal: Dict[str, Any], *, now: float = 0.0) -> List[str]:
    """轮到的目标进待办（没轮到的标上在等什么）；目标全了结了就结账。"""
    import todos

    for t in _goals(deal):
        if t.get("state") != OPEN:
            continue
        if not t.get("todo"):  # 没轮到的也记上（清单上写着在等什么，不进候选）
            if not _add_todo(world, deal, t, now=now):
                t["state"] = MOOT  # 对不上世界（没这个东西、这个动作）：这一条不算数
                t["why"] = "can't be done here"
                continue
        if t.get("todo"):
            want = "" if _ready(deal, t) else waiting_text(deal, t)
            if (t.get("waiting") or "") != want:
                todos.set_waiting(world, t["by"], t["todo"], want)
                t["waiting"] = want
    if all(t.get("state") in (DONE, MOOT) for t in _goals(deal)):
        return _finish(world, deal, status=DONE)
    return []


def _shares(deal: Dict[str, Any]) -> Dict[str, Dict[str, int]]:
    """付钱的人 → {办的人: 办成了几个替他办的目标}，加 "" = 不用办了的几个。"""
    out: Dict[str, Dict[str, int]] = {}
    for t in _goals(deal):
        if t.get("prep"):
            continue  # 备好、来取不另算钱：钱是交到了才给的
        row = out.setdefault(t["for"], {})
        if t.get("state") == DONE:
            row[t["by"]] = row.get(t["by"], 0) + 1
        else:
            row[""] = row.get("", 0) + 1
    return out


def _pay_out(world: Any, deal: Dict[str, Any], *, keep_done: bool = True) -> List[str]:
    """押着的钱：按办成的比例放给办的人（keep_done=False：谁也不给），其余退回给付钱的人。"""
    import money

    notes = []
    shares = _shares(deal)
    for t in deal["terms"]:
        if t["kind"] != "pay" or t.get("state") != OPEN:
            continue
        held = int(t.get("held") or 0)
        row = shares.get(t["by"], {})
        total = sum(row.values())
        doers = {k: v for k, v in row.items() if k and k == t["for"]} if keep_done else {}
        part = int(round(held * doers.get(t["for"], 0) / total)) if total else 0
        if part > 0:
            money.release(world, t["for"], part)
            notes.append(f"{t['by']} paid {t['for']} {part} cash")
        if held - part > 0:
            money.release(world, t["by"], held - part)
            if part:
                notes.append(f"{t['by']} got {held - part} cash back")
        t.update(state=DONE if part else MOOT, paid=part)
    return notes


def _finish(world: Any, deal: Dict[str, Any], *, status: str, breaker: str = "", why: str = "",
            settled: str = "") -> List[str]:
    """结账：放钱 / 退钱；使用权收回，东西归属理清。settled：正在了结的那条待办（由报来的人记结局，这里不动）。"""
    import todos

    notes = _pay_out(world, deal, keep_done=not breaker)
    _unkeep(world, deal)
    _use_up(world, deal)
    for t in deal["terms"]:
        if t["kind"] != "right":
            continue
        owner, user = t["by"], t["for"]
        for item in t.get("items") or []:
            holder = _holder(world, item)
            sold = any(g.get("by") == owner and g.get("for") == holder and g.get("state") == DONE
                       and _thing(g) and item in (t.get("taken") or t.get("items") or []) for g in _goals(deal))
            if holder and holder != owner and sold:
                world.run_query(  # 卖家的东西到了买的人手上：归买的人
                    "MATCH (i:Item {name: $i}) OPTIONAL MATCH (o:Person)-[r:OWNS]->(i) DELETE r WITH i "
                    "MATCH (b:Person {name: $b}) MERGE (b)-[:OWNS]->(i)", i=item, b=holder)
            elif holder == user and holder != owner:
                if breaker:  # 不办了：借出去的直接还回去
                    world.run_query(
                        "MATCH (:Person {name: $u})-[r:HAS_ITEM]->(i:Item {name: $i}) MATCH (o:Person {name: $o}) "
                        "DELETE r MERGE (o)-[:HAS_ITEM]->(i)", u=user, i=item, o=owner)
                    notes.append(f"{user} gave {owner} back {item}")
                else:
                    todos.add_task(world, user, owner, {"goal": "Achieve", "conditions": [
                        {"op": "has_item", "person": owner, "item": item}]},
                        now=float(deal.get("since") or 0), text_=f"give {item} back to {owner}",
                        why=f"borrowed for our deal", source="return")
    for t in _goals(deal):
        if t.get("state") == OPEN:
            t["state"] = MOOT
            if t.get("todo") and t["todo"] != settled:  # 违约的人剩下的几条也撤掉，免得一直挂着
                todos.close(world, t["by"], t["todo"], status="cancelled")
    deal["status"] = status
    if breaker:
        deal["broken_by"] = breaker
    if why:
        deal["why"] = why
    _release(world, deal)
    save(world, deal)
    if why:
        notes.insert(0, f"The deal is off ({why})")
    return notes


# ---------- 谁办成的：每个动作之后看一遍 ----------

def _holds(world: Any, t: Dict[str, Any]) -> bool:
    from graph_ops import check_all

    try:
        ok, _ = check_all(world, list(t.get("conditions") or []), {})
    except Exception:  # noqa: BLE001
        return False
    return bool(ok)


def check(world: Any, actor: str = "", *, now: float = 0.0) -> List[str]:
    """一个动作之后（actor 做的；"" = 时间过去 / 规则改的）：开着的约定里成立了的目标记下来是谁办成的。"""
    notes: List[str] = []
    hits = []  # (约定, 条款) 此刻成立了的
    if actor:
        _recount_all(world, actor)
    for deal in sorted(open_deals(world), key=lambda d: float(d.get("since") or 0)):  # 先下的单先备好
        for t in _goals(deal):  # 收了钱替人弄的（没有"备好"那一步的，或者备好的那件没了、又弄了一件）
            if actor and t["by"] == actor and t.get("state") == OPEN and t.get("todo") and not t.get("prep") \
                    and _ready(deal, t) and (t.get("kept") or any(
                        p["kind"] == "pay" and p["for"] == actor and p["by"] == t["for"] for p in deal["terms"])):
                had = list(t.get("kept") or [])
                notes += _put_by(world, deal, t)
                if had != (t.get("kept") or []):
                    save(world, deal)
        for t in _goals(deal):
            early = not t.get("prep") and any(x.get("prep") for x in _goals(deal))  # 在别处碰上先交了也算
            if t.get("state") == OPEN and not t.get("task") and t.get("todo") and (early or _ready(deal, t)) \
                    and (_handed(world, t) or _holds(world, t)):
                hits.append((deal, t))
    # 算谁办成的：做这个动作的人；他准对方自取、对方自己拿了的；
    # 转包：替别人办成的，那个人欠的、此刻也成立了的也算那个人办成的
    credited = {actor} if actor else set()
    grew = True
    while grew:
        grew = False
        for deal, t in hits:
            if (t["by"] in credited or _self_served(deal, t, credited)) and t["for"] not in credited:
                credited.add(t["for"])
                grew = True
    for deal, t in hits:
        fresh = load(world, deal["id"]) or deal
        if fresh.get("status") != OPEN:
            continue
        ft = fresh["terms"][t["n"]]
        if ft.get("state") != OPEN:
            continue
        if ft.get("units"):  # 同一碗够得上好几单：刚划给前一单了，这一单还得再弄
            _recount(world, fresh, ft)
            if not _holds(world, ft):
                continue
        if ft.get("prep"):  # 谁帮着备好的都行，人到了就是到了
            notes += _prep_done(world, fresh, ft, now=now)
        elif ft["by"] in credited or _self_served(fresh, ft, credited):
            notes += _credit(world, fresh, ft)
        elif countable(ft["conditions"]):
            _rebase(world, fresh, ft)
            save(world, fresh)
        else:
            notes += _moot(world, fresh, ft)
            if fresh.get("status") == OPEN:
                save(world, fresh)
        _use_up(world, fresh)
    return notes


def _prep_done(world: Any, deal: Dict[str, Any], t: Dict[str, Any], *, now: float = 0.0) -> List[str]:
    """备好了 / 来了：往下一步走（不是正事办成，不付钱、不记人情）。人来了东西也在，当场交。"""
    import contract_types
    import todos

    hit = todos.close(world, t["by"], t["todo"], status="done") if t.get("todo") else None
    t.update(state=DONE, done_by=t["by"])
    if hit and not t.get("come") and todos.was_late(world, hit):  # 备晚了，交的时候就是晚了
        for x in _goals(deal):
            if x["by"] == t["by"] and x.get("state") == OPEN and x.get("todo"):
                todos.set_time(world, x["by"], x["todo"], {"late": True})
    notes = []
    if not t.get("come"):  # 备好了：归她了，等她来取
        for x in _goals(deal):
            if not x.get("prep") and x["by"] == t["by"] and x["for"] == t["for"] and x.get("state") == OPEN:
                notes += _put_by(world, deal, x)
    notes += _advance(world, deal, now=now)
    save(world, deal)
    if t.get("come"):
        notes += contract_types.hand_now(world, deal, now=now)
        deal.update(load(world, deal["id"]) or deal)
    return notes


def _self_served(deal: Dict[str, Any], t: Dict[str, Any], actors: set) -> bool:
    """得到好处的人自己从办的人那里拿了（他准她自取：店面容器里的）：算办的人办成的。"""
    return t["for"] in actors and any(r["kind"] == "right" and r["by"] == t["by"] and r["for"] == t["for"]
                                      for r in deal["terms"])


def _credit(world: Any, deal: Dict[str, Any], t: Dict[str, Any]) -> List[str]:
    """by 办成了这一条：从他的待办上了结（kept，规则定后果），约定往前走。"""
    import todos

    hit = todos.close(world, t["by"], t["todo"], status="done")
    t.update(state=DONE, done_by=t["by"])
    _no_need(world, deal, t)
    sold = list(_transfer(world, t) or [])
    sold += [i for i in t.get("kept") or [] if i not in sold and _holder(world, i) == t["for"]]  # 早就划给她的那几件
    _let_go(world, [i for i in t.get("kept") or [] if i in sold])
    if t.get("kept"):
        _recount_all(world, t["by"])
    if sold:
        t["moved"] = list(sold)
    paid = sum(int(x.get("cash") or 0) for x in deal["terms"]
               if x.get("kind") == "pay" and x.get("by") == t["for"] and x.get("for") == t["by"])
    if sold and paid > 0:
        import sales

        sales.note_sold(world, t["by"], t["for"], sold, paid)
    save(world, deal)
    notes = todos.settle(world, t["by"], hit, "kept") if hit else []
    if not hit:
        fresh = load(world, deal["id"]) or deal
        notes += _advance(world, fresh)
        if fresh.get("status") == OPEN:
            save(world, fresh)
    deal.update(load(world, deal["id"]) or deal)
    return notes


def _transfer(world: Any, t: Dict[str, Any]) -> List[str]:
    """办的人自己的东西让"对方手上有"成立了：那是卖给对方的，归拿着的人（借来的、对方自己的不动）。
    返回换了主人的那几件。"""
    from job_board import IS_KIND

    moved: List[str] = []
    for c in t.get("conditions") or []:
        if c.get("op") != "has_item":
            continue
        to, item = str(c.get("person") or ""), str(c.get("item") or "")
        if item.lower().startswith("kind:"):
            got = world.run_query(
                f"MATCH (s:Person {{name: $s}})-[r:OWNS]->(i:Item)<-[:HAS_ITEM]-(b:Person {{name: $b}}) WHERE {IS_KIND} "
                "DELETE r MERGE (b)-[:OWNS]->(i) RETURN i.name AS n", s=t["by"], b=to, k=item[5:].lower())
        else:
            got = world.run_query(
                "MATCH (s:Person {name: $s})-[r:OWNS]->(i:Item {name: $i})<-[:HAS_ITEM]-(b:Person {name: $b}) "
                "DELETE r MERGE (b)-[:OWNS]->(i) RETURN i.name AS n", s=t["by"], b=to, i=item)
        moved += [str(x["n"]) for x in got or [] if x.get("n")]
    return moved


def _rebase(world: Any, deal: Dict[str, Any], t: Dict[str, Any]) -> None:
    """别人让它成立的（她自己弄到了一件）：他还欠着——"至少几件"往上挪。"""
    import todos

    conds = []
    for c in t["conditions"]:
        c = dict(c)
        kind = str(c["item"])[5:].lower()
        need = max(1, int(c.get("count") or 1) - int(c.get("base") or 0)) if c.get("base") is not None else 1
        now_has = _held(world, c["person"], kind)
        c["count"] = now_has + need
        if c.get("base") is not None:
            c["base"] = now_has  # 还欠的还是那么多件：不跟着挪，下次再算就越欠越多
        conds.append(c)
    t["conditions"] = conds
    if t.get("todo") and not t.get("kept"):  # 已经替她放着的：交那几件就是了
        todos.update_goal(world, t["by"], t["todo"], {"goal": "Achieve", "conditions": conds})


def _moot(world: Any, deal: Dict[str, Any], t: Dict[str, Any]) -> List[str]:
    """状态类的目标别人办成了：这一条不用办了，谁也没违约。"""
    import todos

    if t.get("todo"):
        todos.close(world, t["by"], t["todo"], status="cancelled")
    t.update(state=MOOT, why="someone else saw to it")
    return _advance(world, deal)


# ---------- 待办那边报来的：办成 / 放下 ----------

def on_settled(world: Any, who: str, todo: Dict[str, Any], outcome: str) -> List[str]:
    """待办上属于某笔约定的一条了结了（todos.settle 报来）。返回要记进日志的话。"""
    import todos

    deal_id = todo.get("deal")
    if not deal_id:
        return []
    deal = load(world, str(deal_id))
    if not deal or deal.get("status") != OPEN:
        return []
    n = int(todo.get("term") if todo.get("term") is not None else -1)
    if not 0 <= n < len(deal["terms"]) or deal["terms"][n].get("kind") != "goal":
        return []
    t = deal["terms"][n]
    if t.get("prep") and outcome == "kept":
        return _prep_done(world, deal, t)
    if t.get("come"):  # 不来取了：不算违约，东西给他送过去
        t.update(state=MOOT, why=f"{who} isn't coming for it")
        notes = _advance(world, deal)
        save(world, deal)
        return notes
    if outcome == "kept":
        _no_need(world, deal, t)
        t.update(state=DONE, done_by=t.get("done_by") or who)
        notes = _advance(world, deal)
        if deal.get("status") == OPEN:
            save(world, deal)
        return notes
    return _finish(world, deal, status="broken", breaker=who, why=f"{who} didn't keep their part",
                   settled=todos.key(todo))


def call_off(world: Any, deal_id: str, who: str, why: str = "") -> List[str]:
    """who 不等了，把还开着的这笔撤掉（等太久……）：办成的照比例付，没办的撤掉（不算谁违约），其余退回。"""
    deal = load(world, str(deal_id))
    if not deal or deal.get("status") != OPEN or who not in deal.get("parties", []):
        return []
    return _finish(world, deal, status="off", why=why or f"{who} called it off")


def deal_of(world: Any, deal_id: str) -> Optional[Dict[str, Any]]:
    return load(world, deal_id)
