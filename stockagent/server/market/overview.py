"""市场总览：A 股 / 港股 / 美股 / 全球四块看板，涨跌家数和涨跌幅分布，板块热力图，涨幅、跌幅、成交额榜。

数据从哪来、取不全时怎么办（规矩是 2026-12-08 实测定的，细节在 docs/tx-market-notes.md）：
- 指数：腾讯行情（原有的 ds.get_quotes）。全球看板的外盘指数、汇率、期货用新浪，加密货币用币安。
- 涨跌分布：A 股用全部 A 股的排行榜快照（原有的 ds.get_board，取不全就报错，不拿残缺的池算）；
  港股用港股主板的快照（要翻 120 多页，只在用户点了以后取）；美股没有全市场的排行榜，用标普 500 成分股的批量行情
  （名单是 backtest/rl_universe.json 里 2026-11-30 读的那份），缺的超过 2% 就报错。
- 热力图：A 股用腾讯的板块排行（申万一级 / 二级行业、概念、地域），面积按总市值或成交额，颜色按涨跌幅；
  美股用标普 500 成分股，按 GICS 一级行业分组（us_gics.py，和成分股名单出自维基百科同一个修订号）；
  港股没有做（没找到能用的港股行业分类接口）。
- 榜单：A 股、港股用腾讯排行榜一页（direct=up 就是跌幅榜）；美股在标普 500 成分股里排。
都是用户打开页面时才取，有缓存，没有定时去刷。
"""

from __future__ import annotations

import json
import statistics
import time
from datetime import datetime
from pathlib import Path

from ...data import crypto, sina, tencent
from ...data import service as ds
from ...data.http import DataError
from ...markets import (CN_TZ, MARKET_TZ, SymbolError, day_bar_pending, market_status, parse_symbol,
                        price_limit_pct, prices_moving, round_price, seconds_to_next_session)
from . import us_gics

BOARDS = {
    "cn": {"name": "A 股", "market": "CN",
           "indexes": ["000001.SH", "399001.SZ", "399006.SZ", "000300.SH", "000688.SH", "000905.SH", "000852.SH",
                       "899050.BJ"]},
    "hk": {"name": "港股", "market": "HK", "indexes": ["HSI.HK", "HSCEI.HK", "HSTECH.HK"]},
    "us": {"name": "美股", "market": "US", "indexes": ["DJI.US", "INX.US", "IXIC.US", "NDX.US"]},
}

# 全球看板：(分组, 来源, 代码, 显示名)。分组照 TalyxTerminal 的默认分组（亚太、美洲、欧洲、汇率、商品、加密货币）；
# 它还有波动率、利率两组和贵金属现货，这几样没有不要登记、稳定能取的接口，在数据源页打开 Yahoo Finance、
# 贵金属现货以后才有（board_extras.py，另一个接口，取不到不拖累这里）。
GLOBAL = [
    ("亚太", "tencent", "000001.SH", "上证指数"),
    ("亚太", "tencent", "HSI.HK", "恒生指数"),
    ("亚太", "sina", "b_NKY", "日经225"),
    ("亚太", "sina", "b_KOSPI", "韩国综合指数"),
    ("美洲", "tencent", "DJI.US", "道琼斯工业指数"),
    ("美洲", "tencent", "INX.US", "标普500"),
    ("美洲", "tencent", "IXIC.US", "纳斯达克综合指数"),
    ("美洲", "tencent", "NDX.US", "纳斯达克100"),
    ("欧洲", "sina", "b_DAX", "德国 DAX"),
    ("欧洲", "sina", "b_UKX", "英国富时100"),
    ("欧洲", "sina", "b_CAC", "法国 CAC40"),
    ("欧洲", "sina", "b_SX5E", "欧洲斯托克50"),
    ("汇率", "sina", "DINIW", "美元指数"),
    ("汇率", "sina", "fx_susdcny", "美元 / 人民币（在岸）"),
    ("汇率", "sina", "fx_seurusd", "欧元 / 美元"),
    ("汇率", "sina", "fx_susdjpy", "美元 / 日元"),
    ("汇率", "sina", "fx_sgbpusd", "英镑 / 美元"),
    ("商品", "sina", "hf_GC", "纽约黄金"),
    ("商品", "sina", "hf_SI", "纽约白银"),
    ("商品", "sina", "hf_CL", "纽约原油（WTI）"),
    ("商品", "sina", "hf_OIL", "布伦特原油"),
    ("商品", "sina", "hf_HG", "纽约铜"),
    ("加密货币", "binance", "BTCUSDT", "比特币"),
    ("加密货币", "binance", "ETHUSDT", "以太坊"),
]
GLOBAL_NOTES = [
    "外盘指数、汇率、期货来自新浪财经，时间是北京时间；期货是主力连续合约，不是现货价。",
    "美元 / 人民币是新浪按银行间市场算的参考价，不是成交价。",
    "加密货币来自币安，对 USDT 计价，涨跌是最近 24 小时的（它不休市，没有「昨收」）。",
]

US_POOL_FILE = Path(__file__).resolve().parents[2] / "backtest" / "rl_universe.json"
US_POOL_NAME = "标普500 成分股"
US_MAX_MISSING = 0.02

KINDS = {"gainers": ("priceRatio", "down", "涨幅榜"), "losers": ("priceRatio", "up", "跌幅榜"),
         "active": ("turnover", "down", "成交额榜")}
RANK_BOARD = {"CN": "aStock", "HK": "main"}
MOVERS_MAX = 50

# 涨跌幅分布的格子（百分数，左闭右开；"平"单列）。A 股另有涨停、跌停两格。
BUCKETS = [(7, None, "≥ 7%"), (5, 7, "5~7%"), (3, 5, "3~5%"), (1, 3, "1~3%"), (0, 1, "0~1%"),
           (-1, 0, "-1~0%"), (-3, -1, "-3~-1%"), (-5, -3, "-5~-3%"), (-7, -5, "-7~-5%"), (None, -7, "< -7%")]


class OverviewError(ValueError):
    """请求不合法（提示可以直接给用户看）。"""


_cache: dict = {}


def _cached(key, ttl_fn, loader):
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    lock = ds._cache.lock(("market2",) + tuple(key))
    with lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        value = loader()
        _cache[key] = (time.time() + ttl_fn(), value)
        return value


def clear_cache() -> None:
    _cache.clear()


def _ttl(market: str, moving: float = 60.0, idle_max: float = 1800.0):
    def f() -> float:
        if market == "GLOBAL":
            return 30.0
        if prices_moving(market):
            return moving
        wait = seconds_to_next_session(market)
        return max(60.0, min(idle_max, wait)) if wait is not None else idle_max
    return f


def _now() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


# ------------------------------------------------------------ 看板 ----

def board(board_id: str) -> dict:
    if board_id == "global":
        return global_board()
    b = BOARDS.get(board_id)
    if b is None:
        raise OverviewError(f"看板只有 {'、'.join(list(BOARDS) + ['global'])}")
    quotes = ds.get_quotes(b["indexes"])
    items = [q for q in quotes if not q.get("error")]
    missing = [q.get("symbol") for q in quotes if q.get("error")]
    notes = [f"{len(missing)} 个指数没有取到行情：{'、'.join(missing)}"] if missing else []
    return {"board": board_id, "name": b["name"], "market": b["market"], "status": market_status(b["market"]),
            "indexes": items, "notes": notes, "fetched_at": _now()}


def _global_load() -> dict:
    out: dict[str, dict] = {}
    errors = []
    tencent_codes = [c for _, src, c, _ in GLOBAL if src == "tencent"]
    sina_codes = [c for _, src, c, _ in GLOBAL if src == "sina"]
    try:
        for q in ds.get_quotes(tencent_codes):
            if not q.get("error"):
                out[q["symbol"]] = q
    except DataError as exc:
        errors.append({"source": "腾讯行情", "error": str(exc)})
    try:
        out.update(sina.quotes(sina_codes))
    except DataError as exc:
        errors.append({"source": "新浪行情", "error": str(exc)})
    try:
        by = {t["symbol"]: t for t in crypto.tickers()}
        for _, src, code, _ in GLOBAL:
            if src == "binance" and code in by:
                t = by[code]
                out[code] = {"price": t["price"], "change_pct": t["change_pct"],
                             "change": t["price"] - t["open"] if t.get("open") else None, "time": None}
    except DataError as exc:
        errors.append({"source": "币安", "error": str(exc)})
    return {"quotes": out, "errors": errors}


def global_board() -> dict:
    got = _cached(("global",), _ttl("GLOBAL"), _global_load)
    groups: dict[str, list] = {}
    missing = 0
    for group, src, code, label in GLOBAL:
        q = got["quotes"].get(code)
        item = {"code": code, "source": src, "name": label}
        if src == "tencent":
            item["symbol"] = code
        if q:
            item.update({k: q.get(k) for k in ("price", "change", "change_pct", "time")})
        else:
            item["error"] = "没有取到"
            missing += 1
        groups.setdefault(group, []).append(item)
    notes = list(GLOBAL_NOTES)
    if missing:
        notes.insert(0, f"{missing} 项没有取到（见各项的标记）")
    return {"board": "global", "name": "全球", "groups": [{"name": k, "items": v} for k, v in groups.items()],
            "errors": got["errors"], "notes": notes, "fetched_at": _now()}


# ------------------------------------------------------------ 美股成分股 ----

def us_pool_symbols() -> list[str]:
    data = json.loads(US_POOL_FILE.read_text(encoding="utf-8"))
    out = []
    for code in data["sp500"]["代码"]:
        try:
            out.append(parse_symbol(f"{code}.US").canonical)
        except SymbolError:
            continue
    return out


def _us_rows() -> dict:
    symbols = us_pool_symbols()
    quotes = ds.get_quotes(symbols)
    rows = [q for q in quotes if not q.get("error") and q.get("price")]
    missing = len(symbols) - len(rows)
    if missing > len(symbols) * US_MAX_MISSING:
        raise DataError(f"标普500 成分股只取到 {len(rows)}/{len(symbols)} 只的行情，没有用不完整的数据")
    return {"rows": rows, "total": len(symbols), "missing": missing, "fetched_at": time.time(),
            "intraday": day_bar_pending("US")}


def us_rows() -> dict:
    return _cached(("us_rows",), _ttl("US", moving=60.0), _us_rows)


_US_SECTORS: dict[str, str] | None = None


def us_sector(symbol: str) -> str | None:
    """标普500 成分股的 GICS 一级行业（中文名，us_gics.py）；不在名单里的给 None。表第一次用时才建，建好了整个换上。"""
    global _US_SECTORS
    table = _US_SECTORS
    if table is None:
        table = {}
        for code, sector in us_gics.SECTOR.items():
            try:
                table[parse_symbol(f"{code}.US").canonical] = us_gics.NAMES[sector]
            except SymbolError:
                continue
        _US_SECTORS = table
    return table.get(symbol)


# ------------------------------------------------------------ 涨跌分布 ----

def _limit_state(row: dict, today) -> str | None:
    """A 股是不是涨停 / 跌停：按昨收和涨跌幅限制算出涨停价、跌停价，和现价比。新股（N、C 开头）、北交所以外没有限制的不算。"""
    name = row.get("name") or ""
    price, change = row.get("price"), row.get("change")
    if not price or change is None or name[:1] in ("N", "C"):
        return None
    try:
        sym = parse_symbol(row["symbol"])
    except SymbolError:
        return None
    pct = price_limit_pct(sym, today)
    if pct is None:
        return None
    prev = round(price - change, 4)
    if prev <= 0:
        return None
    if abs(price - round_price(prev * (1 + pct))) < 0.005:
        return "up"
    if abs(price - round_price(prev * (1 - pct))) < 0.005:
        return "down"
    return None


def distribution(rows: list[dict], market: str) -> dict:
    """一批股票的涨跌家数、涨跌幅分布。停牌（没有成交量）的单列，不算进涨跌。"""
    today = datetime.now(MARKET_TZ[market]).date()
    up = down = flat = suspended = limit_up = limit_down = 0
    counts = [0] * len(BUCKETS)
    changes = []
    amount = 0.0
    for r in rows:
        chg = r.get("change_pct")
        if r.get("suspended") or chg is None:
            suspended += 1
            continue
        changes.append(chg)
        amount += r.get("amount") or 0.0
        if market == "CN":
            state = _limit_state(r, today)
            if state == "up":
                limit_up += 1
            elif state == "down":
                limit_down += 1
        if chg > 0:
            up += 1
        elif chg < 0:
            down += 1
        else:
            flat += 1
            continue
        for i, (lo, hi, _) in enumerate(BUCKETS):
            if (lo is None or chg >= lo) and (hi is None or chg < hi):
                counts[i] += 1
                break
    buckets = [{"label": label, "lo": lo, "hi": hi, "count": n} for (lo, hi, label), n in zip(BUCKETS, counts)]
    buckets.insert(5, {"label": "平", "lo": 0, "hi": 0, "count": flat})
    return {"traded": len(changes), "up": up, "down": down, "flat": flat, "suspended": suspended,
            "limit_up": limit_up if market == "CN" else None, "limit_down": limit_down if market == "CN" else None,
            "median_change_pct": statistics.median(changes) if changes else None,
            "amount": amount, "buckets": buckets}


def breadth(market: str) -> dict:
    market = str(market or "").upper()
    if market == "CN":
        snap = ds.get_board("CN", "aStock", 4000)
        rows = [r for r in snap.rows if r.get("kind") == "stock"]
        base = {"universe": "全部 A 股（含北交所）", "total": snap.total, "missing": snap.missing,
                "fetched_at": snap.fetched_at, "intraday": snap.intraday}
    elif market == "HK":
        snap = ds.get_board("HK", "main", 1500)
        rows = snap.rows
        base = {"universe": "港股主板", "total": snap.total, "missing": snap.missing,
                "fetched_at": snap.fetched_at, "intraday": snap.intraday}
    elif market == "US":
        got = us_rows()
        rows = got["rows"]
        base = {"universe": US_POOL_NAME, "total": got["total"], "missing": got["missing"],
                "fetched_at": got["fetched_at"], "intraday": got["intraday"]}
    else:
        raise OverviewError("市场只能是 CN、HK、US")
    notes = []
    if base["missing"]:
        notes.append(f"翻页或批量取行情时有 {base['missing']} 只没有取到（在容许范围内），没有算进去")
    if base["intraday"]:
        notes.append("今天的数还没定下来（交易时段、午休，或者刚收盘），之后还会变")
    if market == "CN":
        notes.append("涨停、跌停是按昨收和涨跌幅限制算出涨停价、跌停价再和现价比的；上市头几天的新股（名字 N、C 开头）不算。")
    if market == "US":
        notes.append("美股没有全市场的排行榜接口，这里只统计标普500 的成分股（名单 2026-11-30 读取）。")
    out = {"market": market, **base, **distribution(rows, market), "notes": notes}
    out["fetched_at"] = datetime.fromtimestamp(base["fetched_at"], CN_TZ).isoformat(timespec="seconds")
    return out


# ------------------------------------------------------------ 榜单 ----

def _movers_cn_hk(market: str, kind: str, limit: int) -> dict:
    sort, direct, _ = KINDS[kind]
    raw, total = tencent.rank_list(market, RANK_BOARD[market], sort, direct, 0, limit)
    rows = [r for r in (tencent.parse_rank_row(market, x) for x in raw) if r]
    if raw and not rows:
        raise DataError("排行榜的字段变了，一行都解析不出来")
    return {"rows": rows, "total": total, "fetched_at": time.time()}


def movers(market: str, kind: str, limit: int = 20) -> dict:
    market = str(market or "").upper()
    if kind not in KINDS:
        raise OverviewError(f"榜单只有 {'、'.join(KINDS)}")
    if not 1 <= int(limit) <= MOVERS_MAX:
        raise OverviewError(f"条数应在 1 ~ {MOVERS_MAX} 之间")
    title = KINDS[kind][2]
    notes = []
    if market in ("CN", "HK"):
        got = _cached(("movers", market, kind, limit), _ttl(market), lambda: _movers_cn_hk(market, kind, limit))
        rows = got["rows"]
        universe = "全部 A 股（含北交所）" if market == "CN" else "港股主板"
        if market == "CN" and kind == "gainers":
            notes.append("上市头几天的新股（名字 N、C 开头）没有涨跌幅限制，常常排在最前面。")
    elif market == "US":
        got = us_rows()
        key = {"gainers": lambda r: -(r.get("change_pct") or -1e9), "losers": lambda r: r.get("change_pct") or 1e9,
               "active": lambda r: -(r.get("amount") or 0)}[kind]
        rows = sorted([r for r in got["rows"] if r.get("change_pct") is not None], key=key)[:limit]
        universe = US_POOL_NAME
        notes.append("美股没有全市场的排行榜接口，这里只在标普500 的成分股里排。")
    else:
        raise OverviewError("市场只能是 CN、HK、US")
    keep = ("symbol", "name", "market", "price", "change", "change_pct", "amount", "turnover_pct", "market_cap",
            "volume_ratio", "suspended")
    return {"market": market, "kind": kind, "title": title, "universe": universe,
            "items": [{k: r.get(k) for k in keep} for r in rows],
            "fetched_at": datetime.fromtimestamp(got["fetched_at"], CN_TZ).isoformat(timespec="seconds"),
            "intraday": day_bar_pending(market), "notes": notes}


# ------------------------------------------------------------ 热力图 ----

def _sectors_load(kind: str) -> dict:
    rows, total = tencent.sector_page(kind, 0, tencent.SECTOR_PAGE)
    offset = len(rows)
    while offset < total:
        page, t2 = tencent.sector_page(kind, offset, tencent.SECTOR_PAGE)
        if t2 != total:
            raise DataError("取板块时总数前后对不上，数据源可能正在更新，请稍后再试")
        if not page:
            break
        rows += page
        offset += len(page)
    parsed = [p for p in (tencent.parse_sector_row(kind, r) for r in rows) if p]
    if len(parsed) < total:
        raise DataError(f"板块没有取全（{len(parsed)}/{total} 个），没有用不完整的数据")
    return {"rows": parsed, "fetched_at": time.time()}


def heatmap(market: str, kind: str = "hy", size_by: str = "market_cap") -> dict:
    market = str(market or "").upper()
    if size_by not in ("market_cap", "amount"):
        raise OverviewError("面积只能按 market_cap（总市值）或 amount（成交额）")
    if market == "CN":
        if kind not in tencent.SECTOR_KINDS:
            raise OverviewError(f"A 股的板块只有 {'、'.join(f'{k}（{v}）' for k, v in tencent.SECTOR_KINDS.items())}")
        got = _cached(("sectors", kind), _ttl("CN"), lambda: _sectors_load(kind))
        items = [{"code": r["code"], "name": r["name"], "size": r.get(size_by), "change_pct": r.get("change_pct"),
                  "up_count": r.get("up_count"), "member_count": r.get("member_count"), "leader": r.get("leader"),
                  "amount": r.get("amount"), "market_cap": r.get("market_cap"),
                  "main_net_inflow": r.get("main_net_inflow")} for r in got["rows"]]
        title = tencent.SECTOR_KINDS[kind]
        notes = ["板块和成分股来自腾讯财经（申万行业分类、概念、地域）；点一个板块可以看它的成分股。"]
        drill = True
    elif market == "US":
        got = us_rows()
        items = [{"code": r["symbol"], "symbol": r["symbol"], "name": r.get("name"), "size": r.get(size_by),
                  "change_pct": r.get("change_pct"), "amount": r.get("amount"), "market_cap": r.get("market_cap"),
                  "group": us_sector(r["symbol"]) or "其他"}
                 for r in got["rows"]]
        title = US_POOL_NAME
        notes = ["方块按 GICS 一级行业（11 个）分组，组按总面积排；行业取自维基百科「List of S&P 500 companies」"
                 "2026-11-08 的版本（修订号 1384572480），和成分股名单是同一份。点一只看它的行情。"]
        drill = False
        kind = "sp500"
    elif market == "HK":
        raise OverviewError("港股的热力图还没有做：没找到不要密钥、能用的港股行业分类接口")
    else:
        raise OverviewError("市场只能是 CN、US")
    usable = [i for i in items if i.get("size") and i["size"] > 0 and i.get("change_pct") is not None]
    dropped = len(items) - len(usable)
    if dropped:
        notes.append(f"{dropped} 个没有{'市值' if size_by == 'market_cap' else '成交额'}或涨跌幅的数据，没有画")
    usable.sort(key=lambda i: -i["size"])
    return {"market": market, "kind": kind, "title": title, "size_by": size_by, "drill": drill,
            "items": usable, "intraday": day_bar_pending(market),
            "fetched_at": datetime.fromtimestamp(got["fetched_at"], CN_TZ).isoformat(timespec="seconds"),
            "notes": notes}


def _members_load(code: str) -> dict:
    raw, total = tencent.board_members_page(code, 0, 200)
    offset = len(raw)
    while offset < total:
        page, t2 = tencent.board_members_page(code, offset, 200)
        if not page:
            break
        raw += page
        offset += len(page)
    rows = [r for r in (tencent.parse_rank_row("CN", x) for x in raw) if r]
    missing = max(0, total - len({r["symbol"] for r in rows}))
    if missing > max(2, total * ds.RANK_TOLERANCE):
        raise DataError(f"板块的成分股没有取全（{total - missing}/{total} 只），请稍后再试")
    return {"rows": rows, "total": total, "missing": missing, "fetched_at": time.time()}


def sector_members(code: str, limit: int = 2000) -> dict:
    if not isinstance(code, str) or not code.startswith("pt") or len(code) > 16:
        raise OverviewError("板块代码不对")
    got = _cached(("members", code), _ttl("CN"), lambda: _members_load(code))
    keep = ("symbol", "name", "price", "change_pct", "amount", "market_cap", "turnover_pct", "main_net_inflow",
            "suspended")
    rows = sorted(got["rows"], key=lambda r: -(r.get("market_cap") or 0))[:limit]
    notes = [f"翻页期间排名有变动，有 {got['missing']} 只没有取到"] if got["missing"] else []
    return {"code": code, "total": got["total"], "items": [{k: r.get(k) for k in keep} for r in rows],
            "distribution": distribution(got["rows"], "CN"),
            "fetched_at": datetime.fromtimestamp(got["fetched_at"], CN_TZ).isoformat(timespec="seconds"),
            "notes": notes}
