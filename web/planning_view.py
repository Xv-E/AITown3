"""
人物面板「规划」页的数据：清单上的事谁等着谁，排成一棵树（按显示顺序的一串行，depth = 第几层；客户端画成节点连线图）。只读。

依赖本来就记在待办的 blocked_by（agent/deps.py）和约定的步骤（agent/deals.py）里，这里只是顺着走一遍：
  待办 ─ 缺的线索 / 先走的一段路（和到了以后大致做什么）/ 自己先补的一步 / 在等的约定
           └ 约定 ─ 每一步谁办、办到哪了 ─ 办的人自己又在等什么 ……（跟到别人的清单里）

每行 {depth, kind, text, state, notes, who}（who = 别人的那一份是谁的，自己的留空）：
  kind   todo 待办 / leg 先去一处 / step 自己先补的一步 / then 之后大致做什么 / clue 缺的线索 /
         promise 别人答应弄来的 / deal 约定 / term 约定里的一步
  state  current 正在办 / open 能办 / waiting 在等 / stuck 卡住 / aside 先放下 / done / moot 不用办了
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set

MAX_DEPTH = 8
MAX_ROWS = 120
MAX_OPTIONS = 8


def _cap(text: Any) -> str:
    """首字母大写；"kind:stew_pot" 说成 "some stew pot"。"""
    text = re.sub(r"kind:(\w+)", lambda m: "some " + m[1].replace("_", " "), str(text or "").strip())
    return text[:1].upper() + text[1:]


def _label(t: Dict[str, Any]) -> str:
    import todos

    g = t.get("goal") or {}
    if g.get("goal") == "Go to location" and g.get("target_entity") and not t.get("for"):
        return f"go to {g['target_entity']}"  # 自己要走的一段：清单上记的是决策用的词（"Go Square"）
    return todos.text(t)


class _Tree:
    def __init__(self, world: Any, name: str, current: str):
        self.world, self.name, self.current = world, name, current
        self.rows: List[Dict[str, Any]] = []
        self.shown: Set[str] = set()  # 画过的待办（谁|key）：不画两遍，绕回来也停得住
        self._lists: Dict[str, List[Dict[str, Any]]] = {}
        self._deals: Dict[str, Optional[Dict[str, Any]]] = {}

    # ---------- 读（一次请求里每样只查一遍） ----------

    def todos_of(self, who: str) -> List[Dict[str, Any]]:
        import todos

        if who not in self._lists:
            self._lists[who] = todos.load(self.world, who)
        return self._lists[who]

    def find(self, who: str, key: str) -> Optional[Dict[str, Any]]:
        import todos

        return next((t for t in self.todos_of(who) if todos.key(t) == key), None)

    def deal(self, deal_id: str) -> Optional[Dict[str, Any]]:
        import deals

        if deal_id not in self._deals:
            self._deals[deal_id] = deals.load(self.world, deal_id)
        return self._deals[deal_id]

    # ---------- 画 ----------

    def add(self, depth: int, kind: str, text: Any, state: str, notes: Optional[List[str]] = None,
            who: str = "") -> bool:
        if len(self.rows) >= MAX_ROWS:
            return False
        self.rows.append({"depth": depth, "kind": kind, "text": _cap(text), "state": state,
                          "notes": [n for n in notes or [] if n],
                          "who": "" if who == self.name else who})
        return True

    def state_of(self, who: str, t: Dict[str, Any]) -> str:
        import deps
        import todos

        if t.get("aside"):
            return "aside"
        if deps.blocked(t) or t.get("waiting"):
            return "waiting"
        if deps.clue(t):
            return "stuck"
        if who == self.name and todos.key(t) == self.current:
            return "current"
        return "open"

    def todo(self, who: str, t: Dict[str, Any], depth: int, kind: str = "todo") -> None:
        import deps
        import todos

        k = f"{who}|{todos.key(t)}"
        if k in self.shown or depth > MAX_DEPTH:
            return
        self.shown.add(k)
        why = str(t.get("why") or "") if not t.get("deal") else ""  # 约定的 why 就是整笔约定，下面已经画了
        notes = [f"why: {why}" if why and kind == "todo" else ""]
        if t.get("aside"):
            notes.append(f"set aside: {t['aside'].get('why')}" if t["aside"].get("why") else "")
        if depth == 0:
            notes.append(self.needed_by(t))
        tried = [str(x.get("place")) for x in t.get("tried") or [] if x.get("place")]
        notes.append(f"already went to: {', '.join(tried)}" if tried else "")
        fails = int(t.get("bridge_fails") or 0)
        notes.append(f"ways that fell through: {fails}" if fails else "")
        if self.add(depth, kind, _label(t), self.state_of(who, t), notes, who):
            self.under(who, t, depth + 1)

    def needed_by(self, t: Dict[str, Any]) -> str:
        """这件事是约定里的一步，而那笔约定是对方为了办另一件事才托出来的：说出是为了什么。"""
        import todos

        up = ((self.deal(str(t["deal"])) or {}).get("parent") or {}) if t.get("deal") else {}
        if not up.get("who"):
            return ""
        goal = self.find(str(up["who"]), str(up.get("todo") or ""))
        return f"{up['who']} needs it to: {_label(goal)}" if goal else ""

    def under(self, who: str, t: Dict[str, Any], depth: int) -> None:
        """t 在等的那些。"""
        import deps
        import intents

        for r in t.get("blocked_by") or []:
            if r.get("kind") == deps.CLUE:
                self.add(depth, "clue", intents.short(r, intents.MISSING_CHARS), "stuck")
                if not deps.blocked(t):  # 在等约定的，下面会画那笔约定
                    for w in intents.waiting_on(self.world, who, intents._view(t)):
                        self.add(depth, "promise", f"{w['by']} promised to bring {w['kind']}" if w["by"]
                                 else f"asked for {w['kind']} on the board, nobody has taken it yet", "waiting", who=w["by"])
            elif r.get("deal"):
                self.agreement(str(r["deal"]), depth)
            elif r.get("todo"):
                leg = r.get("kind") == deps.LEG
                child = self.find(who, str(r["todo"]))
                if child is not None:
                    self.todo(who, child, depth, "leg" if leg else "step")
                elif leg:
                    self.add(depth, "leg", f"go to {r.get('place')}", "open")
        on_the_way = any(r.get("kind") == deps.LEG for r in t.get("blocked_by") or [])
        for later in (t.get("outline") or []) if on_the_way else []:  # 走到了就作废，要重新展开
            self.add(depth, "then", str(later).replace("_", " "), "waiting")
        if t.get("waiting") and t.get("deal"):  # 约定里后面的一步：等前面的几步
            self.before(t, depth)

    def agreement(self, deal_id: str, depth: int) -> None:
        import deals

        d = self.deal(deal_id)
        if d is None or depth > MAX_DEPTH:
            return
        side = [deals.describe(x) for x in d.get("terms") or [] if x.get("kind") in ("pay", "right")]
        if self.add(depth, "deal", " & ".join(str(p) for p in d.get("parties") or []), "waiting", side):
            for x in sorted(deals._goals(d), key=lambda x: int(x.get("step") or 1)):
                self.term(d, x, depth + 1)

    def before(self, t: Dict[str, Any], depth: int) -> None:
        import deals

        d = self.deal(str(t["deal"]))
        me = next((x for x in deals._goals(d or {}) if x.get("n") == t.get("term")), None)
        if me is None:
            self.add(depth, "term", str(t["waiting"]).removeprefix("first "), "open")
            return
        for x in sorted(deals._goals(d), key=lambda x: int(x.get("step") or 1)):
            if int(x.get("step") or 1) < int(me.get("step") or 1):
                self.term(d, x, depth)

    def term(self, d: Dict[str, Any], x: Dict[str, Any], depth: int) -> None:
        """约定里的一步；没办完的接着看办的人自己在等什么。"""
        import deals
        import todos
        from quests import _step_state

        state = _step_state(d, x)
        by = str(x.get("by") or "")
        t = self.find(by, str(x["todo"])) if x.get("todo") and state in ("current", "waiting") else None
        if state == "current":  # 轮到了：在不在办、是不是又在等别的，看他那条待办
            state = self.state_of(by, t) if t is not None else "open"
        k = f"{by}|{todos.key(t)}" if t is not None else ""
        if self.add(depth, "term", deals.describe(x), state, who=by) and t is not None and k not in self.shown \
                and depth < MAX_DEPTH:
            self.shown.add(k)
            if not t.get("waiting"):  # 等同一笔里前面几步的：那几步就在旁边
                self.under(by, t, depth + 1)


def _tree(world: Any, name: str, current: str) -> List[Dict[str, Any]]:
    import todos

    tree = _Tree(world, name, current)
    items = tree.todos_of(name)
    below = {str(r["todo"]) for t in items for r in t.get("blocked_by") or [] if r.get("todo")}
    listed = todos.listed(items)
    # 先画最上面的；剩下没画到的（互相等成一圈的）也不漏
    for t in [t for t in listed if todos.key(t) not in below] + listed:
        tree.todo(name, t, 0)
    return tree.rows


def _busy(state: Any) -> bool:
    """手上的计划还没走完（走完 / 失败以后 last_goal 还留着，不算正在办）。"""
    return state is not None and state.plan_index < len(state.current_plan or [])


def _decision(world: Any, state: Any) -> Dict[str, Any]:
    """上一次决策：被什么叫醒、有哪些选择（picked = 选中的那个）、最近没办成的。"""
    from game_loop import _goal_key
    from narration import goal_phrase

    now = _goal_key(state.last_goal) if state.last_goal else ""
    options = []
    for c in list(state.candidate_goals or [])[:MAX_OPTIONS]:
        c = dict(c or {})
        c.setdefault("goal", c.get("final_goal"))
        options.append({
            "text": _cap(goal_phrase(c, world)),
            "reason": str(c.get("reason") or c.get("reasoning") or ""),
            "source": str(c.get("source") or ""),
            "picked": bool(now) and _goal_key(c) == now,
        })
    return {
        "mode": str(state.decision_mode or ""),
        "triggers": [str(t.get("text") or "") for t in state.last_triggers or [] if t.get("text")],
        "options": options,
        "error": str(state.plan_error or ""),
        "later": [str(x).replace("_", " ") for x in state.plan_outline or [] if _busy(state)],
    }


def planning_view(world: Any, name: str, loop: Any = None) -> Dict[str, Any]:
    state = loop.get_agent_state(name) if loop is not None else None
    out: Dict[str, Any] = {"rows": [], "decision": {}, "error": ""}
    try:
        current = str((state.last_goal or {}).get("todo_key") or "") if _busy(state) else ""
        out["rows"] = _tree(world, name, current)
        if state is not None:
            out["decision"] = _decision(world, state)
            if any(r["kind"] == "then" for r in out["rows"]) and current:
                out["decision"]["later"] = []  # 树里那件事下面已经列着了
    except Exception as e:  # noqa: BLE001  （读不出来也不挡住其余几页）
        out["error"] = str(e)
    return out
