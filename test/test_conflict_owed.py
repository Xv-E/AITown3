"""东西被人拿走，亏了多少按"让他的事难了多少"记（conflicts.harm → 双方的关系档案 took_needed）。
在 Neo4j 测试库上跑（lab_star_room 世界），拿东西走真的动作和游戏循环。
后面一段：亏了人的自己想到补救，没有哪条规则写着要还。"""

from __future__ import annotations

import pytest

from test_purpose import loop, town  # noqa: F401
from test_star_room import bp  # noqa: F401

LAMP = {"goal": "Collect item", "target_entity": "kind:lantern"}


def _put(world, name, at):
    world.run_query("MATCH (l:Location {name: $l}) CREATE (:Item {name: $n, item_kind: 'lantern', portable: true, value: 3})"
                    "-[:LOCATED_AT]->(l)", n=name, l=at)
    world.run_query("MATCH (p:Person {name: 'Nora'}), (i:Item {name: $n}) MERGE (p)-[k:KNOWS]->(i) "
                    "SET k.loc = $l, k.holder = null, k.t = 1.0", n=name, l=at)


def _scene(lp, *others):
    """Nora 要一盏灯，Tess 跟她在一处；others：别处还有的灯 {名字: 地方}。"""
    from agent_profile import AgentProfile

    w = lp.world
    here = lp.get_agent_state("Nora").agent.location
    w.run_query("MATCH (p:Person {name: 'Tess'})-[r:LOCATED_AT]->() DELETE r WITH p "
                "MATCH (l:Location {name: $l}) MERGE (p)-[:LOCATED_AT]->(l)", l=here)
    w.run_query("MATCH (p:Person {name: 'Nora'}), (l:Location) MERGE (p)-[:KNOWS]->(l)")
    _put(w, "Lantern1", here)
    lp.add_agent(AgentProfile.from_world(w, "Tess"), force_mock=True)
    nora = lp.get_agent_state("Nora")
    nora.last_goal, nora.last_decision_at = dict(LAMP), -1.0
    nora.current_plan, nora.plan_index = [("pick_up", ["Nora", "Lantern1", here])], 0
    return here


def _take(lp, item):
    from registry import get_registry

    tess = lp.get_agent_state("Tess")
    ok, why = get_registry().execute(lp.world, "pick_up", c="Tess", i=item, l=tess.agent.location)
    assert ok, why
    lp._note_items_taken("Tess", "pick_up", [item])
    lp._flush_conflicts()


def _account(world, a, b, role):
    rows = world.run_query("MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) RETURN properties(r) AS p", a=a, b=b)
    return (rows[0]["p"] if rows else {}).get(f"h__took_needed__{role}", 0)


def _both(world):
    return _account(world, "Nora", "Tess", "to_me"), _account(world, "Tess", "Nora", "by_me")


def test_the_only_one_taken_is_owed_in_full_by_both_accounts(loop):  # noqa: F811
    _scene(loop)
    _take(loop, "Lantern1")
    assert _both(loop.world) == (1.0, 1.0)


def test_with_another_right_there_nothing_is_owed(loop):  # noqa: F811
    here = _scene(loop)
    _put(loop.world, "Lantern2", here)
    _take(loop, "Lantern1")
    assert _both(loop.world) == (0, 0)
    assert loop.conflicts, "she still has to plan again"


def test_with_another_further_off_a_little_is_owed(loop):  # noqa: F811
    here = _scene(loop)
    far = loop.world.run_query("MATCH (:Location {name: $l})-[:ADJACENT_TO]->(x) RETURN x.name AS x ORDER BY x LIMIT 1", l=here)
    _put(loop.world, "Lantern2", far[0]["x"])
    _take(loop, "Lantern1")
    mine, hers = _both(loop.world)
    assert 0 < mine == hers < 0.2


def test_only_what_she_knows_of_counts(loop):  # noqa: F811
    """旁边屋里还有一盏，她不知道：对她来说就是没了。"""
    here = _scene(loop)
    _put(loop.world, "Lantern2", loop.world.run_query(
        "MATCH (:Location {name: $l})-[:ADJACENT_TO]->(x) RETURN x.name AS x ORDER BY x LIMIT 1", l=here)[0]["x"])
    loop.world.run_query("MATCH (:Person {name: 'Nora'})-[k:KNOWS]->(:Item {name: 'Lantern2'}) DELETE k")
    _take(loop, "Lantern1")
    assert _both(loop.world) == (1.0, 1.0)


@pytest.mark.parametrize("goal", [{"goal": "Gain information", "target_entity": "Milo"}, {}])
def test_when_it_cannot_be_worked_out_it_counts_as_before(loop, goal):  # noqa: F811
    _scene(loop)
    loop.get_agent_state("Nora").last_goal = goal
    _take(loop, "Lantern1")
    assert _both(loop.world) == (1.0, 1.0)


def test_it_is_worked_out_in_the_background(loop):  # noqa: F811
    _scene(loop)
    loop.plan_workers = 2
    _take(loop, "Lantern1")
    loop._ambition_pool.shutdown(wait=True)
    assert _both(loop.world) == (1.0, 1.0)


# ---------- 还了就清 ----------

def _give(lp, item, to="Nora", action="give"):
    from registry import get_registry

    here = lp.get_agent_state("Tess").agent.location
    args = {"giver": "Tess", "i": item, "receiver": to, "l": here} if action == "give" else {"c": "Tess", "i": item, "l": here}
    ok, why = get_registry().execute(lp.world, action, **args)
    assert ok, why
    lp.sim_time += 10
    lp._note_items_taken("Tess", action, [item])
    lp._flush_conflicts()


def _hold(world, name, kind="lantern"):
    world.run_query("MATCH (t:Person {name: 'Tess'}) CREATE (t)-[:HAS_ITEM]->(:Item {name: $n, item_kind: $k, portable: true, value: 3})",
                    n=name, k=kind)


@pytest.mark.parametrize("what", ["the same one", "another of the kind"])
def test_making_it_good_settles_both_accounts(loop, what):  # noqa: F811
    _scene(loop)
    _take(loop, "Lantern1")
    _hold(loop.world, "Lantern9")
    _give(loop, "Lantern1" if what == "the same one" else "Lantern9")
    assert _both(loop.world) == (0, 0) and loop.conflicts[-1]["owed"] == 0


def test_something_of_no_use_settles_nothing(loop):  # noqa: F811
    _scene(loop)
    _take(loop, "Lantern1")
    _hold(loop.world, "Spoon1", "spoon")
    _give(loop, "Spoon1")
    assert min(_both(loop.world)) == 1.0


def test_giving_it_to_someone_else_settles_nothing(loop):  # noqa: F811
    here = _scene(loop)
    loop.world.run_query("MATCH (p:Person {name: 'Milo'})-[r:LOCATED_AT]->() DELETE r WITH p "
                         "MATCH (l:Location {name: $l}) MERGE (p)-[:LOCATED_AT]->(l)", l=here)
    _take(loop, "Lantern1")
    _give(loop, "Lantern1", to="Milo")
    assert min(_both(loop.world)) == 1.0


def test_what_could_not_be_worked_out_is_settled_by_the_thing_itself(loop):  # noqa: F811
    _scene(loop)
    loop.get_agent_state("Nora").last_goal = {}
    _take(loop, "Lantern1")
    _hold(loop.world, "Lantern9")
    _give(loop, "Lantern9")
    assert min(_both(loop.world)) == 1.0
    _give(loop, "Lantern1")
    assert _both(loop.world) == (0, 0)


def test_only_that_one_is_settled(loop):  # noqa: F811
    """以前还亏过一次：还了这件，那次的还在（照常变淡）。"""
    import dossier

    _scene(loop)
    dossier.record(loop.world, "Nora", "Tess", "took_needed", "to_me", amount=1.0, at=loop.sim_time)
    _take(loop, "Lantern1")
    assert _both(loop.world)[0] == pytest.approx(2.0)
    _give(loop, "Lantern1")
    assert 0.9 < _both(loop.world)[0] <= 1.0


def test_given_back_at_once_in_the_background_it_is_still_settled(loop):  # noqa: F811
    _scene(loop)
    loop.plan_workers = 2
    _take(loop, "Lantern1")
    _give(loop, "Lantern1")
    loop._ambition_pool.shutdown(wait=True)
    assert _both(loop.world) == (0, 0)


def test_a_broken_planner_is_not_taken_for_a_lost_cause(loop, monkeypatch):  # noqa: F811
    """规划器出错：不当成"Nora 再也办不成了"，算说不准，原物还了才清。"""
    import bearing

    broke = {"success": False, "error": "planner error: INTERNAL_ERROR", "plan": []}
    monkeypatch.setattr(bearing, "plan_compiled", lambda *a, **k: broke)
    _scene(loop)
    _take(loop, "Lantern1")
    assert _both(loop.world) == (1.0, 1.0) and "want" not in loop.conflicts[-1]
    _give(loop, "Lantern1")
    assert _both(loop.world) == (0, 0)


# ---------- 自己想到补救 ----------

def _wishes(lp, who="Tess"):
    import todos

    return [t["goal"].get("conditions") for t in todos.load(lp.world, who) if t.get("when_free")]


def _holder(world, item):
    from conflicts import item_holder

    return item_holder(world, item)


def _tess(lp, goal=None):
    """Tess 没有别的事：日程、原来的念头都拿掉。goal：她拿东西时在办的事。"""
    import todos

    lp.world.run_query("MATCH (p:Person {name: 'Tess'}) REMOVE p.routine")
    todos.save(lp.world, "Tess", [])
    st = lp.get_agent_state("Tess")
    st.last_goal = goal or {}
    return st


def test_she_comes_back_and_returns_it_of_her_own_accord(loop):  # noqa: F811
    here = _scene(loop)
    _tess(loop)
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    assert _wishes(loop) == [[{"op": "has_item", "person": "Nora", "item": "Lantern1"}]]
    away = loop.world.run_query("MATCH (:Location {name: $l})-[:ADJACENT_TO]->(x) RETURN x.name AS x ORDER BY x LIMIT 1", l=here)[0]["x"]
    loop.world.run_query("MATCH (p:Person {name: 'Tess'})-[r:LOCATED_AT]->() DELETE r WITH p "
                         "MATCH (l:Location {name: $l}) MERGE (p)-[:LOCATED_AT]->(l)", l=away)
    for _ in range(60):
        loop.tick(5.0, characters=["Tess"], instant=True)
        if _holder(loop.world, "Lantern1") == "Nora":
            break
    loop.tick(5.0, characters=["Tess"], instant=True, auto_plan=False)
    assert _holder(loop.world, "Lantern1") == "Nora"
    assert _both(loop.world) == (0, 0) and _wishes(loop) == []


def test_needing_it_as_much_herself_she_keeps_it(loop):  # noqa: F811
    _scene(loop)
    _tess(loop, dict(LAMP))
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    assert _wishes(loop) == [] and _both(loop.world) == (1.0, 1.0)


def test_with_one_to_spare_she_gives_one(loop):  # noqa: F811
    _scene(loop)
    _tess(loop, {"goal": "Collect item", "target_entity": "Lantern1"})
    _hold(loop.world, "Lantern9")
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    assert _wishes(loop) == [[{"op": "has_item", "person": "Nora", "item": "kind:lantern", "count": 1}]]


def test_a_little_bother_is_not_worth_a_trip(loop):  # noqa: F811
    here = _scene(loop)
    _tess(loop)
    _put(loop.world, "Lantern2", loop.world.run_query(
        "MATCH (:Location {name: $l})-[:ADJACENT_TO]->(x) RETURN x.name AS x ORDER BY x LIMIT 1", l=here)[0]["x"])
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    assert _both(loop.world)[0] > 0 and _wishes(loop) == []


def test_it_waits_while_there_is_something_pressing(loop):  # noqa: F811
    import intents
    from goal_feasibility import assess_goal

    _scene(loop)
    _tess(loop)
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    assess = lambda g: assess_goal(loop.world, "Tess", g)  # noqa: E731
    assert intents.resume(loop.world, "Tess", assess, now=1.0, free=False)[0] is None
    assert intents.resume(loop.world, "Tess", assess, now=1.0)[0] is not None


def test_a_promise_comes_first(loop):  # noqa: F811
    import todos

    _scene(loop)
    tess = _tess(loop)
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    asked = []
    loop._resume_intent = lambda state, *, free=True: asked.append(free)
    loop._decide_one(tess, instant=True, include_player=False)
    assert todos.add(loop.world, "Tess", "Milo", "bread", now=1.0)
    tess.current_plan, tess.pending_action, tess.status = None, None, "idle"
    tess.decision_cooldown_until, tess.sim_busy_until = 0.0, 0.0
    loop.sim_time += 500
    from triggers import Trigger

    loop._push_triggers(tess, [Trigger("event", "idle", "nothing to do", 0.9, loop.sim_time)])
    got = loop._decide_one(tess, instant=True, include_player=False)
    assert asked == [True, False], got


def test_making_it_good_another_way_takes_it_off_her_mind(loop):  # noqa: F811
    _scene(loop)
    _tess(loop)
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    _hold(loop.world, "Lantern9")
    _give(loop, "Lantern9")
    loop._flush_conflicts()
    assert _both(loop.world) == (0, 0) and _wishes(loop) == []


def test_the_player_is_left_to_decide(loop):  # noqa: F811
    _scene(loop)
    _tess(loop)
    loop._is_player = lambda state: state.agent.name == "Tess"
    _take(loop, "Lantern1")
    loop._flush_conflicts()
    assert _wishes(loop) == []


# ---------- 误了期限也是亏 ----------

def _promised(lp, due):
    """Nora 说好 due 之前弄到一盏灯；她在办的就是这件。返回清单上的 key。"""
    import todos
    import when

    t = todos.add_self_task(lp.world, "Nora", dict(LAMP), now=lp.sim_time, extra=dict(when.by_time(due, lp.sim_time), own=True))
    k = todos.key(t)
    lp.get_agent_state("Nora").last_goal = dict(LAMP, todo_key=k)
    return k


def _slow(monkeypatch, there):
    """拿别处的那盏要 there 这么久，本来那盏 1。"""
    import action_timing

    monkeypatch.setattr(action_timing, "plan_seconds",
                        lambda w, who, plan, outline=None, near=(): 1.0 if any("Lantern1" in a for _, a in plan) else there)


def _other_one(lp, here):
    _put(lp.world, "Lantern2", lp.world.run_query(
        "MATCH (:Location {name: $l})-[:ADJACENT_TO]->(x) RETURN x.name AS x ORDER BY x LIMIT 1", l=here)[0]["x"])


@pytest.mark.parametrize("due, low, high", [(100.0, 0.0, 0.2), (15.0, 0.45, 0.55), (None, 0.0, 0.2)])
def test_being_made_late_is_owed_by_how_late(loop, monkeypatch, due, low, high):  # noqa: F811
    """另一盏多走几步就有：来得及只亏一点，误了 25（失约的一半）就亏一半，没有期限的只看步数。"""
    here = _scene(loop)
    _other_one(loop, here)
    start = loop.sim_time
    if due is not None:
        _promised(loop, start + due)
    _slow(monkeypatch, 40.0)
    _take(loop, "Lantern1")
    mine, hers = _both(loop.world)
    assert low < mine == hers < high


def test_late_anyway_is_not_blamed_on_her(loop, monkeypatch):  # noqa: F811
    here = _scene(loop)
    _other_one(loop, here)
    loop.sim_time += 100
    _promised(loop, loop.sim_time - 60)
    _slow(monkeypatch, 40.0)
    _take(loop, "Lantern1")
    assert 0 < _both(loop.world)[0] < 0.2


def test_a_step_on_the_way_has_the_time_of_what_it_is_for(loop):  # noqa: F811
    import todos
    from conflicts import due_of

    _scene(loop)
    k = _promised(loop, 80.0)
    step = todos.add_self_task(loop.world, "Nora", {"goal": "Go to location", "target_entity": "Attic"}, now=0.0,
                               extra={"parent_todo": k})
    assert due_of(loop.world, "Nora", {"todo_key": todos.key(step)}) == (80.0, k)
    assert due_of(loop.world, "Nora", dict(LAMP)) == (None, "")


@pytest.mark.parametrize("back_in_time", [True, False])
def test_given_back_too_late_does_not_make_up_for_the_time(loop, back_in_time):  # noqa: F811
    _scene(loop)
    _promised(loop, loop.sim_time + 40)
    _take(loop, "Lantern1")
    assert _both(loop.world) == (1.0, 1.0)
    loop.sim_time += 0 if back_in_time else 50
    here = loop.get_agent_state("Tess").agent.location
    _give(loop, "Lantern1", action="drop")
    loop.world.run_query("MATCH (:Person {name: 'Nora'})-[k:KNOWS]->(:Item {name: 'Lantern1'}) SET k.loc = $l, k.holder = null", l=here)
    loop._note_items_taken("Tess", "drop", ["Lantern1"])
    left = loop.conflicts[-1]["owed"]
    assert left == 0 if back_in_time else 0.3 < left < 0.6
