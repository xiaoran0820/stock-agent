"""装包（docs/tx-runtime-notes.md 第 6 节）：给笔记本、Python 指标和策略装第三方包。

- 单独的环境 `<data_dir>/runtime/pyenv`，第一次装时用软件自己的解释器 `python -m venv` 建。里面放一个 .pth 指向
  软件自带的包所在的目录，pip 就把自带的包当成"已经装了"，不重复下载。
- 装的时候带上版本表（`--constraint`，软件自带的每个包 `名字==版本`），所以**自带的版本不会被换掉**：要换的话 pip
  解不出来，从它的"The conflict is caused by"那几行里摘出是哪个包、哪个版本冲突。没有版本表的话，pip 会去卸软件
  自己环境里的包（它看得见、也写得进去），所以版本表每次装之前都按当时自带的包重新写一遍。
- pip 要联网，**只有用户在页面上点了才跑**；过程看得到（输出一行一行记下来）、能停（停掉整个进程组）。
- 工作进程把 pyenv 的 site-packages 加在 `sys.path` 最后（软件自带的优先）；开着的内核要重启才用得上新装的包。
- 用户要的包记在 `<data_dir>/runtime/requirements.txt`。卸载只卸 pyenv 里的，软件自带的不让卸。
- 换了 Python 的小版本（3.12 → 3.13）以后，pyenv 里编译过的包用不了：下次装的时候重建，照记录把以前装的一起装回。
- 安装包版（PyInstaller）没有 pip、没有能建环境的解释器：做不了，页面上写明。
- 测试里不真装：执行命令的函数（`runner`）可以换成替身（和 Talyx 的 packages.py 一样）。
"""

from __future__ import annotations

import importlib.metadata as md
import locale
import logging
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

from .process import RuntimeProblem
from .worker import looks_secret

log = logging.getLogger(__name__)

MAX_PACKAGES = 20               # 一次最多装几个
MAX_SPEC = 100                  # 一个包的写法最长多少字
LOG_KEEP = 600                  # 输出留最近多少行
JOB_SECONDS = 30 * 60           # 一次最多跑多久（pip 自己连不上时会重试，一般用不了这么久）
KILL_GRACE = 3.0                # 停下时先 SIGTERM，等多久还没停就 SIGKILL
PTH_NAME = "_kanpan_bundled.pth"
CONSTRAINTS_NAME = "kanpan-constraints.txt"
REQ_HEADER = "# QPan金融终端「装包」里装的包（pip 的写法，一行一个）。软件自带的包不在这里。\n"
OWN_TOOLS = {"pip"}             # venv 自己带的，不算用户装的，也不进版本表

FROZEN = ("安装包版不能装第三方包：里面没有 pip，也没有能建环境的 Python。要装的话请从源码运行（README「快速开始」），"
          "或者把要用的计算放到 Colab 上跑（笔记本的「导出到 Colab…」）。")
WARNING = ("装的包和你写的代码一样，以你的用户身份运行，没有沙箱。只装你信任的包，名字看仔细"
           "（有人会起和常用包很像的名字放坏代码）。")

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_OP = r"(?:===|==|!=|<=|>=|~=|<|>)"
_VER = r"[A-Za-z0-9.*+!_-]+"
SPEC_RE = re.compile(rf"^({_NAME})(\[{_NAME}(?:,{_NAME})*\])?({_OP}{_VER}(?:,{_OP}{_VER})*)?$")

Runner = Callable[..., int]     # runner(cmd, env, on_line, cancel, *, cwd) -> 退出码；测试里换成替身


def canonical(name: str) -> str:
    """PEP 503 的规范名字：大小写、`-_.` 都不算区别。"""
    return re.sub(r"[-_.]+", "-", str(name)).lower()


def parse_specs(items, *, names_only: bool = False) -> list[tuple[str, str]]:
    """[(规范名字, 写法)]。只收"名字 + 可选的 extras + 可选的版本条件"，不收网址、文件路径、pip 的选项
    （这些会让 pip 从别处拿代码，或者改它的行为）。"""
    if isinstance(items, str):
        items = items.split()
    if not isinstance(items, (list, tuple)):
        raise RuntimeProblem("packages 要是包名的列表")
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in items:
        spec = str(raw if raw is not None else "").strip()
        if not spec:
            continue
        if re.search(r"\s", spec):
            # 不把空格挤掉："a==1 b" 挤成 "a==1b" 就成了另一个版本
            raise RuntimeProblem(f"「{spec[:60]}」里有空格：一个包写一项，版本紧跟在名字后面（polars==1.2）")
        if len(spec) > MAX_SPEC:
            raise RuntimeProblem(f"「{spec[:40]}…」太长了")
        m = SPEC_RE.match(spec)
        if not m:
            raise RuntimeProblem(f"「{spec[:60]}」不是包名的写法：写名字，可以带版本（polars、polars==1.2、polars>=1.0），"
                                 "版本紧跟在名字后面；不收网址、文件路径和 pip 的选项")
        if names_only and (m.group(2) or m.group(3)):
            raise RuntimeProblem(f"卸载只写名字（「{m.group(1)}」），不写版本")
        name = canonical(m.group(1))
        if name in seen:
            raise RuntimeProblem(f"「{m.group(1)}」写了两遍")
        seen.add(name)
        out.append((name, m.group(1) if names_only else spec))
    if not out:
        raise RuntimeProblem("没写要装的包" if not names_only else "没写要卸的包")
    if len(out) > MAX_PACKAGES:
        raise RuntimeProblem(f"一次最多 {MAX_PACKAGES} 个包")
    return out


def bundled() -> dict[str, dict]:
    """软件自带的包（服务自己这个进程看得见的）：{规范名字: {name, version, folder}}。"""
    out: dict[str, dict] = {}
    for dist in md.distributions():
        try:
            name = dist.metadata.get("Name")
            version = dist.version
        except Exception:                                       # noqa: BLE001 —— 坏掉的元数据跳过
            continue
        if not name or not version:
            continue
        key = canonical(name)
        if key in out:
            continue                                            # 同名的以 sys.path 里先出现的为准（和 import 一样）
        try:
            folder = str(Path(str(dist.locate_file(""))).resolve())
        except Exception:                                       # noqa: BLE001
            folder = ""
        out[key] = {"name": name, "version": version, "folder": folder}
    return out


def pip_env() -> dict:
    """pip 和建环境用的环境变量：从服务的环境复制，去掉像凭据的（和工作进程一样）。PIP_INDEX_URL 这类
    用户自己配的镜像照传，pip 的用户设置文件（pip.conf / pip.ini）照样读。"""
    env = {k: v for k, v in os.environ.items() if not looks_secret(k)}
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONUSERBASE",
                 "PIP_TARGET", "PIP_PREFIX", "PIP_ROOT", "PIP_REQUIREMENT", "PIP_CONSTRAINT", "PIP_EDITABLE"):
        env.pop(name, None)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PIP_USER": "0", "PIP_NO_COLOR": "1",
                "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"})
    return env


def run_command(cmd: list, env: dict, on_line: Callable[[str], None], cancel: threading.Event, *,
                cwd: str | None = None, timeout: float = JOB_SECONDS) -> int:
    """真的跑一条命令：输出一行一行交给 on_line；cancel 置位或者超时就停掉整个进程组（pip 编译时会起子进程）。
    返回退出码（被停掉的是负数或者非零）。"""
    kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "env": env,
                    "text": True, "encoding": "utf-8", "errors": "replace", "bufsize": 1, "cwd": cwd}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen([str(c) for c in cmd], **kwargs)
    done = threading.Event()

    def watch() -> None:
        deadline = time.monotonic() + timeout
        while not done.is_set():
            if cancel.wait(0.2) or time.monotonic() > deadline:
                _kill_tree(proc)
                return

    threading.Thread(target=watch, name="runtime-pip-watch", daemon=True).start()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            on_line(line.rstrip("\r\n"))
        return proc.wait()
    finally:
        done.set()


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        # taskkill /T 连子进程一起停（pip 编译时起的）；不行再只停它自己
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
        if proc.poll() is None:
            proc.kill()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(KILL_GRACE)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


# ------------------------------------------------------------------ 读 pip 的输出 ----

_NETWORK = ("NewConnectionError", "Failed to establish a new connection", "nodename nor servname", "Name or service not known",
            "Temporary failure in name resolution", "getaddrinfo failed", "Network is unreachable", "ConnectTimeoutError",
            "Read timed out", "ProxyError", "Connection refused", "Connection reset", "SSLError", "CERTIFICATE_VERIFY_FAILED")


def installed_from_output(lines) -> list[tuple[str, str]]:
    """「Successfully installed a-1.0 b-2.0」里的 [(名字, 版本)]。"""
    out = []
    for line in lines:
        if line.startswith("Successfully installed "):
            for item in line[len("Successfully installed "):].split():
                name, _, version = item.rpartition("-")
                if name:
                    out.append((name, version))
    return out


def satisfied_from_output(lines) -> list[str]:
    """「Requirement already satisfied: numpy in …」里的名字（软件自带的或者装过的）。"""
    out = []
    for line in lines:
        m = re.match(r"Requirement already satisfied: ([A-Za-z0-9._-]+)", line)
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def conflict_lines(lines) -> list[str]:
    """「The conflict is caused by:」下面那几行（到空行或「To fix this」为止）。"""
    out: list[str] = []
    grab = False
    for line in lines:
        text = line.strip()
        if text.startswith("The conflict is caused by"):
            grab = True
            continue
        if grab:
            if not text or text.startswith("To fix this") or text.startswith("ERROR:"):
                if out:
                    break
                continue
            out.append(text)
    return out


def explain_failure(lines, specs=()) -> str:
    """pip 失败时给人看的一句（中文），能说清是哪一个包就说清。

    specs 是这次交给 pip 的写法：和软件自带的包冲突时，看用户写没写版本号，给不同的下一步。"""
    lines = [str(x) for x in lines]
    text = "\n".join(lines)
    conflict = conflict_lines(lines)
    if conflict:
        pins, wants, asked = {}, [], []
        for c in conflict:
            m = re.match(r"The user requested \(constraint\) ([A-Za-z0-9._-]+)\s*={2,3}\s*(\S+)", c)
            if m:
                pins[canonical(m.group(1))] = (m.group(1), m.group(2))
                continue
            m = re.match(r"(\S+) (\S+) depends on (.+)$", c)
            if m:
                wants.append((m.group(1), m.group(2), m.group(3).strip()))
                continue
            m = re.match(r"The user requested (.+)$", c)
            if m:
                asked.append(m.group(1).strip())
        parts = []
        for pkg, ver, req in wants:
            m = re.match(r"([A-Za-z0-9._-]+)", req)
            pin = pins.get(canonical(m.group(1))) if m else None
            if pin:
                parts.append(f"「{pkg} {ver}」要 {req}，可软件自带的是 {pin[0]} {pin[1]}")
            else:
                parts.append(f"「{pkg} {ver}」要 {req}")
        asked_bundled = False
        for want in asked:
            m = re.match(r"([A-Za-z0-9._-]+)", want)
            pin = pins.get(canonical(m.group(1))) if m else None
            if pin:
                asked_bundled = True
                parts.append(f"你要的是 {want}，可软件自带的是 {pin[0]} {pin[1]}")
        if pins:
            if asked_bundled:           # 直接点名要自带包的另一个版本
                tip = "软件自带的包不用装，版本也不能换（换了软件自己可能就坏了）：去掉版本号，用自带的那个就行。"
            elif any(re.search(r"[<>=!~]", str(x)) for x in specs):
                tip = "软件自带的包不能换版本（换了软件自己可能就坏了）：去掉你写的版本号，让 pip 挑一个合得来的。"
            else:                       # 没写版本，pip 已经把找得到的版本都试过了
                tip = ("软件自带的包不能换版本（换了软件自己可能就坏了），pip 找得到的版本都和它合不来："
                       "这个包现在装不进软件，要用可以放到 Colab 上跑。")
            return "装不上，版本和软件自带的包冲突：" + "；".join(parts or conflict) + "。" + tip
        return "装不上，这几个包要的版本互相冲突：" + "；".join(parts or conflict) + "。"
    m = re.search(r"No matching distribution found for (\S+)", text)
    if any(mark in text for mark in _NETWORK):
        return ("连不上下载 Python 包的服务器（PyPI，或者你在 pip 设置里配的镜像）：检查网络和代理。"
                + (f"没装上的是「{m.group(1)}」。" if m else ""))
    if m:
        return (f"找不到「{m.group(1)}」：名字写对了吗？没联网、或者这个包没有适合 Python {platform.python_version()} 的版本时，"
                "pip 也这么说。")
    m = re.search(r"Failed (?:to build|building wheel for) ([A-Za-z0-9._-]+)", text)
    if m or "subprocess-exited-with-error" in text:
        who = f"「{m.group(1)}」" if m else "有个包"
        return f"{who}要在这台电脑上编译，编译没成功（常见原因是缺编译器）。往上翻输出能看到原因。"
    if "No space left on device" in text:
        return "磁盘满了，装不下"
    if "Permission denied" in text or "[Errno 13]" in text:
        return "没有权限写装包的目录"
    errors = [x[len("ERROR:"):].strip() for x in lines if x.startswith("ERROR:")]
    last = errors[-1] if errors else next((x.strip() for x in reversed(lines) if x.strip()), "")
    return f"pip 报错：{last[:300]}" if last else "pip 没装成，也没说原因"


# ------------------------------------------------------------------ 环境 ----

class Packages:
    def __init__(self, root: Path, *, runner: Runner | None = None, python: str | None = None,
                 on_change: Callable[[], None] | None = None) -> None:
        self.root = Path(root)                      # <data_dir>/runtime
        self.env_dir = self.root / "pyenv"
        self.req_file = self.root / "requirements.txt"
        self.runner: Runner = runner or run_command
        self.python = python if python is not None else sys.executable
        self.on_change = on_change                  # 装、卸成功以后调用（服务扔掉备用进程）
        self.changed_at = 0.0                       # 最近一次装、卸成功的时间（time.time()）：这以前起的进程要重启
        self._lock = threading.Lock()
        self._job: dict | None = None
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._closed = False

    # 路径 --------------------------------------------------------------------
    @property
    def env_python(self) -> Path:
        return self.env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    def site_dir(self) -> Path:
        if os.name == "nt":
            return self.env_dir / "Lib" / "site-packages"
        return self.env_dir / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages"

    def env_state(self) -> dict:
        cfg = self.env_dir / "pyvenv.cfg"
        if not cfg.is_file():
            return {"exists": False, "python": None, "stale": False}
        version = None
        try:
            for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                key, _, value = line.partition("=")
                if key.strip() in ("version", "version_info"):
                    version = value.strip()
                    break
        except OSError:
            pass
        want = f"{sys.version_info[0]}.{sys.version_info[1]}"
        stale = (not version or ".".join(version.split(".")[:2]) != want or not self.env_python.exists()
                 or not self.site_dir().is_dir())
        return {"exists": True, "python": version, "stale": stale}

    def site_dirs(self) -> list[Path]:
        """给工作进程的：装过的包在哪（环境建好了、Python 版本对得上才给）。"""
        if self.why_not() or not self.site_dir().is_dir() or self.env_state()["stale"]:
            return []
        return [self.site_dir()]

    def why_not(self) -> str | None:
        if getattr(sys, "frozen", False):
            return FROZEN
        if not self.python or not os.path.exists(self.python):
            return "找不到 Python 解释器，建不了装包用的环境"
        return None

    # 记录 --------------------------------------------------------------------
    def requested(self) -> dict[str, str]:
        """requirements.txt 里记的：{规范名字: 写法}。"""
        try:
            text = self.req_file.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError, UnicodeDecodeError):
            return {}
        out = {}
        for line in text.splitlines():
            spec = re.sub(r"\s+", "", line)
            if not spec or spec.startswith("#"):
                continue
            m = SPEC_RE.match(spec)
            if m:
                out[canonical(m.group(1))] = spec
        return out

    def _save_requested(self, data: dict[str, str]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.req_file.with_name(self.req_file.name + ".tmp")
        tmp.write_text(REQ_HEADER + "".join(f"{spec}\n" for _, spec in sorted(data.items())), encoding="utf-8")
        os.replace(tmp, self.req_file)

    def installed(self) -> list[dict]:
        """pyenv 里装着的（用户装的和跟着装上的依赖），不含软件自带的。"""
        site = self.site_dir()
        if not site.is_dir():
            return []
        req = self.requested()
        out, seen = [], set()
        for dist in md.distributions(path=[str(site)]):
            try:
                name = dist.metadata.get("Name")
                version = dist.version
                summary = dist.metadata.get("Summary") or ""
            except Exception:                                   # noqa: BLE001
                continue
            key = canonical(name or "")
            if not name or key in seen or (key in OWN_TOOLS and key not in req):
                continue
            seen.add(key)
            out.append({"name": name, "version": version, "summary": str(summary)[:200], "requested": key in req})
        return sorted(out, key=lambda d: canonical(d["name"]))

    # 状态 --------------------------------------------------------------------
    def state(self) -> dict:
        why = self.why_not()
        with self._lock:
            job = None if self._job is None else {**self._job, "log": list(self._job["log"])}
        own = bundled()
        return {
            "can": why is None, "why": why, "warning": WARNING, "python": platform.python_version(),
            "env": {**self.env_state(), "path": str(self.env_dir)}, "requirements": str(self.req_file),
            "requested": sorted(self.requested().values(), key=str.lower),
            "installed": self.installed() if why is None else [],
            "bundled": sorted(({"name": d["name"], "version": d["version"]} for k, d in own.items() if k not in OWN_TOOLS),
                              key=lambda d: d["name"].lower()),
            "job": job, "changed_at": self.changed_at or None,
        }

    # 装、卸 ------------------------------------------------------------------
    def install(self, items) -> dict:
        return self._start("install", parse_specs(items))

    def uninstall(self, items) -> dict:
        specs = parse_specs(items, names_only=True)
        if self.env_state()["stale"]:
            raise RuntimeProblem("装包用的环境和现在的 Python 版本对不上：先装一次包（会重建环境），再卸")
        own = bundled()
        have = {canonical(d["name"]) for d in self.installed()}
        for key, name in specs:
            if key in own and key not in have:
                raise RuntimeProblem(f"「{name}」是软件自带的，不能卸")
            if key not in have:
                raise RuntimeProblem(f"「{name}」没有装过")
        return self._start("uninstall", specs)

    def cancel(self) -> dict:
        with self._lock:
            if self._job is None or self._job["state"] != "running":
                raise RuntimeProblem("现在没有在装")
            self._cancel.set()
        return self.state()

    def wait(self, timeout: float | None = None) -> bool:
        """等这一次装完（测试用）。"""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    def close(self) -> None:
        self._closed = True
        self._cancel.set()
        self.wait(KILL_GRACE + 2)

    def _start(self, action: str, specs: list[tuple[str, str]]) -> dict:
        why = self.why_not()
        if why:
            raise RuntimeProblem(why)
        if self._closed:
            raise RuntimeProblem("服务正在关闭")
        with self._lock:
            if self._job is not None and self._job["state"] == "running":
                raise RuntimeProblem("正在装别的，等它装完，或者先点「停下」")
            self._cancel = threading.Event()
            self._job = {"action": action, "packages": [s for _, s in specs], "state": "running",
                         "started": time.time(), "finished": None, "log": deque(maxlen=LOG_KEEP),
                         "error": None, "conflict": [], "result": None, "phase": ""}
            self._thread = threading.Thread(target=self._work, args=(action, specs, self._cancel),
                                            name=f"runtime-pip-{action}", daemon=True)
            self._thread.start()
        return self.state()

    def _line(self, text: str) -> None:
        with self._lock:
            if self._job is not None:
                self._job["log"].append(text[:2000])

    def _phase(self, text: str) -> None:
        with self._lock:
            if self._job is not None:
                self._job["phase"] = text
        self._line(f"—— {text}")

    def _finish(self, state: str, *, error: str | None = None, conflict=None, result=None) -> None:
        with self._lock:
            if self._job is not None:
                self._job.update(state=state, finished=time.time(), error=error, conflict=list(conflict or []),
                                 result=result, phase="")

    def _lines(self) -> list[str]:
        with self._lock:
            return list(self._job["log"]) if self._job is not None else []

    def _work(self, action: str, specs: list[tuple[str, str]], cancel: threading.Event) -> None:
        try:
            if action == "install":
                self._do_install(specs, cancel)
            else:
                self._do_uninstall(specs, cancel)
        except RuntimeProblem as exc:
            self._finish("cancelled" if cancel.is_set() else "failed", error=str(exc))
        except Exception as exc:                                 # noqa: BLE001 —— 后台线程里的错要让页面看得到
            log.exception("装包出错")
            self._finish("failed", error=f"出错了：{type(exc).__name__}: {exc}")

    def _run(self, cmd: list, cancel: threading.Event) -> int:
        self.root.mkdir(parents=True, exist_ok=True)
        code = self.runner(cmd, pip_env(), self._line, cancel, cwd=str(self.root))   # 不在仓库目录里跑 pip
        if cancel.is_set():
            raise RuntimeProblem("停下了。装了一半的包可能不完整，要用的话再装一遍。")
        return code

    def _ensure_env(self, cancel: threading.Event) -> list[str]:
        """环境没有或者 Python 版本对不上时建（重建）。返回重建时要一起装回的写法（照 requirements.txt）。"""
        state = self.env_state()
        again: list[str] = []
        if state["exists"] and not state["stale"]:
            return again
        if state["exists"]:
            again = sorted(self.requested().values(), key=str.lower)
            self._phase(f"装包用的环境是 Python {state['python'] or '?'} 建的，软件现在是 {platform.python_version()}："
                        "重建" + (f"，以前装的（{'、'.join(again)}）一起装回" if again else ""))
            shutil.rmtree(self.env_dir)
        else:
            self._phase("第一次装包：先建一个单独的环境（要几十秒）")
        self.root.mkdir(parents=True, exist_ok=True)
        code = self._run([self.python, "-m", "venv", str(self.env_dir)], cancel)
        if code != 0 or not self.env_python.exists():
            tail = "；".join(x for x in self._lines()[-3:] if x and not x.startswith("——"))
            raise RuntimeProblem("建环境没成功" + (f"：{tail[:300]}" if tail else ""))
        return again

    def _write_support_files(self) -> Path:
        """版本表和指向软件自带包的 .pth：每次装之前按当时自带的包重写（软件更新、文件夹挪过都跟得上）。"""
        own = bundled()
        site = self.site_dir()
        site.mkdir(parents=True, exist_ok=True)
        mine = str(site.resolve())
        folders = sorted({d["folder"] for d in own.values() if d["folder"] and d["folder"] != mine})
        # 3.13 起 .pth 先按 UTF-8 读；以前按本地编码读（Windows 上是 GBK 这类），路径里有中文时要对上
        enc = "utf-8" if sys.version_info >= (3, 13) else (locale.getpreferredencoding(False) or "utf-8")
        try:
            (site / PTH_NAME).write_text("".join(f"{f}\n" for f in folders), encoding=enc)
        except UnicodeEncodeError:
            (site / PTH_NAME).write_text("".join(f"{f}\n" for f in folders), encoding="utf-8")
        constraints = self.env_dir / CONSTRAINTS_NAME
        constraints.write_text("# 软件自带的包，版本不能换（QPan金融终端每次装包前重写）\n" +
                               "".join(f"{d['name']}=={d['version']}\n" for k, d in sorted(own.items())
                                       if k not in OWN_TOOLS), encoding="utf-8")
        return constraints

    def _do_install(self, specs: list[tuple[str, str]], cancel: threading.Event) -> None:
        again = self._ensure_env(cancel)
        constraints = self._write_support_files()
        asked = {k for k, _ in specs}
        wanted = [s for _, s in specs] + [s for s in again if canonical(SPEC_RE.match(s).group(1)) not in asked]
        self._phase("正在装：" + "、".join(wanted))
        cmd = [str(self.env_python), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
               "--progress-bar", "off", "--no-warn-script-location", "--constraint", str(constraints), "--", *wanted]
        code = self._run(cmd, cancel)
        lines = self._lines()
        if code != 0:
            self._finish("failed", error=explain_failure(lines, wanted), conflict=conflict_lines(lines))
            return
        own = bundled()
        req = self.requested()
        for key, spec in specs:
            if key not in own:                                  # 软件自带的不记（"已经有了"也算装成）
                req[key] = spec
        self._save_requested(req)
        self._changed()
        got = installed_from_output(lines)
        already = satisfied_from_output(lines)
        result = {"installed": [{"name": n, "version": v} for n, v in got],
                  "bundled": [k for k, _ in specs if k in own],
                  "already": [n for n in already if canonical(n) in asked and canonical(n) not in own]}
        self._finish("ok", result=result)

    def _do_uninstall(self, specs: list[tuple[str, str]], cancel: threading.Event) -> None:
        self._phase("正在卸：" + "、".join(n for _, n in specs))
        cmd = [str(self.env_python), "-m", "pip", "uninstall", "-y", "--disable-pip-version-check", "--no-input",
               "--", *[n for _, n in specs]]
        code = self._run(cmd, cancel)
        lines = self._lines()
        if code != 0:
            self._finish("failed", error=explain_failure(lines))
            return
        req = self.requested()
        for key, _ in specs:
            req.pop(key, None)
        self._save_requested(req)
        self._changed()
        gone = []
        for line in lines:
            m = re.match(r"\s*Successfully uninstalled ([A-Za-z0-9._-]+)-(\S+)$", line)
            if m:
                gone.append({"name": m.group(1), "version": m.group(2)})
        self._finish("ok", result={"uninstalled": gone})

    def _changed(self) -> None:
        self.changed_at = time.time()
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:                                   # noqa: BLE001
                log.exception("装包以后的收拾出错")
