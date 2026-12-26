"""股票池的形态统计（终端版方案 5.6，leader 2026-12-08 定）。

为什么要：只看一只股票，样本外两年多，挑剔一点的形态到不了 30 笔（茅台保守档 5 笔、腾讯保守档 4 笔），闸门三等于永远不过。
所以同样的规则在这只股票所在的股票池里逐只统计（每只各自不重叠）、合成一条证据。

规矩：
- **数据只从研究模块的本地数据仓读**（用户在研究页下载过那个池才有），分析的时候不为它联网（A 股复权接口取密了会 501）。
  模块之间不互相 import，数据仓经事件 `research.warehouse` 拿到（研究模块回只读外壳 `WarehouseReader`），只用它四个读的方法：
  `pools()`、`data_version(pool)`、`symbol_rows(symbols)`、`panel(pool_id)`。面板是只读视图，这边只读不写。
- **在后台算**，按"池 + 数据版本 + 周期 + 倾向 + 方向 + 截止日"存进 pa.db；分析时只读存好的，还没有就排进后台、
  这次只看单只的，结果里说明。数据仓重新下载以后数据版本变了，会重算。
- 选哪个池：数据仓里包含这只股票、存了日线的池中，存下的股票最多的那个（样本最多）。研究模块里「按当时的成分股」的池
  （kind 是 history）不选：它里面是历史上进过名单的全部股票，要配着"那天在不在名单里"用，这里的统计没有按名单算。
- 截止日 = min(分析的数据日期, 池里最后一个交易日)。只用截止日以前（含）的日线；周线、月线去掉截止日还没过完的那一根。
  往前取的年数和单只的一样（`pipeline.YEARS`）。研究模块留出期以后的那段也用：留出期管的是研究模块里看着数据挑出来的规格，
  这里的规则是事先写死的，不在这些数据上挑（理由见 docs/terminal-server-notes.md「第二部分续」）。
- 样本外：所有股票按同一个日历日期切。池的交易日历（各只的 K 线日期合在一起）从第 SCAN_START 根起到截止日，最后 30%。
- 每只股票各自逐日扫描（和单只一样的规则、同一档倾向、同一个方向；最小价位、费用按各自的代码），样本外里取不重叠的；
  全池合起来算笔数、胜率、平均每笔、平均 R、出场方式。逐日的（每个会出计划的日子各算一笔）放 `daily`。
- 年化、最大回撤：池里每只（样本外有行情的）各自照规则做（不重叠、每笔满仓复利）的年化和最大回撤，取平均；
  样本外没有一笔的股票按一直空仓算（0%、0%）。不是一个组合的曲线：同一天几只一起拿着时，组合的回撤会比这里小。
- 对照：同一个池、样本外同一段里，每只每天收盘进场、持有同样根数（全池不重叠那批的平均持有根数）的平均每笔收益，
  扣同样的费用，按股票-日子一起平均。
- 局限（写在证据说明里）：池子是今天的名单（退市、被调出的不在里面，幸存者偏差）；同一天不同股票的样本会一起涨跌，
  独立性比笔数显示的弱（另给"有样本的不同周数"）。
- symbol_scope：自己列的池（custom）是 sector，指数成分股、标普500 这类名单是 market。
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Callable

import numpy as np
import pandas as pd

from ...markets import MARKET_TZ, SymbolError, default_rules, parse_symbol
from ..features.kline import KlineFeatures
from . import stats, texts
from .db import PaStore
from .pipeline import finalize_period
from .plan import tick_size
from .stance import Stance

log = logging.getLogger(__name__)

TOPIC = "research.warehouse"
MIN_STOCK_BARS = 80                 # 和单只的下限一样（60 均线 + 20 根区间）
JST = timezone(timedelta(hours=9))

SURVIVOR_NOTE = "股票池是今天的成分股名单：退市、被调出的股票不在里面，有幸存者偏差（偏乐观）。"
CORRELATED_NOTE = "同一天不同股票的样本会一起涨跌，独立性比笔数显示的弱；另给了有样本的不同周数。"
ANNUAL_NOTE = ("年化、最大回撤是池里每只各自照规则做（不重叠、每笔满仓复利）的平均，样本外没有一笔的按一直空仓算；"
               "不是一个组合的曲线。")


def warehouse_from(events: Any) -> Any | None:
    """经事件向研究模块要数据仓（它没装、没回，就是 None）。"""
    got: list = []
    try:
        events.publish(TOPIC, {"reply": got.append})
    except Exception:  # noqa: BLE001 - 研究模块出错不能连累分析
        log.exception("向研究模块要数据仓出错")
        return None
    return got[0] if got else None


def scope_of(pool: dict) -> str:
    return "sector" if pool.get("kind") == "custom" else "market"


@dataclass
class Picked:
    pool: dict
    stored: int
    last: str                       # 池里最后一个交易日


def pick_pool(wh: Any, symbol: str) -> Picked | None:
    """包含这只股票、存了日线的池里，存下的股票最多的那个（一样多按 id 排）。"""
    best: tuple | None = None
    for pool in wh.pools() or []:
        members = list(pool.get("members") or [])
        if symbol not in members or pool.get("kind") == "history":
            continue
        rows = wh.symbol_rows(members) or {}
        stored = [r for r in rows.values() if r.get("bars") and r.get("last")]
        if not stored:
            continue
        cand = (len(stored), str(pool.get("id")))
        if best is None or cand > best[0]:
            best = (cand, Picked(pool, len(stored), max(str(r["last"])[:10] for r in stored)))
    return best[1] if best else None


# ------------------------------------------------------------------ 计算 ----

def _day(d: Any) -> str:
    return str(np.datetime64(d, "D"))


def _stock_frame(panel: Any, j: int, i_start: int, i_end: int) -> pd.DataFrame:
    """面板里第 j 只在 [i_start, i_end] 行的日线（复权价，另带原始价），去掉没有行情的日子。"""
    sl = slice(i_start, i_end + 1)
    close = panel.close[sl, j]
    ok = np.isfinite(close) & np.isfinite(panel.open[sl, j]) & np.isfinite(panel.high[sl, j]) & np.isfinite(panel.low[sl, j])
    factor = panel.factor[sl, j][ok]
    factor = np.where(np.isfinite(factor) & (factor > 0), factor, 1.0)
    df = pd.DataFrame({"date": pd.to_datetime(panel.dates[sl][ok]),
                       "open": panel.open[sl, j][ok], "high": panel.high[sl, j][ok], "low": panel.low[sl, j][ok],
                       "close": close[ok], "volume": np.nan_to_num(panel.volume[sl, j][ok])})
    for k in ("open", "high", "low", "close"):
        df["raw_" + k] = df[k].to_numpy() / factor
    return df


def _period_frame(df: pd.DataFrame, timeframe: str, market: str, until: str) -> pd.DataFrame:
    """日线合成这个周期的 K 线；截止日那一根还没过完的去掉（截止日当天收盘以后看）。"""
    if timeframe == "1d" or len(df) == 0:
        return df
    now = datetime.combine(date.fromisoformat(until), dtime(23, 59), tzinfo=MARKET_TZ[market])
    out, _ = finalize_period(df, timeframe, market, now)
    return out


def compute(panel: Any, *, market: str, timeframe: str, direction: str, stance: Stance, risk_pct: float,
            until: str, years: float) -> dict:
    """在面板上算一个池的形态统计。只用 `until`（含）以前的数据。返回存库用的 dict（不含证据 id）。"""
    if direction not in ("long", "short"):
        raise ValueError("direction 只能是 long / short")
    i_end = int(np.searchsorted(panel.dates, np.datetime64(until), side="right")) - 1
    if i_end < 0:
        raise ValueError("截止日以前没有行情")
    start_day = date.fromisoformat(until) - timedelta(days=int(365.25 * years))
    i_start = int(np.searchsorted(panel.dates, np.datetime64(start_day.isoformat()), side="left"))
    sgn = 1.0 if direction == "long" else -1.0
    unit = texts.UNIT[timeframe]

    frames: list[tuple[str, KlineFeatures, Any]] = []
    calendar: set[str] = set()
    for j, code in enumerate(panel.symbols):
        df = _period_frame(_stock_frame(panel, j, i_start, i_end), timeframe, market, until)
        if len(df) < MIN_STOCK_BARS:
            continue
        try:
            sym = parse_symbol(code)
        except SymbolError:
            continue
        feats = KlineFeatures(df.reset_index(drop=True), unit)
        frames.append((code, feats, sym))
        calendar.update(feats.dates)
    if not frames:
        return {"error": f"池里没有一只有够 {MIN_STOCK_BARS} 根{unit} K 的股票"}
    cal = sorted(calendar)
    t0 = min(stats.SCAN_START, len(cal) - 1)
    split_date = cal[t0 + int((len(cal) - t0) * (1 - stats.OOS_RATIO))] if len(cal) > t0 else cal[-1]
    window_end = cal[-1]
    years_oos = max((date.fromisoformat(window_end) - date.fromisoformat(split_date)).days / 365.25, 0.0)

    solo_all: list[tuple[str, str, stats.Trade]] = []
    daily_all: list[stats.Trade] = []
    per_stock: list[dict] = []
    for code, feats, sym in frames:
        rules = default_rules(sym)
        scan = stats.scan_trades(feats, direction, stance, tick_size(sym, feats.df), risk_pct, rules)
        oos = [tr for tr in scan.trades if feats.dates[tr.signal_idx] >= split_date]
        solo = scan.independent(oos)
        daily_all.extend(oos)
        solo_all.extend((code, feats.dates[tr.signal_idx], tr) for tr in solo)
        i_oos = next((i for i, d in enumerate(feats.dates) if d >= split_date), None)
        if i_oos is None:
            continue                                   # 样本外这段没有行情（停牌、退市前的老数据）
        ann, mdd = stats._equity_stats([tr.ret_pct for tr in solo], years_oos)
        per_stock.append({"code": code, "feats": feats, "rules": rules, "i_oos": i_oos, "ann": ann, "mdd": mdd,
                          "n": len(solo)})

    trades = [tr for _, _, tr in solo_all]
    main = stats._summary(trades)
    hold = stats.mean_hold(trades)
    base_rets: list[float] = []
    buy_hold: list[float] = []
    for st in per_stock:
        c = st["feats"].c
        last = len(c) - 1
        i0 = st["i_oos"]
        buy_hold.append(sgn * (c[last] / c[i0] - 1) * 100)
        for d in range(i0, last - hold + 1):
            base_rets.append(sgn * (c[d + hold] / c[d] - 1) * 100 - stats.round_trip_cost_pct(st["rules"], float(c[d])))
    weeks = {date.fromisoformat(d).isocalendar()[:2] for _, d, _ in solo_all}
    members = list(panel.symbols)
    return {
        "sample_size": main["sample_size"], "win_rate": main["win_rate"], "avg_return_pct": main["avg_return_pct"],
        "annualized_pct": round(float(np.mean([s["ann"] for s in per_stock])), 2) if per_stock else 0.0,
        "max_drawdown_pct": round(float(np.mean([s["mdd"] for s in per_stock])), 2) if per_stock else 0.0,
        "context": {"baseline_avg_return_pct": round(float(np.mean(base_rets)), 2) if base_rets else None,
                    "buy_hold_pct": round(float(np.mean(buy_hold)), 2) if buy_hold else None, "holding_days": hold},
        "detail": {
            "counting": "independent",
            "window": {"start": split_date, "end": window_end},
            "history_start": cal[0],
            "avg_r": main["avg_r"], "exits": main["exits"],
            "daily": stats._summary(daily_all),
            "stocks": {"in_panel": len(members), "used": len(frames), "in_window": len(per_stock),
                       "with_samples": sum(1 for s in per_stock if s["n"])},
            "distinct_weeks": len(weeks),
            "top_stocks": _top(solo_all),
            "notes": [SURVIVOR_NOTE, CORRELATED_NOTE, ANNUAL_NOTE],
        },
    }


def _top(solo_all: list[tuple[str, str, stats.Trade]], k: int = 5) -> list[dict]:
    """样本最多的几只（看样本是不是集中在少数几只上）。"""
    count: dict[str, int] = {}
    for code, _, _ in solo_all:
        count[code] = count.get(code, 0) + 1
    return [{"symbol": c, "sample_size": n} for c, n in sorted(count.items(), key=lambda x: (-x[1], x[0]))[:k]]


# ------------------------------------------------------------ 存和后台算 ----

def stat_key(pool_id: str, version: str, timeframe: str, stance: str, direction: str, until: str) -> str:
    text = json.dumps([pool_id, version, timeframe, stance, direction, until], ensure_ascii=False)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


@dataclass
class _Job:
    key: str
    wh: Any
    pool: dict
    version: str
    market: str
    timeframe: str
    stance: Stance
    direction: str
    risk_pct: float
    until: str
    years: float


class PoolStats:
    """查股票池的形态统计：有就给，没有就排进后台算。`background=False` 时不起线程，由调用方 `run_pending()`。"""

    def __init__(self, store: PaStore, source: Callable[[], Any], *, years: dict[str, float],
                 risk_pct: float, background: bool = True) -> None:
        self.store, self.source, self.years, self.risk_pct = store, source, dict(years), risk_pct
        self.background = background
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._queue: "queue.Queue[_Job | None]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._closed = False

    # ---- 分析时调：只读，不等 ----
    def lookup(self, *, symbol: str, market: str, timeframe: str, stance: Stance, direction: str,
               as_of: str) -> tuple[dict | None, str | None]:
        """返回 (存好的统计, 给人看的说明)。没装研究模块时两个都是 None（什么都不说）。
        只有日线、周线、月线（数据仓只存日线）；分钟周期由调用方自己说明（`texts.INTRADAY_POOL_NOTE`）。"""
        if direction not in ("long", "short") or timeframe not in self.years:
            return None, None
        wh = self.source()
        if wh is None:
            return None, None
        try:
            picked = pick_pool(wh, symbol)
        except Exception:  # noqa: BLE001
            log.exception("读数据仓的股票池出错")
            return None, "读研究模块的数据仓出错，这次没有股票池的形态统计"
        if picked is None:
            return None, ("股票池的形态统计要先在研究页的数据仓里下载包含这只股票的股票池（分析时不为它联网），"
                          "这次只看单只的")
        pool = picked.pool
        name = pool.get("name") or pool.get("id")
        until = min(as_of, picked.last)
        try:
            version = str(wh.data_version(pool))
        except Exception:  # noqa: BLE001
            log.exception("读数据仓的数据版本出错")
            return None, "读研究模块的数据仓出错，这次没有股票池的形态统计"
        key = stat_key(str(pool["id"]), version, timeframe, stance.id, direction, until)
        hit = self.store.get_pool_stat(key)
        if hit is not None:
            if hit.get("error"):
                return None, f"股票池「{name}」的形态统计没算出来：{hit['error']}"
            return hit, None
        self._enqueue(_Job(key, wh, pool, version, market, timeframe, stance, direction, self.risk_pct, until,
                           float(self.years.get(timeframe, 8))))
        return None, f"股票池「{name}」（存了 {picked.stored} 只）的形态统计正在后台算，过一会儿再分析就有；这次只看单只的"

    # ---- 后台 ----
    def _enqueue(self, job: _Job) -> None:
        with self._lock:
            if self._closed or job.key in self._pending:
                return
            self._pending.add(job.key)
            self._queue.put(job)
            if self.background and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._loop, name="pa-pool-stats", daemon=True)
                self._thread.start()

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            self._do(job)

    def run_pending(self) -> int:
        """把排着的都算完（测试、或者不开线程时用）。返回算了几个。"""
        done = 0
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                return done
            if job is None:
                return done
            self._do(job)
            done += 1

    def _do(self, job: _Job) -> None:
        name = job.pool.get("name") or job.pool.get("id")
        try:
            panel = job.wh.panel(job.pool["id"])
            data = compute(panel, market=job.market, timeframe=job.timeframe, direction=job.direction,
                           stance=job.stance, risk_pct=job.risk_pct, until=job.until, years=job.years)
            if "error" not in data:
                n_members = len(job.pool.get("members") or [])
                data.update({
                    "pool": {"id": job.pool["id"], "name": name, "kind": job.pool.get("kind", ""),
                             "market": job.pool.get("market", job.market), "members": n_members,
                             "version": job.version},
                    "symbol_scope": scope_of(job.pool),
                    "computed_at": datetime.now(JST).replace(microsecond=0).isoformat(),
                    "data_source": (f"研究模块的数据仓：股票池「{name}」（名单 {n_members} 只，"
                                    f"用到 {data['detail']['stocks']['used']} 只）{texts.UNIT[job.timeframe]} K，"
                                    f"{data['detail']['history_start']} ~ {data['detail']['window']['end']}，复权价"),
                })
        except Exception as exc:  # noqa: BLE001 - 后台出错记下来，不影响分析
            log.exception("股票池的形态统计出错")
            data = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:
            self.store.save_pool_stat(job.key, pool=str(job.pool.get("id")), version=job.version,
                                      timeframe=job.timeframe, stance=job.stance.id, direction=job.direction,
                                      until=job.until, data=data)
        except Exception:  # noqa: BLE001 - 库关了（服务在关）之类
            log.exception("存股票池的形态统计出错")
        finally:
            with self._lock:
                self._pending.discard(job.key)

    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            thread = self._thread
        self._queue.put(None)
        if thread is not None:
            thread.join(timeout=2.0)
