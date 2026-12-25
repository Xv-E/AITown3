"""谁拿主意：一个开关，三档，跑着也能换（agent/decision_mode.py）。"""

import pytest

import decision_mode as dm


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv("AITOWN3_FREE_TALK", raising=False)


def test_the_way_people_talk_follows_who_decides(monkeypatch):
    assert [dm.talk_style(m) for m in dm.MODES] == ["tags", "reworded", "free"]
    monkeypatch.setenv("AITOWN3_FREE_TALK", "0")
    assert [dm.talk_style(m) for m in dm.MODES] == ["tags", "reworded", "reworded"]
    monkeypatch.setenv("AITOWN3_FREE_TALK", "1")
    assert {dm.talk_style(m) for m in dm.MODES} == {"free"}


def test_a_request_names_the_mode_or_uses_the_old_flag():
    assert dm.parse("", use_llm=True) == "llm" and dm.parse(None) == "rules" and dm.parse("Voice") == "voice"
    with pytest.raises(ValueError):
        dm.parse("magic")


def test_the_loop_can_be_switched_while_it_runs():
    from game_loop import GameLoop

    loop = GameLoop.__new__(GameLoop)
    for mode, by_rules, triggers in (("rules", True, False), ("llm", False, True), ("voice", True, False)):
        loop.mode = mode
        assert (loop.mode, loop.force_mock, loop.trigger_driven) == (mode, by_rules, triggers)


@pytest.mark.parametrize("mode, by_tags, reworded", [("rules", True, False), ("voice", True, True), ("llm", False, False)])
def test_who_writes_the_lines(monkeypatch, mode, by_tags, reworded):
    import dialogue_service as ds
    import llm_service
    import talk_tags

    seen = []
    monkeypatch.setattr(llm_service, "get_llm_status", lambda: {"available": True})
    monkeypatch.setattr(talk_tags, "dialogue", lambda *a, use_llm, **k: seen.append(use_llm) or
                        {"lines": [], "source": "tags"})
    monkeypatch.setattr(ds, "_llm_speaker_utterance", lambda *a, **k: ("Hi", {}))
    monkeypatch.setattr(ds, "load_npc_knowledge", lambda *a, **k: {})
    monkeypatch.setattr(ds, "_llm_dialogue", lambda *a, **k: {"lines": [{"speaker": "B", "text": "Yo"}], "source": "llm"})
    monkeypatch.setattr(ds, "_cant_keep", lambda *a, **k: "")
    out = ds.generate_talk_dialogue(object(), "A", "B", "Inn", force_mock=mode == "rules", talk=dm.talk_style(mode),
                                    apply_trust=False)
    assert (out["source"] == "tags") == by_tags
    assert seen == ([reworded] if by_tags else [])
