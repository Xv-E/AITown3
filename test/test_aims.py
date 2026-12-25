"""人物一开局就想办成的事（蓝图 aims）记在她自己的清单上；没事做时不去捡跟自己无关的东西。"""
from types import SimpleNamespace

import intents  # noqa: F401  （agent/ 在路径里：conftest）
import profile_planner
import todos


def _star(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("lab_star_room"), clear=True)
    return world


def test_an_aim_is_on_her_list_from_the_start(world):
    _star(world)
    mine = [t for t in todos.load(world, "Nora") if todos.is_own(t)]
    assert [(t["goal"]["goal"], t["goal"]["target_entity"]) for t in mine] == [("Go to location", "StarRoom")]
    assert "Vera" in mine[0]["why"]


def test_an_aim_must_point_at_something_in_the_world(world):
    from director import build_from_blueprint
    from director.blueprint import EventBlueprint

    build_from_blueprint(world, EventBlueprint.from_dict({
        "title": "t", "locations": [{"name": "Hall"}],
        "persons": [{"name": "Ann", "located_at": "Hall",
                     "aims": [{"goal": "Go to location", "target_entity": "Atlantis"}]}]}), clear=True)
    assert todos.load(world, "Ann") == []


def test_her_aim_comes_before_a_whim(world, monkeypatch):
    from agent_profile import AgentProfile
    from game_loop import GameLoop

    _star(world)
    whims = []
    monkeypatch.setattr(profile_planner, "profile_aware_pick_goal", lambda *_: whims.append(1) or {
        "goal": "Go to location", "target_entity": "Market", "reason": "a whim"})
    lp = GameLoop(world, verbose=False, plan_workers=1)
    lp.force_mock = True
    lp.add_agent(AgentProfile.from_world(world, "Nora"), force_mock=True)
    state = lp.get_agent_state("Nora")
    lp._decide_and_plan_core(state)
    assert not whims and state.last_goal["goal"] == "Perform action" and state.last_goal["args"] == ["LastLetter"]


def _who(**k):
    return SimpleNamespace(**{"name": "Bram", "personality": "", "background": "", "values": [], "parent_goal": "", **k})


def test_a_key_in_her_past_does_not_make_her_a_collector():
    assert "collect" not in profile_planner._goal_priorities(_who(background="Dropped the brass key down a well."))
    assert profile_planner._goal_priorities(_who(personality="greedy"))[0] == "collect"


def test_idle_people_leave_the_keys_alone(world):
    _star(world)
    world.run_query("MATCH (p:Person) SET p.knows_all = true")
    for name in ("Bram", "Hanna", "Tess", "Pell"):
        row = world.run_query("MATCH (p:Person {name: $n}) RETURN p.personality AS p, p.background AS b", n=name)[0]
        goal = profile_planner.profile_aware_pick_goal(world, _who(name=name, personality=row["p"], background=row["b"]))
        assert goal["goal"] not in ("Collect item", "Use item on"), (name, goal)


def test_a_stroll_opens_no_locks(world):
    from item_interact import ephemeral_action_goal_candidates

    _star(world)
    world.run_query("MATCH (p:Person {name: 'Pell'}) SET p.knows_all = true")
    world.run_query("MATCH (p:Person {name: 'Pell'}), (l:Location) WHERE NOT l.name IN "
                    "['Library', 'StarRoom', 'LampRoom'] MERGE (p)-[:VISITED]->(l)")
    goal = profile_planner._pick_explore(world, "Pell", prefer_unvisited=True)
    assert goal["target_entity"] not in ("Library", "StarRoom", "LampRoom")
    world.run_query("MATCH (p:Person {name: 'Pell'})-[r:LOCATED_AT]->() MATCH (l:Location {name: 'Graveyard'}) "
                    "DELETE r CREATE (p)-[:LOCATED_AT]->(l)")
    got = ephemeral_action_goal_candidates(world, "Pell", force_mock=True)
    assert not [c for c in got if c["target_entity"] == "OldWinch"]
