"""NPC 当面说话要说实话、要叫对方"你"：没拿着的东西不说有，不当着 Keeper 的面说 "Keeper's got…"。
例句来自 lab_survival 的一次运行（Ada 没拿豆子却说拿到了，对着 Keeper 说 Keeper）。不连 Neo4j。"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def base_pack():
    import content

    return content.use_packs(["base"])


class Survival:
    """箱子里一罐豆子（canned），Keeper 手上一瓶水；Ada 手上拿什么由 held 定。"""

    ITEMS = [
        {"name": "Beans1", "kind": "canned", "archetype": "canned_food",
         "description": "A dented tin of beans scavenged from the old world. Safe and filling."},
        {"name": "Water", "kind": "water", "archetype": "water", "description": "A flask of clean, boiled water."},
        {"name": "WaterTap", "kind": "water_tap", "archetype": "water_tap",
         "description": "A tap or well with clean drinking water."},
    ]

    def __init__(self, held=()):
        self.held = list(held)

    def run_query(self, q, **k):
        if "MATCH (i:Item) WHERE coalesce(i.item_kind" in q:
            return list(self.ITEMS)
        if "-[:HAS_ITEM]->(i:Item)" in q and "toLower(coalesce(i.item_kind" in q:
            return [{"k": i["kind"], "n": i["name"].lower()} for i in self.ITEMS if i["name"] in self.held]
        return []


# ---------- 说有其实没有 ----------

@pytest.mark.parametrize("line", [
    "Got a can of beans, but no water to heat them.",
    "Got the beans. Water's at Yard—just need a hand.",
    "I've got the beans from the chest, but no pot to cook them.",
    "I'm holding some beans for you.",
])
def test_claiming_beans_she_does_not_hold_is_caught(line):
    import dialogue_service as ds

    assert ds.claimed_but_not_held(Survival(held=[]), "Ada", line) == ["beans"]


def test_claiming_what_she_really_holds_is_fine():
    import dialogue_service as ds

    assert ds.claimed_but_not_held(Survival(held=["Beans1"]), "Ada", "Got the beans, want one?") == []


@pytest.mark.parametrize("line", [
    "I have no pot.",                 # 说没有，不是说有
    "I have to go draw water.",       # have to 不是拥有
    "I got lucky this morning.",      # 不是物品
    "Got a tin of something odd.",    # 对不上是哪种东西：不管
])
def test_words_that_are_not_owned_items_are_left_alone(line):
    import dialogue_service as ds

    assert ds.claimed_but_not_held(Survival(held=[]), "Ada", line) == []


# ---------- 当面用第三人称 ----------

@pytest.mark.parametrize("line", [
    "Keeper's got water at Yard—could use a hand drawing some.",
    "I promised Keeper I'd have a meal ready by dusk—can't let him down again.",
    "Keeper’s got water at Yard.",
    "Maybe Keeper knows how much is left.",
])
def test_speaking_of_the_listener_in_the_third_person_is_caught(line):
    import dialogue_service as ds

    assert ds.talks_about_listener(line, "Keeper")


@pytest.mark.parametrize("line", [
    "Keeper, could you help me draw some water?",
    "Hey Keeper, the tap sounds thin.",
    "Thanks, Keeper.",
    "Could you lend a hand, Keeper?",
    "The tap groaned like it's near empty.",
])
def test_addressing_the_listener_directly_is_fine(line):
    import dialogue_service as ds

    assert not ds.talks_about_listener(line, "Keeper")


def test_a_name_that_is_also_a_word_is_a_known_false_alarm():
    """名字撞上普通词（keeper）时会误报。代价只是多重写一次，第二次不再拦。"""
    import dialogue_service as ds

    assert ds.talks_about_listener("The chest is the keeper of our secrets.", "Keeper")


# ---------- 接进检查和提示词 ----------

def test_both_problems_send_the_line_back_once():
    import dialogue_service as ds

    line = "Got the beans. Keeper's got water at Yard."
    problems = ds._line_problems(Survival(held=[]), "Ada", "Keeper", [line], said=[])
    assert any("you said you have beans" in p for p in problems)
    assert any("talked about Keeper as if they were elsewhere" in p for p in problems)
    # 重写之后（strict=False）不再拦：最多重写一次，不让 NPC 闭嘴
    assert ds._line_problems(Survival(held=[]), "Ada", "Keeper", [line], said=[], strict=False) == []


def test_prompts_say_who_they_are_talking_to():
    import dialogue_service as ds

    note = ds.face_to_face("Keeper")
    assert 'call them "you"' in note and '"Keeper"' in note


def test_brief_says_used_things_are_gone_and_no_invented_steps():
    import dialogue_service as ds

    class Ada:
        def run_query(self, q, **k):
            if "-[:LOCATED_AT]->(l:Location) RETURN l.name AS l " in q:
                return [{"l": "Yard"}]
            return []

    brief = ds.surroundings_brief(Ada(), "Ada")
    assert "You hold: nothing" in brief
    assert "what you ate, drank or gave away is gone" in brief
    assert "don't invent pots, fire" in brief
