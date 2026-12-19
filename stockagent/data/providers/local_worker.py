"""本机程序的工作进程：MT5、IB Gateway / TWS、富途 OpenD 的 Python 包只在这里用，不进 QPan金融终端的主进程。

主进程（local.py）用 `python -u -m stockagent.data.providers.local_worker <mt5|ib|futu>` 起它，一问一答走标准输入输出，
一行一个 JSON：
  问 {"id": 1, "op": "test" | "bars" | "quote" | "shutdown", "args": {...}}
  答 {"id": 1, "ok": true, "result": ...}，或 {"id": 1, "ok": false, "code": "off" | "input" | "upstream", "message": "..."}
这里只做薄薄一层：连上程序、照原样取数；代码怎么认、时间怎么换算在主进程里做。

规矩：
- 只读。没有任何下单、改单、撤单、解锁交易的调用，也不改程序里的设置（tests/test_market2_providers_local.py 逐字检查）。
- 不替你打开或关掉程序。MT5 的 initialize() 在终端没开时会把它打开（官方文档），所以先找正在运行的 terminal64.exe，
  只连找得到的那一个；shutdown() 只断开连接（官方文档）。IB、富途先试端口，连不上就说程序没开。
- 只连本机。进程一开始就把 socket 的连接和域名解析限制在 127.0.0.1 / ::1 / localhost。
- 第三方包往标准输出打印的东西改去标准错误，免得搅乱一问一答。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import ntpath
import os
import socket
import subprocess
import sys
from datetime import date, datetime, timezone


class Fault(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ====================================================================== 只连本机 ====

def _loopback(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def loopback_only() -> None:
    """socket 的连接、域名解析只许本机。AF_UNIX 的地址是字符串，不受影响。"""
    real_connect, real_connect_ex, real_getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def check(address) -> None:
        if isinstance(address, tuple) and address and not _loopback(address[0]):
            raise PermissionError(f"本机程序的工作进程只连本机，不连 {address[0]}")

    def connect(self, address):
        check(address)
        return real_connect(self, address)

    def connect_ex(self, address):
        check(address)
        return real_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        if host is not None and not _loopback(host):
            raise socket.gaierror(socket.EAI_NONAME, f"本机程序的工作进程只连本机，不解析 {host}")
        return real_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.getaddrinfo = getaddrinfo


def probe(port: int, label: str) -> None:
    """先试一下端口：程序没开时直接说，不让第三方包去等、去重连。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            pass
    except OSError:
        raise Fault("off", f"127.0.0.1:{port} 连不上：{label}没开，或者端口不对") from None


def num(value) -> float | None:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


# ====================================================================== MetaTrader 5 ====

def windows_terminals() -> list[dict]:
    """正在运行的 MT5 终端（terminal64.exe）：进程号、路径、是不是便携模式。只在 Windows 上有。"""
    if sys.platform != "win32":
        return []
    script = ("Get-CimInstance Win32_Process -Filter \"Name='terminal64.exe'\" | "
              "ForEach-Object { '{0}|{1}|{2}' -f $_.ProcessId, $_.ExecutablePath, $_.CommandLine }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, timeout=15, creationflags=0x08000000)
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.stdout.splitlines():
        pid, _, rest = line.partition("|")
        path, _, command = rest.partition("|")
        if pid.strip().isdigit() and path.strip():
            found.append({"pid": int(pid), "path": path.strip(), "portable": "/portable" in command.lower()})
    return found


def same_path(a: str, b: str) -> bool:
    return ntpath.normcase(ntpath.normpath(a.strip().strip('"'))) == ntpath.normcase(ntpath.normpath(b.strip().strip('"')))


class MT5Worker:
    TIMEFRAME = {"1m": "TIMEFRAME_M1", "5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15", "1h": "TIMEFRAME_H1",
                 "1d": "TIMEFRAME_D1"}

    def __init__(self):
        import MetaTrader5  # noqa: N813 —— 包名就是这样
        self.mt5 = MetaTrader5
        self.path: str | None = None

    def terminals(self) -> list[dict]:
        fake = getattr(self.mt5, "__fake_processes__", None)      # 只有测试用的替身包有这个
        return list(fake()) if callable(fake) else windows_terminals()

    def connect(self, settings: dict):
        want = str(settings.get("terminal_path") or "").strip()
        running = self.terminals()
        if want:
            match = [t for t in running if same_path(t["path"], want)]
            if not match:
                raise Fault("off", "设置里的那个 MT5 没在运行：先自己打开它并登录（这里不会替你打开）")
            term = match[0]
        elif not running:
            raise Fault("off", "MT5 没在运行：先自己打开它并登录（这里不会替你打开）")
        elif len(running) > 1:
            raise Fault("input", f"开着 {len(running)} 个 MT5：在设置里填要连的那一个的路径（terminal64.exe 的完整路径）")
        else:
            term = running[0]
        if self.path is not None and same_path(self.path, term["path"]):
            info = self.mt5.terminal_info()
            if info is not None:
                return info
        if self.path is not None:
            self.mt5.shutdown()                                    # 只断开连接，不关终端
            self.path = None
        # 终端正开着才走到这里，initialize 只是连上它；不传账号密码，用终端里登录着的那个
        if not self.mt5.initialize(path=term["path"], portable=bool(term.get("portable"))):
            raise Fault("upstream", f"连不上开着的 MT5：{self.mt5.last_error()}")
        self.path = term["path"]
        info = self.mt5.terminal_info()
        if info is None:
            raise Fault("off", "MT5 开着，但还没准备好：确认已经登录了账户")
        if not getattr(info, "connected", False):
            raise Fault("upstream", "MT5 开着，但没连上券商的服务器")
        return info

    def symbol(self, code: str):
        info = self.mt5.symbol_info(code)
        if info is None:
            raise Fault("input", f"这个 MT5 里没有 {code}：品种名照券商的写法")
        if not getattr(info, "visible", True):
            raise Fault("input", f"{code} 没显示在 MT5 的「市场报价」窗口里：先在那里显示它（这里不改 MT5 的设置）")
        return info

    def op_test(self, args: dict) -> dict:
        info = self.connect(args.get("settings") or {})
        account = self.mt5.account_info()
        if account is None:
            raise Fault("off", "MT5 开着，但没有登录账户")
        return {"company": str(getattr(account, "company", "") or getattr(info, "company", "") or ""),
                "server": str(getattr(account, "server", "") or ""), "build": getattr(info, "build", None)}

    def op_bars(self, args: dict) -> dict:
        self.connect(args.get("settings") or {})
        code = str(args["code"])
        self.symbol(code)
        tf = getattr(self.mt5, self.TIMEFRAME[args["interval"]])
        start = datetime.fromtimestamp(int(args["start"]), timezone.utc)
        end = datetime.fromtimestamp(int(args["end"]), timezone.utc)
        rates = self.mt5.copy_rates_range(code, tf, start, end)
        if rates is None:
            raise Fault("upstream", f"MT5 没给 {code} 的 K 线：{self.mt5.last_error()}")
        rows = []
        for r in rates:
            rows.append([int(r["time"]), num(r["open"]), num(r["high"]), num(r["low"]), num(r["close"]),
                         num(r["tick_volume"]) or 0, num(r["real_volume"]) or 0])
        return {"rows": rows}

    def op_quote(self, args: dict) -> dict:
        self.connect(args.get("settings") or {})
        ticks = []
        for code in args.get("codes") or []:
            try:
                self.symbol(str(code))
            except Fault as exc:
                ticks.append({"error": str(exc)})
                continue
            tick = self.mt5.symbol_info_tick(str(code))
            if tick is None:
                ticks.append({"error": f"MT5 没给 {code} 的报价"})
                continue
            ticks.append({"time": int(tick.time), "bid": num(tick.bid), "ask": num(tick.ask), "last": num(tick.last)})
        return {"ticks": ticks}

    def shutdown(self) -> None:
        if self.path is not None:
            self.mt5.shutdown()                                    # 只断开连接（官方文档），终端照常开着
            self.path = None


# ====================================================================== Interactive Brokers ====

class IBWorker:
    def __init__(self):
        asyncio.set_event_loop(asyncio.new_event_loop())          # ib_async 的同步写法要当前线程有事件循环
        import ib_async
        self.lib = ib_async
        self.ib = None
        self.key: tuple[int, int] | None = None

    def connect(self, settings: dict):
        port, client = int(settings.get("port") or 4001), int(settings.get("client_id") or 17)
        if self.ib is not None and self.key == (port, client) and self.ib.isConnected():
            return self.ib
        self.shutdown()
        probe(port, "IB Gateway / TWS ")
        ib = self.lib.IB()
        try:
            try:                                                   # 只读；不拉账户、持仓、委托
                ib.connect("127.0.0.1", port, clientId=client, timeout=8, readonly=True, fetchFields=0)
            except TypeError:                                      # 老版本没有 fetchFields
                ib.connect("127.0.0.1", port, clientId=client, timeout=8, readonly=True)
        except (OSError, TimeoutError, ConnectionError, asyncio.TimeoutError) as exc:
            raise Fault("off", f"连不上 127.0.0.1:{port} 上的 IB Gateway / TWS（{type(exc).__name__}）："
                               f"确认它开着、登录了，API 设置里允许连接，Client ID 没被别的程序占着") from None
        self.ib, self.key = ib, (port, client)
        return ib

    def op_test(self, args: dict) -> dict:
        ib = self.connect(args.get("settings") or {})
        now = ib.reqCurrentTime()
        return {"server_version": ib.client.serverVersion(), "time": int(now.timestamp()) if now else None}

    def op_bars(self, args: dict) -> dict:
        ib = self.connect(args.get("settings") or {})
        code = str(args["code"])
        if args.get("market") == "HK":
            contract = self.lib.Stock(code.lstrip("0") or "0", "SEHK", "HKD")
        else:
            contract = self.lib.Stock(code.replace(".", " "), "SMART", "USD")
        end = datetime.fromtimestamp(int(args["end"]), timezone.utc)
        bars = ib.reqHistoricalData(contract, endDateTime=end, durationStr=str(args["duration"]),
                                    barSizeSetting=str(args["bar"]), whatToShow="TRADES", useRTH=True, formatDate=2,
                                    timeout=40)
        if not bars:
            raise Fault("upstream", f"IB 没给 {code} 的 K 线：可能是超时、没有这只的行情权限，或者这段时间没有成交")
        rows = []
        for b in bars:
            d = b.date
            if isinstance(d, datetime):                            # 分钟级：formatDate=2 时是带时区的 UTC 时间
                stamp = int((d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp())
            elif isinstance(d, date):                              # 日线：那一天
                stamp = d.strftime("%Y-%m-%d")
            else:
                stamp = str(d)[:10]
            rows.append([stamp, num(b.open), num(b.high), num(b.low), num(b.close), num(b.volume) or 0])
        return {"rows": rows}

    def shutdown(self) -> None:
        if self.ib is not None:
            try:
                self.ib.disconnect()                               # 断开自己的连接；IB Gateway 照常开着
            finally:
                self.ib, self.key = None, None


# ====================================================================== 富途 OpenD ====

class FutuWorker:
    def __init__(self):
        import futu
        self.lib = futu
        self.ctx = None
        self.port: int | None = None

    def connect(self, settings: dict):
        port = int(settings.get("port") or 11111)
        if self.ctx is not None and self.port == port:
            return self.ctx
        self.shutdown()
        probe(port, "富途 OpenD ")                                 # 先试端口：OpenD 没开时 futu-api 会一直在后台重连
        self.ctx = self.lib.OpenQuoteContext(host="127.0.0.1", port=port)   # 只有行情，没有交易
        self.port = port
        return self.ctx

    def check(self, ret, data) -> None:
        if ret != self.lib.RET_OK:
            raise Fault("upstream", f"OpenD 说：{str(data)[:200]}")

    def op_test(self, args: dict) -> dict:
        ctx = self.connect(args.get("settings") or {})
        ret, state = ctx.get_global_state()
        self.check(ret, state)
        return {"qot_logined": bool(state.get("qot_logined")), "server_ver": str(state.get("server_ver") or "")}

    def op_bars(self, args: dict) -> dict:
        ctx = self.connect(args.get("settings") or {})
        ktype = getattr(self.lib.KLType, str(args["ktype"]))
        rows, key, pages = [], None, 0
        while True:
            ret, frame, key = ctx.request_history_kline(str(args["code"]), start=args["start"], end=args["end"],
                                                        ktype=ktype, autype=self.lib.AuType.NONE, max_count=1000,
                                                        page_req_key=key)
            self.check(ret, frame)
            for r in frame.to_dict("records"):
                rows.append([str(r["time_key"]), num(r["open"]), num(r["high"]), num(r["low"]), num(r["close"]),
                             num(r["volume"]) or 0])
            pages += 1
            if key is None:
                return {"rows": rows, "more": False}
            if pages >= int(args.get("pages") or 10):
                return {"rows": rows, "more": True}

    def op_quote(self, args: dict) -> dict:
        ctx = self.connect(args.get("settings") or {})
        ret, frame = ctx.get_market_snapshot([str(c) for c in args.get("codes") or []])
        self.check(ret, frame)
        return {"rows": [{"code": r.get("code"), "name": r.get("name"), "last": num(r.get("last_price")),
                          "prev": num(r.get("prev_close_price")), "time": str(r.get("update_time") or "")}
                         for r in frame.to_dict("records")]}

    def shutdown(self) -> None:
        if self.ctx is not None:
            try:
                self.ctx.close()                                   # 关的是自己的连接；OpenD 照常开着
            finally:
                self.ctx, self.port = None, None


WORKERS = {"mt5": (MT5Worker, "MetaTrader5"), "ib": (IBWorker, "ib_async"), "futu": (FutuWorker, "futu-api")}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)                                                  # 往标准输出打印的东西改去标准错误
    sys.stdout = sys.stderr
    loopback_only()
    if not argv or argv[0] not in WORKERS:
        print(f"用法：python -m {__spec__.name if __spec__ else 'local_worker'} <{'|'.join(WORKERS)}>", file=sys.stderr)
        return 2
    cls, package = WORKERS[argv[0]]
    worker, broken = None, None
    try:
        worker = cls()
    except ImportError:
        broken = Fault("off", f"这台电脑上还没装 {package} 这个 Python 包")
    except Exception as exc:  # noqa: BLE001 —— 第三方包加载时可能抛任何东西，照实回给主进程
        broken = Fault("upstream", f"{package} 加载出错：{type(exc).__name__}: {str(exc)[:200]}")
    try:
        while True:
            line = sys.stdin.readline()
            if not line:                                           # 主进程没了
                break
            try:
                req = json.loads(line)
            except ValueError:
                continue
            rid, op = req.get("id"), str(req.get("op") or "")
            if op == "shutdown":
                break
            try:
                if broken is not None:
                    raise broken
                handler = getattr(worker, f"op_{op}", None)
                if handler is None:
                    raise Fault("input", f"工作进程不认识「{op[:20]}」")
                reply = {"id": rid, "ok": True, "result": handler(req.get("args") or {})}
            except Fault as exc:
                reply = {"id": rid, "ok": False, "code": exc.code, "message": str(exc)}
            except Exception as exc:  # noqa: BLE001
                reply = {"id": rid, "ok": False, "code": "upstream", "message": f"{type(exc).__name__}: {str(exc)[:300]}"}
            answers.write(json.dumps(reply, ensure_ascii=True, default=str) + "\n")
    finally:
        if worker is not None:
            try:
                worker.shutdown()
            except Exception:  # noqa: BLE001 —— 退出时尽量收尾
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
