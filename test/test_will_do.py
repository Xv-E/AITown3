"""对话里答应替人做一件事（will_do）：不只是递一样东西，去哪、读什么、照料什么都能答应，
记成待办（task），做成那个动作就核销；不会自己过期，放不放弃由大模型定。前面几组不连 Neo4j，最后一组在真的库上跑。"""

from __future__ import annotations

import json

import pytest

from fake_contracts import contract_query, contracts_of  # noqa: F401


class Town:
    """够 todos 用的假世界：人身上的 todos、有哪些地方 / 东西、谁站在哪、手上有什么。"""

    def __init__(self):
        self.props = {}
        self.entities = {"Location": ["Cabin", "Ford", "OldRuin"],
                         "Item": ["TornLetter", "Cookbook", "SealedLetter"],
                         "Person": ["Ada", "Keeper"]}
        self.near = {"Ada": ["TornLetter"]}  # 在她身上或者就在她站的地方

    def list_entities(self, label):
        return list(self.entities.get(label, []))

    def run_query(self, q, **k):
        got = contract_query(self, q, k)
        if got is not None:
            return got
        if "RETURN p.todos AS v" in q:
            return [{"v": self.props.get(k["n"])}]
        if "SET p.todos = $v" in q:
            self.props[k["n"]] = k["v"]
            return []
        if "HAS_ITEM" in q and "i.name IN $names" in q:
            return [{"name": n} for n in k["names"] if n in self.near.get(k["who"], [])]
        return []


@pytest.fixture
def town():
    return Town()


# 一个"读"动作（现在的内容包里没有，写在这里试机制）：点名一样东西
READ = {"name": "read", "description": "Read something written lying here or in your hands",
        "params": [{"name": "c", "type": "Person", "source": "self"}, {"name": "b", "type": "Item", "source": ""},
                   {"name": "l", "type": "Location", "source": "here"}],
        "effects": [{"op": "set_prop", "entity": "@b", "label": "Item", "prop": "read", "value": True}]}


@pytest.fixture(autouse=True)
def can_read(monkeypatch):
    import content
    from data_action import DataAction
    from registry import get_registry

    monkeypatch.setitem(content.use_packs(["diner"]).actions, "read", READ)
    monkeypatch.setitem(get_registry()._actions, "read", DataAction(READ))


# ---------- 回话里怎么写 ----------

def test_will_do_list_reads_objects_and_short_phrases():
    from dialogue_service import _parse_heart_extras, will_do_list

    got = will_do_list([{"do": "Read", "what": "the letter"}, "go old ruin", {"do": "read", "what": "the letter"},
                        {"do": "", "what": "x"}, 42])
    assert got == [{"do": "read", "what": "the letter"}, {"do": "go", "what": "old ruin"}]
    assert will_do_list("") == [] and will_do_list(None) == []
    assert _parse_heart_extras({"will_do": [{"do": "go", "what": "ford"}]})["will_do"] == [{"do": "go", "what": "ford"}]
    assert "will_do" not in _parse_heart_extras({"will_do": []})


def test_prompt_lists_what_can_be_promised():
    from dialogue_service import will_do_note

    note = will_do_note()
    assert "go <place>" in note and "read <item>" in note
    assert "buy <item> <person>" not in note  # 要点名两样的不在这里答应


# ---------- 说的话对到决策目标 ----------

def test_task_goal_finds_places_and_things(town):
    import todos

    assert todos.task_goal(town, "Ada", "go", "the old ruin")[0] == {"goal": "Go to location", "target_entity": "OldRuin"}
    assert todos.task_goal(town, "Ada", "visit", "ford")[0]["target_entity"] == "Ford"
    goal, said = todos.task_goal(town, "Ada", "read", "the letter")
    assert goal == {"goal": "Perform action", "target_entity": "read", "args": ["TornLetter"]}  # 两封信：手边那封
    assert said == "read TornLetter"
    assert todos.task_goal(town, "Ada", "read", "cookbooks")[0]["args"] == ["Cookbook"]


def test_task_goal_refuses_what_is_not_there(town):
    import todos

    assert todos.task_goal(town, "Ada", "go", "the moon")[0] is None
    assert todos.task_goal(town, "Ada", "read", "the map")[0] is None
    assert todos.task_goal(town, "Ada", "juggle", "balls")[0] is None
    town.near = {}
    assert todos.task_goal(town, "Ada", "read", "letter")[0] is None  # 两封信都不在手边：说不准是哪封


# ---------- 待办：记、核销、放下 ----------

def test_task_is_kept_once_and_shown_in_the_list(town):
    import todos

    goal = {"goal": "Perform action", "target_entity": "read", "args": ["TornLetter"]}
    assert todos.add_task(town, "Ada", "Keeper", goal, now=0, text_="read TornLetter")
    assert todos.add_task(town, "Ada", "Keeper", dict(goal), now=1) is None  # 同一件事不记两遍
    assert todos.add_task(town, "Ada", "Ada", goal, now=0) is None
    assert todos.lines(town, "Ada") == ["1. Read TornLetter for Keeper (you promised Keeper)"]
    assert todos.pick(town, "Ada", ["1"])["target_entity"] == "read"
    [c] = todos.candidates(town, "Ada")
    assert c["goal"] == "Perform action" and c["args"] == ["TornLetter"]


def test_doing_it_ticks_it_off(town):
    import todos

    todos.add_task(town, "Ada", "Keeper", {"goal": "Go to location", "target_entity": "OldRuin"}, now=0,
                   text_="go to OldRuin")
    todos.add_task(town, "Ada", "Keeper", {"goal": "Perform action", "target_entity": "read", "args": ["TornLetter"]},
                   now=0, text_="read TornLetter")
    assert todos.on_action(town, "Ada", "move", ["Ada", "OldRuin", "Ford"], capability="travel") == []  # 离开不算
    assert todos.on_action(town, "Ada", "read", ["Ada", "Cookbook", "Cabin"]) == []  # 读错了东西
    [done] = todos.on_action(town, "Ada", "move", ["Ada", "Ford", "OldRuin"], capability="travel")
    assert done["goal"]["target_entity"] == "OldRuin"
    assert [c["goal"] for c in todos.candidates(town, "Ada")] == ["Perform action"]  # 办成的不再当候选
    todos.on_action(town, "Ada", "read", ["Ada", "TornLetter", "Cabin"])
    finished = todos.review(town, "Ada")
    assert len(finished) == 2 and todos.load(town, "Ada") == []
    assert todos.memory_note(finished[0], done=True) == "I did what I told Keeper I would: go to OldRuin."


def test_undone_task_stays_until_she_drops_it(town):
    import todos

    todos.add_task(town, "Ada", "Keeper", {"goal": "Go to location", "target_entity": "Ford"}, now=0, text_="go to Ford")
    assert todos.review(town, "Ada") == [] and len(todos.load(town, "Ada")) == 1  # 过多久都还在
    t, _ = todos.drop(town, "Ada", ["1"])
    assert todos.load(town, "Ada") == []
    assert todos.memory_note(t, done=False, why="the ford is flooded") == \
        "I gave up on what I told Keeper I would do: go to Ford, because the ford is flooded."


def test_old_promise_todos_still_work_next_to_tasks(town):
    import todos

    town.props["Ada"] = json.dumps([{"for": "Keeper", "kind": "water", "what": "water", "since": 0}])
    todos.add_task(town, "Ada", "Keeper", {"goal": "Go to location", "target_entity": "Ford"}, now=0)
    assert len(todos.load(town, "Ada")) == 2
    assert todos.memory_note(todos.load(town, "Ada")[0], done=True) == "I got Keeper the water I said I would."


def test_keep_will_do_records_tasks_and_memories(town):
    import dialogue_service as ds
    import todos

    class Memory:
        def __init__(self):
            self.notes = []

        def add(self, owner, text, **k):
            self.notes.append((owner, text))

    mem = Memory()
    dialogue = {"will_do": [{"do": "read", "what": "the letter"}, {"do": "go", "what": "the moon"}]}
    ds._keep_will_do(town, mem, dialogue, "Keeper", "Ada", "Cabin")
    assert dialogue["will_do_kept"] == ["read TornLetter"]
    assert [t["goal"]["args"] for t in todos.load(town, "Ada")] == [["TornLetter"]]
    assert ("Ada", "I told Keeper at Cabin I would read TornLetter.") in mem.notes
    assert ("Keeper", "Ada told me at Cabin they would read TornLetter.") in mem.notes


# ---------- 几件事一件接一件（分步委托）----------

def test_deeds_said_one_after_another_are_steps_and_telling_back_is_one(town):
    """「去读那封信，回来告诉我写了什么」：两步，第 2 步等第 1 步办成；告诉他 = 去找他聊，说到了才算办成。"""
    import dialogue_service as ds
    import todos

    dialogue = {"will_do": [{"do": "read", "what": "the letter"},
                            {"do": "tell", "what": "you", "about": "what the letter says"}]}
    ds._keep_will_do(town, None, dialogue, "Keeper", "Ada", "Cabin")
    read, tell = todos.load(town, "Ada")
    assert read["goal"] == {"goal": "Perform action", "target_entity": "read", "args": ["TornLetter"]}
    assert tell["goal"] == {"goal": "Gain information", "target_entity": "Keeper", "topic": "what the letter says"}
    assert todos.text(tell) == "tell Keeper what the letter says"
    assert not read.get("waiting") and tell["waiting"].startswith("first ")
    assert [c["goal"] for c in todos.candidates(town, "Ada")] == ["Perform action"]  # 第 2 步还选不了
    assert "not yet (first " in todos.owed_lines(town, "Keeper")[1]  # 请她办事的人看得到在等哪一步

    todos.on_action(town, "Ada", "read", ["Ada", "TornLetter", "Cabin"])
    for t in todos.review(town, "Ada"):
        todos.settle(town, "Ada", t, "kept")  # 了结第 1 步：轮到第 2 步
    [tell] = todos.load(town, "Ada")
    assert not tell.get("waiting") and todos.candidates(town, "Ada")[0]["topic"] == "what the letter says"
    assert todos.on_action(town, "Ada", "talk", ["Ada", "Keeper", "Cabin"]) == []  # 聊过不算，说到了才算
    assert todos.on_talked(town, "Ada", "Keeper") and todos.review(town, "Ada")


def test_tell_needs_someone_to_tell(town):
    import todos

    assert todos.task_goal(town, "Ada", "tell", "you", for_whom="Keeper")[0]["target_entity"] == "Keeper"
    assert todos.task_goal(town, "Ada", "tell", "Keeper", about="the ruin")[1] == "tell Keeper about the ruin"
    assert todos.task_goal(town, "Ada", "tell", "the moon")[0] is None
    assert todos.task_goal(town, "Ada", "tell", "me")[0] is None  # 没说告诉谁、也不知道是谁托的


def test_the_reply_prompt_asks_for_the_deeds_in_order():
    from dialogue_service import will_do_list, will_do_note

    note = will_do_note()
    assert "in the order they said them" in note and '"do":"tell"' in note and "tell <person>" in note
    got = will_do_list([{"do": "read", "what": "letter"}, {"do": "tell", "what": "Bea", "about": "what it says"}])
    assert got[1] == {"do": "tell", "what": "Bea", "about": "what it says"}


def test_quest_panel_shows_each_step_and_how_far_it_got(town):
    """任务面板：Keeper（玩家）托 Ada 读信再回来说——两步，第 1 步在办、第 2 步等着；办完第 1 步就轮到第 2 步。"""
    import dialogue_service as ds
    import quests
    import todos

    ds._keep_will_do(town, None, {"will_do": [{"do": "read", "what": "the letter"},
                                              {"do": "tell", "what": "you", "about": "what the letter says"}]},
                     "Keeper", "Ada", "Cabin")
    [q] = quests.for_player(town, "Keeper")
    assert q["with"] == "Ada" and q["status"] == "open" and not q["mine"]
    assert [(s["n"], s["state"]) for s in q["steps"]] == [(1, "current"), (2, "waiting")]
    assert q["steps"][1]["waiting"] == q["steps"][0]["text"] and q["title"] == q["steps"][0]["text"]

    todos.on_action(town, "Ada", "read", ["Ada", "TornLetter", "Cabin"])
    for t in todos.review(town, "Ada"):
        todos.settle(town, "Ada", t, "kept")
    [q] = quests.for_player(town, "Keeper")
    assert [s["state"] for s in q["steps"]] == ["done", "current"]
    assert "Keeper" in q["title"]  # 现在在办的是"回来告诉 Keeper"
    assert quests.for_player(town, "Ada")[0]["mine"]  # 从 Ada 那边看：是她要办的
