"""大目标：大模型替一个人想好要达成什么、分几个阶段；每一步怎么做仍由规划器算（规则 + 大模型说话那一档）。

  due      眼下该不该想一次：没有想做的事 / 上一个办完了 / 卡了一整天 / 刚出了大事。返回缘由，不用想是 ""
  think    问大模型一次，照他知道的核对；有不行的把原因告诉它，让它改一次。只读，可以放到后台
  adopt    记下来，第一个阶段放上他的清单（intents.ensure，和自己起的念头一样办）
  advance  眼前这个阶段成了没有，成了就换下一个

一个阶段就是一条要让它成立的状态：谁 · 什么状态 · 值，跟图里的边和属性是一回事（condition 换成规划器的条件）：
  Nora · at · StarRoom      Lia · has · bread × 2      EstateGate · locked · false      Nora · knows · StarRoom
说到的只能是他知道的（known）；对不上的不要。成没成看世界和他记得的（met），不听大模型说。写在人身上（Person.ambition）：
  {want, why, stages: [{of, state, value, count}], i, key: 眼前阶段在清单上的那条, since, asked, done,
   past: 办完了的几个 [{want, stages: [阶段的说法]}]}

AITOWN3_AMBITION：不设 = 人人都有；0 = 关掉；写名字（逗号隔开）= 只给这几个人。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

PROP = "ambition"
AT, HAS, KNOWS = "at", "has", "knows"  # 两样东西之间的；别的都是 of 自己的属性
MAX_STAGES = 5
MAX_COUNT = 10
MAX_PAST = 5       # 记得最近办完的几个，不再定一样的
STUCK = 300.0      # 一个阶段（或者自己的一件心事）这么久（一天）没成：重新想
ASK_AGAIN = 75.0   # 刚想过的，这么久（六个钟头）之内不再想
NEXT = 12.5        # 上一个办完了：歇一个钟头就想下一个
EVENTS = ("hurt", "conflict")  # 出了这些事就重新想想
SHOW = {"places": 60, "people": 30, "things": 60, "facts": 30, "kinds": 60}

Stage = Dict[str, Any]


def enabled(who: str) -> bool:
    env = os.getenv("AITOWN3_AMBITION", "").strip()
    if env.lower() in ("0", "false", "no", "off"):
        return False
    return env.lower() in ("", "1", "true", "yes", "on") or who in [n.strip() for n in env.split(",")]


# ---------- 存取 ----------

def load(world: Any, who: str) -> Dict[str, Any]:
    rows = world.run_query(f"MATCH (p:Person {{name: $n}}) RETURN p.{PROP} AS a", n=who) or []
    try:
        got = json.loads(rows[0].get("a") or "{}") if rows else {}
    except ValueError:
        return {}
    return got if isinstance(got, dict) and all("of" in s for s in got.get("stages") or []) else {}


def _save(world: Any, who: str, a: Dict[str, Any]) -> None:
    world.run_query(f"MATCH (p:Person {{name: $n}}) SET p.{PROP} = $a", n=who, a=json.dumps(a, ensure_ascii=False))


def running(a: Dict[str, Any]) -> bool:
    return bool(a.get("stages")) and not a.get("done")


# ---------- 什么时候想 ----------

def due(world: Any, who: str, *, now: float, events: Any = ()) -> str:
    """该想一次了：缘由（写进提示词）；不用想是 ""。"""
    import todos

    a = load(world, who)
    if a.get("asked") is not None and now - float(a["asked"]) < (
            ASK_AGAIN * 2 ** min(int(a["misses"]), 3) if a.get("misses") else NEXT if a.get("done") else ASK_AGAIN):  # 老想不出来：越问越少
        return ""
    hit = [str(e) for e in events if e]
    if hit:
        return "Something just happened: " + " ".join(hit)[:300]
    if running(a):
        if now - float(a.get("since") or 0.0) < STUCK:
            return ""
        return f"A whole day has gone by without managing this step: {text(a['stages'][a['i']])}."
    wishes = [t for t in todos.load(world, who) if todos.is_own(t) and not t.get("aside") and not t.get("done")]
    if wishes:  # 自己本来就有想做的事（世界里写好的 aims 也是）：先照办，卡久了才想
        old = min(float(t.get("since") or 0.0) for t in wishes)
        return "" if now - old < STUCK else (
            "A whole day has gone by without managing this: " + "; ".join(todos.text(t) for t in wishes[:3]) + ".")
    return "The last goal is reached." if a.get("done") else "There is no goal yet."


# ---------- 他知道什么 ----------

def known(world: Any, who: str) -> Dict[str, Any]:
    """能拿来定目标的：{places, people, things: {名字: {kind, at, holder, state}}, kinds, facts, here, person, held}。"""
    import knowledge

    k = knowledge.load_knowledge(world, who)
    me = dict((world.run_query("MATCH (p:Person {name: $n}) RETURN properties(p) AS p", n=who) or [{"p": {}}])[0]["p"])
    held = {r["n"]: str(r["k"] or "") for r in world.run_query(
        "MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) RETURN i.name AS n, coalesce(i.item_kind, i.archetype, '') AS k "
        "ORDER BY n", n=who) or []}
    if k.omniscient:
        places = {r["n"] for r in world.run_query("MATCH (l:Location) RETURN l.name AS n") or []}
        rows = world.run_query("MATCH (i:Item) RETURN i.name AS n, i.item_kind AS k, i.locked AS locked") or []
        things = {r["n"]: {"kind": str(r["k"] or ""), "state": {} if r["locked"] is None else {"locked": bool(r["locked"])}}
                  for r in rows}
    else:
        places = set(k.places)
        things = {}
        for n, (at, holder) in k.items.items():
            state = dict(k.states[n][0]) if n in k.states else {}
            if n in k.doors:
                state["locked"] = k.doors[n]
            things[n] = {"kind": k.kinds.get(n, ""), "at": at, "holder": holder, "state": state}
    for n, kind in held.items():
        things[n] = {**things.get(n, {"state": {}}), "kind": kind, "holder": who, "at": None}
    fixed = {r["n"] for r in world.run_query("MATCH (i:Item) WHERE i.name IN $n AND (i.portable = false OR toLower(coalesce(i.item_kind, '')) = 'door') RETURN i.name AS n",
                                             n=sorted(things)) or []}
    for n in fixed:
        things[n]["fixed"] = True
    kinds = {t["kind"].lower() for n, t in things.items() if t["kind"] and n not in fixed}
    kinds |= _gettable(me, kinds, {t["kind"].lower() for t in things.values() if t["kind"]})
    for r in world.run_query("MATCH (:Person {name: $n})-[:KNOWS]->(r:Recipe) RETURN r.makes AS m, r.needs AS x", n=who) or []:
        kinds |= {str(x).lower() for x in [r["m"], *knowledge._as_list(r["x"])] if x}  # noqa: SLF001
    from content import get_content

    grows = {str(rpg.get("stock")) for spec in get_content().actions.values()  # 存量会自己长、谁都能采：不是能办成的事
             for rpg in [spec.get("rpg") or {}] if rpg.get("system") == "gather" and rpg.get("stock")}
    for t in things.values():
        t["state"] = {key: v for key, v in t["state"].items() if key not in grows}
    for n, w in knowledge.writings(world, who, things).items():
        things[n]["unread"] = bool(w.get("unread"))
    people = set(k.people) if not k.omniscient else {
        r["n"] for r in world.run_query("MATCH (p:Person) RETURN p.name AS n") or []}
    return {"me": who, "people": people - {who}, "places": places, "things": things, "kinds": kinds, "facts": knowledge.facts_of(world, who, limit=SHOW["facts"]),
            "here": knowledge.current_location(world, who), "person": me, "held": held}


def _gettable(me: Dict[str, Any], have: set, around: set) -> set:
    """照他知道的地方和会的做法，还弄得到哪几类：有菜地就有菜，有木头和工作台就有木板。"""
    from content import get_content
    from knowledge import unknown_actions

    content = get_content()
    hidden = unknown_actions(me, content)
    specs = [(spec.get("rpg") or {}) for name, spec in content.actions.items() if name not in hidden]
    got = set(have)

    def add(made: Any) -> None:
        arch = str((made or {}).get("archetype") or "").lower()
        kind = (made or {}).get("item_kind") or (content.archetypes.get(arch) or {}).get("item_kind") or ""
        got.update(x for x in (arch, str(kind).lower()) if x)

    for rpg in specs:
        if rpg.get("system") == "gather" and str(rpg.get("node") or "").lower() in around:
            add(rpg.get("yield"))
    for _ in range(3):  # 做出来的又能拿去做别的
        for rpg in specs:
            if rpg.get("system") == "craft" and (not rpg.get("station") or str(rpg["station"]).lower() in around) and all(
                    got & set(str(x).lower().split("/")) for x in rpg.get("inputs") or []):
                add(rpg.get("output"))
    return got - set(have)


def _value(raw: Any, like: Any) -> Any:
    """大模型写的值照这个属性原来的类型收：对不上是 None。"""
    if isinstance(like, bool):
        return raw if isinstance(raw, bool) else {"true": True, "false": False}.get(str(raw).strip().lower())
    if isinstance(like, (int, float)):
        try:
            return type(like)(raw)
        except (TypeError, ValueError):
            return None
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def clean(raw: Any, k: Dict[str, Any]) -> Tuple[Optional[Stage], str]:
    """大模型写的一个阶段 → (照规矩写好的, "")；不行的 → (None, 为什么)。"""
    if not isinstance(raw, dict) or not raw.get("state"):
        return None, "a stage needs of, state and value"
    me, state, value = k["me"], str(raw["state"]).strip(), raw.get("value")
    if state == HAS and str(raw.get("of") or "").strip().lower() in {n.lower() for n in k["things"]} and str(value) in (
            me, *k["people"]):
        raw, value = {**raw, "of": value}, raw["of"]  # 「信 · has · Nora」：说反了
    people = {n.lower(): n for n in (me, *k["people"])}
    things = {n.lower(): n for n in k["things"]}
    places = {n.lower(): n for n in k["places"]}
    said = str(raw.get("of") or me).strip()
    of = people.get(said.lower()) or things.get(said.lower())
    if of is None:
        return None, f"{said} is not a known person or thing"
    person, low = of in people.values(), str(value or "").strip().lower()
    if state == AT:
        if low not in places:
            return None, f"{value or '?'} is not a known place"
        if person and of != me:
            return None, f"{of} decides where to go"
        if not person and k["things"][of].get("fixed"):
            return None, f"{of} cannot be moved"
        return {"of": of, "state": AT, "value": places[low]}, ""
    if state == HAS:
        if not person:
            return None, f"{of} is not a person"
        if low in things:
            return (None, f"{things[low]} cannot be picked up") if k["things"][things[low]].get("fixed") else (
                {"of": of, "state": HAS, "value": things[low], "count": 1}, "")
        try:
            n = max(1, min(MAX_COUNT, int(raw.get("count") or 1)))
        except (TypeError, ValueError):
            n = 1
        low = low.removeprefix("kind:").replace(" ", "_")
        low = low if low in k["kinds"] or not low.endswith("s") else low[:-1]  # logs → log
        return ({"of": of, "state": HAS, "value": f"kind:{low}", "count": n}, "") if low in k["kinds"] else (
            None, f"{value or '?'} is not a known thing or kind of thing")
    if state == KNOWS:
        about = things.get(low) or places.get(low) or (people.get(low) if low != me.lower() else None)
        if of != me:
            return None, f"only what {me} knows can be a stage"
        return ({"of": me, "state": KNOWS, "value": about}, "") if about else (
            None, f"{value or '?'} is not a known thing, place or person")
    has = {} if person else k["things"][of].get("state") or {}
    if state not in has:
        return None, f"{of} has no known state '{state}'" + (f" (known: {', '.join(has)})" if has else ": leave that stage out")
    got = _value(value, has[state])
    return (None, f"{value!r} is no value for {of} {state}") if got is None else ({"of": of, "state": state, "value": got}, "")


# ---------- 阶段 ----------

def text(s: Stage) -> str:
    v = s["value"]
    v = v.removeprefix("kind:") if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return f"{s['of']} · {s['state']} · {v}" + (f" × {s['count']}" if s.get("count", 1) > 1 else "")


def condition(s: Stage, who: str) -> Dict[str, Any]:
    """阶段 → 规划器和规则都认的那种条件（graph_ops.check_condition）。"""
    of, state, v = s["of"], s["state"], s["value"]
    if state == AT:
        return {"op": "person_at", "person": of, "location": v} if of == who else {"op": "item_at", "item": of, "location": v}
    if state == HAS:
        return {"op": "has_item", "person": of, "item": v, **({"count": s["count"]} if s["count"] > 1 else {})}
    if state == KNOWS:
        return {"op": "knows_about", "person": of, "about": v, "had": int(s.get("had") or 0)}
    return {"op": "prop_eq", "entity": of, "label": "Item", "prop": state, "value": v}


def met(world: Any, who: str, s: Stage) -> bool:
    """这条状态成立了没有：在眼前的照实，不在的照他记得的。"""
    import purpose

    return purpose.believes(world, who, condition(s, who))


def _had(world: Any, who: str, s: Stage) -> Stage:
    """知道 · X 说的是「再多知道一点」：记下眼下已经知道几件。"""
    import knowledge

    return {**s, "had": len(knowledge.known_about(world, who, s["value"]))} if s["state"] == KNOWS else s


def goal_of(world: Any, who: str, s: Stage, why: str = "") -> Dict[str, Any]:
    """阶段 → 清单上的目标。都是「让这条状态成立」；自己去哪、自己要什么换成原有的说法，它们各有各的找线索的办法。"""
    g: Dict[str, Any] = {"reason": why, "source": "ambition"}
    if s["of"] == who and s["state"] == AT:
        return {**g, "goal": "Go to location", "target_entity": s["value"]}
    if s["of"] == who and s["state"] == HAS and s["count"] == 1:
        return {**g, "goal": "Collect item", "target_entity": s["value"]}
    cond = condition(s, who)
    cond.pop("count", None)  # 要几件的一次只排再多一件，够数为止（advance）：一口气排十件，规划器要算很久
    return {**g, "goal": "Achieve", "target_entity": None, "conditions": [cond]}


# ---------- 问大模型 ----------

def _prompt(world: Any, who: str, k: Dict[str, Any], why: str, wrong: List[str]) -> str:
    import todos

    p, a = k["person"], load(world, who)
    about = "\n".join(f"- {label}: {p[key]}" for label, key in (
        ("Personality", "personality"), ("Background", "background"), ("Wants", "goal"), ("Longs for", "desire"),
        ("Fears", "fear"), ("Role", "role")) if p.get(key) and "→" not in str(p[key]))  # goal 跑起来以后写的是眼下在办的那步

    def thing(n: str, t: Dict[str, Any]) -> str:
        bits = [t["kind"]] if t.get("kind") else []
        bits += [f"held by {t['holder']}"] if t.get("holder") else [f"at {t['at']}"] if t.get("at") else []
        bits += [f"{key}={json.dumps(v, ensure_ascii=False)}" for key, v in (t.get("state") or {}).items()]
        bits += ["cannot be picked up"] if t.get("fixed") else []
        bits += ["not read yet"] if t.get("unread") else []
        return f"{n} ({', '.join(bits)})" if bits else n

    states = [f'{{"of":"{n}","state":"{key}"}} (now {json.dumps(v, ensure_ascii=False)})'
              for n, t in sorted(k["things"].items()) for key, v in (t.get("state") or {}).items()][:SHOW["things"]]
    mine = sorted(k["things"].items(), key=lambda x: (x[1].get("holder") != who, not x[1].get("unread"), x[0]))
    wishes = [todos.text(t) for t in todos.load(world, who) if not t.get("aside")]
    import inquiry

    asking = "".join(f"{x}\n" for x in inquiry.lines(world, who))
    now = f"Current goal: {a['want']} (stages: {'; '.join(text(s) for s in a['stages'])}; now at stage {a['i'] + 1})\n" \
        if running(a) else ""
    if a.get("past"):
        now += f"Already achieved, do not repeat: {'; '.join(x['want'] for x in a['past'])}\n"
    return (
        f"Decide what {who} sets out to achieve over the next days, and the stages that lead there.\n{about}\n"
        f"Why now: {why}\n{now}"
        f"{asking}"
        f"Already on their list: {'; '.join(wishes) or 'nothing'}\n"
        f"Where they are: {k['here']}\n"
        f"Places they know: {', '.join(sorted(k['places'])[:SHOW['places']])}\n"
        f"People they know: {', '.join(sorted(k['people'])[:SHOW['people']]) or 'nobody'}\n"
        f"Things they know: {'; '.join(thing(n, t) for n, t in mine[:SHOW['things']]) or 'none'}\n"
        f"Kinds of things they can get: {', '.join(sorted(k['kinds'])[:SHOW['kinds']]) or 'none'}\n"
        f"What they have learnt: {' '.join(str(f.get('text') or f['name']) for f in k['facts']) or 'nothing yet'}\n\n"
        "Pick one goal that comes from who this person is: their own work, wishes and worries. Something they merely know of "
        "is no reason to go after it, and other people's things are not theirs to take. "
        "If they already want something, work towards that.\n"
        f"Give 1 to {MAX_STAGES} stages, in order. A stage is one state that should come true, written as "
        '{"of": WHO or THING, "state": STATE, "value": VALUE}. States:\n'
        f'- at: {{"of":"{who}","state":"at","value":PLACE}}; also for a thing that should be somewhere\n'
        f'- has: {{"of":"{who}","state":"has","value":THING or KIND,"count":N}}; also for someone else who should have it\n'
        f'- knows: {{"of":"{who}","state":"knows","value":THING, PLACE or PERSON}}: {who} finds out more about it, '
        "or reads what is marked \"not read yet\"\n"
        + (f"- a state of a thing, with the value it should get. Only these exist: {'; '.join(states)}\n" if states else "") +
        "Write only the results, not how to get there: routes, keys, asking around and buying are worked out elsewhere. "
        "The last stage is the goal itself. Fewer is better: leave out anything already true and anything the goal does not need.\n"
        "Copy names exactly from the lists above. What is not listed is not known to them: never use it.\n"
        + (f"Your last answer did not work: {'; '.join(wrong)}. Choose again.\n" if wrong else "")
        + 'Answer with JSON only: {"goal": "one short sentence", "why": "one short sentence", "stages": [...]}')


def _hopeless(world: Any, who: str, s: Stage, engines: Any) -> str:
    """怎么都做不到、连缺什么都说不出来：原因。知道缺什么的不算，那正是要去打听的。"""
    from goal_feasibility import assess_goal

    try:
        res = assess_goal(world, who, goal_of(world, who, s), engines=engines)
    except Exception as e:  # noqa: BLE001
        logger.debug("ambition stage not checked: %s", e)
        return ""
    return "" if res.ok or res.gaps else f"no way to {text(s)}: {str(res.reason)[:120]}"


def think(world: Any, who: str, why: str, *, engines: Any = None) -> Optional[Dict[str, Any]]:
    """{want, why, stages}；想不出能用的是 None。不改世界。"""
    from llm_router import invoke_primary
    from rule_extensions import _parse_json

    k = known(world, who)
    did = {s for x in load(world, who).get("past") or [] for s in x["stages"]}
    wrong: List[str] = []
    for last in (False, True):
        try:
            data = _parse_json(str(invoke_primary(
                _prompt(world, who, k, why, wrong), system="You plan for a character in a simulated world. JSON only.",
                max_tokens=500, timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30"))) or ""))
        except Exception as e:  # noqa: BLE001
            logger.debug("ambition: %s", e)
            return None
        raw = (data or {}).get("stages")
        wrong = [] if isinstance(raw, list) and raw else ["no stages"]
        stages: List[Stage] = []
        for r in (raw if isinstance(raw, list) else [])[:MAX_STAGES]:
            s, bad = clean(r, k)
            if s is None:
                wrong.append(bad)
                continue
            s = _had(world, who, s)
            if s not in stages and not met(world, who, s):
                bad = _hopeless(world, who, s, engines)
                if bad:
                    wrong.append(bad)
                else:
                    stages.append(s)
        if not stages:
            wrong = wrong or ["every stage is already true"]
        elif all(text(s) in did for s in stages):
            wrong, stages = ["that has been achieved before: pick something new"], []
        if stages and (last or not wrong):  # 改过一次还有写错的：去掉那几条，中间缺的步骤规划器自己会补
            return {"want": str(data.get("goal") or "").strip()[:160] or text(stages[-1]),
                    "why": str(data.get("why") or "").strip()[:160], "stages": stages}
    return None


# ---------- 记下来、往下走 ----------

def adopt(world: Any, who: str, got: Optional[Dict[str, Any]], *, now: float) -> bool:
    """think 的结果记下来。没想出来的只记下问过了，过一阵再问。"""
    old = load(world, who)
    if not got:
        _save(world, who, {**old, "asked": now, "misses": int(old.get("misses") or 0) + 1})
        return False
    a = {**got, "i": 0, "asked": now, "past": list(old.get("past") or [])}
    _start(world, who, a, now=now, mine=str(old.get("key") or "") if running(old) else "")
    return True


def _drop(world: Any, who: str, key: str) -> None:
    import todos

    if any(todos.key(t) == key and todos.is_own(t) for t in todos.load(world, who)):
        todos.close(world, who, key)


def _start(world: Any, who: str, a: Dict[str, Any], *, now: float, mine: str = "") -> None:
    """把第 i 个阶段放上清单；已经成了的跳过，都成了就是办完了。
    清单上本来就有的那条（世界里写好的 aims）只是借用：不记 key，换目标时不会把它拿掉。
    mine：换掉的那个目标放上去的那条；新的还是同一件就留着（卡在哪、试过哪里都记在上面），不是就拿掉。"""
    import intents

    while a["i"] < len(a["stages"]):
        a["stages"][a["i"]] = s = _had(world, who, a["stages"][a["i"]])
        if not met(world, who, s):
            break
        a["i"] += 1
    a["since"], a["key"], a["held"] = now, "", 0
    if a["i"] >= len(a["stages"]):
        a["done"] = True
        a["past"] = [*(a.get("past") or []), {"want": a["want"], "stages": [text(s) for s in a["stages"]]}][-MAX_PAST:]
    else:
        goal = goal_of(world, who, a["stages"][a["i"]], a.get("why") or a["want"])
        had = intents.find(world, who, goal)
        key = intents.ensure(world, who, goal, now=now)
        a["key"] = "" if had and had != mine else key
    if mine and a["key"] != mine:
        _drop(world, who, mine)
    _save(world, who, a)


def advance(world: Any, who: str, *, now: float) -> str:
    """眼前这个阶段成了就换下一个。返回要记进日志的一句；没变是 ""。"""
    import intents
    import purpose

    a = load(world, who)
    if not running(a):
        return ""
    s = a["stages"][a["i"]]
    if not met(world, who, s):
        n = purpose._held(world, who, condition(s, who)) if s.get("count", 1) > 1 else 0  # noqa: SLF001
        if n > int(a.get("held") or 0):  # 又多了几件：不算卡着
            a.update(held=n, since=now)
            _save(world, who, a)
        goal = goal_of(world, who, s, a.get("why") or a["want"])
        if not intents.find(world, who, goal):  # 从清单上掉了（以为办完了、其实没有）：放回去
            intents.ensure(world, who, goal, now=now)
        return ""
    if a.get("key"):
        _drop(world, who, a["key"])
    a["i"] += 1
    _start(world, who, a, now=now)
    return f"Goal reached: {a['want']}" if a.get("done") else f"Next stage: {text(a['stages'][a['i']])}"
