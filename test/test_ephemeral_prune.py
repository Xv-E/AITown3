"""临时 action 候选剪枝测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from item_interact import prune_ephemeral_candidates, _score_ephemeral_action  # noqa: E402


def _cand(item: str, aid: str, label: str, hints=None):
    hints = hints or {}
    pri, tags = _score_ephemeral_action(aid=aid, label=label, item=item, need_hints=hints)
    return {
        "target_entity": item,
        "interact_action": aid,
        "priority": pri,
        "metadata": {"action_label": label, "prune_tags": tags},
    }


def test_max_total():
    rows = [
        _cand("A", "chop", "c", {"want_wood": True}),
        _cand("B", "turn_clockwise", "t", {}),
        _cand("C", "gather", "g", {}),
        _cand("D", "unlock", "u", {}),
        _cand("E", "press", "p", {}),
    ]
    kept = prune_ephemeral_candidates(rows, max_per_item=2, max_total=3)
    assert len(kept) == 3
