# 终端版界面：记录（界面会话，2026-12-08 起）

方案在 `docs/terminal-plan.md` 第 4 节和第 8 节。这份是界面会话的记录：前端模块的约定（第 1 节，别的会话照着写页面）、
从 TalyxTerminal 取了什么、每个数怎么来的、做了什么决定、验了什么没验什么。

## 1. 加一个模块页（给 tx-market、tx-chart、tx-quant、tx-agent）

登记表在 `stockagent/web/js/registry.js`，外壳在 `stockagent/web/js/main.js`。**只在自己的目录里写，在 `registry.js` 的 `MODULES` 里加一行。**

### 1.1 登记一页

```js
// registry.js 的 MODULES 里加一行（顺序就是顶栏导航上的顺序）
{ id: "quant", label: "量化", icon: "backtest", need: "research", backend: "research",
  load: () => import("./quant/view.js"), css: ["/css/quant.css"], keywords: "lh quant 因子 模型" },
```

| 字段 | 说明 |
|---|---|
| `id` | 路由名：`#/<id>`、`#/<id>/<参数>`。小写字母、数字、连字符 |
| `label` | 导航上的名字，2~4 个字 |
| `icon` | `ui.js` 里 `ICONS` 的名字。没有合适的就在 `ICONS` 里加一个：24 网格、线宽 1.7、圆头圆角，一条 path |
| `need` | 要后端有的功能（`/api/status` 的 `features`）。没有就不显示。**iPhone 版的后端没有你的功能，一定要写** |
| `backend` | 后端模块注册表（`server/registry.py`）里的 id。那个模块装了但没起来时（`/api/modules` 里 `present` 且 `ok` 为 false），入口照样显示、名字后面一个琥珀色的点，页面换成一段说明和原因 |
| `load` | `() => import(...)`：第一次打开时才加载。入口文件 `export default` 页面的类。`tests/test_web_assets.py` 会核对这个文件在不在 |
| `css` | 第一次打开时加进 `<head>`，等它载完（最多 3 秒）再显示页面 |
| `nav` | 进不进顶栏的模块导航，默认进。放不下时从后往前收进「更多」 |
| `tab` | 进不进窄屏底部的标签栏，默认不进（最多 5 个模块 + 助手，内置的几页占着）。窄屏上能从顶栏的搜索（命令面板）进 |
| `keywords` | 命令面板里还认哪些词（拼音首字母、英文），空格隔开 |
| `actions` | `(app) => [{ label, hint, icon, keywords, run }]`：命令面板「操作」组里加的项，每次打开面板时调用，不该出现时返回 `[]` |

### 1.2 页面的类

```js
// js/quant/view.js
import { h, pageHead, emptyState } from "../ui.js";

export default class QuantView {
  constructor(app) {                 // 只搭骨架，不取数
    this.app = app;
    this.head = pageHead({ title: "量化", status: "…一句话的状态…", actions: [/* 主操作 */] });
    this.body = h("div", {});
    this.el = h("section", { class: "view view-quant" }, this.head.bar, this.head.intro, this.body);
  }
  show(arg, fresh) { /* 每次路由到这一页：arg 是 #/quant/ 后面那段（解码过，没有是 null），fresh = 刚从别的页切过来 */ }
  hide() { /* 可选：切走时停掉定时刷新、收起浮层 */ }
  context() { return null; /* 可选：{ label, text }，见 1.4 */ }
  retheme() { /* 可选：换了深浅色或涨跌颜色时重画图表 */ }
}
```

- 根节点 `<section class="view view-<id>">`，外壳给它统一的内边距；面板头用 `pageHead`（标题 + 一句状态 + 右侧工具和主操作）。
- 模块内部再分几页的（比如"因子 / 模型 / 成果库"），在面板头下面放一行标签页：`<div class="tabs" role="tablist">`，
  里面 `<button role="tab" aria-selected>`；当前项是橙色下划线（照 `market.js` 的写法，用 `slideMark` 让下划线滑过去）。
  页内的位置写进路由参数（`#/quant/factor`），这样能直接链接、刷新后还在。
- 换页由外壳管：不要自己改 `location.hash` 以外的导航状态，不要碰 `.stage` 的滚动以外的东西。
- 取数用 `api.js` 导出的 `request(method, path, body)`：写操作自动带后端要的防跨站请求头（`X-Requested-With`，不带会被拒），失败抛 `ApiError`（`message` 是给人看的中文，`status` 是状态码），401 时外壳自己去登录页。可以在自己目录里写一个 `api.js` 包一层。

### 1.3 令牌和通用件

- 颜色、字号、尺寸、圆角、动效**只用 `app.css` 开头的变量**，不写新的颜色值。常用的：底色 `--bg / --panel / --card / --raised`；
  细线 `--line / --line-2 / --line-3`；文字 `--text / --text-2`（正文和要读的只用这两级）、`--text-3`（表头、非必要提示）、`--text-4`（占位）；
  橙 `--ember` 系（主操作、选中、要处理的事、焦点，别拿来装饰）；琥珀 `--watch`（留意）；涨跌 `--up / --down`（当文字用 `--up-text / --down-text`）；
  数据色 `--series-1~8`；图表 `--chart-grid / --chart-crosshair / --chart-reference / --chart-order-1~4`；
  字号 `--fs-xs / --fs-sm / --fs / --fs-lg / --fs-num / --fs-title`；控件 `--control`（28）、行 `--row`（30）、表头 `--head-row`（28）、内边距 `--pad`（14）；
  圆角 `--r-xs`（4）`--r-sm`（6）`--r`（10）`--r-lg`（14）`--r-pill`；动效 `--ease`、`--fast`（120ms）、`--thumb`（180ms）、`--slow`（280ms）。
- 现成的样式类：`.panel`（面板）、`.btn` / `.btn-primary`（一页最多一个）/ `.btn-quiet` / `.btn-small`、`.icon-btn`、`.input` / `.select`、
  `.seg`（分段选择，用 `ui.js` 的 `segmented()`）、`.chips` / `.chip`、`.tabs`、`table.data`（紧凑的等宽数字表，选中行 `aria-selected="true"`）、
  `.metrics` / `.metric`（关键数字的指标带）、`.error-box`（出错，要处理）、`.notice-box`（留意）、`.tag`、`.pct.up/.down`、`.num`（等宽数字）。
- `ui.js` 的通用件：`pageHead`、`emptyState`、`footnotes`（局限、口径做成脚注）、`term`（名词解释，文字放 `glossary.js`）、
  `toc`、`segmented`、`openSheet`（对话框）、`openMenu`（下拉菜单）、`toast`、`copyText`、`loading` / `skeleton` / `errorBox`、
  `swap`（就地重画长结果，WebKit 不跳）、动效 `enter / fadeIn / leave / collapse / slideMark`（里面已经判断了"减少动态效果"，别直接 `el.animate`）。
- 图表用 `charts.js`（`tokens(container)` 取颜色，`klineChart` 等）。换主题时颜色要重取，实现 `retheme()`。
- 布局按内容区宽度：`@container stage (min-width: …)`，JS 里用 `app.stageWidth()`。窄屏网格的列写 `minmax(0, 1fr)`。
  悬停样式包在 `@media (hover: hover)` 里；触屏（`pointer: coarse`）上点按区不小于 44、输入框字号不小于 16px。
- 文字：说法守方案第 3 节（不出现"推荐 / 建议买入 / 目标价 / 必涨"）；给人看的策略、字段、局限的文字放后端，页面取接口的。

### 1.4 带着上下文打开右侧助手

- 页面实现 `context()`，返回 `{ label, text }`：`label` 是输入框上方小签里的几个字（"贵州茅台 600519 · 日 K"），
  `text` 是发消息时带上的那一段（`label` 开头，后面用「；」接细节：截至哪天、结论、记录 id……，最多 600 字）。
  内容变了（换了股票、算完了）调 `app.contextChanged()`。
- 要带一句话去问：`app.ask("……")`。宽屏打开右侧面板、窄屏去助手页，话放进输入框由用户确认发送，小签显示当前的上下文（可以点 × 去掉）。
- 只开关面板：`app.openAssist({ focus })`、`app.closeAssist()`、`app.toggleAssist()`。
- 发出去的消息是"问题 + 空一行 +「（当前页面：<text>）」"（后端的消息接口只有一段文字；放在末尾是因为对话标题取第一条消息的前 24 个字）。
  对话里显示时会拆开：气泡上面一个小签。

### 1.5 往命令面板里加操作

`actions: (app) => [...]`，每项 `{ label, hint, icon, keywords, run }`。`run()` 在面板关了以后执行。比如图表模块：
`{ label: "给当前股票加一条警报", icon: "plus", keywords: "jb alert", run: () => app.go("#/chart/alert") }`。
不相干的时候返回空数组（比如没有打开股票）。

### 1.6 模块起不来时

- 后端那个模块没起来（`/api/modules` 里 `present` 且 `ok` 为 false）：导航入口照样显示，名字后面一个琥珀色的点；
  点进去是一段说明 + 原因（`error` 字段），别的模块不受影响。只有登记了 `backend` 的模块会去问 `/api/modules`。
- 前端脚本载不进来（`load()` 报错）：页面换成出错提示和"重试"。
- 后端没有这个功能（`need` 不在 `features` 里，比如 iPhone 版）：入口不显示，`#/<id>` 回到行情页。

### 1.7 自己验

起自己端口的实例（方案 8.5），浏览器打开 `#/<id>`；`./run.sh test` 里 `tests/test_web_assets.py` 会核对 `index.html` 和所有 `import` 的文件在不在。
深浅两套、窄屏（390）、"减少动态效果"都看一眼。

## 2. 从 TalyxTerminal 取了什么

仓库 `TalyxTerminal/TalyxTerminal`，Apache-2.0。用 `gh api repos/TalyxTerminal/TalyxTerminal/contents/<路径> -H "Accept: application/vnd.github.raw"` 读，
没有克隆、没有下载压缩包。**只取了数值和做法，没有搬代码**，标志、图标、字体文件都没用。

读过的文件：

| 文件 | 取了什么 |
|---|---|
| `docs/design/tokens.css` | 深浅两套的全部颜色（底色四层、细线三档、文字四级、橙和琥珀的各档透明度、控件的底、涨跌、数据色、图表色、玻璃）；字号、尺寸、间距、圆角、动效时间和缓动；触屏用的 comfortable 密度 |
| `sdk/ui/src/ui/styles.ts` | 组件的样子：按钮（胶囊、28 高、橙色玻璃的主按钮）、图标按钮、输入框、分段选择、标签页（36 高、1.5px 橙色下划线收进 10）、表格（表头 11px/28 高、行 30 高、选中行左边 2px 橙线）、面板、提示（橙 / 琥珀 / 中性三种）、对话框和抽屉（圆角 14）、菜单（232 宽、项 30 高）、提示条、玻璃、指标带 |
| `web/src/shell/ShellTopBar.css` | 顶栏：几乎透明的薄纱（页面底色 55% → 20%，浅色 36% → 10%）+ 模糊；胶囊的玻璃轨道、亮边（遮罩只留 1px）、内高光、投影；当前项的"镜片" |
| `web/src/shell/ExperienceDockview.css` | 面板之间 1px 的分隔线，拖动手柄只在悬停时亮（左右各扩 4px 的命中区） |
| `web/src/shell/WorkspaceShell.css` | 菜单行的高度和间距 |
| `.github/assets/screenshot-*.png` | 看了整体的样子：顶栏、图表 + 右侧 Agent 面板、表格密度 |

## 3. 每个数怎么来的

（第一步的令牌和外壳；第二、三步的补在后面）

### 3.1 照抄的

`app.css` 开头的变量，名字去掉了它的 `--tx-` 前缀，值照抄：底色 `#050506 / #0B0B0D / #111114 / #17171B`，细线白色 6.5% / 11% / 17%，
文字 `#F4F3F0 / #A8A6A1 / #6E6C68 / #45443F`，橙 `#F36B21`（文字用 `#F8A97E`），琥珀 `#D6A13F`，涨 / 跌 `#20C08A / #F04760`，
数据色 `#83B1F7 #67C8DE #E2A35A #C59BEF #E3D477`，玻璃（模糊 24px、饱和 150%、底 `rgba(16,16,19,.62)`）；浅色是它的"暖纸石"那一套。
字号 10.5 / 11 / 12 / 13 / 15 / 18 / 19 / 30，控件 28、按钮 28 / 24、行 30、表头 28、内边距 14、顶栏 48、标签行 36、面板头 38、抽屉 392；
圆角 4 / 6 / 10 / 14 / 胶囊；缓动 `cubic-bezier(.22, 1, .36, 1)`，120ms / 280ms，滑块 180ms。

### 3.2 改了的，和为什么

- **涨跌默认红涨绿跌**（它默认绿涨红跌）：用户 2026-12-07 定的。根元素 `data-up-color`，设置里能换。
- **浅色主题里当文字用的绿、红、琥珀调深一档**：它的浅色绿 `#0E9A6A` 在底色 `#F3F1ED` 上只有 3.42:1，红 4.46:1，琥珀 4.12:1，不到 WCAG AA 的 4.5:1。
  同一色相把 RGB 各乘 0.8 / 0.9 / 0.85：绿 `#0B7B55`（4.68）、红 `#C32B44`（4.96）、琥珀 `#8D5E07`（4.98）。只在当文字用时换（`--up-text` 等），
  K 线、色块仍用原色。橙色字用它自己的 `--ember-text`（浅色 `#B84208`，5.23）。
- **分段选择、标签页里没选中的字用第二级**（它用第三级 `#6E6C68`，在面板上 3.75:1）：那是要读的选项。
- **模块导航的项高 28**（它工作区胶囊里的项是 22）：全局导航，点得最多，取它的控件高。触屏 36。
- **坐标轴的字用第二级**：理由同上，轴上的价格是要读的。
- **不放字体文件**：CSP 只许本站资源、电脑版和 iPhone 版要离线能用。它的字体栈去掉 Inter / JetBrains Mono，留系统字体那段，中文落到苹方 / 微软雅黑。
- **中文长段落的行高 1.7**（`--lead-prose`）：它的 1.45 / 1.55 是给西文的，中文对话、说明放宽一点。
- **离场的缓动**：它只定义了进场的曲线；离场（浮层收起、提示条走掉）用加速离开的 `cubic-bezier(.4, 0, 1, 1)`，时间取 120~200ms。
- **触屏**：取它的 comfortable 档（正文 14、控件 34、行 40、内边距 18），可点的地方再放到 44（Apple 人机界面指南的最小点按区），输入框 16px。

### 3.3 对比度（WCAG 2.x 的相对亮度公式算的）

| 颜色 | 深色（在面板 `#0B0B0D` 上） | 浅色（在面板 `#FBF9F6` 上） |
|---|---|---|
| 第二级文字 | 8.09 | 7.26 |
| 第三级文字 | 3.75（只给表头、非必要提示） | 4.57 |
| 橙色字 | 10.27（`#F8A97E`） | 5.23（`#B84208`） |
| 红 | 5.41 | 4.46 → 文字用 `#C32B44` 4.96 |
| 绿 | 8.40 | 3.42 → 文字用 `#0B7B55` 4.68 |

### 3.4 外壳的几个数

- **助手怎么放**：窗口宽 ≥ 1100 右侧常驻；900~1099 抽屉；< 900 单独一页（底部标签栏）。方案写的是"窄于 1100 时变抽屉"，这里按窗口宽度算。
  1100 时内容区还剩 707（助手 392），行情页是单栏（双栏要 860），嫌挤可以收起助手，收起记在本机。
- **助手宽度**：默认 392（它的 `--tx-sheet-w`），可拖到 320~720，内容区至少留 600；方向键 16 一步（4 的倍数），双击回到 392。
- **抽屉**：离顶栏 8、离右下 8、圆角 14（它的 `.tx-sheet`）；遮罩不盖顶栏，开关和导航照样能点。
- **900 这个断点**：沿用旧版（左侧栏 ⇄ 底部导航也是 900）；它也是顶栏放得下标志 + 5 个模块 + 搜索框 + 助手 + 齿轮的宽度（约 860）。
- **底部标签栏 6 项**（5 个模块 + 助手）：360 宽的手机上每项 60，仍大于 44 的最小点按区。当前项顶边一条 2px 的橙线（它的标签页用底边的橙线标当前项，
  标签栏在屏幕底部，线放在靠内容的那一边）。
- **命令面板**：宽 680（它的搜索对话框）、离顶 12%、行 32 高、圆角 6。股票搜索防抖 140ms（比行情页搜索框的 220ms 短一点：面板里只有这一件事）。
- **模块导航放不下时**：搜索框被挤得窄于 180（它的字加图标和快捷键约 160）就从后往前收进「更多」。

## 4. 记录

- 2026-12-08 第一步（令牌和外壳）：见第 1~3 节。
