"""一步是为了什么（agent/purpose.py）：要的已经有了、为的那件事不用办了，就不接着做；看不出为了什么的照旧。
在 Neo4j 测试库上跑（lab_star_room 世界）。"""

from __future__ import annotations

import pytest

from test_star_room import bp  # noqa: F401

STAR = {"goal": "Go to location", "target_entity": "StarRoom"}


@pytest.fixture
def town(world, bp):  # noqa: F811
    from director import build_from_blueprint

    build_from_blueprint(world, bp, clear=True)
    return world


def _stuck_on(world, who, door):
    import intents

    intents.park(world, who, STAR, missing="shut", now=1, gaps=[{"kind": "locked", "what": f"{door} (Here–There)"}])


def _knows_door(world, who, door, locked):
    world.run_query("MATCH (p:Person {name: $p}), (d:Item {name: $d}) MERGE (p)-[r:KNOWS]->(d) SET r.locked = $l",
                    p=who, d=door, l=locked)


def _goals(world, who):
    import todos

    return [t["goal"].get("target_entity") for t in todos.load(world, who)]


def _hand(world, item, to):
    world.run_query("MATCH (i:Item {name: $i}) OPTIONAL MATCH ()-[r:HAS_ITEM|LOCATED_AT]-(i) DELETE r "
                    "WITH DISTINCT i MATCH (p:Person {name: $p}) MERGE (p)-[:HAS_ITEM]->(i)", i=item, p=to)


@pytest.mark.parametrize("door, wish", [
    ("LibraryDoor", {"goal": "Collect item", "target_entity": "BrassKey"}),
    ("LampDoor", {"goal": "Interact with", "target_entity": "OldWinch", "interact_action": "turn"})])
def test_once_she_knows_the_door_is_open_what_was_to_open_it_is_dropped(town, door, wish):
    """跑出来的：别人早把门开了，她还在满地图找那把钥匙。钥匙、绞盘都一样。"""
    import deps
    import intents

    _knows_door(town, "Nora", door, True)
    _stuck_on(town, "Nora", door)
    intents.ensure(town, "Nora", wish, now=2)
    assert not deps.sweep(town, "Nora")["dropped"]
    town.run_query("MATCH (d:Item {name: $d}) SET d.locked = false", d=door)
    assert not deps.sweep(town, "Nora")["dropped"], "it is open, but she hasn't seen that"
    _knows_door(town, "Nora", door, False)
    assert len(deps.sweep(town, "Nora")["dropped"]) == 1 and _goals(town, "Nora") == ["StarRoom"]


def test_what_it_was_for_is_given_up_so_is_the_step(town):
    import deps
    import intents
    import todos

    _knows_door(town, "Nora", "LibraryDoor", True)
    _stuck_on(town, "Nora", "LibraryDoor")
    intents.ensure(town, "Nora", {"goal": "Collect item", "target_entity": "BrassKey"}, now=2)
    todos.close(town, "Nora", next(todos.key(t) for t in todos.load(town, "Nora") if t["goal"]["goal"] == STAR["goal"]))
    deps.sweep(town, "Nora")
    assert _goals(town, "Nora") == []


def test_a_wish_for_its_own_sake_stays(town):
    import deps
    import intents

    _knows_door(town, "Nora", "LibraryDoor", True)
    intents.ensure(town, "Nora", {"goal": "Collect item", "target_entity": "BrassKey"}, now=1)  # 还没有哪件事卡在门上
    _stuck_on(town, "Nora", "LibraryDoor")
    intents.ensure(town, "Nora", {"goal": "Collect item", "target_entity": "SilverKey"}, now=2)  # 开的不是这扇
    _knows_door(town, "Nora", "LibraryDoor", False)
    assert not deps.sweep(town, "Nora")["dropped"] and len(_goals(town, "Nora")) == 3


@pytest.fixture
def loop(town):
    from agent_profile import AgentProfile
    from game_loop import GameLoop

    lp = GameLoop(town, verbose=False, plan_workers=1)
    lp.add_agent(AgentProfile.from_world(town, "Nora"), force_mock=True)
    return lp


@pytest.mark.parametrize("item, kind", [("BronzeSphere", "bronze_sphere"), ("SmugglersMap", None)])
@pytest.mark.parametrize("when", ["waiting to start", "about to speak"])
def test_what_came_on_the_way_is_not_asked_for_again(loop, item, kind, when):
    """跑出来的：她去要青铜球，路上人家已经给了，走到跟前还是要了一遍。"""
    import asking
    import intents
    import todos

    w = loop.world
    kind = kind or w.run_query("MATCH (i:Item {name: $i}) RETURN i.item_kind AS k", i=item)[0]["k"]
    st = loop.get_agent_state("Nora")
    goal = {"goal": "Achieve", "conditions": [{"op": "has_item", "person": "@self", "item": f"kind:{kind}"}]}
    st.last_goal = dict(goal, todo_key=intents.ensure(w, "Nora", goal, now=1))
    st.current_plan, st.plan_index = [("talk", ["Nora", "Keeper", st.agent.location])], 0
    asking.set_topic(w, "Nora", "Keeper", "get me it", now=1, ask="[]", kind=kind)
    assert not loop._goal_came_through(st)
    if when == "about to speak":
        assert loop._start_next_step(st) and st.pending_action
    _hand(w, item, "Nora")
    talked = []
    loop._execute_plan_step = lambda *a: talked.append(a)
    loop._complete_pending(st) if st.pending_action else loop._start_next_step(st)
    assert not talked and st.current_plan is None and st.pending_action is None
    assert asking.topic_of(w, "Nora") is None and not todos.load(w, "Nora")


def test_one_more_means_one_more(town):
    import purpose

    _hand(town, "BronzeSphere", "Nora")
    goal = {"goal": "Achieve", "conditions": [{"op": "has_item", "person": "@self", "item": "kind:bronze_sphere"}]}
    assert not purpose.reached(town, "Nora", goal, purpose.had(town, "Nora", goal))
    assert purpose.reached(town, "Nora", goal, [0])


def test_a_favour_is_not_turned_round(town):
    """跑出来的：Nora 来打听怎么开那扇门，却记成了 Tess 托 Nora 去弄钥匙。"""
    from inner_life import register_favor

    _knows_door(town, "Nora", "LibraryDoor", True)
    _stuck_on(town, "Nora", "LibraryDoor")
    assert register_favor(town, "Tess", "Nora", {"item": "brass_key", "why": "it opens the library"}) is None
    assert register_favor(town, "Tess", "Nora", {"item": "bronze_sphere", "why": "a present"})
    assert register_favor(town, "Nora", "Tess", {"item": "brass_key", "why": "I need it"})
