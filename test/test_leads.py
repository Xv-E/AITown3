"""按联系找人、找地方（agent/leads.py），在真的 Neo4j 上（测试库，diner 世界）。"""

from __future__ import annotations

import pytest

from test_deal_deps import _paths, town  # noqa: F401  (fixture)

ME = "Oskar"


@pytest.fixture
def small(town):
    """Oskar 只知道一条路上的四个地方，认识两个人：Fay（懂 produce，手上什么都没有）和 Abe（没关系）。"""
    w = town
    w.run_query("MATCH (:Person {name: $m})-[r:KNOWS|LAST_SAW|REGARD|EXPECTS]->() DELETE r", m=ME)
    w.run_query("MATCH (p:Person {name: $m}) SET p.knows_all = false", m=ME)
    w.run_query("UNWIND range(0, 3) AS i CREATE (:Location {name: 'P' + i})")
    w.run_query("UNWIND range(0, 2) AS i MATCH (a:Location {name: 'P' + i}) MATCH (b:Location {name: 'P' + (i + 1)}) "
                "CREATE (a)-[:ADJACENT_TO]->(b) CREATE (b)-[:ADJACENT_TO]->(a)")
    w.run_query("MATCH (p:Person {name: $m})-[r:LOCATED_AT]->() DELETE r", m=ME)
    w.run_query("MATCH (p:Person {name: $m}) MATCH (l:Location {name: 'P0'}) CREATE (p)-[:LOCATED_AT]->(l)", m=ME)
    w.run_query("MATCH (p:Person {name: $m}) MATCH (l:Location) WHERE l.name IN ['P0', 'P1', 'P2', 'P3'] "
                "CREATE (p)-[:KNOWS {seen: true}]->(l)", m=ME)
    for n, at in (("Abe", "P1"), ("Fay", "P2")):
        w.run_query("MATCH (l:Location {name: $l}) CREATE (:Person {name: $n, hp: 100})-[:LOCATED_AT]->(l)",
                    n=n, l=at)
        w.run_query("MATCH (a:Person {name: $m}) MATCH (b:Person {name: $n}) CREATE (a)-[:LAST_SAW {loc: $l, t: 0}]->(b)",
                    m=ME, n=n, l=at)
    import leads
    from knowledge import add_fact

    add_fact(w, "GoodSoil", "Baskets of produce keep best in the dark.", known_by=["Fay"])
    leads.meet(w, ME, ["Abe", "Fay"])
    return w


def _names(got):
    return [x.get("who") or x.get("where") for x in got]


def test_kinds_are_linked_by_how_things_are_made(town):
    import leads

    near = leads.related(["dish"])
    assert near["dish"] == 1 and 0 < near["produce"] < 1
    assert "produce_patch" in near and near["produce_patch"] < near["produce"]


def test_the_one_who_has_to_do_with_it_is_suggested_and_not_the_other(small):
    import leads

    [x] = leads.suggest(small, ME, ["produce"])
    assert (x["who"], x["at"], x["rel"], x["hops"]) == ("Fay", "P2", "knows", 2)
    assert leads.gaps(small, ME, ["produce"])[0] == {
        "kind": "ask", "what": "Fay", "about": "produce", "why": "knows about produce"}


def test_facts_get_their_kinds_from_the_words_or_from_tags(small):
    import knowledge
    import leads

    knowledge.add_fact(small, "Spot", "他年轻时天天去河边", tags=["Produce"], known_by=["Abe"])
    knowledge.add_fact(small, "Weather", "It rained all week.", known_by=["Abe"])
    got = {r["n"]: r["k"] for r in small.run_query("MATCH (f:Fact) WHERE f.name IN ['GoodSoil', 'Spot', 'Weather'] "
                                                   "RETURN f.name AS n, f.kinds AS k")}
    assert got == {"GoodSoil": ["produce"], "Spot": ["produce"], "Weather": []}
    assert {x["who"] for x in leads.suggest(small, ME, ["produce"])} == {"Fay"}, "没再见到 Abe，还不知道他懂了这个"
    leads.meet(small, ME, ["Abe"])
    assert {x["who"] for x in leads.suggest(small, ME, ["produce"])} == {"Abe", "Fay"}


def test_a_secret_does_not_give_them_away(small):
    import knowledge
    import leads

    knowledge.add_fact(small, "Stash", "Abe hides stolen produce in P3.", secret_level=2, known_by=["Abe"])
    leads.meet(small, ME, ["Abe"])
    assert _names(leads.suggest(small, ME, ["produce"])) == ["Fay"]
    knowledge.learn_facts(small, ME, ["Stash"])  # 她自己知道了：话里的人和地方都算
    rel = {x.get("who") or x.get("where"): x["rel"] for x in leads.links(small, ME, ["produce"]) if x["score"] > 0}
    assert rel == {"Fay": "knows", "Abe": "fact", "P3": "fact"}


def test_owning_skill_and_workplace_link_people_and_add_up(small):
    import knowledge
    import leads

    assert all(x["rel"] != "skill" for x in leads.links(small, ME, ["dish"]))
    small.run_query("MATCH (p:Person {name: 'Abe'}) SET p.skills = '{\"cooking\": 2}'")
    leads.meet(small, ME, ["Abe"])
    skill = next(x for x in leads.links(small, ME, ["dish"]) if x.get("who") == "Abe")
    assert skill["rel"] == "skill"
    small.run_query("MATCH (m:Person {name: $m}) MATCH (a:Person {name: 'Abe'}) MATCH (l:Location {name: 'P1'}) "
                    "CREATE (s:Item {name: 'AbeStove', item_kind: 'stove', archetype: 'stove', portable: false}) "
                    "CREATE (s)-[:LOCATED_AT]->(l) CREATE (a)-[:OWNS]->(s) CREATE (a)-[:WORKS_AT]->(l) "
                    "CREATE (s)-[:MADE_BY]->(a)", m=ME)
    knowledge.observe(small, ME, "P1", t=1, places=True)
    more = next(x for x in leads.links(small, ME, ["dish"]) if x.get("who") == "Abe")
    assert more["rel"] == "skill" and skill["score"] < more["score"] < 1


def _has(w, place, kind="produce"):
    return [r["n"] for r in w.run_query("MATCH (:Person {name: $m})-[e:EXPECTS {rel: 'has', kind: $k}]->({name: $p}) "
                                        "RETURN e.n AS n", m=ME, k=kind, p=place)]


def test_many_of_a_kind_are_one_link_kept_up_as_things_change(small):
    import knowledge

    small.run_query("MATCH (l:Location {name: 'P1'}) UNWIND range(1, 50) AS i "
                    "CREATE (:Item {name: 'Basket' + i, item_kind: 'produce', archetype: 'produce'})-[:LOCATED_AT]->(l)")
    knowledge.observe(small, ME, "P1", t=1, places=True)
    assert _has(small, "P1") == [50]
    small.run_query("MATCH (i:Item {name: 'Basket1'})-[r:LOCATED_AT]->() MATCH (l:Location {name: 'P2'}) "
                    "DELETE r CREATE (i)-[:LOCATED_AT]->(l)")
    knowledge.observe(small, ME, "P2", t=2, places=True)
    assert _has(small, "P2") == [1] and _has(small, "P1") == [49], "那件在这里了，那边就少一件"
    knowledge.learn(small, ME, {"Basket1": ("P3", None), "Basket2": ("P3", None)}, source="told:Fay")
    assert _has(small, "P3") == [2] and _has(small, "P2") == [] and _has(small, "P1") == [48]
    small.run_query("MATCH (i:Item)-[:LOCATED_AT]->(:Location {name: 'P1'}) DETACH DELETE i")
    knowledge.observe(small, ME, "P1", t=3, places=True)
    assert _has(small, "P1") == []


def test_looking_again_at_the_same_place_writes_nothing(small, monkeypatch):
    import knowledge

    knowledge.observe(small, ME, "P2", t=1, places=True)
    asked, run = [], small.run_query
    monkeypatch.setattr(small, "run_query", lambda q, **kw: (asked.append(q), run(q, **kw))[1])
    knowledge.observe(small, ME, "P2", t=2, places=True)
    assert asked and not [q for q in asked if any(w in q for w in ("MERGE", "CREATE", "DELETE", "SET "))]


def test_an_impression_is_old_until_she_sees_them_again(small):
    import leads

    small.run_query("MATCH (p:Person {name: 'Abe'}) SET p.sells = ['produce']")
    leads.meet(small, ME, ["Abe"])
    assert _names(leads.suggest(small, ME, ["produce"]))[0] == "Abe"
    small.run_query("MATCH (p:Person {name: 'Abe'}) SET p.sells = []")
    assert "Abe" in _names(leads.suggest(small, ME, ["produce"]))
    leads.meet(small, ME, ["Abe"])
    assert "Abe" not in _names(leads.suggest(small, ME, ["produce"]))


def test_an_old_save_gets_the_links_once(small):
    import leads

    before = {(x.get("who") or x.get("where")): x["score"] for x in leads.links(small, "Marta", ["dish"])}
    small.run_query("MATCH ()-[e:EXPECTS]->() DELETE e")
    small.run_query("MATCH ()-[s:LAST_SAW]->() REMOVE s.sig")
    small.run_query("MATCH (:Person)-[k:KNOWS]->(:Location) REMOVE k.sig")
    small.run_query("MATCH (m {name: 'WorldMeta'}) REMOVE m.links_v")
    assert leads.links(small, "Marta", ["dish"]) == []
    assert leads.backfill(small) > 0 and leads.backfill(small) == 0
    before.pop("Oskar", None)  # 他知道的事在 fixture 里抹掉了：补的时候照现在的样子
    assert before and set(before) <= {x.get("who") or x.get("where") for x in leads.links(small, "Marta", ["dish"])}


def test_one_who_knows_everything_uses_the_truth(small):
    import leads

    small.run_query("MATCH (p:Person {name: $m}) SET p.knows_all = true", m=ME)
    small.run_query("MATCH ()-[e:EXPECTS]->() DELETE e")
    got = {x.get("who") or x.get("where"): x["rel"] for x in leads.links(small, ME, ["dish"])}
    assert got["Ren"] == "skill" and got["Fay"] == "knows" and got["Diner"] == "has"


def test_a_place_heard_of_comes_up_until_it_was_looked_at(small):
    import knowledge
    import leads

    small.run_query("MATCH (:Person {name: $m})-[k:KNOWS]->(:Location {name: 'P3'}) SET k.seen = false", m=ME)
    assert _names(leads.suggest(small, ME, ["produce"])) == ["Fay"]  # 有线索时不提没联系的地方
    assert [(x["where"], x["hops"]) for x in leads.suggest(small, ME, ["dish"], now=0) if "where" in x] == []
    assert _names(leads.suggest(small, ME, ["cash"])) == ["P3"]  # 一条线索都没有才去没看过的
    assert leads.pass_on(small, "Fay", ME, [{"about": "produce", "where": "P3"}]) == []  # Fay 自己都不知道这个地方
    knowledge.know_places(small, "Fay", ["P3"])
    assert leads.pass_on(small, "Fay", ME, [{"about": "produce", "where": "p3"}], t=5)
    assert {x["where"]: x["rel"] for x in leads.suggest(small, ME, ["produce"]) if "where" in x} == {"P3": "told"}
    knowledge.observe(small, ME, "P3", t=6, places=True)
    assert "P3" not in _names(leads.suggest(small, ME, ["produce"]))


def test_made_up_people_places_and_kinds_are_not_kept(small):
    import knowledge
    import leads

    knowledge.know_places(small, "Fay", ["P3"])
    before = knowledge.mark(small, ME)
    assert leads.pass_on(small, "Fay", ME, [
        {"about": "produce", "who": "Old Ahai"}, {"about": "produce", "where": "Atlantis"},
        {"about": "moonbeams", "where": "P3"}, {"about": "produce", "who": "Fay"}]) == []
    assert knowledge.mark(small, ME) == before
    assert leads.tips_list("nonsense") == [] and leads.tips_list([{"about": "fish"}, 3]) == []


def test_a_name_said_aloud_counts_even_without_a_tips_list(small):
    import asking
    import leads

    asking.set_topic(small, "Abe", ME, leads.topic("produce"), now=1, about="produce")
    said = [{"speaker": ME, "text": "Try Fay, or go to Atlantis."}]
    assert leads.spoken_tips(small, ME, "Abe", said) == [{"about": "produce", "who": "Fay"}]
    assert leads.spoken_tips(small, ME, "Fay", said) == []  # 不是来打听的


def test_asked_once_is_enough_for_a_day(small):
    import leads

    leads.asked(small, ME, "Fay", "produce", t=10, useful=False)
    assert leads.suggest(small, ME, ["produce"], now=20) == []
    [x] = leads.suggest(small, ME, ["produce"], now=10 + leads.ASK_AGAIN)
    assert x["who"] == "Fay" and x["score"] < 0.3  # 上次没用：还会想到，但没那么靠前


def test_she_goes_where_she_last_saw_them_not_where_they_are(small):
    import knowledge
    import leads
    from goal_planner import _plan_gain_information

    small.run_query("MATCH (p:Person {name: 'Fay'})-[r:LOCATED_AT]->() DELETE r")
    small.run_query("MATCH (p:Person {name: 'Fay'}) MATCH (l:Location {name: 'P3'}) CREATE (p)-[:LOCATED_AT]->(l)")
    plan = _plan_gain_information(small, ME, "Fay", "produce").plan
    assert plan[-1][1] == [ME, "Fay", "P2"]
    knowledge.observe(small, ME, "P2", t=3, places=True)
    assert leads.whereabouts(small, ME, "Fay") == (True, "")
    assert not _plan_gain_information(small, ME, "Fay", "produce").success
    assert leads.suggest(small, ME, ["produce"]) == []
    leads.saw_move(small, "Fay", "P3", "P0", t=4)  # 她就在 P0，看着 Fay 走进来
    assert leads.whereabouts(small, ME, "Fay") == (True, "P0")


def test_watching_someone_make_a_thing_links_them_to_it(small):
    import leads
    from content import get_content

    content = get_content()
    name = next(n for n, s in content.actions.items() if (s.get("rpg") or {}).get("system") in ("gather", "craft"))
    rpg = content.actions[name]["rpg"]
    made = rpg.get("yield") or rpg.get("output")
    kind = leads.canon(made.get("archetype") or made.get("item_kind"))
    for t in (1, 2):
        leads.saw_doing(small, "Abe", name, "P0", t=t)
    [e] = small.run_query("MATCH (:Person {name: $m})-[e:EXPECTS]->(:Person {name: 'Abe'}) "
                          "RETURN e.kind AS k, e.rel AS r, e.strength AS s", m=ME)
    assert (e["k"], e["r"]) == (kind, "does") and e["s"] > leads.SEEN_DOING


def test_the_one_who_fits_is_asked_for_help_first(small):
    import asking

    small.run_query("MATCH (p:Person) WHERE NOT p.name IN [$m, 'Abe', 'Fay'] "
                    "OPTIONAL MATCH (p)-[r:LOCATED_AT]->() DELETE r", m=ME)
    assert asking.askable(small, ME, "produce", now=0) == [("Fay", "P2"), ("Abe", "P1")]


def test_a_failed_get_keeps_the_structured_leads(small):
    """"拿一样东西"走后备规划：缺的那几环要带出来，不然没有线索可跟。"""
    from goal_planner import plan_for_goal

    small.run_query("MATCH (i:Item) WHERE i.item_kind = 'produce' OR i.archetype STARTS WITH 'produce' DETACH DELETE i")
    got = plan_for_goal(small, ME, {"goal": "Collect item", "target_entity": "kind:produce"})
    assert not got.success and {"kind": "ask", "what": "Fay", "about": "produce",
                                "why": "knows about produce"} in got.gaps


# ---------- 对象是图里任意一个节点 ----------

def _lost(w, who="Fay"):
    w.run_query("MATCH (:Person {name: $m})-[s:LAST_SAW]->(:Person {name: $p}) SET s.loc = ''", m=ME, p=who)


def test_a_person_is_looked_for_where_they_work_and_not_twice_a_day(small):
    import knowledge
    import leads

    small.run_query("MATCH (p:Person {name: 'Fay'}), (l:Location {name: 'P1'}) CREATE (p)-[:WORKS_AT]->(l)")
    leads.meet(small, ME, ["Fay"])
    _lost(small)
    x = leads.suggest(small, ME, ["node:Fay"], now=1)[0]
    assert (x["where"], x["rel"]) == ("P1", "haunt"), "看过的地方也要再去：人会走动"
    assert leads.gaps(small, ME, ["node:Fay"], now=1)[0]["look_for"] == "Fay"
    knowledge.observe(small, ME, "P1", t=1, places=True)
    assert "P1" not in _names(leads.suggest(small, ME, ["node:Fay"], now=2))
    assert "P1" in _names(leads.suggest(small, ME, ["node:Fay"], now=2 + leads.ASK_AGAIN))


def test_with_no_link_at_all_someone_near_is_asked_and_what_they_say_is_believed(small):
    import leads

    _lost(small)
    small.run_query("MATCH (a:Person {name: 'Abe'}), (f:Person {name: 'Fay'}) CREATE (a)-[:LAST_SAW {loc: 'P2', t: 0}]->(f)")
    assert leads.suggest(small, ME, ["node:Fay"])[0]["who"] == "Abe"
    assert leads.tell_all(small, "Abe", ME, "node:Fay", t=1) == ["Fay was last seen at P2"]
    assert leads.whereabouts(small, ME, "Fay") == (True, "P2")


def test_a_place_and_one_thing_can_be_asked_about(small):
    import knowledge
    import leads

    small.run_query("CREATE (:Location {name: 'Cave'})")
    small.run_query("MATCH (a:Location {name: 'P3'}), (b:Location {name: 'Cave'}) CREATE (a)-[:ADJACENT_TO]->(b)")
    small.run_query("MATCH (l:Location {name: 'Cave'}) CREATE (:Item {name: 'RedKey', item_kind: 'key'})-[:LOCATED_AT]->(l)")
    want = [{"op": "has_item", "person": ME, "item": "RedKey"}, {"op": "person_at", "person": ME, "location": "Cave"}]
    assert leads.sought(small, ME, want) == ["node:RedKey", "node:Cave"]
    knowledge.know_places(small, "Abe", ["Cave"])
    knowledge.learn(small, "Abe", {"RedKey": ("Cave", None)})
    assert leads.tell_all(small, "Abe", ME, "node:Cave", t=1) == ["how to get to Cave"]
    assert leads.tell_all(small, "Abe", ME, "node:RedKey", t=1) == ["RedKey is at Cave"]
    assert leads.sought(small, ME, want) == []


def test_facts_and_other_nodes_link_the_people_who_have_to_do_with_them(small):
    import knowledge
    import leads

    knowledge.add_fact(small, "WellSong", "Someone sings at P2 every night.", known_by=["Abe"])
    small.run_query("MATCH (p:Person {name: 'Fay'}) CREATE (p)-[:MEMBER_OF]->(:Faction {name: 'Lanterns'})")
    leads.meet(small, ME, ["Abe", "Fay"])
    assert _names(leads.links(small, ME, ["node:WellSong"])) == ["Abe"]
    assert _names(leads.links(small, ME, ["node:P2"]))[0] == "Abe"
    [x] = leads.links(small, ME, ["node:Lanterns"])
    assert (x["who"], leads.why(x)) == ("Fay", "has to do with Lanterns")


def test_not_knowing_where_someone_is_is_a_gap_and_not_a_walk_to_the_truth(small):
    from goal_planner import plan_for_goal

    _lost(small)
    goal = {"goal": "Gain information", "target_entity": "Fay", "topic": "the roof", "source": "llm"}
    got = plan_for_goal(small, ME, goal)
    assert not got.success and got.gaps[0]["about"] == "node:Fay"
    small.run_query("CREATE (:Location {name: 'Cave'})")
    got = plan_for_goal(small, ME, {"goal": "Go to location", "target_entity": "Cave", "source": "llm"})
    assert not got.success and "don't know where Cave is" in got.error


def test_a_question_names_what_it_is_about(small):
    import leads

    assert leads.subject_in(small, "have you seen Fay?") == "node:Fay"
    assert leads.subject_in(small, "where can I get produce") == "produce"
    assert leads.subject_in(small, "Fay is a good friend of mine") == ""
