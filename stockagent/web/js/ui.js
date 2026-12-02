// 界面小工具：创建节点、格式化数字、图标、提示条、浮层。
// 所有来自接口的文字都用 textContent 写入（h() 的字符串子节点就是文本节点），不拼 HTML。

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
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
};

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

const EASE_OUT = "cubic-bezier(.2, .8, .2, 1)";       // 同 app.css 的 --ease-out
const ENTRANCES = {
  view: [{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }],     // 换到另一个页面
  push: [{ opacity: 0, transform: "translateX(24px)" }, { opacity: 1, transform: "none" }],    // 窄屏：从列表进到详情
  pop: [{ opacity: 0, transform: "translateX(-16px)" }, { opacity: 1, transform: "none" }],    // 窄屏：从详情回到列表
};

/** 元素进场：淡入并略微移动到位。不改变布局，放完就恢复原样。 */
export function enter(el, kind = "view", duration = 240) {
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

/** 把一行收起来（高度和透明度一起变到 0），返回放完的 Promise。看不见（不在页面上、被隐藏）的直接跳过。 */
export function collapse(el, duration = 220) {
  if (!el || !el.animate || reducedMotion() || !el.offsetHeight) return Promise.resolve();
  el.style.overflow = "hidden";
  return el.animate([{ height: `${el.offsetHeight}px`, opacity: 1 }, { height: "0px", opacity: 0 }],
    { duration, easing: "cubic-bezier(.4, 0, .2, 1)", fill: "forwards" }).finished.catch(() => {});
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

/** 分段选择：返回 {el, set(value)}。选中的白底是一块滑块，换选项时滑过去。 */
export function segmented(options, value, onChange, label) {
  const el = h("div", { class: "seg", role: "group", "aria-label": label || null });
  const buttons = options.map(([val, text]) => {
    const b = h("button", { type: "button", "aria-pressed": String(val === value), onClick: () => {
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
