"""直连用户自己接入的 API：agent 循环在本机运行。

和 Managed Agents 的分工不同：模型推理在用户填的服务商那里，而"想一步、调工具、再想一步"的循环、
对话历史、工具执行全在这台电脑上。发给模型的消息历史按服务商返回的原始形状存进本地数据库，下一轮原样
发回去（带思考内容的模型要求这样做）；这一轮没走完（被打断、出错）时不留半截历史，只记一段文字说明，
随下一条用户消息带给模型。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from typing import Callable, Sequence

from .. import tools
from ..aiprofile import ApiProfile, ProfileStore
from ..tools import Tool, ToolContext, ToolResult, describe_call
from . import TurnSink
from .prompts import assistant_prompt, context_note
from .wire import ToolCall, WireError, make_wire

MAX_STEPS = 12                 # 一轮里最多向模型发几次请求（每次工具往返算一次）
TURN_TIMEOUT = 600             # 一轮最长用时（秒）
MAX_HISTORY_CHARS = 160_000    # 发给模型的历史太长时，从最早的一轮开始丢
IMAGE_CHARS = 20_000           # 量历史长短时一张图按这么多字算（不按 base64 的长度），所以历史里最多留七八张图
CARRY_CHARS = 6000             # 文字说明（见模块说明）的长度上限
NOT_CONNECTED = "还没有接入 AI 模型。请打开「设置」，在「AI 接口」里填写你自己的 API。"
FIX_IN_SETTINGS = "可以到「设置」的「AI 接口」里检查或更换。"
STOPPED = "已停止。"


class _Stopped(Exception):
    """用户点了停止：从流式读取里跳出来。"""


def _clip_tail(text: str, limit: int) -> str:
    """保留最后 limit 个字，从整行处截断。"""
    if len(text) <= limit:
        return text
    tail = text[-limit:]
    cut = tail.find("\n")
    return "……\n" + (tail[cut + 1:] if 0 <= cut < len(tail) - 1 else tail)


def transcript_digest(messages: list[dict]) -> str:
    """把页面上已有的对话记录整理成一段文字。

    用在没有可沿用的原始历史时：这段对话之前是用别的模型或别的方式进行的，或者中途换了接口设置。"""
    lines = []
    for m in messages:
        content = m.get("content") or {}
        if m.get("kind") == "text" and content.get("text"):
            who = "用户" if m.get("role") == "user" else "助手"
            lines.append(f"{who}：{str(content['text'])[:1500]}")
        elif m.get("kind") == "tool" and content.get("status") == "ok":
            lines.append(f"（调用了工具：{content.get('title') or content.get('name')}）")
    if not lines:
        return ""
    return ("【应用记录，非用户输入】这段对话此前的内容如下。当时工具取回的原始数据没有保留，需要数据时请重新调用工具。\n"
            + _clip_tail("\n".join(lines), CARRY_CHARS) + "\n【记录结束】")


def _unfinished_digest(log: list[str]) -> str:
    return ("【应用记录，非用户输入】上一轮对话没有完成（被打断或出错），当时的内容如下。\n"
            + _clip_tail("\n".join(log), CARRY_CHARS // 2) + "\n【记录结束】")


def _starts_turn(message: dict) -> bool:
    """是不是一条"用户说的话"（而不是工具结果）。裁剪历史只能从这样的位置下刀。"""
    if message.get("role") != "user":
        return False
    content = message.get("content")
    return not (isinstance(content, list)
                and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content))


def _weighed(value):
    """量长短用：图片块（Anthropic 的 image、OpenAI 的 image_url）换成 IMAGE_CHARS 长的占位，其余原样。
    没有图片时返回原来的对象本身，所以没有图片的历史量出来和以前一字不差。"""
    if isinstance(value, list):
        out = [_weighed(v) for v in value]
        return value if all(a is b for a, b in zip(out, value)) else out
    if isinstance(value, dict):
        kind = value.get("type")
        if (kind == "image" and isinstance(value.get("source"), dict)) or \
                (kind == "image_url" and isinstance(value.get("image_url"), dict)):
            return {"type": kind, "weight": "x" * IMAGE_CHARS}
        out = {k: _weighed(v) for k, v in value.items()}
        return value if all(out[k] is value[k] for k in value) else out
    return value


def trim_history(messages: list[dict], limit: int = MAX_HISTORY_CHARS) -> list[dict]:
    """历史超长时丢掉最早的几轮（按整轮丢，保证剩下的仍以用户消息开头），至少保留最近一轮。
    一张图按 IMAGE_CHARS 算长短（图片留在历史里原样重发，不改写已经发过的消息）。"""
    def size(items: list[dict]) -> int:
        return len(json.dumps(_weighed(items), ensure_ascii=False))

    starts = [i for i, m in enumerate(messages) if _starts_turn(m)]
    for start in starts:
        if size(messages[start:]) <= limit:
            return messages[start:]
    return messages[starts[-1]:] if starts else messages


@dataclass
class TurnInfo:
    """一轮对话里交给 TurnHooks 的东西。"""
    conversation: dict          # ChatService 交给大脑的那个 dict：id、title，以及这一轮用户消息的 turn_id
    profile: ApiProfile         # 这一轮实际用的接入配置
    sink: TurnSink
    stop: threading.Event
    ctx: ToolContext
    paused: float = 0.0         # 这一轮里等用户（比如批准卡片）花掉的秒数，不算进这一轮的时限
    last_text: str = ""         # 模型最后说的一段完整文字


class TurnHooks:
    """助手模块（server/agent）在一轮对话里插手的几处。这个类本身就是原来的行为：没挂助手模块时用它。"""

    def begin(self, conversation: dict, profile: ApiProfile) -> tuple[ApiProfile, str]:
        """这一轮用哪个接入配置（对话可以单独选模型）。第二项不为空时这一轮不开始，那句话作为错误告诉用户
        （比如本月用量到了上限）。"""
        return profile, ""

    def user_message(self, info: TurnInfo, wire, text: str, note: str, carry: str) -> dict:
        """这一轮用户这句话发给模型的样子（助手模块在这里带上图片附件）。"""
        return wire.user_message(text, note, carry)

    def system_prompt(self, info: TurnInfo) -> str:
        return assistant_prompt()          # 共用的提示词加上电脑版多出的段落（prompts.py）

    def tools(self, info: TurnInfo) -> Sequence[Tool]:
        return tools.assistant_tools()     # 共用的 16 个加上各功能模块的（没装模块时就是那 16 个）

    def execute(self, info: TurnInfo, tool_id: str, call: ToolCall, args: dict) -> ToolResult:
        """执行一次工具调用（要不要先问用户、记不记改动，都在这里决定）。"""
        return tools.execute(call.name, args, info.ctx)

    def usage(self, info: TurnInfo, used: tuple[int, int]) -> None:
        """模型的一次回答用掉的 token（输入, 输出）。"""
        return None

    def finish(self, info: TurnInfo, outcome: str) -> None:
        """这一轮结束：done / stopped / refused / failed。"""
        return None


class DirectBrain:
    def __init__(self, ctx: ToolContext, profiles: ProfileStore, hooks: TurnHooks | None = None) -> None:
        self.ctx = ctx
        self.profiles = profiles
        self.hooks = hooks or TurnHooks()   # 助手模块启动时换成它自己的（server/agent/hooks.py）
        self._closers: dict[str, Callable[[], None]] = {}
        self._wire: tuple[ApiProfile, object] | None = None
        self._lock = threading.Lock()

    def _wire_for(self, profile: ApiProfile):
        with self._lock:                                   # 设置没变就沿用同一个客户端（连接可以复用）
            if self._wire is None or self._wire[0] != profile:
                self._wire = (profile, make_wire(profile))
            return self._wire[1]

    def interrupt(self, conversation: dict) -> None:
        with self._lock:
            closer = self._closers.get(str(conversation.get("id")))
        if closer is not None:
            closer()                                       # 掐断正在读的流，后台线程会立刻从等待中出来

    def forget(self, conversation: dict) -> None:
        return None                                        # 历史只在本机数据库里，已随对话一起删除

    # ------------------------------------------------------------- 一轮 ----
    def run_turn(self, conversation: dict, text: str, sink: TurnSink, stop: threading.Event) -> None:
        profile = self.profiles.get()
        if profile is None:
            sink.error(NOT_CONNECTED)
            return
        hooks = self.hooks
        profile, refusal = hooks.begin(conversation, profile)
        if refusal:
            sink.error(refusal)
            return
        info = TurnInfo(conversation, profile, sink, stop, self.ctx)
        cid = str(conversation["id"])
        store = self.ctx.store
        state = store.get_brain_state(cid) or {}
        fingerprint = profile.fingerprint()
        if state.get("fingerprint") == fingerprint and isinstance(state.get("messages"), list):
            history, carry = state["messages"], str(state.get("carry") or "")
        else:
            # 没有能沿用的历史：把页面上的对话记录整理成文字带上（最后一条是刚发的这句，不算）
            history, carry = [], transcript_digest(store.messages(cid)[:-1])
        wire = self._wire_for(profile)
        turn = [hooks.user_message(info, wire, text, context_note(), carry)]
        log = [f"用户：{text}"]

        def hold(closer: Callable[[], None] | None) -> None:
            with self._lock:
                if closer is None:
                    self._closers.pop(cid, None)
                else:
                    self._closers[cid] = closer
            if closer is not None and stop.is_set():
                closer()                                   # 停止按钮按在了连接建立之前：现在补上

        try:
            outcome = self._loop(wire, history, turn, log, sink, stop, hold, info)
        except WireError as exc:
            outcome = "stopped" if stop.is_set() else "failed"
            if stop.is_set():
                sink.notice(STOPPED)
            else:
                sink.error(str(exc) + (FIX_IN_SETTINGS if exc.config else ""))
        except Exception:
            if not stop.is_set():
                raise
            outcome = "stopped"                            # 停止时连接是从另一个线程掐断的，底层库抛什么的都有
            sink.notice(STOPPED)
        finally:
            hold(None)

        if outcome == "done":
            saved = {"fingerprint": fingerprint, "messages": trim_history(history + turn), "carry": ""}
        elif outcome == "refused":                         # 被拒绝的那句话不带进后面的上下文
            saved = {"fingerprint": fingerprint, "messages": history, "carry": carry}
        else:
            saved = {"fingerprint": fingerprint, "messages": history,
                     "carry": _clip_tail((carry + "\n" if carry else "") + _unfinished_digest(log), CARRY_CHARS)}
        store.set_brain_state(cid, saved)
        hooks.finish(info, outcome)

    def _loop(self, wire, history: list[dict], turn: list[dict], log: list[str], sink: TurnSink,
              stop: threading.Event, hold: Callable, info: TurnInfo) -> str:
        """返回这一轮的结局：done / stopped / refused / failed。turn 里攒着这一轮新增的消息。"""
        deadline = time.monotonic() + TURN_TIMEOUT
        hooks = self.hooks
        system, offered = hooks.system_prompt(info), hooks.tools(info)
        for step in range(MAX_STEPS):
            if stop.is_set():
                sink.notice(STOPPED)
                return "stopped"
            if time.monotonic() - info.paused > deadline:
                sink.error("这一轮用时过长，已中止。可以把问题拆小一点再试。")
                return "failed"
            partial: list[str] = []

            def on_text(piece: str) -> None:
                if stop.is_set():
                    raise _Stopped()
                partial.append(piece)
                sink.delta(piece)

            try:
                reply = wire.send(system, offered, history + turn, on_text, hold)
            except BaseException:
                if partial:
                    log.append("助手（没说完）：" + "".join(partial))
                raise
            sink.usage(*reply.usage)
            hooks.usage(info, reply.usage)
            if stop.is_set():
                if partial:
                    log.append("助手（没说完）：" + "".join(partial))
                sink.notice(STOPPED)
                return "stopped"
            if reply.text.strip():
                sink.message(reply.text)
                log.append("助手：" + reply.text)
                info.last_text = reply.text
            if reply.stop == "refusal":
                sink.notice("模型没有回应这个请求。")
                return "refused"
            if reply.message is None:
                sink.error("模型这一步没有返回任何内容，这一轮没有完成。可以重试，或到设置里换一个模型。")
                return "failed"
            if reply.stop == "length":
                if reply.calls:
                    sink.error("模型的回复超出了长度上限，工具调用不完整，这一轮没有完成。可以把问题拆小一点再试。")
                    return "failed"
                turn.append(reply.message)
                sink.notice("回复达到了长度上限，可能没有说完。")
                return "done"
            turn.append(reply.message)
            if not reply.calls:
                return "done"

            results = []
            for n, call in enumerate(reply.calls):
                if stop.is_set():
                    sink.notice(STOPPED)
                    return "stopped"
                tool_id = f"step{step}-{n}"                # 页面上用的编号；服务商给的 id 不保证各步之间不重复
                args = call.args if call.args is not None else {}
                sink.tool_start(tool_id, call.name, args)
                if call.args is None:
                    result = ToolResult({"error": "工具参数不是合法的 JSON 对象，请重新给出参数",
                                         "received": call.raw[:300]}, is_error=True)
                else:
                    result = hooks.execute(info, tool_id, call, call.args)
                sink.tool_end(tool_id, result)
                log.append(f"（调用了工具：{describe_call(call.name, args)}）")
                results.append((call, result))
            turn.extend(wire.tool_results(results))
        sink.error(f"这一轮已经和模型往返了 {MAX_STEPS} 次还没有结束，先停在这里。可以把问题拆小一点再问。")
        return "failed"
