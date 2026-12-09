"""测试用的假 MetaTrader5 包（tests/test_market2_providers_local.py），只有工作进程用到的几样，签名照官方文档。

真的包没有 __fake_processes__：这里用它代替"在 Windows 上找正在运行的 terminal64.exe"。
真的 initialize() 在终端没开时会把它打开，所以测试要核对：没在运行时根本不调 initialize。
"""

from types import SimpleNamespace

from _fake_state import log, state

TIMEFRAME_M1, TIMEFRAME_M5, TIMEFRAME_M15, TIMEFRAME_H1, TIMEFRAME_D1 = 1, 5, 15, 16385, 16408
_RATE_FIELDS = ("time", "open", "high", "low", "close", "tick_volume", "spread", "real_volume")


def __fake_processes__():
    return state("mt5").get("processes", [])


def initialize(path=None, **kwargs):
    log("mt5.initialize", path=path, **kwargs)
    return bool(state("mt5").get("initialize_ok", True))


def shutdown():
    log("mt5.shutdown")


def last_error():
    return (-10003, "IPC initialize failed")


def terminal_info():
    t = state("mt5").get("terminal")
    return None if t is None else SimpleNamespace(**t)


def account_info():
    a = state("mt5").get("account")
    return None if a is None else SimpleNamespace(**a)


def symbol_info(symbol):
    s = state("mt5").get("symbols", {}).get(symbol)
    return None if s is None else SimpleNamespace(name=symbol, **s)


def symbol_info_tick(symbol):
    t = state("mt5").get("ticks", {}).get(symbol)
    return None if t is None else SimpleNamespace(**t)


def copy_rates_range(symbol, timeframe, date_from, date_to):
    log("mt5.copy_rates_range", symbol=symbol, timeframe=timeframe, date_from=date_from.isoformat(),
        date_to=date_to.isoformat())
    rows = state("mt5").get("rates", {}).get(symbol)
    return None if rows is None else [dict(zip(_RATE_FIELDS, r)) for r in rows]
