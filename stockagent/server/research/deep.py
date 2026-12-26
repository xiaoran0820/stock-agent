"""深度学习模板（方案 8.9：只在 Colab 上跑）：多层感知机把几个因子合成一个打分，滚动训练。口径和 model.py 的
岭回归、逻辑回归一样，那里写得更细。

口径
- 特征：每个因子公式在当天的截面里排名、减 0.5；目标：之后 horizon 天收益在当天截面里的排名减 0.5（回归，均方误差）。
- 只用以前的数据：第 t 天训练只用 s ≤ t − horizon − 1 的样本日（它们之后的收益到第 t 天已经揭晓）；训练出的网络从第 t 天
  打分，用到下一次训练为止。rolling 只用最近 train_days 个样本日，expanding 从头用到现在（攒够 train_days 个才开始）。
- 每次训练的随机数（初始化、打乱顺序）用 seed + 第几次训练，同样的样本训练出同样的网络；打分用训练好的权重在 numpy 里
  按 float64 算。所以把数据截短重训时，截断点以前的打分一模一样——导回以后查偷看未来靠这个。

两种实现（engine）
- torch（默认）：PyTorch（Colab 上自带），有 GPU 就用 GPU。为了每次训练出一样的网络：torch.manual_seed（CPU 和 CUDA
  一起设）、torch.use_deterministic_algorithms(True, warn_only=True)（没有确定性实现的运算只警告；PyTorch 2.15 的文档）；
  CUBLAS_WORKSPACE_CONFIG=:4096:8（NVIDIA cuBLAS 文档的 Results Reproducibility 一节：同一版本、同一种卡本来每次一样，
  有多个 stream 时要靠它；多占约 24 MB 显存）。依据是 2026-12-09 读的文档。**这台电脑上没有装 PyTorch，这一段没有跑过。**
- numpy：同样的网络、同样的训练办法（AdamW、均方误差、小批量），反向传播用 numpy 手写。慢，给没有 PyTorch 的地方核对
  整个流程用（测试用它）。两种实现的初始化和随机数不一样，训练出的数不会相同。

本机的评估、回测不接受这个模型（说明里会让人选 Colab）：要训练的默认放到 Colab 上跑，深度学习只在那里跑。
"""

from __future__ import annotations

import math
import os

import numpy as np

from . import colab_entry
from . import factor as factor_mod
from . import model as model_mod
from . import specs
from .common import ResearchError, day_str, num
from .formula import MIN_NAMES

NETS = {"mlp": "多层感知机"}
ENGINES = ("torch", "numpy")
MAX_LAYERS = 3
MAX_WIDTH = 512
MAX_ROWS = 2_000_000          # 一次训练最多用几行（多了隔几天取一天）


# ---------------------------------------------------------------- 规格 ----

def is_deep(sig: dict | None) -> bool:
    return isinstance(sig, dict) and sig.get("model") in NETS


def net_spec(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    hidden = raw.get("hidden", [32, 16])
    if (not isinstance(hidden, list) or not 1 <= len(hidden) <= MAX_LAYERS
            or not all(isinstance(h, int) and not isinstance(h, bool) and 2 <= h <= MAX_WIDTH for h in hidden)):
        raise ResearchError(f"隐藏层要写成 1~{MAX_LAYERS} 个整数（每层 2~{MAX_WIDTH} 个神经元），例如 [32, 16]")
    return {"net": specs._choice(raw.get("net"), "网络", tuple(NETS), "mlp"), "hidden": list(hidden),
            "epochs": specs._int(raw.get("epochs"), "训练轮数", 1, 200, 10),
            "batch": specs._int(raw.get("batch"), "每批多少行", 32, 8192, 1024),
            "lr": specs._float(raw.get("lr"), "学习率", 1e-5, 1.0, 1e-3),
            "weight_decay": specs._float(raw.get("weight_decay"), "权重衰减", 0, 1, 1e-4),
            "seed": specs._int(raw.get("seed"), "随机种子", 0, 2 ** 31 - 1, 0),
            "engine": specs._choice(raw.get("engine"), "算法实现", ENGINES, "torch")}


def _as_deep(sig: dict, raw_net) -> dict:
    sig = dict(sig)
    sig.pop("l2", None)
    sig["model"] = "mlp"
    sig["net"] = net_spec(raw_net)
    return sig


def signal_spec(raw: dict) -> dict:
    """深度学习模板的评估规格：特征、窗口、评估设置和岭回归的一样（照它核对），另加 net。"""
    raw = raw if isinstance(raw, dict) else {}
    return _as_deep(specs.signal_spec(dict(raw, kind="model", model="ridge")), raw.get("net"))


def backtest_spec(raw: dict) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    sig = raw.get("signal") if isinstance(raw.get("signal"), dict) else {}
    spec = specs.backtest_spec(dict(raw, signal=dict(sig, model="ridge")))
    spec["signal"] = _as_deep(spec["signal"], sig.get("net"))
    return spec


def net_text(net: dict) -> str:
    return (f"{NETS[net['net']]}，隐藏层 {'×'.join(str(h) for h in net['hidden'])}，{net['epochs']} 轮，每批 {net['batch']} 行，"
            f"学习率 {net['lr']:g}，权重衰减 {net['weight_decay']:g}，随机种子 {net['seed']}，"
            + ("PyTorch（有 GPU 就用 GPU）" if net["engine"] == "torch" else "numpy 手写（慢，核对流程用）"))


# ---------------------------------------------------------------- 网络：前向（两种实现共用，float64） ----

def forward(layers: list, x: np.ndarray) -> np.ndarray:
    """layers = [(W 输入×输出, b), …]，隐藏层用 ReLU，最后一层是线性的一个输出。"""
    h = np.asarray(x, dtype=float)
    for i, (w, b) in enumerate(layers):
        h = h @ w + b
        if i < len(layers) - 1:
            h = np.maximum(h, 0.0)
    return h[:, 0]


# ---------------------------------------------------------------- 训练：numpy ----

def fit_numpy(xs: np.ndarray, ys: np.ndarray, net: dict, seed: int) -> tuple[list, float]:
    """小批量 AdamW + 均方误差，反向传播手写。初始化照 torch.nn.Linear 的默认（±1/√输入数 的均匀分布）。"""
    rng = np.random.default_rng(seed)
    sizes = [xs.shape[1], *net["hidden"], 1]
    layers = []
    for a, b in zip(sizes[:-1], sizes[1:]):
        bound = 1.0 / math.sqrt(a)
        layers.append([rng.uniform(-bound, bound, (a, b)), rng.uniform(-bound, bound, b)])
    m = [[np.zeros_like(w), np.zeros_like(b)] for w, b in layers]
    v = [[np.zeros_like(w), np.zeros_like(b)] for w, b in layers]
    lr, wd, b1, b2, eps = net["lr"], net["weight_decay"], 0.9, 0.999, 1e-8
    n, last, step = len(xs), len(layers) - 1, 0
    for _ in range(net["epochs"]):
        order = rng.permutation(n)
        for k in range(0, n, net["batch"]):
            idx = order[k:k + net["batch"]]
            acts, pre, h = [xs[idx]], [], xs[idx]
            for i, (w, b) in enumerate(layers):
                z = h @ w + b
                pre.append(z)
                h = np.maximum(z, 0.0) if i < last else z
                acts.append(h)
            g = (2.0 / len(idx)) * (h[:, 0] - ys[idx])[:, None]
            grads = [None] * len(layers)
            for i in range(last, -1, -1):
                grads[i] = (acts[i].T @ g, g.sum(axis=0))
                if i > 0:
                    g = (g @ layers[i][0].T) * (pre[i - 1] > 0)
            step += 1
            for i in range(len(layers)):
                for j in range(2):
                    p = layers[i][j]
                    p *= 1.0 - lr * wd                                   # 和 torch.optim.AdamW 一样，衰减和梯度分开
                    m[i][j] = b1 * m[i][j] + (1 - b1) * grads[i][j]
                    v[i][j] = b2 * v[i][j] + (1 - b2) * grads[i][j] ** 2
                    p -= lr * (m[i][j] / (1 - b1 ** step)) / (np.sqrt(v[i][j] / (1 - b2 ** step)) + eps)
    loss = float(np.mean((forward(layers, xs) - ys) ** 2))
    return [(w.copy(), b.copy()) for w, b in layers], loss


# ---------------------------------------------------------------- 训练：PyTorch（只在 Colab 上跑过的那条路） ----

def fit_torch(xs: np.ndarray, ys: np.ndarray, net: dict, seed: int) -> tuple[list, float]:
    """和 fit_numpy 同样的网络和训练办法，用 PyTorch 算（有 GPU 就用 GPU）。返回的权重换成 numpy 的 float64。"""
    os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")     # cuBLAS 文档 Results Reproducibility：多个 stream 时也一样
    try:
        import torch
    except ImportError:
        raise ResearchError("没有 PyTorch：深度学习模板要在 Colab 上跑（Colab 上自带）；"
                            "或者把 engine 换成 numpy（慢，只用来核对流程）") from None
    torch.use_deterministic_algorithms(True, warn_only=True)
    torch.manual_seed(seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    sizes = [xs.shape[1], *net["hidden"], 1]
    mods = []
    for i, (a, b) in enumerate(zip(sizes[:-1], sizes[1:])):
        mods.append(torch.nn.Linear(a, b))
        if i < len(sizes) - 2:
            mods.append(torch.nn.ReLU())
    model = torch.nn.Sequential(*mods).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=net["lr"], weight_decay=net["weight_decay"])
    x = torch.as_tensor(xs, dtype=torch.float32, device=device)
    y = torch.as_tensor(ys, dtype=torch.float32, device=device)
    gen = torch.Generator()
    gen.manual_seed(seed)
    n = len(xs)
    for _ in range(net["epochs"]):
        order = torch.randperm(n, generator=gen).to(device)
        for k in range(0, n, net["batch"]):
            idx = order[k:k + net["batch"]]
            opt.zero_grad()
            loss = torch.mean((model(x[idx]).squeeze(1) - y[idx]) ** 2)
            loss.backward()
            opt.step()
    layers = [(m.weight.detach().cpu().double().numpy().T.copy(), m.bias.detach().cpu().double().numpy().copy())
              for m in model if isinstance(m, torch.nn.Linear)]
    return layers, float(np.mean((forward(layers, xs) - ys) ** 2))


FITTERS = {"torch": fit_torch, "numpy": fit_numpy}


# ---------------------------------------------------------------- 滚动向前 ----

def run(panel, spec: dict, job=None) -> dict:
    """在面板上按规格滚动训练、打分。返回和 model.run 一样的 {"score", "first", "refits", "notes", "lag"}。"""
    if panel.close.shape[1] < MIN_NAMES:
        raise ResearchError(f"股票池里至少要有 {MIN_NAMES} 只股票")
    net = spec["net"]
    fit = FITTERS[net["engine"]]
    if job is not None:
        job.progress(stage="算特征", message=f"在算 {len(spec['features'])} 个特征")
    cols = model_mod.packing(panel)                    # 有名单的面板：每天的成分股挤到前面再训练，打分算完放回原来的列
    x = model_mod.features(panel, spec["features"], spec["params"], cols)
    y = model_mod.pack(model_mod.targets(panel, spec["horizon"], spec["execution"], "ridge"), cols)
    lag = spec["horizon"] + 1
    dates = panel.dates
    t_len, n_sym, k = x.shape
    usable = np.isfinite(x).all(axis=2)
    ok = usable & np.isfinite(y)
    per_day = ok.sum(axis=1)
    started = np.flatnonzero(per_day >= MIN_NAMES)
    if not len(started):
        raise ResearchError("没有能训练的样本：特征或收益都算不出来（数据太短，或者公式要的窗口太长）")
    d0 = int(started[0])
    first_fit = d0 + lag + spec["train_days"] - 1
    if first_fit >= t_len:
        raise ResearchError(f"数据不够训练：要先攒 {spec['train_days']} 个样本日（再加 {lag} 天等收益揭晓），"
                            f"从 {day_str(dates[d0])} 起只有 {t_len - d0} 天")
    fits = list(range(first_fit, t_len, spec["retrain_every"]))
    min_rows = max(50, 10 * (k + 1))
    score = np.full((t_len, n_sym), np.nan)
    refits, layers, thinned = [], None, False
    for m, t in enumerate(fits):
        if job is not None:
            job.check()
            job.progress(m, len(fits), "训练", f"第 {m + 1} / {len(fits)} 次训练")
        end = t - lag
        s0 = d0 if spec["window"] == "expanding" else max(d0, end - spec["train_days"] + 1)
        rows = int(per_day[s0:end + 1].sum())
        new, loss = None, None
        if rows >= min_rows:
            step = max(1, math.ceil(rows / MAX_ROWS))
            thinned = thinned or step > 1
            sl = slice(s0, end + 1, step)
            new, loss = fit(x[sl][ok[sl]], y[sl][ok[sl]], net, net["seed"] + m)
            layers = new
        stop = fits[m + 1] if m + 1 < len(fits) else t_len
        if layers is not None:
            block = x[t:stop]
            flat = block.reshape(-1, k)
            good = usable[t:stop].reshape(-1)
            out = np.full(len(flat), np.nan)
            if good.any():
                out[good] = forward(layers, flat[good])
            score[t:stop] = out.reshape(stop - t, n_sym)
        rec = {"index": t, "date": day_str(dates[t]), "rows": rows, "from": day_str(dates[s0]), "to": day_str(dates[end]),
               "intercept": None, "weights": None, "converged": True, "trained": new is not None,
               "loss": num(loss, 6) if loss is not None else None, "train_ic": None}
        if new is not None:
            i0 = max(s0, end - spec["train_days"] + 1)
            win = x[i0:end + 1].reshape(-1, k)
            good = usable[i0:end + 1].reshape(-1)
            fitted = np.full(len(win), np.nan)
            if good.any():
                fitted[good] = forward(layers, win[good])
            ic = factor_mod.rank_ic(fitted.reshape(end + 1 - i0, n_sym), y[i0:end + 1])
            rec["train_ic"] = num(np.nanmean(ic)) if np.isfinite(ic).any() else None
        refits.append(rec)
    if job is not None:
        job.progress(len(fits), len(fits), "训练", "训练完了")
    notes = [f"深度学习模板：{net_text(net)}。"]
    if thinned:
        notes.append(f"一次训练的样本超过 {MAX_ROWS:,} 行时隔几天取一天。")
    skipped = sum(1 for r in refits if not r["trained"])
    if skipped:
        notes.append(f"有 {skipped} 次训练样本不到 {min_rows} 行，沿用了上一次的网络。")
    return {"score": model_mod.unpack(score, cols, panel.close.shape[1]), "first": first_fit, "refits": refits,
            "notes": notes, "lag": lag}


# ---------------------------------------------------------------- Colab 上的入口 ----

def _train(panel, spec: dict, label: str) -> dict:
    try:
        fit = run(panel, spec, colab_entry.Say(label))
    except ResearchError as exc:
        return {"error": str(exc)}
    return {"score": fit["score"], "first": int(fit["first"]), "lag": int(fit["lag"]), "refits": fit["refits"],
            "notes": list(fit["notes"])}


def run_colab(params: dict, data_dir, out_dir, progress) -> dict:
    """导出的 quant_dl 任务在 Colab 上调的入口：和 colab_entry.run_model 一样，整段一遍、截短几遍。"""
    return colab_entry.run_training(params, data_dir, out_dir, progress, _train)
