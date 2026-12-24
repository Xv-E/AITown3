"""全量测试，分几份同时跑（每份用自己的 Neo4j 测试库，互不清空）。用法：

    python scripts/run_tests.py            # 分 8 份
    python scripts/run_tests.py -n 1       # 一份一份来
    python scripts/run_tests.py -k deals   # 其余参数原样交给 pytest
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# 特别慢的文件大约几秒（2026-12 量的，8 份一起跑）：只用来分得均匀，没写的按 1 秒，过时了也不影响对错
SLOW: dict[str, float] = {
    "star_room": 66, "dead_ends": 44, "hierarchy": 30, "commissions": 27, "lod": 25, "coarse": 24,
    "lab_survival": 22, "main_world": 21, "known_snapshot": 19, "leads": 17, "diner_service": 13, "stealth": 11,
    "quest_listeners": 10, "open_goals_db": 9, "terrain": 9, "diner_world": 8, "deal_deps": 7, "timed_tick": 6,
    "quest": 6, "tiled_map": 5, "contract_types": 5, "pddl_compiler": 5, "deal_graph": 4,
}


def split(files: list[str], n: int) -> list[list[str]]:
    """慢的先分，每个都给眼下最闲的那一份；不然几个慢文件挤在一份里，别的都跑完了还在等它。"""
    shares: list[list[str]] = [[] for _ in range(n)]
    load = [0.0] * n
    for f in sorted(files, key=lambda f: -SLOW.get(Path(f).stem[5:], 1.0)):
        i = load.index(min(load))
        shares[i].append(f)
        load[i] += SLOW.get(Path(f).stem[5:], 1.0)
    return shares


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", type=int, default=8, help="how many parts run at the same time")
    args, extra = ap.parse_known_args()
    files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "test").glob("test_*.py"))
    n = max(1, min(args.n, len(files)))
    t0 = time.monotonic()
    shares = split(files, n)
    parts = []
    for i in range(n):
        env = dict(os.environ, NEO4J_TEST_DATABASE=f"aitowntest{i or ''}", PYTHONUTF8="1")
        # 缓存（.pytest_cache）大家共用会互相盖，不写
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *shares[i], *extra]
        parts.append(subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, encoding="utf-8", errors="replace"))
    failed = False
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(n) as pool:  # 同时读，免得谁的输出管道塞满
        outputs = list(pool.map(lambda p: p.communicate()[0], parts))
    for i, (p, out) in enumerate(zip(parts, outputs), 1):
        bad = p.returncode not in (0, 5)  # 5 = 这一份里没有要跑的（-k 筛掉了）
        failed |= bad
        tail = next((ln for ln in reversed(out.splitlines()) if " in " in ln and "s" in ln), "")
        print(out if bad else f"[{i}/{n}] {tail}")
    print(f"{'FAILED' if failed else 'ok'} in {time.monotonic() - t0:.0f}s")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
