"""
她想做成的事说的是不是真有的东西：决策里除了一句话的 want，再写成条件（"when_done"，跟规则、规划器用同一套写法），
代码拿里面点到的人、东西、地方跟世界对（game_loop._todo_from_llm）。聊天里编出来的东西，对得出来。

  {"op": "has_item", "person": 谁, "item": 东西}     办完时东西在谁手里（"me" = 自己；也可以是接东西的物件，如石座）
  {"op": "item_at", "item": 东西, "location": 地方}  办完时它在哪
  {"op": "person_at", "person": 谁, "location": 地方}
  {"op": "open", "item": 门}

对不上的（"the lamp at the end of the tunnel"）：这个目标不接，告诉她那只是话里说的，记进 Person.doubts，
以后做决定、说话时都看得到"这个没有根据"。要去的是还没看过的地方，照样让她去看一眼：看过没有，才算数。
只管点了名却不存在的。真有、她却不知道的不算（不透露）；感情、心事不写条件（[]），不管。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

OPS = {"has_item": ("person", "item"), "item_at": ("item", "location"), "person_at": ("person", "location"),
       "open": ("item",)}
MAX, DOUBTS = 4, 6
ASKING = ("Gain information", "Ask for help")  # 去问人正是该做的：不拦
AT_A_THING = ("Go to location", "Use item on", "Collect item")  # 目标自己点了名的，也要真有
_ME = {"me", "@self", "myself", "i", "you", "self"}
_ANY = {"", "null", "none", "someone", "anyone", "somewhere", "something", "anything", "here", "there", "cash", "money",
        "coin", "coins", "home"}

NOTE = ('"when_done": what will be true then, as a list of conditions: {"op":"has_item","person":"P","item":"X"} '
        '(who will have it; "me" = you), {"op":"item_at","item":"X","location":"L"}, '
        '{"op":"person_at","person":"P","location":"L"}, {"op":"open","item":"D"}. Exact names from Valid Entity '
        'Names; if what you mean is not listed there, write it in your own words, don\'t swap in another name. '
        'Whoever or whatever is to get a thing always goes in "person". [] only when it is about a feeling, rest or company')


def parse(raw: Any, me: str) -> List[Dict[str, str]]:
    out = []
    for c in [raw] if isinstance(raw, dict) else raw if isinstance(raw, list) else []:
        if not isinstance(c, dict) or c.get("op") not in OPS:
            continue
        got = {k: str(c.get(k) or "").strip()[:80] for k in OPS[c["op"]]}
        if got.get("person", "").lower() in _ME:
            got["person"] = me
        out.append({"op": c["op"], **got})
    return out[:MAX]


# ---------- 世界里有没有 ----------

def _in_english(said: str) -> str:
    """模型写了译名（"青铜球"）：换回世界里的名字；没有这条译名就原样。"""
    if said.isascii():
        return said
    try:
        import game_lang

        for lang in game_lang.LANGUAGES:
            for en, there in game_lang.glossary(lang).items():
                # "那颗青铜球"、"铜钥匙"：说法和译名一头对得上就算
                if len(there) > 1 and len(said) > 1 and en.isascii() and (said.endswith(there) or there.endswith(said)):
                    return en
    except Exception:  # noqa: BLE001
        pass
    return said


def real(world: Any, said: Any, place: bool = False) -> bool:
    """说的是世界里真有的（人、东西、一类东西、地方）。说得含糊但对得上几样的也算；place：地方名说得更随便些。"""
    from goal_planner import _word_forms
    from saying import _is_kind
    from todos import _name_words
    import refer

    said = re.sub(r"^\d+\s+", "", _in_english(str(said or "").strip()))  # "13 cash"：有没有这种东西，跟几件无关
    if said.lower() in _ANY or said.lower() in _ME:  # "me"：她自己
        return True
    if _is_kind(world, refer.plain(said)):
        return True
    words = _name_words(re.split(r"\b(?:at|of|in|on|from|with|to|that|which|who|by|under|near)\b", said.removeprefix("kind:"))[0])
    names = [str(n) for label in ("Person", "Location", "Item", "Fact") for n in world.list_entities(label) or []]
    if any(refer.plain(n) == refer.plain(said) for n in names):
        return True
    if not words:
        return False
    # 那一件叫 Bowl1，种类是 bowl_of_stew：说 "Stew" 也是说它
    names += [str(r["a"]) for r in world.run_query(
        "MATCH (i:Item) WHERE i.archetype IS NOT NULL RETURN DISTINCT i.archetype AS a") or [] if r.get("a")]
    for n in names:
        # 名字尾上的编号只是用来分开几件一样的（Bowl1、Bowl2）：说 "Bowl" 就算；她说了编号的（Produce5）还得真有那一件
        have = _name_words(re.sub(r"(?<=[A-Za-z])_?\d+$", "", n))
        if have and all(_word_forms(w) & set(have) for w in words) and (place or _word_forms(words[-1]) & {have[-1]}):
            return True
    return False


def missing(world: Any, conds: Iterable[Dict[str, str]]) -> List[str]:
    """条件里点了名、世界里却没有的。"""
    out: List[str] = []
    for c in conds:
        for k, v in c.items():
            if k != "op" and v not in out and not real(world, v, place=k == "location"):
                out.append(v)
    return out


def why_not(world: Any, me: str, goal: Dict[str, Any], raw: Any) -> str:
    """这个目标靠的是没有的东西：一句话告诉她；可以做就是 ""。"""
    import knowledge

    term = str(goal.get("goal") or goal.get("final_goal") or "")
    conds = parse(raw, me)
    if term in ASKING:
        return ""
    gone = missing(world, conds)
    target = str(goal.get("target_entity") or "")
    if term in AT_A_THING and target not in gone and not real(world, target, place=term == "Go to location"):
        gone.append(target)
    if not gone:
        return ""
    doubt(world, [me], gone)
    if term == "Explore unknown location" or (
            term == "Go to location" and goal.get("target_entity") in knowledge.unlooked_places(world, me)):
        return ""  # 还没去看过：去看一眼
    said = " and ".join(f'"{x}"' for x in gone)
    return (f"What you are after needs {said}, but nothing you have seen or know for a fact says there is such a thing: "
            f"it only came up in talk{_not_on_me(world, me, conds)}. You can't do anything with it. "
            "Ask someone who may know, or let it go and choose something else")


def _not_on_me(world: Any, me: str, conds: Iterable[Dict[str, str]]) -> str:
    """要交给别人的东西不在自己手上：顺便说一声（按她知道的说在谁那里）。"""
    import leads
    from saying import the_one

    out = []
    for c in conds:
        x = the_one(world, _in_english(c["item"])) if c["op"] == "has_item" and c["person"] != me else ""
        at = (leads.place_of(world, me, x) or {}) if x else {}
        if x and at.get("holder") != me:
            where = f"; as far as you know {at['holder']} has it" if at.get("holder") else \
                f"; as far as you know it is at {at['loc']}" if at.get("loc") else ""
            out.append(f". And you don't have {x} on you{where}")
    return "".join(dict.fromkeys(out))


# ---------- 没有根据的说法 ----------

def loose(world: Any, says: Optional[List[Dict[str, Any]]]) -> List[str]:
    """一句台词里当真事说、世界里却没有的东西（says 见 saying.py）。故意骗人的不算：听的人自己去发现。"""
    out: List[str] = []
    for s in says or []:
        if s.get("lie") or s.get("k") not in ("has", "at", "want", "where"):
            continue
        for k in ("what", "where"):
            if s.get(k) and s[k] not in out and not real(world, s[k], place=k == "where"):
                out.append(s[k])
    return out


def _load(world: Any, me: str) -> List[str]:
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p['doubts'] AS v", n=me) or [{}]
    try:
        got = json.loads(rows[0].get("v") or "[]")
    except (TypeError, ValueError):
        got = []
    return [str(x) for x in got if x] if isinstance(got, list) else []


def doubt(world: Any, people: Iterable[str], words: Iterable[str]) -> None:
    words = [w for w in words if w]
    for me in people if words else ():
        old = _load(world, me)
        new = [w for w in old if w not in words] + list(dict.fromkeys(words))
        if new != old:
            world.run_query("MATCH (p:Person {name: $n}) SET p.doubts = $v", n=me,
                            v=json.dumps(new[-DOUBTS:], ensure_ascii=False))


def doubts(world: Any, me: str) -> List[str]:
    """聊起过、却没有根据的东西；后来世界里真有了的不算。"""
    return [w for w in _load(world, me) if not real(world, w)]


def doubts_line(world: Any, me: str) -> str:
    got = doubts(world, me)
    return "" if not got else (
        "Only ever talked about; nobody has seen it and nothing says it exists: " + "; ".join(f'"{w}"' for w in got)
        + ". It may be a figure of speech or a mistake: don't plan on it or speak of it as a fact.")
