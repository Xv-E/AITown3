"""
她知道哪几条规则：什么钥匙开什么锁、哪个机关会弄动什么。

规则本身写在世界里（物品的 effects_on × accepts_from、script.actions），这里不另抄一份，只指过去：
  {"op": "works_on", "tool": "kind:silver_key", "target": "TerraceDoor"}   拿它用在那上面有用
  {"op": "causes", "do": "OldWinch.turn"}                                   动那个机关会有效果（什么效果看机关自己的 effects）
写在 Fact 的 "rules" 里：知道这件事（听说、读到）就知道这条规则。加 "plain": true 的，亲眼看过 target 也就明白了（铜锁配铜钥匙）。

世界里有 Fact 说到的规则才要学；没有哪件事说到的，谁都当常识（斧头砍树）。没学会的不给规划器：
她只知道门锁着、绞盘能转，不知道用什么开、转了会怎样（knowledge.filter_snapshot / filter_view）。
亲手试成了也算学会（Person.known_rules）。真去试不受这里限制：点名拿什么用在什么上、去转一转，照样能做。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Set, Tuple

OPS = ("works_on", "causes")
Key = Tuple[str, str, str]  # ("works_on", 工具, 对象) / ("causes", 机关, 动作 id)


def _load(raw: Any) -> Any:
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None


def parse(raw: Any) -> List[Dict[str, Any]]:
    """Fact.rules → 写得对的那几条。"""
    raw = _load(raw)
    return [dict(r) for r in ([raw] if isinstance(raw, dict) else raw or []) if isinstance(r, dict) and key(r)]


def key(rule: Dict[str, Any]) -> Any:
    from refer import plain

    if rule.get("op") == "works_on" and rule.get("tool") and rule.get("target"):
        return "works_on", plain(rule["tool"]), str(rule["target"])
    item, _, act = str(rule.get("do") or "").partition(".")
    return ("causes", item, act) if rule.get("op") == "causes" and item and act else None


def hidden(world: Any, me: str) -> Set[Key]:
    """要学、她又还没学会的规则。"""
    rows = world.run_query(
        """
        MATCH (f:Fact) WHERE f['rules'] IS NOT NULL
        RETURN f['rules'] AS rules, EXISTS { MATCH (:Person {name: $me})-[:KNOWS]->(f) } AS known
        """, me=me) or []
    known: Set[Key] = set()
    learnable: Dict[Key, bool] = {}
    for r in rows:
        for rule in parse(r.get("rules")):
            k = key(rule)
            learnable[k] = learnable.get(k, False) or bool(rule.get("plain"))
            if r.get("known"):
                known.add(k)
    left = set(learnable) - known
    if not left:
        return set()
    got = world.run_query(
        """
        MATCH (p:Person {name: $me})
        RETURN p['known_rules'] AS own, [(p)-[k:KNOWS]->(i:Item) WHERE i.name IN $targets
               AND (k.locked IS NOT NULL OR coalesce(k.source, 'seen') = 'seen') | i.name] AS seen
        """, me=me, targets=sorted({k[1] if k[0] == "causes" else k[2] for k in left})) or [{}]
    own = {tuple(x) for x in _load(got[0].get("own")) or []} | _taught(world, me)
    seen = set(got[0].get("seen") or [])
    return {k for k in left if k not in own and not (learnable[k] and (k[1] if k[0] == "causes" else k[2]) in seen)}


def _taught(world: Any, me: str) -> Set[Key]:
    """她知道的做法（methods.py：别人当面教的、自己做过的、知道的事里讲到的）说的就是这些规则。"""
    from refer import plain

    rows = world.run_query(
        "MATCH (m:Method) WHERE exists { (:Person {name: $me})-[:KNOWS]->(m) } "
        "OR exists { (:Person {name: $me})-[:KNOWS]->(:Fact)-[:TELLS]->(m) } "
        "RETURN m.name AS name, m.tool AS tool, m.on AS on", me=me) or []
    return {("works_on", plain(m["tool"]), str(m["on"])) if m.get("tool") else ("causes", str(m["on"]), str(m["name"]).partition(".")[2])
            for m in rows}


def strip(name: str, props: Dict[str, Any], hide: Iterable[Key]) -> Dict[str, Any]:
    """一样东西在她眼里的样子：不知道的规则拿掉（认哪样工具、机关动了会怎样）。没有要拿的，原样返回。"""
    from refer import plain

    tools = {k[1] for k in hide if k[0] == "works_on" and k[2] == name}
    acts = {k[2] for k in hide if k[0] == "causes" and k[1] == name}
    if not tools and not acts:
        return props
    out = dict(props)
    if tools:
        accepts = _load(out.get("accepts_from"))
        left = [a for a in accepts if plain(a) not in tools] if isinstance(accepts, list) else []
        out["accepts_from"] = json.dumps(left) if isinstance(out.get("accepts_from"), str) else left
        if plain(out.get("key_item")) in tools:
            out["key_item"] = ""
    if acts:
        script = _load(out.get("script"))
        if isinstance(script, dict):
            script = {**script, "actions": [
                {**a, "effects": []} if isinstance(a, dict) and a.get("id") in acts else a
                for a in script.get("actions") or []]}
            out["script"] = json.dumps(script) if isinstance(out.get("script"), str) else script
    return out


def hides(tool: str, tool_kind: str, target: str, hide: Iterable[Key]) -> bool:
    """这样工具用在 target 上有用，她还不知道。"""
    from refer import plain

    return any(k[0] == "works_on" and k[2] == target and k[1] in {plain(tool), plain(tool_kind)} - {""} for k in hide)


def interactions(world: Any, me: str) -> List[Any]:
    """她知道的那些"什么用在什么上"（world_interactions.list_interactions 里挑）。"""
    import leads
    from world_interactions import list_interactions

    every = list_interactions()
    hide = set() if leads._knows_all(world, me) else hidden(world, me)  # noqa: SLF001
    return [i for i in every if not hides(i.tool, i.tool_kind, i.target, hide)] if hide else every


def tried(world: Any, me: str, action: str, args: List[str]) -> List[Key]:
    """亲手做成了（use_on / interact）：用到的那条规则从此知道了。返回新学会的。"""
    from world_interactions import _item_kind

    hide = hidden(world, me) if action in ("use_on", "interact") and len(args) >= 3 else set()
    if action == "use_on":
        got = {k for k in hide if hides(args[1], _item_kind(world, args[1]), args[2], [k])}
    else:
        got = hide & {("causes", args[1], args[2])} if hide else set()
    if got:
        rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p['known_rules'] AS v", n=me) or [{}]
        own = {tuple(x) for x in _load(rows[0].get("v")) or []} | got
        world.run_query("MATCH (p:Person {name: $n}) SET p.known_rules = $v", n=me, v=json.dumps(sorted(own)))
    return sorted(got)
