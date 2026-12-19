// 界面小工具：创建节点、格式化数字、图标、提示条、浮层、菜单，以及各页共用的面板头、脚注、名词解释、空状态、目录。
// 所有来自接口的文字都用 textContent 写入（h() 的字符串子节点就是文本节点），不拼 HTML。

import { TERMS } from "./glossary.js";

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "style" && typeof v === "object") {
      // 自定义属性（--i 这种）要用 setProperty，直接赋值不生效
      for (const [p, x] of Object.entries(v)) { if (p.startsWith("--")) el.style.setProperty(p, x); else el.style[p] = x; }
    }
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, String(v));
  }
  append(el, children);
  return el;
}

export function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

/** 替换全部子节点。和原生 replaceChildren 不同：忽略 null / false，字符串按文本处理。 */
export function fill(el, ...children) {
  el.replaceChildren();
  return append(el, children);
}

/** 就地重画一块长内容（选股结果、回测结果）：换的那一下先按原来的高度撑住。WebKit（Safari、Mac 版和 iPhone 版的窗口）
 *  在清空子节点的那一刻就按清空后的高度收拢外层滚动区的位置（里面有横向滚动、吸附单元格的表格时会这样），
 *  重画完人被弹回上面去；Chromium 不会。2026-12-03 在离屏 WKWebView 里量到：不撑住时从 1500 跳到 419，撑住时不动。 */
export function swap(el, ...children) {
  el.style.minHeight = `${el.offsetHeight}px`;
  fill(el, ...children);
  el.style.minHeight = "";
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

// ------------------------------------------------------------------ 图标 ----
const ICONS = {
  chat: "M4 5.5h16v10.5h-8l-4.5 3.5v-3.5H4z",
  market: "M6 4v3M6 13v4M4.5 7h3v6h-3zM12 6v4M12 16v3M10.5 10h3v6h-3zM18 3v3M18 11v3M16.5 6h3v5h-3z",
  backtest: "M4 19h16M5.5 15.5l4-4.5 3.5 3 5.5-7M18.5 7h-3.2M18.5 7v3.2",
  news: "M5 5h11v14H5zM16 9h3v8.5a1.5 1.5 0 0 1-3 0M8 9h5M8 12.5h5M8 16h3",
  settings: "M12 9.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 0 0 0-5.6zM19 12l1.6-1.2-1.5-2.6-1.9.7-1.4-.8-.3-2h-3l-.3 2-1.4.8-1.9-.7-1.5 2.6L5 12l-1.6 1.2 1.5 2.6 1.9-.7 1.4.8.3 2h3l.3-2 1.4-.8 1.9.7 1.5-2.6z",
  list: "M5 7h14M5 12h14M5 17h9",
  plus: "M12 5v14M5 12h14",
  minus: "M5 12h14",
  send: "M12 19V5M6 11l6-6 6 6",
  stop: "M7 7h10v10H7z",
  back: "M14.5 5.5L8 12l6.5 6.5",
  search: "M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM15.5 15.5L20 20",
  close: "M6 6l12 12M18 6L6 18",
  check: "M5 12.5l4.5 4.5L19 7.5",
  alert: "M12 4l9 15.5H3zM12 10v4.5M12 17.2v.3",
  trash: "M5 7h14M9.5 7V5h5v2M7 7l.8 12h8.4L17 7",
  star: "M12 4l2.4 5.2 5.6.7-4.1 3.9 1 5.6-4.9-2.8-4.9 2.8 1-5.6L4 9.9l5.6-.7z",
  external: "M10 5H5v14h14v-5M13 5h6v6M19 5l-8 8",
  screen: "M4 5h16l-6 7.5V18l-4 2v-7.5z",          // 选股：漏斗
  forward: "M9.5 5.5L16 12l-6.5 6.5",
  // 2026-12-08 终端版加的，同一个 24 网格、1.7 线宽、圆头圆角
  pa: "M8 3.5v3M8 15.5v5M6 6.5h4v9H6zM16 6v4M16 16v3M14 10h4v6h-4zM2.5 12.5h3.5M10 12.5h4M18 12.5h3.5",   // 价格行为：两根 K 线和一条关键位
  chevron: "M7 10l5 5 5-5",
  copy: "M9 9h10v10H9zM5 15V5h10",
  history: "M12 7.5V12l3 2M4.5 12a7.5 7.5 0 1 0 2.2-5.3M4.5 4.5v3h3",
  theme: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 4v16M12 8h3.5M12 12h4.5M12 16h3.5",
  updown: "M8 18V6M5 9l3-3 3 3M16 6v12M13 15l3 3 3-3",
  link: "M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1 1M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1-1",
  spark: "M12 3.5v4M12 16.5v4M3.5 12h4M16.5 12h4M6 6l2.6 2.6M15.4 15.4L18 18M18 6l-2.6 2.6M8.6 15.4L6 18",
  flag: "M6 20.5V4M6 4.5h11.5l-2.5 4 2.5 4H6",
  panel: "M4 5h16v14H4zM14.5 5v14",
  plug: "M9 3.5v4M15 3.5v4M7 7.5h10v3.5a5 5 0 0 1-10 0zM12 16v4.5",
  more: "M6 12h.01M12 12h.01M18 12h.01",
  chart: "M7 4v3M7 14v5M5.5 7h3v7h-3zM11 18.5a1.5 1.5 0 1 0 3 0 1.5 1.5 0 1 0-3 0M18 9.5a1.5 1.5 0 1 0 3 0 1.5 1.5 0 1 0-3 0M13.4 17.3l5.2-6.6",   // 图表工作台：一根 K 线和一条画的线
  pulse: "M3.5 12.5h4l2.5-6.5 4 12 2.5-5.5h4",                                // 盘面：一段起伏的折线
  review: "M6 5.5h12V20H6zM9.5 3.5h5v3.5h-5zM9 13.2l2.2 2.2L15 11.2",          // 复盘：夹板上打了勾
  board: "M4 4.5h16v15H4zM11.5 4.5v15M11.5 11h8.5M4 14h7.5",                  // 看板：大小不一的几块
  quant: "M9.5 3.5h5M10.5 3.5v5.6L5.3 18.2a1.5 1.5 0 0 0 1.3 2.3h10.8a1.5 1.5 0 0 0 1.3-2.3L13.5 9.1V3.5M7.4 14.5h9.2",   // 研究：一只烧瓶
  // 2026-12-09 工作区（面板拼接）加的，同上
  maximize: "M4.5 9V4.5H9M15 4.5h4.5V9M19.5 15v4.5H15M9 19.5H4.5V15",       // 四个角往外
  restore: "M9 4.5V9H4.5M15 4.5V9h4.5M19.5 15H15v4.5M9 19.5V15H4.5",        // 四个角往里
  "split-right": "M4 5h16v14H4zM12 5v14",
  "split-down": "M4 5h16v14H4zM4 12h16",
  pencil: "M5 19l1-4L15.5 5.5a2.1 2.1 0 0 1 3 3L9 18z",
  save: "M5 5h11l3 3v11H5zM8.5 5v4h6V5M8 19v-5h8v5",
  // 2026-12-09 从文件装的模块的默认图标（清单里的图标名不在这张表里时用它；Talyx 的默认是 blocks，意思一样）：三块方的加一块转了 45° 的
  module: "M4 4h6v6H4zM4 14h6v6H4zM14 14h6v6h-6zM17 3l4 4-4 4-4-4z",
};

/** 图标表里有没有这个名字（从文件装的模块的清单里写的图标名只认表里有的；用 hasOwnProperty，"constructor" 这种不算）。 */
export const hasIcon = (name) => typeof name === "string" && Object.prototype.hasOwnProperty.call(ICONS, name);

export function icon(name, extra = {}) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", extra.width || "1.7");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", ICONS[name] || "");
  svg.append(path);
  return svg;
}

/** 品牌标记：三根 K 线（两根空心阳线、一根实心阴线）。 */
export function brandMark(cls = "mark") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 32 32");
  svg.setAttribute("class", cls);
  svg.setAttribute("aria-hidden", "true");
  const parts = [
    ["path", { d: "M8 13v3M8 24v3", stroke: "var(--up)", "stroke-width": 1.6 }],
    ["rect", { x: 5.2, y: 16, width: 5.6, height: 8, fill: "none", stroke: "var(--up)", "stroke-width": 1.6 }],
    ["path", { d: "M16 4v4M16 19v4", stroke: "var(--up)", "stroke-width": 1.6 }],
    ["rect", { x: 13.2, y: 8, width: 5.6, height: 11, fill: "none", stroke: "var(--up)", "stroke-width": 1.6 }],
    ["path", { d: "M24 7v3M24 18v4", stroke: "var(--down)", "stroke-width": 1.6 }],
    ["rect", { x: 21.2, y: 10, width: 5.6, height: 8, fill: "var(--down)", stroke: "var(--down)", "stroke-width": 1.6 }],
  ];
  for (const [tag, attrs] of parts) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    svg.append(node);
  }
  return svg;
}

// ---------------------------------------------------------------- 格式化 ----
export function isNum(v) {
  return typeof v === "number" && Number.isFinite(v);
}

/** 价格：默认 2 位小数，第 3 位不是 0 时显示 3 位（ETF、部分港股）。按行情软件的习惯不加千分位。 */
export function fmtPrice(v, digits) {
  if (!isNum(v)) return "--";
  let d = digits;
  if (d === undefined) d = Math.round(v * 1000) !== Math.round(v * 100) * 10 ? 3 : 2;
  return v.toFixed(d);
}

export function fmtNum(v, digits = 2) {
  if (!isNum(v)) return "--";
  return v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function fmtPct(v, digits = 2) {
  if (!isNum(v)) return "--";
  return (v > 0 ? "+" : "") + v.toFixed(digits) + "%";
}

export function fmtSigned(v, digits = 2) {
  if (!isNum(v)) return "--";
  return (v > 0 ? "+" : "") + fmtPrice(v, digits);
}

export function dirClass(v) {
  if (!isNum(v) || v === 0) return "flat";
  return v > 0 ? "up" : "down";
}

/** 大数字用中文单位：万 / 亿 / 万亿。 */
export function fmtBig(v, digits = 2) {
  if (!isNum(v)) return "--";
  const a = Math.abs(v);
  if (a >= 1e12) return (v / 1e12).toFixed(digits) + "万亿";
  if (a >= 1e8) return (v / 1e8).toFixed(digits) + "亿";
  if (a >= 1e4) return (v / 1e4).toFixed(digits) + "万";
  return v.toFixed(0);
}

const CURRENCY = { CNY: "元", HKD: "港元", USD: "美元" };
export const currencyName = (c) => CURRENCY[c] || c || "";
export const MARKET_NAME = { CN: "A股", HK: "港股", US: "美股" };

/** 行情时间戳（ISO，带时区）显示成"11-20 16:14"；美股注明美东时间。 */
export function fmtQuoteTime(iso, market) {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso);
  if (!m) return "";
  return `${m[2]}-${m[3]} ${m[4]}:${m[5]}${market === "US" ? " 美东" : ""}`;
}

export function fmtAgo(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 60) return "刚刚";
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, "0")}`;
}

export function debounce(fn, ms) {
  let t;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

// ------------------------------------------------------------------ 动效 ----
// 动效只回应操作（换页、切换、展开、浮层进出）和数据变化（价格跳动、新快讯），样式见 app.css。
// 系统设置了"减少动态效果"时，样式表把 CSS 动画压成一瞬间；这里用 JS 放的动画（Web Animations）要自己判断、直接跳过。

const reduceMotionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
export const reducedMotion = () => reduceMotionQuery.matches;

const EASE_OUT = "cubic-bezier(.22, 1, .36, 1)";      // 同 app.css 的 --ease（Talyx 的 --tx-ease）
const ENTRANCES = {
  view: [{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }],     // 换到另一个页面
  push: [{ opacity: 0, transform: "translateX(24px)" }, { opacity: 1, transform: "none" }],    // 窄屏：从列表进到详情
  pop: [{ opacity: 0, transform: "translateX(-16px)" }, { opacity: 1, transform: "none" }],    // 窄屏：从详情回到列表
};

/** 元素进场：淡入并略微移动到位。不改变布局，放完就恢复原样。 */
export function enter(el, kind = "view", duration = 280) {      // 280 = app.css 的 --slow
  if (!el || !el.animate || reducedMotion()) return;
  el.animate(ENTRANCES[kind], { duration, easing: EASE_OUT });
}

/** 淡入（图表画好时）。from 是起始的不透明度：重新取数时图表已经调暗，从调暗的程度接着亮起来。 */
export function fadeIn(el, from = 0, duration = 320) {
  if (!el || !el.animate || reducedMotion()) return;
  el.animate([{ opacity: from }, { opacity: 1 }], { duration, easing: EASE_OUT });
}

/** 先放离场动画（样式表里 cls 对应的那段），放完再移除。 */
export function leave(el, cls = "leaving", ms = 200) {
  if (!el || !el.isConnected) return;
  if (reducedMotion()) { el.remove(); return; }
  el.classList.add(cls);
  setTimeout(() => el.remove(), ms);
}

/** 把一行收起来（高度和透明度一起变到 0），返回放完的 Promise。看不见（不在页面上、被隐藏）的直接跳过。
 *  内边距、边框、上下外边距也一起收到 0：只收高度的话最后还剩它们（border-box 的高度收不到内边距以下），
 *  放完移除那一下，下面的内容会一帧跳上去（「从这里开始」那块是 18 + 24 = 42px，在 Edge 里逐帧量到的）。 */
const COLLAPSED = ["paddingTop", "paddingBottom", "borderTopWidth", "borderBottomWidth", "marginTop", "marginBottom"];
export function collapse(el, duration = 220) {
  if (!el || !el.animate || reducedMotion() || !el.offsetHeight) return Promise.resolve();
  const cs = getComputedStyle(el);
  const from = { height: `${el.offsetHeight}px`, opacity: 1 };
  const to = { height: "0px", opacity: 0 };
  for (const p of COLLAPSED) { from[p] = cs[p]; to[p] = "0px"; }
  el.style.overflow = "hidden";
  return el.animate([from, to], { duration, easing: "cubic-bezier(.4, 0, .2, 1)", fill: "forwards" }).finished.catch(() => {});
}

/** 选中项底下的滑块：分段选择的白底、标签页的下划线。量出选中那一项的位置和宽度交给样式表（--mark-x / --mark-w），
 *  换选中项时滑过去。返回 place()，选中项变了就调一次。还没排版（不在页面上、被隐藏）时量不到，等它有了尺寸再放；
 *  第一次就位不滑，之后才加上过渡（data-marked）。 */
export function slideMark(box, isOn) {
  const mark = h("span", { class: "sel-mark", "aria-hidden": "true" });
  box.prepend(mark);
  const place = () => {
    const on = [...box.children].find((c) => c !== mark && isOn(c));
    if (!on || !on.offsetWidth) return;
    box.style.setProperty("--mark-x", `${on.offsetLeft}px`);
    box.style.setProperty("--mark-w", `${on.offsetWidth}px`);
    if (!box.dataset.marked) requestAnimationFrame(() => { box.dataset.marked = "1"; });
  };
  if ("ResizeObserver" in window) new ResizeObserver(() => place()).observe(box);
  return place;
}

/** 横向滚动的条：哪一头还有内容没露出来，就标在 data-fade 上（"l"、"r" 或 "l r"），样式表据此让那一头淡出。
 *  返回 update()，换了内容后调一次（内容变宽不会触发 ResizeObserver）。 */
export function edgeFade(scroller) {
  const update = () => {
    const max = scroller.scrollWidth - scroller.clientWidth;
    const v = [scroller.scrollLeft > 2 ? "l" : "", scroller.scrollLeft < max - 2 ? "r" : ""].filter(Boolean).join(" ");
    if ((scroller.dataset.fade || "") !== v) scroller.dataset.fade = v;
  };
  scroller.addEventListener("scroll", update, { passive: true });
  if ("ResizeObserver" in window) new ResizeObserver(update).observe(scroller);
  return update;
}

// ------------------------------------------------------------------ 骨架 ----
const bar = (width, height) => h("span", { class: "skel", style: { width, height } });
const repeat = (n, make) => Array.from({ length: n }, make);
const SKELETONS = {
  strip: () => repeat(5, () => h("div", { class: "index-tile" }, bar("48px", "13px"), bar("78px", "19px"), bar("92px", "13px"))),
  rows: () => repeat(5, () => h("div", { class: "qt-row" },
    h("div", { class: "qt-name" }, bar("66px", "15px"), bar("52px", "11px")), bar("62px", "18px"), bar("74px", "26px"))),
  detail: () => [
    h("div", { class: "skel-head" }, bar("120px", "24px"), bar("72px", "14px")),
    bar("170px", "38px"),
    h("div", { class: "facts" }, ...repeat(6, () => bar("100%", "16px"))),
    h("div", { class: "panel skel-chart" }, bar("100%", "100%")),
  ],
  feed: () => repeat(6, () => h("div", { class: "feed-item" }, bar("36px", "14px"),
    h("div", {}, bar("72%", "16px"), bar("100%", "12px"), bar("56%", "12px")))),
  chart: () => [bar("100%", "100%")],
};

/** 骨架占位：照真实内容的样子先占好位置，数据回来时版面不跳。kind：strip / rows / detail / feed / chart。 */
export function skeleton(kind) {
  return h("div", { class: `skeleton skeleton-${kind}`, role: "status", "aria-label": "加载中" }, ...SKELETONS[kind]());
}

// ------------------------------------------------------------- iPhone 版 ----
/** 在 iPhone 版 App 里：外壳在页面载入前放了 window.kanpanShell（见 ios/App/PageController.swift）。网页、电脑版里是 false。 */
export const inApp = Boolean(window.kanpanShell);

/** App 里轻震一下（外壳用系统的触感反馈播放，系统设置里关了「系统触感反馈」就不震；网页、电脑版里什么也不做）。
 *  kind："light" 加减自选；"success" / "error" 回测、对比、寻优、强化学习做完 / 失败。依据见 docs/mobile-ux.md 第 5 条。 */
export function haptic(kind) {
  try { window.webkit.messageHandlers.kanpan.postMessage({ haptic: kind }); } catch (e) { /* 不在 App 里 */ }
}

// ------------------------------------------------------------ 提示与浮层 ----
let toastTimer;
export function toast(message) {
  document.querySelector(".toast")?.remove();
  const el = h("div", { class: "toast", role: "status" }, message);
  document.body.append(el);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => leave(el), 2600);
}

export function openSheet(title, body) {
  const opener = document.activeElement;
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    document.removeEventListener("keydown", onKey);
    leave(overlay, "closing", 200);                      // 放完收起的动画再移除
    if (opener && opener.isConnected && opener.focus) opener.focus({ preventScroll: true });   // 焦点还给打开它的按钮
  };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  const overlay = h("div", { class: "overlay", onClick: (e) => { if (e.target === overlay) close(); } },
    h("div", { class: "sheet", role: "dialog", "aria-modal": "true", "aria-label": title },
      h("div", { class: "sheet-head" }, h("h2", {}, title),
        h("button", { class: "icon-btn", "aria-label": "关闭", onClick: close }, icon("close"))),
      h("div", { class: "sheet-body" }, body)));
  document.body.append(overlay);
  document.addEventListener("keydown", onKey);
  overlay.querySelector("button, input, a")?.focus();
  return close;
}

export function loading(text = "加载中") {
  return h("div", { class: "loading" }, h("span", { class: "spinner" }), text);
}

export function errorBox(message, onRetry) {
  return h("div", { class: "error-box", role: "alert" }, message,
    onRetry ? h("div", {}, h("button", { class: "btn btn-line btn-small", onClick: onRetry }, "重试")) : null);
}

/** 分段选择：返回 {el, set(value)}。选中的白底是一块滑块，换选项时滑过去。
 *  options 的每项是 [值, 文字]，或者 [值, 文字, { disabled: true, why: "为什么不能选" }]：不能选的项变灰（aria-disabled，
 *  还能聚焦），鼠标放上去说为什么，点了也只出那句话（触屏没有悬停）。 */
export function segmented(options, value, onChange, label) {
  const el = h("div", { class: "seg", role: "group", "aria-label": label || null });
  const buttons = options.map(([val, text, opt = {}]) => {
    const b = h("button", { type: "button", "aria-pressed": String(val === value), "aria-disabled": opt.disabled ? "true" : null,
      title: opt.disabled && opt.why ? opt.why : null, onClick: () => {
      if (opt.disabled) { if (opt.why) toast(opt.why); return; }
      if (b.getAttribute("aria-pressed") === "true") return;
      set(val);
      onChange(val);
    } }, text);
    b.dataset.value = val;
    el.append(b);
    return b;
  });
  const place = slideMark(el, (b) => b.getAttribute("aria-pressed") === "true");
  function set(val) {
    for (const b of buttons) b.setAttribute("aria-pressed", String(b.dataset.value === String(val)));
    place();
  }
  return { el, set };
}

// ---------------------------------------------------------------- 本机设置 ----
/** 读本机的页面设置（localStorage）。隐私模式等读不了的时候返回 fallback，不报错。 */
export function readPref(key, fallback = null) {
  try {
    const v = localStorage.getItem(key);
    return v === null ? fallback : v;
  } catch (e) {
    return fallback;
  }
}

/** 写本机的页面设置；value 为 null 时删掉。存不了的时候返回 false，不报错。 */
export function writePref(key, value) {
  try {
    if (value === null || value === undefined) localStorage.removeItem(key);
    else localStorage.setItem(key, String(value));
    return true;
  } catch (e) {
    return false;
  }
}

// ---------------------------------------------------------------- 面板头 ----
/** 每页顶上的面板头（样式见 app.css「视图」）：标题 + 一句话的状态，右边是这一页一直要用的工具和主操作。
 *  照 Talyx 的面板头（标题 15~19px、紧凑），不吸顶：顶栏是全局的，面板头和内容一起滚。
 *  tools：一直要用的控件（搜索框）；actions：主操作；tabs：这一页里再分的几页（tabRow 的 el），排在标题下面一行，
 *  橙色下划线压在面板头的底线上。intro 是面板头下面的一段（开场白），空着不占地方。返回 { bar, intro, setStatus(...) }。 */
export function pageHead({ title, tools = [], status = null, actions = [], tabs = null }) {
  const statusEl = h("p", { class: "page-status" });
  const bar = h("header", { class: `view-head${tabs ? " has-tabs" : ""}` },
    h("div", { class: "head-text" }, h("h1", { class: "page-title" }, title), statusEl),
    tools.length ? h("div", { class: "head-tools" }, ...tools) : null,
    actions.length ? h("div", { class: "page-actions" }, ...actions) : null,
    tabs);
  const intro = h("div", { class: "page-intro" });
  const setStatus = (...parts) => { fill(statusEl, ...parts); statusEl.hidden = !statusEl.textContent.trim(); };
  setStatus(status);
  return { bar, intro, setStatus };
}

/** 一行标签页（Talyx 的面板标签行：36 高，当前项一条橙色下划线，滑过去）：模块里再分的几页、详情里的几栏。
 *  返回 { el, set(value) }，用法和 segmented 一样（set 只改样子，不调 onChange）。
 *  键盘照 WAI-ARIA 的标签页：只有当前项在 Tab 键的顺序里，←→ 换到相邻的一项并切过去。 */
export function tabRow(options, value, onChange, label) {
  const el = h("div", { class: "tabs", role: "tablist", "aria-label": label || null });
  const buttons = options.map(([val, text]) => {
    const b = h("button", { type: "button", role: "tab", "aria-selected": String(val === value), tabindex: val === value ? "0" : "-1",
      onClick: () => pick(val) }, text);
    b.dataset.value = val;
    el.append(b);
    return b;
  });
  const place = slideMark(el, (b) => b.getAttribute("aria-selected") === "true");
  const current = () => (buttons.find((b) => b.getAttribute("aria-selected") === "true") || {}).dataset?.value;
  function set(val) {
    for (const b of buttons) {
      const on = b.dataset.value === String(val);
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
    }
    place();
  }
  function pick(val) {
    if (current() === String(val)) return;
    set(val);
    onChange(val);
  }
  el.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const i = buttons.findIndex((b) => b.dataset.value === current());
    const next = buttons[(i + (e.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length];
    e.preventDefault();
    next.focus();
    pick(next.dataset.value);
  });
  return { el, set };
}

// ------------------------------------------------------------------ 菜单 ----
let menuOpen = null;            // { el, anchor, close }

/** 下拉菜单（样式见 app.css「下拉菜单」）：开在 anchor 下面（放不下就放上面），左右不出屏幕。
 *  items 的每一项（假值跳过）：
 *    { label, icon, current, hint, onClick }   hint 是右边灰色的快捷键说明
 *    { ..., disabled: true, why }              做不了的：变灰但还能用键盘走到，鼠标放上去、点一下都说为什么（不留死胡同）
 *    { ..., confirm: "再点一下删除" }          回不了头的：第一下只把字换成这句、菜单不收，3 秒内再点一下才做
 *    { ..., title }                            鼠标提示（做不了的项用 why）
 *    { ..., clip: true }                       字一行放不下就省略，菜单不跟着变宽（名字是别人起的、可能很长时用，全文放进 title）
 *    { separator: true }                       分隔线
 *  点一项、点外面、按 Esc 都会收起；焦点进第一个能用的项，收起时还给 anchor。 */
export function openMenu(anchor, items, label = "菜单") {
  if (menuOpen && menuOpen.anchor === anchor) { menuOpen.close(); return null; }
  if (menuOpen) menuOpen.close();
  const itemEl = (it) => {
    if (it.separator) return h("div", { class: "menu-sep", role: "separator" });
    const text = h("span", { class: "menu-label" }, it.label);
    const btn = h("button", { class: it.clip ? "menu-item is-clip" : "menu-item", type: "button", role: "menuitem",
      "aria-current": it.current ? "page" : null, "aria-disabled": it.disabled ? "true" : null,
      title: it.disabled && it.why ? it.why : it.title || null },
    it.icon ? icon(it.icon) : null, text, it.hint ? h("kbd", { class: "menu-hint" }, it.hint) : null);
    btn.addEventListener("click", () => {
      if (it.disabled) { if (it.why) toast(it.why); return; }
      if (it.confirm && btn.dataset.armed !== "true") {
        btn.dataset.armed = "true";
        text.textContent = it.confirm;
        setTimeout(() => { if (btn.isConnected) { btn.dataset.armed = ""; text.textContent = it.label; } }, 3000);
        return;
      }
      close(false);
      it.onClick();
    });
    return btn;
  };
  const el = h("div", { class: "menu", role: "menu", "aria-label": label }, ...items.filter(Boolean).map(itemEl));
  const close = (focusBack = true) => {
    if (!menuOpen || menuOpen.el !== el) return;
    menuOpen = null;
    anchor.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    document.removeEventListener("keydown", onKey, true);
    window.removeEventListener("resize", onResize);
    leave(el, "leaving", 120);
    if (focusBack && anchor.isConnected) anchor.focus({ preventScroll: true });
  };
  const outside = (e) => { if (!el.contains(e.target) && !anchor.contains(e.target)) close(false); };
  const onResize = () => close(false);
  const onKey = (e) => {
    const list = [...el.querySelectorAll(".menu-item")];
    const i = list.indexOf(document.activeElement);
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); list[(i + 1) % list.length].focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); list[(i - 1 + list.length) % list.length].focus(); }
    else if (e.key === "Home") { e.preventDefault(); list[0].focus(); }
    else if (e.key === "End") { e.preventDefault(); list[list.length - 1].focus(); }
    else if (e.key === "Tab") close(false);
  };
  document.body.append(el);
  const r = anchor.getBoundingClientRect();
  const vw = document.documentElement.clientWidth;
  const vh = document.documentElement.clientHeight;
  el.style.left = `${Math.max(8, Math.min(r.left, vw - el.offsetWidth - 8))}px`;
  const below = r.bottom + 4 + el.offsetHeight <= vh - 8;
  el.style.top = `${below ? r.bottom + 4 : Math.max(8, r.top - 4 - el.offsetHeight)}px`;
  anchor.setAttribute("aria-expanded", "true");
  menuOpen = { el, anchor, close };
  document.addEventListener("pointerdown", outside, true);
  document.addEventListener("keydown", onKey, true);
  window.addEventListener("resize", onResize);
  (el.querySelector(".menu-item:not([aria-disabled])") || el.querySelector(".menu-item"))?.focus({ preventScroll: true });
  return close;
}

// ------------------------------------------------------------------ 复制 ----
/** 复制一段文字到剪贴板，成功或失败都出一句提示。不在安全环境（用局域网地址打开的 http 页面）时剪贴板接口不可用，
 *  退回到选中一个临时文本框再 execCommand("copy")；还不行就提示手动复制。 */
export async function copyText(text, done = "已复制") {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      toast(done);
      return true;
    }
  } catch (e) { /* 退回到下面的办法 */ }
  const area = h("textarea", { readonly: true, style: { position: "fixed", top: "-200px", opacity: "0" } }, text);
  document.body.append(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  area.remove();
  toast(ok ? done : "复制没成功：请手动选中这段文字复制");
  return ok;
}

// ------------------------------------------------------------------ 脚注 ----
let footnoteSeq = 0;

/** 脚注：局限、口径、数据来源排在区块末尾，正文里只标 [1]（样式见 app.css「脚注」）。
 *  notes 是字符串或节点，空的跳过。返回 { list, ref(n), count }：list 是放在末尾的列表（没有注时是 null），
 *  ref(n) 是正文里的 [n]，点了滚到那条注并闪一下。 */
export function footnotes(notes) {
  const items = notes.filter((n) => n !== null && n !== undefined && n !== false && n !== "");
  const base = `fn${(footnoteSeq += 1)}`;
  const list = items.length ? h("ol", { class: "footnotes", "aria-label": "注" },
    ...items.map((n, i) => h("li", { id: `${base}-${i + 1}`, tabindex: "-1" }, h("span", { class: "fn-no" }, `[${i + 1}]`), h("div", {}, n)))) : null;
  // 过去了还能回来：注前面的 [n] 点了回到正文里最近点过的那个 [n]（像维基百科注释前的 ^）。
  // 正文里没有这个编号的（比如对话里的回测卡片只列注），[n] 就只是个编号，不做成点了没反应的按钮
  const from = new Map();
  const jump = (el) => { reveal(el); el.focus({ preventScroll: true }); };
  const ref = (n) => {
    if (!(n >= 1 && n <= items.length)) return null;
    const btn = h("button", { class: "fn-ref", type: "button", "aria-label": `看注 ${n}`,
      onClick: () => { from.set(n, btn); jump(list.children[n - 1]); } }, `[${n}]`);
    if (!from.has(n)) {
      from.set(n, btn);
      list.children[n - 1].firstChild.replaceWith(h("button", { class: "fn-no", type: "button", "aria-label": `回到正文里的 [${n}]`,
        onClick: () => { const b = from.get(n); if (b.isConnected) jump(b); } }, `[${n}]`));
    }
    return btn;
  };
  return { list, ref, count: items.length };
}

/** 把一个元素滚到看得见的地方，底色闪一下再退掉，让人知道是哪一条。 */
export function reveal(el) {
  if (!el) return;
  if (reducedMotion()) {
    // 减少动态效果时动画都关了：不滚动、不渐隐，底色直接垫上，过一会儿撤掉（变色不是运动）
    el.scrollIntoView({ block: "center" });
    el.classList.add("flash-still");
    clearTimeout(el.flashTimer);
    el.flashTimer = setTimeout(() => el.classList.remove("flash-still"), 1600);
    return;
  }
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  el.classList.remove("flash");
  void el.offsetWidth;                     // 连点两次也要重新闪
  el.classList.add("flash");
  el.addEventListener("animationend", () => el.classList.remove("flash"), { once: true });
}

// -------------------------------------------------------------- 名词解释 ----
// 鼠标停 500 毫秒才出、离开 300 毫秒才收，中间来得及把鼠标挪进卡片里。这两个数取自维基百科页面预览的源码
// （mediawiki-extensions-Popups 的 src/constants.js）。触屏和键盘：点一下开，再点一下、点别处或按 Esc 关。
// 开着浮层（openSheet）时不出悬停预览。解释的文字在 glossary.js。
const TERM_IN = 500;
const TERM_OUT = 300;
let termOpen = null;           // { btn, el }
let termTimer = 0;

function closeTerm(focusBack) {
  clearTimeout(termTimer);
  if (!termOpen) return;
  const { btn, el } = termOpen;
  termOpen = null;
  btn.setAttribute("aria-expanded", "false");
  btn.removeAttribute("aria-describedby");
  leave(el, "leaving", 120);
  if (focusBack) btn.focus();
}

/** 卡片开在词的旁边：下面放得下就放下面，否则放上面；左右不出屏幕。 */
function placeTerm(btn, el) {
  const r = btn.getBoundingClientRect();
  const vw = document.documentElement.clientWidth;
  const vh = document.documentElement.clientHeight;
  const left = Math.min(Math.max(8, r.left - 12), vw - el.offsetWidth - 8);
  const below = r.bottom + 8 + el.offsetHeight <= vh - 8 || r.top - 8 - el.offsetHeight < 8;
  el.style.left = `${Math.max(8, left)}px`;
  el.style.top = `${below ? r.bottom + 8 : r.top - 8 - el.offsetHeight}px`;
  el.dataset.side = below ? "below" : "above";
}

function openTerm(btn, key) {
  clearTimeout(termTimer);
  if (termOpen && termOpen.btn === btn) return;
  closeTerm();
  const el = h("div", { class: "term-pop", role: "tooltip", id: "term-pop" }, h("b", {}, btn.textContent), TERMS[key]);
  el.addEventListener("pointerenter", () => clearTimeout(termTimer));
  el.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") termTimer = setTimeout(closeTerm, TERM_OUT); });
  document.body.append(el);
  placeTerm(btn, el);
  btn.setAttribute("aria-expanded", "true");
  btn.setAttribute("aria-describedby", "term-pop");
  termOpen = { btn, el };
}

/** 一个可以点开解释的词（虚线下划线）。glossary.js 里没有这个词时原样返回文字。key 不给就用 label。 */
export function term(label, key = label) {
  if (!TERMS[key]) return label;
  const btn = h("button", { class: "term", type: "button", "aria-expanded": "false" }, label);
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (termOpen && termOpen.btn === btn) closeTerm();
    else openTerm(btn, key);
  });
  btn.addEventListener("pointerenter", (e) => {
    if (e.pointerType !== "mouse" || document.querySelector(".overlay")) return;
    clearTimeout(termTimer);
    if (!(termOpen && termOpen.btn === btn)) termTimer = setTimeout(() => openTerm(btn, key), TERM_IN);
  });
  btn.addEventListener("pointerleave", (e) => {
    if (e.pointerType !== "mouse") return;
    clearTimeout(termTimer);
    if (termOpen) termTimer = setTimeout(closeTerm, TERM_OUT);
  });
  return btn;
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && termOpen) { e.stopPropagation(); closeTerm(true); }
}, true);
document.addEventListener("pointerdown", (e) => {
  if (termOpen && !termOpen.el.contains(e.target) && !termOpen.btn.contains(e.target)) closeTerm();
}, true);
window.addEventListener("scroll", () => closeTerm(), true);       // 任何一处滚动都收起（卡片是按词的位置摆的）
window.addEventListener("resize", () => closeTerm());

// ---------------------------------------------------------------- 空状态 ----
/** 空着的时候说清这里是干什么的，并给一个按钮（样式见 app.css「空状态」）。
 *  action：{ label, onClick } 或 { label, href }；primary 为 false 时用线框胶囊。 */
export function emptyState({ title, text, action, primary = true }) {
  let button = null;
  if (action) {
    const cls = `btn btn-small${primary ? " btn-primary" : ""}`;
    button = action.href ? h("a", { class: cls, href: action.href }, action.label)
      : h("button", { class: cls, type: "button", onClick: action.onClick }, action.label);
  }
  return h("div", { class: "empty-state" }, title ? h("h3", {}, title) : null, text ? h("p", {}, text) : null, button);
}

// ------------------------------------------------------------------ 目录 ----
/** 把一节滚到顶栏下面（内容区 .stage 是滚动的那个元素，内容从玻璃顶栏底下滚过），焦点交给这一节，读屏和键盘从这里接着走。
 *  上面的内容可能还在长（今日要点、图表读完数据）：Chromium 的滚动锚定会打断正在走的平滑滚动，停在半路。
 *  所以滚动停下来以后（160ms 没有新的滚动）再量一次，差得多就接着滚，最多补 3 次、只看 3 秒；
 *  用户自己动了滚轮、手指或键盘就不再管。 */
export function scrollToSection(el) {
  const stage = el.closest(".stage");
  if (!stage) return;
  const bar = document.querySelector(".topbar");
  const behavior = reducedMotion() ? "auto" : "smooth";
  const target = () => Math.max(0, Math.round(el.getBoundingClientRect().top - stage.getBoundingClientRect().top + stage.scrollTop
    - (bar && bar.offsetParent ? bar.offsetHeight : 0) - 12));
  stage.scrollTo({ top: target(), behavior });
  if (!el.hasAttribute("tabindex")) el.setAttribute("tabindex", "-1");
  el.focus({ preventScroll: true });

  let fixes = 0;
  let idle = 0;
  const stop = () => {
    clearTimeout(idle);
    stage.removeEventListener("scroll", onScroll);
    for (const [t, type] of [[stage, "wheel"], [stage, "touchstart"], [window, "keydown"]]) t.removeEventListener(type, stop);
  };
  const check = () => {
    const max = stage.scrollHeight - stage.clientHeight;
    const want = Math.min(target(), max);
    if (!el.isConnected || Math.abs(want - stage.scrollTop) <= 4 || fixes >= 3) { stop(); return; }
    fixes += 1;
    stage.scrollTo({ top: want, behavior });
    idle = setTimeout(check, 160);              // 已经在那儿、不会再有滚动事件时也要收尾
  };
  const onScroll = () => { clearTimeout(idle); idle = setTimeout(check, 160); };
  stage.addEventListener("scroll", onScroll, { passive: true });
  for (const [t, type] of [[stage, "wheel"], [stage, "touchstart"], [window, "keydown"]]) t.addEventListener(type, stop, { passive: true });
  idle = setTimeout(check, 160);
  setTimeout(stop, 3000);
}

/** 目录（样式见 app.css「目录」）：sections 是 [[这一节的元素, 名称]]。点一项平滑滚过去；
 *  滚动时，刚滚到顶栏下面的那一节高亮。 */
export function toc(sections, label = "本页目录") {
  const buttons = sections.map(([el, text]) => h("button", { type: "button", onClick: () => scrollToSection(el) }, text));
  const nav = h("nav", { class: "toc", "aria-label": label }, ...buttons);
  if ("IntersectionObserver" in window) {
    const seen = new Map();
    const io = new IntersectionObserver((entries) => {
      for (const e of entries) seen.set(e.target, e.isIntersecting);
      const k = sections.findIndex(([el]) => seen.get(el));
      if (k < 0) return;
      buttons.forEach((b, i) => { if (i === k) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current"); });
    }, { rootMargin: "-72px 0px -55% 0px" });       // 顶栏（48 + 状态栏）下面、屏幕上半截这一段里的节算"正在看"
    for (const [el] of sections) io.observe(el);
  }
  return nav;
}
