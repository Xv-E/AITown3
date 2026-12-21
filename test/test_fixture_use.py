"""用一个固定的东西（水龙头）= 从它那儿取一份来用：不会卡在"拿不起来"，也不会因此记下一件永远做不成的打算。
不连 Neo4j。"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest


@pytest.fixture
def base():
    import content

    return content.use_packs(["base"])


class Yard:
    """院里一个水龙头（固定）、一把椅子（固定、不是采集点）、一瓶水；Ada 的打算存在 props 里。"""

    ITEMS = {"WaterTap": ("water_tap", False), "Chair": ("chair", False), "Water": ("water", True)}

    def __init__(self):
        self.props = {}

    def list_entities(self, label):
        return list(self.ITEMS) if label == "Item" else ["Ada"] if label == "Person" else []

    def run_query(self, q, **k):
        n = k.get("n")
        if "RETURN 1 AS x" in q:  # 有没有这个名字（goal_feasibility._entity_exists）
            label = q.split("(n:", 1)[1].split(" ", 1)[0]
            return [{"x": 1}] if n in self.list_entities(label) else []
        if "RETURN coalesce(i.portable, true) AS portable" in q:
            return [{"portable": self.ITEMS[n][1]}] if n in self.ITEMS else []
        if "RETURN toLower(coalesce(i.item_kind, '')) AS k" in q:
            return [{"k": self.ITEMS[n][0]}] if n in self.ITEMS else []
        if "RETURN p.intents AS v" in q:
            return [{"v": self.props.get(n)}]
        if "SET p.intents = $v" in q:
            self.props[n] = k["v"]
        return []


def test_using_a_tap_means_using_what_it_gives(base):
    from goal_feasibility import sanitize_goal_target

    assert sanitize_goal_target(Yard(), "Ada", "Use item", "WaterTap") == ("kind:water", None)
    # 拿得起来的东西照旧
    assert sanitize_goal_target(Yard(), "Ada", "Use item", "Water") == ("Water", None)


def test_using_a_fixture_that_gives_nothing_is_a_bad_target(base):
    from goal_feasibility import sanitize_goal_target

    target, err = sanitize_goal_target(Yard(), "Ada", "Use item", "Chair")
    assert target is None and "fixed in place" in err


def test_a_finished_plan_clears_the_same_stuck_intent(base):
    """跑出来的毛病：大模型说"用水龙头"，记成了"还做不成"；她后来打水喝了，那条还一直挂在提示词里。"""
    import intents
    from game_loop import GameLoop

    w = Yard()
    intents.park(w, "Ada", {"goal": "Use item", "target_entity": "kind:water"}, missing="no water", now=0)
    intents.park(w, "Ada", {"goal": "Go to location", "target_entity": "Lab"}, missing="no way in", now=0)
    state = NS(agent=NS(name="Ada"), last_goal={"goal": "Use item", "target_entity": "WaterTap", "reason": "thirsty"})
    GameLoop._drop_done_intent(NS(world=w), state)
    assert [i["goal_data"]["target_entity"] for i in intents.load(w, "Ada")] == ["Lab"]
