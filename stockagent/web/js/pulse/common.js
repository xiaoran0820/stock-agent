// 盘面三栏共用的小件：金额和比例的写法、股票名（链到行情页）、面板、表格、日期选择、提示。
// 只用 ui.js 的通用件和 app.css 的令牌；样式在 css/pulse.css（类名都以 pl- 开头）。

import { dirClass, fmtBig, fmtPct, h, isNum, term } from "../ui.js";

/** 金额（元）写成万 / 亿；带正负号的给净额用。 */
export const money = (v) => (isNum(v) ? fmtBig(v) : "--");
export const signed = (v) => (isNum(v) ? `${v > 0 ? "+" : ""}${fmtBig(v)}` : "--");
/** 0~1 的比例写成百分数（炸板率、晋级率），不带正负号。 */
export const ratio = (v, digits = 1) => (isNum(v) ? `${(v * 100).toFixed(digits)}%` : "--");

/** 有涨跌色的数：颜色 + 正负号两样都有（app.css 的规矩）。 */
export const pct = (v) => h("span", { class: `num ${dirClass(v)}` }, fmtPct(v));
export const net = (v) => h("span", { class: `num ${dirClass(v)}` }, signed(v));

/** 页面上可以点开解释的词：解释文字是后端给的（meta.terms，view.js 用 defineTerms 以 "pulse:词" 补进去）。 */
export const word = (label, key = label) => term(label, `pulse:${key}`);

/** 股票名 + 代码，链到行情页的个股详情。 */
export function stockLink(symbol, name) {
  return h("a", { class: "pl-stock", href: `#/market/${encodeURIComponent(symbol)}`, title: `去行情页看 ${name || symbol}` },
    h("b", {}, name || symbol), h("span", {}, symbol));
}

const WEEK = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
/** "2026-12-18" -> "12-18 周五" */
export function dayLabel(iso) {
  if (!iso) return "";
  const d = new Date(`${iso}T00:00:00Z`);
  return `${iso.slice(5)} ${WEEK[d.getUTCDay()] || ""}`;
}

/** "2026-12-19 10:00:03" -> "12-19 10:00" */
export const stampLabel = (text) => (text ? String(text).slice(5, 16) : "");

/** 交易日下拉框（新的在上面）。value 为 null 表示"最近一个交易日"。 */
export function dateSelect(meta, value, onChange, label = "交易日") {
  const days = [...(meta && meta.days ? meta.days : [])].reverse();
  const sel = h("select", { class: "select pl-date", "aria-label": label },
    ...days.map((d, i) => h("option", { value: i === 0 ? "" : d }, `${dayLabel(d)}${i === 0 ? "（最近）" : ""}`)));
  sel.value = value && days.includes(value) && value !== days[0] ? value : "";
  sel.addEventListener("change", () => onChange(sel.value || null));
  return sel;
}

/** 面板：标题、右边一句说明、工具；body 是内容。 */
export function panel(title, { aside = null, tools = [], cls = "" } = {}, ...body) {
  return h("section", { class: `panel pl-panel ${cls}`.trim() },
    h("header", { class: "pl-panel-head" }, h("h2", {}, title), aside ? h("span", { class: "pl-aside" }, aside) : null,
      tools.length ? h("div", { class: "pl-tools" }, ...tools) : null),
    h("div", { class: "pl-panel-body" }, ...body));
}

/** 表格。cols：[{ label, cell(row) -> 节点或文字, cls, wide }]，wide 的列在窄屏收起（pulse.css 的 .pl-wide）。
 *  opts.select(row) 给了的话，第一列要自己放按钮；opts.current(row) 为真的行标成选中。 */
export function table(cols, rows, { current = null, label = null, cls = "" } = {}) {
  const head = h("tr", {}, ...cols.map((c) => h("th", { class: [c.cls, c.wide ? "pl-wide" : ""].filter(Boolean).join(" ") || null,
    scope: "col" }, c.label)));
  const body = rows.map((r) => h("tr", { "aria-selected": current ? String(Boolean(current(r))) : null },
    ...cols.map((c) => h("td", { class: [c.cls, c.wide ? "pl-wide" : ""].filter(Boolean).join(" ") || null }, c.cell(r)))));
  return h("div", { class: "table-wrap pl-table" },
    h("table", { class: `data ${cls}`.trim(), "aria-label": label }, h("thead", {}, head), h("tbody", {}, ...body)));
}

/** 后端给的提示（某个池子没取到、盘中还会变、那天还没出……）：琥珀色的提示框，一条一行。 */
export function notices(list) {
  const items = (list || []).filter(Boolean);
  if (!items.length) return null;
  return h("div", { class: "notice-box pl-notices", role: "status" }, ...items.map((n) => h("p", {}, n)));
}

/** 关键数字带子里的一格。 */
export function metric(k, v, s = null, cls = "") {
  return h("div", { class: "metric" }, h("div", { class: "k" }, k), h("div", { class: `v ${cls}`.trim() }, v),
    s ? h("div", { class: "s" }, s) : null);
}

/** "盘中，还会变"之类的小标签。 */
export const tag = (text, watch = false) => h("span", { class: `tag${watch ? " tag-watch" : ""}` }, text);

/** 一个只在页面可见、并且还是同一次请求时才落地的加载器：连点几下日期时，只认最后一次（先回来的旧请求丢掉）。 */
export function latest() {
  let seq = 0;
  return (promise, onOk, onErr) => {
    const mine = (seq += 1);
    return promise.then((v) => { if (mine === seq) onOk(v); }, (e) => { if (mine === seq) onErr(e); });
  };
}
