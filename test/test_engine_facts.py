"""规则引擎换事实（agent/prolog_engine.py）：上一次问话附带的事实不留到下一次。不连 Neo4j。"""

import pytest

import prolog_engine
from rulebook import rule_files

GOAL = "(has_use(ann, key) -> X = yes ; X = no)"


def _known(parts):
    return prolog_engine.solve_parts(rule_files(), parts, GOAL)[0]["X"]


@pytest.fixture(autouse=True)
def _engine():
    try:
        prolog_engine.engine()
    except prolog_engine.PrologUnavailable as e:
        pytest.skip(str(e))
    yield
    prolog_engine.solve_parts(rule_files(), {}, "true")


@pytest.mark.parametrize("after", [{"clock": ["g_now(2.0)"]}, {"clock": ["g_now(1.0)"]}, {}])
def test_an_extra_fact_is_gone_with_the_question_it_came_with(after):
    assert _known({"clock": ["g_now(1.0)"], "extra": ["has_use(ann, key)"]}) == "yes"
    assert _known(after) == "no"  # 一份都没留下（整个重灌）、留下一份、什么都不给


def test_a_failed_swap_leaves_nothing_behind():
    _known({"clock": ["g_now(1.0)"], "extra": ["has_use(ann, key)"]})
    with pytest.raises(Exception):
        _known({"clock": ["g_now(1.0)"], "extra": ["not a fact ("]})
    assert _known({"clock": ["g_now(1.0)"]}) == "no"
