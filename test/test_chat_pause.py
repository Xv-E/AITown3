"""玩家和 NPC 聊着天时整个世界停表；关掉对话框、或玩家很久没动静（走开了）就照常走。不连 Neo4j。"""

from __future__ import annotations

ME = "AhLok"


class Prof:
    def __init__(self, name):
        self.name = name


def _loop():
    from game_loop import AgentState, GameLoop

    loop = GameLoop.__new__(GameLoop)
    loop.hooks, loop.sim_time, loop.tick_count = [], 10.0, 3
    loop.agents = [AgentState(agent=Prof("BigMa")), AgentState(agent=Prof(ME)), AgentState(agent=Prof("MrChow"))]
    loop._is_player = lambda s: s.agent.name == ME
    return loop


def _tick(loop):
    return loop._tick(5.0, auto_plan=False, characters=None, instant=True, include_player=False,
                      max_decisions_per_tick=None)


def test_talking_with_the_player_stops_the_clock_until_they_go_quiet(monkeypatch):
    import game_loop

    loop = _loop()
    clock = [100.0]
    monkeypatch.setattr(game_loop.time, "monotonic", lambda: clock[0])
    assert loop.engage("BigMa", ME, game_loop.PLAYER_REPLY_WAIT)
    assert loop.time_held() == "talking with BigMa"
    res = _tick(loop)
    assert res["held"] == "talking with BigMa" and loop.sim_time == 10.0 and loop.tick_count == 3
    # 玩家走开、一直没关对话框：过了 CHAT_PAUSE_SECONDS 真实秒就不再停表
    clock[0] += game_loop.CHAT_PAUSE_SECONDS + 1
    assert loop.time_held() == ""
    # 客户端开着框会定时再报（chat_start → engage）：又停住；关掉对话框马上放开
    clock[0] += 1
    loop.engage("BigMa", ME, game_loop.PLAYER_REPLY_WAIT)
    assert loop.time_held()
    loop.release("BigMa", ME)
    assert loop.time_held() == ""


def test_npcs_talking_to_each_other_do_not_stop_the_clock():
    import game_loop

    loop = _loop()
    assert loop.engage("BigMa", "MrChow", game_loop.ENGAGE_WAIT)
    assert loop.time_held() == ""


def test_pause_can_be_turned_off(monkeypatch):
    import game_loop

    monkeypatch.setattr(game_loop, "CHAT_PAUSE_SECONDS", 0.0)
    loop = _loop()
    loop.engage("BigMa", ME, game_loop.PLAYER_REPLY_WAIT)
    assert loop.time_held() == ""
