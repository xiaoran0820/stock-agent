"""测试用的假 ib_async（tests/test_market2_providers_local.py），只有工作进程用到的几样，签名照 ib_async 3.1 的文档。"""

from datetime import date, datetime, timezone
from types import SimpleNamespace

from _fake_state import log, state


class Stock:
    def __init__(self, symbol="", exchange="", currency=""):
        self.symbol, self.exchange, self.currency = symbol, exchange, currency


class _Client:
    def serverVersion(self):  # noqa: N802 —— 照 ib_async 的名字
        return 178


class IB:
    def __init__(self):
        self.client = _Client()
        self._connected = False

    def connect(self, host="127.0.0.1", port=7497, clientId=1, timeout=4, readonly=False, account="",  # noqa: N803
                raiseSyncErrors=False, fetchFields=63):  # noqa: N803
        log("ib.connect", host=host, port=port, clientId=clientId, readonly=readonly, fetchFields=fetchFields)
        if state("ib").get("refuse"):
            raise ConnectionRefusedError("refused")
        self._connected = True
        return self

    def isConnected(self):  # noqa: N802
        return self._connected

    def disconnect(self):
        log("ib.disconnect")
        self._connected = False

    def reqCurrentTime(self):  # noqa: N802
        return datetime(2026, 12, 9, 14, 30, tzinfo=timezone.utc)

    def reqHistoricalData(self, contract, endDateTime, durationStr, barSizeSetting, whatToShow, useRTH,  # noqa: N802,N803
                          formatDate=1, keepUpToDate=False, chartOptions=(), timeout=60):  # noqa: N803
        log("ib.reqHistoricalData", symbol=contract.symbol, exchange=contract.exchange, currency=contract.currency,
            end=endDateTime.isoformat(), duration=durationStr, bar=barSizeSetting, what=whatToShow, rth=useRTH,
            formatDate=formatDate)
        bars = []
        for d, o, h, lo, c, v in state("ib").get("bars", []):
            when = date.fromisoformat(d) if len(d) == 10 else datetime.fromisoformat(d)
            bars.append(SimpleNamespace(date=when, open=o, high=h, low=lo, close=c, volume=v))
        return bars
