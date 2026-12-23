"""全量测试，分几份同时跑（每份用自己的 Neo4j 测试库，互不清空）。用法：

    python scripts/run_tests.py            # 分 6 份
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", type=int, default=6, help="how many parts run at the same time")
    args, extra = ap.parse_known_args()
    files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "test").glob("test_*.py"))
    n = max(1, min(args.n, len(files)))
    t0 = time.monotonic()
    parts = []
    for i in range(n):
        env = dict(os.environ, NEO4J_TEST_DATABASE=f"aitowntest{i or ''}", PYTHONUTF8="1")
        # 缓存（.pytest_cache）大家共用会互相盖，不写
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *files[i::n], *extra]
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
