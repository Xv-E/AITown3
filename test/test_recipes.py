"""配方是图里的实体（:Recipe）：能被标签引用，读图纸或者当面教都学得会，学会了还能再教别人。"""

from __future__ import annotations

import pytest

import talk_tags
from knowledge import add_recipes, load_knowledge, recipes_for, unknown_actions
from test_talk_tags import _ask_about, star  # noqa: F401

LANTERN = "craft_star_lantern"


def _props(world, who):
    return world.run_query("MATCH (p:Person {name: $n}) RETURN properties(p) AS p", n=who)[0]["p"]


def _tells(dlg):
    return [m["about"] for m in dlg["tags"] if m["act"] == "tell" and m["label"] == "Recipe"]


def test_a_recipe_is_a_node_made_from_the_one_json_file(star):  # noqa: F811
    r = star.run_query("MATCH (r:Recipe {name: $n}) RETURN properties(r) AS r", n=LANTERN)[0]["r"]
    assert (r["makes"], r["station"], sorted(r["needs"])) == ("star_lantern", "lamp_bench", ["lantern_frame", "star_lens"])
    assert add_recipes(star) == 0  # 再来一次不重复
    star.run_query("MATCH (r:Recipe) DETACH DELETE r")  # 旧存档没有这些节点：读进来时补上
    import knowledge

    knowledge.migrate(star)
    assert star.run_query("MATCH (r:Recipe {name: $n}) RETURN count(r) AS n", n=LANTERN)[0]["n"] == 1


def test_reading_the_drawing_links_her_to_the_recipe(star):  # noqa: F811
    from graph_ops import learn_from

    assert LANTERN in unknown_actions(_props(star, "Nora")) and not recipes_for(star, "Nora", "star_lantern")
    assert learn_from(star, "Nora", "StarLanternDesign")["actions"] == [LANTERN]
    assert LANTERN not in unknown_actions(_props(star, "Nora"))
    assert [r["name"] for r in recipes_for(star, "Nora", "star_lantern")] == [LANTERN]


@pytest.mark.parametrize("subject", ["star_lantern", f"node:{LANTERN}"])
def test_whoever_knows_it_teaches_it_face_to_face(star, subject):  # noqa: F811
    dlg = _ask_about(star, "Nora", "Bram", subject)
    assert _tells(dlg) == [LANTERN]
    text = " ".join(x["text"] for x in dlg["lines"])
    assert "star lens 1" in text and "lantern frame 1" in text and "made at: lamp bench" in text
    assert LANTERN not in unknown_actions(_props(star, "Nora"))
    assert dlg["knowledge_gained"]["Nora"]
    assert not _tells(_ask_about(star, "Nora", "Bram", subject))  # 会了就不再教


def test_asked_about_the_door_he_teaches_what_opens_it(star):  # noqa: F811
    # 他当过庄园的铁匠，开局就会做（worlds/lab_star_room.json），也知道星灯是给 StarDoor 用的（FramesAtTheSmithy）
    assert _tells(_ask_about(star, "Nora", "Bram", "node:StarDoor")) == [LANTERN]


def test_who_was_never_taught_cannot_explain_it(star):  # noqa: F811
    assert "known_actions" not in _props(star, "Milo")  # 什么都做得了的人，也得学过才说得出做法
    assert not _tells(_ask_about(star, "Nora", "Milo", "star_lantern"))
    assert LANTERN in unknown_actions(_props(star, "Nora"))


def test_the_question_says_what_she_wants_and_what_for(star):  # noqa: F811
    import intents

    goal = {"goal": "Go to location", "target_entity": "StarRoom", "reason": "Aunt Vera"}
    intents.park(star, "Nora", goal, missing="shut", now=1,
                 gaps=[{"kind": "ask", "what": "Bram", "about": "star_lantern", "why": "x"}])
    dlg = _ask_about(star, "Nora", "Bram", "star_lantern")
    q = dlg["tags"][0]
    assert (q["act"], q["want"], q["for"]) == ("ask", LANTERN, "StarRoom")
    assert dlg["lines"][0]["text"] == "ask · star lantern · want: recipe · for: StarRoom"


def test_a_friend_who_was_taught_is_known_for_it(star):  # noqa: F811
    import leads

    leads.meet(star, "Nora", ["Bram"], t=1.0)
    assert any(x.get("who") == "Bram" for x in leads.links(star, "Nora", ["star_lantern"]))


def test_who_makes_the_lantern_is_not_who_gets_you_the_lens(star):  # noqa: F811
    import asking
    import leads
    from knowledge import load_known_snapshot

    leads.meet(star, "Nora", ["Bram"], t=1.0)
    snap = load_known_snapshot(star, "Nora", load_knowledge(star, "Nora"))

    def helpers(kind):
        cond = {"op": "has_item", "person": "Nora", "item": f"kind:{kind}"}
        return [g["what"] for g in asking.who_can(star, "Nora", snap, [[cond]])]

    assert helpers("star_lantern") == ["Bram"]
    assert "Bram" not in helpers("star_lens")  # 做灯要用星镜，不等于他弄得到星镜


def test_the_recipe_line_reads_well():
    m = {"act": "tell", "by": "A", "to": "B", "about": "craft_stone_axe", "label": "Recipe", "makes": "stone_axe",
         "needs": ["stone", "stone", "wood/firewood"], "station": ""}
    assert talk_tags.line_of(m, 0.0) == "To make stone axe you need 2 stone and 1 wood or firewood."


# ---------- 一次见面接着问 ----------

def _asked(dlg):
    return [(m["about"], bool(m["want"])) for m in dlg["tags"] if m["act"] == "ask"]


def test_she_keeps_asking_for_what_she_still_lacks(star):  # noqa: F811
    import leads

    dlg = _ask_about(star, "Nora", "Bram", "node:StarDoor")
    assert _asked(dlg) == [("node:StarDoor", False), ("star_lantern", True), ("star_lens", False)]
    speakers = [x["speaker"] for x in dlg["lines"]]
    assert speakers == ["Nora", "Bram"] * 3
    assert "for: star lantern" in dlg["lines"][4]["text"]
    got = star.run_query("MATCH ()-[e:EXPECTS {who: 'Nora', rel: 'asked'}]->(:Person {name: 'Bram'}) RETURN e.kind AS k")
    assert {leads.canon("star_lens")} <= {r["k"] for r in got}  # 顺着问的也算问过了，不为它再跑一趟


def test_what_she_already_knows_she_does_not_ask(star):  # noqa: F811
    from graph_ops import learn_from
    from knowledge import learn

    learn_from(star, "Nora", "StarLanternDesign")
    lens = star.run_query("MATCH (i:Item) WHERE i.archetype = 'star_lens' OR i.item_kind = 'star_lens' RETURN i.name AS n")[0]["n"]
    learn(star, "Nora", {lens: ("LampRoom", None)}, t=0.5, source="seen")
    assert _asked(_ask_about(star, "Nora", "Bram", "node:StarDoor")) == [("node:StarDoor", False)]


def test_when_the_way_and_the_place_are_told_nothing_is_left_to_ask(star):  # noqa: F811
    dlg = _ask_about(star, "Nora", "Pell", "node:LampDoor")
    assert [(m["act"], m["by"]) for m in dlg["tags"]] == [("ask", "Nora"), ("tell", "Pell")]


def test_nobody_is_sent_to_look_where_they_stand():
    q = {"about": "star_lens", "want": ""}
    got = [{"act": "answer", "by": "A", "to": "B", "about": "star_lens", "tips": [{"where": "Smithy"}, {"where": "Mill"}]}]
    assert talk_tags._direct(q, got, "Smithy")[0]["tips"] == [{"where": "Mill"}]


def test_a_place_only_guessed_at_is_said_to_be_a_guess_and_ranks_last(star):  # noqa: F811
    import leads

    # Bram 只知道灯架在铁匠铺：镜片跟它一起做灯，铁匠铺就成了猜的
    tips = {x.get("where"): x for x in talk_tags._tips(star, "Bram", "Nora", "star_lens") if x.get("where")}
    assert tips["Smithy"]["guess"]
    m = {"act": "answer", "by": "Bram", "to": "Nora", "about": "star_lens", "tips": [tips["Smithy"]]}
    assert "maybe look at: Smithy" in talk_tags.render([m], 1.0, raw=True)[0]["text"]
    assert "guess" in talk_tags.line_of(m, 1.0)
    leads.pass_on(star, "Bram", "Nora", [tips["Smithy"]], t=1.0)
    conf = star.run_query("MATCH ()-[e:EXPECTS {who: 'Nora', rel: 'told'}]->(:Location {name: 'Smithy'}) "
                          "RETURN e.conf AS c")[0]["c"]
    assert conf == leads.GUESS < leads.HEARSAY


@pytest.mark.parametrize("tip, guess", [
    ({"where": "Mill", "rel": "has", "kind": "star_lens"}, False), ({"where": "Mill", "rel": "has", "kind": "lantern_frame"}, True),
    ({"where": "Mill", "rel": "fact", "kind": "star_lens"}, True), ({"who": "Bram", "rel": "knows", "kind": "lantern_frame"}, False)])
def test_what_counts_as_a_guess(tip, guess):
    import leads

    assert leads.is_guess(tip, "star_lens") == guess
