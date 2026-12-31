"""
待办：NPC 手上该办的事，记在自己身上，直到办成或者明确放弃。五种：
  答应别人的（deliver）：替他弄一样东西交给他（for / kind）——对话里答应的，或接下的委托板上的委托（带酬劳 pay）
  答应别人的事（task）：替他做一件事，任何决策能选的目标（去哪、读什么、照料地、用什么……）（for / goal）
  分内的杂务（chore）：职业在乎的事没做到（储物处没饭、地要照料），由内容规则 chore/2 列出来
  日程上的班（shift）：几点到几点该在哪儿（Person.routine 的一段），可以写是对谁的约定（for）；
    去不去、晚不晚由她定（也能 Drop 说不去），代码只记几点到的、没去的
  自己的念头（own：没有对方的 task，intents.py）：想做、现在一下子做不完的事——缺线索、在等人、要去远处；
    等到了再展开成计划接着做（deps.py 的 blocked_by）
不会过期。现在不想管的可以先放下（"Set aside to-do"，aside）：不占心思、不会自己接着做，想起来了再拿起来（"Do to-do"）；
已经托给别人的约定照常进行。
清单不排轻重：先办哪件、要不要先顾自己，由大模型决策时看着清单自己定（"Do to-do" + 序号）。
放不放弃也由它定（"Drop to-do" + 序号，说为什么）：代码不设期限，清单上写着每件答应了多久。

大模型一拍只选一个目标，选了小步骤（先去 Cottage、先拿豆子）时大目标只在它脑子里；
记忆被挤掉、想岔了就忘了。待办是代码记着的那份：

  add         决定去办（选了 Fulfil request）或对话里答应了（promise）：记一条，同一件不重复；
              委托板上他正好挂着这类委托（还没人接），就是接下那张（带酬劳）
  on_give     交东西时直接核销（job_board.on_give 里调；交给挂委托的人也算接下了那张）
  task_goal   对话里答应的「do what」换成决策目标（查得到这个动作、地方、东西才算；tell 某人 = Talk + 话题）
  add_task    对话里答应了做一件事（will_do）：记一条 task
  on_action   做成一个动作时核销对得上的 task（走到了那里、读了那本书……）
  on_talked   找人聊过、来说的话题说到了：核销答应去告诉他的那条 task
  memory_note 办成 / 放下时记进记忆的那句话
  review      每次做决定前过一遍：办成的拿掉，交给调用方写记忆 / 日志
  candidates  还没办的，当候选目标排进去：大模型这拍没选它，代码兜底也会接着办
  lines       决策提示词里的一段
  asked_for   Fulfil request 点名的东西对方真要过没有（委托板上挂着，或他自己说过）
  sync_chores 按规则这一刻列出的杂务更新：新的记上，不再列出的算办成
  sync_shifts 日程上的班：开工前一个钟头记上，人到了岗算到了，收工时拿掉（没去的记一笔）
  pick        决策里的 "Do to-do"（args = 清单上的序号）换成那条的目标
  drop        决策里的 "Drop to-do"：大模型决定不办了，拿掉那条（分内的活不能放下）

存放：清单上的每一条都是一份委托（:Contract，contracts.py），清单就是 to = 她、还开着的那些，不另外存。
  deliver / task 是别人托她的（from = 对方），请她办事的人也看得到（owed_lines：谁答应了什么、办得怎么样）；
  chore（杂务）、她自己日程上的 shift 是她自己给自己的（from = to）：没有对方，了结了不报给规则。
委托板（job_board.py）上的委托也是 deliver 契约，只是还没人接（to 为空）。
旧存档里记在 Person.todos 上的，读的时候照样读，下次写回时搬进委托。
办没办成由代码判定（东西到了对方手上），不由大模型说了算。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_TODOS = 8
GOAL = "Fulfil request"
DO_TODO = "Do to-do"
DROP_TODO = "Drop to-do"
ASIDE_TODO = "Set aside to-do"
OWN_KEYS = ("goal", "target_entity", "args", "interact_action", "at_location", "method", "conditions", "topic", "about",
            "ask_from", "item_kind", "telling")  # telling：topic 是去告诉他的，不是去打听
MAX_WISHES = 5  # 自己的念头同时惦记几件；再多就提醒她放下一件，到两倍了替她放下最久的（只是放下，不会丢）
SHOW_ASIDE = 5  # 先放下的列几件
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
        f"MATCH (:Person {{name: $p}})-[:HAS_ITEM]->(i:Item) WHERE {IS_KIND} RETURN sum(coalesce(i.count, 1)) AS n",
        p=person, k=kind,
    ) or []
    return int((rows[0] or {}).get("n") or 0) if rows else 0


def is_chore(todo: Dict[str, Any]) -> bool:
    return todo.get("type") == "chore"


def is_task(todo: Dict[str, Any]) -> bool:
    return todo.get("type") == "task"


def is_shift(todo: Dict[str, Any]) -> bool:
    return todo.get("type") == "shift"


def is_deliver(todo: Dict[str, Any]) -> bool:
    """给人弄一样东西（旧存档里没写 type 的也是）。"""
    return todo.get("type") == "deliver" or (not todo.get("type") and bool(todo.get("for") and todo.get("kind")))


def is_own(todo: Dict[str, Any]) -> bool:
    """她自己的念头（不是答应谁的，也不是为别的待办补的一步）。"""
    return is_task(todo) and bool(todo.get("own"))


def listed(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """清单上给她看、按序号点的那些：到了岗 / 说了不去的班不再列（留着只为到点收尾），
    去远处的一段路写在上一级那条里。先放下的排在最后。"""
    shown = [t for t in items if not (is_shift(t) and (t.get("arrived") or t.get("dropped")))
             and t.get("source") != "leg"]
    return [t for t in shown if not t.get("aside")] + sorted(
        (t for t in shown if t.get("aside")), key=lambda t: -float(t["aside"].get("t") or 0))


def _plain(word: Any) -> str:
    """一样东西的各种写法认作一个：SilverKey、silver_key、kind:silver_key。"""
    return "".join(ch for ch in str(word or "").lower().removeprefix("kind:") if ch.isalnum())


def goal_key(goal: Dict[str, Any]) -> str:
    """一个目标认作同一件事的写法：目标 | 对象 | 参数（不分大小写；替人弄的东西怎么写都算一样）。"""
    same = _plain if goal.get("goal") == GOAL else str
    args = ",".join(same(a) for a in goal.get("args") or [])
    if goal.get("conditions"):  # Achieve：几条条件就是这件事
        args = json.dumps(goal["conditions"], sort_keys=True, ensure_ascii=False)
    return f"{goal.get('goal')}|{goal.get('target_entity') or ''}|{args}".lower()


def wanted_thing(goal: Dict[str, Any]) -> str:
    """这个目标就是自己要一样东西（Get X，或者 Achieve "我有一件 X"）：那样东西的说法；不是就是 ""。"""
    if goal.get("goal") in ("Collect item", "Accumulate items"):
        return str(goal.get("target_entity") or "")
    conds = goal.get("conditions") or []
    if goal.get("goal") != "Achieve" or len(conds) != 1:
        return ""
    c = conds[0]
    if c.get("op") != "has_item" or c.get("person") != "@self" or int(c.get("count") or 1) > 1:
        return ""
    return str(c.get("item") or "")


def key(todo: Dict[str, Any]) -> str:
    if todo.get("same_as"):  # 目标改过的（update_goal）：还是原来那条
        return str(todo["same_as"])
    if is_chore(todo):
        return f"chore|{todo.get('key')}"
    if is_own(todo):
        return own_key(todo["goal"])
    if is_task(todo):
        tail = f"|{todo['deal']}#{todo.get('term')}" if todo.get("deal") else ""
        return f"task|{todo.get('for')}|{goal_key(todo['goal'])}{tail}"
    if is_shift(todo):
        return f"shift|{todo.get('key')}"
    if todo.get("deal"):  # 约定里的一条：跟别的答应分开算（同一样东西可以是两笔约定）
        return f"{todo.get('for')}|{todo.get('kind')}|{todo['deal']}#{todo.get('term')}"
    return f"{todo.get('for')}|{todo.get('kind')}"


def own_key(goal: Dict[str, Any]) -> str:
    """自己的念头认作同一件的写法（比 goal_key 多一个 interact_action）。"""
    return f"own|{goal_key(goal)}|{goal.get('interact_action') or ''}".lower()


WHY_CHARS = 600  # 为什么要办：存多长（界面上看全文）
PROMPT_WHY = 200  # 进提示词时只带开头这么多


def text(todo: Dict[str, Any]) -> str:
    if is_chore(todo):
        return str(todo.get("text") or todo.get("key"))
    if is_task(todo):
        what = str(todo.get("text") or goal_key(todo["goal"]))
        if not todo.get("for"):
            return what  # 自己给自己补的一步（deps.add_bridge）
        if what.startswith((f"tell {todo.get('for')} ", f"meet {todo.get('for')} ")):
            return what  # 回去告诉他：「tell Bea what … for Bea」只说一次他
        return f"{what} for {todo.get('for')}"
    if is_shift(todo):
        return str(todo.get("text") or f"be at {todo.get('location')}")
    return f"get {todo.get('what') or todo.get('kind')} for {todo.get('for')}"


def memory_note(todo: Dict[str, Any], *, done: bool, why: str = "") -> str:
    """办成 / 放下一条答应别人的事时，记进自己记忆的那句话（放下时带上她说的理由）。"""
    who = todo.get("for")
    if is_shift(todo):
        what = f" to {todo['activity']}" if todo.get("activity") else ""
        line = f"I was at {todo.get('location')}{what}." if done else f"I didn't go to {todo.get('location')}{what}."
    elif is_own(todo):
        what = todo.get("text") or goal_key(todo["goal"])
        line = f"I did what I had set out to do: {what}." if done else f"I gave up on what I had set out to do: {what}."
    elif is_task(todo) and not who:
        what = todo.get("text") or goal_key(todo["goal"])
        line = f"I did {what}, to get on with something else." if done else f"I gave up on {what}."
    elif is_task(todo):
        what = todo.get("text") or goal_key(todo["goal"])
        line = f"I did what I told {who} I would: {what}." if done else f"I gave up on what I told {who} I would do: {what}."
    else:
        what = todo.get("what") or todo.get("kind")
        line = f"I got {who} the {what} I said I would." if done else f"I gave up on getting {who} the {what} I said I would."
    if due_at(todo) is not None and not is_shift(todo):
        import when

        line = f"{line[:-1]} (booked {when.say(todo).replace('at ', 'for ', 1) if exact(todo) else when.say(todo)})."
    why = str(why or "").strip().rstrip(".")
    return f"{line[:-1]}, because {why}." if why and not done else line


def _valid(t: Any) -> bool:
    return isinstance(t, dict) and bool(
        (is_deliver(t) and t.get("for") and t.get("kind"))
        or (is_chore(t) and t.get("key") and isinstance(t.get("goal"), dict))
        or (is_task(t) and (t.get("for") or t.get("parent_todo") or t.get("own")) and isinstance(t.get("goal"), dict))
        or (is_shift(t) and t.get("key") and t.get("location") and isinstance(t.get("goal"), dict)))


def _own(world: Any, who: str) -> List[Dict[str, Any]]:
    """旧存档里记在她身上（Person.todos）的那些：下次写回时搬进委托。"""
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.todos AS v", n=who) or []
    raw = rows[0].get("v") if rows else None
    try:
        items = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    items = [t for t in items if _valid(t)] if isinstance(items, list) else []
    for t in items:
        if is_deliver(t):
            t["type"] = "deliver"  # 旧存档：下次写回时搬进契约
    return items


def load(world: Any, who: str) -> List[Dict[str, Any]]:
    """她的待办：她名下还开着的委托（contracts.py；旧存档里身上记的也算上），按记下的先后。"""
    import contracts
    import when

    own = _own(world, who)
    have = {t.get("cid") for t in own if t.get("cid")}
    owed = [t for t in contracts.open_for(world, who) if _valid(t) and t.get("cid") not in have]
    for t in owed:
        t.pop("status", None)
    when.refresh(world, owed)  # 「下班后」跟着现在的班走
    return sorted(own + owed, key=lambda t: float(t.get("since") or 0))


def save(world: Any, who: str, items: List[Dict[str, Any]]) -> None:
    """写回：每一条都写进委托。清单上没了的委托就此了结：办成的 done，没去的班 broken（说了不办的早已是 dropped）。
    认不得的（不是委托的那几种）才留在 Person.todos 上；旧存档搬完了，这个属性就清掉。"""
    import contracts

    mine = [t for t in items if contracts.is_contract(t)]
    for t in mine:
        contracts.put(world, who, t, key=key(t))
    kept = {t.get("cid") for t in mine}
    for t in contracts.open_for(world, who):
        if t.get("cid") not in kept:
            contracts.put(world, who, t, key=key(t), status=contracts.closed_status(t))
    own = [t for t in items if not contracts.is_contract(t)]
    world.run_query("MATCH (p:Person {name: $n}) SET p.todos = $v", n=who,
                    v=json.dumps(own[-MAX_TODOS:], ensure_ascii=False) if own else None)


def add(world: Any, who: str, for_whom: str, what: str, *, now: float, why: str = "",
        source: str = "asked", pay: int = 0, extra: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """记一条「给 for_whom 弄 what」。已经记着就不再记；对不上世界里的东西也不记。返回新记的那条。
    pay > 0：交到他手上时他付 who 这么多（settle 里付，跟委托板的酬劳一样）。
    extra：一起记上的（约定里的一条：deal / term，见 deals.py）；约定里的不去接委托板上的那张。"""
    for_whom, what = str(for_whom or "").strip(), str(what or "").strip().lower().removeprefix("kind:")
    if not for_whom or not what or for_whom == who:
        return None
    from job_board import known_kind

    kind = _kind(world, what)
    if not kind or not known_kind(world, kind):
        return None  # 世界里没有这类东西：答应不了，也就不记
    todo = {"type": "deliver", "for": for_whom, "kind": kind, "what": what, "why": str(why or "")[:WHY_CHARS],
            "since": float(now), "source": source, "had": _held(world, for_whom, kind)}
    if int(pay or 0) > 0:
        todo["pay"] = int(pay)
    todo.update(extra or {})
    items = load(world, who)
    if any(key(t) == key(todo) for t in items):
        return None
    if not todo.get("deal") and any(is_deliver(t) and t.get("for") == for_whom and t.get("kind") == kind
                                    and not t.get("given") for t in items):
        return None  # 已经欠着他这类东西（比如约定里的那条）：这是在办那一条，不是再答应一份
    from job_board import offer_for, taken_from

    if not todo.get("deal") and source != "promise" and taken_from(world, who, for_whom, kind):
        return None  # 他挂的那张已经有人接了：一张只能一个人接
    offer = None if todo.get("deal") else offer_for(world, for_whom, kind)
    if offer is not None:  # 他在委托板上正好挂着这个：接下那张（酬劳照旧）
        offer.update({"what": what, "taken_t": float(now)})
        if why:
            offer.setdefault("why", str(why)[:WHY_CHARS])
        todo = offer
    items.append(todo)
    save(world, who, items)
    if offer is not None:
        call_off(world, for_whom, kind, besides=who)  # 还惦记着替他弄、没接下的：不用找了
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
        reqs = [r for r in reqs if r.get("taker") in ("", None, who)]  # 别人接了的接不了
        reqs.sort(key=lambda r: r.get("taker") != who)
        what = str(reqs[0]["kind"]) if reqs else ""
    return add(world, who, target, what, now=now, why=why, source=source)


def on_give(world: Any, giver: str, receiver: str, item: str) -> List[Dict[str, Any]]:
    """giver 把 item 交给 receiver：giver 答应 receiver 的那类东西就算送到了（下次 review 时了结）。
    giver 没答应过、但 receiver 在委托板上挂着这类（还没人接）：当场接下那张，也算送到了。返回送到的那条。"""
    if not giver or not receiver or giver == receiver:
        return []
    got = world.run_query(
        "MATCH (i:Item {name: $n}) RETURN toLower(coalesce(i.item_kind, '')) AS k, "
        "toLower(coalesce(i.archetype, '')) AS a",
        n=item,
    ) or []
    kinds = {v for v in ((got[0].get("k"), got[0].get("a")) if got else ()) if v}
    if not kinds:
        return []
    items = load(world, giver)
    for t in items:
        if is_deliver(t) and t["for"] == receiver and t.get("kind") in kinds and not t.get("given"):
            t["given"] = item
            save(world, giver, items)
            return [t]
    from job_board import offer_for

    for k in sorted(kinds):
        offer = offer_for(world, receiver, k)
        if offer is not None:
            offer["given"] = item
            save(world, giver, items + [offer])
            return [offer]
    return []


def set_waiting(world: Any, who: str, todo_key: str, waiting: str) -> None:
    """约定里的一条：还没轮到（waiting = 在等什么）/ 轮到了（""）。"""
    items = load(world, who)
    for t in items:
        if key(t) == todo_key and (t.get("waiting") or "") != (waiting or ""):
            if waiting:
                t["waiting"] = waiting
            else:
                t.pop("waiting", None)
            save(world, who, items)
            return


def close(world: Any, who: str, todo_key: str, *, status: str = "cancelled") -> Optional[Dict[str, Any]]:
    """不经 settle 拿掉一条（约定作废时对方那几条：不算谁违约）。返回拿掉的那条。"""
    import contracts

    items = load(world, who)
    hit = next((t for t in items if key(t) == todo_key), None)
    if hit is None:
        return None
    if contracts.is_contract(hit):
        contracts.put(world, who, hit, key=key(hit), status=status)
    save(world, who, [t for t in items if t is not hit])
    return hit


def call_off(world: Any, poster: str, kind: str, *, besides: str = "") -> List[str]:
    """poster 不求 kind 了（委托撤下，或者被 besides 接走了）：别的谁还惦记着替他弄（自己的念头，没接下那张）就一起作废。返回这些人。"""
    import contracts

    rows = world.run_query("MATCH (c:Contract {kind: 'task', status: 'open'}) WHERE c.from = c.to "
                           "RETURN c.to AS to, c.data AS d") or []
    out = []
    for r in rows:
        t = json.loads(r["d"])
        goal = t.get("goal") or {}
        if besides and r["to"] == besides:
            continue
        if not is_own(t) or goal.get("goal") != GOAL or goal.get("target_entity") != poster:
            continue
        what = next((str(a) for a in goal.get("args") or []), "")
        if what and _plain(what) != _plain(kind) and _kind(world, what) != kind:
            continue
        contracts.put(world, r["to"], t, key=key(t), status="cancelled")
        out.append(r["to"])
    return out


def mark_done(world: Any, who: str, todo_key: str) -> bool:
    """记成办成了（下次 review 拿掉、了结）。"""
    items = load(world, who)
    for t in items:
        if key(t) == todo_key and not t.get("done"):
            t["done"] = True
            save(world, who, items)
            return True
    return False


def by_key(world: Any, who: str, todo_key: str) -> Optional[Dict[str, Any]]:
    return next((t for t in load(world, who) if key(t) == todo_key), None) if todo_key else None


def set_time(world: Any, who: str, todo_key: str, booked: Dict[str, Any], *, delayed: bool = False) -> bool:
    """说好 / 改了什么时候办（booked：when.book、when.offer 的写法）。delayed：是拖后的，记一回。"""
    items = load(world, who)
    for t in items:
        if key(t) == todo_key:
            for k in ("when", "win", "at_t", "at_said"):
                t.pop(k, None)
            t.update(booked)
            if delayed:
                t["delays"] = int(t.get("delays") or 0) + 1
            save(world, who, items)
            return True
    return False


def update_goal(world: Any, who: str, todo_key: str, goal: Dict[str, Any]) -> None:
    """改一条的目标（约定里"至少几件"往上挪了，deals._rebase）。key 不变（按约定和条款记的）。"""
    items = load(world, who)
    for t in items:
        if key(t) == todo_key:
            t["goal"] = dict(goal)
            t["same_as"] = todo_key
            save(world, who, items)
            return


def add_task(world: Any, who: str, for_whom: str, goal: Dict[str, Any], *, now: float, text_: str = "",
             why: str = "", source: str = "promise",
             extra: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """记一条「替 for_whom 做 goal」（goal 是决策用的目标：goal / target_entity / args）。
    已经记着就不再记。目标对不对（有没有这个地方、这个动作）由调用方先查。返回新记的那条。
    extra 同 add（约定里的一条）。"""
    for_whom = str(for_whom or "").strip()
    if not for_whom or for_whom == who or not isinstance(goal, dict) or not goal.get("goal"):
        return None
    goal = {k: goal[k] for k in ("goal", "target_entity", "args", "conditions", "topic") if goal.get(k)}
    todo = {"type": "task", "for": for_whom, "goal": goal, "text": str(text_ or "").strip()[:80],
            "why": str(why or "")[:WHY_CHARS], "since": float(now), "source": source}
    todo.update(extra or {})
    items = load(world, who)
    if any(key(t) == key(todo) for t in items):
        return None
    items.append(todo)
    save(world, who, items)
    return todo


def add_self_task(world: Any, who: str, goal: Dict[str, Any], *, now: float, why: str = "",
                  extra: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """记一条自己给自己的（为补上别的待办缺的一环：deps.add_bridge）。没有委托人，了结了也不报给规则。
    同一件已经记着就返回 None。"""
    if not isinstance(goal, dict) or not goal.get("goal"):
        return None
    from decision_goals import phrase

    goal = {k: goal[k] for k in OWN_KEYS if goal.get(k)}
    todo = {"type": "task", "for": "", "goal": goal, "text": phrase(goal)[:80], "why": str(why or "")[:WHY_CHARS],
            "since": float(now), "source": "bridge"}
    todo.update(extra or {})
    items = load(world, who)
    if any(key(t) == key(todo) for t in items):
        return None
    if goal.get("conditions"):
        import purpose

        todo["had"] = purpose.had(world, who, goal)  # 「再多几件」从这时候手上有的算起
    items.append(todo)
    save(world, who, items)
    return todo


# ---------- 先放下 / 再拿起来 ----------

def set_aside(world: Any, who: str, args: List[Any], *, now: float, why: str = "",
              shown: Optional[List[Dict[str, Any]]] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """决策里的 "Set aside to-do"、args=[序号]：先不管这件。返回 (放下的那条, 放不下的原因)。"""
    items = load(world, who)
    t = _numbered(shown if shown is not None else listed(items), args)
    if t is None or not any(key(x) == key(t) for x in listed(items)):
        return None, f"no such to-do: {args}"
    if is_chore(t) or is_shift(t):
        return None, f"{text(t)} can't be set aside"
    return put_aside(world, who, key(t), now=now, why=why), ""


def put_aside(world: Any, who: str, todo_key: str, *, now: float, why: str = "") -> Optional[Dict[str, Any]]:
    """放下这一条：她自己为它补的步子、走到一半的路不要了（再拿起来时重新想）；托给别人的约定不动。"""
    import deps

    for x in load(world, who):
        if x.get("parent_todo") == todo_key:
            close(world, who, key(x))
    items = load(world, who)
    t = next((x for x in items if key(x) == todo_key), None)
    if t is None:
        return None
    deps.without(t, deps.LEG, "bridge")
    t["aside"] = {"t": float(now), "why": str(why or "")[:WHY_CHARS]}
    save(world, who, items)
    return t


def take_back(world: Any, who: str, todo_key: str) -> bool:
    """她又想做这件了：不再算放下的，之前去过哪里、卡在哪也不拦着（重新试一次）。返回原来是不是放下的。"""
    import deps

    items = load(world, who)
    t = next((x for x in items if key(x) == todo_key), None)
    if t is None or not (t.get("aside") or t.get("tried") or deps.clue(t)):
        return False
    was = bool(t.pop("aside", None))
    t.pop("tried", None)
    deps.without(t, deps.CLUE)
    save(world, who, items)
    return was


# ---------- 对话里答应做的事（will_do）→ 决策目标 ----------

MEET = "meet"
_GO_WORDS = frozenset({"go", "go to", "visit", "walk", "walk to", "travel", "travel to", "head to", "explore",
                       "look around", "check", "check on"})


def _name_words(name: str) -> List[str]:
    from goal_planner import _FILLER_WORDS

    name = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))  # TornLetter → Torn Letter
    return [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w and w not in _FILLER_WORDS]


def _here_or_held(world: Any, who: str, names: List[str]) -> List[str]:
    """几样东西里，在 who 身上或者就在他站的地方的那几样。"""
    try:
        rows = world.run_query(
            "MATCH (p:Person {name: $who}) MATCH (i:Item) WHERE i.name IN $names "
            "AND (EXISTS { (p)-[:HAS_ITEM]->(i) } OR EXISTS { (p)-[:LOCATED_AT]->(:Location)<-[:LOCATED_AT]-(i) }) "
            "RETURN i.name AS name", who=who, names=names) or []
    except Exception:  # noqa: BLE001
        return []
    return sorted({str(r["name"]) for r in rows})


def resolve_name(world: Any, label: str, said: str, *, who: str = "") -> Optional[str]:
    """嘴上说的（"the letter"、"old ruin"）对到图里一个 label 节点的名字。对不上或说不准是哪个，返回 None。"""
    said = str(said or "").strip()
    if not said:
        return None
    try:
        names = [str(n) for n in world.list_entities(label) or []]
    except Exception:  # noqa: BLE001
        return None
    exact = [n for n in names if n.lower() == said.lower()]
    if exact:
        return exact[0]
    words = _name_words(said)
    if not words:
        return None
    # 说的每个词都在名字里（"ruin" → OldRuin，"letters" → TornLetter），单复数都算
    from goal_planner import _word_forms

    found = [n for n in names if all(_word_forms(w) & set(_name_words(n)) for w in words)]
    if len(found) == 1:
        return found[0]
    if len(found) > 1 and label == "Item" and who:
        near = _here_or_held(world, who, found)  # 好几封信：说的多半是手边这封
        if len(near) == 1:
            return near[0]
    return None


_TELL_WORDS = frozenset({"tell", "report", "report to", "inform", "let know", "come back", "come tell",
                         "talk", "talk to", "ask"})
_YOU = frozenset({"", "you", "me", "him", "her", "them", "back"})


def _place_of_thing(world: Any, who: str, what: str) -> Optional[str]:
    """「去水龙头」：说的是一件固定在某处的东西，就是去它所在的地方。"""
    item = resolve_name(world, "Item", what, who=who)
    if not item:
        return None
    try:
        rows = world.run_query("MATCH (:Item {name: $i})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1",
                               i=item) or []
    except Exception:  # noqa: BLE001
        return None
    return str(rows[0]["l"]) if rows else None


def task_goal(world: Any, who: str, do: str, what: str, *, for_whom: str = "",
              about: str = "") -> Tuple[Optional[Dict[str, Any]], str]:
    """对话里答应的「do what」（read letter / go old ruin / tell Bea about…）换成决策目标。
    tell：去找那个人（"you"、"me"、没写 = 请她办事的 for_whom）说 about（Talk + 话题；说到了才算办成）。
    返回 (目标, 给人看的说法)；对不上（没有这个动作、地方、东西）返回 (None, 原因)。"""
    from content import get_content
    from goal_terms import auto_param, performable_actions

    do = re.sub(r"\s+", " ", str(do or "").strip().lower())
    what = str(what or "").strip()
    if not do:
        return None, "nothing to do"
    if do in _TELL_WORDS:
        person = for_whom if what.lower() in _YOU else resolve_name(world, "Person", what)
        if not person or person == who:
            return None, f"no such person to tell: {what!r}"
        topic = str(about or "").strip() or "how it went"
        return ({"goal": "Gain information", "target_entity": person, "topic": topic[:160]},
                f"tell {person} {topic}" if topic.startswith(("what", "how", "where", "who", "why", "when", "if"))
                else f"tell {person} about {topic}")
    content = get_content()
    if do in _GO_WORDS or do == MEET or content.capability_of(do) == "travel":
        place = resolve_name(world, "Location", what) or _place_of_thing(world, who, what)
        if not place:
            return None, f"no such place: {what!r}"
        if do == MEET and for_whom:
            return {"goal": "Go to location", "target_entity": place, "meet": for_whom}, f"meet {for_whom} at {place}"
        return {"goal": "Go to location", "target_entity": place}, f"go to {place}"
    action = next((a for a in performable_actions() if a["name"].lower() == do), None)
    if action is None:  # 说的是动作的能力名（"study" 之类）而不是动作名：只认唯一一个
        same = [a for a in performable_actions() if (content.capability_of(a["name"]) or "").lower() == do]
        action = same[0] if len(same) == 1 else None
    if action is None:
        return None, f"not something you can do: {do!r}"
    named = action["args"]
    if not named:
        return {"goal": "Perform action", "target_entity": action["name"]}, action["name"]
    if len(named) > 1:
        return None, f"{action['name']} needs {len(named)} things named"
    kind = named[0][1] or "Item"
    target = resolve_name(world, kind, what, who=who)
    if not target:
        return None, f"no such {kind.lower()}: {what!r}"
    return ({"goal": "Perform action", "target_entity": action["name"], "args": [target]},
            f"{action['name']} {target}")


# 走路类目标：走到那个地方就算到了
_PLACE_GOALS = frozenset({"Go to location", "Explore unknown location"})


def _matches(goal: Dict[str, Any], action: str, args: List[str], capability: str = "") -> bool:
    """做成的这个动作是不是办成了这个目标（args 按动作参数的顺序，走路的最后一个是目的地）。"""
    g, target = str(goal.get("goal") or ""), str(goal.get("target_entity") or "").lower()
    want = [str(a).lower() for a in goal.get("args") or []]
    got = [str(a).lower() for a in args]
    if g in _PLACE_GOALS:
        return (capability or action) in ("travel", "move") and bool(got) and got[-1] == target
    if g == "Perform action":
        return action.lower() == target and all(a in got for a in want)
    if g == "Gain information" and goal.get("topic"):
        return False  # 去告诉他一件事：聊过不算，说到了才算（on_talked）
    # 其余目标（用东西、跟人打交道……）：动作里点到了目标对象和参数
    return bool(target) and target in got and all(a in got for a in want)


def on_action(world: Any, who: str, action: str, args: Iterable[Any], *, capability: str = "") -> List[Dict[str, Any]]:
    """who 做成了 action(args)：对得上的 task 记成办成（下次 review 时拿掉）。"""
    from combat import now as _now

    items = load(world, who)
    args = [str(a) for a in args or []]
    done, arrived = [], False
    now = _now(world)
    for t in items:
        if is_own(t) and t["goal"].get("goal") not in (*_PLACE_GOALS, "Perform action"):
            continue  # 想要的结果，不是一个动作：计划做完了才算（game_loop._drop_done_intent）
        if is_task(t) and not t.get("done") and not too_early(t, now) \
                and _matches(t["goal"], str(action or ""), args, capability):
            if t.get("meet"):  # 约好在那儿见：到了还得见着人（contracts.pl 看）
                arrived = _arrive(t, now) or arrived
                continue
            t["done"] = True
            done.append(t)
    if done or arrived:
        save(world, who, items)
    return done


def _arrive(t: Dict[str, Any], now: float) -> bool:
    """约好见面的地方到了：记下几点到的（头一回才算）。"""
    if t.get("arrived_t") is not None:
        return False
    t["arrived_t"] = float(now)
    return True


def owes_talk(world: Any, who: str, other: str) -> bool:
    """who 答应过要去找 other 说件事（约定里 "tell" 那一步，轮到了还没办成）。"""
    for t in load(world, who):
        g = t.get("goal") or {}
        if (is_task(t) and not t.get("done") and not t.get("waiting") and g.get("goal") == "Gain information"
                and g.get("target_entity") == other):
            return True
    return False


def on_talked(world: Any, who: str, other: str) -> List[Dict[str, Any]]:
    """who 找 other 聊过、来说的话题说到了（asking.after_talk）：答应去告诉 other 的那条 task 记成办成。"""
    items = load(world, who)
    done = []
    for t in items:
        g = t.get("goal") or {}
        if (is_task(t) and not t.get("done") and not t.get("waiting") and g.get("goal") == "Gain information"
                and g.get("topic") and g.get("target_entity") == other):
            t["done"] = True
            done.append(t)
    if done:
        save(world, who, items)
    return done


def review(world: Any, who: str) -> List[Dict[str, Any]]:
    """过一遍：返回办成的，从待办里拿掉。办成由代码判定：
    task 做成了那个动作（on_action 记的）；弄东西的交过去了（on_give 记的）。对方从别处得了的不算她办成，见 not_needed。
    没办成的一直留着，放不放弃由大模型决定（drop）。"""
    items = load(world, who)
    if not items:
        return []
    from combat import now as _now

    now = _now(world)
    keep, done, arrived = [], [], False
    for t in items:
        if t.get("meet") and not t.get("done"):  # 约好见面：见没见着由规则看（contracts.pl），这里只记到了
            if not t.get("waiting") and not too_early(t, now) and _already_there(world, who, t.get("goal") or {}):
                arrived = _arrive(t, now) or arrived
            keep.append(t)
        elif is_chore(t):
            keep.append(t)  # 杂务由 sync_chores 管
        elif is_task(t):
            if not t.get("done") and not t.get("deal") and (t.get("goal") or {}).get("conditions"):
                t["done"] = _came_true(world, who, t)  # 还东西这类：条件成立就办成了
            if not t.get("done") and is_own(t) and wanted_thing(t["goal"]) and not t["goal"].get("conditions"):
                t["done"] = _came_true(world, who, t)  # 要的东西到手了（不管是怎么来的）
            if not t.get("done") and not t.get("waiting") and not too_early(t, now) \
                    and _already_there(world, who, t.get("goal") or {}):
                t["done"] = True  # 轮到「去某处」时人已经在那儿：不用走，算办成（不然没有走路这一步，永远核销不了）
            (done if t.get("done") else keep).append(t)
        elif t.get("given") or (t.get("deal") and _held(world, t["for"], t["kind"]) > int(t.get("had") or 0)):
            t["done"] = True
            done.append(t)
        else:
            keep.append(t)
    if done or arrived:
        save(world, who, keep)
    return done


def not_needed(world: Any, who: str) -> List[Dict[str, Any]]:
    """答应给人弄的东西，那人已经从别处得了（别人先送到了、他自己弄到了）：不用办了，从清单上拿掉，返回这几条。
    不是她办成的：没有酬劳，也不算她守了信或失信。约定里的由约定自己看（deals.check）。"""
    items = load(world, who)
    gone = [t for t in items if is_deliver(t) and not t.get("given") and not t.get("done") and not t.get("deal")
            and _held(world, t["for"], t["kind"]) > int(t.get("had") or 0)]
    if gone:
        for t in gone:
            t["withdrawn"], t["note"] = True, "got it another way"
            import contracts

            contracts.put(world, who, t, key=key(t), status="withdrawn")
        save(world, who, [t for t in items if t not in gone])
    return gone


def _came_true(world: Any, who: str, todo: Dict[str, Any]) -> bool:
    """这一条的目标已经成了。她自己的从记下时手上有的算起（had）；旧存档没记的，写着 @self 的不在这里认。"""
    import purpose

    if "had" in todo or not todo["goal"].get("conditions"):
        return purpose.reached(world, who, todo["goal"], todo.get("had"))
    return _conditions_hold(world, todo["goal"]["conditions"])


def _already_there(world: Any, who: str, goal: Dict[str, Any]) -> bool:
    if goal.get("goal") != "Go to location" or not goal.get("target_entity"):
        return False
    try:
        rows = world.run_query("MATCH (:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1",
                               n=who) or []
    except Exception:  # noqa: BLE001
        return False
    return bool(rows) and rows[0].get("l") == goal["target_entity"]


def _conditions_hold(world: Any, conditions: List[Dict[str, Any]]) -> bool:
    from graph_ops import check_all

    try:
        return bool(check_all(world, list(conditions), {})[0])
    except Exception:  # noqa: BLE001
        return False


def sync_chores(world: Any, who: str, chores: List[Dict[str, Any]], *, now: float) -> List[Dict[str, Any]]:
    """规则这一刻列出的杂务（[{key, text, goal, now}]）：新的记上，已有的更新（能不能现在做、目标），
    不再列出的拿掉（做到了）。返回做到了的那些。杂务是她自己给自己的委托（from = to）。"""
    items = load(world, who)
    fresh = {str(c.get("key")): c for c in chores if isinstance(c, dict) and c.get("key") and isinstance(c.get("goal"), dict)}
    keep, done, changed = [], [], False
    for t in items:
        if not is_chore(t):
            keep.append(t)
            continue
        c = fresh.pop(str(t["key"]), None)
        if c is None:
            t["done"] = True  # 委托了结成 done（同一个节点，规则再列出时重新打开）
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
                     "now": bool(c.get("now", True)), "since": float(now), "source": "chore"})
        changed = True
    if changed:
        import contracts

        for t in done:  # 做到了：先把委托记成 done（save 拿掉清单上没了的那些时，读出来的那份没有 done）
            contracts.put(world, who, t, key=key(t), status="done")
        save(world, who, keep)
    return done


# ---------- 日程上的班（shift）：几点该在哪儿，像别的事一样放在清单上，去不去由她定 ----------

SHIFT_LEAD_HOURS = 1.0  # 开工前多久记上（好让她有时间走过去）


def _clock(t: float) -> str:
    from routine import hour_of_day

    h = hour_of_day(t)
    return f"{int(h) % 24:02d}:{int((h - int(h)) * 60):02d}"


def _span(slot: Any) -> float:
    hours = (float(slot.end) - float(slot.start)) % 24
    return hours or 24.0


def shift_goal(slot: Any) -> Dict[str, Any]:
    """这一班的目标（兜底时用）：到了进入状态的（work、sleep）就去那儿做那个动作，其余的只是到那儿去。"""
    if slot.action:
        return {"goal": "Perform action", "target_entity": slot.action, "at_location": slot.location}
    return {"goal": "Go to location", "target_entity": slot.location}


def shift_when(todo: Dict[str, Any], now: Optional[float]) -> str:
    """几点到几点，以及离开工还有多久 / 开工多久了。"""
    from routine import day_index

    start, end = float(todo["start_t"]), float(todo["end_t"])
    out = f"Day {day_index(start)} {_clock(start)}–{_clock(end)}"
    if now is None:
        return out
    gap = (float(now) - start) / _hours(1)
    if gap < 0:
        mins = int(round(-gap * 60))
        return f"{out}, starts in {mins} min" if mins < 60 else f"{out}, starts in {-gap:.0f} h"
    mins = int(gap * 60)
    return f"{out}, started {mins} min ago" if mins < 60 else f"{out}, started {gap:.0f} h ago"


def _shift_for(slot: Any, start_t: float, *, now: float) -> Dict[str, Any]:
    from routine import day_index

    what = slot.activity or slot.action or ""
    words = f"be at {slot.location}" + (f" ({what})" if what else "")
    return {"type": "shift", "key": f"{slot.key}|day{day_index(start_t)}", "text": words,
            "location": slot.location, "activity": what,
            "goal": shift_goal(slot), "start_t": float(start_t), "end_t": float(start_t) + _hours(_span(slot)),
            "since": float(now), "source": "routine"}


def due_shifts(slots: List[Any], now: float) -> List[Dict[str, Any]]:
    """现在这一班，加上一个钟头内要开始的下一班（各算出开工 / 收工的模拟时间）。"""
    from routine import hour_of_day, _in_slot

    out = []
    hour = hour_of_day(now)
    for slot in slots or []:
        if _in_slot(hour, slot.start, slot.end):
            since = (hour - float(slot.start)) % 24
            out.append(_shift_for(slot, float(now) - _hours(since), now=now))
            continue
        until = (float(slot.start) - hour) % 24
        if 0 < until <= SHIFT_LEAD_HOURS:
            out.append(_shift_for(slot, float(now) + _hours(until), now=now))
    return out


def sync_shifts(world: Any, who: str, slots: List[Any], *, now: float, here: Optional[str]) -> Dict[str, List[Dict[str, Any]]]:
    """按日程更新清单上的班：快开工的记上；人到了岗算到了（记下几点到的）；收工时拿掉。
    返回 {"new": [刚记上的], "arrived": [...], "kept": [到过岗、收工了], "missed": [没去、收工了]}
    （说了不去的收工时悄悄拿掉）。"""
    import contracts

    items = load(world, who)
    due = due_shifts(slots, now)
    have = {key(t) for t in items} | contracts.known_keys(world, who, [key(s) for s in due])
    fresh = [s for s in due if key(s) not in have]
    out: Dict[str, List[Dict[str, Any]]] = {"new": [], "arrived": [], "kept": [], "missed": [], "left": [], "back": []}
    keep, changed = [], bool(fresh)
    for t in items + fresh:
        if not is_shift(t):
            keep.append(t)
            continue
        if now >= float(t["end_t"]):
            changed = True
            if t.get("away_t") is not None:  # 收工时还不在岗：离开的那段算到收工
                t["away_h"] = round(float(t.get("away_h") or 0) + (float(t["end_t"]) - float(t["away_t"])) / _hours(1), 2)
                t["away_t"] = None
            if t.get("arrived"):
                out["kept"].append(t)
            elif not t.get("dropped"):
                out["missed"].append(t)
            continue
        if (not t.get("arrived") and not t.get("dropped") and here and here == t["location"]
                and now >= float(t["start_t"]) - _hours(SHIFT_LEAD_HOURS)):
            t["arrived"], t["arrived_t"] = True, float(now)
            out["arrived"].append(t)
            changed = True
        elif t.get("arrived") and now >= float(t["start_t"]) and _away_changed(t, here, now, out):
            changed = True
        elif any(t is f for f in fresh):
            out["new"].append(t)
        keep.append(t)
    if changed:
        save(world, who, keep)
    return out


def _away_changed(t: Dict[str, Any], here: Optional[str], now: float, out: Dict[str, List[Dict[str, Any]]]) -> bool:
    """上班时间里离开岗位 / 回来：记下几点走的、几点回的、一共离开多久（给请她的人看）。"""
    there = bool(here) and here == t["location"]
    if not there and t.get("away_t") is None:
        t["away_t"] = float(now)
        t.setdefault("log", []).append(["left", float(now)])
        out["left"].append(t)
        return True
    if there and t.get("away_t") is not None:
        t["away_h"] = round(float(t.get("away_h") or 0) + (float(now) - float(t["away_t"])) / _hours(1), 2)
        t["away_t"] = None
        t.setdefault("log", []).append(["back", float(now)])
        out["back"].append(t)
        return True
    return False


def lateness(todo: Dict[str, Any]) -> str:
    """到岗时说一句：准时 / 晚了多久。"""
    late = (float(todo.get("arrived_t") or todo["start_t"]) - float(todo["start_t"])) / _hours(1)
    if late <= 0:
        return "on time"
    mins = int(late * 60)
    return f"{mins} min late" if mins < 60 else f"{late:.1f} h late"


def goal_of(todo: Dict[str, Any]) -> Dict[str, Any]:
    if todo.get("meet") and todo.get("arrived_t") is not None:
        return {"goal": "Perform action", "target_entity": "wait", "at_location": todo["goal"]["target_entity"]}  # 到了：等他来
    if is_chore(todo) or is_task(todo) or is_shift(todo):
        return dict(todo["goal"])
    return {"goal": GOAL, "target_entity": todo["for"], "args": [todo["kind"]]}


def due_at(todo: Dict[str, Any]) -> Optional[float]:
    """约好了什么时候办的（when.py）：最早从哪个时刻起（「第 3 天 14 点」就是那时，「明天上午」是上午开始）；没约时间的是 None。"""
    import when

    win = when.window(todo)
    return win[0] if win else None


def exact(todo: Dict[str, Any]) -> bool:
    """约的是一个钟点，不是一段时间。"""
    import when

    win = when.window(todo)
    return win is not None and win[0] == win[1]


def too_early(todo: Dict[str, Any], now: Optional[float]) -> bool:
    """约了时间、离那时还早：先不办，到时候才进候选。约了钟点的提前 SHIFT_LEAD_HOURS 动身；约了一段时间的，到了那段才算。"""
    at = due_at(todo)
    return at is not None and now is not None and float(now) < at - (_hours(SHIFT_LEAD_HOURS) if exact(todo) else 0.0)


def when_text(todo: Dict[str, Any], now: Optional[float]) -> str:
    """约的什么时候，和离那时还有多久：「at Day 3 14:00, in 3 h」。"""
    import when

    return when.when_text(todo, now)


PREP_HOURS = 6.0  # 约好几点交东西：提前多久开始备（去拿、去买、去做）


def is_handover(todo: Dict[str, Any]) -> bool:
    """约定里「给他一样东西」那一条（目标是对方手上有）：办成看的是结果，不是动作。"""
    g = todo.get("goal") or {}
    conds = g.get("conditions") or []
    return (is_task(todo) and g.get("goal") == "Achieve" and bool(conds)
            and all(c.get("op") == "has_item" and c.get("person") == todo.get("for") for c in conds))


def prep_goal(todo: Dict[str, Any], who: str) -> Optional[Dict[str, Any]]:
    """约好几日几点交的东西，到点前该做的：先备在自己手上（自己手上有那么多件）。不是约了时间的交东西返回 None。"""
    if due_at(todo) is None or not is_handover(todo):
        return None
    mine = []
    for c in todo["goal"]["conditions"]:
        item = str(c.get("item") or "")
        want = {"op": "has_item", "person": who, "item": item}
        if item.lower().startswith("kind:"):
            want["count"] = max(1, int(c.get("count") or 1) - int(c.get("base") or 0))
        mine.append(want)
    return {"goal": "Achieve", "conditions": mine}


def prep_now(world: Any, who: str, todo: Dict[str, Any], now: Optional[float]) -> Optional[Dict[str, Any]]:
    """现在该去备的那件（还没到交的时候、离交不到 PREP_HOURS、手上还没备齐）；不用备返回 None。"""
    import deps

    goal = prep_goal(todo, who)
    at = due_at(todo)
    if goal is None or now is None or not too_early(todo, now) or float(now) < at - _hours(PREP_HOURS):
        return None
    if todo.get("waiting") or todo.get("aside") or deps.blocked(todo) or _conditions_hold(world, goal["conditions"]):
        return None
    return goal


def doable_now(todo: Dict[str, Any], now: Optional[float] = None) -> bool:
    import deps

    if todo.get("aside"):
        return False  # 先放下了
    if too_early(todo, now):
        return False  # 约好了几点办的，还没到点
    if todo.get("waiting") or deps.blocked(todo):
        return False  # 约定里还没轮到的一条（对方那几条先办）；在等托出去的 / 别人答应的 / 自己先补的那一步
    if is_task(todo):
        return not todo.get("done")
    if is_shift(todo):
        return not (todo.get("arrived") or todo.get("dropped"))
    return not is_chore(todo) or bool(todo.get("now", True))


def candidates(world: Any, who: str) -> List[Dict[str, Any]]:
    """现在能办的待办当候选目标（按记下的先后）。大模型这拍选了别的、而那件办不成时，代码兜底接着办清单上的事。"""
    from combat import now as _now

    now = _now(world)
    # 自己的念头、去远处的一段路不在这里：intents.resume 接着展开
    items = [t for t in load(world, who) if doable_now(t, now) and not is_own(t) and t.get("source") != "leg"]
    out = []
    for t in load(world, who):  # 约好几点交的东西：还没到点，先去备
        prep = prep_now(world, who, t, now)
        if prep is not None:
            why = f"Get it ready: I said I'd {text(t)} {when_text(t, now)}"
            out.append(dict(prep, reason=why[:240], confidence=0.85, source="todo", todo_key=key(t), prep=True))
    for t in items:
        if is_chore(t) or is_shift(t):
            why = f"To do: {text(t)}"
        else:
            why = f"I said I'd {text(t)}" + (f" {when_text(t, now)}" if due_at(t) is not None else "") \
                + (f" ({t['why']})" if t.get("why") else "")
        out.append(dict(goal_of(t), reason=why[:240], confidence=0.9, source="todo", todo_key=key(t),
                        **({"paid": True} if is_paid(world, who, t) else {})))
    return out


def is_paid(world: Any, who: str, todo: Dict[str, Any]) -> bool:
    """收了钱替人办的（钱押着，办成了放给他）：有人付了钱在等。"""
    if not todo.get("deal") or todo.get("for") == who:
        return False
    import deals

    return any(t.get("kind") == "pay" and t.get("for") == who
               for t in (deals.load(world, str(todo["deal"])) or {}).get("terms") or [])


def _numbered(items: List[Dict[str, Any]], args: List[Any]) -> Optional[Dict[str, Any]]:
    """args=[序号]（"2" / "#2"）对到清单上那一条；对不上返回 None。"""
    try:
        n = int(str((args or [""])[0]).strip().lstrip("#"))
    except ValueError:
        return None
    return items[n - 1] if 1 <= n <= len(items) else None


def pick(world: Any, who: str, args: List[Any], *, shown: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    """决策里的 "Do to-do"、args=[序号]：换成清单上那一条的目标（对不上返回 None）。
    shown：大模型看到的那份清单（序号按它算；同一拍里先放下了一条，后面的序号也不会错位）。"""
    import deps

    t = _numbered(shown if shown is not None else listed(load(world, who)), args)
    from combat import now as _now

    if t is None or not any(key(x) == key(t) for x in listed(load(world, who))) or t.get("waiting") \
            or deps.blocked(t):
        return None
    if too_early(t, _now(world)):
        prep = prep_now(world, who, t, _now(world))  # 交的时候还没到：能做的是先备好
        return dict(prep, todo_key=key(t), prep=True, reason=f"Get it ready: {text(t)}") if prep else None
    return dict(goal_of(t), todo_key=key(t), reason=f"To do: {text(t)}")


def _age(since: Any, now: Optional[float]) -> str:
    """什么时候答应的（模拟时间）：on Day 2 09:00, 3 hours ago / just now / 2 days ago。"""
    if since is None or now is None:
        return ""
    from routine import stamp

    hours = max(0.0, float(now) - float(since)) / _hours(1)
    if hours < 1:
        ago = "just now"
    elif hours < 24:
        n = int(hours)
        ago = f"{n} hour{'s' if n > 1 else ''} ago"
    else:
        n = int(hours // 24)
        ago = f"{n} day{'s' if n > 1 else ''} ago"
    day = stamp(since)
    return f"on {day}, {ago}" if day else ago


# ---------- 日程：班 + 约了几点的事；时间重叠、地点不同的算冲突 ----------

BOOKED_HOURS = 1.0  # 约了几点的一件事占多久（9 点去集市 = 9:00–10:00）


def _place(world: Any, who: str, t: Dict[str, Any]) -> str:
    """一件事在哪儿办：走去某处的是那儿；用某件东西的是它所在的地方；交东西（看对方在哪）说不准，是 ""。"""
    g = t.get("goal") or {}
    if is_shift(t):
        return str(t.get("location") or "")
    if g.get("goal") in _PLACE_GOALS:
        return str(g.get("target_entity") or "")
    if g.get("at_location"):
        return str(g["at_location"])
    for a in g.get("args") or []:
        try:
            rows = world.run_query("MATCH (:Item {name: $i})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1",
                                   i=str(a)) or []
        except Exception:  # noqa: BLE001
            rows = []
        if rows and rows[0].get("l"):
            return str(rows[0]["l"])
    return ""


def _booked(t: Dict[str, Any]) -> bool:
    """约了几点、还作数的一件（没办成、没说不办）。"""
    return due_at(t) is not None and not t.get("done") and not t.get("dropped") and not is_shift(t)


def commitments(world: Any, who: str, *, now: float, until: float,
                items: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """[now, until) 里她占着的时段，按开始时间排：
    日程上的班（还没上清单的也算，说了不去的不算）、约了几点的事。
    每项 {start, end, place, label, key, kind: shift|booked}；key 是清单上那条的 key（班没上清单时是将来的 key）。
    约的是一段时间的（「明天上午」）再带 loose：里头还腾得出空来办，就不算占着，也不跟谁冲突。"""
    import contracts
    import when
    from routine import day_index, load_person_routine, sim_time_of, stamp

    items = load(world, who) if items is None else items
    out: List[Dict[str, Any]] = []
    try:
        slots = load_person_routine(world, who)
    except Exception:  # noqa: BLE001
        slots = []
    found = []
    for d in range(max(1, day_index(now) - 1), day_index(until) + 1):
        for slot in slots:
            start = sim_time_of(d, float(slot.start) % 24)
            end = start + _hours(_span(slot))
            if end > now and start < until:
                found.append((slot, start, end, f"shift|{slot.key}|day{day_index(start)}"))
    # 还没收工的班：有过契约、却不在清单上 = 说了不去（到了岗的留在清单上直到收工）
    on_list = {key(t) for t in items if not t.get("dropped")}
    try:
        gone = contracts.known_keys(world, who, [k for *_, k in found]) - on_list
    except Exception:  # noqa: BLE001
        gone = set()
    gone |= {key(t) for t in items if is_shift(t) and t.get("dropped")}
    for slot, start, end, k in found:
        if k in gone:
            continue
        what = slot.activity or slot.action or ""
        out.append({"start": start, "end": end, "place": slot.location, "key": k, "kind": "shift",
                    "label": f"your shift at {slot.location}" + (f" ({what})" if what else "")
                             + f", {stamp(start)}–{_clock(end)}"})
    for t in items:
        if not _booked(t):
            continue
        at, end = when.window(t)
        if exact(t):
            end = at + _hours(BOOKED_HOURS)
        if end <= now or at >= until:
            continue
        out.append({"start": at, "end": end, "place": _place(world, who, t), "key": key(t), "kind": "booked",
                    "what": text(t), "when": when.say(t), "exact": exact(t), "label": f"{text(t)} {when.say(t)}"})
    for c in out:
        if c["kind"] == "booked" and not c["exact"]:
            c["loose"] = free_hour(out, max(c["start"], now), c["end"], c["place"]) is not None
    return sorted(out, key=lambda c: c["start"])


def free_hour(busy: List[Dict[str, Any]], start: float, end: float, place: str = "") -> Optional[float]:
    """[start, end) 里最早从什么时候起有 BOOKED_HOURS 的空（在 place 忙着的不碍事）；没有返回 None。
    定死的（班、约了钟点的）才占时间。"""
    need = min(_hours(BOOKED_HOURS), end - start)
    fixed = sorted((c["start"], c["end"]) for c in busy
                   if (c["kind"] == "shift" or c.get("exact")) and not (place and c["place"] == place))
    at = start
    for a, b in fixed:
        if a >= at + need - 1e-6:
            break
        at = max(at, b)
    return at if at + need <= end + 1e-6 else None


def clashes(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """两段时间重叠、又在不同的地方（地方说不准的不算；约的那段里还腾得出空的不算）。"""
    if a.get("loose") or b.get("loose"):
        return False
    return (a["key"] != b["key"] and a["start"] < b["end"] and b["start"] < a["end"]
            and bool(a["place"]) and bool(b["place"]) and a["place"] != b["place"])


def _clash_text(world: Any, who: str, t: Dict[str, Any], shown: List[Dict[str, Any]],
                now: Optional[float], items: List[Dict[str, Any]]) -> str:
    """清单上一条（班或约了几点的）跟别的哪些冲突：清单上的写序号，还没上清单的班写出来。"""
    if now is None or not (is_shift(t) or _booked(t)):
        return ""
    span = _hours(48)
    mine = commitments(world, who, now=float(now), until=float(now) + span, items=items)
    me = next((c for c in mine if c["key"] == key(t)), None)
    if me is None:
        return ""
    nums = {key(x): n for n, x in enumerate(shown, 1)}
    hits = [f"#{nums[c['key']]}" if c["key"] in nums else c["label"] for c in mine if clashes(me, c)]
    return f" — clashes with {', '.join(hits)}" if hits else ""


def schedule_lines(world: Any, who: str, *, now: float, until: Optional[float] = None) -> List[str]:
    """对话里给她看的日程（今天剩下的 + 明天，或者到 until）：一段一行，冲突的标出来。"""
    from routine import day_index, sim_time_of, stamp

    if until is None:
        until = sim_time_of(day_index(now) + 2, 0)
    mine = commitments(world, who, now=now, until=until)
    out = []
    for c in mine:
        head = c["label"] if c["kind"] == "shift" else \
            f"{stamp(c['start']) if c['exact'] else c['when'][:1].upper() + c['when'][1:]}: {c['what']}"
        bad = [x["label"] for x in mine if clashes(c, x)]
        out.append(f"- {head}" + (f" — clashes with {'; '.join(bad)}" if bad else ""))
    return out


def lines(world: Any, who: str, *, now: Optional[float] = None) -> List[str]:
    """决策提示词：清单上的事，带序号；答应别人的写上答应了多久（放不放弃她自己看着办）。"""
    import deps
    import intents

    out = []
    items = load(world, who)
    shown = listed(items)
    owed = intents.helpers(world, who) if any(deps.clue(t) for t in shown) else []
    aside = [f"{n}. {text(t)}" + (f" ({t['aside']['why'][:PROMPT_WHY]})" if t["aside"].get("why") else "")
             for n, t in enumerate(shown, 1) if t.get("aside")]
    for n, t in enumerate(shown, 1):
        if t.get("aside"):
            continue
        label = text(t)
        head = f"{n}. {label[0].upper()}{label[1:]}"
        if is_shift(t):
            tail = f" ({shift_when(t, now)})"
        elif is_chore(t):
            tail = " (your work)" + ("" if doable_now(t) else " — not now: outside your working hours")
        elif is_own(t):
            tail = " (your own idea" + (f": {t['why'][:PROMPT_WHY]}" if t.get("why") else "") + ")"
        elif due_at(t) is not None and not t.get("for"):
            tail = f" ({when_text(t, now)})"
        elif not t.get("for"):
            tail = " (a step you set yourself, so you can get on with another to-do)"
        else:
            age = _age(t.get("since"), now)
            pay = f"; pays {t['pay']} cash" if t.get("pay") else ""
            if t.get("deal"):
                wait = f"; not yet: {t['waiting']}" if t.get("waiting") else ""
                tail = f" (your part of a deal with {t['for']}{', made ' + age if age else ''}{wait})"
            else:
                tail = f" (you promised {t['for']}{' ' + age if age else ''}{pay})"
            if t.get("arrived_t") is not None and t.get("meet"):
                tail += f" — you are there, waiting for {t['meet']}"
            if due_at(t) is not None:
                tail += f" — booked {when_text(t, now)}" + _booked_note(world, who, t, now)
            elif t.get("at_said"):
                tail += f" — they wanted it \"{t['at_said']}\" (no clock time set: judge it yourself)"
        tail += _clash_text(world, who, t, shown, now, items)
        tail += intents.tail(world, who, t, owed)
        if deps.blocked(t):
            tail += f" — waiting on: {deps.wait_lines(world, who, t)}"
            if int(t.get("bridge_fails") or 0) >= deps.MAX_FAILS:
                tail += f" (tried {t['bridge_fails']} ways that fell through)"
        out.append(head + tail)
    if aside:
        more = f"; and {len(aside) - SHOW_ASIDE} more" if len(aside) > SHOW_ASIDE else ""
        out.append(f"Set aside for now: {'; '.join(aside[:SHOW_ASIDE])}{more}")
    if sum(1 for t in shown if is_own(t) and not t.get("aside")) > MAX_WISHES:
        out.append("That is more ideas of your own than you can keep in mind: set one aside.")
    return out


def _booked_note(world: Any, who: str, t: Dict[str, Any], now: Optional[float]) -> str:
    """约了时间的那条现在怎么样：还早 / 先备着 / 备好了等到点交。"""
    if not too_early(t, now):
        return ""
    if prep_goal(t, who) is None:
        return ": not yet, go nearer the time"
    if now is not None and due_at(t) is not None and float(now) < due_at(t) - _hours(PREP_HOURS):
        return ": not yet, get it ready nearer the time"
    if prep_now(world, who, t, now) is None:
        return ": you have it ready, hand it over nearer the time"
    return ": get it ready first (fetch, buy or make it), hand it over nearer the time"


def drop(world: Any, who: str, args: List[Any], *, shown: Optional[List[Dict[str, Any]]] = None,
         why: str = "") -> Tuple[Optional[Dict[str, Any]], str]:
    """决策里的 "Drop to-do"、args=[序号]：她决定不办了，拿掉那条。返回 (拿掉的那条, 拿不掉的原因)。
    序号按 shown（大模型看到的那份清单）算。分内的活不能放下：做到了自己会从清单上下来。"""
    items = load(world, who)
    t = _numbered(shown if shown is not None else listed(items), args)
    if t is None or not any(key(x) == key(t) for x in listed(items)):
        return None, f"no such to-do: {args}"
    if is_chore(t):
        return None, f"{text(t)} is your work: it leaves the list once it is seen to"
    if is_task(t) or is_shift(t) or is_deliver(t):
        # 契约：标成说了不办（dropped），对方看得到；班也不会被日程再记上
        for x in items:
            if key(x) == key(t):
                x["dropped"] = True
                if why:
                    x["dropped_why"] = str(why)[:200]
        save(world, who, items)
        return t, ""
    save(world, who, [x for x in items if key(x) != key(t)])
    return t, ""


# ---------- 对方真要过没有 ----------

def _words(text_: str) -> set:
    return {w for w in re.split(r"[^a-z]+", str(text_ or "").lower()) if len(w) > 1}


def _said_by_name(world: Any, word: str, kind: str, heard: Iterable[str]) -> bool:
    """不用英文玩时，台词里说的是译名（银钥匙）：这类东西的叫法有没有哪个出现在话里。"""
    import game_lang

    if game_lang.current() == "en":
        return False
    rows = world.run_query(f"MATCH (i:Item) WHERE {IS_KIND} RETURN DISTINCT i.name AS n, i.archetype AS a", k=kind) or []
    ids = {word, kind} | {str(r[k]) for r in rows for k in ("n", "a") if r.get(k)}
    names = game_lang.display_names(*ids)
    return any(n in str(line) for line in heard for n in names)


def asked_for(world: Any, me: str, target: str, what: str, heard: Iterable[str]) -> bool:
    """me 要替 target 弄 what：target 挂着这类东西的委托，或者 target 自己说过要它（heard 是他说的原话）。
    只认对方嘴里出现过的东西（单复数都算，也认对到同一个种类上的说法）；自己顺口提的不算。"""
    from goal_planner import _FILLER_WORDS, _word_forms
    from job_board import open_requests

    word = str(what or "").strip().lower().removeprefix("kind:")
    if not target or not word:
        return False
    kind = _kind(world, word)
    # 委托上写的是具体的东西（pie），待办里记的是它的种类（meal）：对到同一个种类上也算
    if any(r.get("poster") == target and (str(r.get("kind") or "").lower() in (kind, word)
                                          or (kind and _kind(world, str(r.get("kind") or "")) == kind))
           for r in open_requests(world, exclude=me)):
        return True
    heard = list(heard)
    if _said_by_name(world, word, kind, heard):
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


# ---------- 别人欠我的（我请人办的事）：进我的决策提示词 ----------

def _deliver_progress(t: Dict[str, Any]) -> str:
    status = t.get("status")
    if status == "dropped":
        why = t.get("dropped_why")
        return "gave up" + (f" ({why})" if why else "")
    if status == "withdrawn":
        return f"taken down ({t['note']})" if t.get("note") else "taken down"
    if t.get("given") or status == "done" or t.get("done"):
        return "brought it" + (f", paid {t['paid']}" if t.get("paid") is not None else "")
    return "not brought yet"


def _task_progress(t: Dict[str, Any]) -> str:
    status = t.get("status")
    if status == "dropped":
        why = t.get("dropped_why")
        return "gave up" + (f" ({why})" if why else "")
    if status == "done" or t.get("done"):
        return "done"
    if t.get("waiting"):
        return f"not yet ({t['waiting']})"  # 约定里后面的一步：等前面的办成
    return "not done yet"


def owed_lines(world: Any, me: str, *, now: Optional[float] = None) -> List[str]:
    """别人欠 me 的（契约里 from = me）：谁答应了什么，办得怎么样（代码记的事实）。"""
    import contracts
    import when

    out = []
    owed = contracts.owed_to(world, me)
    when.refresh(world, owed)
    for t in owed:
        who = t.get("owed_by") or "someone"
        if is_task(t):
            age = _age(t.get("since"), now)
            booked = f" {when_text(t, now)}" if due_at(t) is not None else ""
            what = f"{who} promised to {t.get('text') or goal_key(t['goal'])}{booked}" + (f" ({age})" if age else "")
            out.append(f"- {what} — {_task_progress(t)}")
        elif is_deliver(t):
            age = _age(t.get("since"), now)
            thing = t.get("what") or t.get("kind")
            pay = f", pays {t['pay']}" if t.get("pay") else ""
            if not t.get("owed_by"):
                what = f"On the board: you asked for {thing}{pay}" + (f" ({age})" if age else "")
                progress = _deliver_progress(t) if t.get("status") != "open" else "nobody has taken it yet"
            else:
                pay = f", you pay {t['pay']} cash when you get it" if t.get("pay") else ""
                if t.get("deal"):
                    pay = " (your deal)"
                what = f"{who} promised to get you {thing}{pay}" + (f" ({age})" if age else "")
                progress = _deliver_progress(t)
            out.append(f"- {what} — {progress}")
    return out


# ---------- 了结一份契约：把事实报给内容规则，后果（好感、记忆、群体声望）由规则定 ----------

def settle(world: Any, who: str, todo: Dict[str, Any], outcome: str) -> List[str]:
    """契约了结（outcome = kept / broken / dropped）：问规则 after(contract(...))，效果照常生效。返回规则的 note。
    自己给自己的（杂务、她自己日程上的班）没有对方，不报。"""
    import contracts

    if not (is_task(todo) or is_deliver(todo)) or contracts.is_self(todo):
        return []
    if is_deliver(todo):
        what = str(todo.get("what") or todo.get("kind"))
    else:
        what = str(todo.get("text") or goal_key(todo.get("goal") or {}))
    notes = []
    # 酬劳：办成了才付；弄东西的得是她亲手交过去的（对方自己弄到的不算她的）
    earned = outcome == "kept" and (todo.get("given") or not is_deliver(todo)) and todo.get("paid") is None
    if earned and int(todo.get("pay") or 0) > 0:
        notes.append(_pay(world, str(todo["for"]), who, int(todo["pay"]), todo))
    if todo.get("deal"):  # 约定里的一条：付该付的、轮到下一条，或者整笔作废（deals.py）
        import deals

        if outcome == "kept":  # 说清是拿什么换的：花钱买来的不是人情
            back = deals.in_return(world, str(todo["deal"]), who, str(todo["for"]))
            what += f"; in return {back}" if back else ""
        notes += deals.on_settled(world, who, todo, outcome)
    from rulebook import happen

    if outcome == "kept" and was_late(world, todo):
        outcome = "late"
    got = happen(world, "contract", outcome, who, str(todo["for"]), str(todo.get("type")), what)
    if todo.get("held_up"):
        import excuses

        excuses.settled(world, who, todo, outcome)
    return notes + [str(n) for n in got.get("notes") or [] if n]


def was_late(world: Any, todo: Dict[str, Any]) -> bool:
    """办成的时候过了说好的时间没有（规则 is_late）；约好见面的看几点到的。"""
    if todo.get("late"):
        return True
    import when
    from combat import now as _now
    from rulebook import ask

    win = when.window(todo)
    if win is None:
        return False
    at = float(todo["arrived_t"]) if todo.get("arrived_t") is not None else _now(world)
    return bool(ask(world, "yes", f"is_late({win[1]}, {at})"))


def _pay(world: Any, frm: str, to: str, amount: int, todo: Dict[str, Any]) -> str:
    """说好的酬劳：frm 付给 to 钞票，最多付他手上有的（钱只是转手）。付了多少记在契约上（对方看得到）。"""
    import money

    paid = money.pay(world, frm, to, amount)
    todo["paid"] = paid
    if todo.get("cid"):
        import contracts

        contracts.put(world, to, todo, key=key(todo), status=contracts.closed_status(todo))
    if paid < amount:
        return f"{frm} paid {to} {paid} of the {amount} cash agreed (that is all {frm} had)"
    return f"{frm} paid {to} {paid} cash"
