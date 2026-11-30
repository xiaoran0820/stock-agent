# 看盘助手（stock-agent）

A 股 / 港股 / 美股研究工具：FastAPI 后端 + 原生 JS 前端（无构建步骤）。面向用户的说明在 README.md，用中文和用户交流。

## 常用命令

- 启动：`./run.sh`（首次会建 `.venv` 并安装依赖），然后打开 http://localhost:8000；加 `--open` 会在就绪后自动打开浏览器
- Windows：双击 `run.bat`（`run.bat test` 跑测试），它默认带 `--open`
- 安装包：Mac 版 `packaging/desktop/build_mac.sh`；Windows 版推到 GitHub 后由 Actions 打；iPhone 版见 `packaging/ios/README.md`
- 测试：`./run.sh test`（不访问真实行情接口，也不访问任何真实的模型服务）
- 改了提示词或工具后：`.venv/bin/python -m stockagent.brain.setup export`（`... setup check` 可以核对定义文件和代码是否一致）；用 Managed Agents 的话再 `ant apply`
- 手工试「接入自己的 API」：`.venv/bin/python -m tests.fake_llm 8791` 起一个本地模拟的模型服务，照它打印的地址和测试密钥在设置页里填

## 需要知道的事

- **不下单、不荐股**：没有任何交易能力，助手只做数据、回测、新闻整理，不给买卖建议。
- **AI 对话默认不接任何模型**，这是用户明确要的。接入方式是用户自己在页面「设置 → AI 接口」里填 API：`stockagent/aiprofile.py` 校验并保存到 `data/ai_api.json`，`stockagent/brain/direct.py` + `wire.py` 在本机跑 agent 循环（Anthropic 格式走官方 SDK，OpenAI 兼容格式直接发 HTTP），保存后不用重启。`.env` 里配 Claude Managed Agents（`brain/managed.py`）是另一条路，两条都配了以设置页为准。
- **两条路都没有连过真实接口**，只对本地模拟服务验证过（`tests/fake_llm.py`、`tests/fake_anthropic.py`）。
- **服务预设**在 `aiprofile.PRESETS`：15 项（Claude、DeepSeek、千问、智谱、Kimi、豆包、文心、混元、MiniMax、硅基流动、OpenAI、Gemini、Grok、OpenRouter、其他）。接口地址、模型名和各家的特殊要求是 2026-11-22 对照官方文档核对的；模型名变得很快（半年内各家都换了一代），改这张表之前必须重新查文档，不要凭记忆填。
- **各家接口的差异已经写进 `wire.py`，别删**：思考内容（`reasoning_content` / `reasoning_details` / `encrypted_content`）和工具调用上的附加字段（Gemini 的思考签名）原样带回；没有文字时 `content` 给空字符串；`stream_options` 被拒时去掉重试；缓存标记只发给 Anthropic 官方；OpenAI 预设带 `reasoning_effort: none`（它的 Chat Completions 接口只有这样才能调用工具，GPT-6 要 Responses 接口，还没做）。模拟服务按这些规则把关，改坏了测试会报。
- **读取模型列表**（设置页的按钮 → `POST /api/ai/models` → `wire.list_models`）：照表单里现填的内容去问服务商，只读不存。标准做法是 `GET {接口地址}/models`；文档里另有说法的几家（千问、硅基流动、Gemini、xAI、OpenRouter）写在 `Preset.listing` 里，2026-11-22 核对；智谱、豆包、千帆、混元的文档里没找到这个接口，走标准路径，读不到就提示手动填。测试在 `tests/test_model_list.py`。
- **凭据**：环境里继承来的 `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_BASE_URL` / `ANTHROPIC_CUSTOM_HEADERS` 是别的工具的配置，会被忽略（`stockagent/config.py` 的 `scrub_inherited_credentials`）；不要读取、打印或使用它们的值。用户的真实密钥由用户自己在设置页里填，不要代填，也不要读 `data/ai_api.json`。
- **验证时不要动用户的 `data/`**：要在页面里试接入流程，用 `STOCKAGENT_DATA_DIR` 指向临时目录另起一个实例，配合上面的模拟服务；验证完换回正式实例，并确认它仍是未接入状态。
- **密钥只能发往用户填的接口地址**：`wire.py` 里两种格式都不跟随跳转、不用环境变量里的凭据或请求头，换接口地址要求重填密钥（`aiprofile.build_profile`）；读取模型列表也一样，而且只访问用户填的那台主机。改这部分代码时保持这几条，对应的测试在 `tests/test_brain_direct.py` 和 `tests/test_model_list.py` 的"密钥只去它该去的地方"，以及 `tests/test_aiprofile.py`。
- **打断正在读的流要用 socket 的 shutdown**（`wire._cutter`）：从另一个线程 close 连接叫不醒阻塞中的读取，会一直卡到读超时。
- **Windows 启动**：`run.bat` 只负责找到 Python（`py -3`，其次 `python`），建虚拟环境、依赖有变化时安装、虚拟环境坏了重建、启动或跑测试都在 `scripts/bootstrap.py`（只用标准库，语法要让 3.6 也能解析，版本太旧时才说得出"请装新版"）。run.bat 必须是纯 ASCII + CRLF 换行：cmd.exe 读 UTF-8 中文或只有 LF 的批处理会出错，中文提示放在 bootstrap.py 和 `scripts/no-python.txt` 里；`tests/test_launchers.py` 检查这些，在 Mac 上编辑 run.bat 时注意别被转成 LF。`python -m stockagent` 启动前会先试占端口，占不上（被占用、Windows 上落在 Hyper-V/WSL 的保留范围）时说明原因再退出；Windows 上会关掉控制台的"快速编辑模式"（在窗口里点一下会让整个服务卡住）。GitHub Actions 的 Windows 机器上验证过（`run.bat test` 用 `py -3` 选中了机器上最新的 Python 3.15，建环境、装依赖、全部测试通过）；没在普通用户的 Windows 电脑上试过，控制台快速编辑模式那段也只在 CI 上跑到。
- **手机和平板**：布局按内容区宽度（`@container stage`）切换，断点 860（行情双栏）、940（回测双栏），JS 里用 `app.stageWidth()` 判断，和样式量的是同一个宽度；在行情页跨过 860 时 `main.js` 会重新 route（只限行情页：设置页等的 `show()` 会重画整页，转屏会丢掉正在填的内容）。窄屏网格的列要写 `minmax(0, 1fr)` 或给子元素 `min-width: 0`，否则会被最宽的内容撑出屏幕（360 宽的安卓上行情详情出过这个问题）。触屏（`pointer: coarse`）上输入框字号不小于 16px（iOS 小于 16px 会在聚焦时放大整页），点按目标放大；悬停样式都包在 `@media (hover: hover)` 里。安卓弹出键盘时页面变矮（viewport 的 `interactive-widget=resizes-content`），`main.js` 给外壳加 `kb-open` 收起底部导航。用浏览器面板验证时注意：面板隐藏时页面不渲染新帧，ResizeObserver 不回调；程序里调 focus/blur 也不触发 focusin/focusout。
- **动效**只回应操作（换页、切换、展开、浮层进出、按下）和数据变化（价格跳动闪底色 `MarketView.tick`、交易中的市场呼吸点、新快讯淡出），界面不自己乱动；节奏和缓动在 app.css 的 `--t-*` / `--ease-*`。系统开了"减少动态效果"时：CSS 动画由 app.css 末尾统一关掉，JS 里的动画一律走 `ui.js` 的 `enter` / `fadeIn` / `leave` / `collapse`（里面判断 `reducedMotion()`），别直接调 `el.animate`。分段选择和标签页的滑块用 `slideMark`，加载占位用 `skeleton`；关浮层要等离场动画放完再移除（`leave`）。窄屏行情页列表 ⇄ 详情换屏时，列表的滚动位置要在改 `data-detail` 之前记下（列表一藏起来就被压成 0）。
- **电脑版安装包**：`stockagent/desktop.py` 用 pywebview 开原生窗口，服务在后台线程（`stockagent/embedded.py`，只监听 127.0.0.1、不设口令、固定端口 37415 好让页面的本地设置留住）。PyInstaller 配置 `packaging/desktop/kanpan.spec`；Mac 用 `packaging/desktop/build_mac.sh` 打 dmg（会自检，`--smoke` 再开一次窗口）；Windows 在 GitHub Actions 打（`.github/workflows/build.yml`：在 Windows 机器上跑 `run.bat test`、打包、自检、开窗口检查、做 Inno Setup 安装程序、静默安装后再检查）。在窗口里查页面状态要用 `window.run_js`：`evaluate_js` 把脚本包进 `eval()`，被页面的 CSP 拦下。
- **iPhone 版**（`packaging/ios/`，见那里的 README）：整套后端在手机上跑。pandas 没有 iOS 版，用 `build_wheels.sh` 自己编译（两处补丁）；pydantic-core、jiter 是 Rust 写的也没有，于是用纯 Python 的 pydantic 1（FastAPI 固定 0.125.0）和 `jiter-shim/` 替身。所以**服务端代码不能直接用 pydantic 2 独有的接口**，用 `server/app.py` 里的 `dump` / `field_names` / `list_field`；CI 的 `ios-dependencies` 任务用这套依赖跑全部测试。Briefcase 固定 0.4.5（之后的版本要求当年的 Xcode，这台 Mac 是 16.4）。外壳 `src/kanpan/app.py` 自己通过 ctypes 调 `UIApplicationMain`：模板是握着 GIL 调的，后台线程（服务、对话）会一直跑不起来。改了前端或后端，要 `briefcase run iOS -u` 才会带进 App。模拟器里的 App 和 Mac 共用网络，可以直接 `curl http://127.0.0.1:37415/api/status` 查它。
- **`.gitignore` 里根目录的 `/data/`、`/build/`、`/dist/` 要带前导斜杠**：写成 `data/` 会把数据源代码 `stockagent/data/` 一起忽略，第一次推到 GitHub 时就漏掉过。
- **第三方前端库放在 `stockagent/web/third_party/`**，不要改名为 `vendor`：Claude 桌面应用搬动会话文件夹时不会复制名为 `vendor`、`.venv`、`.claude` 的目录，漏掉过一次。启动时会检查 index.html 引用的文件是否齐全。
- **在 Claude 桌面应用里预览**：项目在桌面文件夹下时，预览工具的启动器可能无权执行这里的脚本（Operation not permitted）。这时用后台命令 `./run.sh` 启动，再让浏览器面板按网址连接 http://localhost:8000。
- 数据源是腾讯财经、东方财富、财联社、新浪的公开接口，可能限流或改版；东方财富 push2 的 K 线接口限流严重，没有使用。
- **强化学习实验**在 `stockagent/backtest/rl.py`：表格 Q-learning（只用 numpy），27 种行情 × 4 种持仓状态，学习率按 1/n^0.7 递减（固定学习率在真实行情上学成全空仓）。训练方案里赛博猴（视频版）、只在卖出时结算、不计交易成本、亏损重罚对应 B 站视频《我拉个猴子让他学炒股…》里的几种奖惩规则；奖惩由 `KNOBS` 里七个旋钮决定，`preset="custom"` 可以自己调（没给的取 `DEFAULT_PRESET` 的值）。最终策略交给 `engine.run` 按真实规则撮合，再和 50 只随机猴子比。不变量：分档界限和训练只用训练期的数据（`tests/test_rl.py` 把测试期整段改掉，训练结果必须一模一样）；没有任何"现在该买还是卖"的输出。
- **默认方案「淡定猴」，以及「少动猴」「验证期冠军」，是 `rl_tune.py` 两次调参挑出来的**（设置在 `ROUNDS`，过程和数字在 README「哪种奖惩最合适」）。挑选只看训练期内部的滚动验证，测试期最后才看（`tests/test_rl_tune.py` 把测试期改掉，挑选结果必须一模一样）；第二次还用了 16 只两次都没碰过的股票检验。结论：能稳定改进的只有「训练成本 ×8」（少动猴）和「去掉 4% 红线加罚」（淡定猴，优势小）；组合搜索两次都只学到了验证那几年的牛熊（第一次几乎不买，第二次几乎不卖）；夏普式奖惩（`sharpe` 旋钮，微分夏普比率）没有带来提升；全部跑不赢买入持有。改方案的数值、旋钮的算法或打分办法，要重新跑 `rl_tune` 并更新 README 和方案说明里的数字；别在测试期上挑参数，事先写下判定规则。第二次全量搜索在 M4 Pro 上约 30 分钟。
- **A 股练、美股和日本股票验**在 `stockagent/backtest/rl_pool.py`（离线研究工具，网页和助手不调用）：60 只 A 股共用一张 Q 表一起练，行情按每只股票自己训练期的三等分分档，练好直接用到别的股票上；仓位可半仓。股票按 `rl_universe.json` 里的成分股名单（沪深300、标普500，2026-11-30 读取，来源写在文件里）用固定种子 20261130 抽样，不手挑。不变量：只放一只股票、只有空仓满仓时和 `rl._train` 逐位相同；训练和分档不碰测试期（`tests/test_rl_pool.py` 改掉测试期后结果必须一样）；不支持的奖惩（夏普式、只在卖出时结算）直接报错，不能悄悄忽略。「能用」的标准事先定好：测试期夏普不低于买入持有、跑赢随机猴子 60% 以上；美股日本的检验最多看 3 次，2026-11-30 用掉 1 次，结论是不能用——A 股上最好的练法就是学会了一直拿着。之后又加了财报（东方财富业绩报表 / 美股单季报，公告日下一天起才看得到）和 A 股每日估值（晚一天用），A 股上共 35 种练法都没过关，所以没再去检验（还剩 2 次）。取财报、估值的命令是 `fund`、`val`，数据存在缓存旁边的 `.fund.json`、`.val.json`；美股金融公司的财报在银行、保险两张单独的表里。再试新练法，先在 A 股上过关（`dev`）再去 `check`，并在 README 里记下第几次检验。
- **阶段 0~1 的找规律工具**在 `stockagent/backtest/signal_lab.py`（离线研究工具，网页和助手不调用；方案见 `docs/rl-improvement-plan.md`）：沪深300+中证500 现有成分股 800 只、标普500 的 500 只，日线从 2004-11 起，财报带公告日；10 个月度特征 × 截面 / 择时共 38 个检验，判定办法写在文件开头、看结果前定下（训练期 |t|≥3，留出期 2023-12~2026-11 同方向 |t|≥2，训练期前后两半同方向）。2026-12-01 跑了唯一的一次：0/38 过关，之前的"A 股整体估值"线索主要来自整段数据标准化（偷看未来），按约定停在阶段 1（方案第 6 节）。留出期已经看过，不能再拿它挑东西；要再试只能用 2026-12 以后的新行情做前瞻检验。不变量：月度数据只用当时以前的、择时标准化只看过去、财报公告日下一天起才可见（`tests/test_signal_lab.py`）。A 股复权用"腾讯原始价 × 新浪复权因子"（`prices --cn-factor sina`）：腾讯复权接口取得太密会 HTTP 501 一个多小时（原始价格接口不受影响），`fetch_prices` 遇到会停下来等；顺带发现腾讯数据推出的因子在个别没除权的日子里有 0.3%~2% 的小跳动（2009-05-21、2011-12-14 前后），网页回测也用这套，影响小，没改。美股腾讯日线最早 2007 年、多数 2009-09 起，没有每股净资产。
- **随机猴子**（`rl._random_targets`、`rl_tune._random_positions`）开局按同样的持仓比例决定在不在场内，持仓比例上限 99.5%：以前都从空仓开始、上限 95%，几乎一直拿着的猴子在涨势里会显得「跑赢大多数随机猴子」。
- 回测的价格口径（由前复权价反推乘法复权因子）和撮合规则见 README「回测是怎么算的」，改引擎前先读 `tests/test_engine.py` 里手工核对的样例。
