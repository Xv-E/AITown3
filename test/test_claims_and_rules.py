"""目标里点到的东西得真有（agent/claims.py）；什么开什么锁、机关弄动什么要学过才知道（agent/rules_known.py）。
跑出来的（lab_star_room）：Tess 要把球交给"隧道尽头的灯"，那盏灯是聊天里编的；Nora 没见过露台门就知道要银钥匙。"""

from __future__ import annotations

import copy

import pytest

from test_dead_ends import _put, mind, town  # noqa: F401

LAMP = "the lamp at the end of the tunnel"
GIVE = [{"op": "has_item", "person": LAMP, "item": "BronzeSphere"}]


def _knows(world, who, *places):
    import knowledge

    for p in places:
        _put(world, who, p)
        knowledge.observe(world, who, p, places=True)


# ---------- 规则学不学得到（不连库） ----------

def _bp():
    from director import load_world

    return load_world("lab_star_room")


def test_every_world_can_teach_its_rules():
    from director.rule_sources import problems
    from director.world_loader import list_worlds
    from director import load_world

    for w in list_worlds():
        assert problems(load_world(w["id"])) == [], w["id"]


def test_a_rule_nobody_can_learn_is_reported():
    from director.rule_sources import problems

    bp = copy.deepcopy(_bp())
    fact = next(f for f in bp.facts if f.name == "SphereInTheGreenhouse")
    diary = next(i for i in bp.items if i.name == "StargazersDiary")
    diary.located_at = "Dome"  # 唯一写着它的东西放到它自己打开的门后面
    assert [p for p in problems(bp) if "behind" in p and fact.name in p]
    diary.teaches = {}
    assert [p for p in problems(bp) if "nobody knows" in p and fact.name in p]
    fact.rules = [{"op": "works_on", "tool": "IronKey", "target": "StarDoor"}]
    assert [p for p in problems(bp) if "no such rule" in p]


# ---------- 目标 ----------

@pytest.mark.parametrize("said, there", [
    (LAMP, False), ("lamp", False), ("隧道尽头的灯", False),
    ("BronzeSphere", True), ("bronze sphere", True), ("kind:bronze_sphere", True), ("winch", True), ("the ruins", True),
    ("Tess", True), ("bread", True),
])
def test_what_is_real(town, said, there):  # noqa: F811
    import claims

    assert claims.real(town, said) is there


def test_amounts_facts_and_numbered_things_are_real(town):  # noqa: F811
    """跑出来的（diner）：真有的东西说成 "13 cash" / "Bowl" / "StewRecipe" 被当成编的，那件事就不办了。"""
    import claims

    town.run_query("CREATE (:Item {name: 'Bowl1', item_kind: 'food', archetype: 'bowl_of_stew'}), (:Item {name: 'Pie_2', item_kind: 'food'}), "
                   "(:Fact {name: 'StewRecipe'})")
    for said in ("13 cash", "5 cash", "2 bread", "Bowl", "Pie", "Bowl1", "Stew", "StewRecipe"):
        assert claims.real(town, said), said
    for said in ("Bowl5", "3 lamps", "PieRecipe"):  # 那一件没有 / 根本没有
        assert not claims.real(town, said), said


def test_translated_names_are_real(town):  # noqa: F811
    import claims
    import game_lang

    was = game_lang.world_id()
    game_lang.set_world("lab_star_room")
    try:
        assert claims.real(town, "青铜球") and claims.real(town, "那颗青铜球") and not claims.real(town, "隧道尽头的灯")
    finally:
        game_lang.set_world(was)


def test_a_goal_about_a_made_up_thing_is_turned_down(town, mind):  # noqa: F811
    import claims

    lp, of = mind
    _knows(town, "Tess", "Cave", "Tunnel")
    state, decide = of("Tess")
    decide({"goal": "Go to location", "target_entity": "Cave", "source": "llm", "reason": "r", "when_done": GIVE})
    told = [t.text for t in state.pending_triggers if t.kind == "made_up"]
    assert state.left_alone and told and LAMP in told[0] and "you don't have BronzeSphere" in told[0]
    assert claims.doubts(town, "Tess") == [LAMP] and LAMP in claims.doubts_line(town, "Tess")
    # 去问人可以；真有的东西、说不成条件的心事不管
    for goal, conds in (({"goal": "Gain information", "target_entity": "Osric"}, GIVE),
                        ({"goal": "Go to location", "target_entity": "Cave"}, []),
                        ({"goal": "Go to location", "target_entity": "Cave"},
                         [{"op": "has_item", "person": "StonePedestal", "item": "BronzeSphere"}])):
        assert claims.why_not(town, "Tess", goal, conds) == ""


def test_a_place_not_seen_yet_is_worth_a_look(town):  # noqa: F811
    import claims
    import knowledge

    _knows(town, "Tess", "Garden")
    town.run_query("MATCH (:Person {name: 'Tess'})-[r:KNOWS]->(:Location {name: 'Tunnel'}) DELETE r")
    knowledge.know_places(town, "Tess", ["Tunnel"])
    go = {"goal": "Go to location", "target_entity": "Tunnel"}
    assert claims.why_not(town, "Tess", go, GIVE) == ""
    knowledge.observe(town, "Tess", "Tunnel", places=True)
    assert claims.why_not(town, "Tess", go, GIVE)


def test_made_up_things_said_in_talk_are_noted_for_both(town):  # noqa: F811
    import claims
    from dialogue_service import apply_talk_dialogue
    from npc_knowledge import knowledge_prompt_block, load_npc_knowledge

    says = [{"k": "at", "what": "silver lamp", "where": "Tunnel"}, {"k": "has", "what": "BronzeSphere", "who": "me"}]
    assert claims.loose(town, says) == ["silver lamp"]
    assert claims.loose(town, [dict(says[0], lie=True)]) == [], "a lie is for the other one to find out"
    apply_talk_dialogue(town, {"lines": [{"speaker": "Osric", "text": "There is a silver lamp."}],
                               "speaker_loose": ["silver lamp"]}, "Osric", "Tess", "Tunnel")
    for who in ("Osric", "Tess"):
        assert "silver lamp" in knowledge_prompt_block(load_npc_knowledge(town, who))


# ---------- 规则 ----------

def _snap(world, who):
    from compiler import load_snapshot
    from knowledge import filter_snapshot, load_knowledge

    return filter_snapshot(load_snapshot(world), who, load_knowledge(world, who))


def test_which_key_fits_is_known_only_once_learned(town):  # noqa: F811
    import knowledge
    import rules_known

    key = ("works_on", "bronzesphere", "StonePedestal")
    _knows(town, "Nora", "HillPath")
    assert key in rules_known.hidden(town, "Nora"), "seeing the bowl doesn't tell what goes in it"
    assert "bronze_sphere" not in str(_snap(town, "Nora").objects["StonePedestal"][1].get("accepts_from"))
    assert not [i for i in rules_known.interactions(town, "Nora") if i.target == "StonePedestal"]
    knowledge.learn_facts(town, "Nora", ["SphereInTheGreenhouse"])
    assert key not in rules_known.hidden(town, "Nora")
    assert "bronze_sphere" in str(_snap(town, "Nora").objects["StonePedestal"][1].get("accepts_from"))


def test_a_silver_lock_tells_its_own_story_when_seen(town):  # noqa: F811
    import rules_known

    key = ("works_on", "silverkey", "TerraceDoor")
    assert key in rules_known.hidden(town, "Nora")
    _knows(town, "Nora", "Study")
    assert key not in rules_known.hidden(town, "Nora")


def test_what_the_winch_does_is_learned_by_turning_it(town):  # noqa: F811
    import rules_known

    _knows(town, "Nora", "Graveyard")
    assert '"entity": "LampDoor", "label": "Item", "prop": "locked", "value": false' not in str(
        _snap(town, "Nora").objects["OldWinch"][1]["script"])
    assert rules_known.tried(town, "Nora", "interact", ["Nora", "OldWinch", "turn"]) == [("causes", "OldWinch", "turn")]
    assert ("causes", "OldWinch", "turn") not in rules_known.hidden(town, "Nora")


def test_you_can_try_a_thing_without_knowing_it_works(town):  # noqa: F811
    from item_chain import load_world_view, plan_use_on

    _knows(town, "Nora", "HillPath")
    town.run_query("MATCH (i:Item {name: 'BronzeSphere'}) OPTIONAL MATCH (i)-[l:LOCATED_AT]->() DELETE l WITH i "
                   "MATCH (p:Person {name: 'Nora'}) MERGE (p)-[:HAS_ITEM]->(i)")
    assert plan_use_on(load_world_view(town, "Nora"), "Nora", "StonePedestal")[0] is None
    assert plan_use_on(load_world_view(town, "Nora", try_out=True), "Nora", "StonePedestal")[0]
