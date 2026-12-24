"""决策里的内容动作：模型写 "Ring bell" + Counter1 时改成 Perform action ring_bell [Counter1]；
提示词列出能做的动作；规划器补上 here / self，东西在别处就先走过去。不连 Neo4j。"""

from __future__ import annotations

import pytest


BELL = {"name": "ring_bell", "category": "service", "description": "Ring the bell on the diner counter",
        "duration": 0.5,
        "params": [{"name": "c", "type": "Person", "source": "self"}, {"name": "k", "type": "Item", "source": "ground"},
                   {"name": "l", "type": "Location", "source": "here"}],
        "requires": [{"op": "person_at", "person": "@c", "location": "@l"},
                     {"op": "item_at", "entity": "@k", "location": "@l"}],
        "effects": [{"op": "set_prop", "entity": "@k", "label": "Item", "prop": "rung", "value": True}]}


@pytest.fixture
def diner():
    import content

    reg = content.use_packs(["diner"])
    reg.actions["ring_bell"] = BELL  # 一个点名地上东西的内容动作（测试用）
    yield reg
    reg.actions.pop("ring_bell", None)


def test_performable_actions_are_the_plain_content_actions(diner):
    from goal_terms import performable_actions

    acts = {a["name"]: a for a in performable_actions()}
    # 地上的 Item 是"那里的某件东西"，要点名；here 的 Location 才是自己补的地方
    assert acts["ring_bell"]["args"] == [("k", "Item")]
    assert acts["sleep"]["args"] == []
    # 走路、给、拿有自己的目标
    assert not {"move", "give", "pick_up", "attack"} & set(acts)


def test_goal_terms_list_the_actions(diner):
    from goal_terms import performable_actions_text

    text = performable_actions_text()
    assert 'target_entity="ring_bell", args=[<item>]: Ring the bell on the diner counter' in text
    assert 'target_entity="sleep":' in text


def test_an_action_verb_becomes_perform_action(diner):
    from goal_terms import normalize_goal

    order = ("Perform action", "ring_bell", ["Counter1"])
    assert normalize_goal("Ring bell", "Counter1") == order
    assert normalize_goal("Sleep", None) == ("Perform action", "sleep", [])
    assert normalize_goal("Perform action", "Counter1", [], "ring_bell") == order
    assert normalize_goal("Perform action", "ring_bell", ["Counter1"]) == order
    # 真正的目标、编不出来的照旧（后面回退到 Gain information）
    assert normalize_goal("Collect item", "Counter1") == ("Collect item", "Counter1", [])
    assert normalize_goal("Dance wildly", "Keeper") == ("Dance wildly", "Keeper", [])


def test_decider_turns_an_action_verb_into_a_plan_goal(diner):
    from multi_step_decider import MultiStepDecider

    syn = MultiStepDecider._parse_synthesis_result(None, {"final_goal": "Ring bell", "target_entity": "Counter1"})
    assert (syn.final_goal, syn.target_entity, syn.args) == ("Perform action", "ring_bell", ["Counter1"])
    syn = MultiStepDecider._parse_synthesis_result(None, {"final_goal": "Go to location", "target_entity": "Cottage",
                                                          "args": ["x"]})
    assert syn.args == []


class Lab:
    """Ada 在 Yard，柜台在 Diner。"""

    def __init__(self, counter_at="Diner"):
        self.counter_at = counter_at

    def run_query(self, q, **k):
        if "MATCH (p:Person {name: $n})-[:LOCATED_AT]" in q:
            return [{"loc": "Yard"}]
        if "MATCH (e:Item {name: $n})-[:LOCATED_AT]" in q:
            return [{"loc": self.counter_at}] if self.counter_at and k.get("n") == "Counter1" else []
        return []


def test_perform_walks_to_the_thing_first(diner, monkeypatch):
    import goal_planner

    monkeypatch.setattr(goal_planner, "_plan_go_to_location",
                        lambda w, c, where, explore=False: goal_planner.PlanResult(
                            success=True, plan=[("move", [c, "Yard", where])]))
    res = goal_planner._plan_perform_action(Lab(), "Ada", {"target_entity": "ring_bell", "args": ["Counter1"]})
    assert res.success, res.error
    assert res.plan == [("move", ["Ada", "Yard", "Diner"]), ("ring_bell", ["Ada", "Counter1", "Diner"])]


def test_perform_with_nowhere_to_walk_does_it_on_the_spot(diner, monkeypatch):
    import goal_planner

    act = "ring_bell"
    # 前提不成立（这个假世界里核对不出她在哪）：说得出缘由，不排一份注定失败的计划
    gone = goal_planner._plan_perform_action(Lab(counter_at=None), "Ada", {"target_entity": act, "args": ["Counter1"]})
    assert not gone.success and gone.error
    # 下面只看参数怎么补
    monkeypatch.setattr(goal_planner, "_cannot_perform", lambda *a, **k: "")
    res = goal_planner._plan_perform_action(Lab(counter_at=None), "Ada", {"target_entity": act, "args": ["Counter1"]})
    assert res.plan == [(act, ["Ada", "Counter1", "Yard"])]
    # 全给了照旧
    res = goal_planner._plan_perform_action(Lab(), "Ada", {"target_entity": act, "args": ["Counter1", "Yard"]})
    assert res.plan == [(act, ["Ada", "Counter1", "Yard"])]
    bad = goal_planner._plan_perform_action(Lab(), "Ada", {"target_entity": act, "args": []})
    assert not bad.success


def test_decider_keeps_what_was_asked_for_on_fulfil_request(diner):
    from multi_step_decider import MultiStepDecider

    syn = MultiStepDecider._parse_synthesis_result(None, {"final_goal": "Fulfil request", "target_entity": "Keeper",
                                                          "args": ["stew"]})
    assert (syn.final_goal, syn.target_entity, syn.args) == ("Fulfil request", "Keeper", ["stew"])


def _no_requests(monkeypatch):
    import job_board

    monkeypatch.setattr(job_board, "open_requests", lambda world, exclude="": [])


def test_fulfil_an_unposted_ask_plans_to_hand_it_over(diner, monkeypatch):
    import goal_planner

    _no_requests(monkeypatch)
    seen = {}

    def compiled(world, character, want, buf, goal_data=None):
        seen["want"] = want
        return goal_planner.PlanResult(success=True, plan=[("give", [character, "Stew1", "Keeper", "Yard"])])

    monkeypatch.setattr(goal_planner, "_plan_compiled", compiled)
    monkeypatch.setattr(goal_planner, "_maybe_prepend_heal", lambda w, c, plan: plan)
    res = goal_planner._plan_for_goal_impl(Lab(), "Ada", {"goal": "Fulfil request", "target_entity": "Keeper",
                                                          "args": ["kind:stew"]})
    # diner 里炖菜的种类是 food（stew 是原型名的一部分），按真的种类去办
    assert res.success and seen["want"] == [{"op": "has_item", "person": "Keeper", "item": "kind:food"}]
    # 没委托也没说要什么：照旧办不了
    res = goal_planner._plan_for_goal_impl(Lab(), "Ada", {"goal": "Fulfil request", "target_entity": "Keeper"})
    assert not res.success


def test_unposted_ask_is_done_once_they_hold_it(diner, monkeypatch):
    import goal_feasibility

    _no_requests(monkeypatch)
    holds = {"v": False}
    monkeypatch.setattr(goal_feasibility, "_holds_kind", lambda w, p, k: holds["v"] and (p, k) == ("Keeper", "food"))
    assert not goal_feasibility.is_goal_satisfied(Lab(), "Ada", "Fulfil request", "Keeper", args=["stew"])
    holds["v"] = True
    assert goal_feasibility.is_goal_satisfied(Lab(), "Ada", "Fulfil request", "Keeper", args=["stew"])
    assert goal_feasibility.is_goal_satisfied(Lab(), "Ada", "Fulfil request", "Keeper")  # 原来的：没委托就算完


def test_an_action_that_would_change_nothing_is_nothing_to_do(diner, monkeypatch):
    """擦一块已经擦亮的柜台：动作声明的效果不改什么，规则只回一句 note → 不算要做的事（不再一遍遍去擦）。"""
    import action
    import goal_feasibility
    import rulebook

    from data_action import DataAction
    from registry import get_registry

    polish = {"name": "polish",
              "params": [{"name": "c", "type": "Person", "source": "self"},
                         {"name": "i", "type": "Item", "source": "ground"},
                         {"name": "l", "type": "Location", "source": "here"}],
              "effects": [{"op": "set_prop", "entity": "@i", "label": "Item", "prop": "dirty", "value": False}]}
    monkeypatch.setitem(diner.actions, "polish", polish)
    monkeypatch.setitem(get_registry()._actions, "polish", DataAction(polish))
    dirty = {"v": False}
    monkeypatch.setattr(action, "get_property", lambda w, n, label, prop: dirty["v"] if prop == "dirty" else None)
    said = {"effects": [{"op": "note", "text": "Counter1 already shines."}]}
    seen = []
    monkeypatch.setattr(rulebook, "ask", lambda w, t, goal, **k: seen.append(goal) or said["effects"])
    assert goal_feasibility.idle_note(Lab(), "Ada", "polish", ["Counter1"]) == "Counter1 already shines."
    assert seen == ["after('polish'('Ada', 'Counter1', 'Yard'), E)"]
    res = goal_feasibility.assess_goal(Lab(), "Ada", {"goal": "Perform action", "target_entity": "polish",
                                                      "args": ["Counter1"]})
    assert res.already_satisfied and res.reason.startswith("Nothing to do there now: Counter1 already shines")
    # 规则推出会改世界的：照常
    said["effects"] = [{"op": "set_prop", "entity": "Counter1", "prop": "stock", "value": 2},
                       {"op": "note", "text": "polished"}]
    assert goal_feasibility.idle_note(Lab(), "Ada", "polish", ["Counter1"]) == ""
    # 没说做在什么上：说不准，不拦
    assert goal_feasibility.idle_note(Lab(), "Ada", "polish", []) == ""
    # 柜台自己是脏的：动作声明的效果会改世界，照常去做
    said["effects"] = [{"op": "note", "text": "nothing"}]
    dirty["v"] = True
    assert goal_feasibility.idle_note(Lab(), "Ada", "polish", ["Counter1"]) == ""


class Survival:
    """箱子里有一罐豆子（种类 canned），Keeper 手上一瓶水，院里一个水龙头。"""

    ITEMS = [
        {"name": "Beans1", "kind": "canned", "archetype": "canned_food",
         "description": "A dented tin of beans scavenged from the old world. Safe and filling."},
        {"name": "Water", "kind": "water", "archetype": "water", "description": "A flask of clean, boiled water."},
        {"name": "WaterTap", "kind": "water_tap", "archetype": "water_tap",
         "description": "A tap or well with clean drinking water."},
    ]

    def run_query(self, q, **k):
        if "MATCH (i:Item) WHERE coalesce(i.item_kind" in q:
            return list(self.ITEMS)
        if "MATCH (p:Person {name: $n})-[:LOCATED_AT]" in q:
            return [{"loc": "Yard"}]
        return []


@pytest.mark.parametrize("said, kind", [
    ("beans", "canned"),        # 玩家说的是东西本身，不是种类名
    ("bean", "canned"),
    ("some beans", "canned"),
    ("kind:beans", "canned"),
    ("a tin of beans", "canned"),  # 多个词：要的是最后那个
    ("canned", "canned"),       # 已经是种类名
    ("water", "water"),         # 种类名优先，不会因为水龙头的描述里也有 water 而含糊
    ("tap", "water_tap"),
    ("unicorn", "unicorn"),     # 对不上：原样交给规划器去说做不到
])
def test_what_was_asked_for_maps_to_an_item_kind(diner, said, kind):
    import goal_planner

    assert goal_planner.resolve_item_kind(Survival(), said) == kind


def test_asking_for_beans_plans_to_hand_over_a_tin(diner, monkeypatch):
    import goal_planner

    _no_requests(monkeypatch)
    seen = {}

    def fake_compiled(world, character, want, buf, goal_data):
        seen["want"] = want
        return goal_planner.PlanResult(success=True, plan=[], engine="test")

    monkeypatch.setattr(goal_planner, "_plan_compiled", fake_compiled)
    monkeypatch.setattr(goal_planner, "_maybe_prepend_heal", lambda w, c, plan: plan)
    res = goal_planner._plan_for_goal_impl(Survival(), "Ada", {"goal": "Fulfil request", "target_entity": "Keeper",
                                                               "args": ["beans"]})
    assert res.success and seen["want"] == [{"op": "has_item", "person": "Keeper", "item": "kind:canned"}]


def test_asked_for_beans_is_done_once_they_hold_a_tin(diner, monkeypatch):
    import goal_feasibility

    _no_requests(monkeypatch)
    monkeypatch.setattr(goal_feasibility, "_holds_kind", lambda w, p, k: (p, k) == ("Keeper", "canned"))
    assert goal_feasibility.is_goal_satisfied(Survival(), "Ada", "Fulfil request", "Keeper", args=["beans"])
