"""作者写好的物品动作：可预期、可校验、玩家和规划器看到的是同一套。动作发明默认关闭。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

WORLDS = sorted((Path(__file__).resolve().parents[1] / "worlds").glob("*.json"))


@pytest.mark.parametrize("path", WORLDS, ids=lambda p: p.stem)
def test_every_authored_action_in_the_worlds_is_valid(path):
    from content import get_content
    from ephemeral_action_dsl import validate_action_spec

    from director.world_loader import expand_includes

    world = expand_includes(json.loads(path.read_text(encoding="utf-8")), path.parent)  # 人物可以写在单独的文件里
    names = {x["name"] for key in ("locations", "persons", "items") for x in world.get(key) or []}
    archetypes = set(get_content().archetypes)
    for item in world.get("items") or []:
        for spec in (item.get("script") or {}).get("actions") or []:
            action, err = validate_action_spec(
                spec, host_item=item["name"], entity_names=names, archetypes=archetypes
            )
            assert action is not None, f"{path.stem}/{item['name']}: {err}"


def _dial(world):
    rows = world.run_query("MATCH (i:Item {name: 'StoneDial'}) RETURN i.facing AS f, i.steps AS s, i.solved AS ok")
    return rows[0]["f"], rows[0]["s"], bool(rows[0]["ok"])



