"""
人际关系里不是「看法」的那部分：动作之后的后果、朋友结的伙。人对人的看法全在关系档案（agent/dossier.py，
情感规则 content/base/rules/emotions.pl 现算好恶；「盟友」= 互相的好恶都够高，规则 ally/2，不存边）。

  (:Person)-[:MEMBER_OF]->(:Faction {kind: band})     盟友自然聚成一伙（群体，见 content/base/rules/groups.pl）
  (:Faction)-[:FACTION_REL {stance, value}]-(:Faction) 两伙之间的立场 = 两边成员互相好恶的平均（每两小时重算）

动作之后的后果（送礼、买卖、偷窃、打人……记进档案、结伙散伙）都是内容包规则（content/*/rules/），这里只问规则。
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


def allies_of(world, name: str) -> List[str]:
    """互相的好恶都够高的人（规则 ally/2，从关系档案现算）。"""
    from prolog_engine import atom
    from rulebook import ask

    try:
        return sorted({str(o) for o in ask(world, "O", f"ally({atom(name)}, O)")})
    except Exception:  # noqa: BLE001
        return []


# ----- 决策 prompt -----

def describe(world, name: str, limit: int = 4, *, exclude: Tuple[str, ...] = ()) -> str:
    """决策 prompt 用：最近打过交道的几个人（关系档案）、谁和你最亲（盟友）、你那一伙。"""
    import dossier

    lines = []
    allies = allies_of(world, name)
    if allies:
        lines.append(f"- Closest to you (you would stand by each other): {', '.join(allies)}.")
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
