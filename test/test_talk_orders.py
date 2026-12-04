"""在对话里点菜：规则 talk_offer 进对话提示词，NPC 答应了（agree）就由规则 after(agreed(...)) 把单写上。"""

import json

import pytest

pytest.importorskip("pyswip")


@pytest.fixture
def lab(world, monkeypatch):
    from director import build_from_blueprint, load_world

    monkeypatch.delenv("AITOWN_CONTENT_PACKS", raising=False)
    build_from_blueprint(world, load_world("lab"), clear=True)
    import llm_service

    import llm_router

    monkeypatch.setattr(llm_service, "get_llm_status", lambda: {"available": True})
    monkeypatch.setattr(llm_router, "primary_available", lambda: True)
    return world


def _talk(world, monkeypatch, reply, message="Could you make me a kale stew?"):
    import dialogue_service as ds

    prompts = []

    def fake_llm(prompt):
        prompts.append(prompt)
        return json.dumps(reply), {"provider": "test"}

    monkeypatch.setattr(ds, "_invoke_dialogue_primary", fake_llm)
    out = ds.generate_talk_dialogue(world, "Keeper", "Ada", "Yard", player_message=message)
    ds.apply_talk_dialogue(world, out, "Keeper", "Ada", "Yard", player_message=message)
    return out, prompts


def _order(world):
    (row,) = world.run_query("MATCH (k:Person {name: 'Keeper'}) RETURN k.order AS o, k.order_from AS f")
    return row["o"] or "", row["f"] or ""


def test_ada_agrees_in_a_talk_and_the_order_is_placed(lab, monkeypatch):
    out, prompts = _talk(lab, monkeypatch, {
        "lines": [{"speaker": "Ada", "text": "Kale stew? Of course, I'll get it going."}],
        "trust_delta": 0, "mood": "busy", "agree": "kale_stew",
    })
    assert "- kale_stew: make kale_stew (stew) for Keeper" in prompts[0]
    assert '"agree":""' in prompts[0]
    assert out.get("agreed") == "kale_stew"
    assert _order(lab) == ("kale_stew", "Ada")

    import rulebook

    (g,) = [g for g in rulebook.want(lab, "Ada") if g.get("source") == "order"]
    assert g["target_entity"] == "pick_up" and g["args"][0].startswith("Kale")
    assert rulebook.offers(lab, "Ada", "Keeper") == [], "one order at a time"


def test_a_promise_not_on_the_list_or_no_promise_changes_nothing(lab, monkeypatch):
    _talk(lab, monkeypatch, {"lines": [{"speaker": "Ada", "text": "Bread? We have no wheat."}],
                             "trust_delta": 0, "agree": "bread"}, message="Bake me bread?")
    assert _order(lab) == ("", "")
    _talk(lab, monkeypatch, {"lines": [{"speaker": "Ada", "text": "Maybe later."}], "trust_delta": 0, "agree": ""})
    assert _order(lab) == ("", "")
