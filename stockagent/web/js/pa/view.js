// 价格行为页（#/pa）：终端版方案 4.4，接口 5.7 和 8.2~8.4。
//
// 地址：#/pa（分析）、#/pa/<代码>（带着股票过来，直接分析）、#/pa/run/<记录编号>（打开一条记录回放）、
//       #/pa/records（记录）、#/pa/experience（经验库）。代码里没有斜杠，所以 run/… 不会和股票代码撞上。
// 布局照 Talyx 的"图表 + 侧栏"：上面一条工具栏（股票、周期、交易倾向、单笔风险、模式、开始分析），
// 周期是下拉框：5、15、30、60 分钟（meta.intraday_timeframes）和日线、周线、月线，从短到长；选了分钟周期，工具栏下面
// 照原样显示后端的 intraday_note（只取得到最近一段、证据少、不年化这些，分析之前就该知道）。
// 下面左边是大图（K 线 + 关键位 + 计划线），右边一列卡片（result.js）。内容区窄于 940 时排成一列，结论在图的上面。
//
// 分析会存成记录（同一只股票、同一天、同样的条件只留一条，再分析是更新那一条），所以带着股票进来就直接分析：
// 选了股票就分析；改了周期、倾向、风险额度不自动重算，结果上方说明"是按什么条件算的"，点「开始分析」按新条件算。
// 先后点得快的时候（A9~A12 那类）：每次分析、打开记录都领一个号，晚到的旧结果不盖掉新的，也不改地址栏。
// 模式每次进来都是程序模式（AI 模式按调用次数花用户的 token，不记住上次选的，免得不知不觉一直在花）；
// 「设置 → AI 接口」接上或断开时（main.js 的 agentchange）重新问一次 /api/pa/meta 的 ai_available，AI 那一档跟着亮或灰。

import { symbolSearch } from "../cards.js";
import { defineTerms } from "../glossary.js";
import { emptyState, errorBox, fill, fmtAgo, fmtNum, footnotes, h, haptic, icon, pageHead, readPref, segmented, skeleton,
         swap, tabRow, term, toast, writePref } from "../ui.js";
import { pa } from "./api.js";
import { paChart } from "./chart.js";
import { aiCard, allTimeframes, checksCard, conclusionCard, diagnosisCard, evidenceCard, levelsCard, minutesOf, modeName, pathCard, planCard,
         predictionCard, previousCard, replayBar, tfName, trackCard } from "./result.js";

const PREF = { stance: "sa-pa-stance", tf: "sa-pa-tf", risk: "sa-pa-risk" };
const TABS = [["analyze", "分析"], ["records", "记录"], ["experience", "经验库"]];
// 空着的时候给三个例子，A 股、港股、美股各一只（港股、美股能出做空方向的计划，A 股不出）
const EXAMPLES = [{ symbol: "600519.SH", name: "贵州茅台" }, { symbol: "00700.HK", name: "腾讯控股" }, { symbol: "AAPL.US", name: "苹果" }];
const NEAREST = 6;

export default class PaView {
  constructor(app) {
    this.app = app;
    this.meta = null;
    this.tab = "analyze";
    this.pick = null;             // 工具栏上选的股票 { symbol, name }
    this.result = null;           // 正显示着的分析结果
    this.latest = null;           // 最近一次「开始分析」的结果（回放记录时可以回到它）
    this.replay = false;          // 正显示着的是不是从记录里打开的
    this.track = null;            // 回放时那次计划后来怎样
    this.stats = null;            // 这只股票以前的预测命中率
    this.error = null;
    this.busy = false;
    this.fresh = false;           // 结果刚到：决策路径按顺序点亮一遍
    this.levelsOpen = false;
    this.seq = 0;                 // 分析、打开记录各领一个号
    this.listSeq = 0;
    this.lastArg = null;          // 上一次带着进来的股票（#/pa/<代码>）：同一个地址回来时不重算
    this.analyzeHash = "#/pa";    // 「分析」这一栏现在对应的地址
    this.chart = null;

    this.tabs = tabRow(TABS, this.tab, (t) => this.goTab(t), "价格行为");
    this.head = pageHead({ title: "价格行为", status: "按写明的规则看最后一根已经定下来的 K 线", tabs: this.tabs.el });
    this.bar = h("div", { class: "pa-bar" });
    this.body = h("div", { class: "pa-body" });
    this.el = h("section", { class: "view view-pa" }, this.head.bar, this.bar, this.body);
    document.addEventListener("agentchange", () => this.refreshAi());
  }

  // ---------------------------------------------------------------- 路由 ----
  async show(arg) {
    if (!this.meta && !(await this.loadMeta())) return;
    const a = arg || "";
    if (a === "records" || a === "experience") { this.setTab(a); return; }
    this.setTab("analyze", false);
    if (a.startsWith("run/")) {
      const rid = a.slice(4);
      if (this.result && this.replay && this.result.record_id === rid) this.renderAnalyze();
      else this.openRun(rid);
      return;
    }
    if (a && (a !== this.lastArg || !this.result)) {
      this.lastArg = a;
      this.pick = { symbol: a, name: a };
      this.syncSearch();
      this.analyze();
      return;
    }
    this.renderAnalyze();
  }

  hide() {}

  goTab(t) { this.app.go(t === "analyze" ? this.analyzeHash : `#/pa/${t}`); }

  setTab(t, render = true) {
    this.tab = t;
    this.tabs.set(t);
    this.bar.hidden = t !== "analyze";
    if (!render) return;
    if (t === "records") this.loadRecords();
    else if (t === "experience") this.loadExperience();
    else this.renderAnalyze();
    this.app.contextChanged();
  }

  // ------------------------------------------------------------ 题目和文字 ----
  async loadMeta() {
    fill(this.body, skeleton("detail"));
    try {
      this.meta = await pa.meta();
    } catch (e) {
      fill(this.body, errorBox(`价格行为模块的说明没取到：${e.message}`, () => this.show()));
      return false;
    }
    const m = this.meta;
    // 字段解释、六问五闸的完整题目做成名词解释（result.js 里 term("…", "pa:<键>")）
    const terms = {};
    for (const [k, v] of Object.entries(m.fields || {})) terms[`pa:${k}`] = v;
    for (const t of m.tree || []) terms[`pa:${t.node_id}`] = [t.question, t.help].filter(Boolean).join(" ");
    defineTerms(terms);
    const stances = (m.stances || []).map((s) => s.id);
    const def = (m.stances || []).find((s) => s.default);
    this.stance = stances.includes(readPref(PREF.stance)) ? readPref(PREF.stance) : (def ? def.id : stances[0]);
    const tfs = allTimeframes(m).map((t) => t.id);
    this.tf = tfs.includes(readPref(PREF.tf)) ? readPref(PREF.tf) : ((m.timeframes || [])[0] || {}).id || "1d";
    this.risk = this.clampRisk(Number(readPref(PREF.risk)) || m.risk_pct.default);
    this.mode = "program";
    this.renderBar();
    return true;
  }

  clampRisk(v) {
    const { min, max, default: d } = this.meta.risk_pct;
    if (!Number.isFinite(v)) return d;
    return Math.round(Math.min(max, Math.max(min, v)) * 10) / 10;
  }

  // ---------------------------------------------------------------- 工具栏 ----
  renderBar() {
    const m = this.meta;
    const search = symbolSearch({ placeholder: "搜索股票：名称、代码或拼音", onPick: (r) => {
      this.pick = { symbol: r.symbol, name: r.name };
      this.syncSearch();
      this.analyze();                       // 选了股票就分析（条件用工具栏上现在的）
    } });
    this.search = search;
    const tf = h("select", { class: "select pa-tf", "aria-label": "周期", onChange: (e) => {
      this.tf = e.target.value; writePref(PREF.tf, this.tf); this.renderTfHint(); this.markStale();
    } }, ...allTimeframes(m).map((t) => h("option", { value: t.id, selected: t.id === this.tf }, t.label)));
    const stance = h("select", { class: "select", "aria-label": "交易倾向", onChange: (e) => {
      this.stance = e.target.value; writePref(PREF.stance, this.stance); this.renderStanceHint(); this.markStale();
    } }, ...(m.stances || []).map((s) => h("option", { value: s.id, selected: s.id === this.stance }, s.label)));
    const r = m.risk_pct;
    const risk = h("input", { class: "input", type: "number", inputmode: "decimal", min: String(r.min), max: String(r.max), step: "0.1",
      value: String(this.risk), "aria-label": `单笔风险额度（%），${r.min} 到 ${r.max}`, onChange: (e) => {
        const v = this.clampRisk(Number(e.target.value));
        if (String(v) !== e.target.value) toast(`单笔风险额度在 ${r.min}% 到 ${r.max}% 之间，按 ${v}% 算`);
        e.target.value = String(v);
        this.risk = v; writePref(PREF.risk, String(v)); this.markStale();
      } });
    this.modeField = h("div", { class: "pa-field" });
    this.renderMode();
    this.runBtn = h("button", { class: "btn btn-primary pa-run", type: "button", onClick: () => this.analyze() }, "开始分析");
    this.stanceHint = h("p", { class: "pa-bar-hint" });
    this.tfHint = h("p", { class: "pa-bar-hint pa-tf-hint", hidden: true });
    fill(this.bar,
      h("div", { class: "pa-bar-row" },
        h("div", { class: "pa-pick" }, search.el),
        h("label", { class: "pa-field" }, h("span", {}, "周期"), tf),
        h("label", { class: "pa-field" }, h("span", {}, "倾向"), stance),
        h("label", { class: "pa-field" }, h("span", {}, "单笔风险"), h("span", { class: "pa-risk" }, risk, h("i", {}, "%"))),
        this.modeField,
        this.runBtn),
      this.stanceHint, this.tfHint);
    this.renderStanceHint();
    this.renderTfHint();
    this.syncSearch();
  }

  /** 模式：程序 / AI。AI 只用「设置 → AI 接口」里接的模型（server/pa/api.py 的 ai_available）；用不了时灰着，点了说为什么。 */
  renderMode() {
    if (!this.modeField) return;
    const m = this.meta;
    if (!m.ai_available && this.mode === "ai") { this.mode = "program"; this.markStale(); }
    const agent = (this.app.status && this.app.status.agent) || {};
    const tail = "；程序模式不用模型，全部功能都能用";
    const why = !agent.ready ? `没接入模型：AI 模式要先在「设置 → AI 接口」里接入${tail}`
      : agent.mode === "demo" ? `演示模式里没有模型可问${tail}`
      : agent.mode === "managed" ? `AI 模式只用「设置 → AI 接口」里接的模型，用 Managed Agents 接的那条路用不了${tail}`
      : `AI 模式现在用不了${tail}`;
    const seg = segmented([["program", "程序"], ["ai", "AI", { disabled: !m.ai_available, why }]], this.mode, (v) => {
      this.mode = v; this.markStale();
    }, "模式");
    fill(this.modeField, h("span", {}, term("模式", "pa:mode")), seg.el);
  }

  /** AI 接口在设置页里接上或断开了：重新问一次 ai_available（后端说了算），变了才重画模式那一格。 */
  async refreshAi() {
    if (!this.meta) return;
    let m;
    try { m = await pa.meta(); } catch (e) { return; }
    if (!this.meta || Boolean(m.ai_available) === Boolean(this.meta.ai_available)) return;
    this.meta.ai_available = m.ai_available;
    this.renderMode();
  }

  renderStanceHint() {
    const s = (this.meta.stances || []).find((x) => x.id === this.stance);
    fill(this.stanceHint, s ? h("b", {}, `${s.label}：`) : null, s ? s.summary : "");
  }

  /** 选了分钟周期：照原样显示后端的说明（meta.intraday_note）；日线、周线、月线不显示。窄屏（内容区 ≤ 560）它有七八行，
   *  先露两行、后面一个「展开」（全文一直在页面里，读屏照样念全；样式见 pa.css 的 .pa-tf-hint）。 */
  renderTfHint() {
    if (!this.tfHint) return;
    const show = Boolean(minutesOf(this.meta, this.tf) && this.meta.intraday_note);
    this.tfHint.hidden = !show;
    this.tfHint.classList.remove("is-open");
    const more = h("button", { class: "text-btn pa-tf-more", type: "button", "aria-expanded": "false", onClick: () => {
      this.tfHint.classList.add("is-open");
      more.setAttribute("aria-expanded", "true");
    } }, "展开");
    fill(this.tfHint, ...(show ? [h("span", { class: "pa-tf-text" }, this.meta.intraday_note), more] : []));
  }

  syncSearch() {
    if (!this.search) return;
    const p = this.pick;
    this.search.input.value = p ? (p.name && p.name !== p.symbol ? `${p.name} ${p.symbol}` : p.symbol) : "";
  }

  setRunning(on) {
    if (!this.runBtn) return;
    this.runBtn.disabled = on;
    const asking = on && this.mode === "ai";
    fill(this.runBtn, on ? h("span", { class: "spinner" }) : null, on ? (asking ? "在问模型" : "分析中") : "开始分析");
    if (asking && this.tab === "analyze") this.head.setStatus("AI 模式：诊断和决策在问模型，要等模型回答，比程序模式慢");
    this.body.classList.toggle("is-busy", on && Boolean(this.result));
  }

  /** 工具栏上的条件和显示着的结果对不上了：结果上方说一声（不自动重算，见文件开头）。 */
  markStale() {
    if (this.tab === "analyze" && this.result && this.staleSlot) fill(this.staleSlot, this.staleNote());
  }

  staleNote() {
    const r = this.result;
    if (!r || this.replay) return null;
    const now = { stance: this.stance, tf: this.tf, risk: this.risk, mode: this.mode };
    const was = { stance: (r.stance || {}).id, tf: r.timeframe, risk: r.risk_pct, mode: r.mode === "program" ? "program" : "ai" };
    if (now.stance === was.stance && now.tf === was.tf && Math.abs(now.risk - was.risk) < 1e-9 && now.mode === was.mode) return null;
    const desc = (x) => `${(this.meta.stances.find((s) => s.id === x.stance) || {}).label || x.stance} · ${tfName(this.meta, x.tf)} · 单笔风险 ${fmtNum(x.risk, 1)}%`
      + ` · ${modeName(this.meta, x.mode)}`;
    return h("div", { class: "pa-stale", role: "status" }, icon("alert"),
      h("span", {}, `下面是按「${desc(was)}」算的；工具栏上改成了「${desc(now)}」。`),
      h("button", { class: "text-btn", type: "button", onClick: () => this.analyze() }, "按新条件分析"));
  }

  // ---------------------------------------------------------------- 分析 ----
  async analyze() {
    const target = this.pick;
    if (!target) {
      toast("先选一只股票");
      if (this.search) this.search.input.focus();
      return;
    }
    const mine = (this.seq += 1);
    this.busy = true;
    this.error = null;
    this.setRunning(true);
    if (!this.result) this.renderAnalyze();
    let r = null;
    try {
      r = await pa.analyze({ symbol: target.symbol, stance: this.stance, timeframe: this.tf, risk_pct: this.risk, mode: this.mode });
    } catch (e) {
      if (mine !== this.seq) return;
      this.failed(e, () => this.analyze());
      haptic("error");
    }
    if (mine !== this.seq) return;
    this.busy = false;
    this.setRunning(false);
    if (r) {
      this.result = r;
      this.latest = r;
      this.replay = false;
      this.track = null;
      this.stats = null;
      this.fresh = true;
      this.levelsOpen = false;
      this.chart = null;
      this.pick = { symbol: r.symbol, name: r.name };
      this.syncSearch();
      this.lastArg = r.symbol;
      this.analyzeHash = `#/pa/${encodeURIComponent(r.symbol)}`;
      // 还在这一页时才改地址（换到别的页以后才回来的结果，不能把那一页的地址改掉）；用 replaceState，不多一条历史
      if (this.el.isConnected && location.hash.startsWith("#/pa") && !location.hash.startsWith("#/pa/records")
          && !location.hash.startsWith("#/pa/experience")) history.replaceState(null, "", this.analyzeHash);
      haptic("success");
    }
    if (this.tab === "analyze") this.renderAnalyze();
    this.app.contextChanged();
    if (r) this.loadStats(mine);
  }

  /** 出错了：记下原因；重试只给再试一次可能成的（网络断了、服务端出错、超时、限流）。4xx（分钟线根数不够、代码不对、记录删了）
   *  再试也是同样的回答，原因里已经说了下一步，不放点了没用的「重试」。 */
  failed(e, retry) {
    this.error = e.message;
    const s = e.status;
    this.retry = !s || s >= 500 || s === 408 || s === 429 ? retry : null;
  }

  async openRun(rid) {
    const mine = (this.seq += 1);
    this.busy = true;
    this.error = null;
    this.setRunning(true);
    if (!this.result) this.renderAnalyze();
    let r = null;
    try {
      r = await pa.run(rid);
    } catch (e) {
      if (mine !== this.seq) return;
      this.failed(e, () => this.openRun(rid));
    }
    if (mine !== this.seq) return;
    this.busy = false;
    this.setRunning(false);
    if (r) {
      this.result = r;
      this.replay = true;
      this.pick = { symbol: r.symbol, name: r.name };   // 工具栏上的股票跟着换过去（条件不动：回放条上写着那次的条件）
      this.syncSearch();
      this.track = null;
      this.stats = null;
      this.fresh = true;
      this.levelsOpen = false;
      this.chart = null;
      this.analyzeHash = `#/pa/run/${encodeURIComponent(rid)}`;
    }
    if (this.tab === "analyze") this.renderAnalyze();
    this.app.contextChanged();
    if (r) {
      this.loadStats(mine);
      if (r.plan) this.loadTrack(rid, mine);
    }
  }

  async loadStats(mine) {
    const r = this.result;
    try {
      const s = await pa.predictionStats(r.symbol, r.timeframe);
      if (mine !== this.seq) return;
      this.stats = s;
    } catch (e) {
      if (mine !== this.seq) return;
      this.stats = { recorded: 0, notes: [`以前的预测记录没取到：${e.message}`] };
    }
    if (this.slots && this.slots.predict.isConnected) swap(this.slots.predict, predictionCard(this.result, this.meta, this.stats));
  }

  async loadTrack(rid, mine) {
    let t;
    try {
      t = await pa.track(rid);
    } catch (e) {
      t = { status: null, notes: [`没能跟踪：${e.message}`] };
    }
    if (mine !== this.seq) return;
    this.track = t;
    if (this.slots && this.slots.track && this.slots.track.isConnected) swap(this.slots.track, trackCard(t, this.meta));
  }

  /** 回放时「按现在的行情重新分析」：用那条记录的股票和条件，工具栏跟着换过去。 */
  rerun() {
    const r = this.result;
    this.pick = { symbol: r.symbol, name: r.name };
    if (r.stance && r.stance.id) { this.stance = r.stance.id; writePref(PREF.stance, this.stance); }
    if (r.timeframe) { this.tf = r.timeframe; writePref(PREF.tf, this.tf); }
    if (Number.isFinite(r.risk_pct)) { this.risk = this.clampRisk(r.risk_pct); writePref(PREF.risk, String(this.risk)); }
    this.renderBar();
    this.analyze();
  }

  // ---------------------------------------------------------------- 画结果 ----
  renderAnalyze() {
    if (this.tab !== "analyze") return;
    const r = this.result;
    if (!r) {
      if (this.busy) { fill(this.body, this.loadingLayout()); return; }
      fill(this.body, this.error ? errorBox(this.error, this.retry) : null, this.emptyLayout());
      this.head.setStatus("按写明的规则看最后一根已经定下来的 K 线");
      return;
    }
    const m = this.meta;
    this.head.setStatus(`${r.name} ${r.symbol} · ${tfName(m, r.timeframe)} · ${r.as_of}`);
    const fn = footnotes([...(m.evidence_notes || []), ...(m.limits || [])]);
    if (!this.chart) this.chart = paChart(r, m);
    const animate = this.fresh;
    this.fresh = false;
    this.staleSlot = h("div", {}, this.staleNote());
    this.slots = {
      levels: h("div", {}, levelsCard(r, m, { near: NEAREST, expanded: this.levelsOpen, onToggle: () => this.toggleLevels() })),
      predict: h("div", {}, predictionCard(r, m, this.stats)),
      track: this.replay && r.plan ? h("div", {}, trackCard(this.track, m)) : null,
    };
    const cols = h("div", { class: "pa-cols" },
      h("div", { class: "pa-chart-col" }, this.chart.el),
      h("div", { class: "pa-lead" }, conclusionCard(r, m, { onAsk: () => this.askAssistant() })),
      h("div", { class: "pa-side" },
        aiCard(r, m),
        diagnosisCard(r, m),
        this.slots.levels,
        pathCard(r, m, { animate }),
        planCard(r, m),
        this.slots.track,
        evidenceCard(r, m, fn, (m.evidence_notes || []).length),
        previousCard(r, m),
        this.slots.predict,
        checksCard(r, m, fn)));
    const top = [
      this.error ? errorBox(this.error, this.retry) : null,
      this.replay ? replayBar(r, m, { onRerun: () => this.rerun(),
        onLatest: this.latest && this.latest !== r ? () => this.app.go(`#/pa/${encodeURIComponent(this.latest.symbol)}`) : null }) : null,
      this.staleSlot,
    ];
    swap(this.body, ...top, cols);
    this.body.classList.toggle("is-busy", this.busy);
    requestAnimationFrame(() => { if (this.chart && this.chart.el.isConnected) this.chart.draw(); });
  }

  toggleLevels() {
    this.levelsOpen = !this.levelsOpen;
    const card = levelsCard(this.result, this.meta, { near: NEAREST, expanded: this.levelsOpen, onToggle: () => this.toggleLevels() });
    fill(this.slots.levels, card);
    card.querySelector(".pa-aside .text-btn")?.focus({ preventScroll: true });
  }

  emptyLayout() {
    const m = this.meta;
    // 方案 4.4：诊断 6 问 → 闸门 4 道 → 入场方式（后端把闸门和入场方式都算在 decision 段里）
    const nDiag = (m.tree || []).filter((t) => t.stage === "diagnosis").length;
    const nGate = (m.tree || []).filter((t) => t.stage !== "diagnosis" && !t.node_id.endsWith("entry_method")).length;
    const market = this.app.view("market");
    const current = market && market.symbol && market.quote && market.quote.kind !== "index"
      ? [{ symbol: market.quote.symbol, name: market.quote.name, current: true }] : [];
    const examples = [...current, ...EXAMPLES.filter((x) => !current.some((c) => c.symbol === x.symbol))];
    const go = (x) => { this.pick = { symbol: x.symbol, name: x.name }; this.syncSearch(); this.analyze(); };
    return h("div", { class: "pa-empty" },
      emptyState({ title: "选一只股票，看它按规则走到哪一步",
        text: `看最后一根已经收盘的 K 线：${nDiag} 个诊断问题、${nGate} 道闸门和入场方式、这只股票自己历史上的证据。`
          + `结论只有三种：${Object.values(m.labels.action).join("、")}；成立时给出入场、止损、止盈，和按你设的单笔风险额度算出的仓位上限。` }),
      h("div", { class: "pa-try" }, h("span", {}, "试一只："),
        ...examples.map((x) => h("button", { class: "chip", type: "button", onClick: () => go(x) },
          x.name, x.current ? h("small", {}, "（行情页正在看的）") : null))),
      h("p", { class: "pa-disclaimer" }, m.disclaimer));
  }

  loadingLayout() {
    return h("div", { class: "pa-cols", "aria-busy": "true" },
      h("div", { class: "pa-chart-col" }, h("div", { class: "panel chart-panel" }, h("div", { class: "chart pa-chart" }, skeleton("chart")))),
      h("div", { class: "pa-lead" }, h("div", { class: "panel pa-card" }, skeleton("rows"))),
      h("div", { class: "pa-side" }, h("div", { class: "panel pa-card" }, skeleton("rows"))));
  }

  // ---------------------------------------------------------------- 记录 ----
  async loadRecords() {
    const mine = (this.listSeq += 1);
    this.head.setStatus("每次分析都存一条；同一只股票、同一天、同样的条件只留一条");
    if (!this.body.querySelector(".pa-runs")) fill(this.body, skeleton("rows"));
    let data;
    try {
      data = await pa.runs(this.onlySymbol || null, 200);
    } catch (e) {
      if (mine !== this.listSeq || this.tab !== "records") return;
      fill(this.body, errorBox(e.message, () => this.loadRecords()));
      return;
    }
    if (mine !== this.listSeq || this.tab !== "records") return;
    const cur = this.result;
    const filter = cur ? segmented([["", "全部"], [cur.symbol, `只看${cur.name}`]], this.onlySymbol || "", (v) => {
      this.onlySymbol = v || null;
      this.loadRecords();
    }, "筛选记录") : null;
    const runs = data.runs || [];
    swap(this.body,
      h("div", { class: "pa-list-head" }, filter ? filter.el : null, h("span", { class: "hint" }, `${runs.length} 条`)),
      runs.length ? h("ul", { class: "pa-runs" }, ...runs.map((run) => this.runRow(run, true)))
        : emptyState({ title: this.onlySymbol ? "这只股票还没有记录" : "还没有记录",
            text: "在「分析」里分析一次，就会记下来；以后点开能看到当时的结论，有计划的还能看后来怎样。",
            action: { label: "去分析", onClick: () => this.goTab("analyze") } }));
  }

  runRow(run, deletable) {
    const m = this.meta;
    const L = (g, k) => (m.labels[g] && m.labels[g][k]) || k || "";
    const action = `${L("action", run.action)}${run.action === "trade" && run.direction && run.direction !== "none" ? ` · ${L("direction", run.direction)}` : ""}`;
    const stance = (m.stances.find((s) => s.id === run.stance) || {}).label || run.stance || "";
    const li = h("li", { class: "pa-run-item" },
      h("a", { class: "pa-run-main", href: `#/pa/run/${encodeURIComponent(run.id)}` },
        // 分钟周期的记录写到分钟（"2026-12-08 16:00"）：时分另起一行（宽的列表里日期那一列只有 84 宽），窄屏排在同一行
        h("span", { class: "pa-run-date num" }, ...String(run.as_of || "").split(" ").map((x, i) => (i ? h("small", {}, x) : x))),
        h("span", { class: "pa-run-name" }, h("b", {}, run.name || run.symbol), h("span", { class: "code" }, run.symbol)),
        h("span", { class: "pa-run-cond" }, `${tfName(m, run.timeframe)} · ${stance}${run.mode && run.mode !== "program" ? ` · ${modeName(m, run.mode, true)}` : ""}`),
        h("span", { class: `pa-run-action is-${run.action}` }, action),
        h("span", { class: "pa-run-cyc" }, L("cycle_position", run.cycle_position)),
        h("span", { class: "pa-run-out" }, run.outcome ? h("span", { class: "tag" }, L("status", run.outcome)) : null),
        h("span", { class: "pa-run-when" }, fmtAgo(run.created_at))),
      deletable ? this.deleteButton(run, () => li) : null);
    return li;
  }

  /** 删除要点两下：第一下变成「确认删除」，3 秒内再点才删（设计准则：回不了头的操作先确认）。 */
  deleteButton(run, rowOf) {
    let armed = false;
    let timer = 0;
    const b = h("button", { class: "icon-btn pa-del", type: "button", "aria-label": `删除这条记录（${run.name} ${run.as_of}）`, title: "删除",
      onClick: async () => {
        if (!armed) {
          armed = true;
          b.classList.add("is-armed");
          fill(b, h("span", {}, "确认删除"));
          timer = setTimeout(() => { armed = false; b.classList.remove("is-armed"); fill(b, icon("trash")); }, 3000);
          return;
        }
        clearTimeout(timer);
        b.disabled = true;
        try {
          await pa.remove(run.id);
          const row = rowOf();
          row.remove();
          if (this.result && this.result.record_id === run.id && this.replay) { this.result = this.latest; this.replay = false; this.analyzeHash = this.latest ? `#/pa/${encodeURIComponent(this.latest.symbol)}` : "#/pa"; }
          toast("删掉了这条记录");
          if (this.tab === "records" && !this.body.querySelector(".pa-run-item")) this.loadRecords();
        } catch (e) {
          b.disabled = false;
          toast(`没删成：${e.message}`);
        }
      } }, icon("trash"));
    return b;
  }

  // ---------------------------------------------------------------- 经验库 ----
  async loadExperience() {
    const mine = (this.listSeq += 1);
    this.head.setStatus("按周期位置分：按规则成立的计划后来怎样");
    fill(this.body, skeleton("rows"));
    let d;
    try {
      d = await pa.experience();
    } catch (e) {
      if (mine !== this.listSeq || this.tab !== "experience") return;
      fill(this.body, errorBox(e.message, () => this.loadExperience()));
      return;
    }
    if (mine !== this.listSeq || this.tab !== "experience") return;
    const buckets = d.buckets || [];
    const cases = d.cases || [];
    const total = buckets.reduce((s, b) => s + b.success + b.failure + b.expired + b.pending, 0);
    const notes = footnotes(d.notes || []);
    const table = h("div", { class: "panel pa-exp" }, h("div", { class: "table-wrap" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {}, h("th", {}, h("span", { class: "nowrap" }, term("周期位置", "pa:cycle_position"))), h("th", {}, "到了止盈"), h("th", {}, "打到止损"),
        h("th", {}, "到期或作废"), h("th", {}, "还在跟踪"))),
      h("tbody", {}, ...buckets.map((b) => h("tr", {}, h("td", {}, b.label),
        ...[b.success, b.failure, b.expired, b.pending].map((v) => h("td", { class: "num" }, String(v)))))))));
    swap(this.body,
      total ? null : emptyState({ title: "还没有能统计的计划", text: (d.notes || [])[0] || "",
        action: { label: "去分析", onClick: () => this.goTab("analyze") }, primary: false }),
      table,
      cases.length ? h("h2", { class: "section-title" }, "有结果的计划") : null,
      cases.length ? h("ul", { class: "pa-runs" }, ...cases.map((c) => this.runRow(c, false))) : null,
      notes.list);
  }

  // ------------------------------------------------------------ 助手和换主题 ----
  /** 助手的上下文（registry.js 的约定）：这次分析的要点和记录编号。 */
  context() {
    const r = this.result;
    if (!r || this.tab !== "analyze" || !this.meta) return null;
    const lab = this.meta.labels;
    const d = r.decision;
    const label = `价格行为 · ${r.name} ${r.symbol} · ${tfName(this.meta, r.timeframe)}`;
    const p = r.plan || r.draft;
    const nb = r.next_bar || {};
    const asOf = (r.notes || [])[0];
    const parts = [
      label,
      asOf && asOf.startsWith("截至") ? asOf : `截至 ${r.as_of} 收盘`,
      `结论：${lab.action[d.action]}${d.action === "trade" ? `（${lab.direction[d.direction]}，${lab.order_type[d.order_type]}）` : ""}`,
      r.tree.reason,
      `交易倾向：${(r.stance || {}).label || ""}，单笔风险 ${r.risk_pct}%`,
      `周期位置：${lab.cycle_position[r.diagnosis.cycle_position] || r.diagnosis.cycle_position}`,
      p ? `${r.plan ? "计划" : "草案（没成立）"}：入场 ${p.entry}，止损 ${p.stop_loss}，止盈 ${p.take_profit}，盈亏比 ${p.rr_ratio}，仓位上限 ${p.position_size_pct}%` : null,
      `证据达标 ${(r.evidence || []).filter((e) => e.qualified).length}/${(r.evidence || []).length}`,
      `下一根：${nb.unpredictable || !nb.probabilities ? "看不出来"
        : `${lab.next_bar[nb.direction]} ${nb.probabilities[nb.direction]}%（${(nb.basis || {}).method === "ai" ? "模型的估计" : "历史频率"}）`}`,
      this.replay ? "这是从记录里打开的一次" : null,
      `记录编号 ${r.record_id}`,
    ];
    return { label, text: parts.filter(Boolean).join("；").slice(0, 600) };
  }

  askAssistant() {
    const r = this.result;
    if (!r) return;
    this.app.ask(`这次价格行为分析为什么是「${this.meta.labels.action[r.decision.action]}」？`);
  }

  retheme() {
    if (this.chart && this.chart.el.isConnected) this.chart.draw();
  }
}
