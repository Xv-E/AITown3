"""大目标：大模型想要达成什么、分几个阶段（agent/ambition.py），照他知道的核对，成没成看世界。"""

from __future__ import annotations

import json
import time

import pytest

import ambition
import knowledge
import todos

ME = "Nora"


@pytest.fixture
def star(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("lab_star_room"), clear=True)
    for t in todos.load(world, ME):  # 拿掉世界里写好的 aims：没有想做的事
        todos.close(world, ME, todos.key(t))
    return world


@pytest.fixture
def answers(monkeypatch):
    """大模型依次这样回答；返回它收到的提示词。"""
    import llm_router

    said, asked = [], []

    def model(prompt, **_k):
        asked.append(prompt)
        return json.dumps(said.pop(0)) if said else "??"

    monkeypatch.setattr(llm_router, "invoke_primary", model)
    monkeypatch.setattr(llm_router, "primary_available", lambda: True)
    model.said, model.asked = said, asked
    return model


def _plan(do, to=None, about=None, **more):
    return {"goal": "Find out what Vera left", "why": "She was my aunt", "next": {"do": do, "to": to, "about": about, **more}}


READ = {"of": ME, "state": "knows", "value": "LastLetter"}


def _at(place):
    return {"of": ME, "state": "at", "value": place}


def test_only_what_they_know_can_be_part_of_a_goal(star):
    k = ambition.known(star, ME)
    assert ambition.clean({"state": "knows", "value": "lastletter"}, k)[0] == READ
    for bad in (_at("StarRoom"), {"state": "has", "value": "BoneKey"}, {"state": "has", "value": "dragon"}, {"of": "Vera", "state": "at", "value": "Quay"},
                {"of": "LastLetter", "state": "locked", "value": False}, {"state": "happy", "value": True}, {}, "x"):
        stage, why = ambition.clean(bad, k)
        assert stage is None and why


def test_what_a_place_gives_can_be_wanted_but_not_the_place_itself(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("riverbend"), clear=True)
    k = ambition.known(world, "Kai")
    assert ambition.clean({"state": "has", "value": "logs", "count": 3}, k)[0] == {
        "of": "Kai", "state": "has", "value": "kind:log", "count": 3}
    assert {"stone", "axe"} <= k["kinds"] and "woodlot" not in k["kinds"]  # 有石头和柴就做得出斧头
    assert ambition.clean({"state": "has", "value": "Woodlot"}, k) == (None, "Woodlot cannot be picked up")
    assert ambition.clean({"of": "Woodlot", "state": "stock", "value": 9}, k)[0] is None  # 会自己长的不算


def test_a_state_takes_only_a_value_of_its_kind():
    k = {"me": ME, "people": {"Lia"}, "places": {"Quay"}, "kinds": {"bread"}, "things": {"Gate": {"state": {"locked": True}}}}
    ok = {"of": "Gate", "state": "locked"}
    assert ambition.clean({**ok, "value": "false"}, k)[0]["value"] is False
    assert ambition.clean({**ok, "value": 3}, k)[0] is None
    assert ambition.clean({"of": "Gate", "state": "has", "value": "Lia"}, {**k, "people": {"Lia"}})[0]["of"] == "Lia"  # 说反了
    lia = ambition.clean({"of": "lia", "state": "has", "value": "bread", "count": 2}, k)[0]  # 别人的状态也写得出
    assert ambition.text(lia) == "Lia · has · bread × 2"
    assert ambition.goal_of(None, ME, lia)["conditions"] == [{"op": "has_item", "person": "Lia", "item": "kind:bread", "count": 2}]
    assert ambition.clean({"of": "Lia", "state": "at", "value": "Quay"}, k)[0] is None  # 去哪由她自己定


def test_the_model_gets_one_more_try_and_is_told_why(star, answers):
    answers.said += [_plan("go", "StarRoom"), _plan("look", "LastLetter")]
    got = ambition.think(star, ME, "There is no goal yet.")
    assert [{**x, "had": 0} for x in got["stages"]] == [{**READ, "had": 0}]
    assert "StarRoom is not a known place" in answers.asked[1]
    assert "StarRoom" not in answers.asked[0].split("Places they know")[1]  # 他不知道的不给它看
    answers.said += [_plan("go", "Moon")] * 3
    assert ambition.think(star, ME, "x") is None
    assert ambition.think(star, ME, "x") is None  # 答非所问


def test_what_finishes_the_goal_is_done_once_they_know_enough(star, answers):
    """够了就直接去了结；还不够、或者了结不了，就先办眼下缺的那件。"""
    knowledge.know_places(star, ME, ["Chapel"])
    star.run_query("MATCH (:Person {name: $n})-[r:VISITED]->(:Location {name: 'Chapel'}) DELETE r", n=ME)
    for enough, end, value in ((True, "Chapel", "Chapel"), (False, "Chapel", "LastLetter"), ("no", "Chapel", "LastLetter"), (True, "Moon", "LastLetter")):
        answers.said.append({**_plan("look", "LastLetter"), "enough": enough, "end": {"do": "go", "to": end}})
        assert ambition.think(star, ME, "x")["stages"][0]["value"] == value, (enough, end)


def test_what_did_not_work_is_not_taken_up_again_at_once(star, answers):
    ambition.adopt(star, ME, {"want": "w", "why": "", "stages": [READ]}, now=0.0)
    knowledge.know_places(star, ME, ["Chapel"])
    star.run_query("MATCH (:Person {name: $n})-[r:VISITED]->(:Location {name: 'Chapel'}) DELETE r", n=ME)
    answers.said += [_plan("look", "LastLetter"), _plan("go", "Chapel")]
    assert ambition.think(star, ME, "Hours have gone by")["stages"][0]["value"] == "Chapel"
    assert "is what has not worked" in answers.asked[1]


def test_an_answer_whose_meaning_is_clear_is_taken(star):
    k, read = ambition.known(star, ME), {"of": ME, "state": "does", "value": "read", "args": ["LastLetter"]}
    for said in ({"of": ME, "state": "reads", "value": "LastLetter"}, {"of": "LastLetter", "state": "read", "value": True},
                 {"of": ME, "state": "does", "value": "read LastLetter"}, {"of": ME, "state": "read", "args": "LastLetter"}):
        assert ambition.clean(said, k) == (read, "")


def test_a_thing_with_nothing_left_on_it_is_not_asked_after(star, answers):
    """在哪早知道、又没有没读过的：不去问「它在哪」，要重想。"""
    knowledge.learn(star, ME, {"LampBench": ("Quay", None)}, t=1.0)
    answers.said += [_plan("look", "LampBench"), _plan("read", "LastLetter")]  # read 也认
    assert [s["value"] for s in ambition.think(star, ME, "x")["stages"]] == ["LastLetter"]
    assert "nothing more to find out from LampBench" in answers.asked[-1]


def test_stages_go_on_the_list_one_after_another(star):
    stages = [READ, _at("StarRoom")]
    assert ambition.adopt(star, ME, {"want": "w", "why": "y", "stages": stages}, now=1.0)
    assert [t["goal"]["conditions"][0]["about"] for t in todos.load(star, ME)] == ["LastLetter"]
    assert ambition.advance(star, ME, now=2.0) == ""
    knowledge.learn_facts(star, ME, ["WhatWaitsInTheStarRoom"])
    knowledge.know_places(star, ME, ["StarRoom"])
    assert ambition.advance(star, ME, now=3.0) == "Next stage: Nora · at · StarRoom"
    assert [t["goal"]["target_entity"] for t in todos.load(star, ME)] == ["StarRoom"]
    star.run_query("MATCH (p:Person {name: $n})-[r:LOCATED_AT]->(), (l:Location {name: 'StarRoom'}) DELETE r "
                   "MERGE (p)-[:LOCATED_AT]->(l)", n=ME)
    assert ambition.advance(star, ME, now=4.0) == "Done: Nora at StarRoom"
    assert todos.load(star, ME) == []
    assert ambition.due(star, ME, now=1.5) == ""  # 刚想过
    assert ambition.due(star, ME, now=6.0) == "The last thing they set out to do is done."


def _put(world, place):
    world.run_query("MATCH (p:Person {name: $n})-[r:LOCATED_AT]->(), (l:Location {name: $l}) DELETE r MERGE (p)-[:LOCATED_AT]->(l)", n=ME, l=place)


def test_what_is_already_achieved_is_not_set_again(star, answers):
    _put(star, "Chapel")
    ambition.adopt(star, ME, {"want": "See the chapel", "why": "", "stages": [_at("Chapel")]}, now=0.0)
    assert ambition.load(star, ME)["done"]
    _put(star, "Quay")
    knowledge.know_places(star, ME, ["Chapel"])
    answers.said += [_plan("go", "Chapel"), _plan("look", "LastLetter")]
    assert [x["state"] for x in ambition.think(star, ME, "x")["stages"]] == ["knows"]
    assert "do not repeat: go to Chapel" in answers.asked[0].replace("Nora at ", "go to ") and "done before" in answers.asked[1]


def test_going_back_somewhere_needs_something_to_do_there(star, answers):
    """去过的地方：没有知道能做的，要它说清去做什么；实在要去，最后也照去。"""
    knowledge.know_places(star, ME, ["Chapel"])
    star.run_query("MATCH (p:Person {name: $n}), (l:Location {name: 'Chapel'}) MERGE (p)-[:VISITED]->(l)", n=ME)
    answers.said += [_plan("go", "Chapel")] * 3
    assert [ambition.text(s) for s in ambition.think(star, ME, "x")["stages"]] == ["Nora · at · Chapel"]
    assert "say what to do" in answers.asked[1]


def test_finding_out_about_a_place_goes_by_the_clues_and_ends_with_news_of_it(star):
    from goal_feasibility import assess_goal

    knowledge.know_places(star, ME, ["StarRoom"])
    ambition.adopt(star, ME, {"want": "w", "why": "", "stages": [{"of": ME, "state": "knows", "value": "StarRoom"}]}, now=0.0)
    todo = todos.load(star, ME)[0]
    assert todo["text"] == "Find out about StarRoom"
    res = assess_goal(star, ME, todos.goal_of(todo))
    assert not res.ok and {"kind": "unread", "what": "LastLetter"} in res.gaps
    knowledge.learn_facts(star, ME, ["WhatWaitsInTheStarRoom"])
    assert ambition.advance(star, ME, now=2.0) == "Done: look into StarRoom"


def test_when_to_think_again(star):
    assert ambition.due(star, ME, now=0.0) == "There is no goal yet."
    ambition.adopt(star, ME, None, now=0.0)  # 没想出来：过一阵再问
    assert ambition.due(star, ME, now=80.0) == "" != ambition.due(star, ME, now=160.0)
    ambition.adopt(star, ME, {"want": "w", "why": "", "stages": [READ]}, now=80.0)
    assert ambition.due(star, ME, now=200.0) == ""
    assert "look into LastLetter" in ambition.due(star, ME, now=400.0)
    assert "You lost 5 HP" in ambition.due(star, ME, now=200.0, events=["You lost 5 HP"])


def test_a_new_goal_takes_the_old_stage_off_the_list_but_not_their_own_wish(star):
    import intents

    ambition.adopt(star, ME, {"want": "w", "why": "", "stages": [READ]}, now=0.0)
    ambition.adopt(star, ME, {"want": "v", "why": "", "stages": [_at("Inn")]}, now=1.0)
    assert [t["goal"]["target_entity"] for t in todos.load(star, ME)] == ["Inn"]
    intents.park(star, ME, {"goal": "Go to location", "target_entity": "Inn"}, missing="the way", now=1.0)
    ambition.adopt(star, ME, {"want": "v2", "why": "", "stages": [_at("Inn")]}, now=1.0)
    assert [i["missing"] for i in intents.load(star, ME)] == ["the way"]  # 还是同一件：卡在哪没忘
    intents.ensure(star, ME, {"goal": "Go to location", "target_entity": "Mill"}, now=1.0)
    ambition.adopt(star, ME, {"want": "u", "why": "", "stages": [_at("Mill")]}, now=2.0)
    ambition.adopt(star, ME, None, now=3.0)
    ambition.adopt(star, ME, {"want": "t", "why": "", "stages": [READ]}, now=4.0)
    assert {t["goal"].get("target_entity") for t in todos.load(star, ME)} == {"Mill", None}


def test_several_of_a_kind_are_fetched_one_by_one_until_there_are_enough(star):
    def more():
        star.run_query("MATCH (p:Person {name: $n}) CREATE (p)-[:HAS_ITEM]->(:Item {name: 'L' + randomUUID(), item_kind: 'log'})", n=ME)

    ambition.adopt(star, ME, {"want": "w", "why": "", "stages": [{"of": ME, "state": "has", "value": "kind:log", "count": 2}]}, now=0.0)
    more()
    todos.close(star, ME, todos.key(todos.load(star, ME)[0]), status="done")
    assert ambition.advance(star, ME, now=250.0) == "" and len(todos.load(star, ME)) == 1  # 还差一件：接着弄
    assert ambition.due(star, ME, now=350.0) == ""  # 又多了一件，不算卡着
    more()
    assert ambition.advance(star, ME, now=400.0) == "Done: Nora has log x2"


@pytest.mark.parametrize("mode, asks", [("voice", True), ("rules", False)])
def test_only_the_voice_mode_asks_the_model(star, answers, mode, asks):
    from agent_profile import AgentProfile
    from game_loop import GameLoop

    answers.said.append(_plan("look", "LastLetter"))
    loop = GameLoop(star, verbose=False, plan_workers=1)
    loop.mode = mode
    loop.add_agent(AgentProfile.from_world(star, ME), force_mock=True)
    state = loop.get_agent_state(ME)
    for _ in range(40):
        loop.tick(0.5)
        if ambition.load(star, ME).get("want"):
            break
        time.sleep(0.1)
    assert bool(answers.asked) == asks
    assert any(h["text"].startswith("New goal: Find out") for h in state.history) == asks


def test_it_can_be_turned_off_or_kept_to_some(monkeypatch):
    for env, nora, bram in (("", True, True), ("0", False, False), ("Nora", True, False)):
        monkeypatch.setenv("AITOWN3_AMBITION", env)
        assert (ambition.enabled("Nora"), ambition.enabled("Bram")) == (nora, bram)


class Remembers:
    """假记忆：list 从旧到新，search 只按类别挑。"""

    def __init__(self, *rows):
        self.rows = [{"text": x, "metadata": {"type": kind, "t": float(i)}} for i, (kind, x) in enumerate(rows)]

    def list(self, _who):
        return self.rows

    def search(self, _who, _query, top_k=5, where=None):
        return [{**r, "distance": 0.1} for r in self.rows if r["metadata"]["type"] == (where or {}).get("type")][:top_k]


def test_what_they_have_been_through_is_weighed_too(star, answers):
    import dossier

    dossier.seed(star, ME, "Milo", summary="Milo cheated me over a lamp")
    mem = Remembers(("dialogue", "Milo told you: the lamp is worthless"), ("action", "move(Nora, Inn, Quay) -> ok"),
                    *[("observation", f"The sea was rough, night {i}") for i in range(30)])
    answers.said.append(_plan("look", "LastLetter"))
    assert ambition.think(star, ME, "There is no goal yet.", memory=mem)["stages"]
    prompt = answers.asked[0]
    assert "the lamp is worthless" in prompt and "Milo cheated me over a lamp" in prompt
    assert "move(Nora" not in prompt, "walking about is no experience"
    assert prompt.count("The sea was rough") < ambition.MEMORIES


def test_a_memory_that_fails_does_not_stop_the_thinking(star, answers):
    answers.said.append(_plan("look", "LastLetter"))
    assert ambition.think(star, ME, "x", memory=object())["stages"]


def test_what_people_spoke_of_can_be_wanted(world, answers):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("riverbend"), clear=True)
    bread = _plan("give", "Lia", "bread", count=2)
    answers.said += [bread] * 3
    assert "bread" not in ambition.known(world, "Kai")["kinds"] and ambition.think(world, "Kai", "x") is None
    answers.said += [bread] * 3
    got = ambition.think(world, "Kai", "x", memory=Remembers(("promise", "I promised Lia two loaves of bread")))
    assert [ambition.text(s) for s in got["stages"]] == ["Lia · has · bread × 2"]


def _riverbend(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("riverbend"), clear=True)
    world.run_query("UNWIND range(1, 2) AS i MATCH (p:Person {name: 'Kai'}) "
                    "CREATE (p)-[:HAS_ITEM]->(:Item {name: 'KaisLoaf' + i, item_kind: 'food', archetype: 'bread', portable: true})")


def test_a_thing_meant_for_someone_ends_in_their_hands(world, answers):
    _riverbend(world)
    mem = Remembers(("promise", "I promised Lia two loaves of bread"))
    for give in (_plan("give", "lia", "bread", count=2), _plan("give", "bread", "Lia", count=2)):  # 说反了也认
        answers.said.append(give)
        got = ambition.think(world, "Kai", "x", memory=mem)
        assert [ambition.text(s) for s in got["stages"]] == ["Lia · has · bread × 2"], "he has it already: handing over is what is left"
    answers.said += [_plan("give", "nobody I know", "bread"), _plan("get", "bread", count=2), _plan("give")]
    assert ambition.think(world, "Kai", "x", memory=mem) is None


def test_the_rules_carry_it_over_and_it_counts_only_when_they_have_it(world, monkeypatch):
    from agent_profile import AgentProfile
    from game_loop import GameLoop

    _riverbend(world)
    monkeypatch.setenv("AITOWN3_AMBITION", "0")  # 大模型不插手：只看规则送不送得到
    world.run_query("MATCH (p:Person {name: 'Lia'}) SET p.brain = 'routine'")
    end = {"of": "Lia", "state": "has", "value": "kind:bread", "count": 2}
    ambition.adopt(world, "Kai", {"want": "Bring Lia bread", "why": "", "stages": [end]}, now=0.0)
    assert not ambition.load(world, "Kai").get("done")
    loop = GameLoop(world, verbose=False, plan_workers=1)
    loop.mode = "rules"
    for n in ("Kai", "Lia"):
        loop.add_agent(AgentProfile.from_world(world, n), force_mock=True)
    count = "MATCH (:Person {name: 'Lia'})-[:HAS_ITEM]->(i:Item) WHERE i.name STARTS WITH 'KaisLoaf' RETURN count(i) AS n"
    said = ""
    for _ in range(400):
        loop.tick(0.5)
        had = world.run_query(count)[0]["n"]
        said = ambition.advance(world, "Kai", now=loop.sim_time)
        assert not said or had == 2, "not before she has both"
        if said:
            break
    assert said == "Done: Lia has bread x2", [h["text"] for h in loop.get_agent_state("Kai").history][-15:]


@pytest.fixture
def village(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("riverbend"), clear=True)
    from graph_ops import apply_op

    apply_op(world, {"op": "spawn_item", "archetype": "workshop_site", "located_at": "Village"}, {})  # 开局以后公告板才立起来
    knowledge.observe(world, "Kai", "Village")
    return world


def test_the_wish_they_were_given_stays_when_the_goal_of_the_moment_changes(village, answers):
    village.run_query("MATCH (p:Person {name: 'Lia'}) SET p.goal = 'Sleep'")
    ambition.think(village, "Lia", "There is no goal yet.")
    assert "Wants: Make sure nobody goes hungry" in answers.asked[0]


def test_what_a_site_still_needs_can_be_brought_to_it(village, answers):
    answers.said.append(_plan("use", "WorkshopSite", "log", count=2))
    got = ambition.think(village, "Kai", "There is no goal yet.")
    assert "takes log / stone" in answers.asked[0]
    s = got["stages"][0]
    assert (s["args"], s["times"], ambition.words(s)) == (["WorkshopSite", "log"], 2, "use log on WorkshopSite x2")
    ambition.adopt(village, "Kai", got, now=0.0)
    assert [t["goal"]["item_kind"] for t in todos.load(village, "Kai") if t["goal"].get("goal") == "Use item on"] == ["log"]
    for n, args in enumerate((["Kai", "Stone", "WorkshopSite"], ["Kai", "Log", "WorkshopSite"], ["Kai", "Log_2", "WorkshopSite"])):
        assert not ambition.met(village, "Kai", ambition.load(village, "Kai")["stages"][0]), n
        ambition.did(village, "Kai", "use_on", args)
    assert ambition.advance(village, "Kai", now=1.0).startswith("Done")


@pytest.mark.parametrize("said", [("use", "log", "WorkshopSite"), ("give", "WorkshopSite", "log"), ("give", "log", "WorkshopSite"), ("use", "WorkshopSite", "logs")])
def test_other_ways_of_saying_it(village, answers, said):
    answers.said.append(_plan(*said))
    assert ambition.think(village, "Kai", "There is no goal yet.")["stages"][0]["args"] == ["WorkshopSite", "log"]


def test_a_site_that_needs_no_more_logs_takes_only_stone(village):
    village.run_query("MATCH (i:Item {name: 'WorkshopSite'}) SET i.need_log = 0")
    knowledge.observe(village, "Kai", "Village")
    assert ambition._takes(village, ambition.known(village, "Kai"), "WorkshopSite") == ["stone"]
