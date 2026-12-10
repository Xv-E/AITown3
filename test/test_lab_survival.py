"""lab_survival（worlds/lab_survival.json）：开了生存数值的 lab。Ada 一开局又渴又饿，
规则决策下她自己去院子的水龙头接一壶水喝掉，再去屋里从箱子里拿一罐豆子吃掉。要 Neo4j（会清空并重建库）。"""

from __future__ import annotations


def _run_until(loop, state, done, hours: float, step: float = 0.5) -> bool:
    from routine import DAY_LENGTH_SECONDS

    end = loop.sim_time + hours * DAY_LENGTH_SECONDS / 24.0
    while loop.sim_time < end:
        loop.tick(step, auto_plan=True)
        if done():
            return True
    return False


def _hydration(world) -> float:
    return float(world.run_query("MATCH (p:Person {name: 'Ada'}) RETURN p.hydration AS h")[0]["h"] or 0)


def test_ada_drinks_from_the_tap_and_eats_beans_from_the_chest(world):
    from agent_profile import AgentProfile
    from director import build_from_blueprint, load_world
    from game_loop import GameLoop

    bp = load_world("lab_survival")
    assert bp.survival
    build_from_blueprint(world, bp, clear=True)
    loop = GameLoop(world, verbose=False, plan_workers=1)  # 决策在拍里算完，时间才对得上
    loop.force_mock = True
    loop.add_agent(AgentProfile.from_world(world, "Ada"), force_mock=True)
    state = loop.get_agent_state("Ada")
    start = _hydration(world)
    assert start < 35, "she starts thirsty"

    def drank() -> bool:
        return any(getattr(h, "action", None) == "use_item" or "use_item" in str(h) for h in state.history) \
            and _hydration(world) > start + 20

    assert _run_until(loop, state, drank, hours=8), [str(h)[:120] for h in state.history]
    lines = [str(h) for h in state.history]
    assert any("gather_draw_water" in ln for ln in lines), lines
    satiety = float(world.run_query("MATCH (p:Person {name: 'Ada'}) RETURN p.satiety AS s")[0]["s"] or 0)

    def ate() -> bool:
        now = world.run_query("MATCH (p:Person {name: 'Ada'}) RETURN p.satiety AS s")[0]["s"] or 0
        return float(now) > satiety + 20

    assert _run_until(loop, state, ate, hours=8), [str(h)[:120] for h in state.history]
    lines = [str(h) for h in state.history]
    assert any("take_out" in ln for ln in lines), lines
    left = world.run_query("MATCH (:Item {name: 'Chest'})-[:CONTAINS]->(i:Item) RETURN i.name AS n")
    assert len(left) == 1, "one tin eaten, one still in the chest"
