"""来回踱步（跑出来的，lab_star_room）：Tess 要把球"交给隧道尽头的灯"，那盏灯是聊天里编的；她在洞穴和隧道之间走了十几趟，
每趟都"走到了"，没人告诉她白跑。在 Neo4j 测试库上跑。"""

from __future__ import annotations

import pytest

from test_dead_ends import _put, mind, town  # noqa: F401


def _go(place):
    return {"goal": "Go to location", "target_entity": place, "reason": "give the sphere to the lamp", "source": "llm"}


@pytest.fixture
def tess(town, mind):  # noqa: F811
    """walk(地方, …)：大模型依次选去那里、真的走到；返回走完最后一趟推给她的触发器 {种类: 话}。"""
    import knowledge
    import spatial

    town.run_query("MATCH (d:Item {name: 'TunnelGrate'}) SET d.locked = false")
    spatial.sync_adjacency(town)
    for place in ("Crypt", "Cave", "Tunnel"):
        _put(town, "Tess", place)
        knowledge.observe(town, "Tess", place, places=True)
    spatial.place_people(town)
    lp, of = mind
    state, decide = of("Tess")

    def walk(*places):
        for place in places:
            decide(_go(place))
            assert state.current_plan and state.current_plan[-1][0] == "move", (place, state.current_plan)
            state.pending_triggers.clear()
            for _ in range(400):
                lp.tick()
                if state.current_plan is None:
                    break
            assert state.agent.location == place
        return {t.kind: t.text for t in state.pending_triggers}

    return lp, state, decide, walk


def _turned_down(state, decide, place):
    decide(_go(place))
    return state.left_alone and (state.last_goal or {}).get("target_entity") != place


def test_walking_back_and_forth_for_nothing_is_pointed_out(tess, town):  # noqa: F811
    lp, state, decide, walk = tess
    assert "plan_done" in walk("Cave") and "plan_done" in walk("Tunnel"), "going once is fine"
    told = walk("Cave")
    assert "plan_done" not in told
    assert "Cave -> Tunnel -> Cave" in told["pacing"] and "TunnelGrate" in told["pacing"], "what there really is"
    assert _turned_down(state, decide, "Tunnel") and _turned_down(state, decide, "Cave"), "not again, either of them"
    assert not lp._pacing_again(state, _go("Crypt")), "elsewhere is fine"
    assert not lp._pacing_again(state, {"goal": "Collect item", "target_entity": "Cave"})


def test_a_reason_to_go_back_lifts_it(tess, town):  # noqa: F811
    import game_loop

    lp, state, _, walk = tess
    walk("Cave", "Tunnel", "Cave")
    assert lp._pacing_again(state, _go("Tunnel"))
    town.run_query("MATCH (p:Person {name: 'Tess'}), (i:Item {name: 'BronzeSphere'}) MERGE (p)-[:HAS_ITEM]->(i)")
    assert not lp._pacing_again(state, _go("Tunnel")), "she has something new on her"
    town.run_query("MATCH (:Person {name: 'Tess'})-[h:HAS_ITEM]->(:Item {name: 'BronzeSphere'}) DELETE h")
    assert lp._pacing_again(state, _go("Tunnel"))
    lp.sim_time += game_loop.DEAD_END_REST
    assert not lp._pacing_again(state, _go("Tunnel")), "hours later"
    lp.sim_time -= game_loop.DEAD_END_REST
    lp.heard("Tess", "Osric", [{"speaker": "Osric", "text": "The lamp is by the crypt."}])
    assert not lp._pacing_again(state, _go("Tunnel")), "someone told her something"


def test_a_third_place_does_not_make_the_first_two_new_again(tess):
    lp, state, _, walk = tess
    walk("Cave", "Tunnel", "Cave")
    lp.sim_time += 1
    state.last_goal = _go("Crypt")
    assert not lp._paced(state)
    assert lp._pacing_again(state, _go("Cave")) and not lp._pacing_again(state, _go("Crypt"))


def test_going_somewhere_for_a_to_do_is_not_pacing(tess):
    lp, state, _, _ = tess
    for extra in ({"source": "routine"}, {"todo_key": "k"}):
        state.pacing = {}
        for _ in range(4):
            state.last_goal = dict(_go("Cave"), **extra)
            assert not lp._paced(state)
