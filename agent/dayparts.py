"""
一天里的时段：只有这一张表。时钟上显示的（routine.day_phase）、嘴上说的（routine.parse_when）、
任务线用的（quest/spec.TIMES_OF_DAY）、规则问的（rules_core.pl 的 in_part/1，经 rulebook 交过去）都读它。

时段可以重叠（morning 包含 dawn 的后两小时）；时钟上只显示一个，按 CLOCK_ORDER 先到先得。
"""

from __future__ import annotations

from typing import Dict, NamedTuple, Tuple


class Part(NamedTuple):
    start: float
    end: float      # 不含；比 start 小就是跨午夜
    typical: float  # 只说了时段、没说几点时，当作几点


PARTS: Dict[str, Part] = {
    "dawn": Part(5, 8, 6),
    "morning": Part(6, 12, 9),
    "noon": Part(12, 13, 12),
    "lunch": Part(12, 14, 12.5),
    "afternoon": Part(12, 18, 15),
    "day": Part(7, 19, 12),
    "dusk": Part(17, 18.5, 17.5),
    "evening": Part(18, 23, 18),
    "dinner": Part(18.5, 21, 19),
    "night": Part(21, 6, 21),
    "midnight": Part(0, 1, 0),
}

# 时钟上显示哪一个：窄的在前，这几个合起来正好盖满一天
CLOCK_ORDER = ("dawn", "lunch", "dusk", "dinner", "night", "morning", "afternoon")


def in_span(hour: float, span: Tuple[float, ...]) -> bool:
    """hour 在不在 [起, 止) 里；起比止大就是跨午夜。"""
    start, end = span[0], span[1]
    return start <= hour < end if start <= end else hour >= start or hour < end


def in_part(hour: float, name: str) -> bool:
    return in_span(float(hour) % 24, PARTS[name])


def clock_part(hour: float) -> str:
    return next(p for p in CLOCK_ORDER if in_part(hour, p))
