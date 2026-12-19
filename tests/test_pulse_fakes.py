"""盘面模块测试共用的替身：把 data/http.py 底下的 requests 会话换成按网址回放 tests/pulse_samples/ 里真实录下来的返回
（2026-12-19 周六录的，最近一个交易日是 12-18）。走的仍是 http.get 自己的代码（记健康表、报 HTTP 错误），只是不出网。

- 四个池子：12-18 的涨停、炸板、跌停、昨日涨停，12-17 的涨停；别的日子回"没有"（tc 0，和东方财富对太早的日子一样）。
- 龙虎榜：12-18 当天的全部记录、000721 近一年的记录、002630 在 12-18 的买卖席位；别的回 9201（没有数据）。
- 个股资金流向：000721、600519 两只；别的回 data: null（东方财富对没有的代码就这样回）。
- 板块：腾讯的申万一级、二级是整份；概念只录了第一页（200/811），后面几页由 `concept_page` 照第一页的格式造出来。

没登记的网址一律让测试失败（conftest 的断网保护也会拦，这里先拦，报错更清楚）。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from stockagent.data import eastmoney, health, http
from stockagent.data import service as ds
from stockagent.markets import CN_TZ
from stockagent.server.pulse import source as src
from stockagent.server.pulse.service import Pulse

SAMPLES = Path(__file__).parent / "pulse_samples"
NOW = datetime(2026, 12, 19, 10, 0, tzinfo=CN_TZ)          # 周六上午，最近一个交易日是 12-18
HOLIDAY = "2026-12-01"                                       # 假装这天休市，测"不是交易日"


def weekdays(start: date, end: date) -> list[str]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


DAYS = [d for d in weekdays(date(2026, 10, 12), date(2026, 12, 18)) if d != HOLIDAY]


def sample(name: str):
    return json.loads((SAMPLES / name).read_text(encoding="utf-8"))


def empty_pool(qdate: int = 20261218) -> dict:
    return {"rc": 0, "data": {"tc": 0, "qdate": qdate, "pool": []}}


EMPTY_DC = {"version": None, "result": None, "success": False, "message": "返回数据为空", "code": 9201}

POOL_FILES = {
    ("getTopicZTPool", "20261218"): "em_zt_20261218.json",
    ("getTopicZTPool", "20261217"): "em_zt_20261217.json",
    ("getTopicZBPool", "20261218"): "em_zb_20261218.json",
    ("getTopicDTPool", "20261218"): "em_dt_20261218.json",
    ("getYesterdayZTPool", "20261218"): "em_yzt_20261218.json",
}

FLOW_FILES = {"0.000721": "em_fflow_day_000721.json", "1.600519": "em_fflow_day_600519.json"}


def concept_page(offset: int, count: int) -> dict:
    """概念板块的一页：第一页是录下来的，后面照它的格式造（代码 pt9xxxxx，主力净流入从 -1 万元往下排）。"""
    first = sample("tx_sectors_gn_p0.json")
    total = int(first["data"]["total"])
    if offset == 0:
        return first
    template = first["data"]["rank_list"][0]
    rows = []
    for i in range(offset, min(offset + count, total)):
        r = dict(template)
        r.update(code=f"pt9{i:05d}", name=f"造的概念{i}", zljlr=str(-1.0 - i), zllr="10.0", zllc=str(11.0 + i))
        rows.append(r)
    return {"code": 0, "msg": "", "data": {"rank_list": rows, "offset": offset, "total": total}}


class FakeResponse:
    def __init__(self, body, status: int = 200) -> None:
        self.status_code = status
        self._body = body
        self.encoding = None
        self.headers = {}

    @property
    def text(self) -> str:
        return self._body if isinstance(self._body, str) else json.dumps(self._body, ensure_ascii=False)

    def json(self):
        return json.loads(self._body) if isinstance(self._body, str) else self._body


class PulseNet:
    """按网址回放样本。`refuse(网址里的一段)` 让那台主机回 HTTP 502；`override(条件, 返回)` 换掉某个返回。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.refused: set[str] = set()
        self.overrides: list = []

    def refuse(self, part: str) -> None:
        self.refused.add(part)

    def override(self, match, body) -> None:
        self.overrides.insert(0, (match, body))

    def hits(self, part: str) -> int:
        return sum(1 for u, _ in self.calls if part in u)

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        params = dict(params or {})
        params.update({k: v[0] for k, v in parse_qs(urlsplit(url).query).items() if k not in params})
        self.calls.append((url, params))
        if any(p in url for p in self.refused):
            return FakeResponse("<html>502 Bad Gateway</html>", 502)
        for match, body in self.overrides:
            if match(url, params):
                value = body(url, params) if callable(body) else body
                return value if isinstance(value, FakeResponse) else FakeResponse(value)
        return FakeResponse(self.route(url, params))

    @staticmethod
    def route(url: str, params: dict):
        if "push2ex.eastmoney.com" in url:
            name = urlsplit(url).path.strip("/")
            file = POOL_FILES.get((name, str(params.get("date"))))
            return sample(file) if file else empty_pool()
        if "datacenter-web.eastmoney.com" in url:
            report, flt = params.get("reportName"), str(params.get("filter") or "")
            if report == src.BILLBOARD[0]:
                if 'SECURITY_CODE="000721"' in flt:
                    return sample("em_lhb_hist_000721.json")
                if "SECURITY_CODE=" not in flt and "'2026-12-18'" in flt:
                    return sample("em_lhb_20261218.json")
                return EMPTY_DC
            if report in (src.SEATS_BUY[0], src.SEATS_SELL[0]):
                if '"002630"' in flt and "'2026-12-18'" in flt:
                    return sample("em_lhb_seats_buy_002630.json" if report == src.SEATS_BUY[0]
                                  else "em_lhb_seats_sell_002630.json")
                return EMPTY_DC
        if "push2his.eastmoney.com" in url:
            file = FLOW_FILES.get(str(params.get("secid")))
            return sample(file) if file else {"rc": 0, "rt": 21, "data": None}
        if "proxy.finance.qq.com" in url and "getRank" in url:
            kind = params.get("board_type")
            if kind in ("hy", "hy2"):
                return sample(f"tx_sectors_{kind}.json")
            if kind == "gn":
                return concept_page(int(params.get("offset") or 0), int(params.get("count") or 200))
        raise AssertionError(f"测试没有给这个网址准备替身：{url} {params}")


def make_pulse(now: datetime = NOW, days: list[str] | None = None) -> Pulse:
    p = Pulse(now=lambda: now)
    p._index_days = lambda: list(days if days is not None else DAYS)      # 交易日不去取上证指数
    return p


@pytest.fixture
def pulse_net(monkeypatch):
    net = PulseNet()
    monkeypatch.setattr(http._session, "get", net.get)
    monkeypatch.setattr(http, "MIN_INTERVAL", 0.0)
    monkeypatch.setattr(eastmoney, "MIN_INTERVAL", 0.0)
    monkeypatch.setattr(src, "MIN_INTERVAL", 0.0)
    ds._cache.clear()
    health.reset()
    yield net
    ds._cache.clear()
    health.reset()
