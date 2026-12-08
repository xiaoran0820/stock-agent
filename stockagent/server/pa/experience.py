"""经验库（终端版方案 5.5）：按周期位置分桶，数带计划的记录后来怎样了。只读库里已经跟踪出的结果，不联网。

成功 = 到了止盈；失败 = 打到止损；作废或到期 = 没触发就失效、挂单到期、成交后拿满根数了结；
还在跟踪 = 等待触发、已成交还拿着、或者还没跟踪过（再分析一次同一只股票、或者打开这条记录的跟踪，会刷新）。
AI 模式会把最近的几条案例带进提示词（第三部分）。
"""

from __future__ import annotations

from . import texts
from .db import PaStore

BUCKET = {"target": "success", "stopped": "failure", "expired": "expired", "invalidated": "expired",
          "waiting": "pending", "triggered": "pending", None: "pending", "unknown": "pending"}
CASES = 30


def experience(store: PaStore) -> dict:
    rows = store.experience_rows()
    lab = texts.LABELS["cycle_position"]
    buckets = {cp: {"cycle_position": cp, "label": lab[cp], "success": 0, "failure": 0, "expired": 0, "pending": 0}
               for cp in lab}
    for r in rows:
        b = buckets.get(r["cycle_position"])
        if b is not None:
            b[BUCKET.get(r["outcome"], "pending")] += 1
    cases = [{**_row(r), "outcome": r["outcome"]} for r in rows[:CASES]]
    return {"buckets": list(buckets.values()), "cases": cases,
            "notes": ["只算按规则成立、有计划的记录；成功 = 到了止盈，失败 = 打到止损，作废或到期另算。",
                      "结果是按需刷新的：再分析一次同一只股票、或者打开某条记录的跟踪，会更新。",
                      "记录少的时候，成功失败的比例说明不了什么。"]}


def _row(r: dict) -> dict:
    return {k: r[k] for k in ("id", "symbol", "name", "as_of", "created_at", "mode", "action", "order_type", "trend",
                              "cycle_position", "outcome", "stance", "timeframe", "direction")}


def run_row(r: dict) -> dict:
    """`GET /api/pa/runs` 的一行。"""
    return _row(r)


def recent_cases(store: PaStore, cycle_position: str | None = None, limit: int = 5) -> list[dict]:
    """给 AI 模式的提示词：最近几条（可按周期位置筛）带结果的案例。"""
    rows = [r for r in store.experience_rows() if r["outcome"] in ("target", "stopped", "expired", "invalidated")]
    if cycle_position:
        rows = [r for r in rows if r["cycle_position"] == cycle_position] or rows
    return [_row(r) for r in rows[:limit]]
