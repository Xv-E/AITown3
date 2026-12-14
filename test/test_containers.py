"""容器（箱子）：(:Item {container: true})-[:CONTAINS]->(:Item)。

放入 put_in / 取出 take_out / 搜尸体 loot 是内容动作（content/base/actions/）；
东西归谁、拿了算不算偷，都按 content/base/rules/ 的规则（和从地上捡 take 一样）。
这里只喂图形状的事实或解析蓝图，不连 Neo4j。
"""

from __future__ import annotations

import pytest

pytest.importorskip("pyswip")


def node(label, name, **props):
    from prolog_engine import atom, fact

    return [fact("g_node", label, name)] + [f"g_prop({atom(name)}, {atom(k)}, {atom(v)})" for k, v in props.items()]


def rel(t, a, b, **props):
    from prolog_engine import atom

    pairs = ", ".join(f"{atom(k)}-{atom(v)}" for k, v in props.items())
    return [f"g_rel({atom(t)}, {atom(a)}, {atom(b)}, [{pairs}])"]


def person(name, **props):
    return node("Person", name, hp=props.pop("hp", 50), **props)


def answers(facts, template, goal, now=100.0):
    import json

    from prolog_engine import fact, solve
    from rulebook import rule_files

    rows = solve(rule_files(), list(facts) + [fact("g_now", now)], f"answers_json({template}, ({goal}), J)")
    return json.loads(rows[0]["J"])


def ops(effects):
    return sorted(e["op"] for e in effects)


# ---------------------------------------------------------------------
# 规则：从箱子里拿别人的东西 = 偷
# ---------------------------------------------------------------------

def test_taking_someone_elses_thing_out_of_a_chest_is_theft():
    from prolog_engine import fact

    # 做完之后的图：Ash 手上拿着 Sage 的 Knife（原先在 Sage 的箱子里）
    facts = (person("Ash") + person("Sage") + rel("OWNS", "Sage", "Knife") + rel("HAS_ITEM", "Ash", "Knife")
             + [fact("g_sees", "Sage", "Ash")])
    effects = answers(facts, "E", "after(take_out('Ash', 'Knife', 'Chest', 'Inn'), E)")
    assert ops(effects) == ["add_prop", "interact", "link", "note", "report"]
    link = next(e for e in effects if e["op"] == "link")
    assert link["rel"] == "WITNESSED" and link["props"]["crime"] == "theft" and link["props"]["victim"] == "Sage"
    lines = answers(facts, "T", "forecast(take_out('Ash', 'Knife', 'Chest', 'Inn'), T)")
    assert "taking it is stealing" in lines


def test_taking_your_own_or_ownerless_things_out_is_not_theft():
    own = person("Ash") + rel("OWNS", "Ash", "Knife") + rel("HAS_ITEM", "Ash", "Knife")
    assert answers(own, "E", "after(take_out('Ash', 'Knife', 'Chest', 'Inn'), E)") == []
    # 没主的东西：拿出来就归拿的人（和从地上捡一样）
    loose = person("Ash") + rel("HAS_ITEM", "Ash", "Bread")
    effects = answers(loose, "E", "after(take_out('Ash', 'Bread', 'Chest', 'Inn'), E)")
    assert effects == [{"op": "link", "a": "Ash", "a_label": "Person", "b": "Bread", "b_label": "Item", "rel": "OWNS"}]
    # 主人在约定里借给你 / 准你拿（ENTRUSTED）：不算偷。交情再好，没准你拿就是偷（没有好感分）
    lent = (person("Ash") + person("Sage") + rel("OWNS", "Sage", "Knife") + rel("HAS_ITEM", "Ash", "Knife")
            + rel("ENTRUSTED", "Knife", "Ash"))
    assert answers(lent, "E", "after(take_out('Ash', 'Knife', 'Chest', 'Inn'), E)") == []
    friend = (person("Ash") + person("Sage") + rel("OWNS", "Sage", "Knife") + rel("HAS_ITEM", "Ash", "Knife")
              + rel("REGARD", "Sage", "Ash", h__history__with=6, t__history__with=0.0, label="her oldest friend"))
    assert "report" in [e["op"] for e in answers(friend, "E", "after(take_out('Ash', 'Knife', 'Chest', 'Inn'), E)")]


def test_putting_something_in_keeps_its_owner():
    facts = person("Ash") + rel("OWNS", "Ash", "Knife") + rel("CONTAINS", "Chest", "Knife")
    assert answers(facts, "E", "after(put_in('Ash', 'Knife', 'Chest', 'Inn'), E)") == []


def test_looting_the_dead_is_not_theft_but_their_stolen_goods_still_are():
    from prolog_engine import fact

    dead = person("Bandit", hp=0, dead=True)
    mine = person("Ash") + dead + rel("OWNS", "Bandit", "Dagger") + rel("HAS_ITEM", "Ash", "Dagger")
    assert answers(mine, "E", "after(loot('Ash', 'Dagger', 'Bandit', 'Road'), E)") == []
    # 尸体身上带着活人 Sage 的东西：拿了照样是偷 Sage 的
    stolen = (person("Ash") + person("Sage") + dead + rel("OWNS", "Sage", "Ring") + rel("HAS_ITEM", "Ash", "Ring")
              + [fact("g_sees", "Sage", "Ash")])
    effects = answers(stolen, "E", "after(loot('Ash', 'Ring', 'Bandit', 'Road'), E)")
    assert "report" in ops(effects)


# ---------------------------------------------------------------------
# 内容：动作和原型
# ---------------------------------------------------------------------

def test_container_actions_and_chest_archetype_load():
    from content import apply_archetype, get_content

    content = get_content()
    for name, sources in {
        "put_in": ["self", "held", "containers_here", "here"],
        "take_out": ["self", "contained_here", "containers_here", "here"],
        "loot": ["self", "corpse_items", "dead_here", "here"],
    }.items():
        spec = content.actions.get(name)
        assert spec, f"{name} is missing"
        assert [p.get("source") for p in spec["params"]] == sources
        # NPC 规划会从箱子里拿东西（take_out），但不往里放，也不为了搜身去杀人
        assert (spec.get("planning") is False) == (name != "take_out"), name
    chest = apply_archetype({"name": "Chest1", "archetype": "chest"})
    assert chest["container"] is True and chest["portable"] is False


def test_world_items_can_start_inside_a_container():
    from blueprint import EventBlueprint

    bp = EventBlueprint.from_dict({
        "title": "t",
        "locations": [{"name": "Inn"}],
        "persons": [{"name": "Hero", "located_at": "Inn", "role": "player"}],
        "items": [
            {"name": "Chest1", "archetype": "chest", "located_at": "Inn"},
            {"name": "Bread1", "in": "Chest1"},
            {"name": "Lost", "in": "Nowhere"},
        ],
    }).normalized()
    items = {i.name: i for i in bp.items}
    assert items["Chest1"].container and items["Chest1"].located_at == "Inn"
    assert items["Bread1"].contained_in == "Chest1"
    assert items["Bread1"].located_at is None and items["Bread1"].held_by is None
    # 容器不存在：放回地上
    assert items["Lost"].contained_in is None and items["Lost"].located_at == "Inn"


def test_forecast_before_taking_out_follows_the_rules_not_the_owner_field():
    """容器面板的提示来自这里（web/character_actions.taking_forecasts）：主人准你拿的东西不算偷。"""
    fond = (person("Ash") + person("Sage") + rel("OWNS", "Sage", "Rope")
            + rel("ENTRUSTED", "Rope", "Ash"))
    lines = answers(fond, "T", "forecast(take_out('Ash', 'Rope', 'Chest', 'Inn'), T)")
    assert lines == ["you may take it (not stealing)"]
    assert answers(fond, "I", "member(I, ['Rope']), theft('Ash', I, _)") == []
    stranger = person("Ash") + person("Sage") + rel("OWNS", "Sage", "Rope")
    assert answers(stranger, "I", "member(I, ['Rope']), theft('Ash', I, _)") == ["Rope"]


def test_she_knows_whats_in_her_own_chests_but_not_in_other_peoples():
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for sub in ("planner", "agent"):
        if str(root / sub) not in sys.path:
            sys.path.insert(0, str(root / sub))
    from compiler import Snapshot
    from knowledge import Knowledge, filter_snapshot

    snap = Snapshot()
    snap.objects.update(
        Yard=("Location", {}), Cottage=("Location", {}),
        Ada=("Person", {}), Bo=("Person", {}),
        Chest=("Item", {"portable": False, "container": True}),
        BosChest=("Item", {"portable": False, "container": True}),
        Beans=("Item", {"item_kind": "canned"}), Coins=("Item", {"item_kind": "coin"}),
    )
    snap.location.update(Ada="Yard", Bo="Yard", Chest="Cottage", BosChest="Cottage")
    snap.edges["ADJACENT_TO"] = {("Yard", "Cottage"), ("Cottage", "Yard")}
    snap.edges["CONTAINS"] = {("Chest", "Beans"), ("BosChest", "Coins")}
    snap.edges["OWNS"] = {("Bo", "BosChest")}
    out = filter_snapshot(snap, "Ada", Knowledge(places={"Yard"}))
    assert "Beans" in out.objects and ("Chest", "Beans") in out.edges["CONTAINS"]
    assert "Coins" not in out.objects, "what's in Bo's chest is Bo's business"
