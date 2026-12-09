"""第 9 项：通知渠道——Telegram、飞书、Discord、PushPlus。

用户在「助手设置 → 通知」里加渠道；助手（send_notification 工具）、Bot、定时任务只能往这些配好的渠道发，
地址和密钥都不能由模型给（方案 8.10：向外发送的工具只发往用户自己配好的去处）。

- 存在 agent.db 的 notify_channels 表。密钥（Telegram 的机器人令牌、PushPlus 的 token、飞书和 Discord 的 webhook 地址
  ——地址里就带着令牌、飞书的签名密钥）只留在这台电脑上，接口只回打了码的样子（末四位）。
- 改了发往哪台主机（Telegram / PushPlus 的接口地址），密钥要重填：和 AI 接口同一条规矩，密钥只发往填它时的那个地址。
  飞书换了 webhook 地址，签名密钥要重填或者清空。
- 发送：只用 https（发往这台电脑自己的 http 除外，给本机的模拟服务用）；不跟随跳转；不读环境变量和 .netrc 里的凭据
  （requests 的 trust_env 关掉，代理按系统设置另外取）；连接 5 秒、读 10 秒超时；失败照实记下、照实返回
  （哪一家、HTTP 状态、服务商的错误码和说明），说明里不带密钥。
- 每次发送记一条（notify_log，最多留 500 条）。每个渠道每分钟最多发几条先在本机拦下（各家都限频，PushPlus 最严）。
- 各家接口照官方文档写（12-09 核对，出处在 docs/tx-agent-notes.md 第 9 节）。**没有连过真实的服务**，只对本机的模拟服务验证过。
- **订阅事件**（notify_subs）：渠道可以订图表警报触发了（可只订某只股票）、Bot 或群组跑完了、定时任务跑完了（可只订某一个、
  只订某几种结果）。事件来自模块的事件总线（chart.alert_fired、agent.run_finished）；在发事件的线程里只查表、排队，
  由一个后台线程依次发（最多排 200 条，再多的记一条没发），不拖住警报和 Bot。同一件事同一个渠道只发一次。订阅只能由用户
  在页面上改，助手没有改订阅的工具。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import queue
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable
from urllib.parse import urlsplit

import requests

from ...markets import CN_TZ
from ...store import new_id
from .catalog import Entry, own_runner
from .db import AgentDB, dumps, loads

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS notify_channels (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, config TEXT NOT NULL, secrets TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS notify_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, channel_id TEXT NOT NULL, channel_name TEXT NOT NULL,
    kind TEXT NOT NULL, origin TEXT NOT NULL, title TEXT NOT NULL, chars INTEGER NOT NULL, ok INTEGER NOT NULL,
    detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_notify_log_channel ON notify_log(channel_id, at);
CREATE TABLE IF NOT EXISTS notify_subs (
    id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, kind TEXT NOT NULL, filters TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL);
"""

TIMEOUT = (5.0, 10.0)           # 连接、读；通知是顺手的事，不能拖住一轮对话或一个定时任务
MAX_LOG = 500
MAX_CHANNELS = 30
MAX_NAME = 40
MAX_INPUT = 20_000              # 一次最多交来这么多字（再按各家的上限截）
DEFAULT_TITLE = "看盘助手"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
MASK = "••••"
MAX_SUBS = 100
QUEUE_LIMIT = 200               # 订阅的通知最多排这么多条等着发
SUB_TEXT_CHARS = 3500           # Bot 的结论、任务的结果最多带这么多字（各家再按自己的上限截）

SUB_KINDS = {                   # 渠道能订的事件：topic 是事件总线上的名字；Bot / 群组 / 定时任务跑完是同一个事件，按主人分
    "alert": {"label": "图表警报触发了", "topic": "chart.alert_fired", "owners": (),
              "help": "图表页设的警报每触发一次发一条；可以只订某一只股票的"},
    "bot": {"label": "Bot、群组跑完了", "topic": "agent.run_finished", "owners": ("bot", "group"),
            "help": "Bot 或群组每跑完一次发一条，带上它最后写的结论；可以只订某一个、只订某几种结果"},
    "task": {"label": "定时任务跑完了", "topic": "agent.run_finished", "owners": ("task",),
             "help": "定时任务本来就把结果发到它自己的渠道；这里是另外再发一份，比如只在没做成时提醒"},
}
RUN_STATES = {"done": "做完了", "failed": "没做成", "stopped": "被停下", "skipped": "没运行"}
DEFAULT_STATES = ("done", "failed", "stopped")      # "没运行"（没接模型、预算花完、关着）要自己勾：不然没接模型时每次到点都发
OWNER_LABELS = {"bot": "Bot", "group": "群组", "task": "定时任务"}


class NotifyError(ValueError):
    status = 400


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    help: str = ""
    secret: bool = False
    required: bool = True
    default: str = ""
    address: bool = False       # 决定发往哪台主机的那一项：改了它，别的密钥要重填


KINDS: dict[str, dict] = {
    "telegram": {
        "label": "Telegram",
        "fields": (
            Field("bot_token", "机器人令牌", "在 Telegram 里和 @BotFather 对话建好机器人后给的那串，形如 123456789:AA…",
                  secret=True),
            Field("chat_id", "chat_id", "收消息的对话：私聊、群是一串数字（群是负数），公开频道可以写 @频道名。"
                  "机器人要先在那个对话里（私聊要先给它发过一句）"),
            Field("api_base", "接口地址", "一般不用改；自己架了 Bot API 服务时填它的地址", required=False,
                  default="https://api.telegram.org", address=True),
        ),
        "per_minute": 20,
        "note": "按纯文字发（不解析 Markdown），一条最多 4096 字，超了截断并注明。",
    },
    "feishu": {
        "label": "飞书",
        "fields": (
            Field("webhook", "webhook 地址", "群设置 → 群机器人 → 添加机器人 → 自定义机器人，复制它给的地址", secret=True,
                  address=True),
            Field("sign_secret", "签名密钥", "机器人的安全设置里开了「签名校验」才填；开了「自定义关键词」的，"
                  "消息里要带关键词才发得出去", secret=True, required=False),
        ),
        "per_minute": 60,
        "note": "按文字消息发，请求体不超过 20 KB（超了截断并注明）；飞书限每分钟 100 条、每秒 5 条。",
    },
    "discord": {
        "label": "Discord",
        "fields": (
            Field("webhook", "webhook 地址", "频道设置 → 整合 → Webhook → 新 Webhook，复制它的网址", secret=True,
                  address=True),
        ),
        "per_minute": 20,
        "note": "一条最多 2000 字，超了截断并注明；消息里的 @everyone、@某人不会真的提醒人。",
    },
    "pushplus": {
        "label": "PushPlus",
        "fields": (
            Field("token", "token", "在 PushPlus 官网登录后，「一对一消息」里的用户 token", secret=True),
            Field("api_base", "接口地址", "一般不用改", required=False, default="https://www.pushplus.plus", address=True),
        ),
        "per_minute": 5,
        "note": "标题最多 100 字、内容最多 2 万字；PushPlus 限每分钟 5 条、同样的内容每小时 3 条，"
                "没实名认证的账号发不出去。它回「成功」只说明请求收下了，送没送到要在它的发送记录里看。",
    },
}

TELEGRAM_TOKEN = re.compile(r"^\d{3,20}:[A-Za-z0-9_-]{20,100}$")
TELEGRAM_CHAT = re.compile(r"^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,64})$")
FEISHU_PATH = re.compile(r"^/open-apis/bot/v2/hook/[A-Za-z0-9_-]{8,128}$")
DISCORD_PATH = re.compile(r"^/api(/v\d{1,2})?/webhooks/\d{5,30}/[A-Za-z0-9_.-]{20,200}$")
PLAIN_SECRET = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

FEISHU_HINTS = {          # 飞书自定义机器人文档里列的错误码
    9499: "请求格式不对",
    19021: "签名不对，或者这台电脑的时间和飞书差了一小时以上：核对签名密钥和系统时间",
    19022: "这台电脑的 IP 不在机器人的 IP 白名单里",
    19024: "消息里没有机器人安全设置要求的关键词",
    11232: "发得太频繁，被飞书限流了",
}
PUSHPLUS_HINTS = {        # PushPlus 文档的返回码
    903: "token 不对：到 PushPlus 官网核对",
    905: "PushPlus 账号还没实名认证，实名认证后才能发",
    888: "PushPlus 的积分不够",
    900: "PushPlus 账号被限制了（请求太多）",
}


# ------------------------------------------------------------------ 校验 ----

def check_url(raw: Any, what: str) -> str:
    """https 网址（发往这台电脑自己的可以用 http）。不许带用户名密码、#片段、空白。"""
    text = str(raw or "").strip()
    if not text or len(text) > 500 or any(c.isspace() for c in text):
        raise NotifyError(f"{what}要填完整的网址（https:// 开头），最长 500 个字符")
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        parts.port                                             # 端口写错会在这里报 ValueError
    except ValueError:
        raise NotifyError(f"{what}不是一个能用的网址") from None
    if parts.scheme not in ("https", "http") or not host:
        raise NotifyError(f"{what}要填完整的网址（https:// 开头）")
    if parts.scheme == "http" and host not in LOOPBACK:
        raise NotifyError(f"{what}要用 https；只有发往这台电脑自己（127.0.0.1、localhost）的才能用 http")
    if parts.username or parts.password or "@" in parts.netloc:
        raise NotifyError(f"{what}里不能带用户名和密码")
    if parts.fragment:
        raise NotifyError(f"{what}里不能有 # 后面的部分")
    return text


def _base(raw: Any, what: str) -> str:
    text = check_url(raw, what).rstrip("/")
    parts = urlsplit(text)
    if parts.path or parts.query:
        raise NotifyError(f"{what}只填协议和主机（比如 https://api.telegram.org），后面不带路径")
    return text


def _validate(kind: str, key: str, value: str) -> str:
    if kind == "telegram" and key == "bot_token" and not TELEGRAM_TOKEN.match(value):
        raise NotifyError("机器人令牌的样子不对：应该是「一串数字:一串字母数字」，从 @BotFather 那里原样复制")
    if kind == "telegram" and key == "chat_id" and not TELEGRAM_CHAT.match(value):
        raise NotifyError("chat_id 要么是一串数字（群是负数），要么是 @频道名")
    if key == "api_base":
        return _base(value, "接口地址")
    if kind == "feishu" and key == "webhook":
        url = check_url(value, "webhook 地址")
        parts = urlsplit(url)
        if not FEISHU_PATH.match(parts.path) or parts.query:
            raise NotifyError("飞书的 webhook 地址应该形如 https://open.feishu.cn/open-apis/bot/v2/hook/一串字符")
        return url
    if kind == "discord" and key == "webhook":
        url = check_url(value, "webhook 地址")
        parts = urlsplit(url)
        if not DISCORD_PATH.match(parts.path.rstrip("/")) or parts.query:
            raise NotifyError("Discord 的 webhook 地址应该形如 https://discord.com/api/webhooks/一串数字/一串字符")
        return url
    if key in ("sign_secret", "token") and not PLAIN_SECRET.match(value):
        raise NotifyError("这一项只能有字母、数字、下划线、减号，8 到 128 个字符：原样复制，别带空格")
    return value


def mask(value: str) -> str:
    value = str(value or "")
    if not value:
        return ""
    return MASK + value[-4:] if len(value) > 10 else MASK


def mask_url(url: str) -> str:
    """webhook 地址：主机和路径前面照给，最后一段（令牌）打码；Discord 前面那段编号也打码。"""
    parts = urlsplit(url)
    segs = parts.path.rstrip("/").split("/")
    segs[-1] = mask(segs[-1])
    if len(segs) >= 2 and segs[-2].isdigit():
        segs[-2] = mask(segs[-2])
    return f"{parts.scheme}://{parts.netloc}{'/'.join(segs)}"


# ------------------------------------------------------------------ 发送 ----

def _utf16_cut(text: str, limit: int, note: str) -> tuple[str, bool]:
    """按 UTF-16 的长度截（Telegram、Discord 数字数的口径不一，按大的算，宁可少放几个字）。"""
    if len(text.encode("utf-16-le")) // 2 <= limit:
        return text, False
    keep = max(limit - len(note) - 2, 0)
    out, used = [], 0
    for ch in text:
        size = 2 if ord(ch) > 0xFFFF else 1
        if used + size > keep:
            break
        out.append(ch)
        used += size
    return "".join(out).rstrip() + "\n" + note, True


def _bytes_cut(text: str, limit: int, note: str) -> tuple[str, bool]:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text, False
    keep = data[:max(limit - len(note.encode("utf-8")) - 2, 0)].decode("utf-8", errors="ignore")
    return keep.rstrip() + "\n" + note, True


def _cut_note(total: int) -> str:
    return f"……（太长，后面略去；全文 {total} 字）"


def _payload(kind: str, config: dict, secrets: dict, title: str, text: str) -> tuple[str, dict, bool]:
    """(要发往的网址, 请求体, 是否截断)。"""
    whole = f"{title}\n\n{text}" if title else text
    note = _cut_note(len(whole))
    if kind == "telegram":
        body_text, cut = _utf16_cut(whole, 4096, note)
        base = config.get("api_base") or "https://api.telegram.org"
        return f"{base}/bot{secrets['bot_token']}/sendMessage", {"chat_id": config["chat_id"], "text": body_text}, cut
    if kind == "feishu":
        body_text, cut = _bytes_cut(whole, 18_000, note)          # 整个请求体限 20 KB，留出外面的字段
        body: dict = {"msg_type": "text", "content": {"text": body_text}}
        if secrets.get("sign_secret"):
            stamp = str(int(time.time()))
            key = f"{stamp}\n{secrets['sign_secret']}".encode("utf-8")
            body = {"timestamp": stamp, "sign": base64.b64encode(hmac.new(key, digestmod=hashlib.sha256).digest()).decode(),
                    **body}
        return secrets["webhook"], body, cut
    if kind == "discord":
        body_text, cut = _utf16_cut(whole, 2000, note)
        return secrets["webhook"], {"content": body_text, "allowed_mentions": {"parse": []}}, cut
    # pushplus
    short_title = (title or DEFAULT_TITLE)[:100]
    content, cut = _utf16_cut(text or title, 20_000, _cut_note(len(text or title)))
    base = config.get("api_base") or "https://www.pushplus.plus"
    return f"{base}/send", {"token": secrets["token"], "title": short_title, "content": content, "template": "txt"}, cut


def _post(url: str, body: dict) -> requests.Response:
    """发一次：不跟随跳转，不读环境变量 / .netrc 里的凭据；代理照系统设置（发往这台电脑自己的不走代理）。"""
    host = (urlsplit(url).hostname or "").lower()
    proxies = {} if host in LOOPBACK else requests.utils.get_environ_proxies(url)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    with requests.Session() as session:
        session.trust_env = False
        return session.post(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"},
                            timeout=TIMEOUT, allow_redirects=False, proxies=proxies)


def _json(resp: requests.Response) -> dict:
    try:
        value = resp.json()
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def outcome(kind: str, resp: requests.Response) -> tuple[bool, str]:
    """按各家的文档判断发成没有，返回 (成没成, 给人看的说明)。"""
    status = resp.status_code
    if 300 <= status < 400:
        return False, f"服务商要求跳转到别的地址（HTTP {status}），没有跟过去：通知只发往你填的那个地址"
    body = _json(resp)
    label = KINDS[kind]["label"]
    if kind == "telegram":
        if status == 200 and body.get("ok") is True:
            return True, "已发送"
        wait = (body.get("parameters") or {}).get("retry_after") if isinstance(body.get("parameters"), dict) else None
        detail = f"Telegram 回了错误 {body.get('error_code') or status}：{body.get('description') or '没有说明'}"
        return False, detail + (f"（要等 {wait} 秒再发）" if wait else "")
    if kind == "feishu":
        code = body.get("code", body.get("StatusCode"))
        if status == 200 and code == 0:
            return True, "已发送"
        hint = FEISHU_HINTS.get(code if isinstance(code, int) else -1, "")
        message = body.get("msg") or body.get("StatusMessage") or "没有说明"
        return False, f"飞书回了错误 {code if code is not None else f'HTTP {status}'}：{message}" + (f"（{hint}）" if hint else "")
    if kind == "discord":
        if status in (200, 204):
            return True, "已发送"
        wait = body.get("retry_after")
        detail = f"Discord 回了错误（HTTP {status}"
        detail += f"，代码 {body['code']}）" if body.get("code") is not None else "）"
        return False, detail + f"：{body.get('message') or '没有说明'}" + (f"（要等 {wait} 秒再发）" if wait else "")
    code = body.get("code")
    if status == 200 and code == 200:
        return True, "PushPlus 收下了（它只说明请求收下了，送没送到要在 PushPlus 的发送记录里看）"
    hint = PUSHPLUS_HINTS.get(code if isinstance(code, int) else -1, "")
    return False, (f"{label} 回了错误 {code if code is not None else f'HTTP {status}'}：{body.get('msg') or '没有说明'}"
                   + (f"（{hint}）" if hint else ""))


def _failure(exc: Exception, url: str) -> str:
    """请求没发成的说明。不用异常自己的文字：requests 的报错里带着整个网址，网址里有令牌。"""
    host = urlsplit(url).hostname or "那台主机"
    if isinstance(exc, requests.Timeout):
        return f"{host} 在 {TIMEOUT[0]:g} 秒内连不上或 {TIMEOUT[1]:g} 秒内没回应，算没发成"
    if isinstance(exc, requests.exceptions.SSLError):
        return f"和 {host} 的 https 证书校验没通过，没有发"
    if isinstance(exc, requests.ConnectionError):
        return f"连不上 {host}（网络不通、被墙，或者地址填错了）"
    return f"请求没发出去（{type(exc).__name__}）"


def _scrub(text: str, secrets: dict) -> str:
    """服务商的说明里万一带回了密钥（或 webhook 里的令牌），换成打码的样子。"""
    for value in secrets.values():
        value = str(value or "")
        pieces = [value] + ([urlsplit(value).path.rstrip("/").rpartition("/")[2]] if "://" in value else [])
        for piece in pieces:
            if len(piece) >= 6:
                text = text.replace(piece, mask(piece))
    return text[:400]


# ------------------------------------------------------------------ 订阅 ----

SYMBOL = re.compile(r"^[A-Z0-9.]{1,20}$")


def clean_filters(kind: str, raw: Any) -> dict:
    """订阅的过滤条件。alert：symbol（不填 = 所有警报）；bot / task：owner_id（不填 = 所有）、states（默认做完了、没做成、被停下）。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise NotifyError("过滤条件不对")
    allowed = {"symbol"} if kind == "alert" else {"owner_id", "states"}
    extra = sorted(set(raw) - allowed)
    if extra:
        raise NotifyError(f"不认识的过滤条件：{'、'.join(map(str, extra))}")
    out: dict = {}
    if kind == "alert":
        symbol = str(raw.get("symbol") or "").strip().upper()
        if symbol:
            if not SYMBOL.match(symbol):
                raise NotifyError("股票代码只能是字母、数字和点，最长 20 位")
            out["symbol"] = symbol
        return out
    oid = str(raw.get("owner_id") or "").strip()
    if oid:
        if len(oid) > 40:
            raise NotifyError("编号太长")
        out["owner_id"] = oid
    states = raw.get("states")
    if states is None:
        states = list(DEFAULT_STATES)
    if not isinstance(states, list) or not states or any(x not in RUN_STATES for x in states):
        raise NotifyError("结果只能从 " + "、".join(f"{k}（{v}）" for k, v in RUN_STATES.items()) + " 里选，至少选一种")
    out["states"] = [k for k in RUN_STATES if k in states]
    return out


def sub_matches(kind: str, filters: dict, payload: dict) -> bool:
    if kind == "alert":
        want = filters.get("symbol")
        got = str(payload.get("symbol") or "").strip().upper()
        return not want or got == want or got.split(".")[0] == want      # 600519 和 600519.SH 都算对上
    if payload.get("owner_kind") not in SUB_KINDS[kind]["owners"]:
        return False
    if filters.get("owner_id") and str(payload.get("owner_id") or "") != filters["owner_id"]:
        return False
    return payload.get("state") in (filters.get("states") or DEFAULT_STATES)


def describe_sub(kind: str, filters: dict) -> str:
    if kind == "alert":
        return f"{filters['symbol']} 的图表警报触发时" if filters.get("symbol") else "任何一个图表警报触发时"
    who = "这一个" if filters.get("owner_id") else "任何一个"
    what = " Bot 或群组" if kind == "bot" else "定时任务"
    states = "、".join(RUN_STATES[x] for x in filters.get("states") or DEFAULT_STATES)
    return f"{who}{what}跑完、结果是{states}时"


def _number(v: Any) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{x:.4f}".rstrip("0").rstrip(".") if abs(x) < 1 else f"{x:.2f}"


def _clock(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts), CN_TZ).strftime("%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def sub_message(kind: str, payload: dict) -> tuple[str, str, str]:
    """一件事整理成（标题、正文、记录里的来源）。字段照事件给的写，不加判断。"""
    if kind == "alert":
        stock = str(payload.get("stock") or payload.get("symbol") or "").strip()
        alert = str(payload.get("alert") or "").strip()
        title = f"图表警报：{stock}" + (f"（{alert}）" if alert else "")
        lines = [" ".join(x for x in (stock, str(payload.get("symbol") or "")) if x)]
        if payload.get("message"):
            lines.append(str(payload["message"]))
        if payload.get("price") is not None:
            lines.append(f"价格 {_number(payload['price'])}")
        if payload.get("period"):
            lines.append(f"周期 {payload['period']}" + (f"，K 线 {payload['bar']}" if payload.get("bar") else ""))
        when = _clock(payload.get("fired_at"))
        if when:
            lines.append(f"触发时间 {when}（北京时间）")
        return title, "\n".join(x for x in lines if x), "订阅：图表警报"
    who = OWNER_LABELS.get(str(payload.get("owner_kind")), "")
    name = str(payload.get("owner_name") or "")
    state = RUN_STATES.get(str(payload.get("state")), str(payload.get("state") or ""))
    head = str(payload.get("cause") or "") + (f"：{payload['detail']}" if payload.get("detail") else "")
    result = str(payload.get("result") or "").strip()
    if len(result) > SUB_TEXT_CHARS:
        result = result[:SUB_TEXT_CHARS] + f"……（后面还有 {len(result) - SUB_TEXT_CHARS} 字，在软件的运行记录里看）"
    text = "\n\n".join(x for x in (head, result) if x) or state
    return f"{who}「{name}」{state}", text, f"订阅：{who}「{name}」"[:60]


# ------------------------------------------------------------------ 渠道 ----

class Notifier:
    def __init__(self, db: AgentDB, post: Callable[[str, dict], requests.Response] | None = None) -> None:
        self.db = db
        db.script(SCHEMA)
        self._post = post or _post
        self._lock = threading.Lock()
        self._recent: dict[str, deque] = {}
        self._jobs: queue.Queue = queue.Queue(QUEUE_LIMIT)   # 订阅的通知：(渠道, 标题, 正文, 来源)
        self._worker: threading.Thread | None = None
        self._worker_lock = threading.Lock()
        self._closed = False

    # --------------------------------------------------------- 给页面看的 ----
    @staticmethod
    def kinds() -> list[dict]:
        return [{"kind": k, "label": v["label"], "note": v["note"], "per_minute": v["per_minute"],
                 "fields": [{"key": f.key, "label": f.label, "help": f.help, "secret": f.secret, "required": f.required,
                             "default": f.default} for f in v["fields"]]}
                for k, v in KINDS.items()]

    def _row(self, cid: str) -> dict | None:
        return self.db.one("SELECT * FROM notify_channels WHERE id=?", (str(cid)[:40],))

    def _public(self, row: dict) -> dict:
        kind = KINDS[row["kind"]]
        config, secrets = loads(row["config"], {}), loads(row["secrets"], {})
        fields = {}
        for f in kind["fields"]:
            if f.secret:
                value = secrets.get(f.key) or ""
                fields[f.key] = (mask_url(value) if value and f.key == "webhook" else mask(value))
            else:
                fields[f.key] = config.get(f.key) or f.default
        last = self.db.one("SELECT at, ok, detail FROM notify_log WHERE channel_id=? ORDER BY id DESC LIMIT 1",
                           (row["id"],))
        return {"id": row["id"], "kind": row["kind"], "kind_label": kind["label"], "name": row["name"],
                "enabled": bool(row["enabled"]), "fields": fields,
                "secrets_set": {f.key: bool(secrets.get(f.key)) for f in kind["fields"] if f.secret},
                "created_at": row["created_at"], "updated_at": row["updated_at"],
                "last": {"at": last["at"], "ok": bool(last["ok"]), "detail": last["detail"]} if last else None}

    def channels(self) -> list[dict]:
        return [self._public(r) for r in self.db.all("SELECT * FROM notify_channels ORDER BY created_at")]

    def channel(self, cid: str) -> dict:
        row = self._row(cid)
        if row is None:
            raise NotifyError("没有这个通知渠道")
        return self._public(row)

    # ---------------------------------------------------------------- 改 ----
    def _name(self, raw: Any, skip: str = "") -> str:
        name = " ".join(str(raw or "").split())
        if not name or len(name) > MAX_NAME:
            raise NotifyError(f"渠道的名字不能为空，最长 {MAX_NAME} 个字")
        for row in self.db.all("SELECT id, name FROM notify_channels"):
            if row["id"] != skip and row["name"].casefold() == name.casefold():
                raise NotifyError(f"已经有一个叫「{name}」的渠道了，换个名字（助手按名字找渠道）")
        return name

    def create(self, kind: Any, name: Any, values: dict | None) -> dict:
        if kind not in KINDS:
            raise NotifyError("渠道类型只能是 " + "、".join(f"{k}（{v['label']}）" for k, v in KINDS.items()))
        count = self.db.one("SELECT COUNT(*) AS n FROM notify_channels")
        if count and count["n"] >= MAX_CHANNELS:
            raise NotifyError(f"最多 {MAX_CHANNELS} 个通知渠道")
        name = self._name(name)
        config, secrets = {}, {}
        values = values or {}
        for f in KINDS[kind]["fields"]:
            raw = str(values.get(f.key) or "").strip()
            if not raw:
                if f.required:
                    raise NotifyError(f"「{f.label}」要填")
                if not f.secret and f.default:
                    config[f.key] = f.default
                continue
            (secrets if f.secret else config)[f.key] = _validate(kind, f.key, raw)
        now = time.time()
        cid = new_id()
        self.db.run("INSERT INTO notify_channels VALUES (?,?,?,?,?,?,?,?)",
                    (cid, kind, name, dumps(config), dumps(secrets), 1, now, now))
        return self.channel(cid)

    def update(self, cid: str, *, name: Any = None, enabled: bool | None = None, values: dict | None = None) -> dict:
        """values 里：没给（None）= 不改；空字符串 = 清空（必填的不能清）；别的 = 换成它。
        改了地址（Telegram / PushPlus 的接口地址、飞书和 Discord 的 webhook），别的密钥没有一起重填的，不让改。"""
        row = self._row(cid)
        if row is None:
            raise NotifyError("没有这个通知渠道")
        kind = row["kind"]
        config, secrets = loads(row["config"], {}), loads(row["secrets"], {})
        given = {k: v for k, v in (values or {}).items() if v is not None}
        moved = False
        new_config, new_secrets = dict(config), dict(secrets)
        for f in KINDS[kind]["fields"]:
            if f.key not in given:
                continue
            raw = str(given[f.key]).strip()
            store = new_secrets if f.secret else new_config
            if not raw:
                if f.required:
                    raise NotifyError(f"「{f.label}」不能清空")
                store.pop(f.key, None)
                if not f.secret and f.default:
                    store[f.key] = f.default
            else:
                store[f.key] = _validate(kind, f.key, raw)
            old = (secrets if f.secret else config).get(f.key) or (f.default if not f.secret else "")
            if f.address and (store.get(f.key) or "") != (old or ""):
                moved = True
        if moved:
            stale = [f.label for f in KINDS[kind]["fields"]
                     if f.secret and not f.address and secrets.get(f.key) and f.key not in given]
            if stale:
                raise NotifyError(f"改了地址，「{'」「'.join(stale)}」要重新填（密钥只发往填它时的那个地址）；"
                                  "用不着的就填空清掉")
        sets, args = ["config=?", "secrets=?", "updated_at=?"], [dumps(new_config), dumps(new_secrets), time.time()]
        if name is not None:
            sets.append("name=?")
            args.append(self._name(name, skip=row["id"]))
        if enabled is not None:
            sets.append("enabled=?")
            args.append(1 if enabled else 0)
        self.db.run(f"UPDATE notify_channels SET {', '.join(sets)} WHERE id=?", (*args, row["id"]))
        return self.channel(row["id"])

    def delete(self, cid: str) -> bool:
        with self._lock:
            self._recent.pop(str(cid), None)
        self.db.run("DELETE FROM notify_subs WHERE channel_id=?", (str(cid)[:40],))
        return self.db.run("DELETE FROM notify_channels WHERE id=?", (str(cid)[:40],)) > 0

    def find(self, ref: Any) -> dict:
        """按编号或名字找渠道（给助手和 Bot 用）。"""
        key = " ".join(str(ref or "").split())
        row = self._row(key) if key else None
        if row is None and key:
            row = next((r for r in self.db.all("SELECT * FROM notify_channels")
                        if r["name"].casefold() == key.casefold()), None)
        if row is None:
            names = "、".join(f"「{r['name']}」" for r in self.db.all("SELECT name FROM notify_channels")) or "（还没有配）"
            raise NotifyError(f"没有叫「{key}」的通知渠道。用户配好的有：{names}。渠道只能由用户在「助手设置 → 通知」里加")
        return row

    # ---------------------------------------------------------------- 发 ----
    def _throttle(self, row: dict, now: float) -> str:
        limit = KINDS[row["kind"]]["per_minute"]
        with self._lock:
            recent = self._recent.setdefault(row["id"], deque())
            while recent and now - recent[0] >= 60:
                recent.popleft()
            if len(recent) >= limit:
                return (f"「{row['name']}」一分钟内已经发了 {len(recent)} 条，{KINDS[row['kind']]['label']} 这类渠道"
                        f"在这里限每分钟 {limit} 条，这条没发")
            recent.append(now)
        return ""

    def send(self, ref: Any, text: Any, title: Any = "", *, origin: str = "助手") -> dict:
        """发一条。渠道不存在、关着、内容为空抛 NotifyError；发没发成都记一条、照实返回（ok、detail）。"""
        row = self.find(ref)
        text = str(text or "").strip()
        title = " ".join(str(title or "").split())[:100]
        if not text and not title:
            raise NotifyError("通知内容不能为空")
        if len(text) > MAX_INPUT:
            raise NotifyError(f"通知内容最多 {MAX_INPUT} 字，这条有 {len(text)} 字")
        if not row["enabled"]:
            raise NotifyError(f"「{row['name']}」这个渠道被用户关掉了，没有发")
        now = time.time()
        busy = self._throttle(row, now)
        if busy:
            return self._log(row, origin, title, text, False, busy, now)
        config, secrets = loads(row["config"], {}), loads(row["secrets"], {})
        url, body, cut = _payload(row["kind"], config, secrets, title, text)
        try:
            resp = self._post(url, body)
        except requests.RequestException as exc:
            return self._log(row, origin, title, text, False, _failure(exc, url), now)
        try:
            ok, detail = outcome(row["kind"], resp)
        finally:
            resp.close()
        if ok and cut:
            detail += "；内容太长，按这家的上限截断了"
        return self._log(row, origin, title, text, ok, _scrub(detail, secrets), now)

    def test(self, cid: str) -> dict:
        row = self._row(cid)
        if row is None:
            raise NotifyError("没有这个通知渠道")
        return self.send(row["id"], "这是看盘助手发的测试通知。收到这条，说明这个渠道配好了。", "测试通知", origin="测试")

    def _log(self, row: dict, origin: str, title: str, text: str, ok: bool, detail: str, at: float) -> dict:
        self.db.run("INSERT INTO notify_log(at, channel_id, channel_name, kind, origin, title, chars, ok, detail) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (at, row["id"], row["name"], row["kind"], str(origin or "")[:60], title, len(text), 1 if ok else 0,
                     detail))
        self.db.run("DELETE FROM notify_log WHERE id <= (SELECT id FROM notify_log ORDER BY id DESC LIMIT 1 OFFSET ?)",
                    (MAX_LOG,))
        return {"ok": ok, "channel": row["name"], "channel_id": row["id"], "kind": row["kind"], "detail": detail}

    def log(self, limit: int = 100, channel_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM notify_log", ()
        if channel_id:
            sql, args = sql + " WHERE channel_id=?", (str(channel_id)[:40],)
        rows = self.db.all(sql + " ORDER BY id DESC LIMIT ?", (*args, max(1, min(int(limit), MAX_LOG))))
        return [{**r, "ok": bool(r["ok"])} for r in rows]

    # ---------------------------------------------------------------- 订阅 ----
    @staticmethod
    def sub_kinds() -> list[dict]:
        return [{"kind": k, "label": v["label"], "help": v["help"]} for k, v in SUB_KINDS.items()]

    def _sub_view(self, row: dict) -> dict:
        filters = loads(row["filters"], {})
        channel = self._row(row["channel_id"])
        return {"id": row["id"], "channel_id": row["channel_id"], "channel_name": channel["name"] if channel else "",
                "kind": row["kind"], "kind_label": SUB_KINDS[row["kind"]]["label"], "filters": filters,
                "text": describe_sub(row["kind"], filters), "enabled": bool(row["enabled"]),
                "created_at": row["created_at"]}

    def subscriptions(self, channel_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM notify_subs", ()
        if channel_id:
            sql, args = sql + " WHERE channel_id=?", (str(channel_id)[:40],)
        return [self._sub_view(r) for r in self.db.all(sql + " ORDER BY created_at, rowid", args)
                if r["kind"] in SUB_KINDS]

    def _sub_row(self, sid: str) -> dict:
        row = self.db.one("SELECT * FROM notify_subs WHERE id=?", (str(sid)[:40],))
        if row is None:
            raise NotifyError("没有这个订阅")
        return row

    def _same_sub(self, channel_id: str, kind: str, filters: dict, skip: str = "") -> bool:
        return any(r["id"] != skip and loads(r["filters"], {}) == filters for r in self.db.all(
            "SELECT id, filters FROM notify_subs WHERE channel_id=? AND kind=?", (channel_id, kind)))

    def subscribe(self, channel: Any, kind: Any, filters: Any = None, enabled: bool = True) -> dict:
        row = self.find(channel)
        if kind not in SUB_KINDS:
            raise NotifyError("能订的只有 " + "、".join(f"{k}（{v['label']}）" for k, v in SUB_KINDS.items()))
        count = self.db.one("SELECT COUNT(*) AS n FROM notify_subs")
        if count and count["n"] >= MAX_SUBS:
            raise NotifyError(f"最多 {MAX_SUBS} 条订阅")
        clean = clean_filters(kind, filters)
        if self._same_sub(row["id"], kind, clean):
            raise NotifyError(f"「{row['name']}」已经订了一样的")
        sid = new_id()
        self.db.run("INSERT INTO notify_subs VALUES (?,?,?,?,?,?)",
                    (sid, row["id"], kind, dumps(clean), 1 if enabled else 0, time.time()))
        return self._sub_view(self._sub_row(sid))

    def update_subscription(self, sid: str, *, filters: Any = None, enabled: bool | None = None) -> dict:
        row = self._sub_row(sid)
        if filters is not None:
            clean = clean_filters(row["kind"], filters)
            if self._same_sub(row["channel_id"], row["kind"], clean, skip=row["id"]):
                raise NotifyError("这个渠道已经订了一样的")
            self.db.run("UPDATE notify_subs SET filters=? WHERE id=?", (dumps(clean), row["id"]))
        if enabled is not None:
            self.db.run("UPDATE notify_subs SET enabled=? WHERE id=?", (1 if enabled else 0, row["id"]))
        return self._sub_view(self._sub_row(row["id"]))

    def unsubscribe(self, sid: str) -> bool:
        return self.db.run("DELETE FROM notify_subs WHERE id=?", (str(sid)[:40],)) > 0

    def drop_owner(self, owner_id: str) -> int:
        """Bot、群组、定时任务删掉时，只订它的那几条一起删。"""
        gone = [r["id"] for r in self.db.all("SELECT id, filters FROM notify_subs WHERE kind IN ('bot', 'task')")
                if loads(r["filters"], {}).get("owner_id") == owner_id]
        for sid in gone:
            self.db.run("DELETE FROM notify_subs WHERE id=?", (sid,))
        return len(gone)

    def on_event(self, topic: str, payload: Any) -> int:
        """事件总线上的事：对得上的订阅排进队列（在发事件的线程里，只查表、不发）。返回排了几条。"""
        kinds = [k for k, v in SUB_KINDS.items() if v["topic"] == topic]
        if not kinds or not isinstance(payload, dict) or self._closed:
            return 0
        rows = self.db.all(
            "SELECT s.* FROM notify_subs s JOIN notify_channels c ON c.id = s.channel_id "
            f"WHERE s.enabled=1 AND c.enabled=1 AND s.kind IN ({','.join('?' * len(kinds))}) "
            "ORDER BY s.created_at, s.rowid", tuple(kinds))
        queued, seen = 0, set()
        for row in rows:
            if row["channel_id"] in seen or not sub_matches(row["kind"], loads(row["filters"], {}), payload):
                continue
            seen.add(row["channel_id"])                              # 同一件事同一个渠道只发一次
            title, text, origin = sub_message(row["kind"], payload)
            if self._queue((row["channel_id"], title, text, origin)):
                queued += 1
        return queued

    def _queue(self, job: tuple) -> bool:
        try:
            self._jobs.put_nowait(job)
        except queue.Full:
            row = self._row(job[0])
            if row is not None:
                self._log(row, job[3], job[1], job[2], False, f"等着发的通知超过 {QUEUE_LIMIT} 条，这条没发", time.time())
            return False
        with self._worker_lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._drain, name="agent-notify", daemon=True)
                self._worker.start()
        return True

    def _drain(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                if job is None:
                    return
                channel_id, title, text, origin = job
                try:
                    self.send(channel_id, text, title, origin=origin)
                except NotifyError:                                  # 排队的时候渠道被删了、被关了
                    pass
                except Exception:                                    # noqa: BLE001 —— 一条出错不影响后面的
                    log.exception("订阅的通知没发出去")
            finally:
                self._jobs.task_done()

    def flush(self, timeout: float = 10.0) -> bool:
        """等排着的订阅通知发完（测试用）。"""
        deadline = time.time() + timeout
        while self._jobs.unfinished_tasks and time.time() < deadline:
            time.sleep(0.02)
        return not self._jobs.unfinished_tasks

    def close(self) -> None:
        self._closed = True
        with self._worker_lock:
            worker = self._worker
        if worker is not None and worker.is_alive():
            try:
                self._jobs.put_nowait(None)
            except queue.Full:
                return
            worker.join(timeout=2)

    # ---------------------------------------------------------------- 工具 ----
    def tools(self) -> list[Entry]:
        def listing(args: dict) -> dict:
            items = [{"name": c["name"], "id": c["id"], "kind": c["kind_label"], "enabled": c["enabled"]}
                     for c in self.channels()]
            return {"channels": items, "note": "只能发到这些用户自己配好的渠道；要加渠道请用户去「助手设置 → 通知」"}

        def send(args: dict) -> dict:
            result = self.send(args.get("channel"), args.get("text"), args.get("title") or "", origin="助手")
            if not result["ok"]:
                raise NotifyError(f"没发成：{result['detail']}")
            return {"sent": True, "channel": result["channel"], "detail": result["detail"]}

        return [
            Entry("notification_channels", "通知渠道", "列出用户配好的通知渠道（名字、类型、开没开）。",
                  {"type": "object", "properties": {}}, ["read"], own_runner(listing),
                  describe=lambda a: "查看通知渠道"),
            Entry("send_notification", "发通知",
                  "往用户配好的一个通知渠道（Telegram、飞书、Discord、PushPlus）发一条文字通知。渠道只能从 "
                  "notification_channels 列出的里面选，按名字或编号给；不能发到别的地址。用户要你提醒、"
                  "把结果推给他时才用，不要自作主张地发。",
                  {"type": "object", "properties": {
                      "channel": {"type": "string", "description": "渠道的名字或编号"},
                      "title": {"type": "string", "description": "标题，可不给，最多 100 字"},
                      "text": {"type": "string", "description": "正文，纯文字"},
                  }, "required": ["channel", "text"]},
                  ["external"], own_runner(send), describe=lambda a: f"发通知到「{a.get('channel', '')}」"),
        ]
