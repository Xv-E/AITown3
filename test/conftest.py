import inspect
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("neo4j", "actions", "planner", "agent", "utility", "memory", "director", "web"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.append(p)

# 图测试会清空并重建库：一律用单独的测试库（默认 aitowntest），不碰游戏用的默认库。
# 要在别的库上跑：NEO4J_TEST_DATABASE=<库名>。必须在任何模块连 Neo4j 之前设好。
TEST_DATABASE = os.environ.get("NEO4J_TEST_DATABASE", "aitowntest").strip()
os.environ["NEO4J_DATABASE"] = TEST_DATABASE
os.environ.pop("MEMORY_NEO4J_DATABASE", None)
_test_db_problem = ""


def _ensure_test_database() -> str:
    """测试库不在就建（Neo4j 企业版能建多个库）；建不了返回原因，图测试就跳过，不会退回游戏库。"""
    from env_loader import load_project_env
    from neo4j import GraphDatabase

    load_project_env()
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    uri = uri if "://" in uri else f"bolt://{uri}"
    try:
        driver = GraphDatabase.driver(uri, auth=(os.getenv("NEO4J_USER", "neo4j"),
                                                 os.getenv("NEO4J_PASSWORD", "password")))
        try:
            with driver.session(database="system") as s:
                s.run(f"CREATE DATABASE `{TEST_DATABASE}` IF NOT EXISTS WAIT").consume()
            with driver.session(database=TEST_DATABASE) as s:
                s.run("RETURN 1").consume()
        finally:
            driver.close()
    except Exception as e:  # noqa: BLE001
        return f"test database '{TEST_DATABASE}' unavailable ({str(e).splitlines()[0][:200]})"
    return ""


def pytest_sessionstart(session):
    global _test_db_problem
    _test_db_problem = _ensure_test_database()


# ---------- 共享 fixture ----------

@pytest.fixture(autouse=True)
def _no_decision_model(monkeypatch):
    """测试不连 decision-model（.env 里配了也一样）；要测它的自己把 ask 换成假的。"""
    monkeypatch.setenv("DECISION_MODEL", "0")


@pytest.fixture(autouse=True)
def _no_npc_tools(monkeypatch):
    """游戏里 NPC 工具默认开（agent/npc_tools.py）；测试默认关，免得每次说话都多一轮模型调用。
    要测它的自己 setenv("AITOWN3_NPC_TOOLS", ...)。"""
    monkeypatch.setenv("AITOWN3_NPC_TOOLS", "off")


@pytest.fixture(autouse=True)
def _default_active_hops(monkeypatch):
    """.env 里可能把远近分级关了（AITOWN3_ACTIVE_HOPS=off）；测试一律用默认的 6 步。"""
    monkeypatch.setenv("AITOWN3_ACTIVE_HOPS", "6")


@pytest.fixture(scope="session")
def neo4j_world():
    """测试库（TEST_DATABASE，不是游戏用的库）；连不上 / 建不了就跳过。图测试会清空并重建它。"""
    from neo4j_world import Neo4jWorld

    if _test_db_problem:
        pytest.skip(f"Neo4j {_test_db_problem}")
    try:
        world = Neo4jWorld.get_instance()
        world.run_query("RETURN 1 AS ok")
    except Exception as e:
        pytest.skip(f"Neo4j unavailable: {e}")
    return world


@pytest.fixture
def world(neo4j_world):
    return neo4j_world


class BagOfWordsEmbedder:
    """测试用的假嵌入：词袋哈希，共享的词越多越近；不下载模型。"""

    dims = 64

    def __call__(self, texts):
        import math
        import re

        out = []
        for text in texts:
            vec = [0.0] * self.dims
            for word in re.findall(r"[a-z0-9]+", str(text).lower()):
                vec[sum(map(ord, word)) % self.dims] += 1.0
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([x / norm if any(vec) else 1.0 / math.sqrt(self.dims) for x in vec])
        return out


@pytest.fixture
def mem(neo4j_world):
    """Neo4jMemory 单例，换成假嵌入；测试结束清掉 test_ 开头的 NPC 的记忆。"""
    from neo4j_memory import Neo4jMemory

    previous = Neo4jMemory._instance
    Neo4jMemory._instance = None
    instance = Neo4jMemory.get_instance(neo4j_world.driver, embedder=BagOfWordsEmbedder())
    yield instance
    neo4j_world.run_query("MATCH (m:Memory) WHERE m.owner STARTS WITH 'test_' DETACH DELETE m")
    Neo4jMemory._instance = previous


@pytest.fixture(autouse=True)
def default_content_packs():
    """建世界会换成那个世界的内容包；每个测试结束换回默认的全部，别影响下一个测试。"""
    yield
    import content

    default = content.active_packs()
    if content._content is not None and content._content.packs != default:  # noqa: SLF001
        content.reload_content(default)


_built = {}  # 蓝图 -> (建好的图, 世界交互, 返回值)


@pytest.fixture(autouse=True)
def _build_each_world_once(request, monkeypatch):
    """同一个世界只真建一次，之后把建好的图原样放回去（agent/savegame.py），快得多。
    测建世界本身的（test_director / test_build_neo4j）照旧每次真建。"""
    if request.node.path.stem in ("test_director", "test_build_neo4j"):
        return
    import copy
    import json

    import director
    import savegame
    import world_interactions
    from content import use_packs

    real = director.build_from_blueprint

    def build(world, blueprint, *, clear=True):
        if not clear:
            return real(world, blueprint, clear=False)
        key = json.dumps(blueprint.to_dict(), sort_keys=True, default=str)
        if key not in _built:
            summary = real(world, blueprint, clear=True)
            _built[key] = (savegame.dump_graph(world), copy.deepcopy(world_interactions.list_interactions()), summary)
            return copy.deepcopy(summary)
        graph, interactions, summary = _built[key]
        use_packs(blueprint.normalized().packs)
        world.clear_all()
        savegame.restore_graph(world, graph)
        world_interactions.clear_interactions()
        world_interactions.set_interactions(copy.deepcopy(interactions))
        return copy.deepcopy(summary)

    monkeypatch.setattr(director, "build_from_blueprint", build)


# ---------- 脚本式测试 ----------

def pytest_pyfunc_call(pyfuncitem):
    """不少测试同时是可直接运行的脚本，用 return True/False 表示结果：返回 False 视为失败。"""
    func = pyfuncitem.obj
    if inspect.iscoroutinefunction(func):
        return None
    names = pyfuncitem._fixtureinfo.argnames
    result = func(**{n: pyfuncitem.funcargs[n] for n in names})
    if result is False:
        pytest.fail(f"{pyfuncitem.name} returned False (see captured output for the failing check)")
    return True


@pytest.fixture(autouse=True)
def _no_agreement_llm(monkeypatch):
    """对话后「谁答应了谁什么」那一问（agreements.extract）不去真的大模型：测试里默认问不到。
    要测它的自己传 invoke 或 monkeypatch agreements._invoke。"""
    try:
        import agreements
    except Exception:  # noqa: BLE001
        return

    def _offline(prompt):
        raise RuntimeError("no LLM in tests")

    monkeypatch.setattr(agreements, "_invoke", _offline)
