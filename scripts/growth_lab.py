"""规则模式的长跑验收：不用大模型，世界自己能不能发展。默认世界 worlds/riverbend.json，跑 30 个游戏日。

只用单独的库 aitownlab（没有就建），每次清空重来；不碰游戏用的默认库。
大模型和 decision-model 的入口全部堵上：谁去调就记一次、报错，验收不通过。

每个游戏日打印一行：活着几个、最饿 / 最渴的人、干了多少活、工地和建筑、了结的契约。最后按验收标准打分：
  alive      没有人死
  buildings  至少建成 2 座
  used       新建筑真的被用起来（在它上面做出过东西），不只是立在那儿
  busy       没有全村停工的日子（一整天没有一个人干成活）
  growing    最后一次建成之后没有停滞太久（STALL_DAYS）
  rules_only 没有调用大模型
  no_errors  没有代码异常

用法:
  python scripts/growth_lab.py                      跑 30 天
  python scripts/growth_lab.py --days 3 --log       跑 3 天，打印每个人做的每件事
  python scripts/growth_lab.py --out report.json    结果另存一份（每天一条 + 验收）
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
for sub in ("", "neo4j", "actions", "planner", "agent", "utility", "memory", "director", "web"):
    p = str(ROOT / sub) if sub else str(ROOT)
    if p not in sys.path:
        sys.path.insert(0, p)

DAYS = 30
DT = 1.0  # 一拍最少多少仿真秒（一天 300 秒）
MAX_STEP = 2.0  # 人人手上都有事时，一步跨到最早做完的那件，最多跨这么多
MIN_BUILDINGS = 2
STALL_DAYS = 10
# 不算干活的动作：等、睡、走路、聊天
IDLE_ACTIONS = {"wait", "sleep", "move", "talk", "await_deal"}


def block_llm() -> List[str]:
    """堵上所有大模型入口（顺便关掉调试记录），返回一张会记下每次调用的单子。要在 import 别的模块之前调用（有的在顶上就 import 了）。"""
    import decision_model
    import llm_router

    import trace_util

    calls: List[str] = []
    trace_util.record_trace = lambda *_a, **_k: None  # 只给调试界面看的记录，长跑里白花时间

    def refuse(name: str):
        def call(*_a: Any, **_k: Any) -> Any:
            calls.append(name)
            raise RuntimeError(f"rules-only run: {name} was called")
        return call

    for name in ("invoke_primary", "invoke_local_gbnf", "invoke_structured"):
        setattr(llm_router, name, refuse(name))
    llm_router.primary_available = lambda: False
    decision_model.available = lambda: False
    decision_model.ask = lambda *_a, **_k: None  # 没配时本来就返回 None，各处都有规则兜底
    return calls


def fixtures(world: Any) -> Dict[str, Dict[str, Any]]:
    """搬不动的东西（建筑、工地、采集点）：{名字: {kind, needs}}。"""
    rows = world.run_query(
        "MATCH (i:Item) WHERE coalesce(i.portable, true) = false "
        "RETURN i.name AS n, coalesce(i.item_kind, '') AS k, coalesce(i.archetype, '') AS a, "
        "i.need_log AS log, i.need_stone AS stone, i.need_plank AS plank, i.need_bread AS bread") or []
    return {r["n"]: {"kind": r["k"], "archetype": r["a"],
                     "needs": {k: r[k] for k in ("log", "stone", "plank", "bread") if r.get(k)}} for r in rows}


def people(world: Any) -> List[Dict[str, Any]]:
    return world.run_query(
        "MATCH (p:Person) OPTIONAL MATCH (p)-[:HAS_ITEM]->(i:Item) "
        "WITH p, collect(i) AS bag "
        "RETURN p.name AS name, coalesce(p.dead, false) OR coalesce(p.hp, 0) <= 0 AS dead, p.hp AS hp, "
        "p.satiety AS satiety, p.hydration AS hydration, coalesce(p.disease, '') AS disease, "
        "[i IN bag | i.item_kind + ' x' + toString(coalesce(i.count, 1))] AS bag ORDER BY name") or []


def contracts(world: Any) -> Dict[str, int]:
    rows = world.run_query(
        "MATCH (c:Contract) WHERE c.from <> c.to AND c.from <> '' "
        "RETURN c.kind + ':' + c.status AS k, count(c) AS n") or []
    return {r["k"]: r["n"] for r in rows}


class Run:
    def __init__(self, world: Any, *, seed: int = 1, log: bool = False, workers: int = 1):
        from agent_profile import AgentProfile
        import game_loop
        from game_loop import GameLoop

        game_loop.SURVIVAL_BUDGET_SEC = 1e9  # 按真实时间截断会让结果跟机器快慢走
        random.seed(seed)
        # 玩家没人在玩：撤下场，不然别人会等他答话、等他接委托
        world.run_query("MATCH (p:Person {is_player: true}) DETACH DELETE p")
        self.world, self.log = world, log
        self.loop = GameLoop(world, verbose=False, plan_workers=workers)
        self.loop.force_mock = True
        self.names = [r["n"] for r in world.run_query("MATCH (p:Person) RETURN p.name AS n ORDER BY n")]
        for n in self.names:
            self.loop.add_agent(AgentProfile.from_world(world, n), force_mock=True)
        self.fix = fixtures(world)
        self.start = set(self.fix)
        self.built: Dict[str, Dict[str, Any]] = {}  # 新建筑 → 第几天建成、用过几次
        self.done: List[Any] = []  # 这一拍做完的动作
        complete = self.loop._complete_pending  # noqa: SLF001

        def completing(state: Any) -> Any:  # 一拍的结果里只留每人最后一件事，会漏：在动作了结的地方记
            got = complete(state)
            if got:
                self.done.append((state.agent.name, got))
            return got

        self.loop._complete_pending = completing  # noqa: SLF001
        # 白跑：走了一段路，到了却没干成要干的（walked 记这个计划里走没走过路）
        self.wasted = self.replans = 0
        replan = self.loop._failure_replan  # noqa: SLF001

        def replanning(state: Any, *a: Any, **k: Any) -> Any:
            self.replans += 1
            steps = (state.current_plan or [])[:state.plan_index]
            self.wasted += any(step[0] == "move" for step in steps)
            return replan(state, *a, **k)

        self.loop._failure_replan = replanning  # noqa: SLF001
        self.said: collections.Counter = collections.Counter()  # 聊天里说了哪几种（talk_tags.py）
        import talk_tags

        settle = talk_tags.apply

        def settling(world_: Any, dlg: Dict[str, Any], **k: Any) -> None:
            self.said.update(m["act"] for m in dlg.get("tags") or [])
            settle(world_, dlg, **k)

        talk_tags.apply = settling
        self.errors: collections.Counter = collections.Counter()
        self.failed: collections.Counter = collections.Counter()
        self.days: List[Dict[str, Any]] = []

    def day(self) -> int:
        from routine import DAY_LENGTH_SECONDS

        return int(self.loop.sim_time // DAY_LENGTH_SECONDS) + 1

    def _look(self) -> None:
        now = fixtures(self.world)
        for n, f in now.items():
            if n not in self.fix and f["kind"] != "site":
                self.built[n] = {"what": f["archetype"] or f["kind"], "day": self.day(), "uses": 0}
        self.fix = now

    def step(self, left: float) -> float:
        """下一拍跨多远：人人手上都有事就跨到最早做完的那件（MAX_STEP 封顶），否则 DT。"""
        busy = [s.pending_action.completes_at - self.loop.sim_time if s.pending_action else 0.0
                for s in self.loop.agents if not self.loop._is_dead(s)]  # noqa: SLF001
        return min(left, max(DT, min([MAX_STEP, *busy])))

    def one_day(self) -> Dict[str, Any]:
        from routine import DAY_LENGTH_SECONDS, format_clock

        n, t0 = self.day(), time.time()
        end = n * DAY_LENGTH_SECONDS
        wasted0, replans0 = self.wasted, self.replans
        did: Dict[str, collections.Counter] = {p: collections.Counter() for p in self.names}
        seen_news = len(self.loop.chronicle)
        while self.loop.sim_time < end - 1e-6:
            self.done.clear()
            res = self.loop.tick(self.step(end - self.loop.sim_time), auto_plan=True,
                                 max_decisions_per_tick=0)  # 不限：默认一个线程一拍只让一个人想，别人干等
            for a in res.get("agents") or []:
                if a.get("error"):
                    self.errors[f"{a['agent']}: {a['error']}"] += 1
            for who, act in self.done:
                name, args = str(act.get("action")), [str(x) for x in act.get("args") or []]
                if act.get("success"):
                    did[who][name] += 1
                    for x in args:
                        if x in self.built:
                            self.built[x]["uses"] += 1
                else:
                    self.failed[f"{name}: {act.get('message')}"] += 1
                    if str(act.get("message") or "").startswith("Execution error"):
                        self.errors[f"{who} {name}: {act.get('message')}"] += 1
                if self.log and name != "wait":
                    ok = "" if act.get("success") else f"  FAILED: {act.get('message')}"
                    print(f"  [{format_clock(self.loop.sim_time)}] {who}: {name}({', '.join(args[1:])}){ok}", flush=True)
            self._look()
        folk = people(self.world)
        row = {
            "day": n,
            "alive": sum(not p["dead"] for p in folk),
            "people": {p["name"]: {k: (round(p[k]) if isinstance(p[k], float) else p[k])
                                   for k in ("dead", "hp", "satiety", "hydration", "disease", "bag")} for p in folk},
            "did": {p: dict(c) for p, c in did.items()},
            "work": sum(c for d in did.values() for a, c in d.items() if a not in IDLE_ACTIONS),
            "sites": {k: f["needs"] for k, f in self.fix.items() if f["kind"] == "site"},
            "built": {k: dict(b) for k, b in self.built.items()},
            "contracts": contracts(self.world),
            "news": [c["text"] for c in self.loop.chronicle[seen_news:]],
            "wasted": self.wasted - wasted0,
            "replans": self.replans - replans0,
            "seconds": round(time.time() - t0, 1),
        }
        self.days.append(row)
        return row


def show(row: Dict[str, Any], total: int) -> None:
    live = {n: p for n, p in row["people"].items() if not p["dead"]}

    def worst(need: str) -> str:
        have = [(p[need], n) for n, p in live.items() if p[need] is not None]
        return "{1} {0}".format(*min(have)) if have else "-"

    print(f"day {row['day']:>2}  alive {row['alive']}/{total}  hungriest {worst('satiety')}  thirstiest "
          f"{worst('hydration')}  work {row['work']}  wasted trips {row['wasted']}/{row['replans']} failed plans  ({row['seconds']}s)")
    for name, d in row["did"].items():
        print(f"        {name}: " + (", ".join(f"{a} {c}" for a, c in sorted(d.items(), key=lambda x: -x[1])) or "nothing"))
    if row["sites"]:
        print("        sites: " + "; ".join(f"{s} needs {n or 'nothing'}" for s, n in row["sites"].items()))
    if row["contracts"]:
        print(f"        contracts so far: {row['contracts']}")
    for t in row["news"]:
        print(f"        * {t}")
    sys.stdout.flush()


def judge(run: Run, calls: List[str]) -> Dict[str, Dict[str, Any]]:
    """验收：{标准: {ok, why}}。"""
    built, days = run.built, run.days
    last = max((b["day"] for b in built.values()), default=0)
    idle = [d["day"] for d in days if d["work"] == 0]
    used = {b["what"]: b["uses"] for b in built.values()}
    since = days[-1]["day"] - last
    return {
        "alive": {"ok": days[-1]["alive"] == len(run.names), "why": f"{days[-1]['alive']}/{len(run.names)} alive"},
        "buildings": {"ok": len(built) >= MIN_BUILDINGS,
                      "why": ", ".join(f"{b['what']} (day {b['day']})" for b in built.values()) or "nothing built"},
        "used": {"ok": any(used.values()), "why": f"uses: {used}"},
        "busy": {"ok": not idle, "why": f"days with no work done: {idle}" if idle else "work done every day"},
        "growing": {"ok": bool(built) and since <= STALL_DAYS, "why": f"{since} days since the last building"},
        "rules_only": {"ok": not calls, "why": f"model calls: {dict(collections.Counter(calls))}"},
        "no_errors": {"ok": not run.errors, "why": f"{sum(run.errors.values())} errors {dict(run.errors.most_common(5))}"},
    }


def run_growth(world: Any, world_id: str, *, days: int, seed: int = 1, log: bool = False, workers: int = 1,
               calls: Optional[List[str]] = None, quiet: bool = False) -> Dict[str, Any]:
    from director import build_from_blueprint, load_world

    build_from_blueprint(world, load_world(world_id), clear=True)
    run = Run(world, seed=seed, log=log, workers=workers)
    try:
        for _ in range(days):
            row = run.one_day()
            if not quiet:
                show(row, len(run.names))
            if not row["alive"]:
                break
    finally:
        run.loop.close()
    return {"world": world_id, "seed": seed, "days": run.days, "verdict": judge(run, calls or []),
            "said": dict(run.said.most_common()),
            "failed": dict(run.failed.most_common(20))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--world", default="riverbend")
    ap.add_argument("--days", type=int, default=DAYS)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--workers", type=int, default=1, help="planning threads (1 = same result every run)")
    ap.add_argument("--log", action="store_true", help="print every action")
    ap.add_argument("--out", help="also write the report as JSON")
    args = ap.parse_args()

    logging.disable(logging.WARNING)
    os.environ["DECISION_MODEL"] = "0"
    calls = block_llm()
    import goal_lab  # 连单独的实验库（在任何模块连 Neo4j 之前设好库名）

    report = run_growth(goal_lab._world(), args.world, days=args.days, seed=args.seed,  # noqa: SLF001
                        log=args.log, workers=args.workers, calls=calls)
    print("\n=== failed actions ===")
    for what, n in list(report["failed"].items())[:10]:
        print(f"  {n:>4}  {what}")
    print("\n=== verdict ===")
    for name, v in report["verdict"].items():
        print(f"  {'PASS' if v['ok'] else 'FAIL'}  {name:<11} {v['why']}")
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    sys.exit(0 if all(v["ok"] for v in report["verdict"].values()) else 1)


if __name__ == "__main__":
    main()
