"""本机程序的三家：MetaTrader 5、Interactive Brokers（IB Gateway / TWS）、富途 OpenD。只读行情，不下单。

三家的 Python 包（MetaTrader5、ib_async、futu-api）都不在必装的依赖里，装了才能用，页面上写怎么装。包只在工作进程里用
（`local_worker.py`）：主进程要用时起一个 `python -u -m stockagent.data.providers.local_worker <程序>`，一问一答走标准输入
输出。这样第三方包的全局状态、事件循环、后台线程和崩溃都关在子进程里；工作进程只连本机（127.0.0.1 / ::1）；
QPan金融终端关掉、这一家被关掉或换了设置、十分钟没用时停掉它。停掉的只是工作进程自己的连接：不会替你打开或关掉
MT5、IB Gateway、OpenD。

依据（2026-12-09 查）：
- MT5：官方文档 mql5.com/en/docs/python_metatrader5。initialize() 在终端没开时会把它打开，所以先找正在运行的
  terminal64.exe，找不到就不连；shutdown() 只断开连接。Talyx 的 mt5.py / mt5_worker.py（Apache-2.0）的做法：
  不传账号密码，按路径连正在运行的终端；K 线的时间是券商服务器的时间、按 UTC 的样子存（官方文档说是 UTC），
  要按服务器的时区换算。PyPI 上 MetaTrader5 只有 Windows 64 位的安装文件。
- IB：ib_async 的文档。connect(readonly=True)；reqHistoricalData 的 formatDate=2 让分钟级的时间是 UTC。
  Talyx 的 IbSource：whatToShow=TRADES、useRTH=True；分钟级最多 180 天、一次 2000 根，日线一次 365 天。
  默认端口照 ib_async 的说明：TWS 7497、IB Gateway 4001。
- 富途：OpenAPI 文档。OpenQuoteContext 只有行情；request_history_kline 一页 1000 根，time_key 港股、A 股是北京时间、
  美股是美东时间，分钟级标的是那根结束的时刻（Talyx 实测）；get_market_snapshot 一次最多 400 个；
  历史 K 线和快照每 30 秒最多 60 次。连之前先试端口，免得 futu-api 在 OpenD 没开时起一个一直重连的后台线程（Talyx 的做法）。

三家都没有在真实环境里验证过：这台电脑是 Mac，没有 MT5、IB Gateway、OpenD 和账户；测试用的是替身包（tests/fake_local/）。
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from ...markets import CN_TZ, US_TZ, parse_symbol
from .base import (INTERVAL_SECONDS, Config, Field, Provider, ProviderError, Quote, UpstreamError, check_range,
                   make_bars, parse_canonical, raw_code, sp)
from .keyed import _clipped, _us_ticker, rpm_field

WORKER_MODULE = "stockagent.data.providers.local_worker"
IDLE_SECONDS = 600                               # 十分钟没用就停掉工作进程（放掉 IB 的 client id、OpenD 的连接数）
_ROOT = Path(__file__).resolve().parents[3]      # 放 stockagent 包的目录：工作进程在这里起，`-m` 才找得到包
_CREDENTIAL = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH", re.I)
_CREDENTIAL_PREFIX = ("ANTHROPIC_", "OPENAI_", "AWS_", "AZURE_", "GOOGLE_", "GH_", "GITHUB_")
_ZONES: dict[str, object] = {}


def worker_env() -> dict[str, str]:
    """工作进程的环境：去掉名字像凭据的变量（只看名字，不读值）。"""
    env = {k: v for k, v in os.environ.items()
           if not _CREDENTIAL.search(k) and not k.upper().startswith(_CREDENTIAL_PREFIX)}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


class WorkerError(Exception):
    """工作进程回的错：code 是 off（程序没开、包没装）| input（问的东西不对）| upstream（程序回了错）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _pump(stream, lines: queue.Queue) -> None:
    try:
        for raw in iter(stream.readline, b""):
            lines.put(raw.decode("utf-8", "replace"))
    except (OSError, ValueError):
        pass
    lines.put(None)


def _drain(stream, tail: deque) -> None:
    try:
        for raw in iter(stream.readline, b""):
            text = raw.decode("utf-8", "replace").strip()
            if text:
                tail.append(text[:300])
    except (OSError, ValueError):
        pass


class WorkerLink:
    """一个本机程序的工作进程：要用时才起，一次只问一件事，十分钟没用就停掉。"""

    def __init__(self, program: str, label: str):
        self.program = program
        self.label = label
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue | None = None
        self._threads: list[threading.Thread] = []
        self._stderr: deque[str] = deque(maxlen=20)
        self._lock = threading.Lock()
        self._seq = 0
        self._idle: threading.Timer | None = None

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def call(self, op: str, args: dict, timeout: float):
        with self._lock:
            self._cancel_idle()
            try:
                return self._call(op, args, timeout)
            finally:
                self._arm_idle()

    def _call(self, op: str, args: dict, timeout: float):
        proc = self._ensure()
        self._seq += 1
        rid = self._seq
        try:
            proc.stdin.write((json.dumps({"id": rid, "op": op, "args": args}) + "\n").encode("utf-8"))
            proc.stdin.flush()
        except OSError:
            raise self._died() from None
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                self._stop()
                raise UpstreamError(f"{self.label}过了 {timeout:g} 秒没有回应：工作进程已经停掉，下次会重新连")
            try:
                raw = self._lines.get(timeout=left)
            except queue.Empty:
                continue
            if raw is None:                                    # 标准输出读到头：工作进程退出了
                raise self._died()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict) or msg.get("id") != rid:
                continue                                       # 上一次超时以后才到的回答
            if msg.get("ok"):
                return msg.get("result")
            raise WorkerError(str(msg.get("code") or "upstream"), str(msg.get("message") or "出错了")[:500])

    def _ensure(self) -> subprocess.Popen:
        if self.running:
            return self._proc
        self._stop()
        flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW：别弹一个黑框
        try:
            proc = subprocess.Popen([sys.executable, "-u", "-m", WORKER_MODULE, self.program],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    cwd=str(_ROOT), env=worker_env(), creationflags=flags)
        except OSError as exc:
            raise UpstreamError(f"{self.label}的工作进程起不来：{exc}") from None
        self._stderr.clear()
        lines: queue.Queue = queue.Queue()
        self._threads = [
            threading.Thread(target=_pump, args=(proc.stdout, lines), daemon=True, name=f"local-{self.program}-out"),
            threading.Thread(target=_drain, args=(proc.stderr, self._stderr), daemon=True,
                             name=f"local-{self.program}-err"),
        ]
        for t in self._threads:
            t.start()
        self._proc, self._lines = proc, lines
        return proc

    def _died(self) -> UpstreamError:
        code = None
        if self._proc is not None:
            try:                                               # 标准输出关了不等于进程已经收完尾，等一下拿退出码
                code = self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                code = None
        self._stop()
        tail = self._stderr[-1] if self._stderr else ""
        return UpstreamError(f"{self.label}的工作进程退出了（{code}）" + (f"：{tail[:200]}" if tail else ""))

    def _stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:                                           # 先请它自己收尾（断开连接），不行再停
                    proc.stdin.write(b'{"id": 0, "op": "shutdown", "args": {}}\n')
                    proc.stdin.flush()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
        finally:
            for t in self._threads:
                t.join(timeout=1)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def _arm_idle(self) -> None:
        if not self.running:
            return
        self._idle = threading.Timer(IDLE_SECONDS, self._idle_stop)
        self._idle.daemon = True
        self._idle.start()

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    def _idle_stop(self) -> None:
        if self._lock.acquire(blocking=False):                 # 正在问事情就算了，问完会重新计时
            try:
                self._stop()
            finally:
                self._lock.release()

    def close(self) -> None:
        with self._lock:
            self._cancel_idle()
            self._stop()


class LocalProvider(Provider):
    """本机程序的共同部分：查包装没装、起工作进程、把工作进程的错说成人话。"""

    kind = "local"
    hosts = ("127.0.0.1",)
    module = ""                                  # import 的名字
    package = ""                                 # pip 装的名字
    program = ""                                 # 工作进程里的哪一个
    program_name = ""                            # 给人看的程序名
    platform_note = ""
    timeouts = {"test": 25.0, "bars": 60.0, "quote": 20.0}
    min_interval = 0.0

    def __init__(self):
        super().__init__()
        self.link = WorkerLink(self.program, sp(self.program_name))

    def unavailable(self) -> str | None:
        if self.platforms and sys.platform not in self.platforms:
            return self.platform_note
        if getattr(sys, "frozen", False):
            return f"安装包里没有带 {self.package} 这个 Python 包，要从源码运行才能用"
        if importlib.util.find_spec(self.module) is None:
            importlib.invalidate_caches()                      # 开着的时候刚装上的，也要认得出来
            if importlib.util.find_spec(self.module) is None:
                return f"这台电脑上还没装 {self.package} 这个 Python 包"
        return None

    def ask(self, cfg: Config, op: str, args: dict, *, paced: bool = False):
        if paced:
            self._pacer.wait(self.rpm(cfg))
        t0 = time.monotonic()
        try:
            settings = {f.id: cfg.get(f.id) for f in self.fields if f.kind != "secret"}   # 带默认值；本机程序没有密钥
            out = self.link.call(op, {**args, "settings": settings}, self.timeouts.get(op, 30.0))
        except WorkerError as exc:
            self.note_failure(str(exc))
            if exc.code in ("off", "input"):
                raise ProviderError(str(exc)) from None
            raise UpstreamError(str(exc)) from None
        except UpstreamError as exc:
            self.note_failure(str(exc))
            raise
        with self._status_lock:
            self.status.ok((time.monotonic() - t0) * 1000)
        return out

    def release(self) -> None:
        self.link.close()

    def close(self) -> None:
        self.link.close()
        super().close()


# ====================================================================== 时间换算 ====

def _zone(name: str):
    from zoneinfo import ZoneInfo
    if name not in _ZONES:
        _ZONES[name] = ZoneInfo(name)
    return _ZONES[name]


SERVER_TZ = (("ny17", "纽约下午 5 点 = 0 点（UTC+2，美国夏令时 UTC+3；很多外汇券商这样）"),
             ("eu", "UTC+2，欧洲夏令时 UTC+3"),
             ("utc", "UTC（MT5 文档的说法）"))


def server_offset(utc_ts: int, rule: str) -> int:
    """券商服务器时间比 UTC 快几秒。"""
    if rule == "ny17":
        moment = datetime.fromtimestamp(utc_ts, _zone("America/New_York"))
        return int(moment.utcoffset().total_seconds()) + 7 * 3600
    if rule == "eu":                                           # 欧洲东部时间：UTC+2，按欧盟的夏令时 +3
        return int(datetime.fromtimestamp(utc_ts, _zone("Europe/Athens")).utcoffset().total_seconds())
    return 0


def to_server(utc_ts: int, rule: str) -> int:
    return utc_ts + server_offset(utc_ts, rule)


def from_server(server_ts: int, rule: str) -> int:
    """服务器时间（按 UTC 的样子存的秒数）→ 真正的 UTC。差的几小时只在夏令时切换时变，猜一次再校一次就够。"""
    guess = server_ts - server_offset(server_ts, rule)
    return server_ts - server_offset(guess, rule)


def _num(value) -> float | None:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


# ====================================================================== MetaTrader 5 ====

class MT5(LocalProvider):
    id = "mt5"
    name = "MetaTrader 5"
    vendor = "MetaQuotes（行情来自你的 MT5 券商）"
    markets = ("FX", "METAL", "INDEX", "CFD")
    provides = ("你的 MT5 券商给的品种（外汇、贵金属、指数和股票的差价合约……）的 K 线和买卖价",)
    intervals = ("1m", "5m", "15m", "1h", "1d")
    quotes = True
    module = package = "MetaTrader5"
    program, program_name = "mt5", "MT5"
    platforms = ("win32",)
    platform_note = "MetaTrader5 这个 Python 包只有 Windows 版（PyPI 上只有 Windows 64 位的安装文件）"
    docs = "https://www.mql5.com/en/docs/python_metatrader5"
    verified = "没有在真实环境里验证过：这台电脑是 Mac，没有 MT5；只用假的 MetaTrader5 包测过工作进程、找终端和时间换算"
    uses = ("数据源页「试一下」取 K 线和报价", "助手的「从登记的数据源取 K 线 / 查报价」两个工具")
    limits = ("只连已经开着、登录好的 MT5，不会替你打开或关掉它，也不改它的任何设置；品种要先显示在 MT5 的「市场报价」窗口里；"
              "能取多少历史看 MT5 的「图表最大柱数」；K 线的时间按设置里的服务器时区换成 UTC，日 K 记成服务器日期的 0 点；"
              "外汇、差价合约没有成交量，给的是 tick 数")
    install = ("在 Windows 上从源码运行（py -3 scripts\\bootstrap.py），再在项目的虚拟环境里装："
               ".venv\\Scripts\\pip install MetaTrader5。它不在必装的依赖里。")
    code_help = "品种名照你的券商在 MT5 里的写法：XAUUSD、EURUSD、US500……"
    fields = (Field("terminal_path", "MT5 的路径", default="", max_length=260,
                    help="开着好几个 MT5 时才要填：要连的那个 terminal64.exe 的完整路径；只开着一个就留空"),
              Field("server_tz", "券商服务器的时区", kind="select", default="ny17", options=SERVER_TZ,
                    help="MT5 给的时间是券商服务器的时间。拿不准就看 MT5 里某根 K 线的时间和北京时间差几小时"))
    _MAX_DAYS = {"1m": 30, "5m": 180, "15m": 365, "1h": 3 * 365, "1d": 20 * 365}

    @staticmethod
    def code(text: str) -> str:
        return raw_code(text)

    def test(self, cfg: Config) -> dict:
        info = self.ask(cfg, "test", {})
        where = "、".join(x for x in (info.get("company"), info.get("server")) if x) or "券商"
        return {"ok": True, "message": f"能用，连上了开着的 MT5（{where}，build {info.get('build')}）。只读行情，不会下单"}

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        code = self.code(symbol)
        asked, notes = start, []
        start, end = check_range(self, interval, start, end, self._MAX_DAYS)
        _clipped(asked, start, notes, self._MAX_DAYS, interval)
        rule = cfg.get("server_tz") or "ny17"
        out = self.ask(cfg, "bars", {"code": code, "interval": interval, "start": to_server(start, rule),
                                     "end": to_server(end, rule)}, paced=True)
        raw = out.get("rows") or []
        real = any(r[6] for r in raw)
        rows = [[int(t) if interval == "1d" else from_server(int(t), rule), o, h, lo, c, rv if real else tv]
                for t, o, h, lo, c, tv, rv in raw]
        notes += [f"服务器时区按「{dict(SERVER_TZ)[rule]}」换算",
                  "日 K 的时间记成服务器日期的 0 点" if interval == "1d" else "时间是每根开始的时刻，换成了 UTC",
                  "成交量是交易所的成交量" if real else "这个品种没有成交量，这里是 tick 数（报价变了几次）"]
        return make_bars(self, code, code, interval, rows, adjust="none", notes=notes)

    def quote(self, cfg: Config, symbols: list[str]) -> list[dict]:
        codes = [self.code(s) for s in symbols]
        rule = cfg.get("server_tz") or "ny17"
        out = self.ask(cfg, "quote", {"codes": codes})
        result = []
        for text, code, tick in zip(symbols, codes, out.get("ticks") or []):
            if not tick or tick.get("error"):
                result.append({"symbol": text, "code": code, "price": None,
                               "error": (tick or {}).get("error") or "MT5 没给这个品种的报价"})
                continue
            bid, ask, last = _num(tick.get("bid")), _num(tick.get("ask")), _num(tick.get("last"))
            price = last if last else (round((bid + ask) / 2, 6) if bid and ask else None)
            result.append(Quote(symbol=text, code=code, price=price,
                                time=from_server(int(tick["time"]), rule) if tick.get("time") else None,
                                extra={"bid": bid, "ask": ask, "source_detail": "MT5"}).view())
        return result


# ====================================================================== Interactive Brokers ====

class IBGateway(LocalProvider):
    id = "ib"
    name = "Interactive Brokers（IB Gateway / TWS）"
    vendor = "Interactive Brokers"
    markets = ("US", "HK")
    provides = ("美股、港股的 K 线（在你的 IB 行情权限之内）",)
    intervals = ("1m", "5m", "15m", "1h", "1d")
    quotes = False
    module = package = "ib_async"
    program, program_name = "ib", "IB Gateway / TWS"
    docs = "https://ib-api-reloaded.github.io/ib_async/api.html"
    verified = "没有在真实环境里验证过：这台电脑上没有 IB Gateway、TWS 和账户；只用假的 ib_async 包测过"
    uses = ("数据源页「试一下」取 K 线", "助手的「从登记的数据源取 K 线」工具")
    limits = ("要先开着 IB Gateway 或 TWS 并登录，在它的 API 设置里允许连接；只取常规交易时段的成交价 K 线；"
              "一次最多：1 分钟 5 天、5 分钟 25 天、15 分钟 75 天、1 小时 180 天、日线 365 天；"
              "IB 的历史数据有节奏限制，默认每分钟最多 6 次；2026 年 12 月起 IB 要 10.51 以上的 TWS / IB Gateway 才能用 API"
              "（ib_async 的说明）")
    install = ("从源码运行（./run.sh，Windows 用 py -3 scripts\\bootstrap.py），再在项目的虚拟环境里装："
               ".venv/bin/pip install ib_async（Windows：.venv\\Scripts\\pip install ib_async；要 Python 3.11 以上）。"
               "在 IB Gateway / TWS 的 API 设置里允许 socket 连接，最好勾上只读（Read-Only API）。它不在必装的依赖里。")
    code_help = "美股 AAPL 或 AAPL.US，港股 00700.HK"
    fields = (Field("port", "API 端口", kind="number", default=4001, min=1, max=65535,
                    help="IB Gateway 默认 4001，TWS 默认 7497（ib_async 的说明）；以你在 API 设置里填的为准"),
              Field("client_id", "Client ID", kind="number", default=17, min=0, max=999999,
                    help="和别的连着 IB 的程序不能重复"),
              rpm_field(6, "IB 的历史数据大约每 10 分钟最多 60 次"))
    _BAR = {"1m": "1 min", "5m": "5 mins", "15m": "15 mins", "1h": "1 hour", "1d": "1 day"}
    _MAX_DAYS = {"1m": 5, "5m": 25, "15m": 75, "1h": 180, "1d": 365}

    @staticmethod
    def code(text: str) -> tuple[str, str]:
        sym = parse_canonical(text)
        if sym is None:
            return "US", _us_ticker(text)
        if sym.market in ("US", "HK") and sym.kind != "index":
            return sym.market, sym.code
        raise ProviderError("IB 这里只取美股、港股的个股和 ETF")

    def test(self, cfg: Config) -> dict:
        info = self.ask(cfg, "test", {})
        when = datetime.fromtimestamp(info["time"], timezone.utc).strftime("%H:%M:%S UTC") if info.get("time") else "?"
        return {"ok": True, "message": f"能用，连上了 127.0.0.1:{int(cfg.get('port') or 4001)}（服务器版本 "
                                       f"{info.get('server_version')}，那边的时间 {when}）。只读行情，不会下单"}

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        market, code = self.code(symbol)
        asked, notes = start, []
        start, end = check_range(self, interval, start, end, self._MAX_DAYS)
        _clipped(asked, start, notes, self._MAX_DAYS, interval)
        end = min(end, int(time.time()))
        days = max(1, -(-(end - start) // 86400))
        out = self.ask(cfg, "bars", {"market": market, "code": code, "bar": self._BAR[interval], "end": end,
                                     "duration": f"{days} D"}, paced=True)
        rows = []
        for t, o, h, lo, c, v in out.get("rows") or []:
            ts = int(datetime.strptime(t, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) \
                if isinstance(t, str) else int(t)
            rows.append([ts, o, h, lo, c, v])
        notes += ["只有常规交易时段；成交价（TRADES）", "不复权",
                  "日 K 的时间是那天 UTC 0 点" if interval == "1d" else "时间是每根开始的时刻（UTC）"]
        return make_bars(self, f"{code}.{market}", code, interval, rows, adjust="none", notes=notes)


# ====================================================================== 富途 OpenD ====

class FutuOpenD(LocalProvider):
    id = "futu"
    name = "富途 OpenD"
    vendor = "富途（Futu / moomoo）"
    markets = ("HK", "US", "CN")
    provides = ("港股、美股、A 股的 K 线和快照报价（看你的富途行情权限）",)
    intervals = ("1m", "5m", "15m", "1h", "1d")
    quotes = True
    module, package = "futu", "futu-api"
    program, program_name = "futu", "富途 OpenD"
    docs = "https://openapi.futunn.com/futu-api-doc/"
    verified = "没有在真实环境里验证过：这台电脑上没有 OpenD 和富途账户；只用假的 futu 包测过"
    uses = ("数据源页「试一下」取 K 线和报价",)
    limits = ("要先开着 OpenD 并登录；只用行情接口（OpenQuoteContext），不碰交易接口；历史 K 线有额度："
              "最近 7 天里每取一只新的股票占 1 个（总资产不到 1 万港元的账户 100 个），所以助手不替你取；"
              "历史 K 线和快照每 30 秒最多 60 次；分钟级只有最近 8 年、日线最近 20 年；不复权；海外的账户取不了 A 股")
    install = ("从源码运行（./run.sh，Windows 用 py -3 scripts\\bootstrap.py），再在项目的虚拟环境里装："
               ".venv/bin/pip install futu-api（Windows：.venv\\Scripts\\pip install futu-api）。"
               "先打开富途 OpenD 并登录。它不在必装的依赖里。")
    code_help = "港股 00700.HK、美股 AAPL.US、A 股 600519.SH；也可以照富途的写法 HK.00700"
    fields = (Field("port", "OpenD 的 API 端口", kind="number", default=11111, min=1, max=65535,
                    help="OpenD 设置里的 API 监听端口，富途的示例用 11111"),
              rpm_field(60, "富途的历史 K 线和快照每 30 秒最多 60 次"))
    _KTYPE = {"1m": "K_1M", "5m": "K_5M", "15m": "K_15M", "1h": "K_60M", "1d": "K_DAY"}
    _MAX_DAYS = {"1m": 30, "5m": 90, "15m": 180, "1h": 365, "1d": 20 * 365}
    _PAGES = 10

    @staticmethod
    def code(text: str) -> str:
        t = (text or "").strip().upper()
        m = re.fullmatch(r"(HK|US|SH|SZ)\.([A-Z0-9.\-]{1,12})", t)
        if m:
            return f"{m[1]}.{m[2]}"
        sym = parse_canonical(t)
        if sym is None and t.isdigit() and len(t) == 6:
            try:
                sym = parse_symbol(t)
            except Exception:  # noqa: BLE001 —— 认不出就当成美股代码去查
                sym = None
        if sym is None:
            return f"US.{_us_ticker(t)}"
        if sym.market == "HK":
            return f"HK.{sym.code.zfill(5)}"
        if sym.market == "US":
            return f"US.{sym.code}"
        exchange = sym.canonical.rsplit(".", 1)[1]
        if exchange not in ("SH", "SZ"):
            raise ProviderError("富途没有北交所的行情")
        return f"{exchange}.{sym.code}"

    @staticmethod
    def zone(code: str):
        return US_TZ if code.startswith("US.") else CN_TZ      # 文档：港股、A 股是北京时间，美股是美东时间

    def test(self, cfg: Config) -> dict:
        info = self.ask(cfg, "test", {})
        if not info.get("qot_logined"):
            return {"ok": False, "message": "OpenD 开着，但还没登录行情：在 OpenD 里登录富途账号"}
        ver = f"（OpenD {info['server_ver']}）" if info.get("server_ver") else ""
        return {"ok": True, "message": f"能用，连上了 127.0.0.1:{int(cfg.get('port') or 11111)} 上的 OpenD{ver}，"
                                       f"行情已登录。只用行情接口，不碰交易接口"}

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        code = self.code(symbol)
        asked, notes = start, []
        start, end = check_range(self, interval, start, end, self._MAX_DAYS)
        _clipped(asked, start, notes, self._MAX_DAYS, interval)
        end = min(end, int(time.time()))
        tz = self.zone(code)
        day = lambda ts: datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")  # noqa: E731
        out = self.ask(cfg, "bars", {"code": code, "ktype": self._KTYPE[interval], "start": day(start),
                                     "end": day(max(start, end - 1)), "pages": self._PAGES}, paced=True)
        step = 0 if interval == "1d" else INTERVAL_SECONDS[interval]
        rows = []
        for key, o, h, lo, c, v in out.get("rows") or []:
            local = datetime.strptime(str(key)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz)
            ts = int(local.timestamp()) - step                 # 分钟级：富途按结束时刻标，换成开始的时刻
            if step and not start <= ts < end:
                continue
            rows.append([ts, o, h, lo, c, v])
        notes += ["不复权", "日 K 的时间是那天交易所当地 0 点" if interval == "1d"
                  else "富途的分钟 K 线按结束的时刻标，这里换成了开始的时刻（UTC）"]
        if out.get("more"):
            notes.append(f"数据太多，只取了前 {self._PAGES} 页（每页 1000 根）")
        return make_bars(self, code, code, interval, rows, adjust="none", notes=notes)

    def quote(self, cfg: Config, symbols: list[str]) -> list[dict]:
        codes = [self.code(s) for s in symbols]
        out = self.ask(cfg, "quote", {"codes": codes}, paced=True)
        got = {r.get("code"): r for r in out.get("rows") or []}
        result = []
        for text, code in zip(symbols, codes):
            r = got.get(code)
            if not r:
                result.append({"symbol": text, "code": code, "price": None, "error": "OpenD 没给这只的快照"})
                continue
            price, prev = _num(r.get("last")), _num(r.get("prev"))
            when = None
            if r.get("time"):
                try:
                    when = datetime.strptime(str(r["time"])[:19], "%Y-%m-%d %H:%M:%S").replace(
                        tzinfo=self.zone(code)).timestamp()
                except ValueError:
                    when = None
            chg = round((price / prev - 1) * 100, 3) if price and prev else None
            result.append(Quote(symbol=text, code=code, price=price, prev_close=prev, change_pct=chg, time=when,
                                name=str(r.get("name") or ""), extra={"source_detail": "富途 OpenD"}).view())
        return result


LOCAL = (MT5, IBGateway, FutuOpenD)
__all__ = ["LOCAL", "MT5", "IBGateway", "FutuOpenD", "WorkerLink", "WorkerError", "from_server", "to_server",
           "server_offset", "worker_env"]
