"""闲聊的快实验：只模拟晚饭，规则（agent/small_talk.py、circles.py）和图都是真的，走路、干活、规划全省掉。
几秒钟看完几十天里谁跟谁说了什么、有没有长出圈子。整局的长跑用 scripts/growth_lab.py（一天要一分多钟）。

只用单独的库（NEO4J_LAB_DATABASE，默认 aitownlab），每次清空重来。
用法: python scripts/small_talk_lab.py [--world riverbend] [--days 20] [--talks 3] [--weak 25]
"""

from __future__ import annotations

import argparse
import logging
from collections import Counter

import goal_lab  # 先设好实验库

TALK_GAP = 18.0  # 同 routine.SOCIAL_INTERRUPT_COOLDOWN


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--world", default="riverbend")
    ap.add_argument("--days", type=int, default=20)
    ap.add_argument("--talks", type=int, default=3, help="每人每天晚饭时主动找人聊几次")
    ap.add_argument("--weak", type=int, help="每 100 次几次去找不熟的人")
    ap.add_argument("--link", type=float, help="几倍才算熟（circles.LINK）")
    a = ap.parse_args()
    logging.disable(logging.WARNING)
    world = goal_lab._world()  # noqa: SLF001
    from director import build_from_blueprint, load_world

    import circles
    import small_talk
    import talk_tags

    if a.weak is not None:
        small_talk.WEAK = a.weak
    if a.link is not None:
        circles.LINK = a.link
    build_from_blueprint(world, load_world(a.world), clear=True)
    folk = [r["n"] for r in world.run_query("MATCH (p:Person) WHERE NOT coalesce(p.is_player, false) RETURN p.name AS n ORDER BY n")]
    pairs: Counter = Counter()
    for day in range(a.days):
        depth: Counter = Counter()
        for turn in range(a.talks):
            for i, me in enumerate(folk):
                now = day * 300.0 + 140.0 + turn * TALK_GAP + i
                to = small_talk.pick(world, me, [p for p in folk if p != me], now)
                if not to:
                    depth["silent"] += 1
                    continue
                tags = small_talk.exchange(world, me, to, now)
                pairs[tuple(sorted((me, to)))] += 1
                for m in tags:
                    depth["again" if m.get("again") else m["depth"]] += 1
                talk_tags.apply(world, {"tags_t": now, "tags": tags})
        got = circles.view(world, now)
        known = world.run_query("MATCH (:Person)-[k:KNOWS]->(f:Fact) WHERE f.depth IS NOT NULL "
                                "RETURN f.depth AS d, count(k) * 1.0 / count(DISTINCT f) AS n ORDER BY d")
        print(f"第 {day + 1:>2} 天  说的 {dict(sorted(depth.items(), key=str))}  一件事几人知道 "
              + " / ".join(f"{r['n']:.1f}" for r in known)
              + "  圈子 " + ("; ".join(",".join(c["members"]) + f"({len(c['ours'])})" for c in got["circles"]) or "-")
              + "  还不算 " + ("; ".join(",".join(c["members"]) + f"({len(c['ours'])})" for c in got["almost"]) or "-")
              + "  最熟 " + " ".join(f"{p['a']}-{p['b']} {p['ab']}/{p['ba']}" for p in got["pairs"][:4]))
    print(pairs.most_common())


if __name__ == "__main__":
    main()
