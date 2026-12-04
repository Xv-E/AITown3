"""对话里的承诺：她答应给你弄一样东西（回话的 promise），就挂一张她接手的委托；
base 包的规则让她想去办（Fulfil request），怎么弄到由规划器自己想（这里用 lab：拿甘蓝、去灶台做炖菜、送来）。"""

import json

import pytest

pytest.importorskip("pyswip")


@pytest.fixture
def lab(world, monkeypatch):
    from director import build_from_blueprint, load_world

    monkeypatch.delenv("AITOWN_CONTENT_PACKS", raising=False)
    build_from_blueprint(world, load_world("lab"), clear=True)
    import llm_router
    import llm_service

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


def _requests(world):
    return world.run_query("MATCH (r:Request) RETURN r.poster AS poster, r.kind AS kind, r.taker AS taker, "
                           "r.reward AS reward, r.status AS status")


def test_a_promise_in_a_talk_becomes_her_errand(lab, monkeypatch):
    out, prompts = _talk(lab, monkeypatch, {
        "lines": [{"speaker": "Ada", "text": "A kale stew? Leave it to me."}],
        "trust_delta": 0, "mood": "busy", "promise": "stew",
    })
    assert '"promise":""' in prompts[0]
    assert out.get("promised") == "stew"
    assert _requests(lab) == [{"poster": "Keeper", "kind": "stew", "taker": "Ada", "reward": 0, "status": "open"}]

    import rulebook

    (g,) = [g for g in rulebook.want(lab, "Ada") if g.get("source") == "promise"]
    assert (g["goal"], g["target_entity"]) == ("Fulfil request", "Keeper")
    assert any("You promised to get: stew (for Keeper)" in x for x in rulebook.context(lab, "Ada"))


def test_she_plans_the_cooking_herself(lab, monkeypatch):
    pytest.importorskip("up_fast_downward")
    _talk(lab, monkeypatch, {"lines": [{"speaker": "Ada", "text": "Sure."}], "trust_delta": 0, "promise": "stew"})
    from goal_planner import plan_for_goal

    result = plan_for_goal(lab, "Ada", {"goal": "Fulfil request", "target_entity": "Keeper"})
    assert result.success, result.error
    names = [a for a, _ in result.plan]
    assert names.count("pick_up") == 2 and "craft_kale_stew" in names and names[-1] == "give", result.plan


def test_promising_nothing_or_something_unknown_changes_nothing(lab, monkeypatch):
    _talk(lab, monkeypatch, {"lines": [{"speaker": "Ada", "text": "Maybe later."}], "trust_delta": 0, "promise": ""})
    _talk(lab, monkeypatch, {"lines": [{"speaker": "Ada", "text": "A unicorn? Sure."}], "trust_delta": 0,
                             "promise": "unicorn"}, message="Get me a unicorn")
    assert _requests(lab) == []


def test_handing_it_over_keeps_the_promise(lab, monkeypatch):
    _talk(lab, monkeypatch, {"lines": [{"speaker": "Ada", "text": "Sure."}], "trust_delta": 0, "promise": "stew"})
    lab.run_query("MATCH (k:Person {name: 'Keeper'}) CREATE (k)-[:HAS_ITEM]->(:Item {name: 'Stew9', archetype: 'stew', "
                  "item_kind: 'meal'})")
    from job_board import on_give

    assert "done" in on_give(lab, "Ada", "Keeper", "Stew9")
    assert _requests(lab)[0]["status"] == "done"
    import rulebook

    assert not [g for g in rulebook.want(lab, "Ada") if g.get("source") == "promise"]
