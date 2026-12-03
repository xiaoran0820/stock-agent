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

（ios 会话填：以后改这部分的人需要知道的坑和不变量。）

## 6. 完成情况

（ios 会话填：做了什么、在哪些提交里；对照到 Python 的哪个提交；怎么验证的、结果如何；没做的、没验证的、没把握的。）
