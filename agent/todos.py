"""
待办：答应了别人的事（替他弄一样东西交给他），记在自己身上，直到办成或者明确放弃。

大模型一拍只选一个目标，选了小步骤（先去 Cottage、先拿豆子）时大目标只在它脑子里；
记忆被挤掉、想岔了就忘了。待办是代码记着的那份：

  add         决定去办（选了 Fulfil request）或对话里答应了（promise）：记一条，同一件不重复
  on_give     交东西时直接核销（relations.after_action 里调）
  review      每次做决定前过一遍：办成的、过期的拿掉，交给调用方写记忆 / 日志
  candidates  还没办的，当候选目标排进去：大模型这拍没选它，代码兜底也会接着办
  lines       决策提示词里的一段
  asked_for   Fulfil request 点名的东西对方真要过没有（委托板上挂着，或他自己说过）

存在 Person.todos（JSON 列表）。办没办成由代码判定（东西到了对方手上），不由大模型说了算。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_TODOS = 5
KEEP_HOURS = 24.0      # 一天没办成就算了（记一笔「没办成」）
PRIORITY = 0.79        # 同 promises.pl 的 promise_priority：比干活、闲逛高，比吃饭睡觉、逃命低
GOAL = "Fulfil request"
# 物品是不是这类：item_kind 或 archetype（同 job_board.IS_KIND）
IS_KIND = "(toLower(coalesce(i.item_kind, '')) = $k OR toLower(coalesce(i.archetype, '')) = $k)"


def _hours(h: float) -> float:
    from routine import DAY_LENGTH_SECONDS

    return h * DAY_LENGTH_SECONDS / 24.0


def _kind(world: Any, word: str) -> str:
    from goal_planner import resolve_item_kind

    word = str(word or "").strip().lower().removeprefix("kind:")
    return resolve_item_kind(world, word) if word else ""


def _held(world: Any, person: str, kind: str) -> int:
    rows = world.run_query(
        f"MATCH (:Person {{name: $p}})-[:HAS_ITEM]->(i:Item) WHERE {IS_KIND} RETURN count(i) AS n",
        p=person, k=kind,
    ) or []
    return int((rows[0] or {}).get("n") or 0) if rows else 0


def key(todo: Dict[str, Any]) -> str:
    return f"{todo.get('for')}|{todo.get('kind')}"


def text(todo: Dict[str, Any]) -> str:
    return f"get {todo.get('what') or todo.get('kind')} for {todo.get('for')}"


def load(world: Any, who: str) -> List[Dict[str, Any]]:
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.todos AS v", n=who) or []
    raw = rows[0].get("v") if rows else None
    try:
        items = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return [t for t in items if isinstance(t, dict) and t.get("for") and t.get("kind")]


def save(world: Any, who: str, items: List[Dict[str, Any]]) -> None:
    world.run_query("MATCH (p:Person {name: $n}) SET p.todos = $v", n=who,
                    v=json.dumps(items[-MAX_TODOS:], ensure_ascii=False))


def add(world: Any, who: str, for_whom: str, what: str, *, now: float, why: str = "",
        source: str = "asked") -> Optional[Dict[str, Any]]:
    """记一条「给 for_whom 弄 what」。已经记着就不再记；对不上世界里的东西也不记。返回新记的那条。"""
    for_whom, what = str(for_whom or "").strip(), str(what or "").strip().lower().removeprefix("kind:")
    if not for_whom or not what or for_whom == who:
        return None
    from job_board import known_kind

    kind = _kind(world, what)
    if not kind or not known_kind(world, kind):
        return None  # 世界里没有这类东西：答应不了，也就不记
    todo = {"for": for_whom, "kind": kind, "what": what, "why": str(why or "")[:200],
            "since": float(now), "source": source, "had": _held(world, for_whom, kind)}
    items = load(world, who)
    if any(key(t) == key(todo) for t in items):
        return None
    items.append(todo)
    save(world, who, items)
    return todo


def add_goal(world: Any, who: str, goal_data: Dict[str, Any], *, now: float, why: str = "",
             source: str = "asked") -> Optional[Dict[str, Any]]:
    """决定去办一个 Fulfil request：委托板上有他的委托就记那件，否则记 args 里点名的东西。"""
    if str(goal_data.get("goal") or "") != GOAL:
        return None
    target = str(goal_data.get("target_entity") or "")
    args = goal_data.get("args") or []
    what = str(args[0]) if args else ""
    if not what:
        from job_board import open_requests

        reqs = [r for r in open_requests(world, exclude=who) if r.get("poster") == target]
        reqs.sort(key=lambda r: r.get("taker") != who)
        what = str(reqs[0]["kind"]) if reqs else ""
    return add(world, who, target, what, now=now, why=why or str(goal_data.get("reason") or ""), source=source)


def on_give(world: Any, giver: str, receiver: str, item: str) -> List[Dict[str, Any]]:
    """giver 把 item 交给 receiver：giver 欠 receiver 的那类东西就算办成了（下次 review 时拿掉）。"""
    if not giver or not receiver or giver == receiver:
        return []
    items = load(world, giver)
    if not items:
        return []
    got = world.run_query(
        "MATCH (i:Item {name: $n}) RETURN toLower(coalesce(i.item_kind, '')) AS k, "
        "toLower(coalesce(i.archetype, '')) AS a",
        n=item,
    ) or []
    kinds = {v for v in ((got[0].get("k"), got[0].get("a")) if got else ()) if v}
    done = []
    for t in items:
        if t["for"] == receiver and t["kind"] in kinds and not t.get("given"):
            t["given"] = item
            done.append(t)
    if done:
        save(world, giver, items)
    return done


def review(world: Any, who: str, *, now: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """过一遍：返回 (办成的, 过期放下的)，都从待办里拿掉。
    办成 = 交过去了（on_give 记的），或者对方手上那类东西比记下时多了（别的路子送到的）。"""
    items = load(world, who)
    if not items:
        return [], []
    keep, done, gone = [], [], []
    for t in items:
        if t.get("given") or _held(world, t["for"], t["kind"]) > int(t.get("had") or 0):
            done.append(t)
        elif t.get("since") is not None and now - float(t["since"]) > _hours(KEEP_HOURS):
            gone.append(t)
        else:
            keep.append(t)
    if done or gone:
        save(world, who, keep)
    return done, gone


def goal_of(todo: Dict[str, Any]) -> Dict[str, Any]:
    return {"goal": GOAL, "target_entity": todo["for"], "args": [todo["kind"]]}


def candidates(world: Any, who: str) -> List[Dict[str, Any]]:
    """还没办的待办，当候选目标（先记的先办）。"""
    out = []
    for t in load(world, who):
        why = f"I said I'd {text(t)}" + (f" ({t['why']})" if t.get("why") else "")
        out.append(dict(goal_of(t), reason=why[:240], priority=PRIORITY, confidence=0.9, source="todo"))
    return out


def lines(world: Any, who: str) -> List[str]:
    """决策提示词：答应了还没办的事。"""
    return [f"- {text(t)[0].upper()}{text(t)[1:]}: goal Fulfil request, target {t['for']}, args [\"{t['kind']}\"]"
            for t in load(world, who)]


# ---------- 对方真要过没有 ----------

def _words(text_: str) -> set:
    return {w for w in re.split(r"[^a-z]+", str(text_ or "").lower()) if len(w) > 1}


def asked_for(world: Any, me: str, target: str, what: str, heard: Iterable[str]) -> bool:
    """me 要替 target 弄 what：target 挂着这类东西的委托，或者 target 自己说过要它（heard 是他说的原话）。
    只认对方嘴里出现过的东西（单复数都算，也认对到同一个种类上的说法）；自己顺口提的不算。"""
    from goal_planner import _FILLER_WORDS, _word_forms
    from job_board import open_requests

    word = str(what or "").strip().lower().removeprefix("kind:")
    if not target or not word:
        return False
    kind = _kind(world, word)
    if any(r.get("poster") == target and str(r.get("kind") or "").lower() in (kind, word)
           for r in open_requests(world, exclude=me)):
        return True
    said = set()
    for line in heard:
        said |= _words(line)
    said -= _FILLER_WORDS
    if not said:
        return False
    heads = [w for w in re.split(r"[^a-z]+", word) if w and w not in _FILLER_WORDS]
    forms = set()
    for w in heads[-1:] + [kind]:
        if w:
            forms |= _word_forms(w)
    if forms & said:
        return True
    # 说法不同、种类相同（他说 beans，点名的是 canned）
    return bool(kind) and any(_kind(world, w) == kind for w in sorted(said) if len(w) > 2)
