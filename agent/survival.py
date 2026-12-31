"""
生存系统 — 饱食度 / 水分 / 疾病（末日拾荒者式的生存数值）。

数值和疾病都来自 content/<pack>/survival.json；只有世界文件写了 "survival": true 才启用。

Person 属性：
  satiety / hydration   0–max，随时间下降（睡着时乘 sleep_scale），归零后掉血
  disease               当前疾病名（survival.json 的 diseases 键），"" = 健康
  disease_severity      0–100；需求太低时恶化，否则慢慢好转，归零即痊愈
  max_hp                自然回血的上限（第一次 tick 时取 max(100, hp)）

吃喝看病都走内容动作 use_item：物品 props 里的 satiety / hydration 补需求，
risk + disease 按概率染病（内容写 set_prop disease），cure_power 降低 disease_severity。
引擎只在这里推进数值、初始化刚染上的病、处理露宿受凉和死亡。
"""

from __future__ import annotations

import math
import random
import re
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple

if TYPE_CHECKING:
    from neo4j_world import Neo4jWorld

NEEDS = ("satiety", "hydration")


def config() -> Dict[str, Any]:
    from content import get_content

    return get_content().survival or {}


def _hours(dt: float) -> float:
    from routine import DAY_LENGTH_SECONDS

    return max(0.0, float(dt)) * 24.0 / DAY_LENGTH_SECONDS


def survival_enabled(world: "Neo4jWorld") -> bool:
    try:
        rows = world.run_query(
            """
            MATCH (m {name: 'WorldMeta'})
            WHERE coalesce(m.survival, false) = true
            RETURN 1 AS ok LIMIT 1
            """
        )
    except Exception:
        return False
    return bool(rows)


def need_def(need: str) -> Dict[str, Any]:
    return dict((config().get("needs") or {}).get(need) or {})


def disease_def(name: Optional[str]) -> Optional[Dict[str, Any]]:
    if not name:
        return None
    d = (config().get("diseases") or {}).get(str(name))
    return dict(d) if isinstance(d, dict) else None


def need_level(need: str, value: float) -> str:
    """ok | low | critical | empty"""
    d = need_def(need)
    if value <= 0:
        return "empty"
    if value <= float(d.get("critical", 12)):
        return "critical"
    if value <= float(d.get("low", 35)):
        return "low"
    return "ok"


# ---------------------------------------------------------------------------
# Tick
# ---------------------------------------------------------------------------


def tick_survival(
    world: "Neo4jWorld",
    dt: float,
    *,
    hour: float,
    rng: Optional[random.Random] = None,
    people: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """推进所有活人的生存数值；返回 {"events": [...]}（死亡带 announce）。
    people：只推进这几个人（远近分级：离玩家远的人时间停住，agent/lod.py）；None 是所有人。"""
    report: Dict[str, Any] = {"events": []}
    hours = _hours(dt)
    if hours <= 0 or not survival_enabled(world):
        return report
    from routine import is_night

    cfg = config()
    diseases = cfg.get("diseases") or {}
    regen = cfg.get("regen") or {}
    rng = rng or random
    night = is_night(hour)

    rows = world.run_query(
        """
        MATCH (p:Person)
        WHERE coalesce(p.dead, false) = false AND coalesce(p.hp, 0) > 0 AND ($everyone OR p.name IN $people)
        OPTIONAL MATCH (p)-[:LOCATED_AT]->(l:Location)
        OPTIONAL MATCH (f:Item)-[:LOCATED_AT]->(l)
        WHERE coalesce(f.lit, false) = true
        RETURN p.name AS name, coalesce(p.hp, 0) AS hp, p.max_hp AS max_hp,
               p.satiety AS satiety, p.hydration AS hydration,
               coalesce(p.disease, '') AS disease,
               coalesce(p.disease_severity, 0) AS severity,
               coalesce(p.hp_frac, 0.0) AS hp_frac,
               coalesce(p.state, '') AS state,
               coalesce(l.tags, '') AS tags,
               coalesce(l.indoor, false) AS indoor,
               count(f) AS fires
        """, everyone=people is None, people=sorted(people or []),
    ) or []

    updates: List[Dict[str, Any]] = []
    for r in rows:
        name = r["name"]
        hp = int(r.get("hp") or 0)
        max_hp = int(r.get("max_hp") or max(100, hp))
        values: Dict[str, float] = {}
        for need in NEEDS:
            d = need_def(need)
            cur = r.get(need)
            values[need] = float(d.get("start", 80) if cur is None else cur)

        disease = str(r.get("disease") or "")
        severity = float(r.get("severity") or 0)
        ddef = diseases.get(disease) if disease else None
        if disease and not isinstance(ddef, dict):
            disease, severity, ddef = "", 0.0, None
        if ddef and severity <= 0:
            # 内容动作刚写入病名（吃了坏东西 / 喝了脏水）
            severity = float(ddef.get("start", 40))
            report["events"].append({"type": "fell_ill", "person": name, "disease": disease})

        # 露宿受凉：夜里不在住处、身边没有火
        if not disease:
            for dname, dd in diseases.items():
                exp = dd.get("exposure") if isinstance(dd, dict) else None
                if not isinstance(exp, dict):
                    continue
                if exp.get("night_only", True) and not night:
                    continue
                tags = {t.strip().lower() for t in str(r.get("tags") or "").split(",") if t.strip()}
                if r.get("indoor") or tags & {str(t).lower() for t in exp.get("safe_tags") or []}:
                    continue
                if exp.get("safe_if_lit", True) and int(r.get("fires") or 0) > 0:
                    continue
                p = 1.0 - (1.0 - float(exp.get("chance_per_hour", 0))) ** hours
                if rng.random() < p:
                    disease, ddef, severity = dname, dd, float(dd.get("start", 30))
                    report["events"].append({"type": "fell_ill", "person": name, "disease": dname})
                    break

        hp_delta = 0.0
        for need in NEEDS:
            d = need_def(need)
            # 处于持续状态（睡着）时消耗变慢
            s = float(d.get("sleep_scale", 1.0)) if r.get("state") else 1.0
            drain = float(d.get("decay_per_hour", 0)) * s
            if ddef:
                drain += float(ddef.get(f"{need}_per_hour", 0))
            values[need] = max(0.0, min(float(d.get("max", 100)), values[need] - drain * hours))
            if values[need] <= 0:
                hp_delta -= float(d.get("damage_per_hour", 0)) * hours

        cause = ""
        if ddef:
            hp_delta -= float(ddef.get("hp_per_hour", 0)) * hours * (0.5 + severity / 100.0)
            starving = any(need_level(n, values[n]) in ("critical", "empty") for n in NEEDS)
            if starving:
                severity = min(100.0, severity + float(ddef.get("worsen_per_hour", 0)) * hours)
            else:
                severity -= float(ddef.get("recover_per_hour", 0)) * hours
            cause = str(ddef.get("label") or disease)
            if severity <= 0:
                report["events"].append({"type": "recovered", "person": name, "disease": disease})
                disease, severity, ddef = "", 0.0, None
        elif hp < max_hp and all(values[n] >= float(regen.get("min_needs", 50)) for n in NEEDS):
            hp_delta += float(regen.get("hp_per_hour", 0)) * hours
        if not cause:
            empty = [n for n in NEEDS if values[n] <= 0]
            cause = "starvation" if "satiety" in empty else "thirst" if empty else ""

        total = float(r.get("hp_frac") or 0) + hp_delta
        whole = math.trunc(total)
        new_hp = hp + whole
        if whole > 0:
            new_hp = min(max(hp, max_hp), new_hp)
        frac = total - whole
        props: Dict[str, Any] = {
            "satiety": round(values["satiety"], 2),
            "hydration": round(values["hydration"], 2),
            "disease": disease,
            "disease_severity": round(max(0.0, severity), 2),
            "max_hp": max_hp,
            "hp_frac": round(frac, 3),
            "hp": int(new_hp),
        }
        if new_hp <= 0:
            props["hp"] = 0
            props["dead"] = True
            text = f"{name} has died of {cause or 'exhaustion'}."
            report["events"].append({"type": "announce", "item": name, "text": text})
        updates.append({"name": name, "props": props})

    if updates:
        world.run_query(
            "UNWIND $rows AS r MATCH (p:Person {name: r.name}) SET p += r.props",
            rows=updates,
        )
    return report


# ---------------------------------------------------------------------------
# Read helpers (UI / prompts / triggers)
# ---------------------------------------------------------------------------


def person_survival(world: "Neo4jWorld", name: str) -> Optional[Dict[str, Any]]:
    """UI 用：需求值、等级、疾病；未启用生存时 None。"""
    if not survival_enabled(world):
        return None
    rows = world.run_query(
        """
        MATCH (p:Person {name: $n})
        RETURN p.satiety AS satiety, p.hydration AS hydration,
               coalesce(p.disease, '') AS disease,
               coalesce(p.disease_severity, 0) AS severity,
               p.max_hp AS max_hp, coalesce(p.hp, 0) AS hp
        LIMIT 1
        """,
        n=name,
    )
    if not rows:
        return None
    return survival_from_row(rows[0])


def survival_from_row(r: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"enabled": True}
    for need in NEEDS:
        d = need_def(need)
        cur = r.get(need)
        v = float(d.get("start", 80) if cur is None else cur)
        out[need] = round(v, 1)
        out[f"{need}_max"] = float(d.get("max", 100))
        out[f"{need}_level"] = need_level(need, v)
    hp = int(r.get("hp") or 0)
    out["max_hp"] = int(r.get("max_hp") or max(100, hp))
    disease = str(r.get("disease") or "")
    ddef = disease_def(disease)
    out["disease"] = disease if ddef else ""
    out["disease_label"] = str(ddef.get("label") or disease) if ddef else ""
    out["disease_description"] = str(ddef.get("description") or "") if ddef else ""
    out["disease_severity"] = round(float(r.get("severity") or 0), 1) if ddef else 0.0
    out["status"] = status_badges(out)
    return out


def status_badges(s: Dict[str, Any]) -> List[Dict[str, str]]:
    """人类可读的状态标签：[{key, label, level}]，level = warn | danger。"""
    badges: List[Dict[str, str]] = []
    for need in NEEDS:
        d = need_def(need)
        level = s.get(f"{need}_level")
        if level == "low":
            badges.append({"key": need, "label": str(d.get("low_text") or need).title(), "level": "warn"})
        elif level in ("critical", "empty"):
            badges.append({"key": need, "label": str(d.get("critical_text") or need).title(), "level": "danger"})
    if s.get("disease"):
        sev = float(s.get("disease_severity") or 0)
        badges.append({
            "key": "disease",
            "label": str(s.get("disease_label") or s["disease"]),
            "level": "danger" if sev >= 50 else "warn",
        })
    return badges


def describe_needs(world: "Neo4jWorld", name: str) -> str:
    """给 LLM 的一行身体状况。"""
    s = person_survival(world, name)
    if not s:
        return ""
    parts = []
    for need in NEEDS:
        d = need_def(need)
        label = str(d.get("label") or need)
        lvl = s[f"{need}_level"]
        tag = "" if lvl == "ok" else f" ({d.get('critical_text') if lvl in ('critical', 'empty') else d.get('low_text')})"
        parts.append(f"{label.lower()} {s[need]:.0f}/{s[need + '_max']:.0f}{tag}")
    line = "Body: " + ", ".join(parts)
    if s["disease"]:
        line += f"; ill with {s['disease_label']} (severity {s['disease_severity']:.0f}) — medicine helps"
    return line + "."


def need_signals(world: "Neo4jWorld", name: str) -> frozenset:
    """触发器用：当前生效的需求信号，如 {"satiety:low", "disease:dysentery"}。"""
    s = person_survival(world, name)
    if not s:
        return frozenset()
    out = {f"{n}:{s[n + '_level']}" for n in NEEDS if s[f"{n}_level"] != "ok"}
    if s["disease"]:
        out.add(f"disease:{s['disease']}")
    return frozenset(out)


def signal_text(signal: str) -> Tuple[str, float]:
    """信号 → (触发器文本, 优先级)。"""
    key, _, level = signal.partition(":")
    if key == "disease":
        d = disease_def(level) or {}
        return f"You feel ill: {d.get('label') or level}. {d.get('description') or ''}".strip(), 0.85
    d = need_def(key)
    if level in ("critical", "empty"):
        # 1.0：连睡着的人也会被渴醒 / 饿醒
        return f"You are {d.get('critical_text') or key} — find something now or you will lose health.", 1.0
    return f"You are getting {d.get('low_text') or key}.", 0.6


# ---------------------------------------------------------------------------
# Goals
# ---------------------------------------------------------------------------


def _consumable_kinds(world: "Neo4jWorld", prop: str, person: str) -> List[Dict[str, Any]]:
    """能补 prop 的物品类别：现有物品 + 能合成出来的原型。

    gain 是该类别的「典型」补给量：按该类全部原型取平均（不含 prop 的原型算 0），
    没有原型时按现有物品平均。规划器拿 kind:<类别> 时可能挑到其中任何一种，
    所以不能用最大值——否则口渴时会去买只补 10 点水的面条。
    """
    rows = world.run_query(
        f"""
        MATCH (i:Item)
        WHERE coalesce(i.`{prop}`, 0) > 0 AND coalesce(i.item_kind, '') <> ''
        OPTIONAL MATCH (h:Person {{name: $n}})-[:HAS_ITEM]->(i)
        WHERE NOT EXISTS {{ MATCH (o:Person)-[:OWNS]->(i) WHERE o.name <> $n }}  // 替别人放着的不算他有
        OPTIONAL MATCH (me:Person {{name: $n}})-[:LOCATED_AT]->(l:Location)<-[:LOCATED_AT]-(i)
        RETURN i.item_kind AS kind,
               avg(coalesce(i.`{prop}`, 0)) AS gain,
               min(coalesce(i.risk, 0)) AS risk,
               count(h) > 0 AS held,
               count(l) > 0 AS here
        """,
        n=person,
    ) or []
    kinds: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        kinds[str(r["kind"])] = {
            "kind": str(r["kind"]),
            "gain": float(r.get("gain") or 0),
            "risk": float(r.get("risk") or 0),
            "held": bool(r.get("held")),
            "here": bool(r.get("here")),
        }
    try:
        from content import get_content

        by_kind: Dict[str, List[Dict[str, Any]]] = {}
        for proto in get_content().archetypes.values():
            kind = str(proto.get("item_kind") or "")
            if kind:
                props = proto.get("props") if isinstance(proto.get("props"), dict) else {}
                by_kind.setdefault(kind, []).append(props)
        for kind, protos in by_kind.items():
            gains = [float(p.get(prop) or 0) for p in protos]
            if not any(gains):
                continue
            entry = kinds.setdefault(kind, {
                "kind": kind,
                "risk": min(float(p.get("risk") or 0) for p in protos if float(p.get(prop) or 0) > 0),
                "held": False,
                "here": False,
            })
            entry["gain"] = sum(gains) / len(gains)
    except Exception:
        pass
    return list(kinds.values())


_DECIDED: Dict[Tuple[Any, ...], str] = {}  # 同一个人、同样的处境问过就不再问（每拍都会排一次候选）


def _kind_names() -> Dict[str, List[str]]:
    """item_kind → 这一类有哪些东西（原型的名字 / 说明），给 decision-model 看这类到底是什么。"""
    out: Dict[str, List[str]] = {}
    try:
        from content import get_content

        for key, proto in get_content().archetypes.items():
            kind = str(proto.get("item_kind") or "")
            if kind:
                desc = str(proto.get("description") or "").split(".")[0].strip()
                out.setdefault(kind, []).append(desc or str(proto.get("name") or key))
    except Exception:  # noqa: BLE001
        pass
    return out


def _prices(world: "Neo4jWorld") -> Dict[str, Tuple[int, str]]:
    """item_kind → (最便宜几张钞票, 在哪买)：交互表里「Buy …」那种用法。"""
    out: Dict[str, Tuple[int, str]] = {}
    try:
        from content import get_content
        from world_interactions import list_interactions, spawned_archetype, target_location, use_label

        protos = get_content().archetypes
        for inter in list_interactions() or []:
            label, thing = use_label(inter), spawned_archetype(inter)
            kind = str((protos.get(thing) or {}).get("item_kind") or "") if thing else ""
            if not kind or not label.startswith("Buy "):
                continue
            m = re.search(r"\((\d+)\s", label)  # 同 dialogue_service.SALE_PRICE："Buy stew (2 cash)"
            price = int(m.group(1)) if m else 1
            if kind not in out or price < out[kind][0]:
                out[kind] = (price, str(target_location(world, inter.target) or inter.target))
    except Exception:  # noqa: BLE001
        pass
    try:  # 店里柜台上摆着卖的（shop 容器里的东西，buy_from 按 value 付钱）
        rows = world.run_query(
            """
            MATCH (box:Item)-[:CONTAINS]->(i:Item)
            WHERE coalesce(box.shop, false) = true AND coalesce(i.item_kind, '') <> ''
            OPTIONAL MATCH (box)-[:LOCATED_AT]->(l:Location)
            RETURN i.item_kind AS kind, min(coalesce(i.value, 1)) AS price, coalesce(l.name, box.name) AS at
            """
        ) or []
        for r in rows:
            kind, price = str(r.get("kind") or ""), int(r.get("price") or 1)
            if kind and (kind not in out or price < out[kind][0]):
                out[kind] = (price, str(r.get("at") or ""))
    except Exception:  # noqa: BLE001
        pass
    return out


def _world_kinds(world: "Neo4jWorld", kinds: List[str]) -> Dict[str, List[str]]:
    """这几类里世界上真有的：item_kind → 这里那些东西的说明（按原型，去重）。内容包是全局装的，
    别的包里的罐头、河鱼这里不一定有。"""
    names = _kind_names()
    out: Dict[str, List[str]] = {}
    try:
        from content import get_content

        protos = get_content().archetypes
        rows = world.run_query(
            "MATCH (i:Item) WHERE i.item_kind IN $kinds "
            "RETURN DISTINCT i.item_kind AS kind, coalesce(i.archetype, '') AS arch, "
            "coalesce(i.description, '') AS d, i.name AS name",
            kinds=list(kinds),
        ) or []
        for r in rows:
            kind, arch = str(r["kind"]), str(r.get("arch") or "")
            desc = str(r.get("d") or (protos.get(arch) or {}).get("description") or "").split(".")[0].strip()
            out.setdefault(kind, [])
            one = desc or str(r.get("name") or arch)
            if one not in out[kind]:
                out[kind].append(one)
        # 现在没有、但这里能弄到的：采集点（水龙头打水、菜地摘菜……）产的那类
        gather: Dict[str, str] = {}  # 采集点种类 → 产出的原型
        for spec in get_content().actions.values():
            rpg = spec.get("rpg") or {}
            arch = str((rpg.get("yield") or {}).get("archetype") or "")
            if rpg.get("system") == "gather" and rpg.get("node") and arch:
                gather[str(rpg["node"])] = arch
        nodes = world.run_query(
            "MATCH (i:Item) WHERE i.item_kind IN $nodes OR i.archetype IN $nodes "
            "RETURN DISTINCT coalesce(i.archetype, i.item_kind) AS node, i.item_kind AS kind, i.name AS name",
            nodes=list(gather),
        ) or []
        for r in nodes:
            arch = gather.get(str(r.get("node") or "")) or gather.get(str(r.get("kind") or ""))
            proto = protos.get(arch or "") or {}
            kind = str(proto.get("item_kind") or "")
            if kind in kinds:
                desc = str(proto.get("description") or arch).split(".")[0].strip()
                one = f"{desc} (get one at the {r.get('name')})"
                have = out.setdefault(kind, [])
                if desc in have:
                    have.remove(desc)  # 同一样东西：说清在哪弄就够了
                if one not in have:
                    have.append(one)
    except Exception:  # noqa: BLE001
        return {k: names.get(k, []) for k in kinds}
    return out


def _decide_kind(world: "Neo4jWorld", name: str, need: str, s: Dict[str, Any],
                 kinds: List[Dict[str, Any]]) -> Optional[str]:
    """需求低（还没到危急）时让 decision-model 从这几类里挑一类；没配 / 只有一类 / 出错是 None。"""
    if len(kinds) < 2:
        return None
    try:
        import decision_model

        if not decision_model.available():
            return None
        import money
        from dossier import _persona

        prices = _prices(world)
        real = _world_kinds(world, [k["kind"] for k in kinds])
        offered = [k for k in kinds if k["kind"] in real or k["kind"] in prices][:12]
        if len(offered) < 2:
            return None
        options: Dict[str, str] = {}
        for k in offered:
            what = ""
            for one in dict.fromkeys(real.get(k["kind"], [])):  # 整条整条地拼，别截在半个词上
                if len(what) + len(one) > 160:
                    break
                what = f"{what}; {one}" if what else one
            where = "in hand" if k["held"] else "one is right here" if k["here"] else "elsewhere"
            bits = [what or k["kind"], f"restores about {k['gain']:.0f} {need}", where]
            if k["kind"] in prices and not k["held"] and not k["here"]:  # 手上 / 身边有的就不说价钱，免得当成要买
                bits.append(f"sold for {prices[k['kind']][0]} cash at {prices[k['kind']][1]}")
            if k["risk"] > 0:
                bits.append(f"{k['risk']:.0%} chance of making you ill")
            options[k["kind"]] = ", ".join(bits)
        cash = money.have(world, name)
        d = need_def(need)
        state = {
            "person": name,
            "personality": _persona(world, name) or "-",
            "condition": f"{d.get('low_text') or need} ({d.get('label') or need} {s[need]:.0f}/{s[need + '_max']:.0f})",
            "cash": cash,
        }
        key = (name, need, cash, tuple(sorted(options.items())))
        if key in _DECIDED:
            return _DECIDED[key] or None
        pick = decision_model.choose(
            state,
            f"{name} is {d.get('low_text') or 'in need'}. Which of these would {name} go and have now, "
            f"given their personality, their cash, and how far and how risky each one is?",
            options,
        )
        if len(_DECIDED) > 512:
            _DECIDED.clear()
        _DECIDED[key] = pick or ""
        return pick
    except Exception:  # noqa: BLE001
        return None


def _on_its_way(world: "Neo4jWorld", name: str, need: str) -> bool:
    """已经有人答应给她一样主要补 need 的东西了（订的、托的），约定还开着。一碗饭也解点渴，可不当水算。"""
    import contract_types
    from content import get_content

    try:
        coming = {str(c.get("item") or "").removeprefix("kind:").lower() for _, goal in contract_types.awaiting(world, name)
                  for c in goal if c.get("op") == "has_item" and c.get("person") == name}
    except Exception:  # noqa: BLE001
        return False
    protos = get_content().archetypes
    for body in (b for a, b in protos.items() if a in coming or str(b.get("item_kind") or "") in coming):
        gains = {n: float((body.get("props") or {}).get(n) or 0) for n in NEEDS}
        if gains.get(need, 0) > 0 and gains[need] == max(gains.values()):
            return True
    return False


def survival_goal_candidates(world: "Neo4jWorld", name: str) -> List[Dict[str, Any]]:
    """需求低 / 生病时的 "Use item" 候选，按紧急程度排序；未启用或身体无碍时为空。"""
    s = person_survival(world, name)
    if not s:
        return []
    prio = config().get("goal_priority") or {}
    out: List[Dict[str, Any]] = []
    urgent: List[Tuple[float, str]] = []
    for need in NEEDS:
        lvl = s[f"{need}_level"]
        if lvl != "ok":
            urgent.append((s[need], need))
    for value, need in sorted(urgent):
        d = need_def(need)
        critical = s[f"{need}_level"] in ("critical", "empty")
        kinds = _consumable_kinds(world, need, name)
        if _on_its_way(world, name, need):
            kinds = [k for k in kinds if k["held"]]  # 吃的订好了、在等人做：不守着等，先干别的（手上有的照吃）
        # 只补一点点的（浆果解渴、罐头解渴）不算正经来源，否则会把食物白白吃掉
        min_gain = float(d.get("min_gain", 10))
        if critical:
            # 快渴死了：脏水也喝，正经来源里近的优先，实在没有才凑合
            kinds.sort(key=lambda k: (k["gain"] < min_gain, not k["held"], not k["here"], k["risk"], -k["gain"]))
        else:
            kinds = [k for k in kinds if k["gain"] >= min_gain]
            # 补得多的优先（按 10 点分档），同档里手上 / 身边的优先
            kinds.sort(key=lambda k: (k["risk"] > 0.2, -(k["gain"] // 10), not k["held"], not k["here"], -k["gain"]))
            # decision-model 按这个人、身上的钱、东西在哪、多少钱挑一种排到最前；问不到就照上面的规则排
            pick = _decide_kind(world, name, need, s, kinds)
            if pick:
                kinds.sort(key=lambda k: k["kind"] != pick)
        for k in kinds:
            out.append({
                "goal": "Use item",
                "target_entity": f"kind:{k['kind']}",
                "item_kind": k["kind"],
                "craft": True,
                "reason": f"{str(d.get('critical_text') if critical else d.get('low_text')).capitalize()} "
                          f"({d.get('label')} {value:.0f}/{s[need + '_max']:.0f}): have some {k['kind']}",
                "priority": float(prio.get("critical" if critical else "low", 0.82)),
                "confidence": 0.9,
                "source": "survival",
                "survival_need": need,
            })
    if s["disease"]:
        for k in sorted(_consumable_kinds(world, "cure_power", name), key=lambda k: (not k["held"], -k["gain"])):
            out.append({
                "goal": "Use item",
                "target_entity": f"kind:{k['kind']}",
                "item_kind": k["kind"],
                "craft": True,
                "reason": f"Ill with {s['disease_label']}: take some {k['kind']}",
                "priority": 0.85 if s["disease_severity"] >= 50 else 0.75,
                "confidence": 0.85,
                "source": "survival",
                "survival_need": "disease",
            })
    out.sort(key=lambda g: -float(g.get("priority") or 0))
    # 同一类东西既解饿又解渴时只留一条（优先级高的那条）
    seen: set = set()
    unique = []
    for g in out:
        if g["target_entity"] not in seen:
            seen.add(g["target_entity"])
            unique.append(g)
    return unique


# ---------------------------------------------------------------------------
# Dialogue grounding
# ---------------------------------------------------------------------------


def _condition(s: Dict[str, Any], hp: int) -> str:
    """"healthy" / "thirsty, ill with Dysentery" / "badly hurt (HP 30)"."""
    bits = [b["label"].lower() if b["key"] != "disease" else f"ill with {b['label']}" for b in s.get("status") or []]
    max_hp = int(s.get("max_hp") or 100)
    if hp < max_hp * 0.5:
        bits.append(f"badly hurt (HP {hp})")
    return ", ".join(bits) or "healthy"


def dialogue_health_block(world: "Neo4jWorld", name: str, *, limit: int = 8) -> str:
    """对话用的真实身体状况：自己 + 认识的人。没有它，LLM 会为了「担心有人生病」凭空编病人。"""
    if not survival_enabled(world):
        return ""
    rows = world.run_query(
        """
        MATCH (p:Person)
        WHERE coalesce(p.dead, false) = false
        OPTIONAL MATCH (me:Person {name: $n})
        OPTIONAL MATCH (me)-[r]-(p)
        WITH p, me, count(r) AS ties,
             exists { MATCH (me)-[:LOCATED_AT]->(:Location)<-[:LOCATED_AT]-(p) } AS here
        WHERE p.name = $n OR ties > 0 OR here
        RETURN p.name AS name, coalesce(p.hp, 0) AS hp, p.max_hp AS max_hp,
               p.satiety AS satiety, p.hydration AS hydration,
               coalesce(p.disease, '') AS disease, coalesce(p.disease_severity, 0) AS severity
        ORDER BY p.name = $n DESC, here DESC, p.name
        LIMIT $lim
        """,
        n=name,
        lim=limit + 1,
    ) or []
    mine, others = "", []
    for r in rows:
        s = survival_from_row(r)
        cond = _condition(s, int(r.get("hp") or 0))
        if r["name"] == name:
            mine = f"Your body right now: {cond}."
        else:
            others.append(f"- {r['name']}: {cond}")
    lines = [mine] if mine else []
    if others:
        lines.append("How the people you know really are right now:")
        lines.extend(others)
    lines.append(
        "These are everyone's real conditions. Nobody is sick, coughing, injured or dying unless it is listed here; "
        "never invent illnesses, injuries or emergencies. This overrides anything said earlier or in your memories: "
        "if you mentioned someone being ill before and they are not ill here, that was wrong or it has passed - "
        "don't bring it up again."
    )
    return "\n".join(lines)


_ILL_WORDS = re.compile(
    r"\b(cough\w*|sick\w*|ill|illness|fever\w*|infect\w*|dysentery|poison\w*|wound\w*|dying|bleed\w*|"
    r"breath(?:ing)?\s+(?:sounds\s+)?(?:worse|bad)|can'?t\s+breathe)\b",
    re.I,
)
_DEATH_BEFORE = r"\b(?:lost|buried|mourn\w*|death\s+of|grave\s+of)\s+(?:poor\s+|our\s+|my\s+)?"
_DEATH_AFTER = r"\s+(?:died|is\s+dead|passed\s+away|didn'?t\s+make\s+it)\b"


def false_health_claims(world: "Neo4jWorld", text: str) -> List[str]:
    """台词里和真实身体状况冲突的说法：「Kofi 在咳嗽」（Kofi 没病）、「我失去了 Dmitri」（Dmitri 活着）。

    返回纠正说明（空 = 没问题）。只在生存世界里检查，只看活着的人。
    """
    if not text or not survival_enabled(world):
        return []
    rows = world.run_query(
        """
        MATCH (p:Person) WHERE coalesce(p.dead, false) = false AND coalesce(p.hp, 0) > 0
        RETURN p.name AS name, coalesce(p.disease, '') AS disease
        """
    ) or []
    out: List[str] = []
    sentences = re.split(r"(?<=[.!?…])\s+|\n", text)
    for r in rows:
        name = str(r["name"])
        pat = re.escape(name)
        if not re.search(rf"\b{pat}\b", text):
            continue
        if not r.get("disease") and any(
            re.search(rf"\b{pat}\b", s) and _ILL_WORDS.search(s) for s in sentences
        ):
            out.append(f"{name} is not ill or hurt")
        if re.search(_DEATH_BEFORE + pat + r"\b", text, re.I) or re.search(rf"\b{pat}\b" + _DEATH_AFTER, text, re.I):
            out.append(f"{name} is alive")
    return out


def drop_false_health_lines(world: "Neo4jWorld", texts: List[str]) -> List[str]:
    """记忆 / 之前说过的话里删掉与真实状况冲突的（否则编出来的病人会一直被当真）。"""
    try:
        return [t for t in texts if not false_health_claims(world, t)]
    except Exception:
        return list(texts)
