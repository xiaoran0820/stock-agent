"""本机模拟的通知服务：Telegram、飞书、Discord、PushPlus 四家的发消息接口，测试和手工试「助手设置 → 通知」用。

只监听 127.0.0.1，照各家文档回成功或出错，收到的请求都记下来（路径、请求头、JSON）。
手工试：`.venv/bin/python -m tests.fake_notify 8792`，照它打印的地址和测试令牌在设置页里填（都是假的，只对它有效）。

mode 决定回什么：
- ok（默认）：照文档回成功；令牌不对、内容为空、超长、飞书签名不对时照文档回错；
- error：回一种常见的错（Telegram 找不到对话、飞书没有关键词、Discord 限流、PushPlus 没实名认证）；
- echo：回错，错误说明里原样带回收到的令牌（检查软件有没有给它打码）；
- redirect：回 302 让去 /elsewhere（软件不该跟过去）；
- slow：等 delay 秒再回成功（检查超时）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TG_TOKEN = "123456789:AAtest-token-for-local-fake-only-xx"
TG_CHAT = "10001"
FEISHU_TOKEN = "fake0000feishu1111hook"
FEISHU_SECRET = "fakeSignSecret123"
DISCORD_ID = "112233445566778899"
DISCORD_TOKEN = "fake-discord-webhook-token-0123456789"
PUSHPLUS_TOKEN = "fakepushplustoken0123456789abcdef"


def feishu_sign(stamp: str, secret: str) -> str:
    """飞书文档里的算法：timestamp + "\\n" + 密钥 当 HMAC-SHA256 的 key，对空串签名，再 base64。"""
    return base64.b64encode(hmac.new(f"{stamp}\n{secret}".encode("utf-8"), digestmod=hashlib.sha256).digest()).decode()


class Handler(BaseHTTPRequestHandler):
    server_version = "FakeNotify/1.0"

    def log_message(self, fmt, *args):            # 不往测试输出里打印每个请求
        if getattr(self.server, "verbose", False):
            sys.stderr.write("fake_notify: " + fmt % args + "\n")

    def _reply(self, status: int, body: dict | None = None, headers: dict | None = None) -> None:
        data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if body is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_POST(self):  # noqa: N802
        owner: FakeNotify = self.server.owner          # type: ignore[attr-defined]
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            body = None
        owner.requests.append({"path": self.path, "headers": dict(self.headers), "body": body, "raw": raw})
        if owner.verbose:
            print(f"收到 {self.path.split('/')[1] if '/' in self.path else self.path}：{json.dumps(body, ensure_ascii=False)[:300]}",
                  flush=True)
        mode = owner.mode
        if mode == "redirect" and self.path != "/elsewhere":
            return self._reply(302, {}, {"Location": f"http://127.0.0.1:{owner.port}/elsewhere"})
        if mode == "slow":
            time.sleep(owner.delay)
        if self.path == "/elsewhere":
            return self._reply(200, {"ok": True, "code": 0})
        if self.path.startswith("/bot"):
            return self._telegram(body, mode)
        if self.path.startswith("/open-apis/bot/v2/hook/"):
            return self._feishu(body, raw, mode)
        if self.path.startswith("/api/webhooks/"):
            return self._discord(body, mode)
        if self.path == "/send":
            return self._pushplus(body, mode)
        return self._reply(404, {"error": "not found"})

    def _telegram(self, body, mode):
        token = self.path[len("/bot"):].split("/")[0]
        if not self.path.endswith("/sendMessage") or token != TG_TOKEN:
            return self._reply(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
        text = (body or {}).get("text") or ""
        if not text:
            return self._reply(400, {"ok": False, "error_code": 400, "description": "Bad Request: message text is empty"})
        if len(text.encode("utf-16-le")) // 2 > 4096:
            return self._reply(400, {"ok": False, "error_code": 400, "description": "Bad Request: message is too long"})
        if mode == "error":
            return self._reply(400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"})
        if mode == "echo":
            return self._reply(400, {"ok": False, "error_code": 400, "description": f"Bad Request: bot {token} blocked"})
        return self._reply(200, {"ok": True, "result": {"message_id": len(self.server.owner.requests),  # type: ignore
                                                         "chat": {"id": body.get("chat_id")}, "text": text}})

    def _feishu(self, body, raw, mode):
        token = self.path.rsplit("/", 1)[1]
        if token != FEISHU_TOKEN:
            return self._reply(200, {"code": 19001, "msg": "param invalid: incoming webhook access token invalid"})
        if len(raw) > 20 * 1024 or not isinstance(body, dict) or body.get("msg_type") != "text" \
                or not (body.get("content") or {}).get("text"):
            return self._reply(400, {"code": 9499, "msg": "Bad Request", "data": {}})
        if self.server.owner.feishu_secret:            # type: ignore[attr-defined]
            stamp = str(body.get("timestamp") or "")
            fresh = stamp.isdigit() and abs(time.time() - int(stamp)) < 3600
            if not fresh or body.get("sign") != feishu_sign(stamp, self.server.owner.feishu_secret):  # type: ignore
                return self._reply(200, {"code": 19021, "data": {},
                                         "msg": "sign match fail or timestamp is not within one hour from current time"})
        if mode == "error":
            return self._reply(200, {"code": 19024, "data": {}, "msg": "Key Words Not Found"})
        if mode == "echo":
            return self._reply(200, {"code": 9499, "data": {}, "msg": f"token {token} is not allowed"})
        return self._reply(200, {"code": 0, "data": {}, "msg": "success"})

    def _discord(self, body, mode):
        parts = self.path.split("?")[0].strip("/").split("/")
        if parts[-2:] != [DISCORD_ID, DISCORD_TOKEN]:
            return self._reply(401, {"message": "Invalid Webhook Token", "code": 50027})
        content = (body or {}).get("content") or ""
        if not content or len(content) > 2000:
            return self._reply(400, {"message": "Invalid Form Body", "code": 50035})
        if mode == "error":
            return self._reply(429, {"message": "You are being rate limited.", "retry_after": 1.5, "global": False})
        if mode == "echo":
            return self._reply(400, {"message": f"webhook {DISCORD_TOKEN} disabled", "code": 50027})
        return self._reply(204)

    def _pushplus(self, body, mode):
        body = body or {}
        if body.get("token") != PUSHPLUS_TOKEN:
            return self._reply(200, {"code": 903, "msg": "无效的用户令牌", "data": None})
        if not body.get("content"):
            return self._reply(200, {"code": 999, "msg": "服务端验证错误：内容不能为空", "data": None})
        if mode == "error":
            return self._reply(200, {"code": 905, "msg": "账户未进行实名认证(实名认证后即可发送消息)", "data": None})
        if mode == "echo":
            return self._reply(200, {"code": 999, "msg": f"token {PUSHPLUS_TOKEN} 验证失败", "data": None})
        return self._reply(200, {"code": 200, "msg": "请求成功", "data": "fake-message-id"})


class FakeNotify:
    def __init__(self, port: int = 0, verbose: bool = False) -> None:
        self.requests: list[dict] = []
        self.mode = "ok"
        self.delay = 2.0
        self.feishu_secret = ""                       # 设了就要求飞书的请求带对签名
        self.verbose = verbose
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.owner = self                      # type: ignore[attr-defined]
        self.server.verbose = verbose                 # type: ignore[attr-defined]
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # 设置页里要填的
    def telegram(self) -> dict:
        return {"bot_token": TG_TOKEN, "chat_id": TG_CHAT, "api_base": self.url}

    def feishu(self, signed: bool = False) -> dict:
        values = {"webhook": f"{self.url}/open-apis/bot/v2/hook/{FEISHU_TOKEN}"}
        if signed:
            values["sign_secret"] = FEISHU_SECRET
        return values

    def discord(self) -> dict:
        return {"webhook": f"{self.url}/api/webhooks/{DISCORD_ID}/{DISCORD_TOKEN}"}

    def pushplus(self) -> dict:
        return {"token": PUSHPLUS_TOKEN, "api_base": self.url}


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8792
    fake = FakeNotify(port, verbose=True)
    fake.feishu_secret = FEISHU_SECRET if "--feishu-signed" in sys.argv else ""
    print(f"模拟的通知服务在 {fake.url}（只认下面这些假令牌；Ctrl+C 退出）", flush=True)
    print(f"  Telegram：机器人令牌 {TG_TOKEN}，chat_id {TG_CHAT}，接口地址 {fake.url}")
    print(f"  飞书：webhook 地址 {fake.feishu()['webhook']}" +
          (f"，签名密钥 {FEISHU_SECRET}" if fake.feishu_secret else "（没开签名校验；加 --feishu-signed 要求签名）"))
    print(f"  Discord：webhook 地址 {fake.discord()['webhook']}")
    print(f"  PushPlus：token {PUSHPLUS_TOKEN}，接口地址 {fake.url}", flush=True)
    try:
        fake.thread.join()
    except KeyboardInterrupt:
        fake.close()


if __name__ == "__main__":
    main()
