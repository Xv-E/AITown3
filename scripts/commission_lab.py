"""委托的实验室：世界 worlds/lab_commissions.json。玩家点人 → Commissions 能做的每一种都走一遍，
再看对话里能不能触发。走的是和客户端同一条路（agent/commissions.py、dialogue_service）。

只用单独的库 aitownlab（没有就建），每个场景清空重来；不碰游戏用的默认库。只有 talk 用大模型。

用法:
  python scripts/commission_lab.py              全部固定场景（不用大模型）
  python scripts/commission_lab.py buy          买玛拉手上的鱼
  python scripts/commission_lab.py stall        买贝娅摊子上的面包
  python scripts/commission_lab.py sell         把木板卖给玛拉
  python scripts/commission_lab.py request      接下汤姆的委托、去捡木柴、交货、拿钱
  python scripts/commission_lab.py giveup       接了又不干了：放回委托板
  python scripts/commission_lab.py favor        艾瑞丝在对话里求草药（回话是写好的）、交货
  python scripts/commission_lab.py talk         真的用大模型聊：问艾瑞丝、问汤姆、跟玛拉买鱼，看触发了什么
  python scripts/commission_lab.py talk --who Iris --say "你怎么了？需要帮忙吗？"
  python scripts/commission_lab.py --build      只建世界（scripts/play.ps1 -CommissionLab 用）
"""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Any, Dict, List, Tuple

import goal_lab  # noqa: E402  （先把库换成 aitownlab，再让别的模块连 Neo4j）
import npc_lab  # noqa: E402

WORLD, ME = "lab_commissions", "Keeper"
Checks = List[Tuple[str, bool]]


class Lab:
    def __init__(self, world: Any):
        build(world)
        self.world = world

    def show(self, npc: str) -> List[Dict[str, Any]]:
        import commissions

        got = commissions.view(self.world, ME, npc)
        print(f"  [{npc}]  you {got['my_coins']} cash, {npc} {got['npc_coins']} cash")
        for o in got["offers"] or [{"line": "(nothing)"}]:
            print(f"    - {o['line']}")
            for d in o.get("details") or []:
                print(f"        {d['label']}: {d['text']}")
        for q in got["underway"]:
            print(f"    ~ {q['title']}")
        return got["offers"]

    def pick(self, npc: str, act: str) -> bool:
        """在他的委托里点一条（按 act 找）。"""
        import commissions
        from combat import now

        row = next((o for o in commissions.rows(self.show(npc)) if o["act"] == act), None)
        if row is None:
            print(f"    !! nothing to {act}")
            return False
        print(f"  > {row['line']}")
        got = commissions.act(self.world, ME, npc, row["id"], now=now(self.world), after=self.after)
        print(f"    {got['message']}")
        return bool(got["success"])

    def after(self, action: str, params: Dict[str, str]) -> str:
        from relations import consequences

        return "; ".join(consequences(self.world, ME, action, params).get("notes") or [])

    def fetch(self, item: str) -> None:
        """去小树林捡一样回来。"""
        from registry import get_registry

        for name, rest in (("move", ("Square", "Grove")), ("pick_up", (item, "Grove")),
                         ("move", ("Grove", "Square"))):
            args = dict(zip([p.name for p in get_registry().get(name).parameters], (ME, *rest)))
            ok, why = get_registry().execute(self.world, name, **args)
            if not ok:
                raise SystemExit(f"{name}: {why}")
        print(f"  (you fetch {item} from the Grove)")

    def cash(self, who: str) -> int:
        import money

        return money.have(self.world, who)

    def holds(self, who: str, kind: str) -> int:
        import stacks

        return stacks.held_any(self.world, who, kind)

    def quests(self) -> List[str]:
        import quests

        return [q["title"] for q in quests.for_player(self.world, ME) if q["status"] == "open"]


def build(world: Any) -> None:
    from director import build_from_blueprint

    build_from_blueprint(world, npc_lab.load_blueprint(WORLD, None), clear=True)
    # 哪个模板世界：服务器靠它找这个世界的译名（和 web/server.py 载入世界时记的一样）
    world.run_query("MATCH (m {name: 'WorldMeta'}) SET m.world_id = $w", w=WORLD)


# ---------- 场景：返回 [(该发生的事, 发生了没有)] ----------

def buy(lab: Lab) -> Checks:
    before = lab.cash(ME), lab.cash("Mara")
    ok = lab.pick("Mara", "buy")
    paid = before[0] - lab.cash(ME)
    return [("bought", ok), ("you hold a fish", lab.holds(ME, "fish") == 1),
            ("Mara got what you paid", paid > 0 and lab.cash("Mara") - before[1] == paid)]


def stall(lab: Lab) -> Checks:
    ok = lab.pick("Bea", "buy")
    return [("bought", ok), ("you hold a loaf", lab.holds(ME, "bread") == 1), ("Bea got the money", lab.cash("Bea") > 10)]


def sell(lab: Lab) -> Checks:
    ok = lab.pick("Mara", "sell")
    return [("sold", ok), ("the plank is gone", lab.holds(ME, "plank") == 0), ("you were paid", lab.cash(ME) > 30)]


def request(lab: Lab) -> Checks:
    ok = lab.pick("Tom", "accept")
    listed = any("wood" in q for q in lab.quests())
    lab.fetch("Wood1")
    done = lab.pick("Tom", "deliver")
    return [("taken on", ok), ("it is in Quests", listed), ("handed over", done),
            ("Tom has the wood", lab.holds("Tom", "wood") == 1), ("you got the 9 cash", lab.cash(ME) == 39),
            ("it is off the list", not lab.quests())]


def giveup(lab: Lab) -> Checks:
    lab.pick("Tom", "accept")
    dropped = lab.pick("Tom", "drop")
    again = lab.pick("Tom", "accept")
    return [("given up", dropped), ("it can be taken again", again)]


def favor(lab: Lab) -> Checks:
    from dialogue_service import apply_talk_dialogue

    out = apply_talk_dialogue(lab.world, {
        "source": "scripted", "player_message": "What's wrong?",
        "lines": [{"speaker": ME, "text": "What's wrong?"},
                  {"speaker": "Iris", "text": "My brother has a fever. Could you bring me some herbs?"}],
        "favor": {"item": "herbs", "why": "My brother has had a fever for two days", "reward": "2 cash and my thanks"},
    }, ME, "Iris", "Square", player_message="What's wrong?")
    print(f"  chat says: {out.get('aside') or '(nothing)'}")
    listed = any("herbs" in q for q in lab.quests())
    lab.show("Iris")
    lab.fetch("Herbs1")
    done = lab.pick("Iris", "deliver")
    return [("the chat says so", "herbs" in str(out.get("aside"))), ("it is in Quests", listed), ("handed over", done),
            ("Iris has the herbs", lab.holds("Iris", "herbs") == 1), ("she paid the 2 cash", lab.cash(ME) == 32), ("it is off the list", not lab.quests())]


SCENES = {"buy": buy, "stall": stall, "sell": sell, "request": request, "giveup": giveup, "favor": favor}
TALKS = [("Iris", "你看起来很担心，怎么了？有什么我能帮忙的吗？"), ("Tom", "需要我帮你弄点什么吗？"), ("Mara", "我想买一条鱼，现在就付钱。")]


def talk(lab: Lab, who: str, say: str) -> bool:
    """真的聊一句，打印她的回话和触发了什么。返回触发了没有。"""
    from dialogue_service import handle_talk_dialogue

    print(f"\n  you → {who}: {say}")
    out = handle_talk_dialogue(lab.world, ME, who, "Square", player_message=say)
    for ln in out.get("lines") or []:
        if ln.get("speaker") == who:
            print(f"  {who}: {ln.get('text')}")
    if out.get("source") != "llm":
        print(f"  !! no LLM reply: {out.get('error') or out.get('source')}")
    print(f"  chat says: {out.get('aside') or '(nothing)'}")
    lab.show(who)
    print(f"  Quests: {lab.quests() or '(none)'}")
    return bool(out.get("quests_created") or out.get("deals") or "Commission:" in str(out.get("aside")))


def main() -> int:
    logging.disable(logging.WARNING)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scene", nargs="?", choices=[*SCENES, "talk", "all"], default="all")
    ap.add_argument("--who", default="Iris", help="scene 'talk' with --say: who you talk to")
    ap.add_argument("--say", help="scene 'talk': what you say (your configured LLM answers)")
    ap.add_argument("--build", action="store_true", help="only build the world in the lab database")
    args = ap.parse_args()
    world = goal_lab._world()  # noqa: SLF001  只连 aitownlab
    if args.build:
        build(world)
        print(f"{WORLD} is ready in database {goal_lab.LAB_DB}")
        return 0
    results: List[Tuple[str, str, bool]] = []
    if args.scene == "talk":
        lab = Lab(world)
        for who, say in [(args.who, args.say)] if args.say else TALKS:
            results.append(("talk", f"{who} gave you a commission or a deal", talk(lab, who, say)))
    else:
        for name in SCENES if args.scene == "all" else [args.scene]:
            print(f"\n===== {name} =====")
            results += [(name, what, ok) for what, ok in SCENES[name](Lab(world))]
    print("\n===== result =====")
    for name, what, ok in results:
        print(f"  {'OK  ' if ok else 'FAIL'} {name}: {what}")
    return 0 if all(ok for *_, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
