"""什么情况下不要钱。这里只收集事实，放不放行由规则定（content/base/rules/trade.pl 的 free_help/4）。

  duty    分内的事（own_duty：仆人对主人、同一处干活的）
  gain    对他也有好处：他清单上的事正缺这一条，或者她要这个就是为了办答应他的事
  bond    看关系减免（trade.pl 的 discount/3：一家人、她帮过他的忙、拿过她要用的东西），减到一分不剩
没减完的收剩下的钱。
当面托人（talk_tags.decide）、规划时估价（contract_types.quote）、委托板（board）共用。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

WHY = {"duty": "it is your job to help them", "gain": "it helps you too",
       "bond": "after all there is between you, you would not take their money"}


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


def why(world: Any, helper: str, client: str, goal: List[Dict[str, Any]], *, sale: bool = False, sake: str = "",
        guess: bool = False, at: Optional[float] = None) -> str:
    """helper 不收 client 钱的理由（duty / gain）；要收钱的是 ""。sale：本来就在卖的货。
    guess：是 client 自己在估（规划）：他清单上有什么她不知道。"""
    from prolog_engine import atom
    from rulebook import ask

    known = ["sale"] * sale
    if not sale and ((sake and sake == helper) if guess else gains(world, helper, goal, sake)):
        known.append("gain")
    got = ask(world, "W", f"once(free_help({atom(helper)}, {atom(client)}, [{', '.join(known)}], W))", at=at)
    return str(got[0]) if got else ""


def off_price(world: Any, helper: str, client: str, price: int, *, at: Optional[float] = None) -> int:
    """看关系减免之后 helper 收 client 多少（trade.pl 的 off_price/4）。"""
    from prolog_engine import atom
    from rulebook import ask

    got = ask(world, "P", f"once(off_price({atom(helper)}, {atom(client)}, {int(price)}, P))", at=at)
    return int(got[0]) if got else int(price)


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

    goal = thing_goal(req["poster"], req["kind"])
    sale = is_sale(world, me, goal, at=at)
    got = why(world, me, req["poster"], goal, sale=sale, sake=str(req.get("sake") or ""), at=at)
    if got or sale:
        return got
    return "" if off_price(world, me, req["poster"], job_board.fair_reward(world, req["kind"]), at=at) > 0 else "bond"


def unpaid_for_nothing(world: Any, me: str, poster: str, kind: str = "", *, at: Optional[float] = None) -> str:
    """me 想去办 poster 挂的，可那张没有酬劳、他也没有白帮的道理：返回告诉他的话；没问题是 ""。"""
    import job_board

    reqs = [r for r in job_board.open_requests(world, exclude=me) if r["poster"] == poster and not r["taker"]
            and (not kind or r["kind"] == kind)]
    if not reqs or any(int(r.get("reward") or 0) > 0 or board(world, me, r, at=at) for r in reqs):
        return ""
    return f"{poster} offers no pay for {reqs[0]['kind']}, and you have no reason to do it for nothing."
