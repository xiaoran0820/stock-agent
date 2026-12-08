# 复用清单

这个项目参考过哪些外部项目、读了什么、用了什么，照实记在这里。由 leader 维护。

## TalyxTerminal

- 仓库：`TalyxTerminal/TalyxTerminal`，Apache-2.0（Copyright TalyxTerminal contributors）。
- 谁读的、读了什么：
  - 2026-12-07 Gemini：`docs/architecture.md`、几个模块的声明文件、`kernel/router.py` 和 `host/ai.py` 的开头。
  - 2026-12-08 leader（Claude）：`README.md`、`docs/architecture.md`、`docs/design/tokens.css`、
    `docs/user-guide.zh-CN.md`（工作区、图表、回测、Agent 几节）、`sdk/ui/src/ui/styles.ts` 的组件规则、
    `.github/assets/` 下的五张界面截图、仓库的文件清单。
  - 界面会话读了什么、取了哪些值，见 `docs/terminal-ui-notes.md`。
- 用了什么：
  - **界面的设计语言**：颜色、字号、尺寸、圆角、动效时间这些令牌的取值，组件的样子（胶囊按钮、描细边的分段选择、
    橙色下划线的标签页、紧凑的等宽数字表），外壳的布局（顶栏、面板、右侧的 Agent 面板、命令面板）。
    取值写在 `stockagent/web/css/app.css`，出处在那个文件开头。
  - **做法**（没有复制代码）：人和 AI 用同一套操作；工具目录带副作用标签；外部 AI 经 MCP 接入；
    调用留记录、留 30 天；给 AI 的回答最多 20,000 字符，超了报错而不是截断。实现在
    `stockagent/server/agent_api/`、`stockagent/server/records/`。
- 没有用它的：字体文件（这个项目不放字体文件）、标志和图标、任何 Python / TypeScript 源码。

## PA Agent

- 仓库：`Duliy/PA_Agent`（镜像），AGPL-3.0。
- 谁读的、读了什么：
  - 2026-12-07 Gemini 按用户的要求读了它的四个源文件（两阶段编排、一致性检查、K 线特征、经验库读取），
    随后写了一批模块，留在主目录里没有提交。**那批文件没有进这个仓库**，下面这一轮也没有用它们。
  - 2026-12-08 leader（Claude）按用户的要求读了：`README.md`、`PA_Agent使用文档.md`、仓库的文件清单，
    以及这些模块里每个函数的**名字、参数和开头两三行**（多数是文档字符串；没有往下读函数体）：`ai/kline_features.py`、`ai/structure_levels.py`、
    `ai/trend_context.py`、`ai/cycle_enums.py`、`ai/coherence_checks.py`、`ai/market_features.py`、
    `ai/decision_continuity.py`、`records/experience_reader.py`、`util/trade_metrics.py`。
    **没有读**：`prompt_engineering/` 下的提示词和知识文件、决策树的文字（`二元决策.txt`、`ai/decision_nodes.py`）、
    `ai/prompt_assembler.py`、`orchestrator/two_stage.py`。
  - 写代码的后端会话、界面会话：没有打开过这个仓库，也没有打开 Gemini 留下的文件；
    依据是 leader 用自己的话写的功能说明（`docs/terminal-plan.md` 第 5 节）。
- 用了什么：**只有功能和思路**——程序先算好 K 线特征再交给模型、诊断和决策分两个阶段、闸门不过就不进第二阶段、
  结构校验加一致性检查、失败带原因重试再降级、决策路径可视化、和上一次的结论对照、按周期位置分桶的经验库、
  完整落盘、分析后接着追问。
- 没有用它的：代码、提示词、决策树的题目和文字、周期位置的八种分类、交易倾向四档、策略文件路由表。
  题目和三个数据结构用的是用户自己写的 P0 规格（`stockagent/server/pa/`，提交 `584274c`，
  写在任何人接触 PA_Agent 之前）。
- 这不是严格意义上的"洁净室"：写功能说明的人读过它的文档和函数清单。写代码的会话没有接触过它的源码。
