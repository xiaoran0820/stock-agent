"""导出到 Colab、导回结果（方案 8.9；接口和用法见 docs/tx-runtime-notes.md 9.1）。

普通的 Colab 没有公开的接口让别的程序替用户启动运行（方案 8.9），所以是：导出一个自带一切的 .ipynb →
用户在 Colab 里打开（官方 FAQ："Choose 'Upload notebook' from the File menu"）、从上到下跑 →
最后一格把结果打成压缩包、浏览器下载 → 在 QPan金融终端里导回。Colab 那边用到的接口和依据写在 colab_helper.py 开头。

两种任务：
- 训练任务（`export_job`，给 tx-quant 这类模块用）：源码（一个文件一格，看得到原文）、入口函数、参数、数据
  （小的打进笔记本，大的另给一个压缩包、笔记本里有一格上传）；长任务用 progress.step 分段存进度，断了重跑接着用。
- 笔记本（`export_notebook`，运行环境页的「导出到 Colab」）：格子原样带过去，前面加辅助代码和数据，
  最后一格把格子在工作目录里新写的文件打包。

不变量：
- 导出的东西里没有任何密钥：只放调用方明确给的源码、参数、数据和 colab_helper.py；不读环境变量、不读设置。
  另外再查一遍：QPan金融终端自己存的密钥（数据目录里 JSON 设置文件中名字像 key / token / secret / password / webhook 的值）
  出现在要导出的内容里就拒绝导出（多半是用户把密钥写进了格子）；像密钥的写法（sk-… 这类）出现就提醒。
- 导回时核对：任务号是这里导出过的；代码、参数、数据的指纹和导出时一样（Colab 上跑的时候现算的）；压缩包里每个文件的
  SHA-256 和清单一样、没有清单以外的文件、路径不跳出目录。对不上就拒收，并说明是哪一样。
- 导回的结果当不可信的数据：结果的 JSON 用 json 读；文件原样存下交给调用方，调用方按 JSON / CSV / npz（allow_pickle=False）
  这类格式读，不 pickle.load。
- **没有在真的 Colab 上跑过**：测试在本机另起一个干净的进程，把导出的笔记本一格一格跑（google.colab 和 IPython 的
  post_run_cell 用替身），再导回核对。
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import colab_helper as helper
from .notebooks import NotFound, dumps
from .process import RuntimeProblem

EMBED_MAX = 2 * 1024 * 1024          # 单个数据文件不超过这么大，直接打进笔记本
EMBED_TOTAL = 8 * 1024 * 1024        # 打进笔记本的数据合计不超过这么大，再多的另给压缩包
DATA_MAX = 1024 ** 3                 # 数据合计最多 1 GB（浏览器上传到 Colab，再大就太慢了）
DATA_SLOW = 100 * 1024 * 1024        # 超过这么大提醒上传会慢
CODE_MAX = 8 * 1024 * 1024           # 源码合计
CODE_FILES_MAX = 400
RESULT_ZIP_MAX = 600 * 1024 * 1024   # 导回的压缩包
RESULT_TOTAL_MAX = helper.RESULT_MAX
RESULT_FILES_MAX = 5000
RESULT_JSON_MAX = 64 * 1024 * 1024
LIST_FILES_MAX = 500                 # 页面上列出来可选的数据文件最多几个
KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
JOB_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}-\d{8}-[0-9a-f]{6}$")
ENTRY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
SECRET_NAME_RE = re.compile(r"(key|token|secret|passw|webhook|cookie|credential|auth)", re.I)
USES_Q_RE = re.compile(r"(?<![\w.])q\.\w|research\.qapi|\bqapi\b")
KEYLIKE = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "sk-…"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA…"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "gh…_…"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "xox…-…"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "AIza…"),
    (re.compile(r"""(?i)\b(api[_-]?key|secret|token|password|passwd)\b\s*[=:]\s*["'][^"'\s]{8,}["']"""), "key = \"…\""),
]
NOT_ON_REAL_COLAB = "这是按 Colab 的官方说明做的，还没有在真的 Colab 上跑过；第一次跑请留意每一格的输出。"
DEFAULT_IMPORT_HINT = "在 QPan金融终端的「运行环境 → 笔记本」里点「导回 Colab 的结果」，选这个压缩包。"


@dataclass
class Job:
    """一个训练任务。entry 是 "模块:函数"，函数签名 entry(params, data_dir, out_dir, progress) -> 能存成 JSON 的结果。"""
    kind: str                                   # 谁的任务（导回时按它找处理函数），如 "rl_tune"
    title: str                                  # 人读的名字
    code: dict                                  # {相对路径: 源码}，collect_sources() 能帮着收
    entry: str
    params: dict = field(default_factory=dict)
    data: dict = field(default_factory=dict)    # {文件名（可以带子目录）: bytes}
    describe: list = field(default_factory=list)  # 给人看的"这次带上去的东西"（哪些股票、哪段时间）
    meta: dict = field(default_factory=dict)    # 调用方自己的记录，导回时原样还给它
    import_hint: str = ""                       # 结果去哪里导回（默认是运行环境页）


@dataclass
class Imported:
    """导回的结果（交给 on_import 登记的处理函数）。files 里的文件当不可信的数据读。"""
    job_id: str
    kind: str
    title: str
    meta: dict
    result: object                              # 入口函数的返回值（JSON）
    files: dict                                 # {相对路径: Path}
    info: dict                                  # 结果清单（在哪儿跑的、用时、Python 版本……）
    exported_by: dict | None = None             # 导出时是哪个程序（stockagent/program.py；只存在本机的导出记录里，
                                                # 不进笔记本；这个字段加上以前导出的是 None）


def helper_source() -> str:
    try:
        return Path(helper.__file__).read_text(encoding="utf-8")
    except (OSError, TypeError):
        raise RuntimeProblem("安装包里没带 colab_helper.py 的源码，导出不了：从源码运行的 QPan金融终端可以导出。") from None


def _literal(text: str) -> str:
    """写成 Python 的字符串：能用 r'''…''' 就用（原文看得清），放不进去时用转义的写法。
    前面都加一个换行（源码从第二行开始写，write_source 会去掉它）。"""
    body = "\n" + text
    if "'''" not in body and not body.endswith(("\\", "'")):
        lit = "r'''" + body + "'''"
        try:
            if ast.literal_eval(lit) == body:
                return lit
        except (SyntaxError, ValueError):
            pass
    lit = json.dumps(body, ensure_ascii=False)
    if ast.literal_eval(lit) != body:                 # 不会发生；真发生了宁可不导出
        raise RuntimeProblem("有一段文字写不进笔记本")
    return lit


def _md(cid: str, text: str) -> dict:
    return {"cell_type": "markdown", "id": cid, "metadata": {}, "source": text}


def _code(cid: str, text: str) -> dict:
    return {"cell_type": "code", "id": cid, "metadata": {}, "execution_count": None, "outputs": [], "source": text}


def _short(h: str) -> str:
    return h[:12]


def _now_tag() -> str:
    return time.strftime("%Y%m%d")


def _walk_secrets(obj, found: set, hint: bool = False, depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            _walk_secrets(v, found, hint or bool(SECRET_NAME_RE.search(str(k))), depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _walk_secrets(v, found, hint, depth + 1)
    elif isinstance(obj, str) and hint and _secretish(obj.strip()):
        _add_secret(obj.strip(), found)


def _add_secret(value: str, found: set) -> None:
    """记下一个密钥。webhook 这类网址里真正要紧的是最后一段路径和查询参数里的令牌：只抄了那一段也要认得出，所以另记一份。"""
    found.add(value)
    if not value.lower().startswith(("http://", "https://")):
        return
    try:
        parts = urlsplit(value)
    except ValueError:
        return
    pieces = [parts.path.rstrip("/").rsplit("/", 1)[-1]] + [v for _, v in parse_qsl(parts.query)]
    found.update(p for p in pieces if _secretish(p))


def _db_secrets(path: Path, found: set) -> None:
    """数据目录里的 SQLite 库：名叫 secrets 的列（存的是 JSON）里的值都当密钥。助手模块的通知渠道这样存（agent.db 的
    notify_channels 表：Telegram 机器人令牌、PushPlus token、飞书和 Discord 的 webhook、飞书签名密钥，tx-agent 12-09 说的）；
    别的列（地址、chat_id、用量价格这些）不看。只读打开，锁着、坏了、不是库就跳过。"""
    try:
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    except (sqlite3.Error, ValueError, OSError):
        return
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
        for table in tables[:200]:
            quoted = '"' + str(table).replace('"', '""') + '"'
            if "secrets" not in {r[1] for r in con.execute(f"PRAGMA table_info({quoted})").fetchall()}:
                continue
            for (raw,) in con.execute(f"SELECT secrets FROM {quoted} LIMIT 2000").fetchall():
                try:
                    _walk_secrets(json.loads(raw) if isinstance(raw, (str, bytes)) else raw, found, hint=True)
                except (ValueError, TypeError):
                    continue
    except sqlite3.Error:
        pass
    finally:
        con.close()


def _secretish(value: str) -> bool:
    """像密钥的值：12 个字以上、没有空白、至少两类字符（小写、大写、数字、符号）。"password" 这种设置值不算。"""
    if len(value) < 12 or any(c.isspace() for c in value):
        return False
    kinds = sum(1 for test in (str.islower, str.isupper, str.isdigit) if any(test(c) for c in value))
    kinds += any(not c.isalnum() for c in value)
    return kinds >= 2


def keylike(text: str) -> list[str]:
    return [label for rx, label in KEYLIKE if rx.search(text)]


def _module_file(root: Path, module: str) -> Path | None:
    base = root.joinpath(*module.split("."))
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    return None


def collect_sources(modules: list[str], *, root: Path | None = None) -> tuple[dict, list[str]]:
    """把这几个 stockagent 模块，连同它们（直接、间接）import 的 stockagent 模块的源码收齐（含各级 __init__.py），
    给 Job.code 用。返回 ({相对路径: 源码}, [用到的第三方包的顶层名字])。
    只认 import 语句（函数里的也算）；动态 import 的模块、代码要读的数据文件（.json 这类）自己加进去。
    要读得到 .py 源码：安装包版里没有，只能从源码运行时用。"""
    if root is None:
        import stockagent
        root = Path(stockagent.__file__).resolve().parent.parent
    stdlib = set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}
    found: dict[str, str] = {}
    third: set[str] = set()
    queue = list(modules)
    while queue:
        module = queue.pop()
        path = _module_file(root, module)
        if path is None:
            raise RuntimeProblem(f"找不到模块 {module} 的源码")
        rel = path.relative_to(root).as_posix()
        if rel in found:
            continue
        text = path.read_text(encoding="utf-8")
        found[rel] = text
        parts = module.split(".")
        queue.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        for node in ast.walk(ast.parse(text)):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    pkg = package.split(".")
                    base_parts = pkg[:len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                    base = ".".join(base_parts + ([node.module] if node.module else []))
                else:
                    base = node.module or ""
                names = [base] + [f"{base}.{a.name}" for a in node.names if a.name != "*"]
            for name in names:
                top = name.split(".")[0]
                if not top:
                    continue
                if top == parts[0]:
                    if _module_file(root, name) is not None:
                        queue.append(name)
                elif top not in stdlib:
                    third.add(top)
        if len(found) > CODE_FILES_MAX or sum(len(t) for t in found.values()) > CODE_MAX:
            raise RuntimeProblem("要带上的源码太多了：入口换成小一点的模块")
    return found, sorted(third)


class Colab:
    """导出、导回、记录。导出的东西放在 <数据目录>/runtime/colab/<任务号>/。"""

    def __init__(self, root: Path, *, files_dir: Path, settings_dir: Path) -> None:
        self.root = Path(root)
        self.files_dir = Path(files_dir)            # 笔记本的工作目录（选数据文件、放导回的文件）
        self.settings_dir = Path(settings_dir)      # 数据目录：查 QPan金融终端自己存的密钥
        self._lock = threading.RLock()
        self._handlers: dict[str, object] = {}

    # ------------------------------------------------------------ 查密钥 ----

    def known_secrets(self) -> set[str]:
        """QPan金融终端自己存的密钥：数据目录里（和下一层目录里）JSON 设置文件中名字像密钥的值，加上数据目录里 SQLite 库的
        secrets 列（`_db_secrets`）。不含运行环境自己的目录（那里是用户的笔记本和数据）。只拿来比对，不打印、不记录。"""
        found: set[str] = set()
        paths = list(self.settings_dir.glob("*.json")) + [
            p for p in self.settings_dir.glob("*/*.json") if p.parent.name != "runtime"]
        for path in sorted(paths)[:400]:
            try:
                if path.stat().st_size > 1_000_000:
                    continue
                _walk_secrets(json.loads(path.read_text(encoding="utf-8")), found)
            except (OSError, ValueError, UnicodeDecodeError):
                continue
        for path in sorted(self.settings_dir.glob("*.db"))[:20]:
            _db_secrets(path, found)
        return found

    def _refuse_secrets(self, parts: list[tuple[str, bytes]]) -> None:
        known = [s.encode("utf-8") for s in self.known_secrets()]
        if not known:
            return
        for label, blob in parts:
            if any(s in blob for s in known):
                raise RuntimeProblem(f"{label}里有你存在 QPan金融终端里的密钥（AI 接口、数据源、通知渠道这类设置里的）。"
                                     "导出的笔记本不能带密钥：先把它删掉再导出。")

    # -------------------------------------------------------------- 导出 ----

    def _new_id(self, kind: str) -> str:
        while True:
            job_id = f"{kind}-{_now_tag()}-{secrets.token_hex(3)}"
            if not (self.root / job_id).exists():
                return job_id

    def _data_plan(self, data: dict) -> tuple[list[dict], dict, list[str]]:
        """数据文件：哪些打进笔记本、哪些另给压缩包。返回（清单, {名字: bytes}, 提醒）。"""
        entries, blobs, notes = [], {}, []
        total = embedded = 0
        for name in sorted(data):
            try:
                helper.check_relpath(name, "数据文件的名字")
            except ValueError as exc:
                raise RuntimeProblem(str(exc)) from None
            blob = data[name]
            if not isinstance(blob, (bytes, bytearray)):
                raise RuntimeProblem(f"数据文件「{name}」要给 bytes")
            blob = bytes(blob)
            total += len(blob)
            mode = "upload"
            if len(blob) <= EMBED_MAX and embedded + len(blob) <= EMBED_TOTAL:
                mode, embedded = "embed", embedded + len(blob)
            entries.append({"name": name, "sha256": helper.sha256(blob), "size": len(blob), "mode": mode})
            blobs[name] = blob
        if total > DATA_MAX:
            raise RuntimeProblem(f"数据合计 {helper.fmt_size(total)}，超过 {helper.fmt_size(DATA_MAX)}：少带一些")
        uploads = sum(e["size"] for e in entries if e["mode"] == "upload")
        if uploads > DATA_SLOW:
            notes.append(f"要在 Colab 里上传的数据有 {helper.fmt_size(uploads)}，经浏览器上传会比较慢。")
        return entries, blobs, notes

    @staticmethod
    def _archive(entries: list[dict], blobs: dict) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for e in entries:
                if e["mode"] == "upload":
                    info = zipfile.ZipInfo(e["name"], date_time=(1980, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    zf.writestr(info, blobs[e["name"]])
        return buf.getvalue()

    def _setup_cell(self, manifest: dict, extra: str = "") -> str:
        return (f"{helper.OWN_MARK} 辅助代码（只用标准库，全文就在这一格）：放源码和数据、核对指纹、分段存进度、打包结果。"
                "不带任何密钥。\n" + helper_source().rstrip("\n") + "\n\n\n"
                "MANIFEST = json.loads(" + _literal(json.dumps(manifest, ensure_ascii=False, indent=1)) + ")\n"
                "QPAN = QPan(MANIFEST)\n" + extra)

    def _data_cells(self, entries: list[dict], blobs: dict, archive: dict | None) -> list[dict]:
        cells = []
        for i, e in enumerate(x for x in entries if x["mode"] == "embed"):
            cells.append(_code(f"kanpan-data-{i + 1}", (
                f"{helper.OWN_MARK} 数据：{e['name']}（{helper.fmt_size(e['size'])}，压缩后打进这一格）\n"
                f"QPAN.put_data({json.dumps(e['name'], ensure_ascii=False)}, \"\"\"\n"
                f"{helper.pack_blob(blobs[e['name']])}\n\"\"\")\n")))
        if archive:
            cells.append(_code("kanpan-upload", (
                f"{helper.OWN_MARK} 上传数据：选导出时和笔记本一起下载的「{archive['name']}」（{helper.fmt_size(archive['size'])}）。\n"
                f"# 已经传过、核对无误的，再跑这一格不会再问。\n"
                "QPAN.upload_data()\n")))
        return cells

    def _write_export(self, job_id: str, record: dict, nb: dict, archive_bytes: bytes | None) -> dict:
        folder = self.root / job_id
        tmp = self.root / f".{job_id}.tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        files = []
        ipynb = dumps(nb)
        (tmp / f"{job_id}.ipynb").write_bytes(ipynb)
        files.append({"name": f"{job_id}.ipynb", "size": len(ipynb), "what": "笔记本"})
        if archive_bytes is not None:
            (tmp / f"{job_id}-data.zip").write_bytes(archive_bytes)
            files.append({"name": f"{job_id}-data.zip", "size": len(archive_bytes), "what": "数据压缩包"})
        record["files"] = files
        (tmp / "export.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.rename(folder)
        return self._view(record, None)

    def export_job(self, job: Job) -> dict:
        """导出一个训练任务。返回 {job_id, kind, title, created, files: [{name, size, what}], describe, warnings,
        fingerprints}；文件用 file(job_id, name) 取。"""
        if not KIND_RE.match(str(job.kind or "")) or job.kind == "notebook":
            raise RuntimeProblem("任务的种类（kind）要是小写字母、数字、下划线，不能叫 notebook")
        title = " ".join(str(job.title or "").split())[:120]
        if not title:
            raise RuntimeProblem("任务要有名字")
        if not ENTRY_RE.match(str(job.entry or "")):
            raise RuntimeProblem("入口要写成 \"模块:函数\"")
        if not isinstance(job.code, dict) or not job.code:
            raise RuntimeProblem("要带上源码")
        code = {}
        for path, text in job.code.items():
            try:
                helper.check_relpath(path, "源码的路径")
            except ValueError as exc:
                raise RuntimeProblem(str(exc)) from None
            if not isinstance(text, str):
                raise RuntimeProblem(f"源码「{path}」要给文字")
            code[path] = text
        if len(code) > CODE_FILES_MAX or sum(len(t) for t in code.values()) > CODE_MAX:
            raise RuntimeProblem("要带上的源码太多了")
        module = job.entry.split(":")[0]
        mod_path = module.replace(".", "/")
        if f"{mod_path}.py" not in code and f"{mod_path}/__init__.py" not in code:
            raise RuntimeProblem(f"入口模块 {module} 的源码没有带上")
        try:
            params = json.loads(json.dumps(job.params))
        except (TypeError, ValueError):
            raise RuntimeProblem("参数要能存成 JSON（数字、文字、列表、字典）") from None
        entries, blobs, notes = self._data_plan(job.data or {})
        describe = [str(x)[:300] for x in (job.describe or [])][:30]
        self._refuse_secrets([("源码", "\n".join(code.values()).encode("utf-8")),
                              ("参数", json.dumps(params, ensure_ascii=False).encode("utf-8")),
                              ("任务的说明", "\n".join([title, *describe]).encode("utf-8"))]
                             + [(f"数据文件「{n}」", b) for n, b in blobs.items()])
        warnings = list(notes)
        for path, text in code.items():
            for label in keylike(text):
                warnings.append(f"源码 {path} 里像是写着一个密钥（{label}）：导出的笔记本会带上它。")
        for label in keylike(json.dumps(params, ensure_ascii=False)):
            warnings.append(f"参数里像是写着一个密钥（{label}）：导出的笔记本会带上它。")

        with self._lock:
            job_id = self._new_id(job.kind)
            archive_bytes = self._archive(entries, blobs) if any(e["mode"] == "upload" for e in entries) else None
            archive = ({"name": f"{job_id}-data.zip", "sha256": helper.sha256(archive_bytes), "size": len(archive_bytes)}
                       if archive_bytes is not None else None)
            manifest = {
                "format": helper.FORMAT, "job_id": job_id, "kind": "job", "title": title, "created": helper.now_iso(),
                "made_by": _made_by(), "entry": job.entry,
                "code": [{"path": p, "sha256": helper.sha256(helper.norm_source(t)), "size": len(t.encode("utf-8"))}
                         for p, t in sorted(code.items())],
                "code_sha": helper.code_fingerprint(code, job.entry),
                "params_sha": helper.params_fingerprint(params),
                "data": entries, "data_sha": helper.data_fingerprint({e["name"]: e["sha256"] for e in entries}),
                "data_archive": archive, "import_hint": job.import_hint or DEFAULT_IMPORT_HINT,
            }
            cells = [_md("kanpan-readme", self._readme_job(manifest, code, params, entries, describe)),
                     _code("kanpan-setup", self._setup_cell(manifest))]
            for i, (path, text) in enumerate(sorted(code.items())):
                cells.append(_code(f"kanpan-src-{i + 1}", (
                    f"{helper.OWN_MARK} 源码 {i + 1}/{len(code)}：{path}\n"
                    f"QPAN.write_source({json.dumps(path, ensure_ascii=False)}, {_literal(text)})\n")))
            cells.append(_code("kanpan-params", (
                f"{helper.OWN_MARK} 参数（在这里改了，结果就导不回 QPan金融终端）\n"
                f"QPAN.set_params({_literal(json.dumps(params, ensure_ascii=False, indent=1))})\n")))
            cells += self._data_cells(entries, blobs, archive)
            cells.append(_code("kanpan-drive", (
                f"{helper.OWN_MARK} （可选）把分段进度存到谷歌云端硬盘：运行时被回收以后，重跑也能从断的地方接上。\n"
                "# 要用的话把下一行改成 True 再跑这一格（会弹出授权）。不用的话进度存在 /content 下，同一个运行时里重跑能接上。\n"
                "USE_DRIVE = False\n"
                "if USE_DRIVE:\n"
                "    QPAN.use_drive()\n")))
            cells.append(_code("kanpan-run", (
                f"{helper.OWN_MARK} 开始跑。中途断了（报错、断开），从上到下重跑一遍就从断的地方接着跑。\n"
                "QPAN.run()\n")))
            cells.append(_code("kanpan-pack", (
                f"{helper.OWN_MARK} 打包结果并下载：{manifest['import_hint']}\n"
                "QPAN.pack()\n")))
            nb = _notebook(title, cells, job_id)
            ipynb = dumps(nb)
            self._refuse_secrets([("导出的笔记本", ipynb)])
            record = {"job_id": job_id, "kind": job.kind, "title": title, "created": manifest["created"],
                      "manifest": manifest, "describe": describe, "warnings": warnings, "meta": job.meta or {},
                      "program": _program()}
            return self._write_export(job_id, record, nb, archive_bytes)

    def _readme_job(self, m: dict, code: dict, params: dict, entries: list[dict], describe: list[str]) -> str:
        lines = [f"# {m['title']}", "",
                 f"{m['made_by']} 在 {_when(m['created'])} 导出的训练任务，任务号 `{m['job_id']}`。", "",
                 "**怎么跑**", "",
                 "1. 在 Colab（colab.research.google.com）里打开这个文件：File 菜单里选 Upload notebook。",
                 "2. 从上到下一格一格跑。" + (f"跑到「上传数据」那一格会弹出选文件的框，选和笔记本一起下载的 "
                                             f"`{m['data_archive']['name']}`。" if m["data_archive"] else ""),
                 f"3. 最后一格把结果打成 `{m['job_id']}-result.zip` 并下载。{m['import_hint']}",
                 "4. 中途断了（报错、断开），从上到下重跑：分段存下的进度会接着用。想在运行时被回收以后也能接上，"
                 "跑「云端硬盘」那一格。", "",
                 "**带上来的东西**（没有任何密钥）", ""]
        lines.append(f"- 源码 {len(code)} 个文件：" + "、".join(f"`{p}`" for p in sorted(code)[:12])
                     + ("……" if len(code) > 12 else ""))
        lines.append(f"- 参数：{len(params)} 项" if params else "- 参数：没有")
        if entries:
            emb = [e for e in entries if e["mode"] == "embed"]
            up = [e for e in entries if e["mode"] == "upload"]
            if emb:
                lines.append(f"- 数据（打进笔记本）：" + "、".join(f"`{e['name']}`（{helper.fmt_size(e['size'])}）" for e in emb))
            if up:
                lines.append(f"- 数据（另给的压缩包）：" + "、".join(f"`{e['name']}`（{helper.fmt_size(e['size'])}）" for e in up))
        lines += [f"- {d}" for d in describe]
        lines += ["", f"指纹：代码 `{_short(m['code_sha'])}`、参数 `{_short(m['params_sha'])}`、数据 `{_short(m['data_sha'])}`。"
                  "导回时会核对；在这里改了源码、参数或数据，结果就导不回 QPan金融终端。", "",
                  f"> {NOT_ON_REAL_COLAB}"]
        return "\n".join(lines)

    # ---- 笔记本 ----

    def notebook_files(self) -> list[dict]:
        """笔记本工作目录里可以带上的文件（给页面列出来选）。"""
        out: list[dict] = []
        base = self.files_dir
        if not base.is_dir():
            return out
        for folder, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in helper.SKIP_DIRS)
            for name in sorted(names):
                path = Path(folder) / name
                rel = path.relative_to(base).as_posix()
                if name.startswith(".") or path.is_symlink() or not path.is_file():
                    continue
                try:
                    helper.check_relpath(rel)
                except ValueError:
                    continue
                size = path.stat().st_size
                out.append({"name": rel, "size": size, "embed": size <= EMBED_MAX})
                if len(out) >= LIST_FILES_MAX:
                    return out
        return out

    def _read_files(self, names: list[str]) -> dict:
        data = {}
        base = self.files_dir.resolve()
        for name in names:
            try:
                helper.check_relpath(name, "数据文件的名字")
            except ValueError as exc:
                raise RuntimeProblem(str(exc)) from None
            path = base / name
            try:
                path.resolve().relative_to(base)
                inside = not path.is_symlink() and path.is_file()
            except (ValueError, OSError):
                inside = False
            if not inside:
                raise RuntimeProblem(f"工作目录里没有「{name}」这个文件")
            data[name] = path.read_bytes()
        return data

    @staticmethod
    def _code_cells(nb: dict) -> list[dict]:
        return [c for c in nb.get("cells", []) if c.get("cell_type") == "code" and str(c.get("source") or "").strip()]

    def plan_notebook(self, nb: dict) -> dict:
        """导出前给页面看：带上去的格子、q 能不能用、像密钥的写法、可以选的数据文件。"""
        cells = self._code_cells(nb)
        warnings = []
        for i, c in enumerate(cells):
            for label in keylike(str(c["source"])):
                warnings.append(f"第 {i + 1} 格代码里像是写着一个密钥（{label}）：导出的笔记本会带上它。")
        return {"code_cells": len(cells), "text_cells": sum(1 for c in nb.get("cells", []) if c.get("cell_type") == "markdown"),
                "uses_q": any(USES_Q_RE.search(str(c["source"])) for c in cells), "warnings": warnings,
                "files": self.notebook_files(), "embed_max": EMBED_MAX, "data_max": DATA_MAX,
                "not_on_real_colab": NOT_ON_REAL_COLAB}

    def export_notebook(self, nb_id: str, nb: dict, name: str, files: list[str]) -> dict:
        """把运行环境里的一个笔记本导出成 Colab 上能跑的样子。files 是工作目录里要一起带上的文件（相对路径）。"""
        plan = self.plan_notebook(nb)
        cells_src = [str(c["source"]) for c in self._code_cells(nb)]
        if not cells_src:
            raise RuntimeProblem("这个笔记本里还没有代码")
        entries, blobs, notes = self._data_plan(self._read_files(list(dict.fromkeys(files or []))))
        self._refuse_secrets([("笔记本的格子", "\n".join(str(c.get("source") or "") for c in nb.get("cells", [])).encode("utf-8"))]
                             + [(f"数据文件「{n}」", b) for n, b in blobs.items()])
        hashes = [helper.sha256(helper.norm_cell(s)) for s in cells_src]
        title = f"{name}（QPan金融终端的笔记本）"
        with self._lock:
            job_id = self._new_id("notebook")
            archive_bytes = self._archive(entries, blobs) if any(e["mode"] == "upload" for e in entries) else None
            archive = ({"name": f"{job_id}-data.zip", "sha256": helper.sha256(archive_bytes), "size": len(archive_bytes)}
                       if archive_bytes is not None else None)
            manifest = {
                "format": helper.FORMAT, "job_id": job_id, "kind": "notebook", "title": title, "created": helper.now_iso(),
                "made_by": _made_by(),
                "cells": [{"n": i + 1, "sha256": h, "head": _head(s)} for i, (h, s) in enumerate(zip(hashes, cells_src))],
                "code_sha": helper.cells_fingerprint(hashes), "params_sha": helper.params_fingerprint({}),
                "data": entries, "data_sha": helper.data_fingerprint({e["name"]: e["sha256"] for e in entries}),
                "data_archive": archive, "import_hint": DEFAULT_IMPORT_HINT,
            }
            extra = ""                       # chart() 在辅助代码里（改用 matplotlib 画）
            if plan["uses_q"]:
                extra += ("q = MissingQ(\"q 是 QPan金融终端里的研究接口，读的是你电脑上的数据仓；Colab 上没有。"
                          "要在 Colab 上训练研究模块的模型，从研究页导出。\")\n")
            cells = [_md("kanpan-readme", self._readme_notebook(manifest, name, plan, entries)),
                     _code("kanpan-setup", self._setup_cell(manifest, extra))]
            cells += self._data_cells(entries, blobs, archive)
            seen_ids = {c["id"] for c in cells}
            for cell in nb.get("cells", []):
                kind = cell.get("cell_type")
                cid = cell.get("id") if cell.get("id") not in seen_ids else secrets.token_hex(4)
                seen_ids.add(cid)
                if kind == "code":
                    cells.append(_code(cid, str(cell.get("source") or "")))
                elif kind in ("markdown", "raw"):
                    cells.append({"cell_type": kind, "id": cid, "metadata": {}, "source": str(cell.get("source") or "")})
            cells.append(_code("kanpan-pack", (
                f"{helper.OWN_MARK} 打包：把格子在工作目录里新写、改过的文件打成压缩包并下载。{DEFAULT_IMPORT_HINT}\n"
                "QPAN.pack()\n")))
            out_nb = _notebook(title, cells, job_id)
            ipynb = dumps(out_nb)
            self._refuse_secrets([("导出的笔记本", ipynb)])
            warnings = list(notes) + plan["warnings"]
            if plan["uses_q"]:
                warnings.append("这个笔记本用到了 q（QPan金融终端的研究接口）：它读的是这台电脑上的数据仓，Colab 上没有，"
                                "用到 q 的格子在 Colab 上会报错。")
            describe = [f"{len(cells_src)} 格代码、{plan['text_cells']} 格文字（原样带上，输出清掉）",
                        "QPan金融终端的辅助代码（第一格，全文看得到）：自带的 chart() 改用 matplotlib 画"]
            describe += [f"数据：{e['name']}（{helper.fmt_size(e['size'])}，{'打进笔记本' if e['mode'] == 'embed' else '另给的压缩包'}）"
                         for e in entries]
            record = {"job_id": job_id, "kind": "notebook", "title": title, "created": manifest["created"],
                      "manifest": manifest, "describe": describe, "warnings": warnings,
                      "meta": {"notebook": nb_id, "name": name}}
            return self._write_export(job_id, record, out_nb, archive_bytes)

    def _readme_notebook(self, m: dict, name: str, plan: dict, entries: list[dict]) -> str:
        lines = [f"# {name}", "",
                 f"{m['made_by']} 在 {_when(m['created'])} 导出的笔记本，任务号 `{m['job_id']}`。", "",
                 "**怎么跑**", "",
                 "1. 在 Colab（colab.research.google.com）里打开这个文件：File 菜单里选 Upload notebook。",
                 "2. 从上到下一格一格跑：第一格是 QPan金融终端的辅助代码（放数据、记下跑过哪些格子）。"
                 + (f"跑到「上传数据」那一格会弹出选文件的框，选和笔记本一起下载的 `{m['data_archive']['name']}`。"
                    if m["data_archive"] else ""),
                 f"3. 最后一格把格子新写的文件打成 `{m['job_id']}-result.zip` 并下载。{m['import_hint']}", "",
                 f"**带上来的东西**（没有任何密钥）：{plan['code_cells']} 格代码、{plan['text_cells']} 格文字"
                 + ("，数据 " + "、".join(f"`{e['name']}`" for e in entries) if entries else "，没有数据文件") + "。",
                 "",
                 f"指纹：代码 `{_short(m['code_sha'])}`、数据 `{_short(m['data_sha'])}`。导回时会核对：在这里改了格子、"
                 "或者多跑了别的代码，结果就导不回 QPan金融终端（要改，在 QPan金融终端里改好再导出）。"]
        if plan["uses_q"]:
            lines += ["", "注意：这个笔记本用到了 `q`（QPan金融终端的研究接口），它读的是你电脑上的数据仓，这里没有，用到它的格子会报错。"]
        lines += ["", f"> {NOT_ON_REAL_COLAB}"]
        return "\n".join(lines)

    # ------------------------------------------------------------- 记录 ----

    def _record(self, job_id: str) -> dict:
        if not (isinstance(job_id, str) and JOB_RE.match(job_id)):
            raise NotFound("没有这个导出的任务")
        try:
            return json.loads((self.root / job_id / "export.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise NotFound("没有这个导出的任务") from None

    def _imported(self, job_id: str) -> dict | None:
        try:
            return json.loads((self.root / job_id / "import.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _view(record: dict, imported: dict | None) -> dict:
        m = record["manifest"]
        return {"job_id": record["job_id"], "kind": record["kind"], "title": record["title"], "created": record["created"],
                "files": record.get("files", []), "describe": record.get("describe", []),
                "warnings": record.get("warnings", []), "meta": record.get("meta", {}),
                "fingerprints": {"code": _short(m["code_sha"]), "params": _short(m["params_sha"]),
                                 "data": _short(m["data_sha"])},
                "imported": imported, "not_on_real_colab": NOT_ON_REAL_COLAB}

    def get(self, job_id: str) -> dict:
        return self._view(self._record(job_id), self._imported(job_id))

    def list(self, kind: str | None = None) -> list[dict]:
        out = []
        if not self.root.is_dir():
            return out
        for folder in self.root.iterdir():
            if not JOB_RE.match(folder.name):
                continue
            try:
                record = self._record(folder.name)
            except NotFound:
                continue
            if kind and record["kind"] != kind:
                continue
            out.append(self._view(record, self._imported(folder.name)))
        out.sort(key=lambda x: x["created"], reverse=True)
        return out

    def file(self, job_id: str, name: str) -> Path:
        record = self._record(job_id)
        if name not in {f["name"] for f in record.get("files", [])}:
            raise NotFound("没有这个文件")
        return self.root / job_id / name

    def delete(self, job_id: str) -> None:
        self._record(job_id)
        with self._lock:
            shutil.rmtree(self.root / job_id)

    # -------------------------------------------------------------- 导回 ----

    def on_import(self, kind: str, handler) -> None:
        """登记导回时的处理函数：handler(Imported) -> dict（给页面看的一两句，如 {"run_id": …, "text": …}）。
        抛 RuntimeProblem 表示不收（文件会删掉，页面显示原因）。没有登记的种类（笔记本除外）导回时拒收。Imported.files 里的路径只在调用期间有效（之后挪到
        <任务目录>/result/ 下），要留的在处理函数里读完或者复制走。"""
        self._handlers[kind] = handler

    def import_result(self, data) -> dict:
        """导回一个结果压缩包（bytes 或者能 seek 的文件对象）。核对不过抛 RuntimeProblem（说明是哪一样对不上）。"""
        fh = io.BytesIO(data) if isinstance(data, (bytes, bytearray)) else data
        fh.seek(0, 2)
        if fh.tell() > RESULT_ZIP_MAX:
            raise RuntimeProblem(f"压缩包太大（超过 {helper.fmt_size(RESULT_ZIP_MAX)}）")
        fh.seek(0)
        try:
            zf = zipfile.ZipFile(fh)
        except (zipfile.BadZipFile, ValueError):
            raise RuntimeProblem("这不是压缩包：要的是 Colab 上最后一格下载的「任务号-result.zip」") from None
        with zf:
            members = {}
            total = 0
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise RuntimeProblem(f"压缩包里有链接文件（{info.filename[:80]}），不收")
                members[info.filename] = info
                total += info.file_size
            if helper.RESULT_NAME not in members:
                raise RuntimeProblem("压缩包里没有 kanpan_result.json：要的是 Colab 上最后一格下载的「任务号-result.zip」")
            if len(members) > RESULT_FILES_MAX + 1 or total > RESULT_TOTAL_MAX + RESULT_JSON_MAX:
                raise RuntimeProblem("压缩包里的文件太多或者太大")
            if members[helper.RESULT_NAME].file_size > RESULT_JSON_MAX:
                raise RuntimeProblem("kanpan_result.json 太大")
            raw = zf.read(helper.RESULT_NAME)
            try:
                info = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise RuntimeProblem("kanpan_result.json 坏了") from None
            if not isinstance(info, dict) or info.get("format") != helper.FORMAT:
                raise RuntimeProblem("kanpan_result.json 的格式不认识（是别的版本的 QPan金融终端导出的？）")
            job_id = str(info.get("job_id") or "")
            try:
                record = self._record(job_id)
            except NotFound:
                raise RuntimeProblem(f"这不是在这台电脑上的 QPan金融终端里导出的任务（任务号「{job_id[:60]}」没有记录），不收。") from None
            m = record["manifest"]
            problems = []
            if info.get("code_sha") != m["code_sha"]:
                problems.append("代码和导出时不一样（在 Colab 上改过格子或源码，或者多跑了别的代码）")
            if info.get("params_sha") != m["params_sha"]:
                problems.append("参数和导出时不一样")
            if info.get("data_sha") != m["data_sha"]:
                problems.append("数据和导出时不一样")
            if info.get("changed"):
                problems.append("跑的时候发现：" + "、".join(str(x) for x in info["changed"][:5]))
            if info.get("kind") != m["kind"]:
                problems.append("任务的种类对不上")
            if problems:
                raise RuntimeProblem("指纹对不上：" + "；".join(problems)
                                     + "。要改代码或参数，在 QPan金融终端里改好再导出一次，到 Colab 上重新跑。")
            listed = info.get("files")
            if not isinstance(listed, dict):
                raise RuntimeProblem("kanpan_result.json 里没有文件清单")
            actual = {name[len("files/"):]: inf for name, inf in members.items() if name.startswith("files/")}
            stray = [n for n in members if n != helper.RESULT_NAME and not n.startswith("files/")]
            if stray or set(actual) != set(listed):
                raise RuntimeProblem("压缩包里的文件和清单对不上（多了或者少了文件），不收")
            for rel in actual:
                try:
                    helper.check_relpath(rel, "结果文件的路径")
                except ValueError as exc:
                    raise RuntimeProblem(str(exc)) from None

            again = self._imported(job_id)
            result_sha = helper.sha256(raw)
            if again and again.get("result_sha") == result_sha:
                return dict(self._import_view(record, again), again=True)
            if record["kind"] != "notebook" and record["kind"] not in self._handlers:
                # 不"先存着"：存下的结果交不到模块手里，同一个压缩包再导又只回 again（tx-quant 2026-12-09 指出）
                raise RuntimeProblem(f"导出这个任务的模块现在没有起来（「{record['kind']}」这类任务没有登记接收的一方），"
                                     "先不收。压缩包留着，那个模块好了以后再导回。")

            folder = self.root / job_id
            tmp = folder / f".result-{secrets.token_hex(4)}"
            tmp.mkdir()
            try:
                paths = {}
                for rel, zinfo in actual.items():
                    want = listed[rel]
                    target = tmp.joinpath(*rel.split("/"))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    digest, size = _copy_checked(zf, zinfo, target, int(want.get("size", -1)))
                    if digest != want.get("sha256") or size != want.get("size"):
                        raise RuntimeProblem(f"结果文件「{rel[:80]}」和清单对不上（压缩包坏了？），不收")
                    paths[rel] = target
                imported = Imported(job_id=job_id, kind=record["kind"], title=record["title"], meta=record.get("meta", {}),
                                    result=info.get("result"), files=paths,
                                    info={k: v for k, v in info.items() if k != "files"},
                                    exported_by=record.get("program") if isinstance(record.get("program"), dict) else None)
                summary = self._deliver(record, imported, tmp)
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
            final = folder / "result"
            with self._lock:
                if final.exists():
                    shutil.rmtree(final)
                tmp.rename(final)
                note = {"imported": helper.now_iso(), "result_sha": result_sha, "colab": bool(info.get("colab")),
                        "python": info.get("python"), "seconds": info.get("seconds"), "files": len(actual),
                        "replaced": bool(again), "summary": summary}
                (folder / "import.json").write_text(json.dumps(note, ensure_ascii=False, indent=1), encoding="utf-8")
            return dict(self._import_view(record, note), again=False)

    def _deliver(self, record: dict, imported: Imported, tmp: Path) -> dict:
        if record["kind"] == "notebook":
            dest = self.files_dir / "colab" / imported.job_id
            if dest.exists():
                shutil.rmtree(dest)
            dest.mkdir(parents=True)
            for rel, path in imported.files.items():
                target = dest.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
            where = f"colab/{imported.job_id}"
            return {"folder": where,
                    "text": (f"{len(imported.files)} 个文件放在了笔记本工作目录的 {where}/ 下面"   # 页面前面加"导回了："
                             if imported.files else "没有新文件")}
        handler = self._handlers[record["kind"]]      # import_result 已经查过有人认领
        try:
            out = handler(imported)
        except RuntimeProblem:
            raise
        except Exception as exc:  # noqa: BLE001  别的模块的处理函数出了错，说清楚是哪边
            raise RuntimeProblem(f"「{record['kind']}」那边处理导回的结果时出错：{type(exc).__name__}: {exc}") from None
        return out if isinstance(out, dict) else {"text": str(out or "导回了")}

    @staticmethod
    def _import_view(record: dict, note: dict) -> dict:
        return {"job_id": record["job_id"], "kind": record["kind"], "title": record["title"], "imported": note,
                "ran_in": "Colab" if note.get("colab") else "别的地方（不是 Colab）",
                "text": (note.get("summary") or {}).get("text", "导回了")}


def _copy_checked(zf: zipfile.ZipFile, zinfo: zipfile.ZipInfo, target: Path, limit: int) -> tuple[str, int]:
    """解开一个文件，边解边算 SHA-256；比清单里写的大就停（防压缩炸弹）。"""
    import hashlib
    h = hashlib.sha256()
    size = 0
    with zf.open(zinfo) as src, open(target, "wb") as dst:
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > max(limit, 0) or size > RESULT_TOTAL_MAX:
                raise RuntimeProblem(f"结果文件「{zinfo.filename[:80]}」比清单里写的大，不收")
            h.update(chunk)
            dst.write(chunk)
    return h.hexdigest(), size


def _when(iso: str) -> str:
    return iso[:16].replace("T", " ")


def _head(source: str) -> str:
    for line in source.splitlines():
        if line.strip():
            line = line.strip()
            return line if len(line) <= 40 else line[:39] + "…"
    return ""


def _made_by() -> str:
    try:
        import stockagent
        return f"QPan金融终端 {stockagent.__version__}"
    except Exception:  # noqa: BLE001
        return "QPan金融终端"


def _program() -> dict | None:
    """导出时是哪个程序：版本号、代码摘要、提交号、有没有没提交的改动（stockagent/program.py）。只记在本机的 export.json，
    导回时交给处理函数（Imported.exported_by），研究模块记进那次运行。不放进笔记本：传到 Colab 上的东西不多加一样。"""
    try:
        from ... import program
        return program.info()
    except Exception:  # noqa: BLE001
        return None


def _notebook(title: str, cells: list[dict], job_id: str) -> dict:
    return {"nbformat": 4, "nbformat_minor": 5,
            "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"},
                         "language_info": {"name": "python"},
                         "kanpan": {"name": title, "colab_job": job_id}},
            "cells": cells}
