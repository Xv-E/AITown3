"""
日常日程 — 将 sim_time 映射为一日时段，驱动个人 routine 与社交打断。

日程的每一段是一份长期约定（契约，arrangements.py）；Person.routine 是它的只读镜像（JSON 数组），槽位示例：
  {"start": 8, "end": 17, "location": "Tavern", "activity": "run tavern", "social": true}
只写几点在哪儿（可选 action：到了进入的持续状态，如 sleep / work）；不写要用什么、做什么，那是脚本。
跨午夜用 start > end（如 21→6）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, NamedTuple, Optional, Tuple

from dayparts import PARTS, clock_part, in_part, in_span

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

# 默认：300 仿真秒 = 一天（生产循环稍慢一点看得清）
DAY_LENGTH_SECONDS = 300.0
# sim_time=0 对应黎明 6:00
DAY_HOUR_OFFSET = 6.0
SOCIAL_INTERRUPT_COOLDOWN = 18.0
ROUTINE_GOAL_PRIORITY = 0.72
SOCIAL_GOAL_PRIORITY = 0.88
FIRE_EMERGENCY_PRIORITY = 0.95

# 吃饭的钟点（时段见 dayparts.py）
MEAL_WINDOWS = ((12.0, 14.0), (18.5, 20.5))


def is_night(hour: float) -> bool:
    return in_part(hour, "night")


def is_meal_time(hour: float) -> bool:
    h = float(hour) % 24
    for a, b in MEAL_WINDOWS:
        if a <= h < b:
            return True
    return False


def day_phase(hour: float) -> str:
    """时钟上显示的时段（时段表在 dayparts.py）。"""
    return clock_part(hour)


def phase_label(phase: str) -> str:
    return {
        "dawn": "Dawn",
        "morning": "Morning",
        "lunch": "Lunch",
        "afternoon": "Afternoon",
        "dusk": "Dusk",
        "dinner": "Dinner",
        "night": "Night",
    }.get(phase, phase)


@dataclass(frozen=True)
class RoutineSlot:
    """日程里的一段：几点到几点在哪儿、在干什么（给人看的说法）。
    只写「在哪儿」，不写「怎么做」：要做什么由她自己的需求和规划器决定（日程不是脚本）。"""
    start: float
    end: float
    location: str
    activity: str = ""
    social: bool = False
    # 到了这里进入的持续状态动作（如 sleep、work，见内容包 states/）
    action: str = ""

    @property
    def key(self) -> str:
        return f"{self.start}-{self.end}:{self.location}:{self.activity}"


def hour_of_day(
    sim_time: float,
    *,
    day_length: float = DAY_LENGTH_SECONDS,
    hour_offset: float = DAY_HOUR_OFFSET,
) -> float:
    """当前时刻（0–24 小时，可含小数）。"""
    length = max(1.0, float(day_length))
    t = max(0.0, float(sim_time)) % length
    return ((t / length) * 24.0 + float(hour_offset)) % 24.0


def format_clock(
    sim_time: float,
    *,
    day_length: float = DAY_LENGTH_SECONDS,
    hour_offset: float = DAY_HOUR_OFFSET,
) -> str:
    h = hour_of_day(sim_time, day_length=day_length, hour_offset=hour_offset)
    hour = int(h) % 24
    minute = int((h - int(h)) * 60)
    absolute_hours = max(0.0, float(sim_time)) / max(1.0, float(day_length)) * 24.0 + float(
        hour_offset
    )
    day = int(absolute_hours // 24.0) + 1
    phase = phase_label(day_phase(h))
    sky = "Night" if is_night(h) else "Day"
    return f"Day {day} {hour:02d}:{minute:02d} ({phase}/{sky})"


def describe_routine_context(
    slot: Optional[RoutineSlot],
    sim_time: float,
    *,
    day_length: float = DAY_LENGTH_SECONDS,
) -> str:
    clock = format_clock(sim_time, day_length=day_length)
    hour = hour_of_day(sim_time, day_length=day_length)
    lines = [f"Time: {clock}."]
    if is_meal_time(hour):
        lines.append("It is mealtime.")
    if is_night(hour):
        lines.append("Night has fallen — most people rest unless something urgent needs them.")
    if not slot:
        lines.append("No personal routine for this hour.")
    else:
        social = "yes" if slot.social else "no"
        act = slot.activity or "(no activity label)"
        lines.append(
            f"Current routine: {act} at {slot.location} "
            f"(hours {slot.start:g}-{slot.end:g}, social={social})."
        )
    return " ".join(lines)


def _in_slot(hour: float, start: float, end: float) -> bool:
    start = float(start) % 24
    end = float(end) % 24
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    # 跨午夜
    return hour >= start or hour < end


def parse_routine(raw: Any) -> List[RoutineSlot]:
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return []
    if not isinstance(raw, list):
        return []
    slots: List[RoutineSlot] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        loc = str(item.get("location") or "").strip()
        if not loc:
            continue
        try:
            start = float(item.get("start", 0))
            end = float(item.get("end", 24))
        except (TypeError, ValueError):
            continue
        slots.append(
            RoutineSlot(
                start=start,
                end=end,
                location=loc,
                activity=str(item.get("activity") or "").strip(),
                social=bool(item.get("social", False)),
                action=str(item.get("action") or "").strip(),
            )
        )
    return slots


def load_person_routine(world: "Neo4jWorld", person: str) -> List[RoutineSlot]:
    """她现在的日程：读 Person.routine，它是长期约定（arrangements.py）的镜像，约定一变就重写。"""
    rows = world.run_query(
        """
        MATCH (p:Person {name: $n})
        RETURN p.routine AS routine
        LIMIT 1
        """,
        n=person,
    )
    if not rows:
        return []
    return parse_routine(rows[0].get("routine"))


def current_slot(
    slots: List[RoutineSlot],
    sim_time: float,
    *,
    day_length: float = DAY_LENGTH_SECONDS,
) -> Optional[RoutineSlot]:
    if not slots:
        return None
    hour = hour_of_day(sim_time, day_length=day_length)
    for slot in slots:
        if _in_slot(hour, slot.start, slot.end):
            return slot
    return None  # 日程的空档：这个钟头没安排（不能当成第一段，否则上班的状态永远不结束）


def routine_goal_candidate(
    slot: RoutineSlot,
    *,
    character: str,
    current_location: Optional[str] = None,
) -> Dict[str, Any]:
    """把当前日程槽位转成目标候选：到那儿去；到了就进入状态（action），或者和那儿的人聊聊（social）。"""
    base = {
        "priority": ROUTINE_GOAL_PRIORITY,
        "confidence": 0.8,
        "source": "routine",
        "routine_key": slot.key,
        "routine_activity": slot.activity,
        "routine_social": slot.social,
    }
    if slot.action:
        return dict(base, goal="Perform action", target_entity=slot.action, at_location=slot.location,
                    reason=f"Routine: {slot.activity or slot.action} at {slot.location}")
    if slot.social and current_location == slot.location:
        # 到场了：找谁聊由社交打断补全
        return dict(base, goal="Gain information", target_entity=None,
                    reason=f"Routine: {slot.activity or 'social / gather info'}")
    reason = f"Routine: go to {slot.location}" + (f" ({slot.activity})" if slot.activity else "")
    return dict(base, goal="Go to location", target_entity=slot.location, reason=reason)


def day_index(sim_time: float, *, day_length: float = DAY_LENGTH_SECONDS) -> int:
    absolute_hours = max(0.0, float(sim_time)) / max(1.0, float(day_length)) * 24.0 + DAY_HOUR_OFFSET
    return int(absolute_hours // 24.0) + 1


def clock_info(sim_time: float, *, day_length: float = DAY_LENGTH_SECONDS) -> Dict[str, Any]:
    h = hour_of_day(sim_time, day_length=day_length)
    phase = day_phase(h)
    return {
        "text": format_clock(sim_time, day_length=day_length),
        "day": day_index(sim_time, day_length=day_length),
        "hour": round(h, 3),
        "phase": phase,
        "phase_label": phase_label(phase),
        "is_night": is_night(h),
        "day_length_seconds": day_length,
    }


def people_at_location(
    world: "Neo4jWorld",
    location: str,
    *,
    exclude: Optional[str] = None,
) -> List[str]:
    from content import get_content

    rows = world.run_query(
        """
        MATCH (p:Person)-[:LOCATED_AT]->(l:Location {name: $loc})
        WHERE coalesce(p.dead, false) = false AND coalesce(p.hp, 0) > 0
          AND NOT coalesce(p.state, '') IN $hidden AND coalesce(p.invisible, false) = false
        RETURN p.name AS name
        """,
        loc=location,
        hidden=get_content().hidden_states(),
    )
    names = [str(r["name"]) for r in (rows or []) if r.get("name")]
    if exclude:
        names = [n for n in names if n != exclude]
    return names


def people_around(world: "Neo4jWorld", character: str, location: Optional[str]) -> List[str]:
    """身边的人：无缝世界里按距离（不分区域），没有布局的世界退回到同一地点。"""
    from content import get_content

    try:
        from spatial import people_near

        near = people_near(world, character, hidden=get_content().hidden_states())
    except Exception:
        near = None
    if near is not None:
        return near
    return people_at_location(world, location, exclude=character) if location else []


def pick_social_target(
    world: "Neo4jWorld",
    character: str,
    location: Optional[str],
    *,
    recent_talk_targets: Optional[List[str]] = None,
) -> Optional[str]:
    if not location:
        return None
    from inner_life import is_player_name, knows_player

    # 玩家是陌生人就不去搭话：要聊让玩家自己过来
    others = [
        n for n in people_around(world, character, location)
        if not is_player_name(world, n) or knows_player(world, character, n)
    ]
    if not others:
        return None
    import dossier
    import small_talk

    picked = small_talk.pick(world, character, [n for n in others if not is_player_name(world, n)], dossier._now(world))  # noqa: SLF001
    if picked is not None:
        return picked or None
    recent = set(recent_talk_targets or [])
    for name in others:
        if name not in recent:
            return name
    return others[0]


def should_social_interrupt(
    *,
    slot: Optional[RoutineSlot],
    current_goal: Optional[Dict[str, Any]],
    social_target: Optional[str],
    last_social_at: float,
    sim_time: float,
    cooldown: float = SOCIAL_INTERRUPT_COOLDOWN,
) -> bool:
    if not social_target:
        return False
    if sim_time < last_social_at + cooldown:
        return False
    # 日程允许社交，或当前已在日程地点且槽位标了 social
    if slot is not None and not slot.social:
        return False
    goal = (current_goal or {}).get("goal") or ""
    target = (current_goal or {}).get("target_entity")
    # 已经在对某人打听则不打断
    if goal == "Gain information" and target == social_target:
        return False
    return True


def social_interrupt_goal(social_target: str, *, activity: str = "") -> Dict[str, Any]:
    reason = f"Met {social_target}; pausing routine to talk"
    if activity:
        reason = f"During routine '{activity}', met {social_target}; switching to talk"
    return {
        "goal": "Gain information",
        "target_entity": social_target,
        "reason": reason,
        "priority": SOCIAL_GOAL_PRIORITY,
        "confidence": 0.85,
        "source": "social_interrupt",
    }


# ---------- 日期：记忆、待办、约定上带的「几日几点」 ----------

def stamp(sim_time: Any, *, day_length: float = DAY_LENGTH_SECONDS) -> str:
    """模拟时间 → 「Day 3 14:05」（进提示词、记忆、待办的写法）。认不得返回 ""。"""
    try:
        t = float(sim_time)
    except (TypeError, ValueError):
        return ""
    t += 1e-6  # 浮点误差：15:20 换算回来差一点点，不能显示成 15:19
    h = hour_of_day(t, day_length=day_length)
    return f"Day {day_index(t, day_length=day_length)} {int(h) % 24:02d}:{int((h - int(h)) * 60):02d}"


def dated(text: str, sim_time: Any) -> str:
    """一句记忆前面加上几日几点：「[Day 2 08:30] Bea asked me for water.」。没有时间就原样。"""
    text = str(text or "").strip()
    when = stamp(sim_time) if sim_time not in (None, "") else ""
    return f"[{when}] {text}" if when and text else text


def memory_line(hit: Dict[str, Any]) -> str:
    """一条记忆（Neo4jMemory.search / list 的一项）给大模型看的那一行：带上几日几点。"""
    meta = hit.get("metadata") or {}
    return dated(str(hit.get("text") or ""), meta.get("t"))


def sim_time_of(day: int, hour: float, *, day_length: float = DAY_LENGTH_SECONDS) -> float:
    """第 day 天 hour 点 → 模拟时间（stamp 的反过来）。"""
    absolute_hours = (int(day) - 1) * 24.0 + float(hour) - DAY_HOUR_OFFSET
    return max(0.0, absolute_hours / 24.0 * float(day_length))


# 嘴上说的词 → (时段, 只说这个词时当作几点)。中文的长词在前，免得「半夜」只认出「夜」；「今晚」另算哪天。
_WORDS: Tuple[Tuple[str, str, float], ...] = tuple(
    (rf"\b{w}\b", part, PARTS[part].typical if at is None else at) for w, part, at in (
        ("dawn", "dawn", None), ("morning", "morning", None), ("noon", "noon", None), ("midday", "noon", None),
        ("lunch", "lunch", None), ("afternoon", "afternoon", None), ("evening", "evening", None),
        ("dusk", "dusk", None), ("dinner", "dinner", None), ("supper", "dinner", None),
        ("tonight", "night", 20.0), ("night", "night", None), ("midnight", "midnight", None))
) + (
    ("半夜|午夜", "midnight", 0.0), ("凌晨", "small_hours", 3.0), ("黎明|清晨|天亮时", "dawn", 6.0),
    ("早上|早晨|上午|[今明]早", "morning", 9.0), ("午饭", "lunch", 12.5), ("晚饭", "dinner", 19.0), ("中午|正午", "noon", 12.0), ("下午", "afternoon", 15.0),
    ("黄昏", "dusk", 17.5), ("傍晚", "evening", 18.0), ("晚上|[今明]晚|夜里|夜晚", "night", 20.0))
# 跟钟点一起说时，这个词管到几点（「晚上8点」「今晚12点」比 night 宽，「中午11点半」也算中午）
_WORD_SPANS = {"night": (18.0, 6.0), "noon": (11.0, 14.0), "lunch": (11.0, 15.0), "dusk": (16.0, 20.0),
               "evening": (16.0, 24.0), "dinner": (17.0, 23.0), "small_hours": (0.0, 6.0)}

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_numbers(s: str) -> str:
    """钟点、天数、小时数前面的中文数字换成阿拉伯数字：「三点」→「3点」，「第十二天」→「第12天」。「早一点」不是钟点。"""
    import re

    def num(m: Any) -> str:
        w = m.group(0)
        if "十" not in w:
            return "".join(str(_CN_DIGITS[c]) for c in w)
        tens, ones = w.split("十", 1)
        return str(_CN_DIGITS.get(tens, 1) * 10 + _CN_DIGITS.get(ones, 0))

    return re.sub(r"(?<!(?<![今明])[早晚](?=一点))(?<![快慢有差](?=一点))(?:[一二两三四五六七八九]?十[一二三四五六七八九]?|[零一二两三四五六七八九])"
                  r"(?=\s*(?:点|时|分|天|日|个?半?小时|个?半?钟头))", num, s)


_EN_HOURS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_EN_TEENS = {w: i for i, w in enumerate(
    "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), 10)}
_EN_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}


def en_clock(s: str) -> str:
    """英文单词写的钟点换成数字（s 是小写的）：「seven thirty」「half past seven」→「7点30分」，「at eight」→「at 8」。
    写成「7点30分」而不是「7:30」：上午还是下午要看上下文，带冒号的 03:30 是凌晨。
    「two bowls」「bring me one tomorrow」「at one point」不是钟点，不换。"""
    import re

    hour = "(" + "|".join(_EN_HOURS) + ")"
    ones = "|".join(list(_EN_HOURS)[:9])
    mins = rf"((?:{'|'.join(_EN_TENS)})(?:[\s-]+(?:{ones}))?|{'|'.join(_EN_TEENS)}|(?:oh|o)[\s-]+(?:{ones}))"
    ap = r"(?:\s*(am|pm|a\.m\.|p\.m\.)(?!\w))?"
    begin = r"(?<![\w-])"

    def h_of(w: str) -> int:
        return _EN_HOURS.get(w) or int(w)

    def m_of(w: str) -> int:
        return sum(_EN_TENS.get(x) or _EN_TEENS.get(x) or _EN_HOURS.get(x, 0) for x in re.split(r"[\s-]+", w))

    def clock(h: int, m: int, half: Optional[str]) -> str:
        return f"{h}:{m:02d}{half.replace('.', '')}" if half else f"{h}点{m}分"

    def past(x: Any) -> str:  # half past seven / a quarter to eight / twenty past 7
        m = {"half": 30, "quarter": 15}.get(x.group(1)) or m_of(x.group(1))
        h = h_of(x.group(3))
        if not 1 <= h <= 12:
            return x.group(0)
        if x.group(2) in ("to", "til", "till"):
            h, m = (h - 1) or 12, 60 - m
        return clock(h, m, x.group(4))

    s = s.replace("’", "'")
    any_hour = rf"({'|'.join(_EN_HOURS)}|\d{{1,2}}(?![\d:]))"
    s = re.sub(rf"{begin}(?<!from )(?<!between )(?:a\s+)?(half|quarter|twenty[\s-]+five|twenty|ten|five)(?:\s+minutes)?\s+"
               rf"(past|to|till?)\s+{any_hour}(?![\w-]){ap}",
               lambda x: x.group(0) if x.group(1) == "half" and x.group(2) != "past" else past(x), s)
    s = re.sub(rf"{begin}{hour}[\s-]+{mins}(?![\w-])(?!\s+(?:cash|notes?|coins?|hours?|minutes?|days?)\b){ap}",
               lambda x: clock(h_of(x.group(1)), m_of(x.group(2)), x.group(3)), s)
    # 整点：单独一个词、跟着 o'clock / am，或者在 at / by 这些词后面而且后面不是一样东西（「at one point」）
    day = r"(?:tonight|tomorrow|today|(?:in\s+the|this)\s+(?:morning|afternoon|evening)|at\s+night)\b"
    end = rf"(?=\s*(?:$|[,.;!?，。；！？-]|{day}|on\s+day\b|(?:sharp|then|please|and|or|to|until|till|at\s+the\s+latest)\b))"
    s = re.sub(rf"{begin}{hour}(?=\s*(?:o'?clock\b|(?:am|pm)\b|[ap]\.m\.))", lambda x: str(h_of(x.group(1))), s)
    s = re.sub(rf"\b(between|from)\s+{hour}\s+(and|to|until|till)\s+{hour}{end}",
               lambda x: f"{x.group(1)} {h_of(x.group(2))} {x.group(3)} {h_of(x.group(4))}", s)
    s = re.sub(rf"\b(?<!one )(at|by|before|after|until|till|than)\s+{hour}{end}",
               lambda x: f"{x.group(1)} {h_of(x.group(2))}", s)
    return re.sub(rf"(^\s*|[,.;!?]\s*){hour}(?=\s*$|\s+{day})", lambda x: x.group(1) + str(h_of(x.group(2))), s) \
        if re.fullmatch(rf"\s*{hour}\s*", s) or re.search(day, s) else s


def clock_digits(s: str) -> str:
    """话里用字写的钟点都换成数字，中文英文都认（s 是小写的）。"""
    return en_clock(cn_numbers(s))


def _span_from_now(s: str) -> Optional[float]:
    """「in 2 hours」「两个半小时后」「半小时后」「20分钟后」→ 几小时；不是这种说法返回 None。"""
    import re

    m = re.search(r"\bin\s+(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?|min|mins|minutes?)\b", s)
    if m:
        return float(m.group(1)) / (60.0 if m.group(2).startswith("m") else 1.0)
    m = re.search(r"(\d+(?:\.\d+)?)?\s*个?(半)?个?(小时|钟头|分钟)\s*(?:之后|以后|后)", s)
    if m and (m.group(1) or m.group(2)):
        n = float(m.group(1) or 0) + (0.5 if m.group(2) else 0.0)
        return n / 60.0 if m.group(3) == "分钟" else n
    return None


def repeats(s: str) -> bool:
    """「每天早上」「every morning」：一再重复的，不是一个时刻（同一句里另说了哪天的不算）。"""
    import re

    return bool(re.search(r"每[天日早晚]|\bevery\s+(day|morning|noon|afternoon|evening|night)\b", s)
                and not re.search(r"[今明][天早晚]|后天|第\s*\S+\s*[天日]|\b(today|tonight|tomorrow|day\s*\d+)\b", s))


class Said(NamedTuple):
    """嘴上说的时间里各样说了什么（没说的是 None / ""）。"""
    day: Optional[int] = None      # 第几天
    hour: Optional[float] = None   # 几点（说到后半夜的可以过 24）
    part: str = ""                 # 哪个时段（_WORDS）
    typical: Optional[float] = None  # 只说时段时当作几点
    ahead: Optional[float] = None  # 从现在起几小时后
    vague: bool = False            # 钟点没说上午还是下午（「七点半」；「07:30」是说清了的）


def read_when(text: Any, now: float, *, day_length: float = DAY_LENGTH_SECONDS) -> Optional[Said]:
    """读出话里的哪天、几点、哪个时段；一样都没有、或是一再重复的，返回 None。"""
    import re

    s = str(text or "").strip().lower()
    if not s or repeats(s):
        return None
    s = clock_digits(s)
    ahead = _span_from_now(s)
    if ahead is not None:
        return Said(ahead=ahead)
    today = day_index(now, day_length=day_length)
    hour_now = hour_of_day(now, day_length=day_length)
    day: Optional[int] = None
    m = re.search(r"\bday\s*(\d+)\b|第\s*(\d+)\s*[天日]", s)
    if m:
        day = int(m.group(1) or m.group(2))
    elif "day after tomorrow" in s or "后天" in s:
        day = today + (3 if "大后天" in s else 2)
    elif re.search(r"tomorrow|明[天早晚]", s):
        day = today + 1
    elif re.search(r"\btoday\b|\btonight\b|\bthis (morning|afternoon|evening)\b|今[天早晚]", s):
        day = today
    rest = re.sub(r"\bday\s*\d+\b|第\s*\d+\s*[天日]", " ", s)
    part, typical = next(((p, h) for word, p, h in _WORDS if re.search(word, rest)), ("", None))
    hour: Optional[float] = None
    vague = False
    # re.A：汉字不算 \w，「下午3点」的 3 前面才有词边界
    clock = r"(\d{1,2})(?:[:：](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.|o'?clock|[点时](?:\s*(半|\d{1,2}(?=\s*分)))?)?"
    # 哪个数是钟点：带 : / am / 点的；「at 8」；「8 tonight」「9 tomorrow」；整句就一个数。「2 stews at 8」里的 2 不是
    m = next((x for x in re.finditer(rf"\b{clock}", rest, re.A) if x.group(2) or x.group(3)), None) \
        or re.search(rf"\bat\s+{clock}", rest, re.A) \
        or re.search(rf"\b{clock}(?=\s+(?:tonight|tomorrow|today|(?:in\s+the|this)\s+(?:morning|afternoon|evening))\b)", rest, re.A) \
        or re.fullmatch(rf"\s*{clock}\s*", rest, re.A)
    if m:
        h, mins = int(m.group(1)), int(m.group(2) or 0)
        if m.group(4):
            mins = 30 if m.group(4) == "半" else int(m.group(4))
        ap = (m.group(3) or "").replace(".", "")
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
        elif part and ap not in ("am", "pm") and h <= 12:  # 几点是上午还是下午，看说的是哪个时段
            span = _WORD_SPANS.get(part) or PARTS[part]
            h = next((x for x in (h, (h + 12) % 24) if in_span(x, span)), h)
        elif not part and ap not in ("am", "pm") and not m.group(2) and 1 <= h < 6 <= hour_now:
            h += 12  # 光说「3 点」「at 5」是下午；要后半夜的会说「凌晨」「am」「03:00」（现在就是后半夜的除外）
        vague = not part and not ap.startswith(("am", "pm")) and not m.group(2) and 1 <= h < 12
        if 0 <= h <= 24 and 0 <= mins < 60:
            hour = (h % 24) + mins / 60.0
            # 「今晚12点」「明晚1点」：那天夜里过了午夜，算到第二天凌晨（现在就是凌晨时，「今晚1点」是眼下这一夜）
            if part == "night" and day is not None and hour < 6 and not (day == today and hour_now < 6):
                hour += 24.0
    if hour is None and day is None and not part:
        return None
    return Said(day, hour, part, typical, vague=vague)


def parse_when(text: Any, now: float, *, day_length: float = DAY_LENGTH_SECONDS) -> Optional[float]:
    """嘴上说的时间 → 模拟时间：「day 3 14:00」「Day 3 at 2pm」「14:00」「3pm」「tomorrow morning」「tonight」
    「in 2 hours」「noon」「明天下午3点」「今晚八点半」「两小时后」。没说哪天：今天还没到那个钟点就是今天，过了就是明天
    （没说上午下午的「七点半」，早上的过了先看今晚的）。
    说了时段又说钟点的，钟点按时段认（「下午3点」是 15 点）；光说「3点」是下午。认不得返回 None；「每天早上」不是一个时刻，也是 None。"""
    if isinstance(text, (int, float)) and text:
        return float(text)
    got = read_when(text, now, day_length=day_length)
    if got is None:
        return None
    if got.ahead is not None:
        return float(now) + got.ahead * day_length / 24.0
    today = day_index(now, day_length=day_length)
    hour = got.hour if got.hour is not None else got.typical
    if hour is None:
        hour = 9.0 if got.day != today else hour_of_day(now, day_length=day_length)
    if got.day is None:
        t = sim_time_of(today, hour, day_length=day_length)
        if t <= float(now) < t + day_length / 2.0 and got.vague and hour < 12:  # 上午 10 点说「七点半见」：是今晚，不是明早
            t += day_length / 2.0
        return t if t > float(now) else t + day_length
    return sim_time_of(got.day, hour, day_length=day_length)


def until_text(target: float, now: Optional[float], *, day_length: float = DAY_LENGTH_SECONDS) -> str:
    """离那个时刻还有多久 / 过了多久：「in 40 min」「in 3 h」「2 h ago」。"""
    if now is None:
        return ""
    hours = (float(target) - float(now)) / (day_length / 24.0)
    ahead = hours >= 0
    hours = abs(hours)
    span = f"{int(round(hours * 60))} min" if hours < 1 else (f"{hours:.0f} h" if hours < 24 else f"{hours / 24:.0f} d")
    return f"in {span}" if ahead else f"{span} ago"
