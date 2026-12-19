# 向同方向的项目学什么、这一轮做什么（2026-12-19 起）

用户 2026-12-19 的要求：先找和这个项目方向相同或差不多的竞品，学它们的做法来优化；然后把项目改名（用户一开始说的是 QFin，当天改定为「QPan金融终端」、QPan-Terminal，经过见第 5 节）。这份文档是调研的记录和这一轮的分工，各会话照第 3 节做。

## 1. 看了谁

2026-12-19 在 GitHub 上按关键词搜（financial terminal、stock analysis llm、trading agents llm、股票 AI 分析、A股 量化等），按星数取靠前的，再加上已知的几家。**只读了各项目的 README，没有打开任何一家的源码。** 星数和许可是那天 GitHub 给的。

| 项目 | 星 | 许可 | 它是什么 |
|---|---|---|---|
| TauricResearch/TradingAgents | 12.7 万 | Apache-2.0 | 多个 LLM 角色（基本面、情绪、新闻、技术）各写一份，多空两方辩论，再出交易决定 |
| ZhuLinsen/daily_stock_analysis | 7.8 万 | MIT | 每天定时让 LLM 分析自选股，出「决策仪表盘」和大盘复盘，推到企业微信 / 飞书 / Telegram / Discord / Slack / 邮件；20 种「策略问股」 |
| OpenBB-finance/OpenBB | 7.7 万 | 其他 | 数据平台（给分析师、量化、AI agent 用），界面是另外的 OpenBB Workspace |
| virattt/ai-hedge-fund | 6.5 万 | MIT | 照着知名投资人做的一组 LLM 角色 |
| HKUDS/Vibe-Trading | 4.0 万 | MIT | 对话式的研究、回测、模拟盘、交易日志、组合、期权，能连券商 |
| Fincept-Corporation/FinceptTerminal | 3.5 万 | AGPL-3.0 | C++/Qt 的桌面终端：DCF、组合优化、37 个 AI 角色、100 多个数据连接器、模拟盘、16 家券商、节点编辑器 |
| hsliuping/TradingAgents-CN | 3.3 万 | 混合 | TradingAgents 的中文版：统一的助手入口、自然语言选股、模拟交易、报告 |
| UFund-Me/Qbot | 1.9 万 | MIT | 本地部署的 AI 量化投研平台 |
| myhhub/stock | 1.6 万 | Apache-2.0 | A 股：综合选股、指标、K 线形态识别、筹码分布、选股验证 |
| OpenByteInc/QuantDinger | 1.5 万 | Apache-2.0 | 自托管的「Agentic Trading OS」：AI 研究、Python 指标和策略、回测、模拟和实盘、MCP |
| shy3130/tick-stock-panel | 9100 | MIT | A 股「自建策略 + 监控 + 回测」工作台：看板、连板梯队、板块主线、竞价和盘中异动、模拟盘、⌘K 助手、Open API / MCP |
| ArvinLovegood/go-stock | 8400 | GPL-3.0 | 桌面应用：大盘情绪看板、个股和板块资金流向、龙虎榜和游资席位、筹码分布、神奇九转 / 背离 / VPVR、每日复盘和盘前策略、信号监控、飞书 / 钉钉提醒、本机 REST + MCP |
| wbh604/UZI-Skill | 7800 | MIT | 给 agent 用的技能包（一组投资人视角的规则） |
| Hithink-Tech-Org/Financial-API | 7100 | MIT | 同花顺官方的 A 股数据服务，给 AI agent 和量化用 |
| simonlin1212/TradingAgents-astock | 4200 | Apache-2.0 | TradingAgents 的 A 股版：多了政策、游资追踪（龙虎榜、大单）、解禁监控三个角色，按 T+1、涨跌停算 |
| oficcejo/aiagents-stock | 2200 | 无 | 6 个 AI 分析师讨论出报告；主力选股、龙虎榜、板块轮动、新闻流量监测、持仓定时分析、盯盘 |
| qusong0627/QuantMind | 2100 | AGPL-3.0 | 接了 Qlib、RD-Agent 的量化平台 |
| khscience/OSkhQuant | 1800 | 其他 | A 股回测桌面软件：免费数据、一个 .py 一个策略、报告自动生成、新手四步跑通第一份回测 |
| TalyxTerminal/TalyxTerminal | 354 | Apache-2.0 | 上一轮照着做的那个；路线图上剩「交易」和模块市场 |

商业产品（同花顺问财、东方财富妙想、Wind、TradingView 等）没有逐个去查，这一轮学的都来自上面这些开源项目的 README。

许可上的规矩和上一轮一样：GPL / AGPL 的（go-stock、Fincept、QuantMind）只取功能和思路，不打开源码；这一轮没有从任何一家搬代码、提示词或名单。

## 2. 它们普遍有、我们没有的

核对过我们的代码和 README（2026-12-19，提交 `891c7d3`）。我们已经有的不列：各市场总览、热力图、涨跌分布、事件日历、公式选股、图表警报、订单流、Python 指标、Bot、定时任务、通知（Telegram、飞书、Discord、PushPlus）、知识库、技能、图片附件、MCP。

| 做法 | 谁在做 | 我们 |
|---|---|---|
| A 股的盘面：涨停梯队（连板）、炸板、跌停、龙虎榜和席位、个股和板块的资金流向 | go-stock、tick-stock-panel、TradingAgents-astock、aiagents-stock | 没有 |
| 每日复盘（收盘后一份：大盘、板块、自选股、明天的事），定时推送 | daily_stock_analysis、go-stock、tick-stock-panel | 定时任务只能发自选股行情和市场概览 |
| 个股的一页式研究（多个角度各说各的，多空两面都摆出来，带核对清单） | TradingAgents 一系、aiagents-stock、daily_stock_analysis | 各页分散着，没有汇在一处 |
| A 股用户常用的指标：神奇九转、背离标注、筹码分布、涨跌停价位线、BBI | go-stock、myhhub/stock | 没有 |
| 通知渠道：钉钉、企业微信、邮件 | 几乎每一家 | 没有这三样 |
| 自选股批量导入（粘贴一串、CSV） | daily_stock_analysis | 只能一只只加 |
| README 一上来就是截图和功能总表 | 每一家 | 全是文字 |

## 3. 这一轮做什么

和以前一样的边界不变：**不下单、不荐股**。别家给「评级、买卖点位、目标价」的地方，我们只摆事实、口径和局限，不下结论；用词照 `tests/test_tools_screen_signals.py`。

### 3.1 各会话共同的规矩

- 先读 `CLAUDE.md`（尤其是「终端版」一节）、`docs/terminal-plan.md` 8.5 / 8.10 / 8.11、`docs/terminal-ui-notes.md`「加一个模块页」。
- 都在这个工作目录、这个分支（`claude/stock-software-optimization-94dc6d`）上干活，各管各的文件（下面写明），提交用 `git commit -q -m … -- <自己的路径>`。**不推送**，不动主目录和里面没提交的文件，不动用户的 `data/` 和 8000、37415 端口。
- 共用的文件只有 leader 改：`README.md`、`CLAUDE.md`、`docs/REUSE_LOG.md`、`stockagent/server/registry.py`、`stockagent/web/js/registry.js`、`ui.js`、`glossary.js`、`whatsnew.js`、`app.css`、`index.html`。要往里加东西（名词解释、图标、从别的页进来的入口），写在自己的记录文件「要 leader 合进共用文件的」一节，写明加在哪、加什么。
- 项目要改名叫「QPan金融终端」，改名由 leader 最后统一做。新写的给人看的文字里不要出现「看盘助手」，能不提产品名就不提；`stockagent` 这个包名、`STOCKAGENT_*` 环境变量、数据目录这些内部名字不改。
- 新功能做成注册表里的模块或加在上一轮的模块里，iPhone 版不搬。两个新模块 leader 已经在前后端的注册表里登记好（后端排在 `runtime` 前面，`tests/test_registry.py` 要求 `runtime` 最后），图标也加了，还放了占位文件：`stockagent/server/<模块>/api.py`、`stockagent/web/js/<模块>/view.js`、`stockagent/web/css/<模块>.css`，直接改写。`register` 返回的功能名分别是 `pulse`、`review`（前端那一行的 `need` 按这个写的，报了功能名入口才出现）。
- 测试不联网（`tests/conftest.py` 的断网保护）：数据接口的返回先联网看清楚、录成样本，测试用样本做替身。联网看接口时一个接口只取几次，被限流就停，照 8.11 不换请求头、不换地址去绕。模型服务、通知服务不连真的，只对本机的替身验。
- 每个口径都要写明、局限都要写明（做成脚注）；数字的算法要有手工核对过的测试样例。
- 页面照 `app.css` 的设计语言和 `ui.js` 的通用件；深色浅色、1440 / 1024 / 390 三种宽度没有横向溢出、没有脚本错误；用无界面的 Edge 验（办法在 CLAUDE.md），起服务用自己的端口和临时数据目录（A 8811，B 8812，C 8813）。
- 命令里不写带变量的删除，不在 `cd` 后面接 `rm`；要干净目录用 `mktemp -d`。
- 做完跑自己的测试和全量测试（`./run.sh test`），把做了什么、怎么验的、没做和没验到的写进自己的记录文件，再回一句结论。

### 3.2 会话 A：盘面（模块 `pulse`，导航上叫「盘面」）

文件：`stockagent/server/pulse/**`、`stockagent/web/js/pulse/**`、`stockagent/web/css/pulse.css`、`tests/test_pulse_*.py`、`tests/` 下自己的样本文件，记录写在 `docs/qpan-pulse-notes.md`。

- **涨停梯队**：某个交易日的涨停池按连板数分组（首板也算一组），炸板池、跌停池，昨天涨停的今天怎么样；汇总：涨停数、跌停数、炸板率、最高连板。
- **龙虎榜**：某天上榜的股票（上榜原因、净买额）；点一只看买卖席位；一只股票近一年上过几次。别家整理的「知名游资席位名单」不做——名单核对不了。
- **资金流向**：行业、概念板块当天的主力净流入排行；一只股票当天和近 N 天的净流入（超大单、大单、中单、小单）。脚注写明「主力资金」是数据方按单笔成交额分档估出来的，不是真的知道谁在买。
- 数据用东方财富的公开接口（项目里已经在用它的事件、财报接口）。取不到时页面写明原因、可以重试。
- 只读工具（给助手和别的模块）：至少有下面 3.6 约定的 `pulse_summary`、`pulse_stock`，其余自己定。
- 这些都是已经发生的事实，页面和工具说明里写明：不代表后面会怎样，**不是推荐**。

### 3.3 会话 B：复盘和体检（模块 `review`，导航上叫「复盘」）

文件：`stockagent/server/review/**`、`stockagent/web/js/review/**`、`stockagent/web/css/review.css`、`tests/test_review_*.py`，记录写在 `docs/qpan-review-notes.md`。助手模块里只动定时任务和技能相关的文件（不动 `notify.py`，那是会话 C 的）。

- **每日复盘**（不用模型，按规则汇总）：最近一个收完盘的交易日（照 `markets.DAY_BAR_FINAL`）——指数、涨跌家数、盘面的汇总（取 `pulse_summary`）、行业涨跌前后几名、自选股当天的表现和策略信号有没有变、触发过的图表警报、之后 7 天自选股的事件（财报、解禁、分红）。别的模块的数据一律用 `deps.registry.read` 取，取不到的那一段写明「没取到」和原因，其余照常出。结果存下来能翻以前的；能转成 Markdown。
- 在助手的「定时任务」里加一种「每日复盘」，到点发到通知渠道。
- **个股体检**（`#/review/<代码>`，不用模型）：走势位置（52 周位置、均线排列、近几段涨跌幅、波动）、各个内置策略现在的信号、价格行为（取 pa 模块的）、估值和财务摘要（能取到什么写什么，取不到的市场写明）、盘面（取 `pulse_stock`）、之后的事件、最近的新闻标题、一张**核对清单**（一条一条：条件、命中没有、依据）。不打分、不给结论。
- 只读工具：`review_daily`、`review_stock`。
- 内置技能「多空对照」（接了模型才有）：让助手先用工具把事实取齐，再写——事实摘要、支持看多的事实、支持看空的事实、分歧和还要核对的事；写明不给买卖结论。这是 TradingAgents 那种多空辩论在我们边界里的做法。技能的文字自己写，不照搬任何一家的提示词。

### 3.4 会话 C：指标、通知渠道、自选表导入

文件：`stockagent/server/chart/**`、`stockagent/web/js/chart/**`、`stockagent/web/css/chart.css`、`tests/test_chart_*.py`；`stockagent/server/agent/notify.py`、助手设置页里通知那一块、`tests/test_agent_notify*.py`；`stockagent/server/market/**` 和 `stockagent/web/js/market2/**` 里自选表那一部分、`tests/test_market2_*.py`。记录写在 `docs/qpan-extras-notes.md`。

- **图表指标**：神奇九转、MACD / RSI 的背离标注、筹码分布、涨跌停价位线、BBI。照图表模块现有内置指标的做法加；每个指标的算法、参数和局限写明（筹码分布是按换手率估的，不是真实持仓）；有手工核对的样例。
- **通知渠道**：钉钉（自定义机器人，支持加签）、企业微信（群机器人）、邮件（SMTP）。格式以各家的官方文档为准，动手前查文档，把网址和日期记进记录文件；和现有渠道一样，令牌只发往那一家的主机；只对本机的替身验。
- **自选表**：粘贴一串代码或名称（或 CSV）批量导入，先给出认出来的和没认出来的让人确认再加；导出 CSV。

### 3.5 leader

调研和这份文档；先把两个新模块在前后端注册表里登记好；各会话做完后核对、合并共用文件；改名；README（开头加截图和功能总表）、CLAUDE.md、新功能页；全量测试、打包自检；汇报。

### 3.6 接口约定

会话 B 靠这两个工具取盘面的数据，会话 A 保证这些字段在（可以多给）：

- `pulse_summary`，参数 `date`（可不给，默认最近一个交易日）。返回 `{"date": "2026-12-18", "limit": {"up": 涨停数, "down": 跌停数, "broken": 炸板数, "broken_rate": 炸板率（0~1，算不出给 null）, "max_boards": 最高连板, "ladder": [{"boards": 3, "count": 2, "names": ["…", "…"]}, …]}, "billboard": {"count": 上榜只数, "top": [{"symbol", "name", "net_buy"（元）, "reason"}, … 最多 5 只]}, "flow": {"industry_top": [{"name", "net"（元）}, … 5 个], "industry_bottom": […5 个]}, "notes": [说明和没取到的原因]}`。哪一块没取到，那一块给 `null`，原因放进 `notes`。
- `pulse_stock`，参数 `symbol`。返回 `{"symbol", "limit": {"state": "up" / "down" / "broken" / null, "boards": 连板数}, "billboard": {"times_1y": 近一年上榜次数, "last": 最近一次的日期或 null}, "flow": {"today": 今天主力净流入（元）, "d5": 近 5 天合计}, "notes": […]}`。不是 A 股的给 `{"symbol", "supported": false, "notes": […]}`。

## 4. 没做，等用户定的

- **持仓、模拟盘、交易日志**（Vibe-Trading、tick-stock-panel、TradingAgents-CN、Fincept、go-stock 都有）：没做。现在的边界是「助手不就个人仓位给建议」，记账本身不算建议，但软件的性质会变，等用户说。
- **评分、买卖点位、目标价**（daily_stock_analysis、aiagents-stock 等）：不做，和「不荐股」冲突。
- **实盘下单、连券商下单**：不做（用户 12-08 定的）。
- **Docker 镜像**（多数项目有）：这台电脑没装 Docker，做了也验不了。
- **更多市场**（日、韩、台、澳）：没做。
- **游资席位名单**：不做，核对不了。

## 5. 改名（会话 qfin-rename，记录写在 `docs/qpan-rename-notes.md`）

名字：中文「QPan金融终端」，英文和文件名 `QPan-Terminal`，简称 QPan。以前叫「看盘助手」，英文文件名用过 `Kanpan`。

名字是这样定下来的（2026-12-19）：用户一开始要的是 QFin（QFin-Terminal）。leader 查到两件事——`QFIN` 是纳斯达克上市公司 Qfin Holdings（奇富科技，2025-07 改的名）的股票代码，它在 GitHub 上的组织叫 `QFIN-tech`；GitHub 上已经有一个别人的同名仓库 `jamienatorX/QFin-Terminal`（2026-07 建的，没写说明）。告诉用户以后，用户说换一个。leader 查了几个备选（GitHub 上按名字搜，网上各搜了一次），用户选了 **QPan**：GitHub 上没有同名的项目（名字以 qpan 开头的只有量子计算的 QPanda），网上没搜到叫 QPan 的公司或产品。

### 5.1 改什么

所有给人看的地方：窗口标题、页面标题和左上角的字标、`manifest.webmanifest`、设置页和报错里的名字、启动时的横幅和提示、MCP 的 `serverInfo.title` 和工具说明、导出到 Colab 的笔记本里的说明文字、Mac 的 .app 名和 dmg 名及卷标、Windows 安装程序的名字、快捷方式、程序文件名、版本信息里的产品名、iPhone 版的显示名、`README.md`、`CLAUDE.md`、`ios/README.md`、新功能页、代码注释里指产品的地方。发版的文件名以后是 `QPan-Terminal-<版本>-mac.dmg`、`QPan-Terminal-<版本>-windows-setup.exe`，`.github/workflows/build.yml` 里的路径跟着改。

`stockagent/server/agent/notify.py` 里的两处先不动（qfin-extras 会话正在改这个文件），列进记录，leader 最后改。`README.md`、`CLAUDE.md` 这一轮改名期间归你改，只换名字和安装包的文件名，别的内容不动。

### 5.2 不改什么（内部名字，改了会断数据或兼容）

- Python 包名 `stockagent`、环境变量 `STOCKAGENT_*`、页面本地存储的 `sa-*`、端口 37415、`User-Agent` 里的 `stockagent/<版本>`；
- Mac 和 iPhone 的 bundle id、Windows 安装程序的 `AppId`（靠它们覆盖安装、留住页面设置）；
- Swift 那边的包名和工程名（`KanpanCore`、`Kanpan.xcodeproj`）、`kanpan.spec` 这个文件名、`window.kanpanShell`、`--kanpan-runtime-worker`、CI 的产物名 `kanpan-windows-setup`、`sw.js` 的缓存名、`.claude/launch.json`；
- 已经不用的 `packaging/ios/`；
- `docs/` 里以前各轮的记录和方案（历史不改写）、以前的 release；
- GitHub 上的仓库地址（`xiaoran0820/stock-agent`）：仓库改不改名等用户说，现在不动。

### 5.3 数据不能丢

- **数据目录**：现在是「应用数据目录 / 看盘助手」（`stockagent/embedded.py` 的 `user_data_dir`，名字和窗口标题共用 `APP_NAME`）。改成：已经有 `看盘助手` 这个目录的接着用它，没有的（新装的）用 `QPan金融终端`；不搬动、不改名已有的目录。窗口的本地存储（`data_dir()/webview`）跟着数据目录走，不用另管。iPhone 版沙盒里的目录不变。加测试：旧目录在时用旧的，不在时用新的。
- **Windows**：`AppId` 不变，新安装程序覆盖旧的；旧的快捷方式和旧的程序文件（`Kanpan.exe`）要在安装时清掉，不留两个入口；卸载时不删数据目录这一条照旧（新旧两个名字都不删）。
- **Mac**：.app 改了名，新旧两个会并排在「应用程序」里，README 里写明把旧的拖进废纸篓（数据不在 .app 里）。
- **导出到 Colab 的笔记本**：改名前导出的笔记本在 Colab 上跑出来的结果，改名后要照样导得回来。结果文件名、记号这类两边要对上的东西，要么不改，要么新旧都认；加测试。
- **MCP**：客户端里已经配好的连接照样能用。

### 5.4 怎么算完

- `git grep 看盘助手` 剩下的每一处都说得出为什么留（历史文档、兼容旧数据、等 leader 改的两处）；记录里列出来；
- Python 全量测试、`swift test --package-path ios/KanpanCore` 都过；改了共用数据或提示词的话照 CLAUDE.md 重新导出（`ios/shared_data.py export`、`ios/fixtures.py expect`、`python -m stockagent.brain.setup export`）；
- Mac 安装包照 CLAUDE.md 的办法从干净副本打一次（`build_mac.sh --smoke`，在临时目录里，不动 `dist/` 里现有的文件），自检和开窗口都过；
- 覆盖安装照 CLAUDE.md 里 0.2.0 那次的办法用源码验一遍：`git archive v0.2.0` 的代码在临时数据目录里造数据，新代码接着用，自选股、回测记录、对话、AI 设置都在；
- Windows 的安装程序只能推到 GitHub 以后在 Actions 上打，这一轮不推送：`installer.iss`（CRLF、带 BOM，按字节改）和 `build.yml` 改完自己逐行核对，记录里写明没有真的打过；
- 不改版本号（发不发版、发哪个版本号等用户说）。
