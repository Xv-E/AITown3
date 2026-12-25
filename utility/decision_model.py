"""
Model Studio 的 decision-model：不写字，只做判断（选一个 / 是不是 / 打几分），一次前向，几十毫秒。

接口不是 chat.completions，是 POST {workspace host}/compatible-mode/v1/systemone：
  请求 {"model": "decision-model", "state": <要判断的东西>, "questions": {id: {type, instructions, criteria}}}
  回答 {"answers": {id: {"type": "choice", "choice": "...", "confidence": .., "probabilities": {..}}
                       | {"type": "noul", "noul": P(是)}
                       | {"type": "score", "score": .., ...}}}

配置（.env）：
  DECISION_MODEL_URL=https://<WorkspaceId>.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/systemone
  或 DASHSCOPE_WORKSPACE_ID=<WorkspaceId>（+ 可选 DASHSCOPE_REGION，默认 ap-southeast-1）
  DECISION_MODEL=0 关掉；DECISION_MODEL_TIMEOUT 秒（默认 8）
key 同主模型（DASHSCOPE_API_KEY / OPENAI_API_KEY）。

没配 / 关了 / 出错：ask() 返回 None，调用方照旧走原来的办法（规则 / 主模型）。
"""

from __future__ import annotations

import json
import contextlib
import contextvars
import logging
import os
import threading
from typing import Any, Dict, List, Optional

from env_loader import load_project_env

load_project_env()

logger = logging.getLogger(__name__)

MODEL = "decision-model"
_client = None
_lock = threading.Lock()


def endpoint() -> str:
    url = (os.getenv("DECISION_MODEL_URL") or "").strip()
    if url:
        return url
    ws = (os.getenv("DASHSCOPE_WORKSPACE_ID") or "").strip()
    if not ws:
        return ""
    region = (os.getenv("DASHSCOPE_REGION") or "ap-southeast-1").strip()
    return f"https://{ws}.{region}.maas.aliyuncs.com/compatible-mode/v1/systemone"


_off: "contextvars.ContextVar[bool]" = contextvars.ContextVar("decision_model_off", default=False)


@contextlib.contextmanager
def switched_off(off: bool = True):
    """这段里不问它（规则模式：agent/game_loop.py）。"""
    token = _off.set(off or _off.get())
    try:
        yield
    finally:
        _off.reset(token)


def available() -> bool:
    if _off.get():
        return False
    if os.getenv("DECISION_MODEL", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    from model_instances import get_dashscope_api_key

    return bool(endpoint() and get_dashscope_api_key())


def _http():
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                import httpx

                t = float(os.getenv("DECISION_MODEL_TIMEOUT", "8"))
                _client = httpx.Client(timeout=httpx.Timeout(t, connect=5.0))
    return _client


def _trace(**kwargs) -> None:
    try:
        import sys
        from pathlib import Path

        web_path = str(Path(__file__).resolve().parent.parent / "web")
        if web_path not in sys.path:
            sys.path.insert(0, web_path)
        from llm_trace import record_llm_trace

        record_llm_trace(kind="decision", **kwargs)
    except Exception:  # noqa: BLE001
        pass


def ask(state: Any, questions: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Dict[str, Any]]]:
    """问一次，回 {question_id: answer}；没配 / 出错是 None。"""
    if not available() or not questions:
        return None
    from model_instances import get_dashscope_api_key

    body = {"model": MODEL, "state": state, "questions": questions}
    prompt = json.dumps(body, ensure_ascii=False)
    try:
        r = _http().post(endpoint(), json=body, headers={"Authorization": f"Bearer {get_dashscope_api_key()}"})
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
        answers = r.json().get("answers")
        if not isinstance(answers, dict):
            raise RuntimeError(f"no answers: {r.text[:300]}")
    except Exception as e:  # noqa: BLE001
        logger.warning("decision-model failed: %s", e)
        _trace(prompt=prompt, raw="", ok=False, error=str(e))
        return None
    _trace(prompt=prompt, raw=json.dumps(answers, ensure_ascii=False), ok=True, parsed=answers)
    return answers


def choose(state: Any, instructions: str, options: Dict[str, str]) -> Optional[str]:
    """从 options（名字 → 说明）里挑一个；挑不出是 None。"""
    got = ask(state, {"pick": {"type": "choice", "instructions": instructions, "criteria": options}})
    pick = str(((got or {}).get("pick") or {}).get("choice") or "")
    return pick if pick in options else None


def yes_prob(state: Any, instructions: str) -> Optional[float]:
    """P(是)，0..1；问不到是 None。"""
    got = ask(state, {"yes": {"type": "noul", "instructions": instructions}})
    try:
        return float(((got or {}).get("yes") or {})["noul"])
    except (KeyError, TypeError, ValueError):
        return None


def lines_text(lines: List[Dict[str, Any]]) -> str:
    return "\n".join(f'{ln.get("speaker")}: {str(ln.get("text") or "").strip()}'
                     for ln in lines if isinstance(ln, dict) and str(ln.get("text") or "").strip())
