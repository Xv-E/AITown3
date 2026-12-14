"""
关系档案：每个人对每个打过交道的人一份（A 对 B）。主要给提示词参考，也是情感规则（content/base/rules/emotions.pl）的材料。

  (:Person)-[:REGARD]->(:Person)   规则读的数（A 对 B）
      n__<kind>__<role>   这种来往一共几次（统计，不忘）
      h__<kind>__<role>   近来的分量：每次 +amount，按规则的 halflife(kind) 消退（存的是 t__ 那一刻的值）
      t__<kind>__<role>   最后一次的模拟时间
      attitude            总结时大模型给的态度词（close | friendly | neutral | wary | hostile；没总结过是 ""）
      first_at / last_at  第一次 / 最近一次来往
  (:Dossier {id, owner, about, summary, key_events, recent, updated_at})   提示词读的文字
      summary      一小段：他对我来说是谁、我现在怎么看他
      key_events   JSON [{at, text}]，最多 MAX_KEY 件
      recent       JSON [{at, kind, role, text, key}]：还没总结进去的流水
    不连边（同 :Memory）：免得不限类型的 (a)-[r]-(b) 查询把档案带进别处；也没有 name，不算世界里的东西。

role：to_me（他对我做的）| by_me（我对他做的）| seen（我看见他对别人做的）| ally（他对我的盟友做的）| with（一起的）

记：规则的 interact 效果（graph_ops）或代码直接 record()。玩家不记（玩家的看法由玩家自己定）。
遗忘：流水攒到 SUMMARY_EVERY 条、一段对话结束（flush）、或关键的事（key：偷、打、失约……）时总结一次：
大模型读旧总结 + 关键事件 + 统计 + 流水，重写总结、挑出还算关键的事、给态度词，流水清空。
没挑进去的小事就忘了，只在统计里留个数。没有大模型（规则模式 / 没配置）时用模板拼，不调模型。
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
ATTITUDES = ("close", "friendly", "neutral", "wary", "hostile")
LLM_TIMEOUT = 20.0

_settings = {"use_llm": os.environ.get("AITOWN3_DOSSIER_LLM", "1") != "0"}
_pool: Optional[ThreadPoolExecutor] = None
_pending: set = set()
_lock = threading.Lock()


def configure(*, use_llm: Optional[bool] = None) -> None:
    """游戏循环按规则模式开关大模型总结（force_mock 时不调模型）。"""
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


def seed(world, owner: str, about: str, *, summary: str = "", amount: float = 0.0, text: str = "") -> None:
    """开局写进去的往事（世界文件 / 导演）：一段总结，外加一笔不会淡的 history 来往（amount 可正可负）。"""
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
        "attitude": str(r.get("attitude") or ""),
        "counts": [{"kind": k, "role": ro, "n": n, "text": _phrase(k, ro)} for k, ro, n in counts_of(r)
                   if _phrase(k, ro)],
        "first_at": r.get("first_at"),
        "last_at": r.get("last_at"),
        "updated_at": d.get("updated_at"),
    }


def known(world, owner: str, limit: int = 12) -> List[str]:
    """owner 打过交道的人，最近来往的在前。"""
    rows = world.run_query(
        """
        MATCH (:Person {name: $a})-[r:REGARD]->(o:Person)
        RETURN o.name AS o ORDER BY coalesce(r.last_at, 0) DESC LIMIT $k
        """,
        a=owner, k=int(limit),
    ) or []
    return [str(r["o"]) for r in rows]


def _rule_number(world, goal: str) -> float:
    from rulebook import ask

    try:
        rows = ask(world, "V", goal)
    except Exception:  # noqa: BLE001
        return 0.0
    return float(rows[0]) if rows else 0.0


def regard(world, a: str, b: str) -> float:
    """a 对 b 的好恶（-10..10，情感规则现算）。"""
    from prolog_engine import atom

    return _rule_number(world, f"regard({atom(a)}, {atom(b)}, V)")


def warmth(world, a: str, b: str) -> float:
    """a 对 b 有多亲近（-10..10）：吐露秘密、透露线索、肯不肯跟着走看这个。"""
    from prolog_engine import atom

    return _rule_number(world, f"warmth({atom(a)}, {atom(b)}, V)")


def ties(world, a: str, b: str) -> List[str]:
    """a 和 b 之间从档案现算的关系：family（档案里有一家人这笔往事）、ally（互相的好恶都够高）。"""
    from prolog_engine import atom
    from rulebook import ask

    out = []
    for tag, goal in (("family", f"kin({atom(a)}, {atom(b)})"), ("ally", f"ally({atom(a)}, {atom(b)})")):
        try:
            if ask(world, "x", f"once({goal})"):
                out.append(tag)
        except Exception:  # noqa: BLE001
            pass
    return out


def feeling_word(value: float, *, second_person: bool = True) -> str:
    """好恶说成词（第二人称：you ...）。"""
    v = float(value)
    words = (
        (7, "really like", "really likes"), (3, "like", "likes"), (1, "are warming to", "is warming to"),
    )
    for lo, you, they in words:
        if v >= lo:
            return you if second_person else they
    if v <= -6:
        return "can't stand" if second_person else "can't stand"
    if v <= -3:
        return "dislike" if second_person else "dislikes"
    if v <= -1:
        return "are wary of" if second_person else "is wary of"
    return "feel neutral about" if second_person else "is neutral toward"


def counts_text(counts: List[Dict[str, Any]], limit: int = 6) -> str:
    return ", ".join(f"{c['text']} {c['n']}×" for c in counts[:limit])


def describe(world, owner: str, about: str, *, data: Optional[Dict[str, Any]] = None) -> str:
    """提示词里 owner 对 about 的那一段（没打过交道返回 ""）：
    About Mira: <总结>
    Key moments: ...; ...
    Over time: talked with you 14×, ... Last seen day 3 08:00."""
    d = data if data is not None else read(world, owner, about)
    if not d:
        return ""
    lines = [f"About {about}: {d['summary'] or _template_summary(world, owner, about, d)}"]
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
    """界面上的一张档案卡：好恶、态度词、总结、关键的事、统计、最近一次来往（没打过交道返回 {}）。"""
    d = read(world, owner, about)
    if not d:
        return {}
    v = round(regard(world, owner, about), 1)
    return {
        "who": about,
        "regard": v,
        "warmth": round(warmth(world, owner, about), 1),
        "feeling": feeling_word(v, second_person=False),
        "attitude": d["attitude"],
        "ties": ties(world, owner, about),
        "summary": d["summary"] or _template_summary(world, owner, about, d),
        "key_events": [{"when": when(e.get("at")), "text": str(e.get("text") or "")} for e in d["key_events"]],
        "counts": counts_text(d["counts"], 8),
        "last": when(d["last_at"]) if d.get("last_at") else "",
    }


def describe_all(world, owner: str, limit: int = 5, *, exclude: Tuple[str, ...] = ()) -> str:
    """决策提示词：最近打过交道的几个人，每人一段。"""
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


def strongest(world, limit: int = 8, *, negative: bool = True) -> List[Dict[str, Any]]:
    """全世界最深的怨（negative）或最好的交情：[{who, toward, level, reason}]，给剧情导演 / 导演面板。"""
    from rulebook import ask

    try:
        rows = ask(world, "[A, B, V]", "rel('REGARD', A, B), regard(A, B, V)")
    except Exception:  # noqa: BLE001
        return []
    pairs = [(str(a), str(b), float(v)) for a, b, v in rows if (float(v) < -1 if negative else float(v) > 1)]
    pairs.sort(key=lambda x: x[2] if negative else -x[2])
    out = []
    for a, b, v in pairs[:limit]:
        d = read(world, a, b)
        reason = d.get("summary") or "; ".join(str(e.get("text")) for e in d.get("key_events", [])[-2:])
        out.append({"who": a, "toward": b, "level": round(abs(v), 1), "value": round(v, 1), "reason": reason})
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
        result = _llm_result(world, owner, about, d, lines) or _template_result(world, owner, about, d)
        _apply(world, owner, about, result, upto=len(d["recent"]))
    except Exception as e:  # noqa: BLE001
        logger.warning("dossier summary %s -> %s failed: %s", owner, about, e)
    finally:
        with _lock:
            _pending.discard((owner, about))


def _apply(world, owner: str, about: str, result: Dict[str, Any], *, upto: Optional[int] = None) -> None:
    """写回总结、关键事件、态度词；流水里已经总结进去的那些清掉（总结期间新来的留着）。"""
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
    att = str(result.get("attitude") or "")
    if att in ATTITUDES:
        world.run_query(
            "MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) SET r.attitude = $w", a=owner, b=about, w=att,
        )


def _template_summary(world, owner: str, about: str, d: Dict[str, Any]) -> str:
    v = regard(world, owner, about)
    from prolog_engine import atom

    t = _rule_number(world, f"trust_in({atom(owner)}, {atom(about)}, V)")
    text = f"You {feeling_word(v)} {about}"
    if t >= 2:
        text += " and find them reliable"
    elif t <= -2:
        text += " and don't trust them"
    return text + "."


def _template_result(world, owner: str, about: str, d: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """没有大模型：关键的事（key）进关键事件，其余忘掉；总结按情绪说一句。"""
    d = d if d is not None else read(world, owner, about)
    keys = list(d.get("key_events") or [])
    keys += [{"at": e.get("at"), "text": e.get("text") or _phrase(e.get("kind", ""), e.get("role", ""))}
             for e in d.get("recent") or [] if e.get("key")]
    return {"summary": _template_summary(world, owner, about, d), "key_events": keys[-MAX_KEY:]}


def _persona(world, name: str) -> str:
    rows = world.run_query(
        "MATCH (p:Person {name: $n}) RETURN coalesce(p.personality, '') AS p, coalesce(p.background, '') AS b",
        n=name,
    ) or []
    if not rows:
        return ""
    return "; ".join(x for x in (rows[0].get("p"), rows[0].get("b")) if x)[:300]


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
    prompt = (
        f"You keep {owner}'s private notes about {about}. {owner}: {_persona(world, owner) or '-'}\n"
        f"Current notes: {d['summary'] or '(none yet)'}\n"
        f"Key moments so far (oldest first):\n{old_keys}\n"
        f"Totals: {counts_text(d['counts'], 10) or 'nothing yet'}\n"
        f"New since the last notes:\n{new}\n{talk}\n"
        "Rewrite the notes from " + owner + "'s point of view. Return ONLY JSON:\n"
        '{"summary":"...","key_events":[{"when":"day N HH:MM","what":"..."}],'
        '"attitude":"close|friendly|neutral|wary|hostile"}\n'
        f"- summary: at most {SUMMARY_WORDS} words, second person (\"{about} ..., you ...\"): who {about} is to you "
        "and how you see them now. Concrete, no filler.\n"
        f"- key_events: at most {MAX_KEY} moments that still matter, oldest first, \"when\" copied from the lists above. "
        "Keep old ones that still matter, add new ones only if they are significant; small talk and routine "
        "dealings are forgotten (the totals keep count).\n"
        "- attitude: one word for how you feel about them overall."
    )
    raw = invoke_primary(prompt, max_tokens=400, timeout=LLM_TIMEOUT) or ""
    from rule_extensions import _parse_json

    data = _parse_json(str(raw))
    if not data or not str(data.get("summary") or "").strip():
        return None
    now = _now(world)
    keys = []
    for e in data.get("key_events") or []:
        if not isinstance(e, dict) or not str(e.get("what") or "").strip():
            continue
        keys.append({"at": labels.get(str(e.get("when") or "").strip(), now), "text": str(e["what"]).strip()[:200]})
    att = str(data.get("attitude") or "").strip().lower()
    return {"summary": str(data["summary"]).strip(), "key_events": keys[:MAX_KEY],
            "attitude": att if att in ATTITUDES else ""}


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
FAMILY_WARMTH = 4.0   # 一家人：一笔不淡的 family（同 director/builder.py）


def migrate(world) -> int:
    """旧存档 / 旧世界：
    - 一家人（FAMILY_OF）、认识（KNOWS）换成双方档案里不淡的 family / met；
    - 好感、信任、矛盾、心动、朋友 / 对头 / 盟约边、bonds、组队（follows）直接丢掉；
    - 群体的声望（STANDING）和成员的忠诚（MEMBER_OF.loyalty）丢掉（规则从档案现算）。
    返回删了几条边。"""
    for rel, kind, amount in (("FAMILY_OF", "family", FAMILY_WARMTH), ("KNOWS", "met", 0.0)):
        pairs = world.run_query(
            f"MATCH (a:Person)-[:{rel}]-(b:Person) WHERE a <> b RETURN DISTINCT a.name AS a, b.name AS b"
        ) or []
        for r in pairs:
            record(world, str(r["a"]), str(r["b"]), kind, "with", text=kind, amount=amount, at=0.0,
                   log=False, stamp=False)
    rows = world.run_query(
        "MATCH (:Person)-[r]->(:Person) WHERE type(r) IN $t DELETE r RETURN count(r) AS n",
        t=list(OLD_RELS) + ["FAMILY_OF", "KNOWS"],
    ) or []
    n = int(rows[0]["n"]) if rows else 0
    rows = world.run_query("MATCH (:Person)-[r:STANDING]->(:Faction) DELETE r RETURN count(r) AS n") or []
    n += int(rows[0]["n"]) if rows else 0
    world.run_query("MATCH (:Person)-[m:MEMBER_OF]->(:Faction) WHERE m.loyalty IS NOT NULL REMOVE m.loyalty")
    world.run_query(
        "MATCH (p:Person) WHERE p.bonds IS NOT NULL OR p.trust_toward_player IS NOT NULL OR p.follows IS NOT NULL "
        "REMOVE p.bonds, p.trust_toward_player, p.follows"
    )
    return n
