"""对话编排：一轮对话在后台线程里跑，事件写库并广播给所有正在看的设备。

多端支持的关键在这里：一轮对话不绑定在某个浏览器连接上。手机切到后台、换一台设备打开，
都可以先读已保存的消息，再从某个序号（seq）开始续看实时事件。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import AsyncIterator, Callable

from .brain import Brain
from .store import Store
from .tools import ToolResult, describe_call

MAX_ACTIVE_TURNS = 4
MAX_MESSAGE_CHARS = 4000

log = logging.getLogger(__name__)


class ChatError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class Turn:
    def __init__(self, cid: str) -> None:
        self.cid = cid
        self.lock = threading.Lock()
        self.events: list[dict] = []
        self.seq = 0
        self.partial = ""
        self.done = False
        self.state = "running"
        self.stop = threading.Event()
        self.subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self.tokens = [0, 0]

    def emit(self, event: dict) -> None:
        with self.lock:
            self.seq += 1
            event["seq"] = self.seq
            self.events.append(event)
            subs = list(self.subscribers)
        for loop, queue in subs:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, event)
            except RuntimeError:      # 事件循环已关闭（服务退出中）
                pass


class _Sink:
    """把大脑的回调变成：写库 + 广播事件。"""

    def __init__(self, turn: Turn, store: Store) -> None:
        self.turn = turn
        self.store = store
        self.tool_messages: dict[str, dict] = {}

    def session(self, session_id: str) -> None:
        self.store.update_conversation(self.turn.cid, session_id=session_id or None,
                                       session_state="live" if session_id else "dead")

    def delta(self, text: str) -> None:
        with self.turn.lock:
            self.turn.partial += text
        self.turn.emit({"type": "delta", "text": text})

    def message(self, text: str) -> None:
        msg = self.store.add_message(self.turn.cid, "assistant", "text", {"text": text})
        with self.turn.lock:
            self.turn.partial = ""
        self.turn.emit({"type": "message", "message": msg})

    def tool_start(self, tool_id: str, name: str, args: dict) -> None:
        content = {"tool_id": tool_id, "name": name, "title": describe_call(name, args), "status": "running"}
        msg = self.store.add_message(self.turn.cid, "assistant", "tool", content)
        self.tool_messages[tool_id] = msg
        self.turn.emit({"type": "message", "message": msg})

    def tool_end(self, tool_id: str, result: ToolResult) -> None:
        msg = self.tool_messages.get(tool_id)
        if msg is None:
            return
        msg["content"] = {**msg["content"], "status": "error" if result.is_error else "ok"}
        if result.is_error:
            msg["content"]["error"] = str(result.data.get("error", ""))[:300]
        elif result.card:
            msg["content"]["card"] = result.card
        self.store.update_message(msg["id"], msg["content"])
        self.turn.emit({"type": "message", "message": msg})

    def notice(self, text: str) -> None:
        msg = self.store.add_message(self.turn.cid, "assistant", "notice", {"text": text})
        self.turn.emit({"type": "message", "message": msg})

    def error(self, text: str) -> None:
        self.turn.state = "error"
        msg = self.store.add_message(self.turn.cid, "assistant", "error", {"text": text})
        self.turn.emit({"type": "message", "message": msg})

    def card(self, kind: str, content: dict) -> dict:
        """助手模块的卡片（批准、计划……）：和别的消息一样落库、推给正在看的设备。kind 由助手模块定。"""
        msg = self.store.add_message(self.turn.cid, "assistant", kind, content)
        self.turn.emit({"type": "message", "message": msg})
        return msg

    def update_card(self, msg: dict, content: dict) -> None:
        msg["content"] = content
        self.store.update_message(msg["id"], content)
        self.turn.emit({"type": "message", "message": msg})

    def usage(self, input_tokens: int, output_tokens: int) -> None:
        self.turn.tokens[0] += int(input_tokens or 0)
        self.turn.tokens[1] += int(output_tokens or 0)


class ChatService:
    def __init__(self, store: Store, brain: Brain) -> None:
        self.store = store
        self.brain = brain
        self.turns: dict[str, Turn] = {}
        self._lock = threading.Lock()
        self.on_delete: list[Callable[[str], None]] = []     # 对话删掉以后调用（助手模块清理它自己的记录）

    # ------------------------------------------------------------ 查询 ----
    def view(self, cid: str) -> dict:
        conv = self.store.get_conversation(cid)
        if conv is None:
            raise ChatError("对话不存在", 404)
        turn = self.turns.get(cid)
        if turn is None:
            return {"conversation": _public(conv), "messages": self.store.messages(cid),
                    "turn": {"active": False, "seq": 0, "partial": ""}}
        with turn.lock:      # 消息列表、未完成的文字、序号三者要取同一时刻的
            return {"conversation": _public(conv), "messages": self.store.messages(cid),
                    "turn": {"active": not turn.done, "seq": turn.seq, "partial": turn.partial}}

    # ------------------------------------------------------------ 操作 ----
    def send(self, cid: str, text: str, *, extra: dict | None = None, model_text: str | None = None,
             turn_data: dict | None = None) -> dict:
        """发一条消息、开始一轮。后三个参数是助手模块用的，不给时和以前完全一样：
        extra 和这条消息一起存下给页面显示（附件、引用）；model_text 是交给大脑的文字（带上附件内容），默认就是 text；
        turn_data 只交给这一轮的大脑（比如图片），放在对话 dict 的 turn_data 里，不存。"""
        text = (text or "").strip()
        if not text:
            raise ChatError("消息不能为空")
        if len(text) > MAX_MESSAGE_CHARS:
            raise ChatError(f"消息太长（上限 {MAX_MESSAGE_CHARS} 字）")
        conv = self.store.get_conversation(cid)
        if conv is None:
            raise ChatError("对话不存在", 404)
        with self._lock:
            current = self.turns.get(cid)
            if current is not None and not current.done:
                raise ChatError("上一条消息还在处理中，请等它完成或先点停止", 409)
            if sum(1 for t in self.turns.values() if not t.done) >= MAX_ACTIVE_TURNS:
                raise ChatError("同时进行的对话太多，请稍后再试", 429)
            turn = Turn(cid)
            self.turns[cid] = turn
        if conv["title"] == "新对话":
            title = text.replace("\n", " ")[:24]
            self.store.update_conversation(cid, title=title)
            conv["title"] = title
        content = {"text": text}
        if extra:
            content.update({k: v for k, v in extra.items() if k != "text"})
        msg = self.store.add_message(cid, "user", "text", content)
        turn.emit({"type": "message", "message": msg})
        conv = {**conv, "turn_id": msg["id"]}          # 这一轮的编号：助手模块按它记改动、撤销
        if turn_data:
            conv["turn_data"] = turn_data
        threading.Thread(target=self._run, args=(turn, conv, model_text or text), name=f"turn-{cid}",
                         daemon=True).start()
        return {"message": msg, "seq": 0}

    def busy(self, cid: str) -> bool:
        turn = self.turns.get(cid)
        return turn is not None and not turn.done

    def _run(self, turn: Turn, conv: dict, text: str) -> None:
        sink = _Sink(turn, self.store)
        try:
            self.brain.run_turn(conv, text, sink, turn.stop)
        except Exception as exc:  # noqa: BLE001 - 后台线程里的任何异常都要变成用户可见的错误
            sink.error(f"处理这条消息时出了内部错误（{type(exc).__name__}）。")
        finally:
            with turn.lock:
                leftover = turn.partial.strip()
            if leftover:              # 被打断时模型没给出完整消息：把已经显示的文字存下来
                sink.message(leftover + "\n\n*（回复未完成）*")
            for msg in sink.tool_messages.values():
                if msg["content"].get("status") == "running":
                    msg["content"] = {**msg["content"], "status": "error", "error": "未完成"}
                    self.store.update_message(msg["id"], msg["content"])
                    turn.emit({"type": "message", "message": msg})
            state = "stopped" if turn.stop.is_set() and turn.state != "error" else turn.state
            turn.state = "idle" if state == "running" else state
            done = {"type": "done", "state": turn.state,
                    "usage": {"input_tokens": turn.tokens[0], "output_tokens": turn.tokens[1]}}
            with turn.lock:
                turn.done = True
            turn.emit(done)

    def stop(self, cid: str) -> bool:
        turn = self.turns.get(cid)
        if turn is None or turn.done:
            return False
        turn.stop.set()
        conv = self.store.get_conversation(cid)
        if conv:
            threading.Thread(target=self.brain.interrupt, args=(conv,), daemon=True).start()
        return True

    def delete(self, cid: str) -> None:
        conv = self.store.get_conversation(cid)
        if conv is None:
            raise ChatError("对话不存在", 404)
        turn = self.turns.get(cid)
        if turn is not None and not turn.done:
            raise ChatError("这段对话还在生成中，请先停止", 409)
        self.turns.pop(cid, None)
        self.store.delete_conversation(cid)
        threading.Thread(target=self.brain.forget, args=(conv,), daemon=True).start()
        for fn in list(self.on_delete):
            try:
                fn(cid)
            except Exception:                                   # noqa: BLE001 —— 清理出错不影响删除本身
                log.exception("删除对话 %s 后的清理出错", cid)

    # ------------------------------------------------------------ 推送 ----
    async def stream(self, cid: str, after: int) -> AsyncIterator[str]:
        """SSE：先补发 seq > after 的事件，再推实时事件，直到这一轮结束。"""
        turn = self.turns.get(cid)
        if turn is None:
            yield _sse({"type": "done", "state": "idle", "seq": after})
            return
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        key = (loop, queue)
        with turn.lock:
            backlog = [e for e in turn.events if e["seq"] > after]
            finished = turn.done
            if not finished:
                turn.subscribers.add(key)
        try:
            last = after
            for event in backlog:
                last = event["seq"]
                yield _sse(event)
            if finished:
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"            # 保活，防止代理或手机网络掐断空闲连接
                    continue
                if event["seq"] <= last:
                    continue
                last = event["seq"]
                yield _sse(event)
                if event["type"] == "done":
                    return
        finally:
            with turn.lock:
                turn.subscribers.discard(key)


def _public(conv: dict) -> dict:
    return {k: conv[k] for k in ("id", "title", "created_at", "updated_at")}


def _sse(event: dict) -> str:
    return f"id: {event.get('seq', 0)}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
