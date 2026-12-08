"""一致性检查（终端版方案 5.4 前半）：诊断和程序量出来的事实对不对得上，计划的三个价、盈亏比、仓位对不对，
和上一次的计划连不连得上。程序模式下这些照理都过（除了"不来回翻"），AI 模式下用它们挡住模型的错，没过的带着原因重试。

返回 `[{id, ok, message}]`。
"""

from __future__ import annotations

from ..features.kline import Snapshot
from . import texts
from .stance import HARD_MIN_RR

LEVEL_TOL_ATR = 0.2         # 诊断里的关键位要和程序算出的同类价位相差不到 0.2 个 ATR
DIST_TOL_PCT = 0.05         # distance_pct 要和价位、收盘对得上（差不到 0.05 个百分点）
ENTRY_MAX_ATR = 3.0         # 入场价离最后收盘不超过 3 个 ATR：再远就不是"这一刻"的计划了


def _c(cid: str, ok: bool, good: str, bad: str) -> dict:
    return {"id": cid, "ok": bool(ok), "message": good if ok else bad}


def diagnosis_checks(diag: dict, snap: Snapshot) -> list[dict]:
    lab = texts.LABELS
    out = []
    tr = diag.get("trend")
    out.append(_c("structure", tr == snap.trend,
                  f"趋势（{lab['trend'].get(tr, tr)}）和摆动点结构一致",
                  f"趋势写的是「{lab['trend'].get(tr, tr)}」，按最近两个摆动高点和低点应该是「{lab['trend'][snap.trend]}」"))
    cp = diag.get("cycle_position")
    ok = (tr == "range") == (cp == "consolidation")
    out.append(_c("cycle_vs_trend", ok, "周期位置和趋势对得上",
                  f"周期位置「{lab['cycle_position'].get(cp, cp)}」和趋势「{lab['trend'].get(tr, tr)}」对不上"
                  "（盘整只配震荡，推动、回调、留意反转只配有方向的趋势）"))
    facts = []
    if diag.get("volume_state") != snap.volume_state:
        facts.append(f"量能应为「{lab['volume_state'][snap.volume_state]}」")
    if diag.get("volatility_state") != snap.volatility_state:
        facts.append(f"波动应为「{lab['volatility_state'][snap.volatility_state]}」")
    q = (diag.get("last_bar_signal") or {}).get("quality")
    if q != snap.bar.quality:
        facts.append(f"最后一根的强弱应为「{lab['quality'][snap.bar.quality]}」")
    out.append(_c("facts", not facts, "量能、波动、最后一根的强弱和程序量出来的一致", "；".join(facts)))
    bad_levels = []
    for lv in diag.get("key_levels") or []:
        same = [x for x in snap.levels if x.kind == lv.get("kind")]
        price = float(lv.get("price") or 0)
        if not any(abs(x.price - price) <= LEVEL_TOL_ATR * snap.atr for x in same):
            bad_levels.append(f"{price:g}（{lab['level_kind'].get(lv.get('kind'), lv.get('kind'))}）不在程序算出的关键位里")
            continue
        expect = (price - snap.close) / snap.close * 100
        if abs(expect - float(lv.get("distance_pct") or 0)) > DIST_TOL_PCT:
            bad_levels.append(f"{price:g} 的距离应为 {expect:.2f}%")
    out.append(_c("levels", not bad_levels, "关键位都出自程序算出的价位，距离算得对", "；".join(bad_levels)))
    return out


def plan_checks(plan: dict | None, snap: Snapshot, risk_pct: float, *, short_allowed: bool) -> list[dict]:
    if not plan:
        return []
    out = []
    d, e, s, t = plan["direction"], float(plan["entry"]), float(plan["stop_loss"]), float(plan["take_profit"])
    order_ok = (s < e < t) if d == "long" else (t < e < s)
    out.append(_c("prices", order_ok, "止损、入场、止盈的顺序对",
                  "做多要止损 < 入场 < 止盈，做空要止盈 < 入场 < 止损" if d in ("long", "short") else "方向不对"))
    out.append(_c("direction", d == "long" or (d == "short" and short_allowed), "方向在这个市场能做",
                  "A 股普通账户不能做空"))
    rr = abs(t - e) / abs(e - s) if order_ok and e != s else 0.0
    out.append(_c("rr", order_ok and abs(rr - float(plan["rr_ratio"])) <= 0.02 and rr >= HARD_MIN_RR,
                  f"盈亏比 {rr:.2f} 按三个价算得对，且不低于底线 {HARD_MIN_RR:g}",
                  f"按三个价算盈亏比是 {rr:.2f}，写的是 {float(plan['rr_ratio']):.2f}；底线是 {HARD_MIN_RR:g}"))
    stop_pct = abs(e - s) / e * 100 if e else 0.0
    cap = min(100.0, risk_pct / stop_pct * 100) if stop_pct else 0.0
    out.append(_c("budget", float(plan["position_size_pct"]) <= cap + 0.05,
                  f"仓位 {float(plan['position_size_pct']):g}% 没超过按单笔风险额度算出的上限 {cap:.1f}%",
                  f"仓位 {float(plan['position_size_pct']):g}% 超过了按单笔风险额度 {risk_pct:g}% 算出的上限 {cap:.1f}%"))
    out.append(_c("entry_near", abs(e - snap.close) <= ENTRY_MAX_ATR * snap.atr,
                  "入场价离最后收盘不远", f"入场价离最后收盘超过 {ENTRY_MAX_ATR:g} 个平均波幅"))
    return out


def continuity_check(previous: dict | None, direction: str) -> dict:
    """上一次的计划还没结束（等待触发或已成交）时，不出反方向的计划。"""
    if not previous or not previous.get("plan_direction") or direction not in ("long", "short"):
        return _c("continuity", True, "和上一次的计划连得上", "")
    status = previous.get("plan_status")
    active = status in ("waiting", "triggered")
    flip = previous["plan_direction"] != direction
    lab = texts.LABELS
    where = {"waiting": "还在等触发", "triggered": "已经成交、还拿着"}.get(status or "", "")
    return _c("continuity", not (active and flip), "和上一次的计划连得上",
              f"上一次（{previous.get('as_of')}）的{lab['direction'][previous['plan_direction']]}计划{where}，"
              "这次方向相反，按规则不来回翻")
