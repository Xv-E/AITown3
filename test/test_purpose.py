"""一步是为了什么（agent/purpose.py）：要的已经有了、为的那件事不用办了，就不接着做；看不出为了什么的照旧。
在 Neo4j 测试库上跑（lab_star_room 世界）。"""

from __future__ import annotations

import pytest

from test_star_room import bp  # noqa: F401

STAR = {"goal": "Go to location", "target_entity": "StarRoom"}


@pytest.fixture
def town(world, bp):  # noqa: F811
    from director import build_from_blueprint

    import todos

    build_from_blueprint(world, bp, clear=True)
    todos.save(world, "Nora", [])  # 这里的测试自己给她定目标（蓝图里的 aims 见 test_aims.py）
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
    import knowledge

    knowledge.learn_facts(town, "Nora", ["WinchInTheGraveyard"])  # 绞盘拉的是哪扇门，得有人告诉她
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


# ---------- 说到别人时，也按她知道的 ----------

def _put(world, who, place):
    world.run_query("MATCH (p:Person {name: $p}) OPTIONAL MATCH (p)-[r:LOCATED_AT]->() DELETE r "
                    "WITH DISTINCT p MATCH (l:Location {name: $l}) MERGE (p)-[:LOCATED_AT]->(l)", p=who, l=place)


def _has(who, item):
    return {"op": "has_item", "person": who, "item": item}


@pytest.mark.parametrize("item", ["BronzeSphere", "kind:bronze_sphere"])
def test_what_someone_far_away_got_she_only_knows_once_she_sees_it(town, item):
    """Nora 想让 Milo 有那样东西。别人在远处给了 Milo：她没看见，不知道；看见了才算，走开了也还记得。"""
    import knowledge
    import purpose

    goal = {"goal": "Achieve", "conditions": [_has("Milo", item)]}
    _put(town, "Nora", "Quay"), _put(town, "Milo", "Market")
    before = purpose.had(town, "Nora", goal)
    _hand(town, "BronzeSphere", "Milo")
    assert not purpose.reached(town, "Nora", goal, before) and not purpose.believes(town, "Nora", _has("Milo", item))
    _put(town, "Nora", "Market")
    assert purpose.reached(town, "Nora", goal, before)
    knowledge.observe(town, "Nora", "Market", t=5)
    _put(town, "Nora", "Quay")
    assert purpose.reached(town, "Nora", goal, before) and purpose.believes(town, "Nora", _has("Milo", item))


def test_a_wish_for_someone_elses_sake_goes_once_she_sees_they_have_it(town):
    """为了让 Milo 有灯去找图纸：看见 Milo 手上有了，图纸也不用找了；没看见时接着找。"""
    import deps
    import intents
    import todos

    _put(town, "Nora", "Quay"), _put(town, "Milo", "Market")
    intents.park(town, "Nora", {"goal": "Achieve", "conditions": [_has("Milo", "BronzeSphere")]}, missing="no way", now=1,
                 gaps=[{"kind": "need", "what": "SilverKey", "needs": [_has("Nora", "SilverKey")]}])
    intents.ensure(town, "Nora", {"goal": "Collect item", "target_entity": "SilverKey"}, now=2)
    _hand(town, "BronzeSphere", "Milo")
    assert not todos.review(town, "Nora") and not deps.sweep(town, "Nora")["dropped"] and len(todos.load(town, "Nora")) == 2
    _put(town, "Nora", "Market")
    assert len(todos.review(town, "Nora")) == 1
    assert len(deps.sweep(town, "Nora")["dropped"]) == 1 and not todos.load(town, "Nora")


def test_where_someone_is_only_counts_while_she_sees_them(town):
    import purpose

    there = {"op": "person_at", "person": "Milo", "location": "Market"}
    _put(town, "Milo", "Market"), _put(town, "Nora", "Quay")
    assert not purpose.believes(town, "Nora", there)
    _put(town, "Nora", "Market")
    assert purpose.believes(town, "Nora", there)
    town.run_query("MATCH (p:Person {name: 'Nora'}) SET p.knows_all = true")
    _put(town, "Nora", "Quay")
    assert purpose.believes(town, "Nora", there), "someone who knows everything does"


def test_the_plan_does_not_stop_for_what_she_has_not_seen(loop):
    """跑计划时也一样：远处的人拿到了，她照样接着走。"""
    w, st = loop.world, loop.get_agent_state("Nora")
    _put(w, "Nora", "Quay"), _put(w, "Milo", "Market")
    st.last_goal = {"goal": "Achieve", "conditions": [_has("Milo", "BronzeSphere")]}
    st.current_plan, st.plan_index = [("talk", ["Nora", "Milo", "Market"])], 0
    assert not loop._goal_came_through(st)
    _hand(w, "BronzeSphere", "Milo")
    assert not loop._goal_came_through(st)
    _put(w, "Nora", "Market")
    assert loop._goal_came_through(st)


def test_a_condition_that_names_nobody_is_taken_as_it_is(town):
    import purpose

    some = {"op": "count", "kind": "letter", "gte": 1}
    assert purpose.believes(town, "Nora", some) and not purpose.believes(town, "Nora", dict(some, gte=999))
