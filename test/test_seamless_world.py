"""无缝世界：所有区域在同一张世界格子上；人有坐标，走路要时间，跨区域就是走过去。"""

from __future__ import annotations

import pytest


def _build(world, world_id):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world(world_id), clear=True)
    return world


def _center(terrain, name):
    cells = terrain.cells_of(name)
    return (sum(c[0] for c in cells) / len(cells), sum(c[1] for c in cells) / len(cells))


def _loop(world, *names):
    from agent_profile import AgentProfile
    from game_loop import GameLoop

    loop = GameLoop(world, verbose=False)
    loop.force_mock = True
    for n in names:
        loop.add_agent(AgentProfile.from_world(world, n), force_mock=True)
    return loop


def _finish(loop, state):
    while state.pending_action is not None:
        loop.tick(0.25, auto_plan=False)


# ---------------------------------------------------------------------
# 连通关系以地图为准
# ---------------------------------------------------------------------


def _edges(world, rel="ADJACENT_TO"):
    rows = world.run_query(
        f"MATCH (a:Location)-[:{rel}]-(b:Location) WHERE a.name < b.name RETURN a.name AS a, b.name AS b"
    )
    return {frozenset((r["a"], r["b"])) for r in rows}


def test_npcs_say_a_short_line_when_they_start_something():
    from mutter import action_line

    assert action_line("Ash", "move", ["Ash", "Forest", "BerryGrove"]) in {
        "Off to BerryGrove.", "Right, BerryGrove next.", "Better get to BerryGrove.", "Heading for BerryGrove."}
    for _ in range(10):
        line = action_line("Ash", "pick_up", ["Ash", "Berry2", "BerryGrove"])
        assert "berry" in line or line == "Mine now.", line          # "Berry2" is said as "berry"
        line = action_line("Ash", "attack", ["Ash", "Hale", "TownSquare"])
        assert "Hale" in line or line == "Enough!", line
    assert action_line("Ash", "move", ["Ash", "Forest", "Meadow"], goal="Flee") in {
        "I'm getting out of here!", "Not today!", "Run!"}
    assert action_line("Ash", "talk", ["Ash", "Hale", "TownSquare"]) == "", "they'll talk anyway"
    assert action_line("Ash", "wait", ["Ash"]) == ""


def test_gathering_and_crafting_lines_read_like_speech():
    from mutter import _doing_label

    assert _doing_label("gather_gather_sticks") == "gather dry sticks"
    assert _doing_label("gather_fell_log") == "fell a log", "no tool hint in brackets"
    assert _doing_label("craft_stone_axe") == "make a stone axe"
    assert _doing_label("craft_cook_fish") == "cook fish"


def test_npcs_remember_what_they_already_told_you():
    """之前对话里说过的话进对话 prompt：别每次都从头说一遍。"""
    import dialogue_service
    from game_loop import GameLoop

    class _NoWorld:
        def run_query(self, *a, **k):
            return []

    loop = GameLoop.__new__(GameLoop)
    loop.conversations = [
        {"a": "Rookie", "b": "Pip", "lines": [{"speaker": "Rookie", "text": "Hi"},
                                              {"speaker": "Pip", "text": "I need wood for a fishing rod."}]},
        {"a": "Pip", "b": "Hale", "lines": [{"speaker": "Pip", "text": "Morning, Hale."}]},
    ]
    assert loop.said_to("Pip", "Rookie") == ["I need wood for a fishing rod."]
    old = dialogue_service.EARLIER_LINES
    try:
        dialogue_service.EARLIER_LINES = loop.said_to
        block = dialogue_service.earlier_block("Pip", "Rookie")
        assert "I need wood for a fishing rod." in block and "Don't repeat" in block
        assert "Morning, Hale" not in block, "only what was said to this listener"
    finally:
        dialogue_service.EARLIER_LINES = old



