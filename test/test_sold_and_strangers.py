"""跑出来的（lab_star_room）：外来人一下船就知道市场里有把银钥匙；卖掉的钥匙还一直想着卖；跟别人要自己手上的镜片。
在 Neo4j 测试库上跑。"""

from __future__ import annotations

from types import SimpleNamespace as NS

from test_dead_ends import _put
from test_purpose import _hand, town  # noqa: F401
from test_star_room import bp  # noqa: F401

SELL = {"goal": "Perform action", "target_entity": "sell", "args": ["silver_key", "Nora"]}


def _trade(w, who):
    from prompt_builder import PromptBuilder

    b = PromptBuilder.__new__(PromptBuilder)
    b.world = w
    return b._get_trade_text(NS(name=who))  # noqa: SLF001


def _buy(w, who, monkeypatch):
    """who 在 Milo 面前按规则买下银钥匙（真的走一遍约定）；返回写下的记忆。"""
    import contract_types
    import rulebook

    notes = []
    monkeypatch.setattr(rulebook, "_memory", [NS(add=lambda name, text, **kw: notes.append((name, text)))])
    rulebook.after(w, "rest", {"c": "Milo"}, at=1.0)  # 上架
    _put(w, who, "Market")
    deal, said = contract_types.place(w, who, "Milo", contract_types.thing_goal(who, "silver_key"), now=2.0)
    assert deal, said
    rulebook.after(w, "rest", {"c": who}, at=3.0)
    assert w.run_query("MATCH (p:Person)-[:HAS_ITEM]->(:Item {name: 'SilverKey'}) RETURN p.name AS n") == [{"n": who}]
    return notes


def test_a_stranger_knows_only_where_she_stands(town):
    from knowledge import load_knowledge

    k = load_knowledge(town, "Nora")
    assert {"Quay", "Market", "Lighthouse"} <= k.places, "she sees there are ways on"
    assert "SilverKey" not in k.items and "LampDoor" not in k.items and not k.doors
    assert "SilverKey" in load_knowledge(town, "Hanna").items, "locals know what is next door"


def test_goods_are_listed_once_she_knows_of_them(town):
    import knowledge
    import rulebook

    rulebook.after(town, "rest", {"c": "Milo"}, at=1.0)
    assert "Milo" not in _trade(town, "Nora") and "SilverKey" not in _trade(town, "Nora")
    assert "Milo sells: SilverKey" in _trade(town, "Hanna")
    _put(town, "Nora", "Market")
    knowledge.observe(town, "Nora", "Market", places=True)
    assert "Milo sells: SilverKey" in _trade(town, "Nora")


def test_what_he_restocked_since_is_still_listed(town):
    """上次见他在卖这一类：现在手上是另一件，也还是知道他卖。"""
    import knowledge
    import rulebook

    rulebook.after(town, "rest", {"c": "Milo"}, at=1.0)
    _put(town, "Nora", "Market")
    knowledge.observe(town, "Nora", "Market", places=True)
    knowledge.forget(town, "Nora", ["SilverKey"])
    assert "Milo sells: SilverKey" in _trade(town, "Nora")


def test_once_sold_he_stops_trying_to_sell_it(town, monkeypatch):
    import deps
    import intents
    import todos

    assert intents.ensure(town, "Milo", SELL, now=1.0)
    notes = _buy(town, "Hanna", monkeypatch)
    assert any(n == "Milo" and "You sold SilverKey to Hanna for" in t for n, t in notes), notes
    assert "You already sold your silver_key to Hanna" in _trade(town, "Milo")
    assert len(deps.sweep(town, "Milo")["dropped"]) == 1 and not todos.load(town, "Milo")
    for args in (["silver_key", "Nora"], ["SilverKey"], ["kind:silver_key", "Hanna"]):
        assert not intents.ensure(town, "Milo", dict(SELL, args=args), now=4.0), args
    _hand(town, "SilverKey", "Milo")  # 又回到他手上：可以再卖
    assert intents.ensure(town, "Milo", SELL, now=5.0)


def test_other_wishes_are_kept(town, monkeypatch):
    import intents

    _buy(town, "Hanna", monkeypatch)
    assert intents.ensure(town, "Milo", {"goal": "Collect item", "target_entity": "BrassKey"}, now=4.0)
    assert intents.ensure(town, "Hanna", SELL, now=4.0), "she has it: she may sell it"


def test_she_does_not_ask_for_the_only_one_she_holds(town):
    import dialogue_service as ds

    favor = {"item": "star_lens", "why": "to check the drawing", "reward": ""}
    _hand(town, "StarLens", "Hanna")
    assert ds._checked_favor(town, favor, "Nora", "Hanna")  # noqa: SLF001
    assert "star_lens" in ds._askable(town, "Nora", "Hanna")  # noqa: SLF001
    _hand(town, "StarLens", "Nora")
    assert ds._checked_favor(town, favor, "Nora", "Hanna") is None  # noqa: SLF001
    assert ds._guess_favor(town, ["Please bring me a star lens."], "Nora", "Hanna") is None  # noqa: SLF001
    assert "star_lens" not in ds._askable(town, "Nora", "Hanna")  # noqa: SLF001
    # 她有一封信，世上还有别的信：可以要另一封
    assert ds._checked_favor(town, dict(favor, item="letter"), "Nora", "Hanna")  # noqa: SLF001
