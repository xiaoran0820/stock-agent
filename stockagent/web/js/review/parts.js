// 复盘页两种结果共用的小件：卡片、没取到的说明、数字的写法、脚注的引用。
// 给人看的口径、局限、清单的条件都取后端给的（stockagent/server/review/texts.py），这里只写小标题和串联的话。

import { dirClass, fmtNum, fmtPct, fmtPrice, h, icon, isNum } from "../ui.js";

/** 一张卡片：标题一行（38 高，和价格行为页的卡片头一样），标题后面跟它的脚注编号，右边可以放一小段。 */
export function card(key, title, { aside = null, refs = null, wide = false } = {}, ...body) {
  return h("section", { class: `panel rv-card${wide ? " rv-wide" : ""}`, id: `rv-${key}`, "aria-label": title },
    h("header", { class: "rv-card-head" }, h("h2", {}, title, refs ? h("span", { class: "fn-refs" }, ...refs) : null),
      aside ? h("div", { class: "rv-aside" }, aside) : null),
    h("div", { class: "rv-card-body" }, ...body));
}

/** 这一段没取到：写明原因（琥珀 = 留意，不是出错）。 */
export function missing(reason) {
  return h("p", { class: "rv-missing" }, icon("alert"), h("span", {}, `没取到：${reason || "原因不明"}`));
}

/** 这一段是上一次生成时取到的（这次没取到，沿用存下来的）。 */
export function reused(sec) {
  if (!sec || !sec.reused_from) return null;
  const when = String(sec.reused_from).replace("T", " ").slice(5, 16);
  return h("p", { class: "rv-reused" }, `这一段是 ${when} 生成时取到的；这次${sec.reuse_reason ? `没取到（${sec.reuse_reason}）` : "没取到"}。`);
}

/** 一段的补充说明（数据源给的），小字列在卡片末尾。 */
export function sectionNotes(notes) {
  const list = (notes || []).filter(Boolean);
  return list.length ? h("ul", { class: "rv-notes" }, ...list.map((n) => h("li", {}, n))) : null;
}

/** 涨跌幅：颜色 + 正负号（涨跌永远双重编码）。 */
export const pct = (v, digits = 2) => h("span", { class: `num ${dirClass(v)}` }, fmtPct(v, digits));
export const num = (v, digits = 2) => h("span", { class: "num" }, fmtNum(v, digits));

/** 金额（元）：亿 / 万，带正负号的用于净买入、净流入。 */
export function money(v, signed = false) {
  if (!isNum(v)) return "--";
  const a = Math.abs(v);
  const sign = signed ? (v > 0 ? "+" : v < 0 ? "−" : "") : (v < 0 ? "−" : "");
  if (a >= 1e12) return `${sign}${(a / 1e12).toFixed(2)} 万亿`;
  if (a >= 1e8) return `${sign}${(a / 1e8).toFixed(2)} 亿`;
  if (a >= 1e4) return `${sign}${(a / 1e4).toFixed(0)} 万`;
  return `${sign}${a.toFixed(0)}`;
}

/** 脚注的引用：keys 是后端 note_keys 里的键，返回正文里的 [n] 按钮。 */
export function refsFor(fn, noteKeys, keys) {
  const out = [];
  for (const k of keys) {
    const i = (noteKeys || []).indexOf(k);
    const r = i >= 0 ? fn.ref(i + 1) : null;
    if (r) out.push(r);
  }
  return out.length ? out : null;
}

/** 股票的名字做成链接：点了去它的体检。 */
export function stockLink(app, symbol, name) {
  return h("a", { class: "rv-stock", href: `#/review/${encodeURIComponent(symbol)}` },
    h("b", {}, name || symbol), name && name !== symbol ? h("span", { class: "code" }, symbol) : null);
}

export const WEEKDAY = "日一二三四五六";
export function weekday(date) {
  const d = new Date(`${date}T00:00:00`);
  return Number.isNaN(d.getTime()) ? "" : `周${WEEKDAY[d.getDay()]}`;
}

// 复权价、均线、ATR 这类算出来的价位：后端留了 3 位小数，照抄显得乱。10 以上按 2 位（A 股、美股的最小报价单位是 0.01）；
// 10 以下留 3 位（ETF、港股低价股按 0.001 报价）
export function px(v) {
  return isNum(v) ? fmtPrice(v, Math.abs(v) < 10 ? 3 : 2) : "--";
}
