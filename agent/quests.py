"""
任务面板（客户端 Quests）：玩家和别人谈成的每一笔约定 / 委托，按步骤列出来，每一步标上办到哪了。

数据全来自委托（:Contract），这里只是读出来、换成客户端好显示的样子，不另外存：
  - 约定（deal，deals.py）：一笔里的目标条款按 step 排；同一步的几条并列。
      done 办成了 / moot 不用办了 / current 轮到了、在办 / waiting 还没轮到（前面的步骤没办完）
    钱和使用权放在 terms 里（"pays 3 cash"）。
  - 不在约定里的单件委托（task / deliver）：一步就是一件。
方向：mine = True 是玩家要去办的（玩家欠别人的），False 是别人替玩家办的。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import contracts
import deals

SHOW_CLOSED = 5  # 了结了的列最近几笔

STATUS_WORDS = {
    "open": "in progress", "done": "done", "broken": "broken", "dropped": "dropped",
    "cancelled": "called off", "withdrawn": "withdrawn",
}


def _step_state(deal: Dict[str, Any], t: Dict[str, Any]) -> str:
    s = t.get("state") or deals.OPEN
    if s == deals.DONE:
        return "done"
    if s == deals.MOOT:
        return "moot"
    if deal.get("status") != deals.OPEN:
        return "moot"
    return "current" if deals._ready(deal, t) else "waiting"


def deal_view(deal: Dict[str, Any], player: str) -> Dict[str, Any]:
    """一笔约定 → {id, with, status, title, terms, steps:[{n, text, by, for, state, mine, waiting}]}。"""
    parties = [p for p in deal.get("parties") or [] if p != player]
    steps = []
    for t in sorted(deals._goals(deal), key=lambda x: int(x.get("step") or 1)):
        state = _step_state(deal, t)
        steps.append({
            "n": int(t.get("step") or 1),
            "text": deals.describe(t),
            "by": str(t.get("by") or ""),
            "for": str(t.get("for") or ""),
            "state": state,
            "mine": t.get("by") == player,
            # 还没轮到：先要办完的那几步（"; " 隔开，每一步是一句 describe，客户端逐句翻译）
            "waiting": deals.waiting_text(deal, t).removeprefix("first ") if state == "waiting" else "",
        })
    # 步骤号挤成 1、2、3（有价钱时目标从 2 开始）
    order = {n: i + 1 for i, n in enumerate(sorted({s["n"] for s in steps}))}
    for s in steps:
        s["n"] = order[s["n"]]
    terms = [deals.describe(t) for t in deal.get("terms") or [] if t.get("kind") in ("pay", "right")]
    current = next((s for s in steps if s["state"] == "current"), None)
    status = str(deal.get("status") or deals.OPEN)
    return {
        "id": str(deal.get("id") or ""),
        "with": ", ".join(parties),
        "status": status,
        "status_text": STATUS_WORDS.get(status, status),
        "title": (current or (steps[0] if steps else {"text": deals.summary(deal)}))["text"],
        "terms": terms,
        "steps": steps,
        "mine": any(s["mine"] for s in steps if s["state"] in ("current", "waiting")),
        "why": str(deal.get("why") or ""),
        "since": float(deal.get("since") or 0),
    }


def _contract_view(c: Dict[str, Any], *, by: str, for_whom: str, player: str) -> Dict[str, Any]:
    status = str(c.get("status") or contracts.OPEN)
    state = {"open": "current", "done": "done"}.get(status, "moot")
    from todos import text as todo_text
    line = todo_text(c)
    return {
        "id": str(c.get("id") or c.get("key") or ""),
        "with": for_whom if by == player else by,
        "status": status,
        "status_text": STATUS_WORDS.get(status, status),
        "title": line,
        "terms": [f"pays {c['pay']} cash"] if c.get("pay") else [],
        "steps": [{"n": 1, "text": line, "by": by, "for": for_whom, "state": state,
                   "mine": by == player, "waiting": ""}],
        "mine": by == player,
        "why": str(c.get("why") or ""),
        "since": float(c.get("since") or 0),
    }


def _deals_of(world: Any, player: str) -> List[Dict[str, Any]]:
    rows = world.run_query(
        "MATCH (c:Contract {kind: $k}) WHERE c.from = $p OR c.to = $p RETURN c.data AS d, c.status AS s ORDER BY c.since",
        k=deals.KIND, p=player) or []
    out = []
    for r in rows:
        try:
            d = json.loads(r.get("d") or "")
        except (TypeError, ValueError):
            continue
        if isinstance(d, dict) and player in (d.get("parties") or []):
            if r.get("s"):
                d["status"] = r["s"]
            out.append(d)
    return out


def for_player(world: Any, player: str) -> List[Dict[str, Any]]:
    """玩家的任务：还开着的全列（玩家要办的在前），了结了的列最近几笔。"""
    if not player:
        return []
    views = [deal_view(d, player) for d in _deals_of(world, player)]
    # 不在约定里的单件委托：别人欠玩家的，玩家欠别人的
    for c in contracts.owed_to(world, player):
        if not c.get("deal"):
            views.append(_contract_view(c, by=str(c.get("owed_by") or ""), for_whom=player, player=player))
    for c in contracts.open_for(world, player):
        if not c.get("deal") and not contracts.is_self(c) and c.get("for"):
            views.append(_contract_view(c, by=player, for_whom=str(c.get("for")), player=player))
    still = [v for v in views if v["status"] == "open"]
    still.sort(key=lambda v: (not v["mine"], -v["since"]))
    closed = sorted((v for v in views if v["status"] != "open"), key=lambda v: -v["since"])[:SHOW_CLOSED]
    return still + closed
