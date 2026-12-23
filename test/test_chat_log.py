"""玩家和 NPC 的聊天记录：每两个人一份，聊天框往回翻看；存档也带着。不连 Neo4j。"""

from types import SimpleNamespace

import game_loop
from game_loop import GameLoop, chat_key
from savegame import loop_snapshot, restore_loop


def _loop():
    return SimpleNamespace(conversations=[], chat_logs={}, sim_time=0.0, storyteller=None, hooks=[],
                           verbose=False, chronicle=[], conflicts=[], tick_count=0, turn_count=0,
                           _touched={}, agents=[])


def _say(loop, a, b, *texts, at=0.0):
    loop.sim_time = at
    GameLoop.record_conversation(loop, a, b, "Diner", [{"speaker": a, "text": t} for t in texts])


def test_each_pair_keeps_its_own_log_both_ways():
    loop = _loop()
    _say(loop, "You", "Marta", "Hi!", at=10.0)
    _say(loop, "Marta", "You", "Back again?", at=40.0)
    _say(loop, "Bo", "Ren", "Nice day.")
    log = GameLoop.chat_log(loop, "You", "Marta")
    assert [c["lines"][0]["text"] for c in log] == ["Hi!", "Back again?"]
    assert log[0]["location"] == "Diner" and log[0]["clock"]
    assert GameLoop.chat_log(loop, "Marta", "You") == log
    assert chat_key("Bo", "Ren") in loop.chat_logs and len(loop.chat_logs) == 2


def test_the_log_outlives_the_short_bubble_list(monkeypatch):
    monkeypatch.setattr(game_loop, "CHAT_LOG_LINES", 5)
    loop = _loop()
    _say(loop, "You", "Marta", "first")
    for i in range(20):
        _say(loop, "Bo", "Ren", f"chatter {i}")
    assert all("first" not in str(c) for c in loop.conversations)  # 气泡列表早就挤掉了
    assert GameLoop.chat_log(loop, "You", "Marta")[0]["lines"][0]["text"] == "first"
    for i in range(6):
        _say(loop, "You", "Marta", f"line {i}")
    texts = [c["lines"][0]["text"] for c in GameLoop.chat_log(loop, "You", "Marta")]
    assert texts == [f"line {i}" for i in range(1, 6)]  # 只留最近 CHAT_LOG_LINES 句


def test_save_and_load_keep_the_log():
    loop = _loop()
    _say(loop, "You", "Marta", "Remember me?")
    snap = loop_snapshot(loop)
    other = _loop()
    restore_loop(other, snap)
    assert GameLoop.chat_log(other, "You", "Marta")[0]["lines"][0]["text"] == "Remember me?"
