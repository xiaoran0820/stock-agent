# tx-runtime 的记录：跑 Python、笔记本、装包、从文件装模块

方案在 `docs/terminal-plan.md` 8.7、8.9。这份是 tx-runtime 会话的记录：**先定下来的接口**（第 1~8 节，别的会话照着接）、
参考了 Talyx 的什么（第 10 节）、做了什么、怎么验的、没做到和没验到的（第 11 节）。

> 状态（随做随改）：工作进程、安全开关、给别的模块的 Python 接口、笔记本（后端和页面）、导出到 Colab 和导回、装包、从文件装模块都做完了，12-09 在新实例上从头走了一遍（第 11 节最后一条，截图在 `docs/progress-report-2026-12-08/runtime/`）；做了什么、怎么验的、没验到什么在第 11 节，别的会话怎么接在第 9 节。

## 0. 一句话

一个**和服务分开的 Python 工作进程**跑调用方给的代码：能超时、能中途停、输出有上限、崩了不连累服务、出错给出行号和调用栈。
笔记本、Python 指标（tx-chart）、Python 策略和因子（tx-quant）、助手跑代码（tx-agent）都用它。
**代码以你的用户身份和权限运行，没有沙箱**（Talyx 手册的原话："以你的 Windows 用户身份和权限运行，没有沙箱"）；
装上的模块也一样，"只安装你信任的模块"。

## 1. 安全开关（所有接入方都要守）

- **默认关**。用户在「设置 → 运行环境」里打开后才有。开关存在 `<data_dir>/runtime/settings.json`（`enabled`、`allow_remote`）。
  关掉时：停掉所有内核和工作进程，卸下从文件装的模块；再打开时已启用的模块装回来。
- **只认本机**：跑代码、装包、装模块的接口默认只接受本机的请求——客户端地址是回环地址，**并且** `Host` 是本机地址
  （localhost / 127.x / ::1 / *.localhost；本机反向代理转来的、`Host` 是外部名字的，算别的设备）。
  开了口令让别的设备访问时，别的设备调这些接口一律 403，并说明"要在这台电脑上打开「允许别的设备使用」"。
  `allow_remote` 只能在本机上改。
- **防别的网页偷偷调用**：这些接口还要
  1. 核对 `Origin`：写操作（非 GET）必须带 `Origin`，且等于这次请求自己的地址（`http(s)://<Host>`）；GET 带了 `Origin` 也要相等，
     带了 `Sec-Fetch-Site` 的只认 `same-origin` / `none`；
  2. 带口令：请求头 `X-Runtime-Token: <口令>`。口令由页面加载时调 `GET /api/runtime/token` 取（每次打开页面取一个，
     只在这次服务运行期间有效，12 小时过期，同时最多 50 个，多了丢最旧的）。服务重启后旧口令作废，页面收到
     `{"code": "token"}` 的 403 时重取一次再试。
  门槛没过一律 403，回应是 `{"error": 给人看的中文, "code": "off" | "remote" | "origin" | "token"}`
  （`gate.Denied`，运行环境自己挂了这个异常的处理函数；它是 `HTTPException` 的子类，别的模块的路由里抛出来也是这个样子）。
  3. 全局已有的规矩照旧：非 GET 带 `X-Requested-With: stockagent`；设了口令要登录。
- **工作进程的环境变量**：从服务的环境复制，去掉像凭据的变量——名字以 `ANTHROPIC_`、`OPENAI_`、`CLAUDE_`、`AWS_`、`AZURE_`
  开头的，名字里带 `TOKEN`、`SECRET`、`PASSWORD`、`PASSWD`、`API_KEY`、`APIKEY`、`ACCESS_KEY`、`CREDENTIAL`、`AUTH` 的，
  以及 `STOCKAGENT_PASSWORD`。应用里存的密钥（AI 接口、数据源、通知渠道）一样都不传。工作进程里还把
  `stockagent.config._load_dotenv` 换成空的，免得用户代码间接调 `get_settings()` 时把项目的 `.env` 读进环境。
  （没有沙箱：用户代码要读本机文件照样读得到，这一点在页面上写明。）
- 页面上如实写（运行环境的设置、笔记本页、装模块的地方各一处）：
  "代码以你的用户身份和权限运行，没有沙箱：它能读写你能读写的文件、能联网。只运行你信任的代码，只安装你信任的模块。"

**接入方的规矩**：凡是"网页请求 → 最后会跑代码"的路由（比如图表的"运行 Python 指标"），处理函数第一行调
`rt.check(request)`，和运行环境自己的接口一个门槛。后台任务（定时的警报、助手）跑之前用户已经在页面上点过、存过，
不经过请求，但开关关着时 `rt.run` 照样拒绝。

## 2. 给后端别的模块的 Python 接口

模块之间不互相 import（`server/registry.py` 开头的规矩），运行环境把服务对象挂在 `app.state` 上：

```python
rt = getattr(deps.app.state, "runtime", None)      # None = 运行环境模块没起来（/api/modules 里看原因）
```

| 用法 | 说明 |
|---|---|
| `rt.enabled` | 开关开着没有 |
| `rt.why_not()` | 现在不能跑的原因（一句中文），能跑时是 `None`：开关没开 / 安装包版起不了工作进程 / … |
| `rt.check(request)` | 网页请求的门槛（第 1 节），不通过抛 `gate.Denied`（`HTTPException` 403 的子类，`detail` 是给人看的中文，`code` 见第 1 节） |
| `rt.run(code, inputs=None, *, returns=("result",), timeout=30, label="")` | 一次性跑一段代码，返回 `RunResult`（下面） |
| `rt.session(label="", *, preload_q=False)` | 保留变量的会话，返回 `Session`；用完 `close()`，或者 `with rt.session() as s:` |
| `rt.gate.allow_remote` | 用户开没开"允许别的设备使用"（只读；改要走 `POST /api/runtime/settings`，只能在本机改） |
| `rt.Problem` | 平台的问题（开关没开、起不了工作进程、会话已经关了、inputs 传不过去）的异常类，`str(exc)` 是给人看的中文。路由里没接住时，运行环境挂的处理函数把它变成 409 `{"error": …}` |

`rt.run` 的参数：

- `code`：源代码，最长 200 KB。在一个全新的进程里跑（预先热好一个备用进程，开销在几十毫秒），跑完进程就扔掉。
- `inputs`：`{变量名: 值}`，跑之前放进全局变量。值的类型见第 3 节。
- `returns`：跑完要取回的变量名。默认取 `result`；没定义的名字记在 `res.missing`，不算错。
- `timeout`：秒，默认 30，最长 600。到点先中断（同 Ctrl+C），2 秒还没停就杀掉进程，`status` 是 `"timeout"`。
- `label`：谁要跑的（`"chart.indicator"`、`"quant.strategy"`、`"agent"`），记日志、显示在运行环境的状态里。

`RunResult`（`rt.session().execute()` 返回的也是它，多两个字段）：

| 字段 | 说明 |
|---|---|
| `status` | `"ok"` / `"error"`（代码抛了异常）/ `"timeout"` / `"interrupted"`（被中断）/ `"crashed"`（工作进程意外退出） |
| `ok` | `status == "ok"` |
| `values` | `{名字: 值}`，第 3 节的类型 |
| `missing` | `returns` 里没定义的名字 |
| `stdout` / `stderr` | 打印的内容，各保留前 1 MB（`truncated` 为真时后面的没留），超出时末尾有一行说明 |
| `error` | 出错时：`{"ename", "evalue", "line", "traceback": [行…], "text"}`。`line` 是用户代码里的行号（语法错误也有），`traceback` 只留用户代码那几层，`text` 是拼好的一段，能直接给人看 |
| `seconds` | 用时 |
| `outputs`、`execution_count` | 只有会话有：笔记本格式的输出（第 5 节） |

`Session`（笔记本的内核就是它）：

```python
with rt.session(label="quant.strategy") as s:
    s.set("bars", df)                       # 放一个变量进去
    r = s.execute("sig = bars.close.rolling(20).mean()", timeout=60)
    sig = s.get("sig")                      # 取回来（没有这个变量抛 KeyError）
    s.variables()                           # [{name, type, shape, size, repr}]
    s.table("df")                           # 一个变量的表格预览（DataFrame / Series / 数组），别的类型 None
    s.interrupt(); s.restart()              # 中断正在跑的；重启（变量全没）
```

`execute` 不传 `timeout` 就一直等（笔记本这样用）；跑的时候想看输出，传 `on_output=lambda output: …`
（nbformat 的一条输出，在调用 `execute` 的那个线程里、`execute` 还没返回时回调）。
会话里最后一行是表达式时，它的值作为 `execute_result` 输出（和 Jupyter 一样）。
一个会话一次只做一件事：`execute` / `set` / `get` / `variables` 排队；`interrupt`、`restart`、`close` 随时可以在别的线程里调。
`interrupt` 只发中断（代码不理会时不会自动杀，要停就 `restart`，正在跑的那次 `execute` 返回 `"interrupted"`）。
进程意外退出后 `status` 是 `"crashed"`，下次用这个会话时自动起一个新进程（变量没了，和 Jupyter 一样）。
开关被关掉时所有会话的进程都停掉（会话对象还在，开关再打开后接着用）。

## 3. 值怎么过进程边界

不用 pickle（服务这边解 pickle 等于在服务进程里执行工作进程给的代码，"崩了不连累服务"就不成立了）。用自己的编码：
一行 JSON 的头 + 若干段原始字节。两边都只认下面这些类型，解码时只构造数据，不执行任何代码。

| 类型 | 说明 |
|---|---|
| `None`、`bool`、`int`、`float`（含 NaN、±inf）、`str`、`bytes` | 原样 |
| `list`、`tuple`、`set`、`dict`（键可以是这里的任何可哈希类型） | 原样 |
| `datetime.date`、`datetime.datetime`（带不带时区都行）、`datetime.time`、`datetime.timedelta`、`decimal.Decimal` | 原样 |
| numpy 数组 | 数值、布尔、`datetime64`、`timedelta64`、定长字符串按原始字节传（不拷贝成列表）；`object` 数组逐个元素编码，最多 10 万个 |
| numpy 标量 | 变成对应的 Python 值 |
| pandas `Series`、`DataFrame`、`Index`（含 `RangeIndex`、带时区的 `DatetimeIndex`、`MultiIndex`）、`Timestamp`、`NaT` | 原样；分类列按普通值传 |
| 别的对象 | 变成 `Unrepresentable(type, text)`（类型名 + `repr` 的前 2000 字）：知道是什么，但拿不回对象本身 |

一次传的数据最多 256 MB，超了报"数据太大"。

## 4. 工作进程怎么起

- **从源码运行**：`[sys.executable, "-I", "-X", "utf8", "-c", "<把项目根目录加进 sys.path，再 import stockagent.server.runtime.worker 的 main>"]`。
  `-I` 不读 `PYTHON*` 环境变量、不把当前目录放进 `sys.path`。工作目录是 `<data_dir>/runtime/files`（用户自己的文件和公共代码，
  也加进 `sys.path`）；装过的包（第 6 节）加在 `sys.path` 最后，软件自带的版本优先。
- **打成安装包**（PyInstaller，`sys.executable` 是应用自己）：用 `[sys.executable, "--kanpan-runtime-worker"]` 起，
  要安装包的入口 `packaging/desktop/launch.py` 在打开窗口之前认这个参数（改法已发给 leader，见第 11 节）。入口还没认这个参数时，
  **不起进程**（否则会再开一个窗口），状态里写"这个安装包还不能跑 Python：入口还没接上工作进程"。
  安装包里没有 pip，第 6 节的装包做不了，页面如实写，请从源码运行（`./run.sh`）。
- 通信：工作进程的标准输入收请求、一个复制出来的私有管道发回应；它自己的文件描述符 1、2 都指到标准错误，
  服务这边一直读着（只留最后 64 KB），C 扩展直接写 fd 的输出、`faulthandler` 的崩溃记录在这里，进程意外退出时附在说明里。
- 中断：服务发一条"中断"消息，工作进程的读线程把 SIGINT 发给自己的主线程（POSIX 用 `pthread_kill`，能把 `time.sleep`
  这类阻塞叫醒）；Windows 上先用 `signal.raise_signal(SIGINT)`（CPython 的 C 层处理函数会置位 SIGINT 事件，叫醒
  `time.sleep`），不行时退到 `_thread.interrupt_main()` 再置位 `_PyOS_SigintEvent`（后一个办法取自 Talyx 的
  `kernel_launch.py`，Apache-2.0）。一次性运行到点中断，2 秒还没停就杀；会话里只中断不杀，界面给"强制停止"（重启）。
- 备用进程：真正启动服务时（`deps.live`），一次性运行用完以后在后台起一个备用的（先 import 好 numpy、pandas），
  下一次直接用它；闲置 10 分钟收掉。测试里不起（测试里要试它，自己建 `RuntimeService(spare=True)`）。
- 进程组：POSIX 上 `start_new_session=True`，Windows 上 `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`，终端里的 Ctrl+C
  不会连带打断，也不弹黑窗口。服务退出时（标准输入读到结尾）工作进程自己退出；应用关闭时把还活着的都杀掉。
- 测试里起的工作进程带一个只在测试里用的开关：进程里本机以外的连接一律拒绝（断网保护拦不到子进程）。
  判断"在测试里"看环境变量 `PYTEST_CURRENT_TEST`（pytest 跑每个测试时设的），不用改 conftest。

## 5. 笔记本

- 文件：标准的 `.ipynb`（nbformat 4.5），存在 `<data_dir>/runtime/notebooks/<id>.ipynb`，名字记在 `metadata.kanpan.name`。
  这样拿到 Jupyter、Colab（方案 8.9）都能直接打开。版本号 = 文件内容的 SHA-256 前 16 位，保存时对不上就 409（别处改过）。
- 页面像 JupyterLab：代码格、Markdown 格，输出（文本、表格、报错、图），侧栏是变量列表；顶上是内核状态
  （启动中 / 空闲 / 运行中 / 已停止）、中断、重启。停止输入 2 秒自动保存（最多 20 秒存一次，跑格子之前也存）。
  **单个输出超过 2 MB 不保存**，换成一行"输出太大，没有保存；再跑一次这一格就能看到"。
- 内核：每个笔记本一个 `Session`，第一次跑格子时启动；跑的格子排队（Jupyter 的规矩），中断时当前格得到
  `KeyboardInterrupt`，排在后面的不跑（"前面的格子被中断了"）。内核意外退出：写明退出码和最后几行错误输出，变量没了，点重启继续。
- 输出用 nbformat 的写法：`stream`、`execute_result` / `display_data`（`data` 里按类型）、`error`（`ename`、`evalue`、`traceback`；
  事件里多一个 `line`，存文件时去掉——nbformat 4.5 的输出不许有多余的字段，多了 Jupyter 打开时报格式不对）。
  `data` 里会出现的类型：`text/plain`；`application/vnd.kanpan.table+json`（DataFrame、Series：`{shape, columns: [{name, type, missing}], rows: 前 500 行}`）；
  `image/png`（base64，matplotlib 的图——要用户自己装 matplotlib，工作进程用 Agg 后端，每格跑完把新画的图收进输出）；
  `application/vnd.kanpan.chart+json`（内核里自带的 `chart(数据, kind="line")`，不靠任何新依赖，页面用 SVG 画折线 / 柱状）。
  **不出 HTML 输出**（`_repr_html_`）：页面里渲染别人生成的 HTML 有跨站脚本的风险，表格走上面的 JSON。
- `input()`：格子里调用时页面在输出末尾给一个输入框；一次性的 `rt.run` 里调用会报错"这里不能用 input()"。
- `q.*`：内核启动时 `import stockagent.server.research.qapi as q`（tx-quant 写，`769c817`，用法在 `docs/tx-quant-notes.md` 第 3 节）；
  载入失败时 `q` 换成一个占位对象，一用就报"q 不能用：<原因>"，内核状态（快照的 `q_problem`）里也写原因。对 `qapi.py` 的要求：import 时不联网、不做重活；**不要调 `config.get_settings()`**（它会读项目的 `.env`），
  数据目录读环境变量 `STOCKAGENT_DATA_DIR`（工作进程里设成服务的数据目录）。
- 格子里写 `%pip`、`!pip` 这类的，拒绝并提示"到「装包」页装"（Talyx 也这样）。

## 6. 装包（`stockagent/server/runtime/packages.py`，页面 `stockagent/web/js/runtime/packages.js`）

- 单独的环境 `<data_dir>/runtime/pyenv`：第一次装时用软件自己的解释器 `python -m venv` 建（只在从源码运行时）。
  里面放 `_kanpan_bundled.pth`，指向软件自带的包所在的文件夹（`importlib.metadata` 的 `locate_file("")`），pip 就把软件自带的包
  当成"已经装了"，不重复下载。`.pth` 在 Python 3.13 起按 UTF-8 读、以前按系统编码读，写的时候照着来（路径里有中文时要紧）。
- 装：`<pyenv 的 python> -m pip install --disable-pip-version-check --no-input --progress-bar off --no-warn-script-location
  --constraint <pyenv>/kanpan-constraints.txt -- <包…>`。版本表 = 软件自带的每个包 `名字==版本`（pip 自己除外），每次装前重写，
  所以**软件自带的版本不会被改**。冲突时从 pip 的"The conflict is caused by"那几行摘出是哪个包要哪个版本、软件自带的是哪个版本，
  再按用户写没写版本号给下一步：写了版本号的，去掉再试；没写的，pip 已经试过找得到的版本，这个包装不进软件，可以放到 Colab 上跑；
  直接点名要自带包的别的版本的，去掉版本号就是用自带的。找不到包、连不上、要编译没编成、磁盘满、没权限也各有一句。
- 包名只收 `名字[extras]版本条件` 的写法（一次最多 20 个，每个不超过 100 字），不收网址、文件路径、pip 的选项；名字前面有 `--`，
  不会被当成选项。卸载只写名字。
- pip 的环境：去掉像密钥的环境变量和 `PYTHONPATH`、`PIP_TARGET` / `PREFIX` / `ROOT` / `REQUIREMENT` / `CONSTRAINT` / `EDITABLE`
  这些会改"装到哪里、装什么"的，加 `PIP_USER=0`、`PYTHONUTF8=1`；保留 `PIP_INDEX_URL` 这类（用户配的镜像）。
- **只有用户点了才联网、跑 pip**；同一时间只做一件（装或卸）；pip 的输出原样看得到（最多留 600 行）、能停（给整个进程组发 SIGTERM，
  3 秒后 SIGKILL；Windows 用 `taskkill /T /F`），最长 30 分钟。停下以后说"装了一半的包可能不完整，要用的话再装一遍"。
- 装完、卸完：扔掉备用进程；正在跑的内核要重启才跟上——`GET /packages` 的 `restart` 列出是哪些笔记本，页面给「重启」按钮；
  别处开着的 Python 列在 `other_sessions`，下次重新打开时跟上。
- 用户要的包记在 `<data_dir>/runtime/requirements.txt`（pip 的写法，一行一个；软件自带的不记）。软件换了 Python 小版本
  （比如 3.13 → 3.14）时环境作废：页面说明，下次装包时重建，并照记录把装过的一起装回。
- 卸载只卸点名的那个（跟着装上的依赖留着），只卸 `<pyenv>` 里的；软件自带的不让卸。
- 工作进程用 `--site <pyenv 的 site-packages>`（`site.addsitedir`），排在 `sys.path` 最后，软件自带的包优先。
- 测试里不真装：执行命令的函数是参数（`Packages(runner=…)`，和 Talyx 的 `packages.py` 一样），替身照 pip 的样子输出、写文件。
  真 pip 的输出录在 `tests/runtime_fixtures/pip_output/`（2026-12-09 在本机断网、用自己做的 wheel 录的，说明见那里的 README）。
- 安装包版（PyInstaller）：没有 pip，也没有能建环境的解释器，**做不了**；页面只说这一句和怎么办（从源码运行，或者放到 Colab 上跑）。

## 7. 从文件装模块（`stockagent/server/runtime/modules.py`，页面 `stockagent/web/js/runtime/modules.js`）

### 7.1 模块长什么样

```
hello_echo/                    文件夹名随意；ZIP 里可以多包一层文件夹
  kanpan.module.json           清单（必须有）
  backend/                     后端（可选）：一个 Python 包
    __init__.py
    api.py                     register(deps)，写法见 server/registry.py 开头
  web/                         页面（可选）
    page.js                    export default 页面的类
    page.css                   （可选）
```

清单：

```json
{
  "manifest": 1,
  "id": "hello_echo",
  "name": "示例模块",
  "version": "1.0.0",
  "description": "一句话说明",
  "requires": ["market"],
  "backend": "backend",
  "page": {"entry": "web/page.js", "css": ["web/page.css"], "label": "示例", "icon": "module"}
}
```

| 字段 | 说明 |
|---|---|
| `manifest` | 清单格式的版本，现在是 1 |
| `id` | `^[a-z][a-z0-9_]{1,39}$`。不能和自带的模块（`server/registry.py` 的 `MODULES`）重名，也不能和已有接口 `/api/<第一段>/` 撞（比如 `status`）；`modules`、`runtime`、`kanpan_modules` 留着不给用 |
| `name`、`version`、`description` | 名字（1~40 字）、版本（`1.2.3`，最多四段，可带 `-beta.1` 这种后缀）、说明（最多 500 字） |
| `requires` | 用到的模块 id（自带的或装的，最多 20 个）。用到的没起来时它起不来；有起着的模块用到它时，它不能停用、不能卸载；装的时候查循环（"依赖绕成了圈：a → b → a"） |
| `backend` | 后端包在模块里的路径，每一段都要能当 Python 的包名，里面要有 `__init__.py` 和 `api.py`。按 `kanpan_modules.<id>.<backend 用点连起来>` 导入，`api.py` 的 `register(deps)` 挂路由 |
| `page` | 页面：`entry` 入口（.js / .mjs）、`css` 样式（最多 10 个，要在入口所在的文件夹里）、`label`（1~8 字，「打开「…」」按钮上的字，默认取名字的前 8 个字）、`icon`（图标名，先存着，见下面"页面的规矩"） |

`backend` 和 `page` 至少要有一样。清单不合规矩时，报错里说清是哪个字段、现在写的是什么（字符串放在「」里）。

后端的规矩（装上、启用、重新加载时检查，不合规矩就卸下来，原因写在列表的那一行上）：

- 接口一律 `/api/<id>` 或 `/api/<id>/…`。
- 给助手的工具：名字以 `<id>_` 开头、只用小写字母数字和下划线、不和别的重名，要有 `handler`，`effects` 不能空
  （跑代码的要带 `code`，见第 9 节）。`features` 也要以 `<id>` 开头。
- 要取另一个装上的模块给的数（清单里 `requires` 了它）：`deps.registry.read(工具名, 参数, installed=True)`。不写
  `installed=True` 只调得到自带模块的只读工具（这一条是 leader 12-09 中午加的，理由在 `docs/terminal-plan.md` 8.10 末尾）。
- `deps` 是软件给自带模块的那一份的副本，多两样：`deps.module_id`、`deps.module_data`（`<data_dir>/modules/<id>/`，装的时候建好）。
  **卸载只删代码，数据留着**，再装回来还在。`deps.scheduler.every(...)`、`deps.events.subscribe(...)` 套了一层：停用、重新加载、
  卸载以后，它以前登记的定时任务和事件处理不再被调（注册表的这两样没有"撤销"）。
- `register` 返回的 `close` 在停用、重新加载、卸载、关服务时调。
- 和软件在**同一个进程**里：它出错只影响它自己的接口，但它要是把进程弄崩（比如 C 扩展出错），整个服务会跟着停。
  这一点和 Talyx 不同（Talyx 每个模块一个进程），页面上写明。

页面的规矩：

- 入口 `export default` 一个页面的类：`constructor(app)`、`el`（根节点）、`show(参数, fresh)`，可选 `hide()`、`context()`
  （给助手看现在在看什么，和内置页一样）。`参数` 是地址里 `#/runtime/m/<id>/` 后面那一段，没有就是 `null`；`fresh` 是不是刚换到这一页。
- 页面放在「运行环境」页里：地址 `#/runtime/m/<id>`，上面一条是返回「全部模块」、名字和版本。照内置页写了 `.view` 也行
  （外面已经留了边，`.view` 的内边距在这里归零）。**不进全局导航**：12-09 界面会话定的，模块页就留在 `#/runtime/m/<id>`；
  「运行环境 → 模块」就是 Talyx 社区页里「已安装」那一半，没有「发现」（没有在线的模块目录，模块只从文件装）。
  界面会话说过，要让每个模块单独成为工作区的一块面板，它可以在 `registry.js` 加 `registry.add / remove`——现在没要，`icon` 先存着。
- 宽屏（≥ 900）时几页同时在屏幕上（界面会话的工作区，`docs/terminal-ui-notes.md` 1.3），运行环境页可能只是其中一块面板，
  模块的页面在它里面。所以：量宽度用 `app.stageWidth(this.el)`；高度写 `var(--stage-h, 100dvh)`，不写 `100dvh`；挂在
  document / window 上的快捷键先问 `app.isFocused(this.el)`；定时刷新在 `hide()` 里停（运行环境页被藏起来、换到别的模块页时都会调，
  回来时再调 `show(参数, true)`）。
- 外壳的齿轮上的点和设置页的「需要处理」读 `GET /api/modules`（界面会话 a772939）：里面只有**导入或 `register` 出错**的从文件装的
  模块。运行环境自己的检查没过的（清单有问题、要的模块没开、接口路径或工具名越界）不进注册表，只在 `GET /api/runtime/modules`
  （不设门槛）里：`on` 为真、`enabled` 为真、`up` 为假的就是没起来，原因在 `error`（已告诉界面会话）。模块页上装、启用、停用、
  重新加载、卸载做完，以及开关运行环境以后，页面调一次 `app.refreshBackends()`（外壳有这个方法时），点马上跟上。
- 文件从 `/api/runtime/modules/<id>/files/<记号>/<相对入口所在文件夹的路径>` 取。`记号`（stamp）在装、换版本、重新加载时换，
  浏览器会取新的，不会用缓存里的旧代码。引用软件自己的东西写绝对路径：`import { h, toast } from "/js/ui.js";`；
  引用模块自己的文件用相对路径（`./helper.js`）。样式只用 `app.css` 的令牌。能取的文件：js、mjs、css、json、svg、png、jpg、
  gif、webp、woff、woff2、txt；不跟符号链接。

### 7.2 装和管

- 页面：「运行环境 → 模块」（`#/runtime/modules`）。列表在上（每行：名字、版本、开着 / 停用 / 没起来、说明、有什么、
  用到谁、没起来的原因，「打开「…」」和「…」菜单：停用或启用、重新加载、卸载…），装的地方在下（说明、"不是沙箱"的提醒、
  「选文件夹…」「选 .zip…」）。卸载要在弹框里再点一次，弹框里写着数据留在哪个文件夹。
- 选文件夹（`<input webkitdirectory>`）时页面先把文件打成一个不压缩的 ZIP（`modules.js` 的 `zipFiles`，跳过 `__MACOSX`、
  `__pycache__`、`.git`、`node_modules`、`.DS_Store`、`._*`、`.pyc` 这些）再传；选 .zip 直接传。请求体就是 ZIP 本身
  （`Content-Type: application/zip`，最多 60 MB），后端只有一条检查的路。本机的调用方（测试、脚本）可以给路径：
  `POST /modules/install-path {path, replace}`（完整路径，文件夹或 .zip）。
- 解压前逐条检查：不是 ZIP 或坏了、条目太多、加了密码、符号链接、绝对路径和盘符、`..`、控制字符、Windows 上存不了的名字
  （`:<>"|?*`、结尾的点和空格、`CON`、`NUL`、`COM1` 这些）、只差大小写的重名、既是文件又是文件夹；`/` 和 `\` 都当分隔符。
  文件最多 2000 个、合计最多 50 MB（按实际写出的字节算，不信 ZIP 头里写的大小）。清单在最外层，或者在唯一的那层文件夹里。
  任何一条不过，**一个文件都不留**，报出是哪一条路径。先解到 `<data_dir>/runtime/modules/.staging-*`，查完清单再挪到
  `<data_dir>/runtime/modules/<id>/`；换版本时旧的先改名再删。
- 已经装了同一个 id：409，`code: "exists"`，带 `installed`、`incoming` 两边的名字和版本，页面问"换成这一份？"；
  带 `replace` 再装就换代码，启用没有照旧，数据留着。
- 启用 / 停用 / 重新加载 / 卸载，装卸都用 `deps.registry.add / remove`（路由挪到 `/api/{rest:path}` 前面；卸下时调 `close`）。
  重新加载 = 卸下、清掉 `sys.modules` 里 `kanpan_modules.<id>` 下的代码、再装上。
- 状态存在 `<data_dir>/runtime/modules.json`（`{modules: {id: {enabled, installed, stamp}}}`）。运行环境的开关管着模块：
  关掉时全部卸下（接口没了），打开时启用着的装回来；**服务重启后开关开着，就按依赖的先后自动装回来**。`requires` 里写自带的
  `runtime` 也认（模块是在它注册的过程中装的）。
- 页面上写明："这不是安全沙箱，只安装你信任的模块"（`modules.WARNING`，`GET /modules` 也返回这句）。
- 运行环境排在 `server/registry.py` 的 `MODULES` 最后：启动时装回模块那一刻，自带模块的接口都已经挂上，查"id 撞没撞已有接口"
  才是全的（自带模块的 id 不管注册没注册都在 `registry.states` 里）。挪动 `MODULES` 的顺序时记着这一条。

### 7.3 示例模块

`tests/runtime_fixtures/hello_echo/`：后端挂 `GET /api/hello_echo/ping`（把话回出来，次数记在 `module_data/count.json`）、
一个只读工具 `hello_echo_ping`，`close` 时写 `closed.txt`；页面一个输入框和「问一下」。`tests/test_runtime_modules.py`
用它和它的各种改坏的副本走一遍：装（文件夹、ZIP、多包一层、带垃圾文件）、各种坏 ZIP 和坏清单、用、停、启、重新加载、
换版本、卸载后数据留着、重启后按依赖自动装回、开关关掉再打开、门槛。

## 8. HTTP 接口（`/api/runtime/…`，页面、社区页用）

"全套"= 第 1 节的开关 + 本机 + Origin + 口令。

| 方法 | 路径 | 用途 | 门槛 |
|---|---|---|---|
| GET | `/status` | 开关、能不能跑和为什么、Python 版本、是不是安装包版、安全说明的文字、内核和模块概况 | 登录即可 |
| GET | `/token` | 这次页面用的口令 `{token, header: "X-Runtime-Token"}` | 本机（或已允许远程）+ 同源 |
| POST | `/settings` | `{enabled?, allow_remote?}` | 本机 + Origin + 口令（打开之前也能调） |
| POST | `/run` | `{code, inputs?, returns?, timeout?}` 一次性跑 | 全套 |
| GET / POST | `/notebooks` | 列表 / 新建 `{name}` | 全套 |
| GET / PUT / DELETE | `/notebooks/{id}` | 读 / 存 `{notebook, version}`（409 = 别处改过）/ 删 | 全套 |
| POST | `/notebooks/{id}/rename` | `{name}` | 全套 |
| GET | `/notebooks/{id}/kernel` | 内核状态、变量、正在跑和排队的格子、这次会话里每格最新的输出 | 全套 |
| POST | `/notebooks/{id}/kernel/execute` | `{cell, code}`，排队，马上返回 | 全套 |
| POST | `/notebooks/{id}/kernel/{interrupt,restart,stop}` | | 全套 |
| POST | `/notebooks/{id}/kernel/input` | `{cell, value}`：回答 `input()` | 全套 |
| GET | `/notebooks/{id}/kernel/events?after=&wait=` | 长轮询：`after` 之后的事件，没有就最多等 `wait` 秒（≤25） | 全套 |
| GET | `/notebooks/{id}/kernel/variables/{name}` | 一个变量的表格预览 | 全套 |
| GET | `/packages` | 能不能装、要的包、装了的、正在装的进度、哪些内核要重启 | 全套 |
| POST | `/packages/install`、`/packages/uninstall`、`/packages/cancel` | `{packages: […]}` | 全套 |
| GET | `/modules` | `{modules, on, warning}`：每个模块的清单、启用没有、起没起来和原因、用到谁和被谁用、工具、记号、代码和数据的文件夹 | 登录即可 |
| POST | `/modules/install?replace=true` | 请求体是 ZIP 本身（最多 60 MB）；已经装了又没带 `replace`：409 `code: "exists"` | 全套 |
| POST | `/modules/install-path` | `{path, replace}`：本机的文件夹或 .zip（完整路径） | 全套 |
| POST | `/modules/{id}/{enable,disable,reload}` | 返回 `{module, modules, on, warning}` | 全套 |
| DELETE | `/modules/{id}` | 卸载（只删代码），返回 `{removed: {id, name, data_dir}, …}` | 全套 |
| GET | `/modules/{id}/files/{记号}/{路径}` | 模块的页面文件（`import` 带不了请求头，所以不要口令；记号不对、模块没起来都 404） | 开关开着 + 本机或允许远程 + Origin |

内核事件（长轮询 `GET …/kernel/events?after=<seq>&wait=<秒>&epoch=<epoch>` 返回 `{epoch, seq, state, events: […]}`；
`epoch` 是内核这一辈子的编号，服务重启就变。`epoch` 对不上、`after` 太旧（事件只留最近 2000 条）时返回
`{epoch, seq, state, reset: true, snapshot}`，页面按快照重画。快照 = `GET …/kernel` 的返回：`{epoch, seq, state, message,
q_problem, python, running, queued, outputs: {格子: {run, outputs, count, status, seconds}}, variables, input}`）。
另有 `GET /notebooks/{id}/file`：下载 `.ipynb`；`POST /notebooks` 带 `notebook` 就是导入。

```
{"seq", "type": "state",   "state": "starting|idle|busy|restarting|dead|none", "message"}
{"seq", "type": "queued",  "cell", "run"}
{"seq", "type": "started", "cell", "run"}                       （格子号要跑完才知道，在 done 里）
{"seq", "type": "output",  "cell", "run", "output": <nbformat 的一条输出>}
{"seq", "type": "done",    "cell", "run", "status": "ok|error|interrupted|cancelled", "count", "seconds", "reason"?}
{"seq", "type": "variables", "variables": [{name, type, shape, size, repr}]}
{"seq", "type": "input_request", "cell", "prompt", "password"}   {"seq", "type": "input_done", "cell"}
```

`/status` 里 `features` 报 `"runtime"`（模块注册表）；页面按它显示入口。

## 9. 给 tx-chart、tx-quant、tx-agent 的接入说明

接口见第 1、2 节（门槛、`app.state.runtime`）。下面 9.1 是 Colab 的底座，9.2~9.4 是三个会话各自要知道的。

运行环境自己也往工具目录（`register` 返回的 `tools`）里放几样，给助手和外部 AI 用：`runtime_run_python`（一次性跑一段代码，
`effects` 是 `code`、`write`、`delete`、`external`——跑代码什么都可能做；`code` 是方案 8.10 的标签，助手据此每次先问）、笔记本的列出 / 读 / 改一格 / 跑一格。开关关着时都返回"运行环境没有打开"。
要不要先问用户由助手的权限档决定（tx-agent）。

`runtime_notebook_run` 带 `code_for`（这次要跑的那一格存下来的源码，给批准卡片看；找不到是空字符串）。`runtime_packages`
是只读的（`effects: ["read"]`）：软件自带的包（`名字==版本`）、用户装的、能不能装和为什么。**装包、卸包不给工具**：
要联网、要跑别人的代码，只在「装包」页里由人点。

`runtime_modules` 也是只读的：装了哪些模块、开着没有、没起来的原因、各自给了哪些工具。装上的模块自己的工具（名字以
`<模块 id>_` 开头）和自带模块的一样出现在工具目录里（`registry.tools()`），停用、卸载后就没了。**装模块、卸模块不给工具**：
要跑别人的代码，只在「模块」页里由人点。

### 9.1 导出到 Colab、导回（方案 8.9，`stockagent/server/runtime/colab.py`、`colab_helper.py`）

底座在这里，哪些任务能导、导什么归 tx-quant。Colab 那边用到的接口按官方的 FAQ 和 colabtools 的源码
（`google/colab/files.py`、`drive.py`，2026-12-09 读）定的，依据写在 `colab_helper.py` 开头。**没有在真的 Colab 上跑过。**

**怎么用**（`rt = getattr(deps.app.state, "runtime", None)`，`rt.colab` 不要求运行环境开着——导出、导回都不在本机跑代码）：

```python
from stockagent.server.runtime.colab import Job, collect_sources   # 只 import 这两个名字；别的走 rt.colab

code, third_party = collect_sources(["stockagent.backtest.rl_tune"])  # 顺着 import 收齐 stockagent 里的源码（含 __init__.py）
exp = rt.colab.export_job(Job(
    kind="rl_tune",                       # 自己起的种类名（小写），导回时按它找处理函数；不能叫 notebook
    title="强化学习调参：淡定猴，沪深300 抽 60 只",
    code=code,                            # {相对路径: 源码}；代码要读的 .json 这类数据文件自己加进来
    entry="stockagent.backtest.rl_tune:colab_main",
    params={...},                         # JSON
    data={"prices.npz": blob, ...},       # {文件名（可带子目录）: bytes}；≤2 MB 的打进笔记本（合计 ≤8 MB），其余另给一个压缩包
    describe=["沪深300 抽样 60 只的日线，2005-01 ~ 2026-11", ...],   # 给人看的"带上去的东西"，导出的第一格和页面都显示
    meta={...},                           # 你自己的记录，导回时原样还给你
    import_hint="在研究页……导回",          # 结果去哪里导回（默认是运行环境页）
))
# exp = {job_id, kind, title, created, files: [{name, size, what}], describe, warnings, fingerprints, imported, ...}
# 文件：rt.colab.file(job_id, name) -> Path；网页下载走 GET /api/runtime/colab/{job_id}/files/{name}

rt.colab.on_import("rl_tune", handler)    # handler(Imported) -> {"text": "记成了一次运行", ...}；抛 RuntimeProblem 就是不收
```

- 比运行环境先注册的模块（研究模块）在 register 里拿不到 `app.state.runtime`：先 `deps.events.subscribe("runtime.colab", fn)`，
  运行环境在自己的 register 末尾发一次 `runtime.colab`（payload `{"colab": Colab}`），在 `fn` 里调 `on_import`。
  没有登记处理函数的种类（笔记本除外）**导回时拒收**，什么也不留，说"导出这个任务的模块现在没有起来……压缩包留着"：
  以前是"先存着"，但存下的交不到模块手里，同一个压缩包再导又只回 `again`（tx-quant 12-09 指出）。

- 入口函数：`entry(params, data_dir: Path, out_dir: Path, progress) -> 能存成 JSON 的结果`。大的数组写成文件放进
  `out_dir`（导回时原样带回）。**长任务分段**：`progress.step(键, 函数, 参数…)` 第一次算完存下来，重跑时直接读
  （键是能存成 JSON 的东西，如 `["fold", 3]`）；也有 `progress.put / get / has`。进度默认在 `/content` 下（同一个运行时里
  重跑能接上），笔记本里有一格可选的"存到云端硬盘"（运行时被回收以后也能接上）。进度文件用 pickle，只在 Colab 上用、不导回。
- 只能用标准库和 Colab 上有的包：Colab 预装了哪些包，FAQ 里没列。`collect_sources` 返回的第三方包名单（numpy、pandas……）
  拿去自己判断；要另装的话目前没做（需要时说一声，我加一格 `pip install`）。导出的笔记本在测试里是用 `python -I -S`
  （连 site-packages 都没有）跑的，证明它不靠仓库、不靠本机装的东西。
- 导回：页面（或你的页面）把压缩包 POST 到 `/api/runtime/colab/import`（请求体就是压缩包，过运行环境的门槛：
  Origin、`X-Requested-With`、口令，见第 1 节；不要求开关打开），或者服务里直接 `rt.colab.import_result(bytes 或文件对象)`。
  核对：任务号是这台电脑导出过的；代码、参数、数据的指纹是 Colab 上跑的时候现算的，和导出时一样；Colab 上改过源码或参数
  （或者在笔记本任务里多跑了别的格子）的，那边打包时就标上，这边拒收并说明；每个结果文件的 SHA-256 和大小对得上；
  没有清单以外的文件、链接文件、跳出目录的路径；比清单写的大就停（防压缩炸弹）。同一份结果再导一次返回 `again: True`，不再调处理函数。
- `Imported`：`job_id, kind, title, meta, result（入口函数的返回值）, files（{相对路径: Path}，只在调用期间有效）, info
  （在哪儿跑的 colab、python 版本、用时、分段进度的新算 / 接着用段数）`。**结果文件当不可信的数据读**：JSON / CSV /
  `np.load(..., allow_pickle=False)`，不要 `pickle.load`。"偷看未来"的检查照样做（方案 8.9）。
- **不带密钥**：只放你给的源码、参数、数据和 `colab_helper.py`，不读环境变量、不读设置；另外导出前查一遍看盘助手自己存的
  密钥（数据目录里 JSON 设置文件中名字像 key / token / secret / password / webhook 的值，加上数据目录里 SQLite 库名叫 `secrets`
  的列——助手把通知渠道的 Telegram 令牌、PushPlus token、飞书和 Discord 的 webhook、飞书签名密钥存在 agent.db 的 `notify_channels`
  表这一列，tx-agent 12-09 说的；webhook 这类网址另记最后一段路径和查询参数里的令牌，只抄了那一段也认得出），出现在源码、参数、
  数据里就拒绝导出；像密钥的写法（`sk-…`、`api_key = "…"`）出现就在 `warnings` 里提醒。库里别的列（地址、chat_id、用量价格）不看；
  外部 AI 的接入口令不在查的范围。`tests/test_runtime_colab.py` 有一条照助手自己的接口存通知渠道再导出的测试，表名、列名改了它会挂。
- 安装包版：leader 在 8ddcf16 里让安装包带上 `stockagent` 的 `.py` 源码（`kanpan.spec` 的 `module_collection_mode` 是 `pyz+py`），
  `helper_source()`、`collect_sources()` 在包里读得到（leader 拿包里的程序当工作进程验过）。读不到源码时导出仍会说"安装包里没带……"。

运行环境页自己的用法：笔记本的「…」菜单里「导出到 Colab…」（kind 是 `notebook`：格子原样带过去，前面加辅助代码和选的数据文件，
最后一格把格子在工作目录里新写、改过的文件打包；导回的文件放到工作目录的 `colab/<任务号>/` 下）。笔记本任务靠 IPython 的
`post_run_cell` 事件记下跑过哪些格子（`result.info.raw_cell`、`result.success`），没在真的 IPython 里试过，测试里用的是替身。

HTTP（都在 `/api/runtime/` 下，过门槛）：`GET notebooks/{id}/colab`（导出前看：几格、用没用 q、像密钥的提醒、可选的数据文件）、
`POST notebooks/{id}/colab {files: [...]}`（这两个要运行环境开着）、`GET colab`（全部导出的任务）、`GET colab/{job_id}`、
`GET colab/{job_id}/files/{name}`、`DELETE colab/{job_id}`、`POST colab/import`。

### 9.2 tx-chart：Python 指标

已经接上了（`server/chart/api.py` 的 `python_gate`、`py_run`），和第 2 节一致：请求里有 Python 指标先 `rt.check(request)`，
跑之前看 `rt.why_not()`，再 `rt.run(code, {"bars", "params"}, returns=("result", "style", "colors"), timeout=30, label="chart.indicator")`。

- 一次性运行每次是一个新进程（有预热好的备用进程，几十毫秒；`bars` 越长传得越久）：一张图上几条 Python 指标就是几次。
  以后警报也用 Python 指标的话，按 K 线收盘算一次，别每次行情跳动都跑；后台跑不经过请求、不调 `check`，但开关关着时
  `rt.run` 照样拒绝，警报里写清原因（`rt.why_not()`）。
- 用户在「装包」里装的包，一次性运行里直接 import 得到。指标代码 import 了没装的包时 `res.error["ename"]` 是
  `ModuleNotFoundError`，可以提示到「运行环境 → 装包」（`#/runtime/packages`）去装。
- `res.error["text"]` 里的行号是用户代码自己的行号；`res.stdout` 是 print 的内容（最多 1 MB），现在页面上没显示。

### 9.3 tx-quant：Python 因子、策略，笔记本里的 q

已经接上了（`server/research/pycode.py` 用 `rt.session(label)`，每算一次换一个新进程；`research/api.py` 里有代码的接口过
`rt.check(request)`，Colab 的接口 `need_enabled=False`）。

- 一次传进工作进程的数据最多 256 MB（第 3 节），研究页的 200 MB 上限在这以内。
- 「装包」装的包：一次性运行和新开的会话都 import 得到；已经开着的会话（笔记本的内核）要重启才看得到，装包页会列出要重启的笔记本。
  研究页每算一次换新进程，不受影响。
- 笔记本的内核预先 `import stockagent.server.research.qapi as q`（`rt.session(..., preload_q=True)`）；q 载入失败时内核照样能用，
  一用 q 才报原因。
- Colab 见 9.1。

### 9.4 tx-agent：工具、批准、别的设备

- 运行环境给工具目录的工具：`runtime_run_python`、`runtime_notebook_run`（都是 `code`、`write`、`delete`、`external`；
  前者参数里有 `code`，后者带 `code_for(args) -> str`，返回那一格存下来的源码，找不到是空字符串）、`runtime_notebook_edit`（`write`）、
  `runtime_notebooks`、`runtime_notebook_read`、`runtime_packages`、`runtime_modules`（只读）。开关关着时都回"运行环境没有打开"。
  装包、装模块不给工具。
- 装上的模块的工具：名字以 `<模块 id>_` 开头；`registry.states` 里那个模块的 `builtin` 是 `False`（`agent_api/catalog.py` 的
  `entries` 现在给的 `source` 是 `module:<id>`，和自带模块的分不出来）。它们的 `effects` 是模块自己报的，运行环境只查了
  "不为空"，核对不了真假——模块的代码本来就在软件的进程里跑，装上就等于信了它。要不要给这类工具另标来源、或者一律先问，
  由你定。停用、重新加载、卸载以后，它的工具从 `registry.tools()` 里没了或者换成新的：工具目录每一轮现取就不会用到旧的。
- "允许别的设备使用"：`app.state.runtime.gate.allow_remote`（第 2 节，只读）。你现在就是这么用的，这个名字不改。
- **给用户看过的代码和真跑的要是同一份**：`runtime_notebook_run` 跑的时候才读那一格，批准卡片上给用户看过以后这一格要是又被改了
  （页面上、别的对话用 `runtime_notebook_edit`、外部 AI），跑的就不是用户看过的。所以执行时请把给用户看的那份（`code_for` 当时返回的）
  放在参数的 `_shown_code` 里传回来：和现在存着的对不上就不跑，回"这一格在给用户看过以后又改过了"，对得上就跑这一份（核对和跑之间不再读文件）。
  没带 `_shown_code` 的照旧跑读到的（旧的调用方不受影响）。`_shown_code` 不在 `input_schema` 里，模型自己填了也只会让它对不上而不跑。
  （12-09 tx-agent 来要 `code_for` 时核对过：b097c8e 起就有，`agent/catalog.py` 从注册表的工具 dict 取它，用真实的应用走了一遍，
  `service.code_for` 取得出那一格的源码，运行环境关着也取得出。）以后加的跑代码工具，参数里没有代码的都照这样给 `code_for`。

## 10. 参考了 Talyx 的什么

读的方法：`gh api repos/TalyxTerminal/TalyxTerminal/contents/<路径> -H "Accept: application/vnd.github.raw"`，不克隆、不下载压缩包。

| 读了 | 取了什么 | 没取什么 |
|---|---|---|
| `docs/user-guide.zh-CN.md`（安装、社区、图表的自己写指标、笔记本、软件包、Agent、开发工具、数据和隐私几节） | "没有沙箱""只安装你信任的模块"的说法；社区的"从文件安装（文件夹或 ZIP）、启用、禁用、重新加载、卸载、被依赖的不能禁用、卸载只删代码"；笔记本"超过 2 MB 的单个输出不保存"；装包"不改动自带的版本、冲突时写明是哪个包、装好后重启内核" | 工作区、Bot、开发工具编辑器 |
| `modules/quant/README.md`（Notebooks、Packages、Research code and data、Environments） | 笔记本的功能清单：变量侧栏、内核状态、`input()`、自动保存的节奏（它是停 4 秒、最多 20 秒、跑格子前存；这里停 2 秒）、Agent 跑一格最多等 120 秒；拒绝 `%pip` | Qlib、NautilusTrader、深度学习环境、uv |
| `modules/quant/backend/kernels.py` | 内核的状态机（preparing/starting/idle/busy/restarting/dead）、"回复 + 空闲两样都到了才算一格跑完"、中断后关掉输入框、面板跟不上时丢弃并让它重连的思路（这里是长轮询 + 序号，重连时补齐）、意外退出时附上标准错误的最后几行 | ipykernel / jupyter_client / ZeroMQ、ipywidgets 的 comm 转发 |
| `modules/quant/native/kernel_launch.py` | Windows 上中断：`_thread.interrupt_main()` 再 `SetEvent(_PyOS_SigintEvent())`，能叫醒 `time.sleep`；启动时把启动脚本自己的目录从 `sys.path` 去掉 | 命名事件（这里走管道里的消息） |
| `modules/quant/native/kernel_startup.py` | 变量列表的字段（名字、类型、形状、大小）、DataFrame 的表格输出（前 500 行、每列类型和缺失数）、调用栈只留用户代码的那几层、拒绝 `%pip` 的提示 | 直方图、成果库的显示 |
| `modules/quant/backend/notebook_file.py` | `.ipynb`（nbformat 4）读写、单个输出超 2 MB 换成一行说明、按版本号保存防覆盖 | 经 Developer 模块存文件 |
| `modules/quant/backend/notebook_routes.py` | AI 跑格子的接口形状（等最多 120 秒、超时说"还在跑"）、给 AI 看的输出只留文字（每段最多 4000 字）、`%pip` 的正则 | WebSocket（这里用长轮询，和现有的对话推送一样不引新东西） |
| `modules/quant/backend/packages.py` | 用户的包和软件自带的版本分开解：自带的版本当约束，要动它就报冲突并点名；装是后台任务；失败的保留原来的；执行命令的函数做成参数好让测试换替身 | uv、锁文件、三个环境 |
| `docs/architecture.md`、`contracts/manifest_v5.schema.json`、`examples/example_addon/talyx.module.json` | 清单的字段（id 的写法、版本号、依赖、页面）；"依赖没起来不能启用、被依赖的不能禁用、不许循环"；第三方模块"不是安全沙箱" | 每个模块一个进程、生成的契约文件、扩展点 |
| `tests/platform/test_third_party.py` | 测试要覆盖的几件事：文件夹和 ZIP 都能装；ZIP 里有往外写的路径时一个文件都不写、报出那条路径；卸载只删代码、数据目录还在；卸不掉（Windows 上文件被占用）时保留记录可以再卸 | |

没有整段搬代码；上面取的是做法和数值，出处在这里和代码注释里写明。

## 11. 进度、验证、没做到的

（随做随记。）

- leader 已在 `0fd9341` 让 `packaging/desktop/launch.py` 认 `--kanpan-runtime-worker`（第 4 节）；有测试核对入口里还认这个参数。
  **安装包里起工作进程没有实际打包试过**（没有在本机打 dmg、也没在 Windows 安装包里跑）。

### 工作进程 + 安全开关（第 1~4 节）

做了：`stockagent/server/runtime/` 的 `codec.py`、`worker.py`、`process.py`、`gate.py`、`service.py`、`api.py`
（`/api/runtime/status`、`/token`、`/settings`、`/run`，工具目录里的 `runtime_run_python`）。

验证（`tests/test_runtime_codec.py`、`test_runtime_worker.py`、`test_runtime_gate.py`，都起真的子进程、都断网）：
- 值过进程边界：普通值、numpy 各种 dtype（含大端、不连续、0 维）、pandas 各种列和索引（带时区、MultiIndex、重复列名）原样回来；
  解码遇到不认识的标签、object 数组的原始字节、字节数对不上、引用不存在的字节段都报错；200 万个数的数组来回不变成列表。
- 一次性运行：输入输出、取不到的变量记在 `missing`、每次都是新进程、报错的行号和只留用户代码那几层、语法错误的行号、
  `sys.exit` 算出错不算崩溃、超时中断（`time.sleep`）、不理中断的代码 2 秒后被杀、`os._exit` 和被 SIGKILL 杀掉不连累服务（测试里不用真的段错误：这台 Mac 上会弹"Python 意外退出"）、
  输出超过 1 MB 截断并说明、`input()` 不能用、中文和 emoji 来回、并行跑、开关关掉时正在跑的被停下并说明原因。
- 环境：假的 `ANTHROPIC_API_KEY`、`OPENAI_API_KEY`、`…_TOKEN`、`AWS_SECRET_…`、`…PASSWORD`、`…CREDENTIAL…`、`…AUTH`
  都没传过去（只比较变量名，不打印值），普通变量照传；项目的 `.env` 不会被用户代码间接读进来；测试里的工作进程连不了外网。
- 会话：放变量、取变量、变量列表、`execute_result`、`display(表)`、自带的 `chart()`、报错的格子号和行号、中断后变量还在、
  重启后变量没了、不理中断的代码要重启才停、崩了以后下次自动起新的、`input()` 由调用方回答。
- 门槛（HTTP）：默认关；关着时跑代码 403 `off`；写操作没带 Origin、别的网页的 Origin、本机别的端口、`null`、
  `Sec-Fetch-Site: cross-site`、没带口令、编的口令都 403；别的网页取不到口令；开关本身也要 Origin 和口令；
  服务重启后旧口令作废、开关留着；别的设备（登录了的）403 `remote`，不能自己打开"允许"，本机打开后能跑，
  但开关仍然只能在本机改；没登录的设备在应用的登录检查那里就挡住了；口令 12 小时过期、最多 50 个；设置文件坏了算关。
- 备用进程：用完一次以后起一个、下一次用的就是它（里面 pandas 已经 import 好）、关服务时杀掉。

没验到：Windows 上的中断（`raise_signal` / `_PyOS_SigintEvent`）、杀进程、编码只能等 GitHub Actions 的 Windows 机器跑这些测试；
Windows 上用户代码自己起的子进程，杀工作进程时不会跟着被杀（POSIX 上是整个进程组一起杀）。

### 笔记本的后端（第 5 节）

做了：`notebooks.py`（.ipynb 读写、版本号、单个输出超 2 MB 不存）、`kernels.py`（每个笔记本一个会话、排队、出错或中断后
排在后面的不跑、中断 / 重启 / 停止、`input()`、长轮询事件和快照）、`api.py` 里第 8 节的笔记本接口，工具目录里加了
`runtime_notebooks`、`runtime_notebook_read`、`runtime_notebook_edit`、`runtime_notebook_run`。格子里写 `%pip`、`!pip` 时提示到
「装包」里装，别的 `%` / `!` 命令说明这里是普通 Python。

验证（`tests/test_runtime_notebook.py`，17 个，起真的内核进程）：文件是标准的 nbformat 4.5、Jupyter 存的"一行一项"的 source 也认、
太大的输出换成说明、版本号对不上 409、导入 Jupyter 的笔记本再下载回来；格子按顺序跑、变量留着、`execute_result`、
出错后排着的格子取消、中断后变量还在、重启后变量没了、不理中断的代码重启才停、内核崩了写明退出码、下次跑自动起新的、
`input()` 从页面回答、表格和自带的图出 JSON 不出 HTML、漏了事件给快照、长轮询有事马上回、关开关停内核、删笔记本停内核；
助手的四个工具。q 载入失败时内核照样能用，一用 q 就报原因。

### 笔记本的页面（第 5 节）

做了：`stockagent/web/js/runtime/`（`api.js` 带口令的请求、`outputs.js` 画输出、`notebook.js` 编辑器、`view.js` 整页）、
`stockagent/web/css/runtime.css`，`registry.js` 加了一行。导航里叫「运行环境」，地址 `#/runtime`（笔记本列表）、
`#/runtime/nb/<id>`、`#/runtime/settings`（开关、允许别的设备、现在开着的内核）。导航图标用的是现有的 `panel`
（`ui.js` 的图标里没有"代码"那种，`ui.js` 不归我改）。

- 开关关着时整页只有一句说明和"打开运行环境"（先讲清没有沙箱）；别的设备上、没允许时说要到这台电脑上打开。
- 格子：Shift+Enter 跑完到下一格、Ctrl/⌘+Enter 原地跑、Alt+Enter 跑完在下面加一格；Tab 缩进、回车跟着上一行缩进（冒号结尾多缩 4 格）；
  输入法选字时（`isComposing`）这些键都不管。Markdown 格离开时渲染、点一下回到编辑。
- 输出：文字（去掉 ANSI 颜色码、处理 `\r`）、报错（中断时标题写"被中断了"）、表格（行号列、缺失值浅色、整数值的浮点列照样写 `.0`）、
  自带的图（SVG，刻度按 Heckbert 的 nice numbers，纵轴用万 / 亿，指到哪一列图例显示那一列的值，宽度变了重画）、PNG。**从不当 HTML 渲染**。
- 变量：宽屏（内容区 ≥1100）在右边一栏，窄屏从底下弹出；DataFrame、Series、ndarray 能点开看前几行。
- 保存：停 2 秒存、最多 20 秒存一次、跑格子前存、关页面时用 keepalive 存（正文不超过 6 万字时）。存的时候版本号对不上：只有输出变了就
  直接读最新的；源码也改了就停下来让人选"把这边的另存一份"或"打开最新的（这边没存的改动会丢掉）"。
- 重启要点两下（3 秒内），删一格能撤销（8 秒），删笔记本要在弹框里再点一次。

验证（浏览器面板，`STOCKAGENT_DATA_DIR` 指向临时目录、端口 8070 另起的实例）：关着时的页面和打开；新建；报错带格子号和行号；
print 和表格；自动保存后刷新输出还在；图（含指上去的图例）；`input()`；宽屏的变量栏和 DataFrame 预览；中断（排着的格子取消并说明）；
两下重启后变量清空；Markdown；导入 .ipynb（名字取文件名、输出和编号留着）；别处改过时的提示和"另存一份"；从列表删掉；
375 宽的手机布局（工具条一行、按钮只留图标）；1024 宽浅色（含图的配色）和深色。`tests/test_web_assets.py` 核对 import 都找得到。

没验到：WebKit（Safari、Mac 版窗口、iPhone 版）里没看；pywebview 窗口里点"下载 .ipynb"会不会真的存下文件；关页面时的 keepalive 保存
只在代码里，没在浏览器里试关页面；Windows 上没看。

### 导出到 Colab、导回（9.1）

做了：后端 `colab.py`、`colab_helper.py`（`ceb0f25`；`7d1a391` 加了 `runtime.colab` 事件、没人认领的种类拒收）。页面：
`stockagent/web/js/runtime/colab.js`——笔记本「…」菜单的「导出到 Colab…」弹框（先说清带上去什么：几格代码、勾选的数据文件
（小的打进笔记本、大的另给压缩包）、辅助代码全文看得到；用到 q、像是写了密钥的先提醒；不带密钥；没在真的 Colab 上跑过），
导出以后给下载按钮和三步做法（Colab 的入口只写官方 FAQ 里有的 File → Upload notebook）；笔记本列表底下「放到 Colab 上跑的」
（等结果 / 导回了几时、导回的说明、下载、删记录要在弹框里再点一次）；「导回 Colab 的结果」选压缩包，成功了提示一句，
不收的在列表上方留一块"没有导回「文件名」+ 原因"，点「知道了」才收。菜单里回不了头的项前面加了分隔线、开弹框的项带"…"。

验证：`tests/test_runtime_colab.py`（16 个）——导出的笔记本在 `python -I -S` 的干净进程里一格一格跑（`google.colab` 和 IPython 的
`post_run_cell` 用替身，不许 import stockagent），导回后和本机直接跑的结果一样；断在中途重跑接着算；Colab 上改了代码 / 参数 / 数据、
多跑了格子、篡改结果、路径穿越、链接文件、压缩炸弹都拒收；处理函数拒收时什么也不留；没人认领的种类拒收、登记以后同一个压缩包照样交得到；
导出的东西里没有密钥（假的密钥放进环境变量和设置文件，逐字节查）。浏览器面板（8070 的临时实例）：弹框的文件勾选（487 B 打进笔记本、
2.6 MB 另给压缩包）、导出后的下载按钮（下载请求 200）、列表里的两种状态、坏压缩包的出错块、真的结果压缩包导回（用测试的替身跑出来的，
页面里用 DataTransfer 塞给文件框）、删记录的确认框；1024 宽深色、浅色，375 宽（长路径在复选框右边折行）。

没验到：**没有在真的 Colab 上跑过**（页面和导出的第一格都这么写）；真的 IPython 里 `post_run_cell` 记格子；真的文件选择框（面板里
用脚本塞的文件）；pywebview 窗口里的下载；WebKit；Windows。安装包版要导出，`kanpan.spec` 得带上 `colab_helper.py`（已告诉 leader）。

### 装包（第 6 节）

做了：`packages.py`（环境、版本表、跑 pip、停、记录、Python 版本变了重建、读 pip 的输出说清失败原因）、`service.py` 的
`drop_spare` / `stale_sessions`、`api.py` 的 `/packages` 四个接口和 `runtime_packages` 工具；页面「运行环境 → 装包」
（`#/runtime/packages`）：装的地方（写法、联网的说明、没有沙箱的提醒）→ 正在装（阶段、用时、「停下」、pip 的输出跟着滚，
往上翻看时不抢滚动；每 0.8 秒轮询只改字不换元素，「停下」不会按丢、焦点不丢）→ 结果（装上了什么、跟着装上的、自带的不用装；
要重启的笔记本和「重启」按钮；失败的说明留到点「知道了」）→ 装了的（你装的 / 跟着装的，「卸掉…」要在弹框里再点）→ 软件自带的（折起来）。

验证：`tests/test_runtime_packages.py`（12 个，替身 pip，不联网）——写法检查、读真 pip 的输出、pip 的环境里没有密钥、
第一次装（建环境的命令、`--` 在包名前、版本表、`.pth`、记录、装了的列表）、各种失败、只做一件和停下、卸载、
Python 版本变了重建并装回、安装包版、真的工作进程 import 装上的包、真的 `run_command` 逐行输出和停下、HTTP（门槛、
写法不对 409、要重启的内核列出来又在重启后消失、内核里 import 得到、不能卸自带的、没在装时停 409）。
本机真 pip（断网，`PIP_NO_INDEX` + 自己做的 wheel）：环境、`.pth`、版本表都管用，装上的包在工作进程里 import 得到、
numpy 仍然是软件自带的那份，冲突、找不到的说明清楚，卸载能卸、自带的不让卸。浏览器面板（8070 的临时实例，pip 只能从本机
一个每次请求慢 3 秒的 wheel 服务取）：第一次装（建环境的阶段、日志、装好、自带的 numpy 不用装）、冲突的出错块、
笔记本里 import 装上的包得到 42、卸掉后列出要重启的笔记本、点「重启」后消失、装到一半「停下」、轮询时「停下」和焦点不变；
1024 宽深色、浅色，375 宽（输入框和「装上」都是 44 高，没有超出屏幕）。

没验到：**没从 PyPI 真的联网装过**（测试和本机都断网，只用自己做的 wheel）；Windows 上的 venv、`taskkill`、`.pth` 编码；
安装包版只在测试里模拟了 `sys.frozen`；要编译的包（没录真的输出，测试里是照 pip 的写法手写的）；WebKit。

### 从文件装模块（第 7 节）

做了：`modules.py`（清单、路径和 ZIP 的检查、装 / 换 / 启用 / 停用 / 重新加载 / 卸载、按依赖排先后、开关联动、重启后装回、
模块的页面文件）、`api.py` 的 `/modules` 六个接口和 `runtime_modules` 工具；页面「运行环境 → 模块」（`modules.js`，
`view.js` 加了「模块」标签和 `#/runtime/m/<id>`）；示例模块 `tests/runtime_fixtures/hello_echo/`。

验证：`tests/test_runtime_modules.py`（57 个，断网）——文件夹和 ZIP 装上后接口、工具、功能、数据目录都在；页面文件的类型、
路径穿越 404、旧记号 404、不要口令、别的网页的 Origin 403；多包一层和垃圾文件；12 种坏 ZIP（绝对路径、`..`、反斜杠的 `..`、
盘符、Windows 存不了的名字、符号链接、加了密码、只差大小写、既是文件又是文件夹、不是 ZIP、CRC 对不上、没有清单），
不收时一个文件都不留；文件个数和大小的上限；文件夹里的符号链接；13 种路径写法（`clean_path`）；14 种坏清单；接口前缀、工具名、导入出错；停用 / 启用 / 重新加载（`close` 被调、改了的代码换上、
记号换了、路由不重复）；定时任务和事件处理在停用后不再被调；依赖（等着、不让停、不让卸）和循环；卸载后数据留着、
再装回来接着数；换版本要同意、数据留着；重启后按依赖装回；开关关掉再打开；门槛（没口令、别的网页、别的设备、相对路径）。
浏览器面板（8070 的临时实例）：选文件夹装（用脚本造带 `webkitRelativePath` 的文件塞给页面自己的文件框，垃圾文件被滤掉）、
打开模块页并问后端（次数跟着涨）、停用（接口 404、`closed.txt` 写了）、在模块页上直接「启用」、重新加载（记号换了）、
用 .zip 再装一次时问"换成这一份？"并换上、坏清单的出错块、卸载（代码和记录没了、数据留着，装回来接着数到 3）、
导入出错的模块（琥珀标签、橙字原因、没有「打开」）；800 宽深色、浅色，390 宽（「打开」和「…」挪到第二排）。

没验到：真的系统选文件夹对话框（面板里是脚本塞的文件）；WebKit（Safari、Mac 版窗口）里 `webkitdirectory` 和
`import()` 模块文件；安装包版（PyInstaller）里导入装上的模块（`kanpan_modules` 是运行时造的包，指向数据目录，
理应不受冻结影响，但没打包试过）；Windows（路径规则有测试，等 GitHub Actions 的 Windows 机器跑）；全局导航里的入口（见 7.1）。
iPhone 版（Swift）不跑 Python，没有运行环境，模块也就不搬。另：这一轮第一次连跑全部运行环境的测试时卡过一次（超过 10 分钟，
停掉了），之后连跑 4 次都在 25 秒内跑完，带 `faulthandler_timeout` 也没再出现，原因没找到。

### 最后的全流程走查（12-09）

在 8070 上另起的实例走了一遍（数据目录是 `mktemp -d` 新建的；装包只许从本机 8071 上放着自己做的测试包的目录装：
`PIP_NO_INDEX=1`、`PIP_FIND_LINKS=http://127.0.0.1:8071/`，没碰 PyPI）。浏览器面板（Chromium），按键是真的键盘事件：

- 打开运行环境 → 新建笔记本 → 第一格 `print` 加 DataFrame 表格，第二格 `chart()` 折线图；回车自动缩进（冒号后多 4 格，
  下一行跟着）；第三格跑 60 秒的循环，跑着时第四格排队，点「中断」：循环那格出「被中断了」和调用栈，排队那格"前面的格子被中断了，
  这一格没有跑"；「重启」点两下（第一下变成「确认重启」），变量清空，再跑接着用。
- 装包：装测试包 `kanpan_demo_a`（第一次装先建单独的环境），装好后页面列出"这些笔记本的内核是这次装以前起的"，在那里点「重启」，
  回笔记本 `import kanpan_demo_a` 得到 42。
- 模块：选文件夹装示例模块（脚本造的文件塞给页面自己的文件框，`.DS_Store` 被滤掉）→ 打开模块页、问后端（次数跟着涨）→ 停用
  （`/api/hello_echo/ping` 回 404、`close()` 写了 `closed.txt`）→ 模块页显示"没开着"和「启用」→ 卸载确认框 → 卸载（代码目录空了、
  数据目录留着）→ 再装回来，计数接着到 6。装、停用、卸载又只用键盘走了一遍（菜单用回车和方向键，确认框用 Tab）。
- 从设置页关掉运行环境（有开着的内核，按钮先变成"再点一下：停掉开着的 1 个"）→ 笔记本页显示"运行环境没有打开"和「打开运行环境」，
  直接调跑格子的接口回 403。

走查时找到并改了四处：
1. **第一次跑格子时按 Shift+Enter，接着打的字落回刚跑的那一格。** 第一次跑要先起内核，请求要一两秒，原来等请求回来才挪到下一格；
   实际打出来的是第四格的字接在了第三格后面，第三格报 IndentationError。现在先挪到下一格再发请求（发出去的代码在挪之前取好）。
2. **重新打开笔记本后，被中断过的格子显示成出错**（编号是出错的颜色），当场看是"被中断了"。现在存下来的 `KeyboardInterrupt` 也算被中断。
3. **模块列表里从菜单启用、停用、重新加载、卸载以后，或者装上以后，键盘焦点掉回页面最上面**（整块重画、按钮全换了）。
   现在放回那一行的「操作」按钮；卸载了就放到「选文件夹…」，装上的放到新那一行。
4. **设置页「现在开着的」那张表，名字比标题多缩进了 28 像素**（共用表格首列的内边距加上 `.text-btn` 的左内边距）。
   在 `runtime.css` 里对齐：名字和标题、右列和右上角的版本号各在一条线上。

看着像毛病、其实不是的：点「中断」以后页面跳回顶部——是浏览器面板的工具按引用点击时对吸顶的按钮调了
`scrollIntoView({block: "center"})`，按坐标点击时滚动位置不动（320 → 320）。点「中断」后焦点落到页面上，是因为按钮随即变灰
（Jupyter 也这样），Chromium 里接着按 Tab 从原处往下走。

截图在 `docs/progress-report-2026-12-08/runtime/`（31 张，无界面的 Edge 经调试协议截的，1440×900、1024×768、390×844，
390 宽模拟触屏和 2 倍屏，深色、浅色，打开了"减少动态效果"）：`off-*`（还没打开、关掉以后）、`notebook-*`（含 `-running`
正在跑、`-interrupted` 被中断）、`packages-*`、`modules-*`（含 `-empty`、`-disabled`、`-uninstall-confirm`）、`module-page-*`
（含 `-disabled`）、`settings-*`。

没验到的和以前一样：WebKit（Safari、Mac 版窗口）里没走；真的 Colab、真的 PyPI 没碰；Windows 没试；真的系统选文件夹对话框没点
（是脚本塞的文件）；安装包版里没跑。

### 12-09 走查以后的配合

- tx-agent 要 `runtime_notebook_run` 的 `code_for`：已经有了（b097c8e），核对了助手那边确实拿得到（见 9.4）。另加了 `_shown_code`：
  批准以后这一格又被改了就不跑（`tests/test_runtime_notebook.py` 的助手工具那条）。要 tx-agent 那边执行时传回来才起作用，已告诉它。
- 导出到 Colab 前认得出助手存在 agent.db 里的通知渠道密钥（9.1）：`_db_secrets` 只读打开数据目录里的 `*.db`，只看名叫 `secrets` 的列；
  测试一条是自己造同样的表，一条照助手自己的接口存四种渠道再从页面的接口导出（409，说明里不复述密钥）。把这段扫描关掉，三条都挂。
- 界面会话的工作区（宽屏几页同时在屏幕上）：笔记本页量宽度改成 `app.stageWidth(this.el)`，变量栏的高度改成 `var(--stage-h, 100dvh)`。
  核对了其余约定：运行环境页没有挂在 document / window 上的快捷键（只有 `beforeunload`）；`hide()` 停掉笔记本的轮询并存改动、
  停掉装包和模块页的刷新，回来时同一个笔记本原样接上（不重新取，光标和没存的改动都在）。模块作者要守的同样几条写进了 7.1。
- 齿轮上的点（界面会话 a772939，读 `/api/modules`）：模块页上的操作和开关做完调 `app.refreshBackends()`；从文件装的模块找不到 `api`
  时注册表会当成"还没做"（`present` 为假，外壳不算），现在标成 `present` 为真、带着原因（平时清单检查会先拦下，只有很少见的导入失败走到这里）。
  运行环境自己的检查没过的不进注册表，告诉了界面会话可以另读 `/api/runtime/modules`（7.1），由它定。
- 在浏览器面板里验过（8070 的临时实例、临时数据目录，装的是 `tests/runtime_fixtures/hello_echo`）：把装好的那份后端改坏、在模块页点
  「重新加载」，齿轮的读屏文字当场变成「设置（1 个模块没能启动）」（外壳多问了一次 `/api/modules`，没刷新页面），键盘焦点留在那一行的「操作」上；
  改回来再「重新加载」，当场变回「设置」。工作区里一整块（内容宽 1207）时变量栏在右边、按钮是按下的样子、最大高度跟着面板（746px，窗口是 900）；
  把运行环境拆到右边（603 宽）以后变量栏收起、按钮不再显示成按下，点它出浮层。没验到：运行环境那块没得到焦点时后台刷新变量的那一下
  （两块都窄于 1100，分不出旧写法和新写法）；WebKit 里没看。面板的控制台里有一条「An unknown error occurred when fetching the script.」，
  是外壳注册 `/sw.js` 时浏览器面板不让（`/sw.js` 本身 200），和这次的改动无关。

## 12. 给 README 的一段（草稿）

README 不归这个会话改；leader 统一写的时候可以用下面这段（说法都对过代码和这份笔记）：

> ### 运行环境：笔记本、Python、装包、模块
>
> 「运行环境」页在这台电脑上跑 Python：笔记本一格一格跑（表格、matplotlib 的图、变量都看得到，能中途停），图表的 Python 指标、
> 研究页的 Python 因子和策略也在这里跑；缺的包在「装包」里装（单独的环境，软件自带的包版本不变，点了才联网）；别人写好的功能可以
> 从文件夹或 .zip 装成模块（自己的接口、页面，有的还给助手加工具），能停用、重新加载、卸载（只删代码，数据留着）。笔记本和研究页
> 要训练的任务可以导出成 Colab 笔记本，自己在 Colab 上跑完再把结果导回来：导出的文件里不带任何密钥，导回时核对代码、参数和数据没被改过。
>
> 它**默认关着**：在「运行环境」页点「打开运行环境」才能用，关掉时开着的代码都停、装的模块也卸下。**没有沙箱**：代码以你的
> 用户身份运行，能读写你能读写的文件、能联网；模块和软件在同一个进程里，它出了大错整个软件会跟着停。只运行你信任的代码，
> 只装你信任的模块。跑代码、装包、装模块只接受这台电脑自己的请求，而且要从看盘助手自己的页面发出（核对来源，再带一个页面打开时
> 领的口令），别的网页调不动；手机或别的电脑要用，得先在这台电脑上打开「允许别的设备使用」（对方也要用登录口令登录）。
> 跑代码的进程里去掉了像密钥的环境变量，软件里存的 AI 接口、数据源、通知渠道的密钥都不传进去。
>
> 局限：安装包版不能装包（没带 pip，要装请从源码运行或放到 Colab 上跑）；iPhone 版没有运行环境；Windows 上没试过。
> **还没和真的连过**：没从 PyPI 联网装过包（只用本机做的包试过）；导出的笔记本没在真的 Colab 上跑过（只在本机模拟过）；
> 安装包里的工作进程只在 Mac 的包里跑过一段代码，没在窗口里用过，Windows 的包没打过。

**leader 12-09 傍晚改了一条测试**（这一段是 leader 加的）：`tests/test_runtime_worker.py` 的 `test_a_spare_worker_is_kept_warm_and_used` 在 GitHub 的 Windows 机器上不过——Windows 的虚拟环境里 `python.exe` 是个转发程序，我们启动的进程号（`proc.pid`，那次是 600）和真正跑代码的进程自己报的（5568）不是一个。测试改成拿工作进程在 hello 里自己报的进程号比；`process.py` 没动。页面上「正在运行」里显示的进程号在 Windows 从源码运行时是转发程序的，安装包里没有这层。
