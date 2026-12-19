"""通知渠道（12-19 加的三家）：钉钉（自定义机器人，带加签和关键词）、企业微信（群机器人）、邮件（SMTP）。

都发往本机模拟的服务（tests/fake_notify.py 的 FakeNotify、FakeSMTP），不联网。核对的是：照各家文档的格式发、
照各家文档判断成没成（钉钉的 errcode 可能是字符串）、失败照实说、令牌在查询参数里的 webhook 给页面看时打码、
服务回的说明里带回的密钥打码、改地址要重填密钥；邮件只走加密连接（不加密只许发往这台电脑自己），STARTTLS
不成就不发、密码不在明文连接上出现，向服务器报的名字和邮件编号里没有这台电脑的名字。
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import hmac
import base64
import json
import ssl
import time
from urllib.parse import parse_qs, quote_plus, urlsplit

import pytest

from stockagent.server.agent import notify as notify_mod
from stockagent.server.agent.db import AgentDB
from stockagent.server.agent.notify import NotifyError, Notifier

from .fake_notify import (DINGTALK_SECRET, DINGTALK_TOKEN, SMTP_PASSWORD, SMTP_USER, WECOM_KEY, FakeNotify, FakeSMTP,
                          dingtalk_sign)
from .test_agent_notify import fake  # noqa: F401
from .test_agent_permissions import CSRF, client, kinds, llm  # noqa: F401

SECRETS = (DINGTALK_TOKEN, DINGTALK_SECRET, WECOM_KEY, SMTP_PASSWORD)


@pytest.fixture
def smtp():
    made = FakeSMTP()
    yield made
    made.close()


@pytest.fixture
def notifier():
    return Notifier(AgentDB(":memory:"))


def no_secrets(value) -> None:
    text = json.dumps(value, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in text, secret


def query_of(request: dict) -> dict:
    return {k: v[0] for k, v in parse_qs(urlsplit(request["path"]).query).items()}


# ------------------------------------------------------------------ 列表 ----

def test_the_three_new_kinds_are_listed_with_their_fields(notifier):
    listed = {k["kind"]: k for k in notifier.kinds()}
    assert list(listed) == ["telegram", "feishu", "discord", "pushplus", "dingtalk", "wecom", "email"]
    assert [f["key"] for f in listed["dingtalk"]["fields"]] == ["webhook", "sign_secret", "keyword"]
    assert [f["key"] for f in listed["wecom"]["fields"]] == ["webhook"]
    email_fields = {f["key"]: f for f in listed["email"]["fields"]}
    assert list(email_fields) == ["smtp_host", "smtp_port", "security", "username", "password", "from_addr", "to_addrs"]
    # 加密方式是下拉框；「不加密」页面上不给选（只给本机的模拟服务用，接口里才收；已经是它时才显示出来）
    choices = email_fields["security"]["choices"]
    assert [c["value"] for c in choices if not c.get("hidden")] == ["ssl", "starttls"]
    assert [c["value"] for c in choices if c.get("hidden")] == ["none"]
    assert email_fields["security"]["default"] == "ssl" and email_fields["smtp_port"]["default"] == "465"
    assert email_fields["password"]["secret"] and not email_fields["username"]["secret"]
    assert "choices" not in email_fields["smtp_host"]
    assert (listed["dingtalk"]["per_minute"], listed["wecom"]["per_minute"], listed["email"]["per_minute"]) == (20, 20, 10)


# ------------------------------------------------------------------ 钉钉 ----

def test_dingtalk_signing_matches_the_documented_recipe():
    """文档：时间戳（毫秒）+ "\\n" + 密钥，用密钥做 HMAC-SHA256，base64，再 URL 编码。拿另写的一份对照。"""
    stamp = 1700000000000
    expected = base64.b64encode(hmac.new(DINGTALK_SECRET.encode(), f"{stamp}\n{DINGTALK_SECRET}".encode(),
                                         hashlib.sha256).digest()).decode()
    assert expected == dingtalk_sign(str(stamp), DINGTALK_SECRET)
    assert notify_mod.dingtalk_sign(DINGTALK_SECRET, stamp) == f"timestamp={stamp}&sign={quote_plus(expected)}"
    now = int(time.time() * 1000)
    got = parse_qs(notify_mod.dingtalk_sign(DINGTALK_SECRET))
    assert abs(int(got["timestamp"][0]) - now) < 5000


def test_dingtalk_gets_what_its_docs_ask_for(notifier, fake):
    fake.dingtalk_secret = DINGTALK_SECRET
    fake.dingtalk_keyword = "行情"
    cid = notifier.create("dingtalk", "钉钉群", fake.dingtalk(signed=True, keyword="行情"))["id"]
    res = notifier.send(cid, "平安银行触发了价格警报", "警报")
    assert res["ok"] is True and res["detail"] == "已发送"
    req = fake.requests[-1]
    assert urlsplit(req["path"]).path == "/robot/send"
    q = query_of(req)
    assert set(q) == {"access_token", "timestamp", "sign"} and q["access_token"] == DINGTALK_TOKEN
    assert q["sign"] == dingtalk_sign(q["timestamp"], DINGTALK_SECRET)
    assert req["body"] == {"msgtype": "text", "text": {"content": "行情\n警报\n\n平安银行触发了价格警报"}}
    assert req["headers"]["Content-Type"].startswith("application/json")

    # 消息里已经有关键词：不再加
    notifier.send(cid, "行情：两只股票触发了警报", "")
    assert fake.requests[-1]["body"]["text"]["content"] == "行情：两只股票触发了警报"
    # 钉钉文档的示例里 errcode 是字符串 "0"，也算成功
    fake.dingtalk_ok_code = "0"
    assert notifier.send(cid, "行情", "")["ok"] is True


def test_dingtalk_without_signing_sends_no_timestamp(notifier, fake):
    cid = notifier.create("dingtalk", "钉钉群", fake.dingtalk())["id"]
    assert notifier.send(cid, "你好", "")["ok"] is True
    assert set(query_of(fake.requests[-1])) == {"access_token"}


def test_dingtalk_failures_are_explained(notifier, fake):
    fake.dingtalk_secret = DINGTALK_SECRET
    unsigned = notifier.create("dingtalk", "没加签", fake.dingtalk())["id"]
    res = notifier.send(unsigned, "你好", "")
    assert res["ok"] is False and "310000" in res["detail"] and "加签" in res["detail"]

    wrong = notifier.create("dingtalk", "密钥错了", {**fake.dingtalk(), "sign_secret": "SECwrongwrongwrong123"})["id"]
    assert "310000" in notifier.send(wrong, "你好", "")["detail"]

    fake.dingtalk_secret = ""
    fake.dingtalk_keyword = "行情"
    nokey = notifier.send(unsigned, "你好", "")
    assert nokey["ok"] is False and "关键词" in nokey["detail"]

    fake.dingtalk_keyword = ""
    fake.mode = "error"
    limited = notifier.send(unsigned, "你好", "")
    assert limited["ok"] is False and "410100" in limited["detail"] and "限流" in limited["detail"]


def test_dingtalk_token_echoed_back_is_masked(notifier, fake):
    cid = notifier.create("dingtalk", "钉钉群", fake.dingtalk(signed=True))["id"]
    fake.mode = "echo"
    res = notifier.send(cid, "你好", "")
    assert res["ok"] is False and "400101" in res["detail"]
    assert DINGTALK_TOKEN not in res["detail"] and "••••" in res["detail"]
    no_secrets(notifier.log(5))


def test_dingtalk_webhook_and_secret_are_masked_for_the_page(notifier, fake):
    made = notifier.create("dingtalk", "钉钉群", fake.dingtalk(signed=True, keyword="行情"))
    no_secrets(made)
    no_secrets(notifier.channels())
    hook = made["fields"]["webhook"]
    assert hook.startswith(fake.url + "/robot/send?access_token=••••") and hook.endswith(DINGTALK_TOKEN[-4:])
    assert made["secrets_set"] == {"webhook": True, "sign_secret": True}
    assert made["fields"]["keyword"] == "行情"


@pytest.mark.parametrize("values, why", [
    ({"webhook": "https://oapi.dingtalk.com/robot/send"}, "形如"),
    ({"webhook": "https://oapi.dingtalk.com/robot/sendx?access_token=abcdefabcdefabcdef"}, "形如"),
    ({"webhook": "https://oapi.dingtalk.com/robot/send?access_token=short"}, "形如"),
    ({"webhook": "https://oapi.dingtalk.com/robot/send?access_token=abcdefabcdefabcdef&x=1"}, "形如"),
    ({"webhook": "http://oapi.dingtalk.com/robot/send?access_token=abcdefabcdefabcdef"}, "https"),
    ({"webhook": "https://oapi.dingtalk.com/robot/send?access_token=abcdefabcdefabcdef", "sign_secret": "abc12345678"},
     "SEC"),
    ({"webhook": "https://oapi.dingtalk.com/robot/send?access_token=abcdefabcdefabcdef", "keyword": "两\n行"}, "关键词"),
])
def test_bad_dingtalk_settings_are_refused(notifier, values, why):
    with pytest.raises(NotifyError, match=why):
        notifier.create("dingtalk", "坏的", values)


# -------------------------------------------------------------- 企业微信 ----

def test_wecom_gets_what_its_docs_ask_for(notifier, fake):
    made = notifier.create("wecom", "企业微信群", fake.wecom())
    no_secrets(made)
    hook = made["fields"]["webhook"]
    assert hook.startswith(fake.url + "/cgi-bin/webhook/send?key=••••") and hook.endswith(WECOM_KEY[-4:])
    res = notifier.send(made["id"], "定时任务跑完了", "自选股行情")
    assert res["ok"] is True and res["detail"] == "已发送"
    req = fake.requests[-1]
    assert urlsplit(req["path"]).path == "/cgi-bin/webhook/send" and query_of(req) == {"key": WECOM_KEY}
    assert req["body"] == {"msgtype": "text", "text": {"content": "自选股行情\n\n定时任务跑完了"}}


def test_wecom_messages_are_cut_to_2048_bytes(notifier, fake):
    cid = notifier.create("wecom", "企业微信群", fake.wecom())["id"]
    res = notifier.send(cid, "涨" * 3000, "长消息")
    assert res["ok"] is True                                  # 模拟服务超过 2048 字节会回 45002
    content = fake.requests[-1]["body"]["text"]["content"]
    assert len(content.encode("utf-8")) <= 2048 and "后面略去" in content and "全文 3005 字" in content


def test_wecom_failures_are_explained_and_the_key_is_masked(notifier, fake):
    wrong = notifier.create("wecom", "错的", {"webhook": f"{fake.url}/cgi-bin/webhook/send?key=0000-not-the-right-key"})
    res = notifier.send(wrong["id"], "你好", "")
    assert res["ok"] is False and "93000" in res["detail"] and "移出群" in res["detail"]
    cid = notifier.create("wecom", "企业微信群", fake.wecom())["id"]
    fake.mode = "error"
    limited = notifier.send(cid, "你好", "")
    assert "45009" in limited["detail"] and "每分钟最多 20 条" in limited["detail"]
    fake.mode = "echo"
    echoed = notifier.send(cid, "你好", "")
    assert WECOM_KEY not in echoed["detail"] and "••••" in echoed["detail"]
    no_secrets(notifier.log(10))


@pytest.mark.parametrize("hook", [
    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send",
    "https://qyapi.weixin.qq.com/cgi-bin/webhook/sendx?key=693a91f6-7xxx-4bc4-97a0-0ec2sifa5aaa",
    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=has space in it&x=1",
    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?token=693a91f6-7xxx-4bc4-97a0-0ec2sifa5aaa",
])
def test_bad_wecom_webhooks_are_refused(notifier, hook):
    with pytest.raises(NotifyError):
        notifier.create("wecom", "坏的", {"webhook": hook})


def test_changing_a_query_token_webhook_host_needs_nothing_else(notifier, fake):
    """钉钉、企业微信的地址本身就是密钥：换地址就是重填它，别的密钥（加签）照旧要重填。"""
    cid = notifier.create("dingtalk", "钉钉群", fake.dingtalk(signed=True))["id"]
    with pytest.raises(NotifyError, match="加签密钥"):
        notifier.update(cid, values={"webhook": fake.dingtalk()["webhook"].replace("127.0.0.1", "localhost")})
    moved = notifier.update(cid, values={"webhook": fake.dingtalk()["webhook"].replace("127.0.0.1", "localhost"),
                                         "sign_secret": ""})
    assert moved["secrets_set"] == {"webhook": True, "sign_secret": False}


# ------------------------------------------------------------------ 邮件 ----

def make_email(notifier: Notifier, smtp: FakeSMTP, **extra) -> str:
    name = f"邮箱 {len(notifier.channels()) + 1}"                # 名字不能重复（助手按名字找渠道）
    return notifier.create("email", name, smtp.values(**extra))["id"]


def test_email_is_a_plain_text_message_to_every_recipient(notifier, smtp):
    cid = make_email(notifier, smtp, to_addrs="me@example.com，other@example.org; me@example.com")
    res = notifier.send(cid, "平安银行触发了价格警报：现价 10.50", "价格警报")
    assert res["ok"] is True and res["detail"].startswith("已发送")
    got = smtp.messages[-1]
    assert got["from"] == SMTP_USER and got["to"] == ["me@example.com", "other@example.org"]
    msg = email.message_from_bytes(got["data"], policy=email.policy.default)
    assert msg["Subject"] == "价格警报" and msg["From"] == SMTP_USER
    assert msg["To"] == "me@example.com, other@example.org"
    assert msg.get_body().get_content().strip() == "平安银行触发了价格警报：现价 10.50"
    assert msg["Message-ID"].endswith("@example.com>")             # 邮件编号用发件人的域名
    assert smtp.ehlo == ["[127.0.0.1]"]                            # 不报这台电脑的名字
    assert smtp.logins == [SMTP_USER]
    no_secrets(notifier.log(5))


def test_email_sender_and_subject_defaults(notifier, smtp):
    cid = make_email(notifier, smtp, from_addr="alerts@example.net")
    notifier.send(cid, "没有标题的通知", "")
    msg = email.message_from_bytes(smtp.messages[-1]["data"], policy=email.policy.default)
    assert msg["Subject"] == "通知" and msg["From"] == "alerts@example.net"
    assert smtp.messages[-1]["from"] == "alerts@example.net"
    assert notifier.test(cid)["ok"] is True
    msg = email.message_from_bytes(smtp.messages[-1]["data"], policy=email.policy.default)
    assert msg["Subject"] == "测试通知" and "看盘助手" not in msg.get_body().get_content()


def test_email_failures_are_explained_without_the_password(notifier, smtp):
    cid = make_email(notifier, smtp)
    smtp.mode = "auth"
    res = notifier.send(cid, "你好", "标题")
    assert res["ok"] is False and "不让登录" in res["detail"] and "授权码" in res["detail"]
    smtp.mode = "echo"
    echoed = notifier.send(cid, "你好", "标题")
    assert echoed["ok"] is False and SMTP_PASSWORD not in echoed["detail"] and "••••" in echoed["detail"]
    assert not smtp.messages
    no_secrets(notifier.log(10))

    smtp.mode = "ok"
    partly = make_email(notifier, smtp, to_addrs="me@example.com, reject@example.com")
    some = notifier.send(partly, "你好", "")
    assert some["ok"] is True and "reject@example.com" in some["detail"] and "被拒" in some["detail"]
    nobody = make_email(notifier, smtp, to_addrs="reject@example.com")
    none = notifier.send(nobody, "你好", "")
    assert none["ok"] is False and "收件人都被" in none["detail"] and "550" in none["detail"]


def test_starttls_that_fails_sends_nothing_and_never_logs_in_in_the_clear(notifier, smtp):
    cid = make_email(notifier, smtp, security="starttls")
    res = notifier.send(cid, "你好", "")                          # 模拟服务器没说支持 STARTTLS
    assert res["ok"] is False and "不支持 STARTTLS" in res["detail"] and "不会退回" in res["detail"]
    smtp.starttls = True                                          # 说支持，真要升级时回 454
    res = notifier.send(cid, "你好", "")
    assert res["ok"] is False and "454" in res["detail"] and "不会退回" in res["detail"]
    assert not smtp.logins and not smtp.messages
    assert "AUTH" not in smtp.commands and "MAIL" not in smtp.commands


def test_ssl_against_a_plain_server_fails_the_handshake(notifier, smtp):
    cid = make_email(notifier, smtp, security="ssl")
    res = notifier.send(cid, "你好", "")
    assert res["ok"] is False and ("加密握手" in res["detail"] or "断开" in res["detail"])
    assert not smtp.logins and not smtp.messages


def test_slow_or_missing_mail_servers_fail_fast(notifier, smtp, monkeypatch):
    monkeypatch.setattr(notify_mod, "SMTP_TIMEOUT", 0.5)
    smtp.mode = "slow"
    smtp.delay = 2.0
    cid = make_email(notifier, smtp)
    started = time.monotonic()
    res = notifier.send(cid, "你好", "")
    assert res["ok"] is False and "0.5 秒" in res["detail"] and time.monotonic() - started < 2.0
    gone = notifier.create("email", "没人的端口", {**smtp.values(), "smtp_port": "1"})["id"]
    res = notifier.send(gone, "你好", "")
    assert res["ok"] is False and "127.0.0.1:1" in res["detail"]


def test_real_connections_verify_certificates_and_hide_the_host_name(monkeypatch):
    seen = {}

    class Recorder:
        def __init__(self, host, port, **kw):
            seen.update(host=host, port=port, **kw)

        def starttls(self, context):
            seen["starttls"] = context

        def close(self):
            pass

    monkeypatch.setattr(notify_mod.smtplib, "SMTP_SSL", Recorder)
    monkeypatch.setattr(notify_mod.smtplib, "SMTP", Recorder)
    notify_mod.smtp_connect("smtp.example.com", 465, "ssl")
    ctx = seen["context"]
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    assert seen["local_hostname"] == "[127.0.0.1]" and seen["timeout"] == notify_mod.SMTP_TIMEOUT
    seen.clear()
    notify_mod.smtp_connect("smtp.example.com", 587, "starttls")
    assert seen["starttls"].verify_mode == ssl.CERT_REQUIRED and seen["local_hostname"] == "[127.0.0.1]"
    with pytest.raises(NotifyError, match="这台电脑自己"):
        notify_mod.smtp_connect("smtp.example.com", 25, "none")


@pytest.mark.parametrize("values, why", [
    ({"smtp_host": "smtp://smtp.example.com"}, "只填主机名"),
    ({"smtp_host": "smtp.example.com:465"}, "只填主机名"),
    ({"smtp_host": "bad_host"}, "主机名不对"),
    ({"smtp_port": "0"}, "端口"),
    ({"smtp_port": "abc"}, "端口"),
    ({"security": "tls13"}, "加密方式"),
    ({"to_addrs": ""}, "要填"),
    ({"to_addrs": "not-an-address"}, "不像邮箱地址"),
    ({"to_addrs": ",".join(f"u{i}@example.com" for i in range(11))}, "1 到 10 个"),
    ({"from_addr": "me at example"}, "发件人"),
    ({"username": "not an address"}, "空格"),
    ({"username": "plainuser"}, "发件人"),
    ({"smtp_host": "smtp.example.com", "security": "none"}, "这台电脑自己"),
    ({"password": "two\nlines"}, "不能换行"),
])
def test_bad_email_settings_are_refused(notifier, values, why):
    base = {"smtp_host": "127.0.0.1", "smtp_port": "2525", "security": "none", "username": SMTP_USER,
            "password": SMTP_PASSWORD, "to_addrs": "me@example.com"}
    with pytest.raises(NotifyError, match=why):
        notifier.create("email", "坏的", {**base, **values})


def test_email_host_or_port_change_needs_the_password_again(notifier, smtp):
    made = notifier.create("email", "我的邮箱", smtp.values())
    assert made["fields"]["password"] != SMTP_PASSWORD and made["secrets_set"] == {"password": True}
    assert made["fields"]["smtp_host"] == "127.0.0.1" and made["fields"]["security"] == "none"
    with pytest.raises(NotifyError, match="密码或授权码"):
        notifier.update(made["id"], values={"smtp_port": "2526"})
    with pytest.raises(NotifyError, match="这台电脑自己"):
        notifier.update(made["id"], values={"smtp_host": "smtp.example.com", "password": SMTP_PASSWORD})
    moved = notifier.update(made["id"], values={"smtp_host": "smtp.example.com", "security": "ssl",
                                                "password": SMTP_PASSWORD})
    assert moved["fields"]["smtp_host"] == "smtp.example.com"
    renamed = notifier.update(made["id"], values={"to_addrs": "a@example.com, b@example.com"})
    assert renamed["fields"]["to_addrs"] == "a@example.com, b@example.com"


# ------------------------------------------------------------------ 接口 ----

def test_http_routes_for_the_new_kinds(client, fake, smtp):
    kinds_ = client.get("/api/agent/notify/kinds").json()["kinds"]
    assert {"dingtalk", "wecom", "email"} <= {k["kind"] for k in kinds_}
    made = client.post("/api/agent/notify/channels", json={"kind": "dingtalk", "name": "钉钉",
                                                           "values": fake.dingtalk(keyword="行情")}, headers=CSRF)
    assert made.status_code == 200
    no_secrets(made.json())
    tested = client.post(f"/api/agent/notify/channels/{made.json()['id']}/test", headers=CSRF).json()
    assert tested["ok"] is True
    content = fake.requests[-1]["body"]["text"]["content"]
    assert content.startswith("行情\n测试通知") and "看盘助手" not in content

    mail = client.post("/api/agent/notify/channels", json={"kind": "email", "name": "邮件",
                                                           "values": {**smtp.values(), "smtp_port": smtp.port}},
                       headers=CSRF)
    assert mail.status_code == 200
    no_secrets(mail.json())
    assert client.post(f"/api/agent/notify/channels/{mail.json()['id']}/test", headers=CSRF).json()["ok"] is True
    refused = client.post("/api/agent/notify/channels", json={"kind": "email", "name": "明文", "values": {
        **smtp.values(), "smtp_host": "smtp.example.com"}}, headers=CSRF)
    assert refused.status_code == 400 and "这台电脑自己" in refused.json()["error"]
    no_secrets(client.get("/api/agent/notify/channels").json())
    no_secrets(client.get("/api/agent/notify/log").json())
