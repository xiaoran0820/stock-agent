"""给后端别的模块的 Python 接口（docs/tx-runtime-notes.md 第 2 节）。

    rt = getattr(deps.app.state, "runtime", None)
    res = rt.run("result = x * 2", {"x": 21})          # 一次性：新进程里跑，跑完扔掉
    with rt.session(label="quant.strategy") as s:      # 会话：变量留着，笔记本的内核就是它
        s.set("bars", df); s.execute("sig = bars.close.rolling(20).mean()", timeout=60); s.get("sig")
"""

from __future__ import annotations

import contextlib
import logging
import os
import platform
import sys
import threading
import time
from pathlib import Path

from . import codec
from .gate import OFF, WARNING, Gate
from .process import RunResult, RuntimeProblem, WorkerProcess, launch_command, worker_env

log = logging.getLogger(__name__)

MAX_CODE = 200_000              # 一段代码最长多少字节（UTF-8）
MAX_TIMEOUT = 600.0
DEFAULT_TIMEOUT = 30.0
MAX_PARALLEL = 4                # 一次性运行最多同时几个
SLOT_WAIT = 60.0                # 都占着时最多等多久
SPARE_IDLE = 600.0              # 备用进程闲置多久收掉
MAX_SESSIONS = 20


class RuntimeService:
    Problem = RuntimeProblem
    RunResult = RunResult

    def __init__(self, data_dir: Path, *, no_network: bool = False, spare: bool = True) -> None:
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "runtime"
        self.files_dir = self.root / "files"
        self.gate = Gate(self.root)
        self.no_network = no_network
        self.use_spare = spare
        self.site_dirs = lambda: []             # 装包（packages.py）接上以后换成它的：装过的包在哪（api.register 里换）
        self.switch_hooks: list = []            # 开关变了以后调用 hook(enabled)：内核、模块各自收拾
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_PARALLEL)
        self._spare: WorkerProcess | None = None
        self._spare_key = None
        self._filling = False
        self._last_run = time.monotonic()
        self._running: dict[int, WorkerProcess] = {}
        self._sessions: set[Session] = set()
        self._closed = False
        self._stop = threading.Event()
        self._janitor: threading.Thread | None = None

    # 状态 --------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self.gate.enabled

    def why_not(self) -> str | None:
        """现在不能跑的原因（一句中文），能跑时是 None。"""
        if self._closed:
            return "服务正在关闭"
        if not self.gate.enabled:
            return OFF
        return launch_command()[1]

    def check(self, request, *, need_enabled: bool = True, need_token: bool = True) -> None:
        """网页请求的门槛（第 1 节），不通过抛 HTTPException(403)。"""
        self.gate.check(request, need_enabled=need_enabled, need_token=need_token)

    def _require(self) -> None:
        why = self.why_not()
        if why:
            raise RuntimeProblem(why)

    def status(self, request=None) -> dict:
        why = self.why_not()
        now = time.time()
        with self._lock:
            sessions = [s.brief() for s in self._sessions]
            running = [{"label": p.label, "pid": p.pid, "seconds": round(now - p.started, 1)}
                       for p in self._running.values()]
            spare = self._spare is not None
        out = {
            **self.gate.settings(), "available": why is None, "why": why, "warning": WARNING,
            "python": platform.python_version(), "frozen": bool(getattr(sys, "frozen", False)),
            "launch_ready": launch_command()[0] is not None,
            "sessions": sessions, "running": running, "spare": spare,
        }
        if request is not None:
            out["local"] = self.gate.is_local(request)
        return out

    def set_settings(self, *, enabled: bool | None = None, allow_remote: bool | None = None) -> dict:
        before = self.gate.enabled
        new = self.gate.save(enabled=enabled, allow_remote=allow_remote)
        if before and not new["enabled"]:
            self.stop_all("运行环境被关掉了")
        if before != new["enabled"]:
            for hook in list(self.switch_hooks):
                try:
                    hook(new["enabled"])
                except Exception:                               # noqa: BLE001 —— 一处收拾不好不该挡住开关
                    log.exception("运行环境开关的回调出错")
        return new

    # 起进程 ------------------------------------------------------------------
    def _site_key(self) -> tuple:
        try:
            return tuple(str(p) for p in self.site_dirs())
        except Exception:                                       # noqa: BLE001
            log.exception("取装过的包的位置出错")
            return ()

    def spawn(self, *, label: str = "", preload_q: bool = False, warm: bool = False) -> WorkerProcess:
        """起一个工作进程（还没等它报到）。开关和安装包的检查由调用方做。"""
        command, why = launch_command()
        if command is None:
            raise RuntimeProblem(why)
        self.files_dir.mkdir(parents=True, exist_ok=True)
        args = ["--files", str(self.files_dir)]
        for folder in self._site_key():
            args += ["--site", folder]
        if preload_q:
            args.append("--preload-q")
        if warm:
            args.append("--warm")
        # 测试里起的进程一律断网（tests/conftest.py 的断网保护拦不到子进程）
        if self.no_network or os.environ.get("PYTEST_CURRENT_TEST"):
            args.append("--no-network")
        return WorkerProcess(command, args, worker_env(self.data_dir), self.files_dir, label)

    # 一次性运行 --------------------------------------------------------------
    def run(self, code: str, inputs: dict | None = None, *, returns=("result",), timeout: float | None = DEFAULT_TIMEOUT,
            label: str = "") -> RunResult:
        """在一个全新的进程里跑一段代码，跑完进程就扔掉。代码本身的错误、超时、崩溃都在返回值里，
        平台的问题（开关没开、起不了进程、inputs 传不过去）抛 Problem。"""
        self._require()
        code = _check_code(code)
        names = _check_returns(returns)
        if inputs is not None and (not isinstance(inputs, dict)
                                   or not all(isinstance(k, str) and k.isidentifier() for k in inputs)):
            raise RuntimeProblem("inputs 要是 {变量名: 值}")
        limit = _check_timeout(timeout)
        if not self._slots.acquire(timeout=SLOT_WAIT):
            raise RuntimeProblem(f"同时在跑的代码太多（最多 {MAX_PARALLEL} 段），稍后再试")
        proc = None
        try:
            proc = self._take_spare()
            if proc is None:
                proc = self.spawn(label=label)
                proc.wait_hello()
            proc.label = label or "run"
            with self._lock:
                self._running[id(proc)] = proc
            try:
                return proc.execute(code, inputs=inputs, returns=names, timeout=limit)
            except codec.CodecError as exc:
                raise RuntimeProblem(f"inputs 里有传不过去的值：{exc}") from exc
        finally:
            if proc is not None:
                with self._lock:
                    self._running.pop(id(proc), None)
                proc.kill()
            self._slots.release()
            self._last_run = time.monotonic()
            self._refill()

    # 备用进程 ----------------------------------------------------------------
    def _take_spare(self) -> WorkerProcess | None:
        with self._lock:
            proc, key, self._spare = self._spare, self._spare_key, None
        if proc is None:
            return None
        if not proc.alive or key != self._site_key():
            proc.kill()
            return None
        return proc

    def _refill(self) -> None:
        if not self.use_spare or self._closed or self.why_not():
            return
        with self._lock:
            if self._spare is not None or self._filling:
                return
            self._filling = True
        threading.Thread(target=self._fill, name="runtime-spare", daemon=True).start()
        self._ensure_janitor()

    def _fill(self) -> None:
        proc = None
        try:
            key = self._site_key()
            proc = self.spawn(label="备用", warm=True)
            proc.wait_hello()
        except RuntimeProblem as exc:
            log.warning("备用的工作进程起不来：%s", exc)
            proc = None
        with self._lock:
            self._filling = False
            if proc is not None and not self._closed and self.enabled and self._spare is None:
                self._spare, self._spare_key, proc = proc, key, None
        if proc is not None:
            proc.kill()

    def _ensure_janitor(self) -> None:
        with self._lock:
            if self._janitor is not None:
                return
            self._janitor = threading.Thread(target=self._sweep, name="runtime-janitor", daemon=True)
        self._janitor.start()

    def _sweep(self) -> None:
        while not self._stop.wait(30):
            if time.monotonic() - self._last_run > SPARE_IDLE:
                with self._lock:
                    proc, self._spare = self._spare, None
                if proc is not None:
                    proc.kill()

    def drop_spare(self) -> None:
        """装包、卸包以后：备用进程是之前起的，扔掉，下次用时再起新的。"""
        with self._lock:
            proc, self._spare = self._spare, None
        if proc is not None:
            proc.kill()

    def stale_sessions(self, since: float) -> list["Session"]:
        """since（time.time()）以前起的、进程还活着的会话：装包以后要重启才用得上新装的包。"""
        with self._lock:
            sessions = list(self._sessions)
        out = []
        for s in sessions:
            proc = s.proc
            if proc is not None and proc.alive and s.started is not None and s.started < since:
                out.append(s)
        return out

    # 会话 --------------------------------------------------------------------
    def session(self, label: str = "", *, preload_q: bool = False) -> "Session":
        """保留变量的会话。进程在第一次用到时才起；用完 close()，或者 with rt.session() as s:。"""
        self._require()
        with self._lock:
            if len(self._sessions) >= MAX_SESSIONS:
                raise RuntimeProblem(f"同时开着的会话太多（最多 {MAX_SESSIONS} 个），关掉一些再试")
            s = Session(self, label, preload_q)
            self._sessions.add(s)
        return s

    def _forget(self, s: "Session") -> None:
        with self._lock:
            self._sessions.discard(s)

    # 收拾 --------------------------------------------------------------------
    def stop_all(self, reason: str) -> None:
        """停掉所有工作进程：备用的、一次性的、会话的（会话本身还在，下次用时再起）。"""
        with self._lock:
            spare, self._spare = self._spare, None
            running = list(self._running.values())
            sessions = list(self._sessions)
        if spare is not None:
            spare.kill()
        for proc in running:
            proc.stop(reason)
        for s in sessions:
            s.shutdown(reason)

    def close(self) -> None:
        self._closed = True
        self._stop.set()
        self.stop_all("服务关了")
        with self._lock:
            sessions = list(self._sessions)
        for s in sessions:
            s.close()


class Session:
    """一个保留变量的工作进程。一次只做一件事（跑代码、放变量、取变量……排队）；interrupt、restart、close
    可以在别的线程里随时调。进程意外退出后，下次用时自动起一个新的（变量都没了，和 Jupyter 一样）。"""

    def __init__(self, service: RuntimeService, label: str, preload_q: bool) -> None:
        self._service = service
        self.label = label
        self.preload_q = preload_q
        self.proc: WorkerProcess | None = None
        self.hello: dict | None = None
        self.closed = False
        self.state = "none"                 # none / starting / idle / busy / dead
        self.message = ""                   # 最近一次出事的说明（意外退出、起不来）
        self.started: float | None = None
        self._lock = threading.RLock()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def brief(self) -> dict:
        proc = self.proc
        return {"label": self.label, "state": self.state, "pid": proc.pid if proc else None,
                "started": self.started}

    # 进程 --------------------------------------------------------------------
    def _proc(self) -> WorkerProcess:
        """调用方要拿着 self._lock。"""
        if self.closed:
            raise RuntimeProblem("会话已经关了")
        self._service._require()
        proc = self.proc
        if proc is not None and proc.alive:
            return proc
        if proc is not None:
            proc.kill()
        self.proc = None
        self.state = "starting"
        try:
            proc = self._service.spawn(label=self.label, preload_q=self.preload_q)
            self.hello = proc.wait_hello()
        except RuntimeProblem as exc:
            self.state, self.message = "dead", str(exc)
            raise
        if self.closed:
            proc.kill()
            raise RuntimeProblem("会话已经关了")
        self.proc, self.state, self.message, self.started = proc, "idle", "", time.time()
        return proc

    @contextlib.contextmanager
    def _turn(self, wait: float | None):
        if not self._lock.acquire(timeout=-1 if wait is None else wait):
            raise RuntimeProblem("正在跑代码，等它跑完再试")
        try:
            yield self._proc()
        finally:
            self._lock.release()

    def start(self) -> dict:
        """先把进程起好（不跑代码），返回它报到时说的话（Python 版本、q 载入的问题……）。"""
        with self._turn(None):
            return dict(self.hello or {})

    # 用 ----------------------------------------------------------------------
    def execute(self, code: str, *, timeout: float | None = None, on_output=None, on_event=None,
                allow_input: bool = False, filename: str | None = None) -> RunResult:
        """跑一段代码（笔记本的规矩：最后一行是表达式时它的值作为 execute_result 输出）。
        on_output(nbformat 的一条输出) 和 on_event(原始的帧) 在调用 execute 的线程里回调。"""
        code = _check_code(code)
        limit = None if timeout is None else _check_timeout(timeout)
        with self._turn(None) as proc:
            self.state = "busy"

            def relay(head: dict) -> None:
                if on_event is not None:
                    on_event(head)
                if on_output is not None:
                    if head.get("type") == "stream":
                        on_output({"output_type": "stream", "name": head.get("name"), "text": head.get("text", "")})
                    elif head.get("type") == "display":
                        on_output(head.get("output"))

            try:
                result = proc.execute(code, timeout=limit, mode="notebook", allow_input=allow_input,
                                      on_event=relay if (on_event or on_output) else None, filename=filename)
            finally:
                alive = proc.alive
                self.state = "idle" if alive else ("none" if proc.reason else "dead")
                if not alive:
                    self.proc = None
            if result.status == "crashed":
                self.message = (result.error or {}).get("text", "")
            if on_output is not None and result.outputs and result.outputs[-1].get("output_type") == "error":
                on_output(result.outputs[-1])
            return result

    def set(self, name: str, value, *, wait: float | None = None) -> None:
        if not (isinstance(name, str) and name.isidentifier()):
            raise ValueError("变量名不对")
        bufs: list = []
        try:
            obj, _ = codec.encode(value, bufs, strict=True)
        except codec.CodecError as exc:
            raise RuntimeProblem(f"这个值传不过去：{exc}") from exc
        with self._turn(wait) as proc:
            proc.request({"type": "set", "name": name, "value": obj}, bufs)

    def get(self, name: str, *, wait: float | None = None):
        """取回一个变量。没有这个变量抛 KeyError；取回来的类型见第 3 节（别的对象是 Unrepresentable）。"""
        with self._turn(wait) as proc:
            head, bufs = proc.request({"type": "get", "name": str(name)}, timeout=120)
        return codec.decode(head.get("value"), bufs)

    def variables(self, *, wait: float | None = None) -> list[dict]:
        with self._turn(wait) as proc:
            head, _ = proc.request({"type": "vars"})
        return list(head.get("variables") or [])

    def table(self, name: str, *, wait: float | None = 2.0):
        """一个变量的表格预览（DataFrame、Series、数组），别的类型是 None。"""
        with self._turn(wait) as proc:
            head, _ = proc.request({"type": "table", "name": str(name)})
        return head.get("table")

    # 停 ----------------------------------------------------------------------
    def interrupt(self) -> None:
        """中断正在跑的代码（同 Ctrl+C）。代码不理会中断时不会自动杀掉——要停就 restart()。"""
        proc = self.proc
        if proc is not None:
            proc.interrupt()

    def restart(self) -> dict:
        """杀掉进程，起一个新的（变量全没）。正在跑的那次 execute 返回 "interrupted"。"""
        self.shutdown("内核重启了，变量都没了")
        return self.start()

    def shutdown(self, reason: str = "停掉了") -> None:
        """杀掉进程但不关会话：下次用时再起。"""
        proc = self.proc
        if proc is not None:
            proc.stop(reason)
        with self._lock:
            if self.proc is proc:
                self.proc = None
            if self.state != "starting":
                self.state = "none"

    def close(self) -> None:
        self.closed = True
        proc = self.proc
        if proc is not None:
            proc.stop("会话关了")
        self.proc = None
        self.state = "none"
        self._service._forget(self)


def _check_code(code) -> str:
    if not isinstance(code, str):
        raise RuntimeProblem("code 要是一段文字")
    if len(code.encode("utf-8", errors="surrogatepass")) > MAX_CODE:
        raise RuntimeProblem(f"代码太长：最多 {MAX_CODE // 1000} KB")
    return code


def _check_returns(returns) -> list[str]:
    if returns is None:
        return []
    names = [returns] if isinstance(returns, str) else list(returns)
    for n in names:
        if not (isinstance(n, str) and n.isidentifier()):
            raise RuntimeProblem(f"returns 里的 {n!r} 不是变量名")
    return names


def _check_timeout(timeout) -> float:
    if timeout is None:
        return MAX_TIMEOUT
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        raise RuntimeProblem("timeout 要是秒数") from None
    if not value > 0:
        raise RuntimeProblem("timeout 要大于 0")
    return min(value, MAX_TIMEOUT)
