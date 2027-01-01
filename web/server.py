"""
AITown3 playable client web server

Start:
    python AITown3/web/server.py --host 127.0.0.1 --port 8765

Open in browser:
    http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# path bootstrap
_WEB_DIR = Path(__file__).resolve().parent
_AITOWN3 = _WEB_DIR.parent
if str(_AITOWN3) not in sys.path:
    sys.path.insert(0, str(_AITOWN3))
for sub in ("neo4j", "actions", "planner", "agent", "utility", "memory", "test", "web"):
    p = str(_AITOWN3 / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from neo4j_world import Neo4jWorld  # noqa: E402
from graph_api import fetch_graph, inspect_entity, list_entity_names  # noqa: E402
from character_actions import list_characters, get_character_actions  # noqa: E402
from play_api import get_play_state, get_player, list_locations_graph  # noqa: E402
from character_profile import get_character_profile, get_character_dossier  # noqa: E402
from character_plans import (  # noqa: E402
    get_plan_manager,
    list_goal_terms,
    get_goal_target_options,
)
from llm_service import get_llm_status, get_character_memories, clear_character_memories, clear_all_memories  # noqa: E402
from content import get_content  # noqa: E402
from registry import get_registry  # noqa: E402
from world_simulator import get_world_simulator  # noqa: E402
from state_stream import StateHub  # noqa: E402

_STATIC = _WEB_DIR / "static"

app = FastAPI(title="AITown3 Play", version="2.0.0")
app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")

_world: Optional[Neo4jWorld] = None


_world_init_lock = threading.Lock()


def get_world() -> Neo4jWorld:
    global _world
    if _world is None:
        with _world_init_lock:
            if _world is None:
                Neo4jWorld._instance = None  # type: ignore[attr-defined]
                world = Neo4jWorld.get_instance()
                _ensure_default_world(world)
                _world = world
    return _world


def _ensure_default_world(world: Neo4jWorld) -> None:
    """数据库是空的（第一次启动 / 被清空过）就建主世界，打开就能玩；已有世界不动。"""
    if world.run_query("MATCH (l:Location) RETURN l.name AS n LIMIT 1"):
        from content import use_packs, world_packs

        use_packs(world_packs(world))  # 接着跑已有的世界：用它建时的内容包
        return
    from director import build_from_blueprint, default_world_id, load_world

    wid = default_world_id()
    print(f"Empty world database: loading the main world '{wid}'...")
    build_from_blueprint(world, load_world(wid), clear=True)
    try:
        clear_all_memories()  # 旧世界留下的 NPC 记忆不属于这个世界
    except Exception:
        pass


class ExecuteActionRequest(BaseModel):
    action: str
    params: Dict[str, str] = Field(default_factory=dict)
    message: str = ""  # Player dialogue line for talk actions
    # Earlier lines of the same chat (player typing in the dialogue box), oldest first
    history: List[Dict[str, str]] = Field(default_factory=list)


class LangRequest(BaseModel):
    lang: str = "en"


class ChatEndRequest(BaseModel):
    player: str
    npc: str


class SetPlanRequest(BaseModel):
    goal: str = ""
    target_entity: Optional[str] = None
    reason: str = ""
    auto: bool = False
    use_llm: bool = False
    force_mock: bool = False


class DecideRequest(BaseModel):
    plan: bool = True
    force_mock: bool = False
    parent_goal: str = "explore the town and survive"


class TurnRequest(BaseModel):
    characters: Optional[List[str]] = None
    auto_plan: bool = False
    use_llm: bool = False
    force_mock: bool = False
    include_player: bool = False


class SimulationStartRequest(BaseModel):
    # Real-time interval between ticks; default is high-frequency continuous simulation
    interval_seconds: float = Field(default=0.25, ge=0.1, le=120.0)
    # Simulation seconds advanced per tick; default matches interval (1:1)
    sim_dt: Optional[float] = Field(default=None, ge=0.05, le=10.0)
    use_llm: bool = False
    force_mock: bool = False
    # Who decides for the NPCs: "rules" | "voice" (the LLM sets the big goals and does the talking, rules take the steps).
    # "llm" is an old name for "voice". Left out: use_llm picks voice or rules.
    mode: str = ""
    include_player: bool = False
    # Simulate only these characters; None/empty = all (player still gated by include_player)
    characters: Optional[List[str]] = None


class TimeAdvanceRequest(BaseModel):
    hours: float = Field(default=1.0, gt=0.0, le=48.0)


class DirectorPlanRequest(BaseModel):
    prompt: str = Field(
        default="A missing castle key mystery in a small town with rumors and secrets.",
        min_length=1,
    )
    force_mock: bool = False
    template_id: Optional[str] = None
    # Optional partial blueprint from the user; AI completes it
    draft: Optional[Dict[str, Any]] = None
    # 手动配置的地图（maps/ 或 worlds/ 的 id，或 "current"）；不填 = 当前地图
    map_id: Optional[str] = None


class DirectorBuildRequest(BaseModel):
    prompt: str = Field(
        default="A missing castle key mystery in a small town with rumors and secrets.",
        min_length=1,
    )
    clear: bool = True
    force_mock: bool = False
    template_id: Optional[str] = None
    blueprint: Optional[Dict[str, Any]] = None
    draft: Optional[Dict[str, Any]] = None
    map_id: Optional[str] = None


_sim_task: Optional[asyncio.Task] = None
_sim_lock = asyncio.Lock()
_sim_running = False
_sim_interval = 0.25
_sim_dt = 0.25
_sim_use_llm = False
_sim_force_mock = False
_sim_include_player = False
_sim_characters: Optional[List[str]] = None
_sim_started_at: Optional[str] = None
_sim_last_result: Optional[Dict[str, Any]] = None
# Simulation ticks may overlap with dialogue/planning; too few workers can block move completion
_executor = ThreadPoolExecutor(max_workers=4)
# 一拍模拟和存档 / 读档互斥：存档不会拍到半拍的状态，读档时不会有一拍在跑
_tick_lock = threading.Lock()
# 模拟运行时每隔这么多真实秒自动存一次（0 = 不自动存）
AUTOSAVE_SECONDS = float(os.environ.get("AITOWN3_AUTOSAVE_SECONDS", "120"))


def _build_stream_state() -> Dict[str, Any]:
    world = get_world()
    with world.read_cache():
        state = get_play_state(world)
    sim = state.setdefault("simulation", {})
    sim.update({
        "running": _sim_running,
        "interval_seconds": _sim_interval,
        "sim_dt": _sim_dt,
        "use_llm": _sim_use_llm,
    })
    return state


_state_hub = StateHub(_build_stream_state, _executor)


class _PushOnWrite:
    """任何非 GET 请求结束后都推一次最新 play state（动作、加载世界、跳时间……）。"""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        finally:
            _state_hub.mark_dirty()


app.add_middleware(_PushOnWrite)

from quest_api import make_router as _questline_router  # noqa: E402

app.include_router(_questline_router(get_world))

from rpg_api import make_router as _rpg_router  # noqa: E402


def _note_player_action(me: str, action: str, target: str) -> None:
    """玩家足迹（quest.trail）：任务线的 start.pattern 靠它认出「玩家做了什么」。"""
    try:
        from quest.trail import note

        note(me, "do", action, at=get_world_simulator().sim_time, target=target)
    except Exception:  # noqa: BLE001
        pass


def _player_consequences(world, action: str, params: Dict[str, str], message: str) -> str:
    """玩家做完任何动作：按内容包规则结算后果（relations.consequences），规则要告诉玩家的话接在后面。"""
    try:
        from llm_service import get_web_memory
        from relations import consequences
        from rulebook import use_memory

        use_memory(get_web_memory())  # 规则的 remember 效果写进 NPC 的记忆
        actor = next(iter(params.values()), "")
        out = consequences(world, actor, action, params, at=get_world_simulator().sim_time) or {}
        loop = getattr(get_world_simulator(), "_game_loop", None)
        if loop is not None:
            loop._record_announcements(out)  # noqa: SLF001  规则发的新闻
        for note in out.get("notes") or []:
            message = f"{message} — {note}"
    except Exception as e:  # noqa: BLE001
        print(f"[WARN] consequences of {action}: {e}")
    return message


def _after_player_action(world, me: str, action: str, params: Dict[str, str]) -> None:
    """玩家做完采集 / 制造 / 交易：关系系统在这里记一笔（见 relations.py），任务线足迹也记一笔。"""
    _note_player_action(me, action, params.get("i") or params.get("node") or "")
    try:
        from relations import after_action

        after_action(world, me, action, params, at=get_world_simulator().sim_time)
    except ImportError:
        pass


def _commission_consequences(world, me: str, action: str, params: Dict[str, str]) -> str:
    """委托面板里做的事：和直接做那个动作一样结算（足迹、规则的后果）。返回规则要告诉玩家的话。"""
    _note_player_action(me, action, params.get("i") or params.get("with") or "")
    return _player_consequences(world, action, params, "").removeprefix(" — ")


app.include_router(_rpg_router(get_world, after_action=_after_player_action, consequences=_commission_consequences))


@app.get("/api/stream")
async def api_stream():
    """Server-Sent Events：每次世界变化推送完整 play state（event: state）。"""
    return StreamingResponse(
        _state_hub.events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/")
def index():
    return FileResponse(_STATIC / "index.html")


@app.get("/inspect")
def llm_inspect_page():
    return FileResponse(_STATIC / "inspect.html")


@app.get("/api/llm/traces")
def api_llm_traces(limit: int = 40, kind: Optional[str] = None):
    from llm_trace import list_llm_traces

    return {"traces": list_llm_traces(limit=limit, kind=kind)}


@app.get("/api/llm/traces/latest")
def api_llm_trace_latest(kind: Optional[str] = None):
    from llm_trace import latest_llm_trace

    t = latest_llm_trace(kind=kind)
    if not t:
        raise HTTPException(status_code=404, detail="no traces")
    return t


@app.get("/api/llm/traces/{trace_id}")
def api_llm_trace_detail(trace_id: str):
    from llm_trace import get_llm_trace

    t = get_llm_trace(trace_id)
    if not t:
        raise HTTPException(status_code=404, detail=f"trace not found: {trace_id}")
    return t


@app.delete("/api/llm/traces")
def api_llm_traces_clear():
    from llm_trace import clear_llm_traces

    return {"cleared": clear_llm_traces()}


@app.get("/api/health")
def health():
    try:
        world = get_world()
        world.run_query("RETURN 1 AS ok")
        return {"ok": True, "uri": world.uri}
    except Exception as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@app.get("/api/graph")
def api_graph(limit: int = 800):
    try:
        return fetch_graph(get_world(), limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/entities")
def api_entities():
    try:
        return list_entity_names(get_world())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/inspect/{label}/{name}")
def api_inspect(label: str, name: str):
    try:
        data = inspect_entity(get_world(), label, name)
        if not data.get("found"):
            raise HTTPException(status_code=404, detail="Entity not found")
        return data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/player")
def api_player():
    """Current player character summary."""
    try:
        player = get_player(get_world())
        if player is None:
            raise HTTPException(status_code=404, detail="No player character in the current world")
        return {"player": player}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


class PlayerPositionRequest(BaseModel):
    x: int
    y: int


@app.post("/api/player/position")
def api_player_position(req: PlayerPositionRequest):
    """无缝世界：客户端汇报玩家站在哪个世界格子；跨进别的区域时更新所在区域。"""
    from spatial import move_person_freely

    world = get_world()
    player = get_player(world)
    if player is None:
        raise HTTPException(status_code=404, detail="No player character in the current world")
    result = move_person_freely(world, player["name"], (req.x, req.y))
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "bad position")
    return result


class FactionJoinRequest(BaseModel):
    via: Optional[str] = None  # 向哪位在场成员开口；不填则自动找


def _group_event(event: str, faction: str, *args):
    """玩家对某群体做的事（入会、退出）：交给内容包规则 after(event(...))，返回规则的 report。"""
    import sys as _sys
    agent_path = str(_AITOWN3 / "agent")
    if agent_path not in _sys.path:
        _sys.path.insert(0, agent_path)
    from llm_service import get_web_memory
    from rulebook import happen, use_memory

    world = get_world()
    player = get_player(world)
    if player is None:
        raise HTTPException(status_code=404, detail="No player character in the current world")
    use_memory(get_web_memory())
    out = happen(world, event, player["name"], faction, *args)
    out.setdefault("faction", faction)
    out.setdefault("notes", [])
    return out


@app.get("/api/factions")
def api_factions():
    """群体总览（客户端 Factions 面板）：每个群体的成员、地盘、关系、近况，以及玩家的身份 / 声望 / 能不能加入。"""
    try:
        import sys as _sys
        agent_path = str(_AITOWN3 / "agent")
        if agent_path not in _sys.path:
            _sys.path.insert(0, agent_path)
        from group_views import cards, chronicle

        world = get_world()
        player = get_player(world)
        name = player["name"] if player else ""
        return {"player": name, "factions": cards(world, name), "chronicle": chronicle(world, 8)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/circles")
def api_circles():
    """调试：眼下看得出哪些圈子、各自的事、谁跟谁最熟（agent/circles.py）。"""
    try:
        import circles

        return circles.view(get_world(), float(get_world_simulator().sim_time))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/relations")
def api_relations():
    """客户端 Relations 面板：每个和玩家打过交道的人对玩家的档案卡（最近来往的在前）。"""
    try:
        import sys as _sys
        agent_path = str(_AITOWN3 / "agent")
        if agent_path not in _sys.path:
            _sys.path.insert(0, agent_path)
        import dossier

        world = get_world()
        player = get_player(world)
        name = player["name"] if player else ""
        rows = world.run_query(
            """
            MATCH (o:Person)-[r:REGARD]->(:Person {name: $p})
            WHERE coalesce(o.dead, false) = false
            RETURN o.name AS o ORDER BY coalesce(r.last_at, 0) DESC
            """,
            p=name,
        ) if name else []
        people = []
        for r in rows or []:
            c = dossier.card(world, str(r["o"]), name)
            if c:
                people.append({**c, "who": str(r["o"])})  # 列表里是「谁」对你，不是关于谁
        return {"player": name, "people": people, "cards": _person_cards(world, name)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/quests")
def api_quests():
    """客户端 Quests 面板：玩家和别人谈成的约定 / 委托，一步一步（done / current / waiting）。"""
    try:
        import sys as _sys
        agent_path = str(_AITOWN3 / "agent")
        if agent_path not in _sys.path:
            _sys.path.insert(0, agent_path)
        import quests

        world = get_world()
        player = get_player(world)
        name = player["name"] if player else ""
        return {"player": name, "quests": quests.for_player(world, name)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


def _person_cards(world, player: str) -> list:
    """Everyone alive but the player, for the Relations cards: who they are, and who you are to them."""
    import dossier

    rows = world.run_query(
        """
        MATCH (o:Person)
        WHERE coalesce(o.dead, false) = false AND o.name <> $p
        OPTIONAL MATCH (o)-[r:REGARD]->(:Person {name: $p})
        OPTIONAL MATCH (o)-[:LOCATED_AT]->(l)
        RETURN o.name AS name, coalesce(o.work, o.occupation, '') AS work, coalesce(o.mood, '') AS mood,
               coalesce(o.trader, false) AS trader, coalesce(l.name, '') AS at,
               coalesce(r.last_at, 0) AS last
        ORDER BY last DESC, name
        """,
        p=player,
    ) or []
    cards = []
    for r in rows:
        who = str(r["name"])
        to_you = dossier.card(world, who, player) if player else {}
        cards.append({
            "name": who,
            "work": str(r.get("work") or ""),
            "mood": str(r.get("mood") or ""),
            "trader": bool(r.get("trader")),
            "at": str(r.get("at") or ""),
            "to_you": to_you or None,
        })
    return cards


@app.get("/api/relations/{name}")
def api_relations_of(name: str):
    """How one person sees everyone they have dealt with (their dossier cards), most recent first."""
    try:
        import sys as _sys
        agent_path = str(_AITOWN3 / "agent")
        if agent_path not in _sys.path:
            _sys.path.insert(0, agent_path)
        import dossier

        world = get_world()
        player = get_player(world)
        player_name = player["name"] if player else ""
        rows = world.run_query(
            """
            MATCH (:Person {name: $n})-[r:REGARD]->(o:Person)
            RETURN o.name AS o, coalesce(o.dead, false) AS dead ORDER BY coalesce(r.last_at, 0) DESC
            """,
            n=name,
        ) or []
        views = []
        for r in rows:
            other = str(r["o"])
            c = dossier.card(world, name, other)
            if c:
                views.append({**c, "who": other, "is_player": other == player_name, "dead": bool(r.get("dead"))})
        return {"name": name, "views": views}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/factions/{name}/join")
def api_faction_join(name: str, req: FactionJoinRequest):
    """玩家向在场成员申请加入群体：joined | trial_started | refused。"""
    try:
        return _group_event("ask_to_join", name, (req.via or "").strip())
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/factions/{name}/leave")
def api_faction_leave(name: str):
    try:
        return _group_event("leave_group", name)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/factions/tick")
def api_faction_tick(ticks: int = 1):
    """立刻推进群体历史若干轮（每轮 = 规则的 group_tick_hours 游戏小时），不等游戏时钟。"""
    try:
        import sys as _sys
        agent_path = str(_AITOWN3 / "agent")
        if agent_path not in _sys.path:
            _sys.path.insert(0, agent_path)
        from group_views import chronicle
        from llm_service import get_web_memory
        from rulebook import ask, factions_evolve, tick, use_memory

        world = get_world()
        if not factions_evolve():
            return {"ok": False, "message": "Factions are stopped (AITOWN3_FACTIONS=1 lets them evolve).",
                    "events": [], "chronicle": chronicle(world, 12)}
        use_memory(get_web_memory())
        period = float((ask(world, "P", "group_period(P)") or [75.0])[0])
        now = float(get_world_simulator().sim_time)
        events: List[Dict[str, Any]] = []
        for i in range(max(1, min(20, int(ticks)))):
            events += tick(world, now + period * i, now + period * (i + 1)).get("events") or []
        return {"ok": True, "events": events, "chronicle": chronicle(world, 12)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/play/state")
def api_play_state():
    """Fetch full play state (player, scene, actions, map) in one call."""
    try:
        return get_play_state(get_world())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/locations")
def api_locations():
    """All locations and adjacency edges for room map layout."""
    try:
        return list_locations_graph(get_world())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/characters")
def api_characters():
    try:
        return {"characters": list_characters(get_world())}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/characters/{name}/profile")
def api_character_profile(name: str):
    try:
        data = get_character_profile(get_world(), name)
        if not data.get("found"):
            raise HTTPException(status_code=404, detail="Character not found")
        return data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/characters/{name}/dossier")
def api_character_dossier(name: str, memory_limit: int = 40):
    """Character overview: status, profile, current plan, memory log."""
    try:
        data = get_character_dossier(
            get_world(),
            name.strip(),
            memory_limit=max(1, min(memory_limit, 100)),
        )
        if not data.get("found"):
            raise HTTPException(status_code=404, detail="Character not found")
        return data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/characters/{name}/actions")
def api_character_actions(name: str):
    try:
        data = get_character_actions(get_world(), name)
        if not data.get("found"):
            raise HTTPException(status_code=404, detail=f"Character not found: {name}")
        return data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/actions")
def api_actions():
    reg = get_registry()
    out = []
    for action in reg.all():
        out.append(
            {
                "name": action.name,
                "description": action.description,
                "category": action.category,
                "parameters": [
                    {"name": p.name, "type": p.type} for p in action.parameters
                ],
            }
        )
    return {"actions": out}


class WatchRequest(BaseModel):
    name: str = ""


@app.post("/api/player/watch")
def player_watch(req: WatchRequest):
    """调试：镜头跟着这个人（"" = 回到主角）。离主角再远，他附近也照常模拟（agent/lod.py）。"""
    from lod import watch

    watch(req.name)
    return {"ok": True, "name": req.name}


class InvisibleRequest(BaseModel):
    on: bool


@app.post("/api/player/invisible")
def player_invisible(req: InvisibleRequest):
    """调试开关：主角隐身，NPC 当他不存在（agent/stealth.py）。"""
    from stealth import set_invisible

    world = get_world()
    name = _player_name(world)
    with _tick_lock:  # 别在一拍中间换
        set_invisible(world, name, req.on)
        loop = get_world_simulator()._game_loop  # noqa: SLF001
        if req.on and loop is not None:
            loop.lose_sight(name)
    return {"ok": True, "name": name, "invisible": req.on,
            "message": "You are invisible: NPCs ignore you." if req.on else "NPCs can see you again."}


@app.post("/api/player/chat_start")
def player_chat_start(req: ChatEndRequest):
    """玩家打开了（或还开着）和 NPC 的对话框：NPC 站着等，世界停表（客户端开着框时隔一会儿再报一次）。"""
    from stealth import hidden

    if req.player in hidden(get_world()):
        return {"ok": False}
    get_world_simulator().chat(req.npc, req.player)
    return {"ok": True}


@app.get("/api/player/chat_log")
def player_chat_log(player: str, npc: str):
    """玩家和 NPC 之前聊过的话（一段一段，旧的在前）：聊天框打开时拉下来，可以往回翻。"""
    return {"conversations": get_world_simulator().chat_log(player, npc)}


@app.post("/api/player/chat_end")
def player_chat_end(req: ChatEndRequest):
    """玩家关掉了和 NPC 的对话框：NPC 不用再等了。"""
    get_world_simulator().chat(req.npc, req.player, ended=True)
    return {"ok": True}


@app.post("/api/actions/execute")
async def api_execute(req: ExecuteActionRequest):
    reg = get_registry()
    action = reg.get(req.action)
    if action is None:
        raise HTTPException(status_code=400, detail=f"Unknown action: {req.action}")

    kwargs = {}
    for p in action.parameters:
        if p.name not in req.params or not req.params[p.name].strip():
            raise HTTPException(
                status_code=400,
                detail=f"Missing parameter: {p.name} ({p.type})",
            )
        kwargs[p.name] = req.params[p.name].strip()

    try:
        world = get_world()
        capability = get_content().capability_of(req.action)
        if capability == "converse":
            from stealth import hidden

            who = list(kwargs.values())[:2]
            if who and who[0] in hidden(world):
                return {"success": False, "message": f"You are invisible: {who[-1]} doesn't notice you.",
                        "action": req.action, "params": kwargs, "reading": None, "dialogue": None,
                        "interaction": None, "faction_changes": []}
        ok, reason = reg.execute(world, req.action, **kwargs)
        dialogue = None
        if ok:
            reason = _player_consequences(world, req.action, kwargs, reason)
        # 按能力签名的参数位置取值（内容包可自由命名参数）
        positional = [kwargs.get(p.name, "") for p in reg.get(req.action).parameters] if ok else []
        if ok and positional:
            _note_player_action(positional[0], req.action, positional[1] if len(positional) > 1 else "")
        if ok and capability == "converse":
            try:
                import sys as _sys
                agent_path = str(_AITOWN3 / "agent")
                if agent_path not in _sys.path:
                    _sys.path.insert(0, agent_path)
                from dialogue_service import handle_talk_dialogue
                from llm_service import get_web_memory

                a, b, loc = positional[:3]
                mem = get_web_memory()
                msg = (req.message or "").strip()
                # 玩家在聊：对方站着等，别聊到一半走掉
                get_world_simulator().chat(b, a)
                import decision_mode as dm

                # 规则 + 大模型说话：怎么答归规则，听懂、查工具、说出来归大模型。别的档照旧（有模型就自由聊）
                talk = dm.talk_style(dm.VOICE) if _sim_mode() == dm.VOICE else ""

                def _talk():
                    return handle_talk_dialogue(
                        world, a, b, loc,
                        memory=mem,
                        force_mock=False,
                        talk=talk,
                        player_message=msg,
                        history=list(req.history or []),
                        # 开了工具的 NPC（npc_tools）能查自己的日志、把东西递给你
                        loop=get_world_simulator()._game_loop,  # noqa: SLF001
                    )

                # Run dialogue LLM in thread pool to avoid blocking the event loop / connection pool
                loop = asyncio.get_running_loop()
                dialogue = await loop.run_in_executor(_executor, _talk)
                # 玩家自己说的那句也放进去：先玩家头上冒，再是 NPC 的回话
                lines_out = list(dialogue.get("lines") or [])
                # 对话服务已经把玩家这句放在最前面了；没放才补上（免得同一句冒两次泡）
                already = bool(lines_out) and lines_out[0].get("speaker") == a and (lines_out[0].get("text") or "").strip() == msg
                said = ([{"speaker": a, "text": msg}] if msg and not already else []) + lines_out
                get_world_simulator().record_conversation(world, a, b, loc, said)
                # 聊完 NPC 要想想要不要照你说的做（带上前面几句，知道在聊什么）
                get_world_simulator().heard(b, a, list(req.history or [])[-4:] + said, str(dialogue.get("no_deal") or ""))
                given = [g for g in dialogue.get("given") or [] if g.get("to") == a]
                if given:
                    reason = f"{reason} ({b} gave you {', '.join(str(g.get('item')) for g in given)})"
                # 内容包的 talk 动作（do_<名字>）里牵涉到你的，也说一声
                did = [str(d.get("result") or d.get("action")) for d in dialogue.get("done") or []
                       if d.get("action") != "give" and a in (d.get("args") or {}).values()]
                if did:
                    reason = f"{reason} ({'; '.join(did)})"
            except Exception as e:
                dialogue = {
                    "summary": "dialogue failed",
                    "lines": [],
                    "error": str(e),
                }
        elif ok and capability == "give":
            # 送礼带来的信任见 content/base/rules/ownership.pl（已在 _player_consequences 里结算）
            try:
                import sys as _sys
                agent_path = str(_AITOWN3 / "agent")
                if agent_path not in _sys.path:
                    _sys.path.insert(0, agent_path)
                giver, _item, receiver = positional[:3]
                # 交的是他委托要的东西：完成委托、他付酬劳
                from job_board import on_give

                done = on_give(world, giver, receiver, _item, at=get_world_simulator().sim_time)
                if done:
                    reason = f"{reason}. {done}"
            except Exception:
                pass
            try:
                from inner_life import settle_favors
                from llm_service import get_web_memory

                settled = settle_favors(world, memory=get_web_memory(), brought_by=giver)
                if settled:
                    reason = f"{reason} (favor kept: {'; '.join(settled)})"
            except Exception:
                pass
        faction_changes: List[str] = []  # 群体、经济的后果都是规则的 note，已由 _player_consequences 接进 message
        interaction = None
        if ok and req.action == "interact":
            try:
                import sys as _sys
                agent_path = str(_AITOWN3 / "agent")
                if agent_path not in _sys.path:
                    _sys.path.insert(0, agent_path)
                from item_interact import take_last_interact_result

                interaction = take_last_interact_result()
                if interaction and interaction.get("narrative"):
                    reason = interaction["narrative"]
            except Exception as e:
                interaction = {"ok": False, "error": str(e)}
        reading = None
        if ok and req.action == "read" and len(positional) > 1:
            from knowledge import writings

            text = writings(world, positional[0], [positional[1]]).get(positional[1], {}).get("writing")
            if text:
                reading = {"item": positional[1], "text": text}
        return {
            "success": ok,
            "message": reason,
            "action": req.action,
            "params": kwargs,
            "reading": reading,  # 读了一样东西：上面写着什么
            "dialogue": dialogue,
            "interaction": interaction,
            "faction_changes": faction_changes,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/items/{name}/interact/options")
async def api_interact_options(
    name: str, actor: Optional[str] = None, refresh: bool = False
):
    """Discover/refresh temporary Actions (Cypher) on an item."""
    try:
        import sys as _sys
        agent_path = str(_AITOWN3 / "agent")
        if agent_path not in _sys.path:
            _sys.path.insert(0, agent_path)
        from item_interact import generate_interaction_options
        from llm_service import get_web_memory

        world = get_world()
        chars = list_characters(world)
        who = (actor or "").strip()
        if not who:
            player = next((c["name"] for c in chars if c.get("is_player")), None)
            who = player or (chars[0]["name"] if chars else "")
        if not who:
            raise HTTPException(status_code=400, detail="actor required")

        def _gen():
            return generate_interaction_options(
                world,
                who,
                name,
                force_mock=False,
                memory=get_web_memory(),
                refresh=refresh,
            )

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, _gen)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/goals")
def api_goals():
    return {"goals": list_goal_terms()}


@app.get("/api/llm/status")
def api_llm_status(refresh: bool = False):
    try:
        return get_llm_status(refresh=refresh)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/plans")
def api_all_plans():
    try:
        mgr = get_plan_manager()
        return {"turn": mgr.turn_count, "plans": mgr.list_states(get_world())}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/characters/{name}/memories")
def api_character_memories(name: str, limit: int = 50, query: Optional[str] = None):
    try:
        chars = {c["name"] for c in list_characters(get_world())}
        if name not in chars:
            raise HTTPException(status_code=404, detail=f"Character not found: {name}")
        return get_character_memories(name, limit=limit, query=query)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


class BrainRequest(BaseModel):
    brain: str  # llm | routine
    # 工具调用（agent/npc_tools.py）：on | off | talk | decide；不给就不改（默认看 AITOWN3_NPC_TOOLS，它默认 on）
    tools: Optional[str] = None


@app.post("/api/characters/{name}/brain")
def api_character_brain(name: str, req: BrainRequest):
    """切换一个人是用大模型做决策（llm），还是只照日程行动的背景 NPC（routine）。"""
    from game_loop import normalize_brain

    world = get_world()
    if name not in {c["name"] for c in list_characters(world)}:
        raise HTTPException(status_code=404, detail=f"Character not found: {name}")
    brain = normalize_brain(req.brain)
    world.run_query("MATCH (p:Person {name: $n}) SET p.brain = $b", n=name, b=brain)
    what = "thinks with the LLM" if brain == "llm" else "follows the daily routine only"
    out = {"ok": True, "name": name, "brain": brain, "message": f"{name} now {what}."}
    if req.tools is not None:
        tools = req.tools.strip().lower() or "off"
        world.run_query("MATCH (p:Person {name: $n}) SET p.tools = $t", n=name, t=tools)
        out["tools"] = tools
        out["message"] += f" Tools: {tools}."
    return out


@app.get("/api/characters/{name}/mind")
def api_character_mind(name: str, query: str = "", kind: str = "", limit: int = 80):
    """NPC 选项卡「记忆 / 知道的事」：记忆（按类型筛 / 按意思搜）+ 事实、地点、矛盾、信任。"""
    from mind_view import mind_view
    from llm_service import get_web_memory

    world = get_world()
    if name not in {c["name"] for c in list_characters(world)}:
        raise HTTPException(status_code=404, detail=f"Character not found: {name}")
    return mind_view(world, get_web_memory(), name, query=query, kind=kind, limit=limit,
                     loop=get_world_simulator()._game_loop)


@app.delete("/api/characters/{name}/memories")
def api_clear_character_memories(name: str):
    """Clear the specified character's memories."""
    try:
        result = clear_character_memories(name.strip())
        if not result.get("ok"):
            raise HTTPException(status_code=503, detail=result.get("message", "Memory unavailable"))
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/memories/clear")
def api_clear_all_memories():
    """Clear all NPC memories."""
    try:
        result = clear_all_memories()
        if not result.get("ok"):
            raise HTTPException(status_code=503, detail=result.get("message", "Memory unavailable"))
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/characters/{name}/plan")
def api_get_plan(name: str):
    try:
        world = get_world()
        mgr = get_plan_manager()
        state = mgr.get_state(name, world)
        if state is None:
            return mgr.ensure_character(name, world).to_dict()
        return state.to_dict()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.get("/api/characters/{name}/history")
def api_character_history(name: str, limit: int = 60):
    """Behaviour log: decisions (with reasons / triggers), actions and results."""
    return get_world_simulator().history(name, limit=limit)


@app.get("/api/characters/{name}/plan/targets")
def api_plan_targets(name: str, goal: str):
    try:
        world = get_world()
        if name not in world.list_entities("Person"):
            raise HTTPException(status_code=404, detail=f"Character not found: {name}")
        return get_goal_target_options(world, name, goal)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/characters/{name}/plan")
def api_set_plan(name: str, req: SetPlanRequest):
    try:
        world = get_world()
        if name not in world.list_entities("Person"):
            raise HTTPException(status_code=404, detail=f"Character not found: {name}")
        mgr = get_plan_manager()
        if req.auto:
            return mgr.auto_plan(
                world,
                name,
                use_llm=req.use_llm,
                force_mock=req.force_mock,
            )
        if not req.goal.strip():
            raise HTTPException(status_code=400, detail="Specify goal, or set auto=true")
        return mgr.set_goal_and_plan(
            world,
            name,
            req.goal.strip(),
            req.target_entity.strip() if req.target_entity else None,
            reason=req.reason,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/characters/{name}/decide")
def api_decide(name: str, req: DecideRequest):
    try:
        world = get_world()
        if name not in world.list_entities("Person"):
            raise HTTPException(status_code=404, detail=f"Character not found: {name}")
        mgr = get_plan_manager()
        if req.plan:
            return mgr.llm_decide_and_plan(
                world,
                name,
                force_mock=req.force_mock,
                parent_goal=req.parent_goal,
            )
        return mgr.llm_decide(
            world,
            name,
            force_mock=req.force_mock,
            parent_goal=req.parent_goal,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.delete("/api/characters/{name}/plan")
def api_clear_plan(name: str):
    try:
        mgr = get_plan_manager()
        return mgr.clear_plan(name)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/turn")
def api_turn(req: TurnRequest):
    try:
        mgr = get_plan_manager()
        return mgr.run_turn(
            get_world(),
            characters=req.characters,
            auto_plan=req.auto_plan,
            use_llm=req.use_llm,
            force_mock=req.force_mock,
            include_player=req.include_player,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


# 卡顿（存档、慢 tick）之后单拍最多推进这么多模拟秒，避免一次跳太远
_SIM_MAX_DT = 2.0


def _run_simulation_tick(dt: float) -> Dict[str, Any]:
    with _tick_lock:
        return _run_simulation_tick_locked(dt)


def _run_simulation_tick_locked(dt: float) -> Dict[str, Any]:
    mgr = get_plan_manager()
    # 模拟节奏 → 说话的人要站多少模拟秒才对得上客户端的气泡
    get_world_simulator()._ensure_loop(get_world()).sim_per_wall = _sim_dt / max(_sim_interval, 0.05)
    return mgr.tick(
        get_world(),
        dt=dt,
        auto_plan=True,
        use_llm=_sim_use_llm,
        force_mock=_sim_force_mock,
        instant=False,
        include_player=_sim_include_player,
        characters=_sim_characters,
    )


async def _simulation_loop() -> None:
    global _sim_running, _sim_last_result
    last_autosave = datetime.now(timezone.utc)
    last_tick_at: Optional[float] = None
    while _sim_running:
        tick_started = time.monotonic()
        # 按真实经过时间推进：上一拍开始到这一拍开始的墙钟秒数（含存档耗时）× 模拟/真实比例
        dt = _sim_dt
        if last_tick_at is not None:
            ratio = _sim_dt / max(_sim_interval, 0.05)
            dt = min(max((tick_started - last_tick_at) * ratio, _sim_dt), max(_SIM_MAX_DT, _sim_dt))
        last_tick_at = tick_started
        try:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(_executor, _run_simulation_tick, dt)
            _sim_last_result = result
            _state_hub.mark_dirty()
            if AUTOSAVE_SECONDS > 0 and (datetime.now(timezone.utc) - last_autosave).total_seconds() >= AUTOSAVE_SECONDS:
                last_autosave = datetime.now(timezone.utc)
                await loop.run_in_executor(_executor, _autosave_quietly)
            if isinstance(result, dict) and result.get("missions_complete"):
                _sim_last_result = {
                    **result,
                    "stopped_reason": "missions_complete",
                    "message": (
                        f"{', '.join(_sim_characters)} reached long-term goals; simulation stopped"
                        if _sim_characters
                        else "All auto characters reached long-term goals; simulation stopped"
                    ),
                }
                _sim_running = False
                break
        except Exception as e:
            _sim_last_result = {"error": str(e)}
        await asyncio.sleep(max(0.0, _sim_interval - (time.monotonic() - tick_started)))


async def _stop_simulation() -> None:
    global _sim_task, _sim_running
    _sim_running = False
    if _sim_task and not _sim_task.done():
        _sim_task.cancel()
        try:
            await _sim_task
        except asyncio.CancelledError:
            pass
    _sim_task = None


def _sim_mode() -> str:
    return "llm" if _sim_use_llm else "voice" if get_world_simulator().voice else "rules"


@app.post("/api/simulation/start")
async def api_simulation_start(req: SimulationStartRequest):
    global _sim_task, _sim_running, _sim_interval, _sim_dt, _sim_use_llm
    global _sim_force_mock, _sim_include_player, _sim_characters, _sim_started_at, _sim_last_result
    import decision_mode

    try:
        mode = decision_mode.parse(req.mode, use_llm=req.use_llm and not req.force_mock)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    async with _sim_lock:
        await _stop_simulation()
        _sim_interval = req.interval_seconds
        _sim_dt = float(req.sim_dt) if req.sim_dt is not None else float(req.interval_seconds)
        _sim_use_llm = mode == decision_mode.LLM
        _sim_force_mock = not _sim_use_llm
        get_world_simulator().voice = mode == decision_mode.VOICE
        chars = [c.strip() for c in (req.characters or []) if c and str(c).strip()]
        _sim_characters = chars or None
        # When a character list is given: everyone on the list auto-plans (including player)
        _sim_include_player = True if _sim_characters else bool(req.include_player)
        _sim_started_at = datetime.now(timezone.utc).isoformat()
        _sim_last_result = None
        _sim_running = True
        _sim_task = asyncio.create_task(_simulation_loop())
    return {
        "ok": True,
        "running": True,
        "interval_seconds": _sim_interval,
        "sim_dt": _sim_dt,
        "use_llm": _sim_use_llm,
        "force_mock": _sim_force_mock,
        "mode": _sim_mode(),
        "include_player": _sim_include_player,
        "characters": _sim_characters,
    }


@app.post("/api/time/advance")
async def api_time_advance(req: TimeAdvanceRequest):
    """Skip simulated time forward (for testing routines / day-night)."""
    try:
        from routine import clock_info

        async with _sim_lock:
            sim_time = get_world_simulator().advance_time(get_world(), req.hours)
        return {"ok": True, "sim_time": sim_time, "clock": clock_info(sim_time)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


class BuildRequest(BaseModel):
    archetype: str
    x: int
    y: int
    actor: str = ""


def _player_name(world) -> str:
    player = get_player(world)
    if player is None:
        raise HTTPException(status_code=404, detail="No player character in the current world")
    return player["name"]


@app.get("/api/build/blueprints")
def api_build_blueprints(actor: str = ""):
    """Blueprints the actor could place in their current zone (with availability / reason)."""
    from action import get_person_location
    from building import list_blueprints

    world = get_world()
    who = actor.strip() or _player_name(world)
    loc = get_person_location(world, who)
    if not loc:
        raise HTTPException(status_code=404, detail=f"{who} has no location")
    return {"actor": who, "location": loc, "blueprints": list_blueprints(world, who, loc)}


@app.post("/api/build")
async def api_build(req: BuildRequest):
    """Place a blueprint (construction site) on the actor's current zone grid."""
    from building import place_blueprint

    async with _sim_lock:
        world = get_world()
        who = req.actor.strip() or _player_name(world)
        result = place_blueprint(world, who, req.archetype.strip(), req.x, req.y)
        if result.get("success"):
            get_world_simulator().announce(result["message"])
    return result


@app.post("/api/simulation/stop")
async def api_simulation_stop():
    async with _sim_lock:
        was_running = _sim_running
        await _stop_simulation()
    if was_running:
        await asyncio.get_running_loop().run_in_executor(_executor, _autosave_quietly)
    return {"ok": True, "running": False}


# ----- 存档 -----

def _save_now(slot: str) -> Dict[str, Any]:
    from savegame import save_game
    from llm_service import get_web_memory

    with _tick_lock:
        loop = get_world_simulator()._game_loop
        if loop is not None:
            loop.wait_decisions(timeout=30)
        return save_game(slot, get_world(), loop, get_web_memory())


def _autosave_quietly() -> None:
    from savegame import AUTOSAVE

    try:
        _save_now(AUTOSAVE)
    except Exception as e:  # noqa: BLE001
        print(f"[WARN] autosave failed: {e}")


def _restore_sim(world, sim_body: Dict[str, Any]) -> None:
    """把存档里的模拟进度（时间、计划、历史、导演……）填进一个新建的 GameLoop。"""
    from savegame import restore_loop

    sim = get_world_simulator()
    sim.sync_agents(world, force_mock=_sim_force_mock or not _sim_use_llm)
    restore_loop(sim._game_loop, sim_body)
    sim.sim_time = sim._game_loop.sim_time
    sim.tick_count = sim.turn_count = sim._game_loop.tick_count


def _load_now(slot: str) -> Dict[str, Any]:
    from savegame import read_save, restore_graph, restore_memory
    from llm_service import get_web_memory

    body = read_save(slot)
    world = get_world()
    with _tick_lock:
        loop = get_world_simulator()._game_loop
        if loop is not None:
            loop.wait_decisions(timeout=30)
        counts = restore_graph(world, body.get("world") or {})
        get_plan_manager().reset_all()
        get_world_simulator().reset()
        restore_memory(get_web_memory(), body.get("memory") or {})
        if body.get("sim"):
            _restore_sim(world, body["sim"])
    return {**(body.get("meta") or {}), **counts}


def _warm_planner() -> None:
    try:
        from solver import warm_up

        said = ", ".join(f"{name} {r['seconds']:.1f}s" if r["ok"] else f"{name} failed ({r['error'][:120]})"
                         for name, r in warm_up().items())
        print(f"[WARM] planner engines: {said}")
    except Exception as e:  # noqa: BLE001
        print(f"[WARN] planner warm-up failed: {e}")


@app.on_event("startup")
def _warm_planner_in_background() -> None:
    """规划引擎趁开局前加载好（solver.warm_up），免得第一个要规划的 NPC 干等；在后台跑，不拖慢启动。"""
    threading.Thread(target=_warm_planner, name="planner-warm-up", daemon=True).start()


@app.on_event("startup")
def _resume_last_session() -> None:
    """重启服务器：数据库里还是上次存下的那个世界，就接着那次的进度（NPC 的计划、历史……）。"""
    from savegame import matching_save

    _sync_world_id()
    try:
        world = get_world()
        try:  # 旧世界里的钱（人身上的 coins 数、铜板）换成钞票（agent/money.py）
            import money

            money.migrate(world)
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] money migration failed: {e}")
        try:  # 旧世界里的委托（:Request）换成契约（agent/job_board.py）
            import job_board

            job_board.migrate(world)
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] request migration failed: {e}")
        try:  # 旧世界里记在 Person.intents 上的打算：搬进待办清单（agent/intents.py）
            import intents

            intents.migrate(world)
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] intents migration failed: {e}")
        try:  # 旧世界里的好感 / 信任 / 矛盾 / 心动：丢掉，看法改由关系档案记（agent/dossier.py）
            import dossier

            dossier.migrate(world)
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] relationship migration failed: {e}")
        try:  # 旧世界里的 KNOWS_PLACE / SAW / KNOWS_FACT / BELIEVES / :Rumor 换成一种 KNOWS（agent/knowledge.py）
            import knowledge

            knowledge.migrate(world)
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] knowledge migration failed: {e}")
        body = matching_save(world)
        if body is None:
            return
        with _tick_lock:
            _restore_sim(world, body["sim"])
        meta = body.get("meta") or {}
        print(f"[RESUME] continued from save {meta.get('slot')} ({meta.get('clock')})")
    except Exception as e:  # noqa: BLE001
        print(f"[WARN] could not resume the last session: {e}")


@app.on_event("shutdown")
def _save_on_exit() -> None:
    """关服务器前存一次，下次启动就能接着来。"""
    if get_world_simulator()._game_loop is not None:
        _autosave_quietly()


@app.get("/api/saves")
def api_list_saves():
    from savegame import list_saves

    return {"saves": list_saves()}


@app.post("/api/saves/{slot}")
async def api_save(slot: str):
    try:
        meta = await asyncio.get_running_loop().run_in_executor(_executor, _save_now, slot)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True, "message": f"Saved to {slot} ({meta.get('clock')})", **meta}


@app.post("/api/saves/{slot}/load")
async def api_load_save(slot: str):
    async with _sim_lock:
        await _stop_simulation()
    try:
        meta = await asyncio.get_running_loop().run_in_executor(_executor, _load_now, slot)
        _sync_world_id()
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True, "message": f"Loaded {slot} ({meta.get('clock')})", **meta}


@app.get("/api/simulation/status")
def api_simulation_status():
    mgr = get_plan_manager()
    world = get_world()
    last = _sim_last_result or {}
    return {
        "running": _sim_running,
        "turn": mgr.turn_count,
        "tick": mgr.tick_count,
        "sim_time": mgr.sim_time,
        "interval_seconds": _sim_interval,
        "sim_dt": _sim_dt,
        "use_llm": _sim_use_llm,
        "force_mock": _sim_force_mock,
        "mode": _sim_mode(),
        "include_player": _sim_include_player,
        "characters": _sim_characters,
        "started_at": _sim_started_at,
        "last_result": _sim_last_result,
        "stopped_reason": last.get("stopped_reason"),
        "message": last.get("message"),
        "missions_complete": bool(last.get("missions_complete")),
        "npc_activity": mgr._sim.npc_activity_summary(world) if _sim_running or mgr.tick_count else [],
    }


def _clear_memories_on_rebuild() -> Dict[str, Any]:
    """Clear NPC memories when rebuilding/clearing the world."""
    try:
        result = clear_all_memories()
        return {
            "memory_cleared": bool(result.get("ok")),
            "memory_available": bool(result.get("available")),
            "memory_message": result.get("message", ""),
        }
    except Exception as e:
        return {
            "memory_cleared": False,
            "memory_available": False,
            "memory_message": str(e),
        }


def _remember_world_id(world, world_id: str) -> None:
    """Which template world is loaded (on WorldMeta, so saves carry it): picks its translations."""
    import game_lang

    try:
        world.run_query("MATCH (m {name: 'WorldMeta'}) SET m.world_id = $w", w=world_id)
    except Exception:
        pass  # older graphs without WorldMeta: the language still works, minus world names
    game_lang.set_world(world_id)


def _sync_world_id() -> str:
    """Read the loaded world's id back (after a restart or a loaded save)."""
    import game_lang

    try:
        rows = get_world().run_query(
            "MATCH (m {name: 'WorldMeta'}) RETURN m.world_id AS w LIMIT 1"
        ) or []
        game_lang.set_world(str((rows[0].get("w") if rows else "") or ""))
    except Exception:
        pass
    return game_lang.world_id()


@app.get("/api/lang")
def api_get_lang():
    """The game language and the translations the client needs for it (server, content, world)."""
    import game_lang

    _sync_world_id()
    lang = game_lang.current()
    return {"lang": lang, "languages": game_lang.LANGUAGES, "world": game_lang.world_id(), "table": game_lang.tables(lang)}


@app.post("/api/lang")
def api_set_lang(body: LangRequest):
    """Switch the language NPCs and the server's messages use."""
    import game_lang

    try:
        game_lang.set_language(body.lang)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return api_get_lang()


@app.get("/api/worlds")
def api_list_worlds():
    """List template worlds from worlds/*.json."""
    from director import default_world_id, list_worlds

    return {"worlds": list_worlds(), "default": default_world_id()}


@app.post("/api/worlds/{world_id}/load")
async def api_load_world(world_id: str, clear: bool = True):
    """Load a text-configured template world into Neo4j."""
    try:
        await _stop_simulation()
        from director import build_from_blueprint, load_world

        world = get_world()

        def _work():
            bp = load_world(world_id)
            built = build_from_blueprint(world, bp, clear=clear)
            _remember_world_id(world, world_id)
            return built

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(_executor, _work)
        get_plan_manager().reset_all()
        get_world_simulator().reset()
        mem = _clear_memories_on_rebuild() if clear else {
            "memory_cleared": False,
            "memory_available": True,
            "memory_message": "World not cleared; memories retained",
        }
        return {
            "ok": True,
            "message": f"Loaded template world: {result.get('title', world_id)}"
            + (" (memories cleared)" if clear else ""),
            "world_id": world_id,
            "title": result.get("title"),
            "counts": result.get("counts"),
            **result,
            **mem,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


_ART_PNG: dict = {}


@app.get("/api/art")
def api_art():
    """这个世界的美术贴图（用 Tiled 画的世界，director/tiled.py）：每层贴图按世界格子排好，
    贴图集的图片（PNG，base64）一起给，游戏客户端照着画地面和墙。没有美术的世界：{"version": ""}。"""
    import base64

    from director.tiled import WORLDS_DIR

    rows = get_world().run_query("MATCH (a:TileArt {name: 'world'}) RETURN a.json AS j, a.version AS v LIMIT 1") or []
    if not rows or not rows[0].get("j"):
        return {"version": ""}
    art = json.loads(rows[0]["j"])
    root = WORLDS_DIR.resolve()
    for ts in art.get("tilesets") or []:
        path = (root / str(ts.get("image") or "")).resolve()
        if root not in path.parents or path.suffix.lower() != ".png" or not path.is_file():
            raise HTTPException(status_code=404, detail=f"tileset image missing: {ts.get('image')}")
        key = (str(path), path.stat().st_mtime)
        if key not in _ART_PNG:
            _ART_PNG[key] = base64.b64encode(path.read_bytes()).decode("ascii")
        ts["png"] = _ART_PNG[key]
    return {**art, "version": str(rows[0].get("v") or "")}


@app.get("/api/maps")
def api_maps():
    """手动配置的地图（导演只在这些地图上排布事件）。"""
    try:
        from director.maps import list_maps

        return {"maps": list_maps(get_world())}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/director/plan")
async def api_director_plan(body: DirectorPlanRequest):
    """Plan/complete an event blueprint from user draft (does not write to world)."""
    try:
        from director import plan_event

        def _work():
            return plan_event(
                body.prompt,
                force_mock=body.force_mock,
                draft=body.draft,
                map_id=body.map_id,
                world=get_world(),
            ).to_dict()

        loop = asyncio.get_running_loop()
        # Four-step LLM (skeleton/world/cast/mechanics), default 110s
        deadline = float(os.getenv("DIRECTOR_PLAN_TIMEOUT", "110"))
        # Fresh thread pool each time so a stuck OpenAI call does not block the next click
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            try:
                blueprint = await asyncio.wait_for(
                    loop.run_in_executor(pool, _work),
                    timeout=deadline,
                )
                return {"ok": True, "blueprint": blueprint, "warning": ""}
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "blueprint": None,
                    "warning": f"AI did not finish within {int(deadline)}s. Simplify the draft and retry, or use a template world from the top bar.",
                }
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/director/build")
async def api_director_build(body: DirectorBuildRequest):
    """Materialize confirmed blueprint (or replan) into Neo4j."""
    try:
        await _stop_simulation()
        from director import EventBlueprint, build_from_blueprint, plan_and_build

        world = get_world()

        def _work():
            if body.blueprint:
                bp = EventBlueprint.from_dict(body.blueprint, source="api")
                return build_from_blueprint(world, bp, clear=body.clear)
            return plan_and_build(
                world,
                body.prompt,
                clear=body.clear,
                force_mock=body.force_mock,
                draft=body.draft,
                map_id=body.map_id,
            )

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(_executor, _work)
        get_plan_manager().reset_all()
        get_world_simulator().reset()
        mem = _clear_memories_on_rebuild() if body.clear else {
            "memory_cleared": False,
            "memory_available": True,
            "memory_message": "World not cleared; memories retained",
        }
        msg_suffix = " (memories cleared)" if body.clear else ""
        return {
            "ok": True,
            "message": f"Director built event: {result.get('title', '')}{msg_suffix}",
            **result,
            **mem,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/world/rebuild")
async def api_rebuild(clear: bool = True, world_id: Optional[str] = None):
    """Legacy endpoint: load default or specified template world."""
    from director import default_world_id

    wid = (world_id or "").strip() or default_world_id()
    return await api_load_world(wid, clear=clear)


@app.post("/api/world/rebuild-solo")
async def api_rebuild_solo(character: str = "Alice"):
    """Build a minimal single-character world for isolated planning tests."""
    try:
        await _stop_simulation()
        import build_solo_world as solo_builder

        world = get_world()
        world.clear_all()
        solo_builder.build_solo_world(world, character=character.strip() or "Alice")
        get_plan_manager().reset_all()
        get_world_simulator().reset()
        mem = _clear_memories_on_rebuild()
        return {
            "ok": True,
            "message": f"Solo world rebuilt (character: {character}, memories cleared)",
            "character": character,
            "locations": ["TownSquare", "Tavern", "Forest", "Castle"],
            **mem,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/api/world/clear")
async def api_clear():
    try:
        await _stop_simulation()
        get_world().clear_all()
        get_plan_manager().reset_all()
        get_world_simulator().reset()
        mem = _clear_memories_on_rebuild()
        return {"ok": True, "message": "Database and memories cleared", **mem}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description="AITown3 Graph Explorer")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    print(f"AITown3 Play: http://{args.host}:{args.port}")
    if args.reload:
        # Watch only web/ to avoid killing the process on agent/actions edits;
        # under debugpy, --reload stops on sys.exit from "Raised Exceptions".
        os.chdir(_WEB_DIR)
        uvicorn.run(
            "server:app",
            host=args.host,
            port=args.port,
            reload=True,
            reload_dirs=[str(_WEB_DIR)],
        )
    else:
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
