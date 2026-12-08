# tx-quant 的记录：量化研究模块（照 TalyxTerminal 的 Quant 模块）

方案在 `docs/terminal-plan.md` 8.5、8.7~8.9。这份是 tx-quant 会话的记录：接口、口径、参考了 Talyx 的什么、
怎么验的、没做到和没验到的。代码在 `stockagent/server/research/`，测试是 `tests/test_research_*.py`。

> 状态（随做随改）：后端第 1~9 项能用了（数据仓、因子、模型、资产配置、组合回测、参数扫描和滚动验证、稳健性检查、
> 留出期、成果库，加运行记录），笔记本入口 `q` 能用了（第 3 节）。Python 代码写的因子和策略、Colab 导出导回、页面还在做（第 4、5、8 节）。

**这个模块只做研究**：没有任何下单能力（Talyx 也不下真实订单）；结果只说"按规则 / 符合条件 / 历史回测"，
页面和结果里都带"策略是纪律，不是预测"和这个项目自己的结论（`common.DISCLAIMER`、`CONCLUSION`）。

## 1. 接口（`/api/research/…`，`api.py`）

耗时的都是后台任务：接口马上返回 `{"job": …}`，`GET /api/research/jobs/{id}` 看进度和结果，`POST …/cancel` 叫停。
做完的研究任务另记成一次**运行**（第 2.10 节），服务重启以后还在。

| 接口 | 做什么 |
|---|---|
| `GET meta` | 股票池目录、公式说明和字段、各项检查的及格线、模型和配置办法、扫描能扫的参数、免责声明 |
| `GET pools`、`POST pools/download`、`GET pools/{id}/symbols`、`DELETE pools/{id}` | 数据仓：下载（可续传）、看每只的状态、删 |
| `GET export/bars?symbol=`、`GET export/panel?pool=&field=` | 数据导出 CSV |
| `POST factor/check` | 公式检查（会不会偷看未来：在小的合成数据上试跑一遍） |
| `POST factor/evaluate`、`POST model/evaluate` | 因子 / 模型评估（任务） |
| `POST allocation/evaluate` | 资产配置（任务） |
| `POST backtest/run` | 组合回测（任务） |
| `POST sweep/run`、`POST walk/run` | 参数扫描（热力图）、滚动验证（任务） |
| `POST robust/run` | 稳健性检查（任务，第 2.7 节） |
| `GET holdouts/{池}`、`POST holdouts/{池}`、`POST validate` | 留出期：看、设起点、在留出期验证（任务，要写为了什么） |
| `POST snapshot` | 某一天的打分排名 |
| `GET runs`、`GET runs/{编号}` | 运行记录（笔记本的 `q.run` 读的也是它） |
| `GET library`、`POST library`、`GET library/{id}`、`POST library/{id}/update`、`POST library/{id}/edit`、`DELETE library/{id}`、`GET library/{id}/export?format=csv\|json` | 成果库 |
| `GET jobs`、`GET jobs/{id}`、`GET jobs/{id}/export?part=`、`POST jobs/{id}/cancel` | 任务；结果导出 CSV（任务不在内存里了就从运行记录里取） |

`/api/status` 的 `features` 报 `"research"`。`register` 还登记了每天一次的成果库自动更新（只在真正启动服务时跑，只更新打开了自动更新的项）。

## 2. 口径

### 2.1 数据仓（`warehouse.py`）
股票池的日线存到 `data_dir/research/`，不复权价 + 复权因子分开存（复权价 = 原始价 × 因子，股数 = 原始股数 ÷ 因子）。
下载是后台任务，能续传、看得到进度、能停；A 股复权接口取得太密会 HTTP 501（CLAUDE.md），下载有间隔和重试。

### 2.2 因子（`formula.py`、`factor.py`）
公式语言（不执行任意代码）；Rank IC（Spearman）、IC 均值和 Newey–West t（滞后 = 持有天数 − 1）、分层收益（不重叠的持有期）、换手、衰减。

### 2.3 模型（`model.py`）
岭回归、逻辑回归（numpy 自己写），滚动 / 扩张窗口，每隔几天重新训练；训练只用"预测日 − 持有天数 − 1"以前的样本（不偷看标签）。
输出当打分用；IC 都是样本外的。测试：把后面的数据改掉，前面的打分一个不变。

### 2.4 资产配置（`allocation.py`）
等权、波动率倒数、风险平价（Spinu 的阻尼牛顿法）、最小方差、带约束的均值方差（FISTA + 带上限的单纯形投影）；协方差按 Ledoit–Wolf 收缩。

### 2.5 组合回测（`portfolio.py`、`strategy.py`、`report.py`）
按真实规矩撮合：先卖后买、整手、最小调整比例、涨停买不进 / 跌停卖不出 / 停牌的之后每天补单，T+1 自然满足（一天只在一个时点成交）；
费用按市场（A 股佣金万 2.5 最低 5 元、印花税卖出 0.05%（ETF 免）、过户费；港股、美股各自的）加滑点，成本倍数一起放大。
报告 11 部分（照 Talyx 回测报告的目录）：概要、净值和回撤、分期收益、滚动指标、仓位、交易、委托、各只股票、成本和容量、危机时段、设置；
两个基准（买入持有、等权），都不算成本。

### 2.6 参数扫描、滚动验证（`sweep.py`）
扫描最多两个参数、100 组；每组完整回测，按指标排成热力图。滚动验证每段在训练段里挑最好的一组、拿到紧接着的检验段上跑；
效率 = 检验段夏普的平均 / 挑的时候的夏普的平均（检验段没交易的算 0，照 Talyx）。

### 2.7 稳健性检查（`robust.py`）
八项，及格线照 Talyx 的 `STRATEGY_CHECKS` 写死，页面原样列出，结果只给过 / 没过 / 没跑和数值：

| 项 | 及格线 | 算法 |
|---|---|---|
| 留出期夏普 | ≥ 留出期以前的 50% | 读这组参数最近一次在现在这个留出期上的验证（单独登记的） |
| 滚动验证 | 效率 ≥ 0.50 | 同上；挑的时候平均夏普不大于 0 算没过 |
| 邻近参数 | ≥ 这组的 80% | 周围一圈（含对角）的夏普平均 / 这组；这组在扫描范围边上时算没过 |
| 不在边上 | 在里面 | 这组是不是扫描范围里最小 / 最大的值；没给扫描范围时（默认以当前值为中心）算没跑 |
| 成本翻倍 | ≥ 原来的 50% | 所有费率和滑点乘 2 重跑（同一批调仓目标） |
| 打乱交易顺序 | ≤ 实际回撤的 2 倍 | 平仓交易的盈亏随机排 1000 次（种子 7），回撤的 5% 分位 / 实际回撤 |
| 最好的五只 | ≤ 净利润的 50% | 组合按股票合计（Talyx 对组合就是这样；按单笔的数也给） |
| 折算夏普 | ≥ 95% | Bailey & López de Prado：按这个策略试过的组数和各组夏普的方差折算 |

"试过几组"按整份规格（含区间）去重（`specs.try_key`）；回测、扫描、滚动验证、检查里扫的各组都记；成本翻倍这种重跑不记；
滚动验证的组合没有整段的夏普，记组数不记夏普（不参加方差）。正态分位数用 Python 标准库的 `NormalDist`（Talyx 用 Acklam 近似，差 1e-9 以内）。

### 2.8 留出期（`holdout.py`、`service.py`）
每个池可以留出最后一段（至少 60 天，它以前至少 250 个交易日）；平时的计算都只用它以前的数据。看留出期只有"在留出期验证"一个办法：
要写为了什么，每看一次登记（时间、目的、规格、摘要），结果旁边显示这个池第几次、这个规格第几次；同一个规格、同一个起点、同样的数据再看，
结果一样，不另记。验证结果和留出期以前的结果、同期买入持有和等权并排。

### 2.9 成果库（`library.py`）
存因子、模型、策略（规格、代码、算出来的值、数据指纹、关键数）和结果（钉住一次运行）。存之前查"偷看未来"（照 Talyx 的
`library_publish.py`）：截在留出期以前这段的 55%、75%、92% 处各重算一遍，截断点以前的值要一样（相对 1e-6、绝对 1e-9），
有值的变了或者没了就不入库，指出哪只、哪天、截在哪天；策略另查每个调仓日的目标权重（第二天开盘成交的，截断那天不比）。
一键更新：同一个规格用新数据重算、再查一遍，过了才换，每次记一行历史；可选自动更新。

### 2.10 运行记录（`runs.py`）
每个做完的研究任务记成一次运行：规格、代码、数据指纹、关键数、在哪儿跑的（本机 / 笔记本 / Colab）；完整结果存成压缩 JSON。
最多 300 次，成果库引用着的不删。行情本身不复制进每次运行，靠指纹看数据变没变；成果库的项另存算出来的值。

## 3. 笔记本入口（`qapi.py`）

运行环境的内核启动时 `import stockagent.server.research.qapi as q`（tx-runtime 的 `worker._preload_q`），笔记本里直接用 `q`。
照 Talyx `modules/quant/README.md` 的 Notebooks 一节做，按这个项目有的东西取舍（第 6、7 节）。

| 写法 | 做什么 |
|---|---|
| `q.pools()` | 存下的股票池：id、名字、市场、几只、下载起点、留出期起点 |
| `q.data(pool=…)`、`q.data(symbols=[…])`、两个都给 | K 线。`.open .high .low .close`（复权价）`.volume .factor .raw_close` 是日期 × 股票的表，`.names .lots .market .annualization .notes`，`.long()` 是长表；`start=`、`end=` 截日期 |
| `q.factor("公式", pool=…, horizon=5)`、`q.evaluate({规格})` | 因子 / 模型评估，记成一次运行 |
| `q.backtest({规格})`、`q.backtest(pool=…, formula=…, params=…, hold=…, rebalance=…)` | 组合回测，记成这个策略的一次运行（标"笔记本"，`strategy_key` 和研究页同一个策略一样），不改研究页里的东西；和研究页同一个规格算出来的数一样（有测试） |
| `q.backtest(pool=…, score=表, name="…")` | 用自己算的打分表（日期 × 股票）回测。同一个 `name` 算同一个策略（"试过几组"按它数），不给就按表的内容区分 |
| `q.validate({规格}, purpose="…", kind=…)` | 在留出期验证，和研究页一样每看一次都登记、同样的不另记 |
| `q.run(编号)`、`q.runs(kind=, limit=)` | 读运行记录（研究页、笔记本、以后的 Colab）。`RunView`：`.summary .equity .trades .orders .ic .groups .spec .notes .result`，显示出来是一行关键数 |
| `q.library.list()`、`q.library.read(名字, start=, end=, symbols=, value=)`、`q.library.save(名字, run=编号 / spec=…, kind=…)` | 成果库：读出来是日期 × 股票的表（策略默认是每个调仓日的目标权重），`attrs` 里有检查结果和数据指纹；存照样先查偷看未来 |

规矩：

- **import 时不做重活**：模块顶层只 import 标准库，第一次用到时才建研究模块的服务（有测试：干净的进程里 import 完，numpy、pandas、
  服务、配置都没被拉进来）；不读 `config.get_settings()`；数据目录读环境变量 `STOCKAGENT_DATA_DIR`，没设时报一句说得清的错。
  只读数据仓里已经存下的，不联网、不下载。
- **和服务共用一个库**：内核是另一个进程，开的是同一个 `research.db`。库改成 WAL 模式（读写互不挡），等锁最多 15 秒。
- **留出期以后的数据不给**：`q.data`、`q.backtest`、`q.factor` 都走 `Research.sample`；直接给代码时，这些股票在哪个池里设了留出期，
  就截在最早的那个起点以前，并写在 `.notes` 里。看留出期只有 `q.validate`。笔记本里的代码什么都能做（没有沙箱），
  自己去读数据文件拦不住——这是帮人守规矩，不是防人，页面上也这么说。
- **显示出来说清是样本内还是样本外**：一次运行显示成一行——夏普、收益、回撤、同期买入持有、这个策略试过几组参数、
  "样本内：留出期 … 起没用到（这个池看过留出期 N 次）"或"样本外：这是这个池第 N 次看留出期"，下一行"历史回测，策略是纪律，不是预测"。
- **自己给的打分表**没法查偷看未来（不知道它是怎么算的），结果的说明里写明只能当参考；成果库只让它存成「结果」（钉住那次运行），
  存成策略会被拒（`library.TABLE_SOURCE`）。

「在笔记本中打开」：`GET /api/research/runs/{编号}/notebook`、`GET /api/research/library/{id}/notebook` 给 `{name, notebook}`，
页面交给运行环境的 `POST /api/runtime/notebooks`（带 `notebook` 就是导入）。笔记本是标准的 nbformat 4.5：开头一格写明是哪次运行、
数据从哪天到哪天、指纹，第一格已经 `r = q.run("…")`，后面几格是摘要、净值 / IC、交易 / 分层。matplotlib 不是自带的，
所以不放画图的格子，说明里写"要画图先在运行环境里装 matplotlib"。

没照 Talyx 做的：`q.backtest` 在内核里同步跑，没有进度条和跑到一半的净值图（中断内核时停下，没跑完的不记；中断没专门测过）；没有 `q.model`
（模型不存对象，只存打分）、`q.tradable_quantity`、"把格子抽成新对象"、按某一天取指数成分（数据仓只有今天的成分，有幸存者偏差，
`.notes` 里写着）。

## 4. Python 代码写的因子和策略

（在做：经 tx-runtime 的工作进程跑，冻结代码、参数、数据，出错指到行；偷看未来的检查照样做。）

## 5. 放到 Colab 上训练

（在做：模型训练、强化学习调参搜索可以导出成 Colab 笔记本，导回时核对指纹、再查偷看未来。没有在真的 Colab 上跑过。）

## 6. 参考了 Talyx 的什么

读的方法：`gh api repos/TalyxTerminal/TalyxTerminal/contents/<路径> -H "Accept: application/vnd.github.raw"`，不克隆、不下载压缩包（Apache-2.0）。

| 读了 | 取了什么 |
|---|---|
| `modules/quant/README.md`、`docs/user-guide.zh-CN.md`、`modules/quant/docs/research.md`、`strategy.md`、`GUIDE.md` | 模块的功能清单（数据、因子、模型、配置、回测、扫描、滚动验证、检查、留出期、成果库、笔记本的 `q.*`）、回测报告的目录 |
| `modules/quant/backend/strategy_checks.py`、`modules/quant/native/metrics.py` | 八项检查的及格线和算法：滚动验证效率、邻近格子（含对角）和边、成本翻倍的比、打乱交易（1000 次、种子 7、5% 分位）、最好的五笔 / 五只、概率夏普和折算夏普（矩、Euler 常数、方差按各次每期夏普）、"试过几组"怎么数 |
| `modules/quant/backend/strategy_validation.py` | 留出期"每看一次都记"、同一次运行再看不另记 |
| `modules/quant/backend/library_publish.py`、`library_checks.py`、`native/library_features.py` | 偷看未来的检查：截断点 0.55 / 0.75 / 0.92、`isclose(rtol=1e-6, atol=1e-9)`、"有值变成没值也算变"、指出最早变的那个、留出期不用来查 |
| `native/strategy_report_*.py`、`native/strategy_costs.py` | 报告各部分的内容、危机时段（美股六段的名字和起止日期）、成本和容量的粗算 |
| `native/factor_*.py`、`native/formula.py`、`native/model_*.py`、`native/allocation_standard.py`、`backend/object_sweeps.py`、`backend/research_data.py` | 因子评估的几项、模型的滚动训练和间隔、配置办法、扫描的轴和格子 |

没有整段搬代码；取的是做法和数值，出处写在这里和各文件开头的注释里。

## 7. 没照 Talyx 做的

- **没引 NautilusTrader、Qlib、PyneCore**：体积和打包都受不了（方案 8.7、8.8）。撮合、因子评估、模型、配置都是自己用 numpy / pandas 写的，
  照它们的功能做，规矩按 A 股 / 港股 / 美股的真实规矩（第 2.5 节）。Talyx 的 Pine 语义脚本因此不能直接拿来用。
- 深度学习不在本机装 PyTorch，放到 Colab 上（第 5 节）。

## 8. 验证、没做到的

（随做随记。）

- 每项都有测试，算法的数字有手算核对（`tests/test_research_*.py`，2026-12-09 共 159 个，都不联网；其中
  `test_research_wording.py` 逐个字符串查这个模块的用词）。
- `q`：`tests/test_research_qapi.py` 8 个。另外 2026-12-09 手工走了一遍真正的内核：用运行环境的 `RuntimeService.session(preload_q=True)`
  起工作进程，在里面 `q.data`、`q.backtest`、`q.library.save / read`，服务那边的进程同时开着同一个库，读得到内核记的运行和存的项
  （合成数据，临时目录；脚本没进仓库）。
- 还没做：第 4、5 节、页面；还没在真实数据上走一遍、没截图。
