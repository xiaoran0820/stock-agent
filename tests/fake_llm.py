"""本地模拟的大模型接口（仅测试用，不联网）：Anthropic Messages 和 OpenAI 兼容的 Chat Completions。

按公开文档的流式事件形状实现，让"直连自己的 API"这条路可以在没有任何真实密钥的情况下端到端跑通。
它只能证明我们对文档的理解在代码里是自洽的，不能代替和真实服务商的联调。

模拟得比较"挑剔"，专门用来抓常见的对接错误（规则都取自各家的官方文档）：
- 密钥不对返回 401；
- Anthropic 格式：工具定义里带 type 字段返回 422（DeepSeek）；请求里出现 cache_control 返回 400（MiniMax 不支持）；
  历史里的助手消息缺了思考块（或签名被改）返回 400；
- OpenAI 格式：历史里的助手消息缺了思考内容返回 400（DeepSeek、Kimi 等）；助手消息的 content 不是字符串返回 400
  （智谱、Kimi 等）；思考签名、加密的思考原文没有原样带回返回 400（Gemini、火山方舟等）。

用户消息里的关键词触发特殊剧本：
    PLAIN 不调工具直接回答      LOOP 每一步都调工具（永不收尾）     SLOW 说半句后一直等，直到连接被掐断
    LENGTH 文字因长度被截断     TRUNCATED 工具调用因长度被截断      EMPTY 什么都不返回
    REFUSE 拒绝回答            BADARGS 工具参数不是合法 JSON       BALANCE 返回 402 余额不足
    ECHOKEY 报错里回显密钥      FLAKY 第一次 503、重试后正常         THINK 先沉默几秒再回答
    CALL 工具名 {参数}（单独一行，可以写几行）照着调用这些工具；请求里没给这个工具时（比如计划模式下改动类的
         工具不给）不调用，改为写一份"计划"。消息里有"按计划执行"时，照之前最近一条带 CALL 的用户消息调用。
         手工试权限档、批准卡片、计划模式、撤销用（助手模块，server/agent）
  只对 OpenAI 格式有意义的：
    SIGNED 工具调用带思考签名（Gemini 的写法）   DETAILS 思考以 reasoning_details 分片给出（OpenRouter 的写法）
    ENCRYPTED 另给一段加密的思考原文           NOINDEX 工具调用的分片不带 index 和 id
    ERRCHUNK 说到一半在流里报错

请求里没带工具（一次性补全，brain/oneshot.py）时不调工具，只回文字：依次取 fake.completions 里排好的回答，
取完了回 COMPLETION。上面和工具无关的关键词（SLOW、THINK、LENGTH、EMPTY、REFUSE、ERRCHUNK，以及流开始之前
就失败的 BALANCE、ECHOKEY、FLAKY）照样生效。

模型列表（GET）也按各家文档里的形状模拟，密钥不对同样返回 401：
    /v1/models、/models      标准形状 {"data": [{"id": …}]}；带 anthropic-version 请求头时换成 Anthropic 的形状（分页）；
                             认 sub_type=chat（硅基流动）和 supported_parameters=tools（OpenRouter）两种筛选
    /v1/language-models      xAI 的形状 {"models": [...]}，只有语言模型
    /api/v1/models           百炼的形状 {"output": {"total": …, "models": [{"model": …}]}}，按 page_no / page_size 分页
  测试里可以改 fake.models、fake.page_size、fake.model_prefix，或者用 fake.canned 给某个路径指定任意响应。

也可以单独运行，用来在页面上手工试"接入自己的 API"（不花钱、不需要真实密钥）：
    .venv/bin/python -m tests.fake_llm 8791
然后在设置页选"其他服务"，接口地址和密钥按它打印的填。

单独运行时，iPhone 版（Swift）的测试通过 /_fake/ 下的几个控制接口用它（这些请求不记进 requests）：
    GET  /_fake/requests   收到过的请求        POST /_fake/reset    清空记录、恢复默认设置
    POST /_fake/config     改设置（reject_stream_options、plain_json、models、page_size、model_prefix、
                           ignore_cursor、canned、completions）     POST /_fake/release  放行 SLOW 剧本
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

GOOD_KEY = "sk-test-not-a-real-key-1234"          # 测试专用，不是任何真实服务的密钥
M1 = "我先查一下行情和技术指标。"
M2 = "根据工具返回的数据，这里是分析结论。"
COMPLETION = "这是一次性补全的回答。"            # 不带工具的请求，没有排好的回答时回这一句
CALL_TEXT = "好的，我来处理。"                   # CALL 剧本调用工具前说的话
PLAN_GO = "按计划执行"
DEFAULT_CALLS = [("get_quotes", {"symbols": ["600519"]}), ("get_technical_indicators", {"symbol": "600519"})]
SIGNATURE = "sig-thought-0001"
IMAGE_MIMES = {"image/jpeg", "image/png", "image/gif", "image/webp"}   # 两家文档写的四种


def _b64_ok(data: object) -> bool:
    import base64
    import binascii
    if not isinstance(data, str) or not data:
        return False
    try:
        base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def image_check(blocks: list, shape: str) -> tuple[int, str]:
    """用户消息里的图：返回（张数, 不合规时的错误）。按两家文档的形状把关：
    Anthropic 是 {"type": "image", "source": {"type": "base64", "media_type", "data"}}；
    OpenAI 是 {"type": "image_url", "image_url": {"url": "data:<类型>;base64,<数据>"}}。"""
    count = 0
    for b in blocks:
        if not isinstance(b, dict):
            continue
        if shape == "anthropic" and b.get("type") == "image":
            src = b.get("source") or {}
            if src.get("type") != "base64" or src.get("media_type") not in IMAGE_MIMES or not _b64_ok(src.get("data")):
                return count, "image source must be base64 with a supported media_type"
            count += 1
        elif shape == "openai" and b.get("type") == "image_url":
            url = str((b.get("image_url") or {}).get("url") or "")
            head, _, data = url.partition(",")
            mime = head[5:].split(";")[0] if head.startswith("data:") else ""
            if not head.endswith(";base64") or mime not in IMAGE_MIMES or not _b64_ok(data):
                return count, "image_url must be a base64 data URL of a supported image type"
            count += 1
        elif shape == "openai" and b.get("type") not in ("text", "image_url"):
            return count, f"unsupported content part type: {b.get('type')}"
    return count, ""


def _text_of(content: object) -> str:
    if isinstance(content, list):
        return "".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text")
    return str(content or "")


def _with_seen(parts: list, images: int) -> list:
    """这一轮的用户消息带了图时，在第一段文字前面说一句收到几张（页面走查、测试都靠它看出图真的发到了）。"""
    if not images:
        return parts
    out, done = [], False
    for part in parts:
        if not done and part[0] == "text":
            part, done = ("text", f"（收到 {images} 张图）" + part[1]), True
        out.append(part)
    return out
DETAILS_FRAGMENTS = [{"type": "reasoning.text", "text": "先", "index": 0, "format": "fake-v1"},
                     {"type": "reasoning.text", "text": "想想", "index": 0},
                     {"type": "reasoning.text", "index": 0, "signature": "sig-details"}]
DETAILS_MERGED = [{"type": "reasoning.text", "text": "先想想", "index": 0, "format": "fake-v1",
                   "signature": "sig-details"}]
# 模型列表里的模型：名称、发布时间、类别（chat 之外的不能对话）、是否支持工具调用。故意不按时间排。
MODELS = [{"id": "test-model", "created": 1790000000, "kind": "chat", "tools": True},
          {"id": "test-embedding", "created": 1700000000, "kind": "embedding", "tools": False},
          {"id": "test-model-pro", "created": 1795000000, "kind": "chat", "tools": True},
          {"id": "test-image", "created": 1770000000, "kind": "image", "tools": False},
          {"id": "test-model-mini", "created": 1780000000, "kind": "chat", "tools": False}]
LIST_ROUTES = {"/v1/models": "standard", "/models": "standard", "/v1/language-models": "xai",
               "/api/v1/models": "bailian"}


def call_lines(text: str) -> list[tuple]:
    """文字里每一行的 `CALL 工具名 {参数}` → 工具调用片段（行里 CALL 前面的字不管：重建的对话记录里带"用户："）。"""
    out = []
    for line in text.splitlines():
        at = line.find("CALL ")
        if at < 0:
            continue
        parts = line[at:].strip().split(None, 2)
        if len(parts) >= 2:
            out.append(("tool", parts[1], parts[2] if len(parts) > 2 else "{}"))
    return out


def _split(text: str, size: int = 5) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]


class FakeLLM:
    def __init__(self, port: int = 0) -> None:
        self.requests: list[dict] = []                # 每个请求：path / headers（小写键）/ body
        self.reject_stream_options = False            # 模拟不认识 stream_options 的旧服务
        self.plain_json = False                       # 模拟不理会 stream 参数、直接回整段 JSON 的中转服务
        self.release = threading.Event()              # SLOW 剧本等它（或等连接断开）
        self.models = [dict(m) for m in MODELS]       # 模型列表接口返回的模型
        self.page_size = 20                           # 分页的列表接口默认一页几个
        self.model_prefix = ""                        # 标准形状里给名称加的前缀（Gemini 的列表带 models/）
        self.ignore_cursor = False                    # 模拟不理会翻页参数、每次都回第一页的服务
        self.canned: dict[str, tuple[int, object]] = {}   # GET 路径 → (状态码, 正文)，优先于下面的模拟
        self.completions: list[str] = []              # 不带工具的请求依次取这里的回答（见模块说明）
        self._n = 0
        self._flaky_hits = 0
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                return

            def handle(self) -> None:
                try:
                    super().handle()
                except OSError:                           # 客户端中途断开（测试停止按钮时是故意的）
                    self.close_connection = True

            # ------------------------------------------------------ 收发小工具 ----
            def _json(self, code: int, body: dict, extra: dict | None = None) -> None:
                data = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _text(self, code: int, text: str, content_type: str = "text/html") -> None:
                data = text.encode()
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _sse_open(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

            def _chunk(self, text: str) -> None:
                data = text.encode()
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

            def _sse_close(self) -> None:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

            def _wait_until_dropped(self) -> None:
                """SLOW：一直发保活，直到客户端断开或测试放行。"""
                while not owner.release.wait(0.05):
                    self._chunk(": keep-alive\n\n")

            # ---------------------------------------------------------- 路由 ----
            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = {}
                path = self.path.split("?")[0].rstrip("/")
                if path.startswith("/_fake/"):
                    return self._control(path, body)
                headers = {k.lower(): v for k, v in self.headers.items()}
                owner.requests.append({"method": "POST", "path": path, "headers": headers, "body": body})
                try:
                    if path.startswith("/moved"):
                        return self._json(307, {"error": {"message": "moved"}},
                                          {"Location": "http://127.0.0.1:9/elsewhere"})
                    if path == "/v1/messages":
                        return self._anthropic(headers, body)
                    if path in ("/v1/chat/completions", "/chat/completions"):
                        return self._openai(headers, body)
                    self._json(404, {"error": {"message": "no route"}})
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True

            def do_GET(self) -> None:
                path, _, query = self.path.partition("?")
                path = path.rstrip("/")
                if path.startswith("/_fake/"):
                    return self._control(path, {})
                params = {k: v[-1] for k, v in parse_qs(query).items()}
                headers = {k.lower(): v for k, v in self.headers.items()}
                owner.requests.append({"method": "GET", "path": path, "headers": headers, "body": {}, "query": params})
                try:
                    if path.startswith("/moved"):
                        return self._json(307, {"error": {"message": "moved"}},
                                          {"Location": "http://127.0.0.1:9/elsewhere"})
                    if path in owner.canned:
                        code, body = owner.canned[path]
                        return self._json(code, body) if isinstance(body, (dict, list)) else self._text(code, str(body))
                    shape = LIST_ROUTES.get(path)
                    if shape is None:
                        return self._json(404, {"error": {"message": "no route"}})
                    self._models(shape, headers, params)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True

            # ------------------------------------------- 控制接口（给 Swift 测试用） ----
            def _control(self, path: str, body: dict) -> None:
                if path == "/_fake/requests":
                    return self._json(200, {"requests": owner.requests})
                if path == "/_fake/reset":
                    owner.reset()
                elif path == "/_fake/config":
                    for key in ("reject_stream_options", "plain_json", "models", "page_size", "model_prefix",
                                "ignore_cursor", "completions"):
                        if key in body:
                            setattr(owner, key, body[key])
                    for route, (code, answer) in (body.get("canned") or {}).items():
                        owner.canned[route] = (int(code), answer)
                elif path == "/_fake/release":
                    owner.release.set()
                else:
                    return self._json(404, {"error": {"message": "no such control"}})
                self._json(200, {"ok": True})

            # ------------------------------------------------------- 模型列表 ----
            def _models(self, shape: str, headers: dict, params: dict) -> None:
                key = headers.get("x-api-key") or headers.get("authorization", "").removeprefix("Bearer ").strip()
                chat = [m for m in owner.models if m["kind"] == "chat"]

                def page_of(items: list, start: int, size: int) -> list:
                    return items[:size] if owner.ignore_cursor else items[start:start + size]

                if shape == "standard" and "anthropic-version" in headers:
                    if key != GOOD_KEY:
                        return self._json(401, {"type": "error", "error": {"type": "authentication_error",
                                                                           "message": "invalid x-api-key"}})
                    ordered = sorted(chat, key=lambda m: -m["created"])           # 文档：新发布的排在前面
                    ids = [m["id"] for m in ordered]
                    start = ids.index(params["after_id"]) + 1 if params.get("after_id") in ids else 0
                    size = int(params.get("limit") or owner.page_size)
                    shown = page_of(ordered, start, size)
                    return self._json(200, {
                        "data": [{"type": "model", "id": m["id"], "display_name": m["id"].title(), "lifecycle": "active",
                                  "created_at": datetime.fromtimestamp(m["created"], timezone.utc).isoformat()}
                                 for m in shown],
                        "has_more": owner.ignore_cursor or start + size < len(ordered),
                        "first_id": shown[0]["id"] if shown else None, "last_id": shown[-1]["id"] if shown else None})
                if key != GOOD_KEY:
                    if shape == "bailian":
                        return self._json(401, {"code": "InvalidApiKey", "message": "Invalid API-key provided.",
                                                "request_id": "fake"})
                    return self._json(401, {"error": {"message": "Authentication Fails, Your api key is invalid",
                                                      "type": "invalid_request_error"}})
                if shape == "xai":
                    return self._json(200, {"models": [
                        {"id": m["id"], "object": "model", "created": m["created"], "owned_by": "fake", "aliases": [],
                         "input_modalities": ["text"], "output_modalities": ["text"]} for m in chat]})
                if shape == "bailian":
                    found = [m for m in owner.models
                             if (params.get("capabilities") != "TG" or m["kind"] == "chat")
                             and (params.get("features") != "function-calling" or m["tools"])]
                    page, size = int(params.get("page_no") or 1), int(params.get("page_size") or owner.page_size)
                    shown = page_of(found, (page - 1) * size, size)
                    return self._json(200, {"code": None, "message": None, "success": True, "request_id": "fake", "output": {
                        "total": len(found), "page_no": page, "page_size": size,
                        "models": [{"model": m["id"], "name": m["id"].title(), "provider": "fake",
                                    "features": ["function-calling"] if m["tools"] else [],
                                    "capabilities": ["TG"] if m["kind"] == "chat" else ["IG"]} for m in shown]}})
                found = [m for m in owner.models
                         if (params.get("sub_type") != "chat" or m["kind"] == "chat")
                         and (params.get("supported_parameters") != "tools" or m["tools"])]
                self._json(200, {"object": "list", "data": [
                    {"id": owner.model_prefix + m["id"], "object": "model", "created": m["created"], "owned_by": "fake"}
                    for m in found]})

            # ----------------------------------------------------- Anthropic ----
            def _anthropic(self, headers: dict, body: dict) -> None:
                def fail(code: int, kind: str, message: str) -> None:
                    self._json(code, {"type": "error", "error": {"type": kind, "message": message}})

                key = headers.get("x-api-key") or headers.get("authorization", "").removeprefix("Bearer ").strip()
                if key != GOOD_KEY:
                    return fail(401, "authentication_error", "invalid x-api-key")
                if any("type" in t for t in body.get("tools") or []):
                    return fail(422, "invalid_request_error", "client tools must not declare a type")
                if "cache_control" in json.dumps(body):
                    return fail(400, "invalid_request_error", "cache_control is not supported")
                messages = body.get("messages") or []
                for m in messages:
                    if m.get("role") != "assistant":
                        continue
                    blocks = m.get("content") if isinstance(m.get("content"), list) else []
                    first = blocks[0] if blocks else {}
                    if first.get("type") != "thinking" or not str(first.get("signature", "")).startswith("sig-"):
                        return fail(400, "invalid_request_error", "thinking block must be passed back unchanged")
                    if any(b.get("type") == "text" and not b.get("text", "").strip() for b in blocks):
                        return fail(400, "invalid_request_error", "text content blocks must be non-empty")
                turn_text, after_tools, images = "", False, 0
                for m in messages:
                    if m.get("role") == "user" and isinstance(m.get("content"), list):
                        problem = image_check(m["content"], "anthropic")[1]
                        if problem:
                            return fail(400, "invalid_request_error", problem)
                for m in reversed(messages):
                    blocks = m.get("content") if isinstance(m.get("content"), list) else \
                        [{"type": "text", "text": str(m.get("content") or "")}]
                    if m.get("role") == "user" and not any(b.get("type") == "tool_result" for b in blocks):
                        turn_text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                        images = image_check(blocks, "anthropic")[0]
                        break
                if messages and isinstance(messages[-1].get("content"), list):
                    after_tools = any(b.get("type") == "tool_result" for b in messages[-1]["content"])
                earlier = []                    # 之前各条用户消息的文字（"按计划执行"要找之前的 CALL）
                for m in messages:
                    blocks = m.get("content") if isinstance(m.get("content"), list) else \
                        [{"type": "text", "text": str(m.get("content") or "")}]
                    if m.get("role") == "user" and not any(b.get("type") == "tool_result" for b in blocks):
                        earlier.append("".join(b.get("text", "") for b in blocks if b.get("type") == "text"))
                earlier = earlier[:-1] + [turn_text.rsplit("【记录结束】", 1)[0]] if "【记录结束】" in turn_text \
                    else earlier[:-1]
                turn_text = turn_text.rsplit("【记录结束】", 1)[-1]          # 关键词只看用户这次说的话，不看附带的记录
                early = owner._early_failure(turn_text, key)
                if early:
                    return fail(early[0], "invalid_request_error", early[1])
                offered = {str(t.get("name")) for t in body.get("tools") or []}
                parts, stop = owner._script(turn_text, after_tools, bool(body.get("tools")), offered, earlier)
                parts = _with_seen(parts, 0 if after_tools else images)
                stop_reason = {"tools": "tool_use", "length": "max_tokens", "refusal": "refusal"}.get(stop, "end_turn")

                def event(payload: dict) -> None:
                    self._chunk(f"event: {payload['type']}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n")

                self._sse_open()
                event({"type": "message_start", "message": {
                    "id": owner._id("msg"), "type": "message", "role": "assistant", "model": body.get("model"),
                    "content": [], "stop_reason": None, "stop_sequence": None,
                    "usage": {"input_tokens": 1000, "output_tokens": 1, "cache_read_input_tokens": 200,
                              "cache_creation_input_tokens": 0}}})
                index = 0
                for part in parts:
                    kind = part[0]
                    if kind == "thinking":
                        event({"type": "content_block_start", "index": index,
                               "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
                        event({"type": "content_block_delta", "index": index,
                               "delta": {"type": "thinking_delta", "thinking": part[1]}})
                        event({"type": "content_block_delta", "index": index,
                               "delta": {"type": "signature_delta", "signature": owner._id("sig-")}})
                    elif kind == "text":
                        event({"type": "content_block_start", "index": index,
                               "content_block": {"type": "text", "text": ""}})
                        for piece in _split(part[1]):
                            event({"type": "content_block_delta", "index": index,
                                   "delta": {"type": "text_delta", "text": piece}})
                    elif kind == "wait":
                        self._wait_until_dropped()
                        continue
                    elif kind == "sleep":
                        time.sleep(part[1])
                        continue
                    else:
                        event({"type": "content_block_start", "index": index, "content_block": {
                            "type": "tool_use", "id": owner._id("toolu_"), "name": part[1], "input": {}}})
                        for piece in _split(part[2], 9):
                            event({"type": "content_block_delta", "index": index,
                                   "delta": {"type": "input_json_delta", "partial_json": piece}})
                    event({"type": "content_block_stop", "index": index})
                    index += 1
                event({"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                       "usage": {"output_tokens": 50}})
                event({"type": "message_stop"})
                self._sse_close()

            # -------------------------------------------------------- OpenAI ----
            def _openai(self, headers: dict, body: dict) -> None:
                def fail(code: int, message: str) -> None:
                    self._json(code, {"error": {"message": message, "type": "invalid_request_error"}})

                key = headers.get("authorization", "").removeprefix("Bearer ").strip()
                if key != GOOD_KEY:
                    return fail(401, "Authentication Fails, Your api key is invalid")
                if owner.reject_stream_options and "stream_options" in body:
                    return fail(400, "Unrecognized request argument supplied: stream_options")
                messages = body.get("messages") or []
                for m in messages:
                    if m.get("role") == "user" and isinstance(m.get("content"), list):
                        problem = image_check(m["content"], "openai")[1]
                        if problem:
                            return fail(400, problem)
                last_user = next((m for m in reversed(messages) if m.get("role") == "user"), {})
                turn_text = _text_of(last_user.get("content"))
                images = image_check(last_user["content"], "openai")[0] if isinstance(last_user.get("content"), list) else 0
                earlier = [_text_of(m.get("content")) for m in messages if m.get("role") == "user"][:-1]
                if "【记录结束】" in turn_text:
                    earlier.append(turn_text.rsplit("【记录结束】", 1)[0])
                turn_text = turn_text.rsplit("【记录结束】", 1)[-1]
                known_calls: set[str] = set()
                for m in messages:
                    if m.get("role") == "assistant":
                        if not isinstance(m.get("content"), str):
                            return fail(400, "assistant content must be a string")
                        if not (m.get("reasoning_content") or m.get("reasoning_details")):
                            return fail(400, "reasoning_content must be passed back to the API")
                        calls = m.get("tool_calls") or []
                        for call in calls:
                            known_calls.add(call.get("id"))
                            json.loads(call["function"]["arguments"])       # 回传的参数必须是合法 JSON
                        if "SIGNED" in turn_text and calls and \
                                (calls[0].get("extra_content") or {}).get("google", {}).get("thought_signature") != SIGNATURE:
                            return fail(400, "Function call is missing a thought_signature")
                        if "DETAILS" in turn_text and m.get("reasoning_details") != DETAILS_MERGED:
                            return fail(400, "reasoning_details must be passed back unmodified")
                        if "ENCRYPTED" in turn_text and m.get("encrypted_content") != "enc-part1-part2":
                            return fail(400, "Invalid signature")
                    elif m.get("role") == "tool" and m.get("tool_call_id") not in known_calls:
                        return fail(400, "tool message without a matching tool call")
                after_tools = bool(messages) and messages[-1].get("role") == "tool"
                early = owner._early_failure(turn_text, key)
                if early:
                    return fail(*early)
                offered = {str((t.get("function") or {}).get("name")) for t in body.get("tools") or []}
                parts, stop = owner._script(turn_text, after_tools, bool(body.get("tools")), offered, earlier)
                parts = _with_seen(parts, 0 if after_tools else images)
                finish = {"tools": "tool_calls", "length": "length", "refusal": "content_filter"}.get(stop, "stop")
                usage = {"prompt_tokens": 1200, "completion_tokens": 50, "total_tokens": 1250}

                if owner.plain_json:                                         # 整段返回，不走 SSE
                    message: dict = {"role": "assistant", "content": None}
                    for part in parts:
                        if part[0] == "thinking":
                            message["reasoning_content"] = part[1]
                        elif part[0] == "text":
                            message["content"] = part[1]
                        elif part[0] == "tool":
                            message.setdefault("tool_calls", []).append({
                                "id": owner._id("call_"), "type": "function",
                                "function": {"name": part[1], "arguments": part[2]}})
                    return self._json(200, {"choices": [{"index": 0, "message": message, "finish_reason": finish}],
                                            "usage": usage})

                def send_raw(chunk: dict) -> None:
                    self._chunk(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n")

                def send(delta: dict, finish_reason: str | None = None) -> None:
                    send_raw({"object": "chat.completion.chunk", "model": body.get("model"),
                              "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]})

                self._sse_open()
                send({"role": "assistant", "content": ""})
                tool_index = 0
                bare = "NOINDEX" in turn_text
                for part in parts:
                    kind = part[0]
                    if kind == "thinking" and "DETAILS" in turn_text:
                        for fragment in DETAILS_FRAGMENTS:
                            send({"reasoning_details": [fragment]})
                    elif kind == "thinking":
                        for piece in _split(part[1]):
                            send({"reasoning_content": piece})
                        if "ENCRYPTED" in turn_text:
                            send({"encrypted_content": "enc-part1-"})
                            send({"encrypted_content": "part2"})
                    elif kind == "error":
                        send_raw({"error": {"message": part[1], "code": 502},
                                  "choices": [{"index": 0, "delta": {}, "finish_reason": "error"}]})
                        self._chunk("data: [DONE]\n\n")
                        return self._sse_close()
                    elif kind == "tool" and bare:
                        # 不带 index 和 id：第一段只有函数名，后面的只有参数片段
                        send({"tool_calls": [{"type": "function", "function": {"name": part[1], "arguments": ""}}]})
                        for piece in _split(part[2], 9):
                            send({"tool_calls": [{"function": {"arguments": piece}}]})
                    elif kind == "text":
                        for piece in _split(part[1]):
                            send({"content": piece})
                    elif kind == "wait":
                        self._wait_until_dropped()
                    elif kind == "sleep":
                        time.sleep(part[1])
                    else:
                        first = {"index": tool_index, "id": owner._id("call_"), "type": "function",
                                 "function": {"name": part[1], "arguments": ""}}
                        if "SIGNED" in turn_text and tool_index == 0:      # 签名只挂在第一个调用上
                            first["extra_content"] = {"google": {"thought_signature": SIGNATURE}}
                        send({"tool_calls": [first]})
                        for piece in _split(part[2], 9):
                            send({"tool_calls": [{"index": tool_index, "function": {"arguments": piece}}]})
                        tool_index += 1
                send({}, finish)
                if (body.get("stream_options") or {}).get("include_usage"):
                    self._chunk(f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n")
                self._chunk("data: [DONE]\n\n")
                self._sse_close()

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # ------------------------------------------------------------------ 剧本 ----
    def _id(self, prefix: str) -> str:
        with self._lock:
            self._n += 1
            return f"{prefix}{self._n:04d}"

    def _early_failure(self, turn_text: str, key: str) -> tuple[int, str] | None:
        """流开始之前就失败的情形：(状态码, 报错文字)。"""
        if "BALANCE" in turn_text:
            return 402, "Insufficient Balance"
        if "ECHOKEY" in turn_text:
            return 400, f"Bad request for key {key}: model overloaded with nonsense"
        if "FLAKY" in turn_text:
            with self._lock:
                self._flaky_hits += 1
                if self._flaky_hits == 1:
                    return 503, "upstream busy"
        return None

    def _script(self, turn_text: str, after_tools: bool, has_tools: bool = True, offered: set | None = None,
                earlier: list | tuple = ()) -> tuple[list[tuple], str]:
        """这一步模型"说"什么：内容片段列表和结束原因（end / tools / length / refusal）。
        offered：请求里给了哪些工具（None = 不管）；earlier：之前各条用户消息的文字。"""
        def tool(name: str, args: dict) -> tuple:
            return ("tool", name, json.dumps(args, ensure_ascii=False))

        if not has_tools:
            return self._completion(turn_text)

        if "LOOP" in turn_text:
            return [("thinking", "还得再查"), tool("get_quotes", {"symbols": ["600519"]})], "tools"
        calls = call_lines(turn_text)
        if not calls and PLAN_GO in turn_text:
            calls = next((found for found in (call_lines(t) for t in reversed(list(earlier))) if found), [])
        if calls and not after_tools:
            usable = [c for c in calls if offered is None or c[1] in offered]
            if usable:
                return [("thinking", "照用户说的调用工具"), ("text", CALL_TEXT), *usable], "tools"
            steps = "\n".join(f"{i}. 调用 {c[1]}，参数 {c[2]}" for i, c in enumerate(calls, 1))
            return [("thinking", "这些工具现在用不了，先写计划"),
                    ("text", f"计划：先确认现状，再做这些改动。\n{steps}\n你同意后我再执行。")], "end"
        if after_tools:
            return [("thinking", "数据拿到了"), ("text", M2)], "end"
        if "THINK" in turn_text:
            return [("sleep", 3.0), ("thinking", "想了很久"), ("text", M2)], "end"
        if "PLAIN" in turn_text:
            return [("thinking", "不用查数据"), ("text", M2)], "end"
        if "SLOW" in turn_text:
            return [("thinking", "慢慢想"), ("text", "稍等，"), ("wait",)], "end"
        if "LENGTH" in turn_text:
            return [("thinking", "话太多"), ("text", "说到一半")], "length"
        if "TRUNCATED" in turn_text:
            return [("thinking", "参数太长"), ("text", M1), ("tool", "get_quotes", '{"symbols": ["6005')], "length"
        if "EMPTY" in turn_text:
            return [], "end"
        if "REFUSE" in turn_text:
            return [("thinking", "不合适")], "refusal"
        if "BADARGS" in turn_text:
            return [("thinking", "参数写坏了"), ("tool", "get_quotes", '{"symbols": [oops')], "tools"
        if "ERRCHUNK" in turn_text:
            return [("thinking", "出事了"), ("text", "说到一"), ("error", "upstream exploded")], "end"
        return [("thinking", "先想想"), ("text", M1), *[tool(n, a) for n, a in DEFAULT_CALLS]], "tools"

    def _completion(self, turn_text: str) -> tuple[list[tuple], str]:
        """请求里没带工具：模型没有工具可调，只回文字。"""
        if "THINK" in turn_text:
            return [("sleep", 3.0), ("thinking", "想了很久"), ("text", COMPLETION)], "end"
        if "SLOW" in turn_text:
            return [("thinking", "慢慢想"), ("text", "稍等，"), ("wait",)], "end"
        if "LENGTH" in turn_text:
            return [("thinking", "话太多"), ("text", "说到一半")], "length"
        if "EMPTY" in turn_text:
            return [], "end"
        if "REFUSE" in turn_text:
            return [("thinking", "不合适")], "refusal"
        if "ERRCHUNK" in turn_text:
            return [("thinking", "出事了"), ("text", "说到一"), ("error", "upstream exploded")], "end"
        with self._lock:
            text = self.completions.pop(0) if self.completions else COMPLETION
        return [("thinking", "照着要求写"), ("text", text)], "end"

    def reset(self) -> None:
        """恢复成刚启动时的样子（给 /_fake/reset 用）。"""
        with self._lock:
            self.requests.clear()
            self.completions.clear()
            self.reject_stream_options = self.plain_json = self.ignore_cursor = False
            self.models = [dict(m) for m in MODELS]
            self.page_size, self.model_prefix = 20, ""
            self.canned.clear()
            self.release.clear()
            self._n = self._flaky_hits = 0

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()

    # 便于测试里取值
    @property
    def bodies(self) -> list[dict]:
        return [r["body"] for r in self.requests]


if __name__ == "__main__":
    import sys

    fake = FakeLLM(int(sys.argv[1]) if len(sys.argv) > 1 else 8791)
    # 多放一些模型，手工试"读取模型列表"时能看到筛选和滚动
    fake.models += [{"id": f"demo-{family}-{n:02d}", "created": 1760000000 + n * 86400, "kind": "chat", "tools": True}
                    for family in ("flash", "plus", "max") for n in range(1, 11)]
    print(f"模拟的模型服务已启动（只在本机可访问，Ctrl+C 结束）\n"
          f"  OpenAI 兼容格式的接口地址：{fake.url}/v1\n"
          f"  Anthropic 格式的接口地址：  {fake.url}\n"
          f"  API Key：{GOOD_KEY}\n  模型名称：随便填，例如 test-model；也可以点「读取模型列表」来选", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        fake.close()
