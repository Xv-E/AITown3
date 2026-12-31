"""公共知识和社交的小模型：规则在 scripts/common_ground.pl，群体用游戏自己的 groups.pl。
世界只在内存里，不连 Neo4j，不用大模型，不碰游戏。

用法:
  python scripts/common_ground_lab.py            两样都跑
  python scripts/common_ground_lab.py cases      一次见面：同一件事，对不同的人怎么说（逐条核对）
  python scripts/common_ground_lab.py spread     同一桩偷窃，三种传开的方式，各跑 --runs 次取平均
"""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path
from typing import Dict, List, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
from prolog_engine import atom, fact, solve  # noqa: E402

FILES = [str(ROOT / p).replace("\\", "/") for p in
         ("agent/rules_core.pl", "content/base/rules/groups.pl", "scripts/common_ground.pl")]
TOWN = ["Ada", "Bo", "Cleo", "Dan", "Eva", "Finn", "Gus", "Hana", "Mara", "Vic"]
SPOTS = ["Market", "Mine", "Tavern", "Farm"]
AWAKE = range(7, 22)


class World:
    def __init__(self) -> None:
        self.people: Set[str] = set()
        self.groups: Dict[str, str] = {}
        self.member: Set[Tuple[str, str]] = set()
        self.part_of: Set[Tuple[str, str]] = set()
        self.facts: Dict[str, dict] = {}
        self.knows: Dict[Tuple[str, str], str] = {}  # (谁, 事) -> 听谁说的
        self.common: Dict[Tuple[str, str], bool] = {}  # (事, 圈子) -> 是不是内情
        self.thinks: Set[Tuple[str, str, str]] = set()  # (我, 他, 事)

    def terms(self) -> List[str]:
        out = [fact("g_node", "Person", p) for p in sorted(self.people)]
        for g, kind in self.groups.items():
            out += [fact("g_node", "Faction", g), fact("g_prop", g, "kind", kind)]
        for f, props in self.facts.items():
            out += [fact("g_node", "Fact", f)] + [fact("g_prop", f, k, v) for k, v in props.items()]

        def rel(t: str, a: str, b: str, **props) -> str:
            return f"g_rel({atom(t)}, {atom(a)}, {atom(b)}, [{', '.join(f'{atom(k)}-{atom(v)}' for k, v in props.items())}])"

        out += [rel("MEMBER_OF", p, g) for p, g in sorted(self.member)]
        out += [rel("PART_OF", a, b) for a, b in sorted(self.part_of)]
        out += [rel("KNOWS", p, f) for p, f in sorted(self.knows)]
        out += [rel("COMMON_IN", f, g, inner=i) for (f, g), i in sorted(self.common.items())]
        out += [rel("THINKS_KNOWS", a, b, fact=f) for a, b, f in sorted(self.thinks)]
        return out

    def ask(self, goal: str) -> List[dict]:
        return solve(FILES, self.terms(), goal)

    def tell(self, a: str, b: str, f: str) -> bool:
        """a 告诉 b。两人从此都有根据以为对方知道；b 还听说了 a 是从谁那里知道的。返回对 b 是不是新的。"""
        new = (b, f) not in self.knows
        self.knows.setdefault((b, f), a)
        self.thinks |= {(a, b, f), (b, a, f)}
        src = self.knows.get((a, f), "")
        if src and src != b:
            self.thinks.add((b, src, f))
        return new

    def in_public(self, f: str, present: List[str]) -> None:
        """当众：在场的都知道，也都看见别人在场。"""
        for p in present:
            self.knows.setdefault((p, f), "")
            self.thinks |= {(p, q, f) for q in present if q != p}

    def settle(self) -> List[str]:
        done = self.ask("settles(F, G)")
        for f, g in {(r["F"], r["G"]) for r in done}:
            self.common[(f, g)] = False
        return [r["F"] for r in done]


def town() -> World:
    w = World()
    w.people = {*TOWN, "Zed"}  # Zed 是外地人
    w.groups = {"Riverbend": "town", "Miners": "guild"}
    w.member = {(p, "Riverbend") for p in TOWN if p not in ("Dan", "Eva")} | {("Dan", "Miners"), ("Eva", "Miners")}
    w.part_of = {("Miners", "Riverbend")}  # 矿工也是镇上的人，经由上级群体
    return w


# ---------- 一次见面 ----------

def cases() -> bool:
    w = town()
    w.facts = {"BellRings": {}, "HiddenSeam": {}, "VicStole": {"about": "Vic", "juicy": 3}}
    w.common = {("BellRings", "Riverbend"): False, ("HiddenSeam", "Miners"): True}
    w.knows = {(p, "BellRings"): "" for p in TOWN if p != "Hana"}  # Hana 刚搬来，还没听说
    w.knows |= {("Dan", "HiddenSeam"): "", ("Eva", "HiddenSeam"): "", ("Zed", "HiddenSeam"): "",
                ("Ada", "VicStole"): ""}
    rows = [
        ("镇上人之间不提人人都知道的钟声", "pick('Bo', 'Finn', F)", None),
        ("Hana 问钟声：圈里人却不知道", "reply('Bo', 'Hana', 'BellRings', F, _)", "you_should_know"),
        ("外地人 Zed 问钟声：讲给他听", "reply('Bo', 'Zed', 'BellRings', F, _)", "let_in"),
        ("镇上的 Bo 问矿工的暗脉：不说", "reply('Dan', 'Bo', 'HiddenSeam', F, _)", "keep_quiet"),
        ("Dan 见了 Bo 也不会主动说漏", "pick('Dan', 'Bo', F)", None),
        ("Zed 对 Dan 说起暗脉：谁告诉你的", "hears('Dan', 'Zed', 'HiddenSeam', F, _)", "who_told_you"),
        ("有人对 Hana 说起钟声：就我不知道", "hears('Hana', 'Bo', 'BellRings', F, _)", "last_to_know"),
        ("Ada 见了 Bo：说 Vic 偷东西", "pick('Ada', 'Bo', F)", "VicStole"),
        ("Ada 见了 Vic 本人：不提", "pick('Ada', 'Vic', F)", None),
    ]
    ok = True
    for title, goal, want in rows:
        got = next((r["F"] for r in w.ask(goal)), None)
        ok &= got == want
        print(f"  {'对' if got == want else '错'}  {title}  -> {got or '（不说）'}" + ("" if got == want else f"，应为 {want}"))
    # 不读心：Bo 其实已经知道了，Ada 没有根据，照样会说
    w.knows[("Bo", "VicStole")] = "Mara"
    same = [r["F"] for r in w.ask("pick('Ada', 'Bo', F)")] == ["VicStole"]
    hears = w.ask("hears('Bo', 'Ada', 'VicStole', F, _)")[0]["F"]
    same &= hears == "old_news"
    print(f"  {'对' if same else '错'}  Bo 其实早知道了，Ada 看不出来，照说  -> {hears}")
    return ok and same


# ---------- 传开 ----------

def start(how: str, rng: random.Random) -> World:
    w = town()
    w.people.discard("Zed")
    w.facts = {"VicStole": {"about": "Vic", "juicy": 3}, "NewBoat": {}, "BadHarvest": {"juicy": 2}}
    a, b = rng.sample([p for p in TOWN if p != "Vic"], 2)
    w.knows = {("Vic", "VicStole"): "", (a, "NewBoat"): "", (b, "BadHarvest"): ""}
    others = [p for p in TOWN if p not in ("Vic", "Mara")]
    w.knows[("Mara", "VicStole")] = ""
    if how == "seen":  # 失主和一个路人看见
        w.in_public("VicStole", ["Mara", rng.choice(others)])
    elif how == "private":  # 失主私下一个个告诉所有人
        for p in others:
            w.tell("Mara", p, "VicStole")
    else:  # 失主在广场上当众说，Vic 也在
        w.in_public("VicStole", TOWN)
    w.settle()
    return w


def measure(w: World) -> Dict[str, float]:
    rest = [p for p in TOWN if p != "Vic"]
    bold = {r["P"] for r in w.ask("speaks_up(P, 'Vic', 'VicStole')")}
    return {"know": sum((p, "VicStole") in w.knows for p in rest) / len(rest),
            "bold": len(bold & set(rest)) / len(rest),
            "pretend": float(bool(w.ask("can_pretend('Vic', 'VicStole')")))}


def spread(runs: int, days: int) -> None:
    marks = [0] + list(range(1, days + 1))
    for how, title in (("seen", "两人看见，靠闲聊传开"), ("private", "私下告诉了每一个人"), ("public", "在广场上当众说")):
        sums = {d: {"know": 0.0, "bold": 0.0, "pretend": 0.0} for d in marks}
        settled, said, stale = [], 0, 0
        for seed in range(runs):
            rng = random.Random(seed)
            w = start(how, rng)
            at = 0 if ("VicStole", "Riverbend") in w.common else None

            def add(d: int) -> None:
                for k, v in measure(w).items():
                    sums[d][k] += v / runs

            add(0)
            for day in range(1, days + 1):
                for hour in AWAKE:
                    where: Dict[str, List[str]] = {}
                    for p in TOWN:
                        where.setdefault(rng.choice(SPOTS), []).append(p)
                    pairs = []
                    for ps in where.values():
                        rng.shuffle(ps)
                        pairs += list(zip(ps[::2], ps[1::2]))
                    ways = ", ".join(f"p({atom(a)}, {atom(b)}), p({atom(b)}, {atom(a)})" for a, b in pairs)
                    for r in w.ask(f"member(p(A, B), [{ways}]), once(pick(A, B, F))") if pairs else []:
                        new = w.tell(r["A"], r["B"], r["F"])
                        if r["F"] == "VicStole":
                            said, stale = said + 1, stale + (not new)
                    if "VicStole" in w.settle() and at is None:
                        at = (day - 1) * len(AWAKE) + hour - AWAKE[0] + 1
                add(day)
            settled.append(at)
        print(f"\n{title}")
        print("  过了几天      知道的人  敢当面说的人  Vic 还能装没事")
        for d in marks:
            s = sums[d]
            print(f"  {d:>4} 天      {s['know']:>7.0%}  {s['bold']:>10.0%}  {s['pretend']:>12.0%}")
        done = sorted(x for x in settled if x is not None)
        print(f"  成为公共知识：{len(done)}/{runs} 次" + (f"，中位数 {done[len(done) // 2]} 个清醒小时" if done else "")
              + f"；平均说起 {said / runs:.1f} 次，其中对方早知道的 {stale / runs:.1f} 次")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=("cases", "spread"))
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--days", type=int, default=3)
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ok = True
    if a.what != "spread":
        print("一次见面")
        ok = cases()
    if a.what != "cases":
        spread(a.runs, a.days)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
