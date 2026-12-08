"""价格行为模块给人看的文字：只在这里有一份，网页从 `GET /api/pa/meta` 取，助手的工具说明也从这里拼。

措辞守终端版方案第 3 节：说法只用"符合条件 / 按规则 / 信号 / 历史回测 / 历史频率"，不出现"推荐 / 建议买入 / 目标价 / 必涨"
（"不是推荐"这种否定说法除外）。`tests/test_pa_words.py` 逐字检查这里的全部文字和接口的返回。
"""

from __future__ import annotations

from ..features import kline as fk
from .decision_tree import ALL_NODES

DISCLAIMER = (
    "这是按写明的规则、用已经收盘的 K 线机械地算出来的分析，不是投资建议，也不预测涨跌；"
    "「按规则成立」说的是这套规则在这一刻能给出入场、止损、止盈三个价，并且过了全部闸门，不是买卖的理由。"
    "策略是纪律，不是预测：这个项目自己做过的研究里（35 种强化学习练法、38 个找规律的检验、三个自有买卖策略的评估），"
    "没有一种办法稳定地跑赢一直拿着（买入持有）。所以每个结论都附上了证据、对照和历史上的局限。"
)

PREDICTION_NOTE = "这是按这只股票自己的历史数出来的频率，不是买卖依据；命中率和「永远猜最常见的那种」放在一起对照。"

UNIT = {"1d": "日", "1w": "周", "1M": "月"}
TIMEFRAMES = [
    {"id": "1d", "label": "日线"},
    {"id": "1w", "label": "周线"},
    {"id": "1M", "label": "月线"},
]

LABELS: dict[str, dict[str, str]] = {
    "q1_trend_structure": {"up": "抬高（趋势向上）", "down": "降低（趋势向下）", "range": "无序（震荡）"},
    "q2_range_position": {"upper": "上部", "middle": "中部", "lower": "下部"},
    "q3_last_bar_strength": {"strong": "强", "medium": "中", "weak": "弱"},
    "q4_volume_state": {"expanding": "放大", "normal": "持平", "shrinking": "萎缩"},
    "q5_near_key_level": {"near": "近（不到 1 个平均波幅）", "far": "远"},
    "q6_volatility_state": {"expanding": "扩张", "normal": "正常", "contracting": "收缩"},
    "trend": {"up": "上升", "down": "下降", "range": "震荡"},
    "cycle_position": {"impulse": "推动段", "pullback": "回调段", "consolidation": "盘整", "reversal_watch": "留意反转"},
    "volume_state": {"expanding": "放量", "normal": "量能持平", "shrinking": "缩量"},
    "volatility_state": {"expanding": "波动扩张", "normal": "波动正常", "contracting": "波动收缩"},
    "quality": {"strong": "强", "medium": "中", "weak": "弱"},
    "bias": {"bull": "偏多", "bear": "偏空", "neutral": "中性"},
    "level_kind": {"prev_high": "前高", "prev_low": "前低", "round": "整数关口", "ma": "均线"},
    "role": {"support": "支撑", "resistance": "阻力"},
    "action": {"trade": "按规则成立", "observe": "观察", "skip": "不做"},
    "order_type": {"limit": "限价单", "breakout": "突破单", "market": "市价单", "none": "无"},
    "direction": {"long": "做多", "short": "做空", "none": "无"},
    "mode": {"program": "程序", "ai": "AI", "ai_degraded": "AI 没成，用的是程序的结果"},
    "setup": {"pullback_hold": "回踩不破", "volume_breakout": "放量突破", "strong_expanding": "强势放量", "none": "没有"},
    "grade": {"A": "确认过的", "B": "次一档", "C": "更早、还没确认", "D": "只要算得出三个价"},
    "status": {"waiting": "等待触发", "triggered": "已触发、持有中", "stopped": "打到止损", "target": "到了止盈",
               "invalidated": "没触发就失效", "expired": "到期了结", "unknown": "跟踪不了"},
    "exit_kind": {"stop": "止损", "target": "止盈", "time": "到期按收盘了结"},
    "relation": {"same": "和上一次一样", "changed": "和上一次不一样", "reversed": "和上一次方向相反"},
    "evidence_kind": {"signal_stat": "策略信号统计", "pattern_stat": "形态统计", "backtest_report": "回测报告"},
    "next_bar": {"up": "收阳", "down": "收阴", "flat": "平"},
    "check": {"ok": "通过", "fail": "没通过"},
}

FIELDS: dict[str, str] = {
    "as_of": "分析用的最后一根已经定下来的 K 线（收盘以后再过一段才算定下来：A 股 15:35、港股 16:20、美股 16:20）。",
    "confidence": "诊断的把握度：0.1 + 0.8 × （和诊断一致的核对项 ÷ 能算的核对项）。核对项是收盘和 20 均线、20 和 60 均线、"
                  "最近的摆动点、20 均线的方向、区间位置，按趋势方向取。",
    "cycle_position": "周期位置，依次判断、先中先算：收盘跌破最近的摆动低点（下降趋势里是升破摆动高点）→ 留意反转；"
                      "趋势是震荡 → 盘整；顺着趋势在 20 根区间的上部（下降趋势是下部），这一根有力或者创了新高、"
                      "而且没有收在反方向那头 → 推动段；其余 → 回调段。",
    "key_levels": "关键位：最近 3 个前高、3 个前低（摆动点左右各 3 根确认）、250 根内的最高最低、"
                  "上下各一个整数关口（价格所在数量级的一半为间隔）、20/60/120/250 均线。",
    "distance_pct": "价位离收盘多远，百分比，负数在下方。",
    "distance_atr": "价位离收盘几个 ATR(14)（14 根真实波幅的平均），负数在下方。",
    "vol_ratio": "量比：这一根的量 ÷ 前 20 根的平均量。≥ 1.5 算放大，≤ 0.7 算萎缩。",
    "vola_ratio": "波动比：近 5 根的平均真实波幅 ÷ 近 20 根的。≥ 1.2 算扩张，≤ 0.8 算收缩。",
    "range_position": "收盘在最近 20 根最高最低之间的位置，0 是最低、1 是最高；三等分为下部、中部、上部。",
    "entry": "入场价：限价单挂在支撑上方 0.1 个 ATR；突破单挂在突破那根最高价（或关键位）上方一个最小价位；市价单以最后收盘为参考。",
    "stop_loss": "止损价：保护位（支撑、突破的关键位、信号 K 线的低点）再让出 0.5 个 ATR，且离入场至少 1 个 ATR；做空对称。",
    "take_profit": "止盈价：入场上方最近的前高（做空看下方最近的前低）；上方没有前高时，按最近一段上涨的高度量出去。"
                   "整数关口和均线不当止盈位。",
    "rr_ratio": "盈亏比 = (止盈 − 入场) ÷ (入场 − 止损)。四档倾向的下限：保守 2.0、均衡 1.5、激进 1.2、极度激进 1.0。",
    "position_size_pct": "仓位上限 = 单笔风险额度 ÷ 止损距离（%），最多 100%。只是按你设的风险额度机械算出的上限，不是仓位建议。",
    "risk_pct": "单笔风险额度：一笔打到止损时，亏损占本金的百分比。由你自己设，默认 1%。",
    "evidence": "证据：这只股票自己的历史上，按同样的规则做会怎样。样本外指最后 30% 的时间，规则不在那段上挑。",
    "qualified": "证据达标：样本外的笔数 ≥ 30，且平均每笔收益不低于对照（每天都进场、持有同样天数的平均收益）。",
    "baseline_avg_return_pct": "对照：样本外这段里，每天都进场、持有同样天数的平均收益（扣同样的费用）。",
    "buy_hold_pct": "样本外这段从头拿到尾（买入持有）的收益。做空方向是反过来算的。",
    "holding_days": "证据里平均每笔持有的 K 线根数，对照按这个天数算。",
    "trader_equation": "交易者方程：胜率 × 盈亏比 − (1 − 胜率)，即平均每笔赚几倍的风险（R）。胜率用证据里样本外量出来的数。",
    "r_multiple": "这笔赚了几倍的风险：(出场 − 成交) ÷ (成交 − 止损)，做空对称。",
    "next_bar": "下一根 K 线：在这只股票自己的历史里找周期位置和最后一根偏向都一样的日子，数它们下一根收阳、收阴还是平"
                "（实体不到 0.1 个 ATR 算平）。样本不到 30，或者和不分条件的基准比不出差别（95% 区间包含基准），就是看不出来。",
    "next_phase": "下一段行情：同样的办法，看 10 根以后处在哪个周期位置。",
    "brier": "Brier 分数：每次预测的各项概率和实际结果之差的平方和，越小越好（三种结果时在 0 到 2 之间）。",
    "stance": "交易倾向：只调边缘情况怎么取舍（认哪些入场形态、诊断把握度和盈亏比的下限、交易者方程的余量），"
              "证据门槛、风险额度、止损止盈必须有、一致性检查、不来回翻这几条硬规则四档都一样。",
    "draft": "草案：只有「极度激进」这一档在硬规则没过时也给出带三个价的草案，标明卡在哪一条；结论仍然是观察或不做。",
}

LIMITS = [
    "只用已经定下来的 K 线：今天的日 K 收盘后还要等一会儿（A 股 15:35、港股 16:20、美股 16:20）才算数；周线、月线要等这一周、这个月过完。",
    "关键位、摆动点、形态都是按固定的规则算的，和人眼看图会有出入；摆动点要右边 3 根收完才确认，最近 3 根里的高低点还算不上。",
    "证据只来自这一只股票自己的历史，样本外只有最后 30% 的时间，笔数常常不到 30，这时一律只给观察。",
    "回测和跟踪按收盘后的日 K 判断：同一根 K 线里既碰到止损又碰到止盈时，按止损算；跳空时按开盘价成交。"
    "A 股当天买的当天不能卖，成交那一根不检查止损止盈。",
    "费用按各市场的默认费率加每边 0.05% 的滑点估算；没算涨跌停封板买不到卖不出、停牌、整手数的影响。",
    "港股的最小价位按最近 20 根的价格推断（2025 年起港交所分阶段缩小了价位），推断不出时按旧的价位表。",
    "做空方向只给港股、美股（A 股普通账户不能做空）；融券的成本和能不能借到券都没有算。",
    "下一根 K 线、下一段行情的预测是历史频率，不是买卖依据；命中率要攒够次数才看得出东西。",
]

STANCES = [
    {"id": "conservative", "label": "保守", "default": True,
     "summary": "只认确认过的入场形态；诊断把握度至少 0.7；盈亏比至少 2.0；交易者方程要有明显余量（每笔平均至少 0.2R）。"},
    {"id": "balanced", "label": "均衡", "default": False,
     "summary": "趋势和周期位置明确时，也认次一档的入场形态；把握度至少 0.55；盈亏比至少 1.5；交易者方程至少 0.1R。"},
    {"id": "aggressive", "label": "激进", "default": False,
     "summary": "也认更早、还没确认的入场形态；把握度至少 0.4；盈亏比至少 1.2；交易者方程不亏就行。"},
    {"id": "extreme", "label": "极度激进", "default": False,
     "summary": "只要规则算得出入场、止损、止盈三个价就认；把握度至少 0.25；盈亏比至少 1.0；交易者方程不亏就行。"
                "硬规则没过时也给一份草案，标明卡在哪一条。"},
]

HARD_RULES = [
    "证据过不了门槛（样本外笔数 ≥ 30、不低于对照）就不成立",
    "超出你设的单笔风险额度就不成立（仓位按额度算出来，不会超）",
    "盈亏比不到 1.0 不成立",
    "止损、止盈必须有",
    "一致性检查必须过",
    "和上一次的计划要连得上：上一次的计划还没结束时，不出反方向的计划",
]

QUESTION_HELP = {
    "q1_trend_structure": "看最近两个摆动高点和两个摆动低点（左右各 3 根确认）。都抬高算向上、都降低算向下，其余算震荡；相差不到 0.1 个 ATR 算一样高。",
    "q2_range_position": "最近 20 根的最高最低之间三等分。",
    "q3_last_bar_strength": "实体超过全幅一半、并且收在顺着实体方向的三分之一里算强；只占一样算中；都不占算弱。",
    "q4_volume_state": "这一根的量 ÷ 前 20 根的平均量：≥ 1.5 放大，≤ 0.7 萎缩。",
    "q5_near_key_level": "最近的关键位离收盘不到 1 个 ATR(14) 算近。",
    "q6_volatility_state": "近 5 根平均真实波幅 ÷ 近 20 根：≥ 1.2 扩张，≤ 0.8 收缩。",
}

EVIDENCE_NOTES = [
    "形态统计：在这只股票自己的历史上，每天都按同一套规则（同一档倾向）看能不能出计划，能出就照跟踪规则模拟到止损、止盈或到期；"
    "只统计最后 30% 时间（样本外）里的。笔数、胜率、平均每笔、年化、最大回撤五个数都按不重叠的算——一个人照规则做、"
    "一笔没结束不开下一笔时实际会做的那些；30 笔的门槛也按它。逐日的数（每个会出计划的日子各算一笔）在明细里照样给，"
    "但相邻几天常常是同一段行情、甚至同一根成交，不是独立的样本，笔数会比实际能做的多得多。",
    "三个自有策略（吊灯止损、波动率目标、趋势投票）的证据是它们在这只股票同一段行情上的回测，样本外同样是最后 30%；"
    "它们和价格行为规则无关，放在这里作对照。",
    "对照的算法：样本外这段里每天都进场、持有同样根数，平均每笔收益（扣同样的费用）。证据要不低于它才算达标。",
]


def meta(ai_available: bool) -> dict:
    """`GET /api/pa/meta`。"""
    return {
        "tree": [{"node_id": n.node_id, "order": n.order, "stage": n.stage, "question": n.question,
                  "help": QUESTION_HELP.get(n.node_id, "")} for n in ALL_NODES],
        "labels": LABELS,
        "fields": FIELDS,
        "limits": LIMITS,
        "disclaimer": DISCLAIMER,
        "prediction_note": PREDICTION_NOTE,
        "risk_pct": {"default": 1.0, "min": 0.1, "max": 5.0},
        "stances": STANCES,
        "hard_rules": HARD_RULES,
        "timeframes": TIMEFRAMES,
        "evidence_notes": EVIDENCE_NOTES,
        "thresholds": {
            "swing_k": fk.SWING_K, "range_bars": fk.RANGE_BARS, "vol_expand": fk.VOL_EXPAND, "vol_shrink": fk.VOL_SHRINK,
            "atr_n": fk.ATR_N, "vola_expand": fk.VOLA_EXPAND, "vola_contract": fk.VOLA_CONTRACT,
            "near_atr": fk.NEAR_ATR, "ma_windows": list(fk.MA_WINDOWS),
        },
        "ai_available": bool(ai_available),
    }
