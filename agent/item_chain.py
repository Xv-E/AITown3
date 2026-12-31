"""
通用获取链规划 — 从世界交互表（effects_on × accepts_from）反推「怎么得到 / 用上某物」。

不含任何具体玩法：炉子、货架、点单板都只是世界数据。
  - 想对 target 使用东西：找能作用于 target 的工具；没有就按 accepts_from 的 kind 去获取。
  - 想得到某 kind：先看手上 → 再看地上 → 再找「哪条交互会 spawn_item 该 kind 给 @actor」递归求解。
计划里尚未出生的物品用占位符 `kind:<kind>`，执行时再绑定到手上同类物品。
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from registry import act

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

PlanStep = Tuple[str, List[str]]
KIND_PREFIX = "kind:"
MAX_DEPTH = 3


def kind_ref(kind: str) -> str:
    return f"{KIND_PREFIX}{kind}"


def parse_kind_ref(ref: str) -> Optional[str]:
    if isinstance(ref, str) and ref.startswith(KIND_PREFIX):
        return ref[len(KIND_PREFIX):].strip().lower() or None
    return None


@dataclass
class ItemInfo:
    name: str
    kind: str = ""
    portable: bool = True
    location: Optional[str] = None
    holder: Optional[str] = None
    props: Dict[str, Any] = field(default_factory=dict)

    def accepts(self) -> List[str]:
        raw = self.props.get("accepts_from")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = []
        return [str(x).strip().lower() for x in (raw or []) if x]


@dataclass
class Recipe:
    tool: str
    target: str
    preconditions: List[Dict[str, Any]] = field(default_factory=list)
    produces: List[str] = field(default_factory=list)
    consumes: bool = False
    # 用在目标上的效果（effects_on 的 ops），用来回答「哪样东西能把它的某个属性调高 / 调低」
    ops: List[Dict[str, Any]] = field(default_factory=list)

    def moves(self, prop: str, direction: str) -> bool:
        """这样用法会不会把目标的 prop 往 direction（up / down / set）推。
        prop = "contents"、up：往目标（容器）里放东西（spawn_item in @target，或 link @target CONTAINS ...）。"""
        for op in self.ops:
            if prop == CONTENTS:
                if direction == "up" and (
                        (op.get("op") == "spawn_item" and str(op.get("in") or "") == "@target")
                        or (op.get("op") == "link" and str(op.get("a") or "") == "@target"
                            and str(op.get("rel") or "").upper() == "CONTAINS")):
                    return True
                continue
            if str(op.get("entity") or "") != "@target" or str(op.get("prop") or "") != prop:
                continue
            if op.get("op") == "add_prop":
                try:
                    delta = float(op.get("delta") or 0)
                except (TypeError, ValueError):
                    continue
                if (delta > 0 and direction == "up") or (delta < 0 and direction == "down"):
                    return True
            elif op.get("op") == "set_prop":
                return True
        return False


CONTENTS = "contents"  # 告警 contains_lt 想要的：容器里的东西多起来（agent/item_scripts.py 的 wanted_change）


@dataclass
class WorldView:
    adjacency: Dict[str, List[str]] = field(default_factory=dict)
    items: Dict[str, ItemInfo] = field(default_factory=dict)
    person_loc: Dict[str, str] = field(default_factory=dict)
    recipes: List[Recipe] = field(default_factory=list)
    # 按范围读的视图（_load_known_view）没把每个人都读进来：不在 person_loc 里的人，问到时再单查一次（走名字索引）
    lookup: Optional[Callable[[str], Optional[str]]] = field(default=None, repr=False, compare=False)

    def kind_of(self, name: str) -> str:
        info = self.items.get(name)
        return info.kind if info else (parse_kind_ref(name) or "")

    def _person_at(self, name: str) -> Optional[str]:
        if name not in self.person_loc and self.lookup is not None:
            got = self.lookup(name)
            if got:
                self.person_loc[name] = got
        return self.person_loc.get(name)

    def location_of(self, entity: str) -> Optional[str]:
        if entity in self.person_loc:
            return self.person_loc[entity]
        info = self.items.get(entity)
        if not info:
            return self._person_at(entity) if self.lookup is not None else None
        if info.location:
            return info.location
        if info.holder:
            return self._person_at(info.holder)
        return None

    def producers_of(self, kind: str) -> List[Recipe]:
        k = kind.lower()
        return [r for r in self.recipes if k in r.produces]


def recipe_from_interaction(inter: Any) -> Recipe:
    produces: List[str] = []
    for op in getattr(inter, "planned_ops", None) or getattr(inter, "ops", None) or []:
        if op.get("op") != "spawn_item":
            continue
        if str(op.get("held_by") or "") != "@actor":
            continue
        if op.get("archetype"):
            from content import apply_archetype

            op = apply_archetype(dict(op))
        kind = str(op.get("item_kind") or "").strip().lower()
        if kind:
            produces.append(kind)
    return Recipe(
        tool=inter.tool,
        target=inter.target,
        preconditions=list(getattr(inter, "preconditions", None) or []),
        produces=produces,
        consumes=bool(getattr(inter, "consumes_tool", False)),
        ops=[dict(o) for o in getattr(inter, "ops", None) or [] if isinstance(o, dict)],
    )


def load_world_view(world: "Neo4jWorld", viewer: Optional[str] = None, wants: str = "",
                    try_out: bool = False) -> WorldView:
    """viewer 给定时只保留他知道的地点 / 物品（knowledge.py）：按范围读（_load_known_view），不读整个世界，
    结果跟读整个再过滤（filter_view）一样。
    wants：为了弄到 / 用这样东西来看的；她记得的东西太多时只取跟它有关、离得近的（coarse.narrow）。
    不给 viewer 是全知的视图（整个世界）。"""
    if viewer:
        from knowledge import filter_view, load_knowledge

        k = load_knowledge(world, viewer)
        if k.omniscient:
            return _load_true_view(world)
        if try_out:  # 点名拿什么去用在什么上：不知道有没有用也可以试
            k.hidden_rules = set()
        if wants:
            from coarse import narrow

            k = narrow(world, viewer, k, [{"op": "has_item", "item": wants}])
        return filter_view(_load_known_view(world, viewer, k), viewer, k)
    return _load_true_view(world)


_ITEM_ROWS = """
        OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location)
        OPTIONAL MATCH (p:Person)-[:HAS_ITEM]->(i)
        RETURN i.name AS name, coalesce(i.item_kind, '') AS kind,
               coalesce(i.portable, true) AS portable,
               l.name AS loc, p.name AS holder, properties(i) AS props
"""


def _add_items(view: WorldView, rows: Any) -> None:
    for r in rows or []:
        name = r.get("name")
        if not name:
            continue
        view.items[name] = ItemInfo(
            name=name,
            kind=str(r.get("kind") or "").lower(),
            portable=bool(r.get("portable")),
            location=r.get("loc"),
            holder=r.get("holder"),
            props=dict(r.get("props") or {}),
        )


def _add_recipes(view: WorldView) -> None:
    try:
        from world_interactions import list_interactions

        view.recipes = [recipe_from_interaction(it) for it in list_interactions()]
    except Exception:
        view.recipes = []


def _person_lookup(world: "Neo4jWorld") -> Callable[[str], Optional[str]]:
    def find(name: str) -> Optional[str]:
        rows = world.run_query(
            "MATCH (p:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS loc LIMIT 1", n=name) or []
        return rows[0].get("loc") if rows else None

    return find


def _load_known_view(world: "Neo4jWorld", me: str, k: Any) -> WorldView:
    """filter_view 会留下的那些（和它判断时要看的）：她知道的地点、她在的地方和隔壁、这些地方之间的路；
    她手上的、这些地方的固定设施、信念里的东西；她自己和这些地方的人在哪（别人问到再单查）。"""
    view = WorldView(lookup=_person_lookup(world))
    row = (world.run_query(
        """
        MATCH (me:Person {name: $me})
        OPTIONAL MATCH (me)-[:LOCATED_AT]->(h:Location)
        OPTIONAL MATCH (h)-[:ADJACENT_TO]->(n:Location)
        RETURN h.name AS here, collect(DISTINCT n.name) AS near
        """, me=me) or [{}])[0]
    places = sorted(set(k.places) | {p for p in [row.get("here")] + list(row.get("near") or []) if p})
    for r in world.run_query(  # 出路通到她不知道的地方也读（filter_view 留下键、去掉那些邻居）
        "MATCH (a:Location)-[:ADJACENT_TO]->(b:Location) WHERE a.name IN $places "
        "RETURN a.name AS a, b.name AS b", places=places) or []:
        if r.get("a") and r.get("b"):
            view.adjacency.setdefault(r["a"], []).append(r["b"])
    for nbrs in view.adjacency.values():
        nbrs.sort()
    for r in world.run_query(
        """
        MATCH (p:Person {name: $me})-[:LOCATED_AT]->(l:Location) RETURN p.name AS name, l.name AS loc
        UNION
        MATCH (p:Person)-[:LOCATED_AT]->(l:Location) WHERE l.name IN $places AND coalesce(p.invisible, false) = false
        RETURN p.name AS name, l.name AS loc
        """, me=me, places=places) or []:
        if r.get("name"):
            view.person_loc[r["name"]] = r.get("loc")
    _add_items(view, world.run_query(
        """
        CALL {
          MATCH (:Person {name: $me})-[:HAS_ITEM]->(i:Item) RETURN i
          UNION
          MATCH (l:Location)<-[:LOCATED_AT]-(i:Item) WHERE l.name IN $places AND i.portable = false RETURN i
          UNION
          MATCH (i:Item) WHERE i.name IN $believed RETURN i
        }
        WITH i""" + _ITEM_ROWS, me=me, places=places, believed=sorted(k.items)))
    _add_recipes(view)
    return view


def load_recipe_view(world: "Neo4jWorld") -> WorldView:
    """只给 describe_recipes 用：配方点名的那几样东西（工具、对象）在哪，不读整个世界。"""
    view = WorldView(lookup=_person_lookup(world))
    _add_recipes(view)
    names = sorted({n for r in view.recipes for n in (r.tool, r.target) if n})
    _add_items(view, world.run_query("MATCH (i:Item) WHERE i.name IN $names WITH i" + _ITEM_ROWS, names=names))
    return view


def _load_true_view(world: "Neo4jWorld") -> WorldView:
    view = WorldView()
    for r in world.run_query(
        "MATCH (a:Location)-[:ADJACENT_TO]->(b:Location) RETURN a.name AS a, b.name AS b"
    ) or []:
        if r.get("a") and r.get("b"):
            view.adjacency.setdefault(r["a"], []).append(r["b"])
    for nbrs in view.adjacency.values():
        nbrs.sort()  # 一样近的几条路挑哪条：不看库里读出来的先后
    for r in world.run_query(
        """
        MATCH (p:Person)-[:LOCATED_AT]->(l:Location)
        RETURN p.name AS name, l.name AS loc
        """
    ) or []:
        if r.get("name"):
            view.person_loc[r["name"]] = r.get("loc")
    _add_items(view, world.run_query("MATCH (i:Item)" + _ITEM_ROWS))
    _add_recipes(view)
    return view


def _prop_value(view: WorldView, entity: str, prop: str) -> Any:
    info = view.items.get(entity)
    return info.props.get(prop) if info else None


def preconditions_hold(view: WorldView, recipe: Recipe, actor: str) -> bool:
    """规划期只评估数值 / 属性条件；位置、持有类条件交给执行期 check。"""
    ctx = {"@actor": actor, "@tool": recipe.tool, "@target": recipe.target}
    for cond in recipe.preconditions:
        op = str(cond.get("op") or "")
        if op not in ("prop_gte", "prop_eq", "prop_neq"):
            continue
        entity = ctx.get(str(cond.get("entity")), str(cond.get("entity")))
        got = _prop_value(view, entity, str(cond.get("prop") or ""))
        want = cond.get("value")
        if op == "prop_gte":
            try:
                if float(got if got is not None else 0) < float(want or 0):
                    return False
            except (TypeError, ValueError):
                return False
        elif op == "prop_eq" and got != want:
            return False
        elif op == "prop_neq" and got == want:
            return False
    return True


class ChainPlanner:
    """在 WorldView 快照上模拟「走路 / 拿起 / 使用」，产出可执行步骤。"""

    def __init__(self, view: WorldView, character: str, *, max_depth: int = MAX_DEPTH):
        self.view = view
        self.character = character
        self.max_depth = max_depth
        self.loc = view.person_loc.get(character)
        self.held: List[Tuple[str, str]] = [
            (n, i.kind) for n, i in view.items.items() if i.holder == character
        ]
        self.claimed: set = set()
        self.steps: List[PlanStep] = []
        self.error = ""

    # ----- 状态快照（递归失败时回滚）-----
    def _save(self):
        return (len(self.steps), self.loc, list(self.held), set(self.claimed))

    def _restore(self, snap) -> None:
        n, loc, held, claimed = snap
        del self.steps[n:]
        self.loc, self.held, self.claimed = loc, held, claimed

    # ----- 寻路 -----
    def _route(self, dest: str) -> Optional[List[str]]:
        if not self.loc or not dest:
            return None
        if self.loc == dest:
            return [self.loc]
        prev: Dict[str, Optional[str]] = {self.loc: None}
        q = deque([self.loc])
        while q:
            cur = q.popleft()
            for nxt in self.view.adjacency.get(cur, []):
                if nxt in prev:
                    continue
                prev[nxt] = cur
                if nxt == dest:
                    path = [dest]
                    while prev[path[-1]] is not None:
                        path.append(prev[path[-1]])  # type: ignore[arg-type]
                    return list(reversed(path))
                q.append(nxt)
        return None

    def distance(self, dest: Optional[str]) -> int:
        route = self._route(dest) if dest else None
        return len(route) - 1 if route else 10_000

    def go(self, dest: str) -> bool:
        route = self._route(dest)
        if route is None:
            self.error = f"No route from {self.loc} to {dest}"
            return False
        for a, b in zip(route, route[1:]):
            self.steps.append((act("travel"), [self.character, a, b]))
        self.loc = dest
        return True

    # ----- 持有 -----
    def _held_ref(self, *, name: str = "", kind: str = "") -> Optional[str]:
        for n, k in self.held:
            if n in self.claimed:
                continue
            if name and n == name:
                return n
            if kind and k == kind:
                return n
        return None

    def _drop_held(self, ref: str) -> None:
        for idx, (n, _k) in enumerate(self.held):
            if n == ref:
                del self.held[idx]
                return

    def obtain_item(self, name: str) -> Optional[str]:
        if self._held_ref(name=name):
            return name
        info = self.view.items.get(name)
        if info is None or info.holder or not info.portable or not info.location:
            self.error = f"{name} cannot be picked up"
            return None
        if name in self.claimed:
            return None
        if not self.go(info.location):
            return None
        self.steps.append((act("take"), [self.character, name, info.location]))
        self.held.append((name, info.kind))
        return name

    def obtain_kind(self, kind: str, depth: int, *, allow_craft: bool = True) -> Optional[str]:
        kind = kind.lower()
        held = self._held_ref(kind=kind)
        if held:
            return held
        ground = [
            i for i in self.view.items.values()
            if i.kind == kind and i.portable and i.location and not i.holder
            and i.name not in self.claimed
        ]
        ground.sort(key=lambda i: (self.distance(i.location), i.name))
        for info in ground:
            snap = self._save()
            got = self.obtain_item(info.name)
            if got:
                return got
            self._restore(snap)
        if not allow_craft or depth <= 0:
            self.error = f"No {kind} available"
            return None
        for recipe in self.view.producers_of(kind):
            if not preconditions_hold(self.view, recipe, self.character):
                continue
            snap = self._save()
            if self.use_on(recipe.tool, recipe.target, depth - 1):
                return self._held_ref(kind=kind)
            self._restore(snap)
        self.error = f"No way to obtain {kind}"
        return None

    def _resolve_tool(self, ref: str, depth: int) -> Optional[str]:
        kind = parse_kind_ref(ref)
        if kind:
            return self.obtain_kind(kind, depth)
        return self.obtain_item(ref)

    def use_on(self, tool_ref: str, target: str, depth: int) -> bool:
        tool = self._resolve_tool(tool_ref, depth)
        if not tool:
            return False
        recipe = next(
            (r for r in self.view.recipes if r.tool == tool and r.target == target), None
        )
        if recipe and not preconditions_hold(self.view, recipe, self.character):
            self.error = f"{tool} cannot be used on {target} right now"
            return False
        self.claimed.add(tool)
        t_loc = self.view.location_of(target)
        if not t_loc or not self.go(t_loc):
            self.error = self.error or f"Cannot reach {target}"
            return False
        self.steps.append(("use_on", [self.character, tool, target, t_loc, t_loc]))
        consumes = recipe.consumes if recipe else True
        if consumes:
            self._drop_held(tool)
        for kind in (recipe.produces if recipe else []):
            ref = kind_ref(kind)
            self.held.append((ref, kind))
        self.claimed.discard(tool)
        return True

    def use_self(self, ref: str, *, craft: bool = False) -> bool:
        kind = parse_kind_ref(ref)
        item = (
            self.obtain_kind(kind, self.max_depth if craft else 0, allow_craft=craft)
            if kind else self.obtain_item(ref)
        )
        if not item:
            return False
        self.steps.append((act("consume"), [self.character, item]))
        self._drop_held(item)
        return True


def tool_options(
    view: WorldView, target: str, prefer_kind: str = "", want: Optional[Tuple[str, str]] = None
) -> List[str]:
    """能作用于 target 的工具引用：具体工具名 + 目标 accepts_from 里的 kind 占位。
    want = (属性, up / down / set)：只要用了能把目标这个属性往那边推的（从物品效果里看出来，不靠作者点名）。"""
    prefer = (prefer_kind or "").strip().lower()
    helps = [r for r in view.recipes if r.target == target and (want is None or r.moves(*want))]
    out: List[str] = []
    for r in helps:
        if prefer and view.kind_of(r.tool) != prefer:
            continue
        if r.tool not in out:
            out.append(r.tool)
    info = view.items.get(target)
    accepted_kinds = [
        a[len(KIND_PREFIX):] for a in (info.accepts() if info else []) if a.startswith(KIND_PREFIX)
    ]
    if want is not None:
        # 还没有的东西（要现做的饭）看原型：它的 effects_on 用在这类目标上能不能推动这个属性
        useful = {view.kind_of(r.tool) for r in helps}
        target_kind = view.kind_of(target)
        accepted_kinds = [k for k in accepted_kinds
                          if k in useful or _kind_moves(k, target, target_kind, want)]
    if prefer and prefer in accepted_kinds:
        out.append(kind_ref(prefer))
    elif not prefer:
        out.extend(kind_ref(k) for k in accepted_kinds if kind_ref(k) not in out)
    return out


def _kind_moves(kind: str, target: str, target_kind: str, want: Tuple[str, str]) -> bool:
    try:
        from content import get_content

        archetypes = get_content().archetypes
    except Exception:
        return False
    for spec in archetypes.values():
        if str(spec.get("item_kind") or "").lower() != kind:
            continue
        for eff in spec.get("effects_on") or []:
            if not isinstance(eff, dict):
                continue
            aim = str(eff.get("target") or "").lower()
            if aim not in (target.lower(), f"kind:{target_kind}"):
                continue
            if Recipe(tool=kind_ref(kind), target=target, ops=list(eff.get("ops") or [])).moves(*want):
                return True
    return False


def plan_use_on(
    view: WorldView,
    character: str,
    target: str,
    *,
    prefer_kind: str = "",
    want: Optional[Tuple[str, str]] = None,
    max_depth: int = MAX_DEPTH,
) -> Tuple[Optional[List[PlanStep]], str]:
    options = tool_options(view, target, prefer_kind, want)
    if not options:
        return None, f"Nothing can be used on {target}"
    held = {n for n, i in view.items.items() if i.holder == character}

    def _rank(ref: str) -> Tuple[int, int]:
        if ref in held:
            return (0, 0)
        info = view.items.get(ref)
        if info is not None:
            if info.holder:
                return (9, 0)
            planner = ChainPlanner(view, character)
            return (1, planner.distance(info.location))
        return (2, 0)

    last_error = ""
    for ref in sorted(options, key=_rank):
        recipe = next((r for r in view.recipes if r.tool == ref and r.target == target), None)
        if recipe and not preconditions_hold(view, recipe, character):
            last_error = f"{ref} cannot be used on {target} right now"
            continue
        planner = ChainPlanner(view, character, max_depth=max_depth)
        if planner.use_on(ref, target, max_depth):
            return planner.steps, ""
        last_error = planner.error or last_error
    return None, last_error or f"No usable tool for {target}"


def plan_obtain(
    view: WorldView,
    character: str,
    ref: str,
    *,
    max_depth: int = MAX_DEPTH,
) -> Tuple[Optional[List[PlanStep]], str]:
    planner = ChainPlanner(view, character, max_depth=max_depth)
    got = planner._resolve_tool(ref, max_depth)
    if not got:
        return None, planner.error or f"Cannot obtain {ref}"
    return planner.steps, ""


def plan_use_self(
    view: WorldView,
    character: str,
    ref: str,
    *,
    craft: bool = False,
) -> Tuple[Optional[List[PlanStep]], str]:
    planner = ChainPlanner(view, character)
    if not planner.use_self(ref, craft=craft):
        return None, planner.error or f"Cannot use {ref}"
    return planner.steps, ""


def resolve_step_args(world: "Neo4jWorld", actor: str, args: List[str], action: str = "") -> List[str]:
    """执行期把 `kind:x` 占位绑定到一件真的同类物品。
    动作参数写着从哪来（source）：ground = 这里地上的；held = 自己手上的；别的先找手上、再找这里地上的。
    同一步里好几个同类占位（做菜要两颗甘蓝）绑到不同的物品上；成叠的（钞票，agent/stacks.py）
    一叠够几件就能绑几个占位，动作执行时每次从那叠里拆一件。"""
    sources: List[str] = []
    if action:
        try:
            from content import get_content

            sources = [str(p.get("source") or "") for p in (get_content().actions.get(action) or {}).get("params") or []]
        except Exception:  # noqa: BLE001
            sources = []
    used: List[str] = []
    left: Dict[Tuple[str, str], int] = {}  # (种类, 那叠的名字) -> 叠里还能再绑几个占位
    out: List[str] = []
    for idx, a in enumerate(args):
        kind = parse_kind_ref(a)
        if not kind:
            out.append(a)
            continue
        again = next((n for (k, n), c in left.items() if k == kind and c > 0), None)
        if again is not None:
            left[(kind, again)] -= 1
            out.append(again)
            continue
        source = sources[idx] if idx < len(sources) else ""
        picks: List[Dict[str, Any]] = []
        for where in (("ground",) if source == "ground" else ("held",) if source == "held" else ("held", "ground")):
            picks = _kind_items(world, actor, kind, where, used, handing=action == "give")
            if picks:
                break
        name = str(picks[0]["name"]) if picks else a
        if picks:
            used.append(name)
            left[(kind, name)] = max(0, int(picks[0].get("units") or 1) - 1)
        out.append(name)
    return out


def _kind_items(world: "Neo4jWorld", actor: str, kind: str, where: str, skip: List[str], *,
                handing: bool = False) -> List[Dict[str, Any]]:
    """这个种类的一件：[{name, units}]（units = 一叠有几件，别的 1）。
    手上替客人放着的（kept，deals._put_by）只有递东西（handing）时才算：没有自己的，宁可这一步做不成，也不吃他的。"""
    if where == "held":
        q = """
            MATCH (p:Person {name: $n})-[:HAS_ITEM]->(i:Item)
            WHERE (toLower(coalesce(i.item_kind, '')) = $k OR toLower(coalesce(i.archetype, '')) = $k)
              AND NOT i.name IN $skip
              AND ($handing OR NOT coalesce(i.kept, false) OR EXISTS { MATCH (p)-[:OWNS]->(i) })
            RETURN i.name AS name, coalesce(i.count, 1) AS units
            ORDER BY EXISTS { MATCH (o:Person)-[:OWNS]->(i) WHERE o.name <> $n }, i.name LIMIT 1  // 自己的先用
            """
    else:
        q = """
            MATCH (p:Person {name: $n})-[:LOCATED_AT]->(l:Location)<-[:LOCATED_AT]-(i:Item)
            WHERE (toLower(coalesce(i.item_kind, '')) = $k OR toLower(coalesce(i.archetype, '')) = $k)
              AND NOT ()-[:HAS_ITEM]->(i) AND NOT i.name IN $skip
            RETURN i.name AS name, coalesce(i.count, 1) AS units ORDER BY i.name LIMIT 1
            """
    rows = world.run_query(q, n=actor, k=kind, skip=list(skip), **({"handing": handing} if where == "held" else {})) or []
    return [r for r in rows if r.get("name")]


# ----- 给 LLM 读的通用描述 -----

def describe_recipes(view: WorldView, *, limit: int = 12) -> List[str]:
    """「X 用在 Y 上 → 得到 Z」，按 kind 去重。"""
    seen = set()
    lines: List[str] = []
    for r in view.recipes:
        if not r.produces:
            continue
        tool_kind = view.kind_of(r.tool) or r.tool
        key = (tool_kind, r.target, tuple(r.produces))
        if key in seen:
            continue
        seen.add(key)
        where = view.location_of(r.target) or "?"
        lines.append(
            f"- use a {tool_kind} on {r.target} (at {where}) -> get {', '.join(r.produces)}"
        )
        if len(lines) >= limit:
            break
    return lines
