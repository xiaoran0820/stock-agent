"""取一张图：K 线 → 图表类型换算 → 指标（库里的、自己写的公式），整理成前端画图用的列式数据。

- 按时间的图：横轴是日期（分钟图是当地钟点，见 `bars.chart_times`），指标在显示的第一根以前多算预热那几根。
- 不按时间的图（砖形等）：从显示的那段 K 线换算，横轴是序号（第 i 根记成 (i+1)·86400 秒，前端把刻度换成来源日期）；
  这种图没有成交量，要成交量的指标会单独报错，不影响别的。
- 单个指标出错（参数不对、数据不够）只在那一项里写 error，整张图照常返回。
"""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd

from . import bars as bars_mod
from . import charttypes as ct
from . import formula as fm
from . import library as lib
from .library import ChartError

MAX_INDICATORS = 24
FORMULA_WARMUP = 250            # 自己写的公式不知道要多少预热，按 250 根
CHART_TYPES = {t[0] for t in ct.TYPES}


def _clean(values, digits: int = 6) -> list:
    arr = np.asarray(values, dtype=float)
    out = np.round(arr, digits).tolist()
    return [None if (v is None or not math.isfinite(v)) else v for v in out]


def parse_indicators(raw, store=None) -> list[dict]:
    """[{uid, id, params} | {uid, formula_id, params} | {uid, code, params, name}] → 整理好的列表（出错的带 error）。"""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_INDICATORS:
        raise ChartError(f"指标一次最多 {MAX_INDICATORS} 个")
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ChartError("每个指标要是一个对象")
        uid = str(item.get("uid") or f"i{i}")[:40]
        try:
            if item.get("id"):
                spec, params = lib.normalize(item["id"], item.get("params"))
                out.append({"uid": uid, "type": "builtin", "spec": spec, "params": params,
                            "warmup": lib.warmup(spec.id, params)})
                continue
            code, params, name, fid = item.get("code"), item.get("params") or {}, item.get("name"), item.get("formula_id")
            if fid:
                saved = store.formula(fid) if store is not None else None
                if saved is None:
                    raise ChartError("这个公式不在了")
                code, name = saved.get("code"), name or saved.get("name")
                params = {**(saved.get("params") or {}), **params}
            comp = fm.compile_formula(code, params)
            out.append({"uid": uid, "type": "formula", "code": code, "params": comp.params, "outputs": comp.outputs,
                        "name": (str(name)[:30] if name else "自己写的"), "formula_id": fid,
                        "placement": item.get("placement") if item.get("placement") in ("price", "pane") else "pane",
                        "warmup": FORMULA_WARMUP})
        except ChartError as exc:
            out.append({"uid": uid, "type": "error", "error": str(exc), "id": item.get("id"),
                        "formula_id": item.get("formula_id")})
    return out


def compute_indicator(entry: dict, frame: pd.DataFrame, shown_from: int, ctx: dict) -> dict:
    """算一个指标，只留显示的那段。"""
    if entry["type"] == "error":
        return {"uid": entry["uid"], "error": entry["error"]}
    try:
        if entry["type"] == "builtin":
            spec, params = entry["spec"], entry["params"]
            res = lib.compute(spec.id, params, frame if not spec.profile else frame.iloc[shown_from:].reset_index(drop=True),
                              ctx)
            base = {"uid": entry["uid"], "kind": "builtin", "id": spec.id, "name": spec.name, "short": spec.short,
                    "placement": spec.placement, "params": params, "levels": list(spec.levels)}
            if spec.profile:
                return {**base, "profile": res["profile"]}
            outputs = []
            for o in spec.outputs:
                outputs.append({"key": o.key, "label": lib.label(o.label, params), "style": o.style, "color": o.color,
                                "width": o.width, "offset": lib.offset_of(o, params),
                                "values": _clean(res["outputs"][o.key][shown_from:])})
            return {**base, "outputs": outputs}
        lines = fm.run(entry["code"], frame, entry["params"])
        return {"uid": entry["uid"], "kind": "formula", "formula_id": entry.get("formula_id"), "name": entry["name"],
                "short": entry["name"], "placement": entry["placement"], "params": entry["params"], "levels": [],
                "outputs": [{"key": f"o{i}", "label": x["name"], "style": x["style"], "color": x["color"] or f"c{i % 6 + 1}",
                             "width": x["width"], "offset": 0, "values": _clean(x["values"][shown_from:])}
                            for i, x in enumerate(lines)]}
    except ChartError as exc:
        return {"uid": entry["uid"], "error": str(exc)}


def build(req: dict, store=None, now: datetime | None = None) -> dict:
    """POST /api/chart/series 的内容。"""
    if not isinstance(req, dict):
        raise ChartError("请求要是一个对象")
    chart_type = req.get("chart_type") or "candles"
    if chart_type not in CHART_TYPES:
        raise ChartError("图表类型不对")
    period = req.get("period") or "day"
    entries = parse_indicators(req.get("indicators"), store)
    bricks = chart_type in ct.BRICK_TYPES
    warm = 0 if bricks else max([e.get("warmup", 0) for e in entries] or [0])
    b = bars_mod.load(req.get("symbol"), period, req.get("count"), req.get("adjust") or "qfq", warmup=warm,
                      until=req.get("until"), now=now)
    notes = [b.note] if b.note else []
    out: dict = {"symbol": b.sym.canonical, "name": b.name, "market": b.sym.market, "kind": b.sym.kind,
                 "period": period, "adjust": b.adjust, "chart_type": chart_type, "forming": b.forming,
                 "quality": b.quality, "time_axis": "index" if bricks else "time",
                 "tick": ct.min_tick(b.sym.kind, float(b.df["close"].iloc[-1])),
                 "events": b.events, "replay": {"until": req.get("until"), "next": b.next_date, "total": b.total}}
    if b.forming:
        notes.append("最后一根还没走完，价格还会变")
    ctx = {"period": period, "visible": req.get("visible") or {}}
    if bricks:
        opt = ct.parse_options(chart_type, req.get("chart_options"))
        shown = b.shown
        proj = ct.project(shown, chart_type, opt, out["tick"])
        frame = ct.to_frame(shown, proj)
        if b.forming and len(frame) and proj.rows and proj.rows[-1][0] == len(shown) - 1:
            notes.append("最后几块来自还没走完的那根 K 线，还会变")
        shown_from = 0
        dates = bars_mod.frame_dates(frame, period) if len(frame) else []
        out["bars"] = {"t": [(i + 1) * 86400 for i in range(len(frame))], "d": dates,
                       "o": _clean(frame["open"], 4), "h": _clean(frame["high"], 4), "l": _clean(frame["low"], 4),
                       "c": _clean(frame["close"], 4), "v": [None] * len(frame),
                       "dir": frame["direction"].astype(int).tolist() if len(frame) else [],
                       "boxes": _clean(frame["boxes"], 0)}
        out["box"] = {"size": proj.box, "basis": proj.box_basis, "source": opt.source, "reversal": opt.reversal,
                      "lines": opt.lines}
        if proj.kagi is not None:
            out["kagi"] = proj.kagi
        ctx["visible"] = {}
        if not len(frame):
            notes.append("这一段的价格变化不到一格，画不出来；把格子调小一点")
    else:
        frame = ct.heikin_ashi(b.df) if chart_type == "heikin_ashi" else b.df
        shown_from = b.shown_from
        view = frame.iloc[shown_from:]
        out["bars"] = {"t": bars_mod.chart_times(view, period), "d": bars_mod.frame_dates(view, period),
                       "o": _clean(view["open"], 4), "h": _clean(view["high"], 4), "l": _clean(view["low"], 4),
                       "c": _clean(view["close"], 4), "v": _clean(view["volume"], 0)}
        if chart_type == "heikin_ashi":
            raw = b.shown
            out["bars"]["raw_c"] = _clean(raw["close"], 4)
            notes.append("平均 K 线的开高低收是换算出来的，不是成交价；十字线上另外标出真实收盘价")
    out["indicators"] = [compute_indicator(e, frame, shown_from, ctx) for e in entries] if len(frame) else \
        [{"uid": e["uid"], "error": "没有可算的 K 线"} for e in entries]
    out["notes"] = notes
    return out


def frame_for(req: dict, store=None, now: datetime | None = None):
    """导出、助手的工具用：只要定下来的 K 线（不含还没走完的那根），返回 (Bars, 表, 指标列表)。"""
    entries = parse_indicators(req.get("indicators"), store)
    warm = max([e.get("warmup", 0) for e in entries] or [0])
    b = bars_mod.load(req.get("symbol"), req.get("period") or "day", req.get("count"), req.get("adjust") or "qfq",
                      warmup=warm, until=req.get("until"), now=now)
    df = b.df
    if b.forming:
        df = df.iloc[:-1].reset_index(drop=True)
    return b, df, entries
