"""交易倾向四档（终端版方案 8.2）：只调边缘情况怎么取舍，硬规则四档都一样。

一档比一档宽的只有四样：认哪些入场形态（A 确认过的 / B 次一档 / C 更早、还没确认 / D 只要算得出三个价）、
诊断把握度的下限、盈亏比的下限、交易者方程的余量。证据门槛、风险额度、止损止盈必须有、一致性检查、不来回翻，
四档都一样（`pipeline` 里按同一套规则判断）。

把握度下限按"5 项核对里至少几项一致"定：0.7 要 4 项（0.74）、0.55 要 3 项（0.58）、0.4 要 2 项（0.42）、0.25 要 1 项（0.26）。
盈亏比下限：保守沿用 P0 规格的 2.0，硬规则的底线是 1.0，中间两档取 1.5、1.2。
交易者方程的余量用 R（一倍止损距离）计：保守要每笔平均至少多赚 0.2R，均衡 0.1R，激进和极度激进只要不亏（≥ 0）。
"""

from __future__ import annotations

from dataclasses import dataclass

from . import texts


@dataclass(frozen=True)
class Stance:
    id: str
    label: str
    grades: tuple[str, ...]         # 认哪几档入场形态
    min_confidence: float
    min_rr: float
    min_edge: float                 # 交易者方程的余量（R）
    draft: bool                     # 硬规则没过时也给草案（只有极度激进）
    b_needs_clear_context: bool = False     # 均衡：次一档的形态要在背景和周期位置都明确时才认

    def accepts(self, grade: str, confidence: float, cycle_position: str) -> bool:
        if grade not in self.grades:
            return False
        if grade == "B" and self.b_needs_clear_context:
            return confidence >= CLEAR_CONFIDENCE and cycle_position in ("impulse", "pullback")
        return True

    def effects(self) -> list[str]:
        """这一档改了哪几条（给人看的）。"""
        grade_text = {
            ("A",): "入场形态：只认确认过的（回踩不破且收在高位、放量突破且收在高位、强势放量）",
            ("A", "B"): "入场形态：趋势和周期位置明确时（把握度 ≥ 0.7、处在推动段或回调段），也认次一档的",
            ("A", "B", "C"): "入场形态：也认更早、还没确认的（刚碰到支撑、还没突破的挂突破单）",
            ("A", "B", "C", "D"): "入场形态：只要规则算得出入场、止损、止盈三个价就认",
        }[self.grades]
        out = [grade_text,
               f"诊断把握度下限 {self.min_confidence:g}",
               f"盈亏比下限 {self.min_rr:g}",
               "交易者方程：每笔平均至少 {:g}R".format(self.min_edge) if self.min_edge > 0 else "交易者方程：不亏就行（≥ 0）"]
        if self.draft:
            out.append("硬规则没过时也给一份带三个价的草案，标明卡在哪一条；结论仍然是观察或不做")
        return out

    def public(self) -> dict:
        return {"id": self.id, "label": self.label, "effects": self.effects()}


CLEAR_CONFIDENCE = 0.7

STANCES: dict[str, Stance] = {
    "conservative": Stance("conservative", "保守", ("A",), 0.7, 2.0, 0.2, False),
    "balanced": Stance("balanced", "均衡", ("A", "B"), 0.55, 1.5, 0.1, False, b_needs_clear_context=True),
    "aggressive": Stance("aggressive", "激进", ("A", "B", "C"), 0.4, 1.2, 0.0, False),
    "extreme": Stance("extreme", "极度激进", ("A", "B", "C", "D"), 0.25, 1.0, 0.0, True),
}
DEFAULT = "conservative"
HARD_MIN_RR = 1.0

assert [s["id"] for s in texts.STANCES] == list(STANCES), "texts.STANCES 和 STANCES 要一一对应"


def get(stance_id: str | None) -> Stance:
    """认不出的值按保守算（方案 8.2）。"""
    return STANCES.get(str(stance_id or "").strip().lower(), STANCES[DEFAULT])
