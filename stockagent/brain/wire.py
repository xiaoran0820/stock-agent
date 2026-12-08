"""两种接口格式的收发：Anthropic Messages（官方 SDK）和 OpenAI 兼容的 Chat Completions（直接发 HTTP）。

对上层（direct.py）抹平差异：发一次请求、边收边把文字片段交出去，最后给出这一步的结果——要追加进历史的
助手消息（保持服务商自己的原始形状，之后原样发回去）、文字、工具调用、结束原因和用量。

密钥只会发往用户填写的那个接口地址：两种格式都不跟随跳转，也不使用环境变量里别的工具留下的凭据或请求头。
"""

from __future__ import annotations

import json
import os
import socket
import time
from dataclasses import dataclass, field
from typing import Callable, Iterator, Sequence
from urllib.parse import urlsplit

import anthropic
import requests

try:                                    # SDK 2.x 的传输层是 httpx2；流式读取中途断线时抛的是它的异常
    import httpx2 as _httpx
except ImportError:                     # pragma: no cover - 旧版 SDK
    import httpx as _httpx

from .. import __version__
from ..aiprofile import MAX_MODEL, ApiProfile
from ..tools import TOOLS, Tool, ToolResult

MAX_TOKENS = 32000            # Anthropic 格式必须给输出上限（思考也算在内）；OpenAI 兼容格式不传，用服务商的默认值
CONNECT_TIMEOUT = 15.0
READ_TIMEOUT = 180.0          # 流式响应里相邻两段数据之间最长等多久
PING_TIMEOUT = 30.0
RETRY_STATUS = (429, 500, 502, 503, 504, 529)
MAX_RETRIES = 2
MAX_TOOL_CALLS = 32           # 一步里最多接受多少个工具调用（防止异常的响应把内存占满）
MAX_MODELS = 1000             # 读取模型列表时最多收多少个
LIST_PAGES = 10               # 分页的模型列表最多翻多少页
LIST_BYTES = 16 * 1024 * 1024 # 模型列表的响应最多读多少字节（有的服务每个模型附带一大段说明）

PING_TEXT = "这是一次连接测试，回复「好」即可。"

Hold = Callable[[Callable[[], None] | None], None]     # 登记"怎么掐断当前请求"，供停止按钮使用


def _cutter(get_socket: Callable[[], socket.socket], close: Callable[[], None]) -> Callable[[], None]:
    """返回一个"立刻掐断这条连接"的函数，供另一个线程在用户点停止时调用。

    只 close() 是不够的：读数据的线程正阻塞在接收上，别的线程把连接关掉并叫不醒它，要一直等到读超时。
    对底层连接做 shutdown 才会让那边的读取马上返回。拿不到底层连接时退回到普通的关闭。"""
    def cut() -> None:
        try:
            get_socket().shutdown(socket.SHUT_RDWR)
        except Exception:  # noqa: BLE001
            try:
                close()
            except Exception:  # noqa: BLE001 - 连接可能已经关了
                pass
    return cut


class WireError(Exception):
    """请求失败；message 是给用户看的说明。config 表示问题出在接口设置上（地址、密钥、模型），改设置才能解决。"""

    def __init__(self, message: str, config: bool = False) -> None:
        super().__init__(message)
        self.config = config


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict | None          # None：模型给的参数不是合法的 JSON 对象
    raw: str = ""


@dataclass
class Reply:
    message: dict | None       # 要追加进历史的助手消息；None 表示这一步什么内容都没有
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    stop: str = "end"          # end / tools / length / refusal
    usage: tuple[int, int] = (0, 0)


@dataclass
class ModelList:
    ids: list[str]             # 模型名称，可以直接填进"模型"一栏
    note: str = ""             # 这份列表筛过什么（如"只列出对话模型"）；没筛过就是空的


# ---------------------------------------------------------------- 报错说明 ----

def _scrub(text: str, key: str) -> str:
    """有的服务会在报错里回显密钥，展示前去掉。"""
    return text.replace(key, "***") if len(key) >= 6 else text


def _detail(body: object) -> str:
    """从服务商的报错正文里取出一句人能看懂的话。"""
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", "replace")
    if isinstance(body, str):
        text = body.strip()
        if not text or text.startswith("<"):             # 空的，或是一张 HTML 错误页
            return ""
        try:
            body = json.loads(text)
        except ValueError:
            return " ".join(text.split())[:300]
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("type") or ""
        elif isinstance(err, str):
            msg = err
        else:
            msg = body.get("message") or body.get("msg") or body.get("detail") or ""
        return " ".join(str(msg).split())[:300]
    return ""


def status_error(status: int, detail: str, key: str) -> WireError:
    """把服务商返回的 HTTP 状态码说成人话，附上它自己的说明。"""
    config = False
    if status == 401:
        head, config = "API Key 无效或已过期（HTTP 401）。", True
    elif status == 402:
        head = "账户余额不足，或这个模型还没有开通（HTTP 402）。"
    elif status == 403:
        head, config = "这个密钥没有权限使用该模型或接口（HTTP 403）。", True
    elif status == 404:
        head, config = "接口地址或模型名称不对，也可能是「服务」一栏选得不对（HTTP 404）。", True
    elif status == 429:
        head = "请求太频繁，或额度用完了（HTTP 429），请稍后再试。"
    elif 300 <= status < 400:
        head, config = f"接口地址发生了跳转（HTTP {status}），请改成服务商文档里的最终地址。", True
    elif status >= 500:
        head = f"模型服务暂时不可用（HTTP {status}），请稍后再试。"
    else:
        head = f"请求被服务商拒绝（HTTP {status}）。"
    detail = _scrub(detail, key)
    return WireError(f"{head}服务商的说明：{detail}" if detail else head, config)


def _unreachable(profile: ApiProfile) -> WireError:
    return WireError(f"连不上接口地址 {profile.base_url}，请检查网络（或代理）以及地址是否正确。", True)


# ------------------------------------------------------------ 读取模型列表 ----

NOT_A_LIST = "接口有回应，但内容不是模型列表。模型名称请照服务商的文档手动填写。"
EMPTY_LIST = "服务商返回的模型列表是空的。模型名称请照它的文档手动填写。"


class _Offline(WireError):
    """连不上或等超时了：同一台主机上换个路径再试也没有意义。"""


class _NoListing(WireError):
    """这个地址不提供模型列表（不少服务确实没有这个接口）。"""


def _listing_error(status: int, detail: str, profile: ApiProfile) -> WireError:
    """读模型列表时的 HTTP 错误。404 这一类说明这个地址不提供列表，不算填错了什么。"""
    if status in (404, 405, 501):
        text = f"这个接口地址不提供模型列表（HTTP {status}），模型名称请照服务商的文档手动填写。"
        if profile.base_url != profile.preset.base_url:
            text += "接口地址是自己填的话，也请核对一下。"
        return _NoListing(text)
    error = status_error(status, detail, profile.api_key)
    if status in (401, 403):
        # 有的服务对它没有的路径也回 401/403，和密钥不对分不出来；保存时的连接测试才是准的
        return WireError(f"{error}（密钥确认没错的话，可能是这家服务不提供模型列表：手动填写模型名称，"
                         "再点「保存并测试连接」试试。）", error.config)
    return error


def _model_id(item: object, strip: str = "") -> str:
    """列表里的一项 → 模型名称。不像模型名称的（空的、带空白的、过长的）返回空串，调用方会跳过。"""
    if isinstance(item, dict):
        raw = item.get("id") or item.get("model")          # 百炼的列表里，模型名称放在 model 字段
    elif isinstance(item, str):
        raw = item
    else:
        raw = getattr(item, "id", None)                    # SDK 解析出来的对象
    if not isinstance(raw, str):
        return ""
    name = raw.strip()
    if strip and name.startswith(strip):
        name = name[len(strip):]
    if not name or len(name) > MAX_MODEL or any(ch.isspace() or ord(ch) < 32 for ch in name):
        return ""
    return name


def _list_items(body: object) -> list | None:
    """从响应里找出模型列表。标准形状是 {"data": [...]}；另外认得 xAI 的 {"models": [...]}
    和百炼的 {"output": {"models": [...]}}。认不出来返回 None。"""
    if isinstance(body, list):
        return body
    if not isinstance(body, dict):
        return None
    for key in ("data", "models"):
        if isinstance(body.get(key), list):
            return body[key]
    output = body.get("output")
    if isinstance(output, dict) and isinstance(output.get("models"), list):
        return output["models"]
    return None


# ---------------------------------------------------------- Anthropic 格式 ----

def _env_custom_header_names() -> list[str]:
    """环境变量 ANTHROPIC_CUSTOM_HEADERS 里的请求头名字。SDK 会把它们并进每个请求——那是给别的服务
    准备的，可能带着那边的凭据，所以直连用户自己填的接口时要逐个去掉。"""
    names = []
    for line in os.environ.get("ANTHROPIC_CUSTOM_HEADERS", "").split("\n"):
        name = line.split(":", 1)[0].strip() if ":" in line else ""
        if name:
            names.append(name)
    return names


def _with_cache_mark(messages: list[dict]) -> list[dict]:
    """在最后一条消息的最后一个内容块上放缓存断点（复制后再改，不动历史本身）。

    一轮对话里要往返好几次，每次都带着完整的历史；有了断点，重复的前缀按缓存价计费。"""
    if not messages:
        return messages
    last = messages[-1]
    content = last.get("content")
    if not isinstance(content, list) or not content or not isinstance(content[-1], dict):
        return messages
    marked = {**content[-1], "cache_control": {"type": "ephemeral"}}
    return [*messages[:-1], {**last, "content": [*content[:-1], marked]}]


class AnthropicWire:
    def __init__(self, profile: ApiProfile) -> None:
        self.profile = profile
        headers: dict = {name: anthropic.Omit() for name in _env_custom_header_names()}
        if not profile.is_anthropic_official and profile.api_key:
            headers["X-Api-Key"] = profile.api_key        # SDK 用 Authorization 头送密钥；有的兼容服务只认这个头
        # 显式传 api_key 和 base_url：这样 SDK 不会再去读环境变量或 `ant auth login` 的登录
        self.client = anthropic.Anthropic(
            api_key=profile.api_key or "none", base_url=profile.base_url, max_retries=MAX_RETRIES,
            timeout=anthropic.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT), default_headers=headers,
            http_client=anthropic.DefaultHttpxClient(follow_redirects=False))

    @staticmethod
    def _tools(tools: Sequence[Tool]) -> list[dict]:
        # 不带 type 字段：Messages 接口的自定义工具就是这个形状，兼容服务也按这个形状实现
        return [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]

    def user_message(self, text: str, note: str, carry: str = "", images: Sequence[dict] = ()) -> dict:
        """images：[{"mime": "image/png", "data": base64 字符串}]，放在用户这句话前面（不给时和以前一样）。
        形状照 Anthropic 文档 build-with-claude/vision（base64 来源，image/jpeg、png、gif、webp）。"""
        blocks = [{"type": "text", "text": carry}] if carry else []
        blocks += [{"type": "image", "source": {"type": "base64", "media_type": im["mime"], "data": im["data"]}}
                   for im in images]
        blocks += [{"type": "text", "text": part} for part in (text, note) if part]
        return {"role": "user", "content": blocks}

    def tool_results(self, results: Sequence[tuple[ToolCall, ToolResult]]) -> list[dict]:
        return [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call.id, "content": result.text(),
             **({"is_error": True} if result.is_error else {})} for call, result in results]}]

    def _prompt(self, system: str, messages: list[dict]) -> tuple[object, list[dict]]:
        """系统提示词和消息发出去时的形状。缓存断点只加给 Anthropic 官方接口：它要显式标记才缓存；
        兼容服务大多自动缓存，有的明确不支持这个字段。"""
        if not self.profile.is_anthropic_official:
            return system, messages
        return ([{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                _with_cache_mark(messages))

    def _wrap(self, exc: Exception, listing: bool = False) -> WireError:
        if isinstance(exc, anthropic.APIStatusError):
            detail = _detail(exc.body) or _detail(str(getattr(exc, "message", "")))
            if listing:
                return _listing_error(exc.status_code, detail, self.profile)
            return status_error(exc.status_code, detail, self.profile.api_key)
        if isinstance(exc, anthropic.APITimeoutError):
            return WireError("等模型服务回应超时了，请稍后再试。")
        if isinstance(exc, anthropic.APIConnectionError):
            return _unreachable(self.profile)
        if isinstance(exc, ValueError):
            return WireError("模型服务返回的内容无法解析（可能是工具参数不完整），这一轮没有完成，可以重试。")
        return WireError("和模型服务的连接中断了，这一轮没有完成，请重试。")

    def send(self, system: str, tools: Sequence[Tool], messages: list[dict],
             on_text: Callable[[str], None], hold: Hold) -> Reply:
        system_param, messages_param = self._prompt(system, messages)
        return self._stream(self.client, {"model": self.profile.model, "max_tokens": MAX_TOKENS, "system": system_param,
                                          "tools": self._tools(tools), "messages": messages_param}, on_text, hold)

    def complete(self, system: str, user: str, max_tokens: int, read_timeout: float, hold: Hold) -> Reply:
        """一次性补全（brain/oneshot.py 用）：不带工具，只有一条用户消息。

        不加缓存标记：每次问的内容都不一样，标了只会按写缓存的价钱多付，读不回来。"""
        client = self.client.with_options(timeout=anthropic.Timeout(read_timeout, connect=CONNECT_TIMEOUT))
        return self._stream(client, {"model": self.profile.model, "max_tokens": max_tokens, "system": system,
                                     "messages": [self.user_message(user, "")]}, lambda piece: None, hold)

    def _stream(self, client: anthropic.Anthropic, params: dict, on_text: Callable[[str], None], hold: Hold) -> Reply:
        try:
            with client.messages.stream(**params) as stream:
                hold(_cutter(lambda: stream.response.extensions["network_stream"].get_extra_info("socket"),
                             stream.close))
                for event in stream:
                    if event.type == "text":
                        on_text(event.text)
                final = stream.get_final_message()
        except (anthropic.APIError, _httpx.HTTPError, _httpx.StreamError, ValueError) as exc:
            raise self._wrap(exc) from None
        finally:
            hold(None)

        blocks = [b.to_dict(mode="json") for b in final.content]
        # 空的文字块原样发回去会被接口拒绝
        blocks = [b for b in blocks if not (b.get("type") == "text" and not str(b.get("text") or "").strip())]
        text = "".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")
        calls = [ToolCall(str(b.get("id") or ""), str(b.get("name") or ""),
                          b["input"] if isinstance(b.get("input"), dict) else None,
                          json.dumps(b.get("input"), ensure_ascii=False))
                 for b in blocks if b.get("type") == "tool_use"][:MAX_TOOL_CALLS]
        stop = {"max_tokens": "length", "refusal": "refusal", "tool_use": "tools"}.get(final.stop_reason or "", "end")
        if calls and stop == "end":
            stop = "tools"                                  # 个别兼容服务调了工具却不改 stop_reason
        usage = final.usage
        used_in = sum(int(getattr(usage, name, 0) or 0) for name in
                      ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        return Reply({"role": "assistant", "content": blocks} if blocks else None, text, calls, stop,
                     (used_in, int(getattr(usage, "output_tokens", 0) or 0)))

    def ping(self) -> None:
        """实际发一次请求，确认：地址通、密钥有效、模型存在、接口接受助手要用的全部工具定义和流式输出。"""
        client = self.client.with_options(max_retries=0, timeout=anthropic.Timeout(PING_TIMEOUT, connect=10.0))
        try:
            with client.messages.stream(model=self.profile.model, max_tokens=16, tools=self._tools(TOOLS),
                                        messages=[{"role": "user", "content": PING_TEXT}]) as stream:
                for _ in stream:
                    break                                   # 收到第一个事件就够了，不必等它说完
        except (anthropic.APIError, _httpx.HTTPError, _httpx.StreamError, ValueError) as exc:
            raise self._wrap(exc) from None

    def list_models(self) -> ModelList:
        """问服务商有哪些模型（GET {接口地址}/v1/models）。和对话请求用同一个 SDK 客户端，密钥的去向完全一样。"""
        client = self.client.with_options(max_retries=0, timeout=anthropic.Timeout(PING_TIMEOUT, connect=10.0))
        # 官方接口：一页取完，只要对新用户开放的（active）；兼容服务不一定认识这两个参数，就不带
        params: dict = {"limit": MAX_MODELS, "lifecycle": ["active"]} if self.profile.is_anthropic_official else {}
        ids: list[str] = []
        try:
            page = client.models.list(**params)
            for _ in range(LIST_PAGES):
                before = len(ids)
                for item in getattr(page, "data", None) or []:
                    name = _model_id(item)
                    if name and name not in ids:
                        ids.append(name)
                # 这一页没有新东西就停：有的兼容服务不理会翻页参数，每次都回同一页
                if len(ids) == before or len(ids) >= MAX_MODELS or not page.has_next_page():
                    break
                page = page.get_next_page()
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as exc:
            raise self._wrap(exc, listing=True) from None
        except (_httpx.HTTPError, _httpx.StreamError):
            raise WireError("和模型服务的连接中断了，请重试。") from None
        except (anthropic.APIError, AttributeError, TypeError, ValueError):   # 回来的不是 JSON，或者形状对不上
            raise WireError(NOT_A_LIST) from None
        if not ids:
            raise WireError(EMPTY_LIST)
        return ModelList(ids[:MAX_MODELS])


# -------------------------------------------------------- OpenAI 兼容格式 ----

class OpenAIWire:
    def __init__(self, profile: ApiProfile) -> None:
        self.profile = profile
        self.url = profile.base_url.rstrip("/") + "/chat/completions"
        self.usage_in_stream = True       # 请求里带 stream_options 以拿到用量；个别服务不认这个字段，会去掉后重试

    def _headers(self, accept: str = "text/event-stream") -> dict:
        headers = {"Content-Type": "application/json", "Accept": accept, "User-Agent": f"stockagent/{__version__}"}
        if self.profile.api_key:
            headers["Authorization"] = f"Bearer {self.profile.api_key}"
        return headers

    @staticmethod
    def _tools(tools: Sequence[Tool]) -> list[dict]:
        return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                  "parameters": t.input_schema}} for t in tools]

    def user_message(self, text: str, note: str, carry: str = "", images: Sequence[dict] = ()) -> dict:
        """images 同上。有图时 content 换成分段的形式（Chat Completions 的 image_url 段，base64 用 data URL）；
        没有图时和以前一样是一整段文字。模型本身不能看图时，服务商会报错，照常显示给用户。"""
        joined = "\n\n".join(part for part in (carry, text, note) if part)
        if not images:
            return {"role": "user", "content": joined}
        parts: list[dict] = [{"type": "text", "text": carry}] if carry else []
        parts += [{"type": "image_url", "image_url": {"url": f"data:{im['mime']};base64,{im['data']}"}}
                  for im in images]
        rest = "\n\n".join(part for part in (text, note) if part)
        if rest:
            parts.append({"type": "text", "text": rest})
        return {"role": "user", "content": parts}

    def tool_results(self, results: Sequence[tuple[ToolCall, ToolResult]]) -> list[dict]:
        return [{"role": "tool", "tool_call_id": call.id, "content": result.text()} for call, result in results]

    def _open(self, body: dict, timeout: tuple[float, float], retries: int) -> requests.Response:
        """发请求，返回已确认成功的响应（还没读正文）；失败时抛 WireError。"""
        attempt = 0
        with_usage = self.usage_in_stream
        while True:
            payload = {**body, "stream_options": {"include_usage": True}} if with_usage else body
            try:
                resp = requests.post(self.url, headers=self._headers(), json=payload, stream=True, timeout=timeout,
                                     allow_redirects=False)
            except requests.Timeout:
                raise WireError("等模型服务回应超时了，请稍后再试。") from None
            except requests.RequestException:
                if attempt < retries:
                    attempt += 1
                    time.sleep(attempt)
                    continue
                raise _unreachable(self.profile) from None
            if resp.status_code == 200:
                self.usage_in_stream = with_usage             # 去掉 stream_options 才成功的话，以后都不带
                return resp
            try:
                text = resp.text[:4000]
            except requests.RequestException:
                text = ""
            finally:
                resp.close()
            if resp.status_code in (400, 422) and with_usage:
                with_usage = False                            # 可能是这家不认 stream_options：去掉再试一次
                continue
            if resp.status_code in RETRY_STATUS and attempt < retries:
                attempt += 1
                time.sleep(attempt)
                continue
            raise status_error(resp.status_code, _detail(text), self.profile.api_key)

    def _chunks(self, resp: requests.Response) -> Iterator[dict]:
        """把响应拆成一个个增量。正常是 SSE；有的中转服务不理会 stream 参数、直接回一整段 JSON，也接住。"""
        if "application/json" in resp.headers.get("content-type", "").lower():
            try:
                data = json.loads(resp.content.decode("utf-8", "replace"))
            except ValueError:
                return
            if isinstance(data, dict):
                choices = [{**c, "delta": c.get("message") or {}} for c in data.get("choices") or []
                           if isinstance(c, dict)]
                yield {**data, "choices": choices}
            return
        for raw in resp.iter_lines():
            line = raw.decode("utf-8", "replace").strip() if raw else ""
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if isinstance(chunk, dict):
                yield chunk

    def _stream_error(self, chunk: dict) -> WireError | None:
        if chunk.get("error"):                               # 有的服务出错时仍带着 choices（finish_reason 为 error）
            detail = _scrub(_detail(chunk), self.profile.api_key)
            return WireError("模型服务返回了错误。" + (f"服务商的说明：{detail}" if detail else ""))
        return None

    def _body(self, messages: list[dict], tools: Sequence[Tool]) -> dict:
        body: dict = {**self.profile.preset.extra, "model": self.profile.model, "messages": messages, "stream": True}
        if tools:
            body["tools"] = self._tools(tools)
        return body

    def send(self, system: str, tools: Sequence[Tool], messages: list[dict],
             on_text: Callable[[str], None], hold: Hold) -> Reply:
        body = self._body([{"role": "system", "content": system}, *messages], tools)
        return self._stream(body, (CONNECT_TIMEOUT, READ_TIMEOUT), on_text, hold)

    def complete(self, system: str, user: str, max_tokens: int, read_timeout: float, hold: Hold) -> Reply:
        """一次性补全（brain/oneshot.py 用）：不带工具，只有一条用户消息。

        max_tokens 在这种格式里不发：和对话一样用服务商的默认上限——各家对这个参数的名字和支持不一
        （有的只认 max_completion_tokens），发错了整个请求会被拒绝。回答被截断时 stop 是 length。"""
        body = self._body([{"role": "system", "content": system}, self.user_message(user, "")], ())
        return self._stream(body, (CONNECT_TIMEOUT, read_timeout), lambda piece: None, hold)

    def _stream(self, body: dict, timeout: tuple[float, float], on_text: Callable[[str], None], hold: Hold) -> Reply:
        resp = self._open(body, timeout, MAX_RETRIES)
        hold(_cutter(lambda: resp.raw.connection.sock, resp.close))
        text: list[str] = []
        extras: dict = {}
        slots: list[dict] = []
        finish, usage = "", (0, 0)
        try:
            for chunk in self._chunks(resp):
                error = self._stream_error(chunk)
                if error:
                    raise error
                used = chunk.get("usage")
                if isinstance(used, dict):
                    usage = (int(used.get("prompt_tokens") or 0), int(used.get("completion_tokens") or 0))
                choices = chunk.get("choices") or []
                if not choices or not isinstance(choices[0], dict):
                    continue
                delta = choices[0].get("delta") or {}
                _collect_extras(extras, delta)
                piece = delta.get("content")
                if isinstance(piece, str) and piece:
                    text.append(piece)
                    on_text(piece)
                for item in delta.get("tool_calls") or []:
                    _merge_tool_call(slots, item)
                finish = choices[0].get("finish_reason") or finish
        except requests.RequestException:
            raise WireError("和模型服务的连接中断了，这一轮没有完成，请重试。") from None
        finally:
            hold(None)
            resp.close()

        content = "".join(text)
        calls, echoed = [], []
        for n, slot in enumerate(slots):
            if not slot["name"]:
                continue
            call_id = slot["id"] or f"call_{int(time.time() * 1000)}_{n}"
            raw = slot["arguments"].strip() or "{}"
            try:
                args = json.loads(raw)
            except ValueError:
                args = None
            if not isinstance(args, dict):
                args = None
            calls.append(ToolCall(call_id, slot["name"], args, raw))
            # 服务商附在这个调用上的其它字段（如 Gemini 的思考签名）原样带回，缺了会被拒绝
            echoed.append({**slot.get("extra", {}), "id": call_id, "type": "function",
                           "function": {"name": slot["name"], "arguments": raw if args is not None else "{}"}})
        stop = "length" if finish == "length" else "tools" if calls else \
            "refusal" if finish == "content_filter" else "end"
        if not content.strip() and not calls:
            return Reply(None, "", [], stop, usage)
        # 没有文字时用空字符串而不是 null：好几家的文档都要求这个字段是字符串
        message: dict = {"role": "assistant", "content": content if content.strip() else ""}
        if self.profile.preset.echo_reasoning:
            message.update(extras)
        if echoed:
            message["tool_calls"] = echoed
        return Reply(message, content if content.strip() else "", calls, stop, usage)

    def ping(self) -> None:
        """实际发一次请求，确认：地址通、密钥有效、模型存在、接口接受助手要用的全部工具定义和流式输出。"""
        resp = self._open(self._body([{"role": "user", "content": PING_TEXT}], TOOLS), (10.0, PING_TIMEOUT), 0)
        try:
            for chunk in self._chunks(resp):
                error = self._stream_error(chunk)
                if error:
                    raise error
                return                                       # 收到第一段数据就够了，不必等它说完
            raise WireError("接口有回应，但内容不是预期的格式。请确认接口地址和所选的服务是否对得上。", True)
        except requests.RequestException:
            raise _unreachable(self.profile) from None
        finally:
            resp.close()

    # ---------------------------------------------------------- 模型列表 ----
    def _get_json(self, url: str, query: dict) -> object:
        """GET 一个地址并把正文按 JSON 解析。和对话请求一样：不跟随跳转，密钥只放在 Authorization 头里。"""
        headers = self._headers("application/json")
        del headers["Content-Type"]                           # GET 没有正文
        try:
            resp = requests.get(url, params=query or None, headers=headers, stream=True,
                                timeout=(10.0, PING_TIMEOUT), allow_redirects=False)
        except requests.Timeout:
            raise _Offline("等模型服务回应超时了，请稍后再试。") from None
        except requests.RequestException:
            raise _Offline(str(_unreachable(self.profile)), True) from None
        try:
            chunks, size = [], 0
            for chunk in resp.iter_content(65536):
                size += len(chunk)
                if size > LIST_BYTES:
                    raise WireError("服务商返回的模型列表太大，读不下来。模型名称请照它的文档手动填写。")
                chunks.append(chunk)
        except requests.Timeout:
            raise _Offline("等模型服务回应超时了，请稍后再试。") from None
        except requests.RequestException:
            raise _Offline("和模型服务的连接中断了，请重试。") from None
        finally:
            resp.close()
        raw = b"".join(chunks)
        if not 200 <= resp.status_code < 300:
            raise _listing_error(resp.status_code, _detail(raw[:4000]), self.profile)
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise WireError(NOT_A_LIST) from None

    def _read_list(self, url: str, query: dict, paged: bool, strip: str) -> list[str]:
        """从一个地址读出模型名称；paged 时按 page_no / page_size 一页页取完（百炼的写法）。"""
        found: dict[str, float] = {}                          # 名称 → 发布时间（没有就是 0）；字典本身保留先后顺序
        seen = 0
        for page in range(1, LIST_PAGES + 1):
            body = self._get_json(url, {**query, "page_no": str(page)} if paged else query)
            items = _list_items(body)
            if items is None:
                detail = _scrub(_detail(body), self.profile.api_key)
                raise WireError(NOT_A_LIST + (f"服务商的说明：{detail}" if detail else ""))
            before = len(found)
            for item in items:
                name = _model_id(item, strip)
                if name and name not in found and len(found) < MAX_MODELS:
                    created = item.get("created") if isinstance(item, dict) else None
                    found[name] = float(created) if isinstance(created, (int, float)) and \
                        not isinstance(created, bool) else 0.0
            seen += len(items)
            # 取完了就停：总数到了，或者这一页没有新东西（防止对方不理会翻页参数时原地打转）
            output = body.get("output") if isinstance(body, dict) else None
            total = output.get("total") if isinstance(output, dict) else None
            if not paged or len(found) == before or len(found) >= MAX_MODELS or \
                    (isinstance(total, int) and seen >= total):
                break
        if not found:
            raise WireError(EMPTY_LIST)
        # 有发布时间的话新的排前面（各家给的顺序很随意）；排序是稳定的，没有时间的保持服务商给的顺序
        return sorted(found, key=lambda name: -found[name])

    def list_models(self) -> ModelList:
        """问服务商有哪些模型。先按这一家文档里的做法（和标准做法不同的话，见 Preset.listing），
        不行再试标准的 GET {接口地址}/models；两个地址都在用户填的那台主机上。"""
        base = self.profile.base_url.rstrip("/")
        parts = urlsplit(base)
        listing = self.profile.preset.listing
        plain = (f"{base}/models", {}, "")
        sources = [plain]
        if listing.get("url") or listing.get("query"):
            url = str(listing.get("url") or "{base}/models").format(base=base, origin=f"{parts.scheme}://{parts.netloc}")
            sources.insert(0, (url, dict(listing.get("query") or {}), str(listing.get("note") or "")))
        errors: list[WireError] = []
        for url, query, note in sources:
            try:
                ids = self._read_list(url, query, bool(listing.get("paged")) and (url, query) != plain[:2],
                                      str(listing.get("strip") or ""))
            except _Offline:
                raise
            except WireError as exc:
                errors.append(exc)                            # 这个地址没读到，试下一个
                continue
            return ModelList(ids, note)
        # 都没读到：优先报说得出具体原因的那个（比如密钥不对），而不是"这个地址不提供列表"
        raise next((e for e in errors if not isinstance(e, _NoListing)), errors[-1])


_ECHO_TEXT = ("reasoning_content", "reasoning", "encrypted_content")      # 分片到达的字符串，按顺序拼接
_DETAIL_TEXT = ("text", "summary", "data")


def _deep_merge(base: dict, new: dict) -> dict:
    out = dict(base)
    for key, value in new.items():
        out[key] = _deep_merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def _merge_details(acc: list[dict], items: list) -> None:
    """reasoning_details（OpenRouter 的写法）是带类型的片段列表：同一个 index 的片段拼成一条，签名等字段后到后补。"""
    for item in items:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        target = next((d for d in acc if isinstance(index, int) and d.get("index") == index
                       and d.get("type") == item.get("type")), None)
        if target is None:
            acc.append(dict(item))
            continue
        for key, value in item.items():
            if key in _DETAIL_TEXT and isinstance(value, str) and isinstance(target.get(key), str):
                target[key] += value
            elif value is not None:
                target[key] = value


def _collect_extras(extras: dict, delta: dict) -> None:
    """收下服务商在标准字段之外给的"思考"类内容：思考正文、加密原文、签名。

    它们不显示给用户，但带思考的模型大多要求在后续请求里原样带回（DeepSeek、Kimi、千问、Gemini 等的文档都这样写），
    不带回轻则效果变差，重则请求被拒绝。"""
    for key in _ECHO_TEXT:
        piece = delta.get(key)
        if isinstance(piece, str) and piece:
            extras[key] = extras.get(key, "") + piece
    details = delta.get("reasoning_details")
    if isinstance(details, list):
        _merge_details(extras.setdefault("reasoning_details", []), details)
    extra = delta.get("extra_content")
    if isinstance(extra, dict):
        extras["extra_content"] = _deep_merge(extras.get("extra_content") or {}, extra)


def _merge_tool_call(slots: list[dict], item: object) -> None:
    """把一段工具调用增量并进去：第一段带 id 和函数名，后面的只有参数片段。"""
    if not isinstance(item, dict):
        return
    fn = item.get("function") if isinstance(item.get("function"), dict) else {}
    index = item.get("index")
    if not isinstance(index, int):
        # 有的服务不给 index：带着新 id 或函数名的是新的一个调用，否则是上一个调用的参数片段
        same = bool(slots) and bool(item.get("id")) and slots[-1]["id"] == str(item["id"])
        fresh = not slots or (not same and bool(item.get("id") or fn.get("name")))
        index = len(slots) if fresh else len(slots) - 1
    if not 0 <= index < MAX_TOOL_CALLS:
        return
    while len(slots) <= index:
        slots.append({"id": "", "name": "", "arguments": ""})
    slot = slots[index]
    if item.get("id"):
        slot["id"] = str(item["id"])
    if fn.get("name"):
        slot["name"] = str(fn["name"])
    args = fn.get("arguments")
    if isinstance(args, str):
        slot["arguments"] += args
    elif isinstance(args, dict):                             # 不规范但见得到：参数直接给成了对象
        slot["arguments"] = json.dumps(args, ensure_ascii=False)
    for key, value in item.items():                          # 标准字段之外的（如思考签名）留着，回传时带上
        if key not in ("index", "id", "type", "function") and value is not None:
            extra = slot.setdefault("extra", {})
            extra[key] = _deep_merge(extra[key], value) if isinstance(value, dict) and isinstance(extra.get(key), dict) \
                else value


def make_wire(profile: ApiProfile) -> AnthropicWire | OpenAIWire:
    return AnthropicWire(profile) if profile.format == "anthropic" else OpenAIWire(profile)


def check_connection(profile: ApiProfile) -> None:
    """保存之前的连接测试；不通时抛 WireError（message 说明原因）。"""
    make_wire(profile).ping()


def list_models(profile: ApiProfile) -> ModelList:
    """问服务商有哪些模型可以用；读不到时抛 WireError（message 说明原因）。profile 里的模型名称用不到，可以是空的。"""
    return make_wire(profile).list_models()
