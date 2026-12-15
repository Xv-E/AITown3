"""
人际关系里「约定」的那部分：结盟、组队、一伙人。人对人的看法不在这里，在关系档案（agent/dossier.py，
情感规则 content/base/rules/emotions.pl 现算好恶）。

  (:Person)-[:ALLY {since}]->(:Person)                盟友（双向各一条）
  Person.follows = <leader>                            跟着 leader 走（组队）
  (:Person)-[:MEMBER_OF]->(:Faction {kind: band})     结盟的人自然聚成一伙（群体，见 content/base/rules/groups.pl）
  (:Faction)-[:FACTION_REL {stance, value}]-(:Faction) 两伙之间的立场 = 两边成员互相好恶的平均（每两小时重算）

动作之后的后果（送礼、买卖、偷窃、打人……记进档案、结伙散伙）都是内容包规则（content/*/rules/），这里只问规则。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

PARTY_MIN = 2       # 邀请同行时，对方对你至少这么亲近（dossier.warmth；盟友总会答应）


def allies_of(world, name: str) -> List[str]:
    rows = world.run_query(
        "MATCH (:Person {name: $n})-[:ALLY]->(o:Person) RETURN o.name AS o ORDER BY o", n=name
    ) or []
    return [r["o"] for r in rows]


def are_allies(world, a: str, b: str) -> bool:
    return b in allies_of(world, a)


def propose_alliance(world, me: str, other: str, *, at: float = 0.0) -> Tuple[bool, str]:
    """me 向 other 提出结盟：就是做一次内容包的 propose_alliance 动作（条件、效果、之后的事都在内容里）。"""
    from graph_ops import render_text
    from registry import get_registry

    if are_allies(world, me, other):
        return True, f"You and {other} are already allies."
    rows = world.run_query("MATCH (:Person {name: $n})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l", n=me) or []
    params = {"c": me, "other": other, "l": rows[0]["l"] if rows else ""}
    ok, why = get_registry().execute(world, "propose_alliance", **params)
    if not ok:
        return False, why
    consequences(world, me, "propose_alliance", params, at=at)
    from content import get_content

    spec = get_content().actions.get("propose_alliance") or {}
    return True, render_text(str(spec.get("narrative") or f"{other} agrees: you are allies now."), params)


# ----- 组队 -----

def leader_of(world, name: str) -> str:
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN coalesce(p.follows, '') AS f", n=name) or []
    return str(rows[0]["f"]) if rows else ""


def party_of(world, leader: str) -> List[str]:
    rows = world.run_query(
        "MATCH (p:Person) WHERE p.follows = $l RETURN p.name AS n ORDER BY n", l=leader
    ) or []
    return [r["n"] for r in rows]


def invite(world, leader: str, other: str) -> Tuple[bool, str]:
    """邀请 other 同行：盟友总会来；否则看他对你有多亲近（关系档案现算）。"""
    if leader == other:
        return False, "You are already with yourself"
    if leader_of(world, other) == leader:
        return True, f"{other} is already with you."
    import dossier

    f = round(dossier.warmth(world, other, leader), 1)
    if not are_allies(world, leader, other) and f < PARTY_MIN:
        return False, f"{other} would rather not (warmth {f}, needs {PARTY_MIN} or being allies)."
    world.run_query("MATCH (p:Person {name: $n}) SET p.follows = $l", n=other, l=leader)
    return True, f"{other} joins you and will follow you around."


def leave(world, member: str) -> str:
    leader = leader_of(world, member)
    world.run_query("MATCH (p:Person {name: $n}) REMOVE p.follows", n=member)
    return f"{member} leaves {leader or 'the party'} and goes back to their own day."


# ----- 决策 prompt -----

def describe(world, name: str, limit: int = 4, *, exclude: Tuple[str, ...] = ()) -> str:
    """决策 prompt 用：最近打过交道的几个人（关系档案）、谁是盟友、你在跟着谁、你那一伙。"""
    import dossier

    lines = []
    allies = allies_of(world, name)
    if allies:
        lines.append(f"- Your allies: {', '.join(allies)}.")
    followers = party_of(world, name)
    if followers:
        lines.append(f"- Following you: {', '.join(followers)}.")
    leader = leader_of(world, name)
    if leader:
        lines.append(f"- You are travelling with {leader}: follow them and help with what they ask.")
    group = alliance_text(world, name)
    if group:
        lines.append(group)
    people = dossier.describe_all(world, name, limit, exclude=exclude)
    if people:
        lines.append(people)
    return "\n".join(lines)


# ----- 发生了什么 → 后果（玩家和 NPC 共用） -----

def after_action(world, actor: str, action: str, params: Dict[str, str], *, at: float = 0.0) -> Dict[str, Any]:
    from content import get_content

    cap = get_content().capability_of(action) or action
    if cap == "give":  # 送礼、买卖带来的好感见 content/base/rules/ownership.pl
        receiver = params.get("receiver") or ""
        from job_board import on_give

        if world is not None:
            try:  # 答应他的 / 他在委托板上求的东西送到了（契约，见 job_board.on_give）
                on_give(world, actor, receiver, params.get("i") or "", at=at)
            except Exception:  # noqa: BLE001
                pass
    if world is None:
        return {}
    try:
        import todos

        todos.on_action(world, actor, action, list(params.values()), capability=cap)  # 答应做的事做成了：待办核销
    except Exception:  # noqa: BLE001
        pass
    return consequences(world, actor, action, params, at=at)  # 有人买 → 更抢手、上架……都是规则


def consequences(world, actor: str, action: str, params: Dict[str, str], *, at: float = 0.0) -> Dict[str, Any]:
    """任何动作做完之后的后果：全部由内容包规则给出（after/2，见 content/*/rules），引擎照着写图。
    返回规则的 report 合并结果，以及 notes（要告诉做的人的话）。"""
    from rulebook import after as rule_after

    return dict(rule_after(world, action, params, at=at) or {})


# ----- 一伙人（mood_bound 的群体，如朋友结的伙）-----

def alliance_of(world, name: str) -> str:
    from prolog_engine import atom
    from rulebook import ask

    rows = ask(world, "G", f"band_of({atom(name)}, G)")
    return str(rows[0]) if rows else ""


def members(world, alliance: str) -> List[str]:
    from prolog_engine import atom
    from rulebook import ask

    return sorted(str(p) for p in ask(world, "P", f"direct(P, {atom(alliance)})"))


def stance_word(value: int) -> str:
    """两伙人之间的立场说成词（阈值是规则 stance_word/2，见 content/base/rules/group_life.pl）。"""
    from prolog_engine import atom
    from rulebook import pure

    words = pure("W", f"stance_word({atom(int(value))}, W)")
    return str(words[0]) if words else "neutral"


def alliances_view(world) -> List[Dict[str, Any]]:
    """导演选项卡：每一伙人、成员、和别的伙的关系。"""
    from rulebook import ask

    rows = ask(world, "[G, Ms, Ss]",
               "group(G), has(G, mood_bound), findall(P, direct(P, G), Ms), "
               "findall([O, V, W], (group(O), O \\== G, has(O, mood_bound), group_rel(G, O, Ps), "
               "kv(Ps, value, 0, V), kv(Ps, stance, neutral, W)), Ss)")
    return [{"name": g, "members": sorted(ms),
             "stances": [{"other": o, "value": int(v), "word": w} for o, v, w in ss]}
            for g, ms, ss in sorted(rows)]


def alliance_text(world, name: str) -> str:
    g = alliance_of(world, name)
    if not g:
        return ""
    mates = [m for m in members(world, g) if m != name]
    lines = [f"- You belong to {g} with {', '.join(mates) or 'nobody else yet'}: stand by them."]
    for s in alliances_view(world):
        if s["name"] != g:
            continue
        for st in s["stances"]:
            lines.append(f"- {g} and {st['other']} are {st['word']} ({st['value']}).")
    return "\n".join(lines)
