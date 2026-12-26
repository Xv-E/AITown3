"""
决策目标：大模型选目标时只用这 6 个（加上待办清单上的两个操作），说的是想要的结果，不是步骤。

  Go     到某地（target_entity = 地点），或到某人身边（= 人）；没写去哪 = 去个没去过的地方
  Get    让某人手上有一样东西（target_entity = 东西名或 kind:<种类>；for = 给谁，默认自己；count = 几件）
         怎么弄由规划器定（捡、拿、采、做、买……）；method 只在坚持某种办法时写：
           ask   托人：from = 去当面问的人，不写就挂上委托板（谁送来你付酬劳）
           order 在店里点菜单上的（target_entity = 菜名）
  Use    自己用 / 吃掉一样东西（target_entity）；on = 拿它对着用的那个东西（开门、修东西……）
  Do     做一个动作（target_entity = 动作名，args = 它点名的东西，如 read [Cookbook]）；
         附近列出的临时动作（OakTree.chop）也是 Do：target_entity = chop，args = [OakTree]
  Talk   去找某人说话（target_entity = 人；topic = 想问 / 想告诉他什么）
  Fight  跟某人打（target_entity = 人）

  Do to-do / Set aside to-do / Drop to-do   待办清单上做哪一件 / 先不管哪一件 / 放弃哪一件（args = [序号]），
                          不是目标，是对清单的操作

to_internal 把它换成规划器、待办、规则认的老写法（Go to location、Collect item、Fulfil request……），
后面的代码不用改。老写法大模型写了也照收（原样交下去）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

GO, GET, USE, DO, TALK, FIGHT = "Go", "Get", "Use", "Do", "Talk", "Fight"
DO_TODO, DROP_TODO, ASIDE_TODO = "Do to-do", "Drop to-do", "Set aside to-do"
GOALS = (GO, GET, USE, DO, TALK, FIGHT)
LIST_OPS = (DO_TODO, ASIDE_TODO, DROP_TODO)
ACHIEVE = "Achieve"  # 规划器的条件目标（几件东西）：不让大模型直接写，Get 换过去

# 决策 JSON 里除了 final_goal / target_entity / args / method 之外，这几个目标会用到的字段
EXTRA_FIELDS = ("for", "count", "on", "from", "topic")
# 换成老写法后多出来的字段：要原样带进 goal_data
CARRIED = ("conditions", "near", "topic", "tool_hint", "item_kind", "decision", "ask_from", "when_done")


@dataclass(frozen=True)
class DecisionGoal:
    name: str
    description: str
    example: str


DEFINITIONS: Dict[str, DecisionGoal] = {
    GO: DecisionGoal(GO, "be somewhere: target_entity is a place, or a person to go to; null = somewhere you "
                         "haven't been yet", '{"final_goal":"Go","target_entity":"Market"}'),
    GET: DecisionGoal(GET, "have a thing in someone's hands: target_entity is the thing or kind:<kind>; "
                           '"for" is who gets it (null = you; someone else = bring it to them, only what they '
                           'asked for); "count" how many. The planner finds the way (pick up, take out, gather, '
                           'make, buy). Set "method" only to insist: "ask" = have someone get it for you '
                           '("from" = who you go and ask, null = post it on the job board, you pay whoever brings it), '
                           '"order" = order it from the Menu where you are',
                      '{"final_goal":"Get","target_entity":"kind:canned","for":"Keeper"}'),
    USE: DecisionGoal(USE, 'use up or eat a thing yourself (target_entity, or kind:<kind>); "on" = what you use it '
                           "on (open a door, mend something); missing tools are fetched or made first",
                      '{"final_goal":"Use","target_entity":"DoorKey","on":"VaultDoor"}'),
    DO: DecisionGoal(DO, "do an action: target_entity is the action, args the things it names; a Temporary "
                         "Action listed nearby (OakTree.chop) is target_entity \"chop\", args [\"OakTree\"]",
                     '{"final_goal":"Do","target_entity":"read","args":["Cookbook"]}'),
    TALK: DecisionGoal(TALK, 'go and talk to someone (target_entity); "topic" = what you want to ask or tell them',
                       '{"final_goal":"Talk","target_entity":"Bea","topic":"what the letter says"}'),
    FIGHT: DecisionGoal(FIGHT, "fight someone (target_entity)", '{"final_goal":"Fight","target_entity":"Guard"}'),
    DO_TODO: DecisionGoal(DO_TODO, "do one item on Your To-Do List: args [its number]",
                          '{"final_goal":"Do to-do","args":["2"]}'),
    ASIDE_TODO: DecisionGoal(ASIDE_TODO, "stop thinking about an item on Your To-Do List for now, without giving it "
                                         "up: args [its number], say why in reasoning; Do to-do picks it up again",
                             '{"final_goal":"Set aside to-do","args":["3"]}'),
    DROP_TODO: DecisionGoal(DROP_TODO, "give up a promise or an idea of your own on Your To-Do List: args [its number], say why in "
                                       "reasoning (your work can't be dropped)",
                            '{"final_goal":"Drop to-do","args":["1"]}'),
}


def decision_terms() -> List[str]:
    return list(GOALS) + list(LIST_OPS)


def is_decision_term(term: Any) -> bool:
    return str(term or "") in DEFINITIONS


def _clean(v: Any) -> str:
    s = str(v if v is not None else "").strip()
    return "" if s.lower() in ("null", "none", "-", "self", "me", "myself") else s


def _args(raw: Any) -> List[str]:
    if isinstance(raw, str):
        raw = [raw]
    return [str(a).strip() for a in raw or [] if str(a if a is not None else "").strip()] if isinstance(raw, list) else []


def _label(world: Any, name: str) -> str:
    """名字是图里的什么：Location / Person / Item / ""。"""
    if not world or not name:
        return ""
    for label in ("Location", "Person", "Item"):
        try:
            if name in (world.list_entities(label) or []):
                return label
        except Exception:  # noqa: BLE001
            continue
    return ""


def _where(world: Any, person: str) -> str:
    try:
        rows = world.run_query("MATCH (:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1",
                               n=person) or []
    except Exception:  # noqa: BLE001
        return ""
    return str(rows[0].get("l") or "") if rows else ""


def _performable(name: str) -> bool:
    from goal_terms import performable_actions

    return any(a["name"].lower() == name.lower() for a in performable_actions())


def _interactive(world: Any, item: str) -> bool:
    try:
        from item_interact import is_interactive_item

        return bool(is_interactive_item(world, item))
    except Exception:  # noqa: BLE001
        return False


def _acts_on_a_thing(action: str) -> bool:
    """这个动作要点名的是一件东西，地点只能是脚下这儿（如 read）。"""
    from content import get_content

    params = (get_content().actions.get(action) or {}).get("params") or []
    return any(p.get("type") == "Item" for p in params) and not any(
        p.get("type") == "Location" and p.get("source") != "here" for p in params)


def unread_at(world: Any, me: str, place: str) -> List[str]:
    """这个地方摆着的、她还没看过的带线索的东西。"""
    rows = world.run_query(
        "MATCH (i:Item)-[:LOCATED_AT]->(:Location {name: $l}) WHERE i.teaches IS NOT NULL "
        "AND NOT EXISTS { MATCH (:Person {name: $me})-[:READ]->(i) } RETURN i.name AS n ORDER BY n",
        l=place, me=me) or []
    return [str(r["n"]) for r in rows]


def _count(raw: Any) -> int:
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1


def _titled(world: Any, said: Any, people: List[str]) -> Any:
    """带着称呼的人名（"Doctor Lorn"、"洛恩医生"）→ 世界里的名字（Lorn）；不是这种就原样。"""
    if not isinstance(said, str) or " " not in said.strip() and said.isascii() or _label(world, said):
        return said
    if said.isascii():
        hit = [n for n in people if said.split()[-1].lower() == n.lower()]
    else:
        import game_lang

        there = {n: str(game_lang.glossary(lang).get(n) or "") for lang in game_lang.LANGUAGES for n in people}
        hit = [n for n, t in there.items() if len(t) > 1 and said != t and said.startswith(t) and len(said) - len(t) <= 3]
    return hit[0] if len(hit) == 1 else said


def _plain_names(world: Any, data: Dict[str, Any]) -> Dict[str, Any]:
    if world is None:
        return data
    said = [data.get("target_entity"), data.get("for"), data.get("from"), *_args(data.get("args")),
            *[c.get("person") for c in data.get("when_done") or [] if isinstance(c, dict)]]
    if not any(isinstance(x, str) and (" " in x.strip() or not x.isascii()) for x in said):
        return data
    people = [str(n) for n in world.list_entities("Person") or []]
    out = dict(data)
    for k in ("target_entity", "for", "from"):
        if k in out:
            out[k] = _titled(world, out[k], people)
    if out.get("args"):
        out["args"] = [_titled(world, a, people) for a in _args(out["args"])]
    if isinstance(out.get("when_done"), list):
        out["when_done"] = [dict(c, person=_titled(world, c["person"], people)) if isinstance(c, dict) and c.get("person") else c
                            for c in out["when_done"]]
    return out


def to_internal(data: Dict[str, Any], *, world: Any = None, me: str = "") -> Dict[str, Any]:
    """决策 JSON（final_goal 是上面 6 个之一）→ 老写法的 {final_goal, target_entity, args, interact_action, ...}。
    不是这 6 个的（待办操作、老写法）原样返回。换过的带上 decision = 原来的写法（日志、界面看得到她怎么想的）。"""
    term = str(data.get("final_goal") or "").strip()
    if term not in GOALS:
        return dict(data)
    data = _plain_names(world, data)
    target = _clean(data.get("target_entity"))
    args = _args(data.get("args"))
    method = _clean(data.get("method")).lower()
    out = {k: v for k, v in data.items() if k not in EXTRA_FIELDS}
    out["decision"] = {k: data[k] for k in ("final_goal", "target_entity", "args", "method", *EXTRA_FIELDS)
                       if data.get(k) not in (None, "", [])}
    out["args"] = []
    out.pop("method", None)

    def set_goal(goal: str, tgt: Optional[str], **extra: Any) -> Dict[str, Any]:
        out["final_goal"], out["target_entity"] = goal, tgt or None
        out.update({k: v for k, v in extra.items() if v not in (None, "", [])})
        return out

    if term == GO:
        if not target:
            return set_goal("Explore unknown location", None)
        if _label(world, target) == "Person":
            place = _where(world, target)
            return set_goal("Go to location", place or target, near=target)
        return set_goal("Go to location", target)

    if term == GET:
        thing = target or (args[0] if args else "")
        for_whom = _clean(data.get("for"))
        if for_whom == me:
            for_whom = ""
        if method == "ask":
            # 托人是规划器的一种办法（asking.py）：要的是一类东西就交给规划器，只许用托人 / 挂委托板这一步
            who = _clean(data.get("from"))
            if thing and (thing.lower().startswith("kind:") or _label(world, thing) != "Item"):
                kind = thing if thing.lower().startswith("kind:") else f"kind:{thing.lower()}"
                cond = {"op": "has_item", "person": "@self", "item": kind}
                if _count(data.get("count")) > 1:
                    cond["count"] = _count(data.get("count"))
                return set_goal(ACHIEVE, None, conditions=[cond], method="ask_help" if who else "post_request",
                                ask_from=who)
            if thing and who:  # 点了名的那件，当面托他
                return set_goal(ACHIEVE, None, conditions=[{"op": "has_item", "person": "@self", "item": thing}],
                                method="ask_help", ask_from=who)
            return set_goal("Ask for help", who, args=[thing] if thing else [])
        if method == "order":
            return set_goal("Order", None, args=[thing] if thing else [])
        if for_whom:
            return set_goal("Fulfil request", for_whom, args=[thing] if thing else [], method=method)
        n = _count(data.get("count"))
        if n > 1 and thing.lower().startswith("kind:"):  # 几件：规划器的 has_item count 是「再多几件」
            return set_goal(ACHIEVE, None, conditions=[{"op": "has_item", "person": "@self", "item": thing, "count": n}],
                            method=method)
        return set_goal("Collect item", thing, method=method)

    if term == USE:
        thing = target or (args[0] if args else "")
        on = _clean(data.get("on"))
        if on:
            return set_goal("Use item on", on, tool_hint=thing or None,
                            item_kind=thing[5:] if thing.lower().startswith("kind:") else None)
        return set_goal("Use item", thing)

    if term == DO:
        action = target
        if "." in action and not args:  # OakTree.chop
            item, _, action = action.partition(".")
            args = [item]
        if action and not _performable(action) and args and _interactive(world, args[0]):
            return set_goal("Interact with", args[0], interact_action=action)
        if args and _label(world, args[0]) == "Location" and _acts_on_a_thing(action):
            # "读" 一个地方：想的是去那儿看。不在那儿就先过去；已经在了就看那里头一件没看过的
            if _where(world, me) != args[0]:
                return set_goal("Go to location", args[0])
            args = unread_at(world, me, args[0])[:1] or args
        out["args"] = args
        return set_goal("Perform action", action)

    if term == TALK:
        return set_goal("Gain information", target, topic=_clean(data.get("topic")))

    return set_goal("Defeat enemy", target)  # FIGHT


# 老写法 → 决策目标的叫法（提示词里提到她的打算时用她认的词）
SAID_AS = {"Go to location": GO, "Explore unknown location": GO, "Collect item": GET, "Accumulate items": GET,
           "Strengthen abilities": GET, "Enhance capabilities": GET, "Fulfil request": GET, "Ask for help": GET,
           "Order": GET, "Achieve": GET, "Use item": USE, "Use item on": USE, "Perform action": DO,
           "Interact with": DO, "Gain information": TALK, "Defeat enemy": FIGHT}


def said_as(term: Any) -> str:
    """老写法的目标在决策提示词里怎么叫（Collect item → Get）；认不得的原样。"""
    return SAID_AS.get(str(term or ""), str(term or ""))


def _condition_text(c: Dict[str, Any]) -> str:
    op, thing = c.get("op"), str(c.get("item") or "").removeprefix("kind:")
    if op == "has_item":
        n, to = int(c.get("count") or 1), str(c.get("person") or "")
        return f"Get {f'{n} ' if n > 1 else ''}{thing}" + (f" for {to}" if to not in ("", "@self") else "")
    if op == "knows_about":
        return f"Find out about {c.get('about')}"
    if op == "item_at":
        return f"Bring {thing} to {c.get('location')}"
    if op == "prop_eq":
        return f"Make {c.get('entity')} {c.get('prop')} = {json.dumps(c.get('value'), ensure_ascii=False)}"
    return "Get"


def phrase(goal: Dict[str, Any]) -> str:
    """一个老写法的目标，用决策目标的词说出来（Fulfil request Keeper [stew] → Get stew for Keeper）。"""
    term = str(goal.get("goal") or goal.get("final_goal") or "?")
    target = str(goal.get("target_entity") or "")
    args = [str(a) for a in goal.get("args") or []]
    if term == "Fulfil request":
        return f"Get {', '.join(args)} for {target}" if args else f"Get what {target} asked for"
    if term == "Ask for help":
        return f"Get {', '.join(args)} by asking {target or 'on the job board'}"
    if term == ACHIEVE and goal.get("ask_from") and goal.get("conditions"):
        import asking

        return f"ask {goal['ask_from']} for help with {asking.subject(goal['conditions'][0])}"
    if term == ACHIEVE and not target and goal.get("conditions"):
        return "; ".join(_condition_text(c) for c in goal["conditions"])
    if term == "Interact with" and goal.get("interact_action"):
        return f"Do {goal['interact_action']} {target}"
    out = said_as(term) + (f" {target}" if target else "")
    return out + (f" {' '.join(args)}" if args else "")


def goal_terms_text(*, actions_text: str = "") -> str:
    """提示词里「能选的目标」那一段。actions_text：Do 能做的动作（goal_terms.performable_actions_text）。"""
    lines = []
    for name in decision_terms():
        d = DEFINITIONS[name]
        lines.append(f'  - "{name}": {d.description}. e.g. {d.example}')
        if name == DO and actions_text:
            lines.append("    Actions you can do (anything else is not an action):\n" + actions_text)
    return "\n".join(lines)
