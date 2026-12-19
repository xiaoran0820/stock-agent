"""`POST /mcp`：给外部 AI（Claude Code、Claude Desktop 等）用的 MCP 接口（终端版方案 5.8）。

只做 MCP 的 Streamable HTTP 传输里最小的一块，不依赖新的包：每次 POST 一条 JSON-RPC 2.0 消息，回一个 JSON；
不开 SSE 流（GET 回 405），不发会话号（无状态）。方法只有四个：initialize、ping、tools/list、tools/call。
通知（没有 id 的消息）和客户端发来的回复回 202、不带内容；批量（数组）不支持。

门槛（DNS 重绑定、跨站网页、局域网里别人）：
- 服务没设口令：只认本机发来的、Host 是本机地址的请求（和 /api 的规矩一样，`server/auth.py`）。
- 服务设了口令（STOCKAGENT_PASSWORD）：要 `Authorization: Bearer <口令>`，不认网址里的口令；
  同一个来源连续错 10 次锁 60 秒。
- 带了 Origin 的（浏览器发的）必须和 Host 同源，否则 403：别的网页不能借用户的浏览器调。
- Content-Type 必须是 application/json（浏览器的"简单请求"发不了这种，跨站网页绕不过预检）。
- 请求体最多 1 MB。

工具（方案 8.7：照 Talyx，外部 AI 和助手走同一套批准）：
- 只读的（标签正好是 ["read"]）直接能调；工具拿到的是只读的库（`catalog.ReadOnlyStore`），回测、选股这类顺手存的结果也不存。
- 带 write / delete / code / external 的如实列出来（`annotations` 和 `_meta` 里写着标签），调用前问批准钩子
  （`set_approver`，助手模块装）；没装钩子、钩子说不行、钩子出错，一律不执行，回一个 isError 的结果说明原因。
  批准了的和助手一样拿真的库。
- 带 funds 的不列（没有工具用它，这个项目没有任何交易能力）。
回答（紧凑 JSON）超过 20,000 字符就报错，不截断。每次 tools/call 记一条调用记录（没批准的也记）。
"""

from __future__ import annotations

import hmac
import json
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import __version__
from ... import tools as legacy
from ..auth import _is_loopback, _local_address
from . import calls, catalog

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")     # 新的在前
MAX_BODY = 1_000_000
MAX_FAILURES, LOCK_SECONDS = 10, 60.0
SERVER_NAME = "kanpan"

INSTRUCTIONS = (
    "QPan金融终端（A 股、港股、美股的研究工具）的只读工具：行情、K 线、指标、新闻、选股、策略信号、回测、"
    "价格行为分析和量化证据。数据来自公开的行情接口，可能有延迟或缺漏。"
    "这里的结果都是按写明的规则对历史数据的统计，不是投资建议，也不是推荐；策略是纪律，不是预测："
    "这个项目自己的研究里（35 种强化学习练法、38 个找规律的检验、三个自有买卖策略），没有一种办法稳定跑赢买入持有。"
    "每个回答最多 20000 字符，超了会报错，请缩小范围或分几次取。"
    "只读的工具直接调用；会改数据、删数据、跑代码、往外发送的工具，要用户在 QPan金融终端里批准，没批准不会执行。"
    "没有任何下单、交易的工具。"
)

# JSON-RPC 的错误码
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603


def _rpc_error(mid: Any, code: int, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}, status_code=status)


def _rpc_result(mid: Any, result: dict) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": mid, "result": result})


class _Failures:
    """Bearer 口令连续输错的计数（按来源地址）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, tuple[int, float]] = {}

    def locked(self, ip: str, now: float) -> float:
        with self._lock:
            count, until = self._items.get(ip, (0, 0.0))
            return until - now if until > now else 0.0

    def fail(self, ip: str, now: float) -> None:
        with self._lock:
            count, _ = self._items.get(ip, (0, 0.0))
            count += 1
            self._items[ip] = (0, now + LOCK_SECONDS) if count >= MAX_FAILURES else (count, 0.0)
            if len(self._items) > 5000:
                self._items.clear()

    def ok(self, ip: str) -> None:
        with self._lock:
            self._items.pop(ip, None)


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True                                 # 不是浏览器发的（MCP 客户端不带 Origin）
    parts = urlsplit(origin.strip())
    host = request.headers.get("host", "").strip().lower()
    return parts.scheme in ("http", "https") and bool(parts.netloc) and parts.netloc.lower() == host


def _effects_text(effects: list[str]) -> str:
    return "、".join(catalog.EFFECT_NAMES.get(x, x) for x in effects if x != "read")


def _why_approval(e: catalog.Entry) -> str:
    """要批准的原因，一句话：会改什么；或者是用户从文件装的模块（标签核对不了）。"""
    if not e.read_only:
        return f"会{_effects_text(e.effects)}"
    return "是用户自己装的模块的工具，标签是它自己报的、核对不了"


def tool_view(e: catalog.Entry) -> dict:
    description = e.description
    if not e.external_ok:
        description += f"（{_why_approval(e)}：调用前要用户在 QPan金融终端里批准，没批准不会执行）"
    return {"name": e.name, "title": e.title, "description": description, "inputSchema": e.input_schema,
            "annotations": {"title": e.title, "readOnlyHint": e.external_ok,       # 装上的模块自称只读，这里不替它担保
                            "destructiveHint": "delete" in e.effects, "openWorldHint": True},
            "_meta": {"kanpan/effects": list(e.effects), "kanpan/builtin": e.builtin}}


# ---- 批准（助手模块装钩子；没装就一律不批）------------------------------------------------

_approver: Callable[[dict], Any] | None = None


def set_approver(fn: Callable[[dict], Any] | None) -> None:
    """装批准钩子：fn(request) -> {"allowed": bool, "reason": str}（也可以直接回 bool）。
    request 有 tool、title、effects、args、origin（"external"）、client、source（shared / module:<id>）、builtin
    （用户从文件装的模块是 False：标签核对不了，自称只读的也走到这里）。钩子可以等人点（在线程池里跑，不卡别的请求）。"""
    global _approver
    _approver = fn


def current_approver() -> Callable[[dict], Any] | None:
    return _approver


SHOWN_CODE = "_shown_code"       # 批准卡片上给人看过的代码，执行时交给工具的参数名（和助手模块、运行环境约定的同一个）


def ask_approval(entry: catalog.Entry, args: dict, client: str) -> tuple[bool, str, str | None]:
    """问助手模块要不要执行这一次。返回（批准了没有、原因、给人看过的代码）。
    给人看过的代码：批准了、而且代码不在参数里（靠 code_for 现取的，比如笔记本的一格）时，助手模块的回答里带 shown_code，
    就是批准卡片上的那份；执行时放进参数的 _shown_code，那一格在给人看过以后又被改了工具就不跑（tx-agent-notes 2.1）。"""
    fn = _approver
    if fn is None:
        return False, "QPan金融终端这边还没有接上批准", None
    try:
        got = fn({"tool": entry.name, "title": entry.title, "effects": list(entry.effects), "args": args,
                  "origin": "external", "client": client, "source": entry.source, "builtin": entry.builtin})
    except Exception as exc:  # noqa: BLE001 - 批准出错按没批准算
        return False, f"批准出错（{type(exc).__name__}）", None
    if isinstance(got, bool):
        return got, "" if got else "用户没有批准", None
    if isinstance(got, dict):
        allowed = got.get("allowed") is True
        shown = got.get("shown_code") if allowed and isinstance(got.get("shown_code"), str) else None
        return allowed, str(got.get("reason") or ("" if allowed else "用户没有批准"))[:200], shown
    return False, "批准的回答看不懂", None


class McpEndpoint:
    def __init__(self, deps: Any) -> None:
        self.deps = deps
        self.failures = _Failures()

    # ---------------------------------------------------------------- 门槛 ----
    def gate(self, request: Request) -> Response | None:
        settings = self.deps.settings
        password = getattr(settings, "app_password", "") or ""
        if password:
            ip = request.client.host if request.client else "?"
            now = time.time()
            wait = self.failures.locked(ip, now)
            if wait:
                return JSONResponse({"error": f"口令错的次数太多，请 {int(wait) + 1} 秒后再试"}, status_code=429)
            auth = request.headers.get("authorization", "")
            scheme, _, token = auth.partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(token.strip().encode(), password.encode()):
                self.failures.fail(ip, now)
                return JSONResponse({"error": "要带 Authorization: Bearer <访问口令>"}, status_code=401,
                                    headers={"WWW-Authenticate": 'Bearer realm="kanpan"'})
            self.failures.ok(ip)
        else:
            if not _is_loopback(request):
                return JSONResponse({"error": "没设访问口令时只允许本机访问"}, status_code=403)
            if not _local_address(request):
                return JSONResponse({"error": "没设访问口令时，只能用 localhost 或 127.0.0.1 这样的本机地址访问"},
                                    status_code=403)
        if not _same_origin(request):
            return JSONResponse({"error": "不接受别的网页发来的请求"}, status_code=403)
        return None

    # ---------------------------------------------------------------- 处理 ----
    async def handle(self, request: Request) -> Response:
        denied = self.gate(request)
        if denied is not None:
            return denied
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return JSONResponse({"error": "Content-Type 要是 application/json"}, status_code=415)
        body = await request.body()
        if len(body) > MAX_BODY:
            return JSONResponse({"error": "请求太大"}, status_code=413)
        try:
            msg = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return _rpc_error(None, PARSE_ERROR, "JSON 解析失败", status=400)
        if isinstance(msg, list):
            return _rpc_error(None, INVALID_REQUEST, "不支持批量请求，请一条一条发", status=400)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _rpc_error(None, INVALID_REQUEST, "不是 JSON-RPC 2.0 消息", status=400)
        if "method" not in msg:
            return Response(status_code=202)        # 客户端发来的回复：这里从不向客户端发请求，收下即可
        mid = msg.get("id")
        if "id" not in msg:
            return Response(status_code=202)        # 通知（notifications/initialized 之类）
        if isinstance(mid, bool) or not isinstance(mid, (str, int)):
            return _rpc_error(None, INVALID_REQUEST, "id 要是字符串或整数", status=400)
        method = msg.get("method")
        if not isinstance(method, str):
            return _rpc_error(mid, INVALID_REQUEST, "method 要是字符串", status=400)
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return _rpc_error(mid, INVALID_PARAMS, "params 要是对象")
        version = request.headers.get("mcp-protocol-version")
        if method != "initialize" and version and version not in PROTOCOL_VERSIONS:
            return _rpc_error(mid, INVALID_REQUEST, f"不支持的协议版本 {version[:20]}", status=400)

        if method == "initialize":
            asked = params.get("protocolVersion")
            return _rpc_result(mid, {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "title": "QPan金融终端", "version": __version__},
                "instructions": INSTRUCTIONS,
            })
        if method == "ping":
            return _rpc_result(mid, {})
        if method == "tools/list":
            return _rpc_result(mid, {"tools": [tool_view(e) for e in self.exposed()]})
        if method == "tools/call":
            return await run_in_threadpool(self.call, mid, params, request)     # 工具要联网取数，别卡住事件循环
        return _rpc_error(mid, METHOD_NOT_FOUND, f"没有这个方法：{method[:60]}")

    def exposed(self) -> list[catalog.Entry]:
        return [e for e in catalog.entries(self.deps.registry) if e.mcp_access != "closed"]

    def call(self, mid: Any, params: dict, request: Request) -> Response:
        name = params.get("name")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(name, str) or not isinstance(args, dict):
            return _rpc_error(mid, INVALID_PARAMS, "要给 name（字符串）和 arguments（对象）")
        entry = next((e for e in self.exposed() if e.name == name), None)
        if entry is None:
            return _rpc_error(mid, INVALID_PARAMS, f"没有这个工具：{name[:60]}")
        # _shown_code 只能来自批准（下面），外部调用方自己带的不认
        args = {k: v for k, v in args.items() if k != SHOWN_CODE}
        run_args = args
        client = request.headers.get("user-agent", "")
        t0 = time.perf_counter()
        if entry.mcp_access == "open":
            ctx = legacy.ToolContext(catalog.ReadOnlyStore(self.deps.store))
        else:
            allowed, reason, shown = ask_approval(entry, args, client)
            if not allowed:
                text = (f"没有执行：{entry.title} {_why_approval(entry)}，外部调用要用户在 QPan金融终端里批准，"
                        f"这次没有批准（{reason}）。")
                result = legacy.ToolResult({"error": text}, is_error=True)
                calls.record(origin="external", tool=name, effects=entry.effects, args=args, result=result,
                             ms=(time.perf_counter() - t0) * 1000, client=client, error=text, not_run=True)
                return _rpc_result(mid, {"content": [{"type": "text", "text": catalog.compact(result.data)}],
                                         "isError": True})
            ctx = legacy.ToolContext(self.deps.store)          # 批准了：和助手一样用真的库
            if shown is not None:                               # 给人看过的那份代码只交给工具，不进调用记录
                run_args = {**args, SHOWN_CODE: shown}
        error = None
        try:
            with legacy.call_observer_paused():
                result = entry.run(run_args, ctx)
        except Exception as exc:  # noqa: BLE001 - 工具出错不能让接口 500
            result = legacy.ToolResult({"error": f"工具内部错误（{type(exc).__name__}）"}, is_error=True)
            error = result.data["error"]
        text = catalog.compact(result.data)
        long_error = None if result.is_error else catalog.too_long(text)
        if long_error:
            text = catalog.compact({"error": long_error})
            error = long_error
        calls.record(origin="external", tool=name, effects=entry.effects, args=args, result=result,
                     ms=(time.perf_counter() - t0) * 1000, client=client, error=error)
        return _rpc_result(mid, {"content": [{"type": "text", "text": text}],
                                 "isError": bool(result.is_error or long_error)})


def mount(app: Any, deps: Any) -> McpEndpoint:
    endpoint = McpEndpoint(deps)

    @app.post("/mcp")
    async def mcp_post(request: Request):
        return await endpoint.handle(request)

    @app.api_route("/mcp", methods=["GET", "DELETE", "PUT", "PATCH"])
    async def mcp_other(request: Request):
        denied = endpoint.gate(request)
        if denied is not None:
            return denied
        return JSONResponse({"error": "这里只接受 POST（不开 SSE 流，也没有会话）"}, status_code=405,
                            headers={"Allow": "POST"})

    return endpoint
