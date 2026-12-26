"""长远目标的实验室：世界 worlds/lab_journey.json。Ada 想要一条鱼，鱼竿和码头都在一次规划得到的范围（6 跳）之外。
看她把目标记在清单上，走一段、到了再展开下一段。

只用单独的库 aitownlab（没有就建），每次清空重来；不碰游戏用的默认库。不用大模型，除非加 --llm。

用法:
  python scripts/goal_lab.py                全部场景跑一遍
  python scripts/goal_lab.py trip           拿鱼竿、去码头、钓到鱼
  python scripts/goal_lab.py interrupt      刚到放鱼竿的小屋就被叫去井边，办完了接着走
  python scripts/goal_lab.py gone           到了小屋，鱼竿被人拿走了；后来听说瞭望塔还有一根
  python scripts/goal_lab.py aside          走到一半先放下，过一阵再拿起来
  python scripts/goal_lab.py ask            不知道鱼竿在哪：按"谁跟鱼有关"去找人打听，一个不在原处，问到另一个
  python scripts/goal_lab.py free --llm --hours 12   不安排，全由大模型自己决定（花你配置的大模型的钱）
  python scripts/goal_lab.py --build        只建世界（scripts/play.ps1 -Lab 用）
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Any, Callable, Dict, List

LAB_DB = os.environ.get("NEO4J_LAB_DATABASE", "aitownlab")  # 同时跑几个时各用一个库：aitownlab1、aitownlab2…
if not LAB_DB.startswith("aitownlab"):
    raise SystemExit(f"NEO4J_LAB_DATABASE must start with aitownlab, not {LAB_DB}")
os.environ["NEO4J_DATABASE"] = LAB_DB  # 在任何模块连 Neo4j 之前：npc_lab 会清库，不能是游戏用的
os.environ.pop("MEMORY_NEO4J_DATABASE", None)

import npc_lab  # noqa: E402  (sys.path)

WORLD, WHO = "lab_journey", "Ada"
FISH = {"goal": "Collect item", "target_entity": "kind:fish", "reason": "I haven't had fresh fish in months",
        "source": "llm"}


def _world() -> Any:
    from env_loader import load_project_env
    from neo4j import GraphDatabase

    load_project_env()
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    with GraphDatabase.driver(uri, auth=(os.getenv("NEO4J_USER", "neo4j"),
                                         os.getenv("NEO4J_PASSWORD", "password"))) as d:
        with d.session(database="system") as s:
            s.run(f"CREATE DATABASE `{LAB_DB}` IF NOT EXISTS WAIT").consume()
    from neo4j_world import Neo4jWorld

    world = Neo4jWorld.get_instance()
    if world.database != LAB_DB:
        raise SystemExit(f"refusing to run: connected to {world.database!r}, not {LAB_DB!r}")
    return world


def _build(world: Any) -> None:
    from director import build_from_blueprint

    build_from_blueprint(world, npc_lab.load_blueprint(WORLD, None), clear=True)


class Lab:
    def __init__(self, world: Any, *, llm: bool = False, voice: bool = False):
        from agent_profile import AgentProfile
        from game_loop import GameLoop

        _build(world)
        if not llm and not voice:  # 没事做就原地待着：规则模式平时会按性格随便找事（找人聊、捡东西），看不清长远目标
            import profile_planner

            profile_planner.profile_aware_pick_goal = lambda w, agent: {
                "goal": "Go to location", "target_entity": agent.location, "reason": "nothing to do"}
        self.world, self.shown, self.list = world, None, None  # shown：打印到哪一条（日志只留最近的，不能记下标）
        self.loop = GameLoop(world, verbose=False, plan_workers=1)
        self.loop.mode = "voice" if voice else "llm" if llm else "rules"
        self.loop.add_agent(AgentProfile.from_world(world, WHO), force_mock=not llm)
        if llm or voice:  # 别人按规则过日子（不花大模型的钱）：不然他们答应了的事没有人去办
            # 玩家的角色没人在玩：撤下场，不然大模型会替他编话
            world.run_query("MATCH (p:Person {is_player: true}) WHERE p.name <> $me DETACH DELETE p", me=WHO)
            world.run_query("MATCH (p:Person) WHERE p.name <> $me SET p.brain = 'routine'", me=WHO)
            for r in world.run_query("MATCH (p:Person) WHERE p.name <> $me RETURN p.name AS n ORDER BY n", me=WHO):
                self.loop.add_agent(AgentProfile.from_world(world, r["n"]))
        self.state = self.loop.get_agent_state(WHO)

    # ---------- 安排 ----------

    def wants_fish(self) -> None:
        """像大模型选了这个目标一样：记成她自己的念头，下次做决定就展开。"""
        import intents

        self.key = intents.ensure(self.world, WHO, FISH, now=self.loop.sim_time)
        self.say(f"{WHO} wants a fish")

    def order(self, goal: Dict[str, Any]) -> None:
        """眼下就去做这件（顶掉手上的）。"""
        from goal_feasibility import assess_goal

        res = assess_goal(self.world, WHO, goal, engines=self.loop.plan_engines)
        if not res.ok:
            raise SystemExit(f"can't {goal}: {res.reason}")
        self.loop._adopt_planned_goal(self.state, res, reason="lab")  # noqa: SLF001

    # ---------- 跑和看 ----------

    def say(self, text: str) -> None:
        from routine import format_clock

        print(f"[{format_clock(self.loop.sim_time)}] ## {text}")

    def at(self) -> str:
        return str(npc_lab.person(self.world, WHO).get("at") or "")

    def holds(self, kind: str) -> bool:
        return bool(self.world.run_query("MATCH (:Person {name: $n})-[:HAS_ITEM]->(i:Item {item_kind: $k}) "
                                         "RETURN i.name AS i LIMIT 1", n=WHO, k=kind))

    def show(self) -> None:
        import todos

        hist = self.state.history
        # 同一件事连着记会合成新的一条（game_loop._log）：找不到上次那条时，按时间接着打印，不从头再来
        since = (self.shown or {}).get("t", -1.0)
        new = next((i + 1 for i in range(len(hist) - 1, -1, -1) if hist[i] is self.shown),
                   next((i for i, e in enumerate(hist) if e.get("t", 0.0) > since), len(hist)))
        for e in hist[new:]:
            if e.get("kind") != "start":  # 每一步只留做完的那行
                npc_lab.show_entry(e, [], None)
        self.shown = hist[-1] if hist else None
        now = todos.lines(self.world, WHO)
        if now != self.list:
            self.list = now
            for line in now or ["(nothing)"]:
                print(f"            LIST  {line}")

    def run(self, hours: float, until: Callable[[], bool] = lambda: False) -> bool:
        from routine import DAY_LENGTH_SECONDS

        end = self.loop.sim_time + hours * DAY_LENGTH_SECONDS / 24.0
        while self.loop.sim_time < end:
            self.loop.tick(0.5, auto_plan=True)
            self.show()
            if until():
                return True
        return False


# ---------- 场景：返回 [(该发生的事, 发生了没有)] ----------

def trip(lab: Lab) -> List:
    lab.wants_fish()
    fish = lab.run(20, lambda: lab.holds("fish"))
    lab.run(1)
    return [("she caught a fish", fish), ("the goal is crossed off", lab.key not in _keys(lab))]


def interrupt(lab: Lab) -> List:
    lab.wants_fish()
    there = lab.run(10, lambda: lab.at() == "OldShed")
    lab.say("Bea calls her over to the well before she can touch the rod")
    lab.state.pending_action = None
    lab.order({"goal": "Go to location", "target_entity": "Well", "reason": "Bea called me over", "source": "todo"})
    well = lab.run(10, lambda: lab.at() == "Well")
    kept = lab.key in _keys(lab)
    fish = lab.run(24, lambda: lab.holds("fish"))
    return [("she got to the shed", there), ("she went to the well", well), ("the goal stayed on her list", kept),
            ("she went back and caught a fish", fish)]


def gone(lab: Lab) -> List:
    import intents

    lab.wants_fish()
    lab.run(10, lambda: lab.at() == "Hill")
    lab.say("someone takes the rod from the shed")
    lab.world.run_query("MATCH (i:Item {name: 'Rod'}) DETACH DELETE i")
    stuck = lab.run(12, lambda: any(i["key"] == lab.key for i in intents.load(lab.world, WHO)))
    lab.run(2)
    lab.say("she hears there is a rod in the tower")
    import knowledge

    knowledge.learn(lab.world, WHO, {"SpareRod": ("Tower", None)}, source="told")
    fish = lab.run(24, lambda: lab.holds("fish"))
    return [("she got stuck: the rod is gone", stuck), ("with the new clue she caught a fish", fish)]


def aside(lab: Lab) -> List:
    import intents
    import todos

    lab.wants_fish()
    lab.run(10, lambda: lab.at() == "Bridge")
    lab.say("she sets it aside")
    n = [todos.key(t) for t in todos.listed(todos.load(lab.world, WHO))].index(lab.key) + 1
    lab.loop._set_aside_todo(lab.state, {"args": [str(n)], "reason": "too far today"})  # noqa: SLF001
    lab.run(6)
    left_alone = not lab.holds("rod") and [i["key"] for i in intents.aside(lab.world, WHO)] == [lab.key]
    lab.say("she picks it up again")
    todos.take_back(lab.world, WHO, lab.key)
    fish = lab.run(24, lambda: lab.holds("fish"))
    return [("it stayed on the list, untouched", left_alone), ("picked up again, she caught a fish", fish)]


def ask(lab: Lab) -> List:
    """她只听说过瞭望塔，不知道哪里有鱼竿。认识三个人：Ann 跟鱼没关系；Finn 和退休的老渔夫
    Marta 手上都没有鱼竿，可他们懂鱼（知道的事说的是鱼）。
    Finn 看着最近，去了却不在；再去问 Marta，Marta 指她去瞭望塔。"""
    w = lab.world
    w.run_query("MATCH (i:Item {name: 'Rod'}) DETACH DELETE i")
    w.run_query("MATCH (:Person {name: $n})-[k:KNOWS]->(i:Item {name: 'Rod'}) DELETE k", n=WHO)
    import knowledge
    import leads

    for name, at, seen in (("Ann", "Mill", "Mill"), ("Finn", "Beach", "Lane"), ("Marta", "Meadow", "Meadow")):
        w.run_query("MATCH (l:Location {name: $l}) CREATE (p:Person {name: $n, hp: 100, "
                    "personality: 'calm', background: 'Lives nearby.'})-[:LOCATED_AT]->(l)", n=name, l=at)
        w.run_query("MATCH (a:Person {name: $me}) MATCH (p:Person {name: $n}) MERGE (a)-[s:LAST_SAW]->(p) "
                    "SET s.loc = $l, s.t = 0", me=WHO, n=name, l=seen)
    knowledge.add_fact(w, "FishAtDawn", "Fish bite best at dawn, when the water is still.", known_by=["Finn", "Marta"])
    knowledge.add_fact(w, "MillWheel", "The mill wheel sticks when it rains.", known_by=["Ann"])
    knowledge.know_places(w, "Marta", ["Tower"])
    leads._expect(w, "Marta", "Tower", "rod", "told", strength=1.0, conf=0.9, t=0, source="seen")  # noqa: SLF001
    leads.meet(w, WHO, ["Ann", "Finn", "Marta"])
    lab.wants_fish()
    rod = lab.run(30, lambda: lab.holds("rod"))
    talked = [str(e.get("text")) for e in lab.state.history]
    fish = lab.run(24, lambda: lab.holds("fish"))
    return [("Finn wasn't where she thought", any("Finn isn't here any more" in t for t in talked)),
            ("she never went to ask Ann", not any("Ann" in t for t in talked)),
            ("Marta pointed her to the tower", any("Marta told you: Tower" in t for t in talked)),
            ("she found the rod there", rod), ("she caught a fish", fish)]


def find(lab: Lab) -> List:
    """找的不是东西，是一个人：她有话跟 Finn 说，以为他在 Lane，去了不在。他在 Mill 干活，去那里找也不在；
    问 Marta，Marta 见过他在瞭望塔（她没听说过那地方），她就找过去了。"""
    w = lab.world
    import intents
    import leads

    w.run_query("MATCH (l:Location {name: 'Mill'}) CREATE (p:Person {name: 'Finn', hp: 100, personality: 'calm'})"
                "-[:LOCATED_AT]->(l) CREATE (p)-[:WORKS_AT]->(l)")
    w.run_query("MATCH (l:Location {name: 'Meadow'}) CREATE (p:Person {name: 'Marta', hp: 100, "
                "personality: 'calm'})-[:LOCATED_AT]->(l)")
    for me, name, seen in ((WHO, "Finn", "Lane"), (WHO, "Marta", "Meadow"), ("Marta", "Finn", "Tower")):
        w.run_query("MATCH (a:Person {name: $me}) MATCH (p:Person {name: $n}) MERGE (a)-[s:LAST_SAW]->(p) "
                    "SET s.loc = $l, s.t = 0", me=me, n=name, l=seen)
    leads.meet(w, WHO, ["Finn", "Marta"])
    w.run_query("MATCH (:Person {name: 'Finn'})-[r:LOCATED_AT]->() MATCH (p:Person {name: 'Finn'}) "
                "MATCH (l:Location {name: 'Tower'}) DELETE r CREATE (p)-[:LOCATED_AT]->(l)")
    goal = {"goal": "Gain information", "target_entity": "Finn", "topic": "the mill wheel is stuck", "source": "llm",
            "reason": "someone has to tell Finn"}
    intents.ensure(w, WHO, goal, now=lab.loop.sim_time)
    lab.say(f"{WHO} has something to tell Finn")
    met = lab.run(30, lambda: any(a == "talk" or "Finn" in str(e.get("text")) and lab.at() == "Tower"
                                  for e in lab.state.history[-3:] for a in [e.get("action")]) and lab.at() == "Tower")
    said = [str(e.get("text")) for e in lab.state.history]
    return [("he wasn't where she thought", any("isn't here any more" in t for t in said)),
            ("she tried the mill, where he works", any("Mill" in t for t in said)),
            ("Marta told her where he was", any("Finn was last seen at Tower" in t for t in said)),
            ("she found him at the tower", met)]


def _keys(lab: Lab) -> List[str]:
    import todos

    return [todos.key(t) for t in todos.load(lab.world, WHO)]


SCENES = {"trip": trip, "interrupt": interrupt, "gone": gone, "aside": aside, "ask": ask, "find": find}


def main() -> int:
    logging.disable(logging.WARNING)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scene", nargs="?", choices=[*SCENES, "free", "all"], default="all")
    ap.add_argument("--llm", action="store_true", help="LLM decisions (scene 'free')")
    ap.add_argument("--hours", type=float, default=12.0, help="game hours for scene 'free'")
    ap.add_argument("--build", action="store_true", help="only build the world in the lab database")
    args = ap.parse_args()
    world = _world()
    if args.build:
        _build(world)
        print(f"{WORLD} is ready in database {LAB_DB}")
        return 0
    if args.scene == "free":
        Lab(world, llm=args.llm).run(args.hours)
        return 0
    results = []
    for name in SCENES if args.scene == "all" else [args.scene]:
        print(f"\n===== {name} =====")
        results += [(name, what, ok) for what, ok in SCENES[name](Lab(world))]
    print("\n===== result =====")
    for name, what, ok in results:
        print(f"  {'OK  ' if ok else 'FAIL'} {name}: {what}")
    return 0 if all(ok for *_, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
