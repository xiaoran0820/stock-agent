"""看板里用上登记的数据源（方案 8.7）：打开了才取；没打开时告诉页面"打开哪一家能多看到什么"，页面上一键打开。

照 TalyxTerminal（Apache-2.0）全球看板和加密货币页的做法，代码是自己写的：
- 全球看板：「波动率」（VIX）、「利率」（美国 3 个月、5 年、10 年、30 年期国债收益率）两组来自 Yahoo Finance，
  收益率照 Yahoo 给的数当百分数（2026-12-09 取到的 ^TNX 是 5.004），涨跌用基点（Talyx 的 isYield、bp）；
  「贵金属现货」一组是 Swissquote 买卖价的中间价，涨跌按 Dukascopy 日线里今天（UTC）以前最后一天的收盘价算
  （Talyx 也这样定昨收；它取不到时拿 Yahoo 期货的涨跌幅倒推，这里没做：期货和现货的涨跌不是一回事）。
- 加密货币看板：CoinGecko 的总市值、比特币占比和主流板块（Talyx 的加密货币页有这两样）。Talyx 还用市值画方块图，
  这里的加密货币页没有方块图，改成在表格里加「市值」「市值排名」两列。
接口：GET /api/market/board/global/extras、GET /api/market/board/crypto/extras?part=global|top|categories。
一块取不到只在这一块说一声，看板别的部分照常；慢的不等（全球 EXTRAS_WAIT 秒、昨收 PREV_WAIT 秒），
后台接着取，取到了存在数据源的缓存里，下次刷新就有。
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from ...markets import CN_TZ

# (数据源, 分组, 排在看板的哪一组后面, [(代码, 显示名, 小数位, 是不是收益率)])。分组和品种照 Talyx 的默认分组
GLOBAL_GROUPS = (
    ("yahoo", "波动率", "欧洲", (("^VIX", "标普500 波动率指数（VIX）", 2, False),)),
    ("yahoo", "利率", "波动率", (("^IRX", "美国 3 个月期国债收益率", 3, True), ("^FVX", "美国 5 年期国债收益率", 3, True),
                                ("^TNX", "美国 10 年期国债收益率", 3, True), ("^TYX", "美国 30 年期国债收益率", 3, True))),
    ("precious", "贵金属现货", "商品", (("XAUUSD", "黄金现货", 2, False), ("XAGUSD", "白银现货", 3, False))),
)
ADDS = {"yahoo": "「波动率」「利率」两组", "precious": "黄金、白银的现货价（「贵金属现货」一组）",
        "coingecko": "总市值、比特币占比、主流板块，表格里的市值和市值排名"}
NOTES = {
    "yahoo": "波动率、利率两组来自 Yahoo Finance（延时报价）；收益率是芝加哥期权交易所（Cboe）的美国国债收益率指数，"
             "单位是百分数，涨跌用基点（1 个基点 = 0.01 个百分点）。",
    "precious": "贵金属现货是 Swissquote 报价的买一卖一的中间价（美元 / 盎司），涨跌按 Dukascopy 上一个 UTC 日的收盘价算。",
}
EXTRAS_WAIT = 15.0          # 全球看板的这几组最多等多久（秒）
PREV_WAIT = 5.0             # 贵金属的昨收最多等多久（Dukascopy 这台电脑上连不上时，一个文件要 20 秒才超时）
PREV_TTL = 600.0            # 昨收取到（或没取到）以后多久再取
PREV_MAX_AGE = 4 * 86400    # 昨收那一天离今天超过 4 天（今年的日线文件没更新）就不当昨收
CRYPTO_PARTS = ("global", "top", "categories")

_prev: dict[str, tuple[float, float | None]] = {}       # 代码 → (过期的时刻, 昨收；None 是没取到)
_prev_pending: dict[str, threading.Event] = {}
_prev_lock = threading.Lock()


class ExtrasError(ValueError):
    """请求不对（看板、part 写错了）：400。"""


def _background(fn, *args) -> tuple[threading.Event, dict]:
    """在后台线程里跑 fn（daemon 线程：卡住的请求不拖住退出），返回（做完了的信号，结果）。"""
    done, box = threading.Event(), {}

    def run():
        try:
            box["value"] = fn(*args)
        except Exception as exc:  # noqa: BLE001 —— 交给调用的人看
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=run, daemon=True, name="board-extras").start()
    return done, box


def _iso(ts) -> str | None:
    try:
        return datetime.fromtimestamp(float(ts), CN_TZ).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _offer(hub, pid: str) -> dict:
    v = hub.view(pid)
    return {"provider": pid, "name": v["name"], "adds": ADDS.get(pid, ""), "kind_label": v.get("kind_label"),
            "enabled": v["enabled"], "missing": v["missing"], "unavailable": v["unavailable"]}


def _short(exc: Exception) -> str:
    return str(exc)[:200] or type(exc).__name__


# ------------------------------------------------------------ 贵金属的昨收 ----

def _load_prev(hub, code: str) -> float | None:
    value = None
    try:
        now = time.time()
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        got = hub.bars("precious", code, "1d", int(now) - 14 * 86400, int(now))
        rows = [b for b in got.get("bars") or [] if b[0] < today and b[4]]
        if rows and today - rows[-1][0] <= PREV_MAX_AGE:
            value = float(rows[-1][4])
    except Exception:  # noqa: BLE001 —— 没取到就没有涨跌，原因写在看板的说明里
        value = None
    with _prev_lock:
        _prev[code] = (time.time() + PREV_TTL, value)
        _prev_pending.pop(code, None)
    return value


def metal_prevs(hub, codes) -> dict[str, float | None]:
    """几个贵金属的昨收（Dukascopy 日线里今天以前最后一天的收盘价）：同时开始取，一起最多等 PREV_WAIT 秒；
    没等到的先给 None，后台接着取，取到了（或者确定取不到）记 PREV_TTL 秒。"""
    out: dict[str, float | None] = {}
    waits = []
    now = time.time()
    with _prev_lock:
        for code in codes:
            hit = _prev.get(code)
            if hit and hit[0] > now:
                out[code] = hit[1]
                continue
            pending = _prev_pending.get(code)
            if pending is None:
                pending, _box = _background(_load_prev, hub, code)
                _prev_pending[code] = pending
            waits.append((code, pending))
    deadline = time.monotonic() + PREV_WAIT
    for code, pending in waits:
        pending.wait(max(0.0, deadline - time.monotonic()))
        with _prev_lock:
            hit = _prev.get(code)
        out[code] = hit[1] if hit else None
    return out


# ------------------------------------------------------------ 全球看板 ----

def _row(code: str, label: str, dp: int, is_yield: bool, q: dict, pid: str, prev: float | None = None) -> dict:
    row = {"code": code, "name": label, "source": pid, "dp": dp, "unit": "%" if is_yield else ""}
    price = q.get("price")
    if price is None:
        row["error"] = str(q.get("error") or "没有取到")[:120]
        return row
    prev = q.get("prev_close") if prev is None else prev
    change = round(price - prev, 6) if prev else None
    row.update({"price": price, "change": change, "time": _iso(q.get("time"))})
    if is_yield:                                             # 收益率的涨跌用基点，不算涨跌幅（Talyx 也是）
        row["bp"] = round(change * 100, 1) if change is not None else None
        row["change_pct"] = None
    else:
        row["change_pct"] = round((price / prev - 1) * 100, 2) if prev else None
    if q.get("bid") is not None and q.get("ask") is not None:
        row.update({"bid": q["bid"], "ask": q["ask"]})
    return row


def _provider_groups(hub, pid: str) -> dict:
    """一家数据源的几组：一次取齐这家的所有代码（Yahoo 一只一只取，按它的节奏）。"""
    groups = [g for g in GLOBAL_GROUPS if g[0] == pid]
    codes = [item[0] for g in groups for item in g[3]]
    quotes = dict(zip(codes, hub.quote(pid, codes)["quotes"]))
    notes = [NOTES[pid]] if pid in NOTES else []
    prevs: dict[str, float | None] = {}
    if pid == "precious":
        prevs = metal_prevs(hub, [code for code in codes if quotes[code].get("price") is not None])
        if any(v is None for v in prevs.values()):
            notes.append("贵金属现货这次没有涨跌：Dukascopy 的日线没取到（或者还没更新到最近几天），过几分钟刷新再看。")
    name = hub.view(pid)["name"]
    out = []
    for _pid, group, after, items in groups:
        out.append({"name": group, "after": after, "provider": pid, "source_name": name,
                    "items": [_row(code, label, dp, is_yield, quotes[code], pid, prevs.get(code))
                              for code, label, dp, is_yield in items]})
    return {"groups": out, "notes": notes}


def global_extras(hub) -> dict:
    groups, offers, errors, notes = [], [], [], []
    running = []
    for pid in dict.fromkeys(g[0] for g in GLOBAL_GROUPS):          # 按出现的顺序，一家一个
        if pid not in hub.providers:
            continue
        if not hub.view(pid)["ready"]:
            offers.append(_offer(hub, pid))
            continue
        running.append((pid, *_background(_provider_groups, hub, pid)))
    deadline = time.monotonic() + EXTRAS_WAIT
    for pid, done, box in running:
        name = hub.view(pid)["name"]
        if not done.wait(max(0.0, deadline - time.monotonic())):
            errors.append({"source": name, "error": f"{int(EXTRAS_WAIT)} 秒内没取完，这次先不等它，过一会儿刷新再看"})
        elif "error" in box:
            errors.append({"source": name, "error": _short(box["error"])})
        else:
            groups += box["value"]["groups"]
            notes += box["value"]["notes"]
    return {"groups": groups, "offers": offers, "errors": errors, "notes": notes}


# ------------------------------------------------------------ 加密货币看板 ----

def crypto_extras(hub, part: str) -> dict:
    if part not in CRYPTO_PARTS:
        raise ExtrasError(f"part 只能是 {'、'.join(CRYPTO_PARTS)}")
    pid = "coingecko"
    if pid not in hub.providers:
        return {}
    view = hub.view(pid)
    if not view["ready"]:
        return {"offers": [_offer(hub, pid)]}
    try:
        if part == "global":
            got = hub.call(pid, "global_stats")
            return {"global": {k: got.get(k) for k in ("total_market_cap", "change_24h_pct", "btc_dominance",
                                                       "eth_dominance", "updated")},
                    "attribution": got.get("attribution")}
        if part == "categories":
            got = hub.call(pid, "categories")
            return {"categories": got.get("categories") or [], "attribution": got.get("attribution"),
                    "notes": ["板块来自 CoinGecko，只列主流的 22 类（公链、DeFi、AI 这些；政治、地域、稳定币这类标签不列），"
                              "市值不到 5000 万美元或 24 小时成交额不到 100 万美元的不列；每 8 分钟取一次。"]}
        got = hub.call(pid, "top", 250)
    except Exception as exc:  # noqa: BLE001 —— 这一块取不到不影响看板别的部分
        return {"errors": [{"source": view["name"], "error": _short(exc)}]}
    columns: dict[str, dict] = {}
    for coin in got.get("coins") or []:                    # 已经按市值从大到小排好：同一个代码取市值大的那个
        sym = str(coin.get("symbol") or "").upper()
        if sym and sym not in columns:
            columns[sym] = {"rank": coin.get("rank"), "market_cap": coin.get("market_cap"), "name": coin.get("name")}
    return {"columns": columns, "attribution": got.get("attribution"),
            "notes": ["市值、市值排名来自 CoinGecko 的市值前 250 名，按币的代码对上币安的交易对（同一个代码有好几种币时"
                      "取市值大的），每 6 分钟取一次；不在前 250 名的显示「--」。"]}
