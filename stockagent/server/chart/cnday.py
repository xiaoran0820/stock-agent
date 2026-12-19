"""A 股日线的两样附加数据：每天的涨跌停价、每天的换手率。指标「涨跌停价位线」「筹码分布」用（library.py）。

都从 `stockagent/data/service.py` 取（腾讯日 K 的那份缓存、行情），这里不另外联网、不另存。

- **涨跌停价**：和 `data/service.py` 的 `_build_history` 标涨停、跌停是同一个算法——前一个交易日的不复权收盘价，
  除权除息日再乘折算比例（前一天的复权因子 ÷ 当天的，平时是 1），得到交易所算涨跌停用的参考价；乘 (1 ± 涨跌幅比例)，
  四舍五入到最小变动价位（股票 0.01 元、ETF 0.001 元，同 `markets.round_price`）。涨跌幅比例照 `markets.price_limit_pct`：
  主板 10%、创业板 2020-08-24 起 20%、科创板 20%、北交所 30%，ETF 看今天行情里的涨停价（同 `service._etf_limit_today`）。
  局限和那里一样：认不出 ST（2026-07-06 以前主板 ST 是 5%，这里当 10%），认不出新股上市头几天（不设涨跌幅，这里照样算）。
  交易所的规则：涨跌停价 = 前收盘价 × (1 ± 涨跌幅比例)，按四舍五入取到最小变动价位（沪深交易所交易规则「价格涨跌幅限制」一节）。
- **换手率**：当天成交量 ÷ 那时的流通股本。流通股本只知道今天的（行情里的流通市值 ÷ 价格）；以前的日子按复权因子折算
  （× 那天的复权因子 ÷ 最新的）：送转、拆股折算得准；分红也会让因子变小，所以越早的日子换手率越偏高一点（一年分红 2%
  的股票，三年前的大约高 6%）；解禁、增发让流通股本变了的，折算不出来。

价格的口径：前复权的图上，第 i 天的价格 = 不复权价 × 那天的复权因子，所以涨跌停价也乘那天的因子画到图上；不复权的图、
分钟线（分钟 K 线都不复权）照原样画。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

from ...data import service as ds
from ...data.http import DataError
from ...markets import Symbol, price_limit_pct
from .library import ChartError

NOT_CN = "只有 A 股有涨跌停（港股、美股、加密货币不设涨跌幅）"
NOT_STOCK = "指数没有涨跌停"
CHIPS_NOT_CN = "筹码分布要用换手率，现在只做了 A 股（港股、美股的流通股本没有核对过）"
CHIPS_INDEX = "指数没有流通股本，算不了筹码分布"


def round_half_up(x: np.ndarray, digits: int) -> np.ndarray:
    """四舍五入到 digits 位（交易所算涨跌停价的办法；同 `markets.round_price`、`service._round_half_up`）。"""
    k = 10.0 ** digits
    return np.floor(np.asarray(x, dtype=float) * k + 0.5 + 1e-9) / k


def next_weekday(d: date) -> date:
    d = d + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


@dataclass
class CnDay:
    """一只 A 股的日线（不复权收盘、复权因子、成交量）和今天的流通股本。dates 是 datetime64[D]、升序。"""
    sym: Symbol
    dates: np.ndarray
    raw_close: np.ndarray
    factor: np.ndarray
    etf_pct: float | None = None            # ETF 今天的涨跌幅（行情里的涨停价 ÷ 昨收 − 1），没取到是 None
    float_shares: float | None = None       # 今天的流通股本（股）
    float_note: str = ""

    @property
    def digits(self) -> int:
        return 3 if self.sym.kind == "etf" else 2

    def pct(self, d: date) -> float:
        return price_limit_pct(self.sym, d, self.etf_pct) or 0.0

    def _where(self, days: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """每个日子在日线里的位置（不在里面是 −1）和它前一个交易日的位置（没有是 −1）。"""
        pos = np.searchsorted(self.dates, days, side="left")
        exact = (pos < len(self.dates)) & (self.dates[np.minimum(pos, len(self.dates) - 1)] == days)
        at = np.where(exact, pos, -1)
        prev = pos - 1                                     # 比它早的最后一个交易日
        return at, prev

    def limits(self, days: np.ndarray, basis: str) -> dict[str, np.ndarray]:
        """这些日子（datetime64[D]，可以重复：分钟线一天好几根）的涨停价、跌停价，和按那天收盘算的下一个交易日的
        涨跌停价（next_*）。

        basis = "qfq" 时换到前复权的口径（× 那天的复权因子），否则是不复权价。日线里没有的日子（比如日线缓存里还没有
        今天这根）：参考价用最后一个交易日的收盘，不考虑除权，口径按最新的因子；它的「下一天」算不出来。
        日线里第一天以前没有收盘价（新股上市第一天，或者缓存的第一天），那天的涨跌停算不出来。"""
        days = np.asarray(days, dtype="datetime64[D]")
        uniq, inverse = np.unique(days, return_inverse=True)
        at, prev = self._where(uniq)
        m = len(uniq)
        up, down = np.full(m, np.nan), np.full(m, np.nan)
        nup, ndown = np.full(m, np.nan), np.full(m, np.nan)
        f_last = float(self.factor[-1]) if len(self.factor) else 1.0
        for i in range(m):
            j, k = int(at[i]), int(prev[i])
            d = pd.Timestamp(uniq[i]).date()
            scale = (float(self.factor[j]) if j >= 0 else f_last) if basis == "qfq" else 1.0
            p = self.pct(d)
            if k >= 0 and p > 0:
                step = float(self.factor[k] / self.factor[j]) if j >= 0 else 1.0      # 除权除息日的折算比例
                ref = float(self.raw_close[k]) * step
                up[i] = round_half_up(ref * (1 + p), self.digits) * scale
                down[i] = round_half_up(ref * (1 - p), self.digits) * scale
            q = self.pct(next_weekday(d)) if j >= 0 else 0.0
            if q > 0:
                close = float(self.raw_close[j])
                nup[i] = round_half_up(close * (1 + q), self.digits) * scale
                ndown[i] = round_half_up(close * (1 - q), self.digits) * scale
        return {"up": up[inverse], "down": down[inverse], "next_up": nup[inverse], "next_down": ndown[inverse]}

    def turnover(self, days: np.ndarray, volume: np.ndarray) -> np.ndarray:
        """每天的换手率（0~1 的小数）：成交量 ÷ 那天的流通股本（今天的流通股本 × 那天的复权因子 ÷ 最新的因子）。
        日线里没有的日子按最新的因子。"""
        if not self.float_shares:
            raise ChartError("没取到流通股本（行情里没有流通市值），算不了换手率")
        days = np.asarray(days, dtype="datetime64[D]")
        at, _ = self._where(days)
        f_last = float(self.factor[-1]) if len(self.factor) else 1.0
        f = np.where(at >= 0, self.factor[np.maximum(at, 0)], f_last) / f_last
        with np.errstate(divide="ignore", invalid="ignore"):
            out = np.asarray(volume, dtype=float) / (self.float_shares * f)
        out[~np.isfinite(out)] = np.nan
        return out


def _float_shares(quote: dict) -> tuple[float | None, str]:
    cap = quote.get("float_market_cap")
    price = quote.get("price") or quote.get("prev_close")
    if cap and price and cap > 0 and price > 0:
        return float(cap) / float(price), "流通股本 = 行情里的流通市值 ÷ 现价"
    return None, ""


def check(sym, need: str) -> None:
    """这只能不能算（不能就抛 ChartError，说法给人看）。need：limits / turnover。"""
    market = getattr(sym, "market", "")
    kind = getattr(sym, "kind", "")
    if need == "limits":
        if market != "CN":
            raise ChartError(NOT_CN)
        if kind == "index":
            raise ChartError(NOT_STOCK)
    else:
        if market != "CN":
            raise ChartError(CHIPS_NOT_CN)
        if kind == "index":
            raise ChartError(CHIPS_INDEX)


def load(sym: Symbol, start: date, need: str) -> CnDay:
    """取 start 以后的日线（和图用的是同一份缓存）；need = turnover 时再取行情里的流通股本。"""
    check(sym, need)
    try:
        hist = ds.get_history(sym, start)
    except DataError as exc:
        raise ChartError(f"日 K 没取到：{exc}") from None
    df = hist.df
    if not len(df):
        raise ChartError(f"{sym.canonical} 没有日 K")
    dates = pd.to_datetime(df["date"]).to_numpy(dtype="datetime64[D]")
    out = CnDay(sym, dates, df["raw_close"].to_numpy(dtype=float), df["factor"].to_numpy(dtype=float))
    need_quote = need == "turnover" or sym.kind == "etf"
    if need_quote:
        try:
            q = ds.get_quote(sym)
        except DataError as exc:
            if need == "turnover":
                raise ChartError(f"行情没取到，不知道流通股本：{exc}") from None
            q = {}
        if sym.kind == "etf" and q.get("limit_up") and q.get("prev_close"):
            out.etf_pct = float(q["limit_up"]) / float(q["prev_close"]) - 1
        out.float_shares, out.float_note = _float_shares(q)
    return out


def frame_days(df: pd.DataFrame) -> np.ndarray:
    """K 线表每一根所在的日子（分钟线取日期部分）。"""
    return pd.to_datetime(df["date"]).dt.normalize().to_numpy(dtype="datetime64[D]")


def first_day(df: pd.DataFrame) -> date:
    """取日线要从哪天起（这张表第一根的前一个月，好拿到第一根前一天的收盘价）。"""
    if not len(df):
        return date.today()
    return (pd.Timestamp(df["date"].iloc[0]).normalize() - pd.Timedelta(days=31)).date()


def loader(sym, period: str, adjust: str):
    """给指标的 ctx["cn"]：(need, df) -> (CnDay, 价格口径)。need：limits / turnover；df 是要算的那张 K 线表。
    一次请求里同样的只取一次；不是 A 股、是指数时抛 ChartError（说法给人看）。周期由指标自己判断。"""
    cache: dict = {}
    basis = "qfq" if adjust == "qfq" and not str(period).endswith("m") else "none"

    def get(need: str, df: pd.DataFrame) -> tuple[CnDay, str]:
        check(sym, need)
        start = first_day(df)
        hit = cache.get(need)
        if hit is None or hit[1] > start:
            hit = (load(sym, start, need), start)
            cache[need] = hit
        return hit[0], basis
    return get
