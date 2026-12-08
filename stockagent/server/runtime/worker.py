"""工作进程：跑调用方给的 Python 代码，把输出、结果、报错交回服务。和服务分开，崩了不连累服务。

怎么起来（服务那边见 process.py）：
  源码运行   python -I -X utf8 -c "<把项目根目录加进 sys.path，再调这里的 main>" <根目录> [选项…]
  安装包     <应用自己> --kanpan-runtime-worker [选项…]（packaging/desktop/launch.py 在开窗口之前认这个参数）

管道（codec.py 的帧）：
  请求       从标准输入来。启动时把 fd 0 复制一份留给自己读，再把 fd 0 指到空设备——用户代码起的子进程会继承 fd 0，
             不能让它们读走请求
  回应       启动时把 fd 1 复制一份留给自己写，再把 fd 1 指到 fd 2：C 扩展直接往 fd 1 写的、子进程的输出都不会搅乱回应
  标准错误   随便写，服务那边一直读着、只留最后一段；进程意外退出时附在说明里（faulthandler 的崩溃记录也在这里）

线程：
  主线程     一次处理一个请求；用户代码只在主线程里跑
  读线程     读请求："中断"当场处理，input() 的回答放进自己的队列，别的排给主线程。读到结尾（服务没了）整个退出
  发送线程   所有发回服务的帧都由它写。主线程跑用户代码时随时可能被中断（KeyboardInterrupt），要是在主线程里写管道、
             写到一半被打断，帧就坏了；所以主线程只往队列里放（SimpleQueue 的 put 是 C 写的，中途打断不了）
中断：读线程把 SIGINT 发给主线程（POSIX 用 pthread_kill：发给进程的信号可能落在别的线程上，叫不醒主线程里的 time.sleep）。
  Windows 上用 signal.raise_signal(SIGINT)（C 层的处理函数会置位 SIGINT 事件，叫醒 time.sleep）；不行时退到
  _thread.interrupt_main() 再置位 CPython 的 _PyOS_SigintEvent——后一个办法取自 TalyxTerminal 的
  modules/quant/native/kernel_launch.py（Apache-2.0）。Windows 上这两条都只在 CI 上跑到，没在用户的电脑上试过。
  SIGINT 的处理函数只在"正在跑用户代码"时抛 KeyboardInterrupt，别的时候什么都不做，所以中断不会打断收发和收尾。

只用标准库（numpy、pandas、matplotlib 用户代码用到了才有）。这个文件和 codec.py 是工作进程里唯一会被 import 的两个。
"""

from __future__ import annotations

import ast
import base64
import builtins
import io
import linecache
import os
import queue
import re
import signal
import sys
import threading
import time
import traceback
import types

from . import codec

STREAM_LIMIT = 1_000_000        # 每次执行，stdout、stderr 各保留多少字
CHUNK = 65_536                  # 一帧里最多放多少字的输出
MAX_DISPLAYS = 100              # 每次执行最多显示几样东西
TEXT_LIMIT = 20_000             # 一个显示里 text/plain 最多多少字
PNG_LIMIT = 8 * 1024 * 1024     # 一张图最多多少字节
TABLE_ROWS = 500                # 表格输出最多带几行
CHART_POINTS = 2000             # 自带的 chart() 一条线最多多少个点（多了等间隔抽）
CHART_SERIES = 8
VARIABLE_LIMIT = 300

# 变量列表里不显示的名字（Talyx 的 kernel_startup.py 也藏这几个，外加这里自带的两个函数）
HIDDEN = frozenset({"In", "Out", "exit", "quit", "get_ipython", "q", "display", "chart", "open"})

# 像凭据的环境变量：工作进程里不留（服务那边起进程时已经去掉了，这里再去一遍，防直接起的情况）
SECRET_PREFIXES = ("ANTHROPIC_", "OPENAI_", "CLAUDE_", "AWS_", "AZURE_")
SECRET_PARTS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "APIKEY", "ACCESS_KEY", "CREDENTIAL", "AUTH")


def looks_secret(name: str) -> bool:
    up = name.upper()
    return up == "STOCKAGENT_PASSWORD" or up.startswith(SECRET_PREFIXES) or any(p in up for p in SECRET_PARTS)


WORKER: "Worker | None" = None


def _on_sigint(signum, frame):
    if WORKER is not None and WORKER.executing:
        raise KeyboardInterrupt


def _block_sigint() -> None:
    """非主线程挡住 SIGINT：发给整个进程的 Ctrl+C 只会落到主线程上。"""
    if hasattr(signal, "pthread_sigmask"):
        try:
            signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        except (OSError, ValueError):
            pass


# ------------------------------------------------------------ 输出捕获 ----
class Capture(io.TextIOBase):
    """跑代码期间的 sys.stdout / sys.stderr：只往缓冲里攒，发送线程定时取走。超过上限的不留，记个数。"""

    def __init__(self, name: str, limit: int, wake) -> None:
        super().__init__()
        self.name = name
        self.limit = limit
        self.kept = 0
        self.dropped = 0
        self._parts: list[str] = []
        self._pending = 0
        self._lock = threading.Lock()
        self._wake = wake

    @property
    def encoding(self) -> str:
        return "utf-8"

    @property
    def errors(self) -> str:
        return "strict"

    def readable(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        raise io.UnsupportedOperation("这里的输出没有文件描述符")

    def write(self, s) -> int:
        if not isinstance(s, str):
            raise TypeError(f"write() argument must be str, not {type(s).__name__}")
        n = len(s)
        with self._lock:
            room = self.limit - self.kept
            if room <= 0:
                self.dropped += n
                return n
            if n > room:
                self.dropped += n - room
                s = s[:room]
            self.kept += len(s)
            self._parts.append(s)
            self._pending += len(s)
            big = self._pending >= CHUNK
        if big:
            self._wake()
        return n

    def note(self, text: str) -> None:
        """不算在上限里的一段（比如"后面的没有保留"）。"""
        with self._lock:
            self._parts.append(text)

    def flush(self) -> None:
        self._wake()

    def take(self) -> str:
        with self._lock:
            text = "".join(self._parts)
            self._parts = []
            self._pending = 0
        return text


class Exec:
    def __init__(self, rid, allow_input: bool, limit: int, wake) -> None:
        self.id = rid
        self.allow_input = allow_input
        self.stdout = Capture("stdout", limit, wake)
        self.stderr = Capture("stderr", limit, wake)
        self.displays = 0
        self.started = time.monotonic()


# ------------------------------------------------------------ 自带的图 ----
class Chart:
    """`chart(数据)` 的结果：页面用 SVG 画，不靠任何新依赖（matplotlib 要用户自己装）。"""

    def __init__(self, spec: dict) -> None:
        self.spec = spec

    def __repr__(self) -> str:
        title = self.spec.get("title") or {"line": "折线图", "bar": "柱状图"}.get(self.spec["kind"], "图")
        return f"<{title}：{len(self.spec['series'])} 条，{self.spec['points']} 个点>"


def _label(x):
    if x is None:
        return None
    if isinstance(x, bool):
        return str(x)
    if isinstance(x, (int, float)):
        return x if x == x and x not in (float("inf"), float("-inf")) else None
    iso = getattr(x, "isoformat", None)
    if callable(iso):
        try:
            text = iso()
            return text[:10] if text.endswith("T00:00:00") or text.endswith(" 00:00:00") else text
        except Exception:                                       # noqa: BLE001
            pass
    item = getattr(x, "item", None)
    if callable(item):
        try:
            return _label(item())
        except Exception:                                       # noqa: BLE001
            pass
    return str(x)


def _number(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def chart(data, kind: str = "line", title: str | None = None) -> Chart:
    """画一张简单的折线图或柱状图：Series、DataFrame（每个数值列一条）、{名字: 一串数}、一串数、二维数组都行。"""
    if kind not in ("line", "bar"):
        raise ValueError("kind 只能是 'line'（折线）或 'bar'（柱状）")
    x, series = None, []
    module = type(data).__module__ or ""
    if module.startswith("pandas") and hasattr(data, "columns"):
        x = list(data.index)
        for name in data.columns:
            col = data[name]
            if getattr(col.dtype, "kind", "O") in "biuf":
                series.append((str(name), list(col)))
    elif module.startswith("pandas") and hasattr(data, "index"):
        x = list(data.index)
        series.append((str(data.name) if data.name is not None else "值", list(data)))
    elif isinstance(data, dict):
        for name, values in data.items():
            series.append((str(name), list(values)))
    elif module.startswith("numpy") and getattr(data, "ndim", 1) == 2:
        for i in range(data.shape[1]):
            series.append((f"列 {i}", list(data[:, i])))
    else:
        series.append(("值", list(data)))
    if not series:
        raise ValueError("没有可以画的数值列")
    if len(series) > CHART_SERIES:
        series = series[:CHART_SERIES]
    n = max(len(values) for _, values in series)
    x = list(range(n)) if x is None else x[:n]
    step = max(1, -(-n // CHART_POINTS))
    picks = range(0, n, step)
    spec = {
        "kind": kind, "title": title or None, "points": n, "sampled": step > 1,
        "x": [_label(x[i]) if i < len(x) else i for i in picks],
        "series": [{"name": name, "values": [_number(values[i]) if i < len(values) else None for i in picks]}
                   for name, values in series],
    }
    return Chart(spec)


# ---------------------------------------------------------------- 表格 ----
def table_json(value, rows: int = TABLE_ROWS):
    """DataFrame / Series / 一二维数组 → 页面的表格（前 rows 行，每列的类型和缺失数）。别的东西返回 None。"""
    module = type(value).__module__ or ""
    if not (module.startswith("pandas") or module.startswith("numpy")):
        return None
    import json

    import pandas as pd

    frame = value
    if module.startswith("numpy"):
        if getattr(value, "ndim", 0) not in (1, 2) or getattr(value.dtype, "kind", "O") not in "biufcmMSU":
            return None
        frame = pd.DataFrame(value)
    elif isinstance(value, pd.Series):
        frame = value.to_frame(name=value.name if value.name is not None else "值")
    elif not isinstance(value, pd.DataFrame):
        return None
    shape = [int(frame.shape[0]), int(frame.shape[1])]
    plain = isinstance(frame.index, pd.RangeIndex) and frame.index.start == 0 and frame.index.step == 1
    if not plain or any(n is not None for n in frame.index.names):
        # 页面左边的行号就是第几行；别的索引（日期、从 100 开始的切片）当成一列放进来，不丢
        frame = frame.reset_index(allow_duplicates=True)
    head = frame.head(rows)
    columns = []
    for i, name in enumerate(head.columns):
        col = frame.iloc[:, i]
        if pd.api.types.is_bool_dtype(col):
            kind = "bool"
        elif pd.api.types.is_integer_dtype(col):
            kind = "int"
        elif pd.api.types.is_float_dtype(col):
            kind = "float"
        elif pd.api.types.is_datetime64_any_dtype(col):
            kind = "date"
        else:
            kind = "text"
        columns.append({"name": str(name), "type": kind, "missing": int(col.isna().sum())})
    data = json.loads(head.to_json(orient="values", date_format="iso", default_handler=str))
    return {"shape": shape, "columns": columns, "rows": data, "truncated": shape[0] > rows}


# ------------------------------------------------------------ 变量列表 ----
def _shape(value):
    try:
        shape = getattr(value, "shape", None)
        if shape is not None and not callable(shape):
            return " × ".join(f"{int(n):,}" for n in shape)
        if isinstance(value, (list, tuple, set, frozenset, dict, str, bytes)):
            return f"{len(value):,}"
    except Exception:                                           # noqa: BLE001 —— 用户对象
        return None
    return None


def _size(value):
    try:
        if hasattr(value, "memory_usage") and hasattr(value, "shape"):
            usage = value.memory_usage(deep=False)
            return int(usage.sum() if hasattr(usage, "sum") else usage)
        if hasattr(value, "nbytes"):
            return int(value.nbytes)
    except Exception:                                           # noqa: BLE001 —— 用户对象
        return None
    return None


def _brief(value) -> str:
    if value is None or isinstance(value, (bool, int, float, complex, str, bytes)):
        return codec.safe_repr(value, 80)
    if (type(value).__module__ or "").startswith("numpy") and getattr(value, "shape", None) == ():
        return codec.safe_repr(value, 80)
    return ""


_HERE = os.path.abspath(__file__)
PIP_RE = re.compile(r"^\s*[%!]\s*(pip3?|conda|mamba|micromamba|uv)\b")


def _magic_hint(line) -> str | None:
    """语法错误出在 IPython 的 % / ! 命令上时，换一句说得清的（拒绝 %pip 的提示取自 Talyx 的 kernel_startup.py）。"""
    text = (line or "").lstrip()
    if PIP_RE.match(text):
        return "格子里不能装包：请到「运行环境 → 装包」里装，装好后重启内核"
    if text.startswith(("%", "!")):
        return "这里是普通的 Python，不支持 IPython 的 % 和 ! 命令"
    return None


def _lib_name(path: str) -> str:
    p = path.replace("\\", "/")
    if "/site-packages/" in p:
        return p.split("/site-packages/", 1)[1].split("/", 1)[0].removesuffix(".py")
    if p.startswith("<frozen") or "/lib/python" in p or "/Lib/" in p:
        return "Python 标准库"
    return os.path.basename(p) or p


# ---------------------------------------------------------------- 本体 ----
class Worker:
    def __init__(self, out, files_dir: str | None) -> None:
        self.out = out
        self.files_dir = os.path.abspath(files_dir) if files_dir else None
        self.outbox: queue.SimpleQueue = queue.SimpleQueue()
        self.requests: queue.SimpleQueue = queue.SimpleQueue()
        self.inputs: queue.SimpleQueue = queue.SimpleQueue()
        self.executing = False
        self.current: Exec | None = None
        self.count = 0
        self.user_files: set[str] = set()
        self.main_ident = threading.main_thread().ident
        self.q_problem: str | None = None
        self.ns: dict = {"__name__": "__main__", "__doc__": None, "__builtins__": builtins,
                         "display": self.display, "chart": chart}

    # 收发 --------------------------------------------------------------------
    def put(self, header: dict, bufs=(), ex: Exec | None = None) -> None:
        self.outbox.put(("frame", header, list(bufs), ex))

    def wake(self) -> None:
        self.outbox.put(("flush", None, None, None))

    def _write(self, header: dict, bufs=()) -> None:
        try:
            codec.write_frame(self.out, header, bufs)
        except (BrokenPipeError, ConnectionError):
            os._exit(0)                                         # 服务没了
        except (OSError, ValueError) as exc:
            print(f"写回应出错：{exc}", file=sys.__stderr__ or sys.stderr)
            os._exit(4)

    def _flush(self, ex: Exec | None) -> None:
        if ex is None:
            return
        for cap in (ex.stdout, ex.stderr):
            text = cap.take()
            for i in range(0, len(text), CHUNK):
                self._write({"type": "stream", "id": ex.id, "name": cap.name, "text": text[i:i + CHUNK]})

    def sender(self) -> None:
        _block_sigint()
        while True:
            try:
                kind, header, bufs, ex = self.outbox.get(timeout=0.05)
            except queue.Empty:
                self._flush(self.current)
                continue
            if kind == "flush":
                self._flush(self.current)
                continue
            if ex is not None:
                self._flush(ex)
            try:
                self._write(header, bufs)
            except codec.CodecError as exc:                     # 头太大之类：至少让对方知道这一条没了
                self._write({"type": "fail", "id": header.get("id"), "error": f"回应发不出去：{exc}"})

    def reader(self, stream) -> None:
        _block_sigint()
        while True:
            try:
                frame = codec.read_frame(stream)
            except Exception as exc:                            # noqa: BLE001 —— 读坏了就没法接着跑
                print(f"读请求出错：{exc}", file=sys.__stderr__ or sys.stderr)
                os._exit(3)
            if frame is None:
                os._exit(0)                                     # 服务没了（管道关了）
            head, bufs = frame
            kind = head.get("type")
            if kind == "interrupt":
                self.interrupt_main()
            elif kind == "input_reply":
                self.inputs.put((head.get("id"), str(head.get("value", ""))))
            elif kind == "exit":
                os._exit(0)
            else:
                self.requests.put((head, bufs))

    def interrupt_main(self) -> None:
        if not self.executing:
            return
        if os.name == "nt":
            # 先用公开的办法：raise(SIGINT) 在这个线程里调 CPython 的 C 层处理函数，它既给主线程记上信号，
            # 又置位 SIGINT 事件（叫醒 time.sleep）。处理函数是 SIG_IGN / SIG_DFL 时不发（SIG_DFL 会让进程直接退出）。
            if callable(signal.getsignal(signal.SIGINT)):
                try:
                    signal.raise_signal(signal.SIGINT)
                    return
                except (OSError, ValueError):
                    pass
            import _thread

            _thread.interrupt_main()
            try:                                                # 叫醒 time.sleep（见文件开头）
                import ctypes

                event = ctypes.pythonapi._PyOS_SigintEvent
                event.restype = ctypes.c_void_p
                event.argtypes = []
                handle = event()
                if handle:
                    ctypes.windll.kernel32.SetEvent(ctypes.c_void_p(handle))
            except Exception:                                   # noqa: BLE001 —— 叫不醒也能在下一条语句停下
                pass
        else:
            try:
                signal.pthread_kill(self.main_ident, signal.SIGINT)
            except (OSError, ValueError):
                pass

    # 主循环 ------------------------------------------------------------------
    def loop(self) -> None:
        while True:
            try:
                head, bufs = self.requests.get()
            except KeyboardInterrupt:
                continue
            kind, rid = head.get("type"), head.get("id")
            try:
                if kind == "exec":
                    self.do_exec(head, bufs)
                elif kind == "set":
                    name = head.get("name")
                    if not (isinstance(name, str) and name.isidentifier()):
                        raise ValueError("变量名不对")
                    self.ns[name] = codec.decode(head.get("value"), bufs)
                    self.put({"type": "ok", "id": rid})
                elif kind == "get":
                    name = str(head.get("name", ""))
                    if name not in self.ns:
                        self.put({"type": "fail", "id": rid, "error": f"没有这个变量：{name}", "missing": True})
                    else:
                        out_bufs: list = []
                        value, _ = codec.encode(self.ns[name], out_bufs)
                        self.put({"type": "value", "id": rid, "value": value}, out_bufs)
                elif kind == "vars":
                    self.put({"type": "vars", "id": rid, "variables": self.variables()})
                elif kind == "table":
                    name = str(head.get("name", ""))
                    self.put({"type": "table", "id": rid, "table": table_json(self.ns[name]) if name in self.ns else None})
                elif kind == "ping":
                    self.put({"type": "pong", "id": rid})
                else:
                    self.put({"type": "fail", "id": rid, "error": f"不认识的请求：{kind}"})
            except codec.CodecError as exc:
                self.put({"type": "fail", "id": rid, "error": str(exc)})
            except Exception as exc:                            # noqa: BLE001 —— 工作进程自己的问题，报回去，接着跑
                self.put({"type": "fail", "id": rid, "error": f"工作进程出错：{type(exc).__name__}: {exc}"[:2000]})

    # 跑代码 ------------------------------------------------------------------
    def do_exec(self, head: dict, bufs) -> None:
        rid = head.get("id")
        notebook = head.get("mode") == "notebook"
        code = head.get("code")
        filename = str(head.get("filename") or "<代码>")
        returns = [str(n) for n in head.get("returns") or []]
        limit = int(head.get("stream_limit") or STREAM_LIMIT)
        ex = Exec(rid, bool(head.get("allow_input")), limit, self.wake)
        self.current = ex
        status, error, count = "ok", None, None
        self._drain_inputs()
        saved = sys.stdout, sys.stderr
        try:
            if not isinstance(code, str):
                raise ValueError("code 要是一段文字")
            if "inputs" in head:
                inputs = codec.decode(head["inputs"], bufs)
                if not isinstance(inputs, dict) or not all(isinstance(k, str) and k.isidentifier() for k in inputs):
                    raise ValueError("inputs 要是 {变量名: 值}")
                self.ns.update(inputs)
            if notebook:
                self.count += 1
                count = self.count
                filename = f"<单元格 [{count}]>"
            sys.stdout, sys.stderr = ex.stdout, ex.stderr
            self.executing = True
            try:
                self._run_source(code, filename, notebook)
            finally:
                self.executing = False
        except KeyboardInterrupt as exc:
            self.executing = False
            status, error = "interrupted", self._error(exc, interrupted=True)
        except codec.CodecError as exc:
            self.executing = False
            status, error = "error", {"ename": "InputError", "evalue": f"输入的数据解不开：{exc}", "line": None,
                                      "traceback": [], "text": f"输入的数据解不开：{exc}"}
        except BaseException as exc:                            # noqa: BLE001 —— 用户代码的任何异常（含 SystemExit）都报回去
            self.executing = False
            status, error = "error", self._error(exc)
        finally:
            self.executing = False
            sys.stdout, sys.stderr = saved
        for cap in (ex.stdout, ex.stderr):
            if cap.dropped:
                cap.note(f"\n…（输出太长，后面还有 {cap.dropped:,} 个字没有保留）\n")
        values, value_bufs, missing = {}, [], []
        for name in returns:
            if name not in self.ns:
                missing.append(name)
                continue
            try:
                values[name], _ = codec.encode(self.ns[name], value_bufs)
            except codec.CodecError as exc:
                if status == "ok":
                    status = "error"
                    error = {"ename": "ResultError", "evalue": f"取不回 {name}：{exc}", "line": None, "traceback": [],
                             "text": f"取不回 {name}：{exc}"}
        done = {"type": "done", "id": rid, "status": status, "error": error, "count": count, "values": values,
                "missing": missing, "seconds": round(time.monotonic() - ex.started, 4),
                "dropped": {"stdout": ex.stdout.dropped, "stderr": ex.stderr.dropped}}
        if notebook:
            done["variables"] = self.variables()
        self.put(done, value_bufs, ex)
        self.current = None

    def _run_source(self, code: str, filename: str, notebook: bool) -> None:
        self.user_files.add(filename)
        linecache.cache[filename] = (len(code), None, code.splitlines(True) or [""], filename)
        tree = compile(code, filename, "exec", flags=ast.PyCF_ONLY_AST, dont_inherit=True)
        last = None
        if notebook and tree.body and isinstance(tree.body[-1], ast.Expr):
            last = ast.Expression(tree.body.pop().value)
        exec(compile(tree, filename, "exec", dont_inherit=True), self.ns)
        if last is not None:
            value = eval(compile(last, filename, "eval", dont_inherit=True), self.ns)
            if value is not None:
                self.ns["_"] = value
                self.display(value, _result=True)
        if notebook:
            self._capture_figures()

    def _error(self, exc: BaseException, interrupted: bool = False) -> dict:
        """报错：行号是用户代码里的；调用栈只留用户代码那几层，库里的折成一行（做法取自 Talyx 的 kernel_startup.py）。"""
        if isinstance(exc, SyntaxError) and exc.filename in self.user_files:
            lines = [ln.rstrip("\n") for ln in traceback.format_exception_only(type(exc), exc)]
            evalue = str(exc.msg)
            hint = _magic_hint(exc.text)
            if hint:
                lines.append(hint)
                evalue = hint
            return {"ename": type(exc).__name__, "evalue": evalue, "line": exc.lineno,
                    "traceback": lines, "text": "\n".join(lines)}
        frames = traceback.extract_tb(exc.__traceback__)
        shown, hidden, where, started = [], 0, [], False
        for fr in frames:
            if fr.filename in self.user_files or self._in_files(fr.filename):
                started = True
                shown.append(fr)
            elif os.path.abspath(fr.filename) == _HERE:
                continue                                        # 运行环境自己的（中断时的信号处理）：不算用户要看的
            elif started:
                hidden += 1
                lib = _lib_name(fr.filename)
                if lib not in where:
                    where.append(lib)
        lines = ["Traceback (most recent call last):"] if shown else []
        for block in traceback.format_list(shown):
            lines.extend(block.rstrip("\n").split("\n"))
        if hidden:
            lines.append(f"  …（还有 {hidden} 层在 {'、'.join(where[:3])} 里）")
        if interrupted:
            lines.append("KeyboardInterrupt: 被中断了")
            evalue = "被中断了"
        else:
            lines.extend(ln.rstrip("\n") for ln in traceback.format_exception_only(type(exc), exc))
            evalue = str(exc)
            cause = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
            if cause is not None:
                lines.append(f"（起因：{type(cause).__name__}: {codec.safe_repr(str(cause), 300)}）")
        return {"ename": type(exc).__name__, "evalue": evalue[:2000], "line": shown[-1].lineno if shown else None,
                "traceback": lines[-200:], "text": "\n".join(lines)[-20000:]}

    def _in_files(self, path: str) -> bool:
        if not self.files_dir or not path or path.startswith("<"):
            return False
        try:
            return os.path.commonpath([os.path.abspath(path), self.files_dir]) == self.files_dir
        except ValueError:
            return False

    # 显示 --------------------------------------------------------------------
    def display(self, *objs, _result: bool = False) -> None:
        """把东西显示在输出里：表格、图、文字（和 Jupyter 的 display 一样）。"""
        ex = self.current
        if ex is None:
            return
        for obj in objs:
            ex.displays += 1
            if ex.displays > MAX_DISPLAYS:
                if ex.displays == MAX_DISPLAYS + 1:
                    ex.stderr.note(f"\n…（这一格显示的东西超过 {MAX_DISPLAYS} 样，后面的没有显示）\n")
                return
            output = {"output_type": "execute_result" if _result else "display_data", "data": self._bundle(obj),
                      "metadata": {}}
            if _result:
                output["execution_count"] = self.count
            self.put({"type": "display", "id": ex.id, "output": output}, (), ex)

    def _bundle(self, value) -> dict:
        data: dict = {}
        if isinstance(value, Chart):
            data["application/vnd.kanpan.chart+json"] = value.spec
        else:
            try:
                table = table_json(value)
            except Exception:                                   # noqa: BLE001 —— 表格做不出来就只给文字
                table = None
            if table is not None:
                data["application/vnd.kanpan.table+json"] = table
            png = self._png(value)
            if png is not None:
                data["image/png"] = png
        data["text/plain"] = codec.safe_repr(value, TEXT_LIMIT)
        return data

    def _png(self, value):
        raw = None
        try:
            t = type(value)
            if (t.__module__ or "").startswith("matplotlib") and hasattr(value, "savefig"):
                buf = io.BytesIO()
                value.savefig(buf, format="png", dpi=100, bbox_inches="tight")
                raw = buf.getvalue()
            elif not isinstance(value, type) and callable(getattr(value, "_repr_png_", None)):
                raw = value._repr_png_()
        except Exception:                                       # noqa: BLE001
            return None
        if not isinstance(raw, (bytes, bytearray)) or not raw:
            return None
        if len(raw) > PNG_LIMIT:
            return None
        return base64.b64encode(raw).decode("ascii")

    def _capture_figures(self) -> None:
        """matplotlib 画的图（Agg 后端，不弹窗）：每格跑完收进输出，再全部关掉，和 Jupyter 的 inline 一样。"""
        plt = sys.modules.get("matplotlib.pyplot")
        if plt is None:
            return
        try:
            for num in plt.get_fignums():
                self.display(plt.figure(num))
        finally:
            plt.close("all")

    # input() -----------------------------------------------------------------
    def _drain_inputs(self) -> None:
        while True:
            try:
                self.inputs.get_nowait()
            except queue.Empty:
                return

    def ask(self, prompt="", password: bool = False) -> str:
        ex = self.current
        if ex is None or not ex.allow_input or threading.get_ident() != self.main_ident:
            raise RuntimeError("这里不能用 input()：只有在笔记本里跑的格子能等输入")
        prompt = str(prompt)
        self.put({"type": "input_request", "id": ex.id, "prompt": prompt, "password": password}, (), ex)
        while True:
            try:
                rid, value = self.inputs.get(timeout=0.2)
            except queue.Empty:
                continue
            if rid == ex.id:
                break
        self.put({"type": "input_done", "id": ex.id}, (), ex)
        ex.stdout.write(f"{prompt}{'········' if password else value}\n")
        return value

    # 变量 --------------------------------------------------------------------
    def variables(self) -> list[dict]:
        out = []
        for name, value in list(self.ns.items()):
            if name.startswith("_") or name in HIDDEN:
                continue
            if isinstance(value, (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, types.MethodType, type)):
                continue
            out.append({"name": name, "type": type(value).__name__, "shape": _shape(value), "size": _size(value),
                        "repr": _brief(value)})
            if len(out) >= VARIABLE_LIMIT:
                break
        return out


# ---------------------------------------------------------------- 启动 ----
def _parse(argv: list[str]) -> dict:
    opts = {"files": None, "site": [], "preload_q": False, "no_network": False, "warm": False}
    it = iter(argv)
    for arg in it:
        if arg == "--files":
            opts["files"] = next(it, None)
        elif arg == "--site":
            opts["site"].append(next(it, ""))
        elif arg == "--preload-q":
            opts["preload_q"] = True
        elif arg == "--no-network":
            opts["no_network"] = True
        elif arg == "--warm":
            opts["warm"] = True
    return opts


def _take_pipes():
    """把请求、回应的管道换成私有的文件描述符；fd 0 指到空设备，fd 1 指到 fd 2（见文件开头）。"""
    proto_in = os.fdopen(os.dup(0), "rb")
    proto_out = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)
    _ensure_stderr()
    sys.stdin = open(os.devnull, encoding="utf-8")                  # noqa: SIM115 —— 进程活多久它就开多久
    sys.stdout = sys.stderr
    return proto_in, proto_out


def _ensure_stderr() -> None:
    """安装包是窗口程序（console=False）：Windows 上它的 sys.stderr 可能是 None，可 fd 2 其实是服务给的管道。
    这时自己包一个，报错、faulthandler 的崩溃记录才写得出去。（没有在打好的安装包里验证过。）"""
    try:
        if sys.stderr is not None:
            sys.stderr.fileno()
            return
    except (AttributeError, OSError, ValueError):
        pass
    try:
        stream = io.TextIOWrapper(io.FileIO(2, "w", closefd=False), encoding="utf-8", errors="replace",
                                  line_buffering=True)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")            # noqa: SIM115
    sys.stderr = sys.__stderr__ = stream


def _setup_paths(opts: dict) -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p not in ("", ".") and os.path.abspath(p) != here]
    if opts["site"]:
        import site

        for folder in opts["site"]:
            if folder and os.path.isdir(folder):
                site.addsitedir(folder)                         # 加在最后：软件自带的版本优先
    if opts["files"] and os.path.isdir(opts["files"]):
        sys.path.append(opts["files"])                          # 用户自己的 .py：也在最后，别的包不会被同名文件盖掉


def _scrub_environment() -> None:
    for name in [n for n in os.environ if looks_secret(n)]:
        os.environ.pop(name, None)
    try:                                                        # 用户代码间接调 get_settings() 时别把项目的 .env 读进环境
        import stockagent.config as config

        config._load_dotenv = lambda: {}
    except Exception:                                           # noqa: BLE001
        pass


def _no_network() -> None:
    """只在测试里用：本机以外的连接一律拒绝（tests/conftest.py 的断网保护拦不到子进程）。"""
    import ipaddress
    import socket

    def local(host) -> bool:
        if isinstance(host, (bytes, bytearray)):
            host = bytes(host).decode("ascii", "replace")
        name = str(host or "").strip().lower().rstrip(".").strip("[]").split("%", 1)[0]
        if name in ("localhost", "") or name.endswith(".localhost"):
            return True
        try:
            return ipaddress.ip_address(name).is_loopback
        except ValueError:
            return False

    def refuse(host):
        raise OSError(f"测试里的工作进程不许联网：{host}")

    def wrap(real):
        def guarded(self, address, *args, **kwargs):
            if self.family in (socket.AF_INET, socket.AF_INET6):
                host = address[0] if isinstance(address, tuple) else address
                if not local(host):
                    refuse(host)
            return real(self, address, *args, **kwargs)
        return guarded

    socket.socket.connect = wrap(socket.socket.connect)
    socket.socket.connect_ex = wrap(socket.socket.connect_ex)
    real_gai = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if host is not None and not local(host):
            try:
                ipaddress.ip_address(str(host).strip("[]"))
            except ValueError:
                refuse(host)
        return real_gai(host, *args, **kwargs)

    socket.getaddrinfo = getaddrinfo


class MissingQ:
    """q 没载进来时放在命名空间里的替身：一用就说清为什么（不然只会看到 NameError: name 'q' is not defined）。"""

    def __init__(self, why: str) -> None:
        self._why = why

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise RuntimeError(self._why)

    def __repr__(self) -> str:
        return f"<q 不能用：{self._why}>"


def _preload_q(worker: Worker) -> None:
    import importlib

    target = "stockagent.server.research.qapi"
    try:
        worker.ns["q"] = importlib.import_module(target)
        return
    except ModuleNotFoundError as exc:
        if exc.name and target.startswith(exc.name):
            worker.q_problem = "q 还不能用：量化模块的 q 入口（stockagent/server/research/qapi.py）还没写好"
        else:
            worker.q_problem = f"q 载入出错：缺少 {exc.name}"
    except Exception as exc:                                    # noqa: BLE001
        worker.q_problem = f"q 载入出错：{type(exc).__name__}: {exc}"[:500]
    worker.ns["q"] = MissingQ(worker.q_problem)


def main(argv: list[str] | None = None) -> int:
    global WORKER
    opts = _parse(list(argv or []))
    proto_in, proto_out = _take_pipes()
    try:
        import faulthandler

        faulthandler.enable(file=sys.__stderr__ or sys.stderr)
    except Exception:                                           # noqa: BLE001
        pass
    signal.signal(signal.SIGINT, _on_sigint)
    _setup_paths(opts)
    _scrub_environment()
    if opts["no_network"]:
        _no_network()
    import warnings

    warnings.filterwarnings("ignore", message=".*non-interactive.*")      # Agg 后端上 plt.show() 的提示
    sys.argv = [""]
    worker = WORKER = Worker(proto_out, opts["files"])
    builtins.input = lambda prompt="": worker.ask(prompt)
    try:
        import getpass

        getpass.getpass = lambda prompt="Password: ", stream=None: worker.ask(prompt, password=True)
    except Exception:                                           # noqa: BLE001
        pass
    threading.Thread(target=worker.sender, name="runtime-sender", daemon=True).start()
    if opts["warm"]:                                            # 备用进程：先把常用的库 import 好，用的时候省半秒
        for name in ("numpy", "pandas"):
            try:
                __import__(name)
            except Exception:                                   # noqa: BLE001 —— 没装就算了
                pass
    if opts["preload_q"]:
        _preload_q(worker)
    import platform

    worker.put({"type": "hello", "pid": os.getpid(), "python": platform.python_version(), "executable": sys.executable,
                "frozen": bool(getattr(sys, "frozen", False)), "q": worker.q_problem})
    threading.Thread(target=worker.reader, args=(proto_in,), name="runtime-reader", daemon=True).start()
    worker.loop()
    return 0
