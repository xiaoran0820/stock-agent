"""本地模拟的 Managed Agents 接口（仅测试用，不联网）。

按公开文档的事件形状实现了会话的创建、发事件、事件流（SSE）、事件列表和删除，
让真实的 Anthropic SDK + 我们的对接代码可以在没有凭据的情况下端到端跑通。
它只能证明"我们对文档的理解在代码里是自洽的"，不能代替真实接口的联调。

用户消息里的关键词可以触发特殊剧本：
    BUDGET  -> 到达会话预算上限        ERROR -> 模型请求失败且重试耗尽
    DROP    -> 工具调用发出后掐断事件流（测试断线重连）
    SLOW    -> 回复前一直等待，直到收到 user.interrupt
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

M1 = "我先查一下行情和技术指标。"
M2 = "根据工具返回的数据，这里是分析结论。"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class FakeSession:
    def __init__(self, sid: str, body: dict) -> None:
        self.id = sid
        self.create_body = body
        self.cond = threading.Condition()
        self.feed: list[tuple[dict, bool]] = []      # (事件, 是否落库)
        self.received: list[dict] = []               # 客户端发来的事件
        self.pending: set[str] = set()
        self.counter = 0
        self.streams_opened = 0
        self.drop_armed = False
        self.deleted = False

    def new_id(self) -> str:
        self.counter += 1
        return f"sevt_{self.id[-4:]}_{self.counter:03d}"

    def emit(self, event: dict, persist: bool = True) -> dict:
        if persist:
            event.setdefault("id", self.new_id())
            event.setdefault("processed_at", _now())
        with self.cond:
            self.feed.append((event, persist))
            self.cond.notify_all()
        return event

    # ---------------------------------------------------------------- 剧本 ----
    def say(self, text: str) -> None:
        mid = self.new_id()
        self.emit({"type": "event_start", "event": {"type": "agent.message", "id": mid}}, persist=False)
        for i in range(0, len(text), 4):
            self.emit({"type": "event_delta", "event_id": mid,
                       "delta": {"type": "content_delta", "index": 0,
                                 "content": {"type": "text", "text": text[i:i + 4]}}}, persist=False)
        self.emit({"type": "agent.message", "id": mid, "content": [{"type": "text", "text": text}]})

    def model_end(self, start_id: str, is_error: bool = False) -> None:
        self.emit({"type": "span.model_request_end", "model_request_start_id": start_id, "is_error": is_error,
                   "model_usage": {"input_tokens": 1200, "output_tokens": 80,
                                   "cache_read_input_tokens": 300, "cache_creation_input_tokens": 0}})

    def on_user_message(self, text: str) -> None:
        self.emit({"type": "session.status_running"})
        start = self.emit({"type": "span.model_request_start"})["id"]
        if "SLOW" in text:
            return                                      # 等 user.interrupt
        if "BUDGET" in text:
            self.emit({"type": "session.status_idle", "stop_reason": {"type": "budget_reached"}})
            return
        if "ERROR" in text:
            self.model_end(start, is_error=True)
            self.emit({"type": "session.error", "error": {
                "type": "model_overloaded_error", "message": "模型过载",
                "retry_status": {"type": "exhausted"}}})
            self.emit({"type": "session.status_idle", "stop_reason": {"type": "retries_exhausted"}})
            return
        self.say(M1)
        t1 = self.emit({"type": "agent.custom_tool_use", "name": "get_quotes", "input": {"symbols": ["600519"]}})
        self.pending.add(t1["id"])
        if "DROP" in text:
            self.drop_armed = True                      # 第一条流在这里被掐断
        t2 = self.emit({"type": "agent.custom_tool_use", "name": "get_technical_indicators",
                        "input": {"symbol": "600519"}})
        self.pending.add(t2["id"])
        self.model_end(start)
        self.emit({"type": "session.status_idle",
                   "stop_reason": {"type": "requires_action", "event_ids": [t1["id"], t2["id"]]}})

    def on_tool_result(self, event: dict) -> None:
        self.pending.discard(event.get("custom_tool_use_id"))
        if self.pending:
            return
        self.emit({"type": "session.status_running"})
        start = self.emit({"type": "span.model_request_start"})["id"]
        self.say(M2)
        self.model_end(start)
        self.emit({"type": "session.status_idle", "stop_reason": {"type": "end_turn"}})

    def handle_client_events(self, events: list[dict]) -> None:
        for ev in events:
            self.received.append(ev)
            kind = ev.get("type")
            if kind == "user.message":
                text = "".join(b.get("text", "") for b in ev.get("content", []))
                threading.Thread(target=self.on_user_message, args=(text,), daemon=True).start()
            elif kind == "user.custom_tool_result":
                threading.Thread(target=self.on_tool_result, args=(ev,), daemon=True).start()
            elif kind == "user.interrupt":
                self.emit({"type": "session.status_idle", "stop_reason": {"type": "end_turn"}})


class FakeAnthropic:
    def __init__(self) -> None:
        self.sessions: dict[str, FakeSession] = {}
        self.requests: list[tuple[str, str]] = []
        self.fail_next_send: int | None = None       # 让下一次"发事件"返回这个 HTTP 状态码
        self._n = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"                 # 流式响应以关闭连接作为结束

            def log_message(self, *args) -> None:
                return

            def _json(self, code: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self) -> dict:
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n) or b"{}")

            def _route(self, method: str) -> None:
                path = self.path.split("?")[0].rstrip("/")
                owner.requests.append((method, path))
                parts = path.split("/")                    # ['', 'v1', 'sessions', id?, 'events'?, 'stream'?]
                if parts[:3] != ["", "v1", "sessions"]:
                    return self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "no route"}})
                if not self.headers.get("x-api-key") and not self.headers.get("authorization"):
                    return self._json(401, {"type": "error", "error": {"type": "authentication_error", "message": "missing key"}})
                if method == "POST" and len(parts) == 3:
                    body = self._body()
                    owner._n += 1
                    sess = FakeSession(f"sesn_fake{owner._n:04d}", body)
                    owner.sessions[sess.id] = sess
                    return self._json(200, {"id": sess.id, "type": "session", "status": "idle",
                                            "environment_id": body.get("environment_id"), "metadata": body.get("metadata") or {},
                                            "title": body.get("title"), "created_at": _now(), "updated_at": _now()})
                sess = owner.sessions.get(parts[3]) if len(parts) > 3 else None
                if sess is None or sess.deleted:
                    return self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "session not found"}})
                if method == "GET" and len(parts) == 4:
                    return self._json(200, {"id": sess.id, "type": "session", "status": "idle",
                                            "created_at": _now(), "updated_at": _now()})
                if method == "DELETE" and len(parts) == 4:
                    sess.deleted = True
                    return self._json(200, {"id": sess.id, "type": "session_deleted"})
                if method == "POST" and parts[4:] == ["events"]:
                    if owner.fail_next_send:
                        code, owner.fail_next_send = owner.fail_next_send, None
                        return self._json(code, {"type": "error", "error": {
                            "type": "invalid_request_error", "message": "session is waiting on tool results"}})
                    events = self._body().get("events") or []
                    sess.handle_client_events(events)
                    return self._json(200, {"data": events})
                if method == "GET" and parts[4:] == ["events"]:
                    with sess.cond:
                        data = [e for e, persisted in sess.feed if persisted]
                    return self._json(200, {"data": data, "next_page": None})
                if method == "GET" and parts[4:] == ["events", "stream"]:
                    return self._stream(sess)
                return self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "no route"}})

            def _stream(self, sess: FakeSession) -> None:
                sess.streams_opened += 1
                first = sess.streams_opened == 1
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                with sess.cond:
                    cursor = len(sess.feed)                # 流不重放历史
                try:
                    while True:
                        with sess.cond:
                            while cursor >= len(sess.feed):
                                if not sess.cond.wait(timeout=20):
                                    return
                            batch = sess.feed[cursor:]
                            cursor = len(sess.feed)
                        for event, _ in batch:
                            self.wfile.write(f"event: message\ndata: {json.dumps(event)}\n\n".encode())
                            self.wfile.flush()
                            if first and sess.drop_armed:
                                return                      # 模拟网络中断
                            if event.get("type") == "session.status_idle" \
                                    and event["stop_reason"]["type"] != "requires_action":
                                return
                except (BrokenPipeError, ConnectionResetError):
                    return

            def do_GET(self) -> None:
                self._route("GET")

            def do_POST(self) -> None:
                self._route("POST")

            def do_DELETE(self) -> None:
                self._route("DELETE")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def last(self) -> FakeSession:
        return list(self.sessions.values())[-1]
