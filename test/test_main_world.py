"""服务端第一次拿到空数据库时自动建主世界（营地）；已有世界不动。"""

from __future__ import annotations

import pytest


@pytest.fixture
def server(world, monkeypatch):
    import server as server_module

    monkeypatch.setattr(server_module, "_world", None)
    return server_module


def test_empty_database_gets_the_main_world(server, world):
    from director import default_world_id, load_world

    world.clear_all()
    w = server.get_world()
    main = load_world(default_world_id())  # AITOWN3_DEFAULT_WORLD, adventurer_town by default
    assert set(w.list_entities("Location")) == {loc.name for loc in main.locations}
    player = next(p.name for p in main.persons if (p.role or "") == "player")
    assert w.run_query("MATCH (p:Person {name: $n}) RETURN p.x AS x", n=player)[0]["x"] is not None, "placed on the map"


def test_an_existing_world_is_left_alone(server, world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("key_and_door"), clear=True)
    w = server.get_world()
    assert "Vault" in w.list_entities("Location")
