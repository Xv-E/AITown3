"""规则按问题读（rulebook._needed / rules_core.pl rule_reach）：只读问题用得到的规则文件声明的数据。
所以每个文件直接读的标签 / 关系，要么自己声明，要么由它用到的文件声明。不碰 Neo4j。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

prolog = pytest.importorskip("prolog_engine")

LINT = (Path(__file__).resolve().parent / "rules_lint.pl").as_posix()


def _solve(goal):
    import rulebook

    try:
        rows = prolog.solve_parts(rulebook.rule_files() + (LINT,), None, f"answers_json(X, {goal}, J)")
    except prolog.PrologUnavailable:
        pytest.skip("no SWI-Prolog")
    return json.loads(rows[0]["J"]) if rows else []


def test_every_file_declares_what_it_reads_or_calls_a_file_that_does():
    missing = sorted({(Path(f).name, str(u)) for f, _h, u in _solve("lint_missing(X)")})
    assert not missing, missing


def test_a_question_reaches_only_the_files_it_needs():
    import rulebook

    files = rulebook.rule_files()
    tick = rulebook._needed(files, "tick(E)")
    market = rulebook._needed(files, "tick(market, E)")
    assert tick is not None and market is not None
    # 回血、撤约：读人和约定，不读物品、地点
    labels, partial, rels = rulebook._reads(files, tick)
    assert "Person" in labels and "Contract" in labels
    assert "Item" not in partial and "Location" not in partial
    assert "LOCATED_AT" not in {t for t, _ in rels}
    # 市场定价：读物品，不读地点、地盘
    labels, partial, rels = rulebook._reads(files, market)
    assert "Item" in partial and "Location" not in partial and "CONTROLS" not in {t for t, _ in rels}


def test_calling_a_variable_falls_back_to_reading_everything():
    import rulebook

    assert rulebook._needed(rulebook.rule_files(), "G = tick(_), call(G)") is None
