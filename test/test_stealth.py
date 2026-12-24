"""主角隐身的调试开关（agent/stealth.py），在真的 Neo4j 上（测试库，diner 世界）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from test_deal_deps import _paths, town  # noqa: F401  (fixture)

NPC = "Oskar"


@pytest.fixture
def pair(town):  # noqa: F811
    """玩家站在 Oskar 旁边；(世界, 玩家, 地点)。"""
    w = town
    me = w.run_query("MATCH (p:Person) WHERE p.is_player = true OR p.role = 'player' RETURN p.name AS n")[0]["n"]
    w.run_query("MATCH (p:Person {name: $me})-[r:LOCATED_AT]->() DELETE r", me=me)
    loc = w.run_query("MATCH (p:Person {name: $me}) MATCH (o:Person {name: $npc})-[:LOCATED_AT]->(l:Location) "
                      "CREATE (p)-[:LOCATED_AT]->(l) SET p.x = o.x, p.y = o.y RETURN l.name AS l", me=me, npc=NPC)[0]["l"]
    return w, me, loc


def _hide(w, me, on=True):
    from stealth import set_invisible

    set_invisible(w, me, on)


def _sees(w, me, loc):
    """Oskar 从各个入口看不看得见玩家。"""
    import encounter
    import knowledge
    import leads
    import ownership
    import routine
    from npc_tools import NpcToolbox

    leads.saw_people(w, NPC, loc, t=1)
    snap = knowledge._read_range(w, NPC, {loc}, {}, every_item=False)  # noqa: SLF001
    return {
        "around": me in routine.people_around(w, NPC, loc),
        "encounter": me in encounter.here(w, NPC, loc)[1],
        "last_saw": leads.whereabouts(w, NPC, me)[1] == loc,
        "witness": NPC in ownership.witnesses(w, me),
        "tools": me in str(NpcToolbox(w, NPC).look_around()["people"]),
        "planning": me in snap.objects,
    }


def test_nobody_notices_until_they_show_again(pair):
    w, me, loc = pair
    assert all(_sees(w, me, loc).values()), _sees(w, me, loc)
    _hide(w, me)
    assert not any(_sees(w, me, loc).values()), _sees(w, me, loc)
    _hide(w, me, False)
    assert all(_sees(w, me, loc).values())


def test_no_enemies_while_invisible(pair):
    import combat

    w, me, _ = pair
    w.run_query("MATCH (p:Person {name: $n}) SET p.attacked_by = $me, p.attacked_at = 10.0", n=NPC, me=me)
    assert combat.hostility(w, NPC, me, at=11.0) == "attacked me"
    _hide(w, me)
    assert combat.hostility(w, NPC, me, at=11.0) == ""


def test_goals_about_them_cannot_be_done(pair, monkeypatch):
    import inner_life
    from goal_feasibility import assess_goal

    w, me, loc = pair
    monkeypatch.setattr(inner_life, "knows_player", lambda *a, **k: True)  # 认识的才会主动去找
    talk = {"goal": "Gain information", "target_entity": me, "source": "story"}
    assert assess_goal(w, NPC, talk).ok
    _hide(w, me)
    got = assess_goal(w, NPC, talk)
    assert not got.ok and "nowhere to be seen" in got.reason
    assert assess_goal(w, me, {"goal": "Gain information", "target_entity": NPC, "source": "story"}).ok


def test_what_they_were_doing_with_them_is_dropped(pair):
    from agent_profile import AgentProfile
    from game_loop import GameLoop
    from registry import act
    from triggers import Trigger

    w, me, loc = pair
    loop = GameLoop(w, verbose=False)
    for n in (NPC, "Ren"):
        loop.add_agent(AgentProfile.from_world(w, n), force_mock=True)
    a, b = loop.get_agent_state(NPC), loop.get_agent_state("Ren")
    a.last_goal = {"goal": "Gain information", "target_entity": me}
    a.current_plan, a.plan_index = [(act("converse"), [NPC, me, loc])], 0
    a.pending_triggers = [Trigger("event", "person_arrived", f"{me} came over to you.", data={"person": me}),
                          Trigger("event", "idle", "nothing happened")]
    a.engaged_by, a.engaged_until = me, 1e9
    b.last_goal, b.current_plan = {"goal": "Go to location", "target_entity": loc}, [(act("travel"), ["Ren", "X", loc])]
    assert loop.lose_sight(me) == [NPC]
    assert a.current_plan is None and a.engaged_by is None and [t.kind for t in a.pending_triggers] == ["idle"]
    assert b.current_plan


def test_the_switch(pair, monkeypatch):
    import asyncio

    import server

    w, me, loc = pair
    monkeypatch.setattr(server, "get_world", lambda: w)
    monkeypatch.setattr(server, "get_world_simulator", lambda: SimpleNamespace(_game_loop=None, sim_time=0.0))
    assert server.player_invisible(server.InvisibleRequest(on=True))["invisible"]
    assert server.get_player(w)["invisible"] is True
    got = asyncio.run(server.api_execute(server.ExecuteActionRequest(action="talk", params={"a": me, "b": NPC, "l": loc})))
    assert got["success"] is False and "doesn't notice you" in got["message"]
    server.player_invisible(server.InvisibleRequest(on=False))
    assert server.get_player(w)["invisible"] is False
