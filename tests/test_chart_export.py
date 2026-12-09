"""导出 Parquet：软件不带 pyarrow。本机的 Python 有就在服务里写；没有就借运行环境的工作进程（用户在「运行环境 → 装包」
里装的 pyarrow 只在那里 import 得到）；哪里都没有时回 409 + code "pyarrow" + 一步过去的地址。

pyarrow 一律是替身（测试的环境里没有它，也不去装）：服务里的用 sys.modules 换，工作进程里的放在「装包」装包的那个目录。"""

from __future__ import annotations

import json
import sys
import types
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest

from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.markets import MARKET_TZ
from stockagent.server.chart import extras

from .conftest import make_frame

AFTER = datetime(2025, 3, 1, 16, 0, tzinfo=MARKET_TZ["CN"])
REQ = {"symbol": "600000.SH", "count": 20, "indicators": [{"uid": "m", "id": "ma", "params": {"n1": 5}}]}

# 替身 pyarrow：记下每列的类型和值，write_table 写成 "PAR1" + JSON + "PAR1"
FAKE_INIT = '''
class _Arr:
    def __init__(self, values, type):
        self.values = list(values)
        self.type = type


class _Table:
    def __init__(self, cols, meta=None):
        self.cols = cols
        self.meta = meta

    def replace_schema_metadata(self, meta):
        return _Table(self.cols, meta)


def string():
    return "string"


def float64():
    return "float64"


def array(values, type=None):
    return _Arr(values, type)


def table(cols):
    return _Table(cols)
'''
FAKE_PARQUET = '''
import json


def write_table(table, buf):
    doc = {"cols": {k: [v.type, v.values] for k, v in table.cols.items()}, "meta": table.meta}
    buf.write(b"PAR1" + json.dumps(doc, ensure_ascii=False).encode() + b"PAR1")
'''


def decode(body: bytes) -> dict:
    assert body[:4] == b"PAR1" and body[-4:] == b"PAR1"
    return json.loads(body[4:-4])


@pytest.fixture
def market(monkeypatch):
    i = np.arange(60)
    df = make_frame(20 + np.sin(i / 5) + i * 0.02, start="2024-11-01")
    monkeypatch.setattr(ds, "get_history", lambda sym, start=None, end=None, **kw: SimpleNamespace(
        df=df, quality="vendor", note="", events=[], degraded=False))
    monkeypatch.setattr(ds, "get_quote", lambda sym: {"name": "测试股"})
    monkeypatch.setattr(ds, "get_minute_bars", lambda *a, **k: (_ for _ in ()).throw(DataError("没有分钟线")),
                        raising=False)
    return df


@pytest.fixture
def no_local_pyarrow(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyarrow", None)          # import pyarrow → ImportError，和没装一样
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", None)


def test_writer_gets_columns_and_meta(market, no_local_pyarrow):
    seen = {}

    def writer(columns, meta):
        seen.update(columns=columns, meta=meta)
        return b"PAR1-fake"
    name, body, media = extras.export(REQ, "parquet", now=AFTER, parquet=writer)
    assert name.endswith(".parquet") and name.startswith("600000.SH_day_qfq_") and body == b"PAR1-fake"
    assert media == "application/vnd.apache.parquet"
    cols = seen["columns"]
    assert list(cols)[:6] == ["date", "open", "high", "low", "close", "volume"] and len(cols["date"]) == 20
    assert any(k.startswith("MA_") for k in cols) and seen["meta"]["symbol"] == "600000.SH"
    with pytest.raises(extras.ParquetMissing, match="pyarrow"):
        extras.export(REQ, "parquet", now=AFTER)                # 不给写的函数、本机又没有


def test_local_pyarrow_types_follow_talyx(market, monkeypatch):
    pa = types.ModuleType("pyarrow")
    exec(FAKE_INIT, pa.__dict__)                                 # noqa: S102 —— 测试里自己写的替身
    pq = types.ModuleType("pyarrow.parquet")
    exec(FAKE_PARQUET, pq.__dict__)                              # noqa: S102
    pa.parquet = pq
    monkeypatch.setitem(sys.modules, "pyarrow", pa)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", pq)
    _, body, _ = extras.export(REQ, "parquet", now=AFTER)
    doc = decode(body)
    assert doc["cols"]["date"][0] == "string" and doc["cols"]["close"][0] == "float64"
    ma = next(k for k in doc["cols"] if k.startswith("MA_"))
    assert doc["cols"][ma][0] == "float64" and doc["cols"][ma][1][0] is not None
    assert doc["meta"]["period"] == "day" and "定下来" in doc["meta"]["note"]


def test_parquet_through_the_runtime(tmp_path, market, no_local_pyarrow):
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server.app import create_app
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers={"X-Requested-With": "stockagent"}) as c:
        url = "/api/chart/export?format=parquet"
        r = c.post(url, json=REQ)                                # 运行环境默认关着：说清楚，给去打开的地址
        assert r.status_code == 409 and r.json()["code"] == "pyarrow" and r.json()["link"] == "#/runtime/settings"
        rt = c.app.state.runtime
        rt.set_settings(enabled=True)
        token = c.get("/api/runtime/token").json()["token"]
        hdr = {"Origin": "http://localhost:8000", "X-Runtime-Token": token}
        assert c.post(url, json=REQ).status_code == 403          # 借运行环境要过它的门槛
        r = c.post(url, json=REQ, headers=hdr)                   # 装包的环境里也没有 pyarrow
        assert r.status_code == 409 and r.json()["link"] == "#/runtime/packages" and "装包" in r.json()["error"]
        # 照「装包」的样子放一个 pyarrow（替身）到装包用的环境里，工作进程就 import 得到
        pk = rt.packages
        site = pk.site_dir()
        (site / "pyarrow").mkdir(parents=True)
        (site / "pyarrow" / "__init__.py").write_text(FAKE_INIT, encoding="utf-8")
        (site / "pyarrow" / "parquet.py").write_text(FAKE_PARQUET, encoding="utf-8")
        pk.env_python.parent.mkdir(parents=True, exist_ok=True)
        pk.env_python.write_text("", encoding="utf-8")
        (pk.env_dir / "pyvenv.cfg").write_text(f"version = {sys.version_info[0]}.{sys.version_info[1]}.0\n",
                                               encoding="utf-8")
        rt.set_settings(enabled=False)                           # 扔掉起好的备用进程，换上看得到这个目录的
        rt.set_settings(enabled=True)
        token = c.get("/api/runtime/token").json()["token"]
        r = c.post(url, json=REQ, headers={**hdr, "X-Runtime-Token": token})
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("application/vnd.apache.parquet")
        assert 'filename="600000.SH_day_qfq_' in r.headers["content-disposition"]
        doc = decode(r.content)
        assert doc["cols"]["date"][0] == "string" and len(doc["cols"]["close"][1]) == 20
        assert doc["meta"]["symbol"] == "600000.SH"
