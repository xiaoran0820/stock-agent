"""行情模块（market2）测试共用的替身：把 data/http.py 底下的 requests 会话换成按网址回放 tests/market2_samples/ 里
真实录下来的返回（2026-12-08 录的）。走的仍是 http.get 自己的代码（限速、记健康表），只是不出网。

用法：在测试里要 `fake_net` 这个夹具（从这里 import），再用 `fake_net.add(条件, 返回)` 登记网址；
没登记的网址一律让测试失败，免得漏了替身去联网（conftest 的断网保护也会拦，这里先拦，报错更清楚）。
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from stockagent.data import eastmoney, health, http, nasdaq, wscn
from stockagent.data import service as ds

SAMPLES = Path(__file__).parent / "market2_samples"
BANNED = ("建议买入", "建议卖出", "目标价", "必涨", "稳赚")


def sample(name: str):
    path = SAMPLES / name
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


def no_recommending(text: str) -> None:
    """和 tests/test_tools_screen_signals.py 同一条规矩：不出现这几个词；"推荐"前面只能是"不是""不当"。"""
    import re
    assert not [w for w in BANNED if w in text], text
    assert all(m.start() >= 2 and text[m.start() - 2:m.start()] in ("不是", "不当")
               for m in re.finditer("推荐", text)), text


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
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


class FakeNet:
    def __init__(self) -> None:
        self.routes: list = []
        self.calls: list[tuple[str, dict]] = []

    def add(self, match, body, status: int = 200) -> None:
        """match：网址里要有的一段文字，或者 callable(url, params) -> bool。body：dict/list（JSON）、str、
        或者 callable(url, params) -> body。后登记的优先。"""
        self.routes.insert(0, (match, body, status))

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        params = dict(params or {})
        full = url
        query = parse_qs(urlsplit(url).query)
        params.update({k: v[0] for k, v in query.items() if k not in params})
        self.calls.append((full, params))
        for match, body, status in self.routes:
            ok = match(full, params) if callable(match) else match in full
            if ok:
                value = body(full, params) if callable(body) else body
                if isinstance(value, FakeResponse):
                    return value
                return FakeResponse(value, status)
        raise AssertionError(f"测试没有给这个网址准备替身：{full} {params}")

    def hits(self, part: str) -> int:
        return sum(1 for u, _ in self.calls if part in u)


@pytest.fixture
def fake_net(monkeypatch):
    net = FakeNet()
    monkeypatch.setattr(http._session, "get", net.get)
    monkeypatch.setattr(http, "MIN_INTERVAL", 0.0)
    for mod in (eastmoney, nasdaq, wscn):
        monkeypatch.setattr(mod, "MIN_INTERVAL", 0.0)
    ds._cache.clear()
    health.reset()
    from stockagent.server.market import events, overview
    overview.clear_cache()
    events.clear_cache()
    yield net
    ds._cache.clear()
    health.reset()
    overview.clear_cache()
    events.clear_cache()
