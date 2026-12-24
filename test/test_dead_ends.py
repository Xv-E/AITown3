"""同一件办不成的事别选个没完：参数写重了要认得出，规划时就核对做不做得成，连着失败几回先放下。
场景来自 lab_star_room 的一次运行（Milo 卖钥匙、Tess 找星室）。要 Neo4j（会清空并重建测试库）。"""

from __future__ import annotations

import pytest


def test_the_thing_named_twice_counts_once():
    from goal_terms import normalize_goal

    want = ("Perform action", "sell", ["silver_key", "Keeper"])
    assert normalize_goal("sell", "silver_key", ["silver_key", "Keeper"]) == want
    assert normalize_goal("sell", "silver_key", ["Keeper"]) == want


def test_a_failed_goal_with_args_is_left_out(monkeypatch):
    """排除用的键和记失败用的键是同一种（以前少了参数那一截，带参数的目标永远排除不掉）。"""
    import goal_feasibility as gf

    goal = {"goal": "Perform action", "target_entity": "sell", "args": ["SilverKey", "Keeper"]}
    monkeypatch.setattr(gf, "assess_goal", lambda w, c, g, engines=None: gf.FeasibilityResult(
        ok=True, goal_data=dict(g), plan=[("sell", [])]))
    assert gf.pick_best_feasible(None, "Milo", [goal]) is not None
    assert gf.pick_best_feasible(None, "Milo", [goal], exclude_goals=[gf.goal_key(goal)]) is None
    other = dict(goal, args=["SilverKey", "Hanna"])
    assert gf.pick_best_feasible(None, "Milo", [other], exclude_goals=[gf.goal_key(goal)]) is not None


@pytest.fixture
def town(neo4j_world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(neo4j_world, load_world("lab_star_room"), clear=True)
    return neo4j_world


def _put(w, who, place):
    w.run_query("MATCH (p:Person {name: $p})-[r:LOCATED_AT]->() DELETE r", p=who)
    w.run_query("MATCH (p:Person {name: $p}), (l:Location {name: $l}) MERGE (p)-[:LOCATED_AT]->(l)", p=who, l=place)


def _sell(w, who, *args):
    from goal_planner import _plan_perform_action

    return _plan_perform_action(w, who, {"target_entity": "sell", "args": list(args)})


def test_sell_is_checked_before_it_is_planned(town):
    _put(town, "Milo", "Quay")
    _put(town, "Hanna", "Quay")
    _put(town, "Keeper", "Farm")
    assert "Keeper is not here" in _sell(town, "Milo", "SilverKey", "Keeper").error
    _put(town, "Keeper", "Quay")
    assert "doesn't trade" in _sell(town, "Milo", "silver_key", "Keeper").error
    assert "not holding" in _sell(town, "Hanna", "SilverKey", "Milo").error
    # 缺了哪样要说得出来
    assert "buyer" in _sell(town, "Milo", "SilverKey").error


def test_sell_goes_through_however_it_is_written(town):
    _put(town, "Milo", "Quay")
    _put(town, "Hanna", "Quay")
    town.run_query("MATCH (:Person)-[h:HAS_ITEM|OWNS]->(i:Item {name: 'SilverKey'}) DELETE h")
    town.run_query("MATCH (p:Person {name: 'Hanna'}), (i:Item {name: 'SilverKey'}) MERGE (p)-[:HAS_ITEM]->(i) MERGE (p)-[:OWNS]->(i)")
    want = [("sell", ["Hanna", "SilverKey", "Milo", "Quay"])]
    for args in (["SilverKey", "Milo"], ["silver_key", "Milo"], ["kind:silver_key", "Milo"],
                 ["SilverKey", "Hanna", "Milo"], ["SilverKey", "Hanna", "Milo", "Quay"]):
        res = _sell(town, "Hanna", *args)
        assert res.success and res.plan == want, (args, res.error, res.plan)


@pytest.fixture
def mind(town):
    """(loop, who → (state, decide))：decide(目标) 代替大模型做一次决定。"""
    from agent_profile import AgentProfile
    from game_loop import GameLoop

    lp = GameLoop(town, verbose=False, plan_workers=1)
    lp.force_mock = False

    def of(who):
        agent = AgentProfile.from_world(town, who)
        lp.add_agent(agent, force_mock=False)
        state = lp.get_agent_state(who)

        def decide(goal):
            agent.generate_candidate_goals = lambda **_: [dict(goal)]
            state.current_plan = None
            state.pending_triggers.clear()
            lp.sim_time += 5
            lp._decide_and_plan(state)
            return state

        return state, decide

    return lp, of


SELL = {"goal": "Perform action", "target_entity": "sell", "args": ["SilverKey", "Keeper"], "reason": "profit"}


def test_a_hopeless_goal_is_left_after_a_few_tries(town, mind):
    import game_loop
    import todos

    lp, of = mind
    _put(town, "Milo", "Quay")
    _put(town, "Keeper", "Farm")
    state, decide = of("Milo")
    told = []
    for _ in range(game_loop.DEAD_END_LIMIT):
        decide(SELL)
        told.append([t.kind for t in state.pending_triggers])
        assert not any(n == "sell" for n, _ in state.current_plan or [])
    assert "dead_end" in told[-1] and not any("dead_end" in t for t in told[:-1])
    mine = [t for t in todos.load(town, "Milo") if todos.is_own(t)]
    assert mine and all(t.get("aside") for t in mine)

    # 又选了它：不接，也不再催她
    decide(SELL)
    assert state.left_alone and not [t for t in state.pending_triggers if t.kind in ("dead_end", "intent_stuck")]
    assert all(t.get("aside") for t in todos.load(town, "Milo") if todos.is_own(t))

    # 换种写法还是同一件；别的事照样能选
    assert lp._resting(state, dict(SELL, args=["silver_key", "Milo", "Keeper", "Quay"]))
    assert not lp._resting(state, dict(SELL, args=["SilverKey", "Hanna"]))

    # 情况变了（手上的东西不一样了）、或者过够了时候：可以再试
    town.run_query("MATCH (p:Person {name: 'Milo'}), (i:Item {name: 'BronzeSphere'}) MERGE (p)-[:HAS_ITEM]->(i)")
    assert not lp._resting(state, SELL)
    town.run_query("MATCH (:Person {name: 'Milo'})-[h:HAS_ITEM]->(:Item {name: 'BronzeSphere'}) DELETE h")
    assert lp._resting(state, SELL)
    lp.sim_time += game_loop.DEAD_END_REST
    assert not lp._resting(state, SELL)


def test_choosing_the_stuck_to_do_again_takes_a_step_towards_it(town, mind):
    """Tess 站在书房，一遍遍选 "去星室"：第二回就替她走一步现成的线索，不再只是问。"""
    import knowledge
    import todos

    lp, of = mind
    _put(town, "Tess", "Study")
    knowledge.observe(town, "Tess", "Study", places=True)
    state, decide = of("Tess")
    decide({"goal": "Go to location", "target_entity": "StarRoom", "reason": "find it"})
    assert [t for t in state.pending_triggers if t.kind == "intent_stuck"]
    decide({"goal": todos.DO_TODO, "args": ["1"], "reason": "find it"})
    assert state.current_plan and state.current_plan[0][0] != "wait", state.current_plan
    assert not [t for t in state.pending_triggers if t.kind == "intent_stuck"]


def test_waiting_does_not_wipe_what_just_failed(town, mind):
    lp, of = mind
    state, _ = of("Milo")
    state.tried_goal_keys, state.tried_goal_at = ["x"], {"x": lp.sim_time}
    state.last_goal = {"goal": "Go to location", "target_entity": state.agent.location}
    state.current_plan, state.plan_index = [("wait", ["Milo"])], 0
    for _ in range(80):
        lp.tick()
        if state.current_plan is None:
            break
    assert state.tried_goal_keys == ["x"]


def test_once_the_only_key_is_sold_milo_is_done_with_it(town):
    """真的库里走一遍：Milo 卖掉唯一的银钥匙，不再列在他卖的东西里，也不想着补货。"""
    import rulebook

    def shop():
        return [w for w in rulebook.want(town, "Milo") if w.get("source") == "shop"]

    def sells():
        return town.run_query("MATCH (p:Person {name: 'Milo'}) RETURN p.sells AS s")[0]["s"]

    rulebook.after(town, "rest", {"c": "Milo"}, at=1.0)
    assert sells() == ["silver_key"] and not shop()
    town.run_query("MATCH (:Person)-[h:HAS_ITEM|OWNS]->(i:Item {name: 'SilverKey'}) DELETE h")
    town.run_query("MATCH (p:Person {name: 'Nora'}), (i:Item {name: 'SilverKey'}) MERGE (p)-[:HAS_ITEM]->(i) MERGE (p)-[:OWNS]->(i)")
    assert not shop()
    rulebook.after(town, "rest", {"c": "Nora"}, at=2.0)  # 谁做完一件事都会过一遍
    assert sells() == [] and not shop()
