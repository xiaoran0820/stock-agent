"""在一个干净的进程里把导出到 Colab 的笔记本一格一格跑（tests/test_runtime_colab.py 用）。

用法：python -I -S colab_harness.py <配置.json>（-S：连 site-packages 都不要，导出的笔记本只能靠标准库和它自己带的东西）
配置：notebook 笔记本路径；root 设成 KANPAN_ROOT；cwd 起始目录；uploads files.upload() 依次"选"的文件；
downloads files.download() 复制到的目录；ipython 假装在 IPython 里（每格跑完触发 post_run_cell）；
allow_changes 跑完辅助代码那一格后设 QPAN.allow_changes = True（改名以前导出的笔记本里叫 KANPAN）；extra 跑完辅助代码后多跑的一格代码。

google.colab 用替身，照 colabtools 的源码（google/colab/files.py）：files.upload() 把选的文件写进当前目录
（同名的存成"名字 (1).扩展名"），返回 {存下的名字: 内容}；files.download() 文件不在时 FileNotFoundError。
IPython 的替身只有 events.register / unregister 和 post_run_cell（参数 result.info.raw_cell、result.success），
照 IPython/core/events.py 和 interactiveshell.py 的写法。不许 import stockagent。

最后在标准输出打印一行 JSON：{"ok", "error", "cell", "downloads"}。
"""

import json
import os
import shutil
import sys
import traceback
import types


class _NoStockagent(object):
    def find_spec(self, name, path=None, target=None):
        if name == "stockagent" or name.startswith("stockagent."):
            raise ImportError("测试里不许 import stockagent：导出的笔记本要自带一切")
        return None


class _Events(object):
    def __init__(self):
        self.callbacks = {"post_run_cell": []}

    def register(self, name, fn):
        self.callbacks.setdefault(name, []).append(fn)

    def unregister(self, name, fn):
        self.callbacks[name].remove(fn)          # 没登记过时 ValueError，和 IPython 一样


class _Shell(object):
    def __init__(self):
        self.events = _Events()

    def ran(self, raw, ok):
        result = types.SimpleNamespace(info=types.SimpleNamespace(raw_cell=raw), success=ok)
        for fn in list(self.events.callbacks.get("post_run_cell", [])):
            fn(result)


def _fake_colab(uploads, downloads, got):
    google = types.ModuleType("google")
    google.__path__ = []
    colab = types.ModuleType("google.colab")
    colab.__path__ = []
    files = types.ModuleType("google.colab.files")
    drive = types.ModuleType("google.colab.drive")

    def upload(target_dir=""):
        if not uploads:
            raise RuntimeError("（替身）没有选文件")
        src = uploads.pop(0)
        local = os.path.join(target_dir, os.path.basename(src)) if target_dir else os.path.basename(src)
        base, ext = os.path.splitext(local)
        i = 1
        while os.path.lexists(local):
            local = "%s (%d)%s" % (base, i, ext)
            i += 1
        with open(src, "rb") as f:
            data = f.read()
        with open(local, "wb") as f:
            f.write(data)
        return {local: data}

    def download(filename):
        if not os.path.exists(filename):
            raise FileNotFoundError("Cannot find file: %s" % filename)
        target = os.path.join(downloads, os.path.basename(filename))
        shutil.copyfile(filename, target)
        got.append(target)

    def mount(*args, **kwargs):
        raise RuntimeError("（替身）测试里不挂载云端硬盘")

    files.upload, files.download, drive.mount = upload, download, mount
    colab.files, colab.drive, google.colab = files, drive, colab
    sys.modules.update({"google": google, "google.colab": colab, "google.colab.files": files,
                        "google.colab.drive": drive})


def main():
    with open(sys.argv[1], encoding="utf-8") as f:
        cfg = json.load(f)
    os.environ["KANPAN_ROOT"] = cfg["root"]
    os.makedirs(cfg["downloads"], exist_ok=True)
    os.chdir(cfg["cwd"])
    sys.meta_path.insert(0, _NoStockagent())
    got = []
    _fake_colab(list(cfg.get("uploads") or []), cfg["downloads"], got)
    with open(cfg["notebook"], encoding="utf-8") as f:
        nb = json.load(f)
    ns = {"__name__": "__main__"}
    shell = None
    if cfg.get("ipython"):
        shell = _Shell()
        ns["get_ipython"] = lambda: shell
    queue = []
    for cell in nb["cells"]:
        if cell["cell_type"] == "code":
            src = cell["source"] if isinstance(cell["source"], str) else "".join(cell["source"])
            queue.append((cell.get("id", ""), src))
            if cell.get("id") == "kanpan-setup" and cfg.get("extra"):
                queue.append(("extra", cfg["extra"]))
    for cid, src in queue:
        ok, error = True, None
        try:
            exec(compile(src, "<cell %s>" % cid, "exec"), ns)
        except BaseException as exc:  # noqa: BLE001  和 Colab 一样：这一格报错，后面的不跑
            ok, error = False, "%s: %s" % (type(exc).__name__, exc)
            traceback.print_exc()
        if shell is not None:
            shell.ran(src, ok)
        if cid == "kanpan-setup" and ok and cfg.get("allow_changes"):
            (ns["QPAN"] if "QPAN" in ns else ns["KANPAN"]).allow_changes = True
        if not ok:
            print(json.dumps({"ok": False, "error": error, "cell": cid, "downloads": got}, ensure_ascii=False))
            return
    print(json.dumps({"ok": True, "error": None, "cell": None, "downloads": got}, ensure_ascii=False))


if __name__ == "__main__":
    main()
