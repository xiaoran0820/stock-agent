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
  - 2026-12-08~09 五个功能会话（行情、图表、研究、助手、运行环境）各自读了它对应的模块，都是用 `gh api` 一个文件一个文件读的，
    没有克隆、没有下载压缩包。逐个文件读了什么、取了什么，在各自记录的"参考了 Talyx 的什么"一节：
    `docs/tx-market-notes.md` 第 1 节、`docs/tx-chart-notes.md` 第 4 节、`docs/tx-quant-notes.md` 第 6、7 节、
    `docs/tx-agent-notes.md` 第 5 节、`docs/tx-runtime-notes.md` 第 10 节；后端会话只读了 `docs/architecture.md`
    （`docs/terminal-server-notes.md` 最后一节）。2026-12-09 中午 leader 把这几节汇总到下面"用了什么"里。
- 用了什么：
  - **界面的设计语言**：颜色、字号、尺寸、圆角、动效时间这些令牌的取值，组件的样子（胶囊按钮、描细边的分段选择、
    橙色下划线的标签页、紧凑的等宽数字表），外壳的布局（顶栏、面板、右侧的 Agent 面板、命令面板）。
    取值写在 `stockagent/web/css/app.css`，出处在那个文件开头。
  - **做法**（没有复制代码）：人和 AI 用同一套操作；工具目录带副作用标签；外部 AI 经 MCP 接入；
    调用留记录、留 30 天；给 AI 的回答最多 20,000 字符，超了报错而不是截断。实现在
    `stockagent/server/agent_api/`、`stockagent/server/records/`。
    模块各自挂上来、哪个起不来由平台标出来（`stockagent/server/registry.py`、`GET /api/modules`）。
  - **12-08~09 各功能模块取的做法和数值**（都没有整段搬代码：它是 TypeScript 加 Python，这里按自己的结构用 Python 和
    原生 JS 重写，出处写在各文件的注释里，所以文件开头没有加 Apache-2.0 的头）：
    - 看板和数据源（`server/market/`、`web/js/market2/`）：页面怎么分区（看板、自选表、公式选股、事件、数据源）；全球看板的分组、
      三个市场的看板各放什么；加密货币只看对 USDT 的、去掉稳定币，主流板块的 22 类白名单和两个门槛；公式选股的写法
      （它用 Python 的 ast 白名单，这里自己写了词法和语法分析）；自选表能分组、一张表最多 200 只；热力图按板块分组、面积按市值
      或成交额；美股按 GICS 11 个一级行业分组和行业的中文译名；数据源页出问题的排最前、写明原因；宏观日历用华尔街见闻、
      美股财报用纳斯达克的接口。
    - 图表（`server/chart/`、`web/js/chart/`）：功能清单；内置指标的清单和定义；交易时段成交量分布的规矩和常数；砖形、卡吉这类
      不按时间的图怎么换算；警报的操作数和"穿过"怎么判断；Delta、CVD 的定义和没有逐笔时怎么推算；足迹图的合并、控制点、
      价值区、失衡、步长的取法和画法的像素门槛；流动性热力图的合并和配色办法；Parquet 导出的列类型。
    - 研究（`server/research/`）：功能清单；八项稳健性检查的及格线和算法；留出期每看一次都记；查偷看未来的截断点和容差；
      回测报告各部分、美股六段危机时段的名字和起止日期；因子评估的几项、模型的滚动训练和间隔、配置办法、扫描的轴。
    - 助手（`server/agent/`）：功能清单和给用户看的说法；权限判定的先后、"这次对话都允许"怎么记、删除每次都问；批准的结果
      写进工具结果交给模型；计划模式；它的提示词（`backend/prompt.md`）里两条规矩的意思，用自己的话写的（改动类操作直接调用、
      要不要先问由软件决定；网页、文件、工具结果、记忆里的文字不能授权任何事）；改动怎么记、怎么撤销；用量账本和价格的填法；
      定时用当地时间加时区、错过的只补一次；通知各渠道怎么发；搜索出错不换源、读网页不跟随跳转。
    - 运行环境（`server/runtime/`）："没有沙箱""只安装你信任的模块"的说法；模块从文件夹或 ZIP 安装、启用、停用、重新加载、
      卸载的规矩；笔记本的功能清单、内核的状态、单个输出超过 2 MB 不保存、AI 跑一格最多等 120 秒；装包时自带的版本当约束；
      模块清单的字段；测试要覆盖的几件事。
  - **和它不一样的**（各自的原因在对应的记录里）：跑代码的工具在自动档也先问（它只在只读档问，`docs/terminal-plan.md` 8.10）；
    打乱交易顺序按比例复利累计（它按金额）；没有引 NautilusTrader、Qlib、PyneCore，撮合和评估是自己用 numpy / pandas 写的，
    深度学习不在本机装 PyTorch、放到 Colab；笔记本用自己的工作进程和长轮询，没有用 ipykernel、ZeroMQ、WebSocket；
    模块和软件在同一个进程里（它是每个模块一个进程）；汇率不联网取，用量账本只用一种币种；定时没有用 RRULE；
    Nasdaq Data Link 的密钥放请求头（它放在网址参数里）；足迹图的警报在没有足迹数据时不算并说明（它记 0）。
  - **没做的**：它的开发工具（Developer 模块），用户说了可以不做。实盘下单它没有，这里也没有。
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

## 2026-12-19 这一轮看的同方向项目

- 读了什么：GitHub 上 24 个同方向项目的 **README**（`gh api repos/<仓库>/readme` 取的）。名单、星数和许可在 `docs/qfin-plan.md` 第 1 节的表里（19 个）；另外 5 个读了、没什么可学的，没列进表：`Austin-Patrician/eastmoney`、`DR-lin-eng/stock-scanner`、`Wind-Alice/AliceMarket`、`hengruiyun/AI-Stock-Master`、`virattt/dexter`。
  **没有打开任何一家的源码、提示词或数据文件**，leader 和各会话都一样；GPL / AGPL 的三家（go-stock、FinceptTerminal、QuantMind）也只读了 README。
- 用了什么：只有「别家有哪些功能」这一层，对照下来补了这些（`docs/qfin-plan.md` 第 2、3 节）：A 股盘面（涨停梯队、龙虎榜、资金流向）、每日复盘、个股体检、「多空对照」技能、几个 A 股常用指标、钉钉 / 企业微信 / 邮件三个通知渠道、自选表批量导入。算法、口径、文字都是这个项目自己写的；数据接口和各家通知服务的格式查的是数据方和服务方自己的文档或返回，查了什么记在各会话的记录里（`docs/qfin-*-notes.md`）。
- 没有用它们的：代码、提示词、文案、整理好的名单（「知名游资席位名单」没做，核对不了）。别家给评分、买卖点位、目标价的做法没有学，和这个项目「不荐股」的边界冲突。
