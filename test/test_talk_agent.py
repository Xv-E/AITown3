"""规则定内容、大模型查了再说（agent/talk_agent.py）：该说的一个不少，没根据的不许多，世界只认标签。"""

from __future__ import annotations

import json

import pytest

import talk_agent

NAMES = ["Milo", "Vera", "Inn", "Mill"]


def _wrong(content, said, ground="", **k):
    return talk_agent.problems(content, said, NAMES, {}, ground, **k)


def test_what_is_settled_may_not_be_lost_and_nothing_made_up():
    content = "Milo has it. That is 5 cash."
    assert not _wrong(content, "Ah, Milo has it, I think... 5 cash, mind.")
    assert "Milo" in _wrong(content, "He has it. 5 cash.")
    assert "5" in _wrong(content, "Milo has it.")
    assert "Vera" in _wrong(content, "Milo has it, or Vera. 5 cash.")
    assert "7" in _wrong(content, "Milo has it. 5 cash, no, 7.")
    assert not _wrong(content, "Milo has it, Vera told me at the Inn. 5 cash.", "Vera: I was at the Inn")  # 查到过、听到过的可以带上
    assert not _wrong("Hello, Milo.", "Morning!", idle=True)
    assert _wrong("x", "") == "it was empty"
    assert not _wrong("Milo broke the door with Vera.", "I broke it, and you saw me.", me="Milo", other="Vera")
    assert "say I" in _wrong("Milo broke the door.", "Milo broke the door, he did.", me="Milo")
    assert "read the notes" in _wrong("Milo was at the Mill at 5 o'clock sharp.", "Milo was at the Mill at 5 o'clock sharp.")


@pytest.fixture
def star(world):
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world("lab_star_room"), clear=True)
    return world


@pytest.fixture
def model(monkeypatch):
    """假模型：say 是它的回答（一次一句，用完重复最后一句）；asked 是它收到的提示词。"""
    import llm_router

    class Model:
        say, asked = ["hm"], []

        def __call__(self, prompt, **_k):
            self.asked.append(prompt)
            return json.dumps({"text": self.say.pop(0) if len(self.say) > 1 else self.say[0]})

    m = Model()
    m.asked = []
    monkeypatch.setattr(llm_router, "invoke_primary", m)
    return m


def _speak(world, content, act="tell"):
    lines, _ = talk_agent.speak(world, [{"speaker": "Pell", "text": content}], [{"act": act, "by": "Pell"}], "Pell", "Nora", "Quay")
    return lines[0]["text"]


def test_the_rules_content_leads_the_prompt_and_a_bad_line_is_said_again(star, model):
    content = "Milo was at the Mill. I saw it 2 hours ago."
    model.say = ["No idea.", "Milo? At the Mill, 2 hours ago."]
    assert _speak(star, content) == "Milo? At the Mill, 2 hours ago."
    assert content in model.asked[0] and "main thing" in model.asked[0]
    assert "left out" in model.asked[1]


def test_a_model_that_will_not_say_it_leaves_the_plain_line(star, model):
    model.say = ["No idea."]
    assert _speak(star, "Milo was at the Mill.") == "Milo was at the Mill."


def test_small_talk_is_free(star, model):
    model.say = ["Cold one today, eh?"]
    assert _speak(star, "Hello, Nora.", act="greet") == "Cold one today, eh?"
    assert "nothing in particular" in model.asked[0]


def test_it_looks_things_up_but_hands_nothing_over(star, monkeypatch):
    import npc_tools

    seen = []
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "talk")
    monkeypatch.setattr(npc_tools, "run_tool_loop", lambda prompt, box, **k: seen.append(sorted(box.tools)) or npc_tools.ToolRun(
        final='{"text": "Milo was at the Mill."}', calls=[{"tool": "look_around", "args": {}, "result": {"ok": True}}]))
    lines, calls = talk_agent.speak(star, [{"speaker": "Pell", "text": "Milo was at the Mill."}], [{"act": "tell", "by": "Pell"}],
                                    "Nora", "Pell", "Quay", player_message="Where is Milo?")
    assert lines[0]["text"] == "Milo was at the Mill." and calls
    assert "recent_history" in seen[0] and not any(t.startswith(("give_", "do_")) for t in seen[0])


def test_a_time_may_be_said_the_way_people_do(world):
    """真模型跑出来的：「下午4点前」被当成漏了 16:00，中文里就只好摆标签。"""
    import when
    from routine import sim_time_of

    now = sim_time_of(1, 10)
    m = {"act": "agree", "booked": when.by_time(sim_time_of(1, 16), now)}
    time = when.say(m["booked"])
    k = dict(time=time, same_time=talk_agent._same_time(world, m, "Milo", "Vera", now), me="Milo", other="Vera")
    content = f"All right, I will do it {time}."
    for said in ("行，下午4点前给你弄好。", "Sure, before 4 this afternoon.", f"Sure, {time}."):
        assert not _wrong(content, said, **k), said
    assert "time" in _wrong(content, "行，下午5点前给你弄好。", **k)
    assert "time" in _wrong(content, "Sure, I'll do it.", **k)
    assert "7" in _wrong(content, "行，下午4点前给你7份。", **k)


def test_a_second_time_that_does_not_fit_is_caught():
    from routine import sim_time_of

    m = {"booked": {"when": {"k": "after", "of": {"k": "shift", "who": "Lin", "day": 1}}, "win": [sim_time_of(1, 11), sim_time_of(1, 14)]}}
    odd = talk_agent._other_time(m, sim_time_of(1, 10))
    assert odd("All right, after my shift today at 16:00.") and not odd("After my shift today at 12:00.") and not odd("After my shift.")


def _meet(world, monkeypatch, **k):
    """Pell（口癖 nya）跟 Nora 互相打个招呼。"""
    import talk_tags

    world.run_query("MATCH (p:Person {name: 'Pell'}) SET p.verbal_tic = 'nya'")
    monkeypatch.setattr(talk_tags, "compose", lambda *a, **_k: [{"act": "greet", "by": "Pell", "to": "Nora"},
                                                                {"act": "greet", "by": "Nora", "to": "Pell", "back": True}])
    return [x["text"] for x in talk_tags.dialogue(world, "Pell", "Nora", "Quay", **k)["lines"]]


@pytest.mark.parametrize("guided", [True, False])
def test_a_verbal_tic_ends_the_line(star, model, monkeypatch, guided):
    model.say = ["Cold one today!"]
    pell, nora = _meet(star, monkeypatch, use_llm=True, guided=guided)
    assert pell.endswith(", nya!" if guided else ", nya.") and "nya" not in nora
    if guided:
        assert "Verbal tic" in model.asked[0] and "Verbal tic" not in model.asked[1]


def test_bare_tags_carry_no_verbal_tic(star, monkeypatch):
    assert not any("nya" in t for t in _meet(star, monkeypatch, raw=True))


def test_a_line_left_as_tags_in_another_language_carries_no_tic(star, model, monkeypatch):
    import game_lang

    monkeypatch.setattr(game_lang, "current", lambda: "zh")
    model.say = [""]
    assert not any("nya" in t for t in _meet(star, monkeypatch, use_llm=True, guided=True))
    model.say = ["今天真冷！"]
    assert _meet(star, monkeypatch, use_llm=True, guided=True)[0] == "今天真冷nya！"
