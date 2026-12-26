"""用 Python 写的因子和策略：代码在运行环境的工作进程里跑（tx-runtime 的 `rt.session`），这里管约定、检查、传数据、
对齐结果、出错指到行。页面、`docs/tx-quant-notes.md` 第 4 节照这里写。

约定：

    def score(bars, params):
        # 打分：返回日期 × 股票的表（DataFrame），越大越想持有。当因子评估、当组合回测的打分都行
        return -bars.close.pct_change(params["n"], fill_method=None)

    def weights(bars, params):
        # 或者直接给目标仓位（只能当组合回测用）：日期 × 股票的表，有值的那一行是调仓日（那天收盘后定，按成交方式成交）；
        # 每行加起来不超过 1，不能是负的（不做空）；不调仓的日子整行留空（NaN）
        ...

- `bars` 和笔记本里 `q.data()` 的结果一样（.close .open .high .low .volume .factor .raw_close 是日期 × 股票的表，
  .names .lots .market .annualization），只有留出期以前的数据；`params` 是规格里的参数（数、字符串、真假）。
- 「按当时的成分股」的池：`bars.member` 是日期 × 股票的真假表（那天在不在名单里；别的池是 None），表里有历史上进过名单的
  全部股票。自己做排名、选股要先用它筛（`bars.close.where(bars.member)`）；不筛也不会算错人——返回的表里不在当天名单的
  格子不算数（打分不参加选股，weights() 给的仓位留作现金），只是排名会把名单外的股票也排进去。
- 某一天的值只能用那天及以前的数据。公式语言在写法上就保证了这一点，代码保证不了，所以用代码的因子评估、回测、扫描都查
  "偷看未来"（`library.lookahead`：截在 55%、75%、92% 处重算，截断点以前的值要一样），结果里写明过没过；没过的不能存进成果库。
- 每算一次都换一个新的工作进程（上一次的变量、缓存带不过来）；任务叫停时先中断，2 秒没停就杀掉进程。
- 出错时指到你代码的第几行：代码原样放在最前面，QPan金融终端加的三行接在后面，工作进程给的行号就是你代码里的。
- 没有沙箱：代码以你的用户身份和权限运行（运行环境的说明）。运行环境的开关没开时跑不了，说明里写清去哪儿打开。
"""

from __future__ import annotations

import ast
import contextlib
import io
import math
import threading
import time
import traceback

import numpy as np

from .common import ResearchError, day_str

MAX_CODE = 50_000                    # 字（运行环境一次最多收 200 KB）
MAX_PARAMS = 30
MAX_BYTES = 200 * 1024 * 1024        # 一次传给工作进程的行情（运行环境一帧最多 256 MB）
TIMEOUT = 300                        # 秒：算一次打分最多跑多久
ENTRIES = {"score": "打分", "weights": "目标仓位"}
FIELDS = ("open", "high", "low", "close", "volume", "factor")
DATA, PARAMS, RESULT, BARS = "__kanpan_data__", "__kanpan_params__", "__kanpan_result__", "__kanpan_bars__"
LOCAL_FILE = "<你的代码>"

TEMPLATES = {
    "score": '''def score(bars, params):
    """打分：日期 × 股票的表，越大越想持有。某一天的值只能用那天及以前的数据。"""
    n = params.get("n", 20)
    return -bars.close.pct_change(n, fill_method=None)      # 过去 n 天跌得多的打分高（反转）
''',
    "weights": '''def weights(bars, params):
    """目标仓位：日期 × 股票的表，有值的那一行是调仓日；每行加起来不超过 1，不能是负的（不做空）。"""
    import numpy as np
    n = params.get("n", 20)
    every = params.get("every", 20)
    up = (bars.close.pct_change(n, fill_method=None) > 0).astype(float)    # 过去 n 天涨了的
    w = up.div(up.sum(axis=1).where(lambda s: s > 0), axis=0).fillna(0.0)  # 平分仓位，一只都没有就空仓
    w.loc[np.arange(len(w)) % every != 0] = np.nan                         # 每 every 天调一次，别的日子整行留空
    return w
''',
}


class CodeError(ResearchError):
    """用户代码出的错：detail 里有行号、那一行的原文、调用栈（给页面指到行）。"""

    def __init__(self, message: str, detail: dict) -> None:
        super().__init__(message)
        self.detail = detail


# ---------------------------------------------------------------- 写法 ----

def check_text(code) -> str:
    if not isinstance(code, str) or not code.strip():
        raise ResearchError("Python 代码不能为空")
    if len(code) > MAX_CODE:
        raise ResearchError(f"Python 代码太长（上限 {MAX_CODE} 字）")
    return code.rstrip() + "\n"


def entry_of(code: str, allowed: tuple[str, ...] = tuple(ENTRIES)) -> str:
    """看代码定义了哪个函数（score 或 weights）。只解析、不执行；写法不对时指到行。"""
    try:
        tree = ast.parse(code, filename=LOCAL_FILE)
    except SyntaxError as exc:
        line = exc.lineno
        src = code.splitlines()[line - 1].strip() if line and 0 < line <= len(code.splitlines()) else ""
        raise CodeError(f"Python 代码第 {line} 行写法不对：{exc.msg}",
                        {"line": line, "source": src[:200], "ename": "SyntaxError", "evalue": exc.msg,
                         "traceback": f"第 {line} 行：{src}\nSyntaxError: {exc.msg}"}) from None
    except (RecursionError, MemoryError, ValueError) as exc:
        raise ResearchError(f"Python 代码解析不了：{type(exc).__name__}") from None
    found = sorted({n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ENTRIES})
    if not found:
        if any(isinstance(n, ast.AsyncFunctionDef) and n.name in ENTRIES for n in tree.body):
            raise ResearchError("score / weights 要用普通的 def，不能是 async def")
        raise ResearchError("代码里要定义 score(bars, params)（打分）或 weights(bars, params)（目标仓位）")
    if len(found) > 1:
        raise ResearchError("score 和 weights 只能定义一个：一个是打分（按持有只数挑），一个是直接给目标仓位")
    entry = found[0]
    if entry not in allowed:
        raise ResearchError("这里要的是打分：定义 score(bars, params)。weights() 直接给目标仓位，只能在组合回测里用")
    return entry


def code_params(raw) -> dict:
    """代码的参数：{名字: 数 / 字符串 / 真假}，名字要像变量名。"""
    if raw is None or raw == "":
        return {}
    if not isinstance(raw, dict):
        raise ResearchError("参数要写成 {名字: 值}")
    if len(raw) > MAX_PARAMS:
        raise ResearchError(f"参数最多 {MAX_PARAMS} 个")
    out = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.isidentifier() or len(k) > 40:
            raise ResearchError(f"参数名 {str(k)[:40]!r} 不对：要像变量名那样写（字母、数字、下划线）")
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, (int, float)):
            if not math.isfinite(float(v)):
                raise ResearchError(f"参数 {k} 要是有限的数")
            out[k] = int(v) if float(v).is_integer() and abs(v) < 2 ** 53 else float(v)
        elif isinstance(v, str) and len(v) <= 200:
            out[k] = v
        else:
            raise ResearchError(f"参数 {k} 的值只能是数、字符串（200 字以内）或真假")
    return dict(sorted(out.items()))


# ---------------------------------------------------------------- 工作进程那边 ----

class _Panel:
    """工作进程里给 qapi.Bars 用的面板（只有算打分要的字段）。"""

    def __init__(self, d: dict) -> None:
        self.pool, self.market = d["pool"], d["market"]
        self.symbols, self.names = [str(s) for s in d["symbols"]], [str(s) for s in d["names"]]
        self.lots = np.array(d["lots"], dtype=np.int64)
        self.dates = np.array(d["dates"]).astype("datetime64[D]")
        for k in FIELDS:
            setattr(self, k, np.array(d[k], dtype=float))         # 拷一份：代码改了也不碰原来的
        self.member = np.array(d["member"], dtype=bool) if d.get("member") is not None else None
        self.notes: list[str] = []

    @property
    def raw_close(self) -> np.ndarray:
        return self.close / self.factor


def bars(d: dict):
    """把传过来的行情做成和 q.data() 一样的东西。"""
    from .qapi import Bars
    return Bars(_Panel(d), list(d.get("notes") or []))


def finish(out, entry: str, b) -> dict:
    """检查代码的返回值，换成过得了进程边界的样子（日期、代码、数）。这里抛的错就是给人看的说明。"""
    import pandas as pd
    what = f"{entry}()"
    if isinstance(out, pd.Series):
        raise TypeError(f"{what} 要返回日期 × 股票的表（DataFrame），拿到的是一列（Series）：每只股票一列，排成表")
    if isinstance(out, np.ndarray):
        if out.shape != b.close.shape:
            raise ValueError(f"{what} 返回的数组形状是 {out.shape}，要和 bars.close 一样是 {b.close.shape}（日期 × 股票）")
        out = pd.DataFrame(out, index=b.close.index, columns=b.close.columns)
    if not isinstance(out, pd.DataFrame):
        raise TypeError(f"{what} 要返回日期 × 股票的表（DataFrame），拿到的是 {type(out).__name__}")
    try:
        idx = pd.DatetimeIndex(pd.to_datetime(out.index))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{what} 返回的表，行要是日期：{exc}") from None
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    try:
        values = out.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{what} 返回的表里有不是数的值：{exc}") from None
    return {"dates": idx.normalize().values.astype("datetime64[D]"), "symbols": [str(c) for c in out.columns],
            "values": values}


def tail(entry: str) -> str:
    return ("\n\n# ---- 下面三行是 QPan金融终端加的，不是你写的 ----\n"
            "import stockagent.server.research.pycode as __kanpan\n"
            f"{BARS} = __kanpan.bars({DATA})\n"
            f"{RESULT} = __kanpan.finish({entry}({BARS}, {PARAMS}), {entry!r}, {BARS})\n")


# ---------------------------------------------------------------- 服务这边 ----

def data_digest(panel) -> str:
    """传给代码的那份行情的摘要（日期、代码、六个字段的字节）：同样的代码、参数、摘要，算出来的一样，不用重算。
    有名单的池把名单也算进去（没有名单的池和以前算出来的一样）。"""
    import hashlib
    h = hashlib.sha256()
    h.update(np.asarray(panel.dates).astype("datetime64[D]").astype("int64").tobytes())
    h.update("\n".join(panel.symbols).encode("utf-8"))
    for k in FIELDS:
        h.update(np.ascontiguousarray(getattr(panel, k), dtype=float).tobytes())
    member = getattr(panel, "member", None)
    if member is not None:
        h.update(b"member")
        h.update(np.ascontiguousarray(member, dtype=bool).tobytes())
    return h.hexdigest()[:20]


def panel_inputs(panel) -> dict:
    d = {"pool": panel.pool, "market": panel.market, "symbols": list(panel.symbols), "names": list(panel.names),
         "lots": np.asarray(panel.lots, dtype=np.int64), "dates": np.asarray(panel.dates).astype("datetime64[D]"),
         "notes": list(panel.notes)}
    for k in FIELDS:
        d[k] = np.ascontiguousarray(getattr(panel, k), dtype=float)
    if getattr(panel, "member", None) is not None:          # 按当时的成分股的池：代码里用 bars.member
        d["member"] = np.ascontiguousarray(panel.member, dtype=bool)
    size = sum(d[k].nbytes for k in FIELDS)
    if size > MAX_BYTES:
        raise ResearchError(f"要传给 Python 代码的行情有 {size / 1e6:.0f} MB，超过了 {MAX_BYTES / 1e6:.0f} MB："
                            "把股票池或日期范围缩小一些")
    return d


def align_frame(panel, frame, what: str = "打分表", keep_rows: bool = False) -> np.ndarray:
    """日期 × 股票的表对齐到面板：面板以外的日期、股票不要；对不上的格子、无穷大是 NaN。
    有名单的池：不在当天名单里的格子也是 NaN（打分不参加选股；weights() 给它的仓位不算，那部分留作现金）。"""
    import pandas as pd
    cols = [str(c) for c in frame.columns]
    if len(set(cols)) < len(cols):
        raise ResearchError(f"{what}里有重复的股票")
    index = pd.DatetimeIndex(pd.to_datetime(frame.index)).as_unit("ns").normalize()
    if index.has_duplicates:
        raise ResearchError(f"{what}里有重复的日期")
    if not set(cols) & set(panel.symbols):
        raise ResearchError(f"{what}的列一个都不是这个股票池里的代码（代码要写成 600000.SH 这样）")
    f = pd.DataFrame(frame.to_numpy(dtype=float), index=index, columns=cols)
    out = f.reindex(index=pd.DatetimeIndex(panel.dates).as_unit("ns"), columns=list(panel.symbols)).to_numpy(dtype=float)
    out = np.array(out, dtype=float)                 # pandas 3 写时复制：to_numpy 给的可能是只读的
    out[~np.isfinite(out)] = np.nan
    member = getattr(panel, "member", None)
    if member is not None:
        had = np.isfinite(out).any(axis=1)
        out[~member] = np.nan
        if keep_rows:                 # 目标仓位：那天给的全是名单外的股票，仍然是调仓日——全部留作现金，不是"不调仓"
            emptied = had & ~np.isfinite(out).any(axis=1)
            out[emptied[:, None] & member] = 0.0
    if not np.isfinite(out).any():
        raise ResearchError(f"{what}的日期和这个股票池的交易日对不上")
    return out


def align_payload(panel, payload, entry: str) -> np.ndarray:
    import pandas as pd
    if not isinstance(payload, dict) or not {"dates", "symbols", "values"} <= set(payload):
        raise ResearchError("没取回代码算的结果")
    values = np.asarray(payload["values"], dtype=float)
    dates = np.asarray(payload["dates"]).astype("datetime64[ns]")
    if values.ndim != 2 or values.shape != (len(dates), len(payload["symbols"])):
        raise ResearchError("代码算的结果形状不对")
    frame = pd.DataFrame(values, index=pd.DatetimeIndex(dates), columns=list(payload["symbols"]))
    return align_frame(panel, frame, what=f"{entry}() 返回的表", keep_rows=entry == "weights")


def explain(res, code: str, timeout: float) -> ResearchError:
    """工作进程报的错 → 给人看的说明。出在用户代码里就指到行（detail 里有那一行和调用栈）。"""
    err = getattr(res, "error", None) or {}
    if res.status == "timeout":
        return ResearchError(f"Python 代码跑了 {timeout:.0f} 秒还没完，停掉了（数据多时先在笔记本里用小一点的股票池试）")
    if res.status == "crashed":
        return ResearchError("跑代码的工作进程意外退出了：" + str(err.get("text") or err.get("evalue") or "")[:300])
    if res.status == "interrupted":
        return ResearchError("Python 代码被中断了")
    ename, evalue = str(err.get("ename") or "Error"), str(err.get("evalue") or "")
    lines = code.rstrip().splitlines()
    line = err.get("line")
    detail = {"line": None, "source": "", "ename": ename, "evalue": evalue[:2000], "traceback": str(err.get("text") or "")[-8000:]}
    if isinstance(line, int) and 1 <= line <= len(lines):
        detail.update(line=line, source=lines[line - 1].strip()[:200])
        return CodeError(f"Python 代码第 {line} 行出错：{ename}: {evalue[:500]}", detail)
    if ename in ("TypeError", "ValueError") and evalue:           # QPan金融终端加的那几行查返回值时报的：说明就是 evalue
        return CodeError(f"Python 代码的结果不对：{evalue[:500]}", detail)
    return CodeError(f"跑 Python 代码时出错：{ename}: {evalue[:500]}", detail)


def target_weights(panel, table: np.ndarray, lo: int, hi: int) -> tuple[list[int], dict[int, np.ndarray]]:
    """weights() 给的目标仓位 → 调仓日和每个调仓日的目标（有值的行才是调仓日；不能是负的，加起来不超过 1）。"""
    days, out = [], {}
    for t in range(lo, hi + 1):
        row = table[t]
        if not np.isfinite(row).any():
            continue
        w = np.nan_to_num(row, nan=0.0)
        if (w < -1e-12).any():
            j = int(np.argmin(w))
            raise ResearchError(f"weights() 在 {day_str(panel.dates[t])} 给 {panel.symbols[j]} 的仓位是 {w[j]:.4g}："
                                "不能是负的（只做多，不做空）")
        total = float(w.sum())
        if total > 1 + 1e-6:
            raise ResearchError(f"weights() 在 {day_str(panel.dates[t])} 的仓位加起来是 {total:.4f}，超过了 1（不加杠杆）")
        out[t] = np.clip(w, 0.0, None)
        days.append(t)
    return days, out


class Runner:
    """一组计算共用一个会话，每算一次换一个新进程（变量、缓存带不过来）。任务叫停时先中断，2 秒没停就杀掉进程。"""

    def __init__(self, rt, label: str, job=None, timeout: float = TIMEOUT) -> None:
        if rt is None:
            raise ResearchError("运行环境模块没起来，跑不了 Python 代码（「设置 → 模块」里看原因）")
        why = rt.why_not()
        if why:
            raise ResearchError(f"跑不了 Python 代码：{why}")
        self.rt, self.label, self.job, self.timeout = rt, label, job, timeout
        self.session = None
        self.used = False

    def __enter__(self) -> "Runner":
        self.session = self.rt.session(self.label)
        return self

    def __exit__(self, *exc) -> None:
        if self.session is not None:
            self.session.close()

    def compute(self, code: str, entry: str, params: dict, panel) -> tuple[np.ndarray, dict]:
        """在一个新进程里跑代码，返回 (对齐到面板的表, {"stdout", "seconds"})。"""
        from .jobs import Cancelled
        s = self.session
        if self.used:
            s.shutdown("换一个新进程算下一次")
        self.used = True
        data = panel_inputs(panel)
        problem = getattr(self.rt, "Problem", RuntimeError)
        done = threading.Event()
        if self.job is not None:
            threading.Thread(target=self._watch, args=(done,), daemon=True, name="research-code-stop").start()
        try:
            s.set(DATA, data)
            s.set(PARAMS, dict(params))
            res = s.execute(code.rstrip() + "\n" + tail(entry), timeout=self.timeout)
            if self.job is not None and self.job.cancelled:
                raise Cancelled()
            if res.status != "ok":
                raise explain(res, code, self.timeout)
            payload = s.get(RESULT)
        except problem as exc:
            if self.job is not None and self.job.cancelled:
                raise Cancelled() from None
            raise ResearchError(f"跑 Python 代码时出了问题：{exc}") from None
        finally:
            done.set()
        info = {"stdout": str(getattr(res, "stdout", "") or "")[-4000:], "seconds": getattr(res, "seconds", None)}
        return align_payload(panel, payload, entry), info

    def _watch(self, done: threading.Event) -> None:
        while not done.wait(0.25):
            if self.job.cancelled:
                self.session.interrupt()
                if not done.wait(2.0):
                    self.session.shutdown("任务停了")
                return


# ---------------------------------------------------------------- 在当前进程里跑 ----

class LocalResult:
    def __init__(self, status: str, error: dict | None = None, stdout: str = "", seconds: float = 0.0) -> None:
        self.status, self.error, self.stdout, self.seconds = status, error, stdout, seconds

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class LocalSession:
    """和运行环境的会话同样的用法，在当前进程里跑。笔记本的内核本来就是跑你代码的地方，`q` 在那里用它
    （内核里再起一个工作进程没有意义）；测试也用它。中断靠内核自己的中断（KeyboardInterrupt 不拦）。"""

    def __init__(self) -> None:
        self.ns: dict = {}

    def __enter__(self) -> "LocalSession":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def set(self, name: str, value, *, wait=None) -> None:
        self.ns[name] = value

    def get(self, name: str, *, wait=None):
        return self.ns[name]

    def execute(self, code: str, *, timeout=None, **_) -> LocalResult:
        buf = io.StringIO()
        t0 = time.monotonic()
        try:
            compiled = compile(code, LOCAL_FILE, "exec", dont_inherit=True)
            with contextlib.redirect_stdout(buf):
                exec(compiled, self.ns)                                  # noqa: S102 —— 跑的就是用户自己的代码
        except SyntaxError as exc:
            text = f"SyntaxError: {exc.msg}"
            return LocalResult("error", {"ename": "SyntaxError", "evalue": str(exc.msg), "line": exc.lineno,
                                         "traceback": [text], "text": text}, buf.getvalue())
        except Exception as exc:                                          # noqa: BLE001 —— 用户代码的错都报回去
            frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == LOCAL_FILE]
            text = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            return LocalResult("error", {"ename": type(exc).__name__, "evalue": str(exc),
                                         "line": frames[-1].lineno if frames else None, "traceback": [text],
                                         "text": text}, buf.getvalue(), time.monotonic() - t0)
        return LocalResult("ok", None, buf.getvalue(), time.monotonic() - t0)

    def interrupt(self) -> None:
        pass

    def shutdown(self, reason: str = "") -> None:
        self.ns = {}

    def close(self) -> None:
        self.ns = {}


class LocalRuntime:
    Problem = RuntimeError

    def why_not(self) -> str | None:
        return None

    def session(self, label: str = "", **_) -> LocalSession:
        return LocalSession()
