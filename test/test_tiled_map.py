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


def test_isometric_map_is_the_same_world_as_the_flat_one():
    """样例的等距图（town_iso.tmj）和正交图（town.tmj）画的是同一个世界，读出来一模一样。"""
    from director.tiled import read_map

    iso, flat = read_map(DEMO.with_name("town_iso.tmj")), read_map(DEMO)
    assert {k: v for k, v in iso.items() if k != "art"} == {k: v for k, v in flat.items() if k != "art"}
    assert iso["art"]["orientation"] == "isometric" and flat["art"]["orientation"] == "orthogonal"


def test_isometric_maps_turn_to_the_game_view(tmp_path):
    """等距图转成世界格子：Tiled 里列往右下、行往左下；游戏客户端里 x 往右上、y 往右下。
    所以 Tiled 的（列, 行）= 世界的（高 - 1 - 行, 列）：Tiled 最上面的角是世界的右上…左边一列。"""
    from director.tiled import read_map

    w, h = 3, 4  # Tiled：3 列 4 行
    m = {"type": "map", "orientation": "isometric", "width": w, "height": h, "tilewidth": 32, "tileheight": 16,
         "infinite": False, "tilesets": [],
         "layers": [{"name": "ground", "type": "tilelayer", "width": w, "height": h, "data": [1] * (w * h)},
                    {"name": "regions", "type": "objectgroup", "objects": [
                        {"name": "A", "x": 0, "y": 0, "width": w * 16, "height": h * 16}]},
                    {"name": "items", "type": "objectgroup", "objects": [
                        # 等距图的对象坐标两个方向都按贴图的高（16）算一格
                        {"name": "Top", "point": True, "x": 8, "y": 8},          # 列 0 行 0：Tiled 最上面
                        {"name": "Right", "point": True, "x": 2 * 16 + 8, "y": 8},  # 列 2 行 0：最右
                        {"name": "Left", "point": True, "x": 8, "y": 3 * 16 + 8},   # 列 0 行 3：最左
                        {"name": "Tile", "gid": 1, "x": 2 * 16, "y": 2 * 16, "width": 32, "height": 16},  # 贴图对象：列 1 行 1
                    ]}]}
    p = tmp_path / "iso.tmj"
    p.write_text(json.dumps(m))
    got = read_map(p)
    rows = got["terrain"]["rows"]
    assert (len(rows[0]), len(rows)) == (h, w)  # 世界宽 = Tiled 的行数
    cells = got["terrain"]["items"]
    assert cells["Top"] == [h - 1, 0]
    assert cells["Right"] == [h - 1, 2]
    assert cells["Left"] == [0, 0]
    assert cells["Tile"] == [h - 2, 1]


def test_other_orientations_say_so(tmp_path):
    from director.tiled import TiledError, read_map

    p = tmp_path / "hex.tmj"
    p.write_text(json.dumps({"orientation": "hexagonal", "width": 1, "height": 1, "layers": []}))
    with pytest.raises(TiledError, match="orthogonal and isometric"):
        read_map(p)


def test_art_layers_are_in_world_cells():
    """美术贴图层按世界格子排（和地形同一个方向），游戏客户端照着画（client/src/art.rs）。"""
    from director.tiled import read_map

    got = read_map(DEMO.with_name("town_iso.tmj"))
    art = got["art"]
    assert (art["orientation"], art["width"], art["height"]) == ("isometric", 24, 14)
    assert [ts["name"] for ts in art["tilesets"]] == ["ground_iso", "tall_iso"]
    assert art["tilesets"][0]["image"] == "tiled_demo/ground_iso.png"
    gids = art["layers"][0]["rows"]
    rows = got["terrain"]["rows"]
    tall = {ts["name"]: ts["firstgid"] for ts in art["tilesets"]}["tall_iso"]
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch == "#":
                assert gids[y][x] == tall, (x, y)  # 墙那一格画的是墙块
            elif ch == "%":
                assert gids[y][x] == tall + 1, (x, y)
    assert gids[7][5] == 3  # 小屋的门：画的是门洞


def test_art_is_served_with_its_images(neo4j_world, monkeypatch):
    import base64

    import server as server_module
    from director.builder import build_from_blueprint
    from director.world_loader import load_world

    build_from_blueprint(neo4j_world, load_world("tiled_demo"), clear=True)
    monkeypatch.setattr(server_module, "get_world", lambda: neo4j_world)
    art = server_module.api_art()
    assert art["version"] and art["orientation"] == "isometric"
    png = base64.b64decode(art["tilesets"][0]["png"])
    assert png.startswith(b"\x89PNG")
    from character_actions import world_view

    assert world_view(neo4j_world, "Keeper")["art_version"] == art["version"]
    # 没有美术的世界：版本是空的，客户端照旧自己画
    neo4j_world.run_query("MATCH (a:TileArt) DETACH DELETE a")
    assert server_module.api_art() == {"version": ""}
    assert world_view(neo4j_world, "Keeper")["art_version"] == ""
