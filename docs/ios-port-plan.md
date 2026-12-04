# iPhone 版（Swift）这一轮要跟上的东西

leader 写的任务说明。原计划另开一个 ios 会话，后来改由 audit 会话兼做（下文的"ios 会话"就是它）。分工和规矩见 `docs/team-2026-12-03.md`（先读）；iPhone 版本身怎么回事见 `ios/README.md` 和 `docs/ios-swift-plan.md`。

## 1. 要达成什么

`CLAUDE.md` 的规矩是"一处改动，两边都改"：手机会用到的后端逻辑改了，Swift 版要做同样的改动，两边的测试都要过。这一轮 Python 后端加了选股和策略信号，还会加选股记录、助手的两个工具、自有的买卖策略，并修一批 bug。做完以后下面几条要成立：

1. Swift 版有和 Python 版一样的选股、策略信号、选股记录接口（`docs/strategy-plan.md` 第 6 节），同样的请求得到同样的结果（对照素材核对），`/api/status` 里有 `features`。
2. 助手的新工具、提示词、新增的策略和 Python 版一致（`shared.json` 重新导出，工具的对照测试通过）。
3. 查错查出来的、Swift 版也有的 bug 都修了（见第 3 节）。
4. `swift test --package-path ios/KanpanCore` 全过；`./run.sh test` 里的 `tests/test_ios_*.py` 全过。
5. App 能编译（`xcodebuild … build`）。**不装到模拟器**：模拟器里那个 Kanpan 是之前留下的，别停、别重装；要不要装新的由用户定。
6. 用 `kanpan-serve`（端口 8100）起 Swift 版的服务，在浏览器里把选股、策略信号走一遍，和 Python 版（端口 8024）同一时刻的结果对一下。

## 2. 分两个阶段

Python 那边还在改（strategy 会话在做第 3~6 步和修 bug），所以分两段。

**第一阶段（现在就做）**——已经定稿、已经提交的部分：

1. Swift 版自己的 bug：A3、A8（见第 3 节）。先做这两个，各配测试，单独提交。
2. 选股：排行榜数据源、股票池（翻页、并发、缓存、指数成分）、选股引擎、8 个内置选股策略、`GET /api/screen/meta`、`POST /api/screen`、`/api/status` 的 `features`。Python 在提交 `a5c34be`。
3. 策略信号：`GET /api/signals`、`GET /api/signals/watchlist`。Python 在提交 `d58e547`。

**第二阶段（等 leader 通知 strategy 全部做完）**：

4. 选股记录和事后跟踪、助手的两个新工具和提示词、自有的买卖策略（新增的策略）。
5. Python 那边修的 bug 里 Swift 版要跟着改的（见第 3 节），以及第一阶段之后 Python 后端的其余改动：`git log <第一阶段对照的提交>..HEAD -- stockagent ':!stockagent/web'` 逐个看。
6. `ios/shared_data.py export`、`ios/fixtures.py expect`，全部测试，编译，用 `kanpan-serve` 走一遍，填「完成情况」。

第一阶段做完就停下来汇报（最后一条消息里写清对照到了 Python 的哪个提交）。

**第二阶段开始时的补充（leader，2026-12-03 夜）**——strategy 的第 3~6 步、查错归它的七条、R1~R5 都提交了，可以开始：

- **对照的 Python 提交**：先按 `9d057c8` 做（后端代码最后改在 `727fb2b`，之后的 `e6648c9` 只改了一条测试）。leader 第二轮复查又提了 R6~R8 和测试的断网保护（`docs/team-2026-12-03.md` 最后一节），strategy 正在改，改动很小；它提交后 leader 会告诉你提交号，你在最后把这几处补上，并以那个提交重新 `expect` / `export` 一遍。
- **要搬的东西，strategy 逐条列好了**，在 `docs/strategy-plan.md` 第 11 节每一步末尾的「Swift 版要跟着改的」：R1~R5（`280deb1`）、三个自有策略（`ee092ed`，注意 pandas 的指数加权标准差是带偏差修正的）、A4 / A5 / A6 / A7 / A16、科创板成交量、ETF 的涨跌幅（`9b3a2cc`、`727fb2b`：ETF 取日 K 时顺带取一次行情，看涨停价）。加上选股记录和事后跟踪（`6b07a13`，含 R3 的除权标注和复权修正、R5 的去重）、助手的两个工具和提示词、演示模式的两条脚本（`081cb19`）。以 `git log d58e547..<对照的提交> -- stockagent ':!stockagent/web'` 为准，别漏。
- **A7、科创板成交量、ETF 的涨跌幅现在的对照素材碰不到**（strategy 改完 Python，`tests/test_ios_fixtures.py` 没有因为这三处报错）。请各加一个对照场景（A 股加仓日触发止损、科创板股票的行情 / 日 K / 分时、一只 20% 的 ETF 和一只 10% 的 ETF），让两边以后改坏了有东西拦着。A6 在 Swift 接口层的表现（`1e999`、几百位整数是不是回 400）也核对一下。
- **腾讯的复权接口 2026-12-03 22:30 起在限流**（HTTP 501，一般一个多小时恢复）。第 1 节第 6 条的联网核对放到最后做、只发必要的几次请求；碰到 501 就不要再试，写进「完成情况」。
- 网页不归你。重新编译 App 会带上 ui 会话的新网页（选股页、策略信号、选股记录），正好用 `kanpan-serve` 看一遍这些页面在 Swift 版的服务上能不能用。
- 做完填第 5、6 节，照第一阶段的格式汇报：哪些做了、怎么验证的、哪些没做没验证。

## 3. 要修的 bug

细节、复现办法、建议的改法都在 `docs/bug-audit-2026-12-03.md`；怎么分的在 `docs/team-2026-12-03.md`「查错结果怎么分」。

| 编号 | 哪个阶段 | 说明 |
|---|---|---|
| A3 | 一 | `API/Guard.swift` 的本机地址判断被 `127.` 开头的域名绕过。照 Python 的修法（`0166f99`）：`127.x` 只认 IP 写法 |
| A8 | 一 | `Int(Double)` 超出范围闪退（`Backtest/Strategies.swift:44`、`API/Params.swift:54`），连同 `AI/Wire.swift:213`、`Data/News.swift:143` 两处一起改成转不了就按"参数不正确"报，不闪退 |
| A2 | 一 | 改口令后旧登录还有效。先看 Swift 版有没有口令登录：没有就不适用，写一句 |
| A4 | 二 | 网格多算一格（等 strategy 改完 Python，照着改 `Backtest/Strategies.swift`） |
| A5 | 二 | 寻优选卡玛时没有过拟合提醒（`Backtest/Runner.swift`） |
| A7 | 二 | T+1 加仓日不查止损（`Backtest/Engine.swift`），规矩写在团队文档里 |
| A16 | 二 | `HK` 开头的美股代码（`Market/Markets.swift`） |
| 科创板成交量 | 二 | 放大了 100 倍（`Data/Tencent.swift`，等 strategy 的结论） |
| A6、A13、A14、A15 | — | 只是 Python 的问题；A6 在 Swift 版的对应表现就是 A8 |

## 4. 做的时候注意

- **和 Python 逐项对照**，照之前几个阶段的做法（`Stage1ParityTests` ~ `Stage3ParityTests`、`ToolParityTests`）：Python 用录好的数据源返回算出期望结果，Swift 测试读同一份素材。测试不联网。选股的录制样本 Python 那边已经有一份（`tests/rank_samples.json`），能共用就共用。
- **给人看的文字只有一份**：选股策略的说明、规则、局限、字段的名词解释、免责说明、信号的各种提示，都由后端给出（接口文档里的约定）。静态的那些（`meta` 里的内容）建议由 `ios/shared_data.py` 从 Python 导出，Swift 直接读，不要在 Swift 里再抄一遍；动态拼出来的句子两边要逐字一致，用对照素材核对。
- **Python 的工作区里可能有 strategy 改到一半的文件**。生成对照素材、导出共用数据时要对着已经提交的代码：`git archive <提交> | tar -x -C <临时目录>` 解一份干净的副本，在副本上跑（audit 会话就是这么做的）。第一阶段导出的 `shared.json` 到第二阶段还要重新导出一次；这期间 `tests/test_ios_shared_data.py` 对着工作区会失败，是预期的。
- **数据源的规矩**（单位、每页上限、哪些板块字段不全、缓存多久、取不全时报错不拿残缺的池接着筛）写在 `stockagent/data/tencent.py`、`data/service.py` 的注释和 `docs/strategy-plan.md` 第 11 节，照搬，不要自己重新试接口。要联网核对时克制：腾讯的复权接口取得太密会被封一个多小时。
- **Swift 版只用系统自带的框架**，这条不变。
- 改了网页会用到的行为要让网页两边都能用：页面按 `/api/status` 的 `features` 决定显不显示新功能，Swift 版搬完一项再把那一项加进 `features`。
- `ios/README.md` 里的命令和说明有变化的，一起更新（这个文件归你）。

## 5. 给 README / CLAUDE.md 的补充

第一阶段（选股、策略信号）留下的，要不要写进 README / CLAUDE.md 由 leader 定：

- **选股、信号的对照素材有一半是合成的**：期望结果 `expected/screen.json` 由 `ios/fixtures.py expect` 用 Python 版算；数据源 `recorded/screen.json` 也是 `expect` 生成的（固定种子 `SCREEN_SEED`；K 线和个股行情用 `recorded/stage1.json`，排行榜整池和批量行情照 `tests/rank_samples.json` 造），`check` 连它一起核对，所以 `tests/rank_samples.json` 改了也要重新 `expect`。分五组（`closed`、`open`、`preopen`、`faults_a`、`faults_b`），各有自己的「现在」和故障；每组记 `keys`（从共用的 `responses` 里取哪些）和 `overrides`（这一组的故障、改过的批量行情），Swift 按"阶段 1 → keys → overrides，后面的盖前面"拼出数据源。每个场景单独起一个应用跑，缓存不串。加了场景要在 `ScreenParityTests` 里加测试（`testEveryScenarioIsCovered` 会报）。
- **翻过页的股票池整池都录**（`SyntheticSource.whole_boards`）：Python 版翻页时 `pool.map` 4 页一起取，某页出错后排队的页被取消、已经开始的照样取完，取过哪几页看线程先后，只录取过的页每次生成的素材都不一样。代价是 Swift 在同一个池里多取了 Python 没取的页时，"没录到的请求"那项比较看不出来。Swift 的 `DataService.rankAll` 行为和 Python 一样（R4 说的"全部取完"复查时没复现）。
- **自选股几个市场都有时的 `as_of`**：Python 版 `_benchmarks` 遍历 set，取哪个基准的时间看 `PYTHONHASHSEED`；Swift 版按 A 股、港股、美股的顺序。素材里同时查几个基准的批量行情把港股、美股基准的时间留空，并按各种顺序都录一份；盘中的场景里前面的步骤不能先把单个基准的行情缓存下来（所以 `open/watchlist` 单独一个场景）。
- **请求参数照 pydantic 2 校验**（`API/Params.swift`）：整数字符串（前后空白含 Unicode 空白、正负号、数字之间单个下划线、`.0` 结尾）、布尔值（不分大小写的 true/false/yes/no/on/off/t/f/y/n/1/0，数字 0 和 1）、列表超长只报字段名、元素不对报下标，和 FastAPI 的 422 一样。只在离谱的输入上不同：超过 Int64 的整数 Swift 回 422，Python 能读，再按范围回 400。
- **选股记录**：第一阶段没搬，`/api/screen/runs` 四个接口回 501。第二阶段搬完了，`KanpanAPI.pending` 清空；`features` 仍是 `["screen", "signals"]`（和 Python 的 `FEATURES` 一样）。
- **重新生成素材时换掉选股结果里随机的 `id`**：第二阶段做了，见下面第二阶段的第一条。
- **自定义条件的表达式写错**：d58e547 的 `GET /api/signals?strategy=custom` 漏成 500「服务内部出错」，Swift 回 400 并说明哪里错（`ScreenTests.testCustomSignalWithBadExpressionIsABadRequest`）。R6（`70e02d5`）以后 Python 也回 400，第二阶段放进了对照素材（`closed/signals_errors`）。

第二阶段（选股记录、助手的两个工具、自有策略、Python 修的 bug）留下的：

- **选股记录的编号、时间按结构换成占位**（`ios/fixtures.py` 的 `normalize_run`，`ScreenParityTests.normalize` 照做）：`type` 是 screen / screen_track / backtest 的字典，或者同时带 `created_at` 和 `universe` 的（记录列表的项），字符串的 `id` 换成 `"<id>"`、数字的 `created_at` 换成 0；任何地方的 `run_id` 换成 `"<id>"`。场景里的 `{last_id}` 换成上一个带 `id` 的返回里的编号（和 `Stage2ParityTests` 一样）。
- **事后跟踪拿手工记录直接算**（`track` 组，`TRACK_RECORDS` 4 条）：记录要在几个月以前才有除权和可比的涨跌，走接口造不出来。除权核对要取几根按"今天"算：Python 把 `tencent.date.today()` 冻结成录制时刻的本机日期，Swift 用 `Day.today(clock(), TimeZone.current)`。录制时刻是 UTC 12:13，本机时区在 UTC−12 到 +11 之间都是 2026-12-01；在 UTC+12 及以东的机器上（比如新西兰）"今天"是第二天，取的根数和素材里的不一样，`check` 和这组 Swift 测试都会对不上。除权核对那一页（`kline/kline?param=<代码>,day,,,<根数>`）由录到的 2000 根那页切最后几根（`KlineSlicer`）。
- **科创板、ETF 的素材是合成的**（`rules` 组）：`sh688981` 用阶段 1 茅台的行情、K 线、分时改代码（成交量按股，不乘 100）；三只 ETF 用 510300 的改——`sz159915` 行情里的涨停价是昨收 × 1.2，`sz159919` 是 × 1.1，`sh588000` 取不到行情（按代码算 20%）。2026-10-21 涨 12%（开盘 = 收盘 = 最高），10-22 开盘跌 13%、收盘跌 14%。从 10-21 起买入持有：10% 的那只当天涨停买不进、第二天开盘买，20% 的两只当天买进。带 10% 移动止损的三条都在 10-22 按开盘价卖出：引擎只把"一字跌停"（最高 = 最低，收在跌停）当成卖不出，两边一样；10% 的 ETF 开盘跌 13% 现实里不会有，只为让两边走同一条路。
- **午休的素材**（`lunch` 组，2026-12-01 12:00 北京时间）：R8 的"今天的数据还没定下来……之后还会变"午休时也要出现，排行榜池和自选股池各一个场景。
- **A7 的三个场景用离线的合成行情**（`offline_frame`）：网格回测分别带止损、移动止损、止盈，都在加仓那天触发（比如止损那条 2024-08-06 加仓 300 股、当天止损卖出能卖的 1500 股，当天买的 300 股 08-07 开盘卖）。
- **已知的分歧，没放进对照**：
  - 表达式里两个几百位的整数相除：Python 精确算出 1.0，Swift 报"表达式里的数字太大，算不了"（`Scalar.big` 只表示"大到算不了"，不做大整数运算）。表达式有 600 字符的上限，对照里每条只放一个 310 位的数。
  - 请求体里原样写一个 400 位的整数参数：Swift 读成无穷大，回 400"参数 … 不是有效数字"；Python 回 400，说类型不对。都是 400，文字不同；`BigNumberTests.testHugeStrategyParamsAreReadable400s` 只核对 Swift 这边（还有 `1e999`、`"inf"`，都不发请求）。
  - 第一阶段写的"超过 Int64 的整数 Swift 回 422"仍然成立。
- **不搬的**：演示模式的两条脚本（`081cb19`）——Swift 版没有演示大脑；三个自有策略的评估脚本（`ee092ed`、`b7c7f38`，`backtest/strategy_eval.py`）是离线工具，网页和助手不调用。
- **`ios/compare_live.py` 没有选股、信号、选股记录这几个接口**：这次的联网对照用的是临时脚本（见第 6 节）。

## 6. 完成情况

**第一阶段：第 1~3 项做完了**（2026-12-03，audit 会话）。对照的 Python 提交是 `d58e547`（选股从 `a5c34be` 起，`d58e547` 包含它）；对照素材和 `shared.json` 都在 `git archive d58e547` 解出的干净副本上生成。

| 项 | 提交 | 说明 |
|---|---|---|
| A3 | `99ed0ab` | `Guard.isLocalAddress` 的 `127.x` 只认 IP 写法；回归测试 `ServerTests.testOutsideNamesThatLookLocalAreRefused` |
| A8 | `408fd42` | 四处 `Int(Double)` 改成 `Int(exactly:)`，转不了按参数不正确报，不闪退；回归测试 `BigNumberTests` |
| A2 | — | 不适用：iPhone 版不设访问口令，`/api/login` 直接算成功，没有可以失效的登录 |
| 选股、策略信号 | `7119b61` | 第 2 节第 2、3 项的全部接口，`/api/status` 的 `features` 是 `["screen", "signals"]` |

怎么验证的：

- `swift test --package-path ios/KanpanCore`：190 个全过（新加 25 个：`ScreenParityTests` 19 个场景加一个覆盖检查，`ScreenTests` 5 个）。
- 在 d58e547 的副本上：`ios/fixtures.py check` 连跑 5 次都一致；`pytest tests/test_ios_fixtures.py tests/test_ios_shared_data.py` 通过；已有的期望结果和录制素材重新生成后逐字节不变。
- `xcodebuild -project ios/Kanpan.xcodeproj -scheme Kanpan -configuration Release -destination 'generic/platform=iOS Simulator' build`（中间文件放临时目录）：编译通过。没装到模拟器。

没做的、没验证的：

- 第二阶段全部：`6b07a13` 选股记录和事后跟踪、`081cb19` 助手的两个新工具和提示词、`ee092ed` / `b7c7f38` 自有的买卖策略、`280deb1` R1~R5、A4 `3493ded`、A5 `5c865e7`、A7 `4c48db0`、A16 `39592d7`、科创板成交量 `24d4f1d`（A6 `b7a3425` 只是 Python 的事，Swift 对应的 A8 已修）。以 `git log d58e547..HEAD -- stockagent ':!stockagent/web'` 为准。
- 第二阶段做完之前，对着工作区（HEAD）跑 `tests/test_ios_fixtures.py`、`tests/test_ios_shared_data.py` 会失败，是预期的：2026-12-03 跑过，stage2、backtest、screen、tools 的期望结果和 `recorded/screen.json` 对不上，`shared.json` 过期。
- 没走真实网络：排行榜整池是合成的，K 线和个股行情是阶段 1 录的。第 1 节第 6 条（`kanpan-serve` 起服务，和 Python 版同一时刻对一遍）没做，留到第二阶段一起做。
- 没在模拟器、真机上跑。

**第二阶段：做完了**（2026-12-04，audit 会话）。对照的 Python 提交是 `b7a3b98`（R6~R8 和断网保护之后；到 `37bc9ef` 为止后端和测试没再变）；对照素材和 `shared.json` 在 `git archive c19e203` 解出的干净副本上生成。Swift 的改动、对照素材和测试都在提交 `f46de0a`。

| 项 | Python 提交 | Swift 改在哪 | 对照 / 测试 |
|---|---|---|---|
| 选股记录和事后跟踪（含 R3 的除权核对、R5 的去重） | `6b07a13` | `Store.swift`（`screen_runs` 表、上限 500、同一天同样的选股只留一条）、新文件 `Screen/ScreenTrack.swift`、`Tencent.corporateActions`、`DataService.corporateActions`、`ScreenRoutes.swift`；`KanpanAPI.pending` 清空 | 场景 `closed/runs`（21 步：存、取、跟踪、去重、`limit`、`save=false`、删除、404 和 400）；`track` 组 4 条记录；去重键 3 条 |
| 助手的两个工具、提示词 | `081cb19` | `AI/Tools.swift`；提示词在 `shared.json` | `closed` 组直接调 21 次工具（参数校验、自选股、金额按亿元）；工具调用的说明文字 10 条（`ai.json`）；工具数 16 |
| R1~R5 | `280deb1` | `Screen.swift`、`Boards.swift`、`Signals.swift` | 原有的选股、信号场景重新生成后对上 |
| 三个自有策略 | `ee092ed` | `Strategies.swift`（预热、每月调整）、`Numerics.ewmStd`（和 pandas 一样带偏差修正） | 回测 6 条（默认参数、小参数各一）、参数校验；信号场景里三个各一 |
| A4 网格 | `3493ded` | `Strategies.swift` | 回测里的网格用例 |
| A5 卡玛 | `5c865e7` | `Runner.swift` | `stage2` 的寻优（按卡玛排序那条） |
| A6 超大的数 | `b7a3425` | `Expr.swift`（`Scalar.big`）、`Strategies.swift`（`"inf"`、`"1e999"`、1e300） | 表达式 27 条、参数若干；`BigNumberTests.testHugeStrategyParamsAreReadable400s` |
| A7 加仓日查止损 | `4c48db0` | `Engine.swift`（`pendingExit`） | 网格回测带止损、移动止损、止盈各一条，都在加仓那天触发 |
| A16 | `39592d7` | `Markets.swift` | 代码解析加 9 种写法 |
| 科创板成交量 | `24d4f1d` | `Tencent.volumeMult` | `rules/star`：688981 的行情、日 K、周 K、分时、指标 |
| ETF 的涨跌幅 | `9b3a2cc`、`727fb2b` | `PriceLimits.pct(…, etfTodayPct:)`、`DataService.etfLimitToday` | 规则 17 条（`markets.json`）；`rules/etf`：20%、10%、取不到行情的三只各两条回测；`MarketsTests.testETFLimitsFollowTodaysQuote` |
| R6 | `70e02d5` | `Strategies.normalize` 先解析表达式 | `closed/signals_errors` 和回测参数里的语法错 |
| R7 | `b5b47a2` | `Strategies.swift`：吊灯止损预热 `3 × max(entry, atr_period)` | 回测、信号里的吊灯止损（默认参数预热 170 根） |
| R8 | `ef37c5f` | `MarketHours.dayBarPending`、`Boards.swift`、`Screen.swift`（自选股池） | `lunch` 组两个场景；`markets.json` 的 `day_bars`、`MarketsTests.testDayBarTimingLikePython` |
| 断网保护 | `b7a3b98` | 不涉及 Swift | `./run.sh test` 带着它跑 |

怎么验证的：

- `swift test --package-path ios/KanpanCore`：201 个全过。第二阶段新加 11 个（`ScreenParityTests` 8 个、`MarketsTests` 2 个、`BigNumberTests` 1 个）；改了三处原有的断言：工具数 14 → 16 两处，`ServerTests` 里选股记录从 501 改成真的 200 / 404。
- 在 `c19e203` 的副本上 `ios/shared_data.py export`、`ios/fixtures.py expect`，`check` 跑两次都一致；拷回工作区后 `./run.sh test` 679 个全过（含 `tests/test_ios_fixtures.py`、`tests/test_ios_shared_data.py`）。
- `xcodebuild -project ios/Kanpan.xcodeproj -scheme Kanpan -configuration Release -destination 'generic/platform=iOS Simulator' build`（中间文件放临时目录）：编译通过，只有 AppIntents 那条常见的提示。没装到模拟器。
- 联网对照（2026-12-04 07:50~08:15 东京时间，三个市场都不在交易时段，数据是 12-03 收盘的）：`kanpan-serve`（8100）和 Python 版（8024）各用新的临时数据目录，同一时刻请求 `/api/status`、`/api/screen/meta`、沪深300「低估值」选股（72 只符合、列出 30 只）、选股记录列表（同样的选股跑两次只留一条）、事后跟踪（同一个交易日，不可比）、茅台的全部策略信号、自选股的三周期表决信号，换掉编号和时间后两边一致。没有碰到 501。
- 浏览器面板里用 Swift 版的服务走了选股页（选股、记进记录、记录列表和跟踪）和茅台的策略信号页（三个自有策略都在），接口都是 200。控制台有一条 Service Worker 注册失败的报错，Python 版的服务上一样有（第一阶段也记过，是面板的事）。

没做的、没验证的：

- 联网对照只在收盘后做了一次：盘中和午休的"还会变"提示（R8）只靠合成素材核对；港股池、科创板和 ETF 的真实行情、事后跟踪的除权和复权修正没有联网核对过。
- 没在模拟器、真机上跑；网页只在浏览器面板里配 Swift 版的服务看过，没在 App 的 WKWebView 里看。
- 第 5 节"已知的分歧"三条没有改，留着。

**之后的改动（2026-12-04 下午，leader）**：在真实的交易时段里发现的两处，Python 和 Swift 在同一个提交里一起改。

| 项 | 提交 | 说明 |
|---|---|---|
| 翻页时漏掉的股票，提示说清是哪一份名单里的 | `e668ec5` | `Screen.loadPool` 和 Python 的 `_load_pool` 一样分三种说法；`DataService.indexMembers` 返回 `IndexMembers`（名单 + 漏掉的只数）。素材里中证500 的名单加了一只漏掉的 |
| 回测只用定下来的日 K | `04b96a6` | `completeBars` 挪到 `BacktestData` 的扩展上（回测拿到的是这个协议），`Runner.prepare` 去掉今天没定下来的那根并加一条提示。素材的盘中那一组（`open`）加了 `backtest` 场景，对应 `ScreenParityTests.testOpenBacktests` |

- `ios/fixtures.py` 的 `normalize_run`（和 `ScreenParityTests.normalize`）认的记录类型加了对比、寻优：它们的结果也带随机编号，放进选股那组素材时要换成占位。
- `swift test` 202 个全过，`./run.sh test` 684 个全过，`ios/fixtures.py check` 跑两次一致。App 重新编译通过（`xcodebuild`，给模拟器用的 Release 版）；没装到模拟器，没在 App 里看。
