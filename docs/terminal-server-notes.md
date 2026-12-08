# 终端版后端的过程记录（terminal-server）

方案见 `docs/terminal-plan.md` 第 5、8 节。这里记做法、阈值和依据、在约定之外加的东西、踩过的坑。
价格行为的算法按方案第 5 节的功能说明和这个领域的通用定义自己写的，没有看 PA_Agent 的任何东西。

## 第一部分：程序模式（2026-12-08）

### 文件

| 文件 | 内容 |
| --- | --- |
| `stockagent/server/features/kline.py` | 逐根特征：摆动点、六个问题、周期位置、把握度、关键位、单根形态 |
| `stockagent/server/pa/plan.py` | 入场形态（三种 × A/B/C 档，外加 D）、止损止盈、仓位上限、最小价位 |
| `stockagent/server/pa/stance.py` | 四档交易倾向 |
| `stockagent/server/pa/stats.py` | 撮合规则（跟踪和形态统计共用）、形态统计和对照、下一根 / 下一段的历史频率、Brier |
| `stockagent/server/pa/track.py` | 事后跟踪（含除权以后的换算） |
| `stockagent/server/pa/checks.py` | 一致性检查（诊断、计划、不来回翻） |
| `stockagent/server/pa/pipeline.py` | 一次分析的主流程、`/api/evidence` 的算法 |
| `stockagent/server/pa/db.py` | 自己的库 `data/pa.db`（分析记录 500 条、预测 5000 条），不碰 `store.py` |
| `stockagent/server/pa/texts.py` | 给人看的文字只在这里一份（元数据、标签、字段解释、局限、免责） |
| `stockagent/server/pa/api.py` | 路由和给助手的两个工具 |
| `stockagent/server/agent_api/api.py` | 把注册表里各模块报的工具接到电脑版助手上（`tools.set_extra_tools`） |
| `tests/test_pa_*.py`、`tests/pa_helpers.py` | 测试和合成行情 |

### 阈值和依据（代码注释里也有）

- 摆动点左右各 3 根：比 2 根少些噪声，又不像 5 根那样在日线上晚一周确认。`snapshot(t)` 只用 `i + 3 ≤ t` 的摆动点。
- 第 1 问：最近两个摆动高点、两个摆动低点都抬高算向上，都降低算向下；差不到 0.1 个 ATR 算一样高。
- 第 2 问：20 根最高最低三等分。第 3 问：实体过半 + 收在顺着实体方向的三分之一里算强，占一样算中。
- 第 4 问：这一根的量 ÷ 前 20 根均量（不含这一根），≥ 1.5 放大、≤ 0.7 萎缩。
- 第 5 问：最近的关键位离收盘不到 1 个 ATR(14) 算近。第 6 问：ATR5 ÷ ATR20，≥ 1.2 扩张、≤ 0.8 收缩。
- 周期位置依次判断：收盘破了最近的摆动低点（下降趋势里是摆动高点）→ 留意反转；震荡 → 盘整；
  顺着趋势在区间上部、这根有力或创新高、而且没有收在反方向那头 → 推动段；其余 → 回调段。
  "没有收在反方向那头"是拿真实行情核对时加的：茅台 2026-12-08 那根创了 250 日新高、却收在最低（外包阴线），
  原来的规则把它算成推动段，明显不对。
- 把握度 = 0.1 + 0.8 × 一致的核对项 ÷ 5，只能取 0.1、0.26、0.42、0.58、0.74、0.9。四档倾向的下限
  （0.7 / 0.55 / 0.4 / 0.25）分别对应"5 项里至少 4 / 3 / 2 / 1 项一致"。
- 止损 = min(保护位 − 0.5 ATR, 入场 − 1 ATR)；止盈 = 入场上方最近的前高（没有就量最近一段的幅度）；
  整数关口和均线不当止盈位。仓位上限 = 单笔风险额度 ÷ 止损距离%，最多 100%。
- 挂单最多等 5 根（方案 5.5 的 N），成交后最多拿 20 根（M）。同一根里止损止盈都碰到按止损；跳空按开盘价；
  A 股成交那一根什么都不查。
- 盈亏比下限：保守 2.0（P0 规格的数）、均衡 1.5、激进 1.2、极度激进 1.0（硬规则的底线）。
  交易者方程（胜率 × 盈亏比 − (1 − 胜率)，胜率用形态统计样本外量出来的）：保守要 ≥ 0.2R、均衡 ≥ 0.1R、其余 ≥ 0。
- 最小价位：A 股 0.01、ETF 0.001；美股 1 美元以上 0.01、以下 0.0001；港股按最近 20 根的原始价格推断
  （能整除全部价格的、不大于旧价位表的最大候选值），因为港交所 2025 年起分阶段缩小了价位，旧表不一定对。
- 预测：样本不到 30，或者挑出的那一种的 95% 区间（Wilson）包含不分条件的基准，就是"看不出来"。
  下一根实体不到 0.1 个 ATR 算平。下一段 = 10 根以后的周期位置。

### 形态统计的五个数按不重叠的算（leader 12-08 定，方案 5.6）

第一部分交上去时是逐日数（每个会出计划的日子各算一笔），年化、回撤按不重叠的算，混着；我问门槛按哪个算。
leader 定了：五个数（笔数、胜率、平均每笔、年化、最大回撤）都按**不重叠的**算——一个人照规则做、一笔没结束不开下一笔时
实际会做的那些；30 笔的门槛也按它（`EvidenceThreshold` 没改）；交易者方程的胜率跟着用不重叠的。现在：

- `stats.pattern_evidence`：五个数、`detail.avg_r`、`detail.exits`、对照的持有根数（`context.holding_days`）都按不重叠的那批；
  `detail.counting` 是 `"independent"`；逐日的放 `detail.daily`（笔数、胜率、平均每笔、平均 R、出场方式）；
  `detail.in_sample` 也按不重叠的，另给 `daily_sample_size`。原来的 `detail.independent` 去掉了。
- 真实行情上：腾讯做空极度激进档样本外逐日 85 笔、不重叠 21 笔（平均每笔 −1.18%，对照 −0.45%）；茅台保守档 5 笔、
  腾讯保守档 4 笔。单只股票的挑剔档基本到不了 30 笔，所以方案另加了股票池的形态统计（见第二部分续）。
- 闸门三（`pipeline.evidence_gate`）：单只的和股票池的形态统计都摆出来；够样本（≥ 30）的都不能低于对照，而且至少有一条达标，
  才算过。依据的那条：达标的里面单只的在前、股票池的在后，取第一条；交易者方程用它的胜率；决策出 trade 时
  `evidence_ids` 只引它，不出 trade 时引全部形态证据。样本不够的那条不参与判定，数字照样给。用户关掉"不低于对照"时不查对照。

### 在约定（方案 5.7）之外加的

- `POST /api/pa/analyze` 还收 `stance`、`timeframe`（`1d` / `1w` / `1M`，别名 day、week、month 也认）。
- 分析结果另有：`stance: {id, label, effects}`、`risk_pct`、`draft`（只有极度激进、硬规则没过、又算得出三个价时才有，
  带 `blocked_by`）、`next_bar`、`next_phase`（形状照 8.3，另带 `basis.conditional`、`note`）、`features`（几项原始数字）、
  `disclaimer`。`plan` 多一个 `setup: {id, grade}`。`previous` 多一个 `prediction`（上一次的两个预测和对出来的结果）。
- 证据每项另有 `detail`：形态统计是样本外的起止日期、样本内的统计、`avg_r`、出场方式计数、不重叠的统计、
  会出计划的日子数、没成交的、到最后还没结束的；自有策略是窗口和本金。
- `checks` 里除了诊断、计划、不来回翻，还有 `evidence_recheck`：决策校验按门槛把引用的证据重新核对一遍，
  没过就降成观察、不给计划（闸门被绕过时的第二道把关）。
- `GET /api/pa/meta` 另有：`prediction_note`、`stances`、`hard_rules`、`timeframes`、`evidence_notes`、`thresholds`，
  `tree[].help`。
- 记录行（`/api/pa/runs`）另有 `stance`、`timeframe`、`direction`。
- 新接口 `GET /api/pa/predictions/stats?symbol=&timeframe=` →
  `{symbol, timeframe, recorded, next_bar: {resolved, predictable, unpredictable, hits, hit_rate, brier,
  baseline: {hit_rate, brier, rule}}, next_phase: {…}, notes}`。
- `GET /api/evidence` 还收 `stance`、`timeframe`，返回另有 `symbol`、`name`、`timeframe`、`stance`、`disclaimer`。
- P0 的决策树：闸门一另外拦"诊断把握度不够这一档的下限""和上一次没结束的计划反向""A 股的做空"；闸门二的下限随倾向；
  闸门三另外要求交易者方程的余量；问题文字在括号里补了这几条。默认参数下和 v0 的行为一样（`tests/test_pa_schemas.py` 照旧过）。
- `EvidenceThreshold.require_beat_baseline`（默认开）：没给对照就算不达标。

### 两个助手工具

`analyze_price_action`、`get_evidence` 都标成只读：工具不存记录（存记录、跟踪、经验库只走页面上的"分析"），
返回给模型的是精简过的 JSON（`pa/api.py` 的 `brief`）。

`tools.TOOLS` 和 `prompts.SYSTEM_PROMPT` 是和 iPhone 版共用、由 `ios/shared_data.py` 导出的那一份，没往里加：
模块工具经 `tools.set_extra_tools` 接到 `tools.assistant_tools()` / `find_tool()` / `execute()` 上，
提示词多出的一段在 `prompts.PA_SECTION`，`prompts.assistant_prompt()` 把它插在"边界"一节前面。
Managed Agents 的定义（`agents/stock-agent.md`）已经重新导出，含这两个工具和那一段。

**还差一处，在 tx-agent 名下**：`stockagent/brain/direct.py` 按名字导入 `TOOLS`、`SYSTEM_PROMPT`，
要换成 `tools.assistant_tools()` 和 `prompts.assistant_prompt()`，接上自己 API 的那条路才看得到这两个工具；
换了以后 `tests/test_brain_direct.py` 里 `first["system"] == SYSTEM_PROMPT` 那条断言要跟着改。

### 真实行情的样例

`docs/progress-report-2026-12-08/pa-samples/`：2026-12-08 晚上（北京时间 19 点多）在 8020 端口、临时数据目录里跑的。

- 贵州茅台（日线，保守）：上升、回调段、把握度 0.9；闸门二没过（盈亏比 0.91，上方 250 日高点只有 0.9 个 ATR）。
- 腾讯控股（日线，保守）：下降、回调段；做空方向，闸门二没过（1.26 < 2）。同一只用极度激进：闸门二过、
  闸门三没过（不重叠的 21 笔 < 30，平均每笔 −1.18% 低于对照 −0.45%；逐日的 85 笔在 `detail.daily`），给了草案并写明卡在闸门三。
- 12-08 23 点多按不重叠的口径重新生成了一遍（临时数据目录、进程里起应用调接口），A 股只取了茅台一只，之后 `fqkline` 仍回 200。
- 苹果（日线 12-07，美股 12-08 还没收盘）：震荡，闸门一没过。周线：这一周没过完，用到 12-04。
- 跑完以后 `fqkline`（`sh600036`）仍回 200。A 股只取了茅台一只的复权日 K（重启过一次实例，所以是两次）。

### 坑

- numpy 的比较结果是 `numpy.bool_`，存库时 `json.dumps` 不认：特征里的布尔值都包了 `bool()`，结果出接口前过一遍 `plain()`。
- 先存记录、后对以前的预测答案，"上一次"里就看不到对出来的结果：对答案要放在拼结果之前。
- 写请求要带 `X-Requested-With: stockagent`，测试客户端不带会是 403。
- 模块工具不一定排在最后（行情模块也报了工具），测试只核对"共用的 16 个在前、这两个在后面"。

### 测试

`./run.sh test`：见提交说明。2026-12-08 第一次跑全部测试时，`tests/test_agent_permissions.py`（另一个会话正在写的、
还没提交的文件）有 21 个失败，单独跑时只剩 0~1 个、而且每次不一样，判断是那边正在改；没动它。

## 第二部分：工具目录、调用记录、MCP（2026-12-08）

### 文件

| 文件 | 内容 |
| --- | --- |
| `stockagent/server/agent_api/catalog.py` | 工具目录：共用的 16 个 + 各模块报的，带副作用标签；`legacy_effects()` 给助手模块用；只读的库 `ReadOnlyStore` |
| `stockagent/server/agent_api/calls.py` | 调用记录（自己的库 `data/agent_api.db`，留 30 天、最多 5 万条）；`record_run` 给助手模块用 |
| `stockagent/server/agent_api/mcp.py` | `POST /mcp` |
| `stockagent/server/agent_api/api.py` | 路由，`features` 加 `"tools"` |
| `stockagent/tools.py` | `set_call_observer` / `call_observer_paused`：`execute` 每执行一次通知一下 |
| `tests/test_agent_api.py` | 测试 |

### 副作用标签怎么定的

- 共用的 16 个：只有 `update_watchlist` 是 `write`。自选股"移出"也算 write 不算 delete：随时能加回来，助手模块还能撤销；
  一开始标成 `["write", "delete"]`，助手模块的权限规则对 delete 每次都问，它的测试就挂了，改回 write。
- 回测、对比、寻优、强化学习、选股：标 `read`，另记 `saves_result: true`。它们会顺手存一份结果（回测结果卡片、选股记录），
  不改用户自己的东西；但外部 AI 调用时工具拿到的是只读的库（`ReadOnlyStore`），这两样不存，
  免得外部客户端连着跑几百次回测，把用户自己的回测记录挤出上限（`MAX_ARTIFACTS`）。别的写方法在只读的库上一律报错。
- 标签六种（leader 12-08 晚照 Talyx 加的）：read、write、delete、code（跑代码）、external、funds（动用资金：只留定义，
  没有工具用它，这个项目没有任何交易能力）。
- 模块报的工具：没报（或者不是列表）按 write 算；报了认不出的，丢掉它、加一个 delete——和助手模块的判定表一致
  （认不出的每次都问、不能整段对话放行）。原来是"认不出就整个按 write 算"，那样助手那边的"认不出按删除"永远碰不到。
- 对外（MCP）：只读的直接能调；带 write / delete / code / external 的如实列出来，调用前问批准钩子
  （`mcp.set_approver(fn)`，助手模块装；没装、不批、钩子出错、回答看不懂都不执行）；批准了的和助手一样拿真的库。
  带 funds 的不列。目录里每个工具的 `mcp` 是 `open` / `approval` / `closed`。

### 调用记录怎么记

- 外部 AI：`/mcp` 的 `tools/call` 在入口记，来源 `external`，客户端取 `User-Agent`。
- 助手：`tools.execute` 每执行一次通知 `calls.observe_assistant`，来源 `assistant`。
  助手模块（`server/agent`）的 module 工具不经过 `tools.execute`，要它在 `AgentService.run_tool` 里用
  `calls.record_run(origin, tool, effects, args, fn)` 包住 `entry.run`（`fn` 是无参函数，返回 ToolResult）；
  包住以后里面那层 `tools.execute` 不重复记（`ContextVar`）。这一处在 tx-agent 名下，已经告诉 leader。
- 摘要：出错时是错误信息；成功时是"做了什么 · 结果多少字符"。参数存前 300 字。

### MCP

- 只做 Streamable HTTP 里最小的一块：每次 POST 一条 JSON-RPC 2.0，回 JSON；不开 SSE（GET 回 405），不发会话号。
  方法：`initialize`（协议版本认 2025-11-25、2025-06-18、2025-03-26、2024-11-05，不认识的回最新的）、`ping`、
  `tools/list`、`tools/call`。通知和客户端发来的回复回 202；批量回 400（-32600）；
  带了不认识的 `MCP-Protocol-Version` 回 400。
- 没设口令：只认本机发来的、Host 是本机地址的（和 `/api` 一样，用 `server/auth.py` 的两个判断）；
  设了口令：要 `Authorization: Bearer <口令>`，网址里的口令不认，同一来源连续错 10 次锁 60 秒。
  带了 Origin 的必须和 Host 同源（`null` 也拒）。Content-Type 必须是 `application/json`。请求体最多 1 MB。
- 工具结果放在 `content[0].text`（紧凑 JSON），没加 `structuredContent`（同样的内容再放一份会让长度翻倍）。
  超过 2 万字符回 `isError: true` 和"结果太长，请缩小范围"，不截断。工具注解：`readOnlyHint: true`、`openWorldHint: true`
  （数据来自外面的行情接口）。
- 工具在线程池里跑（要联网取数，不能卡住事件循环）。批准钩子也在线程池里调，可以等人点。
- 改东西的工具：注解 `readOnlyHint: false`，删数据的 `destructiveHint: true`，`_meta` 里 `kanpan/effects` 是标签；
  说明末尾加一句"会改数据……调用前要用户在看盘助手里批准"。没批准的调用也记一条（失败，摘要是原因）。

### 给助手模块的进程内接口（tx-agent notes 第 4 节要的）

- 列出全部工具：`catalog.entries(registry)` → `Entry`（`name`、`title`、`description`、`input_schema`、`effects`、
  `source`、`saves_result`、`run(args, ctx)`、`undo`、`redo`）；`catalog.find(registry, name)`；`catalog.legacy_effects()`。
- 按名字执行并记一条：`catalog.run(registry, name, args, ctx, origin="assistant", client="")` → `tools.ToolResult`；
  没有这个工具回出错的结果（也记一条），工具自己抛的异常照常抛出（记成失败）。里层经过 `tools.execute` 的不重复记。
- 撤销钩子：模块工具的 dict 里带 `undo(args, result)` / `redo(args, result)` 的，`Entry.undo` / `Entry.redo` 原样给出，
  目录里 `undoable: true`。
- `Store.delete_messages_from(cid, message_id) -> int`（"从这里改"要的）：和 tx-agent 原来用 `store._run` 的那条 SQL 一样。
  iPhone 版这一轮不搬；以后网页在手机上也有"从这里改"时，Swift 的存储要加同样的方法。

### 在约定（方案 5.7）之外加的

- `GET /api/tools` 另有 `mcp: {url, command, auth: "local"|"bearer", protocol_versions, notes}`（设置页显示地址和
  `claude mcp add` 命令；设了口令时命令里是 `<你的访问口令>` 占位，不放真口令），每个工具另有 `source`
  （`shared` / `module:<id>`）、`saves_result`、`undoable`、`mcp`（`open` / `approval` / `closed`）。
- `GET /api/calls` 还收 `origin`、`tool` 两个筛选，返回另有 `retention_days`，每条另有 `args`（前 300 字）。

### 方案 8.10：不问用户的那条路只给只读的（2026-12-09 凌晨）

`tools.assistant_tools()` / `find_tool()` / `execute()` 不问用户（助手模块没装上或起不来时的 TurnHooks、
`brain/managed.py`、演示大脑、导出的定义都走它），以前不看标签，模型报出名字就能调到 `runtime_run_python` 这类工具。
现在 `tools.Tool` 多一个可选字段 `effects`（`module_tool(spec)` 带上模块报的标签），这条路只认归一后
（`catalog.clean_effects`）正好是 `["read"]` 的模块工具：既不告诉模型，按名字调回"没有名为 … 的工具"；
`module_tool_definitions()`（导出的定义）也一样。共用的 16 个照旧。会先问用户的那条路（助手模块用 `catalog.entries`、
MCP 的批准）不受影响。`describe_call` 的标题照查全部模块工具（只是给人看的文字）。
测试在 `tests/test_agent_api.py`：真实的应用起起来，注册表里所有模块的工具过一遍。
tx-agent 名下的 `tests/test_brain_direct.py::test_module_tools_are_offered_too` 造的工具没带标签，会挂，
已经请它加上 `effects=("read",)`。

## 第二部分续：股票池的形态统计（2026-12-08 晚，方案 5.6）

单只股票的挑剔档到不了 30 笔（茅台保守 5 笔、腾讯保守 4 笔），所以同样的规则在股票所在的股票池里逐只统计、合成一条证据。
代码在 `stockagent/server/pa/pool.py`，测试 `tests/test_pa_pool.py`。

- **数据从哪来**：只读研究模块的本地数据仓（用户在研究页下载过那个池才有），分析时不联网。模块之间不互相 import，
  研究模块的注释也说别直接用 `app.state.research`，所以经事件 `research.warehouse` 要：价格行为发
  `deps.events.publish("research.warehouse", {"reply": fn})`，研究模块回数据仓。只用它四个读的方法：
  `pools()`、`data_version(pool)`、`symbol_rows(symbols)`、`panel(pool_id)`。
- **订阅已经接上**（tx-quant 的 c1ce9e0，2026-12-09 凌晨）：研究模块回的不是 `Warehouse` 本身，是只读外壳
  `WarehouseReader`，只有上面四个方法，面板是 `frozen_view`（数组改不了，写就抛 ValueError）。这边本来就只用这四个、
  只读不写，代码没改。测试（12-09）：算的那几条仍由测试自己挂订阅、用真的 `Warehouse` 和合成日线；
  `test_routes_and_tools_use_the_pool` 改成走真实的应用、不替换取数据仓那一步——合成日线存进应用里研究模块自己的数据仓，
  核对经事件拿到的是 `WarehouseReader`、面板不可写，再看分析、`/api/evidence`、助手工具都带上股票池那条；
  `test_compute_only_reads_the_panel` 拿只读视图算一遍，和可写的那份逐字一样。核对过这两条测试管用：临时让计算先往面板里写一下，
  两条都失败（一条抛 ValueError，一条因为后台算出错、分析里没有股票池那条）。
- **留出期以后那段用不用**（tx-quant 交过来的面板包括研究模块留出期以后的数据，让这边定）：**用**，截止日以前的全部用，
  和没设留出期一样。理由：
  1. 研究模块的留出期管的是它自己的研究——因子、模型、策略的规格是看着训练期挑出来的，所以留一段只看一次。价格行为的规则和阈值
     写死在代码里、依据写在注释里，不是在数据仓的数据上挑或调出来的；股票池统计只是照这套定好的规则数一数历史上做出来怎样，
     用那段数据不会让哪个挑选偷看到它。
  2. 单只的形态统计本来就用到分析日期为止的全部日线；股票池那条要是去掉最近几年，两条证据看的不是同一段，股票池那条还会变旧——
     而它的样本外恰好是最近 30%。
  3. 那几年的行情在行情页、图表里本来就看得见；留出期限制的是研究模块里拿那段算分，不是把它藏起来。
  股票池统计自己的样本外（池的交易日历最后 30%）是这边的检验，和研究模块的留出期是两回事，可能重叠，互不影响。
  以后要是拿数据仓的数据去调价格行为的阈值，得另外定留出的办法；现在的阈值都不是这么来的。
- **选哪个池**：包含这只股票、存了日线的池里，存下的股票最多的那个。自己列的池 symbol_scope 是 `sector`，
  指数成分股、标普500 是 `market`。
- **截止日** = min(分析的数据日期, 池里最后一个交易日)，只用截止日以前（含）的日线；周线、月线去掉截止日还没过完的那一根。
  往前取的年数和单只的一样（日线 8 年、周线 15 年、月线 20 年）。截断测试：截止日以后的数据随便改、或者整段删掉，结果一样。
- **样本外**：池的交易日历（各只的 K 线日期合起来）从第 60 根起到截止日，最后 30%；所有股票按这同一个日期切。
- **五个数**：每只各自逐日扫描（同一套规则、同一档倾向、同一个方向；最小价位和费用按各自的代码），样本外里取不重叠的，
  全池合起来算笔数、胜率、平均每笔；逐日的放 `detail.daily`。年化、最大回撤是池里每只各自照规则做（不重叠、每笔满仓复利）
  的平均，样本外没有一笔的按一直空仓算——不是一个组合的曲线（同一天几只一起拿着时，组合的回撤会比这个小），说明里写了。
- **对照**：同一个池、样本外同一段里，每只每天收盘进场、持有同样根数（全池不重叠那批的平均持有根数）的平均每笔，扣同样的费用。
- **另给的**：`detail.distinct_weeks`（有样本的不同周数）、`detail.stocks`（面板里几只、用到几只、样本外有行情的、有样本的）、
  `detail.top_stocks`（样本最多的 5 只）、`detail.pool`（id、名字、名单多少只、数据版本）、`detail.notes`（两条局限 + 年化的算法）。
- **在后台算**：`PoolStats.lookup` 只读 `pa.db` 的 `pa_pool_stats`（按"池 + 数据版本 + 周期 + 倾向 + 方向 + 截止日"），
  没有就排进后台线程（真正启动服务时才开线程；测试里调 `run_pending()`），这次只看单只的，结果的 notes 里写"正在后台算"。
  同一件不排两次；算出错的也存下来（说明里写原因），数据仓重新下载、数据版本变了就重算。风险额度不影响每笔的结果，
  股票池统计固定按默认的 1% 出计划。
- 量过：一只 1950 根日 K 保守档扫描约 0.1 秒，300 只的池在后台半分钟上下。
- 接进分析：`pipeline.analyze(..., pool_lookup=)`、`evidence_for(..., pool_lookup=)`；两个助手工具也用同一个。
  闸门三的接法见第一部分"形态统计的五个数按不重叠的算"。

## 第三部分：AI 模式（2026-12-09，方案 5.4、8.2、8.3）

### 文件

- `stockagent/server/pa/ai.py`：两个阶段、核对、闸门重算、降级。`prompts.py`：提示词（自己写的）。要模型别用的那几个词
  只在 `prompts.FORBIDDEN` 里，由代码拼进提示词，别处不出现。
- `pipeline.py` 拆出 `persist`、`save_predictions` 给 AI 模式共用；预测按 `method`（`history` 按历史数的 / `ai` 模型给的）
  分开记、分开对答案。
- 接口：`POST /api/pa/analyze` 的 `mode: "ai"` 调 `ai.analyze_ai`（以前是直接给降级的结果）；`GET /api/pa/meta` 的
  `ai_available` 看 `brain/oneshot.available`：设置页接了模型才算，演示模式、只配了 Managed Agents 的不算。
- 调模型走 tx-agent 的 `brain/oneshot.py`，收发是 `wire.py` 那一套，密钥的规矩不变。
- 测试 `tests/test_pa_ai.py`，只用 `tests/fake_llm.py`；用股票名触发模拟服务的剧本（`ECHOKEY`、`BALANCE`、`SLOW`），
  因为股票名会写进第一阶段的提示词。

### 流程

1. 先照程序模式完整算一遍（不存），证据、历史频率、程序自己的结论都要用，降级时就用它。
2. 第一阶段：最近 60 根 K 线的表（摆动点只标右边 3 根已经收完的）、六个问题的机械答案、其他读数、关键位表、程序查出的
   风险事件、两块预测的历史频率 → 模型只回 Diagnosis 的 JSON，外加 `next_bar`、`next_phase`。
   照抄的字段：股票、市场、周期、`as_of`、量能、波动、最后一根的强弱；关键位只能从表里挑（最多 8 个）；周期位置和
   趋势对得上；两块预测按方案 8.3 校验；形态名、风险事件、预测的理由过措辞检查。方案列的四项"算出来的"里，区间位置
   不是 Diagnosis 的字段（十二个字段里没有它），所以第 2 问的答案一直用程序算的：结果的 `answers` 里只有第 1 问换成模型的。
3. 闸门一由程序按模型的诊断算：趋势要和摆动点结构一致、震荡不做、A 股不做空、把握度够这一档的下限、不来回翻。
   不过，或者是指数：不进第二阶段（记 `{"stage": "decision", "skipped": 原因}`）。
4. 第二阶段：诊断、关键位、按规则认得出的入场形态（每个附程序算的参考三价）、证据表和程序对闸门三的核对、单笔风险额度、
   这一档倾向的说明（`STANCE_TEXT`，自己写的）、上一次、经验库里同一个周期位置最近有结果的 5 条 → 模型只回 Decision 的 JSON。
5. 落盘：去重的键里模式写 `ai|服务商|模型`（换模型另记一条），降级的写 `ai_degraded`。

### 结构上不对就把哪条不对告诉它重问（最多 2 次）

第一阶段上面那些；第二阶段：`validate_decision` 不过；方向和诊断反着；价位顺序；`rr_ratio` 和三个价对不上（容差 0.02）；
`trade` 时仓位不大于 0；入场离收盘超过 3 个 ATR、止损止盈离收盘超过 40 个 ATR（只挡打错的数）；`order_type` 不在今天认得出的
入场形态里；入场价和入场方式对不上（市价离收盘不超过 0.25 个 ATR；限价在保护位下方 0.2 个 ATR 到收盘之间；突破在收盘外侧、
不低于触发价）；止损没放到保护位外侧；`notes` 的措辞。重问时把原来的要求、上一次的回答、具体哪几条不对一起发回去。

### 程序比模型说了算的几处（方案只说了"闸门由程序重算"，下面是这次定的，结果的 `ai.overrides` 逐条写）

- 趋势和摆动点结构不一致：不出计划，也不重问（一致性检查是四档都一样的硬规则，方案 8.2；趋势是模型的判断，程序不改它）。
- 把握度用模型的和程序的两者中低的：模型可以更谨慎，不能更激进。
- 风险事件：程序查出的一条不少，模型只能加。
- 交易者方程的盈亏比用模型的和程序按同一个形态算的两者中小的：形态统计的胜率是按程序的止损、止盈量出来的。
- 闸门二到五（盈亏比、证据、仓位、这一档倾向认不认这个入场形态）程序重算，不过就把 `action` 降下来、写明原因，
  极度激进另给草案（`draft.source = "ai"`）；`trade` 时引用的证据里补上闸门三实际依据的那条。
- 模型自己给观察 / 不做：闸门二到四照程序的计划走一遍给人看，第五道换成"模型的结论是……"，结论用模型的。
- 预测没过核对算"软"问题：前两次照样重问，第三次接受诊断，预测那一块换成按历史数的，notes 里写明。
- 模型明说不答（`stop = refusal`）不重问，直接降级。

### 返回里新加的（界面要跟）

- `mode`：`ai` / `ai_degraded`。降级时 notes 第二条是"AI 模式没用上：原因。下面是程序模式的结果"。
- `usage`：`{input_tokens, output_tokens, model, provider, calls}`，程序模式是 null；降级时是已经用掉的，一次没调成是 null。
- `ai`：`{model, provider, stages, confidence_used, proposal, overrides, program}`；`stages` 每项 `{stage, attempts: [{attempt, problems}]}`
  或 `{stage, skipped}`；`program` 是程序自己的结论（趋势、周期位置、把握度、action、方向、入场方式、理由），方便对照。
  降级时是 `{model, provider, stages, reason}`。核对记录里的措辞问题把那几个词遮成 ×（重问时发给模型的是原文）。
- `plan.source = "ai"`（程序模式的 plan 没有这一项），`plan.basis` 的四句写的是模型给的价和程序的参考。
- `previous.prediction.*.method`；`GET /api/pa/predictions/stats` 多一块 `ai`（没有模型给的预测时是 null）。
  预测表的主键是"股票 + 周期 + 日期 + 哪一块 + method"，同一天换了模型再分析，模型给的那份以最后一次为准。
- `meta.fields` 加了 `mode`、`usage`、`ai_overrides`，`meta.limits` 加了一条 AI 模式的。

### 数字

每阶段最多问 3 次；每次最多等 120 秒，一次分析总共最多 300 秒（到点降级）；回答上限 4000 token（只在 Anthropic 格式里发，
OpenAI 兼容格式用服务商默认的，原因见 `oneshot`）。量过：程序模式这一遍 0.12 秒，模拟服务一来一回几十毫秒。

### 没做到的、要知道的

- 只对本地模拟服务测过，没和真实服务商联调过。
- 调用出错的那次（比如回答是空的）用掉的 token 不在结果的 `usage` 里（`oneshot` 出错时不返回用量）；助手模块的用量账本里有。
- 400 报错时 `wire` 会去掉 `stream_options` 再试一次，所以一次失败的调用可能是 2 个请求。
- 核对模型的回答时程序自己出了错（不该有，但模型的回答是外来的输入）：记日志，给程序模式的结果，原因写"核对模型的回答时程序出错"。
- 12-09 跑测试时这台 Mac 的负载在 100 以上（别的项目在训练），`test_pa_ai.py` 墙钟时间十几分钟，不是卡住了。

## 分钟周期（2026-12-09 早上，方案 8.4）

方案 8.4 说分钟 K 线等数据层接上再加；tx-market 的 `ds.get_minute_bars` 已经有了（它的记录第 4 节写着"给图表、价格行为用"），
所以接上。测试 `tests/test_pa_intraday.py`（合成的分钟 K，不联网）。下面是这次自己定的（夜里没问用户，发给 leader 了，不对就改）：

- **周期**：5、15、30、60 分钟（`pipeline.INTRADAY`；别名 5min、m5、1h 这类）。1 分钟不做：只有 A 股有，只取得到一天多。
- **取数**：`ds.get_minute_bars(final_only=True)`，只用走完、定下来的（走完再过 2 分钟；收盘那根要到 A 股 15:35、港股美股 16:20，
  规则在 tx-market 那边）。能取到的只有最近一段：A 股最多 320 根、港股最近 5 个交易日（开高低由分时合成，`approx`）、美股约 1000 根。
  不够 80 根（港股的 30、60 分钟）就报错，提示换短一点的周期。日 K 照旧取 8 年，给三个自有策略和最小价位用。
- **不复权**：分钟 K 是不复权价。日 K 的除权事件（`hist.events`）落在这一段里的话，只用最后一次除权那天起的（`minute_frame`）；
  复权数据没取到（degraded）时认不出，结果里写明。
- **时刻标签**：`features/kline.bar_labels` 一套，分钟线写到分钟（"2026-12-09 10:35"，这根走完的时刻，当地时间）；
  as_of、关键位的名字、事后跟踪、预测对答案都用它，日线的样子不变。证据编号只留数字（`ev_202612091035_004`），
  `diagnosis_ref` 里的空格换成下划线、去掉冒号；诊断里的 as_of 是这根走完的时刻（带时区）。
- **T+1**：A 股分钟线上当天买的当天不能卖，按交易日算：成交那天剩下的几根都不检查止损止盈，最早下一个交易日的第一根；
  拿满 20 根到期那根还在当天的，推到下一个交易日的第一根收盘（`stats.simulate(days=)`）。港股、美股 T+0。
  测试里逐笔核对过 A 股分钟线上没有一笔是成交当天出场的，美股有。
- **证据**：只有单只的。股票池统计只有日线、周线、月线（数据仓只存日线），分钟周期不去问、写一句说明（`PoolStats.lookup` 也不接）。
  样本外只有几十根，形态统计多半到不了 30 笔，闸门三过不了就只给观察——这是如实的结果，没为分钟线放宽门槛。
  **不年化**：样本外只有几个交易日，从几天外推到一年没有意义，`annualized_pct` 填 0、`detail.annualized` 写明
  （证据的结构要求这一项是数，没改结构；价格行为页和给助手的精简版本来就不显示年化）。最大回撤照算。
- **接口**：`/api/pa/meta` 的 `timeframes` 不动（页面的 K 线图现在按 `/api/history` 画日周月，分钟周期要改取
  `/api/market/minute-bars`），另给 `intraday_timeframes`、`intraday_note`，界面接好了再显示；两个助手工具、MCP 的 timeframe 枚举
  已经带上分钟周期。预测命中率按周期分开记。
- **真实行情核对过一次**（2026-12-09 早上 6:40，提交 `d3e4492` 以后，临时数据目录，脚本没进仓库；每个市场一只，A 股只取了一次复权日 K）：
  - 贵州茅台 5 分钟：320 根，2026-11-30 10:55 ~ 12-08 15:00，腾讯 `mkline`；as_of「截至 2026-12-08（周二）15:00 走完的那根 5 分钟 K」；
    极度激进下逐笔 19 笔，成交当天出场的 0 笔（T+1 对）。
  - 腾讯控股 15 分钟：110 根，12-02 09:45 ~ 12-08 16:00，五日分时合成（`approx`），结果里有"开高低比真实的窄"那条。
  - 苹果 5 分钟：1023 根，11-18 12:25 ~ 12-08 16:00，新浪美股分钟线。
  - 三只这一刻都是观察（最后一根没认出入场形态），所以没有形态统计那条证据；这条路径只在合成数据上测过。
    做完以后 `fqkline`（`sh600036`）仍回 200。
- **没验到的**：分钟周期在价格行为页上还没有入口（`timeframes` 没动，等界面会话接）；有入场形态时的分钟线证据只在合成数据上看过。

## 逐字检查补全（2026-12-09 早上，方案第 3 节）

方案第 3 节：新加的工具说明、提示词、接口返回的文字都要过逐字检查（`tests/test_tools_screen_signals.py` 的
`_no_recommending`：没有"建议买入 / 建议卖出 / 目标价 / 必涨 / 稳赚"，"推荐"前面只能是"不是""不当"）。
之前已经查了：价格行为的 meta、提示词、两个工具、程序模式的结果和精简版（`test_pa_api.test_words`），
AI 模式的提示词和发给模型的话（`test_pa_ai.test_prompts_keep_the_wording_rules`），MCP 的说明（`test_agent_api.test_words`）。
这次补上三处：

- 股票池那条证据（标签、说明、局限、数据来源）和四种提示（在后台算、没下载、读出错、没算出来）：
  `test_pa_pool.test_pool_texts_keep_the_wording_rules`。
- AI 模式返回的结果和给助手的精简版，十种情形（两阶段都过、盈亏比不够、盈亏比比程序高、补上依据、仓位超上限、模型不做、
  闸门一没过、信心取低的、两个阶段各一种降级）：`test_pa_ai.test_results_keep_the_wording_rules`。
- 真实应用里工具目录列出的每个工具（共用的 16 个和各模块报的）、MCP 的 `tools/list`：
  `test_agent_api.test_every_listed_tool_keeps_the_wording_rules`。它也管别的模块报的工具说明，挂了先看是谁的文字，告诉它的主人。

核对过管用：临时往免责声明和价格行为工具的说明里塞"目标价"，三条都挂。

## 研究页（2026-12-09，方案第 2 节"量化"、8.5、8.7、8.9 里研究模块的部分）

leader 12-09 派的：后端 `server/research` 是 tx-quant 的（接口表 `docs/tx-quant-notes.md`），页面没人排得上，归这里。
页面的规矩照 `docs/terminal-ui-notes.md`（外壳、令牌、ui.js 的通用件、模块页怎么登记）。

### 文件

- `web/js/quant/`：`view.js`（外框：标题、各栏的标签行、纪律那段、按需加载各栏）、`api.js`（接口表、口令、等任务做完、下载文件）、
  `common.js`（格式化、表单、面板、表格、检查结果、出错的样子、任务框、"在笔记本中打开"、存进成果库）、每栏一个文件
  （`data.js` 数据仓、`factor.js` 因子、`model.js` 模型、`alloc.js` 资产配置、`backtest.js` 策略回测……）。`web/css/quant.css`。
- 几栏共用的：`charts.js`（折线图用行情页同一个图表库和同一套颜色令牌，画到看得见才画；热力图、横条、相关系数表是 HTML）、
  `forms.js`（打分的两种写法：公式 / Python 代码，模板、检查写法、在合成数据上试跑；评估设置；模型的特征和训练设置）、
  `results.js`（因子和模型共用的结果页）、`colabui.js`（导出到 Colab 以后的卡片、导回结果的按钮）。
- 共用文件里只加了自己的行：`registry.js` 的 MODULES 一行（id `quant`，名字「研究」，要后端有 `research` 功能，iPhone 版的后端
  没有；不进窄屏标签栏），`ui.js` 的 ICONS 一个 `quant`（烧瓶）。和 tx-chart、tx-market 加自己那行的做法一样，加之前告诉了界面会话。
- 测试 `tests/test_quant_pages.py`：页面脚本里的字逐个过"不荐股"的检查；纪律那两句从 meta 取、页面没另写；
  `api.js` 里每个接口（方法 + 路径）在后端真的有（只挂 research、runtime 两个模块造一个应用比对路由）。

### 定下来的

- **路由**：`#/quant/<栏>[/<参数>]`，页内位置都写进地址（数据仓里看哪个池 `#/quant/data/<池>`），能直接链接、刷新后还在。
  每栏是一个"部分"，第一次打开才加载那栏的脚本，切走时留着（跑着的任务接着跟）。
- **名字叫「研究」**：后端导回 Colab 结果的提示写的是"回到看盘助手的「研究」页"（`IMPORT_HINT`），跟它一致。
- **纪律那段**放在页头下面，每一栏都看得到；两句话从 `GET meta` 的 `disclaimer`、`conclusion` 取，不在前端另写。
- **口令**：要不要口令由后端定（只有跑 Python 代码的几个接口要），页面一律带上 `X-Runtime-Token`（`GET /api/runtime/token` 领的，
  服务重启后作废，碰到 `code: "token"` 重领一次再试）。导出 CSV 也用带口令的 fetch 取，再存成文件，不直接开链接。
- **表格**：`table.data` 默认除第一列外都靠右（给数字），研究页的文字列（名称、来源、状态）加 `text` 类靠左。
- **因子和模型用同一个结果页**（`results.signalResult`）：概要、及格线、累计 IC、分层净值和各层年化、多空和换手、逐年、衰减、
  某一天的排名、说明；模型多一块"每次训练"（最新的在上，12 次）。换手画的是滚动平均（窗口 max(4, 250 ÷ 持有天数)，大约一年的
  调整次数），每次的换手太密看不出东西。及格线的值按项写（t 值、比例、只数、倍数），后端给的是裸数。
- **数据行**（池名 · 区间 · 只数 · 数据指纹）的只数取这次真的用到的：`settings.symbols` → `settings.assets` → `data.symbols`
  （资产配置只选了 6 只时，池子有 16 只，写 16 会误导）。
- **看上一次的结果**：先找同一个池最近的一次，没有再找任何池的；读回来以后表单也按那次的设置填好。**跑着的任务**：切走再回来、
  刷新页面以后，同一类还在排队或在跑的任务接着跟（`common.attachRunning`，读 `GET jobs?kind=`）。
- **模型在哪儿训练**：本机 / Colab 两个选项，选过的记在本机；多层感知机只能 Colab（后端也只收 Colab），切到它时按钮自动变成
  "导出到 Colab"。导出以后的卡片：下载笔记本和数据包（带口令取再存）、导回结果、在 Colab 里怎么打开（`GET colab` 的 `how`）、
  "还没在真的 Colab 上跑过"（`not_run_on_colab`）、这次带了什么、三个指纹。这些字都是后端给的。
- **资产配置**：参加的股票不选 = 整个池（后端最多 100 只）；单只上限页面上用 %，发给后端时换成小数；相关系数表只写代码
  （去掉 .SH 这类后缀，完整代码在悬停提示里），对角线空着，负相关用另一种颜色。
- **策略回测的打分**来自因子或模型。因子用同一个打分编辑器（公式 / Python 代码；代码只定义 `weights` 直接给目标仓位时，
  挑股票、分权重的几格收起来并说明为什么不用）；模型用同一个模型编辑器，另加"模型预测之后几天"（`signal.horizon`），
  `signal.execution` 跟回测的成交方式一致。用模型打分的能导出到 Colab（`what: backtest`），深度学习模板只能 Colab。
- **回测报告的 11 部分**照后端（概要、净值和回撤、分期收益、滚动指标、仓位、交易、委托、各只股票、成本和容量、危机时段、设置），
  顶上一排目录（ui.js 的 `toc`）点了滚到那一部分。策略和两个基准同一张表；"两个基准不算成本"写在净值图的说明里。
  委托、交易明细后端只给最近 1000 笔，多的写明"全部的用导出"。设置那块一行一项（`kv(…, {long: true})`，`.kv` 的三列放不下公式）。
- **别的栏拿「策略回测」里填的那组当底**（参数扫描、稳健性检查、留出期验证），不另做一份表单：`ctx.load(栏)` 先把那一栏造出来
  （不显示），再调它的 `readSpec()` / `loadSpec()`。回测结果的更多菜单里"拿这组参数去扫描 / 做稳健性检查 / 在留出期上验证"
  先把这次的规格填回表单再跳过去；那几栏还没有时菜单里不出现（`ctx.has`）。

### 验过的（临时实例 8020，临时数据目录，合成数据：A 股 16 只、美股 24 只）

- 数据仓：池子列表、点名字看每只、更多菜单（看每只、更新、导出收盘价、删掉）、导出字段的下拉、表单（目录里的 7 个池、自己列几只）；
  空着代码点下载，页面先拦下来提示"先在「代码」里填几只"（后端对空名单回的是"没有这个股票池"，不好懂）。
  三个导出接口用 curl 核对过（`export/panel` 收盘价和复权因子、`export/bars`），文件名和 CSV 开头的说明行都对；
  浏览器面板里没真的点下载（会往这台电脑的下载文件夹里存文件）。
- 宽屏深色、宽屏浅色、手机宽度（375）深色看过。真的去数据源下载一个池留到最后（只取几只美股）。
- 因子：公式跑一次，图、某一天的排名、看上一次的结果都点过；运行环境关着时"在笔记本中打开"出的提示；Python 代码的"检查写法"
  （不用开运行环境）和"试跑"被运行环境的门槛拦下时的提示。模型：本机岭回归跑一次；导出到 Colab 出卡片；切到多层感知机时
  自动改成 Colab。资产配置：6 只、5 种办法跑一次。三栏在 1440 宽浅色、375 宽深浅两色下看过，没有横向撑出屏幕的。
- 策略回测：公式跑一次（A 股 16 只、持有 5 只），11 部分都出来了；目录跳转、"看上一次的结果"（表单照那次的规格读回）、
  切到模型 + Colab 出导出卡片（没在本机训练）。五种 CSV（净值、每月、交易、委托、各只股票）用 curl 核对过。1440 宽浅色、375 宽深色看过。

## 参考了 Talyx 的什么

只读了 TalyxTerminal（Apache-2.0）的 `docs/architecture.md`（`gh api` 读的，没有克隆、没有看代码），用到的是做法，代码是按这个项目自己的结构写的：

- "一份工具目录，内部和外部的 AI 用同一份"；副作用标签要如实（它有 read、write、delete、code、external、funds 六种，
  这里六种都定义了，funds 没有工具用）；外部 AI 经 MCP 接入时，标签转成 MCP 的工具注解，改东西的和助手走同一套批准。
- 调用记录和业务数据分开存，记开始、结束、来源、结果摘要，留 30 天。
- 给 AI 的每个回答最多 2 万字符的紧凑 JSON，超了报错让调用方分页，不截断。
- 来源在入口处盖章（助手 / 外部），下游改不了。

第一部分（价格行为）、第三部分（AI 模式）没有参考 Talyx。
