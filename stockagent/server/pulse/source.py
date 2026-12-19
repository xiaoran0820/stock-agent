"""盘面用到的公开接口（东方财富；板块排行是腾讯财经的）：取数、核对格式、换成统一的字段（金额一律元，百分比是百分数）。

都没有公开文档，下面是 2026-12-19（周六，最近一个交易日是 12-18）联网看的，样本在 tests/pulse_samples/：

涨停、炸板、跌停、昨日涨停四个池子（push2ex.eastmoney.com，东方财富「涨停板行情」页用的）
  `/getTopicZTPool`（涨停）、`/getTopicZBPool`（炸板：盘中碰过涨停、收盘没封住）、`/getTopicDTPool`（跌停）、
  `/getYesterdayZTPool`（上一个交易日涨停的，带它们这一天的表现），参数 `ut`（网页里带的公开参数）、
  `dpt=wz.ztzt`、`Pageindex=0`、`pagesize=10000`（一页取完）、`sort`、`date=YYYYMMDD`。
  - 返回 `{"rc": 0, "data": {"tc": 总数, "qdate": 东方财富眼里最近的交易日, "pool": [...]}}`；
  - 只给最近一段：12-04 有、11-27 没有（大约最近两三周的交易日）。没有的日子回 `tc: 0`、`pool: []`；
  - 日期是周末时给的是最近一个交易日的数（12-19 查到的就是 12-18 的），`qdate` 一律是最近的交易日，
    不是这份数的日期——所以要的日子比 `qdate` 晚，就当"那天的还没有"，不拿别的日子的数顶上；
  - 价格是 `p` / `ztp` 乘了 1000 的整数；`zdp` 涨跌幅（%）；`amount` 成交额、`ltsz` 流通市值、`tshare` 总市值、
    `fund` 封板资金（涨停池）或封单资金（跌停池）、`fba` 板上成交额，都是元；`hs` 换手率（%）；
    `fbt` / `lbt` 首次 / 最后封板时间，写成 92500 这样的时分秒；`lbc` 连板数；`zbc` 炸板次数（开板几次）；
    `zttj` = {"days": x, "ct": y}，"x 天 y 板"；`hybk` 东方财富的行业名（常被截成 4 个字）；
    跌停池的 `days` 连续跌停天数、`oc` 开板次数、`pe` 动态市盈率；昨日涨停池的 `ylbc` / `yfbt` 是上一个交易日的
    连板数、首次封板时间，`p`、`zdp` 是这一天的；`zf` 振幅、`zs` 涨速（%）。
  - `m` 是东方财富的市场号（0 深、1 沪），北交所的也是 0，所以交易所按代码段认（`markets.parse_symbol`）。
  - 核对过：12-18 的昨日涨停池正好是 12-17 的涨停池（48 只、连板数一一对上）；12-18 连板的都在昨日涨停池里。

龙虎榜（datacenter-web.eastmoney.com，事件日历已经在用的同一个数据中心，取法见 data/eastmoney.py）
  - `RPT_DAILYBILLBOARD_DETAILSNEW`：每天上榜的记录。一只股票一天可以因为几条原因各上一次榜（`EXPLANATION`，
    每条一个 `TRADE_ID`）；单日的几条原因金额相同，"连续三个交易日""严重异常期间"这类多日的原因金额是那几天的。
    `BILLBOARD_BUY_AMT` / `SELL_AMT` / `NET_AMT` 是榜上席位的买入、卖出、净买额，`ACCUM_AMOUNT` 是这只股票的总成交额。
    `EXPLAIN`（"3 家机构卖出，成功率 8.30%"这类东方财富自己的解读）不取。`SECURITY_TYPE_CODE` 058 开头的是股票，
    12-18 那天还有一只可转债（060），不列。
  - `RPT_BILLBOARD_DAILYDETAILSBUY` / `SELL`：一只股票一天的买入、卖出前五席位，按 `TRADE_ID` 分条；
    `TOTAL_BUYRIO` / `TOTAL_SELLRIO` 是这个席位的买入、卖出额占那条记录总成交额的比例（0~1，拿 12-18 的
    002630 逐条除过）。`RISE_PROBABILITY_3DAY` 这类"上榜后上涨概率"不取。
    "严重异常期间"那种记录的席位是投资者类别（机构投资者、自然人、中小投资者……），不是营业部。

个股资金流向（push2his.eastmoney.com）
  - 按日 `/api/qt/stock/fflow/daykline/get`：`secid` = 市场号.代码（沪 1，深和北交所 0），`klt=101`、`lmt=0`
    给最近 120 个交易日；每行 "日期,主力,小单,中单,大单,超大单,主力净占比,小单…,中单…,大单…,超大单净占比,收盘价,涨跌幅,0,0"，
    净额是元、净占比是 %。拿 000721 的 120 天核对过：主力 = 大单 + 超大单（每天都对），四档加起来每天差不到 20 元
    （每笔成交都有买卖两方，这一档的流入就是别的档的流出）。名字照东方财富给的，除权那天带 XD 之类的前缀。
  - 12-19 下午这台主机前后被访问了十次左右（录样本、在页面上试），16:30（北京时间）前后开始连上就断开、什么都不回
    （requests 报 ConnectionError，curl 报 Empty reply），之后没有再试；页面上照实写"连不上"和两种可能。

板块资金流向（腾讯财经的板块排行，行情模块的热力图也在用，取法见 data/tencent.py 的 sector_page）
  - 本来照方案用东方财富的板块排行（push2.eastmoney.com/api/qt/clist/get，`fs=m:90+t:2` 行业、`m:90+t:3` 概念，
    能分四档，f111 是行业级别：2 / 4 / 8 = 一 / 二 / 三级）。12-19 从这台电脑访问时它先 302 转到 push2delay，
    15:51（北京时间）前后两分钟里取了十来次（每次隔 2 秒）以后开始回 HTTP 502，过了半个多小时再试一次还是 502；
    CLAUDE.md 也记着 push2 的 K 线接口限流严重、没有用。所以板块改用腾讯的：申万一级（hy，31 个）、二级（hy2，124 个）
    一次取完，概念（gn，811 个）一页 200 个、翻 5 页（这个接口不能按主力净流入排序，回"sort_type error"，取全了自己排）。
  - 字段（万元，换成元）：zljlr 主力净流入、zllr 主力流入、zllc 主力流出、zljlr_d5 / zljlr_d20 近 5 / 20 日主力净流入，
    turnover 成交额；只有主力，没有超大单、大单、中单、小单四档。两家的"主力"分档不同：12-18 的公用事业
    腾讯 12.52 亿、东方财富 12.65 亿，排名大体一样，数对不上。

节奏：每台主机两次请求至少隔 1 秒，被拒只发一次就停（`retries=0`），由页面写明原因、让人自己重试。

不复制任何一家的代码；网址和字段是从东方财富网页的请求里看到的。
"""

from __future__ import annotations

import re
import threading
import time
from datetime import date, datetime
from urllib.parse import urlsplit

from ...data import eastmoney as em
from ...data import health, http, tencent
from ...data.http import DataError
from ...markets import Symbol, SymbolError, parse_symbol

# ---------------------------------------------------------------- 节奏 ----
MIN_INTERVAL = 1.0                  # 同一台主机两次请求至少隔这么久（秒）；数据中心那台另由 data/eastmoney.py 管，也是 1 秒
_pace_lock = threading.Lock()
_last: dict[str, float] = {}


def _pace(url: str) -> None:
    host = urlsplit(url).hostname or ""
    with _pace_lock:
        now = time.monotonic()
        wait = _last.get(host, 0.0) + MIN_INTERVAL - now
        _last[host] = now + max(0.0, wait)
    if wait > 0:
        time.sleep(wait)


def _fail(url: str, message: str) -> DataError:
    """请求本身成功、内容不对：记进数据源的健康表，再交给调用方。"""
    health.report(health.source_of(url), ok=False, error=message)
    return DataError(message)


_REFUSED = re.compile(r"HTTP (429|502|503)\b")
_NO_CONNECT = re.compile(r"无法连接数据源 (\S+)：(\w+)")


def _refused(exc: DataError, who: str, what: str) -> DataError:
    """被拒（429 / 502 / 503）、连不上照实说，别的错误原样带上。只发一次，不换请求头、不换地址去绕（docs/terminal-plan.md 8.11）。

    连不上的一种是对方连上就断开、什么都不回：2026-12-19 下午 push2his 在十来次请求以后就这样（curl 报 Empty reply），
    分不清是网络还是被拒，两种都说。
    """
    text = str(exc)
    m = _REFUSED.search(text)
    if m:
        return DataError(f"{who}的{what}接口暂时不给数（HTTP {m.group(1)}，多半是请求太密被拒了），过几分钟再试")
    m = _NO_CONNECT.search(text)
    if m:
        return DataError(f"{what}没取到：连不上{who}（{m.group(1)}，{m.group(2)}）。可能是网络断了，"
                         "也可能是请求太密被对方断开了，过几分钟再试")
    return DataError(f"{what}没取到：{text}")


def _get_json(url: str, params: dict, what: str):
    _pace(url)
    try:
        return http.get_json(url, params=params, timeout=10, retries=0)
    except DataError as exc:
        raise _refused(exc, "东方财富", what) from None


# ---------------------------------------------------------------- 小工具 ----
def num(v) -> float | None:
    """接口里的数：'-'、空、不是数的都当没有。"""
    if v is None or v == "" or v == "-" or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def rnd(v, digits: int = 2) -> float | None:
    x = num(v)
    return round(x, digits) if x is not None else None


def hms(v) -> str | None:
    """92500 -> "09:25:00"；不是时分秒的给 None。"""
    x = num(v)
    if x is None or x < 0:
        return None
    n = int(x)
    hh, mm, ss = n // 10000, n // 100 % 100, n % 100
    if hh > 23 or mm > 59 or ss > 59:
        return None
    return f"{hh:02d}:{mm:02d}:{ss:02d}"


def a_share(code) -> Symbol | None:
    """6 位代码 -> A 股的 Symbol；认不出、不是 A 股的给 None。"""
    text = str(code or "").strip()
    if len(text) != 6 or not text.isdigit():
        return None
    try:
        sym = parse_symbol(text)
    except SymbolError:
        return None
    return sym if sym.market == "CN" else None


def day_text(v) -> str | None:
    text = str(v or "")[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


# ------------------------------------------------------------ 四个池子 ----
POOL_URL = "https://push2ex.eastmoney.com/"
POOL_UT = "7eea3edcaed734bea9cbfc24409ed989"
POOLS = {                       # 种类: (接口, 排序)
    "up": ("getTopicZTPool", "fbt:asc"),
    "broken": ("getTopicZBPool", "fbt:asc"),
    "down": ("getTopicDTPool", "fund:asc"),
    "yesterday": ("getYesterdayZTPool", "zs:desc"),
}
POOL_NAMES = {"up": "涨停池", "broken": "炸板池", "down": "跌停池", "yesterday": "昨日涨停池"}


def _stat(row: dict) -> tuple[int | None, int | None]:
    st = row.get("zttj")
    if not isinstance(st, dict):
        return None, None
    days, ct = num(st.get("days")), num(st.get("ct"))
    return (int(days) if days is not None else None), (int(ct) if ct is not None else None)


def parse_pool_row(kind: str, row: dict) -> dict | None:
    """池子里的一行 -> 统一字段。认不出代码的给 None。"""
    if not isinstance(row, dict):
        return None
    sym = a_share(row.get("c"))
    if sym is None:
        return None
    price = num(row.get("p"))
    stat_days, stat_boards = _stat(row)
    out = {
        "symbol": sym.canonical, "name": str(row.get("n") or "").strip(),
        "price": round(price / 1000, 3) if price is not None else None,
        "change_pct": rnd(row.get("zdp")), "amount": rnd(row.get("amount"), 0),
        "float_cap": rnd(row.get("ltsz"), 0), "total_cap": rnd(row.get("tshare"), 0),
        "turnover_pct": rnd(row.get("hs")), "industry": str(row.get("hybk") or "").strip() or None,
        "stat_days": stat_days, "stat_boards": stat_boards,
    }
    if kind == "up":
        boards = num(row.get("lbc"))
        out.update(boards=int(boards) if boards is not None else 1, first_seal=hms(row.get("fbt")),
                   last_seal=hms(row.get("lbt")), seal_fund=rnd(row.get("fund"), 0),
                   opened=int(num(row.get("zbc")) or 0))
    elif kind == "broken":
        limit = num(row.get("ztp"))
        out.update(limit_price=round(limit / 1000, 3) if limit is not None else None, first_seal=hms(row.get("fbt")),
                   opened=int(num(row.get("zbc")) or 0), amplitude_pct=rnd(row.get("zf")), speed_pct=rnd(row.get("zs")))
    elif kind == "down":
        days = num(row.get("days"))
        out.update(days=int(days) if days is not None else 1, last_seal=hms(row.get("lbt")),
                   seal_fund=rnd(row.get("fund"), 0), board_amount=rnd(row.get("fba"), 0),
                   opened=int(num(row.get("oc")) or 0), pe=rnd(row.get("pe")))
    elif kind == "yesterday":
        limit = num(row.get("ztp"))
        boards = num(row.get("ylbc"))
        out.update(limit_price=round(limit / 1000, 3) if limit is not None else None,
                   y_boards=int(boards) if boards is not None else 1, y_first_seal=hms(row.get("yfbt")),
                   amplitude_pct=rnd(row.get("zf")), speed_pct=rnd(row.get("zs")))
    return out


def parse_pool(kind: str, data, url: str = POOL_URL) -> dict:
    """池子的一次返回 -> {"rows", "total", "latest"}。latest 是东方财富眼里最近的交易日（qdate），不是这份数的日期。"""
    what = POOL_NAMES[kind]
    if not isinstance(data, dict):
        raise _fail(url, f"东方财富{what}返回的格式不对")
    if data.get("rc") not in (0, "0"):
        raise _fail(url, f"东方财富{what}返回错误（rc={str(data.get('rc'))[:12]}）")
    payload = data.get("data")
    if payload is None:                                  # 没有数据时也见过 data 为 null 的写法
        return {"rows": [], "total": 0, "latest": None}
    if not isinstance(payload, dict) or not isinstance(payload.get("pool"), list):
        raise _fail(url, f"东方财富{what}返回的格式不对（没有 pool）")
    total = num(payload.get("tc"))
    raw = payload["pool"]
    if total is not None and int(total) > len(raw):
        raise DataError(f"东方财富{what}没有给全（{len(raw)}/{int(total)} 只），没有用不完整的数")
    rows = [r for r in (parse_pool_row(kind, x) for x in raw) if r]
    latest = None
    q = num(payload.get("qdate"))
    if q is not None:
        try:
            latest = datetime.strptime(str(int(q)), "%Y%m%d").date().isoformat()
        except ValueError:
            latest = None
    return {"rows": rows, "total": len(raw), "latest": latest}


def fetch_pool(kind: str, day: date) -> dict:
    name, sort = POOLS[kind]
    url = POOL_URL + name
    data = _get_json(url, {"ut": POOL_UT, "dpt": "wz.ztzt", "Pageindex": 0, "pagesize": 10000, "sort": sort,
                           "date": day.strftime("%Y%m%d")}, POOL_NAMES[kind])
    return parse_pool(kind, data, url)


# ---------------------------------------------------------------- 龙虎榜 ----
BILLBOARD = ("RPT_DAILYBILLBOARD_DETAILSNEW", "TRADE_DATE",
             "SECURITY_CODE,SECUCODE,SECURITY_NAME_ABBR,TRADE_DATE,EXPLANATION,CLOSE_PRICE,CHANGE_RATE,"
             "BILLBOARD_NET_AMT,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT,BILLBOARD_DEAL_AMT,ACCUM_AMOUNT,DEAL_NET_RATIO,"
             "DEAL_AMOUNT_RATIO,TURNOVERRATE,FREE_MARKET_CAP,TRADE_ID,SECURITY_TYPE_CODE,TRADE_MARKET")
_SEAT_COLUMNS = ("SECURITY_CODE,SECUCODE,TRADE_DATE,TRADE_ID,EXPLANATION,OPERATEDEPT_CODE,OPERATEDEPT_NAME,"
                 "BUY,SELL,NET,TOTAL_BUYRIO,TOTAL_SELLRIO")
SEATS_BUY = ("RPT_BILLBOARD_DAILYDETAILSBUY", "BUY", _SEAT_COLUMNS)
SEATS_SELL = ("RPT_BILLBOARD_DAILYDETAILSSELL", "SELL", _SEAT_COLUMNS)
MULTI_DAY_WORDS = ("连续", "累计", "期间")         # 上榜原因里有这几个词的，金额是几天合计的


def is_stock_row(row: dict) -> bool:
    return str(row.get("SECURITY_TYPE_CODE") or "").startswith("058")


def parse_billboard_row(row: dict) -> dict | None:
    """龙虎榜的一条记录（一只股票、一条原因）。不是 A 股股票的给 None。"""
    sym = a_share(row.get("SECURITY_CODE"))
    day = day_text(row.get("TRADE_DATE"))
    if sym is None or day is None or not is_stock_row(row):
        return None
    reason = str(row.get("EXPLANATION") or "").strip()
    return {
        "symbol": sym.canonical, "name": str(row.get("SECURITY_NAME_ABBR") or "").strip(), "date": day,
        "reason": reason, "multi_day": any(w in reason for w in MULTI_DAY_WORDS),
        "trade_id": str(row.get("TRADE_ID") or ""),
        "close": rnd(row.get("CLOSE_PRICE"), 3), "change_pct": rnd(row.get("CHANGE_RATE")),
        "turnover_pct": rnd(row.get("TURNOVERRATE")), "float_cap": rnd(row.get("FREE_MARKET_CAP"), 0),
        "buy": rnd(row.get("BILLBOARD_BUY_AMT"), 0), "sell": rnd(row.get("BILLBOARD_SELL_AMT"), 0),
        "net_buy": rnd(row.get("BILLBOARD_NET_AMT"), 0), "deal": rnd(row.get("BILLBOARD_DEAL_AMT"), 0),
        "amount": rnd(row.get("ACCUM_AMOUNT"), 0), "net_ratio_pct": rnd(row.get("DEAL_NET_RATIO")),
        "deal_ratio_pct": rnd(row.get("DEAL_AMOUNT_RATIO")), "board": str(row.get("TRADE_MARKET") or "").strip() or None,
    }


def _quoted_code(code: str) -> str:
    if len(code) != 6 or not code.isdigit():
        raise ValueError("只能查 6 位数字的 A 股代码")
    return f'"{code}"'


def billboard_day(day: date) -> tuple[list[dict], list[str]]:
    """某天的龙虎榜记录 -> (股票的记录, 没列的那几条的名字)。"""
    raw = em.query(BILLBOARD, f"(TRADE_DATE>='{day.isoformat()}')(TRADE_DATE<='{day.isoformat()}')")
    rows, skipped = [], []
    for r in raw:
        x = parse_billboard_row(r)
        if x:
            rows.append(x)
        else:
            skipped.append(str(r.get("SECURITY_NAME_ABBR") or r.get("SECURITY_CODE") or "?").strip())
    return rows, skipped


def billboard_history(code: str, start: date, end: date) -> list[dict]:
    """一只股票在 [start, end] 的龙虎榜记录（新的在前）。"""
    flt = f"(SECURITY_CODE={_quoted_code(code)})(TRADE_DATE>='{start.isoformat()}')(TRADE_DATE<='{end.isoformat()}')"
    rows = [x for x in (parse_billboard_row(r) for r in em.query(BILLBOARD, flt, sort_desc=True)) if x]
    rows.sort(key=lambda x: (x["date"], x["trade_id"]), reverse=True)
    return rows


def parse_seat(row: dict) -> dict | None:
    name = str(row.get("OPERATEDEPT_NAME") or "").strip()
    if not name:
        return None
    buy_ratio, sell_ratio = num(row.get("TOTAL_BUYRIO")), num(row.get("TOTAL_SELLRIO"))
    return {"trade_id": str(row.get("TRADE_ID") or ""), "reason": str(row.get("EXPLANATION") or "").strip(),
            "name": name, "buy": rnd(row.get("BUY"), 0), "sell": rnd(row.get("SELL"), 0), "net": rnd(row.get("NET"), 0),
            "buy_pct": round(buy_ratio * 100, 2) if buy_ratio is not None else None,
            "sell_pct": round(sell_ratio * 100, 2) if sell_ratio is not None else None}


def billboard_seats(day: date, code: str) -> tuple[list[dict], list[dict]]:
    """一只股票一天的买入、卖出前五席位（各条原因的都在里面，按 trade_id 分）-> (买方, 卖方)。"""
    flt = f"(TRADE_DATE='{day.isoformat()}')(SECURITY_CODE={_quoted_code(code)})"
    buy = [x for x in (parse_seat(r) for r in em.query(SEATS_BUY, flt, sort_desc=True)) if x]
    sell = [x for x in (parse_seat(r) for r in em.query(SEATS_SELL, flt, sort_desc=True)) if x]
    return buy, sell


# ---------------------------------------------------------- 板块资金流向 ----
SECTOR_KINDS = {"hy": "申万一级行业", "hy2": "申万二级行业", "gn": "概念板块"}


def _wan(row: dict, key: str) -> float | None:
    x = num(row.get(key))
    return round(x * 1e4, 0) if x is not None else None


def parse_sector(kind: str, row: dict) -> dict | None:
    """腾讯板块排行的一行 -> 盘面用的字段（元、%）。共用的字段交给 tencent.parse_sector_row，这里补主力流入流出和 20 日。"""
    base = tencent.parse_sector_row(kind, row)
    if base is None:
        return None
    amount, main = base.get("amount"), _wan(row, "zljlr")
    lead = base.get("leader")
    return {
        "code": base["code"], "name": base["name"], "change_pct": rnd(base.get("change_pct")),
        "amount": rnd(amount, 0), "main": main, "main_in": _wan(row, "zllr"), "main_out": _wan(row, "zllc"),
        "main_pct": round(main / amount * 100, 2) if main is not None and amount else None,
        "main_5d": _wan(row, "zljlr_d5"), "main_20d": _wan(row, "zljlr_d20"),
        "up_count": base.get("up_count"), "member_count": base.get("member_count"),
        "leader": {"symbol": lead["symbol"], "name": lead["name"], "change_pct": rnd(lead.get("change_pct"))} if lead else None,
    }


def sector_ranking(kind: str) -> dict:
    """一类板块全部取下来，按主力净流入从大到小排 -> {"items", "total"}。取不全就报错，不拿残缺的排。"""
    if kind not in SECTOR_KINDS:
        raise ValueError(f"板块只能是 {'、'.join(SECTOR_KINDS)}")
    def page_at(offset: int) -> tuple[list[dict], int]:
        _pace(tencent.SECTOR_URL)
        try:
            return tencent.sector_page(kind, offset, tencent.SECTOR_PAGE)
        except DataError as exc:
            raise _refused(exc, "腾讯", "板块排行") from None

    rows, total = page_at(0)
    offset = len(rows)
    while offset < total:
        page, again = page_at(offset)
        if again != total:
            raise DataError("取板块时总数前后对不上（数据源可能正在更新），过一会儿再试")
        if not page:
            break
        rows += page
        offset += len(page)
    seen: dict[str, dict] = {}
    for r in rows:
        x = parse_sector(kind, r)
        if x is not None:
            seen.setdefault(x["code"], x)               # 盘中翻页时排名会动，同一个板块可能出现两次
    if len(seen) < total:
        raise DataError(f"{SECTOR_KINDS[kind]}没有取全（{len(seen)}/{total} 个，盘中翻页时排名在动），过一会儿再试")
    items = sorted(seen.values(), key=lambda x: (x["main"] is None, -(x["main"] or 0), x["code"]))
    return {"items": items, "total": total}


# ---------------------------------------------------------- 个股资金流向 ----
FFLOW_DAY_URL = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
FLOW_UT = "b2884a393a59ad64002292a3e90d46a5"
FLOW_COLUMNS = ("date", "main", "small", "medium", "large", "super", "main_pct", "small_pct", "medium_pct",
                "large_pct", "super_pct", "close", "change_pct")


def parse_flow_line(line: str) -> dict | None:
    parts = str(line or "").split(",")
    if len(parts) < len(FLOW_COLUMNS):
        return None
    day = day_text(parts[0])
    if day is None:
        return None
    out: dict = {"date": day}
    for key, text in zip(FLOW_COLUMNS[1:], parts[1:len(FLOW_COLUMNS)]):
        digits = 0 if key in ("main", "small", "medium", "large", "super") else (3 if key == "close" else 2)
        out[key] = rnd(text, digits)
    return out


def parse_stock_flow(data, url: str = FFLOW_DAY_URL) -> dict:
    """个股按日资金流向 -> {"name", "rows"（旧的在前）}。东方财富没有这只股票时 data 是 null。"""
    if not isinstance(data, dict) or data.get("rc") not in (0, "0"):
        raise _fail(url, "东方财富个股资金流向返回的格式不对")
    payload = data.get("data")
    if payload is None:
        raise DataError("东方财富没有这只股票的资金流向（停牌很久、刚上市或者代码不对）")
    if not isinstance(payload, dict) or not isinstance(payload.get("klines"), list):
        raise _fail(url, "东方财富个股资金流向返回的格式不对（没有 klines）")
    rows = [r for r in (parse_flow_line(x) for x in payload["klines"]) if r]
    rows.sort(key=lambda r: r["date"])
    return {"name": str(payload.get("name") or "").strip(), "rows": rows}


def secid(sym: Symbol) -> str:
    return f"{1 if sym.exchange == 'SH' else 0}.{sym.code}"


def stock_flow(sym: Symbol) -> dict:
    data = _get_json(FFLOW_DAY_URL, {"lmt": 0, "klt": 101, "secid": secid(sym), "fields1": "f1,f2,f3,f7",
                                     "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
                                     "ut": FLOW_UT}, "个股资金流向")
    return parse_stock_flow(data)

