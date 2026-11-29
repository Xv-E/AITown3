"""
工具调用循环 — 让 LLM 在说话 / 做决定前自己去查（物品、记忆、关系……），而不是把一切预先塞进 prompt。

    模型 → 想查什么（tool_calls） → 我们执行（只读） → 结果交回 → … → 最终答案（文本 / JSON）

有轮数上限和总时限：用完了就去掉工具再问一次，逼它直接作答。
任何一步出错都抛给调用方，由调用方退回原来的单次 prompt 路径。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

MAX_RESULT_CHARS = 1200


@dataclass
class Tool:
    name: str
    description: str
    parameters: Dict[str, Any]
    fn: Callable[..., Any]

    def schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }


@dataclass
class LoopResult:
    text: str
    steps: List[Dict[str, Any]] = field(default_factory=list)  # 每次工具调用：name / args / result / ms
    rounds: int = 0
    forced_final: bool = False


def _params(props: Optional[Dict[str, str]] = None, required: Optional[List[str]] = None) -> Dict[str, Any]:
    """{参数名: 说明} → JSON schema（参数都是字符串）。"""
    props = props or {}
    return {
        "type": "object",
        "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
        "required": list(required if required is not None else props),
    }


def _compact(raw_args: str) -> str:
    try:
        return json.dumps(json.loads(raw_args or "{}"), ensure_ascii=False, separators=(",", ":"))
    except (json.JSONDecodeError, TypeError):
        return str(raw_args or "").strip()


def _run_tool(tools: Dict[str, Tool], name: str, raw_args: str) -> str:
    tool = tools.get(name)
    if tool is None:
        return f"error: no tool named {name}"
    try:
        args = json.loads(raw_args or "{}")
        if not isinstance(args, dict):
            args = {}
    except json.JSONDecodeError:
        args = {}
    allowed = set((tool.parameters.get("properties") or {}).keys())
    args = {k: str(v) for k, v in args.items() if k in allowed}
    try:
        out = tool.fn(**args)
    except Exception as e:  # noqa: BLE001
        logger.debug("tool %s failed: %s", name, e)
        return f"error: {e}"
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    return text[:MAX_RESULT_CHARS] or "(nothing)"


def run_tool_loop(
    prompt: str,
    tools: List[Tool],
    *,
    system: str = "",
    max_rounds: int = 2,
    time_budget: float = 20.0,
    max_tokens: Optional[int] = None,
    timeout: Optional[float] = None,
    chat: Optional[Callable[..., Dict[str, Any]]] = None,
    final_note: str = "",
) -> LoopResult:
    """max_rounds：最多几轮工具调用（之后一轮不带工具，必须作答）。
    final_note：最后一轮的提醒（如「回答对方刚说的话」），免得查完资料就跑题。chat 可注入（测试用）。"""
    if chat is None:
        from model_instances import chat_with_tools as chat

    by_name = {t.name: t for t in tools}
    schemas = [t.schema() for t in tools]
    messages: List[Dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    result = LoopResult(text="")
    t0 = time.perf_counter()

    for rnd in range(max_rounds + 1):
        out_of_budget = time.perf_counter() - t0 > time_budget
        final = rnd >= max_rounds or out_of_budget
        if final and rnd:
            result.forced_final = True
            messages.append({"role": "user", "content": (
                (f"{final_note}\n" if final_note else "")
                + "Stop looking things up. Reply now with ONLY the JSON object described in the first message, "
                "exactly in that format. Spoken words go only in the text fields; put nothing else there."
            )})
        if final:
            # 历史里已有工具调用时仍带上 schema，但禁止再调用
            extra = {"tool_choice": "none"} if rnd else {}
            reply = chat(messages, schemas if rnd else [], max_tokens=max_tokens, timeout=timeout, **extra)
        else:
            reply = chat(messages, schemas, max_tokens=max_tokens, timeout=timeout)
        result.rounds = rnd + 1
        calls = reply.get("tool_calls") or []
        if not calls or final:
            result.text = reply.get("content") or ""
            return result
        messages.append({
            "role": "assistant",
            "content": reply.get("content") or "",
            "tool_calls": [
                {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in calls
            ],
        })
        for c in calls:
            ts = time.perf_counter()
            text = _run_tool(by_name, c["name"], c["arguments"])
            result.steps.append({
                "round": rnd + 1,
                "name": c["name"],
                "args": _compact(c["arguments"]),
                "result": text[:400],
                "ms": round((time.perf_counter() - ts) * 1000, 1),
            })
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": text})
    return result
