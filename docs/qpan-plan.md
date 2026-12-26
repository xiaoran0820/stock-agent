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

## 6. 2026-12-23 排进来、还没动手的

12-23 用户转来一份七个项目的整合分析（另一个 Claude 应用做的；来历、leader 核对了什么、和原文不一样的地方，在 `docs/REUSE_LOG.md`「2026-12-23 用户转来的七个项目的整合分析」），又让 leader 读了 AlphaGPT 生成公式的那个模型（同一节里的「读 AlphaGPT 生成公式的那个模型」）。用户 12-23 定下来的只有 6.1 这一件；6.2 那几项当时只是建议。**12-26 用户说 6.2 的第 1、2 项都开始**（原话「两项都开始」，leader 问的时候写明了这样回就算同意装 `baostock` 这个包、连它的服务器），怎么做、谁做、规矩在 6.3；6.2 的第 3、4、5 项用户还没说，谁都别动手。

### 6.1 公式生成器（用户 12-23 定：排进计划，排到后面做）

**是什么**：研究页里的一个工具，自动写因子公式——生成一批合法的公式，逐条算，按历史回测打分，得分高的写法留下来接着试。思路来自 AlphaGPT（Apache-2.0）；到现在没有用它的任何代码。

**排在哪**：leader 问的是「排到后面做」还是「现在就做」，用户回的是前一个。leader 当时建议的「后面」是指 6.2 的第 1、2 项（历史成分股、实验记录）之后，用户没有另说，所以按这个排：那两项没做完不开始这一项。那两项什么时候开始，也还等用户说。

**动手时照这几条**（意思是 leader 12-23 给用户的说明里讲过的，用户看了以后回的「排到后面做」；只有第 3 条里 `strategy_key` 那个问题是写这一节时查代码才看到的，用户还没看过。照这些做，不用另出方案）：

1. **先做对照，再做模型。** 第一步只做「照语法随机抽」：不带任何模型，均匀地抽合法公式。带模型的生成器（小 Transformer 加策略梯度）是第二步，而且只有在滚动验证上赢过随机抽才留下；赢不了就只留随机抽，结果照实写进 README。AlphaGPT 的仓库里没有这个对照，看不出它的模型比随机抽强多少。
2. **只生成合法的公式，长度有上限。** 生成的是研究页现有的公式语言（`research/formula.py`：只能往回看，`tests/test_research_factor.py::test_formula_never_reads_the_future` 守着），不另造一套运算。每一步按「这个运算要几个数、后面还剩几步」决定哪些记号能选。掩码自己写：AlphaGPT `times.py` 的掩码对二元运算差一步，照它均匀抽有 7.9% 的公式填不完整，按每个运算要几个数来判断是 100%。测试要守住：抽出来的公式全部过 `formula.check`。
3. **每一条算过的公式都算「试过一组」。** 现在 `specs.strategy_key` 里含公式原文，两条不同的公式是两个策略、各记「试过 1 组」；只试过 1 组时 `robust.deflated_sharpe` 不折。照这个记法，生成一万条再挑最好的，折算夏普等于没折。生成器要另设一个键（一次生成任务一个），这次算过的每一条都记在它下面，折算按这个总数算。纯噪声里试 2 万条，最好那条看上去就有约 4 个标准误（按互不相关算，是量级）。
4. **只用留出期之前的数据。** 生成、打分、挑选都走 `Research.sample`；要看留出期只有「在留出期验证」一条路，每看一次记一次。标准化只能用当天的截面或过去的窗口（AlphaGPT 用整段时间的中位数，等于偷看未来）。
5. **训练放 Colab。** 带模型的那一步照 `docs/terminal-plan.md` 8.9 导出成笔记本（不带密钥，导回时核对指纹）；这台 Mac 上没有 PyTorch，不在本机装。照语法随机抽可以在本机跑：公式引擎算一条 87 毫秒（300 只）到 283 毫秒（800 只），12-23 在模拟数据上量的，2 万条约半小时到一个半小时。AlphaGPT 那个量级（一次 819 万条）要 200 ~ 650 小时，得把运算搬到 GPU 上。
6. **它是给用户自己做研究用的工具，不是这个项目的「阶段 2」。** `docs/rl-improvement-plan.md` 6.3 的决定不变：项目自己的研究停在阶段 1，留出期（2023-12 ~ 2026-11）看过一次，不能再拿来挑东西。不拿生成器跑出来的东西给项目下新结论，新证据只能来自 2026-12 以后的行情。页面上的说法照研究页现有的（历史回测、试过几组、局限），不出现「现在该买什么」。
7. **许可。** 打算自己写，不搬 AlphaGPT 的代码；真要搬，保留它的版权和许可声明，并在 `docs/REUSE_LOG.md` 记下。它 `times.py` 里写死的那个 Tushare 令牌不看、不用。

**判定规则还没写**：比哪个指标、差多少算赢、滚动验证怎么切、留出期看几次。动手之前写进这一节，在看到任何结果之前定下。

### 6.2 整合分析里建议的另外几项（第 1、2 项 12-26 开始，见 6.3；其余用户没定）

顺序是那份分析和 leader 的建议，不是用户定的。每一项的依据和核对情况在 `docs/REUSE_LOG.md` 同一节。

1. **历史成分股**：指数的成分股名单取的都是今天的，没有「当时的成分股」，`signal_lab` 的结论带幸存者偏差。Talyx 用 Baostock 按日期取沪深300、中证500、上证50；Qlib 只有中证500 用它，沪深300 是从中证指数公司的调整公告里解析的。**这边没连过 Baostock**：要装 `baostock` 这个包、连它的服务器，这两样要用户点头；它的数据能取到多早、能不能再分发，没核实。留出期已经看过一次，重算只用来估计幸存者偏差有多大，不拿来挑东西。
2. **实验记录补全**：`research/runs.py` 的运行记录里没有程序版本（提交号、有没有没提交的改动）；回测页和强化学习的结果存在 `store.artifacts`，没有数据指纹，也没算进「试过几组」。回测、强化学习、存储是手机也用的，改的时候 Swift 版要一起改。
3. **助手给的数字逐个带来源**：哪个工具、查的什么、数据是哪天的，由程序编号（TradingAgents 1.0 的做法）。现在只是在提示词里要求模型写来源。
4. **仓库没有 LICENSE**：GitHub 上显示的也是没有许可。选哪一种由用户定。
5. leader 另加的两件小的：助手的工具只声明了输入、没声明返回什么字段，把返回字段写进代码并加测试；对照 vn.py 4.6.0 修掉的两处未来函数（把无穷大换成平均值时要用当天截面的、停牌日的处理），查一遍我们自己的因子代码有没有同样的问题。

### 6.3 2026-12-26 开始的两项：分工、做法、事先定下的规则

**分工**（同一个工作目录、同一个分支，各管各的文件）：
- 历史成分股：leader 自己做。装包、连别人的服务器是用户点头给 leader 的事，不转手。
- 实验记录补全：新开的会话 records（Opus 5.5 / high）。任务原文就是开它时的那段话，它的记录在 `docs/qpan-records-notes.md`。归它的文件：`stockagent/server/research/runs.py`、`stockagent/store.py`、`stockagent/server/app.py` 的回测接口、`stockagent/tools.py` 的回测工具、`stockagent/server/quant/`、`stockagent/backtest/rl.py`、`stockagent/web/` 里回测页和研究页运行记录的显示、`ios/`。研究模块别的文件、`stockagent/data/`、`signal_lab.py`、`requirements*.txt`、README、CLAUDE.md、这份计划归 leader；leader 在它做完之前不动 `stockagent/web/` 和 `ios/`。

**历史成分股怎么做**（Baostock 的包、官网的条款、连上以后实测到的，记在 `docs/REUSE_LOG.md`「2026-12-26 Baostock」）：
- `baostock` 是可选的：不进 `requirements.txt`，没装时说清怎么装，别的功能照常；安装包里不带（带不带等用户定）。
- 自己的代码不直接调它的联网部分：它收包的循环没有超时、对方断开会空转。放进工作进程（`stockagent/data/bs_worker.py`），这边（`bs_client.py`）按行收发，45 秒没回话就杀掉。
- 守它的访问规矩（每个 IP 每天 5 万次、不许并发、超了自动拉黑）：同一时间一个连接、每次间隔半秒、自己一天最多 1 万次；被拉黑、超时、连不上都照实报，不重试、不换地址。
- 名单每 4 周查一次，变了的区间逐周补查，存成「起始名单 + 每次调整」（`stockagent/data/index_history.py`）。只存在用户自己的数据目录里，不进仓库、不随安装包分发：它的网站声明内容未经书面许可不得复制传播，没有专门讲数据再分发的条款，按不分发处理。
- 研究页多三个股票池（沪深300、中证500、上证50 各一个「按当时的成分股」的）：成员是历史上进过名单的全部股票，面板带一张「那天在不在名单里」的表；排名、分组、选股只在当天的成分股里做，滚动窗口这类按时间算的仍用完整的行情。原来的三个池（今天的名单）不动，说明里照旧写幸存者偏差。

**重算的规则（2026-12-26 写下，这时还没有取到任何历史名单以外的数据、没有算过任何结果）**

目的只有一个：12-01 那次「38 个检验 0 个过关」用的是今天的成分股，估一下幸存者偏差让那些数偏了多少、往哪边偏。**不是重新检验，不产生新的"过关"。**

1. 数据：和 12-01 同一套代码、同一种来源（腾讯原始价 × 新浪复权因子，东方财富业绩报表），截止日照旧是 2026-11-27。12-01 存下的行情和财报在临时目录里，已经没了，所以两种口径要用的股票这次一起重新取。
2. 两种口径，只算 A 股的 20 个检验（10 个特征 × 截面 / 择时），算法一个字不改：
   - 甲（原口径）：`rl_universe.json` 里 2026-11-30 读的沪深300 + 中证500 名单，全程都算。
   - 乙（当时的成分股）：每个月底只算取特征那天在沪深300 或中证500 名单里的股票；择时里每只股票自己过去 36 个月的标准化照旧用它完整的历史，只在按月取平均时限定成分股。
3. 中证500 的名单 2007-01-15 才有。所以**偏差只比 2007 年 1 月底及以后的月份**（甲、乙都从这个月起，记作甲′、乙′），训练期截止和留出期不变。甲在原来全段（2006 年 1 月底起）上的结果另报一份，只用来和 12-01 的表对照取数有没有问题。
4. 报这些数，全部报，不挑：
   - 全体股票等权的下月收益：甲′、乙′ 各自的月均值，和两者之差折成一年多少（这就是通常说的幸存者偏差）；训练期、留出期分开。
   - 20 个检验在甲′、乙′下各自的：训练期 t、前后两半的 t、留出期 t、IC 均值（截面）或相关系数（择时）、多空差（截面），以及乙′ − 甲′。
   - 覆盖：历史上进过名单的股票一共多少只、多少只取到了行情、多少只没取到（代码后来换了的公司算没取到）；逐年：当年名单里取到行情的比例。没取到的越多，乙自己剩下的偏差越大，照实写。
5. 事先定死的用途：
   - 项目的结论仍然是 12-01 那一次的结果，README 里那张表不改，另加一段写偏差有多大。
   - 乙′ 下就算有检验三条都满足，也**不算找到规律**：留出期已经看过一次，换个口径再看是第二次看。照实列出来，写明不能当证据。
   - 不拿这次的结果挑特征、挑参数、挑股票池，不据此启动阶段 2（`docs/rl-improvement-plan.md` 6.3 不变）。新证据只能来自 2026-12 以后的行情。
   - 甲全段的结果和 12-01 的表差得离谱（比如一半以上的检验 t 的符号变了），说明这次取数有问题：先查取数，不解释结果。
6. 只算一次。因为修 bug 要重算，照 `docs/strategy-plan.md` 第 11 节写明原因和第几次。
7. 美股的 18 个检验不重算：没有标普500 的历史成分股。
