"""The game language: tables load, the prompt rule names the world's people, English is untouched."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "utility"))

import game_lang  # noqa: E402


def setup_function(_):
    game_lang.set_language("en")
    game_lang.set_world("")


def teardown_function(_):
    game_lang.set_language("en")
    game_lang.set_world("")


def test_english_adds_nothing():
    msgs = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    assert game_lang.with_language(msgs) == msgs
    assert game_lang.tables("en") == {}


def test_chinese_rule_goes_into_the_system_message_with_world_names():
    game_lang.set_language("zh")
    game_lang.set_world("diner")
    msgs = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    out = game_lang.with_language(msgs)
    assert out[0]["content"].startswith("be brief")
    assert "Simplified Chinese" in out[0]["content"]
    assert "Marta=玛尔塔" in out[0]["content"]
    assert msgs[0]["content"] == "be brief"  # the caller's list is not changed
    only_user = game_lang.with_language([{"role": "user", "content": "hi"}])
    assert only_user[0]["role"] == "system" and len(only_user) == 2


def test_tables_merge_content_server_and_world():
    game_lang.set_world("diner")
    table = game_lang.tables("zh")
    assert table["Bread"] == "面包"
    assert table["Square"] == "广场"
    assert table["Saved to {} ({})"].startswith("已存到")


def test_unknown_language_is_refused():
    try:
        game_lang.set_language("xx")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_every_table_is_valid_and_holes_line_up():
    for path in (ROOT / "lang").rglob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, value in data.items():
            if key.startswith("_"):
                continue
            holes = key.count("{}")
            numbered = sum(value.count("{%d}" % i) for i in range(holes))
            assert value.count("{}") + numbered == holes, (path.name, key, value)


def test_world_tables_name_every_person_and_place():
    for world in ("diner", "lab_survival", "lab_commissions", "lab_star_room"):
        game_lang.set_world(world)
        names = game_lang.glossary("zh")
        data = json.loads((ROOT / "worlds" / f"{world}.json").read_text(encoding="utf-8"))
        for loc in data["locations"]:
            assert loc["name"] in names, (world, loc["name"])
        for person in data["persons"]:
            name = person["name"] if isinstance(person, dict) else json.loads((ROOT / "worlds" / person).read_text(encoding="utf-8"))["name"]
            assert name in names, (world, name)
