"""
说的是什么：台词、答应、目标里提到的一样东西，先对到世界里的对象，再比是不是同一样。

同一样东西有好几种写法：种类名（bronze_sphere）、物品名（BronzeSphere）、口头说法（"a bronze ball"）。
哪里要比较两个说法，都用 same，不各自比字面。
"""

from __future__ import annotations

from typing import Any, Tuple


def plain(word: Any) -> str:
    """只看字面时的写法：SilverKey、silver_key、kind:silver_key 都是 silverkey。"""
    return "".join(ch for ch in str(word or "").lower().removeprefix("kind:") if ch.isalnum())


def thing(world: Any, word: Any) -> Tuple[str, str]:
    """一个说法指的是什么：(种类, 点名的那一件)。只说了种类的，后一项是 ""；对不上世界的，种类就是原话。"""
    w = plain(word)
    if not w or world is None:
        return w, ""
    try:
        rows = world.run_query(
            "MATCH (i:Item) WHERE toLower(replace(i.name, '_', '')) = $refer_word "
            "RETURN i.name AS name, coalesce(i.item_kind, i.archetype, '') AS kind LIMIT 1", refer_word=w) or []
    except Exception:  # noqa: BLE001
        rows = []
    row = rows[0] if rows and isinstance(rows[0], dict) else {}
    if row.get("kind") and row.get("name"):
        kind = str(row["kind"]).lower()
        return plain(kind), "" if plain(kind) == w else str(row["name"])
    try:
        from goal_planner import resolve_item_kind

        return plain(resolve_item_kind(world, str(word).replace("_", " "))) or w, ""
    except Exception:  # noqa: BLE001
        return w, ""


def same(world: Any, a: Any, b: Any) -> bool:
    """两个说法是不是同一样东西。各点了一件不同的名字的不是（同是信，也是两封信）。"""
    if not plain(a) or not plain(b):
        return False
    if plain(a) == plain(b):
        return True
    (kind_a, name_a), (kind_b, name_b) = thing(world, a), thing(world, b)
    return kind_a == kind_b and (not name_a or not name_b or name_a == name_b)
