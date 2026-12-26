"""是哪个程序算的：每条研究运行记录、每个回测页的结果都带上它（docs/qpan-records-notes.md）。

记什么：
- 版本号（`stockagent.__version__`）；
- 代码摘要：stockagent 包里全部 .py（不含 web/、__pycache__）按相对路径排好，每个文件换行统一成 \\n 以后取 SHA-256，
  再合起来取 SHA-256 的前 16 位。安装包里原样带着同一批 .py（packaging/desktop/kanpan.spec 的 pyz+py），
  所以安装包和同一个提交的源码算出来一样：安装包里没有 git，靠它也说得出是哪一份代码；
- 从源码跑时再加：提交号、有没有没提交的改动（只看 stockagent 包里的 .py，和代码摘要同一批文件）；有的话带改了哪几个文件
  和这些改动的摘要（改动后的内容的 SHA-256），不存改动的全文。

什么时候看：每个进程第一次用到时看一次，之后一直用这一份（`info()`）。Python 的代码在启动时就载入了，运行中改了文件
要重启才生效——运行中重看，记下的就是磁盘上的新代码，不是正在跑的这份。服务启动时先看一次（`warm()`），免得启动以后、
第一次回测之前改了文件，记成改过的。

取不到 git（没装、不是 git 仓库、超时）不报错：提交号和"有没有没提交的改动"记成不知道（None），代码摘要照算。
Windows 上调 git 不闪控制台窗口（CREATE_NO_WINDOW）；`git status` 带 GIT_OPTIONAL_LOCKS=0，不去刷新索引、不占锁
（同一个仓库里别的会话可能正在用 git）。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path

from . import __version__

APP_NAME = "QPan金融终端"
PACKAGE_DIR = Path(__file__).resolve().parent
MAX_FILES = 20                      # 没提交的改动最多记几个文件名（再多只记个数）
SHOWN_FILES = 5                     # 给人看的那句里最多列几个
GIT_TIMEOUT = 5.0
_lock = threading.Lock()
_cached: dict | None = None


def _normalized(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _source_files(package_dir: Path) -> list[tuple[str, Path]]:
    """包里的 .py：(相对包目录的路径，用 / 分隔, 文件)，按路径排好。"""
    out = []
    for path in package_dir.rglob("*.py"):
        rel = path.relative_to(package_dir)
        if rel.parts[0] == "web" or "__pycache__" in rel.parts:
            continue
        out.append((rel.as_posix(), path))
    return sorted(out)


def file_hash(path: Path) -> str:
    return hashlib.sha256(_normalized(path.read_bytes())).hexdigest()


def code_digest(package_dir: Path = PACKAGE_DIR) -> tuple[str, int]:
    """(代码摘要, 几个文件)。读不了的文件按"读不了"算进去，不报错。"""
    h = hashlib.sha256()
    files = _source_files(package_dir)
    for rel, path in files:
        try:
            one = file_hash(path)
        except OSError:
            one = "unreadable"
        h.update(f"{rel}\0{one}\n".encode("utf-8"))
    return h.hexdigest()[:16], len(files)


def _git(repo: Path, *args: str) -> str | None:
    """跑一条 git 命令，返回标准输出；没装、不是仓库、出错、超时一律 None。"""
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=GIT_TIMEOUT, env=env, **kwargs)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8", errors="replace")


def _changed_files(status: str) -> list[str]:
    """`git status --porcelain=v1 -z` 的输出 → 改过的 stockagent 里的 .py（相对仓库的路径），按路径排好。"""
    out, parts, k = set(), status.split("\0"), 0
    while k < len(parts):
        entry = parts[k]
        k += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if "R" in code or "C" in code:          # 改名、复制：后面跟着原来的路径
            k += 1
        rel = path[len("stockagent/"):] if path.startswith("stockagent/") else None
        if rel is None or not rel.endswith(".py") or rel.startswith("web/") or "__pycache__" in rel.split("/"):
            continue
        out.add(path)
    return sorted(out)


def _changes_digest(repo: Path, files: list[str]) -> str:
    h = hashlib.sha256()
    for path in files:
        try:
            one = file_hash(repo / path)
        except OSError:
            one = "deleted"
        h.update(f"{path}\0{one}\n".encode("utf-8"))
    return h.hexdigest()[:16]


def snapshot(package_dir: Path = PACKAGE_DIR, *, frozen: bool | None = None, git=_git) -> dict:
    """现在这份程序：{"version", "code", "files", "source", "commit", "dirty", "changes"}（见文件开头）。不报错。"""
    out: dict = {"version": __version__}
    try:
        out["code"], out["files"] = code_digest(package_dir)
    except Exception:  # noqa: BLE001  看不了包目录也不能让回测失败
        out["code"], out["files"] = None, 0
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        out["source"] = "bundle"
        return out
    out["source"] = "source"
    repo = package_dir.parent
    top = git(repo, "rev-parse", "--show-toplevel", "HEAD")
    lines = (top or "").split()
    try:
        same_repo = len(lines) == 2 and Path(lines[0]).resolve() == repo.resolve()
    except OSError:
        same_repo = False
    if not same_repo:                       # 没装 git、不是 git 仓库，或者包不在这个仓库的根上（比如装进了别处）
        out.update(commit=None, dirty=None)
        return out
    out["commit"] = lines[1]
    status = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", "stockagent")
    if status is None:
        out["dirty"] = None
        return out
    changed = _changed_files(status)
    out["dirty"] = bool(changed)
    if changed:
        out["changes"] = {"count": len(changed), "files": changed[:MAX_FILES], "digest": _changes_digest(repo, changed)}
    return out


def info() -> dict:
    """这个进程的程序（第一次用到时看一次，见文件开头）。返回副本，改了不影响别人。"""
    global _cached
    with _lock:
        if _cached is None:
            _cached = snapshot()
        return {k: (dict(v) if isinstance(v, dict) else v) for k, v in _cached.items()}


def warm() -> None:
    """服务启动时调：在后台先看一次（git 慢的机器上不拖慢启动）。"""
    threading.Thread(target=info, name="program-info", daemon=True).start()


def describe(p: dict | None) -> str:
    """给人看的一句：哪个版本、哪份代码、从哪儿跑的。p 是 snapshot() 的结果；iPhone 版的写法在 Swift 那边。"""
    if not isinstance(p, dict) or not p:
        return "没有记录"
    if p.get("source") == "app":                          # iPhone 版存的记录（同一份数据库，覆盖安装以后能看到）
        app = p.get("app_version")
        build = f"（构建 {p['build']}）" if p.get("build") else ""
        head = f"{APP_NAME} iPhone 版 {app}{build}" if app else f"{APP_NAME} iPhone 版"
        return head + (f"，后端版本 {p['version']}" if p.get("version") else "")
    head = f"{APP_NAME} {p.get('version') or '?'}"
    code = f"代码摘要 {p['code']}" if p.get("code") else "代码摘要没算出来"
    if p.get("source") == "bundle":
        return f"{head}（安装包；{code}）"
    if not p.get("commit"):
        return f"{head}（从源码跑的，取不到 git：提交号、有没有没提交的改动都不知道；{code}）"
    commit = f"提交 {str(p['commit'])[:10]}"
    if p.get("dirty") is None:
        return f"{head}（从源码跑的，{commit}，有没有没提交的改动没查出来；{code}）"
    if not p.get("dirty"):
        return f"{head}（从源码跑的，{commit}，没有没提交的改动；{code}）"
    ch = p.get("changes") or {}
    files = [str(f).removeprefix("stockagent/") for f in ch.get("files") or []]
    count = ch["count"] if isinstance(ch.get("count"), int) else len(files)
    listed = "、".join(files[:SHOWN_FILES]) + (" 等" if count > SHOWN_FILES else "")
    return f"{head}（从源码跑的，{commit}，另有 {count} 个文件没提交：{listed}；改动摘要 {ch.get('digest') or '?'}；{code}）"
