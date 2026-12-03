// 选股结果的画法：选股页（views/screen.js）和对话里的选股卡片（cards.js）共用。
// 一句话的结论（多少只里几只符合哪条规则、数据时间、今天的数据定没定下来），逐条的规则，结果表，逻辑和局限，说明做成脚注；
// 打开选股记录时再加上之后的涨跌（GET /api/screen/runs/{id}/track）。接口见 docs/strategy-plan.md 第 6 节。
// 规则、逻辑、局限、说明都原样来自后端，这里不自己编；红绿只给涨跌（涨跌幅、近 N 日涨跌、之后的涨跌）。

import { defineTerms } from "./glossary.js";
import { dirClass, edgeFade, fmtPct, fmtPrice, fmtQuoteTime, footnotes, h, isNum, term } from "./ui.js";

const MONEY_UNIT = { CN: "元", HK: "港元", MIXED: "本币" };

/** 字段的口径交给名词解释：表头的字点一下（鼠标停一会儿）出来。fields 是 meta.fields 或结果里的 columns。 */
export function defineFieldTerms(fields) {
  defineTerms(Object.fromEntries((fields || []).map((f) => [`screen:${f.key}`, f.help])));
}

/** 是不是涨跌（只有涨跌用红绿）：今天的涨跌幅，近 N 日、年初至今、52 周的涨跌幅。 */
export const isChange = (key) => key === "change_pct" || /^chg_/.test(key);

/** 一个字段的值。col 是 meta.fields 里的一项（kind：price / pct / ratio / money；digits：小数位）。 */
export function fieldText(col, v) {
  if (!isNum(v)) return "--";
  const d = isNum(col.digits) ? col.digits : 2;
  if (col.kind === "money") { const yi = v / 1e8; return (Math.abs(yi) < 0.005 ? 0 : yi).toFixed(2); }    // 按亿，单位写在表头
  if (col.kind === "price") return fmtPrice(v);
  if (col.kind === "pct") return isChange(col.key) ? fmtPct(v, d) : `${v.toFixed(d)}%`;
  return v.toFixed(d);
}

/** 金额、价格的币种（A 股是元，港股是港元，自选股里各是各的本币）。 */
export const moneyUnit = (market) => MONEY_UNIT[market] || "本币";

/** 结果表里金额列的单位：按亿算，和自己搭条件时填的一样（亿元、亿港元）。 */
const yiUnit = (market) => (market === "MIXED" ? "亿，本币" : `亿${moneyUnit(market)}`);

/** 数据时间：基准指数的行情时间，取不到就用取数的时间。 */
export function dataTime(r) {
  return fmtQuoteTime(r.as_of || r.fetched_at || "");
}

/** 一句话的结论："沪深300 的 300 只里，72 只符合「低估值」"。 */
export function conclusion(r) {
  const c = r.counts || {};
  const pool = isNum(c.pool) ? `${r.universe.name} 的 ${c.pool} 只里` : r.universe.name;
  const what = r.preset ? `「${r.preset.title}」`
    : `你搭的 ${(r.conditions || []).length} 个条件${r.tech ? "和技术条件" : ""}`;
  return c.matched ? `${pool}，${c.matched} 只符合${what}` : `${pool}，没有符合${what}的股票`;
}

// ---------------------------------------------------------------- 结果表 ----
/** 结果表。第一列（名称和代码）横着滚时钉在左边；名称点了去行情详情，整行点了也去。
 *  track：选股记录之后的涨跌（有的话多两列：现价、之后涨跌）。act：{ watch(it, btn), signals(it), backtest(it), inWatch(symbol) }，
 *  不给就没有操作列（对话里的卡片）。onPick(symbol)：点了一行。limit：只画前几行。 */
export function screenTable(r, { track = null, act = null, onPick, limit = 0, panel = true } = {}) {
  const market = r.universe.market;
  const cols = r.columns || [];
  const later = track ? new Map((track.items || []).map((t) => [t.symbol, t])) : null;
  const money = (col) => (col.kind === "money" ? `（${yiUnit(market)}）` : col.kind === "price" ? `（${moneyUnit(market)}）` : "");
  const th = (...c) => h("th", { scope: "col" }, ...c);
  const head = h("tr", {},
    th("名称"), th(later ? "当时价" : "最新价", `（${moneyUnit(market)}）`), th(later ? "当日涨跌" : "涨跌幅"),
    later ? [th("现价"), th("之后涨跌")] : null,
    ...cols.map((c) => th(term(c.label, `screen:${c.key}`), money(c))),
    act ? th(h("span", { class: "sr-only" }, "操作")) : null);
  const rows = (limit ? r.items.slice(0, limit) : r.items).map((it) => {
    const t = later && later.get(it.symbol);
    const pick = () => onPick && onPick(it.symbol);
    return h("tr", { onClick: (e) => { if (!e.target.closest("button, a")) pick(); } },
      h("td", { class: "sc-name" }, h("button", { class: "sc-link", type: "button", title: it.name, onClick: pick },
        h("b", {}, it.name), h("span", { class: "code" }, it.symbol))),
      h("td", { class: "num" }, fmtPrice(it.price)),
      h("td", { class: `num ${dirClass(it.change_pct)}` }, fmtPct(it.change_pct)),
      later ? [
        h("td", { class: "num" }, t && isNum(t.price_now) ? fmtPrice(t.price_now) : "--"),
        h("td", { class: t && t.error ? "sc-err" : `num ${dirClass(t && t.change_pct)}` },
          t && t.error ? "取不到现价" : fmtPct(t && t.change_pct)),
      ] : null,
      ...cols.map((c) => h("td", { class: `num${isChange(c.key) ? ` ${dirClass(it.values[c.key])}` : ""}` }, fieldText(c, it.values[c.key]))),
      act ? h("td", { class: "sc-acts" }, actions(it, act)) : null);
  });
  const wrap = h("div", { class: `${panel ? "panel " : ""}table-wrap sc-table` },
    h("table", { class: "data" }, h("thead", {}, head), h("tbody", {}, ...rows)));
  edgeFade(wrap);                 // 右边还有列没露出来时，那一头淡出（样式见 app.css「选股」）
  return wrap;
}

/** 行内的操作：加自选、看信号（后端有策略信号时）、去回测。 */
function actions(it, act) {
  const watchBtn = h("button", { class: "text-btn", type: "button", "aria-pressed": String(act.inWatch(it.symbol)),
    onClick: () => act.watch(it, watchBtn) }, act.inWatch(it.symbol) ? "已自选" : "加自选");
  return [
    watchBtn,
    act.signals ? h("button", { class: "text-btn", type: "button", "aria-label": `看${it.name}的策略信号`,
      onClick: () => act.signals(it) }, "看信号") : null,
    h("button", { class: "text-btn", type: "button", "aria-label": `回测${it.name}`, onClick: () => act.backtest(it) }, "去回测"),
  ];
}

// ------------------------------------------------------------ 之后的涨跌 ----
/** 选股记录列表里的一行小字："之后 +2.50%，沪深300 +1.00%，跑赢 15/28 只"；还不能比时说清楚。 */
export function trackLine(t) {
  const parts = (t.summary || []).map((s) => {
    if (!s.comparable) return h("span", {}, `${s.name}还没有可比的数据`);
    const b = s.benchmark || {};
    return h("span", {}, "之后 ", h("b", { class: dirClass(s.avg_change_pct) }, fmtPct(s.avg_change_pct)),
      `，${b.name} `, h("b", { class: dirClass(b.change_pct) }, fmtPct(b.change_pct)),
      `，跑赢 ${s.beat}/${s.count} 只`);
  });
  return parts.length ? parts.flatMap((p, i) => (i ? ["；", p] : [p])) : "还没有可比的数据";
}

/** 等权平均比基准多涨（或少涨）多少："平均低 1.17 个百分点"（放在「跑赢基准」下面，基准不再重复）。 */
function excessText(x) {
  if (!isNum(x)) return null;
  if (x === 0) return "平均和基准持平";
  return `平均${x > 0 ? "高" : "低"} ${Math.abs(x).toFixed(2)} 个百分点`;
}

/** "2026-11-27" → 今年的写成 "11-27"（四列的指标格里，整段日期会在年份后面折行）。 */
function shortDay(d) {
  if (!d) return "--";
  return d.startsWith(`${new Date().getFullYear()}-`) ? d.slice(5) : d;
}

/** 打开选股记录时，结果上面的"之后的涨跌"：每个市场一组数（等权平均、中位数、基准、跑赢几只、涨跌只数），
 *  下面把接口给的说明全部列出来（尤其是"不复权"和"次数少说明不了什么"，后端要求都显示）。 */
export function trackBlock(t) {
  const several = (t.summary || []).length > 1;
  const groups = (t.summary || []).map((s) => {
    if (!s.comparable) {         // 只有一个市场时，下面的说明里已经有"还没有可比的数据"，不再说一遍
      return several ? h("p", { class: "track-wait" }, `${s.name}：记录时和现在还是同一个交易日，还没有可比的数据。`) : null;
    }
    const b = s.benchmark || {};
    const cell = (k, v, cls, sub) => h("div", { class: "metric" }, h("div", { class: "k" }, k), h("div", { class: `v ${cls || ""}` }, v),
      sub ? h("div", { class: "s" }, sub) : null);
    return h("div", { class: "track-group" },
      several ? h("h4", {}, s.name) : null,
      h("div", { class: "metrics" },
        cell("等权平均", fmtPct(s.avg_change_pct), dirClass(s.avg_change_pct), `中位数 ${fmtPct(s.median_change_pct)}`),
        cell(b.name || "基准", fmtPct(b.change_pct), dirClass(b.change_pct), `${shortDay(s.data_date_then)} → ${shortDay(s.data_date_now)}`),
        cell("跑赢基准", `${s.beat}/${s.count}`, "", excessText(s.excess_pct)),
        cell("涨 / 跌", `${s.up} / ${s.down}`, "", `共 ${s.count} 只算进平均`)));
  });
  return h("section", { class: "track", "aria-labelledby": "track-title" },
    h("div", { class: "result-head" }, h("h3", { id: "track-title" }, "之后的涨跌"),
      h("span", { class: "sub" }, `${dataTime(t) ? `记录时的数据时间 ${dataTime(t)}，` : ""}${t.days ? `过了 ${t.days} 天` : "今天记的"}`)),
    ...groups,
    (t.notes || []).length ? h("ul", { class: "readings" }, ...t.notes.map((n) => h("li", {}, n))) : null);
}

// ---------------------------------------------------------------- 整块 ----
const COMPACT_ROWS = 5;      // 对话里的卡片只放前几行，全部的在选股页
// r.intraday：今天的数据还没定下来（开盘起到日 K 定下来之前，含午休和刚收盘那一段，后端 markets.day_bar_pending），
// 不只是盘中，所以不说"盘中""收盘前"。和接口 notes 里那句一个意思，那句的括号里写了是哪几段
const PENDING = "今天的数据还没定下来，之后还会变";
/** 一次选股的结果。opts：
 *  track（打开记录时的之后涨跌；给一个元素就原样放在那个位置，比如"正在取现价"）、act（行内操作，见 screenTable）、onPick（点了一行）、
 *  exclusions（meta.exclusions，用来把"剔除了几只"写成人话）、compact（对话里的卡片：只要结论和前几行）。 */
export function screenResult(r, { track = null, act = null, onPick, exclusions = [], compact = false } = {}) {
  defineFieldTerms(r.columns);
  const c = r.counts || {};
  if (compact) {
    const few = r.items.length > COMPACT_ROWS ? `这里放前 ${COMPACT_ROWS} 只，共列出 ${r.items.length} 只`
      : c.matched > c.shown ? `列出前 ${c.shown} 只` : null;
    return h("div", { class: "sc-compact" },
      h("p", { class: "sc-line" }, conclusion(r)),
      // 一段一段不折开，只在 · 两边换行：卡片窄，"今天的数据还没定下来"折成两半就读不顺了
      h("p", { class: "hint" }, ...[few, dataTime(r) ? `数据时间 ${dataTime(r)}` : null, r.intraday ? PENDING : null]
        .filter(Boolean).flatMap((s, i) => [i ? " · " : null, h("span", { class: "nowrap" }, s)])),
      r.items.length ? screenTable(r, { onPick, limit: COMPACT_ROWS, panel: false }) : null,
      h("p", { class: "hint sc-note" }, "选出来的只是符合这条规则，不代表会涨。策略是纪律，不是预测。"));
  }
  // 脚注：免责（挂在结论后面）、数据说明（挂在数据时间后面）、局限（挂在"为什么有人这么选"后面）。
  // 自己搭的条件没有"为什么"，局限只有一句"没有经过任何检验"，直接放在正文里，不进脚注
  const lim = r.logic ? r.limitations || [] : [];
  const notes = r.notes || [];
  const d = r.disclaimer ? 1 : 0;
  const fn = footnotes([r.disclaimer, ...notes, ...lim]);        // 按在正文里出现的先后编号
  const refs = (from, n) => (n ? h("span", { class: "fn-refs" }, ...Array.from({ length: n }, (_, i) => fn.ref(from + i))) : null);
  const label = Object.fromEntries(exclusions.map((e) => [e.id, e.label]));
  const excluded = Object.entries(c.excluded || {}).filter(([, n]) => n > 0);
  const sub = [
    c.matched > c.shown ? `列出前 ${c.shown} 只` : null,
    dataTime(r) ? [`数据时间 ${dataTime(r)}`, refs(d + 1, notes.length)] : null,
  ].filter(Boolean);
  return h("div", { class: "screen-result" },
    h("div", { class: "result-head" },
      h("h2", { class: "sc-line" }, conclusion(r), refs(1, d))),
    h("p", { class: "sc-sub" }, ...sub.flatMap((s, i) => (i ? [" · ", s] : [s])),
      r.intraday ? [" · ", h("span", { class: "nowrap" }, "今天的数据", h("b", {}, "还没定下来"), "，之后还会变")] : null),
    track instanceof Node ? track : track ? trackBlock(track) : null,
    r.items.length ? screenTable(r, { track: track instanceof Node ? null : track, act, onPick })
      : h("div", { class: "notice-box" }, `一只都没有选出来：条件可能太严了。放宽一点${r.preset ? "参数" : "条件"}、或者换一个股票池再试一次。`),
    h("h3", { class: "section-title" }, "规则"),
    h("ol", { class: "sc-rules" }, ...(r.rules || []).map((x) => h("li", {}, x)),
      excluded.length ? h("li", {}, `这次剔除了：${excluded.map(([k, n]) => `${label[k] || k} ${n} 只`).join("、")}`) : null,
      c.checked_tech ? h("li", {}, `技术条件逐只查了 ${c.checked_tech.checked} 只，${c.checked_tech.passed} 只符合`
        + (c.checked_tech.failed ? `，${c.checked_tech.failed} 只取不到日 K` : "")) : null),
    r.logic ? [h("h3", { class: "section-title" }, "为什么有人这么选"),
      h("p", { class: "sc-logic" }, r.logic, lim.length ? [" ", h("span", { class: "fn-label" }, "局限"), refs(d + notes.length + 1, lim.length)] : null)]
      : (r.limitations || []).length ? h("ul", { class: "readings sc-custom-lim" }, ...r.limitations.map((x) => h("li", {}, x))) : null,
    fn.list);
}
