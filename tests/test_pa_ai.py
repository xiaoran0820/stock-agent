"""价格行为的 AI 模式（方案 5.4、8.2、8.3）：两个阶段模型填、程序核对；闸门由程序重算，模型说了不算；
不过核对的把哪条不对告诉它重问，最多 2 次，用尽降级成程序的结果；用量随记录落盘；密钥只去用户填的地址。

模型一律是本地模拟的服务（tests/fake_llm.py），行情是合成的，不联网。模型的回答由测试排好（`llm.completions`）：
照抄程序的诊断和计划是"答对了"，在这个基础上改一处就是要核对的那种答错。
"""

from __future__ import annotations

import copy
import json
import re

import pytest
from fastapi.testclient import TestClient

from .fake_llm import GOOD_KEY, FakeLLM, _text_of
from .pa_helpers import bars_for, frame, patch_loader
from .test_pa_pipeline import fake_pattern, gate, up_bars
from .test_tools_screen_signals import _no_recommending
from stockagent.aiprofile import ApiProfile
from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.features.kline import KlineFeatures
from stockagent.server.pa import ai, prompts, texts
from stockagent.server.pa import pipeline as pl
from stockagent.server.pa.db import PaStore
from stockagent.server.pa.plan import find_setups
from stockagent.server.pa.stance import STANCES

STANCE = "extreme"          # 极度激进：这份行情上程序模式能走到"按规则成立"，四道闸门都核对得到
CSRF = {"X-Requested-With": "stockagent"}


class Profiles:
    """ProfileStore 的替身：只用到 get()。"""

    def __init__(self, profile: ApiProfile | None) -> None:
        self.profile = profile

    def get(self) -> ApiProfile | None:
        return self.profile


def make_profile(llm: FakeLLM, fmt: str = "openai", **over) -> ApiProfile:
    base = dict(provider="other", format=fmt, base_url=llm.url if fmt == "anthropic" else llm.url + "/v1",
                model="test-model", api_key=GOOD_KEY)
    return ApiProfile(**{**base, **over})


def make_settings(tmp_path, fake_brain: bool = False) -> Settings:
    return Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                    environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=fake_brain)


@pytest.fixture()
def llm():
    fake = FakeLLM()
    yield fake
    fake.close()


@pytest.fixture()
def patterns(monkeypatch):
    fake_pattern(monkeypatch)           # 形态统计够得上门槛（其余照常算）


def program(code: str = "600519", bars=None, stance: str = STANCE) -> dict:
    return pl.analyze(code, bars=bars or up_bars(code), stance=stance, save=False)


def diag_answer(base: dict, **over) -> dict:
    """照抄程序的诊断（答对的那份），再加两块预测。"""
    d = copy.deepcopy(base["diagnosis"])
    d["next_bar"] = {"unpredictable": False, "direction": "up", "probabilities": {"up": 50, "down": 30, "flat": 20},
                     "reasoning": "回调段里收阳的多一些"}
    d["next_phase"] = {"unpredictable": True, "phase": None, "probabilities": None, "reasoning": "同样条件的样本不够"}
    d.update(over)
    return d


def trade_answer(base: dict, plan: dict | None = None, **over) -> dict:
    """照抄程序的计划给"按规则成立"。"""
    p = plan or base["plan"]
    dec = {"action": "trade", "order_type": p["order_type"], "direction": p["direction"], "entry": p["entry"],
           "stop_loss": p["stop_loss"], "take_profit": p["take_profit"], "rr_ratio": p["rr_ratio"],
           "position_size_pct": p["position_size_pct"], "confidence": 0.3, "evidence_ids": pattern_ids(base),
           "diagnosis_ref": base["decision"]["diagnosis_ref"], "notes": "顺着上升趋势按规则以收盘价进，这不是推荐"}
    dec.update(over)
    return dec


def decline_answer(base: dict, action: str = "observe", notes: str = "量能还不够，先看") -> dict:
    return {"action": action, "order_type": "none", "direction": "long", "entry": 0, "stop_loss": 0, "take_profit": 0,
            "rr_ratio": 0, "position_size_pct": 0, "confidence": 0.3, "evidence_ids": pattern_ids(base),
            "diagnosis_ref": base["decision"]["diagnosis_ref"], "notes": notes}


def pattern_ids(base: dict) -> list[str]:
    return [e["evidence_id"] for e in base["evidence"] if e["kind"] == "pattern_stat"]


def queue(llm: FakeLLM, *answers) -> None:
    llm.completions += [a if isinstance(a, str) else json.dumps(a, ensure_ascii=False) for a in answers]


def run(llm: FakeLLM, tmp_path, *, code: str = "600519", bars=None, stance: str = STANCE, profile=..., settings=None,
        **kw) -> dict:
    prof = make_profile(llm) if profile is ... else profile
    return ai.analyze_ai(code, settings=settings or make_settings(tmp_path), profiles=Profiles(prof),
                         bars=bars or up_bars(code), stance=stance, **kw)


def user_texts(llm: FakeLLM) -> list[str]:
    return [_text_of(next(m for m in reversed(r["body"]["messages"]) if m["role"] == "user")["content"])
            for r in llm.requests]


def problems(result: dict, stage: str) -> list[list[str]]:
    rec = next(s for s in result["ai"]["stages"] if s["stage"] == stage)
    return [a["problems"] for a in rec["attempts"]]


def market_setup(bars):
    feats = KlineFeatures(bars.df, bars.unit)
    snap = feats.snapshot(feats.n - 1)
    setups = find_setups(feats, snap, "long", bars.tick)
    return snap, setups


# ------------------------------------------------------------------ 答对了 ----

def test_both_stages_pass_and_usage_goes_into_the_record(llm, tmp_path, patterns):
    base = program()
    assert base["decision"]["action"] == "trade"            # 前提：程序模式在这份行情上按规则成立
    queue(llm, diag_answer(base), trade_answer(base))
    store = PaStore(tmp_path / "pa.db")
    r = run(llm, tmp_path, store=store)

    assert r["mode"] == "ai" and r["decision"]["action"] == "trade"
    assert r["usage"] == {"input_tokens": 2400, "output_tokens": 100, "model": "test-model", "provider": "other",
                          "provider_name": "其他服务", "calls": 2}
    assert r["ai"]["provider"] == "other" and r["ai"]["provider_name"] == "其他服务"    # 编号记账用，名字给人看
    assert r["plan"]["source"] == "ai" and r["plan"]["entry"] == base["plan"]["entry"]
    assert set(r["plan"]["basis"]) == {"entry", "stop_loss", "take_profit", "position"}
    assert all(c["ok"] for c in r["checks"]), [c for c in r["checks"] if not c["ok"]]
    assert {"structure", "levels", "as_of", "risk_events", "entry_method", "evidence_recheck", "continuity"} <= \
        {c["id"] for c in r["checks"]}
    assert problems(r, "diagnosis") == [[]] and problems(r, "decision") == [[]]
    assert r["tree"]["stopped_at"] is None and "模型选的" in r["tree"]["reason"]
    assert r["ai"]["overrides"] == [] and r["ai"]["program"]["action"] == "trade"
    assert r["notes"][1].startswith("AI 模式（其他服务 · test-model）")          # 写服务的名字，不写预设编号
    assert "策略是纪律，不是预测：每个结论都附上了证据、对照和局限" in r["notes"]
    assert r["next_bar"]["basis"]["method"] == "ai" and r["next_bar"]["probabilities"] == {"up": 50, "down": 30, "flat": 20}
    assert r["next_phase"]["unpredictable"] is True and r["next_phase"]["phase"] is None

    assert [q["path"] for q in llm.requests] == ["/v1/chat/completions"] * 2
    first, second = user_texts(llm)
    assert "股票名：测试股" in first and "## K 线" in first and "## 关键位表" in first and "## 六个诊断问题" in first
    assert len(re.findall(r"^\| \d{4}-\d{2}-\d{2} \|", first, re.M)) == prompts.BARS_IN_PROMPT   # 最近 60 根日 K
    assert base["decision"]["diagnosis_ref"] in second and "## 按规则认得出的入场形态" in second
    assert all(i in second for i in pattern_ids(base))

    stored = store.get_run(r["record_id"])
    assert stored["mode"] == "ai" and stored["usage"]["calls"] == 2 and stored["plan"]["source"] == "ai"
    assert store.list_runs(None, 10)[0]["mode"] == "ai"
    ps = pl.prediction_stats(store, "600519.SH", "1d")
    assert ps["recorded"] == 2 and ps["ai"]["recorded"] == 2              # 两块预测，按历史数的和模型给的各记一份
    store.close()


def test_anthropic_format_works_the_same(llm, tmp_path, patterns):
    base = program()
    queue(llm, diag_answer(base), trade_answer(base))
    r = run(llm, tmp_path, profile=make_profile(llm, "anthropic", model="claude-test"))
    assert r["mode"] == "ai" and r["decision"]["action"] == "trade"
    assert [q["path"] for q in llm.requests] == ["/v1/messages"] * 2
    assert r["usage"]["calls"] == 2 and r["usage"]["model"] == "claude-test"
    assert "价格行为" in json.dumps(llm.requests[0]["body"]["system"], ensure_ascii=False)


# ------------------------------------------------------- 程序重算的闸门 ----

def test_rr_below_the_floor_is_downgraded_with_a_draft(llm, tmp_path, patterns):
    base = program()
    p = base["plan"]
    e, s = p["entry"], p["stop_loss"]
    tp = round(e + 0.8 * (e - s), 2)
    rr = round((tp - e) / (e - s), 2)
    assert rr < 1.0
    queue(llm, diag_answer(base), trade_answer(base, take_profit=tp, rr_ratio=rr))
    r = run(llm, tmp_path)
    assert r["mode"] == "ai" and r["decision"]["action"] == "observe" and r["plan"] is None
    assert r["tree"]["stopped_at"] == "g2_rr_ratio" and not gate(r, "g2_rr_ratio")["passed"]
    assert r["draft"]["take_profit"] == tp and r["draft"]["source"] == "ai" and r["draft"]["blocked_by"]
    assert r["ai"]["proposal"]["take_profit"] == tp
    assert any("程序重算闸门没过" in o for o in r["ai"]["overrides"])
    assert "[程序复核]" in r["decision"]["notes"]
    assert r["usage"]["calls"] == 2                         # 结构对了就不重问：闸门由程序把关


def test_position_over_the_cap_is_skipped(llm, tmp_path, patterns):
    base = program()
    p = base["plan"]
    cap = 1.0 / (abs(p["entry"] - p["stop_loss"]) / p["entry"] * 100) * 100
    pos = min(100.0, round(cap * 2 + 1))
    assert pos > cap + 0.05
    queue(llm, diag_answer(base), trade_answer(base, position_size_pct=pos))
    r = run(llm, tmp_path)
    assert r["decision"]["action"] == "skip" and r["plan"] is None
    assert r["tree"]["stopped_at"] == "g4_risk_budget"
    assert "超过了按单笔风险额度" in gate(r, "g4_risk_budget")["note"]


def test_unqualified_evidence_is_downgraded(llm, tmp_path, monkeypatch):
    fake_pattern(monkeypatch, win=0.3, avg=-2.0)             # 形态统计比对照差：闸门三过不了
    base = program()
    assert base["decision"]["action"] != "trade" and base["draft"] is not None
    queue(llm, diag_answer(base), trade_answer(base, plan=base["draft"]))
    r = run(llm, tmp_path)
    assert r["mode"] == "ai" and r["decision"]["action"] == "observe" and r["plan"] is None
    assert r["tree"]["stopped_at"] == "g3_evidence_threshold"
    assert r["draft"] is not None and r["ai"]["proposal"] is not None
    second = user_texts(llm)[1]
    assert "闸门三过不了，不能给 trade" in second             # 提示词里事先说了，模型不听，程序照样拦下


def test_higher_rr_than_the_program_does_not_help_the_traders_equation(llm, tmp_path, patterns):
    base = program()
    p = base["plan"]
    e, s = p["entry"], p["stop_loss"]
    tp = round(e + (p["rr_ratio"] + 0.5) * (e - s), 2)
    rr = round((tp - e) / (e - s), 2)
    queue(llm, diag_answer(base), trade_answer(base, take_profit=tp, rr_ratio=rr))
    r = run(llm, tmp_path)
    assert r["decision"]["action"] == "trade" and r["plan"]["take_profit"] == tp
    assert any("交易者方程的盈亏比用程序按同一个形态算的" in o for o in r["ai"]["overrides"])
    assert f"程序按固定规则算的是 {p['take_profit']:.2f}" in r["plan"]["basis"]["take_profit"]


def test_cited_evidence_is_filled_in(llm, tmp_path, patterns):
    base = program()
    core = [e["evidence_id"] for e in base["evidence"] if e["kind"] != "pattern_stat" and e["qualified"]]
    queue(llm, diag_answer(base), trade_answer(base, evidence_ids=core[:1] or pattern_ids(base)))
    r = run(llm, tmp_path)
    assert r["decision"]["action"] == "trade"
    assert r["decision"]["evidence_ids"][0] in pattern_ids(base)          # 闸门三实际依据的那条排在最前
    if core:
        assert any("补上了闸门三实际依据的那条" in o for o in r["ai"]["overrides"])


def test_model_declining_keeps_the_program_gates_for_display(llm, tmp_path, patterns):
    base = program()
    queue(llm, diag_answer(base), decline_answer(base))
    r = run(llm, tmp_path)
    assert r["mode"] == "ai" and r["decision"]["action"] == "observe" and r["plan"] is None and r["draft"] is None
    g5 = gate(r, "g5_entry_method")
    assert r["tree"]["stopped_at"] == "g5_entry_method" and not g5["passed"]
    assert g5["note"] == "模型的结论是「观察」：量能还不够，先看"
    assert gate(r, "g2_rr_ratio")["passed"]                  # 前面几道照程序的计划走给人看
    assert r["ai"]["proposal"] is None


# --------------------------------------------- 诊断里的闸门一：不进第二阶段 ----

@pytest.mark.parametrize("trend,cycle,why", [("range", "consolidation", "两者不一致时不出计划"),
                                             ("down", "pullback", "不能做空")])
def test_trend_that_disagrees_with_the_swings_stops_before_stage_two(llm, tmp_path, patterns, trend, cycle, why):
    base = program()
    assert base["diagnosis"]["trend"] == "up"
    queue(llm, diag_answer(base, trend=trend, cycle_position=cycle))
    r = run(llm, tmp_path)
    assert r["mode"] == "ai" and r["decision"]["action"] != "trade" and r["plan"] is None
    assert r["usage"]["calls"] == 1 and len(llm.requests) == 1
    g1 = gate(r, "g1_trend_alignment")
    assert not g1["passed"] and why in g1["note"]
    assert r["ai"]["stages"][-1]["stage"] == "decision" and r["ai"]["stages"][-1]["skipped"].startswith("闸门一没过")
    structure = next(c for c in r["checks"] if c["id"] == "structure")
    assert not structure["ok"] and "程序不替它改" in structure["message"]
    assert r["diagnosis"]["trend"] == trend                   # 趋势是模型的判断，程序不改
    assert r["ai"]["program"]["trend"] == "up"


def test_confidence_is_the_lower_of_the_two(llm, tmp_path, patterns):
    base = program()
    prog = base["diagnosis"]["confidence"]
    queue(llm, diag_answer(base, confidence=1.0), trade_answer(base))
    r = run(llm, tmp_path)
    assert r["ai"]["confidence_used"] == prog
    if prog < 1.0:
        assert any("把握度用的是程序的" in o for o in r["ai"]["overrides"])

    llm.completions.clear()
    llm.requests.clear()
    low = STANCES[STANCE].min_confidence - 0.05
    queue(llm, diag_answer(base, confidence=low))
    r = run(llm, tmp_path)
    assert r["decision"]["action"] != "trade" and len(llm.requests) == 1
    assert "低于「极度激进」这一档的下限" in gate(r, "g1_trend_alignment")["note"]


def test_index_stops_after_the_diagnosis_and_risk_events_are_kept(llm, tmp_path, patterns):
    base = program("000300.SH")
    assert "指数不能直接交易" in base["diagnosis"]["risk_events"]
    queue(llm, diag_answer(base, risk_events=["最近 5 根量能明显放大"]))
    r = run(llm, tmp_path, code="000300.SH")
    assert r["mode"] == "ai" and r["decision"]["action"] != "trade" and r["plan"] is None
    assert len(llm.requests) == 1
    assert r["ai"]["stages"][-1] == {"stage": "decision", "skipped": "指数不能直接交易"}
    assert r["diagnosis"]["risk_events"][:len(base["diagnosis"]["risk_events"])] == base["diagnosis"]["risk_events"]
    assert r["diagnosis"]["risk_events"][-1] == "最近 5 根量能明显放大"
    assert any("模型漏了" in o and "已经补上" in o for o in r["ai"]["overrides"])
    assert "指数不能直接交易" in gate(r, "g5_entry_method")["note"]


# ------------------------------------------------------ 不过核对：告诉它重问 ----

def test_problems_are_sent_back_and_it_retries(llm, tmp_path, patterns):
    base = program()
    other = next(v for v in texts.LABELS["volume_state"] if v != base["diagnosis"]["volume_state"])
    queue(llm, "我看了一下，这只股票走势不错。", diag_answer(base, volume_state=other), diag_answer(base),
          trade_answer(base))
    r = run(llm, tmp_path)
    assert r["mode"] == "ai" and r["decision"]["action"] == "trade"
    assert r["usage"]["calls"] == 4 and r["usage"]["input_tokens"] == 4800
    got = problems(r, "diagnosis")
    assert len(got) == 3 and got[-1] == []
    assert "没有 JSON 对象" in got[0][0] and "volume_state 要照程序量出来的填" in got[1][0]
    t = user_texts(llm)
    assert "## 没过程序核对的地方" not in t[0]
    assert "## 你上一次的回答\n我看了一下，这只股票走势不错。" in t[1] and "没有 JSON 对象" in t[1]
    assert "volume_state 要照程序量出来的填" in t[2] and t[2].startswith(t[0])    # 原来的要求原样带上


def test_decision_must_use_a_recognised_entry_method(llm, tmp_path, patterns):
    base = program()
    bars = up_bars()
    snap, setups = market_setup(bars)
    have = {s.order_type for s in setups}
    missing = next(o for o in ("limit", "breakout", "market") if o not in have)
    p = base["plan"]
    used = next(s for s in setups if s.order_type == p["order_type"])
    stop_in = round(max(x.protect for x in setups if x.order_type == used.order_type) + 0.01, 2)   # 止损放到保护位里面
    assert stop_in < p["entry"]
    rr_in = round((p["take_profit"] - p["entry"]) / (p["entry"] - stop_in), 2)
    queue(llm, diag_answer(base),
          trade_answer(base, order_type=missing),
          trade_answer(base, stop_loss=stop_in, rr_ratio=rr_in),
          trade_answer(base))
    r = run(llm, tmp_path, bars=bars)
    assert r["decision"]["action"] == "trade" and r["usage"]["calls"] == 4
    got = problems(r, "decision")
    assert f"order_type \"{missing}\" 的条件今天不成立" in got[0][0]
    assert any("stop_loss 要放在保护位" in x for x in got[1]) and got[2] == []


def test_wrong_rr_and_order_are_caught(llm, tmp_path, patterns):
    base = program()
    p = base["plan"]
    queue(llm, diag_answer(base),
          trade_answer(base, rr_ratio=round(p["rr_ratio"] + 1, 2)),
          trade_answer(base, stop_loss=p["take_profit"], take_profit=p["stop_loss"]),
          trade_answer(base, entry=round(p["entry"] * 1.3, 2)))
    r = run(llm, tmp_path)
    assert r["mode"] == "ai_degraded"                        # 三次都不对：降级
    got = problems(r, "decision")
    assert "rr_ratio 按三个价算是" in got[0][0]
    assert any("stop_loss < entry < take_profit" in x for x in got[1])
    assert any("ATR" in x for x in got[2])


def test_forbidden_words_are_sent_back_but_masked_in_the_record(llm, tmp_path, patterns):
    base = program()
    queue(llm, diag_answer(base), trade_answer(base, notes="目标价 99 元"), trade_answer(base))
    r = run(llm, tmp_path)
    assert r["decision"]["action"] == "trade" and r["usage"]["calls"] == 3
    assert "目标价" in user_texts(llm)[2]                    # 重问时告诉它是哪个词
    first = problems(r, "decision")[0]
    assert first and "×××" in first[0]
    dumped = json.dumps(r, ensure_ascii=False)
    assert "目标价" not in dumped
    _no_recommending(dumped)


def test_three_bad_answers_fall_back_to_the_program_result(llm, tmp_path, patterns):
    base = program()
    queue(llm, "不是 JSON", "```json\n{\"trend\": \"up\"}\n```", "还是不对")
    store = PaStore(tmp_path / "pa.db")
    r = run(llm, tmp_path, store=store)
    assert r["mode"] == "ai_degraded" and r["usage"]["calls"] == 3
    assert r["decision"] == base["decision"] and r["plan"] == base["plan"]
    assert r["notes"][1].startswith("AI 模式没用上：第一阶段（诊断）问了 3 次都没过程序核对")
    assert r["ai"]["reason"] in r["notes"][1]
    assert len(problems(r, "diagnosis")) == 3
    assert store.get_run(r["record_id"])["mode"] == "ai_degraded"
    assert store.list_runs(None, 10)[0]["mode"] == "ai_degraded"
    assert pl.prediction_stats(store, "600519.SH", "1d")["ai"] is None      # 降级的没有模型给的预测
    store.close()


def test_degrading_in_stage_two_keeps_the_usage(llm, tmp_path, patterns):
    base = program()
    bad = trade_answer(base, rr_ratio=round(base["plan"]["rr_ratio"] + 1, 2))
    queue(llm, diag_answer(base), bad, bad, bad)
    r = run(llm, tmp_path)
    assert r["mode"] == "ai_degraded" and r["decision"] == base["decision"]
    assert r["usage"]["calls"] == 4 and r["usage"]["output_tokens"] == 200
    assert "第二阶段（决策）问了 3 次都没过程序核对" in r["ai"]["reason"]


# ------------------------------------------------------- 两块预测（方案 8.3）----

@pytest.mark.parametrize("raw,expect", [
    ({"unpredictable": False, "direction": "up", "probabilities": {"up": 50, "down": 30, "flat": 10},
      "reasoning": "x"}, "加起来要正好是 100"),
    ({"unpredictable": False, "direction": "down", "probabilities": {"up": 50, "down": 30, "flat": 20},
      "reasoning": "x"}, "要是概率最大的那个"),
    ({"unpredictable": True, "direction": "up", "probabilities": None, "reasoning": "x"}, "都要填 null"),
    ({"unpredictable": False, "direction": "up", "probabilities": {"up": 50.5, "down": 29.5, "flat": 20},
      "reasoning": "x"}, "0 到 100 的整数"),
    ({"unpredictable": False, "direction": "up", "probabilities": {"up": 60, "down": 40}, "reasoning": "x"},
     "正好有 up、down、flat"),
    ({"unpredictable": "no", "direction": "up", "probabilities": None, "reasoning": "x"}, "true 或 false"),
    ({"unpredictable": True, "direction": None, "probabilities": None, "reasoning": "必涨"}, "不要出现这些词"),
    ({"unpredictable": True, "direction": None, "probabilities": None, "reasoning": ""}, "一两句依据"),
    (None, "缺少 next_bar"),
])
def test_prediction_checks(raw, expect):
    value, out = ai.check_prediction(raw, "next_bar", "direction", ("up", "down", "flat"))
    assert value is None and any(expect in x for x in out), out


def test_prediction_check_accepts_ties_and_unpredictable():
    ok, out = ai.check_prediction({"unpredictable": False, "direction": "down",
                                   "probabilities": {"up": 40, "down": 40, "flat": 20}, "reasoning": " 两边差不多 "},
                                  "next_bar", "direction", ("up", "down", "flat"))
    assert out == [] and ok["probabilities"] == {"up": 40, "down": 40, "flat": 20} and ok["reasoning"] == "两边差不多"
    ok, out = ai.check_prediction({"unpredictable": True, "phase": None, "probabilities": None, "reasoning": "样本少"},
                                  "next_phase", "phase", ("impulse", "pullback", "consolidation", "reversal_watch"))
    assert out == [] and ok["phase"] is None


def test_bad_predictions_alone_fall_back_to_history_on_the_last_try(llm, tmp_path, patterns):
    base = program()
    bad = diag_answer(base)
    bad["next_bar"] = {**bad["next_bar"], "probabilities": {"up": 50, "down": 30, "flat": 10}}
    queue(llm, bad, bad, bad, trade_answer(base))
    r = run(llm, tmp_path)
    assert r["mode"] == "ai" and r["usage"]["calls"] == 4       # 诊断第三次照收，只是预测那一块不用模型的
    assert r["next_bar"] == base["next_bar"]
    assert r["next_phase"]["basis"]["method"] == "ai"
    assert any("下一根预测没过程序核对" in n for n in r["notes"])


# ------------------------------------------------- 没接模型、接口出错、超时 ----

def test_not_connected_sends_nothing(llm, tmp_path, patterns):
    r = run(llm, tmp_path, profile=None)
    assert r["mode"] == "ai_degraded" and r["usage"] is None and llm.requests == []
    assert "AI 模式没用上" in r["notes"][1]
    demo = run(llm, tmp_path, settings=make_settings(tmp_path, fake_brain=True))
    assert demo["mode"] == "ai_degraded" and "演示模式" in demo["ai"]["reason"] and llm.requests == []


@pytest.mark.parametrize("name,profile_over", [("测试股", {"api_key": "sk-wrong-key-0000"}),
                                               ("ECHOKEY", {}), ("BALANCE", {})])
def test_api_errors_degrade_and_never_carry_the_key(llm, tmp_path, patterns, name, profile_over):
    bars = bars_for(frame(2).iloc[:1700].reset_index(drop=True), "600519", name=name)
    r = run(llm, tmp_path, bars=bars, profile=make_profile(llm, **profile_over))
    assert r["mode"] == "ai_degraded" and 1 <= len(llm.requests) <= 2      # 400 时 wire 会去掉 stream_options 再试一次
    assert r["ai"]["reason"].startswith("调用模型出错")
    dumped = json.dumps(r, ensure_ascii=False)
    assert GOOD_KEY not in dumped and "sk-wrong-key" not in dumped


def test_slow_model_is_cut_off(llm, tmp_path, patterns, monkeypatch):
    monkeypatch.setattr(ai, "CALL_TIMEOUT", 1.0)
    bars = bars_for(frame(2).iloc[:1700].reset_index(drop=True), "600519", name="SLOW")
    r = run(llm, tmp_path, bars=bars)
    assert r["mode"] == "ai_degraded" and "超过了 1 秒" in r["ai"]["reason"]


def test_total_time_budget(llm, tmp_path, patterns, monkeypatch):
    monkeypatch.setattr(ai, "TOTAL_SECONDS", 4.0)
    r = run(llm, tmp_path)
    assert r["mode"] == "ai_degraded" and "总共超过了 4 秒" in r["ai"]["reason"] and llm.requests == []


def test_a_bug_while_checking_falls_back_instead_of_failing(llm, tmp_path, patterns, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("核对时的 bug")
    monkeypatch.setattr(ai, "_decision_inputs", boom)
    base = program()
    queue(llm, diag_answer(base))
    r = run(llm, tmp_path)
    assert r["mode"] == "ai_degraded" and r["decision"] == base["decision"]
    assert r["ai"]["reason"] == "核对模型的回答时程序出错（已记进日志）" and r["usage"]["calls"] == 1


def test_truncated_and_refused_answers(monkeypatch):
    """截断的告诉它只回 JSON 再问；明说不答的不再问。"""
    replies = iter([{"text": '{"trend": "up", "conf', "stop": "length"}, {"text": "这个我不能回答", "stop": "refusal"}])
    session = ai._Session(None, None, 0.0)
    monkeypatch.setattr(ai._Session, "ask", lambda self, system, user: next(replies))
    with pytest.raises(ai._Degrade, match="没有回应这个请求"):
        session.stage("diagnosis", "s", "u", lambda obj: (obj, [], False))
    assert any("回答被截断了" in x for x in session.stages[0]["attempts"][0]["problems"])


# ------------------------------------------------- 密钥只去它该去的地方 ----

@pytest.mark.parametrize("fmt", ["openai", "anthropic"])
def test_key_only_goes_to_the_address_the_user_filled_in(llm, tmp_path, patterns, monkeypatch, fmt):
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Gateway-Secret: other-tools-secret\nX-Team: research")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "other-tools-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OPENAI_API_KEY", "other-tools-openai")
    base = program()
    queue(llm, diag_answer(base), trade_answer(base))
    r = run(llm, tmp_path, profile=make_profile(llm, fmt))
    assert r["mode"] == "ai" and len(llm.requests) == 2          # 都发到了填写的地址，而不是环境变量里的
    for q in llm.requests:
        h = q["headers"]
        assert "x-gateway-secret" not in h and "x-team" not in h
        assert "other-tools" not in json.dumps(h)
        assert GOOD_KEY in (h.get("x-api-key", "") + h.get("authorization", ""))


# ------------------------------------------------------------------ 措辞 ----

def test_prompts_keep_the_wording_rules(llm, tmp_path, patterns):
    listed = prompts._forbidden()
    _no_recommending(prompts.diagnosis_system().replace(listed, ""))
    for sid in STANCES:
        text = prompts.decision_system(sid)
        assert listed in text and STANCES[sid].label in text
        _no_recommending(text.replace(listed, ""))
    base = program()
    queue(llm, diag_answer(base), trade_answer(base))
    run(llm, tmp_path)
    for t in user_texts(llm):
        _no_recommending(t)


def test_results_keep_the_wording_rules(llm, tmp_path, patterns):
    """AI 模式返回的结果（程序改了哪几处、降级原因、闸门说明、两块预测、给助手的精简版）都过逐字检查（方案第 3 节）。"""
    from stockagent.server.pa import api as pa_api

    base = program()
    p = base["plan"]
    e, s = p["entry"], p["stop_loss"]
    low, high = round(e + 0.8 * (e - s), 2), round(e + (p["rr_ratio"] + 0.5) * (e - s), 2)
    core = [x["evidence_id"] for x in base["evidence"] if x["kind"] != "pattern_stat" and x["qualified"]]
    bad = trade_answer(base, rr_ratio=round(p["rr_ratio"] + 1, 2))
    cases = [
        (diag_answer(base), trade_answer(base)),
        (diag_answer(base), trade_answer(base, take_profit=low, rr_ratio=round((low - e) / (e - s), 2))),   # 盈亏比不够
        (diag_answer(base), trade_answer(base, take_profit=high, rr_ratio=round((high - e) / (e - s), 2))),
        (diag_answer(base), trade_answer(base, evidence_ids=core[:1] or pattern_ids(base))),
        (diag_answer(base), trade_answer(base, position_size_pct=100.0)),                                 # 仓位超上限
        (diag_answer(base), decline_answer(base)),
        (diag_answer(base, trend="range", cycle_position="consolidation"),),                              # 闸门一
        (diag_answer(base, confidence=0.99), trade_answer(base)),
        ("不是 JSON", "还是不对", "也不对"),                                                               # 第一阶段降级
        (diag_answer(base), bad, bad, bad),                                                               # 第二阶段降级
    ]
    for answers in cases:
        queue(llm, *answers)
        r = run(llm, tmp_path)
        assert llm.completions == [], answers                                   # 每种情形问了预想的次数
        _no_recommending(json.dumps(r, ensure_ascii=False))
        _no_recommending(json.dumps(pa_api.brief(r), ensure_ascii=False))


def test_parse_json_tolerates_fences_and_chatter():
    assert ai.parse_json('```json\n{"a": 1}\n```') == ({"a": 1}, None)
    assert ai.parse_json('好的，结果如下：{"a": {"b": 2}} 以上') == ({"a": {"b": 2}}, None)
    assert ai.parse_json("[1, 2]")[0] is None
    obj, why = ai.parse_json('{"a": }')
    assert obj is None and "JSON 写得不对" in why
    assert ai.forbidden_words("这不是推荐，也不当推荐") == []
    assert ai.forbidden_words("推荐买入，目标价 10") == ["目标价", "推荐"]
    assert ai.redact("目标价 10") == "××× 10"


# ---------------------------------------------- 经验库、上一次、记录的键 ----

def test_cases_and_record_keys(llm, tmp_path, patterns):
    store = PaStore(tmp_path / "pa.db")
    base = program()
    prog_run = pl.analyze("600519", bars=up_bars(), stance=STANCE, store=store)
    store.set_outcome(prog_run["record_id"], "target", {"status": "target"})    # 一条有结果的案例
    queue(llm, diag_answer(base), trade_answer(base))
    r = run(llm, tmp_path, store=store)
    assert r["record_id"] != prog_run["record_id"]                 # 同一天的程序模式、AI 模式各是一条记录
    second = user_texts(llm)[1]
    assert f"后来{texts.LABELS['status']['target']}" in second     # 方案 5.5：同一个桶里最近的案例放进提示词

    queue(llm, diag_answer(base), trade_answer(base))
    again = run(llm, tmp_path, store=store)
    assert again["record_id"] == r["record_id"]                    # 同一个模型、同样的请求：还是那一条
    queue(llm, diag_answer(base), trade_answer(base))
    other = run(llm, tmp_path, store=store, profile=make_profile(llm, model="another-model"))
    assert other["mode"] == "ai" and other["record_id"] != r["record_id"]     # 换了模型另记一条
    degraded = run(llm, tmp_path, store=store)                     # 没排回答：拿到的是默认的一句话，三次都不过
    assert degraded["mode"] == "ai_degraded"
    assert degraded["record_id"] not in (r["record_id"], other["record_id"], prog_run["record_id"])
    assert len(store.list_runs("600519.SH", 10)) == 4

    later = pl.analyze("600519", bars=up_bars(cut=1701), stance=STANCE, store=store)
    assert later["previous"]["prediction"]["next_bar"]["actual"] in ("up", "down", "flat")
    assert later["previous"]["note"].startswith("上一次（")
    store.close()


def test_previous_ai_run_supplies_the_model_prediction(llm, tmp_path, patterns):
    store = PaStore(tmp_path / "pa.db")
    base = program()
    queue(llm, diag_answer(base), trade_answer(base))
    run(llm, tmp_path, store=store)
    later = pl.analyze("600519", bars=up_bars(cut=1701), stance=STANCE, store=store)
    pred = later["previous"]["prediction"]
    assert pred["next_bar"]["method"] == "ai" and pred["next_bar"]["predicted"] == "up"
    assert pred["next_phase"]["method"] == "ai" and pred["next_phase"]["unpredictable"] is True
    assert "AI" in later["previous"]["note"]
    store.close()


# ------------------------------------------------------------------ 接口 ----

@pytest.fixture()
def client(tmp_path, monkeypatch):
    patch_loader(monkeypatch, {"600519": frame(2).iloc[:1700].reset_index(drop=True)})
    fake_pattern(monkeypatch)
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        yield c


def test_api_runs_ai_mode_once_a_model_is_connected(client, llm):
    assert client.get("/api/pa/meta").json()["ai_available"] is False
    client.app.state.profiles.save(make_profile(llm))
    assert client.get("/api/pa/meta").json()["ai_available"] is True
    base = program()
    queue(llm, diag_answer(base), trade_answer(base))
    res = client.post("/api/pa/analyze", json={"symbol": "600519", "mode": "ai", "stance": STANCE})
    assert res.status_code == 200, res.text
    res = res.json()
    assert res["mode"] == "ai" and res["decision"]["action"] == "trade" and res["usage"]["calls"] == 2
    stored = client.get(f"/api/pa/runs/{res['record_id']}").json()
    assert stored["mode"] == "ai" and stored["usage"] == res["usage"]
    assert client.get("/api/pa/runs").json()["runs"][0]["mode"] == "ai"
    ps = client.get("/api/pa/predictions/stats", params={"symbol": "600519"}).json()
    assert ps["ai"]["recorded"] == 2
    assert all(q["path"] == "/v1/chat/completions" for q in llm.requests) and len(llm.requests) == 2
