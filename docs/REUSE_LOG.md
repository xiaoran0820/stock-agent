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
  - 2026-12-08 晚 leader 又读了：`README.md` 的功能列表和 Roadmap、`docs/user-guide.zh-CN.md` 的社区、数据源、图表、量化、
    笔记本、Agent 几节、`modules/chart/README.md`、`modules/market/README.md`、`modules/quant/README.md` 里和订单流、
    数据录制、数据源、笔记本有关的段落（搜出来的，没有通读）、`modules/market/docs/mt5.md`、
    `modules/chart/backend/orderflow.py` 开头 70 行、仓库的文件清单。用途：核对它到底有没有实盘下单（没有，
    见 `docs/terminal-plan.md` 8.6），以及写 8.7 那一节的功能说明。
  - 2026-12-08 追加的四个功能会话（行情、图表、量化、Agent）各自读它对应的模块，读了什么、用了什么写在
    `docs/tx-market-notes.md`、`docs/tx-chart-notes.md`、`docs/tx-quant-notes.md`、`docs/tx-agent-notes.md` 的
    "参考了 Talyx 的什么"一节；之后加的运行环境会话记在 `docs/tx-runtime-notes.md`。做完以后 leader 汇总到这里。
- 用了什么：
  - **界面的设计语言**：颜色、字号、尺寸、圆角、动效时间这些令牌的取值，组件的样子（胶囊按钮、描细边的分段选择、
    橙色下划线的标签页、紧凑的等宽数字表），外壳的布局（顶栏、面板、右侧的 Agent 面板、命令面板）。
    取值写在 `stockagent/web/css/app.css`，出处在那个文件开头。
  - **做法**（没有复制代码）：人和 AI 用同一套操作；工具目录带副作用标签；外部 AI 经 MCP 接入；
    调用留记录、留 30 天；给 AI 的回答最多 20,000 字符，超了报错而不是截断。实现在
    `stockagent/server/agent_api/`、`stockagent/server/records/`。
    模块各自挂上来、哪个起不来由平台标出来（`stockagent/server/registry.py`、`GET /api/modules`）。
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
  - 2026-12-08 晚些时候，用户说交易倾向和预测下一根 K 线也要做、"去看他的源码怎么写的然后学习怎么实现"。
    leader 又读了：`ai/decision_stance.py` **全文**（四档的名字、别名归一、写进第二阶段提示词的那段说明）、
    `gui/prediction_format.py`（预测怎么显示）、`ai/prompts/schemas.py` 和 `gui/future_trend_panel.py` 里
    和预测字段有关的那些行（搜出来的，没有通读这两个文件）。
  - 写代码的后端会话、界面会话：没有打开过这个仓库，也没有打开 Gemini 留下的文件；
    依据是 leader 用自己的话写的功能说明（`docs/terminal-plan.md` 第 5 节）。
- 用了什么：**只有功能和思路**——程序先算好 K 线特征再交给模型、诊断和决策分两个阶段、闸门不过就不进第二阶段、
  结构校验加一致性检查、失败带原因重试再降级、决策路径可视化、和上一次的结论对照、按周期位置分桶的经验库、
  完整落盘、分析后接着追问。
  12-08 追加的两样也是只取功能：**交易倾向四档**（档位，以及"倾向只调边缘情况怎么取舍、硬性的禁止项四档都一样、
  最激进的一档也不越过禁止项"这个思路）和**预测下一根 K 线、下一段行情**（给几种结果的概率、可以说看不出来、
  把上一次的预测带进下一次）。功能说明是 leader 用自己的话写的，在 `docs/terminal-plan.md` 8.2、8.3；
  命中率跟着记、程序模式按历史频率算、"交易者方程"的胜率用自己量出来的证据，这几条是这个项目自己加的。
  四档里三个的英文 id（conservative / balanced / aggressive）和它一样，是通用的词。
- 没有用它的：代码、提示词（包括交易倾向那段写给模型的说明文字）、决策树的题目和文字、周期位置的八种分类、策略文件路由表。
  题目和三个数据结构用的是用户自己写的 P0 规格（`stockagent/server/pa/`，提交 `584274c`，
  写在任何人接触 PA_Agent 之前）。
- 这不是严格意义上的"洁净室"：写功能说明的人读过它的文档、函数清单，和上面写明的那几个文件。写代码的会话没有接触过它的源码。
