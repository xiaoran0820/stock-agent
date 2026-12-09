"""贵金属现货（不要密钥）：黄金 XAU/USD、白银 XAG/USD。历史 K 线来自 Dukascopy 的公开数据文件，实时买卖价来自 Swissquote。

两处的格式照 TalyxTerminal（Apache-2.0）precious 数据源写明的说法，代码是自己写的：
- Dukascopy：`datafeed.dukascopy.com/datafeed/{XAUUSD}/{年}/{月-1，两位}/{日，两位}/BID_candles_min_1.bi5`（还有 ASK_…），
  一天一个文件；日线是 `{XAUUSD}/{年}/BID_candles_day_1.bi5`，一年一个文件。文件是 LZMA 压缩的，里面每 24 字节一条，
  大端 `>5If`：离文件起点的秒数、开、收、低、高（整数点，除以 1000 是价格）、成交量。买价、卖价各一份，取中间价；
  周末（纽约时间周五 17:00 到周日 17:00）成交量为 0 的填充行去掉。当天的分钟文件要过了那天（UTC）才有，所以不去取。
- Swissquote：`forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD`，回几个平台各几档点差的买卖价，
  先取 prime，没有再取 standard，都没有取第一个有效的。

2026-12-09：Swissquote 从这台电脑取到过真实的报价（样例在 tests/market2_samples/）；Dukascopy 的主机从这台电脑先是连不上
（TCP 不通），早上 8 点多再试回 HTTP 503，没取到过真实文件，分钟和日线文件的解码只用照格式造的数据测过。页面上照实写。
"""

from __future__ import annotations

import lzma
import struct
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .base import Config, Provider, ProviderError, Quote, UpstreamError, check_range, make_bars

_RECORD = struct.Struct(">5If")
_NY = ZoneInfo("America/New_York")
METALS = {"XAUUSD": ("XAU", "USD", "黄金现货"), "XAGUSD": ("XAG", "USD", "白银现货")}
POINT_SCALE = 1000.0
_MAX_DAYS = {"1m": 3, "5m": 5, "15m": 7, "1h": 10}          # 分钟级一次最多取几天（每天两个文件）
_MAX_YEARS = 3
_STEP = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}
_CACHE_SIZE = 64


def metal_code(text: str) -> str:
    t = (text or "").strip().upper().replace("/", "").replace("=X", "")
    if t in ("XAU", "GOLD", "黄金"):
        t = "XAUUSD"
    elif t in ("XAG", "SILVER", "白银"):
        t = "XAGUSD"
    if t not in METALS:
        raise ProviderError("贵金属现货只有 XAUUSD（黄金）和 XAGUSD（白银）")
    return t


def decode_bi5(body: bytes, base_ts: int) -> dict[int, tuple[float, float, float, float, float]]:
    """一个 .bi5 蜡烛文件 → {开始时间（unix 秒）: (开, 高, 低, 收, 量)}。空文件（周末、假日）返回空。"""
    if not body:
        return {}
    try:
        raw = lzma.decompress(body)
    except lzma.LZMAError:
        raise UpstreamError("Dukascopy 的数据文件解不开（不是 LZMA 格式）") from None
    out = {}
    usable = len(raw) - len(raw) % _RECORD.size
    for off in range(0, usable, _RECORD.size):
        sec, o, c, lo, h, vol = _RECORD.unpack_from(raw, off)
        out[base_ts + int(sec)] = (o / POINT_SCALE, h / POINT_SCALE, lo / POINT_SCALE, c / POINT_SCALE, float(vol))
    return out


def fx_weekend(ts: int) -> bool:
    """外汇周末休市：纽约时间周五 17:00 到周日 17:00。"""
    t = datetime.fromtimestamp(ts, timezone.utc).astimezone(_NY)
    return t.weekday() == 5 or (t.weekday() == 4 and t.hour >= 17) or (t.weekday() == 6 and t.hour < 17)


def mid_rows(bid: dict, ask: dict) -> list[list]:
    """买价、卖价两份蜡烛 → 中间价的 [ts, 开, 高, 低, 收, 量]；只有一边的用那一边。"""
    rows = []
    for ts in sorted(set(bid) | set(ask)):
        b, a = bid.get(ts), ask.get(ts)
        if b and a:
            o, h, lo, c = ((b[i] + a[i]) / 2 for i in range(4))
            v = b[4] + a[4]
        else:
            o, h, lo, c, v = b or a
        if v <= 0 and fx_weekend(ts):
            continue
        o, h, lo, c = (round(x, 4) for x in (o, h, lo, c))
        rows.append([ts, o, max(h, o, c), min(lo, o, c), c, round(v, 4)])
    return rows


def aggregate(rows: list[list], step: int) -> list[list]:
    """1 分钟 → 更长的周期（按 UTC 对齐；外汇是连续交易的，不用管时段）。"""
    out: dict[int, list] = {}
    for ts, o, h, lo, c, v in rows:
        key = ts - ts % step
        bar = out.get(key)
        if bar is None:
            out[key] = [key, o, h, lo, c, v]
        else:
            bar[2] = max(bar[2], h)
            bar[3] = min(bar[3], lo)
            bar[4] = c
            bar[5] = round(bar[5] + v, 4)
    return [out[k] for k in sorted(out)]


def best_bbo(payload) -> dict | None:
    """Swissquote 的报价 → {bid, ask, mid, ts（秒）, profile}；先 prime，再 standard，再别的。"""
    if not isinstance(payload, list):
        return None
    best, rank = None, 9
    for entry in payload:
        if not isinstance(entry, dict) or not isinstance(entry.get("spreadProfilePrices"), list):
            continue
        for item in entry["spreadProfilePrices"]:
            if not isinstance(item, dict):
                continue
            try:
                bid, ask = float(item.get("bid")), float(item.get("ask"))
            except (TypeError, ValueError):
                continue
            if bid <= 0 or ask <= 0 or ask < bid:
                continue
            profile = str(item.get("spreadProfile") or "").lower()
            r = 0 if profile == "prime" else 1 if profile == "standard" else 2
            if r < rank:
                ts = entry.get("ts")
                best, rank = {"bid": bid, "ask": ask, "mid": round((bid + ask) / 2, 4),
                              "ts": int(ts) / 1000 if isinstance(ts, (int, float)) else None, "profile": profile}, r
    return best


class PreciousSpot(Provider):
    id = "precious"
    name = "贵金属现货"
    vendor = "Dukascopy（历史）+ Swissquote（报价）"
    kind = "public"
    markets = ("METAL",)
    provides = ("黄金、白银现货（XAU/USD、XAG/USD）的实时买卖价（Swissquote）",
                "历史 K 线：1、5、15 分钟，1 小时，日线（Dukascopy，买卖价的中间价）")
    intervals = ("1m", "5m", "15m", "1h", "1d")
    quotes = True
    dukascopy = "https://datafeed.dukascopy.com/datafeed"
    swissquote = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument"
    hosts = ("datafeed.dukascopy.com", "forex-data-feed.swissquote.com")
    docs = "两家都没有给这种用法的正式文档；格式照 TalyxTerminal（Apache-2.0）precious 数据源的说明"
    verified = ("Swissquote：2026-12-09 从这台电脑取到过真实报价；"
                "Dukascopy：2026-12-09 从这台电脑先是连不上、后来回 HTTP 503，没取到过真实文件，"
                "K 线文件的解码只用照格式造的数据测过")
    uses = ("看板全球页的「贵金属现货」一组", "数据源页「试一下」取 K 线和报价", "助手的「从登记的数据源取 K 线 / 查报价」两个工具")
    limits = ("Dukascopy 的分钟数据按 UTC 一天一个文件，当天的要过了那天才有，最新的价格看 Swissquote；"
              "分钟级一次最多取 3~10 天，日线一次最多 3 年；Swissquote 的报价没有昨收，涨跌要看日线；"
              "两家都是外汇平台的报价，不是交易所的成交价")
    min_interval = 0.3
    code_help = "XAUUSD（黄金）或 XAGUSD（白银）"
    fields = ()

    def __init__(self):
        super().__init__()
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self._cache_lock = threading.Lock()

    def label_for(self, host: str) -> str:
        return "Dukascopy" if "dukascopy" in host else "Swissquote" if "swissquote" in host else self.name

    # ------------------------------------------------------------ Dukascopy ----
    def _file(self, cfg: Config, url: str, keep: bool) -> bytes:
        with self._cache_lock:
            if url in self._cache:
                self._cache.move_to_end(url)
                return self._cache[url]
        resp = self.request(cfg, "GET", url, accept=(404,), timeout=20)
        body = b"" if resp.status_code == 404 else resp.content
        if keep:                                   # 过去的日子不会再变，留着；今年的日线文件还会更新，不留
            with self._cache_lock:
                self._cache[url] = body
                while len(self._cache) > _CACHE_SIZE:
                    self._cache.popitem(last=False)
        return body

    def _day_minutes(self, cfg: Config, code: str, day: datetime) -> list[list]:
        path = f"{self.dukascopy}/{code}/{day.year:04d}/{day.month - 1:02d}/{day.day:02d}"
        base = int(day.timestamp())
        bid = decode_bi5(self._file(cfg, f"{path}/BID_candles_min_1.bi5", True), base)
        ask = decode_bi5(self._file(cfg, f"{path}/ASK_candles_min_1.bi5", True), base)
        return mid_rows(bid, ask)

    def _year_days(self, cfg: Config, code: str, year: int) -> list[list]:
        base = int(datetime(year, 1, 1, tzinfo=timezone.utc).timestamp())
        keep = year < datetime.now(timezone.utc).year
        bid = decode_bi5(self._file(cfg, f"{self.dukascopy}/{code}/{year:04d}/BID_candles_day_1.bi5", keep), base)
        ask = decode_bi5(self._file(cfg, f"{self.dukascopy}/{code}/{year:04d}/ASK_candles_day_1.bi5", keep), base)
        return mid_rows(bid, ask)

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        code = metal_code(symbol)
        notes = ["价格是 Dukascopy 买价和卖价的中间价，时间是 UTC"]
        now = datetime.now(timezone.utc)
        if interval == "1d":
            start, end = check_range(self, interval, start, end, {"1d": _MAX_YEARS * 366})
            years = range(datetime.fromtimestamp(start, timezone.utc).year,
                          datetime.fromtimestamp(end - 1, timezone.utc).year + 1)
            rows = []
            for y in years:
                rows += self._year_days(cfg, code, y)
            rows = [r for r in rows if start <= r[0] < end]
            notes.append("日线按 UTC 日切（不是纽约 17:00）")
            if rows and end >= int(now.timestamp()) - 86400 and int(now.timestamp()) - rows[-1][0] > 3 * 86400:
                last = datetime.fromtimestamp(rows[-1][0], timezone.utc).strftime("%Y-%m-%d")
                notes.append(f"Dukascopy 今年的日线文件只更新到 {last}，更近的几天看 1 小时或分钟 K 线")
            return make_bars(self, code, code, interval, rows, adjust="none", notes=notes)
        start, end = check_range(self, interval, start, end, {interval: _MAX_DAYS[interval]})
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        day = datetime.fromtimestamp(start, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        last_day = datetime.fromtimestamp(end - 1, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = []
        while day <= last_day:
            if day >= today:
                notes.append("今天（UTC）的分钟数据 Dukascopy 要过了今天才有，最新的价格看报价")
                break
            if day.weekday() != 5:                 # 周六整天休市，不去取
                rows += self._day_minutes(cfg, code, day)
            day += timedelta(days=1)
        rows = [r for r in rows if start <= r[0] < end]
        if interval != "1m":
            rows = aggregate(rows, _STEP[interval])
        return make_bars(self, code, code, interval, rows, adjust="none", notes=notes)

    # ------------------------------------------------------------ Swissquote ----
    def _bbo(self, cfg: Config, code: str) -> dict:
        base, quote, _name = METALS[code]
        resp = self.request(cfg, "GET", f"{self.swissquote}/{base}/{quote}", timeout=10)
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        bbo = best_bbo(payload)
        if bbo is None:
            raise self.upstream(f"Swissquote 没给 {base}/{quote} 的报价")
        return bbo

    def quote(self, cfg: Config, symbols: list[str]) -> list[dict]:
        out = []
        for text in symbols:
            code = metal_code(text)
            try:
                bbo = self._bbo(cfg, code)
            except ProviderError as exc:
                out.append({"symbol": text, "code": code, "price": None, "error": str(exc)})
                continue
            out.append(Quote(symbol=text, code=code, price=bbo["mid"], time=bbo["ts"], currency="USD",
                             name=METALS[code][2],
                             extra={"bid": bbo["bid"], "ask": bbo["ask"], "spread_profile": bbo["profile"],
                                    "source_detail": "Swissquote"}).view())
        return out

    def test(self, cfg: Config) -> dict:
        parts = []
        try:
            t0 = time.monotonic()
            bbo = self._bbo(cfg, "XAUUSD")
            parts.append({"name": "Swissquote 报价", "ok": True,
                          "message": f"黄金 买 {bbo['bid']:.2f} / 卖 {bbo['ask']:.2f}，用了 {int((time.monotonic() - t0) * 1000)} 毫秒"})
        except ProviderError as exc:
            parts.append({"name": "Swissquote 报价", "ok": False, "message": str(exc)})
        try:
            day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
            while day.weekday() >= 5:              # 找上一个工作日（周末的文件是空的）
                day -= timedelta(days=1)
            t0 = time.monotonic()
            path = f"{self.dukascopy}/XAUUSD/{day.year:04d}/{day.month - 1:02d}/{day.day:02d}/BID_candles_min_1.bi5"
            rows = decode_bi5(self._file(cfg, path, True), int(day.timestamp()))
            if not rows:
                raise ProviderError(f"Dukascopy 没有 {day:%Y-%m-%d} 的分钟数据")
            parts.append({"name": "Dukascopy 历史", "ok": True,
                          "message": f"{day:%Y-%m-%d} 的黄金分钟数据 {len(rows)} 根，用了 {int((time.monotonic() - t0) * 1000)} 毫秒"})
        except ProviderError as exc:
            parts.append({"name": "Dukascopy 历史", "ok": False, "message": str(exc)})
        ok = [p for p in parts if p["ok"]]
        message = "；".join(f"{p['name']}：{p['message']}" for p in parts)
        if len(ok) == len(parts):
            return {"ok": True, "message": "能用。" + message, "parts": parts}
        if ok:
            return {"ok": False, "partial": True, "message": "部分能用。" + message, "parts": parts}
        raise ProviderError("都没取到。" + message)
