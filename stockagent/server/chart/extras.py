"""图表的其余功能：对比叠加、导出、图上的标记、按条件扫一遍、盘口、选定区间的成交量分布。"""

from __future__ import annotations

import bisect
import csv
import importlib
import io
import json
import math
import threading
import time
from datetime import date, datetime, timedelta

import pandas as pd

from ...data import crypto, http
from ...data import service as ds
from ...data import tencent
from ...data.http import DataError
from ...markets import SymbolError
from ..quant import signals as signals_mod
from ..quant import strategies as strat
from . import alerts as al
from . import bars as bars_mod
from . import cnday
from . import derivs as derivs_mod
from . import library as lib
from . import series as series_mod
from .library import ChartError

MAX_COMPARE = 5
SCAN_MAX = 30                # 一次最多扫几只（A 股逐只取复权日 K，一天一次，见 alerts.Feed）
SCAN_PY_SECONDS = 60         # 条件里有 Python 指标时，一次扫描里合起来最多跑多少秒（每只一次，每次最多 alerts.PY_TIMEOUT 秒）
EXPORT_FORMATS = ("csv", "json", "parquet")
PARQUET_NOTE = ("Parquet 要 pyarrow：软件不带它（安装包里不加），本机的 Python 装了就能导；在「运行环境 → 装包」里装的也行，"
                "那样转换在运行环境的工作进程里做，要先打开运行 Python。")
PARQUET_MEDIA = "application/vnd.apache.parquet"
# 运行环境的工作进程里写 Parquet 的代码（本机的 Python 没有 pyarrow、运行环境里装了的时候用）。列的类型照 Talyx 的
# exports.py：数值列一律 float64（空值是 null）；日期这里是文字（和 CSV 一样，"2024-05-06" 或 "2024-05-06 10:30"）。
PARQUET_CODE = '''
import io
import pyarrow as pa
import pyarrow.parquet as pq
table = pa.table({name: pa.array(values, type=pa.string() if name == "date" else pa.float64())
                  for name, values in columns.items()})
table = table.replace_schema_metadata({str(k): str(v) for k, v in meta.items()})
buf = io.BytesIO()
pq.write_table(table, buf)
data = buf.getvalue()
'''


class ParquetMissing(ChartError):
    """导不了 Parquet：哪里都 import 不到 pyarrow。link 是页面上能一步过去的地方（装包、打开运行环境），没有就是 None。"""

    def __init__(self, text: str, link: str | None = None):
        super().__init__(text)
        self.link = link


def parquet_local(columns: dict, meta: dict) -> bytes | None:
    """本机的 Python（跑服务的这个）import 得到 pyarrow 就在这里写，import 不到返回 None。"""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        return None
    table = pa.table({name: pa.array(values, type=pa.string() if name == "date" else pa.float64())
                      for name, values in columns.items()})
    table = table.replace_schema_metadata({str(k): str(v) for k, v in meta.items()})
    buf = io.BytesIO()
    pq.write_table(table, buf)
    return buf.getvalue()
MARKER_KINDS = ("dividend", "note", "signal", "earnings", "lockup")


# ------------------------------------------------------------------ 对比 ----

def compare(req: dict, now: datetime | None = None) -> dict:
    """几只股票的收盘价对齐到主图的每根 K 线上（取那根时刻或以前最近的收盘），前端按涨跌幅画。"""
    main = bars_mod.load(req.get("symbol"), req.get("period") or "day", req.get("count"), req.get("adjust") or "qfq",
                         until=req.get("until"), now=now, with_name=False)
    others = req.get("symbols") or []
    if not isinstance(others, list) or len(others) > MAX_COMPARE:
        raise ChartError(f"最多叠加 {MAX_COMPARE} 只")
    shown = main.shown
    dates = shown["date"]
    out = {"symbol": main.sym.canonical, "t": bars_mod.chart_times(shown, main.period), "series": [], "errors": []}
    for s in others:
        try:
            b = bars_mod.load(s, main.period, max(10, min(bars_mod.MAX_COUNT[main.period], len(shown) + 50)),
                              req.get("adjust") or "qfq", until=req.get("until"), now=now)
        except (ChartError, DataError, SymbolError) as exc:
            out["errors"].append({"symbol": str(s)[:20], "error": str(exc)})
            continue
        other = b.shown[["date", "close"]].sort_values("date")
        merged = pd.merge_asof(pd.DataFrame({"date": dates}), other, on="date", direction="backward")
        out["series"].append({"symbol": b.sym.canonical, "name": b.name, "close": series_mod._clean(merged["close"], 4)})
    return out


# ------------------------------------------------------------------ 导出 ----

def export(req: dict, fmt: str, store=None, now: datetime | None = None, python=None,
           parquet=None, derivs=None) -> tuple[str, bytes, str]:
    """定下来的 K 线 + 指标列。返回 (文件名, 内容, 类型)。
    parquet：写 Parquet 的函数 (列, 说明) -> bytes（路由给，本机没有 pyarrow 时借运行环境）；不给就只试本机的。
    derivs：注册表的 read，衍生品指标（资金费率等）找行情模块取数用（derivs.py）。"""
    if fmt not in EXPORT_FORMATS:
        raise ChartError("只能导出 CSV、JSON 或 Parquet")
    b, df, entries = series_mod.frame_for(req, store, now)
    shown_from = min(b.shown_from, len(df))
    table = df.iloc[shown_from:].reset_index(drop=True)
    cols: dict[str, list] = {"date": bars_mod.frame_dates(table, b.period)}
    for k in ("open", "high", "low", "close", "volume"):
        cols[k] = series_mod._clean(table[k], 4 if k != "volume" else 0)
    ctx = {"period": b.period, "python": python, "derivs": derivs_mod.loader(b.sym, b.period, derivs, now),
           "cn": cnday.loader(b.sym, b.period, b.adjust)}
    if any(e["type"] == "builtin" and e["spec"].id in series_mod.ORDERFLOW_IDS for e in entries):
        _, ctx["orderflow"] = series_mod.orderflow_ctx(b, b.period, False, now, df, series_mod.recorded_of(req))
    for e in entries:
        res = series_mod.compute_indicator(e, df, shown_from, ctx)
        if res.get("error") or "outputs" not in res:
            continue
        for o in res["outputs"]:
            cols[f"{res['short']}_{o['label']}"] = o["values"]
    stamp = table["date"].iloc[-1].strftime("%Y%m%d") if len(table) else "empty"
    base = f"{b.sym.canonical}_{b.period}_{b.adjust}_{stamp}"
    if fmt == "parquet":
        meta = {"symbol": b.sym.canonical, "name": b.name, "period": b.period, "adjust": b.adjust,
                "note": "只含已经定下来的 K 线" + (f"；{b.note}" if b.note else "")}
        data = (parquet or parquet_local)(cols, meta)
        if data is None:
            raise ParquetMissing("本机的 Python 里没有 pyarrow，导不了 Parquet。" + PARQUET_NOTE)
        return base + ".parquet", data, PARQUET_MEDIA
    if fmt == "json":
        body = {"symbol": b.sym.canonical, "name": b.name, "period": b.period, "adjust": b.adjust,
                "note": "只含已经定下来的 K 线" + (f"；{b.note}" if b.note else ""), "columns": list(cols),
                "rows": [list(r) for r in zip(*cols.values())]}
        return base + ".json", json.dumps(body, ensure_ascii=False).encode(), "application/json"
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(list(cols))
    for row in zip(*cols.values()):
        w.writerow(["" if v is None else v for v in row])
    return base + ".csv", ("﻿" + buf.getvalue()).encode("utf-8"), "text/csv; charset=utf-8"


# ------------------------------------------------------------------ 标记 ----

_cache: dict[tuple, tuple[float, object]] = {}
_cache_lock = threading.Lock()


def _cached(key: tuple, ttl: float, fn):
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (time.time(), value)
        if len(_cache) > 300:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:100]:
                _cache.pop(k, None)
    return value


def _bar_of(day: str, dates: list[str]) -> str | None:
    """这一天落在哪根 K 线上（周线、月线：所在那一根；日线：当天或之后最近的交易日）。"""

    pos = bisect.bisect_left(dates, day[:10])
    return dates[pos] if pos < len(dates) else None


def markers(symbol: str, period: str, kinds: list[str], store=None, strategy: str | None = None,
            params: dict | None = None, count: int | None = None, adjust: str = "qfq", until: str | None = None,
            now: datetime | None = None) -> dict:
    kinds = [k for k in kinds if k in MARKER_KINDS] or ["dividend", "note"]
    b = bars_mod.load(symbol, period, count, adjust, until=until, now=now, with_name=False)
    shown = b.shown
    dates = [d[:10] for d in bars_mod.frame_dates(shown, period)]
    first, last = (dates[0], dates[-1]) if dates else ("", "")
    items: list[dict] = []
    notes: list[str] = []
    if "dividend" in kinds:
        for e in b.events:
            items.append({"kind": "dividend", "t": e["date"], "text": f"除权除息 {e['ex_date']}：{e['text']}"})
    if "note" in kinds and store is not None:
        for n in store.notes(b.sym.canonical):
            bar = _bar_of(n["t"], dates)
            if bar and first <= n["t"][:10] <= (until or "9999"):
                items.append({"kind": "note", "t": bar, "text": n["text"], "id": n["id"], "date": n["t"]})
    if "signal" in kinds:
        got = _signals(b, strategy, params)
        items += got["items"]
        notes += got["notes"]
    if "earnings" in kinds or "lockup" in kinds:
        got = _calendar(b, kinds, first, dates, now)
        items += got["items"]
        notes += got["notes"]
    items.sort(key=lambda x: x["t"])
    return {"symbol": b.sym.canonical, "period": period, "items": items, "notes": notes}


def _signals(b, strategy: str | None, params: dict | None) -> dict:
    """策略信号：和回测、信号页同一套规则（`quant/strategies.compute_target`），在定下来的日 K 上算，仓位变化的那天标出来。"""
    if b.period != "day":
        return {"items": [], "notes": ["策略信号只在日线上标（和信号页一样用定下来的日 K）"]}
    name = strategy or "ma_cross"
    if name in signals_mod.NO_SIGNAL:
        return {"items": [], "notes": [signals_mod.NO_SIGNAL[name]]}
    try:
        p = strat.normalize_params(name, params)
    except strat.StrategyError as exc:
        raise ChartError(str(exc)) from None
    warm = strat.warmup_bars(name, p)
    full = bars_mod.load(b.sym, "day", max(10, min(bars_mod.MAX_COUNT["day"], len(b.shown))), "qfq", warmup=warm,
                         until=None if b.next_date is None else b.shown["date"].iloc[-1].strftime("%Y-%m-%d"),
                         with_name=False)
    df = full.df.iloc[:-1] if full.forming else full.df
    df = df.reset_index(drop=True)
    if len(df) <= warm:
        return {"items": [], "notes": ["K 线不够算这个策略的预热，没有标信号"]}
    target = strat.compute_target(name, p, df, warm)
    items = []
    label = strat.describe(name, p)
    for i in range(max(warm, 1), len(df)):
        before, after = target[i - 1], target[i]
        if abs(after - before) < 1e-6:
            continue
        state = "持有" if after >= 1 - 1e-6 else "空仓" if after <= 1e-6 else f"部分持有（{after:.0%}）"
        items.append({"kind": "signal", "t": df["date"].iloc[i].strftime("%Y-%m-%d"),
                      "dir": 1 if after > before else -1, "text": f"按规则转为{state}（{label}）"})
    return {"items": items, "notes": [signals_mod.DISCLAIMER, signals_mod.SIGNAL_DAY_NOTE]}


def _calendar(b, kinds: list[str], first: str, dates: list[str], now: datetime | None) -> dict:
    """财报日、解禁日：A 股取东方财富数据中心（行情模块加的 `data/eastmoney.py`，1 秒 1 次），美股取纳斯达克的下一次财报日。"""
    sym = b.sym
    items, notes = [], []
    if sym.market == "CN" and sym.kind == "stock":
        try:
            em = importlib.import_module("stockagent.data.eastmoney")
        except ImportError:
            return {"items": [], "notes": ["财报日、解禁日要等行情模块把东方财富的数据接进来"]}
        start = datetime.strptime(first, "%Y-%m-%d").date() if first else date.today() - timedelta(days=365)
        end = date.today() + timedelta(days=120)
        try:
            got = _cached(("em", sym.code, start.isoformat()), 6 * 3600, lambda: em.for_codes([sym.code], start, end))
        except (DataError, ValueError) as exc:
            return {"items": [], "notes": [f"财报日、解禁日没取到：{exc}"]}
        if "earnings" in kinds:
            for a in got.get("appointments", []):
                day = a.get("actual_date") or a.get("date")
                bar = _bar_of(day, dates) if day else None
                done = bool(a.get("actual_date"))
                items.append({"kind": "earnings", "t": bar or day, "future": bar is None,
                              "text": f"{a.get('report') or '定期报告'}{'披露' if done else '预约披露'} {day}"})
        if "lockup" in kinds:
            for x in got.get("lockups", []):
                bar = _bar_of(x["date"], dates)
                ratio = f"，占总股本 {x['ratio_pct']:.2f}%" if x.get("ratio_pct") is not None else ""
                items.append({"kind": "lockup", "t": bar or x["date"], "future": bar is None,
                              "text": f"限售解禁 {x['date']}{ratio}"})
        return {"items": items, "notes": notes}
    if sym.market == "US" and sym.kind == "stock" and "earnings" in kinds:
        try:
            nq = importlib.import_module("stockagent.data.nasdaq")
            got = _cached(("nq", sym.code), 6 * 3600, lambda: nq.next_earnings(sym.code))
        except ImportError:
            return {"items": [], "notes": ["美股财报日要等行情模块把纳斯达克的数据接进来"]}
        except (DataError, ValueError) as exc:
            return {"items": [], "notes": [f"财报日没取到：{exc}"]}
        if got:
            items.append({"kind": "earnings", "t": got["date"], "future": True,
                          "text": f"下一次财报 {got['date']}{got.get('time') or ''}{'（预计）' if got.get('expected') else ''}"})
        notes.append("美股只标得出下一次财报日（纳斯达克的接口不给以前的）")
        return {"items": items, "notes": notes}
    return {"items": [], "notes": ["港股、指数、基金没有财报日和解禁日的数据"]}


# ------------------------------------------------------------------ 按条件扫一遍 ----

def scan(req: dict, watchlist: list[dict], store=None, feed: al.Feed | None = None,
         now: datetime | None = None, python=None) -> dict:
    """在每只股票最新一根定下来的 K 线上判断 1~5 个条件（同时满足）。不给 symbols 就扫自选股。
    python：(code, df, params, timeout) -> 几条线，页面上扫、过了运行环境门槛的才给；不给（助手的工具）就不收
    Python 指标的条件。每只股票跑一次，每次最多 al.PY_TIMEOUT 秒，一次扫描合起来最多 SCAN_PY_SECONDS 秒。"""
    symbols = req.get("symbols")
    if symbols is None:
        symbols = [w["symbol"] for w in watchlist]
    if not isinstance(symbols, list) or not symbols:
        raise ChartError("要扫的股票是空的")
    symbols = list(dict.fromkeys(str(s) for s in symbols))
    skipped = symbols[SCAN_MAX:]
    symbols = symbols[:SCAN_MAX]
    formulas = {f["id"]: f for f in store.formulas()} if store is not None else None
    conds = req.get("conditions")
    if not isinstance(conds, list) or not 1 <= len(conds) <= al.MAX_CONDITIONS:
        raise ChartError(f"条件要 1 到 {al.MAX_CONDITIONS} 个")
    conditions = [al.check_condition(c, formulas, python is not None) for c in conds]
    if any(o.get("kind") == "drawing" for c in conditions for o in (c["left"], c.get("right"), c.get("right2")) if o):
        raise ChartError("扫一遍不能用画的线（每只股票的线不一样）")
    py = None
    if python is not None and al.uses_python(conditions):
        deadline = time.monotonic() + SCAN_PY_SECONDS

        def py(code, df, params):
            left = deadline - time.monotonic()
            if left < 1:
                raise al.NotJudged(f"这次扫描里 Python 指标已经跑满 {SCAN_PY_SECONDS} 秒，后面的没跑")
            return python(code, df, params, min(al.PY_TIMEOUT, left))
    period = bars_mod.check_period(req.get("period") or "day")
    adjust = req.get("adjust") or "qfq"
    feed = feed or al.Feed()
    now = now or datetime.now().astimezone()
    names = {w["symbol"]: w.get("name") for w in watchlist}
    rows, errors = [], []
    for s in symbols:
        try:
            sym = bars_mod.resolve(s)
            fr = feed.frame(sym, period, adjust, None, now, live=False)
            if len(fr.df) < 2:
                raise ChartError("K 线太少")
            fr.python = py
            ok, details, _ = al.evaluate(conditions, fr, None, "bar")
            rows.append({"symbol": sym.canonical, "name": names.get(sym.canonical) or sym.canonical, "ok": ok,
                         "bar": fr.dates[-1], "close": float(fr.df["close"].iloc[-1]), "conditions": details})
        except al.NotJudged as exc:
            errors.append({"symbol": s, "error": f"没判断：{exc}"})
        except (ChartError, DataError, SymbolError) as exc:
            errors.append({"symbol": s, "error": str(exc)})
    rows.sort(key=lambda r: (not r["ok"], r["symbol"]))
    return {"period": period, "matched": sum(r["ok"] for r in rows), "total": len(rows), "rows": rows,
            "errors": errors, "skipped": skipped,
            "conditions": [al.describe(c) for c in conditions],
            "note": "在每只股票最新一根已经定下来的 K 线上判断（今天还没收盘定下来的那根不算）；"
                    "符合条件只是说按写明的规则成立，不是推荐，也不预测涨跌。"}


# ------------------------------------------------------------------ 盘口 ----

def parse_book(body: str, sym) -> dict:
    """腾讯行情串里的五档买卖盘（第 9~28 项）和外盘、内盘（第 7、8 项）。A 股的量是手（科创板是股），换成股。"""
    f = body.split("~")
    if len(f) < 30:
        raise ChartError("行情里没有盘口")
    mult = tencent._volume_mult(sym)

    def num(i):
        try:
            v = float(f[i])
        except (ValueError, IndexError):
            return None
        return v if math.isfinite(v) else None

    bids = [{"price": num(9 + 2 * k), "volume": (num(10 + 2 * k) or 0) * mult} for k in range(5)]
    asks = [{"price": num(19 + 2 * k), "volume": (num(20 + 2 * k) or 0) * mult} for k in range(5)]
    bids = [x for x in bids if x["price"]]
    asks = [x for x in asks if x["price"]]
    outer, inner = num(7), num(8)
    return {"bids": bids, "asks": asks, "outer": outer * mult if outer is not None else None,
            "inner": inner * mult if inner is not None else None, "price": num(3), "prev_close": num(4)}


CRYPTO_DEPTH = 20                # 加密货币的盘口梯取币安深度的前几档（每次 5 个权重）


def orderbook(symbol: str) -> dict:
    sym = bars_mod.resolve(symbol)
    if sym.market == "CRYPTO":
        try:
            got = crypto.depth(sym.code, CRYPTO_DEPTH)
        except (DataError, ValueError) as exc:
            raise ChartError(f"币安深度没取到：{exc}") from None
        rows = lambda side: [{"price": p, "volume": q} for p, q in got[side]]     # noqa: E731
        return {"symbol": sym.canonical, "levels": CRYPTO_DEPTH, "bids": rows("bids"), "asks": rows("asks"),
                "outer": None, "inner": None, "outer_pct": None, "price": None, "prev_close": None,
                "note": f"币安现货的深度快照（前 {CRYPTO_DEPTH} 档，几秒一更新），量的单位是 {sym.base}。",
                "at": time.time()}
    if sym.market != "CN":
        return {"symbol": sym.canonical, "levels": 0, "bids": [], "asks": [],
                "note": "港股、美股的买卖盘腾讯的免费行情里没有（港股要付费的十档），这里只有 A 股的五档"}
    resp = http.get(tencent.QUOTE_URL + sym.tencent, encoding="gbk")
    text = resp.text
    start, end = text.find('"'), text.rfind('"')
    if start < 0 or end <= start:
        raise ChartError("行情里没有这只股票")
    book = parse_book(text[start + 1:end], sym)
    total = (book["outer"] or 0) + (book["inner"] or 0)
    return {"symbol": sym.canonical, "levels": 5, **book,
            "outer_pct": round(book["outer"] / total * 100, 2) if total and book["outer"] is not None else None,
            "note": "五档是行情快照（几秒一更新），不是逐笔；外盘、内盘是交易所按主动买、主动卖分的当日累计量。",
            "at": time.time()}


def minute_distribution(symbol: str, step: float | None = None) -> dict:
    """今天的分时按价位分布：每分钟的成交量记在那一分钟的价上，比上一分钟涨记"偏买"、跌记"偏卖"（是估的，不是逐笔）。"""
    sym = bars_mod.resolve(symbol)
    if sym.market == "CRYPTO":
        return {"symbol": sym.canonical, "rows": [], "note": "加密货币没有分时（换成 1 分钟线看）"}
    data = ds.get_minute(sym)
    pts = data.get("points") or []
    prices = [p.get("price") for p in pts if p.get("price")]
    if not prices:
        return {"symbol": sym.canonical, "rows": [], "note": "今天还没有分时"}
    tick = 0.001 if sym.kind == "etf" else 0.01
    step = step or max(tick, round((max(prices) - min(prices)) / 30 / tick) * tick)
    buckets: dict[float, dict] = {}
    prev_cum, prev_price = 0.0, None
    for p in pts:
        price, cum = p.get("price"), p.get("volume") or 0.0
        if not price:
            continue
        vol = max(0.0, cum - prev_cum)
        prev_cum = max(prev_cum, cum)
        level = round(math.floor(price / step + 1e-9) * step, 4)
        row = buckets.setdefault(level, {"price": level, "volume": 0.0, "up": 0.0, "down": 0.0})
        row["volume"] += vol
        if prev_price is not None and price > prev_price:
            row["up"] += vol
        elif prev_price is not None and price < prev_price:
            row["down"] += vol
        prev_price = price
    rows = sorted(buckets.values(), key=lambda r: r["price"])
    return {"symbol": sym.canonical, "date": data.get("date"), "step": step, "rows": rows,
            "note": "按每分钟的价和量估的：涨的那分钟记偏买、跌的记偏卖、平的不分。不是逐笔，也不是真正的主动买卖。"}


# ------------------------------------------------------------------ 选定区间的成交量分布 ----

def _count_since(t1: str, period: str) -> int:
    """从 t1 到今天大约有几根 K 线（多留一点），用来决定取多少根。"""
    if bars_mod.is_minute(period):
        return bars_mod.MAX_COUNT[period]
    try:
        start = datetime.strptime(t1[:10], "%Y-%m-%d").date()
    except ValueError:
        raise ChartError("日期要写成 2026-01-05 这样") from None
    days = max(0, (date.today() - start).days)
    per = {"day": 1.0, "week": 7.0, "month": 30.0}[period]
    return int(max(10, min(bars_mod.MAX_COUNT[period], days / per + 10)))

def profile(req: dict, now: datetime | None = None) -> dict:
    period = req.get("period") or "day"
    t1, t2 = str(req.get("from") or ""), str(req.get("to") or "")
    if not t1 or not t2:
        raise ChartError("要给起止日期")
    if t1 > t2:
        t1, t2 = t2, t1
    b = bars_mod.load(req.get("symbol"), period, _count_since(t1, period), req.get("adjust") or "qfq",
                      now=now, with_name=False)
    dates = bars_mod.frame_dates(b.df, period)

    i = bisect.bisect_left(dates, t1)
    j = bisect.bisect_right(dates, t2) - 1
    if j < i:
        raise ChartError("这一段里没有 K 线")
    rows = int(req.get("rows") or 24)
    va = float(req.get("va") or 70)
    if not 4 <= rows <= 200 or not 10 <= va <= 100:
        raise ChartError("价位格数 4~200、价值区 10%~100%")
    return {"symbol": b.sym.canonical, **lib.volume_profile(b.df, i, j, rows, va)}
