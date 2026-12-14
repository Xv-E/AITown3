"""
合约类型：人和人之间的每一种交易都是一种合约（点菜、买、卖、挂委托、请人帮忙……），成交时一律记成约定（deals.py）。

加一种合约 = 内容规则里写几个谓词 + 一个内容动作，引擎不用改：

  规则（content/<包>/rules/*.pl）：
    contract(Type, 我, Args, 约定)          这一笔成交是什么样：_{parties: [...], terms: [...], location: 地点}
    cannot_contract(Type, 我, Args, 为什么)   成不了的原因（不在、钱不够、对方不答应……）
    plan_contract(Type, 我, Args)            规划器能考虑的几笔（跟谁按类买、卖哪件给谁、点哪道菜）
    contract_would_be(Type, 我, Args, 约定)   不管她在哪、钱够不够，这一笔会是什么样（location = 要到哪去成交）
  动作（content/<包>/actions/*.json）的效果（玩家、大模型点名做的那一笔）：
    {"op": "contract", "type": "order", "args": {"dish": "bowl_of_stew"}, "price": 4}
      args     交给规则的参数，可以用动作参数（@seller、@i）
      price    点菜动作写菜价：菜单只写在这里（rulebook 的 menu/2）

规划（planning_deals）：规划器不看合约动作，问规则 plan_contract + contract_would_be，把条款翻译成规划效果，
当这一笔一定办得成——付钱就是付钱；给她东西就是她手上多一件那一类的（不管是哪一件、现在有没有）；
她交出去的那件照规则给的 ops 交过去；location 是她得去的地方。翻译不了的（要人替她做事、还没定跟谁）不加。
计划里这一步还原成 deal 动作（DEAL）：执行时按同样的 Args 跟规则成交，规则按当时的世界挑那一件、算价钱；
成不了（卖光了、人不在）这一步就失败，带着规则说的原因重新规划。

条款里写 now: true 的当场由代码办掉（deals.py），全部当场办完的约定成交时就了结了（一手交钱一手交货的买卖）；
还有要人去办的，她的计划到这一步就算办完（东西由约定送来），见 game_loop。

大模型也能直接成交：目标 "Order"（args=[菜名]）= place(type="order", args={"dish": 菜名})。
规则里推出来的成交（店主问过客人以后）走 rule_extensions 的 make_deal。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

WAIT_COST = 0.5  # 规划时，要等别人办的每一条算多少步：托别人总比当场办完慢一点

_left_open: Dict[str, str] = {}  # 刚成交、还有要人办的条款：谁 → 约定 id（game_loop 读了就清）


def dish_name(word: Any) -> str:
    """args 里写的东西名 → 规则里的写法（kind:bowl_of_stew / "Bowl of stew" → bowl_of_stew）。"""
    return str(word or "").strip().lower().removeprefix("kind:").replace(" ", "_")


# ---------- 动作里的合约 ----------

def contract_ops(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [e for e in spec.get("effects") or [] if isinstance(e, dict) and e.get("op") == "contract"]


def actions_of(content: Any, type_: str = "") -> Dict[str, Dict[str, Any]]:
    """合约动作 → 它的合约效果（只要某一种就给 type_）。"""
    out: Dict[str, Dict[str, Any]] = {}
    for name, spec in (getattr(content, "actions", None) or {}).items():
        for e in contract_ops(spec):
            if not type_ or e.get("type") == type_:
                out[name] = e
                break
    return out


# ---------- 成交 ----------

def make(world: Any, spec: Dict[str, Any], *, now: float, memory: Any = None,
         type_: str = "") -> Tuple[Optional[Dict[str, Any]], str]:
    """规则给的一笔（parties / terms / location）记成约定。返回 (约定, 一句话)。
    还不知道跟谁的（parties 里有 ""，条款 by / for 是 ""）是挂出去等人接的：委托板上的一张（_post）。"""
    import deals

    if any(str(t.get("by") or "") == "" or str(t.get("for") or "") == "" for t in spec.get("terms") or []):
        return _post(world, spec, now=now, type_=type_ or str(spec.get("type") or "request"))
    parties = [str(p) for p in spec.get("parties") or [] if str(p)]
    terms = []
    for t in spec.get("terms") or []:
        t = dict(t)
        kind = str(t.get("kind"))
        one = deals.term(kind, str(t.get("by")), str(t.get("for")),
                         what=str(t.get("what") or ""), count=int(t.get("count") or 1),
                         cash=int(t.get("cash") or 0), step=int(t.get("step") or 1),
                         do=dict(t["do"]) if isinstance(t.get("do"), dict) else None)
        for k, v in t.items():  # 规则另外写的（now / ops / item……）原样带上
            if k not in one and v not in (None, "", []):
                one[k] = v
        terms.append(one)
    if len(parties) < 2 or not terms:
        return None, "nothing to agree on"
    deal, said = deals.make(world, parties, terms, now=now, location=str(spec.get("location") or ""),
                            memory=memory, type_=type_ or str(spec.get("type") or ""))
    return deal, said


def _post(world: Any, spec: Dict[str, Any], *, now: float, type_: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """挂出去等人接：谁把那类东西交给她（give "" → 她），她付酬劳（pay 她 → ""，不写就按 job_board.reward_for）。
    存成委托板上的一张（job_board.post）：接下的人待办上一条，送到时付酬劳、后果由规则定（todos.settle）。"""
    import job_board

    terms = [dict(t) for t in spec.get("terms") or []]
    give = next((t for t in terms if t.get("kind") == "give" and not t.get("by")), None)
    if give is None or not give.get("for") or not give.get("what"):
        return None, "Only asking for a thing can be posted on the board"
    poster, kind = str(give["for"]), dish_name(give["what"])
    if not job_board.known_kind(world, kind):
        return None, f"There is no such thing as {kind} here to ask for"
    helped = job_board.helping_with(world, poster, kind)
    if helped:
        return None, (f"{kind} is what {helped} asked for; putting it back on the board won't get it. "
                      f"Get {kind} yourself, or drop the to-do")
    pay = next((t for t in terms if t.get("kind") == "pay" and t.get("by") == poster and not t.get("for")), None)
    got = job_board.post(world, poster, kind, at=now, reason=str(spec.get("why") or ""),
                         reward=None if pay is None else int(pay.get("cash") or 0), contract=type_)
    if got is None:
        return None, f"Your request for {kind} is already on the board"
    paying = f", paying {got['reward']}" if got.get("reward") else ", no pay"
    return dict(got, status="open"), f"Posted a request on the board: {kind}{paying}"


def place(world: Any, type_: str, who: str, args: Dict[str, Any], *, now: float,
          memory: Any = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """who 跟人成交一笔 type_ 合约：规则同意就成交（返回约定和一句话），不同意返回 (None, 为什么)。"""
    from prolog_engine import atom
    from rulebook import ask

    a = atom(dict(args or {}))
    got = ask(world, "D", f"once(contract({atom(type_)}, {atom(who)}, {a}, D))", at=now)
    if not got or not isinstance(got[0], dict):
        why = ask(world, "W", f"once(cannot_contract({atom(type_)}, {atom(who)}, {a}, W))", at=now)
        return None, str(why[0]) if why else f"No {type_} can be agreed here"
    deal, said = make(world, got[0], now=now, memory=memory, type_=type_)
    if deal is not None and deal.get("status", "open") == "open":
        _left_open[who] = str(deal.get("id") or "")
    return deal, said


def left_open(who: str) -> str:
    """她刚成交、还有要人办的条款的那笔（读了就清）：有就是她的计划到这一步就算办完。"""
    return _left_open.pop(who, "")


# ---------- 规划：规则说的条款 → 规划效果 ----------

def her_share(terms: List[Dict[str, Any]], who: str) -> Optional[Tuple[float, int, int]]:
    """这一笔落在 who 身上的：(净付的钱, 她要办的几条, 要等别人办的几条)；她自己就是她要得到的东西的来源时返回 None。

    钱：她付出的 − 她收回的；付给自己的不算。
    她要办的：她要交给别人 / 替别人做的、不是当场办掉的每一条。
    要等别人办的：别人要交给她 / 替她做的、不是当场办掉的每一条。
    来源：她得先把一样东西交出去、之后才有人把同样的东西交给她（厨师给自己的店点）——那她要办的就是"弄到它"本身，
    代价至少是自己弄 + 净付的钱，总比自己弄贵：不用算，规划时去掉。"""
    money, mine, waits = 0.0, 0, 0
    first_give: Dict[str, int] = {}
    first_get: Dict[str, int] = {}
    for t in terms:
        by, to, step = str(t.get("by")), str(t.get("for")), int(t.get("step") or 1)
        if by == to:
            continue
        kind = t.get("kind")
        if kind == "pay":
            money += float(t.get("cash") or 0) * ((by == who) - (to == who))
            continue
        later = not t.get("now")
        if by == who and later:
            mine += 1
        elif to == who and later:
            waits += 1
        if kind == "give":
            what = dish_name(t.get("what"))
            if by == who:
                first_give[what] = min(first_give.get(what, step), step)
            if to == who:
                first_get[what] = min(first_get.get(what, step), step)
    for what, step in first_give.items():
        if what in first_get and step < first_get[what]:
            return None
    return money, mine, waits


def menu(content: Any) -> Dict[str, Any]:
    """菜单：点菜合约（type order）的动作 → {菜: 价钱}（价钱只写在动作里）。"""
    out: Dict[str, Any] = {}
    for _, op in sorted(actions_of(content, "order").items()):
        dish = dish_name((op.get("args") or {}).get("dish"))
        if dish and op.get("price") is not None:
            out.setdefault(dish, op["price"])
    return out


DEAL = "deal"  # 计划里的一笔交易还原成的动作（content/base/actions/deal.json）：c、type、args（JSON）、cash（她净付多少）
_step_costs: Dict[Tuple[str, str], float] = {}  # (type, args) → 这一笔的另加代价（goal_planner 比计划时用）


def args_text(args: Dict[str, Any]) -> str:
    import json

    return json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def deal_spec(type_: str, args: Dict[str, Any], deal: Dict[str, Any], who: str, archetypes: Any = (),
              *, weight: float = 1.0) -> Optional[Dict[str, Any]]:
    """规则给的一笔（contract_would_be 的结果）→ 给规划器看的一个动作，当它一定办得成。翻译不了的返回 None。
    动作带 "deal" = {type, args, net: 她净付多少（负的是她收钱）, at: 去哪成交, gives: 她交出去的那件, cost}。"""
    terms = [dict(t) for t in deal.get("terms") or [] if isinstance(t, dict)]
    if not terms or any(str(t.get("kind")) not in ("pay", "give") or not t.get("by") or not t.get("for")
                        for t in terms):
        return None  # 要人替她做事（do）、还没定跟谁（委托板）：另有办法（hire / post_request）
    share = her_share(terms, who)
    if share is None:
        return None
    paid, mine, waits = share
    me = "@c"

    def name(p: Any) -> str:
        return me if str(p) == who else str(p)

    def swap(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: swap(x) for k, x in v.items()}
        if isinstance(v, list):
            return [swap(x) for x in v]
        return me if v == who else v

    at = str(deal.get("location") or "")
    requires: List[Dict[str, Any]] = [{"op": "person_at", "person": me, "location": at}] if at else []
    effects: List[Dict[str, Any]] = []
    gives = ""
    for t in terms:
        by, to = str(t["by"]), str(t["for"])
        if by == to:
            continue
        if t["kind"] == "pay":
            effects.append({"op": "pay", "from": name(by), "to": name(to), "amount": int(t.get("cash") or 0)})
        elif by == who:  # 她交出去的：规则点名了哪一件、怎么交（ops）
            item, ops = str(t.get("item") or ""), t.get("ops")
            if not item or not isinstance(ops, list):
                return None
            requires.append({"op": "has_item", "person": me, "item": item})
            effects += [swap(dict(o)) for o in ops if isinstance(o, dict)]
            gives = item
        elif to == who:  # 给她的：她手上多一件那一类的
            kind = dish_name(t.get("what") or t.get("item"))
            if not kind:
                return None
            effects.append({"op": "spawn_item", "held_by": me, ("archetype" if kind in archetypes else "item_kind"): kind})
    if not effects:
        return None
    text = args_text(args)
    net = float(paid)
    if net > 0:
        requires.append({"op": "money_gte", "person": me, "value": int(net)})
    cost = max(0.0, net) * weight + mine + waits * WAIT_COST
    _step_costs[(type_, text)] = cost
    label = "--".join(_ident(str(v)) for _, v in sorted(args.items()))
    return {"name": f"{DEAL}--{_ident(type_)}--{label}",
            "params": [{"name": "c", "type": "Person", "source": "self"}],
            "requires": requires, "effects": effects,
            "decode_as": {"action": DEAL, "args": [me, type_, text, f"{net:g}"]},
            "deal": {"type": type_, "args": dict(args), "net": net, "at": at, "gives": gives, "cost": cost}}


def planning_deals(world: Any, who: str, *, weight: float = 1.0) -> List[Dict[str, Any]]:
    """她这次规划能考虑的交易（规则的 plan_contract），每一笔翻译成一个规划动作（deal_spec）。"""
    from content import get_content
    from prolog_engine import atom
    from rulebook import ask

    try:
        got = ask(world, "_{type: T, args: A, deal: D}",
                  f"plan_contract(T, {atom(who)}, A), once(contract_would_be(T, {atom(who)}, A, D))")
    except Exception:  # noqa: BLE001
        return []
    archetypes = getattr(get_content(), "archetypes", {}) or {}
    out, seen = [], set()
    for row in got or []:
        if not isinstance(row, dict) or not isinstance(row.get("deal"), dict) or not isinstance(row.get("args"), dict):
            continue
        spec = deal_spec(str(row["type"]), dict(row["args"]), row["deal"], who, archetypes, weight=weight)
        if spec is not None and spec["name"] not in seen:
            seen.add(spec["name"])
            out.append(spec)
    return out


def step_cost(action: str, args: List[Any]) -> Optional[float]:
    """计划里一步 deal 的另加代价（规划时算的）；不是 deal 返回 None。"""
    if action != DEAL or len(args) < 3:
        return None
    return _step_costs.get((str(args[1]), str(args[2])), 0.0)


# ---------- 规划时临时加的合约动作（compiler 的 extra_actions） ----------

POST_WAIT_COST = 4.0  # 挂委托：要等不知道是谁来接，比点菜（有人在店里）慢得多


def _ident(text: str) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9_]+", "_", str(text)).strip("_") or "x"


def _wanted_kinds(conditions: List[Dict[str, Any]], who: str) -> List[str]:
    out = []
    for c in conditions or []:
        if c.get("op") == "has_item" and str(c.get("person")) in (who, "@self", "@actor"):
            item = str(c.get("item") or "")
            if item.startswith("kind:"):
                out.append(item[len("kind:"):].strip().lower())
    return list(dict.fromkeys(k for k in out if k))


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
            "effects": fix(copy.deepcopy(give.get("effects") or [])),
            "decode_as": {"action": str(give["name"]), "args": [f"@{n}" if n != receiver else poster for n in names]}}
    if reward > 0:
        spec["effects"].append({"op": "pay", "from": poster, "to": f"@{giver}", "amount": int(reward)})
    return spec


def _post_spec(kind: str, archetypes: Any) -> Dict[str, Any]:
    """挂委托求一件：规划时当作那类东西到了她手上（跟点菜一样），还原成 post_request 动作。"""
    spawn = {"op": "spawn_item", "held_by": "@c"}
    spawn["archetype" if kind in archetypes else "item_kind"] = kind
    return {"name": f"post_request--{_ident(kind)}", "params": [{"name": "c", "type": "Person", "source": "self"}],
            "requires": [], "effects": [spawn], "decode_as": {"action": "post_request", "args": ["@c", kind]}}


HELP_WAIT_COST = 2.0  # 请人代做：得等他走过去做完


def _hire_spec(spec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """请人代做一个动作（动作里写着 "delegable": {"price": N}）：给规划器看的一个动作，还原成 hire。
    她跟帮手在同一个地方谈妥（meet），之后算作帮手做了那个动作：效果照原样，只是做的人换成帮手；
    原来交到做的人手上的东西还是交到她手上；她付帮手 price。帮手怎么走过去由他自己规划（他待办上的一条）。"""
    import copy

    how = spec.get("delegable")
    params = list(spec.get("params") or [])
    if not isinstance(how, dict) or len(params) < 2 or params[0].get("type") != "Person":
        return None
    actor = str(params[0]["name"])
    names = {str(p.get("name")) for p in params}
    if names & {"hirer", "helper", "meet"}:
        return None
    named = [p for p in params[1:] if p.get("type") != "Location"]
    if len(named) > 1:
        return None  # 待办只认一个点名的东西（todos.task_goal）
    me = {f"@{actor}", "@actor"}

    def sub(v: Any, key: str = "") -> Any:
        if isinstance(v, dict):
            gets = v.get("op") == "link" and v.get("rel") == "HAS_ITEM"
            return {k: ("@hirer" if (k == "held_by" or (gets and k == "a")) and x in me else sub(x, k))
                    for k, x in v.items()}
        if isinstance(v, list):
            return [sub(x, key) for x in v]
        return "@helper" if v in me else v

    requires = [r for r in spec.get("requires") or []
                if not (r.get("op") == "person_at" and r.get("person") in me)]  # 帮手自己会走过去
    out = {"name": f"hire--{_ident(spec['name'])}",
           "params": [{"name": "hirer", "type": "Person", "source": "self"},
                      {"name": "helper", "type": "Person", "source": "people_here"},
                      {"name": "meet", "type": "Location", "source": "here"}] + copy.deepcopy(params[1:]),
           "requires": [{"op": "neq", "a": "@hirer", "b": "@helper"},
                        {"op": "person_at", "person": "@hirer", "location": "@meet"},
                        {"op": "person_at", "person": "@helper", "location": "@meet"}] + sub(copy.deepcopy(requires)),
           "effects": sub(copy.deepcopy(spec.get("effects") or [])),
           "decode_as": {"action": "hire", "args": ["@hirer", "@helper", str(spec["name"]),
                                                    f"@{named[0]['name']}" if named else "",
                                                    str(int(how.get("price") or 0))]}}
    price = int(how.get("price") or 0)
    if price > 0:
        out["effects"].append({"op": "pay", "from": "@hirer", "to": "@helper", "amount": price})
    return out


def planning_actions(world: Any, who: str, conditions: List[Dict[str, Any]], *,
                     weight: float = 1.0) -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
    """这次规划临时加的合约动作，和它们另加的代价：
      接委托板上别人的有偿委托（fulfil_request--挂的人--类）：交那类东西给他，拿到酬劳——挣钱和花钱排进同一个计划；
      挂委托求她要的东西（post_request--类，只对目标里她要的那几类、还没挂着的、她付得起足额酬劳的）：
        代价 = 酬劳 × coin_weight + POST_WAIT_COST（要等人接）；
      请人代做（hire--动作，动作里写着 delegable）：代价 = 价钱 × coin_weight + HELP_WAIT_COST；
      规则说她能做的交易（deal--类型--参数，planning_deals）：代价 = 净付的钱 × coin_weight + 她要办的 + 要等别人办的。
    内容里没有 give / post_request / hire / deal 动作的就不加那一种。"""
    from content import get_content

    content = get_content()
    specs: List[Dict[str, Any]] = []
    costs: Dict[str, float] = {}
    if DEAL in content.actions:
        for spec in planning_deals(world, who, weight=weight):
            specs.append(spec)
            costs[spec["name"]] = spec["deal"]["cost"]
    give = content.actions.get("give")
    if give:
        import money

        for job in money.paid_jobs(world, who):
            spec = _fulfil_spec(give, str(job["poster"]), str(job["kind"]), int(job["reward"]))
            if spec is not None:
                specs.append(spec)
    if "hire" in content.actions:
        for spec in content.actions.values():
            hire = _hire_spec(spec) if spec.get("delegable") else None
            if hire is not None:
                specs.append(hire)
                costs[hire["name"]] = int(spec["delegable"].get("price") or 0) * weight + HELP_WAIT_COST
    if "post_request" in content.actions:
        import job_board

        for kind in _wanted_kinds(conditions, who):
            if job_board.open_request(world, who, kind) or not job_board.known_kind(world, kind) \
                    or job_board.helping_with(world, who, kind):
                continue
            fair = job_board.fair_reward(world, kind)
            if job_board.reward_for(world, who, kind) < fair:
                continue  # 付不起像样的酬劳：规划器不替她去求人（要不要求、给多少，她自己决定：Ask for help）
            spec = _post_spec(kind, getattr(content, "archetypes", {}) or {})
            specs.append(spec)
            costs[spec["name"]] = fair * weight + POST_WAIT_COST
    return specs, costs
