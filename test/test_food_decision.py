"""饿了吃什么：decision-model 从规则找出的几类里挑一类排到最前；危急 / 没配 / 出错照规则排（不连 Neo4j / 网）。"""

from __future__ import annotations

import pytest

import decision_model
import survival


class _World:
    """世界里有 meal / food / canned 各一件，柜台上的 food 卖 1 张。"""

    def __init__(self, kinds=("meal", "food", "canned"), shop=()):
        self.kinds, self.shop = kinds, shop

    def run_query(self, query, **params):
        if "item_kind IN $kinds" in query:
            return [{"kind": k, "arch": "", "d": f"Some {k}.", "name": k} for k in self.kinds if k in params["kinds"]]
        if "IN $nodes" in query:
            return [{"node": n, "kind": n, "name": "Tap"} for n in getattr(self, "nodes", ()) if n in params["nodes"]]
        if "box.shop" in query:
            return [{"kind": k, "price": p, "at": at} for k, p, at in self.shop]
        return []


KINDS = [  # 规则排序：补得多的在前
    {"kind": "meal", "gain": 45.0, "risk": 0.0, "held": False, "here": False},
    {"kind": "food", "gain": 30.0, "risk": 0.0, "held": False, "here": True},
    {"kind": "canned", "gain": 35.0, "risk": 0.0, "held": True, "here": False},
]


def _hungry(monkeypatch, level="low", value=30.0):
    s = {"satiety": value, "satiety_max": 100.0, "satiety_level": level,
         "hydration": 90.0, "hydration_max": 100.0, "hydration_level": "ok", "disease": ""}
    monkeypatch.setattr(survival, "person_survival", lambda w, n: s)
    monkeypatch.setattr(survival, "_consumable_kinds",
                        lambda w, prop, n: [dict(k) for k in KINDS] if prop == "satiety" else [])
    monkeypatch.setattr("money.have", lambda w, n: 1)
    monkeypatch.setattr("dossier._persona", lambda w, n: "thrifty")
    survival._DECIDED.clear()


def _decide(monkeypatch, pick):
    seen = []
    monkeypatch.setattr(decision_model, "available", lambda: True)
    monkeypatch.setattr(decision_model, "choose", lambda state, q, options: (seen.append((state, options)) or pick))
    return seen


def _kinds(goals):
    return [g["item_kind"] for g in goals]


def test_rules_order_without_the_decision_model(monkeypatch):
    _hungry(monkeypatch)
    first = _kinds(survival.survival_goal_candidates(_World(), "Ren"))
    assert first[0] == "meal"


def test_the_decision_model_picks_what_to_eat(monkeypatch):
    _hungry(monkeypatch)
    seen = _decide(monkeypatch, "canned")
    assert _kinds(survival.survival_goal_candidates(_World(), "Ren")) == ["canned", "meal", "food"]
    state, options = seen[0]
    assert state["cash"] == 1 and state["personality"] == "thrifty" and "30/100" in state["condition"]
    assert set(options) == {"meal", "food", "canned"}
    assert "in hand" in options["canned"] and "right here" in options["food"] and "elsewhere" in options["meal"]


def test_same_situation_is_asked_once(monkeypatch):
    _hungry(monkeypatch)
    seen = _decide(monkeypatch, "food")
    survival.survival_goal_candidates(_World(), "Ren")
    survival.survival_goal_candidates(_World(), "Ren")
    assert len(seen) == 1


@pytest.mark.parametrize("pick", [None, "dance"])
def test_no_or_unknown_answer_keeps_the_rules(monkeypatch, pick):
    _hungry(monkeypatch)
    _decide(monkeypatch, pick)
    assert _kinds(survival.survival_goal_candidates(_World(), "Ren"))[0] == "meal"


def test_starving_keeps_the_rules(monkeypatch):
    _hungry(monkeypatch, level="critical", value=5.0)
    seen = _decide(monkeypatch, "meal")
    assert _kinds(survival.survival_goal_candidates(_World(), "Ren"))[0] == "canned"  # 手上的先吃
    assert not seen


def test_prices_come_from_buy_interactions(monkeypatch):
    from types import SimpleNamespace

    import world_interactions as wi

    inters = [SimpleNamespace(target="StewCounter", label="Buy a bowl of stew (2 cash)", arch="bowl_of_stew"),
              SimpleNamespace(target="Bakery", label="Buy a loaf (1 cash)", arch="loaf"),
              SimpleNamespace(target="Well", label="Draw water", arch="water")]
    monkeypatch.setattr(wi, "list_interactions", lambda: inters)
    monkeypatch.setattr(wi, "use_label", lambda i: i.label)
    monkeypatch.setattr(wi, "spawned_archetype", lambda i: i.arch)
    monkeypatch.setattr(wi, "target_location", lambda w, t: {"StewCounter": "Diner", "Bakery": "Square"}.get(t))
    assert survival._prices(_World()) == {"food": (1, "Square")}  # 一碗汤和一条面包都是 food：取便宜的


def test_only_kinds_in_this_world_are_offered(monkeypatch):
    _hungry(monkeypatch)
    seen = _decide(monkeypatch, "meal")
    survival.survival_goal_candidates(_World(kinds=("meal", "food")), "Ren")
    assert set(seen[0][1]) == {"meal", "food"}  # 罐头这个世界没有
    assert seen[0][1]["meal"].startswith("Some meal")


def test_one_real_kind_is_not_a_choice(monkeypatch):
    _hungry(monkeypatch)
    seen = _decide(monkeypatch, "food")
    assert _kinds(survival.survival_goal_candidates(_World(kinds=("meal",)), "Ren"))[0] == "meal"
    assert not seen


def test_shop_counter_price_is_shown(monkeypatch):
    _hungry(monkeypatch)
    monkeypatch.setattr(survival, "_consumable_kinds", lambda w, prop, n: [
        dict(KINDS[0]), {"kind": "food", "gain": 30.0, "risk": 0.0, "held": False, "here": False}] if prop == "satiety" else [])
    seen = _decide(monkeypatch, "food")
    survival.survival_goal_candidates(_World(shop=[("food", 1, "Diner")]), "Ren")
    assert "sold for 1 cash at Diner" in seen[0][1]["food"]


def test_a_kind_from_a_gathering_node_is_offered(monkeypatch):
    _hungry(monkeypatch)
    seen = _decide(monkeypatch, "food")
    w = _World(kinds=("meal",))
    w.nodes = ("rubble",)  # 废墟里能翻出罐头（content/base 的 gather_scavenge_food）
    survival.survival_goal_candidates(w, "Ren")
    assert set(seen[0][1]) == {"meal", "canned"}
    assert "get one at the Tap" in seen[0][1]["canned"]
