"""图表用的 K 线：日 / 周 / 月，前复权或不复权，标出最后一根是不是还没定下来，回放时按日期截断。

数据都走 `stockagent/data/service.py`（腾讯日 K，有缓存）；这里不另取、不另存。
- "还没定下来"：日线是今天这根（交易时段、午休、收盘后到 `markets.DAY_BAR_FINAL` 之前，见 `ds.complete_bars`）；
  周线、月线是还没走完的这一周 / 这个月（后面还有交易日，或者今天这根还没定下来）。不识别节假日。
- 为了让指标在显示的第一根上就算好，会多取 `warmup` 根放在前面，`shown_from` 标出显示从哪一根开始。
- 回放（`until`）：只要这一天及以前的、已经定下来的 K 线。
- 加密货币（对 USDT 的交易对，`BTCUSDT` 这样写；2026-12-09）：数据层只认股票，交易对由这里认（`resolve`），K 线取
  数据层的币安现货行情（`data/crypto.py`，行情模块的文件，不要密钥）。按 UTC 划分（日线从 0 点到 0 点，和币安一样），
  分钟线记结束的时刻（和 A 股分钟 K 线一个记法）；最后一根没走完就是"还没定下来"；不复权；币安一次最多给 1000 根，
  所以只有最近 1000 根（周线、月线由最近 1000 天的日线合成）。Talyx 是从加密货币起家的，图表的这些功能它都认交易对。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from ...data import crypto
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


CRYPTO_INTERVAL = {"day": "1d", "week": "1d", "month": "1d", "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
                   "60m": "1h"}
CRYPTO_MAX = 1000                       # 币安 K 线一次最多给这么多根
CRYPTO_NOTE = "币安现货，USDT 计价；K 线按 UTC 划分（日线从 0 点到 0 点）；只有最近 1000 根"
_CRYPTO_RE = re.compile(r"[A-Z0-9]{2,15}USDT")


@dataclass(frozen=True)
class CryptoSymbol:
    """加密货币交易对（币安现货、对 USDT）。用法和 markets.Symbol 一样：canonical、market、kind。"""
    code: str                           # BTCUSDT
    exchange: str = "CRYPTO"

    @property
    def market(self) -> str:
        return "CRYPTO"

    @property
    def canonical(self) -> str:
        return self.code

    @property
    def kind(self) -> str:
        return "crypto"

    @property
    def base(self) -> str:
        return self.code[:-4]


def crypto_symbol(text) -> CryptoSymbol | None:
    """BTCUSDT 这样的交易对 -> CryptoSymbol；稳定币、杠杆代币、不是对 USDT 的返回 None（同 data/crypto.py 的规矩）。"""
    if isinstance(text, CryptoSymbol):
        return text
    s = str(text or "").strip().upper()
    return CryptoSymbol(s) if _CRYPTO_RE.fullmatch(s) and crypto.base_asset(s) else None


def resolve(text):
    """代码 -> Symbol；加密货币交易对 -> CryptoSymbol。图表里认代码都走这里（数据层的 ds.resolve 只认股票）。"""
    if isinstance(text, (Symbol, CryptoSymbol)):
        return text
    c = crypto_symbol(text)
    return c if c is not None else ds.resolve(text)


def tz_of(market: str):
    """这个市场的钟点：加密货币按 UTC（和币安的 K 线一样）。"""
    return timezone.utc if market == "CRYPTO" else MARKET_TZ[market]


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
    """周线、月线的最后一根是不是还没走完：和今天在同一周（月），并且今天这根还没定下来、或者这一周（月）后面还有工作日。
    加密货币天天交易：和今天（UTC）在同一周（月）就是还没走完。"""
    tz = tz_of(market)
    local = (now or datetime.now(tz)).astimezone(tz)
    today = local.date()
    if _period_key(last, period) != _period_key(today, period):
        return False
    if market == "CRYPTO":
        return True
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


def name_of(sym) -> str:
    if sym.market == "CRYPTO":
        return f"{sym.base}/USDT"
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
    coin = crypto_symbol(symbol) if isinstance(symbol, (str, CryptoSymbol)) else None
    if coin is not None:
        return _load_crypto(coin, period, count, warmup, until, now, with_name)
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


def _load_crypto(sym: CryptoSymbol, period: str, count: int, warmup: int, until: str | None,
                 now: datetime | None, with_name: bool) -> Bars:
    """加密货币的 K 线（币安现货，见文件开头）。周线、月线由日线合成，日期取这一段最后一天（同股票）。"""
    per = {"week": 7, "month": 31}.get(period, 1)
    try:
        rows = crypto.klines(sym.code, CRYPTO_INTERVAL[period], min(CRYPTO_MAX, (count + warmup) * per + per))
    except (DataError, ValueError) as exc:
        raise ChartError(f"{sym.code} 的 K 线没取到：{exc}") from None
    if not rows:
        raise ChartError(f"{sym.code} 没有 K 线")
    utc_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_ms = int(utc_now.timestamp() * 1000)
    if is_minute(period):
        dates = pd.to_datetime([r[6] + 1 for r in rows], unit="ms").floor("min")     # 结束的时刻
    else:
        dates = pd.to_datetime([r[0] for r in rows], unit="ms").normalize()        # 开始那天（UTC）
    df = pd.DataFrame({"date": dates, "open": [r[1] for r in rows], "high": [r[2] for r in rows],
                       "low": [r[3] for r in rows], "close": [r[4] for r in rows], "volume": [r[5] for r in rows]})
    forming = rows[-1][6] >= now_ms
    full = df
    if until:
        cut = pd.Timestamp(_parse_until(until)) if is_minute(period) else pd.Timestamp(_cut_day(until))
        if len(df) and cut < df["date"].iloc[0]:
            raise ChartError("回放的这一天太早了：加密货币只有最近 1000 根")
        df = df[df["date"] <= cut]
        if forming and len(df) == len(full):
            df = df.iloc[:-1]                                          # 回放只用走完的
        df = df.reset_index(drop=True)
    if period in ("week", "month"):
        df = resample(df, period)
        full = resample(full, period)
        if until and len(df) and period_forming(df["date"].iloc[-1].date(), period, "CRYPTO", utc_now):
            df = df.iloc[:-1].reset_index(drop=True)                   # 回放时还没走完的这一周（月）不要
        if not until:
            forming = bool(len(df)) and period_forming(df["date"].iloc[-1].date(), period, "CRYPTO", utc_now)
    if not len(df):
        raise ChartError("这一天以前没有 K 线" if until else f"{sym.code} 没有 K 线")
    total, next_date, left = len(full), None, 0
    if until:
        later = full[full["date"] > df["date"].iloc[-1]]
        if forming and len(later):
            later = later.iloc[:-1]                                    # 还没走完的那根不算
        if len(later):
            next_date = later["date"].iloc[0].strftime("%Y-%m-%d %H:%M" if is_minute(period) else "%Y-%m-%d")
        left = len(later)
        forming = False
    keep = min(len(df), count + warmup)
    df = df.iloc[len(df) - keep:].reset_index(drop=True)
    return Bars(sym, name_of(sym) if with_name else sym.canonical, period, "none", df, max(0, len(df) - count),
                forming, "raw", CRYPTO_NOTE, [], total, next_date, left)


def _cut_day(until: str) -> date:
    try:
        return date.fromisoformat(str(until)[:10])
    except ValueError:
        raise ChartError("回放的日期要写成 2024-05-06 这样") from None


def intrabars(sym, sub: str, adjust: str = "none", now: datetime | None = None) -> pd.DataFrame | None:
    """更小周期的 K 线（交易时段成交量分布摊量用），日期是结束的时刻；取不到（没有分钟 K 线、接口出错）返回 None。
    分钟线不复权。图是前复权的日线、周线、月线时，每根乘上那一天的复权比例（前复权收盘 ÷ 不复权收盘），
    和图上的 K 线一个价格口径；那一天查不到比例的按 1（最近一次除权以后的日子前复权价就是原价）。"""
    if not is_minute(sub):
        raise ValueError(f"不是分钟周期：{sub}")
    coin = crypto_symbol(sym) if isinstance(sym, (str, CryptoSymbol)) else None
    try:
        if coin is None and not minutes_ready():
            return None
        df = load(coin or sym, sub, MAX_COUNT[sub], "none", now=now, with_name=False).df
    except (ChartError, DataError, ValueError):
        return None
    if adjust != "qfq" or coin is not None or not len(df):
        return df
    try:
        hist = ds.get_history(sym, (df["date"].iloc[0] - pd.Timedelta(days=10)).date()).df
    except (DataError, ValueError):
        return None                                  # 换不到同一个口径就不用，免得分布和 K 线对不上
    if not len(hist) or "raw_close" not in hist:
        return None
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = (hist["close"].to_numpy(dtype=float) / hist["raw_close"].to_numpy(dtype=float))
    table = pd.Series(ratio, index=pd.to_datetime(hist["date"]).dt.normalize())
    table = table[np.isfinite(table.to_numpy()) & (table.to_numpy() > 0)]
    table = table[~table.index.duplicated(keep="last")]
    day = (pd.to_datetime(df["date"]) - pd.Timedelta(minutes=1)).dt.normalize()
    factor = day.map(table).fillna(1.0).to_numpy(dtype=float)
    out = df.copy()
    for k in ("open", "high", "low", "close"):
        out[k] = out[k].to_numpy(dtype=float) * factor
    return out


def frame_dates(df: pd.DataFrame, period: str = "day") -> list[str]:
    return df["date"].dt.strftime("%Y-%m-%d %H:%M" if is_minute(period) else "%Y-%m-%d").tolist()


def chart_times(df: pd.DataFrame, period: str) -> list:
    """给图表库的时间：日 / 周 / 月用 "2024-05-06"；分钟用秒数，按交易所当地的钟点当成 UTC 算（图上显示当地时间）。"""
    if not is_minute(period):
        return frame_dates(df, period)
    epoch = pd.Timestamp("1970-01-01")
    return ((df["date"] - epoch) // pd.Timedelta(seconds=1)).astype("int64").tolist()
