"""图表用的 K 线：日 / 周 / 月，前复权或不复权，标出最后一根是不是还没定下来，回放时按日期截断。

数据都走 `stockagent/data/service.py`（腾讯日 K，有缓存）；这里不另取、不另存。
- "还没定下来"：日线是今天这根（交易时段、午休、收盘后到 `markets.DAY_BAR_FINAL` 之前，见 `ds.complete_bars`）；
  周线、月线是还没走完的这一周 / 这个月（后面还有交易日，或者今天这根还没定下来）。不识别节假日。
- 为了让指标在显示的第一根上就算好，会多取 `warmup` 根放在前面，`shown_from` 标出显示从哪一根开始。
- 回放（`until`）：只要这一天及以前的、已经定下来的 K 线。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ...data import service as ds
from ...data.http import DataError
from ...markets import MARKET_TZ, Symbol, day_bar_final
from .library import ChartError

MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}
PERIODS = ("day", "week", "month") + tuple(MINUTES)
PERIOD_NAMES = {"day": "日线", "week": "周线", "month": "月线", **{k: f"{v} 分钟" for k, v in MINUTES.items()}}
DEFAULT_COUNT = {"day": 500, "week": 260, "month": 120, **{k: 320 for k in MINUTES}}
MAX_COUNT = {"day": 4000, "week": 1000, "month": 400, **{k: 2000 for k in MINUTES}}
_DAYS_PER_BAR = {"day": 1.5, "week": 7.3, "month": 31.0}


def is_minute(period: str) -> bool:
    return period in MINUTES


def minutes_ready() -> bool:
    """分钟 K 线由行情模块加进数据层（`ds.get_minute_bars`），还没有时只给日 / 周 / 月。"""
    return callable(getattr(ds, "get_minute_bars", None))


@dataclass
class Bars:
    sym: Symbol
    name: str
    period: str
    adjust: str
    df: pd.DataFrame                    # date, open, high, low, close, volume；前面 shown_from 根是预热
    shown_from: int
    forming: bool                       # 最后一根还没定下来
    quality: str = ""
    note: str = ""
    events: list[dict] = field(default_factory=list)      # 显示范围里的除权除息：{date（所在那根的日期）, ex_date, text}
    total: int = 0                      # 截断以前一共多少根（回放用；取数的起点跟着回放的日期走，别拿它减显示的根数）
    next_date: str | None = None        # 截断以后的下一根（回放用）
    left: int = 0                       # 截断以后还有几根定下来的（回放条上"往后还有几根"）

    @property
    def shown(self) -> pd.DataFrame:
        return self.df.iloc[self.shown_from:].reset_index(drop=True)


def check_period(period: str) -> str:
    if period not in PERIODS:
        raise ChartError("周期只能是 day、week、month，或者 1m、5m、15m、30m、60m（分钟）")
    if is_minute(period) and not minutes_ready():
        raise ChartError("分钟 K 线还没接进数据层，现在只有日线、周线、月线")
    return period


def _period_key(d: date, period: str) -> int:
    if period == "week":
        y, w, _ = d.isocalendar()
        return y * 100 + w
    if period == "month":
        return d.year * 100 + d.month
    return d.toordinal()


def period_forming(last: date, period: str, market: str, now: datetime | None = None) -> bool:
    """周线、月线的最后一根是不是还没走完：和今天在同一周（月），并且今天这根还没定下来、或者这一周（月）后面还有工作日。"""
    tz = MARKET_TZ[market]
    local = (now or datetime.now(tz)).astimezone(tz)
    today = local.date()
    if _period_key(last, period) != _period_key(today, period):
        return False
    if local.weekday() < 5 and not day_bar_final(market, local):
        return True
    nxt = today + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return _period_key(nxt, period) == _period_key(today, period)


def resample(df: pd.DataFrame, period: str) -> pd.DataFrame:
    """日线合成周线 / 月线（日期取这一段最后一个交易日），和 `ds.resample` 同一个规矩。"""
    if period == "day":
        return df.reset_index(drop=True)
    work = df[["date", "open", "high", "low", "close", "volume"]].copy()
    work["raw_close"] = work["close"]
    out = ds.resample(work, period)
    return out[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)


def name_of(sym: Symbol) -> str:
    try:
        return ds.get_quote(sym).get("name") or sym.canonical
    except DataError:
        return sym.canonical


def load(symbol: str | Symbol, period: str = "day", count: int | None = None, adjust: str = "qfq",
         warmup: int = 0, until: str | None = None, now: datetime | None = None, with_name: bool = True) -> Bars:
    period = check_period(period)
    if adjust not in ("qfq", "none"):
        raise ChartError("复权只能是 qfq（前复权）或 none（不复权）")
    count = int(count or DEFAULT_COUNT[period])
    if not 10 <= count <= MAX_COUNT[period]:
        raise ChartError(f"{PERIOD_NAMES[period]}一次最多 {MAX_COUNT[period]} 根、最少 10 根")
    warmup = max(0, min(int(warmup), 1500))
    if is_minute(period):
        return _load_minutes(symbol, period, count, adjust, warmup, until, now, with_name)
    cut = None
    if until:
        try:
            cut = date.fromisoformat(str(until)[:10])
        except ValueError:
            raise ChartError("回放的日期要写成 2024-05-06 这样") from None
    sym = ds.resolve(symbol)
    tz = MARKET_TZ[sym.market]
    local = (now or datetime.now(tz)).astimezone(tz)
    today = local.date()
    need = count + warmup
    start = today - timedelta(days=int(need * _DAYS_PER_BAR[period]) + 30)
    if cut is not None:
        start = min(start, cut - timedelta(days=int(need * _DAYS_PER_BAR[period]) + 30))
    hist = ds.get_history(sym, start)
    raw = hist.df
    if not len(raw):
        raise ChartError(f"{sym.canonical} 没有 K 线")
    _, dropped = ds.complete_bars(raw, sym.market, local)
    cols = ("open", "high", "low", "close") if adjust == "qfq" else ("raw_open", "raw_high", "raw_low", "raw_close")
    daily = pd.DataFrame({"date": raw["date"], "open": raw[cols[0]], "high": raw[cols[1]], "low": raw[cols[2]],
                          "close": raw[cols[3]], "volume": raw["volume"]}).reset_index(drop=True)
    forming_day = bool(dropped)
    if cut is not None:
        daily = daily[daily["date"] <= pd.Timestamp(cut)].reset_index(drop=True)
        if forming_day and len(daily) and daily["date"].iloc[-1].date() == raw["date"].iloc[-1].date():
            daily = daily.iloc[:-1].reset_index(drop=True)          # 回放只用定下来的
        forming_day = False
    df = resample(daily, period)
    if not len(df):
        raise ChartError("这一天以前没有 K 线" if cut is not None else f"{sym.canonical} 没有 K 线")
    if period == "day":
        forming = forming_day
    elif cut is not None:
        forming = False
        if period_forming(df["date"].iloc[-1].date(), period, sym.market, local) and cut >= today:
            df = df.iloc[:-1].reset_index(drop=True)
    else:
        forming = period_forming(df["date"].iloc[-1].date(), period, sym.market, local)
    total, next_date, left = len(df), None, 0
    if cut is not None:
        full = resample(pd.DataFrame({"date": raw["date"], "open": raw[cols[0]], "high": raw[cols[1]],
                                      "low": raw[cols[2]], "close": raw[cols[3]], "volume": raw["volume"]}), period)
        later = full[full["date"] > df["date"].iloc[-1]]
        if dropped and period == "day" and len(later):
            later = later.iloc[:-1]
        if len(later):
            next_date = later["date"].iloc[0].strftime("%Y-%m-%d")
        if period != "day" and len(later) and period_forming(later["date"].iloc[-1].date(), period, sym.market, local):
            later = later.iloc[:-1]                                     # 还没走完的那一周 / 月不算
        total, left = len(full), len(later)
    keep = min(len(df), count + warmup)
    df = df.iloc[len(df) - keep:].reset_index(drop=True)
    shown_from = max(0, len(df) - count)
    first = df["date"].iloc[shown_from]
    dates = df["date"].to_numpy()
    events = []
    for e in hist.events:
        ex = pd.Timestamp(e["date"])
        if ex < first:
            continue
        pos = int(np.searchsorted(dates, np.datetime64(ex), side="left"))
        if pos < len(df):
            events.append({"date": df["date"].iloc[pos].strftime("%Y-%m-%d"), "ex_date": e["date"],
                           "text": e.get("text") or "除权除息"})
    return Bars(sym, name_of(sym) if with_name else sym.canonical, period, adjust, df, shown_from, forming,
                hist.quality, hist.note, events, total, next_date, left)


def _parse_until(until: str) -> datetime:
    text = str(until).strip().replace("T", " ")[:16]
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            got = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return got.replace(hour=23, minute=59) if fmt == "%Y-%m-%d" else got
    raise ChartError("回放的时刻要写成 2024-05-06 10:30 这样")


def _load_minutes(symbol, period: str, count: int, adjust: str, warmup: int, until: str | None,
                  now: datetime | None, with_name: bool) -> Bars:
    """分钟 K 线（行情模块的 `ds.get_minute_bars`）：不复权；腾讯只给最近几百根，所以预热不一定够。"""
    sym = ds.resolve(symbol)
    try:
        mb = ds.get_minute_bars(sym, MINUTES[period], now=now)
    except DataError as exc:
        raise ChartError(str(exc)) from None
    except ValueError as exc:
        raise ChartError(str(exc)) from None
    src = mb.df
    df = pd.DataFrame({"date": pd.to_datetime(src["end"]), "open": src["open"].astype(float),
                       "high": src["high"].astype(float), "low": src["low"].astype(float),
                       "close": src["close"].astype(float), "volume": src["volume"].astype(float)})
    forming = bool(len(df)) and not mb.last_final
    total, next_date, left = len(df), None, 0
    if until:
        cut = _parse_until(until)
        later = df[df["date"] > pd.Timestamp(cut)]
        df = df[df["date"] <= pd.Timestamp(cut)]
        if forming and len(later) == 0 and len(df):
            df = df.iloc[:-1]                      # 回放只用走完的
        if forming and len(later):
            later = later.iloc[:-1]
        if len(later):
            next_date = later["date"].iloc[0].strftime("%Y-%m-%d %H:%M")
        left = len(later)
        forming = False
        df = df.reset_index(drop=True)
    if not len(df):
        raise ChartError("这个时刻以前没有分钟 K 线" if until else f"{sym.canonical} 没有分钟 K 线")
    keep = min(len(df), count + warmup)
    df = df.iloc[len(df) - keep:].reset_index(drop=True)
    shown_from = max(0, len(df) - count)
    note = mb.note + ("；分钟 K 线不复权" if adjust == "qfq" else "")
    if mb.approx:
        note += "；开高低是近似的"
    return Bars(sym, name_of(sym) if with_name else sym.canonical, period, "none", df, shown_from, forming,
                "raw", note, [], total, next_date, left)


def frame_dates(df: pd.DataFrame, period: str = "day") -> list[str]:
    return df["date"].dt.strftime("%Y-%m-%d %H:%M" if is_minute(period) else "%Y-%m-%d").tolist()


def chart_times(df: pd.DataFrame, period: str) -> list:
    """给图表库的时间：日 / 周 / 月用 "2024-05-06"；分钟用秒数，按交易所当地的钟点当成 UTC 算（图上显示当地时间）。"""
    if not is_minute(period):
        return frame_dates(df, period)
    epoch = pd.Timestamp("1970-01-01")
    return ((df["date"] - epoch) // pd.Timedelta(seconds=1)).astype("int64").tolist()
