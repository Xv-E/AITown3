"""关系档案的词汇（content/base/rules/dossier.pl）：没有好感分，只有统计、淡忘和称呼。
不连 Neo4j：事实直接交给规则。"""

from __future__ import annotations

import json

DAY = 300.0  # 一个游戏日的模拟秒（routine.DAY_LENGTH_SECONDS）


def _regard_fact(a, b, **props):
    from prolog_engine import atom

    def val(v):
        if isinstance(v, str):
            return '"' + v.replace('"', '\\"') + '"'
        return v

    pairs = ", ".join(f"{atom(k)}-{val(v)}" for k, v in props.items())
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


def test_there_is_no_score_to_ask_for():
    from rulebook import pure

    for goal in ("regard(_, _, _)", "warmth(_, _, _)", "trust_in(_, _, _)", "cares(_, _)", "weight(_, _, _, _)"):
        try:
            rows = pure("x", goal)
        except Exception:  # noqa: BLE001  没定义也算
            rows = []
        assert not rows, goal


def test_no_dossier_no_name_for_them():
    assert _ask("L", "called('Ada', 'Bo', L)", _people("Ada", "Bo")) == []


def test_the_summarys_label_wins_and_otherwise_the_dealings_pick_one():
    facts = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", n__theft__to_me=1, h__theft__to_me=1, t__theft__to_me=0.0)]
    assert _ask("L", "called('Ada', 'Bo', L)", facts) == ["a thief"]
    named = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", n__theft__to_me=1, label="my no-good little brother")]
    assert _ask("L", "called('Ada', 'Bo', L)", named) == ["my no-good little brother"]
    talk = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", n__talk__with=3)]
    assert _ask("L", "called('Ada', 'Bo', L)", talk) == ["an acquaintance"]


def test_dealings_fade_from_the_mind_but_the_counts_stay():
    facts = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", h__theft__to_me=1, t__theft__to_me=0.0, n__theft__to_me=1)]
    assert _ask("V", "on_mind('Ada', 'Bo', V)", facts, now=0.0) == [1]
    later = _ask("V", "on_mind('Ada', 'Bo', V)", facts, now=20 * DAY)[0]  # 偷窃 20 天淡一半
    assert abs(later - 0.5) < 1e-6
    assert _ask("N", "times('Ada', 'Bo', theft, to_me, N)", facts, now=20 * DAY) == [1]


def test_history_never_fades():
    facts = _people("Ada", "Bo") + [_regard_fact("Ada", "Bo", h__history__with=4, t__history__with=0.0)]
    assert _ask("V", "on_mind('Ada', 'Bo', V)", facts, now=100 * DAY) == [4]


def test_assumed_interactions_count_in_forecasts():
    goal = "assuming([_{op: interact, a: 'Ada', b: 'Bo', kind: gift, role: to_me}], on_mind('Ada', 'Bo', V))"
    assert _ask("V", goal, _people("Ada", "Bo")) == [1]


def test_every_interaction_the_rules_emit_has_a_halflife_and_a_phrase():
    from rulebook import pure

    for kind in ("talk", "gift", "returned", "trade", "theft", "assault", "kept_word", "delivered",
                 "broke_word", "dropped_word", "took_needed", "left_us", "met", "history"):
        assert pure("H", f"halflife({kind}, H)"), kind
        assert pure("P", f"say({kind}, _, P)"), kind
