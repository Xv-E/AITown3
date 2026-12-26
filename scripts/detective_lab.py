"""山庄命案的实验室：世界 worlds/manor.json。侦探 Quill 由大模型拿主意；六个证人照日程待着，只有说话用大模型。
看她查现场、问人、打开暗道、指认凶手。

只用单独的库 aitownlab（没有就建），每次清空重来；不碰游戏用的默认库。

用法:
  python scripts/detective_lab.py              大模型侦探查案，结案就停（花你配置的大模型的钱）
  python scripts/detective_lab.py --hours 12   最多跑多少个游戏小时
  python scripts/detective_lab.py --zh         人物说中文
  python scripts/detective_lab.py --voice      每一步由规则走，结论由大模型推，台词也由它写（游戏里的 Ctrl+P）
  python scripts/detective_lab.py --solve      不用大模型：照一条能破案的路一步步走，看谜题解得开
  python scripts/detective_lab.py --build      只建世界（scripts/play.ps1 -DetectiveLab 用）
"""

from __future__ import annotations

import argparse
import logging
import sys
import time

import goal_lab  # noqa: E402  （先把库换成 aitownlab，再让别的模块连 Neo4j）

goal_lab.WORLD, goal_lab.WHO = "manor", "Quill"

LOOK, SET = "read", "interact"
# 一条破案的路：(动作, 对什么, 在哪儿)
SOLUTION = [
    (LOOK, "CaseLetter", "Courtyard"), (LOOK, "Body", "Study"), (LOOK, "BrokenBolt", "Study"),
    (LOOK, "StudyClock", "Study"), (LOOK, "FoundationStone", "Garden"), (SET, "StudyClock.set", "Study"),
    (LOOK, "DustyFootprints", "Passage"), (LOOK, "SilverCufflink", "Passage"), ("pick_up", "StrongroomKey", "Passage"),
    (SET, "PassageLever.pull", "Passage"), ("use_on", "StrongroomKey>StrongroomDoor", "Library"),
    (LOOK, "PrivateLedger", "Strongroom"), (LOOK, "DoctorsCoat", "GuestRoom"), ("accuse", "Lorn", "GuestRoom"),
]


def wait_for_talk(lab: goal_lab.Lab) -> None:
    """台词还在后台写：等它写好再走时间。脚本的时间不等人，不然说一句话游戏里就过去几个钟头。"""
    from concurrent.futures import wait

    loop = lab.loop
    wait([t["future"] for t in list(loop._talk_prefetch.values()) if t.get("future")]  # noqa: SLF001
         + [*loop._thoughts.values(), *loop._ambitions.values()], timeout=90)  # noqa: SLF001


def solved(world) -> bool:
    return bool(world.run_query("MATCH (p:Person {name: $n}) WHERE p.case_solved RETURN 1 AS x", n=goal_lab.WHO))


def notes(world, who: str = "") -> list:
    from knowledge import facts_of

    return [f"{f['name']}: {f['text']}" for f in facts_of(world, who or goal_lab.WHO)]


def goal_of(step) -> dict:
    """破案路上的一步 → 规划器的目标（走过去由规划器排）。"""
    action, what, _ = step
    if action == SET:
        item, option = what.split(".")
        return {"goal": "Interact with", "target_entity": item, "interact_action": option}
    if action == "pick_up":
        return {"goal": "Collect item", "target_entity": what}
    if action == "use_on":
        return {"goal": "Use item on", "target_entity": what.split(">")[1]}
    return {"goal": "Perform action", "target_entity": action, "args": [what]}


def solve(lab: goal_lab.Lab) -> bool:
    """照 SOLUTION 走：每一步交给规划器和游戏循环，和她自己决定去做是同一条路。"""
    from goal_feasibility import assess_goal

    for step in SOLUTION:
        lab.say(f"{step[0]} {step[1]}")
        goal = {**goal_of(step), "source": "llm", "reason": "lab"}
        res = assess_goal(lab.world, goal_lab.WHO, goal, engines=lab.loop.plan_engines)
        if not res.ok:
            print(f"FAIL can't {step}: {res.reason}")
            return False
        lab.loop._adopt_planned_goal(lab.state, res, reason="lab")  # noqa: SLF001
        plan = lab.state.current_plan
        lab.run(3, lambda p=plan: lab.state.current_plan is not p or lab.state.plan_index >= len(p))
    return solved(lab.world)


def main() -> int:
    logging.disable(logging.WARNING)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=48.0, help="game hours at most")
    ap.add_argument("--zh", action="store_true", help="people speak Chinese")
    ap.add_argument("--voice", action="store_true", help="rules take the steps, the LLM concludes and words the lines (Ctrl+P in the game)")
    ap.add_argument("--solve", action="store_true", help="walk a known solution, no LLM")
    ap.add_argument("--build", action="store_true", help="only build the world in the lab database")
    args = ap.parse_args()
    world = goal_lab._world()  # noqa: SLF001
    import game_lang

    game_lang.set_world(goal_lab.WORLD)
    if args.zh:
        game_lang.set_language("zh")
    if args.build:
        goal_lab._build(world)  # noqa: SLF001
        world.run_query("MATCH (m {name: 'WorldMeta'}) SET m.world_id = $w", w=goal_lab.WORLD)
        print(f"{goal_lab.WORLD} is ready in database {goal_lab.LAB_DB}")
        return 0
    if not args.solve:
        from llm_router import primary_available

        if not primary_available():
            raise SystemExit("The detective needs an LLM: set one up in .env (or use --solve)")
    start = time.time()
    lab = goal_lab.Lab(world, llm=not (args.solve or args.voice), voice=args.voice)
    ok = solve(lab) if args.solve else lab.run(args.hours, lambda: wait_for_talk(lab) or solved(world))
    print("\n===== case notes =====")
    for line in notes(world):
        print(f"  - {line}")
    print(f"\n{'OK   the case is closed' if ok else 'FAIL the case is still open'} ({time.time() - start:.0f} s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
