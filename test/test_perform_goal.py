"""决策里的内容动作：模型写 "Read item" + Cookbook 时改成 Perform action read [Cookbook]；
提示词列出能做的动作；规划器补上 here / self，书在别处就先走过去。不连 Neo4j。"""

from __future__ import annotations

import pytest


@pytest.fixture
def homestead():
    import content

    return content.use_packs(["homestead"])


def test_performable_actions_are_the_plain_content_actions(homestead):
    from goal_terms import performable_actions

    acts = {a["name"]: a for a in performable_actions()}
    assert acts["read"]["args"] == [("b", "Item")]
    assert acts["sleep"]["args"] == []
    # here 的 Item 是"这里的某件东西"，要点名；here 的 Location 才是自己补的地方
    assert acts["tend"]["args"] == [("p", "Item")]
    # 走路、给、拿、配方有自己的目标
    assert not {"move", "give", "pick_up", "craft_kale_stew", "attack"} & set(acts)


def test_goal_terms_list_the_actions(homestead):
    from goal_terms import performable_actions_text

    text = performable_actions_text()
    assert 'target_entity="read", args=[<item>]: Read something written' in text
    assert 'target_entity="sleep":' in text


def test_read_item_becomes_perform_action(homestead):
    from goal_terms import normalize_goal

    assert normalize_goal("Read item", "Cookbook") == ("Perform action", "read", ["Cookbook"])
    assert normalize_goal("Sleep", None) == ("Perform action", "sleep", [])
    assert normalize_goal("Perform action", "Cookbook", [], "read") == ("Perform action", "read", ["Cookbook"])
    assert normalize_goal("Perform action", "read", ["Cookbook"]) == ("Perform action", "read", ["Cookbook"])
    # 真正的目标、编不出来的照旧（后面回退到 Gain information）
    assert normalize_goal("Collect item", "Cookbook") == ("Collect item", "Cookbook", [])
    assert normalize_goal("Dance wildly", "Keeper") == ("Dance wildly", "Keeper", [])


def test_decider_turns_read_item_into_a_plan_goal(homestead):
    from multi_step_decider import MultiStepDecider

    syn = MultiStepDecider._parse_synthesis_result(None, {"final_goal": "Read item", "target_entity": "Cookbook"})
    assert (syn.final_goal, syn.target_entity, syn.args) == ("Perform action", "read", ["Cookbook"])
    syn = MultiStepDecider._parse_synthesis_result(None, {"final_goal": "Go to location", "target_entity": "Cottage",
                                                          "args": ["x"]})
    assert syn.args == []


class Lab:
    """Ada 在 Yard，食谱在 Cottage 的地上。"""

    def __init__(self, book_at="Cottage"):
        self.book_at = book_at

    def run_query(self, q, **k):
        if "MATCH (p:Person {name: $n})-[:LOCATED_AT]" in q:
            return [{"loc": "Yard"}]
        if "MATCH (e:Item {name: $n})-[:LOCATED_AT]" in q:
            return [{"loc": self.book_at}] if self.book_at and k.get("n") == "Cookbook" else []
        return []


def test_perform_read_walks_to_the_book_first(homestead, monkeypatch):
    import goal_planner

    monkeypatch.setattr(goal_planner, "_plan_go_to_location",
                        lambda w, c, where, explore=False: goal_planner.PlanResult(
                            success=True, plan=[("move", [c, "Yard", where])]))
    res = goal_planner._plan_perform_action(Lab(), "Ada", {"target_entity": "read", "args": ["Cookbook"]})
    assert res.success, res.error
    assert res.plan == [("move", ["Ada", "Yard", "Cottage"]), ("read", ["Ada", "Cookbook", "Cottage"])]


def test_perform_read_of_a_book_in_hand_reads_on_the_spot(homestead):
    import goal_planner

    res = goal_planner._plan_perform_action(Lab(book_at=None), "Ada", {"target_entity": "read", "args": ["Cookbook"]})
    assert res.plan == [("read", ["Ada", "Cookbook", "Yard"])]
    # 全给了照旧
    res = goal_planner._plan_perform_action(Lab(), "Ada", {"target_entity": "read", "args": ["Cookbook", "Yard"]})
    assert res.plan == [("read", ["Ada", "Cookbook", "Yard"])]
    bad = goal_planner._plan_perform_action(Lab(), "Ada", {"target_entity": "read", "args": []})
    assert not bad.success


def test_decider_keeps_what_was_asked_for_on_fulfil_request(homestead):
    from multi_step_decider import MultiStepDecider

    syn = MultiStepDecider._parse_synthesis_result(None, {"final_goal": "Fulfil request", "target_entity": "Keeper",
                                                          "args": ["stew"]})
    assert (syn.final_goal, syn.target_entity, syn.args) == ("Fulfil request", "Keeper", ["stew"])


def _no_requests(monkeypatch):
    import job_board

    monkeypatch.setattr(job_board, "open_requests", lambda world, exclude="": [])


def test_fulfil_an_unposted_ask_plans_to_hand_it_over(homestead, monkeypatch):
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
    # homestead 里炖菜的种类是 meal（stew 是原型名），按真的种类去办
    assert res.success and seen["want"] == [{"op": "has_item", "person": "Keeper", "item": "kind:meal"}]
    # 没委托也没说要什么：照旧办不了
    res = goal_planner._plan_for_goal_impl(Lab(), "Ada", {"goal": "Fulfil request", "target_entity": "Keeper"})
    assert not res.success


def test_unposted_ask_is_done_once_they_hold_it(homestead, monkeypatch):
    import goal_feasibility

    _no_requests(monkeypatch)
    holds = {"v": False}
    monkeypatch.setattr(goal_feasibility, "_holds_kind", lambda w, p, k: holds["v"] and (p, k) == ("Keeper", "meal"))
    assert not goal_feasibility.is_goal_satisfied(Lab(), "Ada", "Fulfil request", "Keeper", args=["stew"])
    holds["v"] = True
    assert goal_feasibility.is_goal_satisfied(Lab(), "Ada", "Fulfil request", "Keeper", args=["stew"])
    assert goal_feasibility.is_goal_satisfied(Lab(), "Ada", "Fulfil request", "Keeper")  # 原来的：没委托就算完


def test_an_action_that_would_change_nothing_is_nothing_to_do(homestead, monkeypatch):
    """照料一块浇过水、正在长的地：规则只回一句 note，什么都不变 → 不算要做的事（不再一遍遍去照料）。"""
    import goal_feasibility
    import rulebook

    said = {"effects": [{"op": "note", "text": "The turnip in Plot1 is watered and growing (0/3 days)."}]}
    seen = []
    monkeypatch.setattr(rulebook, "ask", lambda w, t, goal, **k: seen.append(goal) or said["effects"])
    assert goal_feasibility.idle_note(Lab(), "Ada", "tend", ["Plot1"]) == \
        "The turnip in Plot1 is watered and growing (0/3 days)."
    assert seen == ["after('tend'('Ada', 'Plot1', 'Yard'), E)"]
    res = goal_feasibility.assess_goal(Lab(), "Ada", {"goal": "Perform action", "target_entity": "tend",
                                                      "args": ["Plot1"]})
    assert res.already_satisfied and res.reason.startswith("Nothing to do there now: The turnip")
    # 有事可做（收成、浇水……会改世界）：照常
    said["effects"] = [{"op": "set_prop", "entity": "Plot1", "prop": "stage", "value": "tilled"},
                       {"op": "note", "text": "harvested"}]
    assert goal_feasibility.idle_note(Lab(), "Ada", "tend", ["Plot1"]) == ""
    # 没说在哪块地上：说不准，不拦
    assert goal_feasibility.idle_note(Lab(), "Ada", "tend", []) == ""
    # 地块自己说有活（needs_care = true）：tend 声明的效果会改世界，照常去做
    import action

    said["effects"] = [{"op": "note", "text": "nothing"}]
    monkeypatch.setattr(action, "get_property", lambda w, n, label, prop: True if prop == "needs_care" else None)
    assert goal_feasibility.idle_note(Lab(), "Ada", "tend", ["Plot1"]) == ""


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
def test_what_was_asked_for_maps_to_an_item_kind(homestead, said, kind):
    import goal_planner

    assert goal_planner.resolve_item_kind(Survival(), said) == kind


def test_asking_for_beans_plans_to_hand_over_a_tin(homestead, monkeypatch):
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


def test_asked_for_beans_is_done_once_they_hold_a_tin(homestead, monkeypatch):
    import goal_feasibility

    _no_requests(monkeypatch)
    monkeypatch.setattr(goal_feasibility, "_holds_kind", lambda w, p, k: (p, k) == ("Keeper", "canned"))
    assert goal_feasibility.is_goal_satisfied(Survival(), "Ada", "Fulfil request", "Keeper", args=["beans"])
