"""一句台词用到的语料（agent/sources.py）。不连 Neo4j。"""

from types import SimpleNamespace

import sources
from game_loop import GameLoop
from npc_knowledge import Clue, NpcKnowledge


class _World:
    def run_query(self, _q, **kw):
        return [{"n": "KeyInMill", "s": "told:Bo"}] if "KeyInMill" in kw.get("names", []) else []


KEY = Clue("fact", "KeyInMill", "The iron key hangs on a hook in the mill.")
WELL = Clue("rumor", "OldWell", "Somebody saw lights near the old well.")
DEBT = Clue("fact", "Debt", "Marta owes the guild two hundred coins.")


def _said(text, told=(), shown=None, **kw):
    line = {"speaker": "Marta", "text": text}
    kb = NpcKnowledge("Marta", facts=[KEY, DEBT], rumors=[WELL])
    shown = "\n".join(c.text for c in (KEY, DEBT, WELL)) if shown is None else shown
    sources.attach_free(_World(), "Marta", line, knowledge=kb, shown=shown, told=told, **kw)
    return line


def test_what_was_said_comes_first_then_what_was_at_hand():
    line = _said("钥匙在磨坊的钩子上。", told=["KeyInMill"], memories=["You met Bo."])
    assert [(s["kind"], s["used"], s["from"]) for s in line["sources"]] == [
        ("fact", True, "Bo"), ("fact", False, ""), ("rumor", False, ""), ("memory", False, "")]


def test_a_fact_said_in_its_own_words_counts_without_the_model_saying_so():
    line = _said("Fine. Marta owes the guild two hundred coins.")
    assert line["sources"][0]["text"] == DEBT.text and line["sources"][0]["used"]


def test_what_the_prompt_had_no_room_for_is_not_a_source():
    assert "sources" not in _said("Hello.", shown="")


def test_lookups_count_but_deeds_and_errors_do_not():
    line = _said("Hm.", shown="", calls=[
        {"tool": "where_is", "result": {"answer": "At the mill.", "ok": True}},
        {"tool": "search_memory", "result": {"memories": [], "note": "nothing remembered", "ok": True}},
        {"tool": "give_item", "result": {"ok": True, "gave": "Bread"}},
        {"tool": "check_bag", "result": {"ok": False, "error": "no"}}])
    assert [s["text"] for s in line["sources"]] == ["where is: At the mill."]


def test_tags_go_to_the_line_they_were_merged_into():
    tags = [{"act": "greet", "by": "Bo", "to": "Marta"},
            {"act": "tell", "by": "Marta", "to": "Bo", "about": "KeyInMill", "label": "Fact", "text": KEY.text,
             "mentions": ["Item:Iron_Key", "Location:Mill"]},
            {"act": "answer", "tips": [], "by": "Marta", "to": "Bo", "about": "Debt"}]
    lines = [{"speaker": "Bo", "text": "Hi"}, {"speaker": "Marta", "text": "..."}]
    sources.attach_tags(_World(), lines, tags, 0.0, calls=[{"tool": "where_is", "result": {"answer": "At the mill."}}])
    assert "sources" not in lines[0] and "topic" not in lines[0]
    assert lines[1]["topic"] == "Iron Key, Mill, Debt"
    assert [(s["kind"], s["from"]) for s in lines[1]["sources"]] == [("fact", "Bo"), ("answer", ""), ("lookup", "")]


def test_the_model_names_the_topic():
    from dialogue_service import _parse_dialogue_payload

    got = _parse_dialogue_payload('{"lines":[{"speaker":"Marta","text":"在磨坊。"}],"topic":" 铁钥匙 "}', "You", "Marta")
    assert got["topic"] == "铁钥匙"
    assert _said("在磨坊。", topic=got["topic"])["topic"] == "铁钥匙"


def test_the_chat_log_keeps_them():
    loop = SimpleNamespace(conversations=[], chat_logs={}, sim_time=0.0, hooks=[], verbose=False)
    GameLoop.record_conversation(loop, "You", "Marta", "Diner", [{"speaker": "You", "text": "Hi"}, _said("Hello.")])
    first, second = GameLoop.chat_log(loop, "You", "Marta")[0]["lines"]
    assert first == {"speaker": "You", "text": "Hi"}
    assert second["sources"]
