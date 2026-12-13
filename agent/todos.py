"""
待办：NPC 手上该办的事，记在自己身上，直到办成或者明确放弃。四种：
  答应别人的（deliver）：替他弄一样东西交给他（for / kind）——对话里答应的，或接下的委托板上的委托（带酬劳 pay）
  答应别人的事（task）：替他做一件事，任何决策能选的目标（去哪、读什么、照料地、用什么……）（for / goal）
  分内的杂务（chore）：职业在乎的事没做到（储物处没饭、地要照料），由内容规则 chore/2 列出来
  日程上的班（shift）：几点到几点该在哪儿（Person.routine 的一段），可以写是对谁的约定（for）；
    去不去、晚不晚由她定（也能 Drop 说不去），代码只记几点到的、没去的
  碰上了再办（meet）：被动的优先级——要找某个人（托他办事）或某样东西才办得了的事，不专门跑去找，
    等那个人 / 那样东西来到身边（on_meet 记 met）才排进候选、推触发器；找人说的话提前写好（game_loop）。
    清单上照样列着（写明在等谁），她想主动去也能 "Do to-do"
清单不排轻重：先办哪件、要不要先顾自己，由大模型决策时看着清单自己定（"Do to-do" + 序号）。
放不放弃也由它定（"Drop to-do" + 序号，说为什么）：代码不设期限，清单上写着每件答应了多久。

大模型一拍只选一个目标，选了小步骤（先去 Cottage、先拿豆子）时大目标只在它脑子里；
记忆被挤掉、想岔了就忘了。待办是代码记着的那份：

  add         决定去办（选了 Fulfil request）或对话里答应了（promise）：记一条，同一件不重复；
              委托板上他正好挂着这类委托（还没人接），就是接下那张（带酬劳）
  on_give     交东西时直接核销（job_board.on_give 里调；交给挂委托的人也算接下了那张）
  task_goal   对话里答应的「do what」换成决策目标（查得到这个动作、地方、东西才算）
  add_task    对话里答应了做一件事（will_do）：记一条 task
  on_action   做成一个动作时核销对得上的 task（走到了那里、读了那本书……）
  memory_note 办成 / 放下时记进记忆的那句话
  review      每次做决定前过一遍：办成的拿掉，交给调用方写记忆 / 日志
  candidates  还没办的，当候选目标排进去：大模型这拍没选它，代码兜底也会接着办
  lines       决策提示词里的一段
  asked_for   Fulfil request 点名的东西对方真要过没有（委托板上挂着，或他自己说过）
  sync_chores 按规则这一刻列出的杂务更新：新的记上，不再列出的算办成
  sync_shifts 日程上的班：开工前一个钟头记上，人到了岗算到了，收工时拿掉（没去的记一笔）
  pick        决策里的 "Do to-do"（args = 清单上的序号）换成那条的目标
  add_meet    记一条碰上了再办的（meet）
  on_meet     她身边这一刻有谁 / 有什么：碰上的标 met（走开了又摘掉），返回刚碰上的
  drop        决策里的 "Drop to-do"：大模型决定不办了，拿掉那条（分内的活不能放下）

存放：deliver / task / shift 是两个人之间的契约，存在图里（:Contract，contracts.py），请她办事的人也看得到
（owed_lines：谁答应了什么、几点到岗、几点走的、没来、说了不来）；杂务存在 Person.todos。
委托板（job_board.py）上的委托也是 deliver 契约，只是还没人接（to 为空）。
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


def is_meet(todo: Dict[str, Any]) -> bool:
    """碰上了再办：等 meet（一个人，或一样东西 / 一类东西）来到身边。"""
    return todo.get("type") == "meet"


def is_deliver(todo: Dict[str, Any]) -> bool:
    """给人弄一样东西（旧存档里没写 type 的也是）。"""
    return todo.get("type") == "deliver" or (not todo.get("type") and bool(todo.get("for") and todo.get("kind")))


def listed(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """清单上给她看、按序号点的那些：到了岗 / 说了不去的班不再列（留着只为到点收尾）。"""
    return [t for t in items if not (is_shift(t) and (t.get("arrived") or t.get("dropped")))]


def goal_key(goal: Dict[str, Any]) -> str:
    """一个目标认作同一件事的写法：目标 | 对象 | 参数（不分大小写）。"""
    args = ",".join(str(a) for a in goal.get("args") or [])
    return f"{goal.get('goal')}|{goal.get('target_entity') or ''}|{args}".lower()


def key(todo: Dict[str, Any]) -> str:
    if is_chore(todo):
        return f"chore|{todo.get('key')}"
    if is_task(todo):
        tail = f"|{todo['deal']}#{todo.get('term')}" if todo.get("deal") else ""
        return f"task|{todo.get('for')}|{goal_key(todo['goal'])}{tail}"
    if is_shift(todo):
        return f"shift|{todo.get('key')}"
    if is_meet(todo):
        return f"meet|{todo.get('key')}"
    if todo.get("deal"):  # 约定里的一条：跟别的答应分开算（同一样东西可以是两笔约定）
        return f"{todo.get('for')}|{todo.get('kind')}|{todo['deal']}#{todo.get('term')}"
    return f"{todo.get('for')}|{todo.get('kind')}"


def text(todo: Dict[str, Any]) -> str:
    if is_chore(todo):
        return str(todo.get("text") or todo.get("key"))
    if is_task(todo):
        return f"{todo.get('text') or goal_key(todo['goal'])} for {todo.get('for')}"
    if is_shift(todo):
        return str(todo.get("text") or f"be at {todo.get('location')}")
    if is_meet(todo):
        return str(todo.get("text") or f"see {todo.get('meet')}")
    return f"get {todo.get('what') or todo.get('kind')} for {todo.get('for')}"


def memory_note(todo: Dict[str, Any], *, done: bool, why: str = "") -> str:
    """办成 / 放下一条答应别人的事时，记进自己记忆的那句话（放下时带上她说的理由）。"""
    who = todo.get("for")
    if is_shift(todo):
        what = f" to {todo['activity']}" if todo.get("activity") else ""
        to = f" as I told {who} I would" if who else ""
        line = (f"I was at {todo.get('location')}{what}{to}." if done
                else f"I didn't go to {todo.get('location')}{what}{to}.")
    elif is_task(todo):
        what = todo.get("text") or goal_key(todo["goal"])
        line = f"I did what I told {who} I would: {what}." if done else f"I gave up on what I told {who} I would do: {what}."
    elif is_meet(todo):
        what = text(todo)
        line = f"I got to {what} when I ran into {todo.get('meet')}." if done else f"I gave up on: {what}."
    else:
        what = todo.get("what") or todo.get("kind")
        line = f"I got {who} the {what} I said I would." if done else f"I gave up on getting {who} the {what} I said I would."
    why = str(why or "").strip().rstrip(".")
    return f"{line[:-1]}, because {why}." if why and not done else line


def _valid(t: Any) -> bool:
    return isinstance(t, dict) and bool(
        (is_deliver(t) and t.get("for") and t.get("kind"))
        or (is_chore(t) and t.get("key") and isinstance(t.get("goal"), dict))
        or (is_task(t) and t.get("for") and isinstance(t.get("goal"), dict))
        or (is_shift(t) and t.get("key") and t.get("location") and isinstance(t.get("goal"), dict))
        or (is_meet(t) and t.get("key") and t.get("meet") and isinstance(t.get("goal"), dict)))


def _own(world: Any, who: str) -> List[Dict[str, Any]]:
    """记在她自己身上的（弄东西的 promise、杂务；旧存档里的 task / shift 也在这儿，下次写回时搬进契约）。"""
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
    """她的待办：自己身上记的，加上还欠着别人的契约（contracts.py），按记下的先后。"""
    import contracts

    own = _own(world, who)
    have = {t.get("cid") for t in own if t.get("cid")}
    owed = [t for t in contracts.open_for(world, who) if _valid(t) and t.get("cid") not in have]
    for t in owed:
        t.pop("status", None)
    return sorted(own + owed, key=lambda t: float(t.get("since") or 0))


def save(world: Any, who: str, items: List[Dict[str, Any]]) -> None:
    """写回：task / shift 写进契约（双方都看得到），其余记在她身上。
    清单上没了的契约就此了结：办成的 done，没去的班 broken（说了不办的早已是 dropped）。"""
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
                    v=json.dumps(own[-MAX_TODOS:], ensure_ascii=False))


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
    todo = {"type": "deliver", "for": for_whom, "kind": kind, "what": what, "why": str(why or "")[:200],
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
    from job_board import offer_for

    offer = None if todo.get("deal") else offer_for(world, for_whom, kind)
    if offer is not None:  # 他在委托板上正好挂着这个：接下那张（酬劳照旧）
        offer.update({"what": what, "taken_t": float(now)})
        if why:
            offer.setdefault("why", str(why)[:200])
        todo = offer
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


def add_task(world: Any, who: str, for_whom: str, goal: Dict[str, Any], *, now: float, text_: str = "",
             why: str = "", source: str = "promise",
             extra: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """记一条「替 for_whom 做 goal」（goal 是决策用的目标：goal / target_entity / args）。
    已经记着就不再记。目标对不对（有没有这个地方、这个动作）由调用方先查。返回新记的那条。
    extra 同 add（约定里的一条）。"""
    for_whom = str(for_whom or "").strip()
    if not for_whom or for_whom == who or not isinstance(goal, dict) or not goal.get("goal"):
        return None
    goal = {k: goal[k] for k in ("goal", "target_entity", "args") if goal.get(k)}
    todo = {"type": "task", "for": for_whom, "goal": goal, "text": str(text_ or "").strip()[:80],
            "why": str(why or "")[:200], "since": float(now), "source": source}
    todo.update(extra or {})
    items = load(world, who)
    if any(key(t) == key(todo) for t in items):
        return None
    items.append(todo)
    save(world, who, items)
    return todo


# ---------- 对话里答应做的事（will_do）→ 决策目标 ----------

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


def task_goal(world: Any, who: str, do: str, what: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """对话里答应的「do what」（read letter / go old ruin）换成决策目标。
    返回 (目标, 给人看的说法)；对不上（没有这个动作、地方、东西）返回 (None, 原因)。"""
    from content import get_content
    from goal_terms import auto_param, performable_actions

    do = re.sub(r"\s+", " ", str(do or "").strip().lower())
    what = str(what or "").strip()
    if not do:
        return None, "nothing to do"
    content = get_content()
    if do in _GO_WORDS or content.capability_of(do) == "travel":
        place = resolve_name(world, "Location", what)
        if not place:
            return None, f"no such place: {what!r}"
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
    # 其余目标（用东西、跟人打交道……）：动作里点到了目标对象和参数
    return bool(target) and target in got and all(a in got for a in want)


def on_action(world: Any, who: str, action: str, args: Iterable[Any], *, capability: str = "") -> List[Dict[str, Any]]:
    """who 做成了 action(args)：对得上的 task 记成办成（下次 review 时拿掉）。"""
    items = load(world, who)
    args = [str(a) for a in args or []]
    done = []
    for t in items:
        if (is_task(t) or is_meet(t)) and not t.get("done") and _matches(t["goal"], str(action or ""), args, capability):
            t["done"] = True
            done.append(t)
    if done:
        save(world, who, items)
    return done


def review(world: Any, who: str) -> List[Dict[str, Any]]:
    """过一遍：返回办成的，从待办里拿掉。办成由代码判定：
    task 做成了那个动作（on_action 记的）；弄东西的交过去了（on_give 记的），或者对方手上那类东西比记下时多了。
    没办成的一直留着，放不放弃由大模型决定（drop）。"""
    items = load(world, who)
    if not items:
        return []
    keep, done = [], []
    for t in items:
        if is_chore(t):
            keep.append(t)  # 杂务由 sync_chores 管
        elif is_task(t) or is_meet(t):
            (done if t.get("done") else keep).append(t)
        elif t.get("given") or _held(world, t["for"], t["kind"]) > int(t.get("had") or 0):
            t["done"] = True
            done.append(t)
        else:
            keep.append(t)
    if done:
        save(world, who, keep)
    return done


def sync_chores(world: Any, who: str, chores: List[Dict[str, Any]], *, now: float) -> List[Dict[str, Any]]:
    """规则这一刻列出的杂务（[{key, text, goal, now}]）：新的记上，已有的更新（能不能现在做、目标），
    不再列出的拿掉（做到了）。返回做到了的那些。"""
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
                     "now": bool(c.get("now", True)), "since": float(now), "source": "chore"})
        changed = True
    if changed:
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
    start, end = float(todo["start_t"]), float(todo["end_t"])
    out = f"{_clock(start)}–{_clock(end)}"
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
            "location": slot.location, "activity": what, "for": str(getattr(slot, "for_whom", "") or ""),
            "pay": int(getattr(slot, "pay", 0) or 0),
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
    if is_chore(todo) or is_task(todo) or is_shift(todo) or is_meet(todo):
        return dict(todo["goal"])
    return {"goal": GOAL, "target_entity": todo["for"], "args": [todo["kind"]]}


def doable_now(todo: Dict[str, Any]) -> bool:
    if todo.get("waiting"):
        return False  # 约定里还没轮到的一条（对方那几条先办）
    if is_task(todo):
        return not todo.get("done")
    if is_shift(todo):
        return not (todo.get("arrived") or todo.get("dropped"))
    if is_meet(todo):
        return bool(todo.get("met")) and not todo.get("done")  # 被动：碰上了才办，平常不进候选
    return not is_chore(todo) or bool(todo.get("now", True))


def candidates(world: Any, who: str) -> List[Dict[str, Any]]:
    """现在能办的待办当候选目标（按记下的先后）。大模型这拍选了别的、而那件办不成时，代码兜底接着办清单上的事。"""
    items = [t for t in load(world, who) if doable_now(t)]
    out = []
    for t in items:
        if is_chore(t) or is_shift(t):
            why = f"To do: {text(t)}"
        elif is_meet(t):
            why = f"{t['meet']} is right here: {text(t)}" + (f" ({t['why']})" if t.get("why") else "")
        else:
            why = f"I said I'd {text(t)}" + (f" ({t['why']})" if t.get("why") else "")
        out.append(dict(goal_of(t), reason=why[:240], confidence=0.9, source="todo", todo_key=key(t)))
    return out


def add_meet(world: Any, who: str, meet: str, goal: Dict[str, Any], *, now: float, text_: str = "",
             why: str = "", topic: str = "", thing: bool = False) -> Optional[Dict[str, Any]]:
    """记一条碰上了再办的：等 meet（人名；thing=True 时是东西的名字 / 类别）来到身边再办 goal。
    同一件（同一个人、同一个目标）已经记着就不再记。topic：碰上时要跟他说的事（提前写台词用）。返回新记的那条。"""
    meet = str(meet or "").strip()
    if not meet or meet == who or not isinstance(goal, dict) or not goal.get("goal"):
        return None
    todo = {"type": "meet", "key": f"{meet}|{goal_key(goal)}".lower(), "meet": meet,
            "meet_type": "thing" if thing else "person", "goal": dict(goal),
            "text": str(text_ or "")[:160] or f"{goal.get('goal')} ({meet})", "why": str(why or "")[:200],
            "topic": str(topic or text_ or "")[:240], "since": float(now)}
    items = load(world, who)
    if any(key(t) == key(todo) for t in items):
        return None
    items.append(todo)
    save(world, who, items)
    return todo


def _present(t: Dict[str, Any], people: Iterable[str], things: Iterable[str]) -> bool:
    want = str(t.get("meet") or "").lower()
    if t.get("meet_type") == "thing":
        return want in {str(x).lower() for x in things}
    return want in {str(x).lower() for x in people}


def on_meet(world: Any, who: str, people: Iterable[str], things: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """她身边这一刻的人（名字）和东西（名字、类别都算）：等着的那个来了就标 met（排进候选），
    走开了摘掉（不追着跑：被动的就是被动的）。返回刚碰上的那些。"""
    people, things = list(people or []), list(things or [])
    items = load(world, who)
    met, changed = [], False
    for t in items:
        if not is_meet(t) or t.get("done"):
            continue
        here = _present(t, people, things)
        if here and not t.get("met"):
            t["met"] = True
            met.append(t)
            changed = True
        elif not here and t.get("met"):
            t["met"] = False
            changed = True
    if changed:
        save(world, who, items)
    return met


def meets(world: Any, who: str) -> List[Dict[str, Any]]:
    """还在等着碰上的（没办成的）。"""
    return [t for t in load(world, who) if is_meet(t) and not t.get("done")]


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
    t = _numbered(shown if shown is not None else listed(load(world, who)), args)
    if t is None or not any(key(x) == key(t) for x in listed(load(world, who))) or t.get("waiting"):
        return None
    return dict(goal_of(t), todo_key=key(t), reason=f"To do: {text(t)}")


def _age(since: Any, now: Optional[float]) -> str:
    """答应了多久（模拟时间）：just now / 3 hours ago / 2 days ago。"""
    if since is None or now is None:
        return ""
    hours = max(0.0, float(now) - float(since)) / _hours(1)
    if hours < 1:
        return "just now"
    if hours < 24:
        n = int(hours)
        return f"{n} hour{'s' if n > 1 else ''} ago"
    n = int(hours // 24)
    return f"{n} day{'s' if n > 1 else ''} ago"


def lines(world: Any, who: str, *, now: Optional[float] = None) -> List[str]:
    """决策提示词：清单上的事，带序号；答应别人的写上答应了多久（放不放弃她自己看着办）。"""
    out = []
    for n, t in enumerate(listed(load(world, who)), 1):
        label = text(t)
        head = f"{n}. {label[0].upper()}{label[1:]}"
        if is_shift(t):
            tail = (f" ({shift_when(t, now)}" + (f"; you told {t['for']} you'd be there" if t.get("for") else "")
                    + (f"; pays {t["pay"]} cash" if t.get("pay") else "") + ")")
        elif is_chore(t):
            tail = " (your work)" + ("" if doable_now(t) else " — not now: outside your working hours")
        elif is_meet(t):
            age = _age(t.get("since"), now)
            when = (f"{t['meet']} is here now" if t.get("met")
                    else f"when you next run into {t['meet']}; no need to go looking")
            tail = f" ({when}{', noted ' + age if age else ''})"
        else:
            age = _age(t.get("since"), now)
            pay = f"; pays {t['pay']} cash" if t.get("pay") else ""
            if t.get("deal"):
                wait = f"; not yet: {t['waiting']}" if t.get("waiting") else ""
                tail = f" (your part of a deal with {t['for']}{', ' + age if age else ''}{wait})"
            else:
                tail = f" (you promised {t['for']}{', ' + age if age else ''}{pay})"
        out.append(head + tail)
    return out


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


# ---------- 别人欠我的（我请人办的事、雇的人的班）：进我的决策提示词 ----------

def _ended_text(t: Dict[str, Any]) -> str:
    when = f" at {_clock(float(t['ended_t']))}" if t.get("ended_t") is not None else ""
    if t.get("ended_by") and t.get("ended_by") == t.get("for"):
        return f"you let them go{when}: they no longer work for you"
    return f"they quit{when}: they no longer work for you"


def _shift_progress(t: Dict[str, Any], now: Optional[float]) -> str:
    status = t.get("status")
    if status == "ended":
        return _ended_text(t)
    if status == "dropped":
        why = t.get("dropped_why")
        return "said they would not come" + (f" ({why})" if why else "")
    if status == "broken":
        return "never came"
    if not t.get("arrived"):
        if now is not None and now < float(t["start_t"]):
            return "not due yet"
        return "not there yet"
    out = f"came {_clock(float(t['arrived_t']))} ({lateness(t)})"
    if t.get("paid") is not None:
        out += f", paid {t['paid']}"
    for what, at in t.get("log") or []:
        out += f", {what} {_clock(float(at))}"
    if t.get("away_t") is not None and status == "open":
        out += " — away from the post right now"
    elif t.get("away_h"):
        out += f" — away {float(t['away_h']):g} h in all"
    return out + ("" if status == "open" else "; shift over")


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
    return "not done yet"


def owed_lines(world: Any, me: str, *, now: Optional[float] = None) -> List[str]:
    """别人欠 me 的（契约里 from = me）：谁答应了什么 / 该来上班，办得怎么样（代码记的事实）。"""
    import contracts

    out = []
    for t in contracts.owed_to(world, me):
        who = t.get("owed_by") or "someone"
        if is_shift(t):
            pay = f", pays {t['pay']}" if t.get("pay") else ""
            what = f"{who}: {t.get('text') or 'be at ' + str(t.get('location'))} ({shift_when(t, None)}{pay})"
            out.append(f"- {what} — {_shift_progress(t, now)}")
        elif is_task(t):
            age = _age(t.get("since"), now)
            what = f"{who} promised to {t.get('text') or goal_key(t['goal'])}" + (f" ({age})" if age else "")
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
    没有对方（自己的日程安排）的不报。"""
    if not (is_task(todo) or is_shift(todo) or is_deliver(todo)) or not todo.get("for"):
        return []
    late = 0.0
    if is_shift(todo) and todo.get("arrived_t") is not None:
        late = max(0.0, (float(todo["arrived_t"]) - float(todo["start_t"])) / _hours(1))
    away = float(todo.get("away_h") or 0) if is_shift(todo) else 0.0
    if is_deliver(todo):
        what = str(todo.get("what") or todo.get("kind"))
    else:
        what = str(todo.get("text") or goal_key(todo.get("goal") or {}))
    notes = []
    # 酬劳 / 工钱：办成了才付；弄东西的得是她亲手交过去的（对方自己弄到的不算她的）
    earned = outcome == "kept" and (todo.get("given") or not is_deliver(todo)) and todo.get("paid") is None
    if earned and int(todo.get("pay") or 0) > 0:
        notes.append(_pay(world, str(todo["for"]), who, int(todo["pay"]), todo))
    if todo.get("deal"):  # 约定里的一条：付该付的、轮到下一条，或者整笔作废（deals.py）
        import deals

        notes += deals.on_settled(world, who, todo, outcome)
    from rulebook import happen

    got = happen(world, "contract", outcome, who, str(todo["for"]), str(todo.get("type")),
                 round(late, 2), round(away, 2), what)
    return notes + [str(n) for n in got.get("notes") or [] if n]


def _pay(world: Any, frm: str, to: str, amount: int, todo: Dict[str, Any]) -> str:
    """说好的工钱：frm 付给 to 钞票，最多付他手上有的（钱只是转手）。付了多少记在契约上（对方看得到）。"""
    import money

    paid = money.pay(world, frm, to, amount)
    todo["paid"] = paid
    if todo.get("cid"):
        import contracts

        contracts.put(world, to, todo, key=key(todo), status=contracts.closed_status(todo))
    if paid < amount:
        return f"{frm} paid {to} {paid} of the {amount} cash agreed (that is all {frm} had)"
    return f"{frm} paid {to} {paid} cash"


# ---------- 不干了 / 辞掉：结束一份雇佣（给某人干活的那几份长期约定，arrangements.py） ----------

END_WORK = "End arrangement"


def workers_of(world: Any, me: str) -> List[str]:
    """谁有给 me 干活的长期约定（me 雇着的人）。"""
    import arrangements

    return arrangements.workers_of(world, me)


def end_arrangement(world: Any, me: str, other: str, *, now: Optional[float] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """me 结束和 other 之间的雇佣：other 有给 me 干活的约定 → me 辞掉 other；
    me 有给 other 干活的约定 → me 不干了。那几份约定结束（ended，日程镜像跟着改），还没上完的班作废（ended）。
    返回 ({debtor, owner, by, fired, work}, "") 或 (None, 为什么不行)。"""
    import arrangements
    import contracts

    other = str(other or "").strip()
    if not other or other == me:
        return None, "name who you stop working with"
    for debtor, owner in ((other, me), (me, other)):
        ended = [a for a in arrangements.of(world, debtor) if str(a.get("for") or "").strip().lower() == owner.lower()]
        if ended:
            break
    else:
        return None, f"you have no work arrangement with {other}"
    arrangements.end(world, debtor, ended, by=me, now=now)
    for t in load(world, debtor):
        if is_shift(t) and str(t.get("for") or "").lower() == owner.lower():
            t["ended"], t["ended_by"] = True, me
            if now is not None:
                t["ended_t"] = float(now)
            contracts.put(world, debtor, t, key=key(t), status="ended")
    work = ", ".join(sorted({str(s.get("activity") or s.get("action") or "work") + " at " + str(s.get("location"))
                             for s in ended}))
    return {"debtor": debtor, "owner": owner, "by": me, "fired": me == owner, "work": work}, ""


def announce_end(world: Any, info: Dict[str, Any], why: str = "") -> List[str]:
    """雇佣结束了：问规则 after(arrangement_ended(By, Debtor, Owner, Work, Why))（好感、双方记住）。返回 note。"""
    from rulebook import happen

    got = happen(world, "arrangement_ended", info["by"], info["debtor"], info["owner"], info["work"],
                 str(why or "").strip().rstrip("."))
    return [str(n) for n in got.get("notes") or [] if n]
