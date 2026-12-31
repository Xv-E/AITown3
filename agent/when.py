"""
约好的时间：一个标签，加上按标签算出来的一段时间 [最早, 最晚]（模拟时间）。

  {"k": "at", "day": 3, "hour": 14.0}         第 3 天 14 点（一个点：最早 = 最晚）
  {"k": "part", "day": 3, "part": "morning"}  那天上午，什么时候都行（dayparts.PARTS）
  {"k": "day", "day": 3}                      那一整天
  {"k": "shift", "who": "Ada", "day": 2}      Ada 那天上班的那段（读她的日程，日程改了跟着变）
  {"k": "between", "a": <at>, "b": <at>}      两点到四点
  {"k": "before", "of": <标签>, "from": t}     在它开始之前（t：约的时候，从那时起就能办）
  {"k": "by", "of": <标签>, "from": t}         最迟到它结束
  {"k": "after", "of": <标签>}                 它结束之后（AFTER_HOURS 内）

待办和约定的条款上记两样：when = 标签，win = [最早, 最晚]。旧存档只有 at_t（一个时刻），当作准点读（window）。
重复的（「每天早上」）不是一次能办完的约定，不认，原话留在 at_said。
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from dayparts import PARTS
from routine import (DAY_LENGTH_SECONDS, clock_digits, day_index, hour_of_day, parse_when, read_when, repeats, sim_time_of,
                     stamp, until_text)

Tag = Dict[str, Any]
Span = Tuple[float, float]
Shifts = Callable[[str, int], Optional[Span]]  # (谁, 第几天) → 那天上班的那段

AFTER_HOURS = 3.0  # 「下班后」「5 点以后」：之后多久内算数
HOUR = DAY_LENGTH_SECONDS / 24.0


# ---------- 标签 → 一段时间 ----------

def span(tag: Tag, shifts: Shifts) -> Optional[Span]:
    """标签现在指的那段时间；算不出（那天没有班）返回 None。"""
    k = tag.get("k")
    if k == "at":
        t = sim_time_of(tag["day"], tag["hour"])
        return t, t
    if k == "part":
        p = PARTS[tag["part"]]
        return (sim_time_of(tag["day"], p.start),
                sim_time_of(tag["day"], p.end + (24 if p.end <= p.start else 0)))
    if k == "day":
        return sim_time_of(tag["day"], 0), sim_time_of(tag["day"], 24)
    if k == "shift":
        return shifts(str(tag["who"]), int(tag["day"]))
    if k == "between":
        a, b = span(tag["a"], shifts), span(tag["b"], shifts)
        return (a[0], b[1]) if a and b else None
    of = span(tag["of"], shifts) if k in ("before", "by", "after") else None
    if of is None:
        return None
    if k == "after":
        return of[1], of[1] + AFTER_HOURS * HOUR
    end = of[0] if k == "before" else of[1]
    return min(float(tag.get("from") or 0.0), end), end


def work_span(slots: List[Any], day: int) -> Optional[Span]:
    """日程里那天上班的那段：标了 work 的；没标就是不睡觉的里最长的一段。同一个地方分两段上的算到最后一段收工。"""
    awake = [s for s in slots or [] if s.action != "sleep"]
    awake = [s for s in awake if s.action == "work"] or awake
    if not awake:
        return None

    def hours(s: Any) -> float:
        return (float(s.end) - float(s.start)) % 24 or 24.0

    main = max(awake, key=hours)
    same = [s for s in awake if s.location == main.location]
    start = min(float(s.start) % 24 for s in same)
    end = max(float(s.start) % 24 + hours(s) for s in same)
    return sim_time_of(day, start), sim_time_of(day, end)


def shifts_of(world: Any) -> Shifts:
    from routine import load_person_routine

    seen: Dict[str, List[Any]] = {}

    def of(who: str, day: int) -> Optional[Span]:
        if who not in seen:
            try:
                seen[who] = load_person_routine(world, who)
            except Exception:  # noqa: BLE001
                seen[who] = []
        return work_span(seen[who], day)

    return of


def on_shift(tag: Any) -> bool:
    """这个标签跟着谁的班走。"""
    return isinstance(tag, dict) and (tag.get("k") == "shift" or on_shift(tag.get("of")))


def refresh(world: Any, items: List[Dict[str, Any]]) -> None:
    """跟着班走的那几条：按现在的日程重算时间（班没了就照原来算好的）。"""
    moving = [t for t in items if on_shift(t.get("when"))]
    if not moving:
        return
    shifts = shifts_of(world)
    for t in moving:
        got = span(t["when"], shifts)
        if got:
            t["win"] = list(got)


# ---------- 记在待办 / 条款上的 ----------

def window(t: Dict[str, Any]) -> Optional[Span]:
    """这一条约的那段时间；没约（或只有原话）是 None。"""
    try:
        if t.get("win"):
            return float(t["win"][0]), float(t["win"][1])
        if t.get("at_t") is not None:  # 旧存档
            return float(t["at_t"]), float(t["at_t"])
    except (TypeError, ValueError, IndexError):
        pass
    return None


def carried(t: Dict[str, Any]) -> Dict[str, Any]:
    """条款上的时间，原样带到待办上。"""
    return {k: t[k] for k in ("when", "win", "at_t", "at_said") if t.get(k) is not None}


def say(t: Dict[str, Any]) -> str:
    """约的什么时候（英文，进提示词）：「at Day 3 14:00」「on Day 3, morning (06:00–12:00)」「before Day 2 21:00」。"""
    win = window(t)
    return _say(t.get("when") or {"k": "at"}, win) if win else ""


def _clock(t: float) -> str:
    return stamp(t).rsplit(" ", 1)[1]


def _say(tag: Tag, win: Span) -> str:
    k = tag["k"]
    if k == "part":
        return f"on Day {tag['day']}, {tag['part']} ({_clock(win[0])}–{_clock(win[1])})"
    if k == "day":
        return f"some time on Day {tag['day']}"
    if k == "between":
        return f"between {stamp(win[0])} and {_clock(win[1])}"
    if k in ("before", "by", "after"):
        if on_shift(tag):  # 不写钟点：班会改，写死了就不对了（when_text 按现在的日程补上）
            what = f"{tag['of']['who']}'s shift on Day {tag['of']['day']}"
            return f"by the end of {what}" if k == "by" else f"{k} {what}"
        return f"after {stamp(win[0])}" if k == "after" else f"{'before' if k == 'before' else 'by'} {stamp(win[1])}"
    return f"at {stamp(win[0])}"


def spoken(t: Dict[str, Any], now: float) -> str:
    """同 say，哪天说成今天、明天：「by 16:00 today」「tomorrow morning」。给大模型照着说的，免得它自己算错日子。"""
    today = day_index(now)

    def day(n: str) -> str:
        return {today: "today", today + 1: "tomorrow"}.get(int(n), f"on Day {n}")

    out = re.sub(r"\b(?:some time )?on Day (\d+), (\w+) \(.*?\)", lambda m: f"{day(m[1])}, in the {m[2]}", say(t))
    out = re.sub(r"\bDay (\d+) (\d\d:\d\d(?: and \d\d:\d\d)?)", lambda m: f"{m[2]} {day(m[1])}", out)
    out = re.sub(r"\b(?:on )?Day (\d+)\b", lambda m: day(m[1]), out)
    if on_shift(t.get("when")):  # 说清几点下班，免得它自己编一个
        win = window(t)
        out += f" ({_clock(win[0] if t['when']['k'] == 'after' else win[1])})"
    return out


def when_text(t: Dict[str, Any], now: Optional[float]) -> str:
    """约的什么时候，和离那时还有多久：「at Day 3 14:00, in 3 h」「…, any time now, 2 h left」。"""
    win = window(t)
    if win is None:
        return ""
    out = say(t)
    if on_shift(t.get("when")):
        out += f" ({stamp(win[0] if t['when']['k'] == 'after' else win[1])})"
    if now is None:
        return out
    if win[0] == win[1] or now < win[0]:
        return f"{out}, {until_text(win[0], now)}"
    left = until_text(win[1], now)
    return f"{out}, any time now, {left[3:]} left" if left.startswith("in ") else f"{out}, that was {left}"


# ---------- 话 → 标签 ----------

_EXACT = {"noon", "midnight"}  # 说的就是那个钟点，不是一段
_TIME_WORD = (r"(?=(?:the\s+)?(?:\d|day\b|today|tonight|tomorrow|this\b|noon|midday|midnight|dawn|morning|lunch|"
              r"afternoon|evening|dusk|dinner|supper|night|dark|sunset|sunrise|daybreak|end\s+of))")
# 紧跟在时间后面的才算（「5点前」「午饭后」），「然后」「目前」不算
_CN_TIME = r"(?<=[点半分天晚早上午饭班工黑亮昏晨夜0-9])"
_CN_BEFORE = _CN_TIME + r"(?:之前|以前|前(?![天面往门台院]))"
_CN_AFTER = _CN_TIME + r"(?:之后|以后|后(?![天面院]))"
_WHOSE = r"(?:(?P<whose>my|your|the|his|her|their)\s+)?"
_WORK = [  # 跟着班走的说法
    ("after", rf"\bafter\s+{_WHOSE}(?:work|shift)\b|\b(?:when|once|after)\s+(?P<sub>i|you)\s+(?:get\s+off|finish)\s+work\b"
              rf"|(?P<cn>[我你])?(?:下了?班|收工)(?!{_CN_BEFORE})"),
    ("before", rf"\bbefore\s+{_WHOSE}(?:work|shift)\b|(?P<cn>[我你])?(?:上班|开工){_CN_BEFORE}"),
    ("by", rf"\b(?:by|before)\s+(?:the\s+)?end\s+of\s+{_WHOSE}(?:work|shift)\b|(?P<cn>[我你])?(?:下班|收工){_CN_BEFORE}"),
]
_BETWEEN = [
    r"\b(?:between|from)\s+(?P<a>\d{1,2}(?::\d{2})?)\s*(?P<pa>am|pm)?\s*(?:and|to|until|-|–)\s*(?P<b>\d{1,2}(?::\d{2})?)\s*(?P<pb>am|pm)?\b",
    r"(?<![\d:])(?P<a>\d{1,2}(?::\d{2})?)\s*(?P<pa>am|pm)?\s*[-–~]\s*(?P<b>\d{1,2}(?::\d{2})?)\s*(?P<pb>am|pm)\b",
    r"(?P<a>\d{1,2})\s*点?(?P<ha>半)?\s*[到至~-]\s*(?P<b>\d{1,2})\s*点(?P<hb>半)?",
]


def _at(t: float) -> Tag:
    return {"k": "at", "day": day_index(t + 1e-6), "hour": round(hour_of_day(t + 1e-6) * 60) / 60}  # 到分钟


def _first(make: Callable[[int], Tag], now: float, good: Callable[[Span], bool], shifts: Shifts) -> Optional[Tag]:
    """没说哪天：昨天（跨午夜的）、今天、明天里头一个合适的。"""
    today = day_index(now)
    for d in range(max(1, today - 1), today + 2):
        tag = make(d)
        got = span(tag, shifts)
        if got and good(got):
            return tag
    return None


def _moment(s: str, now: float, *, whole: bool, good: Callable[[Span], bool], shifts: Shifts) -> Optional[Tag]:
    """不带「之前 / 之后」的时间：钟点、时段、某一天。whole：只说了哪天时算一整天（「明天之前」），不然算白天。"""
    m = re.search(r"\bdark\b|\bsunset\b|天黑", s) or re.search(r"\bsunrise\b|\bdaybreak\b|天亮", s)
    got = read_when(s, now)
    if m and (got is None or (got.hour is None and not got.part)):
        hour = PARTS["night"].start if m.group(0) in ("dark", "sunset", "天黑") else PARTS["dawn"].start
        day = got.day if got else None
        return {"k": "at", "day": day, "hour": hour} if day else \
            _first(lambda d: {"k": "at", "day": d, "hour": hour}, now, good, shifts)
    if got is None:
        return None
    if got.ahead is not None or got.hour is not None or got.part in _EXACT:
        t = parse_when(s, now)
        if t is None:
            return None
        back = _at(t - DAY_LENGTH_SECONDS) if got.day is None and got.ahead is None and t > DAY_LENGTH_SECONDS else None
        return back if back and good(span(back, shifts)) else _at(t)
    if got.part:
        # 「今晚」「明晚」「晚上」说的是入夜那几个钟头，不是后半夜
        part = "evening" if got.part == "night" and got.typical < PARTS["night"].start else got.part
        if part == "small_hours":
            zero = {"k": "at", "hour": 0.0}
            six = {"k": "at", "hour": 6.0}

            def make(d: int) -> Tag:
                return {"k": "between", "a": {**zero, "day": d}, "b": {**six, "day": d}}
        else:
            def make(d: int) -> Tag:
                return {"k": "part", "day": d, "part": part}
        return make(got.day) if got.day else _first(make, now, good, shifts)
    today = got.day == day_index(now)
    return {"k": "day", "day": got.day} if whole or today else {"k": "part", "day": got.day, "part": "day"}


def _between(s: str, now: float) -> Optional[Tag]:
    for pat in _BETWEEN:
        m = re.search(pat, s)
        if not m or (m.group(0).startswith("from") and not re.search(r"am|pm|:", m.group(0))):
            continue  # 「from 2 to 4」不一定是钟点
        g = m.groupdict()
        if "ha" in g:
            ends = [f"{g['a']}点{g['ha'] or ''}", f"{g['b']}点{g['hb'] or ''}"]
        else:
            ends = [f" at {g['a']}{g['pa'] or g['pb'] or ''} ", f" at {g['b']}{g['pb'] or g['pa'] or ''} "]
            if not g["pa"] and g["pb"] == "pm" and int(g["a"].split(":")[0]) % 12 > int(g["b"].split(":")[0]) % 12:
                ends[0] = f" at {g['a']}am "  # 10-2pm：上午 10 点起
        a, b = (parse_when(s[:m.start()] + e + s[m.end():], now) for e in ends)
        if a is None or b is None:
            return None
        if b <= a:  # 现在就在这段里（a 被算到了明天），或者跨了午夜
            if a - DAY_LENGTH_SECONDS <= now < b:
                a -= DAY_LENGTH_SECONDS
            else:
                b += DAY_LENGTH_SECONDS
        return {"k": "between", "a": _at(a), "b": _at(b)}
    return None


def parse(text: Any, now: float, *, shifts: Shifts, by: str = "", to: str = "") -> Optional[Tag]:
    """嘴上说的时间 → 标签；认不得返回 None。by：要去办的人，to：托他的人（话是 to 说的：「我下班后」是 to 的班，
    「下班后」「你下班后」是 by 的；by 没有班就看 to 的）。"""
    s = str(text or "").strip().lower()
    if not s or repeats(s):
        return None
    s = re.sub(r"\bend\s+of\s+the\s+day\b", "end of today", clock_digits(s))
    after = AFTER_HOURS * HOUR
    got = read_when(s, now)
    if got is None or (got.hour is None and got.ahead is None):  # 说了钟点的按钟点：「after work, at 8」
        for k, pat in reversed(_WORK):  # 「下班前」先于「下班」
            m = re.search(pat, s)
            if not m:
                continue
            g = m.groupdict()
            whose = g.get("cn") or g.get("whose") or g.get("sub") or ""
            order = [to, by] if whose in ("我", "my", "i") else [by, to]
            for who in filter(None, order):
                def make(d: int, who: str = who) -> Tag:
                    out: Tag = {"k": k, "of": {"k": "shift", "who": who, "day": d}}
                    return out if k == "after" else {**out, "from": float(now)}
                tag = make(got.day) if got and got.day else _first(make, now, lambda w: w[1] > now, shifts)
                if tag and span(tag, shifts):
                    return tag
            return None
    if got is not None and got.ahead is not None:
        return _at(parse_when(s, now))
    two = _between(s, now)
    if two:
        return two
    # 「the day after tomorrow」「come by tomorrow」里的不是「之后」「最迟」
    m = re.search(rf"(?<!day )(?<!come )(?<!drop )(?<!stop )(?<!swing )\b(before|by|until|no\s+later\s+than|after)\s+{_TIME_WORD}", s)
    k = {"before": "before", "after": "after"}.get(m.group(1), "by") if m else ""
    if not m:
        for k2, pat in (("before", _CN_BEFORE), ("after", _CN_AFTER)):
            m = re.search(pat, s)
            if m:
                k = k2
                break
    if m:
        rest = s[:m.start()] + " " + s[m.end():]
        good = (lambda w: w[1] + after > now) if k == "after" else \
            (lambda w: (w[0] if k == "before" else w[1]) > now)
        of = _moment(rest, now, whole=True, good=good, shifts=shifts)
        if of is None:
            return None
        return {"k": "after", "of": of} if k == "after" else {"k": k, "of": of, "from": float(now)}
    return _moment(s, now, whole=False, good=lambda w: w[1] > now, shifts=shifts)


def book(world: Any, said: Any, now: float, *, by: str = "", to: str = "") -> Dict[str, Any]:
    """约的时间 → 要记到条款上的：认得出是 {"when", "win"}，认不出是 {"at_said": 原话}，没说是 {}。"""
    if said in (None, ""):
        return {}
    shifts = shifts_of(world)
    try:
        tag = parse(said, now, shifts=shifts, by=by, to=to)
        win = span(tag, shifts) if tag else None
    except Exception:  # noqa: BLE001
        tag = win = None
    return {"when": tag, "win": list(win)} if win else {"at_said": str(said)[:40]}


def by_time(due: float, now: float) -> Dict[str, Any]:
    """「最迟到 due」，记到条款上的写法。"""
    return {"when": {"k": "by", "of": _at(due), "from": float(now)}, "win": [min(float(now), float(due)), float(due)]}


def between(start: float, end: float) -> Dict[str, Any]:
    return {"when": {"k": "between", "a": _at(start), "b": _at(end)}, "win": [float(start), float(end)]}


def pin(booked: Dict[str, Any]) -> Dict[str, Any]:
    """约见面得有个准点，不然一个六点到、一个九点到：「明天上午」按 9 点，「下班后」按下班，「天黑前」按最晚的前一个钟头。"""
    win, tag = window(booked), booked.get("when") or {}
    if win is None or win[0] == win[1]:
        return booked
    if tag.get("k") == "part":
        at = sim_time_of(tag["day"], PARTS[tag["part"]].typical)
    elif tag.get("k") in ("before", "by", "day"):
        at = max(win[0], win[1] - HOUR)
    else:
        at = win[0]
    at = max(at, float(tag.get("from") or 0.0))
    return {"when": _at(at), "win": [at, at]}


def busy_until(world: Any, who: str, now: float) -> Tuple[float, Optional[Tag]]:
    """who 什么时候腾得出手：正在上班就是收工（连同那一班的标签），不然就是现在。"""
    from routine import load_person_routine

    slots = [s for s in load_person_routine(world, who) if s.action == "work"]  # 只是待在哪儿的，走得开
    for d in (day_index(now) - 1, day_index(now)):
        got = work_span(slots, d) if d >= 1 else None
        if got and got[0] <= now < got[1]:
            return got[1], {"k": "shift", "who": who, "day": d}
    return float(now), None


def offer(world: Any, who: str, now: float, need: Optional[float] = None,
          takes: Optional[float] = None, after: float = 0.0) -> Optional[Dict[str, Any]]:
    """who 答应帮忙时说得出的时间（规则 favour_due）；need：对方最晚什么时候要；takes：这件事最快要多久
    （action_timing.plan_seconds，估不出是 None）；
    after：在等别人的东西，那之前动不了手（ripple.finish）。赶不上返回 None。"""
    from rulebook import ask

    free, shift = busy_until(world, who, now)
    if after > free:
        free, shift = after, None
    known = ["none" if x is None else float(x) for x in (takes, need)]
    got = ask(world, "D", f"once(favour_due({free}, {known[0]}, {known[1]}, D))", at=now)
    if not got:
        return None
    due = float(got[0])
    if shift is None:
        return by_time(due, now)
    after = {"k": "after", "of": shift}
    if due >= free + AFTER_HOURS * HOUR and (takes or 0.0) * 2 <= AFTER_HOURS * HOUR:  # 「下班后」那几个钟头里办得完才这么说
        return {"when": after, "win": [free, free + AFTER_HOURS * HOUR]}
    return between(free, due)
