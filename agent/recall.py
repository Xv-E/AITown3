"""想起哪些：记忆多了以后，提示词里只放跟眼下这件事有关的几条。

    rank(query, [(key, text), ...], limit=3, fallback=2) -> [key, ...]

- 关键词（默认）：把目标、对象、理由、条件和每条记忆的文字（名字、种类、说明）拆成词干，
  按共同的词打分。kind:stew、craft_kale_stew、FishBalls1、"stews" 都能对上 "stew"。
- 语义（AITOWN_RECALL=semantic）：再用嵌入模型（memory/embedder.py 的 STEmbedder）算余弦，
  相似度过了 AITOWN_RECALL_MIN_SIM（默认 0.3）也算对上；模型加载失败就只用关键词。
- 一条都对不上时，按原来的顺序留 fallback 条，免得她把东西全忘了。
- 条数不超过 keep_all 时全留（世界小的时候和以前一样），只按相关度排序。

物品的说明（describe）：物品自己的 description，没有就用原型的；提示词里跟名字一起给，
模型才知道"Cookbook"里大概是什么（汤、炖菜、面包……），但不列出它具体教哪几个动作。
"""

from __future__ import annotations

import math
import os
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

DESC_CHARS = 90

_STOP = frozenset(
    """
    a an the and or of to in on at for with by from into onto is are be been was were it its this that
    these those you your yours she her he his they them their i me my we our some any all no not yet
    can cant can't don't do does did have has had get got go goes make made use used one two few
    there here what which who whom how why when where than then so if as up down out about just
    goal target entity item items kind self op person args reason conditions condition true false
    achieve perform action actions fulfil fulfill request collect accumulate gain information
    know known learn learned read thing things something nothing
    """.split()
)


def _stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def keywords(text: Any) -> Set[str]:
    """词干集合：拆驼峰、下划线、冒号、数字；去掉虚词和目标术语。"""
    s = str(text or "")
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    out: Set[str] = set()
    for w in re.split(r"[^A-Za-z]+", s.lower()):
        if len(w) < 3 or w in _STOP:
            continue
        w = _stem(w)
        if w not in _STOP:
            out.add(w)
    return out


def _flatten(v: Any, out: List[str]) -> None:
    if isinstance(v, dict):
        for x in v.values():
            _flatten(x, out)
    elif isinstance(v, (list, tuple, set)):
        for x in v:
            _flatten(x, out)
    elif v is not None and not isinstance(v, bool):
        s = str(v)
        if s and not s.startswith("@"):
            out.append(s)


def goal_query(goal_data: Optional[Dict[str, Any]] = None,
               conditions: Optional[Iterable[Dict[str, Any]]] = None, *extra: Any) -> str:
    """目标说成一串文字：目标、对象、要点名的东西、理由、条件里的值（kind:stew → stew）。"""
    parts: List[str] = []
    g = goal_data or {}
    for k in ("goal", "target_entity", "args", "reason", "conditions"):
        _flatten(g.get(k), parts)
    for c in conditions or ():
        _flatten({k: v for k, v in (c or {}).items() if k not in ("op", "rel", "a_label", "b_label")}, parts)
    _flatten(list(extra), parts)
    return " ".join(parts)


# ---------- 物品说明 ----------

def _archetype(props: Dict[str, Any], content: Any) -> Dict[str, Any]:
    if content is None:
        try:
            from content import get_content

            content = get_content()
        except Exception:  # noqa: BLE001
            return {}
    try:
        return content.archetype(str(props.get("archetype") or props.get("item_kind") or "")) or {}
    except Exception:  # noqa: BLE001
        return {}


def description(props: Optional[Dict[str, Any]], content: Any = None) -> str:
    props = props or {}
    d = str(props.get("description") or "").strip()
    return d or str(_archetype(props, content).get("description") or "").strip()


def item_text(name: str, props: Optional[Dict[str, Any]], content: Any = None) -> str:
    """拿来打分的文字：名字、种类、说明。"""
    props = props or {}
    kind = props.get("archetype") or props.get("item_kind") or ""
    return " ".join(str(x) for x in (name, kind, description(props, content)) if x)


def describe(name: str, props: Optional[Dict[str, Any]], content: Any = None, where: str = "",
             limit: int = DESC_CHARS) -> str:
    """"Cookbook at Cottage (a stained, dog-eared cookbook: soups, stews, bread, pies, a tonic or two)"；
    没说明就只有名字和在哪。"""
    head = f"{name} {where}".strip()
    d = description(props, content).rstrip(". ")
    if not d:
        return head
    if len(d) > limit:
        d = d[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return f"{head} ({d[0].lower() + d[1:]})"


# ---------- 语义（可选） ----------

_embedder: Optional[Callable[[List[str]], List[List[float]]]] = None
_embedder_failed = False


def set_embedder(fn: Optional[Callable[[List[str]], List[List[float]]]]) -> None:
    """换嵌入函数（测试用假的；None = 回到默认）。"""
    global _embedder, _embedder_failed
    _embedder, _embedder_failed = fn, False


def mode() -> str:
    m = os.getenv("AITOWN_RECALL", "keyword").strip().lower()
    return m if m in ("keyword", "semantic") else "keyword"


def _min_sim() -> float:
    try:
        return float(os.getenv("AITOWN_RECALL_MIN_SIM", "0.3"))
    except ValueError:
        return 0.3


def _get_embedder() -> Optional[Callable[[List[str]], List[List[float]]]]:
    global _embedder, _embedder_failed
    if _embedder is None and not _embedder_failed:
        try:
            from embedder import STEmbedder

            _embedder = STEmbedder()
        except Exception:  # noqa: BLE001
            _embedder_failed = True
    return _embedder


def _cos(a: Sequence[float], b: Sequence[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def _similarities(query: str, texts: List[str]) -> Optional[List[float]]:
    global _embedder_failed
    if mode() != "semantic" or not texts:
        return None
    fn = _get_embedder()
    if fn is None:
        return None
    try:
        vecs = fn([query] + texts)
    except Exception:  # noqa: BLE001
        _embedder_failed = True
        return None
    return [_cos(vecs[0], v) for v in vecs[1:]]


# ---------- 排序 ----------

def score(query: str, texts: List[str]) -> List[float]:
    """每条的分：共同词干数；语义模式下再加上过了阈值的相似度。0 = 对不上。"""
    q = keywords(query)
    out = [float(len(q & keywords(t))) for t in texts]
    sims = _similarities(query, texts) if q or query.strip() else None
    if sims:
        floor = _min_sim()
        out = [s + (sim if sim >= floor else 0.0) for s, sim in zip(out, sims)]
    return out


def rank(query: str, items: Sequence[Tuple[Any, str]], *, limit: int = 3, fallback: int = 2,
         keep_all: int = 0) -> List[Any]:
    """按跟 query 的相关度挑 key：对上的按分数（同分保持原顺序）最多 limit 条；
    一条都对不上就留原顺序前 fallback 条；总数 <= keep_all 时全留，只排序。"""
    items = list(items)
    if not items:
        return []
    scores = score(query, [t for _, t in items]) if query.strip() else [0.0] * len(items)
    order = sorted(range(len(items)), key=lambda i: -scores[i])
    if len(items) <= keep_all:
        return [items[i][0] for i in order]
    hit = [i for i in order if scores[i] > 0]
    if hit:
        return [items[i][0] for i in hit[:limit]]
    return [k for k, _ in items[:fallback]]
