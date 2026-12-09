"""价格行为的主流程：闸门由程序把关、倾向只动边界、A 股不做空、指数不出计划、不来回翻、记录和预测。不联网。"""

from __future__ import annotations

import pytest

from .pa_helpers import bars_for, frame
from stockagent.server.pa import checks as checks_mod
from stockagent.server.pa import pipeline as pl
from stockagent.server.pa.db import PaStore
from stockagent.server.pa.stance import STANCES, get as get_stance

CONTRACT_KEYS = {"record_id", "symbol", "name", "market", "timeframe", "as_of", "mode", "notes", "diagnosis", "answers",
                 "levels", "tree", "decision", "plan", "evidence", "checks", "previous", "usage"}
PLAN_KEYS = {"direction", "order_type", "entry", "stop_loss", "take_profit", "rr_ratio", "position_size_pct", "risk_pct",
             "basis"}


def up_bars(code="600519", cut=1700):
    """种子 2 截到第 1700 根：上升趋势里的回调，做多方向一路能走到证据那道闸门。"""
    return bars_for(frame(2).iloc[:cut].reset_index(drop=True), code)


def down_bars(code, cut=1700):
    """种子 1 截到第 1700 根：下降趋势里的回调。"""
    return bars_for(frame(1).iloc[:cut].reset_index(drop=True), code)


def fake_pattern(monkeypatch, *, n=60, win=0.8, avg=3.0, base=0.1, qualified=None):
    """把形态统计换成指定的数（其余照常算），用来单独核对闸门。qualified 不给时按门槛自己算。"""
    real = pl.pattern_evidence

    def fake(bars, feats, direction, stance, risk_pct, as_of, idx, threshold):
        item = real(bars, feats, direction, stance, risk_pct, as_of, idx, threshold)
        item.update(sample_size=n, win_rate=win, avg_return_pct=avg)
        item["context"] = {**item["context"], "baseline_avg_return_pct": base}
        ev = pl.Evidence(**{k: item[k] for k in pl.Evidence.__dataclass_fields__})
        reason = ev.threshold_failure_reason(threshold, item["context"])
        item["qualified"] = (reason is None) if qualified is None else qualified
        item["fail_reason"] = reason
        return item

    monkeypatch.setattr(pl, "pattern_evidence", fake)


def gate(result, node_id):
    return next(n for n in result["tree"]["nodes"] if n["node_id"] == node_id)


def test_result_has_the_contract_shape():
    r = pl.analyze("600519", bars=up_bars(), save=False)
    assert CONTRACT_KEYS <= set(r)
    assert r["timeframe"] == "1d" and r["mode"] == "program" and r["usage"] is None and r["record_id"] is None
    assert r["notes"][0].startswith("截至 ") and "收盘" in r["notes"][0]
    assert set(r["answers"]) == {"q1_trend_structure", "q2_range_position", "q3_last_bar_strength", "q4_volume_state",
                                 "q5_near_key_level", "q6_volatility_state"}
    assert set(r["tree"]) == {"nodes", "stopped_at", "final_action", "final_order_type", "reason"}
    for n in r["tree"]["nodes"]:
        assert {"node_id", "order", "stage", "question", "answer", "answer_text", "passed", "note"} <= set(n)
    for e in r["evidence"]:
        assert {"evidence_id", "kind", "sample_size", "qualified", "fail_reason", "label", "context"} <= set(e)
    assert {c["id"] for c in r["checks"]} >= {"final_bars", "structure", "continuity", "evidence_recheck"}
    assert r["stance"]["id"] == "conservative" and r["risk_pct"] == 1.0
    for key in ("next_bar", "next_phase"):
        p = r[key]
        assert {"unpredictable", "probabilities", "reasoning", "basis"} <= set(p)
        assert p["basis"]["method"] == "history" and sum(p["basis"]["base_rate"].values()) == 100
        if p["probabilities"] is not None:
            assert sum(p["probabilities"].values()) == 100
        if p["unpredictable"]:
            assert p["probabilities"] is None and "看不出来" in p["reasoning"]
    assert "策略是纪律，不是预测" in r["disclaimer"]


def test_trade_only_when_every_gate_passes(monkeypatch):
    fake_pattern(monkeypatch)
    r = pl.analyze("600519", bars=up_bars(), stance="extreme", save=False)
    assert r["decision"]["action"] == "trade" and r["tree"]["final_action"] == "trade"
    plan = r["plan"]
    assert set(plan) >= PLAN_KEYS and plan["direction"] == "long"
    assert plan["stop_loss"] < plan["entry"] < plan["take_profit"]
    assert plan["rr_ratio"] >= 1.0
    stop_pct = (plan["entry"] - plan["stop_loss"]) / plan["entry"] * 100
    assert plan["position_size_pct"] <= 100
    assert plan["position_size_pct"] * stop_pct / 100 <= plan["risk_pct"] + 0.01      # 打到止损最多亏额度
    assert r["draft"] is None
    assert all(c["ok"] for c in r["checks"]), [c for c in r["checks"] if not c["ok"]]


@pytest.mark.parametrize("bad", ["few", "below_baseline", "negative_edge"])
def test_unqualified_evidence_never_trades(monkeypatch, bad):
    if bad == "negative_edge":          # 胜率 × 盈亏比 − (1 − 胜率) < 0：交易者方程过不了
        fake_pattern(monkeypatch)
        rr = pl.analyze("600519", bars=up_bars(), stance="extreme", save=False)["plan"]["rr_ratio"]
        fake_pattern(monkeypatch, win=round(0.5 / (rr + 1), 4))
    else:
        fake_pattern(monkeypatch, **({"n": 12} if bad == "few" else {"avg": -0.5, "base": 0.1}))
    r = pl.analyze("600519", bars=up_bars(), stance="extreme", save=False)
    assert r["decision"]["action"] != "trade" and r["plan"] is None
    assert r["tree"]["stopped_at"] == "g3_evidence_threshold"
    if bad == "negative_edge":
        assert "交易者方程" in gate(r, "g3_evidence_threshold")["note"]
    assert r["draft"] is not None and r["draft"]["blocked_by"]          # 极度激进：给草案，写明卡在哪
    assert r["draft"]["entry"] and r["draft"]["stop_loss"] and r["draft"]["take_profit"]


def test_decision_validator_is_a_second_line(monkeypatch):
    """闸门被骗过（证据说达标，其实只有 5 笔）：决策校验按门槛重新核对，降成观察，计划不给。"""
    fake_pattern(monkeypatch, n=5, qualified=True)
    r = pl.analyze("600519", bars=up_bars(), stance="extreme", save=False)
    assert r["tree"]["final_action"] == "trade"
    assert r["decision"]["action"] == "observe" and r["plan"] is None
    bad = [c for c in r["checks"] if not c["ok"]]
    assert [c["id"] for c in bad] == ["evidence_recheck"]


def test_only_extreme_gets_a_draft(monkeypatch):
    fake_pattern(monkeypatch, n=12)
    for sid in STANCES:
        r = pl.analyze("600519", bars=up_bars(), stance=sid, save=False)
        assert r["decision"]["action"] != "trade"
        assert (r["draft"] is not None) == (sid == "extreme"), sid


def test_a_shares_never_go_short(monkeypatch):
    fake_pattern(monkeypatch)
    cn = pl.analyze("600519", bars=down_bars("600519"), stance="extreme", save=False)
    assert cn["diagnosis"]["trend"] == "down"
    assert cn["decision"]["direction"] == "none" and cn["plan"] is None and cn["draft"] is None
    assert not gate(cn, "g1_trend_alignment")["passed"]
    assert any("不能做空" in n for n in cn["notes"])
    assert not [e for e in cn["evidence"] if e["kind"] == "pattern_stat"]
    hk = pl.analyze("00700.HK", bars=down_bars("00700.HK"), stance="extreme", save=False)
    assert hk["decision"]["direction"] == "short"
    assert any(e["kind"] == "pattern_stat" and "做空" in e["label"] for e in hk["evidence"])


def test_index_is_never_tradable(monkeypatch):
    fake_pattern(monkeypatch)
    r = pl.analyze("000300.SH", bars=up_bars("000300.SH"), stance="extreme", save=False)
    assert r["decision"]["action"] != "trade" and r["plan"] is None
    assert r["tree"]["stopped_at"] == "g5_entry_method"
    assert "指数不能直接交易" in gate(r, "g5_entry_method")["note"]
    assert "指数不能直接交易" in r["diagnosis"]["risk_events"]


def test_stances_only_move_the_edges():
    cons, bal, agg, ext = (get_stance(s) for s in ("conservative", "balanced", "aggressive", "extreme"))
    assert [g for g in "ABCD" if cons.accepts(g, 0.9, "pullback")] == ["A"]
    assert [g for g in "ABCD" if bal.accepts(g, 0.9, "pullback")] == ["A", "B"]
    assert not bal.accepts("B", 0.58, "pullback") and not bal.accepts("B", 0.9, "consolidation")
    assert [g for g in "ABCD" if agg.accepts(g, 0.1, "pullback")] == ["A", "B", "C"]
    assert [g for g in "ABCD" if ext.accepts(g, 0.1, "pullback")] == ["A", "B", "C", "D"]
    floors = [(s.min_confidence, s.min_rr, s.min_edge) for s in (cons, bal, agg, ext)]
    assert floors == sorted(floors, reverse=True)
    assert min(s.min_rr for s in (cons, bal, agg, ext)) >= 1.0          # 盈亏比 1.0 是硬规则
    assert get_stance("yolo").id == "conservative" and get_stance(None).id == "conservative"


def test_rr_floor_follows_the_stance(monkeypatch):
    fake_pattern(monkeypatch)
    ext = pl.analyze("600519", bars=up_bars(), stance="extreme", save=False)
    rr = ext["plan"]["rr_ratio"]
    if rr < 2.0:            # 这份行情的计划盈亏比不到保守的 2.0：保守不能成立
        r = pl.analyze("600519", bars=up_bars(), stance="conservative", save=False)
        assert r["decision"]["action"] != "trade"


def test_no_flip_flopping(monkeypatch):
    """上一次的做空计划还在等触发，这次趋势向上：不出做多计划。"""
    fake_pattern(monkeypatch)
    prev = {"record_id": "x", "as_of": "2025-01-02", "payload": {"decision": {"action": "trade", "direction": "short"}},
            "plan_direction": "short", "plan_status": "waiting"}
    monkeypatch.setattr(pl, "_previous", lambda store, bars, df, as_of: prev)
    r = pl.analyze("00700.HK", bars=up_bars("00700.HK"), stance="extreme", save=False)
    assert r["decision"]["action"] != "trade" and r["plan"] is None
    g1 = gate(r, "g1_trend_alignment")
    assert not g1["passed"] and "不来回翻" in g1["note"]
    cont = next(c for c in r["checks"] if c["id"] == "continuity")
    assert not cont["ok"]
    assert r["previous"]["relation"] in ("reversed", "changed")


def test_continuity_check_cases():
    ok = checks_mod.continuity_check(None, "long")
    assert ok["ok"]
    for status, flip, expect in (("waiting", True, False), ("triggered", True, False), ("stopped", True, True),
                                 ("waiting", False, True)):
        prev = {"as_of": "2026-11-02", "plan_direction": "short" if flip else "long", "plan_status": status}
        assert checks_mod.continuity_check(prev, "long")["ok"] is expect, (status, flip)


# ------------------------------------------------------------ 记录、预测 ----

def test_records_dedupe_cap_and_previous(tmp_path, monkeypatch):
    store = PaStore(tmp_path / "pa.db")
    df = frame(2)
    a = pl.analyze("600519", bars=bars_for(df.iloc[:1600].reset_index(drop=True), "600519"), store=store)
    again = pl.analyze("600519", bars=bars_for(df.iloc[:1600].reset_index(drop=True), "600519"), store=store)
    assert a["record_id"] and again["record_id"] == a["record_id"]
    other = pl.analyze("600519", bars=bars_for(df.iloc[:1600].reset_index(drop=True), "600519"), store=store, risk_pct=2)
    assert other["record_id"] != a["record_id"]
    assert len(store.list_runs("600519.SH", 50)) == 2

    later = pl.analyze("600519", bars=bars_for(df.iloc[:1601].reset_index(drop=True), "600519"), store=store)
    assert later["previous"]["record_id"] == a["record_id"] or later["previous"]["record_id"] == other["record_id"]
    assert later["previous"]["relation"] in ("same", "changed", "reversed")
    pred = later["previous"]["prediction"]
    assert pred and pred["next_bar"]["actual"] in ("up", "down", "flat")      # 上一次的"下一根"已经对过答案
    stats = pl.prediction_stats(store, "600519.SH", "1d")
    assert stats["next_bar"]["resolved"] >= 1 and stats["recorded"] >= 4

    monkeypatch.setattr("stockagent.server.pa.db.MAX_PA_RUNS", 3)
    for k in range(1602, 1606):
        pl.analyze("600519", bars=bars_for(df.iloc[:k].reset_index(drop=True), "600519"), store=store)
    runs = store.list_runs(None, 50)
    assert len(runs) == 3 and runs[0]["as_of"] > runs[-1]["as_of"]
    assert store.delete_run(runs[0]["id"]) and store.get_run(runs[0]["id"]) is None
    store.close()


def test_degraded_ai_mode_is_stored_as_returned(tmp_path):
    store = PaStore(tmp_path / "pa.db")
    r = pl.analyze("600519", bars=up_bars(), store=store, mode="ai_degraded", mode_note="AI 没接入")
    assert r["mode"] == "ai_degraded" and "AI 没接入" in r["notes"]
    assert store.get_run(r["record_id"])["mode"] == "ai_degraded"
    p = pl.analyze("600519", bars=up_bars(), store=store)
    assert p["record_id"] != r["record_id"]
    with pytest.raises(pl.PaError):
        pl.analyze("600519", bars=up_bars(), mode="ai")
    store.close()


def test_too_few_bars():
    with pytest.raises(pl.PaError, match="至少要"):
        pl.analyze("600519", bars=bars_for(frame(2).iloc[:60].reset_index(drop=True), "600519"), save=False)


def test_evidence_for_markets():
    cn = pl.evidence_for("600519", bars=up_bars())
    hk = pl.evidence_for("00700.HK", bars=up_bars("00700.HK"))
    kinds = lambda r: [(e["kind"], "做空" in e["label"]) for e in r["evidence"]]
    assert kinds(cn)[-1] == ("pattern_stat", False) and ("pattern_stat", True) not in kinds(cn)
    assert kinds(hk)[-2:] == [("pattern_stat", False), ("pattern_stat", True)]
    core = [e for e in cn["evidence"] if e["kind"] != "pattern_stat"]
    assert len(core) == 3 and all(e["context"] and "baseline_avg_return_pct" in e["context"] for e in core)
    assert any("不能做空" in n for n in cn["notes"])


# ------------------------------------------------- 闸门三看哪条（方案 5.6 最后一条）----

def _pat(scope, n, avg, base, win=0.6, name="沪深300"):
    """形态统计证据的样子（只放闸门三要看的几项）；达不达标按默认门槛算。"""
    item = {"evidence_id": f"ev_{scope}_{n}", "symbol_scope": scope, "sample_size": n, "win_rate": win,
            "avg_return_pct": avg, "annualized_pct": 0.0, "max_drawdown_pct": 0.0, "out_of_sample": True,
            "context": {"baseline_avg_return_pct": base},
            "detail": {"pool": {"id": "hs300", "name": name}} if scope != "single" else {}}
    reasons = []
    if n < 30:
        reasons.append(f"样本只有 {n} 笔，不到 30 笔")
    if base is None or avg < base:
        reasons.append("平均每笔低于对照")
    item["qualified"] = not reasons
    item["fail_reason"] = None if not reasons else f"{item['evidence_id']} 未达标: " + "，".join(reasons)
    return item


def test_gate_three_uses_the_pool_when_one_stock_is_too_thin():
    from stockagent.server.quant.evidence import DEFAULT_THRESHOLD
    st = get_stance("conservative")
    single, pool = _pat("single", 21, 5.0, 0.1, win=0.7), _pat("sector", 400, 1.2, 0.2, win=0.55)
    ok, note, cited, edge = pl.evidence_gate([single, pool], DEFAULT_THRESHOLD, 2.5, True, st)
    assert ok and cited is pool and "股票池「沪深300」" in note and "400 笔" in note
    assert edge == pytest.approx(0.55 * 2.5 - 0.45, abs=1e-3)               # 交易者方程用依据那条的胜率

    # 样本不够的那条不参与判定：单只的低于对照也不拦
    thin_bad = _pat("single", 21, -3.0, 0.1)
    assert pl.evidence_gate([thin_bad, pool], DEFAULT_THRESHOLD, 2.5, True, st)[0]


def test_gate_three_every_well_sampled_one_must_beat_the_baseline():
    from stockagent.server.quant.evidence import DEFAULT_THRESHOLD, EvidenceThreshold
    st = get_stance("conservative")
    single_bad, pool = _pat("single", 40, -0.5, 0.1), _pat("sector", 400, 1.2, 0.2)
    ok, note, cited, _ = pl.evidence_gate([single_bad, pool], DEFAULT_THRESHOLD, 2.5, True, st)
    assert not ok and cited is None and "不能低于对照" in note and "这只股票的形态统计" in note
    # 用户关掉"不低于对照"以后不查这一条（股票池那条照样达标）
    loose = EvidenceThreshold(require_beat_baseline=False)
    single_bad["qualified"] = True
    assert pl.evidence_gate([single_bad, pool], loose, 2.5, True, st)[0]


def test_gate_three_prefers_the_stock_itself_and_explains_failures():
    from stockagent.server.quant.evidence import DEFAULT_THRESHOLD
    st = get_stance("conservative")
    single, pool = _pat("single", 35, 2.0, 0.1, win=0.6), _pat("market", 500, 1.0, 0.2, win=0.5)
    ok, _, cited, _ = pl.evidence_gate([single, pool], DEFAULT_THRESHOLD, 2.5, True, st)
    assert ok and cited is single

    thin = _pat("single", 12, 2.0, 0.1)
    ok, note, cited, _ = pl.evidence_gate([thin], DEFAULT_THRESHOLD, 2.5, True, st)
    assert not ok and cited is None and "没达标" in note and "样本只有 12 笔，不到 30 笔" in note and "sample_size" not in note

    ok, note, cited, edge = pl.evidence_gate([single], DEFAULT_THRESHOLD, 2.5, False, st)
    assert not ok and "没有计划" in note and edge is None
    ok, note, cited, edge = pl.evidence_gate([_pat("single", 35, 2.0, 0.1, win=0.2)], DEFAULT_THRESHOLD, 2.5, True, st)
    assert not ok and "交易者方程" in note and edge < st.min_edge
    assert pl.evidence_gate([], DEFAULT_THRESHOLD, 2.5, True, st)[0] is False


def test_trade_cites_the_evidence_it_relied_on(monkeypatch):
    fake_pattern(monkeypatch, n=60, win=0.8, avg=3.0, base=0.1)
    r = pl.analyze("600519", bars=up_bars(), save=False)
    pattern_ids = [e["evidence_id"] for e in r["evidence"] if e["kind"] == "pattern_stat"]
    if r["decision"]["action"] == "trade":
        assert r["decision"]["evidence_ids"] == pattern_ids[:1]
    else:
        assert r["decision"]["evidence_ids"] == pattern_ids
