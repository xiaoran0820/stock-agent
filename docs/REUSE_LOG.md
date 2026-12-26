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

- 读了什么：GitHub 上 24 个同方向项目的 **README**（`gh api repos/<仓库>/readme` 取的）。名单、星数和许可在 `docs/qpan-plan.md` 第 1 节的表里（19 个）；另外 5 个读了、没什么可学的，没列进表：`Austin-Patrician/eastmoney`、`DR-lin-eng/stock-scanner`、`Wind-Alice/AliceMarket`、`hengruiyun/AI-Stock-Master`、`virattt/dexter`。
  **没有打开任何一家的源码、提示词或数据文件**，leader 和各会话都一样；GPL / AGPL 的三家（go-stock、FinceptTerminal、QuantMind）也只读了 README。
- 用了什么：只有「别家有哪些功能」这一层，对照下来补了这些（`docs/qpan-plan.md` 第 2、3 节）：A 股盘面（涨停梯队、龙虎榜、资金流向）、每日复盘、个股体检、「多空对照」技能、几个 A 股常用指标、钉钉 / 企业微信 / 邮件三个通知渠道、自选表批量导入。算法、口径、文字都是这个项目自己写的；数据接口和各家通知服务的格式查的是数据方和服务方自己的文档或返回，查了什么记在各会话的记录里（`docs/qpan-*-notes.md`）。
- 没有用它们的：代码、提示词、文案、整理好的名单（「知名游资席位名单」没做，核对不了）。别家给评分、买卖点位、目标价的做法没有学，和这个项目「不荐股」的边界冲突。

## 2026-12-23 用户转来的七个项目的整合分析

- 来历：用户在另一个 Claude 应用里让它读了七个项目（TalyxTerminal、Qlib、OpenBB、TradingAgents、vn.py、AlphaGPT、FinceptTerminal），整合成一份文档（用户自己的文档，不公开），12-23 转给 leader。文档自己写明：读的是各仓库 12-23 的源码和说明，没有安装运行。**它读过 FinceptTerminal（AGPL-3.0）的源码和架构文档**；转过来的只有功能层面的事实（有多少个屏、开源版能不能实盘），这边没有打开过 Fincept 的仓库，规矩不变：代码一行不用。
- leader 核对那份文档时读了什么（都是用 `gh api` 一个文件一个文件取的，没有克隆、没有运行）：
  - `microsoft/qlib`（MIT）：`scripts/data_collector/cn_index/collector.py` 里搜出来的行（数据从哪来、起始日期、类名）和同目录的 README；`baostock_5min/collector.py`、`baostock_5min/README.md`、`utils.py`、`pit/README.md`、`pit/collector.py` 只搜了有没有「并发太多会被封」这类话（没搜到）。
  - `TalyxTerminal/TalyxTerminal`（Apache-2.0）：`modules/market/backend/sources/baostock.py` 开头的说明和 `research_parts` 里取成分股的那一段，`indices.py` 里搜出来的行，`sources/` 的文件清单。
  - `TauricResearch/TradingAgents`（Apache-2.0）：README 里搜出来的几行，发布记录的版本号和日期。
  - `vnpy/vnpy`（MIT）：发布记录里 4.6.0 的说明。
  - `imbue-bit/AlphaGPT`（Apache-2.0）：顶层的文件清单；`times.py` 只用脚本查了几样东西在不在、在第几行（写死的令牌、默认标的、训练和测试的切分），**没有读正文，没有打印、没有使用那个令牌**。
  - OpenBB：LICENSE 的头几行（写明全部文件按 Apache-2.0；GitHub 把它归成「其他」）。Fincept：只看了 GitHub 给的许可和星数。
  - PyPI 上 `baostock`（包本身是 BSD，0.9.4，2026-09-21）和 `openbb-akshare`（AGPL-3.0-only）两个包的信息。
- 核对出来和那份文档不一样的：Qlib 的沪深300、中证100 历史成分股是从中证指数公司的调整公告里解析的，只有中证500 用 Baostock（`query_zz500_stocks`，从 2007-01-15 起每 7 天取一次）；Talyx 的沪深300、中证500、上证50 都用 Baostock 按日期取（长区间每月取一次，6 月、12 月每周一次），标普500 用 GitHub 上一份公开的成分股起止日期表（`fja05680/sp500`，许可没查）。「并发太多会被封 IP」在 Qlib 上面那几个文件里没搜到；Talyx 的做法是整个进程一条连接、一次一个请求。
- 没核实的：Baostock 没有实际连过，它的数据能不能再分发、有没有调用限制，没找到说明；七个项目都没有运行过。
- 用了什么：**还没有用任何东西**。用户到 12-23 只定了一件：公式生成器排进计划、排到后面做（`docs/qpan-plan.md` 6.1）；别的几项没定（同一份文档 6.2），定了、做了以后在这里补。

### 同一天：读 AlphaGPT 生成公式的那个模型

- 来历：用户问「AlphaGPT 的内置 Transformer 是怎么做到的」。读的是 `imbue-bit/AlphaGPT`（Apache-2.0）提交 `d851f22`（2026-06-12），用 `gh api` 一个文件一个文件取的，没有克隆，**没有运行它的任何代码**（这台 Mac 上也没装 PyTorch）。
- 读了：`model_core/` 的 `alphagpt.py`、`engine.py`、`vm.py`、`ops.py`、`vocab.py`、`config.py`、`backtest.py`、`data_loader.py`、`factors.py`，`CATREADME.md`、`README.md`、`requirements.txt`；`times.py` 全文——先用脚本把里面写死的令牌换成占位，读的是换过的副本，令牌没看、没打印、没用；`lord/experiment.py` 只搜了结构（它是在「模 113 加法」上比较两种权重衰减的实验，和金融无关）；`paper/20251226.pdf` 前两页（讲的是 Uniswap V4 上做市的防御，和这个模型无关）。没读：`strategy_manager/`、`execution/`、`data_pipeline/`、`dashboard/`（链上取数和实盘下单，和这个项目无关）。另外对照了 PyTorch `torch/nn/modules/activation.py` 里注意力层登记权重名字的那几行。
- 它怎么做的（主流程 `model_core/`）：词表 18 个记号（6 个算好的特征 + 12 个运算）；一个约 9.1 万参数的小 Transformer（宽 64、4 头、2 层、每层同一套权重连用 3 遍）逐个记号抽出 12 个，一批 8192 条、1000 批；按后缀式交给栈式解释器执行，最后栈里正好剩一个才合法（不合法 −5 分，常数 −2 分）；合法的回测打分（sigmoid 过 0.85 且流动性够就持有，扣成本，每个代币一个分、取中位数）；用 REINFORCE 更新，全程最高分那条存成文件。每步之后对注意力的权重做一次「低秩衰减」（归一后做 5 次 Newton–Schulz 迭代，近似极分解的正交因子，再按比例减掉）。
- 写了但没接上的：`QKNorm` 没被调用；「多任务输出头」是 3 个输出头按一个小网络给的权重加权平均，没有定义任务，`task_weights` 没用；评论家头的输出没人用；`StableRankMonitor` 按 `q_proj` / `k_proj` 找权重，而 PyTorch 的注意力层在这种配置下只有合并的 `in_proj_weight`，所以找不到、读数是 0（对照 PyTorch 源码读出来的，没运行）。
- 不能照搬的地方：主流程没有语法限制（均匀乱抽 12 个记号，合法的只有 1.05%）；训练和挑选用同一份数据，没有样本外；特征的归一化、`JUMP` 运算都用整段时间的统计量（偷看未来）；仓库里没有和「照语法随机抽」的对比。`times.py`（单只 ETF 的实验版）有语法掩码、长度上限 8、后 20% 做检验，但归一化仍用整段数据；掩码对二元运算差一步（只看「空位数小于剩余步数」就放行，没算二元运算会多开一个空位），均匀乱抽时 7.9% 的公式填不完整，按每个运算的元数判断就是 100%。另有一处只是读出来的、没运行验证：`times.py` 里特征是一维的，四个按时间的运算是照二维写的，看上去会报错、被当成不合法公式丢掉。
- 自己算的数（脚本在会话的临时目录，没进仓库，都是自己写的，不含它的代码）：参数 91,165 个；12 个记号的合法后缀式约 1.2×10¹³ 条；纯噪声里试 2 万条，最好那条的 z 值中位数 3.98，试 819 万条是 5.23（按互不相关算）；我们的公式引擎（`research/formula.py`）在模拟数据上算一条公式的中位时间是 87 毫秒（300 只 × 5716 天）、283 毫秒（800 只），819 万条要 200 ~ 650 小时。
- 用了什么：**没有**。照这个思路在研究页做公式生成器，用户 12-23 定了排进计划、排到后面做，还没动手；动手的规矩在 `docs/qpan-plan.md` 6.1（掩码自己写、不搬它的代码），真搬了再在这里补。

## 2026-12-26 Baostock（证券宝）：历史成分股的来源

- 来历：12-23 那份整合分析建议用 Baostock 按日期取指数成分股；12-26 用户说「两项都开始」（事先说明过，这句话同时算同意装 `baostock` 这个包、连它的服务器）。
- 读了什么：
  - PyPI 上 `baostock` 0.9.4 的信息（许可写的是 BSD）和它的 wheel（下载后核对过 PyPI 给的 SHA-256）。包里读了登录、发请求、收结果、取成分股这几个文件：为的是弄清它怎么连（明文 TCP，`public-api.baostock.com:10030`，匿名登录）、会不会卡住（`send_msg` 没有设超时，对端断开时会空转）、有哪些坑（往标准输出打字、全局只有一个连接、`ResultData.get_data()` 用了新版 pandas 已经删掉的 `df.append`、错误码 `10001011` 是黑名单）。
  - 它的网站：`query_hs300_stocks` / `query_zz500_stocks` / `query_sz50_stocks` 三个接口的说明（参数是日期，返回 `updateDate, code, code_name`）、使用限制（「每日 API 请求总量上限为 5 万次，且不支持并发访问，触发限制后 IP 将被自动列入黑名单」）、免责声明（未经书面许可不得复制、转载网站内容；没有找到专门讲"取到的数据能不能再分发"的条款）。
  - 12-23 已经读过 Qlib、Talyx 各自怎么用它（上一节）：Qlib 每 7 天取一次，Talyx 长区间每月一次、6 月和 12 月每周一次。
- 实际连了什么（12-26，这台 Mac）：三个指数的历史名单各取了一遍（上证50 问了 438 次、沪深300 468 次、中证500 453 次），加上开头探路和在软件里验证刷新、整池下载另两个池时各续查的一两次，当天一共 1395 次查询（它的上限是每天 5 万次，这边自己设的上限是 1 万次），同一时间只有一个连接。实测：名单每周一份（周一），上证50、沪深300 从 2006-01-02 起，中证500 从 2007-01-15 起，更早的日期返回空；一次查询 1 ~ 3 秒，偶尔一次要二十多秒；沪深300 取到一半有一次 45 秒没回话，按设计结束了连接、没有自动重试，过了约 50 分钟手动接着取，登录正常；中证500 取到 2014 年又有一次，过了 6 分钟接着取，也正常。取到的名单：上证50 进过名单的 200 只、沪深300 966 只、中证500 1829 只（沪深300 或中证500 进过的合计 2050 只，其中 1250 只不在 2026-11-30 的名单里）；每周名单的只数除了中证500 有两小段是 499 只以外都是整数。
- 用了什么：
  - 只把这个包当**可选的依赖**用（没写进 `requirements.txt`，安装包里不带，没装时这三个池下载不了、说明里写原因）。没有改它、没有把它的代码放进仓库。
  - 调用它的那层（`stockagent/data/bs_client.py`、`bs_worker.py`）和「粗查每 4 周一格、不一样再逐周补」的取法（`data/index_history.py`）是自己写的，没有用 Qlib、Talyx 的代码。
  - 取到的名单只存在用户自己的数据目录里（`data/research/members/`；离线工具存在命令行给的目录，`build/` 不进仓库）。**仓库里没有放任何一份取到的名单**，测试用的是自己编的假名单（`tests/fake_baostock.py`）。
- 界线：被限制（黑名单）时照实显示、不重试、不换地址、不换账号；它的付费节点和密钥没有用；数据能不能再分发没有明文，所以按不能分发处理。
