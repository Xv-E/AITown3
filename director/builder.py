"""
导演构建器 — 将 EventBlueprint 物化为 Neo4j 实体与关系。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

from .blueprint import EventBlueprint

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

logger = logging.getLogger(__name__)


def _entity_label_for_name(world: "Neo4jWorld", name: str) -> Optional[str]:
    for label in ("Person", "Location", "Item", "Quest", "Fact", "Faction", "Recipe", "Method"):
        try:
            if world.get_entity_by_name(name, label=label):
                return label
        except Exception:
            continue
    return None


def _doors_for_locked_edges(world: "Neo4jWorld", bp: EventBlueprint) -> None:
    """锁着的相邻（locked + key）在地图上就是一扇锁着的门：没有现成的门就补一扇，钥匙能打开它。

    连通关系以地图为准，「锁」得落在门这个物品上，地图同步时才认得出来。
    """
    from .validate import _default_key_door_effect

    doors = {
        frozenset((i.located_at or "", i.connects_to or ""))
        for i in bp.items
        if (i.item_kind or "").lower() == "door"
    }
    for edge in bp.adjacencies:
        if not (edge.locked and edge.key) or frozenset((edge.a, edge.b)) in doors:
            continue
        door = f"{edge.a}{edge.b}Door"[:48]
        world.add_entity(
            door, entity_type="Item", item_kind="door", portable=False, locked=True, value=0,
            connects_to=edge.b, accepts_from=json.dumps([edge.key]),
            description=f"A locked door between {edge.a} and {edge.b}.",
        )
        world.link_entities(door, "Item", edge.a, "Location", "LOCATED_AT")
        rows = world.run_query("MATCH (k:Item {name: $k}) RETURN k.effects_on AS e", k=edge.key) or []
        try:
            effects = json.loads(rows[0]["e"]) if rows and rows[0].get("e") else []
        except ValueError:
            effects = []
        effects.append(_default_key_door_effect(key_name=edge.key, door_name=door,
                                                from_loc=edge.a, to_loc=edge.b, consume=False))
        world.run_query("MATCH (k:Item {name: $k}) SET k.effects_on = $e", k=edge.key,
                        e=json.dumps(effects, ensure_ascii=False))


def _join_props(f) -> Dict[str, Any]:
    props: Dict[str, Any] = {"status": "active"}
    if getattr(f, "traits", None):
        props["traits"] = json.dumps(list(f.traits), ensure_ascii=False)
    if getattr(f, "wage", 0):
        props["wage"] = int(f.wage)
    if getattr(f, "join_policy", ""):
        props["join_policy"] = f.join_policy
    if getattr(f, "trial", None):
        props["trial"] = json.dumps(dict(f.trial), ensure_ascii=False)
    return props


def _build_factions(world: "Neo4jWorld", factions) -> None:
    """Faction 节点 + MEMBER_OF{role} + PART_OF + FACTION_REL{stance,reason}。
    没有声望、忠诚；写好的 standing 由 seed_dossiers 变成成员档案里的开局称呼。"""
    for f in factions or []:
        world.add_entity(
            f.name,
            entity_type="Faction",
            kind=f.kind,
            scale=f.scale,
            description=f.description,
            goal=f.goal,
            values=f.values,
            **_join_props(f),
        )
    for f in factions or []:
        if f.parent:
            world.link_entities(f.name, "Faction", f.parent, "Faction", "PART_OF")
        for m in f.members:
            world.link_entities(
                m["name"], "Person", f.name, "Faction", "MEMBER_OF",
                role=m["role"],
            )
        for r in f.relations:
            world.link_entities(
                f.name, "Faction", r["with"], "Faction", "FACTION_REL",
                stance=r["stance"], reason=r["reason"],
            )
        for loc, strength in (getattr(f, "territory", None) or {}).items():
            world.link_entities(f.name, "Faction", loc, "Location", "CONTROLS", strength=float(strength))
    _sides_as_groups(world)
    # 每处地点的当前控制者（最强的一方）等：交给内容包规则 after(world_built, E)
    try:
        from rulebook import happen

        happen(world, "world_built")
    except Exception:
        logger.debug("world_built rules skipped", exc_info=True)


def _start_aim(world: "Neo4jWorld", who: str, aim: Dict[str, Any]) -> None:
    """一开局就想办成的事：记到这个人自己的清单上，和自己起的念头一样办（agent/intents.py）。"""
    import intents  # agent/ 已加进 sys.path

    if not world.run_query("MATCH (x {name: $n}) RETURN 1 AS ok LIMIT 1", n=aim["target_entity"]):
        logger.warning("%s 的目标引用了世界里没有的 %s", who, aim["target_entity"])
    elif not intents.ensure(world, who, dict(aim), now=0.0):
        logger.warning("%s 的目标记不上: %s", who, aim)


def _sides_as_groups(world: "Neo4jWorld") -> None:
    """人物身上的 faction 写的是一个群体的名字：有这个群体就成为成员；没有（"beast"、"bandit"……）
    就建一个以它为种类的群体（种类的默认特性见 content/base/rules/groups.pl，如见人就打）。"""
    rows = world.run_query(
        """
        MATCH (p:Person) WHERE coalesce(p.faction, '') <> ''
        OPTIONAL MATCH (f:Faction) WHERE toLower(f.name) = toLower(p.faction)
        RETURN p.name AS p, coalesce(f.name, p.faction) AS side, f IS NOT NULL AS known
        """
    ) or []
    for r in rows:
        if not r["known"]:
            world.run_query(
                "MERGE (f:Faction {name: $f}) ON CREATE SET f.kind = toLower($f), f.scale = 'small', f.status = 'active'",
                f=r["side"],
            )
        world.run_query(
            "MATCH (p:Person {name: $p}), (f:Faction {name: $f}) MERGE (p)-[:MEMBER_OF]->(f)",
            p=r["p"], f=r["side"],
        )


def build_from_blueprint(
    world: "Neo4jWorld",
    blueprint: EventBlueprint,
    *,
    clear: bool = True,
) -> Dict[str, Any]:
    """
    按蓝图创建节点与关系。

    clear=True 时先清空全库（与现有 rebuild 行为一致）。
    """
    bp = blueprint.normalized()
    # 先换成这个世界要的内容包：后面的物品原型、动作、规则都按它来
    from content import use_packs

    content = use_packs(bp.packs)
    if clear:
        world.clear_all()
        logger.info("Director cleared world before build")

    # World meta
    from leads import LINKS_V

    try:
        world.add_entity(
            "WorldMeta",
            entity_type="Meta",
            title=bp.title,
            premise=bp.premise,
            source=bp.source,
            event_title=bp.title,
            content_packs=",".join(content.packs) if bp.packs else "",
            survival=bool(bp.survival),
            links_v=LINKS_V,  # 新世界边建边记，不用补（agent/leads.py）
        )
    except Exception:
        # Meta 标签可选；失败不阻断
        logger.debug("WorldMeta node skipped", exc_info=True)

    # Locations
    for loc in bp.locations:
        props: Dict[str, Any] = {"description": loc.description}
        if loc.tags:
            props["tags"] = loc.tags
        if loc.map:
            props["map_x"], props["map_y"] = loc.map
        if loc.grid:
            props["grid_w"], props["grid_h"] = loc.grid
        if loc.indoor:
            props["indoor"] = True
        if loc.parent:
            props["parent"] = loc.parent
        if loc.area:
            props["area_x"], props["area_y"] = loc.area[0], loc.area[1]
        world.add_entity(loc.name, entity_type="Location", **props)

    for edge in bp.adjacencies:
        a, b = edge.a, edge.b
        if edge.locked:
            world.link_entities(
                a, "Location", b, "Location", "LOCKED_ADJACENT_TO", key=edge.key
            )
            world.link_entities(
                b, "Location", a, "Location", "LOCKED_ADJACENT_TO", key=edge.key
            )
        else:
            world.link_entities(a, "Location", b, "Location", "ADJACENT_TO")
            world.link_entities(b, "Location", a, "Location", "ADJACENT_TO")

    # Persons
    for person in bp.persons:
        props = {
            "hp": person.hp,
            "power_level": person.power_level,
            "personality": person.personality,
            "background": person.background,
            "parent_goal": person.parent_goal,
            "goal": getattr(person, "goal", "") or "",
            "values": person.values,
            "mood": person.mood,
            "role": person.role,
            "is_player": person.role == "player",
            "speech_style": person.speech_style or "",
            "verbal_tic": getattr(person, "verbal_tic", "") or "",
            "secret_policy": person.secret_policy or "share_gossip",
            "brain": getattr(person, "brain", "llm") or "llm",
            "trader": bool(getattr(person, "trader", False)),
            "sells": list(getattr(person, "sells", []) or []),
            "shop_stock": int(getattr(person, "shop_stock", 1) or 1),
            "max_hp": int(person.hp or 100),
        }
        if getattr(person, "faction", ""):
            props["faction"] = person.faction
        if getattr(person, "guard", False):
            props["guard"] = True
        if person.accepts_from:
            props["accepts_from"] = json.dumps(list(person.accepts_from), ensure_ascii=False)
        if getattr(person, "routine", None):
            props["routine"] = json.dumps(list(person.routine), ensure_ascii=False)
        for key in ("desire", "fear"):
            if getattr(person, key, ""):
                props[key] = getattr(person, key)
        for key, value in (getattr(person, "props", None) or {}).items():
            if key in props or key in _NOT_PROPS or value is None:
                continue  # 内置字段优先
            props[key] = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
        world.add_entity(person.name, entity_type="Person", **props)
        world.link_entities(person.name, "Person", person.located_at, "Location", "LOCATED_AT")
        world.link_entities(person.name, "Person", person.located_at, "Location", "VISITED")
        if person.works_at:
            world.link_entities(person.name, "Person", person.works_at, "Location", "WORKS_AT")

    # Items
    from rulebook import spawned_kinds

    for item in bp.items:
        props: Dict[str, Any] = {
            "value": item.value,
            "portable": True if item.portable is None else bool(item.portable),
        }
        if item.quest_flag:
            props["quest_flag"] = item.quest_flag
        if item.description:
            props["description"] = item.description
        if item.item_kind:
            props["item_kind"] = item.item_kind
        gives = spawned_kinds([item.effects_on, getattr(item, "script", None)])
        if gives:
            props["gives"] = gives  # 用它能变出哪几类东西：商店补货的规则要知道还弄不弄得到（market.pl）
        if item.locked:
            props["locked"] = True
        elif item.item_kind == "door":
            props["locked"] = bool(item.locked)
        if item.key_item:
            props["key_item"] = item.key_item
        if item.connects_to:
            props["connects_to"] = item.connects_to
        if item.item_kind == "door":
            props["portable"] = False
            props["locked"] = bool(item.locked)
        if item.effects_on:
            props["effects_on"] = json.dumps(item.effects_on, ensure_ascii=False)
        if item.accepts_from:
            props["accepts_from"] = json.dumps(list(item.accepts_from), ensure_ascii=False)
        if item.stamped:
            props["stamped"] = True
        elif (item.item_kind or "") == "document":
            props["stamped"] = bool(item.stamped)
        if item.fuel is not None:
            props["fuel"] = int(item.fuel)
        if item.lit is not None:
            props["lit"] = bool(item.lit)
        if getattr(item, "respawn_at", None):
            props["respawn_at"] = item.respawn_at
        if getattr(item, "script", None):
            props["script"] = json.dumps(item.script, ensure_ascii=False)
        if item.archetype:
            props["archetype"] = item.archetype
        if getattr(item, "teaches", None):
            props["teaches"] = json.dumps(item.teaches, ensure_ascii=False)
        if item.footprint:
            props["footprint_w"], props["footprint_h"] = item.footprint
        if item.pos:
            props["x"], props["y"] = item.pos
        if getattr(item, "container", False):
            props["container"] = True
        for k, v in (getattr(item, "props", None) or {}).items():
            props.setdefault(k, v)
        world.add_entity(item.name, entity_type="Item", **props)
        # script.initial_state → 物品属性（facing/steps/solved 等）
        init = {}
        if isinstance(getattr(item, "script", None), dict):
            init = item.script.get("initial_state") or {}
        if isinstance(init, dict):
            for k, v in init.items():
                if k in ("name", "script", "effects_on", "accepts_from"):
                    continue
                try:
                    world.run_query(
                        f"MATCH (i:Item {{name: $n}}) SET i.`{k}` = $v",
                        n=item.name,
                        v=v,
                    )
                except Exception:
                    pass
        if getattr(item, "contained_in", None):
            pass  # 装在容器里：等容器都建好再连（见下面）
        elif item.held_by and item.item_kind != "door" and item.portable is not False:
            world.link_entities(item.held_by, "Person", item.name, "Item", "HAS_ITEM")
        elif item.located_at:
            world.link_entities(item.name, "Item", item.located_at, "Location", "LOCATED_AT")
        if item.owned_by:
            world.link_entities(item.owned_by, "Person", item.name, "Item", "OWNS")
        elif item.held_by and item.item_kind != "door" and item.portable is not False:
            # 一开始就拿在手上的东西是他自己的
            world.link_entities(item.held_by, "Person", item.name, "Item", "OWNS")

    # 一开始就装在容器里的东西
    for item in bp.items:
        if getattr(item, "contained_in", None):
            world.link_entities(item.contained_in, "Item", item.name, "Item", "CONTAINS")

    _doors_for_locked_edges(world, bp)

    # Quests
    for quest in bp.quests:
        world.add_entity(
            quest.name,
            entity_type="Quest",
            description=quest.description,
            stage=quest.stage,
            state=quest.state,
            objective=quest.objective,
        )
        if quest.giver:
            world.link_entities(quest.giver, "Person", quest.name, "Quest", "GIVES_QUEST")
        for target in quest.involves:
            label = _entity_label_for_name(world, target)
            if label:
                world.link_entities(quest.name, "Quest", target, label, "INVOLVES")

    # Factions（先于 Fact：内情可挂在势力上）
    _build_factions(world, bp.factions)

    # Facts，再是传言（rumor 的 Fact：可以 ABOUT_FACT 它说的那件真事，所以真事先建）。谁知道都连 KNOWS
    from knowledge import add_fact, add_recipes

    import methods

    add_recipes(world)
    methods.add_methods(world)  # 先于 Fact：知识建的时候就跟它说的做法连上
    for fact in bp.facts:
        add_fact(world, fact.name, fact.text, secret_level=fact.secret_level,
                 faction=getattr(fact, "faction", None), known_by=fact.known_by, tags=fact.tags,
                 rules=fact.rules)
    for rumor in bp.rumors:
        add_fact(world, rumor.name, rumor.text, rumor=True, about=rumor.about, known_by=rumor.believed_by,
                 tags=rumor.tags)

    # Social：人和人之间的（认识、一家人、朋友 / 对头）、trust_toward_player、群体的 standing
    # 都是开局前的往事，写进关系档案（agent/dossier.py）；人和物之间的（LIKES 某样东西）照旧是边
    item_names = {i.name for i in bp.items}
    for a, rel, b in bp.social:
        if b in item_names:
            world.link_entities(a, "Person", b, "Item", rel)
    seed_dossiers(world, bp)

    try:
        import sys
        from pathlib import Path

        actions_path = str(Path(__file__).resolve().parent.parent / "actions")
        if actions_path not in sys.path:
            sys.path.insert(0, actions_path)
        from spatial import layout_regions, place_people, place_unplaced, save_authored_terrain

        # 先把地点落到同一张地形上（手画的地图直接用，否则按连接关系生成），再摆物品、给人落脚点
        if bp.terrain:
            save_authored_terrain(world, bp.terrain)
            # 图上画了人站在哪（director/tiled.py）：先放上去，place_people 只给没位置的找落脚点
            for name, cell in (bp.terrain.get("people") or {}).items():
                world.run_query("MATCH (p:Person {name: $n}) SET p.x = $x, p.y = $y", n=name, x=int(cell[0]), y=int(cell[1]))
            # 美术贴图（Tiled 画的世界）：游戏客户端照着画地面和墙（GET /api/art）
            if bp.terrain.get("art"):
                import uuid

                world.run_query("MERGE (a:TileArt {name: 'world'}) SET a.json = $j, a.version = $v",
                                j=json.dumps(bp.terrain["art"]), v=uuid.uuid4().hex)
            # 物品的坐标是相对它所在地点的（外接矩形左上角），地形存好了才知道
            for name, cell in (bp.terrain.get("items") or {}).items():
                world.run_query(
                    "MATCH (i:Item {name: $n})-[:LOCATED_AT]->(l:Location) WHERE l.area_x IS NOT NULL "
                    "SET i.x = $x - l.area_x, i.y = $y - l.area_y", n=name, x=int(cell[0]), y=int(cell[1]))
        layout_regions(world)
        place_unplaced(world)
        place_people(world)
    except Exception as e:
        logger.warning("格子布局失败: %s", e)

    try:
        import sys
        from pathlib import Path

        agent_path = str(Path(__file__).resolve().parent.parent / "agent")
        if agent_path not in sys.path:
            sys.path.insert(0, agent_path)
        from knowledge import seed

        for person in bp.persons:
            seed(world, person.name, person.knows)
            methods.believe(world, person.name, [f.name for f in bp.facts if person.name in (f.known_by or [])])
    except Exception as e:
        logger.warning("开局知识失败: %s", e)

    for person in bp.persons:
        for aim in getattr(person, "aims", None) or []:
            _start_aim(world, person.name, aim)

    try:
        import money  # agent/ 已在上面加进 sys.path

        # 起始的钱：蓝图里写的 coins 换成同样多张钞票（钱是世界里的东西，见 agent/money.py）
        for person in bp.persons:
            money.mint(world, person.name, int(getattr(person, "coins", 0) or 0))
        money.migrate(world)  # 蓝图里写成铜板（coin）的物品也换成钞票
    except Exception as e:
        logger.warning("起始的钱失败: %s", e)

    try:
        import job_board  # 要在发钱之后：酬劳不超过他手上的钱

        for r in bp.requests:
            job_board.post(world, str(r["poster"]), str(r["kind"]), reason=str(r.get("reason") or ""),
                           reward=None if r.get("reward") is None else int(r["reward"]))
    except Exception as e:
        logger.warning("开局的委托失败: %s", e)

    try:
        from rulebook import happen

        happen(world, "open_shops")  # 商人手上的、柜台里的货上架（content 规则 after）
    except Exception as e:
        logger.warning("开局上架失败: %s", e)

    try:
        import arrangements  # agent/ 已在上面加进 sys.path

        # 日程上的每一段记成一份长期约定（契约），Person.routine 成了它的镜像；
        # 加事件时蓝图重写了某人的日程：照蓝图对齐（没了的结束，新的记上）
        for person in bp.persons:
            if getattr(person, "routine", None):
                arrangements.sync_from(world, person.name, list(person.routine))
        arrangements.migrate(world)
    except Exception as e:
        logger.warning("日程约定失败: %s", e)

    summary = {
        "ok": True,
        "title": bp.title,
        "premise": bp.premise,
        "source": bp.source,
        "counts": {
            "locations": len(bp.locations),
            "persons": len(bp.persons),
            "items": len(bp.items),
            "quests": len(bp.quests),
            "facts": len(bp.facts),
            "rumors": len(bp.rumors),
            "adjacencies": len(bp.adjacencies),
            "social": len(bp.social),
            "factions": len(bp.factions),
        },
        "blueprint": bp.to_dict(),
    }
    # 编译本世界临时交互（effects_on × accepts_from）
    try:
        import sys
        from pathlib import Path

        actions_path = str(Path(__file__).resolve().parent.parent / "actions")
        if actions_path not in sys.path:
            sys.path.insert(0, actions_path)
        from world_interactions import (
            clear_interactions,
            compile_interactions_from_blueprint,
            refresh_interactions_from_world,
            set_interactions,
        )

        clear_interactions()
        compiled = compile_interactions_from_blueprint(bp)
        if compiled:
            set_interactions(compiled)
        else:
            compiled = refresh_interactions_from_world(world)
        summary["counts"]["interactions"] = len(compiled)
    except Exception as e:
        logger.warning("编译世界交互失败: %s", e)
        summary["interactions_error"] = str(e)

    logger.info(
        "Director built event '%s' (%s locs, %s persons, %s items, %s quests)",
        bp.title,
        summary["counts"]["locations"],
        summary["counts"]["persons"],
        summary["counts"]["items"],
        summary["counts"]["quests"],
    )
    return summary


def plan_and_build(
    world: "Neo4jWorld",
    prompt: str,
    *,
    clear: bool = True,
    force_mock: bool = False,
    template_id: Optional[str] = None,
    world_id: Optional[str] = None,
    draft: Optional[Dict[str, Any]] = None,
    map_id: Optional[str] = None,
) -> Dict[str, Any]:
    """规划 + 构建一站式入口。也可直接指定 world_id 加载模板世界。地图取自 map_id / 当前地图。"""
    from .planner import plan_event
    from .world_loader import load_world

    wid = (world_id or template_id or "").strip() or None
    if wid and not (prompt or "").strip():
        blueprint = load_world(wid)
    else:
        blueprint = plan_event(
            prompt,
            force_mock=force_mock,
            template_id=template_id,
            world_id=world_id,
            draft=draft,
            map_id=map_id,
            world=world,
        )
    return build_from_blueprint(world, blueprint, clear=clear)


# 世界文件里这些是开局的往事，不是 Person 的属性（写进关系档案）
_NOT_PROPS = {"name", "trust_toward_player"}
# 世界文件里的关系边 → （称呼，有多挂心，一句往事）
_HISTORY = {"FRIENDS_WITH": ("an old friend", 5.0, "An old friend."),
            "LIKES": ("a well-liked friend", 3.0, "Someone you like."),
            "RIVALS_WITH": ("an old rival", 4.0, "An old rival."),
            "FAMILY_OF": ("family", 4.0, "Family.")}


def _start_label(value: float, *, group: str = "") -> str:
    """世界文件里写的数（初始好感 / 群体的看法）只用来挑开局的称呼；之后看法由档案总结决定。"""
    if group:
        return f"someone {group} thinks well of" if value > 0 else f"someone {group} distrusts"
    if value >= 5:
        return "a friend"
    if value > 0:
        return "a friendly face"
    return "someone not to be trusted"


def seed_dossiers(world, bp) -> None:
    """开局前的往事进关系档案：认识 / 一家人 / 朋友 / 对头（social）、
    对玩家的初始好感（trust_toward_player）、群体成员对某人的看法（faction standing）。
    数字不存：只用来挑开局的称呼（label）和有多挂心（history 的分量取绝对值）。"""
    import dossier

    persons = {p.name: p for p in bp.persons}
    player = next((p.name for p in bp.persons if p.role == "player"), "")
    amount: Dict[Tuple[str, str], float] = {}
    summary: Dict[Tuple[str, str], str] = {}
    label: Dict[Tuple[str, str], str] = {}
    met: set = set()
    for a, rel, b in bp.social:
        if a not in persons or b not in persons or a == b:
            continue
        if rel in _HISTORY:
            word, value, text = _HISTORY[rel]
            for pair in ((a, b), (b, a)):
                amount[pair] = value
                label[pair] = word
                summary.setdefault(pair, text)
        elif rel == "KNOWS":
            met |= {(a, b), (b, a)}
    for f in getattr(bp, "factions", None) or []:  # 群体对某人的看法 = 每个成员档案里的一笔往事
        for who, value in (getattr(f, "standing", None) or {}).items():
            for m in f.members:
                if who in persons and m["name"] != who and float(value or 0):
                    amount.setdefault((m["name"], who), abs(float(value)))
                    label.setdefault((m["name"], who), _start_label(float(value), group=f.name))
    for p in bp.persons:
        props = getattr(p, "props", None) or {}
        start = props.get("trust_toward_player", getattr(p, "trust_toward_player", 0))
        try:
            start = float(start or 0)
        except (TypeError, ValueError):
            start = 0.0
        if player and p.name != player and start:
            amount[(p.name, player)] = abs(start)
            label.setdefault((p.name, player), _start_label(start))
    for (a, b) in sorted(set(amount) | set(summary) | met):
        try:
            if (a, b) in met and (a, b) not in amount and (a, b) not in summary:
                dossier.record(world, a, b, "met", "with", amount=0.0, at=0.0, log=False, stamp=False)
            dossier.seed(world, a, b, summary=summary.get((a, b), ""), amount=amount.get((a, b), 0.0),
                         label=label.get((a, b), ""))
        except Exception as e:  # noqa: BLE001
            print(f"[build] dossier {a} -> {b} failed: {e}")
