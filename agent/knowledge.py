"""
人物知识：一个人知道什么——哪些地点、以为哪些物品在哪、知道哪些事（Fact，传言也是 Fact）。

图里只有一种关系：(:Person)-[:KNOWS {...}]->(x)，x 是什么就知道什么：
  -> (:Location)   知道有这个地方；seen = true：到过、亲眼看过（只听说 / 读到的没有）
  -> (:Item)       以为它在哪：{loc, holder, t, source}，最后一次看到 / 听说它在 loc 的地上或 holder 手里；
                   门（item_kind = door）还带 locked：上次看到时锁没锁
  -> (:Fact)       知道这件事 {source}。传言（Fact.rumor = true）也是 Fact：说的未必是真的，
                   可以 -[:ABOUT_FACT]-> 它说的那件真事
哪一条都可以带 {shared_with, shared_t}：我有根据以为谁也知道它（说起过），见 circles.py。
地点、物品是信念，可能过时（看一眼就更新：observe）；事实不会过时，只会多（听人说、读到、偷听到）。

规划时用信念代替真相（filter_view / filter_snapshot）：
  - 只用知道的地点；物品只用有信念的，位置取信念里的位置；
  - 自己背包里的东西总是知道的。
信念过时（东西被拿走了）要到现场才会发现：observe 会删掉不再成立的信念，执行失败后重新规划。

门锁也是信念：规划时门按她上次看到的算，没见过的门当它开着（filter_snapshot / door_pairs）。
所以锁着的门要走到跟前才发现；看到了（observe 看两边的门）记下来，再规划时就绕开、或者先去拿钥匙开。

固定设施的状态也是信念（树林还剩几根、火还剩多少、工地还缺几块石头：script 里会变的那几样，state_keys）：
在场就看得见真的；离开时记下（KNOWS.state / state_t），之后按上次看到的、再按它自己的规律推到现在
（expected_state：树会长回来、火会烧短）。别人动过的不知道，要到了跟前才发现。没见过的当它是刚开始的样子。
人在哪同样按上次见到的算（LAST_SAW，leads.py）：去找过、不在的，当他在常待的地方；也不在就是不知道。
从没留意过的人照实际的地方（跟 asking.askable 一样）。AITOWN3_TRUE_STATE=1 关掉这两样，照旧看真相（对比用）。

planning.json 的 "knowledge": "belief"（默认）| "omniscient"；Person.knows_all = true 的人全知。
全知只管地点和物品在哪；知道哪些事（Fact）谁都一样，要学。

旧世界 / 旧存档的 KNOWS_PLACE、SAW、KNOWS_FACT、BELIEVES 和 :Rumor 由 migrate 换成上面这套。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

Belief = Tuple[Optional[str], Optional[str]]  # (地点, 持有人)，二者只有一个非空


@dataclass
class Knowledge:
    places: Set[str] = field(default_factory=set)
    items: Dict[str, Belief] = field(default_factory=dict)
    kinds: Dict[str, str] = field(default_factory=dict)
    times: Dict[str, float] = field(default_factory=dict)
    doors: Dict[str, bool] = field(default_factory=dict)  # 门 -> 上次看到时锁着没有（没见过的不在这里：当它开着）
    states: Dict[str, Tuple[Dict[str, Any], float]] = field(default_factory=dict)  # 固定设施 -> (上次看到的状态, 什么时候)
    sources: Dict[str, str] = field(default_factory=dict)  # 固定设施 -> 那个状态听谁说的（"told:Lia"；亲眼看到的没有）
    claims: Dict[str, List[Tuple[float, float]]] = field(default_factory=dict)  # 采集点 -> 别人说要去采 [(几件, 什么时候说的)]
    people: Dict[str, str] = field(default_factory=dict)  # 见过的人 -> 以为他在哪（"" = 不知道）
    now: float = 0.0
    omniscient: bool = False
    hidden_rules: Set[Tuple[str, str, str]] = field(default_factory=set)  # 要学、还不知道的规则（rules_known.py）

    def where_is(self, who: str, here: Optional[str], real: Optional[str]) -> Optional[str]:
        """她以为 who 在哪。就在跟前的看得见；没留意过的照实际的地方。"""
        if real and real == here:
            return real
        if who not in self.people:
            return real
        at = self.people[who]
        return at if at and at != here else None  # 以为就在这儿，可这儿没有：不知道

    def thinks_locked(self, door: str) -> bool:
        return bool(self.doors.get(door, False))


def knowledge_mode() -> str:
    try:
        from content import get_content

        return str(get_content().planning.get("knowledge") or "belief")
    except Exception:
        return "belief"


def true_state() -> bool:
    """对比用的开关：设施的状态、人的位置照旧看真相。"""
    import os

    return os.getenv("AITOWN3_TRUE_STATE", "").strip().lower() in ("1", "true", "yes", "on")


# ---------- 纯逻辑 ----------

def _script(props: Dict[str, Any]) -> Dict[str, Any]:
    script = (props or {}).get("script")
    if isinstance(script, str):
        try:
            script = json.loads(script)
        except ValueError:
            return {}
    return script if isinstance(script, dict) else {}


def state_keys(props: Dict[str, Any]) -> Set[str]:
    """这件固定设施会变的那几样属性（script 的 state_props、initial_state、on_tick 里改的）。
    搬得动的东西、门（锁另算）没有。"""
    if (props or {}).get("portable") is not False or str(props.get("item_kind") or "").lower() == "door":
        return set()
    script = _script(props)
    keys = {str(p) for p in script.get("state_props") or []} | {str(p) for p in script.get("initial_state") or {}}
    keys |= {str(r.get("prop")) for r in script.get("on_tick") or []
             if isinstance(r, dict) and r.get("op") in ("add_prop", "derive_bool") and r.get("prop")}
    return keys


def expected_state(props: Dict[str, Any], state: Dict[str, Any], seconds: float) -> Dict[str, Any]:
    """上次看到是 state，过了 seconds 该是什么样：只按它自己的规律（on_tick 的 add_prop / derive_bool）推。"""
    out = dict(state)

    def num(v: Any) -> float:
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0

    for r in _script(props).get("on_tick") or []:
        if not isinstance(r, dict) or r.get("prop") not in out and r.get("from_prop") not in out:
            continue
        if r.get("op") == "add_prop" and "delta_per_sec" in r:
            v = num(out.get(r["prop"])) + num(r["delta_per_sec"]) * max(0.0, seconds)
            if r.get("min") is not None:
                v = max(num(r["min"]), v)
            if r.get("max") is not None:
                v = min(num(r["max"]), v)
            out[r["prop"]] = int(v) if v.is_integer() else round(v, 6)
        elif r.get("op") == "derive_bool" and r.get("from_prop") in out:
            v = num(out[r["from_prop"]])
            out[r["prop"]] = (v > num(r["gt"]) if r.get("gt") is not None else v >= num(r["gte"])
                              if r.get("gte") is not None else v < num(r["lt"]) if r.get("lt") is not None else bool(v))
    return out


CLAIM_LASTS = 100.0  # 别人说的"我去采"记多久（仿真秒，8 个游戏小时）


def stock_key(props: Dict[str, Any]) -> str:
    """采集点记着还剩几件的那个属性；不是采集点是 ""。"""
    from content import get_content

    kinds = {str(props.get("item_kind") or "").lower(), str(props.get("archetype") or "").lower()} - {""}
    for spec in get_content().actions.values():
        rpg = spec.get("rpg") or {}
        if rpg.get("system") == "gather" and rpg.get("stock") and str(rpg.get("node") or "").lower() in kinds:
            return str(rpg["stock"])
    return ""


def believed_props(name: str, props: Dict[str, Any], k: Knowledge) -> Dict[str, Any]:
    """不在跟前的固定设施，她以为是什么样：上次看到的推到现在；没见过的当它是刚开始的样子。"""
    keys = state_keys(props)
    if not keys or true_state():
        return props
    seen, t = k.states.get(name, (None, k.now))
    if seen is None:
        seen = {p: v for p, v in (_script(props).get("initial_state") or {}).items()}
    guess = expected_state(props, {p: v for p, v in seen.items() if p in keys}, k.now - t)
    for n, at in k.claims.get(name, ()):  # 别人说了要去采的，当他采走了；之后又看过的不算
        stock = stock_key(props)
        if stock in guess and at >= t and k.now - at <= CLAIM_LASTS:
            guess[stock] = max(0, float(guess[stock] or 0) - n)
    return {**props, **guess} if guess else props


def diff_sighting(
    loc: str,
    seen: Dict[str, Optional[str]],
    believed: Dict[str, Belief],
    present: Set[str],
) -> Tuple[Dict[str, Optional[str]], List[str]]:
    """seen: 这里看到的物品 -> 持有人（None 为地上）；believed: 相关的旧信念。

    返回 (需要写入 / 更新的, 不再成立的)。只有亲眼能验证的旧信念才会被否定：
    地上的东西必须在这里；别人手里的，那人必须在场。
    """
    new = {i: h for i, h in seen.items() if believed.get(i) != (None if h else loc, h)}
    gone = [
        i for i, (l, h) in believed.items()
        if i not in seen and ((h is None and l == loc) or (h is not None and h in present))
    ]
    return new, sorted(gone)


def filter_view(view: Any, me: str, k: Knowledge) -> Any:
    """item_chain.WorldView → 只含 me 知道的地点和物品，物品位置取信念。"""
    if k.omniscient:
        return view
    places = set(k.places)
    here = view.person_loc.get(me)
    if here:
        places |= {here, *view.adjacency.get(here, [])}
    items = {}
    for name, info in view.items.items():
        if info.holder == me:
            items[name] = info
        elif not info.portable and info.location in places:
            # 固定设施（树、岩壁、锻炉……）：知道这个地方就知道它在那儿；还剩多少按她上次看到的
            items[name] = info if info.location == here else \
                replace(info, props=believed_props(name, {**info.props, "portable": False}, k))
        elif name in k.items:
            loc, holder = k.items[name]
            items[name] = replace(info, location=None if holder else loc, holder=holder)
    if k.people and not true_state():
        find = view.lookup

        def believed(who: str) -> Optional[str]:
            real = view.person_loc.get(who) or (find(who) if find else None)
            return real if who == me else k.where_is(who, here, real)

        at = {p: believed(p) for p in view.person_loc}
        view = replace(view, person_loc={p: loc for p, loc in at.items() if loc}, lookup=believed)
    recipes = view.recipes
    if k.hidden_rules:
        import rules_known

        items = {n: replace(i, props=rules_known.strip(n, i.props, k.hidden_rules)) for n, i in items.items()}
        recipes = [r for r in recipes if not rules_known.hides(r.tool, view.kind_of(r.tool), r.target, k.hidden_rules)]
    return replace(
        view,
        recipes=recipes,
        adjacency={a: [b for b in nbrs if b in places] for a, nbrs in view.adjacency.items() if a in places},
        items=items,
    )


# ---------- 学来的知识：东西上写着的、人学会了的 ----------
#
# 任何物品（书、信、地图、告示……）都可以带知识：原型或物品自己的 "teaches"
#   {"actions": ["craft_kale_stew", ...], "places": ["Cave"], "facts": ["CookbookInCottage"]}
# 被某样东西教的动作要学过才会（Person.known_actions，学会的动作名列表）；没有这个属性的人
# （玩家、没设过的旧世界）什么都会，跟以前一样。地点、事实学到了就是 KNOWS。
# 动作 learn 效果（graph_ops）把一样东西教的全学会；规划器只用学会的动作，不预知读了能学到什么。

TEACH_KEYS = ("actions", "places", "facts")


def _as_list(v: Any) -> List[str]:
    if isinstance(v, str):
        try:
            import json

            v = json.loads(v)
        except ValueError:
            v = [v] if v else []
    return [str(x) for x in (v or []) if str(x)] if isinstance(v, (list, tuple, set)) else []


def teaches(props: Optional[Dict[str, Any]], content: Any = None) -> Dict[str, List[str]]:
    """一件东西带的知识：原型的 teaches 加上物品自己的 teaches（可以是 JSON 字符串）。"""
    props = props or {}
    if content is None:
        from content import get_content

        content = get_content()
    out: Dict[str, List[str]] = {k: [] for k in TEACH_KEYS}
    arch = content.archetype(str(props.get("archetype") or "")) or {}
    own = props.get("teaches")
    if isinstance(own, str):
        try:
            import json

            own = json.loads(own)
        except ValueError:
            own = None
    for src in (arch.get("teaches"), own):
        if isinstance(src, dict):
            for k in TEACH_KEYS:
                out[k] += [x for x in _as_list(src.get(k)) if x not in out[k]]
    return out


def learnable_actions(content: Any = None) -> Set[str]:
    """要学才会的动作：某个原型说它教这个动作。"""
    if content is None:
        from content import get_content

        content = get_content()
    out: Set[str] = set()
    for body in (content.archetypes or {}).values():
        t = (body or {}).get("teaches")
        if isinstance(t, dict):
            out |= set(_as_list(t.get("actions")))
    return out


def known_actions(props: Optional[Dict[str, Any]]) -> Optional[Set[str]]:
    """学会的动作；None = 没这个属性，什么都会。"""
    if not props or props.get("known_actions") is None:
        return None
    return set(_as_list(props.get("known_actions")))


def unknown_actions(props: Optional[Dict[str, Any]], content: Any = None) -> Set[str]:
    """她还不会的动作：要学、又还没学会的。规划时不给规划器，就像她脑子里没有这条路。"""
    known = known_actions(props)
    if known is None:
        return set()
    return learnable_actions(content) - known


def knows_action(props: Optional[Dict[str, Any]], action: str, content: Any = None) -> bool:
    known = known_actions(props)
    return known is None or action in known or action not in learnable_actions(content)


def cannot_yet(world: Any, who: str, skill: str) -> str:
    """who 还没学会 skill（动作名，或 effects_on 里写的 skill）：为什么做不了的一句话；做得了是 ""。"""
    if skill not in learnable_actions():
        return ""
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.known_actions AS a", n=who) or []
    if not rows or knows_action({"known_actions": rows[0].get("a")}, skill):
        return ""
    return f"{who} hasn't learned how to {skill_text(skill)}"


def skill_text(skill: str) -> str:
    """一项技能说成人话：saw planks、haul a fallen log。"""
    from content import get_content

    label = str((get_content().actions.get(skill) or {}).get("label") or skill.replace("_", " "))
    return label[:1].lower() + label[1:]


def news_for(item_props: Optional[Dict[str, Any]], person_props: Optional[Dict[str, Any]], *,
             places: Iterable[str] = (), facts: Iterable[str] = (), content: Any = None) -> Dict[str, List[str]]:
    """这件东西里她还没学到的（动作 / 地点 / 事实）。空的就是读了也白读。"""
    t = teaches(item_props, content)
    known = known_actions(person_props)
    places, facts = set(places), set(facts)
    return {
        "actions": [a for a in t["actions"] if known is not None and a not in known],
        "places": [p for p in t["places"] if p not in places],
        "facts": [f for f in t["facts"] if f not in facts],
    }


def written_text(item_props: Optional[Dict[str, Any]], fact_texts: Dict[str, str], content: Any = None) -> str:
    """一件东西上写着什么，给玩家看：每件事一行（事实的原文），再是提到的地方、教的动作。"""
    if content is None:
        from content import get_content

        content = get_content()
    t = teaches(item_props, content)
    lines = [fact_texts.get(f) or f for f in t["facts"]]
    if t["places"]:
        lines.append(f"It tells of: {', '.join(t['places'])}")
    if t["actions"]:
        labels = [str((content.actions.get(a) or {}).get("label") or a.replace("_", " ")) for a in t["actions"]]
        lines.append(f"It teaches you to make or do: {', '.join(labels)}")
    return "\n".join(lines)


def writings(world: Any, me: str, names: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """这些东西里写着字的：{物品: {"unread": 要读才知道, "writing": 写了什么}}。
    没读过、又有新东西的只说 unread，内容不给；读过的（或者上面写的她本来就全知道）给原文。"""
    from content import get_content

    content = get_content()
    names = sorted({str(n) for n in names if n})
    if not me or not names:
        return {}
    archetypes = [a for a, body in (content.archetypes or {}).items() if (body or {}).get("teaches")]
    rows = world.run_query(
        """
        MATCH (i:Item) WHERE i.name IN $names AND (i.teaches IS NOT NULL OR i.archetype IN $archs)
        RETURN i.name AS n, properties(i) AS p,
               size([(who:Person {name: $me})-[r]->(i) WHERE type(r) = 'READ' | 1]) > 0 AS read
        """,
        names=names, archs=archetypes, me=me,
    ) or []
    rows = [r for r in rows if any(teaches(r["p"], content).values())]
    if not rows:
        return {}
    mine = (world.run_query(
        """
        MATCH (p:Person {name: $me})
        RETURN properties(p) AS p, [(p)-[:KNOWS]->(l:Location) | l.name] AS places,
               [(p)-[:KNOWS]->(f:Fact) | f.name] AS facts
        """, me=me) or [{}])[0]
    wanted = sorted({f for r in rows for f in teaches(r["p"], content)["facts"]})
    texts = {r["n"]: r["t"] for r in world.run_query(
        "MATCH (f:Fact) WHERE f.name IN $names RETURN f.name AS n, coalesce(f.text, f.name) AS t", names=wanted) or []}
    out = {}
    for r in rows:
        unread = not r["read"] and any(news_for(r["p"], mine.get("p"), places=mine.get("places") or [],
                                                facts=mine.get("facts") or [], content=content).values())
        out[r["n"]] = {"unread": unread, "writing": "" if unread else written_text(r["p"], texts, content)}
    return out


def _is_mechanism(props: Dict[str, Any]) -> bool:
    """自带动作的固定物（绞盘、拉杆、转盘……）：不是人人想得到那里会有的东西。"""
    script = props.get("script")
    try:
        script = json.loads(script) if isinstance(script, str) else script
    except ValueError:
        return False
    return bool(isinstance(script, dict) and script.get("actions"))


def filter_snapshot(snap: Any, me: str, k: Knowledge) -> Any:
    """planner.compiler.Snapshot → 同上。"""
    if k.omniscient:
        return snap
    places = set(k.places)
    here = snap.location.get(me)
    if here:
        places.add(here)
        places |= {b for a, b in snap.edges.get("ADJACENT_TO", ()) if a == here}
    out = type(snap)()
    at = dict(snap.location)  # 人在哪按她以为的
    if k.people and not true_state():
        for name, (label, _) in snap.objects.items():
            if label == "Person" and name != me:
                loc = k.where_is(name, here, at.pop(name, None))
                if loc:
                    at[name] = loc
    for name, (label, props) in snap.objects.items():
        if label == "Location" and name in places:
            out.objects[name] = (label, props)
        elif label == "Person" and (name == me or at.get(name) in places):
            out.objects[name] = (label, props)
            if name in at:
                out.location[name] = at[name]
    for name, (label, props) in snap.objects.items():
        if label != "Item":
            continue
        if snap.holder.get(name) == me:
            out.objects[name] = (label, props)
            out.holder[name] = me
        elif props.get("portable") is False and snap.location.get(name) in places and (
                name in k.items or not (_is_mechanism(props) or props.get("teaches"))):
            # 固定设施（树、岩壁、鱼塘、锻炉……）：知道这个地方就知道它在那儿，不用亲眼见过；
            # 机关、看了能知道点什么的（碑、脚印）要见过才知道。
            # 还剩多少、缺多少按她上次看到的
            out.objects[name] = (label, props if snap.location[name] == here else believed_props(name, props, k))
            out.location[name] = snap.location[name]
        elif name in k.items:
            loc, holder = k.items[name]
            if holder and holder in out.objects:
                out.holder[name] = holder
            elif not holder and loc in places:
                out.location[name] = loc
            else:
                continue
            out.objects[name] = (label, props)
    # 箱子里的东西：箱子在她知道的地方，而且是她的或没主的，就知道里面有什么（自己家的箱子心里有数）。
    # 别人的箱子不算：里面有什么她不知道，也不该去翻。店面容器（shop: true，diner 柜台）例外：东西摆在外面卖。
    # 箱子里的箱子：一层一层往里，直到没有新的（以前只过一遍，里层的进不进得来看集合的遍历顺序，每次运行可能不一样）
    owner = {b: a for a, b in snap.edges.get("OWNS", ())}
    pairs = sorted(snap.edges.get("CONTAINS", ()))
    grew = True
    while grew:
        grew = False
        for box, name in pairs:
            if name in out.objects or box not in out.objects or name not in snap.objects:
                continue
            shop = bool(((out.objects.get(box) or ("", {}))[1] or {}).get("shop"))
            if shop or owner.get(box, me) == me:
                out.objects[name] = snap.objects[name]
                grew = True
    for rel, pairs in snap.edges.items():
        kept = {(a, b) for a, b in pairs if a in out.objects and b in out.objects}
        if kept:
            out.edges[rel] = kept
    # 主人不在她知道的范围里（不知道他在哪）：OWNS 边留不下，东西照样是别人的（同 compiler.mark_theirs）
    lent = {i for i, p in snap.edges.get("ENTRUSTED", ()) if p == me}
    for name, who in owner.items():
        if who != me and who not in out.objects and name not in lent and out.objects.get(name, ("",))[0] == "Item" \
                and snap.objects.get(who, ("Person",))[0] == "Person":
            out.objects[name] = ("Item", {**(out.objects[name][1] or {}), "theirs": True})
    _believed_doors(snap, out, k)
    if k.hidden_rules:
        import rules_known

        for name, (label, props) in list(out.objects.items()):
            if label == "Item":
                out.objects[name] = (label, rules_known.strip(name, props or {}, k.hidden_rules))
    return out


CONTAINER_DEPTH = 64  # 箱子里的箱子往里读到底（filter_snapshot 也是一层层到底）；只是防环的上限


def load_known_snapshot(world: Any, me: str, k: Knowledge) -> Any:
    """按范围从图里读规划快照：只读 filter_snapshot 会留下的（和它判断时要看的），不读整个世界。
    filter_snapshot(load_known_snapshot(...)) 跟 filter_snapshot(load_snapshot(...)) 一样，
    读的量只跟她知道多少有关（知道的地点、在那里的人、信念里的东西），跟世界多大无关。
    全知的人照旧读整个世界（compiler.load_snapshot）。

    读的是：她知道的地点、她在的地方和隔壁；这些地方的人（和她自己）；他们手上的东西（算钱、她自己的）；
    这些地方的固定设施；信念里的东西；以上东西里装的（一层层往里到底）；
    这些东西之间的关系边，和谁拥有它们（OWNS：主人不在范围里也要读，不然别人的箱子会被当成她的）。"""
    from compiler import load_snapshot

    if k.omniscient:
        return load_snapshot(world)
    row = (world.run_query(
        """
        MATCH (me:Person {name: $me})
        OPTIONAL MATCH (me)-[:LOCATED_AT]->(h:Location)
        OPTIONAL MATCH (h)-[:ADJACENT_TO]->(n)
        WHERE n:Person OR n:Item OR n:Location
        RETURN h.name AS here, collect(DISTINCT n.name) AS near
        """, me=me) or [{}])[0]
    places = set(k.places) | {p for p in [row.get("here")] + list(row.get("near") or []) if p}
    also = [p for p, loc in k.people.items() if loc in places] if not true_state() else []  # 以为在这些地方的人
    return _read_range(world, me, places, k.items, every_item=False, also=also)


def area_places(world: Any, me: str, hops: int, also: Iterable[str] = (), *, locked: bool = False) -> Set[str]:
    """她所在的地方往外 hops 步以内的地点（真实的连通，不看信念），加上 also。
    locked：锁着的门也算连着（远近分级用：隔着一扇锁着的门的人也是"附近"）。"""
    here = current_location(world, me)
    out = set(also)
    frontier = {here} if here else set()
    seen = set(frontier)
    for _ in range(max(0, hops)):
        if not frontier:
            break
        rel = "ADJACENT_TO|LOCKED_ADJACENT_TO" if locked else "ADJACENT_TO"
        nxt = {r["n"] for r in world.run_query(
            f"MATCH (l:Location)-[:{rel}]-(n:Location) WHERE l.name IN $ls RETURN DISTINCT n.name AS n",
            ls=sorted(frontier)) or [] if r.get("n")}
        frontier = nxt - seen
        seen |= nxt
    return out | seen


def load_area_snapshot(world: Any, me: str, places: Iterable[str]) -> Any:
    """这几个地方的真实情况（和 compiler.load_snapshot 一样不看信念）：地点、在那里的人、
    那里的东西（全部，不只是固定设施）、人手上的、里面装的。按范围读，跟世界多大无关。"""
    return _read_range(world, me, set(places), {}, every_item=True)


def _read_range(world: Any, me: str, places: Set[str], believed: Any, *, every_item: bool,
                also: Iterable[str] = ()) -> Any:
    from compiler import Snapshot

    snap = Snapshot()
    for r in world.run_query(
        "MATCH (l:Location) WHERE l.name IN $places RETURN l.name AS name, properties(l) AS props",
        places=sorted(places)) or []:
        snap.objects[r["name"]] = ("Location", dict(r["props"] or {}))
    people = world.run_query(
        """
        MATCH (p:Person) WHERE p.name = $me OR p.name IN $also
        RETURN p.name AS name, properties(p) AS props
        UNION
        MATCH (l:Location)<-[:LOCATED_AT]-(p:Person) WHERE l.name IN $places AND coalesce(p.invisible, false) = false
        RETURN p.name AS name, properties(p) AS props
        """, me=me, places=sorted(places), also=sorted(also)) or []
    for r in people:
        if r.get("name"):
            snap.objects[r["name"]] = ("Person", dict(r["props"] or {}))
    names = sorted(n for n, (lab, _) in snap.objects.items() if lab == "Person")
    seed = world.run_query(
        """
        MATCH (p:Person)-[:HAS_ITEM]->(i:Item) WHERE p.name IN $people RETURN i.name AS name
        UNION
        MATCH (l:Location)<-[:LOCATED_AT]-(i:Item) WHERE l.name IN $places AND ($every OR i.portable = false)
        RETURN i.name AS name
        UNION
        MATCH (i:Item) WHERE i.name IN $believed RETURN i.name AS name
        """, people=names, places=sorted(places), believed=sorted(believed), every=every_item) or []
    items = {r["name"] for r in seed if r.get("name")}
    frontier = set(items)
    for _ in range(CONTAINER_DEPTH):
        if not frontier:
            break
        inner = {r["name"] for r in world.run_query(
            "MATCH (b:Item)-[:CONTAINS]->(i:Item) WHERE b.name IN $boxes RETURN DISTINCT i.name AS name",
            boxes=sorted(frontier)) or [] if r.get("name")}
        frontier = inner - items
        items |= inner
    items_l = sorted(items)
    for r in world.run_query(
        "MATCH (i:Item) WHERE i.name IN $items RETURN i.name AS name, properties(i) AS props", items=items_l) or []:
        snap.objects[r["name"]] = ("Item", dict(r["props"] or {}))
    for r in world.run_query(
        """
        MATCH (n:Person)-[:LOCATED_AT]->(l:Location) WHERE n.name IN $people RETURN n.name AS n, l.name AS l
        UNION ALL
        MATCH (n:Item)-[:LOCATED_AT]->(l:Location) WHERE n.name IN $items RETURN n.name AS n, l.name AS l
        """, people=names, items=items_l) or []:
        snap.location[r["n"]] = r["l"]
    for r in world.run_query(
        "MATCH (p:Person)-[:HAS_ITEM]->(i:Item) WHERE i.name IN $items RETURN p.name AS p, i.name AS i",
        items=items_l) or []:
        snap.holder[r["i"]] = r["p"]
    every = sorted(snap.objects)
    for lab in ("Location", "Person", "Item"):
        for r in world.run_query(
            f"""
            MATCH (a:{lab}) WHERE a.name IN $names
            MATCH (a)-[r]->(b) WHERE (b:Person OR b:Item OR b:Location) AND b.name IN $names
              AND NOT type(r) IN ['LOCATED_AT', 'HAS_ITEM', 'KNOWS', 'READ', 'EXPECTS', 'LAST_SAW']
            RETURN type(r) AS t, a.name AS a, b.name AS b
            """, names=every) or []:
            snap.edges.setdefault(str(r["t"]), set()).add((r["a"], r["b"]))
    for r in world.run_query(
        """
        MATCH (o)-[:OWNS]->(i:Item) WHERE i.name IN $items AND (o:Person OR o:Item OR o:Location)
        RETURN o.name AS a, i.name AS b
        """, items=items_l) or []:
        snap.edges.setdefault("OWNS", set()).add((r["a"], r["b"]))
    return snap


def rule_scope(world: Any, raw: Any) -> Set[str]:
    """规划时问规则（交易：谁卖什么、在哪成交）的范围：load_known_snapshot 读到的那些名字，
    加上这些人拥有的东西（店面容器）、里面装的、和它们所在的地方——卖家的货可能摆在别处的柜台上，
    规则挑哪一件、在哪成交要和读整个世界时一样。范围外的人和东西规则看不见（她不知道的地方成交不了）。"""
    names = set(raw.objects)
    people = sorted(n for n, (lab, _) in raw.objects.items() if lab == "Person")
    owned = {r["name"] for r in world.run_query(
        "MATCH (p:Person)-[:OWNS]->(i:Item) WHERE p.name IN $people RETURN DISTINCT i.name AS name",
        people=people) or [] if r.get("name")} - names
    frontier, items = set(owned), set(owned)
    for _ in range(CONTAINER_DEPTH):
        if not frontier:
            break
        inner = {r["name"] for r in world.run_query(
            "MATCH (b:Item)-[:CONTAINS]->(i:Item) WHERE b.name IN $boxes RETURN DISTINCT i.name AS name",
            boxes=sorted(frontier)) or [] if r.get("name")}
        frontier = inner - items - names
        items |= inner
    names |= items
    if items:
        for r in world.run_query(
            "MATCH (i:Item)-[:LOCATED_AT]->(l:Location) WHERE i.name IN $items RETURN DISTINCT l.name AS l",
            items=sorted(items)) or []:
            if r.get("l"):
                names.add(r["l"])
    return names


def _door_sides(snap: Any, name: str, props: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    here, there = snap.location.get(name), str(props.get("connects_to") or "")
    return (here, there) if here and there and here != there else None


def _believed_doors(snap: Any, out: Any, k: Knowledge) -> None:
    """门按她的信念：上次看到锁着就当锁着（两边不通），没见过 / 看到开着就当开着（两边通）。
    规划器看到的 is-locked（门的 locked）和 ADJACENT_TO 都换成信念；真相要走到门前才知道。"""
    adj = set(out.edges.get("ADJACENT_TO", set()))
    # 按名字排：同一对地方有好几扇门时，结果不看对象读进来的先后
    for name, (label, props) in sorted(out.objects.items()):
        if label != "Item" or str((props or {}).get("item_kind") or "").lower() != "door":
            continue
        sides = _door_sides(snap, name, props or {})
        if sides is None:
            continue
        locked = k.thinks_locked(name)
        out.objects[name] = (label, {**(props or {}), "locked": locked})
        a, b = sides
        if a not in out.objects or b not in out.objects:
            continue
        if locked:
            adj -= {(a, b), (b, a)}
        else:
            adj |= {(a, b), (b, a)}
    if adj:
        out.edges["ADJACENT_TO"] = adj
    else:
        out.edges.pop("ADJACENT_TO", None)


def _mentions(text: str, word: str, plural: bool = False) -> bool:
    if not word:
        return False
    pat = re.escape(word.lower()) + (r"(?:e?s)?" if plural else "")
    return re.search(rf"(?<![a-z0-9_]){pat}(?![a-z0-9_])", text) is not None


def mentioned_beliefs(text: str, k: Knowledge) -> Dict[str, Belief]:
    """话里同时提到了物品（名字或类别）和它在哪（地点或持有人）的信念。"""
    low = (text or "").lower()
    out: Dict[str, Belief] = {}
    for item, (loc, holder) in k.items.items():
        named = _mentions(low, item) or _mentions(low, k.kinds.get(item, ""), plural=True)
        where = _mentions(low, loc or "") or _mentions(low, holder or "")
        if named and where:
            out[item] = (loc, holder)
    return out


def describe_sighting(loc: str, new: Dict[str, Optional[str]], gone: Iterable[str], kinds: Dict[str, str],
                      alike: Optional[Dict[str, str]] = None) -> str:
    """看到的变化写成一句话。alike（agent/alike.py）：一模一样能互换的按种类合成一项——
    "Saw Lin holding 4 cash"，不是四张钞票一张一句。"""
    from alike import fold

    alike = alike or {}

    def labels(names: List[str]) -> List[str]:
        named = [f"{i} ({kinds[i]})" if kinds.get(i) and i not in alike else i for i in names]
        return fold(named, alike)

    parts = []
    ground = labels([i for i, h in new.items() if not h])
    if ground:
        parts.append(f"Saw at {loc}: {', '.join(ground)}.")
    holders: Dict[str, List[str]] = {}
    for i, h in new.items():
        if h:
            holders.setdefault(h, []).append(i)
    for h, items in holders.items():
        parts.append(f"Saw {h} holding {', '.join(labels(items))} at {loc}.")
    gone = list(gone)
    if gone:
        parts.append(f"No longer at {loc}: {', '.join(labels(gone))}.")
    return " ".join(parts)


# ---------- 图读写 ----------

def current_location(world: Any, me: str) -> Optional[str]:
    rows = world.run_query(
        "MATCH (:Person {name: $me})-[:LOCATED_AT]->(l:Location) RETURN l.name AS l", me=me
    ) or []
    return rows[0]["l"] if rows else None


def load_knowledge(world: Any, me: str, *, _seed_missing: bool = True) -> Knowledge:
    """没有任何地点知识的人（旧存档）先按开局规则补种。"""
    if knowledge_mode() == "omniscient":
        return Knowledge(omniscient=True)
    rows = world.run_query(
        """
        MATCH (p:Person {name: $me})
        OPTIONAL MATCH (p)-[:KNOWS]->(l:Location)
        WITH p, collect(l.name) AS places
        OPTIONAL MATCH (p)-[s:KNOWS]->(i:Item)
        RETURN coalesce(p.knows_all, false) AS all, places,
               collect({item: i.name, loc: s.loc, holder: s.holder, t: s.t, kind: i.item_kind,
                        locked: s.locked, state: s.state, state_t: s.state_t,
                        state_src: s.state_src, claims: s.claims}) AS seen
        """,
        me=me,
    ) or []
    if not rows:
        return Knowledge(omniscient=True)
    row = rows[0]
    if row.get("all"):
        return Knowledge(omniscient=True)
    k = Knowledge(places=set(row.get("places") or []))
    for s in row.get("seen") or []:
        if not s.get("item"):
            continue
        k.items[s["item"]] = (s.get("loc") or None, s.get("holder") or None)
        k.kinds[s["item"]] = str(s.get("kind") or "").lower()
        k.times[s["item"]] = float(s.get("t") or 0.0)
        if s.get("locked") is not None:
            k.doors[s["item"]] = bool(s["locked"])
        if s.get("state"):
            k.states[s["item"]] = (json.loads(s["state"]), float(s.get("state_t") or 0.0))
            if s.get("state_src"):
                k.sources[s["item"]] = str(s["state_src"])
        if s.get("claims"):
            k.claims[s["item"]] = [(float(n), float(t)) for n, t in json.loads(s["claims"]).values()]
    clock = world.run_query("MATCH (m:WorldMeta {name: 'WorldMeta'}) RETURN m.sim_time AS t LIMIT 1") or []
    k.now = float((clock[0].get("t") if clock else 0) or 0.0)
    import leads

    k.people = leads.believed_places(world, me, now=k.now)
    import rules_known

    k.hidden_rules = rules_known.hidden(world, me)
    if not k.places and _seed_missing:
        seed(world, me)
        return load_knowledge(world, me, _seed_missing=False)
    return k


def know_places(world: Any, me: str, places: Iterable[str], *, with_neighbors: bool = False) -> None:
    names = {p for p in places if p}
    if not names:
        return
    if with_neighbors:
        rows = world.run_query(
            """
            UNWIND $names AS n
            MATCH (:Location {name: n})-[:ADJACENT_TO|LOCKED_ADJACENT_TO]-(m:Location)
            RETURN DISTINCT m.name AS name
            """,
            names=sorted(names),
        )
        names |= {r["name"] for r in rows if r.get("name")}
    # 只写新认识的地点：每拍都会调用，无变化时不写库（写会让 tick 读缓存失效）
    known = {
        r["name"]
        for r in world.run_query(
            "MATCH (:Person {name: $me})-[:KNOWS]->(l:Location) RETURN l.name AS name",
            me=me,
        )
    }
    missing = sorted(names - known)
    if not missing:
        return
    world.run_query(
        """
        MATCH (p:Person {name: $me})
        UNWIND $names AS n
        MATCH (l:Location {name: n})
        MERGE (p)-[:KNOWS]->(l)
        """,
        me=me, names=missing,
    )
    import leads

    leads.know_of(world, me, missing)


def _mark_looked(world: Any, me: str, loc: str) -> None:
    """她到过、亲眼看过这个地方（KNOWS.seen）。只听说过 / 读到过的地方没有这个标记。"""
    rows = world.run_query(
        "MATCH (:Person {name: $me})-[r:KNOWS]->(:Location {name: $loc}) RETURN r.seen AS seen",
        me=me, loc=loc,
    ) or []
    if rows and not rows[0].get("seen"):  # 只在第一次写：每拍都会调用，写会让 tick 读缓存失效
        world.run_query(
            "MATCH (:Person {name: $me})-[r:KNOWS]->(:Location {name: $loc}) SET r.seen = true",
            me=me, loc=loc,
        )


def unlooked_places(world: Any, me: str) -> List[str]:
    """知道有、但还没去看过的地方（听说的、读到的、只在路过时望见的）。"""
    rows = world.run_query(
        "MATCH (:Person {name: $me})-[r:KNOWS]->(l:Location) WHERE r.seen IS NULL OR r.seen = false "
        "RETURN l.name AS name ORDER BY name",
        me=me,
    ) or []
    return [r["name"] for r in rows if r.get("name")]


def mark(world: Any, me: str) -> str:
    """她知道多少的一个指纹：认识的地方、看过的地方、会的动作。只会增加，变了就是有了新线索。
    （看见的东西不算：吃掉一样、别人拿走一样都会变，那不是线索。新地方看过了，看见的东西也就跟着来了。）"""
    rows = world.run_query(
        """
        MATCH (p:Person {name: $me})
        OPTIONAL MATCH (p)-[r:KNOWS]->(:Location)
        WITH p, count(r) AS places, sum(CASE WHEN r.seen THEN 1 ELSE 0 END) AS looked
        OPTIONAL MATCH ()-[e:EXPECTS]->() WHERE e.who = $me AND e.rel = 'told'
        RETURN places, looked, p.known_actions AS acts, count(e) AS tips
        """,
        me=me,
    ) or []
    if not rows:
        return ""
    r = rows[0]
    acts = len(_as_list(r.get("acts")))
    tips = f"/{r['tips']}" if r.get("tips") else ""  # 听说了谁、哪里跟什么有关（leads.py）
    return f"{r.get('places') or 0}/{r.get('looked') or 0}/{acts}{tips}"


def learn(world: Any, me: str, beliefs: Dict[str, Belief], *, t: float = 0.0,
          source: str = "seen", times: Optional[Dict[str, float]] = None) -> None:
    if not beliefs:
        return
    import leads

    leads.lost(world, me, beliefs)  # 原来以为在别处的：那里少一件
    rows = [
        {"item": i, "loc": loc, "holder": holder, "t": float((times or {}).get(i, t))}
        for i, (loc, holder) in beliefs.items()
    ]
    world.run_query(
        """
        MATCH (p:Person {name: $me})
        UNWIND $rows AS r
        MATCH (i:Item {name: r.item})
        MERGE (p)-[s:KNOWS]->(i)
        SET s.loc = coalesce(r.loc, ''), s.holder = coalesce(r.holder, ''), s.t = r.t, s.source = $source
        """,
        me=me, rows=rows, source=source,
    )
    know_places(world, me, {loc for loc, _ in beliefs.values() if loc})
    if source != "seen":  # 亲眼看到的由 observe 整个记
        leads.heard_of(world, me, beliefs, t=t, source=source)


def forget(world: Any, me: str, items: Iterable[str]) -> None:
    names = list(items)
    if names:
        world.run_query(
            "MATCH (:Person {name: $me})-[s:KNOWS]->(i:Item) WHERE i.name IN $names DELETE s",
            me=me, names=names,
        )


def observe(world: Any, me: str, loc: Optional[str], *, t: float = 0.0, places: bool = False,
            doors: Optional[List[str]] = None) -> Tuple[Dict[str, Optional[str]], List[str], Dict[str, str]]:
    """看一眼当前地点：更新信念。返回 (新看到的, 不再成立的（不含自己拿走的）, 类别)。
    doors：给一个列表就把门锁跟她以为的不一样的那几句（"The door to Vault is locked."）加进去。"""
    if not loc:
        return {}, [], {}
    got = see_doors(world, me, loc, t=t)
    if doors is not None:
        doors.extend(got)
    if places:
        know_places(world, me, [loc], with_neighbors=True)
        _mark_looked(world, me, loc)
    import leads

    leads.saw_people(world, me, loc, t=t)
    leads.looked_for(world, me, loc, t=t)
    rows = world.run_query(
        """
        MATCH (i:Item)-[:LOCATED_AT]->(:Location {name: $loc})
        RETURN i.name AS item, null AS holder, i.item_kind AS kind
        UNION ALL
        MATCH (p:Person)-[:LOCATED_AT]->(:Location {name: $loc}) WHERE p.name = $me OR coalesce(p.invisible, false) = false
        OPTIONAL MATCH (p)-[:HAS_ITEM]->(i:Item)
        RETURN i.name AS item, p.name AS holder, i.item_kind AS kind
        """,
        loc=loc, me=me,
    ) or []
    seen: Dict[str, Optional[str]] = {}
    present: Set[str] = set()
    kinds: Dict[str, str] = {}
    mine: Set[str] = set()
    for r in rows:
        if r.get("holder"):
            present.add(r["holder"])
        if r.get("holder") == me and r.get("item"):
            mine.add(r["item"])
        if not r.get("item") or r.get("holder") == me:
            continue
        seen[r["item"]] = r.get("holder")
        kinds[r["item"]] = str(r.get("kind") or "").lower()
    believed: Dict[str, Belief] = {}
    for r in world.run_query(
        """
        MATCH (:Person {name: $me})-[s:KNOWS]->(i:Item)
        WHERE s.loc = $loc OR s.holder IN $present OR i.name IN $seen
        RETURN i.name AS item, s.loc AS loc, s.holder AS holder, i.item_kind AS kind
        """,
        me=me, loc=loc, present=sorted(present), seen=sorted(seen),
    ) or []:
        believed[r["item"]] = (r.get("loc") or None, r.get("holder") or None)
        kinds.setdefault(r["item"], str(r.get("kind") or "").lower())
    new, gone = diff_sighting(loc, seen, believed, present)
    learn(world, me, {i: (None if h else loc, h) for i, h in new.items()}, t=t)
    forget(world, me, gone)
    leads.saw_place(world, me, loc, t=t)
    leads.meet(world, me, present, t=t)
    return new, [i for i in gone if i not in mine], kinds


def see_doors(world: Any, me: str, loc: str, *, t: float = 0.0) -> List[str]:
    """站在 loc 看得到的门（在这边的、通到这边的）：锁没锁记进信念。
    返回跟她原来以为的不一样的那几句（没见过的门原来当它开着，看到锁着才算一句）。没变就不写库。"""
    rows = world.run_query(
        """
        MATCH (d:Item)-[:LOCATED_AT]->(here:Location)
        WHERE toLower(coalesce(d.item_kind, '')) = 'door' AND (here.name = $loc OR d.connects_to = $loc)
        OPTIONAL MATCH (:Person {name: $me})-[s:KNOWS]->(d)
        RETURN d.name AS door, here.name AS here, coalesce(d.connects_to, '') AS there,
               coalesce(d.locked, false) AS locked, s.locked AS believed
        """,
        loc=loc, me=me,
    ) or []
    notes, changed = [], []
    for r in rows:
        if not r.get("door"):
            continue
        locked = bool(r.get("locked"))
        believed = r.get("believed")
        if believed is not None and bool(believed) == locked:
            continue
        changed.append({"door": r["door"], "loc": r.get("here") or "", "locked": locked})
        if locked != bool(believed or False):  # 没见过的当它开着：看到开着不用说
            other = r["there"] if r.get("here") == loc else r.get("here")
            notes.append(f"The door to {other} ({r['door']}) is {'locked' if locked else 'open now'}.")
    if changed:
        world.run_query(
            """
            MATCH (p:Person {name: $me})
            UNWIND $rows AS r
            MATCH (d:Item {name: r.door})
            MERGE (p)-[s:KNOWS]->(d)
            SET s.locked = r.locked, s.t = $t, s.loc = coalesce(s.loc, r.loc), s.holder = coalesce(s.holder, ''),
                s.source = coalesce(s.source, 'seen')
            """,
            me=me, rows=changed, t=float(t),
        )
    return notes


def note_state(world: Any, me: str, loc: str, *, t: float = 0.0) -> None:
    """记下 loc 的固定设施眼下是什么样（离开时、开局时）。在场时规划直接看真的，不用一直记。"""
    rows = world.run_query(
        "MATCH (i:Item)-[:LOCATED_AT]->(:Location {name: $loc}) WHERE i.portable = false AND i.script IS NOT NULL "
        "RETURN i.name AS item, properties(i) AS props", loc=loc) or []
    seen = []
    for r in rows:
        props = dict(r.get("props") or {})
        state = {p: props[p] for p in sorted(state_keys(props)) if props.get(p) is not None}
        if state:
            seen.append({"item": r["item"], "state": json.dumps(state)})
    if seen:
        world.run_query(
            """
            MATCH (p:Person {name: $me})
            UNWIND $rows AS r
            MATCH (i:Item {name: r.item})
            MERGE (p)-[s:KNOWS]->(i)
            ON CREATE SET s.loc = $loc, s.holder = '', s.t = $t, s.source = 'seen'
            SET s.state = r.state, s.state_t = $t, s.state_src = null, s.claims = null
            """, me=me, rows=seen, loc=loc, t=float(t))


def hear_state(world: Any, me: str, item: str, loc: str, state: Dict[str, Any], *, t: float, source: str) -> bool:
    """别人告诉她那件固定设施是什么样（t：那是什么时候看到的）。她自己知道得更晚的不改。"""
    know_places(world, me, [loc])
    return bool(world.run_query(
        """
        MATCH (p:Person {name: $me}) MATCH (i:Item {name: $item})
        MERGE (p)-[s:KNOWS]->(i)
        ON CREATE SET s.loc = $loc, s.holder = '', s.t = $t, s.source = $src
        WITH s WHERE s.state_t IS NULL OR s.state_t < $t
        SET s.state = $state, s.state_t = $t, s.state_src = $src
        RETURN 1 AS ok
        """, me=me, item=item, loc=loc, state=json.dumps(state), t=float(t), src=source))


def hear_plan(world: Any, me: str, item: str, loc: str, who: str, n: int, *, t: float) -> None:
    """who 说他要去 item 采 n 件：她当那几件没了（believed_props）。同一个人再说只留最后一次。"""
    know_places(world, me, [loc])
    rows = world.run_query(
        "MATCH (p:Person {name: $me}) MATCH (i:Item {name: $item}) MERGE (p)-[s:KNOWS]->(i) "
        "ON CREATE SET s.loc = $loc, s.holder = '', s.t = $t, s.source = $src RETURN s.claims AS c",
        me=me, item=item, loc=loc, t=float(t), src=f"told:{who}") or []
    claims = json.loads((rows[0].get("c") if rows else None) or "{}")
    claims[who] = [n, float(t)]
    world.run_query("MATCH (:Person {name: $me})-[s:KNOWS]->(:Item {name: $item}) SET s.claims = $c",
                    me=me, item=item, c=json.dumps(claims))


def changed_door(world: Any, me: str, door: str, locked: bool) -> None:
    """me 自己动手把 door 打开 / 锁上了，人未必在门边：她以为的也跟着变。原来不知道有这扇门的，还是不知道。"""
    world.run_query("MATCH (:Person {name: $me})-[s:KNOWS]->(:Item {name: $d}) WHERE s.locked IS NOT NULL SET s.locked = $l",
                    me=me, d=door, l=bool(locked))


def door_pairs(world: Any, me: str, k: Optional[Knowledge] = None) -> Tuple[Set[Tuple[str, str]], Set[Tuple[str, str]]]:
    """寻路（只有 move 的那种）用：门按她的信念，跟真相不一样的那几对地点。
    返回 (她以为通、其实锁着的, 她以为锁着、其实开着的)，每对两个方向都有。全知的人两个都空。"""
    k = k if k is not None else load_knowledge(world, me)
    if k.omniscient:
        return set(), set()
    rows = world.run_query(
        """
        MATCH (d:Item)-[:LOCATED_AT]->(here:Location)
        WHERE toLower(coalesce(d.item_kind, '')) = 'door' AND coalesce(d.connects_to, '') <> ''
        RETURN d.name AS door, here.name AS here, d.connects_to AS there, coalesce(d.locked, false) AS locked
        """,
    ) or []
    extra, shut = set(), set()
    for r in rows:
        a, b = r.get("here"), r.get("there")
        if not a or not b or a == b:
            continue
        locked, believed = bool(r.get("locked")), k.thinks_locked(str(r["door"]))
        if locked and not believed:
            extra |= {(a, b), (b, a)}
        elif believed and not locked:
            shut |= {(a, b), (b, a)}
    return extra, shut


def seed(world: Any, me: str, spec: Optional[Dict[str, Any]] = None) -> None:
    """开局知识：起始地点及相邻地点里的东西；spec 可额外指定 places / items，或 all。
    newcomer：刚到这里的外来人，只看得到脚下这一处；相邻的地方只知道有，里面有什么、谁在那、门锁没锁都不知道。"""
    spec = spec or {}
    world.run_query(
        "MATCH (p:Person {name: $me}) SET p.knows_all = $all", me=me, all=bool(spec.get("all"))
    )
    if spec.get("all"):
        return
    rows = world.run_query(
        """
        MATCH (p:Person {name: $me})-[:LOCATED_AT]->(l:Location)
        OPTIONAL MATCH (l)-[:ADJACENT_TO]-(n:Location)
        RETURN l.name AS home, collect(DISTINCT n.name) AS near
        """,
        me=me,
    ) or []
    looked: List[str] = []
    if rows and rows[0].get("home"):
        looked = [rows[0]["home"], *([] if spec.get("newcomer") else rows[0].get("near") or [])]
    looked += [str(p) for p in spec.get("places") or []]
    for loc in dict.fromkeys(looked):
        observe(world, me, loc, places=True)
        note_state(world, me, loc)
    names = [str(i) for i in spec.get("items") or []]
    if names:
        beliefs: Dict[str, Belief] = {}
        for r in world.run_query(
            """
            MATCH (i:Item) WHERE i.name IN $names
            OPTIONAL MATCH (i)-[:LOCATED_AT]->(l:Location)
            OPTIONAL MATCH (h:Person)-[:HAS_ITEM]->(i)
            RETURN i.name AS item, l.name AS loc, h.name AS holder
            """,
            names=names,
        ) or []:
            if r.get("holder") != me and (r.get("loc") or r.get("holder")):
                beliefs[r["item"]] = (None if r.get("holder") else r.get("loc"), r.get("holder"))
        learn(world, me, beliefs, source="told")
    import leads

    leads.meet(world, me, leads.acquaintances(world, me))  # 早就认识的人


def share_from_dialogue(world: Any, lines: List[Dict[str, str]], a: str, b: str) -> Dict[str, List[str]]:
    """对话里说出口的「X 在 Y」传给听者。返回 听者 -> 学到的描述。"""
    if knowledge_mode() == "omniscient":
        return {}
    gained: Dict[str, List[str]] = {}
    cache: Dict[str, Knowledge] = {}

    def k_of(name: str) -> Knowledge:
        if name not in cache:
            cache[name] = load_knowledge(world, name)
        return cache[name]

    for line in lines:
        speaker, text = line.get("speaker", ""), line.get("text", "")
        listener = b if speaker == a else a
        if not speaker or not text or listener == speaker:
            continue
        said = mentioned_beliefs(text, k_of(speaker))
        mine = k_of(listener)
        if mine.omniscient:
            continue
        fresh = {
            i: bel for i, bel in said.items()
            if mine.items.get(i) != bel and mine.times.get(i, -1.0) <= k_of(speaker).times.get(i, 0.0)
        }
        places = [p for p in k_of(speaker).places if p not in mine.places and _mentions(text.lower(), p)]
        if fresh:
            learn(world, listener, fresh, source=f"told:{speaker}", times=k_of(speaker).times)
        if places:
            know_places(world, listener, places)
        if fresh or places:
            cache.pop(listener, None)
            notes = [f"{i} is {'with ' + h if h else 'at ' + str(l)}" for i, (l, h) in fresh.items()]
            notes += [f"{p} exists" for p in places]
            gained.setdefault(listener, []).extend(notes)
    return gained


# ---------- 事实（Fact）：知道的事、听来的传言 ----------
#
# 一件事是一个 :Fact 节点 {text, faction, rumor}；知道它 = (:Person)-[:KNOWS]->(:Fact)。
# 传言就是 rumor = true 的 Fact：听说的，未必是真的（可以 -[:ABOUT_FACT]-> 它说的那件真事）。
# 给提示词 / 界面用的种类：kind = "rumor" | "fact"。

FACT_FIELDS = (
    "f.name AS name, coalesce(f.text, f.name) AS text, "
    "CASE WHEN coalesce(f.rumor, false) THEN 'rumor' ELSE 'fact' END AS kind, coalesce(f.faction, '') AS faction"
)


def facts_of(world: Any, me: str, *, kind: Optional[str] = None, names: Optional[Iterable[str]] = None,
             limit: int = 0) -> List[Dict[str, Any]]:
    """她知道的事：[{name, text, kind, faction}]，按名字排。
    kind = "fact" / "rumor" 只要一种；names 只看这几件；limit > 0 最多这么多条。"""
    where = []
    if kind == "rumor":
        where.append("coalesce(f.rumor, false)")
    elif kind == "fact":
        where.append("NOT coalesce(f.rumor, false)")
    if names is not None:
        where.append("f.name IN $names")
    rows = world.run_query(
        "MATCH (:Person {name: $me})-[:KNOWS]->(f:Fact) "
        + (f"WHERE {' AND '.join(where)} " if where else "")
        + f"RETURN {FACT_FIELDS} ORDER BY name" + (" LIMIT $lim" if limit > 0 else ""),
        me=me, names=sorted(set(names or [])), lim=int(limit),
    ) or []
    return [dict(r) for r in rows if r.get("name")]


def seen_things(world: Any, me: str) -> List[Dict[str, Any]]:
    """她知道在哪个地方放着的东西（不算钱、不算谁手里的）：[{name, kind, loc, t, props}]，最近知道的在前。"""
    rows = world.run_query(
        """
        MATCH (:Person {name: $me})-[s:KNOWS]->(i:Item)
        WHERE s.loc IS NOT NULL AND coalesce(s.holder, '') = '' AND coalesce(i.item_kind, '') <> 'cash'
        RETURN i.name AS name, coalesce(i.item_kind, i.archetype, '') AS kind, s.loc AS loc,
               coalesce(s.t, 0.0) AS t, properties(i) AS props
        ORDER BY t DESC, name
        """, me=me) or []
    return [dict(r) for r in rows if r.get("name") and r.get("loc")]


def known_about(world: Any, me: str, name: str) -> List[str]:
    """me 知道的、跟 name（人、东西、地方）有关的事、做法、配方，还有它在哪（"@place"）。"""
    import leads

    rows = world.run_query(
        """
        MATCH (:Person {name: $me})-[:KNOWS]->(k) WHERE (k:Fact AND (any(m IN coalesce(k.mentions, []) WHERE m ENDS WITH ':' + $x)
            OR EXISTS { MATCH (k)-[:TELLS]->(:Method)-[:CHANGES|REQUIRES]->({name: $x}) }))
            OR (k:Method AND EXISTS { MATCH (k)-[:CHANGES|REQUIRES]->({name: $x}) })
            OR (k:Recipe AND EXISTS { MATCH (i:Item {name: $x}) WHERE toLower(k.makes) IN
                [toLower(coalesce(i.archetype, '')), toLower(coalesce(i.item_kind, ''))] })
        RETURN DISTINCT k.name AS n ORDER BY n
        """, me=me, x=name) or []
    at = leads.place_of(world, me, name) or {}
    return [str(r["n"]) for r in rows] + (["@place"] if at.get("known") and (at.get("loc") or at.get("holder")) else [])


def knows_fact(world: Any, me: str, fact: str) -> bool:
    if not me or not fact:
        return False
    return bool(world.run_query(
        "MATCH (:Person {name: $me})-[:KNOWS]->(:Fact {name: $f}) RETURN 1 AS ok LIMIT 1", me=me, f=fact,
    ))


def learn_facts(world: Any, me: str, facts: Iterable[str], *, source: str = "") -> List[str]:
    """她知道了这几件事（Fact 得已经在图里）。返回原来不知道、这次才知道的。"""
    names = sorted({str(f) for f in facts if f})
    if not me or not names:
        return []
    rows = world.run_query(
        """
        MATCH (p:Person {name: $me})
        UNWIND $names AS n
        MATCH (f:Fact {name: n})
        OPTIONAL MATCH (p)-[old:KNOWS]->(f)
        WITH p, f, old WHERE old IS NULL
        CREATE (p)-[:KNOWS {source: $source}]->(f)
        RETURN f.name AS name
        """,
        me=me, names=names, source=source,
    ) or []
    if rows:
        import leads
        import methods

        leads.learned(world, me, [r["name"] for r in rows])
        methods.believe(world, me, [r["name"] for r in rows], source=source)
    return sorted(r["name"] for r in rows if r.get("name"))


def knowers(world: Any, fact: str, *, besides: str = "") -> List[Dict[str, str]]:
    """知道这件事的人（besides 那个人除外）：[{person, text}]，按名字排。"""
    rows = world.run_query(
        """
        MATCH (p:Person)-[:KNOWS]->(f:Fact {name: $f})
        WHERE p.name <> $besides
        RETURN p.name AS person, coalesce(f.text, '') AS text ORDER BY person
        """,
        f=fact, besides=besides,
    ) or []
    return [dict(r) for r in rows]


def add_fact(world: Any, name: str, text: str, *, rumor: bool = False,
             faction: Optional[str] = None, about: Optional[str] = None,
             known_by: Iterable[str] = (), tags: Iterable[str] = (),
             rules: Iterable[Dict[str, Any]] = (), depth: int = 0) -> None:
    """往世界里放一件事（建世界、剧情补丁用）；known_by 的人一开始就知道。
    kinds：它说的是哪几类东西（tags 写明的 + 话里提到的）：懂这件事的人就跟这几类有关（leads.py）。"""
    import leads

    kinds = {leads.canon(t) for t in tags or () if str(t or "").strip()} | set(leads.kinds_in(text))
    props: Dict[str, Any] = {"text": text, "rumor": bool(rumor),
                             "kinds": sorted(kinds), "mentions": leads.mentions(world, text)}
    if depth:  # 闲聊时会主动说起，多深（small_talk.py）
        props["depth"] = int(depth)
    if faction:
        props["faction"] = faction
    if rules:  # 这件事说明的规则（rules_known.py）：知道了它才知道
        props["rules"] = json.dumps(list(rules), ensure_ascii=False)
    world.run_query("MERGE (f:Fact {name: $n}) SET f += $props", n=name, props=props)
    if about:
        world.run_query(
            "MATCH (f:Fact {name: $n}), (t:Fact {name: $about}) WHERE f <> t MERGE (f)-[:ABOUT_FACT]->(t)",
            n=name, about=about,
        )
    import methods

    methods.ground(world, name)
    people = [p for p in known_by if p]
    if people:
        world.run_query(
            """
            UNWIND $people AS who
            MATCH (p:Person {name: who}), (f:Fact {name: $n})
            MERGE (p)-[:KNOWS]->(f)
            """,
            people=people, n=name,
        )
        for who in people:
            leads.learned(world, who, [name])
            # 建世界时还没人有地点知识：等开局知识种好了，builder 再一起记
            if world.run_query("MATCH (:Person {name: $n})-[:KNOWS]->(:Location) RETURN 1 AS ok LIMIT 1", n=who):
                methods.believe(world, who, [name])


# ---------- 配方（Recipe） ----------
#
# 配方只写在内容包的 recipes/*.json；建世界时每个配方在图里有一个 :Recipe 节点，名字就是那个制作动作
# {label, text, makes, needs, station}。(:Person)-[:KNOWS]->(:Recipe) = 学过，说得清怎么做，能教别人。
# 能不能动手做还是看 known_actions（没这个属性的人什么都会做，可没学过的说不出做法）；两样只在 learn_actions 里一起写。

def recipe_nodes(content: Any = None) -> List[Dict[str, Any]]:
    if content is None:
        from content import get_content

        content = get_content()
    out = []
    for name, spec in sorted((content.actions or {}).items()):
        rpg = spec.get("rpg") or {}
        if rpg.get("system") != "craft":
            continue
        made = rpg.get("output") or {}
        out.append({"name": name, "label": str(spec.get("label") or name), "text": str(spec.get("description") or ""),
                    "makes": str(made.get("archetype") or made.get("item_kind") or "").lower(),
                    "needs": [str(k) for k in rpg.get("inputs") or []], "station": str(rpg.get("station") or "")})
    return out


def add_recipes(world: Any) -> int:
    """图里补上还没有的配方节点；开局就写明会哪几样的人（known_actions）连上。都有了就只读不写。返回补了几个。"""
    have = {r["n"] for r in world.run_query("MATCH (r:Recipe) RETURN r.name AS n") or []}
    new = [r for r in recipe_nodes() if r["name"] not in have]
    if not new:
        return 0
    world.run_query("UNWIND $rows AS row MERGE (r:Recipe {name: row.name}) SET r += row", rows=new)
    for p in world.run_query("MATCH (p:Person) WHERE p.known_actions IS NOT NULL "
                             "RETURN p.name AS n, p.known_actions AS acts") or []:
        learn_actions(world, p["n"], _as_list(p["acts"]))
    return len(new)


def learn_actions(world: Any, me: str, actions: Iterable[str], *, source: str = "") -> List[str]:
    """她学会了这几样做法：记进 known_actions（没这个属性的人本来就都做得了，不用记），配方的连上那个节点。
    返回这次新学到的。"""
    names = sorted({str(a) for a in actions if a})
    rows = world.run_query("MATCH (p:Person {name: $me}) RETURN properties(p) AS p", me=me) if me and names else []
    if not rows:
        return []
    known = known_actions(rows[0].get("p"))
    new = {a for a in names if known is not None and a not in known}
    if new:
        import json

        # 和建世界时一样存成 JSON 字符串（director/builder.py 把列表属性都这样存）
        world.run_query("MATCH (p:Person {name: $n}) SET p.known_actions = $v", n=me, v=json.dumps(sorted(known | new)))
    linked = world.run_query(
        "MATCH (p:Person {name: $me}) UNWIND $names AS n MATCH (r:Recipe {name: n}) "
        "WHERE NOT (p)-[:KNOWS]->(r) CREATE (p)-[:KNOWS {source: $source}]->(r) RETURN r.name AS n",
        me=me, names=names, source=source) or []
    return sorted(new | {r["n"] for r in linked if r.get("n")})


def recipes_for(world: Any, me: str, what: str) -> List[Dict[str, Any]]:
    """她学过的、做得出 what 这类东西的配方（what 也可以就是配方的名字）。"""
    rows = world.run_query(
        "MATCH (:Person {name: $me})-[:KNOWS]->(r:Recipe) WHERE toLower($x) IN [r.makes, toLower(r.name)] "
        "RETURN properties(r) AS r ORDER BY r.name", me=me, x=str(what or "")) or []
    return [dict(r["r"]) for r in rows]


def recipe_wanted(world: Any, me: str, kind: str) -> str:
    """她缺 kind 这类东西，它是做得出来的，她却还不会：那个配方的名字；没有是 ""。"""
    made = [r["name"] for r in recipe_nodes() if r["makes"] == str(kind or "").lower()]
    if not made:
        return ""
    rows = world.run_query("MATCH (p:Person {name: $me}) RETURN properties(p) AS p", me=me) or []
    hidden = unknown_actions(rows[0].get("p") if rows else {})
    return next((n for n in made if n in hidden), "")


# ---------- 旧世界 / 旧存档 ----------

_LEGACY = (("KNOWS_PLACE", "Location"), ("SAW", "Item"), ("KNOWS_FACT", "Fact"), ("BELIEVES", "Fact"))


def migrate(world: Any) -> Dict[str, int]:
    """旧的四种关系（KNOWS_PLACE / SAW / KNOWS_FACT / BELIEVES）和 :Rumor 节点换成一种 KNOWS 和 :Fact。
    可以反复调用；什么旧的都没有时只读不写。"""
    out: Dict[str, int] = {}
    rows = world.run_query(
        "MATCH (r:Rumor) SET r:Fact, r.rumor = true REMOVE r:Rumor RETURN count(r) AS n"
    ) if _any(world, "MATCH (r:Rumor) RETURN 1 AS ok LIMIT 1") else []
    out["rumors"] = int((rows or [{}])[0].get("n") or 0)
    for rel, label in _LEGACY:
        if not _any(world, f"MATCH ()-[:{rel}]->() RETURN 1 AS ok LIMIT 1"):
            out[rel] = 0
            continue
        rows = world.run_query(
            f"""
            MATCH (p:Person)-[old:{rel}]->(x:{label})
            MERGE (p)-[k:KNOWS]->(x)
            SET k += properties(old)
            DELETE old
            RETURN count(*) AS n
            """
        ) or []
        out[rel] = int((rows or [{}])[0].get("n") or 0)
    import leads

    import methods

    add_recipes(world)
    methods.add_methods(world)
    leads.backfill(world)
    return out


def _any(world: Any, cypher: str) -> bool:
    return bool(world.run_query(cypher))
