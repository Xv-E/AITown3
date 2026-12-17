"""测试用：规划快照（planner/compiler.py 的 Snapshot）当成规则看到的世界。

规划出来的交易是问规则的（contract_types.planning_deals：plan_contract + deal_ok），
只有快照、没有 Neo4j 的测试用 see(monkeypatch, 快照) 让规则看同一个世界：东西、谁在哪、谁拿着什么、
别的关系，再加上开着的卖货委托（selling）。"""

from __future__ import annotations

from typing import Any, Callable, Iterable, List, Tuple

from test_social_rules import answers, rel


def node(label: str, name: str, props: dict) -> List[str]:
    from prolog_engine import atom, fact

    return [fact("g_node", label, name)] + [f"g_prop({atom(name)}, {atom(k)}, {atom(v)})" for k, v in props.items()]


def selling(seller: str, kind: str) -> List[str]:
    """一份开着的卖货委托（agent/sales.py）。"""
    return node("Contract", f"sale|{seller}|{kind}|0", {"kind": "sale", "status": "open", "to": seller, "item": kind})


def snapshot_facts(snap: Any, offers: Iterable[Tuple[str, str]] = ()) -> List[str]:
    facts: List[str] = []
    for name, (label, props) in snap.objects.items():
        facts += node(label, name, {k: v for k, v in (props or {}).items() if isinstance(v, (str, int, float, bool))})
    for who, loc in snap.location.items():
        facts += rel("LOCATED_AT", who, loc)
    for item, who in snap.holder.items():
        facts += rel("HAS_ITEM", who, item)
    for t, pairs in snap.edges.items():
        for a, b in pairs:
            facts += rel(t, a, b)
    for seller, kind in offers:
        facts += selling(seller, kind)
    return facts


def see(monkeypatch: Any, snapshot: Callable[[], Any], offers: Iterable[Tuple[str, str]] = ()) -> None:
    """rulebook.ask 按快照回答（snapshot() 每次现取：测试中途改了快照，规则也跟着看到）。"""
    import rulebook

    offers = list(offers)
    monkeypatch.setattr(rulebook, "ask", lambda world, template, goal, **k:
                        answers(snapshot_facts(snapshot(), offers), template, goal))


def deals_for(snap: Any, who: str, offers: Iterable[Tuple[str, str]] = ()) -> List[dict]:
    """规则按这个快照说她能做的交易，翻译成规划动作（不打补丁：直接问一次）。"""
    import contract_types
    import rulebook

    real = rulebook.ask
    facts = snapshot_facts(snap, offers)
    rulebook.ask = lambda world, template, goal, **k: answers(facts, template, goal)
    try:
        got = contract_types.planning_deals(None, who)
        return [x for d in got for x in [d] + ([d["then"]] if d.get("then") else [])]  # 成交、再"等它办成"
    finally:
        rulebook.ask = real
