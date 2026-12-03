// 策略信号的画法：个股详情的「策略信号」一栏、自选股的信号视图（views/market.js）、对话里的信号卡片（cards.js）共用。
// 接口见 docs/strategy-plan.md 6.4、6.5。状态只用中性色的记号（实心圆 = 持有，空心圆 = 空仓，半实心 = 部分持有），
// 红绿只给涨跌（回测收益）；措辞用后端给的 state_text / direction_text（"持有""空仓""转为持有"），不说买入卖出。
// 盘中时状态截至上一个交易日收盘：一律写明"截至 {as_of} 收盘"。

import { dirClass, fmtPct, footnotes, h, icon, isNum } from "./ui.js";

/** 状态：记号 + 文字（"持有"、"空仓"、"部分持有 50%"）。 */
export function stateMark(s) {
  const text = s.state === "partial" && isNum(s.position_pct) ? `${s.state_text} ${s.position_pct}%` : s.state_text;
  return h("span", { class: "sig-state", dataset: { state: s.state } }, h("i", { "aria-hidden": "true" }), text);
}

/** 从哪天开始："2026-10-13 起，37 个交易日"；最近一根日 K 刚变的、只知道"至少从哪天起"的分别说清楚。 */
export function sinceText(s) {
  if (!s.since) return "";
  if (s.changed_on_last_bar && s.last_change) return `${s.since} 收盘后刚${s.last_change.direction_text}`;
  if (!s.since_known) return `至少从 ${s.since}（回测区间的开头）起`;
  return `${s.since} 起，${s.bars} 个交易日`;
}

const pct = (v) => h("b", { class: `num ${dirClass(v)}` }, fmtPct(v));

/** 日期别在连字符处折行（窄屏上出现过"2026-10-"、"30 起"分在两行）：把 YYYY-MM-DD 包成不折行的一段。 */
const keepDates = (text) => text.split(/(\d{4}-\d{2}-\d{2})/).map((part, i) => (i % 2 ? h("span", { class: "nowrap" }, part) : part));

/** 对话卡片里没有脚注，这句直接写在下面。 */
export const NOT_ADVICE = "按规则算出的状态，不是买卖建议。策略是纪律，不是预测。";

/** 一只股票的全部策略信号（GET /api/signals）。onBacktest(strategy)：点一行去回测，带上这只股票和这个策略；
 *  compact：对话里的卡片，只要状态和日子，不要回测摘要和脚注。 */
export function signalsView(r, { onBacktest, compact = false } = {}) {
  const asOf = `截至 ${r.as_of} 收盘`;
  const rows = r.strategies.map((s) => {
    const body = [
      h("span", { class: "sig-main" }, stateMark(s), h("span", { class: "sig-title" }, s.title)),
      h("span", { class: "sig-since" }, keepDates(`${s.description} · ${sinceText(s)}`)),
      compact || !s.backtest ? null : h("span", { class: "sig-bt" },        // 每个名字和它的数不分在两行
        h("span", { class: "nowrap" }, "回测 ", pct(s.backtest.total_return_pct)), "，",
        h("span", { class: "nowrap" }, "买入持有 ", pct(s.backtest.buy_hold.total_return_pct)), " · ",
        h("span", { class: "nowrap" }, `最大回撤 ${fmtPct(s.backtest.max_drawdown_pct)}`), " · ",
        h("span", { class: "nowrap" }, `交易 ${s.backtest.trades} 次`)),
    ];
    if (!onBacktest) return h("li", { class: "sig-row" }, ...body);
    return h("li", {}, h("button", { class: "sig-row", type: "button", onClick: () => onBacktest(s) },
      ...body, h("span", { class: "sig-go" }, "去回测", icon("forward"))));
  });
  if (compact) {
    return h("div", { class: "sig-block" }, h("p", { class: "hint" }, asOf), h("ul", { class: "sig-list" }, ...rows),
      h("p", { class: "hint sig-note" }, NOT_ADVICE));
  }
  // 脚注按在正文里出现的先后编号：免责（挂在开场白后面）、说明（挂在数据日期后面）、不出信号的策略各自的原因
  const notes = r.notes || [];
  const skipped = r.skipped || [];
  const d = r.disclaimer ? 1 : 0;
  const fn = footnotes([r.disclaimer, ...notes, ...skipped.map((x) => `${x.title}：${x.reason}`)]);
  const refs = (from, n) => (n ? h("span", { class: "fn-refs" }, ...Array.from({ length: n }, (_, i) => fn.ref(from + i))) : null);
  const p = r.period || {};
  return h("div", { class: "sig-block" },
    h("p", { class: "sig-lede" }, "按已经收盘的日 K，照每条规则算出现在是什么仓位，后面是它在这只股票上的历史回测。点一行，带着股票和策略去回测。",
      "策略是纪律，不是预测。", refs(1, d)),
    h("p", { class: "sig-meta" }, h("b", {}, asOf), r.intraday ? "（今天的日 K 还没定下来，没算进去）" : "",
      p.start ? ` · 回测 ${p.start} ~ ${p.end}，${p.bars} 个交易日，默认参数和成本` : "", refs(d + 1, notes.length)),
    h("ul", { class: "sig-list" }, ...rows),
    (r.errors || []).length ? h("ul", { class: "sig-errors" },
      ...r.errors.map((e) => h("li", {}, `${e.title}算不出来：${e.error}`))) : null,
    skipped.length ? h("p", { class: "hint" }, `${skipped.map((x) => x.title).join("、")}不出信号`,
      refs(d + notes.length + 1, skipped.length)) : null,
    fn.list);
}

/** 自选股按一个策略的信号总览（GET /api/signals/watchlist）。最近一根日 K 上变了的排在前面。
 *  onPick(item)：点一行（去这只股票的策略信号）；current：正在详情里看的那只（标出来）。 */
export function overviewList(r, { onPick, current } = {}) {
  const items = [...r.items].sort((a, b) => Number(b.changed_on_last_bar) - Number(a.changed_on_last_bar));
  const row = (it) => {
    const inner = [
      h("span", { class: "ov-name" }, h("b", {}, it.name), h("span", {}, it.symbol)),
      stateMark(it),
      h("span", { class: "ov-since" }, keepDates(sinceText(it)), it.tradable === false ? " · 指数不能直接交易" : ""),
    ];
    return h("li", {}, onPick ? h("button", { class: "ov-row", type: "button", "aria-current": it.symbol === current ? "true" : null,
      onClick: () => onPick(it) }, ...inner)
      : h("div", { class: "ov-row" }, ...inner));
  };
  return h("ul", { class: "ov-list" }, ...items.map(row),
    ...(r.errors || []).map((e) => h("li", { class: "ov-row ov-err" },
      h("span", { class: "ov-name" }, h("b", {}, e.name || e.symbol), h("span", {}, e.symbol)), h("span", { class: "ov-since" }, e.error))));
}

/** 总览的数据日期："截至 2026-12-03 收盘"；各只不是同一天时（停牌、不同市场）说"各自最近一根"。 */
export function overviewAsOf(r) {
  const days = [...new Set(r.items.map((it) => it.as_of).filter(Boolean))];
  return days.length === 1 ? `截至 ${days[0]} 收盘` : "截至各自最近一根日 K 收盘";
}

/** 总览的一句话："持有 5 · 空仓 6 · 部分持有 0 · 最近一根日 K 变了 1"。 */
export function overviewCounts(r) {
  const c = r.counts || {};
  return [`持有 ${c.hold || 0}`, `空仓 ${c.flat || 0}`, c.partial ? `部分持有 ${c.partial}` : null,
    c.changed_on_last_bar ? `最近一根日 K 变了 ${c.changed_on_last_bar}` : null, c.errors ? `算不出来 ${c.errors}` : null]
    .filter(Boolean).join(" · ");
}
