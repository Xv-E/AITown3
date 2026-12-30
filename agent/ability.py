"""答应之前先核对：这笔约定里，每个人答应的做不做得到（deals.make 之前、回话说出口之前都问这里）。

按约定的先后把东西过一遍手：给出去的不再算自己的，对方先给的可以拿来用。要的那样东西，
  手上（或自己店里）有、用得到的材料做得出、或者规划器按他知道的找得到一条路——就算做得到。
只看他自己知道的（规划器用他的信念），不看世界真相；查的时候出了错就放行，不因为核对坏了谈不成事。"""

from __future__ import annotations

import logging
from typing import Any, Dict, FrozenSet, List, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

DEPTH = 3  # 材料的材料，最多往下想几层
Stock = List[Tuple[str, FrozenSet[str]]]  # [(名字, 它算哪几类)]


def _said(kind: str) -> str:
    return str(kind).removeprefix("kind:").replace("_", " ")


def _stock(world: Any, who: str) -> Stock:
    """他拿得出手的：手上的，加上自己名下、没被别人拿着的。"""
    rows = world.run_query(
        """
        MATCH (p:Person {name: $n})-[r:HAS_ITEM|OWNS]->(i:Item)
        WHERE coalesce(i.portable, true) <> false
          AND NOT EXISTS { MATCH (o:Person)-[:HAS_ITEM]->(i) WHERE o.name <> $n }
        RETURN DISTINCT i.name AS n, properties(i) AS p
        """, n=who) or []
    from stacks import count_of

    out: Stock = []
    for r in rows:
        p = dict(r.get("p") or {})
        kinds = frozenset(str(x).lower() for x in (r.get("n"), p.get("item_kind"), p.get("archetype")) if x)
        out += [(str(r["n"]), kinds)] * max(1, count_of(p))  # 一摞算几件
    return out


class _Check:
    def __init__(self, world: Any, parties: Sequence[str]):
        self.world = world
        self.stock: Dict[str, Stock] = {p: _stock(world, p) for p in parties}
        self.gone: Dict[str, Set[str]] = {p: set() for p in parties}  # 他要给出去的那几件：别的打算里不能再用
        self._know: Dict[str, Any] = {}
        self._planned: Dict[Tuple[str, str, int], Any] = {}

    # ---------- 弄得到吗 ----------

    def obtain(self, who: str, kind: str, stock: Stock, depth: int = 0) -> str:
        """从 stock 里拿出一件 kind（用掉）；弄不到返回缺的是什么。"""
        hit = next((x for x in stock if kind in x[1]), None)
        if hit is not None:
            stock.remove(hit)
            return ""
        lacking = ""
        if depth < DEPTH:
            for inputs in self._recipes(who, kind):
                left = list(stock)
                miss = next((m for m in (self.obtain(who, k, left, depth + 1) for k in inputs) if m), "")
                if not miss:
                    stock[:] = left
                    return ""
                lacking = lacking or miss
        return "" if self._plans(who, kind) else (lacking or kind)

    def _recipes(self, who: str, kind: str) -> List[List[str]]:
        """他会的、做得出 kind 的配方各要什么材料（要用的台子他得知道在哪）。"""
        from content import get_content
        from knowledge import load_knowledge, unknown_actions

        if who not in self._know:
            rows = self.world.run_query("MATCH (p:Person {name: $n}) RETURN properties(p) AS p", n=who) or []
            self._know[who] = (load_knowledge(self.world, who),
                               unknown_actions(dict(rows[0].get("p") or {}) if rows else {}, get_content()))
        know, hidden = self._know[who]
        out = []
        for name, spec in get_content().actions.items():
            rpg = spec.get("rpg") or {}
            made = rpg.get("output") or {}
            if rpg.get("system") != "craft" or name in hidden or kind not in (made.get("archetype"), made.get("item_kind")):
                continue
            station = str(rpg.get("station") or "")
            if station and not know.omniscient and station not in know.kinds.values():
                continue
            out.append([str(k).lower() for k in rpg.get("inputs") or []])
        return out

    def _plans(self, who: str, kind: str) -> bool:
        """规划器按他知道的，找不找得到再弄一件 kind 的路（不许动用他要给出去的那几件）。"""
        have = sum(1 for _, kinds in _stock(self.world, who) if kind in kinds)
        slot = (who, kind, have)
        if slot not in self._planned:
            from goal_feasibility import assess_goal

            self._planned[slot] = assess_goal(self.world, who, {"goal": "Achieve", "conditions": [
                {"op": "has_item", "person": who, "item": f"kind:{kind}", "count": have + 1}]})
        got = self._planned[slot]
        used = {str(x) for step in got.plan or [] for x in step[1]}
        return bool(got.ok) and not used & self.gone[who]

    # ---------- 一条一条过 ----------

    def term(self, t: Dict[str, Any], *, checked: bool, alone: bool) -> str:
        """这条做不做得到；做不到返回缺什么。顺带把东西过到对方手上。"""
        import when

        by, to = t["by"], t["for"]
        if t["kind"] == "right":
            want = str(t.get("item") or t.get("what") or "").lower()
            self.stock[to].append((want, frozenset({want})))
            return ""
        if t["kind"] != "goal" or t.get("state") == "done":
            return ""
        if t.get("task"):
            if not (checked and alone) or when.window(t):
                return ""  # 要用对方给的东西、约了以后的：现在说不准
            from goal_feasibility import assess_goal

            got = assess_goal(self.world, by, dict(t["task"]))
            return "" if got.ok else "a way to do it"
        for c in t.get("conditions") or []:
            if c.get("op") != "has_item" or c.get("person") != to:
                continue  # 别的状态：不在这里判
            kind = str(c.get("item") or "").lower().removeprefix("kind:")
            for _ in range(max(1, int(c.get("count") or 1) - int(c.get("base") or 0))):
                held = next((n for n, kinds in self.stock[by] if kind in kinds), "")
                miss = self.obtain(by, kind, self.stock[by])
                if miss and checked:
                    return miss
                if held:
                    self.gone[by].add(held)
                self.stock[to].append(("", frozenset({kind})))
        return ""


def cannot(world: Any, parties: Sequence[str], terms: List[Dict[str, Any]], *, skip: Sequence[str] = ()) -> Dict[int, str]:
    """做不到的那几条：{在 terms 里的序号: 为什么}。parties：(先开口的, 回话的)。skip：不替他判的人（玩家）。
    先开口的人答应「你先替我弄来 X，我再给你 Y」的那种 X 是人家开的条件，去不去找是他自己的事，不算他答应了做不到。"""
    import deals

    try:
        asker = str(parties[0])
        there = {str(r.get("n")) for r in world.run_query(
            "MATCH (p:Person) WHERE p.name IN $names RETURN p.name AS n", names=[str(p) for p in parties]) or []}
        if not there >= {str(p) for p in parties}:
            return {}  # 世界里没有这个人：没法判
        rows = [(n, x) for n, x in ((n, deals._translate(world, dict(t))) for n, t in enumerate(terms))  # noqa: SLF001
                if x is not None and x.get("by") in parties and x.get("for") in parties]
        rows.sort(key=lambda r: int(r[1].get("step") or 1))
        check = _Check(world, [str(p) for p in parties])
        bad: Dict[int, str] = {}
        for n, x in rows:
            step = int(x.get("step") or 1)
            condition = x["by"] == asker and any(y["kind"] == "goal" and y["by"] != asker and int(y.get("step") or 1) > step
                                                 for _, y in rows)
            alone = not any(y["by"] != x["by"] and y["kind"] in ("goal", "right") for _, y in rows)
            miss = check.term(x, checked=x["by"] not in skip and not condition, alone=alone)
            if miss:
                what = x.get("said") or _said(x.get("what") or deals.describe(x))
                bad[n] = f"{x['by']} can't {what}" if x.get("task") else (
                    f"{x['by']} has no way to get {what}" if _said(miss) == _said(what) else
                    f"{x['by']} can't get {what}: there would be no {_said(miss)} for it")
        return bad
    except Exception:  # noqa: BLE001
        logger.debug("promise check failed", exc_info=True)
        return {}
