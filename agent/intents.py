"""
打算：自己决定要做、眼下却做不成的事（缺线索：不知道东西在哪、不知道去哪、还缺一步……）。

  park    大模型选的目标规划不出来：记下来，连同卡在哪（规划器的原话，如 "as far as you know"）
  resume  每次做决定前把记着的打算再规划一遍：能做了（找到线索了）就接着做；
          已经成了就放下；还不行就更新卡在哪
  lines   决策提示词里的一段：哪些事还卡着、缺什么，先去补（探索 / 问人 / 读 / 学）

托人帮忙：卡在一样东西上（目标就是要它，或缺口是不知道在哪 / 不会做），可以选 Ask for help 托人给她弄来，
就是一份 deliver 契约（contracts.py）：当面问某人（他答应了就是对话里的 promise），或挂上委托板。
打算本身不记托了谁，每次从契约里查（waiting_on）：别人答应了 / 挂着委托，提示词里写在等谁，等着的时候不过期；
东西交到她手上，下次重新规划就做得成了；对方放弃 / 委托撤下，就又是单纯卡着。

存在 Person.intents（JSON 列表，最多 MAX_INTENTS 件，过 KEEP_HOURS 小时还没成就算了）。
内容无关：任何目标都可以挂，判断能不能做、做没做成全交给 goal_feasibility.assess_goal。
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

MAX_INTENTS = 3
KEEP_HOURS = 36.0
MISSING_CHARS = 400  # 卡在哪（规划失败原因）存多长；开头是没读的东西和说明，后面的 PDDL 错误先被截
KEYS = ("goal", "target_entity", "args", "interact_action", "at_location", "method", "conditions", "todo_key")
SKIP_GOALS = frozenset({"", "Gain information"})  # 去找人聊不算打算：聊天本身就是找线索


def _hours(h: float) -> float:
    from routine import DAY_LENGTH_SECONDS

    return h * DAY_LENGTH_SECONDS / 24.0


def key(goal_data: Dict[str, Any]) -> str:
    args = ",".join(str(a) for a in goal_data.get("args") or [])
    conds = json.dumps(goal_data["conditions"], sort_keys=True) if goal_data.get("conditions") else ""  # Achieve：按条件分
    return (f"{goal_data.get('goal')}|{goal_data.get('target_entity') or ''}|{goal_data.get('interact_action') or ''}|{args}"
            + (f"|{conds}" if conds else ""))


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


def load(world: Any, who: str) -> List[Dict[str, Any]]:
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.intents AS v", n=who) or []
    raw = rows[0].get("v") if rows else None
    try:
        items = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    from goal_terms import missing_target

    # 没写对象的目标（"Use item" 没说用什么）不是缺线索，是本来就办不了：不留着反复试
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("goal_data"), dict)
            and not missing_target(i["goal_data"])]


def save(world: Any, who: str, items: List[Dict[str, Any]]) -> None:
    world.run_query("MATCH (p:Person {name: $n}) SET p.intents = $v", n=who,
                    v=json.dumps(items[-MAX_INTENTS:], ensure_ascii=False))


def park(world: Any, who: str, goal_data: Dict[str, Any], *, missing: str, now: float,
         gaps: Optional[List[Dict[str, Any]]] = None, mark: str = "", deal: str = "") -> bool:
    """记下一件做不成的打算（同一件就更新卡在哪）。返回是不是新记的。
    gaps：缺的那几环的结构化版本（goal_planner.PlanResult.gaps），界面和对话用。
    deal：她做到一半成交了一笔要人办的约定（点了菜），后面的步骤等它办完再做：约定开着就等着、不重新规划。"""
    goal = {k: goal_data[k] for k in KEYS if goal_data.get(k)}
    from goal_terms import missing_target

    if str(goal.get("goal") or "") in SKIP_GOALS or missing_target(goal):
        return False
    items = load(world, who)
    k = key(goal)
    for it in items:
        if key(it["goal_data"]) == k:
            it["missing"] = missing[:MISSING_CHARS]
            it["gaps"] = list(gaps or [])
            if deal:
                it["deal"] = deal
            save(world, who, items)
            return False
    items.append({"goal_data": goal, "why": str(goal_data.get("reason") or "")[:200],
                  "missing": missing[:MISSING_CHARS], "gaps": list(gaps or []), "since": float(now),
                  "mark": mark, **({"deal": deal} if deal else {})})
    save(world, who, items)
    return True


def new_leads(world: Any, who: str, mark: str) -> List[Dict[str, Any]]:
    """还卡着、而她从上次想这件事以来又知道了新东西（knowledge.mark 变了）的打算。
    返回它们（已经把指纹记成现在的：同一批线索只提醒一次）。"""
    if not mark:
        return []
    items = load(world, who)
    out = [it for it in items if it.get("mark") != mark]
    if out:
        for it in out:
            it["mark"] = mark
        save(world, who, items)
    return out


def drop(world: Any, who: str, goal_data: Dict[str, Any]) -> None:
    k = key(goal_data)
    items = load(world, who)
    kept = [i for i in items if key(i["goal_data"]) != k]
    if len(kept) != len(items):
        save(world, who, kept)


def resume(world: Any, who: str, assess: Callable[[Dict[str, Any]], Any], *,
           now: float) -> Tuple[Optional[Dict[str, Any]], Any, List[Dict[str, Any]]]:
    """按记下的先后再规划一遍：返回 (能接着做的那件, 它的评估, 这次发现已经成了 / 过期放下的)。"""
    items = load(world, who)
    if not items:
        return None, None, []
    keep: List[Dict[str, Any]] = []
    gone: List[Dict[str, Any]] = []
    found: Tuple[Optional[Dict[str, Any]], Any] = (None, None)
    owed = helpers(world, who)
    for it in items:
        if it.get("deal"):
            if _open_deal(world, it):
                it["since"] = float(now)  # 等约定办完：不过期，也不重新规划（免得另找门路再弄一份）
                keep.append(it)
                continue
            it.pop("deal", None)  # 办完了（东西到手）或作废了：照常重新规划
            it.pop("told", None)
        since = it.get("since")
        if waiting_on(world, who, it, owed):
            it["since"] = since = float(now)  # 有人答应帮她：等着的时候不算过期，从现在重新算
        if since is not None and now - float(since) > _hours(KEEP_HOURS):
            gone.append(dict(it, outcome="expired"))
            continue
        if found[0] is not None:
            keep.append(it)
            continue
        try:
            res = assess(dict(it["goal_data"], reason=it.get("why") or "", source="intent"))
        except Exception as e:  # noqa: BLE001
            it["missing"] = str(e)[:MISSING_CHARS]
            keep.append(it)
            continue
        if getattr(res, "already_satisfied", False):
            gone.append(dict(it, outcome="done"))
            continue
        keep.append(it)
        if getattr(res, "ok", False) and getattr(res, "plan", None):
            found = (it, res)
        else:
            it["missing"] = str(getattr(res, "reason", "") or "no plan yet")[:MISSING_CHARS]
            it["gaps"] = list(getattr(res, "gaps", None) or [])
    save(world, who, keep)  # missing 可能更新了
    return found[0], found[1], gone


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
    if kind == "explore":
        return f"I haven't looked around {gap.get('what')} yet"
    return ""


def short(intent: Dict[str, Any]) -> str:
    """卡在哪，一句话：有结构化的缺口就用它（没读的几样并成一句），没有就截一段规划器的原话。"""
    gaps = list(intent.get("gaps") or [])
    unread = [str(g.get("what")) for g in gaps if g.get("kind") == "unread"]
    gaps = [g for g in gaps if g.get("kind") != "unread"] + ([{"kind": "unread", "what": ", ".join(unread)}] if unread else [])
    said = [t for t in (gap_text(g) for g in gaps) if t]
    if said:
        return "; ".join(said)
    return str(intent.get("missing") or "something is missing")[:120]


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


def _open_deal(world: Any, intent: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """这件打算在等的约定（还开着的话）。"""
    if not intent.get("deal"):
        return None
    try:
        import deals

        d = deals.load(world, str(intent["deal"]))
    except Exception:  # noqa: BLE001
        return None
    return d if d and d.get("status") == "open" else None


def settled_waits(world: Any, who: str) -> List[Dict[str, Any]]:
    """在等约定的打算里，那笔已经了结（办成 / 撤了 / 作废）、还没告诉过她的：返回它们（带 deal_status），
    并记下已经告诉过（每笔只叫醒一次）。"""
    items = load(world, who)
    out = []
    for it in items:
        if not it.get("deal") or it.get("told"):
            continue
        try:
            import deals

            d = deals.load(world, str(it["deal"]))
        except Exception:  # noqa: BLE001
            d = None
        status = str((d or {}).get("status") or "gone")
        if status == "open":
            continue
        it["told"] = True
        out.append(dict(it, deal_status=status, deal_text=deals.summary(d) if d else ""))
    if out:
        save(world, who, items)
    return out


def waiting_on(world: Any, who: str, intent: Dict[str, Any],
               owed: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """这件打算在等谁：做到一半成交的约定还没办完；或者她缺的东西有人答应了 / 挂在委托板上。"""
    deal = _open_deal(world, intent)
    if deal is not None:
        import deals

        return deals.waiting_for(deal, who) or [{"kind": "their part of the deal", "by": "the other side"}]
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


def lines(world: Any, who: str) -> List[str]:
    """决策提示词：还卡着的打算和缺什么；有人在帮的写上在等谁，缺一样东西的提一句可以托人。"""
    out = []
    items = load(world, who)
    owed = helpers(world, who) if items else []
    for it in items:
        why = f" (why: {it['why']})" if it.get("why") else ""
        line = f"- {text(it, decision_words=True)}{why}: can't yet, {it.get('missing') or 'something is missing'}"
        waits = waiting_on(world, who, it, owed)
        if waits:
            line += f" — waiting: {waiting_text(waits)}"
        else:
            want = wants(world, it)
            if want:
                line += f" — someone could get you {', '.join(want)} (Get with method 'ask')"
        out.append(line)
    return out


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
