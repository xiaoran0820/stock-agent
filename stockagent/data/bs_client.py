"""连 Baostock（证券宝，www.baostock.com）取指数的历史成分股。

**它是什么**：一个免费、不用注册的证券数据平台，用它自己的 Python 客户端（PyPI 上的 `baostock` 包，BSD 许可）
连它自己的服务器（`public-api.baostock.com:10030`，明文 TCP，匿名登录）。2026-12-26 读了 0.9.4 版的全部代码
（只有联网取数，没有执行代码、写文件的地方），装上连过：沪深300、上证50 的名单从 2006-01-02 起，
中证500 从 2007-01-15 起，每周一一份，里面有后来退市的股票。

**是可选的**：`baostock` 不在 `requirements.txt` 里，没装时这里说清楚怎么装，软件别的功能不受影响。
安装包里没有带它，也没有单独的 Python 可以起工作进程，所以安装包里用不了（`available()` 会说明）。

**它的访问规矩**（官网「平台访问规则」，2026-12-26 读的）：每个 IP 每天最多 5 万次请求，不支持并发，
触发了 IP 自动进黑名单，要找它的管理员才能解封。所以这里：
- 同一时间只开一个连接：进程里一把锁，加上临时目录里的一个锁文件（这台电脑上别的进程——另一个窗口、
  命令行里的离线工具——在连的时候也算；进程没了系统自己放掉）。被占着就直接说，不排队；
- 一问一答，每次之间停 `PAUSE` 秒；
- 自己数着：一天最多 `DAILY_CAP` 次（它上限的五分之一），到了就停，记在数据目录的 `baostock_usage.json`；
- 被拉黑（错误码 10001011）、连不上、超时，都照实报错，**不重试、不换地址、不绕**（和 CLAUDE.md 里
  数据源被限流时的规矩一样）。

**怎么连**：起一个工作进程（`bs_worker.py`）去调它的客户端，这边按行收发 JSON，`TIMEOUT` 秒没回话就把
工作进程杀掉——原因见那个文件的开头。工作进程自己也计时，比这边晚 `GRACE` 秒到点退出（这边杀不到它时的后手）。

名单是它的数据：只存在用户自己的数据目录里，不进仓库、不随安装包分发（见 `index_history.py` 开头）。
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date
from pathlib import Path

from .http import DataError
from .index_history import INDEXES

PAUSE = 0.5                # 两次请求之间停多久（秒）
TIMEOUT = 45.0             # 一次请求等多久没回话就算卡住
START_TIMEOUT = 60.0       # 启动加登录最多等多久（第一次 import pandas 比较慢）
GRACE = 10.0               # 工作进程自己的期限比这边晚多少秒
LOCK_NAME = "qpan-baostock.lock"
DAILY_CAP = 10_000         # 自己给自己定的一天上限（Baostock 的上限是 5 万）
BLACKLISTED = "10001011"   # 它的错误码：黑名单用户
SOURCE = "Baostock（证券宝）的指数成分股接口，每周一一份名单"
INSTALL_HINT = "要先装 Baostock 的客户端：在项目目录里运行 `.venv/bin/python -m pip install baostock`（Windows 是 `.venv\\Scripts\\python`）"

_PREFIX = {"sh": "SH", "sz": "SZ", "bj": "BJ"}
_ENV_KEEP = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
             "LANG", "LC_ALL", "LC_CTYPE")
_lock = threading.Lock()   # 同一时间只许一个连接


class _FileLock:
    """这台电脑上同一时间只许一个进程连 Baostock。锁在文件上，进程没了（哪怕是被杀的）系统自己放掉，不会留下死锁。"""

    def __init__(self, path: Path) -> None:
        self.path, self._fh = path, None

    def acquire(self) -> bool:
        try:
            fh = open(self.path, "a+")
        except OSError:
            return True                                  # 临时目录写不了：这一道就不设，进程里那把锁还在
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        fh.close()                                       # POSIX 上关掉文件锁就放了


class BaostockError(DataError):
    """Baostock 用不了、连不上、被限制。`code` 是它的错误码或这边的原因。"""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def available() -> tuple[bool, str]:
    """现在能不能用：(行不行, 不行的原因)。不联网，只看装没装。"""
    if getattr(sys, "frozen", False):
        return False, "安装包里没有带 Baostock 的客户端，这一项要从源码运行才能用"
    try:
        found = importlib.util.find_spec("baostock") is not None
    except (ImportError, ValueError):
        found = False
    return (True, "") if found else (False, INSTALL_HINT)


def canonical(code: str) -> str | None:
    """Baostock 的代码（sh.600000）换成这边的统一写法（600000.SH）；认不出来返回 None。"""
    market, _, number = str(code).strip().lower().partition(".")
    if market in _PREFIX and len(number) == 6 and number.isdigit():
        return f"{number}.{_PREFIX[market]}"
    return None


class Usage:
    """今天已经向 Baostock 发了几次请求（存在数据目录里，重启以后接着数）。"""

    def __init__(self, path: Path | None, cap: int = DAILY_CAP) -> None:
        self.path, self.cap = path, cap
        self._day, self._count = "", 0
        self._read()

    def _read(self) -> None:
        today = date.today().isoformat()
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("day") == today:
                    self._count = int(data.get("count") or 0)
            except (OSError, ValueError):
                pass
        self._day = today

    @property
    def count(self) -> int:
        if self._day != date.today().isoformat():
            self._day, self._count = date.today().isoformat(), 0
        return self._count

    def spend(self, n: int = 1) -> None:
        """要发 n 次请求：到了上限就不让发。"""
        if self.count + n > self.cap:
            raise BaostockError(f"今天已经向 Baostock 发了 {self.count} 次请求，到了这边自己定的上限（{self.cap} 次），"
                                "明天再接着取", code="daily_cap")
        self._count += n
        if self.path:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps({"day": self._day, "count": self._count}), encoding="utf-8")
            except OSError:
                pass


class Session:
    """一次连接：`with Session(...) as s: s.members("hs300", "2010-06-30")`。

    `python_path` 只给测试用：放一个假的 `baostock` 包的目录，工作进程就连不到真的服务器。测试里不给它会直接报错。"""

    def __init__(self, usage: Usage | None = None, *, python_path: list[str] | None = None, pause: float = PAUSE,
                 timeout: float = TIMEOUT, start_timeout: float = START_TIMEOUT, lock_path: Path | None = None) -> None:
        self.usage = usage or Usage(None)
        self.python_path, self.pause, self.timeout, self.start_timeout = python_path, pause, timeout, start_timeout
        if lock_path is None:                                        # 测试里各用各的锁文件，同时跑的两套测试不互相挡
            lock_path = Path(python_path[0] if python_path else tempfile.gettempdir()) / LOCK_NAME
        self._file_lock = _FileLock(lock_path)
        self._pumps: list[threading.Thread] = []
        self.proc: subprocess.Popen | None = None
        self.client_version = ""
        self.requests = 0
        self._lines: queue.Queue = queue.Queue()
        self._stderr: list[str] = []
        self._last = 0.0
        self._held = False

    # ---- 开、关 ----
    def __enter__(self) -> "Session":
        if os.environ.get("PYTEST_CURRENT_TEST") and not self.python_path:
            raise BaostockError("测试里不连真的 Baostock：给 Session 传 python_path，指向放着替身的目录", code="test_guard")
        if not self.python_path:
            ok, why = available()
            if not ok:
                raise BaostockError(why, code="unavailable")
        busy = BaostockError("已经有一个任务在用 Baostock 取数（它不许同时开两个连接），等那个做完再来", code="busy")
        if not _lock.acquire(blocking=False):
            raise busy
        if not self._file_lock.acquire():
            _lock.release()
            raise busy
        self._held = True
        try:
            self.usage.spend(1)                                      # 登录也算一次
            env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_KEEP}
            env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            if self.python_path:
                env["PYTHONPATH"] = os.pathsep.join(self.python_path)
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.proc = subprocess.Popen([sys.executable, "-m", "stockagent.data.bs_worker",
                                          f"{self.start_timeout + GRACE:g}"],
                                         cwd=str(Path(__file__).resolve().parents[2]), env=env, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                                         errors="replace", creationflags=flags)
            self._pumps = [threading.Thread(target=self._pump, args=(self.proc.stdout, self._lines.put), daemon=True),
                           threading.Thread(target=self._pump, args=(self.proc.stderr, self._stderr.append), daemon=True)]
            for th in self._pumps:
                th.start()
            hello = self._read(self.start_timeout, "登录")
            self.client_version = str(hello.get("client") or "")
            self._last = time.monotonic()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        proc, self.proc = self.proc, None
        try:
            if proc is not None:
                try:
                    if proc.poll() is None and proc.stdin:
                        proc.stdin.write('{"op": "quit"}\n')
                        proc.stdin.flush()
                        proc.stdin.close()
                    proc.wait(timeout=8)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    proc.kill()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                for th in self._pumps:                               # 进程没了，两根管子读到头，线程自己结束
                    th.join(timeout=2)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    try:
                        if stream and not any(th.is_alive() for th in self._pumps):
                            stream.close()
                    except (OSError, ValueError):
                        pass
        finally:
            if self._held:
                self._held = False
                self._file_lock.release()
                _lock.release()

    # ---- 收发 ----
    @staticmethod
    def _pump(stream, sink) -> None:
        try:
            for line in stream:
                sink(line)
        except (OSError, ValueError):
            pass
        sink(None)

    def _read(self, timeout: float, what: str) -> dict:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            if self.proc is not None:
                self.proc.kill()
            raise BaostockError(f"Baostock {what}等了 {timeout:g} 秒没有回话，已经停掉这次连接", code="timeout") from None
        if line is None:
            if len(self._pumps) > 1:
                self._pumps[1].join(timeout=1)                       # 等它把最后几行错误信息读完
            tail = "".join(x for x in self._stderr[-5:] if x).strip()[-300:]
            raise BaostockError("Baostock 的工作进程退出了" + (f"：{tail}" if tail else ""), code="worker_exit")
        try:
            msg = json.loads(line)
        except ValueError:
            raise BaostockError("Baostock 的工作进程回了看不懂的东西", code="protocol") from None
        if not msg.get("ok"):
            code, said = str(msg.get("code") or ""), str(msg.get("message") or "")[:200]
            if code == "no_package":
                raise BaostockError(f"{INSTALL_HINT}（导入时的原话：{said}）", code=code)
            if code == BLACKLISTED:
                raise BaostockError(f"Baostock 把这台电脑的 IP 列进了黑名单（它的原话：{said}）。解封要到它官网的 QQ 群找管理员；"
                                    "这边不会换地址再试", code=code)
            raise BaostockError(f"Baostock {what}没成功（它的原话：{said or code}）", code=code)
        return msg

    def members(self, index: str, day: str = "") -> tuple[str | None, list[tuple[str, str]]]:
        """那一天的成分股：(这份名单的更新日期, [(统一代码, 名字), …])。那天还没有数据时是 (None, [])。"""
        if index not in INDEXES:
            raise BaostockError(f"Baostock 没有这个指数的成分股：{index}", code="bad_index")
        if self.proc is None or self.proc.poll() is not None:
            raise BaostockError("Baostock 的连接已经断了", code="closed")
        self.usage.spend(1)
        wait = self._last + self.pause - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            self.proc.stdin.write(json.dumps({"op": "members", "index": index, "date": day,
                                              "limit": self.timeout + GRACE}) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise BaostockError("Baostock 的工作进程不收请求了", code="closed") from None
        self.requests += 1
        msg = self._read(self.timeout, f"取 {INDEXES[index][0]} {day or '最新'} 的名单")
        self._last = time.monotonic()
        rows = msg.get("rows") or []
        fields = [str(f) for f in msg.get("fields") or []]
        try:
            i_day, i_code, i_name = fields.index("updateDate"), fields.index("code"), fields.index("code_name")
        except ValueError:
            if rows:
                raise BaostockError(f"Baostock 返回的字段变了：{fields}", code="fields") from None
            return None, []
        out, update, odd = [], "", 0
        for r in rows:
            code = canonical(r[i_code])
            if code is None:
                odd += 1
                continue
            out.append((code, str(r[i_name])))
            update = max(update, str(r[i_day]))
        if odd and odd * 10 > len(rows):
            raise BaostockError(f"Baostock 返回的代码有 {odd} 个认不出来，像是格式变了", code="codes")
        return (update or None), out
