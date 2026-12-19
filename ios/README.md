# iPhone 版

后端用 Swift 重写、界面沿用 `stockagent/web` 的 iPhone 版。方案、阶段和进度在 `docs/ios-swift-plan.md`，手机上的体验（键盘、状态栏、外部链接、触感、前后台）的审查和决定在 `docs/mobile-ux.md`。
2026-12-02 起替换了 `packaging/ios` 里的 Python 版：bundle id 和数据目录都一样，直接覆盖安装，自选股、对话、回测记录、AI 设置、页面设置都还在（在装着 Python 版和数据的模拟器上验过）。

- `KanpanCore/`：Swift 包，全部后端逻辑（本地服务、接口、数据源、回测、强化学习、AI 助手、存储）。只用系统自带的框架，在 Mac 上 `swift test` 就能跑全部测试。`kanpan-serve` 是开发用的命令，在 Mac 上起 Swift 版的服务。
- `App/`：外壳。铺满全屏的网页视图，打开 App 自己的本地服务（`http://127.0.0.1:37415/`）。这个目录在 Xcode 里是「同步文件夹」，加删文件不用改工程文件。
- `Kanpan.xcodeproj`：Xcode 工程（不用 XcodeGen，直接提交）。网页文件引用的是仓库里的 `stockagent/web`，打包时整个复制进 App。
- `Info.plist`：App 的名字、bundle id（`com.kanpanassistant.kanpan`，和 Python 版一样，覆盖安装后数据还在）、启动画面等。

## 常用命令

跑测试：

```bash
swift test --package-path ios/KanpanCore
```

在 Mac 上起 Swift 版的服务（数据放在新的临时目录，不碰任何正式数据），浏览器打开它打印的地址：

```bash
swift run --package-path ios/KanpanCore kanpan-serve --port 8100
```

编译、装到模拟器（换成自己要用的模拟器）：

```bash
xcodebuild -project ios/Kanpan.xcodeproj -scheme Kanpan -configuration Release -destination 'platform=iOS Simulator,name=iPhone 16' -derivedDataPath ios/build build
```

```bash
xcrun simctl install "iPhone 16" ios/build/Build/Products/Release-iphonesimulator/Kanpan.app && xcrun simctl launch "iPhone 16" com.kanpanassistant.kanpan
```

和 Python 版对照（不联网，用录好的数据源返回）：Swift 测试读 `KanpanCore/Tests/KanpanCoreTests/Fixtures` 里的素材，
素材由 `ios/fixtures.py` 用 Python 版生成。改了 iPhone 版会用到的 Python 代码，要重新生成并在 Swift 版里做同样的改动：

```bash
.venv/bin/python ios/fixtures.py expect
```

选股和策略信号的数据源（`recorded/screen.json`）不是录的，是 `expect` 合成的：K 线和个股行情用 `recorded/stage1.json`，排行榜整池和批量行情照 `tests/rank_samples.json` 里的真实样本按固定种子造（整池的真实返回太大）。`tests/test_ios_fixtures.py` 连它一起核对。

和电脑版共用的数据表（策略说明和参数、强化学习方案等）由 Python 版导出成 `KanpanCore/Sources/KanpanCore/Resources/shared.json`，改了这些数据要重新导出：

```bash
.venv/bin/python ios/shared_data.py export
```

重新录数据源的原始返回（联网，会改变期望结果；腾讯的复权接口取得太密会被限流一小时，别频繁录）：

```bash
.venv/bin/python ios/fixtures.py record
```

助手的 14 个工具另有一份录好的返回（`recorded/stage4.json`），要重录时：

```bash
.venv/bin/python ios/fixtures.py record-tools
```

AI 助手的测试（`AIBrainTests`、`AIModelListTests`、`AIServerTests`）会起一个 `tests/fake_llm.py` 的进程当模型服务，和 Python 版的测试用同一个模拟服务；Python 按顺序找 `KANPAN_PYTHON`、往上几层的 `.venv/bin/python`、系统的 `python3`，都没有时这几项跳过。在模拟器里手工试接入，先起模拟服务，再在设置页选「其他服务」，接口地址填 `http://127.0.0.1:8791/v1`，密钥照它打印的填：

```bash
.venv/bin/python -m tests.fake_llm 8791
```

走真实网络对照两边的接口（两边都用临时数据目录起服务，会加删自选股）：

```bash
.venv/bin/python ios/compare_live.py --python http://127.0.0.1:8101 --swift http://127.0.0.1:8100
```

量启动耗时：加上环境变量启动，系统日志里「QPan金融终端启动」开头的几行是从进程启动算起的时间线。

```bash
SIMCTL_CHILD_KANPAN_LAUNCH_TIMING=1 xcrun simctl launch "iPhone 16" com.kanpanassistant.kanpan
```

```bash
xcrun simctl spawn "iPhone 16" log show --last 1m --style compact --predicate 'eventMessage CONTAINS "QPan金融终端启动"'
```

## 装到自己的 iPhone 上

苹果不允许随便分发安装包，要用你自己的 Apple ID 签名（这一步还没在真机上走过，下面是标准做法）：

1. iPhone 用数据线连上这台 Mac（或者已经在 Xcode 里配对过），在 iPhone 的「设置 → 隐私与安全性 → 开发者模式」里打开开发者模式（会要求重启）。
2. 用 Xcode 打开 `ios/Kanpan.xcodeproj`。
3. 左边选中 Kanpan 工程 → TARGETS 里的 Kanpan →「Signing & Capabilities」：勾上 Automatically manage signing，Team 选你的 Apple ID。提示 Bundle Identifier 已被占用时，把 `com.kanpanassistant.kanpan` 改成别的（比如加上你的名字）；改了 bundle id 就是另一个 App，旧版的数据不会带过来。
4. 顶部的设备选你的 iPhone，点运行（▶）。第一次装好后，在 iPhone 的「设置 → 通用 → VPN 与设备管理」里信任你的开发者证书。

手机上装着旧的 Python 版的，bundle id 不改就是覆盖安装，数据都还在。免费 Apple ID 签的 App 7 天后会打不开，到时重复第 4 步重新装一次（数据还在）。付费的开发者账号签的能用一年，也可以用 TestFlight 发给别人。

## 用起来要知道的

- App 切到后台后，iOS 会很快把它挂起。手上有事（回测、强化学习训练、AI 正在回答）时 App 会向系统多要一点时间把它做完；还是被打断的话，回测结果区会说明原因并给「重试」，对话里给「再问一次」。回到前台时行情、快讯马上刷新，对话的实时输出自己续上。以上都只在模拟器里试过。
- 系统设置里调大字体，App 里的字还不会跟着变大（`docs/mobile-ux.md` 第 7 条）。
- 手机算得比电脑慢，强化学习训练在手机上要多等一会儿。
- 数据源和 AI 接口都是从手机直接访问的，用的是手机的网络。

