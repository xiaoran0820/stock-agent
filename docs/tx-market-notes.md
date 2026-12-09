# 行情模块（tx-market）笔记

终端版改造里"行情"这一块：市场总览、事件日历、多个自选表、公式选股、分钟 K 线、加密货币、数据源页，
以及给图表用的订单流数据（分笔和成交的录制、按 K 线聚合、盘口，方案 8.7）。
后端在 `stockagent/server/market/`（路由 `/api/market/…`，模块 id `market`，features 报 `market`），
新数据源在 `stockagent/data/`，自己的库是 `<数据目录>/market.db`。测试是 `tests/test_market2_*.py`，
录下来的真实返回在 `tests/market2_samples/`（2026-12-08 晚上录的，北京时间）。

原有的函数一个没改行为：`tencent.py`、`service.py`、`markets.py` 只在末尾加了新函数（`markets.trading_sessions`、
`service.get_minute_bars` 等）；`http.py` 只加了记账（每次请求的结果记进 `data/health.py`），请求本身不变；
`screen.py` 没动，公式选股只借它的股票池、字段表和剔除项。

## 1. 参考了 Talyx 的什么

只用 `gh api repos/TalyxTerminal/TalyxTerminal/contents/<路径> -H "Accept: application/vnd.github.raw"` 逐个读文件，
没有克隆、没有下载压缩包；没有抄代码，下面是"读了什么、取了什么做法"。TalyxTerminal 是 Apache-2.0。

读过的文件：

| 文件 | 取了什么 |
|---|---|
| `docs/user-guide.zh-CN.md` | 行情模块的分区：看板（Markets）、自选（Watchlists）、选股（Screener）、事件（Events），数据（来源、取数）单列 |
| `modules/market/README.md`、`GUIDE.md`、`talyx.module.json` | 模块怎么报功能、哪些是只读工具；数据源页"出问题的排最前、写明原因、可以全部测一遍" |
| `modules/market/docs/ashare.md` | A 股的数据怎么取（排行榜、东方财富数据中心按 1 次/秒） |
| `modules/market/docs/screener.md`、`backend/screener_formula.py`、`backend/screener_parts/ast_eval.py` | 公式选股的写法：比较可以连写、`between`、`rank()` 是池内百分位、`abs/sqrt/log/min/max`，缺数据（NaN/Inf）按不符合。它用 Python 的 ast 白名单，这里没用，自己写了词法和语法分析（见第 5 节） |
| `backend/board_services/constants.py`、`global_overview.py` | 全球看板的默认分组：亚太、美洲、欧洲、波动率、利率、汇率、商品和金属、加密货币（新浪、币安能给的六组见第 3 节；波动率、利率、贵金属现货要打开登记的数据源，见 11.5）；贵金属的昨收怎么定 |
| `backend/board_services/equities_cn.py`、`equities_hk.py`、`equities_us.py` | 三个市场的看板各放什么：指数、涨跌家数、涨跌分布、榜单 |
| `backend/board_services/crypto_overview.py` | 加密货币只看对 USDT 的、去掉稳定币，按成交额排 |
| `backend/board_services/events_view.py`、`backend/intel_providers/calendar.py`、`earnings.py` | 宏观日历用华尔街见闻（它还用 ForexFactory，这里没用）；美股财报用纳斯达克的接口，要带浏览器那样的请求头 |
| `backend/watchlists.py`、`frontend/board/watchlistHelpers.ts` | 自选表可以分组、组可以折叠、组内可以排序，一个表最多 200 只 |
| `frontend/board/MapView.tsx` | 热力图是"按板块分组、面积按市值或成交额、颜色按涨跌"的方块图（squarified treemap）；网页里会照这个算法自己写 |
| `frontend/board/sourceHealth.ts` | 数据源每一行的状态怎么叫、出问题的固定排在最前 |
| `modules/market/backend/sp500_constituents.py`、`modules/market/locales/zh-CN.json` | 美股热力图按 GICS 11 个一级行业分组（它的表是写死在代码里的）；11 个行业的中文名照它的译名（见第 12 节） |
| `modules/market/frontend/board/GlobalPage.tsx` | 全球看板里收益率一行的涨跌写基点（`isYield`、`bp`），价格带单位 % |
| `modules/market/frontend/board/CryptoPage.tsx`、`backend/board_services/crypto_overview.py`、`backend/sources/coingecko.py` | 加密货币页最上面一条总市值、比特币占比；主流板块的 22 类白名单和两个门槛（市值 5000 万、成交额 100 万美元）；几样数据各隔多久取一次（见 11.5） |

没照搬的：实盘下单相关的都没做（Talyx 自己也不下真实订单）。原来还写着"MT5 和要密钥的数据源没做"，
方案 8.7（2026-12-08 晚）改成照 Talyx 做：MT5、IB Gateway、富途 OpenD 只当数据源，要密钥的（Tushare Pro、Alpaca、
Sharadar、Databento）做成可登记的，进度见第 9 节。

## 2. 每个来源为什么选它（2026-12-08 实测）

| 用在哪 | 来源 | 为什么 |
|---|---|---|
| A 股、港股榜单、板块、板块成分股 | 腾讯 `rank/hs/getBoardRankList`、`rank/hk/getList`、`rank/pt/getRank` | 原来选股就用它；`direct=up` 就是跌幅榜，`sort_type=turnover` 是成交额榜；板块（申万一级 31 个、二级 124 个、概念 811 个、地域 31 个）一页 200 个 |
| A 股分钟 K 线 | 腾讯 `kline/mkline` | 真实的分钟 K 线，m1/m5/m15/m30/m60，一次最多 320 根；港股、美股回 `param error` |
| 港股分钟 K 线 | 腾讯 `day/query`（五日分时）合成 | 没找到港股的分钟 K 线接口：腾讯的不给，新浪的 `HK_MinKService` 回 "Service not valid" |
| 美股分钟 K 线 | 新浪 `US_MinKService.getMinK` | 真实的分钟 K 线，5/15/30/60，最近约 1000 根 |
| 全球指数、汇率、期货 | 新浪 `hq.sinajs.cn`（要带 `Referer: https://finance.sina.com.cn/`） | 一次请求能取全部；`b_` 指数、`fx_s` 外汇、`DINIW` 美元指数、`hf_` 外盘期货的字段顺序逐项核对过（写在 `data/sina.py` 开头） |
| A 股财报预约、分红送转、限售解禁 | 东方财富数据中心 `RPT_PUBLIC_BS_APPOIN`、`RPT_SHAREBONUS_DET`、`RPT_LIFT_STAGE` | 一页 500 条、能按 `SECURITY_CODE in (…)` 筛（实测过）；没有数据回 code 9201，不是故障 |
| 美股财报 | 纳斯达克 `api/calendar/earnings`、`api/analyst/{代码}/earnings-date` | 不要密钥；周末那天回空 |
| 宏观数据日历 | 华尔街见闻 `apiv1/finance/macrodatas` | 不分页，一次给整段，带重要性 1~4（2026-12-09 见到 4）；分数据公布（FD）和财经事件（FE）两种；时间未定的条目都标在当天北京时间 12:02:00，页面上写「待定」 |
| 加密货币 | 币安 `data-api.binance.vision` | 见下 |
| 永续合约的资金费率、未平仓合约量、标记价和指数价（给图表，2026-12-09） | 币安 U 本位合约 `fapi.binance.com` | 图表会话定的（`docs/tx-chart-notes.md` 3.5）；公开行情接口、不要密钥，四个接口这台机器上都通，见第 13 节 |

**加密货币为什么选币安**：OKX（192 毫秒）、币安 data-api（749 毫秒）、Gate、Bybit、Coinbase、Kraken、火币在这台机器上都连得上。
选币安是因为现货成交额最大、交易对最全（排除稳定币和杠杆代币以后还有约 700 个对 USDT 的交易对）；
`data-api.binance.vision` 是它专门给"只看行情"的域名，不要密钥、碰不到账户，限额每分钟 6000 权重，全市场 24 小时行情一次 80。
OKX 更快，但交易对少一些；以后币安不通可以换。

## 3. 各项做到了什么

接口都在 `stockagent/server/market/api.py`，下面只列要点。

1. **市场总览**（`overview.py`）
   - 看板 `GET /api/market/board/{cn|hk|us|global}`：A 股 8 个指数、港股 3 个、美股 4 个（腾讯行情）；全球六组
     （亚太、美洲、欧洲、汇率、商品、加密货币）。分时图用原有的 `GET /api/minute?symbol=`，新浪、币安的品种没有分时。
   - 涨跌分布 `GET /api/market/breadth?market=CN|HK|US`：涨、跌、平、停牌家数，涨停跌停（A 股，按昨收和涨跌幅限制算出
     涨停价再和现价比，新股 N/C 开头不算），十一格分布，中位数，成交额。A 股用全部 A 股的快照（原有的 `ds.get_board`，
     取不全就报错）；港股用港股主板快照（要翻 120 多页，只在用户点了以后取）；美股用标普 500 成分股的批量行情，缺的超过 2% 报错。
   - 热力图 `GET /api/market/heatmap?market=CN&kind=hy|hy2|gn|dy&size=market_cap|amount`，点板块
     `GET /api/market/heatmap/members?code=pt…` 看成分股；美股 `market=US` 按标普 500 个股画，按 GICS 一级行业分组（第 12 节）。
     板块没取全就报错。
   - 榜单 `GET /api/market/movers?market=&kind=gainers|losers|active&limit=`：A 股、港股一次请求；美股在标普 500 里排。
2. **事件日历**（`events.py`）：按日期 `GET /api/market/events?start=&days=&types=&markets=&importance=`（最多 31 天，美股最多 14 天）；
   按自选表 `GET /api/market/events/watchlist?list_id=&back=&ahead=`。一个来源出错，那一块整块不给，`errors` 里写明来源和原因。
3. **多个自选表**（`watchlists.py`、`db.py`）：`/api/market/watchlists…`。默认自选（id 0）就是原来的自选股：加删走原来的表，
   分组、组内顺序只存在 market.db 里叠在上面，不改原来的顺序。每表最多 200 只、最多 30 个表、每表 30 个分组。
   拖动以后整表的排法一次发过来（`PUT …/layout`），对不上（重复、不在表里、分组不是这个表的）就报错让页面刷新。
4. **选股公式**（`formula.py`）：`GET /api/market/formula/meta`、`POST …/check`（边写边查，出错带位置）、`POST …/run`、
   `GET …/runs`。记录存 market.db（上限 200 条，按"数据日期 + 请求摘要"去重），不进原来的选股记录表；没有事后跟踪。
5. **分钟 K 线**（`data/service.py` 的 `get_minute_bars`），见第 4 节；接口 `GET /api/market/minute-bars`。
6. **加密货币**：`GET /api/market/crypto?limit=`、`GET /api/market/crypto/klines?symbol=BTCUSDT&interval=1d&limit=`。
7. **数据源页**（`sources.py`、`data/health.py`）：`GET /api/market/sources`，`POST /api/market/sources/{id}/test`
   （每个来源发一次最便宜的请求，同一个来源 60 秒内只测一次）。健康记录每分钟有变化才存进 market.db，关服务时再存一次，
   启动时读回来。

给助手的只读工具：`market_overview`、`market_movers`、`market_sectors`、`market_events`、`market_watchlist_events`。

## 4. 分钟 K 线（给图表、价格行为用）

```python
from stockagent.data import service as ds
mb = ds.get_minute_bars("600519.SH", 5, count=None, final_only=False)
```

- `period`：1（只有 A 股）、5、15、30、60。`count`：只要最近几根。`final_only=True`：去掉还没走完、没定下来的。
- 返回 `MinuteBars`：
  - `df`（pandas）：`start`、`end`（这根 K 线的起止，当地时间、不带时区；A 股港股北京时间，美股纽约时间）、
    `ts`（`end` 的 unix 秒）、`open`、`high`、`low`、`close`、`volume`（股）。旧的在前，不复权。
  - `source`：`tencent_mkline` / `tencent_5day` / `sina_us_mink`；`approx`：港股为 True（由每分钟的价合成，开高低比真实的窄一点）；
  - `last_final`：最后一根定下来没有；`dropped`：`final_only` 去掉了几根；`note`：一句来源说明。
- 时刻按时段网格：从每段开盘起每 period 分钟一格，最后一格截到收盘（港股 60 分钟有 11:30~12:00 那根，美股 15:30~16:00 那根）。
- "定下来"：一根结束后再过 2 分钟；当天收盘那根要到 `markets.DAY_BAR_FINAL`（A 股 15:35，盘后固定价格交易会加量）。
- 数据量：A 股最多 320 根（5 分钟约一周半），港股最近 5 个交易日，美股约 1000 根。
- 成交量：A 股手换成股（科创板本来是股，`tencent._volume_mult`），港股由累计量相减。
- 网页接口 `GET /api/market/minute-bars?symbol=&period=&count=&final_only=` 返回 `columns` + `bars`（二维数组）。

## 5. 订单流（给图表：足迹图、CVD、Delta、流动性热力图、盘口梯）

代码在 `stockagent/server/market/orderflow.py`，取数的函数在 `data/tencent.py` 末尾（`detail_*`、`order_book`）和
`data/crypto.py` 末尾（`agg_trades`、`depth`），测试 `tests/test_market2_orderflow.py`。录到的存在 `<数据目录>/orderflow.db`。

### 5.1 能录什么

| | A 股（含 ETF） | 加密货币（对 USDT 的交易对） | 港股、美股、指数 |
|---|---|---|---|
| 成交 | 腾讯分笔：交易所行情里每 3 秒左右一笔（这几秒的成交合在一起），带外盘 B / 内盘 S / 中性 M；不是逐笔委托、逐笔成交 | 币安归集成交（按编号连续，`m=true` 是主动卖） | 没有公开数据，录不了（接口回 400，说明原因） |
| 历史 | 接口只给当天（休市时是最近一个交易日）；软件没开着的交易日补不回来 | 重启后最多往回补 30 分钟 | |
| 盘口快照 | 不录（和 Talyx 一样） | 每分钟一次，前 50 档（开始录时可以选不录） | |
| 实时盘口 | 五档（腾讯行情，几秒一更新） | 币安深度，5 / 10 / 20 / 50 / 100 档 | |

录制要用户点了才开始（`POST /api/market/recordings`），能停、能删；服务重启后没停的接着录。同时最多 10 只 A 股、
5 个加密货币交易对。A 股在工作日 9:15~15:35 每 30 秒看一次有没有新的一页（每页 70 笔），其余时间每 10 分钟看一次目录；
第一次录一只会把当天从第 0 页补全（茅台一天 62 页，每次最多取 20 页，中间隔 2 秒）。加密货币每 3 秒按编号接着取，
落后时一次最多 5 页（每页 1000 笔），隔 2 秒再取。出错按 30 秒（加密货币 3 秒）× 2 的 n 次方退避，最多 5 分钟。

### 5.2 按 K 线聚合：`GET /api/market/orderflow/bars`

参数：`symbol`（`600519.SH` 或 `BTCUSDT`）、`period`（A 股 1 / 5 / 15 / 30 / 60 / 1440，加密货币 1 / 5 / 15 / 30 / 60 / 240 / 1440，
单位分钟，1440 是日）、`count`（1~2000，默认 200）、`end`（unix 秒，只要结束时刻不晚于它的）、`step`（价位步长）、
`levels`（要不要按价位的分布，默认不要）。

```text
{symbol, market: "CN" | "CRYPTO", period, unit: "股" | "BTC"…, timezone: "Asia/Shanghai" | "UTC",
 step, min_step, source, recording: "running" | "stopped" | null, segments: [[开始毫秒, 结束毫秒], …], notes: [...],
 bars: [{start, end, ts, open_time（只有加密货币）, buy, sell, neutral, delta, volume, trades, coverage, poc,
         levels（levels=true 时）, after_hours（只有 A 股当天最后一根，有盘后分笔时）}]}
```

- `buy` / `sell` / `neutral`：主动买、主动卖、中性的量（A 股是股，加密货币是基础币；加密货币没有中性，总是 0）。
  页面上 A 股写"外盘 / 内盘"。`delta = buy − sell`（不算中性），`volume = buy + sell + neutral`。
- `trades`：A 股是分笔条数（每条是 3 秒左右的合计），加密货币是币安的归集成交笔数。
- `coverage`：`full` 这根整段都录到了；`partial` 只录到一部分（刚开始录、录到一半停了、当前这根）；一点没录到的根不返回。
  没录到的历史段要推算 Delta 的话（方案 8.7 说的"用更小周期的 K 线推算并标明"）由图表那边做，这里只给录到的。
- `poc`：这根里量最大的价位（并列取高的），没有成交是 `null`。`levels`：`[[价位, 主动买, 主动卖, 中性], …]`，价位从高到低，
  价位是这一格的下沿（`floor(价 / step) × step`）。
- 时刻：A 股和 `/api/market/minute-bars`（腾讯的分钟 K 线）一个算法，`ts` 对得上，可以按 `ts` 把足迹挂到蜡烛上：
  每分钟是 `[hh:mm, hh:mm+1)`，结束时刻写 hh:mm+1；1 分钟的开盘集合竞价单独一根（`start` = `end` = 9:30，腾讯的 1 分钟 K 线也是），
  5 分钟以上算进第一根；11:30:00 和午休里的算上午最后一根；15:00:xx 算 15:00 那根。
  15:00 以后的分笔（科创板的盘后固定价格交易等）不在分钟 K 线里，当天的成交量也不算它们，所以这里也不算进各根，
  放在当天最后一根的 `after_hours: {buy, sell, neutral, volume, trades}` 里。
  加密货币按 UTC 对齐（和币安 K 线一样，`[开始, 结束)`），`open_time` 是开始的毫秒（对得上币安 K 线的第一列），`ts` 是结束的 unix 秒。
- 价位步长：A 股默认 0.01 元（ETF 0.001），`min_step` 同；加密货币按"开始录时价格的万分之一往下取 10 的整数次幂"一格记
  （BTC 4.75 万美元时 1 美元，ETH 3000 美元时 0.1），`min_step` 就是它，默认步长是现价的 0.05% 往上取 1 / 2 / 2.5 / 5 × 10ⁿ
  （BTC 是 25 美元）。给的 `step` 不是 `min_step` 的整数倍时按最近的整数倍算，`notes` 第一条说明。
- 核对（2026-12-08，茅台全天 4284 笔分笔）：1 分钟 241 根里 240 根和腾讯的分钟 K 线一股不差，另一根差 1 手；
  全天合计 4,033,500 股，和行情里当天的成交量一样。腾讯自己的 1 分钟、5 分钟、30 分钟 K 线合计也互相差 1 手。
- 别的模块经注册表取这份数：只读工具 `market_orderflow_bars`（leader 12-09 07:05 加的，e759256），参数和返回同这个接口，
  图表的后台警报用 `deps.registry.read("market_orderflow_bars", …)` 调。只读本机录下来的：不联网、不替人开始录；港股、美股、
  指数报错，说法和接口回 400 时一样（`OrderflowError` 是 `ValueError`）。12-09 中午补了说明里的单位（A 股是股、加密货币是基础币）、
  A 股的主动买卖就是外盘 / 内盘、一点没录到的根不返回，和一条测试（没录过的不发请求、录不了的报错和接口一字不差）。

### 5.3 盘口

- 实时：`GET /api/market/orderbook?symbol=&limit=`。A 股总是五档：`{symbol, market: "CN", levels: 5, bids: [{price, volume}],
  asks, unit: "股", price, prev_close, outer, inner, outer_pct, source, at, note}`（`outer` / `inner` 是当天外盘、内盘的累计量）；
  加密货币 `limit` 取 5 / 10 / 20 / 50 / 100（默认 20）：`{symbol, market: "CRYPTO", levels, bids, asks, unit, source, at, note}`。
  bids 从高到低，asks 从低到高。A 股五档和 tx-chart 自己的 `/api/chart/orderbook` 是同一份行情，字段一样，用哪个都行。
- 录下来的（只有加密货币，给流动性热力图）：`GET /api/market/orderflow/books?symbol=&count=&end=`（`count` 1~1440，默认 60）：
  `{symbol, levels: 50, every: 60, count, items: [{ts, bids: [[价, 量], …], asks}], notes}`，旧的在前；A 股回 400。

### 5.4 录制的管理

- `GET /api/market/recordings`：`{items, file_bytes（orderflow.db 连同 -wal 的实际大小）, file, limits, notes}`。
  每项：`symbol, market, name, book, running, started_at, stopped_at, last_ok_at, last_error, rows, bytes（估算）,
  segments（最近 20 段）, covered_seconds, state, state_label, errors, what`；A 股另有 `days, first_day, last_day`，
  加密货币另有 `trades, books, first_minute, last_minute`。`state`：`running` 正在录、`starting` 刚开始、
  `waiting` 休市中（A 股）、`failing` 出错了正在重试（`errors` 里是哪件事、什么错）、`stopped` 已停。
- `POST /api/market/recordings {symbol, book, name}`：开始（已有的接着录）。`POST /api/market/recordings/{symbol}/stop`：停，数据留着。
  `DELETE /api/market/recordings/{symbol}`：停掉并删掉这只的全部数据，再 `VACUUM` 把空间还回去。三个都返回和 GET 一样的结构。
- 占多大地方（2026-12-08 实测）：茅台一天 4284 笔，约 200 KB；BTC 一分钟两三千笔，按 1 美元一格约 120 行，
  一天约 10 MB，盘口快照每天约 3 MB。

### 5.5 实测（2026-12-08 晚，收盘以后）

- 腾讯分笔：茅台的目录 62 页，第 0 页 70 笔（外盘 30、内盘 26、中性 14），第 40 页从序号 2800 起；最后一页到 15:14:35。
  量的单位是手，科创板（688981）也是手（和行情、日 K 里科创板是股不一样），所以按每页"成交额 ÷（价 × 量）"判断 100 还是 1；
  港股回空串。新浪的 `CN_TransListV2` 也能用（新的在前，量是股，UP / DOWN / EQUAL），没用。
- 用真接口跑过一次录制（临时目录）：茅台补全当天 4284 笔、48 根 5 分钟都是 `full`；BTC 录了一分钟多，
  中间碰到一次币安读超时，按退避重试后接上，编号没断。
- 币安权重：归集成交 4、深度（≤100 档）5；一个交易对正常录每分钟约 85，上限 6000。

## 6. 公式的安全

自己写的词法（只认数、字段名、函数名、`+ - * / ( ) ,`、比较符、`and or not && || !`）和 Pratt 语法分析，
求值走自己的树，不用 `eval`，也不经过 Python 的 `ast`；长度 500 字符、200 个节点、嵌套 40 层封顶；
`__import__`、属性访问、下标、引号一律在词法阶段就被拒。缺数据按三值逻辑（"不知道"），最后是"不知道"的按不符合，并说明几只。

## 7. 局限和没做的

- 港股没有热力图（没找到不要密钥、能用的港股行业分类）。美股热力图的行业是 2026-11-08 那一版的（第 12 节），
  成分股或行业变了要和名单一起换，不会自己更新。
- 美股没有全市场排行榜，涨跌分布和榜单只在标普 500 成分股里（名单是 `backtest/rl_universe.json` 里 2026-11-30 读的）。
- 全球看板的波动率、利率、贵金属现货三组要在数据源页打开 Yahoo Finance、贵金属现货才有（默认关着，见 11.5）；
  新浪、币安的品种没有分时图。
- 加密货币页没有板块的方块图（Talyx 有），用板块表格和表格里的市值两列代替。
- 港股的分钟 K 线是由分时合成的近似值，只有 5 个交易日；港股的财报日期没有。
- 东方财富财报预约在财报季很多：2026-10-20~31 这 12 天有 5526 条，按 1 次/秒翻 12 页要 40 秒左右；
  超过 12 页（6000 条）就报"请缩小日期范围"。结果缓存 30 分钟。
- A 股年报的预约要到 12 月底、1 月才公布，12 月初查不到 2026 年报的预约（接口回"没有数据"，不是故障）。
- 已有函数里"接口回了内容、内容却不对"的情况（比如原来的 `tencent.quotes` 解析不出）不会报进数据源页，只有 HTTP 层的成败会；
  新加的函数会报。没有去改原来的函数。
- 公式选股的记录没有事后跟踪（原来的选股记录有）。
- `sources.py` 测数据源时，`eastmoney_article`（要给具体文章）和 `sina_history`（只有离线研究工具用）不在线测。

## 8. 验证记录

- 2026-12-08 晚：新接口逐个用间隔 1.5 秒的真实请求试过（东方财富三张表、按代码筛、一页 500 条翻 12 页；纳斯达克某天和周六、
  单只；华尔街见闻 3 天；币安全量 24 小时行情；腾讯港股跌幅榜、概念板块第二页、板块成分股第二页），都正常，没有碰到限流。
  腾讯的复权日 K（`fqkline`）没有去碰。
- 测试：`tests/test_market2_*.py` 9 个文件 89 个测试，全部不联网，用录下来的样本；2026-12-08 全量 `./run.sh test`
  1179 个通过（含别的会话当时还没提交的改动）。
- 后端七项是写完一起提交的，没有按"每做完一项提交一次"分开：几项共用测试替身（`tests/test_market2_fakes.py` 要清
  总览、事件的缓存），拆开提交中间那几个提交的测试跑不起来。
- 旧依赖（pydantic 1.10.27、starlette 0.50.0、fastapi 0.125.0，照 `packaging/ios/requirements-compat.txt` 装在临时虚拟环境里）：
  1190 个通过，1 个失败：`tests/test_ios_fixtures.py`（选股、强化学习接口在 pydantic 1 下的报错文字和状态码不一样，
  和行情模块无关；这个测试只在 Apple 芯片的 Mac 上跑，CI 的 ios-dependencies 任务在 Linux 上会跳过它）。行情模块的测试全过。

## 9. 还没做的

- 方案 8.7 里行情这一块的都做了：订单流的数据（第 5 节）；可登记的数据源（第 11 节：不要密钥的三家、要密钥的四家、
  本机程序的三家），看板里也用上了（11.5）；美股热力图按行业分组（第 12 节）；图表会话要的永续合约三样，登记成三个
  只读工具（第 13 节）；三个宽度、深浅两套的截图，WebKit 里也截了一遍（第 10 节最后）。
- 还没做的：港股热力图（第 7 节，没找到能用的港股行业分类）；真窗口里逐帧量动画、Mac 版的真窗口里看（第 10 节最后）；
  数据源页上没有永续合约的币会让「Binance 合约公开行情」显示 HTTP 400 那个小毛病（第 13 节最后）。
- 没有真的连通过的数据源，逐个：
  - Tushare Pro、Alpaca、Sharadar、Databento：要用户自己的密钥，没有用真实密钥验证过（第 11 节）。
  - MT5、IB Gateway / TWS、富途 OpenD：这台电脑上没有这几个程序和它们的 Python 包，只用替身包测过（11.4）。
  - 贵金属现货里 Dukascopy 的历史：12-08 连不上（TLS 握手失败）、12-09 回 503，解码只用造的数据测过；同一组里 Swissquote
    的报价取到过。
  - 连通过的：Yahoo Finance（12-08 晚上到 12-09 凌晨一直回 429；上午换成照实写明是取数客户端的请求头以后取到过 ^VIX、^TNX，
    见第 11 节最后，这一条等 leader 定，见第 14 节下面）、CoinGecko、币安合约公开行情（第 13 节）。

## 10. 看板页（前端，2026-12-09）

- 文件：`web/js/market2/`（`view.js` 是入口，五栏各一个文件：`overview.js`、`events.js`、`lists.js`、`formula.js`、`sources.js`；
  `heatmap.js` 方块图、`intraday.js` 分时、`api.js` 接口），样式 `web/css/market2.css`（开头写了断点和颜色的规矩）。
  `registry.js` 里一行（id `board`，要后端有 `market` 这个功能，所以 iPhone 版不显示），`ui.js` 里一个 `board` 图标。
- 路由都写进地址，刷新、直接链接都能回到原处：`#/board/<cn|hk|us|global|crypto>`、`#/board/events[/watch/<表>]`、
  `#/board/lists[/<表>]`、`#/board/formula[/<记录> | /list/<表>]`、`#/board/sources`。原来的行情页（`#/market`）没动，
  看板里的股票名都链到它。
- 热力图的颜色：`color-mix(in srgb, var(--up | --down) (12 + 43k)%, var(--card))`，k = |涨跌幅| ÷ 封顶（板块 3%、个股 5%），
  平盘用 `var(--raised)`；55% 封顶是按对比度定的（深色里最差的绿底白字 5.34:1，再往上到 65% 就掉到 4.25）。
  方块按 Bruls、Huizing、van Wijk（2000）的 squarified 算法排；方块不进 Tab 顺序，键盘用"列表"那种看法。
- 分时图用 SVG（横轴按交易分钟、午休不占位），美股指数不画（腾讯只给一个点）；美股看板的热力图按个股画、按行业分组。
- 页面上的字都过 `tests/test_market2_wording.py`（新加的一段把 `market2/*.js` 里的字符串逐个取出来查，注释不算）。
- 这一轮顺手改的：
  - 事件：华尔街见闻把时间未定的条目都标在当天 12:02:00（展会、"将于周三提交"、人民银行当月某天公布的 M2 和社融，
    2026-12-09 两天 75 条里 17 条），以前会显示成 12:02，现在写「待定」、排在那一天最后；FE（财经事件：议息会议、发布会、
    公司财报）和 FD（数据公布）分开标；筛选那一类改叫"宏观和财经事件"；标题里和上一行重复的国家名、公司名去掉。
  - 自选表：腾讯行情超时的时候整张表打不开（表是本机存的）。现在照样列出来，状态栏说"行情这次没取到，一分钟后再取"，
    留着上一次的价格。
  - 数据源页：失败那句后面跟的"HTTP 200"其实是最后一次请求（多半是成功那次）的状态码，会让人以为失败时回了 200，去掉了。
    还有 app.css 给每个 `summary` 画的小箭头在 grid 里占了一格，整行错位，改成第一列留给它。
  - 把名字夹进中文句子的地方（按钮的读屏名字、提示、面板标题、弹出的表单标题，6 个文件十几处）以前要么不留空格
    （「测一下Binance 公开行情」「沪深300的 300 只里」「已把Applovin加入默认自选」），要么两边写死空格（「道琼斯 分时」
    「删除 贵州茅台 录到的数据」）。现在统一用 `market2/api.js` 的 `around`：只在名字的西文、数字那头挨着汉字时留空格
    （「测一下 Binance 公开行情」「沪深300 的 300 只里」「道琼斯分时」「标普500 分时」），12-09 上午在浏览器里看过这几处。
  - 全球看板的表格：两栏时每栏可能只有 400px 左右（Mac 版默认窗口 1280×820、开着助手就是这样），波动率、利率两组最右边的
    时间被挤到表格外面，要横着滚才看得到。现在：收益率那组没有涨跌幅、一整列都是 "--"，不再放这一列；一组全是美股时
    "美东"写在表头一次（「时间（美东）」），不在每一行重复；放不下时名称折行（至少 6 个字宽，两行尽量一样长），放得下不折；
    窄屏一栏（手机、Mac 版窗口拉到最窄 420）时，有涨跌幅的组藏掉涨跌那一列。出错的那一行照样对得齐：在 WebKit 里把两行
    换成出错的试过，宽屏 5 格、窄屏 4 格，和表头一样。WebKit 里 1280 / 1024 / 420 三个宽度逐组量过，表格都没超出卡片；
    Edge 里重截了全球那 6 张，看了 1440 深色和 390 浅色。手机宽度时利率那组的名称会折成三行。
- 验到哪里（2026-12-09 凌晨，Claude 桌面应用的浏览器面板，Chromium；面板没显示在屏幕上，截图能出但动画不走）：
  - 五个市场的总览、事件、自选表、公式选股、数据源都打开过；新建自选表、搜索加股票、批量添加（认不出的那条说了原因）、
    新建分组、移到分组、公式选股跑一次（沪深300 的 300 只里 113 只符合）、数据源"测一下"都点过。
  - 当时网络不稳：腾讯的 `qt.gtimg.cn`、`proxy.finance.qq.com` 读超时，东方财富连不上，币安一次 15 秒。页面都给了说明和重试。
- 截图（2026-12-09 上午）：`docs/progress-report-2026-12-08/market/`。Edge 截的十个画面 × 三个宽度 × 深浅两套，共 60 张，
  文件名 `board-<画面>-<宽>-<dark|light>.png`（外加一张加载中的样子）；WebKit 截的 12 张，文件名 `webkit-board-…`。
  - 用无界面的 Microsoft Edge 158（和 Windows 版的 WebView2 同内核）加调试协议截：1440×900、1024×768、390×844
    （390 按手机：触屏、DPR 1）；每张都重新载入、等数据回来、把动画放完再截。截的同时数了超出屏幕宽度的元素
    （会横向滚动的表格、标签条除外）和页面抛出的脚本错误，60 张都是 0。
  - 十个画面：A 股、港股、美股、美股热力图、全球（滚到波动率、利率那几组）、加密货币、事件、自选表、公式选股、
    数据源（展开 Yahoo Finance）。数据是当时的真实行情，开的是临时实例（数据目录在草稿目录里）：Yahoo Finance、
    CoinGecko 打开了，贵金属现货关着，所以全球页写着「打开贵金属现货能多看到……」。
  - 另有一张 `board-events-loading-1440-light.png`：实例刚重启、缓存是空的时候事件页的样子（骨架加一句"第一次看要等
    几秒到十几秒"）。那次 7 天的事件冷着取要 15 秒左右，等 8 秒截不到内容，事件页那 6 张是等 15 秒重截的。
  - 踩到的坑：页面 12-08 起默认深色、不跟系统，第一轮只设了 prefers-color-scheme，截出来的"浅色"30 张其实都是深色，
    重截了。现在每次载入前、页面脚本跑之前设好 localStorage 的 `sa-theme`，报告里记下页面实际用的主题，另外按每张图
    左上角的像素再核对一遍，73 张都和文件名对得上。
  - WebKit（Mac 版的窗口就是 WKWebView；iPhone 版的后端没有行情模块，看板不出现）：把 design-guidelines 里的
    `webkit-snapshot.swift` 改了一份（能直接载本机的地址、网站数据不落盘、载入前设好主题，放在共享笔记文件夹的
    `tx-market-webkit/`），在屏幕外的 WKWebView 里截了十个画面 × 1280×820 深色（Mac 版默认窗口）、1024×768 浅色、
    420×800 深色（Mac 版窗口最窄 420），共 30 张：超出屏幕的元素、没放完动画的面板、脚本错误都是 0，主题都对。
    报告里放的是 1280 深色那 10 张，和改过表格以后全球页的 1024 浅色、420 深色（都缩成 1 倍图）。和 Edge 比没看出排版上
    的差别，只有数字框的上下箭头 WebKit 一直显示（系统控件的样子）；全球页那两栏的问题是在 1280 这个宽度上看出来的
    （见上面「这一轮顺手改的」），和引擎无关，Edge 那三个宽度刚好没碰到。
  - 屏幕外的 WKWebView 算"看不见的页面"：动画不走，`requestAnimationFrame` 也不回调。所以数据源页按地址打开 Yahoo
    那张卡以后不会滚过去（`providers.js` 把滚动放在 rAF 里），那张是用脚本滚过去再截的，停 6 秒位置没被弹回去；
    窄屏时玻璃顶栏底下的字透出来，是截图没画 `backdrop-filter`（WebKit 算出来的样式里有 `blur(24px) saturate(1.5)`，
    带不带 `-webkit-` 前缀都支持）。这两样都没在真窗口里看。
  - 没验到：动画是放完以后看结果，没在真窗口里逐帧量（无界面的 Edge、屏幕外的 WKWebView 里动画都不走）；Mac 版的
    真窗口没开；触屏只是打开了模拟，没真的划动。浏览器面板里每次载入控制台都有一条 "An unknown error occurred when fetching
    the script."，是面板里注册 service worker 被拒（`/sw.js` 本身回 200，`main.js` 接住了这个错），和看板无关。

## 11. 可以登记的数据源（方案 8.7，2026-12-09）

数据源页最底下一栏「可以登记的数据源」：每家写明给哪些市场、哪些数据、要不要密钥，可以打开 / 关掉、填设置和密钥、测试、
「试一下」取 K 线和报价。原来的那些固定来源（腾讯、东方财富……）不在这里，照旧在上面几栏。

### 11.1 怎么搭的

- 文件：`stockagent/data/providers/`（`base.py` 是共用的规矩，每家一个文件，要密钥的四家在 `keyed.py`，登记在 `__init__.py` 的
  `CLASSES`）；`server/market/providers.py` 管启用、设置、密钥、缓存和状态；接口在 `server/market/api.py`；
  页面是 `web/js/market2/providers.js`。
- 接口：`GET /api/market/providers`、`PUT /api/market/providers/{id}`（`enabled`、`settings`、`secrets`、`clear`）、
  `POST /api/market/providers/{id}/test`、`GET /api/market/providers/{id}/quote?symbols=`、
  `GET /api/market/providers/{id}/bars?symbol=&interval=&count=`，CoinGecko 另有 `…/coingecko/top`、`…/coingecko/series`。
- 存在数据目录的 `market_sources.json`（权限 600，先写临时文件再换名，和 AI 设置一样）。给页面的内容里没有密钥，
  只有"填没填"（`secrets_set`）；密钥框留空表示不改，`clear` 才清掉。改了设置或密钥，上次的测试结果作废、缓存清掉。
- 默认全部关着。取数据要三样都满足：打开了、必填的填全了、这台电脑上能用。「测试」不用先打开，但要填全：
  没填全回 400，也不记一条"测试没通过"，页面上按钮先灰掉、说缺哪几项。
- 发请求的规矩（`base.Provider.request`），每家都一样：
  - 每家自己一个 `requests.Session`，`trust_env=False`，不用环境变量里的代理和凭据；
  - 只去这家登记的主机，只用 https（测试用的本机地址除外）；
  - 不跟随跳转，3xx 当错误；
  - 密钥只放请求头、请求体或 Basic 认证，不进网址，测试逐家核对网址里没有密钥；
  - 按设置里的「每分钟最多请求几次」排队。
- 缓存：报价 30 秒；K 线按周期 30 秒（1 分）到 10 分钟（日）。
- 助手多两个只读工具：`market_provider_bars`、`market_provider_quote`（副作用是 read）。按量计费的 Databento 不给助手
  （`providers.NO_ASSISTANT`），只能在页面上自己点。

### 11.2 各家和实测

| 数据源 | 给什么 | 验到哪里 |
|---|---|---|
| Yahoo Finance（v8 chart） | 美股、港股、A 股（北交所没有）和几个指数的 K 线、延时报价；分钟 K 线最多 7~60 天；港股没有 1 小时 | 12-08 晚上到 12-09 凌晨一直回 429；12-09 上午换了请求头以后取到了 ^VIX、^IRX、^FVX、^TNX、^TYX 的报价和 ^TNX 的日线（见 11.5）。分钟 K 线、个股只用按格式造的样例测过 |
| 贵金属现货 | 历史用 Dukascopy 的分钟文件（bi5，LZMA 压缩），报价用 Swissquote 的公开报价 | Swissquote 取到了（12-09 黄金 买 3753.35 / 卖 3753.99）；Dukascopy 12-08 连不上、12-09 回 503，解码只用造的数据测过 |
| CoinGecko | 报价、市值前 250、每天的历史（没有 K 线）；可以填 Demo key（放请求头） | 12-09 取到了（比特币 47,251 美元） |
| Tushare Pro | A 股个股不复权日线（daily），成交量按 1 手 = 100 股换成股 | 没有用真实密钥验证过 |
| Alpaca | 美股 1、5、15 分钟和日线（2016 年起） | 没有用真实密钥验证过 |
| Sharadar（Nasdaq Data Link） | 美股日线（SHARADAR/SEP，含退市股，按拆股调整） | 没有用真实密钥验证过 |
| Databento | 美股 1 分钟和日线，按量计费 | 没有用真实密钥验证过 |
| MetaTrader 5 | 你的 MT5 券商给的品种的 K 线和买卖价 | 没有在真实环境里验证过（只有 Windows 版，这台是 Mac） |
| IB Gateway / TWS | 美股、港股的 K 线 | 没有在真实环境里验证过 |
| 富途 OpenD | 港股、美股、A 股的 K 线和快照报价 | 没有在真实环境里验证过 |

要密钥的四家只对本机的模拟服务测过（`tests/test_market2_providers_keyed.py`）。接口的依据，2026-12-09 查：

- Alpaca：官方文档 `docs.alpaca.markets/reference/stockbars`。
- Tushare：官方文档 `tushare.pro/document/1?doc_id=130`（HTTP 接口说明）和 `document/2?doc_id=27`（daily）。
- Databento：官方客户端 databento-python 的源码。认证是 Basic，密钥当用户名、密码空着；取数和问价都是 POST 表单。
  文档页上没读到 HTTP 的 `encoding=json`、`pretty_px`、`pretty_ts` 三个参数，这三个照 Talyx。
- Nasdaq Data Link：文档页 12-09 跳转到了别的地址，没读到原文，表接口的写法照官方 Python 客户端 nasdaq-data-link 的源码。
- 各家的实测结论（免费账号的限制、错误码）照 Talyx 写明的。

### 11.3 自己定的

- Nasdaq Data Link 的密钥放请求头 `x-api-token`，这是官方 Python 客户端的做法；Talyx 放在网址参数 `api_key` 里，
  这里不照它，免得密钥出现在网址里。
- Alpaca 不给 1 小时 K 线：它按 UTC 整点切，不按开盘时间（Talyx 实测）。免费账号最近 15 分钟的 SIP 数据取不到，
  结束时间截到 15 分钟前，结果里写明。
- Tushare 只做个股日线，指数、ETF 要别的接口和更多积分。限流和积分不够都可能回 40203，先按文字认出限流。
- Databento 每次取之前先问价（问价不收费），超过「每次最多花多少美元」（默认 0.5）就不取；「测试」只调不收费的
  `metadata.list_datasets`。
- 时间段超过一家一次能取的天数时截短，结果里写明"一次最多取 N 天，从哪天起"。
- 数据源页的「试一下」是为了让人在打开之前就看到这家给的数据长什么样，结果只显示、不存。

### 11.4 本机程序（MT5、IB Gateway / TWS、富途 OpenD）

- 只读行情，不下单。三家的 Python 包（MetaTrader5、ib_async、futu-api）不在必装的依赖里，没装、系统不对（MT5 只有
  Windows 版）、在安装包里（包没打进去）时，页面上说用不了的原因和怎么装，「打开」「测试」都灰掉。
  包名、要求照 PyPI：MetaTrader5 只有 Windows 64 位的安装文件；ib_async 要 Python 3.11 以上；futu-api 装上叫 `futu`。
- 包只在工作进程里用：主进程要用时起 `python -u -m stockagent.data.providers.local_worker <mt5|ib|futu>`，
  一问一答走标准输入输出（一行一个 JSON），代码怎么认、时间怎么换算都在主进程做，工作进程只是薄薄一层。
  - 关掉这一家、换了设置、看盘助手退出、十分钟没用：停掉工作进程。停掉的只是它自己的连接。
  - 过时不回（默认：测试 25 秒、K 线 60 秒）就停掉它，下次重新起；工作进程退出时，说退出码和它最后一行错误输出。
  - 工作进程一开始就把 socket 的连接和域名解析限制在本机；第三方包往标准输出打印的东西改去标准错误。
  - 工作进程的环境里去掉名字像凭据的变量（只看名字）。
- MT5：官方文档说 `initialize()` 在终端没开时会把它打开，所以先找正在运行的 terminal64.exe（Windows 上用 PowerShell 查
  进程的路径和命令行），只连找得到的那一个，找不到就说"先自己打开它"。不传账号密码，用终端里登录着的那个；
  退出时 `shutdown()` 只断开连接（官方文档）。不改 MT5 的任何设置：Talyx 会把品种加进「市场报价」窗口，
  这里不加，没显示的品种请用户自己加。查进程和找终端到连上之间有一小段空当，终端恰好在这时关掉的话
  `initialize()` 还是会把它打开（Talyx 也一样）。
- MT5 的时间：官方文档说给的是 UTC，Talyx 的实测是券商服务器的时间、按 UTC 的样子存。设置里选服务器时区：
  「纽约下午 5 点 = 0 点」（默认，很多外汇券商这样，也是 Talyx 推断不出来时的默认）、「UTC+2，欧洲夏令时 +3」、「UTC」。
  分钟级换成真正的 UTC，日 K 记成服务器日期的 0 点（不挪，免得日期错一天）。没有成交量的品种给 tick 数，结果里写明。
  Talyx 会拿几个品种的 1 小时 K 线推断时区，这里没做，让用户选。
- IB：`connect(readonly=True, fetchFields=0)`，只读、不拉账户持仓委托；`reqHistoricalData(whatToShow="TRADES",
  useRTH=True, formatDate=2)`；一次最多的天数照 Talyx（分钟级最多 2000 根、180 天，日线 365 天）折算成
  1 分钟 5 天、5 分钟 25 天、15 分钟 75 天、1 小时 180 天、日线 365 天。没做报价（Talyx 也只做了 K 线）。
  默认端口 4001（IB Gateway），TWS 是 7497，照 ib_async 的说明；IB 自己的文档没读到。
- 富途：只用 `OpenQuoteContext`（行情），连之前先试端口；`request_history_kline` 不复权、一页 1000 根、最多翻 10 页，
  分钟级的 time_key 是那根结束的时刻（Talyx 实测），换成开始的时刻；快照一次最多 20 只（数据源页的上限）。
  历史 K 线有额度（最近 7 天每取一只新的股票占 1 个，基础额度 100），所以富途不给助手用（`NO_ASSISTANT`），只能在页面上点。
- 测试：`tests/test_market2_providers_local.py` 用 `tests/fake_local/` 里的替身包（假的 MetaTrader5、ib_async、futu），
  起真的工作进程走一遍；替身记下每次调用，核对没在运行时不调 `initialize`、IB 是只读连接、OpenD 没开时不建
  `OpenQuoteContext`、卡住和退出时怎么说。代码里不许出现下单、撤单、解锁交易、读持仓这类函数名（逐字检查）。

### 11.5 看板里用上这些数据源（2026-12-09）

照 Talyx 全球看板、加密货币页的做法（读了什么见第 1 节），代码在 `server/market/board_extras.py`，页面在 `overview.js`。

- 打开了才取。没打开时，看板在相应的地方放一块「还可以多看的」：打开哪一家能多看到什么，一键「打开」（只把这家设成打开，
  不用填任何东西；这三家都不要密钥）。打不开的（这台电脑上用不了、缺必填项）按钮灰掉、说原因。点「不用了」以后不再出现，
  记在这台电脑的浏览器里（`localStorage` 的 `sa-board-offers-hidden`，按数据源记）；数据源页随时可以打开。
- 全球看板（`GET /api/market/board/global/extras`）：
  - 「波动率」只放 VIX（`^VIX`），Talyx 也只放这一个；插在「欧洲」后面。
  - 「利率」是 `^IRX`（3 个月）、`^FVX`（5 年）、`^TNX`（10 年）、`^TYX`（30 年），Cboe 的美国国债收益率指数，
    Yahoo 给的数就是百分数（12-09 取到 `^TNX` 5.004，前一天收盘也是 5.004）；涨跌写基点（差值 × 100），不算涨跌幅，Talyx 也这样。
  - 「贵金属现货」是黄金、白银，价格是 Swissquote 买一卖一的中间价，名字下面一行小字写买、卖价；插在「商品」后面。
    昨收取 Dukascopy 日线里今天（UTC）以前最后一天的收盘，和 Talyx 一样；那一天离今天超过 4 天的不当昨收。
    Talyx 在 Dukascopy 取不到时会拿 Yahoo 期货（GC=F、SI=F）的涨跌幅倒推，这里没做：期货和现货的涨跌不是一回事。
    取不到就不显示涨跌，脚注里说"过几分钟刷新再看"。
  - 慢的不拖累看板：新浪、币安那几组先出来，这几组另发一个请求；两家各在后台线程里取，一起最多等 15 秒，
    没取完的说"15 秒内没取完"；两个昨收一起最多等 5 秒，没等到的后台接着取，取到（或确定取不到）记 10 分钟。
    一家出错只影响它自己那几行，看板上方说一句"登记的数据源有没取到的"。
- 加密货币页（`GET /api/market/board/crypto/extras?part=global|top|categories`，分三次取，先出最上面一条，另两样一起取）：
  - 最上面一条：总市值和 24 小时涨跌、比特币占比、以太坊占比（CoinGecko `/global`，6 分钟取一次），
    右边写 "Data provided by CoinGecko"（CoinGecko 免费接口要求注明出处），点了到数据源页的 CoinGecko。
  - K 线旁边「主流板块」（`/coins/categories`，8 分钟取一次）：Talyx 的 22 类白名单，市值不到 5000 万美元或
    24 小时成交额不到 100 万美元的不列（Talyx 的门槛）。12-09 核对时 CoinGecko 改了两个分类的 id：`nft` 没有了，
    现在是 `non-fungible-tokens-nft`；流动性质押的大类是 `liquid-staking`（市值 8.9 亿美元），Talyx 用的
    `liquid-staking-tokens` 只剩 0.04 亿。新旧 id 都认，同一个中文名只留市值大的那个。中文名在 `coingecko.CATEGORIES`。
  - 成交额前 50 的表格多两列「市值（美元）」「市值排名」：按币的代码对上 CoinGecko 市值前 250 名（6 分钟取一次），
    不在前 250 名的写「--」。代码撞名时（不同的币用同一个代码）取市值大的那个，可能对错，脚注里写了按代码对。
  - Talyx 的加密货币页还有一张板块方块图（按成交额或市值），这里没做（见第 7 节）。
- 看板上的「数据源：Yahoo Finance」这类链接去 `#/board/sources/<id>`：数据源页点开那张卡、滚过去闪一下。
- Yahoo 的请求头：12-09 上午发现它回 429 跟着请求头走，同一时刻带项目共用的那串 Chrome 浏览器的 User-Agent
  （`data/http.py`）回 429，照实写成客户端的 `Mozilla/5.0 (compatible; market-data-client/1.0)` 取到了。
  只给 Yahoo 这一家换成这个（照实说是取数的客户端，不冒充浏览器，也不带这个软件和用户的名字），共用的那串没动；
  只试了这一种写法，没有一个个去试哪种能过。测试核对 Yahoo 的请求带的是它、里面没有 "Chrome"。
- 顺手补的：看板页以前没有给 `aria-disabled` 的按钮变淡的样式（图表模块在自己的 chart.css 里加了），数据源页那些
  "灰掉"的按钮看上去还是亮的。`market2.css` 补上了（透明度 0.4，和 app.css 的 `.btn[disabled]` 一样）。
- 测试：`tests/test_market2_board_extras.py` 6 个，不联网：Yahoo 用 12-09 录的 `^TNX` 真样本，其余代码按格式造；
  Dukascopy 用造的 bi5；CoinGecko 用 12-09 录的 `/global`、`/coins/categories`（截成 32 条）。核对了没打开时一个请求都不发、
  429 和 404 只影响自己那几行、Swissquote 很慢时整个接口按时回来、两个昨收一起等。
- 验到哪里（12-09 上午，浏览器面板，Chromium，面板没显示在屏幕上）：
  - 全球看板：两家都关着时「还可以多看的」排在几组最后；点「打开」以后，波动率、利率插在欧洲后面
    （VIX 21.83、−6.15%；10 年期 5.004%、0.0 基点），贵金属现货插在商品后面（黄金 3756.22，买 3755.91 · 卖 3756.54）。
    当时 Dukascopy 连不上（curl 22 秒后 TLS 握手失败，和 12-08 一样），贵金属没有涨跌，脚注照实说了。
    重启以后第一次取这几组用了 6 秒。
  - 加密货币页：总市值 1.76 万亿美元、24 小时 −2.04%、比特币占比 54.4%；主流板块列出了 22 类里过了门槛的；
    表格两列对上了（BTC 市值 9556 亿美元、排名 1）。1440 宽时 K 线和板块并排，390 宽时上下排，没有横向溢出。
  - 「数据源：Yahoo Finance」点过去，那张卡打开了、滚到了屏幕里（面板不显示时平滑滚动走得慢，过了几秒才到）。
  - 灰掉的按钮透明度 0.4、鼠标是箭头，各有一句为什么。

## 12. 美股热力图按行业分组（方案 8.7，2026-12-09）

- Talyx 的标普 500 热力图按 GICS 11 个一级行业分组，行业是它写死在 `sp500_constituents.py` 里的一张表。
  这里不照抄它的表，改用成分股名单本来的出处：`backtest/rl_universe.json` 的标普 500 名单取自维基百科
  「List of S&P 500 companies」修订号 1384572480（页面最后编辑 2026-11-08），同一个修订号的表里就有「GICS Sector」一列。
  2026-12-09 按修订号取了一次 wikitext（`…/w/index.php?title=List_of_S%26P_500_companies&oldid=1384572480&action=raw`，
  一次请求），取 Symbol、GICS Sector 两列：503 行，和名单的 503 个代码逐个对得上，行业正好是 11 个。
  存在 `server/market/us_gics.py`（不放 .json：电脑版安装包只带 .py 源码和 `kanpan.spec` 里登记过的几个数据文件）。
- 和 Talyx 的表对过：两边都有的 480 只里 478 只一样，2 只不同：APP（维基这一版是通信服务，Talyx 是信息技术）、
  DD（维基这一版是工业，Talyx 是原材料），照维基这一版。名单里另有 23 只 Talyx 的表里没有（没去查各是什么原因）。
- 中文名照 Talyx 的 `modules/market/locales/zh-CN.json`：信息技术、医疗保健、金融、可选消费、通信服务、工业、必需消费、
  能源、公用事业、房地产、原材料。
- 页面：方块先按行业分组（组按总面积排），组够大（宽 64、高 48 以上）才写组名，这是原来热力图分组的规矩；
  列表多一列「行业」，鼠标停在方块上的读数里也有。
- 测试：`tests/test_market2_overview.py` 核对 `us_gics.py` 的代码和名单逐个对得上、11 个行业都有名字、
  503 只都分到了行业（没有落进「其他」的）。
- 验到哪里（12-09 上午，浏览器面板，Chromium）：真实行情 503 只都分到了行业（工业 83、信息技术 76、金融 76……能源 21）；
  1440 宽 11 个组名都写出来了，390 宽写出 8 个（公用事业、房地产、原材料三组太小，不写组名）；列表的「行业」一列对。

## 13. 永续合约的三样数据：给图表的三个只读工具（2026-12-09）

- 谁要的：图表会话 12-09 在 `docs/tx-chart-notes.md` 3.5 写给行情模块——Talyx 的三个内置指标（资金费率、未平仓合约量、
  期现基差）取它 Market 模块的永续合约数据，图表这边已经照约定写好了取数和对齐（`server/chart/derivs.py`），等行情模块
  登记 `market_funding_rates`、`market_open_interest`、`market_mark_index` 三个工具。参数、返回、报错都照那张表做，
  图表那边不用改。
- 数据：`data/futures.py`，币安 U 本位永续的公开行情 `fapi.binance.com`（不要密钥，只有行情接口）：资金费率
  `/fapi/v1/fundingRate`、未平仓合约量 `/futures/data/openInterestHist`（只有最近 30 天）、标记价 K 线
  `/fapi/v1/markPriceKlines`、指数价 K 线 `/fapi/v1/indexPriceKlines`（指数价按 `pair` 取，和交易对同名）。
  标记价和指数价按每根的开始时刻配对，两样都有的那几根才给；`last_final` 看给出来的最后一根结束了没有。
- 2026-12-09 从这台电脑实测：
  - 四个接口都通（ping 60 毫秒左右）。标记价、指数价 K 线 limit 4 时响应头的权重是 1、2。
  - 只给 `endTime` 时，四个接口都是从这个时刻往前数 limit 条（用三天前的时刻各试了一次），图表要的"截到最后一根"可以直接用。
  - 资金费率的结算时刻偶尔带几毫秒（见到过 …400002），按秒取整。
  - 没有这个永续合约时：两个 K 线接口回 HTTP 400（`Invalid symbol.` / `Invalid pair.`），资金费率和未平仓合约量却回空列表、HTTP 200。
    所以"要最新的却一条都没有"按取不到处理（DataError，说"多半是没有这个永续合约"；资金费率另说"或者刚上市、还没结算过"）；
    给了 `end`（要以前的）时空着是可能的（那时还没上市），返回空列表加一句说明。
- 工具：在 `server/market/api.py` 里登记，`effects` 只有 `["read"]`，给助手也给图表（图表经 `deps.registry.read` 调）。
  参数不对抛 ValueError（不发请求），取不到抛 DataError。同样的参数 30 秒内用上次的结果，取不到的也记 30 秒
  （一张图要三样，没有永续合约的币不用每次刷新都再问一遍）。
- 数据源页多一行「Binance 合约公开行情」（`data/health.py`），「测一下」取一条比特币永续的资金费率。
- 测试：`tests/test_market2_futures.py`（替身是 12-09 录的 `tests/market2_samples/fapi_*.json`，时钟换成录的时刻，
  不看本机时间）。最后一条把图表那边真的对齐代码接上真的注册表和这三个工具：基差、资金费率、未平仓合约量的开高低收
  和直接按样例算的一样。`stockagent.brain.setup check` 说定义文件和代码一致：导出的定义只收模块 `api.py` 里静态的 `TOOLS` 表（`tools.module_tool_definitions`），行情模块的工具是起服务时才建的，不在里面，所以不用重新导出。
- 局限：只有币安一家（Talyx 的期现基差也只在同时有标记价、指数价的交易所上）；未平仓合约量只有最近 30 天，
  更早的图表那边空着。没去比对别家交易所的数。
- 一个小毛病，没改：给没有永续合约的币要标记价、指数价时，币安回 HTTP 400，`data/http.get` 照常记成一次失败，数据源页上
  「Binance 合约公开行情」会排到"出问题"那一堆、写着 HTTP 400，直到下一次成功（或者点「测一下」）。其实来源没坏。
  要避开得先多问一次"有没有这个合约"（每个币多一个请求，刚上市还没结算过的会被误判），或者改 `http.get` 的记账规矩，
  两样都没做。

## 14. 给 README 的一段（草稿）

README 归 leader 改，这里没动；可以用下面这段（数字对过代码，局限取自第 7、9、11 节）：

> ### 看板：五个市场、事件、自选表、公式选股、数据源
>
> 从顶栏的「看板」进去，五栏：
> - 总览：A 股（8 个指数）、港股（3 个）、美股（4 个）、全球、加密货币各一页，有分时、涨跌分布、热力图和涨跌榜。A 股热力图
>   按行业、概念、地域等分块，点一块看成分股；美股热力图画标普500 成分股，按 GICS 11 个一级行业分组。港股没有热力图，
>   涨跌家数点了才统计（要十几秒）；美股的涨跌分布和榜单只在标普500 成分股里。全球页是外盘指数、汇率、商品期货和主要加密货币。
> - 事件：财报、分红送转、限售解禁、宏观和财经事件，按日期（最多 31 天）或按自选表看；港股没有财报日期。
> - 自选表：可以建多个、分组，一个表最多 200 只；默认那个和行情页的自选是同一份。
> - 公式选股：在一个股票池里用一句公式筛（如 `0 < 市盈率 < 20 and 总市值 > 100亿`），按写明的规则算，每次的结果都记下来。
> - 数据源：21 个公开接口这次启动以来的状况，每个能「测一下」；也能录 A 股分笔和加密货币成交，给图表的足迹图、Delta、CVD 用。
>   另有 10 个默认关着、自己打开的：
>   - 不要密钥，点「打开」就行：Yahoo Finance（全球页多出波动率、利率）、贵金属现货（黄金、白银）、CoinGecko（加密货币页多出
>     总市值和板块）。贵金属的历史（Dukascopy）从开发用的电脑一直没连上，只验过 Swissquote 的报价。
>   - 要自己的密钥：Tushare Pro、Alpaca、Sharadar、Databento，在这一页填上密钥再打开；都没有用真实密钥验证过。
>   - 本机程序：MT5、IB Gateway / TWS、富途 OpenD，只取行情、不下单。要先开着那个程序、装上它的 Python 包（MT5 只有
>     Windows 版），安装包里用不了；只用替身测过，没连过真的。
>
> 助手多了 11 个只读的行情工具（总览、榜单、板块、事件、永续合约的资金费率等、从打开的数据源取 K 线和报价、录到的订单流）。
>
> 局限：数据来自公开接口，可能限流或改版，取不到时页面写明原因、可以重试。iPhone 版没有这一页。在 Chromium 内核的浏览器里
> 点过、截过图，在 WebKit 里截过静止的样子；电脑版的真窗口里没看过。
>
> 这一页只看行情和事件，没有任何下单能力；公式选股只是按你写的条件机械地筛，不是推荐。策略是纪律，不是预测。

要 leader 定的一条：Yahoo Finance 的请求头。12-09 上午 10 点前后发现它的 429 跟着请求头走：带项目共用的那串冒充 Chrome 浏览器的
User-Agent 回 429，照实写成取数客户端的（`data/providers/yahoo.py` 的 `USER_AGENT`）同一时间取到了，就只给这一家换了（没有
cookie 握手、没换域名）。leader 05:35 那条消息（12-09 中午才送到）说过"不要用换 UA 这类办法绕 429"。要改回共用的那串，
就是删掉 `yahoo.py` 里设请求头那一行，之后它多半回 429、数据源页显示"被限流"，上面 README 那段里 Yahoo 的说法也要跟着改。

**leader 12-09 中午定了：留着**（这一段是 leader 加的）。理由、界线、以后这个请求头也被限流时怎么办，写在
`docs/terminal-plan.md` 8.11 和 `yahoo.py` 的 `USER_AGENT` 上面；`test_request_rules` 加了"429 只发一次、不带 cookie"。
leader 12:13~12:15 照页面的用法取了 5 次，都取到了（^VIX 报价、AAPL「测一下」和日 K、00700.HK 日 K、AAPL 5 分钟），
`yahoo.py` 的 `verified` 和 README 看板一节跟着改了；README 那一节也对到了上面这版草稿（3b3ebe2）。

**leader 12-09 傍晚改了一条测试**（这一段是 leader 加的）：`tests/test_market2_providers.py` 的 `test_hub_settings_secrets_and_file` 在 GitHub 的 Windows 机器上不过——查的是设置文件的权限位 0o600，Windows 上没有这回事（读到的是 0o666）。照项目里别处的写法只在 POSIX 上查，读文件时写明 utf-8；`providers.py` 没动。
