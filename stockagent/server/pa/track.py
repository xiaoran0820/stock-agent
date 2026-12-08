"""事后跟踪（终端版方案 5.5）：分析以后的行情走到了哪一步。撮合规则和形态统计共用（`stats.simulate`）。

记录里存着跟踪依据（ref）：分析那天的日期和那天的收盘价（当时的复权口径）、计划的方向、单子、三个价、是不是 T+1。
之后有除权除息时，复权价整体会变：按"现在这份数据里那天的收盘 ÷ 当时记下的收盘"换算计划价，算完再换回去，
所以返回的价格和当时看到的计划是同一个口径。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..features.kline import bar_labels
from . import texts
from .plan import HOLD_BARS, TRIGGER_BARS, fmt
from .stats import r_multiple, simulate


def make_ref(as_of: str, close: float, plan: dict | None, t_plus_1: bool, timeframe: str, tick: float) -> dict:
    return {"date": as_of, "close": close, "timeframe": timeframe, "t_plus_1": t_plus_1, "tick": tick,
            "plan": None if not plan else {k: plan[k] for k in ("direction", "order_type", "entry", "stop_loss", "take_profit")}}


def track(ref: dict, bars: pd.DataFrame) -> dict:
    """ref 见 make_ref；bars 是现在已经定下来的同一周期的 K 线。分钟线的 ref["date"] 带时分（`bar_labels`）。"""
    dates, intraday = bar_labels(bars["date"]) if len(bars) else ([], False)
    tick = float(ref.get("tick") or 0.01)
    plan = ref.get("plan")
    try:
        i = dates.index(ref["date"])
    except ValueError:
        why = ("分钟 K 线只取得到最近一段，分析的那根已经不在里面了" if intraday or len(str(ref.get("date"))) > 10 else
               "分析那天的 K 线在现在的数据里找不到（可能停牌了，或者数据源改了）")
        return {"status": "unknown", "bars_since": None, "entry_date": None, "exit": None, "r_multiple": None,
                "notes": [why + "，跟踪不了"]}
    n_after = len(dates) - 1 - i
    if not plan:
        return {"status": None, "bars_since": n_after, "entry_date": None, "exit": None, "r_multiple": None,
                "notes": ["这次没有按规则成立的计划，没有可跟踪的"]}
    o, h, lo, c = (bars[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    scale = float(c[i]) / float(ref["close"]) if ref.get("close") else 1.0
    entry, stop, tp = (float(plan[k]) * scale for k in ("entry", "stop_loss", "take_profit"))
    days = np.unique(np.array([d[:10] for d in dates]), return_inverse=True)[1] if intraday else None
    out = simulate(o, h, lo, c, i + 1, len(c) - 1, direction=plan["direction"], order_type=plan["order_type"],
                   entry=entry, stop=stop, take_profit=tp, t_plus_1=bool(ref.get("t_plus_1")), days=days)
    notes: list[str] = []
    unit = texts.UNIT.get(ref.get("timeframe") or "1d", "日")
    if abs(scale - 1) > 1e-9:
        notes.append("分析以后有过除权除息，已经按复权换算回分析时的价格")
    if ref.get("t_plus_1"):
        notes.append("A 股当天买的当天不能卖：" + ("成交那天剩下的几根不检查止损止盈，最早下一个交易日的第一根才能卖"
                                              if intraday else "成交那一根不检查止损止盈"))
    entry_date = dates[out.fill_idx] if out.fill_idx is not None else None
    fill = out.fill_price / scale if out.fill_price is not None else None
    exit_ = None
    r = None
    if out.closed:
        exit_ = {"kind": out.exit_kind, "date": dates[out.exit_idx], "price": round(out.exit_price / scale, 6)}
        r = r_multiple(plan["direction"], plan["entry"], plan["stop_loss"], fill, exit_["price"])
    elif out.status == "triggered":
        r = r_multiple(plan["direction"], plan["entry"], plan["stop_loss"], fill, float(c[-1]) / scale)
        notes.append(f"已成交，按最后收盘算浮动 {r:+.2f}R；最多拿 {HOLD_BARS} 根{unit}K")
    if out.status == "waiting":
        notes.append(f"挂单还在等：已经过了 {n_after} 根，最多等 {TRIGGER_BARS} 根")
    elif out.status == "expired" and not out.closed:
        notes.append(f"挂了 {TRIGGER_BARS} 根都没成交，按规则作废")
    elif out.status == "invalidated":
        notes.append("还没成交价格就到了止损那一侧，形态在成交前就破了，按规则作废")
    if fill is not None:
        notes.insert(0, f"成交 {fmt(fill, tick)}（{entry_date}）")
    return {"status": out.status, "bars_since": n_after, "entry_date": entry_date,
            "exit": exit_, "r_multiple": r, "notes": notes}
