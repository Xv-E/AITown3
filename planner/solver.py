"""
PDDL 求解器封装

主路径：unified-planning（已证实在本环境可用）
备路径：内置 BFS 寻路（仅 move-only domain 时启用，避免外部依赖断网时整体瘫痪）

solve_pddl() 返回结构化结果：
    {
        "success": bool,
        "engine":  str,                # 实际使用的引擎名
        "plan":    List[Tuple[str, List[str]]],  # [(action_name, [arg1, arg2, ...]), ...]
        "raw":     str,                # 引擎的原始 plan 文本（调试用）
        "error":   Optional[str],
    }
"""

from __future__ import annotations

import atexit
import logging
import os
import copy
import queue
import subprocess
import hashlib
import re
import tempfile
import sys
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


PlanStep = Tuple[str, List[str]]

# Fast Downward / UP 偶发挂起时，超时后改试下一引擎，并保证能写出 inspect 日志
_UP_TIMEOUT_SEC = float(os.environ.get("AITOWN3_UP_TIMEOUT", "20"))
# 报错都是英文短句：会原样进 NPC 的提示词（卡住的打算里"卡在哪"）。超时的报错里一定有这几个字
TIMEOUT_MARK = "timed out"
_ENHSP_PARAMS = os.environ.get("AITOWN3_ENHSP_PARAMS", "-h hadd -s WAStar")
# 经典问题用 Fast Downward 的哪种搜索。默认 lama-first 只求快、计划常常绕很多（交 6 根木头：25 步、每趟拿一根）；
# 加权 A*（w=2）几乎一样快、计划接近最短（17 步，最短 15，最优搜索要 1 秒多）。空字符串 = 交给 UP 自己挑。
_FD_SEARCH = os.environ.get("AITOWN3_FD_SEARCH", "eager_wastar([ff()],w=2)")
# ENHSP 每次求解都起一个新 JVM（up_enhsp 就是 java -jar enhsp.jar）。AppCDS：JVM 把加载好的类存成归档，
# 下次直接映射，每次省几十毫秒。AITOWN3_ENHSP_CDS=0 关掉；归档放在 AITOWN3_CACHE_DIR（默认 ~/.cache/aitown3）
_ENHSP_CDS = os.environ.get("AITOWN3_ENHSP_CDS", "1") != "0"
_cds_ready = False

# 默认先 BFS：Fast Downward 子进程结束会 sys.exit，debugpy 跟进子进程时会停在
# up_fast_downward/.../driver/main.py；BFS 可覆盖纯寻路且不触发 FD。
_DEFAULT_ENGINES = ["bfs", "unified_planning"]


# 多个 NPC 并行求解时共用 os.environ：第一个进入的线程去掉变量，最后一个离开的线程还原
_env_lock = threading.Lock()
_env_users = 0
_env_saved: Dict[str, Optional[str]] = {}


def _scrub_debugpy_for_planner_child() -> None:
    """临时去掉会碍着 Fast Downward 子进程的环境变量（引用计数，线程安全）：让 debugpy 附着上去的；
    还有 PYTHONPATH（原因见 _solve_fast_downward_direct）。"""
    global _env_users, _env_saved
    keys = (
        "PYDEVD_USE_CYTHON",
        "PYDEVD_USE_FRAME_EVAL",
        "PYDEVD_LOAD_VALUES_ASYNC",
        "DEBUGPY_LOG_DIR",
        "DEBUGPY_ADAPTER_ENDPOINTS",
        "PYDEVD_DISABLE_FILE_VALIDATION",
        "PYTHONPATH",
    )
    with _env_lock:
        _env_users += 1
        if _env_users > 1:
            return
        _env_saved = {k: os.environ.pop(k, None) for k in keys}
        # 告知部分 pydevd 版本不要追子进程
        os.environ["PYDEVD_DISABLE_FILE_VALIDATION"] = "1"


def _restore_env() -> None:
    global _env_users
    with _env_lock:
        _env_users -= 1
        if _env_users > 0:
            return
        for k, v in _env_saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# 部分 PDDL 引擎（如 Fast Downward）会把对象名 lowercase 化。
# 为了让计划能正确写回 Neo4j（CamelCase），solver 层需要把返回的小写参数
# 还原成原始 PDDL 中出现过的写法。
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


def _build_case_map(problem_str: str) -> Dict[str, str]:
    """从 problem PDDL 字符串里收集所有标识符，建立 lower -> original 的映射。"""
    case_map: Dict[str, str] = {}
    for token in _TOKEN_RE.findall(problem_str):
        case_map.setdefault(token.lower(), token)
    return case_map


def _restore_case(name: str, case_map: Dict[str, str]) -> str:
    return case_map.get(name.lower(), name)


def _format_plan_raw(plan: List[PlanStep]) -> str:
    if not plan:
        return "(empty plan)"
    return "\n".join(
        f"{i}. {action}({', '.join(args)})" for i, (action, args) in enumerate(plan, 1)
    )


def _record_solve_trace(
    *,
    domain_str: str,
    problem_str: str,
    result: Dict[str, Any],
    elapsed_ms: float,
    attempt: int,
) -> None:
    """写入 /inspect 的 PDDL 求解记录（失败静默）。"""
    try:
        import sys
        from pathlib import Path

        agent_path = str(Path(__file__).resolve().parent.parent / "agent")
        if agent_path not in sys.path:
            sys.path.insert(0, agent_path)
        from trace_util import record_trace

        ok = bool(result.get("success"))
        plan = list(result.get("plan") or [])
        err = result.get("error") or ""
        engine = result.get("engine") or ""
        record_trace(
            kind="pddl_plan",
            prompt=(
                f"engine_attempt={attempt} engine={engine}\n"
                f"--- domain.pddl ---\n{domain_str[:6000]}\n"
                f"--- problem.pddl ---\n{problem_str[:8000]}"
            ),
            raw=_format_plan_raw(plan) if ok else (err or str(result.get("raw") or "规划失败")),
            ok=ok,
            error="" if ok else (err or "规划失败"),
            meta={
                "provider": "pddl",
                "engine": engine,
                "attempt": attempt,
                "phase": "solve",
                "plan_len": len(plan),
            },
            parsed={
                "plan": [{"action": a, "args": args} for a, args in plan],
                "engine": engine,
                "error": err,
                "raw": result.get("raw"),
            },
            elapsed_ms=elapsed_ms,
        )
    except Exception:
        pass


# 同一份 domain+problem 的求解结果（规划器是确定性的）。一次决策里可行性检查常把
# 同一个问题解好几遍，每遍都要起一个 ENHSP/JVM 子进程（1–3 秒）
_UP_CACHE: "OrderedDict[str, Tuple[Dict[str, Any], Optional[float]]]" = OrderedDict()
_UP_CACHE_MAX = 256
_up_cache_lock = threading.Lock()
NO_PLAN = "no plan found"  # 规划器说清楚了：这题无解。别的报错都是没解成（引擎崩了、内存不够……），不等于无解
_ERROR_KEEP_SEC = 10.0  # 没解成的只记这么久（免得同一拍里反复起引擎），之后同一题再试


def _recall(key: str) -> Optional[Dict[str, Any]]:
    with _up_cache_lock:
        hit = _UP_CACHE.get(key)
        if hit is None:
            return None
        result, until = hit
        if until is not None and time.monotonic() >= until:
            del _UP_CACHE[key]
            return None
        _UP_CACHE.move_to_end(key)
        return copy.deepcopy(result)


def _remember(key: str, result: Dict[str, Any]) -> None:
    """解出来的、确实无解的一直记着；引擎出错的只记一小会儿；超时的不记，下次再试。"""
    error = str(result.get("error") or "")
    if TIMEOUT_MARK in error:
        return
    until = None
    if not result.get("success") and error != NO_PLAN:
        logger.warning("%s failed, will retry: %s", result.get("engine") or "planner", error[:300])
        until = time.monotonic() + _ERROR_KEEP_SEC
    with _up_cache_lock:
        _UP_CACHE[key] = (copy.deepcopy(result), until)
        while len(_UP_CACHE) > _UP_CACHE_MAX:
            _UP_CACHE.popitem(last=False)


def _solve_with_unified_planning_timeout(
    domain_str: str,
    problem_str: str,
    *,
    timeout_sec: float = _UP_TIMEOUT_SEC,
    planner_name: Optional[str] = None,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    key = hashlib.sha1(f"{planner_name or ''}\0{search or ''}\0{domain_str}\0{problem_str}".encode("utf-8")).hexdigest()
    hit = _recall(key)
    if hit is not None:
        return hit
    result = _solve_with_unified_planning_timeout_uncached(domain_str, problem_str, timeout_sec=timeout_sec,
                                                           planner_name=planner_name, search=search)
    _remember(key, result)
    return result


def _solve_with_unified_planning_timeout_uncached(
    domain_str: str,
    problem_str: str,
    *,
    timeout_sec: float = _UP_TIMEOUT_SEC,
    planner_name: Optional[str] = None,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    """UP/Fast Downward 可能挂起；超时后返回失败以便切换 BFS。"""
    pool = ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(_solve_with_unified_planning, domain_str, problem_str, timeout_sec, planner_name, search)
    try:
        # 引擎自己也按 timeout 结束子进程；这里多给一点余量
        return fut.result(timeout=timeout_sec + 5)
    except FuturesTimeout:
        return {
            "success": False,
            "engine": "unified_planning",
            "plan": [],
            "raw": "",
            "error": f"the planner {TIMEOUT_MARK} (over {timeout_sec:.0f}s)",
        }
    finally:
        pool.shutdown(wait=False)


# ---------- 公共入口 ----------

def solve_pddl(
    domain_str: str,
    problem_str: str,
    engines: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    依次尝试若干引擎求解，第一个成功的返回。
    engines 默认 ["unified_planning", "bfs"]。
    每次引擎尝试都会写入 pddl_plan 日志（即使失败/超时）。
    """
    if engines is None:
        engines = list(_DEFAULT_ENGINES)

    last_error: Optional[str] = None
    last_engine = engines[-1] if engines else ""
    for attempt, engine in enumerate(engines, start=1):
        t0 = time.perf_counter()
        if engine == "unified_planning" and _ENHSP_SERVICE and ":numeric-fluents" in domain_str:
            result = _solve_numeric_service(domain_str, problem_str)
        elif engine == "unified_planning":
            result = _solve_classical_inprocess(domain_str, problem_str)
            if result is None:
                result = _solve_with_unified_planning_timeout(domain_str, problem_str)
        elif engine == "bfs":
            result = _solve_with_bfs(domain_str, problem_str)
        else:
            result = {
                "success": False,
                "error": f"unknown planning engine: {engine}",
                "engine": engine,
                "plan": [],
                "raw": "",
            }

        # 仅记录 UP 尝试（贵/易挂）；BFS 由上层 plan_for_goal 记一条，避免双倍刷屏
        if engine == "unified_planning":
            _record_solve_trace(
                domain_str=domain_str,
                problem_str=problem_str,
                result=result,
                elapsed_ms=(time.perf_counter() - t0) * 1000,
                attempt=attempt,
            )

        if result["success"]:
            return result
        last_error = result.get("error")
        last_engine = result.get("engine") or engine

    return {
        "success": False,
        "engine": last_engine,
        "plan": [],
        "raw": "",
        "error": last_error or "no planning engine could solve it",
    }


# 带代价的问题（分层规划的上层）用的搜索：FF 启发式的 A*（w=1），看代价、通常就是最省的。上层要比"做 / 拿 / 买"
# 哪个省，w=2 会挑错（6 跳外拿现成的 8 vs 自己做 5：差不到一倍它就接受）。最优搜索（lmcut）一样对，
# 但一堆一模一样的东西时更慢（交 6 根木头：上层 2.9 秒，w=1 1.8 秒，w=2 0.5 秒）。
_UPPER_SEARCH = os.environ.get("AITOWN3_UPPER_SEARCH", "eager_wastar([ff()],w=1)")


def solve_cheapest(domain_str: str, problem_str: str, *, timeout_sec: float = _UP_TIMEOUT_SEC,
                   search: Optional[str] = None) -> Dict[str, Any]:
    """带 action cost 的问题求代价小的计划（分层规划的上层）。默认 lama-first 不看代价，所以点名搜索方式；
    AITOWN3_UPPER_SEARCH 为空就用最优搜索；search 给了就用它。结果按 domain + problem 文本缓存。"""
    search = search or _UPPER_SEARCH or "astar(lmcut())"
    key = hashlib.sha1(f"fd-direct\0{search}\0{domain_str}\0{problem_str}".encode("utf-8")).hexdigest()
    hit = _recall(key)
    if hit is not None:
        return hit
    result = _solve_fast_downward_inprocess(domain_str, problem_str, search=search, timeout_sec=timeout_sec)
    if result is None:
        result = _solve_fast_downward_direct(domain_str, problem_str, search=search, timeout_sec=timeout_sec)
    _remember(key, result)
    return result


# Fast Downward 的翻译（PDDL → SAS，Python 写的）放在本进程里跑，搜索直接调 C++ 的 downward：
# 省掉每次起一个 Python 解释器、重新 import 翻译器（上层一次约 170 ms → 约 85 ms，计划一样）。
# 不找不变式（invariant）：这里的问题小，搜索只要几毫秒，找不变式却要几十毫秒；计划一样。
# AITOWN3_FD_INPROCESS=0 回到每次起 fast-downward.py；出任何问题也自动回到那条路。
_FD_INPROCESS = os.environ.get("AITOWN3_FD_INPROCESS", "1") != "0"
_FD_TRANSLATE_OPTIONS = os.environ.get("AITOWN3_FD_TRANSLATE_OPTIONS", "--invariant-generation-max-candidates 0").split()
_fd_translate_lock = threading.Lock()  # 翻译器的选项是全局的：一次只翻译一个
_fd_translator: Any = None  # (options 模块, main 模块)；False = 用不了


def _fd_translator_modules() -> Any:
    global _fd_translator
    if _fd_translator is None:
        try:
            import importlib
            import pkgutil
            import builtins

            try:
                pkg = importlib.import_module("fast_downward.translate")
            except ImportError:  # up-fast-downward 1.0 以前没有这个包：翻译器是 downward 旁边的顶层包 translate
                sys.path.append(os.path.dirname(_fd_search_binary()))
                pkg = importlib.import_module("translate")
            fd_main = importlib.import_module(pkg.__name__ + ".main")
            fd_options = importlib.import_module(pkg.__name__ + ".options")

            def quiet(*a: Any, **k: Any) -> None:
                """翻译器到处 print 进度：往控制台的不打；写文件（SAS 就是 print(..., file=f) 写的）照常。"""
                if k.get("file") not in (None, sys.stdout, sys.stderr):
                    builtins.print(*a, **k)

            # 在它自己的模块里换掉 print（不碰全局 stdout，别的线程照常打印）
            for info in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
                try:
                    importlib.import_module(info.name).print = quiet
                except Exception:  # noqa: BLE001
                    pass
            fd_main.print = quiet
            _fd_translator = (fd_options, fd_main)
        except Exception as e:  # noqa: BLE001
            logger.info("Fast Downward translator can't run in-process (%s); using the driver", e)
            _fd_translator = False
    return _fd_translator


def _solve_classical_inprocess(domain_str: str, problem_str: str) -> Optional[Dict[str, Any]]:
    """经典问题（没有数值）不经过 unified-planning：本进程里翻译、直接调 downward，搜索方式跟原来一样（_FD_SEARCH）。
    结果按 domain + problem 缓存。用不了返回 None，调用方照原来交给 unified-planning。"""
    if not _FD_SEARCH or ":numeric-fluents" in domain_str:
        return None
    key = hashlib.sha1(f"fd-inprocess\0{_FD_SEARCH}\0{domain_str}\0{problem_str}".encode("utf-8")).hexdigest()
    hit = _recall(key)
    if hit is not None:
        return hit
    result = _solve_fast_downward_inprocess(domain_str, problem_str, search=_FD_SEARCH, timeout_sec=_UP_TIMEOUT_SEC)
    if result is not None:
        _remember(key, result)
    return result


def _fd_search_binary() -> str:
    import up_fast_downward

    return os.path.join(os.path.dirname(up_fast_downward.__file__), "downward", "builds", "release", "bin",
                        "downward.exe" if os.name == "nt" else "downward")


def _solve_fast_downward_inprocess(domain_str: str, problem_str: str, *, search: str,
                                   timeout_sec: float) -> Optional[Dict[str, Any]]:
    """本进程里翻译、直接调 downward 搜索。用不了（没装、翻译出错……）返回 None，调用方走 _solve_fast_downward_direct。"""
    engine = "fast-downward"
    if not _FD_INPROCESS:
        return None
    mods = _fd_translator_modules()
    if not mods:
        return None
    try:
        binary = _fd_search_binary()
    except ImportError:
        return None
    if not os.path.exists(binary):
        return None
    fd_options, fd_main = mods
    names = {tok.lower(): tok for tok in re.findall(r"[A-Za-z][\w-]*", domain_str + "\n" + problem_str)}
    with tempfile.TemporaryDirectory(prefix="aitown3-fd-") as tmp:
        dom, prob, sas, plan_file = (os.path.join(tmp, n) for n in ("domain.pddl", "problem.pddl", "output.sas", "sas_plan"))
        with open(dom, "w", encoding="utf-8") as f:
            f.write(domain_str)
        with open(prob, "w", encoding="utf-8") as f:
            f.write(problem_str)
        try:
            with _fd_translate_lock:
                fd_options.set_options([dom, prob, "--sas-file", sas] + _FD_TRANSLATE_OPTIONS)
                fd_main.main()
        except SystemExit:  # 翻译器发现问题（输入错、显然无解……）会 sys.exit：交给原来的路判断
            return None
        except Exception as e:  # noqa: BLE001
            logger.info("in-process translate failed (%s); using the driver", e)
            return None
        try:
            with open(sas, encoding="utf-8") as f:
                proc = subprocess.run([binary, "--search", search, "--internal-plan-file", plan_file],
                                      stdin=f, cwd=tmp, capture_output=True, text=True, timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            return {"success": False, "engine": engine, "plan": [], "raw": "",
                    "error": f"the planner {TIMEOUT_MARK} (over {timeout_sec:.0f}s)"}
        except OSError:
            return None
        if not os.path.exists(plan_file):
            unsolvable = proc.returncode in (11, 12) or "Search stopped without finding a solution" in (proc.stdout or "")
            if not unsolvable:
                return None  # 别的错：交给原来的路（它会把错说清楚）
            return {"success": False, "engine": engine, "plan": [], "raw": (proc.stdout or "")[-1500:],
                    "error": "no plan found"}
        with open(plan_file, encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip().startswith("(")]
    plan: List[Tuple[str, List[str]]] = []
    for ln in lines:
        toks = ln.strip("()").split()
        plan.append((names.get(toks[0], toks[0]), [names.get(t, t) for t in toks[1:]]))
    return {"success": True, "engine": engine, "plan": plan, "raw": "\n".join(lines), "error": None}


def _fast_downward_driver() -> str:
    import up_fast_downward

    return os.path.join(os.path.dirname(up_fast_downward.__file__), "downward", "fast-downward.py")


def _solve_fast_downward_direct(domain_str: str, problem_str: str, *, search: str,
                                timeout_sec: float) -> Dict[str, Any]:
    """PDDL 原文直接交给 Fast Downward，不经过 unified-planning。

    unified-planning 1.2 把按参数取值的代价函数（(cost-0 ?l)）读成一般的数值函数，交给 Fast Downward 时
    写成 :numeric-fluents，Fast Downward 不认（只认 :action-costs），上层就一律"no plan found"。"""
    import sys

    engine = "fast-downward"
    try:
        driver = _fast_downward_driver()
    except ImportError as e:
        return {"success": False, "engine": engine, "plan": [], "raw": "",
                "error": f"planner error: up-fast-downward is not installed ({e})"}
    # Fast Downward 把名字都变成小写；换回 PDDL 里原来的写法
    names = {tok.lower(): tok for tok in re.findall(r"[A-Za-z][\w-]*", domain_str + "\n" + problem_str)}
    with tempfile.TemporaryDirectory(prefix="aitown3-fd-") as tmp:
        dom, prob = os.path.join(tmp, "domain.pddl"), os.path.join(tmp, "problem.pddl")
        with open(dom, "w", encoding="utf-8") as f:
            f.write(domain_str)
        with open(prob, "w", encoding="utf-8") as f:
            f.write(problem_str)
        try:
            # 它在 Windows 上也用冒号拼 PYTHONPATH：外面设过这个变量，它就找不到自己的 translate 模块
            env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
            proc = subprocess.run([sys.executable, driver, dom, prob, "--search", search],
                                  cwd=tmp, capture_output=True, text=True, timeout=timeout_sec, env=env)
        except subprocess.TimeoutExpired:
            return {"success": False, "engine": engine, "plan": [], "raw": "",
                    "error": f"the planner {TIMEOUT_MARK} (over {timeout_sec:.0f}s)"}
        plan_file = os.path.join(tmp, "sas_plan")
        if not os.path.exists(plan_file):
            tail = (proc.stdout or "")[-1500:] + (proc.stderr or "")[-500:]
            unsolvable = "Search stopped without finding a solution" in (proc.stdout or "") or proc.returncode == 12
            return {"success": False, "engine": engine, "plan": [], "raw": tail,
                    "error": "no plan found" if unsolvable else f"planner error: Fast Downward exit {proc.returncode}"}
        with open(plan_file, encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip().startswith("(")]
    plan: List[Tuple[str, List[str]]] = []
    for ln in lines:
        toks = ln.strip("()").split()
        plan.append((names.get(toks[0], toks[0]), [names.get(t, t) for t in toks[1:]]))
    return {"success": True, "engine": engine, "plan": plan, "raw": "\n".join(lines), "error": None}


# ---------- 常驻 ENHSP（数值问题） ----------
#
# 每次新起一个 JVM 解一个问题要 0.3 秒左右，绝大部分是 JVM 启动和冷代码，真正规划只要十几毫秒。
# 这里让一个 JVM 常驻（planner/enhsp_service/EnhspServer.java），一次启动、反复求解：之后每次十几到几十毫秒。
# 编译器生成的 PDDL 直接交给它，不经过 unified-planning 的解析（那一步就要 0.1 秒）。
# 服务起不来就报错（日志 + 规划失败的原因里写清楚），不悄悄退回每次新起 JVM。AITOWN3_ENHSP_SERVICE=0 关掉。

_ENHSP_SERVICE = os.environ.get("AITOWN3_ENHSP_SERVICE", "1") != "0"
_SERVICE_START_TIMEOUT = float(os.environ.get("AITOWN3_ENHSP_SERVICE_START", "20"))
_SERVICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "enhsp_service")


class EnhspServiceError(RuntimeError):
    """常驻 ENHSP 起不来（没有 Java、没装 up-enhsp、程序没编译……）。"""


def _kill_tree(proc: subprocess.Popen) -> None:
    """连子进程一起结束。Windows 上 PATH 里的 java 常是 Oracle 的启动壳（javapath/java.exe），真正的 JVM 是它的
    子进程：只杀壳，JVM 会接着算那道解不出来的题，每超时一次就多留一个占满 CPU 的。"""
    if os.name == "nt" and proc.poll() is None:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    if proc.poll() is None:
        proc.kill()


class _EnhspService:
    def __init__(self) -> None:
        self.proc: Optional[subprocess.Popen] = None
        self.lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self.lock = threading.Lock()

    def _jar(self) -> str:
        try:
            import up_enhsp
        except ImportError as e:
            raise EnhspServiceError(f"up-enhsp is not installed ({e})") from e
        jar = os.path.join(os.path.dirname(up_enhsp.__file__), "ENHSP", "enhsp.jar")
        if not os.path.exists(jar):
            raise EnhspServiceError(f"ENHSP jar not found at {jar}")
        return jar

    def _start(self) -> None:
        jar = self._jar()
        if not os.path.exists(os.path.join(_SERVICE_DIR, "EnhspServer.class")):
            raise EnhspServiceError(f"EnhspServer.class is missing in {_SERVICE_DIR} (build it with javac, see the .java)")
        cmd = ["java", "-cp", _SERVICE_DIR, "EnhspServer", jar]  # ENHSP 由服务每次用新的类加载器装
        # 每次起 JVM 用的类归档（AppCDS）是按 java -jar enhsp.jar 的类路径做的，这里用不上，还会让 JVM 打警告
        env = dict(os.environ)
        env["JAVA_TOOL_OPTIONS"] = " ".join(
            o for o in env.get("JAVA_TOOL_OPTIONS", "").split()
            if not o.startswith(("-XX:SharedArchiveFile=", "-XX:+AutoCreateSharedArchive", "-XX:+IgnoreUnrecognizedVMOptions")))
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         text=True, encoding="utf-8", bufsize=1, env=env)
        except OSError as e:
            raise EnhspServiceError(f"could not run java ({e})") from e
        self.lines = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.lines), daemon=True).start()
        try:
            first = self.lines.get(timeout=_SERVICE_START_TIMEOUT)
        except queue.Empty:
            first = None
        if first != "READY":
            err = self._stderr_tail()
            self._kill()
            raise EnhspServiceError(f"ENHSP service didn't start: {first or 'no answer'} {err}".strip())

    @staticmethod
    def _read(proc: subprocess.Popen, lines: "queue.Queue[Optional[str]]") -> None:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip("\n")
            if line == "READY" or line.startswith("DONE\t"):  # 只认协议行；JVM 自己打的提示不算
                lines.put(line)
        lines.put(None)  # 进程没了

    def _stderr_tail(self) -> str:
        if self.proc is None or self.proc.poll() is None:
            return ""
        try:
            err = (self.proc.stderr.read() or "") if self.proc.stderr else ""
        except Exception:  # noqa: BLE001
            err = ""
        err = " ".join(l for l in err.splitlines() if not l.startswith("Picked up"))
        return f"({err[-300:]})" if err else ""

    def _kill(self) -> None:
        if self.proc is not None:
            try:
                _kill_tree(self.proc)
            except Exception:  # noqa: BLE001
                pass
        self.proc = None

    def solve(self, domain_str: str, problem_str: str, params: str, timeout: float) -> Dict[str, Any]:
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            with tempfile.TemporaryDirectory() as tmp:
                d, p, plan = (os.path.join(tmp, n) for n in ("domain.pddl", "problem.pddl", "plan.txt"))
                with open(d, "w", encoding="utf-8") as f:
                    f.write(domain_str)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(problem_str)
                argv = ["-o", d, "-f", p, "-sp", plan, "-npm"] + params.split()
                try:
                    self.proc.stdin.write("\t".join(argv) + "\n")  # type: ignore[union-attr]
                    self.proc.stdin.flush()  # type: ignore[union-attr]
                    reply = self.lines.get(timeout=timeout)
                except queue.Empty:
                    self._kill()  # 卡住了：杀掉，下次重起
                    return {"success": False, "engine": "enhsp-service", "plan": [], "raw": "",
                            "error": f"the planner {TIMEOUT_MARK} (over {timeout:.0f}s)"}
                except (OSError, ValueError) as e:
                    self._kill()
                    return {"success": False, "engine": "enhsp-service", "plan": [], "raw": "",
                            "error": f"planner error: the ENHSP service stopped ({e})"}
                if reply is None:
                    err = self._stderr_tail()
                    self._kill()
                    return {"success": False, "engine": "enhsp-service", "plan": [], "raw": "",
                            "error": f"planner error: the ENHSP service stopped {err}".strip()}
                parts = reply.split("\t")
                status = parts[2] if len(parts) > 2 else ""
                raw = parts[3] if len(parts) > 3 else ""
                if not status.startswith("ok"):
                    return {"success": False, "engine": "enhsp-service", "plan": [], "raw": raw,
                            "error": f"planner error: {status[6:] or status}"}
                if not os.path.exists(plan):
                    return {"success": False, "engine": "enhsp-service", "plan": [], "raw": raw,
                            "error": "no plan found"}
                case_map = _build_case_map(problem_str)
                steps: List[PlanStep] = []
                with open(plan, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line.startswith("("):
                            continue
                        toks = line.strip("()").split()
                        steps.append((_restore_case(toks[0], case_map), [_restore_case(t, case_map) for t in toks[1:]]))
                return {"success": True, "engine": "enhsp-service", "plan": steps, "raw": raw, "error": None}

    def close(self) -> None:
        with self.lock:
            self._kill()


_SERVICE = _EnhspService()
atexit.register(_SERVICE.close)


def _solve_numeric_service(domain_str: str, problem_str: str, timeout_sec: float = _UP_TIMEOUT_SEC,
                           params: Optional[str] = None) -> Dict[str, Any]:
    """数值问题交给常驻 ENHSP；结果跟别的求解一样按 domain + problem 缓存（超时的不缓存）。
    params：ENHSP 的参数（搜索方式、启发式），不给用 AITOWN3_ENHSP_PARAMS。"""
    params = params or _ENHSP_PARAMS
    key = hashlib.sha1(f"enhsp-service\0{params}\0{domain_str}\0{problem_str}".encode("utf-8")).hexdigest()
    hit = _recall(key)
    if hit is not None:
        return hit
    try:
        result = _SERVICE.solve(domain_str, problem_str, params, timeout_sec)
    except EnhspServiceError as e:
        logger.error("ENHSP service failed to start: %s", e)
        return {"success": False, "engine": "enhsp-service", "plan": [], "raw": "",
                "error": f"planner error: the ENHSP service failed to start: {e}"}
    if "service" not in str(result.get("error") or ""):
        _remember(key, result)
    return result


def solve_numeric_cheapest(domain_str: str, problem_str: str, *, params: str,
                           timeout_sec: float = _UP_TIMEOUT_SEC) -> Dict[str, Any]:
    """带 action cost 的数值问题（下层不排走路：数量是数值、两地的代价查表）交给常驻 ENHSP。"""
    return _solve_numeric_service(domain_str, problem_str, timeout_sec, params=params)


# ---------- unified-planning ----------

# ---------- 预热 ----------
#
# 两个引擎都是第一次用到才加载（Python 库、downward、JVM）。开机后头一回读盘很慢（量过：Fast Downward 23 秒、
# ENHSP 8 秒；热了都是 0.1 秒左右），不预热就全落在第一个要规划的 NPC 头上。

_WARM_CLASSICAL = (
    "(define (domain warm-up) (:requirements :strips) (:predicates (ready) (done)) "
    "(:action go :parameters () :precondition (ready) :effect (done)))",
    "(define (problem warm-up-p) (:domain warm-up) (:init (ready)) (:goal (done)))",
)
_WARM_NUMERIC = (
    "(define (domain warm-up) (:requirements :strips :numeric-fluents) (:predicates (done)) (:functions (n)) "
    "(:action go :parameters () :precondition (>= (n) 0) :effect (and (done) (increase (n) 1))))",
    "(define (problem warm-up-p) (:domain warm-up) (:init (= (n) 0)) (:goal (done)))",
)


def warm_up() -> Dict[str, Dict[str, Any]]:
    """两个引擎各解一道一步的小题，把该加载的都加载好。哪个不行只记日志，不抛。{引擎: {ok, seconds, error}}"""
    jobs = {"fast-downward": lambda: solve_cheapest(*_WARM_CLASSICAL)}
    if _ENHSP_SERVICE:  # 关掉常驻的话每次都新起 JVM，没有可预热的
        jobs["enhsp"] = lambda: _solve_numeric_service(*_WARM_NUMERIC)
    out: Dict[str, Dict[str, Any]] = {}
    for name, job in jobs.items():
        t0 = time.perf_counter()
        try:
            res = job()
            ok, error = bool(res.get("success")), str(res.get("error") or "")
        except Exception as e:  # noqa: BLE001
            ok, error = False, str(e)
        out[name] = {"ok": ok, "seconds": time.perf_counter() - t0, "error": error}
        if not ok:
            logger.warning("planner warm-up: %s failed: %s", name, error[:300])
    return out


def _solve_with_unified_planning(
    domain_str: str, problem_str: str, timeout: Optional[float] = None, planner_name: Optional[str] = None,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        from unified_planning.environment import Environment
    except ImportError as e:
        return {"success": False, "engine": "unified_planning", "plan": [],
                "raw": "", "error": f"unified-planning is not installed: {e}"}

    domain_path: Optional[str] = None
    problem_path: Optional[str] = None
    _scrub_debugpy_for_planner_child()
    try:
        # PDDLReader.parse_problem 需要文件路径，这里写到临时文件
        domain_fd = tempfile.NamedTemporaryFile(mode="w", suffix=".pddl",
                                                delete=False, encoding="utf-8")
        domain_fd.write(domain_str)
        domain_fd.close()
        domain_path = domain_fd.name

        problem_fd = tempfile.NamedTemporaryFile(mode="w", suffix=".pddl",
                                                 delete=False, encoding="utf-8")
        problem_fd.write(problem_str)
        problem_fd.close()
        problem_path = problem_fd.name

        # 每次求解用独立 Environment：UP 全局环境的表达式管理器不是线程安全的。
        # 例外：带 :metric 的问题（action cost）UP 的 PDDLReader 只能用全局环境
        # （它建 MinimizeActionCosts 时不传 environment），只好用全局环境、加锁一次一个。
        lock = _global_env_lock if ":metric" in problem_str else None
        if lock is not None:
            from unified_planning.shortcuts import get_environment

            lock.acquire()
            env = get_environment()
        else:
            env = Environment()
        env.credits_stream = None
        try:
            return _solve_parsed(env, domain_path, problem_path, domain_str, problem_str, timeout, planner_name, search)
        finally:
            if lock is not None:
                lock.release()
    except SystemExit as e:
        # Fast Downward driver 以 sys.exit(code) 结束；若被误导入到同进程则在此吞掉
        code = e.code
        return {
            "success": False,
            "engine": "unified_planning",
            "plan": [],
            "raw": "",
            "error": f"the planner exited unexpectedly ({code!r})",  # 常见于 Fast Downward；调用方会回退
        }
    except Exception as e:
        return {"success": False, "engine": "unified_planning", "plan": [],
                "raw": "", "error": f"planner error: {e}"}
    finally:
        _restore_env()
        for p in (domain_path, problem_path):
            if p and os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass


_global_env_lock = threading.Lock()


def _enhsp_class_cache() -> Optional[str]:
    """第一次用 ENHSP 前：给之后起的 JVM 加上 AppCDS 参数（JAVA_TOOL_OPTIONS，只加一次）。
    实测（营地买斧头 / 工地要 6 根木头）：334→297ms、1055→996ms。只用 C1 编译器对小问题更快、
    对大问题慢很多（996→1743ms），所以不用。返回归档路径；没开或找不到 ENHSP 就 None。"""
    global _cds_ready
    if not _ENHSP_CDS:
        return None
    with _env_lock:
        if _cds_ready:
            return os.environ.get("AITOWN3_ENHSP_CDS_FILE")
        _cds_ready = True
        try:
            from pathlib import Path

            import up_enhsp

            jar = Path(up_enhsp.__file__).parent / "ENHSP" / "enhsp.jar"
            st = jar.stat()
            cache = Path(os.environ.get("AITOWN3_CACHE_DIR") or (Path.home() / ".cache" / "aitown3"))
            cache.mkdir(parents=True, exist_ok=True)
            archive = str(cache / f"enhsp-{st.st_size}-{int(st.st_mtime)}.jsa")
        except Exception:  # noqa: BLE001
            return None
        old = os.environ.get("JAVA_TOOL_OPTIONS", "")
        if "SharedArchiveFile" not in old:
            # 自动生成 / 过期自动重建（JDK 19+）；更老的 JDK 认不出这些参数，忽略掉而不是起不来
            flags = f"-XX:+IgnoreUnrecognizedVMOptions -XX:+AutoCreateSharedArchive -XX:SharedArchiveFile={archive}"
            os.environ["JAVA_TOOL_OPTIONS"] = f"{old} {flags}".strip()
        os.environ["AITOWN3_ENHSP_CDS_FILE"] = archive
        return archive


def _own_sas_file(planner) -> None:
    """Fast Downward 的中间文件默认是当前目录下的 output.sas：几个人同时规划会互相盖掉（"no plan found"）。
    改成跟着这一次的 plan 文件走（在它自己的临时目录里）。"""
    base = getattr(planner, "_base_cmd", None)
    if base is not None:
        planner._base_cmd = lambda plan_file: base(plan_file) + ["--sas-file", f"{plan_file}.sas"]  # noqa: SLF001


def _solve_parsed(env, domain_path: str, problem_path: str, domain_str: str, problem_str: str,
                  timeout: Optional[float], planner_name: Optional[str], search: Optional[str] = None) -> Dict[str, Any]:
    from unified_planning.io import PDDLReader

    reader = PDDLReader(environment=env)
    problem = reader.parse_problem(domain_path, problem_path)

    # 让 unified-planning 自己挑可用引擎；找不到就抛 UPNoRequestedEngineAvailableException
    if planner_name:
        params = {"fast_downward_search_config": search} if search else {}
        planner_ctx = env.factory.OneshotPlanner(name=planner_name, params=params)
    elif ":numeric-fluents" in domain_str:
        # ENHSP 默认 hadd+gbfs 计划绕路很多；WAStar 基本同速但计划短一半
        _enhsp_class_cache()
        planner_ctx = env.factory.OneshotPlanner(name="enhsp", params={"params": _ENHSP_PARAMS})
    elif _FD_SEARCH:
        try:
            planner_ctx = env.factory.OneshotPlanner(
                name="fast-downward", params={"fast_downward_search_config": _FD_SEARCH})
        except Exception:  # noqa: BLE001  （没装 Fast Downward / 不支持这种问题：交给 UP 挑）
            planner_ctx = env.factory.OneshotPlanner(problem_kind=problem.kind)
    else:
        planner_ctx = env.factory.OneshotPlanner(problem_kind=problem.kind)
    import warnings

    with planner_ctx as planner, warnings.catch_warnings():
        _own_sas_file(planner)
        # 点名规划器时，UP 判断不了带 (dist ?l) 这种代价函数的问题它能不能解，会警告；实际能解
        warnings.simplefilter("ignore", UserWarning)
        result = planner.solve(problem, timeout=timeout)
        engine_used = getattr(planner, "name", "auto")

    if result.plan is None:
        if "TIMEOUT" in str(result.status):
            return {"success": False, "engine": f"up:{engine_used}", "plan": [],
                    "raw": str(result), "error": f"the planner {TIMEOUT_MARK} (over {timeout:.0f}s)"}
        broke = result.status.name in ("INTERNAL_ERROR", "MEMOUT")  # 引擎自己出的错，不是这题无解
        return {"success": False, "engine": f"up:{engine_used}", "plan": [],
                "raw": str(result), "error": f"planner error: {result.status.name}" if broke else NO_PLAN}

    case_map = _build_case_map(problem_str)
    steps: List[PlanStep] = []
    for action_inst in result.plan.actions:
        name = action_inst.action.name
        args = [_restore_case(str(p), case_map) for p in action_inst.actual_parameters]
        steps.append((name, args))

    return {
        "success": True,
        "engine": f"up:{engine_used}",
        "plan": steps,
        "raw": str(result.plan),
        "error": None,
    }


# ---------- 内置 BFS（兜底） ----------

_AT_RE = re.compile(r"\(\s*at\s+(\S+?)\s+(\S+?)\s*\)")
_ADJ_RE = re.compile(r"\(\s*adjacent\s+(\S+?)\s+(\S+?)\s*\)")
_GOAL_AT_RE = re.compile(r":goal\s+\(\s*at\s+(\S+?)\s+(\S+?)\s*\)\s*\)")


def _solve_with_bfs(domain_str: str, problem_str: str) -> Dict[str, Any]:
    """
    简化的兜底求解器：只处理 move-only 的纯寻路问题。
    解析 problem 中的 (at ?p ?l)、(adjacent ?l1 ?l2)、(:goal (at ?p ?l))，
    在邻接图上做 BFS，输出 move 序列。
    """
    if "move" not in domain_str:
        return {"success": False, "engine": "bfs", "plan": [], "raw": "",
                "error": "the fallback search only handles walking"}

    # 当前位置
    at_facts = _AT_RE.findall(problem_str)
    if not at_facts:
        return {"success": False, "engine": "bfs", "plan": [], "raw": "",
                "error": "the fallback search found no starting place"}

    # 邻接表
    adjacency: Dict[str, List[str]] = {}
    for a, b in _ADJ_RE.findall(problem_str):
        adjacency.setdefault(a, []).append(b)

    goal_match = _GOAL_AT_RE.search(problem_str)
    if not goal_match:
        return {"success": False, "engine": "bfs", "plan": [], "raw": "",
                "error": "the fallback search only handles getting somewhere"}
    goal_person, goal_loc = goal_match.group(1), goal_match.group(2)

    start_loc: Optional[str] = None
    for p, l in at_facts:
        if p == goal_person:
            start_loc = l
            break
    if start_loc is None:
        return {"success": False, "engine": "bfs", "plan": [], "raw": "",
                "error": f"the fallback search doesn't know where {goal_person} is"}

    if start_loc == goal_loc:
        return {"success": True, "engine": "bfs", "plan": [], "raw": "(empty)",
                "error": None}

    queue: deque = deque([(start_loc, [start_loc])])
    visited = {start_loc}
    while queue:
        cur, path = queue.popleft()
        for nxt in adjacency.get(cur, []):
            if nxt in visited:
                continue
            new_path = path + [nxt]
            if nxt == goal_loc:
                steps: List[PlanStep] = []
                for i in range(len(new_path) - 1):
                    from registry import act

                    steps.append((act("travel"), [goal_person, new_path[i], new_path[i + 1]]))
                return {"success": True, "engine": "bfs", "plan": steps,
                        "raw": " -> ".join(new_path), "error": None}
            visited.add(nxt)
            queue.append((nxt, new_path))

    return {"success": False, "engine": "bfs", "plan": [], "raw": "",
            "error": f"no way from {start_loc} to {goal_loc}"}


# ---------- 计划执行 ----------

def execute_plan(world, plan: List[PlanStep], registry=None) -> Tuple[bool, List[str]]:
    """
    用 ActionRegistry 把计划逐步落到 Neo4j。
    返回 (是否全部成功, 每步状态文本列表)。
    """
    if registry is None:
        from registry import get_registry
        registry = get_registry()

    logs: List[str] = []
    all_ok = True

    for step_idx, (action_name, args) in enumerate(plan, start=1):
        action = registry.get(action_name)
        if action is None:
            logs.append(f"[{step_idx}] 未知动作 {action_name}")
            all_ok = False
            continue

        # 把 PDDL 计划里的位置参数 (a, b, c, ...) 按动作 schema 映射到 kwargs
        kwargs = {}
        for param, value in zip(action.parameters, args):
            kwargs[param.name] = value

        ok, reason = registry.execute(world, action_name, **kwargs)
        flag = "OK  " if ok else "FAIL"
        logs.append(f"[{step_idx}] [{flag}] {action_name}({', '.join(args)}) -> {reason}")
        if not ok:
            all_ok = False
            break

    return all_ok, logs
