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
    assert content.use_packs(["homestead"]).packs == ["base", "rpg"]


def test_every_world_names_known_packs():
    from director import list_worlds, load_world

    known = {p.name for p in content.CONTENT_ROOT.iterdir() if (p / "pack.json").is_file()}
    for w in list_worlds():
        packs = load_world(w["id"]).packs
        assert packs, f"{w['id']} declares no packs"
        assert set(content.resolve_packs(packs)) <= known, w["id"]


def test_building_a_world_loads_only_its_packs(world, no_env):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("homestead"), clear=True)
    assert content.get_content().packs == ["base", "village", "homestead"]
    assert content.world_packs(world) == ["base", "village", "homestead"]

    from rulebook import rule_files

    files = rule_files()
    assert any("/homestead/rules/" in f for f in files)
    assert not any("/streets/rules/" in f or "/rpg/rules/" in f for f in files)

    # 换到别的包以后，按图里记着的再换回来（读档 / 重启接着跑）
    content.use_packs(None)
    content.use_packs(content.world_packs(world))
    assert content.get_content().packs == ["base", "village", "homestead"]


def test_world_without_packs_loads_everything(world, no_env):
    from director import build_from_blueprint, load_world

    bp = load_world("two_npc_talk")
    bp.packs = []
    build_from_blueprint(world, bp, clear=True)
    assert content.get_content().packs == content.active_packs()
    assert content.world_packs(world) is None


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
