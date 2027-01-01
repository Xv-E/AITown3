"""最近做了什么：把行为日志（AgentState.history，一步一条，开始、结束各记一次）归成一件一件的事。
被问「你最近做了什么」时，工具 recent_history 和回话提示词都用它；照日志直接列，十来条全是走路。

  Day 1 11:22–12:51: went to MasterBedroom; take out (VaultKey, NightstandDrawer); … went to Vault; read (FoundersLetter)
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

WHY_CHARS = 120
STEPS = 8  # 一件事最多写几步（留最后的：结果在后面）
_AGO = re.compile(r",? (?:in )?\d+(?:\.\d+)? (?:min|h|hours?|days?)(?: ago)?\b")


def _spec(action: str) -> Dict[str, Any]:
    try:
        from content import get_content

        content = get_content()
        return {"cap": content.capability_of(action) or "", "params": (content.actions.get(action) or {}).get("params") or []}
    except Exception:  # noqa: BLE001
        return {"cap": "", "params": []}


def _step(entry: Dict[str, Any], me: str, places: set) -> str:
    """做完（或没做成）的一步。走路只说到了哪；别的写动作名和用到的东西，地点不写。"""
    action = str(entry.get("action") or "")
    args = [str(a) for a in entry.get("args") or []]
    if not action:
        text = str(entry.get("text") or "")
        return text[:1].lower() + text[1:]
    spec = _spec(action)
    if entry["kind"] == "done":
        if spec["cap"] == "travel" or action == "move":
            return f"went to {args[-1]}" if args else ""
        if spec["cap"] == "converse" or action == "talk":
            return "talked with " + (next((a for a in args[:2] if a != me), "") or "someone")
        if spec["cap"] == "idle" or action in ("wait", "stay"):
            return "waited"
    kinds = [str(p.get("type") or "") for p in spec["params"]]
    things = [a for i, a in enumerate(args) if a != me and a not in places and not (i < len(kinds) and kinds[i] == "Location")]
    what = action.replace("_", " ") + (f" ({', '.join(things)})" if things else "")
    if entry["kind"] == "failed":
        return f"tried to {what}, but couldn't: {str(entry.get('message') or '')[:80]}"
    result = str(entry.get("message") or "")
    return what if result in ("", "ok") else f"{what}: {result[:80]}"  # 「卖了 3 碗」


def _why(text: Any) -> str:
    out = str(text or "").split(" (our deal", 1)[0]
    return _AGO.sub("", out).removeprefix("Based on profile: ").strip()[:WHY_CHARS]


def _add(steps: List[str], step: str) -> None:
    if not step or (steps and steps[-1] == step):
        return
    last = steps[-1] if steps else ""
    if last.startswith("went to ") and step.startswith("went to "):
        steps[-1] = step  # 一路走过去：只留到了哪
    elif last.startswith("talked with ") and step.startswith(f"{last} about"):
        steps[-1] = step  # 同一次说话记了两条
    else:
        steps.append(step)


def episodes(history: List[Dict[str, Any]], me: str) -> List[Dict[str, Any]]:
    """[{start, end, steps, why, done}]，从旧到新。同一个目标、同一个理由连着做的算一件；
    别人找上门说话之类不是为了手上这件事的，单独算一件，不把手上的断成两截。"""
    out: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {}
    history = list(history or [])
    places = {str(a) for e in history if e.get("action") == "move" for a in (e.get("args") or [])[1:]}  # 走过的地名
    for e in history:
        kind, t = e.get("kind"), float(e.get("t") or 0.0)
        if kind == "todo" and str(e.get("text") or "").startswith("Done: "):
            if current:
                current["done"].append(str(e["text"])[6:])
            continue
        if kind == "news" or (kind == "tool" and e.get("acted")):
            out.append({"start": t, "end": t, "steps": [str(e.get("text") or "")], "why": "", "done": []})
            continue
        if kind not in ("start", "done", "failed"):
            continue
        goal = e.get("for_goal")
        if not goal:
            if kind != "start":
                out.append({"start": t, "end": t, "steps": [_step(e, me, places)], "why": _why(e.get("why")), "done": []})
            continue
        key = (str(sorted(goal.items())), _why(e.get("why")))
        if current.get("key") != key:
            current = {"key": key, "start": t, "end": t, "steps": [], "why": key[1], "done": []}
            out.append(current)
        current["end"] = t
        if kind != "start":
            _add(current["steps"], _step(e, me, places))
    return [x for x in out if x["steps"]]


def line(episode: Dict[str, Any]) -> str:
    from routine import stamp

    start, end = stamp(episode["start"]), stamp(episode["end"])
    if end != start:
        start += "–" + (end.rsplit(" ", 1)[1] if end.rsplit(" ", 1)[0] == start.rsplit(" ", 1)[0] else end)
    steps = episode["steps"]
    if len(steps) == 1 and steps[0].startswith("went to ") and not episode["done"]:
        steps = [f"{steps[0]}, did nothing else there"]  # 光说去了，模型会替她编在那儿干了什么
    text = ("… " if len(steps) > STEPS else "") + "; ".join(steps[-STEPS:])
    tail = f" — finished: {'; '.join(episode['done'])}" if episode["done"] else ""
    return f"{start}: {text}{tail}" + (f" (why: {episode['why']})" if episode["why"] else "")


def lines(history: List[Dict[str, Any]], me: str, *, limit: int = 8, chars: int = 0) -> List[str]:
    """最近的几件，新的在前；chars：总共最多多少字，放不下的旧事不列。"""
    out: List[str] = []
    for ep in reversed(episodes(history, me)):
        text = line(ep)
        if len(out) >= limit or (chars and out and sum(map(len, out)) + len(text) > chars):
            break
        out.append(text)
    return out
