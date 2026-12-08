"""自研决策树 v0（全部原创题目与闸门逻辑，按《启动包 P0 规格》第四节实现）。

结构分为两段：
- 诊断段（节点 1~6）：必须全部答完才允许进入决策段；
- 决策段（节点 7~11）：闸门式，任一闸门不通过立即停止并记录路径，供呈现层画决策路径图。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence


@dataclass(frozen=True)
class TreeNodeSpec:
    node_id: str
    order: int
    stage: str  # "diagnosis" | "decision"
    question: str


DIAGNOSIS_NODES: tuple[TreeNodeSpec, ...] = (
    TreeNodeSpec(
        "q1_trend_structure",
        1,
        "diagnosis",
        "大周期高低点结构是抬高、降低，还是无序？（抬高=趋势向上，降低=向下，无序=震荡）",
    ),
    TreeNodeSpec(
        "q2_range_position",
        2,
        "diagnosis",
        "当前价在最近 20 根 K 线区间的上部、中部还是下部？",
    ),
    TreeNodeSpec(
        "q3_last_bar_strength",
        3,
        "diagnosis",
        "最近一根已收盘 K 线：实体占全幅比例过半且收在极端三分之一内吗？（是=信号强）",
    ),
    TreeNodeSpec(
        "q4_volume_state",
        4,
        "diagnosis",
        "本根量能相对 20 根均量是放大、持平还是萎缩？",
    ),
    TreeNodeSpec(
        "q5_near_key_level",
        5,
        "diagnosis",
        "价格离最近的关键位（前高、前低、整数关口、重要均线）距离小于一个平均波幅吗？",
    ),
    TreeNodeSpec(
        "q6_volatility_state",
        6,
        "diagnosis",
        "波动在扩张还是收缩？（近 5 根平均波幅对比近 20 根）",
    ),
)

DECISION_NODES: tuple[TreeNodeSpec, ...] = (
    TreeNodeSpec(
        "g1_trend_alignment",
        7,
        "decision",
        "闸门一：拟交易方向与第 1 问的趋势同向吗？不同向只许 observe。"
        "（同时要求诊断把握度够这一档倾向的下限、不和上一次还没结束的计划反向；A 股不出做空方向）",
    ),
    TreeNodeSpec(
        "g2_rr_ratio",
        8,
        "decision",
        "闸门二：按关键位算出的止损距离，对应目标位盈亏比达到 2 吗？不到只许 observe。"
        "（2 是保守这一档的下限；均衡 1.5、激进 1.2、极度激进 1.0，1.0 是四档共同的底线）",
    ),
    TreeNodeSpec(
        "g3_evidence_threshold",
        9,
        "decision",
        "闸门三：量化证据达标吗（sample_size>=30 且 out_of_sample=true）？不达标只许 observe。"
        "（另外要求平均收益不低于对照，交易者方程的余量够这一档倾向的要求）",
    ),
    TreeNodeSpec(
        "g4_risk_budget",
        10,
        "decision",
        "闸门四：拟开仓位在本策略单笔风险额度内吗？超额则按额度缩放或 skip。",
    ),
    TreeNodeSpec(
        "g5_entry_method",
        11,
        "decision",
        "通过全部闸门后选入场方式：回踩关键位未破用限价；放量突破关键位用突破单；信号强且量能扩张可用市价；其余 skip 并写明原因。",
    ),
)

ALL_NODES: tuple[TreeNodeSpec, ...] = DIAGNOSIS_NODES + DECISION_NODES
DIAGNOSIS_NODE_IDS: tuple[str, ...] = tuple(n.node_id for n in DIAGNOSIS_NODES)


@dataclass(frozen=True)
class NodeRecord:
    node_id: str
    order: int
    stage: str
    answer: object
    passed: bool | None
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "order": self.order,
            "stage": self.stage,
            "answer": self.answer,
            "passed": self.passed,
            "note": self.note,
        }


@dataclass(frozen=True)
class DecisionTreeTrace:
    """决策树执行轨迹，落盘后供呈现层绘制决策路径图。"""

    nodes: tuple[NodeRecord, ...]
    stopped_at: str | None
    final_action: str
    final_order_type: str
    reason: str

    def to_dict(self) -> dict:
        return {
            "nodes": [n.to_dict() for n in self.nodes],
            "stopped_at": self.stopped_at,
            "final_action": self.final_action,
            "final_order_type": self.final_order_type,
            "reason": self.reason,
        }


class DecisionTreeError(ValueError):
    """决策树输入不完整或不合法。"""


def evaluate_decision_tree(
    diagnosis_answers: Mapping[str, object],
    *,
    proposed_direction: str,
    rr_ratio: float,
    evidence_qualified: bool,
    within_risk_budget: bool,
    scaled_to_budget: bool = False,
    entry_setup: str = "none",
    direction_blockers: Sequence[str] = (),
    min_rr: float = 2.0,
    rr_note: str = "",
    evidence_note: str = "",
    risk_note: str = "",
    entry_accepted: bool | None = None,
    entry_note: str = "",
) -> DecisionTreeTrace:
    """按自研决策树 v0 执行两段式评估并返回完整路径记录。

    entry_setup 取值：
    - "pullback_hold" -> limit（回踩关键位未破用限价）
    - "volume_breakout" -> breakout（放量突破关键位用突破单）
    - "strong_expanding" -> market（信号强且量能扩张可用市价）
    - 其他 -> skip

    终端版追加的参数（都有默认值，不传时和 v0 一样）：
    - direction_blockers：闸门一另外不通过的原因（把握度不够这一档的下限、和上一次没结束的计划反向、A 股不做空）；
    - min_rr：闸门二的盈亏比下限（随交易倾向，见 pa/stance.py）；rr_note、evidence_note、risk_note 换掉默认的说明；
    - entry_accepted：这一档倾向认不认这个入场形态（None 表示只看 entry_setup，和 v0 一样），entry_note 是说明。
    """
    missing = [nid for nid in DIAGNOSIS_NODE_IDS if nid not in diagnosis_answers or diagnosis_answers[nid] is None]
    if missing:
        raise DecisionTreeError(f"诊断段未答完，禁止进入决策段，缺少节点: {', '.join(missing)}")

    records: list[NodeRecord] = [
        NodeRecord(n.node_id, n.order, n.stage, diagnosis_answers[n.node_id], True)
        for n in DIAGNOSIS_NODES
    ]

    trend = str(diagnosis_answers["q1_trend_structure"])
    aligned = (
        (trend == "up" and proposed_direction == "long")
        or (trend == "down" and proposed_direction == "short")
    )
    blockers = [b for b in direction_blockers if b]
    g1_ok = aligned and not blockers
    if g1_ok:
        g1_note = "同向通过"
    elif blockers:
        g1_note = "；".join(blockers) + "，降级为 observe"
    else:
        g1_note = "方向与趋势不同向，降级为 observe"
    records.append(
        NodeRecord(
            "g1_trend_alignment",
            7,
            "decision",
            {"trend": trend, "direction": proposed_direction},
            g1_ok,
            g1_note,
        )
    )
    if not g1_ok:
        return DecisionTreeTrace(
            nodes=tuple(records),
            stopped_at="g1_trend_alignment",
            final_action="observe",
            final_order_type="none",
            reason="闸门一未通过：" + ("；".join(blockers) if blockers else "拟交易方向与大周期趋势不同向"),
        )

    rr_ok = rr_ratio >= min_rr
    records.append(
        NodeRecord(
            "g2_rr_ratio",
            8,
            "decision",
            rr_ratio,
            rr_ok,
            rr_note or ("盈亏比达标" if rr_ok else f"盈亏比 {rr_ratio:.2f} < {min_rr:.1f}，降级为 observe"),
        )
    )
    if not rr_ok:
        return DecisionTreeTrace(
            nodes=tuple(records),
            stopped_at="g2_rr_ratio",
            final_action="observe",
            final_order_type="none",
            reason="闸门二未通过：" + (rr_note or f"盈亏比 {rr_ratio:.2f} 未达到 {min_rr:.1f}"),
        )

    records.append(
        NodeRecord(
            "g3_evidence_threshold",
            9,
            "decision",
            bool(evidence_qualified),
            bool(evidence_qualified),
            evidence_note or ("量化证据达标" if evidence_qualified else "量化证据未达标，降级为 observe"),
        )
    )
    if not evidence_qualified:
        return DecisionTreeTrace(
            nodes=tuple(records),
            stopped_at="g3_evidence_threshold",
            final_action="observe",
            final_order_type="none",
            reason="闸门三未通过：" + (evidence_note or "量化证据未达标"),
        )

    risk_ok = within_risk_budget or scaled_to_budget
    records.append(
        NodeRecord(
            "g4_risk_budget",
            10,
            "decision",
            {"within_budget": within_risk_budget, "scaled": scaled_to_budget},
            risk_ok,
            risk_note or ("额度内通过"
                          if within_risk_budget
                          else ("已按额度缩放通过" if scaled_to_budget else "超出单笔风险额度且未缩放，skip")),
        )
    )
    if not risk_ok:
        return DecisionTreeTrace(
            nodes=tuple(records),
            stopped_at="g4_risk_budget",
            final_action="skip",
            final_order_type="none",
            reason="闸门四未通过：" + (risk_note or "拟开仓位超出单笔风险额度"),
        )

    entry_map = {
        "pullback_hold": ("trade", "limit", "回踩关键位未破，使用限价单"),
        "volume_breakout": ("trade", "breakout", "放量突破关键位，使用突破单"),
        "strong_expanding": ("trade", "market", "信号强且量能扩张，使用市价单"),
    }
    action, order_type, note = entry_map.get(
        entry_setup, ("skip", "none", f"入场形态不满足条件（{entry_setup}），跳过")
    )
    if entry_accepted is not None:
        if entry_accepted and entry_setup in entry_map:
            note = entry_note or note
        else:
            action, order_type = "skip", "none"
            note = entry_note or f"入场形态不满足条件（{entry_setup}），跳过"
    records.append(
        NodeRecord(
            "g5_entry_method",
            11,
            "decision",
            entry_setup,
            action == "trade",
            note,
        )
    )
    return DecisionTreeTrace(
        nodes=tuple(records),
        stopped_at=None if action == "trade" else "g5_entry_method",
        final_action=action,
        final_order_type=order_type,
        reason=note,
    )
