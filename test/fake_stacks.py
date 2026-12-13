"""假图里的「成叠的东西」（agent/stacks.py）：只认 stacks.py 发的、带 `// stacks:<名字>` 标记的那几条查询。

    store = StackStore()
    store.give("Mara", "cash", 5)            # Mara 手上一叠 5 张
    rows = store.query(q, k)                  # 不是 stacks 的查询返回 None，假图接着认别的

物品：name -> 属性（item_kind / archetype / count）；在哪：name -> ("person" | "box" | "loc", 名字)。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


class StackStore:
    def __init__(self) -> None:
        self.items: Dict[str, Dict[str, Any]] = {}
        self.where: Dict[str, Tuple[str, str]] = {}

    # ---- 摆东西 ----

    def give(self, who: str, kind: str, n: int, *, name: str = "", per_note: bool = False) -> None:
        """who 手上 n 张 kind：一叠（count = n），或旧存档那样一张一个节点（per_note）。"""
        if per_note:
            for _ in range(n):
                nm = self._fresh(kind.capitalize())
                self.items[nm] = {"item_kind": kind, "archetype": kind}
                self.where[nm] = ("person", who)
            return
        nm = name or self._fresh(kind.capitalize())
        self.items[nm] = {"item_kind": kind, "archetype": kind, "count": n}
        self.where[nm] = ("person", who)

    def held(self, who: str, kind: str = "cash") -> int:
        return sum(self._units(n) for n in self._at(("person", who), kind))

    def stacks_of(self, who: str, kind: str = "cash") -> List[str]:
        return self._at(("person", who), kind)

    # ---- 查询 ----

    def query(self, q: str, k: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        m = re.search(r"//\s*stacks:(\w+)", q)
        if not m:
            return None
        return getattr(self, "_q_" + m.group(1))(q, k)

    def _kind(self, name: str) -> str:
        p = self.items[name]
        return str(p.get("item_kind") or p.get("archetype") or "").lower()

    def _units(self, name: str) -> int:
        c = self.items[name].get("count")
        return 1 if c is None else int(c)

    def _at(self, where: Tuple[str, str], kind: str) -> List[str]:
        return sorted(n for n, w in self.where.items() if w == where and n in self.items and self._kind(n) == kind)

    def _fresh(self, base: str) -> str:
        k = 1
        while True:
            name = base if k == 1 else f"{base}_{k}"
            if name not in self.items:
                return name
            k += 1

    def _drop(self, name: str) -> None:
        self.items.pop(name, None)
        self.where.pop(name, None)

    def _q_props(self, q, k):
        return [{"p": dict(self.items[k["n"]])}] if k["n"] in self.items else []

    def _q_names(self, q, k):
        return [{"name": n} for n in self.items if n == k["b"] or n.startswith(k["p"])]

    def _q_split(self, q, k):
        name, n = k["n"], k["k"]
        if name not in self.items or self._units(name) <= n:
            return []
        self.items[name]["count"] = self._units(name) - n
        self.items[k["new"]] = {**self.items[name], "count": n}
        return [{"name": k["new"]}]

    def _q_holder(self, q, k):
        if k["n"] not in self.items:
            return []
        rel, at = self.where.get(k["n"], ("", ""))
        return [{"person": at if rel == "person" else None, "box": at if rel == "box" else None,
                 "loc": at if rel == "loc" else None}]

    def _q_peer(self, q, k):
        rel = "person" if ":Person {name: $at}" in q else "box" if "(:Item {name: $at})-[:CONTAINS]" in q else "loc"
        return [{"name": n} for n in self._at((rel, k["at"]), k["k"]) if n != k["n"]][:1]

    def _q_combine(self, q, k):
        self.items[k["keep"]]["count"] = self._units(k["keep"]) + self._units(k["gone"])
        self._drop(k["gone"])
        return []

    def _q_mark(self, q, k):
        self.items[k["n"]]["count"] = 1
        return []

    def _q_consume(self, q, k):
        if k["n"] not in self.items:
            return []
        had = self._units(k["n"])
        used = min(had, k["k"])
        self.items[k["n"]]["count"] = had - used
        if had - used <= 0:
            self._drop(k["n"])
        return [{"used": used}]

    def _q_held(self, q, k):
        return [{"n": self.held(k["w"], k["k"])}]

    def _q_move(self, q, k):
        src_all = self._at(("person", k["f"]), k["k"])
        if not src_all:
            return []
        have = sum(self._units(n) for n in src_all)
        moved = min(have, k["n"])
        if moved <= 0:
            return []
        src = src_all[0]
        for x in src_all[1:]:
            self._drop(x)
        dst = (self._at(("person", k["t"]), k["k"]) or [None])[0]
        self.items[src]["count"] = have - moved
        if dst is not None:
            self.items[dst]["count"] = self._units(dst) + moved
            if have == moved:
                self._drop(src)
        elif have > moved:
            self.items[k["new"]] = {**self.items[src], "count": moved}
            self.where[k["new"]] = ("person", k["t"])
        else:
            self.items[src]["count"] = moved
            self.where[src] = ("person", k["t"])
        return [{"n": moved}]

    def _q_add(self, q, k):
        dst = (self._at(("person", k["w"]), k["k"]) or [None])[0]
        if dst is not None:
            self.items[dst]["count"] = self._units(dst) + k["n"]
        else:
            self.items[k["new"]] = {**k["props"], "count": k["n"]}
            self.where[k["new"]] = ("person", k["w"])
        return []

    def _q_all(self, q, k):
        out = []
        for n in self.items:
            if self._kind(n) not in k["kinds"]:
                continue
            rel, at = self.where.get(n, ("", ""))
            out.append({"name": n, "kind": self._kind(n), "count": self.items[n].get("count"),
                        "person": at if rel == "person" else None, "box": at if rel == "box" else None,
                        "loc": at if rel == "loc" else None})
        return out

    def _q_fold(self, q, k):
        self.items[k["keep"]]["count"] = k["total"]
        for g in k["gone"]:
            self._drop(g)
        return []
