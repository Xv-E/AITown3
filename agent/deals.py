"""
约定（deal）：两个人谈成的一笔事，是一串条款，每条写明谁、给谁、做什么、在哪几条之后。

  条款 kind：
    pay       by 给 for 几张钞票（cash）——由代码转手，不用谁去办
    give      by 给 for 一样东西（what，count 件）——by 的待办上一条 deliver（东西怎么弄到她自己规划）
    do        by 替 for 做一件事（do / what）——by 的待办上一条 task
    lend      by 把自己的东西借给 for：交过去但还是 by 的（ENTRUSTED），for 用完还回来（自动加一条 give 回去）
    let_take  by 准 for 拿自己的某样东西（从箱子里、地上）：拿了不算偷（ENTRUSTED），不用谁去办
  now：true 的条款成交时由代码当场办掉，不进谁的待办（一手交钱一手交货）：give 从 by 手上转过去
       （item 点名哪一件；或者 ops：规则给的效果，如从柜台库存里盛一碗）；办不成整笔不成。
       全是当场办的约定成交时就了结了（买卖），不记进记忆。
  step：几条同一步可以同时办；一条要等所有更早一步的条款都办完才轮到（「先付钱再给汤」= 付钱 step 1、给汤 step 2）。
  人：通常两个人；也可以几个人一笔（parties 第一个是发起的人），每条都在其中两人之间。

  例：买一碗汤      [pay Traveller→Ren 1 (1), give Ren→Traveller bowl_of_stew (2)]
      帮我炖一锅    [give Traveller→Ren produce×2 (1), give Ren→Traveller stew_pot (2)]
      帮我读这封信  [lend Traveller→Ren letter (1), do Ren read letter (2), give Ren→Traveller letter (3，自动)]
      餐馆点菜      [give Marta→Oskar bowl_of_stew (1), pay Oskar→Marta 4 (2)]（content/diner/rules/diner.pl；
                     店主自己做、自己端）

存：一个 :Contract（kind = deal，to / from = 两个人，data = 整笔约定和每条的进度）；要人去办的条款各是一条
平常的契约（deliver / task，todos.py），带着 deal 和 term，轮到之前标着 waiting（不进候选、清单上写在等什么）。
办成 / 放下由原来那套判（todos.review / settle），settle 里报到这里（on_settled）：
  - 办成：这一条记 done，接着该付的钱付掉、该轮到的条款解开 waiting；全办完这笔就 done；
  - 放下 / 没办成（东西的不是她亲手交到的也算）：整笔作废——付给她的钱退回去、交给她的东西还回去（她手上还有的话），
    别人那边还没办的条款撤掉（cancelled，不算谁违约），借出 / 准拿的不再作数。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

KIND = "deal"
KINDS = ("pay", "give", "do", "lend", "let_take")
ENTRUSTED = "ENTRUSTED"  # (:Item)-[:ENTRUSTED {deal}]->(:Person)：主人借给 / 准他拿，拿着不算偷、交过去也还是主人的
MAX_TERMS = 8


# ---------- 条款 ----------

def term(kind: str, by: str, for_whom: str, *, what: str = "", count: int = 1, cash: int = 0,
         do: Optional[Dict[str, str]] = None, step: int = 1) -> Dict[str, Any]:
    t: Dict[str, Any] = {"kind": kind, "by": by, "for": for_whom, "step": max(1, int(step or 1))}
    if kind == "pay":
        t["cash"] = max(0, int(cash or 0))
    elif kind == "do":
        t["do"] = dict(do or {})
    else:
        t["what"] = str(what or "")
        t["count"] = max(1, int(count or 1))
    return t


def circular(terms: List[Dict[str, Any]]) -> str:
    """一样东西在约定里转了一圈回到自己手上（Ren 给 Pia、Pia 又给 Ren）：返回转圈的那个人，没有返回 ""。
    比如厨师给自己的店点一碗——做菜的是他、端回来的也给他，这笔约定什么也没办成。"""
    for what in {str(t.get("what") or "") for t in terms if t.get("kind") == "give"}:
        nxt: Dict[str, List[str]] = {}
        for t in terms:
            if t.get("kind") == "give" and str(t.get("what") or "") == what:
                nxt.setdefault(str(t.get("by")), []).append(str(t.get("for")))
        for start in nxt:
            seen, todo = set(), list(nxt[start])
            while todo:
                p = todo.pop()
                if p == start:
                    return start
                if p not in seen:
                    seen.add(p)
                    todo += nxt.get(p, [])
    return ""


def normalize(terms: List[Dict[str, Any]], parties: Sequence[str]) -> List[Dict[str, Any]]:
    """认得的条款留下（约定里两个不同的人之间、有内容的），按 step 排好、编号；借出的补一条还回去。"""
    who = set(parties)
    out: List[Dict[str, Any]] = []
    for t in terms or []:
        if not isinstance(t, dict) or t.get("kind") not in KINDS:
            continue
        by, to = str(t.get("by") or ""), str(t.get("for") or "")
        if by == to or by not in who or to not in who:
            continue
        if t["kind"] == "pay" and int(t.get("cash") or 0) <= 0:
            continue
        if t["kind"] == "do" and not (t.get("do") or {}).get("do"):
            continue
        if t["kind"] in ("give", "lend", "let_take") and not str(t.get("what") or "").strip():
            continue
        out.append(dict(t))
    out.sort(key=lambda t: int(t.get("step") or 1))
    for t in [t for t in out if t["kind"] == "lend"]:
        users = [x for x in out if x["by"] == t["for"] and x is not t]
        last = max([int(x.get("step") or 1) for x in users] + [int(t.get("step") or 1)])
        back = term("give", t["for"], t["by"], what=t["what"], count=t.get("count", 1), step=last + 1)
        back["returns"] = True
        out.append(back)
    out = out[:MAX_TERMS]
    for n, t in enumerate(out):
        t["n"] = n
        t.setdefault("state", "open")
    return out


def describe(t: Dict[str, Any]) -> str:
    """一条条款的大白话（英文，进提示词和客户端灰字）。"""
    by, to = t["by"], t["for"]
    k = t["kind"]
    if k == "pay":
        return f"{by} pays {to} {t['cash']} cash"
    if k == "do":
        d = t.get("do") or {}
        said = t.get("said") or f"{d.get('do')} {d.get('what') or ''}".strip()
        return f"{by} will {said} for {to}"
    thing = str(t.get("what") or "").replace("_", " ")
    many = f"{t.get('count')} " if int(t.get("count") or 1) > 1 else ""
    if k == "give":
        return f"{by} {'gives back' if t.get('returns') else 'gives'} {to} {many}{thing}"
    if k == "lend":
        return f"{by} lends {to} {many}{thing}"
    return f"{by} lets {to} take {many}{thing}"


def summary(deal: Dict[str, Any]) -> str:
    """整笔：一步一步（同一步用 and，先后用 then），办完的带 (done)。"""
    steps: Dict[int, List[str]] = {}
    for t in deal.get("terms") or []:
        mark = " (done)" if t.get("state") == "done" else ""
        steps.setdefault(int(t.get("step") or 1), []).append(describe(t) + mark)
    return " → ".join(" and ".join(v) for _, v in sorted(steps.items()))


def _ready(deal: Dict[str, Any], t: Dict[str, Any]) -> bool:
    """更早一步的条款都办完了吗（轮到这一条了吗）。"""
    s = int(t.get("step") or 1)
    return all(x.get("state") == "done" for x in deal["terms"] if int(x.get("step") or 1) < s)


def waiting_text(deal: Dict[str, Any], t: Dict[str, Any]) -> str:
    s = int(t.get("step") or 1)
    first = [describe(x) for x in deal["terms"] if int(x.get("step") or 1) < s and x.get("state") != "done"]
    return "first " + "; ".join(first) if first else ""


# ---------- 存取 ----------

def _id(deal: Dict[str, Any]) -> str:
    return f"deal|{'|'.join(deal['parties'])}|{float(deal.get('since') or 0):g}"


def save(world: Any, deal: Dict[str, Any]) -> None:
    """存成一个契约节点：from = 发起的人，to = 第二个人（几个人一笔时是另一头的主事人，如店主）。"""
    deal.setdefault("id", _id(deal))
    a, b = deal["parties"][:2]
    world.run_query(
        "MERGE (c:Contract {id: $id}) SET c.name = $id, c.from = $frm, c.to = $to, c.kind = $kind, c.key = $key, "
        "c.status = $status, c.since = $since, c.item = '', c.data = $data",
        id=deal["id"], frm=a, to=b, kind=KIND, key=deal["id"], status=deal.get("status") or "open",
        since=float(deal.get("since") or 0), data=json.dumps(deal, ensure_ascii=False),
    )


def load(world: Any, deal_id: str) -> Optional[Dict[str, Any]]:
    rows = world.run_query("MATCH (c:Contract {id: $id}) RETURN c.data AS d LIMIT 1", id=deal_id) or []
    try:
        d = json.loads(rows[0]["d"]) if rows else None
    except (TypeError, ValueError, KeyError):
        return None
    return d if isinstance(d, dict) else None


# ---------- 谈成：记下来，能先办的先办 ----------

def make(world: Any, parties: Sequence[str], terms: List[Dict[str, Any]], *, now: float, location: str = "",
         memory: Any = None, done: Optional[Dict[int, str]] = None,
         type_: str = "") -> Tuple[Optional[Dict[str, Any]], str]:
    """记一笔约定。返回 (约定, 给人看的一句)；记不成返回 (None, 原因)。
    done：这句话里已经办了的条款（条款序号 → 递过去的东西），比如回话时已经把汤递过去了。
    第一步就要付的钱当场付；付不起这笔不成。对不上世界的条款（没有这种东西、这个动作）不记，
    整笔一条都没剩下（或者只剩付钱）就不成。type_：哪种合约（contract_types.py：order / buy / request……）。"""
    terms = normalize(terms, parties)
    if not terms:
        return None, "nothing agreed"
    loop = circular(terms)
    if loop:
        return None, f"It would come straight back to {loop}: that deal goes round in a circle"
    deal: Dict[str, Any] = {"type": KIND, "parties": list(parties), "terms": terms, "since": float(now),
                            "at": location, "status": "open"}
    if type_:
        deal["contract"] = type_
    deal["id"] = _id(deal)
    import money

    # 付不起：不成（第一步就要付的这时就得付得起；后面的到时候付，付多少算多少）
    for t in terms:
        if t["kind"] == "pay" and int(t.get("step") or 1) == terms[0]["step"]:
            if money.have(world, t["by"]) < int(t["cash"]):
                return None, f"{t['by']} can't pay the {t['cash']} cash"
    for n, item in (done or {}).items():
        if 0 <= n < len(terms):
            terms[n].update(state="done", given=item)
    # 要人去办的条款：记成她待办上的一条（对不上世界的拿掉）
    kept = []
    for t in terms:
        if t["kind"] in ("give", "do", "lend") and t.get("state") != "done" and not t.get("now"):
            if not _add_todo(world, deal, t, now=now):
                continue
        kept.append(t)
    if not any(t["kind"] != "pay" for t in kept):
        _undo_todos(world, deal, kept)
        return None, "nothing to be done"
    deal["terms"] = kept
    for n, t in enumerate(kept):
        t["n"] = n
    _entrust(world, deal)
    save(world, deal)
    notes = _advance(world, deal)
    failed = next((t for t in deal["terms"] if t.get("state") == "failed"), None)
    if failed is not None:
        _break(world, deal, failed["by"], "failed", why=failed.get("why") or "")
        return None, failed.get("why") or f"{failed['by']} couldn't hand it over"
    save(world, deal)
    text = "Deal: " + summary(deal)
    on_the_spot = all(t.get("now") or t["kind"] == "pay" for t in deal["terms"])
    if memory is not None and not on_the_spot:
        for me in parties:
            others = [p for p in parties if p != me]
            try:
                memory.add(me, f"I made a deal with {' and '.join(others)}" + (f" at {location}" if location else "")
                           + ": " + summary(deal) + ".", type="promise", location=location, actor=others[0])
            except Exception:  # noqa: BLE001
                pass
    return deal, "; ".join([text] + notes)


def _add_todo(world: Any, deal: Dict[str, Any], t: Dict[str, Any], *, now: float) -> bool:
    import todos

    tag = {"deal": deal["id"], "term": t["n"]}
    why = f"our deal: {summary(deal)}"[:200]
    if t["kind"] == "do":
        d = t.get("do") or {}
        try:
            goal, said = todos.task_goal(world, t["by"], d.get("do", ""), d.get("what", ""))
        except Exception as e:  # noqa: BLE001
            logger.debug("deal do %r failed: %s", d, e)
            return False
        if goal is None:
            logger.info("deal do %r ignored: %s", d, said)
            return False
        t["said"] = said
        todo = todos.add_task(world, t["by"], t["for"], goal, now=now, text_=said, why=why, source="deal", extra=tag)
    else:
        todo = todos.add(world, t["by"], t["for"], t["what"], now=now, why=why, source="deal", extra=tag)
    if not todo:
        return False
    t["todo"] = todos.key(todo)
    return True


def _undo_todos(world: Any, deal: Dict[str, Any], terms: List[Dict[str, Any]]) -> None:
    import todos

    for t in terms:
        if t.get("todo"):
            todos.close(world, t["by"], t["todo"], status="cancelled")


# ---------- 往前走：付该付的、解开该轮到的 ----------

def _advance(world: Any, deal: Dict[str, Any]) -> List[str]:
    """轮到的付钱条款付掉（付多少记多少）、准拿的记 done，轮到的待办解开 waiting / 没轮到的标上；全办完了结。"""
    import money
    import todos

    notes: List[str] = []
    moved = True
    while moved:
        moved = False
        for t in deal["terms"]:
            if t.get("state") != "open" or not _ready(deal, t):
                continue
            if t["kind"] == "pay":
                paid = money.pay(world, t["by"], t["for"], int(t["cash"]))
                t.update(state="done", paid=paid)
                short = f" of the {t['cash']} agreed" if paid < int(t["cash"]) else ""
                notes.append(f"{t['by']} paid {t['for']} {paid} cash{short}")
                moved = True
            elif t["kind"] == "let_take":
                t["state"] = "done"
                moved = True
            elif t.get("now"):
                why = _hand_over(world, deal, t)
                if why:
                    t.update(state="failed", why=why)
                    return notes
                t["state"] = "done"
                notes.append(describe(t))
                moved = True
    for t in deal["terms"]:
        if t.get("todo") and t.get("state") == "open":
            want = "" if _ready(deal, t) else waiting_text(deal, t)
            if (t.get("waiting") or "") != want:
                todos.set_waiting(world, t["by"], t["todo"], want)
                t["waiting"] = want
    if all(t.get("state") == "done" for t in deal["terms"]):
        deal["status"] = "done"
        _release(world, deal)
    return notes


def _hand_over(world: Any, deal: Dict[str, Any], t: Dict[str, Any]) -> str:
    """当场办一条（now）：规则给了 ops 就执行它们，否则把东西从 by 手上转到 for 手上。办不成返回原因。"""
    if t.get("ops"):
        from graph_ops import apply_all

        try:
            apply_all(world, [dict(o) for o in t["ops"] if isinstance(o, dict)], {"by": t["by"], "for": t["for"]})
        except Exception as e:  # noqa: BLE001
            return str(e) or f"{t['by']} couldn't hand it over"
        return ""
    if t["kind"] == "do":
        return f"{t['by']} can't do that on the spot"
    item = str(t.get("item") or "")
    if item:
        rows = world.run_query(
            "MATCH (a:Person {name: $a})-[r:HAS_ITEM]->(i:Item {name: $i}) MATCH (b:Person {name: $b}) "
            "DELETE r MERGE (b)-[:HAS_ITEM]->(i) RETURN i.name AS n", a=t["by"], b=t["for"], i=item) or []
        return "" if rows else f"{t['by']} doesn't have {item}"
    import stacks
    from todos import _kind

    kind = _kind(world, t["what"]) or t["what"]
    n = int(t.get("count") or 1)
    got = stacks.move_units(world, t["by"], t["for"], kind, n)
    return "" if got >= n else f"{t['by']} doesn't have {str(t['what']).replace('_', ' ')}"


def on_settled(world: Any, who: str, todo: Dict[str, Any], outcome: str) -> List[str]:
    """待办上属于某笔约定的一条了结了（todos.settle 报来）。返回要记进日志的话。"""
    deal_id = todo.get("deal")
    if not deal_id:
        return []
    deal = load(world, str(deal_id))
    if not deal or deal.get("status") != "open":
        return []
    n = int(todo.get("term") if todo.get("term") is not None else -1)
    if not 0 <= n < len(deal["terms"]):
        return []
    t = deal["terms"][n]
    delivered = outcome == "kept" and (t["kind"] == "do" or todo.get("given"))
    if delivered:
        t.update(state="done", given=todo.get("given") or "")
        notes = _advance(world, deal)
        save(world, deal)
        return notes
    # 东西到了对方手上却不是她交的（对方自己弄到了）：这笔不用再办，谁也没违约
    why = ("the deal is no longer needed" if outcome == "kept"
           else f"{who} didn't keep their part")
    return _break(world, deal, who, outcome, settled=n, why=why)


def _break(world: Any, deal: Dict[str, Any], breaker: str, outcome: str, *, settled: int = -1,
           why: str = "") -> List[str]:
    """作废：给了 breaker 的钱、东西退回去；还没办的撤掉（报来的那一条由调用方拿掉）；借出 / 准拿的不再作数。"""
    import money
    import stacks
    import todos

    notes = [f"The deal is off ({why or breaker + ' did not keep their part'})"]
    for t in deal["terms"]:
        if t.get("state") != "done" or t.get("for") != breaker:
            continue
        if t["kind"] == "pay" and int(t.get("paid") or 0) > 0:
            back = money.pay(world, breaker, t["by"], int(t["paid"]))
            notes.append(f"{breaker} gave {t['by']} back {back} cash")
        elif t["kind"] in ("give", "lend") and not t.get("returns"):
            try:
                from todos import _kind

                kind = _kind(world, t["what"]) or t["what"]
                back = stacks.move_units(world, breaker, t["by"], kind, int(t.get("count") or 1))
            except Exception as e:  # noqa: BLE001
                logger.debug("deal return failed: %s", e)
                back = 0
            if back:
                notes.append(f"{breaker} gave {t['by']} back the {str(t['what']).replace('_', ' ')}")
    for t in deal["terms"]:
        if t.get("state") == "open":
            t["state"] = "cancelled"
            if t.get("todo") and t.get("n") != settled:
                todos.close(world, t["by"], t["todo"], status="cancelled")
    deal.update(status="broken", broken_by=breaker, outcome=outcome)
    _release(world, deal)
    save(world, deal)
    return notes


# ---------- 借出 / 准拿：图里一条 ENTRUSTED（规则读它：拿着不算偷，交过去也还是主人的） ----------

def _entrust(world: Any, deal: Dict[str, Any]) -> None:
    for t in deal["terms"]:
        if t["kind"] not in ("lend", "let_take"):
            continue
        items = _owned(world, t["by"], t["what"], int(t.get("count") or 1))
        t["items"] = items
        if items:
            world.run_query(
                f"MATCH (i:Item) WHERE i.name IN $items MATCH (p:Person {{name: $to}}) "
                f"MERGE (i)-[r:{ENTRUSTED}]->(p) SET r.deal = $deal",
                items=items, to=t["for"], deal=deal["id"],
            )


def _release(world: Any, deal: Dict[str, Any]) -> None:
    world.run_query(f"MATCH (:Item)-[r:{ENTRUSTED} {{deal: $deal}}]->(:Person) DELETE r", deal=deal["id"])


def _owned(world: Any, owner: str, what: str, count: int) -> List[str]:
    """owner 自己的、叫 what 的那几样（按名字或种类；手上的、放着的都算）。"""
    from job_board import IS_KIND
    from todos import _kind

    kind = _kind(world, what) or str(what).strip().lower()
    rows = world.run_query(
        f"MATCH (:Person {{name: $o}})-[:OWNS]->(i:Item) WHERE toLower(i.name) = $w OR ({IS_KIND}) "
        "RETURN i.name AS n ORDER BY i.name LIMIT $c",
        o=owner, w=str(what).strip().lower(), k=kind, c=max(1, count),
    ) or []
    return [str(r["n"]) for r in rows]
