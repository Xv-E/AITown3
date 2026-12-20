"""依赖（agent/deps.py）：托出去的子约定挂在父那一步下面、父那条等它；不再需要时往下撤；
太深 / 绕回来的不挂；自己补的一步办完原来那条接着办；别人答应给的东西一份只指望一次，靠不住的人答应的多算代价。
在 Neo4j 测试库上跑（diner 世界）。"""

from __future__ import annotations

import pytest


@pytest.fixture
def town(world):
    import npc_lab  # noqa: F401  (sys.path)
    from director import build_from_blueprint

    build_from_blueprint(world, npc_lab.load_blueprint("diner", None), clear=True)
    return world


@pytest.fixture(autouse=True)
def _paths():
    import sys
    from pathlib import Path

    p = str(Path(__file__).resolve().parents[1] / "scripts")
    if p not in sys.path:
        sys.path.insert(0, p)


def _oskar_owes_produce(world):
    """Traveller 托 Oskar 弄两筐菜（一笔约定），返回 (约定, Oskar 那条待办的 key)。"""
    import deals
    import todos

    d, why = deals.make(world, ["Traveller", "Oskar"], [deals.term("give", "Oskar", "Traveller", what="produce", count=2)],
                        now=0)
    assert d, why
    t = next(x for x in todos.load(world, "Oskar") if x.get("deal") == d["id"])
    return d, todos.key(t)


def _oskar_asks_bo(world, since=1.0):
    import deals

    d, why = deals.make(world, ["Oskar", "Bo"], [deals.term("give", "Bo", "Oskar", what="produce", count=2)], now=since)
    assert d, why
    return d


def test_a_deal_made_for_a_step_hangs_under_it_and_the_step_waits(town):
    import deps
    import quests
    import todos

    parent, key = _oskar_owes_produce(town)
    child = _oskar_asks_bo(town)
    assert deps.link(town, "Oskar", key, child["id"]) == ""
    t = next(x for x in todos.load(town, "Oskar") if todos.key(x) == key)
    assert t["blocked_by"] == [{"deal": child["id"], "for": "Oskar", "kind": "sub"}]
    assert not todos.doable_now(t) and not any(c.get("todo_key") == key for c in todos.candidates(town, "Oskar"))
    assert "waiting on: Bo: produce" in " ".join(todos.lines(town, "Oskar"))
    assert [d["id"] for d in deps.children(town, parent["id"])] == [child["id"]]
    view = next(v for v in quests.for_player(town, "Traveller") if v["id"] == parent["id"])
    assert any("Bo" in s for s in view["steps"][0]["subs"])


def test_when_the_sub_deal_comes_through_the_step_is_free_again(town):
    import deals
    import deps
    import todos

    _, key = _oskar_owes_produce(town)
    child = _oskar_asks_bo(town)
    deps.link(town, "Oskar", key, child["id"])
    town.run_query("MATCH (o:Person {name:'Oskar'}) MATCH (i:Item) WHERE i.name IN ['Produce3','Produce4'] "
                   "MATCH (:Person {name:'Bo'})-[r:HAS_ITEM]->(i) DELETE r MERGE (o)-[:HAS_ITEM]->(i)")
    deals.check(town, "Bo", now=2)
    got = deps.sweep(town, "Oskar")
    assert [(s["status"], s["ref"]["deal"]) for s in got["settled"]] == [("done", child["id"])]
    t = next(x for x in todos.load(town, "Oskar") if todos.key(x) == key)
    assert not t.get("blocked_by") and todos.doable_now(t)


def test_a_sub_deal_that_falls_through_frees_the_step_and_is_counted(town):
    import deals
    import deps
    import todos

    _, key = _oskar_owes_produce(town)
    child = _oskar_asks_bo(town)
    deps.link(town, "Oskar", key, child["id"])
    bo_todo = next(x for x in todos.load(town, "Bo") if x.get("deal") == child["id"])
    deals.on_settled(town, "Bo", bo_todo, "dropped")
    got = deps.sweep(town, "Oskar")
    assert got["settled"][0]["status"] == "broken"
    t = next(x for x in todos.load(town, "Oskar") if todos.key(x) == key)
    assert not t.get("blocked_by") and t["bridge_fails"] == 1


def test_calling_off_the_parent_calls_off_what_was_set_going_for_it(town):
    import deals
    import deps
    import todos

    parent, key = _oskar_owes_produce(town)
    child = _oskar_asks_bo(town)
    deps.link(town, "Oskar", key, child["id"])
    deals.call_off(town, parent["id"], "Traveller", why="changed my mind")
    got = deps.sweep(town, "Oskar")
    assert [d["deal"] for d in got["dropped"]] == [child["id"]]
    assert deals.load(town, child["id"])["status"] == "off"
    assert not any(x.get("deal") == child["id"] for x in todos.load(town, "Bo"))  # Bo 那条也撤了


def test_no_hanging_a_deal_that_goes_round_in_a_circle_or_too_deep(town):
    import deals
    import deps
    import todos

    parent, key = _oskar_owes_produce(town)
    back, _ = deals.make(town, ["Oskar", "Traveller"], [deals.term("give", "Traveller", "Oskar", what="produce", count=2)],
                         now=3)
    assert "circle" in deps.link(town, "Oskar", key, back["id"])
    # 一层一层往下托：Traveller → Oskar → Bo → Lin → Ren（第四层不挂）
    child = _oskar_asks_bo(town)
    assert deps.link(town, "Oskar", key, child["id"]) == ""
    bo_key = todos.key(next(x for x in todos.load(town, "Bo") if x.get("deal") == child["id"]))
    d3, _ = deals.make(town, ["Bo", "Lin"], [deals.term("give", "Lin", "Bo", what="produce", count=2)], now=4)
    assert deps.link(town, "Bo", bo_key, d3["id"]) == ""
    lin_key = todos.key(next(x for x in todos.load(town, "Lin") if x.get("deal") == d3["id"]))
    d4, _ = deals.make(town, ["Lin", "Ren"], [deals.term("give", "Ren", "Lin", what="produce", count=2)], now=5)
    assert "line of favours" in deps.link(town, "Lin", lin_key, d4["id"])


def test_a_step_of_her_own_first_then_the_to_do_goes_on(town):
    import deps
    import todos

    _, key = _oskar_owes_produce(town)
    b = deps.add_bridge(town, "Oskar", key, {"goal": "Go to location", "target_entity": "Market"}, now=1)
    assert b and not b.get("for") and b["parent_todo"] == key
    assert todos.text(b) and "(a step you set yourself" in " ".join(todos.lines(town, "Oskar"))
    assert todos.mark_done(town, "Oskar", todos.key(b))
    done = todos.review(town, "Oskar")
    assert [todos.key(t) for t in done] == [todos.key(b)]
    for t in done:
        assert todos.settle(town, "Oskar", t, "kept") == []  # 自己给自己的：不报给规则
    got = deps.sweep(town, "Oskar")
    assert got["settled"][0]["status"] == "done"
    assert todos.doable_now(next(x for x in todos.load(town, "Oskar") if todos.key(x) == key))


def test_a_step_of_her_own_is_dropped_when_the_to_do_is_gone(town):
    import deals
    import deps
    import todos

    parent, key = _oskar_owes_produce(town)
    b = deps.add_bridge(town, "Oskar", key, {"goal": "Go to location", "target_entity": "Market"}, now=1)
    deals.call_off(town, parent["id"], "Traveller")
    got = deps.sweep(town, "Oskar")
    assert [d.get("todo") for d in got["dropped"]] == [todos.key(b)]
    assert not todos.load(town, "Oskar")


def test_a_promise_is_counted_on_once_and_an_unreliable_one_costs_more(town):
    import contract_types
    import deals
    import deps

    _, key = _oskar_owes_produce(town)
    promise = _oskar_asks_bo(town)  # Bo 答应给 Oskar 两筐菜
    specs = contract_types.await_specs(town, "Oskar")
    assert [s["awaits"] for s in specs] == [promise["id"]] and specs[0]["cost"] == contract_types.WAIT_COST
    deps.block(town, "Oskar", key, {"deal": promise["id"], "for": "Oskar"}, kind="promise")
    assert contract_types.await_specs(town, "Oskar") == []  # 已经指望在别的待办上了
    assert [s["awaits"] for s in contract_types.await_specs(town, "Oskar", besides=key)] == [promise["id"]]
    # Bo 违约过一笔：等他的那份多算
    old, _ = deals.make(town, ["Lin", "Bo"], [deals.term("give", "Bo", "Lin", what="produce", count=1)], now=0.5)
    import todos

    deals.on_settled(town, "Bo", next(x for x in todos.load(town, "Bo") if x.get("deal") == old["id"]), "dropped")
    assert contract_types.broken_by(town, "Bo") == 1
    cost = contract_types.await_specs(town, "Oskar", besides=key)[0]["cost"]
    assert cost == contract_types.WAIT_COST + contract_types.UNRELIABLE_COST


def test_buying_it_back_from_the_one_it_is_for_is_not_planned(town):
    """为 Bo 弄菜（他托的）：规划时不该把"跟 Bo 买菜"排进去（绕回来了）；为别人弄菜时照常可以。"""
    import deals
    import deps
    import todos

    d, _ = deals.make(town, ["Bo", "Oskar"], [deals.term("pay", "Bo", "Oskar", cash=3),
                                              deals.term("give", "Oskar", "Bo", what="produce", count=2, step=2)], now=0)
    key = todos.key(next(x for x in todos.load(town, "Oskar") if x.get("deal") == d["id"]))
    want = [{"op": "has_item", "person": "Oskar", "item": "kind:produce", "count": 2}]
    assert "circle" in deps.would_refuse(town, "Oskar", key, "Bo", want)
    assert deps.would_refuse(town, "Oskar", key, "Lin", want) == ""
    assert deps.would_refuse(town, "Oskar", "", "Bo", want) == ""  # 不是替哪条办的：不管
