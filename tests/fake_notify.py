"""本机模拟的通知服务：Telegram、飞书、Discord、PushPlus、钉钉、企业微信六家的发消息接口，和一个收信的 SMTP 服务器
（FakeSMTP），测试和手工试「助手设置 → 通知」用。

只监听 127.0.0.1，照各家文档回成功或出错，收到的请求都记下来（路径、请求头、JSON）。
手工试：`.venv/bin/python -m tests.fake_notify 8792`，照它打印的地址和测试令牌在设置页里填（都是假的，只对它有效）；
SMTP 服务器在下一个端口（8793），不加密（只能这台电脑自己连，设置页里不出现这个选项，见 FakeSMTP 的说明）。

mode 决定回什么：
- ok（默认）：照文档回成功；令牌不对、内容为空、超长、飞书 / 钉钉签名不对、钉钉没带关键词时照文档回错；
- error：回一种常见的错（Telegram 找不到对话、飞书没有关键词、Discord 限流、PushPlus 没实名认证、钉钉和企业微信限流）；
- echo：回错，错误说明里原样带回收到的令牌（检查软件有没有给它打码）；
- redirect：回 302 让去 /elsewhere（软件不该跟过去）；
- slow：等 delay 秒再回成功（检查超时）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

TG_TOKEN = "123456789:AAtest-token-for-local-fake-only-xx"
TG_CHAT = "10001"
FEISHU_TOKEN = "fake0000feishu1111hook"
FEISHU_SECRET = "fakeSignSecret123"
DISCORD_ID = "112233445566778899"
DISCORD_TOKEN = "fake-discord-webhook-token-0123456789"
PUSHPLUS_TOKEN = "fakepushplustoken0123456789abcdef"
DINGTALK_TOKEN = "fakedingtalk0123456789abcdefaccesstoken"
DINGTALK_SECRET = "SECfakeDingtalkSignSecret0123456789"
WECOM_KEY = "693a91f6-fake-4bc4-97a0-0ec2wecomkey"
SMTP_USER = "sender@example.com"
SMTP_PASSWORD = "fake-smtp-app-password-0123"


def feishu_sign(stamp: str, secret: str) -> str:
    """飞书文档里的算法：timestamp + "\\n" + 密钥 当 HMAC-SHA256 的 key，对空串签名，再 base64。"""
    return base64.b64encode(hmac.new(f"{stamp}\n{secret}".encode("utf-8"), digestmod=hashlib.sha256).digest()).decode()


def dingtalk_sign(stamp: str, secret: str) -> str:
    """钉钉文档里的算法：timestamp + "\\n" + 密钥 用密钥做 HMAC-SHA256，再 base64（放进网址前还要 URL 编码）。"""
    return base64.b64encode(hmac.new(secret.encode("utf-8"), f"{stamp}\n{secret}".encode("utf-8"),
                                     digestmod=hashlib.sha256).digest()).decode()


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
        path = self.path.split("?")[0]
        if path == "/robot/send":
            return self._dingtalk(body, mode)
        if path == "/cgi-bin/webhook/send":
            return self._wecom(body, raw, mode)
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


    def _dingtalk(self, body, mode):
        owner = self.server.owner                      # type: ignore[attr-defined]
        query = parse_qs(urlsplit(self.path).query)    # parse_qs 把 URL 编码还原，签名比的是 base64 原文
        token = (query.get("access_token") or [""])[0]
        if token != DINGTALK_TOKEN:
            return self._reply(200, {"errcode": 300001, "errmsg": "token is not exist"})
        if not isinstance(body, dict) or body.get("msgtype") != "text" or not (body.get("text") or {}).get("content"):
            return self._reply(200, {"errcode": 40035, "errmsg": "缺少参数 json"})
        content = body["text"]["content"]
        if owner.dingtalk_secret:
            stamp = (query.get("timestamp") or [""])[0]
            fresh = stamp.isdigit() and abs(time.time() * 1000 - int(stamp)) < 3600 * 1000
            if not fresh or (query.get("sign") or [""])[0] != dingtalk_sign(stamp, owner.dingtalk_secret):
                return self._reply(200, {"errcode": 310000, "errmsg": "sign not match"})
        if owner.dingtalk_keyword and owner.dingtalk_keyword not in content:
            return self._reply(200, {"errcode": 310000, "errmsg": "keywords not in content"})
        if mode == "error":
            return self._reply(200, {"errcode": 410100, "errmsg": "send too fast"})
        if mode == "echo":
            return self._reply(200, {"errcode": 400101, "errmsg": f"access_token {token} not exist"})
        return self._reply(200, {"errcode": owner.dingtalk_ok_code, "errmsg": "ok"})

    def _wecom(self, body, raw, mode):
        key = (parse_qs(urlsplit(self.path).query).get("key") or [""])[0]
        if key != WECOM_KEY:
            return self._reply(200, {"errcode": 93000, "errmsg": "invalid webhook url"})
        if not isinstance(body, dict) or body.get("msgtype") != "text":
            return self._reply(200, {"errcode": 40008, "errmsg": "invalid message type"})
        content = (body.get("text") or {}).get("content") or ""
        if not content:
            return self._reply(200, {"errcode": 44004, "errmsg": "empty content"})
        if len(content.encode("utf-8")) > 2048:
            return self._reply(200, {"errcode": 45002, "errmsg": "content size out of limit"})
        if mode == "error":
            return self._reply(200, {"errcode": 45009, "errmsg": "api freq out of limit"})
        if mode == "echo":
            return self._reply(200, {"errcode": 93000, "errmsg": f"invalid webhook url, key {key}"})
        return self._reply(200, {"errcode": 0, "errmsg": "ok"})


class FakeNotify:
    def __init__(self, port: int = 0, verbose: bool = False) -> None:
        self.requests: list[dict] = []
        self.mode = "ok"
        self.delay = 2.0
        self.feishu_secret = ""                       # 设了就要求飞书的请求带对签名
        self.dingtalk_secret = ""                     # 设了就要求钉钉的请求带对加签
        self.dingtalk_keyword = ""                    # 设了就要求钉钉的消息里有这个关键词
        self.dingtalk_ok_code: object = 0             # 成功时回的 errcode（钉钉文档的示例里是字符串 "0"）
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

    def dingtalk(self, signed: bool = False, keyword: str = "") -> dict:
        values = {"webhook": f"{self.url}/robot/send?access_token={DINGTALK_TOKEN}"}
        if signed:
            values["sign_secret"] = DINGTALK_SECRET
        if keyword:
            values["keyword"] = keyword
        return values

    def wecom(self) -> dict:
        return {"webhook": f"{self.url}/cgi-bin/webhook/send?key={WECOM_KEY}"}


class _SMTPHandler(socketserver.StreamRequestHandler):
    """够 smtplib 用的一小段 ESMTP：EHLO / HELO、AUTH PLAIN / LOGIN、MAIL、RCPT、DATA、RSET、NOOP、QUIT。
    不会 TLS：STARTTLS 回 454（开了 starttls 才在 EHLO 里说自己支持，用来看软件会不会退回明文）。"""

    def say(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode("utf-8"))

    def read(self) -> str | None:
        line = self.rfile.readline(65536)
        return None if not line else line.decode("utf-8", "replace").rstrip("\r\n")

    def handle(self):
        try:
            self._serve()
        except OSError:                                # 对方先断开了（超时、握手失败的测试）：不往测试输出里打栈
            pass

    def _serve(self):  # noqa: C901 —— 一个一个命令照着回，拆开反而难看
        owner: FakeSMTP = self.server.owner            # type: ignore[attr-defined]
        if owner.mode == "slow":
            time.sleep(owner.delay)
        self.say("220 fake.local ESMTP FakeSMTP")
        authed, sender, rcpts = False, None, []
        while True:
            cmd = self.read()
            if cmd is None:
                return
            verb, _, arg = cmd.partition(" ")
            verb = verb.upper()
            owner.commands.append(verb)
            if verb in ("EHLO", "HELO"):
                owner.ehlo.append(arg)
                if verb == "HELO":
                    self.say("250 fake.local")
                    continue
                lines = ["fake.local", "AUTH PLAIN LOGIN", "8BITMIME", "SIZE 10485760"]
                if owner.starttls:
                    lines.append("STARTTLS")
                for k, text in enumerate(lines):
                    self.say(f"250{'-' if k < len(lines) - 1 else ' '}{text}")
            elif verb == "STARTTLS":
                self.say("454 4.7.0 TLS not available")
            elif verb == "AUTH":
                mech, _, initial = arg.partition(" ")
                if mech.upper() == "PLAIN":
                    if not initial:
                        self.say("334 ")
                        initial = self.read() or ""
                    try:
                        _, user, password = base64.b64decode(initial).decode("utf-8").split("\0")
                    except ValueError:
                        self.say("501 5.5.2 bad PLAIN")
                        continue
                elif mech.upper() == "LOGIN":
                    self.say("334 VXNlcm5hbWU6")
                    user = base64.b64decode(self.read() or "").decode("utf-8", "replace")
                    self.say("334 UGFzc3dvcmQ6")
                    password = base64.b64decode(self.read() or "").decode("utf-8", "replace")
                else:
                    self.say("504 5.5.4 mechanism not supported")
                    continue
                owner.logins.append(user)
                authed = user == SMTP_USER and password == SMTP_PASSWORD and owner.mode not in ("auth", "echo")
                if owner.mode == "echo":
                    self.say(f"535 5.7.8 password {password} rejected")
                    continue
                self.say("235 2.7.0 Authentication successful" if authed else "535 5.7.8 Authentication credentials invalid")
            elif verb == "MAIL":
                if not authed:
                    self.say("530 5.7.0 Authentication required")
                    continue
                sender, rcpts = arg.split(":", 1)[1].strip().split(" ")[0].strip("<>"), []
                self.say("250 2.1.0 OK")
            elif verb == "RCPT":
                addr = arg.split(":", 1)[1].strip().split(" ")[0].strip("<>")
                if "reject" in addr:
                    self.say("550 5.1.1 mailbox unavailable")
                    continue
                rcpts.append(addr)
                self.say("250 2.1.5 OK")
            elif verb == "DATA":
                if not rcpts:
                    self.say("503 5.5.1 no valid recipients")
                    continue
                self.say("354 End data with <CR><LF>.<CR><LF>")
                chunks = []
                while True:
                    line = self.rfile.readline(1 << 20)
                    if not line or line == b".\r\n":
                        break
                    chunks.append(line[1:] if line.startswith(b"..") else line)
                owner.messages.append({"from": sender, "to": list(rcpts), "data": b"".join(chunks)})
                self.say("250 2.0.0 queued")
            elif verb == "RSET":
                sender, rcpts = None, []
                self.say("250 2.0.0 OK")
            elif verb == "NOOP":
                self.say("250 2.0.0 OK")
            elif verb == "QUIT":
                self.say("221 2.0.0 Bye")
                return
            else:
                self.say("502 5.5.2 command not recognized")


class FakeSMTP:
    """本机收信的 SMTP 服务器（不加密，只有这台电脑自己连）。收到的信放在 messages（发件人、收件人、原文）。
    mode：ok（默认）；auth：登录一律回 535；echo：登录回 535，说明里原样带回收到的密码；slow：等 delay 秒再打招呼。starttls=True 时在 EHLO 里说支持 STARTTLS
    （真要升级时回 454，它不会 TLS）。"""

    def __init__(self, port: int = 0) -> None:
        self.messages: list[dict] = []
        self.logins: list[str] = []
        self.ehlo: list[str] = []
        self.commands: list[str] = []
        self.mode = "ok"
        self.delay = 2.0
        self.starttls = False
        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", port), _SMTPHandler)
        self.server.daemon_threads = True
        self.server.owner = self                       # type: ignore[attr-defined]
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def values(self, **extra) -> dict:
        """设置页里要填的（加密方式「不加密」只有发往这台电脑自己时才收）。"""
        return {"smtp_host": "127.0.0.1", "smtp_port": str(self.port), "security": "none", "username": SMTP_USER,
                "password": SMTP_PASSWORD, "to_addrs": "me@example.com", **extra}


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8792
    fake = FakeNotify(port, verbose=True)
    fake.feishu_secret = FEISHU_SECRET if "--feishu-signed" in sys.argv else ""
    fake.dingtalk_secret = DINGTALK_SECRET if "--dingtalk-signed" in sys.argv else ""
    smtp = FakeSMTP(port + 1)
    print(f"模拟的通知服务在 {fake.url}（只认下面这些假令牌；Ctrl+C 退出）", flush=True)
    print(f"  Telegram：机器人令牌 {TG_TOKEN}，chat_id {TG_CHAT}，接口地址 {fake.url}")
    print(f"  飞书：webhook 地址 {fake.feishu()['webhook']}" +
          (f"，签名密钥 {FEISHU_SECRET}" if fake.feishu_secret else "（没开签名校验；加 --feishu-signed 要求签名）"))
    print(f"  Discord：webhook 地址 {fake.discord()['webhook']}")
    print(f"  PushPlus：token {PUSHPLUS_TOKEN}，接口地址 {fake.url}")
    print(f"  钉钉：Webhook 地址 {fake.dingtalk()['webhook']}" +
          (f"，加签密钥 {DINGTALK_SECRET}" if fake.dingtalk_secret else "（没开加签；加 --dingtalk-signed 要求加签）"))
    print(f"  企业微信：Webhook 地址 {fake.wecom()['webhook']}")
    print(f"  邮件：SMTP 在 127.0.0.1:{smtp.port}（不加密，设置页里选不了，只能用测试或接口建这个渠道），"
          f"账号 {SMTP_USER}，密码 {SMTP_PASSWORD}", flush=True)
    try:
        fake.thread.join()
    except KeyboardInterrupt:
        fake.close()
        smtp.close()


if __name__ == "__main__":
    main()
