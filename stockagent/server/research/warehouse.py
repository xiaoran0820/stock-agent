"""本地数据仓：把一个股票池的日线存到本机，研究的各项计算都从这里读，不再逐次联网。

存在哪：`data_dir/research/bars/<统一代码>.npz`，一只股票一个文件（numpy 的压缩格式；没有 pyarrow），
里面是原始价（不复权）的开高低收、成交量（股）、复权因子（复权价 = 原价 × 因子，最后一天的因子是 1）。
每只的日期范围、来源、什么时候取的记在 research.db 的 symbols 表里，列状态时不用逐个打开文件。

怎么取（CLAUDE.md 数据源那一条的规矩）：
- A 股：腾讯的**原始价**日线 × **新浪的复权因子**（`backtest/signal_lab.py` 的 `prices --cn-factor sina` 用的就是这个
  办法，800 只取下来没出问题）。不碰腾讯的 A 股复权接口（`fqkline`）：取得太密会 HTTP 501 一个多小时。
- 港股、美股：腾讯的复权数据（`data.service.get_history`，和软件别处一样；这两个市场的复权接口不受那个限流影响）。
- 只用定下来的日 K（`ds.complete_bars`）：今天这根还没定下来就不存。
- 逐只取，每只之间停 `PAUSE` 秒；一只失败等一会儿再试（`RETRY_WAITS`），还不行就记下数据源的原话，接着取别的。
- 可续传：取完一只就落盘；同样的下载再点一次，已经是最新的跳过，只取缺的、旧的和上次失败的。
  "最新"的意思：在这个市场最近一次日 K 定下来（`markets.DAY_BAR_FINAL`）以后取的。

股票池：A 股指数的成分股用 `data.service.get_index_members`（选股用的同一个接口，取不全就报错）；
标普500 用 `backtest/rl_universe.json` 里存的名单（维基百科，2026-11-30 读取）；也可以自己列一组代码（同一个市场）。
**这些都是今天的名单**：退市、被调出的股票不在里面，回测过去有幸存者偏差，结果里会写明。

**按当时的成分股**（2026-12-26 加，kind 是 history 的三个池：上证50、沪深300、中证500）：名单按日期取自 Baostock
（`data/bs_client.py`、`data/index_history.py`，存在 `data_dir/research/members/<指数>.json`）。池里放的是历史上进过名单的
全部股票，面板多一张 `member`（日期 × 股票：那天在不在名单里）：
- 排名、分组、选股、等权基准只在当天的成分股里做（`Panel.eligible`、`common.only_members`）；
- 按时间算的（滚动窗口、收益、估协方差的回看）仍然用完整的行情——进名单以前的价格当时也看得到；
- 名单查到哪天为止写在说明里；比那天晚 `STALE_DAYS` 天以后的日子没有名单，不放进面板（不拿过期的名单接着算：
  留在面板里的话，回测、基准、配置会拿着最后一次调仓的持仓一直算下去）；
- 进过名单、却没有存下日线的股票（代码后来换了的公司、数据源没有的）数出来写在说明里：偏差小了，不是没了；
  存下的日线开始得比进名单晚的也算缺着。同一只股票的日线几个池共用一个文件，下载时照更早的起点取，不把它改短；
- 留出期和它对应的那个"今天名单"的池共用（`holdout_pool`）：同一个指数、同一段行情，不能各记各的。
Baostock 的客户端是可选的，没装时这三个池下载不了，说明里写原因，别的池不受影响。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field, fields
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

import numpy as np

from ...data import index_history
from ...data.http import DataError
from ...markets import (CHINEXT_REFORM, DAY_BAR_FINAL, MARKET_TZ, Symbol, SymbolError, parse_symbol,
                        price_limit_pct)
from .common import ResearchError, day_str, digest, now_iso, parse_day
from .db import ResearchDB, dumps, loads
from .jobs import Job

log = logging.getLogger(__name__)

HISTORY_SUFFIX = "_hist"            # 「按当时的成分股」的池：<指数>_hist
STALE_DAYS = 35                     # 名单查到的那天以后，再过这么多天的日子就算没有名单（粗查 4 周一次，加一周余量）
GONE_DAYS = 400                     # 最后一根日 K 比今天早这么多天的股票（退市、换了代码、长期停牌）……
RECHECK_GONE = 30 * 86400           # ……不用每次更新都重取，隔这么久（秒）再看一次有没有新行情

PAUSE = 1.0                         # 每只之间停多久（秒）
RETRY_WAITS = (5.0, 15.0, 45.0)     # 一只失败以后，第几次重试前等多久
DEFAULT_START = "2010-01-01"
EARLIEST_START = date(2000, 1, 1)
MAX_CUSTOM = 200                    # 自己列的股票池最多几只
BYTES_PER_BAR = 24                  # 估算占用空间用：每根日 K 压缩后的字节数。合成数据上量的约 15，真实的成交量更杂，按 24 估
UNIVERSE_FILE = Path(__file__).resolve().parents[2] / "backtest" / "rl_universe.json"
SECOND_CLASS = ("GOOG", "FOX", "NWS")      # 同一家公司的第二类股票，只取第一类（和 signal_lab 一样）

SURVIVOR_NOTE = ("名单是今天的成分股：退市、被调出的股票不在里面，拿它回测过去有幸存者偏差（偏乐观）。")
CUSTOM_SURVIVOR_NOTE = ("名单是现在列的：列的时候已经知道这些公司后来怎样，退市的也不在里面，"
                        "拿它回测过去有幸存者偏差（偏乐观）。")


HISTORY_SHORT_NOTE = ("名单按当时的成分股算（Baostock，每周一份）：每天只有当天名单里的股票参加排名、分组、选股，"
                      "退市、被调出的也在里面。幸存者偏差比用今天的名单小，但没有消掉：代码后来换了的公司、"
                      "数据源没有的股票取不到（下载完看这个池的说明里缺了几只）。")
HISTORY_HELP = ("{name}历史上进过名单的全部股票；每天只有当天名单里的参加排名、分组、选股，退市、被调出的股票也在里面，"
                "拿它回测过去，幸存者偏差比用今天的名单小得多。名单按周取自 Baostock（证券宝，{first} 起），"
                "要先装它的客户端；第一次取名单要十几到几十分钟，进过名单的股票比今天的成分股多几倍，下载也久。")


def survivor_note(kind: str | None) -> str:
    """幸存者偏差的说明：自己列的池不是"成分股"，说法不一样；按当时的成分股算的池另有一套（面板里的更细）。"""
    if kind == "history":
        return HISTORY_SHORT_NOTE
    return CUSTOM_SURVIVOR_NOTE if kind == "custom" else SURVIVOR_NOTE


def history_index(pool_id: str) -> str | None:
    """「按当时的成分股」的池用的是哪个指数的历史名单；别的池返回 None。"""
    base = pool_id[:-len(HISTORY_SUFFIX)] if isinstance(pool_id, str) and pool_id.endswith(HISTORY_SUFFIX) else ""
    return base if base in index_history.INDEXES else None


def holdout_pool(pool_id: str) -> str:
    """留出期记在哪个池上：「按当时的成分股」的池和它对应的那个今天名单的池共用一份。"""
    return history_index(pool_id) or pool_id


@dataclass(frozen=True)
class PoolDef:
    id: str
    name: str
    market: str
    kind: str                      # index（取指数成分）| static（存在仓库里的名单）| custom（自己列的）| history（按当时的成分股）
    help: str
    board: str = ""                # A 股指数成分：排行榜的板块代码
    min_total: int = 1
    benchmark: str = ""            # 指数本身的代码（只用来说明，不参与计算）


def _index_pools() -> list[PoolDef]:
    """A 股指数池：板块代码和"起码该有几只"取自选股的股票池定义（screen.UNIVERSES），同一套规矩。"""
    from ... import screen
    out = []
    for uid in ("sz50", "hs300", "zz500", "cyb_index", "kc50", "zz1000"):
        u = screen.UNIVERSES.get(uid)
        if u is None or not u.index:
            continue
        out.append(PoolDef(u.id, u.name, "CN", "index", u.help + " 成分股取自腾讯行情的指数板块（当天的名单）。",
                           board=u.index, min_total=u.min_total, benchmark=u.benchmark))
    return out


HISTORY_FIRST = {"sz50": "2006 年 1 月", "hs300": "2006 年 1 月", "zz500": "2007 年 1 月"}     # 2026-12-26 实测


def _history_pools() -> list[PoolDef]:
    """按当时的成分股：Baostock 有历史名单的三个指数。"""
    from ... import screen
    out = []
    for index, (name, _) in index_history.INDEXES.items():
        u = screen.UNIVERSES.get(index)
        out.append(PoolDef(index + HISTORY_SUFFIX, f"{name}（按当时的成分股）", "CN", "history",
                           HISTORY_HELP.format(name=name, first=HISTORY_FIRST.get(index, "2006 年")),
                           benchmark=u.benchmark if u else ""))
    return out


def catalog() -> list[PoolDef]:
    pools = _index_pools() + _history_pools()
    pools.append(PoolDef("sp500", "标普500", "US", "static",
                         "美国市值最大的约 500 家公司。名单取自维基百科 List of S&P 500 companies（2026-11-30 读取，"
                         "存在 backtest/rl_universe.json）；同一家公司的第二类股票（GOOG、FOX、NWS）不重复取。",
                         benchmark="INX.US"))
    return pools


def find_pool_def(pool_id: str) -> PoolDef | None:
    return next((p for p in catalog() if p.id == pool_id), None)


# ---------------------------------------------------------------- 名单 ----

def static_members(pool_id: str) -> tuple[list[str], dict[str, str], str]:
    """仓库里存的名单：(统一代码, {代码: 名字}, 来源说明)。"""
    with open(UNIVERSE_FILE, encoding="utf-8") as fh:
        u = json.load(fh)
    if pool_id == "sp500":
        part = u["sp500"]
        codes = sorted(set(part["代码"]) - set(SECOND_CLASS))
        return [parse_symbol(c).canonical for c in codes], {}, f"{part['来源']}，{part['读取日期']} 读取"
    raise ResearchError(f"没有这个名单：{pool_id}")


def index_members(pdef: PoolDef) -> tuple[list[str], int, str]:
    """A 股指数今天的成分股（联网）：(统一代码, 翻页漏掉的只数, 来源说明)。"""
    from ...data import service as ds
    members = ds.get_index_members(pdef.board, pdef.min_total)
    src = f"腾讯行情的指数板块 {pdef.board}，{date.today().isoformat()} 取的当天名单"
    return sorted(members.symbols), int(members.missing), src


def fetch_history(index: str, old, root: Path, job: Job | None = None):
    """联网：用 Baostock 取（或接着取）一个指数的历史成分股，每查完一格就存一次。测试里换成替身。
    没装客户端、连不上、被限制时抛 DataError（原话照给，不重试、不绕，见 data/bs_client.py）。"""
    from ...data import bs_client
    ok, why = bs_client.available()
    if not ok:
        raise bs_client.BaostockError(why, "unavailable")

    def tell(p: dict) -> None:
        if job is not None:
            job.check()                                              # 用户叫停：到这一格为止的已经存下了
            job.progress(done=p["done"], total=p["total"], stage="名单",
                         message=f"在取{p['name']}的历史成分股：查到 {p['day']}，记下 {p['changes']} 次调整")

    members_dir = root / "members"
    with bs_client.Session(bs_client.Usage(root / "baostock_usage.json")) as session:
        return index_history.build(session.members, index, old=old, progress=tell,
                                   checkpoint=lambda h: index_history.save(members_dir, h), source=bs_client.SOURCE)


def parse_custom(symbols: list[str]) -> tuple[list[str], str]:
    """自己列的代码：解析、去重、同一个市场。返回 (统一代码, 市场)。"""
    out, markets, bad = [], set(), []
    for text in symbols:
        try:
            sym = parse_symbol(str(text))
        except SymbolError:
            bad.append(str(text)[:20])
            continue
        if sym.kind == "index":
            bad.append(f"{sym.canonical}（指数不能交易）")
            continue
        if sym.canonical not in out:
            out.append(sym.canonical)
            markets.add(sym.market)
    if bad:
        raise ResearchError("这些代码认不出来：" + "、".join(bad[:10]) + ("…" if len(bad) > 10 else "") +
                            "。中文名称请先在行情页搜到代码。")
    if not out:
        raise ResearchError("至少要有一只股票")
    if len(out) > MAX_CUSTOM:
        raise ResearchError(f"自己列的股票池最多 {MAX_CUSTOM} 只")
    if len(markets) > 1:
        raise ResearchError("一个股票池里只能放同一个市场的股票（交易日历和币种要一致）")
    return out, markets.pop()


# ---------------------------------------------------------------- 取数 ----

@dataclass
class Bars:
    """一只股票的日线（原始价）和复权因子。"""
    symbol: str
    market: str
    dates: np.ndarray               # datetime64[D]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray              # 股
    factor: np.ndarray              # 复权价 = 原价 × 因子
    source: str = ""
    quality: str = "total_return"
    note: str = ""
    exhausted: bool = False         # 取到了上市第一天
    lot: int = 0                    # 每手股数（港股按行情给的；0 表示按市场默认）
    name: str = ""


def _fetch_cn(sym: Symbol, start: date) -> Bars:
    """A 股：腾讯原始价 + 新浪复权因子。"""
    from ...backtest.signal_lab import SINA, sina_factor
    from ...data import tencent
    code = tencent._kline_code(sym)
    rows, exhausted = tencent._collect("kline/kline", code, start, tencent.RAW_PAGE, None)
    mult = tencent._volume_mult(sym)
    keep = []
    for r in rows:
        if r[0] < start.isoformat():
            continue
        try:
            o, c, h, l, v = (float(x) for x in r[1:6])
        except (TypeError, ValueError):
            continue
        if min(o, c, h, l) > 0:
            keep.append((r[0], o, h, l, c, v * mult))
    if not keep:
        raise DataError(f"没有取到 {sym.canonical} 的日线")
    dates = np.array([k[0] for k in keep], dtype="datetime64[D]")
    arr = np.array([k[1:] for k in keep], dtype=float)
    factor = np.ones(len(dates)) if sym.kind == "index" else sina_factor(sym.code, dates)
    return Bars(sym.canonical, "CN", dates, arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3], arr[:, 4], factor,
                source=f"腾讯原始价 × {SINA}", exhausted=exhausted)


def _fetch_other(sym: Symbol, start: date) -> Bars:
    """港股、美股：腾讯的复权数据（和软件别处一样）。"""
    from ...data import service as ds
    hist = ds.get_history(sym, start, None, warmup_days=0)
    try:                                                    # 不占着内存缓存（一整个池的长历史很大）
        ds._cache._data.pop(("hist", sym.canonical), None)
    except AttributeError:
        pass
    if "暂时没取到" in (hist.note or ""):
        raise DataError(hist.note)
    df = hist.df[hist.df["date"] >= np.datetime64(start)]
    if df.empty:
        raise DataError(f"没有取到 {sym.canonical} 的日线")
    return Bars(sym.canonical, sym.market, df["date"].to_numpy(dtype="datetime64[D]"),
                df["raw_open"].to_numpy(float), df["raw_high"].to_numpy(float), df["raw_low"].to_numpy(float),
                df["raw_close"].to_numpy(float), df["volume"].to_numpy(float), df["factor"].to_numpy(float),
                source="腾讯复权数据", quality=hist.quality, note=hist.note or "", exhausted=hist.exhausted)


def fetch_bars(symbol: str, start: date) -> Bars:
    """真实取数（联网）。测试里换成合成数据。"""
    sym = parse_symbol(symbol)
    bars = _fetch_cn(sym, start) if sym.market == "CN" else _fetch_other(sym, start)
    return drop_unsettled(bars)


def drop_unsettled(bars: Bars, now: datetime | None = None) -> Bars:
    """今天这根日 K 还没定下来就去掉（和回测、信号一个规矩，见 data.service.complete_bars）。"""
    from ...markets import day_bar_final
    tz = MARKET_TZ[bars.market]
    local = (now or datetime.now(tz)).astimezone(tz)
    if len(bars.dates) and bars.dates[-1] >= np.datetime64(local.date()) and not day_bar_final(bars.market, local):
        cut = slice(0, len(bars.dates) - 1)
        bars = Bars(bars.symbol, bars.market, bars.dates[cut], bars.open[cut], bars.high[cut], bars.low[cut],
                    bars.close[cut], bars.volume[cut], bars.factor[cut], bars.source, bars.quality, bars.note,
                    bars.exhausted, bars.lot, bars.name)
        if len(bars.factor) and bars.factor[-1] > 0:           # 因子以最后一根为 1
            bars.factor = bars.factor / bars.factor[-1]
    return bars


def quote_info(symbols: list[str]) -> dict[str, dict]:
    """名字和每手股数（联网，一批 50 只）。取不到不算错：名字空着，每手按市场默认。"""
    from ...data import service as ds
    out = {}
    for i in range(0, len(symbols), 50):
        try:
            for q in ds.get_quotes(symbols[i:i + 50]):
                if not q.get("error"):
                    out[q["symbol"]] = {"name": q.get("name") or "", "lot": int(q.get("lot_size") or 0)}
        except DataError:
            continue
    return out


def settled_cutoff(market: str, now: datetime | None = None) -> datetime:
    """这个市场最近一次日 K 定下来的时刻（工作日的 DAY_BAR_FINAL；不识别节假日）。在这以后取的算最新。"""
    tz = MARKET_TZ[market]
    local = (now or datetime.now(tz)).astimezone(tz)
    for k in range(0, 10):
        day = local.date() - timedelta(days=k)
        if day.weekday() >= 5:
            continue
        moment = datetime.combine(day, DAY_BAR_FINAL[market], tz)
        if moment <= local:
            return moment
    return local - timedelta(days=7)                       # 到不了这里


# ---------------------------------------------------------------- 面板 ----

@dataclass
class Panel:
    """一个股票池在一段日期上的日线：行是日期，列是股票，没有行情（还没上市、停牌）的格子是 NaN。

    open/high/low/close 是复权价（原价 × 因子，相当于分红再投资）；raw_close 是当时的真实股价（算一手多少钱、成交额）。
    涨跌停标记只有 A 股有（算法和 data.service._build_history 一样）。"""
    pool: str
    market: str
    symbols: list[str]
    names: list[str]
    lots: np.ndarray                # 每只的每手股数
    dates: np.ndarray               # datetime64[D]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    factor: np.ndarray
    up_open: np.ndarray
    dn_open: np.ndarray
    up_close: np.ndarray
    dn_close: np.ndarray
    notes: list[str] = field(default_factory=list)
    version: str = ""
    member: np.ndarray | None = None    # 日期 × 股票：那天在不在名单里（只有「按当时的成分股」的池有，别的池是 None）

    @property
    def raw_close(self) -> np.ndarray:
        return self.close / self.factor

    @property
    def valid(self) -> np.ndarray:
        return np.isfinite(self.close)

    @property
    def eligible(self) -> np.ndarray:
        """那天能参加排名、分组、选股的格子：有行情，而且（有名单的池）那天在名单里。"""
        return self.valid if self.member is None else self.valid & self.member

    def __len__(self) -> int:
        return len(self.dates)

    def index_of(self, day) -> int:
        """不晚于 day 的最后一个交易日的位置（没有就是 -1）。"""
        return int(np.searchsorted(self.dates, np.datetime64(day_str(day), "D"), side="right")) - 1

    def first_on_or_after(self, day) -> int:
        """不早于 day 的第一个交易日的位置（都早于它就是 len）。"""
        return int(np.searchsorted(self.dates, np.datetime64(day_str(day), "D"), side="left"))

    def slice(self, i0: int, i1: int) -> "Panel":
        """第 i0 到 i1 行（含两头）。"""
        s = slice(max(0, i0), i1 + 1)
        return Panel(self.pool, self.market, self.symbols, self.names, self.lots, self.dates[s], self.open[s],
                     self.high[s], self.low[s], self.close[s], self.volume[s], self.factor[s], self.up_open[s],
                     self.dn_open[s], self.up_close[s], self.dn_close[s], list(self.notes), self.version,
                     None if self.member is None else self.member[s])

    def until(self, day) -> "Panel":
        return self.slice(0, self.index_of(day))

    def between(self, start=None, end=None) -> "Panel":
        i0 = 0 if start is None else int(np.searchsorted(self.dates, np.datetime64(day_str(start), "D"), side="left"))
        i1 = len(self.dates) - 1 if end is None else self.index_of(end)
        return self.slice(i0, i1)

    def field(self, name: str) -> np.ndarray:
        if name == "raw_close":
            return self.raw_close
        if name == "amount":
            return self.raw_close * self.volume
        if name == "member":
            if self.member is None:
                raise ResearchError("这个股票池没有按日期的名单（只有「按当时的成分股」的池有 member）")
            return self.member.astype(float)
        return getattr(self, name)


def limit_flags(sym: Symbol, raw_open: np.ndarray, raw_close: np.ndarray, factor: np.ndarray,
                dates: np.ndarray) -> tuple[np.ndarray, ...]:
    """A 股的涨跌停：参考价 = 前一根收盘（除权日按因子折算），涨停价、跌停价四舍五入到分。
    和 data.service._build_history 同一个算法；price_limit_pct 只在创业板改革那天变，所以按那天前后各算一次。"""
    n = len(dates)
    zeros = np.zeros(n, dtype=bool)
    if sym.market != "CN" or sym.kind == "index" or n < 2:
        return zeros, zeros.copy(), zeros.copy(), zeros.copy()
    before = price_limit_pct(sym, CHINEXT_REFORM - timedelta(days=1)) or 0.0
    after = price_limit_pct(sym, CHINEXT_REFORM) or 0.0
    pct = np.where(dates >= np.datetime64(CHINEXT_REFORM), after, before)
    step = np.ones(n)
    step[1:] = factor[:-1] / factor[1:]
    prev = np.full(n, np.nan)
    prev[1:] = raw_close[:-1] * step[1:]
    digits = 3 if sym.kind == "etf" else 2
    k = 10.0 ** digits
    with np.errstate(invalid="ignore"):
        lu = np.floor(prev * (1 + pct) * k + 0.5 + 1e-9) / k
        ld = np.floor(prev * (1 - pct) * k + 0.5 + 1e-9) / k
        return (raw_open >= lu - 1e-6, raw_open <= ld + 1e-6, raw_close >= lu - 1e-6, raw_close <= ld + 1e-6)


HISTORY_SIZE = {"sz50_hist": 200, "hs300_hist": 900, "zz500_hist": 2000}     # 还没取名单时估下载量用：进过名单的大约几只


def history_member(hist, dates: np.ndarray, symbols: list[str],
                   has_bar: np.ndarray | None = None) -> tuple[np.ndarray, list[str], int]:
    """历史成分股 → 面板上的「那天在不在名单里」（日期 × 股票）、给人看的说明、前多少行有名单可用。

    第一份名单以前的日子没有名单：整行是假，不参加计算（行情仍然用来预热）。名单查到的那天以后再过 STALE_DAYS 天的
    日子也没有名单：这里整行是假，`_build_panel` 再把这些行从面板里去掉——留着的话，回测、基准、资产配置会拿着
    最后一次调仓的持仓一直算到数据的最后一天（2026-12-26 复查时发现的）。has_bar（日期 × 股票，那天有没有日线）给了的话，
    名单里的股票要是存下的日线还没开始（起始日期取晚了，或者另一个池把它取短了），那些日子也算缺着。"""
    dates = np.asarray(dates).astype("datetime64[D]")
    member = hist.mask(dates, symbols)
    last_ok = np.datetime64(hist.checked_to, "D") + np.timedelta64(STALE_DAYS, "D")
    stale = dates > last_ok
    usable = int(len(dates) - stale.sum())                      # 日期是排好的：过期的那些行连着排在最后
    member[stale] = False
    everyone = hist.union()
    listed = hist.mask(dates, everyone).sum(axis=1)             # 每天名单里该有几只（不管有没有存下日线）
    listed[stale] = 0
    late = member & ~np.maximum.accumulate(np.asarray(has_bar, dtype=bool), axis=0) if has_bar is not None else None
    late_n = int(late.any(axis=0).sum()) if late is not None else 0
    have = (member & ~late).sum(axis=1) if late_n else member.sum(axis=1)
    days = np.flatnonzero(listed > 0)
    notes = [f"名单按当时的成分股算：{hist.source or '历史成分股'}，第一份是 {hist.first}，查到 {hist.checked_to}，"
             f"其间记下 {len(hist.changes)} 次调整。每天只有当天名单里的股票参加排名、分组、选股和等权基准；"
             "没进名单以前、调出以后的行情只用来算指标（滚动窗口、收益）。"]
    absent = [s for s in everyone if s not in set(symbols)]
    if len(days):
        share = have[days] / listed[days]
        worst = int(days[int(np.argmin(share))])
        typical = int(np.median(listed[days]))
        text = (f"历史上进过名单的 {len(everyone)} 只里，面板里有 {len(everyone) - len(absent)} 只；每天名单里约 {typical} 只。")
        why = []
        if absent:
            why.append(f"没有存下日线的 {len(absent)} 只（代码后来换了的公司、数据源没有的，或者这次没取到）在名单里的那些日子缺着")
        if late_n:
            why.append(f"有 {late_n} 只存下的日线开始得比它进名单晚（下载的起始日期晚、别的池把这只的日线取短了，或者那时停着牌），"
                       "开头那段日子缺着")
        if why:
            text += ("；".join(why) + f"：按天算，名单里的股票平均有 {share.mean():.1%} 在面板里，"
                     f"最少的一天 {share.min():.1%}（{day_str(dates[worst])}）。")
        notes.append(text)
    notes.append(("幸存者偏差比用今天的名单小，但没有消掉：缺着的那几只多半正是后来出了事的；" if absent else
                  "进过名单的股票都存了日线，但有的开头缺着一段，幸存者偏差不能说完全没有：" if late_n else
                  "进过名单的股票都有日线，但幸存者偏差不能说完全没有：")
                 + "调出名单以后又一年没有行情的持仓（退市、被合并、换了代码）在回测里按最后一个收盘价了结，"
                   "实际可能拿不到这个价，退市以后的损失没算。")
    first = np.datetime64(hist.first, "D")
    if len(dates) and dates[0] < first:
        notes.append(f"{hist.first} 以前没有名单，那段日子不参加计算（行情仍然用来给指标预热）。")
    if stale.any():
        notes.append(f"名单只查到 {hist.checked_to}：{day_str(dates[usable])} 起的 {int(stale.sum())} 个交易日没有名单，"
                     "没放进面板、不参加计算（不拿过期的名单接着算）。在数据仓里再点一次下载会接着取名单。")
    notes.append("公式里先做截面运算（cs_rank 这类）、外面再套滚动窗口的，一只股票进名单以后要攒够窗口那么多天才有值。")
    return member, notes, usable


# ---------------------------------------------------------------- 仓库 ----

def frozen_view(panel: Panel) -> Panel:
    """同一份面板的只读视图：数组不拷贝、改不了，列表是新的。交给别的模块读，改不坏这边缓存着的那份。"""
    kw = {}
    for f in fields(panel):
        v = getattr(panel, f.name)
        if isinstance(v, np.ndarray):
            v = v.view()
            v.flags.writeable = False
        elif isinstance(v, list):
            v = list(v)
        kw[f.name] = v
    return Panel(**kw)


class WarehouseReader:
    """别的模块读数据仓用的（经 deps.events 的 "research.warehouse" 话题拿到，见 api.py）：只有这四个读的方法，
    没有下载、删除、改名单；面板是只读视图。数据包括留出期以后的那段——留出期只管研究模块里的研究。"""

    __slots__ = ("_w",)

    def __init__(self, warehouse: "Warehouse") -> None:
        self._w = warehouse

    def pools(self) -> list[dict]:
        """存下的股票池（名单、市场、下载起点……），最近更新的在前。"""
        return self._w.pools()

    def data_version(self, pool: dict) -> str:
        """这个池现在的数据版本（哪只什么时候取的、取到哪天）：变了就该重读。"""
        return self._w.data_version(pool)

    def symbol_rows(self, symbols: list[str]) -> dict[str, dict]:
        """每只的状态：取到哪天、什么时候取的、有没有存日线、出错的原话。"""
        return self._w.symbol_rows(list(symbols))

    def panel(self, pool_id: str) -> Panel:
        """整个池的日线面板（复权价，日期 × 股票），只读。没有这个池时抛 ResearchError。"""
        return frozen_view(self._w.panel(pool_id))


class Warehouse:
    def __init__(self, root: Path, db: ResearchDB, fetch: Callable[[str, date], Bars] = fetch_bars,
                 members: Callable[[PoolDef], tuple[list[str], int, str]] = index_members,
                 quotes: Callable[[list[str]], dict[str, dict]] = quote_info,
                 pause: float = PAUSE, retry_waits: tuple[float, ...] = RETRY_WAITS,
                 history: Callable = fetch_history) -> None:
        self.root = root
        self.bars_dir = root / "bars"
        self.bars_dir.mkdir(parents=True, exist_ok=True)
        self.members_dir = root / "members"               # 历史成分股（按当时的成分股的池用）
        self._history_stamps: dict[str, tuple] = {}
        self.db = db
        self.fetch, self.members, self.quotes, self.history = fetch, members, quotes, history
        self.pause, self.retry_waits = pause, retry_waits
        self._panel_lock = threading.Lock()
        self._panels: dict[str, Panel] = {}           # 最近读过的面板（每个池一个），数据变了就作废

    # ---- 股票池 ----
    def pool(self, pool_id: str) -> dict | None:
        row = self.db.row("SELECT data FROM pools WHERE id=?", (pool_id,))
        return loads(row["data"], None) if row else None

    def pools(self) -> list[dict]:
        return [loads(r["data"], {}) for r in self.db.rows("SELECT data FROM pools ORDER BY updated_at DESC")]

    def save_pool(self, data: dict) -> dict:
        data = dict(data, updated_at=now_iso())
        self.db.execute("INSERT INTO pools (id, data, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                        (data["id"], dumps(data), data["updated_at"]))
        return data

    def create_custom(self, name: str, symbols: list[str]) -> dict:
        codes, market = parse_custom(symbols)
        name = (name or "").strip()[:40] or "自己列的股票池"
        pool_id = "custom-" + digest(sorted(codes), 8)
        old = self.pool(pool_id) or {}
        return self.save_pool({**old, "id": pool_id, "name": name, "market": market, "kind": "custom",
                               "members": codes, "names": old.get("names", {}),
                               "members_source": "自己列的代码", "members_at": now_iso(), "missing": 0,
                               "start": old.get("start", DEFAULT_START)})

    def delete_pool(self, pool_id: str) -> dict:
        """删掉这个池和只属于它的数据文件（别的池也用到的股票留着）。历史成分股的名单文件不删：
        它很小，重新取一遍要向 Baostock 查几百次。"""
        pool = self.pool(pool_id)
        if pool is None:
            raise ResearchError("没有这个股票池")
        others = {s for p in self.pools() if p["id"] != pool_id for s in p.get("members", [])}
        removed = 0
        for sym in pool.get("members", []):
            if sym in others:
                continue
            path = self._path(sym)
            if path.exists():
                path.unlink()
                removed += 1
            self.db.execute("DELETE FROM symbols WHERE symbol=?", (sym,))
        self.db.execute("DELETE FROM pools WHERE id=?", (pool_id,))
        self._forget(pool_id)
        return {"removed_files": removed}

    # ---- 单只的文件 ----
    def _path(self, symbol: str) -> Path:
        return self.bars_dir / (symbol.replace("/", "_") + ".npz")

    def save_bars(self, bars: Bars, start: date) -> None:
        path = self._path(bars.symbol)
        tmp = path.with_suffix(".tmp.npz")
        meta = {"symbol": bars.symbol, "market": bars.market, "source": bars.source, "quality": bars.quality,
                "note": bars.note, "exhausted": bars.exhausted, "lot": bars.lot, "name": bars.name,
                "start": start.isoformat(), "fetched_at": time.time()}
        days = bars.dates.astype("datetime64[D]").astype(np.int64)
        np.savez_compressed(tmp, date=days, open=bars.open, high=bars.high, low=bars.low, close=bars.close,
                            volume=bars.volume, factor=bars.factor, meta=np.array(json.dumps(meta, ensure_ascii=False)))
        os.replace(tmp, path)
        n = len(days)
        self.db.execute(
            "INSERT INTO symbols (symbol, market, first, last, bars, start, exhausted, fetched_at, source, quality, note,"
            " error, error_at, size) VALUES (?,?,?,?,?,?,?,?,?,?,?,'',0,?) ON CONFLICT(symbol) DO UPDATE SET"
            " market=excluded.market, first=excluded.first, last=excluded.last, bars=excluded.bars, start=excluded.start,"
            " exhausted=excluded.exhausted, fetched_at=excluded.fetched_at, source=excluded.source, quality=excluded.quality,"
            " note=excluded.note, error='', error_at=0, size=excluded.size",
            (bars.symbol, bars.market, day_str(bars.dates[0]) if n else None, day_str(bars.dates[-1]) if n else None, n,
             start.isoformat(), int(bars.exhausted), meta["fetched_at"], bars.source, bars.quality, bars.note,
             path.stat().st_size))

    def load_bars(self, symbol: str) -> tuple[dict, dict[str, np.ndarray]] | None:
        path = self._path(symbol)
        if not path.exists():
            return None
        with np.load(path, allow_pickle=False) as z:
            meta = json.loads(str(z["meta"]))
            arrays = {k: z[k] for k in ("open", "high", "low", "close", "volume", "factor")}
            arrays["dates"] = z["date"].astype("datetime64[D]")
        return meta, arrays

    def note_error(self, symbol: str, market: str, message: str, start: date | None = None) -> None:
        """记下这只没取到（原话、时间）。start 是这次从哪天起要的：没存着日线的记下它，以后把起始日期改早了才知道该再问一次；
        存着日线的不动那一列——它说的是存着的文件从哪天起。"""
        self.db.execute("INSERT INTO symbols (symbol, market, error, error_at, start) VALUES (?,?,?,?,?) ON CONFLICT(symbol) DO "
                        "UPDATE SET error=excluded.error, error_at=excluded.error_at, "
                        "start=CASE WHEN COALESCE(symbols.bars, 0) > 0 THEN symbols.start ELSE excluded.start END",
                        (symbol, market, message[:300], time.time(), start.isoformat() if start else None))

    def symbol_rows(self, symbols: list[str]) -> dict[str, dict]:
        if not symbols:
            return {}
        out = {}
        for i in range(0, len(symbols), 500):
            part = symbols[i:i + 500]
            marks = ",".join("?" * len(part))
            for r in self.db.rows(f"SELECT * FROM symbols WHERE symbol IN ({marks})", tuple(part)):
                out[r["symbol"]] = r
        return out

    @staticmethod
    def ended(row: dict | None) -> bool:
        """很久没有行情的（退市、换了代码、长期停牌）：上次取的时候，最后一根日 K 已经是 GONE_DAYS 天以前的了。"""
        if not row or not row.get("bars") or not row.get("last") or not row.get("fetched_at"):
            return False
        return (datetime.fromtimestamp(float(row["fetched_at"])).date() - parse_day(row["last"])).days > GONE_DAYS

    def is_fresh(self, row: dict | None, start: date, market: str, now: datetime | None = None) -> bool:
        """已经存了、覆盖到要的起始日期（或者上市晚于它）、在最近一次日 K 定下来以后取的。"""
        if not row or not row.get("bars"):
            return False
        covers = bool(row.get("exhausted")) or (row.get("start") or "9999") <= start.isoformat()
        fetched = float(row.get("fetched_at") or 0)
        if covers and self.ended(row):
            # 上次取的时候就已经没有新的了，隔一个月再看一次
            moment = (now or datetime.now(MARKET_TZ[market])).timestamp()
            if moment - fetched < RECHECK_GONE:
                return True
        return covers and fetched >= settled_cutoff(market, now).timestamp()

    # ---- 下载 ----
    def prepare_download(self, pool_id: str, start_text: str | None = None, symbols: list[str] | None = None,
                         name: str = "") -> dict:
        """下载前：确定是哪个池、从哪天起。自己列的池先建好。返回池的记录（名单可能等下载开始再取）。"""
        old = self.pool(pool_id) if pool_id and not symbols else None
        start = parse_day(start_text or (old or {}).get("start") or DEFAULT_START, "起始日期")
        if not EARLIEST_START <= start <= date.today():
            raise ResearchError(f"起始日期要在 {EARLIEST_START.isoformat()} 到今天之间")
        if symbols:
            pool = self.create_custom(name, symbols)
            return self.save_pool(dict(pool, start=start.isoformat()))
        pdef = find_pool_def(pool_id)
        if pdef is None and (old is None or old.get("kind") != "custom"):
            raise ResearchError("没有这个股票池")
        base = old or {"id": pdef.id, "name": pdef.name, "market": pdef.market, "kind": pdef.kind,
                       "members": [], "names": {}, "members_source": "", "members_at": None, "missing": 0}
        return self.save_pool(dict(base, start=start.isoformat()))

    def estimate(self, pool: dict, start: date) -> dict:
        n = len(pool.get("members") or []) or {"sz50": 50, "hs300": 300, "zz500": 500, "cyb_index": 100,
                                               "kc50": 50, "zz1000": 1000, "sp500": 500,
                                               **HISTORY_SIZE}.get(pool["id"], 100)
        years = max(0.1, (date.today() - start).days / 365.25)
        size = int(n * years * 245 * BYTES_PER_BAR)
        free = shutil.disk_usage(self.root).free
        return {"symbols": n, "years": round(years, 1), "bytes": size, "free_bytes": free}

    def download(self, job: Job, pool_id: str) -> dict:
        """后台任务：取名单，再逐只取日线。能停、能续。"""
        pool = self.pool(pool_id)
        if pool is None:
            raise ResearchError("没有这个股票池")
        start = parse_day(pool.get("start") or DEFAULT_START)
        notes: list[str] = []
        if pool["kind"] == "history":
            job.progress(stage="名单", message="在取历史成分股（Baostock）")
            hist, more = self._refresh_history(job, pool_id)
            notes += more
            names = {**hist.names, **{k: v for k, v in (pool.get("names") or {}).items() if v}}
            pool = self.save_pool(dict(pool, members=hist.union(), names=names, missing=0, members_at=now_iso(),
                                       members_source=f"{hist.source}，{hist.first} 起，查到 {hist.checked_to}",
                                       history=dict(hist.counts(), index=hist.index, digest=hist.digest())))
        if pool["kind"] in ("index", "static"):
            job.progress(stage="名单", message="在取成分股名单")
            pdef = find_pool_def(pool_id)
            try:
                if pool["kind"] == "index":
                    members, missing, src = self.members(pdef)
                    if missing:
                        notes.append(f"成分股名单翻页时漏了 {missing} 只（在容许范围内），这次没取到它们")
                else:
                    members, _, src = static_members(pool_id)
                    missing = 0
            except DataError as exc:
                raise ResearchError(f"成分股名单没取到：{exc}") from None
            pool = self.save_pool(dict(pool, members=members, members_source=src, members_at=now_iso(), missing=missing))
        members = list(pool.get("members") or [])
        if not members:
            raise ResearchError("股票池是空的")
        rows = self.symbol_rows(members)
        absent = [s for s in members if self.known_absent(rows.get(s), pool["kind"], start=start)]
        todo = [s for s in members if s not in set(absent) and not self.is_fresh(rows.get(s), start, pool["market"])]
        if absent:
            notes.append(f"有 {len(absent)} 只数据源里没有日线（代码后来换了的公司、退市太早的），这次没再去取；"
                         f"{RECHECK_GONE // 86400} 天后会再试一次。它们在名单里的那些日子缺着。")
        names = dict(pool.get("names") or {})
        need_info = [s for s in members if s not in names]
        if need_info and pool["kind"] != "history":            # 历史成分股的名字名单里带着；退市的行情接口也查不到
            job.progress(stage="名单", message="在取名字和每手股数")
            info = self.quotes(need_info)
            for s, v in info.items():
                names[s] = v.get("name", "")
                if v.get("lot"):
                    pool.setdefault("lots", {})[s] = v["lot"]
            pool = self.save_pool(dict(pool, names=names))
        total = len(todo)
        job.progress(done=0, total=total, stage="日线",
                     message=f"{len(members)} 只里 {len(members) - total} 只已经是最新，要取 {total} 只")
        failed: dict[str, str] = {}
        t0 = time.monotonic()
        for k, sym in enumerate(todo):
            job.check()
            since = start
            had = rows.get(sym) or {}
            if had.get("bars") and had.get("start"):
                # 同一只股票的日线几个池共用一个文件：别的池（或者这个池以前）从更早的日子取过，就照更早的取，
                # 不把存着的日线改短——不然那个池早年的日子里这只就没有行情了
                since = min(start, parse_day(had["start"]))
            bars = self._fetch_with_retries(job, sym, since, k, total)
            if isinstance(bars, str):
                failed[sym] = bars
                self.note_error(sym, pool["market"], bars, since)
            else:
                bars.lot = int((pool.get("lots") or {}).get(sym) or 0)
                bars.name = names.get(sym, "")
                self.save_bars(bars, since)
            elapsed = time.monotonic() - t0
            left = (total - k - 1) * elapsed / (k + 1)
            job.progress(done=k + 1, message=f"{sym} 好了，还剩 {total - k - 1} 只，约 {int(left // 60)} 分 {int(left % 60)} 秒")
            if k + 1 < total:
                job.sleep(self.pause)
        self._forget(pool_id)
        pool = self.save_pool(dict(pool, downloaded_at=now_iso(), failed=failed))
        msg = f"取了 {total - len(failed)} 只" + (f"，{len(failed)} 只没取到（再点一次会重试）" if failed else "")
        job.progress(stage="完成", message=msg)
        return {"pool": pool_id, "fetched": total - len(failed), "failed": failed, "skipped": len(members) - total,
                "notes": notes + [survivor_note(pool.get("kind"))]}

    # ---- 历史成分股 ----
    def history_of(self, pool_id: str):
        """这个池存下来的历史成分股；不是「按当时的成分股」的池、或者还没取过，返回 None。"""
        index = history_index(pool_id)
        if index is None:
            return None
        try:
            return index_history.load(self.members_dir, index)
        except DataError as exc:
            raise ResearchError(f"{exc}。在数据仓里再点一次下载会把名单从头取一遍（要向数据源查几百次）") from None

    def _history_stamp(self, pool_id: str) -> str:
        """名单的内容摘要加查到哪天（都会改变面板上的名单）。文件没动就不重读；重存一遍内容没变的，摘要也不变。"""
        index = history_index(pool_id)
        if index is None:
            return ""
        try:
            st = index_history.path_for(self.members_dir, index).stat()
        except OSError:
            return "none"
        key = (st.st_mtime_ns, st.st_size)
        hit = self._history_stamps.get(index)
        if hit is None or hit[0] != key:
            try:
                hist = index_history.load(self.members_dir, index)
                text = f"{hist.digest()}:{hist.checked_to}" if hist is not None else "none"
            except DataError:
                text = "broken"
            hit = self._history_stamps[index] = (key, text)
        return hit[1]

    def known_absent(self, row: dict | None, kind: str | None, now: float | None = None, start: date | None = None) -> bool:
        """按当时的成分股的池里，数据源明说没有的股票（换了代码的、退市太早的）：隔 RECHECK_GONE 再试一次，不用每次都去问。
        start 是这次要从哪天起取：比上次问的早（或者上次没记从哪天问的）就不算——"起始日以后一根都没有"也是这句话，
        起始日期改早以后，早年退市的那几只正是要补的。"""
        if kind != "history" or not row or row.get("bars"):
            return False
        if start is not None and (not row.get("start") or start.isoformat() < row["start"]):
            return False
        gone = any(w in (row.get("error") or "") for w in ("找不到", "没有取到", "无法识别"))
        return gone and (now or time.time()) - float(row.get("error_at") or 0) < RECHECK_GONE

    def _refresh_history(self, job: Job, pool_id: str):
        """取（或接着取）名单。没取成时：已经存下的还能用就用它（说明里写清查到哪天），一份都没有就报错。"""
        from .jobs import Cancelled
        index = history_index(pool_id)
        notes: list[str] = []
        try:
            old = index_history.load(self.members_dir, index)
        except DataError as exc:
            # 存着的名单文件读不了（格式变了，或者被别的东西改坏了）：改个名字留着，从头取一遍
            path = index_history.path_for(self.members_dir, index)
            bad = path.with_name(path.name + ".bad")
            os.replace(path, bad)
            self._history_stamps.pop(index, None)
            old = None
            notes.append(f"存着的历史成分股文件读不了（{exc}），改名成 {bad.name} 留着，这次把名单从头取了一遍")
        try:
            hist = self.history(index, old, self.root, job)
            index_history.save(self.members_dir, hist)
            return hist, notes
        except Cancelled:
            raise
        except DataError as exc:
            kept = self.history_of(pool_id)                      # 中途断的：断之前查完的那几格已经存下了
            if kept is None:
                raise ResearchError(f"历史成分股没取到：{exc}") from None
            return kept, [f"历史成分股这次没更新完：{exc}。先用已经存下的（查到 {kept.checked_to}），再点一次下载会接着取"]

    def _fetch_with_retries(self, job: Job, sym: str, start: date, k: int, total: int) -> Bars | str:
        """取一只；失败了等一会儿再试。返回 Bars，或者（试完还不行时）数据源的原话。"""
        last = ""
        for attempt in range(len(self.retry_waits) + 1):
            job.check()
            try:
                return self.fetch(sym, start)
            except (DataError, ValueError) as exc:
                last = str(exc)[:300] or type(exc).__name__
                if any(w in last for w in ("找不到", "没有取到", "无法识别")):
                    return last                                   # 代码不存在、没数据：不用再试
                if attempt < len(self.retry_waits):
                    wait = self.retry_waits[attempt]
                    job.progress(message=f"{sym}：{last}。{wait:g} 秒后第 {attempt + 1} 次重试（第 {k + 1}/{total} 只）")
                    job.sleep(wait)
        return last

    # ---- 状态 ----
    def status(self) -> list[dict]:
        out = []
        for pool in self.pools():
            members = pool.get("members") or []
            rows = self.symbol_rows(members)
            stored = [r for r in rows.values() if r.get("bars")]
            fresh = sum(1 for s in members if self.is_fresh(rows.get(s), parse_day(pool.get("start") or DEFAULT_START),
                                                            pool["market"]))
            errors = {s: r["error"] for s, r in rows.items() if r.get("error")}
            absent = sum(1 for s in members if self.known_absent(
                rows.get(s), pool.get("kind"), start=parse_day(pool.get("start") or DEFAULT_START)))
            fresh += absent                                   # 数据源里没有的：现在没什么可取的，不算"该更新"
            out.append({
                "history": pool.get("history"),               # 按当时的成分股的池：名单从哪天起、查到哪天、调整几次
                "absent": absent,
                "id": pool["id"], "name": pool["name"], "market": pool["market"], "kind": pool["kind"],
                "members": len(members), "stored": len(stored), "fresh": fresh, "errors": len(errors),
                "first": min((r["first"] for r in stored if r.get("first")), default=None),
                "last": max((r["last"] for r in stored if r.get("last")), default=None),
                "bars": sum(int(r.get("bars") or 0) for r in stored),
                "size": sum(int(r.get("size") or 0) for r in stored),
                "start": pool.get("start"), "members_source": pool.get("members_source", ""),
                "members_at": pool.get("members_at"), "downloaded_at": pool.get("downloaded_at"),
                "needs_update": bool(members) and fresh < len(members),
            })
        return out

    def symbols_view(self, pool_id: str) -> dict:
        pool = self.pool(pool_id)
        if pool is None:
            raise ResearchError("没有这个股票池")
        rows = self.symbol_rows(pool.get("members") or [])
        start = parse_day(pool.get("start") or DEFAULT_START)
        names = pool.get("names") or {}
        items = []
        for s in pool.get("members") or []:
            r = rows.get(s) or {}
            items.append({"symbol": s, "name": names.get(s, ""), "first": r.get("first"), "last": r.get("last"),
                          "bars": int(r.get("bars") or 0), "source": r.get("source", ""), "quality": r.get("quality", ""),
                          "fresh": self.is_fresh(r, start, pool["market"]), "error": r.get("error", ""),
                          "ended": self.ended(r),          # 很久没有行情了（多半退市或换了代码）：页面上不写"最新"
                          "fetched_at": datetime.fromtimestamp(r["fetched_at"]).isoformat(timespec="seconds")
                          if r.get("fetched_at") else None})
        return {"pool": {k: pool.get(k) for k in ("id", "name", "market", "kind", "members_source", "members_at",
                                                    "start", "missing", "history")}, "symbols": items,
                "notes": [survivor_note(pool.get("kind"))]}

    # ---- 读成面板 ----
    def _forget(self, pool_id: str) -> None:
        with self._panel_lock:
            self._panels.pop(pool_id, None)

    def data_version(self, pool: dict) -> str:
        rows = self.symbol_rows(pool.get("members") or [])
        parts = sorted((s, r.get("fetched_at"), r.get("last")) for s, r in rows.items() if r.get("bars"))
        stamp = self._history_stamp(str(pool.get("id") or ""))
        return digest(parts + [("history", stamp)] if stamp else parts)      # 没有名单的池：和以前算出来的一样

    def panel(self, pool_id: str) -> Panel:
        """整个池存下来的日线，读成面板（缓存一份，数据变了就重读）。没存的股票不进面板，写在 notes 里。"""
        pool = self.pool(pool_id)
        if pool is None:
            raise ResearchError("没有这个股票池，先在数据仓里下载")
        version = self.data_version(pool)
        with self._panel_lock:
            hit = self._panels.get(pool_id)
            if hit is not None and hit.version == version:
                return hit
        panel = self._build_panel(pool, version)
        with self._panel_lock:
            self._panels[pool_id] = panel
        return panel

    def _build_panel(self, pool: dict, version: str) -> Panel:
        members = pool.get("members") or []
        loaded, missing = [], []
        for s in members:
            got = self.load_bars(s)
            if got is None or not len(got[1]["dates"]):
                missing.append(s)
            else:
                loaded.append((s, got[0], got[1]))
        if not loaded:
            raise ResearchError("这个股票池还没有存下任何日线，先在数据仓里下载")
        dates = np.unique(np.concatenate([a["dates"] for _, _, a in loaded]))
        t, n = len(dates), len(loaded)
        mats = {k: np.full((t, n), np.nan) for k in ("open", "high", "low", "close", "volume", "factor")}
        flags = {k: np.zeros((t, n), dtype=bool) for k in ("up_open", "dn_open", "up_close", "dn_close")}
        lots = np.ones(n, dtype=int)
        for j, (s, meta, a) in enumerate(loaded):
            pos = np.searchsorted(dates, a["dates"])
            f = a["factor"]
            for k in ("open", "high", "low", "close"):
                mats[k][pos, j] = a[k] * f
            mats["volume"][pos, j] = a["volume"]
            mats["factor"][pos, j] = f
            sym = parse_symbol(s)
            uo, do, uc, dc = limit_flags(sym, a["open"], a["close"], f, a["dates"])
            flags["up_open"][pos, j], flags["dn_open"][pos, j] = uo, do
            flags["up_close"][pos, j], flags["dn_close"][pos, j] = uc, dc
            lots[j] = int(meta.get("lot") or 0) or (100 if sym.market in ("CN", "HK") else 1)
        notes = []
        if missing:
            notes.append(f"{len(members)} 只里 {len(missing)} 只没有存下日线，不在计算里：" + "、".join(missing[:8]) +
                         ("…" if len(missing) > 8 else ""))
        if pool.get("market") == "HK" and any(not (pool.get("lots") or {}).get(s) for s, _, _ in loaded):
            notes.append("有的港股没取到每手股数，按 100 股算")
        member = None
        symbols = [s for s, _, _ in loaded]
        if pool.get("kind") == "history":
            hist = self.history_of(pool["id"])
            if hist is None:
                raise ResearchError("这个股票池的历史成分股没有存下来，先在数据仓里下载")
            member, more, usable = history_member(hist, dates, symbols, np.isfinite(mats["close"]))
            notes += more
            if usable < 1:
                raise ResearchError(f"历史成分股只查到 {hist.checked_to}，存下的日线都在那以后。在数据仓里再点一次下载会接着取名单")
            if usable < t:                    # 名单过期以后的日子不进面板：谁也不会拿着旧持仓接着往后算
                dates, member = dates[:usable], member[:usable]
                mats = {k: v[:usable] for k, v in mats.items()}
                flags = {k: v[:usable] for k, v in flags.items()}
        else:
            notes.append(survivor_note(pool.get("kind")))
        names = pool.get("names") or {}
        return Panel(pool["id"], pool["market"], symbols, [names.get(s, "") for s in symbols],
                     lots, dates, mats["open"], mats["high"], mats["low"], mats["close"], mats["volume"], mats["factor"],
                     flags["up_open"], flags["dn_open"], flags["up_close"], flags["dn_close"], notes, version, member)

    # ---- 导出 ----
    def export_symbol_csv(self, symbol: str) -> str:
        got = self.load_bars(symbol)
        if got is None:
            raise ResearchError("这只股票没有存下日线")
        meta, a = got
        lines = ["# " + f"{symbol}，来源：{meta.get('source')}；复权价 = 原价 × 复权因子（最后一天的因子是 1），成交量单位：股",
                 "date,open,high,low,close,volume,factor,adj_open,adj_high,adj_low,adj_close"]
        for i in range(len(a["dates"])):
            f = a["factor"][i]
            row = [day_str(a["dates"][i])] + [f"{a[k][i]:.4f}" for k in ("open", "high", "low", "close")]
            row += [f"{a['volume'][i]:.0f}", f"{f:.8f}"] + [f"{a[k][i] * f:.4f}" for k in ("open", "high", "low", "close")]
            lines.append(",".join(row))
        return "\n".join(lines) + "\n"

    def export_panel_csv(self, pool_id: str, field_name: str = "close") -> str:
        if field_name not in ("open", "high", "low", "close", "volume", "raw_close", "amount", "factor", "member"):
            raise ResearchError("能导出的字段：open high low close volume raw_close amount factor"
                                "（按当时的成分股的池还有 member：那天在不在名单里，1 / 0）")
        p = self.panel(pool_id)
        m = p.field(field_name)
        head = "date," + ",".join(p.symbols)
        lines = [f"# 股票池 {p.pool}，字段 {field_name}（open/high/low/close 是复权价），空格表示那天没有行情", head]
        if field_name == "member":
            lines[0] = f"# 股票池 {p.pool}，字段 member：那天在不在名单里（1 在，0 不在）；名单的来源和查到哪天见这个池的说明"
        for i in range(len(p.dates)):
            lines.append(day_str(p.dates[i]) + "," + ",".join("" if not np.isfinite(v) else f"{v:.6g}" for v in m[i]))
        return "\n".join(lines) + "\n"
