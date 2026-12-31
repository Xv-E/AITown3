"""
打算：自己决定要做、眼下却做不完的事。不另外存：就是待办清单上的一条（todos.py，自己的念头 own = True，
或者答应别人的那条本身），在等什么记在它的 blocked_by 里（deps.py），等到了再展开成计划：

  clue    缺线索（不知道东西在哪、还缺一步……）：每次做决定前重新规划一遍，做得成了就接着做
  leg     要先去远处看看：走到了再把剩下的展开成下一段（被打断了就从眼下的地方重新展开）
  deal    在等一笔约定办完；todo 在等自己先补的一步：等到了 deps.sweep 叫醒她

  ensure  把一个目标记成清单上的一条（已经在清单上就是那条）
  park    大模型选的目标规划不出来：记下来，连同卡在哪（规划器的原话，如 "as far as you know"）
  resume  每次做决定前把能展开的重新规划一遍：能做了就接着做；已经成了就划掉；还不行就更新卡在哪
  load    还卡着的那些（对话、界面、碰见用）

不会过期：不想管了由她自己先放下（todos.set_aside）或放弃（todos.drop）。
防打转：到过一处、情况一点没变（sign）又要去那里，就不再自动接着做，告诉她，让她自己定。

托人帮忙：卡在一样东西上（目标就是要它，或缺口是不知道在哪 / 不会做），可以选 Ask for help 托人给她弄来，
就是一份 deliver 契约（contracts.py）：当面问某人（他答应了就是对话里的 promise），或挂上委托板。
谁答应了什么每次从契约里查（waiting_on）；东西交到她手上，下次重新规划就做得成了。

内容无关：任何目标都可以记，判断能不能做、做没做成全交给 goal_feasibility.assess_goal。
旧存档里记在 Person.intents 上的由 migrate 搬进待办。
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

MISSING_CHARS = 400  # 卡在哪（规划失败原因）存多长；开头是没读的东西和说明，后面的 PDDL 错误先被截
SKIP_GOALS = frozenset({"", "Gain information"})  # 去找人聊不算打算：聊天本身就是找线索
# 这些来源的目标自己会再冒出来（饿了、到点了、东西着火了）：不记成念头
PASSING = frozenset({"survival", "routine", "social_interrupt", "shop", "item_script", "fire_emergency",
                     "ephemeral_action"})


def text(intent: Dict[str, Any], *, decision_words: bool = False) -> str:
    """打算的说法。decision_words：进决策提示词时用她选目标时的词（Collect item → Get）。"""
    g = intent.get("goal_data") or {}
    if decision_words:
        from decision_goals import phrase

        return phrase(g)
    out = str(g.get("goal") or "?")
    if g.get("target_entity"):
        out += f" -> {g['target_entity']}"
    if g.get("args"):
        out += f" ({', '.join(str(a) for a in g['args'])})"
    return out


def _view(todo: Dict[str, Any]) -> Dict[str, Any]:
    """清单上的一条 → 打算的样子：{goal_data（带 todo_key）, key, why, missing, gaps, blocked_by}。"""
    import deps
    import todos

    c = deps.clue(todo) or {}
    k = todos.key(todo)
    return {"goal_data": dict(todos.goal_of(todo), todo_key=k), "key": k, "why": str(todo.get("why") or "")[:todos.PROMPT_WHY],
            "missing": str(c.get("missing") or ""), "gaps": list(c.get("gaps") or []),
            "since": todo.get("since"), "blocked_by": list(todo.get("blocked_by") or [])}


def _kept(goal: Dict[str, Any]) -> bool:
    """值不值得记：随便找人聊不算，有话要说才记（顺着线索去打听的是别的事的一步，也不记；大目标里定的要记）；没写对象的目标（"Use item" 没说用什么）不是缺线索，是本来就办不了。"""
    from goal_terms import missing_target

    if goal.get("goal") == "Gain information" and goal.get("target_entity") and goal.get("topic"):
        return goal.get("source") == "ambition" or (not goal.get("about") and goal.get("source") != "story")
    return str(goal.get("goal") or "") not in SKIP_GOALS and not missing_target(goal)


def load(world: Any, who: str) -> List[Dict[str, Any]]:
    """还卡着的：缺线索的，和自己的念头里在等别的事的。先放下的、正往那儿走的不算。"""
    import deps
    import todos

    return [_view(t) for t in todos.load(world, who)
            if not t.get("aside") and (deps.clue(t) or (todos.is_own(t) and deps.blocked(t)))]


def aside(world: Any, who: str) -> List[Dict[str, Any]]:
    """先放下的那些。"""
    import todos

    return [dict(_view(t), aside=dict(t["aside"])) for t in todos.load(world, who) if t.get("aside")]


def reminders(world: Any, who: str, here: Optional[str]) -> List[Tuple[Dict[str, Any], str]]:
    """先放下的事里，眼下有了相关的由头的：[(那件, 由头)]。同一个由头只提一次；提过的排到放下的最前面。
    由头：人就在它说的那个地方 / 要找的人在这里；又知道了哪里有它缺的那样东西。"""
    import todos

    items = todos.load(world, who)
    out: List[Tuple[Dict[str, Any], str]] = []
    changed = False
    for t in items:
        a = t.get("aside")
        if not a:
            continue
        it, why = _view(t), ""
        near = [str(it["goal_data"].get("target_entity") or "")] + [
            p for g in it["gaps"] if g.get("kind") in ("reach", "explore", "again")
            for p in str(g.get("what") or "").split(", ")]
        if here and here in near:
            why = f"you are at {here}"
        elif here and near[0] and world.run_query(
                "MATCH (p:Person {name: $n})-[:LOCATED_AT]->(:Location {name: $l}) RETURN 1 AS x", n=near[0], l=here):
            why = f"{near[0]} is here"
        kinds = wants(world, it)
        known = sorted({str(r["i"]) for r in world.run_query(
            "MATCH (:Person {name: $n})-[r:KNOWS]->(i:Item) WHERE (toLower(coalesce(i.item_kind, '')) IN $ks "
            "OR toLower(coalesce(i.archetype, '')) IN $ks) AND (coalesce(r.loc, '') <> '' OR coalesce(r.holder, '') <> '') "
            "RETURN i.name AS i", n=who, ks=kinds) or [] if r.get("i")}) if kinds else []
        fresh = [i for i in known if i not in a.get("knew", known)]  # 第一次看：放下时就知道的不算
        if a.get("knew") != known:
            a["knew"] = known
            changed = True
        if not why and fresh:
            why = f"you now know of {fresh[0]}"
        if why and a.get("told") != why:
            a["told"] = why
            a["t"] = max([float((x.get("aside") or {}).get("t") or 0) for x in items]) + 1  # 排到最前
            changed = True
            out.append((it, why))
    if changed:
        todos.save(world, who, items)
    return out


def find(world: Any, who: str, goal: Dict[str, Any]) -> str:
    """这个目标是清单上的哪一条（没有就是 ""）：记着 todo_key 的按它，其余按同一件事。"""
    import todos

    items = todos.load(world, who)
    k = str(goal.get("todo_key") or "")
    if k and any(todos.key(t) == k for t in items):
        return k
    if not goal.get("goal"):
        return ""
    want = todos.own_key(goal)
    hit = next((t for t in items if todos.is_own(t) and todos.key(t) == want), None)
    if hit is None and todos.wanted_thing(goal):  # 同一样东西换了个写法（BronzeSphere / kind:bronze_sphere）
        import refer

        hit = next((t for t in items if todos.is_own(t) and not t.get("done") and refer.same(
            world, todos.wanted_thing(t["goal"]), todos.wanted_thing(goal))), None)
    if hit is None:
        same = todos.goal_key(goal)
        hit = next((t for t in items if t.get("for") and t.get("source") != "leg" and not t.get("waiting")
                    and todos.goal_key(todos.goal_of(t)) == same), None)
    return todos.key(hit) if hit else ""


def ensure(world: Any, who: str, goal: Dict[str, Any], *, now: float, when_free: bool = False) -> str:
    """把 goal 记成清单上的一条（已经在就用那条），返回它的 key；不该记的返回 ""。
    念头太多（MAX_WISHES 的两倍）：最久的那件替她先放下，不丢。when_free：没有急事、没有答应别人的事要办时才接着做。"""
    import deps
    import todos

    k = find(world, who, goal)
    if k:
        return k
    if not _kept(goal) or str(goal.get("source") or "") in PASSING:
        return ""
    import sales

    if sales.gone(world, who, goal):
        return ""  # 要卖的那件早卖掉了，不会再有：不记，记了也永远办不成
    mine = [t for t in todos.load(world, who) if todos.is_own(t) and not t.get("aside")]
    if len(mine) >= 2 * todos.MAX_WISHES:
        old = next((t for t in mine if not deps.blocked(t)), mine[0])
        todos.put_aside(world, who, todos.key(old), now=now, why="too much on your mind")
    import purpose

    aim = purpose.aim_of(world, who, goal, todos.load(world, who))  # 为了哪件卡住的事：那边不卡了，这件就不用办了
    t = todos.add_self_task(world, who, goal, now=now, why=str(goal.get("reason") or ""),
                            extra={"own": True, "source": "own", **({"so_that": aim} if aim else {}),
                                   **({"when_free": True} if when_free else {})})
    return todos.key(t) if t else ""


def _set_clue(world: Any, who: str, todo_key: str, missing: str, gaps: Optional[List[Dict[str, Any]]],
              mark: Optional[str] = None) -> bool:
    """记上（或更新）卡在哪。返回是不是刚卡住的。"""
    import deps
    import todos

    items = todos.load(world, who)
    t = next((x for x in items if todos.key(x) == todo_key), None)
    if t is None:
        return False
    old = deps.clue(t)
    new = {"kind": deps.CLUE, "clue": (old or {}).get("clue", "") if mark is None else mark,
           "missing": str(missing or "")[:MISSING_CHARS], "gaps": list(gaps or [])}
    if old == new:
        return False
    deps.without(t, deps.CLUE)
    t.setdefault("blocked_by", []).append(new)
    todos.save(world, who, items)
    return old is None


def park(world: Any, who: str, goal_data: Dict[str, Any], *, missing: str, now: float,
         gaps: Optional[List[Dict[str, Any]]] = None, mark: str = "") -> bool:
    """记下一件做不成的打算（同一件就更新卡在哪）。返回是不是刚卡住的。
    gaps：缺的那几环的结构化版本（goal_planner.PlanResult.gaps），界面和对话用。"""
    if not _kept(goal_data):
        return False
    k = ensure(world, who, goal_data, now=now)
    return bool(k) and _set_clue(world, who, k, missing, gaps, mark)


def new_leads(world: Any, who: str, mark: str) -> List[Dict[str, Any]]:
    """还卡着、而她从上次想这件事以来又知道了新东西（knowledge.mark 变了）的打算。
    返回它们（已经把指纹记成现在的：同一批线索只提醒一次）。"""
    import deps
    import todos

    if not mark:
        return []
    items = todos.load(world, who)
    out = []
    for t in items:
        c = None if t.get("aside") else deps.clue(t)
        if c and c.get("clue") != mark:
            c["clue"] = mark
            out.append(_view(t))
    if out:
        todos.save(world, who, items)
    return out


def take_up(world: Any, who: str, todo_key: str, *, whole: bool = False) -> None:
    """接着做了：不再算卡着的（还在清单上，办完了才划掉）。
    whole：剩下的整件事都排出来了，不是又要去远处看看：之前去过哪里也不用再记着防打转。"""
    import deps
    import todos

    items = todos.load(world, who)
    t = next((x for x in items if todos.key(x) == todo_key), None)
    if t is not None and (deps.clue(t) or (whole and (t.get("tried") or t.get("outline")))):
        deps.without(t, deps.CLUE)
        if whole:
            t.pop("tried", None)
            t.pop("outline", None)
        todos.save(world, who, items)


def finish(world: Any, who: str, goal: Dict[str, Any]) -> bool:
    """这件事办完了：同一件的念头划掉（记成 done，下次 todos.review 了结）；答应别人的由代码按结果核销，只是不再算卡着。"""
    import todos

    keys = {str(goal.get("todo_key") or ""), todos.own_key(goal)}
    hit = False
    for t in todos.load(world, who):
        if todos.key(t) not in keys:
            continue
        if todos.is_own(t):
            hit = todos.mark_done(world, who, todos.key(t)) or hit
        else:
            take_up(world, who, todos.key(t))
    return hit


# ---------- 防打转 ----------

def sign(world: Any, who: str, place: str) -> str:
    """跟"再去一趟 place 有没有用"有关的情况：她认识的地方和会的动作、手上有什么、以为 place 有什么。
    去过一趟、这些一点没变，再去也是白去。"""
    from knowledge import mark

    try:
        held = world.run_query("MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) RETURN i.name AS i", n=who) or []
        there = world.run_query("MATCH (:Person {name: $n})-[r:KNOWS]->(i:Item) WHERE r.loc = $l RETURN i.name AS i",
                                n=who, l=place) or []
        known = mark(world, who)
    except Exception:  # noqa: BLE001
        return ""
    return json.dumps([known, sorted(str(r.get("i")) for r in held), sorted(str(r.get("i")) for r in there)],
                      ensure_ascii=False)


def far_place(plan: Any, engine: Any) -> str:
    """这份计划只排到走到远处的哪里（goal_planner.LOOK）；整件事都排完了就是 ""。"""
    from goal_planner import LOOK

    if not plan or not str(engine or "").endswith(LOOK):
        return ""
    return str(plan[-1][1][-1]) if plan[-1][1] else ""


def _in_circles(world: Any, who: str, todo: Dict[str, Any], place: str) -> bool:
    been = next((x for x in todo.get("tried") or [] if x.get("place") == place), None)
    return been is not None and been.get("sign") == sign(world, who, place)


def resume(world: Any, who: str, assess: Callable[[Dict[str, Any]], Any], *,
           now: float, free: bool = True) -> Tuple[Optional[Dict[str, Any]], Any, List[Dict[str, Any]]]:
    """按记下的先后把能展开的重新规划一遍：返回 (能接着做的那件, 它的评估, 要告诉她的)。
    要告诉她的每件带 outcome：done 已经成了；circles 又要去刚去过、什么都没变的地方（不接着做了，她自己定）。
    free=False（有急事、有答应别人的事要办）：记着「有空再办」的先不看。"""
    import deps
    import todos

    said: List[Dict[str, Any]] = []
    for t in todos.load(world, who):
        if not (todos.is_own(t) or t.get("blocked_by")) or t.get("source") == "leg" or not todos.doable_now(t, now) \
                or (t.get("when_free") and not free):
            continue
        it, k = _view(t), todos.key(t)
        try:
            res = assess(dict(it["goal_data"], reason=it["why"], source="intent"))
        except Exception as e:  # noqa: BLE001
            _set_clue(world, who, k, str(e), None)
            continue
        if getattr(res, "already_satisfied", False):
            said.append(dict(it, outcome="done"))
            if todos.is_own(t):
                todos.close(world, who, k, status="done")
            else:
                take_up(world, who, k)  # 答应别人的：办没办成由 todos.review 按结果看
            continue
        if not (getattr(res, "ok", False) and getattr(res, "plan", None)):
            _set_clue(world, who, k, str(getattr(res, "reason", "") or "no plan yet"),
                      list(getattr(res, "gaps", None) or []))
            continue
        place = far_place(res.plan, getattr(res, "engine", ""))
        if place and _in_circles(world, who, t, place):
            gaps = [{"kind": "again", "what": place}]
            if _set_clue(world, who, k, gap_text(gaps[0]), gaps) or (deps.clue(t) or {}).get("gaps") != gaps:
                said.append(dict(it, outcome="circles", gaps=gaps))
            continue
        _not_in_vain(world, who, k, res.plan)
        return it, res, said
    return None, None, said


def _not_in_vain(world: Any, who: str, todo_key: str, plan: Any) -> None:
    """这份计划先在眼下的地方动手（不是抬脚就走）：来这里没白来。没做完就被叫走了，还可以再来，不算打转。"""
    import todos
    from registry import act

    try:
        if plan[0][0] == act("travel"):
            return
        here = (world.run_query("MATCH (:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l",
                                n=who) or [{}])[0].get("l")
    except Exception:  # noqa: BLE001
        return
    items = todos.load(world, who)
    t = next((x for x in items if todos.key(x) == todo_key), None)
    left = [x for x in (t or {}).get("tried") or [] if x.get("place") != here]
    if t is not None and len(left) != len(t.get("tried") or []):
        t["tried"] = left
        todos.save(world, who, items)


def gap_text(gap: Dict[str, Any]) -> str:
    """一环缺口说成一句短话（对话里说给别人听也行）。"""
    kind = gap.get("kind")
    if kind == "learn":
        return f"I don't know how to make {gap.get('what')}"
    if kind == "reach":
        return f"I can't get to {gap.get('what')}"
    if kind == "unread":
        return f"I haven't read {gap.get('what')} yet"
    if kind == "money":
        return f"I'm {float(gap.get('what') or 0):g} cash short"
    if kind == "method":
        return f"the way I picked ({gap.get('what')}) can't get it all done"
    if kind == "find":
        return f"I don't know where to find {gap.get('what')}"
    if kind == "need":
        return f"it takes {gap.get('what')}"
    if kind in ("explore", "ask", "helper"):
        import leads

        return leads.lead_text(gap)
    if kind == "again":
        return f"I already went to {gap.get('what')} for this and nothing has changed since"
    return ""


def short(intent: Dict[str, Any], limit: int = 120) -> str:
    """卡在哪，一句话：有结构化的缺口就用它（没读的几样并成一句），没有就截一段规划器的原话（最多 limit 字）。"""
    gaps = list(intent.get("gaps") or [])
    unread = [str(g.get("what")) for g in gaps if g.get("kind") == "unread"]
    gaps = [g for g in gaps if g.get("kind") != "unread"] + ([{"kind": "unread", "what": ", ".join(unread)}] if unread else [])
    said = [t for t in (gap_text(g) for g in gaps) if t]
    if said:
        return "; ".join(said)
    return str(intent.get("missing") or "something is missing")[:limit]


# ---------- 托别人帮忙：卡在一样东西上，可以请人给她弄来（一份 deliver 契约） ----------

THING_GOALS = ("Collect item", "Accumulate items", "Use item")  # 目标本身就是要一样东西
THING_GAPS = ("find", "learn")  # 缺口说的是一样东西：不知道在哪 / 不会做


def wants(world: Any, intent: Dict[str, Any]) -> List[str]:
    """这件打算卡在哪几样东西上（物品种类）：别人弄来给她就可能不卡了。世界里没有的种类不算。"""
    g = intent.get("goal_data") or {}
    words: List[str] = []
    if g.get("goal") in THING_GOALS:
        words += [str(g.get("target_entity") or ""), str(g.get("item_kind") or "")]
    words += [str(x.get("what") or "") for x in intent.get("gaps") or [] if x.get("kind") in THING_GAPS]
    words += [str(x["needs"][0].get("item") or "") for x in intent.get("gaps") or [] if x.get("needs")]
    try:
        from job_board import known_kind
        from todos import _kind

        out: List[str] = []
        for w in words:
            k = _kind(world, w) if w.strip() else ""
            if k and k not in out and known_kind(world, k):
                out.append(k)
        return out
    except Exception:  # noqa: BLE001
        return []


def helpers(world: Any, who: str) -> List[Dict[str, Any]]:
    """别人还欠着她、没了结的 deliver（对话里答应的、委托板上挂着的）：每件 {kind, by}，by 为 "" = 委托板上还没人接。"""
    try:
        import contracts

        return [{"kind": str(c.get("kind") or ""), "by": str(c.get("owed_by") or "")}
                for c in contracts.owed_to(world, who)
                if contracts.is_deliver(c) and c.get("status") == contracts.OPEN]
    except Exception:  # noqa: BLE001
        return []


def waiting_on(world: Any, who: str, intent: Dict[str, Any],
               owed: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """这件打算在等谁：做到一半成交的约定还没办完；或者她缺的东西有人答应了 / 挂在委托板上。"""
    for r in intent.get("blocked_by") or []:
        if not r.get("deal"):
            continue
        import deals

        d = deals.load(world, str(r["deal"]))
        if d and d.get("status") == deals.OPEN:
            return deals.waiting_for(d, who) or [{"kind": "their part of the deal", "by": "the other side"}]
    want = set(wants(world, intent))
    if not want:
        return []
    owed = helpers(world, who) if owed is None else owed
    return [h for h in owed if h["kind"] in want]


def waiting_text(waits: List[Dict[str, Any]]) -> str:
    said = []
    for h in waits:
        said.append(f"{h['by']} promised to get you {h['kind']}" if h["by"]
                    else f"you asked for {h['kind']} on the board, nobody has taken it yet")
    return "; ".join(said)


def tail(world: Any, who: str, todo: Dict[str, Any], owed: Optional[List[Dict[str, Any]]] = None) -> str:
    """待办清单那一行的后半句：正往哪儿去、之后大致做什么；卡在哪、在等谁，缺一样东西的提一句可以托人。"""
    import deps

    out = ""
    leg = next((r for r in todo.get("blocked_by") or [] if r.get("kind") == deps.LEG), None)
    if leg:
        out += f" — on the way to {leg.get('place')} first"
        if todo.get("outline"):
            out += f", then roughly: {', '.join(todo['outline'])}"
    if not deps.clue(todo):
        return out
    it = _view(todo)
    out += f" — can't yet, {it['missing'] or 'something is missing'}"
    if deps.blocked(todo):
        return out  # 在等什么另写
    waits = waiting_on(world, who, it, owed)
    if waits:
        return out + f" — waiting: {waiting_text(waits)}"
    import leads

    ways = leads.choices(it["gaps"])
    if ways:
        out += f" — you could try, in any order you like or your own way: {ways}"
    want = wants(world, it)
    return out + (f" — someone could get you {', '.join(want)} (Get with method 'ask')" if want else "")


ASK_HELP = "Ask for help"


def _is_person(world: Any, name: str) -> bool:
    if not name:
        return False
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.name AS n", n=name) or []
    return bool(rows)


def ask(world: Any, who: str, goal: Dict[str, Any], *, now: float) -> Tuple[Optional[Dict[str, Any]], str]:
    """决策里的 Ask for help（args=[那类东西]，target_entity=人或不写）。返回 (候选目标, 日志里说的话)：
    - 写了人：换成去找他聊（Gain information，reason 写明来托他什么）；他答应了就是对话里的 promise，一份 deliver 契约。
    - 没写人：挂上委托板（contractor 空着的一笔合约，contract_types.place），当场办完，候选为 None。
    办不了的（东西不认识、已经有人答应了、委托已经挂着）候选为 None，话里说为什么。"""
    args = [str(a).strip() for a in goal.get("args") or [] if str(a).strip()]
    stuck = load(world, who)
    owed = helpers(world, who)
    word = args[0] if args else next((w for it in stuck if not waiting_on(world, who, it, owed)
                                      for w in wants(world, it)), "")
    if not word:
        return None, "Ask for help needs args naming the thing you want someone to get you"
    from job_board import known_kind
    from todos import _kind

    kind = _kind(world, word)
    if not kind or not known_kind(world, kind):
        return None, f"There is no such thing as {word.removeprefix('kind:')} here to ask for"
    taken = [h for h in owed if h["kind"] == kind and h["by"]]
    if taken:
        return None, f"{taken[0]['by']} already promised to get you {kind}"
    for_ = next((it for it in stuck if kind in wants(world, it)), None)
    why = str(goal.get("reason") or "").strip() or (f"I need it to {text(for_)}" if for_ else "")
    to = str(goal.get("target_entity") or "").strip()
    if to and to != who and _is_person(world, to):
        cand = {"goal": "Gain information", "target_entity": to, "source": goal.get("source") or "llm",
                "priority": goal.get("priority", 0.8),
                "reason": (f"Ask {to} to get me {kind}" + (f": {why}" if why else ""))[:200]}
        return cand, f"Going to ask {to} to get {kind}"
    import contract_types  # 挂委托：还没定谁来办的一笔合约（谁送来她付酬劳），委托板记着

    _, said = contract_types.place(world, who, "", contract_types.thing_goal(who, kind), now=now, why=why)
    contract_types.just_made(who)
    return None, said


# ---------- 旧存档 ----------

def migrate(world: Any) -> int:
    """旧存档里记在 Person.intents 上的打算搬进待办清单。返回搬了几件。"""
    rows = world.run_query("MATCH (p:Person) WHERE p.intents IS NOT NULL RETURN p.name AS n, p.intents AS v") or []
    import deps

    moved = 0
    for r in rows:
        try:
            items = json.loads(r.get("v") or "[]")
        except (TypeError, ValueError):
            items = []
        for it in items if isinstance(items, list) else []:
            goal = it.get("goal_data") if isinstance(it, dict) else None
            if not isinstance(goal, dict) or not _kept(goal):
                continue
            now = float(it.get("since") or 0)
            k = ensure(world, r["n"], dict(goal, reason=it.get("why") or ""), now=now)
            if not k:
                continue
            moved += 1
            if it.get("deal"):
                deps.block(world, r["n"], k, {"deal": str(it["deal"]), "for": r["n"]}, kind="promise")
            elif it.get("missing"):
                _set_clue(world, r["n"], k, it["missing"], it.get("gaps"), str(it.get("mark") or ""))
        world.run_query("MATCH (p:Person {name: $n}) REMOVE p.intents", n=r["n"])
    return moved
