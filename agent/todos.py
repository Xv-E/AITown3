"""
待办：NPC 手上该办的事，记在自己身上，直到办成或者明确放弃。两种：
  答应别人的（promise）：替他弄一样东西交给他（for / kind）
  分内的杂务（chore）：职业在乎的事没做到（储物处没饭、地要照料），由内容规则 chore/2 列出来
每条有重要程度 importance（1–5）：答应别人的默认 4、杂务按规则给的（默认 3）；大模型决策时可以改（todo_importance）。
空闲时（刚做完一件、没别的事）按重要程度挑下一件，不用再问大模型。

大模型一拍只选一个目标，选了小步骤（先去 Cottage、先拿豆子）时大目标只在它脑子里；
记忆被挤掉、想岔了就忘了。待办是代码记着的那份：

  add         决定去办（选了 Fulfil request）或对话里答应了（promise）：记一条，同一件不重复
  on_give     交东西时直接核销（relations.after_action 里调）
  review      每次做决定前过一遍：办成的、过期的拿掉，交给调用方写记忆 / 日志
  candidates  还没办的，当候选目标排进去：大模型这拍没选它，代码兜底也会接着办
  lines       决策提示词里的一段
  asked_for   Fulfil request 点名的东西对方真要过没有（委托板上挂着，或他自己说过）
  sync_chores 按规则这一刻列出的杂务更新：新的记上，不再列出的算办成
  set_importance  大模型给第几条标的重要程度
  pick        决策里的 "Do to-do"（args = 清单上的序号）换成那条的目标

存在 Person.todos（JSON 列表）。办没办成由代码判定（东西到了对方手上），不由大模型说了算。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_TODOS = 8
KEEP_HOURS = 24.0      # 答应的事一天没办成就算了（记一笔「没办成」）；杂务不过期，做到了才拿掉
GOAL = "Fulfil request"
DO_TODO = "Do to-do"
PROMISE_IMPORTANCE = 4
CHORE_IMPORTANCE = 3


def priority(importance: Any) -> float:
    """重要程度 1–5 → 候选优先级 0.69–0.81：都比吃饭睡觉、逃命（≥ 0.85）低，5 比答应过的事的老优先级（0.79）还高。"""
    return round(0.66 + 0.03 * _level(importance, CHORE_IMPORTANCE), 3)


def _level(v: Any, default: int) -> int:
    try:
        return max(1, min(5, int(round(float(v)))))
    except (TypeError, ValueError):
        return default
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


def is_chore(todo: Dict[str, Any]) -> bool:
    return todo.get("type") == "chore"


def key(todo: Dict[str, Any]) -> str:
    return f"chore|{todo.get('key')}" if is_chore(todo) else f"{todo.get('for')}|{todo.get('kind')}"


def text(todo: Dict[str, Any]) -> str:
    if is_chore(todo):
        return str(todo.get("text") or todo.get("key"))
    return f"get {todo.get('what') or todo.get('kind')} for {todo.get('for')}"


def importance(todo: Dict[str, Any]) -> int:
    return _level(todo.get("importance"), CHORE_IMPORTANCE if is_chore(todo) else PROMISE_IMPORTANCE)


def load(world: Any, who: str) -> List[Dict[str, Any]]:
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.todos AS v", n=who) or []
    raw = rows[0].get("v") if rows else None
    try:
        items = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return [t for t in items if isinstance(t, dict) and (
        (t.get("for") and t.get("kind")) or (is_chore(t) and t.get("key") and isinstance(t.get("goal"), dict)))]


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
            "since": float(now), "source": source, "had": _held(world, for_whom, kind),
            "importance": PROMISE_IMPORTANCE}
    items = load(world, who)
    if any(key(t) == key(todo) for t in items):
        return None
    items.append(todo)
    save(world, who, items)
    return todo


def add_goal(world: Any, who: str, goal_data: Dict[str, Any], *, now: float, why: str = "",
             source: str = "asked") -> Optional[Dict[str, Any]]:
    """决定去办一个 Fulfil request：args 里点名的每样东西各记一条（"beans", "water" 是两件事，一件都不落下）；
    没点名就记委托板上他的委托。返回第一条。"""
    if str(goal_data.get("goal") or "") != GOAL:
        return None
    target = str(goal_data.get("target_entity") or "")
    args = [str(a) for a in goal_data.get("args") or [] if str(a).strip()]
    why = why or str(goal_data.get("reason") or "")
    if len(args) > 1:
        added = [add(world, who, target, a, now=now, why=why, source=source) for a in args]
        return next((t for t in added if t), None)
    what = args[0] if args else ""
    if not what:
        from job_board import open_requests

        reqs = [r for r in open_requests(world, exclude=who) if r.get("poster") == target]
        reqs.sort(key=lambda r: r.get("taker") != who)
        what = str(reqs[0]["kind"]) if reqs else ""
    return add(world, who, target, what, now=now, why=why, source=source)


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
        if is_chore(t):
            keep.append(t)  # 杂务由 sync_chores 管
        elif t.get("given") or _held(world, t["for"], t["kind"]) > int(t.get("had") or 0):
            done.append(t)
        elif t.get("since") is not None and now - float(t["since"]) > _hours(KEEP_HOURS):
            gone.append(t)
        else:
            keep.append(t)
    if done or gone:
        save(world, who, keep)
    return done, gone


def sync_chores(world: Any, who: str, chores: List[Dict[str, Any]], *, now: float) -> List[Dict[str, Any]]:
    """规则这一刻列出的杂务（[{key, text, goal, now, importance}]）：新的记上，已有的更新（能不能现在做、目标），
    不再列出的拿掉（做到了）。返回做到了的那些。重要程度大模型改过的不覆盖。"""
    items = load(world, who)
    fresh = {str(c.get("key")): c for c in chores if isinstance(c, dict) and c.get("key") and isinstance(c.get("goal"), dict)}
    keep, done, changed = [], [], False
    for t in items:
        if not is_chore(t):
            keep.append(t)
            continue
        c = fresh.pop(str(t["key"]), None)
        if c is None:
            done.append(t)
            changed = True
            continue
        upd = {"goal": dict(c["goal"]), "text": str(c.get("text") or t.get("text") or ""), "now": bool(c.get("now", True))}
        if any(t.get(k) != v for k, v in upd.items()):
            t.update(upd)
            changed = True
        keep.append(t)
    for k, c in fresh.items():
        keep.append({"type": "chore", "key": k, "text": str(c.get("text") or k), "goal": dict(c["goal"]),
                     "now": bool(c.get("now", True)), "since": float(now),
                     "importance": _level(c.get("importance"), CHORE_IMPORTANCE), "source": "chore"})
        changed = True
    if changed:
        save(world, who, keep)
    return done


def set_importance(world: Any, who: str, marks: Dict[Any, Any]) -> List[Tuple[Dict[str, Any], int]]:
    """大模型给的 {"清单上的序号": 1–5}：改那几条的重要程度。返回改了的 (待办, 新程度)。"""
    items = load(world, who)
    changed = []
    for raw_n, raw_level in (marks or {}).items():
        try:
            n = int(str(raw_n).strip().lstrip("#"))
        except ValueError:
            continue
        if not 1 <= n <= len(items):
            continue
        t, level = items[n - 1], _level(raw_level, 0)
        if level and importance(t) != level:
            t["importance"] = level
            changed.append((t, level))
    if changed:
        save(world, who, items)
    return changed


def goal_of(todo: Dict[str, Any]) -> Dict[str, Any]:
    if is_chore(todo):
        return dict(todo["goal"])
    return {"goal": GOAL, "target_entity": todo["for"], "args": [todo["kind"]]}


def doable_now(todo: Dict[str, Any]) -> bool:
    return not is_chore(todo) or bool(todo.get("now", True))


def candidates(world: Any, who: str) -> List[Dict[str, Any]]:
    """现在能办的待办当候选目标：重要的先办，一样重要的先记的先办。"""
    items = [t for t in load(world, who) if doable_now(t)]
    items.sort(key=lambda t: -importance(t))  # 稳定排序：同级保持记下的先后
    out = []
    for t in items:
        if is_chore(t):
            why = f"To do: {text(t)}"
        else:
            why = f"I said I'd {text(t)}" + (f" ({t['why']})" if t.get("why") else "")
        out.append(dict(goal_of(t), reason=why[:240], priority=priority(importance(t)), confidence=0.9,
                        source="todo", todo_key=key(t)))
    return out


def pick(world: Any, who: str, args: List[Any]) -> Optional[Dict[str, Any]]:
    """决策里的 "Do to-do"、args=[序号]：换成清单上那一条的目标（对不上返回 None）。"""
    items = load(world, who)
    try:
        n = int(str((args or [""])[0]).strip().lstrip("#"))
    except ValueError:
        return None
    if not 1 <= n <= len(items):
        return None
    t = items[n - 1]
    return dict(goal_of(t), todo_key=key(t), reason=f"To do: {text(t)}")


def lines(world: Any, who: str) -> List[str]:
    """决策提示词：清单上的事，带序号和重要程度。"""
    out = []
    for n, t in enumerate(load(world, who), 1):
        label = text(t)
        head = f"{n}. [importance {importance(t)}/5] {label[0].upper()}{label[1:]}"
        if is_chore(t):
            tail = " (your work)" + ("" if doable_now(t) else " — not now: outside your working hours")
        else:
            tail = f" (you promised {t['for']})"
        out.append(head + tail)
    return out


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
