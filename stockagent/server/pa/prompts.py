"""价格行为 AI 模式的提示词（终端版方案 5.4、8.2、8.3），自己写的。

第一阶段（诊断）：给最近 60 根 K 线的表、程序量出来的特征、关键位表、六个问题，要模型只回一个 JSON 对象：
Diagnosis 的十二个字段，外加 `next_bar`、`next_phase` 两块预测（方案 8.3：模型给同样的结构，程序校验）。
趋势、周期位置、形态名、风险事件（只能加，程序查出的不能删）、把握度、两块预测是模型的判断；
其余照程序给的填，程序逐条核对，不对就把具体哪条告诉它重试（最多 2 次，见 `ai.py`）。

第二阶段（决策）：给它第一阶段的诊断、关键位表、按规则认得出的入场形态、证据表、闸门规则、交易倾向的说明，
要它只回 Decision 的 JSON。闸门由程序重算把关（`ai.py`），模型说了不算。

措辞守方案第 3 节：要模型别用的那几个词只在 `FORBIDDEN` 里，由代码拼进提示词；别的地方不出现它们。
"""

from __future__ import annotations

import json

from .decision_tree import DIAGNOSIS_NODES

FORBIDDEN = ("推荐", "建议买入", "建议卖出", "目标价", "必涨", "稳赚")
BARS_IN_PROMPT = 60         # 方案 5.4：最近 60 根


def _forbidden() -> str:
    return "、".join(f"「{w}」" for w in FORBIDDEN)


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(", ", ": "))


# ------------------------------------------------------------------ 第一阶段 ----

def diagnosis_system() -> str:
    return f"""你在一个股票研究工具里做价格行为分析的第一步：读一张 K 线表和程序量出来的特征，回答六个诊断问题，填一份诊断。
这个工具没有任何下单能力，分析结果只给用户自己看。你的回答会被程序逐条核对，过不了的会被退回重填。

只回一个 JSON 对象：不要 Markdown 代码块，不要在 JSON 前后写任何文字。字段：
- symbol、market、timeframe、as_of：照「程序给的事实」原样抄。
- trend：up / down / range 之一，你的判断（第 1 问）。程序按摆动高低点的机械判断也给你了，你可以不同意；
  但你判断的趋势和程序的不一致时，这次不会出计划（程序把关）。
- cycle_position：impulse（推动段）/ pullback（回调段）/ consolidation（盘整）/ reversal_watch（留意反转）之一，你的判断。
  要和趋势对得上：trend 是 range 时只能是 consolidation；trend 是 up 或 down 时只能是另外三个之一。
- key_levels：只能从「关键位表」里挑（挑你认为要紧的，最多 8 个），每个写 {{"price": 数, "kind": 种类, "distance_pct": 数}}，
  三项都照表里原样抄，不要自己算新的价位。
- volume_state（expanding / normal / shrinking）、volatility_state（expanding / normal / contracting）：照程序的（第 4、6 问）。
- last_bar_signal：{{"quality": 照程序的（第 3 问，strong / medium / weak）, "pattern": 你给的形态名（中文，十个字以内）}}。
- risk_events：字符串列表。「程序查出的风险事件」要全部原样保留，可以再加你从表里看出来的（每条一句话）。
- confidence：0 到 1 的数，你对这份诊断的把握。程序自己的把握度（按五项读数互相印证的比例算）也给你了；
  你的把握度只会让结论更谨慎，不会更激进：程序用两者中低的那个。
- next_bar：下一根 K 线的预测，{{"unpredictable": 真假, "direction": "up" / "down" / "flat" 或 null,
  "probabilities": {{"up": 整数, "down": 整数, "flat": 整数}} 或 null, "reasoning": 一两句依据}}。
- next_phase：大约 10 根以后处在哪个周期位置，{{"unpredictable": 真假, "phase": 四个周期位置之一或 null,
  "probabilities": {{"impulse": 整数, "pullback": 整数, "consolidation": 整数, "reversal_watch": 整数}} 或 null, "reasoning": 一两句依据}}。

两块预测的规矩：程序给了这只股票历史上同样状态下的频率、不分条件的基准和样本数，可以参考，也可以给你自己的判断，但
probabilities 是整数百分数、加起来正好 100；direction（或 phase）必须是概率最大的那个；看不出来（样本少、和基准比不出差别、
或者你没有把握）时 unpredictable 填 true，direction（phase）和 probabilities 都填 null。

用词：这是按规则的分析，不预测涨跌、不给买卖意见。所有文字里不要出现这些词：{_forbidden()}（「不是推荐」这种否定说法可以）。"""


def _bar_table(rows: list[dict], unit: str, intraday: bool = False) -> str:
    """分钟线的时间是这根走完的时刻，价格不复权。"""
    head = f"| {'时间' if intraday else '日期'} | 开 | 高 | 低 | 收 | 量比 | 摆动点 |\n|---|---|---|---|---|---|---|"
    lines = [head]
    for r in rows:
        mark = "、".join(x for x in (("摆动高点" if r.get("swing_high") else ""), ("摆动低点" if r.get("swing_low") else "")) if x)
        lines.append(f"| {r['date']} | {r['open']} | {r['high']} | {r['low']} | {r['close']} | {r['vol_ratio']} | {mark} |")
    basis = "不复权价，时间是这根走完的时刻" if intraday else "前复权价"
    sp = " " if unit[:1].isdigit() else ""                  # "60 根 5 分钟 K"
    return (f"最近 {len(rows)} 根{sp}{unit} K（已经定下来的、{basis}；量比 = 这一根的量 ÷ 前 20 根的平均量）：\n"
            + "\n".join(lines))


def _level_table(levels: list[dict]) -> str:
    lines = ["| 价位 | kind | 名字 | 支撑/阻力 | distance_pct | 离收盘几个 ATR |", "|---|---|---|---|---|---|"]
    for lv in levels:
        lines.append(f"| {lv['price']} | {lv['kind']} | {lv['label']} | {lv['role_text']} | {lv['distance_pct']} | {lv['distance_atr']} |")
    return "\n".join(lines)


def diagnosis_user(d: dict) -> str:
    """d：ai.py 准备好的数据（都已经是给人看的字符串或数）。"""
    questions = "\n".join(f"{n.order}. {n.question}" for n in DIAGNOSIS_NODES)
    events = "\n".join(f"- {e}" for e in d["risk_events"]) or "- （没有）"
    nb, nph = d["next_bar"], d["next_phase"]
    parts = [
        f"## 程序给的事实（照抄）\n{_j(d['facts'])}\n股票名：{d['name']}；最小价位 {d['tick']}。",
        "## K 线\n" + _bar_table(d["bars"], d["unit"], bool(d.get("intraday"))),
        "## 程序量出来的特征（六个问题的机械答案）\n" + "\n".join(f"- 第 {i} 问：{t}" for i, t in enumerate(d["answers"], 1)),
        "## 其他读数\n" + "\n".join(f"- {t}" for t in d["readings"]),
        "## 关键位表（key_levels 只能从这里挑，价格、kind、distance_pct 原样抄）\n" + _level_table(d["levels"]),
        "## 程序查出的风险事件（risk_events 里要全部保留）\n" + events,
        "## 六个诊断问题\n" + questions,
        "## 历史频率（预测的参考）\n"
        f"- 下一根：{nb['text']}\n  条件：{'；'.join(nb['conditions'])}；样本 {nb['samples']} 根；"
        f"不分条件的基准 {_j(nb['base_rate'])}；同样条件下 {_j(nb['conditional'])}\n"
        f"- 大约 {nph['horizon']} 根以后：{nph['text']}\n  条件：{'；'.join(nph['conditions'])}；样本 {nph['samples']} 根；"
        f"不分条件的基准 {_j(nph['base_rate'])}；同样条件下 {_j(nph['conditional'])}",
        "按上面的要求只回一个 JSON 对象。",
    ]
    return "\n\n".join(parts)


# ------------------------------------------------------------------ 第二阶段 ----

STANCE_TEXT = {
    "conservative": "交易倾向：保守。只在入场形态确认过（A 档）、各项读数互相印证时才给 trade；拿不准就写 observe。"
                    "盈亏比至少 2，交易者方程（胜率 × 盈亏比 − 败率）每笔平均至少要多出 0.2R。",
    "balanced": "交易倾向：均衡。A 档照认；趋势和周期位置都清楚（推动段或回调段、把握度不低于 0.7）时，次一档的 B 档也可以认。"
                "盈亏比至少 1.5，交易者方程每笔平均至少 0.1R。",
    "aggressive": "交易倾向：激进。还没确认的早期形态（C 档，比如刚碰到支撑、离突破还差一点就挂突破单）也可以认，"
                  "但 notes 里要写清它还差什么没确认。盈亏比至少 1.2，交易者方程不亏就行。",
    "extreme": "交易倾向：极度激进。只要规则算得出入场、止损、止盈三个价（D 档也算）就可以认。盈亏比至少 1.0，交易者方程不亏就行。"
               "硬规则过不了时程序会把结论降成观察，另给一份草案，标明卡在哪一条。",
}

COMMON_RULES = ("四档倾向都一样的硬规则（程序会重算，过不了就不成立）：证据过不了门槛；超出单笔风险额度；盈亏比不到 1.0；"
                "没有止损或止盈；一致性检查没过；和上一次还没结束的计划方向相反。")


def decision_system(stance_id: str) -> str:
    stance = STANCE_TEXT.get(stance_id, STANCE_TEXT["conservative"])
    return f"""你在一个股票研究工具里做价格行为分析的第二步：根据第一步的诊断、关键位、按规则认得出的入场形态、证据和闸门规则，填一份决策。
这个工具没有任何下单能力。trade（按规则成立）说的是这套规则在这一刻能给出入场、止损、止盈三个价、并且过了全部闸门，不是买卖的理由。
你给的决策会被程序重算把关：方向、盈亏比、证据、仓位、入场方式的条件都由程序核对，闸门不过的会被降成 observe 或 skip 并写明原因；
结构上不对的（字段缺、价位顺序反了、盈亏比和三个价对不上、入场方式的条件今天不成立、价位离收盘太远）会被退回重填。

只回一个 JSON 对象：不要 Markdown 代码块，不要在 JSON 前后写任何文字。字段：
{{"action": "trade" / "observe" / "skip", "order_type": "limit" / "breakout" / "market" / "none", "direction": "long" / "short" / "none",
 "entry": 数, "stop_loss": 数, "take_profit": 数, "rr_ratio": 数, "position_size_pct": 数, "confidence": 0 到 1 的数,
 "evidence_ids": ["证据 id", …], "diagnosis_ref": "…", "notes": "…"}}

闸门按顺序过，任一道不过就不是 trade：
一、方向和诊断的趋势同向：up 只能做多（long），down 只能做空（short），range 不做。
二、盈亏比 =（止盈 − 入场）÷（入场 − 止损），做空时 =（入场 − 止盈）÷（止损 − 入场），不低于这一档倾向的下限。
三、证据达标：证据表里的形态统计，样本够 30 笔的都不能低于对照，而且至少有一条达标；trade 时 evidence_ids 要引用你依据的那条形态统计。
四、仓位不超过单笔风险额度算出的上限：上限 = min(100, 单笔风险额度% ÷ 止损距离% × 100)，止损距离% = |入场 − 止损| ÷ 入场 × 100。
五、入场方式只能从「按规则认得出的入场形态」里选，并且这一档倾向要认它的档位：
   limit（回踩不破）：入场价在保护位和最后收盘之间（做多时 保护位 ≤ 入场 ≤ 收盘，做空反过来）；
   breakout（突破）：入场价在最后收盘外侧（做多在上方），不低于表里给的触发价（做空不高于）；
   market（市价）：入场价就是最后收盘。

价位：止损放在保护位外侧（做多在下方，做空在上方）；做多 止损 < 入场 < 止盈，做空 止盈 < 入场 < 止损；
rr_ratio 按三个价算、保留两位小数；价位都按最小价位取整。表里每个形态都附了程序按固定规则算的参考价，可以照用，也可以按关键位改。

不是 trade 时：order_type 填 none，entry、stop_loss、take_profit、rr_ratio、position_size_pct 都填 0，
notes 写清卡在哪一道、为什么。diagnosis_ref 原样抄给你的那个。confidence 是你对这份决策的把握。

{stance}
{COMMON_RULES}

notes 用中文写一两句依据；不预测涨跌、不就个人仓位给意见；不要出现这些词：{_forbidden()}（「不是推荐」这种否定说法可以）。"""


def _setup_table(setups: list[dict]) -> str:
    lines = ["| 形态 | 档位 | order_type | 入场 / 触发价 | 保护位 | 这一档倾向认不认 | 程序算的参考（止损 / 止盈 / 盈亏比） | 为什么认得出 |",
             "|---|---|---|---|---|---|---|---|"]
    for s in setups:
        ref = s["reference"] or "算不出三个价"
        lines.append(f"| {s['label']} | {s['grade']}（{s['grade_text']}） | {s['order_type']} | {s['entry']} | "
                     f"{s['protect_label']} {s['protect']} | {'认' if s['accepted'] else '不认'} | {ref} | {s['note']} |")
    return "\n".join(lines)


def _evidence_table(items: list[dict]) -> str:
    lines = ["| id | 是什么 | 样本外笔数 | 胜率 | 平均每笔 | 对照 | 达标 | 没达标的原因 |", "|---|---|---|---|---|---|---|---|"]
    for e in items:
        lines.append(f"| {e['id']} | {e['label']} | {e['sample_size']} | {e['win_rate']} | {e['avg_return_pct']} | "
                     f"{e['baseline']} | {'是' if e['qualified'] else '否'} | {e['fail_reason'] or ''} |")
    return "\n".join(lines)


def decision_user(d: dict) -> str:
    prev = d.get("previous") or "（没有上一次的记录）"
    cases = "\n".join(f"- {c}" for c in d.get("cases") or []) or "- （还没有）"
    parts = [
        f"## 诊断（第一步的结果，程序核对过）\n{_j(d['diagnosis'])}\ndiagnosis_ref：{d['diagnosis_ref']}\n"
        f"程序用的把握度：{d['confidence_used']}（{d['confidence_note']}）",
        f"## 最后一根\n收盘 {d['close']}；ATR(14) {d['atr']}；最小价位 {d['tick']}；方向：{d['direction_text']}",
        "## 关键位表\n" + _level_table(d["levels"]),
        "## 按规则认得出的入场形态（order_type 只能从这里选）\n" + _setup_table(d["setups"]),
        "## 证据表（evidence_ids 只能引用这里的 id）\n" + _evidence_table(d["evidence"])
        + ("\n" + d["evidence_note"] if d.get("evidence_note") else ""),
        f"## 单笔风险额度\n{d['risk_pct']}%（一笔打到止损时亏本金的百分之几；仓位上限按它算）",
        f"## 交易倾向的下限\n盈亏比至少 {d['min_rr']}；交易者方程每笔至少 {d['min_edge']}R；认的档位：{d['grades']}",
        "## 上一次\n" + prev,
        "## 同一个周期位置最近有结果的记录（经验库）\n" + cases,
        "按上面的要求只回一个 JSON 对象。",
    ]
    return "\n\n".join(parts)


# ------------------------------------------------------------------ 重试 ----

def retry_user(user: str, previous_text: str, problems: list[str]) -> str:
    """上一次没过校验：把原来的要求、上一次的回答、具体哪几条不对一起再发一次。"""
    shown = previous_text.strip()
    if len(shown) > 6000:
        shown = shown[:6000] + "…（后面省略）"
    listed = "\n".join(f"- {p}" for p in problems)
    return (f"{user}\n\n## 你上一次的回答\n{shown}\n\n## 没过程序核对的地方\n{listed}\n\n"
            "只改这些地方，其余照旧，重新只回一个 JSON 对象。")
