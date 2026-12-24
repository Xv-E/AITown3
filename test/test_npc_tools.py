"""NPC 工具调用（agent/npc_tools.py）：参数校验、调用上限、规则拒绝的递东西、成功的递东西、
原生 / JSON 两种协议、对话和决策里的接入。

全部离线：内存里的假世界（只认 give 规则和工具用到的几条查询），假模型按脚本返回工具调用。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("neo4j", "actions", "planner", "agent", "utility", "memory", "director", "web"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

import npc_tools  # noqa: E402
from npc_tools import NpcToolbox, Tool, run_tool_loop, tools_wanted  # noqa: E402

NPC, PLAYER, OTHER = "BigMa", "AhLok", "MrChow"
STALL, SHOP = "TempleStreet", "HerbalShop"


class FakeWorld:
    """够 give 规则（registry → graph_ops）和工具查询用的最小图。"""

    def __init__(self):
        self.people = {
            NPC: {"name": NPC, "role": "npc", "hp": 100, "doing": "selling fish balls"},
            PLAYER: {"name": PLAYER, "role": "player", "is_player": True, "hp": 100},
            OTHER: {"name": OTHER, "role": "npc", "hp": 100},
        }
        self.at = {NPC: STALL, PLAYER: STALL, OTHER: SHOP}
        self.items = {"FishBalls1": {"name": "FishBalls1", "item_kind": "fishballs"},
                      "Watch1": {"name": "Watch1", "item_kind": "watch"}}
        self.holder = {"FishBalls1": NPC, "Watch1": PLAYER}
        for i in range(5):
            name = f"Cash_{NPC}_{i}"
            self.items[name] = {"name": name, "item_kind": "cash"}
            self.holder[name] = NPC
        self.queries = []

    # --- Neo4jWorld 接口 ---
    def get_entity_by_name(self, name, label=None):
        if label in (None, "Person") and name in self.people:
            return self.people[name]
        if label in (None, "Item") and name in self.items:
            return self.items[name]
        if label in (None, "Location") and name in (STALL, SHOP):
            return {"name": name}
        return None

    def link_entities(self, a, a_label, b, b_label, rel):
        if rel == "HAS_ITEM":
            self.holder[b] = a

    def has_relationship(self, *a, **k):
        return False

    def run_query(self, q, **p):
        self.queries.append(q)
        flat = " ".join(q.split())
        if "RETURN properties(n) AS p" in flat:
            src = self.people if ":Person" in flat else self.items
            node = src.get(p.get("name"))
            return [{"p": dict(node)}] if node else []
        if "RETURN p.tools AS t" in flat:
            who = self.people.get(p["n"], {})
            return [{"t": who.get("tools"), "player": bool(who.get("is_player"))}]
        if flat.startswith("MATCH (p:Person {name: $name})-[:LOCATED_AT]->(l:Location)"):
            loc = self.at.get(p["name"])
            return [{"loc": loc}] if loc else []
        if flat.startswith("MATCH (p:Person)-[:HAS_ITEM]->(i:Item {name: $name})"):
            h = self.holder.get(p["name"])
            return [{"holder": h}] if h else []
        if "-[r:HAS_ITEM]->(b:Item {name: $b})" in flat and "DELETE r" in flat:
            if self.holder.get(p["b"]) == p["a"]:
                del self.holder[p["b"]]
            return []
        if "stacks:held" in flat:  # money.have（这里还是旧存档那样一张一个节点：照样数得对）
            return [{"n": sum(1 for i, h in self.holder.items() if h == p["w"] and self.items[i]["item_kind"] == "cash")}]
        if "WHERE c.item_kind = 'cash' RETURN c.name AS name" in flat:
            bills = sorted(i for i, h in self.holder.items() if h == p["n"] and self.items[i]["item_kind"] == "cash")
            return [{"name": b} for b in bills[: p.get("k", 1)]]
        if flat.startswith("MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item) RETURN i.name AS name"):
            return [{"name": i, "kind": self.items[i]["item_kind"]} for i, h in self.holder.items() if h == p["n"]]
        if flat.startswith("MATCH (p:Person)-[:LOCATED_AT]->(:Location {name: $l})"):
            return [{"name": n, "role": self.people[n].get("role", ""), "doing": self.people[n].get("doing", ""),
                     "is_player": bool(self.people[n].get("is_player"))}
                    for n, loc in self.at.items() if loc == p["l"] and n != p["me"]]
        if "RETURN coalesce(p.doing, '') AS d" in flat:
            return [{"d": self.people.get(p["n"], {}).get("doing", "")}]
        return []


class FakeMemory:
    def __init__(self):
        self.added = []

    def add(self, npc, text, **meta):
        self.added.append((npc, text, meta))

    def search(self, npc, query, top_k=5):
        return [{"text": f"{PLAYER} helped me push the cart last week", "metadata": {"type": "event"}}][:top_k]


class Script:
    """假模型：按顺序回放回答；记下每次收到的 messages 和 tools。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages, tools):
        self.seen.append({"messages": [dict(m) for m in messages], "tools": tools})
        if not self.replies:
            raise AssertionError("model called more often than scripted")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def call(name, **args):
    return {"content": "", "tool_calls": [{"id": f"c_{name}", "name": name, "arguments": json.dumps(args)}]}


def say(text):
    return {"content": text, "tool_calls": []}


REPLY = json.dumps({"lines": [{"speaker": NPC, "text": "Here, take these fish balls."}], "trust_delta": 1})


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("NEO4J_URI", "bolt://127.0.0.1:1")
    monkeypatch.setattr(npc_tools, "_native_broken", False)
    monkeypatch.setattr(npc_tools, "CHAT", None)
    # trace 写到 web/llm_trace 的日志里：测试不留痕
    import trace_util

    monkeypatch.setattr(trace_util, "record_trace", lambda **k: "trace-test")


@pytest.fixture
def world():
    return FakeWorld()


def _loop(world):
    """真的 GameLoop（只用它的 _log / get_agent_state），让工具调用记进行为日志。"""
    from game_loop import AgentState, GameLoop

    class Who:
        def __init__(self, name):
            self.name = name

    loop = GameLoop(world, verbose=False)
    loop.agents.append(AgentState(agent=Who(NPC)))
    return loop


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def test_validation_rejects_bad_arguments(world):
    tool = Tool("t", "test", lambda **k: k,
                {"query": {"type": "string"}, "top_k": {"type": "integer"}}, ["query"])
    assert tool.validate({"query": "fish", "top_k": "3"}) == ({"query": "fish", "top_k": 3}, "")
    assert tool.validate('{"query": "fish"}') == ({"query": "fish"}, "")
    assert tool.validate({})[1] == "missing argument: query"
    assert tool.validate({"query": "x", "top_k": "lots"})[1] == "top_k must be an integer"
    assert tool.validate({"query": "x", "rm": "-rf"})[1].startswith("unknown argument")
    assert tool.validate("not json")[1] == "arguments must be a JSON object"
    assert tool.validate({"query": {"nested": 1}})[1] == "query must be a string"

    box = NpcToolbox(world, NPC, phase="talk")
    assert box.call("drop_table", {})["ok"] is False
    assert "unknown tool" in box.call("drop_table", {})["error"]
    assert box.call("give_item", {"item": "FishBalls1"}) == {"ok": False, "error": "missing argument: to"}
    assert world.holder["FishBalls1"] == NPC  # 参数不对时什么都没做


def test_decide_phase_has_no_acting_tools(world):
    assert "give_item" not in NpcToolbox(world, NPC, phase="decide").tools
    assert "give_item" not in NpcToolbox(world, NPC, phase="talk", can_act=False).tools
    box = NpcToolbox(world, NPC, phase="talk")
    assert {"give_item", "give_cash", "search_memory", "recent_history"} <= set(box.tools)
    # 回话 prompt 里已经写了身上带着什么、这里有什么：聊天时不给 check_bag / look_around，决策时给
    assert not {"check_bag", "look_around"} & set(box.tools)
    assert {"check_bag", "look_around"} <= set(NpcToolbox(world, NPC, phase="decide").tools)
    schema = box.tools["give_item"].schema()["function"]
    assert schema["parameters"]["required"] == ["item", "to"]


def test_gate_env_and_per_npc(world, monkeypatch):
    monkeypatch.delenv("AITOWN3_NPC_TOOLS", raising=False)
    assert tools_wanted(world, NPC, "talk") and tools_wanted(world, NPC, "decide"), "on by default"
    assert tools_wanted(world, NPC, "open"), "the opening line counts as talk"
    assert not tools_wanted(world, PLAYER, "talk"), "the player never uses NPC tools"
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "off")
    assert not tools_wanted(world, NPC, "talk")
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "talk")
    assert tools_wanted(world, NPC, "talk") and not tools_wanted(world, NPC, "decide")
    world.people[NPC]["tools"] = "off"  # 每个人自己的设置优先
    assert not tools_wanted(world, NPC, "talk")
    world.people[NPC]["tools"] = True
    assert tools_wanted(world, NPC, "decide")


# ---------------------------------------------------------------------------
# 上限
# ---------------------------------------------------------------------------

def test_step_limit_then_final_answer(world):
    chat = Script([call("check_bag"), call("look_around"), say(REPLY)])
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC, phase="decide"), chat=chat, native=True, max_calls=2)
    assert [c["tool"] for c in run.calls] == ["check_bag", "look_around"]
    assert run.final == REPLY and not run.error
    assert chat.seen[0]["tools"] and chat.seen[1]["tools"]
    assert chat.seen[2]["tools"] is None  # 用完了：最后一次不再给工具
    assert "No more tool calls" in chat.seen[2]["messages"][-1]["content"]
    # 原生协议：每个 tool_call 都有对应的 tool 消息
    msgs = chat.seen[2]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "assistant", "tool", "user"]
    assert msgs[2]["tool_call_id"] == msgs[1]["tool_calls"][0]["id"]
    assert json.loads(msgs[2]["content"])["cash"] == 5


def test_step_limit_model_that_never_stops(world):
    chat = Script([call("check_bag")] * 3)
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC, phase="decide"), chat=chat, native=True, max_calls=2)
    assert len(run.calls) == 2
    assert run.hit_limit and run.final == ""
    assert run.error == "kept calling tools after the limit"


def test_many_calls_in_one_message_are_capped(world):
    many = {"content": "", "tool_calls": [{"id": f"c{i}", "name": "check_bag", "arguments": "{}"} for i in range(4)]}
    chat = Script([many, say(REPLY)])
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC, phase="decide"), chat=chat, native=True, max_calls=2)
    assert len(run.calls) == 2 and run.hit_limit and run.final == REPLY
    tool_msgs = [m for m in chat.seen[1]["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 4  # 超出的也要回一句，协议才完整
    assert json.loads(tool_msgs[-1]["content"])["error"] == "tool limit reached"


def test_acting_tools_capped_per_turn(world):
    box = NpcToolbox(world, NPC)
    for _ in range(npc_tools.MAX_ACTS):
        box.call("give_cash", {"amount": 1, "to": PLAYER})
    out = box.call("give_cash", {"amount": 1, "to": PLAYER})
    assert out["ok"] is False and "already acted" in out["error"]
    assert sum(1 for h in world.holder.values() if h == PLAYER) == 1 + npc_tools.MAX_ACTS


# ---------------------------------------------------------------------------
# 递东西：规则说了算
# ---------------------------------------------------------------------------

def test_give_refused_by_rules(world):
    loop = _loop(world)
    mem = FakeMemory()
    box = NpcToolbox(world, NPC, memory=mem, loop=loop, partner=PLAYER)
    # 不是自己的东西：模型说给也给不了
    out = box.call("give_item", {"item": "Watch1", "to": PLAYER})
    assert out["ok"] is False and "not holding Watch1" in out["refused"]
    assert world.holder["Watch1"] == PLAYER
    # 对方不在场
    out = box.call("give_item", {"item": "FishBalls1", "to": OTHER})
    assert out["ok"] is False and "is not at" in out["refused"]
    assert world.holder["FishBalls1"] == NPC
    # 被拒的尝试也算次数（不能一直试到规则放行为止）
    assert box.call("give_cash", {"amount": 9, "to": PLAYER}) == {"ok": False, "error": "you already acted 2 times this turn"}
    assert box.done == []
    failed = [e for e in loop.agents[0].history if e["kind"] == "failed"]
    assert len(failed) == 2 and failed[0]["action"] == "give" and failed[0]["source"] == "tools"
    assert not any(m[0] == PLAYER for m in mem.added)  # 没给成：玩家那边什么都不记


def test_kept_items_are_marked_and_not_handed_out_unasked(world, monkeypatch):
    """规则 keeps/2（如种地的人留着种子）：check_bag 标出来；没被要就不递，被要了（they_asked=yes）才递。"""
    import rulebook

    monkeypatch.setattr(rulebook, "keeps", lambda w, me: {"FishBalls1"} if me == NPC else set())
    bag = NpcToolbox(world, NPC, phase="decide").call("check_bag", {})
    box = NpcToolbox(world, NPC, partner=PLAYER)
    assert {"name": "FishBalls1", "kind": "fishballs", "still_needed": True} in bag["items"]
    out = box.call("give_item", {"item": "FishBalls1", "to": PLAYER})
    assert out["ok"] is False and "still need FishBalls1" in out["refused"]
    assert world.holder["FishBalls1"] == NPC and box.acts_used == 0  # 没碰世界，不算一次出手
    assert box.call("give_item", {"item": "FishBalls1", "to": PLAYER, "they_asked": "no"})["error"]
    out = box.call("give_item", {"item": "FishBalls1", "to": PLAYER, "they_asked": "yes"})
    assert out["ok"] and world.holder["FishBalls1"] == PLAYER


def test_give_cash_more_than_held_refused(world):
    out = NpcToolbox(world, NPC).call("give_cash", {"amount": 9, "to": PLAYER})
    assert out == {"ok": False, "refused": "you only have $5"}
    out = NpcToolbox(world, NPC).call("give_cash", {"amount": 500, "to": PLAYER})
    assert out["ok"] is False and "at most" in out["refused"]


def test_give_runs_normal_consequences(world, monkeypatch):
    """递东西走和计划里一样的后果：relations.after_action（job_board.on_give 交委托 / 承诺，规则 after/2），
    规则的 notes 回到工具结果，announce 进大事记；然后结算人情。"""
    seen = {}
    import inner_life
    import relations

    def fake_after(w, actor, name, params, at=0.0):
        seen["relations"] = (actor, name, params)
        return {"notes": ["Ma's request for fishballs is done"], "announce": ["news"]}

    monkeypatch.setattr(relations, "after_action", fake_after)
    monkeypatch.setattr(inner_life, "settle_favors", lambda w, memory=None: ["favor kept: fish balls"])
    loop = _loop(world)
    announced = []
    monkeypatch.setattr(loop, "_record_announcements", lambda out: announced.append(out))
    out = NpcToolbox(world, NPC, loop=loop).call("give_item", {"item": "FishBalls1", "to": PLAYER})
    assert out["ok"] and out["notes"] == ["Ma's request for fishballs is done", "favor kept: fish balls"]
    assert seen["relations"] == (NPC, "give", {"giver": NPC, "i": "FishBalls1", "receiver": PLAYER, "l": STALL})
    assert announced and announced[0]["announce"] == ["news"]


def test_give_closes_promise_request(world, monkeypatch):
    """真的 after_action：交到发委托的人手上就调 job_board.on_give（对话里答应的委托也是这样关的）。"""
    import job_board

    gave = []
    monkeypatch.setattr(job_board, "on_give", lambda w, g, r, i, at=0.0: gave.append((g, r, i)) or "")
    out = NpcToolbox(world, NPC).call("give_item", {"item": "FishBalls1", "to": PLAYER})
    assert out["ok"]
    assert gave == [(NPC, PLAYER, "FishBalls1")]


def test_promise_skipped_when_already_handed_over(monkeypatch):
    """回话里已经递过去的东西，同一句里的 promise 不再记一件去弄（不然 NPC 还会去再做一份）。"""
    import combat
    import deals
    import dialogue_service

    posted = []

    def make(world, parties, terms, **k):  # 还要去弄的（没记成已经办完的）才进她的待办
        for n, t in enumerate(terms):
            t.update(n=n, todo=None if t.get("state") == "done" else f"k{n}")
        posted.extend(t["what"] for t in terms if t.get("todo"))
        return {"id": "deal|x", "terms": terms}, "Deal"

    monkeypatch.setattr(deals, "make", make)
    monkeypatch.setattr(combat, "now", lambda w: 0.0)

    class KindWorld:
        def run_query(self, q, **p):
            return [{"n": 1 if p.get("k") == "fishballs" and "FishBalls1" in p.get("names", []) else 0}]

    given = [{"action": "give", "item": "FishBalls1", "to": PLAYER}]
    dialogue_service._keep_promise(KindWorld(), None, {"promise": "fishballs", "given": given}, PLAYER, NPC, STALL)
    assert posted == []
    other = {"promise": "stew", "given": given}
    dialogue_service._keep_promise(KindWorld(), None, other, PLAYER, NPC, STALL)
    assert len(posted) == 1 and other.get("promised") == "stew"


# ---------------------------------------------------------------------------
# 内容包里标了 "talk": true 的动作 → do_<名字>
# ---------------------------------------------------------------------------

# 一个要点名对方的 talk 动作（内容包里现在没有这样的，测试自己加一个）
WAVE = {"name": "wave", "description": "Wave someone here over", "talk": True, "duration": 1.0,
        "params": [{"name": "c", "type": "Person", "source": "self"},
                   {"name": "other", "type": "Person", "source": "people_here"},
                   {"name": "l", "type": "Location", "source": "here"}]}


@pytest.fixture
def wave(monkeypatch):
    from content import get_content

    monkeypatch.setitem(get_content().actions, "wave", WAVE)


def test_talk_actions_become_tools_only_while_replying(world, wave):
    box = NpcToolbox(world, NPC, partner=PLAYER)
    assert {"do_pick_up", "do_drop", "do_wave"} <= set(box.tools)
    assert "do_give" not in box.tools and "do_attack" not in box.tools  # give 有专门的工具；attack 没标
    drop = box.tools["do_drop"]
    assert drop.acts and drop.required == ["i"] and set(drop.params) == {"i"}  # self / here 自动填
    w = box.tools["do_wave"]
    assert w.required == [] and f"omit for {PLAYER}" in w.params["other"]["description"]
    assert not any(n.startswith("do_") for n in NpcToolbox(world, NPC, phase="decide").tools)
    assert not any(n.startswith("do_") for n in NpcToolbox(world, NPC, partner=PLAYER, can_act=False).tools)


def test_talk_action_specs_need_the_flag_and_the_actor_first(monkeypatch):
    import content

    class Fake:
        actions = {
            "wave": {"name": "wave", "talk": True, "params": [{"name": "c", "type": "Person", "source": "self"}]},
            "nap": {"name": "nap", "params": [{"name": "c", "type": "Person", "source": "self"}]},
            "hand": {"name": "hand", "talk": True, "params": [{"name": "c", "type": "Person", "source": "self"}]},
            "odd": {"name": "odd", "talk": True, "params": [{"name": "i", "type": "Item", "source": "held"}]},
        }

        def capability_of(self, name):
            return "give" if name == "hand" else None

    monkeypatch.setattr(content, "get_content", lambda: Fake())
    assert [s["name"] for s in npc_tools.talk_action_specs()] == ["wave"]


def test_talk_action_fills_self_here_and_partner(world, monkeypatch, wave):
    calls = []

    def fake_perform(w, actor, name, args, memory=None, at=0.0, loop=None):
        calls.append((actor, name, list(args)))
        return True, f"{actor} waves {args[1]} over.", ["waved"]

    monkeypatch.setattr(npc_tools, "perform_action", fake_perform)
    mem = FakeMemory()
    loop = _loop(world)
    box = NpcToolbox(world, NPC, memory=mem, loop=loop, partner=PLAYER)
    out = box.call("do_wave", {})
    assert calls == [(NPC, "wave", [NPC, PLAYER, STALL])]
    assert out == {"ok": True, "did": "wave", "with": {"other": PLAYER},
                   "result": f"{NPC} waves {PLAYER} over.", "notes": ["waved"]}
    assert box.done == [{"action": "wave", "args": {"other": PLAYER},
                         "result": f"{NPC} waves {PLAYER} over.", "notes": ["waved"]}]
    assert (PLAYER, f"{NPC} waves {PLAYER} over.") in [(m[0], m[1]) for m in mem.added]
    assert [e["kind"] for e in loop.agents[0].history] == ["done"]
    assert box.call("do_drop", {}) == {"ok": False, "error": "missing argument: i"}
    run_calls = [{"tool": "do_wave", "args": {}, "result": out}]
    assert npc_tools.aside_text(NPC, run_calls, partner=PLAYER) == f"{NPC} did wave (you)."


def test_talk_action_refused_by_rules_changes_nothing(world):
    box = NpcToolbox(world, NPC, partner=PLAYER)
    out = box.call("do_drop", {"i": "Watch1"})  # 不是她的
    assert out["ok"] is False and out["refused"]
    assert world.holder["Watch1"] == PLAYER and box.done == []
    assert box.call("do_drop", {"i": "Watch1"})["ok"] is False
    assert "already acted" in box.call("do_drop", {"i": "FishBalls1"})["error"]  # 被拒的也算次数


def test_dialogue_mentions_talk_actions(world, monkeypatch, wave):
    ds = _quiet_dialogue(monkeypatch)
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "talk")
    monkeypatch.setattr(npc_tools, "perform_action",
                        lambda w, actor, name, args, **k: (True, f"{actor} waves {args[1]} over.", []))
    chat = Script([call("do_wave"), say(REPLY)])
    monkeypatch.setattr(npc_tools, "CHAT", chat)
    out = ds._llm_dialogue(world, PLAYER, NPC, STALL, player_message="Over here?", loop=_loop(world))
    assert out["done"][0]["action"] == "wave" and "given" not in out
    assert out["aside"] == f"{NPC} did wave (you)."


# ---------------------------------------------------------------------------
# 一整轮：查包 → 递东西 → 说话
# ---------------------------------------------------------------------------

def _hand_over_script():
    return [call("search_memory", query="fish balls"), call("give_item", item="FishBalls1", to=PLAYER), say(REPLY)]


def test_give_succeeds_native(world):
    loop = _loop(world)
    mem = FakeMemory()
    chat = Script(_hand_over_script())
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC, memory=mem, loop=loop, partner=PLAYER),
                        chat=chat, native=True)
    assert world.holder["FishBalls1"] == PLAYER
    assert run.mode == "native" and run.final == REPLY
    assert run.done == [{"action": "give", "item": "FishBalls1", "to": PLAYER, "notes": []}]
    assert run.calls[1]["result"] == {"ok": True, "gave": "FishBalls1", "to": PLAYER}
    kinds = [(e["kind"], e.get("tool") or e.get("action")) for e in loop.agents[0].history]
    assert kinds == [("tool", "search_memory"), ("done", "give")]
    assert (PLAYER, f"{NPC} gave you FishBalls1") in [(m[0], m[1]) for m in mem.added]


def test_give_succeeds_json_protocol(world):
    chat = Script([
        say('{"tool": "open_favors", "args": {}}'),
        say('Sure. {"tool": "give_cash", "args": {"amount": 3, "to": "AhLok"}}'),
        say(REPLY),
    ])
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC, partner=PLAYER), chat=chat, native=False)
    assert run.mode == "json" and run.final == REPLY
    assert sum(1 for h in world.holder.values() if h == PLAYER) == 4  # 手表 + 3 张
    assert all(s["tools"] is None for s in chat.seen)
    first = chat.seen[0]["messages"][0]["content"]
    assert '{"tool": "<name>"' in first and "give_cash(amount: integer, to: string)" in first
    assert chat.seen[1]["messages"][-1]["content"].startswith("Result of open_favors:")
    assert "unless you truly need one more tool" in chat.seen[1]["messages"][-1]["content"]


def test_auto_falls_back_to_json_when_tools_unsupported(world):
    chat = Script([
        RuntimeError("Error code: 400 - 'tools' is not supported by this model"),
        say('{"tool": "check_bag", "args": {}}'),
        say(REPLY),
    ])
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC, phase="decide"), chat=chat)
    assert run.mode == "json" and run.final == REPLY and len(run.calls) == 1
    assert npc_tools._native_broken  # 记住了，下次直接 JSON


def test_timeout_does_not_disable_native(world):
    chat = Script([TimeoutError("Request timed out")])
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC), chat=chat)
    assert run.final == "" and "timed out" in run.error
    assert not npc_tools._native_broken


# ---------------------------------------------------------------------------
# 接入：对话回话、决策
# ---------------------------------------------------------------------------

def _quiet_dialogue(monkeypatch):
    import dialogue_service as ds
    import llm_router

    monkeypatch.setattr(llm_router, "primary_available", lambda: True)
    monkeypatch.setattr(ds, "situation_brief", lambda w, n, topic="": "")
    monkeypatch.setattr(ds, "earlier_block", lambda a, b, world=None: "")
    monkeypatch.setattr(ds, "_heart_blocks", lambda *a, **k: ("", ""))
    monkeypatch.setattr(ds, "_record_dialogue_trace", lambda **k: "trace-dialogue")
    return ds


def test_dialogue_reply_can_hand_over(world, monkeypatch):
    ds = _quiet_dialogue(monkeypatch)
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "talk")
    chat = Script(_hand_over_script())
    monkeypatch.setattr(npc_tools, "CHAT", chat)
    monkeypatch.setattr(ds, "_invoke_dialogue_primary", lambda p: pytest.fail("tool reply should be used"))
    loop = _loop(world)
    out = ds._llm_dialogue(world, PLAYER, NPC, STALL, player_message="I'm starving", loop=loop)
    assert out["source"] == "llm"
    assert out["lines"] == [{"speaker": PLAYER, "text": "I'm starving"},
                            {"speaker": NPC, "text": "Here, take these fish balls."}]
    assert out["given"][0]["item"] == "FishBalls1" and world.holder["FishBalls1"] == PLAYER
    assert [c["tool"] for c in out["tool_calls"]] == ["search_memory", "give_item"]
    assert out["tool_mode"] == "native"
    assert out["aside"] == f'{NPC} tried to remember "fish balls" (nothing came to mind), then handed you FishBalls1.'

    # 工具说明放在原 prompt 前面，原来的格式要求原样保留
    prompt = chat.seen[0]["messages"][0]["content"]
    assert prompt.startswith("=== Tools (optional) ===") and prompt.rstrip().endswith("JSON:")
    # 默认不查：身边的东西 prompt 里已经有了；聊天时最多 TALK_CALLS 次
    assert "need no tool at all" in prompt and "never call a tool to re-check them" in prompt
    assert "the recipes you know" in prompt
    assert f"At most {npc_tools.TALK_CALLS};" in prompt


def test_aside_says_what_was_looked_up_and_handed_over():
    calls = [
        {"tool": "search_memory", "args": {"query": "stew"}, "result": {"ok": True, "memories": []}},
        {"tool": "check_bag", "args": {}, "result": {"ok": True, "items": []}},
        {"tool": "check_bag", "args": {}, "result": {"ok": True, "items": []}},
        {"tool": "relationships", "args": {"person": PLAYER}, "result": {"ok": True}},
        {"tool": "give_item", "args": {"item": "Watch1", "to": PLAYER}, "result": {"ok": False, "refused": "not holding Watch1"}},
        {"tool": "give_cash", "args": {"amount": 3, "to": OTHER}, "result": {"ok": True, "gave": "$3"}},
        {"tool": "look_around", "args": {}, "result": {"ok": False, "error": "bad args"}},
    ]
    assert npc_tools.aside_text(NPC, calls, partner=PLAYER) == (
        f'{NPC} tried to remember "stew" (nothing came to mind), then checked their bag, '
        f"then thought about how they stand with you, "
        f"then tried to hand you Watch1 but couldn't (not holding Watch1), then handed {OTHER} $3."
    )
    assert npc_tools.aside_text(NPC, []) == ""


def test_reply_is_one_line_even_if_the_model_gives_two(world, monkeypatch):
    """回话一次一句：prompt 只要 1 行（npc_lines_max），模型多给了也只留第一行。"""
    ds = _quiet_dialogue(monkeypatch)
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "off")
    two = json.dumps({"lines": [{"speaker": NPC, "text": "Fish balls are gone."},
                                {"speaker": NPC, "text": "My old stall burned down, you know."}], "trust_delta": 0})
    seen = []
    monkeypatch.setattr(ds, "_invoke_dialogue_primary", lambda p: (seen.append(p) or two, {"provider": "fake"}))
    out = ds._llm_dialogue(world, PLAYER, NPC, STALL, player_message="Any fish balls?")
    assert out["lines"] == [{"speaker": PLAYER, "text": "Any fish balls?"},
                            {"speaker": NPC, "text": "Fish balls are gone."}]
    assert "1-1 NPC lines" in seen[0] and "don't reuse the wording" in seen[0]
    # 要的东西手上没有但会做：说怎么弄，愿意就答应（promise），别推给对方
    assert "you can still take it on when you know a way" in seen[0] and "If you know no way, don't agree" in seen[0]


def test_empty_memory_search_does_not_read_as_not_knowing(world):
    class NoMemory(FakeMemory):
        def search(self, npc, query, top_k=5):
            return []

    out = NpcToolbox(world, NPC, memory=NoMemory(), partner=PLAYER).call("search_memory", {"query": "stew recipe"})
    assert out["memories"] == [] and "listed in your situation" in out["note"]


def test_dialogue_prefetch_cannot_act(world, monkeypatch):
    ds = _quiet_dialogue(monkeypatch)
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "on")
    chat = Script([call("give_item", item="FishBalls1", to=PLAYER), say(REPLY)])
    monkeypatch.setattr(npc_tools, "CHAT", chat)
    out = ds._llm_dialogue(world, PLAYER, NPC, STALL, player_message="hi", tool_actions=False)
    assert world.holder["FishBalls1"] == NPC  # 预生成：没有「做」类工具
    assert "unknown tool" in out["tool_calls"][0]["result"]["error"]
    assert "given" not in out


def test_dialogue_with_tools_off_is_one_call(world, monkeypatch):
    ds = _quiet_dialogue(monkeypatch)
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "off")
    monkeypatch.setattr(npc_tools, "CHAT", lambda m, t: pytest.fail("tools are off"))
    monkeypatch.setattr(ds, "_invoke_dialogue_primary", lambda p: (REPLY, {"provider": "qwen"}))
    out = ds._llm_dialogue(world, PLAYER, NPC, STALL, player_message="hi")
    assert out["lines"][-1]["text"] == "Here, take these fish balls."
    assert "tool_calls" not in out and world.holder["FishBalls1"] == NPC


def test_decision_consults_memory_and_history(world, monkeypatch):
    from goal_terms import get_all_goal_terms
    from multi_step_decider import MultiStepDecider

    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "decide")
    term = get_all_goal_terms()[0]
    decision = json.dumps({"final_goal": term, "target_entity": PLAYER, "reasoning": "they helped me before",
                           "confidence": 0.8, "contributing_factors": {"priority": 0.7}})
    chat = Script([call("search_memory", query="who helped me"), call("recent_history", limit=3), say(decision)])
    monkeypatch.setattr(npc_tools, "CHAT", chat)

    loop = _loop(world)
    loop._log(loop.agents[0], "done", "work(BigMa)", action="work", args=[NPC], message="sold 3 bowls")

    class Agent:
        name = NPC
        personality = ["warm"]
        values = ["family"]
        background = "runs the fish ball cart"
        goal = ""
        _memory = FakeMemory()
        _tool_loop = loop

        def get_status(self):
            return "fine"

        def get_settings_summary(self):
            return {}

    decider = MultiStepDecider(world, llm=True, memory=None)
    monkeypatch.setattr(decider.prompt_builder, "build_situation_block", lambda a: "")
    monkeypatch.setattr(decider, "_format_valid_entities", lambda who="": PLAYER)
    monkeypatch.setattr(decider, "_invoke_llm_synthesis_json",
                        lambda *a, **k: pytest.fail("tool answer should be used"))
    out = decider._decide_single_shot(Agent())
    goal = out["goal_data"]
    assert goal["goal"] == term and goal["target_entity"] == PLAYER
    assert goal["metadata"]["tools"]["calls"] == ["search_memory", "recent_history"]
    assert goal["metadata"]["tools"]["used_answer"] is True
    # 第二个工具真的读到了行为日志、第一个读到了记忆
    tool_msgs = [m for m in chat.seen[2]["messages"] if m["role"] == "tool"]
    assert "pushed the cart" in tool_msgs[0]["content"] or "push the cart" in tool_msgs[0]["content"]
    assert "sold 3 bowls" in tool_msgs[1]["content"]
    # 决策阶段不能动手
    assert chat.seen[0]["tools"] and "give_item" not in {t["function"]["name"] for t in chat.seen[0]["tools"]}
    assert [e.get("tool") for e in loop.agents[0].history if e["kind"] == "tool"] == ["search_memory", "recent_history"]


def test_decision_falls_back_when_tool_answer_unusable(world, monkeypatch):
    from goal_terms import get_all_goal_terms
    from multi_step_decider import MultiStepDecider

    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "decide")
    monkeypatch.setattr(npc_tools, "CHAT", Script([say("I am not sure what to do")]))
    term = get_all_goal_terms()[0]

    class Agent:
        name = NPC
        background = ""
        goal = ""

        def get_status(self):
            return "fine"

        def get_settings_summary(self):
            return {}

    decider = MultiStepDecider(world, llm=True, memory=None)
    monkeypatch.setattr(decider.prompt_builder, "build_situation_block", lambda a: "")
    monkeypatch.setattr(decider, "_format_valid_entities", lambda who="": "")
    monkeypatch.setattr(decider, "_invoke_llm_synthesis_json",
                        lambda *a, **k: {"final_goal": term, "target_entity": None, "reasoning": "old path"})
    out = decider._decide_single_shot(Agent())
    assert out["goal_data"]["reason"] == "old path"
    assert out["goal_data"]["metadata"]["tools"]["used_answer"] is False


# ---------------------------------------------------------------------------
# 开口那句：同一套工具，只查不做；查完提醒它把话说出口
# ---------------------------------------------------------------------------

def test_the_opening_line_only_looks_things_up(world, monkeypatch):
    import dialogue_service as ds

    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "talk")
    line = json.dumps({"text": "Spare a moment, AhLok?", "mood": "calm"})
    chat = Script([call("open_favors"), say(line)])
    monkeypatch.setattr(npc_tools, "CHAT", chat)
    run = ds._tool_turn(world, NPC, PLAYER, "PROMPT", phase="open", loop=_loop(world))
    assert run.final == line and [c["tool"] for c in run.calls] == ["open_favors"]
    tools = {t["function"]["name"] for t in chat.seen[0]["tools"]}
    assert {"where_is", "check_item", "what_i_know", "check_bag", "look_around"} <= tools
    assert not {"give_item", "give_cash"} & tools and not any(t.startswith("do_") for t in tools)
    intro = chat.seen[0]["messages"][0]["content"]
    assert "check_item says is not around" in intro and "To actually hand something over" not in intro
    assert chat.seen[1]["messages"][-1]["content"].startswith(f"Now say your line to {PLAYER}")


def test_the_player_gets_no_tools(world, monkeypatch):
    import dialogue_service as ds

    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "on")
    monkeypatch.setattr(npc_tools, "CHAT", lambda m, t: pytest.fail("the player has no tools"))
    assert ds._tool_turn(world, PLAYER, NPC, "PROMPT", phase="open") is None


def test_a_reply_is_reminded_what_it_answers(world):
    chat = Script([call("search_memory", query="stew"), say(REPLY)])
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC, partner=PLAYER), chat=chat, native=True,
                        final_note='Now answer what AhLok just said to you: "Any stew?"')
    assert run.final == REPLY
    assert chat.seen[1]["messages"][-1]["content"].startswith('Now answer what AhLok just said to you: "Any stew?"')


def test_out_of_time_it_answers_without_tools(world):
    chat = Script([say(REPLY)])
    run = run_tool_loop("PROMPT", NpcToolbox(world, NPC, partner=PLAYER), chat=chat, native=True, time_budget=0)
    assert run.final == REPLY and run.calls == []
    assert chat.seen[0]["tools"] is None, "no tools offered once the budget is spent"
