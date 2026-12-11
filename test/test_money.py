"""钱（agent/money.py）：钱是一张张的钞票（item_kind = cash）。规划时钱单独算：主规划不带付钱、不带挣钱的动作；
规划完算账，不够再挑挣钱的办法，整个带上钱再求一次（先挣后花）。挣钱不只是卖东西：任何让本人收到钞票的内容动作都算。
查钱 / 付钱 / 发钱 / 旧存档换算也在这里测。不连 Neo4j。"""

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


def give_cash(snap, who, n):
    for k in range(1, n + 1):
        name = f"{who}Cash{k}"
        snap.objects[name] = ("Item", {"item_kind": "cash", "archetype": "cash", "value": 1, "portable": True})
        snap.holder[name] = who


class Snap:
    def __init__(self, coins=2, held=(), traders=("Reed",)):
        self.objects = {"Kai": ("Person", {}), "Forest": ("Location", {}),
                        "River": ("Location", {}), "Axe1": ("Item", {"price": 8})}
        self.location = {"Kai": "Forest"}
        self.holder = {"Axe1": "Reed"}
        give_cash(self, "Kai", coins)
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
    assert sorted((o.item, o.amount, o.cost) for o in opts) == [("Fish1", 6, 2), ("Twig1", 1, 2)]  # 钞票不拿去卖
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
        s.objects["Kai"] = ("Person", {"hp": 100})
        give_cash(s, "Kai", state["coins"])
        give_cash(s, "Reed", 30)  # 商人收东西得付得起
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

    # 一个不卖东西、每次挣 3 张的动作（给商人打零工）：内容里有就会被认出来，按需要做几次
    monkeypatch.setitem(every_pack.actions, "busk", {
        "name": "busk", "description": "Play a tune for a trader, who pays 3", "duration": 1.0,
        "params": [{"name": "c", "type": "Person", "source": "self"},
                   {"name": "boss", "type": "Person", "source": "people_here"},
                   {"name": "l", "type": "Location", "source": "here"}],
        "requires": [{"op": "person_at", "person": "@c", "location": "@l"},
                     {"op": "person_at", "person": "@boss", "location": "@l"},
                     {"op": "prop_eq", "entity": "@boss", "label": "Person", "prop": "trader", "value": True}],
        "effects": [{"op": "pay", "from": "@boss", "to": "@c", "amount": 3}],
    })
    busk = money.money_actions(every_pack)[1]["busk"]
    assert busk.fixed == 3 and busk.others == {"boss": {"trader": True}}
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
    assert res.error == ("What's missing: you're short 6 cash (this costs 8, you have 2); "
                         "ways to earn you know of: Oren pays 5 for fish.")


def test_goals_about_money_itself_are_not_split(every_pack):
    assert money.about_money([{"op": "count", "kind": "cash", "gte": 10}])
    assert not money.about_money(AXE)


# ---------- 钞票：查钱、付钱、发钱、旧存档换算 ----------

class Bank:
    """假图：只认 money.py 发的那几条查询。"""

    def __init__(self, people=None):
        self.held = {}  # 钞票名 -> 谁
        self.items = {}  # 名字 -> 属性
        self.people = dict(people or {})  # 名字 -> 属性（coins 之类）

    def cash_of(self, who):
        return sorted(n for n, h in self.held.items() if h == who and self.items[n].get("item_kind") == "cash")

    def run_query(self, q, **k):
        if "RETURN count(i) AS n" in q and "DELETE h" not in q and "SET i.item_kind" not in q:
            return [{"n": len(self.cash_of(k["w"]))}]
        if "DELETE h" in q:
            moved = self.cash_of(k["f"])[:k["n"]]
            for n in moved:
                self.held[n] = k["t"]
            return [{"n": len(moved)}]
        if "STARTS WITH 'Cash_'" in q:
            return [{"name": n} for n in self.items if n == "Cash" or n.startswith("Cash_")]
        if "UNWIND $names" in q:
            for n in k["names"]:
                self.items[n] = dict(k["props"])
                self.held[n] = k["w"]
            return []
        if "SET i.item_kind = $k" in q:
            old = [n for n, p in self.items.items() if p.get("item_kind") in k["old"]]
            for n in old:
                self.items[n].update(item_kind=k["k"], archetype=k["k"])
            return [{"n": len(old)}]
        if "p.coins IS NOT NULL" in q:
            return [{"name": n, "c": p["coins"]} for n, p in self.people.items() if p.get("coins") is not None]
        if "REMOVE p.coins" in q:
            self.people[k["w"]].pop("coins", None)
            return []
        raise AssertionError(q)


def test_cash_changes_hands_and_never_appears_from_nowhere():
    bank = Bank()
    assert money.mint(bank, "Mara", 3) == 3 and money.have(bank, "Mara") == 3
    assert sorted(bank.items) == ["Cash", "Cash_2", "Cash_3"]
    assert money.pay(bank, "Mara", "Ada", 2) == 2
    assert (money.have(bank, "Mara"), money.have(bank, "Ada")) == (1, 2)
    assert money.pay(bank, "Mara", "Ada", 5) == 1  # 只付得出手上有的
    assert money.pay(bank, "Ada", "Ada", 1) == 0 and money.pay(bank, "Ada", "Mara", 0) == 0
    assert money.mint(bank, "Ada", 1) == 1 and "Cash_4" in bank.items  # 名字不重复
    assert len(bank.items) == 4  # 付钱只是转手


def test_old_saves_turn_coins_into_cash():
    bank = Bank(people={"Mara": {"coins": 2.7}, "Ada": {}})
    bank.items["Coin1"] = {"item_kind": "coin"}
    bank.held["Coin1"] = "Ada"
    assert money.migrate(bank) == {"coins_items": 1, "people": 1, "minted": 2}
    assert money.have(bank, "Mara") == 2 and money.have(bank, "Ada") == 1
    assert "coins" not in bank.people["Mara"]
    assert money.migrate(bank) == {"coins_items": 0, "people": 0, "minted": 0}  # 再来一遍没事


def test_lists_fold_cash_into_one_entry():
    assert money.fold([("Knife", "knife"), ("Cash", "cash"), ("Cash_2", "cash")]) == ["Knife", "2 cash"]
    assert money.fold([("Knife", "knife")]) == ["Knife"]


def test_actions_pay_and_check_cash(monkeypatch):
    import graph_ops

    bank = Bank()
    money.mint(bank, "Kai", 5)
    monkeypatch.setattr(graph_ops, "resolve_token", lambda tok, ctx: ctx.get(tok, tok))
    monkeypatch.setattr(graph_ops, "_with_world", lambda world, ctx: ctx)
    ctx = {"@c": "Kai", "@seller": "Reed", "@i.price": 8}
    ok, why = graph_ops.check_condition(bank, {"op": "money_gte", "person": "@c", "value": "@i.price"}, ctx)
    assert not ok and why == "Need 8 cash (have 5)"
    ok, _ = graph_ops.check_condition(bank, {"op": "money_gte", "person": "@c", "value": "@i.price", "scale": 0.5}, ctx)
    assert ok
    graph_ops.apply_op(bank, {"op": "pay", "from": "@c", "to": "@seller", "amount": "@i.price", "scale": 0.5}, ctx)
    assert (money.have(bank, "Kai"), money.have(bank, "Reed")) == (1, 4)
