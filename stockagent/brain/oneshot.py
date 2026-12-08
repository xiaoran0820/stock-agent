"""一次性补全：不带工具、不进对话，问一次、拿一段文字回来。

给"让模型照要求填一份东西"这类用途：价格行为模块的 AI 模式、Bot 写的总结等。走的和对话是同一条路——
用户在设置页里接入的那个 API（aiprofile），收发用 wire.py 的同一套代码：密钥只发往用户填的地址、
不跟随跳转、不用环境变量里别的工具留下的凭据和请求头，这些规矩都在 wire 里，这里不另写一套。

    from stockagent.brain import oneshot
    try:
        out = oneshot.complete(settings, profiles, system="…", user="…", purpose="pa")
    except oneshot.NotConnected as exc:     # 没接模型（或演示模式）：走不靠模型的那条路，str(exc) 可以给人看
        ...
    except WireError as exc:                # 接口出错、超时、本月用量到了上限（LimitReached 是它的子类）
        ...
    out == {"text": "…", "usage": {"input_tokens": 1200, "output_tokens": 50}, "model": "…",
            "provider": "deepseek", "stop": "end"}          # stop：end / length（被截断）/ refusal

- 只认设置页里接的 API。.env 里配的 Managed Agents 不支持一次性补全（它的会话带着自己的 agent 定义，
  不是"问一句答一句"）；演示模式（STOCKAGENT_FAKE_BRAIN）下也不调用模型。这两种都算没接（NotConnected）。
- timeout 是整次请求的上限：到点就掐断连接（和对话的停止按钮一样用 socket 的 shutdown，见 wire._cutter）。
- max_tokens 只在 Anthropic 格式里发（那里必填）；OpenAI 兼容格式用服务商的默认上限，原因见 wire.OpenAIWire.complete。
- 用量账本和月度上限（server/agent）通过 watch() 挂上来：发请求之前问一次能不能发，拿到回答以后记一笔。
  没挂的时候（测试里、助手模块没起来）照常调用、不记账。purpose 写明是谁在用，记进账本。
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

from .direct import NOT_CONNECTED
from .wire import READ_TIMEOUT, WireError, make_wire

log = logging.getLogger(__name__)

DEMO_MODE = "现在是演示模式（STOCKAGENT_FAKE_BRAIN），不调用模型。"
MAX_PROMPT_CHARS = 400_000          # system + user 的长度上限（防止把整张表误塞进来，请求大到对方直接拒绝）


class NotConnected(RuntimeError):
    """没有接入模型；message 可以直接给人看。"""


class LimitReached(WireError):
    """用量到了用户自己设的上限（月度上限等），这次没有发请求；message 说明是哪个上限、怎么改。"""


Guard = Callable[[dict], None]       # 发请求之前调用：{"purpose", "provider", "model"}；不让发就抛 LimitReached
Observer = Callable[[dict], None]    # 拿到回答以后调用：上面几项再加 "input_tokens"、"output_tokens"

_hooks: list[tuple[Guard | None, Observer | None]] = []
_hooks_lock = threading.Lock()


def watch(guard: Guard | None = None, observer: Observer | None = None) -> Callable[[], None]:
    """挂上用量检查和记账（助手模块启动时调用）。返回取下来的函数。"""
    pair = (guard, observer)
    with _hooks_lock:
        _hooks.append(pair)

    def unwatch() -> None:
        with _hooks_lock:
            if pair in _hooks:
                _hooks.remove(pair)
    return unwatch


def _current_hooks() -> list[tuple[Guard | None, Observer | None]]:
    with _hooks_lock:
        return list(_hooks)


def profile_for(settings, profiles):
    """现在能用来一次性补全的接入配置；没有时抛 NotConnected。"""
    if getattr(settings, "fake_brain", False):
        raise NotConnected(DEMO_MODE)
    profile = profiles.get()
    if profile is None:
        raise NotConnected(NOT_CONNECTED)
    return profile


def available(settings, profiles) -> bool:
    """能不能用（页面上"AI 模式"要不要置灰）。"""
    try:
        profile_for(settings, profiles)
    except NotConnected:
        return False
    return True


def complete(settings, profiles, *, system: str, user: str, max_tokens: int = 4000, timeout: float = 120.0,
             purpose: str = "") -> dict:
    """问一次。返回 {"text", "usage": {"input_tokens", "output_tokens"}, "model", "provider", "stop"}。

    没接模型抛 NotConnected；接口出错、超时、回答是空的抛 WireError（message 是给人看的说明，不含密钥）。"""
    profile = profile_for(settings, profiles)
    system, user = str(system or ""), str(user or "")
    if not user.strip():
        raise ValueError("user 不能为空")
    if len(system) + len(user) > MAX_PROMPT_CHARS:
        raise ValueError(f"提示词太长（{len(system) + len(user)} 字，上限 {MAX_PROMPT_CHARS}）")
    max_tokens = max(1, min(int(max_tokens), 64000))
    timeout = max(1.0, float(timeout))
    info = {"purpose": str(purpose or "")[:40], "provider": profile.provider, "model": profile.model}
    hooks = _current_hooks()
    for guard, _ in hooks:
        if guard is not None:
            guard(dict(info))

    expired = threading.Event()
    lock = threading.Lock()
    current: list[Callable[[], None] | None] = [None]

    def hold(closer: Callable[[], None] | None) -> None:
        with lock:
            current[0] = closer
        if closer is not None and expired.is_set():
            closer()                                    # 到点时连接还没建立好：一建立就掐断

    def expire() -> None:
        expired.set()
        with lock:
            closer = current[0]
        if closer is not None:
            closer()

    timer = threading.Timer(timeout, expire)
    timer.daemon = True
    timer.start()
    too_slow = WireError(f"等模型回答超过了 {timeout:g} 秒，已经中止。可以稍后重试，或者到设置里换一个快一点的模型。")
    try:
        reply = make_wire(profile).complete(system, user, max_tokens, min(timeout, READ_TIMEOUT), hold)
    except WireError:
        if expired.is_set():
            raise too_slow from None
        raise
    except Exception:
        if expired.is_set():                            # 连接是从计时器线程掐断的，底层库抛什么的都有
            raise too_slow from None
        raise
    finally:
        timer.cancel()
    if expired.is_set():                                # 掐断后有的服务端看起来像正常结束：到了点的一律不算数
        raise too_slow

    used = {"input_tokens": int(reply.usage[0]), "output_tokens": int(reply.usage[1])}
    for _, observer in hooks:
        if observer is not None:
            try:
                observer({**info, **used})
            except Exception:                           # noqa: BLE001 —— 记账出错不该让已经拿到的回答作废
                log.exception("一次性补全的用量没有记上（%s）", info["purpose"] or "未注明用途")
    if not reply.text.strip():
        if reply.stop == "refusal":
            raise WireError("模型没有回应这个请求。")
        raise WireError("模型没有返回任何文字。可以重试，或者到设置里换一个模型。")
    return {"text": reply.text, "usage": used, "model": profile.model, "provider": profile.provider,
            "stop": reply.stop if reply.stop in ("length", "refusal") else "end"}
