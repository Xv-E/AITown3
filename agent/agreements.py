"""
对话里谈成了什么：再问一次大模型，把这几句里谈成的每一笔约定按条款列出来（deals.py 的条款），双方的都算。

回话的 JSON 里 promise / price / will_do 是回话那方自己填的，只能说「我给你什么、你付我多少」；
「你先把 produce 给我、我再给你炖一锅」「你把信借我、我读给你听」「我替你跑一趟、你付我两张」这种
双方都有份、有先有后的，要这一问才列得全。问不到（没有大模型 / 出错）就用回话那方自己填的。

什么时候问（need_extract）：回话那方填了 promise / will_do，或者 decision-model 判断这几句谈成了什么
（P(是) >= AGREEMENT_DECIDE_MIN，默认 0.7：试玩时 0.5–0.7 之间多是拒绝或还没人接的开价）；decision-model 没配 / 出错时看台词像不像答应了、谈成了、报了价。
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 像是答应了 / 谈成了 / 报了价（中英）：只用来决定要不要问这一次，不直接记约定
COMMIT = re.compile(
    r"\b(i'?ll|i will|i can|i'?m going to|let me|i promise|deal|agreed|you'?ve got it|will do|on it|"
    r"leave it (to|with) me|count on me|sure thing|here'?s|take it|you can (take|have|use))\b"
    r"|我会|我去|我来|我帮|帮你|给你|答应|成交|没问题|包在我身上|一言为定|交给我|拿去|借你",
    re.IGNORECASE,
)
QUOTE = re.compile(r"\b(\d+|one|two|three|four|five)\s+(cash|notes?|coins?)\b|\d+\s*(张|块|元)", re.IGNORECASE)


def _texts(lines: List[Dict[str, Any]], who: str) -> str:
    return " ".join(str(ln.get("text") or "") for ln in lines if isinstance(ln, dict) and ln.get("speaker") == who)


def looks_agreed(lines: List[Dict[str, Any]], who: str) -> bool:
    """who 这几句里像是答应了什么 / 报了价。"""
    said = _texts(lines, who)
    return bool(said and (COMMIT.search(said) or QUOTE.search(said)))


def need_extract(dialogue: Dict[str, Any], a: str, b: str, *, asked: str = "") -> bool:
    """要不要问：回话那方填了答应的字段（整笔条款可能不止这些），或者哪一方的台词像是谈成了什么。
    asked：a 这次是来跟 b 要这样东西的。先单问 b 肯不肯给：「在这儿，我给你。不过门在哪？」
    不像谈成了一笔交易（没有讲价，还反问了一句），可他是答应了。"""
    lines = list(dialogue.get("lines") or [])
    if dialogue.get("promise") or dialogue.get("will_do"):
        return True
    enough = float(os.getenv("AGREEMENT_DECIDE_MIN", "0.7"))
    if asked and (decided_yes(dialogue, a, b, asked) or 0.0) >= enough:
        return True
    p = decided_agreed(dialogue, a, b)
    if p is not None:
        # 说到了什么时候的（「明天 9 点集市见」「嗯，我会到」）：没有东西也没有钱，它拿不太准，多问一次
        return p >= (min(enough, 0.5) if _names_a_time(lines) else enough)
    return looks_agreed(lines, b) or looks_agreed(lines, a)


def _names_a_time(lines: List[Dict[str, Any]]) -> bool:
    """说到了哪天或者几点（光一句「Morning!」不算）。"""
    from routine import read_when

    got = [read_when(ln.get("text"), 0.0) for ln in lines if isinstance(ln, dict)]
    return any(x and (x.day is not None or x.hour is not None) for x in got)


def _decide(dialogue: Dict[str, Any], question: str) -> Optional[float]:
    """拿最近几句问 decision-model 一个是非题：P(是)；没配 / 出错 / 没有台词是 None。"""
    import decision_model

    if not decision_model.available():
        return None
    rows = list(dialogue.get("_history") or []) + list(dialogue.get("lines") or [])
    talk = decision_model.lines_text(rows[-8:])
    return decision_model.yes_prob(talk, question) if talk else None


def decided_yes(dialogue: Dict[str, Any], asker: str, other: str, thing: str) -> Optional[float]:
    """decision-model：asker 来要 thing，other 肯给（借、交、替他弄来）的概率；问不到是 None。"""
    what = thing.removeprefix("kind:").replace("_", " ")
    return _decide(
        dialogue,
        f"{asker} asked {other} for this: {what}. In the last lines, does {other} say yes to giving, lending, "
        "handing over or getting it (now or later)? Asking a question back does not cancel a yes; "
        "a refusal or dodging is no.",
    )


def decided_agreed(dialogue: Dict[str, Any], a: str, b: str) -> Optional[float]:
    """decision-model：这几句里 a、b 真谈成了一笔（答应、接单、讲定价）的概率；问不到是 None。"""
    return _decide(
        dialogue,
        f"In the last lines, did {a} and {b} actually agree on a deal: someone said yes to doing, giving, "
        "lending or paying something for the other, took an order, or struck a bargain? "
        "Offers still open, questions, refusals, small talk, or things already done in these lines are not deals.",
    )


AGREE_PROMPT = """Read this conversation between {a} and {b} at {location}.
{talk}
List every deal they actually agreed on (said yes, took an order, struck a bargain); not offers still open,
questions, refusals, or things already done in these lines.
A deal is its terms, in the order they happen. Each term is one of:
  {{"step": 1, "by": "<who>", "pays": <cash, a whole number>}}
  {{"step": 1, "by": "<who>", "gives": "<thing>", "count": 1, "at": "<only if a day/time was set>"}}      (hand over a thing they have or will get/make)
  {{"step": 1, "by": "<who>", "does": {{"do": "<verb>", "what": "<place, thing or person>", "about": "<for tell: what>", "at": "<only if a day/time was set>"}}}}   verbs: {verbs}
  {{"step": 1, "by": "<who>", "lends": "<their own thing>", "count": 1}}   (handed over, to be given back after)
  {{"step": 1, "by": "<who>", "lets_take": "<their own thing>", "count": 1}}   (the other may take it themselves)
"by" is {a} or {b}: the one who will do or hand over that term, not the one who asked for it (an errand
{a} asks of {b} is by {b}); the term is for the other one. A term waits for every term with a smaller step;
terms with the same step can happen in any order.
Examples: buying a bowl for one cash = [{{"step":1,"by":"<buyer>","pays":1}}, {{"step":2,"by":"<seller>","gives":"bowl of stew"}}];
cooking someone's produce = [{{"step":1,"by":"<owner>","gives":"produce","count":2}}, {{"step":2,"by":"<cook>","gives":"pot of stew"}}];
reading someone's letter = [{{"step":1,"by":"<owner>","lends":"letter"}}, {{"step":2,"by":"<reader>","does":{{"do":"read","what":"letter"}}}}].
Getting someone a thing (bring, fetch, buy, make it for them) is "gives", in its place in the order, not a deed
(not "go" to where it is): "go to the tap and bring me water" = [{{"step":1,"by":"<helper>","gives":"water"}}].
Several deeds asked for one after another are separate terms with growing steps, in the order they were said:
"read the letter and come tell me" = [{{"step":1,"by":"<reader>","does":{{"do":"read","what":"letter"}}}}, {{"step":2,"by":"<reader>","does":{{"do":"tell","what":"<asker>","about":"what the letter says"}}}}].
A deed or a hand-over set for some time ("meet me at the market tomorrow at 9", "bring me bread before dark",
"come by after work") keeps it in "at": copy their own words for the time ("tomorrow at 9", "after work").
Never work out a day number or a date yourself. Put it on every term it was said for.
Another time proposed instead is not agreed until the other one says yes to it: "8 tonight?" - "I can't at 8.
How about half past seven?" = nothing agreed yet.
Only steps that were actually said. For "meet", "what" is the place, never a person. Names of things and places are in English.
Return ONLY JSON: {{"deals": [{{"terms": [...]}}]}}  ({{"deals": []}} if nothing was agreed)
JSON:"""


def _talk(dialogue: Dict[str, Any]) -> str:
    rows = [ln for ln in list(dialogue.get("_history") or []) + list(dialogue.get("lines") or [])
            if isinstance(ln, dict) and str(ln.get("text") or "").strip()]
    return "\n".join(f'{ln.get("speaker")}: "{str(ln.get("text")).strip()[:240]}"' for ln in rows[-8:])


def _invoke(prompt: str) -> str:
    from llm_router import invoke_primary

    raw = invoke_primary(prompt, max_tokens=int(os.getenv("AGREEMENT_MAX_TOKENS", "300")),
                         timeout=float(os.getenv("AGREEMENT_LLM_TIMEOUT", "20")))
    return raw if isinstance(raw, str) else str(raw or "")


def _trace(**kwargs) -> None:
    try:
        import sys
        from pathlib import Path

        web_path = str(Path(__file__).resolve().parent.parent / "web")
        if web_path not in sys.path:
            sys.path.insert(0, web_path)
        from llm_trace import record_llm_trace

        record_llm_trace(kind="agreement", **kwargs)
    except Exception:  # noqa: BLE001
        pass


def _count(raw: Any) -> int:
    m = re.search(r"\d+", str(raw if raw is not None else ""))
    return max(1, min(20, int(m.group(0)))) if m else 1


def _one_term(r: Dict[str, Any], a: str, b: str) -> Optional[Dict[str, Any]]:
    import deals
    from dialogue_service import promise_price, promised_things, will_do_list

    by = str(r.get("by") or "").strip()
    if by not in (a, b):
        return None
    from game_lang import id_of

    to = b if by == a else a
    step = _count(r.get("step"))
    if r.get("pays") not in (None, "", 0, "0"):
        cash = promise_price(r.get("pays"))
        return deals.term("pay", by, to, cash=cash, step=step) if cash else None
    for key, kind in (("gives", "give"), ("lends", "lend"), ("lets_take", "let_take")):
        if r.get(key):
            things = promised_things(id_of(r[key]) if isinstance(r[key], str) else r[key])
            if not things:
                return None
            t = deals.term(kind, by, to, what=things[0], count=_count(r.get("count")), step=step)
            # 约好几日几点交；「去水龙头打水给他」写成一条的，时间在 does 里
            at = r.get("at") or (r["does"].get("at") if isinstance(r.get("does"), dict) else "")
            if kind == "give" and str(at or "").strip():
                t["at"] = str(at).strip()[:40]
            return t
    if r.get("does"):
        from dialogue_service import deed_term

        does = r["does"]
        deeds = will_do_list(dict(does, what=id_of(does.get("what"))) if isinstance(does, dict) else does)
        return deed_term(by, to, deeds[0], step=step) if deeds else None
    return None


def parse(raw: str, a: str, b: str) -> List[List[Dict[str, Any]]]:
    """大模型的回答 → 每笔约定的条款（by 只认 a / b，for 是另一方）。认不出就是 []。"""
    from dialogue_service import _extract_json_objects, _strip_reasoning

    for obj in _extract_json_objects(_strip_reasoning(raw or "")):
        try:
            data = json.loads(obj)
        except ValueError:
            continue
        rows = data.get("deals") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        out = []
        for d in rows:
            terms = [t for t in (_one_term(r, a, b) for r in (d.get("terms") if isinstance(d, dict) else None) or []
                                 if isinstance(r, dict)) if t]
            if any(t["kind"] != "pay" for t in terms):
                out.append(terms)
        return out
    return []


# ---------- 约的时间 ----------

_DAY_NUMBER = re.compile(r"\bday\s*(\d+)\b|第\s*(\d+)\s*[天日]", re.I)


def _at_of(t: Dict[str, Any]) -> str:
    return str(((t.get("do") or {}) if t.get("kind") == "do" else t).get("at") or "")


def _with_at(t: Dict[str, Any], at: str) -> Dict[str, Any]:
    return dict(t, do=dict(t.get("do") or {}, at=at)) if t.get("kind") == "do" else dict(t, at=at)


def right_times(world: Any, terms: List[Dict[str, Any]], talk: Dict[str, Any]) -> List[Dict[str, Any]]:
    """条款里的时间以说过的话为准：大模型爱把「明天早上 9 点」算成「day 1 09:00」，可它不知道今天是第几天。
    没人说过的「第几天」不信，漏了哪天的也补上：找说到同一个钟点（没有钟点就看同一个时段）的那句，照那句算。"""
    if not any(_at_of(t) for t in terms):
        return terms
    from combat import now as world_now
    from routine import cn_numbers, read_when

    now = world_now(world)
    said = [str(ln.get("text") or "") for ln in list(talk.get("_history") or []) + list(talk.get("lines") or [])
            if isinstance(ln, dict)]
    named = {int(m.group(1) or m.group(2)) for s in said for m in _DAY_NUMBER.finditer(cn_numbers(s.lower()))}
    # 先看整句，再看一小段一小段的（一句里说了两个时间的）；后说的算数
    pieces = [p for s in reversed(said) for p in [s, *re.split(r"[,，。;；!！?？]|\.\s", s)] if p.strip()]

    def same_hour(hour: Optional[float], got: Any) -> bool:
        # 「今晚八点」转述成「8 o'clock」：没说上午下午的，差 12 个钟头也是它
        return hour == got.hour or (hour is not None and not got.part and got.hour <= 12 and (hour - got.hour) % 12 == 0)

    def right(at: str) -> str:
        got = read_when(at, now)
        if got is None or got.ahead is not None:
            return at
        m = _DAY_NUMBER.search(cn_numbers(at.lower()))
        guessed = bool(m) and int(m.group(1) or m.group(2)) not in named
        if got.day is not None and not guessed:
            return at
        for p in pieces:
            x = read_when(p, now)
            if x and x.day is not None and (same_hour(x.hour, got) if got.hour is not None else
                                            bool(got.part) and x.hour is None and x.part == got.part):
                return p
        # 「七点半」转述成了「7:30」：话里没说上午下午，就不是早上 7 点半；接着前面在谈的「今晚八点」「明晚八点」说的
        same = [p for p in pieces if (x := read_when(p, now)) and x.vague and got.hour is not None and same_hour(x.hour, got)]
        if got.hour is not None and (got.vague or same):
            about = next((x for x in (read_when(p, now) for p in pieces) if x and x.day is not None), None)
            near = (about.hour if about.hour is not None else about.typical) if about else None
            if near is not None:
                h = min((got.hour + n for n in (0, 12, 24)), key=lambda v: abs(v - near))
                if abs(h - near) <= 4:
                    mins = round(h * 60)
                    return f"day {about.day + mins // 1440} {mins // 60 % 24:02d}:{mins % 60:02d}"
            if same:
                return min(same, key=len)
        return _DAY_NUMBER.sub(" ", cn_numbers(at.lower())).strip() or at if guessed else at

    return [_with_at(t, right(_at_of(t))) if _at_of(t) else t for t in terms]


_PIECES = re.compile(r"[,，。;；!！?？]|\.\s|或者?|还是|\bor\b", re.I)


def without_counter_offers(world: Any, terms: List[Dict[str, Any]], talk: Dict[str, Any]) -> List[Dict[str, Any]]:
    """还价还不是约定：「今晚八点留碗菜？」「八点不行，要不七点半？」——最后说话的人提了另一个时间，跟对方刚说的
    对不上，对方还没回话：那几条先不记（没有别的约了时间的，整笔都不记）。对方没提过时间的不算还价；
    「明天上午」「行，八点左右」是往细里说，也不算。"""
    import when
    from combat import now as world_now

    lines = [(str(ln.get("speaker") or ""), str(ln.get("text") or ""))
             for ln in list(talk.get("_history") or []) + list(talk.get("lines") or []) if isinstance(ln, dict)]
    if not lines or not any(_at_of(t) for t in terms):
        return terms
    last = lines[-1][0]
    cut = next((i for i in range(len(lines) - 1, -1, -1) if lines[i][0] != last), -1)
    if cut < 0:
        return terms
    asker = lines[cut][0]
    start = cut
    while start > 0 and lines[start - 1][0] == asker:
        start -= 1
    now, slack = world_now(world), 0.25 * when.HOUR  # 差一刻钟以内算同一个时间

    def named(said: List[Tuple[str, str]], other: str) -> List[Any]:
        got = [when.window(when.book(world, p, now, by=other, to=who))
               for who, text in said for p in [text, *_PIECES.split(text)] if p.strip()]
        return [w for w in got if w]

    def fits(win: Any, spans: List[Any]) -> bool:
        return any(win[0] <= w[1] + slack and w[0] <= win[1] + slack for w in spans)

    asked = named(lines[start:cut + 1], last)
    if not asked:
        return terms
    answered = named(lines[cut + 1:], asker)

    def is_open(t: Dict[str, Any]) -> bool:
        win = when.window(when.book(world, _at_of(t), now, by=t["by"], to=t["for"])) if _at_of(t) else None
        return bool(win) and not fits(win, asked) and fits(win, answered)

    left = [t for t in terms if not is_open(t)]
    if len(left) == len(terms):
        return terms
    return left if any(_at_of(t) for t in left) else []


def right_places(world: Any, terms: List[Dict[str, Any]], talk: Dict[str, Any], people: Tuple[str, ...]) -> List[Dict[str, Any]]:
    """约见面的地点写成了人名（「meet Oskar」）：换成话里最后说到的那个地方。"""
    if not any((t.get("do") or {}).get("do") == "meet" and t["do"].get("what") in people for t in terms):
        return terms
    import game_lang
    from talk_tags import mentions

    gloss = game_lang.glossary()
    places = [str(r["n"]) for r in world.run_query("MATCH (l:Location) RETURN l.name AS n ORDER BY n") or []]
    said = [str(ln.get("text") or "") for ln in list(talk.get("_history") or []) + list(talk.get("lines") or [])
            if isinstance(ln, dict)]
    found = next((p for s in reversed(said) for p in places if mentions(p, s, gloss)), "")
    return [dict(t, do=dict(t["do"], what=found)) if found and (t.get("do") or {}).get("do") == "meet"
            and t["do"].get("what") in people else t for t in terms]


def share_times(terms: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """「明天上午去打水给他」拆成了去、给两条，时间只写在一条上：另一条也是那个时候。"""
    from dialogue_service import _fetches

    out = list(terms)
    for n, g in enumerate(out):
        if g.get("kind") != "give":
            continue
        for i, t in enumerate(out):
            if t.get("kind") != "do" or t["by"] != g["by"] or (t.get("do") or {}).get("do") != "go":
                continue
            if _at_of(t) and not _at_of(out[n]) and _fetches(t, g.get("what")):
                out[n] = _with_at(out[n], _at_of(t))
            elif _at_of(out[n]) and not _at_of(t) and int(t.get("step") or 1) <= int(g.get("step") or 1):
                out[i] = _with_at(t, _at_of(out[n]))  # 先去再给：别现在就跑一趟
    return out


def extract(dialogue: Dict[str, Any], a: str, b: str, location: str,
            invoke: Optional[Any] = None) -> List[List[Dict[str, Any]]]:
    """问一次大模型：这几句里谈成了哪几笔、各是哪些条款。出错 / 没有大模型就是 []。"""
    from dialogue_service import deed_verbs

    prompt = AGREE_PROMPT.format(a=a, b=b, location=location, talk=_talk(dialogue), verbs=deed_verbs())
    try:
        raw = (invoke or _invoke)(prompt)
    except Exception as e:  # noqa: BLE001
        logger.debug("agreement extract failed: %s", e)
        _trace(prompt=prompt, raw="", ok=False, error=str(e))
        return []
    got = [share_times(d) for d in parse(raw, a, b)]
    _trace(prompt=prompt, raw=raw, ok=True, parsed={"deals": got})
    return got
