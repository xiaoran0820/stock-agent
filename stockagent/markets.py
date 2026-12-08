"""市场与代码规则：代码解析、交易规则（费用/手数/T+1/涨跌停）、交易时段。

统一代码格式（后缀式）：
    600519.SH  000001.SZ  920819.BJ  00700.HK  AAPL.US  BRK.B.US
指数：000300.SH  399001.SZ  HSI.HK  DJI.US
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time as dtime
from zoneinfo import ZoneInfo

CN_TZ = ZoneInfo("Asia/Shanghai")
HK_TZ = ZoneInfo("Asia/Hong_Kong")
US_TZ = ZoneInfo("America/New_York")

MARKET_NAMES = {"CN": "A股", "HK": "港股", "US": "美股"}
MARKET_TZ = {"CN": CN_TZ, "HK": HK_TZ, "US": US_TZ}
CURRENCY = {"CN": "CNY", "HK": "HKD", "US": "USD"}

_US_INDEX_CODES = {"DJI", "IXIC", "INX", "NDX", "SPX"}
# 腾讯美股代码里的交易所后缀（AAPL.OQ / BABA.N / SPY.AM / TCEHY.PS）
_TENCENT_US_SUFFIX = {"OQ", "N", "AM", "PS"}


class SymbolError(ValueError):
    """无法识别的股票代码。"""


@dataclass(frozen=True)
class Symbol:
    code: str       # 600519 / 00700 / AAPL / BRK.B / HSI
    exchange: str   # SH SZ BJ HK US

    @property
    def market(self) -> str:
        return "CN" if self.exchange in ("SH", "SZ", "BJ") else self.exchange

    @property
    def canonical(self) -> str:
        return f"{self.code}.{self.exchange}"

    @property
    def tencent(self) -> str:
        """腾讯行情代码（美股不带交易所后缀，K 线接口需另行解析）。"""
        if self.market == "CN":
            return f"{self.exchange.lower()}{self.code}"
        if self.market == "HK":
            return f"hk{self.code}"
        return f"us{self.code}"

    @property
    def kind(self) -> str:
        """stock / etf / index"""
        c = self.code
        if self.market == "CN":
            if (self.exchange == "SH" and c.startswith("000")) or \
               (self.exchange == "SZ" and c.startswith("399")) or \
               (self.exchange == "BJ" and c.startswith("899")):
                return "index"
            if (self.exchange == "SH" and c[0] == "5") or (self.exchange == "SZ" and c[0] == "1"):
                return "etf"
            return "stock"
        if self.market == "HK":
            return "stock" if c.isdigit() else "index"
        return "index" if c in _US_INDEX_CODES else "stock"

    def __str__(self) -> str:  # pragma: no cover - 便于日志
        return self.canonical


def _cn_exchange(code: str) -> str:
    """按代码段推断 A 股交易所（纯 6 位数字时使用）。"""
    if code.startswith("92") or code[0] in "48":
        return "BJ"
    if code.startswith("399") or code[0] in "0123":
        return "SZ"
    if code.startswith("899"):
        return "BJ"
    if code[0] in "569":
        return "SH"
    raise SymbolError(f"无法判断 {code} 属于哪个交易所")


_RE_CN_PREFIX = re.compile(r"^(SH|SZ|BJ)(\d{6})$")
_RE_CN_SUFFIX = re.compile(r"^(\d{6})\.(SH|SS|SZ|BJ)$")
_RE_HK_PREFIX = re.compile(r"^HK(\d{1,5}|[A-Z]{2,8})$")
# "HK" 后面跟字母的写法只认这几个恒生系列指数（恒生指数、国企指数、红筹指数、恒生科技指数）：
# HKIT（纳斯达克）、HKXCY 这类不带后缀的美股代码也是 HK 开头。别的港股指数用 XXX.HK 的写法。
_HK_PREFIX_INDEXES = {"HSI", "HSCEI", "HSCCI", "HSTECH"}
_RE_HK_SUFFIX = re.compile(r"^(\d{1,5}|[A-Z]{2,8})\.HK$")
_RE_US_TICKER = re.compile(r"^[A-Z][A-Z0-9]{0,6}([.\-][A-Z]{1,2})?$")


def parse_symbol(text: str) -> Symbol:
    """把各种常见写法解析成统一代码。

    支持：600519 / sh600519 / 600519.SH / 00700 / 700.HK / hk00700 /
    AAPL / AAPL.US / usAAPL / AAPL.OQ / BRK.B。中文名称请先用搜索接口。
    """
    raw = (text or "").strip()
    if not raw:
        raise SymbolError("股票代码为空")
    if len(raw) > 20:
        raise SymbolError(f"无法识别的代码：{raw[:20]}…")
    # 腾讯风格美股前缀：小写 us + 大写代码（区分 USB 这类真实代码）
    if re.match(r"^us\.?[A-Z]", raw):
        body = raw[2:].lstrip(".")
        return _us_symbol(body)
    s = raw.upper().replace(" ", "")

    m = _RE_CN_PREFIX.match(s)
    if m:
        return Symbol(m.group(2), m.group(1))
    m = _RE_CN_SUFFIX.match(s)
    if m:
        return Symbol(m.group(1), "SH" if m.group(2) == "SS" else m.group(2))
    m = _RE_HK_SUFFIX.match(s)
    if not m:
        m = _RE_HK_PREFIX.match(s)
        if m and not m.group(1).isdigit() and m.group(1) not in _HK_PREFIX_INDEXES:
            m = None                                   # 交给美股
    if m:
        body = m.group(1)
        return Symbol(body.zfill(5) if body.isdigit() else body, "HK")
    if s.endswith(".US"):
        return _us_symbol(s[:-3])
    if s.isdigit():
        if len(s) == 6:
            return Symbol(s, _cn_exchange(s))
        if len(s) <= 5:
            return Symbol(s.zfill(5), "HK")
        raise SymbolError(f"无法识别的代码：{raw}")
    return _us_symbol(s)


def _us_symbol(body: str) -> Symbol:
    body = body.upper().lstrip(".")
    parts = body.split(".")
    # AAPL.OQ / BRK.B.N -> 去掉腾讯的交易所后缀；BRK.B 的 .B 是股份类别，保留
    if len(parts) >= 2 and parts[-1] in _TENCENT_US_SUFFIX:
        body = ".".join(parts[:-1])
    if not _RE_US_TICKER.match(body):
        raise SymbolError(f"无法识别的代码：{body}（中文名称请先搜索）")
    return Symbol(body, "US")


def from_tencent(code: str) -> Symbol:
    """腾讯代码（sh600519 / hk00700 / usAAPL.OQ）转统一代码。"""
    c = code.strip()
    low = c[:2].lower()
    if low in ("sh", "sz", "bj") and c[2:].isdigit():
        return Symbol(c[2:], low.upper())
    if low == "hk":
        body = c[2:].upper()
        return Symbol(body.zfill(5) if body.isdigit() else body, "HK")
    if low == "us":
        return _us_symbol(c[2:])
    raise SymbolError(f"无法识别的腾讯代码：{code}")


# ---------------------------------------------------------------- 涨跌停 ----

CHINEXT_REFORM = date(2020, 8, 24)    # 创业板注册制改革：创业板股票和跟踪创业板指数的基金从这天起 ±20%


def price_limit_pct(sym: Symbol, d: date, etf_today_pct: float | None = None) -> float | None:
    """A 股涨跌幅限制比例；不适用返回 None。

    没有识别 ST 和新股上市头几天（不设涨跌幅）。主板 ST 在 2026-07-06 以前是 5%，
    这天起和普通股票一样是 10%；所以只有更早的 ST 会被当成 10%。

    ETF 光看代码分不全：深交所 159 开头的里，跟踪创业板、科创创业指数的是 20%，沪深 300、芯片、纳指这些是 10%
    （2026-12-03 行情里核对过）。所以 ETF 以行情里今天的幅度为准（etf_today_pct = 涨停价 ÷ 昨收 − 1，
    data.service 取了传进来）：超过 15% 的从创业板改革那天起按 20%、之前 10%，其余按 10%。没取到行情时按代码：
    上交所 588 / 589 开头的是科创板 ETF，20%（2026-12-03 行情里这一段 153 只全是 ±20%），其余 10%。
    """
    if sym.market != "CN" or sym.kind == "index":
        return None
    c = sym.code
    if sym.exchange == "BJ":
        return 0.30
    if sym.kind == "etf" and etf_today_pct is not None:
        return 0.20 if etf_today_pct > 0.15 and d >= CHINEXT_REFORM else 0.10
    if c.startswith(("688", "689")):
        return 0.20
    if sym.exchange == "SH" and c.startswith(("588", "589")):
        return 0.20
    if c.startswith(("300", "301")):
        return 0.20 if d >= CHINEXT_REFORM else 0.10
    return 0.10


def round_price(x: float, digits: int = 2) -> float:
    """四舍五入到分（交易所计算涨跌停价的方式）。"""
    k = 10 ** digits
    return math.floor(x * k + 0.5 + 1e-9) / k


# -------------------------------------------------------------- 交易规则 ----

@dataclass(frozen=True)
class TradingRules:
    market: str
    currency: str
    lot_size: int                 # 每手股数（买入须为整数手）
    t_plus_1: bool                # 当日买入次日才能卖
    commission_rate: float        # 佣金比例（双向）
    min_commission: float         # 每笔最低佣金
    commission_per_share: float   # 按股计佣（美股常见）
    stamp_duty_buy: float
    stamp_duty_sell: float
    other_fee_rate: float         # 过户费、交易征费等（双向）
    periods_per_year: int         # 年化用的交易日数
    has_price_limit: bool

    def describe(self) -> str:
        parts = [f"{self.lot_size}股/手", "T+1" if self.t_plus_1 else "T+0"]
        if self.commission_rate:
            parts.append(f"佣金{self.commission_rate * 1e4:g}‱(最低{self.min_commission:g})")
        if self.commission_per_share:
            parts.append(f"佣金{self.commission_per_share:g}/股(最低{self.min_commission:g})")
        if self.stamp_duty_sell or self.stamp_duty_buy:
            if self.stamp_duty_buy == self.stamp_duty_sell:
                parts.append(f"印花税双向{self.stamp_duty_sell * 100:g}%")
            else:
                parts.append(f"印花税卖出{self.stamp_duty_sell * 100:g}%")
        if self.other_fee_rate:
            parts.append(f"其他规费{self.other_fee_rate * 1e4:g}‱")
        if self.has_price_limit:
            parts.append("涨跌停无法成交")
        return "，".join(parts)


def default_rules(sym: Symbol, lot_size: int | None = None) -> TradingRules:
    """各市场默认交易规则（按当前规则回溯全部历史；可在回测参数里覆盖）。"""
    if sym.market == "CN":
        is_etf = sym.kind == "etf"
        return TradingRules(
            market="CN", currency="CNY", lot_size=lot_size or 100, t_plus_1=True,
            commission_rate=0.00025, min_commission=5.0, commission_per_share=0.0,
            stamp_duty_buy=0.0, stamp_duty_sell=0.0 if is_etf else 0.0005,
            other_fee_rate=0.0 if is_etf else 0.00001,
            periods_per_year=244, has_price_limit=True,
        )
    if sym.market == "HK":
        return TradingRules(
            market="HK", currency="HKD", lot_size=lot_size or 100, t_plus_1=False,
            commission_rate=0.0003, min_commission=3.0, commission_per_share=0.0,
            stamp_duty_buy=0.001, stamp_duty_sell=0.001, other_fee_rate=0.000105,
            periods_per_year=246, has_price_limit=False,
        )
    return TradingRules(
        market="US", currency="USD", lot_size=lot_size or 1, t_plus_1=False,
        commission_rate=0.0, min_commission=1.0, commission_per_share=0.005,
        stamp_duty_buy=0.0, stamp_duty_sell=0.0, other_fee_rate=0.0,
        periods_per_year=252, has_price_limit=False,
    )


# -------------------------------------------------------------- 交易时段 ----

_SESSIONS = {
    "CN": [(dtime(9, 30), dtime(11, 30)), (dtime(13, 0), dtime(15, 0))],
    "HK": [(dtime(9, 30), dtime(12, 0)), (dtime(13, 0), dtime(16, 0))],
    "US": [(dtime(9, 30), dtime(16, 0))],
}


def trading_sessions(market: str) -> list[tuple[dtime, dtime]]:
    """当地时间的连续交易时段（不含集合竞价、盘后交易）。2026-12-08 起分钟 K 线用。"""
    return list(_SESSIONS[market])


def market_status(market: str, now: datetime | None = None) -> dict:
    """按当地时间粗略判断交易状态（不识别节假日，以行情时间戳为准）。"""
    tz = MARKET_TZ[market]
    local = (now or datetime.now(tz)).astimezone(tz)
    t = local.time()
    sessions = _SESSIONS[market]
    if local.weekday() >= 5:
        phase, is_open = "周末休市", False
    elif t < sessions[0][0]:
        phase, is_open = "未开盘", False
    elif t >= sessions[-1][1]:
        phase, is_open = "已收盘", False
    elif any(a <= t < b for a, b in sessions):
        phase, is_open = "交易中", True
    else:
        phase, is_open = "午间休市", False
    return {
        "market": market,
        "name": MARKET_NAMES[market],
        "is_open": is_open,
        "phase": phase,
        "local_time": local.strftime("%Y-%m-%d %H:%M"),
        "timezone": str(tz),
    }


# 收盘以后，今天这根日 K 要到几点才算定下来（当地时间）。2026-12-03 查过的依据：
# - A 股：14:57~15:00 收盘集合竞价，收盘价 15:00 就定了；但 2026-07-06 起全部 A 股和沪深 ETF 都有 15:05~15:30 的
#   盘后固定价格交易（按收盘价成交，成交量、成交额会加进当天），等它结束，再留 5 分钟给数据源。
# - 港股：16:00 起是收市竞价，16:08~16:10 之间随机收市，收盘价这时才定；再留 10 分钟。
# - 美股：16:00 收盘竞价定出收盘价；没查到数据源什么时候更新完，留 20 分钟。
# 不识别节假日（那天没有当天这根，无所谓）；港股半日市 12:10 就收市了，这里也按 16:20 算，只是多等一会儿。
DAY_BAR_FINAL = {"CN": dtime(15, 35), "HK": dtime(16, 20), "US": dtime(16, 20)}


def day_bar_final(market: str, now: datetime | None = None) -> bool:
    """当地今天这根日 K 是不是已经定下来了（收盘后再过一段，见 DAY_BAR_FINAL）。周末没有当天这根，返回 False。"""
    tz = MARKET_TZ[market]
    local = (now or datetime.now(tz)).astimezone(tz)
    return local.weekday() < 5 and local.time() >= DAY_BAR_FINAL[market]


def day_bar_pending(market: str, now: datetime | None = None) -> bool:
    """今天的数还没定下来：开盘以后、DAY_BAR_FINAL 之前，含午休（午休时拿到的是上午的数，下午还会变）。
    开盘前、周末拿到的是上一个交易日定下来的数，返回 False。选股结果"还会变"的提示用它；
    缓存时间看的是"此刻是不是正在变"（prices_moving），午休时不变，两件事不一样。"""
    tz = MARKET_TZ[market]
    local = (now or datetime.now(tz)).astimezone(tz)
    return local.weekday() < 5 and _SESSIONS[market][0][0] <= local.time() < DAY_BAR_FINAL[market]


def prices_moving(market: str, now: datetime | None = None) -> bool:
    """数据还在变：交易时段，或者已经收盘、但今天的收盘价和成交量还没定下来（收市竞价、盘后交易、数据源更新）。"""
    st = market_status(market, now)
    return st["is_open"] or (st["phase"] == "已收盘" and not day_bar_final(market, now))


def any_market_open(markets: set[str] | None = None, now: datetime | None = None) -> bool:
    return any(market_status(m, now)["is_open"] for m in (markets or set(MARKET_TZ)))


def seconds_to_next_session(market: str, now: datetime | None = None) -> float | None:
    """休市时距离今天下一段交易开始还有多少秒；今天不再开盘（已收盘、周末）或正在交易时返回 None。不识别节假日。"""
    tz = MARKET_TZ[market]
    local = (now or datetime.now(tz)).astimezone(tz)
    if local.weekday() >= 5:
        return None
    for start, end in _SESSIONS[market]:
        begin = local.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
        if local < begin:
            return (begin - local).total_seconds()
        if local.time() < end:
            return None
    return None
