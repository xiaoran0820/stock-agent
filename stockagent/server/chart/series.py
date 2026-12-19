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
from . import cnday
from . import derivs as derivs_mod
from . import formula as fm
from . import library as lib
from . import orderflow as of
from .library import ChartError

MAX_INDICATORS = 24
FORMULA_WARMUP = 250            # 自己写的公式不知道要多少预热，按 250 根
CHART_TYPES = {t[0] for t in ct.TYPES}
ORDERFLOW_IDS = ("cvd", "delta")


def orderflow_ctx(b, period: str, sample: bool, now: datetime | None, df: pd.DataFrame | None = None,
                  recorded: dict | None = None) -> tuple:
    """Delta / CVD 用的数据：有逐笔（或示例）用逐笔，没有的按小周期推算。返回 (逐笔数据或 None, ctx 里的函数)。
    Delta 一律按真实的 K 线算（平均 K 线也一样），和图表类型无关。recorded：页面带来的行情模块的分笔（orderflow.from_market）。"""
    df = b.df if df is None else df
    trades = None
    if of.footprint_support(b.sym, period) is None:
        trades = of.load_trades(b.sym, period, df, sample, recorded)
    cache: dict = {}

    def get(mode: str):
        if mode not in cache:
            cache[mode] = of.delta_series(df, b.sym, period, mode, trades=trades or {}, adjust=b.adjust, now=now)
        return cache[mode]
    return trades, get


def _lower_loader(b, period: str, now: datetime | None):
    """交易时段成交量分布要的更小周期的 K 线：用到才取，一次请求里同一个周期只取一次。"""
    cache: dict = {}
    adjust = "none" if bars_mod.is_minute(period) else b.adjust

    def get(sub: str):
        if sub not in cache:
            cache[sub] = bars_mod.intrabars(b.sym, sub, adjust, now)
        return cache[sub]
    return get


def recorded_of(req: dict):
    """请求里带来的行情模块的分笔（页面从 /api/market/orderflow/bars 取的），没有就是 None。"""
    of_req = req.get("orderflow")
    return of_req.get("recorded") if isinstance(of_req, dict) else None


def _clean(values, digits: int = 6) -> list:
    arr = np.asarray(values, dtype=float)
    out = np.round(arr, digits).tolist()
    return [None if (v is None or not math.isfinite(v)) else v for v in out]


PY_MAX = 38000                   # Python 指标的代码最长多少字符（存在 chart.db 里，一条最多 40000 字节）
PY_STYLES = ("line", "dash", "dots", "step", "hist", "hidden")
PY_MAX_LINES = 12


def has_python(entries: list[dict]) -> bool:
    return any(e["type"] == "python" for e in entries)


def check_python(code) -> str:
    """只检查语法（compile 不执行代码），真正跑在运行环境的工作进程里。"""
    if not isinstance(code, str) or not code.strip():
        raise ChartError("Python 指标的代码是空的")
    if len(code) > PY_MAX:
        raise ChartError(f"Python 指标的代码最长 {PY_MAX} 个字符")
    try:
        compile(code, "<指标>", "exec")
    except SyntaxError as exc:
        raise ChartError(f"第 {exc.lineno} 行有语法错误：{exc.msg}") from None
    return code


def check_py_params(params) -> dict:
    if not isinstance(params, dict) or len(params) > 30:
        raise ChartError("Python 指标的参数要是一个对象，最多 30 个")
    out = {}
    for k, v in params.items():
        if not isinstance(k, str) or not k.isidentifier() or len(k) > 30:
            raise ChartError(f"参数名不对：{str(k)[:30]}")
        if isinstance(v, bool) or isinstance(v, (int, float)) or (isinstance(v, str) and len(v) <= 200):
            out[k] = v
        else:
            raise ChartError(f"参数 {k} 只能是数字、文字或真假")
    return out


def python_lines(result, style, colors, n: int) -> list[dict]:
    """把 Python 指标给的 result 整理成几条线：一个序列（Series、数组、列表）= 一条；dict 或 DataFrame = 每项一条。
    style、colors 是可选的 {线名: 样式 / 颜色}。"""
    if result is None:
        raise ChartError("代码里没有给 result（把要画的线赋给 result）")
    if isinstance(result, pd.DataFrame):
        items = [(str(c), result[c]) for c in result.columns]
    elif isinstance(result, dict):
        items = [(str(k), v) for k, v in result.items()]
    else:
        items = [("值", result)]
    if not items or len(items) > PY_MAX_LINES:
        raise ChartError(f"result 要有 1 到 {PY_MAX_LINES} 条线")
    style = style if isinstance(style, dict) else {}
    colors = colors if isinstance(colors, dict) else {}
    out = []
    for name, values in items:
        try:
            arr = np.asarray(values.to_numpy() if hasattr(values, "to_numpy") else values, dtype=float).reshape(-1)
        except (TypeError, ValueError):
            raise ChartError(f"「{name[:20]}」里有不是数字的值") from None
        if len(arr) != n:
            raise ChartError(f"「{name[:20]}」有 {len(arr)} 个值，K 线有 {n} 根，要一样多")
        st = style.get(name, "line")
        col = colors.get(name)
        out.append({"name": name[:20], "values": arr, "style": st if st in PY_STYLES else "line",
                    "color": col if isinstance(col, str) and len(col) <= 9 else None})
    return out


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
            lang = "python" if item.get("python") is not None else "formula"
            if lang == "python":
                code = item.get("python")
            if fid:
                saved = store.formula(fid) if store is not None else None
                if saved is None:
                    raise ChartError("这个公式不在了")
                code, name = saved.get("code"), name or saved.get("name")
                lang = saved.get("lang") or "formula"
                params = {**(saved.get("params") or {}), **params}
            if lang == "python":
                out.append({"uid": uid, "type": "python", "code": check_python(code), "params": check_py_params(params),
                            "name": (str(name)[:30] if name else "Python 指标"), "formula_id": fid,
                            "placement": item.get("placement") if item.get("placement") in ("price", "pane") else "pane",
                            "warmup": FORMULA_WARMUP})
                continue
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
            # 分布类的只用显示的那段（筹码分布例外：要从预热那段推起）
            whole = not spec.profile or spec.history
            res = lib.compute(spec.id, params, frame if whole else frame.iloc[shown_from:].reset_index(drop=True), ctx)
            base = {"uid": entry["uid"], "kind": "builtin", "id": spec.id, "name": spec.name, "short": spec.short,
                    "placement": spec.placement, "params": params, "levels": list(spec.levels)}
            if spec.profile:
                return {**base, "profile": res["profile"]}
            outputs = []
            for o in spec.outputs:
                outputs.append({"key": o.key, "label": lib.label(o.label, params), "style": o.style, "color": o.color,
                                "width": o.width, "offset": lib.offset_of(o, params),
                                **({"ref": o.ref} if o.ref else {}),
                                "values": _clean(res["outputs"][o.key][shown_from:])})
            return {**base, "outputs": outputs}
        if entry["type"] == "python":
            run = ctx.get("python")
            if run is None:
                raise ChartError("要先在「设置 → 运行环境」里打开运行 Python，才能算 Python 写的指标")
            lines = run(entry["code"], frame, entry["params"])
            return {"uid": entry["uid"], "kind": "python", "formula_id": entry.get("formula_id"), "name": entry["name"],
                    "short": entry["name"], "placement": entry["placement"], "params": entry["params"], "levels": [],
                    "outputs": [{"key": f"o{i}", "label": x["name"], "style": x["style"],
                                 "color": x["color"] or f"c{i % 6 + 1}", "width": 1, "offset": 0,
                                 "values": _clean(x["values"][shown_from:])} for i, x in enumerate(lines)]}
        lines = fm.run(entry["code"], frame, entry["params"])
        return {"uid": entry["uid"], "kind": "formula", "formula_id": entry.get("formula_id"), "name": entry["name"],
                "short": entry["name"], "placement": entry["placement"], "params": entry["params"], "levels": [],
                "outputs": [{"key": f"o{i}", "label": x["name"], "style": x["style"], "color": x["color"] or f"c{i % 6 + 1}",
                             "width": x["width"], "offset": 0, "values": _clean(x["values"][shown_from:])}
                            for i, x in enumerate(lines)]}
    except ChartError as exc:
        return {"uid": entry["uid"], "error": str(exc)}


def build(req: dict, store=None, now: datetime | None = None, python=None, derivs=None) -> dict:
    """POST /api/chart/series 的内容。python：跑 Python 指标的函数（运行环境开着时由路由给，见 api.py）。"""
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
                 "events": b.events, "replay": {"until": req.get("until"), "next": b.next_date, "total": b.total,
                            "left": b.left}}
    if b.forming:
        notes.append("最后一根还没走完，价格还会变")
    ctx = {"period": period, "visible": req.get("visible") or {}, "python": python,
           "lower": _lower_loader(b, period, now), "derivs": derivs_mod.loader(b.sym, period, derivs, now),
           "cn": cnday.loader(b.sym, period, b.adjust)}
    sample = bool((req.get("orderflow") or {}).get("sample") or (req.get("footprint") or {}).get("sample"))
    trades = None
    wants_of = any(e["type"] == "builtin" and e["spec"].id in ORDERFLOW_IDS for e in entries)
    if not bricks and (wants_of or chart_type == "footprint"):
        trades, ctx["orderflow"] = orderflow_ctx(b, period, sample, now, recorded=recorded_of(req))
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
        if chart_type == "footprint":
            fp_opts = {**(req.get("footprint") or {}), "sample": sample}
            fp = of.footprint(b.sym, period, b.shown.reset_index(drop=True), fp_opts, b.forming,
                              data=trades if trades is not None else None)
            out["footprint"] = fp
            if not fp["available"]:
                notes.append(fp["reason"])
            elif fp.get("sample"):
                notes.append(of.SAMPLE_NOTE)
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
