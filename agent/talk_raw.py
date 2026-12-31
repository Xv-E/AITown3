"""标签直接摆出来（规则模式的台词）：不造句，一条信息就是几格，用 · 隔开。

  问 · 星灯 · 想要：配方 · 为了：星室          知识 · 铁钥匙挂在磨坊的钩子上

用现在的游戏语言写：客户端不翻译人说的话。词表里没有的照原样（英文）。造句的写法在 talk_tags.line_of，给大模型换说法当底稿。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List

SEP = " · "


def _t(x: Any) -> str:
    """一个名字、一类东西、一小段固定的话，按游戏语言的词表说；数字留着（"{} h ago"）。"""
    import game_lang

    text = str(x or "")
    table = game_lang.tables()
    for key in (text, text.replace(" ", "_")):
        if key in table:
            return table[key]
    nums = re.findall(r"\d+", text)
    said = table.get(re.sub(r"\d+", "{}", text)) if nums else None
    if said and said.count("{}") == len(nums):
        return said.format(*nums)
    return text.replace("_", " ")


def _why(text: str) -> str:
    """拒绝的理由是带名字和数目的一句：词表里有这个句式（"{} can't pay the {} cash"）就套上。"""
    import game_lang

    if text not in game_lang.tables():
        for key, said in game_lang.tables().items():
            if "{}" in key and re.sub(r"\{\}|\W", "", key):
                got = re.fullmatch("(.+?)".join(re.escape(p) for p in key.split("{}")), text)
                if got and len(re.findall(r"\{\d*\}", said)) == len(got.groups()):  # {1} {0}：换了次序的
                    return said.format(*(_t(g) for g in got.groups()))
    return _t(text)


def _w(word: str) -> str:
    """标签自己的词（问、想要……）：词表里写成 "talk: ask"，免得改了界面上同样的短词。"""
    import game_lang

    return game_lang.tables().get(f"talk: {word}", word)


def _pair(label: str, *values: Any) -> str:
    said = [_t(v) for v in values if v]
    return f"{_w(label)}: {', '.join(said)}" if said else ""


def _seen(m: Dict[str, Any], now: float) -> List[str]:
    from talk_tags import _ago

    src = str(m.get("src") or "")
    return [_pair("when", _ago(m["t"], now)), _pair("from", src[5:]) if src.startswith("told:") else ""]


def _state(m: Dict[str, Any]) -> List[str]:
    from talk_tags import _num

    st = m["now"]
    if m["stock"]:
        return [f"{_t(m['kind'])} {int(_num(st.get(m['stock'])))}"]
    needs = {p[5:]: int(_num(v)) for p, v in sorted(st.items()) if p.startswith("need_")}
    if needs:
        return [_pair("still needs", *(f"{_t(k)} {n}" for k, n in needs.items() if n > 0)) or _w("complete")]
    if "lit" in st:
        return [_w("burning" if st["lit"] else "gone out")]
    return [f"{_t(p)} {_t(v)}" for p, v in sorted(st.items())]


def _tell(m: Dict[str, Any], now: float) -> List[str]:
    name, label = _t(m["about"]), m.get("label")
    if m.get("state"):
        return [_w("saw"), name, *_state(m), *_seen(m, now)]
    if label == "Fact":
        return [_w("again" if m.get("again") else "rumour" if m.get("rumor") else "fact"), _t(m["text"])]
    if label == "Method":
        return _way(m["ways"][0], m["places"])
    if label == "Recipe":
        needs = [f"{'/'.join(_t(k) for k in kind.split('/'))} {n}" for kind, n in Counter(m.get("needs") or []).items()]
        return [_w("recipe"), _t(m["makes"]), _pair("needs", *needs), _pair("made at", m.get("station"))]
    if label == "Deed":
        did = _t(m["how"]) if m["did"] == "how" else _pair("given to", m["to_whom"]) if m["did"] == "gave" else \
            _pair("put at", m["loc"]) if m["did"] == "put" else _w("taken" if m["did"] == "took" else "used up")
        return [_w("who did it"), name, _pair("by", m["who"]), did, *_seen(m, now)]
    if label == "Contract":
        return [_w("deal"), _t(m["text"])]
    if label == "Location":
        return [_w("the way"), name]
    if label in ("Person", "Item"):
        where = _pair("held by", m["holder"]) if m.get("holder") else _pair("at", m.get("loc"))
        return [_w("saw"), name, where, *_seen(m, now)]
    return [_w("known"), name, _t(m.get("text"))]


def _way(w: Dict[str, Any], places: List[List[str]] = ()) -> List[str]:
    """一个做法：靠什么、对着什么用、结果是什么。"""
    from talk_tags import state_word

    x = w["tool"] or w["on"]
    return [_w("way"), _t(x.removeprefix("kind:")), _t(w["label"]),
            _pair("on", w["on"]) if w["act"] == "use_on" and w["on"] not in {c["x"] for c in w["changes"]} else "",
            f"{_w('result')}: " + ", ".join(f"{_t(c['x'])} {_t(_w(state_word(c['prop'], c['value'])))}" for c in w["changes"]),
            *(_pair("held by", h) if h else _pair("at", loc) for i, loc, h in places if i == x)]


def _fact(m: Dict[str, Any], now: float) -> List[str]:
    """一条知识说的是图里的哪些关系，就摆那些关系，一条一行；说不全的（还提到别的），或者对不上的，摆原文。"""
    ways, places = m.get("ways") or [], [list(p) for p in m.get("places") or []]
    if not ways and not places:
        return [SEP.join(_tell(m, now))]
    out = [SEP.join(c for c in _way(w, places) if c) for w in ways]
    shown = {w["tool"] or w["on"] for w in ways}
    out += [SEP.join([_w("place"), _t(i), _pair("held by", h) if h else _pair("at", loc)])
            for i, loc, h in places if i not in shown]
    said = {x for w in ways for x in (w["tool"], w["on"], *(c["x"] for c in w["changes"]))} | {x for p in places for x in p}
    left = {str(x).partition(":")[2] for x in m.get("mentions") or []} - said - {m["about"]}
    return ([SEP.join(_tell(m, now))] if left else []) + out


def _tips(m: Dict[str, Any], about: str) -> List[str]:
    tips = m["tips"]
    out = []
    for x in tips:
        if x.get("who"):
            label = "has it" if x["who"] == m["by"] or x.get("rel") == "holds" else "ask person"
            seen = f" ({_pair('last seen', x['at'])})" if x.get("at") and x["who"] != m["by"] else ""
            out.append(_pair(label, x["who"]) + seen)
    return [_w("answer"), about, *(out or []), _pair("look at", *(x["where"] for x in tips if x.get("where") and not x.get("guess"))),
            _pair("maybe look at", *(x["where"] for x in tips if x.get("guess"))),
            "" if tips else _w("don't know")]


def _time(m: Dict[str, Any]) -> str:
    """最晚什么时候要 / 说好什么时候办。"""
    from talk_tags import _time_of

    return f"{_w('when')}: {_why(_time_of(m))}" if m.get("booked") or m.get("need") is not None else ""


def text_of(m: Dict[str, Any], now: float) -> str:
    import leads

    act = m["act"]
    about = _t(leads.said(m.get("about") or ""))
    if act == "ask":
        want = "recipe" if m.get("want") else \
            "unlocked" if str(m.get("topic") or "").startswith("how to get past") else "where"
        cells = [_w("ask"), about, _w("want") + ": " + _w(want), _pair("for", m.get("for"))]
    elif act == "answer":
        cells = _tips(m, about)
    elif act == "tell" and m.get("label") == "Fact":
        return "\n".join(_fact(m, now))
    elif act == "tell":
        cells = _tell(m, now)
    elif act == "plan":
        cells = [_w("plan"), _t(m["node"]), f"{about} {m['n']}", _pair("for", m.get("for"))]
    elif act == "yield":
        cells = [_w("yours to take"), _t(m["node"]), about]
    elif act == "request":
        cells = [_w("buy" if m.get("buy") else "request"), about, _pair("price", str(m["price"])) if m.get("price") else "", _time(m)]
    elif act == "agree":
        cells = [_w("agree"), _pair("meet", m["meet"]) if m.get("meet") else "", _pair("price", str(m["price"])) if m.get("price") else "",
                 _pair("discount", f"{m['off']}%") if m.get("off") else "",
                 _pair("no pay", _w(f"free {m['free']}")) if m.get("free") and m["free"] != "duty" else "", _time(m)]
    elif act in ("delay", "allow", "insist"):
        cells = [_w(act), about, *([_pair("waiting for", *(m.get("waiting_on") or [])), _time(m)] if act == "delay" else [])]
    elif act == "excuse":
        cells = [_w("excuse"), about, _pair("because of" if m.get("how") else "taken by", m["who"])]
    elif act == "who":
        cells = [_w("who was it"), about, _t(m["how"]) if m.get("how") else _w("gone")]
    elif act == "dunno":
        cells = [_w("don't know who")]
    elif act in ("accept", "doubt"):
        cells = [_w(act)]
    elif act == "refuse":
        cells = [_w("refuse"), _why(m["why"])]
    elif act == "say":
        cells = [_w("say"), _t(m["topic"])]
    elif act == "offer":
        cells = [_w("offer"), about, _pair("price", str(m["price"])),
                 _pair("discount", f"{m['off']}%") if m.get("off") else "", _time(m)]
    elif act == "ask_place":
        cells = [_w("meet where")]
    elif act == "ask_time":
        cells = [_w("what time"), about]
    elif act in ("noted", "thanks"):
        cells = [_w(act)]
    elif act == "unclear":
        cells = [_w("unclear")]
    else:
        cells = [_w("greet")]
    return SEP.join(c for c in cells if c)
