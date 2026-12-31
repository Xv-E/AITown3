"""
Prolog 引擎（SWI-Prolog，经 pyswip）——只负责「装规则、装事实、证明目标」，不认识任何玩法。

SWI-Prolog 的引擎不能被多个 Python 线程同时用（游戏里规划是并行的），所以全部查询交给
一个专门的工作线程排队执行。每次 solve() 的「换规则文件（如有变化）→ 换事实 → 证明」是一个整体，
中间不会被别的查询插进来。

    from prolog_engine import solve, fact
    rows = solve(files, [fact("g_node", "Person", "Ash")], "findall(P, g_node('Person', P), L)")

规则文件由调用方给出（见 rulebook.rule_files）；facts 由 load_facts/1 装入（rules_core.pl）。
solve_parts：事实分成几份（键 → 事实），只换和上一次不一样的那几份（一拍里不同的问题读的份数不同，
共用的那几份——比如所有人——不用每次重灌）；parts=None 不动已装的事实（只问规则本身的问题）。
callbacks：规则可以经 py_call(Name, Arg, Result) 回头问引擎（如感知：谁看得见谁），只在规则真的问到时才算，
同一次查询里同样的问题只算一次。
没装 SWI-Prolog 时抛 PrologUnavailable（安装方法见 README）。
"""

from __future__ import annotations

import atexit
import queue
import threading
from typing import Any, Dict, Iterable, List, Optional, Sequence


class PrologUnavailable(RuntimeError):
    pass


# 回调（py_call/3）要在初始化 Prolog 的同一个线程里注册，否则从工作线程回调会崩：
# 所以在导入本模块时一起导入 pyswip（它在导入时初始化 Prolog）并注册。
_callbacks: Dict[str, Any] = {}
_memo: Dict[Any, Any] = {}


def _py_call(name, arg, out):
    """Prolog 的 py_call(Name, Arg, Result)：交给当前查询的 callbacks（同一次查询内记住结果）。"""
    from pyswip import Atom

    key = (str(name), str(arg))
    fn = _callbacks.get(key[0])
    if fn is None:
        return False
    try:
        if key not in _memo:
            _memo[key] = [str(x) for x in (fn(key[1]) or [])]
        return out.unify([Atom(x) for x in _memo[key]])
    except Exception:  # noqa: BLE001
        return False


try:
    from pyswip import registerForeign

    registerForeign(_py_call, name="py_call", arity=3)
    _import_error: Optional[BaseException] = None
except BaseException as e:  # noqa: BLE001  没装 SWI-Prolog / pyswip
    _import_error = e


def atom(value: Any) -> str:
    """Python 值 → Prolog 字面量：数字、布尔（true/false）、列表、dict（SWI dict）原样，其余一律当带引号的原子。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"({value!r})" if value < 0 else repr(value)  # 括起来：'k'-(-9) 而不是 'k'--9
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(atom(v) for v in value) + "]"
    if isinstance(value, dict):
        return "_{" + ", ".join(f"{atom(str(k))}: {atom(v)}" for k, v in value.items()) + "}"
    text = "" if value is None else str(value)
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n") + "'"


def fact(name: str, *args: Any) -> str:
    return f"{name}({', '.join(atom(a) for a in args)})"


class _Engine:
    def __init__(self) -> None:
        self._jobs: "queue.Queue[tuple]" = queue.Queue()
        self._ready = threading.Event()
        self._error: Optional[BaseException] = None
        self._thread = threading.Thread(target=self._run, name="prolog", daemon=True)
        self._thread.start()
        self._ready.wait()
        if self._error is not None:
            raise PrologUnavailable(str(self._error)) from self._error
        atexit.register(self.shutdown)  # 比 pyswip 自己的退出钩子晚注册，所以先执行

    def shutdown(self) -> None:
        if self._thread.is_alive():
            reply: "queue.Queue[tuple]" = queue.Queue(maxsize=1)
            self._jobs.put(((), [], None, reply, None))
            reply.get(timeout=5)

    def _run(self) -> None:
        try:
            if _import_error is not None:
                raise _import_error
            from pyswip import Prolog

            prolog = Prolog()
        except BaseException as e:  # noqa: BLE001  pyswip 找不到 libswipl 时可能抛各种异常
            self._error = e
            self._ready.set()
            return
        self._ready.set()
        loaded: Sequence[str] = ()
        current: Dict[Any, tuple] = {}  # 已经灌进去的几份事实：一样的就不重灌
        while True:
            files, parts, goal, reply, job_callbacks = self._jobs.get()
            if goal is None:  # 退出：在本线程里收尾（否则退出时 SWI 会抱怨停不掉线程）
                from pyswip.core import PL_cleanup, PL_thread_self, _lib

                if PL_thread_self() == 1:  # 是本线程初始化的 Prolog：整个关掉
                    PL_cleanup(0)
                else:  # pyswip 先在别的线程导入过：只释放本线程的引擎，剩下的交给 pyswip
                    _lib.PL_thread_destroy_engine()
                reply.put((True, []))
                return
            _callbacks.clear()
            _callbacks.update(job_callbacks or {})
            _memo.clear()
            try:
                if tuple(files) != tuple(loaded):
                    _drop_extras(prolog, current.values())
                    for path in loaded:
                        list(prolog.query(f"unload_file({atom(path)})"))
                    loaded, current = (), {}
                    for path in files:
                        prolog.consult(path)
                    loaded = tuple(files)
                    list(prolog.query("load_facts([])"))
                if parts is not None:
                    before = list(current.values())
                    try:
                        _swap_parts(prolog, current, parts)
                    except BaseException:
                        current.clear()  # 换到一半出错：下次整个重灌
                        _drop_extras(prolog, before)
                        list(prolog.query("load_facts([])"))
                        raise
                reply.put((True, list(prolog.query(goal))))
            except BaseException as e:  # noqa: BLE001
                reply.put((False, e))

    def solve(self, files: Sequence[str], facts: Iterable[str], goal: str,
              callbacks: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        return self.solve_parts(files, {"": tuple(facts)}, goal, callbacks)

    def solve_parts(self, files: Sequence[str], parts: Optional[Dict[Any, Sequence[str]]], goal: str,
                    callbacks: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        reply: "queue.Queue[tuple]" = queue.Queue(maxsize=1)
        frozen = None if parts is None else {k: tuple(v) for k, v in parts.items()}
        self._jobs.put((tuple(files), frozen, goal, reply, callbacks))
        ok, value = reply.get()
        if not ok:
            raise value
        return value


def _drop_extras(prolog, parts: Iterable[Sequence[str]]) -> None:
    """撤掉问话附带的事实（has_use、relies……）：load_facts 只清图里读来的那几种（g_ 开头的），不撤它们就一直留着。"""
    extras = [f for v in parts for f in v if not f.startswith("g_")]
    if extras:
        list(prolog.query(f"retract_facts([{', '.join(extras)}])"))


def _swap_parts(prolog, current: Dict[Any, tuple], parts: Dict[Any, tuple]) -> None:
    """已装的事实换成 parts：不要了的、内容变了的撤掉，新的装上；没有一份留下时整个清掉重灌。"""
    stale = [k for k, v in current.items() if k not in parts or not (parts[k] is v or parts[k] == v)]
    fresh = [k for k in parts if k not in current or k in stale]
    if not stale and not fresh:
        return
    if len(stale) == len(current):
        _drop_extras(prolog, current.values())
        current.clear()
        list(prolog.query(f"load_facts([{', '.join(f for k in fresh for f in parts[k])}])"))
    else:
        gone = [f for k in stale for f in current.pop(k)]
        if gone:
            list(prolog.query(f"retract_facts([{', '.join(gone)}])"))
        new = [f for k in fresh for f in parts[k]]
        list(prolog.query(f"assert_facts([{', '.join(new)}])"))
    for k in fresh:
        current[k] = parts[k]


_engine: Optional[_Engine] = None
_failure: Optional[PrologUnavailable] = None
_lock = threading.Lock()


def engine() -> _Engine:
    global _engine, _failure
    with _lock:
        if _failure is not None:
            raise _failure
        if _engine is None:
            try:
                _engine = _Engine()
            except PrologUnavailable as e:
                _failure = e
                raise
        return _engine


def solve_parts(files: Sequence[str], parts: Optional[Dict[Any, Sequence[str]]], goal: str,
                callbacks: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """同 solve，事实分份给（只换变了的那几份）；parts=None 不动已装的事实。"""
    return engine().solve_parts(files, parts, goal, callbacks)


def solve(files: Sequence[str], facts: Iterable[str], goal: str,
          callbacks: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """用这组规则文件（有变化才重新加载）和这次的 facts 证明 goal；返回所有解（变量名 → 值）。
    callbacks：{名字: 函数(参数) -> [名字, ...]}，规则经 py_call/3 按需调用。"""
    return engine().solve(files, facts, goal, callbacks)
