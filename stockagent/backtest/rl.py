"""强化学习实验："猴子学炒股"。

在一只股票的历史日线上训练几只智能体（"猴子"），让它们靠奖惩自己学会什么时候持有、什么时候空仓，
再拿一段它们没见过的行情检验。算法是表格 Q-learning，只用 numpy 和标准库，不需要深度学习框架。

和科普视频《我拉个猴子让他学炒股》对应的设计：
- 猴子看到的（状态）：20 日涨跌（趋势）、5 日涨跌（短期）、成交量 / 20 日均量（量能），各分三档；
  再加上自己的持仓状态：空仓 / 持仓赚钱 / 持仓小亏 / 持仓亏损超过 4%（红线）。
  分档界限只用训练期的数据确定；测试期的数据不参与训练的任何环节。
- 两个按钮（动作）：持有 / 空仓。收盘后决定，按回测设置的成交方式执行（默认次日开盘）。
- 奖惩：几种方案见 PRESETS，包括视频里会"学坏"的规则，方便对照着看；也可以自己调 KNOBS 里的几个旋钮
  （preset="custom"）。各旋钮怎么调最合适，是用 rl_tune.py 在一篮子股票的训练期里挑出来的。
- 检验：几只猴子多数表决出最终策略，交给回测引擎按真实规则撮合（手续费、滑点、T+1、涨跌停）；
  再让一群随机按键的猴子以差不多的频率买卖，看它是不是比瞎按强。
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import engine, metrics
from ..server.quant import records
from .runner import BacktestError, BacktestSpec, _as_date, _package, _prepare

TREND_DAYS, SHORT_DAYS, VOLUME_DAYS = 20, 5, 20
WARMUP_BARS = 30                     # 特征需要的预热 K 线
LEVELS = 3
N_MARKET = LEVELS ** 3               # 27 种行情
POS_STATES = ("空仓", "持仓·赚钱", "持仓·小亏", "持仓·亏超4%")
N_POS = len(POS_STATES)
N_STATES = N_MARKET * N_POS
RED_LINE = 0.04                      # 持仓亏损的"红线"（视频：回撤超 4% 重罚）
GAMMA = 0.9                          # 对未来奖惩的看重程度
SHARPE_ETA = 0.01                    # 夏普式奖惩：账户收益的均值和波动按大约最近 100 天滚动估计
SHARPE_FLOOR = 0.25                  # 账户波动的估计值最低按股票波动的 1/4 算，免得长期空仓后一买入奖惩就爆掉
ALPHA_POWER = 0.7                    # 学习率：某个状态下某个键第 n 次更新时用 1/n^0.7，越练越稳
ALPHA_MIN = 0.001                    # （固定学习率会让 Q 表一直被每天的噪声带着跑，在真实行情上学不到东西）
RATE_TABLE = 20_000
EPS_END, EPS_DECAY = 0.05, 0.7       # 随机乱按的概率从 1 线性降到 0.05，用掉前 70% 的训练轮数
MIN_TRAIN_BARS, MIN_TEST_BARS = 250, 60
MAX_STEPS = 4_000_000                # 训练总步数上限（轮数 × 训练天数 × 猴子数），大约十几秒
CHECKPOINTS = 30                     # 学习曲线取多少个点
RANDOM_MONKEYS = 50
RANDOM_CAP = 0.995                    # 随机猴子的持仓比例最多按 99.5% 算（再高就和一直拿着分不开了）
DEFAULT_YEARS = 10
_LOCK = threading.Lock()             # 训练很吃 CPU，同一时间只跑一个

FEATURES = (
    {"key": "trend", "name": "20 日涨跌", "short": "20日", "levels": ("低", "中", "高"), "pct": True},
    {"key": "short", "name": "5 日涨跌", "short": "5日", "levels": ("低", "中", "高"), "pct": True},
    {"key": "volume", "name": "量能（成交量 ÷ 20 日均量）", "short": "", "levels": ("缩量", "平量", "放量"),
     "pct": False},
)


@dataclass(frozen=True)
class Preset:
    id: str
    title: str
    summary: str             # 奖惩规则，一句话
    lesson: str              # 对应视频里的哪一段、结果里该看什么
    realized: bool = False   # True：只在卖出时按这笔交易的盈亏奖惩；False：每天按账户涨跌结算
    cost_mult: float = 1.0   # 训练时手续费和滑点按几倍算（0 = 假装不花钱；检验时一律按真实规则扣）
    loss_mult: float = 1.0   # 亏损的惩罚是同样幅度盈利奖励的几倍
    red_mult: float = 1.0    # 持仓亏损超过红线还继续拿着，再亏时惩罚再乘几倍（1 表示不加罚）
    risk: float = 0.0        # 波动惩罚：持仓时每天再扣 系数 × 涨跌幅²（和收益一样 ×100 计分）
    miss: float = 0.0        # 踏空惩罚：空仓时股票涨了，涨 1% 罚几分
    gamma: float = GAMMA     # 对未来奖惩的看重程度
    sharpe: float = 0.0      # 1：每天按账户夏普比率的变化奖惩（微分夏普比率）；0：按账户涨跌


# 淡定猴、少动猴和验证期冠军的数值来自 rl_tune.py 的两次搜索（2026-11-27、11-30），过程和数字见 README「哪种奖惩最合适」
PRESETS: dict[str, Preset] = {p.id: p for p in (
    Preset("steady", "淡定猴（默认）",
           "和少动猴一样训练时把手续费和滑点按 8 倍算、逼它少买卖；但持仓亏损超过 4% 也不加倍罚，不急着割肉。",
           "第二次调奖惩挑出来的：在 16 只从没用过的股票上检验，测试期夏普比率 0.42，少动猴 0.32，买入持有 0.75。"
           "4% 的红线对股票太紧，平常的波动就会碰到，卖了又得买回来；去掉它多数年份更好，只在 2022 年那样一路下跌时稍差。",
           cost_mult=8.0),
    Preset("calm", "少动猴",
           "和赛博猴一样每天按账户涨跌给奖惩、持仓亏损超过 4% 还不卖再亏加倍罚；"
           "但训练时把手续费和滑点按 8 倍算，逼它少买卖。",
           "第一次调奖惩挑出来的：22 只股票三年的测试期里，交易从 100 多笔降到 10 笔左右，手续费从初始资金的"
           "一成多降到 0.3%，夏普比率从 0.1 左右升到 0.3 多。跟随机猴子比只是一半对一半——省下的是手续费，"
           "不是学会了择时。",
           red_mult=2.0, cost_mult=8.0),
    Preset("cyber", "赛博猴（视频版）",
           "每天按账户涨跌给奖惩（赚 1% 奖 1 分，亏 1% 罚 1 分），买卖扣手续费和滑点；"
           "持仓亏损超过 4% 还不卖，再亏就加倍罚。",
           "视频最后的改法：每天盯住真实盈亏、算上交易成本、回撤超线重罚。实测它买卖太勤，"
           "三年测试期平均交易 100 多笔，看看手续费。",
           red_mult=2.0),
    Preset("champion", "验证期冠军",
           "亏 1% 罚 2 分（赚 1% 奖 1 分），不设红线；买卖按 8 倍成本罚；空仓时股票涨了也罚（涨 1% 罚 0.5 分）；"
           "看得更远（0.98）。",
           "调参过拟合的样子：96 组奖惩里按验证期挑出的第一名。验证期那几年多在下跌，它学会了少买，占了便宜；"
           "测试期多数在涨，22 只股票里有 14 只它一股没买。看看持仓时间和同期买入持有。",
           loss_mult=2.0, cost_mult=8.0, miss=0.5, gamma=0.98),
    Preset("realized", "只在卖出时结算",
           "卖出时这笔交易赚了奖 1 根香蕉、亏了电 1 下；没卖出去的浮亏不算。",
           "视频里被钻了空子的旧规则：猴子会学成赚一点就跑、亏了死扛（奖励作弊）。"
           "看看亏损的交易是不是拿得比赚钱的久。",
           realized=True),
    Preset("free", "不计交易成本",
           "每天按账户涨跌给奖惩，但训练时假装买卖不花钱。",
           "视频里狂拍按钮的那只：训练时不算手续费，检验时按真实费用一扣就露馅。看看交易次数和手续费。",
           cost_mult=0.0),
    Preset("scared", "亏损重罚",
           "每天按账户涨跌给奖惩，但亏 1% 的惩罚是赚 1% 奖励的 10 倍。",
           "视频里第 300 天的那只：罚得太狠，干脆不买，空仓收益 0%。看看持仓时间。",
           loss_mult=10.0),
)}
DEFAULT_PRESET = "steady"

# 自定义奖惩（preset="custom"）能调的旋钮；没给的取默认方案（赛博猴）的值
KNOBS = (
    {"key": "sharpe", "name": "奖惩依据", "min": 0.0, "max": 1.0, "step": 1.0,
     "choices": [[0.0, "账户涨跌"], [1.0, "夏普比率的变化"]],
     "help": "账户涨跌：赚 1% 奖 1 分。夏普比率的变化：每天看这一天让账户的夏普比率（收益 ÷ 波动）变好还是变差，就是视频里说的「把奖励改成长期夏普」。其它旋钮在两种依据下都起作用。"},
    {"key": "loss_mult", "name": "亏损惩罚", "min": 0.5, "max": 20.0, "step": 0.05,
     "help": "亏 1% 罚几分（赚 1% 奖 1 分）。大于 1 就是更怕亏，太大会干脆不买。"},
    {"key": "red_mult", "name": "红线加罚", "min": 1.0, "max": 10.0, "step": 0.5,
     "help": "持仓亏损超过 4% 还不卖，再亏时惩罚再乘几倍；1 表示不加罚。"},
    {"key": "cost_mult", "name": "成本倍数", "min": 0.0, "max": 20.0, "step": 0.5,
     "help": "训练时把手续费和滑点按几倍算，越大越不爱买卖；0 表示假装不花钱。检验时一律按真实费用。"},
    {"key": "risk", "name": "波动惩罚", "min": 0.0, "max": 20.0, "step": 0.5,
     "help": "持仓时每天再按涨跌幅的平方扣分，越大越怕大起大落；0 表示不罚。"},
    {"key": "miss", "name": "踏空惩罚", "min": 0.0, "max": 2.0, "step": 0.05,
     "help": "空仓时股票涨了，涨 1% 罚几分。越大越怕错过上涨，太大就会一直拿着。"},
    {"key": "gamma", "name": "眼光长短", "min": 0.0, "max": 0.99, "step": 0.01,
     "help": "对以后的奖惩看重多少：0 只看下一天，越接近 1 看得越远。"},
)
KNOB_KEYS = tuple(k["key"] for k in KNOBS)


def knob_values(p: Preset) -> dict:
    return {k: getattr(p, k) for k in KNOB_KEYS}


def reward_text(p: Preset) -> str:
    """把一组旋钮写成一句人话。"""
    if p.realized:
        return f"卖出时这笔交易赚了奖 1 分、亏了罚 {p.loss_mult:g} 分；没卖出去的浮亏不算。"
    if p.sharpe:
        parts = ["每天看这一天让账户的夏普比率（收益 ÷ 波动）变好还是变差来奖惩"
                 + (f"，变差时罚 {p.loss_mult:g} 倍" if p.loss_mult != 1 else "")]
    else:
        parts = [f"每天按账户涨跌给奖惩：赚 1% 奖 1 分，亏 1% 罚 {p.loss_mult:g} 分"]
    if p.cost_mult == 0:
        parts.append("训练时假装买卖不花钱")
    elif p.cost_mult == 1:
        parts.append("买卖扣手续费和滑点")
    else:
        parts.append(f"买卖按 {p.cost_mult:g} 倍的手续费和滑点罚")
    if p.red_mult > 1:
        parts.append(f"持仓亏损超过 4% 还不卖，再亏时罚 {p.red_mult:g} 倍")
    if p.risk > 0:
        parts.append(f"持仓时按波动扣分（涨跌 3% 的一天扣 {p.risk * 0.09:.2g} 分）")
    if p.miss > 0:
        parts.append(f"空仓时股票涨了也罚（涨 1% 罚 {p.miss:g} 分）")
    if p.gamma != GAMMA:
        parts.append(f"对以后奖惩的看重程度 {p.gamma:g}（默认 {GAMMA:g}）")
    return "；".join(parts) + "。"


CUSTOM_LESSON = ("自己调的奖惩规则。看测试期（猴子没见过的行情）有没有比默认方案、买入持有和随机猴子好；"
                 "在一只股票上反复调出来的好结果，很可能只是碰巧。")


def custom_preset(reward: dict | None) -> Preset:
    """自定义奖惩：从默认方案出发，改给出的旋钮。"""
    if reward is not None and not isinstance(reward, dict):
        raise BacktestError("自定义奖惩 reward 应为对象，例如 {\"loss_mult\": 1.2}")
    values = knob_values(PRESETS[DEFAULT_PRESET])
    for key, v in (reward or {}).items():
        knob = next((k for k in KNOBS if k["key"] == key), None)
        if knob is None:
            raise BacktestError(f"不认识的奖惩旋钮 {key}，只能是 {'、'.join(KNOB_KEYS)}")
        try:
            x = float(v)
            if isinstance(v, bool) or not math.isfinite(x):
                raise ValueError
        except (TypeError, ValueError):
            raise BacktestError(f"{knob['name']}（{key}）应为数字") from None
        if not knob["min"] <= x <= knob["max"]:
            raise BacktestError(f"{knob['name']}（{key}）应在 {knob['min']:g} ~ {knob['max']:g} 之间")
        if "choices" in knob and x not in [c[0] for c in knob["choices"]]:
            raise BacktestError(f"{knob['name']}（{key}）只能是 "
                                + "、".join(f"{c[0]:g}（{c[1]}）" for c in knob["choices"]))
        values[key] = x
    draft = Preset("custom", "自定义奖惩", "", CUSTOM_LESSON, **values)
    return Preset("custom", "自定义奖惩", reward_text(draft), CUSTOM_LESSON, **values)


def presets_public() -> list[dict]:
    return [{"id": p.id, "title": p.title, "summary": p.summary, "lesson": p.lesson, "realized": p.realized,
             "default": p.id == DEFAULT_PRESET, "reward": knob_values(p)} for p in PRESETS.values()]


def custom_public() -> dict:
    return {"id": "custom", "title": "自定义奖惩", "lesson": CUSTOM_LESSON, "knobs": [dict(k) for k in KNOBS]}


@dataclass
class RLSpec:
    symbol: str
    preset: str = DEFAULT_PRESET          # PRESETS 里的方案，或 "custom"（用 reward 里的旋钮）
    reward: dict | None = None            # 自定义奖惩：{旋钮: 值}，见 KNOBS；没给的取默认方案的值
    start: date | str | None = None       # 默认 10 年前：强化学习需要尽量长的训练样本
    end: date | str | None = None
    train_ratio: float = 0.7              # 前 70% 的时间训练，后 30% 检验
    episodes: int = 150                   # 每只猴子把训练期从头到尾练多少遍
    monkeys: int = 5
    seed: int = 7
    initial_capital: float | None = None
    execution: str = "next_open"
    slippage_pct: float = 0.05
    commission_rate_pct: float | None = None


# ---------------------------------------------------------------- 环境 ----

@dataclass
class _Env:
    market: list[int]       # 每根 K 线收盘时的行情状态（0~26），只用到当根及之前的数据
    close: list[float]      # 复权收盘价：算持仓盈亏用，决策当时就知道
    exec_px: list[float]    # 第 t 根收盘后做的决定在哪个价成交（次日开盘或当日收盘）
    ret: list[float]        # 第 t 根做的决定，从成交到下一次成交之间的收益
    buy_cost: float         # 买入一次的成本（占成交额的比例）
    sell_cost: float


def _features(df: pd.DataFrame) -> np.ndarray:
    """每根 K 线的三个特征（只用当根及之前的数据），预热期为 NaN。"""
    c = df["close"].to_numpy(dtype=float)
    v = df["volume"].to_numpy(dtype=float)
    out = np.full((len(c), 3), np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        if len(c) > TREND_DAYS:
            out[TREND_DAYS:, 0] = c[TREND_DAYS:] / c[:-TREND_DAYS] - 1.0
        if len(c) > SHORT_DAYS:
            out[SHORT_DAYS:, 1] = c[SHORT_DAYS:] / c[:-SHORT_DAYS] - 1.0
        avg = pd.Series(v).rolling(VOLUME_DAYS, min_periods=VOLUME_DAYS).mean().to_numpy()
        ratio = np.where(avg > 0, v / avg, np.nan)
    ratio[~np.isfinite(ratio)] = np.nan
    out[:, 2] = ratio
    return out


def _edges(x: np.ndarray) -> tuple[float, float] | None:
    """三等分的分界（只用训练期的数据）。数据太少或没有区分度时返回 None，全部归到中间一档。"""
    x = x[np.isfinite(x)]
    if len(x) < 30:
        return None
    lo, hi = (float(v) for v in np.quantile(x, [1 / 3, 2 / 3]))
    return (lo, hi) if hi > lo else None


def _levels(x: np.ndarray, edges: tuple[float, float] | None) -> np.ndarray:
    out = np.ones(len(x), dtype=int)
    if edges is None:
        return out
    ok = np.isfinite(x)
    out[ok] = (x[ok] > edges[0]).astype(int) + (x[ok] > edges[1]).astype(int)
    return out


def _side_costs(rules, slippage: float) -> tuple[float, float]:
    common = rules.commission_rate + rules.other_fee_rate + slippage
    return common + rules.stamp_duty_buy, common + rules.stamp_duty_sell


def _build_env(df: pd.DataFrame, feats: np.ndarray, train: tuple[int, int], execution: str,
               costs: tuple[float, float]) -> tuple[_Env, list]:
    lo, hi = train
    edges = [_edges(feats[lo:hi + 1, k]) for k in range(3)]       # 分档界限只看训练期
    lv = [_levels(feats[:, k], edges[k]) for k in range(3)]
    market = (lv[0] * LEVELS * LEVELS + lv[1] * LEVELS + lv[2]).tolist()
    o = df["open"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    n = len(c)
    xp = np.full(n, np.nan)
    if execution == "next_open":
        xp[:-1] = o[1:]
    else:
        xp[:] = c
    ret = np.full(n, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        ret[:-1] = xp[1:] / xp[:-1] - 1.0
    env = _Env(market, c.tolist(), xp.tolist(), ret.tolist(), costs[0], costs[1])
    return env, edges


def _pos_state(holding: int, close: float, entry: float) -> int:
    if not holding:
        return 0
    g = close / entry - 1.0
    return 1 if g >= 0.0 else (2 if g > -RED_LINE else 3)


# ---------------------------------------------------------------- 训练 ----

def _greedy(q: list[float]) -> list[int]:
    """Q 表 → 每个状态按哪个键。两个键分不出高下（比如没见过的状态）时选空仓。"""
    return [1 if q[2 * s + 1] > q[2 * s] else 0 for s in range(N_STATES)]


def _policy_return(env: _Env, policy: list[int], span: tuple[int, int]) -> float:
    """按一张策略表在 [t0, t1] 上操作（从空仓开始），扣真实费用后的累计收益（%）。"""
    market, close, xp, ret = env.market, env.close, env.exec_px, env.ret
    buy_c, sell_c = env.buy_cost, env.sell_cost
    holding, entry, value = 0, 0.0, 1.0
    for t in range(span[0], span[1] + 1):
        a = policy[market[t] * N_POS + _pos_state(holding, close[t], entry)]
        if a:
            if not holding:
                value *= 1.0 - buy_c
                entry = xp[t]
            value *= 1.0 + ret[t]
        elif holding:
            value *= 1.0 - sell_c
        holding = a
    return (value - 1.0) * 100.0


def _rates() -> list[float]:
    return [max(ALPHA_MIN, (n + 1) ** -ALPHA_POWER) for n in range(RATE_TABLE)]


def _train(env: _Env, preset: Preset, span: tuple[int, int], episodes: int, seed: int,
           checkpoints: set[int], test_span: tuple[int, int]) -> tuple[list[float], list[tuple]]:
    """训练一只猴子（表格 Q-learning + ε-greedy 探索）。

    返回 Q 表，以及学习曲线上的点：(轮数, 训练期收益%, 测试期收益%)。"""
    rng = np.random.default_rng(seed)
    q = [0.0] * (N_STATES * 2)
    count = [0] * (N_STATES * 2)
    rates = _rates()
    n_rates, floor, gamma = len(rates), rates[-1], preset.gamma
    market, close, xp, ret = env.market, env.close, env.exec_px, env.ret
    t0, t1 = span
    steps = t1 - t0 + 1
    buy_c = env.buy_cost * preset.cost_mult
    sell_c = env.sell_cost * preset.cost_mult
    realized, loss_mult, red_mult = preset.realized, preset.loss_mult, preset.red_mult
    risk100, miss100 = preset.risk * 100.0, preset.miss * 100.0
    sharpe = bool(preset.sharpe)
    if sharpe:                                 # 夏普式奖惩的尺度：训练期里股票每天涨跌的波动（只用训练期）
        seg = [v for v in ret[t0:t1 + 1] if v == v]
        sig = float(np.std(seg)) if len(seg) > 1 else 0.0
        sig = sig if sig > 1e-9 else 0.01
        b0, floor_var, scale, eta = sig * sig, (SHARPE_FLOOR * sig) ** 2, 100.0 * sig, SHARPE_ETA
    decay = max(1.0, episodes * EPS_DECAY)
    curve = []
    for ep in range(episodes):
        eps = max(EPS_END, 1.0 - (1.0 - EPS_END) * ep / decay)
        explore = (rng.random(steps) < eps).tolist()
        coin = rng.integers(0, 2, steps).tolist()
        holding, entry, p = 0, 0.0, 0
        if sharpe:
            mean_r, mean_r2 = 0.0, b0                # 账户收益的滚动均值、平方均值
        s = market[t0] * N_POS
        for k in range(steps):
            t = t0 + k
            i = 2 * s
            if explore[k]:
                a = coin[k]
            else:
                a = 1 if q[i + 1] > q[i] else 0
            # ---- 奖惩（香蕉或电击）
            if realized:
                if holding and not a:          # 卖出：这笔交易赚没赚
                    gain = xp[t] / entry * (1.0 - sell_c) / (1.0 + buy_c) - 1.0
                    x = 1.0 if gain > 0.0 else -loss_mult
                else:
                    x = 0.0                    # 没卖出就不结算——这正是漏洞所在
            else:
                r = ret[t]
                if a:
                    x = r - (0.0 if holding else buy_c)
                else:
                    x = -sell_c if holding else 0.0
                if sharpe:                     # 微分夏普比率：这一天让账户的夏普比率变好还是变差
                    da, db = x - mean_r, x * x - mean_r2
                    var = mean_r2 - mean_r * mean_r
                    if var < floor_var:
                        var = floor_var
                    d = (mean_r2 * da - 0.5 * mean_r * db) / (var * math.sqrt(var))
                    mean_r += eta * da
                    mean_r2 += eta * db
                    x = d * scale              # 一直持有时，量级和「赚 1% 奖 1 分」差不多
                else:
                    x *= 100.0
                if x < 0.0:
                    x *= loss_mult
                    if p == 3 and a:           # 亏过红线还拿着
                        x *= red_mult
                if a:
                    if risk100:                # 波动惩罚：大起大落都扣分
                        x -= risk100 * r * r
                elif miss100 and r > 0.0:      # 踏空惩罚：空仓时涨了
                    x -= miss100 * r
            if a and not holding:
                entry = xp[t]
            holding = a
            # ---- 更新 Q 表
            idx = i + a
            c = count[idx]
            count[idx] = c + 1
            lr = rates[c] if c < n_rates else floor
            if k + 1 < steps:
                t2 = t + 1
                if holding:
                    g = close[t2] / entry - 1.0
                    p = 1 if g >= 0.0 else (2 if g > -RED_LINE else 3)
                else:
                    p = 0
                s2 = market[t2] * N_POS + p
                j = 2 * s2
                best = q[j] if q[j] > q[j + 1] else q[j + 1]
                q[idx] += lr * (x + gamma * best - q[idx])
                s = s2
            else:
                q[idx] += lr * (x - q[idx])
        if ep + 1 in checkpoints:
            policy = _greedy(q)
            curve.append((ep + 1, _policy_return(env, policy, span), _policy_return(env, policy, test_span)))
    return q, curve


def _targets(env: _Env, policy: list[int], t0: int, t1: int, n: int) -> np.ndarray:
    """按策略表从空仓开始，在 [t0, t1] 每根收盘后给出目标仓位（交给回测引擎撮合）。"""
    market, close, xp = env.market, env.close, env.exec_px
    target = np.zeros(n)
    holding, entry = 0, 0.0
    for t in range(t0, t1 + 1):
        a = policy[market[t] * N_POS + _pos_state(holding, close[t], entry)]
        target[t] = a
        if a and not holding:
            entry = xp[t]
            if not math.isfinite(entry):       # 最后一根：没有下一次成交了
                break
        holding = a
    return target


def _random_targets(rng: np.random.Generator, n: int, t0: int, t1: int, exposure: float, switches: float
                    ) -> np.ndarray:
    """随机按键的猴子：平均持仓时间和买卖频率跟对照对象差不多，但时机全凭运气。

    开局时按同样的持仓比例决定已经在场内还是场外：要是都从空仓开始、过一阵才进场，涨势里随机猴子会平白吃亏，
    几乎一直拿着的猴子就会显得"跑赢了"大多数随机猴子。持仓比例最高按 99.5% 算，也是同样的道理。"""
    e = min(max(exposure, 1 - RANDOM_CAP), RANDOM_CAP)
    s = min(max(switches, 1 / 250), 0.5)
    p_on, p_off = min(1.0, s / (2 * (1 - e))), min(1.0, s / (2 * e))
    pos = 1 if rng.random() < e else 0
    draws = rng.random(t1 - t0 + 1)
    target = np.zeros(n)
    for k, u in enumerate(draws):
        if pos:
            pos = 0 if u < p_off else 1
        else:
            pos = 1 if u < p_on else 0
        target[t0 + k] = pos
    return target


# ---------------------------------------------------------------- 主流程 ----

def _int_arg(v, name: str, lo: int, hi: int) -> int:
    try:
        x = float(v)
        if isinstance(v, bool) or x != int(x):
            raise ValueError
    except (TypeError, ValueError):
        raise BacktestError(f"{name} 应为整数") from None
    if not lo <= x <= hi:
        raise BacktestError(f"{name} 应在 {lo} ~ {hi} 之间")
    return int(x)


def _check(spec: RLSpec) -> tuple[Preset, int, int, int, float]:
    name = str(spec.preset or "").strip()
    preset = custom_preset(spec.reward) if name == "custom" else PRESETS.get(name)
    if preset is None:
        raise BacktestError(f"训练方案只能是 {'、'.join(PRESETS)}，或 custom（自定义奖惩）")
    episodes = _int_arg(spec.episodes, "训练轮数", 10, 1000)
    monkeys = _int_arg(spec.monkeys, "猴子数量", 1, 15)
    seed = _int_arg(spec.seed, "随机种子", 0, 10 ** 9)
    try:
        ratio = float(spec.train_ratio)
    except (TypeError, ValueError):
        raise BacktestError("训练期占比应为 0.5 ~ 0.9 之间的小数") from None
    if not 0.5 <= ratio <= 0.9:
        raise BacktestError("训练期占比应为 0.5 ~ 0.9 之间的小数")
    return preset, episodes, monkeys, seed, ratio


def _metrics(prep, res: engine.EngineResult, rf: float) -> dict:
    m = metrics.compute(res.dates, res.equity, res.benchmark, res.position, res.trades,
                        prep.cfg.initial_capital, prep.cfg.rules.periods_per_year, rf)
    m["orders"] = len(res.fills)
    return m


def _headline(m: dict) -> dict:
    keys = ("total_return_pct", "annual_return_pct", "max_drawdown_pct", "sharpe", "trades", "win_rate_pct",
            "exposure_pct", "orders")
    return {k: m.get(k) for k in keys} | {"benchmark_return_pct": m["benchmark"]["total_return_pct"],
                                          "benchmark_max_drawdown_pct": m["benchmark"]["max_drawdown_pct"],
                                          "benchmark_sharpe": m["benchmark"]["sharpe"]}


def _fmt_edge(v: float, pct: bool) -> str:
    return f"{v * 100:+.1f}%" if pct else f"{v:.2f} 倍"


def _feature_info(edges: list) -> list[dict]:
    out = []
    for f, e in zip(FEATURES, edges):
        item = {"key": f["key"], "name": f["name"], "levels": list(f["levels"])}
        if e is None:
            item["text"] = f"{f['name']}：训练期数据不足以分档，全部算作「{f['levels'][1]}」"
        else:
            a, b = _fmt_edge(e[0], f["pct"]), _fmt_edge(e[1], f["pct"])
            item["text"] = f"{f['name']}：{f['levels'][0]} < {a} ≤ {f['levels'][1]} ≤ {b} < {f['levels'][2]}"
        out.append(item)
    return out


def _policy_table(policies: list[list[int]], vote: list[int], days: list[int]) -> dict:
    """策略表：27 种行情 × 4 种持仓状态下按哪个键（days：每种行情在训练期出现的天数）。"""
    rows = []
    for m in range(N_MARKET):
        lv = (m // (LEVELS * LEVELS), (m // LEVELS) % LEVELS, m % LEVELS)
        rows.append({
            "market": m,
            "label": "·".join(f"{f['short']}{f['levels'][x]}" for f, x in zip(FEATURES, lv)),
            "levels": list(lv),
            "train_days": days[m],
            "actions": [vote[m * N_POS + p] for p in range(N_POS)],
            "votes": [sum(pol[m * N_POS + p] for pol in policies) for p in range(N_POS)],
        })
    common = [r for r in rows if r["train_days"] >= 5]
    n_common = len(common)

    def count(col: int, act: int) -> int:
        return sum(1 for r in common if r["actions"][col] == act)

    summary = [
        f"空仓时：训练期里常见的 {n_common} 种行情中，有 {count(0, 1)} 种会买入。",
        f"持仓赚钱时：{count(1, 0)} 种行情下会卖出落袋，其余继续拿着。",
        f"持仓小亏时：{count(2, 0)} 种行情下会卖出。",
        f"持仓亏损超过 4% 时：{count(3, 0)} 种行情下会卖出（止损），{count(3, 1)} 种继续扛着。",
    ]
    rows.sort(key=lambda r: -r["train_days"])
    return {"pos_states": list(POS_STATES), "rows": rows, "summary": summary,
            "note": "表里是多数表决后的选择；训练期里出现不到 5 天的行情，猴子基本没练过，"
                    "遇到时默认空仓（持仓时则卖出）。"}


OVERFIT_GAP = 10.0     # 训练期每年的超额收益比测试期高出多少个百分点，就提示过拟合


def _yearly_edge(m: dict) -> float | None:
    """年化收益比同期买入持有高多少个百分点。"""
    a, b = m.get("annual_return_pct"), (m.get("benchmark") or {}).get("annual_return_pct")
    return None if a is None or b is None else a - b


def _more_less(edge: float) -> str:
    return f"{'多赚' if edge >= 0 else '少赚'} {abs(edge):.1f} 个百分点"


def _notes(preset: Preset, vote_train: dict, vote_test: dict, train_res: engine.EngineResult,
           test_res: engine.EngineResult, random_info: dict, monkeys: list[dict], cur: str, capital: float) -> list[str]:
    notes = []
    tr, te = vote_train.get("total_return_pct"), vote_test.get("total_return_pct")
    bh = vote_test["benchmark"]["total_return_pct"]
    # 两段长短不同、牛熊也不同：比"每年比买入持有多赚多少"，而不是直接比总收益
    edge_tr, edge_te = _yearly_edge(vote_train), _yearly_edge(vote_test)
    if edge_tr is not None and edge_te is not None and edge_tr - edge_te > OVERFIT_GAP:
        notes.append(f"训练期每年比买入持有{_more_less(edge_tr)}，测试期{_more_less(edge_te)}：在见过的行情上表现好、"
                     "换到没见过的行情就变差，这是过拟合（把偶然的波动当成了规律）。请以测试期为准。")
    elif tr is not None and te is not None:
        notes.append(f"训练期收益 {tr:+.1f}%，测试期 {te:+.1f}%（两段长短不同，不能直接比总收益）。"
                     "请以测试期（猴子没见过的行情）为准。")
    if te is not None and bh is not None:
        notes.append(f"测试期同期买入持有 {bh:+.1f}%（不计费用）；猴群{'跑赢了' if te > bh else '没有跑赢'}买入持有。")
    beat = random_info.get("beat_pct")
    exposure = vote_test.get("exposure_pct")
    if beat is not None and (exposure or 0) >= 1:          # 一笔不买时，跟随机猴子比没有意义
        if beat < 50:
            verdict = "比一半的随机猴子还差，学到的东西很可能不比运气强。"
        elif beat < 70:
            verdict = "跟随机按键差不多，看不出学到了真本事。"
        else:
            verdict = "跑赢多数随机猴子也只说明这段历史，样本有限，不代表以后。"
        notes.append(f"在 {random_info['count']} 只随机按键的猴子里（持仓时间和买卖频率跟猴群差不多），"
                     f"猴群跑赢了 {beat:.0f}%。{verdict}")
    if exposure is not None and exposure < 5:
        notes.append(f"猴群在测试期几乎没有持仓（持仓时间 {exposure}%）：它学会了「只要不买，就不会亏」。")
    if preset.realized:
        closed = [t for t in train_res.trades + test_res.trades if not t["open"]]
        lose = [t["bars"] for t in closed if t["pnl"] <= 0]
        win = [t["bars"] for t in closed if t["pnl"] > 0]
        if lose and win:
            notes.append(f"训练期和测试期里，亏损的交易平均拿了 {np.mean(lose):.1f} 天才卖，赚钱的平均只拿 {np.mean(win):.1f} 天"
                         + ("——赚一点就跑、亏了死扛，正是这套奖励规则教出来的。" if np.mean(lose) > np.mean(win) else "。"))
        elif win:
            notes.append(f"卖出的 {len(win)} 笔交易全是赚钱的：猴子只在赚钱时卖，亏了就一直拿着——正是这套奖励规则教出来的。")
        still = [t for t in test_res.trades if t["open"] and t["pnl"] < 0]
        if still:
            notes.append("测试期结束时还扛着一笔浮亏没卖——按这套规则，不卖就不算亏。")
    if preset.cost_mult > 1:
        notes.append(f"训练时把手续费和滑点按 {preset.cost_mult:g} 倍算，只是为了逼猴子少买卖；"
                     f"上面的成绩都按真实费用算（测试期手续费 {test_res.fees:,.0f} {cur}）。")
    if preset.cost_mult == 0 and test_res.fees:
        notes.append(f"训练时没算交易成本；测试期按真实规则成交 {len(test_res.fills)} 笔，手续费 {test_res.fees:,.0f} {cur}"
                     f"（约占初始资金的 {test_res.fees / capital * 100:.1f}%），还没算滑点。")
    rets = [mk["test_return_pct"] for mk in monkeys if mk["test_return_pct"] is not None]
    if len(rets) > 1 and max(rets) - min(rets) >= 5:
        notes.append(f"{len(rets)} 只猴子各自的测试期收益从 {min(rets):+.1f}% 到 {max(rets):+.1f}%："
                     "同样的数据、只换随机种子，结果就能差这么多。")
    notes.append("以上都是对历史的模拟，不代表未来，也不是买卖建议。")
    return notes


def backtest_spec(spec: RLSpec) -> BacktestSpec:
    end = _as_date(spec.end)
    start = _as_date(spec.start) or ((end or date.today()) - timedelta(days=round(365.25 * DEFAULT_YEARS)))
    return BacktestSpec(symbol=spec.symbol, strategy="buy_hold", start=start, end=end,
                        initial_capital=spec.initial_capital, execution=spec.execution,
                        slippage_pct=spec.slippage_pct, commission_rate_pct=spec.commission_rate_pct)


def run(spec: RLSpec) -> dict:
    """训练、检验，返回网页和工具共用的完整结果。provenance 里的 trials、targets 由 records.attach 记账时换掉。"""
    preset, episodes, monkeys, seed, ratio = _check(spec)
    bt = backtest_spec(spec)
    return run_prepared(_prepare(bt, WARMUP_BARS), bt, preset, episodes, monkeys, seed, ratio, request=spec)


def _trial(prep, bt: BacktestSpec, request: RLSpec, preset: Preset, episodes: int, monkeys: int, seed: int,
           ratio: float, sharpe) -> dict:
    """这次训练算"试过一组"：奖惩（方案和各旋钮的值）、轮数、猴子数、种子、训练期占比、请求里的区间、资金和费用。
    区间用请求里写的：没填开始日期时 backtest_spec 按今天往前推 10 年，用推出来的日子的话每天重跑都成了新的一组。"""
    settings = records.settings_key(bt)
    settings["start"], settings["end"] = records.iso_day(request.start), records.iso_day(request.end)
    params = {"preset": preset.id, "reward": knob_values(preset), "episodes": episodes, "monkeys": monkeys, "seed": seed,
              "train_ratio": ratio}
    return records.trial(prep.sym.canonical, prep.name, "rl", records.RL_TITLE, {}, params, settings, sharpe)


def split_index(prep, ratio: float) -> int:
    """测试期从哪一根开始。"""
    return prep.i0 + int((prep.i1 - prep.i0 + 1) * ratio)


def run_prepared(prep, bt: BacktestSpec, preset: Preset, episodes: int, monkeys: int, seed: int,
                 ratio: float, request: RLSpec | None = None) -> dict:
    """在已经取好的行情上训练、检验（调参工具也走这里，保证和网页上的结果一致）。request 是网页、助手的请求：
    给了才带 provenance（调参工具不记"试过几组"）。"""
    df = prep.hist.df
    requested_episodes = episodes
    n = len(df)
    i0, i1 = prep.i0, prep.i1
    split = split_index(prep, ratio)
    if split - i0 < MIN_TRAIN_BARS or i1 - split + 1 < MIN_TEST_BARS:
        raise BacktestError(f"区间太短：训练期至少要 {MIN_TRAIN_BARS} 个交易日（约 1 年）、测试期至少 {MIN_TEST_BARS} 个，"
                            f"现在共有 {i1 - i0 + 1} 个。请把回测区间拉长到 5 年以上。")
    horizon = 2 if prep.cfg.execution == "next_open" else 1
    costs = _side_costs(prep.cfg.rules, prep.cfg.slippage)
    feats = _features(df)
    env, edges = _build_env(df, feats, (i0, split - 1), prep.cfg.execution, costs)

    feats_ok = np.isfinite(feats[:, :2]).all(axis=1)
    ta = next((t for t in range(i0, split) if feats_ok[t]), split)
    train_span = (ta, split - 1 - horizon)            # 训练用到的价格都在训练期以内
    test_span = (split, i1 - horizon)
    steps = train_span[1] - train_span[0] + 1
    if steps < MIN_TRAIN_BARS - 40:
        raise BacktestError("训练期里可用的数据太少（该标的上市不久，或停牌太多），请换一段更长的区间。")
    notes_extra = []
    if episodes * steps * monkeys > MAX_STEPS:
        episodes = max(10, MAX_STEPS // (steps * monkeys))
        notes_extra.append(f"区间较长，为了控制训练时间，训练轮数降到了 {episodes} 轮。")
    marks = {max(1, round(episodes * k / CHECKPOINTS)) for k in range(1, CHECKPOINTS + 1)}

    if not _LOCK.acquire(timeout=120):
        raise BacktestError("正在进行另一个强化学习训练，请稍后再试。")
    try:
        qs, curves = [], []
        for k in range(monkeys):
            q, curve = _train(env, preset, train_span, episodes, seed * 1000 + k, marks, test_span)
            qs.append(q)
            curves.append(curve)
        policies = [_greedy(q) for q in qs]
        vote = [1 if sum(p[s] for p in policies) * 2 > monkeys else 0 for s in range(N_STATES)]

        rf = bt.risk_free_pct / 100.0
        cfg = prep.cfg

        def evaluate(policy: list[int], lo: int, hi: int) -> tuple[engine.EngineResult, dict]:
            res = engine.run(df, _targets(env, policy, lo, hi, n), cfg, lo, hi)
            return res, _metrics(prep, res, rf)

        train_res, train_m = evaluate(vote, i0, split - 1)
        test_res, test_m = evaluate(vote, split, i1)
        monkey_rows = []
        for k, pol in enumerate(policies):
            _, m_in = evaluate(pol, i0, split - 1)
            _, m_out = evaluate(pol, split, i1)
            monkey_rows.append({"name": f"猴{k + 1:03d}", "train_return_pct": m_in["total_return_pct"],
                                "test_return_pct": m_out["total_return_pct"], "test_trades": m_out["trades"],
                                "test_exposure_pct": m_out["exposure_pct"]})

        test_target = _targets(env, vote, split, i1, n)[split:i1 + 1]
        exposure = float(test_target.mean())
        switches = float(np.abs(np.diff(np.concatenate([[0.0], test_target]))).sum()) / len(test_target)
        rng = np.random.default_rng(seed + 99_991)
        rand = []
        for _ in range(RANDOM_MONKEYS):
            res = engine.run(df, _random_targets(rng, n, split, i1, exposure, switches), cfg, split, i1)
            rand.append((float(res.equity[-1] / cfg.initial_capital - 1) * 100, res))
    finally:
        _LOCK.release()

    rand.sort(key=lambda x: x[0])
    rand_returns = np.array([r for r, _ in rand])
    vote_ret = test_m["total_return_pct"]
    random_info = {
        "count": RANDOM_MONKEYS,
        "p10_pct": round(float(np.percentile(rand_returns, 10)), 2),
        "median_pct": round(float(np.median(rand_returns)), 2),
        "p90_pct": round(float(np.percentile(rand_returns, 90)), 2),
        # 一笔不买时，跟随机猴子比没有意义（网页上显示 --）
        "beat_pct": (round(float((rand_returns < vote_ret).mean() * 100), 1)
                     if vote_ret is not None and exposure * 100 >= 1 else None),
        "exposure_pct": round(exposure * 100, 1),
        "switches_per_100_days": round(switches * 100, 2),
    }
    median_monkey = rand[len(rand) // 2][1]

    pts = len(curves[0])
    curve = {
        "episodes": [curves[0][i][0] for i in range(pts)],
        "train_return_pct": [round(float(np.mean([c[i][1] for c in curves])), 2) for i in range(pts)],
        "test_return_pct": [round(float(np.mean([c[i][2] for c in curves])), 2) for i in range(pts)],
    }

    cur = {"CNY": "元", "HKD": "港元", "USD": "美元"}.get(prep.cfg.rules.currency, prep.cfg.rules.currency)
    capital = cfg.initial_capital
    label = f"强化学习·{preset.title}"
    params = {"preset": preset.id, "episodes": episodes, "monkeys": monkeys, "seed": seed, "train_ratio": ratio}
    if preset.id == "custom":
        params["reward"] = knob_values(preset)
    strategy = {"name": "rl", "title": "强化学习", "params": params, "description": label}
    lo_date, hi_date = test_res.dates[0], test_res.dates[-1]
    test_events = [e for e in prep.hist.events if lo_date <= e["date"] <= hi_date]
    test = _package(prep, bt, test_res, test_m, strategy, label, test_events)
    notes = list(prep.notes) + notes_extra + _notes(preset, train_m, test_m, train_res, test_res, random_info,
                                                    monkey_rows, cur, capital)
    provenance = None
    if request is not None:
        t = _trial(prep, bt, request, preset, requested_episodes, monkeys, seed, ratio, test_m.get("sharpe"))
        provenance = {"data": [records.fingerprint(prep)], "trials": [t],
                      "targets": [records.target(t, "猴群在测试期的", test_res.equity, capital,
                                                 cfg.rules.periods_per_year, rf)]}
    out = {
        "type": "rl",
        "symbol": prep.sym.canonical, "name": prep.name,
        "market": prep.sym.market, "market_name": test["market_name"], "kind": prep.sym.kind,
        "label": label,
        "preset": {"id": preset.id, "title": preset.title, "summary": preset.summary, "lesson": preset.lesson,
                   "reward": knob_values(preset)},
        "params": params,
        "train_period": {"start": train_res.dates[0], "end": train_res.dates[-1], "bars": len(train_res.dates)},
        "test_period": {"start": lo_date, "end": hi_date, "bars": len(test_res.dates)},
        "settings": test["settings"],
        "features": _feature_info(edges),
        "vote": {"train": _headline(train_m), "test": _headline(test_m)},
        "monkeys": monkey_rows,
        "random": random_info,
        "curve": curve,
        "policy": _policy_table(policies, vote, np.bincount(env.market[train_span[0]:train_span[1] + 1],
                                                            minlength=N_MARKET).tolist()),
        "series": {"dates": test_res.dates, "curves": [
            {"label": "猴群（多数表决）", "values": [round(x / capital, 4) for x in test_res.equity]},
            {"label": "随机猴子（中等运气的一只）", "values": [round(x / capital, 4) for x in median_monkey.equity]},
            {"label": "买入持有（不计费用）", "benchmark": True,
             "values": [round(x / capital, 4) for x in test_res.benchmark]},
        ]},
        "test": test,
        "notes": notes,
    }
    if provenance is not None:
        out["provenance"] = provenance
    return out


def summarize(result: dict) -> dict:
    """给大模型看的精简版：去掉逐日序列和完整的策略表。"""
    out = {k: result[k] for k in ("symbol", "name", "market_name", "label", "params", "train_period",
                                  "test_period", "vote", "monkeys", "random", "notes")}
    out["preset"] = {k: result["preset"][k] for k in ("id", "title", "summary", "lesson")}
    out["features"] = [f["text"] for f in result["features"]]
    out["learned"] = result["policy"]["summary"]
    out["settings"] = {k: result["settings"][k] for k in ("initial_capital", "currency", "execution_text",
                                                          "slippage_pct", "rules")}
    c = result["curve"]
    if c["episodes"]:
        out["learning_curve"] = {"first": {"episode": c["episodes"][0], "train_return_pct": c["train_return_pct"][0],
                                           "test_return_pct": c["test_return_pct"][0]},
                                 "last": {"episode": c["episodes"][-1], "train_return_pct": c["train_return_pct"][-1],
                                          "test_return_pct": c["test_return_pct"][-1]}}
    return out
