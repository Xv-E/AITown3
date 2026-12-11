"""职业只写在乎什么，怎么做由规划器从现有动作里找（不依赖 Neo4j）：homestead 快照 + 真实规划器。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("actions", "planner", "agent", "test"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from compiler import PlanningConfig, Snapshot, compile_pddl  # noqa: E402
from content import use_packs  # noqa: E402
from test_pddl_compiler import _item, _solve  # noqa: E402


def _homestead(**extra) -> Snapshot:
    use_packs(["homestead"])
    snap = Snapshot()
    snap.objects.update(
        Yard=("Location", {}),
        House=("Location", {}),
        Fields=("Location", {}),
        Ada=("Person", {"hp": 100}),
        Stockpile=_item("stockpile"),
        Hearth=_item("kitchen_hearth"),
        Kale1=_item("kale"),
        Kale2=_item("kale"),
        Plot1=_item("plot", needs_care=True),
        **{k: v[0] for k, v in extra.items()},
    )
    snap.edges["ADJACENT_TO"] = {("Yard", "House"), ("House", "Yard"), ("Yard", "Fields"), ("Fields", "Yard")}
    snap.location.update(Ada="Yard", Stockpile="Yard", Hearth="House", Kale1="Yard", Kale2="Yard", Plot1="Fields",
                         **{k: v[1] for k, v in extra.items()})
    return snap


def test_a_cook_who_wants_a_meal_in_the_stockpile_cooks_one_and_sets_it_down():
    goal = [{"op": "item_at", "entity": "kind:meal", "location": "Yard"}]
    _, plan = _solve(compile_pddl(_homestead(), "Ada", goal, config=PlanningConfig()))
    names = [a for a, _ in plan]
    assert "craft_kale_stew" in names, plan
    assert names[-1] == "drop" and plan[-1][1][-1] == "Yard", plan


def test_a_farmer_who_wants_the_plots_tended_walks_out_and_tends_them():
    goal = [{"op": "prop_eq", "entity": "Plot1", "prop": "needs_care", "value": False}]
    _, plan = _solve(compile_pddl(_homestead(), "Ada", goal, config=PlanningConfig()))
    assert plan == [("move", ["Ada", "Yard", "Fields"]), ("tend", ["Ada", "Plot1", "Fields"])], plan


def test_a_woodcutter_who_wants_firewood_splits_a_log():
    snap = _homestead(Log1=(_item("log"), "Yard"), Block=(_item("chopping_block"), "Yard"))
    goal = [{"op": "item_at", "entity": "kind:firewood", "location": "Yard"}]
    _, plan = _solve(compile_pddl(snap, "Ada", goal, config=PlanningConfig()))
    names = [a for a, _ in plan]
    assert "craft_split_log" in names and names[-1] == "drop", plan
