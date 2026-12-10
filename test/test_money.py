"""钱单独算（agent/money.py）：主规划不带 coins、不带挣钱的动作；规划完算账，不够再挑挣钱的办法，
整个带上钱再求一次（先挣后花）。挣钱不只是卖东西：任何让本人 coins 增加的内容动作都算。不连 Neo4j。"""

from __future__ import annotations

import json

import pytest

import money

AXE = [{"op": "has_item", "person": "Kai", "item": "kind:axe"}]


@pytest.fixture
def every_pack():
    import content

    return content.use_packs(None)  # 默认全部包（别的测试可能只留了 homestead）


def test_spending_and_earning_actions_are_read_from_content(every_pack):
    spend, earn = money.money_actions(every_pack)
    assert spend["buy"].item == "i" and spend["buy"].scale == -1
    assert earn["sell"].item == "i" and earn["sell"].scale == 0.5
    assert earn["sell"].others == {"buyer": {"trader": True}}  # 得卖给商人
    assert "sell" not in spend and "buy" not in earn


class Snap:
    def __init__(self, coins=2, held=(), traders=("Reed",)):
        self.objects = {"Kai": ("Person", {"coins": coins}), "Forest": ("Location", {}),
                        "River": ("Location", {}), "Axe1": ("Item", {"price": 8})}
        self.location = {"Kai": "Forest"}
        self.holder = {"Axe1": "Reed"}
        self.edges = {"ADJACENT_TO": {("Forest", "River"), ("River", "Forest")}}
        for t in traders:
            self.objects[t] = ("Person", {"trader": True})
            self.location[t] = "River"
        for name, price in held:
            self.objects[name] = ("Item", {"price": price})
            self.holder[name] = "Kai"


def test_budget_and_the_cheapest_way_to_cover_it(every_pack):
    spend, earn = money.money_actions(every_pack)
    b = money.budget([("move", ["Kai", "Forest", "River"]), ("buy", ["Kai", "Axe1", "Reed", "River"])],
                     Snap(coins=2), "Kai", spend)
    assert (b.spend, b.have, b.need) == (8, 2, 6)
    opts = money.earning_options(Snap(held=[("Fish1", 12), ("Twig1", 2), ("Kale1", 40)]), "Kai", earn,
                                 reserved={"Kale1"})  # 计划要用的不卖
    assert sorted((o.item, o.amount, o.cost) for o in opts) == [("Fish1", 6, 2), ("Twig1", 1, 2)]
    assert [o.item for o in money.choose(opts, 6)] == ["Fish1"]
    assert money.choose(opts, 8) is None  # 全卖了也不够
    assert money.earning_options(Snap(held=[("Fish1", 12)], traders=()), "Kai", earn) == []  # 没有知道的买家


# ---------- 接进 goal_planner（rpg 营地，ENHSP 求解） ----------

class World:
    def __init__(self, requests=()):
        self.requests = list(requests)

    def run_query(self, q, **k):
        if "RETURN l.name AS loc" in q:
            return [{"loc": "Forest"}]
        return []


@pytest.fixture
def camp(every_pack, monkeypatch):
    pytest.importorskip("up_enhsp")
    import compiler
    import knowledge
    from content import use_packs
    from test_pddl_compiler import _camp, _item

    use_packs(["rpg"])  # _camp() 也换成 rpg 包：先换好，测试里改的内容才是规划时用的那份
    state = {"coins": 2, "held": {}}

    def snap(world):
        s = _camp()
        for k in ("Rock", "Stick"):
            del s.objects[k]
            s.location.pop(k)
        s.objects["Kai"] = ("Person", {"hp": 100, "coins": state["coins"]})
        s.objects["Axe1"] = _item("axe", for_sale=True, price=8)
        s.holder["Axe1"] = "Reed"
        for name, (arch, price) in state["held"].items():
            s.objects[name] = _item(arch, price=price)
            s.holder[name] = "Kai"
        return s

    monkeypatch.setattr(compiler, "load_snapshot", snap)
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(omniscient=True))
    return state


def test_with_enough_coins_she_just_buys(camp):
    import goal_planner

    camp["coins"] = 10
    camp["held"] = {"Fish1": ("fish", 12)}
    res = goal_planner._plan_compiled(World(), "Kai", AXE, {})
    assert res.success and res.plan == [("move", ["Kai", "Forest", "River"]), ("buy", ["Kai", "Axe1", "Reed", "River"])]
    assert not res.engine.startswith("money")


def test_short_of_coins_she_sells_something_first(camp):
    import goal_planner

    camp["held"] = {"Fish1": ("fish", 12), "Twig1": ("firewood", 2)}
    res = goal_planner._plan_compiled(World(), "Kai", AXE, {})
    assert res.success and res.engine.startswith("money"), res.error
    assert res.plan == [("move", ["Kai", "Forest", "River"]), ("sell", ["Kai", "Fish1", "Reed", "River"]),
                        ("buy", ["Kai", "Axe1", "Reed", "River"])]  # 一趟办完，木柴留着


def test_earning_is_not_only_selling(camp, monkeypatch):
    import goal_planner
    from content import get_content

    every_pack = get_content()  # camp 用的包（rpg）

    # 一个不卖东西、每次挣 3 枚的动作（打零工、卖艺……）：内容里有就会被认出来，按需要做几次
    monkeypatch.setitem(every_pack.actions, "busk", {
        "name": "busk", "description": "Play a tune for coins", "duration": 1.0,
        "params": [{"name": "c", "type": "Person", "source": "self"},
                   {"name": "l", "type": "Location", "source": "here"}],
        "requires": [{"op": "person_at", "person": "@c", "location": "@l"}],
        "effects": [{"op": "add_prop", "entity": "@c", "label": "Person", "prop": "coins", "delta": 3}],
    })
    assert money.money_actions(every_pack)[1]["busk"].fixed == 3
    res = goal_planner._plan_compiled(World(), "Kai", AXE, {})
    assert res.success, res.error
    names = [a for a, _ in res.plan]
    assert names.count("busk") == 2 and names.index("busk") < names.index("buy") and "sell" not in names


def test_when_nothing_covers_it_she_is_told_how_much_and_where_money_might_be(camp, monkeypatch):
    import goal_planner
    import job_board

    camp["held"] = {"Twig1": ("firewood", 2)}
    monkeypatch.setattr(job_board, "open_requests", lambda world, exclude=None: [
        {"poster": "Oren", "kind": "fish", "reward": 5}, {"poster": "Bo", "kind": "rope", "reward": 0}])
    res = goal_planner._plan_compiled(World(), "Kai", AXE, {})
    assert not res.success
    assert res.error == ("What's missing: you're short 6 coins (this costs 8, you have 2); "
                         "ways to earn you know of: Oren pays 5 for fish.")


def test_goals_about_money_itself_are_not_split(every_pack):
    assert money.about_money([{"op": "prop_gte", "entity": "Kai", "prop": "coins", "value": 10}])
    assert not money.about_money(AXE)
