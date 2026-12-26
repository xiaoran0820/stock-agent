// 因子、模型评估的结果（两栏共用，留出期验证、运行记录里看一次运行也用它）：
// 检查（及格线）、关键数、累计 IC、分层净值、换手、逐年、衰减、模型的训练记录、某一天的排名、说明。
// 字段的意思写在各处的小字里；及格线、说明全文照后端给的（checks 的 need / meaning、notes）。

import { fill, h, icon, isNum, openMenu, toast } from "../ui.js";
import { downloadUrl, qa } from "./api.js";
import { bars, Charts, lineChart, rolling } from "./charts.js";
import { checksTable, dateInput, errorView, fx, int, metrics, notes, openInNotebook, panel, pct, ret, saveToLibrary, spct, table } from "./common.js";
import { EXECUTION_NAMES } from "./forms.js";

export const KIND_NAMES = { factor: "因子", model: "模型", strategy: "策略", result: "结果" };

/** 几只。「按当时的成分股」的池给两个数：面板里是进过名单的全部股票，每天参加计算的只有当天名单里的（后端的 settings.listed）。 */
export function countText(settings, data = null) {
  const s = settings || {};
  const d = data || {};
  const n = isNum(s.symbols) ? s.symbols : isNum(s.assets) ? s.assets : (isNum(d.symbols) ? d.symbols : null);
  if (n === null) return "";
  return isNum(s.listed) ? `进过名单的 ${n} 只，每天名单里约 ${s.listed} 只` : `${n} 只`;
}

/** 结果顶上的一行：哪个池、哪段、几只、几天。 */
export function dataLine(result, ctx = null) {
  const d = result.data || {};
  const pool = ctx ? (ctx.stored().find((p) => p.id === d.pool) || {}).name : null;
  const s = result.settings || {};
  return [pool || d.pool, s.start && s.end ? `${s.start} ~ ${s.end}` : (d.first && d.last ? `${d.first} ~ ${d.last}` : ""),
    countText(s, d), d.digest ? `数据指纹 ${d.digest.slice(0, 8)}` : ""].filter(Boolean).join(" · ");
}

/** 留出期的状态（结果旁边）：设了的话说清这里只用到它以前、这个池看过几次。 */
export function holdoutLine(hd) {
  if (!hd || !hd.set) return null;
  const looks = [`这个池在留出期上看过 ${hd.pool_looks || 0} 次`, isNum(hd.spec_looks) ? `这个规格 ${hd.spec_looks} 次` : ""].filter(Boolean).join("，");
  return h("p", { class: "hint q-holdout-line" }, `留出期从 ${hd.start} 起，这里的数只用到它以前。${looks}。`);
}

/** 用了 Python 代码的结果带的偷看未来检查：过了一句话，没过放在最前面、琥珀色。 */
export function lookaheadBox(result) {
  const look = result.lookahead;
  if (!look) return null;
  return h("div", { class: look.ok ? "q-done" : "notice-box q-warn" },
    h("p", {}, look.ok ? "偷看未来的检查过了：" : "没过偷看未来的检查，这次的数不能信，也存不进成果库：", look.text),
    result.code_run && result.code_run.stdout ? h("details", {}, h("summary", {}, "代码打印的东西"), h("pre", { class: "q-trace" }, result.code_run.stdout)) : null);
}

/** 结果的动作：存进成果库、在笔记本中打开、导出 CSV、看这次运行。 */
function actions(ctx, result, runId, kind) {
  const tools = [];
  tools.push(h("button", { class: "btn btn-small", type: "button", disabled: result.lookahead && !result.lookahead.ok ? true : null,
    title: result.lookahead && !result.lookahead.ok ? "没过偷看未来的检查，存不进去" : null,
    onClick: () => saveToLibrary(ctx.app, { kind, spec: result.spec, name: kind === "model" ? "模型" : (result.spec && result.spec.formula) || "" }, KIND_NAMES) },
  icon("save"), "存进成果库"));
  if (runId) {
    tools.push(h("button", { class: "btn btn-small", type: "button", onClick: () => openInNotebook(ctx.app, () => qa.runNotebook(runId)) },
      icon("panel"), "在笔记本中打开"));
    const more = h("button", { class: "icon-btn", type: "button", "aria-label": "导出和更多" }, icon("more"));
    // 拿这次的规格去留出期上验证：先填回那一栏的表单（留出期页拿它当底），再选中这一项跳过去
    const toHoldout = async () => {
      const part = await ctx.load(kind);
      if (part && part.loadSpec && result.spec) part.loadSpec(result.spec);
      const ho = await ctx.load("holdout");
      if (ho && ho.pick) ho.pick(kind);
      ctx.go("holdout");
    };
    more.addEventListener("click", () => openMenu(more, [
      { label: "导出每天的 IC（CSV）", icon: "external", onClick: () => saveCsv(qa.jobCsvUrl(runId, "ic"), `ic-${runId}.csv`) },
      { label: "导出分层净值（CSV）", icon: "external", onClick: () => saveCsv(qa.jobCsvUrl(runId, "groups"), `groups-${runId}.csv`) },
      { separator: true },
      ctx.has && ctx.has("holdout") && result.spec && { label: "在留出期上验证", icon: "flag", onClick: toHoldout },
      { label: "看这次运行的记录", icon: "history", onClick: () => ctx.go(`runs/${encodeURIComponent(runId)}`) },
    ], "结果的更多操作"));
    tools.push(more);
  }
  return tools;
}

export function saveCsv(url, name) {
  downloadUrl(url, name).catch((e) => toast(`没导出来：${e.message}`));
}

/** 因子或模型评估的结果。返回 { el, charts }：charts 换深浅色时重画（Charts.redraw）、换结果时销毁（clear）。
 *  opts：runId（= 任务编号，导出、笔记本、运行记录用）、kind（factor / model）、snapshot（给了就带"某一天的排名"那块）、
 *  tools（false = 标题栏不带存进成果库、导出这些动作：留出期验证的结果用，那几样在它自己的标题栏和运行记录里）。 */
export function signalResult(ctx, result, { runId = null, kind = "factor", snapshot = true, tools = true } = {}) {
  const charts = new Charts();
  const s = result.summary || {};
  const st = result.settings || {};
  const g = result.groups || {};
  const n = (g.equity || []).length;
  const turnWin = Math.max(4, Math.round(250 / Math.max(1, st.horizon || 5)));      // 约一年的调仓次数
  const groupName = (k) => (k === 0 ? `第 1 层（打分最低）` : k === n - 1 ? `第 ${n} 层（最高）` : `第 ${k + 1} 层`);

  const head = panel(kind === "model" ? "模型评估" : "因子评估", { aside: dataLine(result, ctx), tools: tools ? actions(ctx, result, runId, kind) : [] },
    h("div", { class: "q-pad" },
      h("p", { class: "q-setting-line" }, `持有 ${st.horizon} 天 · 分 ${st.groups} 层 · ${EXECUTION_NAMES[st.execution] || st.execution}成交 · 单边成本 ${st.cost_bps} 基点`),
      holdoutLine(result.holdout)),
    lookaheadBox(result),
    metrics([
      { k: "IC 均值", v: fx(s.ic_mean, 4), s: `t = ${fx(s.t, 2)}` },
      { k: "ICIR", v: fx(s.icir, 3), s: `IC 为正的日子 ${pct(s.positive_share)}` },
      { k: "多空年化（毛）", v: ret(s.long_short_annual), s: `扣成本后 ${spct(s.long_short_net_annual)}` },
      { k: "多空夏普（扣成本）", v: fx(s.long_short_sharpe, 2), s: `调仓 ${int(s.rebalances)} 次` },
      { k: "换手（每次）", v: pct(s.turnover), s: `盈亏平衡成本 ${isNum(s.break_even_bps) ? `${fx(s.break_even_bps, 1)} 基点` : "—"}` },
      { k: "排名自相关", v: fx(s.rank_autocorr, 3), s: `每天约 ${fx(s.coverage, 0)} 只，每层 ${fx(s.names_per_group, 0)} 只` },
    ]));

  const checks = result.checks && result.checks.length
    ? panel("及格线", { aside: "四项都过才算「站得住」；过了也只说明历史上是这样" }, checksTable(result.checks)) : null;

  const ic = result.ic || {};
  const icChart = ic.dates && ic.dates.length ? panel("累计 IC", { aside: "每天的秩相关 IC 加起来：一路往上是打分高的之后涨得多，横着走是没关系" },
    h("div", { class: "q-pad" }, charts.add(lineChart({ dates: ic.dates, lines: [{ label: "累计 IC", values: ic.cumulative }], scale: "num", zero: true, label: "累计 IC 的折线图" })))) : null;

  const groupLines = (g.equity || []).map((vals, k) => ({ label: groupName(k), values: vals, thin: k !== 0 && k !== n - 1 }));
  if (g.all) groupLines.push({ label: "全部等权", values: g.all, muted: true });
  const groupsChart = g.dates && g.dates.length ? panel("分层净值", { aside: `每 ${st.horizon} 天按打分分成 ${st.groups} 层，各层等权持有；没算成本` },
    h("div", { class: "q-pad" }, charts.add(lineChart({ dates: g.dates, lines: groupLines, scale: "mult", label: "分层净值的折线图" }))),
    h("div", { class: "q-pad" }, h("p", { class: "q-sub" }, "各层的年化收益"),
      bars((g.mean_return || []).map((v, k) => ({ label: groupName(k), value: v })), (v) => spct(v), { label: "各层的年化收益" }))) : null;

  const lsChart = g.long_short ? panel("多空（最高层 − 最低层）", { aside: "买最高层、卖最低层的组合；扣成本的按每次换手 × 单边成本算" },
    h("div", { class: "q-pad" }, charts.add(lineChart({ dates: g.dates, scale: "mult", label: "多空净值的折线图",
      lines: [{ label: "扣成本", values: g.long_short_net }, { label: "没扣成本", values: g.long_short, muted: true }] }))),
    g.turnover_top ? h("div", { class: "q-pad" }, h("p", { class: "q-sub" }, `换手（每次调仓换掉的比例，近 ${turnWin} 次的平均）`),
      charts.add(lineChart({ dates: g.dates, scale: "frac", height: 160, label: "换手的折线图",
        lines: [{ label: "最高层", values: rolling(g.turnover_top, turnWin) }, { label: "最低层", values: rolling(g.turnover_bottom, turnWin) }] }))) : null) : null;

  const years = result.years && result.years.length ? panel("逐年", { aside: "不满一整年的年份不算进「每年同向」" },
    table([
      { label: "年份", get: (y) => String(y.year) },
      { label: "IC 均值", get: (y) => fx(y.ic, 4) },
      { label: "t", get: (y) => fx(y.t, 2) },
      { label: "天数", get: (y) => int(y.days) },
      { label: "整年", get: (y) => (y.whole ? "是" : "不满"), cls: "text" },
    ], result.years)) : null;

  const decay = result.decay && result.decay.length ? panel("衰减", { aside: "同一个打分，持有天数不同时的 IC：掉得快说明只管很短的一段" },
    h("div", { class: "q-pad" }, bars(result.decay.map((d) => ({ label: `${d.horizon} 天`, value: d.ic })), (v) => fx(v, 4), { label: "衰减" }))) : null;

  const model = result.model ? modelBlock(result.model) : null;
  const snap = snapshot && result.spec ? snapshotBlock(ctx, result) : null;
  const foot = result.notes && result.notes.length ? panel("说明", {}, h("div", { class: "q-pad" }, notes(result.notes))) : null;

  const el = h("div", { class: "q-result" }, head, checks, model,
    h("div", { class: "q-pair" }, icChart, groupsChart), lsChart, h("div", { class: "q-pair" }, years, decay), snap, foot);
  return { el, charts };
}

/** 模型：训练和样本外的 IC 对比、每次训练的记录（权重）。 */
function modelBlock(m) {
  const feats = m.features || [];
  const refits = (m.refits || []).slice().reverse();
  return panel(`模型：${m.kind_name || m.kind}`, { aside: `训练时的 IC ${fx(m.train_ic, 4)} → 样本外 ${fx(m.oos_ic, 4)}（掉了 ${fx(m.ic_drop, 4)}）` },
    h("div", { class: "q-pad" }, notes(m.explain)),
    refits.length ? table([
      { label: "训练于", get: (r) => r.date },
      { label: "用的样本", get: (r) => `${r.from} ~ ${r.to}` },
      { label: "样本数", get: (r) => int(r.rows) },
      ...feats.map((f, i) => ({ label: f.length > 18 ? `${f.slice(0, 17)}…` : f, title: f, get: (r) => (r.weights ? fx(r.weights[i], 4) : "—") })),
      { label: "训练时的 IC", get: (r) => fx(r.train_ic, 4) },
      { label: "", get: (r) => (r.trained === false ? "没训练" : r.converged === false ? "没收敛" : ""), cls: "text" },
    ], refits, { limit: 12, caption: "每次训练的记录，新的在上" }) : null);
}

/** 某一天的打分排名（POST snapshot）：那天每只的打分、名次，和之后持有那几天的收益（那天以后才知道的，只作对照）。 */
function snapshotBlock(ctx, result) {
  const d = result.data || {};
  const date = dateInput(d.last || "");
  const out = h("div", { class: "q-slot" });
  const go = h("button", { class: "btn btn-small", type: "button" }, "看排名");
  go.addEventListener("click", async () => {
    fill(out, h("div", { class: "q-loading" }, h("span", { class: "spinner" }), "正在算……"));
    go.disabled = true;
    try {
      const r = await qa.snapshot(result.spec, date.value || undefined);
      fill(out, h("p", { class: "hint q-pad" }, `${r.date} 有打分的 ${r.count} 只（名次 1 = 打分最高）。「之后的收益」是那天以后才知道的，只作对照。`),
        table([
          { label: "名次", get: (x, i) => String(i + 1) },
          { label: "代码", get: (x) => x.symbol, cls: "text" },
          { label: "名称", get: (x) => x.name || "", cls: "text" },
          { label: "打分", get: (x) => (isNum(x.value) ? x.value.toPrecision(4) : "—") },
          { label: "排名分位", get: (x) => pct(x.rank, 0) },
          { label: "之后的收益", get: (x) => (isNum(x.forward_return) ? ret(x.forward_return) : "还不知道") },
        ], r.rows || [], { limit: 30 }));
    } catch (e) {
      fill(out, errorView(e));
    }
    go.disabled = false;
  });
  return panel("某一天的排名", { aside: "看看那天打分最高、最低的是哪几只" },
    h("div", { class: "q-form" }, h("div", { class: "q-row" }, h("div", { class: "field q-field" }, h("label", {}, "哪一天"), date), go)), out);
}

/** 一次运行的一两个关键数（运行记录的列表、成果库里钉住的结果用）：按种类挑，取运行记录的 summary。 */
export function runLine(run) {
  const s = (run && run.summary) || {};
  switch (run && run.kind) {
    case "factor":
    case "model":
      return `IC ${fx(s.ic_mean, 4)} · t ${fx(s.t, 2)}`;
    case "backtest":
      return `夏普 ${fx(s.sharpe, 2)} · 年化 ${spct(s.annual_return)}`;
    case "holdout":
      return isNum(s.ic_mean) ? `留出期 IC ${fx(s.ic_mean, 4)}` : `留出期夏普 ${fx(s.sharpe, 2)} · 总收益 ${spct(s.total_return)}`;
    case "allocation": {
      const best = Object.values(s).filter(isNum).sort((a, b) => b - a)[0];
      return isNum(best) ? `夏普最高 ${fx(best, 2)}` : "";
    }
    case "sweep":
      return s.best && isNum(s.best.value) ? `${int(s.tries)} 组 · 最好 ${fx(s.best.value, 2)}` : "";
    case "walk":
      return `效率 ${fx(s.efficiency, 2)} · 检验段夏普 ${fx(s.mean_oos, 2)}`;
    case "robust": {
      const t = s.tally || {};
      return `过 ${t.pass || 0} · 没过 ${t.fail || 0} · 没跑 ${t.notrun || 0}`;
    }
    default:
      return "";
  }
}

/** 两次结果的关键数并排（留出期验证：留出期以前 vs 留出期）。 */
export function compareSummary(rows) {
  return table([
    { label: "", get: (r) => r.label, cls: "text" },
    { label: "IC 均值", get: (r) => fx(r.s.ic_mean, 4) },
    { label: "t", get: (r) => fx(r.s.t, 2) },
    { label: "多空年化（扣成本）", get: (r) => ret(r.s.long_short_net_annual) },
    { label: "多空夏普", get: (r) => fx(r.s.long_short_sharpe, 2) },
    { label: "天数", get: (r) => int(r.s.days) },
  ], rows);
}

