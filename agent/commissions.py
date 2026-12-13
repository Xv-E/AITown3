"""
委托（给玩家看的）：某个 NPC 想托玩家办的事。玩家右键这个 NPC，菜单里能挑出那件委托来谈；
NPC 要说的话（做什么、为什么、给什么回报）提前写好，挑了就直接说出来，对话框里附一张结构化的委托卡：
接受 / 拒绝 / 继续聊。

两种来源：
  board  委托板上他挂着、还没人接的（job_board：deliver 契约，带酬劳）。接受 = 玩家接下那张（todos.add）。
  favor  对话里他开口求玩家帮忙（对话回话的 favor）：先记成待定的提议，玩家点了接受才落成任务
         （Quest kind=favor，dialogue_service.register_favor_outcome）。

  offers_for   某个玩家眼下能接的委托（可只看一个 NPC），每件一张卡（card）
  by_npc       按 NPC 分好（给客户端的 play state）
  offer_favor  对话里求玩家帮忙：记成待定的提议，返回卡
  warm         身边这些 NPC 的委托：在后台提前把要说的话写好
  pitch        要说的话（写好了就直接拿；没写好当场写；大模型不可用时用模板）
  accept / decline  玩家的回答

待定的提议、拒绝过的、写好的话都只在这次运行的内存里（重开服务器就没了：提议他下次聊天还会再提）。
"""

from __future__ import annotations

import hashlib
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

PITCH_WORKERS = 2
PITCH_TIMEOUT = 45.0  # 当场写要说的话最多等几秒
MAX_PENDING_PER_GIVER = 3

_lock = threading.Lock()
_pending: Dict[str, Dict[str, Any]] = {}       # 对话里求玩家帮的忙（还没答复）：id -> 提议
_declined: set = set()                         # (玩家, 卡 id)：拒绝过的不再出现在菜单里
_pitches: Dict[str, Dict[str, Any]] = {}       # 卡 id -> {sig, future | lines, at}
_pool: Optional[ThreadPoolExecutor] = None


def reset() -> None:
    """换了世界 / 读档：内存里的提议和写好的话都作废。"""
    with _lock:
        _pending.clear()
        _declined.clear()
        for p in _pitches.values():
            fut = p.get("future")
            if fut is not None:
                fut.cancel()
        _pitches.clear()


def _short_id(*parts: Any) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:10]


def _pretty(name: str) -> str:
    try:
        from narration import pretty

        return pretty(name)
    except Exception:  # noqa: BLE001
        return str(name)


# ---------- 卡 ----------

def _board_card(r: Dict[str, Any]) -> Dict[str, Any]:
    reward = int(r.get("reward") or 0)
    what = str(r.get("kind") or "")
    return {
        "id": f"board:{r['id']}", "source": "board", "from": r["poster"],
        "title": f"Bring {what} to {_pretty(r['poster'])}",
        "what": f"1 {what}", "why": str(r.get("reason") or "").strip() or "(they didn't say)",
        "reward": f"{reward} cash" if reward else "no pay, just a favour",
        "status": "open",
    }


def _favor_card(p: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": p["id"], "source": "favor", "from": p["from"],
        "title": f"Bring {_pretty(p['item'])} to {_pretty(p['from'])}",
        "what": _pretty(p["item"]), "why": p.get("why") or "(they didn't say)",
        "reward": p.get("reward") or "their gratitude",
        "status": "open",
    }


def _sig(card: Dict[str, Any]) -> str:
    return "|".join(str(card.get(k) or "") for k in ("what", "why", "reward"))


def offer_favor(giver: str, helper: str, favor: Dict[str, Any], *, location: str = "",
                at: float = 0.0) -> Optional[Dict[str, Any]]:
    """对话里 giver 开口求 helper（玩家）帮忙：记成待定的提议，返回它的卡。同一件已经在等答复就返回那张。"""
    item = str((favor or {}).get("item") or "").strip()
    if not giver or not helper or not item or giver == helper:
        return None
    pid = "favor:" + _short_id(giver, helper, item.lower())
    with _lock:
        if pid in _pending:
            return _favor_card(_pending[pid])
        if sum(1 for p in _pending.values() if p["from"] == giver) >= MAX_PENDING_PER_GIVER:
            return None
        _declined.discard((helper, pid))  # 拒绝过又重新开口求：再问一次
        _pending[pid] = {"id": pid, "from": giver, "to": helper, "item": item,
                         "why": str(favor.get("why") or "")[:200], "reward": str(favor.get("reward") or "")[:120],
                         "location": location, "t": float(at), "favor": dict(favor)}
        return _favor_card(_pending[pid])


def offers_for(world: Any, player: str, npc: str = "") -> List[Dict[str, Any]]:
    """player 眼下能接的委托：委托板上还没人接的（不是他自己挂的），加上对话里求他、还没答复的。"""
    out: List[Dict[str, Any]] = []
    try:
        from job_board import open_requests

        for r in open_requests(world, exclude=player):
            if r.get("taker") or (r.get("status") or "open") != "open":
                continue
            if npc and r.get("poster") != npc:
                continue
            out.append(_board_card(r))
    except Exception:  # noqa: BLE001
        pass
    with _lock:
        for p in _pending.values():
            if p["to"] == player and (not npc or p["from"] == npc):
                out.append(_favor_card(p))
        declined = {cid for who, cid in _declined if who == player}
    return [c for c in out if c["id"] not in declined]


def by_npc(world: Any, player: str) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for c in offers_for(world, player):
        out.setdefault(c["from"], []).append(c)
    return out


def find(world: Any, player: str, cid: str) -> Optional[Dict[str, Any]]:
    return next((c for c in offers_for(world, player) if c["id"] == cid), None)


# ---------- 提前写好要说的话 ----------

def purpose(card: Dict[str, Any], player: str) -> str:
    """写进开口那句提示词的：专门来跟玩家说这件委托。"""
    return (f"You want {player} to help you: {card['title']} (you need {card['what']}). "
            f"Why it matters: {card['why']}. What you offer in return: {card['reward']}.")


def template_lines(card: Dict[str, Any]) -> List[Dict[str, str]]:
    """大模型不可用 / 没写出来时：照卡上写的说。"""
    why = str(card.get("why") or "").strip().rstrip(".")
    say = f"Could you get me {card['what']}?"
    if why and not why.startswith("("):
        say += f" {why[0].upper()}{why[1:]}."
    say += f" I can offer {card['reward']}." if card.get("reward") else ""
    return [{"speaker": card["from"], "text": say}]


def _generate(world: Any, card: Dict[str, Any], player: str, location: str, memory: Any) -> List[Dict[str, str]]:
    from dialogue_service import generate_talk_dialogue

    got = generate_talk_dialogue(
        world, card["from"], player, location, memory=memory, listener_speaks=False,
        apply_trust=False, tool_actions=False, purpose=purpose(card, player),
    )
    lines = [ln for ln in (got or {}).get("lines") or []
             if ln.get("speaker") == card["from"] and str(ln.get("text") or "").strip()]
    return [{"speaker": ln["speaker"], "text": ln["text"]} for ln in lines]


def _submit(world: Any, card: Dict[str, Any], player: str, location: str, memory: Any) -> Future:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=PITCH_WORKERS, thread_name_prefix="commission-pitch")
    return _pool.submit(_generate, world, card, player, location, memory)


def warm(world: Any, player: str, npcs: List[str], location: str, memory: Any = None) -> int:
    """身边这些 NPC 手上的委托：要说的话还没写的，在后台先写好（玩家右键时已经准备好）。返回这次开写的件数。"""
    if not npcs:
        return 0
    try:
        from llm_service import get_llm_status

        if not get_llm_status().get("available"):
            return 0
    except Exception:  # noqa: BLE001
        pass
    started = 0
    for c in offers_for(world, player):
        if c["from"] not in npcs:
            continue
        with _lock:
            have = _pitches.get(c["id"])
            if have is not None and have["sig"] == _sig(c):
                continue
            _pitches[c["id"]] = {"sig": _sig(c), "future": _submit(world, c, player, location, memory),
                                 "at": time.monotonic()}
        started += 1
    return started


def pitch(world: Any, player: str, card: Dict[str, Any], location: str, memory: Any = None) -> Tuple[List[Dict[str, str]], str]:
    """他要说的话：提前写好了就拿来（还在写就等一会儿），没写过当场写，都不成用模板。返回 (台词, 来源)。"""
    with _lock:
        have = _pitches.get(card["id"])
        if have is None or have["sig"] != _sig(card):
            have = None
    if have is not None:
        if have.get("lines"):
            return list(have["lines"]), "prepared"
        try:
            lines = have["future"].result(timeout=PITCH_TIMEOUT)
            if lines:
                with _lock:
                    have["lines"] = lines
                return list(lines), "prepared"
        except Exception:  # noqa: BLE001
            pass
    try:
        lines = _generate(world, card, player, location, memory)
    except Exception:  # noqa: BLE001
        lines = []
    if lines:
        with _lock:
            _pitches[card["id"]] = {"sig": _sig(card), "lines": lines, "at": time.monotonic()}
        return lines, "llm"
    return template_lines(card), "template"


# ---------- 玩家的回答 ----------

def accept(world: Any, player: str, cid: str, *, at: float = 0.0, memory: Any = None) -> Tuple[bool, str]:
    card = find(world, player, cid)
    if card is None:
        return False, "That request is no longer open."
    npc = card["from"]
    if card["source"] == "board":
        import todos

        rid = cid.split(":", 1)[1]
        req = None
        try:
            from job_board import open_requests

            req = next((r for r in open_requests(world) if r["id"] == rid), None)
        except Exception:  # noqa: BLE001
            req = None
        if req is None:
            return False, "That request is no longer open."
        got = todos.add(world, player, npc, str(req["kind"]), now=at, why=str(req.get("reason") or ""), source="board")
        if got is None:
            return False, f"You can't take on {npc}'s request for {req['kind']} right now."
        _remember(memory, npc, f"{player} took on your request: {card['title']}.", player)
        _remember(memory, player, f"You took on {npc}'s request: {card['title']} ({card['reward']}).", npc)
        return True, f"You took on {_pretty(npc)}'s request: {card['title']} ({card['reward']})."
    with _lock:
        p = _pending.pop(cid, None)
    if p is None:
        return False, "That request is no longer open."
    from dialogue_service import register_favor_outcome

    quest = register_favor_outcome(world, memory, npc, player, p["favor"], p.get("location") or "")
    if not quest:
        return False, f"{_pretty(npc)} doesn't need that any more."
    return True, f"You agreed to help {_pretty(npc)}: {card['title']}."


def decline(world: Any, player: str, cid: str, *, memory: Any = None) -> Tuple[bool, str]:
    card = find(world, player, cid)
    if card is None:
        return False, "That request is no longer open."
    with _lock:
        _pending.pop(cid, None)
        _declined.add((player, cid))
    _remember(memory, card["from"], f"{player} turned down your request: {card['title']}.", player)
    return True, f"You turned down {_pretty(card['from'])}'s request: {card['title']}."


def _remember(memory: Any, owner: str, text: str, other: str) -> None:
    if memory is None:
        return
    try:
        memory.add(owner, text, type="favor", actor=other, target=other)
    except Exception:  # noqa: BLE001
        pass
