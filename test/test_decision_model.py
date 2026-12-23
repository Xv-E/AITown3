"""decision-model 客户端：地址怎么拼、回答怎么读、出错 / 没配时回 None（不连网）。"""

from __future__ import annotations

import decision_model as dm


class _Resp:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, str(data)

    def json(self):
        return self._data


class _Http:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def post(self, url, json=None, headers=None):
        self.calls.append((url, json))
        return self.resp


def _on(monkeypatch, resp):
    monkeypatch.setenv("DECISION_MODEL", "1")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    monkeypatch.delenv("DECISION_MODEL_URL", raising=False)
    monkeypatch.setenv("DASHSCOPE_WORKSPACE_ID", "ws-123")
    http = _Http(resp)
    monkeypatch.setattr(dm, "_http", lambda: http)
    return http


def test_endpoint_is_built_from_the_workspace(monkeypatch):
    monkeypatch.delenv("DECISION_MODEL_URL", raising=False)
    monkeypatch.setenv("DASHSCOPE_WORKSPACE_ID", "ws-123")
    monkeypatch.delenv("DASHSCOPE_REGION", raising=False)
    assert dm.endpoint() == "https://ws-123.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/systemone"
    monkeypatch.setenv("DECISION_MODEL_URL", "https://x/systemone")
    assert dm.endpoint() == "https://x/systemone"


def test_off_by_default_in_tests():
    assert not dm.available()
    assert dm.ask("s", {"q": {"type": "noul"}}) is None


def test_choose_reads_the_choice(monkeypatch):
    http = _on(monkeypatch, _Resp(200, {"answers": {"pick": {"type": "choice", "choice": "chop"}}}))
    assert dm.choose("state", "which?", {"chop": "Chop it", "kick": "Kick it"}) == "chop"
    url, body = http.calls[0]
    assert url.endswith("/systemone") and body["model"] == "decision-model"
    assert body["questions"]["pick"]["criteria"] == {"chop": "Chop it", "kick": "Kick it"}


def test_choose_rejects_an_unknown_option(monkeypatch):
    _on(monkeypatch, _Resp(200, {"answers": {"pick": {"type": "choice", "choice": "dance"}}}))
    assert dm.choose("state", "which?", {"chop": "Chop it"}) is None


def test_yes_prob_and_errors(monkeypatch):
    _on(monkeypatch, _Resp(200, {"answers": {"yes": {"type": "noul", "noul": 0.83}}}))
    assert dm.yes_prob("state", "deal?") == 0.83
    _on(monkeypatch, _Resp(400, {"error": "bad"}))
    assert dm.yes_prob("state", "deal?") is None


def test_item_action_pick_uses_the_choice_then_falls_back(monkeypatch):
    from types import SimpleNamespace

    import item_interact

    acts = [SimpleNamespace(id="kick_x", label="Kick it"), SimpleNamespace(id="chop_x", label="Chop it")]
    monkeypatch.setattr(item_interact, "_parse_json_obj", lambda raw: {})
    import llm_router
    monkeypatch.setattr(llm_router, "invoke_primary", lambda *a, **k: "")
    monkeypatch.setattr(dm, "choose", lambda *a, **k: "kick_x")
    assert item_interact._pick_action_id(None, "Ren", "log", acts, force_mock=False) == "kick_x"
    monkeypatch.setattr(dm, "choose", lambda *a, **k: None)
    assert item_interact._pick_action_id(None, "Ren", "log", acts, force_mock=False) == "chop_x"
