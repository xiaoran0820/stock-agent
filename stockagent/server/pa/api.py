"""价格行为模块的接口（经 `server/registry.py` 装到应用上）：`/api/pa/*`、`/api/evidence`，和给助手的两个工具。

接口的形状照终端版方案 5.7；在约定之外加的键记在 `docs/terminal-server-notes.md`。
两个工具都是只读的：`analyze_price_action` 不存记录（存记录、跟踪、经验库只走页面上的"分析"），
`get_evidence` 只算证据。返回给模型的是精简过的 JSON。
"""

from __future__ import annotations

from fastapi import HTTPException, Query
from pydantic import BaseModel, Field

from ...data.http import DataError
from ...markets import SymbolError
from . import ai as ai_mod
from . import experience as exp_mod
from . import pipeline, texts
from . import pool as pool_mod
from .db import PaStore
from .stance import STANCES

FEATURE = "pa"


class AnalyzeBody(BaseModel):
    symbol: str = Field(max_length=40)
    risk_pct: float | None = None
    mode: str = Field(default="program", max_length=20)
    stance: str | None = Field(default=None, max_length=20)
    timeframe: str = Field(default="1d", max_length=8)


def ai_available(deps) -> bool:
    """页面上的"AI 模式"能不能点：用户在设置页接了模型（演示模式、只配了 Managed Agents 的都不算，见 brain/oneshot.py）。"""
    from ...brain import oneshot
    try:
        return oneshot.available(deps.settings, deps.profiles)
    except Exception:  # noqa: BLE001 - 读不了接入配置就当没接
        return False


_pool_stats: pool_mod.PoolStats | None = None         # 这次服务的股票池统计（工具也要用；register 时设上）


def _pool_lookup():
    stats = _pool_stats
    return stats.lookup if stats is not None else None


def register(deps) -> dict:
    global _pool_stats
    store = PaStore(deps.settings.data_dir / "pa.db")
    app = deps.app
    # 股票池的形态统计：数据仓经事件向研究模块要；真正启动服务时在后台线程里算，测试里由测试调 run_pending()
    pool_stats = pool_mod.PoolStats(store, lambda: pool_mod.warehouse_from(deps.events), years=pipeline.YEARS,
                                    risk_pct=pipeline.normalize_risk(None), background=bool(getattr(deps, "live", False)))
    _pool_stats = pool_stats
    app.state.pa_pool_stats = pool_stats                # 测试里拿得到

    def _run(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except pipeline.PaError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/pa/meta")
    def pa_meta():
        return texts.meta(ai_available(deps))

    @app.post("/api/pa/analyze")
    def pa_analyze(body: AnalyzeBody):
        mode = (body.mode or "program").strip().lower()
        if mode not in ("program", "ai"):
            raise HTTPException(400, "mode 只能是 program 或 ai")
        if mode == "ai":        # 没接模型时 analyze_ai 自己降级成程序的结果（mode = ai_degraded，写明原因），不发请求
            return _run(ai_mod.analyze_ai, body.symbol, settings=deps.settings, profiles=deps.profiles,
                        timeframe=body.timeframe, risk_pct=body.risk_pct, stance=body.stance, store=store, save=True,
                        pool_lookup=pool_stats.lookup)
        return _run(pipeline.analyze, body.symbol, timeframe=body.timeframe, risk_pct=body.risk_pct,
                    stance=body.stance, store=store, save=True, pool_lookup=pool_stats.lookup)

    @app.get("/api/pa/runs")
    def pa_runs(symbol: str | None = Query(None, max_length=40), limit: int = Query(50, ge=1, le=200)):
        sym = None
        if symbol:
            try:
                sym = pipeline.ds.resolve(symbol).canonical
            except (SymbolError, DataError):
                sym = symbol.strip().upper()
        return {"runs": [exp_mod.run_row(r) for r in store.list_runs(sym, limit)]}

    def _get(rid: str) -> dict:
        record = store.get_run(rid[:40])
        if record is None:
            raise HTTPException(404, "没有这条分析记录（可能已经删了）")
        return record

    @app.get("/api/pa/runs/{rid}")
    def pa_run(rid: str):
        return _get(rid)

    @app.get("/api/pa/runs/{rid}/track")
    def pa_run_track(rid: str):
        _get(rid)
        return _run(pipeline.track_run, store, rid[:40])

    @app.delete("/api/pa/runs/{rid}")
    def pa_run_delete(rid: str):
        if not store.delete_run(rid[:40]):
            raise HTTPException(404, "没有这条分析记录（可能已经删了）")
        return {"ok": True}

    @app.get("/api/pa/experience")
    def pa_experience():
        return exp_mod.experience(store)

    @app.get("/api/pa/predictions/stats")
    def pa_prediction_stats(symbol: str | None = Query(None, max_length=40), timeframe: str | None = Query(None, max_length=8)):
        tf = _run(pipeline.normalize_timeframe, timeframe) if timeframe else None
        sym, lost, lost_ai = None, None, None
        if symbol:
            sym, lost, lost_ai = pipeline.ds.resolve(symbol).canonical, 0, 0
            for t in ([tf] if tf else pipeline.TIMEFRAME_IDS):
                if store.pending_predictions(sym, t):
                    bars = _run(pipeline.load_bars, sym, t)
                    feats = pipeline.KlineFeatures(bars.df, bars.unit)
                    pipeline.resolve_predictions(store, sym, t, feats)
                    # 分钟周期滚出去的，核对不了；按历史数的、模型给的分开数
                    lost += pipeline.unresolvable_predictions(store, sym, t, feats)
                    lost_ai += pipeline.unresolvable_predictions(store, sym, t, feats, method="ai")
        return pipeline.prediction_stats(store, sym, tf, unresolvable=lost, unresolvable_ai=lost_ai)

    @app.get("/api/evidence")
    def evidence(symbol: str = Query(..., min_length=1, max_length=40), stance: str | None = Query(None, max_length=20),
                 timeframe: str = Query("1d", max_length=8)):
        return _run(pipeline.evidence_for, symbol, timeframe=timeframe, stance=stance, pool_lookup=pool_stats.lookup)

    def close() -> None:
        global _pool_stats
        pool_stats.close()
        if _pool_stats is pool_stats:
            _pool_stats = None
        store.close()

    return {"features": [FEATURE], "tools": TOOLS, "close": close}


# ------------------------------------------------------------------ 工具 ----

def _brief_evidence(items: list[dict]) -> list[dict]:
    return [{"id": e["evidence_id"], "label": e["label"], "sample_size": e["sample_size"], "win_rate": e["win_rate"],
             "avg_return_pct": e["avg_return_pct"], "max_drawdown_pct": e["max_drawdown_pct"],
             "baseline_avg_return_pct": (e.get("context") or {}).get("baseline_avg_return_pct"),
             "buy_hold_pct": (e.get("context") or {}).get("buy_hold_pct"),
             "qualified": e["qualified"], "fail_reason": e["fail_reason"]} for e in items]


def brief(result: dict) -> dict:
    """给模型看的精简版分析结果。"""
    lab = texts.LABELS
    d = result["decision"]
    nodes = result["tree"]["nodes"]
    out = {
        "symbol": result["symbol"], "name": result["name"], "timeframe": result["timeframe"], "as_of": result["as_of"],
        "stance": result["stance"]["label"],
        "conclusion": {"action": d["action"], "action_text": lab["action"][d["action"]],
                       "direction": d["direction"], "order_type": d["order_type"], "reason": result["tree"]["reason"]},
        "plan": result["plan"], "draft": result.get("draft"),
        "diagnosis": {"trend": result["diagnosis"]["trend"], "cycle_position": result["diagnosis"]["cycle_position"],
                      "confidence": result["diagnosis"]["confidence"], "risk_events": result["diagnosis"]["risk_events"],
                      "answers": {n["node_id"]: n["answer_text"] for n in nodes if n["stage"] == "diagnosis"}},
        "gates": [{"gate": n["node_id"], "passed": n["passed"], "note": n["note"]} for n in nodes if n["stage"] == "decision"],
        "key_levels": [{"label": lv["label"], "price": lv["price"], "role": lv["role"], "distance_pct": lv["distance_pct"],
                        "distance_atr": lv["distance_atr"]} for lv in result["levels"][:6]],
        "evidence": _brief_evidence(result["evidence"]),
        "next_bar": {k: result["next_bar"][k] for k in ("unpredictable", "direction", "probabilities", "reasoning")},
        "next_phase": {k: result["next_phase"][k] for k in ("unpredictable", "phase", "probabilities", "reasoning")},
        "checks_failed": [c["message"] for c in result["checks"] if not c["ok"]],
        "notes": result["notes"],
        "disclaimer": texts.DISCLAIMER,
    }
    return out


def _tool_analyze(args: dict) -> dict:
    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise pipeline.PaError("缺少参数 symbol")
    result = pipeline.analyze(symbol[:40], timeframe=args.get("timeframe") or "1d", risk_pct=args.get("risk_pct"),
                              stance=args.get("stance"), store=None, save=False, pool_lookup=_pool_lookup())
    return brief(result)


def _tool_evidence(args: dict) -> dict:
    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise pipeline.PaError("缺少参数 symbol")
    res = pipeline.evidence_for(symbol[:40], timeframe=args.get("timeframe") or "1d", stance=args.get("stance"),
                                pool_lookup=_pool_lookup())
    return {"symbol": res["symbol"], "name": res["name"], "as_of": res["as_of"], "stance": res["stance"]["label"],
            "evidence": _brief_evidence(res["evidence"]), "notes": res["notes"], "disclaimer": texts.DISCLAIMER}


_STANCE_SCHEMA = {"type": "string", "enum": list(STANCES),
                  "description": "交易倾向（默认 conservative 保守）：" + "；".join(
                      f"{s['id']} {s['label']}：{s['summary'].rstrip('。')}" for s in texts.STANCES) + "。"}
_TF_SCHEMA = {"type": "string", "enum": list(pipeline.TIMEFRAME_IDS),
              "description": "周期：1d 日线（默认）、1w 周线、1M 月线；5m、15m、30m、60m 分钟线（只取得到最近一段、不复权，"
                             "证据只有这只股票自己这一段的，样本少，多半只给观察）"}

TOOLS = [
    {
        "name": "analyze_price_action",
        "title": "价格行为分析",
        "description": (
            "按写明的价格行为规则，机械地分析一只股票最后一根已经定下来的 K 线（只用收盘后定下来的数据；分钟线是走完以后定下来的）："
            "六个诊断问题（高低点结构、20 根区间位置、最后一根强弱、量能、离关键位远近、波动），"
            "五道闸门（顺着趋势、盈亏比、证据、单笔风险额度、入场方式），"
            "证据（这只股票自己历史上按同样规则做的形态统计；本机研究数据仓里下载过包含它的股票池时，另有同一个池里逐只统计的；"
            "都只看样本外、按不重叠的笔数算，并和「每天都进场持有同样天数」的对照比），"
            "以及下一根、下一段行情的历史频率（附样本数；比不出差别时写「看不出来」）。"
            "结论只有三种：按规则成立 / 观察 / 不做；成立时给出入场、止损、止盈和按用户单笔风险额度算出的仓位上限，"
            "过不了某道闸门就写明卡在哪一道。A 股不出做空方向。"
            "策略是纪律，不是预测：这个项目自己的研究里（35 种强化学习练法、38 个找规律的检验、三个自有买卖策略），"
            "没有一种办法稳定跑赢买入持有。结果不是推荐，也不是投资建议；不要替用户决定买卖或仓位。"
            "这个工具只读，不存记录。"),
        "effects": ["read"],
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "股票代码或名称，如 600519、00700.HK、AAPL"},
                "risk_pct": {"type": "number", "minimum": 0.1, "maximum": 5,
                             "description": "单笔风险额度（%）：一笔打到止损时亏本金的百分之几，默认 1。只在用户自己给了时才填"},
                "stance": _STANCE_SCHEMA,
                "timeframe": _TF_SCHEMA,
            },
            "required": ["symbol"],
        },
        "handler": _tool_analyze,
    },
    {
        "name": "get_evidence",
        "title": "量化证据",
        "description": (
            "一只股票的量化证据：三个自有策略（吊灯止损、波动率目标、趋势投票）在这只股票同一段日 K 上的回测，"
            "和价格行为规则的形态统计（做多；港股美股另算做空；本机研究数据仓里下载过包含它的股票池时，另有池里逐只统计的一条）。"
            "都只统计最后 30% 的时间（样本外），形态统计按不重叠的笔数算，"
            "并给出对照（每天都进场、持有同样天数的平均收益）和买入持有。"
            "证据达标 = 样本外 ≥ 30 笔且平均收益不低于对照。这是历史统计，不是预测，也不是推荐。"),
        "effects": ["read"],
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "股票代码或名称"},
                "stance": _STANCE_SCHEMA,
                "timeframe": _TF_SCHEMA,
            },
            "required": ["symbol"],
        },
        "handler": _tool_evidence,
    },
]
