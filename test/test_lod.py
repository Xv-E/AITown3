"""远近分级（agent/lod.py）：只模拟玩家附近的人，远处的人时间停住。碰 Neo4j：会清空测试库。"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _default_hops(monkeypatch):
    """用默认步数测，不受玩家自己 .env 里的设置影响。"""
    monkeypatch.setenv("AITOWN3_ACTIVE_HOPS", "6")


def _road(world):
    """一条路 L0—L1—…—L12：玩家在 L0，Near 在 L2，Far 在 L10；都会饿。"""
    world.clear_all()
    world.run_query("UNWIND range(0, 12) AS i CREATE (:Location {name: 'L' + i})")
    world.run_query("UNWIND range(1, 12) AS i MATCH (a:Location {name: 'L' + (i - 1)}), (b:Location {name: 'L' + i}) "
                    "CREATE (a)-[:ADJACENT_TO]->(b), (b)-[:ADJACENT_TO]->(a)")
    for name, at, player in (("Player", "L0", True), ("Near", "L2", False), ("Far", "L10", False)):
        world.run_query("MATCH (l:Location {name: $l}) CREATE (:Person {name: $n, hp: 100, is_player: $pl, "
                        "satiety: 80.0, hydration: 80.0, brain: 'routine'})-[:LOCATED_AT]->(l)",
                        n=name, l=at, pl=player)
    world.run_query("MERGE (m:WorldMeta {name: 'WorldMeta'}) SET m.survival = true")


def test_only_people_near_the_player_are_simulated(neo4j_world, monkeypatch):
    from lod import active_people

    _road(neo4j_world)
    assert active_people(neo4j_world) == {"Player", "Near"}
    monkeypatch.setenv("AITOWN3_ACTIVE_HOPS", "12")
    assert active_people(neo4j_world) == {"Player", "Near", "Far"}
    monkeypatch.setenv("AITOWN3_ACTIVE_HOPS", "off")
    assert active_people(neo4j_world) is None


def test_people_around_the_watched_one_are_simulated_too(neo4j_world):
    from lod import active_people, watch

    _road(neo4j_world)
    try:
        watch("Far")  # 调试时镜头跟着 Far
        assert active_people(neo4j_world) == {"Player", "Near", "Far"}
        watch("Nobody")  # 不在了的人：不影响别人
        assert active_people(neo4j_world) == {"Player", "Near"}
    finally:
        watch("")
    assert active_people(neo4j_world) == {"Player", "Near"}


def test_no_player_means_everyone(neo4j_world):
    from lod import active_people

    _road(neo4j_world)
    neo4j_world.run_query("MATCH (p:Person {name: 'Player'}) SET p.is_player = false")
    assert active_people(neo4j_world) is None


def test_far_away_time_stands_still(neo4j_world):
    from world_simulator import WorldSimulator

    _road(neo4j_world)
    sim = WorldSimulator()
    sim.reset()
    for _ in range(1):
        out = sim.tick(neo4j_world, 30.0, auto_plan=True, force_mock=True)
    names = {a.get("character") for a in out.get("agents") or []}
    assert "Near" in names and "Far" not in names
    sat = {r["n"]: r["s"] for r in neo4j_world.run_query("MATCH (p:Person) RETURN p.name AS n, p.satiety AS s")}
    assert sat["Far"] == pytest.approx(80.0)  # 远处：没饿
    assert sat["Near"] < 80.0  # 附近：照常饿
    # 玩家走过去：Far 接着过
    neo4j_world.run_query("MATCH (p:Person {name: 'Player'})-[r:LOCATED_AT]->() DELETE r WITH p "
                          "MATCH (l:Location {name: 'L9'}) CREATE (p)-[:LOCATED_AT]->(l)")
    sim.tick(neo4j_world, 30.0, auto_plan=True, force_mock=True)
    far = neo4j_world.run_query("MATCH (p:Person {name: 'Far'}) RETURN p.satiety AS s")[0]["s"]
    assert far < 80.0


def test_behind_a_locked_door_is_still_near(neo4j_world):
    from lod import active_people

    _road(neo4j_world)
    neo4j_world.run_query("CREATE (:Location {name: 'Shed'})")
    neo4j_world.run_query("MATCH (a:Location {name: 'L0'}), (b:Location {name: 'Shed'}) "
                          "CREATE (a)-[:LOCKED_ADJACENT_TO]->(b), (b)-[:LOCKED_ADJACENT_TO]->(a)")
    neo4j_world.run_query("MATCH (l:Location {name: 'Shed'}) CREATE (:Person {name: 'Locked', hp: 100})-[:LOCATED_AT]->(l)")
    assert "Locked" in active_people(neo4j_world)
