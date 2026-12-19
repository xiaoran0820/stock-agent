"""图表模块的路由：/api/chart/…（挂法见 server/registry.py 开头的说明）。

数据存在 `data_dir/chart.db`（`store.py`）。警报由定时任务每 30 秒查一次（只在真正启动服务时跑），
触发时记日志、发 `chart.alert_fired` 事件（助手模块据此推送），页面轮询 `/api/chart/alerts/log` 弹提示。
只是提醒，没有任何下单的能力。
"""

from __future__ import annotations

import json
import sys

from fastapi import Body, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from ...data import service as ds
from ..quant import signals as signals_mod
from ..quant import strategies as strat
from ..registry import ToolUnavailable
from . import alerts as al
from . import bars as bars_mod
from . import charttypes as ct
from . import cnday
from . import derivs as derivs_mod
from . import extras
from . import formula as fm
from . import library as lib
from . import orderflow as of
from . import series
from .library import ChartError
from .store import KINDS, MAX_DRAWINGS, UNDO_STEPS, ChartStore, StaleError

LAYOUT_KEY = "layout"
TOOL_ROWS = 60               # 助手读指标时最多给最近多少根
TOOL_INDICATORS = 8

PY_DOC = ("用 Python 写指标：代码里有两个现成的变量——bars（这张图的 K 线，pandas 表，列是 date、open、high、low、close、"
          "volume，最前面多给一段预热）和 params（你填的参数，dict）。把要画的线赋给 result：一个序列（pandas Series、"
          "numpy 数组、列表，长度和 bars 一样）是一条线，dict 或 DataFrame 是每项一条。可选 style = {线名: 'line' / "
          "'dash' / 'dots' / 'step' / 'hist' / 'hidden'}、colors = {线名: 'c1'~'c6' 或 '#rrggbb'}。"
          "代码在运行环境的工作进程里跑（要先在「设置 → 运行环境」里打开），一次最多 30 秒。"
          "代码以你的用户身份和权限运行，没有沙箱：它能读写你能读写的文件、能联网。只运行你信任的代码。")
# 示例画在单独一栏里：几条线要差不多大小（中线这种价格级的数和离均差放一栏，柱子会被压平）
PY_EXAMPLE = ("n = int(params.get('n', 20))\n"
              "diff = bars.close - bars.close.rolling(n).mean()\n"
              "result = {'离均差': diff, '5 根均线': diff.rolling(5).mean()}\n"
              "style = {'离均差': 'hist'}\n")

DISCLAIMER = ("图表里的指标、画线、警报和条件扫描都是按写明的规则算的，只是看盘和提醒的工具，"
              "不是推荐，也不预测涨跌；这里没有任何下单的能力。")


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except StaleError as exc:
        return JSONResponse({"error": str(exc), "current": exc.current}, status_code=409)
    except extras.ParquetMissing as exc:          # 页面据 code 给「去装包」这类一步过去的按钮
        return JSONResponse({"error": str(exc), "code": "pyarrow", "link": exc.link}, status_code=409)
    except (ChartError, strat.StrategyError) as exc:
        raise HTTPException(400, str(exc)) from None


def meta(alert_trades: bool = False) -> dict:
    """alert_trades：警报在后台取得到行情模块录的分笔不（orderflow.Recorded.available）。"""
    return {
        "indicators": lib.catalog(), "categories": list(lib.CATEGORIES),
        "not_done": [{"name": n, "why": w} for n, w in lib.NOT_DONE],
        "chart_types": [{"id": i, "name": n, "group": g} for i, n, g in ct.TYPES],
        "periods": [{"id": p, "name": bars_mod.PERIOD_NAMES[p], "minute": bars_mod.is_minute(p),
                     "default_count": bars_mod.DEFAULT_COUNT[p], "max_count": bars_mod.MAX_COUNT[p]}
                    for p in bars_mod.PERIODS],
        "minutes_ready": bars_mod.minutes_ready(),
        "drawings": {"kinds": [{"id": k, "name": n, "points": p} for k, (n, p) in KINDS.items()],
                     "undo_steps": UNDO_STEPS, "max": MAX_DRAWINGS},
        "alerts": {"operands": al.OPERANDS, "ops": al.OPS, "frequencies": al.FREQUENCIES,
                   "line_kinds": sorted(al.LINE_KINDS), "max_conditions": al.MAX_CONDITIONS,
                   "check_seconds": al.CHECK_SECONDS,
                   "python": {"timeout": al.PY_TIMEOUT, "frequency": al.PY_FREQUENCY,
                              "scan_seconds": extras.SCAN_PY_SECONDS}},
        "formula": {"doc": fm.DOC, "max_len": fm.MAX_LEN, "max_outputs": fm.MAX_OUTPUTS},
        "python": {"doc": PY_DOC, "example": PY_EXAMPLE, "styles": list(series.PY_STYLES), "max_len": series.PY_MAX},
        "orderflow": {"clusters": of.CLUSTERS, "footprint_periods": list(of.FOOTPRINT_PERIODS),
                      "has_trades": of.provider() is not None, "has_book": of.book_provider() is not None,
                      "alert_trades": bool(alert_trades or of.provider() is not None),
                      "no_alert_trades": of.NO_ALERT_TRADES,
                      "sample_note": of.SAMPLE_NOTE, "no_trades": of.NO_TRADES, "heatmap_cn_hk": of.HEATMAP_CN_HK,
                      "max_footprint_bars": of.MAX_FOOTPRINT_BARS, "ratio": of.RATIO_DEFAULT, "run": of.RUN_DEFAULT},
        "export": {"formats": list(extras.EXPORT_FORMATS), "note": extras.PARQUET_NOTE},
        "markers": {"kinds": list(extras.MARKER_KINDS),
                    "strategies": [{"id": n, "name": strat.STRATEGIES[n].title}
                                   for n in signals_mod.signal_strategies()],
                    "signal_disclaimer": signals_mod.DISCLAIMER},
        "limits": {"indicators": series.MAX_INDICATORS, "compare": extras.MAX_COMPARE, "scan": extras.SCAN_MAX},
        "disclaimer": DISCLAIMER,
    }


def _alert_view(a: dict) -> dict:
    out = dict(a)
    try:
        out["texts"] = [al.describe(c) for c in a.get("conditions") or []]
    except (KeyError, TypeError):
        out["texts"] = []
    return out


def _check_drawing_refs(store: ChartStore, alert: dict) -> None:
    """警报用到的线要在这只股票、这个周期的图上，而且是能算出价位的那几种。"""
    refs = [o for c in alert["conditions"] for o in (c["left"], c.get("right"), c.get("right2"))
            if o and o.get("kind") == "drawing"]
    if not refs:
        return
    items = {d["id"]: d for d in store.drawings(alert["symbol"], alert["period"])["items"]}
    for o in refs:
        d = items.get(o["id"])
        if d is None:
            raise ChartError("选的线不在这只股票这个周期的图上")
        if d["kind"] not in al.LINE_KINDS:
            raise ChartError("这种线（竖线、文字、量尺等）不能当警报的条件")


def _flow_warnings(alert: dict, recorded: of.Recorded) -> list[str]:
    """建好、改好警报时说一声：用到分笔的条件（足迹图、Delta、CVD），这只没在录的话会怎样。不替用户开始录（方案 8.7）。"""
    fp = al.uses(alert, lambda o: o.get("kind") == "footprint")
    flow = al.uses(alert, al.is_flow)
    if not (fp or flow) or alert.get("market") not in of.RECORDED_MARKETS:
        return []
    try:
        got = recorded.get(bars_mod.resolve(alert["symbol"]), "1m", 1, cache=False) or {}      # 现取：可能刚点了开始录
    except ToolUnavailable:
        return [] if fp else ["Delta、CVD：行情模块没起来，拿不到录的分笔，都按更小周期的 K 线推算（触发记录里会写明）。"]
    except ChartError as exc:
        return [f"录的分笔没读到：{exc}"]
    if got.get("error"):
        return [f"录的分笔没读到：{got['error']}"]
    state = got.get("recording")
    if state == "running":
        return []
    head = f"{alert['symbol']} 的分笔录制停了" if state == "stopped" else f"还没有录过 {alert['symbol']} 的分笔"
    parts = (["足迹图的条件要录到以后才算得出来（没录到的那根不算，警报那一行会写明）"] if fp else []) + \
            (["Delta、CVD 没录到的 K 线按更小周期的 K 线推算（触发记录里会写明）"] if flow else [])
    return [f"{head}：{'；'.join(parts)}。要录就在「看板 → 数据源 → 订单流录制」里点开始，建警报不会替你开始录。"]


def _check_template(store: ChartStore, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ChartError("模板要是一个对象")
    inds = payload.get("indicators") or []
    entries = series.parse_indicators(inds, store)
    bad = [e for e in entries if e["type"] == "error"]
    if bad:
        raise ChartError(f"模板里有指标不对：{bad[0]['error']}")
    out = {"indicators": inds}
    if payload.get("chart_type") is not None:
        if payload["chart_type"] not in series.CHART_TYPES:
            raise ChartError("图表类型不对")
        out["chart_type"] = payload["chart_type"]
    for key in ("styles", "chart_options"):
        if payload.get(key) is not None:
            if not isinstance(payload[key], dict):
                raise ChartError("样式要是一个对象")
            out[key] = payload[key]
    return out


def _check_formula(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ChartError("公式要是一个对象")
    placement = payload.get("placement") if payload.get("placement") in ("price", "pane") else "pane"
    if payload.get("lang") == "python":
        return {"lang": "python", "code": series.check_python(payload.get("code")),
                "params": series.check_py_params(payload.get("params") or {}), "outputs": [], "placement": placement}
    comp = fm.compile_formula(payload.get("code"), payload.get("params"))
    placement = payload.get("placement") if payload.get("placement") in ("price", "pane") else "pane"
    return {"code": payload.get("code"), "params": comp.params, "outputs": comp.outputs, "placement": placement}


class PyBridge:
    """警报、扫一遍里跑 Python 指标，接到运行环境上（docs/tx-runtime-notes.md 9.2）。后台跑不经过请求、不调 check，
    开关关着时 rt.run 照样拒绝。跑不成一律抛 alerts.NotJudged：超时、代码出错、结果不对的这根不再试。"""

    def __init__(self, get_runtime) -> None:
        self.get = get_runtime

    def why_not(self, remote: bool = False) -> str | None:
        rt = self.get()
        if rt is None:
            return "运行环境模块没起来，跑不了 Python 指标"
        why = rt.why_not()
        if why:
            return al.PY_OFF if not rt.enabled else why     # 关着：换成警报这边的说法，说清打开以后怎样
        if remote and not rt.gate.allow_remote:
            return al.PY_REMOTE_OFF
        return None

    def run(self, code: str, df, params: dict, timeout: float) -> list[dict]:
        rt = self.get()
        if rt is None:
            raise al.NotJudged("运行环境模块没起来，跑不了 Python 指标")
        bars_df = df[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)
        try:
            res = rt.run(code, {"bars": bars_df, "params": dict(params)}, returns=("result", "style", "colors"),
                         timeout=timeout, label="chart.alert")
        except rt.Problem as exc:
            raise al.NotJudged(str(exc)) from None
        if res.status == "timeout":
            raise al.NotJudged(f"Python 指标 {timeout:.0f} 秒没算完", skip_bar=True)
        if not res.ok:
            err = res.error or {}
            text = f"{err.get('ename') or res.status}: {err.get('evalue') or ''}".strip(": ")
            if err.get("line"):
                text += f"（第 {err['line']} 行）"
            if err.get("ename") == "ModuleNotFoundError":
                text += "；缺的包在「运行环境 → 装包」里装"
            raise al.NotJudged(f"Python 指标出错：{text}", skip_bar=True)
        v = res.values or {}
        try:
            return series.python_lines(v.get("result"), v.get("style"), v.get("colors"), len(bars_df))
        except ChartError as exc:
            raise al.NotJudged(f"Python 指标给的结果不对：{exc}", skip_bar=True) from None


def _tools(store: ChartStore, engine: al.AlertEngine, watchlist, recorded: of.Recorded | None = None,
           derivs=None) -> list[dict]:
    recorded = recorded or of.Recorded()

    def t_indicators(args: dict):
        inds = args.get("indicators") or []
        if not isinstance(inds, list) or not 1 <= len(inds) <= TOOL_INDICATORS:
            raise ChartError(f"indicators 要 1 到 {TOOL_INDICATORS} 个")
        rows = max(1, min(int(args.get("rows") or 20), TOOL_ROWS))
        req = {"symbol": args.get("symbol"), "period": args.get("period") or "day", "count": max(rows, 10),
               "adjust": args.get("adjust") or "qfq",
               "indicators": [{"uid": f"i{k}", **x} for k, x in enumerate(inds) if isinstance(x, dict)]}
        b, df, entries = series.frame_for(req, store)
        from_ = max(0, len(df) - rows)
        out = {"symbol": b.sym.canonical, "name": b.name, "period": b.period, "adjust": b.adjust,
               "dates": bars_mod.frame_dates(df.iloc[from_:], b.period),
               "close": series._clean(df["close"].iloc[from_:], 4), "indicators": [],
               "note": "只含已经定下来的 K 线（今天还没收盘定下来的那根不算）。" + (b.note or "")}
        for e in entries:
            res = series.compute_indicator(e, df, from_, {"period": b.period,
                                                          "derivs": derivs_mod.loader(b.sym, b.period, derivs),
                                                          "cn": cnday.loader(b.sym, b.period, b.adjust)})
            if res.get("error"):
                out["indicators"].append({"error": res["error"]})
            elif "outputs" in res:
                out["indicators"].append({"name": res["name"], "params": res["params"],
                                          "lines": {o["label"]: o["values"] for o in res["outputs"]}})
            else:
                out["indicators"].append({"name": res["name"], "profile": res.get("profile")})
        return out

    def t_list_alerts(args: dict):
        status = args.get("status") or None
        items = [_alert_view(a) for a in store.alerts(status)]
        keep = ("id", "symbol", "name", "period", "status", "frequency", "expires_at", "texts", "message", "state")
        return {"alerts": [{k: a.get(k) for k in keep} for a in items][:100],
                "recent_fires": store.alert_log(0, 20), "last_check": engine.last_run,
                "note": "警报只是到了条件就提醒，不会下单。"}

    def t_create_alert(args: dict):
        alert = al.check_alert(args, {f["id"]: f for f in store.formulas()}, trades_ok=recorded.available())
        _check_drawing_refs(store, alert)
        saved = store.add_alert(alert)
        out = {"alert": _alert_view(saved), "note": "已经建好。这只是到了条件就提醒（页面弹出、记日志），不会下单。"}
        warnings = _flow_warnings(alert, recorded)
        if warnings:
            out["warnings"] = warnings
        return out

    def t_drawings(args: dict):
        canonical = bars_mod.resolve(str(args.get("symbol") or "")).canonical
        layers = store.all_drawings(canonical)
        return {"symbol": canonical,
                "layers": {layer: [{"id": d["id"], "kind": d["kind"], "kind_name": KINDS[d["kind"]][0],
                                    "points": d["points"], "text": d.get("text")} for d in items]
                           for layer, items in layers.items()}}

    def t_scan(args: dict):
        return extras.scan(args, watchlist(), store, engine.feed)

    cond_schema = {"type": "object", "description": "{left: 操作数, op, right: 操作数}；操作数如 {kind:'price'}、"
                   "{kind:'value', value:10}、{kind:'indicator', id:'rsi', params:{}, output:'rsi1'}、{kind:'change_pct'}"}
    return [
        {"name": "chart_read_indicators", "title": "读指标的数值",
         "description": "按图表模块的指标库（有哪些、算法和参数见 /api/chart/meta）算一只股票最近几根已经收盘的 K 线上的指标值。"
                        "indicators 例：[{id:'macd'}, {id:'rsi', params:{n1:6}}]。只读行情，不是推荐。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "symbol": {"type": "string"}, "period": {"type": "string", "enum": ["day", "week", "month"]},
             "indicators": {"type": "array", "items": {"type": "object"}, "minItems": 1, "maxItems": TOOL_INDICATORS},
             "rows": {"type": "integer", "minimum": 1, "maximum": TOOL_ROWS},
             "adjust": {"type": "string", "enum": ["qfq", "none"]}}, "required": ["symbol", "indicators"]},
         "handler": t_indicators},
        {"name": "chart_list_alerts", "title": "看价格提醒",
         "description": "列出图表里设的价格提醒（条件、频率、状态）和最近触发的记录。提醒只是到了条件弹出来、记日志，不会下单。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "status": {"type": "string", "enum": ["active", "paused", "triggered", "expired"]}}},
         "handler": t_list_alerts},
        {"name": "chart_create_alert", "title": "设一个价格提醒",
         "description": "给一只股票设提醒：1~5 个条件同时满足时提醒（价格穿过某个价位、涨跌幅、成交量、量比、指标条件）。"
                        "op 可选：" + "、".join(f"{k}（{v}）" for k, v in al.OPS.items()) + "。"
                        "frequency：once / once_per_bar / once_per_bar_close / every。只是提醒，不会下单。",
         "effects": ["write"],
         "input_schema": {"type": "object", "properties": {
             "symbol": {"type": "string"}, "period": {"type": "string"},
             "conditions": {"type": "array", "items": cond_schema, "minItems": 1, "maxItems": al.MAX_CONDITIONS},
             "frequency": {"type": "string", "enum": list(al.FREQUENCIES)},
             "expires_at": {"type": "number", "description": "到期时间（Unix 秒），不填就一直有效"},
             "name": {"type": "string", "maxLength": 40}, "message": {"type": "string", "maxLength": 200}},
             "required": ["symbol", "conditions"]},
         "handler": t_create_alert},
        {"name": "chart_read_drawings", "title": "看图上画的线",
         "description": "一只股票在各个周期的图上画的线（趋势线、水平线、通道、斐波那契回撤、文字等）的位置。只读。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]},
         "handler": t_drawings},
        {"name": "chart_scan", "title": "按条件扫一遍",
         "description": "在一组股票（不给 symbols 就用自选股，最多 30 只）最新一根已经收盘的 K 线上判断 1~5 个条件，"
                        "列出哪些符合条件。符合条件只是说按写明的规则成立，不是推荐，也不预测涨跌。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "symbols": {"type": "array", "items": {"type": "string"}, "maxItems": extras.SCAN_MAX},
             "period": {"type": "string", "enum": ["day", "week", "month"]},
             "conditions": {"type": "array", "items": cond_schema, "minItems": 1, "maxItems": al.MAX_CONDITIONS}},
             "required": ["conditions"]},
         "handler": t_scan},
    ]


def register(deps):
    store = ChartStore(deps.settings.data_dir / "chart.db")
    # 警报、扫描要的分笔：到用的时候经注册表调行情模块的只读工具（注册时 deps.registry 还没填上）
    recorded = of.Recorded(lambda: deps.registry)

    def market_read(name: str, args: dict):
        """资金费率、未平仓合约量、基差（derivs.py）：到用的时候经注册表调行情模块登记的只读工具。"""
        reg = getattr(deps, "registry", None)
        if reg is None:
            raise ToolUnavailable("注册表还没准备好")
        return reg.read(name, args)

    engine = al.AlertEngine(store, publish=deps.events.publish, feed=al.Feed(recorded, derivs=market_read),
                            python=PyBridge(lambda: getattr(deps.app.state, "runtime", None)))
    app = deps.app
    app.state.chart_store = store                 # 测试里拿得到；别的模块不要直接用（走 deps.events）
    app.state.chart_alerts = engine
    deps.scheduler.every(al.CHECK_SECONDS, engine.check, "chart.alerts")

    def formulas_map() -> dict:
        return {f["id"]: f for f in store.formulas()}

    def watchlist() -> list[dict]:
        return deps.store.watchlist() if deps.store is not None else []

    @app.get("/api/chart/meta")
    def chart_meta():
        return meta(recorded.available())

    def runtime():
        return getattr(app.state, "runtime", None)

    def python_gate(request: Request, payload: dict) -> bool:
        """请求里有 Python 指标时，和运行环境自己的接口一个门槛（只认本机、核对来源、带口令，见 docs/tx-runtime-notes.md）。"""
        try:
            entries = series.parse_indicators(payload.get("indicators"), store)
        except ChartError:
            return False
        if not series.has_python(entries):
            return False
        rt = runtime()
        if rt is None:
            raise HTTPException(409, "运行环境模块没起来，跑不了 Python 指标（「模块」里看原因）")
        rt.check(request)
        return True

    def py_run(code: str, df, params: dict):
        rt = runtime()
        if rt is None:
            raise ChartError("运行环境模块没起来，跑不了 Python 指标")
        why = rt.why_not()
        if why:
            raise ChartError(why)
        bars_df = df[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)
        try:
            res = rt.run(code, {"bars": bars_df, "params": dict(params)}, returns=("result", "style", "colors"),
                         timeout=30, label="chart.indicator")
        except rt.Problem as exc:
            raise ChartError(str(exc)) from None
        if not res.ok:
            err = res.error or {}
            text = (err.get("text") or f"Python 指标没跑完（{res.status}）")[:2000]
            if err.get("ename") == "ModuleNotFoundError":                 # docs/tx-runtime-notes.md 9.2
                text += "\n缺的包可以在「运行环境 → 装包」里装，装上以后这里直接 import 得到。"
            raise ChartError(text)
        v = res.values or {}
        return series.python_lines(v.get("result"), v.get("style"), v.get("colors"), len(bars_df))

    @app.post("/api/chart/series")
    def chart_series(request: Request, payload: dict = Body(...)):
        py = py_run if python_gate(request, payload) else None
        return _guard(series.build, payload, store, None, py, market_read)

    # ------------------------------------------------------------ 画线 ----
    @app.get("/api/chart/drawings")
    def drawings(symbol: str = Query(..., max_length=20), layer: str = Query("day", max_length=40)):
        return _guard(store.drawings, symbol, layer)

    @app.get("/api/chart/drawings/all")
    def drawings_all(symbol: str = Query(..., max_length=20)):
        return _guard(lambda: {"symbol": symbol, "layers": store.all_drawings(symbol)})

    @app.post("/api/chart/drawings")
    def drawings_apply(payload: dict = Body(...)):
        return _guard(store.apply, payload.get("symbol"), payload.get("layer"), payload.get("base"),
                      payload.get("ops"))

    @app.post("/api/chart/drawings/undo")
    def drawings_undo(payload: dict = Body(...)):
        return _guard(store.step, payload.get("symbol"), payload.get("layer"), "undo")

    @app.post("/api/chart/drawings/redo")
    def drawings_redo(payload: dict = Body(...)):
        return _guard(store.step, payload.get("symbol"), payload.get("layer"), "redo")

    # ------------------------------------------------------------ 警报 ----
    @app.get("/api/chart/alerts")
    def alerts_list(status: str | None = Query(None, max_length=20)):
        return {"alerts": [_alert_view(a) for a in store.alerts(status)], "last_check": engine.last_run,
                "last_log_id": store.last_log_id(), "check_seconds": al.CHECK_SECONDS, "live": bool(deps.live)}

    def _with_warnings(view: dict, alert: dict) -> dict:
        warnings = _flow_warnings(alert, recorded)
        out = {**view, "warnings": warnings} if warnings else view
        if al.uses_python(alert):                 # 用了 Python 指标、现在跑不了：建好时就说，不等第一次检查
            why = engine.python.why_not(bool(alert.get("remote")))
            if why:
                off = why == al.PY_OFF
                text = f"现在还不会判断：{why.rstrip('。')}。" + ("" if off else "能跑以后，每根 K 线收盘时判断一次。")
                out = {**out, "python_notice": {"text": text, "link": "#/runtime/settings" if off else None}}
        return out

    def alert_gate(request: Request, conditions) -> bool | None:
        """条件里有 Python 指标（方案 8.10）：和运行环境自己的接口一个门槛——只认本机或允许了的设备、核对来源、带口令。
        运行环境关着也能建（建好先不判断，状态里写明），所以不要求开关开着。
        返回这次是不是别的设备发的；没有 Python 指标返回 None（这时 check_alert 也不收 Python 指标）。"""
        if not al.wants_python(conditions):
            return None
        rt = runtime()
        if rt is None:
            raise HTTPException(409, "运行环境模块没起来，用不了 Python 指标（「模块」里看原因）")
        rt.check(request, need_enabled=False)
        return not rt.gate.is_local(request)

    def _checked(payload: dict, remote: bool | None) -> dict:
        alert = al.check_alert(payload, formulas_map(), trades_ok=recorded.available(), python_ok=remote is not None)
        _check_drawing_refs(store, alert)
        if remote:
            alert["remote"] = True                # 别的设备建的：之后照「允许别的设备使用」走
        return alert

    def _create(payload: dict, remote: bool | None = None):
        alert = _checked(payload, remote)
        return _with_warnings(_alert_view(store.add_alert(alert)), alert)

    @app.post("/api/chart/alerts")
    def alerts_create(request: Request, payload: dict = Body(...)):
        return _guard(_create, payload, alert_gate(request, payload.get("conditions")))

    def _update(aid: str, payload: dict, remote: bool | None = None):
        if store.alert(aid) is None:
            raise ChartError("这个警报不在了")
        alert = _checked(payload, remote)
        engine.reset(aid)
        return _with_warnings(_alert_view(store.update_alert(aid, alert, status="active", state={})), alert)

    @app.put("/api/chart/alerts/{aid}")
    def alerts_update(aid: str, request: Request, payload: dict = Body(...)):
        return _guard(_update, aid[:40], payload, alert_gate(request, payload.get("conditions")))

    @app.delete("/api/chart/alerts/{aid}")
    def alerts_delete(aid: str):
        engine.reset(aid[:40])
        return {"deleted": store.delete_alert(aid[:40])}

    def _set_status(aid: str, status: str):
        if store.alert(aid) is None:
            raise ChartError("这个警报不在了")
        engine.reset(aid)
        return _alert_view(store.update_alert(aid, status=status, state={} if status == "active" else None))

    @app.post("/api/chart/alerts/{aid}/pause")
    def alerts_pause(aid: str):
        return _guard(_set_status, aid[:40], "paused")

    @app.post("/api/chart/alerts/{aid}/resume")
    def alerts_resume(aid: str, request: Request):
        a = store.alert(aid[:40])
        if a is not None:                         # 重新开始跑 Python 指标：一样要过门槛
            alert_gate(request, a.get("conditions"))
        return _guard(_set_status, aid[:40], "active")

    @app.get("/api/chart/alerts/log")
    def alerts_log(after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                   alert_id: str | None = Query(None, max_length=40)):
        return {"items": store.alert_log(after, limit, alert_id), "last_id": store.last_log_id()}

    @app.post("/api/chart/alerts/check")
    def alerts_check():
        fired = engine.check()
        return {"fired": fired, "last_check": engine.last_run}

    # ------------------------------------------------------------ 模板、公式、笔记、布局 ----
    @app.get("/api/chart/templates")
    def templates():
        return {"items": store.templates()}

    @app.post("/api/chart/templates")
    def templates_save(payload: dict = Body(...)):
        return _guard(lambda: store.save_template(payload.get("name"), _check_template(store, payload.get("payload")),
                                                  payload.get("id")))

    @app.delete("/api/chart/templates/{tid}")
    def templates_delete(tid: str):
        return {"deleted": store.delete_template(tid[:40])}

    @app.get("/api/chart/formulas")
    def formulas():
        return {"items": store.formulas(), "doc": fm.DOC}

    @app.post("/api/chart/formulas")
    def formulas_save(payload: dict = Body(...)):
        return _guard(lambda: store.save_formula(payload.get("name"), _check_formula(payload), payload.get("id")))

    @app.post("/api/chart/formulas/check")
    def formulas_check(payload: dict = Body(...)):
        return _guard(_check_formula, payload)

    @app.delete("/api/chart/formulas/{fid}")
    def formulas_delete(fid: str):
        return {"deleted": store.delete_formula(fid[:40])}

    @app.get("/api/chart/notes")
    def notes(symbol: str = Query(..., max_length=20)):
        return _guard(lambda: {"items": store.notes(symbol)})

    @app.post("/api/chart/notes")
    def notes_save(payload: dict = Body(...)):
        return _guard(store.save_note, payload.get("symbol"), payload.get("t"), payload.get("text"), payload.get("id"))

    @app.delete("/api/chart/notes/{nid}")
    def notes_delete(nid: str):
        return {"deleted": store.delete_note(nid[:40])}

    @app.get("/api/chart/layout")
    def layout():
        return {"layout": store.get_kv(LAYOUT_KEY)}

    @app.put("/api/chart/layout")
    def layout_save(payload: dict = Body(...)):
        _guard(store.set_kv, LAYOUT_KEY, payload)
        return {"saved": True}

    # ------------------------------------------------------------ 对比、导出、标记、扫描、盘口 ----
    @app.post("/api/chart/compare")
    def compare(payload: dict = Body(...)):
        return _guard(extras.compare, payload)

    def parquet_writer(request: Request):
        """写 Parquet：本机的 Python 有 pyarrow 就在这里写；没有就借运行环境的工作进程（用户在「运行环境 → 装包」里装的
        pyarrow 只在那里 import 得到），和运行环境自己的接口一个门槛（只认本机或允许了的设备、核对来源、带口令）；
        都不行时说清去哪装（ParquetMissing，页面给一步过去的按钮）。"""
        def write(columns: dict, meta: dict) -> bytes:
            got = extras.parquet_local(columns, meta)
            if got is not None:
                return got
            rt = runtime()
            if rt is None:
                raise extras.ParquetMissing("本机的 Python 里没有 pyarrow，运行环境模块也没起来，导不了 Parquet。"
                                            "可以先导出 CSV。")
            why = rt.why_not()
            if why and not rt.enabled:
                raise extras.ParquetMissing("本机的 Python 里没有 pyarrow，要借运行环境转，运行环境还没打开。在「运行环境 → 设置」"
                                            "里打开运行 Python，再在「装包」里装上 pyarrow，就能导出 Parquet。", "#/runtime/settings")
            if why:
                raise extras.ParquetMissing(f"本机的 Python 里没有 pyarrow，要借运行环境转，可现在跑不了：{why.rstrip('。')}。"
                                            "可以先导出 CSV。")
            rt.check(request)
            try:
                res = rt.run(extras.PARQUET_CODE, {"columns": columns, "meta": meta}, returns=("data",), timeout=60,
                             label="chart.export")
            except rt.Problem as exc:
                raise ChartError(str(exc)) from None
            if not res.ok:
                err = res.error or {}
                if err.get("ename") in ("ModuleNotFoundError", "ImportError"):
                    if getattr(sys, "frozen", False):
                        raise extras.ParquetMissing("运行环境里没有 pyarrow，安装包版装不了包（没有 pip）。可以先导出 CSV，"
                                                    "或者从源码运行时在「运行环境 → 装包」里装 pyarrow。")
                    raise extras.ParquetMissing("还没装 pyarrow：在「运行环境 → 装包」里装上 pyarrow 以后就能导出 Parquet"
                                                "（导出 CSV、JSON 不用装）。", "#/runtime/packages")
                raise ChartError(f"转成 Parquet 没成功：{(err.get('text') or res.status)[:300]}")
            data = res.values.get("data")
            if not isinstance(data, (bytes, bytearray)):
                raise ChartError("转成 Parquet 没成功：运行环境没有给回文件")
            return bytes(data)
        return write

    @app.post("/api/chart/export")
    def export(request: Request, payload: dict = Body(...), format: str = Query("csv", max_length=8)):  # noqa: A002
        py = py_run if python_gate(request, payload) else None
        writer = parquet_writer(request) if format == "parquet" else None
        got = _guard(extras.export, payload, format, store, None, py, writer, market_read)
        if isinstance(got, Response):
            return got
        name, body, media = got
        return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/chart/markers")
    def markers(symbol: str = Query(..., max_length=20), period: str = Query("day", max_length=10),
                kinds: str = Query("dividend,note", max_length=80), strategy: str | None = Query(None, max_length=30),
                params: str | None = Query(None, max_length=2000), count: int | None = Query(None, ge=10, le=4000),
                adjust: str = Query("qfq", max_length=4), until: str | None = Query(None, max_length=16)):
        try:
            p = json.loads(params) if params else None
        except ValueError:
            raise HTTPException(400, "params 要是 JSON") from None
        if p is not None and not isinstance(p, dict):
            raise HTTPException(400, "params 要是一个对象")
        return _guard(extras.markers, symbol, period, kinds.split(","), store, strategy, p, count, adjust, until)

    @app.post("/api/chart/scan")
    def scan(request: Request, payload: dict = Body(...)):
        py = None
        if al.wants_python(payload.get("conditions")):        # 马上要跑：开关要开着
            rt = runtime()
            if rt is None:
                raise HTTPException(409, "运行环境模块没起来，用不了 Python 指标（「模块」里看原因）")
            rt.check(request)
            why = rt.why_not()
            if why:
                raise HTTPException(409, why)
            py = engine.python.run
        return _guard(extras.scan, payload, watchlist(), store, engine.feed, None, py)

    @app.get("/api/chart/orderbook")
    def orderbook(symbol: str = Query(..., max_length=20)):
        return _guard(extras.orderbook, symbol)

    @app.get("/api/chart/minute-distribution")
    def minute_distribution(symbol: str = Query(..., max_length=20)):
        return _guard(extras.minute_distribution, symbol)

    @app.post("/api/chart/profile")
    def profile(payload: dict = Body(...)):
        return _guard(extras.profile, payload)

    # ------------------------------------------------------------ 订单流：热力图、盘口梯 ----
    @app.get("/api/chart/heatmap")
    def heatmap(symbol: str = Query(..., max_length=20), period: str = Query("day", max_length=10),
                count: int | None = Query(None, ge=10, le=4000), sample: bool = Query(False),
                until: str | None = Query(None, max_length=16)):
        def work():
            b = bars_mod.load(symbol, period, count, "qfq", until=until, with_name=False)
            view = b.shown.reset_index(drop=True)
            return {"symbol": b.sym.canonical, "period": period, "keys": bars_mod.frame_dates(view, period),
                    "t": bars_mod.chart_times(view, period), **of.heatmap(b.sym, period, view, sample)}
        return _guard(work)

    @app.get("/api/chart/dom")
    def dom(symbol: str = Query(..., max_length=20)):
        def work():
            book = extras.orderbook(symbol)
            if not book.get("levels"):
                return {**book, "rows": [], "max": 0}
            return {**book, **of.ladder(book)}
        return _guard(work)

    return {"features": ["chart"], "tools": _tools(store, engine, watchlist, recorded, market_read), "close": store.close}
