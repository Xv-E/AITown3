"""内容包按世界加载：pack.json 的 requires、世界文件的 packs、WorldMeta.content_packs。"""

import pytest

import content


@pytest.fixture
def no_env(monkeypatch):
    monkeypatch.delenv("AITOWN_CONTENT_PACKS", raising=False)


def test_resolve_adds_requirements_in_order():
    assert content.resolve_packs(["homestead"]) == ["base", "village", "homestead"]
    assert content.resolve_packs(["rpg", "streets"]) == ["base", "village", "rpg", "streets"]
    assert content.resolve_packs([]) == ["base"]
    # 依赖总在依赖它的包之前
    order = content.active_packs() if not __import__("os").environ.get("AITOWN_CONTENT_PACKS") else []
    for pack in order:
        for dep in content.pack_manifest(pack).get("requires") or []:
            assert order.index(dep) < order.index(pack)


def test_use_packs_switches_and_keeps(no_env):
    reg = content.use_packs(["streets"])
    assert reg.packs == ["base", "streets"]
    assert "collect_dues" in reg.actions and "tend" not in reg.actions
    assert content.use_packs(["streets"]) is reg  # 一样就不重载
    full = content.use_packs(None)
    assert full.packs == content.active_packs() and "tend" in full.actions


def test_env_var_wins(monkeypatch):
    monkeypatch.setenv("AITOWN_CONTENT_PACKS", "base,rpg")
    # 环境变量里的包也补上 requires（rpg 要 village），但世界要的 homestead 不加载
    assert content.use_packs(["homestead"]).packs == ["base", "village", "rpg"]


def test_env_var_alone_still_loads_what_it_requires(monkeypatch):
    monkeypatch.setenv("AITOWN_CONTENT_PACKS", "rpg")
    assert content.active_packs() == ["base", "village", "rpg"]
    assert "move" in content.use_packs(None).actions


def _pack(root, name, archetypes, requires=()):
    import json

    (root / name / "archetypes").mkdir(parents=True)
    (root / name / "pack.json").write_text(json.dumps({"name": name, "requires": list(requires)}))
    for arch, body in archetypes.items():
        (root / name / "archetypes" / f"{arch}.json").write_text(json.dumps({"archetype": arch, **body}))


def test_a_later_pack_changing_an_item_kind_is_reported(tmp_path):
    _pack(tmp_path, "base", {"firewood": {"item_kind": "wood"}, "stone": {"item_kind": "stone"}})
    _pack(tmp_path, "later", {"firewood": {"item_kind": "firewood"}, "stone": {"item_kind": "stone"}})
    reg = content.load_packs(["base", "later"], root=tmp_path)
    assert reg.archetype("firewood")["item_kind"] == "firewood"
    clashes = [e for e in reg.errors if "item_kind" in e]
    assert len(clashes) == 1 and "'firewood'" in clashes[0] and "'wood'" in clashes[0] and "later" in clashes[0]


def test_an_acknowledged_item_kind_change_is_not_reported(tmp_path):
    _pack(tmp_path, "base", {"firewood": {"item_kind": "wood"}})
    _pack(tmp_path, "later", {"firewood": {"item_kind": "firewood", "replaces_item_kind": "wood"}})
    reg = content.load_packs(["base", "later"], root=tmp_path)
    assert not [e for e in reg.errors if "item_kind" in e]
    assert "replaces_item_kind" not in reg.archetype("firewood")


def test_the_shipped_packs_load_without_kind_clashes(no_env):
    reg = content.load_packs(content.active_packs())
    assert not [e for e in reg.errors if "item_kind" in e], reg.errors


def test_every_world_names_known_packs():
    from director import list_worlds, load_world

    known = {p.name for p in content.CONTENT_ROOT.iterdir() if (p / "pack.json").is_file()}
    for w in list_worlds():
        packs = load_world(w["id"]).packs
        assert packs, f"{w['id']} declares no packs"
        assert set(content.resolve_packs(packs)) <= known, w["id"]


def test_a_person_can_live_in_their_own_file(tmp_path):
    import json

    from director.world_loader import expand_includes

    (tmp_path / "npcs").mkdir()
    (tmp_path / "npcs" / "ada.json").write_text(json.dumps({"name": "Ada", "located_at": "Yard"}))
    (tmp_path / "npcs" / "pair.json").write_text(json.dumps([{"name": "Bo"}, {"name": "Cy"}]))
    data = {"persons": [{"name": "Keeper"}, "npcs/ada.json", "npcs/pair.json"], "social": [], "title": "x"}
    out = expand_includes(data, tmp_path)
    assert [p["name"] for p in out["persons"]] == ["Keeper", "Ada", "Bo", "Cy"]
    assert out["title"] == "x" and data["persons"][1] == "npcs/ada.json", "the original is left alone"


def test_the_lab_world_reads_its_npc_file():
    from director import load_world

    bp = load_world("lab")
    ada = next(p for p in bp.persons if p.name == "Ada")
    assert ada.props.get("work") == "farmer" and ada.desire
    assert bp.packs == ["homestead"]
