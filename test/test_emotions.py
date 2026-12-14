"""情感规则（content/base/rules/emotions.pl）：看法不存数，从关系档案（REGARD 边上的统计）现算。
不连 Neo4j：事实直接交给规则。"""

from __future__ import annotations

import json

DAY = 300.0  # 一个游戏日的模拟秒（routine.DAY_LENGTH_SECONDS）


def _regard_fact(a, b, **props):
    from prolog_engine import atom

    pairs = ", ".join(f"{atom(k)}-{atom(v) if isinstance(v, str) else v}" for k, v in props.items())
    return f"g_rel('REGARD', {atom(a)}, {atom(b)}, [{pairs}])"


def _ask(template, goal, facts, now=0.0):
    from prolog_engine import fact, solve
    from rulebook import rule_files

    base = [fact("g_now", float(now)), fact("g_day_length", DAY), fact("g_day_start", 6.0)]
    rows = solve(rule_files(), base + list(facts), f"answers_json({template}, ({goal}), J)")
    return json.loads(rows[0]["J"]) if rows else []


def _people(*names):
    from prolog_engine import fact

    out = []
    for n in names:
        out += [fact("g_node", "Person", n), fact("g_prop", n, "hp", 100)]
    return out


def test_no_dossier_means_neutral():
    assert _ask("V", "regard('Ada', 'Bo', V)", _people("Ada", "Bo")) == [0]


def test_a_theft_makes_a_grudge_that_fades():
    facts = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", h__theft__to_me=1, t__theft__to_me=0.0, n__theft__to_me=1)]
    fresh = _ask("V", "regard('Ada', 'Bo', V)", facts, now=0.0)[0]
    assert fresh == -5
    later = _ask("V", "regard('Ada', 'Bo', V)", facts, now=20 * DAY)[0]  # 偷窃 20 天淡一半
    assert abs(later + 2.5) < 1e-6
    assert _ask("V", "trust_in('Ada', 'Bo', V)", facts)[0] == -3
    assert _ask("N", "times('Ada', 'Bo', theft, to_me, N)", facts) == [1]


def test_history_never_fades_and_attitude_adds_a_little():
    facts = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", h__history__with=4, t__history__with=0.0)]
    assert _ask("V", "regard('Ada', 'Bo', V)", facts, now=100 * DAY)[0] == 4
    facts = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", h__history__with=4, t__history__with=0.0, attitude="close")]
    assert _ask("V", "regard('Ada', 'Bo', V)", facts)[0] == 7


def test_hatred_comes_from_the_dossier_for_the_player_too():
    from prolog_engine import fact

    facts = _people("Ada", "Hero") + [fact("g_prop", "Hero", "is_player", True)]
    facts.append(_regard_fact("Ada", "Hero", h__theft__to_me=1, t__theft__to_me=0.0,
                              h__assault__to_me=1, t__assault__to_me=0.0))
    rows = _ask("W", "hostility('Ada', 'Hero', W)", facts)
    assert rows and "hatred" in json.dumps(rows[0])


def test_warmth_counts_half_of_trust():
    facts = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", h__delivered__to_me=2, t__delivered__to_me=0.0)]
    # delivered：信任 2、喜爱 1，两次 → 好恶 2、信任 4 → 亲近 2 + 4/2
    assert _ask("V", "warmth('Ada', 'Bo', V)", facts)[0] == 4


def test_assumed_interactions_count_in_forecasts():
    goal = "assuming([_{op: interact, a: 'Ada', b: 'Bo', kind: gift, role: to_me}], regard('Ada', 'Bo', V))"
    assert _ask("V", goal, _people("Ada", "Bo")) == [3]


def test_stealing_in_front_of_the_owner_is_forecast_as_turning_hostile():
    from prolog_engine import fact

    facts = _people("Ada", "Bo") + [fact("g_node", "Item", "Pie"), fact("g_rel", "OWNS", "Ada", "Pie", []),
                                     fact("g_sees", "Ada", "Bo"),
                                     _regard_fact("Ada", "Bo", h__theft__to_me=1, t__theft__to_me=0.0)]
    texts = _ask("T", "forecast(take('Bo', 'Pie', 'Yard'), T)", facts)
    assert "taking it is stealing" in texts
    assert any("would turn hostile" in t for t in texts)


def test_every_interaction_the_rules_emit_has_a_weight_or_is_count_only():
    from rulebook import pure

    weighted = {k for k, in [[r[0]] for r in pure("[K, R]", "weight(K, R, _, _)")]}
    for kind in ("talk", "gift", "returned", "trade", "theft", "assault", "kept_word", "delivered", "late",
                 "slacked", "broke_word", "dropped_word", "dismissed", "quit", "took_needed", "became_allies",
                 "history"):
        assert kind in weighted, kind
        assert pure("H", f"halflife({kind}, H)"), kind
