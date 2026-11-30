"""给强化学习的猴子挑奖惩规则（离线研究工具，网页和助手都不调用它）。

做法——测试期留到最后只看一次：
1. 每只股票取 10 年日线，和网页上一样切成训练期（前 70%）和测试期（后 30%）。
2. 在训练期内部再切几段做滚动验证：比如 [起点, 40%) 训练 → [40%, 50%) 验证。分档界限和训练都只用
   各自那段训练数据，验证段的价格不参与训练。
3. 每组奖惩旋钮在「调参股票 × 各段验证 × 几个随机种子」上打分：多数表决出的策略扣真实费用后的夏普比率，
   取平均。先从基准方案出发一次只动一个旋钮（单项搜索），再把每个旋钮最好的两档组合起来（组合搜索）。
4. 选定之后才看测试期：单项冠军和组合冠军，在调参用过的股票（这段时间没见过）和留作检验的股票上，
   都按网页上的完整流程（回测引擎撮合、随机猴子对照）跑，跟基准方案和买入持有比。

调过两次，设置见 ROUNDS，结果和结论见 README「哪种奖惩最合适」：
- 第一次（2026-11-27）：从赛博猴出发，14 只股票调参、8 只检验，3 段验证，1 个种子。组合冠军在测试期失败，
  单项冠军（成本 ×8）事后补测通过，成了默认的少动猴。
- 第二次（2026-11-30 跑，行情同样截止 2026-11-27）：从少动猴出发，加了「奖惩依据：夏普比率的变化」；第一次的 22 只都拿来调参，
  另找 16 只两次都没碰过的股票检验；验证扩到 5 段（约 2018-11 到 2023-11，牛熊都有），3 个种子取平均。
  事先定好：单项冠军在 16 只新股票的测试期上（6 个种子平均）夏普比率高过少动猴，才换成默认；
  组合冠军只作参考。

    .venv/bin/python -m stockagent.backtest.rl_tune --round 2 --cache rl_basket.pkl --out rl_tune_2.json

会访问公开行情接口；第二次在 M4 Pro 上用 12 个进程大约半小时。中途断了再运行同一条命令会接着算。
缓存文件用 pickle 存，只读自己生成的。
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import pickle
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import numpy as np

from . import rl
from .runner import BacktestError, _prepare

TRAIN_RATIO = 0.7
EPISODES, MONKEYS, SEED = 150, 5, 7                # 和网页上的默认设置一样
RANDOM = 50
TOP_LEVELS = 2                                     # 组合搜索：每个旋钮取单项搜索里最好的几档
CHUNK = 40                                         # 每个任务算几组旋钮
BOOT = 4000


@dataclass(frozen=True)
class Round:
    no: int
    end: str                                       # 行情截止日期（README 里的数字对应这一天的行情）
    base: str                                      # 从哪个方案出发、跟谁比
    tune: tuple[str, ...]                          # 调参用的股票：只用它们的训练期
    holdout: tuple[str, ...]                       # 留作检验的股票
    folds: tuple[tuple[float, float], ...]         # 验证段在整个区间里的位置
    seeds: tuple[int, ...]                         # 验证时几个随机种子取平均
    test_seeds: tuple[int, ...]                    # 检验时几个随机种子取平均
    sweep: dict = field(default_factory=dict)      # 单项搜索：每个旋钮试哪几档（含基准方案自己的值）


_FIRST_TUNE = ("510300", "600519", "000001", "600036", "000858", "600900", "002594", "000002",
               "00700.HK", "00005.HK", "02800.HK", "AAPL", "SPY", "KO")
_FIRST_HOLDOUT = ("159915", "601318", "000333", "600276", "00941.HK", "01299.HK", "MSFT", "JPM")
# 第二次检验用的新股票：各市场的大盘股，行业尽量分散；挑的时候没有看过它们这几年的走势
_FRESH = ("601398", "600030", "000651", "600887", "601012", "300059", "002415", "510500",
          "00388.HK", "00883.HK", "00939.HK", "01810.HK", "GOOGL", "JNJ", "XOM", "WMT")

ROUNDS = {
    1: Round(1, "2026-11-27", "cyber", _FIRST_TUNE, _FIRST_HOLDOUT,
             folds=((0.4, 0.5), (0.5, 0.6), (0.6, 0.7)), seeds=(SEED,), test_seeds=(SEED,),
             sweep={"loss_mult": (0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 2.0, 3.0),
                    "red_mult": (1.0, 1.5, 2.0, 3.0, 5.0),
                    "cost_mult": (0.0, 1.0, 2.0, 4.0, 8.0, 16.0),
                    "risk": (0.0, 0.5, 1.0, 2.0, 4.0, 8.0),
                    "miss": (0.0, 0.02, 0.05, 0.1, 0.2, 0.5),
                    "gamma": (0.5, 0.7, 0.8, 0.9, 0.95, 0.98)}),
    2: Round(2, "2026-11-27", "calm", _FIRST_TUNE + _FIRST_HOLDOUT, _FRESH,
             folds=((0.2, 0.3), (0.3, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7)), seeds=(7, 8, 9),
             test_seeds=(1, 2, 3, 4, 5, 7),
             sweep={"sharpe": (0.0, 1.0),
                    "loss_mult": (0.9, 1.0, 1.1, 1.25),
                    "red_mult": (1.0, 1.5, 2.0, 3.0),
                    "cost_mult": (4.0, 6.0, 8.0, 12.0, 16.0),
                    "risk": (0.0, 0.5, 1.0),
                    "miss": (0.0, 0.05, 0.1, 0.2),
                    "gamma": (0.8, 0.9, 0.95, 0.98)}),
}
# 第一次的设置（测试里直接用这几个名字）
TUNE_SYMBOLS, HOLDOUT_SYMBOLS = ROUNDS[1].tune, ROUNDS[1].holdout
FOLDS, SWEEP = ROUNDS[1].folds, ROUNDS[1].sweep


def base_reward(base: str = "cyber") -> dict:
    """搜索的起点和比较的基准：第一次是视频版的赛博猴，第二次是少动猴（不随网页上的默认方案变）。"""
    return rl.knob_values(rl.PRESETS[base])


def _key(reward: dict) -> tuple:
    return tuple(round(float(reward[k]), 6) for k in rl.KNOB_KEYS)


# ---------------------------------------------------------------- 数据 ----

def load(symbols, end=None, cache: str | None = None) -> dict:
    """取行情（和网页上的强化学习一样：截止 end 的 10 年日线）。返回 {代码: (BacktestSpec, 准备好的行情)}。"""
    data = {}
    if cache and os.path.exists(cache):
        with open(cache, "rb") as fh:
            data = pickle.load(fh)
    changed = False
    for s in symbols:
        if s not in data or data[s][0].end != rl.backtest_spec(rl.RLSpec(symbol=s, end=end)).end:
            bt = rl.backtest_spec(rl.RLSpec(symbol=s, end=end))
            data[s] = (bt, _prepare(bt, rl.WARMUP_BARS))
            changed = True
    if cache and changed:
        with open(cache, "wb") as fh:
            pickle.dump(data, fh)
    return {s: data[s] for s in symbols}


def windows(prep, folds=None) -> list[tuple[int, int]]:
    """各段验证在 K 线上的位置 (第一根, 最后一根)，都在训练期以内。"""
    folds = FOLDS if folds is None else folds
    n = prep.i1 - prep.i0 + 1
    split = rl.split_index(prep, TRAIN_RATIO)
    return [(prep.i0 + int(n * a), min(prep.i0 + int(n * b), split) - 1) for a, b in folds]


# ---------------------------------------------------------------- 打分 ----

def _path(env, policy: list[int], span: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    """按策略表操作（从空仓开始），每天的账户收益（扣真实费用）和是否持仓。和 rl._policy_return 同一套算法。"""
    market, close, xp, ret = env.market, env.close, env.exec_px, env.ret
    holding, entry = 0, 0.0
    daily, pos = [], []
    for t in range(span[0], span[1] + 1):
        a = policy[market[t] * rl.N_POS + rl._pos_state(holding, close[t], entry)]
        g = 1.0
        if a:
            if not holding:
                g *= 1.0 - env.buy_cost
                entry = xp[t]
            g *= 1.0 + ret[t]
        elif holding:
            g *= 1.0 - env.sell_cost
        holding = a
        daily.append(g - 1.0)
        pos.append(a)
    return np.array(daily), np.array(pos, dtype=float)


def _stats(daily: np.ndarray, pos: np.ndarray, ppy: int) -> dict:
    sd = float(daily.std(ddof=1)) if len(daily) > 2 else 0.0
    equity = np.cumprod(1.0 + daily)
    peak = np.maximum.accumulate(np.concatenate([[1.0], equity]))[1:]
    switches = float(np.abs(np.diff(np.concatenate([[0.0], pos]))).sum()) / len(pos)
    return {"sharpe": float(daily.mean()) / sd * math.sqrt(ppy) if sd > 1e-12 else 0.0,   # 一直空仓算 0
            "return_pct": float(equity[-1] - 1.0) * 100, "mdd_pct": float((equity / peak - 1.0).min()) * 100,
            "exposure_pct": float(pos.mean()) * 100, "switches": switches * 100}


def _random_positions(rng: np.random.Generator, count: int, length: int, exposure: float, switches: float
                      ) -> np.ndarray:
    """一群随机按键的猴子每天是否持仓（和 rl._random_targets 同一套参数，一次算一群；开局按持仓比例决定在不在场内）。"""
    e = min(max(exposure, 1 - rl.RANDOM_CAP), rl.RANDOM_CAP)
    s = min(max(switches, 1 / 250), 0.5)
    p_on, p_off = min(1.0, s / (2 * (1 - e))), min(1.0, s / (2 * e))
    state = rng.random(count) < e
    u = rng.random((count, length))
    pos = np.zeros(u.shape, dtype=bool)
    for k in range(length):
        state = np.where(state, u[:, k] >= p_off, u[:, k] < p_on)
        pos[:, k] = state
    return pos


def _random_returns(seed: int, ret: np.ndarray, exposure: float, switches: float, buy_c: float, sell_c: float,
                    count: int = RANDOM) -> np.ndarray:
    """随机猴子各自的累计收益（%，扣真实费用）。每组旋钮用同一批随机数，比较才公平。"""
    pos = _random_positions(np.random.default_rng(seed), count, len(ret), exposure, switches)
    prev = np.concatenate([np.zeros((count, 1), dtype=bool), pos[:, :-1]], axis=1)
    g = (np.where(pos, 1.0 + ret, 1.0) * np.where(pos & ~prev, 1.0 - buy_c, 1.0)
         * np.where(prev & ~pos, 1.0 - sell_c, 1.0))
    return (g.prod(axis=1) - 1.0) * 100


def fold_env(prep, v0: int, v1: int):
    """第 v0 根之前训练、[v0, v1] 验证：返回 (环境, 训练用的区间, 验证用的区间)。"""
    df, cfg = prep.hist.df, prep.cfg
    horizon = 2 if cfg.execution == "next_open" else 1
    feats = rl._features(df)
    env, _ = rl._build_env(df, feats, (prep.i0, v0 - 1), cfg.execution, rl._side_costs(cfg.rules, cfg.slippage))
    ok = np.isfinite(feats[:, :2]).all(axis=1)
    ta = next((t for t in range(prep.i0, v0) if ok[t]), v0)
    return env, (ta, v0 - 1 - horizon), (v0, v1 - horizon)


def train_vote(env, preset: rl.Preset, span, episodes: int, monkeys: int, seed: int) -> list[int]:
    pols = [rl._greedy(rl._train(env, preset, span, episodes, seed * 1000 + k, set(), span)[0])
            for k in range(monkeys)]
    return [1 if sum(p[s] for p in pols) * 2 > monkeys else 0 for s in range(rl.N_STATES)]


def score_window(prep, v0: int, v1: int, rewards: list[dict], episodes: int = EPISODES, monkeys: int = MONKEYS,
                 seed: int = SEED) -> tuple[dict, list[dict]]:
    """一段验证上，每组旋钮的成绩；外加同期买入持有的成绩。"""
    env, train, val = fold_env(prep, v0, v1)
    ppy = prep.cfg.rules.periods_per_year
    ret = np.asarray(env.ret[val[0]:val[1] + 1])
    bh = _stats(ret, np.ones(len(ret)), ppy)
    rows = []
    for reward in rewards:
        vote = train_vote(env, rl.Preset("search", "", "", "", **reward), train, episodes, monkeys, seed)
        daily, pos = _path(env, vote, val)
        st = _stats(daily, pos, ppy)
        if st["exposure_pct"] >= 1:                     # 一笔不买时，跟随机猴子比没有意义
            rand = _random_returns(seed + 99_991, ret, st["exposure_pct"] / 100, st["switches"] / 100,
                                   env.buy_cost, env.sell_cost)
            st["beat_pct"] = float((rand < st["return_pct"]).mean()) * 100
        else:
            st["beat_pct"] = None
        rows.append(st)
    return bh, rows


def _job(args):
    sym, prep, w, (v0, v1), rewards, episodes, monkeys, seed = args
    bh, rows = score_window(prep, v0, v1, rewards, episodes, monkeys, seed)
    return sym, w, seed, bh, rows


def evaluate(data: dict, rewards: list[dict], workers: int = 1, *, episodes: int = EPISODES,
             monkeys: int = MONKEYS, seeds: tuple = (SEED,), folds=None, log=None) -> dict:
    """所有「股票 × 验证段 × 随机种子」上算每组旋钮。

    返回 {"windows": [(股票, 第几段, 种子)...], "bh": [...], "rows": {旋钮: [每一项的成绩]}}。"""
    wins = [(s, w, span, sd) for s, (_, prep) in data.items() for w, span in enumerate(windows(prep, folds))
            for sd in seeds]
    jobs = [(s, data[s][1], w, span, rewards[i:i + CHUNK], episodes, monkeys, sd)
            for s, w, span, sd in wins for i in range(0, len(rewards), CHUNK)]
    index = {(s, w, sd): k for k, (s, w, _, sd) in enumerate(wins)}
    bh = [None] * len(wins)
    parts: dict[tuple, list] = {}
    t0, done = time.time(), 0
    pool = ProcessPoolExecutor(workers) if workers > 1 else None
    try:
        results = pool.map(_job, jobs) if pool else map(_job, jobs)
        for (s, w, sd, b, rows), job in zip(results, jobs):
            k = index[(s, w, sd)]
            bh[k] = b
            parts.setdefault(k, []).extend(rows)
            done += 1
            if log and (done % max(1, len(jobs) // 20) == 0 or done == len(jobs)):
                log(f"  {done}/{len(jobs)} 个任务，{time.time() - t0:.0f} 秒")
    finally:
        if pool:
            pool.shutdown()
    rows = {_key(r): [parts[k][i] for k in range(len(wins))] for i, r in enumerate(rewards)}
    return {"windows": [(s, w, sd) for s, w, _, sd in wins], "bh": bh, "rows": rows}


def summarize(ev: dict, reward: dict) -> dict:
    rows, bh = ev["rows"][_key(reward)], ev["bh"]
    beats = [r["beat_pct"] for r in rows if r["beat_pct"] is not None]
    return {
        "reward": dict(reward),
        "score": float(np.mean([r["sharpe"] for r in rows])),
        "median_sharpe": float(np.median([r["sharpe"] for r in rows])),
        "beat_bh_pct": float(np.mean([r["sharpe"] > b["sharpe"] for r, b in zip(rows, bh)])) * 100,
        "excess_return_pct": float(np.mean([r["return_pct"] - b["return_pct"] for r, b in zip(rows, bh)])),
        "mdd_pct": float(np.mean([r["mdd_pct"] for r in rows])),
        "exposure_pct": float(np.mean([r["exposure_pct"] for r in rows])),
        "switches": float(np.mean([r["switches"] for r in rows])),
        "beat_random_pct": float(np.mean(beats)) if beats else None,
        "beat_random_windows": len(beats),
    }


def paired(ev: dict, a: dict, b: dict, boot: int = BOOT, seed: int = 0) -> dict:
    """a 比 b 的夏普高多少：先在每只股票的各段、各种子上取平均，再按股票重抽样，给 90% 区间。"""
    ra, rb = ev["rows"][_key(a)], ev["rows"][_key(b)]
    per: dict[str, list] = {}
    for (s, *_), x, y in zip(ev["windows"], ra, rb):
        per.setdefault(s, []).append(x["sharpe"] - y["sharpe"])
    d = np.array([np.mean(v) for v in per.values()])
    rng = np.random.default_rng(seed)
    means = d[rng.integers(0, len(d), (boot, len(d)))].mean(axis=1)
    return {"diff": float(d.mean()), "low": float(np.percentile(means, 5)), "high": float(np.percentile(means, 95)),
            "stocks_better": int((d > 0).sum()), "stocks": len(d)}


# ---------------------------------------------------------------- 搜索 ----

def sweep_rewards(base: dict | None = None, sweep: dict | None = None) -> list[dict]:
    """单项搜索：从基准方案出发，一次只动一个旋钮。"""
    base = base_reward() if base is None else base
    out = {_key(base): base}
    for k, levels in (SWEEP if sweep is None else sweep).items():
        for v in levels:
            r = {**base, k: float(v)}
            out.setdefault(_key(r), r)
    return list(out.values())


def best_levels(ev: dict, top: int = TOP_LEVELS, base: dict | None = None, sweep: dict | None = None) -> dict:
    """单项搜索里每个旋钮最好的几档（其它旋钮保持基准方案的值）。"""
    base = base_reward() if base is None else base
    out = {}
    for k, levels in (SWEEP if sweep is None else sweep).items():
        scored = sorted(((summarize(ev, {**base, k: float(v)})["score"], float(v)) for v in levels), reverse=True)
        out[k] = sorted(v for _, v in scored[:top])
    return out


def grid_rewards(levels: dict, base: dict | None = None) -> list[dict]:
    """组合搜索：把每个旋钮的几档组合起来；没列出的旋钮取基准方案的值。"""
    keys, base = list(levels), (base_reward() if base is None else base)
    return [{**base, **dict(zip(keys, combo))} for combo in itertools.product(*[levels[k] for k in keys])]


def search(data: dict, workers: int = 1, episodes: int = EPISODES, monkeys: int = MONKEYS, seed: int = SEED,
           log=None, state: dict | None = None, save=None, *, base: str = "cyber", sweep: dict | None = None,
           folds=None, seeds: tuple | None = None) -> dict:
    """单项搜索 + 组合搜索，只用训练期里的验证段。返回各组旋钮的成绩（按平均夏普从高到低）、单项冠军和组合冠军。

    state：上次没跑完时存下的成绩（同样的股票和设置），算过的旋钮不再重算；save(state)：每步算完调用一次。"""
    ev = state or {"windows": None, "bh": None, "rows": {}}
    base_r = base_reward(base)
    seeds = seeds or (seed,)
    n_folds = len(FOLDS if folds is None else folds)

    def run(rewards: list[dict]) -> None:
        todo = [r for r in rewards if _key(r) not in ev["rows"]]
        if log:
            log(f"  其中 {len(rewards) - len(todo)} 组上次已经算过")
        if todo:
            part = evaluate(data, todo, workers, episodes=episodes, monkeys=monkeys, seeds=seeds, folds=folds,
                            log=log)
            ev["windows"], ev["bh"] = part["windows"], part["bh"]
            ev["rows"].update(part["rows"])
            if save:
                save(ev)

    first = sweep_rewards(base_r, sweep)
    if log:
        log(f"单项搜索：{len(first)} 组旋钮 × {len(data)} 只股票 × {n_folds} 段验证 × {len(seeds)} 个种子")
    run(first)
    first_best = max((summarize(ev, r) for r in first), key=lambda r: r["score"])["reward"]
    levels = best_levels(ev, TOP_LEVELS, base_r, sweep)
    second = grid_rewards(levels, base_r)
    if log:
        log("组合搜索各旋钮取的档：" + "；".join(f"{k} {v}" for k, v in levels.items()))
        log(f"组合搜索：{len(second)} 组旋钮")
    run(second)
    table = sorted((summarize(ev, dict(zip(rl.KNOB_KEYS, k))) for k in ev["rows"]), key=lambda r: -r["score"])
    best = table[0]["reward"]
    return {"evaluation": ev, "levels": levels, "table": table, "best": best, "first_best": first_best,
            "vs_default": paired(ev, best, base_r), "first_vs_default": paired(ev, first_best, base_r)}


# ---------------------------------------------------------------- 检验 ----

def _sharpe_from(values: list[float], initial: float, ppy: int) -> float:
    full = np.concatenate([[initial], np.asarray(values, dtype=float)])
    r = full[1:] / full[:-1] - 1.0
    sd = float(r.std(ddof=1))
    return float(r.mean()) / sd * math.sqrt(ppy) if sd > 1e-12 else 0.0


def _test_job(args):
    sym, bt, prep, reward, tag, seed = args
    preset = rl.custom_preset(reward)
    try:
        r = rl.run_prepared(prep, bt, preset, EPISODES, MONKEYS, seed, TRAIN_RATIO)
    except BacktestError as exc:
        return sym, tag, seed, {"error": str(exc)}
    t, ppy, cap = r["test"], prep.cfg.rules.periods_per_year, r["settings"]["initial_capital"]
    v = r["vote"]
    return sym, tag, seed, {
        "name": r["name"],
        "test_period": r["test_period"],
        "return_pct": v["test"]["total_return_pct"], "bh_return_pct": v["test"]["benchmark_return_pct"],
        "sharpe": _sharpe_from(t["series"]["equity"], cap, ppy),
        "bh_sharpe": _sharpe_from(t["series"]["benchmark"], cap, ppy),
        "mdd_pct": v["test"]["max_drawdown_pct"], "bh_mdd_pct": v["test"]["benchmark_max_drawdown_pct"],
        "exposure_pct": v["test"]["exposure_pct"], "trades": v["test"]["trades"],
        "fees_pct": t["fees"] / cap * 100,
        "train_return_pct": v["train"]["total_return_pct"],
        "beat_random_pct": r["random"]["beat_pct"] if (v["test"]["exposure_pct"] or 0) >= 1 else None,
    }


_AVERAGED = ("return_pct", "bh_return_pct", "sharpe", "bh_sharpe", "mdd_pct", "bh_mdd_pct", "exposure_pct",
             "trades", "fees_pct", "train_return_pct")


def _average(rows: dict) -> dict:
    """同一只股票、同一组旋钮，几个随机种子的结果取平均（各种子的明细放在 seeds 里）。"""
    bad = [r for r in rows.values() if "error" in r]
    if bad:
        return bad[0]
    first = next(iter(rows.values()))
    out = {"name": first["name"], "test_period": first["test_period"]}
    for k in _AVERAGED:
        out[k] = float(np.mean([r[k] for r in rows.values()]))
    beats = [r["beat_random_pct"] for r in rows.values() if r["beat_random_pct"] is not None]
    out["beat_random_pct"] = float(np.mean(beats)) if beats else None
    out["seeds_never_bought"] = sum(r["trades"] == 0 for r in rows.values())
    out["seeds"] = {str(sd): r for sd, r in rows.items()}
    return out


def final_test(data: dict, rewards: dict[str, dict], workers: int = 1, seeds: tuple = (SEED,)) -> dict:
    """选定之后，按网页上的完整流程在测试期上跑。rewards：{名字: 旋钮}；几个种子取平均。"""
    jobs = [(s, bt, prep, reward, tag, sd) for s, (bt, prep) in data.items() for tag, reward in rewards.items()
            for sd in seeds]
    raw: dict[tuple, dict] = {}
    pool = ProcessPoolExecutor(workers) if workers > 1 else None
    try:
        for sym, tag, sd, row in (pool.map(_test_job, jobs) if pool else map(_test_job, jobs)):
            raw.setdefault((sym, tag), {})[sd] = row
    finally:
        if pool:
            pool.shutdown()
    out: dict[str, dict] = {}
    for (sym, tag), rows in raw.items():
        out.setdefault(sym, {})[tag] = _average(rows)
    return out


def test_summary(rows: dict, symbols, tag: str) -> dict:
    ok = [rows[s][tag] for s in symbols if "error" not in rows[s][tag]]
    beats = [r["beat_random_pct"] for r in ok if r["beat_random_pct"] is not None]
    return {
        "stocks": len(ok),
        "sharpe": float(np.mean([r["sharpe"] for r in ok])),
        "bh_sharpe": float(np.mean([r["bh_sharpe"] for r in ok])),
        "median_return_pct": float(np.median([r["return_pct"] for r in ok])),
        "bh_median_return_pct": float(np.median([r["bh_return_pct"] for r in ok])),
        "beat_bh_sharpe": sum(r["sharpe"] > r["bh_sharpe"] for r in ok),
        "beat_bh_return": sum(r["return_pct"] > r["bh_return_pct"] for r in ok),
        "mdd_pct": float(np.mean([r["mdd_pct"] for r in ok])),
        "bh_mdd_pct": float(np.mean([r["bh_mdd_pct"] for r in ok])),
        "exposure_pct": float(np.mean([r["exposure_pct"] for r in ok])),
        "trades": float(np.mean([r["trades"] for r in ok])),
        "fees_pct": float(np.mean([r["fees_pct"] for r in ok])),
        "beat_random_pct": float(np.mean(beats)) if beats else None,
        "never_bought": sum(r["seeds_never_bought"] == len(r["seeds"]) for r in ok),   # 每个种子都一股没买
    }


def paired_test(rows: dict, symbols, a: str, b: str, boot: int = BOOT, seed: int = 0) -> dict:
    """测试期上 a 比 b 的夏普高多少（每只股票先在各种子上取平均），按股票重抽样给 90% 区间。"""
    d = np.array([rows[s][a]["sharpe"] - rows[s][b]["sharpe"] for s in symbols
                  if "error" not in rows[s][a] and "error" not in rows[s][b]])
    rng = np.random.default_rng(seed)
    means = d[rng.integers(0, len(d), (boot, len(d)))].mean(axis=1)
    return {"diff": float(d.mean()), "low": float(np.percentile(means, 5)), "high": float(np.percentile(means, 95)),
            "stocks_better": int((d > 0).sum()), "stocks": len(d)}


# ---------------------------------------------------------------- 命令行 ----

def _fmt_reward(r: dict) -> str:
    return " ".join(f"{k}={r[k]:g}" for k in rl.KNOB_KEYS)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="给强化学习的猴子挑奖惩规则（训练期内滚动验证，测试期最后才看）")
    ap.add_argument("--round", type=int, default=max(ROUNDS), choices=sorted(ROUNDS),
                    help="第几次调参的设置（见 ROUNDS），默认最近一次")
    ap.add_argument("--end", help="行情截止日期 YYYY-MM-DD，默认用那一次调参的日期，结果才能复现")
    ap.add_argument("--cache", help="行情缓存文件（pickle），有就读、没有就取完存下来")
    ap.add_argument("--out", default="rl_tune.json", help="完整结果写到哪个 JSON 文件")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    a = ap.parse_args(argv)
    rd = ROUNDS[a.round]
    end = a.end or rd.end
    say = lambda s: print(s, flush=True)  # noqa: E731
    data = load(rd.tune + rd.holdout, end, a.cache)
    tune = {s: data[s] for s in rd.tune}
    # 中途存档：同样的股票、日期、旋钮和训练设置才接着用
    meta = {"round": rd.no, "end": end, "knobs": rl.KNOB_KEYS, "symbols": rd.tune, "folds": rd.folds,
            "seeds": rd.seeds, "episodes": EPISODES, "monkeys": MONKEYS,
            "bars": [data[s][1].i1 - data[s][1].i0 for s in rd.tune]}
    state_path = a.out + ".state.pkl"
    state = None
    if os.path.exists(state_path):
        with open(state_path, "rb") as fh:
            saved = pickle.load(fh)
        if saved.get("meta") == meta:
            state = saved["ev"]
            say(f"接着上次的存档算（{len(state['rows'])} 组旋钮已算过）：{state_path}")

    def save(ev: dict) -> None:
        with open(state_path, "wb") as fh:
            pickle.dump({"meta": meta, "ev": ev}, fh)

    say(f"第 {rd.no} 次调参：从「{rl.PRESETS[rd.base].title}」出发，行情截止 {end}")
    res = search(tune, a.workers, log=say, state=state, save=save, base=rd.base, sweep=rd.sweep, folds=rd.folds,
                 seeds=rd.seeds)
    say("\n验证期平均夏普最高的 10 组：")
    for row in res["table"][:10]:
        say(f"  {row['score']:+.3f}  持仓 {row['exposure_pct']:5.1f}%  跑赢随机 {row['beat_random_pct'] or 0:5.1f}%  "
            f"{_fmt_reward(row['reward'])}")
    base = base_reward(rd.base)
    default_row = summarize(res["evaluation"], base)
    say(f"基准方案（{rl.PRESETS[rd.base].title}）：{default_row['score']:+.3f}")
    for name, key in (("单项冠军", "first"), ("组合冠军", "")):
        vs = res[f"{key}_vs_default" if key else "vs_default"]
        say(f"{name}（{_fmt_reward(res['first_best'] if key else res['best'])}）比基准高 {vs['diff']:+.3f}"
            f"（90% 区间 {vs['low']:+.3f} ~ {vs['high']:+.3f}，{vs['stocks_better']}/{vs['stocks']} 只股票更好）")
    # 测试期只在这里看：基准方案、单项冠军（一次只动一个旋钮）、组合冠军
    cands = {"default": base, "first_best": res["first_best"], "best": res["best"]}
    tests = final_test(data, cands, a.workers, rd.test_seeds)
    summary, versus = {}, {}
    for group, syms in (("tune", rd.tune), ("holdout", rd.holdout)):
        summary[group] = {tag: test_summary(tests, syms, tag) for tag in cands}
        versus[group] = {tag: paired_test(tests, syms, tag, "default") for tag in ("first_best", "best")}
        for tag in cands:
            t = summary[group][tag]
            say(f"测试期 {group:7s} {tag:10s}：夏普 {t['sharpe']:+.2f}（买入持有 {t['bh_sharpe']:+.2f}），"
                f"收益中位数 {t['median_return_pct']:+.1f}%（买入持有 {t['bh_median_return_pct']:+.1f}%），"
                f"夏普跑赢买入持有 {t['beat_bh_sharpe']}/{t['stocks']}，持仓 {t['exposure_pct']:.0f}%，"
                f"交易 {t['trades']:.1f} 笔")
        for tag, vs in versus[group].items():
            say(f"测试期 {group:7s} {tag} 比基准高 {vs['diff']:+.3f}（90% 区间 {vs['low']:+.3f} ~ {vs['high']:+.3f}，"
                f"{vs['stocks_better']}/{vs['stocks']} 只更好）")
    out = {"round": rd.no, "end": end, "base": rd.base, "tune_symbols": rd.tune, "holdout_symbols": rd.holdout,
           "settings": {"folds": rd.folds, "seeds": rd.seeds, "test_seeds": rd.test_seeds, "train_ratio": TRAIN_RATIO,
                        "episodes": EPISODES, "monkeys": MONKEYS, "sweep": rd.sweep, "top_levels": TOP_LEVELS},
           "levels": res["levels"], "table": res["table"], "best": res["best"], "first_best": res["first_best"],
           "default": default_row, "vs_default": res["vs_default"], "first_vs_default": res["first_vs_default"],
           "test": tests, "test_summary": summary, "test_vs_default": versus}
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    say(f"完整结果：{a.out}")


if __name__ == "__main__":
    main()
