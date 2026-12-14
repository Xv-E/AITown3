"""两层规划（planner/hierarchy.py）：上层是编译器 schema 去掉"她在哪"、按路程算代价；
借口找缺口（没学会的动作 / 去不了的地方）；下层排除没选中的办法再求一次。用 lab 的快照，不连 Neo4j。"""

from __future__ import annotations

import json

import pytest


STEW = [{"op": "has_item", "person": "Keeper", "item": "kind:stew"}]


# ---------- 接进 goal_planner ----------

# ---------- 计数类目标：上层只迈一步，挑的办法不够就说出来 ----------

@pytest.fixture
def every_pack():
    pytest.importorskip("unified_planning")
    import content

    return content.use_packs(None)


def _village_needing(n, logs=0, tree=0, axe_on_ground=False):
    from test_pddl_compiler import _item, _village

    s = _village()
    s.objects["Site"] = _item("house_site", need_log=n)
    for i in range(3, logs + 1):
        s.objects[f"Log{i}"] = _item("log")
        s.location[f"Log{i}"] = "Forest"
    if tree:
        s.objects["Oak"] = ("Item", {"item_kind": "tree", "portable": False, "logs": tree, "value": 0})
        s.location["Oak"] = "Forest"
    if axe_on_ground:
        s.objects["Axe1"] = _item("axe")
        s.location["Axe1"] = "Forest"
    return s


NEED_NO_LOGS = [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}]


def test_for_a_count_the_upper_level_takes_one_step():
    import hierarchy as h
    from compiler import Snapshot

    snap = Snapshot()
    snap.objects["Site"] = ("Item", {"need_log": 6})
    snap.objects["Kai"] = ("Person", {"coins": 3})
    assert h.one_step(NEED_NO_LOGS, snap, "Kai") == [dict(NEED_NO_LOGS[0], value=5)]
    assert h.one_step([{"op": "prop_gte", "entity": "@self", "prop": "coins", "value": 10}], snap, "Kai")[0]["value"] == 4
    assert h.one_step([{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 5}], snap, "Kai")[0]["value"] == 5


def test_six_logs_are_planned_as_one_by_the_upper_level_and_all_by_the_lower(every_pack):
    import hierarchy as h

    res = h.plan_two_level(_village_needing(6, logs=8), "Kai", NEED_NO_LOGS)
    assert res.success, res.error
    assert [n.split("--n")[0] for n, _ in res.upper].count("use_on--log--site") == 1  # 上层只想一根
    assert [a for a, _ in res.plan].count("use_on") == 6 and len(res.plan) <= 17  # 下层一趟拿完


def test_when_the_picked_way_cant_finish_it_she_is_told_not_rescued(every_pack):
    import hierarchy as h

    # 地上只有两根，另外两根得去砍树；上层只看一步，挑了"捡"
    res = h.plan_two_level(_village_needing(4, tree=3, axe_on_ground=True), "Kai", NEED_NO_LOGS)
    assert not res.success
    # 地上两根就是这个办法能做到的：说出还差多少
    assert [(g.kind, g.what) for g in res.gaps] == [("method", "pick up then use on, enough for 2 of 4")]
    assert "gather_fell_log" in res.excluded  # 排除用的是原名（不是 gather_fell_log--n1 这种档位名）
    assert res.gaps[0].text() == "the way you picked (pick up then use on, enough for 2 of 4) can't get it all done"


def test_plan_mode_hands_it_to_the_agent_instead_of_planning_flat(every_pack, monkeypatch):
    import compiler
    import goal_planner
    import knowledge

    monkeypatch.setitem(every_pack.planning, "hierarchy", "plan")
    monkeypatch.setattr(compiler, "load_snapshot", lambda world: _village_needing(4, tree=3, axe_on_ground=True))
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(omniscient=True))

    class World:
        def run_query(self, q, **k):
            return [{"loc": "Village"}] if "RETURN l.name AS loc" in q else []

    res = goal_planner._plan_compiled(World(), "Kai", NEED_NO_LOGS, {})
    assert not res.success
    assert res.error.startswith("What's missing: the way you picked (pick up then use on, enough for 2 of 4) "
                                "can't get it all done.")
    assert res.gaps == [{"kind": "method", "what": "pick up then use on, enough for 2 of 4"}]
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in res.error)  # 进提示词的话里没有中文的内部报错
