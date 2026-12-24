"""
找人说话、托人办事。

话题（talk_about）：她去找某人说话时想问 / 想告诉他什么。决策选了 Talk + topic，或者计划里走到"托某人办"那一步时
记在她身上（Person.talk_about = {to, topic, since, ask?}）。她开口的那句（dialogue_service._llm_speaker_utterance）
会说起它；聊完由代码记下说到了没有（有 decision-model 就问它，没有就当说到了：话题就在她开口的提示词里）。
没说到的留着下次再说，最多 TALK_TRIES 次。

托人（规划器里的一种办法）：要一样东西（has_item 某一类）时，规划器除了自己捡、做、买，还可以——
  ask_help      走到某人身边托他（前提：在他那里）→ 记下"有人答应了" → await_deal 等他办成，东西到手
  post_request  挂上委托板（谁送来她付酬劳）→ 等人送来
只在目标点名了要托人（Get + method "ask"：规划器的 method 是 ask_help / post_request）时才给规划器：
平面规划按步数挑，托人两步总比自己做少，不点名就会事事托人。自己办不到时，游戏循环本来就会挂委托（卡住的打算）。
代价（ASK_COST、POST_COST）在两层规划里比较办法时用。
执行：ask_help 换成一次真的 talk（话题就是托他办这件事）；聊完对方答应了（对话里成了一笔约定）就接着等，
没答应就记下"他不肯"（ASK_AGAIN_AFTER 之内不再规划去托他）并重新规划。post_request 当场挂上，计划到此为止，
等人送来（记成在等的打算，东西到手再接着做）。
谁能托：她认识的人（玩家要已经认识），活着、不是自己、最近没拒绝过这件事的，最多 MAX_ASKABLE 个。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

ASK = "ask_help"
POST = "post_request"
ASK_COST = 4.0  # 托人：除了走过去，还欠人情、要等（比自己做几步路贵）
POST_COST = 5.0  # 挂委托：不知道多久才有人接
MAX_LOOKED_AT = 50  # 跟要的东西没关系的人，最多看这么多个
MAX_ASKABLE = 5
TALK_TRIES = 2


def _hours(h: float) -> float:
    from routine import DAY_LENGTH_SECONDS

    return h * DAY_LENGTH_SECONDS / 24.0


def _ident(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", str(text or "")).strip("_") or "x"


def _prop(world: Any, who: str, prop: str) -> Any:
    rows = world.run_query(f"MATCH (p:Person {{name: $n}}) RETURN p.{prop} AS v", n=who) or []
    raw = rows[0].get("v") if rows else None
    try:
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


def _set_prop(world: Any, who: str, prop: str, value: Any) -> None:
    world.run_query(f"MATCH (p:Person {{name: $n}}) SET p.{prop} = $v", n=who,
                    v=json.dumps(value, ensure_ascii=False) if value is not None else None)


# ---------- 话题 ----------

def set_topic(world: Any, who: str, to: str, topic: str, *, now: float, ask: str = "", kind: str = "",
              about: str = "") -> None:
    """她要去找 to 说 topic（ask：托他办的那件事的目标 JSON；kind：那类东西；about：来打听的是哪类东西，leads.py）。"""
    topic = str(topic or "").strip()
    if not to or not topic or to == who:
        return
    old = topic_of(world, who) or {}
    tries = int(old.get("tries") or 0) if old.get("to") == to and old.get("topic") == topic else 0
    note = {"to": to, "topic": topic[:200], "since": float(now), "tries": tries}
    if ask:
        note.update(ask=ask, kind=kind)
    if about:
        import leads

        note.update(about=about, told=leads.told_by(world, who, to))
    _set_prop(world, who, "talk_about", note)


def topic_of(world: Any, who: str) -> Optional[Dict[str, Any]]:
    got = _prop(world, who, "talk_about")
    return got if isinstance(got, dict) and got.get("to") and got.get("topic") else None


def clear_topic(world: Any, who: str) -> None:
    _set_prop(world, who, "talk_about", None)


def topic_line(world: Any, who: str, listener: str) -> str:
    """她开口那句的提示词里加的一句：来找他是为了什么。"""
    about = topic_of(world, who)
    if not about or about.get("to") != listener:
        return ""
    if about.get("ask"):
        return (f"You came to {listener} to ask them to get you {about.get('kind') or 'something'} "
                f"({about['topic']}). Ask them now, plainly; they may say yes or no.")
    return f"You came to talk to {listener} about this: {about['topic']}. Bring it up now."


def raised(lines: List[Dict[str, Any]], speaker: str, listener: str, topic: str) -> bool:
    """这段对话里说到话题了没有：有 decision-model 问它；问不到就当说到了（她开口时话题就在提示词里）。"""
    try:
        import decision_model

        if not decision_model.available():
            return True
        p = decision_model.yes_prob(
            {"conversation": decision_model.lines_text(lines), "speaker": speaker, "listener": listener},
            f"Did {speaker} bring up this with {listener} in the conversation: {topic}?")
    except Exception:  # noqa: BLE001
        return True
    return p is None or p >= 0.5


def after_talk(world: Any, who: str, other: str, lines: List[Dict[str, Any]], *, now: float) -> Dict[str, Any]:
    """who 找 other 聊完：她的话题说到了没有。返回 {"topic": 话题, "raised": bool, "kept": 还留着没有, "ask": ...}；
    没有冲着 other 的话题返回 {}。"""
    about = topic_of(world, who)
    if not about or about.get("to") != other:
        return {}
    ok = raised(lines, who, other, str(about["topic"]))
    out = {"topic": about["topic"], "raised": ok, "ask": about.get("ask") or "", "kind": about.get("kind") or "",
           "about": about.get("about") or "", "told": about.get("told") or ""}
    tries = int(about.get("tries") or 0) + 1
    if ok or about.get("ask") or tries >= TALK_TRIES:
        clear_topic(world, who)
        out["kept"] = False
    else:
        _set_prop(world, who, "talk_about", dict(about, tries=tries))
        out["kept"] = True
    return out


# ---------- 托谁 ----------

def _refused(world: Any, who: str) -> Dict[str, float]:
    got = _prop(world, who, "asked_no")
    return {str(k): float(v) for k, v in got.items()} if isinstance(got, dict) else {}


def note_refused(world: Any, who: str, person: str, kind: str, *, now: float) -> None:
    """person 不肯替她弄 kind：一阵子之内不再规划去托他这件事。"""
    from contract_types import patience

    seen = {k: v for k, v in _refused(world, who).items() if v > now}
    seen[f"{person}|{kind}"] = float(now) + patience(world, person)
    _set_prop(world, who, "asked_no", seen)


def askable(world: Any, who: str, kind: str, *, now: Optional[float] = None, only: str = "") -> List[Tuple[str, str]]:
    """能托的人和她以为他在哪：[(人, 地点)]，跟这类东西最有关的在前（leads.py）。only：只看这一个人。
    去那里找过、不在的不算；没留意过在哪的（旧存档）按实际的地方。"""
    try:
        import leads

        fit = [x["who"] for x in leads.links(world, who, [kind]) if "who" in x]
    except Exception:  # noqa: BLE001
        fit = []
    rows = [{"p": p} for p in fit]  # 有关的先挨个看；不够才按名字补几个别的人
    try:
        others = world.run_query(
            "MATCH (p:Person)-[:LOCATED_AT]->(l:Location) WHERE p.name <> $me AND coalesce(p.hp, 1) >= 1 "
            "AND coalesce(p.invisible, false) = false "
            "AND ($only = '' OR p.name = $only) "
            "RETURN p.name AS p, l.name AS l ORDER BY p.name LIMIT $n", me=who, only=only, n=MAX_LOOKED_AT) or []
    except Exception:  # noqa: BLE001
        return []
    rows += [r for r in others if r.get("p") not in fit]
    real = {r.get("p"): r.get("l") for r in others}
    from inner_life import is_player_name, knows_player

    no = _refused(world, who)
    out = []
    for r in rows:
        p = str(r.get("p") or "")
        if not p or (only and p != only):
            continue
        if now is not None and no.get(f"{p}|{kind}", 0.0) > now:
            continue
        try:
            if is_player_name(world, p) and not knows_player(world, who, p):
                continue  # 还不认识的玩家：不去找他托事
        except Exception:  # noqa: BLE001
            pass
        try:
            known, at = leads.whereabouts(world, who, p)
        except Exception:  # noqa: BLE001
            known, at = False, ""
        loc = at if known else str(real.get(p) or "")
        if loc:
            out.append((p, loc))
        if len(out) >= MAX_ASKABLE:
            break
    return out


# ---------- 规划动作 ----------

def _wanted_kinds(who: str, conditions: List[Dict[str, Any]]) -> List[Tuple[str, int]]:
    """目标里她自己要的某一类东西：[(种类, 几件)]。"""
    out = []
    for c in conditions or []:
        item = str(c.get("item") or "")
        if c.get("op") == "has_item" and c.get("person") in (who, "@self") and item.lower().startswith("kind:"):
            out.append((item[5:].strip().lower(), max(1, int(c.get("count") or 1))))
    return out


def planning_specs(world: Any, who: str, conditions: List[Dict[str, Any]], *, now: Optional[float] = None,
                   ask_from: Optional[str] = None, todo_key: str = "") -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
    """这次规划能用的托人办法：每个能托的人一个 ask_help，再加一个 post_request；各带一步"等它办成"。
    ask_from：只托这个人（"" = 只挂委托板，None = 都行）。todo_key：在替清单上哪一条办（托回给委托人、托得太深的不给）。"""
    import deps

    from contract_types import AWAIT, FREE_STEP, _promised, goal_text, thing_goal
    from content import get_content

    actions = get_content().actions
    specs: List[Dict[str, Any]] = []
    costs: Dict[str, float] = {}
    me = [{"name": "c", "type": "Person", "source": "self"}]

    def add(name: str, how: Dict[str, Any], requires: List[Dict[str, Any]], goal: List[Dict[str, Any]],
            other: str, cost: float) -> None:
        text = goal_text(goal)
        mine = [dict(c, person="@c") if c.get("person") == who else c for c in goal]
        specs.append({"name": name, "params": me, "requires": requires, "effects": [_promised(name, True)],
                      "decode_as": {"action": how["action"], "args": how["args"] + [text]}})
        specs.append({"name": f"await--{name}", "params": me, "requires": [_promised(name, True, cond=True)],
                      "effects": [_promised(name, False), {"op": "achieve", "conditions": mine}],
                      "decode_as": {"action": AWAIT, "args": ["@c", other, text]}})
        costs[name], costs[f"await--{name}"] = cost, FREE_STEP

    if AWAIT not in actions:
        return specs, costs
    for kind, n in _wanted_kinds(who, conditions):
        goal = thing_goal(who, kind, n)
        if ASK in actions and ask_from != "":
            for person, where in askable(world, who, kind, now=now, only=ask_from or ""):
                if deps.would_refuse(world, who, todo_key, person, goal):
                    continue
                add(f"{ASK}--{_ident(person)}--{_ident(kind)}", {"action": ASK, "args": ["@c", person]},
                    [{"op": "person_at", "person": "@c", "location": where}], goal, person, ASK_COST)
        if POST in actions and not ask_from:
            add(f"{POST}--{_ident(kind)}", {"action": POST, "args": ["@c"]}, [], goal, "", POST_COST)
    return specs, costs


def thing_of(goal_json: str) -> str:
    """托人办的目标（goal_text）里要的那类东西。"""
    from contract_types import parse_goal

    for c in parse_goal(goal_json):
        item = str(c.get("item") or "")
        if c.get("op") == "has_item" and item.lower().startswith("kind:"):
            return item[5:].strip().lower()
    return ""


def deal_from_talk(world: Any, who: str, other: str, kind: str, *, since: float) -> str:
    """这次聊天里 other 答应替她弄 kind 的那笔约定（开着的、聊天开始以后成交的）：id；没有就是 ""。"""
    import deals

    best, at = "", -1.0
    for deal in deals.open_deals(world):
        if set(deal.get("parties") or []) != {who, other} or float(deal.get("since") or 0) < since:
            continue
        for t in deal.get("terms") or []:
            if t.get("kind") == "goal" and t.get("by") == other and t.get("for") == who \
                    and (kind in json.dumps(t.get("conditions") or []).lower() or kind in str(t.get("what") or "").lower()):
                if float(deal.get("since") or 0) > at:
                    best, at = str(deal["id"]), float(deal.get("since") or 0)
    return best

