"""美术优先的地图（director/tiled.py）：从 Tiled 画的地图读出地点、连通、门、物品和人。

样例地图 worlds/tiled_demo/town.tmj：院子（Yard）里有间锁着的小屋（Cottage，钥匙 BrassKey），
篱笆上一道门通到菜园（Garden）。读图的测试不碰数据库；建世界的测试碰 Neo4j（会清空测试库）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "worlds" / "tiled_demo" / "town.tmj"


def test_reads_regions_links_doors_and_objects():
    from director.world_loader import load_world

    bp = load_world("tiled_demo")
    locs = {l.name: l for l in bp.locations}
    assert set(locs) == {"Yard", "Garden", "Cottage"}
    assert locs["Cottage"].indoor and locs["Cottage"].parent == "Yard"  # 盖住它的那块室外地
    assert not locs["Yard"].indoor
    assert locs["Garden"].description.startswith("Vegetable beds")  # 地图上的属性
    adj = {(a.a, a.b): (a.locked, a.key) for a in bp.adjacencies}
    assert adj == {("Garden", "Yard"): (False, ""), ("Cottage", "Yard"): (True, "BrassKey")}
    people = {p.name: p for p in bp.persons}
    assert people["Keeper"].located_at == "Yard" and people["Keeper"].role == "player"
    assert people["Mira"].located_at == "Garden"
    assert people["Mira"].personality == "cheerful gardener"  # 世界文件里写的
    items = {i.name: i for i in bp.items}
    assert items["BrassKey"].located_at == "Garden"
    assert items["Chest"].located_at == "Cottage"
    assert items["Chest"].description == "An old wooden chest."  # 世界文件里写的盖过原型
    assert bp.terrain["people"] == {"Keeper": [6, 10], "Mira": [18, 6]}
    assert bp.terrain["items"] == {"WaterTap": [11, 3], "BrassKey": [17, 4], "Chest": [7, 4]}


def _map(tmp_path, *, objects, data=None, tiles=None, w=4, h=3):
    m = {"type": "map", "orientation": "orthogonal", "width": w, "height": h, "tilewidth": 16, "tileheight": 16,
         "infinite": False,
         "tilesets": [{"firstgid": 1, "name": "t", "tiles": tiles or []}],
         "layers": [{"name": "ground", "type": "tilelayer", "width": w, "height": h, "data": data or [1] * (w * h)},
                    {"name": "things", "type": "objectgroup", "objects": objects}]}
    p = tmp_path / "m.tmj"
    p.write_text(json.dumps(m))
    return p


def _rect(name, x, y, w, h, **props):
    return {"name": name, "class": "region", "x": x * 16, "y": y * 16, "width": w * 16, "height": h * 16,
            "properties": [{"name": k, "value": v} for k, v in props.items()]}


def test_walls_split_regions_and_layer_names_work(tmp_path):
    from director.tiled import merge_into_world

    # 中间一列是墙：两块地挨着也走不通
    wall = [{"id": 1, "properties": [{"name": "kind", "value": "wall"}]}]
    p = _map(tmp_path, objects=[_rect("A", 0, 0, 2, 3), _rect("B", 2, 0, 2, 3)],
             data=[1, 1, 2, 1] * 3, tiles=wall)
    assert merge_into_world({}, p)["adjacencies"] == []
    p = _map(tmp_path, objects=[_rect("A", 0, 0, 2, 3), _rect("B", 2, 0, 2, 3)])
    assert merge_into_world({}, p)["adjacencies"] == [{"a": "A", "b": "B"}]
    # 没写 class：按图层名（regions）认
    m = json.loads(p.read_text())
    m["layers"][1]["name"] = "regions"
    for o in m["layers"][1]["objects"]:
        del o["class"]
    p.write_text(json.dumps(m))
    assert [l["name"] for l in merge_into_world({}, p)["locations"]] == ["A", "B"]


@pytest.mark.parametrize("objects, match", [
    ([{"class": "region", "x": 0, "y": 0, "width": 16, "height": 16}], "no name"),
    ([_rect("A", 0, 0, 2, 3), {"name": "Box", "class": "item", "point": True, "x": 40, "y": 8}], "not inside any region"),
    ([_rect("A", 0, 0, 2, 3), {"name": "Box", "class": "item", "point": True, "x": 8, "y": 8},
      {"name": "Box", "class": "item", "point": True, "x": 8, "y": 24}], "twice"),
    ([_rect("A", 0, 0, 2, 3), {"class": "door", "point": True, "x": 8, "y": 8,
                               "properties": [{"name": "locked", "value": True}, {"name": "key", "value": "K"}]}],
     "between exactly two regions"),
])
def test_mistakes_are_named(tmp_path, objects, match):
    from director.tiled import TiledError, merge_into_world

    with pytest.raises(TiledError, match=match):
        merge_into_world({}, _map(tmp_path, objects=objects))


def test_infinite_maps_say_so(tmp_path):
    from director.tiled import TiledError, read_map

    p = _map(tmp_path, objects=[])
    m = json.loads(p.read_text())
    m["infinite"] = True
    p.write_text(json.dumps(m))
    with pytest.raises(TiledError, match="infinite"):
        read_map(p)


def test_built_world_follows_the_map(neo4j_world):
    from director.builder import build_from_blueprint
    from director.world_loader import load_world

    build_from_blueprint(neo4j_world, load_world("tiled_demo"), clear=True)
    q = neo4j_world.run_query
    open_pairs = {tuple(sorted((r["a"], r["b"]))) for r in q(
        "MATCH (a:Location)-[:ADJACENT_TO]->(b:Location) RETURN a.name AS a, b.name AS b")}
    assert open_pairs == {("Garden", "Yard")}
    locked = {tuple(sorted((r["a"], r["b"]))) for r in q(
        "MATCH (a:Location)-[:LOCKED_ADJACENT_TO]->(b:Location) RETURN a.name AS a, b.name AS b")}
    assert locked == {("Cottage", "Yard")}
    import spatial

    people = {r["n"]: (r["x"], r["y"]) for r in q("MATCH (p:Person) RETURN p.name AS n, p.x AS x, p.y AS y")}
    assert people == {"Keeper": (6, 10), "Mira": (18, 6)}
    for name, cell in (("BrassKey", (17, 4)), ("WaterTap", (11, 3)), ("Chest", (7, 4))):
        assert spatial.entity_world_cells(neo4j_world, name) == [cell], name  # 画在哪一格就在哪一格
    t = spatial.terrain_of(neo4j_world)
    assert t.owner_at((4, 4)) == "Cottage" and t.owner_at((0, 0)) == "Yard" and t.kind_at((2, 2)) == "#"
    door = q("MATCH (d:Item) WHERE d.item_kind = 'door' RETURN d.name AS n, d.locked AS locked")
    assert len(door) == 1 and door[0]["locked"]
    assert spatial.entity_world_cells(neo4j_world, door[0]["n"]) == [(5, 7)]  # 门摆在画的门洞上
