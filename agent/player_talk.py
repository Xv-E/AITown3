"""玩家打的字 → 标签（标签定内容、大模型来说时，decision_mode.BY_TAGS）。

大模型只做翻译：玩家这句话是在问、要、告诉，还是答应 / 不要，说的是哪几样东西（understand）。
东西得是世界里真有的，对不上的丢掉。怎么答由规则定（reply → talk_tags.answers / decide），
再由 talk_tags.translate 说成人话。没有事的话（打招呼、没听懂）不带内容：voice 里由大模型自然地接一句，别的只打个招呼。

要花钱的不当场成交：先报价（offer），玩家说好才算。悬着的那件事记在 NPC 身上（player_offer），
NPC 来托玩家办的事也记在那里，等玩家回话。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

PENDING = "player_offer"
PENDING_HOURS = 6.0   # 报的价、托的事，过这么久就不算数了
MAX_ACTS = 3
MAX_NAMES = 400
ACTS = ("ask", "get", "unlock", "tell", "yes", "no", "greet")

Msg = Dict[str, Any]


# ---------- 听懂 ----------

def _names(world: Any) -> Dict[str, str]:
    """世界里说得上的名字和类别：{小写: 写成对象的样子}。知识、做法这些内部名字不给大模型看。"""
    import leads

    rows = world.run_query(
        "MATCH (x) WHERE x.name IS NOT NULL AND NOT any(l IN labels(x) WHERE l IN $p) "
        "RETURN x.name AS n, coalesce(x.archetype, '') AS a, coalesce(x.item_kind, '') AS k ORDER BY n",
        p=[*leads.PRIVATE, "Fact", "Method", "Recipe", "Contract"]) or []
    out = {str(r["n"]).lower(): leads.node(r["n"]) for r in rows if r.get("n")}
    kinds = {str(v) for r in rows for v in (r.get("a"), r.get("k")) if v}
    kinds |= {str(r["m"]) for r in world.run_query("MATCH (r:Recipe) RETURN r.makes AS m") or [] if r.get("m")}
    # 知识说的是哪一类事（murder_night）：只给类别，不给知识的名字
    kinds |= {str(r["k"]) for r in world.run_query(
        "MATCH (f:Fact) UNWIND coalesce(f.kinds, []) AS k RETURN DISTINCT k ORDER BY k") or [] if r.get("k")}
    for k in sorted(kinds):
        out.setdefault(k.lower(), leads.canon(k))
    return dict(list(out.items())[:MAX_NAMES])


def understand(world: Any, player: str, npc: str, text: str,
               history: Optional[List[Dict[str, str]]] = None) -> Optional[List[Dict[str, str]]]:
    """玩家这句话里的事：[{act, about, place, person}]。没有事是 []；模型没答上来是 None。"""
    import game_lang
    import leads
    from llm_router import invoke_primary

    names = _names(world)
    local = {str(k).lower(): str(v) for k, v in game_lang.glossary().items()}
    shown = [leads.said(s) if leads.is_node(s) else s for s in names.values()]
    listed = ", ".join(f"{n} ({local[n.lower()]})" if n.lower() in local else n for n in shown)
    before = [f"{ln.get('speaker')}: {ln.get('text')}" for ln in list(history or [])[-4:] if isinstance(ln, dict)]
    waiting = pending(world, npc, player)
    prompt = (
        f"{player} is talking to {npc}. Turn what {player} just said into a list of acts.\n"
        "Acts:\n"
        '- {"act":"ask","about":NAME}: asks where NAME is, how to get, make or get past it, or what is known of it (NAME may also be an event or a subject)\n'
        f'- {{"act":"get","about":NAME}}: wants {npc} to sell, give or fetch NAME for {player}\n'
        f'- {{"act":"unlock","about":NAME}}: wants {npc} to go and open the locked NAME\n'
        '- {"act":"tell","about":NAME,"place":NAME} or {"act":"tell","about":NAME,"person":NAME}: '
        "says where a thing or person is, or who has a thing\n"
        f'- {{"act":"yes"}} / {{"act":"no"}}: accepts or turns down what {npc} offered or asked for\n'
        '- {"act":"greet"}: only a greeting, thanks or goodbye\n'
        f"NAME must be copied exactly from this list, in English: {listed}\n"
        "Leave out small talk and anything that fits no act. Never guess a name that was not meant.\n"
        f"Said before: {json.dumps(before, ensure_ascii=False)}\n"
        f"Waiting for an answer: {waiting['about'] if waiting else 'nothing'}\n"
        f"{player} said: {json.dumps(text, ensure_ascii=False)}\n"
        'Answer with JSON only: {"acts": [...]}')
    try:
        raw = invoke_primary(prompt, system="You only label what was said. JSON only.", max_tokens=300,
                             timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30")))
        acts = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])["acts"]
        if not isinstance(acts, list):
            return None
    except Exception:  # noqa: BLE001
        logger.debug("player line not understood", exc_info=True)
        return None
    out: List[Dict[str, str]] = []
    for a in acts:
        if not isinstance(a, dict) or a.get("act") not in ACTS:
            continue
        got = {"act": str(a["act"])}
        for key in ("about", "place", "person"):
            found = names.get(str(a.get(key) or "").strip().lower())
            if found:
                got[key] = found
        if got["act"] in ("ask", "get", "unlock", "tell") and "about" not in got:
            continue  # 世界里没有的
        if got not in out:
            out.append(got)
    return out[:MAX_ACTS]


# ---------- 悬着的事 ----------

def pending(world: Any, npc: str, player: str) -> Optional[Dict[str, Any]]:
    """npc 等 player 回话的那件事：{with, client, helper, goal, about, price, t}。"""
    import asking
    from combat import now as world_now

    got = asking._prop(world, npc, PENDING)  # noqa: SLF001
    if not isinstance(got, dict) or got.get("with") != player:
        return None
    return got if world_now(world) - float(got.get("t") or 0.0) <= asking._hours(PENDING_HOURS) else None  # noqa: SLF001


def keep(world: Any, npc: str, player: str, m: Msg, *, now: float) -> None:
    """报了价（offer，npc 办）或者开口托了玩家（request，玩家办）：记下来等回话。"""
    import asking

    client, helper = (player, npc) if m["act"] == "offer" else (npc, player)
    asking._set_prop(world, npc, PENDING, {  # noqa: SLF001
        "with": player, "client": client, "helper": helper, "goal": m["goal"], "about": str(m.get("about") or ""),
        "price": int(m.get("price") or 0), "t": float(now)})


def drop(world: Any, npc: str) -> None:
    import asking

    asking._set_prop(world, npc, PENDING, None)  # noqa: SLF001


# ---------- 怎么答 ----------

def _goal(world: Any, player: str, npc: str, about: str) -> str:
    """玩家要 about：npc 自己带着的那件就点名要它，不然就是要这一类 / 点了名的那件。"""
    import contract_types
    import leads

    if leads.is_node(about):
        return contract_types.goal_text([{"op": "has_item", "person": player, "item": leads.said(about)}])
    rows = world.run_query(
        "MATCH (p:Person {name: $n})-[:OWNS]->(i:Item)<-[:HAS_ITEM]-(p) "
        "WHERE toLower(coalesce(i.archetype, '')) = $k OR toLower(coalesce(i.item_kind, '')) = $k "
        "RETURN i.name AS n ORDER BY n LIMIT 1", n=npc, k=about.lower()) or []
    if rows:
        return contract_types.goal_text([{"op": "has_item", "person": player, "item": str(rows[0]["n"])}])
    return contract_types.goal_text(contract_types.thing_goal(player, about))


def _wanted(world: Any, player: str, npc: str, goal: str, about: str, *, now: float, most: int = -1) -> Msg:
    """npc 肯不肯替玩家办：白办的直接答应；要钱的先报价，除非玩家已经答应过这个价（most）。"""
    import talk_tags

    got = {**talk_tags.decide(world, player, npc, goal, now=now), "about": about}
    if got["act"] == "agree" and int(got.get("price") or 0) > max(most, 0):
        return {**got, "act": "offer"}
    return got


def _told(world: Any, player: str, npc: str, a: Dict[str, str], *, now: float) -> List[Msg]:
    """玩家说某样东西 / 某个人在哪、在谁手上：npc 当听来的记着。"""
    import leads

    name, place, person = (leads.said(a.get(k) or "") for k in ("about", "place", "person"))
    rows = world.run_query("MATCH (x {name: $x}) WHERE x:Person OR (x:Item AND coalesce(x.portable, true)) "
                           "RETURN labels(x) AS ls", x=name) or []
    say = {"act": "tell", "by": player, "to": npc}
    where = world.run_query("MATCH (l:Location {name: $l}) RETURN 1 AS ok", l=place) if place else []
    holder = world.run_query("MATCH (p:Person {name: $p}) RETURN 1 AS ok", p=person) if person else []
    if not rows or name == npc or person == npc or not (where or holder):
        return []
    label = "Person" if "Person" in rows[0]["ls"] else "Item"
    if label == "Person" and not where:
        return []
    out = [{**say, "about": name, "label": label, "loc": place if where else None,
            "holder": person if holder and not where else None, "t": float(now)}]
    if where:  # 连地方一起说，免得他知道在那儿、却不认得那儿
        x = leads.place_of(world, player, place)
        if x and x["known"]:
            out.append({**say, "about": place, "label": "Location", "loc": x["loc"]})
    return out


def _answered(world: Any, player: str, npc: str, held: Dict[str, Any], *, now: float) -> List[Msg]:
    """玩家对悬着的那件事说了好。"""
    import talk_tags

    if held["helper"] == npc:
        return [_wanted(world, player, npc, held["goal"], held["about"], now=now, most=int(held["price"]))]
    got = {**talk_tags.decide(world, npc, player, held["goal"], now=now), "about": held["about"]}
    if got["act"] == "refuse":
        if "can't pay" in got["why"]:
            return [{**got, "by": npc, "to": player}]
        # 办不办得到是玩家自己的事，规则不替他推：答应了就记下
        got = {"act": "agree", "by": player, "to": npc, "goal": held["goal"], "about": held["about"],
               "price": 0, "deal": False}
    return [got, {"act": "thanks", "by": npc, "to": player, "about": held["about"]}]


def reply(world: Any, player: str, npc: str, text: str, history: Optional[List[Dict[str, str]]] = None,
          *, now: float) -> List[Msg]:
    """玩家说了 text，两边的标签（玩家的那几条不念出来，只用来记账）。不写世界。"""
    import contract_types
    import leads
    import talk_tags

    acts = understand(world, player, npc, text, history)
    if acts is None:  # 模型没答上来：照提到的东西答
        return talk_tags.answer_player(world, player, npc, text)
    held, say, out = pending(world, npc, player), {"by": npc, "to": player, "about": ""}, []
    for a in acts:
        about = a.get("about", "")
        if a["act"] == "ask" and about != leads.node(npc):
            got = talk_tags.answers(world, npc, player, about)
        elif a["act"] == "get":
            got = [_wanted(world, player, npc, _goal(world, player, npc, about), leads.said(about), now=now)]
        elif a["act"] == "unlock":
            goal = contract_types.goal_text([{"op": "prop_eq", "entity": leads.said(about), "label": "Item",
                                              "prop": "locked", "value": False}])
            got = [_wanted(world, player, npc, goal, leads.said(about), now=now)]
        elif a["act"] == "tell":
            got = _told(world, player, npc, a, now=now)
            got += [{**say, "act": "noted"}] if got else []
        elif a["act"] == "yes" and held:
            got, held = _answered(world, player, npc, held, now=now), None
        elif a["act"] == "no" and held:
            got, held = [{"act": "decline", "by": player, "to": npc, "about": held["about"]}, {**say, "act": "noted"}], None
        elif a["act"] == "greet":
            got = [{**say, "act": "greet", "back": True}]
        else:
            got = []
        out += [m for m in got if m not in out]
    if any(m["act"] != "greet" for m in out):
        out = [m for m in out if m["act"] != "greet"]
    return out if any(m["by"] == npc for m in out) else out + [{**say, "act": "unclear"}]


def settle(world: Any, tags: List[Msg], player: str, *, now: float) -> None:
    """标签落到世界里之后：悬着的那件事记下 / 了结。只管和玩家说的话。"""
    for m in tags:
        npc = m["to"] if m["by"] == player else m["by"]
        if m["act"] == "offer" or (m["act"] == "request" and m["to"] == player):
            keep(world, npc, player, m, now=now)
        elif m["act"] in ("agree", "refuse", "decline"):
            drop(world, npc)
