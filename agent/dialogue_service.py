"""
Talk 对话生成 — 台词一律由 LLM 返回；世界知识仅作提示上下文。

流程（自动 talk）:
  1) call：发起方 (speaker_a) 根据自身目标/已知事实生成一句发言
  2) call：被谈话方 (speaker_b) 根据知识包回复
若 UI 已传入 player_message，则跳过第 1 次 call，只生成 NPC 回复。
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Callable, Any, Dict, List, Optional, Tuple

from agent_profile import AgentProfile
from inner_life import (
    DIALOGUE_CRAFT,
    apply_mood,
    favor_prompt_block,
    inner_life_block,
    load_inner_life,
    register_favor,
)
from local_subgraph import exists_named, local_subgraph
from npc_knowledge import (
    knowledge_prompt_block,
    load_npc_knowledge,
)

logger = logging.getLogger(__name__)


def _strip_reasoning(text: str) -> str:
    """去掉 reasoning 模型常见的思考块，保留最终内容。"""
    if not text:
        return ""
    t = text
    for pat in (
        r"<think>[\s\S]*?</think>",
        r"<thinking>[\s\S]*?</thinking>",
        r"<reasoning>[\s\S]*?</reasoning>",
    ):
        t = re.sub(pat, "", t, flags=re.I)
    return t.strip()


def _extract_json_objects(text: str) -> List[str]:
    """按括号平衡提取所有顶层 JSON 对象字符串。"""
    objs: List[str] = []
    start = -1
    depth = 0
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    objs.append(text[start : i + 1])
                    start = -1
    return objs


def _repair_truncated_json(text: str) -> Optional[dict]:
    """尽力修补被 max_tokens 截断的对话 JSON。"""
    if not text or '"lines"' not in text:
        return None
    i = text.find("{")
    if i < 0:
        return None
    frag = text[i:].strip()

    try:
        data = json.loads(frag)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    m = re.search(r'"lines"\s*:\s*(\[[\s\S]*)', frag)
    if not m:
        return None
    arr_part = m.group(1)
    lines: List[dict] = []
    for obj_m in re.finditer(
        r'\{\s*"speaker"\s*:\s*"([^"]*)"\s*,\s*"text"\s*:\s*"((?:\\.|[^"\\])*)"\s*\}',
        arr_part,
    ):
        lines.append({"speaker": obj_m.group(1), "text": obj_m.group(2)})
    if not lines:
        return None

    return {"lines": lines}


# NPC 一句台词的硬上限（和 GBNF 的 npc_text 一致）；提示词里要求得更短，给模型留余量
NPC_LINE_MAX = 220
NPC_LINE_ASK = 160

_SENTENCE_END_RE =re.compile(r"[.!?…。！？][\"'”’)]*(?=\s|$)")


def clip_line(text: str, max_chars: int) -> str:
    """把台词收到 max_chars 以内，但不从单词中间切：先找最后一个句末，找不到就退到词边界加省略号。"""
    t = (text or "").strip()
    if len(t) <= max_chars:
        return t
    head = t[:max_chars]
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(head)]
    # 句末太靠前（不到一半）就宁可退到词边界，免得把一大半话都丢了
    if ends and ends[-1] >= max_chars // 2:
        return head[: ends[-1]].rstrip()
    cut = head[: max_chars - 1]
    space = cut.rfind(" ")
    if space >= max_chars // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:—–-") + "…"


_LINE_TAIL_RE = re.compile(r"[\s.!?…。！？~～,，;；:：\"'”’)）]*$")


def _speech_language() -> str:
    """The language NPCs speak unless the player writes in another one."""
    try:
        import game_lang
    except ImportError:
        return "English"
    return game_lang.LANGUAGES.get(game_lang.current(), "English")


def tic_note(tic: str) -> str:
    """提示词里的一句：这人说话的口癖。"""
    tic = (tic or "").strip()
    if not tic:
        return ""
    return (f'Verbal tic: you end your sentences with "{tic}", always, whatever language you speak. '
            "It is how you talk, not a word to explain.\n")


def with_tic(text: str, tic: str) -> str:
    """台词末尾补上口癖（模型忘了的时候）：放在句末标点前，已经带了就不动。
    "Stew's ready!" + "nya" → "Stew's ready, nya!"；"炖菜好了！" + "喵" → "炖菜好了喵！"。"""
    tic = (tic or "").strip()
    t = (text or "").rstrip()
    if not tic or not t:
        return text
    tail = _LINE_TAIL_RE.search(t).group(0)
    body = t[: len(t) - len(tail)] if tail else t
    if not body or body.endswith(tic):
        return t
    joint = ", " if body[-1].isascii() and body[-1].isalnum() else ""
    return f"{body}{joint}{tic}{tail.strip()}"


def _unescape_text(line_text: str) -> str:
    return (
        line_text.replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace('\\"', '"')
        .replace("\\\\", "\\")
    )


CLUE_CHARS = 1500  # 回话提示词里放多少字的「她知道的事」：开头的说明就占两百多，太短了证人知道的事放不下


def _parse_dialogue_payload(
    text: str,
    speaker_a: str,
    speaker_b: str,
) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    cleaned = _strip_reasoning(text)

    candidates: List[str] = []
    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", cleaned)
    if fence:
        candidates.append(fence.group(1))
    candidates.extend(reversed(_extract_json_objects(cleaned)))
    if cleaned.strip().startswith("{"):
        candidates.append(cleaned.strip())

    data = None
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict) and "lines" in obj:
                data = obj
                break
        except json.JSONDecodeError:
            continue

    if data is None:
        data = _repair_truncated_json(cleaned)

    if not isinstance(data, dict):
        return None

    raw_lines = data.get("lines")
    if not isinstance(raw_lines, list):
        return None
    lines: List[Dict[str, str]] = []
    for item in raw_lines:
        if not isinstance(item, dict):
            continue
        speaker = str(item.get("speaker", "")).strip()
        line_text = str(item.get("text", "")).strip()
        if not line_text:
            continue
        line_text = clip_line(_unescape_text(line_text), NPC_LINE_MAX)
        # 模型只应输出 NPC；若误带玩家行则丢掉，未知 speaker 归为 NPC
        if speaker == speaker_a:
            continue
        if speaker != speaker_b:
            speaker = speaker_b
        lines.append({"speaker": speaker, "text": line_text})
    if not lines:
        return None

    out: Dict[str, Any] = {"lines": lines}
    out.update(_parse_heart_extras(data))
    return out


def _parse_heart_extras(data: Dict[str, Any]) -> Dict[str, Any]:
    """对话 JSON 里可选的情绪变化与求助。"""
    from inner_life import parse_favor

    import sources

    extras: Dict[str, Any] = {}
    topic = data.get("topic")
    if isinstance(topic, str) and topic.strip():
        extras["topic"] = topic.strip()[:sources.TOPIC_CHARS]  # 这句在聊什么：只给玩家看
    mood = str(data.get("mood") or "").strip()
    if mood:
        extras["mood"] = mood[:24]
    favor = parse_favor(data.get("favor"))
    if favor:
        extras["favor"] = favor
    things = promised_things(data.get("promise"))
    if things:
        extras["promise"] = ", ".join(things)
    deeds = will_do_list(data.get("will_do"))
    if deeds:
        extras["will_do"] = deeds
    from leads import tips_list

    tips = tips_list(data.get("tips"))
    if tips:
        extras["tips"] = tips
    import saying

    says = saying.parse(data.get("says"))
    if says:
        extras["says"] = says
    told = data.get("told")
    told = [str(x).strip().strip("[]") for x in told if isinstance(x, str) and x.strip()] if isinstance(told, list) else []
    if told:
        extras["told"] = told  # 她说自己讲出了哪几件知道的事（事实的名字）：听的人就知道了，不管用什么语言说的
    price = promise_price(data.get("price"))
    if price and (things or deeds):  # 跑腿也有价钱（以前只有答应给东西时才留着，付钱跑腿的价钱丢了）
        extras["price"] = price
    return extras


# 回话里答应给对方弄东西：只说是什么，怎么弄到由她自己规划（base 包 promises.pl + 规划器）
PROMISE_NOTE = (
    'If you agree to get or make something for them, put what it is in "promise", the thing\'s own name per thing '
    '(e.g. "bowl of stew", or "beans, water" for two things); otherwise leave it "". '
    "Only promise what you mean to deliver yourself and can: you have it, can make it from what you have or they give you, "
    "or know where to get it. What you hand over to them is gone: don't promise something else that needs it. "
    'If they are buying it from you (an order, a purchase), put what they pay you in "price" '
    '(a whole number: the real price you know, e.g. 1 for a bowl that costs one note); 0 if it is free. '
    "They pay you right away when they order, then you get it and hand it over; "
    "don't tell them to fetch it themselves."
)

PRICE_MAX = 99


def promise_price(raw: Any) -> int:
    """"price"：对方下单时先付她几张钞票（买东西）。认 1、"1"、"1 cash"；不像价钱就是 0（白给）。"""
    m = re.search(r"-?\d+", str(raw if raw is not None else ""))
    if not m:
        return 0
    return max(0, min(PRICE_MAX, int(m.group(0))))


def deed_verbs() -> str:
    """答应替人做的事能用的动词（内容包里的动作，最多点名一样）：go <place>, read <item>, ..."""
    try:
        from goal_terms import performable_actions

        verbs = [a["name"] + "".join(f" <{k.lower()}>" for _, k in a["args"])
                 for a in performable_actions() if len(a["args"]) <= 1]
    except Exception:  # noqa: BLE001
        verbs = []
    return ", ".join(["go <place>", "meet <place> (the two of you, there, at a set time)", "give <thing> (get it to them: fetch, make or buy it first if need be)"] + verbs
                     + ['tell <person> (with "about": what to tell or ask them)'])


# 答应给对方弄来一样东西的说法：在 will_do 里占自己那一步（"先去市场，再打水带回来，再告诉我"）
GIVE_VERBS = frozenset({"give", "bring", "fetch", "get", "buy", "hand", "deliver"})


def will_do_note() -> str:
    """回话里答应替对方做的事（不是递一样东西）：去哪、读什么、照料什么……能做的动作从内容包里列出来。"""
    return (
        'If you agree to do something for them (more than just handing over one thing), list it in "will_do", '
        'one {"do": verb, "what": place or thing} per deed, e.g. [{"do":"read","what":"letter"}] or '
        '[{"do":"go","what":"old ruin"}, {"do":"read","what":"cookbook"}]; otherwise []. '
        "List the deeds they asked for, in the order they said them: you do them one after another, in that order. "
        "Only what was actually said in this talk; don't add steps of your own. "
        'Getting them a thing in the middle of an errand (bring, fetch, buy) is a deed in its place too: '
        '{"do":"give","what":"<thing>"}, e.g. "go to the market, then bring me water" = '
        '[{"do":"go","what":"market"}, {"do":"give","what":"water"}]. '
        'Coming back to tell them something is a deed too: {"do":"tell","what":"<their name>","about":"<what>"}, '
        'e.g. "read the letter and come tell me" = [{"do":"read","what":"letter"}, '
        '{"do":"tell","what":"<their name>","about":"what the letter says"}]. '
        f"Verbs: {deed_verbs()}. "
        'If they want a deed done at a set time ("meet me at the market tomorrow at 9", "after work", "before dark"), '
        'add "at": the time in their own words, e.g. {"do":"meet","what":"market","at":"tomorrow at 9"} '
        "(don't work out a day number yourself); "
        'a thing to hand over at a set time goes here too: {"do":"give","what":"bread","at":"before dark"}; '
        "leave it out when any time will do. "
        "Only list what you mean to do yourself; something you do right now in this reply needs no will_do. "
        'If they pay you for it, put the cash in "price" too; they pay you first.'
    )


WILL_DO_MAX = 5  # 一笔里最多几步


def will_do_list(raw: Any) -> List[Dict[str, str]]:
    """"will_do" 里答应做的事，按说的先后：[{"do": "read", "what": "letter"}, {"do": "tell", "what": "Bea",
    "about": "what it says"}]，也认 "read letter" 这样的短句。最多 WILL_DO_MAX 件；先后就是做的步骤（reply_terms）。"""
    if isinstance(raw, (str, dict)):
        raw = [raw]
    out: List[Dict[str, str]] = []
    for x in raw if isinstance(raw, list) else []:
        about = at = ""
        if isinstance(x, dict):
            do, what = str(x.get("do") or x.get("action") or "").strip(), str(x.get("what") or x.get("target") or "")
            about = str(x.get("about") or x.get("topic") or "").strip()[:160]
            at = str(x.get("at") or x.get("when") or "").strip()[:40]
        else:
            do, _, what = str(x or "").strip().partition(" ")
        do, what = do.lower()[:24], what.strip()[:60]
        deed = {"do": do, "what": what, **({"about": about} if about else {}), **({"at": at} if at else {})}
        if re.fullmatch(r"[a-z][a-z _]{0,23}", do) and deed not in out:
            out.append(deed)
    return out[:WILL_DO_MAX]


def promised_things(raw: Any) -> List[str]:
    """"promise" 里答应的东西：一样一个词，几样用逗号 / and 隔开（"beans, water"）。"""
    if isinstance(raw, list):
        raw = ", ".join(str(x) for x in raw)
    out: List[str] = []
    for part in re.split(r"\s*(?:,|;|/|&|\band\b)\s*", str(raw or "").strip().lower()):
        word = re.sub(r"^(?:some|a|an|the|more)\s+", "", part.strip()).replace(" ", "_")
        if re.fullmatch(r"[a-z][a-z0-9_]{0,40}", word) and word not in out:
            out.append(word)
    return out[:4]


def _invoke_dialogue_primary(prompt: str) -> tuple[str, Dict[str, Any]]:
    """Qwen 主路径（无 GBNF）。返回 (raw_text, provider_info)。"""
    from llm_router import invoke_primary

    # 1–2 句台词 + 可选 mood/favor，token 仍宜少，避免拖到超时后 raw=null
    max_tokens = int(os.getenv("DIALOGUE_MAX_TOKENS", "400"))
    timeout = float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30"))
    info: Dict[str, Any] = {
        "used": False,
        "error": "",
        "grammar_preview": "",
        "provider": "qwen",
        "fallback_used": False,
    }
    raw = invoke_primary(prompt, max_tokens=max_tokens, timeout=timeout)
    return (raw if isinstance(raw, str) else str(raw)), info


# 人设里写着有事要瞒（「keeps this to himself and never admits it」）：照着人设演，不逼她把做过的事照实说出来
_HIDES_RE = re.compile(r"\bkeeps? (?:\w+ ){1,3}to (?:him|her|them|your)sel(?:f|ves)\b|\bnever (?:admit|told|tell)|\badmits? (?:\w+ )?only\b", re.I)


def hides_something(agent) -> bool:
    return bool(_HIDES_RE.search(str(getattr(agent, "background", "") or "")))


RECORD_TOKENS = 600  # 照记录回话：每条一句再加台词，DIALOGUE_MAX_TOKENS 常常设得装不下
DOINGS_TOLD = 4  # 问「最近做了什么」说几件
ASKED_KINDS = {
    "one": "one particular thing in the past: one meeting, promise or errand, whether it was done, were you on time, have you been to a place",
    "doings": "what you have been doing lately, in general",
    "orders": "the whole list of what you were asked to do or promised",
    "plans": "what you will do from now on, or whether you are free",
    "saw": "what you saw at some place",
    "none": "not about you: a joke, small talk, other people, the world, a new request",
}


ASKED_FIELD = '"asked":"<kinds>",'  # 回话 JSON 里的一格；照抄样板等于没填


def asked_note(other: str) -> str:
    return (f'"asked": what {other} just asked about you, one or more of these words, comma-separated: '
            + "; ".join(f"{k} = {v}" for k, v in ASKED_KINDS.items()) + ".\n")


def _kinds(text: str) -> List[str]:
    found = list(dict.fromkeys(re.findall(r"\b(?:" + "|".join(ASKED_KINDS) + r")\b", str(text or "").lower())))
    return [k for k in found if k != "none"] or found[:1]


def _asked_in(raw: str) -> List[str]:
    """回话里 "asked" 填的那几类；没填、填的认不出来是 []。"""
    for cand in reversed(_extract_json_objects(_strip_reasoning(raw or ""))):
        try:
            got = json.loads(cand).get("asked")
        except (ValueError, AttributeError):
            continue
        if got:
            return _kinds(" ".join(map(str, got)) if isinstance(got, list) else got)
    return []


def _asked_kinds(me: str, other: str, asked: str, history=None) -> List[str]:
    """回话里没填 "asked" 时单独问一次：对方这句问的是她自己的哪几类事；听不出来就是 none。"""
    from llm_router import invoke_primary

    kinds = "\n".join(f"{k}: {v}" for k, v in ASKED_KINDS.items())
    raw = str(invoke_primary(
        f'{history_block(history)}{other} says to {me}: "{asked}"\n\nWhat is {other} asking {me} ("you") about?\n{kinds}\n'
        "Answer with that word only (two words if they ask two things).",
        max_tokens=12, timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30"))) or "")
    return _kinds(_strip_reasoning(raw)) or ["none"]


def must_tell(kind: str, lines: List[str]) -> List[str]:
    """问的是这一类，记录（npc_tools.record_lines）里哪几条必须说到：由代码挑，不让模型自己省。"""
    def those(*heads: str) -> List[str]:
        return [x for x in lines if x.startswith(heads)]

    if kind == "orders":
        return those("you agreed to: ")
    if kind == "plans":
        return those("ahead: ") + [x for x in those("you agreed to: ") if x.endswith("still to do")]
    if kind == "saw":
        return those("you saw: ")
    if kind == "doings":
        did = those("you did: ")  # 新的在前；光走到一个地方的排后面，说的时候还按先后
        picked = sorted(did, key=lambda x: "did nothing else there" in x)[:DOINGS_TOLD]
        return [x for x in did if x in picked]
    return []


def _from_her_record(
    world, tool_run, *, me: str, other: str, asked: str, agent, memory=None, tic: str = "", history=None, also: str = "",
    max_chars: int = NPC_LINE_MAX, kinds: Optional[List[str]] = None,
) -> str:
    """她这一轮查过自己的记录、对方问的又正是她自己的事：问的是哪几类（kinds，回话时顺手填的；没填就单独问一次），
    必须说到的几条由代码挑好（must_tell），再单独问一次，只给这几条，让她每条说成一句、组成台词，漏说的由代码接上（_tell_all）。旧笔记、以前编过的话混不进来。
    问的不是这些、没查到、没说好：""，用原来的回答。also：这句里还得带到的（答应下来的、刚做的）。"""
    from npc_tools import NpcToolbox, record_lines

    calls = list(tool_run.calls) if tool_run is not None else []
    if not asked or hides_something(agent) or not record_lines(calls):
        return ""
    from llm_router import invoke_primary

    prompt = raw = text = ""
    clauses: Optional[List[str]] = None
    try:
        kinds = kinds or _asked_kinds(me, other, asked, history)
        if kinds == ["none"]:
            return ""
        if "saw" in kinds:  # 她查的时候常常没写地名：问到的那个地方见过什么，补上
            calls.append({"tool": "what_i_know", "result": NpcToolbox(world, me, memory=memory, partner=other).saw_where(asked)})
        lines = record_lines(calls)
        chosen = list(dict.fromkeys(x for k in kinds for x in must_tell(k, lines)))
        must = len(chosen)
        lines = chosen + [x for x in lines if x not in chosen]  # 其余的也给：万一归错了类，答案在里面
        rule = f"Pick the lines that answer {other}'s question, and only those."
        if must:
            rule = (f"Tell every one of R1 to R{must}." if must > 1 else "Tell R1.") + (
                f" If {other}'s question is really about one thing in another line, tell that line instead." if "one" not in kinds
                else f" And any other line that answers {other}'s question.")
        record = "\n".join(f"R{i}. {x}" for i, x in enumerate(lines, 1))
        prompt = f"""You are {me}, talking with {other}. Profile: {getattr(agent, "personality", "")}; {getattr(agent, "background", "")}
{tic_note(tic)}{history_block(history)}{other} just said: "{asked}"

Your record of what you really did, saw and agreed to. It is right even where you said otherwise before:
{record}

{rule}
1. "from": for each, a short clause telling it: what it was and how it turned out. "LATE" means you were not on time: say how late. Keep to what the line says: going to a place is not fetching, checking or finding anything there. 
2. "text": what you say aloud, in character: all those clauses, each said once, joined naturally, nothing added about your doings, finds or plans. Speak to {other} as "you". At most {max_chars - 40} characters. Both in the language {other} speaks: put the record's words into it.{" Also say: " + also if also else ""}
If {other} isn't asking about {me} at all (a joke, someone else, a new request): "from":[] and "text":"".
Return ONLY JSON: {{"from":[{{"r":"R1","say":"..."}}],"text":"..."}}"""
        raw = str(invoke_primary(prompt, max_tokens=RECORD_TOKENS, timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30"))) or "")
        clauses = _from_record(raw, len(lines))
        text = next((str(json.loads(c).get("text") or "").strip() for c in reversed(_extract_json_objects(_strip_reasoning(raw)))), "")
    except Exception as e:  # noqa: BLE001
        logger.warning("answer from the record failed for %s: %s", me, e)
        clauses = None
    out = _tell_all(clip_line(text, max_chars), clauses, max_chars) if clauses and text else ""
    if prompt:
        _record_dialogue_trace(prompt=prompt, raw=raw, ok=bool(out), error="" if out or clauses == [] else "unusable",
                               meta={"speaker_b": me, "speaker_a": other, "step": "record"})
    return out


def _from_record(raw: str, count: int) -> Optional[List[str]]:
    """"from" 里那几条记录各自说成的话；没写 "from"、编号对不上（一共 count 条）是 None。"""
    for cand in reversed(_extract_json_objects(_strip_reasoning(raw or ""))):
        try:
            picked = json.loads(cand).get("from")
        except (ValueError, AttributeError):
            continue
        if isinstance(picked, list):
            out = []
            for x in picked:
                m = re.fullmatch(r"R?(\d+)", str(x.get("r") if isinstance(x, dict) else "").strip())
                said = str(x.get("say") or "").strip() if isinstance(x, dict) else ""
                if not m or not 1 <= int(m.group(1)) <= count or not said:
                    return None
                out.append(said)
            return list(dict.fromkeys(out))
    return None


def _bits(text: str) -> set:
    """两个字一组（英文按词）。"""
    text = text.lower()
    han = re.findall(r"[\u3040-\u30ff\u3400-\u9fff]+", text)
    return {h[i:i + 2] for h in han for i in range(max(1, len(h) - 1))} | set(re.findall(r"[a-z0-9]+", text))


def _told(clause: str, text: str, others: List[str]) -> bool:
    """台词里说没说到这一句：说到了只有这一句才有的字词（「密室」「迟到」；「已办妥」哪句都有，不算）。
    没有这样的字词就看有没有三分之一出现过。"""
    want, said = _bits(clause), _bits(text)
    own = want - set().union(*map(_bits, others)) if others else set()
    return bool(own & said) if own else not want or len(want & said) * 3 >= len(want)


def _tell_all(text: str, clauses: List[str], max_chars: int) -> str:
    """挑了却没说出来的，接在台词后面；放不下的不接。"""
    for clause in clauses:
        if _told(clause, text, [c for c in clauses if c != clause]):
            continue
        joined = text if re.search(r"[.!?…。！？]$", text) else text + ("。" if re.search(r"[\u3040-\u9fff]", text) else ".")
        clause = clause if re.search(r"[.!?…。！？]$", clause) else clause + ("。" if re.search(r"[\u3040-\u9fff]", clause) else ".")
        joined += ("" if re.search(r"[。！？]$", joined) else " ") + clause
        if len(joined) <= max_chars:
            text = joined
    return text


def _tool_turn(
    world,
    me: str,
    other: str,
    prompt: str,
    *,
    phase: str,
    memory=None,
    loop=None,
    can_act: bool = False,
    answer_to: str = "",
    rule: str = "",
):
    """me 说话前先用工具查（npc_tools，开口那句 phase="open"、回话 phase="talk"）；回话时还能动手。
    me 没开工具（npc_tools.tools_wanted）、是玩家、出错：返回 None，调用方走单次调用。"""
    if world is None or not me:
        return None
    try:
        from npc_tools import TALK_CALLS, NpcToolbox, run_tool_loop, tools_wanted

        if not tools_wanted(world, me, "talk"):
            return None
        box = NpcToolbox(world, me, phase=phase, memory=memory, loop=loop, partner=other, can_act=can_act)
        return run_tool_loop(
            prompt,
            box,
            meta={"speaker_a": other if phase == "talk" else me, "speaker_b": me if phase == "talk" else other,
                  "step": "reply" if phase == "talk" else "utterance"},
            max_calls=TALK_CALLS,
            max_tokens=int(os.getenv("DIALOGUE_MAX_TOKENS", "400")),
            timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30")),
            final_note=(
                f'Now answer what {other} just said to you: "{answer_to}". {rule} Use what you looked up when it helps; '
                "don't change the subject to your own needs unless they asked."
                if answer_to else f"Now say your line to {other}, using what you looked up when it helps."
            ),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("dialogue tools failed for %s: %s", me, e)
        return None


def _repair_dialogue_local_gbnf(
    draft: str,
    *,
    speaker_a: str,
    speaker_b: str,
    player_message: str,
) -> tuple[str, Dict[str, Any]]:
    """本地 GBNF：把 Qwen 草稿压成合法对话 JSON。"""
    from gbnf import generate_dialogue_grammar, dialogue_limits_prompt_block
    from llm_router import build_repair_prompt, invoke_local_gbnf

    grammar_str = generate_dialogue_grammar(speaker_a, speaker_b, player_message)
    info: Dict[str, Any] = {
        "used": True,
        "error": "",
        "grammar_preview": grammar_str[:1200],
        "provider": "local_gbnf",
        "fallback_used": True,
    }
    schema = (
        f'{{"lines":[{{"speaker":"{speaker_b}","text":"..."}}]}}\n'
        f"{dialogue_limits_prompt_block()}\n"
        f"Do not include {speaker_a}'s utterance in lines."
    )
    repair_prompt = build_repair_prompt(
        draft=draft or "(empty)",
        schema_hint=schema,
        repair_context=f"player={speaker_a}; npc={speaker_b}",
    )
    max_tokens = int(os.getenv("DIALOGUE_MAX_TOKENS", "768"))
    try:
        raw = invoke_local_gbnf(repair_prompt, grammar_str, max_tokens=max_tokens)
        return (raw if isinstance(raw, str) else str(raw)), info
    except Exception as e:
        info["error"] = str(e)
        logger.warning("dialogue local GBNF repair failed: %s", e)
        raise


def _record_dialogue_trace(**kwargs) -> str:
    try:
        import sys
        from pathlib import Path

        web_path = str(Path(__file__).resolve().parent.parent / "web")
        if web_path not in sys.path:
            sys.path.insert(0, web_path)
        from llm_trace import record_llm_trace

        return record_llm_trace(kind="dialogue", **kwargs)
    except Exception as e:
        logger.debug("record_llm_trace failed: %s", e)
        return ""


_PLACEHOLDER_RE = re.compile(
    r"^(<"
    r"[^>]{0,40}"
    r">"
    r"|NPC[_\s]?TEXT"
    r"|\.\.\."
    r"|your reply here"
    r"|insert (reply|text) here"
    r")$",
    re.I,
)


def _is_placeholder_npc_text(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if _PLACEHOLDER_RE.match(t):
        return True
    low = t.lower()
    if "npc reply" in low or "npc_text" in low:
        return True
    # 整句被尖括号包住
    if t.startswith("<") and t.endswith(">") and len(t) <= 48:
        return True
    return False


def _speaker_facts_block(knowledge) -> str:
    """发起方已知信息（不含对方秘密）。"""
    if knowledge is None:
        return "(no known facts yet)"
    parts: List[str] = []
    for c in list(getattr(knowledge, "facts", None) or [])[:8]:
        parts.append(f"- [{c.name}] {c.text}")
    for c in list(getattr(knowledge, "rumors", None) or [])[:4]:
        parts.append(f"- rumor [{c.name}] {c.text}")
    if not parts:
        return "(no known facts yet — ask questions)"
    blob = "\n".join(parts)
    if len(blob) > 500:
        blob = blob[:500] + "…"
    doubts = getattr(knowledge, "doubts", "")
    return f"{blob}\n- {doubts}" if doubts else blob


def _parse_utterance_payload(text: str) -> Optional[str]:
    """解析发起方发言 JSON: {\"text\":\"...\"}。"""
    if not text:
        return None
    cleaned = _strip_reasoning(text)
    candidates: List[str] = []
    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", cleaned)
    if fence:
        candidates.append(fence.group(1))
    candidates.extend(reversed(_extract_json_objects(cleaned)))
    if cleaned.strip().startswith("{"):
        candidates.append(cleaned.strip())

    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        line = str(obj.get("text") or obj.get("utterance") or "").strip()
        if line:
            return _unescape_text(line)

    # 宽松：整段非 JSON 短句也可
    plain = cleaned.strip().strip('"').strip("'")
    if plain and len(plain) <= 220 and "{" not in plain and not _is_placeholder_npc_text(plain):
        return plain
    return None


def _parse_utterance_extras(text: str) -> Dict[str, Any]:
    cleaned = _strip_reasoning(text or "")
    for cand in reversed(_extract_json_objects(cleaned)):
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and (obj.get("text") or obj.get("utterance")):
            return _parse_heart_extras(obj)
    return {}


def _is_player(world, name: str) -> bool:
    if world is None or not name:
        return False
    try:
        rows = world.run_query(
            """
            MATCH (p:Person {name: $n})
            RETURN coalesce(p.is_player, false) AS ip, coalesce(p.role, '') AS role
            LIMIT 1
            """,
            n=name,
        ) or []
    except Exception:
        return False
    return bool(rows) and (bool(rows[0].get("ip")) or rows[0].get("role") == "player")


def _heart_blocks(world, me: str, other: str, knowledge=None) -> tuple[str, str]:
    """(内心 + 关系 + 势力块, 求助格式块)。玩家自己不生成求助任务。"""
    if world is None:
        return "", ""
    try:
        inner = load_inner_life(world, me)
        heart = inner_life_block(inner, listener=other, world=world)
    except Exception as e:
        logger.debug("inner life block failed: %s", e)
        heart = ""
    try:
        from combat import why_hostile

        enemy = why_hostile(world, me, other)
    except Exception as e:
        logger.debug("hostility rules failed: %s", e)
        enemy = None
    if enemy:
        line = f"You see {other} as an enemy: {enemy['text']}."
        heart = f"{heart}\n{line}" if heart else line
    try:
        from rulebook import context

        for line in context(world, me, other):  # 内容包规则：面对对方时的几行（context/3）
            heart = f"{heart}\n{line}" if heart else line
    except Exception as e:
        logger.debug("context rules failed: %s", e)
    favor = ""
    try:
        if not _is_player(world, me):
            options = _askable(world, me, other)
            if options:
                favor = favor_prompt_block(options)
    except Exception:
        favor = ""
    return heart, favor


def _shared_history(memory, me: str, other: str, top_k: int = 2) -> List[str]:
    """我和对方之间的过往（记忆检索，只保留提到对方的）。"""
    if memory is None or not other:
        return []
    try:
        hits = memory.search(me, f"{other} talked together", top_k=top_k + 3) or []
    except Exception:
        return []
    from routine import memory_line

    out: List[str] = []
    for h in hits:
        t = str(h.get("text") or "").strip()
        line = memory_line(dict(h, text=t[:160]))
        if t and other in t and line not in out:
            out.append(line)
        if len(out) >= top_k:
            break
    return out


MEM_HINTS = 5  # 双方的往来 2 条 + 跟这句话有关的 3 条：少了后面的就被挤掉


def _memory_block(mem_hints: List[str], lately: Optional[List[str]] = None) -> str:
    """「Memory hints:」后面那截：想起来的几条，再加最近做了、看到了什么。"""
    out = "; ".join(mem_hints[:MEM_HINTS]) if mem_hints else "none"
    if lately:
        out += ("\nWhat you did and saw lately, oldest first (if they ask what you did or saw, answer from this and "
                "from the things you know of; never make up what a place looks like or holds): " + "; ".join(lately))
    return out


# 以前编过的话会留在原话、关系笔记里，再问起来就照着编：说明哪个算数
DEEDS_RULE = ("If they ask what you did, where you went, whether you did something and when, or what they have told you to do, tell it from your record (what you did "
              "and saw lately; recent_history for your doings; check_schedule for orders, promises, meetings, being on time "
              "and plans), naming the real places and things. The record is right where "
              "your notes on people or your own earlier words say otherwise: then own up to it, late or undone included. "
              "Asked what you have been doing, go over the few things that mattered most, not just the last one. "
              "Something the record doesn't show, you didn't do: add no chores or finds of your own.")


def _lately(loop, me: str, knowledge) -> List[str]:
    """最近做了什么：有行为日志就归成一件件事（recap），再加见过什么；没有就照记忆里的。"""
    remembered = list(knowledge.lately) if knowledge else []
    try:
        import recap

        did = recap.lines(loop.get_agent_state(me).history, me, limit=6, chars=1200) if loop is not None else []
    except Exception:  # noqa: BLE001
        did = []
    return [x for x in remembered if "] Saw " in x] + did[::-1] if did else remembered


def _build_speaker_utterance_prompt(
    *,
    speaker_a: str,
    speaker_b: str,
    location: str,
    agent_a,
    partner_brief: str,
    facts_block: str,
    mem_hints: List[str],
    max_chars: int,
    retry_note: str = "",
    situation: str = "",
    heart_block: str = "",
    favor_block: str = "",
    tic: str = "",
    lately: Optional[List[str]] = None,
) -> str:
    retry = f"{retry_note}\n" if retry_note else ""
    hints = _memory_block(mem_hints, lately)
    goal = (getattr(agent_a, "goal", "") or "").strip() or "(none set)"
    heart = f"{heart_block}\n" if heart_block else ""
    favor = f"{favor_block}\n" if favor_block else ""
    from saying import NOTE as says_note

    fmt = '{"text":"...","topic":"what this line is about, 1-4 words, same language","mood":"one word","says":[]' + (',"favor":{...}' if favor_block else "") + "}"
    return f"""{retry}You are {speaker_a} at {location}. You will speak ONE line to {speaker_b}.
{face_to_face(speaker_b)}
Profile: {agent_a.personality}; {agent_a.background}; mood={agent_a.mood}
{tic_note(tic)}Current goal: {goal}
Your situation: {situation or '(nothing pressing)'}
{heart}About {speaker_b}: {partner_brief}
What you know (do not invent beyond this):
{facts_block}
Memory hints: {hints}
{DIALOGUE_CRAFT}
Write one in-character line: greet, confide, tease, apologise, share news, or ask for help. If your goal needs something, say what it means to you, not just what is missing. Speak in {_speech_language()} only. Keep it to one or two short sentences, under {max_chars} characters, and finish the sentence.
{says_note}
{favor}Return ONLY JSON: {fmt}
JSON:"""


def _llm_speaker_utterance(
    world,
    speaker_a: str,
    speaker_b: str,
    location: str,
    *,
    memory=None,
) -> tuple[str, Dict[str, Any]]:
    """
    第一次 LLM call：生成发起方发言。
    返回 (utterance, meta)；失败时 utterance 为空字符串。
    """
    import time as _time

    max_chars = NPC_LINE_ASK
    meta: Dict[str, Any] = {
        "phase": "utterance",
        "speaker_a": speaker_a,
        "speaker_b": speaker_b,
        "location": location,
        "provider": "qwen",
    }

    agent_a = (
        AgentProfile.from_world(world, speaker_a)
        if world
        else AgentProfile(world, speaker_a)
    )
    if memory:
        agent_a.set_memory(memory)

    # 对方只给公开人设，不塞对方秘密知识
    partner_brief = "someone nearby"
    try:
        agent_b = (
            AgentProfile.from_world(world, speaker_b)
            if world
            else AgentProfile(world, speaker_b)
        )
        partner_brief = f"{agent_b.personality}; {agent_b.background}"
        if len(partner_brief) > 180:
            partner_brief = partner_brief[:180] + "…"
    except Exception:
        pass

    knowledge_a = load_npc_knowledge(
        world,
        speaker_a,
        memory=memory,
        player_message=f"talk to {speaker_b}",
        listener=speaker_b,
    )
    facts_block = _speaker_facts_block(knowledge_a)
    mem_hints = [m[:160] for m in (knowledge_a.memory_snippets or [])[:3] if m]
    mem_hints = _health_checked(world, _shared_history(memory, speaker_a, speaker_b) + mem_hints)
    heart_block, favor_block = _heart_blocks(world, speaker_a, speaker_b, knowledge_a)

    # 开口那句也要知道之前已经跟对方说过什么，不然每次都把同一件事重新求一遍
    situation_a = situation_brief(world, speaker_a) + earlier_block(speaker_a, speaker_b)
    try:  # 她来找他是为了什么（决策的 Talk + topic，或者计划里托他办的那件事）：开口就说
        import asking

        why_here = asking.topic_line(world, speaker_a, speaker_b) if world else ""
    except Exception:  # noqa: BLE001
        why_here = ""
    if why_here:
        situation_a = (situation_a.rstrip() + "\n" if situation_a.strip() else "") + why_here
    prompt = _build_speaker_utterance_prompt(
        speaker_a=speaker_a,
        speaker_b=speaker_b,
        location=location,
        agent_a=agent_a,
        partner_brief=partner_brief,
        facts_block=facts_block,
        mem_hints=mem_hints,
        lately=knowledge_a.lately,
        max_chars=max_chars,
        situation=situation_a,
        heart_block=heart_block,
        favor_block=favor_block,
        tic=knowledge_a.verbal_tic,
    )

    t0 = _time.perf_counter()
    raw = ""
    try:
        tool_run = _tool_turn(world, speaker_a, speaker_b, prompt, phase="open", memory=memory)
        if tool_run is not None and tool_run.final:
            raw = tool_run.final
            meta["provider"] = f"tools:{tool_run.mode}"
        else:
            raw, ginfo = _invoke_dialogue_primary(prompt)
            meta["provider"] = ginfo.get("provider", "qwen")
        if tool_run is not None and tool_run.calls:
            meta["tools"] = tool_run.calls
            if tool_run.trace_id:
                meta["tool_trace_id"] = tool_run.trace_id
    except Exception as e:
        logger.warning("speaker utterance LLM failed: %s", e)
        _record_dialogue_trace(
            prompt=prompt,
            raw="",
            ok=False,
            error=f"utterance invoke: {e}",
            meta=meta,
            elapsed_ms=(_time.perf_counter() - t0) * 1000,
        )
        return "", meta

    text = _parse_utterance_payload(raw)
    if text and _is_placeholder_npc_text(text):
        text = None
    said_before: List[str] = []
    try:
        if EARLIER_LINES is not None:
            said_before = [str(t) for t in EARLIER_LINES(speaker_a, speaker_b)]
    except Exception:  # noqa: BLE001
        said_before = []
    false_claims = _line_problems(world, speaker_a, speaker_b, [text], said=said_before, knowledge=knowledge_a,
                                  says=_parse_utterance_extras(raw).get("says")) if text else []
    if false_claims:
        text = None

    if not text:
        # 一次短重试
        why = (
            f"Your previous line was not usable: {'; '.join(false_claims)}. "
            if false_claims else "Previous answer was invalid. "
        )
        retry_prompt = _build_speaker_utterance_prompt(
            speaker_a=speaker_a,
            speaker_b=speaker_b,
            location=location,
            agent_a=agent_a,
            partner_brief=partner_brief,
            facts_block=facts_block,
            mem_hints=mem_hints,
            lately=knowledge_a.lately,
            situation=situation_a,
            max_chars=max_chars,
            retry_note=(
                f"IMPORTANT: {why}"
                f"Output real speech from {speaker_a} to {speaker_b} as JSON."
            ),
            heart_block=heart_block,
            favor_block=favor_block,
            tic=knowledge_a.verbal_tic,
        )
        try:
            raw2, _ = _invoke_dialogue_primary(retry_prompt)
            text = _parse_utterance_payload(raw2)
            if text and (
                _is_placeholder_npc_text(text)
                or _line_problems(world, speaker_a, speaker_b, [text], said=said_before, strict=False)
            ):
                text = None
            raw = raw2 or raw
            prompt = retry_prompt
        except Exception as e:
            logger.warning("speaker utterance retry failed: %s", e)

    if text:
        text = with_tic(clip_line(text, NPC_LINE_MAX), knowledge_a.verbal_tic)
        extras = _parse_utterance_extras(raw)
        import claims

        extras["loose"] = claims.loose(world, extras.pop("says", None))  # 说得像真有、世界里没有的：聊完记下（claims.doubt）
        if not favor_block:
            extras.pop("favor", None)
        else:
            favor = _checked_favor(world, extras.get("favor"), speaker_a, speaker_b)
            favor = favor or _guess_favor(world, [text], speaker_a, speaker_b)
            if favor:
                extras["favor"] = favor
            else:
                extras.pop("favor", None)
        meta.update(extras)
        tid = _record_dialogue_trace(
            prompt=prompt,
            raw=raw,
            ok=True,
            error="",
            meta=meta,
            parsed={"text": text, **extras},
            elapsed_ms=(_time.perf_counter() - t0) * 1000,
        )
        meta["trace_id"] = tid
        import sources

        line: Dict[str, Any] = {"speaker": speaker_a, "text": text}
        sources.attach_free(world, speaker_a, line, knowledge=knowledge_a, shown=facts_block,
                            memories=mem_hints[:MEM_HINTS], calls=meta.get("tools"), topic=meta.pop("topic", ""))
        meta["line"] = line
        return text, meta

    _record_dialogue_trace(
        prompt=prompt,
        raw=raw,
        ok=False,
        error="unparseable utterance",
        meta=meta,
        elapsed_ms=(_time.perf_counter() - t0) * 1000,
    )
    return "", meta


HISTORY_TURNS = 8


def _serves(world, who: str, master: str) -> bool:
    """who 是不是 master 的侍从（人物属性 serves，内容包 estate）。"""
    if world is None:
        return False
    try:
        return bool(world.run_query("MATCH (p:Person {name: $n}) WHERE p.serves = $m RETURN 1 AS ok", n=who, m=master))
    except Exception:  # noqa: BLE001
        return False


def _keep_keys_needed_later(world, terms: List[Dict[str, Any]], who: str) -> List[Dict[str, Any]]:
    """「去拿钥匙、开门、把里面的戒指拿来」列成了先把钥匙交出去：后面要去的地方、要拿的东西还锁在这把钥匙开的
    门里，交了自己就进不去，去掉这条（路上自然会去拿钥匙）。"""
    from todos import resolve_name

    def said(t: Dict[str, Any]) -> str:
        return str((t.get("do") or {}).get("what") if t["kind"] == "do" else t.get("what") or "")

    out = []
    for n, t in enumerate(terms):
        key = resolve_name(world, "Item", said(t), who=who) if t["kind"] == "give" else None
        rows = world.run_query(
            "MATCH (d:Item) WHERE d.locked = true AND coalesce(d.accepts_from, '') CONTAINS $k "
            "MATCH (l:Location {name: d.connects_to}) OPTIONAL MATCH (i:Item)-[:LOCATED_AT]->(l) "
            "RETURN d.name AS door, l.name AS place, collect(i.name) AS inside", k=f'"{key}"') or [] if key else []
        behind = {str(x) for r in rows for x in (r["door"], r["place"], *(r["inside"] or []))}
        if behind and any(resolve_name(world, label, said(x), who=who) in behind
                          for x in terms[n + 1:] for label in ("Item", "Location")):
            continue
        out.append(t)
    return out


def _is_player_name(world, name: str) -> bool:
    if world is None or not name:
        return False
    try:
        rows = world.run_query(
            "MATCH (p:Person {name: $n}) RETURN coalesce(p.is_player, false) AS pl, coalesce(p.role, '') AS role",
            n=name,
        ) or []
    except Exception:  # noqa: BLE001
        return False
    return bool(rows) and (bool(rows[0].get("pl")) or rows[0].get("role") == "player")


def history_block(history: Optional[List[Dict[str, str]]]) -> str:
    """这段对话里之前说过的话（玩家在对话框里连着聊时，NPC 要接得上）。"""
    turns = [
        (str(h.get("speaker") or "").strip(), str(h.get("text") or "").strip().replace('"', "'"))
        for h in (history or [])[-HISTORY_TURNS:]
        if isinstance(h, dict)
    ]
    turns = [(who, text[:200]) for who, text in turns if who and text]
    if not turns:
        return ""
    return "Conversation so far:\n" + "\n".join(f'{who}: "{text}"' for who, text in turns) + "\n"


# 之前聊天里这个人对对方说过的话：(说话的人, 听的人) -> 最近几句原话。模拟器启动时接上（见 GameLoop.said_to）。
EARLIER_LINES: Optional[Callable[[str, str], List[str]]] = None


def _health_checked(world, texts: List[str]) -> List[str]:
    """去掉与真实身体状况冲突的旧台词 / 记忆（survival.false_health_claims）。"""
    if world is None or not texts:
        return texts
    try:
        from survival import drop_false_health_lines

        return drop_false_health_lines(world, texts)
    except Exception:  # noqa: BLE001
        return texts


def _health_claims(world, text: str) -> List[str]:
    if world is None or not text:
        return []
    try:
        from survival import false_health_claims

        return false_health_claims(world, text)
    except Exception:  # noqa: BLE001
        return []


def _repeats(text: str, said: List[str]) -> bool:
    """和这段对话里自己说过的某句几乎一样。"""
    from difflib import SequenceMatcher

    t = (text or "").lower().strip()
    return bool(t) and any(SequenceMatcher(None, t, (s or "").lower().strip()).ratio() > 0.75 for s in said)


def face_to_face(listener: str) -> str:
    """提示词里的一句：当面说话，对方要叫"你"。"""
    return (f'You are talking to {listener} face to face: call them "you". Never say "{listener}", "he" or '
            f'"she" about them as if they were somewhere else (not in the favor reason either).')


# 当面称呼对方的名字：句首 / 叹词后接逗号（"Keeper, ..." "Hey Keeper, ..."），或逗号后收尾（"..., Keeper?"）
_VOCATIVE_LEAD = re.compile(r"(?:^|[.!?\"'(:;—–-]|\b(?:hey|oh|ah|look|listen|well|thanks|thank you|hello|hi|"
                            r"morning|evening|sorry|yes|no|okay|ok)[,!]?)\s*$", re.IGNORECASE)
_VOCATIVE_TAIL = re.compile(r"^\s*(?:[,.!?—–]|$)")


def talks_about_listener(text: str, listener: str) -> bool:
    """当面说话却用第三人称提对方（"Keeper's got water"、"can't let Keeper down"）。
    直接称呼（"Keeper, could you…"、"thanks, Keeper."）不算。"""
    if not text or not listener:
        return False
    for m in re.finditer(rf"\b{re.escape(listener)}\b", text, re.IGNORECASE):
        before, after = text[:m.start()], text[m.end():]
        lead = bool(_VOCATIVE_LEAD.search(before)) and after.lstrip().startswith((",", "!", "?", "—", "–"))
        tail = before.rstrip().endswith(",") and bool(_VOCATIVE_TAIL.match(after))
        if not (lead or tail):
            return True
    return False


# "I've got X" / "Got the X" / "I have a can of X" / "I'm holding X"：说自己手上有 X
_HAVE_RE = re.compile(
    r"(?:\bi(?:'ve| have)?\s+got|(?:^|[.!?;:—–-])\s*got|\bi\s+have|\bi(?:'m| am)\s+(?:holding|carrying))\s+"
    r"(?:(?:a|an|the|some|my|two|three|both|a few|plenty of)\s+)?"
    r"(?:(?:cans?|tins?|flasks?|bowls?|bottles?|loaf|loaves|pieces?|jars?|bags?|bunch|cups?)\s+of\s+)?"
    r"([a-z]+)",
    re.IGNORECASE,
)


def claimed_but_not_held(world, speaker: str, text: str) -> List[str]:
    """台词里说自己有、其实手上没有的东西（按物品种类比，"beans" 对上 canned）。
    只认确定是哪种物品的说法；对不上的词（"no"、"lucky"、"to"）不管。"""
    if world is None or not text:
        return []
    from goal_planner import item_kind_of

    said = [m.group(1).lower() for m in _HAVE_RE.finditer(text.replace("’", "'"))]
    if not said:
        return []
    try:
        rows = world.run_query(
            "MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) "
            "RETURN toLower(coalesce(i.item_kind, '')) AS k, toLower(i.name) AS n",
            n=speaker,
        ) or []
    except Exception:  # noqa: BLE001
        return []
    held = {str(r.get(f) or "") for r in rows for f in ("k", "n")} - {""}
    out: List[str] = []
    for word in said:
        kind = item_kind_of(world, word, descriptions=False)
        if kind and kind not in held and word not in held and word not in out:
            out.append(word)
    return out


def _line_problems(
    world, speaker: str, listener: str, texts: List[str], *, said: List[str], knowledge=None, strict: bool = True,
    says: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """生成的台词哪里不对（空 = 可以用）。健康造谣永远不行；泄密 / 复读 / 说有其实没有 / 当面说"他"
    / 问的、说的跟她知道的对不上（says，saying.py）只在第一次时退回重写。"""
    problems = [f"wrong about people's health: {c}" for c in _health_claims(world, " ".join(texts))]
    if strict:
        import saying

        problems += saying.problems(world, speaker, listener, says or [])
        fake = [w for t in texts for w in claimed_but_not_held(world, speaker, t)]
        if fake:
            problems.append(
                f"you said you have {', '.join(dict.fromkeys(fake))}, but you don't hold any; "
                'only say you have what is listed under "You hold"'
            )
        if any(talks_about_listener(t, listener) for t in texts):
            problems.append(f'you talked about {listener} as if they were elsewhere; you are talking to them, say "you"')
        if any(_repeats(t, said) for t in texts):
            problems.append("you repeated something you already said in this conversation; answer what they just said instead")
        missing = _unknown_requests(world, texts, speaker, listener)
        if missing:
            options = ", ".join(_askable(world, speaker, listener)) or "nothing"
            problems.append(
                f"you asked for {', '.join(missing)}, which you have no reason to think is around; "
                f"only ask for things from this list: {options}"
            )
    return problems


# 「带 / 拿 / 找 X 来」：X 是索要的东西（英文兜底；主防线是 favor 字段）
_REQUEST_RE = re.compile(
    r"\b(?:bring|fetch|grab|find|get)\s+(?:me\s+|us\s+)?(?:back\s+)?"
    r"(?:(?:a|an|the|some|any|my|your|that|this|those|more)\s+)?([a-z][a-z_\-]*(?:\s+[a-z][a-z_\-]*){0,2})",
    re.IGNORECASE,
)
# 跟在动词后但不是物件
_NOT_THINGS = {
    "it", "them", "this", "that", "these", "those", "him", "her", "me", "us", "you", "yourself", "here",
    "there", "back", "along", "out", "away", "up", "down", "in", "inside", "going", "ready", "word", "news",
    "help", "hope", "rest", "time", "someone", "anyone", "everyone", "something", "anything", "nothing",
    "lost", "hurt", "sick", "caught", "home", "over", "together", "what", "who", "where", "how",
    "why", "if", "to", "a", "an", "the", "one", "friend", "friends", "people", "way", "answers", "truth",
    "sleep", "warm", "moving", "started", "lucky", "better", "worse", "closer", "safe", "some", "real", "used",
    "any", "more", "enough", "plenty", "extra", "another", "others", "all", "much", "many", "few",
}


_CONNECTORS = {"if", "for", "and", "or", "to", "so", "when", "please", "from", "with", "before", "by", "at", "in", "you", "i"}


def _requested_phrases(texts: List[str]) -> List[str]:
    out: List[str] = []
    for t in texts:
        for m in _REQUEST_RE.finditer(str(t or "")):
            words = m.group(1).lower().split()
            # 「lantern if you can」只要 lantern
            cut = next((i for i, w in enumerate(words) if i and w in _CONNECTORS), len(words))
            words = words[:cut]
            if words and words[0] not in _NOT_THINGS:
                out.append(" ".join(words))
    return out


def _phrase_keys(phrase: str) -> List[str]:
    """短语里 1..3 个连续词拼成的候选键，长的在前。"""
    words = phrase.split()
    return ["".join(words[i:i + n]) for n in range(len(words), 0, -1) for i in range(len(words) - n + 1)]


def _unknown_requests(world, texts: List[str], speaker: str = "", listener: str = "") -> List[str]:
    """台词里索要了她够不着的东西：不在她的局部子图里，也不是某个人 / 地点（如凭空的 lantern）。"""
    if world is None or not speaker:
        return []
    phrases = _requested_phrases(texts)
    if not phrases:
        return []
    sg = local_subgraph(world, speaker, listener)
    out = []
    for p in phrases:
        keys = _phrase_keys(p)
        if not any(sg.allows(k) for k in keys) and not any(exists_named(world, k) for k in keys[-len(p.split()):]):
            out.append(p)
    return out


def _guess_favor(world, texts: List[str], speaker: str = "", listener: str = "") -> Optional[Dict[str, str]]:
    """台词里明明在要她清单上的东西却没填 favor：补一个，好落成任务。"""
    if world is None or not speaker:
        return None
    phrases = _requested_phrases(texts)
    if not phrases:
        return None
    sg = local_subgraph(world, speaker, listener)
    for p in phrases:
        item = next((sg.option_for(k) for k in _phrase_keys(p) if sg.option_for(k)), None)
        if item and not _has_the_only(world, speaker, item):
            why = next((t for t in texts if p.split()[0] in str(t).lower()), texts[0] if texts else "")
            return {"item": item, "why": str(why).strip()[:160], "reward": ""}
    return None


def _checked_favor(world, favor: Optional[Dict[str, str]], speaker: str, listener: str) -> Optional[Dict[str, str]]:
    """favor.item 只能是她清单上的东西（按叫法对上）；对不上就不落任务。"""
    if not favor or world is None:
        return favor
    want = favor.get("item") or ""
    item = local_subgraph(world, speaker, listener).option_for(want)
    return {**favor, "item": item} if item and not _has_the_only(world, speaker, item) else None


def _has_the_only(world, speaker: str, item: str) -> bool:
    """世上只有这一件、就在她自己手上：不用跟别人要。还有别的同类（再要一根木头）就不算。"""
    from saying import the_one

    try:
        name = the_one(world, item)
        return bool(name and world.run_query(
            "MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item {name: $i}) RETURN 1 AS ok LIMIT 1", n=speaker, i=name))
    except Exception as e:  # noqa: BLE001
        logger.debug("held check failed: %s", e)
        return False


def _askable(world, speaker: str, listener: str) -> List[str]:
    """她能开口要的东西：清单上的，去掉已经在她手上的独一件。"""
    return [o for o in local_subgraph(world, speaker, listener).options() if not _has_the_only(world, speaker, o)]


def earlier_block(speaker: str, listener: str, world=None) -> str:
    """之前已经跟对方说过的话：别再说一遍，接着往下聊。"""
    if EARLIER_LINES is None or not speaker or not listener:
        return ""
    try:
        lines = [str(t).strip().replace('"', "'") for t in EARLIER_LINES(speaker, listener) if str(t).strip()]
    except Exception:  # noqa: BLE001
        return ""
    lines = _health_checked(world, lines)
    # 以前凭空要过的东西不再喂回去，免得越说越当真
    lines = [t for t in lines if not _unknown_requests(world, [t], speaker, listener)]
    if not lines:
        return ""
    said = "\n".join(f'- "{t[:160]}"' for t in lines[-4:])
    return (
        f"\nEarlier you already told {listener}:\n{said}\n"
        "Don't repeat that (not even reworded). First answer what they just said. If they only thank you, agree "
        "or say goodbye, one short reply is enough - don't raise a new problem to fill the silence.\n"
    )


_TIME_TALK = re.compile(
    r"\b(when|what time|today|tonight|tomorrow|morning|afternoon|evening|noon|midnight|o'clock|"
    r"\d{1,2}(:\d{2})?\s*(am|pm)|\d{1,2}:\d{2}|day\s*\d+|free|busy|schedule|shift|(?:after|before) (?:work|dark|lunch|dinner))\b|"
    r"[今明][天早晚]|后天|早上|上午|中午|下午|傍晚|晚上|天黑|天亮|下班|上班|收工|几点|点钟|[\d一二两三四五六七八九十]\s*点|(小时|钟头|分钟)[之以]?后|第\s*\d+\s*[天日]", re.I)


def schedule_brief(world, name: str, topic: str, now: float) -> List[str]:
    """答应「几日几点」之前先看看自己那时候有没有空：对方说到时间，或者她手上已经约了几点的事时，
    把今天剩下的、明天（说到第几天就到那天）的班和约好的事列出来，冲突的标出来。"""
    import todos
    import when
    from routine import day_index, sim_time_of

    topic = str(topic or "")
    try:
        booked = any(todos._booked(t) for t in todos.load(world, name))
    except Exception:  # noqa: BLE001
        booked = False
    if not booked and not _TIME_TALK.search(topic):
        return []
    until = sim_time_of(day_index(now) + 2, 0)
    try:
        asked = when.book(world, topic, now, by=name)
    except Exception:  # noqa: BLE001
        asked = {}
    if when.window(asked):
        until = max(until, sim_time_of(day_index(when.window(asked)[0]) + 1, 0))
    rows = todos.schedule_lines(world, name, now=now, until=until)
    out = (["Your schedule (shifts and what you've agreed to do at set times):"] + rows) if rows else \
        ["Your schedule: nothing booked, no shifts until the end of tomorrow."]
    if when.window(asked):  # 对方说到的那个时候她在干什么：代码对好了直接告诉她，不靠她自己去对日程
        out.append(busy_at_line(world, name, asked, now))
    if rows:
        out.append("If they want something at a set time that clashes with this, say so and offer a time that "
                   "suits you; don't agree to be in two places at once.")
    return out


def busy_at_line(world, name: str, asked: Dict[str, Any], now: float) -> str:
    """「他们问的是 Day 3 09:00：那时你在 Tavern 上班（08:00–17:00）」或者「那时你有空」。asked：when.book 认出来的；
    问的是一段时间（「明天上午」）时，说这段里最早什么时候腾得出空。"""
    import todos
    import when
    from routine import stamp

    at, end = when.window(asked)
    exact = todos.exact(asked)
    said = stamp(at) if exact else when.say(asked)
    if exact:
        end = at + todos._hours(todos.BOOKED_HOURS)
    mine = todos.commitments(world, name, now=min(now, at), until=end)
    busy = [c for c in mine if c["start"] < end and at < c["end"] and not c.get("loose")]
    if not busy:
        return f"They are asking about {said}: you have nothing on then, so you are free to say yes."
    what = "; ".join(c["label"] + (f" (at {c['place']})" if c["place"] and c["kind"] == "booked" else "")
                     for c in busy)
    free = None if exact else todos.free_hour(mine, max(at, now), end)
    if free is not None:
        return (f"They are asking about {said}: you have some time then, from {stamp(free)}, but not all of it — "
                f"{what}. You can say yes for the time you are free.")
    return (f"They are asking about {said}: you are busy then — {what}. Unless it's at that same place, "
            "you can't do both: turn it down or offer another time, or say you'll give that up for them.")


def situation_brief(world, name: str, topic: str = "") -> str:
    """说话的人此刻的处境：在忙什么、缺什么、挂着什么委托、店里卖什么缺什么。
    topic：在聊什么（对方刚说的话）；连同她在忙的、要的东西一起，用来挑提哪些没读的东西。"""
    if world is None or not name:
        return ""
    lines: List[str] = []
    try:
        rows = world.run_query(
            """
            MATCH (p:Person {name: $n})
            RETURN coalesce(p.doing, '') AS doing, coalesce(p.trader, false) AS trader
            """,
            n=name,
        ) or []
    except Exception:
        rows = []
    about = [topic]
    try:
        from combat import now as _now
        from routine import format_clock

        lines.append(f"It is now {format_clock(_now(world))}.")  # 记忆、约定上的「几日几点」对着它看
        lines.extend(schedule_brief(world, name, topic, _now(world)))
    except Exception:  # noqa: BLE001
        pass
    if rows:
        about.append(str(rows[0].get("doing") or ""))
        if rows[0].get("doing"):
            lines.append(f"Right now you are trying to {rows[0]['doing']}.")
        import money

        lines.append(f"You have {money.text(money.have(world, name))}.")
    try:
        from job_board import open_requests

        for r in open_requests(world):
            if r["poster"] == name:
                pay = f"you'll pay {r['reward']} cash to whoever brings it" if r.get("reward") else "you can't pay much"
                lines.append(f"You NEED {r['kind']} and posted a request for it ({pay}). Reason: {r.get('reason') or '-'}")
                about += [str(r["kind"]), str(r.get("reason") or "")]
    except Exception:
        pass
    # 卡着的打算（intents）：聊天时她心里也挂着，可以顺口提、请人帮忙、打听、找活干
    try:
        import intents

        stuck = intents.load(world, name)[:STUCK_IN_TALK]
    except Exception:  # noqa: BLE001
        stuck = []
    owed = intents.helpers(world, name) if stuck else []
    for it in stuck:
        waits = intents.waiting_on(world, name, it, owed)
        if waits:  # 已经托了人：不再到处求，问起来说在等谁
            lines.append(f"You meant to {intents.text(it)} but can't yet: {intents.short(it)}; "
                         f"for now {intents.waiting_text(waits)}.")
        else:
            want = intents.wants(world, it)
            ask = f" (ask for help: someone could get you {', '.join(want)}, a tip, some work)" if want \
                else " (ask for help, a tip, some work)"
            lines.append(f"You meant to {intents.text(it)} but can't yet: {intents.short(it)}. "
                         f"If it fits the talk you may bring it up{ask}.")
        about.append(intents.text(it))
    lines.extend(_selling_brief(world, name))
    around = surroundings_brief(world, name, " ".join(a for a in about if a))
    if around:
        lines.append(around)
    lines.extend(on_sale_here(world, name))
    try:
        from survival import dialogue_health_block

        health = dialogue_health_block(world, name)
    except Exception:
        health = ""
    if health:
        lines.append(health)
    return "\n".join(lines)


def _selling_brief(world, name: str) -> List[str]:
    """她卖什么、多少钱：玩家当面要买，她报得出真价钱。"""
    try:
        import commissions

        rows = world.run_query("MATCH (p:Person) WHERE coalesce(p.is_player, false) OR p.role = 'player' "
                               "RETURN p.name AS n LIMIT 1") or []
        me = str(rows[0].get("n") or "") if rows else ""
        goods = commissions.for_sale(world, me, name) if me and me != name else []
    except Exception as e:  # noqa: BLE001
        logger.debug("selling brief failed: %s", e)
        return []
    return ["You sell: " + ", ".join(f"{g['kind'].replace('_', ' ')} ({g['price']} cash each)" for g in goods) + "."] if goods else []


def sold_here(world, name: str) -> List[Dict[str, Any]]:
    """她所在的地方能拿钞票直接买到的东西（交互表里「Buy …」那种用法），每样一条：
    {"thing": 递到手上的那种（archetype）, "price": 几张钞票, "label": 菜单上的说法, "at": 在哪件东西上买, "here": 地点}。"""
    try:
        from world_interactions import list_interactions, spawned_archetype, target_location, use_label

        here = _person_location(world, name)
        if not here:
            return []
        out: List[Dict[str, Any]] = []
        seen = set()
        for inter in list_interactions() or []:
            label = use_label(inter)
            thing = spawned_archetype(inter)
            if not label.startswith("Buy ") or not thing or (inter.target, label) in seen:
                continue
            if target_location(world, inter.target) != here:
                continue
            seen.add((inter.target, label))
            m = SALE_PRICE.search(label)
            out.append({"thing": thing, "price": int(m.group(1)) if m else 1, "label": label,
                        "at": inter.target, "here": here})
        return out
    except Exception:  # noqa: BLE001
        return []


def on_sale_here(world, name: str, *, limit: int = 3) -> List[str]:
    """她所在的地方能直接买到的东西（谁都能买）：有人跟她要这个，她知道最近的门路。"""
    return [f"Here at {x['here']}: {x['label'][0].lower()}{x['label'][1:]} at the {x['at']}."
            for x in sold_here(world, name)[:limit]]


SALE_PRICE = re.compile(r"\((\d+)\s")


def _person_location(world, name: str) -> str:
    rows = world.run_query(
        "MATCH (:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1", n=name,
    ) or []
    return str(rows[0].get("l") or "") if rows else ""


SURROUNDINGS_LIMIT = 14
UNREAD_LIMIT = 3  # 台词上下文里最多提几样还没读的东西
STUCK_IN_TALK = 2  # 台词上下文里最多提几件卡着的打算


def _known_recipes(stations: set, unknown: Optional[set] = None) -> List[str]:
    """内容包里的配方（recipes/*.json 展开的 craft_* 动作），只留世界里真有那台设施的。
    unknown：这个人还没学会的动作（knowledge.unknown_actions）；那些配方她还不会。"""
    try:
        from content import get_content

        actions = get_content().actions
    except Exception:  # noqa: BLE001
        return []
    out: List[str] = []
    for spec in actions.values():
        rpg = spec.get("rpg") or {}
        if rpg.get("system") != "craft":
            continue
        station = str(rpg.get("station") or "")
        if station and station not in stations:
            continue
        if spec.get("name") in (unknown or set()):
            continue
        counts: Dict[str, int] = {}
        for kind in rpg.get("inputs") or []:
            counts[kind] = counts.get(kind, 0) + 1
        needs = " + ".join(f"{n} {k}" for k, n in counts.items()) or "nothing"
        makes = (rpg.get("output") or {}).get("archetype") or (rpg.get("output") or {}).get("item_kind") or "?"
        label = rpg.get("label") or makes
        at = f" at a {station.replace('_', ' ')}" if station else ""
        out.append(f"{label} ({makes}) = {needs}{at}")
    return sorted(out)


def _learning(world, name: str, topic: str = "") -> Tuple[set, List[str]]:
    """name 还没学会的动作，以及她知道在哪、里面还有她没学到的东西的物品
    （"Cookbook at Cottage (a stained, dog-eared cookbook: …)"）。
    物品按她的信念找（见过 / 拿着），不看真实世界里别处有什么；多了只留跟 topic 有关的几样（recall）。"""
    try:
        from content import get_content
        from knowledge import news_for, unknown_actions

        content = get_content()
        rows = world.run_query(
            """
            MATCH (p:Person {name: $n})
            OPTIONAL MATCH (p)-[:KNOWS]->(l:Location)
            OPTIONAL MATCH (p)-[:KNOWS]->(f:Fact)
            RETURN properties(p) AS p, collect(DISTINCT l.name) AS places, collect(DISTINCT f.name) AS facts
            """,
            n=name,
        ) or []
        if not rows:
            return set(), []
        me, places, facts = dict(rows[0].get("p") or {}), rows[0].get("places") or [], rows[0].get("facts") or []
        things = world.run_query(
            """
            MATCH (p:Person {name: $n})
            OPTIONAL MATCH (p)-[s:KNOWS]->(a:Item) WHERE coalesce(a.item_kind, '') <> 'cash'
            WITH p, collect({i: a, at: s.loc, by: s.holder}) AS seen
            OPTIONAL MATCH (p)-[:HAS_ITEM]->(h:Item) WHERE coalesce(h.item_kind, '') <> 'cash'
            WITH seen, collect({i: h, at: null, by: $n}) AS held
            UNWIND seen + held AS x
            WITH x WHERE x.i IS NOT NULL
            RETURN DISTINCT x.i.name AS n, properties(x.i) AS p, x.at AS at, x.by AS by
            """,
            n=name,
        ) or []
    except Exception:  # noqa: BLE001
        # 查不了就当什么都会、什么都读过：提示词里会少几句，但要看得见（这里曾经一直静默地失败）
        logger.warning("learning lookup failed for %s", name, exc_info=True)
        return set(), []
    import recall

    cands: Dict[str, Tuple[str, str]] = {}
    for t in sorted(things, key=lambda r: str(r.get("n") or "")):
        if not t.get("n") or t["n"] in cands:
            continue
        if not any(news_for(t.get("p"), me, places=places, facts=facts, content=content).values()):
            continue
        where = "in your hands" if t.get("by") == name else (f"held by {t['by']}" if t.get("by") else
                                                           (f"at {t['at']}" if t.get("at") else ""))
        line = recall.describe(t["n"], t.get("p"), content, where)
        cands[t["n"]] = (line, recall.item_text(t["n"], t.get("p"), content))
    picked = recall.rank(topic, [(n, txt) for n, (_, txt) in cands.items()],
                         limit=UNREAD_LIMIT, fallback=UNREAD_LIMIT, keep_all=UNREAD_LIMIT)
    return unknown_actions(me, content), [cands[n][0] for n in picked]


READ_CHARS = 300  # 读过的东西上写的，最多带多长


def _read_things(world, name: str, topic: str = "") -> List[str]:
    """她读过的东西和上面写着什么（物品说明），多了只留跟话题有关的几样。
    问起来照这个说，不现编内容。"""
    try:
        from content import get_content
        from knowledge import teaches

        import recall

        content = get_content()
        rows = world.run_query(
            # 写成 type(r) = 'READ'：还没人读过东西时库里没这种关系，直接写 [:READ] 每次都会报警告
            "MATCH (:Person {name: $n})-[r]->(i:Item) WHERE type(r) = 'READ' "
            "RETURN i.name AS n, properties(i) AS p ORDER BY n",
            n=name,
        ) or []
    except Exception:  # noqa: BLE001
        logger.warning("read lookup failed for %s", name, exc_info=True)
        return []
    by_name = {str(r["n"]): dict(r.get("p") or {}) for r in rows if r.get("n")}
    picked = recall.rank(topic, [(n, recall.item_text(n, p, content)) for n, p in by_name.items()],
                         limit=UNREAD_LIMIT, fallback=UNREAD_LIMIT, keep_all=UNREAD_LIMIT)
    out = []
    for n in picked:
        props = by_name[n]
        text = recall.description(props, content).strip()
        if len(text) > READ_CHARS:
            text = text[: READ_CHARS - 1].rsplit(" ", 1)[0] + "…"
        taught = teaches(props, content)
        about = [*taught["places"], *taught["facts"]]
        line = f"You have read {n}. All it says: {text}" if text else f"You have read {n}."
        if about:
            line += f" (From it you learned of: {', '.join(about)}.)"
        out.append(line + " Don't add anything it doesn't say.")
    return out


FAR_LIMIT = 16  # 台词上下文里最多提几样不在身边、但她知道在哪的东西


def _known_far(world, name: str, topic: str, near: set) -> str:
    """不在身边、但她见过或听说过在哪的东西，按地方归好：问起别处有什么时照这个答。
    多了先留跟话题有关的，再留最近知道的。"""
    try:
        from knowledge import seen_things

        import recall

        far = [s for s in seen_things(world, name) if s["loc"] not in near]
        scores = recall.score(topic, [f"{s['loc']} {recall.item_text(s['name'], s.get('props'))}" for s in far])
    except Exception:  # noqa: BLE001
        logger.warning("known things lookup failed for %s", name, exc_info=True)
        return ""
    # 家具这类搬不动的，没说到就不提
    picked = [(x, s) for x, s in zip(scores, far) if x > 0 or (s.get("props") or {}).get("portable", True)]
    picked.sort(key=lambda p: -p[0])
    by_place: Dict[str, List[str]] = {}
    for _, s in picked[:FAR_LIMIT]:
        by_place.setdefault(str(s["loc"]), []).append(f"{s['name']} ({str(s['kind']).replace('_', ' ')})")
    return "; ".join(f"{place}: {', '.join(things)}" for place, things in by_place.items())


def surroundings_brief(world, name: str, topic: str = "") -> str:
    """说话的人身边真有的东西：手上拿着什么、这里和隔壁有什么、按世界里的设施能做什么。
    台词只许提这些（不然模型会编出不存在的棚子、炉子、锁）。"""
    if world is None or not name:
        return ""
    try:
        here_rows = world.run_query(
            "MATCH (:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l LIMIT 1", n=name
        ) or []
        here = here_rows[0]["l"] if here_rows else ""
        held = world.run_query(
            "MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) WHERE coalesce(i.item_kind, '') <> 'cash' "
            "RETURN i.name AS n, coalesce(i.archetype, i.item_kind, '') AS k ORDER BY n",
            n=name,
        ) or []
        near = world.run_query(
            """
            MATCH (:Person {name: $n})-[:LOCATED_AT]->(here:Location)
            OPTIONAL MATCH (here)-[:ADJACENT_TO]-(next:Location)
            WITH here, collect(DISTINCT next) AS nexts
            UNWIND [here] + nexts AS loc
            MATCH (i:Item)-[:LOCATED_AT]->(loc)
            WHERE NOT ()-[:HAS_ITEM]->(i)
            RETURN loc.name AS l, i.name AS n, coalesce(i.archetype, i.item_kind, '') AS k,
                   loc = here AS is_here
            ORDER BY is_here DESC, l, n
            """,
            n=name,
        ) or []
        stations = {
            str(r["k"]) for r in (world.run_query(
                "MATCH (i:Item) WHERE coalesce(i.portable, true) = false "
                "RETURN DISTINCT coalesce(i.item_kind, i.archetype, '') AS k"
            ) or []) if r.get("k")
        }
    except Exception as e:  # noqa: BLE001
        logger.debug("surroundings failed: %s", e)
        return ""

    def _thing(r) -> str:
        k = str(r.get("k") or "").replace("_", " ")
        return f"{r['n']} ({k})" if k and k.lower() != str(r["n"]).lower() else str(r["n"])

    import ownership

    lines = ["You hold: " + (", ".join(_thing(r) for r in held) if held else "nothing")]
    kept = ownership.held_for_others(world, name) if held else ""
    if kept:
        lines.append(f"Of these, not yours to give away or sell: {kept}")
    by_place: Dict[str, List[str]] = {}
    for r in near[:SURROUNDINGS_LIMIT]:
        by_place.setdefault(str(r["l"]), []).append(_thing(r))
    for place, things in by_place.items():
        tag = " (here)" if place == here else ""
        lines.append(f"At {place}{tag}: " + ", ".join(things))
    from npc_knowledge import with_ids

    topic = with_ids(topic)
    far = _known_far(world, name, topic, {here, *(str(r["l"]) for r in near)})
    if far:
        lines.append(f"Further off, where you last saw or heard of them: {far}")
    unknown, unread = _learning(world, name, topic)
    recipes = _known_recipes(stations, unknown)
    for thing in unread:
        lines.append(f"You know of {thing}, but you haven't read it, so you don't know what it teaches yet.")
    for thing in _read_things(world, name, topic):
        lines.append(thing)
    if recipes:
        # 说成她自己会做的：只写「这里能做」时模型会说成「你要是有灶台……」
        lines.append("Recipes you know (you can make these yourself: get the ingredients, go to the station): "
                     + "; ".join(recipes))
    lines.append(
        "These are the only things, places and recipes you can speak of. Don't invent others (no sheds, locks, cellars "
        "or stores that aren't listed); if something isn't here, say so plainly."
    )
    lines.append(
        'You only have what is under "You hold": what you ate, drank or gave away is gone, and things in a chest '
        "or on the ground aren't yours to claim until you pick them up. Food and drink are used as they are: "
        "don't invent pots, fire or other steps that nothing here says they need."
    )
    return "\n".join(lines)


def _build_dialogue_prompt(
    *,
    speaker_a: str,
    speaker_b: str,
    location: str,
    safe_msg: str,
    agent_b,
    style: str,
    clue_block: str,
    mem_hints: List[str],
    limits_block: str,
    limits: Dict[str, Any],
    retry_note: str = "",
    history: Optional[List[Dict[str, str]]] = None,
    speaker_is_player: bool = True,
    situation: str = "",
    heart_block: str = "",
    favor_block: str = "",
    tic: str = "",
    lately: Optional[List[str]] = None,
) -> str:
    """尽量短的对话 prompt，降低 DashScope 超时概率。"""
    retry = f"{retry_note}\n" if retry_note else ""
    so_far = history_block(history)
    hints = _memory_block(mem_hints, lately)
    # 压缩 knowledge，避免长上下文拖慢
    clue = (clue_block or "").strip()
    if len(clue) > CLUE_CHARS:
        clue = clue[:CLUE_CHARS] + "…"
    heart = f"{heart_block}\n" if heart_block else ""
    favor = f"{favor_block}\n" if favor_block else ""
    # 格式里也得有 favor：只在上面说一句，模型照着格式填就把它漏了，求助落不成任务
    favor_field = ',"favor":null' if favor_block else ""
    from saying import NOTE as says_note

    return f"""{retry}You are {speaker_b} at {location}. Stay in character. Reply in the language the player writes in ({_speech_language()} if unsure).
{so_far}{'Player (' + speaker_a + ')' if speaker_is_player else speaker_a}: "{safe_msg or '(greets you)'}"
{face_to_face(speaker_a)}
Profile: {agent_b.personality}; {agent_b.background}; mood={agent_b.mood}; style={style}
{tic_note(tic)}Your situation:
{situation or '(nothing pressing)'}
If they offer help or ask what you need, answer concretely from your situation: what you need, where it can be
found or how it is made, and what you'll give for it. Don't make up needs you don't have.
If they ask for something you don't have, you can still take it on when you know a way (make it, fetch it, buy it).
If you know no way, don't agree to it: say plainly what you're missing, and point them to who or where might help if you know.
Saying you'll keep an eye out is fine, but it is not a promise. If you will do it, say so and set "promise" (a thing to hand over) or "will_do" (anything else). Don't make it their job
to get it, and don't claim to know how if you don't.
{heart}Knowledge (do not invent beyond this):
{clue}
Memory hints: {hints}
{DIALOGUE_CRAFT}
{limits_block}
{favor}{PROMISE_NOTE}
{will_do_note()}
{says_note}
{'' if hides_something(agent_b) else asked_note(speaker_a)}Return ONLY JSON: {{{'' if hides_something(agent_b) else ASKED_FIELD}"lines":[{{"speaker":"{speaker_b}","text":"..."}}],"topic":"what your reply is about, 1-4 words, same language","mood":"how you feel now, one word","says":[],"told":[],"promise":"","price":0,"will_do":[]{favor_field}}}
1-{limits['npc_lines_max']} NPC lines, each 1-{limits['npc_text']} chars. No player echo.
Say something new: don't reuse the wording of what you said before (memories are for facts, not lines).
{'' if hides_something(agent_b) else DEEDS_RULE}
Only include facts you actually say; the listener learns from your spoken words, not from unspoken knowledge.
"told": the [names] of the known facts above whose content you really said out loud in this reply, else [].
JSON:"""


def _soft_npc_fallback(
    *,
    speaker_a: str,
    speaker_b: str,
    location: str,
    player_message: str,
    style: str = "",
    knowledge=None,
) -> Dict[str, Any]:
    """Qwen 超时/失败时的轻量台词，避免对话空白。"""
    msg = (player_message or "").strip()
    role = ""
    mood = ""
    if knowledge is not None:
        role = str(getattr(knowledge, "role", "") or "")
        mood = str(getattr(knowledge, "mood", "") or "")
    low = (style + " " + role + " " + mood).lower()
    if "antagonist" in low or "liar" in low or "thief" in low or "nervous" in low:
        npc_text = "Hm? Not now. I've got enough on my mind without your questions."
    elif "guard" in low or "captain" in low:
        npc_text = "Keep it short, I'm on duty. What do you want?"
    elif any(w in low for w in ("sad", "tired", "worried", "anxious")):
        npc_text = "Sorry… my head's somewhere else today. Ask me again in a little while?"
    else:
        npc_text = "Oh — hello. Give me a moment, I lost my train of thought."
    if len(npc_text) > 160:
        npc_text = npc_text[:160]
    lines: List[Dict[str, str]] = []
    if msg:
        lines.append({"speaker": speaker_a, "text": msg})
    lines.append({"speaker": speaker_b, "text": with_tic(npc_text, getattr(knowledge, "verbal_tic", "") or "")})
    parts = [f'{ln["speaker"]}: "{ln["text"]}"' for ln in lines]
    return {
        "summary": f"At {location}, " + " | ".join(parts),
        "lines": lines,
        "source": "soft_fallback",
    }


def _llm_dialogue(
    world,
    speaker_a: str,
    speaker_b: str,
    location: str,
    *,
    memory=None,
    player_message: str = "",
    knowledge=None,
    history: Optional[List[Dict[str, str]]] = None,
    loop=None,
    tool_actions: bool = True,
    retry_note: str = "",
) -> Optional[Dict[str, Any]]:
    import time as _time

    try:
        from llm_router import primary_available

        if not primary_available():
            raise RuntimeError("OPENAI_API_KEY not configured")
    except Exception as e:
        logger.warning("primary LLM unavailable: %s", e)
        _record_dialogue_trace(
            prompt="",
            raw="",
            ok=False,
            error=f"primary unavailable: {e}",
            meta={
                "speaker_a": speaker_a,
                "speaker_b": speaker_b,
                "location": location,
                "player_message": player_message,
                "provider": "qwen",
                "fallback_used": False,
            },
        )
        return None

    agent_b = AgentProfile.from_world(world, speaker_b) if world else AgentProfile(world, speaker_b)
    if memory:
        agent_b.set_memory(memory)

    from gbnf import DIALOGUE_FIELD_LIMITS, dialogue_limits_prompt_block

    limits = DIALOGUE_FIELD_LIMITS
    msg = player_message.strip()
    if len(msg) > limits["player_text"]:
        msg = msg[: limits["player_text"]]
    safe_msg = msg.replace('"', "'")
    clue_block = knowledge_prompt_block(knowledge) if knowledge else "No knowledge loaded."
    mem = (knowledge.memory_snippets if knowledge else []) or []
    mem_hints = _health_checked(world, _shared_history(memory, speaker_b, speaker_a) + [m[:160] for m in mem[:3] if m])
    heart_block, favor_block = _heart_blocks(world, speaker_b, speaker_a, knowledge)
    style = ""
    if knowledge:
        style = knowledge.speech_style or knowledge.personality

    limits_block = dialogue_limits_prompt_block()
    meta = {
        "phase": "reply",
        "speaker_a": speaker_a,
        "speaker_b": speaker_b,
        "location": location,
        "player_message": msg,
        "provider": "qwen",
        "fallback_used": False,
    }

    prompt = _build_dialogue_prompt(
        speaker_a=speaker_a,
        speaker_b=speaker_b,
        location=location,
        safe_msg=safe_msg,
        agent_b=agent_b,
        style=style,
        clue_block=clue_block,
        mem_hints=mem_hints,
        lately=_lately(loop, speaker_b, knowledge),
        limits_block=limits_block,
        limits=limits,
        retry_note=retry_note,
        history=history,
        speaker_is_player=_is_player_name(world, speaker_a),
        situation=situation_brief(world, speaker_b, msg) + earlier_block(speaker_b, speaker_a, world) + _asked_about(world, speaker_a, speaker_b),
        heart_block=heart_block,
        favor_block=favor_block,
        tic=knowledge.verbal_tic if knowledge else "",
    )

    t0 = _time.perf_counter()
    gbnf_info: Dict[str, Any] = {
        "used": False,
        "error": "",
        "grammar_preview": "",
        "provider": "qwen",
        "fallback_used": False,
    }
    text = ""
    last_raw = ""
    primary_failed = False
    # 工具（npc_tools）：先自己查记忆、查东西在哪，必要时把东西递过去，再说话
    tool_run = _tool_turn(
        world, speaker_b, speaker_a, prompt, phase="talk", memory=memory, loop=loop, can_act=tool_actions,
        answer_to=safe_msg, rule="" if hides_something(agent_b) else DEEDS_RULE,
    )
    done_note = ""
    if tool_run is not None and tool_run.done:
        # 递东西（give_item / give_cash）和内容包的 talk 动作（do_<名字>）
        done_note = "You just did: " + "; ".join(
            f"handed {d.get('item')} to {d.get('to')}" if d.get("action") == "give"
            else str(d.get("result") or d.get("action"))
            for d in tool_run.done
        ) + ". Mention it naturally."

    def _with_tools(res: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if tool_run is not None and res is not None:
            res["tool_calls"] = tool_run.calls
            res["tool_mode"] = tool_run.mode
            try:
                from npc_tools import aside_text

                aside = aside_text(speaker_b, tool_run.calls, partner=speaker_a)
            except Exception:  # noqa: BLE001
                aside = ""
            if aside:
                res["aside"] = aside  # 客户端在回话上方用灰色小字显示
            if tool_run.done:
                res["done"] = tool_run.done
                given = [d for d in tool_run.done if d.get("action") == "give"]
                if given:
                    res["given"] = given
            if tool_run.trace_id:
                res["tool_trace_id"] = tool_run.trace_id
        return res

    try:
        if tool_run is not None and tool_run.final:
            text, gbnf_info = tool_run.final, {**gbnf_info, "provider": f"tools:{tool_run.mode}"}
        else:
            text, gbnf_info = _invoke_dialogue_primary(prompt + (f"\n{done_note}" if done_note else ""))
        last_raw = text or ""
        if not (text or "").strip():
            primary_failed = True
            gbnf_info["error"] = "empty primary output"
            logger.warning("dialogue primary returned empty")
            _record_dialogue_trace(
                prompt=prompt,
                raw="",
                ok=False,
                error="empty primary output",
                meta={**meta, "attempt": 1},
                gbnf=gbnf_info,
                elapsed_ms=(_time.perf_counter() - t0) * 1000,
            )
    except Exception as e:
        primary_failed = True
        elapsed = (_time.perf_counter() - t0) * 1000
        logger.warning("LLM invoke failed: %s", e)
        try:
            from model_instances import destroy_singleton

            destroy_singleton()
        except Exception:
            pass
        gbnf_info = {
            "used": False,
            "error": str(e),
            "grammar_preview": "",
            "provider": "qwen",
            "fallback_used": False,
        }
        _record_dialogue_trace(
            prompt=prompt,
            raw="",
            ok=False,
            error=f"invoke: {e}",
            meta={**meta, "attempt": 1},
            gbnf=gbnf_info,
            elapsed_ms=elapsed,
        )
        text = ""
        last_raw = ""

    false_claims: List[str] = []
    said_before = [str(h.get("text") or "") for h in (history or []) if isinstance(h, dict) and h.get("speaker") == speaker_b]
    try:
        if EARLIER_LINES is not None:
            said_before += [str(t) for t in EARLIER_LINES(speaker_b, speaker_a)]
    except Exception:  # noqa: BLE001
        pass

    def _finalize_from_raw(raw_text: str, used_prompt: str, ginfo: Dict[str, Any], attempt: int) -> Optional[Dict[str, Any]]:
        elapsed = (_time.perf_counter() - t0) * 1000
        logger.info(
            "dialogue LLM attempt=%s raw len=%s provider=%s gbnf=%s head=%r",
            attempt,
            len(raw_text),
            ginfo.get("provider"),
            ginfo.get("used"),
            (raw_text or "")[:200],
        )
        attempt_meta = {
            **meta,
            "attempt": attempt,
            "provider": ginfo.get("provider", meta.get("provider")),
            "fallback_used": bool(ginfo.get("fallback_used")),
        }
        parsed = _parse_dialogue_payload(raw_text, speaker_a, speaker_b)
        if not parsed:
            _record_dialogue_trace(
                prompt=used_prompt,
                raw=raw_text,
                ok=False,
                error="unparseable output",
                meta=attempt_meta,
                gbnf=ginfo,
                elapsed_ms=elapsed,
            )
            return None

        # 玩家台词由服务端注入（不占用模型输出）；模型只返回 NPC 行
        npc_only = []
        for ln in parsed["lines"]:
            if ln.get("speaker") != speaker_b:
                continue
            t = ln.get("text") or ""
            if len(t) > limits["npc_text"]:
                t = t[: limits["npc_text"]]
            npc_only.append({"speaker": speaker_b, "text": with_tic(t, knowledge.verbal_tic if knowledge else "")})
        npc_only = npc_only[: max(1, int(limits.get("npc_lines_max") or 1))]  # 多给的不要
        if npc_only and attempt == 1:
            also = "; ".join(x for x in (
                f"you will bring them {parsed['promise']}" if parsed.get("promise") else "",
                "you will " + ", then ".join(f"{d['do']} {d['what']}".strip() for d in will_do_list(parsed.get("will_do")))
                if will_do_list(parsed.get("will_do")) else "", done_note) if x)
            retold = _from_her_record(world, tool_run, me=speaker_b, other=speaker_a, asked=safe_msg, agent=agent_b, memory=memory, history=history,
                                      tic=knowledge.verbal_tic if knowledge else "", also=also, max_chars=limits["npc_text"],
                                      kinds=_asked_in(raw_text))
            if retold:  # 问的是她自己的事：照记录说的那句顶掉原来的，连同原来那句的标注
                npc_only = [{"speaker": speaker_b, "text": with_tic(retold, knowledge.verbal_tic if knowledge else "")}]
                parsed.update(says=[], told=[])
                parsed.pop("favor", None)
        if msg:
            parsed["lines"] = [{"speaker": speaker_a, "text": msg}] + npc_only
        else:
            parsed["lines"] = npc_only

        npc_lines = npc_only
        if not npc_lines:
            _record_dialogue_trace(
                prompt=used_prompt,
                raw=raw_text,
                ok=False,
                error="no NPC lines after parse",
                meta=attempt_meta,
                parsed=parsed,
                gbnf=ginfo,
                elapsed_ms=elapsed,
            )
            return None

        says = parsed.pop("says", None)
        claims = _line_problems(
            world, speaker_b, speaker_a, [ln.get("text", "") for ln in npc_lines],
            said=said_before, knowledge=knowledge, strict=attempt == 1, says=says,
        )
        if claims:
            false_claims[:] = claims
            _record_dialogue_trace(
                prompt=used_prompt,
                raw=raw_text,
                ok=False,
                error="rejected: " + "; ".join(claims),
                meta=attempt_meta,
                parsed=parsed,
                gbnf=ginfo,
                elapsed_ms=elapsed,
            )
            return None

        if any(_is_placeholder_npc_text(ln.get("text", "")) for ln in npc_lines):
            _record_dialogue_trace(
                prompt=used_prompt,
                raw=raw_text,
                ok=False,
                error="placeholder NPC text",
                meta=attempt_meta,
                parsed=parsed,
                gbnf=ginfo,
                elapsed_ms=elapsed,
            )
            return None  # signal retry / fail

        if favor_block:
            favor = _checked_favor(world, parsed.get("favor"), speaker_b, speaker_a)
            favor = favor or _guess_favor(world, [ln.get("text", "") for ln in npc_lines], speaker_b, speaker_a)
            if favor:
                parsed["favor"] = favor
            else:
                parsed.pop("favor", None)
        import claims as claims_check

        parsed["loose"] = claims_check.loose(world, says)
        import sources

        sources.attach_free(world, speaker_b, npc_lines[-1], knowledge=knowledge, shown=clue_block[:CLUE_CHARS],
                            memories=mem_hints[:MEM_HINTS], told=parsed.get("told") or (),
                            calls=tool_run.calls if tool_run is not None else None, topic=parsed.pop("topic", ""))
        parts = [f'{ln["speaker"]}: "{ln["text"]}"' for ln in parsed["lines"]]
        parsed["summary"] = f"At {location}, " + " | ".join(parts)
        parsed["source"] = "llm"
        tid = _record_dialogue_trace(
            prompt=used_prompt,
            raw=raw_text,
            ok=True,
            error="",
            meta=attempt_meta,
            parsed={
                "lines": parsed["lines"],
                "mood": parsed.get("mood"),
                "favor": parsed.get("favor"),
                "promise": parsed.get("promise"),
                "price": parsed.get("price"),
                "will_do": parsed.get("will_do"),
                "tips": parsed.get("tips"),
                "told": parsed.get("told"),
            },
            gbnf=ginfo,
            elapsed_ms=elapsed,
        )
        parsed["trace_id"] = tid
        return parsed

    result = _finalize_from_raw(text, prompt, gbnf_info, 1) if text else None
    if result is not None:
        return _with_tools(result)

    # 首次若已超时/空响应，不再二次请求（避免再卡 30s）；直接短提示再试或软回退
    retry_prompt = _build_dialogue_prompt(
        speaker_a=speaker_a,
        speaker_b=speaker_b,
        location=location,
        safe_msg=safe_msg,
        agent_b=agent_b,
        style=style,
        clue_block=clue_block,
        mem_hints=mem_hints,
        lately=_lately(loop, speaker_b, knowledge),
        limits_block=limits_block,
        limits=limits,
        history=history,
        speaker_is_player=_is_player_name(world, speaker_a),
        situation=situation_brief(world, speaker_b, msg) + earlier_block(speaker_b, speaker_a, world) + _asked_about(world, speaker_a, speaker_b),
        retry_note=(
            f"IMPORTANT: Your previous answer was not usable: {'; '.join(false_claims)}. "
            f"Answer again. Don't claim anyone is ill, hurt or dead unless the health list below says so."
            if false_claims else
            f"IMPORTANT: Previous answer was invalid (placeholder or bad JSON). "
            f"Write a real in-character reply for {speaker_b} about the player's question. "
            f"Do not output angle brackets or template words."
            + (f" {done_note}" if done_note else "")
        ),
        heart_block=heart_block,
        favor_block=favor_block,
        tic=knowledge.verbal_tic if knowledge else "",
    )
    text2 = ""
    gbnf_info2: Dict[str, Any] = {
        "used": False,
        "error": "",
        "grammar_preview": "",
        "provider": "qwen",
        "fallback_used": False,
    }
    if not primary_failed:
        try:
            text2, gbnf_info2 = _invoke_dialogue_primary(retry_prompt)
            last_raw = text2 or last_raw
        except Exception as e:
            logger.warning("LLM retry invoke failed: %s", e)
            text2 = ""
            gbnf_info2["error"] = str(e)

    if text2:
        result = _finalize_from_raw(text2, retry_prompt, gbnf_info2, 2)
        if result is not None:
            return _with_tools(result)

    # 本地 GBNF（仅当模型已加载或显式开启，避免首次加载卡死对话）
    use_local = os.getenv("DIALOGUE_LOCAL_FALLBACK", "0").strip() in ("1", "true", "yes")
    try:
        from model_instances import is_local_gbnf_ready
        import model_instances as mi

        already_loaded = getattr(mi, "_llama_instance", None) is not None
        use_local = use_local or already_loaded
        if use_local and is_local_gbnf_ready():
            draft = last_raw or (
                f"Player said: {msg}. NPC {speaker_b} ({style or agent_b.personality}) "
                f"at {location} should reply in character. Knowledge:\n{clue_block}"
            )
            text3, gbnf_info3 = _repair_dialogue_local_gbnf(
                draft,
                speaker_a=speaker_a,
                speaker_b=speaker_b,
                player_message=msg,
            )
            result = _finalize_from_raw(text3, retry_prompt, gbnf_info3, 3)
            if result is not None:
                return _with_tools(result)
    except Exception as e:
        logger.warning("dialogue GBNF fallback failed: %s", e)

    # 软回退：保证有一句 NPC 台词，避免 inspect 显示 null / 对话空白
    soft = _soft_npc_fallback(
        speaker_a=speaker_a,
        speaker_b=speaker_b,
        location=location,
        player_message=msg,
        style=style or getattr(agent_b, "personality", ""),
        knowledge=knowledge,
    )
    soft["trace_id"] = _record_dialogue_trace(
        prompt=prompt,
        raw=json.dumps(soft, ensure_ascii=False),
        ok=True,
        error="soft_fallback_after_primary_failure",
        meta={**meta, "attempt": 4, "provider": "soft_fallback", "fallback_used": True},
        parsed={"lines": soft["lines"]},
        gbnf={"used": False, "provider": "soft_fallback", "fallback_used": True},
        elapsed_ms=(_time.perf_counter() - t0) * 1000,
    )
    return _with_tools(soft)


def _llm_unavailable_result(
    speaker_a: str,
    speaker_b: str,
    location: str,
    player_message: str,
    *,
    error: str,
) -> Dict[str, Any]:
    """无 LLM 时不生成任何 NPC 台词。"""
    msg = (player_message or "").strip()
    lines: List[Dict[str, str]] = []
    if msg:
        lines.append({"speaker": speaker_a, "text": msg})
    return {
        "summary": f"Dialogue unavailable at {location}: {error}",
        "lines": lines,
        "source": "error",
        "error": error,
    }


def generate_talk_dialogue(
    world,
    speaker_a: str,
    speaker_b: str,
    location: str,
    *,
    memory=None,
    force_mock: bool = False,
    player_message: str = "",
    history: Optional[List[Dict[str, str]]] = None,
    listener_speaks: bool = True,
    apply_trust: bool = True,
    loop=None,
    tool_actions: bool = True,
    talk: str = "",
) -> Dict[str, Any]:
    """
    返回:
      summary, lines, source
      player_message, utterance_source (provided|llm|empty)
    NPC 台词仅来自 LLM；force_mock / 模型不可用时 source=error 且无 NPC 行。
    无 player_message 时先 LLM 生成发起方发言，再 LLM 生成对方回复。
    apply_trust=False：只生成不写图（后台预生成用），档案留到 apply_talk_dialogue 再记。
    loop / tool_actions：开了工具的 NPC 回话时能查自己的日志、动手递东西（预生成时 tool_actions=False，只查不做）。
    """
    msg = (player_message or "").strip()
    utterance_source = "provided" if msg else "empty"
    utterance_meta: Dict[str, Any] = {}

    import decision_mode
    import talk_tags

    # NPC 之间怎么说话（decision_mode.talk_style）；没给就照 force_mock 是规则还是大模型
    talk = talk or decision_mode.talk_style(decision_mode.RULES if force_mock else decision_mode.LLM)
    if msg and not force_mock and _serves(world, speaker_b, speaker_a):
        talk = decision_mode.FREE  # 主人吩咐的什么都可能，标签装不下：总是大模型自由答，答应的照样落成约定

    def by_tags(use_llm: bool) -> Optional[Dict[str, Any]]:
        if world is None:
            return None
        try:
            out = talk_tags.dialogue(world, speaker_a, speaker_b, location, loop=loop, listener_speaks=listener_speaks,
                                     player_message=msg, use_llm=use_llm, raw=talk == decision_mode.TAGS,
                                     history=history, guided=talk == decision_mode.GUIDED, memory=memory)
        except Exception:  # noqa: BLE001
            logger.warning("tagged talk failed", exc_info=True)
            return None
        out["trust_base"] = 0
        return out if not apply_trust else _settle_trust(world, speaker_a, speaker_b, out, 0)

    if force_mock:
        tagged = None if talk == decision_mode.FREE else by_tags(False)
        if tagged is not None:
            return tagged
        result = _llm_unavailable_result(
            speaker_a,
            speaker_b,
            location,
            msg,
            error="force_mock: dialogue requires LLM",
        )
        result["player_message"] = msg
        result["utterance_source"] = utterance_source
        return result

    try:
        import sys
        from pathlib import Path

        web_path = str(Path(__file__).resolve().parent.parent / "web")
        if web_path not in sys.path:
            sys.path.insert(0, web_path)
        from llm_service import get_llm_status

        available = bool(get_llm_status().get("available"))
    except Exception:
        available = True

    # 标签定内容的：大模型照着说（talk_agent.py）或者只换说法，跟玩家聊还负责听懂他打的字（player_talk.py）。没有模型就用标签答
    if not available or talk in decision_mode.BY_TAGS or (not msg and listener_speaks and talk != decision_mode.FREE):
        tagged = by_tags(available and talk in decision_mode.BY_TAGS)
        if tagged is not None:
            return tagged
    if not available:
        result = _llm_unavailable_result(
            speaker_a,
            speaker_b,
            location,
            msg,
            error="LLM model file not available",
        )
        result["player_message"] = msg
        result["utterance_source"] = utterance_source
        return result

    # Call 1: 发起方发言（UI 未传入时）
    if not msg:
        try:
            msg, utterance_meta = _llm_speaker_utterance(
                world,
                speaker_a,
                speaker_b,
                location,
                memory=memory,
            )
            msg = (msg or "").strip()
            utterance_source = "llm" if msg else "empty"
        except Exception as e:
            logger.warning("speaker utterance generation failed: %s", e)
            msg = ""
            utterance_source = "empty"

    if not listener_speaks:
        # 对方是玩家：只说发起方这一句，回话由玩家自己在对话框里打
        early = {
            "summary": f"{speaker_a} spoke to {speaker_b}",
            "lines": [utterance_meta.get("line") or {"speaker": speaker_a, "text": msg}] if msg else [],
            "source": "llm" if msg else "error",
            "player_message": "",
            "utterance_source": utterance_source,
            "awaiting_reply": bool(msg),
        }
        # 这句里开口求助 / 换了心情：照样落成人情、写回情绪
        if msg:
            for key in ("favor", "mood"):
                if utterance_meta.get(key):
                    early[f"speaker_{key}"] = utterance_meta[key]
        return early

    knowledge = load_npc_knowledge(
        world, speaker_b, memory=memory, player_message=msg, listener=speaker_a
    )

    # Call 2: 被谈话方回复
    result = _llm_dialogue(
        world,
        speaker_a,
        speaker_b,
        location,
        memory=memory,
        player_message=msg,
        knowledge=knowledge,
        history=history,
        loop=loop,
        tool_actions=tool_actions,
    )
    cant = _cant_keep(world, result, speaker_a, speaker_b)
    if cant:  # 答应了自己做不到的：告诉她缺什么，重说一遍（已经递出去的东西照旧算数）
        again = _llm_dialogue(
            world,
            speaker_a,
            speaker_b,
            location,
            memory=memory,
            player_message=msg,
            knowledge=knowledge,
            history=history,
            loop=loop,
            tool_actions=False,
            retry_note=f"IMPORTANT: You were about to agree to something you can't do: {'; '.join(cant)}. "
                       "Answer again without agreeing to that: say plainly what is missing"
                       + (f". You already {_handed_text(result)}" if result.get("given") else "") + ".",
        )
        if again is not None:
            for k in ("done", "given", "tool_calls", "tool_mode", "aside", "tool_trace_id"):
                if result.get(k):
                    again[k] = result[k]
            result = again
    if result is None:
        result = _llm_unavailable_result(
            speaker_a,
            speaker_b,
            location,
            msg,
            error="LLM dialogue failed or returned unparseable output",
        )
        try:
            import sys
            from pathlib import Path

            web_path = str(Path(__file__).resolve().parent.parent / "web")
            if web_path not in sys.path:
                sys.path.insert(0, web_path)
            from llm_trace import latest_llm_trace

            latest = latest_llm_trace(kind="dialogue")
            if latest:
                result["trace_id"] = latest.get("id")
                result["inspect_url"] = f"/inspect?id={latest.get('id')}"
        except Exception:
            pass

    result["player_message"] = msg
    result["utterance_source"] = utterance_source
    opening = utterance_meta.get("line")
    import sources

    if opening and result.get("lines") and result["lines"][0].get("speaker") == speaker_a:
        result["lines"][0].update({k: opening[k] for k in sources.LINE_KEYS if k in opening})
    if utterance_meta.get("trace_id"):
        result["utterance_trace_id"] = utterance_meta["trace_id"]
    if result.get("source") != "llm":
        result.pop("favor", None)
        result.pop("mood", None)
        result.pop("promise", None)
        result.pop("price", None)
        result.pop("will_do", None)
        result.pop("tips", None)
        result.pop("told", None)
    for key in ("favor", "mood", "loose"):
        if utterance_meta.get(key):
            result[f"speaker_{key}"] = utterance_meta[key]
    if not apply_trust:
        result["trust_base"] = 0  # 还没记：apply_talk_dialogue 记（_settle_trust）
        return result
    return _settle_trust(world, speaker_a, speaker_b, result, 0)


def _asked_about(world, asker: str, other: str) -> str:
    """asker 是专门来跟 other 打听某类东西的（asking.py 的话题）：给回话的人的说明；不是就空着。"""
    try:
        import asking
        import leads

        about = asking.topic_of(world, asker) or {}
        if about.get("to") == other and about.get("ask"):
            return "\n" + asking.asked_note(world, other, asker, about)
        if about.get("to") != other or not about.get("about"):
            return ""
        return "\n" + leads.answer_note(world, other, asker, str(about["about"]),
                                         str(about.get("topic") or ""))
    except Exception:  # noqa: BLE001
        return ""


def _keep_tips(world, memory, dialogue: Dict[str, Any], speaker: str, listener: str, location: str) -> None:
    """回话里指点的人和地方（"tips"）：核对过是真的，记成 listener 的印象（leads.py）。"""
    try:
        import leads
        from combat import now as _now

        tips = list(dialogue.get("tips") or [])
        tips += [x for x in leads.spoken_tips(world, speaker, listener, dialogue.get("lines") or []) if x not in tips]
        noted = list(dict.fromkeys(leads.pass_on(world, speaker, listener, tips, t=_now(world))))
    except Exception:  # noqa: BLE001
        logger.debug("tips not kept", exc_info=True)
        return
    if noted:
        dialogue["tips_kept"] = noted
        if memory is not None:
            memory.add(listener, f"{speaker} told you: {'; '.join(noted)}", type="fact", location=location, actor=speaker)


def _talk_text(lines: List[Dict[str, str]], limit: int = 160) -> str:
    said = [f"{ln.get('speaker')}: {ln.get('text')}" for ln in lines or [] if ln.get("text")]
    text = " / ".join(said[:2])
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def _settle_trust(world, speaker_a: str, speaker_b: str, result: Dict[str, Any], base: int = 0) -> Dict[str, Any]:
    """按这段话记关系档案：双方各记一笔 talk（怎么看对方由档案总结时大模型定，这里不打分）。"""
    lines = result.get("lines") or []
    if world is not None and lines:
        try:
            import dossier

            text = _talk_text(lines)
            dossier.record(world, speaker_b, speaker_a, "talk", "with", text=text)
            dossier.record(world, speaker_a, speaker_b, "talk", "with", text=text)
        except Exception as e:  # noqa: BLE001
            logger.debug("dossier talk record failed: %s", e)
    return result


def unavailable_dialogue(speaker_a: str, speaker_b: str, location: str, error: str) -> Dict[str, Any]:
    """没有台词的对话结果（例如预生成超时）。"""
    result = _llm_unavailable_result(speaker_a, speaker_b, location, "", error=error)
    result.update(player_message="", utterance_source="empty")
    return result


def write_dialogue_memories(
    memory,
    lines: List[Dict[str, str]],
    location: str,
    *,
    speaker_a: str,
    speaker_b: str,
    player_message: str = "",
) -> None:
    """为双方写入 dialogue 记忆（听者必须能看到对方说的话）。"""
    if memory is None:
        return
    msg = (player_message or "").strip()
    for line in lines:
        speaker = line.get("speaker", "")
        text = line.get("text", "")
        if not speaker or not text:
            continue
        other = speaker_b if speaker == speaker_a else speaker_a
        if speaker == speaker_a:
            said = f"You told {other} at {location}: {text}"
            heard = f"{speaker_a} said to you at {location}: {text}"
        else:
            said = f"You told {speaker_a} at {location}: {text}"
            heard = f"{speaker} told you at {location}: {text}"
        # 说话者
        memory.add(
            speaker,
            said,
            type="dialogue",
            location=location,
            actor=speaker,
            target=other,
            with_player=speaker_a,
            player_message=msg[:200] if msg else "",
        )
        # 听者（关键：玩家侧必须留下线索文本，否则只会看到 talk->ok）
        if other and other != speaker:
            memory.add(
                other,
                heard,
                type="dialogue",
                location=location,
                actor=speaker,
                target=other,
                with_player=speaker_a,
                player_message=msg[:200] if msg else "",
            )


def _keep_promise(world, memory, dialogue: Dict[str, Any], speaker_a: str, speaker_b: str, location: str) -> None:
    """回话的人答应给对方弄东西（promise；对方付钱就是 price）：记成一笔约定（deals.py）。怎么弄到她自己规划。"""
    _make_deal(world, memory, dialogue, speaker_a, speaker_b, location,
               reply_terms(world, dialogue, speaker_a, speaker_b, deeds=False))


def _keep_will_do(world, memory, dialogue: Dict[str, Any], speaker_a: str, speaker_b: str, location: str) -> None:
    """回话的人答应替对方做几件事（will_do：去哪、读什么……）：记成一笔约定，每件对到一个决策目标。
    对不上的（没有这个动作、地方、东西）不记，只打日志。"""
    _make_deal(world, memory, dialogue, speaker_a, speaker_b, location,
               reply_terms(world, dialogue, speaker_a, speaker_b, things=False))


def reply_terms(world, dialogue: Dict[str, Any], speaker_a: str, speaker_b: str, *, things: bool = True,
                deeds: bool = True) -> List[Dict[str, Any]]:
    """回话 JSON 里回话那方自己填的（promise / will_do / price）→ 约定的条款：
    有价钱就是对方先付（第 1 步），她再给 / 再做（第 2 步）；答应做的几件按说的先后各是一步；
    这句话里已经递过去的那样记成办完了。"""
    import deals

    price = promise_price(dialogue.get("price"))
    step = 2 if price else 1
    terms = [deals.term("pay", speaker_a, speaker_b, cash=price, step=1)] if price else []
    seq = will_do_list(dialogue.get("will_do")) if deeds else []
    # will_do 里点到的东西（{"do":"give"}）按它在差事里的位置办；promise 里另外的才排在最前
    in_seq = [_thing_key(d["what"]) for d in seq if d["do"] in GIVE_VERBS]
    for what in promised_things(dialogue.get("promise")) if things else []:
        if not any(_same_thing(what, x, world) for x in in_seq):
            terms.append(deals.term("give", speaker_b, speaker_a, what=what, step=step))
    # 答应做的几件按说的先后一件接一件（第 2 件等第 1 件办成才进待办）
    for i, deed in enumerate(seq):
        terms.append(deed_term(speaker_b, speaker_a, deed, step=step + i, things=things))
    terms = merge_terms(world, [t for t in terms if t])
    return terms if len(terms) > (1 if price else 0) else []


def _thing_key(what: Any) -> str:
    got = promised_things(what)
    return got[0] if got else ""


def _same_thing(a: Any, b: Any, world: Any = None) -> bool:
    """同一样东西的两种说法："water" / "bottle_of_water"（一个是另一个的末尾那个词）；
    给了 world 就看它们在世界里是不是同一样（refer.py）。"""
    import refer

    a, b = _thing_key(a), _thing_key(b)
    return bool(a and b) and (a == b or a.endswith("_" + b) or b.endswith("_" + a) or refer.same(world, a, b))


def merge_terms(world: Any, terms: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """一次谈话里，同一个人答应给同一个人的同一样东西只算一条（真要几件的写在 count 里），留先说的那一步。
    约了不同时候的是两回。做的事只有挨着说了两遍才算重复：去一处、再回到那一处是两步。"""
    out: List[Dict[str, Any]] = []
    for t in terms:
        near = next((x for x in reversed(out) if x["by"] == t["by"] and x["kind"] in ("give", "do")), None)
        hit = None
        for x in out:
            if t["kind"] not in ("give", "do") or any(x.get(k) != t.get(k) for k in ("kind", "by", "for")):
                continue
            if t["kind"] == "do":
                if x is near and x.get("do") == t.get("do"):
                    hit = x
            elif not (x.get("at") and t.get("at") and x["at"] != t["at"]) and _same_thing(
                    x.get("item") or x.get("what"), t.get("item") or t.get("what"), world):
                hit = x
        if hit is None:
            out.append(t)
            continue
        hit["step"] = min(int(hit.get("step") or 1), int(t.get("step") or 1))
        if t["kind"] == "give":
            hit["count"] = max(int(hit.get("count") or 1), int(t.get("count") or 1))
        for k, v in t.items():
            if v and not hit.get(k):
                hit[k] = v
    return out


def deed_term(by: str, for_whom: str, deed: Dict[str, str], *, step: int, things: bool = True) -> Optional[Dict[str, Any]]:
    """will_do 里的一件 → 条款：给对方弄来一样东西（give / bring ……）是 give，其余是 do。"""
    import deals

    if deed.get("do") in GIVE_VERBS:
        what = _thing_key(deed.get("what"))
        if not (what and things):
            return None
        t = deals.term("give", by, for_whom, what=what, step=step)
        if deed.get("at"):
            t["at"] = deed["at"]  # 约好几日几点交：到点前先备好
        return t
    return deals.term("do", by, for_whom, do=deed, step=step)


def _handed_item(world, dialogue: Dict[str, Any], to: str, kind: str) -> str:
    """这次回话里（工具 give_item）交给 to 的、是这类东西的那件；没有就是 ""。"""
    items = [str(g.get("item") or "") for g in dialogue.get("given") or [] if g.get("to") == to]
    items = [i for i in items if i and not i.startswith("$")]
    if not items:
        return ""
    from goal_planner import resolve_item_kind
    from job_board import IS_KIND

    for item in items:
        rows = world.run_query(
            f"MATCH (i:Item) WHERE i.name IN $names AND {IS_KIND} RETURN count(i) AS n",
            names=[item], k=resolve_item_kind(world, kind),
        ) or []
        if rows and int(rows[0].get("n") or 0) > 0:
            return item
    return ""


def _handed_text(dialogue: Dict[str, Any]) -> str:
    return ", ".join(f"handed {g.get('item')} to {g.get('to')}" for g in dialogue.get("given") or [])


def _mark_handed(world, dialogue: Dict[str, Any], terms: List[Dict[str, Any]], speaker_a: str, speaker_b: str) -> None:
    """这句话里已经递过去的那几样：记成办完了。"""
    for t in terms:
        if t["kind"] == "give" and t["by"] == speaker_b:
            item = _handed_item(world, dialogue, speaker_a, t["what"])
            if item:
                t.update(state="done", given=item)


def _cant_keep(world, dialogue: Optional[Dict[str, Any]], speaker_a: str, speaker_b: str) -> List[str]:
    """回话那方自己填的答应里，她做不到的（ability.cannot）：为什么做不到。"""
    if world is None or not dialogue or not (dialogue.get("promise") or dialogue.get("will_do")):
        return []
    import ability

    try:
        terms = reply_terms(world, dialogue, speaker_a, speaker_b)
        _mark_handed(world, dialogue, terms, speaker_a, speaker_b)
    except Exception:  # noqa: BLE001
        return []
    return list(ability.cannot(world, (speaker_a, speaker_b), terms, skip=(speaker_a,)).values())


def _make_deal(world, memory, dialogue: Dict[str, Any], speaker_a: str, speaker_b: str, location: str,
               terms: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """把一笔约定的条款记下来（deals.make）：玩家答应去做的事不记（没人替他过待办，了结不了）；
    这句话里已经交过去的东西那条记成办完了。结果写回 dialogue：promised / will_do_kept / deals / aside。"""
    import deals
    from combat import now

    terms = merge_terms(world, [t for t in terms if not (t["kind"] == "do" and _is_player_name(world, t["by"]))])
    _mark_handed(world, dialogue, terms, speaker_a, speaker_b)
    if not any(t["kind"] != "pay" for t in terms):
        return None
    import ability

    # 做不到的不立约：只是一方白答应的，去掉那几条；有来有往的，少一条就不是原来那笔了，整笔不成
    cant = ability.cannot(world, (speaker_a, speaker_b), terms,
                          skip=[p for p in (speaker_a, speaker_b) if _is_player_name(world, p)])
    if cant:
        _tell_no_deal(memory, dialogue, speaker_a, speaker_b, location, "; ".join(cant.values()))
        terms = [t for n, t in enumerate(terms) if n not in cant] if len({t["by"] for t in terms}) == 1 else []
        if not terms:
            return None
    one_sided = all(t["by"] == speaker_b and t["kind"] in ("give", "do") for t in terms)
    try:
        deal, note = deals.make(world, (speaker_a, speaker_b), terms, now=now(world), location=location,
                                memory=None if one_sided else memory)
    except Exception as e:  # noqa: BLE001
        logger.warning("deal between %s and %s failed: %s", speaker_a, speaker_b, e)
        return None
    if deal is None:
        if "can't pay" in note:
            dialogue["aside"] = "; ".join(x for x in (str(dialogue.get("aside") or "").strip(), f"No deal: {note}") if x)
        return None
    mine = [t for t in deal["terms"] if t["by"] == speaker_b and t.get("todo")]
    things = [t.get("what") or deals.describe(t) for t in mine if t["kind"] in ("goal", "give") and not t.get("task")]
    done = [t.get("said") or "" for t in mine if t.get("task") or t["kind"] == "do"]
    if things:
        dialogue["promised"] = ", ".join(x for x in (dialogue.get("promised"), ", ".join(things)) if x)
    if done:
        dialogue["will_do_kept"] = list(dialogue.get("will_do_kept") or []) + done
    dialogue.setdefault("deals", []).append(deal["id"])
    if not one_sided or any(t["kind"] == "pay" for t in deal["terms"]):
        dialogue["aside"] = "; ".join(x for x in (str(dialogue.get("aside") or "").strip(), note) if x)
    if one_sided and memory is not None:  # 只是她答应对方：照原来的说法记进双方记忆
        for t in mine:
            if not t.get("task") and t["kind"] != "do":
                what = t.get("what") or deals.describe(t)
                mine_line = f"I promised {speaker_a} at {location} to get them {what}."
                their_line = f"{speaker_b} promised at {location} to get me {what}."
            else:
                mine_line = f"I told {speaker_a} at {location} I would {t.get('said')}."
                their_line = f"{speaker_b} told me at {location} they would {t.get('said')}."
            memory.add(speaker_b, mine_line, type="promise", location=location, actor=speaker_a)
            memory.add(speaker_a, their_line, type="promise", location=location, actor=speaker_b)
    return deal


def _tell_no_deal(memory, dialogue: Dict[str, Any], speaker_a: str, speaker_b: str, location: str, why: str) -> None:
    """嘴上说了、其实做不到：两边都知道这事没谈成（灰字、记忆、聊完想的时候也带上），谁都不会干等。"""
    dialogue["aside"] = "; ".join(x for x in (str(dialogue.get("aside") or "").strip(), f"No deal: {why}") if x)
    dialogue["no_deal"] = "; ".join(x for x in (dialogue.get("no_deal"), why) if x)
    if memory is not None:
        for me, other in ((speaker_a, speaker_b), (speaker_b, speaker_a)):
            memory.add(me, f"Nothing came of what {other} and I talked about at {location}: {why}.",
                       type="fact", location=location, actor=other)


def _same_deed(x: Dict[str, Any], y: Dict[str, Any]) -> bool:
    dx, dy = x.get("do") or {}, y.get("do") or {}
    do = str(dx.get("do") or "")
    if do != str(dy.get("do") or ""):
        return False
    return do == "tell" or _same_thing(dx.get("what"), dy.get("what"))  # 回去说：一笔里只有一回


def _same_term(x: Dict[str, Any], y: Dict[str, Any], world: Any = None) -> bool:
    if x["kind"] != y["kind"]:
        return False
    if x["kind"] == "do":
        return _same_deed(x, y)
    return _same_thing(x.get("what"), y.get("what"), world)


def _fetches(t: Dict[str, Any], what: Any) -> bool:
    """旁人转述成「去水龙头（about: get water）」的一步，说的其实就是给她弄来 what。"""
    d = t.get("do") or {}
    word = _thing_key(what).rsplit("_", 1)[-1]
    text = f"{d.get('what') or ''} {d.get('about') or ''}".lower()
    return t["kind"] == "do" and len(word) >= 3 and re.search(rf"(?<![a-z]){re.escape(word)}", text) is not None


def with_reply(world, found: List[Dict[str, Any]], own: List[Dict[str, Any]], speaker_a: str,
               speaker_b: str) -> List[Dict[str, Any]]:
    """大模型列出的整笔条款，用回话那方自己填的（will_do / promise / price）补齐，两份合起来：
    - 旁人把她答应的事记到了托她的人头上：改回她；
    - 她答应的、旁人那份里没有的：排在她回话里前一件之后（后面的往后挪一步）；
      旁人转述成「去某处弄 X」而她答应给 X 的，就换成给 X；
    - 漏了价钱的补上。对不上世界的那几件不往里加（deals.make 本来也会丢）。"""
    import agreements
    import deals

    def ok(t):
        try:
            return deals._translate(world, dict(t)) is not None  # noqa: SLF001
        except Exception:  # noqa: BLE001
            return False

    mine = [t for t in own if t["by"] == speaker_b and t["kind"] in ("give", "do")]
    own = agreements.share_times(own)
    out = [dict(t) for t in agreements.share_times(found)]
    for t in out:  # 记错了人
        if t["by"] == speaker_a and t["kind"] == "do" and any(_same_deed(t, m) for m in mine):
            t["by"], t["for"] = speaker_b, speaker_a

    def hers():
        return [t for t in out if t["by"] == speaker_b and t["kind"] in ("give", "do")]

    def shift(from_step: int) -> None:
        for t in hers():
            if int(t.get("step") or 1) >= from_step:
                t["step"] = int(t.get("step") or 1) + 1

    anchor = None  # 她回话里前一件在合起来那份里的步数
    for m in mine:
        hit = next((t for t in hers() if _same_term(t, m, world)), None)
        if hit is None and m["kind"] == "give":
            stand_in = next((t for t in hers() if _fetches(t, m.get("what")) and not any(
                _same_term(t, x, world) for x in mine)), None)
            if stand_in is not None:
                step = int(stand_in.get("step") or 1)
                at = m.get("at") or (stand_in.get("do") or {}).get("at")
                stand_in.clear()
                stand_in.update(dict(m, step=step), **({"at": at} if at else {}))
                hit = stand_in
        if hit is None and ok(m):
            steps = [int(t.get("step") or 1) for t in hers()]
            first = min(steps) if steps else 1 + max([int(t.get("step") or 1) for t in out if t["by"] == speaker_a] or [0])
            at = anchor + 1 if anchor is not None else first
            shift(at)
            hit = dict(m, step=at)
            out.append(hit)
        if hit is not None:
            anchor = int(hit.get("step") or 1)
            if m["kind"] == "give" and m.get("at") and not hit.get("at"):
                hit["at"] = m["at"]
    price = next((t for t in own if t["kind"] == "pay"), None)
    if price:  # 她说了价钱：是对方付她。旁人记成她付对方的同一笔，记反了
        out = [t for t in out if not (t["kind"] == "pay" and t["by"] == speaker_b
                                      and int(t.get("cash") or 0) == int(price.get("cash") or 0))]
        if not any(t["kind"] == "pay" and t["by"] == speaker_a for t in out):
            out.insert(0, dict(price, step=1))
    # 「去水龙头弄水」跟「给他水」是一件事：弄水的路规划器自己找，去那儿这一步不另算
    out = agreements.share_times(out)
    gives = [t for t in out if t["by"] == speaker_b and t["kind"] == "give"]
    out = [t for t in out if not (t["by"] == speaker_b and t["kind"] == "do" and (t.get("do") or {}).get("do") == "go"
                                  and any(_fetches(t, g.get("what")) for g in gives))]
    return sorted(out, key=lambda t: int(t.get("step") or 1))


def _asked_thing(world, dialogue: Dict[str, Any], speaker_a: str, speaker_b: str) -> str:
    """speaker_a 这次来跟 speaker_b 要的那样东西：专门来托他弄的（asking.py 的话题），或者开口时求的；没有是 ""。"""
    import asking

    about = asking.topic_of(world, speaker_a) if world is not None else None
    if about and about.get("to") == speaker_b and about.get("ask") and asking.is_thing(about["ask"]):
        return asking.thing_of(about["ask"])
    favor = dialogue.get("speaker_favor")
    return str(favor.get("item") or "") if isinstance(favor, dict) else ""


def _keep_agreements(world, memory, dialogue: Dict[str, Any], speaker_a: str, speaker_b: str, location: str) -> None:
    """这次对话里谈成的约定，一律记成约定（deals.py）：谁答应谁、给东西还是做事、借出 / 准拿、要不要钱、
    谁先谁后都写在条款里。像是谈成了什么（或回话填了 promise / will_do），再问一次大模型把整笔条款列出来
    （agreements.extract，双方的都算）；问不到就用回话那方自己填的。"""
    import agreements

    history = dialogue.pop("_history", None)
    talk = {**dialogue, "_history": history or []}
    found: List[List[Dict[str, Any]]] = []

    def settled(terms: List[Dict[str, Any]]) -> List[Dict[str, Any]]:  # 时间、见面的地方照说过的话改正；还价的先不记
        terms = agreements.right_places(world, terms, talk, (speaker_a, speaker_b))
        return agreements.without_counter_offers(world, agreements.right_times(world, terms, talk), talk)

    own = reply_terms(world, dialogue, speaker_a, speaker_b)
    serving = _serves(world, speaker_b, speaker_a)
    # 侍从对主人：自己列了要办的事就照那份，不从台词里再抠——"这就去采茶、烧水"会被当成另外几件事；
    # 清单里有办不到的（要苹果写成了苹果树）才再去话里找
    if own and serving and not _cant_keep(world, dialogue, speaker_a, speaker_b):
        _make_deal(world, memory, dialogue, speaker_a, speaker_b, location,
                   settled(_keep_keys_needed_later(world, own, speaker_b)))
        return
    if (dialogue.get("source") == "llm" and os.getenv("AGREEMENT_EXTRACT", "1").strip().lower() not in ("0", "false", "no")
            and agreements.need_extract(talk, speaker_a, speaker_b,
                                        asked=_asked_thing(world, dialogue, speaker_a, speaker_b))):
        found = agreements.extract(talk, speaker_a, speaker_b, location)
    if not found:
        found = [own] if own else []
    elif own:
        found = [with_reply(world, found[0], own, speaker_a, speaker_b)] + found[1:]
    for terms in found:
        if serving:
            terms = _keep_keys_needed_later(world, terms, speaker_b)
        _make_deal(world, memory, dialogue, speaker_a, speaker_b, location, settled(terms))


def _posted_for(world, giver: str, item: str) -> Optional[Dict[str, Any]]:
    """giver 在委托板上挂着、还没人接的那张，要的就是 item。"""
    try:
        from job_board import offer_for
        from todos import _kind

        return offer_for(world, giver, item.lower()) or offer_for(world, giver, _kind(world, item))
    except Exception as e:  # noqa: BLE001
        logger.debug("posted request lookup failed: %s", e)
        return None


def _tell_commission(dialogue: Dict[str, Any], giver: str, item: str, pay: int = 0) -> None:
    """聊天框里的灰字：他求你的这件事在他的 Commissions 里。"""
    thing = str(item).replace("_", " ")
    note = f"Commission: {giver} needs {thing}" + (f" - pays {pay} cash" if pay else "")
    dialogue["aside"] = "; ".join(x for x in (str(dialogue.get("aside") or "").strip(), note) if x)


def _apply_heart_outcomes(
    world,
    memory,
    dialogue: Dict[str, Any],
    speaker_a: str,
    speaker_b: str,
    location: str,
) -> None:
    """对话后的情绪变化写回人物；真心求助落成 favor 任务并记入双方记忆。"""
    if world is None:
        return
    for who, key in ((speaker_b, "mood"), (speaker_a, "speaker_mood")):
        if dialogue.get(key):
            apply_mood(world, who, dialogue[key])
    _keep_agreements(world, memory, dialogue, speaker_a, speaker_b, location)
    for giver, helper, key in (
        (speaker_b, speaker_a, "favor"),
        (speaker_a, speaker_b, "speaker_favor"),
    ):
        favor = dialogue.get(key)
        if not favor:
            continue
        posted = _posted_for(world, giver, str(favor.get("item") or ""))
        if posted:  # 他已经挂在委托板上了：就是那一件，别再另记一个没有酬劳的
            _tell_commission(dialogue, giver, posted["kind"], int(posted.get("pay") or 0))
            continue
        try:
            quest = register_favor(world, giver, helper, favor, location=location)
        except Exception as e:
            logger.debug("register favor failed: %s", e)
            quest = None
        if not quest:
            continue
        dialogue.setdefault("quests_created", []).append(quest)
        if _is_player(world, helper):
            _tell_commission(dialogue, giver, favor["item"])
        if memory is None:
            continue
        why = favor.get("why") or ""
        reward = favor.get("reward") or ""
        memory.add(
            giver,
            f"You asked {helper} at {location} for {favor['item']}: {why}",
            type="favor",
            location=location,
            actor=giver,
            target=helper,
        )
        memory.add(
            helper,
            f"{giver} asked you at {location} for {favor['item']}: {why}"
            + (f" They offered: {reward}" if reward else ""),
            type="favor",
            location=location,
            actor=giver,
            target=helper,
        )


def handle_talk_dialogue(
    world,
    speaker_a: str,
    speaker_b: str,
    location: str,
    *,
    memory=None,
    force_mock: bool = False,
    player_message: str = "",
    history: Optional[List[Dict[str, str]]] = None,
    listener_speaks: bool = True,
    loop=None,
    talk: str = "",
) -> Dict[str, Any]:
    """生成对话、更新信任、写入记忆，并转移可分享事实。"""
    dialogue = generate_talk_dialogue(
        world,
        speaker_a,
        speaker_b,
        location,
        memory=memory,
        force_mock=force_mock,
        player_message=player_message,
        history=history,
        listener_speaks=listener_speaks,
        apply_trust=False,
        loop=loop,
        talk=talk,
    )
    if history:
        dialogue["_history"] = list(history)[-6:]  # 约定可能是前几句谈下来的（_keep_agreements 用完就拿掉）
    dialogue = apply_talk_dialogue(
        world, dialogue, speaker_a, speaker_b, location, memory=memory, player_message=player_message
    )
    _show_deals(world, dialogue)
    return dialogue


def _show_deals(world, dialogue: Dict[str, Any]) -> None:
    """这次谈成的约定挂在最后一句台词上（deals: 每笔一段字）：聊天框在气泡下面用小字写出来，聊天记录里也留着。"""
    lines = dialogue.get("lines") or []
    if not lines or not dialogue.get("deals"):
        return
    import deals

    try:
        made = [deals.load(world, i) for i in dialogue["deals"]]
        texts = ["\n".join(["New commission", *deals.shown(d)]) for d in made if d]
    except Exception:  # noqa: BLE001
        logger.debug("deals not shown", exc_info=True)
        return
    if texts:
        lines[-1]["deals"] = texts


def apply_talk_dialogue(
    world,
    dialogue: Dict[str, Any],
    speaker_a: str,
    speaker_b: str,
    location: str,
    *,
    memory=None,
    player_message: str = "",
) -> Dict[str, Any]:
    """对话真的发生了：记关系档案、写记忆、转移事实（generate_talk_dialogue 只生成不写）。"""
    if "trust_base" in dialogue:
        _settle_trust(world, speaker_a, speaker_b, dialogue, int(dialogue.pop("trust_base") or 0))
    tagged = dialogue.get("source") == "tags"
    if tagged:  # 只看标签，不从台词里认信息
        import talk_tags

        dialogue.pop("_history", None)
        talk_tags.apply(world, dialogue, memory=memory)
    lines = dialogue.get("lines") or []
    loose = [*(dialogue.pop("speaker_loose", None) or []), *(dialogue.pop("loose", None) or [])]
    if loose:
        try:
            import claims

            claims.doubt(world, [speaker_a, speaker_b], loose)
        except Exception:  # noqa: BLE001
            logger.debug("doubts not kept", exc_info=True)
    resolved_msg = (dialogue.get("player_message") or player_message or "").strip()
    if not resolved_msg:
        for ln in lines:
            if ln.get("speaker") == speaker_a and (ln.get("text") or "").strip():
                resolved_msg = (ln.get("text") or "").strip()
                break
    if lines:
        write_dialogue_memories(
            memory,
            lines,
            location,
            speaker_a=speaker_a,
            speaker_b=speaker_b,
            player_message=resolved_msg,
        )
    if tagged:
        if memory is not None:
            for listener, notes in (dialogue.get("knowledge_gained") or {}).items():
                memory.add(listener, f"Heard at {location}: {'; '.join(notes)}", type="fact", location=location)
        return dialogue
    # 按真实台词学 Fact：只有 NPC 说出的内容匹配到某条 Fact 才写入图
    try:
        from npc_knowledge import transfer_facts_from_dialogue

        gained = transfer_facts_from_dialogue(
            world, speaker_b, speaker_a, lines, told=dialogue.get("told")
        )
        # 反过来也一样：发起的人说出口的事实，对方也就知道了
        told = transfer_facts_from_dialogue(world, speaker_a, speaker_b, lines)
        if told:
            dialogue["facts_told"] = told
            if memory is not None:
                memory.add(
                    speaker_b,
                    f"Learned from what {speaker_a} said: {', '.join(told)}",
                    type="fact",
                    location=location,
                    actor=speaker_a,
                    facts=told,
                )
        if gained:
            dialogue["facts_gained"] = gained
            if memory is not None:
                memory.add(
                    speaker_a,
                    f"Learned from what {speaker_b} said: {', '.join(gained)}",
                    type="fact",
                    location=location,
                    actor=speaker_b,
                    facts=gained,
                )
    except Exception:
        pass
    _apply_heart_outcomes(world, memory, dialogue, speaker_a, speaker_b, location)
    if dialogue.get("source") == "llm":
        _keep_tips(world, memory, dialogue, speaker_b, speaker_a, location)
    try:
        from knowledge import share_from_dialogue

        for listener, notes in share_from_dialogue(world, lines, speaker_a, speaker_b).items():
            dialogue.setdefault("knowledge_gained", {})[listener] = notes
            if memory is not None:
                memory.add(
                    listener,
                    f"Heard at {location}: {'; '.join(notes)}",
                    type="fact",
                    location=location,
                )
    except Exception:
        pass
    return dialogue
