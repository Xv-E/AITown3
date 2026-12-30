"""大目标：大模型替一个人想好要达成什么、眼下先办成哪一件；怎么做仍由规划器算（规则 + 大模型说话那一档）。

  due      眼下该不该想一次：没有想做的事 / 上一个办完了 / 卡了一整天 / 刚出了大事。返回缘由，不用想是 ""
  think    问大模型一次，照他知道的核对；不行就把原因告诉它，让它换一件。只读，可以放到后台
  adopt    记下来，第一个阶段放上他的清单（intents.ensure，和自己起的念头一样办）
  advance  眼前这件成了没有；成了就带着新知道的事再想下一件

想的时候凭什么：人设、知道的事、清单，还有经历（past_life）：记得的往事和聊过的话、对打过交道的人怎么看（关系档案）。
经历只影响想要什么；能说到的名字仍然只有他知道的那些，加上聊到过的、拿得走的那几类东西（_spoken_of）。

大模型只写「做什么 + 对什么」（VERBS：go / get / give / look / ask / open / use，或者一个动作的名字），看不到内部的状态：
_next 照内容里写好的动作和效果，换成下面这种状态交给规划器。说得不够清楚的（use 一样有好几种用法的东西、
又去一趟去过的地方）列出能做的几样，再让它选一个（_choose）。

存下来的一个阶段就是一条要让它成立的状态：谁 · 什么状态 · 值，跟图里的边和属性是一回事（condition 换成规划器的条件）：
  Nora · at · StarRoom      Lia · has · bread × 2      EstateGate · locked · false      Nora · knows · StarRoom
也可以是做一个动作（Perform action 能点名的那些，goal_terms.performable_actions）：Nora · does · bow Lia。做成过才算（did 记下结果）。
也可以是去问一个人（Gain information）：Nora · asks · Lia about StarRoom。问过才算；对方怎么答由规则推。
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
DOES = "does"      # 他自己做一个动作：value 动作名，args 要点名的
USE_ON = "use_on"  # DOES 的一种：把一类东西用在一样东西上（木头送上工地），args 是 [东西, 哪一类]，times 几次
INTERACT = "interact"  # DOES 的一种：用一样东西自己的动作（item script），args 是 [东西, 哪个动作]
ASKS = "asks"      # 他去问一个人：value 是谁，about 是关于哪个人、东西、地方
TRIES = 3          # 一次最多问几遍
MAX_COUNT = 10
MAX_PAST = 8       # 记得最近办完的几件，不再定一样的
STUCK = 300.0      # 一个阶段（或者自己的一件心事）这么久（一天）没成：重新想
NO_WAY_ON = 75.0   # 眼前的阶段卡着、清单上说现在做不了：这么久（六个钟头）就重新想
ASK_AGAIN = 75.0   # 刚想过的，这么久（六个钟头）之内不再想
NEXT = 12.5        # 眼前这步做不了：歇一个钟头就想下一个
GO_ON = 1.0        # 办成了一件：接着想下一件（留一点间隔，免得一拍问一次）
EVENTS = ("hurt", "conflict")  # 出了这些事就重新想想
MEMORIES = 10      # 提示词里最多几条往事
MEMORY_CHARS = 220
MEMORY_KINDS = ("dialogue", "promise", "favor", "observation")  # 自己走了几步路（action）不算经历，学到的事（fact）另外列着
PEOPLE = 4         # 最挂在心上的几个人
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
    no = _refused(world, who, a) if running(a) else ""
    # 办成了一件就接着想下一件；眼前这步做不了，歇一个钟头再想，不干等；老想不出来的越问越少
    misses = min(int(a.get("misses") or 0), 3)
    rest = GO_ON if a.get("done") and not misses else (NEXT if a.get("done") or no else ASK_AGAIN) * 2 ** misses
    if a.get("asked") is not None and now - float(a["asked"]) < rest:
        return ""
    hit = [str(e) for e in events if e]
    if hit:
        return "Something just happened: " + " ".join(hit)[:300]
    if running(a):
        if no:  # 做不了的原因已经知道了：不用等上一天，换个先后
            return f"This can't be done yet: {words(a['stages'][a['i']])}: {no}. Something else has to come first."
        old, step = now - float(a.get("since") or 0.0), words(a["stages"][a["i"]])
        if old >= STUCK:
            return f"A whole day has gone by without managing this step: {step}."
        why = _in_the_way(world, who, a).get("missing") if old >= NO_WAY_ON else ""
        return f"Hours have gone by and there is still no way to do this: {step} ({why}). Try something else first." if why else ""
    wishes = [t for t in todos.load(world, who) if todos.is_own(t) and not t.get("aside") and not t.get("done")]
    if wishes:  # 自己本来就有想做的事（世界里写好的 aims 也是）：先照办，卡久了才想
        old = min(float(t.get("since") or 0.0) for t in wishes)
        return "" if now - old < STUCK else (
            "A whole day has gone by without managing this: " + "; ".join(todos.text(t) for t in wishes[:3]) + ".")
    return "The last thing they set out to do is done." if a.get("done") else "There is no goal yet."


# ---------- 他知道什么 ----------

def heat(world: Any, who: str) -> Dict[str, float]:
    """跟他眼下要弄清、要办成的那样东西多近（leads.heat）：先看正在办的这一步，没有就看刚办完的，再没有才看人设里的心愿。"""
    import leads

    a, past = load(world, who), []
    if running(a):
        past.append([text(a["stages"][a["i"]]), a["want"]])
    past += [[p.get("want"), *p.get("stages", [])] for p in reversed(a.get("past") or [])][:1]
    me = (world.run_query("MATCH (p:Person {name: $n}) RETURN p.desire AS d, p.background AS b", n=who) or [{}])[0]
    for texts in [*past, [me.get("d"), me.get("b")]]:
        start = [x for x in leads.seeds(world, texts) if x != f"Person:{who}"]
        if start:
            return leads.heat(world, who, start)
    return {}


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
    hot = heat(world, who)
    people = set(k.people) if not k.omniscient else {
        r["n"] for r in world.run_query("MATCH (p:Person) RETURN p.name AS n") or []}
    return {"me": who, "people": people - {who}, "places": places, "things": things, "kinds": kinds, "facts": sorted(knowledge.facts_of(world, who), key=lambda f: -hot.get(f"Fact:{f['name']}", 0.0)),
            "heat": hot, "here": knowledge.current_location(world, who), "person": me, "held": held,
            "been": {r["n"] for r in world.run_query("MATCH (:Person {name: $n})-[:VISITED]->(l:Location) RETURN l.name AS n", n=who) or []}}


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


def _actions(me: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """他知道的、能点名做的动作：{名字: goal_terms.performable_actions 里的那条}。"""
    from content import get_content
    from goal_terms import performable_actions
    from knowledge import unknown_actions

    hidden = {*unknown_actions(me, get_content()), "work"}  # 上工归日程管；写进大目标只会拿来凑数，一干就是几个小时
    return {a["name"]: a for a in performable_actions() if a["name"] not in hidden}


def _ends(me: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """要单独列给大模型看的动作：做它本身就是目的（指认、鞠躬）。让人得到东西、知道事情、改变东西状态的不用列，写结果就行；
    一做好几个钟头的（睡觉）归日程管。没列的它写了也照样收（_clean_action）。"""
    from content import get_content

    specs = get_content().actions

    def by_result(spec: Dict[str, Any]) -> bool:
        return bool(spec.get("enter_state")) or any(
            e.get("op") != "set_prop" or e.get("label") != "Person" for e in spec.get("effects") or [])

    return {n: a for n, a in _actions(me).items() if not by_result(specs.get(n) or {})}


def _clean_action(raw: Dict[str, Any], k: Dict[str, Any]) -> Tuple[Optional[Stage], str]:
    name, *rest = str(raw.get("value") or "").split() or [""]  # 「accuse Lorn」写在一起的，跟清单上显示的一样
    act = _actions(k["person"]).get(name.lower())
    if act is None:
        return None, f"{raw.get('value') or '?'} is not an action {k['me']} can do"
    said = raw.get("args") or rest
    said = said if isinstance(said, list) else [said]
    if len(said) != len(act["args"]):
        return None, f"{act['name']} needs args: {', '.join(kind for _, kind in act['args']) or 'none'}"
    args = []
    for x, (_, kind) in zip(said, act["args"]):
        names = {"Person": k["people"], "Item": k["things"], "Location": k["places"]}.get(kind)
        hit = str(x) if names is None else next((n for n in names if n.lower() == str(x).strip().lower()), None)
        if hit is None:
            return None, f"{x} is not a known {kind.lower()}"
        args.append(hit)
    return {"of": k["me"], "state": DOES, "value": act["name"], "args": args}, ""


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
    if state not in (AT, HAS, KNOWS, ASKS, DOES) and state not in ((k["things"].get(of) or {}).get("state") or {}):
        verb = next((n for n in _actions(k.get("person") or {}) if state.lower() in (n.lower(), n.lower() + "s")), "")
        if verb:  # 「Quill · read · 信」「信 · read · true」：意思就是去做这个动作
            args = raw.get("args") or value
            named = [x for x in (args if isinstance(args, list) else [args]) if str(x).strip().lower() in {**people, **things, **places}]
            raw, of, state = {**raw, "value": verb, "args": named or ([of] if of != me else [])}, me, DOES
    person, low = of in people.values(), str(value or "").strip().lower()
    if state == ASKS:
        about = str(raw.get("about") or "").strip().lower().removeprefix("the ")
        whom, what = people.get(low), things.get(about) or places.get(about) or people.get(about)
        if of != me or whom is None or whom == me:
            return None, f"{me} can only ask someone they know"
        return ({"of": me, "state": ASKS, "value": whom, "about": what}, "") if what else (
            None, f"{raw.get('about') or '?'} is not a known person, thing or place to ask about")
    if state == DOES:
        return _clean_action(raw, k) if of == me else (None, f"{of} decides what to do")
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


# ---------- 大模型写的「做什么 + 对什么」→ 一条状态 ----------

_VERBS = ("go", "get", "give", "look", "ask", "open", "use")
SAME = {"read": "look", "find": "look", "visit": "go", "fetch": "get", "take": "get", "bring": "give", "talk": "ask", "unlock": "open"}


def _find(name: Any, *groups: Any) -> str:
    low = str(name or "").strip().lower()
    return next((n for g in groups for n in g if n.lower() == low), "")


def _options(world: Any, k: Dict[str, Any], item: str) -> List[Tuple[str, Stage]]:
    """他知道的、眼下能对这样东西做的：[(说法, 办成了是哪条状态)]。上面有没读过的字：先只有去看，免得替他解开。"""
    from item_scripts import load_item_script

    t, me = k["things"].get(item) or {}, k["me"]
    if t.get("unread"):
        return [(f"look at {item}", {"of": me, "state": KNOWS, "value": item})]
    out: List[Tuple[str, Stage]] = []
    if (t.get("state") or {}).get("locked") is True:
        out.append((f"open {item}", {"of": item, "state": "locked", "value": False}))
    for a in load_item_script(world, item).get("actions") or []:
        if not isinstance(a, dict) or not a.get("id"):
            continue
        # 第一条改状态的效果就是这个动作的结果；改的是他不知道的东西，或者不改状态的，就照动作本身去做
        e = next((e for e in a.get("effects") or [] if e.get("op") == "set_prop" and e.get("label", "Item") == "Item"), None)
        of = item if e and e.get("entity") in ("@target", "@item") else (e or {}).get("entity")
        if e and of in k["things"] and not isinstance(e.get("value"), (dict, list)) and not str(e.get("value")).startswith("@"):
            if (k["things"][of].get("state") or {}).get(e["prop"]) == e.get("value"):
                continue  # 已经是那样了
            s = {"of": of, "state": e["prop"], "value": e.get("value")}
        else:
            s = {"of": me, "state": DOES, "value": INTERACT, "args": [item, str(a["id"])]}
        if all(s != x for _, x in out):
            out.append((f"{a.get('label') or a['id']} ({item})", s))
    return out + [(f"use {x} on {item}", {"of": me, "state": DOES, "value": USE_ON, "args": [item, x], "times": 1}) for x in _takes(world, k, item)]


def _takes(world: Any, k: Dict[str, Any], item: str) -> List[str]:
    """照他知道的，眼下往这样东西上用哪几类有用：工地还缺木头就有 log，不缺了就没有。他还不知道的用法不算。"""
    import leads
    import rules_known
    from content import get_content
    from item_chain import KIND_PREFIX, Recipe, load_world_view, preconditions_hold

    t = k["things"].get(item) or {}
    if not t.get("kind") or t["kind"].lower() == "door":  # 门有自己的说法：open
        return []
    if "view" not in k:
        k["view"] = load_world_view(world, viewer=k["me"])
        k["hide"] = set() if leads._knows_all(world, k["me"]) else rules_known.hidden(world, k["me"])  # noqa: SLF001
    seen = k["view"].items.get(item)
    out: List[str] = []
    for kind in [x[len(KIND_PREFIX):] for x in (seen.accepts() if seen else []) if x.startswith(KIND_PREFIX)]:
        if kind not in k["kinds"] or rules_known.hides("", kind, item, k["hide"]):
            continue
        ways = [e for a in get_content().archetypes.values() if str(a.get("item_kind") or "").lower() == kind
                for e in a.get("effects_on") or [] if str(e.get("target") or "").lower() in (item.lower(), KIND_PREFIX + t["kind"].lower())]
        if any(preconditions_hold(k["view"], Recipe(tool=kind, target=item, preconditions=e.get("preconditions") or []), k["me"]) for e in ways):
            out.append(kind)
    return out


def _next(world: Any, k: Dict[str, Any], raw: Any, last: bool) -> Tuple[List[Tuple[str, Stage]], str]:
    """大模型写的那一件 → ([(说法, 状态)], "")：不止一个就是说得不够清楚，要它再选；不行的 → ([], 为什么)。
    last：最后一遍了，去过的地方找不到事做也照去。"""
    if not isinstance(raw, dict) or not str(raw.get("do") or "").strip():
        return [], 'write "next" as {"do": VERB, "to": NAME, "about": NAME or null}'
    me = k["me"]
    verb, *rest = str(raw["do"]).strip().split()
    verb = verb.lower()
    to, about = str(raw.get("to") or " ".join(x for x in rest if x.lower() not in ("to", "at", "the"))).strip(), raw.get("about")
    names = {*_VERBS, *SAME}
    verb = verb if verb in names or verb not in {n + "s" for n in names} else verb[:-1]
    own = verb in _actions(k["person"]) and verb not in _VERBS
    verb = SAME.get(verb, verb)
    if verb in ("give", "use") and _find(about, k["things"]) and _takes(world, k, _find(about, k["things"])):
        to, about = about, to  # 「use log about WorkshopSite」：说反了
    if verb == "give" and _find(to, k["things"]) and _takes(world, k, _find(to, k["things"])):
        verb = "use"  # 把木头「给」工地
    if verb in ("open", "use"):
        item = _find(to, k["things"])
        if not item:
            return [], f"{to or '?'} is not a known thing"
        got = _options(world, k, item)
        if verb == "open":
            got = [x for x in got if x[1]["state"] == "locked"] or got
        with_ = str((k["things"].get(_find(about, k["things"])) or {}).get("kind") or about or "").lower()
        put = [x for x in got if x[1].get("value") == USE_ON and x[1]["args"][1] in (with_, with_.removesuffix("s"))]
        if put:  # 说了用什么、几次
            try:
                put[0][1]["times"] = max(1, min(int(raw.get("count") or 1), MAX_COUNT))
            except (TypeError, ValueError):
                pass
            return put[:1], ""
        return got, "" if got else f"there is nothing {me} knows of to do with {item} now"
    if verb == "go":
        place = _find(to, k["places"])
        if place and place in (k.get("been") or ()) and place != k["here"]:  # 去过的：到了那里本身不会多知道什么，问清去做什么
            got = [x for n, t in sorted(k["things"].items()) if t.get("at") == place for x in _options(world, k, n)]
            if not got and not last:
                return [], f"{me} has been to {place} and knows of nothing left to do there: say what to do, not where to go"
            return [*got, (f"just be at {place}", {"of": me, "state": AT, "value": place})], ""
    count = {"count": raw["count"]} if raw.get("count") else {}
    if verb == "give" and not _find(to, k["people"]) and _find(about, k["people"]):
        to, about = about, to  # 说反了：东西写在前面
    said = {"go": {"state": AT, "value": to}, "get": {"state": HAS, "value": to, **count},
            "give": {"of": to, "state": HAS, "value": about, **count}, "look": {"state": KNOWS, "value": to},
            "ask": {"state": ASKS, "value": to, "about": about}}.get(verb)
    if verb == "ask" and _find(to, k["people"]) and not _find(about, k["things"], k["places"], k["people"]):
        # 「他那晚最后看见谁」：说的是一句话，认里面提到的名字；没提到就是问他自己的事
        said_of = [n for g in (k["things"], k["places"], k["people"]) for n in g if n.lower() in str(about or "").lower()]
        said["about"] = said_of[0] if said_of else _find(to, k["people"])
    if said is None or own and not _find(to, k["things"], k["places"], k["people"]):
        need = len((_actions(k["person"]).get(verb) or {}).get("args") or [])
        said = {"state": DOES, "value": verb, "args": [x for x in (to, about) if x and str(x).lower() != "null"][:need]}
    if verb == "give" and not _find(to, k["people"]):
        return [], f"{to or '?'} is not a known person"
    s, bad = clean({"of": me, **said}, k)
    return ([(words(s), s)], "") if s else ([], bad)


def _choose(who: str, options: List[Tuple[str, Stage]], want: str) -> Optional[Stage]:
    """说得不够清楚：列出能做的几样，让大模型选一个。只有一样就是它。"""
    from llm_router import invoke_primary
    from rule_extensions import _parse_json

    if len(options) == 1:
        return options[0][1]
    listed = "\n".join(f"{i}. {label}" for i, (label, _) in enumerate(options, 1))
    try:
        got = _parse_json(str(invoke_primary(
            f"{who} wants this: {want}\nWhich one of these does {who} do now?\n{listed}\n"
            'Answer with JSON only: {"n": the number}', system="You choose for a character in a simulated world. JSON only.",
            max_tokens=40, timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30"))) or "")) or {}
        n = int(got.get("n") or 0)
    except Exception as e:  # noqa: BLE001
        logger.debug("ambition choice: %s", e)
        return None
    return options[n - 1][1] if 0 < n <= len(options) else None


# ---------- 阶段 ----------

def text(s: Stage) -> str:
    if s["state"] == DOES:
        return " ".join([f"{s['of']} · {DOES} · {s['value']}", *s["args"]]) + (f" ({s['did']})" if s.get("did") else "")
    if s["state"] == ASKS:
        return f"{s['of']} · {ASKS} · {s['value']} about {s['about']}"
    v = s["value"]
    v = v.removeprefix("kind:") if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return f"{s['of']} · {s['state']} · {v}" + (f" × {s['count']}" if s.get("count", 1) > 1 else "")


def words(s: Stage) -> str:
    """跟大模型说起一个阶段：用它自己的那种写法，不露出内部的状态。"""
    of, state, v = s["of"], s["state"], s["value"]
    if state == DOES and v == USE_ON:
        return f"use {s['args'][1]} on {s['args'][0]}" + (f" x{s['times']}" if s.get("times", 1) > 1 else "")
    if state == DOES:
        return " ".join([v, *s["args"]]) + (f" ({s['did']})" if s.get("did") else "")
    if state == ASKS:
        return f"ask {v} about {s['about']}"
    if state == AT:
        return f"{of} at {v}"
    if state == HAS:
        return f"{of} has {str(v).removeprefix('kind:')}" + (f" x{s['count']}" if s.get("count", 1) > 1 else "")
    if state == KNOWS:
        return f"look into {v}"
    if state == "locked":
        return f"{'lock' if v else 'open'} {of}"
    return f"{of}: {_shown(state, v)}"


def _shown(state: str, v: Any) -> str:
    """一个状态写给大模型看：locked=true → closed，lit=false → not lit。"""
    if state == "locked":
        return "closed" if v else "open"
    return (state if v else f"not {state}") if isinstance(v, bool) else f"{state} {v}"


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

    if s["state"] == ASKS:
        return bool(s.get("did"))
    if s["state"] == DOES:
        return bool(s.get("did")) or _nothing_more(world, who, s)
    return purpose.believes(world, who, condition(s, who))


def _nothing_more(world: Any, who: str, s: Stage) -> bool:
    """这个动作早就做过、再做也没有意义（已经读过的信）。"""
    from goal_feasibility import assess_goal

    try:
        return bool(assess_goal(world, who, goal_of(world, who, s)).already_satisfied)
    except Exception as e:  # noqa: BLE001
        logger.debug("ambition action not checked: %s", e)
        return False


def _nothing_left(s: Stage, k: Dict[str, Any]) -> str:
    """想多知道一点的那样东西，在哪早知道、上面也没有没读过的：再打听只会问「它在哪」。怎么跟大模型说；不是这样就是 ""。"""
    t = (k["things"].get(s["value"]) or {}) if s["state"] == KNOWS else {}
    return "" if not (t.get("at") or t.get("holder")) or t.get("unread") else (
        f"there is nothing more to find out from {s['value']} itself: ask someone what they can tell about it, "
        "or go for something else")


def _in_the_way(world: Any, who: str, a: Dict[str, Any]) -> Dict[str, Any]:
    """眼前这个阶段在清单上那条卡在哪（deps.clue）；没卡着是空的。"""
    import deps
    import todos

    goal = todos.own_key(goal_of(world, who, a["stages"][a["i"]]))
    t = next((t for t in todos.load(world, who) if todos.key(t) == goal), None)
    return (deps.clue(t) or {}) if t else {}


def _refused(world: Any, who: str, a: Dict[str, Any]) -> str:
    """眼前这个阶段是做一个动作，而它现在还做不了：清单上记着的原因。"""
    if a["stages"][a["i"]]["state"] != DOES:
        return ""
    c = _in_the_way(world, who, a)
    return "" if c.get("gaps") else str(c.get("missing") or "")  # 知道缺什么的，照旧去打听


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
    if s["state"] == ASKS:
        import leads

        return {**g, "goal": "Gain information", "target_entity": s["value"], "about": leads.node(s["about"]),
                "topic": f"anything about {s['about']}"}
    if s["state"] == DOES and s["value"] == INTERACT:
        return {**g, "goal": "Interact with", "target_entity": s["args"][0], "interact_action": s["args"][1]}
    if s["state"] == DOES and s["value"] == USE_ON:
        return {**g, "goal": "Use item on", "target_entity": s["args"][0], "item_kind": s["args"][1], "args": [s["args"][1]]}
    if s["state"] == DOES:
        return {**g, "goal": "Perform action", "target_entity": s["value"], "args": list(s["args"])}
    cond = condition(s, who)
    if s["of"] == who and cond.get("count"):
        import purpose

        # 要几件的一次只排比现在多一件，够数为止（advance）：一口气排十件，规划器要算很久；不写数的话，有了一件就算办完
        have = purpose._held(world, who, cond)  # noqa: SLF001
        cond.update(count=min(int(cond["count"]), have + 1), base=have)  # base：count 是总数，不是再多几件
    # 给别人的写明总数：不写的话，他手上有了一件就算成了，剩下的永远送不到
    return {**g, "goal": "Achieve", "target_entity": None, "conditions": [cond]}


# ---------- 问大模型 ----------

def _memories(memory: Any, who: str, query: str) -> List[str]:
    """跟 query 有关的往事 + 最近的几条，旧的在前。"""
    from routine import memory_line

    if memory is None:
        return []
    half = MEMORIES // 2
    try:
        recent = [m for m in memory.list(who) if (m.get("metadata") or {}).get("type") in MEMORY_KINDS][-half:]
        found = [m for kind in MEMORY_KINDS for m in memory.search(who, query, top_k=half, where={"type": kind}) or []]
    except Exception as e:  # noqa: BLE001
        logger.debug("ambition memories: %s", e)
        return []
    got: Dict[str, Any] = {}
    for m in [*recent, *sorted(found, key=lambda m: float(m.get("distance") or 0.0))]:
        if len(got) < MEMORIES and str(m.get("text") or "").strip():
            got.setdefault(str(m["text"]).strip(), m)
    return [memory_line(m)[:MEMORY_CHARS] for m in sorted(got.values(), key=lambda m: float(
        (m.get("metadata") or {}).get("t") or 0.0))]


def _spoken_of(past: str) -> set:
    """往事里提到的、真有的、拿得走的几类东西：听人说过面包，就想得到去弄面包。弄不弄得到由规划器说（_hopeless）。"""
    import re

    from content import get_content

    words = set(re.findall(r"[a-z_]+", past.lower()))
    return {x for arch, a in get_content().archetypes.items() if a.get("portable")
            for x in (str(arch).lower(), str(a.get("item_kind") or arch).lower()) if x in words}


def past_life(world: Any, who: str, memory: Any, why: str) -> str:
    """他的经历：记得的往事、对别人怎么看。没有就是空的。"""
    import dossier

    p = dict((world.run_query("MATCH (p:Person {name: $n}) RETURN properties(p) AS p", n=who) or [{"p": {}}])[0]["p"])
    query = " ".join(str(x) for x in (why, p.get("desire"), p.get("fear"), p.get("question")) if x)
    out = ""
    mem = _memories(memory, who, query)
    if mem:
        out += "What they remember (what people said may be untrue):\n" + "\n".join(f"- {m}" for m in mem) + "\n"
    try:
        people = dossier.describe_all(world, who, PEOPLE)
    except Exception as e:  # noqa: BLE001
        logger.debug("ambition people: %s", e)
        people = ""
    return out + (f"How they feel about people they have dealt with:\n{people}\n" if people else "")


def _asked_lately(world: Any, who: str) -> List[str]:
    """这一天里问过谁什么（leads.asked 记的）。"""
    import knowledge
    import leads

    now = knowledge.load_knowledge(world, who).now
    return [f"{r['n']} about {leads.said(r['k'])}" for r in world.run_query(
        "MATCH (:Person {name: $n})-[e:EXPECTS {rel: 'asked'}]->(p:Person) WHERE e.t > $t RETURN p.name AS n, e.kind AS k "
        "ORDER BY e.t", n=who, t=now - leads.ASK_AGAIN) or []]


def _past_text(x: Dict[str, Any]) -> str:
    """办完了的一件；做了一个动作的，带上那时的结果。"""
    return str(x.get("said") or "") or (x.get("stages") or [x["want"]])[-1]


def _prompt(world: Any, who: str, k: Dict[str, Any], why: str, wrong: List[str], past: str = "") -> str:
    import todos

    p, a = k["person"], load(world, who)
    about = "\n".join(f"- {label}: {p[key]}" for label, key in (
        ("Personality", "personality"), ("Background", "background"), ("Wants", "initial_goal" if p.get("initial_goal") else "goal"), ("Longs for", "desire"),
        ("Fears", "fear"), ("Role", "role")) if p.get(key) and "→" not in str(p[key]))  # goal 跑起来以后写的是眼下在办的那步

    def thing(n: str, t: Dict[str, Any]) -> str:
        bits = [t["kind"]] if t.get("kind") else []
        bits += [f"held by {t['holder']}"] if t.get("holder") else [f"at {t['at']}"] if t.get("at") else []
        bits += [_shown(key, v) for key, v in (t.get("state") or {}).items()]
        bits += ["cannot be picked up"] if t.get("fixed") else []
        takes = [] if t.get("unread") else [s["args"][1] for s in usable.get(n, ()) if s["value"] == USE_ON]
        bits += [f"takes {' / '.join(takes)}"] if takes else []
        bits += ["not read yet"] if t.get("unread") else ["can be used"] if len(usable.get(n, ())) > len(takes) else []
        return f"{n} ({', '.join(bits)})" if bits else n

    # 有自己的动作、而且眼下还有得做的（时钟开了书柜以后就没有了）
    usable = {n: [s for _, s in _options(world, k, n) if s["state"] != KNOWS and s["of"] != n] for n in k["things"]}
    hot = k.get("heat") or {}  # 跟想要的关系近的在前，名单太长时先留它们

    def warm(label: str, names: Any) -> List[str]:
        return sorted(names, key=lambda n: (-hot.get(f"{label}:{n}", 0.0), n))

    mine = sorted(k["things"].items(), key=lambda x: (x[1].get("holder") != who, not x[1].get("unread"), -hot.get(f"Item:{x[0]}", 0.0), x[0]))
    unread = [n for n, t in mine if t.get("unread")][:SHOW["things"]]
    wishes = [todos.text(t) for t in todos.load(world, who) if not t.get("aside")]
    acts = [" ".join([n, *(f"<{kind}>" for _, kind in x["args"])]) + (f": {x['description']}" if x["description"] else "")
            for n, x in _ends(p).items()]
    stuck = why.startswith(("Hours have", "A whole day"))  # due 说的：这一步试了很久都不行
    now = (f"What they were after so far: {a['want']}. When what they have learnt already answers that, it is over and done with: "
           "do not go on proving it, the goal is now what they wanted to know it for\n") if a.get("want") else ""
    if running(a):
        step = words(a["stages"][a["i"]])
        now += f"Tried without getting anywhere, leave it for now and choose something else: {step}\n" if stuck else \
            f"What they are doing about it now: {step}\n"
    lately = _asked_lately(world, who)
    if lately:
        now += f"Already asked today, no use asking again: {'; '.join(lately)}\n"
    if a.get("past"):
        now += f"Already done, do not repeat: {'; '.join(_past_text(x) for x in a['past'])}\n"
    return (
        f"Decide what {who} wants to achieve over the next days, and the one thing {who} does next towards it.\n{about}\n"
        f"Why now: {why}\n{now}"
        + (f"Already on their list: {'; '.join(wishes) or 'nothing'}\n" if not running(a) else "") +
        f"Where they are: {k['here']}\n"
        f"Places they know: {', '.join(warm('Location', k['places'])[:SHOW['places']])}\n"
        f"People they know: {', '.join(warm('Person', k['people'])[:SHOW['people']]) or 'nobody'}\n"
        f"Things they know: {'; '.join(thing(n, t) for n, t in mine[:SHOW['things']]) or 'none'}\n"
        + (f"Of these not read yet: {', '.join(unread)}\n" if unread else "") +
        f"Kinds of things they can get: {', '.join(sorted(k['kinds'])[:SHOW['kinds']]) or 'none'}\n"
        "What they have learnt:\n" + ("\n".join(f"- {f.get('text') or f['name']}" for f in k["facts"][:SHOW["facts"]]) or "- nothing yet") + "\n"
        f"{past}\n"
        "Pick one goal that comes from who this person is and what they have been through: their own work, wishes and worries, "
        "and how others have treated them. Something they merely know of "
        "is no reason to go after it, and other people's things are not theirs to take. "
        "\n"
        "First put together everything they have learnt, not only the latest. "
        + ("While something is still not read yet that could bear on what they want, go and read that first. When nothing is left to read, decide"
           if unread else "Decide") + " from what they know: whoever or whatever several "
        "separate facts point to, not a guess from a single one. "
        "Then do the thing itself, do not go on checking.\n"
        "Give two things: \"end\", the one thing that finishes the goal once it is done (for a goal of finding out who or what, "
        "that is what they then do about it), and \"next\", the one thing that is still needed before it. What comes after is decided "
        "later, with what is learnt by then. Write each as "
        '{"do": VERB, "to": NAME, "about": NAME or null}. VERB is one of these and nothing else:\n'
        "- look: at a THING marked \"not read yet\", or into a PERSON or PLACE to find out more\n"
        "- ask: a PERSON (to) what they know of a PERSON, THING or PLACE (about). For what only people can tell: what they saw, heard or did\n"
        "- open: a THING that is closed\n"
        "- use: a THING marked \"can be used\"; they go up to it and do what can be done with it there. "
        "Or a THING that \"takes\" something (to), with what they put to it (about); add \"count\": N for more than one\n"
        "- get: a THING or a KIND of thing; add \"count\": N for more than one\n"
        "- give: to a PERSON (to) a THING or KIND (about); add \"count\": N for more than one. Getting it first is worked out\n"
        "- go: to a PLACE they have not been to yet. For anywhere else say what to do there instead\n"
        + (f"- or one of these: {'; '.join(acts)}\n" if acts else "") +
        "Going there, keys, buying and whatever else is needed first is worked out elsewhere. "
        "Copy names exactly from the lists above. What is not listed is not known to them: never use it.\n"
        + (f"Your last answer did not work: {'; '.join(wrong)}. Choose something else.\n" if wrong else "")
        + (f"Still not read, so these can tell {who} something new: {', '.join(unread)}. If any of them bears on the goal, "
           "look at that first, before anything else is decided.\n" if unread else "")
        + 'Answer with JSON only: {"weighed": {NAME of each person or thing it could be: "in at most fifteen words, the facts that point to them and those against"}, '
          '"adds_up": "one sentence: which has the most separate facts, and what is still missing", '
          '"goal": "one short sentence: what they want in the end", "why": "one short sentence", '
          '"end": {"do": VERB, "to": NAME, "about": NAME or null}, '
          '"enough": true when several separate facts they already know are enough to do "end" now, false when something is missing, '
          '"next": {"do": VERB, "to": NAME, "about": NAME or null}}')


def _hopeless(world: Any, who: str, s: Stage, engines: Any) -> str:
    """怎么都做不到、连缺什么都说不出来：原因。知道缺什么的不算，那正是要去打听的。"""
    from goal_feasibility import assess_goal

    try:
        res = assess_goal(world, who, goal_of(world, who, s), engines=engines)
    except Exception as e:  # noqa: BLE001
        logger.debug("ambition stage not checked: %s", e)
        return ""
    return "" if res.ok or res.gaps else f"no way to do this: {words(s)}: {str(res.reason)[:120]}"


def think(world: Any, who: str, why: str, *, engines: Any = None, memory: Any = None) -> Optional[Dict[str, Any]]:
    """{want, why, stages}；想不出能用的是 None。不改世界。"""
    from llm_router import invoke_primary
    from rule_extensions import _parse_json

    import knowledge

    k, past = known(world, who), past_life(world, who, memory, why)
    k["kinds"] = set(k["kinds"]) | _spoken_of(past)
    a, now = load(world, who), knowledge.load_knowledge(world, who).now
    # 一天之内办过、之后也没多知道什么的：不再来一遍
    did = {s for x in a.get("past") or [] if x.get("knew", len(k["facts"])) == len(k["facts"]) and now - float(x.get("t") or 0.0) < STUCK
           for s in x["stages"]}
    # 办不成才来重想的那一件：别又是它
    failed = text(a["stages"][a["i"]]) if running(a) and why.startswith(("Hours have", "A whole day", "This can't")) else ""
    wrong: List[str] = []
    for n in range(TRIES):
        try:
            data = _parse_json(str(invoke_primary(
                _prompt(world, who, k, why, wrong, past), system="You plan for a character in a simulated world. JSON only.",
                max_tokens=1200, timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30"))) or "")) or {}
        except Exception as e:  # noqa: BLE001
            logger.debug("ambition: %s", e)
            return None
        want = str(data.get("goal") or "").strip()[:160]
        said = [data["end"]] if data.get("enough") is True and isinstance(data.get("end"), dict) else []  # 够了就直接去了结
        for raw in [*said, data.get("next")]:
            options, bad = _next(world, k, raw, n == TRIES - 1)
            s = _choose(who, options, want) if options else None
            if s is None:
                bad = bad or "it is not clear what to do there"
            else:
                s = _had(world, who, s)
                bad = _nothing_left(s, k) or (
                    f"it is already so: {words(s)}" if met(world, who, s) else
                    f"{words(s)} was done before and nothing new has come up since: pick something new" if text(s) in did and s["value"] != USE_ON else
                    f"{words(s)} is what has not worked: what else has to come first?" if text(s) == failed else
                    _hopeless(world, who, s, engines))
                if not bad:
                    return {"want": want or words(s), "why": str(data.get("why") or "").strip()[:160], "stages": [s]}
            logger.info("ambition %s: %s turned down: %s", who, json.dumps(raw, ensure_ascii=False), bad)
        wrong = [*wrong, bad][-2:]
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
        import knowledge

        steps = [{**s, "did": ""} for s in a["stages"]]
        a["past"] = [*(a.get("past") or []), {"want": a["want"], "stages": [text(s) for s in steps], "said": words(a["stages"][-1]),
                                              "knew": len(knowledge.facts_of(world, who)), "t": now}][-MAX_PAST:]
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
            key = intents.ensure(world, who, goal, now=now)
            if a.get("key") and key != a["key"]:  # 又多了一件，清单上换成了「再多一件」
                _save(world, who, {**a, "key": key})
        return ""
    if a.get("key"):
        _drop(world, who, a["key"])
    a["i"] += 1
    _start(world, who, a, now=now)
    return f"Done: {words(s)}" if a.get("done") else f"Next stage: {text(a['stages'][a['i']])}"


def did(world: Any, who: str, action: str, args: Any, message: str = "") -> None:
    """who 做成了 action(args)：眼前这个阶段说的正是它，就记下结果（met 看它）。"""
    a = load(world, who)
    s = a["stages"][a["i"]] if running(a) else {}
    if s.get("state") == DOES and s["value"] == USE_ON == action and len(args or []) > 2 and str(args[2]) == s["args"][0]:
        import refer

        # 东西用掉就没了：认名字（Log_3）里的那一类
        if str(refer.thing(world, str(args[1]).split("_")[0])[0] or "").lower() == s["args"][1]:
            s["n"] = int(s.get("n") or 0) + 1
            s["did"] = "done" if s["n"] >= int(s.get("times") or 1) else ""
            _save(world, who, a)
        return
    if s.get("state") == DOES and s["value"] == action and set(s["args"]) <= {str(x) for x in args or []}:
        s["did"] = str(message or "").strip()[:200] or "done"
        _save(world, who, a)


def asked(world: Any, who: str, other: str, about: str) -> None:
    """who 问过 other 关于 about（"node:<名字>"）了：眼前这个阶段说的正是它，就算办到。"""
    import leads

    a = load(world, who)
    s = a["stages"][a["i"]] if running(a) else {}
    if s.get("state") == ASKS and s["value"] == other and leads.canon(about) == leads.canon(leads.node(s["about"])):
        s["did"] = "asked"
        _save(world, who, a)
