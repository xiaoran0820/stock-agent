// 价格行为页右边那一列卡片（方案 4.4）：结论、诊断、关键位、决策路径、计划 / 草案、证据、和上一次比、预测、
// 后来怎样（回放记录时）、一致性检查和局限。
//
// 给人看的文字：题目、字段解释、局限、枚举的中文名都取 /api/pa/meta（meta.labels、meta.fields、meta.tree……），
// 这里只写界面上的小标题和串联的话，说法守方案第 3 节（"计划 / 按规则 / 符合条件 / 证据 / 止盈位 / 止损位 / 仓位上限"）。
// 字段解释做成名词解释（ui.js 的 term），键是 "pa:<字段名>"、"pa:<节点 id>"，由 view.js 在读到 meta 以后登记。

import { dirClass, fill, fmtNum, fmtPct, fmtPrice, h, icon, isNum, term } from "../ui.js";

/** 诊断六问、五道闸门在界面上的短名（方案 4.4、工具说明里的叫法）；完整的题目在名词解释里（meta.tree）。 */
export const SHORT = {
  q1_trend_structure: "趋势结构", q2_range_position: "区间位置", q3_last_bar_strength: "最近一根",
  q4_volume_state: "量能", q5_near_key_level: "离关键位", q6_volatility_state: "波动",
  g1_trend_alignment: "闸门一 · 顺着趋势", g2_rr_ratio: "闸门二 · 盈亏比", g3_evidence_threshold: "闸门三 · 证据",
  g4_risk_budget: "闸门四 · 风险额度", g5_entry_method: "入场方式",
};
const GATE = { g1_trend_alignment: "闸门一", g2_rr_ratio: "闸门二", g3_evidence_threshold: "闸门三", g4_risk_budget: "闸门四",
               g5_entry_method: "入场方式" };

const lab = (meta, group, code) => (meta.labels[group] && meta.labels[group][code]) || code || "";
const signed = (v, digits = 2) => (isNum(v) ? `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(digits)}` : "--");
const rate = (v) => (isNum(v) ? `${Math.round(v * 100)}%` : "--");
const pctCls = (v) => `num ${dirClass(v)}`;
export const tfName = (meta, id) => (meta.timeframes.find((t) => t.id === id) || {}).label || id;
/** 这只股票的价格写几位小数：照收盘价（和 ui.js 的 fmtPrice 同一个判断），关键位、计划里的价格都按它写，
 *  均线算出来的 351.482 也写成 351.48，和图上、行情页一致。 */
const digitsOf = (r) => {
  const c = r.features && r.features.close;
  return isNum(c) ? (Math.round(c * 1000) !== Math.round(c * 100) * 10 ? 3 : 2) : undefined;
};

/** 一张卡片：标题一行（38 高，Talyx 的面板头），右边可以放一小段（aside）。 */
function card(title, { aside = null, cls = "", label = null } = {}, ...body) {
  return h("section", { class: `panel pa-card ${cls}`, "aria-label": label || (typeof title === "string" ? title : null) },
    h("header", { class: "pa-card-head" }, h("h2", {}, title), aside ? h("div", { class: "pa-aside" }, aside) : null),
    h("div", { class: "pa-card-body" }, ...body));
}

const row = (k, v, cls = "") => h("div", { class: `pa-row ${cls}` }, h("dt", {}, k), h("dd", {}, v));

// ---------------------------------------------------------------- 结论 ----
/** 结论：按规则成立 / 观察 / 不做 + 一句原因；第一条提示是"截至哪天收盘"（后端 notes 的第一条）。 */
export function conclusionCard(r, meta, { onAsk }) {
  const d = r.decision;
  const trade = d.action === "trade";
  const verdict = h("p", { class: "pa-verdict", dataset: { action: d.action } },
    h("b", {}, lab(meta, "action", d.action)),
    trade && d.direction !== "none" ? h("span", { class: "tag" }, lab(meta, "direction", d.direction)) : null,
    trade && d.order_type !== "none" ? h("span", { class: "tag" }, lab(meta, "order_type", d.order_type)) : null);
  const stance = r.stance || {};
  const facts = h("p", { class: "pa-facts" },
    h("span", {}, term("交易倾向", "pa:stance"), " ", h("b", {}, stance.label || "")),
    h("span", {}, term("单笔风险", "pa:risk_pct"), " ", h("b", { class: "num" }, `${fmtNum(r.risk_pct, 1)}%`)),
    h("span", {}, tfName(meta, r.timeframe)),
    h("span", {}, `${lab(meta, "mode", r.mode)}${r.mode === "program" ? "模式" : ""}`));
  const effects = (stance.effects || []).length || (meta.hard_rules || []).length ? h("details", { class: "pa-more" },
    h("summary", {}, `「${stance.label}」这一档改了哪几条门槛`),
    h("ul", { class: "pa-list" }, ...(stance.effects || []).map((t) => h("li", {}, t))),
    meta.hard_rules && meta.hard_rules.length ? h("p", { class: "pa-sub" }, "四档都一样的硬规则") : null,
    meta.hard_rules && meta.hard_rules.length ? h("ul", { class: "pa-list" }, ...meta.hard_rules.map((t) => h("li", {}, t))) : null) : null;
  return card("结论", { cls: "pa-conclusion", aside: r.record_id ? h("span", { class: "pa-id", title: `记录编号 ${r.record_id}` }, r.as_of) : null },
    verdict,
    h("p", { class: "pa-reason" }, r.tree.reason || d.notes || ""),
    h("ul", { class: "pa-notes" }, ...(r.notes || []).map((t, i) => h("li", { class: i === 0 ? "first" : "" }, t))),
    facts,
    effects,
    h("div", { class: "pa-actions" },
      h("button", { class: "btn btn-small", type: "button", onClick: onAsk }, icon("chat"), "问助手")));
}

// ---------------------------------------------------------------- 诊断 ----
export function diagnosisCard(r, meta) {
  const diag = r.diagnosis;
  const nodes = r.tree.nodes.filter((n) => n.stage === "diagnosis");
  return card("诊断", { aside: isNum(diag.confidence) ? h("span", {}, term("把握度", "pa:confidence"), " ", h("b", { class: "num" }, fmtNum(diag.confidence, 2))) : null },
    h("dl", { class: "pa-dl" },
      ...nodes.map((n) => row(term(SHORT[n.node_id] || n.node_id, `pa:${n.node_id}`), n.answer_text)),
      row(term("周期位置", "pa:cycle_position"), h("b", {}, lab(meta, "cycle_position", diag.cycle_position)))),
    (diag.risk_events || []).length ? h("ul", { class: "pa-events" }, ...diag.risk_events.map((t) => h("li", {}, icon("alert"), h("span", {}, t)))) : null);
}

// -------------------------------------------------------------- 关键位 ----
/** 关键位排成价格梯子：从高到低，收盘价夹在中间。默认只列离收盘最近的 near 条（和图上画的一样），可以展开全部。 */
export function levelsCard(r, meta, { near = 6, expanded = false, onToggle } = {}) {
  const close = r.features && r.features.close;
  const dg = digitsOf(r);
  const nearest = new Set(r.levels.slice(0, near));
  const shown = [...(expanded ? r.levels : r.levels.filter((lv) => nearest.has(lv)))].sort((a, b) => b.price - a.price);
  const rows = [];
  let placed = !isNum(close);
  for (const lv of shown) {
    if (!placed && lv.price < close) { rows.push(closeRow(close, dg)); placed = true; }
    rows.push(h("tr", {}, h("td", {}, lv.label), h("td", { class: "num" }, fmtPrice(lv.price, dg)),
      h("td", { class: "num" }, `${signed(lv.distance_pct)}%`), h("td", { class: "num" }, signed(lv.distance_atr))));
  }
  if (!placed) rows.push(closeRow(close, dg));
  const more = r.levels.length > near ? h("button", { class: "text-btn", type: "button", "aria-expanded": String(expanded), onClick: onToggle },
    expanded ? `只看最近的 ${near} 个` : `全部 ${r.levels.length} 个`) : null;
  return card(term("关键位", "pa:key_levels"), { label: "关键位", aside: more },
    h("div", { class: "table-wrap" }, h("table", { class: "data pa-levels" },
      h("thead", {}, h("tr", {}, h("th", {}, "价位"), h("th", { class: "num" }, "价格"), h("th", { class: "num" }, term("离收盘", "pa:distance_pct")),
        h("th", { class: "num" }, term("ATR", "pa:distance_atr")))),
      h("tbody", {}, ...rows))));
}

function closeRow(close, dg) {
  return h("tr", { class: "pa-close" }, h("td", {}, "收盘"), h("td", { class: "num" }, fmtPrice(close, dg)), h("td", {}), h("td", {}));
}

// ------------------------------------------------------------ 决策路径 ----
/** 决策路径：诊断六问 → 四道闸门 → 入场方式，一共 11 个节点（题目取 meta.tree）。走到的点亮，停下的那道闸门标出原因，
 *  后面没走到的留灰。animate：刚分析完时按顺序点亮一遍（样式在 pa.css；"减少动态效果"时直接是结果）。 */
export function pathCard(r, meta, { animate = false } = {}) {
  const reached = new Map(r.tree.nodes.map((n) => [n.node_id, n]));
  const steps = [...meta.tree].sort((a, b) => a.order - b.order);
  const stop = r.tree.stopped_at;
  const item = (t, i) => {
    const n = reached.get(t.node_id);
    const state = !n ? "skip" : t.stage === "diagnosis" ? "done" : n.passed ? "pass" : "fail";
    const answer = !n ? "没走到"
      : t.stage === "diagnosis" ? lab(meta, t.node_id, n.answer) || n.answer_text
      : n.answer_text || n.note || "";
    return h("li", { class: `pa-step is-${state}`, style: { "--i": String(i) } },
      h("span", { class: "pa-dot", "aria-hidden": "true" }, state === "pass" ? icon("check", { width: "2.4" }) : state === "fail" ? icon("close", { width: "2.4" }) : null),
      h("span", { class: "pa-no num", "aria-hidden": "true" }, String(t.order).padStart(2, "0")),
      h("span", { class: "pa-step-name" }, term(SHORT[t.node_id] || t.node_id, `pa:${t.node_id}`)),
      h("span", { class: "pa-step-answer" }, state === "pass" ? h("span", { class: "sr-only" }, "通过：") : state === "fail" ? h("span", { class: "sr-only" }, "没过：") : null, answer));
  };
  const diag = steps.filter((t) => t.stage === "diagnosis");
  const gates = steps.filter((t) => t.stage !== "diagnosis");
  const action = lab(meta, "action", r.tree.final_action);
  const order = r.tree.final_order_type && r.tree.final_order_type !== "none" ? `，${lab(meta, "order_type", r.tree.final_order_type)}` : "";
  const list = h("ol", { class: `pa-path${animate ? " lit" : ""}` },
    h("li", { class: "pa-stage", "aria-hidden": "true" }, "诊断"),
    ...diag.map((t, i) => item(t, i)),
    h("li", { class: "pa-stage", "aria-hidden": "true" }, "闸门"),
    ...gates.map((t, i) => item(t, diag.length + i)),
    h("li", { class: `pa-step pa-end is-${r.tree.final_action}`, style: { "--i": String(steps.length) } },
      h("span", { class: "pa-dot", "aria-hidden": "true" }),
      h("span", { class: "pa-no", "aria-hidden": "true" }),
      h("span", { class: "pa-step-name" }, "结论"),
      h("span", { class: "pa-step-answer" }, h("b", {}, action), order)));
  return card("决策路径", { aside: h("span", {}, stop ? `停在${GATE[stop] || SHORT[stop] || stop}` : "全部通过") }, list);
}

// ------------------------------------------------------------ 计划 / 草案 ----
/** 计划（按规则成立时）或草案（只有「极度激进」在硬规则没过时给，标明卡在哪一条）。都没有就不出这张卡。 */
export function planCard(r, meta) {
  const p = r.plan || r.draft;
  if (!p) return null;
  const draft = !r.plan;
  const close = r.features && r.features.close;
  const away = (v) => (isNum(close) && close > 0 && isNum(v) ? h("small", { class: "num" }, ` ${signed((v / close - 1) * 100)}%`) : null);
  const dg = digitsOf(r);
  const price = (v) => h("span", {}, h("b", { class: "num" }, fmtPrice(v, dg)), away(v));
  const basis = p.basis || {};
  return card(draft ? term("草案", "pa:draft") : "计划", { label: draft ? "草案" : "计划", cls: draft ? "pa-draft" : "pa-plan",
    aside: h("span", { class: "pa-tags" }, h("span", { class: "tag" }, lab(meta, "direction", p.direction)),
      p.order_type && p.order_type !== "none" ? h("span", { class: "tag" }, lab(meta, "order_type", p.order_type)) : null) },
    draft && (p.blocked_by || []).length ? h("div", { class: "notice-box pa-blocked" },
      h("b", {}, "没成立，卡在："), h("ul", {}, ...p.blocked_by.map((t) => h("li", {}, t)))) : null,
    h("dl", { class: "pa-dl pa-prices" },
      row(term("入场", "pa:entry"), price(p.entry)),
      row(term("止损", "pa:stop_loss"), price(p.stop_loss)),
      row(term("止盈", "pa:take_profit"), price(p.take_profit)),
      row(term("盈亏比", "pa:rr_ratio"), h("b", { class: "num" }, fmtNum(p.rr_ratio, 2))),
      row(term("仓位上限", "pa:position_size_pct"), h("span", {}, h("b", { class: "num" }, `${fmtNum(p.position_size_pct, 1)}%`),
        h("small", {}, `（单笔风险 ${fmtNum(p.risk_pct, 1)}%）`))),
      p.setup && p.setup.id && p.setup.id !== "none" ? row("入场形态", `${lab(meta, "setup", p.setup.id)}${p.setup.grade ? ` · ${lab(meta, "grade", p.setup.grade)}` : ""}`) : null),
    h("p", { class: "pa-sub" }, "怎么算的"),
    h("ul", { class: "pa-list pa-basis" },
      ...[["入场", basis.entry], ["止损", basis.stop_loss], ["止盈", basis.take_profit], ["仓位上限", basis.position]]
        .filter(([, t]) => t).map(([k, t]) => h("li", {}, h("b", {}, k), "：", t))));
}

// ---------------------------------------------------------------- 证据 ----
/** 证据：每条一行（样本外的笔数、胜率、平均每笔、对照、买入持有），没达标的写原因。fn：脚注（证据的说明在前几条）。 */
export function evidenceCard(r, meta, fn, noteCount) {
  const items = r.evidence || [];
  const ok = items.filter((e) => e.qualified).length;
  const refs = Array.from({ length: noteCount }, (_, i) => fn.ref(i + 1)).filter(Boolean);
  return card(h("span", {}, term("证据", "pa:evidence"), refs.length ? h("span", { class: "fn-refs" }, ...refs) : null),
    { label: "证据", aside: items.length ? h("span", {}, term("达标", "pa:qualified"), ` ${ok} / ${items.length}`) : null },
    items.length ? h("ul", { class: "pa-ev" }, ...items.map((e) => evidenceItem(e, meta, r.symbol)))
      : h("p", { class: "hint" }, "这次没有可用的证据。"));
}

/** 一条证据。形态统计（方案 5.6，12-08 改）：五个数按不重叠的笔数算（detail.counting = "independent"），
 *  逐日的数在 detail.daily，另起一行写明它不是独立样本；股票池的那条（symbol_scope 是 sector / market）
 *  另写名单多大、样本分布在多少只多少周、样本最多的几只，和它自己的局限（detail.notes）。 */
function evidenceItem(e, meta, symbol) {
  const c = e.context || {};
  const d = e.detail || {};
  const pool = e.symbol_scope && e.symbol_scope !== "single" ? d.pool || {} : null;
  const why = (e.fail_reason || "").replace(/^ev_\S+\s*/, "");
  const scope = `${e.out_of_sample ? "样本外" : "样本内"}${d.counting === "independent" ? "不重叠的" : ""}`;
  const nums = [
    h("span", {}, `${scope} `, h("b", { class: "num" }, String(e.sample_size)), " 笔"),
    h("span", {}, "胜率 ", h("b", { class: "num" }, rate(e.win_rate))),
    h("span", {}, "平均每笔 ", h("b", { class: pctCls(e.avg_return_pct) }, fmtPct(e.avg_return_pct))),
    isNum(c.baseline_avg_return_pct) ? h("span", {}, term("对照", "pa:baseline_avg_return_pct"), " ", h("b", { class: pctCls(c.baseline_avg_return_pct) }, fmtPct(c.baseline_avg_return_pct))) : null,
    isNum(c.buy_hold_pct) ? h("span", {}, term("买入持有", "pa:buy_hold_pct"), pool ? "（各只平均）" : " ", h("b", { class: pctCls(c.buy_hold_pct) }, fmtPct(c.buy_hold_pct))) : null,
    isNum(c.holding_days) ? h("span", {}, term("持有", "pa:holding_days"), " 约 ", h("b", { class: "num" }, String(c.holding_days)), " 根") : null,
    isNum(e.max_drawdown_pct) ? h("span", {}, pool ? "最大回撤（各只平均）" : "最大回撤 ", h("b", { class: "num" }, fmtPct(e.max_drawdown_pct))) : null,
  ];
  const daily = d.daily;
  return h("li", { class: e.qualified ? "is-ok" : "is-fail" },
    h("div", { class: "pa-ev-top" }, h("b", {}, e.label || lab(meta, "evidence_kind", e.kind)),
      h("span", { class: `tag ${e.qualified ? "tag-ok" : "tag-watch"}` }, e.qualified ? "达标" : "没达标")),
    h("p", { class: "pa-ev-nums" }, ...nums.filter(Boolean)),
    daily && isNum(daily.sample_size) ? h("p", { class: "pa-ev-sub" },
      `逐日的 ${daily.sample_size} 笔：胜率 ${rate(daily.win_rate)}，平均每笔 ${fmtPct(daily.avg_return_pct)}（相邻几天常是同一段行情，不是独立样本）`) : null,
    !e.qualified && why ? h("p", { class: "pa-ev-why" }, why) : null,
    pool ? poolFacts(e, d, pool, symbol) : null);
}

/** 股票池那条证据另给的：名单多大、实际用到几只、样本分布在几只几周（同一天的样本会一起涨跌，周数比笔数更说明独立性），
 *  样本最多的几只（看是不是集中在少数几只上；点了分析那一只，正在看的这只标"这只"、不做成链接），和这条统计自己的局限。 */
function poolFacts(e, d, pool, symbol) {
  const st = d.stocks || {};
  const spread = [
    isNum(pool.members) ? `名单 ${pool.members} 只` : null,
    isNum(st.used) ? `用到 ${st.used} 只` : null,
    isNum(st.with_samples) ? `有样本的 ${st.with_samples} 只` : null,
  ].filter(Boolean).join("，");
  const weeks = isNum(d.distinct_weeks) ? `样本落在 ${d.distinct_weeks} 个不同的周` : "";
  const top = (d.top_stocks || []).filter((x) => x && x.symbol && isNum(x.sample_size));
  const topSum = top.reduce((s, x) => s + x.sample_size, 0);
  const share = top.length && e.sample_size > 0 ? `（这 ${top.length} 只占 ${Math.round((topSum / e.sample_size) * 100)}%）` : "";
  const notes = (d.notes || []).filter(Boolean);
  const same = (s) => Boolean(symbol) && String(s).toUpperCase() === String(symbol).toUpperCase();
  return [
    spread || weeks ? h("p", { class: "pa-ev-sub" }, [spread, weeks].filter(Boolean).join("；")) : null,
    top.length ? h("p", { class: "pa-ev-sub pa-ev-top5" }, "样本最多的：",
      ...top.flatMap((x, i) => [i ? "、" : "",
        ...(same(x.symbol) ? [`${x.symbol}（这只）${x.sample_size} 笔`]
          : [h("a", { href: `#/pa/${encodeURIComponent(x.symbol)}`, title: `分析 ${x.symbol}` }, x.symbol), ` ${x.sample_size} 笔`])]), share) : null,
    notes.length ? h("ul", { class: "pa-ev-notes", "aria-label": "这条统计的局限" }, ...notes.map((t) => h("li", {}, t))) : null,
  ];
}

// ---------------------------------------------------------- 和上一次比 ----
export function previousCard(r, meta) {
  const p = r.previous;
  if (!p) return null;
  const pred = p.prediction || {};
  const lines = [["next_bar", "下一根", "next_bar"], ["next_phase", "下一段", "cycle_position"]].map(([k, name, group]) => {
    const x = pred[k];
    if (!x) return null;
    const said = x.unpredictable ? "看不出来" : lab(meta, group, x.predicted);
    const real = x.actual ? lab(meta, group, x.actual) : null;
    const verdict = x.unpredictable || !real ? "" : x.hit ? "，中了" : "，没中";
    return h("li", {}, `那次预测${name}：${said}`, real ? `；实际${real}${verdict}` : "；还没到对答案的时候");
  }).filter(Boolean);
  return card("和上一次比", { aside: h("a", { class: "text-btn", href: `#/pa/run/${encodeURIComponent(p.record_id)}` }, "打开那一次") },
    h("p", { class: "pa-prev" }, p.note),
    lines.length ? h("ul", { class: "pa-list" }, ...lines) : null);
}

// ---------------------------------------------------------------- 预测 ----
const NEXT = [
  { key: "next_bar", title: "下一根 K 线", group: "next_bar", order: ["up", "down", "flat"], field: "pa:next_bar" },
  { key: "next_phase", title: "下一段行情", group: "cycle_position", order: ["impulse", "pullback", "consolidation", "reversal_watch"], field: "pa:next_phase" },
];

/** 预测：概率（附不分条件的基准）、样本数、历史命中率和对照、"不是买卖依据"那句话（meta.prediction_note）一起看到（方案 8.3）。
 *  stats：/api/pa/predictions/stats 的结果，还没取到是 null。 */
export function predictionCard(r, meta, stats) {
  const blocks = NEXT.map((spec) => {
    const x = r[spec.key];
    if (!x) return null;
    const probs = x.probabilities;
    const base = (x.basis && x.basis.base_rate) || {};
    const top = !x.unpredictable && probs ? spec.order.reduce((a, b) => ((probs[b] || 0) > (probs[a] || 0) ? b : a), spec.order[0]) : null;
    const horizon = x.basis && x.basis.horizon ? `（${x.basis.horizon} 根以后）` : "";
    return h("div", { class: "pa-pred" },
      h("div", { class: "pa-pred-head" }, h("h3", {}, term(spec.title, spec.field), horizon),
        h("span", { class: `pa-pred-verdict${x.unpredictable ? " is-none" : ""}` }, x.unpredictable ? "看不出来" : `${lab(meta, spec.group, top)} ${probs[top]}%`)),
      probs ? h("ul", { class: "pa-meters", "aria-label": `${spec.title}的历史频率` }, ...spec.order.filter((k) => isNum(probs[k])).map((k) => h("li", { class: k === top ? "is-top" : "" },
        h("span", { class: "pa-meter-name" }, lab(meta, spec.group, k)),
        h("span", { class: `pa-meter pa-meter-${k}` }, h("i", { style: { transform: `scaleX(${Math.max(0, Math.min(100, probs[k])) / 100})` } }),
          isNum(base[k]) ? h("em", { title: `不分条件时 ${base[k]}%`, style: { left: `${Math.max(0, Math.min(100, base[k]))}%` } }) : null),
        h("span", { class: "pa-meter-val num" }, `${probs[k]}%`, isNum(base[k]) ? h("small", {}, ` / ${base[k]}%`) : null)))) : null,
      h("p", { class: "pa-pred-why" }, x.reasoning));
  }).filter(Boolean);
  return card("预测", { cls: "pa-predict", aside: h("span", {}, "历史频率") },
    h("p", { class: "pa-callout" }, meta.prediction_note),
    ...blocks,
    blocks.some((b) => b.querySelector(".pa-meters")) ? h("p", { class: "pa-sub pa-legend-note" }, "柱子是这次的条件下的频率，竖线和斜杠后面的数是不分条件时的基准。") : null,
    hitLine(stats, meta));
}

function hitLine(stats, meta) {
  if (!stats) return h("p", { class: "pa-hits hint" }, "正在读这只股票以前的预测记录…");
  const one = (x, name) => {
    if (!x || !x.resolved) return null;
    const b = x.baseline || {};
    return h("li", {}, `${name}：对过答案的 ${x.resolved} 次里，能判断的 ${x.predictable} 次`,
      isNum(x.hit_rate) ? h("span", {}, `，命中 ${x.hits} 次（${rate(x.hit_rate)}）`) : null,
      isNum(b.hit_rate) ? h("span", {}, `；对照 ${rate(b.hit_rate)}`) : null,
      isNum(x.brier) ? h("span", {}, "；", term("Brier", "pa:brier"), ` ${fmtNum(x.brier, 3)}`, isNum(b.brier) ? `，对照 ${fmtNum(b.brier, 3)}` : "") : null);
  };
  const lines = [one(stats.next_bar, "下一根"), one(stats.next_phase, "下一段")].filter(Boolean);
  const rule = (stats.next_bar && stats.next_bar.baseline && stats.next_bar.baseline.rule) || "";
  if (!lines.length) {
    const last = (stats.notes || [])[stats.notes.length - 1];
    return h("p", { class: "pa-hits hint" }, `这只股票记下了 ${stats.recorded || 0} 次预测。`, last || "");
  }
  return h("div", { class: "pa-hits" }, h("p", { class: "pa-sub" }, `历史命中率（对照：${rule}）`), h("ul", { class: "pa-list" }, ...lines));
}

// ------------------------------------------------------------- 后来怎样 ----
/** 回放一条记录时：那次的计划后来怎样（/api/pa/runs/{id}/track）。track 为 null 表示还在取。 */
export function trackCard(track, meta) {
  if (!track) return card("后来怎样", {}, h("p", { class: "hint" }, "正在按之后的 K 线跟踪…"));
  const ex = track.exit;
  return card("后来怎样", { aside: track.status ? h("b", {}, lab(meta, "status", track.status)) : null },
    track.status ? h("dl", { class: "pa-dl" },
      track.entry_date ? row("成交", track.entry_date) : null,
      isNum(track.bars_since) ? row("过了", `${track.bars_since} 根`) : null,
      ex ? row("出场", `${lab(meta, "exit_kind", ex.kind)} · ${ex.date} · ${fmtPrice(ex.price)}`) : null,
      isNum(track.r_multiple) ? row(term("赚了几倍风险", "pa:r_multiple"), h("b", { class: pctCls(track.r_multiple) }, `${signed(track.r_multiple)}R`)) : null) : null,
    (track.notes || []).length ? h("ul", { class: "pa-list" }, ...track.notes.map((t) => h("li", {}, t))) : null);
}

// ---------------------------------------------------------- 检查和局限 ----
export function checksCard(r, meta, fn) {
  const checks = r.checks || [];
  const ok = checks.filter((c) => c.ok).length;
  return card("一致性检查和局限", { aside: checks.length ? h("span", {}, `${ok} / ${checks.length} 通过`) : null },
    h("ul", { class: "pa-checks" }, ...checks.map((c) => h("li", { class: c.ok ? "is-ok" : "is-fail" },
      icon(c.ok ? "check" : "alert"), h("span", {}, h("span", { class: "sr-only" }, c.ok ? "通过：" : "没通过："), c.message)))),
    fn.list ? h("p", { class: "pa-sub" }, "局限和口径") : null,
    fn.list,
    h("p", { class: "pa-disclaimer" }, r.disclaimer || meta.disclaimer));
}

/** 回放时页头下面的一条：这是哪天的记录，可以按现在的行情重新分析。 */
export function replayBar(r, meta, { onRerun, onLatest }) {
  return h("div", { class: "pa-replay", role: "status" }, icon("history"),
    h("span", {}, `这是 ${r.as_of} 那根 K 线的分析记录（${r.name} · ${tfName(meta, r.timeframe)} · ${(r.stance || {}).label || ""}）`),
    h("span", { class: "grow" }),
    onLatest ? h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: onLatest }, "回到最新一次") : null,
    h("button", { class: "btn btn-small", type: "button", onClick: onRerun }, "按现在的行情重新分析"));
}

export { fill };
