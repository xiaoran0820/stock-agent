// 价格行为页右边那一列卡片（方案 4.4）：结论、AI 模式（只在 AI 模式下）、诊断、关键位、决策路径、计划 / 草案、证据、
// 和上一次比、预测、后来怎样（回放记录时）、一致性检查和局限。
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
/** 全部周期：分钟的（meta.intraday_timeframes，5m~60m）在前，日线、周线、月线在后（和看盘软件的周期列表一样从短到长）。 */
export const allTimeframes = (meta) => [...(meta.intraday_timeframes || []), ...(meta.timeframes || [])];
export const tfName = (meta, id) => (allTimeframes(meta).find((t) => t.id === id) || {}).label || id;
/** 分钟周期几分钟一根（5m → 5）；日线、周线、月线是 0。 */
export const minutesOf = (meta, id) => ((meta.intraday_timeframes || []).some((t) => t.id === id) && /^\d+m$/.test(id) ? parseInt(id, 10) : 0);
/** 这次用的模式怎么叫：程序模式、AI 模式；没成的照 labels.mode（"AI 没成，用的是程序的结果"）。short：记录列表、回放条里用的短名。 */
export const modeName = (meta, mode, short = false) => {
  if (mode === "ai_degraded") return short ? "AI 没成" : lab(meta, "mode", mode);
  const name = lab(meta, "mode", mode || "program");
  return /[A-Za-z0-9]$/.test(name) ? `${name} 模式` : `${name}模式`;
};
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
    h("span", {}, term(modeName(meta, r.mode), "pa:mode")));
  const effects = (stance.effects || []).length || (meta.hard_rules || []).length ? h("details", { class: "pa-more" },
    h("summary", {}, `「${stance.label}」这一档改了哪几条门槛`),
    h("ul", { class: "pa-list" }, ...(stance.effects || []).map((t) => h("li", {}, t))),
    meta.hard_rules && meta.hard_rules.length ? h("p", { class: "pa-sub" }, "四档都一样的硬规则") : null,
    meta.hard_rules && meta.hard_rules.length ? h("ul", { class: "pa-list" }, ...meta.hard_rules.map((t) => h("li", {}, t))) : null) : null;
  return card("结论", { cls: "pa-conclusion", aside: r.record_id ? h("span", { class: "pa-id", title: `记录编号 ${r.record_id}` }, r.as_of) : null },
    verdict,
    h("p", { class: "pa-reason" }, r.tree.reason || d.notes || ""),
    // 分钟周期"股票池的形态统计只有日线"那句（intraday.pool_note，notes 里也有）挪到证据卡上股票池那条该在的地方，这里不重复；
    // 下标照原来的算（第一条、AI 没成那条的样式按位置给）
    h("ul", { class: "pa-notes" }, ...(r.notes || []).map((t, i) => [t, i]).filter(([t]) => !poolNote(r) || t !== poolNote(r))
      .map(([t, i]) => h("li", { class: i === 0 ? "first" : i === 1 && r.mode === "ai_degraded" ? "is-watch" : "" }, t))),
    facts,
    effects,
    h("div", { class: "pa-actions" },
      h("button", { class: "btn btn-small", type: "button", onClick: onAsk }, icon("chat"), "问助手")));
}

// ------------------------------------------------------------- AI 模式 ----
const STAGE = { diagnosis: "诊断", decision: "决策" };

/** AI 模式这次是怎么走的（方案 8.2，后端 server/pa/ai.py）：模型和程序模式各说了什么、最后用的是哪个；两步各问了几次、
 *  程序核对出哪些问题；用了多少 token。程序改了模型的哪几处（ai.overrides）后端已经写进结论的提示，这里不再列一遍。
 *  没成（ai_degraded）的只有问的过程和用量，原因在结论的提示里。程序模式不出这张卡。 */
export function aiCard(r, meta) {
  const ai = r.ai;
  if (!ai || !r.mode || r.mode === "program") return null;
  const ok = r.mode === "ai";
  const aside = [
    ai.model ? h("span", { class: "pa-ai-model", title: [ai.provider, ai.model].filter(Boolean).join(" · ") }, ai.model) : null,
    ok ? null : h("span", { class: "tag tag-watch" }, "没用上"),
  ].filter(Boolean);
  return card("AI 模式", { cls: "pa-ai", aside: aside.length ? aside : null },
    ok && ai.program ? versus(r, meta) : null,
    h("p", { class: "pa-sub" }, "问了几次"),
    h("dl", { class: "pa-dl" }, ...stageRows(r), usageRow(r.usage)),
    problemList(ai.stages || []));
}

/** 模型、程序模式、最后用的三列对照：趋势和周期位置用模型的（和摆动点对不上时不出计划），把握度用两者中低的，
 *  结论是程序重算闸门以后的。两边不一样的行垫一层底。第二步没问模型（闸门一没过、指数）时模型那一格写"没问"。 */
function versus(r, meta) {
  const ai = r.ai;
  const p = ai.program;
  const d = r.diagnosis || {};
  const dec = r.decision || {};
  const skipped = (ai.stages || []).find((s) => s.stage === "decision" && s.skipped);
  // 每格是 { key（比两边一不一样用）, node }；结论的方向另起一行小字（"按规则成立 · 做空"挤在一格里会折出一个"空"字）
  const txt = (t) => ({ key: t, node: t });
  const act = (a, dir) => {
    const side = a === "trade" && dir && dir !== "none" ? dir : "";
    return { key: `${a}|${side}`, node: [lab(meta, "action", a), side ? h("span", { class: "pa-vs-sub" }, lab(meta, "direction", side)) : null] };
  };
  const conf = (v) => txt(isNum(v) ? fmtNum(v, 2) : "--");
  const said = skipped ? null : ai.proposal ? act("trade", ai.proposal.direction) : act(dec.action, dec.direction);
  const trend = (t) => txt(lab(meta, "trend", t));
  const cycle = (c) => txt(lab(meta, "cycle_position", c));
  const rows = [
    ["趋势", trend(d.trend), trend(p.trend), trend(d.trend)],
    [term("周期位置", "pa:cycle_position"), cycle(d.cycle_position), cycle(p.cycle_position), cycle(d.cycle_position)],
    [term("把握度", "pa:confidence"), conf(d.confidence), conf(p.confidence), conf(isNum(ai.confidence_used) ? ai.confidence_used : d.confidence)],
    ["结论", said, act(p.action, p.direction), act(dec.action, dec.direction)],
  ];
  const table = h("div", { class: "table-wrap pa-vs-wrap" }, h("table", { class: "data pa-vs" },
    h("thead", {}, h("tr", {}, h("th", {}, h("span", { class: "sr-only" }, "项目")), h("th", {}, "模型"), h("th", {}, "程序模式"),
      h("th", {}, term("最后用的", "pa:ai_overrides")))),
    h("tbody", {}, ...rows.map(([name, m, prog, used]) => {
      const diff = m !== null && m.key !== prog.key;
      return h("tr", { class: diff ? "is-diff" : "" },
        h("td", {}, name, diff ? h("span", { class: "sr-only" }, "（模型和程序不一样）") : null),
        h("td", {}, m === null ? h("span", { class: "pa-muted", title: skipped.skipped }, "没问") : m.node),
        h("td", {}, prog.node), h("td", {}, h("b", {}, used.node)));
    }))));
  const why = p.reason && p.reason !== (r.tree || {}).reason ? h("p", { class: "pa-ai-why" }, "程序模式自己算的：", p.reason) : null;
  return [table, why];
}

/** 两步各问了几次。第二步没问模型的（闸门一没过、指数）写原因。没成的那一步：一次都没问成（接口出错、超时）或者
 *  问到最后还有问题。成了的那一步最后一次还带问题，只可能是只剩预测没过、诊断收下了（预测换成按历史数的，结论的提示里写着）。 */
function stageRows(r) {
  const stages = (r.ai && r.ai.stages) || [];
  if (!stages.length) return [row("模型", "这次没有问到模型")];
  const failed = r.mode !== "ai";
  const lastAsked = stages.map((s) => !s.skipped).lastIndexOf(true);
  return stages.map((s, i) => {
    const name = STAGE[s.stage] || s.stage;
    if (s.skipped) return row(name, [h("span", {}, "没问模型"), h("span", { class: "pa-row-sub" }, s.skipped)]);
    const n = (s.attempts || []).length;
    const last = n ? s.attempts[n - 1] : null;
    const bad = Boolean(last && last.problems && last.problems.length);
    if (failed && i === lastAsked && (!n || bad)) return row(name, h("span", { class: "pa-bad" }, n ? `问了 ${n} 次都没过` : "没问成"));
    return row(name, bad ? `问了 ${n} 次，诊断收下了，没过的预测改用按历史数的` : n === 1 ? "问了 1 次，过了" : `问了 ${n} 次，第 ${n} 次过了`);
  });
}

function usageRow(u) {
  if (!u || !isNum(u.calls)) return null;
  return row(term("用量", "pa:usage"), h("span", {}, h("b", { class: "num" }, String(u.calls)), " 次调用，输入 ",
    h("b", { class: "num" }, fmtNum(u.input_tokens, 0)), "、输出 ", h("b", { class: "num" }, fmtNum(u.output_tokens, 0)), " token"));
}

/** 程序核对没过的那几次：哪一步第几次、具体哪几条（发回给模型重问的就是这些；措辞问题后端已经打了码）。 */
function problemList(stages) {
  const items = stages.flatMap((s) => (s.attempts || []).filter((a) => a.problems && a.problems.length)
    .map((a) => h("li", {}, h("b", {}, `${STAGE[s.stage] || s.stage}第 ${a.attempt} 次`), "：", a.problems.join("；"))));
  if (!items.length) return null;
  return h("details", { class: "pa-more" }, h("summary", {}, `程序核对没过的 ${items.length} 次`),
    h("ul", { class: "pa-list pa-ai-problems" }, ...items));
}

// ---------------------------------------------------------------- 诊断 ----
export function diagnosisCard(r, meta) {
  const diag = r.diagnosis;
  const nodes = r.tree.nodes.filter((n) => n.stage === "diagnosis");
  const used = r.ai && isNum(r.ai.confidence_used) ? r.ai.confidence_used : diag.confidence;
  const own = isNum(used) && isNum(diag.confidence) && Math.abs(used - diag.confidence) > 1e-9
    ? h("small", {}, "（模型给 ", h("span", { class: "num" }, fmtNum(diag.confidence, 2)), "）") : null;
  return card("诊断", { aside: isNum(used) ? h("span", {}, term("把握度", "pa:confidence"), " ", h("b", { class: "num" }, fmtNum(used, 2)), own) : null },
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
      p.order_type && p.order_type !== "none" ? h("span", { class: "tag" }, lab(meta, "order_type", p.order_type)) : null,
      p.source === "ai" ? h("span", { class: "tag", title: "入场、止损、止盈由模型填写，程序核对过、闸门由程序重算" }, "模型填的") : null) },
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
      : h("p", { class: "hint" }, "这次没有可用的证据。"),
    // 分钟周期不问股票池（数据仓只存日线）：在股票池那条该在的地方照写后端的那句，不出空的一块
    poolNote(r) ? h("p", { class: "hint pa-ev-scope" }, poolNote(r)) : null);
}

/** 分钟周期的结果里"股票池的形态统计为什么没有"那句（intraday.pool_note）；日线、周线、月线没有。 */
const poolNote = (r) => (r.intraday && r.intraday.pool_note) || "";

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
    return h("li", {}, `那次${x.method === "ai" ? "模型" : ""}预测${name}：${said}`, real ? `；实际${real}${verdict}` : "；还没到对答案的时候");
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
 *  AI 模式下一块预测可能是模型给的（basis.method = "ai"）：柱子是模型的概率，下面另写一行程序按历史数的频率（basis.conditional）
 *  对照；模型给的那块没过核对时换成按历史数的，所以两块可能一块一种，那时各自标出来。
 *  每块自己带的 note 和 meta 的那句不一样时都列出来（后端以后给模型的预测换说法时不用改这里）。
 *  stats：/api/pa/predictions/stats 的结果，还没取到是 null。 */
export function predictionCard(r, meta, stats) {
  const specs = NEXT.filter((spec) => r[spec.key]);
  const byModel = (x) => Boolean(x.basis && x.basis.method === "ai");
  const kinds = new Set(specs.map((spec) => (byModel(r[spec.key]) ? "ai" : "history")));
  const mixed = kinds.size > 1;
  const notes = [];
  for (const spec of specs) { const t = r[spec.key].note || meta.prediction_note; if (t && !notes.includes(t)) notes.push(t); }
  if (!notes.length && meta.prediction_note) notes.push(meta.prediction_note);
  const blocks = specs.map((spec) => {
    const x = r[spec.key];
    const ai = byModel(x);
    const probs = x.probabilities;
    const base = (x.basis && x.basis.base_rate) || {};
    const top = !x.unpredictable && probs ? spec.order.reduce((a, b) => ((probs[b] || 0) > (probs[a] || 0) ? b : a), spec.order[0]) : null;
    const horizon = x.basis && x.basis.horizon ? `（${x.basis.horizon} 根以后）` : "";
    const cond = ai && x.basis ? x.basis.conditional : null;
    const tag = ai ? h("span", { class: "tag pa-pred-src" }, "模型给的") : mixed ? h("span", { class: "tag pa-pred-src" }, "按历史数的") : null;
    return h("div", { class: "pa-pred" },
      h("div", { class: "pa-pred-head" }, h("h3", {}, term(spec.title, spec.field), horizon, tag),
        h("span", { class: `pa-pred-verdict${x.unpredictable ? " is-none" : ""}` }, x.unpredictable ? "看不出来" : `${lab(meta, spec.group, top)} ${probs[top]}%`)),
      probs ? h("ul", { class: "pa-meters", "aria-label": `${spec.title}${ai ? "，模型给的概率" : "的历史频率"}` }, ...spec.order.filter((k) => isNum(probs[k])).map((k) => h("li", { class: k === top ? "is-top" : "" },
        h("span", { class: "pa-meter-name" }, lab(meta, spec.group, k)),
        h("span", { class: `pa-meter pa-meter-${k}` }, h("i", { style: { transform: `scaleX(${Math.max(0, Math.min(100, probs[k])) / 100})` } }),
          isNum(base[k]) ? h("em", { title: `不分条件时 ${base[k]}%`, style: { left: `${Math.max(0, Math.min(100, base[k]))}%` } }) : null),
        h("span", { class: "pa-meter-val num" }, `${probs[k]}%`, isNum(base[k]) ? h("small", {}, ` / ${base[k]}%`) : null)))) : null,
      cond && spec.order.some((k) => isNum(cond[k])) ? h("p", { class: "pa-pred-hist" }, "按历史数的（程序模式给的）：",
        spec.order.filter((k) => isNum(cond[k])).map((k) => `${lab(meta, spec.group, k)} ${cond[k]}%`).join("、")) : null,
      h("p", { class: "pa-pred-why" }, ai ? `模型的理由：${x.reasoning || ""}` : x.reasoning));
  });
  const aside = kinds.has("ai") ? (mixed ? "模型的估计和历史频率" : "模型的估计") : "历史频率";
  const legend = kinds.has("ai")
    ? `${mixed ? "按历史数的那块，柱子是这次的条件下的频率；模型给的那块，柱子是模型的概率。" : "柱子是模型给的概率。"}竖线和斜杠后面的数是不分条件时的基准。`
    : "柱子是这次的条件下的频率，竖线和斜杠后面的数是不分条件时的基准。";
  return card("预测", { cls: "pa-predict", aside: h("span", {}, aside) },
    h("div", { class: "pa-callout" }, ...notes.map((t) => h("p", {}, t))),
    ...blocks,
    blocks.some((b) => b.querySelector(".pa-meters")) ? h("p", { class: "pa-sub pa-legend-note" }, legend) : null,
    hitLine(stats, meta));
}

/** 历史命中率。AI 模式下模型给的预测和按历史数的分开记、分开对答案（stats.ai，没有模型的记录时是 null）：
 *  那时分成"按历史数的""模型给的"两组，对照的规则一样就只在小标题里写一次。 */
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
  const ruleOf = (x) => (x && x.next_bar && x.next_bar.baseline && x.next_bar.baseline.rule) || "";
  const ai = stats.ai && stats.ai.recorded ? stats.ai : null;
  const lines = [one(stats.next_bar, "下一根"), one(stats.next_phase, "下一段")].filter(Boolean);
  const aiLines = ai ? [one(ai.next_bar, "下一根"), one(ai.next_phase, "下一段")].filter(Boolean) : [];
  const all = stats.notes || [];
  // 后端 notes 里的几句都按开头认、照写（认不出时条数那句用自己的话，别的就不写）。以前取"最后一句"，后端加了句子以后会取到别的
  // （28eb04b 以后最后一句可能是模型给的那句，会跑进按历史数的那一段），所以逐句认：
  //   · 核对不了的（分钟周期，带 symbol 查才有）：按历史数的是 unresolvable，模型给的是 ai.unresolvable（28eb04b 起分开数）；
  //   · "其余 N 条还没到对答案的时候" / "记下的预测还都没到对答案的时候"：接在核对不了那句后面（"其余"指的是它）；
  //   · "分钟周期的预测要趁……"那条规则：只在没有核对不了的时候写（两句的原因是同一个，不一起放）。
  const pick = (prefix) => all.find((t) => t.startsWith(prefix)) || "";
  const end = (t) => (!t || /[。！？]$/.test(t) ? t : `${t}。`);
  const lostN = isNum(stats.unresolvable) && stats.unresolvable > 0 ? stats.unresolvable : 0;
  const lost = lostN ? pick(`${lostN} 条`) || `${lostN} 条分钟周期的预测核对不了，不进命中率` : "";
  const wait = pick("其余 ") || pick("记下的预测还都没到");
  const minuteRule = pick("分钟周期的预测");
  const aiLostN = ai && isNum(ai.unresolvable) && ai.unresolvable > 0 ? ai.unresolvable : 0;
  const aiLost = aiLostN ? pick("AI 模式下模型给的另有") || `模型给的另有 ${aiLostN} 条核对不了` : "";
  const note = (t) => (t ? h("p", { class: "hint pa-hits-minute" }, end(t)) : null);
  // 按历史数的一条都没对过：记了几次，后面接核对不了的、"其余"那句
  const histNone = h("p", { class: "hint" }, `这只股票记下了 ${stats.recorded || 0} 次${ai ? "按历史数的" : ""}预测。`, end(lost), end(wait));
  const aiNone = ai ? h("p", { class: "hint" }, `模型给的预测记下了 ${ai.recorded} 次，还没有对过答案的。`, end(aiLost)) : null;
  // 规则放在最后（两组都适用），只在按历史数的没有核对不了的时候写；核对不了的那句跟着按历史数的那一组（一条都没对过时在 histNone 里，
  // 有对过的时候接在它的列表后面，不放到最后——有模型给的那一组时，放最后会像是在说模型给的）
  const minute = note(lost ? "" : minuteRule);
  if (!lines.length && !aiLines.length) return h("div", { class: "pa-hits hint" }, histNone, aiNone, minute);
  const rule = ruleOf(stats) || ruleOf(ai);
  const aiRule = ruleOf(ai);
  return h("div", { class: "pa-hits" },
    h("p", { class: "pa-sub" }, `历史命中率（对照：${rule}）`),
    ai ? h("p", { class: "pa-hits-group" }, "按历史数的") : null,
    lines.length ? h("ul", { class: "pa-list" }, ...lines) : histNone,
    lines.length ? note(lost) : null,
    ai ? h("p", { class: "pa-hits-group" }, `模型给的（记下 ${ai.recorded} 次）${aiRule && aiRule !== rule ? `，对照：${aiRule}` : ""}`) : null,
    ai ? (aiLines.length ? h("ul", { class: "pa-list" }, ...aiLines) : h("p", { class: "hint" }, "还没有对过答案的。", end(aiLost))) : null,
    aiLines.length ? note(aiLost) : null,
    minute);
}

// ------------------------------------------------------------- 后来怎样 ----
/** 回放一条记录时：那次的计划后来怎样（/api/pa/runs/{id}/track）。track 为 null 表示还在取。 */
export function trackCard(track, meta) {
  if (!track) return card("后来怎样", {}, h("p", { class: "hint" }, "正在按之后的 K 线跟踪…"));
  const ex = track.exit;
  // 分钟周期的记录，分析的那根滚出能取到的那一段以后 status 是 "unknown"（标签"跟踪不了"），原因照写 notes[0]；
  // 那时没有成交、出场这些，不出空的明细表
  const rows = track.status ? [
    track.entry_date ? row("成交", track.entry_date) : null,
    isNum(track.bars_since) ? row("过了", `${track.bars_since} 根`) : null,
    ex ? row("出场", `${lab(meta, "exit_kind", ex.kind)} · ${ex.date} · ${fmtPrice(ex.price)}`) : null,
    isNum(track.r_multiple) ? row(term("赚了几倍风险", "pa:r_multiple"), h("b", { class: pctCls(track.r_multiple) }, `${signed(track.r_multiple)}R`)) : null,
  ].filter(Boolean) : [];
  return card("后来怎样", { aside: track.status ? h("b", {}, lab(meta, "status", track.status)) : null },
    rows.length ? h("dl", { class: "pa-dl" }, ...rows) : null,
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
    h("span", {}, `这是 ${r.as_of} 那根 K 线的分析记录（${r.name} · ${tfName(meta, r.timeframe)} · ${(r.stance || {}).label || ""}`
      + `${r.mode && r.mode !== "program" ? ` · ${modeName(meta, r.mode, true)}` : ""}）`),
    h("span", { class: "grow" }),
    onLatest ? h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: onLatest }, "回到最新一次") : null,
    h("button", { class: "btn btn-small", type: "button", onClick: onRerun }, "按现在的行情重新分析"));
}

export { fill };
