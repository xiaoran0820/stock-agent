"""用户在设置页里接入的"自己的 API"：校验、保存、对外只给掩码。

默认没有任何接入：配置文件不存在时，对话功能是关闭的。用户在设置页填写并测试通过后，配置（含密钥）
保存在数据目录下的 ai_api.json，文件权限设为仅本人可读写。网页只能拿到掩码后的信息，密钥不会再被读出来。
"""

from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

FILE_NAME = "ai_api.json"
ANTHROPIC_HOST = "api.anthropic.com"
FORMATS = ("anthropic", "openai")
MAX_URL, MAX_MODEL, MAX_KEY = 300, 120, 2000


class ProfileError(ValueError):
    """填写的内容不合要求；message 可直接展示给用户。"""


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    format: str                 # anthropic：Anthropic Messages 格式；openai：OpenAI 兼容的 Chat Completions 格式；空：由用户选
    base_url: str               # 留空表示要用户自己填
    models: tuple[str, ...]     # 建议的模型名（第一个是默认值）；用户可以改成别的
    note: str = ""              # 显示在设置页上的一句提示：密钥去哪里创建、这一家要注意什么
    extra: dict = field(default_factory=dict)   # 这一家的请求里要额外带上的参数
    echo_reasoning: bool = True                 # 思考内容是否随历史原样带回（多数带思考的模型要求这样做）
    # 读取模型列表时，这一家和标准做法（GET {接口地址}/models，返回 {"data": [{"id": …}]}）不一样的地方：
    #   url    列表的地址，{base} 是接口地址，{origin} 是它的"协议://主机"部分
    #   query  要带的查询参数（一般是让服务商只返回能用的那一类模型）
    #   paged  True 表示按 page_no / page_size 分页（百炼的写法）
    #   strip  模型名称前面要去掉的前缀
    #   note   这份列表筛过什么，显示在页面上
    listing: dict = field(default_factory=dict)


# 接口地址、模型名称和各家的特殊要求是 2026-11-22 对照各家官方文档核对的（Ollama、LM Studio 两项是 2026-12-09）。
# 模型名称更新很快，改这张表之前先重新查文档；用户也可以在设置页里直接填别的模型名称。
PRESETS = (
    Preset("anthropic", "Claude（Anthropic）", "anthropic", f"https://{ANTHROPIC_HOST}",
           ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"),
           note="密钥在 Claude Console 里创建。"),
    Preset("deepseek", "DeepSeek", "openai", "https://api.deepseek.com",
           ("deepseek-v4-pro", "deepseek-flash"),
           note="密钥在 DeepSeek 开放平台创建。"),
    Preset("qwen", "通义千问（阿里云百炼）", "openai", "https://dashscope.aliyuncs.com/compatible-mode/v1",
           ("qwen4-max", "qwen3.7-plus", "qwen3.8-flash"),
           note="密钥在阿里云百炼控制台创建。国内站和国际站的密钥不通用；控制台里若给了带业务空间 ID 的专属地址，"
                "也可以把接口地址换成它。",
           # 文档：模型列表不在兼容接口下面，而在同一台主机的 /api/v1/models，可以按能力筛选
           listing={"url": "{origin}/api/v1/models", "paged": True, "note": "只列出支持工具调用的文本模型",
                    "query": {"capabilities": "TG", "features": "function-calling", "page_size": "100"}}),
    Preset("zhipu", "智谱 GLM", "openai", "https://open.bigmodel.cn/api/paas/v4",
           ("glm-5.3", "glm-4.7-flashx", "glm-4.7-flash"),
           note="密钥在智谱开放平台（bigmodel.cn）的 API Keys 页面创建。glm-4.7-flash 是免费模型。"),
    Preset("kimi", "Kimi（月之暗面）", "openai", "https://api.moonshot.cn/v1",
           ("kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3"),
           note="密钥在 Kimi 开放平台创建。国内站和国际站的密钥不通用，国际站的接口地址是 https://api.moonshot.ai/v1。"),
    Preset("doubao", "豆包（火山方舟）", "openai", "https://ark.cn-beijing.volces.com/api/v3",
           ("doubao-seed-2-1-pro-260915", "doubao-seed-2-1-lite-260915", "doubao-seed-2-0-mini-260428"),
           note="密钥在火山方舟控制台的「API Key 管理」创建；模型要先在「开通管理」里开通才能调用。"),
    Preset("ernie", "文心一言（百度千帆）", "openai", "https://qianfan.baidubce.com/v2",
           ("ernie-5.1", "ernie-5.5-flash-preview"),
           note="密钥在百度智能云控制台的「安全认证 → API Key」创建。"),
    Preset("hunyuan", "腾讯混元", "openai", "https://tokenhub.tencentmaas.com/v1",
           ("hy4", "hy4-flash", "hy3"),
           note="密钥在腾讯云 TokenHub 控制台创建，模型要先开通。"),
    Preset("minimax", "MiniMax", "anthropic", "https://api.minimax.cn/anthropic",
           ("MiniMax-M3.1-Flash", "MiniMax-M3"),
           note="密钥在 MiniMax 开放平台的「接口密钥」里创建。"),
    Preset("siliconflow", "硅基流动", "openai", "https://api.siliconflow.cn/v1",
           ("deepseek-ai/DeepSeek-V4-Flash", "Pro/deepseek-ai/DeepSeek-V4", "Pro/zai-org/GLM-5.2"),
           note="密钥在硅基流动的「API 密钥」页面创建。它上面模型很多：填好密钥后点「读取模型列表」来挑，"
                "或者到模型广场里复制名称，要选带 Tools 标签的。",
           listing={"query": {"sub_type": "chat"}, "note": "只列出对话模型"}),
    Preset("openai", "OpenAI（GPT）", "openai", "https://api.openai.com/v1",
           ("gpt-5.6-terra",),
           note="密钥在 OpenAI 的开发者平台创建。GPT-6 系列要走另一种接口才能调用工具，这里暂不支持，"
                "所以用的是 gpt-5.6-terra，并关闭了它的推理。",
           extra={"reasoning_effort": "none"}),          # 文档：这个接口里调用工具时，推理强度只能是 none
    Preset("gemini", "Google Gemini", "openai", "https://generativelanguage.googleapis.com/v1beta/openai",
           ("gemini-4-hydrogen", "gemini-4-carbon", "gemini-3.6-flash", "gemini-3.5-flash-lite"),
           note="密钥在 Google AI Studio 创建。",
           listing={"strip": "models/"}),                # 列表里的名称可能带着 models/ 前缀，文档里调用时都不带
    Preset("xai", "xAI Grok", "openai", "https://api.x.ai/v1",
           ("grok-4.7", "grok-4.3"),
           note="密钥在 xAI 的开发者控制台创建。",
           echo_reasoning=False,                         # 文档：这个接口不需要、也没有地方接收带回的思考内容
           listing={"url": "{base}/language-models"}),   # 文档：/models 里还有绘图、视频模型，这个地址只列语言模型
    Preset("openrouter", "OpenRouter", "openai", "https://openrouter.ai/api/v1",
           ("~anthropic/claude-sonnet-latest", "~openai/gpt-sol-latest", "google/gemini-3-flash-preview"),
           note="密钥在 OpenRouter 创建。模型名称是「厂商/模型」的形式：填好密钥后点「读取模型列表」来挑，"
                "或者到它的网站上复制，要选支持工具调用的。",
           extra={"provider": {"require_parameters": True}},    # 只路由到支持工具调用的上游，否则工具会被悄悄忽略
           listing={"query": {"supported_parameters": "tools"}, "note": "只列出支持工具调用的模型"}),
    # 本机的模型服务（地址是 http://localhost，is_local_host 放行 http 和不填密钥）。两家都用 OpenAI 兼容的 Chat Completions：
    # Ollama 文档写明这个接口支持 tools、stream_options，不支持 tool_choice（wire 不发它）；LM Studio 文档写明支持工具调用、
    # 流式时工具调用分块送。助手的提示词和工具说明约 2 万个 token（2026-12-09 按 57 个工具的字数估的），上下文要调大。
    Preset("ollama", "Ollama（本机）", "openai", "http://localhost:11434/v1",
           ("qwen3:8b", "gpt-oss:20b"),
           note="在这台电脑上跑开源模型，不用填 API Key（Ollama 不检查密钥）。先用 ollama pull 下载模型，再点「读取模型列表」"
                "挑一个支持工具调用的。Ollama 默认的上下文只有 4096 个 token，放不下助手的提示词和工具说明（约 2 万个 token）："
                "启动 Ollama 之前把环境变量 OLLAMA_CONTEXT_LENGTH 设成 32768 或更大。模型在局域网另一台电脑上的，"
                "那边设 OLLAMA_HOST=0.0.0.0:11434，这里把 localhost 换成那台电脑的地址。"),
    Preset("lmstudio", "LM Studio（本机）", "openai", "http://localhost:1234/v1",
           ("openai/gpt-oss-20b",),
           note="在这台电脑上跑开源模型：在 LM Studio 里启动本机服务、加载模型，再点「读取模型列表」挑一个。地址里的 1234 是"
                "它文档示例用的端口，改过就照实际的填。默认不用填 API Key；在开发者页面的服务设置里打开了「Require Authentication」"
                "的，填在那里创建的令牌。加载模型时把上下文长度调到 32768 以上（助手的提示词和工具说明约 2 万个 token）。"
                "模型在局域网另一台电脑上的，那边打开「Serve on Local Network」，这里把 localhost 换成那台电脑的地址。"),
    Preset("other", "其他服务", "", "", (),
           note="照服务商文档填写接口地址和模型名称。大多数服务（包括本机的模型服务）用的是 OpenAI 兼容格式。"),
)
PRESET_MAP = {p.id: p for p in PRESETS}
OTHER = "other"

# 用户常把完整的请求地址贴进来；这些结尾由程序（或 SDK）自己拼，先去掉
_ENDPOINT_SUFFIXES = {"openai": ("/chat/completions",), "anthropic": ("/v1/messages", "/messages", "/v1")}


def is_local_host(host: str) -> bool:
    """本机或局域网里的主机：只有这类地址允许用 http://，也允许不填密钥（本地模型服务通常不需要）。"""
    host = host.strip("[]").lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or "." not in host and ":" not in host:      # 不带点的主机名只在本地网络里能解析
        return True
    if host.endswith((".localhost", ".local", ".lan", ".internal", ".home.arpa")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def normalize_base_url(raw: str, fmt: str) -> str:
    """把用户填的接口地址整理成 `scheme://host[:port][/path]`，不合要求时抛 ProfileError。"""
    text = (raw or "").strip()
    if not text:
        return ""
    if len(text) > MAX_URL or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ProfileError("接口地址的格式不对，请照服务商文档里的 Base URL 填写。")
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ProfileError("接口地址的格式不对，请照服务商文档里的 Base URL 填写。") from None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise ProfileError("接口地址要以 https:// 开头，例如 https://api.deepseek.com")
    if parts.username or parts.password:
        raise ProfileError("接口地址里不要带用户名或密码，密钥请填在 API Key 一栏。")
    if parts.query or parts.fragment:
        raise ProfileError("接口地址不要带 ? 或 # 后面的内容。")
    if parts.scheme == "http" and not is_local_host(host):
        raise ProfileError("这个地址要用 https://。只有本机或局域网里的服务可以用 http://，否则密钥会以明文在网络上传输。")
    path = parts.path.rstrip("/")
    for suffix in _ENDPOINT_SUFFIXES.get(fmt, ()):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return f"{parts.scheme}://{netloc}{path}"


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80)


def _clean_token(value: str, label: str, limit: int) -> str:
    text = (value or "").strip()
    if len(text) > limit or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ProfileError(f"{label}里不能有空格或换行，请检查是否多复制了内容。")
    return text


@dataclass(frozen=True)
class ApiProfile:
    provider: str
    format: str
    base_url: str
    model: str
    api_key: str
    saved_at: float = 0.0

    @property
    def preset(self) -> Preset:
        return PRESET_MAP.get(self.provider) or PRESET_MAP[OTHER]     # 认不出的（旧版本存的）都当作"其他"

    @property
    def provider_name(self) -> str:
        return self.preset.name

    @property
    def host(self) -> str:
        return _origin(self.base_url)[1]

    @property
    def is_anthropic_official(self) -> bool:
        return self.host == ANTHROPIC_HOST

    def fingerprint(self) -> str:
        """换了接口格式、地址或模型，之前攒下的模型上下文就不能原样接着用了（密钥轮换不算）。"""
        return f"{self.format}|{self.base_url}|{self.model}"

    def public(self) -> dict:
        """给网页看的信息：没有密钥本身，只有末四位用来辨认。"""
        key = self.api_key
        hint = f"····{key[-4:]}" if len(key) >= 12 else ("已保存" if key else "未填写")
        return {"provider": self.preset.id, "provider_name": self.provider_name, "format": self.format,
                "base_url": self.base_url, "model": self.model, "key_hint": hint, "saved_at": self.saved_at}


def build_profile(provider: str, base_url: str, model: str, api_key: str,
                  current: ApiProfile | None = None, fmt: str = "", *, need_model: bool = True) -> ApiProfile:
    """校验用户提交的内容并组装成配置。密钥留空表示沿用已保存的那一个——但仅限接口地址没换的情况。

    fmt 只对"其他服务"有意义：由用户选接口格式，不选时按最常见的 OpenAI 兼容格式。
    need_model=False 用在"读取模型列表"上：那时模型还没选，其余的规则（尤其是密钥的那几条）完全一样。"""
    preset = PRESET_MAP.get((provider or "").strip())
    if preset is None:
        raise ProfileError("请先选择要接入的服务。")
    fmt = preset.format or (fmt or "openai").strip()
    if fmt not in FORMATS:
        raise ProfileError("接口格式只能选 OpenAI 兼容或 Anthropic。")
    url = normalize_base_url(base_url, fmt) or preset.base_url
    if not url:
        raise ProfileError("请填写接口地址（服务商文档里的 Base URL）。")
    name = _clean_token(model, "模型名称", MAX_MODEL)
    if not name and need_model:
        raise ProfileError("请填写模型名称。")
    key = _clean_token(api_key, "API Key ", MAX_KEY)
    if not key:
        local = is_local_host(_origin(url)[1])
        if current is not None and current.api_key and _origin(current.base_url) == _origin(url):
            key = current.api_key
        elif current is not None and current.api_key and not local:
            raise ProfileError("换了接口地址，需要重新填写 API Key：已保存的密钥只会发给原来的地址。")
        elif not local:
            raise ProfileError("请填写 API Key。")
    return ApiProfile(provider=preset.id, format=fmt, base_url=url, model=name, api_key=key)


def presets_public() -> list[dict]:
    return [{"id": p.id, "name": p.name, "format": p.format, "base_url": p.base_url, "models": list(p.models),
             "note": p.note} for p in PRESETS]


class ProfileStore:
    """当前接入的 API（最多一个）。读取有内存缓存；保存是"写临时文件再改名"，不会留下写了一半的文件。"""

    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / FILE_NAME
        self._lock = threading.Lock()
        self._loaded = False
        self._profile: ApiProfile | None = None

    def _read(self) -> ApiProfile | None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            profile = ApiProfile(provider=str(raw["provider"]), format=str(raw["format"]), base_url=str(raw["base_url"]),
                                 model=str(raw["model"]), api_key=str(raw.get("api_key") or ""),
                                 saved_at=float(raw.get("saved_at") or 0))
        except (OSError, ValueError, KeyError, TypeError):
            return None                                   # 没有文件，或文件被改坏了：都当作没有接入
        if profile.format not in FORMATS or not profile.base_url or not profile.model:
            return None
        return profile

    def get(self) -> ApiProfile | None:
        with self._lock:
            if not self._loaded:
                self._profile, self._loaded = self._read(), True
            return self._profile

    def save(self, profile: ApiProfile) -> ApiProfile:
        profile = ApiProfile(**{**asdict(profile), "saved_at": time.time()})
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(asdict(profile), fh, ensure_ascii=False, indent=2)
            os.chmod(tmp, 0o600)                           # 临时文件若早已存在，创建时给的权限不会生效
            os.replace(tmp, self.path)
            self._profile, self._loaded = profile, True
        return profile

    def clear(self) -> bool:
        with self._lock:
            existed = self.path.exists()
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self._profile, self._loaded = None, True
        return existed
