"""从文件装模块（docs/tx-runtime-notes.md 第 7 节）：别人或自己写好的一包功能（后端的接口、页面），从文件夹或 ZIP 装上。

- 代码放 `<数据目录>/runtime/modules/<id>/`，数据放 `<数据目录>/modules/<id>/`（**卸载只删代码，数据留着**，再装回来还在）；
  装了哪些、启用没有记在 `<数据目录>/runtime/modules.json`。
- 后端按 `kanpan_modules.<id>.<backend>` 导入，用 `deps.registry.add / remove` 挂上、摘下（写法见 server/registry.py 开头）。
  挂上以后核对：接口路径都在 `/api/<id>/` 下面、给助手的工具名以 `<id>_` 开头、功能名以 `<id>` 开头；不合的马上摘下并说明。
- 运行环境的开关管着它：关掉时全部摘下，打开时（还有服务启动时）把启用了的按依赖的先后装回来。
- 模块拿到的 `deps` 是一份副本：多了 `module_id`、`module_data`（它的数据目录）；`scheduler`、`events` 换成包了一层的，
  模块停用、重新加载以后，它以前登记的定时任务和事件处理函数就不再被调用（注册表没有"撤销登记"的接口）。
- 这不是安全沙箱：模块的代码和软件在同一个进程里，以你的用户身份运行。页面上写明，只安装你信任的模块。

ZIP 和文件夹都先逐条检查路径（不许绝对路径、盘符、`..`、符号链接，`/` 和 `\\` 都当分隔符拆），文件最多 2000 个、
解出来合计最多 50 MB（数实际写出的字节，不信 ZIP 头里写的大小）；任何一条不过就整个不装，说清是哪一条路径。
先解到 `modules/.staging-*`，看过清单再整个挪过去；Finder 压缩时带的 `__MACOSX/`、`.DS_Store` 这类跳过。
"""

from __future__ import annotations

import copy
import importlib
import json
import keyword
import logging
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
import threading
import time
import types
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Callable

from .notebooks import NotFound
from .process import RuntimeProblem

log = logging.getLogger(__name__)

MANIFEST_NAME = "kanpan.module.json"
MANIFEST_VERSION = 1
MAX_FILES = 2000
MAX_TOTAL = 50 * 1024 * 1024            # 解出来的合计
MAX_UPLOAD = 60 * 1024 * 1024           # 上传的 ZIP 本身（请求体）
MAX_MANIFEST = 64 * 1024
MAX_PATH = 300
MAX_REQUIRES = 20
MAX_CSS = 10
PACKAGE_ROOT = "kanpan_modules"
ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
VERSION_RE = re.compile(r"^\d{1,6}(?:\.\d{1,6}){0,3}(?:[-+][0-9A-Za-z.-]{1,32})?$")
ICON_RE = re.compile(r"^[a-z0-9-]{1,32}$")
TOOL_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
STAMP_RE = re.compile(r"^[0-9a-f]{1,20}$")
SKIP_DIRS = {"__MACOSX", "__pycache__", ".git", ".svn", ".hg", "node_modules"}
SKIP_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}
WIN_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
RESERVED_IDS = {"modules", "runtime", PACKAGE_ROOT}
MB = 1024 * 1024
WARNING = ("这不是安全沙箱，只安装你信任的模块：模块的代码和软件在同一个进程里，以你的用户身份运行，"
           "能读写你能读写的文件、能联网；它要是出了大错（比如把进程弄崩），整个软件会跟着停。")
# 模块的页面能取的文件（别的一律不给）：浏览器按类型执行，所以类型由这里定，不看文件内容
FILE_TYPES = {
    ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".woff2": "font/woff2", ".woff": "font/woff", ".txt": "text/plain; charset=utf-8",
}


class ModuleExists(RuntimeProblem):
    """要装的模块已经装了，又没说要换。页面据此问"换成这一份？"（409，code 是 exists）。"""

    def __init__(self, installed: dict, incoming: dict) -> None:
        same = "也" if incoming["version"] == installed["version"] else ""
        super().__init__(f"已经装了「{installed['name']}」{installed['version']}，这一份{same}是 {incoming['version']}。"
                         "要换成这一份，选「换成这一份」：代码换掉，数据留着。")
        self.installed, self.incoming = installed, incoming


# ---------------------------------------------------------------- 路径 ----

def clean_path(raw: Any) -> str:
    """ZIP 里、文件夹里的一条路径 → 模块里的相对路径（`/` 分隔）。不合规矩抛 RuntimeProblem，说清是哪一条。"""
    name = str(raw)
    show = name if len(name) <= 120 else name[:120] + "…"
    if len(name) > MAX_PATH:
        raise RuntimeProblem(f"路径太长（超过 {MAX_PATH} 个字）：「{show}」")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise RuntimeProblem(f"路径里有控制字符：{show!r}")
    if name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        raise RuntimeProblem(f"不收绝对路径：「{show}」")
    parts = [p for p in re.split(r"[\\/]+", name) if p not in ("", ".")]
    if not parts:
        raise RuntimeProblem(f"「{show}」不是文件路径")
    for p in parts:
        if p == "..":
            raise RuntimeProblem(f"路径里不能有 ..（会写到模块外面）：「{show}」")
        if (any(c in p for c in ':<>"|?*') or p != p.rstrip(" .")
                or p.split(".")[0].lower() in WIN_RESERVED):
            raise RuntimeProblem(f"文件名在 Windows 上存不了：「{show}」")
    return "/".join(parts)


def _junk(path: str) -> bool:
    """压缩、拷贝时顺带进来的东西（Finder 的 __MACOSX、.DS_Store，Python 的缓存，版本库），跳过不装。"""
    parts = path.split("/")
    return (any(p in SKIP_DIRS for p in parts[:-1]) or parts[-1] in SKIP_FILES or parts[-1].startswith("._")
            or parts[-1].endswith((".pyc", ".pyo")))


def _check_list(paths: list[str]) -> None:
    """要写的文件清单：不空、不超过个数、没有只差大小写的重名、没有"既是文件又是文件夹"。"""
    if not paths:
        raise RuntimeProblem("里面没有文件")
    if len(paths) > MAX_FILES:
        raise RuntimeProblem(f"文件太多（{len(paths)} 个），模块最多 {MAX_FILES} 个文件")
    seen: dict[str, str] = {}
    for p in paths:
        key = p.casefold()
        if key in seen:
            raise RuntimeProblem(f"有两个文件重名（或者只差大小写，Mac 和 Windows 上会互相覆盖）：「{seen[key]}」「{p}」")
        seen[key] = p
    dirs = {"/".join(p.split("/")[:i]).casefold() for p in paths for i in range(1, p.count("/") + 1)}
    for p in paths:
        if p.casefold() in dirs:
            raise RuntimeProblem(f"「{p}」既是文件又是文件夹")


def _target(dest: Path, path: str) -> Path:
    target = dest.joinpath(*path.split("/"))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeProblem(f"「{path}」写不进去：{exc.strerror or exc}") from exc
    if not target.resolve().is_relative_to(dest.resolve()):          # 上面都查过了，这里再保一道
        raise RuntimeProblem(f"「{path}」会写到模块外面")
    return target


def _copy(src: IO[bytes], out: IO[bytes], total: int, path: str) -> int:
    while True:
        chunk = src.read(1 << 16)
        if not chunk:
            return total
        total += len(chunk)
        if total > MAX_TOTAL:
            raise RuntimeProblem(f"解出来超过 {MAX_TOTAL // MB} MB（到「{path}」为止），模块不能这么大")
        out.write(chunk)


def unpack_zip(fh: IO[bytes], dest: Path) -> None:
    """把 ZIP 解到 dest（空文件夹）。先把每一条都查过再写；写的时候数实际的字节。"""
    try:
        zf = zipfile.ZipFile(fh)
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as exc:
        raise RuntimeProblem("这不是 ZIP 压缩包，或者压缩包坏了") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES * 2:
            raise RuntimeProblem(f"压缩包里的条目太多（{len(infos)} 个），模块最多 {MAX_FILES} 个文件")
        files = []
        for info in infos:
            path = clean_path(info.filename)
            if stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF):
                raise RuntimeProblem(f"不收符号链接：「{info.filename}」")
            if info.flag_bits & 0x1:
                raise RuntimeProblem(f"「{info.filename}」加了密码，解不开")
            if info.is_dir() or _junk(path):
                continue
            files.append((path, info))
        _check_list([p for p, _ in files])
        declared = sum(info.file_size for _, info in files)
        if declared > MAX_TOTAL:
            raise RuntimeProblem(f"解出来有 {declared / MB:.1f} MB，模块最多 {MAX_TOTAL // MB} MB")
        total = 0
        for path, info in files:
            target = _target(dest, path)
            try:
                with zf.open(info) as src, open(target, "xb") as out:
                    total = _copy(src, out, total, path)
            except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
                raise RuntimeProblem(f"压缩包坏了，「{path}」解不出来（{exc}）") from exc


def copy_folder(src: Path, dest: Path) -> None:
    """把文件夹拷到 dest（空文件夹）。不跟着符号链接走，遇到就整个不装。"""
    src = Path(src)
    files: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        here = Path(dirpath)
        for d in list(dirnames):
            if (here / d).is_symlink():
                raise RuntimeProblem(f"不收符号链接：「{(here / d).relative_to(src).as_posix()}」")
            if d in SKIP_DIRS:
                dirnames.remove(d)
        for f in filenames:
            full = here / f
            rel = full.relative_to(src).as_posix()
            if full.is_symlink():
                raise RuntimeProblem(f"不收符号链接：「{rel}」")
            path = clean_path(rel)
            if _junk(path):
                continue
            if not full.is_file():
                raise RuntimeProblem(f"「{rel}」不是普通文件")
            files.append((path, full))
            if len(files) > MAX_FILES:
                raise RuntimeProblem(f"文件太多（超过 {MAX_FILES} 个），选的是模块的文件夹吗？")
    _check_list([p for p, _ in files])
    declared = sum(full.stat().st_size for _, full in files)
    if declared > MAX_TOTAL:
        raise RuntimeProblem(f"文件夹里有 {declared / MB:.1f} MB，模块最多 {MAX_TOTAL // MB} MB")
    total = 0
    for path, full in files:
        with open(full, "rb") as fsrc, open(_target(dest, path), "xb") as out:
            total = _copy(fsrc, out, total, path)


def module_root(staged: Path) -> Path:
    """清单在最外层，或者在最外层唯一的那个文件夹里（压缩一个文件夹时常这样）。"""
    if (staged / MANIFEST_NAME).is_file():
        return staged
    entries = list(staged.iterdir())
    if len(entries) == 1 and entries[0].is_dir() and (entries[0] / MANIFEST_NAME).is_file():
        return entries[0]
    raise RuntimeProblem(f"没找到 {MANIFEST_NAME}：它要在最外层，或者在最外层唯一的那个文件夹里")


# ---------------------------------------------------------------- 清单 ----

@dataclass
class Manifest:
    id: str
    name: str
    version: str
    description: str = ""
    requires: list[str] = field(default_factory=list)
    backend: str | None = None          # 模块里后端包的相对路径（"backend"）
    page: dict | None = None            # {root, entry, css, label, icon}：entry、css 是相对 root 的路径

    @property
    def package(self) -> str:
        return ".".join([PACKAGE_ROOT, self.id, *str(self.backend).split("/")])

    def brief(self) -> dict:
        return {"id": self.id, "name": self.name, "version": self.version}


def _text(data: dict, key: str, lo: int, hi: int, *, default: str = "") -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise RuntimeProblem(f"清单里的 {key} 要是文字")
    value = value.strip()
    if not lo <= len(value) <= hi:
        raise RuntimeProblem(f"清单里的 {key} 要 {lo}~{hi} 个字（现在 {len(value)} 个）")
    return value


def _file_in(root: Path, rel: Any, what: str, suffixes: tuple[str, ...]) -> str:
    path = clean_path(rel)
    if not path.lower().endswith(suffixes):
        raise RuntimeProblem(f"{what}要是 {' / '.join(suffixes)} 文件：「{path}」")
    full = root.joinpath(*path.split("/"))
    if full.is_symlink() or not full.is_file():
        raise RuntimeProblem(f"{what}「{path}」在模块里找不到")
    return path


def _now(value: Any) -> str:
    """出错时说清单里现在写的是什么：字符串放进「」，别的（数字、列表）照 JSON 写，没写就说没写；太长截掉。"""
    if value is None:
        return "现在没写"
    if isinstance(value, str):
        text = f"「{value}」"
    else:
        try:
            text = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            text = repr(value)
    if len(text) > 60:
        text = text[:59] + "…"
    return f"现在是{text}" if isinstance(value, str) else f"现在是 {text}"


def read_manifest(root: Path, *, builtin: set[str] = frozenset(), reserved: set[str] = frozenset()) -> Manifest:
    """读并检查清单（字段见 docs/tx-runtime-notes.md 7.1）。不合规矩抛 RuntimeProblem，说清是哪一个字段。"""
    f = Path(root) / MANIFEST_NAME
    try:
        raw = f.read_bytes()
    except OSError as exc:
        raise RuntimeProblem(f"{MANIFEST_NAME} 读不出来：{exc.strerror or exc}") from exc
    if len(raw) > MAX_MANIFEST:
        raise RuntimeProblem(f"{MANIFEST_NAME} 太大（超过 {MAX_MANIFEST // 1024} KB）")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeProblem(f"{MANIFEST_NAME} 不是合法的 JSON（{exc}）") from exc
    if not isinstance(data, dict):
        raise RuntimeProblem(f"{MANIFEST_NAME} 里要是一个 JSON 对象")
    if data.get("manifest") != MANIFEST_VERSION:
        raise RuntimeProblem(f"清单格式的版本（manifest）要写 {MANIFEST_VERSION}，{_now(data.get('manifest'))}")
    mid = data.get("id")
    if not isinstance(mid, str) or not ID_RE.match(mid):
        raise RuntimeProblem(f"清单里的 id 要是小写字母开头、只有小写字母、数字和下划线的 2~40 个字符（{_now(mid)}）")
    if mid in builtin:
        raise RuntimeProblem(f"id「{mid}」是软件自带的模块，换一个")
    if mid in reserved or mid in RESERVED_IDS:
        raise RuntimeProblem(f"id「{mid}」和软件已有的接口 /api/{mid}/ 撞了，换一个")
    name = _text(data, "name", 1, 40)
    version = data.get("version")
    if not isinstance(version, str) or not VERSION_RE.match(version):
        raise RuntimeProblem(f"清单里的 version 要写成 1.2.3 这样（{_now(version)}）")
    description = _text(data, "description", 0, 500)

    requires = data.get("requires", [])
    if not isinstance(requires, list) or len(requires) > MAX_REQUIRES:
        raise RuntimeProblem(f"清单里的 requires 要是模块 id 的列表，最多 {MAX_REQUIRES} 个")
    req: list[str] = []
    for r in requires:
        if not isinstance(r, str) or not ID_RE.match(r):
            raise RuntimeProblem(f"requires 里的「{r}」不是模块 id")
        if r == mid:
            raise RuntimeProblem("requires 里写了它自己")
        if r not in req:
            req.append(r)

    backend = data.get("backend")
    if backend is not None:
        if not isinstance(backend, str):
            raise RuntimeProblem("清单里的 backend 要是模块里一个文件夹的相对路径")
        backend = clean_path(backend)
        for seg in backend.split("/"):
            if not seg.isidentifier() or keyword.iskeyword(seg) or not seg.isascii():
                raise RuntimeProblem(f"backend 的每一段都要能当 Python 的包名（「{seg}」不行）")
        pkg = Path(root).joinpath(*backend.split("/"))
        for need in ("__init__.py", "api.py"):
            if not (pkg / need).is_file():
                raise RuntimeProblem(f"后端「{backend}」里没有 {need}")

    page = data.get("page")
    if page is not None:
        if not isinstance(page, dict):
            raise RuntimeProblem("清单里的 page 要是一个对象：{entry, css, label, icon}")
        entry = _file_in(Path(root), page.get("entry"), "页面入口", (".js", ".mjs"))
        page_root = entry.rsplit("/", 1)[0] if "/" in entry else ""
        css = page.get("css", [])
        if not isinstance(css, list) or len(css) > MAX_CSS:
            raise RuntimeProblem(f"page.css 要是样式文件的列表，最多 {MAX_CSS} 个")
        css_paths = [_file_in(Path(root), c, "样式", (".css",)) for c in css]
        for c in [entry, *css_paths]:
            if page_root and not c.startswith(page_root + "/"):
                raise RuntimeProblem(f"页面的文件要和入口在同一个文件夹（{page_root}/）里：「{c}」")
        cut = len(page_root) + 1 if page_root else 0
        label = _text(page, "label", 1, 8, default=name[:8])
        icon = page.get("icon", "module")
        if not isinstance(icon, str) or not ICON_RE.match(icon):
            raise RuntimeProblem(f"page.icon 要是图标名（小写字母、数字、连字符），{_now(icon)}")
        page = {"root": page_root, "entry": entry[cut:], "css": [c[cut:] for c in css_paths], "label": label, "icon": icon}
    if backend is None and page is None:
        raise RuntimeProblem("清单里 backend 和 page 至少要有一样，不然这个模块什么也不做")
    return Manifest(mid, name, version, description, req, backend, page)


# ------------------------------------------------------ 给模块的 deps ----

class _ModuleScheduler:
    """模块拿到的定时器：停用、重新加载以后，它以前登记的事不再跑（注册表的定时器没有"撤销"）。"""

    def __init__(self, real: Any, alive: Callable[[], bool], mid: str) -> None:
        self._real, self._alive, self._mid = real, alive, mid

    def every(self, seconds: float, fn: Callable[[], Any], name: str) -> None:
        alive = self._alive
        self._real.every(seconds, lambda: fn() if alive() else None, f"{self._mid}：{name}")

    def jobs(self) -> list[dict]:
        return self._real.jobs()


class _ModuleEvents:
    """模块拿到的事件：停用、重新加载以后，它以前订阅的处理函数不再被调用。发布照常。"""

    def __init__(self, real: Any, alive: Callable[[], bool]) -> None:
        self._real, self._alive = real, alive

    def subscribe(self, topic: str, fn: Callable[[dict], Any]) -> None:
        alive = self._alive
        self._real.subscribe(topic, lambda payload: fn(payload) if alive() else None)

    def publish(self, topic: str, payload: dict | None = None) -> int:
        return self._real.publish(topic, payload)


# ---------------------------------------------------------------- 管理 ----

class Modules:
    def __init__(self, root: Path, data_dir: Path, deps: Any, *, switch_on: Callable[[], bool]) -> None:
        self.code_root = Path(root) / "modules"          # <数据目录>/runtime/modules/<id>/
        self.state_file = Path(root) / "modules.json"
        self.data_root = Path(data_dir) / "modules"      # <数据目录>/modules/<id>/（卸载不删）
        self.deps = deps
        self.switch_on = switch_on                       # 运行环境的开关开着没有
        self._lock = threading.RLock()
        self._why: dict[str, str] = {}                   # 没挂上的原因（注册表以外的：依赖、清单、接口路径……）
        self._live: dict[str, object] = {}               # 挂着的模块 → 这一次加载的记号（定时器、事件据此判断还算不算数）

    # 记录 --------------------------------------------------------------------
    def _state(self) -> dict:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            mods = data.get("modules") if isinstance(data, dict) else None
            if isinstance(mods, dict):
                return {"modules": {k: v for k, v in mods.items()
                                    if isinstance(k, str) and ID_RE.match(k) and isinstance(v, dict)}}
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("模块的记录读不出来，当作没装")
        return {"modules": {}}

    def _save(self, state: dict) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_name(self.state_file.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def installed(self) -> list[str]:
        return list(self._state()["modules"])

    # 查 ----------------------------------------------------------------------
    def builtin_ids(self) -> set[str]:
        reg = self.deps.registry
        return {s.id for s in reg.states if s.builtin} if reg is not None else set()

    def reserved_ids(self) -> set[str]:
        """软件已有的接口前缀（/api/<这个>/…）。装了的模块自己的前缀不算（换版本时不该撞上自己）。"""
        ids = set(RESERVED_IDS)
        for r in self.deps.app.router.routes:
            m = re.match(r"^/api/([^/{]+)", getattr(r, "path", "") or "")
            if m:
                ids.add(m.group(1))
        return ids - set(self.installed())

    def manifest(self, mid: str) -> Manifest:
        """装了的模块的清单（每次现读：在文件夹里改了代码、重新加载就用新的）。"""
        return read_manifest(self.code_root / mid, builtin=self.builtin_ids())

    def _manifest_or_none(self, mid: str) -> tuple[Manifest | None, str]:
        try:
            return self.manifest(mid), ""
        except RuntimeProblem as exc:
            return None, f"清单有问题：{exc}"

    def up(self, mid: str) -> bool:
        return mid in self._live

    def _name(self, mid: str) -> str:
        if mid in self._state()["modules"]:
            man, _ = self._manifest_or_none(mid)
            return man.name if man else mid
        reg = self.deps.registry.get(mid) if self.deps.registry is not None else None
        return reg.name if reg is not None else mid

    def _up_any(self, mid: str, installed: set[str]) -> bool:
        """一个模块现在起没起来：装的看挂没挂着，自带的看注册表。"""
        if mid in installed:
            return self.up(mid)
        if mid == "runtime":            # 运行环境自己：服务启动时它的 register 还没返回，注册表里还没标上 ok
            return True
        reg = self.deps.registry.get(mid) if self.deps.registry is not None else None
        return bool(reg is not None and reg.builtin and reg.ok)

    def _missing(self, man: Manifest) -> list[str]:
        """依赖里现在没起来的。"""
        installed = set(self.installed())
        return [r for r in man.requires if not self._up_any(r, installed)]

    def _dependents(self, mid: str, *, up_only: bool) -> list[str]:
        out = []
        for other in self.installed():
            if other == mid or (up_only and not self.up(other)):
                continue
            man, _ = self._manifest_or_none(other)
            if man is not None and mid in man.requires:
                out.append(other)
        return out

    def _names(self, ids: list[str]) -> str:
        return "、".join(f"「{self._name(i)}」" for i in ids)

    def public(self) -> list[dict]:
        state = self._state()["modules"]
        on = self.switch_on()
        rows = []
        for mid, rec in sorted(state.items(), key=lambda kv: (kv[1].get("installed") or 0, kv[0])):
            man, bad = self._manifest_or_none(mid)
            reg = self.deps.registry.get(mid) if self.deps.registry is not None else None
            error = self._why.get(mid) or (reg.error if reg is not None and not reg.ok else "") or bad
            if not on:
                error = ""
            rows.append({
                "id": mid,
                "name": man.name if man else mid,
                "version": man.version if man else "",
                "description": man.description if man else "",
                "enabled": bool(rec.get("enabled")),
                "up": self.up(mid),
                "error": error,
                "requires": [{"id": r, "name": self._name(r), "up": self._up_any(r, set(state))}
                             for r in (man.requires if man else [])],
                "required_by": [{"id": d, "name": self._name(d), "up": self.up(d)}
                                for d in self._dependents(mid, up_only=False)],
                "backend": bool(man and man.backend),
                "page": dict(man.page) if man and man.page else None,
                "tools": [t.get("name") for t in (reg.tools if reg is not None and reg.ok else [])],
                "stamp": str(rec.get("stamp") or ""),
                "installed": rec.get("installed"),
                "code_dir": str(self.code_root / mid),
                "data_dir": str(self.data_root / mid),
            })
        return rows

    def one(self, mid: str) -> dict:
        for row in self.public():
            if row["id"] == mid:
                return row
        raise NotFound("没有这个模块")

    # 装 ----------------------------------------------------------------------
    def install_zip(self, fh: IO[bytes], *, replace: bool = False) -> dict:
        return self._install(lambda dest: unpack_zip(fh, dest), replace)

    def install_path(self, path: str, *, replace: bool = False) -> dict:
        """本机的调用方（助手、测试）给路径：文件夹或 .zip。"""
        src = Path(str(path)).expanduser()
        if not src.is_absolute():
            raise RuntimeProblem("要给完整的路径（文件夹或 .zip）")
        if src.is_dir():
            return self._install(lambda dest: copy_folder(src.resolve(), dest), replace)
        if src.is_file() and src.suffix.lower() == ".zip":
            with open(src, "rb") as fh:
                return self.install_zip(fh, replace=replace)
        raise RuntimeProblem(f"「{src}」不是文件夹，也不是 .zip")

    def _install(self, fill: Callable[[Path], None], replace: bool) -> dict:
        with self._lock:
            self.code_root.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.code_root))
            try:
                fill(staging)
                root = module_root(staging)
                man = read_manifest(root, builtin=self.builtin_ids(), reserved=self.reserved_ids())
                state = self._state()
                old = state["modules"].get(man.id)
                dest = self.code_root / man.id
                if old is not None and not replace:
                    cur, _ = self._manifest_or_none(man.id)
                    raise ModuleExists(cur.brief() if cur else {"id": man.id, "name": man.id, "version": "?"}, man.brief())
                self._check_cycle(man)
                enabled = bool(old.get("enabled", True)) if old is not None else True
                if old is not None or dest.exists():
                    self._unload(man.id)
                    trash = self.code_root / f".old-{man.id}-{secrets.token_hex(4)}"
                    if dest.exists():
                        dest.rename(trash)
                    root.rename(dest)
                    shutil.rmtree(trash, ignore_errors=True)
                else:
                    root.rename(dest)
                (self.data_root / man.id).mkdir(parents=True, exist_ok=True)
                state["modules"][man.id] = {"enabled": enabled, "installed": time.time(), "stamp": secrets.token_hex(6)}
                self._save(state)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
            self._why.pop(man.id, None)
            if enabled and self.switch_on():
                self.load_enabled()             # 连带等着它的（依赖它、先装上的）一起挂上
            log.info("装上了模块 %s %s", man.id, man.version)
            return self.one(man.id)

    def _check_cycle(self, man: Manifest) -> None:
        graph = {}
        for mid in self.installed():
            m, _ = self._manifest_or_none(mid)
            graph[mid] = m.requires if m else []
        graph[man.id] = man.requires

        def walk(node: str, trail: list[str]) -> None:
            for nxt in graph.get(node, []):
                if nxt == man.id:
                    raise RuntimeProblem("依赖绕成了圈：" + " → ".join([*trail, nxt]))
                if nxt not in trail:
                    walk(nxt, [*trail, nxt])

        walk(man.id, [man.id])

    # 启用、停用、重新加载、卸载 ---------------------------------------------
    def _rec(self, state: dict, mid: str) -> dict:
        rec = state["modules"].get(mid)
        if rec is None:
            raise NotFound("没有这个模块")
        return rec

    def enable(self, mid: str) -> dict:
        with self._lock:
            state = self._state()
            rec = self._rec(state, mid)
            man = self.manifest(mid)
            missing = self._missing(man)
            if missing:
                raise RuntimeProblem(f"要先启用{self._names(missing)}，「{man.name}」用到它")
            rec["enabled"] = True
            self._save(state)
            self._why.pop(mid, None)
            if self.switch_on():
                self._unload(mid)
                self.load_enabled()             # 连带等着它的一起挂上
            return self.one(mid)

    def disable(self, mid: str) -> dict:
        with self._lock:
            state = self._state()
            rec = self._rec(state, mid)
            users = self._dependents(mid, up_only=True)
            if users:
                raise RuntimeProblem(f"{self._names(users)}用到它，先停用{'它们' if len(users) > 1 else '它'}")
            rec["enabled"] = False
            self._save(state)
            self._unload(mid)
            self._why.pop(mid, None)
            return self.one(mid)

    def reload(self, mid: str) -> dict:
        """重新读代码再挂上（在模块的文件夹里改了代码以后用）。页面的地址也换一个，浏览器会重新取。"""
        with self._lock:
            state = self._state()
            rec = self._rec(state, mid)
            if not rec.get("enabled"):
                raise RuntimeProblem("停用着的模块不用重新加载：启用它就是重新加载")
            self._unload(mid)
            rec["stamp"] = secrets.token_hex(6)
            self._save(state)
            self._why.pop(mid, None)
            if self.switch_on():
                self._load(mid)
            return self.one(mid)

    def uninstall(self, mid: str) -> dict:
        """卸载：摘下、删代码，数据目录留着（再装回来还在）。有开着的模块用到它时不让卸。"""
        with self._lock:
            state = self._state()
            self._rec(state, mid)
            users = self._dependents(mid, up_only=True)
            if users:
                raise RuntimeProblem(f"{self._names(users)}用到它，先停用{'它们' if len(users) > 1 else '它'}")
            name = self._name(mid)
            self._unload(mid)
            del state["modules"][mid]
            self._save(state)
            self._why.pop(mid, None)
            code = self.code_root / mid
            if code.exists():
                trash = self.code_root / f".old-{mid}-{secrets.token_hex(4)}"
                code.rename(trash)
                shutil.rmtree(trash, ignore_errors=True)
            log.info("卸载了模块 %s", mid)
            return {"id": mid, "name": name, "data_dir": str(self.data_root / mid)}

    # 开关、启动 --------------------------------------------------------------
    def on_switch(self, enabled: bool) -> None:
        if enabled:
            self.load_enabled()
        else:
            self.unload_all()

    def _order(self, ids: list[str]) -> list[str]:
        """按依赖排先后（被用到的先挂）。绕成圈的排不进去，记下原因。"""
        mans = {}
        for mid in ids:
            man, bad = self._manifest_or_none(mid)
            if man is None:
                self._why[mid] = bad
            else:
                mans[mid] = man
        done: list[str] = []
        pending = dict(mans)
        while pending:
            ready = [m for m, man in pending.items() if not any(r in pending for r in man.requires)]
            if not ready:
                for m in pending:
                    self._why[m] = "依赖绕成了圈，挂不上"
                break
            for m in sorted(ready):
                done.append(m)
                del pending[m]
        return done

    def load_enabled(self) -> None:
        """把启用了的按依赖的先后挂上（服务启动、开关打开时）。一个挂不上不影响别的。"""
        with self._lock:
            state = self._state()["modules"]
            for mid in self._order([m for m, rec in state.items() if rec.get("enabled")]):
                if not self.up(mid):
                    try:
                        self._load(mid)
                    except Exception as exc:                    # noqa: BLE001 —— 一个模块坏了不该挡住别的
                        log.exception("模块 %s 挂不上", mid)
                        self._why[mid] = f"挂不上：{type(exc).__name__}: {exc}"[:300]

    def unload_all(self) -> None:
        with self._lock:
            for mid in reversed(self._order([m for m in self.installed() if self.up(m)])):
                self._unload(mid)
            for mid in list(self._live):
                self._unload(mid)

    def close(self) -> None:
        """服务关闭：注册表自己会调各模块的 close，这里只是不再算挂着。"""
        self._live.clear()

    # 挂上、摘下 --------------------------------------------------------------
    def _namespace(self) -> None:
        pkg = sys.modules.get(PACKAGE_ROOT)
        if pkg is None or not hasattr(pkg, "__path__"):
            pkg = types.ModuleType(PACKAGE_ROOT, "从文件装的模块（QPan金融终端的运行环境）")
            pkg.__package__ = PACKAGE_ROOT
            sys.modules[PACKAGE_ROOT] = pkg
        pkg.__path__ = [str(self.code_root)]        # 一个进程里只有一个服务；测试里先后起的几个应用各用各的

    def _purge(self, mid: str) -> None:
        prefix = f"{PACKAGE_ROOT}.{mid}"
        for name in [n for n in sys.modules if n == prefix or n.startswith(prefix + ".")]:
            del sys.modules[name]

    def _load(self, mid: str) -> None:
        self._why.pop(mid, None)
        try:
            man = read_manifest(self.code_root / mid, builtin=self.builtin_ids())
        except RuntimeProblem as exc:
            self._why[mid] = f"清单有问题：{exc}"
            return
        missing = self._missing(man)
        if missing:
            self._why[mid] = f"要先启用{self._names(missing)}"
            return
        data = self.data_root / mid
        data.mkdir(parents=True, exist_ok=True)
        token = object()
        if not man.backend:
            self._live[mid] = token
            return
        registry = self.deps.registry
        if registry.get(mid) is not None:
            registry.remove(self.deps, mid)
        self._namespace()
        self._purge(mid)
        importlib.invalidate_caches()
        alive = lambda: self._live.get(mid) is token          # noqa: E731
        mdeps = copy.copy(self.deps)
        mdeps.module_id, mdeps.module_data = mid, data
        mdeps.scheduler = _ModuleScheduler(self.deps.scheduler, alive, mid)
        mdeps.events = _ModuleEvents(self.deps.events, alive)
        self._live[mid] = token                                 # register 当中登记的定时器、事件要算数
        state = registry.add(mdeps, mid, man.name, man.package)
        if registry.get(mid) is not state:                      # 重名（上面先摘了，不该发生）
            self._live.pop(mid, None)
            self._why[mid] = state.error
            return
        if not state.ok:
            self._live.pop(mid, None)                           # 原因在注册表的 state.error 里（/api/modules 也看得到）
            if not state.present:
                # 注册表把"找不到 api"当成自带模块"还没做"（present 为假），/api/modules 的读者（外壳齿轮上的点、设置页的
                # 「需要处理」）不算它；从文件装的清单里写了后端，找不到就是坏了（装好以后文件被删了），要让人看见
                state.present = True
                state.error = f"后端「{man.backend}」导入不了（找不到 {man.package}.api）"
            return
        problem = self._check_registered(mid, state)
        if problem:
            self._live.pop(mid, None)
            registry.remove(self.deps, mid)
            self._purge(mid)
            self._why[mid] = problem
            return

    def _check_registered(self, mid: str, state: Any) -> str | None:
        prefix = f"/api/{mid}"
        for r in state.routes:
            p = getattr(r, "path", "") or ""
            if not (p == prefix or p.startswith(prefix + "/")):
                return f"接口路径要以 {prefix}/ 开头（它挂了 {p}），没有挂上"
        others = {t.get("name") for s in self.deps.registry.states if s is not state and s.ok for t in s.tools}
        for t in state.tools:
            n = str(t.get("name", ""))
            if not TOOL_RE.match(n) or not n.startswith(mid + "_"):
                return f"给助手的工具名要以 {mid}_ 开头（它给的是「{n}」），没有挂上"
            if n in others:
                return f"工具名「{n}」和别的模块重了，没有挂上"
            if not callable(t.get("handler")) or not isinstance(t.get("effects"), list) or not t.get("effects"):
                return f"工具「{n}」要有 handler 和 effects（副作用标签，见 server/registry.py 开头），没有挂上"
        for f in state.features:
            if not (f == mid or f.startswith(mid + "_") or f.startswith(mid + ".")):
                return f"功能名要以 {mid} 开头（它给的是「{f}」），没有挂上"
        return None

    def _unload(self, mid: str) -> None:
        self._live.pop(mid, None)
        registry = self.deps.registry
        if registry is not None and registry.get(mid) is not None and not registry.get(mid).builtin:
            registry.remove(self.deps, mid)
        self._purge(mid)

    # 页面的文件 --------------------------------------------------------------
    def page_file(self, mid: str, stamp: str, rel: str) -> tuple[Path, str]:
        """模块页面的一个文件和它的类型。只给开着的模块、页面文件夹里、FILE_TYPES 里的类型；地址里的记号要是现在的。"""
        rec = self._state()["modules"].get(mid)
        if rec is None:
            raise NotFound("没有这个模块")
        if not self.up(mid):
            raise NotFound("这个模块没开着")
        if not STAMP_RE.match(stamp or "") or stamp != rec.get("stamp"):
            raise NotFound("模块换过了，刷新页面")
        man, _ = self._manifest_or_none(mid)
        if man is None or not man.page:
            raise NotFound("这个模块没有页面")
        try:
            path = clean_path(rel)
        except RuntimeProblem as exc:
            raise NotFound(str(exc)) from exc
        base = (self.code_root / mid).joinpath(*[p for p in man.page["root"].split("/") if p]).resolve()
        full = base.joinpath(*path.split("/"))
        if full.is_symlink() or not full.resolve().is_relative_to(base) or not full.is_file():
            raise NotFound("没有这个文件")
        ctype = FILE_TYPES.get(full.suffix.lower())
        if ctype is None:
            raise NotFound("这种文件不给页面用")
        return full, ctype
