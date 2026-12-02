# iPhone 版（旧的 Python 版，已经不用）

> 2026-12-02 起 iPhone 版换成了 Swift 写的版本，在 `ios/` 里，编译、装到手机的步骤见 [ios/README.md](../../ios/README.md)。
> 这里是原来把 Python 后端打进 App 的做法，留作参考，以后删掉（删不删由用户定）。下面的内容是当时的记录。

整个看盘助手（行情、新闻、回测、强化学习实验、AI 对话）都装在 App 里、在手机上运行，不需要电脑。App 启动时在后台线程里起和电脑版同一套服务（只监听手机自己的 127.0.0.1），再用铺满全屏的网页视图显示页面。自选股、对话、接入的 API 存在 App 自己的目录里，和电脑上的不同步。

- 原生外壳：`src/kanpan/app.py`（用 rubicon-objc 直接调 UIKit、WebKit：全屏显示、JS 的确认框用系统弹窗、新闻原文交给 Safari）
- 打包配置：`pyproject.toml`（Briefcase）

## 和电脑版不一样的依赖

iOS 上只能装专门编译过的二进制包，有三个依赖没有现成的：

| 依赖 | 问题 | 办法 |
|---|---|---|
| pandas | PyPI 上没有 iOS 版 | `build_wheels.sh` 自己编译（要打两处补丁，原因写在脚本开头），放进 `wheels/` |
| pydantic-core（FastAPI 需要） | Rust 写的，没有 iOS 版 | 用纯 Python 版的 pydantic 1，FastAPI 固定在还支持它的 0.125.0；`stockagent/server/app.py` 兼容两个版本 |
| jiter（anthropic SDK 需要） | Rust 写的，没有 iOS 版 | `jiter-shim/` 里的纯 Python 替身，`tests/test_jiter_shim.py` 拿真的 jiter 逐个前缀对照 |

numpy 用 BeeWare 软件源上现成的 iOS 版。改了服务端代码以后，要确认在这套依赖下测试也能通过（GitHub Actions 的 `ios-dependencies` 任务会自动跑）：

```bash
python3 -m venv /tmp/ios-compat && /tmp/ios-compat/bin/pip install -r packaging/ios/requirements-compat.txt && /tmp/ios-compat/bin/pip uninstall -y jiter && /tmp/ios-compat/bin/pip install --no-deps ./packaging/ios/jiter-shim
```

```bash
/tmp/ios-compat/bin/python -m pytest tests -q --deselect tests/test_jiter_shim.py
```

## 打包

需要 Apple 芯片的 Mac、Xcode、python.org 的 Python 3.13。Briefcase 固定用 0.4.5：之后的版本要求当年的 Xcode（为了上架 App Store），这台 Mac 上是 Xcode 16。

```bash
packaging/ios/build_wheels.sh
```

```bash
python3.13 -m venv build/venv-briefcase && build/venv-briefcase/bin/pip install "briefcase==0.4.5"
```

```bash
cd packaging/ios && ../../build/venv-briefcase/bin/briefcase create iOS && ../../build/venv-briefcase/bin/briefcase run iOS
```

`briefcase run iOS` 会让你选一个模拟器，编译、装好、启动。改了代码以后用 `briefcase run iOS -u` 把新代码带进去（前端文件也一样）。

装好后约 100 MB（模拟器里实测 97.8 MB），大头是 Python 运行环境和 pandas、numpy。`pyproject.toml` 的 `cleanup_paths` 在打包时删掉运行时用不到的测试代码和开发工具（约 60 MB）；往里加删除项之前，先确认 App 运行时不会 import 它，加完在模拟器里把行情、回测、强化学习和读取模型列表都试一遍。

## 装到自己的 iPhone 上（旧版，新版见 ios/README.md）

苹果不允许随便分发安装包，要用你自己的 Apple ID 签名：

1. iPhone 用数据线连上这台 Mac（或者已经在 Xcode 里配对过），在 iPhone 的「设置 → 隐私与安全性 → 开发者模式」里打开开发者模式（会要求重启）。
2. 打开 Xcode 工程：`packaging/ios/build/kanpan/ios/xcode/看盘助手.xcodeproj`。
3. 左边选中「看盘助手」工程 → TARGETS 里的「看盘助手」→「Signing & Capabilities」：勾上 Automatically manage signing，Team 选你的 Apple ID。如果提示 Bundle Identifier 已被占用，把 `com.kanpanassistant.kanpan` 改成别的（比如加上你的名字）。
4. 顶部的设备选你的 iPhone，点运行（▶）。第一次装好后，在 iPhone 的「设置 → 通用 → VPN 与设备管理」里信任你的开发者证书。

免费 Apple ID 签的 App 7 天后会打不开，到时重复第 4 步重新装一次就行（App 里的数据还在）。付费的开发者账号（每年 99 美元）签的能用一年，也可以用 TestFlight 发给别人。

## 用起来要知道的

- App 切到后台后，iOS 会很快把它挂起，App 里的服务也跟着停下：正在进行的 AI 对话、回测和强化学习训练可能中断，回到 App 后要重新发起（没有在真机上验证过具体表现）。
- 手机算得比电脑慢，强化学习实验在手机上要多等一会儿。
- 数据源和 AI 接口都是从手机直接访问的，用的是手机的网络。
