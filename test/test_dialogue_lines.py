"""NPC 台词：超长时不从单词中间切断；主动开口那句知道之前说过什么。不连 Neo4j。"""

import dialogue_service as ds
from dialogue_service import NPC_LINE_MAX, clip_line


def test_short_line_untouched():
    assert clip_line("  Hello there.  ", 50) == "Hello there."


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


def test_saved_truncated_line_case():
    # 存档里真实被切断的那种长句：结果不能以半个单词结尾
    text = ("Keeper… the keyhole’s breath is slowing. If I don’t plant the seed before the next pulse, "
            "it’ll seal for good—just like the river took my farm, and just like I couldn’t save my deed. "
            "Please, help me hold it open.")
    out = clip_line(text, NPC_LINE_MAX)
    assert len(out) <= NPC_LINE_MAX
    assert out.endswith((".", "…", "!", "?"))


def test_reply_lines_are_clipped():
    raw = '{"lines":[{"speaker":"Ada","text":"' + "word " * 80 + '"}],"trust_delta":0}'
    parsed = ds._parse_dialogue_payload(raw, "Keeper", "Ada")
    line = parsed["lines"][0]["text"]
    assert len(line) <= NPC_LINE_MAX and line.endswith("…")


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


def test_verbal_tic_note_only_when_set():
    from dialogue_service import tic_note

    assert tic_note("") == ""
    assert '"喵"' in tic_note("喵")


def test_world_file_verbal_tic_reaches_the_person():
    from director.blueprint import EventBlueprint

    bp = EventBlueprint.from_dict({
        "locations": [{"name": "Camp"}],
        "persons": [{"name": "Mimi", "located_at": "Camp", "verbal_tic": " 喵 "}],
    }).normalized()
    assert bp.persons[0].verbal_tic == "喵"
