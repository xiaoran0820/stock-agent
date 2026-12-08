"""笔记本的内核：每个笔记本一个会话（service.Session），跑的格子排队，事件用长轮询交给页面。

规矩（docs/tx-runtime-notes.md 第 5 节）：第一次跑格子时启动；一格出错、被中断，排在后面的不跑（Jupyter 也这样）；
中断只发中断，不理中断的代码要"重启"才停；内核意外退出时写明退出码和最后几行错误输出，下次跑格子时起一个新的。
状态机和"出事时附上标准错误的最后几行"的做法参考了 TalyxTerminal 的 modules/quant/backend/kernels.py（Apache-2.0），
这里不用 Jupyter 的内核协议，用的是运行环境自己的工作进程。

事件带序号；页面拿 `after`（看到的最后一个序号）和 `epoch`（内核这一辈子的编号，服务重启就变）来取，
漏了（太旧、被丢掉、换了 epoch）就给一份完整的快照让页面重画。
"""

from __future__ import annotations

import itertools
import json
import logging
import re
import secrets
import threading
import time
from collections import deque

from .process import RuntimeProblem

log = logging.getLogger(__name__)

EVENT_KEEP = 2000               # 留多少条事件
EVENT_BYTES = 64 * 1024 * 1024  # 留的事件合计最多多大
MAX_WAIT = 25.0                 # 长轮询最多等多久
AI_WAIT = 120.0                 # 助手跑一格最多等多久（Talyx 的 notebook_routes 也是 120 秒）
MAX_QUEUE = 200
CELL_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _size(obj) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    except (TypeError, ValueError):
        return 1000


class Kernel:
    def __init__(self, manager: "KernelManager", nb_id: str, name: str) -> None:
        self.manager = manager
        self.nb_id = nb_id
        self.name = name
        self.epoch = secrets.token_hex(4)
        self.session = None
        self.state = "none"             # none / starting / idle / busy / restarting / dead
        self.message = ""
        self.q_problem: str | None = None
        self.python: str | None = None
        self._cond = threading.Condition()          # 内部是 RLock：拿着它也能 _emit
        self._events: deque = deque()
        self._bytes = 0
        self._seq = 0
        self._queue: deque = deque()                # (cell, run, code)
        self._running: dict | None = None
        self._input: dict | None = None
        self._outputs: dict[str, dict] = {}         # 格子 → 这次会话里最近一次跑的结果
        self._variables: list = []
        self._thread: threading.Thread | None = None
        self._runs = itertools.count(1)
        self._finished: dict[int, threading.Event] = {}
        self._restarting = False
        self.closed = False

    # 事件 --------------------------------------------------------------------
    def _emit(self, event: dict) -> None:
        with self._cond:
            self._seq += 1
            event = {"seq": self._seq, **event}
            size = _size(event) if event["type"] == "output" else 200
            self._events.append((event, size))
            self._bytes += size
            while len(self._events) > 1 and (len(self._events) > EVENT_KEEP or self._bytes > EVENT_BYTES):
                _, old = self._events.popleft()
                self._bytes -= old
            self._cond.notify_all()

    def _set_state(self, state: str, message: str | None = None) -> None:
        with self._cond:
            if message is not None:
                self.message = message
            if state == self.state and message is None:
                return
            self.state = state
            self._emit({"type": "state", "state": state, "message": self.message})

    def events(self, after: int, wait: float = 0.0, epoch: str | None = None) -> dict:
        deadline = time.monotonic() + max(0.0, min(float(wait), MAX_WAIT))
        with self._cond:
            if epoch == self.epoch and 0 <= after <= self._seq:
                while self._seq <= after and not self.closed:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self._cond.wait(left)
                first = self._events[0][0]["seq"] if self._events else self._seq + 1
                if after >= first - 1:
                    return {"epoch": self.epoch, "seq": self._seq, "state": self.state,
                            "events": [e for e, _ in self._events if e["seq"] > after]}
            return {"epoch": self.epoch, "seq": self._seq, "state": self.state, "reset": True,
                    "snapshot": self.snapshot()}

    def snapshot(self) -> dict:
        with self._cond:
            return {
                "epoch": self.epoch, "seq": self._seq, "state": self.state, "message": self.message,
                "q_problem": self.q_problem, "python": self.python,
                "running": dict(self._running) if self._running else None,
                "queued": [{"cell": c, "run": r} for c, r, _ in self._queue],
                "outputs": {cell: {**info, "outputs": list(info["outputs"])} for cell, info in self._outputs.items()},
                "variables": list(self._variables),
                "input": ({k: self._input[k] for k in ("cell", "prompt", "password")} if self._input else None),
            }

    # 跑格子 ------------------------------------------------------------------
    def execute(self, cell: str, code: str) -> dict:
        if not (isinstance(cell, str) and CELL_RE.match(cell)):
            raise RuntimeProblem("格子的编号不对")
        if not isinstance(code, str):
            raise RuntimeProblem("code 要是一段文字")
        self.manager.service._require()
        with self._cond:
            if self.closed:
                raise RuntimeProblem("这个笔记本已经删掉了")
            if len(self._queue) >= MAX_QUEUE:
                raise RuntimeProblem(f"排队的格子太多（最多 {MAX_QUEUE} 格）")
            run = next(self._runs)
            self._finished[run] = threading.Event()
            self._queue.append((cell, run, code))
            self._emit({"type": "queued", "cell": cell, "run": run})
            if self._thread is None:
                self._thread = threading.Thread(target=self._runner, name=f"kernel-{self.nb_id}", daemon=True)
                self._thread.start()
        return {"cell": cell, "run": run}

    def _runner(self) -> None:
        while True:
            with self._cond:
                if not self._queue or self.closed:
                    self._thread = None
                    return
                cell, run, code = self._queue.popleft()
                self._running = {"cell": cell, "run": run}
                self._outputs[cell] = {"run": run, "outputs": [], "count": None, "status": "running", "seconds": None}
                self._emit({"type": "started", "cell": cell, "run": run})
            try:
                self._run_one(cell, run, code)
            except Exception:                                   # noqa: BLE001 —— 这里出错也不能让排队的格子卡死
                log.exception("笔记本内核跑格子出错")
                self._finish(cell, run, "error", None, 0.0, {
                    "output_type": "error", "ename": "InternalError", "evalue": "运行环境内部出错，详情在服务的日志里",
                    "traceback": ["运行环境内部出错，详情在服务的日志里"], "line": None})

    def _session(self):
        if self.session is None or self.session.closed:
            self.session = self.manager.service.session(label=f"笔记本：{self.name}", preload_q=True)
        return self.session

    def _start(self) -> None:
        """进程还没起（或者上次崩了）就起一个。"""
        session = self._session()
        proc = session.proc
        if proc is not None and proc.alive:
            return
        crashed = self.state == "dead"
        self._set_state("starting", "")
        hello = session.start()
        with self._cond:
            self.q_problem = hello.get("q")
            self.python = hello.get("python")
            if crashed:
                self._variables = []
                self._emit({"type": "variables", "variables": []})
        self._set_state("idle", "")

    def _run_one(self, cell: str, run: int, code: str) -> None:
        try:
            self._start()
            self._set_state("busy")
            result = self._session().execute(code, allow_input=True, on_event=lambda head: self._frame(cell, run, head))
        except RuntimeProblem as exc:
            with self._cond:
                dead = not self._restarting
            if dead:
                self._set_state("dead" if self.manager.service.why_not() is None else "none", str(exc))
            self._finish(cell, run, "error", None, 0.0, {
                "output_type": "error", "ename": "RuntimeProblem", "evalue": str(exc), "traceback": [str(exc)], "line": None})
            return
        error = result.outputs[-1] if result.status != "ok" and result.outputs and \
            result.outputs[-1].get("output_type") == "error" else None
        status = {"ok": "ok", "interrupted": "interrupted"}.get(result.status, "error")
        if result.variables is not None:
            with self._cond:
                self._variables = list(result.variables)
                self._emit({"type": "variables", "variables": self._variables})
        self._finish(cell, run, status, result.execution_count, result.seconds, error)
        with self._cond:
            restarting = self._restarting
        if restarting:
            return
        if result.status == "crashed":
            with self._cond:
                self._variables = []
                self._emit({"type": "variables", "variables": []})
            self._set_state("dead", (result.error or {}).get("text") or "内核意外退出了")
        else:
            session = self.session
            alive = session is not None and session.proc is not None and session.proc.alive
            self._set_state("idle" if alive else "none")

    def _frame(self, cell: str, run: int, head: dict) -> None:
        kind = head.get("type")
        if kind == "stream":
            self._output(cell, run, {"output_type": "stream", "name": head.get("name"), "text": head.get("text", "")})
        elif kind == "display":
            self._output(cell, run, head.get("output") or {})
        elif kind == "input_request":
            with self._cond:
                self._input = {"cell": cell, "rid": head.get("id"), "prompt": str(head.get("prompt", ""))[:2000],
                               "password": bool(head.get("password"))}
                self._emit({"type": "input_request", "cell": cell, "prompt": self._input["prompt"],
                            "password": self._input["password"]})
        elif kind == "input_done":
            with self._cond:
                self._input = None
                self._emit({"type": "input_done", "cell": cell})

    def _output(self, cell: str, run: int, output: dict) -> None:
        with self._cond:
            info = self._outputs.get(cell)
            if info is not None and info["run"] == run:
                outs = info["outputs"]
                if output.get("output_type") == "stream" and outs and outs[-1].get("output_type") == "stream" \
                        and outs[-1].get("name") == output.get("name"):
                    outs[-1] = {**outs[-1], "text": outs[-1]["text"] + output.get("text", "")}
                else:
                    outs.append(output)
            self._emit({"type": "output", "cell": cell, "run": run, "output": output})

    def _finish(self, cell: str, run: int, status: str, count, seconds: float, error: dict | None,
                reason: str | None = None) -> None:
        with self._cond:
            if error is not None:
                self._output(cell, run, error)
            info = self._outputs.get(cell)
            if info is not None and info["run"] == run:
                info.update(status=status, count=count, seconds=round(seconds or 0.0, 3))
            if self._running and self._running.get("run") == run:
                self._running = None
            if self._input and self._input.get("cell") == cell:
                self._input = None
                self._emit({"type": "input_done", "cell": cell})
            event = {"type": "done", "cell": cell, "run": run, "status": status, "count": count,
                     "seconds": round(seconds or 0.0, 3)}
            if reason:
                event["reason"] = reason
            self._emit(event)
            done = self._finished.pop(run, None)
            queued, why = [], ""
            if status != "ok":
                queued, self._queue = list(self._queue), deque()
                why = {"interrupted": "前面的格子被中断了，这一格没有跑"}.get(status, "前面的格子出错了，这一格没有跑")
        if done is not None:
            done.set()
        for c, r, _ in queued:
            self._cancel(c, r, why)

    def _cancel(self, cell: str, run: int, reason: str) -> None:
        with self._cond:
            self._outputs[cell] = {"run": run, "outputs": [], "count": None, "status": "cancelled", "seconds": None}
            self._emit({"type": "done", "cell": cell, "run": run, "status": "cancelled", "count": None,
                        "seconds": 0.0, "reason": reason})
            done = self._finished.pop(run, None)
        if done is not None:
            done.set()

    def _drop_queue(self, reason: str) -> None:
        with self._cond:
            queued, self._queue = list(self._queue), deque()
        for c, r, _ in queued:
            self._cancel(c, r, reason)

    # 控制 --------------------------------------------------------------------
    def interrupt(self) -> None:
        self._drop_queue("前面的格子被中断了，这一格没有跑")
        session = self.session
        if session is not None:
            session.interrupt()

    def restart(self) -> dict:
        self.manager.service._require()
        with self._cond:
            self._restarting = True
        try:
            self._drop_queue("内核重启了，这一格没有跑")
            self._set_state("restarting", "")
            session = self._session()
            hello = session.restart()
            with self._cond:
                self.q_problem = hello.get("q")
                self.python = hello.get("python")
                self._variables = []
                self._emit({"type": "variables", "variables": []})
        except RuntimeProblem as exc:
            self._set_state("dead", str(exc))
            raise
        finally:
            with self._cond:
                self._restarting = False
        self._set_state("idle", "")
        return self.snapshot()

    def stop(self, reason: str = "内核停掉了") -> None:
        """停掉进程（变量没了），笔记本还在；下次跑格子时再起。"""
        self._drop_queue(reason + "，这一格没有跑")
        with self._cond:
            self._restarting = True
        try:
            if self.session is not None:
                self.session.shutdown(reason)
        finally:
            with self._cond:
                self._restarting = False
                self._variables = []
                self._emit({"type": "variables", "variables": []})
        self._set_state("none", reason)

    def reply(self, cell: str, value: str) -> None:
        with self._cond:
            waiting = self._input
            if not waiting or waiting["cell"] != cell:
                raise RuntimeProblem("这一格没有在等输入")
        proc = self.session.proc if self.session is not None else None
        if proc is None:
            raise RuntimeProblem("内核没有在跑")
        proc.send({"type": "input_reply", "id": waiting["rid"], "value": str(value)[:100_000]})

    def table(self, name: str):
        if self.session is None or self.session.proc is None:
            raise RuntimeProblem("内核没有在跑")
        return self.session.table(name)

    def wait(self, run: int, timeout: float) -> bool:
        with self._cond:
            done = self._finished.get(run)
        return True if done is None else done.wait(timeout)

    def result(self, cell: str) -> dict | None:
        with self._cond:
            info = self._outputs.get(cell)
            return None if info is None else {**info, "outputs": list(info["outputs"])}

    def close(self) -> None:
        self._drop_queue("笔记本删掉了")
        with self._cond:
            self.closed = True
            self._cond.notify_all()
        if self.session is not None:
            self.session.close()

    def brief(self) -> dict:
        with self._cond:
            return {"id": self.nb_id, "name": self.name, "state": self.state,
                    "running": dict(self._running) if self._running else None, "queued": len(self._queue)}


class KernelManager:
    def __init__(self, service, notebooks) -> None:
        self.service = service
        self.notebooks = notebooks
        self._lock = threading.Lock()
        self._kernels: dict[str, Kernel] = {}
        service.switch_hooks.append(self._switched)

    def get(self, nb_id: str, *, create: bool = True) -> Kernel | None:
        with self._lock:
            kernel = self._kernels.get(nb_id)
        if kernel is not None or not create:
            return kernel
        nb, _ = self.notebooks.read(nb_id)                     # 没有这个笔记本时抛 NotFound
        name = nb["metadata"]["kanpan"]["name"]
        with self._lock:
            kernel = self._kernels.get(nb_id)
            if kernel is None:
                kernel = self._kernels[nb_id] = Kernel(self, nb_id, name)
            return kernel

    def rename(self, nb_id: str, name: str) -> None:
        kernel = self.get(nb_id, create=False)
        if kernel is not None:
            kernel.name = name
            if kernel.session is not None:
                kernel.session.label = f"笔记本：{name}"

    def drop(self, nb_id: str) -> None:
        with self._lock:
            kernel = self._kernels.pop(nb_id, None)
        if kernel is not None:
            kernel.close()

    def all(self) -> list[Kernel]:
        with self._lock:
            return list(self._kernels.values())

    def _switched(self, enabled: bool) -> None:
        if not enabled:
            for kernel in self.all():
                kernel.stop("运行环境被关掉了")

    def close(self) -> None:
        for kernel in self.all():
            kernel.close()
