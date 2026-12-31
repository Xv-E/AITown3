"""
NPC 知识包：从世界图加载她知道的事（Fact；传言是 rumor 的 Fact）/ 对听者有多亲近（关系档案现算），供 LLM 提示使用。
不生成任何对话念白——台词一律由 LLM 返回。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Clue:
    kind: str  # fact | rumor
    name: str
    text: str
    tags: List[str] = field(default_factory=list)


@dataclass
class NpcKnowledge:
    name: str
    personality: str = ""
    background: str = ""
    mood: str = "neutral"
    role: str = "npc"
    speech_style: str = ""
    verbal_tic: str = ""         # 口癖（每句末尾带的词）
    relationship: str = ""       # listener 对他来说是谁（关系档案的称呼，如 "an old friend"）；没给 listener 是 ""
    facts: List[Clue] = field(default_factory=list)
    rumors: List[Clue] = field(default_factory=list)
    doubts: str = ""  # 聊起过、却没有根据的东西（claims.doubts_line）
    memory_snippets: List[str] = field(default_factory=list)
    lately: List[str] = field(default_factory=list)  # 最近做了、看到了什么，从旧到新


def load_npc_knowledge(
    world,
    name: str,
    *,
    memory=None,
    player_message: str = "",
    listener: str = "",
) -> NpcKnowledge:
    kb = NpcKnowledge(name=name)
    if world is None:
        return kb

    rows = world.run_query(
        """
        MATCH (p:Person {name: $name})
        RETURN coalesce(p.personality, '') AS personality,
               coalesce(p.background, '') AS background,
               coalesce(p.mood, 'neutral') AS mood,
               coalesce(p.role, 'npc') AS role,
               coalesce(p.speech_style, '') AS speech_style,
               coalesce(p.verbal_tic, '') AS verbal_tic
        LIMIT 1
        """,
        name=name,
    )
    if rows:
        r = rows[0]
        kb.personality = r.get("personality") or ""
        kb.background = r.get("background") or ""
        kb.mood = r.get("mood") or "neutral"
        kb.role = r.get("role") or "npc"
        kb.speech_style = r.get("speech_style") or ""
        kb.verbal_tic = str(r.get("verbal_tic") or "").strip()
    if listener and listener != name:
        try:
            import dossier

            kb.relationship = (dossier.read(world, name, listener) or {}).get("label") or "a stranger"
        except Exception:  # noqa: BLE001
            kb.relationship = ""

    try:
        from knowledge import facts_of

        for f in facts_of(world, name):
            text = f.get("text") or ""
            if not text:
                continue
            clue = Clue(
                kind=f["kind"],
                name=f["name"],
                text=text,
            )
            (kb.rumors if f["kind"] == "rumor" else kb.facts).append(clue)
        import claims

        kb.doubts = claims.doubts_line(world, name)
    except Exception:
        pass

    if memory is not None:
        kb.memory_snippets = _search_memories(memory, name, player_message)
        kb.lately = _lately(memory, name)

    return kb


SEEN_HITS = 2  # 搜记忆时，亲眼见过的至少留几条


def with_ids(text: str) -> str:
    """话后面补上提到的那些东西在世界里的名字：记忆是用那些名字写的，中文问句直接搜对不上。"""
    import game_lang

    return " ".join([text, *game_lang.ids_in(text)])


def recall_hits(memory, name: str, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
    """按意思搜记忆。聊过的话最像问句，会把见过的东西全挤掉，所以见过的单独再搜几条，排在前面。"""
    query = with_ids(query)
    hits = list(memory.search(name, query, top_k=top_k) or [])
    try:
        seen = list(memory.search(name, query, top_k=min(SEEN_HITS, top_k), where={"type": "observation"}) or [])
    except TypeError:  # 不支持 where 的记忆
        seen = []
    out: List[Dict[str, Any]] = []
    for h in seen + hits:
        if h.get("text") and not any(h["text"] == o["text"] for o in out):
            out.append(h)
    return out[:top_k]


def _lately(memory, name: str) -> List[str]:
    from routine import memory_line

    try:
        return [t[:160] for t in (memory_line(h) for h in memory.lately(name)) if t]
    except Exception:  # noqa: BLE001
        return []


def _search_memories(memory, name: str, player_message: str, top_k: int = 5) -> List[str]:
    from routine import memory_line

    snippets: List[str] = []
    query = (player_message or "").strip() or "recent conversation"
    try:
        hits = recall_hits(memory, name, query, top_k)
        for h in hits:
            t = memory_line(h)
            if t:
                snippets.append(t)
    except Exception:
        try:
            items = memory.list(name) or []
            for item in items[-top_k:]:
                t = memory_line(item)
                if t:
                    snippets.append(t)
        except Exception:
            pass
    return snippets


def knowledge_prompt_block(knowledge: NpcKnowledge) -> str:
    """把图数据序列化进 LLM 提示；不含任何预设台词。"""
    parts = [
        f"the listener is, to you: {knowledge.relationship or 'a stranger'}",
        f"role: {knowledge.role or 'npc'}",
    ]
    if knowledge.rumors:
        parts.append("Known rumors:")
        for c in knowledge.rumors:
            parts.append(f"  - [{c.name}] {c.text}")
    else:
        parts.append("Known rumors: (none)")
    if knowledge.facts:
        parts.append("Known facts:")
        for c in knowledge.facts:
            parts.append(f"  - [{c.name}] {c.text}")
    else:
        parts.append("Known facts: (none)")
    if knowledge.doubts:
        parts.append(knowledge.doubts)
    return "\n".join(parts)


def person_knows_fact(world, person: str, fact_name: str) -> bool:
    if world is None or not person or not fact_name:
        return False
    try:
        from knowledge import knows_fact

        return knows_fact(world, person, fact_name)
    except Exception:
        return False


_STOPWORDS = frozenset(
    """
    a an the and or but if to of in on at for from with by as is are was were be been
    this that these those it its you your he she they we my our his her their
    can could would should will may might about into over under then than so not no
    """.split()
)


def _content_tokens(text: str) -> set:
    """英文词 + 连续中日韩字串，过滤停用词。"""
    import re as _re

    s = (text or "").lower()
    out: set = set()
    for m in _re.finditer(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}", s):
        tok = m.group(0)
        if tok in _STOPWORDS:
            continue
        out.add(tok)
    return out


def fact_reflected_in_dialogue(clue: Clue, spoken_text: str) -> bool:
    """
    判断 NPC 台词是否真正传达了该 Fact（非信任批量赠送）。
    规则：事实原文片段出现在台词中，或足够多的内容词重叠。
    """
    spoken = (spoken_text or "").strip()
    if not spoken:
        return False
    spoken_l = spoken.lower()
    text = (clue.text or "").strip()
    name = (clue.name or "").strip()

    # CamelCase 名几乎不会出现在口语里，跳过；短名误匹配风险高
    if name and len(name) >= 8 and name.lower() in spoken_l:
        return True

    if not text:
        return False

    # 较长连续子串（事实里的关键句）
    for part in _re_split_clauses(text):
        p = part.strip()
        if len(p) >= 12 and p.lower() in spoken_l:
            return True

    ft = _content_tokens(text)
    st = _content_tokens(spoken)
    if len(ft) < 2:
        return False
    hit = ft & st
    # 至少一半内容词，且至少 2 个命中，避免一句闲聊误学整条
    return len(hit) >= 2 and len(hit) / len(ft) >= 0.4


def _re_split_clauses(text: str) -> List[str]:
    import re as _re

    parts = _re.split(r"[.!?;；。！？\n]+", text or "")
    # 再按逗号切较长句，便于匹配局部信息
    out: List[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        out.append(p)
        if len(p) > 40:
            out.extend(x.strip() for x in _re.split(r"[,，]", p) if len(x.strip()) >= 12)
    return out


def transfer_facts_from_dialogue(
    world,
    npc_name: str,
    listener: str,
    lines: List[Dict[str, str]],
    *,
    knowledge: Optional[NpcKnowledge] = None,
    told: Optional[List[str]] = None,
) -> List[str]:
    """
    对话后：仅当 NPC 台词实际传达了某条 Fact 时，才链到听者。
    told：回话的模型自己标的「这句讲出了哪几件」（事实的名字）；只认她真知道的。台词和事实不是同一种语言时靠它。
    不再按信任批量赠送。
    """
    if world is None or not npc_name or not listener or npc_name == listener:
        return []
    spoken_parts: List[str] = []
    for ln in lines or []:
        if not isinstance(ln, dict):
            continue
        if (ln.get("speaker") or "").strip() != npc_name:
            continue
        t = (ln.get("text") or "").strip()
        if t:
            spoken_parts.append(t)
    spoken = " ".join(spoken_parts)
    if not spoken:
        return []

    named = set(told or [])
    kb = knowledge or load_npc_knowledge(world, npc_name)
    gained: List[str] = []
    for clue in kb.facts or []:
        fname = (clue.name or "").strip()
        if not fname:
            continue
        if fname not in named and not fact_reflected_in_dialogue(clue, spoken):
            continue
        try:
            import circles
            import dossier
            from knowledge import learn_facts

            if not person_knows_fact(world, listener, fname):
                gained += learn_facts(world, listener, [fname], source=f"told:{npc_name}")
            circles.shared(world, npc_name, listener, fname, "Fact", t=dossier._now(world))  # noqa: SLF001  早知道的也算说起过
        except Exception:
            continue
    return gained


def transfer_shareable_facts(
    world,
    npc_name: str,
    listener: str,
    *,
    knowledge: Optional[NpcKnowledge] = None,
    lines: Optional[List[Dict[str, str]]] = None,
) -> List[str]:
    """
    兼容旧名：若提供 lines，按真实对话转移；否则不转移（已废弃信任批量赠送）。
    """
    if lines is not None:
        return transfer_facts_from_dialogue(
            world, npc_name, listener, lines, knowledge=knowledge
        )
    return []


def npc_has_unshared_facts(world, npc_name: str, listener: str) -> bool:
    """听者是否还能从该 NPC 立刻学到可分享事实（仅用于调试/UI，不作目标满足判定）。"""
    if world is None or not npc_name or not listener:
        return False
    kb = load_npc_knowledge(world, npc_name, listener=listener)
    for clue in kb.facts:
        if clue.name and not person_knows_fact(world, listener, clue.name):
            return True
    return False

