# iPhone 版（Swift，开发中）

后端用 Swift 重写、界面沿用 `stockagent/web` 的 iPhone 版。方案、阶段和进度在 `docs/ios-swift-plan.md`。
切换完成（阶段 6）之前，装到手机上的仍是 `packaging/ios` 里的 Python 版。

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

量启动耗时：加上环境变量启动，系统日志里「看盘助手启动」开头的几行是从进程启动算起的时间线。

```bash
SIMCTL_CHILD_KANPAN_LAUNCH_TIMING=1 xcrun simctl launch "iPhone 16" com.kanpanassistant.kanpan
```

```bash
xcrun simctl spawn "iPhone 16" log show --last 1m --style compact --predicate 'eventMessage CONTAINS "看盘助手启动"'
```
