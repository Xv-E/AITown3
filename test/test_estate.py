"""黑荆庄园（worlds/estate.json + content/estate）：侍从听主人的。
前半不连 Neo4j；后半要 Neo4j（会清空并重建测试库），都不用大模型。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MIA, ME = "Mia", "Master"


@pytest.fixture(scope="module")
def bp():
    from director import load_world

    return load_world("estate")


def test_one_llm_servant_and_a_few_people_on_a_schedule(bp):
    people = {p.name: p for p in bp.persons if p.role != "player"}
    mia = people.pop(MIA)
    assert mia.brain == "llm" and mia.verbal_tic == "喵" and mia.props["serves"] == ME
    assert len(people) == 4 and all(p.brain == "routine" and p.routine for p in people.values())
    assert len(bp.locations) >= 15 and len(bp.items) >= 40


def test_every_name_and_text_has_a_translation(bp):
    zh = json.loads((ROOT / "lang/zh/worlds/estate.json").read_text(encoding="utf-8"))
    need = [x.name for x in [*bp.locations, *bp.persons, *bp.items]]
    need += [x.description for x in bp.locations] + [f.text for f in bp.facts] + [bp.title, bp.premise]
    assert not [n for n in need if n not in zh]


@pytest.fixture
def estate(world, bp):
    from director import build_from_blueprint

    build_from_blueprint(world, bp, clear=True)
    return world


def test_everyone_stands_somewhere_on_the_map(estate):
    from spatial import person_cell, terrain_of

    t = terrain_of(estate)
    for r in estate.run_query("MATCH (p:Person)-[:LOCATED_AT]->(l:Location) RETURN p.name AS n, l.name AS l"):
        cell = person_cell(estate, r["n"])
        assert cell and t.owner_at(cell) == r["l"], r["n"]


def _put(world, who, place):
    world.run_query("MATCH (p:Person {name: $w})-[r:LOCATED_AT]->() MATCH (l:Location {name: $l}) DELETE r "
                    "CREATE (p)-[:LOCATED_AT]->(l) REMOVE p.x, p.y", w=who, l=place)


def _prop(world, who, key):
    return world.run_query("MATCH (p {name: $w}) RETURN properties(p) AS p", w=who)[0]["p"].get(key)


def _do(world, who, action, *args):
    from npc_tools import perform_action

    return perform_action(world, who, action, [who, *args])


def test_she_is_told_to_obey_her_master_and_nobody_else(estate):
    from rulebook import context

    assert any("Never refuse" in t for t in context(estate, MIA, ME))
    assert not any("Never refuse" in t for t in context(estate, MIA, "Agnes"))
    assert not any("Never refuse" in t for t in context(estate, "Agnes", ME))


def test_a_scolding_makes_her_happy_and_only_her_master_can(estate):
    assert _do(estate, ME, "scold", MIA, "GreatHall")[0]
    assert _prop(estate, MIA, "mood") == "blissful"
    _put(estate, "Agnes", "GreatHall")
    assert not _do(estate, "Agnes", "scold", MIA, "GreatHall")[0]
    assert not _do(estate, ME, "scold", "Agnes", "GreatHall")[0]


def test_she_follows_room_by_room_until_told_to_stay(estate):
    from rulebook import react

    assert react(estate, MIA) is None
    assert _do(estate, MIA, "follow", ME, "GreatHall")[0]
    _put(estate, ME, "Lake")
    assert react(estate, MIA)["plan"] == [("move", [MIA, "GreatHall", "Courtyard"])]
    assert _do(estate, MIA, "stay", "GreatHall")[0]
    assert react(estate, MIA) is None


def test_cleaning_takes_the_dust_off_and_works_on_anything(estate):
    assert _do(estate, MIA, "clean", "Piano", "GreatHall")[0]
    assert _do(estate, MIA, "clean", "Portraits", "GreatHall")[0]
    assert _prop(estate, "Portraits", "dusty") is False
    assert _do(estate, MIA, "clean", "Portraits", "GreatHall")[0]  # 叫她再擦一遍，也照擦


def test_dust_settles_again_after_half_a_day(estate):
    from rulebook import tick

    assert _do(estate, MIA, "clean", "Portraits", "GreatHall")[0]
    tick(estate, 0.0, 100.0)
    assert _prop(estate, "Portraits", "dusty") is False
    tick(estate, 100.0, 160.0)
    assert _prop(estate, "Portraits", "dusty") is True


@pytest.mark.parametrize("deed", [{"do": "go", "what": "Lake"}, {"do": "clean", "what": "Globe"},
                                  {"do": "kneel", "what": ME}, {"do": "follow", "what": ME}, {"do": "dance", "what": ""},
                                  {"do": "give", "what": "rose"}, {"do": "give", "what": "tea"},
                                  {"do": "give", "what": "apple_pie"}, {"do": "give", "what": "grilled_fish"},
                                  {"do": "give", "what": "BlackthornRing"}])
def test_an_order_becomes_something_she_can_really_do(estate, deed):
    import ability
    from dialogue_service import reply_terms

    terms = reply_terms(estate, {"will_do": [deed]}, ME, MIA)
    assert terms
    assert ability.cannot(estate, (ME, MIA), terms, skip=(ME,)) == {}
    import deals

    assert deals._translate(estate, dict(terms[0])) is not None  # noqa: SLF001


def test_what_the_master_says_is_always_answered_freely(estate, monkeypatch):
    import decision_mode
    import dialogue_service as ds

    seen = []
    monkeypatch.setattr(ds, "_llm_dialogue", lambda *a, **k: seen.append(a[2]) or {
        "lines": [{"speaker": a[2], "text": "..."}], "source": "llm"})
    import llm_service

    monkeypatch.setattr(llm_service, "get_llm_status", lambda *a, **k: {"available": True})
    ds.generate_talk_dialogue(estate, ME, MIA, "GreatHall", player_message="跪下！", talk=decision_mode.GUIDED)
    assert seen == [MIA]


def test_a_deed_that_can_never_work_is_not_promised(estate):
    """让她拿炉子奏乐：炉子不是乐器，这条不立约，免得挡着后面真要办的事。"""
    import ability

    from dialogue_service import reply_terms

    terms = reply_terms(estate, {"will_do": [{"do": "play_music", "what": "Stove"}, {"do": "play_music", "what": "Piano"},
                                             {"do": "give", "what": "tea"}]}, ME, MIA)
    assert len(terms) == 3
    assert set(ability.cannot(estate, (ME, MIA), terms, skip=(ME,))) == {0}


def _promise(world, *deeds):
    import deals
    from dialogue_service import reply_terms

    deal, note = deals.make(world, (ME, MIA), reply_terms(world, {"will_do": list(deeds)}, ME, MIA), now=0.0,
                            location="GreatHall", memory=None)
    assert deal, note


def test_sent_off_somewhere_she_no_longer_follows(estate):
    from rulebook import context

    assert _do(estate, MIA, "follow", ME, "GreatHall")[0]
    assert _do(estate, MIA, "move", "GreatHall", "Courtyard")[0]
    assert _prop(estate, MIA, "following") == ME  # 没人打发她：照样跟着
    _promise(estate, {"do": "go", "what": "Lake"}, {"do": "bark", "what": ""})
    assert any("go to Lake; bark" in t for t in context(estate, MIA))
    assert _do(estate, MIA, "move", "Courtyard", "RoseGarden")[0]
    assert not _prop(estate, MIA, "following")


def test_her_own_list_is_the_deal_not_what_the_talk_sounds_like(estate, monkeypatch):
    import agreements
    import deals
    import dialogue_service as ds

    monkeypatch.setattr(agreements, "need_extract", lambda *a, **k: True)
    monkeypatch.setattr(agreements, "extract", lambda *a, **k: [[
        deals.term("give", MIA, ME, what="tea_leaves", step=1), deals.term("give", MIA, ME, what="tea", step=2)]])
    out = {"source": "llm", "lines": [], "will_do": [{"do": "give", "what": "tea"}]}
    ds._keep_agreements(estate, None, out, ME, MIA, "GreatHall")  # noqa: SLF001
    assert out["promised"] == "tea"
    out = {"source": "llm", "lines": []}  # 她什么都没列：照旧从话里找
    ds._keep_agreements(estate, None, out, ME, MIA, "GreatHall")  # noqa: SLF001
    assert out["promised"] == "tea_leaves, tea"


def test_things_there_is_one_of_are_not_swapped_for_another(estate):
    """要戒指就得是那枚戒指：拿拖鞋来不算。"""
    import deals

    for name in ("BlackthornRing", "Slippers", "OldBrandy", "Cookbook", "Violin"):
        t = deals._translate(estate, deals.term("give", MIA, ME, what=name))  # noqa: SLF001
        kind = t["conditions"][0]["item"].removeprefix("kind:")
        same = estate.run_query("MATCH (i:Item {item_kind: $k}) RETURN i.name AS n", k=kind)
        assert [r["n"] for r in same] == [name]


def test_she_keeps_the_key_while_she_still_needs_it(estate):
    import dialogue_service as ds

    def promised(*deeds):
        out = {"source": "llm", "lines": [], "will_do": list(deeds)}
        ds._keep_agreements(estate, None, out, ME, MIA, "GreatHall")  # noqa: SLF001
        return out["promised"]

    key, ring = {"do": "give", "what": "VaultKey"}, {"do": "give", "what": "BlackthornRing"}
    assert promised(key, {"do": "go", "what": "Vault"}, ring) == "blackthornring"
    assert promised(key, {"do": "give", "what": "rose"}) == "vaultkey, rose"  # 后面用不着：钥匙照给


# ---------- 走路：一整条路顺着走，不在每个经过的地点都绕到中间 ----------

def _legs(world, plan, look_ahead):
    """照计划一步步走：[(目的地, 这一段的路)]。look_ahead=False 就是每一步只看自己。"""
    from spatial import plan_walk

    at, out = None, []
    for i, (name, args) in enumerate(plan):
        walk = plan_walk(world, MIA, name, args, start=at, after=plan[i + 1:] if look_ahead else ())
        if walk is not None:
            out.append((args[2] if name == "move" else None, walk.path))
            at = walk.dest
    return out


def _moves(*places):
    return [("move", [MIA, a, b]) for a, b in zip(places, places[1:])]


def test_passing_through_a_room_does_not_detour_to_its_middle(estate):
    from spatial import DOOR, path_length, terrain_of

    _put(estate, MIA, "Study")
    plan = _moves("Study", "Library", "GreatHall", "DiningRoom", "Kitchen") + [
        ("take_out", [MIA, "Vegetable1", "Larder", "Kitchen"])]
    legs, old = _legs(estate, plan, True), _legs(estate, plan, False)
    t = terrain_of(estate)
    for place, path in legs:  # 每一段还是停在它该到的地点里，不停在门洞里
        if place:
            assert t.owner_at(path[-1]) == place and t.kind_at(path[-1]) != DOOR
    for (_, a), (_, b) in zip(legs, legs[1:]):
        assert a[-1] == b[0]
    length = lambda got: sum(path_length(p) for _, p in got)  # noqa: E731
    print("cells", length(old), "->", length(legs))
    assert length(legs) < length(old)
    whole = [legs[0][1][0]] + [c for _, p in legs for c in p[1:]]
    assert len(whole) == len(set(whole))  # 不走回头路


def test_the_last_leg_ends_beside_what_she_came_for(estate):
    from spatial import _octile, entity_world_cells, plan_walk

    _put(estate, MIA, "DiningRoom")
    stove = ("use_on", [MIA, "Vegetable1", "Stove", "Kitchen", "Kitchen"])
    walk = plan_walk(estate, MIA, "move", [MIA, "DiningRoom", "Kitchen"], after=[stove])
    assert min(_octile(walk.dest, c) for c in entity_world_cells(estate, "Stove")) <= 1.5
    assert plan_walk(estate, MIA, *stove, start=walk.dest) is None  # 到了就能做，不用再挪


def test_nothing_planned_after_ends_at_her_own_spot(estate):
    from spatial import people_cells, plan_walk, resting_spot, terrain_of, walkable_cells

    _put(estate, MIA, "DiningRoom")
    walk = plan_walk(estate, MIA, "move", [MIA, "DiningRoom", "Kitchen"])
    assert walk.dest == resting_spot(walkable_cells(estate), terrain_of(estate), "Kitchen", MIA,
                                     avoid=people_cells(estate, besides=MIA))
