"""物品告警找对人、往对的方向修（不依赖 Neo4j）。

- 柜台快空了的告警（audience: works_at）：世界没写 WORKS_AT 时，日程里这一段正在那儿上班的人也算在岗。
- 「对柜台用点什么」没说方向、柜台又在告警：照告警要的方向（stock 往上），别掏钱再买走一碗。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

import item_scripts  # noqa: E402
import routine  # noqa: E402
from routine import RoutineSlot  # noqa: E402

ALERT = {"item": "Counter", "signal": "urgent", "message": "The stew is nearly gone",
         "wants": {"prop": "stock", "dir": "up"}, "audience": "works_at"}


class _World:
    """只回答「有没有 WORKS_AT」的假世界。"""

    def __init__(self, works_at=()):
        self.works_at = set(works_at)

    def run_query(self, query, **params):
        if "WORKS_AT" in query:
            return [{"loc": params["loc"]}] if (params.get("n"), params.get("loc")) in self.works_at else []
        return []


def _duty(monkeypatch, slot, *, works_at=(), sim_time=100.0, enters_state=False):
    monkeypatch.setattr(item_scripts, "_item_location", lambda world, item: "Diner")
    monkeypatch.setattr(item_scripts, "_slot_enters_state", lambda s: enters_state)
    monkeypatch.setattr(routine, "load_person_routine", lambda world, who: [slot] if slot else [])
    monkeypatch.setattr(routine, "current_slot", lambda slots, t: slots[0] if slots else None)
    return item_scripts.alert_applies_to(_World(works_at), "Ren", ALERT, sim_time=sim_time)


COOK = RoutineSlot(9, 20, "Diner", activity="cook", for_whom="Marta", pay=3)


def test_on_shift_at_the_counters_place_counts_as_working_there(monkeypatch):
    assert _duty(monkeypatch, COOK) is True


def test_shift_somewhere_else_does_not_count(monkeypatch):
    assert _duty(monkeypatch, RoutineSlot(9, 20, "Market", activity="mind the stall")) is False


def test_asleep_there_does_not_count(monkeypatch):
    sleep = RoutineSlot(21, 7, "Diner", action="sleep")
    assert _duty(monkeypatch, sleep, enters_state=True) is False


def test_just_being_there_without_a_job_does_not_count(monkeypatch):
    assert _duty(monkeypatch, RoutineSlot(9, 20, "Diner")) is False


def test_off_shift_does_not_count(monkeypatch):
    assert _duty(monkeypatch, None) is False


def test_works_at_still_counts_as_before(monkeypatch):
    here = RoutineSlot(9, 20, "Diner")
    assert _duty(monkeypatch, here, works_at={("Ren", "Diner")}) is True
    assert _duty(monkeypatch, None, works_at={("Ren", "Diner")}) is True  # 没日程：照旧算
    assert _duty(monkeypatch, COOK, sim_time=None) is False  # 不看时间：只认 WORKS_AT


# ---------- 「对它用点什么」的方向 ----------

def test_alert_wants_is_the_most_urgent_change_for_that_item(monkeypatch):
    monkeypatch.setattr(item_scripts, "active_script_alerts", lambda world: [
        {"item": "Stove", "wants": {"prop": "fuel", "dir": "up"}},
        dict(ALERT),
    ])
    assert item_scripts.alert_wants(None, "Counter") == {"prop": "stock", "dir": "up"}
    assert item_scripts.alert_wants(None, "Pantry") is None


def test_use_item_on_takes_the_alerts_direction_when_it_names_none(monkeypatch):
    import goal_planner

    monkeypatch.setattr(item_scripts, "active_script_alerts", lambda world: [dict(ALERT)])
    got = goal_planner._with_alert_wants(None, "Counter", {"goal": "Use item on", "target_entity": "Counter"})
    assert got["wants"] == {"prop": "stock", "dir": "up"}
    # 自己说了方向的不改
    mine = {"goal": "Use item on", "target_entity": "Counter", "wants": {"prop": "stock", "dir": "down"}}
    assert goal_planner._with_alert_wants(None, "Counter", mine)["wants"]["dir"] == "down"
    # 没在告警：照旧（随便哪件能用的都行，比如掏钱买一碗）
    monkeypatch.setattr(item_scripts, "active_script_alerts", lambda world: [])
    assert "wants" not in goal_planner._with_alert_wants(None, "Counter", {"goal": "Use item on"})


def test_planner_hands_the_direction_to_the_tool_chain(monkeypatch):
    """Marta 那局：LLM 挑了 Use item on -> Counter（没方向），规划器得把 stock↑ 交给工具链。"""
    import goal_planner
    import item_chain

    monkeypatch.setattr(item_scripts, "active_script_alerts", lambda world: [dict(ALERT)])
    seen = {}

    class _View:
        def kind_of(self, name):
            return ""

    def _plan_use_on(view, character, target, *, prefer_kind="", want=None, **kw):
        seen["want"] = want
        return [("use_on", [character, "kind:dish", target, "Diner", "Diner"])], ""

    monkeypatch.setattr(item_chain, "load_world_view", lambda world, viewer=None: _View())
    monkeypatch.setattr(item_chain, "plan_use_on", _plan_use_on)
    monkeypatch.setattr(goal_planner, "_maybe_prepend_heal", lambda world, who, plan: plan)
    res = goal_planner._plan_for_goal_impl(_World(), "Marta", {"goal": "Use item on", "target_entity": "Counter"})
    assert res.success, res.error
    assert seen["want"] == ("stock", "up")


def test_with_stock_up_cash_is_not_a_tool_for_the_counter():
    """真的工具链：钞票让柜台 stock -1，一锅 stew +4。要 stock↑ 时只剩 stew。"""
    from item_chain import ItemInfo, Recipe, WorldView, tool_options

    view = WorldView(
        adjacency={"Diner": []},
        items={
            "Counter": ItemInfo("Counter", "diner_counter", False, "Diner",
                                props={"accepts_from": '["kind:cash", "kind:dish"]', "stock": 1}),
            "Cash_16": ItemInfo("Cash_16", "cash", True, None, holder="Marta"),
            "StewPot": ItemInfo("StewPot", "dish", True, "Diner"),
        },
        recipes=[
            Recipe("Cash_16", "Counter", consumes=False,
                   ops=[{"op": "add_prop", "entity": "@target", "prop": "stock", "delta": -1}]),
            Recipe("StewPot", "Counter", consumes=True,
                   ops=[{"op": "add_prop", "entity": "@target", "prop": "stock", "delta": 4}]),
        ],
    )
    assert "Cash_16" in tool_options(view, "Counter")
    up = tool_options(view, "Counter", want=("stock", "up"))
    assert "Cash_16" not in up and "kind:cash" not in up and "StewPot" in up
