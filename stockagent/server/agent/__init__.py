"""助手模块（终端版的 Agent）：权限档和批准卡片、计划模式、撤销 / 重做一轮、从这里改 / 分叉、用量账本、
Bot 和定时任务、个性化 / 记忆 / 知识库 / 技能、联网搜索、通知渠道。

对话本身仍由 `stockagent/chat.py` + `brain/direct.py` 跑；这个模块在启动时把自己的 `TurnHooks`
挂到直连大脑上（`hooks.py`），在一轮对话里插手权限、计划模式、改动记录和用量。路由在 `api.py`，
数据在数据目录下的 `agent.db`，密钥（搜索服务、通知渠道）在 `agent_secrets.json`（只有本人可读写）。
做法参考了 TalyxTerminal 的 Agent 模块（Apache-2.0），读了什么、取了什么见 `docs/tx-agent-notes.md`。
"""
