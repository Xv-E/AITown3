"""疑问和结论：一个人心里挂着一个问题，把知道的事凑起来，自己得出答案，再照答案去做。

不管问的是什么（谁干的、东西在谁手里、该信谁），办法都一样；内容里只写两处：
  Person.question        他想弄清楚的那句话（question_topic：问别人时说的是哪一类事，对着 Fact.kinds，如 murder_night）
  动作的 answers: "w"    拿得出答案才做得了的动作（如指认）：参数 w 就是那个答案

  leads   还能去哪里找：见过没细看的、没问过的人、没去过的地方；有了结论先照它去做
  due     该不该想一次：多了几件新发现 / 能查的都查完了 / 照上次的结论做了可没成
  think   大模型把他知道的事逐个答案地权衡一遍 → 答案、凭哪几件、有没有把握、还想查什么。只读，可以放到后台
  adopt   记下来。凭的得是他真知道的事，答案得是他知道的人、东西或地方；对不对没有人告诉他，只能去做了才知道
  acted   照结论做了：没成就记着，没有新发现不会再拿同一个答案去试

写在人身上（Person.conclusion）：{answer, because: [Fact], sure, why, look_into: [名字], facts: 想的时候知道几件,
  final: 能查的都查完了才想的, tried: {答案: 那时知道几件}, snag: 上次照着做卡在哪, asked}
有把握（sure）要经得起再查：凭的事里得有提到这个答案的，而且多了新发现再想一遍还是它；能查的都查完了才不等。
没有大模型（rules 档）只查不下结论。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

PROP = "conclusion"
NEWS = 4          # 多知道了这么多件：值得重新想想
AGAIN = 12.5      # 没想出来的，过一个钟头再想
MAX_FACTS = 60
ACT, HERE_READ, HERE_ASK, READ, SHUT, SEARCH, ASK = 100, 90, 80, 70, 65, 60, 50  # 先照结论做，再眼前的，再远处的
WANTED = 25       # 他自己说想查的往前排

Conclusion = Dict[str, Any]


# ---------- 存取 ----------

def question(world: Any, who: str) -> Tuple[str, str]:
    """(他想弄清楚的那句话, 问别人时说的是哪一类事)；没有是 ("", "")。"""
    rows = world.run_query("MATCH (p:Person {name: $n}) RETURN p.question AS q, p.question_topic AS t", n=who) or []
    return (str(rows[0].get("q") or "").strip(), str(rows[0].get("t") or "").strip()) if rows else ("", "")


def load(world: Any, who: str) -> Conclusion:
    rows = world.run_query(f"MATCH (p:Person {{name: $n}}) RETURN p.{PROP} AS c", n=who) or []
    try:
        got = json.loads(rows[0].get("c") or "{}") if rows else {}
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _save(world: Any, who: str, c: Conclusion) -> None:
    world.run_query(f"MATCH (p:Person {{name: $n}}) SET p.{PROP} = $c", n=who, c=json.dumps(c, ensure_ascii=False))


def _facts(world: Any, who: str) -> int:
    rows = world.run_query("MATCH (:Person {name: $n})-[:KNOWS]->(f:Fact) RETURN count(f) AS n", n=who) or []
    return int(rows[0].get("n") or 0) if rows else 0


def _spent(c: Conclusion, facts: int) -> List[str]:
    """照着做过、没成，之后又没有新发现的答案。"""
    return sorted(a for a, had in (c.get("tried") or {}).items() if facts <= int(had))


def _settling() -> Dict[str, str]:
    """拿答案去做的动作 → 哪个参数是答案。"""
    from content import get_content

    return {name: str(spec["answers"]) for name, spec in get_content().actions.items() if spec.get("answers")}


# ---------- 还能去哪里找 ----------

def _open_ends(world: Any, who: str, topic: str) -> List[Dict[str, Any]]:
    """只看他自己去过、见过、问过的：没细看的、没问过的、没去过的。"""
    rows = world.run_query(
        """
        MATCH (me:Person {name: $n})
        OPTIONAL MATCH (me)-[:LOCATED_AT]->(here:Location)
        CALL (me) {
            MATCH (me)-[:VISITED]->(:Location)<-[:LOCATED_AT]-(i:Item) RETURN i
            UNION MATCH (me)-[:HAS_ITEM]->(i:Item) RETURN i
        }
        WITH me, here, i
        RETURN i.name AS name, i.teaches IS NOT NULL AND NOT EXISTS { (me)-[:READ]->(i) } AS unread,
            EXISTS { (i)-[:LOCATED_AT]->(here) } OR EXISTS { (me)-[:HAS_ITEM]->(i) } AS near,
            CASE WHEN coalesce(i.locked, false) AND i.connects_to IS NOT NULL
                AND NOT EXISTS { (me)-[:VISITED]->(:Location {name: i.connects_to}) } THEN i.connects_to END AS behind
        ORDER BY name
        """, n=who) or []
    out: List[Dict[str, Any]] = []
    behind = {r["behind"] for r in rows if r["behind"]}
    for r in rows:
        if r["unread"]:
            out.append({"about": r["name"], "priority": HERE_READ if r["near"] else READ, "goal": "Perform action",
                        "target_entity": "read", "args": [r["name"]], "reason": f"{r['name']} has not been looked at closely yet"})
        if r["behind"]:
            out.append({"about": r["behind"], "priority": SHUT, "goal": "Go to location", "target_entity": r["behind"],
                        "reason": f"nobody has looked behind the {r['name']} yet"})
    for r in world.run_query(
            "MATCH (me:Person {name: $n})-[:VISITED]->(:Location)-[:ADJACENT_TO]->(l:Location) "
            "WHERE NOT EXISTS { (me)-[:VISITED]->(l) } RETURN DISTINCT l.name AS name ORDER BY name", n=who) or []:
        if r["name"] not in behind:
            out.append({"about": r["name"], "priority": SEARCH, "goal": "Go to location", "target_entity": r["name"],
                        "reason": f"{r['name']} has not been searched yet"})
    if topic:
        import knowledge

        k = knowledge.load_knowledge(world, who)
        for r in world.run_query(
                "MATCH (me:Person {name: $n}), (w:Person) WHERE w <> me AND coalesce(w.role, '') <> 'player' "
                "AND coalesce(w.hp, 1) > 0 AND NOT w.name IN coalesce(me.asked_people, []) "
                "RETURN w.name AS name, EXISTS { MATCH (me)-[:LOCATED_AT]->(l)<-[:LOCATED_AT]-(w) } AS near ORDER BY name",
                n=who) or []:
            if k.omniscient or r["near"] or r["name"] in k.people:
                out.append({"about": r["name"], "priority": HERE_ASK if r["near"] else ASK, "goal": "Gain information",
                            "target_entity": r["name"], "topic": f"{topic.replace('_', ' ')}: what they saw or heard, and who was where",
                            "ask": topic, "reason": f"{r['name']} has not been asked yet"})
    return out


def leads(world: Any, who: str) -> List[Dict[str, Any]]:
    """为了弄清楚心里的疑问，下一步能做的，急的在前。没有疑问就没有。"""
    q, topic = question(world, who)
    if not q:
        return []
    c = load(world, who)
    want = {str(x).lower() for x in c.get("look_into") or []}
    out = []
    for g in _open_ends(world, who, topic):
        about, ask = g.pop("about"), g.pop("ask", None)
        if about.lower() in want:
            g.update(priority=g["priority"] + WANTED, reason=f"wants to know more about {about}")
        out.append({**g, **({"about": ask} if ask else {}), "source": "lead"})
    act = _act_on(world, who, c)
    if act:
        out.append({**act, "source": "lead", "priority": ACT + WANTED})
    return sorted(out, key=lambda g: -g["priority"])


def _act_on(world: Any, who: str, c: Conclusion) -> Optional[Dict[str, Any]]:
    """有把握的结论 → 照它去做的那件事。做过没成的，得重新想过还是它才算。"""
    if not c.get("answer") or not (c.get("sure") or c.get("final")) \
            or int(c.get("facts") or 0) <= int((c.get("tried") or {}).get(c["answer"], -1)):
        return None
    from content import get_content

    kinds = {str(k).lower() for r in world.run_query("MATCH (n {name: $n}) RETURN labels(n) AS l", n=c["answer"]) or []
             for k in r["l"]}
    for name, param in _settling().items():
        spec = next((p for p in get_content().actions[name].get("params") or [] if p.get("name") == param), {})
        if str(spec.get("type") or "").lower() in kinds:
            return {"goal": "Perform action", "target_entity": name, "args": [c["answer"]],
                    "reason": c.get("why") or f"concluded that it is {c['answer']}"}
    return None


# ---------- 想 ----------

def due(world: Any, who: str, *, now: float) -> str:
    """该想一次了：缘由；不用想是 ""。"""
    q, topic = question(world, who)
    if not q:
        return ""
    c, facts = load(world, who), _facts(world, who)
    if facts < 2 or c.get("missed") and now - float(c.get("asked") or 0.0) < AGAIN:
        return ""
    if _act_on(world, who, c):
        return ""  # 已经有结论：先去做
    if facts >= int(c.get("facts") or 0) + NEWS:
        return "There is news to weigh."
    if _open_ends(world, who, topic):
        return ""
    if not c.get("final") or facts > int(c.get("facts") or 0) or c.get("answer") in _spent(c, facts):
        return "Everything there was to look into has been looked into."
    return ""


def _prompt(who: str, q: str, k: Dict[str, Any], facts: List[Dict[str, Any]], c: Conclusion, spent: List[str],
            final: bool, wrong: str) -> str:
    me = k["person"]
    told = "\n".join(f"- {f['name']}: {f.get('text') or f['name']}" for f in facts)
    before = f"Last time {who} thought: {c['answer']} ({c.get('why') or ''})\n" if c.get("answer") else ""
    if spent:
        before += f"Acted on already, and it did not hold up: {', '.join(spent)}. It must be something else, unless a new fact changes that.\n"
    if c.get("snag"):
        before += f"What stood in the way last time: {c['snag']}\n"
    return (
        f"{who} is trying to work out: {q}\n"
        f"{'About ' + who + ': ' + str(me.get('background')) if me.get('background') else ''}\n"
        f"Everything {who} knows about it (name: what it says):\n{told}\n{before}\n"
        f"People: {', '.join(sorted(k['people'])) or 'nobody'}\n"
        f"Things: {', '.join(sorted(k['things'])[:60]) or 'none'}\n"
        f"Places: {', '.join(sorted(k['places'])) or 'none'}\n\n"
        "Reason only from the facts above. Go through every possible answer in turn: which facts point to it, and which rule it "
        "out. Physical traces and what somebody else saw count for more than what a person says about themselves, which may be a lie. "
        "Somebody having a quarrel or a reason is not proof by itself, and neither is somebody knowing about something or "
        "telling about it. Two facts that fit together (a thing found in one place "
        "and what it is missing from) count most.\n"
        + ("There is nothing left to look into: give the answer the facts support best.\n" if final else
           "If the facts do not settle it yet, say sure: false and name what to look into next.\n")
        + (f"Your last answer did not work: {wrong}. Try again.\n" if wrong else "")
        + 'Answer with JSON only: {"weighed": [{"answer": NAME, "for": [fact names], "against": [fact names]}], '
          '"answer": NAME or null, "because": [names of the facts it rests on], "sure": true or false, '
          '"why": "one short sentence", "look_into": [names of people, things or places worth looking into]}\n'
          "NAME is one name copied exactly from People, Things or Places.")


def _known_name(said: Any, k: Dict[str, Any]) -> str:
    """大模型写的名字 → 他知道的那个；带称呼的（"Doctor Lorn"）也认。对不上是 ""。"""
    s = str(said or "").strip().lower()
    names = {n.lower(): n for n in (*k["places"], *k["things"], *k["people"])}
    if s in names:
        return names[s]
    hit = [n for n in k["people"] if n.lower() in s.split()]
    return hit[0] if len(hit) == 1 else ""


def _names_it(answer: str, because: List[str], facts: List[Dict[str, Any]]) -> bool:
    """凭的这几件事里，有没有真提到这个答案的。"""
    return any(answer.lower() in str(f.get("text") or "").lower() for f in facts if f["name"] in because)


def clean(raw: Any, k: Dict[str, Any], facts: List[Dict[str, Any]], spent: List[str]) -> Tuple[Optional[Conclusion], str]:
    """大模型的回答 → (结论, "")；不行的 → (None, 为什么)。说"还不知道"也是一个结果（answer 是 ""）。"""
    if not isinstance(raw, dict):
        return None, "not JSON"
    look = [n for n in (_known_name(x, k) for x in raw.get("look_into") or [] if isinstance(x, str)) if n]
    out: Conclusion = {"answer": "", "because": [], "sure": False, "why": str(raw.get("why") or "").strip()[:200], "look_into": look[:5]}
    if not raw.get("answer"):
        return out, ""
    answer = _known_name(raw["answer"], k)
    if not answer:
        return None, f"{raw['answer']} is not a known name"
    if answer in spent:
        return None, f"{answer} was acted on already and did not hold up, and nothing new is known since"
    have = {f["name"].lower(): f["name"] for f in facts}
    because = [have[str(x).strip().lower()] for x in raw.get("because") or [] if str(x).strip().lower() in have]
    if not because:
        return None, "because must name facts from the list"
    # 只凭一件事不算有把握
    return {**out, "answer": answer, "because": because, "sure": raw.get("sure") is True and len(set(because)) > 1}, ""


def think(world: Any, who: str) -> Optional[Conclusion]:
    """想一次；想不出能用的是 None。不改世界。"""
    import ambition
    from knowledge import facts_of
    from llm_router import invoke_primary
    from rule_extensions import _parse_json

    q, topic = question(world, who)
    k, facts, c = ambition.known(world, who), facts_of(world, who, limit=MAX_FACTS), load(world, who)
    spent, final, wrong = _spent(c, len(facts)), not _open_ends(world, who, topic), ""
    for last in (False, True):
        try:
            data = _parse_json(str(invoke_primary(
                _prompt(who, q, k, facts, c, spent, final, wrong), system="You reason for a character, strictly from what they know. JSON only.",
                max_tokens=1200, timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30"))) or ""))
        except Exception as e:  # noqa: BLE001
            logger.debug("inquiry: %s", e)
            return None
        got, wrong = clean(data, k, facts, spent)
        if got is not None and got["answer"] and not _names_it(got["answer"], got["because"], facts):
            got["sure"] = False  # 也可能是排除出来的：再问一次还这么说就收下，但不算有把握
            wrong = f"none of the facts you gave says anything about {got['answer']}"
            if not last:
                continue
        if got is not None and (got["answer"] or not final):
            got["sure"] = got["sure"] and c.get("answer") == got["answer"]  # 头一回想到的先存疑，再查查看
            return {**got, "facts": len(facts), "final": final}
        wrong = wrong or "an answer is needed now"
    return None


def adopt(world: Any, who: str, got: Optional[Conclusion], *, now: float) -> str:
    """记下来，返回要记进日志的一句（没想出来是 ""）。"""
    old = load(world, who)
    if not got:
        _save(world, who, {**old, "asked": now, "missed": True})
        return ""
    _save(world, who, {**got, "asked": now, "tried": old.get("tried") or {}})
    if not got["answer"]:
        return "Can't tell yet" + (f": wants to look into {', '.join(got['look_into'])}" if got["look_into"] else "")
    return f"{'Concluded' if got['sure'] or got['final'] else 'Suspects'}: {got['answer']} (because of {', '.join(got['because'])})"


def acted(world: Any, who: str, action: str, args: List[str], ok: bool, message: str) -> None:
    """做了一件「拿答案去做」的事：疑问还在，就是没成；没做成的记下卡在哪。"""
    param = _settling().get(action)
    if not param or not question(world, who)[0]:
        return
    from content import get_content

    names = [str(p.get("name")) for p in get_content().actions[action].get("params") or []]
    if param not in names or names.index(param) >= len(args):
        return
    c = load(world, who)
    if ok:
        c.setdefault("tried", {})[args[names.index(param)]] = _facts(world, who)
    c["snag"] = str(message or "")[:300]
    _save(world, who, c)


def lines(world: Any, who: str) -> List[str]:
    """给他自己的提示词：疑问和眼下的结论。"""
    q, _ = question(world, who)
    if not q:
        return []
    c = load(world, who)
    out = [f"What you are trying to work out: {q}"]
    spent = _spent(c, _facts(world, who))
    if c.get("answer") and c["answer"] not in spent:
        out.append(f"What you have concluded{'' if c.get('sure') or c.get('final') else ' so far (not sure)'}: {c['answer']}. {c.get('why') or ''}".rstrip())
    if spent:
        out.append(f"You acted on this already and it did not hold up: {', '.join(spent)}. Find something new before trying it again.")
    return out
