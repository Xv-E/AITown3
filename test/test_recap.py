"""「你最近做了什么」：日志归成一件件事；看过什么、答应过什么、聊过什么各有工具；约好的事在日程页上。"""

from __future__ import annotations

import json

import pytest

from routine import sim_time_of

MEET = "I said I'd meet Master at Kitchen at Day 1 13:00, 17 min ago (our deal: Mia will meet Master)"
VAULT = "the vault is the one place not seen yet"


def _e(kind, hour, action="", *args, goal="", why="", **more):
    out = {"kind": kind, "t": sim_time_of(1, hour), "text": f"{action}({', '.join(args)})", **more}
    if action:
        out.update(action=action, args=list(args))
    if why:
        out["why"] = why
    if goal:
        out["for_goal"] = {"goal": goal}
    return out


def _history():
    out = []
    for hour, step in ((11.5, ("move", "Mia", "Study", "Library")), (12, ("move", "Mia", "Library", "Bedroom")),
                       (12.2, ("take_out", "Mia", "VaultKey", "Drawer", "Bedroom")),
                       (12.5, ("move", "Mia", "Bedroom", "Vault")), (12.8, ("read", "Mia", "Letter", "Vault"))):
        out += [_e("start", hour - 0.1, *step, goal="Achieve", why=VAULT), _e("done", hour, *step, goal="Achieve", why=VAULT)]
        if hour == 12:  # 别人来搭话：不把这件事断成两截
            out.append(_e("done", 12.1, "talk", "Elsie", "Mia", "Bedroom", why="Elsie came over to talk"))
    out.append({"kind": "todo", "t": sim_time_of(1, 12.8), "text": "Done: Find out about Letter"})
    out.append({"kind": "tool", "t": sim_time_of(1, 12.9), "text": "Checked check_item(name=Letter)", "tool": "check_item"})
    out += [_e("start", 13.3, "move", "Mia", "Vault", "Kitchen", goal="Go to location", why=MEET),
            _e("done", 14, "move", "Mia", "Vault", "Kitchen", goal="Go to location", why=MEET)]
    return out


def test_the_log_becomes_one_line_per_thing_done():
    import recap

    assert recap.lines(_history(), "Mia") == [
        "Day 1 13:18–14:00: went to Kitchen, did nothing else there (why: I said I'd meet Master at Kitchen at Day 1 13:00)",
        "Day 1 12:06: talked with Elsie (why: Elsie came over to talk)",
        "Day 1 11:24–12:48: went to Bedroom; take out (VaultKey, Drawer); went to Vault; read (Letter)"
        f" — finished: Find out about Letter (why: {VAULT})",
    ]
    assert len(recap.lines(_history(), "Mia", chars=100)) == 1, "always the latest, older ones only if they fit"
    assert recap.lines([], "Mia") == []


class _Loop:
    def __init__(self, now=0.0, history=(), talks=()):
        self.sim_time, self.history, self.talks = now, list(history), list(talks)

    def get_agent_state(self, name):
        return self

    def chat_log(self, a, b):
        return self.talks


def test_the_tool_and_the_prompt_both_use_it():
    import dialogue_service as ds
    from npc_knowledge import NpcKnowledge
    from npc_tools import NpcToolbox

    loop = _Loop(history=_history())
    got = NpcToolbox(None, "Mia", loop=loop, partner="Master").call("recent_history", {"limit": 1})
    assert len(got["entries"]) == 3 and "Kitchen" in got["entries"][0]

    kb = NpcKnowledge(name="Mia")
    kb.lately = ["[Day 1 12:40] Saw at Vault: 1 letter.", "[Day 1 12:48] read(Mia, Letter, Vault) -> ok"]
    lately = ds._lately(loop, "Mia", kb)
    assert lately[0] == kb.lately[0] and "went to Kitchen" in lately[-1], "oldest first"
    assert not any("-> ok" in x for x in lately)
    assert ds._lately(None, "Mia", kb) == kb.lately


def test_what_came_of_a_step_is_kept():
    import recap

    assert recap.lines([_e("done", 9, "work", "Mia", message="sold 3 bowls")], "Mia") == ["Day 1 09:00: work: sold 3 bowls"]
    assert "couldn't: the door is locked" in recap.lines(
        [_e("failed", 9, "open", "Mia", "Door", message="the door is locked")], "Mia")[0]


def test_earlier_talks_word_for_word():
    from npc_tools import NpcToolbox

    talks = [{"clock": f"Day {i}", "location": "Study", "lines": [{"speaker": "Master", "text": f"hello {i}"}]} for i in (1, 2)]
    got = NpcToolbox(None, "Mia", loop=_Loop(talks=talks), partner="Master").call("past_talks", {})
    assert [t["said"] for t in got["talks"]] == [["Master: hello 2"], ["Master: hello 1"]]
    assert "haven't talked" in NpcToolbox(None, "Mia", loop=_Loop(), partner="Master").call("past_talks", {})["note"]


@pytest.fixture
def house(neo4j_world):
    import contracts
    import todos

    w = neo4j_world
    w.clear_all()
    w.run_query("""
        CREATE (k:Location {name: 'Kitchen'}), (v:Location {name: 'Vault'}), (k)-[:ADJACENT_TO]->(v),
               (:Person {name: 'Mia', hp: 100})-[:LOCATED_AT]->(k),
               (:Person {name: 'Master', hp: 100, is_player: true})-[:LOCATED_AT]->(k),
               (:Item {name: 'Ring1', item_kind: 'ring'})-[:LOCATED_AT]->(v)
    """)
    for day, status, extra in ((1, "done", {"arrived_t": sim_time_of(1, 13.98)}), (1, "open", {}), (3, "open", {})):
        at = sim_time_of(day, 13 if extra else 15)
        todo = {"type": "task", "for": "Master", "goal": {"goal": "Go to location", "target_entity": "Kitchen"},
                "text": "meet Master at Kitchen", "since": sim_time_of(1, 11) + day + len(extra), "win": [at, at],
                "when": {"k": "at", "day": day, "hour": 13 if extra else 15}, **extra}
        contracts.put(w, "Mia", todo, key=todos.key(todo), status=status)
    return w


def test_what_is_booked_is_on_the_schedule_page(house):
    from mind_view import routine_view

    slots = _slots(house, 15.5)
    assert [(s["hours"], s["day"], s["now"], s["notes"]) for s in slots] == [
        ("13:00-14:00", "", False, "promised Master, got there Day 1 13:58, done"),
        ("15:00-16:00", "", True, "promised Master"),
        ("15:00-16:00", "Day 3", False, "promised Master"),
    ]
    assert slots[0]["where"] == "Kitchen" and slots[0]["what"] == "meet Master at Kitchen"
    assert _slots(house, 17)[1]["notes"].endswith("overdue")
    assert routine_view(house, "Mia")["slots"] == [], "no clock: nothing to place it against"


def _slots(world, hour):
    from mind_view import _booked_slots

    return _booked_slots(world, "Mia", sim_time_of(1, hour))


def test_what_she_agreed_to_and_what_she_saw(house):
    import contracts
    from knowledge import learn
    from npc_tools import RESULT_CHARS, NpcToolbox

    box = NpcToolbox(house, "Mia", partner="Master", loop=_Loop(sim_time_of(1, 16)))
    got = box.call("check_schedule", {"person": "Master"})
    took = got["commissions_you_took"]
    assert len(took) == 3, "done, overdue and still ahead are all there"
    met = next(x for x in took if "done" in x)
    assert "booked at Day 1 13:00" in met and met.endswith("done, got there Day 1 13:58, 59 min LATE")
    assert any("Day 3 13:00" in x or "Day 3 15:00" in x for x in took)
    assert box.call("check_schedule", {"person": "Bo"})["commissions_you_took"] == ["none for Bo"]

    shift = {"type": "shift", "location": "Kitchen", "text": "work at Kitchen", "start_t": sim_time_of(1, 8),
             "end_t": sim_time_of(1, 10), "since": 0}
    contracts.put(house, "Mia", shift, key="shift|1", status="done")
    theirs = {"type": "task", "for": "Mia", "goal": {"goal": "Go to location", "target_entity": "Vault"},
              "text": "open the vault", "since": 5}
    contracts.put(house, "Master", theirs, key="x", status="open")
    got = box.call("check_schedule", {})
    assert "work at Kitchen" in got["past_shifts"][0] and got["past_shifts"][0].endswith("10:00 — done")
    assert got["promised_to_you"][0].startswith("Master: open the vault")
    assert len(json.dumps(got, ensure_ascii=False)) <= RESULT_CHARS, "nothing is cut off on the way to the model"

    assert "don't make it up" in box.call("what_i_know", {"topic": "the vault"})["note"]
    learn(house, "Mia", {"Ring1": ("Vault", None)})
    assert "Ring1" in box.call("what_i_know", {"topic": "Vault"})["known"][0]["text"]
    box.memory = _Memory()
    assert box.call("what_i_know", {"topic": "the vault"})["you_saw_at_Vault"][0].endswith("Saw at Vault: 1 letter.")


class _Memory:
    def search(self, who, query, top_k=8, where=None):
        return [{"text": "Saw at Vault: 1 letter."}, {"text": "Saw at Kitchen: 1 pot."}]


def test_what_was_looked_up_has_to_be_told():
    import dialogue_service as ds
    from npc_tools import record_lines

    calls = [{"tool": "check_schedule", "result": {"schedule": ["nothing booked"], "commissions_you_took": ["go to Vault — done", "meet at Kitchen — done, 60 min LATE"]}},
             {"tool": "what_i_know", "result": {"known": [{"text": "Ada did it"}], "you_saw_at_Vault": ["1 letter"]}},
             {"tool": "recent_history", "result": {"ok": False, "entries": ["x"]}}]
    assert record_lines(calls) == ["ahead: nothing booked", "you agreed to: go to Vault — done",
                                   "you agreed to: meet at Kitchen — done, 60 min LATE", "you saw: 1 letter"], "facts about others are not forced out"

    raw = json.dumps({"from": [{"r": "R2", "say": "密室我去过了"}, {"r": "R3", "say": "厨房等您那次迟到了一小时"}],
                      "lines": [{"speaker": "Mia", "text": "都办了喵"}]}, ensure_ascii=False)
    clauses = ds._from_record(raw, 4)
    assert clauses == ["密室我去过了", "厨房等您那次迟到了一小时"]
    assert ds._from_record('{"from":[{"r":"R9","say":"x"}],"lines":[]}', 4) is None
    assert ds._from_record('{"lines":[]}', 4) is None and ds._from_record('{"from":[],"lines":[]}', 4) == []

    assert ds._tell_all("都办了喵", clauses, 220) == "都办了喵。密室我去过了。厨房等您那次迟到了一小时。"
    said = "密室我去过了喵，厨房等您那次我迟到了一小时"
    assert ds._tell_all(said, clauses, 220) == said, "already told: not said twice"
    assert ds._tell_all("厨房已办妥", ["厨房已办妥", "密室已办妥"], 220) == "厨房已办妥。密室已办妥。", "shared words don't count"
    assert ds._tell_all("All done", ["I was an hour late"], 220) == "All done. I was an hour late."
    assert ds._tell_all("都办了喵", clauses, 12) == "都办了喵。密室我去过了。"


def test_code_picks_the_lines_that_must_be_told():
    from dialogue_service import must_tell

    did = [f"you did: Day 1 1{i}:00: went to P{i}, did nothing else there" for i in range(5, 0, -1)]
    did.append("you did: Day 1 09:00: read (Letter)")
    lines = did + ["ahead: nothing booked", "you agreed to: a — done", "you agreed to: b — still to do",
                   "promised to you: Bo: c", "you saw: 1 letter"]
    assert must_tell("orders", lines) == ["you agreed to: a — done", "you agreed to: b — still to do"]
    assert must_tell("plans", lines) == ["ahead: nothing booked", "you agreed to: b — still to do"]
    assert must_tell("saw", lines) == ["you saw: 1 letter"]
    assert must_tell("doings", lines) == did[:3] + did[-1:], "what she really did comes before mere walks"
    assert must_tell("one", lines) == []


def test_who_has_something_to_hide():
    from types import SimpleNamespace as N

    from dialogue_service import hides_something
    from director import load_world

    assert {p.name for p in load_world("manor").persons if hides_something(p)} == {"Lorn", "Clara"}
    assert not any(hides_something(p) for p in load_world("estate").persons) and not hides_something(N())


def test_the_answer_comes_from_the_record_or_stays_as_it_was(monkeypatch):
    import dialogue_service as ds
    import llm_router
    from types import SimpleNamespace as N

    run = N(calls=[{"tool": "check_schedule", "result": {"commissions_you_took": ["meet at Kitchen — done, 60 min LATE"]}}])
    agent = N(personality="calm", background="maid")

    def answer(*replies, run=run, **more):
        left = list(replies)
        monkeypatch.setattr(llm_router, "invoke_primary", lambda *a, **k: left.pop(0))
        return ds._from_her_record(None, run, me="Mia", other="Bo", asked="all done?", agent=agent, **more)

    good = '{"from":[{"r":"R1","say":"I was an hour late to the Kitchen"}],"text":"All done."}'
    assert answer("orders", good) == "All done. I was an hour late to the Kitchen."
    assert answer(good, kinds=["orders"]) == answer("orders", good), "said in the reply itself: no call to ask"
    assert answer(kinds=["none"]) == ""
    assert answer("none") == "", "not about her: one short call, the first reply stands"
    agent.background = "The doctor. He keeps this to himself and never admits it."
    assert answer("orders", good) == "", "what a profile says to hide is not forced out"
    agent.background = "maid"
    assert answer("orders", "garbage") == "" and answer("orders", '{"from":[],"text":""}') == ""
    assert answer(run=N(calls=[])) == "" and answer(run=None) == ""


def test_what_was_asked_is_read_from_the_reply():
    from dialogue_service import _asked_in

    def said(x):
        return _asked_in(json.dumps({"asked": x, "lines": []}))

    assert said("doings, plans") == said(["doings", "plans"]) == ["doings", "plans"]
    assert said("none") == ["none"] and said("none, one") == ["one"]
    assert said("<kinds>") == said("") == said("weather") == _asked_in("no json") == []


def test_two_questions_at_once(monkeypatch):
    import dialogue_service as ds
    import llm_router
    from types import SimpleNamespace as N

    seen = []
    monkeypatch.setattr(llm_router, "invoke_primary", lambda p, **k: seen.append(p) or "")
    run = N(calls=[{"tool": "check_schedule", "result": {"schedule": ["Day 2 09:00: shift"], "commissions_you_took": ["bread — done"]}},
                   {"tool": "recent_history", "result": {"entries": ["read (Letter)"]}}])
    for kinds in (["plans", "doings"], ["plans", "one"]):
        ds._from_her_record(None, run, me="Mia", other="Bo", asked="?", agent=N(personality="", background=""), kinds=kinds)
    assert "R1. ahead: Day 2 09:00: shift\nR2. you did: read (Letter)\n" in seen[0] and "Tell every one of R1 to R2." in seen[0]
    assert "Tell R1. And any other line" in seen[1]
    assert all("bread" in p for p in seen), "the rest is there too, in case the kind was wrong"
