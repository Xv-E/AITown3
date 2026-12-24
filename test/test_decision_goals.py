"""决策目标（Go / Get / Use / Do / Talk / Fight）换成规划器认的老写法。不连 Neo4j。"""

from __future__ import annotations

import pytest


class World:
    """够 to_internal 用的假世界：有哪些地点、人、物品，谁在哪。"""

    entities = {"Location": ["Market", "Yard"], "Person": ["Ada", "Bea", "Keeper"],
                "Item": ["Cookbook", "OakTree", "DoorKey", "VaultDoor"]}

    def list_entities(self, label):
        return list(self.entities.get(label, []))

    def run_query(self, q, **k):
        if "LOCATED_AT" in q:
            return [{"l": "Yard"}] if k.get("n") == "Bea" else []
        return []


@pytest.fixture
def world(monkeypatch):
    import decision_goals

    monkeypatch.setattr(decision_goals, "_performable", lambda name: name in ("read", "sleep"))
    monkeypatch.setattr(decision_goals, "_interactive", lambda w, item: item == "OakTree")
    return World()


def go(world, **data):
    from decision_goals import to_internal

    return to_internal(data, world=world, me="Ada")


def test_go_is_a_place_a_person_or_somewhere_new(world):
    assert go(world, final_goal="Go", target_entity="Market")["final_goal"] == "Go to location"
    near = go(world, final_goal="Go", target_entity="Bea")
    assert (near["final_goal"], near["target_entity"], near["near"]) == ("Go to location", "Yard", "Bea")
    assert go(world, final_goal="Go", target_entity=None)["final_goal"] == "Explore unknown location"


def test_get_for_herself_for_someone_or_by_asking(world):
    mine = go(world, final_goal="Get", target_entity="kind:canned", **{"for": "Ada"})
    assert (mine["final_goal"], mine["target_entity"]) == ("Collect item", "kind:canned")
    theirs = go(world, final_goal="Get", target_entity="kind:canned", **{"for": "Keeper"})
    assert (theirs["final_goal"], theirs["target_entity"], theirs["args"]) == ("Fulfil request", "Keeper", ["kind:canned"])
    # 托人是规划器的一种办法：交给规划器，只许用托人那一步（托谁写在 ask_from）
    ask = go(world, final_goal="Get", target_entity="stew", method="ask", **{"from": "Bea"})
    assert (ask["final_goal"], ask["method"], ask["ask_from"]) == ("Achieve", "ask_help", "Bea")
    assert ask["conditions"] == [{"op": "has_item", "person": "@self", "item": "kind:stew"}]
    board = go(world, final_goal="Get", target_entity="kind:stew", method="ask")
    assert (board["final_goal"], board["method"], "ask_from" in board) == ("Achieve", "post_request", False)
    named = go(world, final_goal="Get", target_entity="Cookbook", method="ask", **{"from": "Bea"})
    assert (named["final_goal"], named["target_entity"]) == ("Ask for help", "Bea")  # 点名的一件：照旧去问
    order = go(world, final_goal="Get", target_entity="bowl_of_stew", method="order")
    assert (order["final_goal"], order["args"]) == ("Order", ["bowl_of_stew"])
    many = go(world, final_goal="Get", target_entity="kind:wood", count=3)
    assert many["final_goal"] == "Achieve"
    assert many["conditions"] == [{"op": "has_item", "person": "@self", "item": "kind:wood", "count": 3}]
    assert mine["decision"]["final_goal"] == "Get"  # 她原来怎么说的留着


def test_use_by_herself_or_on_something(world):
    assert go(world, final_goal="Use", target_entity="kind:meal")["final_goal"] == "Use item"
    on = go(world, final_goal="Use", target_entity="DoorKey", on="VaultDoor")
    assert (on["final_goal"], on["target_entity"], on["tool_hint"]) == ("Use item on", "VaultDoor", "DoorKey")


def test_do_an_action_or_a_temporary_one(world):
    read = go(world, final_goal="Do", target_entity="read", args=["Cookbook"])
    assert (read["final_goal"], read["target_entity"], read["args"]) == ("Perform action", "read", ["Cookbook"])
    chop = go(world, final_goal="Do", target_entity="chop", args=["OakTree"])
    assert (chop["final_goal"], chop["target_entity"], chop["interact_action"]) == ("Interact with", "OakTree", "chop")
    dotted = go(world, final_goal="Do", target_entity="OakTree.chop")
    assert (dotted["final_goal"], dotted["interact_action"]) == ("Interact with", "chop")


def test_talk_and_fight(world):
    talk = go(world, final_goal="Talk", target_entity="Bea", topic="the letter")
    assert (talk["final_goal"], talk["target_entity"], talk["topic"]) == ("Gain information", "Bea", "the letter")
    assert go(world, final_goal="Fight", target_entity="Bea")["final_goal"] == "Defeat enemy"


def test_list_ops_and_old_names_pass_through(world):
    assert go(world, final_goal="Do to-do", args=["2"]) == {"final_goal": "Do to-do", "args": ["2"]}
    assert go(world, final_goal="Collect item", target_entity="Cookbook")["final_goal"] == "Collect item"


def test_the_prompt_and_grammar_offer_only_the_six_goals_and_the_list_ops():
    from decision_goals import decision_terms, goal_terms_text
    from gbnf import EntitiesByType, generate_synthesis_grammar

    assert decision_terms() == ["Go", "Get", "Use", "Do", "Talk", "Fight", "Do to-do", "Set aside to-do",
                                "Drop to-do"]
    text = goal_terms_text(actions_text="      - read <item>")
    assert '"Get"' in text and "read <item>" in text and "Fulfil request" not in text
    g = generate_synthesis_grammar(decision_terms(), EntitiesByType(["Market"], ["Bea"], ["Cookbook"]))
    assert 'go_entity ::= "\\"Market\\"" | "\\"Bea\\"" | null' in g
    assert "Collect item" not in g


def test_she_is_told_what_the_places_she_knows_can_give(monkeypatch):
    """鱼还没钓上来、图里没有：不写出来，大模型就只会选去拿鱼竿、去码头，长远目标记不下来。"""
    import content
    import multi_step_decider as msd

    monkeypatch.setattr(content, "get_content", lambda: content.load_packs(["base", "rpg"]))
    d = msd.MultiStepDecider.__new__(msd.MultiStepDecider)

    class Knows:
        kinds = ["fishing_spot", "rod"]

        def run_query(self, q, **k):
            return [{"k": x} for x in self.kinds]

    d.world = Knows()
    assert d._format_sources("Ada").endswith("kind:fish")
    d.world.kinds = ["rod"]
    assert d._format_sources("Ada") == ""


def test_a_single_decision_comes_back_in_the_planners_words(monkeypatch):
    from types import SimpleNamespace as NS

    import multi_step_decider as msd

    d = msd.MultiStepDecider.__new__(msd.MultiStepDecider)
    d.world, d.llm, d.prompt_builder = World(), object(), NS(build_situation_block=lambda a: "", memory=None)
    monkeypatch.setattr(d, "_decide_with_tools", lambda agent, prompt: None)
    monkeypatch.setattr(d, "_format_valid_entities", lambda who="": "")
    monkeypatch.setattr(d, "_format_decision_terms", lambda: "")
    seen = {}

    def answer(prompt, **k):
        seen["terms"] = k.get("terms")
        return {"final_goal": "Talk", "target_entity": "Bea", "topic": "the letter", "reasoning": "she knows"}

    monkeypatch.setattr(d, "_invoke_llm_synthesis_json", answer)
    agent = NS(name="Ada", get_status=lambda: "", background="", goal=None,
               get_settings_summary=lambda: {}, personality=[], values=[])
    got = d._decide_single_shot(agent)["goal_data"]
    assert (got["goal"], got["target_entity"], got["topic"]) == ("Gain information", "Bea", "the letter")
    assert got["decision"]["final_goal"] == "Talk" and seen["terms"][0] == "Go"
