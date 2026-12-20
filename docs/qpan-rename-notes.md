# 改名记录：看盘助手 → QPan金融终端

会话 qfin-rename，2026-12-19。照 `docs/qpan-plan.md` 第 5 节做（名字怎么定下来的也记在那一节）。名字：中文「QPan金融终端」，英文和文件名 `QPan-Terminal`，简称 QPan。

## 结论

给人看的地方都换成了新名字；内部名字（包名、bundle id、AppId、端口、本地存储、结果文件名这类别的程序或别的版本要认的）一个没改。已经装过的接着用原来的 `看盘助手` 数据目录，新装的才用 `QPan金融终端`。验过的：Python 全量测试和 Swift 测试都过；从干净副本打的 Mac 包自检、开窗口都过；0.2.0 的数据用新代码打开，自选股、回测记录、对话、AI 设置都在，旧对话能接着聊；改名前导出的 Colab 笔记本跑出来的结果导得回来；iPhone 版在模拟器上覆盖安装，数据还在。**Windows 的安装程序没有真的打过**（只能推到 GitHub 以后在 Actions 上打，这一轮不推送）。

## 一、改了什么，怎么判断

判断办法：会出现在屏幕上、文件名里、用户看得见的地方（包括 Colab 和云端硬盘里），就是给人看的，换；被程序认的（标识、键名、文件名、协议里的字段），换了会让旧数据、旧版本、旧配置对不上，就是内部的，不换（见第二节）。

| 类别 | 文件 | 改了什么 |
|---|---|---|
| 网页 | `stockagent/web/index.html`、`manifest.webmanifest`、`js/main.js`、`js/views/settings.js`、`js/runtime/colab.js`、`js/runtime/view.js`、`js/whatsnew.js`、`css/app.css` | 页面标题、主屏幕名字、左上角字标和它的读屏名字、登录页标题、设置页里的四处、运行环境页的四处、新功能页里 MCP 那一条、样式表开头的注释 |
| 启动和提示 | `stockagent/__main__.py`、`run.sh`、`scripts/bootstrap.py`、`stockagent/data/providers/local.py`、`local_worker.py`、`server/runtime/gate.py`、`runtime/modules.py`、`runtime/packages.py`、`packaging/desktop/launch.py` | 启动横幅「QPan金融终端已启动」、端口被占的提示、命令行说明、报错里的名字、几处文件头注释 |
| MCP | `server/agent_api/mcp.py`、`catalog.py`、`api.py` | `serverInfo.title`、给客户端的说明、工具说明和提示；页面上给的命令里建议的名字从 `kanpan` 换成 `qpan`（`claude mcp add --transport http qpan <地址>`） |
| Colab 和研究 | `server/runtime/colab.py`、`colab_helper.py`、`server/research/colab_jobs.py`、`pycode.py`、`qapi.py`、`research/api.py` | 笔记本里的说明文字和提示、每格开头的标记 `# [QPan金融终端]`、辅助对象 `QPAN = QPan(MANIFEST)`、Colab 上的工作目录 `/content/qpan-<任务号>`、云端硬盘里的文件夹 `qpan-colab`、`made_by`、导回时的报错 |
| 电脑版 | `stockagent/embedded.py`、`desktop.py`、`packaging/desktop/kanpan.spec`、`build_mac.sh`、`installer.iss`、`.github/workflows/build.yml` | 窗口标题、出错弹框；Mac 的 `QPan金融终端.app`、dmg `QPan-Terminal-<版本>-mac.dmg` 和卷标；Windows 的 `QPan-Terminal.exe`、安装程序 `QPan-Terminal-<版本>-windows-setup.exe`、快捷方式、「应用」里的名字、版本信息里的产品名；数据目录（见第三节） |
| iPhone 版 | `ios/Info.plist`、`KanpanCore/.../KanpanService.swift`、`ios/App/LocalServer.swift`、`PageController.swift`、`AppDelegate.swift`、`KanpanCore/Package.swift`、`kanpan-serve/main.swift` | 主屏幕上的名字、启动失败页、后台任务名、系统日志里的「QPan金融终端启动」；`KanpanInfo.appName`（给人看的）和新加的 `KanpanInfo.dataFolderName`（沙盒里的数据目录，还是「看盘助手」）拆开 |
| 说明 | `README.md`、`CLAUDE.md`、`ios/README.md` | 只换名字和安装包的文件名；另外 README 加了一句「以前叫看盘助手」、Mac 把旧 .app 拖进废纸篓、Windows 覆盖安装会换掉旧快捷方式（任务栏上固定的旧图标可能失效）；CLAUDE.md 开头加了一句指到这份记录，iPhone 那条注明数据目录改名后不变 |
| 测试 | `tests/test_desktop.py`、`test_runtime_colab.py`、`test_research_colab.py`、`test_server.py`、`test_agent_api.py`、`tests/runtime_fixtures/colab_harness.py`、`ios/.../ServerTests.swift`、`TestSupport.swift` | 断言跟着新名字；新加的测试见第四节 |

排版：中文紧挨着 QPan 时中间留一个空格（「在 QPan金融终端里」），标点后面不留；名字本身中间不留空格。

## 二、留着旧名字的地方

### `git grep 看盘助手` 还剩的（docs 以外 23 个文件）

| 在哪 | 为什么留 |
|---|---|
| `docs/` 里 11 份以前的记录和方案 | 历史不改写（方案 5.2） |
| `packaging/ios/`（5 个文件） | 已经不用的旧 Python 版 iPhone 打包（方案 5.2） |
| `stockagent/server/agent/notify.py` 第 66、668 行 | qfin-extras 会话正在改这个文件，按方案留给 leader（见第六节） |
| `stockagent/embedded.py` 的 `OLD_DATA_DIR_NAMES`、`desktop.py` 的说明 | 兼容：装过旧版的接着用 `看盘助手` 目录 |
| `ios/.../KanpanService.swift` 的 `dataFolderName` 和注释、`ios/App/LocalServer.swift` 的注释 | 兼容：iPhone 沙盒里的数据目录不改 |
| `packaging/desktop/installer.iss` 的 `OldAppName` 和注释 | 兼容：覆盖安装时删掉旧的快捷方式 |
| `packaging/desktop/kanpan.spec` 第 7 行注释 | 说明以前叫什么、为什么 bundle id 和图标文件名没改 |
| `.github/workflows/build.yml` 的覆盖安装检查 | 要先装 0.2.0（旧名字）再核对旧的东西清掉了、旧数据目录接着用 |
| `README.md`、`CLAUDE.md` 里的几处 | 说明以前叫什么、装过旧版的数据在哪 |
| `tests/test_desktop.py`、`tests/test_runtime_colab.py`、`ios/.../ServerTests.swift` | 测旧目录、旧笔记本的兼容 |
| `tests/runtime_fixtures/colab_v0_2_0/` | 0.2.0 的代码导出的笔记本，内容要保持旧代码写出来的样子 |

### 故意不改的内部名字（`kanpan` / `Kanpan` / `KANPAN` 这类）

方案 5.2 列了的照做：`stockagent` 包名、`STOCKAGENT_*`、`sa-*`、端口 37415、`User-Agent` 的 `stockagent/<版本>`、bundle id（`com.kanpanassistant.desktop`、`com.kanpanassistant.kanpan`）、Windows 的 `AppId`、`KanpanCore`、`Kanpan.xcodeproj`（模拟器里编出来的还叫 `Kanpan.app`，显示名是新的）、`kanpan.spec`、`window.kanpanShell`、`--kanpan-runtime-worker`、CI 产物 `kanpan-windows-setup`、`sw.js` 的缓存名、`.claude/launch.json`、GitHub 仓库地址。

方案没列、我判断也不改的：

| 名字 | 为什么 |
|---|---|
| Colab 的结果文件 `kanpan_result.json`、`FORMAT = 1` | 两边要对上的约定：改名前导出的笔记本照旧名字打包，新代码照旧名字认。测试钉住了（`test_names_both_sides_of_a_colab_round_trip_rely_on_stay_put`） |
| 笔记本里格子的 id `kanpan-*`、笔记本元数据的 `metadata.kanpan`、环境变量 `KANPAN_ROOT`、`_kanpan_hook` | 只给程序认，Colab 上看不到；导回、测试替身都按它们找 |
| 输出的 MIME 类型 `application/vnd.kanpan.*` | 存下来的笔记本输出里带着它，改了以后旧输出显示不出来 |
| `kanpan.module.json`、`kanpan_modules`、`_kanpan_bundled.pth`、`kanpan-constraints.txt` | 用户装的模块包、磁盘上已经建好的运行环境里都是这些名字，改了要搬迁 |
| 运行代码时包在外面的变量 `__kanpan_*__` | 内部变量 |
| MCP 的 `serverInfo.name`（`SERVER_NAME = "kanpan"`）、`_meta` 里的 `kanpan/effects`、`kanpan/builtin`、认证的 realm `kanpan` | 给客户端程序认的。已经配好的客户端用的是地址，地址没变，照样能连；给人看的是 `serverInfo.title`，换了 |
| Windows 的 `AppUserModelID "Kanpan.StockAgent"` | 任务栏分组和跳转列表靠它，改了旧的分组、固定项更乱 |
| 升级装的 Windows 程序还在 `...\Programs\Kanpan` | Inno Setup 覆盖安装默认沿用上次的位置；搬文件夹要另写代码，得不偿失。新装的才在 `...\Programs\QPan-Terminal` |
| 图标文件名 `kanpan.ico`、`kanpan.icns` 和 iPhone 图标 | 打包用的素材，看不到文件名；图标是三根 K 线，没有字 |
| 线程名 `kanpan-server`、DispatchQueue 的标签、环境变量 `KANPAN_LAUNCH_TIMING`、`KANPAN_PYTHON`、`KANPAN_TEST_VISIBLE`、外壳和页面之间的 `kanpan:scrolltop`、`webkit.messageHandlers.kanpan`、`data-kanpan-module` | 内部标识 |
| 测试里的假名字（`kanpan_demo_a`、`/tmp/kanpan-pip`、`kanpan.localhost`、`kanpan.example` 等） | 测试数据 |

## 三、数据不能丢

- **电脑版数据目录**：`embedded.py` 把窗口标题 `APP_NAME` 和数据目录名拆开：`DATA_DIR_NAME = "QPan金融终端"`（新装的用），`OLD_DATA_DIR_NAMES = ("看盘助手",)`（有这个目录就接着用它，不搬、不改名；两个都在时也用旧的，数据在那里）。同名的文件不算。窗口的本地存储（`data_dir()/webview`）跟着走。Mac 上 WKWebView 的数据按 bundle id 存，bundle id 和端口都没变，页面设置照理留得住（没实际验）。
- **Windows**：`AppId` 不变，新安装程序当作升级；`[InstallDelete]` 在复制文件之前删掉旧的 `Kanpan.exe` 和开始菜单、桌面上的 `看盘助手.lnk`（这时 `CloseApplications` 已经关掉在运行的旧程序；覆盖安装沿用上次的权限，`{autoprograms}`、`{autodesktop}` 指的和旧版建快捷方式时是同一处）。「应用」里的名字由 `UninstallDisplayName` 定，同一个 `AppId` 只有一条。卸载不删 `%APPDATA%\QPan金融终端`，也不删 `%APPDATA%\看盘助手`。
- **Mac**：.app 改了名，新旧两个会并排；README 写了把旧的「看盘助手」拖进废纸篓。两个的 bundle id 一样，删掉旧的之前从「启动台」或聚焦搜索打开时可能分不清是哪个（没在装着旧版的 Mac 上试过）。
- **iPhone**：沙盒里的目录还是 `Library/Application Support/看盘助手`（`KanpanInfo.dataFolderName`），测试钉住。
- **Colab**：每个笔记本自带一份辅助代码，旧笔记本照旧用它自己的 `KANPAN`、`/content/kanpan-<任务号>`、`kanpan-colab`，新笔记本用新名字，互不影响；导回只比对导出时记下的指纹（不比现在的代码），两边要对上的结果文件名和格式号不改。
- **MCP**：地址、`serverInfo.name` 都没变，已经配好的客户端照样能用。

## 四、怎么验的

- **测试**：Python 全量 2025 条全过（`.venv/bin/python -m pytest tests -q`，和 `./run.sh test` 一样；跑的是共用工作目录，包括别的会话还没提交的改动）；`swift test --package-path ios/KanpanCore` 203 条全过；`python -m stockagent.brain.setup check` 一致（定义文件里没有产品名，不用重新导出）；`ios/shared_data.py`、`ios/fixtures.py` 的核对测试在全量里，过了，所以没重新导出；`scripts/bootstrap.py` 用 3.6 的语法解析得了。
- **新加的测试**：`tests/test_desktop.py` 两条（旧目录在时用旧的、不在时用新的、两个都在用旧的、同名文件不算、什么都不搬；打包后的程序也是这样）；`tests/test_runtime_colab.py` 三条：素材是用 0.2.0 的代码（`git archive v0.2.0`）导出的一个训练任务和一个笔记本（`tests/runtime_fixtures/colab_v0_2_0/`，造法在那里的 `make.py`），在干净的进程里一格一格跑，再用新代码导回，结果和本机直接跑的一样；旧笔记本里多跑了代码又硬要打包的照样拦下；钉住 `kanpan_result.json` 和格式号。Swift 一条：数据目录名还是「看盘助手」。
- **Mac 包**：用临时索引把「HEAD（`bb323d2`）+ 我改的 56 个文件」拼成一棵树（没碰共用的暂存区），`git archive` 到临时目录，借用 `build/venv-desktop`，跑 `packaging/desktop/build_mac.sh --smoke`：自检 `{"ok": true, "missing": [], "modules": []}`，开窗口 `{"ok": true, "page": "shell"}`；生成 `QPan-Terminal-0.2.0-mac.dmg`（45.5 MB），里面是 `QPan金融终端.app` 和「应用程序」的链接，卷标 QPan金融终端；.app 的显示名、可执行文件名是新的，bundle id、版本、最低系统版本没变。工作目录里的 `dist/` 没动。
- **覆盖安装（源码，照 CLAUDE.md 0.2.0 那次的办法）**：0.2.0 的代码在临时数据目录里加一只自选、删一只、回测一次、接上本机的模拟模型服务（`tests/fake_llm.py`）、聊一句；停掉，用上面那棵干净的树起新代码、同一个数据目录（端口 8814）：自选股的增删都在，回测记录在、能打开，AI 设置在（密钥也在），对话在，旧对话接着聊得到回答。
- **iPhone 覆盖安装**：在 iPhone 16 Pro 模拟器（iOS 18.6）上先装 0.2.0 编的 App、改了自选股，再装新编的 App：页面标题是新的，自选股的改动都在，沙盒里只有 `看盘助手` 一个目录；主屏幕上「QPan金融终端」完整显示，所以 App 的显示名用全名。验完把测试 App 卸了、模拟器关回去。
- **页面**：在浏览器面板里 1440、1024、390 三种宽度看了字标和标题，没有横向溢出；设置页里的名字是新的。控制台那条 service worker 的报错是面板里注册不了，和改名无关。
- **Windows**：`installer.iss` 按字节改（改完核对仍是带 BOM 的 UTF-8、CRLF 换行），逐行核对；`build.yml` 逐行核对、YAML 解析得了。新加了一个任务 `windows-upgrade`：从 v0.2.0 的 release 下载 `Kanpan-0.2.0-windows-setup.exe`，先装它、用一次，再装这次打的，核对旧程序文件和快捷方式没了、「应用」里只剩一条「QPan金融终端」、新版接着用 `%APPDATA%\看盘助手`、没建新目录、卸载后数据还在。

## 五、没验到的

- ~~Windows 的安装程序没有打过，`windows-upgrade` 任务没跑过~~ 2026-12-20 补上了：推到分支 `claude/stock-software-optimization-94dc6d` 以后手动触发 `build.yml`（提交 `46439e6`，运行 50556950251）。Inno Setup 编译通过，出来的是 `QPan-Terminal-0.2.0-windows-setup.exe`（39,470,418 字节）；自检、开窗口（WebView2）、静默安装后再自检都过；`windows-upgrade` 第一次跑，15 项都过（0.2.0 装好并用过一次 → 装新版 → 旧的 `Kanpan.exe` 和两个快捷方式没了、新的在、「应用」里只有一条「QPan金融终端」、自检报的数据目录是 `%APPDATA%\看盘助手`、没建 `%APPDATA%\QPan金融终端` → 卸载后程序和快捷方式没了、数据还在）。那次运行第一遍挂在一条和改名无关的测试上（时好时坏，重跑通过，见 `tests/conftest.py`「跳过重试前的等待」）。没有人在真的 Windows 电脑上装过。
- 固定到任务栏、「开始」里的旧图标（指向已经删掉的 `Kanpan.exe`）大概会失效，README 里让用户重新固定；没在 Windows 上看过。
- 打好的 Mac 包遇到旧数据目录时用不用它，没拿包实际跑（自检要起服务，会占 37415）；靠单元测试（模拟打包后的环境）和上面的源码升级验证。
- 没在装着旧版的 Mac 上试新旧两个 .app 并排。
- 主屏幕名字只在 iPhone 16 Pro 上看过，屏幕窄的 iPhone（SE、mini）或系统字体调大时可能显示不全。网页的 `short_name` 用简称 QPan（安卓桌面上的名字更窄）。
- 页面只看了深色；浅色没看（这次只改了文字）。
- 真的 Colab 照旧没跑过。

## 六、留给 leader 的

- `stockagent/server/agent/notify.py`：第 66 行 `DEFAULT_TITLE = "看盘助手"` 建议改成 `"QPan金融终端"`；第 668 行测试通知的文字建议改成「这是 QPan金融终端发的测试通知。收到这条，说明这个渠道配好了。」。`tests/test_agent_notify.py` 第 421 行只看开头是不是「测试通知」，改这两处不影响它。
- `docs/qpan-*.md` 这几个文件名没动（包括这份）。
- 我自己定的几件事，不合适就改：.app 用中文名、dmg 和 exe 用英文名；网页 `short_name` 用 QPan、iPhone 显示名和 `apple-mobile-web-app-title` 用全名；MCP 命令里建议的名字 `qpan`；Colab 笔记本里看得见的名字（标记、`QPAN`、工作目录、云端硬盘文件夹）跟着改；README、CLAUDE.md 开头各加了一句说明以前叫什么。
- 版本号没改（还是 0.2.0）。发版时 release 里的文件名照新的 `QPan-Terminal-<版本>-…`，CLAUDE.md 已经改了。
