"""对话里她知道自己会什么、读过什么：在真的 Neo4j 上跑（假世界跑不到 Cypher，查询写错了也看不出来）。

远征 lab：开局她一个菜谱都不会，小屋里有封没读的信。读了以后，问起来她说得出信上写着什么。"""

import pytest

pytest.importorskip("pyswip")


@pytest.fixture
def expedition(world, monkeypatch):
    from director import build_from_blueprint, load_world

    monkeypatch.delenv("AITOWN_CONTENT_PACKS", raising=False)
    build_from_blueprint(world, load_world("lab_expedition"), clear=True)
    return world


def test_she_knows_what_she_has_not_learned_or_read(expedition):
    import dialogue_service as ds

    unknown, unread = ds._learning(expedition, "Ada", "letter")
    assert "craft_pumpkin_pie" in unknown
    assert any(u.startswith("TornLetter") for u in unread)

    brief = ds.surroundings_brief(expedition, "Ada", "letter")
    assert "Recipes you know" not in brief
    assert "You know of TornLetter" in brief and "haven't read it" in brief
    assert "You have read" not in brief


def test_after_reading_she_can_say_what_it_says(expedition):
    import dialogue_service as ds
    from graph_ops import learn_from

    learned = learn_from(expedition, "Ada", "TornLetter")
    assert learned["places"] == ["Ford", "Ruin"]

    brief = ds.surroundings_brief(expedition, "Ada", "the letter")
    assert "You have read TornLetter. All it says:" in brief
    assert "Left grandmother's cookbook at the old ruin" in brief
    assert "From it you learned of: Ford, Ruin" in brief
    assert "You know of TornLetter" not in brief  # 读过了就不再说没读


def test_reading_is_not_a_planning_fact(expedition):
    from compiler import load_snapshot
    from graph_ops import learn_from

    learn_from(expedition, "Ada", "TornLetter")
    assert "READ" not in load_snapshot(expedition).edges
