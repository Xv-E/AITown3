"""NPC 之间的交流：说什么、对方因此知道什么，都是标签，由规则定；台词只是把标签写成人话。

一条信息是一个 dict：{"act", "by", "to", "about", ...}。about 引用图里的一个实体，哪一种都行：人、东西、地方、
知识（Fact）、势力、约定……（或者一类东西，如 "fish"）；编不出来，因为得真有这个节点。
  ask      打听 about 在哪弄；want：想学会的配方；for：为了清单上哪件事（_purpose）      answer  指点（tips：谁 / 哪里；guess = 猜的，听的人最后才去；空的 = 不知道）
           一次见面能接着问：听完还缺哪样就问哪样（_follow_up），一问只答那一句（_direct），后面问的带 more
  tell     引用一个实体（label），带上我知道它什么（refer）：人 → 上次在哪；东西 → 在哪 / 谁拿着；固定设施 → 是什么样
           （state）；地方 → 怎么去；知识 → 就是它；配方 → 教会他；别的 → 有这么个。t：什么时候的事，src：听谁说的。
           听的人连到同一个节点（hear），所以能原样再转告别人
           深浅（depth）、又提起（again）：闲聊时主动说的（small_talk.py）
           是谁做的（Deed，agent/deeds.py）→ 谁把那样东西怎么了；听的人这才谢他、怪他
           做法（Method，agent/methods.py）→ 靠什么、结果是什么；知识说到做法、位置的，摆的就是那些关系
  plan     正要去 node 弄 about（n 件）            yield   那点不够两个人分：让给你
  request  托你弄（goal）；要的是你自己的东西就是买（buy），当场付钱交货                          agree / refuse（why）
           托人时说得出最晚什么时候要（need）；白帮忙的答应时说好什么时候办完（booked：when.offer）
  delay    答应你的赶不上了，想拖到 booked       allow / insist   行 / 不行（规则 allows_delay）
  excuse   误了你的事，是 who 拿走了 about 害的（excuses.py）    accept / doubt   信 / 不信（规则 believes_excuse）
  who      about 变了样 / 不见了，问是谁做的    dunno   不知道是谁（知道的就 tell 那件 Deed）
  greet    没有要紧的话
           meet：约在那儿见（时间是 booked）    ask_time / ask_place   约见面没说几点、不知道在哪：问一声（跟玩家说话时有）
  offer    报价：要这么多钱，玩家说好才成交    decline / noted / thanks   不要 / 记下了 / 多谢（player_talk.py，只跟玩家说话时有）

compose() 只读：从两人的记忆、手上的计划、来说的话题里挑；render() 写成台词：规则模式直接摆标签
（talk_raw.py，不造句），要给大模型换说法的写成固定句式（line_of）；
translate() 可选：有大模型时换成各人的口吻，说漏或多出了名字、数目的那句照用固定句式；
apply() 才写进世界（听的人的记忆、约定），只看标签，不看台词——话说得再歪，事实也不会错。

什么时候用标签、什么时候大模型自由说：decision_mode.py。
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

SOURCE = "tags"
MAX_NEWS = 2          # 一次最多告诉对方几条见闻
MAX_PROMISES = 2      # 手上已经答应了这么多件，就不再答应别人
MAX_ASKS = 4          # 一次见面最多接着问几样
MAX_HELP_STEPS = 8    # 比这还费事的忙不帮
BUSY_THEN = "I'm busy then"

Msg = Dict[str, Any]


def _word(x: Any) -> str:
    return str(x or "").replace("_", " ")


# ---------- 读 ----------

def _gather_spec(action: str) -> Dict[str, Any]:
    from content import get_content

    rpg = (get_content().actions.get(action) or {}).get("rpg") or {}
    return rpg if rpg.get("system") == "gather" and rpg.get("stock") else {}


def _node_specs() -> Dict[str, Dict[str, Any]]:
    """采集点种类 → {stock, kind（出什么）}。"""
    from content import get_content

    out: Dict[str, Dict[str, Any]] = {}
    for spec in get_content().actions.values():
        rpg = spec.get("rpg") or {}
        if rpg.get("system") == "gather" and rpg.get("stock") and rpg.get("node"):
            y = rpg.get("yield") or {}
            out.setdefault(str(rpg["node"]).lower(), {"stock": str(rpg["stock"]),
                                                      "kind": str(y.get("archetype") or y.get("item_kind") or "")})
    return out


def _fixtures(world: Any, names: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """这几件固定设施：{名字: {props, loc, stock（采集点还剩几件的属性）, kind（出什么）}}。"""
    names = sorted(set(names))
    if not names:
        return {}
    specs, out = _node_specs(), {}
    for r in world.run_query(
        "MATCH (i:Item)-[:LOCATED_AT]->(l:Location) WHERE i.name IN $names AND i.portable = false "
        "RETURN i.name AS n, l.name AS loc, properties(i) AS props", names=names) or []:
        props = dict(r.get("props") or {})
        spec = specs.get(str(props.get("item_kind") or "").lower()) or specs.get(str(props.get("archetype") or "").lower())
        out[r["n"]] = {"props": props, "loc": r["loc"], **(spec or {"stock": "", "kind": ""})}
    return out


def _headed(world: Any, steps: Iterable[Any], goal: Optional[Dict[str, Any]] = None) -> Optional[Msg]:
    """剩下的步骤里第一处要去采集的：{node, about, n}；没有是 None。"""
    hits: Dict[str, List[Any]] = {}
    for action, args in steps or []:
        if _gather_spec(action):
            hits.setdefault(action, []).append(list(args or []))
    if not hits:
        return None
    fix = _fixtures(world, [str(a) for rows in hits.values() for args in rows for a in args])
    for action, rows in hits.items():
        for args in rows:
            node = next((str(a) for a in args if str(a) in fix and fix[str(a)]["stock"]), None)
            if node:
                n = sum(node in map(str, r) for r in rows)
                target = str((goal or {}).get("target_entity") or "")
                return {"node": node, "about": fix[node]["kind"] or node, "n": n, "loc": fix[node]["loc"],
                        "for": target if target and target != node else ""}
    return None


def _guess(name: str, fix: Dict[str, Any], k: Any) -> Dict[str, Any]:
    """k 的主人以为这件设施现在是什么样（只要会变的那几样）。"""
    from knowledge import believed_props, state_keys

    props = believed_props(name, fix["props"], k)
    return {p: props.get(p) for p in state_keys(fix["props"])}


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _differs(fix: Dict[str, Any], old: Dict[str, Any], new: Dict[str, Any]) -> bool:
    """听了会改变打算的差别：采集点有没有得采、火灭没灭、工地还缺不缺。慢慢涨落的数目不算。"""
    if fix["stock"]:
        return (_num(old.get(fix["stock"])) >= 1) != (_num(new.get(fix["stock"])) >= 1)
    return any((isinstance(new[p], bool) or p.startswith("need_")) and _num(old.get(p)) != _num(new[p]) for p in new)


def _news(world: Any, by: str, to: str, kb: Any, kt: Any, here: str, focus: str) -> List[Msg]:
    """by 比 to 看得晚、而且 to 知道了会改变打算的那几件设施；to 正要去的（focus）在前。"""
    if kb.omniscient or kt.omniscient:
        return []
    newer = [n for n, (_, t) in kb.states.items() if n not in kt.states or t > kt.states[n][1]]
    out = []
    for name, fix in _fixtures(world, newer).items():
        if fix["loc"] == here:
            continue  # 两个人都看得见
        new = _guess(name, fix, kb)
        if _differs(fix, _guess(name, fix, kt), new):
            out.append({"act": "tell", "by": by, "to": to, **_state_of(name, fix, kb)})
    out.sort(key=lambda m: (m["about"] != focus, -m["t"], m["about"]))
    return out[:MAX_NEWS]


# ---------- 引用一个实体 ----------

def refer(world: Any, by: str, name: str) -> Optional[Msg]:
    """by 对这个实体知道什么：{about, label, ...}；不知道、或者图里没有是 None。内部记账的节点（leads.PRIVATE）不算，
    约定只有当事人说得出。"""
    import deals
    import leads
    from knowledge import load_knowledge

    x = leads.place_of(world, by, name)
    if x is None:
        deal = deals.load(world, name)
        if not deal or by not in (deal.get("parties") or []):
            return None
        return {"about": str(deal["id"]), "label": "Contract", "text": deals.summary(deal)}
    out: Msg = {"about": x["name"], "label": x["label"]}
    if x["label"] == "Fact":
        got = _facts(world, by, "f.name = $x", x["name"])
        return got[0] if got else None
    if x["label"] == "Person":
        rows = world.run_query("MATCH (:Person {name: $me})-[s:LAST_SAW]->(:Person {name: $p}) RETURN s.t AS t",
                               me=by, p=x["name"]) or []
        return {**out, "loc": x["loc"], "t": float((rows[0].get("t") if rows else 0) or 0.0)} if x["loc"] else None
    if x["label"] == "Location":
        return {**out, "loc": x["loc"]} if x["known"] else None
    if x["label"] == "Item":
        k = load_knowledge(world, by)
        if x["name"] in k.states:
            fix = _fixtures(world, [x["name"]]).get(x["name"])
            if fix:
                return _state_of(x["name"], fix, k)
        if not x["known"] or not (x["loc"] or x["holder"]):
            return None
        return {**out, "loc": x["loc"], "holder": x["holder"], "t": k.times.get(x["name"], k.now)}
    if x["label"] == "Recipe":
        from knowledge import recipes_for

        got = recipes_for(world, by, x["name"])
        return {**out, **_recipe(got[0])} if got else None
    if x["label"] == "Method":
        return _method(world, by, x["name"])
    rows = world.run_query(
        "MATCH (x {name: $x}) WHERE $l IN labels(x) RETURN coalesce(x.description, x.text, '') AS text, "
        "exists { (:Person {name: $me})--(x) } AS known LIMIT 1", x=x["name"], l=x["label"], me=by) or []
    return {**out, "text": str(rows[0]["text"])} if rows and rows[0].get("known") else None


def _state_of(name: str, fix: Dict[str, Any], k: Any) -> Msg:
    seen, t = k.states[name]
    return {"about": name, "label": "Item", "loc": fix["loc"], "state": seen, "t": t, "stock": fix["stock"],
            "kind": fix["kind"], "now": _guess(name, fix, k), "src": k.sources.get(name, "")}


def _recipe(r: Dict[str, Any]) -> Msg:
    return {k: r.get(k) or ("" if k != "needs" else []) for k in ("makes", "needs", "station")}


def _method(world: Any, by: str, name: str) -> Optional[Msg]:
    """by 做过、学过的一个做法，连同他以为要用的东西在哪。"""
    import methods

    if not world.run_query("MATCH (:Person {name: $p})-[:KNOWS]->(m:Method {name: $m}) RETURN 1 AS ok", p=by, m=name):
        return None
    m = methods._load(world, [name])[0]  # noqa: SLF001
    at = methods.where(world, by, m)
    return {"about": name, "label": "Method", "ways": [m], "places": [at] if at else []}


def _person(world: Any, name: str) -> Dict[str, Any]:
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN properties(p) AS p", n=name) or []
    return dict(rows[0]["p"]) if rows else {}


def _facts(world: Any, by: str, where: str, x: str) -> List[Msg]:
    rows = world.run_query(
        f"MATCH (:Person {{name: $me}})-[:KNOWS]->(f:Fact) WHERE {where} "
        "RETURN f.name AS n, coalesce(f.text, f.name) AS text, "
        "coalesce(f.faction, '') AS faction, coalesce(f.rumor, false) AS rumor, coalesce(f.kinds, []) AS kinds, coalesce(f.mentions, []) AS m, f.depth AS depth ORDER BY n", me=by, x=x) or []
    import methods

    says = methods.of_facts(world, [r["n"] for r in rows])
    return [{**says.get(r["n"], {}), "about": r["n"], "label": "Fact", "text": str(r["text"]),
             "faction": str(r["faction"] or ""), "rumor": bool(r["rumor"]), "kinds": list(r["kinds"]), "mentions": list(r["m"]),
             **({"depth": int(r["depth"])} if r.get("depth") else {})} for r in rows]


def facts_about(world: Any, by: str, subject: str) -> List[Msg]:
    """by 知道的、说到 subject（一个实体或一类东西）的那几件事。"""
    import leads

    if leads.is_node(subject):
        return _facts(world, by, "f.name = $x OR any(m IN coalesce(f.mentions, []) WHERE split(m, ':')[1] = $x)",
                      leads.said(subject))
    return _facts(world, by, "$x IN coalesce(f.kinds, [])", leads.canon(subject))


def answers(world: Any, by: str, to: str, subject: str) -> List[Msg]:
    """to 问起 subject，by 怎么答：它本身，再是说到它的知识；都没有才指点去问谁、去哪看看。"""
    import leads
    from knowledge import knows_action, knows_fact, recipes_for

    say, out = {"by": by, "to": to}, []
    if leads.is_node(subject):
        got = refer(world, by, leads.said(subject))
        # 门在哪不用说：来问的是怎么过去
        if got and got["label"] != "Fact" and (got.get("state") or got["label"] not in ("Person", "Item", "Location")
                                               or leads._firsthand(world, by, subject)):  # noqa: SLF001
            out.append({**say, "act": "tell", **got})
    facts = facts_about(world, by, subject)
    if leads.is_node(subject):  # 说得出怎么改变它的（开门的那句）先说
        facts.sort(key=lambda f: not any(c["x"] == leads.said(subject) for w in f.get("ways") or [] for c in w["changes"]))
    # 会做的当面教：就是问的这样，或者他知道的、说到这样的事里提到的（星门要用星灯开，他会做星灯）；对方早会了就不用说
    kinds = [leads.said(subject) if leads.is_node(subject) else leads.canon(subject)]
    kinds += [k for f in facts for k in f["kinds"]]
    learner = _person(world, to)
    out = [m for m in out if m["label"] != "Recipe"]
    for r in {r["name"]: r for k in kinds for r in recipes_for(world, by, k)}.values():
        if not knows_action(learner, r["name"]):
            out.append({**say, "act": "tell", "about": r["name"], "label": "Recipe", **_recipe(r)})
    # 自己做过、别人教过的做法：对方不知道就说
    if leads.is_node(subject):
        import methods

        told = {m["name"] for m in methods.known(world, to, leads.said(subject))}
        out += [{**say, "act": "tell", **_method(world, by, m["name"])}
                for m in methods.known(world, by, leads.said(subject), own=True) if m["name"] not in told]
    for f in facts:
        if knows_fact(world, to, f["about"]):
            continue
        if f.get("depth", 1) > 1:  # 跟自己有关的事，不熟的人问起也不说
            import small_talk
            from combat import now as world_now

            if f["depth"] > small_talk.level(world, by, to, world_now(world)):
                continue
        if sum(m.get("label") == "Fact" for m in out) < MAX_NEWS:
            out.append({**say, "act": "tell", **f})
    import deeds

    out += [{**say, "act": "tell", **d} for d in deeds.known(world, by, words=kinds[:1], besides=to) if d["who"] != to]
    if out:
        return out
    return [{**say, "act": "answer", "about": subject, "tips": _tips(world, by, to, subject)}]


def hear(world: Any, to: str, m: Msg, *, now: float) -> bool:
    """to 听 by 说起这个实体：连上同一个节点，带上说的那些。知道得更新的不改。返回有没有听到新东西。"""
    import leads
    from knowledge import hear_state, know_places, learn, learn_actions, learn_facts, load_knowledge

    name, src, label = m["about"], f"told:{m['by']}", m.get("label") or "Item"
    if label == "Deed":
        import deeds

        return deeds.learn(world, to, m["deed"], src=src, t=now)
    if m.get("state"):
        return hear_state(world, to, name, m["loc"], m["state"], t=m["t"], source=src)
    if label == "Fact":
        new = bool(learn_facts(world, to, [name], source=src))
        # 话里引用的地方，说的人认得就连路一起告诉：不然她知道钥匙在井里，却不知道井在哪
        for r in world.run_query("MATCH (f:Fact {name: $f}) UNWIND coalesce(f.mentions, []) AS m WITH m "
                                 "WHERE m STARTS WITH 'Location:' RETURN split(m, ':')[1] AS l", f=name) or []:
            x = leads.place_of(world, m["by"], r["l"])
            if x and x["known"]:
                leads._pass_place(world, m["by"], to, x, t=now)  # noqa: SLF001
        return new
    if label == "Recipe":
        return bool(learn_actions(world, to, [name], source=src))
    if label == "Method":
        import methods

        new = methods.learn(world, to, [name], source=src)
        have = load_knowledge(world, to).items
        for item, loc, holder in m.get("places") or []:
            if item not in have and holder != to:
                learn(world, to, {item: (loc or None, holder or None)}, t=now, source=src)
                new = True
                x = leads.place_of(world, m["by"], loc) if loc else None
                if x and x["known"]:
                    leads._pass_place(world, m["by"], to, x, t=now)  # noqa: SLF001
        return new
    if label == "Person":
        know_places(world, to, [m["loc"]])
        return bool(world.run_query(
            "MATCH (me:Person {name: $me}) MATCH (p:Person {name: $p}) WHERE me <> p MERGE (me)-[s:LAST_SAW]->(p) "
            "WITH s WHERE s.loc IS NULL OR s.t IS NULL OR s.t < $t OR (s.loc = '' AND s.t <= $t) "
            "SET s.loc = $loc, s.t = $t RETURN 1 AS ok", me=to, p=name, loc=m["loc"], t=float(m["t"])))
    if label == "Item":
        k = load_knowledge(world, to)
        if name in k.items and k.times.get(name, 0.0) >= m["t"]:
            return False
        learn(world, to, {name: (m.get("loc"), m.get("holder"))}, t=m["t"], source=src)
        return True
    if label == "Location":
        x = leads.place_of(world, m["by"], name)
        if x:
            leads._pass_place(world, m["by"], to, x, t=now)  # noqa: SLF001  （连同去那里的路）
        return bool(x)
    return bool(world.run_query(
        "MATCH (p:Person {name: $me}) MATCH (x {name: $x}) WHERE $l IN labels(x) "
        "OPTIONAL MATCH (p)-[old]-(x) WITH p, x, count(old) AS n WHERE n = 0 "
        "CREATE (p)-[:KNOWS {source: $s, t: $t}]->(x) RETURN 1 AS ok", me=to, x=name, l=label, s=src, t=float(now)))


# ---------- 托人办 ----------

def _promises(world: Any, who: str) -> int:
    import deals

    return sum(1 for d in deals.open_deals(world) for t in d.get("terms") or []
               if t.get("kind") == "goal" and t.get("by") == who and t.get("state") == deals.OPEN)


def _own_item(world: Any, goal: List[Dict[str, Any]], client: str, helper: str) -> str:
    """client 要的正是 helper 自己的、带在身上的某一件（点了名的）：那是来买的。"""
    if len(goal) != 1 or goal[0].get("op") != "has_item" or goal[0].get("person") != client:
        return ""
    rows = world.run_query("MATCH (p:Person {name: $h})-[:OWNS]->(i:Item {name: $i})<-[:HAS_ITEM]-(p) RETURN i.name AS n",
                           h=helper, i=str(goal[0].get("item") or "")) or []
    return str(rows[0]["n"]) if rows else ""


def can_name_a_time(text: str) -> bool:
    """这句里像是说了将来什么时候；说的是过去的（「昨天」「since this morning」）不算。"""
    from dialogue_service import _TIME_TALK

    return bool(_TIME_TALK.search(text)) and not re.search(r"\b(since|ago|last|yesterday)\b|昨|前天|刚才|以来", text, re.I)


def _can_then(world: Any, who: str, want: Dict[str, Any], *, now: float, place: str = "") -> bool:
    """约的那时候 who 腾得出空来吗（人就在 place 忙着的不碍事）。"""
    import todos
    import when

    at, end = when.window(want)
    if end - at < todos._hours(todos.BOOKED_HOURS) and at >= now:  # noqa: SLF001
        end = at + todos._hours(todos.BOOKED_HOURS)  # noqa: SLF001
    mine = todos.commitments(world, who, now=min(now, at), until=end)
    return todos.free_hour(mine, max(at, now), end, place) is not None


def decide_meet(world: Any, client: str, helper: str, place: str, want: Dict[str, Any], *, now: float) -> Msg:
    """client 约 helper 什么时候在 place 见，去不去。只读。"""
    import when
    from prolog_engine import atom
    from rulebook import ask

    say = {"by": helper, "to": client, "about": place}
    want = when.pin(want)
    why = ask(world, "W", f"once(unwilling({atom(helper)}, {atom(client)}, W))", at=now)
    if why or not _can_then(world, helper, want, now=now, place=place):
        return {**say, "act": "refuse", "why": str(why[0]) if why else BUSY_THEN}
    return {**say, "act": "agree", "price": 0, "deal": False, "meet": place, "booked": want}


def decide(world: Any, client: str, helper: str, goal_json: str, *, now: float, need: Optional[float] = None,
           want: Optional[Dict[str, Any]] = None, sake: str = "") -> Msg:
    """client 当面托 helper 办一件事，helper 答不答应：规则成交的照规则；要东西又没有卖的，看他办不办得到、忙不忙，
    价钱跟委托板一样（contract_types.errand_price），付不起就不成；有白帮的道理就不收（free_help.py，记在 free 上）。
    sake：她是为了替谁办事才要的。
    need：最晚什么时候要；赶不上就不答应。want：client 说了要在什么时候（when.book），答应就是那个时候。只读，不成交。"""
    import contract_types
    import free_help
    import money
    import worth
    from goal_feasibility import assess_goal
    from prolog_engine import atom
    from rulebook import ask

    say = {"by": helper, "to": client, "goal": goal_json}
    goal = contract_types.parse_goal(goal_json)
    if not goal:
        return {**say, "act": "refuse", "why": "I don't know what you mean"}
    item = _own_item(world, goal, client, helper)
    dear = worth.facts(world, helper, item) if item else []  # 自己的事要靠它：要价高得多
    got = contract_types._terms(world, client, helper, goal, at=now, extra=dear)  # noqa: SLF001
    if got is not None:
        price, broke = int(got["price"]), money.have(world, client) < int(got["price"])
        if price > 0 and not any(str(f).startswith("relies(") for f in dear):  # 自己正靠它的不白给
            free = free_help.why(world, helper, client, goal, sale=free_help.is_sale(world, helper, goal, at=now),
                                 sake=sake, at=now)
            if free and not (want and not _can_then(world, helper, want, now=now, place=str(got.get("at") or ""))):
                return {**say, "act": "agree", "price": 0, "free": free, "deal": True, "own": True,
                        **({"booked": want} if want else {})}
        if broke:
            return {**say, "act": "refuse", "why": f"{client} can't pay the {price} cash"}
        if want and not _can_then(world, helper, want, now=now, place=str(got.get("at") or "")):
            return {**say, "act": "refuse", "why": BUSY_THEN}
        full = contract_types._terms(world, client, helper, goal, at=now, extra=[*dear, "no_discount"])  # noqa: SLF001
        return {**say, "act": "agree", "price": price, "deal": True, "own": bool(item), **_off(price, (full or got)["price"]),
                **({"booked": want} if want else {})}
    why = ask(world, "W", f"once(unwilling({atom(helper)}, {atom(client)}, W))", at=now)
    if why:
        return {**say, "act": "refuse", "why": str(why[0])}
    if any(c.get("op") != "has_item" for c in goal):
        return {**say, "act": "refuse", "why": contract_types.why_not(world, client, helper, goal, at=now)}
    import decision_model
    from survival import survival_goal_candidates

    with decision_model.switched_off():
        needy = survival_goal_candidates(world, helper)
    if needy:
        return {**say, "act": "refuse", "why": "I have to look after myself first"}
    if _promises(world, helper) >= MAX_PROMISES:
        return {**say, "act": "refuse", "why": "I have promised enough already"}
    plan = assess_goal(world, helper, {"goal": "Achieve", "conditions": contract_types.absolute(world, goal)})
    if not plan.ok or len(plan.plan or []) > MAX_HELP_STEPS or any(a in ("deal", "ask_help", "post_request")
                                                                 for a, _ in plan.plan or []):
        return {**say, "act": "refuse", "why": "I can't get that myself"}
    price, takes = contract_types.errand_price(world, client, helper, goal, at=now), _takes(world, helper, plan)
    free = free_help.why(world, helper, client, goal, sake=sake, at=now) if price > 0 else ""
    if free:
        price, say = 0, {**say, "free": free}
    elif money.have(world, client) < price:
        return {**say, "act": "refuse", "why": f"{client} can't pay the {price} cash"}
    if not free:
        say = {**say, **_off(price, contract_types.errand_price(world, client, helper, goal, at=now, full=True))}
    if len(plan.plan or []) <= 1 and not contract_types.later(want, now):  # 手上就有，递过去就是了：不用约时间
        return {**say, "act": "agree", "price": price, "deal": False}
    import when

    booked = when.offer(world, helper, now, when.window(want)[1] if want else need, takes)
    if booked is None:
        return {**say, "act": "refuse", "why": "I can't do it in time"}
    if want:
        if not _can_then(world, helper, want, now=now):
            return {**say, "act": "refuse", "why": BUSY_THEN}
        booked = want
    return {**say, "act": "agree", "price": price, "deal": False, "booked": booked}


def _off(price: int, full: int) -> Dict[str, Any]:
    """看关系减了百分之几（trade.pl 的 discount/3，按真少收的算）；减到 0 是白帮（free: bond）；没减就是 {}。"""
    if price >= int(full):
        return {}
    return {"off": round(100 * (int(full) - price) / int(full))} if price > 0 else {"free": "bond"}


def _offered(world: Any, client: str, player: str, goal_json: str, *, now: float) -> Dict[str, int]:
    """NPC 托玩家弄东西：开口就说给多少（跟委托板一样，不超过她手上的钱）；托 NPC 的由对方报价。"""
    import contract_types
    import money
    from inner_life import is_player_name

    if not is_player_name(world, player):
        return {}
    price = min(money.have(world, client),
                contract_types.errand_price(world, client, player, contract_types.parse_goal(goal_json), at=now))
    return {"price": price} if price > 0 else {}


def _takes(world: Any, who: str, res: Any) -> Optional[float]:
    """排好的这份计划（goal_feasibility 的评估）最快要多久；估不出是 None。"""
    from action_timing import plan_seconds

    if not res.ok or not res.plan:
        return None
    try:
        return plan_seconds(world, who, res.plan, getattr(res, "outline", None))
    except Exception:  # noqa: BLE001  估不出就照规则给的老时限
        return None


def _delays(world: Any, by: str, to: str, *, now: float) -> List[Msg]:
    """by 答应 to 的事赶不上了：当面说一声，想拖到什么时候；to 肯不肯。东西已经在手上的不用说，递过去就是了。只读。"""
    import deals
    import excuses
    import ripple
    import todos
    import when
    from goal_feasibility import assess_goal
    from prolog_engine import atom
    from rulebook import ask

    for t in todos.load(world, by):
        win = when.window(t)
        if not t.get("deal") or t.get("for") != to or win is None or t.get("done") or t.get("waiting") or t.get("meet"):
            continue
        conds = [c for c in (t.get("goal") or {}).get("conditions") or [] if c.get("op") == "has_item"]
        ahead = None if t.get("told_late") else ripple.late(world, by, t, now=now)  # 等的东西来得晚：早知道早说
        if not conds or (ahead is None and not ask(world, "yes", f"running_late({win[1]})", at=now)):
            continue
        item = str(conds[0].get("item") or "")
        kind = item.removeprefix("kind:")
        if (deals._held(world, by, kind) if item != kind else deals._holder(world, item) == by):  # noqa: SLF001
            continue
        booked = when.offer(world, by, now, takes=0.0, after=ahead) if ahead is not None else \
            when.offer(world, by, now, takes=_takes(world, by, assess_goal(world, by, todos.goal_of(t))))
        if booked is None or booked["win"][1] <= win[1]:
            continue
        why = excuses.for_delay(world, by, to, t, now=now)
        excused = "yes" if why and why["believed"] else "no"
        ok = ask(world, "yes", f"once(allows_delay({atom(to)}, {atom(by)}, {int(t.get('delays') or 0)}, {excused}))", at=now)
        about = {"about": kind, "booked": booked, "deal_id": str(t["deal"])}
        held_by = {"waiting_on": ripple.helpers(world, by, t)} if ahead is not None else {}
        return [{"act": "delay", "by": by, "to": to, **about, **held_by}, *([why] if why else []),
                {"act": "allow" if ok else "insist", "by": to, "to": by, **about}]
    return []


def _strike(world: Any, m: Msg, *, now: float, memory: Any = None) -> Tuple[str, str]:
    """答应了的真的成交：(约定的 id, "")；没成是 ("", 为什么)。"""
    import contract_types
    import deals

    client, helper = m["to"], m["by"]
    if m.get("meet"):
        deal, said = deals.make(world, [client, helper], [deals.term("do", helper, client, do={
            "do": "meet", "what": m["meet"], "booked": m["booked"]})], now=now, memory=memory)
        return (str(deal["id"]), "") if deal else ("", said)
    if m.get("deal"):
        deal, said = contract_types.place(world, client, helper, m["goal"], now=now, memory=memory,
                                          price=m["price"] if m.get("own") else None,  # 说好多少就多少
                                          booked=m.get("booked"))
        return (str(deal["id"]), "") if deal else ("", said)
    goal = contract_types.absolute(world, contract_types.parse_goal(m["goal"]))
    pay = [deals.term("pay", client, helper, cash=int(m["price"]))] if m.get("price") else []
    deal, said = deals.make(world, [client, helper], pay + [deals.goal(helper, client, goal)], now=now, memory=memory,
                            deadline=now + contract_types.patience(world, helper))
    if deal:
        if not contract_types.later(m.get("booked"), now):
            contract_types.hand_now(world, deal, now=now)
        here = world.run_query("MATCH (:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l", n=client) or []
        deals.both_sides(world, deals.load(world, deal["id"]) or deal, str(here[0].get("l") or "") if here else "", now=now)
        if m.get("booked"):
            deals.set_time(world, deals.load(world, deal["id"]) or deal, helper, m["booked"])
    return (str(deal["id"]), "") if deal else ("", said)


# ---------- 挑要说的 ----------

def _tips(world: Any, by: str, to: str, subject: str) -> List[Dict[str, Any]]:
    import leads

    out = []
    for x in leads.answers(world, by, [subject], asker=to):
        spot = {"who": x["who"]} if "who" in x else {"where": x["where"]}
        at = leads.whereabouts(world, by, x["who"])[1] if x.get("who") and x["who"] != by else ""
        out.append({"about": leads.tip_about(x, subject), **spot, "rel": x.get("rel") or "", "at": at or "",
                    **({"guess": True} if leads.is_guess(x, subject) else {})})
    return sorted(out, key=lambda x: bool(x.get("guess")))  # 猜的放最后说


def _purpose(world: Any, who: str, about: str) -> Msg:
    """who 打听 about 是为了清单上哪件事：{for: 引用的那个实体, going: 是不是要去那里}；看不出来是 {}。"""
    import deps
    import leads
    import todos

    for t in todos.load(world, who):
        goal = t.get("goal") or {}
        target = str(goal.get("target_entity") or "")
        if target and target != leads.said(about) and any(
                g.get("kind") == "ask" and leads.canon(str(g.get("about") or "")) == leads.canon(about)
                for g in (deps.clue(t) or {}).get("gaps") or []):
            return {"for": target, "going": goal.get("goal") == "Go to location"}
    return {}


def _direct(q: Msg, got: List[Msg], here: str = "") -> List[Msg]:
    """只留正对着问题的那句：问配方的答配方，问怎么过门的答怎么开。没有正对着的就都说。
    指点去看的不算眼前这里（here）：她自己看得见。"""
    import leads

    got = [{**m, "tips": [x for x in m["tips"] if not here or x.get("where") != here]} if m["act"] == "answer" else m
           for m in got]
    if q.get("want"):
        hit = [m for m in got if m.get("label") == "Recipe"]
    else:
        x = leads.said(q["about"])
        hit = [m for m in got if leads.is_node(q["about"])
               and any(c["x"] == x for w in m.get("ways") or [] for c in w["changes"])]
    return hit or got


def _lacks(world: Any, me: str, told: List[Msg]) -> List[Msg]:
    """听了 told 之后，照着办还缺什么：[{about, want, for}]，要用的在前。她知道在哪的、这次说到在哪的不算缺。"""
    import leads
    from knowledge import load_knowledge, recipe_nodes, recipe_wanted

    k = load_knowledge(world, me)
    if k.omniscient:
        return []
    places = {str(p[0]) for m in told for p in m.get("places") or []}
    places |= {str(m["about"]) for m in told if m.get("label") == "Item" and (m.get("loc") or m.get("holder"))}
    have = {leads.canon(v) for i, v in k.kinds.items() if i in k.items and v}
    for r in world.run_query("MATCH (i:Item) WHERE i.name IN $n OR exists { (:Person {name: $me})-[:HAS_ITEM]->(i) } "
                             "RETURN i.name AS n, i.archetype AS a, i.item_kind AS k", n=sorted(places), me=me) or []:
        places.add(str(r["n"]))
        have |= {leads.canon(x) for x in (r["a"], r["k"]) if x}
    recipes = {r["name"]: r for r in recipe_nodes()}
    learned = {m["about"] for m in told if m.get("label") == "Recipe"}
    out: List[Msg] = []

    def need(kind: str, why: str, seen: Tuple[str, ...] = ()) -> None:
        options = [leads.canon(x) for x in str(kind).split("/") if x]
        if not options or set(options) & have or options[0] in seen:
            return
        kind = options[0]
        want = recipe_wanted(world, me, kind)
        if want and want not in learned:
            out.append({"about": kind, "want": want, "for": why})
            return
        made = next((r for r in recipes.values() if r["makes"] == kind), None)
        if made is None:
            out.append({"about": kind, "want": "", "for": why})
            return
        for x in [*dict.fromkeys(made["needs"]), *([made["station"]] if made["station"] else [])]:
            need(x, kind, (*seen, kind))

    for m in told:
        for w in m.get("ways") or []:
            x = str(w["tool"] or w["on"])
            if x.startswith("kind:"):
                need(x[5:], w["changes"][0]["x"] if w["changes"] else "")
            elif x not in k.items and x not in places:
                out.append({"about": leads.node(x), "want": "", "for": w["changes"][0]["x"] if w["changes"] else ""})
        if m.get("label") == "Recipe":
            need(str(m["makes"]), "")
    return out


def _asking_on(world: Any, a: str, b: str, q: Msg, got: List[Msg], here: str) -> List[Msg]:
    """b 答了 a 的 q（got）；a 听完还缺什么，趁他在接着问，问到不缺了、或者问够了 MAX_ASKS 样。只读。"""
    import leads

    out = _direct(q, got, here)
    asked = {(leads.canon(q["about"]), bool(q.get("want")))}
    while len(asked) < MAX_ASKS and any(m["act"] == "tell" for m in out):
        x = next((x for x in _lacks(world, a, [m for m in out if m["act"] == "tell"])
                  if (leads.canon(x["about"]), bool(x["want"])) not in asked), None)
        if x is None:
            break
        asked.add((leads.canon(x["about"]), bool(x["want"])))
        more = {"act": "ask", "by": a, "to": b, "topic": leads.topic(x["about"]), "more": True,
                **{key: v for key, v in x.items() if v or key != "for"}}
        told = {m["about"] for m in out if m["act"] == "tell"}
        new = [m for m in answers(world, b, a, x["about"]) if m["act"] != "tell" or m["about"] not in told]
        if new:  # 刚才那句里已经有了的，不用再问
            out += [more, *_direct(more, new, here)]
    return out


def compose(world: Any, a: str, b: str, location: str, *, now: float, plans: Optional[Dict[str, Any]] = None,
            listener_speaks: bool = True) -> List[Msg]:
    """a 找 b 说话，两个人各说哪几条。plans：{谁: (剩下的步骤, 目标)}。不写世界。"""
    import asking
    import leads
    from knowledge import load_knowledge, recipe_wanted

    plans, out = plans or {}, []
    topic = asking.topic_of(world, a) or {}
    if topic.get("to") == b:
        if topic.get("ask"):
            import contract_types

            item = _own_item(world, contract_types.parse_goal(topic["ask"]) or [], a, b)
            need = float(topic["need"]) if topic.get("need") is not None else None
            out.append({"act": "request", "by": a, "to": b, "about": str(topic.get("kind") or ""), "goal": topic["ask"],
                        **({"buy": item} if item else _offered(world, a, b, topic["ask"], now=now)), **({"need": need} if need is not None else {})})
            if listener_speaks:
                out.append({**decide(world, a, b, topic["ask"], now=now, need=need,
                                     sake=str(topic.get("sake") or "")), "about": str(topic.get("kind") or "")})
        elif topic.get("about"):
            q = {"act": "ask", "by": a, "to": b, "about": str(topic["about"]), "topic": str(topic["topic"]),
                 "want": recipe_wanted(world, a, str(topic["about"])), **_purpose(world, a, str(topic["about"]))}
            out.append(q)
            if listener_speaks:
                got = answers(world, b, a, q["about"])
                if q.get("for") and all(m["act"] == "answer" and not m["tips"] for m in got):
                    # 问的这样他不知道，可知道她要办的那件事的什么：说那个
                    got = [m for m in answers(world, b, a, leads.node(q["for"])) if m["act"] == "tell"] or got
                out += _asking_on(world, a, b, q, got, location)
        else:
            out.append({"act": "say", "by": a, "to": b, "about": "", "topic": str(topic["topic"])})
    if listener_speaks:
        import excuses

        out += _delays(world, a, b, now=now) + _delays(world, b, a, now=now)
        out += excuses.waiting(world, a, b, now=now) + excuses.waiting(world, b, a, now=now)
        import deeds

        said = {m.get("deed") for m in out if m["act"] == "tell"}
        for x, y in ((a, b), (b, a)):
            got = deeds.question(world, x, y)
            out += [] if got and got[0]["deed"] in said else got
        ka, kb = load_knowledge(world, a), load_knowledge(world, b)
        mine, theirs = (_headed(world, *plans[w]) if w in plans else None for w in (a, b))
        told = {m["about"] for m in out if m["act"] == "tell"}
        to_a = _news(world, b, a, kb, ka, location, (mine or {}).get("node", ""))
        to_b = _news(world, a, b, ka, kb, location, (theirs or {}).get("node", ""))
        to_a = [m for m in to_a if m["about"] not in told]
        bare = {m["about"] for m in to_a + to_b if m["stock"] and _num(m["now"].get(m["stock"])) < 1}
        if mine:
            out.append({"act": "plan", "by": a, "to": b, **mine, "off": mine["node"] in bare})
        out += to_a + to_b
        if theirs and theirs["node"] not in bare:
            left = None
            if mine and mine["node"] == theirs["node"] and theirs["loc"] != location:
                fix = _fixtures(world, [theirs["node"]])[theirs["node"]]
                left = _num(_guess(theirs["node"], fix, kb).get(fix["stock"])) - mine["n"]
            out.append({"act": "plan" if left is None or left >= 1 else "yield", "by": b, "to": a, **theirs, "off": False})
        if not any(m["act"] in ("request", "ask", "say", "who") for m in out):  # 不是专为别的事来的：正事说完，顺便聊聊
            import small_talk

            out += small_talk.exchange(world, a, b, now)
    if not out:
        out = [{"act": "greet", "by": a, "to": b, "about": ""}]
        if listener_speaks:
            out.append({"act": "greet", "by": b, "to": a, "about": "", "back": True})
    return out


def subjects_in(world: Any, text: str) -> List[str]:
    """玩家打的字里提到的东西：世界里的名字（写成节点）和类别；游戏语言里的叫法也认。"""
    import game_lang
    import leads
    from knowledge import _mentions

    rows = world.run_query(
        "MATCH (x) WHERE x.name IS NOT NULL AND NOT any(l IN labels(x) WHERE l IN $p) "
        "RETURN x.name AS n, coalesce(x.archetype, '') AS a, coalesce(x.item_kind, '') AS k", p=list(leads.PRIVATE)) or []
    names = {str(r["n"]) for r in rows if r.get("n")}
    from content import get_content

    kinds = {str(v).lower() for r in rows for v in (r.get("a"), r.get("k")) if v} | set(get_content().archetypes)
    gloss = {str(k).lower(): str(v) for k, v in {**game_lang.tables("zh"), **game_lang.glossary("zh")}.items()}
    low, found = str(text or "").lower(), []

    def said(x: str) -> bool:
        local = gloss.get(x.lower()) or gloss.get(_word(x).lower()) or ""
        return _mentions(low, x.lower(), True) or _mentions(low, _word(x).lower(), True) or (
            len(local) >= 1 and re.search(r"[\u4e00-\u9fff]", local) is not None and local in low)

    for x in sorted(names, key=lambda n: (-len(n), n)):
        if said(x):
            found.append(leads.node(x))
    for x in sorted(kinds, key=lambda n: (-len(n), n)):
        if said(x) and leads.canon(x) not in found:
            found.append(leads.canon(x))
    return found


def answer_player(world: Any, player: str, npc: str, text: str) -> List[Msg]:
    """没有大模型时玩家打字问：认出问的是哪几样，照 npc 知道的答。只答，不替他答应事情。"""
    import leads

    out: List[Msg] = []
    subjects = [s for s in subjects_in(world, text) if s != leads.node(npc)][:2]
    for s in subjects:
        out += [m for m in answers(world, npc, player, s) if m not in out]
    return out or [{"act": "unclear", "by": npc, "to": player, "about": ""}]


# ---------- 写成人话 ----------

def _ago(t: float, now: float) -> str:
    from routine import until_text

    said = until_text(t, now)
    return "just now" if said in ("", "in 0 min", "0 min ago") else said


def _state_line(m: Msg, now: float) -> str:
    name, st, seen = m["about"], m["now"], _ago(m["t"], now)
    if m["stock"]:
        left = int(_num(st.get(m["stock"])))
        what = f"There is no {_word(m['kind'])} left at {name}." if left < 1 else \
            f"There should be about {left} {_word(m['kind'])} at {name}."
    else:
        need = [f"{int(_num(v))} {_word(p[5:])}" for p, v in sorted(st.items()) if p.startswith("need_") and _num(v) > 0]
        if need:
            what = f"{name} still needs {', '.join(need)}."
        elif any(p.startswith("need_") for p in st):
            what = f"{name} needs nothing more."
        elif "lit" in st:
            what = f"{name} is burning." if st["lit"] else f"{name} has gone out."
        else:
            what = f"{name}: " + ", ".join(f"{_word(p)} {v}" for p, v in sorted(st.items())) + "."
    src = str(m.get("src") or "")
    return what + (f" {src[5:]} told me; that was {seen}." if src.startswith("told:") else f" I saw it {seen}.")


def _tell_line(m: Msg, now: float) -> str:
    """说起一个实体的一句。"""
    if m.get("state"):
        return _state_line(m, now)
    name, label = _word(m["about"]), m.get("label")
    if label == "Deed":
        import deeds

        return deeds.line(m, _ago(m["t"], now))
    if label == "Fact":
        text = f"They say: {m['text']}" if m.get("rumor") else m["text"]
        return f"I still think about it: {text}" if m.get("again") else text
    if label == "Contract":
        return f"This is the deal: {m['text']}."
    if label == "Recipe":
        needs = [f"{n} {_word(k).replace('/', ' or ')}" for k, n in Counter(m.get("needs") or []).items()]
        return f"To make {_word(m['makes'])} you need {' and '.join(needs)}" + \
            (f", at {_word(m['station'])}." if m.get("station") else ".")
    if label == "Method":
        return " ".join(_way_line(w) for w in m["ways"]) + "".join(
            f" {_word(i)} is with {h}." if h else f" {_word(i)} is at {loc}." for i, loc, h in m.get("places") or [])
    if label == "Location":
        return f"I can tell you the way to {name}."
    if label in ("Person", "Item"):
        if m.get("holder"):
            return f"I have {name} myself." if m["holder"] == m["by"] else f"{m['holder']} has {name}. I saw it {_ago(m['t'], now)}."
        return f"{name} was at {m['loc']}. I saw it {_ago(m['t'], now)}." if label == "Item" else \
            f"{name} was at {m['loc']} when we last met, {_ago(m['t'], now)}."
    return f"I know of {name}" + (f": {m['text']}" if m.get("text") else ".")


def state_word(prop: str, value: Any) -> str:
    """一个结果说成一个词：locked=False → unlocked。没有专门说法的照属性写。"""
    word = {("locked", False): "unlocked", ("locked", True): "locked", ("lit", True): "burning",
            ("lit", False): "gone out"}.get((prop, value) if isinstance(value, bool) else ("", None))
    return word or f"{_word(prop)} {str(value).lower() if isinstance(value, bool) else value}"


def _way_line(w: Msg) -> str:
    import methods

    x = methods.means(w)
    how = f"Use {_word(x[5:] if x.startswith('kind:') else x)}" + (f" on {w['on']}" if w["act"] == "use_on" else "")
    return f"{how}: then " + ", ".join(f"{c['x']} is {state_word(c['prop'], c['value'])}" for c in w["changes"]) + "."


def _tip_line(x: Dict[str, Any], by: str) -> str:
    import leads

    kind = _word(leads.said(x["about"]))
    if x.get("guess"):
        return f"Maybe look at {x['where']} for {kind}, but that is only a guess."
    if x.get("where"):
        return f"You know the way: it is {x['where']}." if x["where"] == kind else f"Try {x['where']} for {kind}."
    if x["who"] == by:
        return f"I have {kind} myself."
    head = f"{x['who']} has {kind}" if x["rel"] == "holds" else f"Ask {x['who']} about {kind}"
    return head + (f"; I last saw them at {x['at']}." if x.get("at") else ". I don't know where they are.")


def _time_of(m: Msg) -> str:
    """这条信息里说的时间（英文）：「by Day 2 14:00」。"""
    import when

    return when.say(m["booked"]) if m.get("booked") else when.say(when.by_time(float(m["need"]), 0.0))


def my_time(m: Msg) -> str:
    """同 _time_of，说话的人自己的班说「my shift」。"""
    return _time_of(m).replace(f"{m['by']}'s shift", "my shift") if m.get("by") else _time_of(m)


# 不要钱的理由（free_help.py），说给对方听的；分内的事（duty）不用说
FREE_WORDS = {"gain": "That helps me too, so no need to pay.",
              "bond": "After all there is between us, I won't take your money."}


def _less(m: Msg) -> str:
    return f", {m['off']}% off for you" if m.get("off") else ""


def line_of(m: Msg, now: float) -> str:
    import leads

    act, about = m["act"], _word(leads.said(m.get("about") or ""))
    if act == "ask":
        said = f"Do you know how to make {about}, or where to get one?" if m.get("want") else f"Do you know {m['topic']}?"
        if m.get("for"):
            said += f" I'm trying to get to {m['for']}." if m.get("going") else f" It's for {_word(m['for'])}."
        return said
    if act == "answer":
        return " ".join(_tip_line(x, m["by"]) for x in m["tips"]) or f"I don't know anything about {about}."
    if act == "tell":
        return _tell_line(m, now)
    if act == "plan":
        return f"I'm going to {m['node']} for {m['n']} {about}" + (f", for {m['for']}." if m.get("for") else ".")
    if act == "yield":
        return f"There isn't enough {about} at {m['node']} for both of us. You take it."
    if act == "request" and m.get("buy"):
        return f"Can I buy {about} from you?"
    if act == "request":
        return f"Could you help me with {about}?" + (f" I need it {my_time(m)}." if m.get("need") is not None else "") + \
            (f" I will pay you {m['price']} cash." if m.get("price") else "")
    if act == "agree" and m.get("free") in FREE_WORDS:
        return FREE_WORDS[m["free"]] + (f" I will do it {my_time(m)}." if m.get("booked") else " All right, I will.")
    if act == "agree":
        if m.get("meet"):
            return f"All right, I will meet you at {_word(m['meet'])} {my_time(m)}."
        if m.get("booked") and m.get("price"):
            return f"All right, for {m['price']} cash{_less(m)}: you get it {my_time(m)}."
        if m.get("booked"):
            return f"All right, I will do it {my_time(m)}."
        return "All right, I will." if not m.get("price") else f"All right, for {m['price']} cash{_less(m)}."
    if act == "delay" and m.get("waiting_on"):
        return f"The {about} will be late: I am still waiting for {' and '.join(m['waiting_on'])}. " \
               f"Can you wait? I can do it {my_time(m)}."
    if act == "delay":
        return f"I'm late with {about}. Can you wait? I can do it {my_time(m)}."
    if act == "allow":
        return "All right, I can wait."
    if act == "insist":
        return "No, I need it when you said."
    if act == "excuse" and m.get("how"):
        return f"{'You' if m['who'] == m['to'] else m['who']} got in my way: {m['how']}."
    if act == "excuse":
        return f"{'You' if m['who'] == m['to'] else m['who']} took the {about} I needed for it."
    if act == "who":
        import deeds

        return deeds.ask_line(m)
    if act == "dunno":
        return "I don't know who it was."
    if act == "accept":
        return "I see. Then it wasn't your fault."
    if act == "doubt":
        return "I don't believe that."
    if act == "refuse":
        return f"I can't help with that: {m['why']}."
    if act == "say":
        return f"I came to talk to you about this: {m['topic']}"
    if act == "offer":
        return f"{about[:1].upper()}{about[1:]} will cost you {m['price']} cash{_less(m)}" + \
            (f", for you {my_time(m)}" if m.get("booked") else "") + ". Do you want it?"
    if act == "ask_place":
        return "Where should we meet?"
    if act == "ask_time":
        return f"What time should we meet at {about}?"
    if act == "noted":
        return "All right, I'll keep that in mind."
    if act == "thanks":
        return "Thank you."
    if act == "unclear":
        return "I'm not sure what you are asking about. Name a thing, a person or a place."
    return f"Hello to you too, {m['to']}." if m.get("back") else f"Hello, {m['to']}."


def render(msgs: List[Msg], now: float, *, raw: bool = False) -> List[Dict[str, str]]:
    """一条信息一句；同一个人接连几条并成一句台词。raw：不造句，直接摆标签（talk_raw.py），一条一行。"""
    import talk_raw

    out: List[Dict[str, str]] = []
    for m in msgs:
        text = talk_raw.text_of(m, now) if raw else line_of(m, now)
        if out and out[-1]["speaker"] == m["by"]:
            out[-1]["text"] += ("\n" if raw else " ") + text
        else:
            out.append({"speaker": m["by"], "text": text})
    return out


def tics(world: Any, who: Iterable[str]) -> Dict[str, str]:
    """这些人里有口癖的：名字 → 每句末尾带的词。"""
    return {r["n"]: r["t"] for r in world.run_query(
        "MATCH (p:Person) WHERE p.name IN $who AND trim(coalesce(p.verbal_tic, '')) <> '' "
        "RETURN p.name AS n, trim(p.verbal_tic) AS t", who=sorted(set(who))) or []}


def _add_tics(world: Any, lines: List[Dict[str, str]], bare: Iterable[Dict[str, str]] = ()) -> List[Dict[str, str]]:
    """每句末尾补上说话人的口癖；bare 里的是摆出来的标签，不是说的话，不补。"""
    from dialogue_service import with_tic

    skip = {id(x) for x in bare}
    said = [ln for ln in lines if id(ln) not in skip]
    has = tics(world, [ln["speaker"] for ln in said]) if said else {}
    return [dict(ln, text=with_tic(ln["text"], has[ln["speaker"]])) if id(ln) not in skip and ln["speaker"] in has else ln
            for ln in lines]


def mentions(name: str, text: str, gloss: Dict[str, str]) -> bool:
    """这段话里提到了 name（原名或译名）。"""
    from knowledge import _mentions

    local = gloss.get(name) or ""
    return _mentions(text.lower(), name.lower()) or bool(local and local in text)


def world_names(world: Any) -> List[str]:
    """说话时不能弄错的名字：人、地方、搬不动的东西。"""
    return [str(r["n"]) for r in world.run_query(
        "MATCH (x) WHERE x:Person OR x:Location OR (x:Item AND x.portable = false) RETURN x.name AS n") or [] if r.get("n")]


def _same_facts(plain: str, said: str, names: Iterable[str], gloss: Dict[str, str]) -> bool:
    """换了口吻的一句，提到的名字和数目跟原句一样：没漏、没多。"""
    if sorted(re.findall(r"\d+", plain)) != sorted(re.findall(r"\d+", said)):
        return False
    return all(mentions(n, plain, gloss) == mentions(n, said, gloss) for n in names)


def translate(world: Any, lines: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """请大模型把每句换成说话人的口吻。只换说法：对不上的句子、出错、超时，照用原句。"""
    if not lines:
        return lines
    try:
        import game_lang
        from dossier import _persona
        from llm_router import invoke_primary

        people = {ln["speaker"]: _persona(world, ln["speaker"]) or "-" for ln in lines}
        prompt = ("Rewrite each line the way its speaker would say it. Keep the meaning exactly: every name, number, "
                  "time, yes or no stays; add no fact, promise, name or number. Write numbers as digits.\n"
                  f"Speakers: {json.dumps(people, ensure_ascii=False)}\n"
                  f"Lines: {json.dumps([dict(ln, i=i) for i, ln in enumerate(lines)], ensure_ascii=False)}\n"
                  'Answer with JSON only: {"lines": ["...", ...]}, one string per line, in the same order.')
        raw = invoke_primary(prompt, system="You only rephrase lines of dialogue. JSON only.",
                             max_tokens=int(os.getenv("DIALOGUE_MAX_TOKENS", "400")),
                             timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30")))
        said = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])["lines"]
        if not isinstance(said, list) or len(said) != len(lines):
            return lines
        names = world_names(world)
        gloss = game_lang.glossary()
        return [dict(ln, text=str(s).strip()) if str(s).strip() and _same_facts(ln["text"], str(s), names, gloss) else ln
                for ln, s in zip(lines, said)]
    except Exception:  # noqa: BLE001
        logger.debug("lines not rephrased", exc_info=True)
        return lines


# ---------- 整段对话 ----------

def dialogue(world: Any, a: str, b: str, location: str, *, loop: Any = None, listener_speaks: bool = True,
             player_message: str = "", use_llm: bool = False, raw: bool = False,
             history: Optional[List[Dict[str, str]]] = None, guided: bool = False, memory: Any = None) -> Dict[str, Any]:
    """同 dialogue_service.generate_talk_dialogue 的返回：只生成，不写世界。
    guided：标签是主要内容，大模型查了工具再用自己的话说（talk_agent.py）；不然只换说法（translate）。"""
    from combat import now as world_now

    now = float(loop.sim_time) if loop is not None else world_now(world)
    if player_message and use_llm:
        import player_talk

        msgs = player_talk.reply(world, a, b, player_message, history, now=now)
    elif player_message:
        msgs = answer_player(world, a, b, player_message)
    else:
        plans = {n: got for n in (a, b) if loop is not None and (got := loop.talk_plan(n)) is not None}
        msgs = compose(world, a, b, location, now=now, plans=plans, listener_speaks=listener_speaks)
    spoken = [m for m in msgs if not player_message or m["by"] != a]  # 玩家的话是他自己打的，不用替他说
    lines, calls = render(spoken, now, raw=raw), []
    bare = lines if raw else []  # 摆成标签的那几句
    if use_llm:
        import game_lang

        plain = lines
        if guided:
            import talk_agent

            lines, calls = talk_agent.speak(world, plain, spoken, a, b, location, memory=memory, loop=loop, history=history,
                                            player_message=player_message)
        else:
            lines = translate(world, lines)
        if game_lang.current() != "en":  # 没换成的那句：固定句式只有英文，摆标签（有译文）
            raw = True
            bare = render(spoken, now, raw=True)
            lines = [r if ln == p else ln for ln, p, r in zip(lines, plain, bare)]
    lines = _add_tics(world, lines, bare)
    import sources

    sources.attach_tags(world, lines, spoken, now, calls=calls)
    if player_message:
        lines = [{"speaker": a, "text": player_message}] + lines
    aside = ""
    if calls:
        from npc_tools import aside_text

        aside = aside_text(lines[-1]["speaker"], calls, partner=a if lines[-1]["speaker"] == b else b)
    return {"summary": f"{a} and {b} talked at {location}", "lines": lines, "source": SOURCE, "tags": msgs,
            **({"tool_calls": calls} if calls else {}), **({"aside": aside} if aside else {}),
            "tags_t": now, "raw": raw, "player_message": player_message or next((x["text"] for x in lines if x["speaker"] == a), ""),
            "utterance_source": "provided" if player_message else SOURCE,
            # 有大模型听得懂回话时，跟玩家说的话才有下文
            **({"player": a if player_message else b} if use_llm and (player_message or not listener_speaks) else {}),
            **({"awaiting_reply": bool(lines)} if use_llm and not listener_speaks else {})}


def apply(world: Any, dlg: Dict[str, Any], *, memory: Any = None) -> None:
    """标签落到世界里：听的人记住，答应的成交。"""
    import circles
    import leads
    from knowledge import hear_plan

    now, learned = float(dlg.get("tags_t") or 0.0), {}
    tags = dlg.get("tags") or []
    for i, m in enumerate(tags):
        by, to, notes = m["by"], m["to"], []
        if m["act"] == "ask" and m.get("more"):  # 顺着问的也记上问过了，免得为它再跑一趟（头一样由 _after_talk 记）
            reply = tags[i + 1] if i + 1 < len(tags) else {}
            leads.asked(world, by, to, m["about"], t=now,
                        useful=reply.get("act") == "tell" or bool(reply.get("tips")))
        if m["act"] == "tell":
            if hear(world, to, m, now=now):
                notes = [_tell_line(m, now)]
            if m.get("label") != "Deed":
                circles.shared(world, by, to, str(m["about"]), str(m.get("label") or "Item"), t=now)  # 早知道的也算说起过
        elif m["act"] == "who":
            import deeds

            deeds.asked(world, by, m["deed"], to)
        elif m["act"] == "plan" and not m.get("off"):
            hear_plan(world, to, m["node"], m["loc"], by, m["n"], t=now)
        elif m["act"] == "answer":
            notes = leads.pass_on(world, by, to, m["tips"], t=now)
        elif m["act"] in ("allow", "insist"):
            import deals
            import ripple

            deal = deals.load(world, m["deal_id"])
            ripple.told(world, to, by, m["deal_id"], allowed=m["act"] == "allow")
            if deal and m["act"] == "allow":
                deals.set_time(world, deal, to, m["booked"], delayed=True)
        elif m["act"] == "excuse":
            import excuses

            excuses.tell(world, m, now=now, allowed=any(x["act"] == "allow" for x in tags[i + 1:i + 2]))
        elif m["act"] == "agree":
            made, why = _strike(world, m, now=now, memory=memory)
            if made:
                dlg.setdefault("deals", []).append(made)
            if why:  # 说了答应、当场却没成（钱不够、东西刚没了）：改口，谁都不会干等
                dlg["no_deal"] = why
                if m["by"] == dlg.get("player"):  # 不替玩家说话：由对方说没成
                    m = {**m, "by": m["to"], "to": m["by"]}
                sorry = render([{**m, "act": "refuse", "why": why}], now, raw=bool(dlg.get("raw")))
                dlg["lines"] = list(dlg.get("lines") or []) + _add_tics(world, sorry, sorry if dlg.get("raw") else ())
        if notes:
            learned.setdefault(to, []).extend(notes)
    if learned:
        dlg["knowledge_gained"] = learned
    if dlg.get("player"):
        import player_talk

        player_talk.settle(world, dlg.get("tags") or [], dlg["player"], now=now)


def bare_ahead(world: Any, who: str, steps: Iterable[Any], here: str) -> Tuple[str, str]:
    """who 剩下的步骤要去采的地方，照她现在知道的已经没得采了：(采集点, 出什么)；还有就是 ("", "")。"""
    from knowledge import load_knowledge

    head = _headed(world, steps)
    if not head or head["loc"] == here:
        return "", ""
    k = load_knowledge(world, who)
    if k.omniscient:
        return "", ""
    fix = _fixtures(world, [head["node"]])[head["node"]]
    return (head["node"], head["about"]) if _num(_guess(head["node"], fix, k).get(fix["stock"])) < 1 else ("", "")
