"""白帮忙：什么情况下不要钱。这里只收集事实，放不放行全由规则定（content/base/rules/trade.pl 的 free_help/4）。

  duty    分内的事（own_duty：仆人对主人、同一处干活的）
  kin     一家人（同一个带 kin 特性的群体，groups.pl）
  amends  他拿过她要用的东西、还没补上（关系档案 took_needed）；帮完了这笔就清
  rescue  她快饿倒、渴倒、病倒了，要的正是救急的东西，又付不起；在卖的货也给
  gain    对他也有好处：他清单上的事正缺这一条，或者她要这个就是为了办答应他的事
  trifle  举手之劳：半个钟头里办得完，东西也不值钱
不看好感，不记人情：帮完两清。当面托人（talk_tags.decide）、规划时估价（contract_types.quote）、委托板（board）共用。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

SICK = 50.0  # 病到这个程度算急（survival：0–100）

WHY = {"duty": "it is your job to help them", "kin": "they are your family",
       "amends": "you took something they needed and have not made up for it",
       "rescue": "they are in a bad way and can't pay", "gain": "it helps you too", "trifle": "it is no trouble"}


def _wanted(goal: List[Dict[str, Any]]) -> List[str]:
    return [str(c.get("item") or "").removeprefix("kind:").lower() for c in goal if c.get("op") == "has_item"]


def _gives(world: Any, kind: str, prop: str) -> bool:
    """这类东西（或这一件）补得了 prop。"""
    from content import get_content

    for name, spec in get_content().archetypes.items():
        if kind in (str(name).lower(), str(spec.get("item_kind") or "").lower()) \
                and float((spec.get("props") or {}).get(prop) or 0) > 0:
            return True
    return bool(world.run_query(
        f"MATCH (i:Item) WHERE (toLower(i.name) = $k OR toLower(coalesce(i.item_kind, '')) = $k "
        f"OR toLower(coalesce(i.archetype, '')) = $k) AND coalesce(i.`{prop}`, 0) > 0 RETURN 1 AS ok LIMIT 1", k=kind))


def urgent(world: Any, who: str, goal: List[Dict[str, Any]]) -> bool:
    """who 眼看要倒下了（面对面看得出来），要的正好能救急。没开生存的世界里没有这回事。"""
    import survival

    kinds = _wanted(goal)
    s = survival.person_survival(world, who) if kinds else None
    if not s:
        return False
    lacking = [n for n in survival.NEEDS if s[f"{n}_level"] in ("critical", "empty")]
    if s["disease_severity"] >= SICK:
        lacking.append("cure_power")
    return any(_gives(world, k, prop) for k in kinds for prop in lacking)


def gains(world: Any, helper: str, goal: List[Dict[str, Any]], sake: str = "") -> bool:
    """这件事办成了，helper 自己清单上的哪件也更近一步。sake：她说了这是为了替谁办事。"""
    import purpose
    import todos

    if sake and sake == helper:
        return True
    for t in todos.load(world, helper):
        if t.get("aside") or t.get("done"):
            continue
        need = [purpose._mine(helper, c) for c in (t.get("goal") or {}).get("conditions") or []]  # noqa: SLF001
        need += [c for g in purpose._gaps(t) for c in purpose.lack(helper, g)]  # noqa: SLF001
        if any(purpose.brings(world, g, c) and not purpose.believes(world, helper, c) for g in goal for c in need):
            return True
    return False


def why(world: Any, helper: str, client: str, goal: List[Dict[str, Any]], *, price: int, sale: bool = False,
        broke: bool = False, takes: Optional[float] = None, sake: str = "", guess: bool = False,
        pressing: Optional[bool] = None, at: Optional[float] = None) -> str:
    """helper 白帮 client 的理由（上面几种之一）；要收钱的是 ""。sale：本来就在卖的货。
    guess：是 client 自己在估（规划）：他清单上有什么她不知道。pressing：急不急（委托上写着的）；不给就当面看。"""
    from prolog_engine import atom
    from rulebook import ask

    known = ["sale"] * sale + ["broke"] * broke + [f"price({int(price)})"]
    if takes is not None:
        known.append(f"takes({float(takes)})")
    if broke and (urgent(world, client, goal) if pressing is None else pressing):
        known.append("urgent")
    if not sale and ((sake and sake == helper) if guess else gains(world, helper, goal, sake)):
        known.append("gain")
    got = ask(world, "W", f"once(free_help({atom(helper)}, {atom(client)}, [{', '.join(known)}], W))", at=at)
    return str(got[0]) if got else ""


def is_sale(world: Any, seller: str, goal: List[Dict[str, Any]], *, at: Optional[float] = None) -> bool:
    """要的是 seller 挂着在卖的货。"""
    from prolog_engine import atom
    from rulebook import ask

    for c in goal:
        if c.get("op") != "has_item":
            continue
        item = str(c.get("item") or "")
        q = f"offering({atom(seller)}, {atom(item[5:].lower())})" if item.lower().startswith("kind:") \
            else f"on_sale({atom(seller)}, {atom(item)})"
        if ask(world, "yes", f"once({q})", at=at):
            return True
    return False


def board(world: Any, me: str, req: Dict[str, Any], *, at: Optional[float] = None) -> str:
    """委托板上没有酬劳的一张（job_board._view），me 凭什么去办；没道理就是 ""。"""
    import job_board
    from contract_types import thing_goal

    goal, price = thing_goal(req["poster"], req["kind"]), job_board.fair_reward(world, req["kind"])
    known = dict(price=price, sale=is_sale(world, me, goal, at=at), broke=True, sake=str(req.get("sake") or ""),
                 pressing=bool(req.get("urgent")), at=at)
    got = why(world, me, req["poster"], goal, **known)
    if got or not _maybe_trifle(world, price, at=at):
        return got
    return why(world, me, req["poster"], goal, takes=_takes(world, me, req), **known)


def _maybe_trifle(world: Any, price: int, *, at: Optional[float] = None) -> bool:
    """便宜得可能算举手之劳：才值得去排一次计划看要多久。"""
    from rulebook import ask

    return bool(ask(world, "yes", f"trifle(0, {int(price)})", at=at))


def _takes(world: Any, me: str, req: Dict[str, Any]) -> Optional[float]:
    import talk_tags
    from goal_feasibility import assess_goal

    return talk_tags._takes(world, me, assess_goal(world, me, {  # noqa: SLF001
        "goal": "Fulfil request", "target_entity": req["poster"], "args": [f"kind:{req['kind']}"]}))


def unpaid_for_nothing(world: Any, me: str, poster: str, kind: str = "", *, at: Optional[float] = None) -> str:
    """me 想去办 poster 挂的，可那张没有酬劳、他也没有白帮的道理：返回告诉他的话；没问题是 ""。"""
    import job_board

    reqs = [r for r in job_board.open_requests(world, exclude=me) if r["poster"] == poster and not r["taker"]
            and (not kind or r["kind"] == kind)]
    if not reqs or any(int(r.get("reward") or 0) > 0 or board(world, me, r, at=at) for r in reqs):
        return ""
    return f"{poster} offers no pay for {reqs[0]['kind']}, and you have no reason to do it for nothing."


def made_up(world: Any, helper: str, client: str, *, at: float) -> None:
    """白帮完了：他欠她的那笔（took_needed）就算补上了。"""
    import dossier

    for a, b, role in ((client, helper, "to_me"), (helper, client, "by_me")):
        dossier.settle(world, a, b, "took_needed", role, 1e9, since=at, at=at)
