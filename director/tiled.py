"""
美术优先的地图：从 Tiled 画的地图（.tmj，Tiled 的 JSON 格式）读出世界里的地点、连通、门、物品和人。

世界文件里写 "tiled": "town.tmj"（相对世界文件所在目录），加载时（world_loader.load_world）合进世界数据。
地图可以是等距（isometric，推荐：Tiled 里看到的方向就是游戏客户端里的方向）或正交（orthogonal）：

  · 贴图层：画面用。贴图集里给贴图加一个自定义属性 kind = wall / fence / water / tree / door，
    这一格就挡路（door 是门洞）；没有 kind 的贴图都能走。几层叠着时，挡路的那层算数。
  · 对象（类 class 或旧版 type，没写就看所在图层的名字）：
      region / location（图层 regions）：矩形或多边形，名字就是地点名。属性：description、tags、
          indoor（有墙的屋子）、parent（它在哪块室外地里，不写就取盖住它的那块室外地）。
          叠在一起时室内的、画在后面的那个算数。
      door（图层 doors）：一格；属性 locked、key（开门的钥匙物品名）。这一格变成门洞，
          locked 的那两块地之间是"隔着锁"（世界里生成门这个物品）。
      item（图层 items）：一个点或一块；名字是物品名，其余属性原样当物品字段（archetype、value……）。
      person（图层 persons / people）：一个点；名字是人名，其余属性原样当人物字段（role、personality……）。
    物品和人所在的地点 = 它落在哪块地上；坐标 = 落在哪一格。
  · 地点之间谁连着谁不用画：地图上走得通（敞开的边界、门洞）就连着。

世界文件里同名的地点 / 物品 / 人，写了的字段以世界文件为准（描述、性格、日程都写在那边）；
图上没有、世界文件里有的照旧保留。

只读不写库，也不碰网络；同一张图永远得到同样的结果。
"""

from __future__ import annotations

import base64
import gzip
import json
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

Cell = Tuple[int, int]

_FLIP_MASK = 0x1FFFFFFF  # gid 高 3 位是翻转标记
_KIND_CHAR = {"wall": "#", "fence": "%", "water": "~", "tree": "^", "door": "+"}
_RESERVED = set("#%~^+ ")
_CLASSES = {
    "region": "region", "location": "region", "regions": "region", "locations": "region",
    "door": "door", "doors": "door",
    "item": "item", "items": "item",
    "person": "person", "persons": "person", "people": "person", "npc": "person", "npcs": "person",
}


class TiledError(ValueError):
    pass


def _props(obj: Dict[str, Any]) -> Dict[str, Any]:
    return {str(p.get("name")): p.get("value") for p in obj.get("properties") or [] if p.get("name")}


def _truthy(v: Any) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes")


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise TiledError(f"Tiled file not found: {path}") from None
    except json.JSONDecodeError as e:
        raise TiledError(f"{path.name} is not Tiled JSON (export the map as .tmj): {e}") from None


WORLDS_DIR = Path(__file__).resolve().parent.parent / "worlds"


def _tilesets(data: Dict[str, Any], base: Path) -> List[Tuple[Dict[str, Any], Path]]:
    """地图用的贴图集（外部 .tsj 读进来），和它所在的目录（贴图集里的图片路径相对它）。"""
    out = []
    for ts in data.get("tilesets") or []:
        first = int(ts.get("firstgid") or 1)
        if ts.get("source"):
            src = base / str(ts["source"])
            if src.suffix.lower() == ".tsx":
                raise TiledError(f"tileset {src.name} is XML: export it as JSON (.tsj)")
            out.append(({**_read_json(src), "firstgid": first}, src.parent))
        else:
            out.append((ts, base))
    return out


def _art_tileset(ts: Dict[str, Any], base: Path) -> Dict[str, Any]:
    """游戏客户端画贴图要的：图片（相对 worlds/ 的路径）和怎么切。"""
    if not ts.get("image"):
        raise TiledError(f"tileset {ts.get('name')!r} is a collection of images: use one image per tileset")
    image = (base / str(ts["image"])).resolve()
    try:
        rel = image.relative_to(WORLDS_DIR.resolve())
    except ValueError:
        raise TiledError(f"tileset image {image.name} must be under worlds/ (it is at {image})") from None
    if not image.is_file():
        raise TiledError(f"tileset image not found: {rel}")
    off = ts.get("tileoffset") or {}
    return {
        "name": str(ts.get("name") or ""), "firstgid": int(ts.get("firstgid") or 1),
        "image": rel.as_posix(), "imagewidth": int(ts.get("imagewidth") or 0), "imageheight": int(ts.get("imageheight") or 0),
        "tilewidth": int(ts.get("tilewidth") or 0), "tileheight": int(ts.get("tileheight") or 0),
        "columns": int(ts.get("columns") or 1), "tilecount": int(ts.get("tilecount") or 0),
        "margin": int(ts.get("margin") or 0), "spacing": int(ts.get("spacing") or 0),
        "offset_x": int(off.get("x") or 0), "offset_y": int(off.get("y") or 0),
    }


def _tile_kinds(data: Dict[str, Any], base: Path) -> Dict[int, str]:
    """gid → kind（wall / fence / water / tree / door）。贴图集可以内嵌，也可以是外部 .tsj。"""
    out: Dict[int, str] = {}
    for ts, _ in _tilesets(data, base):
        first = int(ts.get("firstgid") or 1)
        for tile in ts.get("tiles") or []:
            props = _props(tile)
            kind = str(props.get("kind") or "").strip().lower()
            if not kind and "walkable" in props and not _truthy(props["walkable"]):
                kind = "wall"
            if kind:
                if kind not in _KIND_CHAR:
                    raise TiledError(f"tile {tile.get('id')} in tileset {ts.get('name')!r}: unknown kind {kind!r} "
                                     f"(use one of {', '.join(sorted(_KIND_CHAR))})")
                out[first + int(tile.get("id") or 0)] = kind
    return out


def _layer_gids(layer: Dict[str, Any], width: int, height: int) -> List[int]:
    if layer.get("chunks") is not None:
        raise TiledError("infinite maps are not supported yet: turn off Map > Map Properties > Infinite")
    raw = layer.get("data")
    if isinstance(raw, list):
        gids = [int(g) for g in raw]
    elif isinstance(raw, str):
        if layer.get("encoding") != "base64":
            raise TiledError(f"layer {layer.get('name')!r}: unsupported encoding {layer.get('encoding')!r}")
        blob = base64.b64decode(raw)
        comp = layer.get("compression") or ""
        if comp == "zlib":
            blob = zlib.decompress(blob)
        elif comp == "gzip":
            blob = gzip.decompress(blob)
        elif comp:
            raise TiledError(f"layer {layer.get('name')!r}: unsupported compression {comp!r} (use zlib, gzip or none)")
        gids = [int.from_bytes(blob[i:i + 4], "little") for i in range(0, len(blob), 4)]
    else:
        gids = []
    if len(gids) != width * height:
        raise TiledError(f"layer {layer.get('name')!r} has {len(gids)} tiles, the map is {width}×{height}")
    return [g & _FLIP_MASK for g in gids]


def _walk_layers(layers: List[Dict[str, Any]], parent_name: str = ""):
    """图层组展开；返回 (图层, 它或它所在组的名字)。"""
    for layer in layers or []:
        if layer.get("type") == "group":
            yield from _walk_layers(layer.get("layers") or [], str(layer.get("name") or parent_name))
        else:
            yield layer, str(layer.get("name") or parent_name)


def _object_class(obj: Dict[str, Any], layer_name: str) -> str:
    for key in (obj.get("class"), obj.get("type"), layer_name):
        c = _CLASSES.get(str(key or "").strip().lower())
        if c:
            return c
    return ""


def _shape(obj: Dict[str, Any], tw: float, th: float):
    """对象在格子里占的地方：返回判断函数 inside(cx, cy)（格子中心，单位：像素）和外接格子范围。
    tw / th：一格在对象坐标里多宽多高（正交图是贴图大小；等距图两个方向都是贴图的高）。"""
    x, y = float(obj.get("x") or 0), float(obj.get("y") or 0)
    w, h = float(obj.get("width") or 0), float(obj.get("height") or 0)
    if obj.get("gid"):  # 贴图对象：锚点在左下角
        y -= h
    poly = obj.get("polygon")
    if poly:
        pts = [(x + float(p["x"]), y + float(p["y"])) for p in poly]

        def inside(px: float, py: float) -> bool:
            hit = False
            for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
                if (y1 > py) != (y2 > py) and px < x1 + (py - y1) * (x2 - x1) / (y2 - y1):
                    hit = not hit
            return hit

        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return inside, (min(xs), min(ys), max(xs), max(ys))
    if obj.get("point") or (w <= 0 and h <= 0):
        cell = (int(x // tw), int(y // th))
        return (lambda px, py: (int(px // tw), int(py // th)) == cell), (x, y, x, y)
    return (lambda px, py: x <= px < x + w and y <= py < y + h), (x, y, x + w, y + h)


def _cells_of(obj: Dict[str, Any], tw: float, th: float, width: int, height: int, iso: bool = False) -> List[Cell]:
    if obj.get("gid") and iso:  # 等距图的贴图对象：锚点是菱形下面那个角，算它上面那一格
        obj = {**obj, "point": True, "x": float(obj.get("x") or 0) - 0.01, "y": float(obj.get("y") or 0) - 0.01,
               "gid": None}
    inside, (x0, y0, x1, y1) = _shape(obj, tw, th)
    out = []
    for cy in range(max(0, int(y0 // th)), min(height, int(y1 // th) + 1)):
        for cx in range(max(0, int(x0 // tw)), min(width, int(x1 // tw) + 1)):
            if inside((cx + 0.5) * tw, (cy + 0.5) * th):
                out.append((cx, cy))
    if not out and (obj.get("point") or not obj.get("polygon")):
        c = (int(float(obj.get("x") or 0) // tw), int((float(obj.get("y") or 0) - (float(obj.get("height") or 0) if obj.get("gid") else 0)) // th))
        if 0 <= c[0] < width and 0 <= c[1] < height:
            out.append(c)
    return out


def read_map(path: Path) -> Dict[str, Any]:
    """读一张 Tiled 地图。返回：
      locations: [{name, description, tags, indoor, parent}]
      persons / items: [{name, located_at, ...属性}]
      doors: [{cell, locked, key}]
      terrain: {"rows", "legend"}（terrain_gen.from_ascii 的格式），外加 "people" / "items": {名字: [x, y]}
    """
    path = Path(path)
    data = _read_json(path)
    if data.get("infinite"):
        raise TiledError("infinite maps are not supported yet: turn off Map > Map Properties > Infinite")
    orientation = data.get("orientation") or "orthogonal"
    if orientation not in ("orthogonal", "isometric"):
        raise TiledError(f"only orthogonal and isometric maps are supported (this one is {orientation})")
    iso = orientation == "isometric"
    width, height = int(data["width"]), int(data["height"])
    tw, th = int(data.get("tilewidth") or 16), int(data.get("tileheight") or 16)
    if iso:
        tw = th  # 等距图的对象坐标：两个方向都按贴图的高算一格（Tiled 的约定）
    # 世界格子 ← Tiled 的格子（列, 行）。正交图原样；等距图转 90°，让游戏客户端（client/src/iso.rs）
    # 看到的方向和 Tiled 里画的一样：Tiled 里列往右下、行往左下；客户端 x 往右上、y 往右下
    if iso:
        out_w, out_h = height, width

        def to_world(c: Cell) -> Cell:
            return (height - 1 - c[1], c[0])

        def to_tiled(wx: int, wy: int) -> Cell:
            return (wy, height - 1 - wx)
    else:
        out_w, out_h = width, height

        def to_world(c: Cell) -> Cell:
            return c

        def to_tiled(wx: int, wy: int) -> Cell:
            return (wx, wy)

    def cells_of(obj: Dict[str, Any]) -> List[Cell]:
        return _cells_of(obj, tw, th, width, height, iso)
    kinds = _tile_kinds(data, path.parent)

    blocked: Dict[Cell, str] = {}
    regions: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = []
    doors: List[Dict[str, Any]] = []
    things: List[Tuple[str, Dict[str, Any]]] = []
    tile_layers: List[Tuple[str, List[int]]] = []
    for layer, lname in _walk_layers(data.get("layers") or []):
        if layer.get("visible") is False:
            continue
        if layer.get("type") == "tilelayer":
            gids = _layer_gids(layer, width, height)
            tile_layers.append((lname, gids))
            for i, gid in enumerate(gids):
                kind = kinds.get(gid)
                if kind:
                    c = (i % width, i // width)
                    # 门洞盖不住墙以外的东西：同一格既有墙又有门 → 门（美术在墙上画了门）
                    if kind == "door" or blocked.get(c) != "door":
                        blocked[c] = kind
        elif layer.get("type") == "objectgroup":
            for obj in layer.get("objects") or []:
                cls = _object_class(obj, lname)
                if cls == "region":
                    name = str(obj.get("name") or "").strip()
                    if not name:
                        raise TiledError(f"a region in layer {lname!r} (id {obj.get('id')}) has no name")
                    regions.append((name, obj, _props(obj)))
                elif cls == "door":
                    doors.append(obj)
                elif cls in ("item", "person"):
                    things.append((cls, obj))

    # 地点：室内的、后画的盖住先画的
    names = sorted({n for n, _, _ in regions})
    if len(names) > 6000:
        raise TiledError("more than 6000 regions on one map")
    props_of: Dict[str, Dict[str, Any]] = {}
    for n, _, p in regions:
        props_of.setdefault(n, {}).update(p)
    indoor = {n for n in names if _truthy(props_of[n].get("indoor"))
              or "indoor" in {t.strip().lower() for t in str(props_of[n].get("tags") or "").split(",")}}
    owner: Dict[Cell, str] = {}
    for n, obj, _ in sorted(regions, key=lambda r: r[0] in indoor):  # 稳定排序：先室外后室内，各自按画的顺序
        for c in cells_of(obj):
            owner[c] = n
    empty = [n for n in names if n not in set(owner.values())]
    if empty:
        raise TiledError(f"regions cover no cells (all covered by others, or off the map): {', '.join(empty)}")

    # 门：那一格变成门洞
    door_out = []
    for obj in doors:
        cells = cells_of(obj)
        if not cells:
            continue
        p = _props(obj)
        for c in cells:
            blocked[c] = "door"
        door_out.append({"cell": list(to_world(cells[0])), "locked": _truthy(p.get("locked")), "key": str(p.get("key") or "")})

    # 室内地点在哪块室外地里：写了 parent 用它，否则取盖住它的室外地（它所有格子的上一层）
    under: Dict[str, Dict[str, int]] = {}
    for n, obj, _ in regions:
        if n not in indoor:
            continue
        for c in cells_of(obj):
            for m, mobj, _ in regions:
                if m not in indoor and m != n and c in set(cells_of(mobj)):
                    under.setdefault(n, {}).setdefault(m, 0)
                    under[n][m] += 1
    locations = []
    for n in names:
        p = props_of[n]
        parent = str(p.get("parent") or "")
        if not parent and n in under:
            parent = sorted(under[n].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        loc = {"name": n, "indoor": n in indoor}
        for k in ("description", "tags"):
            if p.get(k):
                loc[k] = str(p[k])
        if parent:
            loc["parent"] = parent
        locations.append(loc)

    # 地形：每块地一个字符（私用区，避开 from_ascii 的固定字符）
    char = {n: chr(0xE000 + i) for i, n in enumerate(names)}
    rows = []
    for wy in range(out_h):
        row = []
        for wx in range(out_w):
            c = to_tiled(wx, wy)
            k = blocked.get(c)
            if k:
                row.append(_KIND_CHAR[k])
            elif c in owner:
                row.append(char[owner[c]])
            else:
                row.append(" ")
        rows.append("".join(row))

    persons, items, people_cells, item_cells = [], [], {}, {}
    seen: Dict[str, str] = {}
    for cls, obj in things:
        name = str(obj.get("name") or "").strip()
        if not name:
            raise TiledError(f"an {cls} object (id {obj.get('id')}) has no name")
        if name in seen:
            raise TiledError(f"{name!r} is on the map twice")
        seen[name] = cls
        cells = cells_of(obj)
        if not cells:
            raise TiledError(f"{cls} {name!r} is off the map")
        cell = cells[0]
        loc = owner.get(cell)
        if loc is None:
            raise TiledError(f"{cls} {name!r} at cell {cell} is not inside any region")
        entry = {**_props(obj), "name": name, "located_at": loc}
        if cls == "item":
            item_cells[name] = list(to_world(cell))
            items.append(entry)
        else:
            people_cells[name] = list(to_world(cell))
            persons.append(entry)

    # 美术：每层贴图按世界格子排好（游戏客户端照着画，director/tiled.py → /api/art）
    used = {g for _, gids in tile_layers for g in gids if g}
    tilesets = [_art_tileset(ts, base) for ts, base in _tilesets(data, path.parent)
                if any(int(ts.get("firstgid") or 1) <= g < int(ts.get("firstgid") or 1) + int(ts.get("tilecount") or 0)
                       for g in used)]
    art = {
        "orientation": orientation, "tilewidth": int(data.get("tilewidth") or 16),
        "tileheight": int(data.get("tileheight") or 16), "width": out_w, "height": out_h,
        "tilesets": tilesets,
        "layers": [{"name": lname, "rows": [[gids[to_tiled(wx, wy)[1] * width + to_tiled(wx, wy)[0]]
                                             for wx in range(out_w)] for wy in range(out_h)]}
                   for lname, gids in tile_layers],
    }
    return {
        "art": art,
        "locations": locations,
        "persons": persons,
        "items": items,
        "doors": door_out,
        # 人和物品画在哪一格（整张图的格子）：建世界时地形存好以后再放上去（director/builder.py）
        "terrain": {"rows": rows, "legend": {char[n]: n for n in names}, "people": people_cells, "items": item_cells},
    }


def _links(terrain: Dict[str, Any], indoor: List[str]) -> List[Tuple[str, str]]:
    actions = str(Path(__file__).resolve().parent.parent / "actions")
    if actions not in sys.path:
        sys.path.insert(0, actions)
    from terrain_gen import from_ascii, links_present

    t = from_ascii(terrain["rows"], terrain["legend"], indoor)
    return sorted(tuple(sorted(p)) for p in links_present(t))  # type: ignore[misc]


def merge_into_world(data: Dict[str, Any], map_path: Path) -> Dict[str, Any]:
    """把地图读出来的合进世界数据（世界文件里写了的字段优先）。"""
    got = read_map(map_path)
    out = dict(data)

    def merge(key: str, drawn: List[Dict[str, Any]]) -> None:
        written = {str(x.get("name")): x for x in data.get(key) or [] if isinstance(x, dict)}
        merged = [{**d, **written.get(d["name"], {})} for d in drawn]
        names = {d["name"] for d in drawn}
        merged += [x for x in data.get(key) or [] if not (isinstance(x, dict) and str(x.get("name")) in names)]
        out[key] = merged

    merge("locations", got["locations"])
    merge("items", got["items"])
    merge("persons", got["persons"])

    # 连通从图上来；锁着的门：门两边那两块地之间隔着锁
    terrain = got["terrain"]
    indoor = [loc["name"] for loc in got["locations"] if loc.get("indoor")]
    owner_at = {}
    for y, row in enumerate(terrain["rows"]):
        for x, ch in enumerate(row):
            if ch in terrain["legend"]:
                owner_at[(x, y)] = terrain["legend"][ch]
    locked: Dict[Tuple[str, str], str] = {}
    for d in got["doors"]:
        if not d["locked"]:
            continue
        x, y = d["cell"]
        around = sorted({owner_at[c] for c in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if c in owner_at})
        if len(around) != 2:
            raise TiledError(f"locked door at cell {(x, y)} must sit between exactly two regions (found {around or 'none'})")
        if not d["key"]:
            raise TiledError(f"locked door at cell {(x, y)} needs a key property (the key item's name)")
        locked[(around[0], around[1])] = d["key"]
    adj = [{"a": a, "b": b} for a, b in _links(terrain, indoor) if (a, b) not in locked]
    adj += [{"a": a, "b": b, "locked": True, "key": k} for (a, b), k in sorted(locked.items())]
    out["adjacencies"] = adj
    out["terrain"] = {**terrain, "art": got["art"]}
    return out
