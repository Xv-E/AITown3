"""内容包按世界加载：pack.json 的 requires、世界文件的 packs、WorldMeta.content_packs。"""

import pytest

import content


@pytest.fixture
def no_env(monkeypatch):
    monkeypatch.delenv("AITOWN_CONTENT_PACKS", raising=False)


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
