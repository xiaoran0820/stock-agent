// 研究 ·「留出期」：给一个股票池留出最后一段不看的数据（平时的因子、模型、配置、回测、扫描、检查都只用它以前的），
// 最后单独去看——每看一次都要写为了什么、都登记，结果旁边写着这个池第几次、这个规格第几次；结果和留出期以前、同期买入持有、
// 等权并排。能验证的：策略回测、因子、模型，各拿那一栏表单里填的那组（ctx.load + readSpec，不另做一份表单）。
// 后端：GET / POST holdouts/{池}、POST validate（任务，种类 holdout），见 docs/tx-quant-notes.md 2.8。
// 地址：#/quant/holdout[/<股票池>]。

import { emptyState, fill, h, icon, isNum, segmented, swap, toast } from "../ui.js";
import { qa } from "./api.js";
import { backtestReport } from "./backtest.js";
import {
  attachRunning, dateInput, errorView, field, fx, int, kv, lastRun, metrics, noPools, panel, pct, recall, remember, ret, spct, table,
  TaskBox, textInput, when,
} from "./common.js";
import { compareSummary, signalResult } from "./results.js";

const WHATS = [["backtest", "策略回测"], ["factor", "因子"], ["model", "模型"]];
const WHAT_NAMES = Object.fromEntries(WHATS);

/** 往前推几年的日期（ISO）。设留出期时给个起点的建议：数据最后一天往前两年。 */
function yearsBefore(iso, years) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
  if (!m) return "";
  return `${Number(m[1]) - years}-${m[2]}-${m[3] === "29" && m[2] === "02" ? "28" : m[3]}`;
}

/** 打分里有没有深度学习模板（只能 Colab 上训练；留出期验证在本机算，用不了）。 */
function usesDeep(what, spec) {
  if (what === "model") return spec.model === "mlp";
  if (what === "backtest") return Boolean(spec.signal && spec.signal.kind === "model" && spec.signal.model === "mlp");
  return false;
}

/** 让一格表单占满一行。 */
function wide(el) {
  el.classList.add("q-field-wide");
  return el;
}

/** 看过的记录里的一格"结果"。 */
function lookResult(x) {
  const s = x.summary || {};
  if (x.kind === "backtest") return `夏普 ${fx(s.sharpe)}（留出期以前 ${fx(s.sharpe_insample)}）`;
  return `IC ${fx(s.ic_mean, 4)}（留出期以前 ${fx(s.ic_mean_insample, 4)}）`;
}

export class HoldoutPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.info = null;                       // GET holdouts/{池}
    this.infoSeq = 0;
    this.result = null;
    this.runId = null;
    this.charts = null;
    this.what = WHAT_NAMES[recall("ho-what", "backtest")] ? recall("ho-what", "backtest") : "backtest";
    this.picker = ctx.picker((pid) => ctx.go(`holdout/${encodeURIComponent(pid)}`));
    const meta = ctx.meta() || {};
    this.rules = meta.holdout || { min_days: 60, min_insample_days: 250 };

    // 留出期的状态和设起点
    this.stateBox = h("div", { class: "q-slot" });
    this.startInput = dateInput("");
    this.reasonInput = textInput("", { placeholder: "比如：最后两年留着，最后才看", maxlength: 200 });
    this.setBtn = h("button", { class: "btn", type: "button", onClick: () => this.setStart() }, icon("flag"), "设留出期");
    this.setHint = h("p", { class: "hint" });
    this.setMsg = h("div", { class: "q-slot" });
    this.statePanel = panel("留出期", { aside: "最后一段不看的数据，最后才看" },
      h("div", { class: "q-form" }, field("股票池", this.picker.el), this.stateBox),
      h("div", { class: "q-form q-form-sep" },
        h("div", { class: "q-fields" },
          field("起点", this.startInput, `至少留 ${this.rules.min_days} 天；它以前至少 ${this.rules.min_insample_days} 个交易日给平时的研究`),
          wide(field("为什么从这天起（会记下来）", this.reasonInput))),
        this.setHint, h("div", { class: "q-row" }, this.setBtn), this.setMsg));

    // 在留出期上验证
    this.whatSeg = segmented(WHATS, this.what, (v) => {
      this.what = v;
      remember("ho-what", v);
      this.readBase();
    }, "验证哪一个");
    this.baseText = h("p", { class: "q-base-text" });
    this.editBtn = h("button", { class: "btn btn-small", type: "button", onClick: () => ctx.go(this.what) });
    this.baseHint = h("p", { class: "q-field-hint" });
    this.purpose = textInput("", { placeholder: "比如：参数定下来了，最后看一次", maxlength: 200 });
    this.countLine = h("p", { class: "hint" });
    this.runBtn = h("button", { class: "btn btn-primary", type: "button", onClick: () => this.run() }, icon("forward"), "在留出期上验证");
    this.task = new TaskBox({ onResult: (r, job) => this.showResult(r, job.id) });
    this.msg = h("div", { class: "q-slot" });
    this.validatePanel = panel("在留出期上验证", { aside: "拿那一栏表单里填的那组" },
      h("div", { class: "q-form" },
        h("div", { class: "q-row" }, this.whatSeg.el),
        h("div", { class: "q-base" }, h("span", { class: "q-sub" }, "验证的这组"), this.baseText, this.baseHint, h("div", { class: "q-row" }, this.editBtn)),
        field("为了什么（必填，会记下来）", this.purpose),
        this.countLine,
        h("div", { class: "q-row" }, this.runBtn)),
      this.task.el, this.msg);

    this.resultSlot = h("div", { class: "q-slot q-result-slot" });
    this.logSlot = h("div", { class: "q-slot" });
    this.none = h("div", { class: "q-slot" });
    this.el = h("div", { class: "q-part" }, this.none,
      h("div", { class: "q-split" },
        h("div", { class: "q-side" }, this.statePanel, this.validatePanel),
        h("div", { class: "q-main" }, this.resultSlot, this.logSlot)));
  }

  async show(sub) {
    if (sub) {
      const pid = decodeURIComponent(sub);
      if (this.ctx.stored().some((p) => p.id === pid)) this.ctx.setPool(pid);
    }
    fill(this.none, this.ctx.stored().length ? null : noPools(this.ctx.go));
    if (!this.result) this.paintEmpty();
    await Promise.all([this.loadInfo(), this.readBase()]);
    attachRunning(this.task, ["holdout"]);
  }

  hide() {}

  /** 别的栏的结果"在留出期上验证"跳过来时，选中验证哪一个（backtest / factor / model）。 */
  pick(what) {
    if (!WHAT_NAMES[what]) return;
    this.what = what;
    remember("ho-what", what);
    this.whatSeg.set(what);
  }

  // ---------------------------------------------------------------- 留出期的状态 ----
  async loadInfo() {
    const pool = this.picker.value();
    const seq = (this.infoSeq += 1);
    if (!pool) {
      this.info = null;
      this.paintInfo();
      return;
    }
    try {
      const info = await qa.holdout(pool);
      if (seq !== this.infoSeq) return;
      this.info = info;
    } catch (e) {
      if (seq !== this.infoSeq) return;
      this.info = null;
      fill(this.stateBox, errorView(e, () => this.loadInfo()));
      this.paintLog();
      return;
    }
    this.paintInfo();
  }

  paintInfo() {
    const info = this.info;
    const ho = info && info.holdout;
    const data = (info && info.data) || {};
    if (!info) {
      fill(this.stateBox);
    } else if (!ho) {
      fill(this.stateBox, h("p", { class: "q-base-text" }, "这个池还没设留出期：平时的结果用的是全段数据，没有一段是真正没看过的。"),
        h("p", { class: "hint" }, `数据 ${data.first} ~ ${data.last}，${int(data.days)} 个交易日。最好在开始研究以前就设：设之前算过的结果已经看过这一段了。`));
    } else {
      // 侧栏窄，三格的数字带子在手机上会折成两行一格，用一行一项
      fill(this.stateBox,
        kv([
          ["从哪天起", h("span", {}, h("span", { class: "nowrap" }, ho.start), "（数据到 ", h("span", { class: "nowrap" }, data.last), "）")],
          ["看过几次", `${int(ho.looks)} 次（这个起点 ${int(ho.looks_this_start)} 次）`],
          ["改过起点", `${int(Math.max(0, (ho.history || []).length - 1))} 次${ho.set_at ? `（${when(ho.set_at)} 设的）` : ""}`],
        ], { long: true }),
        h("p", { class: "hint" }, "平时的计算只用起点以前的数据；留出期这段只在下面「在留出期上验证」时用，每看一次都记下来。"));
    }
    if (ho) {
      this.startInput.value = ho.start;
      fill(this.setBtn, icon("flag"), "改起点");
      this.setHint.textContent = "改起点也会记下来；以前看过的次数仍然算在这个池上。设了就去不掉，只能改起点。";
    } else {
      if (!this.startInput.value && data.last) this.startInput.value = yearsBefore(data.last, 2);
      fill(this.setBtn, icon("flag"), "设留出期");
      this.setHint.textContent = "设了以后，因子、模型、配置、回测、扫描、检查都只用起点以前的数据，结果说明的第一条会写明。";
    }
    this.setBtn.disabled = !info;
    this.paintCount();
    this.paintLog();
    this.status();
  }

  paintCount() {
    const ho = this.info && this.info.holdout;
    this.runBtn.disabled = !ho;
    this.countLine.textContent = !this.info ? ""
      : !ho ? "这个池还没设留出期，先在上面设一个起点。"
        : `这个池已经看过 ${int(ho.looks)} 次。看过以后再改、再看，留出期就不再是样本外了；同一个规格在同样的数据上再看，结果一样，不另记。`;
  }

  async setStart() {
    fill(this.setMsg);
    const pool = this.picker.value();
    const start = this.startInput.value;
    if (!pool) return;
    if (!start) {
      fill(this.setMsg, errorView(new Error("先选一个起点")));
      return;
    }
    const old = this.info && this.info.holdout ? this.info.holdout.start : null;
    if (old === start) {
      fill(this.setMsg, h("p", { class: "hint" }, `起点本来就是 ${start}。`));
      return;
    }
    this.setBtn.disabled = true;
    try {
      this.info = await qa.setHoldout(pool, start, this.reasonInput.value.trim());
      this.reasonInput.value = "";
      toast(old ? `留出期的起点改成了 ${this.info.holdout.start}` : `留出期从 ${this.info.holdout.start} 起`);
    } catch (e) {
      fill(this.setMsg, errorView(e));
    }
    this.paintInfo();
  }

  /** 看过的记录、起点改过的记录（这个池的）。 */
  paintLog() {
    const info = this.info;
    const looks = (info && info.looks) || [];
    const history = ((info && info.holdout && info.holdout.history) || []).slice().reverse();
    if (!info || (!looks.length && !history.length)) {
      fill(this.logSlot);
      return;
    }
    const n = looks.length;
    swap(this.logSlot, h("div", { class: "q-result" },
      looks.length ? panel("看过的记录", { aside: "每看一次留出期记一行：什么时候、为了什么、看的是什么、结果" },
        table([
          { label: "第几次", get: (x, i) => String(n - i) },
          { label: "时间", get: (x) => when(x.at) },
          { label: "起点", get: (x) => x.start },
          { label: "看的是", get: (x) => WHAT_NAMES[x.kind] || x.kind, cls: "text" },
          { label: "为了什么", get: (x) => x.purpose, cls: "text wrap" },
          { label: "结果", get: (x) => lookResult(x), cls: "text" },
        ], looks, { limit: 20, caption: "这个股票池看过留出期的记录，新的在上" })) : null,
      history.length ? panel("起点改过的记录", { aside: "设起点、改起点都记一行" },
        table([
          { label: "时间", get: (x) => when(x.at) },
          { label: "原来", get: (x) => x.from || "没设" },
          { label: "改成", get: (x) => x.to },
          { label: "为什么", get: (x) => x.reason || "—", cls: "text wrap" },
        ], history, { limit: 20, caption: "留出期起点改过的记录，新的在上" })) : null));
  }

  // ---------------------------------------------------------------- 验证 ----
  /** 读那一栏表单里的那组（还没打开过的栏先造出来，不显示）。 */
  async readBase() {
    this.whatSeg.set(this.what);
    const name = WHAT_NAMES[this.what];
    fill(this.editBtn, icon("pencil"), `去「${name}」改`);
    let part = null;
    try {
      part = await this.ctx.load(this.what);
    } catch (e) {
      this.baseText.textContent = `「${name}」那一栏没载进来：${e.message}`;
      return null;
    }
    this.baseText.textContent = part ? part.describe() : `「${name}」那一栏还没做`;
    let spec = null;
    try {
      spec = part ? part.readSpec() : null;
    } catch (e) { /* describe() 已经说了哪里没填好 */ }
    this.baseHint.textContent = spec && usesDeep(this.what, spec)
      ? "这组用的是深度学习模板，只能在 Colab 上训练；留出期验证在这台电脑上算，用不了。换岭回归或逻辑回归再来。"
      : this.what === "model" || (spec && spec.signal && spec.signal.kind === "model")
        ? "留出期验证在这台电脑上算（岭回归、逻辑回归，几秒到几十秒）。"
        : "";
    return spec;
  }

  async run() {
    fill(this.msg);
    if (!this.info || !this.info.holdout) {
      fill(this.msg, errorView(new Error("这个池还没设留出期，先在上面设一个起点")));
      return;
    }
    let spec;
    try {
      const part = await this.ctx.load(this.what);
      if (!part) throw new Error(`「${WHAT_NAMES[this.what]}」那一栏还没做`);
      spec = part.readSpec();
      if (spec.pool !== this.info.pool) throw new Error("那一栏选的股票池和这里的不一样，换成同一个再来");
      if (usesDeep(this.what, spec)) throw new Error("深度学习模板只能在 Colab 上训练，留出期验证在这台电脑上算，用不了");
      if (!this.purpose.value.trim()) throw new Error("写一句为了什么再看（会记下来）");
    } catch (e) {
      fill(this.msg, errorView(e));
      return;
    }
    const purpose = this.purpose.value.trim();
    const res = await this.task.run(() => qa.validate(this.what, spec, purpose));
    if (res) this.purpose.value = "";
    this.loadInfo();
  }

  paintEmpty() {
    const last = h("button", { class: "btn btn-small", type: "button", onClick: () => this.openLast() }, "看上一次的验证");
    fill(this.resultSlot, h("div", { class: "panel q-panel" }, emptyState({
      title: "还没有验证结果",
      text: "先给股票池设一个留出期，在「策略回测」「因子」「模型」里把要验证的那组定下来，再写一句为了什么，点「在留出期上验证」。结果会和留出期以前、同期买入持有、等权并排。",
    }), h("div", { class: "q-pad q-center" }, last)));
  }

  async openLast() {
    fill(this.msg);
    try {
      const run = await lastRun("holdout", this.picker.value()) || await lastRun("holdout");
      if (!run) {
        fill(this.msg, h("p", { class: "hint q-pad" }, "还没有在留出期上验证过。"));
        return;
      }
      const full = await qa.run(run.id);
      if (full.result) this.showResult(full.result, full.id);
    } catch (e) {
      fill(this.msg, errorView(e));
    }
  }

  showResult(r, runId) {
    if (this.charts) this.charts.clear();
    this.result = r;
    this.runId = runId;
    const view = holdoutResult(this.ctx, r, runId);
    this.charts = view.charts;
    swap(this.resultSlot, view.el);
    this.status();
    this.ctx.changed();
  }

  status() {
    const ho = this.info && this.info.holdout;
    const look = (this.result || {}).look;
    const base = ho ? `留出期从 ${ho.start} 起 · 看过 ${int(ho.looks)} 次` : this.info ? "这个池没设留出期" : null;
    if (!base) {
      this.ctx.setStatus(null);
      return;
    }
    this.ctx.setStatus(look ? `${base} · 刚看的是第 ${int(look.number)} 次` : base);
  }

  context() {
    const info = this.info;
    const ho = info && info.holdout;
    const pool = info ? ((this.ctx.stored().find((p) => p.id === info.pool) || {}).name || info.pool) : "";
    let text = info ? `研究 · 留出期（${pool}）：${ho ? `从 ${ho.start} 起，看过 ${ho.looks} 次` : "没设留出期"}。` : "研究 · 留出期：还没选股票池。";
    const r = this.result;
    if (r && r.look) {
      const s = r.look.summary || {};
      text += r.kind === "backtest"
        ? `刚看的（第 ${r.look.number} 次，为了：${r.look.purpose}）：留出期夏普 ${fx(s.sharpe)}，留出期以前 ${fx(s.sharpe_insample)}，总收益 ${spct(s.total_return)}（同期买入持有 ${spct(s.buy_hold_return)}）。`
        : `刚看的（第 ${r.look.number} 次，为了：${r.look.purpose}）：留出期 IC ${fx(s.ic_mean, 4)}，留出期以前 ${fx(s.ic_mean_insample, 4)}。`;
    }
    text += "按规则在历史数据上算的，不是推荐。";
    return { label: "研究 · 留出期", text: text.slice(0, 600) };
  }

  retheme() {
    if (this.charts) this.charts.redraw();
  }
}

/** 一次留出期验证的结果（这一栏和运行记录共用）：这次看的登记、并排的数，下面是留出期这一段的完整报告。返回 { el, charts }。 */
export function holdoutResult(ctx, r, runId) {
  const kind = r.kind || "backtest";
  // 报告是留出期这一段的：它的 holdout 字段是登记的次数，不能拿去画"这里只用到留出期以前"那句；
  // data 是整段数据的指纹（留出期以前的只当预热），顶上那行的区间换成留出期这一段
  const ls = (r.look || {}).summary || {};
  const shown = { ...r, holdout: null, settings: ls.from && ls.to ? { ...(r.settings || {}), start: ls.from, end: ls.to } : r.settings };
  const report = kind === "backtest"
    ? backtestReport(ctx, shown, { runId, actions: false })
    : signalResult(ctx, shown, { runId, kind, snapshot: false, tools: false });
  return { el: h("div", { class: "q-result" }, lookPanel(ctx, r, runId), report.el), charts: report.charts };
}

/** 这次看的登记和并排的数：留出期以前 vs 留出期，同期买入持有、等权。 */
function lookPanel(ctx, r, runId) {
  const kind = r.kind || "backtest";
  const look = r.look || {};
  const ls = look.summary || {};
  const hd = r.holdout || {};
  const rule = ((ctx.meta() || {}).robust_checks || {}).heldout || { value: 0.5, need: "≥ 留出期以前的 50%" };
  const tools = runId ? [h("button", { class: "btn btn-small", type: "button", onClick: () => ctx.go(`runs/${encodeURIComponent(runId)}`) },
    icon("history"), "看这次运行的记录")] : [];
  const counts = `这个池一共看过 ${int(hd.pool_looks)} 次（这个起点 ${int(hd.start_looks)} 次，这个规格 ${int(hd.spec_looks)} 次）。`;
  const lines = h("div", { class: "q-pad" },
    h("p", { class: "q-setting-line" }, `为了什么：${look.purpose || "—"}`),
    h("p", { class: "hint" }, look.recorded
      ? `${when(look.at)} 记下了这一次。${counts}`
      : `同一个规格、同一段留出期、同样的数据 ${when(look.at)} 看过，结果一样，这次没有另记。${counts}`));
  let numbers;
  if (kind === "backtest") {
    const below = isNum(ls.ratio) && ls.ratio < rule.value;
    numbers = metrics([
      { k: "留出期夏普", v: fx(ls.sharpe), s: `留出期以前 ${fx(ls.sharpe_insample)}` },
      { k: "留出期 / 以前", v: isNum(ls.ratio) ? pct(ls.ratio, 0) : "—", cls: below ? "is-watch" : "",
        s: isNum(ls.ratio) ? `及格线 ${rule.need}` : "留出期以前的夏普不是正的，比不了" },
      { k: "留出期总收益", v: ret(ls.total_return), s: `买入持有 ${spct(ls.buy_hold_return)} · 等权 ${spct(ls.equal_weight_return)}` },
      { k: "最大回撤", v: spct(ls.max_drawdown), s: `委托 ${int(ls.orders)} 笔` },
    ]);
  } else {
    numbers = h("div", {}, compareSummary([
      { label: "留出期以前", s: { ic_mean: ls.ic_mean_insample, t: ls.t_insample } },
      { label: "留出期", s: r.summary || {} },
    ]), h("p", { class: "hint q-pad" }, "留出期以前那行只登记了 IC 和 t；多空的数在「因子」「模型」那一栏里算（只用留出期以前的数据）。"));
  }
  return panel(`留出期验证 · 第 ${int(look.number)} 次看`, { aside: `${WHAT_NAMES[kind] || kind} · 留出期 ${ls.from || "?"} ~ ${ls.to || "?"}`, tools },
    lines, numbers);
}
