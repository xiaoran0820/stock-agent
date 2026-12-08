"""腾讯财经数据源：实时行情、K 线（未复权 + 前复权）、代码搜索、个股新闻、分时。

三个市场共用同一套接口，代码格式 sh600519 / hk00700 / usAAPL(.OQ)。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

from ..markets import CN_TZ, HK_TZ, US_TZ, Symbol, SymbolError, from_tencent
from . import http
from .http import DataError

QUOTE_URL = "https://qt.gtimg.cn/q="
KLINE_BASE = "https://web.ifzq.gtimg.cn/appstock/app/"
SEARCH_URL = "https://proxy.finance.qq.com/cgi/cgi-bin/smartbox/search"
SEARCH_URL_LEGACY = "https://smartbox.gtimg.cn/s3/"
NEWS_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/news/info/search"
MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"
RANK_URL = {"CN": "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList",
            "HK": "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hk/getList"}

RAW_PAGE = 2000      # 未复权接口单页上限
QFQ_PAGE = {"CN": 800, "HK": 640, "US": 800}
_QFQ_PATH = {"CN": "fqkline/get", "HK": "hkfqkline/get", "US": "usfqkline/get"}

# 美股 K 线需要带交易所后缀的完整代码（AAPL -> AAPL.OQ），从行情接口学到后缓存
_us_full_code: dict[str, str] = {}


def _f(fields: list[str], i: int) -> float | None:
    try:
        v = fields[i]
    except IndexError:
        return None
    if v in ("", "-", "--"):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _nz(v: float | None) -> float | None:
    """行情里的 0 通常表示"无数据"（如指数的市盈率）。"""
    return v if v else None


def _parse_time(market: str, text: str) -> str | None:
    """行情时间统一成带时区的 ISO 字符串。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        if market == "CN":
            dt = datetime.strptime(text[:14], "%Y%m%d%H%M%S").replace(tzinfo=CN_TZ)
        elif market == "HK":
            dt = datetime.strptime(text, "%Y/%m/%d %H:%M:%S").replace(tzinfo=HK_TZ)
        else:
            dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=US_TZ)
    except ValueError:
        return None
    return dt.isoformat(timespec="seconds")


def _volume_mult(sym: Symbol) -> float:
    """行情、日 K、分时里的成交量换成"股"要乘的数。

    A 股多数是"手"（×100），科创板（688 / 689）本来就是"股"：2026-12-03 拿新浪的日线（2022-09 起逐日）
    和周线（上市起逐周）核对过金山办公、中芯国际、九号公司、天合光能，上市以来一直是股，当天的行情和分时也是
    （成交额 ÷ 成交量 ≈ 价格）。港股、美股是股。排行榜接口另算：科创板在那里也是手（见 parse_rank_row）。
    """
    if sym.market != "CN":
        return 1.0
    return 1.0 if sym.code.startswith(("688", "689")) else 100.0


def _parse_quote(var: str, body: str) -> dict | None:
    f = body.split("~")
    if len(f) < 40:
        return None
    prefix = var[:2].lower()
    try:
        if prefix in ("sh", "sz", "bj"):
            sym = Symbol(f[2], prefix.upper())
        elif prefix == "hk":
            code = f[2].upper()
            sym = Symbol(code.zfill(5) if code.isdigit() else code, "HK")
        elif prefix == "us":
            sym = from_tencent("us" + f[2])
            _us_full_code[sym.code] = f[2]
        else:
            return None
    except (SymbolError, IndexError):
        return None
    market = sym.market
    price = _f(f, 3)
    prev_close = _f(f, 4)
    q: dict = {
        "symbol": sym.canonical,
        "name": f[1],
        "market": market,
        "kind": sym.kind,
        "price": price,
        "prev_close": prev_close,
        "open": _nz(_f(f, 5)),
        "high": _nz(_f(f, 33)),
        "low": _nz(_f(f, 34)),
        "change": _f(f, 31),
        "change_pct": _f(f, 32),
        "time": _parse_time(market, f[30]),
        "amplitude_pct": _nz(_f(f, 43)),
    }
    if market == "CN":
        vol = _f(f, 36)
        amt = _f(f, 37)
        q.update({
            "currency": "CNY",
            "volume": vol * _volume_mult(sym) if vol is not None else None,   # 统一成股（科创板本来就是股）
            "amount": amt * 1e4 if amt is not None else None,       # 万元 -> 元
            "turnover_pct": _nz(_f(f, 38)),
            "pe_ttm": _nz(_f(f, 39)),
            "pb": _nz(_f(f, 46)),
            "market_cap": (_f(f, 45) or 0) * 1e8 or None,
            "float_market_cap": (_f(f, 44) or 0) * 1e8 or None,
            "limit_up": _f(f, 47) if (_f(f, 47) or 0) > 0 else None,
            "limit_down": _f(f, 48) if (_f(f, 48) or 0) > 0 else None,
            "volume_ratio": _nz(_f(f, 49)),
            "high_52w": _nz(_f(f, 67)),
            "low_52w": _nz(_f(f, 68)),
            "lot_size": 100,
        })
    elif market == "HK":
        lot = _f(f, 60)
        q.update({
            "currency": "HKD",
            "name_en": f[46] if len(f) > 46 else None,
            "volume": _f(f, 36),
            "amount": _f(f, 37),
            "pe_ttm": _nz(_f(f, 39)),
            "pb": _nz(_f(f, 58)),
            "dividend_yield_pct": _nz(_f(f, 47)),
            "market_cap": (_f(f, 45) or 0) * 1e8 or None,
            "float_market_cap": (_f(f, 44) or 0) * 1e8 or None,
            "high_52w": _nz(_f(f, 48)),
            "low_52w": _nz(_f(f, 49)),
            "lot_size": int(lot) if lot else None,
        })
    else:
        q.update({
            "currency": f[35] or "USD",
            "name_en": f[46] if len(f) > 46 else None,
            "volume": _f(f, 36),
            "amount": _f(f, 37),
            "turnover_pct": _nz(_f(f, 38)),
            "pe_ttm": _nz(_f(f, 39)),
            "pb": _nz(_f(f, 51)),
            "market_cap": (_f(f, 45) or 0) * 1e8 or None,
            "float_market_cap": (_f(f, 44) or 0) * 1e8 or None,
            "high_52w": _nz(_f(f, 48)),
            "low_52w": _nz(_f(f, 49)),
            "lot_size": 1,
        })
    return q


_RE_QUOTE = re.compile(r'v_([^=]+)="([^"]*)"')


def quotes(symbols: list[Symbol]) -> dict[str, dict]:
    """批量实时行情，返回 {统一代码: 行情}；查不到的代码不在结果里。"""
    out: dict[str, dict] = {}
    if not symbols:
        return out
    codes = [s.tencent for s in symbols]
    for i in range(0, len(codes), 60):
        chunk = codes[i:i + 60]
        resp = http.get(QUOTE_URL + ",".join(chunk), encoding="gbk")
        for var, body in _RE_QUOTE.findall(resp.text):
            q = _parse_quote(var, body)
            if q:
                out[q["symbol"]] = q
    return out


def _kline_code(sym: Symbol) -> str:
    if sym.market != "US":
        return sym.tencent
    full = _us_full_code.get(sym.code)
    if not full:
        quotes([sym])
        full = _us_full_code.get(sym.code)
    if not full:
        raise DataError(f"找不到美股代码 {sym.code}，请确认代码是否正确")
    return "us" + full


def _decimals(text: str) -> int:
    return len(text.split(".")[1]) if "." in text else 0


def _kline_page(path: str, code: str, end: date | None, count: int, fq: str | None) -> list[list]:
    parts = [code, "day", "", end.isoformat() if end else "", str(count)]
    if fq is not None:
        parts.append(fq)
    data = http.get_json(KLINE_BASE + path, params={"param": ",".join(parts)}, timeout=7)
    if not isinstance(data, dict) or data.get("code") not in (0, "0"):
        raise DataError(f"腾讯 K 线接口返回错误：{(data or {}).get('msg') if isinstance(data, dict) else data}")
    payload = data.get("data")
    if not isinstance(payload, dict) or not payload:
        return []
    node = payload.get(code) or next(iter(payload.values()))
    if not isinstance(node, dict):
        return []
    for key in ("qfqday", "day"):
        rows = node.get(key)
        if isinstance(rows, list) and rows:
            return rows
    return []


def _collect(path: str, code: str, start: date, page: int, fq: str | None) -> tuple[list[list], bool]:
    """从今天往前翻页，直到覆盖 start 或没有更早的数据。返回 (行, 是否已到最早一根)。"""
    rows: list[list] = []
    cursor: date | None = None
    exhausted = False
    for _ in range(12):  # 最多 12 页，日线约可回溯 25~90 年
        page_rows = _kline_page(path, code, cursor, page, fq)
        page_rows = [r for r in page_rows if isinstance(r, list) and len(r) >= 6]
        if not page_rows:
            exhausted = True
            break
        first = date.fromisoformat(page_rows[0][0])
        full_page = len(page_rows) >= page - 5
        if rows:
            oldest = rows[0][0]
            page_rows = [r for r in page_rows if r[0] < oldest]
        rows = page_rows + rows
        if not full_page:
            exhausted = True
            break
        if first <= start:
            break
        cursor = first - timedelta(days=1)
    return rows, exhausted


def daily_bars(sym: Symbol, start: date) -> dict:
    """取 start 至今的日线：未复权 OHLCV + 数据源前复权 OHLC + 除权除息标注。

    返回 {"dates": [...], "raw": [[o,h,l,c]...], "vendor": [[o,h,l,c]...] | None,
          "volume": [...], "events": {date: 描述}, "vendor_decimals": int}
    volume 统一为"股"。vendor 为数据源自己的前复权价（加减法口径），仅用于推导复权因子。
    """
    code = _kline_code(sym)
    raw_rows, exhausted = _collect("kline/kline", code, start, RAW_PAGE, None)
    if not raw_rows:
        raise DataError(f"没有取到 {sym.canonical} 的 K 线数据")
    # 一页就是 8 年，通常远多于需要的；裁掉 start 之前的，后面的复权价也就不用多取
    wanted = [r for r in raw_rows if r[0] >= start.isoformat()]
    if wanted and len(wanted) < len(raw_rows):
        raw_rows, exhausted = wanted, False
    vol_mult = _volume_mult(sym)
    dates, raw, volume, events = [], [], [], {}
    for r in raw_rows:
        try:
            o, c, h, l = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            v = float(r[5]) * vol_mult
        except (TypeError, ValueError):
            continue
        if min(o, c, h, l) <= 0:
            continue
        dates.append(r[0])
        raw.append([o, h, l, c])
        volume.append(v)
        if len(r) > 6 and isinstance(r[6], dict):
            text = " ".join(str(r[6].get(k) or "").strip() for k in ("FHcontent", "hgcgContent", "ggContent"))
            text = text.strip()
            if text:
                events[r[0]] = text

    vendor = None
    vendor_decimals = 3
    vendor_error = None
    if sym.kind != "index":
        try:
            fq_rows, _ = _collect(_QFQ_PATH[sym.market], code, date.fromisoformat(dates[0]),
                                  QFQ_PAGE[sym.market], "qfq")
        except DataError as exc:
            fq_rows = []
            vendor_error = str(exc)      # 临时故障：上层据此缩短缓存时间，稍后重试
        fq_map = {}
        for r in fq_rows:
            try:
                fq_map[r[0]] = [float(r[1]), float(r[3]), float(r[4]), float(r[2])]
            except (TypeError, ValueError):
                continue
        if fq_rows:
            vendor_decimals = max(_decimals(str(x)) for x in fq_rows[-1][1:5])
        if fq_map:
            vendor = [fq_map.get(d) for d in dates]
    return {"dates": dates, "raw": raw, "vendor": vendor, "volume": volume, "events": events,
            "vendor_decimals": vendor_decimals, "vendor_error": vendor_error, "exhausted": exhausted}


ACTION_KEYS = ("FHcontent", "hgcgContent", "ggContent")   # 分红送转、拆股合股、配股；回购（HGcontent）不改价格，不算


def corporate_actions(sym: Symbol, start: date) -> list[dict]:
    """start 以后（不含 start 那天）不复权日 K 上标注的除权除息：分红、送转、拆股合股、配股。

    只用不复权的 K 线接口（复权接口取得密了会被封，这个不会），取一页，页长按需要的天数算。
    标注的样子：A 股「10派25.2元转8股」，港股「末期息1.2港元」「每1股拆分成5股」，美股「每股分配0.01美元」。
    """
    count = min(RAW_PAGE, max(10, (date.today() - start).days + 10))   # 自然日数不会少于交易日数
    rows = _kline_page("kline/kline", _kline_code(sym), None, count, None)
    out = []
    for r in rows:
        if not isinstance(r, list) or len(r) <= 6 or not isinstance(r[6], dict) or str(r[0]) <= start.isoformat():
            continue
        text = " ".join(str(r[6].get(k) or "").strip() for k in ACTION_KEYS).strip()
        if text:
            out.append({"date": str(r[0]), "text": text})
    return out


# ------------------------------------------------------------------ 搜索 ----

_KEEP_TYPES = ("GP", "ZS", "ETF", "LOF")


def _kind_from_type(t: str) -> str | None:
    t = (t or "").upper()
    if t.startswith("ZS"):
        return "index"
    if "ETF" in t or "LOF" in t or t.startswith("FJ"):
        return "etf"
    if t.startswith("GP"):
        return "stock"
    return None


def search(query: str, limit: int = 10) -> list[dict]:
    """按名称 / 代码 / 拼音搜索股票、ETF、指数（三个市场）。"""
    query = query.strip()
    if not query:
        return []
    items: list[tuple[str, str, str]] = []  # (腾讯代码, 名称, 类型)
    first_error: DataError | None = None
    try:  # 老接口响应快而稳定，优先用
        resp = http.get(SEARCH_URL_LEGACY, params={"v": 2, "q": query, "t": "all", "c": 1},
                        timeout=4, retries=0)
        m = re.search(r'v_hint="(.*)"', resp.text)
        hint = m.group(1) if m else ""
        if "\\u" in hint:
            try:
                hint = json.loads('"' + hint + '"')
            except ValueError:
                pass
        for part in hint.split("^"):
            seg = part.split("~")
            if len(seg) >= 5 and seg[0] in ("sh", "sz", "bj", "hk", "us"):
                items.append((seg[0] + seg[1], seg[2], seg[4]))
    except DataError as exc:
        first_error = exc
    if not any(_kind_from_type(t) for _, _, t in items):
        try:
            data = http.get_json(SEARCH_URL, params={"stockFlag": 1, "fundFlag": 0,
                                                     "app": "official_website", "query": query},
                                 timeout=3.5, retries=0)      # 这个接口偶尔很慢，不值得久等
            for it in (data.get("stock") or []) if isinstance(data, dict) else []:
                items.append((it.get("code") or "", it.get("name") or "", it.get("type") or ""))
        except DataError as exc:
            if first_error is not None:
                raise exc from None
    results, seen = [], set()
    for code, name, typ in items:
        kind = _kind_from_type(typ)
        if not kind:
            continue
        try:
            sym = from_tencent(code)
        except SymbolError:
            continue
        if sym.canonical in seen:
            continue
        seen.add(sym.canonical)
        if sym.market == "US" and "." in code[2:]:
            _us_full_code.setdefault(sym.code, code[2:].upper())
        results.append({"symbol": sym.canonical, "name": name, "market": sym.market, "kind": kind})
        if len(results) >= limit:
            break
    return results


# ------------------------------------------------------------------ 新闻 ----

def stock_news(sym: Symbol, limit: int = 20) -> list[dict]:
    code = _kline_code(sym)
    data = http.get_json(NEWS_URL, params={"page": 1, "symbol": code, "n": min(limit, 50), "type": 2})
    rows = ((data.get("data") or {}).get("data") or []) if isinstance(data, dict) else []
    out = []
    for r in rows[:limit]:
        title = (r.get("title") or "").strip()
        if not title:
            continue
        out.append({
            "title": title,
            "time": r.get("time"),
            "source": r.get("src") or "腾讯自选股",
            "summary": (r.get("summary") or "").strip(),
            "url": r.get("url"),
            "provider": "tencent",
        })
    return out


# ------------------------------------------------------------------ 分时 ----

def minute_series(sym: Symbol) -> dict:
    """当日分时：[{time:'0930', price, volume(累计,股)}]"""
    code = _kline_code(sym)
    data = http.get_json(MINUTE_URL, params={"code": code})
    node = ((data.get("data") or {}).get(code) or {}) if isinstance(data, dict) else {}
    inner = node.get("data") or {}
    rows = inner.get("data") or []
    day = inner.get("date")
    vol_mult = _volume_mult(sym)
    points = []
    for line in rows:
        seg = str(line).split(" ")
        if len(seg) < 3:
            continue
        try:
            points.append({"time": seg[0], "price": float(seg[1]), "volume": float(seg[2]) * vol_mult})
        except ValueError:
            continue
    return {"date": day, "points": points}


# ---------------------------------------------------------------- 排行榜 ----
# 腾讯网页版行情中心用的排行榜接口，没有公开文档，下面是 2026-12-03 实测出来的规矩：
# - A 股：getBoardRankList?board_code=aStock（全部 A 股）/ kcb / cyb / 指数代码（sh000300 等，返回成分股）。
#   aStock 一页最多 200 只；cyb 一页超过 50 就报 "count too large"（所以创业板、科创板从 aStock 里按类型挑）。
#   指数代码只返回 10 个基本字段（没有估值、近 N 日涨跌、资金流向），只能用来取成分股名单。
#   sort_type 用 marketValue（全部 A 股）或 price（指数）：翻页期间排名变动小，不容易漏或重。
# - 港股：getList?board_type=main，一页最多 20 只；要得更多时只给 20 只、total 也变成 20（不报错）。
# - 美股：getList 的路径存在，试过的 board_type 都返回空，不支持。
# 单位（拿同一只股票的 qt.gtimg.cn 行情逐项核对过）：A 股成交量是手、成交额和主力资金是万元；
# 港股成交量是股、成交额是港元；市值都是亿。近 N 日、年初至今、52 周涨跌幅是含分红的复权口径，
# 结束于最新价（盘中就是现价）。
RANK_PAGE = {"CN": 200, "HK": 20}
RANK_FIELDS = {
    # 接口字段: (内部名, 乘数)
    "zxj": ("price", 1.0), "zd": ("change", 1.0), "zdf": ("change_pct", 1.0), "zf": ("amplitude_pct", 1.0),
    "hsl": ("turnover_pct", 1.0), "lb": ("volume_ratio", 1.0), "pe_ttm": ("pe_ttm", 1.0), "pn": ("pb", 1.0),
    "zsz": ("market_cap", 1e8), "ltsz": ("float_market_cap", 1e8), "speed": ("speed_pct", 1.0),
    "zdf_d5": ("chg_5d_pct", 1.0), "zdf_d10": ("chg_10d_pct", 1.0), "zdf_d20": ("chg_20d_pct", 1.0),
    "zdf_d60": ("chg_60d_pct", 1.0), "zdf_y": ("chg_ytd_pct", 1.0), "zdf_w52": ("chg_52w_pct", 1.0),
}
_CN_MONEY = {"turnover": "amount", "zljlr": "main_net_inflow", "zllr": "main_inflow", "zllc": "main_outflow"}
_CN_BOARD = {"GP-A": "主板", "GP-A-CYB": "创业板", "GP-A-KCB": "科创板"}


def rank_page(market: str, board: str, offset: int, count: int, sort: str) -> tuple[list[dict], int]:
    """排行榜的一页，返回 (原始行, 接口说的总数)。接口报错或格式不对时抛 DataError，不自动重试。"""
    if market == "CN":
        params = {"_appver": "11.17.0", "board_code": board}
    elif market == "HK":
        params = {"board_type": board}
    else:
        raise DataError(f"{market} 没有排行榜接口")
    params.update({"sort_type": sort, "direct": "down", "offset": offset, "count": count})
    data = http.get_json(RANK_URL[market], params=params, timeout=8, retries=0)
    if not isinstance(data, dict) or data.get("code") not in (0, "0"):
        msg = data.get("msg") if isinstance(data, dict) else ""
        raise DataError(f"腾讯排行榜接口返回错误：{str(msg)[:80] or '格式不对'}")
    payload = data.get("data")
    if not isinstance(payload, dict) or not isinstance(payload.get("rank_list"), list):
        raise DataError("腾讯排行榜接口返回的格式不对")
    try:
        total = int(payload.get("total") or 0)
    except (TypeError, ValueError):
        raise DataError("腾讯排行榜接口返回的总数不对") from None
    return [r for r in payload["rank_list"] if isinstance(r, dict)], total


def _rank_num(row: dict, key: str) -> float | None:
    v = row.get(key)
    if v in (None, "", "-", "--"):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def parse_rank_row(market: str, row: dict) -> dict | None:
    """排行榜的一行 -> 统一字段（金额：元，成交量：股，百分比：百分数）。认不出代码的返回 None。"""
    try:
        sym = from_tencent(str(row.get("code") or ""))
    except SymbolError:
        return None
    if sym.market != market:
        return None
    out: dict = {"symbol": sym.canonical, "name": str(row.get("name") or "").strip(), "market": market,
                 "kind": sym.kind, "suspended": str(row.get("state") or "").upper() == "S"}
    for src, (key, mult) in RANK_FIELDS.items():
        v = _rank_num(row, src)
        out[key] = v * mult if v is not None else None
    vol = _rank_num(row, "volume")
    if market == "CN":
        out["volume"] = vol * 100 if vol is not None else None              # 手 -> 股
        for src, key in _CN_MONEY.items():
            v = _rank_num(row, src)
            out[key] = v * 1e4 if v is not None else None                    # 万元 -> 元
        in5, out5 = _rank_num(row, "zllr_d5"), _rank_num(row, "zllc_d5")
        out["main_net_inflow_5d"] = (in5 - out5) * 1e4 if in5 is not None and out5 is not None else None
        amount, net = out.get("amount"), out.get("main_net_inflow")
        out["main_net_ratio_pct"] = net / amount * 100 if amount and net is not None else None
        out["board"] = "北交所" if sym.exchange == "BJ" else _CN_BOARD.get(str(row.get("stock_type") or ""), "主板")
    else:
        out["volume"] = vol
        out["amount"] = _rank_num(row, "turnover")
        out.update(dict.fromkeys(("main_net_inflow", "main_inflow", "main_outflow", "main_net_inflow_5d",
                                  "main_net_ratio_pct")))      # 港股的排行榜没有资金流向
        out["board"] = "主板"
    if out.get("volume") == 0:
        out["suspended"] = True                       # 没有成交量：停牌，或者当天一笔都没成交
    return out


# ============================================================ 终端版行情模块用到的新接口（2026-12-08）====
# 下面都是新加的函数，上面的函数一个没改（iPhone 版照着上面的行为写了对照测试）。规矩都是 2026-12-08 实测的：
# - 排行榜 getBoardRankList / getList 的 direct 可以是 up（从低到高，跌幅榜用）；sort_type 用过的有
#   priceRatio（涨跌幅）、turnover（成交额）、marketValue、price。
# - 板块 rank/pt/getRank：board_type = hy（申万一级行业，31 个）/ hy2（申万二级，124 个）/ gn（概念，811 个）/
#   dy（地域，31 个），一页最多 200 个。字段和个股的排行榜一样（成交额万元、市值亿元），另有 zgb（上涨家数/总家数，
#   拿国防军工的 137 只成分股逐只数过）和 lzg（领涨股）。板块代码（pt01801740）拿去 getBoardRankList 的
#   board_code 就是成分股，一页 200 只。
# - 分钟 K 线 kline/mkline：param = 代码,m5,,根数；m1 / m5 / m15 / m30 / m60，一次最多 320 根（要 2000 也只给 320），
#   每根 [结束时刻 YYYYMMDDHHMM, 开, 收, 高, 低, 量, {}, 换手率‱]；成交量的单位和日 K 一样（A 股手、科创板股，
#   拿当天各根加起来和行情里的成交量对过）。只有 A 股（含指数、ETF）：港股、美股回 param error。
# - 五日分时 day/query：五个交易日每分钟一个点 "HHMM 价格 累计量 累计额"，每天带 prec（昨收）；港股、A 股可以，美股不行。

SECTOR_URL = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank"
MKLINE_URL = "https://ifzq.gtimg.cn/appstock/app/kline/mkline"
FIVE_DAY_URL = "https://web.ifzq.gtimg.cn/appstock/app/day/query"

SECTOR_KINDS = {"hy": "申万一级行业", "hy2": "申万二级行业", "gn": "概念板块", "dy": "地域板块"}
SECTOR_PAGE = 200
MKLINE_PERIODS = {1: "m1", 5: "m5", 15: "m15", 30: "m30", 60: "m60"}
MKLINE_MAX = 320


def _api_error(source: str, message: str) -> DataError:
    """接口回了"成功"，内容却不对：记进数据源健康表，再交给调用方报错。"""
    from . import health
    health.report(source, ok=False, error=message)
    return DataError(message)


def rank_list(market: str, board: str, sort: str, direct: str, offset: int = 0, count: int = 20) -> tuple[list[dict], int]:
    """排行榜的一页，可以指定方向（rank_page 固定是从高到低）。返回 (原始行, 接口说的总数)。不自动重试。

    direct：down 从高到低、up 从低到高。A 股 board 用 aStock 或板块代码（pt…），港股用 main。
    """
    if direct not in ("down", "up"):
        raise ValueError("direct 只能是 down 或 up")
    if market == "CN":
        params = {"_appver": "11.17.0", "board_code": board}
    elif market == "HK":
        params = {"board_type": board}
    else:
        raise DataError(f"{market} 没有排行榜接口")
    params.update({"sort_type": sort, "direct": direct, "offset": offset, "count": count})
    data = http.get_json(RANK_URL[market], params=params, timeout=8, retries=0)
    return _rank_payload(data, "tencent_rank", "腾讯排行榜接口")


def _rank_payload(data, source: str, what: str) -> tuple[list[dict], int]:
    if not isinstance(data, dict) or data.get("code") not in (0, "0"):
        msg = data.get("msg") if isinstance(data, dict) else ""
        raise _api_error(source, f"{what}返回错误：{str(msg)[:80] or '格式不对'}")
    payload = data.get("data")
    if not isinstance(payload, dict) or not isinstance(payload.get("rank_list"), list):
        raise _api_error(source, f"{what}返回的格式不对")
    try:
        total = int(payload.get("total") or 0)
    except (TypeError, ValueError):
        raise _api_error(source, f"{what}返回的总数不对") from None
    return [r for r in payload["rank_list"] if isinstance(r, dict)], total


def sector_page(kind: str, offset: int = 0, count: int = SECTOR_PAGE, sort: str = "priceRatio",
                direct: str = "down") -> tuple[list[dict], int]:
    """板块排行的一页（原始行, 总数）。kind 见 SECTOR_KINDS。"""
    if kind not in SECTOR_KINDS:
        raise ValueError(f"板块类型只能是 {'、'.join(SECTOR_KINDS)}")
    data = http.get_json(SECTOR_URL, params={"board_type": kind, "sort_type": sort, "direct": direct,
                                             "offset": offset, "count": count}, timeout=8, retries=0)
    return _rank_payload(data, "tencent_rank", "腾讯板块接口")


def _wan(row: dict, key: str) -> float | None:
    v = _rank_num(row, key)
    return v * 1e4 if v is not None else None


def parse_sector_row(kind: str, row: dict) -> dict | None:
    """板块的一行 -> 统一字段（金额：元，百分比：百分数）。代码不像板块（pt 开头）的返回 None。"""
    code = str(row.get("code") or "")
    name = str(row.get("name") or "").strip()
    if not code.startswith("pt") or not name:
        return None
    up = total = None
    zgb = str(row.get("zgb") or "")
    if "/" in zgb:
        a, _, b = zgb.partition("/")
        try:
            up, total = int(a), int(b)
        except ValueError:
            up = total = None
    leader = row.get("lzg") if isinstance(row.get("lzg"), dict) else None
    lead = None
    if leader:
        try:
            lead = {"symbol": from_tencent(str(leader.get("code") or "")).canonical,
                    "name": str(leader.get("name") or "").strip(),
                    "change_pct": _rank_num(leader, "zdf"), "price": _rank_num(leader, "zxj")}
        except SymbolError:
            lead = None
    cap = _rank_num(row, "zsz")
    flt = _rank_num(row, "ltsz")
    return {
        "code": code, "name": name, "kind": kind, "kind_name": SECTOR_KINDS.get(kind, kind),
        "level": _rank_num(row, "zxj"), "change": _rank_num(row, "zd"), "change_pct": _rank_num(row, "zdf"),
        "amount": _wan(row, "turnover"), "turnover_pct": _rank_num(row, "hsl"), "volume_ratio": _rank_num(row, "lb"),
        "market_cap": cap * 1e8 if cap is not None else None,
        "float_market_cap": flt * 1e8 if flt is not None else None,
        "up_count": up, "member_count": total, "leader": lead,
        "main_net_inflow": _wan(row, "zljlr"), "main_net_inflow_5d": _wan(row, "zljlr_d5"),
        "chg_5d_pct": _rank_num(row, "zdf_d5"), "chg_20d_pct": _rank_num(row, "zdf_d20"),
        "chg_60d_pct": _rank_num(row, "zdf_d60"), "chg_ytd_pct": _rank_num(row, "zdf_y"),
        "chg_52w_pct": _rank_num(row, "zdf_w52"),
    }


def board_members_page(board_code: str, offset: int = 0, count: int = 200,
                       sort: str = "priceRatio") -> tuple[list[dict], int]:
    """一个板块（pt…）的成分股，一页（原始行, 总数）。行和 A 股排行榜一样，用 parse_rank_row("CN", …) 解析。"""
    if not re.fullmatch(r"pt[0-9A-Za-z]{4,12}", board_code or ""):
        raise ValueError("板块代码不对")
    return rank_list("CN", board_code, sort, "down", offset, count)


def minute_kline(sym: Symbol, period: int, count: int = MKLINE_MAX) -> dict:
    """A 股分钟 K 线（不复权），最近 count 根（最多 320）。

    返回 {"rows": [[结束时刻 "YYYYMMDDHHMM", 开, 高, 低, 收, 量(股)]], "prev_close": 最近一天的昨收或 None}。
    """
    if sym.market != "CN":
        raise DataError("腾讯的分钟 K 线只有 A 股（港股、美股回 param error）")
    if period not in MKLINE_PERIODS:
        raise ValueError(f"分钟 K 线的周期只能是 {'、'.join(str(p) for p in MKLINE_PERIODS)}")
    code = sym.tencent
    key = MKLINE_PERIODS[period]
    data = http.get_json(MKLINE_URL, params={"param": f"{code},{key},,{max(1, min(int(count), MKLINE_MAX))}"},
                         timeout=7)
    if not isinstance(data, dict) or data.get("code") not in (0, "0"):
        msg = data.get("msg") if isinstance(data, dict) else ""
        raise _api_error("tencent_mkline", f"腾讯分钟 K 线接口返回错误：{str(msg)[:80] or '格式不对'}")
    node = (data.get("data") or {}).get(code) if isinstance(data.get("data"), dict) else None
    if not isinstance(node, dict) or not isinstance(node.get(key), list):
        raise _api_error("tencent_mkline", "腾讯分钟 K 线接口返回的格式不对（没有 K 线）")
    mult = _volume_mult(sym)
    rows, bad = [], 0
    for r in node[key]:
        try:
            stamp = str(r[0])
            datetime.strptime(stamp, "%Y%m%d%H%M")
            o, c, h, l, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
        except (TypeError, ValueError, IndexError):
            bad += 1
            continue
        if min(o, c, h, l) <= 0:
            bad += 1
            continue
        rows.append([stamp, o, h, l, c, v * mult])
    if node[key] and not rows:
        raise _api_error("tencent_mkline", "腾讯分钟 K 线的字段变了，一根都解析不出来")
    try:
        prev = float(node.get("prec")) if node.get("prec") not in (None, "") else None
    except (TypeError, ValueError):
        prev = None
    return {"rows": rows, "prev_close": prev, "skipped": bad}


def five_day_minutes(sym: Symbol) -> list[dict]:
    """五个交易日的分时（每分钟一个点），旧的在前。

    返回 [{"date": "YYYY-MM-DD", "prev_close": 昨收或 None, "points": [("HHMM", 价格, 累计量(股), 累计额)]}]。
    港股、A 股可以；美股回 param error。
    """
    if sym.market == "US":
        raise DataError("腾讯的五日分时没有美股")
    code = sym.tencent
    data = http.get_json(FIVE_DAY_URL, params={"code": code}, timeout=8)
    if not isinstance(data, dict) or data.get("code") not in (0, "0"):
        msg = data.get("msg") if isinstance(data, dict) else ""
        raise _api_error("tencent_kline", f"腾讯五日分时接口返回错误：{str(msg)[:80] or '格式不对'}")
    node = (data.get("data") or {}).get(code) if isinstance(data.get("data"), dict) else None
    days = node.get("data") if isinstance(node, dict) else None
    if not isinstance(days, list):
        raise _api_error("tencent_kline", "腾讯五日分时接口返回的格式不对")
    mult = _volume_mult(sym)
    out = []
    for day in days:
        if not isinstance(day, dict):
            continue
        try:
            d = datetime.strptime(str(day.get("date")), "%Y%m%d").date().isoformat()
        except ValueError:
            continue
        points = []
        for line in day.get("data") or []:
            seg = str(line).split()
            if len(seg) < 3 or not re.fullmatch(r"\d{4}", seg[0]):
                continue
            try:
                points.append((seg[0], float(seg[1]), float(seg[2]) * mult, float(seg[3]) if len(seg) > 3 else None))
            except ValueError:
                continue
        try:
            prev = float(day.get("prec")) if day.get("prec") not in (None, "") else None
        except (TypeError, ValueError):
            prev = None
        out.append({"date": d, "prev_close": prev, "points": points})
    out.sort(key=lambda x: x["date"])
    if days and not any(d["points"] for d in out):
        raise _api_error("tencent_kline", "腾讯五日分时的字段变了，一个点都解析不出来")
    return out


# ============================================================ 分笔成交、五档盘口（2026-12-08 晚，订单流用）====
# 腾讯网页版"分笔成交明细"的接口，没有公开文档，下面是 2026-12-08 实测的规矩：
# - stock.gtimg.cn/data/index.php?appn=detail&action=timeline&c=sh600519
#   -> v_detail_time_sh600519=[20261208,"09:25:00~09:33:24|09:33:27~09:36:54|…"]：当天（休市时是最近一个交易日）
#   一共几页、每页的起止时刻（贵州茅台那天 62 页，最后一页到 15:14:35）；
# - …&action=data&c=sh600519&p=页号 -> v_detail_data_sh600519=[页号,"序号/时刻/价/比上一笔/量/额/方向|…"]：
#   每页 70 笔，序号从 0 连续（第 40 页从 2800 起），页号超出回空串；
# - 方向：B 外盘（主动买）、S 内盘（主动卖）、M 中性（分不出来）；
# - 量的单位是手：主板、创业板（000001：11066 × 12.16 × 100 = 成交额），科创板在这里也是手（688981：2253 × 128 × 100 ≈ 成交额），
#   和日 K、行情里科创板是股不一样。所以按每页的"成交额 ÷（价 × 量）"判断是 100 还是 1，不按代码猜；
# - 这是交易所行情里每 3 秒左右一笔的分笔（快照之间的成交合在一起），不是逐笔委托、逐笔成交；
# - 只有 A 股（含 ETF）：港股回空串，美股不支持。
DETAIL_URL = "https://stock.gtimg.cn/data/index.php"
DETAIL_PAGE = 70
DETAIL_SIDES = {"B": "buy", "S": "sell", "M": "neutral"}
_DETAIL_RE = re.compile(r'=\s*\[\s*(\d+)\s*,\s*"(.*)"\s*\]', re.S)


def _detail_code(sym: Symbol) -> str:
    if sym.market != "CN":
        raise DataError("分笔成交只有 A 股（腾讯的接口不给港股、美股）")
    return sym.tencent


def parse_detail_timeline(body: str) -> dict:
    """分笔的目录 -> {"day": "YYYY-MM-DD", "pages": [("09:25:00", "09:33:24"), …]}。没有数据时 day 为 None。"""
    m = _DETAIL_RE.search(body or "")
    if not m:
        return {"day": None, "pages": []}
    raw = m.group(1)
    day = f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}" if len(raw) == 8 else None
    pages = []
    for part in m.group(2).split("|"):
        a, _, b = part.partition("~")
        if a and b:
            pages.append((a, b))
    return {"day": day, "pages": pages}


def parse_detail_page(body: str) -> dict:
    """分笔的一页 -> {"page", "rows": [{seq, time, price, volume（股）, amount（元）, side}], "lot": 100 或 1}。空页 rows 为 []。"""
    m = _DETAIL_RE.search(body or "")
    if not m:
        return {"page": None, "rows": [], "lot": None}
    raw = []
    for part in m.group(2).split("|"):
        f = part.split("/")
        if len(f) < 7:
            continue
        try:
            raw.append((int(f[0]), f[1], float(f[2]), float(f[4]), float(f[5]), DETAIL_SIDES.get(f[6], "neutral")))
        except ValueError:
            continue
    ratios = sorted(amt / (price * vol) for _, _, price, vol, amt, _ in raw if price > 0 and vol > 0 and amt > 0)
    lot = None
    if ratios:
        mid = ratios[len(ratios) // 2]
        lot = 100 if mid > 10 else 1
    rows = [{"seq": seq, "time": t, "price": price, "volume": vol * (lot or 1), "amount": amt, "side": side}
            for seq, t, price, vol, amt, side in raw]
    return {"page": int(m.group(1)), "rows": rows, "lot": lot}


def detail_timeline(sym: Symbol) -> dict:
    code = _detail_code(sym)
    resp = http.get(DETAIL_URL, params={"appn": "detail", "action": "timeline", "c": code})
    return parse_detail_timeline(resp.text)


def detail_page(sym: Symbol, page: int) -> dict:
    code = _detail_code(sym)
    resp = http.get(DETAIL_URL, params={"appn": "detail", "action": "data", "c": code, "p": str(int(page))})
    out = parse_detail_page(resp.text)
    if out["rows"] and out["page"] != int(page):
        raise _api_error("tencent_detail", f"分笔第 {page} 页回来的页号是 {out['page']}，接口可能改了")
    return out


def parse_order_book(body: str, sym: Symbol) -> dict:
    """行情串（qt.gtimg.cn）里的五档：第 9~18 项买一到买五（价、量），第 19~28 项卖一到卖五；第 7、8 项外盘、内盘。量换成股。"""
    f = body.split("~")
    if len(f) < 30:
        raise _api_error("tencent_quote", "行情里没有五档盘口")
    mult = _volume_mult(sym)

    def num(i):
        try:
            v = float(f[i])
        except (ValueError, IndexError):
            return None
        return v if v == v and v not in (float("inf"), float("-inf")) else None

    bids = [{"price": num(9 + 2 * k), "volume": (num(10 + 2 * k) or 0.0) * mult} for k in range(5)]
    asks = [{"price": num(19 + 2 * k), "volume": (num(20 + 2 * k) or 0.0) * mult} for k in range(5)]
    outer, inner = num(7), num(8)
    return {"bids": [b for b in bids if b["price"]], "asks": [a for a in asks if a["price"]],
            "outer": outer * mult if outer is not None else None, "inner": inner * mult if inner is not None else None,
            "price": num(3), "prev_close": num(4)}


def order_book(sym: Symbol) -> dict:
    """A 股五档（行情快照，几秒一更新）。"""
    if sym.market != "CN":
        raise DataError("五档盘口只有 A 股：港股、美股的买卖盘腾讯的免费行情里没有")
    resp = http.get(QUOTE_URL + sym.tencent, encoding="gbk")
    text = resp.text
    start, end = text.find('"'), text.rfind('"')
    if start < 0 or end <= start:
        raise _api_error("tencent_quote", "行情里没有这只股票")
    return parse_order_book(text[start + 1:end], sym)
