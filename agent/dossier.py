"""
关系档案：每个人对每个打过交道的人一份（A 对 B）。给提示词和界面看；词汇见 content/base/rules/dossier.pl。
人对人的看法不是一个数：总结时大模型给一个称呼（不带人称的名词短语，如 "oldest friend"、"a bitter rival"），
加一小段总结和几件关键的事。规则不按好感做任何判断。

  (:Person)-[:REGARD]->(:Person)   统计（A 对 B）
      n__<kind>__<role>   这种来往一共几次（统计，不忘）
      h__<kind>__<role>   近来的分量：每次 +amount，按规则的 halflife(kind) 消退（存的是 t__ 那一刻的值）；
                          加起来就是这个人还有多挂在心上（on_mind），提示词按它挑人，淡了的就不提了
      t__<kind>__<role>   最后一次的模拟时间
      label               总结时给的称呼（没总结过是 ""，读的时候按来往种类挑一个，见 plain_label/3）
      called              规则拿主意、大模型只管写的时候它给的称呼：只给人看
      first_at / last_at  第一次 / 最近一次来往
  (:Dossier {id, owner, about, summary, key_events, recent, updated_at})   提示词读的文字
      summary      一小段：他对我来说是谁、我现在怎么看他
      key_events   JSON [{at, text}]，最多 MAX_KEY 件
      recent       JSON [{at, kind, role, text, key}]：还没总结进去的流水
    不连边（同 :Memory）：免得不限类型的 (a)-[r]-(b) 查询把档案带进别处；也没有 name，不算世界里的东西。

role：to_me（他对我做的）| by_me（我对他做的）| seen（我看见他对别人做的）| with（一起的）

记：规则的 interact 效果（graph_ops）或代码直接 record()。玩家不记（玩家的看法由玩家自己定）。
遗忘：流水攒到 SUMMARY_EVERY 条、一段对话结束（flush）、或关键的事（key：偷、打、失约……）时总结一次：
大模型读旧总结 + 关键事件 + 统计 + 流水，重写总结、挑出还算关键的事、给称呼，流水清空。
没挑进去的小事就忘了，只在统计里留个数。没有大模型（规则档 / 没配置）时用模板拼，不调模型。
"""

from __future__ import annotations

import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SUMMARY_EVERY = 5      # 流水攒这么多条就总结
MAX_RECENT = 20        # 流水最多留这么多条（总结不上时，旧的直接忘掉）
MAX_KEY = 5            # 关键事件最多几件
SUMMARY_WORDS = 70
LABEL_CHARS = 60       # 称呼最长这么多字符
LLM_TIMEOUT = 20.0

_settings = {"use_llm": os.environ.get("AITOWN3_DOSSIER_LLM", "1") != "0", "names": True}
_pool: Optional[ThreadPoolExecutor] = None
_pending: set = set()
_lock = threading.Lock()


def configure(*, use_llm: Optional[bool] = None, names: bool = True) -> None:
    """游戏循环按决策模式开关大模型总结（规则档不调模型）。
    names=False（规则 + 大模型说话）：大模型给的称呼只写进 called 给人看，规则不拿它判断。"""
    _settings["names"] = bool(names)
    if use_llm is not None:
        _settings["use_llm"] = bool(use_llm) and os.environ.get("AITOWN3_DOSSIER_LLM", "1") != "0"


def _llm_on() -> bool:
    if not _settings["use_llm"]:
        return False
    try:
        from model_instances import is_primary_configured

        return bool(is_primary_configured())
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------

def _key(prefix: str, kind: str, role: str) -> str:
    return f"{prefix}__{kind}__{role}"


def _split(key: str) -> Optional[Tuple[str, str, str]]:
    parts = str(key).split("__")
    return (parts[0], parts[1], parts[2]) if len(parts) == 3 and parts[0] in ("n", "h", "t") else None


def _now(world) -> float:
    try:
        rows = world.run_query("MATCH (m:WorldMeta {name: 'WorldMeta'}) RETURN m.sim_time AS t LIMIT 1") or []
        return float(rows[0]["t"]) if rows and rows[0].get("t") is not None else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _is_player(world, name: str) -> bool:
    rows = world.run_query(
        "MATCH (p:Person {name: $n}) RETURN coalesce(p.is_player, false) OR p.role = 'player' AS pl", n=name
    ) or []
    return bool(rows and rows[0].get("pl"))


def _rule_table(template: str, goal: str) -> List[Any]:
    from rulebook import pure, rule_files

    key = (template, goal, rule_files())
    if key not in _tables:
        try:
            _tables[key] = list(pure(template, goal) or [])
        except Exception:  # noqa: BLE001
            _tables[key] = []
    return _tables[key]


_tables: Dict[Tuple[Any, ...], List[Any]] = {}


def _halflife_seconds(kind: str) -> float:
    from routine import DAY_LENGTH_SECONDS

    days = {str(k): float(d) for k, d in _rule_table("[K, D]", "halflife(K, D)")}.get(kind, 5.0)
    return days * DAY_LENGTH_SECONDS


def _phrase(kind: str, role: str) -> str:
    table = {(str(k), str(r)): str(p) for k, r, p in _rule_table("[K, R, P]", "say(K, R, P)")}
    return table.get((kind, role), f"{kind.replace('_', ' ')} ({role.replace('_', ' ')})")


def when(t: Any) -> str:
    """模拟时间 → 「day 3 14:00」。"""
    from routine import day_index, hour_of_day

    try:
        t = float(t)
    except (TypeError, ValueError):
        return "some time ago"
    h = hour_of_day(t)
    return f"day {day_index(t)} {int(h):02d}:{int((h - int(h)) * 60):02d}"


def _loads(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def _dumps(items: List[Dict[str, Any]]) -> str:
    return json.dumps(items, ensure_ascii=False)


# ---------------------------------------------------------------------
# 记一笔
# ---------------------------------------------------------------------

def record(
    world,
    a: str,
    b: str,
    kind: str,
    role: str = "to_me",
    *,
    text: str = "",
    amount: float = 1.0,
    at: Optional[float] = None,
    key: bool = False,
    log: bool = True,
    stamp: bool = True,
) -> bool:
    """a 的档案里记一笔关于 b 的来往。a 是玩家、a == b、谁不存在时不记，返回 False。
    stamp=False：不算一次来往（开局的往事），first_at / last_at 不动。"""
    if world is None or not a or not b or a == b or not kind:
        return False
    kind, role = str(kind), str(role or "to_me")
    if "__" in kind or "__" in role:
        return False
    try:
        if _is_player(world, a):
            return False
    except Exception:  # noqa: BLE001
        return False
    at = _now(world) if at is None else float(at)
    hl = _halflife_seconds(kind)
    nk, hk, tk = _key("n", kind, role), _key("h", kind, role), _key("t", kind, role)
    rows = world.run_query(
        f"""
        MATCH (x:Person {{name: $a}}), (y:Person {{name: $b}})
        MERGE (x)-[r:REGARD]->(y)
        WITH r, coalesce(r.`{hk}`, 0.0) AS h0, coalesce(r.`{tk}`, $at) AS t0
        SET r.`{nk}` = coalesce(r.`{nk}`, 0) + 1,
            r.`{hk}` = CASE WHEN $hl <= 0 THEN h0 ELSE h0 * (0.5 ^ (CASE WHEN $at > t0 THEN $at - t0 ELSE 0 END / $hl)) END + $amt,
            r.`{tk}` = $at,
            r.first_at = CASE WHEN $stamp THEN coalesce(r.first_at, $at) ELSE r.first_at END,
            r.last_at = CASE WHEN $stamp THEN $at ELSE r.last_at END
        RETURN 1 AS ok
        """,
        a=a, b=b, at=at, hl=float(hl), amt=float(amount), stamp=bool(stamp),
    ) or []
    if not rows:
        return False
    if not log:
        return True
    entry = {"at": at, "kind": kind, "role": role, "text": str(text or "")[:200], "key": bool(key)}
    rows = world.run_query(
        """
        MERGE (d:Dossier {id: $id})
        ON CREATE SET d.owner = $a, d.about = $b, d.summary = '', d.key_events = '[]', d.recent = '[]', d.updated_at = $at
        RETURN d.recent AS recent
        """,
        id=dossier_id(a, b), a=a, b=b, at=at,
    ) or []
    recent = _loads(rows[0]["recent"] if rows else "[]") + [entry]
    recent = recent[-MAX_RECENT:]
    world.run_query("MATCH (d:Dossier {id: $id}) SET d.recent = $r", id=dossier_id(a, b), r=_dumps(recent))
    if key or len(recent) >= SUMMARY_EVERY:
        summarize(world, a, b)
    return True


def settle(world, a: str, b: str, kind: str, role: str, amount: float, *, since: float, at: float) -> None:
    """since 那时记下的一笔里有 amount 已经还清：从近来的分量里减掉（按现在淡到多少减）。次数不动：事情发生过。"""
    hl = _halflife_seconds(kind)
    hk, tk = _key("h", kind, role), _key("t", kind, role)

    def faded(t0: str) -> str:
        return f"(CASE WHEN $hl <= 0 THEN 1.0 ELSE 0.5 ^ (CASE WHEN $at > {t0} THEN $at - {t0} ELSE 0 END / $hl) END)"

    world.run_query(
        f"""
        MATCH (:Person {{name: $a}})-[r:REGARD]->(:Person {{name: $b}}) WHERE r.`{hk}` IS NOT NULL
        WITH r, r.`{hk}` * {faded(f"coalesce(r.`{tk}`, $at)")} - $amt * {faded("$since")} AS left
        SET r.`{hk}` = CASE WHEN left > 0.000001 THEN left ELSE 0.0 END, r.`{tk}` = $at
        """,
        a=a, b=b, at=float(at), since=float(since), hl=float(hl), amt=float(amount),
    )


def interact_op(world, spec: Dict[str, Any]) -> None:
    """规则的 interact 效果（graph_ops 转来，值已经解析好）。"""
    record(
        world, str(spec.get("a") or ""), str(spec.get("b") or ""), str(spec.get("kind") or ""),
        str(spec.get("role") or "to_me"),
        text=str(spec.get("text") or spec.get("reason") or ""),
        amount=float(spec.get("amount", 1) or 0) if spec.get("amount") is not None else 1.0,
        at=float(spec["at"]) if spec.get("at") not in (None, "") else None,
        key=str(spec.get("key")).lower() == "true",
        log=str(spec.get("log", True)).lower() != "false",
    )


def dossier_id(owner: str, about: str) -> str:
    return f"{owner}→{about}"


def seed(world, owner: str, about: str, *, summary: str = "", amount: float = 0.0, text: str = "",
         label: str = "") -> None:
    """开局写进去的往事（世界文件 / 导演）：一段总结、一个称呼，外加一笔不会淡的 history 来往
    （amount：有多挂在心上）。"""
    if not owner or not about or owner == about:
        return
    if amount or text or summary:
        record(world, owner, about, "history", "with", text=text or summary, amount=amount, at=0.0, log=False,
               stamp=False)
    if summary:
        world.run_query(
            """
            MATCH (:Person {name: $a}), (:Person {name: $b})
            MERGE (d:Dossier {id: $id})
            ON CREATE SET d.owner = $a, d.about = $b, d.key_events = '[]', d.recent = '[]', d.updated_at = 0.0
            SET d.summary = $s
            """,
            id=dossier_id(owner, about), a=owner, b=about, s=str(summary)[:600],
        )
    if label:
        set_label(world, owner, about, label)


def set_label(world, owner: str, about: str, label: str, *, shown_only: bool = False) -> None:
    """写下 owner 怎么称呼 about（档案已经有了才写）。shown_only：只给人看的那个（called）。"""
    label = clean_label(label)
    if label:
        world.run_query(
            "MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) "
            + ("SET r.called = $w" if shown_only else "SET r.label = $w REMOVE r.called"), a=owner, b=about, w=label,
        )


def clean_label(label: Any) -> str:
    text = " ".join(str(label or "").split()).strip(" .\"'")
    return text[:LABEL_CHARS]


# ---------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------

def counts_of(props: Dict[str, Any]) -> List[Tuple[str, str, int]]:
    out = []
    for k, v in (props or {}).items():
        sp = _split(k)
        if sp and sp[0] == "n" and isinstance(v, (int, float)) and v > 0:
            out.append((sp[1], sp[2], int(v)))
    out.sort(key=lambda x: (-x[2], x[0], x[1]))
    return out


def read(world, owner: str, about: str) -> Dict[str, Any]:
    """owner 对 about 的整份档案。没打过交道返回 {}。"""
    rows = world.run_query(
        """
        OPTIONAL MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b})
        OPTIONAL MATCH (d:Dossier {id: $id})
        RETURN properties(r) AS r, properties(d) AS d
        """,
        a=owner, b=about, id=dossier_id(owner, about),
    ) or []
    if not rows or (rows[0].get("r") is None and rows[0].get("d") is None):
        return {}
    r, d = rows[0].get("r") or {}, rows[0].get("d") or {}
    return {
        "owner": owner,
        "about": about,
        "summary": str(d.get("summary") or ""),
        "key_events": _loads(d.get("key_events")),
        "recent": _loads(d.get("recent")),
        "label": clean_label(r.get("called")) or clean_label(r.get("label")) or plain_label(counts_of(r)),
        "counts": [{"kind": k, "role": ro, "n": n, "text": _phrase(k, ro)} for k, ro, n in counts_of(r)
                   if _phrase(k, ro)],
        "on_mind": on_mind(r, _now(world)),
        "first_at": r.get("first_at"),
        "last_at": r.get("last_at"),
        "updated_at": d.get("updated_at"),
    }


def plain_label(counts: List[Tuple[str, str, int]]) -> str:
    """没总结过：档案里有哪种来往就按规则 plain_label/3 叫他（先写的优先）。"""
    have = {(k, r) for k, r, n in counts if n > 0}
    for k, r, text in _rule_table("[K, R, L]", "plain_label(K, R, L)"):
        if (str(k), str(r)) in have:
            return str(text)
    return "an acquaintance"


def on_mind(props: Dict[str, Any], now: float) -> float:
    """这个人还有多挂在心上：各种来往近来的分量（按 halflife 淡掉之后，取绝对值）加起来。"""
    total = 0.0
    for key, h in (props or {}).items():
        sp = _split(key)
        if not sp or sp[0] != "h" or not isinstance(h, (int, float)):
            continue
        t0 = props.get(_key("t", sp[1], sp[2]))
        hl = _halflife_seconds(sp[1])
        age = max(0.0, now - float(t0)) if isinstance(t0, (int, float)) else 0.0
        total += abs(float(h)) * (0.5 ** (age / hl) if hl > 0 else 1.0)
    return round(total, 3)


def known(world, owner: str, limit: int = 12) -> List[str]:
    """owner 打过交道的人：最挂在心上的在前（淡忘了的排到后面），一样的按最近来往。"""
    rows = world.run_query(
        """
        MATCH (:Person {name: $a})-[r:REGARD]->(o:Person)
        RETURN o.name AS o, properties(r) AS r
        """,
        a=owner,
    ) or []
    now = _now(world)
    ranked = sorted(rows, key=lambda x: (-on_mind(x["r"] or {}, now), -float((x["r"] or {}).get("last_at") or 0)))
    return [str(x["o"]) for x in ranked[:int(limit)]]


def counts_text(counts: List[Dict[str, Any]], limit: int = 6) -> str:
    return ", ".join(f"{c['text']} {c['n']}×" for c in counts[:limit])


def describe(world, owner: str, about: str, *, data: Optional[Dict[str, Any]] = None) -> str:
    """提示词里 owner 对 about 的那一段（没打过交道返回 ""）：
    Mira (your oldest friend): <总结>
    Key moments: ...; ...
    Over time: talked with you 14×, ... Last dealings day 3 08:00."""
    d = data if data is not None else read(world, owner, about)
    if not d:
        return ""
    lines = [f"{about} ({d['label']}): {d['summary'] or _template_summary(about, d)}"]
    if d["key_events"]:
        lines.append("Key moments: " + "; ".join(f"{e.get('text')} ({when(e.get('at'))})" for e in d["key_events"]))
    fresh = [e for e in d["recent"] if e.get("text")][-3:]
    if fresh:
        lines.append("Lately: " + "; ".join(f"{e['text']} ({when(e.get('at'))})" for e in fresh))
    tail = counts_text(d["counts"])
    if tail or d.get("last_at") is not None:
        seen = f" Last dealings {when(d['last_at'])}." if d.get("last_at") else ""
        lines.append(f"Over time: {tail or 'nothing much'}.{seen}")
    return "\n".join(lines)


def card(world, owner: str, about: str) -> Dict[str, Any]:
    """界面上的一张档案卡：称呼、总结、关键的事、统计、最近一次来往（没打过交道返回 {}）。"""
    d = read(world, owner, about)
    if not d:
        return {}
    return {
        "who": about,
        "label": d["label"],
        "summary": d["summary"] or _template_summary(about, d),
        "key_events": [{"when": when(e.get("at")), "text": str(e.get("text") or "")} for e in d["key_events"]],
        "counts": counts_text(d["counts"], 8),
        "last": when(d["last_at"]) if d.get("last_at") else "",
    }


def describe_all(world, owner: str, limit: int = 5, *, exclude: Tuple[str, ...] = ()) -> str:
    """决策提示词：还挂在心上的几个人，每人一段。"""
    blocks = []
    for other in known(world, owner, limit + len(exclude)):
        if other in exclude:
            continue
        text = describe(world, owner, other)
        if text:
            blocks.append(text)
        if len(blocks) >= limit:
            break
    return "\n\n".join(blocks)


def notable(world, limit: int = 8) -> List[Dict[str, Any]]:
    """全世界最挂在心上的几份档案（NPC 的）：[{who, toward, label, reason}]，给剧情导演 / 导演面板。
    不分好坏（没有好感分）：称呼和总结自己说明是什么样的关系。只是见过面的不算。"""
    rows = world.run_query(
        "MATCH (a:Person)-[r:REGARD]->(b:Person) WHERE coalesce(a.is_player, false) = false "
        "RETURN a.name AS a, b.name AS b, properties(r) AS r"
    ) or []
    now = _now(world)
    ranked = sorted(rows, key=lambda x: -on_mind(x["r"] or {}, now))
    out = []
    for x in ranked:
        if len(out) >= limit:
            break
        a, b = str(x["a"]), str(x["b"])
        d = read(world, a, b)
        reason = d.get("summary") or "; ".join(str(e.get("text")) for e in d.get("key_events", [])[-2:])
        if not reason:
            continue
        out.append({"who": a, "toward": b, "label": d.get("label", ""), "reason": reason})
    return out


# ---------------------------------------------------------------------
# 总结（遗忘在这里发生）
# ---------------------------------------------------------------------

def flush(world, owner: str, about: str, *, lines: Optional[List[Dict[str, str]]] = None) -> None:
    """一段对话结束：流水里有东西就总结（双方各一份）。"""
    for a, b in ((owner, about), (about, owner)):
        d = read(world, a, b)
        if d and (d["recent"] or lines):
            summarize(world, a, b, lines=lines)


def summarize(world, owner: str, about: str, *, lines: Optional[List[Dict[str, str]]] = None,
              sync: bool = False) -> None:
    """重写 owner 对 about 的总结。有大模型就在后台写（同一对同时只写一份），没有就当场用模板。"""
    if world is None:
        return
    if not _llm_on():
        _apply(world, owner, about, _template_result(world, owner, about))
        return
    pair = (owner, about)
    with _lock:
        if pair in _pending and not sync:
            return
        _pending.add(pair)
    if sync:
        _run(world, owner, about, lines)
        return
    global _pool
    with _lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="dossier")
    _pool.submit(_run, world, owner, about, lines)


def _run(world, owner: str, about: str, lines: Optional[List[Dict[str, str]]]) -> None:
    try:
        d = read(world, owner, about)
        if not d:
            return
        shown_only = not _settings["names"]
        result = _llm_result(world, owner, about, d, lines) or _template_result(world, owner, about, d)
        result["shown_only"] = shown_only
        _apply(world, owner, about, result, upto=len(d["recent"]))
    except Exception as e:  # noqa: BLE001
        logger.warning("dossier summary %s -> %s failed: %s", owner, about, e)
    finally:
        with _lock:
            _pending.discard((owner, about))


def _apply(world, owner: str, about: str, result: Dict[str, Any], *, upto: Optional[int] = None) -> None:
    """写回总结、关键事件、称呼；流水里已经总结进去的那些清掉（总结期间新来的留着）。"""
    rows = world.run_query("MATCH (d:Dossier {id: $id}) RETURN d.recent AS r", id=dossier_id(owner, about)) or []
    recent = _loads(rows[0]["r"]) if rows else []
    left = recent[upto:] if upto is not None else []
    keys = sorted(result.get("key_events") or [], key=lambda e: float(e.get("at") or 0))[-MAX_KEY:]
    world.run_query(
        """
        MATCH (:Person {name: $a}), (:Person {name: $b})
        MERGE (d:Dossier {id: $id})
        ON CREATE SET d.owner = $a, d.about = $b
        SET d.summary = $s, d.key_events = $k, d.recent = $r, d.updated_at = $now
        """,
        id=dossier_id(owner, about), a=owner, b=about, s=str(result.get("summary") or "")[:800],
        k=_dumps(keys), r=_dumps(left), now=_now(world),
    )
    if result.get("label"):
        set_label(world, owner, about, str(result["label"]), shown_only=bool(result.get("shown_only")))


def _template_summary(about: str, d: Dict[str, Any]) -> str:
    return f"To you, {about} is {d.get('label') or 'an acquaintance'}."


def _template_result(world, owner: str, about: str, d: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """没有大模型：关键的事（key）进关键事件，其余忘掉；称呼不写（读的时候按来往种类现挑），总结说一句。"""
    d = d if d is not None else read(world, owner, about)
    keys = list(d.get("key_events") or [])
    keys += [{"at": e.get("at"), "text": e.get("text") or _phrase(e.get("kind", ""), e.get("role", ""))}
             for e in d.get("recent") or [] if e.get("key")]
    return {"summary": _template_summary(about, d), "key_events": keys[-MAX_KEY:]}


def _persona(world, name: str) -> str:
    rows = world.run_query(
        "MATCH (p:Person {name: $n}) RETURN coalesce(p.personality, '') AS p, coalesce(p.background, '') AS b",
        n=name,
    ) or []
    if not rows:
        return ""
    return "; ".join(x for x in (rows[0].get("p"), rows[0].get("b")) if x)[:300]


def _strangers(world, text: str, given: str) -> List[str]:
    """总结里点到、给它看的材料里却没有的人。"""
    import game_lang
    from talk_tags import mentions

    gloss = game_lang.glossary()
    rows = world.run_query("MATCH (p:Person) RETURN p.name AS n") or []
    return [n for n in (str(r.get("n") or "") for r in rows)
            if n and mentions(n, text, gloss) and not mentions(n, given, gloss)]


def _llm_result(world, owner: str, about: str, d: Dict[str, Any],
                lines: Optional[List[Dict[str, str]]]) -> Optional[Dict[str, Any]]:
    from llm_router import invoke_primary

    labels: Dict[str, float] = {}

    def label(t: Any) -> str:
        s = when(t)
        try:
            labels.setdefault(s, float(t))
        except (TypeError, ValueError):
            pass
        return s

    old_keys = "\n".join(f"- [{label(e.get('at'))}] {e.get('text')}" for e in d["key_events"]) or "- (none)"
    new = "\n".join(
        f"- [{label(e.get('at'))}] {e.get('text') or _phrase(e.get('kind', ''), e.get('role', ''))}"
        for e in d["recent"]
    ) or "- (nothing new)"
    talk = ""
    if lines:
        said = "\n".join(f"{ln.get('speaker')}: {ln.get('text')}" for ln in lines[-12:] if ln.get("text"))
        if said:
            talk = f"\nConversation that just ended:\n{said}\n"
    current = (f"What {about} is to {owner} so far: {d['label']}" if d["summary"]
               else f"No label for {about} yet.")
    prompt = (
        f"You keep {owner}'s private notes about {about}. {owner}: {_persona(world, owner) or '-'}\n"
        f"Current notes: {d['summary'] or '(none yet)'}\n"
        f"{current}\n"
        f"Key moments so far (oldest first):\n{old_keys}\n"
        f"Totals: {counts_text(d['counts'], 10) or 'nothing yet'}\n"
        f"New since the last notes:\n{new}\n{talk}\n"
        "Rewrite the notes from " + owner + "'s point of view, taking the new events into account. "
        "Return ONLY JSON:\n"
        '{"label":"...","summary":"...","key_events":[{"when":"day N HH:MM","what":"..."}]}\n'
        f"- label: who {about} is, seen by {owner} (never what {owner} is to {about}: if {owner} serves {about}, "
        f"{about} is \"the master\", not \"a servant\"), as a short noun phrase (2-6 words) with telling modifiers "
        "and NO pronouns (no you / your / my / her / his), e.g. \"best friend\", \"a trusted old customer\", "
        "\"a stranger\", \"a bitter enemy\", \"the neighbour who owes money\", \"an old friend turned violent\". "
        "Change it when the new events change the relationship (betrayal, violence, a big kindness, a long "
        "run of dealings); otherwise keep it.\n"
        f"- summary: at most {SUMMARY_WORDS} words, spoken TO {owner}: call {owner} \"you\" and call {about} by "
        f"name or they/them, never \"I\". Who {about} is to you and how you see them now, including what just happened. "
        "Use only what the notes, events and conversation above say: invent no other events or details. "
        f"What {owner} said they did or didn't do is only talk, not an event: leave it out of the notes unless the events say so too. "
        "Concrete, no filler.\n"
        f"- key_events: at most {MAX_KEY} moments that still matter, oldest first, \"when\" copied from the "
        "lists above. Always keep harm, theft, violence, broken or kept promises, big gifts and turning points; "
        "ordinary trades, chats and meetings are NEVER key events, however many (the totals keep count). "
        "Leave clock times out of the summary."
    )
    raw = invoke_primary(prompt, max_tokens=400, timeout=LLM_TIMEOUT) or ""
    from rule_extensions import _parse_json

    data = _parse_json(str(raw))
    if data and _strangers(world, str(data.get("summary") or ""), prompt):
        logger.info("dossier %s -> %s named someone else; notes kept", owner, about)
        data["summary"] = d["summary"]  # 写成了别人（把主人写成托拜亚斯）：留着原来的
    if not data or not str(data.get("summary") or "").strip():
        return None
    now = _now(world)
    keys = []
    for e in data.get("key_events") or []:
        if not isinstance(e, dict) or not str(e.get("what") or "").strip():
            continue
        keys.append({"at": labels.get(str(e.get("when") or "").strip(), now), "text": str(e["what"]).strip()[:200]})
    if not keys:  # 模型漏给关键事件：旧的留着，流水里标了关键的补上，别把偷窃、打人丢了
        keys = list(d["key_events"]) + [
            {"at": e.get("at", now), "text": e.get("text") or _phrase(e.get("kind", ""), e.get("role", ""))}
            for e in d["recent"] if e.get("key")
        ]
        keys = keys[-MAX_KEY:]
    return {"summary": str(data["summary"]).strip(), "key_events": keys[:MAX_KEY],
            "label": clean_label(data.get("label"))}


def wait_idle(timeout: float = 30.0) -> None:
    """测试 / 存档前：等后台的总结写完。"""
    import time

    end = time.time() + timeout
    while time.time() < end:
        with _lock:
            if not _pending:
                return
        time.sleep(0.05)


OLD_RELS = ("FEELS", "TENSION", "FOND", "FRIENDS_WITH", "LIKES", "DISLIKES", "RIVALS_WITH", "ALLY")
FAMILY_WEIGHT = 4.0   # 世界文件 / 旧存档里的一家人：一笔这么挂心的往事（history），称呼 "family"
OLD_ATTITUDES = {"close": "someone close", "friendly": "a friendly face",
                 "wary": "someone to be wary of", "hostile": "someone hard to stand"}


def migrate(world) -> int:
    """旧存档 / 旧世界：
    - 一家人（FAMILY_OF）换成双方档案里一笔不淡的往事（history，称呼 family），认识（KNOWS）换成 met；
      档案里旧的 family 来往也并进往事；旧的态度词（attitude）换成称呼（label）；
    - 好感、信任、矛盾、心动、朋友 / 对头 / 盟约边、bonds、组队（follows）直接丢掉；
    - 群体的声望（STANDING、join_standing）和成员的忠诚（MEMBER_OF.loyalty）丢掉，新人（recruit）转正。
    返回删了几条边。"""
    for rel, kind, amount in (("FAMILY_OF", "history", FAMILY_WEIGHT), ("KNOWS", "met", 0.0)):
        pairs = world.run_query(
            f"MATCH (a:Person)-[:{rel}]-(b:Person) WHERE a <> b RETURN DISTINCT a.name AS a, b.name AS b"
        ) or []
        for r in pairs:
            record(world, str(r["a"]), str(r["b"]), kind, "with", text="family" if rel == "FAMILY_OF" else kind,
                   amount=amount, at=0.0, log=False, stamp=False)
            if rel == "FAMILY_OF":
                world.run_query(
                    "MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) WHERE coalesce(r.label, '') = '' "
                    "SET r.label = 'family'", a=str(r["a"]), b=str(r["b"]),
                )
    for word, label in OLD_ATTITUDES.items():
        world.run_query(
            "MATCH (:Person)-[r:REGARD]->(:Person) WHERE r.attitude = $w AND coalesce(r.label, '') = '' "
            "SET r.label = $l", w=word, l=label,
        )
    world.run_query("MATCH (:Person)-[r:REGARD]->(:Person) WHERE r.attitude IS NOT NULL REMOVE r.attitude")
    world.run_query(
        """
        MATCH (:Person)-[r:REGARD]->(:Person) WHERE r.h__family__with IS NOT NULL
        SET r.h__history__with = coalesce(r.h__history__with, 0.0) + r.h__family__with,
            r.t__history__with = coalesce(r.t__history__with, 0.0)
        REMOVE r.h__family__with, r.n__family__with, r.t__family__with
        """
    )
    rows = world.run_query(
        "MATCH (:Person)-[r]->(:Person) WHERE type(r) IN $t DELETE r RETURN count(r) AS n",
        t=list(OLD_RELS) + ["FAMILY_OF", "KNOWS"],
    ) or []
    n = int(rows[0]["n"]) if rows else 0
    rows = world.run_query("MATCH (:Person)-[r:STANDING]->(:Faction) DELETE r RETURN count(r) AS n") or []
    n += int(rows[0]["n"]) if rows else 0
    world.run_query("MATCH (:Person)-[m:MEMBER_OF]->(:Faction) WHERE m.loyalty IS NOT NULL REMOVE m.loyalty")
    world.run_query("MATCH (:Person)-[m:MEMBER_OF]->(:Faction) WHERE m.role = 'recruit' SET m.role = 'member'")
    world.run_query("MATCH (f:Faction) WHERE f.join_standing IS NOT NULL REMOVE f.join_standing")
    world.run_query(
        "MATCH (p:Person) WHERE p.bonds IS NOT NULL OR p.trust_toward_player IS NOT NULL OR p.follows IS NOT NULL "
        "REMOVE p.bonds, p.trust_toward_player, p.follows"
    )
    return n
