"""把研究模块的各部分装在一起：库、数据仓、后台任务。路由（api.py）和测试都从这里拿。"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Callable

from .common import CONCLUSION, DISCLAIMER, ResearchError, parse_day
from .db import ResearchDB
from .jobs import JobRunner
from .warehouse import DEFAULT_START, Bars, Warehouse, catalog


class Research:
    def __init__(self, data_dir: Path, *, fetch: Callable[[str, date], Bars] | None = None,
                 members=None, quotes=None, pause: float | None = None, retry_waits: tuple | None = None,
                 lanes: dict | None = None) -> None:
        self.root = Path(data_dir) / "research"
        self.db = ResearchDB(self.root / "research.db")
        kw = {}
        if fetch is not None:
            kw["fetch"] = fetch
        if members is not None:
            kw["members"] = members
        if quotes is not None:
            kw["quotes"] = quotes
        if pause is not None:
            kw["pause"] = pause
        if retry_waits is not None:
            kw["retry_waits"] = retry_waits
        self.warehouse = Warehouse(self.root, self.db, **kw)
        self.jobs = JobRunner(lanes)

    def close(self) -> None:
        self.jobs.close()
        self.db.close()

    # ---- 数据仓 ----
    def start_download(self, pool_id: str, start: str = "", name: str = "", symbols: list[str] | None = None) -> dict:
        pool = self.warehouse.prepare_download(pool_id, start or None, symbols, name)
        est = self.warehouse.estimate(pool, parse_day(pool["start"]))
        if est["bytes"] * 2 > est["free_bytes"]:
            raise ResearchError(f"磁盘剩余空间不够：估计要 {est['bytes'] / 1e6:.0f} MB，只剩 {est['free_bytes'] / 1e6:.0f} MB")
        job = self.jobs.submit("download", f"下载 {pool['name']} 的日线", lambda job: self.warehouse.download(job, pool["id"]),
                               lane="download", params={"pool": pool["id"], "start": pool["start"]},
                               key=f"download:{pool['id']}")
        return {"job": job.public(), "estimate": est, "pool": {"id": pool["id"], "name": pool["name"]}}

    def meta(self) -> dict:
        return {
            "pools": [{"id": p.id, "name": p.name, "market": p.market, "kind": p.kind, "help": p.help}
                      for p in catalog()],
            "default_start": DEFAULT_START,
            "disclaimer": DISCLAIMER,
            "conclusion": CONCLUSION,
        }
