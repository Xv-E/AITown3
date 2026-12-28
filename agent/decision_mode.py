"""谁替 NPC 拿主意：一个开关，两档：rules / voice。

  rules  规则拿主意，说话用固定句式；一个模型都不调
  voice  规则拿主意，说话归大模型：说什么由规则推出来（标签），当提示词的主要内容；大模型用工具查过，
         再用自己的话说（talk_agent.py），改不了事实。跟玩家聊也一样，先由它把玩家打的字翻成标签（player_talk.py）；
         关系档案的总结也由它写，规则不看它给的称呼（dossier.py）；
         大目标和分几个阶段也由它想，凭人设和经历（ambition.py），
         每一步怎么办仍由规则和规划器定
  llm    以前的第三档（每一步都问大模型），不再开放：请求里写 llm 就是 voice。代码里还留着，只有直接设 GameLoop.force_mock = False 才走得到

GameLoop.mode 就是这一档，模拟跑着也能换。换的只是主意，下面这些只在 rules / voice 里替 NPC 定：
  - 办哪件：先办自己清单上卡着的事，走不通才闲逛（GameLoop._try_routine_policy、profile_planner.py）
  - 卡住了：顺着哪条线索去读、去问、去找、去买（GameLoop._follow_lead）；llm 里只把线索告诉她
  - 说什么、答不答应：标签（talk_tags.compose / decide）；llm 里由大模型谈，谈成的约定照样要核对
世界的规矩不归这个开关管，两档都一样：只知道自己见过听过的（knowledge.py）、成交要在场要付得起
（contract_types.place）、饿渴、日程、物品的规则。

AITOWN3_FREE_TALK 单独管 NPC 之间怎么说话：不设 = 跟着这个开关；1 = 总是大模型自由说（没有模型就没有台词）；
0 = 总是标签定内容，voice / llm 档里大模型只把说好的话换成各人的口吻（talk_tags.translate），不用工具。
"""

from __future__ import annotations

import os
from typing import Any

RULES, VOICE, LLM = "rules", "voice", "llm"
MODES = (RULES, VOICE)  # 能选的

TAGS, REWORDED, GUIDED, FREE = "tags", "reworded", "guided", "free"
BY_TAGS = (REWORDED, GUIDED)  # 说什么由标签定，怎么说归大模型


def parse(mode: Any, *, use_llm: bool = False) -> str:
    """请求里的模式；没写的照老参数 use_llm。llm 是 voice 的旧名字。写错了报 ValueError。"""
    m = str(mode or "").strip().lower()
    if not m:
        return VOICE if use_llm else RULES
    if m == LLM:
        return VOICE
    if m not in MODES:
        raise ValueError(f"Unknown decision mode '{mode}'. Use one of: {', '.join(MODES)}")
    return m


def talk_style(mode: str) -> str:
    """这一档里 NPC 之间怎么说话：tags（直接摆标签，不造句）/ reworded（大模型换说法）/ guided（标签是主要内容，大模型查了再说）/ free（大模型自由说）。"""
    env = os.getenv("AITOWN3_FREE_TALK", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return FREE
    if mode == RULES:
        return TAGS
    if env in ("0", "false", "no", "off"):
        return REWORDED
    return GUIDED if mode == VOICE else FREE
