"""盘面的算法和缓存：涨停梯队、龙虎榜、资金流向，以及给别的模块的两份汇总（docs/qpan-plan.md 3.2、3.6）。

几条口径（文字版在 texts.py，页面的脚注就是那几句）：
- 交易日以上证指数的日 K 为准（`ds.get_history`，指数不取复权接口）；取不到时按周一到周五估，并写明分不出节假日。
  默认查"最近一个交易日"：交易日 9:15 以后腾讯的日线里就有当天这根，所以盘中默认是今天，数还会变（`pending`）。
- 炸板率 = 炸板数 ÷（涨停数 + 炸板数）；最高连板只看收盘（盘中是此刻）还封着的；"接着涨停"认这一天的涨停池，
  涨停池没取到时退回"现价 ≥ 涨停价"（2026-12-18 的数两种算法一只不差）。
- 龙虎榜一只股票一天几条原因：单日原因的金额相同，取第一条单日的；只有多日原因的，取那一条并标 `multi_day`。
- 近一年 = 今天往前 365 天；上榜次数按交易日算（同一天几条原因算一次），另给记录条数。
- 个股资金流向的"今天"是东方财富按日数据的最后一天，日期一起给；16:10 以前当天的数还会变（东方财富页上写着 16:05 更新）。
- 板块资金流向是腾讯板块排行那一刻的快照（没有时间戳），日期记成取的时候最近的交易日，收盘定下来以前算"还会变"。

取不到的那一块写明原因、给 None，其余照常出；四个池子全取不到、龙虎榜和资金流向取不到时抛 DataError（页面显示原因和"重试"）。
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Any, Callable

from ...data import service as ds
from ...data.http import DataError
from ...markets import CN_TZ, Symbol, SymbolError, day_bar_final, prices_moving, seconds_to_next_session
from . import source as src
from . import texts

INDEX = "000001.SH"             # 交易日以它的日 K 为准
DAYS_KEPT = 40                  # 给页面选的最近多少个交易日
OPEN_BAR = dtime(9, 15)         # 腾讯的日线从集合竞价起就带上当天这根（ds.complete_bars 的说明）
FLOW_FINAL = dtime(16, 10)      # 资金流向这时以后才当它定下来
TOP_N = 5
YEAR_DAYS = 365
FLOW_SUMS = (1, 5, 10, 20, 60)
FLOW_MAX_DAYS = 120


# 「严重异常期间」那种记录列的不是营业部，是投资者类别；买方、卖方两张表是同一组类别。
# 「自然人」是「中小投资者」和「其他自然人」加起来的（2026-12-18 *ST华西 那条买卖两边都核对过，分毫不差），
# 所以排成 自然人、其中两项、其余，并标出谁是谁的一部分，不让人把几行加在一起。
INVESTOR_PARTS = {"中小投资者": "自然人", "其他自然人": "自然人"}
_INVESTOR_ORDER = {"自然人": 0, "中小投资者": 1, "其他自然人": 2}


def _investor_rows(buy: list[dict], sell: list[dict]) -> list[dict] | None:
    """两边都只有投资者类别时，排好序的一张表；否则 None（是营业部席位）。"""
    rows = buy or sell
    if not rows or not all(x["name"].endswith(("投资者", "自然人")) for x in buy + sell):
        return None
    rows = sorted(rows, key=lambda x: (_INVESTOR_ORDER.get(x["name"], 3), -(x["buy"] or 0), x["name"]))
    return [{**x, "part_of": INVESTOR_PARTS.get(x["name"])} for x in rows]


class PulseError(ValueError):
    """请求本身不对（日期写错、不是 A 股股票……）。消息是给人看的中文。"""


# ---------------------------------------------------------------- 缓存 ----
class _Cache:
    """带过期时间的内存缓存，同一个键并发时只取一次。出错不缓存（下一次照样去取，由页面的"重试"触发）。"""

    def __init__(self) -> None:
        self._data: dict = {}
        self._locks: dict = {}
        self._guard = threading.Lock()

    def _lock(self, key) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def fetch(self, key, loader: Callable[[], Any], ttl: Callable[[Any], float]) -> Any:
        with self._lock(key):
            hit = self._data.get(key)
            if hit is not None and hit[0] > time.monotonic():
                return hit[1]
            value = loader()
            self._data[key] = (time.monotonic() + max(1.0, float(ttl(value))), value)
            return value

    def clear(self) -> None:
        with self._guard:
            self._data.clear()


def _sum(rows: list[dict], key: str) -> float | None:
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(sum(vals), 0) if vals else None


def _reason(why) -> str:
    """原因本身。数据层的说法有的已经是「某某没取到：原因」（source._refused），外面再套一句「某某没取到：」就说了两遍
    （2026-12-19 在体检页上看到过「资金流向没取到：个股资金流向没取到：连不上…」），只留冒号后面那段。"""
    text = str(why)
    head, sep, tail = text.partition("没取到：")
    return tail if sep and tail and len(head) <= 16 else text


def _mean(vals: list) -> float | None:
    xs = [v for v in vals if v is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


class Pulse:
    def __init__(self, now: Callable[[], datetime] | None = None) -> None:
        self._now = now or (lambda: datetime.now(CN_TZ))
        self.cache = _Cache()

    # ------------------------------------------------------------ 时间 ----
    def now(self) -> datetime:
        return self._now().astimezone(CN_TZ)

    def today(self) -> date:
        return self.now().date()

    def stamp(self) -> str:
        return self.now().strftime("%Y-%m-%d %H:%M:%S")

    def _quiet_ttl(self) -> float:
        """休市时缓存到下一段开盘，最多 3 小时（和 ds._history_ttl 一个意思）。"""
        wait = seconds_to_next_session("CN", self.now())
        return 3 * 3600.0 if wait is None else max(60.0, min(3 * 3600.0, wait))

    def pools_pending(self, day: date) -> bool:
        """这一天的涨停、跌停还会变：是今天，而且今天的日 K 还没定下来（markets.DAY_BAR_FINAL）。"""
        return day == self.today() and not day_bar_final("CN", self.now())

    def flow_pending(self, day: date) -> bool:
        return day == self.today() and self.now().time() < FLOW_FINAL

    # ---------------------------------------------------------- 交易日 ----
    def _index_days(self) -> list[str]:
        """最近一段的交易日（旧的在前），取上证指数的日 K。测试里换掉它。"""
        hist = ds.get_history(INDEX, start=self.today() - timedelta(days=75))
        return [d.date().isoformat() for d in hist.df["date"]]

    def trading_days(self) -> dict:
        """{"days": 最近 DAYS_KEPT 个交易日（旧的在前）, "latest", "estimated", "note"}。"""
        def load() -> dict:
            today = self.today()
            try:
                days = [d for d in self._index_days() if d <= today.isoformat()]
                if not days:
                    raise DataError("上证指数的日 K 是空的")
                return {"days": days[-DAYS_KEPT:], "estimated": False, "note": None}
            except (DataError, SymbolError) as exc:
                d = today if (today.weekday() < 5 and self.now().time() >= OPEN_BAR) else today - timedelta(days=1)
                days: list[str] = []
                while len(days) < DAYS_KEPT:
                    if d.weekday() < 5:
                        days.append(d.isoformat())
                    d -= timedelta(days=1)
                days.reverse()
                return {"days": days, "estimated": True,
                        "note": f"交易日是按周一到周五估的（上证指数的日 K 没取到：{str(exc)[:80]}），节假日分不出来"}
        info = self.cache.fetch(("days",), load, lambda v: 60.0)
        return {**info, "latest": info["days"][-1]}

    def latest_day(self) -> date:
        return date.fromisoformat(self.trading_days()["latest"])

    def previous_day(self, day: date) -> date | None:
        earlier = [d for d in self.trading_days()["days"] if d < day.isoformat()]
        return date.fromisoformat(earlier[-1]) if earlier else None

    def parse_day(self, text) -> date | None:
        raw = str(text or "").strip()
        if not raw:
            return None
        for fmt in ("%Y-%m-%d", "%Y%m%d"):
            try:
                d = datetime.strptime(raw, fmt).date()
                break
            except ValueError:
                continue
        else:
            raise PulseError("日期要写成 2026-12-18 这样")
        if d > self.today():
            raise PulseError("不能查以后的日子")
        if d.year < 2000:
            raise PulseError("日期太早了")
        if d.weekday() >= 5:
            raise PulseError(f"{d.isoformat()} 是周末，不交易")
        return d

    def resolve_day(self, text) -> date:
        """日期参数 -> 交易日；不给就是最近一个交易日。最近这一段里不是交易日的、还没开盘的，说清楚。"""
        d = self.parse_day(text)
        info = self.trading_days()
        if d is None:
            return date.fromisoformat(info["latest"])
        iso, days = d.isoformat(), info["days"]
        if iso > info["latest"]:
            raise PulseError(f"{iso} 还没有开盘的数，最近一个交易日是 {info['latest']}")
        if not info["estimated"] and iso >= days[0] and iso not in days:
            raise PulseError(f"{iso} 不是交易日（以上证指数的日 K 为准），换一天看")
        return d

    # ------------------------------------------------------------ 股票 ----
    def stock_symbol(self, text) -> Symbol:
        raw = str(text or "").strip()
        if not raw:
            raise PulseError("要给股票代码或名称")
        if len(raw) > 20:
            raise PulseError("股票代码或名称太长了")
        try:
            return ds.resolve(raw)
        except SymbolError as exc:
            raise PulseError(str(exc)) from None

    @staticmethod
    def check_a_stock(sym: Symbol) -> None:
        if sym.market != "CN":
            raise PulseError(f"盘面只有 A 股的数，{sym.canonical} 不是 A 股")
        if sym.kind != "stock":
            raise PulseError(f"盘面只看 A 股个股，{sym.canonical} 是{'指数' if sym.kind == 'index' else 'ETF'}")

    # ---------------------------------------------------------- 涨停梯队 ----
    def _pool_ttl(self, day: date) -> float:
        if day < self.today():
            return 6 * 3600.0
        if not day_bar_final("CN", self.now()):
            return 30.0 if prices_moving("CN", self.now()) else 120.0
        return 1800.0

    def pool(self, kind: str, day: date) -> dict:
        return self.cache.fetch(("pool", kind, day.isoformat()), lambda: src.fetch_pool(kind, day),
                                lambda _v: self._pool_ttl(day))

    def _pools(self, day: date) -> tuple[dict, dict, set]:
        """四个池子 -> (取到并且是这一天的 {种类: 行}, 没取到的 {种类: 原因}, 东方财富还没有这一天的种类)。"""
        rows, errors, not_yet = {}, {}, set()
        for kind in src.POOLS:
            try:
                got = self.pool(kind, day)
            except DataError as exc:
                errors[kind] = str(exc)
                continue
            if got["latest"] and got["latest"] < day.isoformat():
                not_yet.add(kind)                       # 东方财富那边最近的交易日比这天早：给的是别的日子的数，不用
                continue
            rows[kind] = got["rows"]
        return rows, errors, not_yet

    def limit(self, day: date) -> dict:
        rows, errors, not_yet = self._pools(day)
        if not rows and errors and not not_yet:
            raise DataError("涨停池、炸板池、跌停池都没取到：" + _reason(next(iter(errors.values()))))
        iso = day.isoformat()
        pending = self.pools_pending(day)
        notes = [f"{src.POOL_NAMES[k]}没取到：{_reason(v)}" for k, v in errors.items()]
        available = any(rows.values())
        if not available:
            if not_yet:
                notes.append(f"东方财富那边还没有 {iso} 的涨停池（开盘以后才有）")
            elif pending:
                notes.append(f"{iso} 还没有涨停、跌停的股票（开盘前或刚开盘）")
            else:
                notes.append(f"东方财富没有 {iso} 的涨停池：它只给最近一段时间的（大约最近两三周的交易日）")
        elif pending:
            notes.append(f"盘中，数还会变（{self.now().strftime('%H:%M')} 取的）")
        up_rows, broken_rows = rows.get("up"), rows.get("broken")
        down_rows, y_rows = rows.get("down"), rows.get("yesterday")
        up = len(up_rows) if up_rows is not None else None
        broken = len(broken_rows) if broken_rows is not None else None
        down = len(down_rows) if down_rows is not None else None
        rate = round(broken / (up + broken), 4) if up is not None and broken is not None and up + broken else None
        ladder = self._ladder(up_rows or [])
        yesterday = self._yesterday(y_rows, up_rows, broken_rows, down_rows) if y_rows is not None else None
        return {
            "date": iso, "pending": pending, "available": available, "fetched_at": self.stamp(),
            "summary": {"up": up, "down": down, "broken": broken, "broken_rate": rate,
                        "max_boards": max((g["boards"] for g in ladder), default=0) if up is not None else None,
                        "yesterday": yesterday["stats"] if yesterday else None},
            "ladder": ladder,
            "broken": sorted(broken_rows or [], key=lambda r: (r.get("first_seal") or "99", r["symbol"])),
            "down": sorted(down_rows or [], key=lambda r: (-(r.get("days") or 0), -(r.get("seal_fund") or 0), r["symbol"])),
            "yesterday": yesterday,
            "errors": errors, "notes": notes,
        }

    @staticmethod
    def _ladder(up_rows: list[dict]) -> list[dict]:
        groups: dict[int, list[dict]] = {}
        for r in up_rows:
            groups.setdefault(int(r.get("boards") or 1), []).append(r)
        out = []
        for boards in sorted(groups, reverse=True):
            items = sorted(groups[boards], key=lambda r: (r.get("first_seal") or "99", r["symbol"]))
            out.append({"boards": boards, "count": len(items), "items": items})
        return out

    @staticmethod
    def _yesterday(y_rows: list[dict], up_rows, broken_rows, down_rows) -> dict:
        up_set = {r["symbol"] for r in up_rows} if up_rows is not None else None
        broken_set = {r["symbol"] for r in broken_rows or []}
        down_set = {r["symbol"] for r in down_rows or []}
        items = []
        for r in y_rows:
            if up_set is not None:
                again = r["symbol"] in up_set
            else:
                again = r.get("price") is not None and r.get("limit_price") is not None and r["price"] >= r["limit_price"] - 1e-6
            state = "up" if again else ("broken" if r["symbol"] in broken_set else ("down" if r["symbol"] in down_set else None))
            items.append({**r, "today": state})
        items.sort(key=lambda r: (-(r.get("change_pct") if r.get("change_pct") is not None else -1e9), r["symbol"]))
        groups: dict[int, list[dict]] = {}
        for r in items:
            groups.setdefault(int(r.get("y_boards") or 1), []).append(r)
        by_boards = []
        for boards in sorted(groups, reverse=True):
            g = groups[boards]
            again = sum(1 for r in g if r["today"] == "up")
            by_boards.append({"boards": boards, "count": len(g), "again": again, "rate": round(again / len(g), 4),
                              "avg_change": _mean([r.get("change_pct") for r in g])})
        changes = [r.get("change_pct") for r in items if r.get("change_pct") is not None]
        again_all = sum(1 for r in items if r["today"] == "up")
        stats = {"count": len(items), "again": again_all,
                 "again_rate": round(again_all / len(items), 4) if items else None,
                 "rise": sum(1 for c in changes if c > 0), "fall": sum(1 for c in changes if c < 0),
                 "avg_change": _mean(changes), "by_pool": up_set is not None}
        return {"items": items, "by_boards": by_boards, "stats": stats}

    # ------------------------------------------------------------ 龙虎榜 ----
    def _billboard_ttl(self, day: date) -> float:
        if day >= self.today():
            return 300.0
        if day >= self.latest_day() - timedelta(days=4):     # 最近一两个交易日的，东方财富可能还在补
            return 1800.0
        return 6 * 3600.0

    def billboard_rows(self, day: date) -> tuple[list[dict], list[str]]:
        return self.cache.fetch(("bb", day.isoformat()), lambda: src.billboard_day(day),
                                lambda _v: self._billboard_ttl(day))

    @staticmethod
    def group_billboard(rows: list[dict]) -> list[dict]:
        """一条原因一行 -> 一只股票一行（金额取第一条单日原因的），按净买额从大到小。"""
        groups: dict[str, list[dict]] = {}
        for r in rows:
            groups.setdefault(r["symbol"], []).append(r)
        keep = ("symbol", "name", "date", "close", "change_pct", "turnover_pct", "float_cap", "buy", "sell", "net_buy",
                "deal", "amount", "net_ratio_pct", "deal_ratio_pct", "board")
        items = []
        for recs in groups.values():
            single = [r for r in recs if not r["multi_day"]]
            main = single[0] if single else recs[0]
            reasons = list(dict.fromkeys([r["reason"] for r in single] + [r["reason"] for r in recs if r["multi_day"]]))
            item = {k: main.get(k) for k in keep}
            item.update(reasons=reasons, records=len(recs), multi_day=not single,
                        others=[{"reason": r["reason"], "buy": r["buy"], "sell": r["sell"], "net_buy": r["net_buy"]}
                                for r in recs if r["multi_day"] and r is not main])
            items.append(item)
        items.sort(key=lambda x: (x["net_buy"] is None, -(x["net_buy"] or 0), x["symbol"]))
        return items

    def billboard(self, text_day=None) -> dict:
        day = self.resolve_day(text_day)
        rows, skipped = self.billboard_rows(day)
        notes = []
        if not rows and not str(text_day or "").strip():
            prev = self.previous_day(day)
            if prev is not None:                        # 默认的那天还没出：退到前一个交易日（只退一次），写明
                notes.append(f"{day.isoformat()} 的龙虎榜还没出，这里是前一个交易日 {prev.isoformat()} 的")
                day = prev
                rows, skipped = self.billboard_rows(day)
        if not rows:
            notes.append(f"东方财富没有 {day.isoformat()} 的龙虎榜记录" + ("（当天的收盘以后才公布）" if day == self.today() else ""))
        items = self.group_billboard(rows)
        return {"date": day.isoformat(), "count": len(items), "records": len(rows), "items": items,
                "skipped": skipped, "partial": day >= self.today(), "fetched_at": self.stamp(), "notes": notes}

    def seats(self, text_day, symbol) -> dict:
        day = self.resolve_day(text_day)
        sym = self.stock_symbol(symbol)
        self.check_a_stock(sym)
        buy, sell = self.cache.fetch(("seats", day.isoformat(), sym.code), lambda: src.billboard_seats(day, sym.code),
                                     lambda _v: self._billboard_ttl(day))
        try:
            day_rows = [r for r in self.billboard_rows(day)[0] if r["symbol"] == sym.canonical]
        except DataError:
            day_rows = []
        info = {r["trade_id"]: r for r in day_rows}
        by_id: dict[str, dict] = {}
        for side, seats_ in (("buy", buy), ("sell", sell)):
            for s in seats_:
                rec = by_id.setdefault(s["trade_id"], {"trade_id": s["trade_id"], "reason": s["reason"], "buy": [], "sell": []})
                rec[side].append({k: s[k] for k in ("name", "buy", "sell", "net", "buy_pct", "sell_pct")})
        records: list[dict] = []
        for tid, rec in by_id.items():
            rec["buy"].sort(key=lambda x: -(x["buy"] or 0))
            rec["sell"].sort(key=lambda x: -(x["sell"] or 0))
            key = (tuple((x["name"], x["buy"], x["sell"]) for x in rec["buy"]),
                   tuple((x["name"], x["buy"], x["sell"]) for x in rec["sell"]))
            row = info.get(tid) or {}
            reason = rec["reason"] or row.get("reason") or ""
            same = next((r for r in records if r["_key"] == key), None)
            if same is not None:                        # 单日的几条原因席位一模一样：合成一条
                if reason and reason not in same["reasons"]:
                    same["reasons"].append(reason)
                continue
            investors = _investor_rows(rec["buy"], rec["sell"])
            records.append({"_key": key, "reasons": [reason] if reason else [],
                            "multi_day": any(w in reason for w in src.MULTI_DAY_WORDS),
                            "buy": rec["buy"], "sell": rec["sell"],
                            "by_investor": investors is not None, "investors": investors,
                            "totals": {k: row.get(k) for k in ("buy", "sell", "net_buy", "amount")} if row else None})
        for r in records:
            r.pop("_key")
        records.sort(key=lambda r: r["multi_day"])
        notes = [] if records else [f"东方财富没有 {sym.canonical} 在 {day.isoformat()} 的席位明细（这天可能没上榜）"]
        name = next((r["name"] for r in day_rows if r.get("name")), "")
        return {"symbol": sym.canonical, "name": name, "date": day.isoformat(), "records": records,
                "fetched_at": self.stamp(), "notes": notes}

    def stock_billboard(self, sym: Symbol) -> dict:
        self.check_a_stock(sym)
        today = self.today()
        start = today - timedelta(days=YEAR_DAYS)
        rows = self.cache.fetch(("bb_hist", sym.code, today.isoformat()),
                                lambda: src.billboard_history(sym.code, start, today), lambda _v: 1800.0)
        by_day: dict[str, list[dict]] = {}
        for r in rows:
            by_day.setdefault(r["date"], []).append(r)
        recent = []
        for d in sorted(by_day, reverse=True):
            recs = by_day[d]
            single = [r for r in recs if not r["multi_day"]]
            main = single[0] if single else recs[0]
            recent.append({"date": d, "reasons": list(dict.fromkeys(r["reason"] for r in recs)),
                           "net_buy": main["net_buy"], "change_pct": main["change_pct"], "multi_day": not single})
        name = next((r["name"] for r in rows if r.get("name")), "")
        return {"symbol": sym.canonical, "name": name, "since": start.isoformat(), "times_1y": len(by_day),
                "records_1y": len(rows), "last": recent[0]["date"] if recent else None, "recent": recent[:12],
                "fetched_at": self.stamp()}

    # ---------------------------------------------------------- 资金流向 ----
    def _flow_ttl(self) -> float:
        now = self.now()
        if prices_moving("CN", now):
            return 120.0
        if now.weekday() < 5 and now.time() < FLOW_FINAL:
            return 300.0
        return self._quiet_ttl()

    def sector_rows(self, kind: str) -> dict:
        """一类板块的排行（主力净流入从大到小）-> {"items", "total", "date", "fetched_at"}。

        腾讯的板块排行是取的那一刻的快照，没有时间戳：日期记成取的时候最近的交易日，时间记成取的时间。
        """
        if kind not in src.SECTOR_KINDS:
            raise PulseError("板块只能是 " + "、".join(f"{k}（{v}）" for k, v in src.SECTOR_KINDS.items()))

        def load() -> dict:
            got = src.sector_ranking(kind)
            return {**got, "date": self.latest_day().isoformat(), "fetched_at": self.stamp()}
        return self.cache.fetch(("sector", kind), load, lambda _v: self._flow_ttl())

    def sector_flow(self, kind: str = "hy", limit: int = 0) -> dict:
        got = self.sector_rows(kind)
        items = got["items"]
        day = date.fromisoformat(got["date"])
        pending = self.pools_pending(day)
        notes = []
        if pending:
            notes.append(f"盘中，数还会变（{got['fetched_at'][11:16]} 取的）")
        n = max(0, int(limit or 0))
        top = items[:n] if n else items
        bottom = list(reversed(items[-n:])) if n else []
        return {"kind": kind, "kind_name": src.SECTOR_KINDS[kind], "date": got["date"], "pending": pending,
                "total": got["total"], "items": top, "bottom": bottom, "fetched_at": got["fetched_at"], "notes": notes}

    def stock_flow(self, sym: Symbol, days: int = 20) -> dict:
        self.check_a_stock(sym)
        got = self.cache.fetch(("flow", sym.canonical), lambda: src.stock_flow(sym), lambda _v: self._flow_ttl())
        rows = got["rows"]
        n = max(1, min(int(days or 20), FLOW_MAX_DAYS))
        sums = {}
        for k in FLOW_SUMS:
            part = rows[-k:]
            if part:
                sums[str(k)] = {"days": len(part), **{c: _sum(part, c) for c in ("main", "super", "large", "medium", "small")}}
        last = rows[-1] if rows else None
        notes = []
        latest = self.latest_day()
        if last and last["date"] < latest.isoformat():
            notes.append(f"东方财富按日的资金流向最新到 {last['date']}（{latest.isoformat()} 的还没进来）")
        pending = bool(last) and self.flow_pending(date.fromisoformat(last["date"]))
        if pending:
            notes.append("当天的数还会变（东方财富 16:05 前后才更新完盘后的数）")
        if not rows:
            notes.append("东方财富没有给这只股票的按日资金流向")
        return {"symbol": sym.canonical, "name": got["name"], "date": last["date"] if last else None, "pending": pending,
                "rows": rows[-n:], "sums": sums, "fetched_at": self.stamp(), "notes": notes}

    # ------------------------------------------------------ 给别的模块的 ----
    def summary(self, text_day=None) -> dict:
        """pulse_summary（docs/qpan-plan.md 3.6）：哪一块没取到给 None，原因放进 notes。"""
        day = self.resolve_day(text_day)
        iso = day.isoformat()
        notes: list[str] = []

        limit = None
        try:
            got = self.limit(day)
            notes += got["notes"]
            if got["available"]:
                s = got["summary"]
                limit = {k: s[k] for k in ("up", "down", "broken", "broken_rate", "max_boards")}
                limit["ladder"] = [{"boards": g["boards"], "count": g["count"],
                                    "names": [r["name"] for r in g["items"]],
                                    "symbols": [r["symbol"] for r in g["items"]]} for g in got["ladder"]]
                limit["yesterday"] = s["yesterday"]
        except DataError as exc:
            notes.append(f"涨停梯队没取到：{_reason(exc)}")

        billboard = None
        try:
            rows, _skipped = self.billboard_rows(day)
            if rows:
                items = self.group_billboard(rows)
                brief = lambda x: {"symbol": x["symbol"], "name": x["name"], "net_buy": x["net_buy"],  # noqa: E731
                                   "reason": x["reasons"][0] if x["reasons"] else "", "multi_day": x["multi_day"]}
                billboard = {"count": len(items), "top": [brief(x) for x in items[:TOP_N]],
                             "bottom": [brief(x) for x in reversed(items[-TOP_N:]) if (x["net_buy"] or 0) < 0]}
            elif day == self.today():
                notes.append(f"{iso} 的龙虎榜还没出（收盘以后才公布）")
            else:
                billboard = {"count": 0, "top": [], "bottom": []}
                notes.append(f"东方财富没有 {iso} 的龙虎榜记录")
        except DataError as exc:
            notes.append(f"龙虎榜没取到：{_reason(exc)}")

        flow = None
        if day != self.latest_day():
            notes.append("板块资金流向只有最近一个交易日的（取的是那一刻的快照），查不了以前的")
        else:
            try:
                got = self.sector_flow("hy")
                if got["date"] == iso:
                    rows = [r for r in got["items"] if r.get("main") is not None]
                    pick = lambda r: {"name": r["name"], "net": r["main"]}  # noqa: E731
                    flow = {"kind": got["kind"], "kind_name": got["kind_name"], "date": got["date"],
                            "pending": got["pending"], "fetched_at": got["fetched_at"],
                            "industry_top": [pick(r) for r in rows[:TOP_N]],
                            "industry_bottom": [pick(r) for r in reversed(rows[-TOP_N:])]}
                else:
                    notes.append(f"板块资金流向是 {got['date']} 取的，不是 {iso} 的")
                notes += [n for n in got["notes"] if n not in notes]
            except DataError as exc:
                notes.append(f"板块资金流向没取到：{_reason(exc)}")
        return {"date": iso, "pending": self.pools_pending(day), "limit": limit, "billboard": billboard, "flow": flow,
                "notes": notes, "reminder": texts.FACTS_ONLY}

    def stock(self, symbol) -> dict:
        """pulse_stock（docs/qpan-plan.md 3.6）。不是 A 股个股的给 {"symbol", "supported": false, "notes"}。"""
        sym = self.stock_symbol(symbol)
        try:
            self.check_a_stock(sym)
        except PulseError as exc:
            return {"symbol": sym.canonical, "supported": False, "notes": [str(exc)], "reminder": texts.FACTS_ONLY}
        day = self.latest_day()
        notes: list[str] = []
        names: list[str] = []

        limit = None
        rows, errors, not_yet = self._pools(day)
        if errors or not_yet or not any(rows.values()):
            why = "；".join(f"{src.POOL_NAMES[k]}没取到：{_reason(v)}" for k, v in errors.items()) or f"东方财富还没有 {day.isoformat()} 的涨停池"
            notes.append(f"涨停、跌停的状态没取到（{why}）")
        else:
            def find(kind):
                return next((r for r in rows.get(kind) or [] if r["symbol"] == sym.canonical), None)
            up, broken, down, yest = find("up"), find("broken"), find("down"), find("yesterday")
            limit = {"state": None, "boards": 0, "date": day.isoformat(), "pending": self.pools_pending(day),
                     "y_boards": yest["y_boards"] if yest else 0}
            if up:
                limit.update(state="up", boards=up["boards"], first_seal=up["first_seal"], last_seal=up["last_seal"],
                             opened=up["opened"], seal_fund=up["seal_fund"])
            elif broken:
                limit.update(state="broken", opened=broken["opened"], first_seal=broken["first_seal"])
            elif down:
                limit.update(state="down", down_days=down["days"])
            for r in (up, broken, down, yest):
                if r and r.get("name"):
                    names.append(r["name"])

        billboard = None
        try:
            bb = self.stock_billboard(sym)
            billboard = {k: bb[k] for k in ("times_1y", "records_1y", "last", "since")}
            billboard["recent"] = bb["recent"][:5]
            if bb["name"]:
                names.append(bb["name"])
        except DataError as exc:
            notes.append(f"龙虎榜没取到：{_reason(exc)}")

        flow = None
        try:
            f = self.stock_flow(sym, 20)
            notes += f["notes"]
            last = f["rows"][-1] if f["rows"] else None
            if last:
                flow = {"date": f["date"], "pending": f["pending"], "today": last["main"],
                        "d5": f["sums"]["5"]["main"] if "5" in f["sums"] else None,
                        "d10": f["sums"]["10"]["main"] if "10" in f["sums"] else None,
                        "d20": f["sums"]["20"]["main"] if "20" in f["sums"] else None,
                        "today_detail": {k: last[k] for k in ("main_pct", "super", "large", "medium", "small")}}
            if f["name"]:
                names.append(f["name"])
        except DataError as exc:
            notes.append(f"资金流向没取到：{_reason(exc)}")
        return {"symbol": sym.canonical, "name": names[0] if names else "", "supported": True, "date": day.isoformat(),
                "limit": limit, "billboard": billboard, "flow": flow, "notes": notes, "reminder": texts.FACTS_ONLY}
