"""运行配置：全部来自环境变量（或项目根目录的 .env），不在代码里写任何密钥。"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent / "web"
AGENT_FILE = BASE_DIR / "agents" / "stock-agent.md"
ENVIRONMENT_FILE = BASE_DIR / "environments" / "stock-agent.yaml"
LOCK_FILE = BASE_DIR / "claude-lock.json"

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


# SDK 会自动读取的凭据类环境变量（最后一个是附加请求头，里面常带着网关的凭据）
CREDENTIAL_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS")


def _load_dotenv() -> dict[str, str | None]:
    """把 .env 读进环境变量（已有的环境变量优先），并返回 .env 里写了哪些值。"""
    try:
        from dotenv import dotenv_values, load_dotenv
    except ImportError:  # pragma: no cover - 依赖缺失时仅使用系统环境变量
        return {}
    path = BASE_DIR / ".env"
    load_dotenv(path, override=False)
    return dict(dotenv_values(path)) if path.exists() else {}


def scrub_inherited_credentials(environ: MutableMapping[str, str],
                                own: Mapping[str, str | None]) -> list[str]:
    """只使用"为本应用配置的" Anthropic 凭据，返回被忽略的环境变量名。

    Managed Agents 这条路认的凭据只有两种：项目 .env 里写的，或 `ant auth login` 的登录。从外面继承来的
    ANTHROPIC_AUTH_TOKEN / ANTHROPIC_BASE_URL / ANTHROPIC_CUSTOM_HEADERS 一律不用：它们通常是别的工具
    自己的配置（在 Claude Code 或 Claude 桌面应用里启动本程序时会继承到；把 Claude Code 接到其他模型
    服务时也是靠这些变量）。拿来调用 Managed Agents 不会成功，还会把那边的密钥发给不相干的服务器。
    单独导出的 ANTHROPIC_API_KEY 是常规用法，保留；但它若和令牌或接口地址一起出现，就当作同一套
    外部配置一并忽略。（在设置页里接入的"自己的 API"不走环境变量，见 aiprofile.py。）
    """
    own = {k: v for k, v in own.items() if k in CREDENTIAL_VARS and v}
    for name in CREDENTIAL_VARS:                       # 空值会被 SDK 当成"用空密钥认证"，直接去掉
        if name not in own and environ.get(name) == "":
            del environ[name]
    foreign_gateway = any(name in environ and name not in own
                          for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"))
    ignored = []
    for name in CREDENTIAL_VARS:
        if name in own:
            environ[name] = own[name]                  # .env 里写的优先于继承来的
        elif name in environ and (name != "ANTHROPIC_API_KEY" or foreign_gateway):
            del environ[name]
            ignored.append(name)
    return ignored


def _anthropic_config_dir() -> Path:
    """`ant auth login` 保存登录信息的目录（只用来判断"是否登录过"，不读取里面的内容）。"""
    override = os.environ.get("ANTHROPIC_CONFIG_DIR")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    if os.name == "nt" and appdata:
        return Path(appdata) / "Anthropic"
    return Path.home() / ".config" / "anthropic"


def _float(name: str, default: float) -> float:
    """环境变量里的数。写的不是数，或者是无穷大、NaN，都用默认值（无穷大的端口启动就崩，无穷大的花费上限
    会让 /api/status 写不出 JSON）。"""
    try:
        value = float(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return value if math.isfinite(value) else default


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    app_password: str            # 访问口令；为空表示不设口令（只允许本机访问）
    data_dir: Path
    agent_id: str                # Managed Agents 的 agent ID（agent_...）
    environment_id: str          # Managed Agents 的环境 ID（env_...）
    session_budget_usd: float    # 单个对话的花费上限（美元，按官方标价计），0 表示不设
    workspace: str               # Console 里查看会话用的 workspace 标识
    fake_brain: bool             # 开发/演示用：不调用模型，返回脚本化回复
    ignored_env: tuple[str, ...] = ()   # 启动时被忽略的、从外部继承来的凭据环境变量名

    @property
    def db_path(self) -> Path:
        return self.data_dir / "stockagent.db"

    @property
    def is_loopback(self) -> bool:
        return self.host in LOOPBACK_HOSTS

    def has_credentials(self) -> bool:
        """是否"看起来"配置了 Anthropic 凭据（.env / 环境变量，或 ant auth login 的本地配置）。"""
        if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            return True
        cred_dir = _anthropic_config_dir() / "credentials"
        try:
            return cred_dir.is_dir() and any(cred_dir.glob("*.json"))
        except OSError:
            return False

    def managed_status(self) -> dict:
        """.env 里的 Managed Agents 这条路是否配齐，以及还差哪一步。整体的接入状态见 brain.agent_status。"""
        missing = []
        if not self.has_credentials():
            missing.append("credentials")
        if not (self.agent_id and self.environment_id):
            missing.append("agent")
        return {"ready": not missing, "missing": missing}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    ignored = scrub_inherited_credentials(os.environ, _load_dotenv())
    data_dir = Path(os.environ.get("STOCKAGENT_DATA_DIR") or BASE_DIR / "data").expanduser()
    agent_id = os.environ.get("STOCKAGENT_AGENT_ID", "").strip()
    environment_id = os.environ.get("STOCKAGENT_ENVIRONMENT_ID", "").strip()
    if not (agent_id and environment_id) and LOCK_FILE.exists():
        # 没在 .env 里写 ID 时，直接读 ant apply 生成的 claude-lock.json
        from .brain.setup import read_lock_ids
        lock_agent, lock_env = read_lock_ids()
        agent_id, environment_id = agent_id or lock_agent, environment_id or lock_env
    return Settings(
        host=os.environ.get("STOCKAGENT_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=int(_float("STOCKAGENT_PORT", 8000)),
        app_password=os.environ.get("STOCKAGENT_PASSWORD", "").strip(),
        data_dir=data_dir,
        agent_id=agent_id,
        environment_id=environment_id,
        session_budget_usd=max(0.0, _float("STOCKAGENT_SESSION_BUDGET_USD", 2.0)),
        workspace=os.environ.get("STOCKAGENT_WORKSPACE", "default").strip() or "default",
        fake_brain=os.environ.get("STOCKAGENT_FAKE_BRAIN", "").strip().lower() in ("1", "true", "yes"),
        ignored_env=tuple(ignored),
    )
