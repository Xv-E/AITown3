"""NPC 台词：超长时不从单词中间切断；主动开口那句知道之前说过什么。不连 Neo4j。"""

import dialogue_service as ds
from dialogue_service import NPC_LINE_MAX, clip_line


def test_long_line_cut_at_sentence_end():
    text = "I found my old deed under the floor. " + "The river took everything I had " * 10
    out = clip_line(text, 60)
    assert out == "I found my old deed under the floor."


def test_long_line_without_sentence_end_cut_at_word():
    text = "Keeper the seed is trembling in my palm like it knows the river is waiting for " * 5
    out = clip_line(text, 100)
    assert len(out) <= 100
    assert out.endswith("…")
    body = out[:-1]
    assert text.startswith(body)
    assert text[len(body)] == " "  # 断在空格处，不是单词中间


def test_opening_line_sees_earlier_lines(monkeypatch):
    prompts = []

    def fake_llm(prompt):
        prompts.append(prompt)
        return '{"text":"' + "Morning, Keeper, the turnips came up " * 12 + '","mood":"glad"}', {"provider": "fake"}

    monkeypatch.setattr(ds, "_invoke_dialogue_primary", fake_llm)
    monkeypatch.setattr(ds, "_record_dialogue_trace", lambda **k: "t")
    monkeypatch.setattr(ds, "EARLIER_LINES", lambda speaker, listener: (
        ["Can you spare two turnip seeds?"] if (speaker, listener) == ("Ada", "Keeper") else []
    ))
    text, _ = ds._llm_speaker_utterance(None, "Ada", "Keeper", "Yard")
    assert "Earlier you already told Keeper" in prompts[0]
    assert "Can you spare two turnip seeds?" in prompts[0]
    assert len(text) <= NPC_LINE_MAX and not text.endswith(" ")


def test_verbal_tic_goes_before_the_final_punctuation():
    from dialogue_service import with_tic

    assert with_tic("炖菜好了！", "喵") == "炖菜好了喵！"
    assert with_tic("在下明白了", "是也") == "在下明白了是也"
    assert with_tic("Stew's ready!", "nya") == "Stew's ready, nya!"
    assert with_tic('Come in..."', "nya") == 'Come in, nya..."'


def test_verbal_tic_not_doubled_or_added_when_empty():
    from dialogue_service import with_tic

    assert with_tic("炖菜好了喵！", "喵") == "炖菜好了喵！"
    assert with_tic("Hello.", "") == "Hello."
    assert with_tic("", "喵") == ""


def test_the_line_said_when_the_model_fails_has_the_tic_too():
    from npc_knowledge import NpcKnowledge

    k = NpcKnowledge.__new__(NpcKnowledge)
    k.verbal_tic = "nya"
    out = ds._soft_npc_fallback(speaker_a="Ada", speaker_b="Mia", location="Yard", player_message="Hi", style="", knowledge=k)
    assert [x["text"].endswith(", nya.") for x in out["lines"]] == [False, True]
