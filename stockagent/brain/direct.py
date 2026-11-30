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
from typing import Callable

from .. import tools
from ..aiprofile import ApiProfile, ProfileStore
from ..tools import TOOLS, ToolContext, ToolResult, describe_call
from . import TurnSink
from .prompts import SYSTEM_PROMPT, context_note
from .wire import WireError, make_wire

MAX_STEPS = 12                 # 一轮里最多向模型发几次请求（每次工具往返算一次）
TURN_TIMEOUT = 600             # 一轮最长用时（秒）
MAX_HISTORY_CHARS = 160_000    # 发给模型的历史太长时，从最早的一轮开始丢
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


def trim_history(messages: list[dict], limit: int = MAX_HISTORY_CHARS) -> list[dict]:
    """历史超长时丢掉最早的几轮（按整轮丢，保证剩下的仍以用户消息开头），至少保留最近一轮。"""
    def size(items: list[dict]) -> int:
        return len(json.dumps(items, ensure_ascii=False))

    starts = [i for i, m in enumerate(messages) if _starts_turn(m)]
    for start in starts:
        if size(messages[start:]) <= limit:
            return messages[start:]
    return messages[starts[-1]:] if starts else messages


class DirectBrain:
    def __init__(self, ctx: ToolContext, profiles: ProfileStore) -> None:
        self.ctx = ctx
        self.profiles = profiles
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
        turn = [wire.user_message(text, context_note(), carry)]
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
            outcome = self._loop(wire, history, turn, log, sink, stop, hold)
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

    def _loop(self, wire, history: list[dict], turn: list[dict], log: list[str], sink: TurnSink,
              stop: threading.Event, hold: Callable) -> str:
        """返回这一轮的结局：done / stopped / refused / failed。turn 里攒着这一轮新增的消息。"""
        deadline = time.monotonic() + TURN_TIMEOUT
        for step in range(MAX_STEPS):
            if stop.is_set():
                sink.notice(STOPPED)
                return "stopped"
            if time.monotonic() > deadline:
                sink.error("这一轮用时过长，已中止。可以把问题拆小一点再试。")
                return "failed"
            partial: list[str] = []

            def on_text(piece: str) -> None:
                if stop.is_set():
                    raise _Stopped()
                partial.append(piece)
                sink.delta(piece)

            try:
                reply = wire.send(SYSTEM_PROMPT, TOOLS, history + turn, on_text, hold)
            except BaseException:
                if partial:
                    log.append("助手（没说完）：" + "".join(partial))
                raise
            sink.usage(*reply.usage)
            if stop.is_set():
                if partial:
                    log.append("助手（没说完）：" + "".join(partial))
                sink.notice(STOPPED)
                return "stopped"
            if reply.text.strip():
                sink.message(reply.text)
                log.append("助手：" + reply.text)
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
                    result = tools.execute(call.name, call.args, self.ctx)
                sink.tool_end(tool_id, result)
                log.append(f"（调用了工具：{describe_call(call.name, args)}）")
                results.append((call, result))
            turn.extend(wire.tool_results(results))
        sink.error(f"这一轮已经和模型往返了 {MAX_STEPS} 次还没有结束，先停在这里。可以把问题拆小一点再问。")
        return "failed"
