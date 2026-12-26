"""谁替 NPC 拿主意：一个开关，三档。

  rules  规则拿主意，说话用固定句式；一个模型都不调
  voice  规则拿主意，大模型只把说好的话换成各人的口吻（talk_tags.translate），改不了事实；
         跟玩家聊也一样，先由它把玩家打的字翻成标签（player_talk.py），不闲聊；
         关系档案的总结也由它写，规则不看它给的称呼（dossier.py）；
         大目标和分几个阶段也由它想（ambition.py），心里的疑问也由它推出结论（inquiry.py），
         每一步怎么办仍由规则和规划器定
  llm    大模型拿主意：办哪件事、卡住了走哪条路、说什么、答不答应

GameLoop.mode 就是这一档，模拟跑着也能换。换的只是主意，下面这些只在 rules / voice 里替 NPC 定：
  - 办哪件：先办自己清单上卡着的事，走不通才闲逛（GameLoop._try_routine_policy、profile_planner.py）
  - 卡住了：顺着哪条线索去读、去问、去找、去买（GameLoop._follow_lead）；llm 里只把线索告诉她
  - 说什么、答不答应：标签（talk_tags.compose / decide）；llm 里由大模型谈，谈成的约定照样要核对
世界的规矩不归这个开关管，三档都一样：只知道自己见过听过的（knowledge.py）、成交要在场要付得起
（contract_types.place）、饿渴、日程、物品的规则。

AITOWN3_FREE_TALK 单独管 NPC 之间怎么说话：不设 = 跟着这个开关；1 = 总是大模型自由说（没有模型就没有台词）；
0 = 总是标签，llm 档里大模型也只换说法。
"""

from __future__ import annotations

import os
from typing import Any

RULES, VOICE, LLM = "rules", "voice", "llm"
MODES = (RULES, VOICE, LLM)

TAGS, REWORDED, FREE = "tags", "reworded", "free"


def parse(mode: Any, *, use_llm: bool = False) -> str:
    """请求里的模式；没写的照老参数 use_llm。写错了报 ValueError。"""
    m = str(mode or "").strip().lower()
    if not m:
        return LLM if use_llm else RULES
    if m not in MODES:
        raise ValueError(f"Unknown decision mode '{mode}'. Use one of: {', '.join(MODES)}")
    return m


def talk_style(mode: str) -> str:
    """这一档里 NPC 之间怎么说话：tags（直接摆标签，不造句）/ reworded（大模型换说法）/ free（大模型自由说）。"""
    env = os.getenv("AITOWN3_FREE_TALK", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return FREE
    if mode == LLM:
        return REWORDED if env in ("0", "false", "no", "off") else FREE
    return REWORDED if mode == VOICE else TAGS
