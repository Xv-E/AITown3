"""任务线监听器：听事件总线上的任何事（玩家 / NPC / 时辰 / 消息 / 任务进度），成立就说一句、改世界、
接下任务线或提醒某个 NPC。规划器能编译的监听器也算玩家能做的事，阶段要的标记可以由它给。"""

from __future__ import annotations

import copy
import json

import pytest

from quest import trail
from quest.listeners import ListenerMemory, evaluate, run
from quest.spec import _listener, validate
from quest.verify import verify
from test_quest import GOOD, KNOWN, _camp, _patch


@pytest.fixture(autouse=True)
def fresh_trail():
    trail.clear()
    yield
    trail.clear()


# ---------- 事件总线 ----------

# ---------- 写法与校验 ----------

FOOTSTEPS = {"id": "Footsteps", "active": "dormant",
             "sequence": [{"event": "enter", "who": "@player", "what": "Forest"},
                          {"event": "enter", "who": "@player", "what": "Camp"},
                          {"event": "enter", "who": "@player", "what": "Forest"}],
             "within_hours": 2, "at": "night",
             "then": {"say": "Footsteps echo yours.", "start": True}}
KNOCKING = {"id": "Knocking", "active": "stage:s2", "on": {"event": "enter", "who": "@player", "what": "OldMine"},
            "then": {"say": "Three knocks.", "effects": [{"op": "set_prop", "entity": "OldMine", "prop": "knocked",
                                                           "value": True}]}}
GOSSIP = {"id": "Gossip", "active": "active", "on": {"event": "enter", "who": "Hollis", "what": "Camp"},
          "then": {"nudge": {"who": "Mara", "text": "Hollis came to camp. Tell @player."}}}


@pytest.mark.parametrize("change, needle", [
    ({"active": "someday"}, "active is dormant"),
    ({"active": "active"}, "must listen while it is dormant"),
    ({"sequence": [{"event": "teleport", "what": "Forest"}]}, "event is one of"),
    ({"sequence": [{"event": "enter", "who": "Ghost", "what": "Forest"}]}, "who is @player"),
    ({"sequence": [{"event": "enter", "what": "Moon"}]}, "is not a region"),
    ({"at": "teatime"}, "at 'teatime'"),
    ({"then": {}}, "then needs"),
    ({"then": {"nudge": {"who": "Traveler", "text": "x"}}}, "nudge is"),
    ({"count": 99}, "count is 1-10"),
])
def test_bad_listeners_are_explained(change, needle):
    problems = validate(_patch(listeners=[{**FOOTSTEPS, **change}]), KNOWN)
    assert any(needle in x for x in problems), problems


# ---------- 规划器 ----------

def test_a_listener_can_be_the_way_in():
    assert verify(_camp(), _patch(listeners=[FOOTSTEPS]), "Traveler").ok
    # 只等 NPC 做事：规划器证明不了，不拦
    waits = {**GOSSIP, "id": "Arrival", "active": "dormant", "then": {"start": True}}
    assert verify(_camp(), _patch(listeners=[waits]), "Traveler").ok


# ---------- 运行时 ----------

class QuestWorld:
    def __init__(self):
        self.saved = {}

    def run_query(self, cypher, **p):
        if "listener_state" in cypher:
            self.saved[p["n"]] = json.loads(p["s"])
            return []
        if "RETURN l.name AS loc" in cypher:
            return [{"loc": "Forest"}]
        raise AssertionError(cypher)


def _quest(listeners, state="dormant"):
    return {"name": "TheOldMine", "state": state, "current": 0, "stages": copy.deepcopy(GOOD["stages"]),
            "listeners": json.dumps(listeners), "listener_state": None, "start": {}}


def _run(world, q, now, hour=23.0, started=None, said=None, nudged=None, memory=None):
    return run(world, [q], player="Traveler", now=now, hour=hour, memory=memory or ListenerMemory(),
               announce=(said if said is not None else []).append,
               nudge=lambda who, kind, text, pr: (nudged if nudged is not None else []).append((who, text)) or True,
               start_quest=lambda quest, how, here: (started if started is not None else []).append(how) or
               {"quest": quest["name"], "started": True, "how": how})


def test_pacing_at_night_starts_the_questline_once():
    world, q, mem, said, started = QuestWorld(), _quest([FOOTSTEPS]), ListenerMemory(), [], []
    _run(world, q, 0.0, memory=mem, said=said, started=started)  # 开始听
    for t, where in ((1, "Forest"), (2, "Camp")):
        trail.note("Traveler", "enter", where, at=t)
    assert _run(world, q, 3.0, memory=mem, said=said, started=started) == []
    trail.note("Traveler", "enter", "Forest", at=4)
    assert _run(world, q, 4.0, hour=14.0, memory=mem, said=said, started=started) == [], "not at night"
    done = _run(world, q, 5.0, memory=mem, said=said, started=started)
    assert done and said == ["Footsteps echo yours."] and started
    assert world.saved["TheOldMine"]["Footsteps"]["n"] == 1


def test_repeating_listeners_need_new_events_and_respect_the_cooldown():
    knock = {**KNOCKING, "active": "active", "cooldown_hours": 1, "then": {"say": "Knock."}}
    world, q, mem, said = QuestWorld(), _quest([knock], state="active"), ListenerMemory(), []
    _run(world, q, 0.0, memory=mem, said=said)
    trail.note("Traveler", "enter", "OldMine", at=1)
    _run(world, q, 1.0, memory=mem, said=said)
    q["listener_state"] = json.dumps(world.saved["TheOldMine"])
    _run(world, q, 2.0, memory=mem, said=said)
    assert said == ["Knock."], "the same visit doesn't knock twice"
    trail.note("Traveler", "enter", "OldMine", at=3)
    _run(world, q, 3.0, memory=mem, said=said)
    assert said == ["Knock."], "still cooling down"
    from routine import DAY_LENGTH_SECONDS

    later = 3.0 + DAY_LENGTH_SECONDS  # 冷却过了，但那次进门已经过去了：要再进一次
    trail.note("Traveler", "enter", "OldMine", at=later)
    _run(world, q, later, memory=mem, said=said)
    assert said == ["Knock.", "Knock."]


def test_condition_only_listeners_fire_on_the_rising_edge():
    ls = _listener({"id": "WellDry", "when": [{"op": "prop_lte", "entity": "OldWell", "prop": "water", "value": 10}],
                    "then": {"say": "The well is dry."}})
    state = {"dry": False}
    check = lambda conds, ctx: state["dry"]  # noqa: E731
    assert evaluate(ls, [], player="Traveler", hour=None, check=check) is None
    state["dry"] = True
    assert evaluate(ls, [], player="Traveler", hour=None, check=check) is not None


def test_what_the_omen_or_a_starting_listener_sets_counts_for_stage_one():
    stages = copy.deepcopy(GOOD["stages"])
    stages[0]["complete_when"] = stages[0]["complete_when"] + [
        {"op": "prop_eq", "entity": "Strongbox", "prop": "cracked", "value": True}]
    crack = [{"op": "set_prop", "entity": "Strongbox", "prop": "cracked", "value": True}]
    by_omen = _patch(stages=stages, start={"visit": ["OldMine"], "omen": {"text": "A crack!", "effects": crack}})
    assert verify(_camp(), by_omen, "Traveler").ok
    by_listener = _patch(stages=stages, listeners=[{**FOOTSTEPS, "then": {"start": True, "effects": crack}}])
    assert verify(_camp(), by_listener, "Traveler").ok
    nothing = _patch(stages=stages, start={"visit": ["OldMine"]})
    result = verify(_camp(), nothing, "Traveler")
    assert not result.ok and result.failed_stage == 1 and "nothing in the questline ever makes that true" in result.reason


# ---------- 两段式起草 ----------

def _digest():
    from test_quest import _digest as d

    return d()


def _author(answers, **kw):
    from quest.author import author_questline

    answers, prompts = iter(answers), []

    def llm(system, prompt):
        prompts.append(prompt)
        return next(answers)

    result = author_questline(_digest(), "", llm=llm, verify_fn=lambda p: verify(_camp(), p, "Traveler"), **kw)
    return result, prompts


def test_if_it_never_comes_alive_the_questline_still_starts_plainly():
    junk = json.dumps({"start": {"visit": ["Camp"]}})  # 每次都一开局就成立
    result, _ = _author([json.dumps(GOOD), junk, junk, junk])
    assert result.ok and result.patch.start.visit == ["OldMine"] and result.patch.listeners == []
    assert any("starts plainly" in f for f in result.fixes)


# ---------- 自动修掉的笔误 ----------
