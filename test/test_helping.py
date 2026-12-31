"""帮了多大的忙（agent/helping.py，算法在 planner/owing.py）：没有刚才那件事，他的事会难多少。
在 Neo4j 测试库上跑（lab_star_room 世界），动作走游戏循环的 _complete_pending。"""

from __future__ import annotations

import pytest

import free_help
import todos
from test_conflict_owed import LAMP, _hold, _put, _scene, _take
from test_purpose import loop, town  # noqa: F401
from test_star_room import bp  # noqa: F401


def _helped(world, a="Nora", b="Tess", role="to_me"):
    rows = world.run_query("MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) RETURN properties(r) AS p", a=a, b=b)
    return (rows[0]["p"] if rows else {}).get(f"h__helped__{role}", 0)


def _do(lp, who, action, args):
    from game_loop import PendingAction

    st = lp.get_agent_state(who)
    st.pending_action = PendingAction(name=action, args=args, started_at=lp.sim_time, duration=0.0, completes_at=lp.sim_time)
    got = lp._complete_pending(st)
    assert got["success"], got
    lp._flush_conflicts()


def _give(lp, item, by="Tess", to="Nora"):
    _do(lp, by, "give", [by, item, to, lp.get_agent_state(by).agent.location])


@pytest.fixture
def room(loop):  # noqa: F811
    """Nora 要一盏灯，哪儿都没有；Tess 在旁边。"""
    _scene(loop)
    loop.world.run_query("MATCH (i:Item {name: 'Lantern1'}) DETACH DELETE i")
    return loop


def test_what_she_could_not_do_without_it_is_help_in_full(room):
    _hold(room.world, "Lantern9")
    _give(room, "Lantern9")
    assert _helped(room.world) == _helped(room.world, "Tess", "Nora", "by_me") == 1.0
    assert free_help.off_price(room.world, "Nora", "Tess", 100, at=room.sim_time) == 50
    assert free_help.off_price(room.world, "Tess", "Nora", 100, at=room.sim_time) == 100, "not the other way round"


def test_sparing_her_a_few_steps_is_little(room):
    here = room.get_agent_state("Nora").agent.location
    _put(room.world, "Lantern2", here)
    _hold(room.world, "Lantern9")
    _give(room, "Lantern9")
    assert 0 < _helped(room.world) < 0.1


def test_what_she_has_no_use_for_is_no_help(room):
    _hold(room.world, "Spoon1", "spoon")
    _give(room, "Spoon1")
    assert _helped(room.world) == 0


@pytest.mark.parametrize("pay", [0, 3])
def test_what_was_paid_for_is_settled(room, pay):
    todos.save(room.world, "Tess", [])
    _hold(room.world, "Lantern9")
    assert todos.add(room.world, "Tess", "Nora", "lantern", now=0.0, pay=pay)
    _give(room, "Lantern9")
    assert _helped(room.world) == (0 if pay else 1.0)


def test_giving_back_what_she_took_is_no_favour(loop):  # noqa: F811
    _scene(loop)
    _take(loop, "Lantern1")
    _give(loop, "Lantern1")
    assert _helped(loop.world) == 0 and loop.conflicts[-1]["owed"] == 0


def test_giving_her_her_own_is_no_favour(room):
    _hold(room.world, "Lantern9")
    room.world.run_query("MATCH (p:Person {name: 'Nora'}), (i:Item {name: 'Lantern9'}) CREATE (p)-[:OWNS]->(i)")
    _give(room, "Lantern9")
    assert _helped(room.world) == 0


@pytest.fixture
def chest(loop, monkeypatch):  # noqa: F811
    """Nora 要的灯在 Tess 旁边一只锁着的箱子里。返回 use(谁, 锁不锁)。"""
    import registry

    w, nora = loop.world, loop.get_agent_state("Nora")
    here = _scene(loop)
    w.run_query("MATCH (l:Location {name: $l}) CREATE (:Item {name: 'Chest', item_kind: 'chest', portable: false, locked: true, "
                "container: true, fuel: 9})-[:LOCATED_AT]->(l)", l=here)
    w.run_query("MATCH (i:Item {name: 'Lantern1'})-[r:LOCATED_AT]->() DELETE r WITH i MATCH (c:Item {name: 'Chest'}) "
                "CREATE (c)-[:CONTAINS]->(i)")
    w.run_query("MATCH (p:Person {name: 'Nora'})-[k:KNOWS]->(i:Item {name: 'Lantern1'}) DELETE k")
    w.run_query("MATCH (p:Person {name: 'Nora'}), (c:Item {name: 'Chest'}) MERGE (p)-[k:KNOWS]->(c) "
                "SET k.loc = $l, k.locked = true, k.t = 1.0", l=here)
    todos.save(w, "Tess", [])
    w.run_query("MATCH (p:Person {name: 'Tess'}) REMOVE p.routine")
    loop.get_agent_state("Tess").last_goal = {}
    nora.last_goal, nora.current_plan = dict(LAMP), [("take_out", ["Nora", "Lantern1", "Chest", here])]
    real = registry.get_registry().execute

    def execute(world, name, **kw):  # 开锁、上锁各世界写法不同：这里只改那一个状态（和一个越用越少的数）
        if name in ("pick_up", "drop") and kw.get("i") == "Chest":
            world.run_query("MATCH (c:Item {name: 'Chest'}) SET c.locked = $v, c.fuel = c.fuel - 1", v=name == "drop")
            return True, "done"
        return real(world, name, **kw)

    monkeypatch.setattr(registry.get_registry(), "execute", execute)

    def use(who, lock):
        nora.last_goal, nora.current_plan, nora.plan_index = dict(LAMP), [("take_out", ["Nora", "Lantern1", "Chest", here])], 0
        _do(loop, who, "drop" if lock else "pick_up", [who, "Chest", here])
        loop._flush_conflicts()

    return use


def _account(world, a, b, kind, role="to_me"):
    rows = world.run_query("MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) RETURN properties(r) AS p", a=a, b=b)
    return (rows[0]["p"] if rows else {}).get(f"h__{kind}__{role}", 0)


def test_nobody_asked_and_it_is_not_a_thing_but_a_lock(loop, chest):  # noqa: F811
    """没人请，也没给谁东西，照样是帮忙。自己锁上再打开不算多帮一次。"""
    w = loop.world
    chest("Tess", True)  # 本来就锁着：没变
    chest("Tess", False)
    first = _helped(w)
    assert first == 1.0
    chest("Tess", True)
    chest("Tess", False)
    assert _helped(w) == pytest.approx(first)


def test_locking_it_is_owed_like_taking_it_and_opening_it_again_settles_it(loop, chest, monkeypatch):  # noqa: F811
    import bearing

    also, mend = [], bearing.mend
    monkeypatch.setattr(bearing, "mend", lambda *a, **k: also.extend(k["also"]) or mend(*a, **k))
    w = loop.world
    w.run_query("MATCH (c:Item {name: 'Chest'}) SET c.locked = false")
    chest("Tess", True)
    c = loop.conflicts[-1]
    assert (c["loser"], c["culprit"], c["item"], c["owed"]) == ("Nora", "Tess", "Chest", 1.0)
    assert _account(w, "Nora", "Tess", "set_back") == _account(w, "Tess", "Nora", "set_back", "by_me") == 1.0
    assert _account(w, "Nora", "Tess", "took_needed") == 0
    assert free_help.off_price(w, "Tess", "Nora", 100, at=loop.sim_time) == 50, "she has something to make up for"
    assert also == [[{"op": "prop_eq", "entity": "Chest", "label": "Item", "prop": "locked", "value": False}]], \
        "opening it again is one of the ways to make up for it"
    chest("Tess", False)
    assert c["owed"] == 0 and _account(w, "Nora", "Tess", "set_back") == 0
    assert _helped(w) == 0, "putting it right is no favour"


def test_her_own_chest_is_hers_to_lock(loop, chest):  # noqa: F811
    w = loop.world
    w.run_query("MATCH (c:Item {name: 'Chest'}), (p:Person {name: 'Tess'}) SET c.locked = false CREATE (p)-[:OWNS]->(c)")
    chest("Tess", True)
    assert not loop.conflicts and _account(w, "Nora", "Tess", "set_back") == 0


def test_using_some_of_it_is_no_harm(loop, chest):  # noqa: F811
    loop.world.run_query("MATCH (c:Item {name: 'Chest'}) SET c.locked = false")
    chest("Tess", False)
    assert not loop.conflicts


def test_what_is_taken_counts_even_if_she_had_not_started_on_it(loop):  # noqa: F811
    """她清单上要的，手上还没开始办：以前只看手上的计划，不算。替她拿的不算害她。"""
    here = _scene(loop)
    w, nora = loop.world, loop.get_agent_state("Nora")
    nora.last_goal, nora.current_plan = {}, None
    assert todos.add_self_task(w, "Nora", dict(LAMP), now=0.0, extra={"own": True})
    _do(loop, "Tess", "pick_up", ["Tess", "Lantern1", here])
    loop._flush_conflicts()
    assert _account(w, "Nora", "Tess", "took_needed") == 1.0 and loop.conflicts[-1]["owed"] == 1.0


def test_taking_it_for_her_is_not_taking_it_from_her(loop):  # noqa: F811
    here = _scene(loop)
    w, nora = loop.world, loop.get_agent_state("Nora")
    nora.last_goal, nora.current_plan = {}, None
    todos.save(w, "Tess", [])
    assert todos.add_self_task(w, "Nora", dict(LAMP), now=0.0, extra={"own": True})
    assert todos.add(w, "Tess", "Nora", "lantern", now=0.0)
    _do(loop, "Tess", "pick_up", ["Tess", "Lantern1", here])
    loop._flush_conflicts()
    assert not loop.conflicts and _account(w, "Nora", "Tess", "took_needed") == 0


def test_being_locked_out_is_an_excuse_told_as_it_was():
    import talk_raw
    import talk_tags

    m = {"act": "excuse", "by": "Nora", "to": "Milo", "about": "Chest", "who": "Tess", "how": "Chest is locked now"}
    assert talk_tags.line_of(m, 0.0) == "Tess got in my way: Chest is locked now."
    assert "taken by" not in talk_raw.text_of(m, 0.0)


def _send_away(lp, who="Nora"):
    here = lp.get_agent_state(who).agent.location
    away = lp.world.run_query("MATCH (:Location {name: $l})-[:ADJACENT_TO]->(x) RETURN x.name AS x ORDER BY x LIMIT 1", l=here)[0]["x"]
    lp.world.run_query("MATCH (p:Person {name: $p})-[r:LOCATED_AT]->() DELETE r WITH p MATCH (l:Location {name: $l}) "
                       "CREATE (p)-[:LOCATED_AT]->(l)", p=who, l=away)
    return here


@pytest.mark.parametrize("asked, pay", [(False, 0), (True, 0), (True, 3)])
def test_who_was_not_there_knows_only_if_she_asked_for_it(room, monkeypatch, asked, pay):
    """Nora 在别处等门开：是她托 Tess 的才知道是谁开的；付了钱的两清。"""
    import contract_types
    import helping

    w, here = room.world, _send_away(room)
    w.run_query("MATCH (l:Location {name: $l}) CREATE (:Item {name: 'Chest', item_kind: 'chest', portable: false, locked: true})"
                "-[:LOCATED_AT]->(l)", l=here)
    opened = [{"op": "prop_eq", "entity": "Chest", "label": "Item", "prop": "locked", "value": False}]
    nora = room.get_agent_state("Nora")
    nora.last_goal, nora.current_plan = {"goal": "Achieve", "conditions": opened}, [("wait", ["Nora"])]
    todos.save(w, "Tess", [])
    if asked:
        assert todos.add_task(w, "Tess", "Nora", {"goal": "Achieve", "conditions": opened}, now=0.0,
                              extra={"pay": pay} if pay else None)
    pre = helping.look(w, "Tess")
    w.run_query("MATCH (c:Item {name: 'Chest'}) SET c.locked = false")
    room._note_help(room.get_agent_state("Tess"), "use", ["Chest"], (here, pre))
    assert _helped(w) == (1.0 if asked and not pay else 0)
    assert contract_types.own_duty(w, "Tess", "Nora") is False


def test_only_those_whose_business_it_is_are_looked_at(room, monkeypatch):
    """从改变的东西反过来找：没人的事提到它，就一次计划也不排。"""
    import helping

    asked = []
    monkeypatch.setattr(helping, "weigh", lambda w, h, now: (asked.append(h.to) or 0.0, {}))
    _hold(room.world, "Spoon1", "spoon")
    _give(room, "Spoon1")
    assert asked == []
    _hold(room.world, "Lantern9")
    _give(room, "Lantern9")
    assert asked == ["Nora"]
