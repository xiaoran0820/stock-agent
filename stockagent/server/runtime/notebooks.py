"""笔记本文件：标准的 .ipynb（nbformat 4.5），存在 <data_dir>/runtime/notebooks/<id>.ipynb。

名字记在 metadata.kanpan.name；版本号 = 文件内容的 SHA-256 前 16 位，保存时对不上就拒绝（别处改过）。
单个输出超过 2 MB 不保存，换成一行说明（做法取自 TalyxTerminal 的 modules/quant/backend/notebook_file.py，Apache-2.0）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from .process import RuntimeProblem

MAX_OUTPUT = 2 * 1024 * 1024            # 单个输出（JSON 编码后）超过这么大不保存
MAX_CELLS = 2000
MAX_SOURCE = 1_000_000                  # 一格源代码最多多少字
MAX_FILE = 64 * 1024 * 1024             # 整个笔记本最多多大
MAX_NAME = 60
TOO_BIG = "输出太大（超过 2 MB），没有保存；再跑一次这一格就能看到。"
ID_RE = re.compile(r"^[a-z0-9]{12}$")
CELL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
KERNELSPEC = {"name": "python3", "display_name": "Python 3", "language": "python"}


class Conflict(RuntimeProblem):
    """保存时版本号对不上：别处（别的窗口、助手）改过。"""


class NotFound(RuntimeProblem):
    pass


def _version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _text(source) -> str:
    if isinstance(source, list):
        return "".join(str(x) for x in source)
    return "" if source is None else str(source)


def _name(name) -> str:
    name = " ".join(str(name or "").split())
    if not name:
        raise RuntimeProblem("名字不能是空的")
    if len(name) > MAX_NAME:
        raise RuntimeProblem(f"名字最多 {MAX_NAME} 个字")
    return name


def new_cell(kind: str = "code", source: str = "", cell_id: str | None = None) -> dict:
    cell = {"cell_type": kind, "id": cell_id or secrets.token_hex(4), "metadata": {}, "source": source}
    if kind == "code":
        cell.update({"execution_count": None, "outputs": []})
    return cell


def _output_size(output) -> int:
    return len(json.dumps(output, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _clean_output(output) -> dict:
    """整理成 nbformat 4.5 认的样子：每种输出只留规范里有的字段（规范不许多余的字段，多了 Jupyter 打开时会报"格式不对"）。
    运行时的输出比文件里的多几样（报错的行号 line、整段文字 text），存的时候去掉。"""
    if not isinstance(output, dict) or output.get("output_type") not in ("stream", "display_data", "execute_result", "error"):
        return {"output_type": "stream", "name": "stderr", "text": "（这条输出的格式不认识，没有保存）\n"}
    if _output_size(output) > MAX_OUTPUT:
        return {"output_type": "stream", "name": "stderr", "text": TOO_BIG + "\n"}
    kind = output["output_type"]
    if kind == "stream":
        return {"output_type": "stream", "name": "stderr" if output.get("name") == "stderr" else "stdout",
                "text": _text(output.get("text"))}
    if kind == "error":
        return {"output_type": "error", "ename": str(output.get("ename") or ""), "evalue": str(output.get("evalue") or ""),
                "traceback": [str(x) for x in (output.get("traceback") or [])]}
    data = output.get("data") if isinstance(output.get("data"), dict) else {}
    out = {"output_type": kind,
           "data": {str(k): (_text(v) if str(k).startswith("text/") else v) for k, v in data.items()},
           "metadata": output.get("metadata") if isinstance(output.get("metadata"), dict) else {}}
    if kind == "execute_result":
        count = output.get("execution_count")
        out["execution_count"] = count if isinstance(count, int) and not isinstance(count, bool) else None
    return out


def normalize(nb, *, name: str | None = None) -> dict:
    """检查并整理成 nbformat 4.5：每格有 id、source 是一段文字、输出格式对、太大的输出换成说明。"""
    if not isinstance(nb, dict):
        raise RuntimeProblem("笔记本的格式不对")
    cells = nb.get("cells")
    if not isinstance(cells, list):
        raise RuntimeProblem("笔记本的格式不对：没有 cells")
    if len(cells) > MAX_CELLS:
        raise RuntimeProblem(f"格子太多：最多 {MAX_CELLS} 格")
    seen: set[str] = set()
    out_cells = []
    for cell in cells:
        if not isinstance(cell, dict):
            raise RuntimeProblem("笔记本的格式不对：格子不是对象")
        kind = cell.get("cell_type")
        if kind not in ("code", "markdown", "raw"):
            raise RuntimeProblem(f"不认识的格子类型：{str(kind)[:20]}")
        source = _text(cell.get("source"))
        if len(source) > MAX_SOURCE:
            raise RuntimeProblem("有一格太长了（最多 100 万字）")
        cid = cell.get("id")
        if not (isinstance(cid, str) and CELL_ID_RE.match(cid)) or cid in seen:
            cid = secrets.token_hex(4)
            while cid in seen:
                cid = secrets.token_hex(4)
        seen.add(cid)
        new = new_cell(kind, source, cid)
        new["metadata"] = cell.get("metadata") if isinstance(cell.get("metadata"), dict) else {}
        if kind == "code":
            count = cell.get("execution_count")
            new["execution_count"] = count if isinstance(count, int) and not isinstance(count, bool) else None
            new["outputs"] = [_clean_output(o) for o in (cell.get("outputs") or [])]
        elif isinstance(cell.get("attachments"), dict):
            new["attachments"] = cell["attachments"]
        out_cells.append(new)
    meta = nb.get("metadata") if isinstance(nb.get("metadata"), dict) else {}
    meta = dict(meta)
    kanpan = dict(meta.get("kanpan") or {}) if isinstance(meta.get("kanpan"), dict) else {}
    if name is not None:
        kanpan["name"] = _name(name)
    kanpan.setdefault("name", "未命名")
    meta["kanpan"] = kanpan
    meta.setdefault("kernelspec", dict(KERNELSPEC))
    meta.setdefault("language_info", {"name": "python"})
    return {"nbformat": 4, "nbformat_minor": 5, "metadata": meta, "cells": out_cells}


def dumps(nb: dict) -> bytes:
    return (json.dumps(nb, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


class Notebooks:
    def __init__(self, root: Path) -> None:
        self.dir = Path(root) / "notebooks"
        self._lock = threading.RLock()

    def _path(self, nb_id: str) -> Path:
        if not (isinstance(nb_id, str) and ID_RE.match(nb_id)):
            raise NotFound("没有这个笔记本")
        return self.dir / f"{nb_id}.ipynb"

    def _write(self, path: Path, data: bytes) -> None:
        if len(data) > MAX_FILE:
            raise RuntimeProblem(f"笔记本太大：最多 {MAX_FILE // 2 ** 20} MB（大的输出清掉再存）")
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.stem}-{os.getpid()}-{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def list(self) -> list[dict]:
        out = []
        if not self.dir.is_dir():
            return out
        for path in self.dir.glob("*.ipynb"):
            if not ID_RE.match(path.stem):
                continue
            try:
                data = path.read_bytes()
                nb = json.loads(data)
                name = ((nb.get("metadata") or {}).get("kanpan") or {}).get("name") or path.stem
                cells = len(nb.get("cells") or [])
            except (OSError, ValueError, AttributeError):
                name, cells = f"{path.stem}（文件坏了）", 0
                data = b""
            stat = path.stat()
            out.append({"id": path.stem, "name": str(name), "cells": cells, "size": stat.st_size,
                        "updated": stat.st_mtime})
        out.sort(key=lambda x: x["updated"], reverse=True)
        return out

    def read(self, nb_id: str) -> tuple[dict, str]:
        path = self._path(nb_id)
        with self._lock:
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                raise NotFound("没有这个笔记本") from None
        try:
            nb = json.loads(data)
        except ValueError:
            raise RuntimeProblem("笔记本文件坏了（不是 JSON）") from None
        return normalize(nb), _version(data)

    def create(self, name: str, nb: dict | None = None) -> tuple[str, dict, str]:
        body = normalize(nb if nb is not None else {"cells": [new_cell()]}, name=name)
        with self._lock:
            nb_id = secrets.token_hex(6)
            while self._path(nb_id).exists():
                nb_id = secrets.token_hex(6)
            data = dumps(body)
            self._write(self._path(nb_id), data)
        return nb_id, body, _version(data)

    def save(self, nb_id: str, nb: dict, version: str | None) -> tuple[dict, str]:
        """存。version 是读到时的版本号；对不上抛 Conflict。不给 version 就直接覆盖（只给本机的调用方用）。"""
        path = self._path(nb_id)
        with self._lock:
            try:
                current = path.read_bytes()
            except FileNotFoundError:
                raise NotFound("没有这个笔记本") from None
            if version is not None and version != _version(current):
                raise Conflict("这个笔记本在别处改过了（别的窗口或助手）。重新打开看最新的，或者另存一份。")
            try:
                name = ((json.loads(current).get("metadata") or {}).get("kanpan") or {}).get("name")
            except (ValueError, AttributeError):
                name = None
            body = normalize(nb)
            if name and not ((nb.get("metadata") or {}).get("kanpan") or {}).get("name"):
                body["metadata"]["kanpan"]["name"] = name
            data = dumps(body)
            self._write(path, data)
        return body, _version(data)

    def update(self, nb_id: str, change) -> tuple[dict, str]:
        """读、改（change(nb) 原地改）、存，中间不让别人插进来。给助手的工具用。"""
        with self._lock:
            nb, version = self.read(nb_id)
            change(nb)
            return self.save(nb_id, nb, version)

    def rename(self, nb_id: str, name: str) -> tuple[dict, str]:
        def change(nb):
            nb["metadata"]["kanpan"]["name"] = _name(name)
        return self.update(nb_id, change)

    def delete(self, nb_id: str) -> None:
        path = self._path(nb_id)
        with self._lock:
            try:
                path.unlink()
            except FileNotFoundError:
                raise NotFound("没有这个笔记本") from None

    def touch(self) -> float:
        return time.time()
