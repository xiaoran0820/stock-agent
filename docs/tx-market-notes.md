# 行情模块（tx-market）笔记

终端版改造里"行情"这一块：市场总览、事件日历、多个自选表、公式选股、分钟 K 线、加密货币、数据源页。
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
| `backend/board_services/constants.py`、`global_overview.py` | 全球看板的默认分组：亚太、美洲、欧洲、波动率、利率、汇率、商品和金属、加密货币（这里做了其中六组，见第 3 节） |
| `backend/board_services/equities_cn.py`、`equities_hk.py`、`equities_us.py` | 三个市场的看板各放什么：指数、涨跌家数、涨跌分布、榜单 |
| `backend/board_services/crypto_overview.py` | 加密货币只看对 USDT 的、去掉稳定币，按成交额排 |
| `backend/board_services/events_view.py`、`backend/intel_providers/calendar.py`、`earnings.py` | 宏观日历用华尔街见闻（它还用 ForexFactory，这里没用）；美股财报用纳斯达克的接口，要带浏览器那样的请求头 |
| `backend/watchlists.py`、`frontend/board/watchlistHelpers.ts` | 自选表可以分组、组可以折叠、组内可以排序，一个表最多 200 只 |
| `frontend/board/MapView.tsx` | 热力图是"按板块分组、面积按市值或成交额、颜色按涨跌"的方块图（squarified treemap）；网页里会照这个算法自己写 |
| `frontend/board/sourceHealth.ts` | 数据源每一行的状态怎么叫、出问题的固定排在最前 |

没照搬的：Talyx 的 MT5、实盘相关的都没做（它自己也不下真实订单）；它要密钥的数据源（付费行情）这里都没有。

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
| 宏观数据日历 | 华尔街见闻 `apiv1/finance/macrodatas` | 不分页，一次给整段，带重要性 1~3 |
| 加密货币 | 币安 `data-api.binance.vision` | 见下 |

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
     `GET /api/market/heatmap/members?code=pt…` 看成分股；美股 `market=US` 按标普 500 个股画。板块没取全就报错。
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

## 5. 公式的安全

自己写的词法（只认数、字段名、函数名、`+ - * / ( ) ,`、比较符、`and or not && || !`）和 Pratt 语法分析，
求值走自己的树，不用 `eval`，也不经过 Python 的 `ast`；长度 500 字符、200 个节点、嵌套 40 层封顶；
`__import__`、属性访问、下标、引号一律在词法阶段就被拒。缺数据按三值逻辑（"不知道"），最后是"不知道"的按不符合，并说明几只。

## 6. 局限和没做的

- 港股没有热力图（没找到不要密钥、能用的港股行业分类）；美股热力图没有行业分组，按个股画。
- 美股没有全市场排行榜，涨跌分布和榜单只在标普 500 成分股里（名单是 `backtest/rl_universe.json` 里 2026-11-30 读的）。
- 全球看板没有波动率、利率两组；新浪、币安的品种没有分时图。
- 港股的分钟 K 线是由分时合成的近似值，只有 5 个交易日；港股的财报日期没有。
- 东方财富财报预约在财报季很多：2026-10-20~31 这 12 天有 5526 条，按 1 次/秒翻 12 页要 40 秒左右；
  超过 12 页（6000 条）就报"请缩小日期范围"。结果缓存 30 分钟。
- A 股年报的预约要到 12 月底、1 月才公布，12 月初查不到 2026 年报的预约（接口回"没有数据"，不是故障）。
- 已有函数里"接口回了内容、内容却不对"的情况（比如原来的 `tencent.quotes` 解析不出）不会报进数据源页，只有 HTTP 层的成败会；
  新加的函数会报。没有去改原来的函数。
- 公式选股的记录没有事后跟踪（原来的选股记录有）。
- `sources.py` 测数据源时，`eastmoney_article`（要给具体文章）和 `sina_history`（只有离线研究工具用）不在线测。

## 7. 验证记录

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

## 8. 还没做的（2026-12-08 晚，额度用完时停下）

- **前端一页都还没有**：看板（总览 / 事件 / 自选表 / 公式选股 / 数据源）、`web/css/market2.css`、`registry.js` 里的那一行。
  已定的做法、实测到的坑和写了一半的两个文件放在共享笔记目录的 `tx-market-frontend-wip/` 里（没放进仓库：
  写了一半的页面会引用还不存在的文件，`tests/test_web_assets.py` 会失败）。
- 所以也还没有在浏览器里按 1440 / 1024 / 390、深浅两套点过，没有截图。
- 方案 8.7 给 tx-market 的订单流数据、可登记的数据源（含要密钥的）不在这次的任务里，没做。
