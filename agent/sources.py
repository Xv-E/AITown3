"""一句台词在聊什么、用到的语料：聊天框里悬停看、点开看详情（client/src/chat_window.rs）。

挂在那句台词上：{"speaker", "text", "sources": [{"kind", "text", "from", "used"}], "topic": "铁钥匙"}
  kind  fact / rumor 知道的事、传言；memory 记忆；lookup 说话前用工具查的；标签对话里是那条标签（recipe、seen、deal……）
  from  听谁说的；自己知道的是 ""
  used  True = 这句里说到了（或专门去查的）；False = 写进了提示词，台词里没看出用上
  topic 这句在聊什么：自由说的由模型跟台词一起给，标签对话是标签里说的那几样
只用来看，不影响台词、记忆和谁知道什么。
"""

from __future__ import annotations

import logging
from itertools import groupby
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

Source = Dict[str, Any]

LOOKUP_CHARS = 400
TOPIC_CHARS = 40
MAX_TOPICS = 3
LINE_KEYS = ("sources", "topic", "deals")  # 挂在台词上的这几样，跟着台词进聊天记录
# 没有内容可看的标签：招呼、应一声
_SMALL_TALK = ("greet", "noted", "thanks", "unclear")
_LABELS = {"Recipe": "recipe", "Method": "way", "Contract": "deal", "Location": "place"}


def _source(kind: str, text: Any, *, told_by: str = "", used: bool = True) -> Source:
    return {"kind": kind, "text": str(text or "").strip(), "from": told_by, "used": used}


def _teller(source: Any) -> str:
    s = str(source or "")
    return s[5:] if s.startswith("told:") else ""


def _told_by(world: Any, me: str, facts: Iterable[str]) -> Dict[str, str]:
    """这几件事 me 是听谁说的：{事实的名字: 人}；自己本来就知道的不在里面。"""
    names = sorted({f for f in facts if f})
    if world is None or not names:
        return {}
    rows = world.run_query(
        "MATCH (:Person {name: $me})-[k:KNOWS]->(f:Fact) WHERE f.name IN $names RETURN f.name AS n, k.source AS s",
        me=me, names=names) or []
    return {r["n"]: _teller(r.get("s")) for r in rows if _teller(r.get("s"))}


def _flat(v: Any) -> str:
    """工具的结果说成一行。"""
    if isinstance(v, dict):
        return "; ".join(f"{k.replace('_', ' ')}: {_flat(x)}" for k, x in v.items() if x not in (None, "", [], {}))
    if isinstance(v, (list, tuple)):
        return ", ".join(_flat(x) for x in v)
    return str(v)


def _lookups(calls: Optional[Iterable[Dict[str, Any]]]) -> List[Source]:
    out: List[Source] = []
    for c in calls or []:
        tool, result = str(c.get("tool") or ""), c.get("result")
        if tool.startswith(("do_", "give_")) or (isinstance(result, dict) and result.get("error")):
            continue  # 动手的不是语料；没查成的也不算
        found = _flat({k: v for k, v in result.items() if k not in ("ok", "note")} if isinstance(result, dict) else result)
        if isinstance(result, dict) and result.get("answer"):
            found = _flat(result["answer"])
        if not found:
            continue  # 查了，什么也没有
        text = f"{tool.replace('_', ' ')}: {found}"
        out.append(_source("lookup", text if len(text) <= LOOKUP_CHARS else text[:LOOKUP_CHARS] + "…"))
    return out


def attach_free(world: Any, me: str, line: Dict[str, Any], *, knowledge: Any, shown: str,
                memories: Iterable[str] = (), told: Iterable[str] = (),
                calls: Optional[Iterable[Dict[str, Any]]] = None, topic: str = "") -> None:
    """大模型自由说的一句。shown：提示词里「知道的事」那一段（截断过的），没放进去的不算；
    told：模型自己标的「讲出了哪几件」。"""
    try:
        from npc_knowledge import fact_reflected_in_dialogue

        named = set(told or ())
        clues = [c for c in [*(getattr(knowledge, "facts", None) or []), *(getattr(knowledge, "rumors", None) or [])]
                 if c.text and c.text in shown]
        tellers = _told_by(world, me, [c.name for c in clues])
        said, rest = _lookups(calls), []
        for c in clues:
            used = c.name in named or fact_reflected_in_dialogue(c, line["text"])
            (said if used else rest).append(_source(c.kind, c.text, told_by=tellers.get(c.name, ""), used=used))
        rest += [_source("memory", m, used=False) for m in dict.fromkeys(memories) if m]
        _put(line, said + rest, topic)
    except Exception:  # noqa: BLE001
        logger.debug("sources not attached", exc_info=True)


def attach_tags(world: Any, lines: List[Dict[str, Any]], tags: Iterable[Dict[str, Any]], now: float, *,
                calls: Optional[Iterable[Dict[str, Any]]] = None) -> None:
    """标签定内容的几句（talk_tags.render：同一个人接连几条并成一句）：每条标签就是一条语料。
    calls：最后说话那个人开口前用的工具（talk_agent.speak）。"""
    try:
        import talk_raw

        for line, (me, group) in zip(lines, groupby(tags, key=lambda m: m["by"])):
            msgs = [m for m in group if m["act"] not in _SMALL_TALK]
            tellers = _told_by(world, me, [m["about"] for m in msgs if m.get("label") == "Fact"])
            _put(line, [_source(_kind(m), talk_raw.text_of(m, now),
                                told_by=_teller(m.get("src")) or tellers.get(m.get("about"), "")) for m in msgs],
                 topic=_topic(msgs))
        looked = _lookups(calls)
        if lines and looked:
            lines[-1]["sources"] = lines[-1].get("sources", []) + looked
    except Exception:  # noqa: BLE001
        logger.debug("sources not attached", exc_info=True)


def _kind(m: Dict[str, Any]) -> str:
    if m["act"] != "tell":
        return str(m["act"])
    if m.get("label") == "Fact":
        return "rumor" if m.get("rumor") else "fact"
    return _LABELS.get(str(m.get("label") or ""), "seen")


def _topic(msgs: Iterable[Dict[str, Any]]) -> str:
    """这几条标签说的是哪几样。知识的名字是内部的，说它提到的那几样。"""
    import leads
    from talk_raw import _t

    out: List[str] = []
    for m in msgs:
        names = [str(x).partition(":")[2] for x in m.get("mentions") or []] if m.get("label") == "Fact" else \
            [leads.said(m.get("about") or m.get("topic") or "")]
        out += [t for t in map(_t, names) if t and t not in out]
    return ", ".join(out[:MAX_TOPICS])


def _put(line: Dict[str, Any], sources: List[Source], topic: str = "") -> None:
    if topic:
        line["topic"] = topic
    if sources:
        line["sources"] = sources
