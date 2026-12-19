// 入口：登录检查、外壳、页面切换、命令面板。
// 外壳照 TalyxTerminal 的工作台（Apache-2.0；取了哪些值见 app.css 开头和 docs/terminal-ui-notes.md）：
//   顶栏 48：标志、工作区的标签（玻璃胶囊）、搜索 / 命令入口（Ctrl/⌘+K）、助手开关、设置
//   下面：左边是内容区，右边是助手面板。助手怎么放，看窗口宽度（shell 的 data-assist-mode）：
//     ≥ 1100     dock    右侧常驻、和内容并排；宽度可拖（320~720，内容区至少留 600），开关和宽度记在本机
//     900~1099   drawer  从右边盖在内容上的抽屉，点外面或按 Esc 收起；每次打开页面时是收着的
//     < 900      page    手机和窄窗口：顶栏只留标志、搜索、设置，底部是标签栏，助手是单独一页（#/chat）
// 内容区（方案 8.5）：900 及以上是工作区——几组面板拼在一起，标签能拖来拖去（workspace/dock.js）；几套布局存成工作区
//   （workspace/workspaces.js），顶栏上一个工作区一个标签（workspace/bar.js）。窄屏、或者工作区读不出来时，一次显示一页，
//   顶栏是模块导航。设置、新功能这几页是外壳自己的，宽屏时盖在面板上面显示（面板先收起来，回来时重新放上）。
// 页面从 registry.js 的模块登记表来。

import { api } from "./api.js";
import { sweepCharts } from "./cards.js";
import { Guide } from "./guide.js";
import { Palette } from "./palette.js";
import { createView, loadBackends, MODULES, moduleState } from "./registry.js";
import { brandMark, enter, errorBox, fill, h, hasIcon, icon, loading, openMenu, readPref, reducedMotion, slideMark, toast, writePref } from "./ui.js";
import { EDITION } from "./whatsnew.js";
import { ChatView } from "./views/chat.js";
import { SettingsView } from "./views/settings.js";
import { WhatsNewView } from "./views/whatsnew.js";
import { WorkspaceBar } from "./workspace/bar.js";
import { Dock } from "./workspace/dock.js";
import * as Lay from "./workspace/layout.js";
import { effective, globalValue, overrides, publishLook, SCOPED } from "./workspace/settings.js";
import { LocalStore, ServerStore, WorkspaceSession } from "./workspace/workspaces.js";

const root = document.getElementById("app");
const SEEN_KEY = "sa-whatsnew";            // 看过的那一期新功能
const ASSIST_KEY = "sa-assist";            // 宽屏时助手面板开着还是收着："open" / "closed"
const ASSIST_W_KEY = "sa-assist-w";        // 助手面板的宽度
const ASSIST_W = { def: 392, min: 320, max: 720, keep: 600, step: 16 };   // 默认 392 = Talyx 的 --tx-sheet-w；内容区至少留 600
const dockQuery = window.matchMedia("(min-width: 1100px)");
const pageQuery = window.matchMedia("(max-width: 899px)");
const SYSTEM_PAGES = new Set(["settings", "whatsnew", "chat"]);
const MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

const app = {
  status: null,
  features: new Set(),        // /api/status 的 features：后端已经有的功能，没有就当空
  backends: null,             // /api/modules：后端各模块起没起来（iPhone 版、旧版没有这个接口时是 null）
  guide: null,
  go(hash) { location.hash = hash; },
  has(feature) { return app.features.has(feature); },
  /** 新功能页看过了：齿轮上的小点消失。存不了（隐私模式）时这次打开期间也不再显示。 */
  seeWhatsNew() {
    seenNow = true;
    writePref(SEEN_KEY, EDITION.id);
    markWhatsNew();
  },
  /** 去行情页，把例子填进搜索框并展开结果（"从这里开始"的第一步）。 */
  findStock(text) {
    location.hash = "#/market";
    views.market.focusSearch(text);
  },
  /** 内容区的宽度，和样式表里容器断点（@container stage）量的是同一个东西：不含左右内边距（刘海屏横屏时的安全区）。
   *  宽屏几个面板并排时，每个面板是一块自己的内容区：传页面的根节点（this.el）量它所在的那一块；不传时量正在调
   *  show() 的那一页所在的那一块，再不然量得到焦点的那一块。 */
  stageWidth(el) {
    const s = stageFor(el);
    if (!s) return window.innerWidth;
    const cs = getComputedStyle(s);
    return s.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  },
  /** 这一页现在是不是"在用的那一个"：宽屏几个面板同时在屏幕上时，只有得到焦点的那一组算；一次显示一页时总是。
   *  不在输入框里按的全局快捷键（Delete、方向键、空格）先问这个，免得同时动了旁边的面板。 */
  isFocused(el) {
    if (!docked() || !el || !el.closest) return true;
    const g = el.closest(".dock-group");
    return !g || g.dataset.gid === dock.focusedGroup();
  },
  /** 这台设备上的工作区（workspace/workspaces.js）；一次显示一页、读不出来时是 null。 */
  workspace() { return session; },
  /** AI 接口在设置页里接上或断开了：更新状态，并让助手跟着变（不用刷新页面）。别的页要跟着变的（价格行为页的 AI 模式）
   *  听 document 上的 agentchange。 */
  setAgent(agent) {
    app.status.agent = agent;
    if (views) views.chat.onAgentChange();
    document.dispatchEvent(new CustomEvent("agentchange", { detail: agent }));
  },
  /** 带一句话去问助手：放进输入框，由用户确认发送。宽屏打开右侧面板，窄屏去助手页。
   *  这时内容区里的页面的 context() 会作为上下文带上（输入框上方看得到，可以去掉）。 */
  ask(text) {
    views.chat.setContext(app.pageContext());
    views.chat.ask(text);
    if (mode === "page") location.hash = "#/chat";
    else app.openAssist({ focus: true });
  },
  // ---- 助手面板 ----
  assistOpen() { return mode === "page" ? currentName === "chat" : assistOpen; },
  openAssist({ focus = false } = {}) {
    if (mode === "page") { location.hash = "#/chat"; return; }
    setAssist(true, focus);
  },
  closeAssist() {
    if (mode === "page") { if (currentName === "chat") location.hash = `#/${lastContent}`; return; }
    setAssist(false, false);
  },
  toggleAssist() { if (app.assistOpen()) app.closeAssist(); else app.openAssist({ focus: true }); },
  /** 内容区里那一页的上下文（registry.js 里说的 context()）；宽屏几个面板时取得到焦点的那一个；
   *  窄屏在助手页时，取进助手页之前的那一页。 */
  pageContext() {
    const v = contentView();
    try { return v && v.context ? v.context() : null; } catch (e) { return null; }
  },
  /** 页面的上下文变了（换了股票、分析完了）：助手输入框上方跟着换。 */
  contextChanged() { if (views) views.chat.setContext(app.pageContext()); },
  openPalette(text = "") { if (palette) palette.open(text); },
  // ---- 各页之间互相带过去 ----
  backtestSymbol(symbol, name, strategy) {
    views.backtest.prefill(symbol, `${name} ${symbol}`, strategy);
    location.hash = "#/backtest";
  },
  /** 去回测页，策略选好（新功能页的「去回测」）：回测页已经填了股票就留着，没填就用 example。 */
  backtestStrategy(strategy, example) {
    const bt = views.backtest;
    if (bt.symbol) bt.prefill(bt.symbol, bt.symbolName, strategy);
    else bt.prefill(example.symbol, `${example.name} ${example.symbol}`, strategy);
    location.hash = "#/backtest";
  },
  /** 去选股页，股票池和策略选好（"从这里开始"）。 */
  screenWith(universe, preset) {
    if (views.screen) views.screen.prefill(universe, preset);
    location.hash = "#/screen";
  },
  /** 去选股页：custom 切到"自己搭条件"，runs 滚到选股记录（新功能页的"去试试"）。 */
  openScreen({ custom = false, runs = false } = {}) {
    if (views.screen) views.screen.prepare({ custom, runs });
    location.hash = "#/screen";
  },
  /** 去行情页，自选列表切到「信号」。 */
  openWatchSignals() {
    views.market.showWatchSignals();
    location.hash = "#/market";
  },
  /** 去看一只股票的策略信号：自选里的第一只股票（不算指数），自选里没有就用 fallback（"从这里开始"）。 */
  openSignals(fallback) {
    const first = views.market.watch.find((w) => w.kind !== "index");
    location.hash = `#/market/${encodeURIComponent(first ? first.symbol : fallback)}/signals`;
  },
  /** 已经造出来的页面对象（按需加载的模块，没打开过就是 undefined）。 */
  view(id) { return views ? views[id] : undefined; },
};

let views = null;               // id -> 页面对象（内置页一开始就造好；按需加载的模块第一次打开时才有）
let modules = [];               // 这次显示的模块：[{ ...登记的那一行, state }]
let shell = null;
let stage = null;               // 一次显示一页时的内容区；宽屏时设置、新功能这几页也显示在这里（盖在面板上面）
let dockEl = null;              // 宽屏时的面板区
let dock = null;                // workspace/dock.js 的 Dock
let session = null;             // workspace/workspaces.js 的 WorkspaceSession；读不出来时是 null，一次显示一页
let wsBar = null;               // workspace/bar.js 的 WorkspaceBar
let wsnav = null;               // 顶栏上放工作区标签的胶囊
let assist = null;
let modnav = null;
let placeLens = () => {};
let tabbar = null;
let palette = null;
let current = null;              // 一次显示一页时（和宽屏时盖在面板上的设置页这些）显示着的页面
let currentName = "";            // 导航上标着的那一页（按需加载的模块还在载入时也算它）；宽屏时是得到焦点的面板
let shownName = "";              // 内容区里真正显示着的那一页（决定换页的过渡、行情页的 fresh）
let lastContent = "market";     // 最近一次在内容区的页（窄屏进了助手页时，上下文从它取）
let routeSeq = 0;
let seenNow = false;
let mode = "dock";
let assistOpen = false;
let updateScrollState = () => {};
let showing = null;              // 正在调 show() 的页面（stageWidth 不带参数时量它所在的那一块）
const justMounted = new Set();   // 面板区这一次画的时候刚放上的面板（它们的 show 已经调过了）
const loadingViews = new Map();  // 正在载入的模块页面：id -> Promise

/** 内容区现在是不是面板（工作区）。 */
function docked() { return Boolean(session) && mode !== "page"; }

/** 根元素上标出新功能看过没有，样式表据此在齿轮上显示小点。 */
function markWhatsNew() {
  const seen = seenNow || readPref(SEEN_KEY) === EDITION.id;
  document.documentElement.dataset.whatsnew = seen ? "seen" : "unseen";
}

async function boot() {
  try {
    app.status = await api.status();
  } catch (e) {
    fill(root, h("div", { class: "login" }, h("div", { class: "login-box" },
      brandMark(), h("h1", {}, "连不上服务"), h("p", {}, e.message),
      h("button", { class: "btn btn-primary", type: "button", onClick: boot }, "重试"))));
    return;
  }
  if (app.status.auth_required && !app.status.authenticated) renderLogin();
  else renderShell();
}

function renderLogin() {
  const input = h("input", { class: "input", type: "password", name: "password", autocomplete: "current-password",
    placeholder: "访问口令", "aria-label": "访问口令", required: true });
  const err = h("div", { class: "err", role: "alert" });
  const button = h("button", { class: "btn btn-primary", type: "submit" }, "进入");
  fill(root, h("div", { class: "login" }, h("div", { class: "login-box" },
    brandMark(), h("h1", {}, "QPan金融终端"), h("p", {}, "这台设备第一次访问，需要输入启动服务时设置的访问口令。"),
    h("form", { onSubmit: async (e) => {
      e.preventDefault();
      button.disabled = true;
      err.textContent = "";
      try {
        await api.login(input.value);
        await boot();
      } catch (ex) {
        err.textContent = ex.message;
        button.disabled = false;
        input.select();
      }
    } }, input, button, err))));
  input.focus();
}

// ---------------------------------------------------------------- 外壳 ----
async function renderShell() {
  app.features = new Set((app.status && app.status.features) || []);
  app.guide = new Guide(app);
  views = { chat: new ChatView(app), settings: new SettingsView(app), whatsnew: new WhatsNewView(app) };
  modules = MODULES.map((m) => ({ ...m, state: moduleState(m, app.features, null) }));
  for (const m of modules) if (m.view && m.state === "on") views[m.id] = new m.view(app);
  markWhatsNew();

  stage = h("main", { class: "stage", id: "stage" });
  dockEl = h("div", { id: "dock", hidden: true });
  assist = h("aside", { class: "assist", id: "assist", "aria-label": "助手" });
  const resizer = h("div", { class: "assist-resizer", role: "separator", tabindex: "0", "aria-orientation": "vertical",
    "aria-controls": "assist", "aria-label": "助手面板的宽度：左右方向键调整，双击恢复默认" });
  const scrim = h("div", { class: "assist-scrim", "aria-hidden": "true", onClick: () => app.closeAssist() });
  modnav = h("nav", { class: "modnav", "aria-label": "模块" });
  wsnav = h("nav", { class: "modnav wsnav", "aria-label": "工作区", hidden: true });
  tabbar = h("nav", { class: "tabbar", "aria-label": "主导航" });
  const assistBtn = h("button", { class: "btn btn-quiet assist-toggle", type: "button", "aria-controls": "assist",
    "aria-pressed": "false", title: "助手", onClick: () => app.toggleAssist() }, icon("chat"), h("span", {}, "助手"));
  const cmd = h("button", { class: "cmd-trigger", type: "button", "aria-label": "搜索股票、功能和操作（Ctrl+K）",
    onClick: () => app.openPalette() },
    icon("search"), h("span", { class: "cmd-label" }, "搜索股票、功能"),
    h("kbd", { "aria-hidden": "true" }, MAC ? "⌘K" : "Ctrl K"));
  const topbar = h("header", { class: "topbar" },
    h("a", { class: "brand", href: "#/market", "aria-label": "QPan金融终端：回到行情" }, brandMark("brand-mark"),
      h("span", { class: "wordmark", "aria-hidden": "true" }, "QPan金融终端")),
    modnav, wsnav,
    h("span", { class: "topbar-gap" }),
    cmd, assistBtn,
    h("a", { class: "icon-btn gear", href: "#/settings", "aria-label": "设置" }, icon("settings"), h("i", { class: "dot", "aria-hidden": "true" })));
  shell = h("div", { class: "shell" }, topbar, stage, dockEl, resizer, assist, scrim, tabbar);
  fill(root, shell);
  buildNav();

  palette = new Palette({ commands, openStock: (r) => { location.hash = `#/market/${encodeURIComponent(r.symbol)}`; } });
  watchAssistWidth(resizer);
  await startWorkspaces();
  if (!shell) return;                                   // 等工作区的时候口令过期了，已经换成了登录页
  applyMode();
  window.addEventListener("hashchange", route);
  dockQuery.addEventListener("change", () => { applyMode(); route(); });
  pageQuery.addEventListener("change", () => { applyMode(); route(); });
  window.addEventListener("themechange", retheme);
  watchStageWidth();
  watchStageScroll();
  route();
  refreshBackends();
  // 回到这个页面时再问一次（模块可能在别处装上、重新加载过），30 秒内最多一次
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && Date.now() - backendsAt > 30000) refreshBackends();
  });
  if ("serviceWorker" in navigator && (location.protocol === "https:" || ["localhost", "127.0.0.1"].includes(location.hostname))) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

let backendsSeq = 0;
let backendsAt = 0;
let installed = null;         // 从文件装的模块（GET /api/runtime/modules 的 modules）；后端没有运行环境、或者没问到时为 null
let runtimeOn = false;        // 运行环境开着没有（同一个接口的 on）：关着时装的模块都卸下了，外壳里不给它们入口

/** 从文件装的模块的清单（运行环境模块的接口，不要口令）：比 /api/modules 全，运行环境自己的检查没过、没进注册表的也在里面；
 *  运行环境关着时各条的 error 是空的（关着时模块本来就不跑，不算出了问题）。 */
function loadInstalled() {
  if (!app.has("runtime")) return Promise.resolve(null);
  return fetch("/api/runtime/modules", { credentials: "same-origin" })
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => (d && Array.isArray(d.modules) ? d : null))
    .catch(() => null);
}

/** 从文件装的、能打开的模块（方案 8.5「12-09 09:00」）。照 Talyx 放用户模块的做法（web/src/shell/shellChrome.ts 的
 *  shellModuleChoices、WorkspaceCommandHeader.tsx 的命令面板）：自带的和装的在「添加模块」菜单、⌘K 里是同一个列表，不另开一组，
 *  装的排在自带的后面、按名字排；点了去 #/runtime/m/<id>（页面在运行环境页里，不单独成为面板）。
 *  运行环境关着、模块停用、没起来（导入出错、运行环境的检查没过）、没有页面的不列（Talyx 把起不来的列出来灰着，这里照 leader 定的不列）。
 *  名字、说明当文字用（h() 和菜单、命令面板都是文本节点）；图标只认 ui.js 图标表里有的名字，认不出的用 module（Talyx 是 blocks）。 */
function openableInstalled() {
  if (!runtimeOn || !installed) return [];
  return installed
    .filter((m) => m && m.enabled && m.up && !m.error && m.page && m.page.entry && /^[a-z][a-z0-9_]{1,39}$/.test(String(m.id)))
    .map((m) => {
      const label = String(m.name || m.id);
      const desc = typeof m.description === "string" ? m.description : "";
      return { id: `installed:${m.id}`, mod: m.id, label, desc, icon: hasIcon(m.page.icon) ? m.page.icon : "module",
        go: `#/runtime/m/${m.id}`, title: `${label}\n从文件装的模块${desc ? `：${desc}` : ""}` };
    })
    .sort((a, b) => a.label.localeCompare(b.label, "zh-CN"));
}

/** 后端各模块起没起来（GET /api/modules；iPhone 版的后端、旧版没有这个接口，当作没有信息）：起不来的，入口照样显示、
 *  标出来（registry.js 的 moduleState），齿轮上亮点、设置页顶上列出来（markAttention）。问不到时留着上一次的。 */
async function refreshBackends() {
  const mine = (backendsSeq += 1);
  backendsAt = Date.now();
  const [got, inst] = await Promise.all([
    loadBackends(() => fetch("/api/modules", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))),
    loadInstalled()]);
  if (mine !== backendsSeq || !got) return;               // 期间又问了一次（用后来的那次），或者没问到
  app.backends = got;
  installed = inst ? inst.modules : null;
  runtimeOn = Boolean(inst && inst.on);
  markAttention();
  const before = new Map(modules.map((m) => [m.id, m.state]));
  modules = modules.map((m) => ({ ...m, state: moduleState(m, app.features, app.backends) }));
  const changed = modules.filter((m) => before.get(m.id) !== m.state).map((m) => m.id);
  if (!changed.length) return;
  buildNav();
  markNav();
  if (docked() && !dockEl.hidden) {
    // 面板里的那一页跟着换（比如原来以为没有这个模块，其实是后端没起来：换成说明原因的那一页），标签上的标记也跟着变
    for (const id of changed) if (dock.stageOf(id)) dock.remount(id);
    dock.render(session.active.layout);
  }
}

/** 没能启动的模块：自带的看 /api/modules（present 为假的是还没做，不算）；从文件装的看运行环境的清单里启用了、带着原因的，
 *  问不到那份清单时退回 /api/modules 里不是自带的那些。 */
function attention() {
  const own = app.backends ? [...app.backends.values()].filter((b) => b.present && !b.ok && (b.builtin || !installed)) : [];
  if (!installed) return own;
  const seen = new Set(own.map((b) => b.id));
  return own.concat(installed.filter((m) => m.enabled && m.error && !seen.has(m.id))
    .map((m) => ({ id: m.id, name: m.name || m.id, error: m.error, builtin: false })));
}

/** 有没能启动的模块：齿轮上亮一个琥珀色的点（和导航里坏了的模块 .mod-warn 同一种颜色；Talyx 也是在齿轮上亮点、
 *  设置首页列出 Needs attention），读屏念出来几个；设置页顶上的「需要处理」跟着重画（modulestate）。 */
function markAttention() {
  const n = attention().length;
  document.documentElement.dataset.attention = n ? "on" : "off";
  const gear = shell ? shell.querySelector(".gear") : null;
  if (gear) {
    gear.setAttribute("aria-label", n ? `设置（${n} 个模块没能启动）` : "设置");
    if (n) gear.title = `${n} 个模块没能启动，在设置里看`;
    else gear.removeAttribute("title");
  }
  window.dispatchEvent(new Event("modulestate"));
}
app.attention = attention;
app.refreshBackends = refreshBackends;

/** 顶栏的模块导航、窄屏的标签栏。不显示（state 为 off）的模块不进来。 */
function buildNav() {
  const shown = modules.filter((m) => m.state !== "off");
  const warn = (m) => (m.state === "broken" ? h("i", { class: "mod-warn", title: "这个模块的后端没起来" }) : null);
  const inNav = shown.filter((m) => m.nav !== false);
  const more = h("button", { class: "mod-more", type: "button", "aria-haspopup": "menu", "aria-expanded": "false", hidden: true,
    onClick: () => openMenu(more, inNav.filter((m) => modnav.querySelector(`a[data-id="${m.id}"]`).hidden).map((m) => ({
      label: m.label, icon: m.icon, current: m.id === currentName, onClick: () => { location.hash = `#/${m.id}`; } })), "更多模块") },
    "更多", icon("chevron", { width: "2" }));
  fill(modnav, ...inNav.map((m) =>
    h("a", { href: `#/${m.id}`, dataset: { id: m.id } }, m.label, warn(m))), more);
  placeLens = slideMark(modnav, (el) => el.getAttribute("aria-current") === "page" && !el.hidden);
  const tabs = shown.filter((m) => m.tab).slice(0, 5);
  fill(tabbar, ...tabs.map((m) => h("a", { class: "tab-item", href: `#/${m.id}`, dataset: { id: m.id } }, icon(m.icon), h("span", {}, m.label), warn(m))),
    h("a", { class: "tab-item", href: "#/chat", dataset: { id: "chat" } }, icon("chat"), h("span", {}, "助手")));
  fitNav();
}

/** 模块导航（宽屏时是工作区的标签）放不下时，从后面往前收进「更多」（当前页也可能被收进去，那时「更多」顶着镜片）。
 *  "放不下"指搜索框被挤得窄于 180（它的字「搜索股票、功能」加图标和快捷键约 160）：顶栏里只有搜索框会缩。 */
const CMD_MIN = 180;
const tight = () => shell.querySelector(".cmd-trigger").getBoundingClientRect().width < CMD_MIN;
function fitNav() {
  if (!modnav || mode === "page") return;
  if (docked()) { if (wsBar) wsBar.fit(); return; }
  const links = [...modnav.querySelectorAll("a[data-id]")];
  const more = modnav.querySelector(".mod-more");
  links.forEach((a) => { a.hidden = false; });
  more.hidden = true;
  if (tight()) {
    more.hidden = false;
    for (let i = links.length - 1; i >= 0 && tight(); i -= 1) links[i].hidden = true;
  }
  markNav();
}

function markNav() {
  if (!modnav) return;
  let inMore = false;
  for (const a of modnav.querySelectorAll("a[data-id]")) {
    const on = a.dataset.id === currentName;
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    if (on && a.hidden) inMore = true;
  }
  const more = modnav.querySelector(".mod-more");
  if (more) { if (inMore) more.setAttribute("aria-current", "page"); else more.removeAttribute("aria-current"); }
  placeLens();
  for (const a of tabbar.querySelectorAll(".tab-item")) {
    if (a.dataset.id === currentName) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  const btn = shell.querySelector(".assist-toggle");
  btn.setAttribute("aria-pressed", String(mode !== "page" && assistOpen));
}

// ------------------------------------------------------------ 助手面板 ----
/** 按窗口宽度定助手怎么放、内容区是面板还是一页一页；从宽变窄、从窄变宽时，助手和页面的节点搬到该去的地方。 */
function applyMode() {
  const next = pageQuery.matches ? "page" : dockQuery.matches ? "dock" : "drawer";
  const prev = mode;
  const wasDocked = docked();
  mode = next;
  shell.dataset.assistMode = next;
  if (next === "dock") assistOpen = readPref(ASSIST_KEY, "open") !== "closed";
  else if (next === "drawer" && prev !== "drawer") assistOpen = false;       // 抽屉每次都从收着开始
  const nowDocked = docked();
  if (wasDocked && !nowDocked && dock) dock.suspend();                      // 面板里的页面收起来，route() 把当前这页放进内容区
  shell.dataset.workspace = nowDocked ? "on" : "off";
  modnav.hidden = nowDocked;
  wsnav.hidden = !nowDocked;
  if (!nowDocked) showDock(false);
  syncAssist();
  syncLook(false);                                                        // 跨过 900 时用哪一层可能变了
  requestAnimationFrame(fitNav);
}

function syncAssist() {
  const open = mode !== "page" && assistOpen;
  shell.dataset.assist = open ? "open" : "closed";
  if (open) {
    if (views.chat.el.parentNode !== assist) fill(assist, views.chat.el);
    views.chat.ensureLoaded();
    views.chat.setContext(app.pageContext());
  }
  if (modnav) markNav();
}

function setAssist(open, focus) {
  if (mode === "page") return;
  if (open === assistOpen) { if (open && focus) views.chat.focus(); return; }
  if (!open && mode === "drawer" && !reducedMotion()) {
    // 抽屉：先放收起的动画（app.css 的 assist-closing），放完再藏
    shell.classList.add("assist-closing");
    setTimeout(() => shell.classList.remove("assist-closing"), 120);
  }
  assistOpen = open;
  if (mode === "dock") writePref(ASSIST_KEY, open ? "open" : "closed");
  syncAssist();
  if (open && focus) views.chat.focus();
  if (!open) {
    const btn = shell.querySelector(".assist-toggle");
    if (assist.contains(document.activeElement)) btn.focus({ preventScroll: true });
  }
  if (mode === "dock") { sweepCharts(); requestAnimationFrame(fitNav); }
}

/** 拖宽助手面板：拖分隔线（指针捕获，拖到外面也跟着）、方向键 16 一步、双击恢复 392。只在宽屏（dock）时出现。 */
function watchAssistWidth(resizer) {
  const clamp = (w) => Math.round(Math.max(ASSIST_W.min, Math.min(w, ASSIST_W.max, window.innerWidth - ASSIST_W.keep)));
  const set = (w, save) => {
    const v = clamp(w);
    shell.style.setProperty("--assist-w", `${v}px`);
    resizer.setAttribute("aria-valuenow", String(v));
    resizer.setAttribute("aria-valuemin", String(ASSIST_W.min));
    resizer.setAttribute("aria-valuemax", String(clamp(ASSIST_W.max)));
    if (save) writePref(ASSIST_W_KEY, String(v));
  };
  set(Number(readPref(ASSIST_W_KEY)) || ASSIST_W.def, false);
  let dragging = false;
  resizer.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    dragging = true;
    resizer.setPointerCapture(e.pointerId);
    shell.classList.add("resizing");
  });
  resizer.addEventListener("pointermove", (e) => {
    if (dragging) set(shell.getBoundingClientRect().right - e.clientX, false);
  });
  const end = () => {
    if (!dragging) return;
    dragging = false;
    shell.classList.remove("resizing");
    set(assist.getBoundingClientRect().width, true);
    sweepCharts();
    fitNav();
  };
  resizer.addEventListener("pointerup", end);
  resizer.addEventListener("pointercancel", end);
  resizer.addEventListener("dblclick", () => { set(ASSIST_W.def, true); fitNav(); });
  resizer.addEventListener("keydown", (e) => {
    const now = assist.getBoundingClientRect().width;
    if (e.key === "ArrowLeft") { e.preventDefault(); set(now + ASSIST_W.step, true); }
    else if (e.key === "ArrowRight") { e.preventDefault(); set(now - ASSIST_W.step, true); }
    else if (e.key === "Home") { e.preventDefault(); set(ASSIST_W.def, true); }
    else return;
    fitNav();
  });
  window.addEventListener("resize", () => { set(Number(readPref(ASSIST_W_KEY)) || ASSIST_W.def, false); fitNav(); });
}

// ---------------------------------------------------------------- 工作区 ----
/** 读工作区：后端有这个功能就存后端，没有（iPhone 版的后端、旧版）就存本机。读不出来时这次一页一页地显示。 */
async function startWorkspaces() {
  const store = app.has("workspace") ? new ServerStore() : new LocalStore();
  const s = new WorkspaceSession(store, { defaultLayout, onChange: onWorkspaceChange });
  try {
    await s.load();
  } catch (e) {
    toast(`工作区没读出来（${e.message}），这次先一页一页地显示`);
    return;
  }
  session = s;
  dock = new Dock(dockEl, {
    label: panelLabel, icon: panelIcon, mark: panelMark, addable,
    go: (hash) => { if (location.hash === hash) route(); else location.hash = hash; },
    mount: mountPanel, unmount: unmountPanel, change: onDockChange,
    activate: (id) => { const want = hashFor(id); if (location.hash === want) route(); else location.hash = want; },
    focus: () => syncFocus(),
  });
  wsBar = new WorkspaceBar(wsnav, session, { addable, tight, addModule: (anchor) => dock.addMenu(anchor, null),
    covered: () => docked() && dockEl.hidden, reveal: goToFocused });
  wsBar.render();
  if (session.notice) toast(session.notice);
}

/** 第一次用的时候那个「默认」工作区：一组面板，标签是导航里的那些模块（和原来顶栏的模块导航一样）。 */
function defaultLayout() {
  const ids = modules.filter((m) => m.state !== "off" && m.nav !== false).map((m) => m.id);
  return ids.length ? Lay.defaultLayout(ids) : null;
}

const infoOf = (id) => modules.find((m) => m.id === id) || null;
const panelLabel = (id) => (infoOf(id) ? infoOf(id).label : id);
const panelIcon = (id) => (infoOf(id) ? infoOf(id).icon : "panel");
function panelMark(id) {
  const m = infoOf(id);
  if (!m || m.state === "off") return "missing";
  return m.state === "broken" ? "broken" : null;
}

/** 还能加进这个工作区的模块，后面跟着从文件装的、能打开的那些（带 go，点了去它在运行环境页里的地址）。 */
function addable() {
  const inside = new Set(Lay.modulesIn(session.active.layout));
  return modules.filter((m) => m.state !== "off" && !inside.has(m.id)).map((m) => ({ id: m.id, label: m.label, icon: m.icon }))
    .concat(openableInstalled().map(({ id, label, icon: ic, title, go }) => ({ id, label, icon: ic, title, go })));
}

const argOf = (id) => (session && session.active.args[id]) || null;

/** 一个面板的地址：#/<模块>/<它停在的参数>（参数按 / 分段编码，和 parseHash 解出来的一样）。 */
function hashFor(id) {
  const arg = argOf(id);
  return arg ? `#/${id}/${String(arg).split("/").map(encodeURIComponent).join("/")}` : `#/${id}`;
}

/** 得到焦点的那一组里显示着的模块（工作区是空的时是 null）。 */
function focusedModule() {
  if (!session || !dock) return null;
  const layout = session.active.layout;
  const grp = Lay.findGroup(layout, dock.focusedGroup()) || Lay.groups(layout)[0];
  return grp ? grp.active : null;
}

/** 面板开始显示：页面放进这一块，调 show(它停在的地址, true)。按需加载的模块先放占位，载到了还显示着才换上。 */
function mountPanel(id, el) {
  justMounted.add(id);
  const m = moduleOf(id);
  if (!m) { fill(el, missingView(id)); return; }
  if (views[id]) { attach(views[id], el, id); return; }
  if (m.state === "broken") { attach(brokenView(m), el, id); return; }
  fill(el, loadingView(m.label));
  loadView(m).then((v) => {
    if (dock.stageOf(id) === el) attach(v, el, id);
  }, (e) => {
    if (dock.stageOf(id) === el) fill(el, failedView(m, e, () => { delete views[m.id]; dock.remount(id); }));
  });
}

function attach(view, el, id) {
  if (el.firstChild !== view.el || el.childNodes.length !== 1) fill(el, view.el);
  el.scrollTop = 0;
  watchStage(el);
  callShow(view, argOf(id), true);
  enter(view.el);
  if (id === focusedModule()) app.contextChanged();
}

function unmountPanel(id) {
  const v = views[id];
  if (v && v.hide) { try { v.hide(); } catch (e) { /* 一个页面收起时出错不影响别的 */ } }
}

/** 用户改了布局（拖、关、拆、改比例、加模块）：画出来、记下来，地址栏跟着得到焦点的面板。 */
function onDockChange(next) {
  justMounted.clear();
  dock.render(next);
  session.setLayout(next);
  syncFocus();
  sweepCharts();
}

/** 得到焦点的面板换了（点了另一组、关了、拖了）：地址栏、助手的上下文跟着它。换焦点不进浏览器的历史。 */
function syncFocus() {
  if (!docked() || dockEl.hidden) return;
  const id = focusedModule();
  if ((id || "") !== currentName) {
    currentName = id || "";
    shownName = currentName;
    if (id) lastContent = id;
    app.contextChanged();
  }
  const want = id ? hashFor(id) : "#/";
  if (location.hash !== want && !(want === "#/" && !location.hash)) history.replaceState(null, "", want);
  markNav();
}

/** 工作区这一层变了（换了、新建、关了、存了、改名、改了显示设置……）：顶栏重画；外观、面板换成那个工作区的。 */
function onWorkspaceChange(why) {
  if (!wsBar) return;
  wsBar.render();
  if (why === "dirty") return;
  syncLook(true);
  if (why === "settings" || !docked()) return;
  const moved = ["switch", "close", "create", "duplicate", "theirs"].includes(why);
  if (moved) dock.reset();
  if (dockEl.hidden) {
    // 在设置这类盖在上面的页：换了工作区就回到面板去看它；别的变化等回来的时候再画
    if (moved) goToFocused();
    return;
  }
  if (!moved && dock.layout === session.active.layout) return;
  justMounted.clear();
  dock.render(session.active.layout);
  syncFocus();
  sweepCharts();
}

/** 去得到焦点的面板（地址变了就走 hashchange，没变就直接 route）。 */
function goToFocused() {
  const f = focusedModule();
  const want = f ? hashFor(f) : "#/";
  if (location.hash !== want) location.hash = want;
  else route();
}

/** 宽屏时内容区是面板还是盖在上面的那一页。 */
function showDock(on) {
  if (!dockEl) return;
  const show = on && docked();
  dockEl.hidden = !show;
  stage.hidden = show;
}

// ---------------------------------------------------------------- 路由 ----
function parseHash() {
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  let arg = null;
  try { arg = parts[1] ? decodeURIComponent(parts.slice(1).join("/")) : null; } catch (e) { arg = null; }
  return { name: parts[0], arg };
}

const moduleOf = (name) => modules.find((m) => m.id === name && m.state !== "off");

/** 内容区现在（宽屏时：得到焦点的面板；窄屏在助手页时：进助手页之前）的那一页。 */
function contentView() {
  return views ? views[currentName !== "chat" ? currentName : lastContent] : null;
}

/** 按需加载的模块：同一个模块同时只载一次（面板区和一页一页的两条路可能同时要它）。 */
function loadView(m) {
  if (views[m.id]) return Promise.resolve(views[m.id]);
  if (!loadingViews.has(m.id)) {
    loadingViews.set(m.id, createView(m, app)
      .then((v) => { views[m.id] = views[m.id] || v; return views[m.id]; })
      .finally(() => loadingViews.delete(m.id)));
  }
  return loadingViews.get(m.id);
}

/** 调页面的 show：调的这一会儿，stageWidth() 不带参数时量这一页所在的那一块。 */
function callShow(view, arg, fresh) {
  const prev = showing;
  showing = view;
  try { view.show(arg, fresh); } finally { showing = prev; }
}

/** stageWidth 量哪一块：页面根节点所在的那块；正在 show 的那页所在的那块；得到焦点的面板；一次显示一页时的内容区。 */
function stageFor(el) {
  const own = el && el.closest ? el.closest(".stage") : null;
  if (own) return own;
  const busy = showing && showing.el && showing.el.closest ? showing.el.closest(".stage") : null;
  if (busy) return busy;
  if (docked() && dockEl && !dockEl.hidden) return dock.focusedStage() || stage;
  return stage;
}

async function route() {
  if (!shell) return;
  const seq = (routeSeq += 1);
  const prevName = shownName;
  let { name, arg } = parseHash();
  if (name === "chat" && mode !== "page") {
    // 宽屏没有助手页：打开右侧面板，内容区留在原来的页
    setAssist(true, true);
    if (currentName && currentName !== "chat") {
      history.replaceState(null, "", docked() && moduleOf(currentName) ? hashFor(currentName) : `#/${currentName}`);
      return;
    }
    name = docked() ? focusedModule() || "" : "market";      // 一打开页面就是 #/chat
    arg = docked() && name ? argOf(name) : null;
    history.replaceState(null, "", name ? (docked() ? hashFor(name) : `#/${name}`) : "#/");
  }
  const m = moduleOf(name);
  if (docked() && !SYSTEM_PAGES.has(name)) {
    if (m) { routeDocked(name, arg); return; }
    // 认不出的地址（或者 #/）：留在得到焦点的面板上；工作区是空的就显示空的
    const f = focusedModule();
    if (f) history.replaceState(null, "", hashFor(f));
    routeDocked(f, f ? argOf(f) : null);
    return;
  }
  if (!SYSTEM_PAGES.has(name) && !m) { name = "market"; arg = null; }

  if (docked() && !dockEl.hidden) dock.suspend();      // 设置这类页盖在面板上面：面板里的页面先收起来（停掉定时刷新）
  showDock(false);
  let view = views[name];
  if (!view && m && m.state === "broken") view = brokenView(m);
  if (!view && m) {
    // 按需加载的模块：先在内容区放一个占位，脚本和样式到了再换上（这期间又切走了，就不换）
    showPending(name, loadingView(m.label));
    try {
      view = await loadView(m);
    } catch (e) {
      if (seq !== routeSeq) return;
      showPending(name, failedView(m, e, () => { delete views[m.id]; route(); }));
      return;
    }
    if (seq !== routeSeq) return;
  }

  const fresh = prevName !== name;
  if (current && current !== view && current.hide) current.hide();
  stage.dataset.view = name;
  if (name === "chat") {
    if (views.chat.el.parentNode !== stage) fill(stage, views.chat.el);
    views.chat.ensureLoaded();
    views.chat.setContext(app.pageContext());
    views.chat.toBottom();
  } else {
    if (stage.firstChild !== view.el) fill(stage, view.el);
    callShow(view, arg, fresh);      // 第二个参数：是不是刚从别的页面切过来（行情页据此决定要不要放列表⇄详情的过渡）
    lastContent = name;
  }
  if (fresh) {
    stage.scrollTop = 0;
    enter(name === "chat" ? views.chat.el : view.el);      // 换页面：新页面淡入、略微上浮
  }
  current = view;
  currentName = name;
  shownName = name;
  updateScrollState();
  markNav();
  if (name !== "chat") app.contextChanged();
  sweepCharts();
}

/** 宽屏：去 name 那个面板。不在这个工作区里就加进得到焦点的那一组；在别的标签后面就换到它；最大化着别的组就先还原。
 *  name 为 null：工作区是空的，显示"添加模块"。 */
function routeDocked(name, arg) {
  if (current) { if (current.hide) current.hide(); current = null; }       // 从设置这类盖在上面的页回来
  showDock(true);
  justMounted.clear();
  if (!name) {
    dock.render(session.active.layout);
    syncFocus();
    return;
  }
  let layout = session.active.layout;
  const grp = Lay.groupOf(layout, name);
  if (!grp) {
    const target = Lay.findGroup(layout, dock.focusedGroup()) ? dock.focusedGroup() : (Lay.groups(layout)[0] || {}).id;
    layout = Lay.addTab(layout, target, name);
  } else if (grp.active !== name) layout = Lay.activate(layout, name);
  const landed = Lay.groupOf(layout, name);
  if (dock.maximized && landed && landed.id !== dock.maximized) dock.maximized = null;
  session.setArg(name, arg);
  dock.render(layout);
  if (layout !== session.active.layout) session.setLayout(layout);
  dock.focusModule(name);
  const v = views[name];
  const at = dock.stageOf(name);
  if (!justMounted.has(name) && v && at && v.el.parentNode === at) callShow(v, arg, false);
  currentName = name;
  shownName = name;
  lastContent = name;
  markNav();
  app.contextChanged();
  sweepCharts();
}

function showPending(name, el) {
  if (current && current.hide) current.hide();
  current = null;
  stage.dataset.view = name;
  fill(stage, el);
  currentName = name;
  shownName = "";
  markNav();
}

function loadingView(label) {
  return h("section", { class: "view view-pending" }, h("header", { class: "view-head" },
    h("div", { class: "head-text" }, h("h1", { class: "page-title" }, label))), loading("正在打开"));
}

function failedView(m, e, retry) {
  return h("section", { class: "view view-pending" }, h("header", { class: "view-head" },
    h("div", { class: "head-text" }, h("h1", { class: "page-title" }, m.label))),
    errorBox(`这个模块的页面没能载入：${e && e.message ? e.message : e}`, retry));
}

/** 后端那个模块没起来：页面换成一段说明，原因取 /api/modules。 */
function brokenView(m) {
  const b = app.backends && app.backends.get(m.backend);
  const el = h("section", { class: "view view-pending" }, h("header", { class: "view-head" },
    h("div", { class: "head-text" }, h("h1", { class: "page-title" }, m.label), h("p", { class: "page-status" }, "没能启动"))),
    h("div", { class: "notice-box" }, `「${m.label}」的后端模块这次没能启动，别的功能不受影响。`,
      b && b.error ? h("p", { class: "hint", style: { marginTop: "6px" } }, `原因：${b.error}`) : null,
      h("p", { class: "hint", style: { marginTop: "6px" } }, "重启一次服务试试；还是这样的话，把上面的原因告诉开发者。")));
  return { el, show() {} };
}

/** 工作区里有、这次却没有的模块（停用、卸载了，或者这台设备的后端没有这项功能）：面板留着，说明情况。 */
function missingView(id) {
  const label = panelLabel(id);
  return h("section", { class: "view view-pending" }, h("header", { class: "view-head" },
    h("div", { class: "head-text" }, h("h1", { class: "page-title" }, label), h("p", { class: "page-status" }, "这次没有这个模块"))),
    h("div", { class: "notice-box" }, `这个面板是「${label}」的。它这次没有加载：可能停用或卸载了，也可能这台设备的后端没有这项功能。重新启用或装回来以后，它会在这里接着出现。`,
      h("p", { class: "hint", style: { marginTop: "8px" } },
        h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => onDockChange(Lay.removeTab(session.active.layout, id)) },
          "关掉这个面板"))));
}

// ------------------------------------------------------------ 命令面板 ----
const THEMES = [["dark", "深色"], ["light", "浅色"], ["auto", "跟随系统"]];

function commands() {
  const out = [];
  const go = (label, hash, ic, keywords = "", hint = "") => out.push({ group: "去哪儿", label, icon: ic, keywords, hint,
    run: () => { location.hash = hash; } });
  const inside = docked() ? new Set(Lay.modulesIn(session.active.layout)) : new Set();
  for (const m of modules) {
    if (m.state === "off") continue;
    go(m.label, docked() && inside.has(m.id) ? hashFor(m.id) : `#/${m.id}`, m.icon, m.keywords || "",
      m.id === currentName ? "当前" : inside.has(m.id) ? "已在工作区里" : docked() ? "加到工作区" : "");
  }
  // 从文件装的模块：和自带的同一组，排在后面（Talyx 的命令面板也是每个模块一行）；说明只用来搜，不显示
  for (const m of openableInstalled()) {
    const here = location.hash === m.go || location.hash.startsWith(`${m.go}/`);
    go(m.label, m.go, m.icon, `${m.mod} ${m.desc} mk module 模块 装的 运行环境`, here ? "当前" : "装的模块");
  }
  if (app.has("runtime")) go("装模块、管模块", "#/runtime/modules", "module", "zmk module 模块 安装 卸载 停用 启用 社区 install 运行环境");
  go("设置", "#/settings", "settings", "sz settings 外观 主题");
  go("接入 AI 接口", "#/settings/ai", "plug", "ai api 模型 key 密钥 接入 设置");
  if (app.has("tools")) go("让外部 AI 调用（MCP）", "#/tools/mcp", "link", "mcp claude code 外部 接入 连接");
  go("新功能", "#/whatsnew", "spark", "xgn whatsnew 更新");
  out.push({ group: "去哪儿", label: "从这里开始（上手引导）", icon: "flag", keywords: "guide 引导 上手",
    run: () => { app.guide.reset(); location.hash = "#/market"; } });
  if (session) {
    for (const w of session.open) {
      if (w.id !== session.activeId) out.push({ group: "去哪儿", label: `工作区：${w.name}`, icon: "panel", keywords: "gzq workspace 工作区 换",
        run: () => session.switchTo(w.id) });
    }
    for (const w of session.closed()) {
      out.push({ group: "去哪儿", label: `打开工作区：${w.name}`, icon: "panel", keywords: "gzq workspace 工作区 打开", run: () => session.switchTo(w.id) });
    }
  }

  const act = (label, run, ic, keywords = "", hint = "") => out.push({ group: "操作", label, run, icon: ic, keywords, hint });
  const open = app.assistOpen();
  act(open ? "收起助手" : "打开助手", () => app.toggleAssist(), mode === "page" ? "chat" : "panel", "zs assistant chat 对话 ai");
  act("新对话", () => { views.chat.newConversation(); app.openAssist({ focus: true }); }, "plus", "new chat 对话");
  act("历史对话", () => { app.openAssist(); views.chat.openList(); }, "history", "history 对话");
  if (session) {
    act(`保存工作区「${session.active.name}」`, () => wsBar.save(), "save", "bc save 保存 工作区 workspace", MAC ? "⌘S" : "Ctrl+S");
    act("新建工作区", () => wsBar.create(), "plus", "xj new 新建 工作区 workspace");
  }
  // 改的是现在生效的那一层：当前工作区单独设了这一项，就只改这个工作区的，标签上说明
  const look = lookSettings();
  const only = (key) => (overrides(key, look) ? `（只改工作区「${session.active.name}」）` : "");
  const themeNow = effective("theme", look);
  for (const [v, label] of THEMES) {
    if (v !== themeNow) act(`外观换成${label}${only("theme")}`, () => setLook("theme", v), "theme", "theme 主题 外观 深色 浅色 dark light");
  }
  const upNow = effective("updown", look);
  act(`${upNow === "green-up" ? "涨跌颜色换成红涨绿跌" : "涨跌颜色换成绿涨红跌"}${only("updown")}`,
    () => setLook("updown", upNow === "green-up" ? "red-up" : "green-up"), "updown", "color 红涨绿跌 绿涨红跌 涨跌颜色");
  for (const m of modules) {
    if (m.state !== "on" || !m.actions) continue;
    try { for (const a of m.actions(app) || []) out.push({ group: "操作", ...a }); } catch (e) { /* 一个模块的操作出错不影响别的 */ }
  }
  return out;
}

// ---------------------------------------------------------- 外观（两层） ----
// 外观、涨跌颜色分全局和工作区两层（workspace/settings.js）：宽屏用着工作区时，当前工作区单独设了的用它的，
// 没设的跟随全局；窄屏、工作区没读出来时只用全局的。

/** 现在按哪份工作区设置显示；null：只用全局的。 */
const lookSettings = () => (docked() ? session.active.settings : null);

/** 照 lookSettings() 算出来根元素上该是什么（和 theme-init.js 的算法一样）。 */
function lookWanted() {
  const s = lookSettings();
  const pref = effective("theme", s);
  const dark = pref === "dark" || (pref === "auto" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  return `${dark ? "dark" : "light"} ${effective("updown", s)}`;
}

/** 按现在该用的那一层重新定外观：当前工作区的那几项先存给 theme-init.js（下次打开页面第一帧就对），看上去变了才让各页
 *  重画（图表的颜色是画的时候取的）。fade：整页交叉淡化过去（浏览器支持 View Transitions 才有；没变化时不做，
 *  免得白白盖住页面一下）。最后告诉设置页这类显示着这几项的地方（lookchange）。 */
function syncLook(fade) {
  publishLook(session ? session.active.settings : null);
  const r = document.documentElement.dataset;
  if (`${r.theme} ${r.upColor}` === lookWanted()) window.__applyTheme();
  else {
    const swap = () => { window.__applyTheme(); window.dispatchEvent(new Event("themechange")); };
    // 页面藏着时浏览器会跳过过渡（swap 照样执行），ready 跟着报错：先不开，开了的也接住，免得控制台里一条没人接的错误
    if (fade && document.startViewTransition && !reducedMotion() && document.visibilityState === "visible") {
      document.startViewTransition(swap).ready.catch(() => {});
    } else swap();
  }
  window.dispatchEvent(new Event("lookchange"));
}

/** 改外观或涨跌颜色。layer："global" 改全局的；"workspace" 改当前工作区的（和面板的改动一样要保存）；
 *  不给：改现在生效的那一层（命令面板用：当前工作区单独设了这一项就改它的，没设就改全局的）。 */
function setLook(key, v, layer) {
  const ws = docked() ? session.active : null;
  if (ws && (layer === "workspace" || (!layer && overrides(key, ws.settings)))) {
    session.setSettings({ ...ws.settings, [key]: v });            // → onWorkspaceChange("settings") → syncLook
    return;
  }
  writePref(SCOPED[key].pref, v);
  syncLook(true);
}

/** 当前工作区的这一项不单独设了，跟随全局。 */
function clearLook(key) {
  const ws = docked() ? session.active : null;
  if (!ws || !overrides(key, ws.settings)) return;
  const next = { ...ws.settings };
  delete next[key];
  session.setSettings(next);
}

/** 设置页用：现在能不能按工作区单独设（workspace() 为当前工作区或 null）、各层的值、改和恢复。 */
app.look = {
  workspace: () => (docked() ? session.active : null),
  value: (key, layer) => (layer === "global" ? globalValue(key) : effective(key, lookSettings())),
  set: setLook,
  clear: clearLook,
  save: () => (wsBar ? wsBar.save() : undefined),
};
app.setTheme = (v) => setLook("theme", v);
app.setUpColor = (v) => setLook("updown", v);

// Ctrl / ⌘ + K：在哪儿都能叫出命令面板（输入框里也行），再按一次收起；Ctrl / ⌘ + S：保存工作区（Talyx 同样的键）
window.addEventListener("keydown", (e) => {
  const mod = (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey;
  if (mod && (e.key === "k" || e.key === "K")) {
    if (!palette) return;
    e.preventDefault();
    palette.toggle();
  } else if (mod && (e.key === "s" || e.key === "S") && wsBar) {
    e.preventDefault();
    wsBar.save();
  } else if (e.key === "Escape" && mode === "drawer" && assistOpen && !palette?.isOpen && !document.querySelector(".overlay, .menu, .term-pop")) {
    e.preventDefault();
    app.closeAssist();
  }
});

// ---------------------------------------------------------------- 宽度 ----
/** 内容区宽度跨过行情页双栏的断点（转动平板、拖动窗口、拖宽助手面板、拖面板之间的分隔线）时，重新安排行情页：
 *  变宽了在右侧补上详情。只管行情页：别的页面的 show() 会重画整页（比如设置页），转一下屏就丢掉正在填的内容。
 *  一次显示一页时量内容区；宽屏时每个面板各量各的（watchStage 把面板的那一块也加进来）。 */
let stageRO = null;
const twoCols = new WeakMap();
const watchedStages = new WeakSet();
function watchStageWidth() {
  if (!("ResizeObserver" in window)) return;
  stageRO = new ResizeObserver((entries) => {
    for (const ent of entries) {
      const s = ent.target;
      if (!s.isConnected || !s.clientWidth) continue;            // 藏起来的（设置页盖着、窄屏时的面板区）不算
      const now = app.stageWidth(s) >= 860;            // 与 market.js、app.css 里的双栏断点一致
      const was = twoCols.get(s);
      twoCols.set(s, now);
      if (was === undefined || was === now) continue;
      if (s === stage) {
        if (!docked() && currentName === "market") route();
      } else if (s.dataset.view === "market" && views.market && views.market.el.parentNode === s) {
        callShow(views.market, argOf("market"), false);
      }
    }
  });
  stageRO.observe(stage);
}

/** 面板的那一块：量宽度（同上）、滚离顶端时加 is-scrolled（同内容区）。每块只挂一次。 */
function watchStage(el) {
  if (watchedStages.has(el)) return;
  watchedStages.add(el);
  if (stageRO) stageRO.observe(el);
  let scrolled = false;
  el.addEventListener("scroll", () => {
    const now = el.scrollTop > 2;
    if (now !== scrolled) { scrolled = now; el.classList.toggle("is-scrolled", now); }
  }, { passive: true });
}

/** 内容区滚离顶端就加 is-scrolled（窄屏个股详情的吸顶头部据此出现细线）。只在变了时改类名。 */
function watchStageScroll() {
  let scrolled = false;
  updateScrollState = () => {
    const now = stage.scrollTop > 2;
    if (now !== scrolled) {
      scrolled = now;
      stage.classList.toggle("is-scrolled", now);
    }
  };
  stage.addEventListener("scroll", () => updateScrollState(), { passive: true });
}

// ---------------------------------------------------------------- 设备适配 ----
/** "经典"滚动条（Windows，以及接了鼠标的 Mac）会占地方、样子也粗：探测到就换成细的，样式见 app.css。 */
function detectClassicScrollbars() {
  const probe = h("div", { style: { position: "absolute", top: "-200px", width: "100px", height: "100px",
                                    overflow: "scroll", visibility: "hidden" } });
  document.body.append(probe);
  document.documentElement.classList.toggle("classic-scrollbars", probe.offsetWidth - probe.clientWidth > 0);
  probe.remove();
}

const NON_TEXT_INPUTS = new Set(["checkbox", "radio", "button", "submit", "reset", "range", "color", "file", "image"]);

/** 安卓上弹出软键盘时，整个页面会跟着变矮（index.html 里的 interactive-widget=resizes-content）：这时给外壳加上
 *  kb-open，样式表据此收起底部标签栏。iPhone 版 App 的外壳在键盘弹出时把网页视图缩到键盘上沿，效果一样；
 *  iOS 的 Safari 不认这个设置，键盘盖在页面上面、页面高度不变，不会触发。 */
function watchKeyboard() {
  if (!window.matchMedia("(pointer: coarse)").matches) return;
  const doc = document.documentElement;
  let width = doc.clientWidth;
  let tallest = doc.clientHeight;
  const update = () => {
    if (doc.clientWidth !== width) { width = doc.clientWidth; tallest = 0; }      // 转屏了，重新记最高时的高度
    tallest = Math.max(tallest, doc.clientHeight);
    const el = document.activeElement;
    const typing = !!el && (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && !NON_TEXT_INPUTS.has(el.type)));
    if (shell) shell.classList.toggle("kb-open", typing && doc.clientHeight < tallest * 0.75);
  };
  window.addEventListener("resize", update);
  document.addEventListener("focusin", update);
  document.addEventListener("focusout", () => setTimeout(update, 60));
}

/** 主题或涨跌配色变了：图表的颜色是创建时取的，需要重画。 */
function retheme() {
  if (!views) return;
  const m = views.market;
  if (m && m.symbol && m.el.isConnected) { const s = m.symbol; m.symbol = null; m.openDetail(s); }
  const b = views.backtest;
  if (b && b.shownId && b.el.isConnected) b.openArtifact(b.shownId);
  const c = views.chat;
  if (c.convId && !c.running && c.el.isConnected) c.open(c.convId);
  for (const [id, v] of Object.entries(views)) {
    if (!["market", "backtest", "chat"].includes(id) && v && v.retheme && v.el && v.el.isConnected) v.retheme();
  }
}

/** iPhone 版：点状态栏回到顶部。网页里滚动的是内容区而不是整页，系统的这个手势由 App 外壳接住，再发 kanpan:scrolltop
 *  过来：开着浮层就滚浮层，对话页滚对话，其他页滚内容区。 */
function watchStatusBarTap() {
  window.addEventListener("kanpan:scrolltop", () => {
    const target = document.querySelector(".sheet .sheet-body")
      || (stage && stage.dataset.view === "chat" ? stage.querySelector(".chat-scroll") : stage);
    if (target) target.scrollTo({ top: 0, behavior: reducedMotion() ? "auto" : "smooth" });
  });
}

detectClassicScrollbars();
watchKeyboard();
watchStatusBarTap();
document.addEventListener("touchstart", () => {}, { passive: true });   // iOS 要有触摸监听，按下时的 :active 样式才会生效

window.addEventListener("auth-required", () => {
  if (!app.status || !app.status.auth_required) return;
  shell = null;
  renderLogin();
});

boot();
