"""lab_star_room（worlds/lab_star_room.json）：读得到线索、开得了门的大地图。
前半不连 Neo4j：线索和钥匙对得上、整张图解得开。后半要 Neo4j（会清空并重建测试库）。"""

from __future__ import annotations

import json
from collections import deque

import pytest

GOAL, START, MADE = "StarRoom", "Quay", "kind:star_lantern"


@pytest.fixture(scope="module")
def bp():
    from director import load_world

    return load_world("lab_star_room")


def _doors(bp):
    return {i.name: i for i in bp.items if i.item_kind == "door"}


def _openers(bp):
    """每扇门靠什么打开：{门: [(要有的工具 或 ""，要在的地方)]}，从物品的效果里看，不管是钥匙还是机关。"""
    out, items = {}, {i.name: i for i in bp.items}

    def opened(ops):
        return [o["entity"] for o in ops or [] if o.get("op") == "set_prop" and o.get("prop") == "locked"]

    tools = [(i.name, i.effects_on) for i in bp.items] + [(MADE, _archetype("star_lantern")["effects_on"])]
    for tool, effects in tools:
        for e in effects or []:
            for d in opened(e.get("ops")):
                out.setdefault(d, []).append((tool, items[e["target"]].located_at))
    for i in bp.items:
        for a in (i.script or {}).get("actions") or []:
            for d in opened(a.get("effects")):
                out.setdefault(d, []).append(("", i.located_at))
    return out


def _archetype(name):
    from content import get_content

    return get_content().archetypes[name]


def _solve(bp, *, without=()):
    """不管信念，只看这张图解不解得开：走得到的地方的东西都拿得到，打得开的就打开，有料有图纸有台子就做星灯。
    返回 (走得到的地方, 开了的门)。without：假装没有这几样东西。"""
    doors, opened, have, reach, ways = _doors(bp), [], {""}, {START}, _openers(bp)
    at = {p.name: p.located_at for p in bp.persons}
    while True:
        before = (len(reach), len(have), len(opened))
        links = [(e.a, e.b) for e in bp.adjacencies if not e.locked]
        links += [(doors[d].located_at, doors[d].connects_to) for d in opened]
        ring = deque(reach)
        while ring:
            a = ring.popleft()
            for b in [y if x == a else x for x, y in links if a in (x, y)]:
                if b not in reach:
                    reach.add(b)
                    ring.append(b)
        have |= {i.name for i in bp.items if i.name not in without and i.item_kind != "door"
                 and (i.located_at in reach or at.get(i.held_by) in reach)}
        if {"StarLens", "LanternFrame", "LampBench", "StarLanternDesign"} <= have:
            have.add(MADE)
        opened += [d for d in doors if d not in opened and any(t in have and p in reach for t, p in ways[d])]
        if before == (len(reach), len(have), len(opened)):
            return reach, opened


def test_the_star_room_can_be_reached_and_not_without_opening_doors(bp):
    reach, opened = _solve(bp)
    assert GOAL in reach and set(opened) == set(_doors(bp))
    assert GOAL not in _solve(bp, without=("StarLens",))[0]
    assert GOAL not in _solve(bp, without=("SilverKey",))[0]


def test_every_clue_leads_somewhere_and_every_door_has_a_clue(bp):
    places, facts = {x.name for x in bp.locations}, {f.name: f for f in bp.facts}
    written = {f for i in bp.items for f in (i.teaches or {}).get("facts", [])}
    for i in bp.items:
        assert set((i.teaches or {}).get("places", [])) <= places, i.name
    assert written <= set(facts)
    told = " ".join(f.text for f in bp.facts if f.name in written or f.known_by)
    assert not [d for d in _doors(bp) if d not in told]


# ---------- 要 Neo4j ----------

@pytest.fixture
def nora(world, bp):
    from director import build_from_blueprint

    import todos

    build_from_blueprint(world, bp, clear=True)
    todos.save(world, "Nora", [])  # 这里的测试自己给她定目标（蓝图里的 aims 见 test_aims.py）
    return world


def test_the_map_keeps_every_way_and_every_lock(nora, bp):
    def pairs(rel):
        return {frozenset((r["a"], r["b"])) for r in nora.run_query(
            f"MATCH (a:Location)-[:{rel}]->(b:Location) RETURN a.name AS a, b.name AS b")}

    assert pairs("ADJACENT_TO") == {frozenset((e.a, e.b)) for e in bp.adjacencies if not e.locked}
    assert pairs("LOCKED_ADJACENT_TO") == {frozenset((e.a, e.b)) for e in bp.adjacencies if e.locked}


def _go(world, place=GOAL):
    from goal_planner import _plan_go_to_location

    return _plan_go_to_location(world, "Nora", place)


def _stand_at_the_gate(world):
    """在庄园大门前；地道的铁栅也见过是锁着的（没见过的门她当它开着，会先绕去那边）。"""
    import knowledge
    from graph_ops import learn_from

    learn_from(world, "Nora", "LastLetter")
    for place in ("Market", "Lane", "Crossroads", "Bridge", "GateRoad", "Cave"):
        knowledge.observe(world, "Nora", place, places=True)
    world.run_query("MATCH (p:Person {name: 'Nora'})-[r:LOCATED_AT]->() MATCH (l:Location {name: 'GateRoad'}) "
                    "DELETE r CREATE (p)-[:LOCATED_AT]->(l)")


def test_at_a_shut_gate_the_notice_comes_first_then_what_it_says(nora):
    import knowledge
    from goal_planner import LOOK
    from graph_ops import learn_from

    _stand_at_the_gate(nora)
    stuck = _go(nora)
    assert not stuck.success
    assert [g["what"] for g in stuck.gaps if g["kind"] == "unread"][0] == "GateNotice"
    learn_from(nora, "Nora", "GateNotice")
    got = _go(nora)
    assert got.success, "the notice says where the iron key is, and what it opens"
    assert "Mill" in [x for _, a in got.plan for x in a]
    knowledge.observe(nora, "Nora", "Mill", places=True)
    got = _go(nora)
    assert got.success and got.engine.endswith(LOOK), "only as far as the other side of the gate"
    assert ("use_on", ["Nora", "IronKey", "EstateGate", "GateRoad", "GateRoad"]) in [(n, list(a)) for n, a in got.plan]
    assert list(got.plan[-1][1]) == ["Nora", "GateRoad", "Courtyard"]


def test_a_door_off_the_way_is_left_alone(nora):
    import knowledge
    from goal_planner import _doors_in_the_way

    _stand_at_the_gate(nora)
    knowledge.observe(nora, "Nora", "Lighthouse", places=True)
    doors = knowledge.door_pairs(nora, "Nora")
    assert [d for d, _, _ in _doors_in_the_way(nora, "Nora", GOAL, doors)] == ["EstateGate", "TunnelGrate"]
    assert [d for d, _, _ in _doors_in_the_way(nora, "Nora", "LampRoom", doors)] == ["LampDoor"]


def test_the_star_lantern_needs_its_drawing_and_opens_the_star_door(nora):
    from registry import get_registry
    from world_interactions import execute_use_on

    nora.run_query("MATCH (p:Person {name: 'Nora'})-[r:LOCATED_AT]->() MATCH (l:Location {name: 'Smithy'}) "
                   "DELETE r CREATE (p)-[:LOCATED_AT]->(l) WITH p MATCH (i:Item) WHERE i.name IN ['StarLens', 'LanternFrame'] "
                   "OPTIONAL MATCH (i)-[x:LOCATED_AT]->() DELETE x CREATE (p)-[:HAS_ITEM]->(i)")
    craft = get_registry().get("craft_star_lantern")
    names = {"Person": "Nora", "Location": "Smithy"}
    free = iter(  # 参数的先后：两样料、台子
        ["StarLens", "LanternFrame", "LampBench"])
    args = {p.name: names.get(p.type) or next(free) for p in craft.parameters}
    ok, why = get_registry().execute(nora, "craft_star_lantern", **args)
    assert not ok and "know how" in why
    nora.run_query("MATCH (p:Person {name: 'Nora'}) SET p.known_actions = $k", k=json.dumps(["craft_star_lantern"]))
    ok, why = get_registry().execute(nora, "craft_star_lantern", **args)
    assert ok, why
    key = nora.run_query("MATCH (:Person {name: 'Nora'})-[:HAS_ITEM]->(i:Item {archetype: 'star_lantern'}) RETURN i.name AS n")[0]["n"]
    nora.run_query("MATCH (p:Person {name: 'Nora'})-[r:LOCATED_AT]->() MATCH (l:Location {name: 'Dome'}) "
                   "DELETE r CREATE (p)-[:LOCATED_AT]->(l)")
    ok, why = execute_use_on(nora, "Nora", key, "StarDoor")
    assert ok, why
    assert nora.run_query("MATCH (:Location {name: 'Dome'})-[r:ADJACENT_TO]->(:Location {name: 'StarRoom'}) RETURN count(r) AS n")[0]["n"] == 1


def _put(world, place):
    world.run_query("MATCH (p:Person {name: 'Nora'})-[r:LOCATED_AT]->() MATCH (l:Location {name: $l}) "
                    "DELETE r CREATE (p)-[:LOCATED_AT]->(l)", l=place)


def test_she_works_a_winch_far_from_the_door_and_knows_it_is_open(nora):
    import knowledge
    from registry import get_registry

    for place in ("Lighthouse", "Chapel", "Graveyard"):
        knowledge.observe(nora, "Nora", place, places=True)
    knowledge.know_places(nora, "Nora", ["LampRoom"])
    _put(nora, "Lighthouse")
    assert not _go(nora, "LampRoom").success, "she has seen the winch, but nobody told her what it hauls"
    knowledge.learn_facts(nora, "Nora", ["WinchInTheGraveyard"])
    got = _go(nora, "LampRoom")
    steps = [(n, list(a)) for n, a in got.plan]
    assert got.success and ("interact", ["Nora", "OldWinch", "turn"]) in steps, steps
    assert steps[-1] == ("move", ["Nora", "Lighthouse", "LampRoom"])
    _put(nora, "Graveyard")
    act = get_registry().get("interact")
    ok, why = get_registry().execute(nora, "interact", **dict(zip([p.name for p in act.parameters], ["Nora", "OldWinch", "turn"])))
    assert ok, why
    assert not knowledge.load_knowledge(nora, "Nora").thinks_locked("LampDoor")
    walk = _go(nora, "LampRoom")
    assert walk.success and {n for n, _ in walk.plan} == {"move"}


def test_a_weight_on_the_pedestal_opens_the_door_beside_it(nora):
    import knowledge

    nora.run_query("MATCH (d:Item) WHERE d.name IN ['EstateGate', 'LibraryDoor', 'TerraceDoor'] SET d.locked = false")
    import spatial

    spatial.sync_adjacency(nora)
    for place in ("Courtyard", "Garden", "Greenhouse", "Library", "Study", "Terrace", "HillPath"):
        knowledge.observe(nora, "Nora", place, places=True)
    knowledge.know_places(nora, "Nora", ["ObservatoryHall"])
    _put(nora, "HillPath")
    assert not _go(nora, "ObservatoryHall").success, "she doesn't know yet what goes in the bowl"
    knowledge.learn_facts(nora, "Nora", ["SphereInTheGreenhouse"])
    steps = [(n, list(a)) for n, a in _go(nora, "ObservatoryHall").plan]
    assert ("use_on", ["Nora", "BronzeSphere", "StonePedestal", "HillPath", "HillPath"]) in steps, steps


# ---------- 有大模型：走哪条路由她自己挑 ----------

@pytest.fixture
def thinking(nora):
    """站在大门前的 Nora，决策由 say(目标) 代替大模型给出。返回 (loop, state, decide)。"""
    from agent_profile import AgentProfile
    from game_loop import GameLoop

    _stand_at_the_gate(nora)
    lp = GameLoop(nora, verbose=False, plan_workers=1)
    lp.force_mock = False
    agent = AgentProfile.from_world(nora, "Nora")
    lp.add_agent(agent, force_mock=False)
    state = lp.get_agent_state("Nora")

    def decide(*goals):
        agent.generate_candidate_goals = lambda **_: [dict(g) for g in goals]
        state.current_plan, state.tried_goal_keys = None, []
        lp._decide_and_plan(state)
        return state

    return lp, state, decide


WISH = {"goal": "Go to location", "target_entity": GOAL, "reason": "Aunt Vera left something there"}


def _steps(state):
    return [(n, list(a)) for n, a in state.current_plan or []]


def test_with_an_llm_a_stuck_goal_only_lists_the_ways_and_takes_none(nora, thinking):
    import todos

    _, state, decide = thinking
    decide(WISH)
    assert {n for n, _ in _steps(state)} <= {"wait"}, "nothing is chosen for her"
    assert [t for t in state.pending_triggers if t.kind == "intent_stuck"]
    [line] = [x for x in todos.lines(nora, "Nora") if GOAL in x]
    assert "Do read GateNotice" in line and "in any order you like" in line


def test_the_way_she_picks_is_the_one_taken_and_the_goal_waits_for_it(nora, thinking):
    import deps
    import intents
    import leads
    import todos

    _, state, decide = thinking
    decide(WISH)
    [it] = intents.load(nora, "Nora")
    ways = [g for g in leads.goals(it["gaps"]) if g["goal"] == "Go to location"]
    assert ways, it["gaps"]
    mine = ways[-1]  # 不是排在最前面的那条
    decide({"goal": mine["goal"], "target_entity": mine["target_entity"], "reason": "I trust my feet more than notices"})
    assert _steps(state)[-1][1][-1] == mine["target_entity"]
    wish = next(t for t in todos.load(nora, "Nora") if (t.get("goal") or {}).get("target_entity") == GOAL)
    assert deps.blocked(wish), "it goes on once that step is done"


def test_picking_the_same_stuck_goal_again_falls_back_to_the_usual_order(nora, thinking):
    _, state, decide = thinking
    decide(WISH)
    decide(WISH)
    assert ("read", ["Nora", "GateNotice", "GateRoad"]) in _steps(state)


def test_naming_a_thing_she_never_heard_of_does_not_find_it(nora):
    from goal_feasibility import assess_goal
    from multi_step_decider import MultiStepDecider

    _stand_at_the_gate(nora)
    key = {"goal": "Collect item", "target_entity": "IronKey"}
    got = assess_goal(nora, "Nora", key)
    assert not got.ok and "you don't know where IronKey is" in str(got.reason)
    decider = MultiStepDecider.__new__(MultiStepDecider)
    decider.world = nora
    listed = decider._format_valid_entities("Nora")
    assert "GateNotice" in listed and "EstateGate" in listed
    assert "IronKey" not in listed and "Winch" not in listed


def test_a_winch_already_turned_is_done_not_stuck(nora):
    from goal_feasibility import is_goal_satisfied

    def done():
        return is_goal_satisfied(nora, "Nora", "Interact with", "OldWinch", interact_action="turn")

    assert not done()
    nora.run_query("MATCH (d:Item {name: 'LampDoor'}) SET d.locked = false")
    assert done()


def test_a_turned_winch_is_done_however_the_wish_was_worded(nora):
    """跑出来的：清单上写的是 "turn the winch"，机关的动作叫 turn，对不上，转完了还一直想再转。"""
    import intents
    from goal_feasibility import assess_goal

    wish = {"goal": "Interact with", "target_entity": "OldWinch", "interact_action": "turn the winch"}
    assert intents.park(nora, "Nora", wish, missing="?", now=1)
    assert not assess_goal(nora, "Nora", wish, skip_plan=True).already_satisfied
    nora.run_query("MATCH (d:Item {name: 'LampDoor'}) SET d.locked = false")
    _, _, said = intents.resume(nora, "Nora", lambda g: assess_goal(nora, "Nora", g), now=2)
    assert [s["outcome"] for s in said] == ["done"] and not intents.load(nora, "Nora")


def test_who_points_to_someone_says_so_when_they_dont_know_where_they_are(nora):
    import leads

    note = leads.answer_note(nora, "Bram", "Nora", leads.node("LibraryDoor"))
    assert "Tess" in note and "you don't know where they are now" in note
    nora.run_query("MATCH (a:Person {name: 'Bram'}) MATCH (b:Person {name: 'Tess'}) "
                   "MERGE (a)-[s:LAST_SAW]->(b) SET s.loc = 'Garden', s.t = 0")
    assert "you last saw them at Garden" in leads.answer_note(nora, "Bram", "Nora", leads.node("LibraryDoor"))


def test_what_she_carries_is_not_handed_over_when_she_only_came_to_ask(nora):
    from goal_planner import _maybe_append_give, plan_for_goal

    nora.run_query("MATCH (p:Person {name: 'Nora'}) MATCH (i:Item {name: 'StarLens'}) OPTIONAL MATCH (i)-[r:LOCATED_AT]->() "
                   "DELETE r MERGE (p)-[:HAS_ITEM]->(i)")
    plan = [("talk", ["Nora", "Keeper", START])]
    assert _maybe_append_give(nora, "Nora", "Keeper", list(plan)) == plan, "a part of something she can make"
    nora.run_query("MATCH (p:Person {name: 'Nora'}) CREATE (p)-[:HAS_ITEM]->(:Item {name: 'Ribbon', item_kind: 'ribbon'})")
    assert _maybe_append_give(nora, "Nora", "Keeper", list(plan)) != plan
    talk = {"goal": "Gain information", "target_entity": "Keeper"}
    for how in ({"source": "llm"}, {"topic": "the way to the StarRoom"}):
        got = plan_for_goal(nora, "Nora", dict(talk, **how))
        assert got.success and [n for n, _ in got.plan] == ["talk"]


def test_waiting_on_someone_is_noted_and_brought_up_after_a_day(nora, thinking):
    import deals
    import deps
    import intents
    from game_loop import WAIT_REMIND_AFTER, waits_on_deal

    lp, state, _ = thinking
    key = intents.ensure(nora, "Nora", WISH, now=0)
    assert waits_on_deal(dict(WISH, todo_key=key), []) and not waits_on_deal(WISH, [])
    deal = {"id": "d1", "type": "deal", "parties": ["Nora", "Bram"], "since": 0.0, "status": deals.OPEN,
            "terms": [{"kind": "goal", "by": "Bram", "for": "Nora", "state": deals.OPEN, "text": "bring the lens",
                       "goal": {"goal": "Fulfil request", "target_entity": "Nora", "args": ["kind:star_lens"]}}]}
    deals.save(nora, deal)
    assert deps.block(nora, "Nora", key, {"deal": "d1", "for": "Nora"}, kind="promise")
    told = lambda: [t for t in state.pending_triggers if t.kind == "still_waiting"]  # noqa: E731
    lp.sim_time = WAIT_REMIND_AFTER / 2
    lp._sweep_deps(state)
    assert not told()
    lp.sim_time = WAIT_REMIND_AFTER + 1
    lp._sweep_deps(state)
    lp._sweep_deps(state)
    assert len(told()) == 1 and "find another way" in told()[0].text


def test_the_player_is_not_asked_the_same_thing_over_and_over(nora, thinking, monkeypatch):
    import inner_life
    import leads

    lp, state, _ = thinking
    monkeypatch.setattr(inner_life, "knows_player", lambda *_: True)
    gate = leads.node("EstateGate")

    def ways(now):
        return [x.get("who") for x in leads.suggest(nora, "Nora", [gate], now=now, limit=20)]

    nora.run_query("MATCH (a:Person {name: 'Nora'}) MATCH (b:Person {name: 'Keeper'}) MERGE (a)-[s:LAST_SAW]->(b) "
                   "SET s.loc = 'GateRoad', s.t = 0")
    from agent_profile import AgentProfile

    lp.add_agent(AgentProfile.from_world(nora, "Keeper"))
    assert "Keeper" in ways(0)
    lp._asked_around(state, "Keeper", {"about": gate, "topic": "how to get past EstateGate", "told": "0/0"})
    assert "Keeper" not in ways(lp.sim_time + 10)
    assert "Keeper" in ways(lp.sim_time + leads.ASK_AGAIN + 1)


def test_a_to_do_that_has_to_wait_is_not_swapped_for_a_whim(nora, thinking, monkeypatch):
    import deals
    import deps
    import intents
    import profile_planner
    import todos

    lp, state, decide = thinking
    whims = []
    monkeypatch.setattr(profile_planner, "profile_aware_pick_goal", lambda *_: whims.append(1) or {
        "goal": "Go to location", "target_entity": "Bridge", "reason": "a whim"})
    key = intents.ensure(nora, "Nora", WISH, now=0)
    deals.save(nora, {"id": "d1", "type": "deal", "parties": ["Nora", "Bram"], "since": 0.0, "status": deals.OPEN,
                      "terms": [{"kind": "goal", "by": "Bram", "for": "Nora", "state": deals.OPEN, "text": "the lens",
                                 "goal": {"goal": "Fulfil request", "target_entity": "Nora", "args": ["kind:star_lens"]}}]})
    deps.block(nora, "Nora", key, {"deal": "d1", "for": "Nora"}, kind="promise")
    decide({"goal": todos.DO_TODO, "args": ["1"], "reason": "that first"})
    assert not whims and [t.kind for t in state.pending_triggers if t.kind == "todo_waits"]


def test_a_goal_that_never_gets_going_is_dropped_after_a_few_tries(nora, thinking):
    from game_loop import FALSE_STARTS, _goal_key

    lp, state, decide = thinking
    goal = {"goal": "Go to location", "target_entity": "Bridge", "reason": "", "source": "llm"}
    decide(goal)
    for n in range(1, FALSE_STARTS + 1):
        assert _goal_key(goal) not in state.tried_goal_keys, n
        state.agent.generate_candidate_goals = lambda **_: []
        lp._failure_replan(state, reason="it won't work")
    assert _goal_key(goal) in state.tried_goal_keys


def test_no_deal_and_no_money_gone_when_the_seller_has_walked_off(nora):
    """跑出来的：说话的工夫 Milo 走开了，钱照收、银钥匙没交，Nora 等了一天。"""
    import contract_types

    def put(who, where):
        nora.run_query("MATCH (p:Person {name: $p})-[r:LOCATED_AT]->() DELETE r", p=who)
        nora.run_query("MATCH (p:Person {name: $p}), (l:Location {name: $l}) CREATE (p)-[:LOCATED_AT]->(l)", p=who, l=where)

    def cash():
        return nora.run_query("MATCH (:Person {name: 'Nora'})-[:HAS_ITEM]->(i:Item {item_kind: 'cash'}) "
                              "RETURN sum(coalesce(i.count, 1)) AS n")[0]["n"]

    goal = contract_types.thing_goal("Nora", "silver_key")
    put("Milo", "Market")
    put("Nora", "Lane")
    had = cash()
    deal, said = contract_types.place(nora, "Nora", "Milo", goal, now=1.0)
    assert deal is None and "isn't here" in said and cash() == had
    put("Nora", "Market")
    deal, said = contract_types.place(nora, "Nora", "Milo", goal, now=2.0)
    assert deal, said
    assert nora.run_query("MATCH (p:Person)-[:HAS_ITEM]->(:Item {name: 'SilverKey'}) RETURN p.name AS p") == [{"p": "Nora"}]


def test_when_every_clue_is_behind_the_door_itself_she_looks_elsewhere(nora):
    """跑出来的：只剩隧道这条线索，隧道就在锁着的栅门后面，她在灯塔死等了一天。"""
    import leads
    from goal_feasibility import assess_goal
    from graph_ops import learn_from

    learn_from(nora, "Nora", "SmugglersMap")
    for r in nora.run_query("MATCH (l:Location) WHERE l.name IN ['Cave', 'Ruins', 'Crypt'] RETURN l.name AS n"):
        nora.run_query("MATCH (p:Person {name: 'Nora'}), (l:Location {name: $l}) MERGE (p)-[:VISITED]->(l)", l=r["n"])
    got = leads.suggest(nora, "Nora", ["node:TunnelGrate"], now=1.0)
    behind = [x for x in got if x.get("behind")]
    assert not behind or len(got) > len(behind)
    res = assess_goal(nora, "Nora", {"goal": "Go to location", "target_entity": "StarRoom"})
    assert any(g["kind"] in ("ask", "explore") and not g.get("behind") for g in res.gaps)


# ---------- 答应之前先核对做不做得到（ability.py） ----------

def _hand(w, who, item):
    w.run_query("MATCH (i:Item {name: $i}) OPTIONAL MATCH (i)-[a:LOCATED_AT]->() OPTIONAL MATCH ()-[h:HAS_ITEM]->(i) "
                "DELETE a, h WITH DISTINCT i MATCH (p:Person {name: $p}) MERGE (p)-[:HAS_ITEM]->(i)", i=item, p=who)


def _give(by, to, what, step=1):
    import deals

    return deals.term("give", by, to, what=what, step=step)


def test_a_promise_needs_a_way_to_keep_it(nora):
    import ability

    who = ("Nora", "Bram")
    _hand(nora, "Bram", "LanternFrame")
    assert ability.cannot(nora, who, [_give("Bram", "Nora", "lantern_frame")]) == {}
    assert ability.cannot(nora, who, [_give("Bram", "Nora", "bone_key")]) == {0: "Bram has no way to get bone key"}
    # 对方先给透镜：灯架他有，做得出；自己先把灯架送出去了，就做不出
    assert ability.cannot(nora, who, [_give("Nora", "Bram", "star_lens"), _give("Bram", "Nora", "star_lantern", 2)]) == {}
    bad = ability.cannot(nora, who, [_give("Bram", "Nora", "lantern_frame"), _give("Nora", "Bram", "star_lens", 2),
                                     _give("Bram", "Nora", "star_lantern", 3)])
    assert list(bad) == [2] and "no lantern frame" in bad[2]
    # 「你先替我弄来 X」是他开的条件：找不找得到是 Nora 自己的事；玩家也不替他判
    assert ability.cannot(nora, who, [_give("Nora", "Bram", "bone_key"), _give("Bram", "Nora", "lantern_frame", 2)]) == {}
    assert ability.cannot(nora, who, [_give("Bram", "Nora", "bone_key")], skip=["Bram"]) == {}


def test_a_deal_nobody_can_keep_is_not_made_and_both_are_told(nora):
    import deals
    import dialogue_service as ds

    d = {}
    assert ds._make_deal(nora, None, d, "Nora", "Bram", "Smithy", [_give("Bram", "Nora", "bone_key")]) is None
    assert deals.open_deals(nora) == [] and d["no_deal"] == "Bram has no way to get bone key"
    assert "No deal" in d["aside"] and not d.get("promised")


def test_a_reply_that_promises_too_much_is_said_again(nora, monkeypatch):
    import dialogue_service as ds

    notes = []

    def reply(*a, retry_note="", **k):
        notes.append(retry_note)
        return {"source": "llm", "lines": [{"speaker": "Bram", "text": "No." if retry_note else "Sure."}],
                **({} if retry_note else {"promise": "bone_key"})}

    monkeypatch.setattr(ds, "_llm_dialogue", reply)
    monkeypatch.setattr("llm_service.get_llm_status", lambda: {"available": True})
    out = ds.generate_talk_dialogue(nora, "Nora", "Bram", "Smithy", player_message="Get me the bone key?")
    assert out["lines"][-1]["text"] == "No." and not out.get("promise")
    assert len(notes) == 2 and "no way to get bone key" in notes[1]


def test_what_is_for_someone_out_of_sight_is_got_ready_first(nora):
    from goal_feasibility import assess_goal

    nora.run_query("MATCH (p:Person {name: 'Nora'})-[a:LOCATED_AT]->() DELETE a WITH p "
                   "MATCH (l:Location {name: 'Tunnel'}) CREATE (p)-[:LOCATED_AT]->(l)")
    _hand(nora, "Bram", "LanternFrame")
    _hand(nora, "Bram", "StarLens")
    got = assess_goal(nora, "Bram", {"goal": "Achieve", "conditions": [
        {"op": "has_item", "person": "Nora", "item": "kind:star_lantern", "count": 1, "base": 0}]})
    assert got.ok and [s[0] for s in got.plan][-1] == "craft_star_lantern"


def test_the_player_sees_what_a_letter_says_once_it_is_read(nora, monkeypatch):
    import asyncio

    import server
    from character_actions import get_play_state

    monkeypatch.setattr(server, "get_world", lambda: nora)

    def shown(name):
        state = get_play_state(nora)
        return next(i for i in state["inventory_detail"] + state["world"]["items"] if i["name"] == name)

    nora.run_query("MATCH (:Person)-[r]->(i:Item {name: 'LastLetter'}) DELETE r WITH DISTINCT i "
                   "MATCH (k:Person {name: 'Keeper'}) MERGE (k)-[:HAS_ITEM]->(i)")
    before = shown("LastLetter")
    assert before["unread"] and before["writing"] == "", "what it says is not given away before reading"
    got = asyncio.run(server.api_execute(server.ExecuteActionRequest(
        action="read", params={"c": "Keeper", "b": "LastLetter", "l": "Quay"})))
    assert got["success"], got["message"]
    after = shown("LastLetter")
    assert not after["unread"] and "Whatever Aunt Vera left for Nora is in the StarRoom" in after["writing"]
    assert got["reading"] == {"item": "LastLetter", "text": after["writing"]}
