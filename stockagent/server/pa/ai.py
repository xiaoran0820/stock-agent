"""价格行为的 AI 模式（终端版方案 5.4、8.2、8.3）：两个阶段都是模型填、程序核对；闸门由程序重算，模型说了不算。

一次分析：
1. 先照程序模式完整算一遍（`pipeline.analyze(save=False)`）：证据、历史频率、程序自己的结论都要用，也是降级时的结果。
2. 第一阶段：最近 60 根 K 线的表、程序特征、关键位表、六个问题 → 模型只回 Diagnosis 的 JSON（外加两块预测）。
   程序核对：结构校验（`validate_diagnosis`）；照抄的字段（股票、市场、周期、as_of、量能、波动、最后一根的强弱）；
   关键位出自程序的表；周期位置和趋势对得上；两块预测（整数、加起来 100、方向是概率最大的那个、看不出来时为空）；措辞。
   不过就把具体哪条告诉它重试，最多 2 次；用尽了降级成程序模式的结果（mode = ai_degraded，写明原因）。
   只有预测没过的，最后一次接受诊断、预测那一块换成按历史数的，写进提示。
3. 诊断里的闸门一（方向、和摆动点结构一致、把握度、A 股不做空、不来回翻）不过，或者是指数：不进第二阶段。
4. 第二阶段：诊断、关键位表、按规则认得出的入场形态、证据表、闸门规则、倾向的说明 → 模型只回 Decision 的 JSON。
   结构上不对的（`validate_decision` 不过、方向和诊断反着、价位顺序、盈亏比和三个价对不上、入场方式的条件今天不成立、
   止损不在保护位外侧、价位离收盘太远、措辞）重试，规则同上。结构对了以后闸门由程序重算：盈亏比、证据（含交易者方程）、
   仓位、这一档倾向认不认这个入场形态；不过的程序把 action 降下来并写明原因（极度激进另给草案）。
5. 用量（每次调用的 token 加起来、调用次数）随记录落盘（结果的 `usage`）。

程序比模型说了算的几处（都写进结果的 `ai.overrides` 和提示）：
- 趋势是模型的判断，但和摆动点的机械判断不一致时不出计划（"一致性检查必须过"是四档都一样的硬规则，方案 8.2）；
- 把握度用模型的和程序的两者中低的那个：模型可以更谨慎，不能更激进；
- 风险事件：程序查出的一条不少，模型只能加；
- 交易者方程的盈亏比取模型的和程序按同一个形态算的两者中小的那个：形态统计的胜率是按程序的止损、止盈量出来的，
  模型把止盈放远或止损放近，胜率就不是那个数了；
- 决策引用的证据里补上闸门三实际依据的那条形态统计（方案 5.6"决策里引用实际依据的那条"）。

调用模型走 `brain/oneshot.py`（用户在设置页接的那个 API；密钥只发往用户填的地址，规矩都在 wire.py 里）。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

from ..features.kline import SWING_K, KlineFeatures, Snapshot
from . import checks as checks_mod
from . import experience as exp_mod
from . import pipeline as pl
from . import prompts, stats, texts
from .decision import DecisionValidationError, validate_decision
from .decision_tree import ALL_NODES, evaluate_decision_tree
from .diagnosis import DiagnosisValidationError, validate_diagnosis
from .plan import Setup, build_plan, find_setups, fmt, trend_direction
from .stance import HARD_MIN_RR, Stance, get as get_stance

log = logging.getLogger(__name__)

MAX_RETRIES = 2             # 方案 5.4：过不了就重试，最多 2 次（每个阶段最多问 3 次）
CALL_TIMEOUT = 120.0        # 每次最多等 120 秒
TOTAL_SECONDS = 300.0       # 一次分析问模型总共最多等 5 分钟（最坏两个阶段各问 3 次），到点降级
MAX_TOKENS = 4000           # 回答的上限（只在 Anthropic 格式里发，见 oneshot）；一份诊断或决策用不了 1500
MAX_LEVELS = 8              # 诊断里最多列 8 个关键位（和程序模式一样）
MARKET_ENTRY_ATR = 0.25     # 市价单以最后收盘为参考：模型给的入场价离收盘不超过 0.25 个 ATR
LIMIT_BELOW_ATR = checks_mod.LEVEL_TOL_ATR     # 限价单可以比保护位低一点点（0.2 个 ATR，和关键位的容差一样）
FAR_ATR = 40.0              # 止损、止盈离收盘超过 40 个 ATR 算离谱：只挡打错的数（多了一位、小数点错位），
                            # 程序自己按等幅量出去的止盈在日线上一般不到 20 个 ATR
STAGE_NAMES = {"diagnosis": "第一阶段（诊断）", "decision": "第二阶段（决策）"}
AGREE_NAMES = {             # 把握度那五项核对的中文名（特征模块里是英文 id）
    "close_vs_ma20": "收盘在 20 均线顺势的一侧", "ma20_vs_ma60": "20 均线在 60 均线顺势的一侧",
    "above_last_swing_low": "收盘在最近的摆动低点上方", "below_last_swing_high": "收盘在最近的摆动高点下方",
    "ma20_rising": "20 均线向上", "ma20_falling": "20 均线向下", "range_not_lower": "不在 20 根区间的下部",
    "range_not_upper": "不在 20 根区间的上部", "ma20_near_ma60": "20 和 60 均线相差不到 3%", "ma20_flat": "20 均线走平",
    "inside_swings": "收盘在最近的摆动高低点之间", "volatility_not_expanding": "波动没在扩张",
    "range_middle": "在 20 根区间的中部",
}


class _Degrade(Exception):
    """AI 这条路走不通：降级成程序模式的结果。reason 给人看。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ------------------------------------------------------------------ 小工具 ----

def parse_json(text: str) -> tuple[dict | None, str | None]:
    """从回答里取出第一个 JSON 对象（容忍代码块的围栏和前后的几句话）。返回 (对象, 出错说明)。"""
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else ""
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    start = s.find("{")
    if start < 0:
        return None, "回答里没有 JSON 对象：只回一个 JSON 对象，别的都不要写"
    try:
        obj, _ = json.JSONDecoder().raw_decode(s[start:])
    except json.JSONDecodeError as exc:
        return None, f"JSON 写得不对（{exc.msg}，在第 {exc.pos + 1} 个字符附近）"
    if not isinstance(obj, dict):
        return None, "回答要是一个 JSON 对象"
    return obj, None


def forbidden_words(text: str) -> list[str]:
    """给人看的文字里不该出现的词（方案第 3 节）；「不是推荐」「不当推荐」这种否定说法不算。"""
    found = [w for w in prompts.FORBIDDEN if w != "推荐" and w in text]
    if any(not (m.start() >= 2 and text[m.start() - 2:m.start()] in ("不是", "不当")) for m in re.finditer("推荐", text)):
        found.append("推荐")
    return found


def _words_problem(found: list[str], where: str) -> str:
    return f"{where}里不要出现这些词：{'、'.join(found)}（这是按规则的分析，不预测涨跌、不给买卖意见）"


def redact(text: str) -> str:
    """存进结果、给人看的核对记录里把那几个词遮掉（重问时发给模型的是原文，它得知道是哪个词）。"""
    for w in prompts.FORBIDDEN:
        text = text.replace(w, "×" * len(w))
    return text


def _same_time(a: str, b: str) -> bool:
    def parse(x: str) -> datetime | None:
        s = str(x or "").strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(s)
        except ValueError:
            return None
    pa, pb = parse(a), parse(b)
    try:
        return pa is not None and pb is not None and pa == pb
    except TypeError:                   # 一个带时区一个不带
        return False


def _int_pct(v) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if float(v) != int(v) or not 0 <= int(v) <= 100:
        return None
    return int(v)


def check_prediction(raw, name: str, pick_key: str, keys: tuple[str, ...]) -> tuple[dict | None, list[str]]:
    """方案 8.3：模型给同样的结构，程序校验（整数百分数、加起来 100、方向是概率最大的那个、"看不出来"时为空）。"""
    if not isinstance(raw, dict):
        return None, [f"缺少 {name}（要是一个对象，见格式说明）"]
    out: list[str] = []
    un = raw.get("unpredictable")
    pick, probs, why = raw.get(pick_key), raw.get("probabilities"), raw.get("reasoning")
    if not isinstance(why, str) or not why.strip():
        out.append(f"{name}.reasoning 要写一两句依据")
    else:
        found = forbidden_words(why)
        if found:
            out.append(_words_problem(found, f"{name}.reasoning "))
    if not isinstance(un, bool):
        out.append(f"{name}.unpredictable 要是 true 或 false")
    elif un:
        if pick is not None or probs is not None:
            out.append(f"{name} 看不出来（unpredictable 为 true）时，{pick_key} 和 probabilities 都要填 null")
    else:
        clean = {k: _int_pct(v) for k, v in probs.items()} if isinstance(probs, dict) else None
        if clean is None or set(clean) != set(keys) or any(v is None for v in clean.values()):
            out.append(f"{name}.probabilities 要正好有 {'、'.join(keys)} 这几个键，值是 0 到 100 的整数")
        elif sum(clean.values()) != 100:
            out.append(f"{name}.probabilities 加起来要正好是 100（现在是 {sum(clean.values())}）")
        elif pick not in keys:
            out.append(f"{name}.{pick_key} 要是 {'、'.join(keys)} 之一")
        elif clean[pick] < max(clean.values()):
            best = max(keys, key=lambda k: clean[k])
            out.append(f"{name}.{pick_key} 要是概率最大的那个（{best}，{clean[best]}%），你写的是 {pick}（{clean[pick]}%）")
        else:
            probs = {k: clean[k] for k in keys}
    if out:
        return None, out
    return {"unpredictable": un, pick_key: None if un else pick, "probabilities": None if un else probs,
            "reasoning": why.strip()}, []


# ------------------------------------------------------------------ 问模型 ----

@dataclass
class _Session:
    settings: object
    profiles: object
    deadline: float
    model: str = ""
    provider: str = ""                  # 预设编号（other、deepseek……），记账用
    provider_name: str = ""             # 给人看的名字（其他服务、DeepSeek……）
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    stages: list = field(default_factory=list)

    def start(self) -> None:
        from ...brain import oneshot
        try:
            profile = oneshot.profile_for(self.settings, self.profiles)
        except oneshot.NotConnected as exc:
            raise _Degrade(str(exc)) from None
        self.model, self.provider = profile.model, profile.provider
        self.provider_name = str(getattr(profile, "provider_name", "") or "")

    def ask(self, system: str, user: str) -> dict:
        from ...brain import oneshot
        from ...brain.wire import WireError
        left = self.deadline - time.monotonic()
        if left < 5:
            raise _Degrade(f"问模型总共超过了 {TOTAL_SECONDS:g} 秒，没有再问")
        try:
            out = oneshot.complete(self.settings, self.profiles, system=system, user=user, max_tokens=MAX_TOKENS,
                                   timeout=min(CALL_TIMEOUT, left), purpose="pa")
        except oneshot.NotConnected as exc:
            raise _Degrade(str(exc)) from None
        except WireError as exc:
            raise _Degrade(f"调用模型出错：{exc}") from None
        except ValueError as exc:                       # 提示词太长之类
            raise _Degrade(str(exc)) from None
        self.calls += 1
        self.input_tokens += int(out["usage"]["input_tokens"])
        self.output_tokens += int(out["usage"]["output_tokens"])
        self.model, self.provider = out.get("model") or self.model, out.get("provider") or self.provider
        return out

    def stage(self, name: str, system: str, user: str, check):
        """问一个阶段：不过核对就把上一次的回答和具体哪几条不对一起发回去重问，最多 MAX_RETRIES 次。
        check(obj) -> (value, problems, soft)；soft 为真表示只有不要紧的问题（预测），最后一次可以接受。"""
        record = {"stage": name, "attempts": []}
        self.stages.append(record)
        prompt = user
        problems: list[str] = []
        for attempt in range(1, MAX_RETRIES + 2):
            out = self.ask(system, prompt)
            if out["stop"] == "refusal":                # 模型明说不答：同样的要求再问也是一样，不重试
                raise _Degrade(f"{STAGE_NAMES[name]}模型没有回应这个请求")
            obj, problem = parse_json(out["text"])
            if obj is None:
                value, soft = None, False
                problems = [problem] + (["回答被截断了：只回 JSON 对象，别的都不要写"] if out["stop"] == "length" else [])
            else:
                value, problems, soft = check(obj)
            record["attempts"].append({"attempt": attempt, "problems": [redact(x) for x in problems]})
            if not problems or (soft and attempt == MAX_RETRIES + 1):
                return value
            prompt = prompts.retry_user(user, out["text"], problems)
        raise _Degrade(f"{STAGE_NAMES[name]}问了 {MAX_RETRIES + 1} 次都没过程序核对"
                       f"（最后一次：{redact('；'.join(problems[:3]))}）")

    def usage(self) -> dict | None:
        if not self.calls:
            return None
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens, "model": self.model,
                "provider": self.provider, "provider_name": self.provider_name, "calls": self.calls}


# ------------------------------------------------------------------ 第一阶段 ----

def _level_rows(snap: Snapshot, tick: float) -> list[dict]:
    lab = texts.LABELS
    return [{"price": lv.price, "kind": lv.kind, "label": lv.label, "role_text": lab["role"][lv.role],
             "distance_pct": lv.distance_pct, "distance_atr": f"{lv.distance_atr:+.2f}"} for lv in snap.levels]


def _diagnosis_inputs(bars: pl.Bars, feats: KlineFeatures, snap: Snapshot, base: dict) -> dict:
    lab, tick = texts.LABELS, bars.tick
    T = snap.t
    start = max(0, T - prompts.BARS_IN_PROMPT + 1)
    sh, sl = set(feats.swing_high_idx), set(feats.swing_low_idx)
    rows = []
    for i in range(start, T + 1):
        vr = feats.vol_ratio[i]
        confirmed = i + SWING_K <= T                     # 右边 3 根收完才算确认（和特征的规则一样）
        rows.append({"date": feats.dates[i], "open": fmt(feats.o[i], tick), "high": fmt(feats.h[i], tick),
                     "low": fmt(feats.l[i], tick), "close": fmt(feats.c[i], tick),
                     "vol_ratio": f"{vr:.2f}" if vr == vr else "—",
                     "swing_high": confirmed and i in sh, "swing_low": confirmed and i in sl})
    answers = [n["answer_text"] for n in base["tree"]["nodes"] if n["stage"] == "diagnosis"]
    bar = snap.bar
    mas = "、".join(f"{k} 均线 {fmt(v, tick)}" for k, v in sorted(snap.mas.items()))
    agree = "、".join(f"{AGREE_NAMES.get(name, name)}{'✓' if ok else '✗'}" for name, ok in snap.agreement)
    readings = [
        f"最后一根：开 {fmt(snap.open, tick)}、高 {fmt(snap.high, tick)}、低 {fmt(snap.low, tick)}、收 {fmt(snap.close, tick)}；"
        f"实体占全幅 {bar.body_ratio * 100:.0f}%，收在全幅的 {bar.close_pos * 100:.0f}% 处，{lab['bias'][bar.bias]}；"
        f"程序给的形态名「{bar.pattern}」",
        f"ATR(14) {fmt(snap.atr, tick)}；{mas or '均线还不够长'}",
        f"程序按判定顺序给的周期位置：{snap.cycle_position}（{lab['cycle_position'][snap.cycle_position]}）；"
        f"程序的把握度 {snap.confidence:g}（五项核对：{agree}）",
    ]
    nb, nph = base["next_bar"], base["next_phase"]
    return {
        "facts": {k: base["diagnosis"][k] for k in ("symbol", "market", "timeframe", "as_of")},
        "name": base["name"], "tick": tick, "unit": bars.unit, "intraday": bars.intraday, "bars": rows, "answers": answers,
        "readings": readings,
        "levels": _level_rows(snap, tick), "risk_events": list(base["diagnosis"]["risk_events"]),
        "next_bar": {"text": nb["reasoning"], "conditions": nb["basis"]["conditions"], "samples": nb["basis"]["samples"],
                     "base_rate": nb["basis"]["base_rate"], "conditional": nb["basis"].get("conditional")},
        "next_phase": {"text": nph["reasoning"], "conditions": nph["basis"]["conditions"],
                       "samples": nph["basis"]["samples"], "base_rate": nph["basis"]["base_rate"],
                       "conditional": nph["basis"].get("conditional"), "horizon": nph["basis"].get("horizon")},
    }


def _diagnosis_problems(d: dict, base: dict, snap: Snapshot) -> list[str]:
    lab = texts.LABELS
    pd_ = base["diagnosis"]
    out = []
    for k in ("symbol", "market", "timeframe"):
        if str(d[k]).strip().upper() != str(pd_[k]).strip().upper():
            out.append(f"{k} 要照抄程序给的 \"{pd_[k]}\"")
    if not _same_time(d["as_of"], pd_["as_of"]):
        out.append(f"as_of 要照抄 \"{pd_['as_of']}\"（最后一根定下来的 K 线）")
    if d["volume_state"] != snap.volume_state:
        out.append(f"volume_state 要照程序量出来的填 \"{snap.volume_state}\"（{lab['volume_state'][snap.volume_state]}，第 4 问）")
    if d["volatility_state"] != snap.volatility_state:
        out.append(f"volatility_state 要照程序量出来的填 \"{snap.volatility_state}\""
                   f"（{lab['volatility_state'][snap.volatility_state]}，第 6 问）")
    if d["last_bar_signal"]["quality"] != snap.bar.quality:
        out.append(f"last_bar_signal.quality 要照程序量出来的填 \"{snap.bar.quality}\"（{lab['quality'][snap.bar.quality]}，第 3 问）")
    if len(d["key_levels"]) > MAX_LEVELS:
        out.append(f"key_levels 最多 {MAX_LEVELS} 个")
    for c in checks_mod.diagnosis_checks(d, snap):
        if c["ok"]:
            continue
        if c["id"] == "cycle_vs_trend":
            out.append(c["message"] + "：trend 是 range 时 cycle_position 只能是 consolidation；"
                                      "trend 是 up 或 down 时只能是 impulse、pullback、reversal_watch 之一")
        elif c["id"] == "levels":
            out.append("key_levels 只能从关键位表里挑，price、kind、distance_pct 原样抄：" + c["message"])
    found = forbidden_words(" ".join([d["last_bar_signal"]["pattern"], *d["risk_events"]]))
    if found:
        out.append(_words_problem(found, "形态名和风险事件"))
    return out


def _check_diagnosis(obj: dict, base: dict, snap: Snapshot):
    nb, nb_problems = check_prediction(obj.get("next_bar"), "next_bar", "direction", stats.NEXT_BAR_KEYS)
    nph, nph_problems = check_prediction(obj.get("next_phase"), "next_phase", "phase", stats.PHASE_KEYS)
    pred_problems = nb_problems + nph_problems
    try:
        d = validate_diagnosis(obj).to_dict()
    except DiagnosisValidationError as exc:
        return None, list(exc.errors) + pred_problems, False
    problems = _diagnosis_problems(d, base, snap)
    value = {"diagnosis": d, "next_bar": nb, "next_phase": nph, "prediction_problems": pred_problems}
    return value, problems + pred_problems, not problems and bool(pred_problems)


# ------------------------------------------------------------------ 第二阶段 ----

@dataclass
class _Ctx:
    direction: str
    close: float
    atr: float
    tick: float
    setups: list[Setup]
    evidence_store: dict
    evidence_context: dict
    diagnosis_ref: str
    threshold: object


def _entry_fits(s: Setup, entry: float, ctx: _Ctx) -> bool:
    """入场价和这种入场方式（方案 5.3）对不对得上。按做多的视角算（做空取负）。"""
    sgn = 1.0 if s.direction == "long" else -1.0
    e, c = sgn * entry, sgn * ctx.close
    if s.order_type == "market":
        return abs(entry - ctx.close) <= MARKET_ENTRY_ATR * ctx.atr
    if s.order_type == "limit":
        return sgn * s.protect - LIMIT_BELOW_ATR * ctx.atr <= e <= c + 1e-9
    return e > c and e >= sgn * s.entry - ctx.tick + 1e-9           # breakout


def _entry_rule(s: Setup, ctx: _Ctx) -> str:
    long_ = s.direction == "long"
    c, tick = fmt(ctx.close, ctx.tick), ctx.tick
    if s.order_type == "market":
        return f"market（市价）的 entry 就是最后收盘 {c}"
    if s.order_type == "limit":
        return f"limit（回踩不破）的 entry 要在保护位 {fmt(s.protect, tick)} 和最后收盘 {c} 之间"
    return (f"breakout（突破）的 entry 要在最后收盘 {c} 的{'上' if long_ else '下'}方、"
            f"不{'低' if long_ else '高'}于触发价 {fmt(s.entry, tick)}")


def _check_trade(obj: dict, ctx: _Ctx) -> tuple[dict | None, list[str]]:
    lab = texts.LABELS
    out: list[str] = []
    long_ = ctx.direction == "long"
    if obj["direction"] != ctx.direction:
        out.append(f"direction 要和诊断的趋势同向：这次只能是 \"{ctx.direction}\"")
    e, s, t = float(obj["entry"]), float(obj["stop_loss"]), float(obj["take_profit"])
    order_ok = (s < e < t) if long_ else (t < e < s)
    if not order_ok:
        out.append("做多要 stop_loss < entry < take_profit" if long_ else "做空要 take_profit < entry < stop_loss")
    rr = abs(t - e) / abs(e - s) if order_ok and e != s else 0.0
    if order_ok and abs(rr - float(obj["rr_ratio"])) > 0.02:
        out.append(f"rr_ratio 按三个价算是 {rr:.2f}，你写的是 {float(obj['rr_ratio']):g}")
    if float(obj["position_size_pct"]) <= 0:
        out.append("trade 时 position_size_pct 要大于 0（不超过按单笔风险额度算出的上限）")
    if abs(e - ctx.close) > checks_mod.ENTRY_MAX_ATR * ctx.atr:
        out.append(f"entry 离最后收盘 {fmt(ctx.close, ctx.tick)} 超过 {checks_mod.ENTRY_MAX_ATR:g} 个 ATR，不是这一刻的计划")
    for name, v in (("stop_loss", s), ("take_profit", t)):
        if abs(v - ctx.close) > FAR_ATR * ctx.atr:
            out.append(f"{name} 离最后收盘超过 {FAR_ATR:g} 个 ATR，不像是这一段行情的价位（数是不是写错了）")
    ot = obj["order_type"]
    cands = [x for x in ctx.setups if x.order_type == ot]
    setup = None
    if not cands:
        have = "、".join(f"{lab['setup'][x.id]}（{x.order_type}，{x.grade} 档）" for x in ctx.setups) or "没有"
        out.append(f"order_type \"{ot}\" 的条件今天不成立：按规则认得出的入场形态只有 {have}")
    else:
        fits = [x for x in cands if _entry_fits(x, e, ctx)]
        if not fits:
            out.append(_entry_rule(cands[0], ctx))
        else:
            setup = fits[0]
            sgn = 1.0 if long_ else -1.0
            if not sgn * s < sgn * setup.protect:
                out.append(f"stop_loss 要放在保护位（{setup.protect_label} {fmt(setup.protect, ctx.tick)}）的"
                           f"{'下' if long_ else '上'}方（方案 5.3：支撑外侧再留余量）")
    if out:
        return None, out
    return {"direction": ctx.direction, "order_type": ot, "entry": e, "stop_loss": s, "take_profit": t,
            "rr_ratio": round(rr, 2), "position_size_pct": float(obj["position_size_pct"]), "setup": setup}, []


def _check_decision(obj: dict, ctx: _Ctx):
    try:
        verdict = validate_decision(obj, evidence_store=ctx.evidence_store, diagnosis_refs={ctx.diagnosis_ref},
                                    threshold=ctx.threshold, evidence_context=ctx.evidence_context)
    except DecisionValidationError as exc:
        return None, list(exc.errors), False
    problems: list[str] = []
    found = forbidden_words(str(obj["notes"]))
    if found:
        problems.append(_words_problem(found, "notes "))
    proposal = None
    if obj["action"] == "trade":
        proposal, more = _check_trade(obj, ctx)
        problems += more
    return {"raw": dict(obj), "verdict": verdict, "proposal": proposal}, problems, False


def _decision_inputs(*, base: dict, bars: pl.Bars, feats: KlineFeatures, snap: Snapshot, diag: dict, diag_ref: str,
                     direction: str, eff_conf: float, st: Stance, risk: float, setups: list[Setup],
                     patterns: list[dict], threshold, store) -> dict:
    lab, tick = texts.LABELS, bars.tick
    rows = []
    for s in setups:
        ref = build_plan(feats, snap, s, tick, risk)
        rows.append({"label": lab["setup"][s.id], "grade": s.grade, "grade_text": lab["grade"][s.grade],
                     "order_type": s.order_type, "entry": fmt(s.entry, tick), "protect": fmt(s.protect, tick),
                     "protect_label": s.protect_label, "note": s.note,
                     "accepted": st.accepts(s.grade, eff_conf, diag["cycle_position"]),
                     "reference": (f"{fmt(ref.stop_loss, tick)} / {fmt(ref.take_profit, tick)} / {ref.rr_ratio:.2f}"
                                   if ref else None)})
    evidence = []
    for e in base["evidence"]:
        b = (e.get("context") or {}).get("baseline_avg_return_pct")
        evidence.append({"id": e["evidence_id"], "label": e["label"], "sample_size": e["sample_size"],
                         "win_rate": f"{e['win_rate'] * 100:.0f}%", "avg_return_pct": f"{e['avg_return_pct']:+.2f}%",
                         "baseline": f"{b:+.2f}%" if b is not None else "—", "qualified": e["qualified"],
                         "fail_reason": e["fail_reason"]})
    if not patterns:
        ev_note = "程序核对：没有形态统计，闸门三过不了，不能给 trade"
    else:
        _, note, cited, _ = pl.evidence_gate(patterns, threshold, 0.0, False, st)
        ev_note = (f"程序核对：形态统计这一道够得上（依据 {cited['evidence_id']}）；交易者方程按你给的盈亏比再算，"
                   f"每笔至少要 {st.min_edge:g}R" if cited is not None else f"程序核对：{note}。闸门三过不了，不能给 trade")
    cases = []
    if store is not None:
        for c in exp_mod.recent_cases(store, diag["cycle_position"], 5):
            cases.append(f"{c['as_of']} {c['name'] or c['symbol']}（{c['symbol']}，"
                         f"{lab['cycle_position'].get(c['cycle_position'], c['cycle_position'])}、"
                         f"{lab['trend'].get(c['trend'], c['trend'])}）：{lab['action'].get(c['action'], c['action'])}，"
                         f"{lab['direction'].get(c['direction'], c['direction'])}，"
                         f"{lab['order_type'].get(c['order_type'], c['order_type'])}；后来{lab['status'].get(c['outcome'], c['outcome'])}")
    prev = base.get("previous")
    return {
        "diagnosis": diag, "diagnosis_ref": diag_ref, "confidence_used": eff_conf,
        "confidence_note": "模型给的和程序的两者中低的那个", "close": fmt(snap.close, tick), "atr": fmt(snap.atr, tick),
        "tick": tick, "direction_text": f"{lab['direction'][direction]}（{direction}）", "levels": _level_rows(snap, tick),
        "setups": rows, "evidence": evidence, "evidence_note": ev_note, "risk_pct": f"{risk:g}",
        "min_rr": f"{max(st.min_rr, HARD_MIN_RR):g}", "min_edge": f"{st.min_edge:g}",
        "grades": "、".join(f"{g}（{lab['grade'][g]}）" for g in st.grades),
        "previous": prev["note"] if prev else None, "cases": cases,
    }


def _plan_public(p: dict, *, snap: Snapshot, tick: float, risk: float, program_plan) -> dict:
    lab = texts.LABELS
    s: Setup = p["setup"]
    long_ = p["direction"] == "long"
    e, sl, tp, pos = p["entry"], p["stop_loss"], p["take_profit"], p["position_size_pct"]
    stop_pct = abs(e - sl) / e * 100
    cap = min(100.0, risk / stop_pct * 100)
    atr = snap.atr
    basis = {
        "entry": f"模型选的{lab['setup'][s.id]}（{s.grade} 档：{lab['grade'][s.grade]}）：{s.note}；入场 {fmt(e, tick)}",
        "stop_loss": (f"模型给的止损 {fmt(sl, tick)}：在保护位（{s.protect_label} {fmt(s.protect, tick)}）{'下' if long_ else '上'}方 "
                      f"{abs(s.protect - sl) / atr:.2f} 个平均波幅，离入场 {abs(e - sl) / atr:.2f} 个（ATR {fmt(atr, tick)}）"),
        "take_profit": (f"模型给的止盈 {fmt(tp, tick)}：离入场 {abs(tp - e) / atr:.2f} 个平均波幅"
                        + (f"；程序按固定规则算的是 {fmt(program_plan.take_profit, tick)}" if program_plan else "")),
        "position": (f"单笔风险额度 {risk:g}% ÷ 止损距离 {stop_pct:.2f}% ≈ 上限 {cap:.1f}%（最多 100%）；模型给的是 {pos:g}%。"
                     "只是按你设的额度算出的上限"),
    }
    return {"direction": p["direction"], "order_type": p["order_type"], "entry": e, "stop_loss": sl, "take_profit": tp,
            "rr_ratio": p["rr_ratio"], "position_size_pct": pos, "risk_pct": risk,
            "setup": {"id": s.id, "grade": s.grade}, "basis": basis, "source": "ai"}


# ------------------------------------------------------------------ 主流程 ----

def analyze_ai(symbol: str, *, settings, profiles, timeframe: str = "1d", risk_pct: float | None = None,
               stance: str | None = None, store=None, save: bool = True, now: datetime | None = None,
               bars: pl.Bars | None = None, pool_lookup=None) -> dict:
    """AI 模式的一次分析。没接模型、接口出错、重试用尽、总时间到了：降级成程序模式的结果（mode = ai_degraded，写明原因）。"""
    tf = pl.normalize_timeframe(timeframe)
    risk = pl.normalize_risk(risk_pct)
    st = get_stance(stance)
    bars = bars or pl.load_bars(symbol, tf, now)
    base = pl.analyze(symbol, timeframe=tf, risk_pct=risk, stance=st.id, store=store, save=False, now=now, bars=bars,
                      pool_lookup=pool_lookup)
    session = _Session(settings, profiles, time.monotonic() + TOTAL_SECONDS)
    feats = KlineFeatures(bars.df, bars.unit)
    snap = feats.snapshot(feats.n - 1)
    try:
        session.start()
        result, ai_preds = _run(session, base, bars, feats, snap, st, risk, store)
    except _Degrade as exc:
        result, ai_preds = _degraded(base, session, exc.reason), {}
    except Exception:  # noqa: BLE001 —— 模型的回答是外来的输入：核对它时程序出了错，也给程序模式的结果，不让这次分析整个失败
        log.exception("价格行为 AI 模式：核对模型的回答时出错（%s）", symbol)
        result, ai_preds = _degraded(base, session, "核对模型的回答时程序出错（已记进日志）"), {}
    if store is not None and save:
        key_mode = f"ai|{session.provider}|{session.model}" if result["mode"] == "ai" else "ai_degraded"
        pl.persist(store, result, bars=bars, close=float(snap.close), key_mode=key_mode)
        pl.save_predictions(store, result, method="history", next_bar=base["next_bar"], next_phase=base["next_phase"])
        if ai_preds:
            pl.save_predictions(store, result, method="ai", **ai_preds)
    return result


def _degraded(base: dict, session: _Session, reason: str) -> dict:
    notes = list(base["notes"])
    notes.insert(1, f"AI 模式没用上：{reason}。下面是程序模式的结果")
    return {**base, "mode": "ai_degraded", "notes": notes, "usage": session.usage(),
            "ai": {"model": session.model, "provider": session.provider, "provider_name": session.provider_name,
                   "stages": session.stages, "reason": reason}}


def _run(session: _Session, base: dict, bars: pl.Bars, feats: KlineFeatures, snap: Snapshot, st: Stance, risk: float,
         store) -> tuple[dict, dict]:
    lab, tick = texts.LABELS, bars.tick
    sym = bars.sym
    as_of = base["as_of"]
    short_allowed = sym.market != "CN"
    is_index = sym.kind == "index"
    threshold = pl.evidence_threshold()
    overrides: list[str] = []
    notes_extra: list[str] = []

    # ---- 第一阶段：诊断
    got = session.stage("diagnosis", prompts.diagnosis_system(), prompts.diagnosis_user(_diagnosis_inputs(bars, feats, snap, base)),
                        lambda obj: _check_diagnosis(obj, base, snap))
    diag = got["diagnosis"]
    prog_events = list(base["diagnosis"]["risk_events"])
    dropped = [e for e in prog_events if e not in diag["risk_events"]]
    diag["risk_events"] = prog_events + [e.strip() for e in diag["risk_events"] if e.strip() and e.strip() not in prog_events]
    if dropped:
        overrides.append(f"模型漏了 {len(dropped)} 条程序查出的风险事件，已经补上（程序查出的一条不少，模型只能加）")
    ai_preds: dict = {}
    next_bar, next_phase = base["next_bar"], base["next_phase"]
    for kind, pick_key in (("next_bar", "direction"), ("next_phase", "phase")):
        p = got[kind]
        if p is None:
            notes_extra.append(f"模型给的{'下一根' if kind == 'next_bar' else '下一段'}预测没过程序核对，这一块用的是按历史数的频率")
            continue
        public = {"unpredictable": p["unpredictable"], pick_key: p[pick_key], "probabilities": p["probabilities"],
                  "reasoning": p["reasoning"], "basis": {**base[kind]["basis"], "method": "ai"}, "note": texts.AI_PREDICTION_NOTE}
        ai_preds[kind] = public
        if kind == "next_bar":
            next_bar = public
        else:
            next_phase = public

    # ---- 闸门一（按模型的诊断）：不过就不进第二阶段
    ai_trend = diag["trend"]
    direction = trend_direction(ai_trend)
    ai_conf = float(diag["confidence"])
    eff_conf = round(min(ai_conf, float(snap.confidence)), 3)
    if eff_conf < ai_conf:
        overrides.append(f"把握度用的是程序的 {snap.confidence:g}：模型给的 {ai_conf:g} 更高，程序用两者中低的那个")
    blockers: list[str] = []
    if ai_trend != snap.trend:
        blockers.append(f"模型判断的趋势是「{lab['trend'][ai_trend]}」，按最近两个摆动高低点是「{lab['trend'][snap.trend]}」，"
                        "两者不一致时不出计划")
    if direction == "none":
        blockers.append("趋势是震荡（第 1 问），没有可以顺着做的方向")
    elif direction == "short" and not short_allowed:
        blockers.append("趋势向下，但 A 股普通账户不能做空，下降趋势里不出计划")
    if eff_conf < st.min_confidence:
        blockers.append(f"诊断把握度 {eff_conf:g} 低于「{st.label}」这一档的下限 {st.min_confidence:g}")
    prev = pl._previous(store, bars, bars.df, as_of)
    cont = checks_mod.continuity_check(prev, direction)
    if not cont["ok"]:
        blockers.append(cont["message"])

    answers = {**base["answers"], "q1_trend_structure": ai_trend}
    answer_texts = {n["node_id"]: n["answer_text"] for n in base["tree"]["nodes"] if n["stage"] == "diagnosis"}
    points = answer_texts["q1_trend_structure"].split("：", 1)[-1]
    answer_texts["q1_trend_structure"] = (f"{lab['q1_trend_structure'][ai_trend]}（模型的判断"
                                          + ("" if ai_trend == snap.trend else f"；按摆动点是{lab['trend'][snap.trend]}")
                                          + f"）：{points}")
    min_rr = max(st.min_rr, HARD_MIN_RR)
    patterns = [e for e in base["evidence"] if e["kind"] == "pattern_stat"]
    diag_ref = base["decision"]["diagnosis_ref"]
    evidence_store = {e["evidence_id"]: pl.Evidence(**{k: e[k] for k in pl.Evidence.__dataclass_fields__})
                      for e in base["evidence"]}
    ctx_map = {e["evidence_id"]: e["context"] for e in base["evidence"] if e.get("context")}

    def tree_head(trace) -> list[dict]:
        return pl._tree_nodes(trace, answer_texts, lab)[:7]          # 六问 + 闸门一

    proposal_public = None
    draft = None
    plan_public = None
    plan_checks: list[dict] = []
    head_trace = evaluate_decision_tree(answers, proposed_direction=direction, rr_ratio=0.0, evidence_qualified=False,
                                        within_risk_budget=True, entry_setup="none", direction_blockers=blockers,
                                        min_rr=min_rr)
    if blockers or is_index:
        # ---- 不进第二阶段
        why = ("闸门一没过：" + "；".join(blockers)) if blockers else "指数不能直接交易"
        session.stages.append({"stage": "decision", "skipped": why})
        if blockers:
            tree = {"nodes": pl._tree_nodes(head_trace, answer_texts, lab), "stopped_at": head_trace.stopped_at,
                    "final_action": head_trace.final_action, "final_order_type": "none", "reason": head_trace.reason}
        else:
            tree = _with_program_gates(tree_head(head_trace), base)
        raw = {"action": tree["final_action"], "order_type": "none",
               "direction": direction if direction in ("long", "short") else "none",
               "entry": 0.0, "stop_loss": 0.0, "take_profit": 0.0, "rr_ratio": 0.0, "position_size_pct": 0.0,
               "confidence": eff_conf, "evidence_ids": [p["evidence_id"] for p in patterns], "diagnosis_ref": diag_ref,
               "notes": tree["reason"]}
        verdict = validate_decision(raw, evidence_store=evidence_store, diagnosis_refs={diag_ref}, threshold=threshold,
                                    evidence_context=ctx_map)
    else:
        # ---- 第二阶段：决策
        setups = find_setups(feats, snap, direction, tick)
        ctx = _Ctx(direction, float(snap.close), float(snap.atr), tick, setups, evidence_store, ctx_map, diag_ref, threshold)
        inputs = _decision_inputs(base=base, bars=bars, feats=feats, snap=snap, diag=diag, diag_ref=diag_ref,
                                  direction=direction, eff_conf=eff_conf, st=st, risk=risk, setups=setups,
                                  patterns=patterns, threshold=threshold, store=store)
        got2 = session.stage("decision", prompts.decision_system(st.id), prompts.decision_user(inputs),
                             lambda obj: _check_decision(obj, ctx))
        raw = dict(got2["raw"])
        raw["notes"] = str(raw["notes"]).strip()
        proposal = got2["proposal"]
        if proposal is not None:
            # 模型给了"按规则成立"：闸门由程序重算
            setup: Setup = proposal["setup"]
            rr = proposal["rr_ratio"]
            program_plan = build_plan(feats, snap, setup, tick, risk)
            rr_edge = min(rr, program_plan.rr_ratio) if program_plan else rr
            ev_ok, ev_note, cited, _ = pl.evidence_gate(patterns, threshold, rr_edge, True, st)
            if rr_edge < rr:
                ev_note += (f"（交易者方程用的盈亏比是 {rr_edge:.2f}：程序按同一个形态算的；模型的 {rr:.2f} 更高，"
                            "但形态统计的胜率是按程序的止损、止盈量出来的）")
                overrides.append(f"交易者方程的盈亏比用程序按同一个形态算的 {rr_edge:.2f}，不用模型的 {rr:.2f}")
            e, sl, pos = proposal["entry"], proposal["stop_loss"], proposal["position_size_pct"]
            stop_pct = abs(e - sl) / e * 100
            cap = min(100.0, risk / stop_pct * 100)
            within = pos <= cap + 0.05
            risk_note = (f"仓位 {pos:g}% 没超过按单笔风险额度 {risk:g}% 算出的上限 {cap:.1f}%" if within else
                         f"仓位 {pos:g}% 超过了按单笔风险额度 {risk:g}% 算出的上限 {cap:.1f}%")
            accepted = st.accepts(setup.grade, eff_conf, diag["cycle_position"])
            entry_note = (f"{lab['setup'][setup.id]}（{setup.grade} 档：{lab['grade'][setup.grade]}），"
                          f"用{lab['order_type'][setup.order_type]}（模型选的）" if accepted else
                          f"模型选的是{lab['setup'][setup.id]}的 {setup.grade} 档（{lab['grade'][setup.grade]}），"
                          f"「{st.label}」这一档不认")
            rr_note = (f"盈亏比 {rr:.2f}（按模型给的三个价算）低于「{st.label}」这一档的下限 {st.min_rr:g}" if rr < min_rr else
                       f"盈亏比 {rr:.2f}（按模型给的三个价算），「{st.label}」这一档的下限是 {st.min_rr:g}")
            trace = evaluate_decision_tree(
                answers, proposed_direction=direction, rr_ratio=rr, evidence_qualified=ev_ok, within_risk_budget=within,
                entry_setup=setup.id, direction_blockers=[], min_rr=min_rr, rr_note=rr_note, evidence_note=ev_note,
                risk_note=risk_note, entry_accepted=accepted, entry_note=entry_note)
            tree = {"nodes": pl._tree_nodes(trace, answer_texts, lab), "stopped_at": trace.stopped_at,
                    "final_action": trace.final_action, "final_order_type": trace.final_order_type, "reason": trace.reason}
            ids = [str(x).strip() for x in raw["evidence_ids"]]
            if trace.final_action == "trade" and cited and cited["evidence_id"] not in ids:
                ids.insert(0, cited["evidence_id"])
                overrides.append(f"决策引用的证据里补上了闸门三实际依据的那条（{cited['evidence_id']}）")
            raw.update(rr_ratio=rr, evidence_ids=ids, direction=direction)
            ai_plan = _plan_public(proposal, snap=snap, tick=tick, risk=risk, program_plan=program_plan)
            proposal_public = ai_plan
            plan_checks = (checks_mod.plan_checks(ai_plan, snap, risk, short_allowed=short_allowed)
                           + [{"id": "entry_method", "ok": True,
                               "message": f"入场方式和规则认出的形态对得上：{lab['setup'][setup.id]}（{setup.grade} 档），"
                                          "入场价、止损都在这种入场方式该在的位置"}])
            if trace.final_action != "trade":
                overrides.append(f"模型给的是「按规则成立」，程序重算闸门没过，降成「{lab['action'][trace.final_action]}」："
                                 f"{trace.reason}")
                raw.update(action=trace.final_action, order_type="none", entry=0.0, stop_loss=0.0, take_profit=0.0,
                           rr_ratio=0.0, position_size_pct=0.0, notes=f"{raw['notes']} | [程序复核] {trace.reason}")
            verdict = validate_decision(raw, evidence_store=evidence_store, diagnosis_refs={diag_ref},
                                        threshold=threshold, evidence_context=ctx_map)
            if trace.final_action == "trade" and not verdict.downgraded:
                plan_public = ai_plan
            elif st.draft:
                draft = {**ai_plan, "blocked_by": [trace.reason] + list(verdict.downgrade_reasons)}
            if verdict.downgraded:
                overrides.append("决策引用的证据按门槛重新核对没过，降成观察：" + "；".join(verdict.downgrade_reasons))
        else:
            # 模型自己给的是观察 / 不做：闸门二到四照程序的计划走一遍给人看，结论用模型的
            tree = _with_program_gates(tree_head(head_trace), base, declined=(raw["action"], raw["notes"]))
            raw.update(order_type="none", entry=0.0, stop_loss=0.0, take_profit=0.0, rr_ratio=0.0, position_size_pct=0.0)
            verdict = validate_decision(raw, evidence_store=evidence_store, diagnosis_refs={diag_ref},
                                        threshold=threshold, evidence_context=ctx_map)

    decision = verdict.decision.to_dict()
    if plan_public is None and tree["final_action"] == "trade":         # 第二道把关降下来的：路径的结论跟着改
        tree = {**tree, "final_action": decision["action"], "final_order_type": "none",
                "reason": tree["reason"] + "；决策引用的证据重新核对没过，降成观察"}

    diag_checks = checks_mod.diagnosis_checks(diag, snap)
    for c in diag_checks:
        if c["id"] == "structure":
            c["message"] = (f"模型判断的趋势（{lab['trend'][ai_trend]}）和摆动点结构一致" if c["ok"] else
                            f"模型判断的趋势是「{lab['trend'][ai_trend]}」，按最近两个摆动高低点是「{lab['trend'][snap.trend]}」；"
                            "趋势是模型的判断，程序不替它改，但两者不一致时不出计划")
    checks = ([c for c in base["checks"] if c["id"] == "final_bars"]
              + diag_checks
              + [{"id": "as_of", "ok": True, "message": "as_of 是最后一根定下来的 K 线"},
                 {"id": "risk_events", "ok": True,
                  "message": "程序查出的风险事件都在" + ("（模型漏掉的已经补上）" if dropped else "")}]
              + plan_checks
              + [cont,
                 {"id": "evidence_recheck", "ok": not verdict.downgraded,
                  "message": ("决策引用的证据按门槛重新核对过" if not verdict.downgraded else
                              "决策引用的证据重新核对没过，结论降成观察：" + "；".join(verdict.downgrade_reasons))}])

    notes = list(base["notes"])
    head = (f"AI 模式（{session.provider_name or session.provider} · {session.model}）：诊断和决策由模型填写，程序逐条核对；"
            "闸门由程序重算，模型说了不算")
    notes[1:1] = [head, *overrides, *notes_extra]
    result = {
        **base, "mode": "ai", "notes": notes, "diagnosis": diag, "answers": answers, "tree": tree, "decision": decision,
        "plan": plan_public, "draft": draft, "checks": checks,
        "previous": pl._previous_public(prev, decision["action"], decision["direction"], store, bars),
        "next_bar": next_bar, "next_phase": next_phase, "usage": session.usage(),
        "ai": {"model": session.model, "provider": session.provider, "provider_name": session.provider_name,
               "stages": session.stages, "confidence_used": eff_conf, "proposal": proposal_public, "overrides": overrides,
               "program": {"trend": snap.trend, "cycle_position": snap.cycle_position, "confidence": snap.confidence,
                           "action": base["decision"]["action"], "direction": base["decision"]["direction"],
                           "order_type": base["decision"]["order_type"], "reason": base["tree"]["reason"]}},
    }
    return pl.plain(result), ai_preds


def _with_program_gates(head: list[dict], base: dict, declined: tuple[str, str] | None = None) -> dict:
    """闸门二以后照程序的计划走（程序模式的那几个节点原样拿来）；declined = (模型的结论, 理由) 时，
    走到第五道的那一步换成"模型不做"，结论用模型的。"""
    lab = texts.LABELS
    after = [n for n in base["tree"]["nodes"] if n["stage"] == "decision" and n["node_id"] != "g1_trend_alignment"]
    stopped, final, order, reason = (base["tree"]["stopped_at"], base["tree"]["final_action"],
                                     base["tree"]["final_order_type"], base["tree"]["reason"])
    if declined is not None:
        action, why = declined
        final, order = action, "none"
        if stopped in (None, "g5_entry_method"):
            text = f"模型的结论是「{lab['action'].get(action, action)}」：{why}"
            spec = next(n for n in ALL_NODES if n.node_id == "g5_entry_method")
            after = [n for n in after if n["node_id"] != spec.node_id]
            after.append({"node_id": spec.node_id, "order": spec.order, "stage": spec.stage, "question": spec.question,
                          "answer": "none", "answer_text": text, "passed": False, "note": text})
            stopped, reason = "g5_entry_method", text
    return {"nodes": head + after, "stopped_at": stopped, "final_action": final, "final_order_type": order,
            "reason": reason}
