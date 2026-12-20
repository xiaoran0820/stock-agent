"""测试公用：断网保护；跳过重试前的等待；构造不联网的合成行情；记录对话后端回调的小工具。"""

from __future__ import annotations

import ipaddress
import os
import socket
import sys
import time

import numpy as np
import pandas as pd
import pytest

# ---------------------------------------------------------------- 断网保护 ----
# 测试一律不联网：行情、新闻用合成数据或录好的样本，模型服务用本机的模拟服务。以前没有东西拦着，漏了替身的测试
# 有网时照样通过（悄悄去连真实接口，结果跟着行情变，被限流时还连累手工验证），2026-12-03 就查出过一条。
# 这里在 pytest 进程里拦下本机以外的连接和域名解析：
#   · 当场抛 NetworkBlocked。它不是 OSError：requests、httpx 不会把它包成"连不上"，
#     代码里"取不到就降级"的处理（DataError 那一路）也接不住；
#   · 每个测试结束时再查一遍、报一次失败：中间被 except Exception 吞掉、或者发生在别的线程里，也漏不掉。
# 放行：127.0.0.0/8、::1、localhost、*.localhost（模拟的模型服务、桌面版的本机服务要用）；Unix 套接字；
#   给监听用的解析（AI_PASSIVE，tests/test_launchers.py 故意拿一个无效的监听地址去解析）；
#   IP 写法的解析（不发查询，真去连的时候再拦）。
# 本机上开着的代理（127.0.0.1:7890 这类）会把请求转出去，光看连的是不是本机拦不住，
#   所以测试进程里把 NO_PROXY 设成 *：环境变量和系统设置里的代理都不走，请求直接去连目标，在这里被拦下。
# 拦不到：另起的解释器（启动脚本、桌面版自检的测试用了子进程），以及不经过 Python 的 socket 模块的连接。
# 只在 pytest 里生效（pytest_configure 里才装上）：ios/fixtures.py 这类脚本也 import 这个文件，不能连它们一起拦。
# 对应的测试在 tests/test_no_network.py。


class NetworkBlocked(RuntimeError):
    """测试里要连本机以外的地址。"""


_attempts: list[str] = []            # 当前这个测试里被拦下的目标
_originals: dict[str, tuple] = {}    # 装上之前的样子（原来有没有、是什么），pytest 结束时还原


def _text(host) -> str | None:
    if isinstance(host, (bytes, bytearray)):
        return bytes(host).decode("ascii", "replace")
    return host if isinstance(host, str) else None


def _ip(host):
    try:
        return ipaddress.ip_address((_text(host) or "").split("%", 1)[0].strip("[]"))
    except ValueError:
        return None


def _is_local(host) -> bool:
    name = (_text(host) or "").strip().lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    ip = _ip(name)
    mapped = getattr(ip, "ipv4_mapped", None)        # ::ffff:127.0.0.1 这种写法
    return ip is not None and (ip.is_loopback or bool(mapped and mapped.is_loopback))


def _refuse(target: str):
    _attempts.append(target)
    raise NetworkBlocked(
        f"测试不许联网：正要连 {target}。给这个测试换上替身（行情用合成数据或录好的样本，模型服务用 tests/fake_llm.py）；"
        "本机地址（127.0.0.1、localhost）不受影响。说明在 tests/conftest.py「断网保护」。")


def _guarded_connect(name: str):
    real = getattr(socket.socket, name)

    def guarded(self, address, *args, **kwargs):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            pair = address if isinstance(address, tuple) else (address,)
            if not (pair and _is_local(pair[0])):
                _refuse(f"{_text(pair[0]) if pair else address}:{pair[1] if len(pair) > 1 else '?'}")
        return real(self, address, *args, **kwargs)

    guarded.__name__ = name
    return guarded


def _guarded_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if host and not flags & socket.AI_PASSIVE and not _is_local(host) and _ip(host) is None:
        _refuse(f"{_text(host)}:{port}（域名解析）")
    return _originals["getaddrinfo"][1](host, port, family, type, proto, flags)


def pytest_configure(config):
    if _originals:
        return
    for name in ("connect", "connect_ex"):
        _originals[name] = (name in vars(socket.socket), vars(socket.socket).get(name))
        setattr(socket.socket, name, _guarded_connect(name))
    _originals["getaddrinfo"] = (True, socket.getaddrinfo)
    socket.getaddrinfo = _guarded_getaddrinfo
    _originals["no_proxy"] = tuple(os.environ.get(name) for name in ("NO_PROXY", "no_proxy"))
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"


def pytest_unconfigure(config):
    for name in ("connect", "connect_ex"):
        if name in _originals:
            had, value = _originals.pop(name)
            if had:
                setattr(socket.socket, name, value)
            else:
                delattr(socket.socket, name)
    if "getaddrinfo" in _originals:
        socket.getaddrinfo = _originals.pop("getaddrinfo")[1]
    for name, value in zip(("NO_PROXY", "no_proxy"), _originals.pop("no_proxy", ())):
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def network_attempts():
    """每个测试结束时查一遍它有没有试过联网。故意去试的测试（tests/test_no_network.py）拿到这张单子，核对完自己清掉。"""
    _attempts.clear()
    yield _attempts
    if _attempts:
        tried = "、".join(dict.fromkeys(_attempts))
        _attempts.clear()
        pytest.fail(f"这个测试试图联网（{tried}），被断网保护拦下了：给它换上替身。说明在 tests/conftest.py「断网保护」。",
                    pytrace=False)


# ---------------------------------------------------------- 跳过重试前的等待 ----
# 重试、重连之前要等一会儿的代码，测试里不想真的等。以前的写法是 monkeypatch.setattr(wire.time, "sleep", lambda s: None)，
# 可 time 模块整个进程只有一份，wire.time 就是它：这样换掉的是所有人的 time.sleep。后果有三样：
#   · 测试自己"每 20 毫秒看一眼"的等待循环（test_agent_permissions.wait_for）变成空转，和干活的线程抢 GIL；
#   · 故意等 2 秒、看"等批准的时间不算进整轮时限"的那条测试，一秒也没等；
#   · 模拟的模型服务按剧本的停顿、别的线程里的轮询（Bot、通知）也都不停了。
# 2026-12-20 在 GitHub 的 Windows 机器上因此挂了一条（tests/test_agent_inputs.py 里第一条走 Anthropic 格式的）：
# 进程里第一次按这个格式发请求要现载入几十个模块，干活的线程每读一次文件都要等空转的主线程让出 GIL，
# Windows 上让一次约 15 毫秒，10 秒没等到。在 Mac 上把让出间隔调成 15.6 毫秒（sys.setswitchinterval）能照样复现；
# 12-09 同一条在 Windows 上是过的，所以是时好时坏。
# 现在按"谁调用的"挑：点了名的模块里的 time.sleep 不等，别处的照常。要跳过等待都用 skip_sleep，
# 不要再直接换 time.sleep（tests/test_skip_sleep.py 会查）。


def skip_sleep(monkeypatch, *modules) -> None:
    """让这几个模块（连同它们的子模块）里调用的 time.sleep 不用真的等；别处的 time.sleep 照常。测试结束时还原。

    例：skip_sleep(monkeypatch, wire, anthropic) —— wire.py 自己的重试、Anthropic SDK 的重试都不等。
    """
    names = tuple(module.__name__ for module in modules)
    current = time.sleep
    if hasattr(current, "skipped"):                   # 这条测试里已经换过一次：加上这几个名字就行
        current.skipped += names
        return

    def sleep(seconds):
        caller = sys._getframe(1).f_globals.get("__name__", "")
        if any(caller == name or caller.startswith(name + ".") for name in sleep.skipped):
            return None
        return current(seconds)

    sleep.skipped = names
    monkeypatch.setattr(time, "sleep", sleep)


# ---------------------------------------------------------------- 合成行情 ----


def make_frame(closes, opens=None, highs=None, lows=None, factor=None, start="2024-01-02", **flags) -> pd.DataFrame:
    """用给定的收盘价序列造一份引擎可用的行情表（默认无涨跌停、因子为 1）。"""
    c = np.asarray(closes, dtype=float)
    n = len(c)
    o = np.asarray(opens, dtype=float) if opens is not None else c.copy()
    h = np.asarray(highs, dtype=float) if highs is not None else np.maximum(o, c)
    l = np.asarray(lows, dtype=float) if lows is not None else np.minimum(o, c)
    f = np.asarray(factor, dtype=float) if factor is not None else np.ones(n)
    df = pd.DataFrame({
        "date": pd.bdate_range(start, periods=n),
        "open": o, "high": h, "low": l, "close": c, "volume": np.full(n, 1e6),
        "raw_open": o / f, "raw_high": h / f, "raw_low": l / f, "raw_close": c / f, "factor": f,
    })
    for name in ("up_open", "dn_open", "up_close", "dn_close"):
        df[name] = np.asarray(flags.get(name, np.zeros(n, dtype=bool)), dtype=bool)
    return df


@pytest.fixture
def random_frame() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    n = 420
    close = 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, n)))
    open_ = close * (1 + rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    df = make_frame(close, open_, high, low)
    df["volume"] = rng.uniform(5e5, 5e6, n)
    return df


class Recorder:
    """顶替 TurnSink：把对话后端的每次回调记下来，供断言。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, *args))
        return record

    def of(self, name: str) -> list[tuple]:
        return [c for c in self.calls if c[0] == name]

    def names(self) -> list[str]:
        out: list[str] = []
        for c in self.calls:
            if not (out and out[-1] == c[0] == "delta"):      # 连续的文字片段合并成一个
                out.append(c[0])
        return out
