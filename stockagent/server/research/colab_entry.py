"""在 Colab 上跑的那一半（方案 8.9）：研究模块导出的训练任务，笔记本最后一格调的入口函数在这里。

导出时运行环境的 `collect_sources` 顺着这个文件的 import 收齐源码打进笔记本，所以这里只 import Colab 上也有的东西
（标准库、numpy、pandas 和研究模块自己的几个文件）；PyTorch 只在深度学习模板（deep.py）里用到时才 import。
本机这边怎么导出、导回以后怎么用，在 colab_jobs.py。

数据：一个股票池的面板存成 npz（numpy 自己的格式，`allow_pickle=False` 就能读，不靠两边 numpy、pandas 的版本一致；
pickle 不行）。日期存成 1970-01-01 起的天数，文字（代码、名字、说明）放进一段 JSON。

结果：用整段数据训练出的打分，另外把数据截在 55%、75%、92% 处（这几个点由本机给，和成果库同一个检查）各重训一遍的打分，
都写成 .npy 放进 out_dir；每次训练的记录（权重、训练期内的 IC）放进返回的 JSON。偷看未来的比较导回以后在本机做。
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np

from . import model as model_mod
from .common import ResearchError
from .warehouse import Panel

PANEL_FILE = "panel.npz"
SCORE_FILE = "score.npy"
ARRAYS = ("lots", "open", "high", "low", "close", "volume", "factor", "up_open", "dn_open", "up_close", "dn_close")


# ---------------------------------------------------------------- 面板 ⇄ npz ----

def pack_panel(panel) -> bytes:
    """面板 → npz 的字节（压缩过的）。同一个面板每次得到同样的字节（zip 里的时间是固定的）。"""
    info = {"pool": panel.pool, "market": panel.market, "symbols": list(panel.symbols), "names": list(panel.names),
            "notes": list(panel.notes), "version": panel.version}
    arrays = {k: np.ascontiguousarray(getattr(panel, k)) for k in ARRAYS}
    if getattr(panel, "member", None) is not None:           # 有名单的池才写这一项（没有的话文件和以前一模一样）
        arrays["member"] = np.ascontiguousarray(panel.member, dtype=bool)
    arrays["dates"] = np.asarray(panel.dates).astype("datetime64[D]").astype("int64")
    arrays["info"] = np.frombuffer(json.dumps(info, ensure_ascii=False).encode("utf-8"), dtype=np.uint8)
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()


def unpack_panel(src) -> Panel:
    """npz（路径、文件对象或字节）→ 面板。"""
    if isinstance(src, (bytes, bytearray)):
        src = io.BytesIO(src)
    with np.load(src, allow_pickle=False) as z:
        info = json.loads(bytes(z["info"]).decode("utf-8"))
        a = {k: z[k] for k in ARRAYS}
        dates = z["dates"].astype("datetime64[D]")
        member = z["member"].astype(bool) if "member" in z.files else None
    t, n = a["close"].shape
    if len(dates) != t or len(info["symbols"]) != n or len(info["names"]) != n or \
            (member is not None and member.shape != (t, n)):
        raise ResearchError("数据文件里的日期、股票和价格对不上")
    return Panel(info["pool"], info["market"], list(info["symbols"]), list(info["names"]), a["lots"], dates,
                 a["open"], a["high"], a["low"], a["close"], a["volume"], a["factor"], a["up_open"], a["dn_open"],
                 a["up_close"], a["dn_close"], list(info.get("notes") or []), str(info.get("version") or ""), member)


def cut_rows(t_len: int, point: float) -> int:
    """截在 point 处时留下的行数（第 0 行到第 int(point × (t_len − 1)) 行，和 library.lookahead 一样）。"""
    return int(point * (t_len - 1)) + 1


# ---------------------------------------------------------------- 在 Colab 上报进度 ----

class Say:
    """model.run 这类函数要的 job：在笔记本的输出里报进度（换一段、或者每过一成报一行）。
    不支持叫停：要停就中断那一格（分段进度存着，重跑时接上）。"""

    def __init__(self, label: str = "") -> None:
        self.label = label
        self._last = None

    def check(self) -> None:
        pass

    def progress(self, done=None, total=None, stage=None, message=None) -> None:
        tenth = int(10 * done / total) if done is not None and total else None
        key = (stage, tenth)
        if key == self._last:
            return
        self._last = key
        print(f"{self.label}{stage or ''}：{message or ''}", flush=True)


# ---------------------------------------------------------------- 模型（岭回归 / 逻辑回归） ----

def _train_model(panel, spec: dict, label: str) -> dict:
    try:
        fit = model_mod.run(panel, spec, Say(label))
    except ResearchError as exc:
        return {"error": str(exc)}
    return {"score": fit["score"], "first": int(fit["first"]), "lag": int(fit["lag"]), "refits": fit["refits"],
            "notes": list(fit["notes"])}


def run_model(params: dict, data_dir: Path, out_dir: Path, progress) -> dict:
    """模型的滚动训练：整段一遍，再截在 params["checks"] 的几个点各一遍。返回训练记录，打分写成文件。"""
    return run_training(params, data_dir, out_dir, progress, _train_model)



def run_training(params: dict, data_dir: Path, out_dir: Path, progress, train) -> dict:
    """共用的一圈：读面板，train(面板, 规格, 报进度的前缀) 整段一遍、截短几遍，打分写成文件，训练记录放进返回值。"""
    panel = unpack_panel(Path(data_dir) / PANEL_FILE)
    spec = params["signal"]
    t_len = len(panel.dates)
    print(f"数据：{panel.pool}，{len(panel.symbols)} 只，{t_len} 个交易日"
          f"（{np.datetime_as_string(panel.dates[0])} ~ {np.datetime_as_string(panel.dates[-1])}）", flush=True)
    full = progress.step(["full"], train, panel, spec, "整段数据：")
    if "error" in full:
        raise ResearchError(full["error"])
    out_dir = Path(out_dir)
    np.save(out_dir / SCORE_FILE, np.asarray(full["score"], dtype=float))
    cuts = []
    for point in params.get("checks") or []:
        rows = cut_rows(t_len, float(point))
        label = f"查偷看未来（截到第 {rows} 天，{float(point):.0%} 处）："
        got = progress.step(["cut", rows], train, panel.slice(0, rows - 1), spec, label)
        item = {"point": float(point), "rows": rows}
        if "error" in got:
            item["error"] = str(got["error"])
        else:
            item["file"] = f"cut-{rows}.npy"
            np.save(out_dir / item["file"], np.asarray(got["score"], dtype=float))
        cuts.append(item)
    out = {k: v for k, v in full.items() if k != "score"}
    out.update(shape=[t_len, len(panel.symbols)], cuts=cuts)
    return out
