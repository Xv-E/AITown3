"""日程上的每一段是一份长期约定（:Contract {kind: 'arrangement'}）；Person.routine 是它的只读镜像。
不连 Neo4j：用班的测试里的假世界（人身上的 routine / todos）加 fake_contracts。"""

from __future__ import annotations

import json

from fake_contracts import contracts_of
from test_shifts import World, at, world  # noqa: F401

WORK = {"start": 8, "end": 17, "location": "Tavern", "activity": "run the tavern", "action": "work", "for": "Mara",
        "pay": 5}
SLEEP = {"start": 21, "end": 6, "location": "Home", "action": "sleep"}


def _arrangements(w):
    return [(c["from"], c["to"], c["status"]) for c in contracts_of(w) if c["kind"] == "arrangement"]


def test_a_routine_becomes_arrangements_the_first_time_it_is_used(world):  # noqa: F811
    import arrangements

    world.routines["Ada"] = json.dumps([WORK, SLEEP])
    got = arrangements.of(world, "Ada")
    assert [a["location"] for a in got] == ["Tavern", "Home"]  # 日程的先后
    assert _arrangements(world) == [("Mara", "Ada", "open"), ("", "Ada", "open")]
    assert arrangements.is_hard(got[0]) and not arrangements.is_hard(got[1])  # 给人干活是硬约定，睡觉是她自己的
    assert arrangements.employers_of(world, "Ada") == ["Mara"]
    assert arrangements.of(world, "Ada") == got  # 第二次不再重记
    assert len(_arrangements(world)) == 2


def test_the_routine_is_a_mirror_of_what_is_still_open(world):  # noqa: F811
    import arrangements
    from routine import parse_routine

    world.routines["Ada"] = json.dumps([WORK, SLEEP])
    work, sleep = arrangements.of(world, "Ada")
    arrangements.end(world, "Ada", [work], by="Mara", now=at(9))
    assert json.loads(world.routines["Ada"]) == [SLEEP]
    assert [s.location for s in parse_routine(world.routines["Ada"])] == ["Home"]
    assert _arrangements(world) == [("Mara", "Ada", "ended"), ("", "Ada", "open")]
    # 结束了的约定还在（谁结束的、什么时候），镜像里没有它；之后也不会照镜像重记
    assert arrangements.of(world, "Ada") == [dict(sleep, status="open")]
    world.routines["Ada"] = json.dumps([WORK, SLEEP])  # 有人直接改了镜像：约定说了算，下次一变就照约定重写
    arrangements.mirror(world, "Ada")
    assert json.loads(world.routines["Ada"]) == [SLEEP]


def test_a_new_arrangement_lands_in_the_routine(world):  # noqa: F811
    import arrangements

    world.routines["Ada"] = json.dumps([SLEEP])
    a = arrangements.add(world, "Ada", dict(WORK, extra="ignored"), since=at(10))
    assert "extra" not in a and a["for"] == "Mara" and a["pay"] == 5
    assert json.loads(world.routines["Ada"]) == [SLEEP, WORK]
    assert arrangements.workers_of(world, "Mara") == ["Ada"]
    assert arrangements.add(world, "Ada", {"start": 8, "end": 9}) is None  # 没地点：不是一段日程


def test_a_rewritten_routine_from_the_world_file_is_followed(world):  # noqa: F811
    import arrangements

    world.routines["Ada"] = json.dumps([WORK, SLEEP])
    arrangements.of(world, "Ada")
    later = [SLEEP, {"start": 9, "end": 12, "location": "Market", "activity": "sell eggs"}]
    arrangements.sync_from(world, "Ada", later, now=at(6, day=1))
    assert json.loads(world.routines["Ada"]) == later
    assert _arrangements(world) == [("Mara", "Ada", "ended"), ("", "Ada", "open"), ("", "Ada", "open")]
    assert arrangements.workers_of(world, "Mara") == []


def test_ending_work_ends_the_arrangement(world):  # noqa: F811
    import todos

    world.routines["Ada"] = json.dumps([WORK, SLEEP])
    info, why_not = todos.end_arrangement(world, "Ada", "Mara", now=at(12))
    assert why_not == "" and info["fired"] is False and info["work"] == "run the tavern at Tavern"
    assert _arrangements(world) == [("Mara", "Ada", "ended"), ("", "Ada", "open")]
    assert json.loads(world.routines["Ada"]) == [SLEEP]
    # 长期约定不在她的待办清单上，也不在雇主的「别人欠你的」里
    assert todos.lines(world, "Ada", now=at(12)) == []
    assert todos.owed_lines(world, "Mara", now=at(12)) == []
