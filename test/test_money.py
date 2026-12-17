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


# 计划里的交易（contract_types.planning_deals 翻译的，还原成 deal）：cash 参数是她这一笔净付多少
BUY_AXE = ("deal", ["Kai", "Reed", '[{"item":"kind:axe","op":"has_item","person":"Kai"}]', "8"])
AXE_COMES = ("await_deal", BUY_AXE[1][:3])  # 成交以后"等它办成"：斧子到手在这一步


def sell(item, cash):
    return ("deal", ["Kai", "Reed", f'[{{"item":"{item}","op":"has_item","person":"Reed"}}]', f"{-cash}"])


def test_spending_and_earning_actions_are_read_from_content(every_pack):
    """买卖是合约：钱数不从动作里认，在计划那一步（deal 的 cash 参数）；卖东西挣钱是规则说她能做的交易。"""
    spend, earn = money.money_actions(every_pack)
    assert spend["deal"].cash_arg == 3
    assert not {"buy", "sell", "buy_from"} & (set(spend) | set(earn))
    deals = [{"name": "deal--Reed--Fish1", "deal": {"net": -6.0, "at": "River", "gives": "Fish1"}},
             {"name": "deal--Reed--kind_axe", "deal": {"net": 8.0, "at": "River", "gives": ""}}]
    (got,) = money.earning_deals(deals).values()
    assert (got.name, got.fixed, got.at, got.gives) == ("deal--Reed--Fish1", 6.0, "River", "Fish1")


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


def _selling(*items):
    return money.earning_deals([{"name": f"deal--Reed--{i}", "deal": {"net": -(p // 2), "at": "River", "gives": i}}
                                for i, p in items])


def test_budget_and_the_cheapest_way_to_cover_it(every_pack):
    spend, _ = money.money_actions(every_pack)
    b = money.budget([("move", ["Kai", "Forest", "River"]), BUY_AXE], Snap(coins=2), "Kai", spend)
    assert (b.spend, b.have, b.need) == (8, 2, 6)
    assert money.cash_flow([sell("Fish1", 6), BUY_AXE], None, spend) == (8.0, 6.0)
    earn = _selling(("Fish1", 12), ("Twig1", 2), ("Kale1", 40))
    opts = money.earning_options(Snap(held=[("Fish1", 12), ("Twig1", 2), ("Kale1", 40)]), "Kai", earn,
                                 reserved={"Kale1"})  # 计划要用的不卖
    # 钞票不拿去卖；代价 = 路程（1 跳 + 1）+ 卖掉的东西本身值多少（卖了就没了）
    assert sorted((o.item, o.amount, o.cost) for o in opts) == [("Fish1", 6, 14), ("Twig1", 1, 4)]
    assert [o.item for o in money.choose(opts, 6)] == ["Fish1"]
    assert money.choose(opts, 8) is None  # 全卖了也不够
    lost = money.earning_deals([{"name": "x", "deal": {"net": -6, "at": "Moon", "gives": "Fish1"}}])
    assert money.earning_options(Snap(held=[("Fish1", 12)]), "Kai", lost) == []  # 去不了买家那里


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
        s.objects["Axe1"] = _item("axe", price=8)
        s.holder["Axe1"] = "Reed"
        for name, (arch, price) in state["held"].items():
            s.objects[name] = _item(arch, price=price)
            s.holder[name] = "Kai"
        return s

    monkeypatch.setattr(compiler, "load_snapshot", snap)
    from rule_facts import see

    see(monkeypatch, lambda: snap(None), offers=[("Reed", "axe")])  # 规则看同一个营地：Reed 挂着卖斧子
    monkeypatch.setattr(knowledge, "load_knowledge", lambda world, me: knowledge.Knowledge(omniscient=True))
    return state


def test_with_enough_coins_she_just_buys(camp):
    import goal_planner

    camp["coins"] = 10
    camp["held"] = {"Fish1": ("fish", 12)}
    res = goal_planner._plan_compiled(World(), "Kai", AXE, {})
    assert res.success and res.plan == [("move", ["Kai", "Forest", "River"]), BUY_AXE, AXE_COMES], res.plan
    assert not res.engine.startswith("money")


def test_short_of_coins_she_sells_something_first(camp):
    import goal_planner

    camp["held"] = {"Fish1": ("fish", 12), "Twig1": ("firewood", 2)}
    res = goal_planner._plan_compiled(World(), "Kai", AXE, {})
    assert res.success and res.engine.startswith("money"), res.error
    assert res.plan == [("move", ["Kai", "Forest", "River"]), sell("Fish1", 6), BUY_AXE, AXE_COMES], res.plan  # 一趟办完，木柴留着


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
    assert names.count("busk") == 2 and names.index("busk") < names.index("deal") and res.plan[-2:] == [BUY_AXE, AXE_COMES], res.plan


def test_when_nothing_covers_it_she_is_told_how_much_and_where_money_might_be(camp, monkeypatch):
    import goal_planner
    import job_board

    camp["held"] = {"Twig1": ("firewood", 2)}
    monkeypatch.setattr(job_board, "open_requests", lambda world, exclude=None: [
        {"poster": "Oren", "kind": "fish", "reward": 5}, {"poster": "Bo", "kind": "rope", "reward": 0}])
    monkeypatch.setattr(money, "have", lambda world, who: 10 if who == "Oren" else 2)  # Oren 付得出说好的 5
    res = goal_planner._plan_compiled(World(), "Kai", AXE, {})
    assert not res.success, res.plan  # 2 块钱挂不出像样的委托求斧子：照实说差多少
    assert res.error == ("What's missing: you're short 6 cash (this costs 8, you have 2); "
                         "ways to earn you know of: Oren pays 5 for fish.")


def test_goals_about_money_itself_are_not_split(every_pack):
    assert money.about_money([{"op": "count", "kind": "cash", "gte": 10}])
    assert not money.about_money(AXE)


# ---------- 钞票：查钱、付钱、发钱、旧存档换算 ----------

class Bank:
    """假图：钞票一叠一叠的（test/fake_stacks.py），外加 migrate 里旧存档那几条查询。"""

    def __init__(self, people=None):
        from fake_stacks import StackStore

        self.store = StackStore()
        self.people = dict(people or {})  # 名字 -> 属性（coins 之类）

    @property
    def items(self):
        return self.store.items

    def run_query(self, q, **k):
        got = self.store.query(q, k)
        if got is not None:
            return got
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
    assert sorted(bank.items) == ["Cash"] and bank.items["Cash"]["count"] == 3  # 一叠，不是三个节点
    assert money.pay(bank, "Mara", "Ada", 2) == 2
    assert (money.have(bank, "Mara"), money.have(bank, "Ada")) == (1, 2)
    assert len(bank.items) == 2  # 每人一叠
    assert money.pay(bank, "Mara", "Ada", 5) == 1  # 只付得出手上有的
    assert bank.store.stacks_of("Mara") == [] and len(bank.store.stacks_of("Ada")) == 1  # 付光了那叠就没了，合进对方那叠
    assert money.pay(bank, "Ada", "Ada", 1) == 0 and money.pay(bank, "Ada", "Mara", 0) == 0
    assert money.pay(bank, "Mara", "Ada", 1) == 0  # 没钱付不出
    assert money.mint(bank, "Ada", 1) == 1 and money.have(bank, "Ada") == 4 and len(bank.items) == 1  # 加到那叠上
    assert money.pay(bank, "Ada", "Mara", 4) == 4 and money.have(bank, "Mara") == 4  # 整叠递过去


def test_old_saves_turn_coins_into_cash():
    bank = Bank(people={"Mara": {"coins": 2.7}, "Ada": {}})
    bank.items["Coin1"] = {"item_kind": "coin"}
    bank.store.where["Coin1"] = ("person", "Ada")
    got = money.migrate(bank)
    assert {k: got[k] for k in ("coins_items", "people", "minted")} == {"coins_items": 1, "people": 1, "minted": 2}
    assert money.have(bank, "Mara") == 2 and money.have(bank, "Ada") == 1
    assert "coins" not in bank.people["Mara"]
    assert bank.items["Coin1"]["count"] == 1  # 旧的一张也写上 count
    again = money.migrate(bank)
    assert {k: again[k] for k in ("coins_items", "people", "minted", "merged")} == \
        {"coins_items": 0, "people": 0, "minted": 0, "merged": 0}  # 再来一遍没事


def test_old_per_note_saves_fold_into_one_stack_each():
    """旧存档：一张钞票一个节点（Cash、Cash_2……）。读回来每人 / 每处合成一叠，钱数不变。"""
    bank = Bank()
    bank.store.give("Mara", "cash", 3, per_note=True)
    bank.store.give("Ada", "cash", 2, per_note=True)
    bank.items["Cash_9"] = {"item_kind": "cash", "archetype": "cash"}
    bank.store.where["Cash_9"] = ("loc", "Square")  # 地上一张
    bank.items["Cash_10"] = {"item_kind": "cash", "archetype": "cash"}
    bank.store.where["Cash_10"] = ("loc", "Square")
    assert money.have(bank, "Mara") == 3  # 合之前也照数
    got = money.migrate(bank)
    assert got["merged"] == 1 + 2 + 1
    assert (money.have(bank, "Mara"), money.have(bank, "Ada")) == (3, 2)
    assert len(bank.store.stacks_of("Mara")) == 1 and len(bank.store.stacks_of("Ada")) == 1
    ground = [n for n, w in bank.store.where.items() if w == ("loc", "Square")]
    assert ground == ["Cash_9"] and bank.items["Cash_9"]["count"] == 2  # 留下名字最早的那张
    assert money.migrate(bank)["merged"] == 0


def test_a_stack_is_split_off_one_and_merged_where_it_lands():
    """通用的挪动（give / drop / pick_up 的 unlink + link）：从一叠里拆一张，到了那边合进那边的一叠。"""
    import stacks

    bank = Bank()
    bank.store.give("Mara", "cash", 5, name="Cash")
    bank.store.give("Ada", "cash", 2, name="Cash_2")
    piece = stacks.split(bank, "Cash", 1)
    assert piece != "Cash" and bank.items["Cash"]["count"] == 4 and bank.items[piece]["count"] == 1
    assert piece not in bank.store.where  # 拆出来的还没挂在哪
    bank.store.where[piece] = ("person", "Ada")
    assert stacks.merge(bank, piece) == "Cash_2" and piece not in bank.items
    assert (money.have(bank, "Mara"), money.have(bank, "Ada")) == (4, 3)
    # 整叠不超过要拆的数：不拆，整叠拿走
    assert stacks.split(bank, "Cash_2", 3) == "Cash_2" and stacks.split(bank, "Cash_2", 9) == "Cash_2"
    # 不是成叠的东西不拆不合
    bank.items["Knife"] = {"item_kind": "knife"}
    bank.store.where["Knife"] = ("person", "Ada")
    assert stacks.split(bank, "Knife", 1) == "Knife" and stacks.merge(bank, "Knife") == "Knife"
    # 用掉：减一张，用光了删掉
    assert stacks.consume(bank, "Cash_2", 1) == 1 and money.have(bank, "Ada") == 2
    assert stacks.consume(bank, "Cash_2", 5) == 2 and "Cash_2" not in bank.items


def test_only_kinds_marked_stackable_stack(every_pack):
    import stacks

    assert stacks.stackable_kinds() == {"cash"}  # 先只有钞票（cash.json 里 "stackable": true）
    assert stacks.is_stackable({"item_kind": "cash"}) and not stacks.is_stackable({"item_kind": "produce"})
    assert stacks.count_of({"count": 12}) == 12 and stacks.count_of({}) == 1


def test_planning_counts_the_stack_not_the_node():
    snap = Snap(coins=0)
    snap.objects["KaiCash"] = ("Item", {"item_kind": "cash", "archetype": "cash", "count": 7})
    snap.holder["KaiCash"] = "Kai"
    assert money.coins_of(snap, "Kai") == 7
    assert money.with_cash_counts(snap).objects["Kai"][1]["coins"] == 7


def test_lists_fold_cash_into_one_entry():
    assert money.fold([("Knife", "knife"), ("Cash", "cash"), ("Cash_2", "cash")]) == ["Knife", "2 cash"]
    assert money.fold([("Knife", "knife"), ("Cash", "cash", 12)]) == ["Knife", "12 cash"]  # 一叠按 count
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


class Street(Bank):
    """够 graph_ops 的 link / unlink / delete_entity / transfer 用：人手上、地上、箱子里。"""

    _REL = {("Person", "Item", "HAS_ITEM"): ("person", "a", "b"), ("Item", "Item", "CONTAINS"): ("box", "a", "b"),
            ("Item", "Location", "LOCATED_AT"): ("loc", "b", "a")}

    def link_entities(self, a, al, b, bl, rel):
        kind, at, item = self._REL[(al, bl, rel)]
        self.store.where[{"a": a, "b": b}[item]] = (kind, {"a": a, "b": b}[at])

    def delete_entity(self, name, label="Item"):
        self.store._drop(name)

    def run_query(self, q, **k):
        import re

        m = re.match(r"\s*MATCH \(a:(\w+) \{name: \$a\}\)-\[r:(\w+)\]->\(b:(\w+) \{name: \$b\}\)\s+DELETE r", q)
        if m:
            kind, at, item = self._REL[(m.group(1), m.group(3), m.group(2))]
            name, holder = (k["b"], k["a"]) if item == "b" else (k["a"], k["b"])
            if self.store.where.get(name) == (kind, holder):
                del self.store.where[name]
            return []
        return super().run_query(q, **k)


def test_giving_dropping_and_paying_at_a_stall_move_one_note_at_a_time(every_pack):
    import graph_ops

    acts = every_pack.actions
    w = Street()
    w.store.give("Mara", "cash", 5, name="Cash")
    w.store.give("Ada", "cash", 1, name="Cash_2")
    # give：从 Mara 那叠拆一张，合进 Ada 那叠
    graph_ops.apply_all(w, acts["give"]["effects"], {"giver": "Mara", "i": "Cash", "receiver": "Ada", "l": "Square"})
    assert (w.store.held("Mara"), w.store.held("Ada")) == (4, 2) and len(w.items) == 2
    # drop 两次：地上一叠 2 张
    for _ in range(2):
        graph_ops.apply_all(w, acts["drop"]["effects"], {"c": "Mara", "i": "Cash", "l": "Square"})
    ground = [n for n, at in w.store.where.items() if at == ("loc", "Square")]
    assert len(ground) == 1 and w.items[ground[0]]["count"] == 2 and w.store.held("Mara") == 2
    # pick_up：从地上那叠拿一张
    graph_ops.apply_all(w, acts["pick_up"]["effects"], {"c": "Ada", "i": ground[0], "l": "Square"})
    assert w.store.held("Ada") == 3 and w.items[ground[0]]["count"] == 1
    # 摊档（streets 的 cash 原型：unlink @tool、link 给摊主）：一张进摊主口袋
    ops = [{"op": "unlink", "a": "@actor", "a_label": "Person", "b": "@tool", "b_label": "Item", "rel": "HAS_ITEM"},
           {"op": "link", "a": "@owner", "a_label": "Person", "b": "@tool", "b_label": "Item", "rel": "HAS_ITEM"}]
    graph_ops.apply_all(w, ops, {"actor": "Ada", "tool": w.store.stacks_of("Ada")[0], "owner": "Lin"})
    assert (w.store.held("Ada"), w.store.held("Lin")) == (2, 1)
    # consume: true（delete_entity @tool）：用掉一张，不是整叠
    graph_ops.apply_all(w, [{"op": "delete_entity", "entity": "@tool", "label": "Item"}],
                        {"tool": w.store.stacks_of("Ada")[0]})
    assert w.store.held("Ada") == 1
    # transfer 带 count（街头规则交保护费）：按数量一次挪
    graph_ops.apply_all(w, [{"op": "transfer", "from": "@a", "to": "@b", "kind": "cash", "count": 2}],
                        {"a": "Mara", "b": "Lin"})
    assert (w.store.held("Mara"), w.store.held("Lin")) == (0, 3)
    # 钱的总数不变：5 + 1 - 1（用掉的）
    assert sum(w.store._units(n) for n in w.items) == 5


def test_lists_and_sightings_count_the_stack():
    from alike import Alike, entity_refs, fold
    from knowledge import describe_sighting

    alike = Alike({"Cash": "cash", "Kale1": "kale", "Kale2": "kale"}, counts={"Cash": 12})
    assert fold(["Cash", "Kale1", "Kale2"], alike) == ["12 cash", "2 kale"]
    assert entity_refs(["Cash", "Kale1"], alike) == ["kind:cash (x12)", "kind:kale (x1)"]
    assert describe_sighting("Pier", {"Cash": "Lin"}, [], {"Cash": "cash"}, alike) == "Saw Lin holding 12 cash at Pier."
