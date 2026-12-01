# iPhone 版改用 Swift 的方案

2026-12-01 定。起因：现在的 iPhone 版把 Python 运行环境和 pandas、numpy 一起装进 App，瘦身后装好仍有 97.8 MB，其中看盘助手自己的代码和页面只有 1 MB。用户的要求：不用 Python，用 Swift 实现同样的功能；界面沿用网页，可以针对手机单独设计，手机上要用得舒服。

## 要做成什么

- iPhone 版不再带 Python：后端用 Swift 重写，功能和现在一样（行情、快讯、回测、强化学习、AI 助手、设置）。
- 界面沿用 `stockagent/web` 这套网页，按手机单独设计、调舒服。
- 电脑版（Mac、Windows、浏览器版）继续用 Python，不受影响。
- 体积：估计装好后 10 MB 以内（没做出来之前只是估计，阶段 0 实测后更新这里）。
- 启动：Python 版在模拟器里约 9 秒服务才应答（要先导入 pandas 等）；Swift 版目标 1 秒内出页面。

## 已经定下的做法

1. **界面沿用网页**。手机专属的设计加在同一套网页里（窄屏或 App 里才生效），不另抄一份，电脑和手机继续共用。
2. **手机内部开 HTTP 服务**，只监听 127.0.0.1，端口沿用 37415。不用自定义协议（WKURLSchemeHandler），因为页面用 EventSource 接收 AI 的实时输出（`web/js/api.js`），它在自定义协议上不可靠。地址不变还有个好处：页面存在 WKWebView 里的本地设置（主题等）按地址区分，换成 Swift 版后还在。
3. **数据原样沿用**：同一个 SQLite 文件（App 目录下的 `Library/Application Support/看盘助手/stockagent.db`）、同样的表结构（`stockagent/store.py`）、同样的 AI 设置文件（`ai_api.json`），bundle id 不变（`com.kanpanassistant.kanpan`）。覆盖安装后，自选股、对话、回测记录、AI 设置都在。
4. **不用第三方库**：网络和 JSON 用 Foundation，本地服务用 Network，页面用 WebKit，存储用 SQLite3，全是系统自带的。App 小，也没有依赖要跟着升级。
5. **核心逻辑放在一个 Swift 包里**（暂名 KanpanCore），在 Mac 上 `swift test` 就能跑测试，不用开模拟器；App 本身只是外壳加本地服务。
6. **Xcode 工程用 XcodeGen 从 `project.yml` 生成**（要 `brew install xcodegen`，装之前问用户）。手写 Xcode 工程文件容易出错。网页文件直接引用 `stockagent/web`，不复制一份。实现时有更好的办法可以换，在这里改掉。
7. **放在仓库的 `ios/` 目录**。目录不要叫 `vendor`、`.venv`、`.claude`：Claude 桌面应用搬会话文件夹时不会复制这些名字的目录。
8. **最低 iOS 15**，和现在一样。
9. **Python 版的 iPhone 包先留着**，直到 Swift 版功能齐全、验收通过（阶段 6）。

## 要搬的东西

行数不算空行和注释，合计约 6,000 行。

| 部分 | Python 文件（在 `stockagent/` 下） | 行数 | 要注意的 |
|---|---|---|---|
| 行情数据 | `data/http.py`、`tencent.py`、`news.py`、`service.py`、`adjust.py`，`markets.py`、`indicators.py` | 约 1,500 | 复权推导的坏点处理（`MIN_GOOD`、`GLITCH_DAYS`）要逐位一致；周线、月线原来靠 pandas 合成，要自己写 |
| 回测 | `backtest/engine.py`、`strategies.py`、`expr.py`、`metrics.py`、`runner.py` | 约 1,200 | 自定义条件的表达式解析要自己写；撮合规则见 README「回测是怎么算的」 |
| 强化学习 | `backtest/rl.py` | 约 700 | 随机数见下一节 |
| AI 助手 | `aiprofile.py`、`brain/wire.py`、`brain/direct.py`、`brain/prompts.py`、`brain/__init__.py`、`chat.py`、`tools.py` | 约 1,900 | CLAUDE.md 里「各家接口的差异」那一条一项都不能少；密钥只发往用户填的地址、不跟随跳转、不用环境变量里的凭据 |
| 存储、配置、接口 | `store.py`、`config.py`、`embedded.py`、`server/` | 约 800 | 页面用到 30 多个接口，字段名和类型要和 Python 版一样；非 GET 请求检查 `X-Requested-With: stockagent`（`server/auth.py`） |

不搬的：

- **Claude Managed Agents**（`brain/managed.py`、`brain/setup.py`）：要在电脑上放 `.env`，手机上本来就用不了。
- **演示大脑**（`brain/fake.py`）：靠环境变量打开，手机上用户开不了。Swift 版做界面测试时需要再说。
- **离线研究工具**（`rl_pool.py`、`rl_tune.py`、`signal_lab.py`）和电脑版外壳（`desktop.py`）。

**数据表只留一份**：提示词、给模型用的工具定义、15 家 AI 预设、内置策略的说明和参数、强化学习方案的数值，由 Python 导出成 JSON，打进 App。为此加一个导出命令，再加一项 Python 测试，核对导出的文件和代码一致。两边只各自实现算法和各家接口的特殊处理。

## 和电脑版对得上

- **判定**：同一份原始数据，Swift 和 Python 的输出逐项一致（浮点数相差不超过 1e-9）。
- **对照素材**：写一个 Python 脚本，把数据源的原始返回录下来，再用 Python 版算出期望结果，存成 JSON；Swift 测试读同一份。
- **要搬过来的测试**：
  - `test_engine.py` 里手工核对的撮合样例
  - `test_markets_and_adjust.py` 的坏点用例
  - `test_strategies.py`
  - `test_rl.py` 的不变量：把测试期改掉，训练结果不变
  - `test_news.py`、`test_aiprofile.py`
  - `test_brain_direct.py` 和 `test_model_list.py` 里「密钥只去它该去的地方」
  - `test_server.py` 的接口形状
- **随机数**：强化学习和随机猴子用 numpy 的 `default_rng`（PCG64），只用到 `random()` 和 `integers(0, 2, n)`。照搬 PCG64 和这两个取数方法，用 Python 生成的序列对照。做不到逐位一致的话，在这里写明差在哪、为什么。
- **接口**：页面用到的每个接口，都拿 Python 服务的真实返回，对照 Swift 版的字段名和类型。

## 手机体验

### 原则

- **沿用项目已有的设计语言**：`web/css/app.css` 里的变量，动效节奏 `--t-*`、`--ease-*`，以及 CLAUDE.md 里「手机和平板」「动效」两条已有的做法。在这些基础上延伸。要改配色、字体、图标风格，先问用户。
- **数值从平台规范推，依据写进 `app.css` 开头**。参照 Apple 人机界面指南的布局与安全区、标签栏、导航与手势、触控目标（不小于 44×44 pt）、动态字体、触感反馈、深色模式。
- **改网页不能影响电脑和平板**：手机专属的样式只在窄屏或 App 里生效，沿用现有按内容区宽度切换的断点（860、940）。

### 先审查再改

在 iPhone 模拟器里逐页走一遍。模拟器里用的就是 WKWebView，和 App 实际用的引擎一样。按「打开这一页的人想要什么」列出不舒服的地方，连同设计决定一起记在 `docs/mobile-ux.md`，再动手改。下面是已知的候选，审查后再定：

- **启动**：要秒开，服务没好之前不出现白屏。现在启动画面固定是深色（`#0E131B`），浅色模式下可能先闪一下深色，要跟随系统的深色、浅色。
- **返回**：行情列表 ⇄ 详情要支持左边缘右滑返回。现在 WKWebView 的返回手势在模拟器里没验证出来。
- **手势**：K 线的拖动、缩放不能和页面滚动打架。行情、快讯考虑加下拉刷新。
- **外部链接**：新闻原文在 App 里用 Safari 视图（SFSafariViewController）打开，看完一划就回来，不用切出 App。
- **触感反馈**：加减自选、回测完成等时候轻震一下。JS 通过 WKScriptMessageHandler 调原生。
- **前后台**：切到后台后 iOS 很快会挂起 App。
  - 回到前台时立刻刷新行情、重连对话的实时输出。
  - 回测、强化学习、AI 回答被打断时，要说清楚，并能一键重来。
  - 可以向系统多要约 30 秒（beginBackgroundTask），把手上的事做完。
- **键盘**：对话输入框跟着键盘上移，底部导航收起。安卓那边已有 `kb-open` 的做法，iOS 上要核对。
- **系统设置**：跟随深色、浅色，系统字体大小，「减少动态效果」。
- **其他**：横屏和 iPad 下的布局。

### 验证

- 模拟器里每一页都截图，深色、浅色各一遍。
- 弹出框、菜单都点开看。
- 动效逐帧看，量法见 design-guidelines 的 `references/motion.md`。
- 打开「减少动态效果」，再看一遍。
- 在电脑宽度和平板宽度下核对，确认没有受影响。
- 真机由用户来装，步骤在 `packaging/ios/README.md`，到时更新成 Swift 版的。

## 阶段和过关条件

每个阶段单独验收、单独提交。阶段 5 可以和 1~4 穿插着做：网页界面和后端用什么语言无关，现在的 Python 版就能拿来试。

| 阶段 | 做什么 | 过关条件 |
|---|---|---|
| 0 骨架 | Swift 包和 App 外壳；本地 HTTP 服务（静态文件、JSON 接口、SSE 保活）；`/api/status`；其余接口先返回明确的「还没做」 | 模拟器里页面正常显示，1 秒内出页面；`swift test` 通过；量出 App 的实际大小，更新本文件的估计 |
| 1 行情、快讯、自选股 | 市场规则、腾讯行情和 K 线、复权推导、指标、周线月线、搜索、新闻快讯、公告、自选股存储 | 对照测试全过；在模拟器里和 Python 版并排看，行情、日周月 K 线、指标、快讯、公告、搜索、自选股都一致 |
| 2 回测 | 撮合引擎、11 种内置策略、自定义条件、指标统计、多策略和多股票对比、参数寻优、结果记录 | 对照素材里每种策略的结果一致；`test_engine.py` 的手工样例全过 |
| 3 强化学习 | Q-learning、7 个方案和自定义旋钮、随机猴子对照 | 同样的参数和数据，结果和 Python 版逐位一致（或者写明差异）；不变量测试通过 |
| 4 AI 助手 | 15 家预设和校验、两种接口格式及各家的特殊处理、读取模型列表、带工具的对话循环、对话记录、实时输出、中途停止 | 用本地模拟服务把接入、读取模型列表、多轮带工具的对话、中途停止、断线重连都走通；「密钥只去它该去的地方」的测试全过 |
| 5 手机体验 | 按 `docs/mobile-ux.md` 的审查结果逐条改 | 列出的问题都改完，并按上一节的「验证」走过一遍 |
| 6 切换 | Swift 版替换 Python 版的 iPhone 包 | 在装着 Python 版、已有数据的模拟器上覆盖安装 Swift 版，自选股、对话、回测记录、AI 设置、页面设置都还在；README、CLAUDE.md、`packaging/ios` 更新；真机安装由用户来做 |

## 开发时注意

- **不动用户的 `data/`**。在模拟器里验证时，先备份 App 自己的数据，测完恢复：2026-12-01 瘦身那次，就是测试前备份 `Library/Application Support/看盘助手`，测完放回去，再核对自选股、记录、对话的数目和测试前一样。
- **端口 37415 可能被占**：模拟器和 Mac 共用网络，Mac 上开着电脑版看盘助手时它就占着 37415，App 要能换端口。同一时间只让一个版本的 App 在模拟器里运行。
- **AI 接口只用本地模拟服务验证**：`python -m tests.fake_llm 8791`，模拟器里的 App 能直接连 Mac 上的 127.0.0.1:8791。不代填、不读用户的真实密钥。
- **规矩不变**：不下单、不荐股；AI 默认不接。

## 以后怎么维护

- **一处改动，两边都改**：改了手机会用到的后端逻辑（「要搬的东西」表里的文件），同一个改动要在 Swift 版里也做，并重新生成对照素材。切换完成后，把这条写进 CLAUDE.md。
- **Python 这边可以松绑**：切换后，Python 这边可以去掉为 iPhone 留的限制，包括 pydantic 1 兼容、jiter 替身、自己编译的 pandas、CI 的 `ios-dependencies` 任务。
- **CI**：Swift 测试要不要放进 GitHub Actions（需要 macOS 机器），到时再定。

## 风险

- **工作量大**：按阶段推进，每个阶段做完都要能用。
- **两套后端会慢慢走样**：靠对照素材和「一处改动，两边都改」的规矩来防。
- **真机还没试过**：Python 版和 Swift 版都没装过真机。后台挂起后，本地服务和实时输出的表现要在真机上看。
- **数据源改版或限流**：两边会一起受影响。

## 进度

（每个阶段做完在这里记一笔：日期、做了什么、怎么验的、还差什么。）
