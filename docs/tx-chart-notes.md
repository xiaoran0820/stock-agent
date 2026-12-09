# 图表模块（tx-chart）笔记

会话 tx-chart，2026-12-08 晚到 12-09 早上。方案见 `docs/terminal-plan.md` 8.5、8.7。照 TalyxTerminal（Apache-2.0）的
Chart 模块做的看盘工作台：后端 `stockagent/server/chart/`，页面 `stockagent/web/js/chart/` + `stockagent/web/css/chart.css`，
数据存在 `data_dir/chart.db`。**没有任何交易能力**：警报只提醒，图上也不能下单（Talyx 的图表也没有）；给人看的文字
只说"按写明的规则""符合条件""提醒"，不出现推荐、买卖建议、目标价。iPhone 版（Swift 后端）这一轮不搬。

提交（按时间）：41ecf04、a87c8a4、35a7c95、8c192d9（后端四块）→ 3770eff（页面）→ 470efdb（接上行情模块录的分笔）→
e5f382f、3f27809、ecdf0ce（页面里逐项点过以后修的）→ bce5364（警报经注册表取录到的分笔）→ 514af67（Python 指标缺包时指到装包）→ 7730d86（这份笔记）→
5512beb（宽屏工作区）→ 12-09 白天 leader 要补齐的六项（第 7 节原来列的"没做的"）：4a3ae42（加密货币的图）→ 89d42fa（交易时段成交量分布）→ 5121f43（导出 Parquet）→ ec1d20b（Python 指标当警报和扫一遍的条件）→ 热力图接加密货币录的盘口那一次 → ……

## 1. 做了什么

- **工作台**（`#/chart/<代码>`）：上面一条工具栏（周期、图表类型、指标、对比、回放、布局、模板、盘口、扫一遍、截图、导出），
  左边一列画线工具，底下一排时间范围（1 月 ~ 全部）；1、2、4、6、8 格图，三种联动可以分别开关：同步股票、同步十字线、
  同步时间范围。布局（几格、每格的股票周期类型指标）存在 `chart.db`，改了 800 毫秒后存，关页面时（`pagehide`）用
  `keepalive` 再存一次。
- **宽屏工作区里**（界面会话 9bcac8a，约定在 `docs/terminal-ui-notes.md` 1.3）：量宽度用 `app.stageWidth(this.el)`（量图表
  所在的那一块）；高度用 `var(--stage-h, 100dvh)`（面板里是那一块的高，宽的时候整块正好占满，窄面板每格 62% 面板高）；挂在
  document 上的快捷键（Esc、Delete、撤销重做、回放的方向键和空格）先问 `app.isFocused(this.el)`；标签看不见时 `hide()` 停掉
  定时刷新（取警报记录的轮询不停：触发了照样弹提示），回来 `show(上次的参数, true)` 不重新取数。`#/chart/alert` 是一次性的：
  只在地址就是它时打开警报，打开后用 `location.replace` 换回 `#/chart`（不多一条历史），不然工作区会把它记成面板的参数，
  每次切回这个标签、重开软件都再弹一次。
- **周期**：日、周、月，1 / 5 / 15 / 30 / 60 分钟。只画定下来的 K 线加盘中这一根；周线、月线由日线合成。
- **加密货币**（12-09）：对 USDT 的交易对（`BTCUSDT`）在搜索框里输了回车就换过去（股票搜索里搜不到交易对）。数据层只认股票，
  交易对由图表这边认（`bars.resolve` / `crypto_symbol`，规矩同行情模块的 `data/crypto.py`：去掉稳定币和杠杆代币）；K 线取
  币安现货（不要密钥），按 UTC 划分，日线记开始那天、分钟线记结束的时刻，最后一根没走完就是"还没定下来"，不复权，只有最近
  1000 根（周线、月线由最近 1000 天合成），回放只用走完的。价格的位数按币价留 5 位有效数字（BTC 0.01、XRP 0.0001，和币安的
  最小变动价位一样），页面小数位跟着走。足迹图、Delta、CVD 用行情模块录的币安归集成交（主动买 / 主动卖，没有中性盘），按 UTC
  对齐（日线 `open_time` 那天、分钟线结束的 `ts`）；警报（含足迹图条件）不走股票的批量行情，用币安 K 线的最后一根判断，同一个
  交易对 25 秒内只取一次；盘口梯用币安深度前 20 档。Talyx 本来就是加密货币起家，图表的这些功能都认交易对。
- **16 种图表类型**：蜡烛、空心蜡烛、美国线、折线、带点折线、阶梯线、面积、基准线、柱状、平均 K 线、砖形、卡吉、点数、
  新价线、范围线、成交量足迹图。不按时间的五种由后端换算（`charttypes.py`）。
- **指标库 48 个**（均线 7、通道 3、趋势 5、摆动 17、波动 4、成交量 10、订单流 2），算在后端，前端只画；每个指标写明口径
  （通达信有同名的照通达信，和行情页是同一套）。一格最多 24 个。任何一根的值只用那根及以前的数据，回放截断后算的和全量
  算再截断的一样（有测试）。
- **交易时段成交量分布**（SVP，12-09）：照 Talyx 的 `session_volume_profile.py`（它照 TradingView）：每个交易日一个分布，
  量从更小周期的 K 线摊（每根小 K 线按最高最低和各价位格的重叠分，收盘 ≥ 开盘记阳线量），从当天第一根画起、最长占当天宽度
  的 70%，价值区里的格子深一些，控制点一条虚线横贯当天；价位格数 24、价值区 70%，摊量的周期可以自己选。自动选的周期照
  TradingView：1~15 分钟的图用 1 分钟线、30 分钟用 5 分钟、60 分钟用 15 分钟（TradingView 用 10 分钟，这里没有 10 分钟线，
  15 分钟线盖住的天数也比 5 分钟多）、日线及以上用 60 分钟线且每根 K 线自己一段（和 Talyx 一样）。分钟 K 线只有最近几百根：
  分钟线的图上没有小周期数据的那几根用它自己摊，日线上那些天不画，图例写"几根没画"、鼠标停上去说清楚。前复权的日线上，
  60 分钟线乘那一天的复权比例（前复权收盘 ÷ 不复权收盘）换到同一个口径（`bars.intrabars`）。加密货币按 UTC 分日（0:00 结束
  的那根算前一天）。
- **自己写指标**：通达信式的公式语言（`formula.py`，自己解析、白名单求值，不用 eval，最长 4000 字、最多 12 条输出）；
  用 Python 写（经运行环境 tx-runtime 的工作进程跑，30 秒上限，和运行环境自己的接口同一个门槛：只认本机、核对来源、带口令；
  页面上写明"代码以你的用户身份和权限运行，没有沙箱……"；import 了没装的包时，出错的说明里指到「运行环境 → 装包」，
  照 `docs/tx-runtime-notes.md` 9.2）。
- **画线 13 种**：趋势线、射线、直线、水平线、水平射线、竖线、平行通道、矩形、斐波那契回撤、文字、量尺、成交量分布（选定区间）、
  箭头。按"股票 × 周期"存，撤销 / 重做 100 步，一层最多 500 条；触屏上能画（390 宽验过）。
- **警报**：1~5 个条件同时满足就提醒。条件左右可以是价格、数值、画的线、指标的某条线、公式、Python 指标、涨跌幅、成交量、
  量比、足迹图连续失衡；运算 13 种（穿过、上穿、下穿、大于、小于、进入 / 离开 / 在通道里 / 在通道外、N 根里涨跌多少、涨跌百分之几）；
  频率 4 种（只一次、每根最多一次、K 线收盘时、每次满足但最多每分钟一次）；可设到期。每 30 秒查一次，只在软件开着时查、
  关着的那段不补；触发时先写日志（留 90 天）再发 `chart.alert_fired` 事件，页面弹提示、响一声。
  Python 指标当条件（12-09，leader 定的四条，方案 8.10）：只有用户在页面上建的才行，助手的 `chart_create_alert`、`chart_scan`
  不收；只能选「K 线收盘时」，每根收盘在运行环境里算一次（`docs/tx-runtime-notes.md` 9.2），每次最多 10 秒，超时、出错都算
  这根没判断，不再重试，下一根收盘再算；运行环境关着时不判断，"上次没判断成"那一行写明原因；别的设备建的（警报里记
  `remote: true`）照运行环境的「允许别的设备使用」走，那个开关关了就不判断。扫一遍也认，每只算一次，一遍合起来最多 60 秒。
- **回放**：在图上点一根开始，前进、后退（← →）、播放、暂停、结束；"往后还有几根"由后端算（`replay.left`）。
- **对比**（最多 5 只，按百分比叠加）、**模板**（图表类型 + 指标 + 样式）、**截图**（几格图拼成一张 PNG）、
  **导出**（CSV、JSON、Parquet，含指标列）、**图上标记**（分红除权、笔记、策略信号、财报、解禁）、**按条件扫一遍**（自选股或给定的
  最多 30 只，在最新一根定下来的 K 线上判断）、**盘口**（A 股五档）和画在价格轴里的**盘口梯**、**笔记**。
- **订单流**：足迹图（格子里显示 买 × 卖 / Delta / 成交量分布 / Delta 分布；POC、70% 价值区、斜着比的失衡、连续失衡）、
  Delta 和 CVD（没有分笔的 K 线推算，推算的画淡一些）、流动性热力图（加密货币用行情模块录的盘口快照；A 股、港股没有，别的只有示例数据，见第 7 节）、订单流的警报条件。
- **给助手的工具**：读指标、看警报、设警报、看画的线、扫一遍（见 3.2）。

## 2. 文件

| 文件 | 做什么 |
| --- | --- |
| `server/chart/api.py` | `register(deps)`：路由、给助手的工具、警报的定时任务（`deps.scheduler`，30 秒） |
| `server/chart/bars.py` | 取 K 线、标出没定下来的那根、回放截断、分钟线 |
| `server/chart/library.py` | 指标库（`NOT_DONE` 是 Talyx 有而这里没做的） |
| `server/chart/charttypes.py` | 平均 K 线和五种不按时间的图 |
| `server/chart/formula.py` | 公式语言 |
| `server/chart/series.py` | `POST /api/chart/series` 的主体：K 线 + 指标 + 图表类型 + 足迹 + Python 指标 |
| `server/chart/alerts.py` | 警报：检查、描述、取数（`Feed`）、判断、定时引擎 |
| `server/chart/orderflow.py` | 足迹的合并 / POC / 价值区 / 失衡、Delta 推算、CVD、热力图、盘口梯、取录到的分笔（`Recorded`） |
| `server/chart/extras.py` | 对比、导出、标记、扫一遍、盘口、分时分布、区间成交量分布 |
| `server/chart/store.py` | `chart.db`：drawings、drawing_steps、alerts、alert_log、templates、notes、formulas、kv |
| `web/js/chart/view.js` | 工作台：工具栏、格子、联动、快捷键、回放条、警报轮询、截图 |
| `web/js/chart/pane.js` | 一格图：取数（含转发录到的分笔）、画图、图例、十字线读数 |
| `web/js/chart/panels.js` | 各个面板：指标、公式、对比、模板、警报、扫一遍、订单流、盘口、笔记 |
| `web/js/chart/layers.js` | 画在图里的几层：足迹、热力图、卡吉、点数、成交量分布、画线 |
| `web/js/chart/drawings.js` | 画线的几何和交互 |
| `web/js/chart/api.js`、`icons.js` | 接口封装、图标 |

另外 `web/js/registry.js` 里图表那一行、`ui.js` 的 ICONS 里一行图标是我加的。

## 3. 接口（别的会话要用的）

### 3.1 路由（都在 `/api/chart/` 下，写操作要带 `X-Requested-With: stockagent`）

- `GET meta`：指标目录、图表类型、周期、画线种类、警报的操作数 / 运算 / 频率、公式说明、Python 说明和示例、订单流的常数、
  上限、免责的话。`orderflow.alert_trades`：后台取不取得到行情模块录的分笔（见 3.4）。
- `POST series`：`{symbol, period, chart_type, chart_options, adjust, count, until, indicators, footprint, orderflow, visible}`
  → K 线、指标的线、足迹、提示。`until` 是回放截到哪天，返回的 `replay` 里有 `until / next / total / left`。
- 画线：`GET drawings?symbol&layer`、`GET drawings/all?symbol`、`POST drawings`（`{symbol, layer, base, ops}`，`base` 对不上回 409
  和当前的）、`POST drawings/undo`、`POST drawings/redo`。
- 警报：`GET alerts`、`POST alerts`、`PUT alerts/{id}`、`DELETE alerts/{id}`、`POST alerts/{id}/pause|resume`、
  `GET alerts/log?after&limit&alert_id`、`POST alerts/check`（马上查一遍）。建好、改好的返回里可能带 `warnings`（见 3.4）。
  条件里有 Python 指标时，`POST alerts`、`PUT alerts/{id}`、`POST alerts/{id}/resume`、`POST scan` 和运行环境自己的接口一个门槛
  （本机或允许了的设备、`Origin` 对得上、`X-Runtime-Token`，不过回 403 `{error, code}`）；建、改、恢复不要求运行环境开着
  （建好先不判断，返回里带 `python_notice: {text, link}`，关着时 `link` 是 `#/runtime/settings`），扫一遍马上要跑，要开着。
  `meta.alerts.python`：`{timeout, frequency, scan_seconds}`。
- 模板 `templates`、公式 `formulas`（`POST formulas/check` 只检查）、笔记 `notes`、布局 `layout`（PUT）。
- `POST compare`、`POST export?format=csv|json`、`GET markers`、`POST scan`、`GET orderbook`、`GET minute-distribution`、
  `POST profile`、`GET heatmap`、`GET dom`。

### 3.2 给助手和外部 AI 的工具（`register` 返回的 `tools`）

`chart_read_indicators`（read）、`chart_list_alerts`（read）、`chart_create_alert`（write，返回里可能有 `warnings`）、
`chart_read_drawings`（read）、`chart_scan`（read）。说明里都写了"只是提醒 / 符合条件不是推荐，不会下单"。
`chart_create_alert`、`chart_scan` 不收 Python 指标的条件（会跑代码，只能用户在页面上建；回"只能在页面上建"），工具的说明没改。

### 3.3 事件

警报触发时发 `chart.alert_fired`，内容就是那条触发记录：`id, alert_id, fired_at, symbol, stock, alert（名字）, message, price,
bar, period, frequency, conditions（每个条件的文字、成立没有、左右的值，可能带 note）, sound`，用到推算的 Delta / CVD 时还有
`notes`（一句话一条）。助手模块据此推送（tx-agent 的 `notify.py`）。

### 3.4 订单流的数据约定

A 股的分笔由行情模块（tx-market）录在本机、按 K 线聚合（`GET /api/market/orderflow/bars`，字段见 `docs/tx-market-notes.md`
第 5 节）。模块之间不互相 import，所以两条路：

- **画图**：页面（`pane.js` 的 `withRecorded`）先取 `/api/market/orderflow/bars?symbol&period&count&end&levels&step`，
  随请求带给图表后端（`orderflow.recorded`）。要价位分布（足迹图）时带 `levels=true`；用户自己填了价位步长才带 `step`。
- **警报、扫一遍**（后台算，没有页面）：经注册表调行情模块登记的只读工具 `market_orderflow_bars`（e759256），
  `deps.registry.read(…)`，在 `orderflow.Recorded` 里；参数和页面取的时候一样，返回也走同一个 `from_market`，所以
  **图上画的和警报算的是同一份数**。同样的参数 20 秒内只取一次；"这只在不在录"每次现取。
- 足迹图条件的价位步长：警报的操作数可以带 `step`。从图上建警报、而那一格正画着同一只同一周期的足迹图时，编辑框里预先填上
  图上当时的步长；不填就按图上同样的办法自动取（`orderflow.auto_step`：有数据的那几根高低差的中位数分 24 格，取好看的数）。
  自动取的时候警报看最近 600 根、图上看显示的那段，两边有数据的根不一样时可能差一档——要一模一样就填上步长。
- 没录到的怎么办（方案 8.7，leader 12-09 凌晨定）：
  - Delta、CVD：录到了的那根用真实分笔（收盘了的历史 K 线要录全，`coverage` 是 full；最后一根录到多少算多少），
    没录到的按更小周期的 K 线推算，再没有就按这根自己的涨跌估。警报的结果里写明：Delta 看最新这根是不是推算的，
    CVD 说累加的那一段里有几根是推算的；行情模块没起来时照样推算，并说是退回来的。
  - 足迹图连续失衡：那一根不算（`NaN`），抛错说明原因（没录过、最新这根没录全、分笔没取到、行情模块没起来），引擎把原因记在
    警报的 `state.error`，警报那一行显示"上次没判断成：……"，**不当成没触发**；下次判断成了就清掉。Talyx 的做法不一样：
    没有那根足迹时记 0（不触发），数据流断了才报 unavailable（`modules/chart/backend/orderflow_alerts.py`）。
  - 建警报时不替用户开始录：只调这一个只读工具。这只没在录的话，建好以后弹一个说明（留到用户点"知道了"），给"去录制"的入口
    （`#/board/sources`）。行情模块没起来时，足迹图的条件选不了（灰的，写着原因），后端也建不了。
- 数据层将来要是有自己的接口，也能直接用：`ds.get_orderflow_bars(sym, period, 第一根的日期键, 最后一根的日期键)` 返回
  `{step, side_kind: "bid_ask"|"aggressor", source, note, bars: [{date, buy, sell, levels: [[价, 主动买, 主动卖(, 中性)]], coverage?}]}`；
  `ds.get_book_snapshots(sym, 第一根, 最后一根)` 返回 `[{t, bids: [[价, 量]], asks: [[价, 量]]}]`。现在两个都没有。
- 推算 Delta 用的小周期：日线用 1 分钟、5 分钟、60 分钟（细的优先），60 分钟线用 5、1 分钟，30 / 15 / 5 分钟线用 1 分钟，
  周线月线用日线。A 股 1 分钟线只有最近一天半左右，所以日线再往后退到 60 分钟（Talyx 日线及以下用 5 分钟、1 分钟）。

### 3.5 要行情模块给的数据：资金费率、未平仓合约量、标记价和指数价（12-09 写给 tx-market）

Talyx 的三个内置指标都取它 Market 模块的永续合约数据：资金费率（`Funding Rate`：每次结算的费率 × 100，从这次结算起一直
画到下一次，正的一种颜色、负的另一种，0 有一条虚线）、未平仓合约量（`Open Interest`：每根 K 线里的 OI 画成蜡烛，比上一根
高一种颜色、低另一种；它的 Market 每 5 分钟记一个点）、期现基差（`Derivatives Basis`：100 × (标记价 − 指数价) ÷ 指数价，
画柱子，数据窗口里另给基差、标记价、指数价；只在同时有这两样的交易所上）。图表这边画副图，数据按模块的规矩归行情模块
（`stockagent/data/**`、`server/market/**`），经注册表的只读工具给（`effects` 只有 `["read"]`，图表用 `deps.registry.read`
调；没登记时图上写"行情模块还没给这项数据"）。**只用不要密钥的公开接口**；测试一律用替身。

建议的来源：币安 U 本位永续的公开行情（`fapi.binance.com`）——`GET /fapi/v1/fundingRate`（历史，一次最多 1000 条）、
`GET /futures/data/openInterestHist`（5m ~ 1d，只有最近 30 天，一次最多 500 条）、`GET /fapi/v1/markPriceKlines` 和
`GET /fapi/v1/indexPriceKlines`（一次最多 1500 根）。现货走的是 `data-api.binance.vision`，合约的接口在这台机器上连不连得上
要行情模块实测；连不上就照实说，别换要密钥的。交易对的写法和现货一样（`BTCUSDT`，`data/crypto.check_symbol` 的规矩），
指同名的 U 本位永续。时间一律 UTC。

| 工具 | 参数 | 返回（旧的在前） |
| --- | --- | --- |
| `market_funding_rates` | `symbol`；`count` 1~1000（默认 500）；`end` unix 秒（可选，默认现在） | `{symbol, venue, items: [{ts: 结算时刻 unix 秒, rate: 0.0001 这样的小数（不是百分数）, mark: 结算时的标记价或 null}], source, notes}` |
| `market_open_interest` | `symbol`；`period` 分钟：5、15、30、60、240、1440；`count` 1~500（默认 500）；`end` | `{symbol, period, unit: "BTC"（基础币）, items: [{ts: 这个点的时刻 unix 秒, oi: 张数折成基础币, value: 折成 USDT}], source, notes}` |
| `market_mark_index` | `symbol`；`period` 分钟：1、5、15、30、60、240、1440；`count` 1~1500（默认 500）；`end` | `{symbol, period, items: [{open_time: 这根开始的毫秒, mark: 标记价 K 线的收盘, index: 指数价 K 线的收盘}], last_final: 最后一根走完没有, source, notes}` |

参数不对抛 `ValueError`（文字给人看），取不到抛数据层的 `DataError`，和 `market_orderflow_bars` 一样。图表这边的对法：
资金费率按结算时刻放进它所在的那根 K 线、往后一直画到下一次结算；OI 的点放进各自所在的那根 K 线，取开高低收画蜡烛
（分钟线的图用 5 分钟的点，60 分钟用 15 分钟，日线用 60 分钟，点数不够时少画几根，写明只有最近 30 天）；标记价 / 指数价
按 `open_time` 对 K 线（日线是开始那天、分钟线是结束减一个周期）。

流动性热力图（加密货币）不用另给：行情模块已经在录盘口快照（`GET /api/market/orderflow/books`，每分钟一次、前 50 档）。
12-09 接上了：页面直接取（`pane.js` 的 `loadBooks`，和转发录到的分笔一样，模块之间不互相 import），取够这一段 K 线要的张数、
最多 1440 张（一天），按时刻归到 K 线（`booksToSnaps`：分钟线归到第一根结束时刻不早于它的，日线以上归到第一根日期不早于
那天的，UTC），再照原来的画法画（同一根里挤不下就合并、每档留最大的）。图下写明来源、档数、从几点起有；这个交易对没录
时说去「看板 → 数据源」录（「加密货币连盘口一起录」要开着）。行情模块没起来、回了错时照旧问图表后端，后端说取不到、能看示例。

## 4. 参考了 Talyx 的什么

只用 `gh api repos/TalyxTerminal/TalyxTerminal/contents/<路径>` 读，没有克隆、没有下载压缩包。**没有整段搬代码**：
下面的做法和常数照着取，代码都是这里用 Python / 原生 JS 重写的，所以文件开头没有加 Apache-2.0 的头，只在注释里写了出处。

| 读的文件 | 取了什么 |
| --- | --- |
| `modules/chart/README.md` | 模块有哪些功能：图表类型、指标、画线、警报、回放、多图联动、对比、模板、导出；不按时间的图的规矩 |
| `modules/chart/backend/builtin/`（44 个脚本） | 内置指标的清单和定义；还没做的在 `library.NOT_DONE`（资金费率、未平仓合约量、期现基差要行情模块给币安合约的数据，见第 7 节） |
| `modules/chart/backend/builtin/session_volume_profile.py`、`modules/chart/backend/pine/volume_profile.py` | 交易时段成交量分布：每天一段（`timeframe.change("D")`）、小 K 线的量按重叠摊、阳线 / 阴线量、控制点（量最大一格，一样大取第一格）、价值区（往量大的一边扩，一样大往上）、从当天开始画、宽 70%、价值区透明度深一档、控制点线横贯当天、24 格 / 70%；小周期的选法 `lower_timeframe`（TradingView 的规则） |
| `modules/chart/backend/exports.py` | 导出 Parquet 用 pyarrow：`pa.table({列: pa.array(值, 类型)})`，时间列 int64、其余 float64，媒体类型 `application/vnd.apache.parquet`（这里日期按文字，和 CSV 一样） |
| `modules/chart/backend/projection.py` | 砖形、卡吉、点数、新价线、范围线的换算（格子没填时取 ATR(14)、高低价的走法） |
| `modules/chart/backend/alert_rules.py` | 警报的操作数和运算；"穿过"要有上一次的值，刚建好的第一次检查只记值不提醒 |
| `modules/chart/backend/orderflow.py` | Delta = 主动买 − 主动卖；没有逐笔时用小周期推算、再没有用这根自己的涨跌（`_bar_polarity_delta`）；CVD 遇到空的那根照旧往下接 |
| `modules/chart/backend/orderflow_alerts.py` | 足迹图的警报条件（连续失衡、按价位步长订阅）；没有足迹时它记 0，这里改成"不算并说明"（见 3.4） |
| `modules/chart/frontend/engine/footprintAggregation.ts` | 按步长合并、POC 的取法（一样大取离中间近的、再取价低的）、70% 价值区（往量大的一边扩）、斜着比的失衡、连续失衡；"好看"的步长（2、3、4、5、6、8、10 倍，再大取 1、2、2.5、4、5 × 10 的幂）；一次最多 600 根 |
| `modules/chart/frontend/engine/footprintPrimitive.ts`、`footprintLayout.ts` | 画法的常数：每根宽过 18 像素才画格子；一格不到 7 像素只画色块，13 像素以上、半边 22 像素以上才写数；自动步长让一格至少 15 像素；失衡加底色、连续失衡在外侧画竖线、POC 描边、价值区画细线 |
| `modules/chart/frontend/engine/heatmapPrimitive.ts`、`orderFlowPrimitives.ts` | 热力图一列最窄 2 像素，挤不下时同一根里的快照合并、每档留最大的（keep peak）；三段冷到暖的颜色（这里用数据色 series-1 → 3） |

另外照 Talyx 的取舍：港股、周线月线不出足迹图；A 股、港股不出流动性热力图（公开的免费接口没有逐档盘口快照）；图上不能下单。

## 5. 夜里自己定的默认值和取舍

- 足迹图：失衡倍数 3、连续 3 格；一根最多 400 格（太细时报错让人调大步长）；没有 `coverage` 的数据（将来的数据层）里，
  收盘了的历史 K 线录到的成交盖住的价格范围不到 35%、量也不到 30% 时算不完整、按蜡烛画。
- 警报：30 秒查一次；"每次满足"最多每分钟一次；定下来的日 K 每只每个交易日只取一次（收盘定下来以后再取一次），取失败 5 分钟内
  不再试；分钟周期的警报逐只取分钟 K 线，一分钟最多一次；只在行情变了或者多了一根定下来的 K 线时判断（休市时不对着不动的价格
  反复提醒）。录到的分笔 20 秒内同样的参数只取一次。
- 警报的描述：线名里已经有指标名的不再重复（"RSI6 下穿 30"，不写"RSI RSI6"；"MACD DIF"照旧）。
- 选足迹图当条件时，右边要是还停在股价、运算是"上穿"，自动换成"大于 0"（数的是段数）。
- 上限：一层画线 500 条、警报 200 个、模板 100 个、公式 200 个、笔记 2000 条、布局 60 KB、对比 5 只、扫一遍 30 只。
- 导出 Parquet（12-09）：安装包里不加 pyarrow。跑服务的 Python import 得到就在服务里写；import 不到就借运行环境的工作进程
  （用户在「运行环境 → 装包」里装的包只在那里 import 得到），和运行环境自己的接口一个门槛（`rt.check`：本机或允许了的设备、
  核对来源、带口令），代码是写死的一小段（`extras.PARQUET_CODE`），60 秒上限；哪里都没有时回 409 `{error, code: "pyarrow",
  link}`，页面弹一个说明，按钮一步过去（运行环境没开 → `#/runtime/settings`；开了没装 → `#/runtime/packages`；安装包版装不了包，
  只说改导 CSV），另有「改成导出 CSV」。列的类型照 Talyx 的 `exports.py`：数值列 float64（空值 null），日期是文字（和 CSV 一样）；
  股票、周期、复权、说明放进文件的 schema 元数据。

- Python 指标当警报条件的几个数和做法（12-09）：每次判断最多 10 秒（`alerts.PY_TIMEOUT`；一次性运行有预热好的进程，几十毫秒
  就起来，见 9.2）；扫一遍一遍合起来最多 60 秒（`extras.SCAN_PY_SECONDS`，30 只每只最多 10 秒会让请求挂 5 分钟）。
  超时之外，代码出错、线名不对、结果长度不对也算这根没判断、不重试——再跑一遍还是一样，每 30 秒白起一个进程；运行环境关着、
  别的设备不许用这类"现在跑不了"的，不取数，下一轮（30 秒后）再看，打开以后当根就判断。只能选「K 线收盘时」：照 9.2，
  不跟着每次行情跳动跑（盘中那根的值也会变，和图上收盘后的对不上）。警报里存一份代码（和公式一样，之后改了指标，建好的警报
  不跟着变）。线的名字手填（result 是 dict / DataFrame 时有几条线，存下来的 Python 指标不知道有哪几条），不填用第一条，
  名字对不上的那根记成没判断并列出有哪几条。恢复一条暂停的 Python 警报也要过门槛（又要开始跑代码了）；是不是别的设备建的
  只看建、改的那次。

## 6. 验证

- **测试**：`tests/test_chart_*.py` 九个文件，图表的测试全过（不联网，行情全是替身）。这一轮加的：警报经注册表取分笔，和图上的
  足迹图算出同样的段数（自动步长、填了步长都比）、收盘了没录全的那根不算、没录过 / 最新这根没录 / 行情模块没起来 / 行情模块
  报错各自的说明、定时检查里记下原因再清掉、Delta / CVD 推算的说明进触发记录、取数的缓存、工具不是只读的不让调；接口上
  `alert_trades`、建好后的 `warnings`、行情模块没起来时建不了（注册表换成替身，和行情模块现在登记了什么无关）。
- **页面**：每次都在临时实例里验（端口 8040、`STOCKAGENT_DATA_DIR` 指向临时目录，没碰 8000、37415 和用户的 `data/`），
  代码用 `git archive HEAD` 的干净副本加上我自己的文件（共用的工作区里别的会话还没提交的 `main.js` 改动让页面画不出来过）。
  无界面的 Edge + 调试协议发真实的鼠标、滚轮、触摸、键盘事件，1440 / 1024 / 390 三个宽度、深浅两套。验过的：15 种图表类型、
  足迹图（1 分钟和日线，用 12-08 真录下来的茅台分笔：日线上只有 12-08 那根有格子，别的按蜡烛画）、订单流面板、CVD / Delta、
  4 格和 8 格及三种联动（十字线读数跟着走）、回放（前进后退播放结束，"往后还有"每步减 1，MA5 图例和接口算的一样）、
  导出 CSV / JSON 和截图 PNG、Python 指标（临时实例里打开运行环境）、对比加减、模板存和用、扫一遍、盘口梯、笔记、
  触屏画趋势线和撤销、警报面板；这一轮加的：足迹图条件带上图上的步长（茅台日线是 2）、没录过的平安银行建好后的说明和
  "去录制"、警报那一行"上次没判断成"的原因（窄屏不截断）、Delta 条件的推算说明、390 宽下条件那一行整组换行；
  宽屏工作区（1600 深色、1440 浅色）：一组时图表整块等于面板高减上下留白（922 → 890、822 → 790），拆到右边以后 603 宽的
  窄面板每格 = 0.62 × 922，焦点在左边那组时按 Esc 不动图表的画线工具、回到图表那组才收起，`#/chart/alert` 打开一次、地址换回
  `#/chart`、关掉后后退 / 切走再切回 / 刷新都不再弹，切到行情再切回不重新取图；390 宽一页一页显示时没有 `--stage-h`，
  每格还是 62% 窗口高（523.28 = 0.62 × 844），`#/chart/alert` 一样只开一次。
  12-09 白天补的六项：加密货币（真的币安公开行情）：搜索框输 btcusdt 回车换成 BTC/USDT 日线、切 5 分钟、XRPUSDT 的价格小数位
  4 位；交易时段成交量分布：BTC 5 分钟（1 分钟线只有最近 1000 根，更早的 120 根用 5 分钟线自己摊，图例停留说明写着）、茅台
  30 分钟（摊量用 5 分钟线，每天一个分布、控制点虚线横贯当天，浅色）、茅台日线（60 分钟线只盖住最近几十天，图例写"420 根
  没画"），没有脚本错误。导出 Parquet：菜单第三项；本机没有 pyarrow、运行环境关着时弹出说明（「去打开运行 Python」指到
  `#/runtime/settings`），点「改成导出 CSV」照常导出。经运行环境写 Parquet 的整条路只在测试里走过（`tests/test_chart_export.py`：
  照「装包」的目录放一个替身 pyarrow，工作进程 import 得到、过门槛、带回文件）；真的 pyarrow 这台机器上没装，没试。
  Python 指标当警报条件：临时实例（运行环境关着）里新建警报，左边换成「Python 指标」后频率只剩「K 线收盘时」、下面出一句说明，
  换回价格就恢复原来选的频率；建好时说"现在还不会判断"并给「去打开运行 Python」；查一轮以后列表那一行写着"上次没判断成：
  运行环境关着……"。运行环境打开后真的跑、触发、超时记成这根没判断，只在测试里走过（`tests/test_chart_pyalert.py` 最后一条起了
  真的工作进程）；扫一遍带 Python 指标只在测试里走过接口，页面上没点。
  加密货币的热力图：临时实例里录了几分钟 BTCUSDT（连盘口），1 分钟图上打开热力图，最后几根背后画出录到的挂单，图下写着
  "行情模块录的币安盘口，前 50 档、每分钟一张，12-09 00:36（UTC）起"；订单流面板里热力图那句换成了加密货币的说法。
  日线以上、回放停在录之前的情况没在页面上看。
  截图在 `docs/progress-report-2026-12-08/chart/`。
- 页面里点出来、已经修掉的：分钟图成交量图例显示成 84500.00；CVD 报错把指标名说两遍；回放"往后还有"不对；日线足迹图把没录到的
  K 线也变透明；同样的指标重新取数后线没对到新数上、图例丢了；关页面 800 毫秒内的布局没存；Python 示例画不出东西；对比时
  指标栏也变成百分比；手机上图例盖住半张图；状态栏的日期断在中间；设警报的菜单项用了警告图标；订单流和警报的表单因为数字框的
  步长校验悄悄提交不了；警报"上次检查"显示 :NaN:NaN。

## 7. 没做的

- 资金费率、未平仓合约量、期现基差（加密货币永续合约的数据，要的东西写在 3.5，等行情模块给）。
- 流动性热力图：加密货币用行情模块录的盘口快照（12-09 接上，录到的那段才有，一次最多一天）；A 股、港股的公开接口没有
  逐档快照，做不了；美股等现在没有录盘口快照的数据源（要数据层的 `get_book_snapshots`），只有示例。
- 警报只在软件开着时查，关着的那段不补；不发邮件、不推送到手机（助手模块据事件推送是 tx-agent 的事）。
- iPhone 版（Swift 后端）不搬（这一轮的分工）。

## 8. 没验的、已知的局限

- 只在 Chromium 内核（无界面 Edge）里看过；Safari、Mac 版窗口（WKWebView）、iPhone 都没看；触控板捏合没法用脚本模拟。
- Mac 版 / Windows 版窗口（pywebview）里，导出和截图的下载能不能存下来没验。
- 足迹图警报在交易时段对着正在录的分笔触发，没等到开盘验：12-09 早上只验到对 12-08 录下来那根的判断（没触发、没出错）和
  没录过的情况；分钟周期的足迹图警报也只有单元测试。
- 足迹图条件自动步长时，警报和图上看的范围不同可能差一档（3.4）；从图上建的会带上图上的步长。
- 科创板的分笔单位是行情模块的事（`docs/tx-market-notes.md`），图表这边没另外核对。
- 前端没有测试框架：指标重新取数后对线、图例这类修复只在浏览器里验过。
- 图表的警报每 30 秒取一次批量行情；分钟周期的警报每只每分钟取一次分钟 K 线。几十个分钟周期的警报同时开着时，请求会多。

## 9. 别的会话的问题（记下来，没去修）

- 12-09 白天加密货币那次提交后的全量测试：1918 过、1 条没过——`tests/test_server.py::test_no_api_is_connected_by_default`
  还按 15 个 AI 预设数，助手会话加了 Ollama、LM Studio（92aef35）以后是 17 个。不是图表的文件，没去改。交易时段成交量分布
  那次提交前的一轮：1940 过，除了这条还有 `tests/test_agent_bots.py::test_waking_a_busy_bot_merges_into_one_more_run`
  （Agent 模块正在写的），也没去动。Parquet 那次提交前的一轮（1949 过）这两条都过了（fefdf07 改了预设的个数）。
  Python 指标当警报那次提交前的一轮：1962 过、全过。热力图接加密货币盘口那次提交前的一轮：1962 过、1 条没过——
  `tests/test_web_assets.py::test_every_module_the_scripts_import_exists`，是还没提交的 `stockagent/web/js/agent/`
  （助手会话正在写的）里 `view.js` 引用了还不存在的 `./search.js`、`./usage.js`，不是图表的文件，没去动。

- 12-09 凌晨几轮全量测试里见过别人的：`tests/test_research_colab.py` 的两条（`stockagent/server/research/colab_entry.py`
  当时还没提交）。07:50 前后那一轮只有图表自己一条旧期望没过（改了警报描述以后的 `test_chart_series.py`），已改。
- 共用的工作区里别的会话没提交的 `main.js` / 工作区（workspace、dock）改动，曾让图表页在共用实例里画不出来，所以验证都在
  干净副本里做。工作区提交（9bcac8a）以后照界面会话说的三处改了（宽度、高度、快捷键，见第 1 节）。
