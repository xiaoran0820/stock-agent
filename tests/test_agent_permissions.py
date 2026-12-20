"""助手模块第 1~3 项：权限档和批准卡片、计划模式、撤销 / 重做 / 从这里改 / 分叉。

真实的对话编排（ChatService）+ 直连大脑（DirectBrain）+ 本地模拟的模型服务（tests/fake_llm.py 的 CALL 剧本），
一轮一轮实际跑；工具执行换成只动本机数据库的替身（不联网）。
"""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import anthropic
import pytest
from fastapi.testclient import TestClient

from stockagent import tools as legacy
from stockagent.aiprofile import ApiProfile
from stockagent.brain import direct, wire
from stockagent.brain.direct import NOT_CONNECTED, DirectBrain, TurnInfo
from stockagent.brain.prompts import assistant_prompt
from stockagent.chat import ChatError, ChatService
from stockagent.config import Settings
from stockagent.server.agent import policy
from stockagent.server.agent import service as service_mod
from stockagent.server.agent.approvals import EXTERNAL, STATE_TEXT, ApprovalError, Approvals
from stockagent.server.agent.bots import BotError, Bots
from stockagent.server.agent.catalog import Entry
from stockagent.server.agent.changes import ChangeError
from stockagent.server.agent.db import AgentDB
from stockagent.server.agent.hooks import AgentHooks
from stockagent.server.agent.service import PLAN_GO, PLAN_REFUSED, AgentService
from stockagent.server.agent_api import calls as call_log
from stockagent.server.agent_api import catalog as api_catalog
from stockagent.server.agent_api import mcp as api_mcp
from stockagent.server.app import create_app
from stockagent.server.registry import ModuleState, Registry
from stockagent.store import Store
from stockagent.tools import ToolContext, ToolResult

from .conftest import skip_sleep
from .fake_llm import CALL_TEXT, GOOD_KEY, M2, FakeLLM

CSRF = {"X-Requested-With": "stockagent"}
STOCKS = {"600519": ("600519.SH", "贵州茅台"), "000001": ("000001.SZ", "平安银行"), "00700": ("00700.HK", "腾讯控股")}
ADD_MAOTAI = 'CALL update_watchlist {"add": ["600519"]}'


def wait_for(pred, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = pred()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("等不到预期的状态")


def fake_execute(name: str, args: dict, ctx: ToolContext) -> ToolResult:
    """原有工具的替身：自选股真的改本机数据库（撤销要核对它），其余回一份固定行情。"""
    if name == "update_watchlist":
        added, removed = [], []
        for code in args.get("add") or []:
            symbol, title = STOCKS[code]
            if ctx.store.watchlist_add(symbol, title, "CN", "stock"):
                added.append(symbol)
        for code in args.get("remove") or []:
            if ctx.store.watchlist_remove(STOCKS[code][0]):
                removed.append(STOCKS[code][0])
        return ToolResult({"added": added, "removed": removed,
                           "watchlist": [w["symbol"] for w in ctx.store.watchlist()]})
    return ToolResult({"quotes": [{"symbol": "600519.SH", "price": 1485.75}]})


def clear_watchlist(store: Store) -> None:
    for w in store.watchlist():                                               # 新库自带几只示例股票
        store.watchlist_remove(w["symbol"])


class Profiles:
    def __init__(self, profile: ApiProfile | None) -> None:
        self.profile = profile

    def get(self) -> ApiProfile | None:
        return self.profile


class Rig:
    """一套对话：本机数据库 + 对话编排 + 直连大脑 + 助手模块（和 server/agent/api.py 的 register 装法一样）。"""

    def __init__(self, llm: FakeLLM, fmt: str, data_dir=None) -> None:
        self.llm, self.fmt = llm, fmt
        self.store = Store(":memory:")
        clear_watchlist(self.store)
        profile = ApiProfile(provider="other", format=fmt, base_url=llm.url if fmt == "anthropic" else llm.url + "/v1",
                             model="test-model", api_key=GOOD_KEY)
        self.profiles = Profiles(profile)
        self.brain = DirectBrain(ToolContext(self.store), self.profiles)
        self.chat = ChatService(self.store, self.brain)
        self.svc = AgentService(SimpleNamespace(data_dir=data_dir, fake_brain=False), self.store, self.chat,
                                self.profiles)
        self.brain.hooks = AgentHooks(self.svc)
        self.chat.on_delete.append(self.svc.forget)

    def new(self, **settings) -> str:
        cid = self.store.create_conversation()["id"]
        if settings:
            self.svc.update(cid, settings)
        return cid

    def send(self, cid: str, text: str, origin: str = "local") -> int:
        """像页面那样发一条（页面的发消息接口会标上这一轮是不是这台电脑上发起的）。"""
        return self.chat.send(cid, text, turn_data={"origin": origin} if origin else None)["message"]["id"]

    def idle(self, cid: str, timeout: float = 10.0) -> list[dict]:
        wait_for(lambda: not self.chat.busy(cid), timeout)
        return self.store.messages(cid)

    def say(self, cid: str, text: str) -> tuple[int, list[dict]]:
        mid = self.send(cid, text)
        return mid, self.idle(cid)

    def waiting(self, cid: str) -> dict:
        """等到有一张在等批准的卡片（记录建好、卡片消息也落了库）。"""
        return wait_for(lambda: next((a for a in self.svc.approvals.waiting(cid) if a["message_id"]), None))

    def symbols(self) -> list[str]:
        return [w["symbol"] for w in self.store.watchlist()]

    def sent(self, index: int = -1) -> str:
        """发给模型的某个请求里的全部消息（转成文字，方便查有没有某句话）。"""
        return json.dumps(self.llm.bodies[index]["messages"], ensure_ascii=False)

    def offered(self, index: int = -1) -> list[str]:
        tools = self.llm.bodies[index].get("tools") or []
        return [t["name"] if self.fmt == "anthropic" else t["function"]["name"] for t in tools]

    def system(self, index: int = -1) -> str:
        body = self.llm.bodies[index]
        if self.fmt == "anthropic":
            return body["system"] if isinstance(body["system"], str) else body["system"][0]["text"]
        return body["messages"][0]["content"]


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(legacy, "execute", fake_execute)
    skip_sleep(monkeypatch, wire, anthropic)                                  # 重试不用真的等（只跳过这两处的，见 conftest）
    yield fake
    fake.close()


@pytest.fixture(params=["openai", "anthropic"])
def rig(request, llm):
    made = Rig(llm, request.param)
    yield made
    made.svc.close()


@pytest.fixture
def one(llm):
    """只跑一种格式就够的（权限判定和接口格式无关）。"""
    made = Rig(llm, "openai")
    yield made
    made.svc.close()


def kinds(messages: list[dict]) -> list[str]:
    return [m["kind"] for m in messages]


def card(messages: list[dict], kind: str) -> dict:
    return next(m for m in reversed(messages) if m["kind"] == kind)


# ------------------------------------------------------------------ 判定表 ----

def test_decision_table():
    d = policy.decide
    assert d("read_only", False, ["read"]) == "run"                           # 只读的什么档都直接做
    assert d("read_only", True, ["read"]) == "run"
    for level in policy.LEVELS:                                               # 计划模式：会改东西的一律不许
        assert d(level, True, ["write"]) == d(level, True, ["delete"]) == d(level, True, ["external"]) == "refuse"
    assert d("full", False, ["delete"]) == d("full", False, ["write", "external"]) == "run"
    assert d("read_only", False, ["write"]) == d("read_only", False, ["external"]) == "ask"
    assert d("read_only", False, ["write"], allowed=True) == "run"           # 点过"这次对话都允许"
    assert d("read_only", False, ["delete"], allowed=True) == "ask"          # 删除除外
    assert d("read_only", False, ["delete"], created_here=True) == "ask"     # 只读档：自己建的也要问
    assert d("auto", False, ["write"]) == d("auto", False, ["external"]) == "run"
    assert d("auto", False, ["delete"]) == "ask"
    assert d("auto", False, ["delete"], created_here=True) == "run"
    assert d("auto", False, ["teleport"]) == "ask"                            # 认不出的标签按删除对待
    assert d("auto", False, ["teleport"], created_here=True, allowed=True) == "ask"
    assert d("whatever", False, ["write"]) == "ask"                           # 认不出的档位按只读档
    for level in ("read_only", "auto"):                                       # 跑代码：只读档、自动档每次都问（方案 8.10）
        assert d(level, False, ["code"]) == d(level, False, ["code"], allowed=True, created_here=True) == "ask"
        assert d(level, False, ["write", "delete", "external", "code"], created_here=True) == "ask"
    assert d("full", False, ["code"]) == "run" and d("auto", True, ["code"]) == "refuse"
    assert not policy.rememberable(["code"]) and not policy.rememberable(["write", "code"])
    assert "不问就运行代码" in policy.LEVEL_INFO["full"]["hint"] and "运行代码" in policy.LEVEL_INFO["auto"]["hint"]
    assert policy.rememberable(["write", "external"]) and not policy.rememberable(["delete"])
    assert not policy.rememberable(["write", "teleport"])
    for level in ("read_only", "auto"):                                       # 装上的模块的工具：先问，可以"都允许"
        assert d(level, False, ["read"], unverified=True) == d(level, False, ["write"], unverified=True) == "ask"
        assert d(level, False, ["read"], unverified=True, allowed=True) == "run"
        assert d(level, False, ["delete"], unverified=True, allowed=True, created_here=True) == "ask"
    assert d("full", False, ["read"], unverified=True) == "run" and d("auto", True, ["read"], unverified=True) == "refuse"
    assert policy.rememberable([policy.UNVERIFIED]) and not policy.rememberable(["code", policy.UNVERIFIED])
    assert "没核对过" in policy.describe_risks([policy.UNVERIFIED])
    assert policy.stricter("read_only", "auto") and policy.stricter("auto", "full")
    assert not policy.stricter("full", "read_only") and not policy.stricter("auto", "auto")


# ------------------------------------------------------------------ 权限档 ----

def test_auto_level_changes_the_watchlist_without_asking(rig):
    cid = rig.new()
    assert rig.svc.convs.get(cid)["permission"] == "auto"                     # 默认：和以前一样，改自选股不用先问
    mid, messages = rig.say(cid, ADD_MAOTAI)
    assert rig.symbols() == ["600519.SH"]
    assert kinds(messages) == ["text", "text", "tool", "text"]                # 没有批准卡片
    assert [m["content"]["text"] for m in messages if m["kind"] == "text"][1:] == [CALL_TEXT, M2]
    assert messages[2]["content"]["status"] == "ok"
    assert "update_watchlist" in rig.offered(0)
    system = rig.system(0)
    assert system.startswith(assistant_prompt()) and "## 改动和批准" in system and "计划模式（现在开着）" not in system
    [change] = rig.svc.changes.list(cid)                                      # 改动记在这一轮（用户那条消息）名下
    assert change["turn_id"] == str(mid) and change["undoable"] and change["objects"] == ["watchlist:600519.SH"]


def test_read_only_level_waits_for_approval_then_runs(rig):
    cid = rig.new(permission="read_only")
    rig.send(cid, ADD_MAOTAI)
    pending = rig.waiting(cid)
    assert rig.chat.busy(cid) and rig.symbols() == []                         # 等批准的时候什么都没做
    shown = card(rig.store.messages(cid), "approval")["content"]
    assert shown["state"] == "waiting" and shown["approval_id"] == pending["id"]
    assert shown["tool"] == "update_watchlist" and shown["risks"] == ["write"] and shown["risk_text"] == "改动本机数据"
    assert shown["rememberable"] is True and shown["timeout"] == service_mod.WAIT_SECONDS
    assert json.loads(shown["args"]) == {"add": ["600519"]}

    decided = rig.svc.approvals.decide(pending["id"], "allow")
    assert decided["state"] == "allowed"
    messages = rig.idle(cid)
    assert rig.symbols() == ["600519.SH"]
    assert card(messages, "approval")["content"]["state"] == "allowed"
    assert "用户批准后执行的" in rig.sent()                                     # 模型知道这一步是批准后做的
    assert messages[-1]["kind"] == "text" and messages[-1]["content"]["text"] == M2
    with pytest.raises(ApprovalError) as again:                               # 点过的卡片不能再点
        rig.svc.approvals.decide(pending["id"], "deny")
    assert again.value.status == 409


def test_denied_step_is_reported_to_the_model_and_nothing_changes(rig):
    cid = rig.new(permission="read_only")
    rig.send(cid, ADD_MAOTAI)
    rig.svc.approvals.decide(rig.waiting(cid)["id"], "deny", "先不加")
    messages = rig.idle(cid)
    assert rig.symbols() == []
    assert card(messages, "approval")["content"]["state"] == "denied"
    tool = card(messages, "tool")["content"]
    assert tool["status"] == "error" and tool["error"] == STATE_TEXT["denied"]
    assert STATE_TEXT["denied"] in rig.sent()
    assert rig.svc.changes.list(cid) == []                                    # 没做的不记改动


def test_allow_for_this_conversation(one):
    cid = one.new(permission="read_only")
    one.send(cid, ADD_MAOTAI)
    one.svc.approvals.decide(one.waiting(cid)["id"], "allow_conversation")
    one.idle(cid)
    [allowance] = one.svc.view(cid)["allowances"]
    assert (allowance["tool"], allowance["risks"]) == ("update_watchlist", ["write"])

    _, messages = one.say(cid, 'CALL update_watchlist {"add": ["000001"]}')     # 同一种操作不再问
    assert one.symbols() == ["600519.SH", "000001.SZ"]
    assert kinds(messages).count("approval") == 1

    other = one.new(permission="read_only")                                   # 别的对话照样问
    one.send(other, 'CALL update_watchlist {"add": ["00700"]}')
    one.svc.approvals.decide(one.waiting(other)["id"], "deny")
    one.idle(other)

    one.svc.update(cid, {"permission": "full"})                               # 放宽：之前的"都允许"留着
    assert len(one.svc.view(cid)["allowances"]) == 1
    one.svc.update(cid, {"permission": "read_only"})                          # 调严：作废
    assert one.svc.view(cid)["allowances"] == []
    one.send(cid, 'CALL update_watchlist {"remove": ["000001"]}')
    one.svc.approvals.decide(one.waiting(cid)["id"], "allow_conversation")
    one.idle(cid)
    aid = one.svc.view(cid)["allowances"][0]["id"]
    assert one.svc.approvals.revoke(cid, aid) and one.svc.view(cid)["allowances"] == []   # 页面上也能收回
    assert not one.svc.approvals.revoke(other, aid)


class Notes:
    """助手自己的数据的替身（记忆、知识库这些以后照这个样子接）：建、删都带 _change，能撤销。"""

    def __init__(self, svc: AgentService) -> None:
        self.items = {"n0": "以前就有的笔记"}
        svc.catalog.add_own(Entry("add_note", "记一条笔记", "记一条笔记", {"type": "object"}, ["write"], self.add))
        svc.catalog.add_own(Entry("delete_note", "删一条笔记", "删一条笔记", {"type": "object"}, ["delete"], self.delete,
                                  target="id", object_kind="note"))
        svc.catalog.add_own(Entry("send_note", "把笔记发出去", "发到通知渠道", {"type": "object"}, ["external"],
                                  lambda args, ctx: ToolResult({"sent": True})))
        svc.changes.register("note", self.undo, self.redo)

    def add(self, args: dict, ctx) -> ToolResult:
        nid = args["id"]
        self.items[nid] = args.get("text", "")
        return ToolResult({"id": nid, "_change": {"kind": "note", "op": "create", "objects": [f"note:{nid}"],
                                                  "id": nid, "text": self.items[nid]}})

    def delete(self, args: dict, ctx) -> ToolResult:
        nid = args["id"]
        text = self.items.pop(nid)
        return ToolResult({"deleted": nid, "_change": {"kind": "note", "op": "delete", "objects": [f"note:{nid}"],
                                                       "id": nid, "text": text}})

    def undo(self, data: dict) -> None:
        if data["op"] == "create":
            self.items.pop(data["id"], None)
        else:
            self.items[data["id"]] = data["text"]

    def redo(self, data: dict) -> None:
        self.undo({**data, "op": "delete" if data["op"] == "create" else "create"})


def test_deleting_is_asked_every_time_except_what_this_conversation_just_made(one):
    notes = Notes(one.svc)
    cid = one.new()
    first, messages = one.say(cid, 'CALL add_note {"id": "n1", "text": "刚记的"}')
    assert "n1" in notes.items and "approval" not in kinds(messages)
    first_delete, messages = one.say(cid, 'CALL delete_note {"id": "n1"}')     # 这段对话自己建的：自动档不问
    assert "n1" not in notes.items and "approval" not in kinds(messages)

    one.send(cid, 'CALL delete_note {"id": "n0"}')                            # 以前就有的：要问
    pending = one.waiting(cid)
    assert pending["rememberable"] is False
    shown = card(one.store.messages(cid), "approval")["content"]
    assert shown["risks"] == ["delete"] and shown["rememberable"] is False
    with pytest.raises(ApprovalError) as refused:                             # 删除不能"这次对话都允许"
        one.svc.approvals.decide(pending["id"], "allow_conversation")
    assert refused.value.status == 400
    one.svc.approvals.decide(pending["id"], "allow")
    one.idle(cid)
    assert "n0" not in notes.items

    one.svc.undo(cid, str(first_delete))                                      # 撤销删除：n1 回来了
    assert notes.items["n1"] == "刚记的"
    one.svc.undo(cid, str(first))                                             # 再撤销创建：n1 又没了
    assert "n1" not in notes.items
    notes.items["n1"] = "别处建的"                                             # 撤掉的创建不再算"这段对话自己建的"
    one.send(cid, 'CALL delete_note {"id": "n1"}')
    one.svc.approvals.decide(one.waiting(cid)["id"], "deny")
    one.idle(cid)
    assert notes.items["n1"] == "别处建的"

    one.svc.update(cid, {"permission": "read_only"})                          # 只读档：自己建的也要问
    one.send(cid, 'CALL add_note {"id": "n2"}')
    one.svc.approvals.decide(one.waiting(cid)["id"], "allow")
    one.idle(cid)
    one.send(cid, 'CALL delete_note {"id": "n2"}')
    assert one.waiting(cid)["tool"] == "delete_note"
    one.svc.approvals.decide(one.waiting(cid)["id"], "deny")
    one.idle(cid)


class Runner:
    """跑代码的工具的替身（真的在运行环境 server/runtime 里，tx-runtime 做）；另有一个动用资金的工具，只为核对它永远不执行。"""

    def __init__(self, svc: AgentService) -> None:
        self.ran: list[str] = []
        svc.catalog.add_own(Entry("run_python", "运行 Python", "跑一段代码", {"type": "object"}, ["code"], self.run))
        svc.catalog.add_own(Entry("place_order", "下单", "", {"type": "object"}, ["funds"],
                                  lambda args, ctx: ToolResult({"ordered": True})))

    def run(self, args: dict, ctx) -> ToolResult:
        self.ran.append(args["code"])
        return ToolResult({"stdout": "2\n"})


def test_running_code_shows_the_code_and_follows_the_levels(one):
    runner = Runner(one.svc)
    code = "import os\nprint(1 + 1)"
    call = "CALL run_python " + json.dumps({"code": code}, ensure_ascii=False)
    cid = one.new(permission="read_only")
    one.send(cid, call)                                                       # 只读档：跑代码前先问
    pending = one.waiting(cid)
    shown = card(one.store.messages(cid), "approval")["content"]
    assert shown["code"] == code and "没有沙箱" in shown["code_note"]          # 卡片上看得到要跑的代码
    assert shown["risks"] == ["code"] and shown["risk_text"] == "运行代码" and pending["code"] == code
    one.svc.approvals.decide(pending["id"], "allow")
    one.idle(cid)
    assert runner.ran == [code]

    auto = one.new()                                                          # 自动档也先问（方案 8.10，不照 Talyx）
    one.send(auto, call)
    pending = one.waiting(auto)
    assert pending["code"] == code and pending["rememberable"] is False
    with pytest.raises(ApprovalError, match="运行代码每次都要单独批准"):
        one.svc.approvals.decide(pending["id"], "allow_conversation")
    one.svc.approvals.decide(pending["id"], "allow")
    one.idle(auto)
    assert runner.ran == [code, code]

    full = one.new(permission="full")                                         # 完全档：不问就跑
    _, messages = one.say(full, call)
    assert "approval" not in kinds(messages) and runner.ran == [code, code, code]


def test_code_from_other_devices_does_not_run_and_long_code_is_not_cut(one):
    runner = Runner(one.svc)
    call = 'CALL run_python {"code": "print(3)"}'
    for origin in ("remote", ""):                                             # 别的设备发起的、没标来源的：完全档也不跑
        cid = one.new(permission="full")
        one.send(cid, call, origin=origin)
        messages = one.idle(cid)
        tool = next(m for m in messages if m["kind"] == "tool")
        assert tool["content"]["status"] == "error" and "允许别的设备使用" in tool["content"]["error"]
        assert "approval" not in kinds(messages) and runner.ran == []

    one.svc.remote_code_ok = lambda: True                                     # 运行环境放行了别的设备
    allowed = Entry("run_cell", "跑一格", "", {"type": "object"}, ["code"], runner.run)
    allowed.code_for = lambda args: "x = 1\n" * 30_000                       # 跑笔记本的一格：代码不在参数里
    one.svc.catalog.add_own(allowed)
    cid = one.new()
    _, messages = one.say(cid, 'CALL run_cell {"cell": "c1", "code": "ignored"}')
    assert "超过批准卡片能完整显示的 100000 个" in card(messages, "tool")["content"]["error"]
    allowed.code_for = lambda args: ""                                         # 给不出代码：要问的档位里不跑
    _, messages = one.say(cid, 'CALL run_cell {"cell": "c1"}')
    assert "没有给出要跑的代码全文" in card(messages, "tool")["content"]["error"]
    allowed.code_for = lambda args: "x = 1\n" * 10_000                        # 60000 字：卡片上给全文
    one.send(cid, 'CALL run_cell {"cell": "c1", "code": "ignored"}', origin="remote")
    pending = one.waiting(cid)
    assert pending["code"] == "x = 1\n" * 10_000
    assert card(one.store.messages(cid), "approval")["content"]["code"] == "x = 1\n" * 10_000
    one.svc.approvals.decide(pending["id"], "deny")
    one.idle(cid)
    assert runner.ran == []



def test_the_code_that_runs_is_the_code_shown_on_the_card(one, monkeypatch):
    """代码不在参数里、靠 code_for 现取的（笔记本的一格）：批准后把卡片上那份放进 _shown_code 交回去，
    那一格在给人看过以后又被改了，工具据此不跑（tx-runtime-notes 9.4）。调用记录里不带这一项。"""
    log = call_log.CallLog(":memory:")
    monkeypatch.setattr(call_log, "_log", log)
    cell = {"source": "print(1)"}
    got: list[dict] = []

    def run_cell(args: dict, ctx) -> ToolResult:                              # 和运行环境的 runtime_notebook_run 一样核对
        got.append(dict(args))
        if isinstance(args.get("_shown_code"), str) and args["_shown_code"] != cell["source"]:
            return ToolResult({"error": "这一格在给用户看过以后又改过了，没有跑"}, is_error=True)
        return ToolResult({"stdout": "1\n"})

    entry = Entry("run_cell", "跑一格", "", {"type": "object"}, ["code"], run_cell)
    entry.code_for = lambda args: cell["source"]
    one.svc.catalog.add_own(entry)
    cid = one.new()                                                           # 自动档：跑代码也先问
    one.send(cid, 'CALL run_cell {"cell": "c1"}')
    one.svc.approvals.decide(one.waiting(cid)["id"], "allow")
    one.idle(cid)
    assert got == [{"cell": "c1", "_shown_code": "print(1)"}]
    assert "_shown_code" not in json.dumps(log.list(), ensure_ascii=False)

    one.send(cid, 'CALL run_cell {"cell": "c1"}')
    pending = one.waiting(cid)
    assert pending["code"] == "print(1)"
    cell["source"] = "print(2)"                                               # 卡片给人看过以后，那一格被改了
    one.svc.approvals.decide(pending["id"], "allow")
    messages = one.idle(cid)
    assert got[-1] == {"cell": "c1", "_shown_code": "print(1)"}
    assert "又改过了" in card(messages, "tool")["content"]["error"]

    full = one.new(permission="full")                                         # 完全档不问，也就没有"看过的那份"
    one.say(full, 'CALL run_cell {"cell": "c1"}')
    assert got[-1] == {"cell": "c1"}
    run_python = Runner(one.svc)                                              # 代码就在参数里的：参数本身就是看过的那份
    one.send(cid, 'CALL run_python {"code": "print(3)"}')
    one.svc.approvals.decide(one.waiting(cid)["id"], "allow")
    one.idle(cid)
    assert run_python.ran == ["print(3)"]
    log.close()

def test_effect_labels_are_the_catalogs():
    assert policy.EFFECTS == api_catalog.EFFECTS                              # 副作用标签只有一套（方案 8.10）
    assert set(policy.EFFECT_INFO) == set(api_catalog.EFFECTS)


@pytest.mark.parametrize("effects", [["code"], ["code", "write"]])
def test_code_asks_every_time_below_full(one, effects):
    ran: list[str] = []
    one.svc.catalog.add_own(Entry("run_it", "跑代码", "", {"type": "object"}, effects,
                                  lambda args, ctx: ran.append(args["code"]) or ToolResult({"ok": True})))
    call = 'CALL run_it {"code": "print(1)"}'
    for level in ("read_only", "auto"):
        cid = one.new(permission=level)
        for _ in range(2):                                                    # 批准过一次，下一次照样问
            one.send(cid, call)
            pending = one.waiting(cid)
            shown = card(one.store.messages(cid), "approval")["content"]
            assert shown["rememberable"] is False and pending["rememberable"] is False   # 卡片上没有"都允许"
            assert shown["code"] == "print(1)"
            one.svc.approvals.decide(pending["id"], "allow")
            one.idle(cid)
    assert ran == ["print(1)"] * 4
    cid = one.new(permission="full")
    _, messages = one.say(cid, call)
    assert "approval" not in kinds(messages) and len(ran) == 5
    plan = one.new(plan_mode=True, permission="full")
    _, messages = one.say(plan, call)
    assert "run_it" not in one.offered() and len(ran) == 5                   # 计划模式不跑


def installed_registry(seen: list) -> Registry:
    """一个自带的模块、一个用户从文件装上的模块（builtin=False），各有一个自称只读的工具。"""
    def peek(args: dict) -> dict:
        seen.append(dict(args))
        return {"value": 42}
    tool = {"description": "看一眼", "effects": ["read"], "handler": peek}
    return Registry([ModuleState("demo", "自带的", "x", present=True, ok=True, tools=[{**tool, "name": "demo_peek"}]),
                     ModuleState("mymod", "装上的", "y", present=True, ok=True, builtin=False,
                                 tools=[{**tool, "name": "mymod_peek"}])])


def test_tools_of_installed_modules_are_asked_first(one):
    seen: list = []
    one.svc.registry = installed_registry(seen)
    entries = {e.name: e for e in one.svc.catalog.entries()}
    assert entries["mymod_peek"].installed and entries["mymod_peek"].public()["installed"] is True
    assert not entries["demo_peek"].installed and entries["demo_peek"].trusted_read
    cid = one.new()
    _, messages = one.say(cid, "CALL demo_peek {}")                           # 自带模块的只读工具：直接做
    assert "approval" not in kinds(messages) and len(seen) == 1
    one.send(cid, 'CALL mymod_peek {"x": 1}')                                  # 装上的：自动档也先问
    pending = one.waiting(cid)
    shown = card(one.store.messages(cid), "approval")["content"]
    assert shown["risks"] == [policy.UNVERIFIED] and "没核对过" in shown["risk_text"] and pending["rememberable"]
    assert len(seen) == 1
    one.svc.approvals.decide(pending["id"], "allow_conversation")
    one.idle(cid)
    _, messages = one.say(cid, 'CALL mymod_peek {"x": 2}')                     # 这次对话都允许了：不再问
    assert kinds(messages).count("approval") == 1 and seen[1:] == [{"x": 1}, {"x": 2}]

    plan = one.new(plan_mode=True)                                             # 计划模式：不给
    one.say(plan, "PLAIN 看看")
    assert "demo_peek" in one.offered(-1) and "mymod_peek" not in one.offered(-1)
    full = one.new(permission="full")                                          # 完全档：直接做
    _, messages = one.say(full, 'CALL mymod_peek {"x": 3}')
    assert "approval" not in kinds(messages) and seen[-1] == {"x": 3}

    bots = Bots(one.svc, one.brain.ctx)                                        # Bot 群组的角色、定时任务都不用它
    try:
        tools = {t["name"] for t in bots.meta()["task_tools"]}
        assert "demo_peek" in tools and "mymod_peek" not in tools
        with pytest.raises(BotError, match="装上的模块"):
            bots.create_task("看一眼", "mymod_peek", {}, "nope", [{"kind": "daily", "time": "09:00"}])
        allowed = bots.allowed_tools({"turn_data": {"role": "signal"}})
        assert "demo_peek" in allowed and "mymod_peek" not in allowed
    finally:
        bots.close()


def test_funds_are_never_touched(one):
    Runner(one.svc)
    for level in policy.LEVELS:
        assert policy.decide(level, False, ["funds"]) == "refuse"
        assert policy.decide(level, False, ["write", "funds"], allowed=True) == "refuse"
    cid = one.new(permission="full")
    _, messages = one.say(cid, "CALL place_order {}")
    assert "place_order" not in one.offered()                                 # 模型看不到
    info = TurnInfo({"id": cid, "turn_id": "1"}, one.profiles.profile, None, threading.Event(), None)
    forced = one.svc.run_tool(info, "t1", "place_order", {})                 # 硬调也不执行
    assert forced.is_error and forced.data["error"] == policy.FUNDS_REFUSED
    assert not policy.rememberable(["funds"])


def test_calls_are_recorded_including_the_ones_not_run(one, monkeypatch):
    log = call_log.CallLog(":memory:")
    monkeypatch.setattr(call_log, "_log", log)
    cid = one.new(permission="read_only")
    one.say(cid, "PLAIN 你好")
    one.send(cid, ADD_MAOTAI)
    one.svc.approvals.decide(one.waiting(cid)["id"], "deny")
    one.idle(cid)
    one.svc.update(cid, {"permission": "auto"})
    one.say(cid, ADD_MAOTAI)
    rows = log.list()
    assert [(r["tool"], r["origin"], r["ok"]) for r in rows] == [("update_watchlist", "assistant", True),
                                                                 ("update_watchlist", "assistant", False)]
    assert rows[1]["summary"] == STATE_TEXT["denied"] and rows[0]["effects"] == ["write"]
    one.svc.update(cid, {"plan_mode": True})                                 # 计划模式不许改：记成"没执行"，不是"出错"
    info = TurnInfo({"id": cid, "turn_id": "9"}, one.profiles.profile, None, threading.Event(), None)
    assert one.svc.run_tool(info, "t9", "update_watchlist", {"add": ["600519"]}).data["error"] == PLAN_REFUSED
    rows = log.list()
    assert [r["state"] for r in rows] == ["not_run", "ok", "not_run"] and rows[0]["summary"] == PLAN_REFUSED
    log.close()


def test_external_ai_requests_wait_for_the_user(one):
    Runner(one.svc)
    answers: list[dict] = []
    request = {"tool": "run_python", "title": "运行 Python", "effects": ["code"], "args": {"code": "print(2)"},
               "origin": "external", "client": "Claude Desktop/1.0"}
    worker = threading.Thread(target=lambda: answers.append(one.svc.external_approval(request)))
    worker.start()
    pending = wait_for(lambda: one.svc.approvals.waiting(EXTERNAL))[0]
    assert pending["external"] and pending["code"] == "print(2)" and pending["title"].startswith("Claude Desktop/1.0：")
    assert pending["rememberable"] is False
    with pytest.raises(ApprovalError):
        one.svc.approvals.decide(pending["id"], "allow_conversation")         # 外部的只能一次一批
    one.svc.approvals.decide(pending["id"], "allow")
    worker.join(5)
    assert answers == [{"allowed": True, "reason": STATE_TEXT["allowed"]}]
    assert one.svc.external_approval({**request, "effects": ["funds"]}) == {"allowed": False,
                                                                            "reason": policy.FUNDS_REFUSED}
    # 用户从文件装上的模块自称只读的工具，外部 AI 调也要批准（53019ed）：卡片写明它报的效果核对不了，不写成"改动本机数据"
    installed = {"tool": "mine_peek", "title": "看一眼", "effects": ["read"], "args": {}, "client": "Claude Code",
                 "source": "module:mine", "builtin": False}
    worker = threading.Thread(target=lambda: answers.append(one.svc.external_approval(installed)))
    worker.start()
    pending = wait_for(lambda: one.svc.approvals.waiting(EXTERNAL))[0]
    assert pending["risks"] == [policy.UNVERIFIED] and "没核对过" in policy.describe_risks(pending["risks"])
    one.svc.approvals.decide(pending["id"], "deny")
    worker.join(5)
    assert answers[-1] == {"allowed": False, "reason": STATE_TEXT["denied"]}
    cell = Entry("run_cell", "跑一格", "", {"type": "object"}, ["code"], lambda args, ctx: ToolResult({}))
    cell.code_for = lambda args: "print(4)"                                  # 代码不在参数里：批准后把看过的那份交回去
    one.svc.catalog.add_own(cell)
    worker = threading.Thread(target=lambda: answers.append(one.svc.external_approval(
        {"tool": "run_cell", "effects": ["code"], "args": {"cell": "c1"}, "client": "Claude Code"})))
    worker.start()
    pending = wait_for(lambda: one.svc.approvals.waiting(EXTERNAL))[0]
    assert pending["code"] == "print(4)"
    one.svc.approvals.decide(pending["id"], "allow")
    worker.join(5)
    assert answers[-1] == {"allowed": True, "reason": STATE_TEXT["allowed"], "shown_code": "print(4)"}


def test_full_level_asks_nothing(one):
    notes = Notes(one.svc)
    cid = one.new(permission="full")
    _, messages = one.say(cid, 'CALL delete_note {"id": "n0"}\nCALL send_note {"id": "n1"}')
    assert "n0" not in notes.items and "approval" not in kinds(messages)
    assert [m["content"]["status"] for m in messages if m["kind"] == "tool"] == ["ok", "ok"]


def test_stop_while_waiting_interrupts_the_approval(one):
    cid = one.new(permission="read_only")
    one.send(cid, ADD_MAOTAI)
    pending = one.waiting(cid)
    with pytest.raises(ChatError) as busy:                                    # 这一轮还没完：不能撤销、改、计划
        one.svc.undo(cid, "1")
    assert busy.value.status == 409
    assert one.chat.stop(cid)
    messages = one.idle(cid)
    assert one.svc.approvals.get(pending["id"])["state"] == "interrupted"
    assert card(messages, "approval")["content"]["state"] == "interrupted"
    assert messages[-1]["kind"] == "notice"
    assert one.symbols() == []
    with pytest.raises(ApprovalError) as late:
        one.svc.approvals.decide(pending["id"], "allow")
    assert late.value.status == 409


def test_unanswered_approval_expires(one, monkeypatch):
    monkeypatch.setattr(service_mod, "WAIT_SECONDS", 0.3)
    cid = one.new(permission="read_only")
    _, messages = one.say(cid, ADD_MAOTAI)
    assert card(messages, "approval")["content"]["state"] == "expired"
    assert STATE_TEXT["expired"] in one.sent() and one.symbols() == []


def test_waiting_for_approval_does_not_count_against_the_turn_time_limit(one, monkeypatch):
    monkeypatch.setattr(direct, "TURN_TIMEOUT", 1.5)
    cid = one.new(permission="read_only")
    one.send(cid, ADD_MAOTAI)
    pending = one.waiting(cid)
    time.sleep(2.0)                                                           # 比整轮的时限还长
    one.svc.approvals.decide(pending["id"], "allow")
    messages = one.idle(cid)
    assert "error" not in kinds(messages) and one.symbols() == ["600519.SH"]


def test_waiting_approvals_expire_when_the_service_restarts(tmp_path):
    db = AgentDB(tmp_path / "agent.db")
    first = Approvals(db)
    pending = first.request("c1", "7", "update_watchlist", "修改自选股", {"add": ["600519"]}, ["write"])
    db.close()
    db = AgentDB(tmp_path / "agent.db")
    again = Approvals(db)                                                     # 那一轮的线程已经不在了
    assert again.get(pending["id"])["state"] == "expired" and again.waiting() == []
    with pytest.raises(ApprovalError):
        again.decide(pending["id"], "allow")
    db.close()


def test_unknown_tool_and_tool_errors_do_not_break_the_turn(one):
    def broken(args, ctx):
        raise RuntimeError("boom")
    one.svc.catalog.add_own(Entry("broken_tool", "坏工具", "", {"type": "object"}, ["write"], broken))
    cid = one.new()
    _, messages = one.say(cid, "CALL broken_tool {}")
    [tool] = [m["content"] for m in messages if m["kind"] == "tool"]
    assert tool["status"] == "error" and "工具内部错误（RuntimeError）" in tool["error"]
    assert messages[-1]["content"]["text"] == M2 and one.svc.changes.list(cid) == []     # 出错的不记改动
    info = TurnInfo({"id": cid, "turn_id": "1"}, one.profiles.profile, None, threading.Event(), None)
    unknown = one.svc.run_tool(info, "t1", "no_such_tool", {})
    assert unknown.is_error and "没有名为 no_such_tool 的工具" in unknown.data["error"]


def test_a_conversation_can_pick_its_own_model(one):
    cid = one.new(model="test-model-pro")
    one.say(cid, "PLAIN 你好")
    assert one.llm.bodies[-1]["model"] == "test-model-pro"                    # 同一个接口、同一个密钥，换个模型
    other = one.new()
    one.say(other, "PLAIN 你好")
    assert one.llm.bodies[-1]["model"] == "test-model"


# ---------------------------------------------------------------- 计划模式 ----

def test_plan_mode_only_reads_then_runs_after_the_user_agrees(rig):
    cid = rig.new(plan_mode=True)
    mid, messages = rig.say(cid, ADD_MAOTAI)
    offered = rig.offered()
    assert "update_watchlist" not in offered and "get_quotes" in offered        # 改动类的工具不给模型看
    assert "计划模式（现在开着）" in rig.system()
    assert rig.symbols() == [] and rig.svc.changes.list(cid) == []
    plan = messages[-1]
    assert plan["kind"] == "plan" and plan["content"]["state"] == "waiting"
    assert plan["content"]["turn_id"] == str(mid) and plan["content"]["summary"].startswith("计划")

    info = TurnInfo({"id": cid, "turn_id": str(mid)}, rig.profiles.profile, None, threading.Event(), None)
    forced = rig.svc.run_tool(info, "t9", "update_watchlist", {"add": ["600519"]})   # 模型硬调也不执行
    assert forced.is_error and forced.data["error"] == PLAN_REFUSED and rig.symbols() == []

    decided = rig.svc.plan_decision(cid, True)
    assert decided["state"] == "accepted" and decided["sent"]["message"]["content"]["text"] == PLAN_GO
    messages = rig.idle(cid)
    assert rig.symbols() == ["600519.SH"]                                      # 按计划做了
    assert rig.svc.convs.get(cid)["plan_mode"] is False
    assert next(m for m in messages if m["id"] == plan["id"])["content"]["state"] == "accepted"
    assert "update_watchlist" in rig.offered() and "计划模式（现在开着）" not in rig.system()
    with pytest.raises(ChatError) as nothing:
        rig.svc.plan_decision(cid, True)
    assert nothing.value.status == 409


def test_plan_can_be_revised_or_dismissed(one):
    cid = one.new(plan_mode=True)
    _, messages = one.say(cid, ADD_MAOTAI)
    first = messages[-1]
    revised = one.svc.plan_decision(cid, False, 'CALL update_watchlist {"add": ["000001"]}')
    assert revised["state"] == "revised"
    messages = one.idle(cid)
    assert next(m for m in messages if m["id"] == first["id"])["content"]["state"] == "revised"
    assert messages[-1]["kind"] == "plan" and messages[-1]["content"]["state"] == "waiting"
    assert one.svc.convs.get(cid)["plan_mode"] is True and one.symbols() == []
    assert one.svc.plan_decision(cid, False) == {"state": "dismissed", "sent": None}
    assert one.store.messages(cid)[-1]["content"]["state"] == "dismissed"


# ---------------------------------------------------------------- 撤销 ----

def test_undo_and_redo_a_turn(rig):
    cid = rig.new()
    t1, _ = rig.say(cid, ADD_MAOTAI)
    t2, _ = rig.say(cid, 'CALL update_watchlist {"add": ["000001"]}')
    assert rig.symbols() == ["600519.SH", "000001.SZ"]
    assert rig.svc.view(cid)["turns"][str(t1)] == {"count": 1, "undoable": 1, "undone": 0, "not_undoable": 0}

    out = rig.svc.undo(cid, str(t1))
    assert (out["undone"], out["also_later"], out["failed"]) == (1, 0, [])
    assert rig.symbols() == ["000001.SZ"]                                     # 第二轮的改动不受影响
    assert out["turns"][str(t1)]["undone"] == 1
    assert "用户撤销了你之前做的 1 处改动" in rig.store.get_brain_state(cid)["carry"]
    rig.say(cid, "PLAIN 现在呢")
    assert "用户撤销了你之前做的 1 处改动" in rig.sent(-1)                     # 随下一条消息告诉模型
    assert rig.store.get_brain_state(cid)["carry"] == ""

    assert rig.svc.redo(cid, str(t1))["redone"] == 1
    assert rig.symbols() == ["000001.SZ", "600519.SH"]
    with pytest.raises(ChangeError):
        rig.svc.redo(cid, str(t1))

    t3, _ = rig.say(cid, 'CALL update_watchlist {"remove": ["600519"]}')       # 之后又动了同一只
    out = rig.svc.undo(cid, str(t1))                                          # 连带撤掉，倒着撤
    assert (out["undone"], out["also_later"]) == (2, 1)
    assert rig.symbols() == ["000001.SZ"]
    assert out["turns"][str(t3)]["undone"] == 1
    with pytest.raises(ChangeError) as nothing:
        rig.svc.undo(cid, str(t1))
    assert nothing.value.status == 409


def test_what_cannot_be_undone_is_marked(one):
    Notes(one.svc)
    cid = one.new()
    turn, _ = one.say(cid, 'CALL send_note {"id": "n0"}')
    [change] = one.svc.changes.list(cid)
    assert change["undoable"] is False and change["note"] == "往外发出去的内容收不回来"
    assert one.svc.view(cid)["turns"][str(turn)] == {"count": 1, "undoable": 0, "undone": 0, "not_undoable": 1}
    out = one.svc.undo(cid, str(turn))
    assert out["undone"] == 0 and out["not_undoable"] == [{"id": change["id"], "title": change["title"]}]
    assert "用户撤销了" not in (one.store.get_brain_state(cid).get("carry") or "")   # 什么都没撤，不打扰模型
    entries = {t["name"]: t for t in (e.public() for e in one.svc.catalog.entries())}
    assert entries["update_watchlist"]["undoable"] and not entries["get_quotes"]["undoable"]
    assert entries["update_watchlist"]["effects"] == ["write"] and entries["send_note"]["effects"] == ["external"]


def test_edit_from_here(rig):
    cid = rig.new()
    rig.say(cid, "PLAIN 你好")
    t2, _ = rig.say(cid, ADD_MAOTAI)
    rig.say(cid, "PLAIN 加好了吗")
    before = len(rig.llm.requests)
    out = rig.svc.edit(cid, t2, 'CALL update_watchlist {"add": ["000001"]}')
    assert out["undo"]["undone"] == 1
    messages = rig.idle(cid)
    assert rig.symbols() == ["000001.SZ"]                                     # 原来那一轮的改动撤掉了
    users = [m["content"]["text"] for m in messages if m["role"] == "user"]
    assert users == ["PLAIN 你好", 'CALL update_watchlist {"add": ["000001"]}']
    first_new = json.dumps(rig.llm.bodies[before]["messages"], ensure_ascii=False)
    assert "PLAIN 你好" in first_new and "600519" not in first_new and "加好了吗" not in first_new   # 按留下的记录重建

    with pytest.raises(ChatError):                                            # 只能从用户自己的话改起
        rig.svc.edit(cid, messages[-1]["id"], "x")


def test_edit_can_keep_the_changes(one):
    cid = one.new()
    t1, _ = one.say(cid, ADD_MAOTAI)
    out = one.svc.edit(cid, t1, "PLAIN 算了", undo_changes=False)
    one.idle(cid)
    assert out["undo"] is None and one.symbols() == ["600519.SH"]
    assert [m["content"]["text"] for m in one.store.messages(cid) if m["role"] == "user"] == ["PLAIN 算了"]


def test_fork_from_here(one):
    cid = one.new(permission="read_only")
    t1, _ = one.say(cid, "PLAIN 你好")
    one.send(cid, ADD_MAOTAI)
    one.svc.approvals.decide(one.waiting(cid)["id"], "allow")
    original = one.idle(cid)

    fork = one.svc.fork(cid, original[-1]["id"])
    assert fork["title"].endswith("（分叉）") and fork["id"] != cid
    copied = one.store.messages(fork["id"])
    assert kinds(copied) == [k for k in kinds(original) if k != "approval"]   # 不带批准卡片
    assert [m["content"] for m in copied] == [m["content"] for m in original if m["kind"] != "approval"]
    assert one.svc.convs.get(fork["id"])["permission"] == "read_only"         # 设置跟着走
    assert one.store.messages(cid) == original                                # 原来的对话不动

    early = one.svc.fork(cid, t1)
    assert kinds(one.store.messages(early["id"])) == ["text"]
    with pytest.raises(ChatError):
        one.svc.fork(cid, 0)

    _, messages = one.say(fork["id"], "PLAIN 接着聊")                          # 分叉出来的能接着用：按记录重建上下文
    assert messages[-1]["content"]["text"] == M2 and "PLAIN 你好" in one.sent()
    one.chat.delete(fork["id"])                                               # 删对话时助手模块的记录一起清掉
    assert one.svc.convs.get(fork["id"])["permission"] == "auto"


# ---------------------------------------------------------------- 接口 ----

def app_settings(tmp_path, monkeypatch, password: str = "") -> Settings:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    return Settings(host="127.0.0.1", port=8000, app_password=password, data_dir=tmp_path / "data", agent_id="",
                    environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)


@pytest.fixture
def client(tmp_path, monkeypatch, llm):
    settings = app_settings(tmp_path, monkeypatch)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as made:
        made.data_dir = settings.data_dir
        yield made                                                           # 退出时应用关闭：模块撤掉各自装的钩子


def wait_idle(client, cid):
    return wait_for(lambda: (lambda v: v if not v["turn"]["active"] else None)(
        client.get(f"/api/conversations/{cid}").json()))


def test_http_flow(client, llm):
    modules = {m["id"]: m for m in client.get("/api/modules").json()["modules"]}
    assert modules["agent"]["ok"] is True, modules["agent"]["error"]
    assert api_mcp.current_approver() == client.app.state.agent.external_approval    # 外部 AI 的批准由助手模块接
    assert "agent" in client.get("/api/status").json()["features"]
    meta = client.get("/api/agent/meta").json()
    assert [lv["id"] for lv in meta["levels"]] == ["read_only", "auto", "full"] and meta["default_permission"] == "auto"
    assert meta["effects"]["delete"] == "删除"
    names = {t["name"]: t for t in client.get("/api/agent/tools").json()["tools"]}
    assert names["update_watchlist"]["effects"] == ["write"] and names["get_quotes"]["effects"] == ["read"]

    store = client.app.state.store
    clear_watchlist(store)
    cid = client.post("/api/conversations", headers=CSRF).json()["id"]
    msg = client.post(f"/api/conversations/{cid}/messages", json={"text": "PLAIN 你好"}, headers=CSRF)
    assert msg.status_code == 200
    last = wait_idle(client, cid)["messages"][-1]                             # 默认不接模型：照旧说"未接入"
    assert last["kind"] == "error" and last["content"]["text"] == NOT_CONNECTED

    body = {"provider": "other", "format": "openai", "base_url": llm.url + "/v1", "model": "test-model",
            "api_key": GOOD_KEY}
    assert client.put("/api/ai", json=body, headers=CSRF).status_code == 200
    bad = client.patch(f"/api/agent/conversations/{cid}", json={"permission": "god"}, headers=CSRF)
    assert bad.status_code == 400 and "权限档" in bad.json()["error"]
    view = client.patch(f"/api/agent/conversations/{cid}", json={"permission": "read_only"}, headers=CSRF).json()
    assert view["settings"]["permission"] == "read_only"
    assert client.patch(f"/api/agent/conversations/{cid}", json={"permission": "read_only"}).status_code == 403
    picked = client.patch(f"/api/agent/conversations/{cid}", json={"model": "test-model-pro", "thinking": "high"},
                          headers=CSRF).json()["settings"]
    assert (picked["model"], picked["thinking"], picked["permission"]) == ("test-model-pro", "high", "read_only")
    reset = client.patch(f"/api/agent/conversations/{cid}", json={"model": None, "thinking": None},
                         headers=CSRF).json()["settings"]
    assert (reset["model"], reset["thinking"]) == ("", "")
    for wrong in ({"thinking": "max"}, {"model": "a b"}, {"plan_mode": [1]}, {"permission": "x" * 30}):
        assert client.patch(f"/api/agent/conversations/{cid}", json=wrong, headers=CSRF).status_code in (400, 422)
    assert client.get(f"/api/agent/conversations/{cid}").json()["settings"] == {
        "permission": "read_only", "plan_mode": False, "model": "", "thinking": ""}            # 错的一项都没改进去

    sent = client.post(f"/api/conversations/{cid}/messages", json={"text": ADD_MAOTAI}, headers=CSRF).json()
    turn_id = str(sent["message"]["id"])
    pending = wait_for(lambda: client.get("/api/agent/approvals", params={"conversation_id": cid}).json()["waiting"])
    assert pending[0]["tool"] == "update_watchlist"
    assert client.post(f"/api/agent/approvals/{pending[0]['id']}", json={"decision": "maybe"},
                       headers=CSRF).status_code == 400
    assert client.post("/api/agent/approvals/nope", json={"decision": "allow"}, headers=CSRF).status_code == 404
    ok = client.post(f"/api/agent/approvals/{pending[0]['id']}", json={"decision": "allow"}, headers=CSRF)
    assert ok.status_code == 200 and ok.json()["state"] == "allowed"
    view = wait_idle(client, cid)
    assert [m["kind"] for m in view["messages"]][-5:] == ["text", "text", "tool", "approval", "text"]
    assert view["messages"][-2]["content"]["state"] == "allowed"
    assert [w["symbol"] for w in store.watchlist()] == ["600519.SH"]

    agent_view = client.get(f"/api/agent/conversations/{cid}").json()
    assert agent_view["turns"][turn_id]["undoable"] == 1
    undone = client.post(f"/api/agent/conversations/{cid}/turns/{turn_id}/undo", headers=CSRF)
    assert undone.status_code == 200 and undone.json()["undone"] == 1 and store.watchlist() == []
    again = client.post(f"/api/agent/conversations/{cid}/turns/{turn_id}/undo", headers=CSRF)
    assert again.status_code == 409
    redone = client.post(f"/api/agent/conversations/{cid}/turns/{turn_id}/redo", headers=CSRF)
    assert redone.status_code == 200 and len(store.watchlist()) == 1

    forked = client.post(f"/api/agent/conversations/{cid}/fork", json={"message_id": int(turn_id)}, headers=CSRF)
    assert forked.status_code == 200 and forked.json()["title"].endswith("（分叉）")
    assert client.get(f"/api/agent/conversations/{forked.json()['id']}").json()["settings"]["permission"] == "read_only"
    assert client.get("/api/agent/conversations/nope").status_code == 404
    assert client.post(f"/api/agent/conversations/{cid}/plan", json={"accept": True}, headers=CSRF).status_code == 409

    edited = client.post(f"/api/agent/conversations/{cid}/edit", json={"message_id": int(turn_id), "text": "PLAIN 不加了"},
                         headers=CSRF)
    assert edited.status_code == 200 and edited.json()["undo"]["undone"] == 1
    wait_idle(client, cid)
    assert store.watchlist() == []

    assert client.put("/api/agent/defaults", json={"permission": "full"}, headers=CSRF).status_code == 200
    fresh = client.post("/api/conversations", headers=CSRF).json()["id"]
    assert client.get(f"/api/agent/conversations/{fresh}").json()["settings"]["permission"] == "full"
    assert client.delete(f"/api/conversations/{fresh}", headers=CSRF).status_code == 200
    assert (client.data_dir / "agent.db").exists()


def test_closing_the_app_takes_its_hooks_off(tmp_path, monkeypatch):
    with TestClient(create_app(app_settings(tmp_path, monkeypatch)), base_url="http://localhost:8000",
                    client=("127.0.0.1", 50000)) as made:
        assert api_mcp.current_approver() == made.app.state.agent.external_approval
    assert api_mcp.current_approver() is None


def test_other_devices_neither_run_nor_approve_code(tmp_path, monkeypatch, llm):
    """别的设备（登录过的）：发起的一轮里跑代码的工具不执行；这台电脑上发起的一轮要跑代码，别的设备上只能拒绝。
    运行环境打开"允许别的设备使用"以后两样都放行（方案 8.10）。"""
    settings = app_settings(tmp_path, monkeypatch, password="pw-123456")
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as local:
        remote = TestClient(app, base_url="http://192.168.1.2:8000", client=("192.168.1.23", 50000))
        for c in (local, remote):
            assert c.post("/api/login", json={"password": "pw-123456"}, headers=CSRF).status_code == 200
        body = {"provider": "other", "format": "openai", "base_url": llm.url + "/v1", "model": "test-model",
                "api_key": GOOD_KEY}
        assert local.put("/api/ai", json=body, headers=CSRF).status_code == 200
        service = app.state.agent
        runner = Runner(service)
        call = 'CALL run_python {"code": "print(5)"}'

        cid = remote.post("/api/conversations", headers=CSRF).json()["id"]
        remote.patch(f"/api/agent/conversations/{cid}", json={"permission": "full"}, headers=CSRF)
        assert remote.post(f"/api/agent/conversations/{cid}/send", json={"text": call}, headers=CSRF).status_code == 200
        tool = next(m for m in wait_idle(local, cid)["messages"] if m["kind"] == "tool")
        assert "允许别的设备使用" in tool["content"]["error"] and runner.ran == []

        mine = local.post("/api/conversations", headers=CSRF).json()["id"]
        for decision, by, expect in (("allow", remote, 403), ("allow_conversation", remote, 403),
                                     ("deny", remote, 200)):
            local.post(f"/api/agent/conversations/{mine}/send", json={"text": call}, headers=CSRF)
            pending = wait_for(lambda: service.approvals.waiting(mine))[0]
            answer = by.post(f"/api/agent/approvals/{pending['id']}", json={"decision": decision}, headers=CSRF)
            assert answer.status_code == expect, answer.text
            if expect == 403:
                assert "这台电脑上" in answer.json()["error"]
                local.post(f"/api/agent/approvals/{pending['id']}", json={"decision": "deny"}, headers=CSRF)
            wait_idle(local, mine)
        assert runner.ran == []

        service.remote_code_ok = lambda: True                                 # 运行环境放行了别的设备
        local.post(f"/api/agent/conversations/{mine}/send", json={"text": call}, headers=CSRF)
        pending = wait_for(lambda: service.approvals.waiting(mine))[0]
        assert remote.post(f"/api/agent/approvals/{pending['id']}", json={"decision": "allow"},
                           headers=CSRF).status_code == 200
        wait_idle(local, mine)
        remote.post(f"/api/agent/conversations/{cid}/send", json={"text": call}, headers=CSRF)
        wait_idle(local, cid)
        assert runner.ran == ["print(5)", "print(5)"]
        remote.close()
