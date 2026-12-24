"""
人际关系里不是「看法」的那部分：动作之后的后果。人对人的看法全在关系档案（agent/dossier.py：
大模型总结时给的称呼 + 总结 + 关键的事，没有好感分）。

动作之后的后果（送礼、买卖、偷窃、打人……记进档案）都是内容包规则（content/*/rules/），这里只问规则。
"""

from __future__ import annotations

from typing import Any, Dict, Tuple


# ----- 决策 prompt -----

def describe(world, name: str, limit: int = 4, *, exclude: Tuple[str, ...] = ()) -> str:
    """决策 prompt 用：还挂在心上的几个人（关系档案）。"""
    import dossier

    return dossier.describe_all(world, name, limit, exclude=exclude)


# ----- 发生了什么 → 后果（玩家和 NPC 共用） -----

def after_action(world, actor: str, action: str, params: Dict[str, str], *, at: float = 0.0) -> Dict[str, Any]:
    from content import get_content

    cap = get_content().capability_of(action) or action
    if cap == "give":  # 送礼、买卖记进档案见 content/base/rules/ownership.pl
        receiver = params.get("receiver") or ""
        from job_board import on_give

        if world is not None:
            try:  # 答应他的 / 他在委托板上求的东西送到了（契约，见 job_board.on_give）
                on_give(world, actor, receiver, params.get("i") or "", at=at)
            except Exception:  # noqa: BLE001
                pass
    if world is None:
        return {}
    if action == "ask_for":  # 主人递过来的（借给她用）：也是主人帮的忙
        import inner_life

        inner_life.favor_given(world, params.get("o") or "", actor, params.get("i") or "")
    try:
        import todos

        todos.on_action(world, actor, action, list(params.values()), capability=cap)  # 答应做的事做成了：待办核销
    except Exception:  # noqa: BLE001
        pass
    try:  # 在场的人看见他去了哪、会弄什么（agent/leads.py）
        import leads

        leads.after_action(world, actor, action, cap, params, t=at)
    except Exception:  # noqa: BLE001
        pass
    out = consequences(world, actor, action, params, at=at)  # 有人买 → 更抢手、上架……都是规则
    try:  # 约定里的目标：这个动作之后成立了的，记下是谁办成的（agent/deals.py）
        import deals

        notes = deals.check(world, actor, now=at)
        if notes:
            out["notes"] = list(out.get("notes") or []) + notes
    except Exception:  # noqa: BLE001
        pass
    return out


def consequences(world, actor: str, action: str, params: Dict[str, str], *, at: float = 0.0) -> Dict[str, Any]:
    """任何动作做完之后的后果：全部由内容包规则给出（after/2，见 content/*/rules），引擎照着写图。
    返回规则的 report 合并结果，以及 notes（要告诉做的人的话）。"""
    from rulebook import after as rule_after

    return dict(rule_after(world, action, params, at=at) or {})
