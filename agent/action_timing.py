"""
动作耗时 — 仿真时钟下每个动作占用的 sim seconds，由动作自身声明（内容包 "duration"）。

travel 能力的动作：两个地点都有大地图坐标（map_x / map_y）时，耗时 × 地图距离（至少 1）。
"""

from __future__ import annotations

from typing import Any, Iterable, List, Optional

DEFAULT_DURATION = 1.0


def get_action_duration(
    action_name: str,
    *,
    instant: bool = False,
    args: Optional[List[Any]] = None,
    world: Any = None,
) -> float:
    """返回动作耗时；instant 模式（兼容旧回合）为 0。"""
    if instant:
        return 0.0
    from registry import get_registry

    action = get_registry().get(action_name)
    base = float(getattr(action, "duration", DEFAULT_DURATION) or DEFAULT_DURATION)
    if world is None or not args or getattr(action, "capability", None) != "travel" or len(args) < 3:
        return base
    try:
        from spatial import map_distance

        dist = map_distance(world, str(args[1]), str(args[2]))
    except Exception:
        dist = None
    return base * max(1.0, dist) if dist else base


def step_seconds(duration: float, walk: Any, travel: bool) -> float:
    """一个动作连走路一共多久：赶路的动作就是走路本身；其余的先走到目标旁边再做。"""
    if walk is None:
        return duration
    return max(0.3, walk.seconds) if travel else duration + walk.seconds


def plan_seconds(world: Any, who: str, plan: List[Any], outline: Optional[List[str]] = None,
                 near: Iterable[str] = ()) -> float:
    """这份计划从现在做起，大概要多少模拟秒：各步耗时加上路上的时间，一步接一步从走到的地方算起。
    outline：只排到远处时，到了以后大致还要做的几步，每步按一个普通动作算。吃饭睡觉、等人都没算在内，是最快的情况。
    near：假设就在手边的东西（其实已经被人拿走了），不算走过去的路。"""
    from registry import get_registry
    from spatial import plan_walk

    total, at, steps, here = 0.0, None, list(plan or []), set(near)
    for i, (name, args) in enumerate(steps):
        args = list(args)
        after = [] if here and any(set(map(str, a)) & here for _, a in steps[i + 1:]) else steps[i + 1:]
        walk = None if set(map(str, args)) & here else plan_walk(world, who, name, args, start=at, after=after)
        travel = getattr(get_registry().get(name), "capability", None) == "travel"
        total += step_seconds(get_action_duration(name, args=args, world=world), walk, travel)
        at = walk.dest if walk is not None else at
    return total + DEFAULT_DURATION * len(outline or [])
