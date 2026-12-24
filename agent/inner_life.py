"""
内心与人情 — 让对话有感情、让求助有来由。

人物在图上可带（均可选，世界 JSON / 导演生成）：
  desire  深层渴望（不同于当天的 goal）
  fear    害怕失去 / 面对的东西

对话里 NPC 若真心求人帮忙，可返回 favor {item, why, reward}，
这里把它落成一个 Quest(kind=favor)：描述写「为什么」，而不只是「缺什么」。
求助对象把东西交到求助者手里时，任务完成。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# 熟到会主动去找玩家说事：关系档案里有开局的往事，或真打过这么多次交道（见面不算）
FAMILIAR_DEALINGS = 3
MAX_OPEN_FAVORS_PER_GIVER = 1
_FAVOR_TEXT_MAX = 240


@dataclass
class InnerLife:
    name: str
    desire: str = ""
    fear: str = ""

    @property
    def empty(self) -> bool:
        return not (self.desire or self.fear)


def load_inner_life(world, name: str) -> InnerLife:
    inner = InnerLife(name=name)
    if world is None or not name:
        return inner
    try:
        rows = world.run_query(
            """
            MATCH (p:Person {name: $n})
            RETURN coalesce(p.desire, '') AS desire,
                   coalesce(p.fear, '') AS fear
            LIMIT 1
            """,
            n=name,
        ) or []
    except Exception:
        rows = []
    if rows:
        r = rows[0]
        inner.desire = str(r.get("desire") or "")
        inner.fear = str(r.get("fear") or "")
    return inner


def is_player_name(world, name: str) -> bool:
    if world is None or not name:
        return False
    try:
        rows = world.run_query(
            "MATCH (p:Person {name: $n}) RETURN coalesce(p.is_player, false) AS pl, coalesce(p.role, '') AS role",
            n=name,
        ) or []
    except Exception:
        return False
    return bool(rows) and (bool(rows[0].get("pl")) or rows[0].get("role") == "player")


def knows_player(world, npc: str, player: str) -> bool:
    """这个人熟到会主动去找玩家吗？对陌生人，心事只会自言自语，或等玩家来搭话时才说。
    看关系档案：开局就有往事（history），或真打过 FAMILIAR_DEALINGS 次以上交道。不看好坏。"""
    if world is None or not npc or not player:
        return False
    try:
        import dossier

        d = dossier.read(world, npc, player)
    except Exception:  # noqa: BLE001
        return False
    if not d:
        return False
    rows = world.run_query(
        "MATCH (:Person {name: $a})-[r:REGARD]->(:Person {name: $b}) RETURN properties(r) AS r", a=npc, b=player,
    ) or []
    counts = dossier.counts_of(rows[0]["r"] or {}) if rows else []
    if any(k == "history" for k, _, _ in counts) or d.get("summary"):
        return True
    return sum(n for k, _, n in counts if k not in ("met", "history")) >= FAMILIAR_DEALINGS


def relationship_block(world, me: str, other: str) -> str:
    """「我」和对方的交情：关系档案里的总结、关键的事、统计（dossier.describe）。"""
    try:
        import dossier

        text = dossier.describe(world, me, other)
    except Exception:  # noqa: BLE001
        text = ""
    return text or f"You and {other} have no history yet; first impressions matter."


def others_in_heart(world, me: str, exclude: str = "", limit: int = 2) -> str:
    """心里还挂着的其他人（可在对话里自然提起）：最近打过交道、有总结的人。"""
    try:
        import dossier

        out = []
        for other in dossier.known(world, me, limit + 3):
            if other == exclude:
                continue
            d = dossier.read(world, me, other)
            if d.get("summary"):
                out.append(f"{other} — {d['summary']}")
            if len(out) >= limit:
                break
        return "; ".join(out)
    except Exception:  # noqa: BLE001
        return ""


def inner_life_block(
    inner: InnerLife,
    *,
    listener: str,
    world=None,
) -> str:
    """对话 prompt 用：渴望 / 恐惧 / 和对方的交情。"""
    lines: List[str] = []
    if inner.desire:
        lines.append(f"What you long for: {inner.desire}")
    if inner.fear:
        lines.append(f"What you fear: {inner.fear}")
    lines.append(relationship_block(world, inner.name, listener) if world is not None
                 else f"You and {listener} have no history yet; first impressions matter.")
    others = others_in_heart(world, inner.name, exclude=listener) if world is not None else ""
    if others:
        lines.append(f"Others on your mind: {others}")
    return "\n".join(lines)


DIALOGUE_CRAFT = """How to speak:
- You are a person with a past, not a vending machine. Let feelings (worry, pride, guilt, affection, resentment, hope) show through subtext and small details; do not just name the emotion.
- Draw on your history with the listener and with others in town when it fits; small personal stories make the world real.
- If you ask for help, the request must grow out of your story: say WHY it matters to you and who else it affects (a promise, a debt, a loved one, a fear). Never a bare "I need X, bring me X".
- React to what was actually said. Do not repeat your job description."""


def favor_prompt_block(item_options: List[str]) -> str:
    opts = ", ".join(item_options[:16]) if item_options else "(none)"
    return (
        "Favor: whenever any of your lines asks the listener to bring, give or find something, you MUST add\n"
        '"favor":{"item":"<one of: ' + opts + '>","why":"the personal reason, one sentence",'
        '"reward":"what you offer or promise"}. Otherwise omit "favor".\n'
        "Only these things exist to be brought: never ask the listener to bring, fetch or find any other "
        "object (no lanterns, tools or keys that aren't in that list)."
    )


def _clip(text: Any, n: int = _FAVOR_TEXT_MAX) -> str:
    t = str(text or "").strip()
    return t[:n]


def parse_favor(raw: Any) -> Optional[Dict[str, str]]:
    if not isinstance(raw, dict):
        return None
    item = _clip(raw.get("item"), 48)
    why = _clip(raw.get("why") or raw.get("reason"))
    if not item or not why or item.startswith("<"):
        return None
    return {"item": item, "why": why, "reward": _clip(raw.get("reward"))}


def _matches_item_sql(alias: str = "i") -> str:
    return (
        f"({alias}.name = $item OR toLower(coalesce({alias}.archetype, '')) = toLower($item) "
        f"OR toLower(coalesce({alias}.item_kind, '')) = toLower($item))"
    )


def _item_exists(world, item: str) -> bool:
    try:
        rows = world.run_query(
            f"MATCH (i:Item) WHERE {_matches_item_sql()} RETURN i.name AS n LIMIT 1",
            item=item,
        ) or []
        return bool(rows)
    except Exception:
        return False


def _holds_item(world, person: str, item: str) -> bool:
    try:
        rows = world.run_query(
            f"""
            MATCH (p:Person {{name: $p}})-[:HAS_ITEM]->(i:Item)
            WHERE {_matches_item_sql()}
            RETURN i.name AS n LIMIT 1
            """,
            p=person,
            item=item,
        ) or []
        return bool(rows)
    except Exception:
        return False


def favor_quest_name(giver: str, item: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z]+", "", item.title()) or "Help"
    return f"Favor{giver}{safe}"


def register_favor(
    world,
    giver: str,
    helper: str,
    favor: Dict[str, str],
    *,
    location: str = "",
) -> Optional[str]:
    """把对话里的求助落成 Quest。返回任务名；无效 / 重复时返回 None。"""
    if world is None or not giver or not helper or giver == helper:
        return None
    item = favor.get("item") or ""
    if not item or not _item_exists(world, item) or _holds_item(world, giver, item):
        return None
    import purpose

    if not _holds_item(world, helper, item) and purpose.needs(world, helper, item) and not purpose.needs(world, giver, item):
        return None  # 要它的是 helper 自己（正在打听它）：记反了，不能变成 giver 托 helper 去弄
    try:
        open_rows = world.run_query(
            """
            MATCH (g:Person {name: $g})-[:GIVES_QUEST]->(q:Quest {kind: 'favor'})
            WHERE toLower(coalesce(q.state, 'active')) = 'active'
            RETURN q.name AS n
            """,
            g=giver,
        ) or []
    except Exception:
        open_rows = []
    if len(open_rows) >= MAX_OPEN_FAVORS_PER_GIVER:
        return None

    name = favor_quest_name(giver, item)
    reward = favor.get("reward") or ""
    objective = f"Bring {item} to {giver}" + (f" — {giver} offers: {reward}" if reward else "")
    world.add_entity(
        name,
        entity_type="Quest",
        kind="favor",
        description=favor.get("why") or "",
        objective=objective,
        stage="asked",
        state="active",
        item=item,
        helper=helper,
        reward=reward,
        location=location,
        asked_at=time.time(),
    )
    world.link_entities(giver, "Person", name, "Quest", "GIVES_QUEST")
    world.link_entities(helper, "Person", name, "Quest", "ACCEPTED_QUEST")
    return name


def open_favors(world, person: str) -> List[Dict[str, Any]]:
    """person 作为求助者或被求助者的未完成人情。"""
    if world is None or not person:
        return []
    try:
        rows = world.run_query(
            """
            MATCH (g:Person)-[:GIVES_QUEST]->(q:Quest {kind: 'favor'})
            WHERE toLower(coalesce(q.state, 'active')) = 'active'
              AND (g.name = $p OR q.helper = $p)
            RETURN q.name AS name, g.name AS giver, q.helper AS helper,
                   q.item AS item, coalesce(q.description, '') AS why,
                   coalesce(q.reward, '') AS reward, coalesce(q.location, '') AS location
            ORDER BY name
            """,
            p=person,
        ) or []
    except Exception:
        return []
    return [dict(r) for r in rows]


def favors_text(world, person: str) -> str:
    lines: List[str] = []
    for f in open_favors(world, person):
        if f.get("giver") == person:
            lines.append(f"- You asked {f.get('helper')} for {f.get('item')}: {f.get('why')}")
        else:
            reward = f" (they offered: {f['reward']})" if f.get("reward") else ""
            lines.append(
                f"- {f.get('giver')} asked you for {f.get('item')}: {f.get('why')}{reward}"
            )
    return "\n".join(lines)


def favor_given(world, by: str, to: str, item: str) -> None:
    """by 把 item 交到了 to 手上：to 正求着这样东西的，记下是谁送来的（了结时按它算功劳）。"""
    if world is None or not by or not to or by == to:
        return
    try:
        for f in _all_open_favors(world):
            if f.get("giver") == to and f.get("item") and world.run_query(
                    f"MATCH (i:Item {{name: $n}}) WHERE {_matches_item_sql()} RETURN i.name AS n LIMIT 1",
                    n=item, item=f["item"]):
                world.run_query("MATCH (q:Quest {name: $n}) SET q.brought_by = $b", n=f["name"], b=by)
    except Exception:  # noqa: BLE001
        pass


def sync_favor_quests(world) -> List[Dict[str, Any]]:
    """求助者手里已有所求之物 → 这件人情了结：求的那个人送来的算完成（completed），
    自己弄到的、别人给的只是不用办了（closed）。返回刚了结的任务。"""
    done: List[Dict[str, Any]] = []
    for f in _all_open_favors(world):
        giver, item = f.get("giver") or "", f.get("item") or ""
        if not giver or not item or not _holds_item(world, giver, item):
            continue
        try:
            world.run_query(
                "MATCH (q:Quest {name: $n}) SET q.state = $s, q.stage = 'done'",
                n=f["name"], s="completed" if f.get("helper") and f.get("brought_by") == f["helper"] else "closed",
            )
        except Exception:
            continue
        done.append(f)
    return done


def _all_open_favors(world) -> List[Dict[str, Any]]:
    if world is None:
        return []
    try:
        rows = world.run_query(
            """
            MATCH (g:Person)-[:GIVES_QUEST]->(q:Quest {kind: 'favor'})
            WHERE toLower(coalesce(q.state, 'active')) = 'active'
            RETURN q.name AS name, g.name AS giver, q.helper AS helper, q.item AS item,
                   coalesce(q.reward, '') AS reward, coalesce(q.brought_by, '') AS brought_by
            """
        ) or []
    except Exception:
        return []
    return [dict(r) for r in rows]


_MOOD_RE = re.compile(r"^[A-Za-z][A-Za-z \-]{1,23}$")


def apply_mood(world, name: str, mood: Any) -> Optional[str]:
    """对话后情绪变化写回 Person.mood（短词才接受）。"""
    m = str(mood or "").strip().lower()
    if world is None or not name or not m or not _MOOD_RE.match(m):
        return None
    try:
        world.run_query("MATCH (p:Person {name: $n}) SET p.mood = $m", n=name, m=m)
    except Exception:
        return None
    return m


_CASH_RE = re.compile(r"(\d+)\s*(?:cash|coins?|notes?|bucks|钱|块|元|张钞票)", re.IGNORECASE)


def cash_offered(reward: Any) -> int:
    """求助时许的酬劳里说的钱（"3 cash and my thanks" → 3）；没说数目就是 0。"""
    m = _CASH_RE.search(str(reward or ""))
    return int(m.group(1)) if m else 0


def _got_it_otherwise(world, memory, giver: str, helper: str, item: str, by: str) -> None:
    """求来的东西不是求的那个人送的。helper 在场才知道不用去弄了。"""
    if memory is None:
        return
    how = f"{by} gave it to you" if by else "you got it yourself"
    try:
        memory.add(giver, f"You have the {item} now: {how}."
                   + (f" {helper} doesn't need to get it for you any more." if helper else ""),
                   type="favor", actor=by, target=giver)
        here = helper and world.run_query("MATCH (:Person {name: $a})-[:LOCATED_AT]->(l)<-[:LOCATED_AT]-(:Person {name: $b}) "
                                          "RETURN 1 AS ok LIMIT 1", a=giver, b=helper)
        if here:
            memory.add(helper, f"{giver} has the {item} they asked you for now; you don't need to get it.",
                       type="favor", actor=by or giver, target=giver)
    except Exception:  # noqa: BLE001
        pass


def settle_favors(world, memory=None, *, brought_by: str = "") -> List[str]:
    """了结已兑现的人情。求的那个人真送来了：记入双方记忆，求助者的关系档案里记一笔「答应的事办成了」。
    别人给的、自己弄到的：只记东西是怎么来的，不算他的功劳（谁送来的见 favor_given）。
    brought_by：刚把东西交到他手上的人；就是他求的那个人，许过的钱当场付（他手上有多少付多少）。"""
    notes: List[str] = []
    for f in sync_favor_quests(world):
        giver, helper, item = f.get("giver"), f.get("helper"), f.get("item")
        notes.append(f"{f['name']}: {giver} got {item}")
        owed = cash_offered(f.get("reward")) if helper and helper == brought_by else 0
        if owed:
            import money

            paid = money.pay(world, giver, helper, owed)
            if paid:
                notes[-1] += f"; {giver} pays {helper} {paid} cash"
        by = f.get("brought_by") or ""
        if not helper or by != helper:
            _got_it_otherwise(world, memory, giver, helper or "", str(item).replace("_", " "), by)
            continue
        if helper:
            try:
                import dossier

                dossier.record(world, giver, helper, "delivered", "to_me",
                               text=f"{helper} got me the {item} I asked for", key=True)
            except Exception:  # noqa: BLE001
                pass
        if memory is not None and giver:
            try:
                memory.add(
                    giver,
                    f"The favor you asked for came through: you now have {item}"
                    + (f" — {helper} did not forget you." if helper else "."),
                    type="favor",
                    actor=helper or "",
                    target=giver,
                )
                if helper:
                    memory.add(
                        helper,
                        f"{giver} finally has the {item} they asked you for.",
                        type="favor",
                        actor=helper,
                        target=giver,
                    )
            except Exception:
                pass
    return notes
