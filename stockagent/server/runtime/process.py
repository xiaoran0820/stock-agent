"""服务这边的工作进程：怎么起（源码运行 / 安装包）、收发帧、中断、杀掉、去掉环境里的凭据。

一个 WorkerProcess 对应一个子进程。读线程按请求号把收到的帧分给等它的人（每个请求一个队列），
进程退出时给每个还在等的人发一个 `{"type": "_exit"}`。标准错误由另一个线程一直读着，只留最后 64 KB
（进程意外退出时附在说明里）。跑一段代码的整个来回（发 exec、收输出、超时先中断再杀）在 `execute()` 里，
一次性运行和会话都用它。
"""

from __future__ import annotations

import itertools
import logging
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from . import codec
from .worker import looks_secret

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[3]          # 项目根目录（里面有 stockagent/）
WORKER_FLAG = "--kanpan-runtime-worker"              # 和 packaging/desktop/launch.py 的 RUNTIME_WORKER_FLAG 一致
BOOT = ("import sys; sys.path.insert(0, sys.argv[1]); "
        "from stockagent.server.runtime.worker import main; raise SystemExit(main(sys.argv[2:]))")
STDERR_KEEP = 64 * 1024
HELLO_SECONDS = 60.0             # 起进程到它报到最多等多久（预载 q、预先 import pandas 要一会儿；Windows 的杀毒软件更慢）
GRACE_SECONDS = 2.0              # 中断以后多久还没停就杀掉
TEXT_LIMIT = 1_000_000           # RunResult 里 stdout、stderr 各留多少字（工作进程那边也按这个截）

_ids = itertools.count(1)


class RuntimeProblem(Exception):
    """平台的问题：开关没开、起不了工作进程、会话已经关了……消息是给人看的中文。"""


class WorkerGone(RuntimeProblem):
    pass


def launch_command() -> tuple[list[str] | None, str | None]:
    """(起工作进程的命令, 起不了的原因)。"""
    if getattr(sys, "frozen", False):
        main = sys.modules.get("__main__")
        if getattr(main, "RUNTIME_WORKER_FLAG", None) != WORKER_FLAG:
            return None, "这个安装包还不能跑 Python：安装包的入口还没接上工作进程。请从源码运行（./run.sh）。"
        return [sys.executable, WORKER_FLAG], None
    exe = sys.executable
    if not exe or not os.path.exists(exe):
        return None, "找不到 Python 解释器，起不了工作进程"
    return [exe, "-I", "-X", "utf8", "-c", BOOT, str(ROOT)], None


def worker_env(data_dir: Path, extra: dict | None = None) -> dict:
    """从服务的环境复制，去掉像凭据的变量（worker.looks_secret），加上工作进程要的几样。"""
    env = {k: v for k, v in os.environ.items() if not looks_secret(k)}
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONINSPECT"):
        env.pop(name, None)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "MPLBACKEND": "Agg",
                "STOCKAGENT_DATA_DIR": str(data_dir)})
    if extra:
        env.update(extra)
    return env


@dataclass
class RunResult:
    status: str                                     # ok / error / timeout / interrupted / crashed
    values: dict = field(default_factory=dict)
    missing: list = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    error: dict | None = None
    seconds: float = 0.0
    outputs: list = field(default_factory=list)     # 笔记本格式的输出（会话里用）
    execution_count: int | None = None
    variables: list | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def public(self) -> dict:
        """给接口返回用的：值换成能 JSON 化的预览。"""
        out = {"status": self.status, "ok": self.ok, "stdout": self.stdout, "stderr": self.stderr,
               "truncated": self.truncated, "error": self.error, "seconds": round(self.seconds, 4),
               "missing": list(self.missing), "values": {k: preview(v) for k, v in self.values.items()}}
        if self.execution_count is not None:
            out["execution_count"] = self.execution_count
        return out


def preview(value, limit: int = 2000):
    """一个值的 JSON 预览：数、字符串原样；数组和表给前 limit 个；别的给 repr。"""
    import math

    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    module = type(value).__module__ or ""
    try:
        if module.startswith("pandas") and hasattr(value, "to_json") and hasattr(value, "shape"):
            import json

            head = value.head(limit) if hasattr(value, "head") else value
            return {"type": type(value).__name__, "shape": list(value.shape),
                    "data": json.loads(head.to_json(orient="split", date_format="iso", default_handler=str))}
        if module.startswith("numpy") and hasattr(value, "tolist"):
            import numpy as np

            arr = np.asarray(value)
            items = [preview(x.item() if hasattr(x, "item") else x) for x in arr.ravel()[:limit]]
            return {"type": "ndarray", "dtype": str(arr.dtype), "shape": list(arr.shape), "data": items}
    except Exception:                                   # noqa: BLE001 —— 预览做不出来就给 repr
        pass
    if isinstance(value, (list, tuple)):
        return [preview(x) for x in list(value)[:limit]]
    if isinstance(value, dict):
        return {str(k): preview(v) for k, v in list(value.items())[:limit]}
    return codec.safe_repr(value)


class _Text:
    """攒 stdout / stderr，最多 limit 个字。"""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.parts: list[str] = []
        self.size = 0
        self.cut = False

    def add(self, text: str) -> None:
        room = self.limit - self.size
        if room <= 0:
            self.cut = self.cut or bool(text)
            return
        if len(text) > room:
            text, self.cut = text[:room], True
        self.parts.append(text)
        self.size += len(text)

    def text(self) -> str:
        return "".join(self.parts)


def _error(ename: str, text: str) -> dict:
    return {"ename": ename, "evalue": text, "line": None, "traceback": text.split("\n"), "text": text}


class WorkerProcess:
    def __init__(self, command: list[str], args: list[str], env: dict, cwd: Path, label: str = "") -> None:
        self.label = label
        self.hello: dict | None = None
        self.started = time.time()
        self.exit_code: int | None = None
        self.reason: str | None = None              # 是我们自己停掉的：为什么（关开关、重启内核……）
        self._waiters: dict = {}                    # 请求号 → 队列；"hello" 也是一个
        self._wlock = threading.Lock()              # 写管道
        self._qlock = threading.Lock()              # _waiters
        self._exited = False
        self._tail: deque = deque()
        self._tail_size = 0
        self._tail_lock = threading.Lock()
        self._hello_q = self._register("hello")
        kwargs: dict = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                        "env": env, "cwd": str(cwd)}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True      # 终端里的 Ctrl+C 不连带；杀的时候连它起的子进程一起
        try:
            self.proc = subprocess.Popen(command + args, **kwargs)
        except OSError as exc:
            raise RuntimeProblem(f"起不了工作进程：{exc}") from exc
        threading.Thread(target=self._read, name="runtime-read", daemon=True).start()
        threading.Thread(target=self._drain, name="runtime-stderr", daemon=True).start()

    @property
    def pid(self) -> int:
        return self.proc.pid

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None and not self._exited

    # 读 ----------------------------------------------------------------------
    def _register(self, key) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._qlock:
            if self._exited:
                q.put(({"type": "_exit", "code": self.exit_code}, []))
            else:
                self._waiters[key] = q
        return q

    def _unregister(self, key) -> None:
        with self._qlock:
            self._waiters.pop(key, None)

    def _read(self) -> None:
        stream = self.proc.stdout
        while True:
            try:
                frame = codec.read_frame(stream)
            except (codec.CodecError, OSError, ValueError) as exc:
                log.warning("工作进程 %s 的回应读不了：%s", self.pid, exc)
                self.kill(wait=False)
                frame = None
            if frame is None:
                break
            head = frame[0]
            key = "hello" if head.get("type") == "hello" else head.get("id")
            with self._qlock:
                q = self._waiters.get(key)
            if q is not None:
                q.put(frame)
        code = self.proc.wait()
        with self._qlock:
            self.exit_code, self._exited = code, True
            waiting = list(self._waiters.values())
            self._waiters.clear()
        for q in waiting:
            q.put(({"type": "_exit", "code": code}, []))

    def _drain(self) -> None:
        stream = self.proc.stderr
        while True:
            try:
                chunk = stream.read1(8192) if hasattr(stream, "read1") else stream.read(8192)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            with self._tail_lock:
                self._tail.append(chunk)
                self._tail_size += len(chunk)
                while self._tail_size > STDERR_KEEP and len(self._tail) > 1:
                    self._tail_size -= len(self._tail.popleft())

    def stderr_tail(self, limit: int = 3000) -> str:
        with self._tail_lock:
            data = b"".join(self._tail)
        return data.decode("utf-8", errors="replace")[-limit:]

    # 写 ----------------------------------------------------------------------
    def send(self, header: dict, bufs=()) -> None:
        with self._wlock:
            try:
                codec.write_frame(self.proc.stdin, header, bufs)
            except (BrokenPipeError, ConnectionError, OSError, ValueError) as exc:
                raise WorkerGone("工作进程已经退出了") from exc

    def interrupt(self) -> None:
        try:
            self.send({"type": "interrupt"})
        except WorkerGone:
            pass

    def kill(self, wait: bool = True) -> None:
        """杀掉进程（POSIX 上连它起的子进程一起，它们在同一个进程组里）。"""
        if self.proc.poll() is None:
            try:
                if os.name != "nt":
                    os.killpg(self.proc.pid, signal.SIGKILL)
                else:
                    self.proc.kill()
            except OSError:
                try:
                    self.proc.kill()
                except OSError:
                    pass
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        if wait:
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                log.warning("工作进程 %s 杀不掉", self.pid)

    def stop(self, reason: str) -> None:
        """我们自己要停：记下原因再杀。正在等它的 execute 返回 "interrupted"，说明就是这个原因。"""
        self.reason = reason
        self.kill()

    def close(self) -> None:
        """好好地关：让它自己退出，1 秒没退就杀。"""
        if self.proc.poll() is None:
            try:
                self.send({"type": "exit"})
                self.proc.wait(timeout=1)
            except (WorkerGone, subprocess.TimeoutExpired):
                pass
        self.kill()

    def wait_hello(self, timeout: float = HELLO_SECONDS) -> dict:
        try:
            head, _ = self._hello_q.get(timeout=timeout)
        except queue.Empty:
            self.kill()
            raise RuntimeProblem(f"工作进程 {timeout:.0f} 秒内没有报到。{self._why()}") from None
        finally:
            self._unregister("hello")
        if head.get("type") != "hello":
            time.sleep(0.05)                                    # 让读标准错误的线程把最后几行读完
            raise RuntimeProblem(f"工作进程一起来就退出了（退出码 {head.get('code')}）。{self._why()}")
        self.hello = head
        return head

    def _why(self) -> str:
        tail = self.stderr_tail(800).strip()
        return f"最后的错误输出：{tail}" if tail else ""

    # 一个来回 ----------------------------------------------------------------
    def request(self, header: dict, bufs=(), timeout: float = 30.0) -> tuple[dict, list]:
        """发一个非 exec 的请求（set / get / vars / table / ping），等它的回应。"""
        rid = next(_ids)
        q = self._register(rid)
        try:
            self.send({**header, "id": rid}, bufs)
            try:
                head, got = q.get(timeout=timeout)
            except queue.Empty:
                raise RuntimeProblem("工作进程没有回应") from None
        finally:
            self._unregister(rid)
        if head.get("type") == "_exit":
            raise WorkerGone(f"工作进程退出了（退出码 {head.get('code')}）")
        if head.get("type") == "fail":
            if head.get("missing"):
                raise KeyError(str(head.get("error")))
            raise RuntimeProblem(str(head.get("error")))
        return head, got

    def execute(self, code: str, *, inputs: dict | None = None, returns=(), timeout: float | None = None,
                mode: str = "plain", allow_input: bool = False, on_event=None, filename: str | None = None,
                cancel: threading.Event | None = None) -> RunResult:
        """发一段代码，收输出，直到它跑完、超时、被叫停或者进程退出。

        超时：先中断，GRACE_SECONDS 秒还没停就杀掉进程（status 都是 "timeout"）。
        cancel：调用方置位就中断，同样 GRACE_SECONDS 秒还没停就杀（status 是 "interrupted"）。
        on_event(头) 在调用 execute 的这个线程里回调：stream、display、input_request、input_done。
        inputs 编码不了时抛 codec.CodecError（调用方的错，进程没动）。"""
        rid = next(_ids)
        header = {"type": "exec", "id": rid, "code": code, "mode": mode, "returns": list(returns),
                  "allow_input": allow_input, "stream_limit": TEXT_LIMIT}
        if filename:
            header["filename"] = filename
        bufs: list = []
        if inputs:
            header["inputs"], _ = codec.encode(dict(inputs), bufs, strict=True)
        started = time.monotonic()
        stdout, stderr = _Text(TEXT_LIMIT + 200), _Text(TEXT_LIMIT + 200)
        outputs: list = []
        q = self._register(rid)
        try:
            try:
                self.send(header, bufs)
            except WorkerGone:
                return self._crashed(started, stdout, stderr, outputs)
            deadline = started + timeout if timeout else None
            stopping, kill_at = False, None
            while True:
                now = time.monotonic()
                waits = [t - now for t in ((None if stopping else deadline), kill_at) if t is not None]
                wait = max(0.0, min(waits)) if waits else None
                if cancel is not None and not stopping:
                    wait = 0.1 if wait is None else min(wait, 0.1)
                try:
                    head, got = q.get(timeout=wait)
                except queue.Empty:
                    now = time.monotonic()
                    if not stopping and ((cancel is not None and cancel.is_set())
                                         or (deadline is not None and now >= deadline)):
                        stopping, kill_at = True, now + GRACE_SECONDS
                        self.interrupt()
                    elif kill_at is not None and now >= kill_at:
                        self.kill()
                        cancelled = cancel is not None and cancel.is_set()
                        err = (_error("KeyboardInterrupt", "中断不了，已经强制停止，变量都没了") if cancelled
                               else _timeout_error(timeout, killed=True))
                        outputs.append(_error_output(err))
                        return RunResult("interrupted" if cancelled else "timeout", stdout=stdout.text(),
                                         stderr=stderr.text(), truncated=stdout.cut or stderr.cut, error=err,
                                         seconds=time.monotonic() - started, outputs=outputs)
                    continue
                kind = head.get("type")
                if kind == "_exit":
                    return self._crashed(started, stdout, stderr, outputs, head.get("code"))
                if kind == "stream":
                    name = "stdout" if head.get("name") == "stdout" else "stderr"
                    text = str(head.get("text", ""))
                    (stdout if name == "stdout" else stderr).add(text)
                    _add_stream(outputs, name, text)
                    if on_event:
                        on_event(head)
                elif kind in ("display", "input_request", "input_done"):
                    if kind == "display":
                        outputs.append(head.get("output"))
                    if on_event:
                        on_event(head)
                elif kind == "done":
                    timed_out = stopping and not (cancel is not None and cancel.is_set())
                    return self._done(head, got, started, stdout, stderr, outputs, timed_out, timeout)
                elif kind == "fail":
                    err = _error("RuntimeError", str(head.get("error")))
                    outputs.append(_error_output(err))
                    return RunResult("error", stdout=stdout.text(), stderr=stderr.text(), error=err,
                                     seconds=time.monotonic() - started, outputs=outputs)
        finally:
            self._unregister(rid)

    def _done(self, head, got, started, stdout, stderr, outputs, timed_out, timeout) -> RunResult:
        status, error = str(head.get("status")), head.get("error")
        if timed_out and status == "interrupted":
            status, error = "timeout", _timeout_error(timeout, killed=False)
        try:
            values = {k: codec.decode(v, got) for k, v in (head.get("values") or {}).items()}
        except codec.CodecError as exc:
            values, status = {}, "error"
            error = _error("ResultError", f"结果解不开：{exc}")
        if error and status != "ok":
            outputs.append(_error_output(error))
        dropped = head.get("dropped") or {}
        return RunResult(status, values=values, missing=list(head.get("missing") or []),
                         stdout=stdout.text(), stderr=stderr.text(),
                         truncated=bool(stdout.cut or stderr.cut or dropped.get("stdout") or dropped.get("stderr")),
                         error=error, seconds=time.monotonic() - started, outputs=outputs,
                         execution_count=head.get("count"), variables=head.get("variables"))

    def _crashed(self, started, stdout, stderr, outputs, code=None) -> RunResult:
        if code is None:
            try:
                code = self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                code = None
        if self.reason:
            error = _error("KeyboardInterrupt", self.reason)
            outputs.append(_error_output(error))
            return RunResult("interrupted", stdout=stdout.text(), stderr=stderr.text(), error=error,
                             seconds=time.monotonic() - started, outputs=outputs)
        time.sleep(0.05)                                        # 让读标准错误的线程把最后几行读完
        tail = self.stderr_tail(1500).strip()
        text = f"工作进程意外退出（退出码 {code}），变量都没了。" + (f"\n最后的错误输出：\n{tail}" if tail else "")
        error = _error("WorkerExited", text)
        error["evalue"] = f"工作进程意外退出（退出码 {code}）"
        outputs.append(_error_output(error))
        return RunResult("crashed", stdout=stdout.text(), stderr=stderr.text(), error=error,
                         seconds=time.monotonic() - started, outputs=outputs)


def _timeout_error(timeout, killed: bool) -> dict:
    text = f"超过 {timeout:g} 秒还没跑完，" + ("中断不了，已经强制停止" if killed else "已经中断")
    return _error("Timeout", text)


def _error_output(error: dict) -> dict:
    return {"output_type": "error", "ename": error.get("ename"), "evalue": error.get("evalue"),
            "traceback": list(error.get("traceback") or []), "line": error.get("line")}


def _add_stream(outputs: list, name: str, text: str) -> None:
    if outputs and outputs[-1].get("output_type") == "stream" and outputs[-1].get("name") == name:
        outputs[-1]["text"] += text
    else:
        outputs.append({"output_type": "stream", "name": name, "text": text})
