"""Managed Agents 的一次性配置辅助。

    python -m stockagent.brain.setup export   # 由代码生成 agents/stock-agent.md 和 environments/stock-agent.yaml
    python -m stockagent.brain.setup link     # ant apply 之后，把 claude-lock.json 里的 ID 写进 .env
    python -m stockagent.brain.setup check    # 检查定义文件是否和代码一致

agent（模型、提示词、工具清单）和环境是持久资源：用 `ant apply` 创建/更新一次，
应用运行时只按 ID 引用它们，不会在请求路径里重复创建。
"""

from __future__ import annotations

import json
import re
import sys

from ..config import AGENT_FILE, BASE_DIR, ENVIRONMENT_FILE, LOCK_FILE
from ..tools import agent_tool_definitions
from . import prompts

ENVIRONMENT_YAML = """# 股票研究助手的运行环境（Claude Managed Agents）
# 行情、新闻、回测工具都在你自己的服务器上执行，云端容器不需要联网，所以网络设为 limited 且不放行任何主机。
name: stock-agent-env
config:
  type: cloud
  networking:
    type: limited
"""


def _indent(text: str) -> str:
    return text.replace("\n", "\n  ")


def render_agent() -> str:
    """生成 agent 定义：YAML 头（JSON 也是合法的 YAML 值）+ Markdown 正文（系统提示词）。"""
    tools = json.dumps(agent_tool_definitions(), ensure_ascii=False, indent=2)
    head = [
        "---",
        "# 本文件由 `python -m stockagent.brain.setup export` 生成，请改代码后重新生成，不要手工编辑。",
        f"name: {json.dumps(prompts.AGENT_NAME, ensure_ascii=False)}",
        f"description: {json.dumps(prompts.AGENT_DESCRIPTION, ensure_ascii=False)}",
        "model:",
        f"  id: {prompts.MODEL}",
        f"  effort: {prompts.EFFORT}",
        "# 只有自定义工具：全部在应用服务器本地执行，云端不启用 bash / 文件 / 网页搜索等内置工具",
        f"tools: {_indent(tools)}",
        "metadata:",
        "  app: stockagent",
        "---",
        "",
    ]
    return "\n".join(head) + prompts.assistant_prompt() + "\n"


def export() -> int:
    AGENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    ENVIRONMENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    AGENT_FILE.write_text(render_agent(), encoding="utf-8")
    ENVIRONMENT_FILE.write_text(ENVIRONMENT_YAML, encoding="utf-8")
    print(f"已生成 {AGENT_FILE.relative_to(BASE_DIR)} 和 {ENVIRONMENT_FILE.relative_to(BASE_DIR)}")
    return 0


def check() -> int:
    ok = AGENT_FILE.exists() and AGENT_FILE.read_text(encoding="utf-8") == render_agent() \
        and ENVIRONMENT_FILE.exists() and ENVIRONMENT_FILE.read_text(encoding="utf-8") == ENVIRONMENT_YAML
    print("定义文件与代码一致" if ok else "定义文件已过期，请运行：python -m stockagent.brain.setup export")
    return 0 if ok else 1


def read_lock_ids() -> tuple[str, str]:
    """从 claude-lock.json 里取 (agent_id, environment_id)，取不到返回空串。"""
    try:
        resources = json.loads(LOCK_FILE.read_text(encoding="utf-8")).get("resources") or {}
    except (OSError, ValueError):
        return "", ""

    def find(suffix: str) -> str:
        for path, item in resources.items():
            if path.replace("\\", "/").endswith(suffix) and isinstance(item, dict):
                return str(item.get("id") or "")
        return ""

    return find("agents/stock-agent.md"), find("environments/stock-agent.yaml")


def link() -> int:
    agent_id, env_id = read_lock_ids()
    if not (agent_id and env_id):
        print("没有在 claude-lock.json 里找到 agent / 环境的 ID。请先运行：\n"
              "  ant apply agents/stock-agent.md environments/stock-agent.yaml", file=sys.stderr)
        return 1
    env_path = BASE_DIR / ".env"
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    for key, value in (("STOCKAGENT_AGENT_ID", agent_id), ("STOCKAGENT_ENVIRONMENT_ID", env_id)):
        line = f"{key}={value}"
        if re.search(rf"^{key}=.*$", text, flags=re.M):
            text = re.sub(rf"^{key}=.*$", line, text, flags=re.M)
        else:
            text = (text.rstrip("\n") + "\n" if text else "") + line + "\n"
    env_path.write_text(text, encoding="utf-8")
    print(f"已写入 .env：\n  STOCKAGENT_AGENT_ID={agent_id}\n  STOCKAGENT_ENVIRONMENT_ID={env_id}\n重启服务后生效。")
    return 0


def main(argv: list[str]) -> int:
    commands = {"export": export, "link": link, "check": check}
    if len(argv) != 1 or argv[0] not in commands:
        print(__doc__)
        return 2
    return commands[argv[0]]()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
