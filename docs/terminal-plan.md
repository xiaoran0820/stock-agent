# 终端版改造方案：Talyx 式界面 + 价格行为模块

2026-12-08 起。用户的要求（原话）："前端界面像 talyx，然后他们俩的功能也要有"——"他们俩"是
TalyxTerminal 和 PA Agent。这份文档由 leader 维护，是界面会话和后端会话共同的依据；
各自做了什么、怎么验的，写到 `docs/terminal-ui-notes.md`（界面）和 `docs/terminal-server-notes.md`（后端）。

## 1. 两个项目，和许可证上的规矩

| | TalyxTerminal | PA Agent |
|---|---|---|
| 仓库 | `TalyxTerminal/TalyxTerminal` | `Duliy/PA_Agent`（镜像，原仓库已不在） |
| 许可证 | Apache-2.0 | AGPL-3.0 |
| 是什么 | 本机运行的金融终端：行情、图表、量化、Agent、开发工具五个模块，一个薄平台 | 桌面端的价格行为（Price Action）AI 辅助决策工具：K 线 + 程序算好的特征交给大模型做两阶段分析 |
| 我们怎么用 | 界面的设计语言和外壳照它来；"人和 AI 用同一套操作"的做法照它来。可以参考、可以复用，复用处写明出处，记进 `docs/REUSE_LOG.md` | **只取功能和思路，不抄任何代码、提示词、决策树文字**。题目和文字用用户自己写的 P0 规格（下面第 5.1 节） |

PA Agent 这边的做法（2026-12-08 用户让 leader 去读源码之后定的）：

- leader 读了它的 README、使用文档和各模块的函数清单，用自己的话写成第 5 节的功能说明。
- **写代码的会话不打开 PA_Agent 仓库，不打开 `/tmp/pa_*`，也不打开主目录
  `/Users/xiaoran/Desktop/stock-agent` 里没提交的那几个文件**（`server/features/kline.py`、
  `server/pa/coherence.py`、`server/pa/pipeline.py`、`server/pa/experience.py` 的改动、
  `server/records/store.py`、`server/agent_api/catalog.py`、`tests/test_terminal_modules.py`、
  `docs/REUSE_LOG.md`——那是 Gemini 12-07 读了 PA_Agent 源码之后写的）。照这份文档和仓库里已提交的代码自己写。
- 价格行为里用到的概念（趋势棒、内包线、摆动高低点、回踩、突破、盈亏比……）是这个领域的通用知识，
  实现时按通用的定义自己写，阈值和依据写在代码注释里。

## 2. 两个项目有什么，这一轮做哪些

### TalyxTerminal

| 它有的 | 这一轮 | 说明 |
|---|---|---|
| 深色终端式界面：设计令牌、顶栏、面板、胶囊按钮、等宽数字 | 做 | 第 4 节 |
| Agent 是停在右边的一块面板，和正在看的东西并排 | 做 | 第 4 节 |
| 命令面板（Ctrl/⌘+K） | 做 | 找股票、跳模块、执行操作 |
| 人和 AI 用同一套操作；工具目录带副作用标签；外部 AI 经 MCP 接入；调用留记录；给 AI 的回答有长度上限 | 做 | 第 5.6 节 |
| 涨跌颜色可选（绿涨红跌 / 红涨绿跌） | 做 | 默认红涨绿跌 |
| 行情总览：指数、热力图、涨跌家数、涨跌榜、事件日历、多个自选列表、选股公式、数据源、加密货币 | 做（追加，第 8 节） | 会话 tx-market |
| 图表：画线、警报、回放、指标库、自己写指标、多图联动、图表类型、导出 | 做（追加，第 8 节） | 会话 tx-chart；自己写指标用公式，不跑 Python（8.6） |
| 量化：因子、模型、资产配置、参数扫描、滚动验证、稳健性检查、留出期、成果库 | 做（追加，第 8 节） | 会话 tx-quant；笔记本见 8.6 |
| Agent：权限档、计划模式、撤销、附件、用量和上限、Bot（职责、预算、定时、事件触发、群组）、记忆和知识库、搜索、通知到手机 | 做（追加，第 8 节） | 会话 tx-agent |
| 面板拖拽停靠、工作区保存、模块页、设置分全局和工作区 | 做（追加，第 8 节） | 界面会话 |
| 开发工具 | 不做 | 用户 2026-12-08 说可以不做 |
| 足迹图、流动性热力图、盘口、笔记本、用 Python 写指标和策略、从文件装模块、MT5 等数据源 | 做（追加，8.7） | 用户 12-08 晚：都照 Talyx 的做 |
| 实盘下单、连券商 | Talyx 没有 | 见 8.6 |

### PA Agent

| 它有的 | 这一轮 | 说明 |
|---|---|---|
| 程序先算好 K 线特征，和 K 线一起交给模型 | 做 | 5.2 |
| 两阶段分析：市场诊断 → 交易决策；闸门不过就不进第二阶段 | 做 | 5.3，题目用 P0 规格的 11 个节点 |
| 校验：结构校验、一致性检查、失败带着原因重试、再失败降级 | 做 | 5.4 |
| 决策树：文字列表 + 路径图，分析完自动把路径走一遍 | 做 | 界面 4.4 |
| 决策卡片：方向、入场、止损、止盈、盈亏比；图上画线 | 做 | 措辞见第 3 节 |
| 增量分析、和上一次的结论对照 | 做 | 5.5 |
| 经验库：按周期位置分桶的历史案例 | 做 | 5.5，案例来自本机记录的事后结果 |
| 完整落盘：输入、诊断、决策、证据、模型用量 | 做 | 5.5 |
| 分析后接着追问 | 做 | 右侧助手面板带着这次分析的上下文 |
| 等 K 线收盘再分析 | 已有 | 只用定下来的日 K（`ds.complete_bars`） |
| 交易倾向四档（保守 … 极度激进） | 做（追加，8.2） | 只调边缘情况怎么取舍，硬规则四档都一样 |
| 预测下一根 K 线、下一段行情 | 做（追加，8.3） | 给概率，连命中率一起记 |
| 多周期 | 做（追加，8.4） | 日 / 周 / 月先做，分钟 K 线等数据层有了再接；MT5 / TradingView 数据源没做 |
| 演示模式（回放记录） | 做 | 打开一条历史记录就是回放 |
| 飞书 / PushPlus 通知 | 做（追加） | 会话 tx-agent 的通知渠道 |

## 3. 产品边界（这一轮不变的几条）

- **没有任何交易能力**，也不连券商。Decision 里的 `trade` 只表示"按规则，计划成立"。
- **措辞**：给人看的文字用"计划 / 按规则 / 符合条件 / 证据 / 止盈位 / 止损位 / 仓位上限"，
  不出现"推荐 / 建议买入 / 目标价 / 必涨"（"不是推荐"这种否定说法除外）。新加的工具说明、提示词、接口返回的文字
  都要过 `tests/test_tools_screen_signals.py` 那种逐字检查（后端会话把新文字加进检查范围）。
- 用到的地方都要让人看到"策略是纪律，不是预测"和项目自己的结论（35 种强化学习练法、38 个找规律的检验、
  三个自有策略的评估，没有一种稳定跑赢买入持有）。
- **做空**：港股、美股可以出做空方向的计划；A 股不出（普通账户做不了），趋势向下时写明原因（8.4）。
- **仓位**：只按用户自己设的"单笔风险额度"机械算出上限，写明算法；助手不就个人仓位给建议。
- 给人看的文字（题目、字段解释、局限）只在后端有一份，网页取 `/api/pa/meta`。
- iPhone 版（Swift 后端）这一轮不搬：页面按 `/api/status` 的 `features` 决定显不显示新模块
  （新增 `"pa"`、`"tools"`），Swift 版没有这两项，自然不显示。界面的新样子手机上也要能用（第 4.5 节）。
- AI 仍然默认不接任何模型：没接模型时价格行为模块走"程序模式"，全部功能可用；接了才有"AI 模式"。

## 4. 界面：照 Talyx 的设计语言重做外壳

依据（Apache-2.0，可以直接照着取值，出处写在 `app.css` 开头和 `docs/REUSE_LOG.md`）：

- 令牌：`docs/design/tokens.css`（颜色、字号、尺寸、圆角、动效时间，深浅两套）
- 组件：`sdk/ui/src/ui/styles.ts`（`.tx-btn`、`.tx-seg`、`.tx-tabs`、`.tx-table`、`.tx-panel`、`.tx-input` …）
- 外壳：`web/src/shell/ShellTopBar.css`、`WorkspaceShell.css`、`ExperienceDockview.css`、`HomeScreen.css`
- 截图：仓库 `.github/assets/screenshot-*.png`（图表 + Agent、行情、量化结果、Bot、社区）

读法：`gh api repos/TalyxTerminal/TalyxTerminal/contents/<路径> -H "Accept: application/vnd.github.raw"`。

### 4.1 设计语言（要点，数值以它的 tokens.css 为准）

- 底色从深到浅四层：`#050506` 应用底、`#0B0B0D` 面板、`#111114` 卡片和表头、`#17171B` 浮起。分隔靠 1px 细线
  （白色 6.5% / 11% / 17% 三档），不靠阴影；阴影和毛玻璃只给顶栏和浮层。
- 文字四级：`#F4F3F0`、`#A8A6A1`、`#6E6C68`、`#45443F`。**正文和必要信息只用前两级**（第三级在面板上约 3.7:1，
  只用于非必要的提示和表头；第四级只用于占位），对比度仍按 WCAG AA 自己核一遍。
- 强调色是橙（ember `#F36B21`）：主操作、当前选中、要处理的事、键盘焦点。主按钮不是实心橙，是橙色玻璃
  （`ember-20 → ember-14` 的渐变 + `ember-40` 描边 + `#F8A97E` 文字）。琥珀 `#D6A13F` 表示"留意"。
- 涨跌色 `#20C08A` / `#F04760`，只表示涨跌。默认**红涨绿跌**，设置里可以换成绿涨红跌（`data-up-color`）。
  涨跌仍然双重编码（颜色 + 正负号）。K 线图、分时图的颜色跟着这个设置走。
- 浅色主题是它的"暖纸石"那一套（`data-theme="light"`）。**默认深色**；设置里"深色 / 浅色 / 跟随系统"，
  用户已经选过的不改。
- 字体：正文 13px、表格 12px、数字等宽（tabular）。**不放字体文件**（CSP 只许本站资源、要离线能用，这条不变），
  用它字体栈里的系统字体那一段，中文落到系统的苹方 / 微软雅黑。
- 密度：控件高 28、表格行 30、表头 28、面板内边距 14、顶栏 48、面板标签行 36。触屏上照旧放大点按区（≥ 44）、
  输入框字号 ≥ 16px。
- 圆角：4（标签、工具按钮）/ 6（输入框、菜单项）/ 10（面板、卡片）/ 14（抽屉、对话框）/ 胶囊（按钮）。
- 动效：`cubic-bezier(.22, 1, .36, 1)`，120ms / 280ms；"减少动态效果"时照旧全关。

### 4.2 外壳

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ ◆ 看盘助手   行情  选股  价格行为  回测  快讯            ⌘K 搜索…   助手   ⚙  │ 顶栏 48，毛玻璃
├──────────────────────────────────────────────────┬───────────────────────────┤
│ 面板标签行 36（当前模块里的几页，橙色下划线）       │ 助手                       │
│                                                  │ 对话 …                     │
│ 模块内容                                          │                           │
│                                                  │ [带着当前页面的上下文] 输入框 │
└──────────────────────────────────────────────────┴───────────────────────────┘
```

- 顶栏：标志 + 模块导航（分段的胶囊，当前项底色加亮）+ 右侧的搜索 / 命令入口、助手开关、设置齿轮。
  原来的左侧栏和编号（01、02）去掉。"新功能""从这里开始"收进命令面板和设置页，首页的引导保留。
- **助手是右侧面板**：任何页面都能开关，和内容并排，宽度可拖（记在 localStorage），开关状态也记住。
  输入框上方显示当前上下文（比如"贵州茅台 · 日线"），发消息时带上。内容区窄于 1100 时助手盖在内容上面
  （抽屉），手机上仍然是单独一页。
- 命令面板：Ctrl/⌘+K。输入股票名或代码直接跳到行情；列出模块和常用操作（开始分析、换主题、打开设置…）。
- 页面标题不再是 34px 的大标题：每页一个紧凑的面板头（标题 15~19px + 一句状态 + 右侧主操作），
  脚注、名词解释、空状态、引导这些通用件保留，样子跟着新令牌走。
- 手机和窄屏：底部导航保留（内容页），顶栏只留标志、搜索和齿轮；断点、`kb-open`、安全区、
  `window.kanpanShell` 这些照 CLAUDE.md「手机和平板」那段不变。

### 4.3 现有各页

行情、选股、回测、快讯、设置、新功能页都换成新样子：表格是紧凑的等宽数字表（选中行左侧一条橙线），
分段选择是描细边的胶囊，标签页是橙色下划线，按钮是胶囊，图表的网格、十字线、图例用令牌里的图表色。
功能不减：K 线缩放、信号、选股记录和事后跟踪、强化学习页、AI 接口设置都照旧能用。

### 4.4 价格行为页（新）

接口见 5.7。布局照 Talyx"图表 + 侧栏"的样子：

- 顶部一条工具栏：选股票（搜索）、"开始分析"（主按钮）、模式（程序 / AI，没接模型时 AI 置灰并说明）、
  单笔风险额度、历史记录入口。
- 左边大图：日 K + 关键位（细线，标注"前高 / 前低 / 整数位 / 20 日线"）+ 计划线（入场、止损、止盈各一条，
  只在计划成立或观察时画）。
- 右边一列卡片，从上到下：
  1. **结论**：计划成立 / 观察 / 不做 + 一句原因；第一条提示写明"截至哪天收盘"。
  2. **诊断**：六个问题的答案（趋势、区间位置、最近一根 K 线、量能、离关键位、波动）+ 周期位置。
  3. **决策路径**：11 个节点的路径图（诊断 6 个 → 闸门 4 个 → 入场方式），分析完按顺序点亮一遍；
     停在哪个闸门就在那里标出原因。"减少动态效果"时直接显示结果。
  4. **计划**（成立或观察时）：方向、入场方式、入场位、止损位、止盈位、盈亏比、仓位上限和它的算法。
  5. **证据**：每条证据一行（样本数、胜率、平均收益、是否样本外、是否达标、和基准的对照），
     不达标的写原因。
  6. **和上一次比**：上次的计划后来怎样（等待 / 已触发 / 止损 / 到止盈位 / 失效 / 过期）。
  7. 一致性检查的结果、局限（脚注）。
- 历史记录：列表 + 点开回放；经验库：按周期位置分桶的统计。
- "问助手"：把这次分析带进右侧助手面板接着问。

### 4.5 验证（界面会话自己做完再交）

- 用 `STOCKAGENT_DATA_DIR=$(mktemp -d) STOCKAGENT_PORT=8010 .venv/bin/python -m stockagent` 另起实例，
  不动用户的 `data/`，也不占 8000 和 37415。
- 宽 1440、1024、390 三档，深浅两套，每个页面都走一遍；截图放进 `docs/terminal-ui-notes.md` 提到的位置
  （截图文件放 `docs/progress-report-2026-12-08/`）。
- `docs/ui-editions-plan.md` 第 11 节的 A9~A12（先后点得快）照着再走一遍；K 线缩放（按钮、Ctrl/⌘ 滚轮）再试。
- WebKit 里看一遍（Mac 版和 iPhone 版都是 WKWebView）：`~/.claude/skills/design-guidelines/scripts/webkit-snapshot.swift`。
- 没验到的如实写。

## 5. 后端

### 5.1 P0 规格（用户 2026-12-07 定的，已经在代码里）

- 三个结构：`Diagnosis`（`server/pa/diagnosis.py`）、`Decision`（`server/pa/decision.py`）、
  `Evidence`（`server/quant/evidence.py`）。字段和校验以代码为准，不改字段。
- 证据门槛：`sample_size ≥ 30` 且 `out_of_sample`，才允许支撑 `trade`；只够样本数的最高到 `observe`。
- 硬规则：`action` 为 `trade` 时 `evidence_ids` 不许为空，且引用的证据必须达标，不达标自动降为 `observe`；
  必填字段缺失或证据引用无效算校验失败、自动重试；连续失败降级为纯数据播报。
- 决策树 v0 的 11 个节点（`server/pa/decision_tree.py`）：诊断 6 问答完才进决策段；闸门四道
  （同向、盈亏比 ≥ 2、证据达标、风险额度），任一不过即停；全过后选入场方式
  （回踩未破用限价 / 放量突破用突破单 / 信号强且量能扩张可用市价 / 其余不做并写明原因）。
  每个节点的答案和最终路径全部落盘。
- 目录：`server/` 下 `market / features / quant / pa / rl / agent_api / records`。

### 5.2 程序特征（`server/features/`）

输入是定下来的日 K（`ds.complete_bars` 之后的；复权口径和回测一致）。全部是确定性的计算，
**任何一天的特征只用那天及以前的数据**（测试：把某天以后的数据改掉，那天的特征必须一模一样）。

- 逐根几何：全幅、实体占比、收盘在全幅里的位置、阳 / 阴 / 平、是否内包 / 外包、和前一根的重叠比例、
  相对 20 日均量的量比、是否涨跌停。
- 摆动高低点：左右各 k 根确认（k 取 3；右边没走完 k 根的不算，避免用到未来）。
- 六个问题的答案（阈值取常用值，写进注释；下面是默认）：
  1. 结构：最近两个摆动高点、两个摆动低点都抬高 = 向上，都降低 = 向下，其余 = 震荡。
  2. 区间位置：收盘在最近 20 根高低区间里的比例，≥ 2/3 上部、≤ 1/3 下部、其余中部。
  3. 最近一根：实体占比过半**且**收在极端三分之一 = 强；占其一 = 中；都不占 = 弱。附一个形态名。
  4. 量能：量比 ≥ 1.5 放大、≤ 0.7 萎缩、其余持平。
  5. 关键位：前高前低（最近几个摆动点）、整数关口（按价位量级取步长）、均线（20 / 60 / 120 / 250），
     每个带距离（百分比、几个 ATR）；最近的一个距离 < 1 个 ATR(14) 算"靠近"。
  6. 波动：近 5 根平均真实波幅 ÷ 近 20 根，≥ 1.2 扩张、≤ 0.8 收缩。
- 周期位置（`impulse / pullback / consolidation / reversal_watch`）按上面几项的组合定，判定顺序写清。
- 风险事件：今天的日 K 还没定下来、最近有除权、涨跌停、停牌留下的缺口、上市不满 N 天等。
- 置信度：一个 0~1 的数，按几项答案是否互相印证算，算法写清。

### 5.3 两阶段流程（`server/pa/pipeline.py`）

1. 特征 → `Diagnosis`（程序模式下由程序填；AI 模式下由模型填、程序校验，见 5.4）。
2. 拟定方向：结构向上 → 做多；向下、震荡 → 不出计划（v0 只做多）。
3. 入场方式和三个价位（都取整到最小变动价位）：
   - 回踩未破：结构向上、价格在某个支撑位上方不到 1 个 ATR、最近几根没有收在它下面 → 限价，入场位 = 支撑位附近。
   - 放量突破：收盘越过最近的摆动高点且量能放大 → 突破单，入场位 = 突破位上方一个最小变动。
   - 信号强且量能扩张 → 市价，入场位 = 最近收盘。
   - 止损位：入场位下方最近的支撑再留一点余量（余量按 ATR 的比例，写清）。
   - 止盈位：入场位上方最近的阻力；上方没有阻力（创新高）时按前一段的幅度量出去（等幅）。
4. 闸门：同向；盈亏比 =（止盈 − 入场）/（入场 − 止损）≥ 2；证据达标（5.6）；
   仓位 = min(100%, 单笔风险额度 ÷ 止损距离%)，默认单笔风险 1%，用户可改。
5. `evaluate_decision_tree` 给出路径；`Decision` 过 `validate_decision`。
6. 结果的第一条提示写明截至哪天收盘（和回测、信号的做法一样）。

### 5.4 校验和 AI 模式（`server/pa/coherence.py`、`pipeline.py`）

- **一致性检查**（两种模式都跑，结果随接口返回）：
  - 诊断对特征：区间位置、量能、波动、最近一根的强弱这四项是算出来的，必须和程序一致；
    关键位的价格必须出自程序算出的那张表；`as_of` 必须是最后一根定下来的日 K。
  - 决策对诊断：方向和结构同向；做多时 止损 < 入场 < 止盈；盈亏比和三个价位对得上；
    入场方式和 5.3 的条件对得上；仓位不超过额度；`trade` 时证据引用存在且达标；价位离现价不离谱。
- **AI 模式**（用户在设置页接了模型才有；走 `brain/direct.py` + `wire.py` 那条路，密钥规矩不变）：
  - 第一阶段：把最近 60 根日 K 的表、程序特征、六个问题交给模型，要它只回 `Diagnosis` 的 JSON
    （趋势、周期位置、形态名、风险事件、置信度是它的判断，其余必须照程序给的填）。
  - 过不了结构校验或一致性检查：把具体哪条不对告诉它，重试，最多 2 次。
  - 诊断里的闸门（结构）不允许交易时不进第二阶段。
  - 第二阶段：给它诊断、关键位表、证据表、闸门规则，要它只回 `Decision` 的 JSON。
    **闸门由程序重算把关，模型说了不算**：盈亏比、证据、仓位不过的，程序把 `action` 降下来并写明原因。
  - 重试用尽：降级成程序模式的结果，`mode` 标 `ai_degraded`，写明原因。
  - 提示词自己写，放 `server/pa/prompts.py`；用量（token）随记录落盘。
  - 测试只用 `tests/fake_llm.py` / `tests/fake_anthropic.py`，不连真实模型。

### 5.5 记录、和上一次对照、经验库

- 每次分析存一条（`store.py` 新表 `pa_runs`，上限 500 条，按"股票 + 数据日期 + 请求摘要"去重，
  做法照 `screen_runs`）：输入摘要、特征、诊断、路径、决策、证据、一致性检查、模式、模型用量。
- **事后跟踪**（照选股记录那套：先看除权标注，有除权才取复权价修正）：计划后来有没有触发入场、
  先到止损还是先到止盈、还是过期（N 根内没触发 / M 根内没结果）；同一根里止损和止盈都碰到的算止损。
- **和上一次对照**：同一只股票上一条记录的计划现在怎样；这次和上次的关系（相同 / 变了 / 反了）；
  短时间内方向反过来而结构没变的，加一条提示。
- **经验库**：有了结果的记录按周期位置分桶，统计成功 / 失败 / 过期各多少，列最近的案例；
  AI 模式下把同一个桶里最近几条案例的摘要放进提示词。

### 5.6 证据

- 三个自有策略在这只股票真实行情上的统计（`build_core_strategy_evidences`，已有；
  给它接上真实日 K，别再用人造行情出样例）。
- **形态统计**（`pattern_stat`，新）：在这只股票的历史上，逐日按 5.2、5.3 同样的规则找"会出计划"的日子
  （不看证据闸门），按 5.5 事后跟踪同样的规则算结果；样本外 = 时间上最后 30%。**不许用到未来**
  （同样的截断测试）。
- 对照（不放进 `Evidence` 结构，放在旁边的 `context` 里）：同一段时间里"每天都进、持有同样天数"的平均收益，
  以及买入持有。
- 门槛：规格的两条之外，leader 加了一条"平均收益不低于上面的对照"（`EvidenceThreshold` 里做成开关，
  默认开）。理由：只看样本数会让随机水平的规则也"达标"。用户可以关。
- **形态统计按哪些笔算**（leader 2026-12-08 定，terminal-server 交第一部分时问的）：证据上的五个数
  （笔数、胜率、平均每笔、年化、最大回撤）都按**不重叠的**算——一个人照规则做、一笔没结束不开下一笔时
  实际会做的那些；门槛的 30 笔也就按它算，`EvidenceThreshold` 不用改。逐日的数（每个会出计划的日子各算一笔）
  挪到 `detail.daily`，照样给。理由：
  - 相邻几天的样本常是同一段行情、甚至同一根成交，不是独立的。真实行情上的数：腾讯做空、极度激进档，
    样本外逐日 85 笔，不重叠只有 21 笔。拿 85 去过"30 笔"的门槛是虚的。
  - 同一条证据里的几个数要说的是同一批交易。第一部分交上来时笔数、胜率、平均每笔按逐日，年化、回撤按不重叠，混着。
  - 交易者方程里用的胜率跟着改成不重叠的那个。
- **股票池的形态统计**（`symbol_scope` 用 `sector` / `market`，P0 规格里本来就有这两个值）：只看一只股票，
  样本外两年多，挑剔一点的形态到不了 30 笔（茅台保守档 5 笔、腾讯保守档 4 笔），闸门三等于永远不过。
  所以同样的规则在这只股票所在的股票池里逐只统计（每只各自不重叠）、合成一条证据：
  - 数据只从研究模块的本地数据仓读（`server/research/warehouse.py`，用户在研究页下载过那个池才有）。
    **分析的时候不为它联网**：A 股复权接口取密了会 501。没有数据就只给单只的，并说清"下载哪个池以后才有"。
  - 在后台算、按"池 + 数据版本 + 周期 + 倾向 + 方向"存下来，分析时只读存好的，不让分析等它。
  - 样本外所有股票按同一个日历日期切；对照是同一个池、同一段时间里"每天都进、持有同样天数"的平均。
  - 不许用到未来，同样要有截断测试。
  - 两条局限要写在证据说明里：池子是今天的名单（退市、被调出的不在里面，幸存者偏差）；
    同一天不同股票的样本会一起涨跌，独立性比笔数显示的弱（另给"有样本的不同周数"）。
- **闸门三看哪条**：单只的和股票池的形态统计都摆出来。够样本（≥ 30）的证据都不能低于对照，
  而且至少有一条达标，才算过；决策里引用实际依据的那条。样本不够的那条不参与判定，但数字照样给人看。
- 证据的计算时间用真实时间；数据来源写清（哪只股票、哪段日期、多少根）。

### 5.7 接口

都在 `server/app.py`，鉴权和现有 `/api` 一样。`features` 加 `"pa"`、`"tools"`。

```
GET  /api/pa/meta
  → { tree: [{node_id, order, stage, question}], labels: {…枚举的中文名}, fields: {…字段解释},
      limits: [str], disclaimer: str, risk_pct: {default, min, max}, ai_available: bool }

POST /api/pa/analyze   { symbol, risk_pct?, mode?: "program"|"ai" }
  → { record_id, symbol, name, market, timeframe: "1d", as_of, mode: "program"|"ai"|"ai_degraded",
      notes: [str],                                   # 第一条：截至哪天收盘
      diagnosis: {…Diagnosis},
      answers: {q1_trend_structure: …, …},            # 六个问题的答案
      levels: [{price, kind, label, role: "support"|"resistance", distance_pct, distance_atr}],
      tree: { nodes: [{node_id, order, stage, question, answer, answer_text, passed, note}],
              stopped_at, final_action, final_order_type, reason },
      decision: {…Decision},
      plan: null | { direction, order_type, entry, stop_loss, take_profit, rr_ratio,
                     position_size_pct, risk_pct, basis: {entry, stop_loss, take_profit, position} },
      evidence: [{…Evidence, qualified: bool, fail_reason: str|null, label: str,
                  context: {baseline_avg_return_pct, buy_hold_pct, holding_days} | null}],
      checks: [{id, ok, message}],
      previous: null | { record_id, as_of, relation, plan_status, note },
      usage: null | {input_tokens, output_tokens, model} }

GET    /api/pa/runs?symbol=&limit=      → { runs: [{id, symbol, name, as_of, created_at, mode, action,
                                                    order_type, trend, cycle_position, outcome}] }
GET    /api/pa/runs/{id}                → 和 analyze 的返回一样（存下来的那份）
GET    /api/pa/runs/{id}/track          → { status, bars_since, entry_date, exit: {kind, date, price}|null,
                                            r_multiple, notes: [str] }
DELETE /api/pa/runs/{id}
GET    /api/pa/experience               → { buckets: [{cycle_position, label, success, failure, expired,
                                                       pending}], cases: [{…runs 的一行 + outcome}] }
GET    /api/evidence?symbol=            → { as_of, evidence: […同上], notes: [str] }

GET  /api/tools                         → { limit_chars: 20000, tools: [{name, title, description,
                                            effects: ["read"|"write"|"delete"], input_schema}] }
GET  /api/calls?limit=                  → { calls: [{id, at, origin: "assistant"|"external", client,
                                                     tool, effects, ok, summary, ms}] }
POST /mcp                               JSON-RPC 2.0：initialize、ping、tools/list、tools/call
```

### 5.8 工具目录、MCP、调用记录（`server/agent_api/`、`server/records/`）

照 Talyx 的做法（出处记进 `docs/REUSE_LOG.md`）：

- 一份工具目录，助手和外部 AI 用的是同一份：现有的助手工具（行情、K 线、新闻、选股、信号、回测…）
  加上新的 `analyze_price_action`、`get_evidence`。每个工具带副作用标签；这一轮对外只开放**只读**的。
- 给 AI 的每个回答最多 20,000 字符的紧凑 JSON，超了就报错让调用方翻页或缩小范围，不悄悄截断。
- 助手和外部 AI 的调用都记一条（开始、结束、来源、工具、结果摘要），留 30 天。
- MCP：`POST /mcp`，只实现上面四个方法（不依赖新的包）。只监听本机时不设口令；服务设了口令
  （`STOCKAGENT_PASSWORD`）时要求 `Authorization: Bearer <口令>`，不把口令放进网址。校验 `Origin` / `Host`，
  别让网页跨站调用。设置页里给出地址和 `claude mcp add --transport http kanpan <地址>` 这行命令。
- 助手那边：新工具加进 `stockagent/tools.py`，改完跑 `python -m stockagent.brain.setup export` 和 `… setup check`。

### 5.9 测试

- 不访问真实行情和真实模型（`tests/conftest.py` 的断网保护）。
- 不变量：特征和形态统计不用未来数据；闸门由程序把关（模型回 `trade` 而盈亏比不够时必须被降级）；
  密钥只去它该去的地方（AI 模式新加的请求也要过那组测试）；新文字过措辞检查；
  `pa_runs` 的上限和去重；MCP 的鉴权和 Origin 校验；回答超长时报错。
- `./run.sh test` 全过；再照 `packaging/ios/requirements-compat.txt` 的旧依赖跑一遍
  （服务端别用 pydantic 2 独有的接口，用 `server/app.py` 里的 `dump` / `field_names` / `list_field`）。

## 6. 分工

两个会话在同一个工作目录、同一个分支上干活，**文件不重叠**；leader 管文档和收尾。

| 谁 | 文件 |
|---|---|
| 界面会话 | `stockagent/web/**`（除了 `third_party/`）、`docs/terminal-ui-notes.md`、`docs/progress-report-2026-12-08/` 里的截图 |
| 后端会话 | `stockagent/server/**`、`stockagent/store.py`、`stockagent/tools.py`、`stockagent/brain/**`、`tests/**`、`docs/terminal-server-notes.md` |
| leader | `README.md`、`CLAUDE.md`、`docs/terminal-plan.md`、`docs/REUSE_LOG.md`、其余 `docs/` |

规矩：

- 提交只 `git add` 自己的文件，不用 `git add -A`；提交说明写清做了什么；不推送，不切分支，不动 `git stash`。
- 另一个会话的文件不改、不还原、不整理。跑测试时碰到对方正在改的文件引起的失败，记下来，别去修。
- 界面先按 5.7 的约定写，接口还没好时用一份照约定造的假数据；后端按约定实现，要改约定先告诉 leader。
- 命令里不写带变量的 `rm -rf`；要干净目录用 `mktemp -d`。
- 不读 `data/ai_api.json`，不读、不打印环境里继承来的 `ANTHROPIC_*`。
- 联网核对时别密集取 A 股的复权日 K（会被限流成 HTTP 501）。

## 7. 还没排进来的

把新模块搬到 iPhone（Swift 后端）。这一轮新模块只在 Python 后端有，页面按 `features` 决定显不显示。

## 8. 2026-12-08 追加：Talyx 其余的功能、交易倾向、预测，都在这一轮做

用户看了前面的分期以后说：Talyx 的功能全部放在这一轮（开发工具可以不做），PA Agent 的交易倾向和预测下一根 K 线也要做。
所以第 2 节表里原来写"第二期 / 不做"的都改成了做。这一节是追加部分的说明和分工；前面各节没改的仍然有效。

### 8.1 模块注册表（已经有了，提交 `eb5f724`）

- 后端：`stockagent/server/registry.py`。每个模块在自己的包里放 `api.py`，里面的 `register(deps)` 挂路由；
  怎么写、能返回什么、模块之间怎么打招呼（`deps.events`、`deps.scheduler`，取对方的数用 `deps.registry.read`
  调它登记的只读工具，12-09 加），都在那个文件开头。
  `server/app.py` 已经在兜底路由之前调用它，**新模块不用改 `app.py`**。`GET /api/modules` 给出每个模块起没起来、为什么没起来。
- 模块 id 和包：`pa`、`agent_api`（后端会话）、`market`（tx-market）、`chart`（tx-chart）、`research`（tx-quant）、
  `agent`（tx-agent）、`workspace`（界面会话要存工作区、设置的话用它）。
- 每个模块自己的数据存在 `settings.data_dir` 下自己的文件里（`<id>.db` 或 json），不改 `stockagent/store.py`。
- 前端：界面会话先交一份"怎么加一个模块页"的约定（`stockagent/web/js/registry.js` + `docs/terminal-ui-notes.md` 里的说明：
  怎么登记一页、怎么按需加载脚本和样式、令牌和通用组件怎么用、怎么往命令面板里加操作、怎么带着上下文打开右侧助手、
  模块起不来时入口上怎么标）。功能会话先写后端，等这份约定提交了再写自己的页面，只在自己的目录里写，在 `registry.js` 里加一行。

### 8.2 交易倾向（四档）

功能说明是 leader 读了 PA Agent 的 `ai/decision_stance.py` 以后用自己的话写的；写代码的会话不打开那个仓库。

- 四档：`conservative` 保守（默认）、`balanced` 均衡、`aggressive` 激进、`extreme` 极度激进。认不出的值按保守算。
  随分析请求传（`POST /api/pa/analyze` 加 `stance`），记进记录，结果里带 `stance: {id, label, effects: [这一档改了哪几条门槛]}`。
- 它**只调边缘情况怎么取舍**：
  - 认哪些入场形态。保守只认确认过的（比如回踩不破 + 强收盘、放量突破且收在高位）；均衡在背景和周期位置明确时也认次一档的；
    激进认更早、还没确认的；极度激进只要规则能算出入场、止损、止盈三个价就认。
  - 诊断把握度的下限，一档比一档低。
  - "交易者方程"的余量：胜率 × 盈利 对 (1 − 胜率) × 亏损。胜率用证据里自己量出来的数（程序模式不用模型估的）。
    保守要有明显余量，激进和极度激进只要不亏。
- **四档都一样的硬规则**：证据过不了门槛（样本、样本外、不低于对照）就不成立；超出用户设的单笔风险额度就不成立；
  盈亏比不到 1.0 不成立；止损、止盈必须有；一致性检查必须过；和上一次的计划要连得上（不来回翻）。
- 极度激进这一档：硬规则不过时，结论仍然是"观察 / 不做"，但照样给出一份带三个价的草案，标明卡在哪一条。别的档不给草案。
- AI 模式：倾向变成第二阶段提示词里的一段说明（自己写，不抄），硬规则仍然由程序复核，模型说了不算。
- 题目文字、每档的解释、改了哪些门槛，都放在 `/api/pa/meta`（`stances`），网页不另写。

### 8.3 预测下一根 K 线、下一段行情

功能说明同样是 leader 读了 PA Agent 的 `gui/prediction_format.py` 和决策结构里那两个字段以后写的。

- 结果里加两块：
  ```
  next_bar:   { unpredictable: bool, direction: "up"|"down"|"flat"|null, probabilities: {up, down, flat}|null（百分数，加起来 100）,
                reasoning: str, basis: {samples, base_rate: {up, down, flat}, conditions: [str], method: "history"|"ai"} }
  next_phase: { unpredictable, phase: <周期位置>|null, probabilities: {<周期位置>: 百分数}|null, reasoning, basis }
  ```
  `unpredictable` 为真时方向和概率都是 null，界面写"看不出来"。方向 = 概率最大的那个。
- 程序模式怎么算：在这只股票自己的历史里找"当时的状态和今天一样"的那些天（周期位置、趋势结构、最后一根的强弱、量能分档，
  取哪几样自己定并写明），数它们下一根是阳线、阴线还是平（实体很小算平，界限写明）。只用当天以前的数据。
  样本不到 30，或者条件概率和无条件的基准比不出差别（把判断办法写明，比如区间包含基准），就是"看不出来"。
- AI 模式：模型给同样的结构，程序校验（加起来 100、方向和最大概率一致、"看不出来"时为空）；程序算的基准和样本数一起交给模型。
- **命中率跟着记**：下一根日 K 定下来以后（`ds.complete_bars` 的口径），对照当时的预测，记是否命中；
  汇总给出命中率、Brier 分数，和"永远猜基准里最多的那个"的对照放在一起。接口 `GET /api/pa/predictions/stats?symbol=`。
  下一次分析时把上一次的预测和实际结果带上（结果里的 `previous.prediction`）。
- 界面上这块要让人同时看到：概率、样本数、历史命中率和对照、"这是按历史数出来的频率，不是买卖依据"。
  措辞守第 3 节：不出现"推荐 / 建议买入 / 目标价 / 必涨"。

### 8.4 做空、多周期

- 做空方向的计划只给港股、美股；A 股不出。证据里的形态统计（`pattern_stat`）要能按方向算。回测引擎仍然只做多，做空的证据只有形态统计。
- 分析周期：日、周、月（现有数据接口就有）。分钟 K 线等 tx-market / tx-chart 把数据层接上以后再加，接口留 `timeframe`。

### 8.5 分工（六个会话，同一个工作目录、同一个分支，文件不重叠）

| 会话 | 做什么 | 文件 |
|---|---|---|
| 界面会话 terminal-ui | 外壳、令牌、现有各页换装、价格行为页、命令面板、前端模块约定、面板停靠、工作区、模块页、设置分层 | `stockagent/web/**` 里除各功能模块目录以外的全部；`stockagent/server/workspace/**`；`tests/test_workspace*.py`；`docs/terminal-ui-notes.md` |
| 后端会话 terminal-server | 价格行为（含 8.2~8.4）、证据、工具目录、MCP、调用记录；12-09 起加上研究模块的页面（见表下的说明） | `stockagent/web/js/quant/**`、`web/css/quant.css`（12-09 起）、`stockagent/server/{pa,features,quant,records,agent_api,rl}/**`、`server/app.py`、`stockagent/store.py`、`stockagent/tools.py`、`stockagent/brain/{prompts,setup}.py`、`tests/` 里自己的文件和 `conftest.py`、`docs/terminal-server-notes.md` |
| tx-market | 行情总览（A / 港 / 美 / 全球）、涨跌家数、板块热力图、涨跌榜、事件日历、多个自选列表和分组、选股公式、数据源页、加密货币、分钟 K 线 | `stockagent/server/market/**`、`stockagent/data/**`、`stockagent/markets.py`、`stockagent/screen.py`、`stockagent/web/js/market2/**`、`web/css/market2.css`、`tests/test_market2_*.py`、`docs/tx-market-notes.md` |
| tx-chart | 新的图表模块：图表类型、指标库、公式写指标、画线、警报（后端判断 + 记录）、回放、多图联动、对比、截图和导出、撤销、模板、标记、盘口 | `stockagent/server/chart/**`、`stockagent/web/js/chart/**`、`web/css/chart.css`、`tests/test_chart_*.py`、`docs/tx-chart-notes.md` |
| tx-quant | 本地数据仓、因子（IC、分层、换手）、模型（滚动训练）、资产配置、组合回测和报告、参数扫描热力图、滚动验证、稳健性检查、留出期登记、成果库 | `stockagent/server/research/**`、`tests/test_research_*.py`、`docs/tx-quant-notes.md`（页面 12-09 起归后端会话） |
| tx-agent | 权限档和批准卡片、计划模式、撤销 / 从这里改 / 分叉、附件、用量账本和月度上限、Bot 和定时 / 事件触发 / 群组、个性化、记忆、知识库、联网搜索、通知渠道 | `stockagent/server/agent/**`、`stockagent/chat.py`、`stockagent/brain/{direct,wire,managed}.py`、`stockagent/aiprofile.py`、`stockagent/web/js/agent/**`、`web/css/agent.css`、`tests/test_agent_*.py`、`docs/tx-agent-notes.md` |
| leader | 注册表、安装包、文档、核对、联调 | `stockagent/server/registry.py`、`tests/test_registry.py`、`packaging/**`、`stockagent/desktop.py`、`.gitignore`、`README.md`、`CLAUDE.md`、`docs/terminal-plan.md`、`docs/REUSE_LOG.md` |

**12-09 早上改的一处分工**：研究模块的页面（`stockagent/web/js/quant/**`、`web/css/quant.css`）改由后端会话做。原因：tx-quant 的后端
（数据仓、因子、模型、Python 因子和策略、Colab 导出导回）一夜做下来，页面一行还没写；后端会话自己那一块已经收尾，手上空着。
接口以 tx-quant 的 `docs/tx-quant-notes.md` 为准，页面要什么接口没有的，发消息给 tx-quant 加，不自己改 `server/research/`。
运行环境（会话 tx-runtime，8.7 加的第七个会话）的文件是 `stockagent/server/runtime/**`、`stockagent/web/js/runtime/**`、`web/css/runtime.css`、
`tests/test_runtime_*.py`、`docs/tx-runtime-notes.md`；`packaging/desktop/launch.py` 里认工作进程参数的那几行是它提出、leader 改的。

**12-09 06:40 再改的几处**：界面会话 05:49、行情会话 05:35 各卡在一个只有用户能点的确认框上（命令里 `cd …` 之后接了 `rm -f`），
leader 停不了、也不能替用户点，要等用户醒来。卡住期间：

- 「工具和调用记录」页（5.8 给人看的那一页）改由后端会话做，排在研究页面之后；装模块的页面 tx-runtime 放在自己的 `web/js/runtime/**` 里；
  tx-agent 的页面照旧在 `web/js/agent/**`。各会话在 `stockagent/web/js/registry.js` 的 MODULES 里加、改**自己那一行**不用先问界面会话，
  提交只带这一个文件。界面会话没提交的文件（`app.css`、`index.html`、`main.js`、`views/` 下几个、`web/js/workspace/`）别人不碰。
- 行情模块的只读工具 `market_orderflow_bars`（8.7「警报的条件」要的）由 leader 代加，行情会话回来后接着做可登记的数据源。
- 规矩加一条：**命令里别在 `cd …` 后面接 `rm`**（删 scratchpad 里的东西也算）。要干净目录用 `mktemp -d` 新建，要重写的文件直接覆盖或换个名字。

**12-09 07:30 研究模块后端收尾时定的三处**（tx-quant 问的，leader 定，用户可以改）：

- `rl_pool` 这一轮不导出到 Colab。它是离线研究工具，网页和助手不调用；它在美股、日本股票上的检验事先定了最多看 3 次、还剩 2 次，
  导出再导回等于替用户用掉一次。以后要导也只导 A 股上的 `dev`，`check` 不导。
- 强化学习页的单次实验仍在本机跑，不加「放到 Colab 上跑」：它是表格 Q-learning，几秒钟的事，不属于 8.9 说的「要跑一阵的」；
  调参搜索（`rl_tune`）、模型训练、深度学习照 8.9 放 Colab。
  （12-09 08:50 更正：这里原来还写了一条理由"那一页也没有运行记录可以接导回的结果"，不对——强化学习的结果本来就存成记录，
  列在回测页「记录」里，研究会话在 60a7d52 更正了。决定现在只靠"几秒钟的事"这一条；要加的话做法在 `docs/tx-quant-notes.md` 5.2。）
- 外部 AI（MCP）调研究模块的计算工具，照样记成一次运行，不改成不记：留出期「每看一次都记」不能因为是谁调的就漏掉。
  以后可以在运行记录上标出是谁调的（页面、助手、外部 AI），要改 `tools.module_tool` 把调用方传进来，这一轮没做。

**12-09 09:00 运行环境收尾时定的三处**（tx-runtime 问的，leader 定，用户可以改）：

- 用户从文件装的模块，外壳里的入口由界面会话加（`main.js`、`registry.js` 归它）：至少进 ⌘K 搜索和加面板的菜单，点了去
  `#/runtime/m/<id>`；放在哪照 Talyx 放用户模块的做法。图标只认 `ui.js` 图标表里已有的名字，认不出的用默认图标；
  清单里的名字、说明一律当文字，不当 HTML。运行环境关着或模块停用时不显示。接口见 `docs/tx-runtime-notes.md` 第 7 节。
- `Scheduler`、`EventBus`（`server/registry.py`）这一轮不加"取消登记"：模块停用后它登记的定时和事件处理还挂着，由运行环境包的
  那层守卫拦下、不再调用。反复重新加载会留下空壳，每个只多一次判断；以后要清干净，在这两个类上加取消登记、由运行环境在停用时调。
- 运行环境在 `MODULES` 里要一直排最后（启动时装回用户模块那一刻，自带模块的接口都得已经挂上，查重才查得全）：
  `tests/test_registry.py` 钉住了，往 `MODULES` 里加模块时加在它前面。

第 6 节的规矩全部照旧，再加几条：

- 要动别人名下的文件（比如现有的 `web/js/views/chat.js` 归界面会话，`tests/` 里已有的测试归后端会话），先发消息给文件的主人，说清要改哪几行，由对方改或者对方同意后再改。
- 提交用 `git commit -- <自己的路径>`，不带别人的文件。每做完一小块就提交，别攒；用量是几个会话共用的，随时可能被打断。
- 跑测试：平时跑自己的测试文件；提交前跑一遍 `./run.sh test`，失败的要是别人正在写的文件，记进自己的 notes，别去修。
- 不加新的第三方依赖（Python 包、前端库）。确实绕不过去，先发消息给 leader 说明要哪个、为什么。
- 可以读 TalyxTerminal 的源码学它怎么做（`gh api repos/TalyxTerminal/TalyxTerminal/contents/<路径> -H "Accept: application/vnd.github.raw"`，
  不克隆、不下载压缩包）。读了什么、用了什么，写进自己的 notes 的"参考了 Talyx 的什么"一节，leader 汇总进 `docs/REUSE_LOG.md`。
  它是 Apache-2.0：数值和做法可以取；整段搬代码的话在文件开头注明出处和许可证。**PA_Agent 的仓库、`/tmp/pa_*`、主目录里没提交的文件，都不打开。**
- 起服务验证：各用各的端口和临时数据目录（`STOCKAGENT_DATA_DIR=$(mktemp -d)`），界面 8010、后端 8020、tx-market 8030、tx-chart 8040、
  tx-quant 8050、tx-agent 8060。8000 和 37415 是用户的，别碰。
- 定时任务、警报这类在后台取行情的，间隔别太密，A 股复权日 K 尤其（CLAUDE.md 数据源那一条）。测试一律不联网。

### 8.6 实盘下单：Talyx 自己没有

leader 12-08 傍晚向用户汇报时，把"实盘下单、连券商、MT5"列在"没照 Talyx 那样做的"里，这句话是错的——当时没有核对。
之后读了它的 `README.md`、`docs/user-guide.zh-CN.md`、`modules/chart/README.md`、`modules/market/README.md`、`modules/market/docs/mt5.md`：

- 用户手册量化一节的原话："它只做研究：这个版本的 TALYX 不会下真实订单。"`README.md` 的 Roadmap 写的是
  "Trade (trading and live execution) · a Community module marketplace"，也就是还没做。图表模块的 README 把
  "chart trading"列在"Not included"里。
- MT5、Interactive Brokers (IB Gateway)、Futu (OpenD) 在它那里都只是**数据源**（K 线、报价、合约规格），不下单。

所以"照 Talyx 做"在这一项上就是不下真实订单，这个项目"没有任何交易能力"这条不变。
**用户 2026-12-08 晚看了这段更正以后定了：不做，和 Talyx 一样。**

### 8.7 2026-12-08 晚追加：都照 Talyx 的做

用户看了上一版的"没照 Talyx 做的"以后说：都照 Talyx 的做，包括足迹图、热力图这些。下面是它确实有、原来没排进来的，
现在都做。各会话读它对应的源码和 README 学怎么做（Apache-2.0）。

**订单流（tx-chart 画，tx-market 给数据）**——依据 `modules/chart/README.md`、`modules/chart/backend/orderflow.py`、
`orderflow_alerts.py`、`modules/chart/frontend/engine/orderFlowPrimitives.ts`、`modules/market/README.md`：

- 成交量足迹图是一种图表类型：每根 K 线里按价位分格，模式有 买 × 卖 / Delta / 成交量分布 / Delta 分布，可以合并价位步长，
  标出 POC 和连续失衡。A 股显示成"内盘 × 外盘"；港股没有逐笔，不出这个选项；缩得太小、或者换到没有逐笔数据的品种和周期，自动退回普通蜡烛。
- 订单流指标：CVD、Delta（没有逐笔买卖量的历史段，用更小周期的 K 线推算，并标明是推算的）、流动性热力图
  （要有录下来的盘口；Talyx 对 A 股和港股不出这一项，这里一样；没有数据时留空并说明）。
- 实时盘口梯（DOM）：画在价格轴里。A 股是五档，加密货币取交易所给的深度。
- 警报的条件可以用 CVD、Delta、足迹图连续失衡。
  警报在后台算，拿不到页面带来的数，真实分笔这样取（leader 12-09 凌晨定，回答 tx-chart 的问题）：行情模块把按 K 线
  聚合的订单流登记成只读工具 `market_orderflow_bars`（参数和返回同 `GET /api/market/orderflow/bars`），图表后端用
  `deps.registry.read` 调，不 import 行情模块。录到了的段用真实分笔；没录到的，Delta / CVD 用更小周期推算、警报上
  标明是推算的，足迹图连续失衡不算、写明"没有录到这只的分笔"，不当成"没触发"。图上画的和警报算的要是同一份数。
  录制要用户自己点，建警报时不替用户开始录。
- 数据（tx-market）：A 股的逐笔成交（公开的分笔接口）和加密货币的成交，实时录到本机；加密货币的盘口快照每分钟录一次
  （A 股不录盘口快照，和 Talyx 一样）；给图表一个按 K 线聚合好的接口（每根的主买量、主卖量、Delta、按价位的分布）。
  录制是用户点了才开始的，看得到在录哪些、占多少空间，能停。

**数据源（tx-market）**——依据用户手册"数据源"一节和 `modules/market/README.md`：

- 数据源做成可以登记的（每个源声明自己给哪些市场、哪些数据、要不要密钥），数据源页能启用 / 停用、填密钥和设置、测试、看状态。
- 不要密钥的先做、能验证的都验证：现有的腾讯、新浪、东方财富、财联社之外，加 Yahoo Finance（美股港股、指数、外汇、商品）、
  加密货币交易所的公开接口、贵金属现货（Dukascopy 历史 + Swissquote 实时报价）、CoinGecko 等。
- 要用户自己密钥的（Tushare Pro、Alpaca、Sharadar、Databento）：照官方文档写，**动手前先查文档，不凭记忆写接口**；
  密钥只发往那一家的主机、不跟随跳转、保存后不再显示；测试用本机的模拟服务。没有真实密钥验证过这件事在数据源页和 notes 里如实写。
- 本机程序当数据源：MT5（只有 Windows 上有；用单独的工作进程去连用户自己选的那个终端，不替用户启动或关闭它）、
  IB Gateway、富途 OpenD。**只读数据，不下单。** 这三样要对方的程序和账号才能验证，这台 Mac 上验不了：代码照官方文档写，
  用假的替身测，页面上标明"没有在真实环境里验证过"。它们需要的 Python 包做成可选的（没装时数据源页说明怎么装），不加进必装依赖。

**跑 Python（新会话 tx-runtime 搭底座）**——依据用户手册"自己写指标""笔记本""Agent"几节：

- 一个跑用户 Python 的工作进程（和服务分开的进程，崩了不连累服务；能停、有超时、输出有大小上限）。
- 笔记本：像 JupyterLab 那样的单元格和输出，侧栏有变量和成果库，自动保存，内核状态看得见，能中断、重启；可以装 Python 包
  （装到单独的环境里，不改软件自带的版本）。常用入口 `q.data(...)`、`q.backtest(...)`、`q.library.read(...)` 由 tx-quant 提供。
- 用 Python 写指标（tx-chart 接）、用 Python 写策略和因子（tx-quant 接）。公式语言保留。
- Agent 可以跑代码、写文件（tx-agent 接），按权限档决定要不要先问：只读档在更改、删除、运行代码、向外发送前都问。
- Talyx 的原话是"没有沙箱""只安装你信任的模块"，这里同样如实写在页面上。另外比它多守三条（它只是本机桌面应用，这个项目还能开口令让别的设备访问）：
  跑代码和装模块的接口默认只认本机发来的请求；这些接口要核对请求来源（Origin）并带一次性的口令，防别的网页偷偷调用；
  默认关，用户在设置里打开。

**社区页和装模块（界面会话 + tx-runtime）**——依据用户手册"社区"一节：

- "发现"和"已安装"两页。已安装：每个模块的页面、给 AI 的操作、状态；启用、停用、重新加载、卸载；**从文件安装**（文件夹或 ZIP）。
  被别的模块依赖的不能停用。起不来的模块在这里和顶栏标出来，带原因和重试。在线分享模块不提供（Talyx 也没有）。
- 模块的格式（清单、后端的 `api.py`、前端的页面）由 tx-runtime 定，写进 `docs/tx-runtime-notes.md`；装卸用
  `deps.registry.add / remove`（`stockagent/server/registry.py`）。

**量化（tx-quant）**：策略、因子、模型除了公式和预设，也可以是 Python 代码（经 tx-runtime 的工作进程跑）；每次运行冻结代码、参数、数据；
"在笔记本中打开"。Talyx 用 NautilusTrader、Qlib、PyneCore，这里不引这三个库（体积和打包都受不了），照功能用自己的引擎做，
这一点在 notes 和 README 里写明。

分工表（8.5）加一行：

| 会话 | 做什么 | 文件 |
|---|---|---|
| tx-runtime | 跑 Python 的工作进程、笔记本、装包、从文件装模块 | `stockagent/server/runtime/**`、`stockagent/web/js/runtime/**`、`web/css/runtime.css`、`tests/test_runtime_*.py`、`docs/tx-runtime-notes.md` |

端口：tx-runtime 用 8070。

### 8.8 仍然没照 Talyx 做的

- NautilusTrader、Qlib、PyneCore 这三个库没有引（见上）。Talyx 的 Pine 语义指标脚本因此不能直接拿来用。
- 深度学习环境（PyTorch）、量化第一次运行时下载约 1.1 GB 的 Python 环境：不在本机装，训练默认放到 Google Colab 上跑（8.9），那里自带 PyTorch 和显卡。
- 要真实密钥或对方程序才能验证的数据源，只对模拟服务验证过。
- 开发工具模块（用户说可以不做）。

### 8.9 训练默认放到 Google Colab 上跑

用户 2026-12-08 晚定的："如果需要训练的话默认放到 google 的 colab 上跑"。下面的做法是 leader 的理解，已经向用户说明：

- **哪些算训练**：量化模块的模型训练（含滚动训练、深度学习模板）、强化学习的调参搜索（`rl_tune`、`rl_pool` 这类要跑几十分钟的）。
  这些任务"在哪儿跑"默认是 Colab，旁边可以改成本机。网页里强化学习页那种几秒钟的小实验仍在本机跑，旁边加"放到 Colab 上跑"。
- **怎么放上去**：普通的 Colab 没有公开的接口让别的程序替用户启动运行，所以是"导出 → 用户在 Colab 里打开运行 → 把结果导回来"：
  1. 导出一个自带一切的 `.ipynb`：训练代码（把用到的源码打进笔记本，不依赖仓库推没推送）、参数、数据（小的直接打进去，
     大的给一个数据文件，笔记本里有一格让用户上传）、最后一格把结果打成一个压缩包并下载。长任务分段存进度，断了重跑能接上。
  2. 页面上写清怎么在 Colab 里打开（动手前查 Colab 的官方说明，不凭记忆写入口和 `google.colab` 的用法）、
     这次会带上去哪些东西（哪些股票的行情、哪段代码；**不带任何密钥**）。
  3. 导回：上传结果压缩包，核对任务号、代码和数据的指纹对得上，再记成一次运行，标明"在 Colab 上跑的"。
- **笔记本**（tx-runtime）：文件用标准的 `.ipynb` 格式，这样任何一个笔记本都能直接拿到 Colab 打开。
- **不变量**：导出的笔记本里不能有任何密钥（AI 接口的、数据源的、通知渠道的），要有测试；"偷看未来"的检查对 Colab 上跑回来的结果照样做；
  结果导回时指纹对不上就拒收并说明。
- **验证**：会话不登录 Google、不往外传东西。办法是在本机另起一个干净的进程，把导出的笔记本一格一格跑一遍
  （`google.colab` 用替身），结果导回后和本机直接跑的数字对得上。**没有在真的 Colab 上跑过**这件事在 notes 和页面上如实写，
  等用户自己跑第一次。
- **开发时**：要长时间训练的（比如重跑 `rl_tune` 的全量搜索），也按这条——出 Colab 笔记本交给用户跑，不在这台 Mac 上跑；
  测试里几秒钟的小训练除外。
- 分工：导出 / 导回的底座和 `.ipynb` 兼容归 tx-runtime（`stockagent/server/runtime/colab.py`）；哪些任务能导、导什么归 tx-quant；
  强化学习页上的按钮归界面会话（等接口有了再加）。

### 8.10 助手的工具：谁来把关（leader 2026-12-08 夜里核对运行环境时定的）

助手（模型）会读到外来的文字——快讯、网页、文件。里面夹着的指令可能诱导它调用工具。所以**会改东西、删东西、跑代码、
往外发的工具，只能经过会先问用户的那条路**。12-08 夜里查到的情况和要守的规矩：

- **副作用标签只有一套**：`stockagent/server/agent_api/catalog.py` 的 `EFFECTS`（read、write、delete、code、external、funds）。
  各模块报工具时照它标；助手模块的权限档（`server/agent/policy.py`）也认这一套，不另列一份。
  凡是会运行用户或模型写的代码的工具（跑 Python、跑笔记本的格子、跑 Python 写的指标 / 策略 / 因子、装包、装模块）都要带 `code`。
  `funds` 留着不用：这个软件不下单，带它的工具一律不执行。
- **没有把关的路只给只读的**：`tools.assistant_tools()` / `tools.find_tool()` / `tools.execute()` 这条路不问用户
  （助手模块没装上或起不来时的 `TurnHooks`、Managed Agents 的 `brain/managed.py`、导出的定义都走它）。
  它只认标签正好是 `["read"]` 的模块工具；别的工具在这条路上既不告诉模型，按名字调也调不到。
  共用的 16 个工具照旧（`update_watchlist` 一直是不问就改，这一点没变）。
- **要把关的工具只有两个入口**：助手模块的 `AgentService.run_tool`（按权限档决定直接做、先问、不许）和 MCP 的批准钩子。
- **跑代码怎么问**：除了"完全"档，每次都问，不能"这次对话都允许"；问的时候把要跑的代码全文给用户看（不是截断的预览）。
  "完全"档的说明里要写明"包括不问就跑代码"。计划模式不跑。
  **自动档也一样先问**（12-09 凌晨补，回答 tx-agent 记录里留的问题）：助手模块头一版照 Talyx 的做法写的——自动档里
  带 `code` 的直接跑，还能点"这次对话都允许"（Talyx 那边是 tx-agent 读的源码，leader 没有自己核对）。这一处不照它：
  这个软件的助手会读快讯、网页、文件，还要接 Bot；默认档里不问就跑，等于外来的一段文字就能在用户的电脑上、
  以用户的身份跑任意代码，没有沙箱。所以带 `code` 的在只读档、自动档都每次问，"这段对话自己建的"那条例外也不适用；
  想要 Talyx 那样不问就跑，用户自己切到"完全"档。运行环境的工具除了原来的标签再加 `code`。
  这是用户睡觉时 leader 定的，用户可以改（改 `policy.py` 里一处）。
- **不在这台电脑上发起的对话**（Bot、别的设备）：运行环境没开"允许别的设备使用"时，带 `code` 的工具不执行，
  也不能从 Bot 那头批准——和运行环境自己的接口"只认本机"是同一条规矩。定时任务在本机跑，没人批准就等到超时、不执行。
- 测试：注册表里所有模块的工具过一遍，核对"没有把关的路上只有只读的"；带 `code` 的工具在只读档、自动档都先问。
- **Python 指标当警报、扫一遍的条件**（12-09 早上图表会话问的，leader 定，用户可以改）：用户自己写的指标、自己在页面上建的警报，
  运行环境开着时可以定时判断——代码是用户的，运行环境是用户打开的，不算助手在跑代码。规矩五条：
  只有页面上建的才行，助手的 `chart_create_alert` 不收带 Python 指标的条件（不然助手建一条警报就能让代码定时跑，绕过了
  "带 `code` 的每次先问"）；运行环境关着时这条警报不判断，状态里写明原因；每次判断有时限，超时算没判断；
  别的设备发起的照运行环境的 `allow_remote` 走；以后要是加了能写、能改 Python 指标的助手工具，那个工具要标 `code`。
- **用户从文件装的模块的工具**（标签是它自己报的，核对不了；12-09 tx-agent 和 leader 定，用户可以改）：助手自己的对话里，
  只读档、自动档先问一次（可以"这次对话都允许"），计划模式不给，Bot 群组的角色和定时任务不用，卡片上写明来源
  （`server/agent/policy.py` 第 8 条，e92b668）。没有把关的那几条路一律不能因为它自称只读就放行：`tools.extra_tools()`
  （原来的对话、Managed Agents）里不能有它们；外部 AI（MCP）调它们要先批准，或者干脆不列。后一半 12-09 09:00 发现还漏着
  （`agent_api/api.py` 的 `provider` 用 `registry.tools()` 全收，`catalog.py` 的 `mcp_access` 对只读的回 `open`），交给后端会话改。
  **12-09 上午改好了**（后端会话，53019ed）：`provider` 只取自带模块的工具，`tools.extra_tools()` / `find_tool()` 里没有装上的模块的；MCP 上选了"列出来、要批准"而不是不列——模块是用户自己装的，外部 AI 用得上它，批准时卡片带来源（`ask_approval` 的请求多了 `source`、`builtin`，`readOnlyHint` 不替它担保）。工具目录照样列着它们（`builtin: false`），助手模块靠它先问。测试：`test_registry` 里原来的 xfail 换成直接断言，`test_agent_api` 核对 MCP 上不批不执行、批了才执行。
- **模块之间取数的 `registry.read` 默认只认自带模块的**（12-09 中午，后端会话在记录里提的，leader 改）：原来它只看标签，装上的
  模块自称只读的工具别的模块也调得到。眼下碰不到——只有图表模块按固定的四个名字取行情模块的数；装模块时工具名要以模块 id
  开头、不能和别的重名——但行情模块没起来时，一个 id 起得巧的模块能顶上那个名字，而图表的只读工具是助手不问就能调的。
  现在 `read` 默认只认自带模块登记的，重名时也先认自带的，装上的模块的报 `ToolUnavailable`。装上的模块之间本来就能互相
  依赖（清单里的 `requires`），它们互相取数时调用的一方写明 `installed=True`；自带模块的代码里不许这样写。装上的模块
  调自带模块的只读工具不受影响。测试在 `tests/test_registry.py`：`test_modules_read_each_other_through_read_only_tools`、
  `test_installed_modules_tools_stay_off_the_unapproved_paths`、`test_builtin_modules_never_ask_for_installed_modules_tools`
  （扫自带模块的源码）。运行环境的测试原来拿 `read` 核对"工具挂上了"，跟着改成写明 `installed=True`。

### 8.11 数据源被限流时怎么办；Yahoo 的请求头（leader 2026-12-09 中午定的，用户可以改）

- **照实显示，不绕**：自己打开的那些数据源（`data/providers/`）被对方回 HTTP 429 时，页面和工具照实说"被限流了，过一阵再试"，
  停在那里——`base.py` 的 `request` 只发一次、不重试。不换请求头轮着试，不加 cookie / crumb 握手，不换主机，不模仿浏览器的
  TLS 指纹：那些是绕开对方的限制，这个软件不做。
- **Yahoo 自己设了一个照实写的请求头**（`yahoo.py` 的 `USER_AGENT`：说自己是取数的客户端，不冒充浏览器，不带这个软件和用户的
  名字）。来历：行情会话 12-09 上午 10 点前后发现 Yahoo 的 429 跟着请求头走——带项目共用的那串 Chrome 浏览器的请求头
  （`data/http.py`）回 429，照实写的同一时间取到了，就只给这一家换了。leader 夜里说过"别用换请求头这类办法绕 429"，那条消息
  中午才送到，行情会话换完以后来问留不留。
- **定了留着**，理由：这是从冒充浏览器改成照实说自己是什么，不是换一副伪装；没有握手、只连登记的那一台主机、不跟随跳转、
  两次请求至少隔 0.5 秒、被拒只发一次就停。要是改回共用的那串，发出去的反而是冒充浏览器的请求头，而且取不到数。
- **界线**：哪天这个请求头也被回 429，就按第一条显示被限流，不再往下试别的办法。测试：`tests/test_market2_providers.py` 的
  `test_request_rules`（429 只发一次、不带 cookie）、`tests/test_market2_board_extras.py`（请求头里没有 Chrome）。
- **leader 12:13~12:15 照页面的用法取了 5 次**（软件自己的代码）：^VIX 的报价，「测一下」（AAPL 5 天日线），AAPL、00700.HK 各
  30 天的日 K，AAPL 3 天的 5 分钟 K 线，都取到了，根数和时刻对得上。A 股代码、汇率、期货和 1 分钟、15 分钟、1 小时 K 线没取过。
- 别的数据源用的还是项目共用的那串浏览器请求头（这一轮以前就是这样），没有动。
