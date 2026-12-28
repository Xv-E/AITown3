"""关系档案在真实图里（agent/dossier.py）：称呼、淡忘排序、旧存档迁移、给剧情导演挑的关系。
注意：会清空开发库（只有测试场景）。"""

from __future__ import annotations

import pytest

import dossier


@pytest.fixture
def town(world):
    world.clear_all()
    for name in ("Ada", "Bo", "Cy", "Hero"):
        world.add_entity(name, entity_type="Person", hp=100, **({"is_player": True} if name == "Hero" else {}))
    world.run_query("MERGE (m:WorldMeta {name: 'WorldMeta'}) SET m.sim_time = 0.0")
    dossier.configure(use_llm=False)
    yield world
    dossier.configure(use_llm=True)


def test_without_a_summary_the_dealings_name_them(town):
    dossier.record(town, "Ada", "Bo", "trade", "with", text="sold me rope")
    card = dossier.card(town, "Ada", "Bo")
    assert card["label"] == "a customer"
    assert card["summary"] == "To you, Bo is a customer."
    assert "regard" not in card and "feeling" not in card
    dossier.record(town, "Ada", "Bo", "theft", "to_me", text="took my knife", key=True)
    assert dossier.read(town, "Ada", "Bo")["label"] == "a thief"
    assert "Bo (a thief)" in dossier.describe(town, "Ada", "Bo")


def test_the_summarys_label_sticks(town):
    dossier.record(town, "Ada", "Bo", "talk", "with")
    dossier._apply(town, "Ada", "Bo", {"summary": "Bo is my little brother.", "key_events": [],
                                       "label": '"my  no-good little brother."'})
    d = dossier.read(town, "Ada", "Bo")
    assert d["label"] == "my no-good little brother" and d["summary"] == "Bo is my little brother."
    dossier._apply(town, "Ada", "Bo", {"summary": "Still Bo.", "key_events": []})
    assert dossier.read(town, "Ada", "Bo")["label"] == "my no-good little brother", "no new label: keep the old one"


def test_seeding_and_migrating_give_labels(town):
    dossier.seed(town, "Ada", "Bo", summary="Grew up together.", amount=5.0, label="an old friend")
    assert dossier.read(town, "Ada", "Bo")["label"] == "an old friend"
    town.run_query(
        "MATCH (a:Person {name: 'Cy'}), (b:Person {name: 'Ada'}) MERGE (a)-[r:REGARD]->(b) "
        "SET r.attitude = 'hostile', r.n__talk__with = 1"
    )
    town.run_query("MATCH (a:Person {name: 'Bo'}), (b:Person {name: 'Cy'}) MERGE (a)-[:FAMILY_OF]->(b)")
    dossier.migrate(town)
    assert dossier.read(town, "Cy", "Ada")["label"] == "someone hard to stand"
    rows = town.run_query("MATCH ()-[r:REGARD]->() WHERE r.attitude IS NOT NULL RETURN count(r) AS n")
    assert rows[0]["n"] == 0
    assert dossier.read(town, "Bo", "Cy")["label"] == "family"
    assert dossier.read(town, "Cy", "Bo")["label"] == "family"


def test_notable_relationships_are_the_ones_on_peoples_minds(town):
    dossier.record(town, "Ada", "Bo", "met", "with", amount=0.0)
    dossier.record(town, "Cy", "Ada", "assault", "to_me", text="Ada hit me", key=True)
    dossier.record(town, "Hero", "Ada", "gift", "to_me")  # 玩家不记
    got = dossier.notable(town, 5)
    assert [(n["who"], n["toward"]) for n in got] == [("Cy", "Ada")]
    assert got[0]["label"] == "an attacker" and got[0]["reason"]


def test_a_summary_that_forgets_the_key_events_keeps_them(town, monkeypatch):
    import llm_router

    monkeypatch.setattr(dossier, "_llm_on", lambda: True)
    monkeypatch.setattr(llm_router, "invoke_primary", lambda *a, **k:
                        '{"label": "a thief", "summary": "Bo robbed you.", "key_events": []}')
    dossier.record(town, "Ada", "Bo", "theft", "to_me", text="took my knife", key=True, log=True)
    dossier.wait_idle()
    dossier.summarize(town, "Ada", "Bo", sync=True)
    d = dossier.read(town, "Ada", "Bo")
    assert d["label"] == "a thief" and d["summary"] == "Bo robbed you."
    assert [e["text"] for e in d["key_events"]] == ["took my knife"]


def test_when_rules_decide_what_the_model_calls_someone_is_only_for_show(town, monkeypatch):
    import llm_router
    import talk_tags

    monkeypatch.setattr(dossier, "_llm_on", lambda: True)
    monkeypatch.setattr(llm_router, "invoke_primary", lambda *a, **k:
                        '{"label": "an old friend", "summary": "Bo is good company.", "key_events": []}')
    secret = {"about": "Hideout", "text": "It is in the cellar.", "level": 1, "faction": ""}
    dossier.configure(use_llm=True, names=False)
    dossier.record(town, "Ada", "Bo", "talk", "with")
    dossier.wait_idle()
    dossier.summarize(town, "Ada", "Bo", sync=True)
    d = dossier.read(town, "Ada", "Bo")
    assert (d["label"], d["summary"]) == ("an old friend", "Bo is good company.")
    assert "friend" not in d["bond"] and not talk_tags.confides(town, "Ada", "Bo", secret)
    dossier.configure(use_llm=True)  # 大模型拿主意的那档：它说是朋友就是朋友
    dossier.summarize(town, "Ada", "Bo", sync=True)
    assert dossier.read(town, "Ada", "Bo")["bond"] == "an old friend"
    assert talk_tags.confides(town, "Ada", "Bo", secret)


@pytest.mark.parametrize("mode, want", [("rules", (False, True)), ("voice", (True, False)), ("llm", (True, False))])  # llm：voice 的旧名字
def test_who_writes_the_notes_in_each_mode(monkeypatch, mode, want):
    from game_loop import GameLoop

    seen = []
    monkeypatch.setattr(dossier, "configure", lambda *, use_llm, names: seen.append((use_llm, names or not use_llm)))
    loop = GameLoop.__new__(GameLoop)
    loop.mode = mode
    try:
        loop._tick(1.0, auto_plan=False, characters=None, instant=False, include_player=False, max_decisions_per_tick=None)
    except Exception:  # noqa: BLE001  （没有世界：只看它一开头怎么设）
        pass
    assert seen == [want]
