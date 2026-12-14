"""NPC 实验室：一个世界（默认 diner），跟着其中一个 NPC 看，NPC 全写在一个文本文件里（如 worlds/diner/marta.json）。
改那个文件，再跑一遍，看她怎么想、怎么做。需要 Neo4j（会清空并重建库）。

用法:
  python scripts/npc_lab.py                      跑 4 个游戏小时（从早上 6 点起），打印每一次决策和每一个动作
  python scripts/npc_lab.py --hours 24 --at 18   从傍晚 6 点起跑一整天
  python scripts/npc_lab.py --prompt             另外打印：规则给她的提示词句子、她想做的事、大模型会看到的完整提示词
  python scripts/npc_lab.py --say "How's business?"   玩家对她说一句话（要配好大模型）
  python scripts/npc_lab.py --ask pie            她已经答应给玩家弄一个派（像对话里答应了一样；不用大模型）
  python scripts/npc_lab.py --npc my_npc.json    换一个 NPC 文件（顶替世界里第一个非玩家角色）
  python scripts/npc_lab.py --watch              NPC 文件、世界文件或内容包规则一改就自动重跑
  python scripts/npc_lab.py --llm                用大模型做决策（配好了才行；默认用规则决策，不花钱、可复现）
  python scripts/npc_lab.py --world diner --who Ren   看别的 NPC

决策那一行的标记：* 选中的目标；候选按引擎的优先顺序列出，source 是它从哪来（routine 日程 / rules 规则 want /
llm 大模型 / ephemeral_action 身边物品 / profile 性格兜底）。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
for sub in ("", "neo4j", "actions", "planner", "agent", "utility", "memory", "director", "web"):
    p = str(ROOT / sub) if sub else str(ROOT)
    if p not in sys.path:
        sys.path.insert(0, p)

WATCHED_PROPS = ("hunger", "fatigue", "satiety", "hydration", "hp", "disease", "mood", "state", "doing")


# ---------------------------------------------------------------------
# 世界
# ---------------------------------------------------------------------

def load_blueprint(world_id: str, npc_file: Optional[str]):
    from director import load_world
    from director.blueprint import EventBlueprint

    bp = load_world(world_id)
    if npc_file:
        data = json.loads(Path(npc_file).read_text(encoding="utf-8"))
        # 带上世界的地点：不然校验时日程里的地点都算不存在，整段日程被丢掉
        places = [{"name": loc.name} for loc in bp.locations]
        swap = EventBlueprint.from_dict({"title": "x", "premise": "", "locations": places, "persons": [data]}).persons[0]
        for i, p in enumerate(bp.persons):
            if p.role != "player":
                bp.persons[i] = swap
                break
    return bp


def pick_npc(bp, who: Optional[str]) -> str:
    if who:
        return who
    for p in bp.persons:
        if p.role != "player":
            return p.name
    raise SystemExit("this world has no NPC")


def person(world, name: str) -> Dict[str, Any]:
    rows = world.run_query(
        "MATCH (p:Person {name: $n}) OPTIONAL MATCH (p)-[:LOCATED_AT]->(l) "
        "OPTIONAL MATCH (p)-[:HAS_ITEM]->(i) RETURN properties(p) AS p, l.name AS at, collect(i.name) AS held",
        n=name) or []
    if not rows:
        return {}
    out = dict(rows[0]["p"] or {})
    out["at"] = rows[0]["at"]
    out["held"] = sorted(rows[0]["held"] or [])
    return out


def status_line(world, name: str) -> str:
    p = person(world, name)
    bits = [f"at {p.get('at')}"]
    for k in WATCHED_PROPS:
        v = p.get(k)
        if v not in (None, ""):
            bits.append(f"{k}={round(v, 1) if isinstance(v, float) else v}")
    if p.get("held"):
        bits.append("holds " + ",".join(p["held"]))
    return "  ".join(bits)


def items(world) -> Dict[str, Dict[str, Any]]:
    """世界里每件东西：在哪 / 谁拿着，和规则常改的几个属性（地块的 stage 之类）。"""
    rows = world.run_query(
        "MATCH (i:Item) OPTIONAL MATCH (i)-[:LOCATED_AT]->(l) OPTIONAL MATCH (h)-[:HAS_ITEM]->(i) "
        "RETURN i.name AS n, l.name AS at, h.name AS by, i.stage AS stage, i.growth AS growth, "
        "i.crop AS crop, i.weeds AS weeds, i.owner AS owner") or []
    return {r["n"]: {k: r[k] for k in ("at", "by", "stage", "growth", "crop", "weeds", "owner")} for r in rows}


def item_changes(old: Dict[str, Dict[str, Any]], new: Dict[str, Dict[str, Any]]) -> List[str]:
    """两次之间东西的增减和变化（收获、吃掉、播种、长了一天……）。"""
    out = []
    for n in sorted(set(new) - set(old)):
        where = new[n]["by"] and f"held by {new[n]['by']}" or f"at {new[n]['at']}"
        out.append(f"+ {n} ({where})")
    for n in sorted(set(old) - set(new)):
        out.append(f"- {n}")
    for n in sorted(set(old) & set(new)):
        diff = [f"{k} {old[n][k]}→{new[n][k]}" for k in new[n] if old[n][k] != new[n][k]]
        if diff:
            out.append(f"~ {n}: {', '.join(diff)}")
    return out


# ---------------------------------------------------------------------
# 打印
# ---------------------------------------------------------------------

def show_profile(world, name: str, path: str) -> None:
    p = person(world, name)
    print(f"=== {name}  ({path}) ===")
    skip = {"name", "x", "y", "doing", "held", "at"}
    for k in sorted(p):
        if k not in skip and p[k] not in (None, "", [], {}):
            print(f"  {k}: {p[k]}")
    print(f"  at: {p.get('at')}   holds: {', '.join(p.get('held') or []) or '-'}")
    print()


def show_mind(world, name: str, at: float, agent=None, memory=None, player: str = "") -> None:
    import rulebook

    print(f"--- what the rules tell {name} (context/2) ---")
    for line in rulebook.context(world, name) or ["(nothing)"]:
        print(f"  {line}")
    if player:
        print(f"--- talking to {player}: extra lines (context/3) ---")
        for line in rulebook.context(world, name, player) or ["(nothing)"]:
            print(f"  {line}")
    print(f"--- what {name} wants (want/2), highest first ---")
    wants = sorted(rulebook.want(world, name, at=at), key=lambda g: -float(g.get("priority") or 0))
    for g in wants or [{"goal": "(nothing)"}]:
        print(f"  {g.get('priority', ''):<5} {g.get('goal')} {g.get('target_entity') or ''} "
              f"{('@ ' + str(g['at_location'])) if g.get('at_location') else ''}  — {g.get('reason') or ''}")
    if agent is not None:
        from prompt_builder import PromptBuilder

        agent._sim_time = at  # noqa: SLF001
        print(f"--- the decision prompt an LLM would get for {name} ---")
        print(PromptBuilder(world, memory=memory).build_goal_prompt(agent))
    print()


def goal_text(g: Dict[str, Any]) -> str:
    g = g or {}
    bits = [str(g.get("goal") or g.get("final_goal") or "?")]
    for k in ("target_entity", "interact_action", "at_location"):
        if g.get(k):
            bits.append(str(g[k]))
    return " ".join(bits)


def show_entry(e: Dict[str, Any], candidates: List[Dict[str, Any]], picked: Optional[Dict[str, Any]]) -> None:
    clock = e.get("clock", "")
    kind = e.get("kind")
    if kind == "decision":
        print(f"[{clock}] DECIDE  {e.get('text')}  ({e.get('outcome')}, mode={e.get('mode')})")
        if e.get("triggers"):
            print(f"          because: {'; '.join(e['triggers'])}")
        if e.get("reason"):
            print(f"          reason:  {e['reason']}")
        key = goal_text(picked) if picked else None
        for c in candidates[:8]:
            mark = "*" if key and goal_text(c) == key else " "
            print(f"        {mark} [{c.get('source') or 'profile':<16}] p={c.get('priority', '-')!s:<5} {goal_text(c)}"
                  f"  — {str(c.get('reason') or '')[:90]}")
        if e.get("plan"):
            print(f"          plan:    {' -> '.join(e['plan'])}")
    elif kind in ("start", "done", "failed"):
        mark = {"start": ">", "done": "✓", "failed": "✗"}[kind]
        print(f"[{clock}]   {mark} {e.get('text')}")
    else:
        print(f"[{clock}]   · {kind}: {e.get('text')}")


# ---------------------------------------------------------------------
# 跑一遍
# ---------------------------------------------------------------------

def run(args) -> None:
    from agent_profile import AgentProfile
    from director import build_from_blueprint
    from game_loop import GameLoop, _llm_configured
    from neo4j_world import Neo4jWorld
    from routine import DAY_LENGTH_SECONDS, format_clock

    bp = load_blueprint(args.world, args.npc)
    name = pick_npc(bp, args.who)
    world = Neo4jWorld.get_instance()
    build_from_blueprint(world, bp, clear=True)

    use_llm = args.llm and _llm_configured()
    if args.llm and not use_llm:
        print("(no LLM configured: using rule-based decisions)\n")
    start = (args.at - 6) % 24 * DAY_LENGTH_SECONDS / 24.0
    # 决策在本拍里算完再往下走：脚本不等真实时间，后台算的话慢的决策（第一次要起规划器）会吃掉好几个游戏小时
    loop = GameLoop(world, verbose=False, plan_workers=1)
    loop.sim_time = start
    loop.force_mock = not use_llm
    for p in bp.persons:
        if p.role != "player" and (p.name == name or args.all):
            loop.add_agent(AgentProfile.from_world(world, p.name), force_mock=not use_llm)
    state = loop.get_agent_state(name)
    if state is None:
        raise SystemExit(f"no NPC called {name}")

    show_profile(world, name, args.npc or f"worlds/{args.world}.json")
    player = next((p.name for p in bp.persons if p.role == "player"), "Player")
    if args.prompt:
        show_mind(world, name, loop.sim_time, agent=state.agent, player=player)

    if args.say:
        from dialogue_service import apply_talk_dialogue, generate_talk_dialogue

        here = person(world, name).get("at") or ""
        print(f"[{format_clock(loop.sim_time)}] {player} → {name}: {args.say}")
        out = generate_talk_dialogue(world, player, name, here, player_message=args.say, force_mock=not _llm_configured())
        lines = [ln for ln in out.get("lines") or [] if (ln.get("speaker") or "") == name]
        for ln in lines:
            print(f"          {name}: {ln.get('text')}")
        if not lines:
            print(f"          ({name} says nothing: {out.get('error') or out.get('summary') or out.get('source')})")
        else:
            apply_talk_dialogue(world, out, player, name, here, player_message=args.say)  # 好感、记忆、答应的事
            if out.get("promised"):
                print(f"          ({name} promised to get {player} {out['promised']})")
        print()

    if args.ask:
        from combat import now
        from job_board import known_kind
        import todos

        if not known_kind(world, args.ask):
            raise SystemExit(f"--ask: nothing of kind {args.ask!r} in this world or its content")
        todos.add(world, name, player, args.ask, now=now(world), why=f"I promised {player}", source="promise")
        print(f"[{format_clock(loop.sim_time)}] ({name} has promised {player} a {args.ask})\n")

    # 每次决策时记下候选（引擎的日志里只有选中的那个）
    seen: Dict[int, tuple] = {}
    original = loop._decide_and_plan  # noqa: SLF001

    def traced(st, **kw):
        out = original(st, **kw)
        if st.agent.name == name:
            seen[len(st.history)] = (list(st.candidate_goals), dict(out.get("goal") or st.last_goal or {}))
        return out

    loop._decide_and_plan = traced  # noqa: SLF001

    end = loop.sim_time + args.hours * DAY_LENGTH_SECONDS / 24.0
    shown = 0
    last_status = status_line(world, name)
    before = items(world)
    print(f"[{format_clock(loop.sim_time)}] {last_status}")
    while loop.sim_time < end:
        # 脚本不等真实时间：后台在写搭话台词时先等它写完，不然游戏时间一下跑过去几个钟头，对方一直被叫住干等
        for entry in list(loop._talk_prefetch.values()):  # noqa: SLF001
            try:
                entry["future"].result(timeout=120)
            except Exception:  # noqa: BLE001
                pass
        loop.tick(args.step, auto_plan=True)
        hist = state.history
        if shown > len(hist):  # 历史满了被截掉
            shown = 0
        for i in range(shown, len(hist)):
            cands, picked = seen.get(i + 1, ([], None))
            show_entry(hist[i], cands, picked)
        shown = len(hist)
        now_items = items(world)
        for change in item_changes(before, now_items):
            print(f"[{format_clock(loop.sim_time)}]     {change}")
        before = now_items
        line = status_line(world, name)
        if line != last_status:
            print(f"[{format_clock(loop.sim_time)}]   {line}")
            last_status = line
    if args.prompt:
        print()
        show_mind(world, name, loop.sim_time)


def watched_files(args) -> List[Path]:
    files = [ROOT / "worlds" / f"{args.world}.json"]
    if args.npc:
        files.append(Path(args.npc))
    files += list((ROOT / "worlds" / args.world).glob("*.json"))
    files += list((ROOT / "content").glob("*/rules/*.pl"))
    files += list((ROOT / "content").glob("*/archetypes/*.json"))
    files += list((ROOT / "content").glob("*/actions/*.json"))
    return files


def stamp(files: List[Path]) -> tuple:
    out = []
    for f in files:
        try:
            out.append((str(f), f.stat().st_mtime))
        except OSError:
            out.append((str(f), 0))
    return tuple(out)


def main() -> None:
    logging.disable(logging.WARNING)
    for noisy in ("neo4j", "neo4j.notifications"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--world", default="diner", help="world id (default: diner)")
    ap.add_argument("--npc", help="an NPC file to use instead of the world's first NPC")
    ap.add_argument("--who", help="which NPC to follow (default: the first NPC)")
    ap.add_argument("--all", action="store_true", help="let every NPC act, not just the one followed")
    ap.add_argument("--hours", type=float, default=4.0, help="game hours to run (default 4)")
    ap.add_argument("--at", type=float, default=6.0, help="start at this hour of the day (default 6)")
    ap.add_argument("--step", type=float, default=0.5, help="sim seconds per tick (one game hour = 12.5)")
    ap.add_argument("--prompt", action="store_true", help="print rule context, wants and the full decision prompt")
    ap.add_argument("--say", help="something the player says to the NPC first (needs an LLM)")
    ap.add_argument("--ask", help="the NPC has promised the player one thing of this kind (e.g. pie, stew), "
                    "as if she said yes in a talk; no LLM needed")
    ap.add_argument("--llm", action="store_true", help="LLM decisions if one is configured")
    ap.add_argument("--watch", action="store_true", help="re-run whenever the NPC, world or content files change")
    args = ap.parse_args()
    if args.npc:
        args.npc = str(Path(args.npc).resolve())

    if not args.watch:
        run(args)
        return
    last = None
    while True:
        now = stamp(watched_files(args))
        if now != last:
            last = now
            os.system("clear" if os.name != "nt" else "cls")
            try:
                run(args)
            except Exception as e:  # noqa: BLE001
                print(f"!! {type(e).__name__}: {e}")
            print("\n(watching for changes — Ctrl+C to stop)")
        time.sleep(1.0)


if __name__ == "__main__":
    main()
