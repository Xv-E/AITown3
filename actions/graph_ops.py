"""通用图操作原语（白名单）— 不含 unlock 等游戏语义。"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from action import (
    get_item_holder,
    get_item_location,
    get_person_location,
    get_property,
    set_property,
)

logger = logging.getLogger(__name__)


def resolve_token(token: Any, ctx: Dict[str, str]) -> Any:
    if not isinstance(token, str):
        return token
    if token.startswith("@"):
        key = token[1:]
        if key not in ctx:
            raise ValueError(f"Unknown placeholder: {token}")
        return ctx[key]
    return token


class _GraphCtx(dict):
    """占位符上下文；支持 `@target.prop` / `@actor.prop` 读取实体属性。"""

    def __init__(self, world, base: Dict[str, str]):
        super().__init__(base)
        self._world = world

    def _lookup(self, key: str) -> Any:
        head, _, prop = key.partition(".")
        if not prop or not dict.__contains__(self, head):
            raise KeyError(key)
        entity = dict.__getitem__(self, head)
        for label in ("Item", "Person", "Location"):
            if self._world.get_entity_by_name(entity, label=label):
                value = get_property(self._world, entity, label, prop)
                if value is None:
                    raise KeyError(key)
                return value
        raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        if dict.__contains__(self, key):
            return True
        try:
            self._lookup(str(key))
            return True
        except KeyError:
            return False

    def __missing__(self, key: str) -> Any:
        return self._lookup(key)


def _with_world(world, ctx: Dict[str, str]) -> Dict[str, str]:
    if isinstance(ctx, _GraphCtx) or world is None:
        return ctx
    return _GraphCtx(world, ctx)


def _ctx(
    *,
    actor: str,
    tool: str,
    target: str,
    target_loc: str = "",
) -> Dict[str, str]:
    return {
        "actor": actor,
        "tool": tool,
        "target": target,
        "target_loc": target_loc or "",
    }


_LABELS = ("Location", "Person", "Item", "Faction", "Quest")


def node_label(world, name: str, default: str = "Location") -> str:
    """A condition that names no label (a quest's has_rel between two people, say): use what the node
    actually is. Unknown names fall back to `default` (the old behaviour: places)."""
    try:
        rows = world.run_query("MATCH (n {name: $n}) RETURN labels(n) AS ls LIMIT 4", n=name) or []
    except Exception:  # noqa: BLE001
        return default
    found = {label for r in rows for label in (r.get("ls") or [])}
    return next((label for label in _LABELS if label in found), default)


def check_condition(world, cond: Dict[str, Any], ctx: Dict[str, str]) -> Tuple[bool, str]:
    """条件可带 "message"（失败时的说明，支持 @占位符）。"""
    ctx = _with_world(world, ctx)
    ok, reason = _check_condition(world, cond, ctx)
    if not ok and cond.get("message"):
        reason = render_text(str(cond["message"]), ctx)
    return ok, reason


def render_text(text: str, ctx: Dict[str, str]) -> str:
    import re

    def sub(m: "re.Match[str]") -> str:
        try:
            return str(resolve_token(m.group(0), ctx))
        except Exception:
            return m.group(0)

    return re.sub(r"@[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?", sub, text)


def _check_condition(world, cond: Dict[str, Any], ctx: Dict[str, str]) -> Tuple[bool, str]:
    op = (cond.get("op") or "").strip()
    try:
        if op == "prop_eq":
            entity = resolve_token(cond["entity"], ctx)
            label = cond.get("label") or "Item"
            prop = cond["prop"]
            want = cond.get("value")
            got = get_property(world, entity, label, prop)
            if isinstance(want, bool):
                if bool(got) != want:
                    return False, f"{entity}.{prop} expected {want}, got {got}"
            elif got != want:
                return False, f"{entity}.{prop} expected {want}, got {got}"
            return True, "ok"

        if op == "prop_neq":
            entity = resolve_token(cond["entity"], ctx)
            label = cond.get("label") or "Item"
            prop = cond["prop"]
            want = cond.get("value")
            got = get_property(world, entity, label, prop)
            # strict：只有真等于 value 才算（未设置的属性不等于 false）
            if isinstance(want, bool) and not cond.get("strict"):
                if bool(got) == want:
                    return False, cond.get("message") or f"{entity}.{prop} should not be {want}"
            elif got == want:
                return False, cond.get("message") or f"{entity}.{prop} should not be {want}"
            return True, "ok"

        if op == "prop_gte":
            entity = resolve_token(cond["entity"], ctx)
            label = cond.get("label") or "Item"
            prop = cond["prop"]
            # value 可以是另一个实体的属性：{"value": "@i.value"}（钱够不够付这件东西的价）
            want = float(resolve_token(cond.get("value") or 0, ctx) or 0)
            got = get_property(world, entity, label, prop)
            try:
                got_n = float(got if got is not None else 0)
            except (TypeError, ValueError):
                return False, f"{entity}.{prop} is not numeric: {got}"
            if got_n < want:
                return False, f"{entity}.{prop}={got_n} < {want}"
            return True, "ok"

        if op == "has_item":
            person = resolve_token(cond["person"], ctx)
            item = resolve_token(cond["item"], ctx)
            if isinstance(item, str) and item.lower().startswith("kind:"):
                # 某类东西至少 count 件（一叠钞票按张数算，agent/stacks.py）
                import stacks

                kind = item[len("kind:"):].strip().lower()
                want = max(1, int(cond.get("count") or 1))
                got = stacks.held_any(world, person, kind)
                if got < want:
                    return False, f"{person} has {got} {kind}, not {want}"
                return True, "ok"
            if get_item_holder(world, item) != person:
                return False, f"{person} is not holding {item}"
            return True, "ok"

        if op == "may_use":
            # 约定给的使用权（agent/deals.py：ENTRUSTED）
            import deals

            person, item = resolve_token(cond["person"], ctx), resolve_token(cond["item"], ctx)
            if not deals.may_use(world, person, item):
                return False, f"{person} has no say over {item}"
            return True, "ok"

        if op == "person_at":
            person = resolve_token(cond["person"], ctx)
            loc = resolve_token(cond["location"], ctx)
            cur = get_person_location(world, person)
            if cur != loc:
                return False, f"{person} is not at {loc} (at {cur})"
            return True, "ok"

        if op == "item_at":
            entity = resolve_token(cond["entity"], ctx)
            loc = resolve_token(cond["location"], ctx)
            cur = get_item_location(world, entity)
            if cur != loc:
                return False, f"{entity} is not at {loc} (at {cur})"
            return True, "ok"

        if op == "has_rel":
            a = resolve_token(cond["a"], ctx)
            b = resolve_token(cond["b"], ctx)
            a_label = cond.get("a_label") or node_label(world, a)
            b_label = cond.get("b_label") or node_label(world, b)
            rel = cond.get("rel") or "ADJACENT_TO"
            has = world.has_directed_relationship if cond.get("directed") else world.has_relationship
            if not has(a, a_label, b, b_label, rel):
                return False, cond.get("message") or f"Missing relationship {a}-[{rel}]->{b}"
            return True, "ok"

        if op == "any":
            reasons = []
            for sub in cond.get("of") or []:
                ok, why = check_condition(world, sub, ctx)
                if ok:
                    return True, "ok"
                reasons.append(why)
            return False, cond.get("message") or " / ".join(reasons) or "no alternative holds"

        if op == "prop_in":
            # values 里任一匹配；prefix=true 时按前缀匹配（均不区分大小写）
            entity = resolve_token(cond["entity"], ctx)
            label = cond.get("label") or "Item"
            prop = cond["prop"]
            got = entity if prop == "name" else get_property(world, entity, label, prop)
            got_s = str(got or "").lower()
            values = [str(v).lower() for v in cond.get("values") or []]
            hit = any(got_s.startswith(v) for v in values) if cond.get("prefix") else got_s in values
            if not hit:
                return False, cond.get("message") or f"{entity}.{prop}={got} not in {values}"
            return True, "ok"

        if op == "neq":
            a = resolve_token(cond["a"], ctx)
            b = resolve_token(cond["b"], ctx)
            if a == b:
                return False, cond.get("message") or f"{a} must differ from {b}"
            return True, "ok"

        if op == "not_held":
            item = resolve_token(cond["item"], ctx)
            holder = get_item_holder(world, item)
            if holder is not None:
                return False, f"{item} is already held by {holder}"
            return True, "ok"

        if op == "prop_lte":
            entity = resolve_token(cond["entity"], ctx)
            label = cond.get("label") or "Item"
            prop = cond["prop"]
            want = float(resolve_token(cond.get("value") or 0, ctx) or 0)
            got = get_property(world, entity, label, prop)
            try:
                got_n = float(got if got is not None else 0)
            except (TypeError, ValueError):
                return False, f"{entity}.{prop} is not numeric: {got}"
            if got_n > want:
                return False, cond.get("message") or f"{entity}.{prop}={got_n} > {want}"
            return True, "ok"

        if op == "holds":
            # 内容包规则里的 goal 成立吗（Prolog，@参数 换成名字）；规划时当作成立，执行时才真正检查
            import re

            from prolog_engine import atom
            from rulebook import holds

            goal = re.sub(r"@([A-Za-z_][A-Za-z0-9_.]*)", lambda m: atom(resolve_token(m.group(0), ctx)), cond["goal"])
            if not holds(world, goal):
                return False, render_text(cond.get("message") or f"not true: {cond['goal']}", ctx)
            return True, "ok"

        if op == "money_gte":
            # 手上的钞票够不够：value 可以是 @i.price，再乘 scale（见 agent/money.py）
            from money import have

            who = str(resolve_token(cond["person"], ctx))
            need = _money_amount(cond.get("value"), cond.get("scale"), ctx)
            got = have(world, who)
            if got < need:
                return False, render_text(cond.get("message") or f"Need {need} cash (have {got})", ctx)
            return True, "ok"

        if op == "count":
            # 统计物品数：按 archetype / kind（可多个），可限定 location；gte / lte 比较
            n = count_items(
                world,
                archetypes=_as_list(cond.get("archetype")),
                kinds=_as_list(cond.get("kind")),
                location=resolve_token(cond["location"], ctx) if cond.get("location") else None,
            )
            if cond.get("gte") is not None and n < int(cond["gte"]):
                return False, cond.get("message") or f"Need at least {cond['gte']} (have {n})"
            if cond.get("lte") is not None and n > int(cond["lte"]):
                return False, cond.get("message") or f"Need at most {cond['lte']} (have {n})"
            return True, "ok"

        if op == "not_has_rel":
            a = resolve_token(cond["a"], ctx)
            b = resolve_token(cond["b"], ctx)
            a_label = cond.get("a_label") or node_label(world, a)
            b_label = cond.get("b_label") or node_label(world, b)
            rel = cond.get("rel") or "ADJACENT_TO"
            if world.has_relationship(a, a_label, b, b_label, rel):
                return False, f"Relationship should not exist {a}-[{rel}]->{b}"
            return True, "ok"

        if op == "knows":
            # 要学才会的动作：学过了（known_actions 里有）才做得了；没这个属性的人什么都会
            from knowledge import knows_action

            person = resolve_token(cond["person"], ctx)
            if knows_action(_props(world, person, "Person"), str(cond.get("action") or "")):
                return True, "ok"
            return False, f"{person} hasn't learned how to do that yet"

        if op == "knows_about":
            # 弄清楚一样东西：上面写着字的读过了；别的，比 had（定下目标时知道的几件）多知道一点
            from knowledge import known_about, writings

            person, about = str(resolve_token(cond["person"], ctx)), str(resolve_token(cond["about"], ctx))
            text = writings(world, person, [about]).get(about)
            if not text["unread"] if text else len(known_about(world, person, about)) > int(cond.get("had") or 0):
                return True, "ok"
            return False, f"{person} has learnt nothing new about {about}"

        if op == "teaches":
            # 这件东西带着知识（书、信、地图……）；给了 person 就要有这人还没学到的
            from knowledge import facts_of, news_for, teaches

            item = resolve_token(cond["item"], ctx)
            props = _props(world, item, "Item")
            if not cond.get("person"):
                if any(teaches(props).values()):
                    return True, "ok"
                return False, f"There is nothing to learn from {item}"
            person = str(resolve_token(cond["person"], ctx))
            rows = world.run_query(
                "MATCH (:Person {name: $n})-[:KNOWS]->(l:Location) RETURN collect(l.name) AS places", n=person,
            ) or [{}]
            facts = [f["name"] for f in facts_of(world, person)]
            if any(news_for(props, _props(world, person, "Person"), places=rows[0].get("places") or [],
                            facts=facts).values()):
                return True, "ok"
            return False, f"There is nothing new for {person} to learn from {item}"

        return False, f"Unknown condition primitive: {op}"
    except Exception as e:
        return False, str(e)


def _props(world, name: str, label: str) -> Dict[str, Any]:
    rows = world.run_query(f"MATCH (n:{label} {{name: $name}}) RETURN properties(n) AS p", name=name) or []
    return dict(rows[0].get("p") or {}) if rows else {}


def learn_from(world, person: str, item: str) -> Dict[str, List[str]]:
    """把一件东西带的知识学会：动作进 Person.known_actions（原来什么都会的人不用记），
    地点、事实都连 KNOWS（agent/knowledge.py）。返回这次新学到的。"""
    from knowledge import know_places, learn_actions, learn_facts, teaches

    t = teaches(_props(world, item, "Item"))
    # 读过什么：对话里她才说得出上面写了什么，而不是现编
    world.run_query("MATCH (p:Person {name: $n}), (i:Item {name: $i}) MERGE (p)-[:READ]->(i)", n=person, i=item)
    new_actions = learn_actions(world, person, t["actions"], source=f"read:{item}")
    know_places(world, person, t["places"])
    learn_facts(world, person, t["facts"], source=f"read:{item}")
    return {"actions": new_actions, "places": t["places"], "facts": t["facts"]}


def _as_list(raw: Any) -> List[str]:
    if raw is None or raw == "":
        return []
    items = raw if isinstance(raw, list) else [raw]
    return [str(x).strip().lower() for x in items if str(x).strip()]


def count_items(
    world,
    *,
    archetypes: Optional[List[str]] = None,
    kinds: Optional[List[str]] = None,
    location: Optional[str] = None,
) -> int:
    rows = world.run_query(
        """
        MATCH (i:Item)
        OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location)
        WHERE $loc IS NULL OR l.name = $loc
        WITH i, l
        WHERE ($loc IS NULL OR l IS NOT NULL)
          AND (size($arch) = 0 OR toLower(coalesce(i.archetype, '')) IN $arch)
          AND (size($kinds) = 0 OR toLower(coalesce(i.item_kind, '')) IN $kinds)
        RETURN sum(coalesce(i.count, 1)) AS n
        """,
        loc=location,
        arch=archetypes or [],
        kinds=kinds or [],
    ) or []
    return int(rows[0]["n"]) if rows else 0


def _place_spawned(world, name: str, op_spec: Dict[str, Any], ctx) -> None:
    """格子坐标：显式 x/y（可用 @self.x）原样写入；否则靠近 near 实体，或找区域中心附近空位。"""
    import spatial

    if op_spec.get("x") is not None and op_spec.get("y") is not None:
        try:
            x = int(float(resolve_token(op_spec["x"], ctx)))
            y = int(float(resolve_token(op_spec["y"], ctx)))
        except (TypeError, ValueError, KeyError):
            x = y = None  # type: ignore[assignment]
        if x is not None and y is not None:
            world.run_query("MATCH (i:Item {name: $n}) SET i.x = $x, i.y = $y", n=name, x=x, y=y)
            return
    near = None
    if op_spec.get("near"):
        try:
            near = spatial.entity_cell(world, str(resolve_token(op_spec["near"], ctx)))
        except (KeyError, ValueError):
            near = None
    spatial.place_item(world, name, near=near)


def _money_amount(raw: Any, scale: Any, ctx: Dict[str, Any]) -> int:
    import math

    try:
        return max(0, int(math.floor(float(resolve_token(raw, ctx) or 0) * float(1 if scale is None else scale) + 1e-9)))
    except (TypeError, ValueError):
        return 0


_HOLDS = {("Person", "Item", "HAS_ITEM"): 1, ("Item", "Item", "CONTAINS"): 1, ("Item", "Location", "LOCATED_AT"): 0}


def _moved_item(op_spec: Dict[str, Any], a: Any, b: Any, a_label: str, b_label: str, rel: str) -> Tuple[str, str]:
    """这条 link / unlink 是不是在挪物品（手上 / 容器里 / 地上）：是就给 (物品名, 它的占位如 "@tool")，不是给 ("", "")。"""
    side = _HOLDS.get((a_label, b_label, str(rel).upper()))
    if side is None:
        return "", ""
    name, token = (b, op_spec.get("b")) if side == 1 else (a, op_spec.get("a"))
    return (str(name), str(token or "")) if name else ("", "")


def _repoint(ctx: Dict[str, Any], token: str, new: str) -> None:
    """拆出 / 合并一叠以后，这个占位（@tool / @i）改指新的那个节点；后面的 op 用的就是它。写死的名字不用改。"""
    if token.startswith("@") and "." not in token and token[1:]:
        dict.__setitem__(ctx, token[1:], new)


def apply_op(world, op_spec: Dict[str, Any], ctx: Dict[str, str]) -> None:
    op = (op_spec.get("op") or "").strip()
    ctx = _with_world(world, ctx)

    if op == "set_prop":
        entity = resolve_token(op_spec["entity"], ctx)
        label = op_spec.get("label") or "Item"
        prop = op_spec["prop"]
        value = resolve_token(op_spec.get("value"), ctx)
        set_property(world, entity, label, prop, value)
        return

    if op == "strike":
        # 一击：伤害 = 力量 + 武器 - 护甲；打死了东西掉地上（见 agent/combat.py）
        from combat import strike

        strike(world, str(resolve_token(op_spec["attacker"], ctx)), str(resolve_token(op_spec["target"], ctx)))
        return

    if op == "merge_node":
        # 有就沿用、没有就新建一个节点（如联盟）；props 只在新建时写
        label = str(op_spec.get("label") or "Entity")
        world.run_query(
            f"MERGE (n:{label} {{name: $n}}) ON CREATE SET n += $props",
            n=resolve_token(op_spec["name"], ctx),
            props={k: resolve_token(v, ctx) for k, v in dict(op_spec.get("props") or {}).items()},
        )
        return

    if op == "set_rel_prop":
        # 关系上的属性设为 value（关系没有就建一条），如联盟之间的立场 STANCE.value
        import re

        a_label = op_spec.get("a_label") or "Person"
        b_label = op_spec.get("b_label") or "Person"
        rel, prop = str(op_spec["rel"]), str(op_spec["prop"])
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", prop):
            raise ValueError(f"bad property name: {prop}")
        world.run_query(
            f"MATCH (a:{a_label} {{name: $a}}), (b:{b_label} {{name: $b}}) MERGE (a)-[r:{rel}]->(b) SET r.`{prop}` = $v",
            a=resolve_token(op_spec["a"], ctx), b=resolve_token(op_spec["b"], ctx),
            v=resolve_token(op_spec.get("value"), ctx),
        )
        return

    if op == "add_rel_prop":
        # 关系上的数值属性 +delta（可选 min / max），如派系张力；关系没有就先建一条（如第一次有了声望）
        import re

        a = resolve_token(op_spec["a"], ctx)
        b = resolve_token(op_spec["b"], ctx)
        a_label = op_spec.get("a_label") or "Person"
        b_label = op_spec.get("b_label") or "Person"
        rel, prop = str(op_spec["rel"]), str(op_spec["prop"])
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", prop):
            raise ValueError(f"bad property name: {prop}")
        world.run_query(
            f"""
            MATCH (a:{a_label} {{name: $a}}), (b:{b_label} {{name: $b}})
            MERGE (a)-[r:{rel}]->(b)
            WITH r, coalesce(r.`{prop}`, 0) + $d AS v
            SET r.`{prop}` = CASE WHEN $lo IS NOT NULL AND v < $lo THEN $lo
                                  WHEN $hi IS NOT NULL AND v > $hi THEN $hi ELSE v END
            """,
            a=a, b=b, d=resolve_token(op_spec.get("delta", 0), ctx),
            lo=op_spec.get("min"), hi=op_spec.get("max"),
        )
        return

    if op == "interact":
        # a 的关系档案里记一笔关于 b 的来往（kind / role / text / amount / key / log，见 agent/dossier.py）
        from dossier import interact_op

        spec = {k: resolve_token(v, ctx) if isinstance(v, str) else v for k, v in op_spec.items()}
        interact_op(world, spec)
        return

    if op == "pay":
        # 付钱：from 给 to amount（×scale，向下取整）张钞票，手上不够就给有的（见 agent/money.py）
        from money import pay

        pay(world, str(resolve_token(op_spec["from"], ctx)), str(resolve_token(op_spec["to"], ctx)),
            _money_amount(op_spec.get("amount"), op_spec.get("scale"), ctx))
        return

    if op in ("offer", "withdraw_offer"):
        # 卖货委托（agent/sales.py）：挂上 / 撤下「seller 卖 kind 这一类」
        import sales
        from combat import now

        seller = str(resolve_token(op_spec["seller"], ctx))
        kind = str(resolve_token(op_spec["kind"], ctx))
        if op == "offer":
            sales.offer(world, seller, kind, at=now(world))
        else:
            sales.withdraw(world, seller, kind, str(op_spec.get("why") or ""))
        return

    if op == "contract":
        # 合约（agent/contract_types.py）：做这个动作的人跟 with 成交一笔——一方让 goal 成立、另一方付规则定的钱。
        # cash 是做的人净付多少：>= 0 她是委托人（with 来办），< 0 她来办、with 付钱（卖东西给商人）。
        # 能当场交的当场交，要人办的进待办；成不了就算这一步失败。
        import contract_types
        from combat import now

        who = str(resolve_token(op_spec.get("by") or "@actor", ctx))
        other = str(resolve_token(op_spec.get("with") or "", ctx) or "")
        def _fill(v: Any) -> Any:
            if isinstance(v, dict):
                return {k: _fill(x) for k, x in v.items()}
            if isinstance(v, list):
                return [_fill(x) for x in v]
            return resolve_token(v, ctx) if isinstance(v, str) and v.startswith("@") else v

        goal = contract_types.parse_goal(_fill(op_spec.get("goal") or ""))
        try:
            net = float(resolve_token(op_spec.get("cash") or "0", ctx) or 0)
        except (TypeError, ValueError):
            net = 0.0
        price = op_spec.get("price")
        price = int(resolve_token(price, ctx)) if price not in (None, "") else None
        client, contractor = (who, other) if net >= 0 else (other, who)
        deal, said = contract_types.place(world, client, contractor, goal, now=now(world), price=price)
        if deal is None:
            raise ValueError(said)
        if client != who:
            contract_types.just_made(client)  # 她来办（卖东西）：没有"等它办成"那一步
        return

    if op == "call_off":
        # 不等了：by 把还开着的约定 deal 撤掉（agent/deals.py call_off；规则用，如客人等菜等太久）
        import deals

        deals.call_off(world, str(resolve_token(op_spec["deal"], ctx)), str(resolve_token(op_spec["by"], ctx)),
                       str(op_spec.get("why") or ""))
        return

    if op == "transfer":
        # from 身上至多 count 件 kind 类物品交给 to（如付钱：一张钞票一件）；成叠的（钞票）按数量挪（agent/stacks.py）
        frm = resolve_token(op_spec["from"], ctx)
        to = resolve_token(op_spec["to"], ctx)
        n = int(float(resolve_token(op_spec.get("count", 1), ctx) or 0))
        kind = str(resolve_token(op_spec["kind"], ctx))
        import stacks

        if kind.lower() in stacks.stackable_kinds():
            stacks.move_units(world, str(frm), str(to), kind, n)
            return
        if n > 0 and frm and to and frm != to:
            world.run_query(
                """
                MATCH (a:Person {name: $f})-[h:HAS_ITEM]->(i:Item) WHERE i.item_kind = $k
                WITH h, i ORDER BY i.name LIMIT $n
                MATCH (b:Person {name: $t})
                DELETE h
                MERGE (b)-[:HAS_ITEM]->(i)
                """,
                f=frm, t=to, k=kind, n=n,
            )
        return

    if op == "add_prop":
        entity = resolve_token(op_spec["entity"], ctx)
        label = op_spec.get("label") or "Item"
        prop = op_spec["prop"]
        delta = resolve_token(op_spec.get("delta", 0), ctx)
        try:
            delta_n = float(delta) * float(op_spec.get("scale", 1))
        except (TypeError, ValueError):
            delta_n = 0.0
        cur = get_property(world, entity, label, prop)
        try:
            cur_n = float(cur if cur is not None else 0)
        except (TypeError, ValueError):
            cur_n = 0.0
        new_v = cur_n + delta_n
        if op_spec.get("min") is not None:
            new_v = max(float(op_spec["min"]), new_v)
        if op_spec.get("max") is not None:
            new_v = min(float(op_spec["max"]), new_v)
        # 整数属性保持 int（fuel 等）
        if float(new_v).is_integer():
            new_v = int(new_v)
        set_property(world, entity, label, prop, new_v)
        return

    if op == "spawn_item":
        # 在地点生成或交到角色手上；name 已存在则自动加后缀；可用 "archetype" 套原型
        archetype = str(op_spec.get("archetype") or "")
        if archetype:
            from content import apply_archetype

            op_spec = apply_archetype(dict(op_spec))
        base_name = str(resolve_token(op_spec.get("name") or "Item", ctx))
        name = base_name
        n = 1
        while world.get_entity_by_name(name, label="Item"):
            n += 1
            name = f"{base_name}_{n}"
        props: Dict[str, Any] = {}
        if op_spec.get("item_kind") is not None:
            props["item_kind"] = str(op_spec.get("item_kind") or "")
        if op_spec.get("portable") is not None:
            props["portable"] = bool(op_spec.get("portable"))
        else:
            props["portable"] = True
        if op_spec.get("value") is not None:
            props["value"] = int(op_spec.get("value") or 0)
        if op_spec.get("description"):
            props["description"] = str(op_spec.get("description"))
        if archetype:
            props["archetype"] = archetype
        if op_spec.get("footprint") is not None:
            import spatial

            props["footprint_w"], props["footprint_h"] = spatial.footprint_of(op_spec)
        import json

        for k, v in (op_spec.get("props") or {}).items():
            if isinstance(v, (str, int, float, bool)):
                props.setdefault(k, v)
        for key in ("effects_on", "accepts_from", "script"):
            if op_spec.get(key) is not None:
                raw = op_spec[key]
                props[key] = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        script = op_spec.get("script")
        init = script.get("initial_state") if isinstance(script, dict) else None
        for k, v in (init or {}).items():
            if k not in props and k != "name" and isinstance(v, (str, int, float, bool)):
                props[k] = v
        world.add_entity(name, entity_type="Item", **props)
        held_by = op_spec.get("held_by")
        located_at = op_spec.get("located_at")
        inside = op_spec.get("in")
        if inside:  # 放进一个容器（柜台里多一碗）
            world.link_entities(resolve_token(inside, ctx), "Item", name, "Item", "CONTAINS")
        elif held_by:
            holder = resolve_token(held_by, ctx)
            world.link_entities(holder, "Person", name, "Item", "HAS_ITEM")
        elif located_at:
            loc = resolve_token(located_at, ctx)
            world.link_entities(name, "Item", loc, "Location", "LOCATED_AT")
            _place_spawned(world, name, op_spec, ctx)
        if props.get("item_kind") or archetype:
            import stacks

            if stacks.is_stackable({"item_kind": props.get("item_kind"), "archetype": archetype}):
                # 成叠的（钞票）：count 张一叠（默认 1），合进那里已有的那叠
                n = max(1, int(float(resolve_token(op_spec.get("count", 1), ctx) or 1)))
                world.run_query("MATCH (i:Item {name: $n}) SET i.count = $c", n=name, c=n)
                stacks.merge(world, name)
        return

    if op == "spawn_location":
        # 新地点（已存在则只补连通）；adjacent_to 可为单个或列表，默认双向连通
        name = str(resolve_token(op_spec["name"], ctx))
        if not world.get_entity_by_name(name, label="Location"):
            props = {"description": str(op_spec.get("description") or "")}
            if op_spec.get("tags"):
                props["tags"] = str(op_spec["tags"])
            world.add_entity(name, entity_type="Location", **props)
        adj = op_spec.get("adjacent_to") or []
        for other in adj if isinstance(adj, list) else [adj]:
            other = str(resolve_token(other, ctx))
            if not world.has_directed_relationship(name, "Location", other, "Location", "ADJACENT_TO"):
                world.link_entities(name, "Location", other, "Location", "ADJACENT_TO")
            if op_spec.get("bidirectional", True) and not world.has_directed_relationship(
                other, "Location", name, "Location", "ADJACENT_TO"
            ):
                world.link_entities(other, "Location", name, "Location", "ADJACENT_TO")
        return

    if op == "link":
        a = resolve_token(op_spec["a"], ctx)
        b = resolve_token(op_spec["b"], ctx)
        a_label = op_spec.get("a_label") or "Location"
        b_label = op_spec.get("b_label") or "Location"
        rel = op_spec.get("rel") or "ADJACENT_TO"
        moved, token = _moved_item(op_spec, a, b, a_label, b_label, rel)
        # 注意：world.has_relationship 是无向匹配；双向时必须各建一条有向边，
        # 否则 Courtyard→Cellar 建完后会误判反向已存在，导致进地窖出不来。
        if op_spec.get("props"):
            # 带属性：每次新建一条边（记一件事，如 WITNESSED {crime, at}）
            world.run_query(
                f"MATCH (a:{a_label} {{name: $a}}), (b:{b_label} {{name: $b}}) CREATE (a)-[r:{rel}]->(b) SET r = $props",
                a=a, b=b, props={k: resolve_token(v, ctx) for k, v in dict(op_spec["props"]).items()},
            )
            return
        world.link_entities(a, a_label, b, b_label, rel)
        if op_spec.get("bidirectional"):
            world.link_entities(b, b_label, a, a_label, rel)
        if moved:  # 一叠东西挪到这儿：跟这儿的同类合成一叠
            import stacks

            _repoint(ctx, token, stacks.merge(world, moved))
        return

    if op == "unlink":
        a = resolve_token(op_spec["a"], ctx)
        b = resolve_token(op_spec["b"], ctx)
        a_label = op_spec.get("a_label") or "Location"
        b_label = op_spec.get("b_label") or "Location"
        rel = op_spec.get("rel") or "ADJACENT_TO"
        moved, token = _moved_item(op_spec, a, b, a_label, b_label, rel)
        if moved:
            # 从一叠里拿一份：拆出来的那份不挂在原处，后面的 link 用它（@i / @tool 改指拆出来的）
            import stacks

            piece = stacks.split(world, moved, 1)
            if piece != moved:
                _repoint(ctx, token, piece)
                return
        world.run_query(
            f"""
            MATCH (a:{a_label} {{name: $a}})-[r:{rel}]->(b:{b_label} {{name: $b}})
            DELETE r
            """,
            a=a,
            b=b,
        )
        if op_spec.get("bidirectional"):
            world.run_query(
                f"""
                MATCH (a:{b_label} {{name: $a}})-[r:{rel}]->(b:{a_label} {{name: $b}})
                DELETE r
                """,
                a=b,
                b=a,
            )
        return

    if op == "learn":
        learn_from(world, str(resolve_token(op_spec["person"], ctx)), str(resolve_token(op_spec["from"], ctx)))
        return

    if op == "delete_entity":
        entity = resolve_token(op_spec["entity"], ctx)
        label = op_spec.get("label") or "Item"
        if label == "Item":
            import stacks

            if stacks.stack_props(world, entity) is not None:
                # 一叠用掉 count 份（默认一张钞票），用光了才删
                stacks.consume(world, entity, max(1, int(float(resolve_token(op_spec.get("count", 1), ctx) or 1))))
                return
        world.delete_entity(entity, label=label)
        return

    if op == "relocate":
        # 把实体从任何地方（地点 / 持有者）挪到 to
        entity = resolve_token(op_spec["entity"], ctx)
        label = op_spec.get("label") or "Item"
        to = resolve_token(op_spec["to"], ctx)
        stacked = False
        if label == "Item":
            import stacks

            if stacks.stack_props(world, entity) is not None:  # 一叠挪一份
                stacked = True
                piece = stacks.split(world, entity, 1)
                _repoint(ctx, str(op_spec["entity"]), piece)
                entity = piece
        world.run_query(
            f"MATCH (n:{label} {{name: $n}})-[r:LOCATED_AT]->() DELETE r", n=entity
        )
        if label == "Item":
            world.run_query("MATCH (:Person)-[r:HAS_ITEM]->(i:Item {name: $n}) DELETE r", n=entity)
            world.run_query("MATCH (:Item)-[r:CONTAINS]->(i:Item {name: $n}) DELETE r", n=entity)  # 从容器里拿出来
        world.link_entities(entity, label, to, "Location", "LOCATED_AT")
        if stacked:
            _repoint(ctx, str(op_spec["entity"]), stacks.merge(world, entity))
        return

    if op == "set_state":
        # 角色持续状态（内容包 states/ 定义）；state 为空 = 清除
        entity = resolve_token(op_spec["entity"], ctx)
        state = op_spec.get("state") or None
        set_property(world, entity, "Person", "state", state)
        return

    raise ValueError(f"Unknown operation primitive: {op}")


def check_all(world, conditions: List[Dict[str, Any]], ctx: Dict[str, str]) -> Tuple[bool, str]:
    for cond in conditions or []:
        ok, reason = check_condition(world, cond, ctx)
        if not ok:
            return False, reason
    return True, "ok"


def apply_all(world, ops: List[Dict[str, Any]], ctx: Dict[str, str]) -> None:
    """依次执行；带 "when": [条件...] 的操作只在条件全部成立时执行；
    带 "chance"（0–1，可写 "@i.risk"）的操作按概率执行。"""
    import random

    ctx = _with_world(world, ctx)
    applied = []
    for op_spec in ops or []:
        when = op_spec.get("when")
        if when and not check_all(world, when, ctx)[0]:
            continue
        if op_spec.get("chance") is not None:
            try:
                chance = float(resolve_token(op_spec["chance"], ctx))
            except (KeyError, TypeError, ValueError):
                chance = 0.0
            if random.random() >= chance:
                continue
        apply_op(world, op_spec, ctx)
        applied.append(op_spec)
    _sync_map(world, applied, ctx)


def _sync_map(world, applied: List[Dict[str, Any]], ctx: Dict[str, str]) -> None:
    """连通关系以地图为准：新地点落图；连 / 断两个地点就在地图上打通 / 隔断；门的锁变了就重新同步。"""
    new_places = False
    linked, unlinked = [], []
    doors_changed = False
    for op_spec in applied:
        op = op_spec.get("op")
        if op == "spawn_location":
            new_places = True
        elif op in ("link", "unlink") and (op_spec.get("rel") or "ADJACENT_TO") == "ADJACENT_TO" \
                and (op_spec.get("a_label") or "Location") == "Location" \
                and (op_spec.get("b_label") or "Location") == "Location":
            pair = (str(resolve_token(op_spec["a"], ctx)), str(resolve_token(op_spec["b"], ctx)))
            (linked if op == "link" else unlinked).append(pair)
        elif op == "set_prop" and op_spec.get("prop") == "locked":
            doors_changed = True
            if ctx.get("actor"):  # 门在别处（转绞盘、扳机关）也一样：自己弄开 / 锁上的，自己知道
                try:
                    from knowledge import changed_door

                    changed_door(world, str(ctx["actor"]), str(resolve_token(op_spec["entity"], ctx)),
                                 bool(resolve_token(op_spec.get("value"), ctx)))
                except Exception:  # noqa: BLE001
                    logger.warning("door belief after ops failed", exc_info=True)
    if not (new_places or linked or unlinked or doors_changed):
        return
    try:
        import spatial

        spatial.apply_map_changes(
            world, new_places=new_places, linked=linked, unlinked=unlinked, doors_changed=doors_changed
        )
    except Exception:  # noqa: BLE001  地图同步失败不该让动作本身失败
        logger.warning("map sync after ops failed", exc_info=True)


def make_ctx(*, actor: str, tool: str, target: str, target_loc: str = "") -> Dict[str, str]:
    return _ctx(actor=actor, tool=tool, target=target, target_loc=target_loc)
