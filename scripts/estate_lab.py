"""黑荆庄园的实验室：世界 worlds/estate.json。你是主人，对侍从 Mia（大模型）下一道命令，看她怎么答、是不是真去办。

只用单独的库 aitownlab（没有就建），每次清空重来；不碰游戏用的默认库。

用法:
  python scripts/estate_lab.py "去给我摘朵玫瑰，快点！"     下一道命令，跑到她办完（花你配置的大模型的钱）
  python scripts/estate_lab.py --hours 6 --voice "跟我来"   规则走步、大模型说话（游戏里的 Ctrl+P）
  python scripts/estate_lab.py --now "跪下！"               当场就能做完的命令
  python scripts/estate_lab.py --build                       只建世界（scripts/play.ps1 -Estate 用）
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time

import goal_lab  # noqa: E402  （先把库换成 aitownlab，再让别的模块连 Neo4j）

goal_lab.WORLD, goal_lab.WHO = "estate", "Mia"
MASTER = "Master"


def orders(world) -> list:
    """她答应主人的事：[(约定的状态, 说法, 这一条的状态)]。"""
    out = []
    for r in world.run_query("MATCH (c:Contract {kind: 'deal'}) RETURN c.status AS s, c.data AS d") or []:
        for t in json.loads(r["d"] or "{}").get("terms") or []:
            if t.get("by") == goal_lab.WHO and t.get("for") == MASTER:  # 她跟别人另谈的不算
                out.append((r["s"], t.get("said") or t.get("what") or "", t.get("state")))
    return out


def main() -> int:
    logging.disable(logging.WARNING)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("order", nargs="?", default="去给我摘朵玫瑰来，没用的东西，快点！")
    ap.add_argument("--hours", type=float, default=8.0, help="game hours at most")
    ap.add_argument("--voice", action="store_true", help="rules take the steps, the LLM does the talking")
    ap.add_argument("--now", action="store_true", help="the order is something she can do on the spot (kneel)")
    ap.add_argument("--build", action="store_true", help="only build the world in the lab database")
    args = ap.parse_args()
    world = goal_lab._world()  # noqa: SLF001
    import game_lang

    game_lang.set_world(goal_lab.WORLD)
    game_lang.set_language("zh")
    goal_lab._build(world)  # noqa: SLF001
    if args.build:
        world.run_query("MATCH (m {name: 'WorldMeta'}) SET m.world_id = $w", w=goal_lab.WORLD)
        print(f"{goal_lab.WORLD} is ready in database {goal_lab.LAB_DB}")
        return 0
    from agent_profile import AgentProfile
    from dialogue_service import handle_talk_dialogue
    from game_loop import GameLoop
    from llm_router import primary_available

    if not primary_available():
        raise SystemExit("Mia needs an LLM: set one up in .env")
    loop = GameLoop(world, verbose=False, plan_workers=1)
    loop.mode = "voice" if args.voice else "llm"
    loop.add_agent(AgentProfile.from_world(world, goal_lab.WHO), force_mock=args.voice)
    lab = object.__new__(goal_lab.Lab)
    lab.world, lab.loop, lab.shown, lab.list = world, loop, None, None
    lab.state = loop.get_agent_state(goal_lab.WHO)
    start = time.time()
    out = handle_talk_dialogue(world, MASTER, goal_lab.WHO, lab.at(), player_message=args.order, loop=loop)
    for ln in out.get("lines") or []:
        print(f"{ln.get('speaker')}: {ln.get('text')}")
    done_now = [d.get("action") for d in out.get("done") or []]
    print(f"  mood={out.get('mood')}  did at once={done_now}  promised={out.get('promised')}  "
          f"will do={out.get('will_do_kept')}  no deal={out.get('no_deal')}")
    loop.heard(goal_lab.WHO, MASTER, out.get("lines") or [], str(out.get("no_deal") or ""))
    finished = lambda: bool(orders(world)) and all(s == "done" for _, _, s in orders(world))  # noqa: E731
    print(f"  will_do she wrote: {out.get('will_do')}")
    if out.get("no_deal"):  # 有一件没应下来：其余的办完了也不算办成
        lab.run(args.hours, finished)
        ok = False
    elif not orders(world):  # 没记下要办的事：只有当场就能做完的命令（跪下）才算办了，--now 说明是这种
        ok = args.now and bool(done_now)
    else:
        ok = lab.run(args.hours, finished)
    for row in orders(world):
        print("  order:", row)
    print(f"{'OK   she did it' if ok else 'FAIL not done'} ({time.time() - start:.0f} s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
