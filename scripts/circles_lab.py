"""圈子从知识的传播里长出来：没有预设的群体，所有人开局完全一样，只有各自碰巧知道的新鲜事。

每个小时大家挑一张桌子坐下，每人说一件事，同桌的都听见、也都看见别人听见了（这就是共同知识的来处）。
三种机制，各自能关掉，都只跟知识有关：
  who    挑人：坐到比一般人更熟的人那桌，避开更生的
  trust  挑话：私事只在同桌都够熟时才说（闲事对谁都说）
  topic  懂行：一类事知道得越多，越会碰上、越爱说、越听得进这类事；一点不懂的多半听过就算
熟不熟是相对的：我跟他的共同知识，是我跟别人平均的几倍。（用绝对的量不行：人人一起涨，不是全镇一个圈就是谁也不熟。）
共同知识的分量：我有根据以为你知道的事，越少人知道越重、越久越轻。人人都知道的事不拉近任何人。
圈子不是谁宣布的，是看出来的：互相都觉得够熟的人连线，至少三人两两相连，共用两人的三人组并成一个；可以重叠。
还得有自己的事（ours）：至少 --own 件，圈里多数人都以为圈里其他人多半知道，圈外多数人却不知道；太久没提的不算。

用法: python scripts/circles_lab.py [--runs 20] [--days 20] [--link 2] [--talk 0.3] [--fresh 30] [--half 24]
"""

from __future__ import annotations

import argparse
import itertools
import sys
from concurrent.futures import ProcessPoolExecutor
from typing import Dict, List, Set

import numpy as np

PEOPLE, TABLES, SEATS = 16, 5, 4
HOURS, NEWS = 15, 8          # 一天醒着几小时；一天出几件新鲜事（一半是私事），各落在随机一个人头上
EXPLORE = 0.15               # 随便坐一桌的机会
TOPICS = 6
MOST, SETTLED = 0.5, 0.6      # 同 common_ground.pl：以为其他人过半知道；六成人都这样以为
LAG = 4                      # 隔几天再看还是不是那些人（这么久旧的共同知识只剩一成多，还在一起就是一直在来往）
#        who    trust  topic  posted
MODES = {"对照：都没有": (0, 0, 0, 0), "只挑人": (1, 0, 0, 0), "只挑话": (0, 1, 0, 0), "只有懂行": (0, 0, 1, 0),
         "挑人 + 挑话": (1, 1, 0, 0), "挑人 + 懂行": (1, 0, 1, 0), "三样都有": (1, 1, 1, 0),
         "三样都有，但事事当众贴出来": (1, 1, 1, 1)}


def circles(link: np.ndarray) -> List[Set[int]]:
    """互相连着的三人组，共用两个人的并起来。"""
    n = len(link)
    out = [({*t}, {frozenset(p) for p in itertools.combinations(t, 2)}) for t in itertools.combinations(range(n), 3)
           if link[t[0], t[1]] and link[t[0], t[2]] and link[t[1], t[2]]]
    merged: List[tuple] = []
    for people, pairs in out:
        for m in [m for m in merged if m[1] & pairs]:
            merged.remove(m)
            people, pairs = people | m[0], pairs | m[1]
        merged.append((people, pairs))
    return [p for p, _ in merged]


def ours(s: Set[int], knows: np.ndarray, thinks: np.ndarray, recent: np.ndarray) -> np.ndarray:
    """[事]：是不是这群人自己的事。圈里看各人的根据；圈外知不知道是旁观者看的真相。"""
    me = sorted(s)
    out = [p for p in range(PEOPLE) if p not in s]
    grounds = (thinks & recent)[np.ix_(me, me)].copy()
    grounds[range(len(me)), range(len(me))] = False
    sure = knows[me] & (grounds.sum(1) >= MOST * (len(me) - 1))
    return (sure.mean(0) >= SETTLED) & (knows[out].mean(0) < 0.5)


def run(job) -> Dict[str, object]:
    (who, trust, topic, posted), seed, days, need, half, fresh, talk, own = job
    rng = np.random.default_rng(seed)
    total = days * NEWS
    born = np.sort(rng.integers(0, days * HOURS, total))
    private = rng.random(total) < 0.5
    about = rng.integers(0, TOPICS, total)
    knows = np.zeros((PEOPLE, total), bool)
    thinks = np.zeros((PEOPLE, PEOPLE, total), bool)   # [我, 他, 事]：我有根据以为他知道
    last = np.zeros((PEOPLE, PEOPLE, total))           # 这个根据是什么时候来的

    def keen() -> np.ndarray:
        """[人, 类别]：对这类事有多懂，1 = 跟各类平均一样。开局人人一样。"""
        n = np.stack([knows[:, about == k].sum(1) for k in range(TOPICS)], 1) + 0.5
        return n / n.mean(1, keepdims=True)

    def close(t: int) -> np.ndarray:
        """[我, 他]：我觉得我们的共同知识，是我跟一般人的几倍。只用我自己的根据，不读心。"""
        rare = 1 - (thinks.sum(1) - thinks[range(PEOPLE), range(PEOPLE)]) / (PEOPLE - 1)
        c = (thinks * 0.5 ** ((t - last) / half) * rare[:, None, :] * knows[:, None, :]).sum(2)
        np.fill_diagonal(c, 0)
        usual = c.sum(1, keepdims=True) / (PEOPLE - 1)
        return np.divide(c, usual, out=np.ones_like(c), where=usual > 0)

    seen: List[List[Set[int]]] = []
    held: List[List[np.ndarray]] = []     # 每天每个圈子自己的事
    luck: List[bool] = []                 # 对照：随便凑同样多的人，也有这么多自己的事吗
    for t in range(days * HOURS):
        for f in np.flatnonzero(born == t):
            if posted:  # 贴在广场上：人人看到，也看到别人都看到
                knows[:, f], thinks[:, :, f], last[:, :, f] = True, True, t
            else:
                w = keen()[:, about[f]] if topic else np.ones(PEOPLE)
                knows[rng.choice(PEOPLE, p=w / w.sum()), f] = True
        c = close(t)
        skill = keen() if topic else np.ones((PEOPLE, TOPICS))
        tables: List[List[int]] = [[] for _ in range(TABLES)]
        for p in rng.permutation(PEOPLE):
            free = [i for i in range(TABLES) if len(tables[i]) < SEATS]
            pull = [sum(c[p, q] - 1 for q in tables[i]) for i in free]
            pick = int(np.argmax(pull)) if who and rng.random() > EXPLORE else rng.integers(len(free))
            tables[free[pick]].append(int(p))
        for table in tables:
            if len(table) < 2:
                continue
            for p in table:
                if rng.random() > talk:
                    continue
                rest = [q for q in table if q != p]
                can = knows[p] & (born <= t) & (born > t - fresh)
                if trust and min(c[p, q] for q in rest) < need:
                    can &= ~private
                new = (~thinks[p][rest]).sum(0) * can * skill[p][about]  # 同桌有几个人，我以为还不知道
                if not new.max(initial=0):
                    continue
                f = int(rng.choice(np.flatnonzero(new == new.max())))
                got = [p] + [q for q in rest if knows[q, f] or rng.random() < skill[q, about[f]]]
                knows[got, f] = True
                thinks[np.ix_(got, got, [f])] = True
                last[np.ix_(got, got, [f])] = t
        if (t + 1) % HOURS == 0:
            c = close(t)
            link = (c >= need) & (c.T >= need)
            np.fill_diagonal(link, False)
            seen.append(circles(link))
            recent = last > t - 2 * half
            held.append([ours(s, knows, thinks, recent) for s in seen[-1]])
            if t >= days * HOURS // 2:
                luck += [ours(set(rng.choice(PEOPLE, len(s), replace=False).tolist()), knows, thinks, recent).sum() >= own
                         for s in seen[-1] if len(s) <= PEOPLE // 2]
    # 后半程的平均：开头还没长成
    late = seen[days // 2:]
    loose = [[(s, h) for s, h in zip(day, hs) if len(s) <= PEOPLE // 2] for day, hs in zip(late, held[days // 2:])]
    small = [[s for s, h in day if h.sum() >= own] for day in loose]
    every = [h for day in loose for _, h in day]
    old = (born < days * HOURS - fresh) & (born >= days * HOURS // 2)
    same, chance = [], []
    for a, b in zip(small, small[LAG:]):
        for s in a:
            same.append(max((len(s & x) / len(s | x) for x in b), default=0.0))
            # 对照：几天后的圈子人数不变、人随机换
            chance.append(max((len(s & y) / len(s | y) for x in b
                               for y in [set(rng.choice(PEOPLE, len(x), replace=False).tolist())]), default=0.0))
    return {"n": np.mean([len(d) for d in small]), "size": np.mean([len(s) for d in small for s in d] or [np.nan]),
            "in": np.mean([len(set().union(*d)) / PEOPLE if d else 0 for d in small]),
            "loose": np.mean([len(d) for d in loose]), "pass": np.mean([h.sum() >= own for h in every] or [np.nan]),
            "luck": np.mean(luck or [np.nan]), "own": np.mean([h.sum() for h in every] or [np.nan]),
            "secret": np.mean([h[private].sum() / h.sum() for h in every if h.sum()] or [np.nan]),
            "whole": np.mean([any(len(s) > PEOPLE // 2 for s in d) for d in late]),
            "same": np.mean(same or [np.nan]), "chance": np.mean(chance or [np.nan]),
            "private": knows[:, old & private].mean(), "open": knows[:, old & ~private].mean()}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--days", type=int, default=20)
    ap.add_argument("--link", type=float, default=2.0, help="比一般人熟几倍才算够熟")
    ap.add_argument("--half", type=float, default=24.0, help="共同知识的分量几个清醒小时减半")
    ap.add_argument("--fresh", type=int, default=30, help="事情过了几个清醒小时就没人再提")
    ap.add_argument("--talk", type=float, default=0.3, help="坐下来一小时里开口说一件事的机会")
    ap.add_argument("--own", type=int, default=4, help="圈子至少要有几件自己的事")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"{PEOPLE} 人，{a.days} 天，{a.runs} 次，够熟 = {a.link}，减半 = {a.half} 小时，新鲜 {a.fresh} 小时，开口 {a.talk:.0%}")
    print("小圈子 = 3 到 8 人；大圈 = 超过一半的人连成一片")
    with ProcessPoolExecutor(max_workers=4) as pool:
        for name, mode in MODES.items():
            rs = list(pool.map(run, [(mode, s, a.days, a.link, a.half, a.fresh, a.talk, a.own) for s in range(a.runs)]))
            m = {k: np.nanmean([r[k] for r in rs]) if any(not np.isnan(r[k]) for r in rs) else float("nan")
                 for k in rs[0]}
            print(f"\n{name}\n  两两相熟的 {m['loose']:.1f} 个，平均有 {m['own']:.1f} 件自己的事（{m['secret']:.0%} 是私事）；"
                  f"够 {a.own} 件的 {m['pass']:.0%}（随便凑的人 {m['luck']:.0%}）\n  小圈子 {m['n']:.1f} 个，每个 {m['size']:.1f} 人，{m['in']:.0%} 的人在里面；连成大圈的日子 {m['whole']:.0%}"
                  f"\n  {LAG} 天后还是那些人 {m['same']:.0%}（随机换人 {m['chance']:.0%}）；知道的人：私事 {m['private']:.0%}，闲事 {m['open']:.0%}")


if __name__ == "__main__":
    main()
