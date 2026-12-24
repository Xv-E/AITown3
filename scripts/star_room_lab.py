"""大型解谜的实验室：世界 worlds/lab_star_room.json。Nora 要去地图另一头的 StarRoom，中间隔着锁着的门；
怎么打开（钥匙、绞盘、重物、光……）写在信、告示、账本里，或者有人知道。看她怎么一步步想办法过去。

只用单独的库 aitownlab（没有就建），每次清空重来；不碰游戏用的默认库。不用大模型，除非加 --llm。

用法:
  python scripts/star_room_lab.py                   不用大模型：读信、碰锁、找线索、想办法打开，直到走进 StarRoom（几分钟）
  python scripts/star_room_lab.py --from terrace    从某一关开始（前面的门都开了，她站在这扇门前），只看这一关：
                                                    gate library terrace observatory star tunnel
  python scripts/star_room_lab.py --hours 48        最多跑多少个游戏小时
  python scripts/star_room_lab.py --llm             全由大模型自己决定（花你配置的大模型的钱）
  python scripts/star_room_lab.py --build           只建世界（scripts/play.ps1 -StarRoomLab 用）
"""

from __future__ import annotations

import argparse
import logging
import sys
import time

import goal_lab  # noqa: E402  （先把库换成 aitownlab，再让别的模块连 Neo4j）

goal_lab.WORLD, goal_lab.WHO = "lab_star_room", "Nora"
GOAL = {"goal": "Go to location", "target_entity": "StarRoom", "source": "llm",
        "reason": "Aunt Vera left something for me in the StarRoom"}


# 每一关：(门, 她站在哪, 前面已经开了的门)
MAIN = ["EstateGate", "LibraryDoor", "TerraceDoor", "ObservatoryDoor", "StarDoor"]
STAGES = {
    "gate": ("EstateGate", "GateRoad", []),
    "library": ("LibraryDoor", "Courtyard", MAIN[:1]),
    "terrace": ("TerraceDoor", "Study", MAIN[:2]),
    "observatory": ("ObservatoryDoor", "HillPath", MAIN[:3]),
    "star": ("StarDoor", "Dome", MAIN[:4]),
    "tunnel": ("TunnelGrate", "Cave", []),
}
BASICS = ["Quay", "Market", "Lane", "Crossroads", "Bridge", "GateRoad"]
PASSED = {"EstateGate": ["Courtyard"], "LibraryDoor": ["Library", "Study"], "TerraceDoor": ["Terrace", "HillPath"],
          "ObservatoryDoor": ["ObservatoryHall", "Dome"]}


def skip_to(lab: goal_lab.Lab, stage: str) -> str:
    """直接摆到某一关：前面的门开着，走过的地方她都看过，信也读过了。返回这一关的门。"""
    import knowledge
    import spatial
    from graph_ops import learn_from

    w, me = lab.world, goal_lab.WHO
    door, at, opened = STAGES[stage]
    w.run_query("MATCH (d:Item) WHERE d.name IN $n SET d.locked = false", n=opened)
    spatial.sync_adjacency(w)
    learn_from(w, me, "LastLetter")
    route = BASICS + [p for d in opened for p in PASSED[d]]
    for place in dict.fromkeys(route + [at]):
        knowledge.observe(w, me, place, places=True)
    w.run_query("MATCH (p:Person {name: $me})-[r:LOCATED_AT]->() MATCH (l:Location {name: $l}) DELETE r "
                "CREATE (p)-[:LOCATED_AT]->(l) REMOVE p.x, p.y", me=me, l=at)
    spatial.place_people(w)
    return door


def journey(lab: goal_lab.Lab, hours: float, stage: str = "") -> bool:
    import intents

    door = skip_to(lab, stage) if stage else ""

    lab.key = intents.ensure(lab.world, goal_lab.WHO, GOAL, now=lab.loop.sim_time)
    lab.say("Nora wants to get to the StarRoom")
    shut = _locked(lab)

    def there() -> bool:
        nonlocal shut
        now = _locked(lab)
        for d in sorted(shut - now):
            lab.say(f"{d} is open ({len(now)} still locked)")
        shut = now
        return door not in shut if door else lab.at() == "StarRoom"

    return lab.run(hours, there)


def _locked(lab: goal_lab.Lab) -> set:
    return {r["d"] for r in lab.world.run_query(
        "MATCH (d:Item {item_kind: 'door'}) WHERE d.locked RETURN d.name AS d")}


def main() -> int:
    logging.disable(logging.WARNING)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--llm", action="store_true", help="LLM decisions")
    ap.add_argument("--hours", type=float, default=96.0, help="game hours at most")
    ap.add_argument("--from", dest="stage", choices=list(STAGES), default="", help="play only this door")
    ap.add_argument("--build", action="store_true", help="only build the world in the lab database")
    args = ap.parse_args()
    world = goal_lab._world()  # noqa: SLF001
    if args.build:
        goal_lab._build(world)  # noqa: SLF001
        # 哪个模板世界：服务器靠它找这个世界的译名（和 commission_lab 一样）
        world.run_query("MATCH (m {name: 'WorldMeta'}) SET m.world_id = $w", w=goal_lab.WORLD)
        print(f"{goal_lab.WORLD} is ready in database {goal_lab.LAB_DB}")
        return 0
    start = time.time()
    lab = goal_lab.Lab(world, llm=args.llm)
    ok = journey(lab, args.hours, args.stage)
    print(f"\n{'OK  ' if ok else 'FAIL'} Nora is at {lab.at()}; still locked: {', '.join(sorted(_locked(lab))) or 'nothing'}"
          f" ({time.time() - start:.0f} s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
