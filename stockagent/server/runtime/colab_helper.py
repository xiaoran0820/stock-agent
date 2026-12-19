"""QPan金融终端导出到 Colab 的笔记本里用的辅助代码（只用标准库）。

导出时这个文件原样放进笔记本的第一格代码（在 Colab 上看得到全文）；本机也 import 它来算指纹，两边用的是同一份算法。
Colab 用哪个版本的 Python，官方的说明里没写：这里不用 3.9 以后才有的写法，也不写类型注解。

用到的 google.colab（照 colabtools 的源码 google/colab/files.py、drive.py，2026-12-09 读）：
- files.upload()：弹出选文件的框，返回 {存下的文件名: 内容}，同时把文件写进当前目录（同名的存成 "名字 (1).扩展名"），
  所以按内容的指纹认文件，不按文件名。
- files.download(路径)：让浏览器下载这个文件；文件不在时报 FileNotFoundError。
- drive.mount(挂载点)：挂载谷歌云端硬盘（用户在弹框里同意），挂载点不能有空格；挂载后根目录叫 "MyDrive" 还是
  "My Drive"，源码里检查的是后者，这里两个都认。
Colab 的 FAQ（research.google.com/colaboratory/faq.html）：免费版一次最多跑 12 小时（看资源和用法），闲着会断开，
具体的限制不公布、会变；虚拟机会被回收。所以分段进度默认存在 /content 下（同一个运行时里重跑能接上），
想在运行时被回收以后也能接上，就挂载云端硬盘、把进度存在那里。

笔记本类的任务（把 QPan金融终端里的一个笔记本拿到 Colab 上跑）靠 IPython 的 post_run_cell 事件记下跑过哪些格子
（事件的参数 result.info.raw_cell 是格子的原文，result.success 是有没有出错，见 IPython/core/events.py）。
"""

import base64
import datetime
import hashlib
import json
import os
import pickle
import platform
import sys
import time
import zipfile
import zlib

# 下面两个是导出和导回两边对的暗号：改名（2026-12-19）以前导出的笔记本带着以前的这份辅助代码，跑出来的结果压缩包
# 也是这个格式、这个文件名，导回时照样要认，所以不能改（tests/test_runtime_colab.py 拿 0.2.0 导出的笔记本守着）。
FORMAT = 1
RESULT_NAME = "kanpan_result.json"
OWN_MARK = "# [QPan金融终端]"       # 软件自己加的格子开头都是这一行；核对"跑过哪些格子"时不算它们（只在同一个笔记本里用）
RESULT_MAX = 512 * 1024 * 1024      # 结果压缩包里的文件合计最多多大
SKIP_DIRS = ("__pycache__", ".ipynb_checkpoints", ".config")
_BAD_CHARS = '<>:"|?*\\'
_WINDOWS_NAMES = set(["CON", "PRN", "AUX", "NUL"] + ["COM%d" % i for i in range(1, 10)] + ["LPT%d" % i for i in range(1, 10)])


# ------------------------------------------------------------------ 指纹 ----

def norm_source(text):
    """源码的规范写法：换行统一成 \\n，去掉末尾的空行再补一个换行（编辑器存文件时常常增删最后的换行）。"""
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return text.rstrip("\n") + "\n"


def norm_cell(text):
    """格子的规范写法：再去掉开头的空行。"""
    return norm_source(text).lstrip("\n")


def sha256(data):
    if not isinstance(data, bytes):
        data = str(data).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def code_fingerprint(files, entry):
    """训练任务的代码：{路径: 源码} 加上入口。"""
    items = sorted([path, sha256(norm_source(text))] for path, text in files.items())
    return sha256(canonical({"files": items, "entry": entry}))


def cells_fingerprint(hashes):
    """笔记本任务的代码：按顺序的每一格（规范写法的 SHA-256）。"""
    return sha256(canonical({"cells": list(hashes)}))


def params_fingerprint(params):
    return sha256(canonical(params))


def data_fingerprint(hashes):
    """数据：{文件名: SHA-256}。"""
    return sha256(canonical(sorted([name, h] for name, h in hashes.items())))


def check_relpath(path, what="文件名"):
    """相对路径（用 / 分隔）：不能跳出目录、不能有 Windows 上存不下的名字。导出和导回两边都用它把关。"""
    p = str(path)
    if not p or len(p) > 240 or p.startswith("/") or any(ord(c) < 32 for c in p):
        raise ValueError("%s不行：%r" % (what, p[:80]))
    for part in p.split("/"):
        if part in ("", ".", "..") or any(c in _BAD_CHARS for c in part) or part != part.strip() \
                or part.endswith(".") or part.split(".")[0].upper() in _WINDOWS_NAMES:
            raise ValueError("%s不行：%r" % (what, p[:80]))
    return p


def pack_blob(data):
    """小的数据文件打进笔记本：zlib 压缩、base64，100 个字符一行。"""
    text = base64.b64encode(zlib.compress(data, 9)).decode("ascii")
    return "\n".join(text[i:i + 100] for i in range(0, len(text), 100))


def unpack_blob(text):
    return zlib.decompress(base64.b64decode("".join(str(text).split())))


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")


def in_colab():
    if "google.colab" in sys.modules:
        return True
    try:
        import google.colab  # noqa: F401
        return True
    except ImportError:
        return False


# ------------------------------------------------------------- 分段进度 ----

class Progress(object):
    """长任务分段存进度：progress.step("第 3 段", 函数, 参数…) 第一次算完存下来，重跑时直接读存下的，不再算。

    也可以自己存取：progress.put(名字, 值)、progress.get(名字, 默认值)、progress.has(名字)。
    用 pickle 存在进度目录里：这些文件只在 Colab 上用，不导回 QPan金融终端。"""

    def __init__(self, folder):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self.computed = 0
        self.reused = 0

    def _path(self, key):
        return os.path.join(self.folder, sha256(canonical(key))[:32] + ".pkl")

    def has(self, key):
        return os.path.exists(self._path(key))

    def get(self, key, default=None):
        try:
            with open(self._path(key), "rb") as f:
                return pickle.load(f)
        except FileNotFoundError:
            return default

    def put(self, key, value):
        path = self._path(key)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            pickle.dump(value, f, protocol=4)
        os.replace(tmp, path)

    def step(self, key, fn, *args, **kwargs):
        if self.has(key):
            self.reused += 1
            return self.get(key)
        value = fn(*args, **kwargs)
        self.put(key, value)
        self.computed += 1
        return value


# ---------------------------------------------- QPan金融终端里自带的东西 ----

def chart(data, kind="line", title=None):
    """QPan金融终端的笔记本里自带的 chart()：这里用 matplotlib 画；没有 matplotlib 就把数据显示出来。"""
    try:
        import matplotlib.pyplot as plt
        import pandas as pd
    except ImportError:
        print("（这里本来是一张图：没有 matplotlib，改成显示数据）")
        return data
    frame = data if isinstance(data, pd.DataFrame) else pd.DataFrame(data)
    frame.plot(kind="bar" if kind == "bar" else "line", title=title, figsize=(9, 3.6))
    plt.show()


class MissingQ(object):
    """QPan金融终端里的 q（研究接口）在这里没有：一用就说明原因。"""

    def __init__(self, why):
        object.__setattr__(self, "_why", why)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise RuntimeError(object.__getattribute__(self, "_why"))

    def __repr__(self):
        return "<q 不能用：%s>" % object.__getattribute__(self, "_why")


# ----------------------------------------------------------------- 任务 ----

class QPan(object):
    """导出的笔记本里的 QPAN：放源码和数据、核对指纹、跑、打包结果。"""

    def __init__(self, manifest, root=None):
        if manifest.get("format") != FORMAT:
            raise RuntimeError("这个笔记本是新版 QPan金融终端导出的，这份辅助代码认不了：在 QPan金融终端里重新导出一次。")
        self.m = manifest
        self.job_id = manifest["job_id"]
        self.kind = manifest["kind"]
        self.colab = in_colab()
        if root is None:
            base = os.environ.get("KANPAN_ROOT") or ("/content" if self.colab else os.getcwd())
            root = os.path.join(base, "qpan-" + self.job_id)
        self.root = os.path.abspath(root)
        self.code_dir = os.path.join(self.root, "code")
        self.data_dir = os.path.join(self.root, "data")
        self.out_dir = os.path.join(self.root, "out")
        self.progress_root = os.path.join(self.root, "progress")
        for d in (self.code_dir, self.data_dir, self.out_dir, self.progress_root):
            os.makedirs(d, exist_ok=True)
        self.params = {}
        self.allow_changes = False     # 改成 True：源码、参数改过也照样跑（结果就导不回 QPan金融终端了）
        self.started = now_iso()
        self.finished = None
        self.seconds = None
        self.result = None
        self.progress = None
        self.used_drive = False
        self.ran = {}                  # 笔记本任务：导出的每一格（指纹）→ 成功跑过没有
        self.extra = 0                 # 笔记本任务：跑过几格导出里没有的代码
        self._expected = set(c["sha256"] for c in manifest.get("cells", []))
        if self.kind == "notebook":
            os.chdir(self.data_dir)    # 格子里用相对路径读写文件，和在 QPan金融终端里一样
            self._track()
        print("任务 %s：%s" % (self.job_id, manifest.get("title", "")))
        print("工作目录：%s" % self.root)

    # ---- 放源码、参数、数据 ----

    def write_source(self, path, text):
        path = check_relpath(path, "源码的路径")
        if text.startswith("\n"):
            text = text[1:]            # 格子里源码从字符串的第二行开始写，第一个换行不算
        full = os.path.join(self.code_dir, *path.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def set_params(self, text):
        self.params = json.loads(text)

    def _data_entry(self, name):
        for item in self.m.get("data", []):
            if item["name"] == name:
                return item
        raise RuntimeError("导出的清单里没有「%s」这个数据文件" % name)

    def _data_path(self, name):
        return os.path.join(self.data_dir, *check_relpath(name).split("/"))

    def _data_ok(self, item):
        path = self._data_path(item["name"])
        if not os.path.isfile(path) or os.path.getsize(path) != item["size"]:
            return False
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest() == item["sha256"]

    def _write_data(self, name, data):
        path = self._data_path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)

    def put_data(self, name, blob):
        item = self._data_entry(name)
        data = unpack_blob(blob)
        if sha256(data) != item["sha256"]:
            raise RuntimeError("「%s」和导出时不一样（指纹对不上）：这一格被改过？在 QPan金融终端里重新导出一次。" % name)
        self._write_data(name, data)

    def upload_data(self):
        """大的数据文件：导出时另给了一个压缩包，这里上传、核对、解开。已经都在而且对得上的，不再问。"""
        need = [d for d in self.m.get("data", []) if d["mode"] == "upload" and not self._data_ok(d)]
        if not need:
            print("数据都在，核对过了。")
            return
        archive = self.m["data_archive"]
        candidates = []
        if self.colab:
            from google.colab import files
            print("选导出时和笔记本一起下载的「%s」（%s）。" % (archive["name"], fmt_size(archive["size"])))
            candidates = list(files.upload().items())
        else:
            for folder in (os.getcwd(), self.root):
                path = os.path.join(folder, archive["name"])
                if os.path.isfile(path):
                    with open(path, "rb") as f:
                        candidates.append((path, f.read()))
            if not candidates:
                raise RuntimeError("不在 Colab 上：把「%s」放到 %s 再跑这一格。" % (archive["name"], self.root))
        for local_name, content in candidates:
            if sha256(content) != archive["sha256"]:
                continue
            self._unpack_archive(content)
            if self.colab:
                try:
                    os.remove(local_name)      # files.upload() 在当前目录也存了一份，解开了就不留
                except OSError:
                    pass
            break
        else:
            raise RuntimeError("传上来的不是这次导出的数据（指纹对不上）：要的是「%s」（%s）。"
                               % (archive["name"], fmt_size(archive["size"])))
        still = [d["name"] for d in self.m["data"] if d["mode"] == "upload" and not self._data_ok(d)]
        if still:
            raise RuntimeError("压缩包里缺了这几个文件或者对不上：%s" % "、".join(still))
        print("数据传好了，核对过了：%d 个文件。" % len(need))

    def _unpack_archive(self, content):
        import io
        wanted = dict((d["name"], d) for d in self.m["data"] if d["mode"] == "upload")
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for info in zf.infolist():
                item = wanted.get(info.filename)
                if item is None or info.file_size != item["size"]:
                    continue
                data = zf.read(info)
                if sha256(data) == item["sha256"]:
                    self._write_data(item["name"], data)

    def use_drive(self):
        """把分段进度存到谷歌云端硬盘：运行时被回收以后，重跑也能从断的地方接上。"""
        if not self.colab:
            print("不在 Colab 上，不用挂载云端硬盘：进度存在 %s" % self.progress_root)
            return
        from google.colab import drive
        mount = "/content/drive"
        drive.mount(mount)
        for name in ("MyDrive", "My Drive"):
            base = os.path.join(mount, name)
            if os.path.isdir(base):
                break
        else:
            raise RuntimeError("挂载以后在 %s 下面没找到 MyDrive 或 My Drive" % mount)
        self.progress_root = os.path.join(base, "qpan-colab", self.job_id, "progress")
        os.makedirs(self.progress_root, exist_ok=True)
        self.used_drive = True
        print("分段进度存到云端硬盘：%s" % self.progress_root)

    # ---- 核对 ----

    def code_state(self):
        """训练任务：现在磁盘上的源码算出来的指纹，和改过的文件。"""
        files, changed = {}, []
        for item in self.m["code"]:
            path = os.path.join(self.code_dir, *item["path"].split("/"))
            try:
                with open(path, encoding="utf-8") as f:
                    text = f.read()
            except (OSError, UnicodeDecodeError):
                text = None
            if text is None or sha256(norm_source(text)) != item["sha256"]:
                changed.append(item["path"])
            files[item["path"]] = text or ""
        return code_fingerprint(files, self.m["entry"]), changed

    def data_state(self):
        hashes, bad = {}, []
        for item in self.m.get("data", []):
            if self._data_ok(item):
                hashes[item["name"]] = item["sha256"]
            else:
                bad.append(item["name"])
                hashes[item["name"]] = "missing"
        return data_fingerprint(hashes), bad

    # ---- 训练任务：跑 ----

    def run(self):
        if self.kind != "job":
            raise RuntimeError("笔记本任务不用这一格：从上到下跑笔记本的格子就行")
        code_sha, changed = self.code_state()
        params_sha = params_fingerprint(self.params)
        if (changed or params_sha != self.m["params_sha"]) and not self.allow_changes:
            what = []
            if changed:
                what.append("源码（%s）" % "、".join(changed))
            if params_sha != self.m["params_sha"]:
                what.append("参数")
            raise RuntimeError("%s和导出时不一样，这样跑出来的结果导不回 QPan金融终端。要改，在 QPan金融终端里改好再导出一次；"
                               "只是想试试，先跑 QPAN.allow_changes = True 再跑这一格（结果就导不回去了）。"
                               % "和".join(what))
        data_sha, bad = self.data_state()
        if bad:
            raise RuntimeError("这几个数据文件还没有或者对不上：%s。先跑上面放数据、上传数据的格子。" % "、".join(bad))
        module_name, func_name = self.m["entry"].split(":")
        top = module_name.split(".")[0]
        for name in list(sys.modules):
            if name == top or name.startswith(top + "."):
                del sys.modules[name]          # 同一个运行时里重跑时读磁盘上现在的源码
        if self.code_dir not in sys.path:
            sys.path.insert(0, self.code_dir)
        import importlib
        func = getattr(importlib.import_module(module_name), func_name)
        self.progress = Progress(os.path.join(self.progress_root, code_sha[:12] + "-" + params_sha[:12]))
        from pathlib import Path
        t0 = time.time()
        self.finished = None
        result = func(self.params, Path(self.data_dir), Path(self.out_dir), self.progress)
        try:
            json.dumps(result)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("入口函数返回的结果要能存成 JSON（数字、文字、列表、字典）；大的数组写成文件放进 out_dir。"
                               "（%s）" % exc) from None
        self.result = result
        self.seconds = round(time.time() - t0, 3)
        self.finished = now_iso()
        print("跑完了：用了 %.1f 秒；分段进度新算 %d 段、接着用了 %d 段。"
              % (self.seconds, self.progress.computed, self.progress.reused))
        return result

    # ---- 笔记本任务：记下跑过哪些格子 ----

    def _track(self):
        try:
            shell = get_ipython()  # noqa: F821  IPython（Colab、Jupyter）里有这个函数
        except NameError:
            shell = None
        if shell is None:
            print("不在 IPython 里（不是 Colab、Jupyter）：没法核对跑了哪些格子，结果导不回 QPan金融终端。")
            return
        old = globals().get("_kanpan_hook")
        if old is not None:
            try:
                shell.events.unregister("post_run_cell", old)
            except ValueError:
                pass
        globals()["_kanpan_hook"] = self._on_cell
        shell.events.register("post_run_cell", self._on_cell)

    def _on_cell(self, result=None):
        info = getattr(result, "info", None)
        raw = getattr(info, "raw_cell", None)
        if raw is None or not raw.strip() or raw.lstrip().startswith(OWN_MARK):
            return
        h = sha256(norm_cell(raw))
        if h in self._expected:
            self.ran[h] = self.ran.get(h, False) or bool(getattr(result, "success", False))
        else:
            self.extra += 1

    def cells_state(self):
        missing = [c for c in self.m.get("cells", []) if not self.ran.get(c["sha256"])]
        return missing, self.extra

    # ---- 打包结果 ----

    def _result_files(self):
        out = {}
        if self.kind == "job":
            base = self.out_dir
            given = {}
        else:
            base = self.data_dir
            given = dict((d["name"], d["sha256"]) for d in self.m.get("data", []))
        for folder, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(names):
                if name.startswith(".") or name.endswith(".part"):
                    continue
                full = os.path.join(folder, name)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                with open(full, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
                if given.get(rel) == digest:
                    continue               # 导出时带上来的数据，没改过的不带回去
                check_relpath(rel, "结果文件的路径")
                out[rel] = {"sha256": digest, "size": os.path.getsize(full), "path": full}
        return out

    def pack(self):
        problems = []
        if self.kind == "job":
            if self.finished is None:
                raise RuntimeError("还没跑完：先跑上面「开始跑」那一格。")
            code_sha, changed = self.code_state()
            params_sha = params_fingerprint(self.params)
            if changed:
                problems.append("源码改过")
            if params_sha != self.m["params_sha"]:
                problems.append("参数改过")
        else:
            missing, extra = self.cells_state()
            if missing and not self.allow_changes:
                heads = "；".join("第 %d 格（%s）" % (c["n"], c["head"]) for c in missing[:5])
                raise RuntimeError("这几格代码还没成功跑过，或者在 Colab 上改过：%s。从上到下把格子都跑一遍再打包；"
                                   "要改代码，在 QPan金融终端里改好再导出。" % heads)
            if extra and not self.allow_changes:
                raise RuntimeError("另外跑过 %d 格导出里没有的代码，结果可能受它们影响，导不回 QPan金融终端。"
                                   "要改代码，在 QPan金融终端里改好再导出；只是想把文件带回去，先跑 QPAN.allow_changes = True。"
                                   % extra)
            if missing or extra:
                problems.append("格子改过或者多跑过")
            code_sha = self.m["code_sha"] if not (missing or extra) else "changed"
            params_sha = self.m["params_sha"]
            self.finished = now_iso()
        data_sha, bad = self.data_state()
        if bad:
            problems.append("数据对不上")
        files = self._result_files()
        total = sum(f["size"] for f in files.values())
        if total > RESULT_MAX:
            raise RuntimeError("结果文件合计 %s，超过 %s：少存一些再打包。" % (fmt_size(total), fmt_size(RESULT_MAX)))
        record = {
            "format": FORMAT, "job_id": self.job_id, "kind": self.kind,
            "code_sha": code_sha, "params_sha": params_sha, "data_sha": data_sha,
            "changed": problems, "started": self.started, "finished": self.finished, "seconds": self.seconds,
            "python": platform.python_version(), "platform": platform.platform(), "colab": self.colab,
            "progress": ({"computed": self.progress.computed, "reused": self.progress.reused, "drive": self.used_drive}
                         if self.progress is not None else None),
            "result": self.result,
            "files": dict((k, {"sha256": v["sha256"], "size": v["size"]}) for k, v in files.items()),
        }
        path = os.path.join(self.root, self.job_id + "-result.zip")
        tmp = path + ".part"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(RESULT_NAME, json.dumps(record, ensure_ascii=False, indent=1))
            for rel, info in files.items():
                zf.write(info["path"], "files/" + rel)
        os.replace(tmp, path)
        print("结果打好包了：%s（%s，%d 个文件）" % (path, fmt_size(os.path.getsize(path)), len(files)))
        if problems:
            print("注意：%s，这个结果导不回 QPan金融终端。" % "、".join(problems))
        if self.colab:
            from google.colab import files as colab_files
            colab_files.download(path)
            print("浏览器开始下载了；没有下载下来的话，再跑一次这一格。")
        print(self.m.get("import_hint", ""))
        return path
