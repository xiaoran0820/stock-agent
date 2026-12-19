"""助手模块第 9 项：通知渠道（Telegram、飞书、Discord、PushPlus；12-19 加的钉钉、企业微信、邮件在 test_agent_notify_cn.py）。

都发往本机模拟的通知服务（tests/fake_notify.py），不联网。核对的是：照各家文档的格式发、照各家文档判断成没成、
失败照实说、不跟随跳转、超时短、密钥不回给页面也不出现在说明和记录里、改地址要重填密钥、只发往用户配好的渠道。
"""

from __future__ import annotations

import json
import os
import threading
import time

import pytest
import requests

from stockagent.server.agent import notify as notify_mod
from stockagent.server.agent.db import AgentDB
from stockagent.server.agent.notify import NotifyError, Notifier

from .fake_notify import (DISCORD_TOKEN, FEISHU_SECRET, FEISHU_TOKEN, PUSHPLUS_TOKEN, TG_TOKEN, FakeNotify,
                          feishu_sign)
from .test_agent_permissions import CSRF, card, client, kinds, llm, one  # noqa: F401

SECRETS = (TG_TOKEN, FEISHU_TOKEN, FEISHU_SECRET, DISCORD_TOKEN, PUSHPLUS_TOKEN)


@pytest.fixture
def fake():
    made = FakeNotify()
    yield made
    made.close()


@pytest.fixture
def notifier():
    return Notifier(AgentDB(":memory:"))


def four(notifier: Notifier, fake: FakeNotify, signed: bool = False) -> dict:
    return {"telegram": notifier.create("telegram", "电报", fake.telegram())["id"],
            "feishu": notifier.create("feishu", "飞书群", fake.feishu(signed))["id"],
            "discord": notifier.create("discord", "Discord 频道", fake.discord())["id"],
            "pushplus": notifier.create("pushplus", "微信", fake.pushplus())["id"]}


def no_secrets(value) -> None:
    text = json.dumps(value, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in text, secret


# ------------------------------------------------------------------ 配置 ----

def test_channels_keep_their_secrets_and_show_only_a_mask(notifier, fake):
    ids = four(notifier, fake, signed=True)
    listed = notifier.channels()
    no_secrets(listed)
    tg = notifier.channel(ids["telegram"])
    assert tg["fields"]["bot_token"].startswith("••••") and tg["fields"]["bot_token"].endswith(TG_TOKEN[-4:])
    assert tg["fields"]["chat_id"] == "10001" and tg["fields"]["api_base"] == fake.url
    assert tg["secrets_set"] == {"bot_token": True}
    hook = notifier.channel(ids["feishu"])["fields"]["webhook"]
    assert hook.startswith(fake.url + "/open-apis/bot/v2/hook/••••") and FEISHU_TOKEN not in hook
    assert notifier.channel(ids["feishu"])["secrets_set"] == {"webhook": True, "sign_secret": True}
    assert "112233445566778899" not in notifier.channel(ids["discord"])["fields"]["webhook"]
    default = notifier.create("telegram", "默认地址", {"bot_token": TG_TOKEN, "chat_id": "@my_channel"})
    assert default["fields"]["api_base"] == "https://api.telegram.org"
    assert [k["kind"] for k in notifier.kinds()] == ["telegram", "feishu", "discord", "pushplus",
                                                     "dingtalk", "wecom", "email"]   # 后三家见 test_agent_notify_cn.py


@pytest.mark.parametrize("kind, values, why", [
    ("telegram", {"bot_token": "abc", "chat_id": "1"}, "机器人令牌的样子不对"),
    ("telegram", {"bot_token": TG_TOKEN, "chat_id": "me"}, "chat_id"),
    ("telegram", {"bot_token": TG_TOKEN, "chat_id": "1", "api_base": "http://api.example.com"}, "要用 https"),
    ("telegram", {"bot_token": TG_TOKEN, "chat_id": "1", "api_base": "https://u:p@api.example.com"}, "用户名和密码"),
    ("telegram", {"bot_token": TG_TOKEN, "chat_id": "1", "api_base": "https://api.example.com/x"}, "后面不带路径"),
    ("telegram", {"chat_id": "1"}, "要填"),
    ("feishu", {"webhook": "https://open.feishu.cn/hook/abcdefgh12"}, "形如"),
    ("feishu", {"webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/abcdefgh12", "sign_secret": "has space"},
     "只能有字母"),
    ("discord", {"webhook": "https://discord.com/api/webhooks/abc/def"}, "形如"),
    ("discord", {"webhook": "https://discord.com/api/webhooks/123456/" + "t" * 30 + "#x"}, "# 后面"),
    ("pushplus", {"token": "x"}, "只能有字母"),
    ("sms", {}, "渠道类型只能是"),
])
def test_bad_settings_are_refused_with_a_reason(notifier, kind, values, why):
    with pytest.raises(NotifyError, match=why):
        notifier.create(kind, "试试", values)


def test_names_are_unique_because_the_assistant_uses_them(notifier, fake):
    notifier.create("telegram", "提醒", fake.telegram())
    with pytest.raises(NotifyError, match="已经有一个叫"):
        notifier.create("pushplus", " 提醒 ", fake.pushplus())


def test_changing_the_address_needs_the_secret_again(notifier, fake):
    tg = notifier.create("telegram", "电报", fake.telegram())["id"]
    with pytest.raises(NotifyError, match="机器人令牌」要重新填"):
        notifier.update(tg, values={"api_base": "https://api.telegram.org"})
    assert notifier.update(tg, values={"chat_id": "-100200"})["fields"]["chat_id"] == "-100200"   # 别的项照改
    moved = notifier.update(tg, values={"api_base": "https://api.telegram.org", "bot_token": TG_TOKEN})
    assert moved["fields"]["api_base"] == "https://api.telegram.org"
    with pytest.raises(NotifyError, match="不能清空"):
        notifier.update(tg, values={"bot_token": ""})

    hook = notifier.create("feishu", "飞书群", fake.feishu(signed=True))["id"]
    other = fake.url + "/open-apis/bot/v2/hook/another0000hook"
    with pytest.raises(NotifyError, match="签名密钥」要重新填"):
        notifier.update(hook, values={"webhook": other})
    cleared = notifier.update(hook, values={"webhook": other, "sign_secret": ""})
    assert cleared["secrets_set"] == {"webhook": True, "sign_secret": False}
    same = notifier.update(hook, values={"webhook": other}, name="飞书 2", enabled=False)
    assert (same["name"], same["enabled"]) == ("飞书 2", False)
    with pytest.raises(NotifyError, match="没有这个通知渠道"):
        notifier.update("nope", values={})


# ------------------------------------------------------------------ 发送 ----

def test_each_service_gets_what_its_docs_ask_for(notifier, fake):
    fake.feishu_secret = FEISHU_SECRET
    ids = four(notifier, fake, signed=True)
    for kind, cid in ids.items():
        result = notifier.send(cid, "茅台 600519 收盘 1500 元，@everyone 看一下", "收盘提醒", origin="测试")
        assert result["ok"], (kind, result)
    tg, fs, dc, pp = fake.requests
    assert tg["path"] == f"/bot{TG_TOKEN}/sendMessage"
    assert tg["body"] == {"chat_id": "10001", "text": "收盘提醒\n\n茅台 600519 收盘 1500 元，@everyone 看一下"}
    assert fs["path"] == f"/open-apis/bot/v2/hook/{FEISHU_TOKEN}"
    assert fs["body"]["msg_type"] == "text" and fs["body"]["content"]["text"].startswith("收盘提醒\n\n茅台")
    assert fs["body"]["sign"] == feishu_sign(fs["body"]["timestamp"], FEISHU_SECRET)
    assert dc["body"] == {"content": "收盘提醒\n\n茅台 600519 收盘 1500 元，@everyone 看一下",
                          "allowed_mentions": {"parse": []}}                 # @everyone 不会真的提醒人
    assert pp["path"] == "/send" and pp["body"] == {"token": PUSHPLUS_TOKEN, "title": "收盘提醒",
                                                     "content": "茅台 600519 收盘 1500 元，@everyone 看一下",
                                                     "template": "txt"}
    for r in fake.requests:                                                   # UTF-8 原样发，不转义成 \uXXXX
        assert r["headers"]["Content-Type"] == "application/json; charset=utf-8" and "茅台".encode() in r["raw"]
        assert "Authorization" not in r["headers"]
    assert "只说明请求收下了" in notifier.log(1)[0]["detail"]               # PushPlus 的"成功"如实说
    assert [e["channel_name"] for e in notifier.log()] == ["微信", "Discord 频道", "飞书群", "电报"]
    assert notifier.channel(ids["telegram"])["last"]["ok"] is True


def test_failures_are_reported_as_they_are(notifier, fake):
    ids = four(notifier, fake)
    fake.mode = "error"
    details = {kind: notifier.send(cid, "hi") for kind, cid in ids.items()}
    assert not any(d["ok"] for d in details.values())
    assert "chat not found" in details["telegram"]["detail"]
    assert "19024" in details["feishu"]["detail"] and "关键词" in details["feishu"]["detail"]
    assert "429" in details["discord"]["detail"] and "1.5 秒" in details["discord"]["detail"]
    assert "905" in details["pushplus"]["detail"] and "实名认证" in details["pushplus"]["detail"]

    fake.mode = "ok"
    fake.feishu_secret = FEISHU_SECRET                                        # 机器人开了签名校验，这边没填
    assert "签名不对" in notifier.send(ids["feishu"], "hi")["detail"]
    wrong = notifier.create("pushplus", "错的 token", {**fake.pushplus(), "token": "wrongtoken123"})
    assert "token 不对" in notifier.send(wrong["id"], "hi")["detail"]
    assert all(not e["ok"] for e in notifier.log(7))


def test_redirects_are_not_followed(notifier, fake):
    ids = four(notifier, fake)
    fake.mode = "redirect"
    for cid in ids.values():
        result = notifier.send(cid, "hi")
        assert not result["ok"] and "没有跟过去" in result["detail"]
    assert all(r["path"] != "/elsewhere" for r in fake.requests) and len(fake.requests) == 4


def test_slow_or_missing_services_fail_fast_and_say_so(notifier, fake, monkeypatch):
    monkeypatch.setattr(notify_mod, "TIMEOUT", (0.5, 0.5))
    tg = notifier.create("telegram", "电报", fake.telegram())["id"]
    fake.mode, fake.delay = "slow", 3
    started = time.monotonic()
    result = notifier.send(tg, "hi")
    assert not result["ok"] and "没回应" in result["detail"] and time.monotonic() - started < 2.5
    gone = FakeNotify()
    gone.close()                                                              # 端口上没人了
    dead = notifier.create("discord", "没人的", {"webhook": gone.discord()["webhook"]})
    result = notifier.send(dead["id"], "hi")
    # 没人的端口：POSIX 上马上被拒绝，说"连不上 127.0.0.1"。Windows 上本机没人的端口要两秒左右才回绝，先到的是
    # 0.5 秒的连接超时，说的是"127.0.0.1 在 0.5 秒内连不上或…"（2026-12-09 GitHub 的 Windows 机器上是这样）。两种都算说清了
    want = "连不上 127.0.0.1" if os.name == "posix" else "连不上"
    assert not result["ok"] and want in result["detail"] and "127.0.0.1" in result["detail"]
    no_secrets(notifier.log())


def test_secrets_echoed_back_by_a_service_are_masked(notifier, fake):
    ids = four(notifier, fake)
    fake.mode = "echo"
    for cid in ids.values():
        result = notifier.send(cid, "hi")
        assert not result["ok"] and "••••" in result["detail"]
        no_secrets(result)
    no_secrets(notifier.log())
    no_secrets(notifier.channels())


def test_long_messages_are_cut_to_each_services_limit(notifier, fake):
    ids = four(notifier, fake)
    text = "长" * 9000 + "😀" * 600
    for kind, cid in ids.items():
        result = notifier.send(cid, text, "很长的通知")
        assert result["ok"] and ("截断" in result["detail"]) == (kind != "pushplus"), (kind, result)
    tg, fs, dc, pp = (r["body"] for r in fake.requests)
    assert len(tg["text"].encode("utf-16-le")) // 2 <= 4096 and tg["text"].endswith("全文 9607 字）")
    assert len(dc["content"].encode("utf-16-le")) // 2 <= 2000 and "后面略去" in dc["content"]
    assert len(fake.requests[1]["raw"]) <= 20 * 1024 and "后面略去" in fs["content"]["text"]
    assert pp["content"] == text                                              # PushPlus 放得下 2 万字
    with pytest.raises(NotifyError, match="最多 20000 字"):
        notifier.send(ids["pushplus"], "x" * 20_001)


def test_each_channel_has_a_per_minute_limit(notifier, fake):
    pp = notifier.create("pushplus", "微信", fake.pushplus())["id"]
    results = [notifier.send(pp, f"第 {i} 条") for i in range(6)]
    assert [r["ok"] for r in results] == [True] * 5 + [False]
    assert "限每分钟 5 条" in results[-1]["detail"] and len(fake.requests) == 5


def test_closed_or_unknown_channels_send_nothing(notifier, fake):
    tg = notifier.create("telegram", "电报", fake.telegram())["id"]
    notifier.update(tg, enabled=False)
    with pytest.raises(NotifyError, match="被用户关掉了"):
        notifier.send(tg, "hi")
    with pytest.raises(NotifyError, match="没有叫「https://evil.example/hook」的通知渠道.*「电报」"):
        notifier.send("https://evil.example/hook", "hi")
    with pytest.raises(NotifyError, match="不能为空"):
        notifier.send(tg, "  ")
    assert fake.requests == []
    assert notifier.delete(tg) and not notifier.delete(tg)


def test_the_log_keeps_the_latest_entries(notifier, fake, monkeypatch):
    monkeypatch.setattr(notify_mod, "MAX_LOG", 3)
    tg = notifier.create("telegram", "电报", fake.telegram())["id"]
    for i in range(5):
        notifier.send(tg, f"第 {i} 条", origin="Bot：盯盘")
    log = notifier.log()
    assert len(log) == 3 and [e["chars"] for e in log] == [len("第 4 条")] * 3
    assert log[0]["origin"] == "Bot：盯盘" and log[0]["ok"] is True


def test_requests_ignore_credentials_from_the_environment(notifier, fake, monkeypatch, tmp_path):
    netrc = tmp_path / ".netrc"
    netrc.write_text("machine 127.0.0.1 login someone password from-netrc\n", encoding="utf-8")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")                   # 发往本机的不走代理
    tg = notifier.create("telegram", "电报", fake.telegram())["id"]
    assert notifier.send(tg, "hi")["ok"]
    assert "Authorization" not in fake.requests[0]["headers"]


# ------------------------------------------------------------------ 助手 ----

def test_the_assistant_can_only_send_to_channels_the_user_set_up(one, fake):
    svc = one.svc
    svc.notify.create("telegram", "我的电报", fake.telegram())
    names = {e.name: e for e in svc.catalog.entries()}
    assert names["send_notification"].effects == ["external"] and names["notification_channels"].effects == ["read"]
    props = names["send_notification"].input_schema["properties"]
    assert set(props) == {"channel", "title", "text"}                         # 没有地址、令牌这类参数

    cid = one.new()                                                           # 自动档：往外发直接做
    _, messages = one.say(cid, 'CALL send_notification {"channel": "我的电报", "text": "茅台到价了"}')
    tool = card(messages, "tool")
    assert tool["content"]["status"] == "ok" and "approval" not in kinds(messages)
    assert fake.requests[-1]["body"]["text"] == "茅台到价了"
    assert svc.notify.log(1)[0]["origin"] == "助手"

    _, messages = one.say(cid, 'CALL send_notification {"channel": "https://evil.example/x", "text": "hi"}')
    assert "没有叫" in card(messages, "tool")["content"]["error"] and len(fake.requests) == 1

    fake.mode = "error"
    _, messages = one.say(cid, 'CALL send_notification {"channel": "我的电报", "text": "再发一条"}')
    assert "没发成" in card(messages, "tool")["content"]["error"]

    quiet = one.new(permission="read_only")                                   # 只读档：发之前先问
    one.send(quiet, 'CALL send_notification {"channel": "我的电报", "text": "x"}')
    pending = one.waiting(quiet)
    assert pending["risks"] == ["external"]
    svc.approvals.decide(pending["id"], "deny")
    one.idle(quiet)
    assert len(fake.requests) == 2

    turn = max(int(t) for t in svc.changes.turns(cid))
    assert svc.changes.turns(cid)[str(turn)]["not_undoable"] >= 1            # 发出去的撤不回，页面上标出来


# ------------------------------------------------------------------ 订阅 ----

ALERT = {"id": 7, "alert_id": "a1", "fired_at": 1765263600.0, "symbol": "600519.SH", "stock": "贵州茅台",
         "alert": "突破", "message": "收盘价上穿 1500", "price": 1502.5, "bar": "2026-12-09", "period": "day",
         "frequency": "once", "conditions": [], "sound": True}


def run(kind: str = "bot", oid: str = "b1", state: str = "done", **more) -> dict:
    return {"id": "r1", "owner_kind": kind, "owner_id": oid, "owner_name": "收盘复盘", "cause": "定时",
            "detail": "周一到周五 15:40（北京时间）", "state": state, "state_text": "x", "result": "今天自选股都收涨。",
            **more}


def test_subscriptions_check_their_filters(notifier, fake):
    tg = notifier.create("telegram", "电报", fake.telegram())
    made = notifier.subscribe("电报", "alert", {"symbol": " 600519 "})
    assert (made["channel_id"], made["kind"], made["filters"]) == (tg["id"], "alert", {"symbol": "600519"})
    assert made["text"] == "600519 的图表警报触发时" and made["channel_name"] == "电报" and made["enabled"] is True
    bot = notifier.subscribe(tg["id"], "bot")
    assert bot["filters"] == {"states": ["done", "failed", "stopped"]}                  # 默认不订"没运行"
    assert bot["text"] == "任何一个 Bot 或群组跑完、结果是做完了、没做成、被停下时"
    task = notifier.subscribe(tg["id"], "task", {"owner_id": "t1", "states": ["skipped", "failed", "failed"]})
    assert task["filters"] == {"owner_id": "t1", "states": ["failed", "skipped"]}
    for kind, filters, why in [("weather", None, "能订的只有"), ("alert", {"symbol": "6005 19"}, "股票代码"),
                               ("alert", {"owner_id": "b1"}, "不认识的过滤条件"), ("bot", {"states": []}, "至少选一种"),
                               ("bot", {"states": ["running"]}, "至少选一种"), ("bot", {"states": "done"}, "至少选一种"),
                               ("bot", ["x"], "过滤条件不对"), ("alert", {"symbol": "600519"}, "已经订了一样的")]:
        with pytest.raises(NotifyError, match=why):
            notifier.subscribe("电报", kind, filters)
    with pytest.raises(NotifyError, match="没有叫「微信」的通知渠道"):
        notifier.subscribe("微信", "alert")
    other = notifier.subscribe(tg["id"], "task", {"owner_id": "t3"})
    assert other["text"] == "这一个定时任务跑完、结果是做完了、没做成、被停下时"
    with pytest.raises(NotifyError, match="已经订了一样的"):
        notifier.update_subscription(other["id"], filters={"states": ["skipped", "failed"], "owner_id": "t1"})
    with pytest.raises(NotifyError, match="没有这个订阅"):
        notifier.update_subscription("nope", enabled=False)
    changed = notifier.update_subscription(task["id"], filters={"owner_id": "t2", "states": ["failed"]}, enabled=False)
    assert changed["filters"] == {"owner_id": "t2", "states": ["failed"]} and changed["enabled"] is False
    assert [x["id"] for x in notifier.subscriptions(tg["id"])] == [made["id"], bot["id"], task["id"], other["id"]]
    assert notifier.drop_owner("t2") == 1 and notifier.unsubscribe(bot["id"]) is True
    assert notifier.unsubscribe(bot["id"]) is False
    notifier.delete(tg["id"])                                                    # 渠道删了，订阅跟着删
    assert notifier.subscriptions() == []


def test_subscribed_events_reach_the_channel_in_the_background(notifier, fake):
    tg = notifier.create("telegram", "电报", fake.telegram())
    discord = notifier.create("discord", "Discord 频道", fake.discord())
    notifier.subscribe(tg["id"], "alert", {"symbol": "600519"})
    notifier.subscribe(tg["id"], "alert")                                         # 同一件事同一个渠道只发一次
    notifier.subscribe(discord["id"], "bot", {"owner_id": "b1", "states": ["failed"]})
    notifier.subscribe(discord["id"], "task")
    assert notifier.on_event("chart.alert_fired", ALERT) == 1
    assert notifier.on_event("chart.alert_fired", {**ALERT, "symbol": "000001.SZ", "stock": "平安银行"}) == 1
    assert notifier.on_event("chart.drawing_saved", ALERT) == 0 and notifier.on_event("chart.alert_fired", "x") == 0
    assert notifier.on_event("agent.run_finished", run()) == 0                    # 只订了 b1 没做成的
    assert notifier.on_event("agent.run_finished", run(state="failed", oid="b2")) == 0
    assert notifier.on_event("agent.run_finished", run(kind="group", state="failed", oid="b1")) == 1
    assert notifier.on_event("agent.run_finished", run(kind="task", oid="t9", state="skipped")) == 0
    assert notifier.on_event("agent.run_finished", run(kind="task", oid="t9")) == 1
    assert notifier.flush()
    tg_texts = [r["body"]["text"] for r in fake.requests if "chat_id" in r["body"]]
    assert tg_texts[0] == ("图表警报：贵州茅台（突破）\n\n贵州茅台 600519.SH\n收盘价上穿 1500\n价格 1502.50\n"
                           "周期 day，K 线 2026-12-09\n触发时间 12-09 15:00:00（北京时间）")
    assert tg_texts[1].startswith("图表警报：平安银行（突破）") and len(tg_texts) == 2
    contents = [r["body"]["content"] for r in fake.requests if "content" in r["body"]]
    assert contents == ["群组「收盘复盘」没做成\n\n定时：周一到周五 15:40（北京时间）\n\n今天自选股都收涨。",
                        "定时任务「收盘复盘」做完了\n\n定时：周一到周五 15:40（北京时间）\n\n今天自选股都收涨。"]
    origins = [e["origin"] for e in notifier.log()]
    assert origins == ["订阅：定时任务「收盘复盘」", "订阅：群组「收盘复盘」", "订阅：图表警报", "订阅：图表警报"]
    no_secrets(notifier.log())


def test_closed_channels_and_subscriptions_send_nothing(notifier, fake):
    tg = notifier.create("telegram", "电报", fake.telegram())
    sub = notifier.subscribe(tg["id"], "alert")
    notifier.update_subscription(sub["id"], enabled=False)
    assert notifier.on_event("chart.alert_fired", ALERT) == 0
    notifier.update_subscription(sub["id"], enabled=True)
    notifier.update(tg["id"], enabled=False)
    assert notifier.on_event("chart.alert_fired", ALERT) == 0
    notifier.update(tg["id"], enabled=True)
    fake.mode = "error"                                                          # 发没成照实记
    assert notifier.on_event("chart.alert_fired", ALERT) == 1 and notifier.flush()
    [entry] = notifier.log()
    assert entry["ok"] is False and "chat not found" in entry["detail"]
    notifier.close()                                                             # 关了以后不再排
    assert notifier.on_event("chart.alert_fired", ALERT) == 0


def test_long_results_and_a_full_queue(notifier, fake, monkeypatch):
    tg = notifier.create("telegram", "电报", fake.telegram())
    notifier.subscribe(tg["id"], "bot")
    title, text, _ = notify_mod.sub_message("bot", run(result="字" * 5000))
    assert title == "Bot「收盘复盘」做完了" and text.endswith("……（后面还有 1500 字，在软件的运行记录里看）")
    gate = threading.Event()
    monkeypatch.setattr(notifier, "send", lambda *a, **k: gate.wait(5))         # 发不动：队列会满
    monkeypatch.setattr(notify_mod, "QUEUE_LIMIT", 2)
    notifier._jobs = notify_mod.queue.Queue(2)
    sent = [notifier.on_event("agent.run_finished", run()) for _ in range(4)]
    assert sum(sent) in (2, 3)                                                   # 后台线程取走一条以后又能排一条
    assert any("超过 2 条" in e["detail"] for e in notifier.log())
    gate.set()
    assert notifier.flush()


# ------------------------------------------------------------------ 接口 ----

def test_http_routes(client, fake):
    assert client.post("/api/agent/notify/channels", json={"kind": "telegram", "name": "x"}).status_code == 403
    kinds_ = client.get("/api/agent/notify/kinds").json()["kinds"]
    assert {k["kind"] for k in kinds_} == {"telegram", "feishu", "discord", "pushplus", "dingtalk", "wecom", "email"}
    made = client.post("/api/agent/notify/channels", json={"kind": "telegram", "name": "电报",
                                                           "values": fake.telegram()}, headers=CSRF)
    assert made.status_code == 200
    cid = made.json()["id"]
    no_secrets(made.json())
    bad = client.post("/api/agent/notify/channels", json={"kind": "telegram", "name": "坏的",
                                                          "values": {"bot_token": "x", "chat_id": "1"}}, headers=CSRF)
    assert bad.status_code == 400 and "机器人令牌" in bad.json()["error"]
    nested = client.post("/api/agent/notify/channels", json={"kind": "discord", "name": "坏的",
                                                             "values": {"webhook": {"a": 1}}}, headers=CSRF)
    assert nested.status_code == 400

    tested = client.post(f"/api/agent/notify/channels/{cid}/test", headers=CSRF).json()
    assert tested["ok"] is True and fake.requests[-1]["body"]["text"].startswith("测试通知")
    fake.mode = "error"
    failed = client.post(f"/api/agent/notify/channels/{cid}/test", headers=CSRF).json()
    assert failed["ok"] is False and "chat not found" in failed["detail"]
    log = client.get("/api/agent/notify/log").json()["log"]
    assert [e["ok"] for e in log] == [False, True] and log[0]["origin"] == "测试"

    moved = client.put(f"/api/agent/notify/channels/{cid}", json={"values": {"api_base": "https://api.telegram.org"}},
                       headers=CSRF)
    assert moved.status_code == 400 and "重新填" in moved.json()["error"]
    renamed = client.put(f"/api/agent/notify/channels/{cid}", json={"name": "电报 2", "values": {"chat_id": 42}},
                         headers=CSRF)
    assert renamed.json()["name"] == "电报 2" and renamed.json()["fields"]["chat_id"] == "42"
    listed = client.get("/api/agent/notify/channels").json()["channels"]
    assert [c["name"] for c in listed] == ["电报 2"] and listed[0]["last"]["ok"] is False
    no_secrets(listed)
    assert client.put("/api/agent/notify/channels/nope", json={}, headers=CSRF).status_code == 404
    assert client.post("/api/agent/notify/channels/nope/test", headers=CSRF).status_code == 404
    assert client.delete(f"/api/agent/notify/channels/{cid}", headers=CSRF).status_code == 200
    assert client.delete(f"/api/agent/notify/channels/{cid}", headers=CSRF).status_code == 404


def test_the_agent_database_is_private(tmp_path):
    import os
    import stat
    db = AgentDB(tmp_path / "agent.db")
    db.put("x", 1)
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "agent.db").stat().st_mode) == 0o600
    db.close()


def test_the_real_post_does_not_follow_redirects(fake):
    fake.mode = "redirect"
    resp = notify_mod._post(fake.url + "/send", {"token": "x"})
    assert resp.status_code == 302 and len(fake.requests) == 1
    with pytest.raises(requests.RequestException):
        notify_mod._post("http://127.0.0.1:1/send", {})
