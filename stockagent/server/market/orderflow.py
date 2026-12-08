"""订单流的数据（方案 8.7，2026-12-08 晚起）：A 股分笔、加密货币成交的录制，加密货币盘口的定时快照，按 K 线聚合，实时盘口。
图表模块（tx-chart）的足迹图、CVD、Delta、流动性热力图、盘口梯用这里的接口；字段写在 docs/tx-market-notes.md「订单流」。

录在 `<数据目录>/orderflow.db`，和 market.db 分开（录久了会很大，删的时候好收拾）。
- 录什么由用户点了才开始（POST /api/market/recordings），能停、能删，页面上看得到在录哪些、占多大地方。
  服务重启以后，没停的接着录（用户没说停）；停了的不再动。
- A 股：腾讯分笔（data/tencent.py 的 detail_*：每 3 秒左右一笔，带外盘 / 内盘 / 中性），按页取全天（序号连续才存）；
  开盘前后（9:15~15:35）每 30 秒看一次有没有新的一页，其余时间每 10 分钟看一次目录，换了交易日或者当天还没取全就取。
  接口只给当天（休市时是最近一个交易日），服务没开着的交易日补不回来。A 股不录盘口快照（Talyx 也不录）。
- 加密货币：币安归集成交（按编号连续，每 3 秒接着取），按"分钟 × 价位"记主动买量、主动卖量、笔数，不存每一笔
  （价位按开始录时价格的万分之一往下取 10 的整数次幂，BTC 是 1 美元一格；一分钟以上的 K 线、这个价位整数倍的步长
  都能由它精确合出来）；
  盘口每分钟存一次前 50 档（录的时候可以选不存）。重启后最多往回补 30 分钟，再早的算没录到。
- 录到的时间段记在 segments 里：一根 K 线整段都在录到的时间里算 full，只有一部分算 partial，没录到的不给。
没有任何交易能力：只读交易所和行情网站的公开数据。
"""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import threading
import time
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path

from ...data import crypto, tencent
from ...data import service as ds
from ...data.http import DataError
from ...markets import CN_TZ, DAY_BAR_FINAL, SymbolError, trading_sessions

log = logging.getLogger(__name__)

MAX_CN = 10                  # 同时录几只 A 股
MAX_CRYPTO = 5               # 同时录几个加密货币交易对
CN_POLL = 30.0               # A 股 9:15~15:35 之间多久看一次新的一页
CN_IDLE = 600.0              # 其余时间多久看一次目录
CN_PAGES_PER_POLL = 20       # 一次最多取几页（补一整天约 60 页，分几次取完，中间隔 2 秒）
CN_WINDOW = (dtime(9, 15), DAY_BAR_FINAL["CN"])
CRYPTO_POLL = 3.0            # 加密货币成交多久接着取一次（每次 4 个权重，每分钟 80，上限 6000）
CATCHUP_PAGES = 5            # 落后时一次最多连着取几页（每页 1000 笔），取完隔 2 秒再接着取
BACKFILL_MAX = 30 * 60       # 重启以后最多往回补多少秒
SEEN_LAG_MS = 2000           # 取到最新时，认为"现在往前 2 秒"以内的成交都已经看到了
BOOK_EVERY = 60.0            # 盘口快照的间隔
BOOK_LEVELS = 50
MAX_BACKOFF = 300.0
CN_PERIODS = (1, 5, 15, 30, 60, 1440)
CRYPTO_PERIODS = (1, 5, 15, 30, 60, 240, 1440)
MAX_BARS = 2000
MAX_BOOKS = 1440
UTC = timezone.utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    symbol TEXT PRIMARY KEY,
    market TEXT NOT NULL,               -- CN / CRYPTO
    name TEXT NOT NULL DEFAULT '',
    book INTEGER NOT NULL DEFAULT 0,    -- 存不存盘口快照（只有加密货币）
    running INTEGER NOT NULL DEFAULT 1,
    started_at REAL NOT NULL,
    stopped_at REAL,
    last_ok_at REAL,
    last_error TEXT,
    last_error_at REAL,
    state TEXT NOT NULL DEFAULT '{}'    -- 接着取的位置
);
CREATE TABLE IF NOT EXISTS segments (   -- 连续录到的时间段（UTC 毫秒）
    symbol TEXT NOT NULL,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    PRIMARY KEY (symbol, start_ms)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cn_ticks (
    symbol TEXT NOT NULL,
    day TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts INTEGER NOT NULL,                -- unix 秒
    price REAL NOT NULL,
    volume REAL NOT NULL,               -- 股
    amount REAL NOT NULL,               -- 元
    side TEXT NOT NULL,                 -- buy / sell / neutral
    PRIMARY KEY (symbol, day, seq)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS crypto_bins (
    symbol TEXT NOT NULL,
    minute INTEGER NOT NULL,            -- 这一分钟开始的 unix 秒（UTC）
    price REAL NOT NULL,
    buy REAL NOT NULL DEFAULT 0,        -- 主动买的量（基础币）
    sell REAL NOT NULL DEFAULT 0,
    trades INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, minute, price)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS crypto_books (
    symbol TEXT NOT NULL,
    ts INTEGER NOT NULL,
    bids TEXT NOT NULL,                 -- [[价, 量], …] 从高到低
    asks TEXT NOT NULL,                 -- 从低到高
    PRIMARY KEY (symbol, ts)
) WITHOUT ROWID;
"""


class OrderflowError(ValueError):
    pass


def classify(symbol: str) -> tuple[str, str]:
    """('CRYPTO', 'BTCUSDT') 或 ('CN', '600519.SH')；港股、美股、指数、认不出的报错（说清为什么）。"""
    s = str(symbol or "").strip()
    if not s or len(s) > 20:
        raise OrderflowError("代码不对")
    up = s.upper()
    if "." not in up and re.fullmatch(r"[A-Z0-9]{2,15}USDT", up):
        try:
            return "CRYPTO", crypto.check_symbol(up)
        except ValueError as exc:
            raise OrderflowError(str(exc)) from None
    try:
        sym = ds.resolve(s)
    except (SymbolError, ValueError):
        raise OrderflowError(f"认不出「{s}」：A 股写代码（600519.SH），加密货币写交易对（BTCUSDT）") from None
    if sym.market != "CN":
        raise OrderflowError("港股、美股没有公开的分笔数据（腾讯的分笔接口只给 A 股），录不了")
    if sym.kind == "index":
        raise OrderflowError("指数没有成交明细，录不了")
    return "CN", sym.canonical


# ------------------------------------------------------------ 库 ----

class OrderflowDB:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self.lock:
            self._db.close()

    def all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        with self.lock:
            row = self._db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def run(self, sql: str, args: tuple = ()) -> None:
        with self.lock:
            self._db.execute(sql, args)

    def write_many(self, items: list[tuple[str, list]]) -> None:
        """一个事务里写几组：[(sql, [参数, …]), …]。"""
        with self.lock:
            self._db.execute("BEGIN")
            try:
                for sql, rows in items:
                    if rows:
                        self._db.executemany(sql, rows)
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def vacuum(self) -> None:
        with self.lock:
            self._db.execute("VACUUM")

    def size(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                total += p.stat().st_size
        return total


# ------------------------------------------------------------ 时间 ----

def _cn_dt(day: str, hhmmss: str) -> datetime:
    return datetime.strptime(f"{day} {hhmmss}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN_TZ)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


AUCTION, AFTER = "auction", "after"
LAST_TICK = dtime(15, 1)          # 15:00:00~15:00:59 的（收盘集合竞价）还算 15:00 那根，再往后的算盘后


def _cn_slot(local: datetime):
    """一笔成交（北京时间，不带时区）算进哪一分钟：返回这一分钟 K 线的结束时刻；开盘集合竞价返回 AUCTION，
    15:01 以后的（盘后固定价格交易等）返回 AFTER。和腾讯的分钟 K 线一个算法（2026-12-08 拿贵州茅台全天 4284 笔分笔
    对 241 根 1 分钟 K 线，237 根的量一股不差，另外 4 根就是下面这几条）：每分钟是 [hh:mm, hh:mm+1)，结束时刻写 hh:mm+1；
    11:30:00 和午休里的算上午最后一根；腾讯的 1 分钟 K 线把开盘集合竞价单独放一根（起止都是 9:30）；
    15:00 以后的分笔不在分钟 K 线里，当天的总量（行情里的成交量）也不算它们。"""
    sessions = trading_sessions("CN")
    (o1, c1), (o2, c2) = sessions[0], sessions[-1]
    t = local.time()
    if t < o1:
        return AUCTION
    if t >= LAST_TICK:
        return AFTER
    minute = local.replace(second=0, microsecond=0)
    if c1 <= t < o2:
        return minute.replace(hour=c1.hour, minute=c1.minute)
    if t >= c2:
        return minute.replace(hour=c2.hour, minute=c2.minute)
    return minute + timedelta(minutes=1)


def _cn_grid(day: str, period: int) -> list[tuple[datetime, datetime]]:
    """一个交易日里按时段网格排的全部 K 线 (开始, 结束)，北京时间不带时区。1 分钟的第一根是开盘集合竞价（9:30~9:30）。"""
    base = datetime.strptime(day, "%Y-%m-%d")
    sessions = trading_sessions("CN")
    at = lambda t: base.replace(hour=t.hour, minute=t.minute)          # noqa: E731
    if period >= 1440:
        return [(at(sessions[0][0]), at(sessions[-1][1]))]
    out = [(at(sessions[0][0]), at(sessions[0][0]))] if period == 1 else []
    for a, b in sessions:
        s, e = at(a), at(b)
        k = 1
        while s + timedelta(minutes=(k - 1) * period) < e:
            out.append((s + timedelta(minutes=(k - 1) * period), min(s + timedelta(minutes=k * period), e)))
            k += 1
    return out


def _cn_key(local: datetime, period: int):
    """这笔成交算进哪根 K 线：返回那根的结束时刻（_cn_grid 里的），盘后的返回 AFTER。"""
    slot = _cn_slot(local)
    if slot == AFTER:
        return AFTER
    if period >= 1440:
        return _cn_grid(local.strftime("%Y-%m-%d"), 1440)[0][1]
    if slot == AUCTION:
        first = local.replace(hour=9, minute=30, second=0, microsecond=0)
        if period == 1:
            return first
        slot = first                                    # 5 分钟以上：集合竞价算进第一根（腾讯的也是）
    return ds._bucket("CN", slot, period)[1]


def _coverage(a_ms: int, b_ms: int, segs: list[tuple[int, int]]) -> str | None:
    if any(s0 <= a_ms and s1 >= b_ms for s0, s1 in segs):
        return "full"
    if any(s0 < b_ms and s1 > a_ms for s0, s1 in segs):
        return "partial"
    return None


def _nice_step(x: float) -> float:
    """不小于 x 的"整"步长：1、2、2.5、5 乘 10 的幂。"""
    if not x or x <= 0 or not math.isfinite(x):
        return 0.01
    k = math.floor(math.log10(x))
    for m in (1, 2, 2.5, 5, 10):
        v = m * 10 ** k
        if v >= x * (1 - 1e-9):
            return float(f"{v:.10g}")
    return float(10 ** (k + 1))


def _level(price: float, step: float) -> float:
    return round(math.floor(price / step + 1e-9) * step, 10)


def _price_res(price: float) -> float:
    """加密货币按多细的价位记：不超过开始录时价格万分之一的 10 的整数次幂（BTC 4.75 万美元时是 1 美元一格，
    ETH 3000 美元时是 0.1）。按成交价原样记，BTC 一分钟要三百来行（2026-12-08 实测），一天二三十兆；这样少一个数量级，
    这个步长的整数倍都能精确合出来。"""
    if not price or price <= 0 or not math.isfinite(price):
        return 1e-8
    return max(1e-8, float(f"{10.0 ** math.floor(math.log10(price * 1e-4)):.0e}"))


# ------------------------------------------------------------ 录制 ----

class Recorder:
    """在后台线程里按间隔取数（只在真正启动服务时开线程；测试直接调 run_once）。"""

    def __init__(self, db: OrderflowDB) -> None:
        self.db = db
        self._due: dict[tuple[str, str], float] = {}
        self._fails: dict[tuple[str, str], int] = {}
        self._errors: dict[tuple[str, str], tuple[str, float]] = {}    # 现在还没好的错（好了就去掉）
        self._busy = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- 管理 ----------------------------------------------------------------
    def start(self, symbol: str, book: bool = True, name: str = "", now: float | None = None) -> dict:
        market, s = classify(symbol)
        now = time.time() if now is None else now
        cap = MAX_CN if market == "CN" else MAX_CRYPTO
        running = self.db.one("SELECT COUNT(*) AS n FROM recordings WHERE running=1 AND market=? AND symbol<>?",
                              (market, s))["n"]
        if running >= cap:
            what = "只 A 股" if market == "CN" else "个加密货币交易对"
            raise OrderflowError(f"同时最多录 {cap} {what}：先停掉一个")
        book_flag = 1 if (market == "CRYPTO" and book) else 0
        if self.db.one("SELECT 1 AS x FROM recordings WHERE symbol=?", (s,)):
            self.db.run("UPDATE recordings SET running=1, stopped_at=NULL, book=?, name=CASE WHEN ?<>'' THEN ? ELSE name END "
                        "WHERE symbol=?", (book_flag, name, name[:40], s))
        else:
            self.db.run("INSERT INTO recordings(symbol, market, name, book, running, started_at) VALUES (?,?,?,?,1,?)",
                        (s, market, name[:40], book_flag, now))
        self._forget(s)
        return self.item(s)

    def stop(self, symbol: str, now: float | None = None) -> dict:
        _, s = classify(symbol)
        if not self.db.one("SELECT 1 AS x FROM recordings WHERE symbol=?", (s,)):
            raise OrderflowError(f"没有在录 {s}")
        self.db.run("UPDATE recordings SET running=0, stopped_at=? WHERE symbol=?", (time.time() if now is None else now, s))
        return self.item(s)

    def delete(self, symbol: str) -> dict:
        """停掉并删掉这只录到的全部数据（等手上正在取的那一轮做完再删，免得删完又写进来）。"""
        _, s = classify(symbol)
        with self._busy:
            self.db.write_many([(f"DELETE FROM {t} WHERE symbol=?", [(s,)])
                                for t in ("recordings", "segments", "cn_ticks", "crypto_bins", "crypto_books")])
            self._forget(s)
        self.db.vacuum()
        return self.status()

    def _forget(self, s: str) -> None:
        for job in JOBS:
            for d in (self._due, self._fails, self._errors):
                d.pop((s, job), None)

    # -- 状态 ----------------------------------------------------------------
    def item(self, s: str, now: float | None = None) -> dict:
        r = self.db.one("SELECT * FROM recordings WHERE symbol=?", (s,))
        if r is None:
            raise OrderflowError(f"没有在录 {s}")
        now = time.time() if now is None else now
        out = {"symbol": s, "market": r["market"], "name": r["name"], "book": bool(r["book"]), "running": bool(r["running"]),
               "started_at": r["started_at"], "stopped_at": r["stopped_at"], "last_ok_at": r["last_ok_at"],
               "last_error": r["last_error"], "last_error_at": r["last_error_at"]}
        if r["market"] == "CN":
            c = self.db.one("SELECT COUNT(*) AS n, COUNT(DISTINCT day) AS days, MIN(day) AS first, MAX(day) AS last "
                            "FROM cn_ticks WHERE symbol=?", (s,))
            out.update(rows=c["n"], days=c["days"], first_day=c["first"], last_day=c["last"], bytes=int(c["n"] * 48))
            out["what"] = "分笔成交（外盘 / 内盘 / 中性）"
        else:
            c = self.db.one("SELECT COUNT(*) AS n, MIN(minute) AS a, MAX(minute) AS b, SUM(trades) AS t "
                            "FROM crypto_bins WHERE symbol=?", (s,))
            b = self.db.one("SELECT COUNT(*) AS n, SUM(LENGTH(bids) + LENGTH(asks)) AS size FROM crypto_books WHERE symbol=?",
                            (s,))
            out.update(rows=c["n"], trades=c["t"] or 0, books=b["n"], first_minute=c["a"], last_minute=c["b"],
                       bytes=int(c["n"] * 44 + (b["size"] or 0) + b["n"] * 24))
            out["what"] = "成交（主动买 / 主动卖）" + ("、每分钟的盘口" if r["book"] else "")
        segs = self.segments(s)
        out["segments"] = [[a, b] for a, b in segs[-20:]]
        out["covered_seconds"] = int(sum(b - a for a, b in segs) / 1000)
        out["errors"] = [{"job": JOBS[j], "message": m, "at": t} for (sym, j), (m, t) in sorted(self._errors.items())
                         if sym == s] if r["running"] else []
        if not r["running"]:
            state, label = "stopped", "已停"
        elif out["errors"]:
            state, label = "failing", "出错了，正在重试"
        elif r["market"] == "CN" and not _in_cn_window(now):
            state, label = "waiting", "休市中，开盘后接着录"
        elif not r["last_ok_at"]:
            state, label = "starting", "刚开始，还没取到"
        else:
            state, label = "running", "正在录"
        out["state"], out["state_label"] = state, label
        return out

    def status(self, now: float | None = None) -> dict:
        rows = self.db.all("SELECT symbol FROM recordings ORDER BY running DESC, started_at")
        return {"items": [self.item(r["symbol"], now) for r in rows], "file_bytes": self.db.size(),
                "file": self.db.path.name,
                "limits": {"cn": MAX_CN, "crypto": MAX_CRYPTO, "cn_poll": CN_POLL, "crypto_poll": CRYPTO_POLL,
                           "book_every": BOOK_EVERY, "book_levels": BOOK_LEVELS, "backfill_max": BACKFILL_MAX},
                "notes": NOTES}

    def segments(self, s: str) -> list[tuple[int, int]]:
        return [(r["start_ms"], r["end_ms"]) for r in
                self.db.all("SELECT start_ms, end_ms FROM segments WHERE symbol=? ORDER BY start_ms", (s,))]

    # -- 跑 ------------------------------------------------------------------
    def run_once(self, now: float | None = None) -> list[str]:
        """跑一遍到点的，返回做了哪些（"代码:cn" 这样）。"""
        done = []
        with self._busy:
            now = time.time() if now is None else now
            for r in self.db.all("SELECT * FROM recordings WHERE running=1 ORDER BY started_at"):
                jobs = ["cn"] if r["market"] == "CN" else (["trades", "book"] if r["book"] else ["trades"])
                for job in jobs:
                    key = (r["symbol"], job)
                    if self._due.get(key, 0.0) > now:
                        continue
                    base = {"cn": CN_POLL, "trades": CRYPTO_POLL, "book": BOOK_EVERY}[job]
                    try:
                        wait = getattr(self, f"_poll_{job}")(r, now)
                        self._fails[key] = 0
                        self._errors.pop(key, None)
                        self.db.run("UPDATE recordings SET last_ok_at=? WHERE symbol=?", (now, r["symbol"]))
                    except (DataError, ValueError, OSError, KeyError, sqlite3.Error) as exc:
                        n = self._fails.get(key, 0) + 1
                        self._fails[key] = n
                        wait = min(MAX_BACKOFF, base * 2 ** n)
                        self._errors[key] = (str(exc)[:300], now)
                        self.db.run("UPDATE recordings SET last_error=?, last_error_at=? WHERE symbol=?",
                                    (f"{JOBS[job]}：{str(exc)[:300]}", now, r["symbol"]))
                        log.warning("订单流录制 %s %s 出错：%s", r["symbol"], job, exc)
                    self._due[key] = now + wait
                    done.append(f"{r['symbol']}:{job}")
        return done

    def _save_state(self, s: str, state: dict) -> None:
        self.db.run("UPDATE recordings SET state=? WHERE symbol=?", (json.dumps(state), s))

    def _set_segment(self, s: str, start_ms: int, end_ms: int) -> None:
        self.db.run("INSERT INTO segments(symbol, start_ms, end_ms) VALUES (?,?,?) "
                    "ON CONFLICT(symbol, start_ms) DO UPDATE SET end_ms=MAX(end_ms, excluded.end_ms)", (s, start_ms, end_ms))

    def _poll_cn(self, r: dict, now: float) -> float:
        s = r["symbol"]
        sym = ds.resolve(s)
        st = json.loads(r["state"] or "{}")
        tl = tencent.detail_timeline(sym)
        day = tl["day"]
        if not day or not tl["pages"]:
            return CN_IDLE
        local = datetime.fromtimestamp(now, CN_TZ)
        finished = day < local.date().isoformat() or local.time() >= DAY_BAR_FINAL["CN"]
        if st.get("day") != day:
            st = {"day": day, "next_seq": 0, "complete": False}
        if st.get("complete"):
            return CN_POLL if _in_cn_window(now) else CN_IDLE
        pages = len(tl["pages"])
        page = st["next_seq"] // tencent.DETAIL_PAGE
        fetched = 0
        last_page_done = False
        try:
            while page < pages and fetched < CN_PAGES_PER_POLL:
                res = tencent.detail_page(sym, page)
                fetched += 1
                rows = res["rows"]
                if not rows:
                    break
                seqs = [x["seq"] for x in rows]
                if seqs[0] != page * tencent.DETAIL_PAGE or seqs != list(range(seqs[0], seqs[0] + len(seqs))):
                    raise DataError(f"{s} 分笔第 {page} 页的序号不连续，这一页没有存")
                new = [x for x in rows if x["seq"] >= st["next_seq"]]
                self.db.write_many([("INSERT OR IGNORE INTO cn_ticks(symbol, day, seq, ts, price, volume, amount, side) "
                                     "VALUES (?,?,?,?,?,?,?,?)",
                                     [(s, day, x["seq"], int(_cn_dt(day, x["time"]).timestamp()), x["price"], x["volume"],
                                       x["amount"], x["side"]) for x in new])])
                st["next_seq"] = seqs[-1] + 1
                st["last_time"] = rows[-1]["time"]
                if page == pages - 1:
                    last_page_done = True
                if len(rows) < tencent.DETAIL_PAGE:
                    break
                page += 1
        finally:                                          # 后面的页出错时，前面存下的也记上（下次从断的地方接着取）
            if st.get("last_time"):
                start_ms = _ms(_cn_dt(day, "09:15:00"))
                end_dt = _cn_dt(day, st["last_time"])
                if finished and last_page_done:
                    st["complete"] = True
                    end_dt = max(end_dt, _cn_dt(day, "15:30:00"))
                self._set_segment(s, start_ms, _ms(end_dt))
            self._save_state(s, st)
        if fetched >= CN_PAGES_PER_POLL and page < pages:
            return 2.0                                   # 还有没取的页：隔 2 秒接着取
        return CN_POLL if _in_cn_window(now) else CN_IDLE

    def _poll_trades(self, r: dict, now: float) -> float:
        s = r["symbol"]
        st = json.loads(r["state"] or "{}")
        now_ms = int(now * 1000)
        last_id, last_time = st.get("last_id"), st.get("last_time")
        going_on = last_id is not None and last_time is not None and now_ms - last_time <= BACKFILL_MAX * 1000
        from_id = last_id + 1 if going_on else None
        seg_start = st.get("seg_start") if going_on else None
        pages = 0
        caught_up = False
        while pages < CATCHUP_PAGES:
            batch = crypto.agg_trades(s, from_id, crypto.AGG_MAX)
            pages += 1
            if not batch:
                caught_up = True
                break
            if from_id is not None and batch[0]["id"] != from_id:
                seg_start = None                          # 编号接不上：从这里另起一段
            if seg_start is None:
                seg_start = batch[0]["time"]
            if not st.get("res"):
                st["res"] = _price_res(batch[-1]["price"])
            self._store_trades(s, batch, st["res"])
            last_id, last_time = batch[-1]["id"], batch[-1]["time"]
            from_id = last_id + 1
            if len(batch) < crypto.AGG_MAX:
                caught_up = True
                break
        if seg_start is not None:
            end = max(last_time, now_ms - SEEN_LAG_MS) if caught_up else last_time
            self._set_segment(s, seg_start, end)
            st.update(last_id=last_id, last_time=last_time, seg_start=seg_start)
            self._save_state(s, st)
        return CRYPTO_POLL if caught_up else 2.0

    def _store_trades(self, s: str, batch: list[dict], res: float) -> None:
        agg: dict[tuple[int, float], list] = {}
        for t in batch:
            key = (t["time"] // 60000 * 60, _level(t["price"], res))
            b = agg.setdefault(key, [0.0, 0.0, 0])
            b[0 if t["side"] == "buy" else 1] += t["qty"]
            b[2] += 1
        self.db.write_many([("INSERT INTO crypto_bins(symbol, minute, price, buy, sell, trades) VALUES (?,?,?,?,?,?) "
                             "ON CONFLICT(symbol, minute, price) DO UPDATE SET buy=buy+excluded.buy, "
                             "sell=sell+excluded.sell, trades=trades+excluded.trades",
                             [(s, m, p, v[0], v[1], v[2]) for (m, p), v in agg.items()])])

    def _poll_book(self, r: dict, now: float) -> float:
        d = crypto.depth(r["symbol"], BOOK_LEVELS)
        self.db.run("INSERT OR REPLACE INTO crypto_books(symbol, ts, bids, asks) VALUES (?,?,?,?)",
                    (r["symbol"], int(now), json.dumps(d["bids"], separators=(",", ":")),
                     json.dumps(d["asks"], separators=(",", ":"))))
        return BOOK_EVERY

    # -- 线程 ----------------------------------------------------------------
    def start_thread(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="market-orderflow", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.run_once()
            except Exception:                                   # noqa: BLE001
                log.exception("订单流录制出错")

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


JOBS = {"cn": "分笔", "trades": "成交", "book": "盘口快照"}


def _in_cn_window(now: float) -> bool:
    local = datetime.fromtimestamp(now, CN_TZ)
    return local.weekday() < 5 and CN_WINDOW[0] <= local.time() <= CN_WINDOW[1]


NOTES = [
    "A 股的分笔来自腾讯：交易所行情里每 3 秒左右一笔（这几秒里的成交合在一起），带外盘（主动买）、内盘（主动卖）、中性，"
    "不是逐笔委托、逐笔成交。接口只给当天（休市时是最近一个交易日），软件没开着的交易日补不回来。",
    "加密货币的成交来自币安（归集成交，按编号连续接着取，不会漏）；按分钟和价位记主动买、主动卖的量（BTC 1 美元一格），"
    "不存每一笔。重启以后最多往回补 30 分钟。",
    "录到的东西只存在这台电脑上（数据目录里的 orderflow.db）；停了以后数据还在，删掉才会释放空间。",
    "只读交易所和行情网站的公开数据，不连任何账户，没有下单功能。",
]


# ------------------------------------------------------------ 按 K 线聚合 ----

def bars(rec: Recorder, symbol: str, period: int, count: int = 200, end: int | None = None, step: float | None = None,
         levels: bool = False, now: float | None = None) -> dict:
    """按 K 线把录到的成交合起来：每根的主动买量、主动卖量、中性量（A 股）、Delta、笔数、录全了没有，可选按价位的分布。
    end：最后一根在这个 unix 秒之前（含）；不给就是到最新。只给录到过的 K 线（full / partial）。"""
    market, s = classify(symbol)
    periods = CN_PERIODS if market == "CN" else CRYPTO_PERIODS
    if period not in periods:
        raise OrderflowError(f"周期只能是 {'、'.join(map(str, periods))} 分钟（1440 是日）")
    count = max(1, min(int(count), MAX_BARS))
    if step is not None and (not math.isfinite(step) or step <= 0):
        raise OrderflowError("价位步长要是正数")
    segs = rec.segments(s)
    now = time.time() if now is None else now
    if market == "CN":
        out = _cn_bars(rec.db, s, period, count, end, step, levels, segs)
    else:
        out = _crypto_bars(rec.db, s, period, count, end if end is not None else int(now), step, levels, segs)
    rec_row = rec.db.one("SELECT running FROM recordings WHERE symbol=?", (s,))
    out.update({"symbol": s, "market": market, "period": period, "segments": [[a, b] for a, b in segs[-50:]],
                "recording": None if rec_row is None else ("running" if rec_row["running"] else "stopped")})
    if not segs:
        out["notes"].insert(0, "还没有录过这个代码：在看板的「数据源 → 订单流录制」里开始录，录到的才有。")
    return out


def _empty_bar(start: str, end: str, ts: int) -> dict:
    return {"start": start, "end": end, "ts": ts, "buy": 0.0, "sell": 0.0, "neutral": 0.0, "delta": 0.0,
            "volume": 0.0, "trades": 0, "coverage": None, "poc": None}


def _finish(bar: dict, lv: dict | None, levels: bool) -> dict:
    bar["delta"] = bar["buy"] - bar["sell"]
    bar["volume"] = bar["buy"] + bar["sell"] + bar["neutral"]
    if lv:
        price, _ = max(lv.items(), key=lambda kv: (kv[1][0] + kv[1][1] + kv[1][2], kv[0]))
        bar["poc"] = price
        if levels:
            bar["levels"] = [[p, round(v[0], 8), round(v[1], 8), round(v[2], 8)] for p, v in sorted(lv.items(), reverse=True)]
    elif levels:
        bar["levels"] = []
    return bar


def _cn_bars(db: OrderflowDB, s: str, period: int, count: int, end: int | None, step: float | None, levels: bool,
             segs: list) -> dict:
    min_step = 0.001 if ds.resolve(s).kind == "etf" else 0.01
    notes = []
    if step is None:
        step = min_step
    elif step < min_step or abs(step / min_step - round(step / min_step)) > 1e-6:
        new = max(min_step, round(step / min_step) * min_step)
        notes.append(f"价位步长要是最小价位 {min_step:g} 的整数倍，{step:g} 按 {new:g} 算。")
        step = round(new, 6)
    days = [r["day"] for r in db.all("SELECT DISTINCT day FROM cn_ticks WHERE symbol=? ORDER BY day", (s,))]
    if end is not None:
        last_day = datetime.fromtimestamp(end, CN_TZ).date().isoformat()
        days = [d for d in days if d <= last_day]
    per_day = len(_cn_grid("2026-01-05", period))
    days = days[-max(1, math.ceil(count / per_day) + 1):]
    agg: dict[datetime, list] = {}
    after: dict[str, dict] = {}
    if days:
        marks = ",".join("?" * len(days))
        for t in db.all(f"SELECT day, ts, price, volume, side FROM cn_ticks WHERE symbol=? AND day IN ({marks}) "
                        "ORDER BY day, seq", (s, *days)):
            local = datetime.fromtimestamp(t["ts"], CN_TZ).replace(tzinfo=None)
            key = _cn_key(local, period)
            if key == AFTER:
                a = after.setdefault(t["day"], {"buy": 0.0, "sell": 0.0, "neutral": 0.0, "volume": 0.0, "trades": 0})
                a[t["side"]] += t["volume"]
                a["volume"] += t["volume"]
                a["trades"] += 1
                continue
            entry = agg.setdefault(key, [{"buy": 0.0, "sell": 0.0, "neutral": 0.0, "trades": 0}, {}])
            entry[0][t["side"]] += t["volume"]
            entry[0]["trades"] += 1
            lv = entry[1].setdefault(_level(t["price"], step), [0.0, 0.0, 0.0])
            lv[{"buy": 0, "sell": 1, "neutral": 2}[t["side"]]] += t["volume"]
    out = []
    for day in days:
        close = _cn_grid(day, 1440)[0][1]
        for a, b in _cn_grid(day, period):
            b_ms = _ms(b.replace(tzinfo=CN_TZ))
            if end is not None and b_ms // 1000 > end:
                continue
            a_cov = _ms(_cn_dt(day, "09:15:00")) if a == b else _ms(a.replace(tzinfo=CN_TZ))    # 集合竞价那根
            cov = _coverage(a_cov, b_ms, segs)
            if cov is None:
                continue
            bar = _empty_bar(a.strftime("%Y-%m-%d %H:%M"), b.strftime("%Y-%m-%d %H:%M"), b_ms // 1000)
            bar["coverage"] = cov
            got = agg.get(b)
            if got:
                bar.update({k: got[0][k] for k in ("buy", "sell", "neutral", "trades")})
            out.append(_finish(bar, got[1] if got else None, levels))
            if b == close and day in after:
                bar["after_hours"] = after[day]
    return {"bars": out[-count:], "step": step, "min_step": min_step, "unit": "股", "timezone": "Asia/Shanghai",
            "source": "腾讯分笔（每 3 秒左右一笔）",
            "notes": notes + [
                "主动买 = 腾讯分笔标的外盘（B），主动卖 = 内盘（S），分不出的记中性（M），Delta = 主动买 − 主动卖（不算中性）。",
                "按分笔的时刻分到各根，和腾讯的分钟 K 线一个算法：每分钟是 [hh:mm, hh:mm+1)；1 分钟的开盘集合竞价单独一根"
                "（起止都是 9:30），5 分钟以上算进第一根；午休里的算上午最后一根。分笔是 3 秒左右的快照，"
                "个别根会和分钟 K 线差一两手。",
                "15:00 以后的分笔（盘后固定价格交易等）不在分钟 K 线和当天的成交量里，这里也不算进各根，"
                "单独放在当天最后一根的 after_hours 里。",
                "start、end 是这根的起止（北京时间），ts 是结束时刻的 unix 秒，和 /api/market/minute-bars 的 ts 对得上。"]}


def _crypto_bars(db: OrderflowDB, s: str, period: int, count: int, end: int, step: float | None, levels: bool,
                 segs: list) -> dict:
    ps = period * 60
    last_start = end // ps * ps
    first_start = last_start - (count - 1) * ps
    rows = db.all("SELECT minute, price, buy, sell, trades FROM crypto_bins WHERE symbol=? AND minute>=? AND minute<? "
                  "ORDER BY minute", (s, first_start, last_start + ps))
    rec_row = db.one("SELECT state FROM recordings WHERE symbol=?", (s,))
    res = json.loads(rec_row["state"] or "{}").get("res") if rec_row else None
    notes = []
    if step is None:
        ref = rows[-1]["price"] if rows else None
        step = _nice_step(ref * 0.0005) if ref else 1.0
        if res:
            step = max(step, res)
    elif res and (step < res or abs(step / res - round(step / res)) > 1e-6):
        new = max(res, round(step / res) * res)
        notes.append(f"录的时候按 {res:g} 一格记的，步长要是它的整数倍，{step:g} 按 {new:g} 算。")
        step = new
    step = float(f"{step:.10g}")
    agg: dict[int, list] = {}
    for r in rows:
        b0 = r["minute"] // ps * ps
        entry = agg.setdefault(b0, [{"buy": 0.0, "sell": 0.0, "neutral": 0.0, "trades": 0}, {}])
        entry[0]["buy"] += r["buy"]
        entry[0]["sell"] += r["sell"]
        entry[0]["trades"] += r["trades"]
        lv = entry[1].setdefault(_level(r["price"], step), [0.0, 0.0, 0.0])
        lv[0] += r["buy"]
        lv[1] += r["sell"]
    out = []
    for b0 in range(first_start, last_start + ps, ps):
        cov = _coverage(b0 * 1000, (b0 + ps) * 1000, segs)
        if cov is None:
            continue
        fmt = lambda t: datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d %H:%M")      # noqa: E731
        bar = _empty_bar(fmt(b0), fmt(b0 + ps), b0 + ps)
        bar["open_time"] = b0 * 1000
        bar["coverage"] = cov
        got = agg.get(b0)
        if got:
            bar.update({k: got[0][k] for k in ("buy", "sell", "trades")})
        out.append(_finish(bar, got[1] if got else None, levels))
    return {"bars": out, "step": step, "min_step": res, "unit": crypto.base_asset(s) or "", "timezone": "UTC",
            "source": "币安归集成交",
            "notes": notes + [
                "主动买 / 主动卖按成交里的 m（买方是不是挂单方）分：m 为 false 是主动买。Delta = 主动买 − 主动卖。",
                "K 线按 UTC 对齐（和币安 K 线一样，每根 [开始, 结束)），open_time 是开始的毫秒数，ts 是结束的 unix 秒；"
                "量的单位是基础币。",
                f"价位步长 {step:g}（没给 step 时按现价的 0.05% 取整）；录的时候按 min_step 一格记，更细的合不出来。"]}


# ------------------------------------------------------------ 盘口 ----

def books(rec: Recorder, symbol: str, count: int = 60, end: int | None = None) -> dict:
    market, s = classify(symbol)
    if market != "CRYPTO":
        raise OrderflowError("A 股不录盘口快照（和 Talyx 一样）；实时五档用 /api/market/orderbook")
    count = max(1, min(int(count), MAX_BOOKS))
    sql = "SELECT ts, bids, asks FROM crypto_books WHERE symbol=?"
    args: tuple = (s,)
    if end is not None:
        sql += " AND ts<=?"
        args += (int(end),)
    rows = rec.db.all(sql + " ORDER BY ts DESC LIMIT ?", args + (count,))
    items = [{"ts": r["ts"], "bids": json.loads(r["bids"]), "asks": json.loads(r["asks"])} for r in reversed(rows)]
    return {"symbol": s, "levels": BOOK_LEVELS, "every": BOOK_EVERY, "items": items, "count": len(items),
            "notes": ["每分钟存一次币安深度的前 50 档：价、量（基础币）；bids 从高到低，asks 从低到高。"]}


def live_book(symbol: str, limit: int = 20) -> dict:
    """实时盘口：A 股五档（腾讯行情，几秒一更新），加密货币币安深度。"""
    market, s = classify(symbol)
    if market == "CN":
        b = tencent.order_book(ds.resolve(s))
        total = (b["outer"] or 0) + (b["inner"] or 0)
        return {"symbol": s, "market": "CN", "levels": 5, "bids": b["bids"], "asks": b["asks"], "unit": "股",
                "price": b["price"], "prev_close": b["prev_close"], "outer": b["outer"], "inner": b["inner"],
                "outer_pct": round(b["outer"] / total * 100, 2) if total and b["outer"] is not None else None,
                "source": "腾讯行情", "at": time.time(),
                "note": "五档是行情快照（几秒一更新），不是逐笔；外盘、内盘是当天主动买、主动卖的累计量。"}
    d = crypto.depth(s, limit)
    return {"symbol": s, "market": "CRYPTO", "levels": limit,
            "bids": [{"price": p, "volume": q} for p, q in d["bids"]], "asks": [{"price": p, "volume": q} for p, q in d["asks"]],
            "unit": crypto.base_asset(s) or "", "source": "币安深度", "at": time.time(),
            "note": "币安现货的挂单深度，价是 USDT，量是基础币。"}
