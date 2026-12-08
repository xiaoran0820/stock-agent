"""华尔街见闻的财经日历：各国宏观数据的公布时间、预期、前值、公布值。2026-12-08 起（终端版的行情模块，事件日历用）。

GET https://api-one-wscn.awtmt.com/apiv1/finance/macrodatas?start=<unix 秒>&end=<unix 秒>
2026-12-08 实测（样本 tests/market2_samples/wscn_macro.json）：{"code": 20000, "message": "OK", "data": {"items": [...]}}，
每条有 public_date（公布时刻，unix 秒）、country、title、importance（1~3，3 最重要）、actual / forecast / previous / revised、
unit、uri。不分页，一次给整段。TalyxTerminal 的事件页也用这个接口（它还用 ForexFactory，这里没用）。

2026-12-09 又看了两天的真实数据（75 条），补三点：
- calendar_type 分两种：FD 是数据公布（有 uri、预期、前值），FE 是财经事件（议息会议、发布会、公司财报、展会，没有 uri），
  这里记成 kind = "data" / "event"；
- importance 有 4（美联储议息会议、博通财报这类），不止 1~3；
- 时间没定的条目（展会、"将于周三提交"、人民银行当月某天公布的 M2 和社融，两天共 17 条）public_date 都是当天
  北京时间 12:02:00，这里当成时间未定，time 给空字符串（不显示成 12:02）。
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta

from ..markets import CN_TZ
from . import http
from .http import DataError

URL = "https://api-one-wscn.awtmt.com/apiv1/finance/macrodatas"
SOURCE = "wscn"
MIN_INTERVAL = 1.0
MAX_DAYS = 31
TBD_CLOCK = "12:02:00"        # 时间未定的条目都落在这一刻（见上面的说明）

_lock = threading.Lock()
_last = 0.0


def _pace() -> None:
    global _last
    with _lock:
        wait = _last + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()


def _error(message: str) -> DataError:
    from . import health
    health.report(SOURCE, ok=False, error=message)
    return DataError(message)


def _text(v) -> str:
    return str(v if v is not None else "").strip()


def parse(data) -> list[dict]:
    if not isinstance(data, dict) or data.get("code") not in (20000, "20000"):
        msg = data.get("message") if isinstance(data, dict) else ""
        raise _error(f"华尔街见闻财经日历返回错误：{str(msg)[:80] or '格式不对'}")
    body = data.get("data")
    items = body.get("items") if isinstance(body, dict) else None
    if items is None:
        return []
    if not isinstance(items, list):
        raise _error("华尔街见闻财经日历返回的格式不对")
    out = []
    for it in items:
        if not isinstance(it, dict) or it.get("deleted_at"):
            continue
        try:
            ts = int(it.get("public_date"))
        except (TypeError, ValueError):
            continue
        when = datetime.fromtimestamp(ts, CN_TZ)
        try:
            importance = int(it.get("importance") or 0)
        except (TypeError, ValueError):
            importance = 0
        title = _text(it.get("title"))
        if not title:
            continue
        tbd = when.strftime("%H:%M:%S") == TBD_CLOCK
        out.append({"id": it.get("id"), "date": when.date().isoformat(), "time": "" if tbd else when.strftime("%H:%M"),
                    "ts": ts, "kind": "event" if _text(it.get("calendar_type")) == "FE" else "data",
                    "country": _text(it.get("country")), "country_id": _text(it.get("country_id")),
                    "title": title, "importance": importance, "unit": _text(it.get("unit")),
                    "actual": _text(it.get("actual")), "forecast": _text(it.get("forecast")),
                    "previous": _text(it.get("previous")), "revised": _text(it.get("revised")),
                    "url": _text(it.get("uri"))})
    out.sort(key=lambda x: (x["ts"], -x["importance"]))
    return out


def macro_calendar(start: date, end: date) -> list[dict]:
    """[start, end]（北京时间的日期，含两头）里公布的宏观数据。"""
    if end < start:
        raise ValueError("结束日期早于开始日期")
    if (end - start).days >= MAX_DAYS:
        raise ValueError(f"一次最多查 {MAX_DAYS} 天")
    t0 = int(datetime(start.year, start.month, start.day, tzinfo=CN_TZ).timestamp())
    t1 = int(datetime(end.year, end.month, end.day, tzinfo=CN_TZ).timestamp() + timedelta(days=1).total_seconds()) - 1
    _pace()
    return parse(http.get_json(URL, params={"start": t0, "end": t1}, timeout=10))
