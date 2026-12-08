"""工作区存在 `<data_dir>/workspace.json`：校验、存取、版本号。

一条工作区：
    {"id": "w_…", "name": "…", "layout": <布局>, "args": {模块 id: 那个面板停在的地址参数}, "settings": {设置项: 值},
     "rev": 第几版, "created_at": 秒, "updated_at": 秒}

布局是一棵树（前端 web/js/workspace/ 画它）：
    {"type": "split", "dir": "row" | "col", "sizes": [比例…], "children": [节点…]}      左右分（row）或上下分（col）
    {"type": "group", "id": "g1", "tabs": [模块 id…], "active": 模块 id}                一组标签，显示其中一个
同一个模块在整个布局里只出现一次（页面对象只有一个）。模块 id 认不认得这里不管：用户装的模块可能还没装回来，
前端在那个面板里说明情况。布局是 null 的是空的工作区（面板都关掉了，或者刚新建、还没加模块）。

几条规矩：
- 写文件先写临时文件再换名，写到一半断电也不会留下半个文件；
- 文件读不出来（被别的程序改坏了）时，原样另存一份 `workspace.json.broken-<时间>`，从空的开始，并在列表里说明；
- 改一条要带上读到的 `rev`，对不上（别的设备先改过）抛 `Conflict`，带着现在的那份，由用户决定用哪个。
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

FILE_NAME = "workspace.json"
MAX_WORKSPACES = 50
NAME_MAX = 40
MAX_DEPTH = 6               # 布局树最多几层（左右、上下交替分 6 层，一个屏幕上早就放不下了）
MAX_GROUPS = 16             # 一个工作区最多几组面板
MAX_CHILDREN = 8            # 一次分成几块
MAX_TABS = 30               # 一组最多几个标签
MIN_SIZE = 0.05             # 一块最少占 5%（再小就看不见了，前端拖动时也守这个数）
ARG_MAX = 300               # 一个面板的地址参数最长多少字
MODULE_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
GROUP_ID = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# 能在工作区里单独改的设置，和它们能取的值（和前端 web/js/workspace/settings.js 的 SCOPED 一致）。
# 别的设置（AI 接口、外部 AI、访问口令……）和这台机器或共用的数据有关，只能全局设置，不进这里。
SETTINGS: dict[str, tuple[str, ...]] = {
    "theme": ("dark", "light", "auto"),
    "updown": ("red-up", "green-up"),
}


class WorkspaceError(ValueError):
    """请求里的工作区不合规矩；消息是给人看的一句中文。"""


class NotFound(LookupError):
    pass


class Conflict(Exception):
    """别处先改过了：current 是现在存着的那一份。"""

    def __init__(self, current: dict) -> None:
        super().__init__("这个工作区在别处改过了")
        self.current = current


# ------------------------------------------------------------------ 校验 ----

def clean_name(value: Any) -> str:
    if not isinstance(value, str):
        raise WorkspaceError("工作区的名字要是一段文字")
    name = " ".join(value.split())
    if not name:
        raise WorkspaceError("工作区的名字不能是空的")
    if len(name) > NAME_MAX:
        raise WorkspaceError(f"工作区的名字最多 {NAME_MAX} 个字")
    if CONTROL.search(name):
        raise WorkspaceError("工作区的名字里有控制字符")
    return name


def clean_layout(value: Any) -> dict | None:
    """检查布局并整理：比例归一、每块不小于 MIN_SIZE；同一个模块只能出现一次。None 是空的工作区（面板都关掉了，
    或者刚新建、还没加模块）。"""
    if value is None:
        return None
    seen_modules: set[str] = set()
    seen_groups: set[str] = set()

    def walk(node: Any, depth: int) -> dict:
        if depth > MAX_DEPTH:
            raise WorkspaceError(f"面板分得太细了：最多分 {MAX_DEPTH} 层")
        if not isinstance(node, dict):
            raise WorkspaceError("布局的格式不对")
        kind = node.get("type")
        if kind == "group":
            gid = node.get("id")
            if not isinstance(gid, str) or not GROUP_ID.match(gid):
                raise WorkspaceError("面板组的编号不对")
            if gid in seen_groups:
                raise WorkspaceError(f"面板组的编号 {gid} 重复了")
            seen_groups.add(gid)
            if len(seen_groups) > MAX_GROUPS:
                raise WorkspaceError(f"一个工作区最多 {MAX_GROUPS} 组面板")
            tabs = node.get("tabs")
            if not isinstance(tabs, list) or not tabs:
                raise WorkspaceError("每组面板至少要有一个")
            if len(tabs) > MAX_TABS:
                raise WorkspaceError(f"一组最多 {MAX_TABS} 个面板")
            for t in tabs:
                if not isinstance(t, str) or not MODULE_ID.match(t):
                    raise WorkspaceError("面板的模块编号不对")
                if t in seen_modules:
                    raise WorkspaceError(f"模块 {t} 在布局里出现了两次：一个模块只能开一个面板")
                seen_modules.add(t)
            active = node.get("active")
            return {"type": "group", "id": gid, "tabs": list(tabs), "active": active if active in tabs else tabs[0]}
        if kind == "split":
            direction = node.get("dir")
            if direction not in ("row", "col"):
                raise WorkspaceError("面板只能左右分（row）或上下分（col）")
            children = node.get("children")
            sizes = node.get("sizes")
            if not isinstance(children, list) or not 2 <= len(children) <= MAX_CHILDREN:
                raise WorkspaceError(f"一次分成 2 到 {MAX_CHILDREN} 块")
            if not isinstance(sizes, list) or len(sizes) != len(children):
                raise WorkspaceError("每一块都要有比例")
            if not all(isinstance(s, (int, float)) and not isinstance(s, bool) and s > 0 and s == s and s != float("inf")
                       for s in sizes):
                raise WorkspaceError("比例要是正数")
            return {"type": "split", "dir": direction, "sizes": _normalize([float(s) for s in sizes]),
                    "children": [walk(c, depth + 1) for c in children]}
        raise WorkspaceError("布局里只有 split 和 group 两种节点")

    return walk(value, 1)


def _normalize(sizes: list[float]) -> list[float]:
    """归一，每块至少 MIN_SIZE（小的抬上来、从大的里面匀出去），保留 4 位小数，最后一块补齐误差。"""
    total = sum(sizes)
    out = [s / total for s in sizes]
    for _ in range(len(out)):
        small = [i for i, s in enumerate(out) if s < MIN_SIZE]
        if not small:
            break
        lift = sum(MIN_SIZE - out[i] for i in small)
        big = [i for i, s in enumerate(out) if s > MIN_SIZE]
        room = sum(out[i] - MIN_SIZE for i in big)
        for i in small:
            out[i] = MIN_SIZE
        for i in big:
            out[i] -= lift * (out[i] - MIN_SIZE) / room if room else 0
    out = [round(s, 4) for s in out]
    out[-1] = round(1 - sum(out[:-1]), 4)
    return out


def layout_modules(layout: dict | None) -> list[str]:
    """布局里的模块，从左上到右下。"""
    if not layout:
        return []
    if layout.get("type") == "group":
        return list(layout["tabs"])
    return [m for c in layout.get("children", []) for m in layout_modules(c)]


def clean_args(value: Any, layout: dict | None) -> dict:
    """各面板停在的地址参数（#/<模块>/<参数> 里的参数）。只留布局里有的模块。"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise WorkspaceError("面板的地址要是 {模块: 参数} 的形式")
    present = set(layout_modules(layout))
    out = {}
    for k, v in value.items():
        if k not in present or v is None or v == "":
            continue
        if not isinstance(v, str) or len(v) > ARG_MAX or CONTROL.search(v):
            raise WorkspaceError(f"面板 {k} 的地址不对（最多 {ARG_MAX} 个字，不能有控制字符）")
        out[k] = v
    return out


def clean_settings(value: Any) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise WorkspaceError("工作区的设置要是 {设置项: 值} 的形式")
    out = {}
    for k, v in value.items():
        if k not in SETTINGS:
            raise WorkspaceError(f"「{k}」不能在工作区里单独设置（只能全局设置，或者没有这一项）")
        if v not in SETTINGS[k]:
            raise WorkspaceError(f"「{k}」只能是 {' / '.join(SETTINGS[k])}")
        out[k] = v
    return out


# ------------------------------------------------------------------ 存取 ----

class WorkspaceStore:
    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / FILE_NAME
        self._lock = threading.RLock()
        self.notice = ""                    # 读文件时出过的事，列表里给页面看
        self._readonly = False              # 文件在但读不了（权限）：不能存，免得盖掉
        self._items: list[dict] = self._load()

    # -- 读 --
    def list(self) -> list[dict]:
        with self._lock:
            return [dict(w) for w in self._items]

    def get(self, wid: str) -> dict:
        with self._lock:
            return dict(self._find(wid))

    # -- 写 --
    def create(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise WorkspaceError("请求的格式不对")
        layout = clean_layout(body.get("layout"))
        item = {
            "id": self._new_id(), "name": clean_name(body.get("name")), "layout": layout,
            "args": clean_args(body.get("args"), layout), "settings": clean_settings(body.get("settings")),
            "rev": 1,
        }
        with self._lock:
            if len(self._items) >= MAX_WORKSPACES:
                raise WorkspaceError(f"最多存 {MAX_WORKSPACES} 个工作区，先删掉不用的")
            now = _now()
            item["created_at"] = item["updated_at"] = now
            self._items.append(item)
            self._save()
            return dict(item)

    def update(self, wid: str, body: Any) -> dict:
        if not isinstance(body, dict):
            raise WorkspaceError("请求的格式不对")
        rev = body.get("rev")
        if not isinstance(rev, int) or isinstance(rev, bool):
            raise WorkspaceError("要带上读到的版本号 rev")
        with self._lock:
            item = self._find(wid)
            if rev != item["rev"]:
                raise Conflict(dict(item))
            new = dict(item)
            if "name" in body:
                new["name"] = clean_name(body["name"])
            if "layout" in body:
                new["layout"] = clean_layout(body["layout"])
            if "args" in body or "layout" in body:
                new["args"] = clean_args(body["args"] if "args" in body else item["args"], new["layout"])
            if "settings" in body:
                new["settings"] = clean_settings(body["settings"])
            new["rev"] = item["rev"] + 1
            new["updated_at"] = _now()
            self._items[self._items.index(item)] = new
            self._save()
            return dict(new)

    def duplicate(self, wid: str, body: Any) -> dict:
        """创建副本。名字不给就是"原名 副本"（重了加编号）；layout / args / settings 给了就用给的
        （页面上那个工作区有没保存的改动时，副本照眼前的样子来），没给的照存着的那份。"""
        body = body if isinstance(body, dict) else {}
        with self._lock:
            src = self._find(wid)
            name = body.get("name")
            if name is None:
                name = _copy_name(src["name"], {w["name"] for w in self._items})
            pick = {k: body[k] if k in body else src[k] for k in ("layout", "args", "settings")}
            return self.create({"name": name, **pick})

    def delete(self, wid: str) -> None:
        with self._lock:
            item = self._find(wid)
            self._items.remove(item)
            self._save()

    # -- 内部 --
    def _find(self, wid: str) -> dict:
        for w in self._items:
            if w["id"] == wid:
                return w
        raise NotFound(wid)

    def _new_id(self) -> str:
        taken = {w["id"] for w in self._items}
        while True:
            wid = "w_" + secrets.token_hex(6)
            if wid not in taken:
                return wid

    def _load(self) -> list[dict]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            self.notice = f"工作区文件读不出来（{exc.strerror or exc}），这次从空的开始；原来的文件没有动"
            log.warning("读不了 %s：%s", self.path, exc)
            self._readonly = True
            return []
        try:
            data = json.loads(raw)
            items = data["workspaces"]
            if not isinstance(items, list):
                raise TypeError("workspaces 不是列表")
        except (ValueError, KeyError, TypeError) as exc:
            backup = self._set_aside()
            self.notice = f"工作区文件坏了，原样另存为 {backup}，这里从空的开始"
            log.warning("工作区文件坏了（%s），另存为 %s", exc, backup)
            return []
        out, dropped = [], 0
        for w in items:
            try:
                layout = clean_layout(w["layout"])
                out.append({"id": str(w["id"]), "name": clean_name(w["name"]), "layout": layout,
                            "args": clean_args(w.get("args"), layout), "settings": clean_settings(w.get("settings")),
                            "rev": int(w.get("rev") or 1), "created_at": float(w.get("created_at") or 0),
                            "updated_at": float(w.get("updated_at") or 0)})
            except (WorkspaceError, KeyError, TypeError, ValueError):
                dropped += 1
        if dropped:
            self.notice = f"工作区文件里有 {dropped} 个工作区的格式不对，没有载入（文件本身没有改，下次保存时会去掉它们）"
        return out[:MAX_WORKSPACES]

    def _set_aside(self) -> str:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = self.path.with_name(f"{FILE_NAME}.broken-{stamp}")
        try:
            os.replace(self.path, backup)
        except OSError:
            log.exception("另存坏了的工作区文件失败")
            return "（另存失败，原文件还在）"
        return backup.name

    def _save(self) -> None:
        if self._readonly:
            raise WorkspaceError("工作区文件读不出来，这次不能保存（以免盖掉原来的文件）；看一下 data 文件夹的权限")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{FILE_NAME}.{os.getpid()}.{threading.get_ident()}.tmp")
        data = {"version": 1, "workspaces": self._items}
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            if tmp.exists():
                tmp.unlink()


def _copy_name(name: str, taken: set[str]) -> str:
    """「名字 副本」「名字 副本 2」……；太长时截短前面的名字，后缀留着。"""
    for n in range(1, 100):
        suffix = " 副本" if n == 1 else f" 副本 {n}"
        cand = name[:NAME_MAX - len(suffix)].rstrip() + suffix
        if cand not in taken:
            return cand
    return name[:NAME_MAX - 3].rstrip() + " 副本"


def _now() -> float:
    return round(time.time(), 3)
