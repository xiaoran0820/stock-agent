// 模块登记表：顶栏的模块导航、窄屏底部的标签栏、命令面板、路由，都从这里取。
// 怎么加一个模块页，完整的说明在 docs/terminal-ui-notes.md「加一个模块页」；要点：
//
// 1. 页面代码放在自己的目录（js/<目录>/），样式放 css/<模块>.css，只用 app.css 里的令牌和通用件；
// 2. 在下面的 MODULES 里加一行。字段：
//      id       路由名：#/<id>、#/<id>/<参数>。小写字母、数字、连字符
//      label    导航上的名字，2~4 个字
//      icon     ui.js 里 ICONS 的名字；没有合适的，在 ICONS 里加一个（24 网格、1.7 线宽、圆头圆角）
//      need     要后端有的功能（/api/status 的 features 里的名字）。不写 = 一直有。iPhone 版的后端没有的功能一定要写
//      backend  后端模块注册表（server/registry.py）里的 id：那个模块起不来时，入口照样显示、标一个琥珀色的点，
//               页面换成一段说明（GET /api/modules 给的原因）
//      view     页面的类（已经在这里 import 的内置页）；或者
//      load     () => import(入口文件的相对路径，比如 ./quant/view.js)：第一次打开时才加载，那个文件 export default 页面的类。
//               写成真正的 import(...)，tests/test_web_assets.py 会核对文件在不在
//      css      ["/css/<模块>.css"]：第一次打开时加进 <head>，等它载完再显示页面
//      nav      进不进顶栏的模块导航，默认 true。放不下时后面的几项收进「更多」
//      tab      进不进窄屏底部的标签栏，默认 false（标签栏最多 5 个模块 + 助手，内置的几页占着）
//      keywords 命令面板里搜这个模块时还认哪些词（拼音首字母、英文名），空格隔开
//      actions  (app) => [{ label, hint, icon, keywords, run }]：命令面板「操作」组里加的项；每次打开面板时调用，
//               返回空数组就不加。run() 里能用 app 上的方法（见 main.js 的 app 对象）
// 3. 页面类的接口，和内置页一样：
//      constructor(app)   只搭骨架，不取数
//      el                 根节点 <section class="view view-<id>">
//      show(arg, fresh)   每次路由到这一页时调用：arg 是 #/<id>/ 后面那段（解码过，没有就是 null），fresh = 刚从别的页切过来
//      hide()             可选：切走时调用（停掉定时刷新、收起浮层）
//      context()          可选：返回 { label, text } 或 null。助手输入框上方显示 label，发消息时带上 text。
//                         内容变了（换了股票、分析完了）就调 app.contextChanged()
//      retheme()          可选：换了深浅色或涨跌颜色（图表要重画）
//
// 外壳自己的页（设置、新功能、窄屏的助手）不在这里。

import { BacktestView } from "./views/backtest.js";
import { MarketView } from "./views/market.js";
import { NewsView } from "./views/news.js";
import { ScreenView } from "./views/screen.js";

export const MODULES = [
  { id: "market", label: "行情", icon: "market", view: MarketView, tab: true, keywords: "hq market 自选 指数" },
  // 看板（终端版方案 8.7，后端是 server/market）：总览、事件、多个自选表、公式选股、数据源。iPhone 版的后端没有，所以要 "market" 这个功能
  { id: "board", label: "看板", icon: "board", need: "market", backend: "market", load: () => import("./market2/view.js"), css: ["/css/market2.css"],
    keywords: "kb board 看板 总览 热力图 涨跌分布 涨跌榜 全球 外盘 加密货币 crypto 事件 日历 财报 解禁 自选表 分组 公式 选股 数据源 订单流 录制" },
  { id: "screen", label: "选股", icon: "screen", need: "screen", view: ScreenView, tab: true, keywords: "xg screen 选股记录" },
  { id: "backtest", label: "回测", icon: "backtest", view: BacktestView, tab: true, keywords: "hc backtest 策略 强化学习 对比 寻优" },
  // 盘面（docs/qpan-plan.md 3.2，后端 server/pulse，iPhone 版没有）：涨停梯队、龙虎榜、资金流向；不进窄屏标签栏
  { id: "pulse", label: "盘面", icon: "pulse", need: "pulse", backend: "pulse", load: () => import("./pulse/view.js"), css: ["/css/pulse.css"],
    keywords: "pm pulse 盘面 涨停 连板 梯队 炸板 跌停 龙虎榜 席位 资金流向 主力 板块资金" },
  // 复盘和体检（docs/qpan-plan.md 3.3，后端 server/review，iPhone 版没有）：每日复盘、个股体检（#/review/<代码>）；不进窄屏标签栏
  { id: "review", label: "复盘", icon: "review", need: "review", backend: "review", load: () => import("./review/view.js"), css: ["/css/review.css"],
    keywords: "fp review 复盘 每日复盘 体检 核对清单 多空对照", actions: reviewActions },
  // 价格行为（终端版方案 4.4）：后端是 server/pa，iPhone 版没有。不进窄屏标签栏（标签栏最多 5 个模块 + 助手）：
  // 窄屏从顶上的「更多」、命令面板、行情详情的按钮进来
  { id: "pa", label: "价格行为", icon: "pa", need: "pa", backend: "pa", load: () => import("./pa/view.js"), css: ["/css/pa.css"],
    keywords: "jgxw pa price action 价格行为 计划 证据 预测 关键位 交易倾向", actions: paActions },
  // 图表工作台（tx-chart，后端 server/chart，iPhone 版没有）：多图、画线、指标、警报、回放、订单流；不进窄屏标签栏
  { id: "chart", label: "图表", icon: "chart", need: "chart", backend: "chart", load: () => import("./chart/view.js"), css: ["/css/chart.css"], keywords: "tb chart 图表 画线 指标 公式 警报 提醒 回放 多图 对比 足迹图 订单流 盘口" },
  // 研究（量化研究模块，后端 server/research 是 tx-quant 的，页面 js/quant/ 归后端会话）：数据仓、因子、模型、资产配置、策略回测、
  // 扫描与验证、留出期、成果库、运行记录、Colab。iPhone 版的后端没有；不进窄屏标签栏
  { id: "quant", label: "研究", icon: "quant", need: "research", backend: "research", load: () => import("./quant/view.js"), css: ["/css/quant.css"],
    keywords: "yj lh quant research 研究 量化 数据仓 股票池 因子 IC 分层 模型 资产配置 组合回测 参数扫描 热力图 滚动验证 稳健性 留出期 成果库 运行记录 colab" },
  { id: "news", label: "快讯", icon: "news", view: NewsView, tab: true, keywords: "kx news 新闻 7x24" },
  { id: "runtime", label: "运行环境", icon: "panel", need: "runtime", backend: "runtime", load: () => import("./runtime/view.js"), css: ["/css/runtime.css"], keywords: "yxhj bjb python notebook jupyter ipynb 笔记本 代码 colab" },
  // 助手的设置（tx-agent，后端是 server/agent）：默认权限档、Bot、定时任务、通知、个性化和记忆、知识库、技能、联网搜索、用量。
  // 不进导航：从设置页、命令面板、对话输入框下面的权限菜单进来；样式 agent.css 在 index.html 里一开始就载入了（助手面板也用）
  { id: "agent", label: "助手设置", icon: "chat", need: "agent", backend: "agent", load: () => import("./agent/view.js"), nav: false, keywords: "zssz zhushou agent bot 群组 定时任务 通知 渠道 telegram 飞书 discord pushplus 记忆 个性化 知识库 技能 skill 联网搜索 exa tavily 用量 预算 价格 权限" },
  // 工具和调用记录（终端版方案 5.8 给人看的那一页；后端 server/agent_api，前后端都归后端会话）：调用记录、工具目录、外部 AI 接入（MCP）。
  // 不进导航（和助手设置一样，是查、设的页）：从命令面板、设置页「外部 AI」那一组（每栏一行，界面会话 ff59418）进来。iPhone 版的后端没有 "tools"
  { id: "tools", label: "工具和调用记录", icon: "history", need: "tools", backend: "agent_api", load: () => import("./agentapi/view.js"), css: ["/css/agentapi.css"], nav: false,
    keywords: "gj dyjl tools calls mcp 工具 工具目录 调用记录 外部 ai claude code 接入 副作用 标签 批准" },
];

/** 复盘在命令面板里的操作：随时可以「最近一个交易日的复盘」；行情页正在看一只股票（指数也行）时「体检：<名字>」。 */
function reviewActions(app) {
  const out = [{ label: "最近一个交易日的复盘", icon: "review", keywords: "fp review 每日复盘 今天", run: () => app.go("#/review") }];
  const market = app.view("market");
  const q = market && market.symbol && market.quote;
  if (q) {
    out.push({ label: `体检：${q.name}`, hint: q.symbol, icon: "review", keywords: `tj review 体检 ${q.symbol} ${q.name}`,
      run: () => app.go(`#/review/${encodeURIComponent(q.symbol)}`) });
  }
  return out;
}

/** 价格行为在命令面板里的操作：行情页正在看一只股票时「价格行为分析：<名字>」；价格行为页有结果时「带去问助手」。 */
function paActions(app) {
  const out = [];
  const market = app.view("market");
  const q = market && market.symbol && market.quote;
  if (q && q.kind !== "index") {
    out.push({ label: `价格行为分析：${q.name}`, hint: q.symbol, icon: "pa", keywords: `jgxw pa ${q.symbol} ${q.name}`,
      run: () => app.go(`#/pa/${encodeURIComponent(q.symbol)}`) });
  }
  const pa = app.view("pa");
  if (pa && pa.result && pa.tab === "analyze") {
    out.push({ label: "把这次价格行为分析带去问助手", hint: pa.result.name, icon: "chat", keywords: "wzs ask 助手 价格行为",
      run: () => pa.askAssistant() });
  }
  return out;
}

// ---------------------------------------------------------------- 状态 ----
/** 一个模块现在的状态：
 *   "on"      能用（不需要后端功能，或者 /api/status 的 features 里有）
 *   "broken"  后端那个模块装了但没起来（/api/modules 里 present 且 ok 为 false）：入口照样显示，标出来
 *   "off"     后端没有这个功能（还没做、iPhone 版的后端没有）：不显示 */
export function moduleState(m, features, backends) {
  if (!m.need || features.has(m.need)) return "on";
  const b = m.backend && backends ? backends.get(m.backend) : null;
  if (b && b.present && !b.ok) return "broken";
  return "off";
}

/** 读后端模块注册表（GET /api/modules）。iPhone 版的后端、旧版没有这个接口：返回 null，当作没有信息。 */
export async function loadBackends(fetchJson) {
  try {
    const data = await fetchJson();
    return new Map((data.modules || []).map((m) => [m.id, m]));
  } catch (e) {
    return null;
  }
}

// ------------------------------------------------------------ 按需加载 ----
const loadedCss = new Map();      // href -> Promise

/** 把模块的样式加进 <head>，等它载完（最多等 3 秒，载不到也接着显示，免得整页卡住）。 */
export function loadCss(href) {
  if (!loadedCss.has(href)) {
    loadedCss.set(href, new Promise((resolve) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = href;
      const done = () => resolve();
      link.addEventListener("load", done, { once: true });
      link.addEventListener("error", done, { once: true });
      setTimeout(done, 3000);
      document.head.append(link);
    }));
  }
  return loadedCss.get(href);
}

/** 造出模块的页面对象：内置的直接 new；按需加载的先 import 脚本、加载样式。 */
export async function createView(m, app) {
  const css = Promise.all((m.css || []).map(loadCss));
  let View = m.view;
  if (!View) {
    const mod = await m.load();
    View = mod.default;
  }
  await css;
  return new View(app);
}
