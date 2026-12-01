// 入口：登录检查、整体布局、页面切换。
// 手机：底部标签栏，一屏一个页面；宽屏：左侧导航 + 内容区 + 右侧常驻的助手对话。

import { api } from "./api.js";
import { sweepCharts } from "./cards.js";
import { brandMark, enter, fill, h, icon, reducedMotion } from "./ui.js";
import { BacktestView } from "./views/backtest.js";
import { ChatView } from "./views/chat.js";
import { MarketView } from "./views/market.js";
import { NewsView } from "./views/news.js";
import { SettingsView } from "./views/settings.js";

const root = document.getElementById("app");
const TABS = [["chat", "助手", "chat"], ["market", "行情", "market"], ["backtest", "回测", "backtest"], ["news", "快讯", "news"]];
const wide = window.matchMedia("(min-width: 1360px)");     // 与样式表里常驻对话的断点一致

const app = {
  status: null,
  go(hash) { location.hash = hash; },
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
  backtestSymbol(symbol, name) {
    views.backtest.prefill(symbol, `${name} ${symbol}`);
    location.hash = "#/backtest";
  },
};
let views = null;
let shell = null;
let stage = null;
let dock = null;
let current = null;
let currentName = "";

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
  views = { chat: new ChatView(app), market: new MarketView(app), backtest: new BacktestView(app),
            news: new NewsView(app), settings: new SettingsView(app) };
  stage = h("main", { class: "stage", id: "stage" });
  dock = h("aside", { class: "dock", "aria-label": "助手" });
  // 图标包在 .nav-ic 里：当前页的图标后面垫着圆角底（样式见 app.css）
  const navItem = (name, label, ic) => h("a", { class: "nav-item", href: `#/${name}`, dataset: { tab: name } },
    h("span", { class: "nav-ic" }, icon(ic)), h("span", {}, label));
  const nav = h("nav", { class: "nav", "aria-label": "主导航" },
    h("a", { class: "nav-brand", href: "#/market", "aria-label": "看盘助手" }, brandMark("")),
    ...TABS.map(([name, label, ic]) => navItem(name, label, ic)),
    h("span", { class: "nav-spacer" }),
    navItem("settings", "设置", "settings"));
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
    view.show(arg, currentName !== name);      // 第二个参数：是不是刚从别的页面切过来（行情页据此决定要不要放列表⇄详情的过渡）
  }
  if (currentName !== name) {
    stage.scrollTop = 0;
    enter(name === "chat" ? views.chat.el : view.el);      // 换页面：新页面淡入、略微上浮
  }
  current = view;
  currentName = name;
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

/** 内容滚到吸顶的标题栏下面时，给内容区加上 is-scrolled，标题栏底边出现一条细线（样式见 app.css 的 .view-head）。 */
function watchStageScroll() {
  let scrolled = false;
  stage.addEventListener("scroll", () => {
    const now = stage.scrollTop > 2;
    if (now !== scrolled) {
      scrolled = now;
      stage.classList.toggle("is-scrolled", now);
    }
  }, { passive: true });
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
