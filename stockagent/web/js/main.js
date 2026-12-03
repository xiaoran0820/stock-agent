// 入口：登录检查、整体布局、页面切换。
// 手机：底部标签栏，一屏一个页面，设置在各页吸顶条的右端；宽屏：左侧带编号的导航 + 内容区 + 右侧常驻的助手对话。

import { api } from "./api.js";
import { sweepCharts } from "./cards.js";
import { Guide } from "./guide.js";
import { brandMark, enter, fill, h, icon, readPref, reducedMotion, writePref } from "./ui.js";
import { EDITION } from "./whatsnew.js";
import { BacktestView } from "./views/backtest.js";
import { ChatView } from "./views/chat.js";
import { MarketView } from "./views/market.js";
import { NewsView } from "./views/news.js";
import { ScreenView } from "./views/screen.js";
import { SettingsView } from "./views/settings.js";
import { WhatsNewView } from "./views/whatsnew.js";

const root = document.getElementById("app");
// 导航：[页面, 名称, 图标, 需要后端有的功能]。顺序就是编号（01 行情、02 选股……），没有的功能不显示，后面的往前补。
// 窄屏的底部导航最多 5 项（指南「Tab bars」），设置挪到各页吸顶条的右端；宽屏时助手常驻右侧，不在导航里
const TABS = [["market", "行情", "market"], ["screen", "选股", "screen", "screen"], ["backtest", "回测", "backtest"],
              ["news", "快讯", "news"], ["chat", "助手", "chat"]];
const wide = window.matchMedia("(min-width: 1360px)");     // 与样式表里常驻对话的断点一致
const SEEN_KEY = "sa-whatsnew";                            // 看过的那一期新功能

const app = {
  status: null,
  features: new Set(),        // /api/status 的 features：后端已经有的功能（选股 screen、策略信号 signals），没有就当空
  guide: null,
  go(hash) { location.hash = hash; },
  has(feature) { return app.features.has(feature); },
  /** 新功能页看过了：导航上的小点消失。存不了（隐私模式）时这次打开期间也不再显示。 */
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
  /** 内容区的宽度，和样式表里容器断点（@container stage）量的是同一个东西：不含左右内边距（刘海屏横屏时的安全区）。 */
  stageWidth() {
    if (!stage) return window.innerWidth;
    const cs = getComputedStyle(stage);
    return stage.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  },
  /** AI 接口在设置页里接上或断开了：更新状态，并让助手页跟着变（不用刷新页面）。 */
  setAgent(agent) {
    app.status.agent = agent;
    if (views) views.chat.onAgentChange();
  },
  ask(text) {
    views.chat.ask(text);
    if (!wide.matches) location.hash = "#/chat";
  },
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
};
let views = null;
let shell = null;
let stage = null;
let dock = null;
let current = null;
let currentName = "";
let numbers = new Map();      // 页面 -> 导航里的编号 "01"
let seenNow = false;
let updateScrollState = () => {};

/** 根元素上标出新功能看过没有，样式表据此在设置入口上显示小点。 */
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
    brandMark(), h("h1", {}, "看盘助手"), h("p", {}, "这台设备第一次访问，需要输入启动服务时设置的访问口令。"),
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

function renderShell() {
  app.features = new Set((app.status && app.status.features) || []);
  const tabs = TABS.filter(([, , , need]) => !need || app.has(need));
  numbers = new Map(tabs.map(([name], i) => [name, String(i + 1).padStart(2, "0")]));
  app.guide = new Guide(app);
  views = { chat: new ChatView(app), market: new MarketView(app), backtest: new BacktestView(app),
            news: new NewsView(app), settings: new SettingsView(app), whatsnew: new WhatsNewView(app) };
  if (app.has("screen")) views.screen = new ScreenView(app);
  markWhatsNew();
  stage = h("main", { class: "stage", id: "stage" });
  dock = h("aside", { class: "dock", "aria-label": "助手" });
  // 窄屏：图标 + 名称，图标包在 .nav-ic 里，当前页的图标后面垫着圆角底；宽屏：等宽编号 + 名称（样式见 app.css）
  const navItem = (name, label, ic, plain) => h("a", { class: `nav-item${plain ? " nav-plain" : ""}`, href: `#/${name}`, dataset: { tab: name } },
    h("span", { class: "nav-ic" }, icon(ic)),
    plain ? null : h("span", { class: "nav-num", "aria-hidden": "true" }, numbers.get(name)),
    h("span", {}, label),
    plain ? h("i", { class: "dot", "aria-hidden": "true" }) : null);
  const nav = h("nav", { class: "nav", "aria-label": "主导航" },
    h("a", { class: "nav-brand", href: "#/market", "aria-label": "看盘助手" }, brandMark("")),
    ...tabs.map(([name, label, ic]) => navItem(name, label, ic)),
    h("span", { class: "nav-spacer" }),
    navItem("settings", "设置", "settings", true));
  shell = h("div", { class: "shell" }, nav, stage, dock);
  fill(root, shell);
  window.addEventListener("hashchange", route);
  wide.addEventListener("change", route);
  window.addEventListener("themechange", retheme);
  watchStageWidth();
  watchStageScroll();
  route();
  if ("serviceWorker" in navigator && (location.protocol === "https:" || ["localhost", "127.0.0.1"].includes(location.hostname))) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

function parseHash() {
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  let arg = null;
  try { arg = parts[1] ? decodeURIComponent(parts.slice(1).join("/")) : null; } catch (e) { arg = null; }
  return { name: parts[0], arg };
}

function route() {
  if (!shell) return;
  let { name, arg } = parseHash();
  const docked = wide.matches;
  shell.classList.toggle("docked", docked);
  if (!views[name]) { name = docked ? "market" : (app.status.agent && app.status.agent.ready ? "chat" : "market"); arg = null; }
  if (name === "chat" && docked) { name = "market"; arg = null; }

  // 助手对话：宽屏时常驻右侧，窄屏时作为一个独立页面
  if (docked) {
    if (views.chat.el.parentNode !== dock) fill(dock, views.chat.el);
    views.chat.ensureLoaded();
  }
  const view = views[name];
  if (current && current !== view && current.hide) current.hide();
  stage.dataset.view = name;
  if (name === "chat") {
    if (views.chat.el.parentNode !== stage) fill(stage, views.chat.el);
    views.chat.ensureLoaded();
    views.chat.toBottom();
  } else {
    if (stage.firstChild !== view.el) fill(stage, view.el);
    const num = view.el.querySelector(".page-num");
    if (num) num.textContent = numbers.get(name) || "";
    view.show(arg, currentName !== name);      // 第二个参数：是不是刚从别的页面切过来（行情页据此决定要不要放列表⇄详情的过渡）
  }
  if (currentName !== name) {
    stage.scrollTop = 0;
    enter(name === "chat" ? views.chat.el : view.el);      // 换页面：新页面淡入、略微上浮
  }
  current = view;
  currentName = name;
  updateScrollState();
  for (const a of shell.querySelectorAll(".nav-item")) {
    if (a.dataset.tab === name) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  sweepCharts();
}

/** 内容区宽度跨过行情页双栏的断点（转动平板、拖动窗口）时，重新安排行情页：变宽了在右侧补上详情。
 *  只管行情页：别的页面的 show() 会重画整页（比如设置页），转一下屏就丢掉正在填的内容。 */
function watchStageWidth() {
  if (!("ResizeObserver" in window)) return;
  let twoCols = null;
  new ResizeObserver(() => {
    const now = app.stageWidth() >= 860;           // 与 market.js、app.css 里的双栏断点一致
    if (twoCols !== null && now !== twoCols && currentName === "market") route();
    twoCols = now;
  }).observe(stage);
}

/** 内容区滚动时：滚离顶端就加 is-scrolled（窄屏个股详情的吸顶头部据此出现细线）；页面的大标题整个滚到吸顶条下面后
 *  加 is-titled，吸顶条里淡入小标题、底边出现细线（样式见 app.css「标题区」）。只读位置、只在变了时改类名。 */
function watchStageScroll() {
  let scrolled = false;
  let titled = false;
  updateScrollState = () => {
    const now = stage.scrollTop > 2;
    if (now !== scrolled) {
      scrolled = now;
      stage.classList.toggle("is-scrolled", now);
    }
    const el = current && current.el;
    const title = el && el.querySelector(".page-title");
    const bar = el && el.querySelector(".view-head");
    const under = Boolean(now && title && bar && title.offsetParent && bar.offsetParent
      && title.getBoundingClientRect().bottom <= bar.getBoundingClientRect().bottom);
    if (under !== titled) {
      titled = under;
      stage.classList.toggle("is-titled", under);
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
 *  kb-open，样式表据此收起底部导航。iPhone 版 App 的外壳在键盘弹出时把网页视图缩到键盘上沿，效果一样；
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
  if (m.symbol && m.el.isConnected) { const s = m.symbol; m.symbol = null; m.openDetail(s); }
  const b = views.backtest;
  if (b.shownId && b.el.isConnected) b.openArtifact(b.shownId);
  const c = views.chat;
  if (c.convId && !c.running && c.el.isConnected) c.open(c.convId);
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
