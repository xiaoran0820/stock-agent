"""FastAPI 应用：行情/新闻/回测接口、对话接口（SSE 推送）、静态前端。"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import VERSION as PYDANTIC_VERSION
from pydantic import BaseModel, Field

from .. import __version__
from .. import indicators as ind
from .. import screen as screen_mod
from ..aiprofile import MAX_KEY, MAX_MODEL, MAX_URL, ProfileError, ProfileStore, build_profile, presets_public
from .. import program
from ..backtest import rl
from .quant import records, runner
from .quant import signals as signals_mod
from .quant.expr import DOC as EXPR_DOC
from .quant.strategies import list_strategies
from ..brain import Brain, agent_status, create_brain
from ..brain.wire import WireError, check_connection, list_models
from ..chat import ChatError, ChatService
from ..config import WEB_DIR, Settings, get_settings
from ..data import service as ds
from ..data.http import DataError
from ..markets import MARKET_NAMES, MARKET_TZ, SymbolError
from ..store import Store
from ..tools import ToolContext
from . import registry
from .auth import COOKIE, MAX_AGE, Auth

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self' data:; object-src 'none'; base-uri 'self'; "
       "form-action 'self'; frame-ancestors 'none'")


# iPhone 版用纯 Python 的 pydantic 1（pydantic 2 的核心是 Rust 写的，没有 iOS 版的安装包），这里兼容两个版本
PYDANTIC_V1 = PYDANTIC_VERSION.startswith("1.")


def list_field(limit: int):
    """列表的长度上限：pydantic 2 叫 max_length，pydantic 1 叫 max_items。"""
    return Field(max_items=limit) if PYDANTIC_V1 else Field(max_length=limit)


def opt_list_field(limit: int):
    """可以不填的列表，带长度上限（只防过大的请求；具体的条数限制和提示在各自的模块里）。"""
    return Field(default=None, max_items=limit) if PYDANTIC_V1 else Field(default=None, max_length=limit)


def dump(model: BaseModel, **options) -> dict:
    return model.dict(**options) if PYDANTIC_V1 else model.model_dump(**options)


def field_names(cls: type[BaseModel]):
    return cls.__fields__.keys() if PYDANTIC_V1 else cls.model_fields.keys()


class LoginBody(BaseModel):
    password: str = Field(max_length=200)


class WatchBody(BaseModel):
    symbol: str = Field(max_length=40)


class MessageBody(BaseModel):
    text: str = Field(max_length=8000)


class AiEndpointBody(BaseModel):
    provider: str = Field(max_length=40)
    base_url: str = Field(default="", max_length=MAX_URL)
    api_key: str = Field(default="", max_length=MAX_KEY)      # 留空 = 沿用已保存的密钥（仅限接口地址没换）
    format: str = Field(default="", max_length=20)            # 只对"其他服务"有意义：openai / anthropic


class AiBody(AiEndpointBody):
    model: str = Field(max_length=MAX_MODEL)


class BacktestBody(BaseModel):
    symbol: str = Field(max_length=40)
    strategy: str = Field(default="ma_cross", max_length=40)
    params: dict = Field(default_factory=dict)
    start: str | None = None
    end: str | None = None
    initial_capital: float | None = None
    execution: str = "next_open"
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    trailing_stop_pct: float | None = None
    slippage_pct: float = 0.05
    commission_rate_pct: float | None = None
    label: str | None = Field(default=None, max_length=40)


class CommonBody(BaseModel):
    start: str | None = None
    end: str | None = None
    initial_capital: float | None = None
    execution: str = "next_open"
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    trailing_stop_pct: float | None = None
    slippage_pct: float = 0.05
    commission_rate_pct: float | None = None

    def common(self) -> dict:
        keys = field_names(CommonBody)
        return {k: v for k, v in dump(self).items() if k in keys and v is not None}


class CompareBody(CommonBody):
    symbols: list[str] = list_field(6)
    variants: list[dict] = list_field(12)


class RLBody(BaseModel):
    symbol: str = Field(max_length=40)
    preset: str = Field(default=rl.DEFAULT_PRESET, max_length=20)
    reward: dict | None = None            # preset="custom" 时的旋钮，逐个在 rl.custom_preset 里校验
    start: str | None = None
    end: str | None = None
    train_ratio: float = 0.7
    episodes: int = 150
    monkeys: int = 5
    seed: int = 7
    initial_capital: float | None = None
    execution: str = "next_open"
    slippage_pct: float = 0.05
    commission_rate_pct: float | None = None


class ScreenBody(BaseModel):
    universe: str = Field(max_length=20)
    preset: str | None = Field(default=None, max_length=30)
    params: dict | None = None
    conditions: list[dict] | None = opt_list_field(30)
    tech: str | None = Field(default=None, max_length=600)
    sort: dict | None = None
    limit: int = screen_mod.DEFAULT_LIMIT
    exclude: list[str] | None = opt_list_field(10)
    save: bool = True


class OptimizeBody(CommonBody):
    symbol: str = Field(max_length=40)
    strategy: str = Field(max_length=40)
    grid: dict[str, list]
    fixed_params: dict | None = None
    objective: str = "sharpe"
    train_ratio: float = 0.7
    top_n: int = 5


FEATURES = ["screen", "signals"]


def create_app(settings: Settings | None = None, brain: Brain | None = None, warm: bool = False) -> FastAPI:
    settings = settings or get_settings()
    store = Store(settings.db_path)
    ctx = ToolContext(store)
    profiles = ProfileStore(settings.data_dir)
    brain = brain or create_brain(settings, ctx, profiles)
    chat = ChatService(store, brain)
    auth = Auth(settings, store)

    app = FastAPI(title="StockAgent", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.chat, app.state.settings, app.state.profiles = store, chat, settings, profiles
    program.warm()          # 记下这一份正在跑的程序（启动以后再改文件，要重启才生效；stockagent/program.py）
    if warm:
        ds.warm_up([w["symbol"] for w in store.watchlist()])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        denied = auth.check(request)
        if denied:
            response = JSONResponse({"error": denied[1]}, status_code=denied[0])
        else:
            response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        path = request.url.path
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        elif not path.startswith("/third_party/"):
            response.headers["Cache-Control"] = "no-cache"      # 前端文件每次校验，更新后立即生效
        return response

    @app.exception_handler(DataError)
    async def _data_error(request: Request, exc: DataError):
        return JSONResponse({"error": str(exc)}, status_code=502)

    @app.exception_handler(SymbolError)
    async def _symbol_error(request: Request, exc: SymbolError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(runner.BacktestError)
    async def _backtest_error(request: Request, exc: runner.BacktestError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(screen_mod.ScreenError)
    async def _screen_error(request: Request, exc: screen_mod.ScreenError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(signals_mod.SignalError)
    async def _signal_error(request: Request, exc: signals_mod.SignalError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(ChatError)
    async def _chat_error(request: Request, exc: ChatError):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        fields = "、".join(sorted({str(e["loc"][-1]) for e in exc.errors() if e.get("loc")}))
        return JSONResponse({"error": f"请求参数不正确：{fields}" if fields else "请求参数不正确"}, status_code=422)

    # ---------------------------------------------------------- 状态/登录 ----
    @app.get("/api/status")
    def status(request: Request):
        authed = auth.is_authenticated(request)
        out = {"version": __version__, "auth_required": auth.required, "authenticated": authed}
        if authed:
            out["agent"] = agent_status(settings, profiles)
            out["session_budget_usd"] = settings.session_budget_usd
            # 页面据此决定显示哪些新功能（iPhone 版搬完之前没有）；后面几项是各模块自己报的（server/registry.py）
            out["features"] = FEATURES + [f for f in modules.features() if f not in FEATURES]
        return out

    @app.post("/api/login")
    def login(request: Request, body: LoginBody):
        ok, message, token = auth.login(request, body.password)
        if not ok:
            return JSONResponse({"error": message}, status_code=401)
        response = JSONResponse({"ok": True})
        if token:
            response.set_cookie(COOKIE, token, max_age=MAX_AGE, httponly=True, samesite="lax",
                                secure=request.url.scheme == "https", path="/")
        return response

    @app.post("/api/logout")
    def logout():
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    # ------------------------------------------------------------ AI 接口 ----
    def _ai_view() -> dict:
        profile = profiles.get()
        return {"profile": profile.public() if profile else None, "presets": presets_public(),
                "agent": agent_status(settings, profiles)}

    @app.get("/api/ai")
    def ai_view():
        return _ai_view()

    @app.put("/api/ai")
    def ai_save(body: AiBody):
        """先用填的内容实际连一次，连通了才保存；连不通时原来的设置不动。"""
        try:
            profile = build_profile(body.provider, body.base_url, body.model, body.api_key, profiles.get(),
                                    body.format)
        except ProfileError as exc:
            raise HTTPException(400, str(exc)) from None
        try:
            check_connection(profile)
        except WireError as exc:
            raise HTTPException(502, f"没有连上，设置没有保存。{exc}") from None
        profiles.save(profile)
        return _ai_view()

    @app.delete("/api/ai")
    def ai_clear():
        profiles.clear()
        return _ai_view()

    @app.post("/api/ai/models")
    def ai_models(body: AiEndpointBody):
        """照表单里现填的内容（不必先保存）去问服务商有哪些模型。只读，不保存任何东西。"""
        try:
            probe = build_profile(body.provider, body.base_url, "", body.api_key, profiles.get(), body.format,
                                  need_model=False)
        except ProfileError as exc:
            raise HTTPException(400, str(exc)) from None
        try:
            found = list_models(probe)
        except WireError as exc:
            raise HTTPException(502, f"没有读到模型列表。{exc}") from None
        return {"models": found.ids, "note": found.note}

    # -------------------------------------------------------------- 行情 ----
    @app.get("/api/overview")
    def overview():
        return ds.get_overview()

    @app.get("/api/search")
    def search(q: str = Query(max_length=40), limit: int = Query(8, ge=1, le=12)):
        results = ds.search(q, limit)
        return {"results": [{**r, "market_name": MARKET_NAMES[r["market"]]} for r in results]}

    @app.get("/api/quotes")
    def quotes(symbols: str = Query(max_length=600)):
        items = [s for s in symbols.split(",") if s.strip()][:40]
        return {"quotes": ds.get_quotes(items) if items else []}

    @app.get("/api/history")
    def history(symbol: str = Query(max_length=40), period: str = "day", count: int = Query(250, ge=20, le=2000)):
        if period not in ("day", "week", "month"):
            raise HTTPException(400, "period 只能是 day / week / month")
        sym = ds.resolve(symbol)
        today = datetime.now(MARKET_TZ[sym.market]).date()
        span = {"day": 1.6, "week": 7.5, "month": 31}[period]
        start = today - timedelta(days=int(count * span) + 20)
        hist = ds.get_history(sym, start)
        df = ds.resample(hist.df, period).tail(count)
        bars = [[d.strftime("%Y-%m-%d"), round(o, 4), round(h, 4), round(l, 4), round(c, 4), int(v)]
                for d, o, h, l, c, v in zip(df["date"], df["open"], df["high"], df["low"], df["close"], df["volume"])]
        try:
            name = ds.get_quote(sym).get("name") or sym.canonical
        except DataError:
            name = sym.canonical
        return {"symbol": sym.canonical, "name": name, "market": sym.market, "kind": sym.kind, "period": period,
                "quality": hist.quality, "note": hist.note, "bars": bars,
                "events": [e for e in hist.events if bars and e["date"] >= bars[0][0]]}

    @app.get("/api/minute")
    def minute(symbol: str = Query(max_length=40)):
        return ds.get_minute(symbol)

    @app.get("/api/indicators")
    def indicators(symbol: str = Query(max_length=40)):
        sym = ds.resolve(symbol)
        today = datetime.now(MARKET_TZ[sym.market]).date()
        hist = ds.get_history(sym, today - timedelta(days=420), warmup_days=260)
        if len(hist.df) < 30:
            raise HTTPException(400, "历史数据不足，无法计算指标")
        return {"symbol": sym.canonical, "as_of": hist.df["date"].iloc[-1].strftime("%Y-%m-%d"),
                **ind.snapshot(hist.df)}

    # -------------------------------------------------------------- 新闻 ----
    @app.get("/api/news/stock")
    def news_stock(symbol: str = Query(max_length=40), limit: int = Query(20, ge=1, le=50)):
        return ds.get_stock_news(symbol, limit)

    @app.get("/api/news/market")
    def news_market(limit: int = Query(40, ge=1, le=100), keyword: str | None = Query(None, max_length=40),
                    important: bool = False):
        return ds.get_market_news(limit, keyword, important)

    @app.get("/api/announcements")
    def announcements(symbol: str = Query(max_length=40), limit: int = Query(15, ge=1, le=50)):
        return ds.get_announcements(symbol, limit)

    # ------------------------------------------------------------ 自选股 ----
    def _watchlist():
        items = store.watchlist()
        quotes_ = {q["symbol"]: q for q in ds.get_quotes([i["symbol"] for i in items])} if items else {}
        return {"items": [{**i, "quote": quotes_.get(i["symbol"])} for i in items]}

    @app.get("/api/watchlist")
    def watchlist():
        return _watchlist()

    @app.post("/api/watchlist")
    def watchlist_add(body: WatchBody):
        sym = ds.resolve(body.symbol)
        q = ds.get_quote(sym)
        store.watchlist_add(sym.canonical, q["name"], sym.market, sym.kind)
        return _watchlist()

    @app.delete("/api/watchlist/{symbol}")
    def watchlist_remove(symbol: str):
        store.watchlist_remove(ds.resolve(symbol[:40]).canonical)
        return _watchlist()

    # -------------------------------------------------------------- 回测 ----
    @app.get("/api/strategies")
    def strategies():
        return {"strategies": list_strategies(), "expression_help": EXPR_DOC, "rl_presets": rl.presets_public(),
                "rl_custom": rl.custom_public()}

    # 四种结果都先记"试过几组"、补上程序版本和行情摘要（records.attach），再存成可以再打开的记录
    @app.post("/api/backtest")
    def backtest(body: BacktestBody):
        result = records.attach(runner.run_backtest(runner.BacktestSpec(**dump(body, exclude_none=True))), store)
        aid = store.save_artifact("backtest", f"{result['name']} {result['label']}", result)
        return {"id": aid, **result}

    @app.post("/api/backtest/compare")
    def backtest_compare(body: CompareBody):
        result = records.attach(runner.compare(body.symbols, body.variants, body.common()), store)
        names = "、".join(dict.fromkeys(r["name"] for r in result["rows"]))
        aid = store.save_artifact("compare", f"{names} 策略对比"[:80], result)
        return {"id": aid, **result}

    @app.post("/api/backtest/optimize")
    def backtest_optimize(body: OptimizeBody):
        result = records.attach(runner.optimize(body.symbol, body.strategy, body.grid, body.fixed_params, body.objective,
                                                body.train_ratio, max(1, min(body.top_n, 10)), body.common()), store)
        aid = store.save_artifact("optimize", f"{result['name']} 参数寻优", result)
        return {"id": aid, **result}

    @app.post("/api/backtest/rl")
    def backtest_rl(body: RLBody):
        """强化学习实验：训练几秒到十几秒，结果和其它回测一样存成可以再打开的记录。"""
        result = records.attach(rl.run(rl.RLSpec(**dump(body, exclude_none=True))), store)
        aid = store.save_artifact("rl", f"{result['name']} {result['label']}", result)
        return {"id": aid, **result}

    # -------------------------------------------------------------- 选股 ----
    @app.get("/api/screen/meta")
    def screen_meta():
        return screen_mod.meta()

    @app.post("/api/screen")
    def screen_run(body: ScreenBody):
        req = screen_mod.ScreenRequest(**{k: v for k, v in dump(body).items() if k != "save"})
        result = screen_mod.run(req, store.watchlist())
        if body.save and result["items"]:           # 一只都没选出来的不存：没有可以跟踪的
            result["id"] = store.save_screen_run(result, screen_mod.record_key(result))   # 同一天同样的选股只留一条
        return result

    @app.get("/api/screen/runs")
    def screen_runs(limit: int = Query(50, ge=1, le=200)):
        return {"items": store.list_screen_runs(limit)}

    def _screen_run(rid: str) -> dict:
        record = store.get_screen_run(rid[:40])
        if record is None:
            raise HTTPException(404, "没有这条选股记录（可能已经删了）")
        return record

    @app.get("/api/screen/runs/{rid}")
    def screen_run_get(rid: str):
        return _screen_run(rid)

    @app.get("/api/screen/runs/{rid}/track")
    def screen_run_track(rid: str):
        return screen_mod.track(_screen_run(rid))

    @app.delete("/api/screen/runs/{rid}")
    def screen_run_delete(rid: str):
        if not store.delete_screen_run(rid[:40]):
            raise HTTPException(404, "没有这条选股记录（可能已经删了）")
        return {"ok": True}

    # ---------------------------------------------------------- 策略信号 ----
    @app.get("/api/signals")
    def signals(symbol: str = Query(..., min_length=1, max_length=40),
                strategy: str | None = Query(None, max_length=40),
                params: str | None = Query(None, max_length=signals_mod.MAX_PARAMS_LEN)):
        return signals_mod.for_symbol(symbol, strategy, signals_mod.parse_params(params))

    @app.get("/api/signals/watchlist")
    def signals_watchlist(strategy: str = Query(..., min_length=1, max_length=40),
                          params: str | None = Query(None, max_length=signals_mod.MAX_PARAMS_LEN)):
        return signals_mod.for_watchlist(store.watchlist(), strategy, signals_mod.parse_params(params))

    @app.get("/api/artifacts")
    def artifacts(kind: str | None = Query(None, max_length=20), limit: int = Query(30, ge=1, le=100)):
        return {"items": store.list_artifacts(kind, limit)}

    @app.get("/api/artifacts/{aid}")
    def artifact(aid: str):
        item = store.get_artifact(aid[:40])
        if item is None:
            raise HTTPException(404, "结果不存在或已被清理")
        payload = item["payload"]
        if item["kind"] in records.KINDS and not isinstance(payload.get("provenance"), dict):
            payload = {**payload, "provenance": records.missing()}      # 加上这一段以前存的：页面上写"没有记录"
        # 结果本身也有 kind（标的类型）等字段，这里的元信息用不会冲突的名字
        return {**payload, "id": item["id"], "artifact_kind": item["kind"],
                "artifact_title": item["title"], "created_at": item["created_at"]}

    # -------------------------------------------------------------- 对话 ----
    @app.get("/api/conversations")
    def conversations():
        return {"items": store.list_conversations()}

    @app.post("/api/conversations")
    def conversation_create():
        conv = store.create_conversation()
        return {k: conv[k] for k in ("id", "title", "created_at", "updated_at")}

    @app.get("/api/conversations/{cid}")
    def conversation_view(cid: str):
        return chat.view(cid[:40])

    @app.delete("/api/conversations/{cid}")
    def conversation_delete(cid: str):
        chat.delete(cid[:40])
        return {"ok": True}

    @app.post("/api/conversations/{cid}/messages")
    def conversation_send(cid: str, body: MessageBody):
        return chat.send(cid[:40], body.text)

    @app.post("/api/conversations/{cid}/stop")
    def conversation_stop(cid: str):
        return {"stopped": chat.stop(cid[:40])}

    @app.get("/api/conversations/{cid}/events")
    async def conversation_events(cid: str, after: int = Query(0, ge=0)):
        if store.get_conversation(cid[:40]) is None:
            raise HTTPException(404, "对话不存在")
        return StreamingResponse(chat.stream(cid[:40], after), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # 各功能模块在自己的包里挂路由（server/<模块>/api.py），要赶在下面这条兜底路由之前装上
    modules = registry.register_all(registry.Deps(app=app, settings=settings, store=store, ctx=ctx, profiles=profiles,
                                                  brain=brain, chat=chat, live=warm))
    app.state.modules = modules

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    def api_not_found(rest: str):
        raise HTTPException(404, "接口不存在")

    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
    return app
