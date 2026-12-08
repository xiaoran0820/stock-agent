"""测试用的"训练"：按段算加权的指数平均，每段用 progress.step 存进度，曲线写进 out_dir。

工作目录里有 crash_once 这个文件时，第一次跑到第 2 段停下（模拟在 Colab 上断开），文件随之删掉。
"""

import csv
import json

from .mathx import ema


def _segment(prices, weights, i, alpha):
    lo = i * len(prices) // 4
    hi = (i + 1) * len(prices) // 4
    smooth = ema(prices[lo:hi], alpha)
    return round(sum(w * v for w, v in zip(weights * len(smooth), smooth)) / len(smooth), 6)


def main(params, data_dir, out_dir, progress):
    with open(data_dir / "prices.csv", encoding="utf-8") as f:
        prices = [float(row["close"]) for row in csv.DictReader(f)]
    weights = json.loads((data_dir / "big" / "weights.json").read_text(encoding="utf-8"))
    segments = []
    for i in range(params["segments"]):
        crash = data_dir.parent / "crash_once"
        if i == 2 and crash.exists():
            crash.unlink()
            raise RuntimeError("模拟断开")
        segments.append(progress.step(["seg", i], _segment, prices, weights, i, params["alpha"]))
    with open(out_dir / "curve.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["segment", "value"])
        for i, v in enumerate(segments):
            w.writerow([i, v])
    return {"segments": segments, "total": round(sum(segments), 6)}
