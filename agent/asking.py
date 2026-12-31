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
托的不限于"一类东西"：点了名的一件（那把钥匙）、让什么变成什么样（门开着）都行，写成内容里的条件。
办不到时先看谁能办到（who_can）：缺的那条前提，她知道谁拿着、谁会、是谁的，就写成一条 "helper" 缺口，直接去托他；
不知道有谁，才去打听（leads.py）。
谁能托：她认识的人（玩家要已经认识），活着、不是自己、最近没拒绝过这件事的，最多 MAX_ASKABLE 个。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

ASK = "ask_help"
POST = "post_request"
ASK_COST = 4.0  # 托人：除了走过去，还要付钱、要等（比自己做几步路贵）
POST_COST = 5.0  # 挂委托：不知道多久才有人接
MAX_LOOKED_AT = 50  # 跟要的东西没关系的人，最多看这么多个
MAX_ASKABLE = 5
TALK_TRIES = 2


_quotes: Dict[Tuple[str, str], int] = {}  # (托谁, 目标) → 这次规划问好的价


def quoted(args: Any) -> float:
    """计划里 ask_help 这一步 [她, 对方, 目标] 她要付多少（planning_specs 时按规则算好的）。"""
    return float(_quotes.get((str(args[1]), str(args[-1])), 0)) if len(args) >= 3 else 0.0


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
              about: str = "", need: Optional[float] = None, sake: str = "") -> None:
    """她要去找 to 说 topic（ask：托他办的那件事的目标 JSON；kind：那类东西；about：来打听的是哪类东西，leads.py）。"""
    topic = str(topic or "").strip()
    if not to or not topic or to == who:
        return
    old = topic_of(world, who) or {}
    tries = int(old.get("tries") or 0) if old.get("to") == to and old.get("topic") == topic else 0
    note = {"to": to, "topic": topic[:200], "since": float(now), "tries": tries}
    if ask:
        note.update(ask=ask, kind=kind, **({"need": float(need)} if need is not None else {}),
                    **({"sake": sake} if sake else {}))  # need：最晚什么时候要；sake：为了替谁办事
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
        if not is_thing(about["ask"]):
            return (f"You came to {listener} to ask them for help with this: {about.get('kind')}. "
                    "Ask them now, plainly; they may say yes or no.")
        return (f"You came to {listener} to ask them to get you {about.get('kind') or 'something'} "
                f"({about['topic']}). Ask them now, plainly; they may say yes or no.")
    return f"You came to talk to {listener} about this: {about['topic']}. Bring it up now."


def asked_note(world: Any, me: str, asker: str, about: Dict[str, Any]) -> str:
    """asker 是来托 me 办事的：给回话的人的说明——要的东西就在他手上的，写明，免得装作不知道。"""
    from contract_types import parse_goal
    import refer

    conds = parse_goal(about.get("ask"))
    rows = world.run_query("MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) RETURN i.name AS n", n=me) or []
    have = [r["n"] for r in rows if any(c.get("op") == "has_item" and refer.same(world, c.get("item"), r["n"]) for c in conds)]
    note = f"{asker} came to ask you for help with this: {about.get('kind')}."
    if have:
        note += f" You have {', '.join(have[:3])} on you right now; don't act as if you didn't."
    return note + " Say plainly whether you will (hand it over, lend it, promise it) or won't."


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


def after_talk(world: Any, who: str, other: str, lines: List[Dict[str, Any]], *, now: float,
               sure: bool = False) -> Dict[str, Any]:
    """who 找 other 聊完：她的话题说到了没有（sure：标签里就有，不用看台词）。返回 {"topic": 话题, "raised": bool, "kept": 还留着没有, "ask": ...}；
    没有冲着 other 的话题返回 {}。"""
    about = topic_of(world, who)
    if not about or about.get("to") != other:
        return {}
    ok = sure or raised(lines, who, other, str(about["topic"]))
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


def refused_lately(world: Any, who: str, person: str, kind: str, *, now: Optional[float]) -> bool:
    return now is not None and _refused(world, who).get(f"{person}|{kind}", 0.0) > now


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

    out = []
    for r in rows:
        p = str(r.get("p") or "")
        if not p or (only and p != only):
            continue
        if refused_lately(world, who, p, kind, now=now):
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


# ---------- 谁能办到 ----------

CAN = ("has", "skill", "does", "owns")  # 这几种联系说明他弄得到这类东西（卖的由规划器去买；只是懂的算打听）
MAX_HELPERS = 2


def subject(cond: Dict[str, Any]) -> str:
    """托人办的这条条件说的是什么：一类东西的种类、点了名的那件；要什么变成什么样的，说成短语（"LibraryDoor not locked"）。"""
    if cond.get("op") == "has_item":
        item = str(cond.get("item") or "")
        return item[5:].strip().lower() if item.lower().startswith("kind:") else item
    import missing

    return missing.text(cond)


def is_thing(goal_json: str) -> bool:
    from contract_types import parse_goal

    return any(c.get("op") == "has_item" for c in parse_goal(goal_json))


def _tools_for(world: Any, who: str, snap: Any, cond: Dict[str, Any]) -> List[str]:
    """拿着就能让这条条件成立的东西，她知道的那几件。"""
    import purpose
    from rules_known import interactions

    out = []
    for inter in interactions(world, who):
        ops = [dict(o, entity=inter.target) if o.get("entity") == "@target" else o
               for o in inter.planned_ops if isinstance(o, dict)]
        if any(purpose.brings(world, o, cond) for o in ops) and inter.tool in snap.objects:
            out.append(inter.tool)
    return out


def _is_a(kind: str, wanted: str) -> bool:
    """他弄得到的那类（kind）就是要的这类：会做星灯的人不等于弄得到做它的星镜（那只是有关，去打听可以，托不着）。"""
    from content import get_content
    import leads

    kind, wanted = leads.canon(kind), leads.canon(wanted)
    arch = get_content().archetypes.get(kind) or {}
    return wanted == kind or wanted == leads.canon(str(arch.get("item_kind") or ""))


def who_can(world: Any, who: str, snap: Any, chains: List[List[Dict[str, Any]]], *,
            now: Optional[float] = None) -> List[Dict[str, Any]]:
    """缺的这几条前提（chains：[缺的, 它是为了让哪条成立, ……]），按她知道的（snap）谁能办到，写成缺口：
    {kind: "helper", what: 谁, why, cond: 托他办的那条, for: [这一串]}。先看缺的那条，没人能办再看上面的。
    刚拒绝过的、不认识的玩家不算。"""
    import leads

    def able(cond: Dict[str, Any]) -> List[Tuple[str, str]]:
        if cond.get("op") != "has_item":
            ent = str(cond.get("entity") or "")
            if not ent:
                return []
            got = [(snap.holder[t], f"has {t}") for t in _tools_for(world, who, snap, cond) if t in snap.holder]
            return got + [(x["who"], f"owns {ent}") for x in leads.links(world, who, [leads.node(ent)])
                          if "who" in x and x["rel"] == "owns"]
        if cond.get("person") not in (who, "@self"):
            return []
        item = str(cond.get("item") or "")
        if not item.lower().startswith("kind:"):
            return [(snap.holder[item], f"has {item}")] if item in snap.holder else []
        return [(x["who"], leads.why(x)) for x in leads.links(world, who, [item[5:]])
                if "who" in x and x["rel"] in CAN and x["score"] >= leads.WEAK and _is_a(x["kind"], item[5:])]

    out: List[Dict[str, Any]] = []
    for chain in chains:
        for i, cond in enumerate(chain):
            cond = dict(cond, person="@self") if cond.get("person") == who else cond
            seen: List[Dict[str, Any]] = []
            for person, why in able(cond):
                if person == who or any(g["what"] == person for g in seen) or \
                        not askable(world, who, subject(cond), now=now, only=person):
                    continue
                seen.append({"kind": "helper", "what": person, "why": why, "cond": cond, "for": [list(chain[i:])]})
            out += [g for g in seen[:MAX_HELPERS] if not any(
                g["what"] == x["what"] and g["cond"] == x["cond"] for x in out)]
            if seen:
                break
    return out


def step(gap: Dict[str, Any]) -> Dict[str, Any]:
    """helper 缺口 → 去托他的目标。"""
    return {"goal": "Achieve", "target_entity": None, "conditions": [dict(gap["cond"])], "method": ASK,
            "ask_from": str(gap["what"]), "reason": f"{gap['what']} {gap.get('why') or 'can help'}: ask for {subject(gap['cond'])}"}


def lent(world: Any, who: str, conditions: List[Dict[str, Any]]) -> bool:
    """要的那件已经有人答应借她用了：去找主人拿就行（ask_for），不用再托。"""
    import deals
    import refer

    named = [str(c["item"]) for c in conditions or [] if c.get("op") == "has_item" and c.get("item")]
    mine = deals.rights_of(world, who) if named else []
    return bool(named) and all(any(refer.same(world, n, r) for r in mine) for n in named)


# ---------- 规划动作 ----------

def _wanted_kinds(who: str, conditions: List[Dict[str, Any]]) -> List[Tuple[str, int]]:
    """目标里她自己要的某一类东西：[(种类, 几件)]。"""
    out = []
    for c in conditions or []:
        item = str(c.get("item") or "")
        if c.get("op") == "has_item" and c.get("person") in (who, "@self") and item.lower().startswith("kind:"):
            out.append((item[5:].strip().lower(), max(1, int(c.get("count") or 1))))
    return out


def _wanted_else(who: str, conditions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """目标里别的能托人的条件：她要点了名的那件，或者要什么变成什么样。"""
    out = []
    for c in conditions or []:
        if c.get("op") == "has_item":
            if c.get("person") in (who, "@self") and c.get("item") and not str(c["item"]).lower().startswith("kind:"):
                out.append(dict(c, person=who))
        elif str(c.get("op")) in ("prop_eq", "prop_neq", "prop_gte", "prop_lte") and c.get("entity"):
            out.append(dict(c))
    return out


def planning_specs(world: Any, who: str, conditions: List[Dict[str, Any]], *, now: Optional[float] = None,
                   ask_from: Optional[str] = None, todo_key: str = "") -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
    """这次规划能用的托人办法：每个能托的人一个 ask_help，再加一个 post_request；各带一步"等它办成"。
    ask_from：只托这个人（"" = 只挂委托板，None = 都行）。todo_key：在替清单上哪一条办（托回给委托人、托得太深的不给）。"""
    import deps

    from contract_types import AWAIT, FREE_STEP, _promised, goal_text, quote, thing_goal
    from content import get_content

    actions = get_content().actions
    specs: List[Dict[str, Any]] = []
    costs: Dict[str, float] = {}
    me = [{"name": "c", "type": "Person", "source": "self"}]

    def add(name: str, how: Dict[str, Any], requires: List[Dict[str, Any]], goal: List[Dict[str, Any]],
            other: str, cost: float) -> None:
        text = goal_text(goal)
        if other:
            _quotes[(other, text)] = quote(world, who, other, goal, at=now, sake=deps.sake(world, who, todo_key))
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
    for cond in _wanted_else(who, conditions) if ASK in actions and ask_from else ():  # 这些要点名托谁
        what = subject(cond)
        for person, where in askable(world, who, what, now=now, only=ask_from):
            if not deps.would_refuse(world, who, todo_key, person, [cond]):
                add(f"{ASK}--{_ident(person)}--{_ident(what)}", {"action": ASK, "args": ["@c", person]},
                    [{"op": "person_at", "person": "@c", "location": where}], [cond], person, ASK_COST)
    return specs, costs


def thing_of(goal_json: str) -> str:
    """托人办的目标（goal_text）里要的是什么（subject）。"""
    from contract_types import parse_goal

    return next((subject(c) for c in parse_goal(goal_json)), "")


def _covers(world: Any, term: Dict[str, Any], by: str, asked: List[Dict[str, Any]], kind: str) -> bool:
    """约定里的这一条办成了，托的那件事（asked）就成了。"""
    import purpose

    if kind in json.dumps(term.get("conditions") or []).lower() or kind in str(term.get("what") or "").lower():
        return True
    if not asked:
        return False
    task = term.get("task") or {"goal": "Achieve", "conditions": term.get("conditions") or []}
    return any(purpose.brings(world, x, c) for x in purpose.changes(world, by, task) for c in asked)


def deal_from_talk(world: Any, who: str, other: str, kind: str, *, since: float, goal: str = "") -> str:
    """这次聊天里 other 答应替她弄 kind（goal：托的那件事）的那笔约定（开着的、聊天开始以后成交的）：id；没有就是 ""。"""
    import deals
    from contract_types import parse_goal

    asked, kind = parse_goal(goal), kind.lower()

    best, at = "", -1.0
    for deal in deals.open_deals(world):
        if set(deal.get("parties") or []) != {who, other} or float(deal.get("since") or 0) < since:
            continue
        for t in deal.get("terms") or []:
            if t.get("kind") == "goal" and t.get("by") == other and t.get("for") == who \
                    and _covers(world, t, other, asked, kind):
                if float(deal.get("since") or 0) > at:
                    best, at = str(deal["id"]), float(deal.get("since") or 0)
    return best

