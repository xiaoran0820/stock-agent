"""后台任务：耗时的下载和计算放在这里跑，接口只登记、查进度、取消，不阻塞别的请求。

两条线：`download`（联网取数，一次一个，免得对数据源太密）和 `compute`（本机计算，两个并行）。
任务函数收到一个 `Job`，自己报进度（`job.progress`），隔一会儿看一眼要不要停（`job.check()`；
要等待时用 `job.sleep(秒)`，停的时候能马上醒）。结果放在内存里，留最近 `KEEP` 个。
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from .common import ResearchError, jsonable, now_iso

log = logging.getLogger(__name__)

LANES = {"download": 1, "compute": 2}
KEEP = 60                    # 内存里留多少个任务（含结果）


class Cancelled(Exception):
    """任务被叫停了。"""


class Job:
    def __init__(self, kind: str, title: str, lane: str, params: dict | None = None, key: str = "") -> None:
        self.id = uuid.uuid4().hex[:12]
        self.kind, self.title, self.lane, self.key = kind, title, lane, key
        self.params = dict(params or {})
        self.state = "queued"            # queued | running | done | failed | cancelled
        self.done, self.total = 0, 0
        self.stage, self.message = "", ""
        self.created_at, self.started_at, self.finished_at = now_iso(), None, None
        self.result: Any = None
        self.error = ""
        self.error_detail: dict | None = None       # Python 代码出错时：行号、那一行、调用栈（pycode.CodeError）
        self._t0 = time.monotonic()
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._finished = threading.Event()

    # ---- 任务函数用 ----
    def progress(self, done: int | None = None, total: int | None = None, stage: str | None = None,
                 message: str | None = None) -> None:
        with self._lock:
            if done is not None:
                self.done = int(done)
            if total is not None:
                self.total = int(total)
            if stage is not None:
                self.stage = stage
            if message is not None:
                self.message = message

    def check(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def sleep(self, seconds: float) -> None:
        if self._cancel.wait(max(0.0, seconds)):
            raise Cancelled()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # ---- 外面用 ----
    def wait(self, timeout: float | None = None) -> bool:
        return self._finished.wait(timeout)

    def public(self, with_result: bool = False) -> dict:
        with self._lock:
            out = {"id": self.id, "kind": self.kind, "title": self.title, "state": self.state,
                   "done": self.done, "total": self.total, "stage": self.stage, "message": self.message,
                   "created_at": self.created_at, "started_at": self.started_at, "finished_at": self.finished_at,
                   "elapsed_s": round(time.monotonic() - self._t0, 1), "error": self.error, "params": self.params}
            if self.error_detail:
                out["error_detail"] = self.error_detail
        if with_result:
            res = self.result
            if isinstance(res, dict):                 # "_" 开头的是整张大表，只给导出用，不随结果发给页面
                res = {k: v for k, v in res.items() if not str(k).startswith("_")}
            out["result"] = res
        return out


class JobRunner:
    def __init__(self, lanes: dict[str, int] | None = None) -> None:
        self._pools = {name: ThreadPoolExecutor(max_workers=n, thread_name_prefix=f"research-{name}")
                       for name, n in (lanes or LANES).items()}
        self._jobs: "OrderedDict[str, Job]" = OrderedDict()
        self._lock = threading.Lock()
        self._closed = False

    def submit(self, kind: str, title: str, fn: Callable[[Job], Any], *, lane: str = "compute",
               params: dict | None = None, key: str = "", on_done: Callable[[Job], None] | None = None) -> Job:
        """登记一个任务。key 相同的任务还在排队或在跑时，不再登记新的，直接返回那一个。"""
        if lane not in self._pools:
            raise ValueError(f"没有这条线：{lane}")
        with self._lock:
            if self._closed:
                raise ResearchError("服务正在关闭，任务没有登记")
            if key:
                for job in self._jobs.values():
                    if job.key == key and job.state in ("queued", "running"):
                        return job
            job = Job(kind, title, lane, params, key)
            self._jobs[job.id] = job
            self._prune()
        self._pools[lane].submit(self._run, job, fn, on_done)
        return job

    def _run(self, job: Job, fn: Callable[[Job], Any], on_done) -> None:
        try:
            if job.cancelled:
                raise Cancelled()
            with job._lock:
                job.state, job.started_at = "running", now_iso()
            result = jsonable(fn(job))                               # numpy 的数换成 JSON 认得的，接口直接能回
            with job._lock:
                job.result, job.state = result, "done"
        except Cancelled:
            with job._lock:
                job.state, job.message = "cancelled", job.message or "已停止"
        except ResearchError as exc:
            with job._lock:
                job.state, job.error = "failed", str(exc)
                job.error_detail = getattr(exc, "detail", None)
        except Exception as exc:                                     # noqa: BLE001 —— 任务出错只记在任务上，不拖垮服务
            log.exception("研究任务 %s（%s）出错", job.id, job.kind)
            with job._lock:
                job.state, job.error = "failed", f"出错了：{type(exc).__name__}: {exc}"[:400]
        finally:
            with job._lock:
                job.finished_at = now_iso()
            if on_done is not None:
                try:
                    on_done(job)
                except Exception:                                    # noqa: BLE001
                    log.exception("研究任务 %s 的收尾出错", job.id)
            job._finished.set()

    def _prune(self) -> None:
        while len(self._jobs) > KEEP:
            oldest = next((j for j in self._jobs.values() if j.state not in ("queued", "running")), None)
            if oldest is None:
                break
            self._jobs.pop(oldest.id, None)

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, kind: str | None = None) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        return [j for j in reversed(jobs) if kind is None or j.kind == kind]

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or job.state not in ("queued", "running"):
            return False
        job._cancel.set()
        if job.state == "queued":
            job.message = "已停止"
        return True

    def close(self) -> None:
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
        for job in jobs:
            job._cancel.set()
        for pool in self._pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
