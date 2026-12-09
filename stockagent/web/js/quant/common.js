// 研究页各栏共用的小件：格式化、表单控件、任务进度、表格、关键数字、检查结果、说明（脚注）、存进成果库、在笔记本中打开。
// 给人看的说明文字（字段、及格线、办法、免责声明）都取后端 GET /api/research/meta 或结果里的 notes，这里不另写一份。

import { dirClass, emptyState, fill, footnotes, h, icon, isNum, openSheet, toast } from "../ui.js";
import { qa, QuantError, watch } from "./api.js";

// ---------------------------------------------------------------- 格式化 ----
/** 小数 → 百分数（0.0594 → 5.9%）。 */
export const pct = (v, d = 1) => (isNum(v) ? `${(v * 100).toFixed(d)}%` : "—");
/** 带正负号的百分数（收益、回撤）：+5.9% / −22.8%，颜色另用 dirClass。 */
export const spct = (v, d = 1) => (isNum(v) ? `${v > 0 ? "+" : ""}${(v * 100).toFixed(d)}%` : "—");
export const fx = (v, d = 2) => (isNum(v) ? v.toFixed(d) : "—");
export const sfx = (v, d = 2) => (isNum(v) ? `${v > 0 ? "+" : ""}${v.toFixed(d)}` : "—");
export const int = (v) => (isNum(v) ? Math.round(v).toLocaleString("zh-CN") : "—");
/** 金额：中文单位（万、亿），小的照写。 */
export function money(v) {
  if (!isNum(v)) return "—";
  const a = Math.abs(v);
  if (a >= 1e8) return `${(v / 1e8).toFixed(2)}亿`;
  if (a >= 1e4) return `${(v / 1e4).toFixed(a >= 1e6 ? 0 : 1)}万`;
  return v.toFixed(0);
}
/** 字节数。 */
export function bytes(n) {
  if (!isNum(n) || n < 0) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}
/** ISO 时间 → "12-09 06:31"（今年的）或 "2025-12-09"。 */
export function when(iso) {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(iso);
  if (!m) return String(iso);
  if (!m[4]) return `${m[1]}-${m[2]}-${m[3]}`;
  return m[1] === String(new Date().getFullYear()) ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : `${m[1]}-${m[2]}-${m[3]}`;
}
/** 带颜色的收益数字（颜色 + 正负号两重区分，CLAUDE.md 的规矩）。 */
export function ret(v, d = 1) {
  return h("span", { class: `num ${isNum(v) ? dirClass(v) : ""}` }, spct(v, d));
}

// ---------------------------------------------------------------- 表单 ----
let fieldSeq = 0;

/** 一格表单：上面一行字、下面一个控件（app.css 的 .field）。hint 是控件下面的小字。 */
export function field(label, control, hint) {
  const id = control.id || `qf${(fieldSeq += 1)}`;
  control.id = id;
  return h("div", { class: "field q-field" }, h("label", { for: id }, label), control, hint ? h("p", { class: "q-field-hint" }, hint) : null);
}

/** 数字框。返回 input；读的时候用 readNum（空着就是 undefined，交给后端用默认值）。 */
export function numInput(value, { step = "any", min, max, placeholder, width } = {}) {
  return h("input", { class: "input num", type: "number", inputmode: "decimal", step, min, max, placeholder,
    value: value === undefined || value === null ? "" : String(value), style: width ? { maxWidth: width } : null });
}
export function readNum(input) {
  const t = input.value.trim();
  if (t === "") return undefined;
  const v = Number(t);
  return Number.isFinite(v) ? v : t;          // 写错了原样交给后端，后端说清是哪一格
}
export function dateInput(value) {
  return h("input", { class: "input num", type: "date", value: value || "" });
}
export function textInput(value, { placeholder, maxlength } = {}) {
  return h("input", { class: "input", type: "text", value: value || "", placeholder, maxlength });
}
/** 下拉框：options 是 [[值, 文字]]。 */
export function selectInput(options, value) {
  const el = h("select", { class: "select" }, ...options.map(([v, t]) => h("option", { value: v }, t)));
  if (value !== undefined && value !== null) el.value = String(value);
  return el;
}
/** 只取有值的键（空着的交给后端用默认值）。 */
export function compact(obj) {
  const out = {};
  for (const [k, v] of Object.entries(obj)) if (v !== undefined && v !== null && v !== "") out[k] = v;
  return out;
}

/** 本机记住表单（刷新以后还在）：localStorage 的 sa-quant-<名字>。读不了、存不了都不报错。 */
export function remember(name, value) {
  try { localStorage.setItem(`sa-quant-${name}`, JSON.stringify(value)); } catch (e) { /* 隐私模式 */ }
}
export function recall(name, fallback = null) {
  try {
    const v = localStorage.getItem(`sa-quant-${name}`);
    return v === null ? fallback : JSON.parse(v);
  } catch (e) {
    return fallback;
  }
}

// ---------------------------------------------------------------- 块 ----
/** 一块面板：头（标题 + 一句说明 + 右边的工具）+ 内容。 */
export function panel(title, { aside = null, tools = [], cls = "" } = {}, ...body) {
  return h("section", { class: `panel q-panel ${cls}` },
    h("header", { class: "q-panel-head" }, h("h2", {}, title), aside ? h("span", { class: "q-aside" }, aside) : null,
      tools.length ? h("div", { class: "q-tools" }, ...tools) : null),
    h("div", { class: "q-panel-body" }, ...body));
}

/** 关键数字的带子（app.css 的 .metrics）：items 是 [{k, v, s, cls}]。 */
export function metrics(items) {
  return h("div", { class: "metrics q-metrics" }, ...items.filter(Boolean).map((it) =>
    h("div", { class: "metric" }, h("div", { class: "k" }, it.k),
      h("div", { class: `v ${it.cls || ""}` }, it.v), it.s ? h("div", { class: "s" }, it.s) : null)));
}

/** 键值表：pairs 是 [[名字, 值]]，值为空的跳过。默认是 app.css 的 .kv（几列短的数）；long = true 时一行一项
 *  （.q-settings：名字不折行、值可以很长，回测的设置、公式这类）。 */
export function kv(pairs, { long = false } = {}) {
  return h("dl", { class: long ? "q-settings" : "kv q-kv" }, ...pairs.filter(([, v]) => v !== null && v !== undefined && v !== "").map(([k, v]) =>
    h("div", {}, h("dt", {}, k), h("dd", {}, v))));
}

/** 数据表（app.css 的 table.data，等宽数字）。cols：[{label, get(row), cls, title}]；rows 是任意对象。
 *  limit 给了的话先只画这么多行，底下一个「再显示 N 行」。 */
export function table(cols, rows, { limit = 0, caption = null, rowAttrs = null } = {}) {
  const head = h("thead", {}, h("tr", {}, ...cols.map((c) => h("th", { class: c.cls || null, title: c.title || null, scope: "col" }, c.label))));
  const body = h("tbody");
  const shown = limit && rows.length > limit ? limit : rows.length;
  const addRows = (from, to) => {
    for (let i = from; i < to; i++) {
      const r = rows[i];
      body.append(h("tr", rowAttrs ? rowAttrs(r, i) : {}, ...cols.map((c) => {
        const v = c.get(r, i);
        return h("td", { class: c.cls || null }, v === null || v === undefined ? "—" : v);
      })));
    }
  };
  addRows(0, shown);
  const wrap = h("div", { class: "table-wrap q-table" }, h("table", { class: "data" }, caption ? h("caption", { class: "sr-only" }, caption) : null, head, body));
  if (shown < rows.length) {
    let at = shown;
    const more = h("button", { class: "btn btn-quiet btn-small q-more", type: "button" });
    const label = () => { more.textContent = `再显示 ${Math.min(limit, rows.length - at)} 行（共 ${rows.length} 行）`; };
    label();
    more.addEventListener("click", () => {
      const to = Math.min(rows.length, at + limit);
      addRows(at, to);
      at = to;
      if (at >= rows.length) more.remove(); else label();
    });
    return h("div", { class: "q-table-block" }, wrap, more);
  }
  return wrap;
}

/** 列式的表（后端给的 {列名: [值…]}）转成行。 */
export function rowsOf(columns) {
  const keys = Object.keys(columns || {});
  const n = keys.length ? columns[keys[0]].length : 0;
  const out = [];
  for (let i = 0; i < n; i++) {
    const r = {};
    for (const k of keys) r[k] = columns[k][i];
    out.push(r);
  }
  return out;
}

/** 结果的说明：做成带编号的脚注（ui.js 的 footnotes），全文照后端给的。 */
export function notes(list) {
  const fn = footnotes(list || []);
  return fn.list;
}

/** "策略是纪律，不是预测"和这个项目自己的结论（meta 的 disclaimer、conclusion），每一栏都看得到。 */
export function discipline(meta) {
  if (!meta) return null;
  return h("div", { class: "q-discipline", role: "note" },
    h("p", {}, meta.disclaimer), h("p", {}, meta.conclusion));
}

/** 因子那四项检查没有 shown（稳健性的八项有）：按项目写成人看的样子。 */
const SHOWN = {
  significance: (v) => `t = ${fx(v, 2)}`,
  every_year: (v) => pct(v, 0),
  group_size: (v) => `${fx(v, 0)} 只`,
  cost_room: (v) => `${fx(v, 1)} 倍`,
};
function shownValue(c) {
  if (!isNum(c.value)) return "—";
  return SHOWN[c.id] ? SHOWN[c.id](c.value) : fx(c.value, 3);
}

/** 及格线的检查（因子的四项：passed 真假；稳健性的八项：state 是 pass / fail / notrun）。 */
export function checksTable(checks) {
  const state = (c) => c.state || (c.passed === true ? "pass" : c.passed === false ? "fail" : "notrun");
  const NAMES = { pass: "过", fail: "没过", notrun: "没跑" };
  return h("ul", { class: "q-checks" }, ...checks.map((c) => {
    const s = state(c);
    return h("li", { class: `q-check is-${s}` },
      h("span", { class: `tag ${s === "pass" ? "tag-ok" : s === "fail" ? "tag-watch" : ""}` }, NAMES[s]),
      h("div", { class: "q-check-main" },
        h("div", { class: "q-check-line" }, h("b", {}, c.name),
          h("span", { class: "num q-check-value" }, c.shown !== undefined && c.shown !== null ? String(c.shown) : shownValue(c)),
          h("span", { class: "q-check-need" }, `及格线 ${c.need}`)),
        h("p", { class: "q-check-meaning" }, c.meaning),
        c.detail ? h("p", { class: "q-check-detail" }, c.detail) : null));
  }));
}

/** Python 代码出错时指到的行（error_detail：line、source、traceback）。 */
export function codeError(message, detail) {
  return h("div", { class: "error-box q-code-error", role: "alert" },
    h("p", {}, message),
    detail && detail.line ? h("pre", { class: "q-code-line" }, `第 ${detail.line} 行：${detail.source || ""}`) : null,
    detail && detail.traceback ? h("details", {}, h("summary", {}, "调用栈"), h("pre", { class: "q-trace" }, detail.traceback)) : null);
}

/** 出错的提示：运行环境的门槛没过时给一个去打开的链接。 */
export function errorView(e, onRetry) {
  const msg = e && e.message ? e.message : String(e);
  const box = h("div", { class: "error-box", role: "alert" }, h("p", {}, msg));
  if (e instanceof QuantError && e.detail) return codeError(msg, e.detail);
  if (e instanceof QuantError && e.code === "off") {
    box.append(h("div", {}, h("a", { class: "btn btn-small", href: "#/runtime/settings" }, "去「运行环境 → 设置」")));
  }
  if (onRetry) box.append(h("div", {}, h("button", { class: "btn btn-small", type: "button", onClick: onRetry }, "重试")));
  return box;
}

// ---------------------------------------------------------------- 任务 ----
/** 一个后台任务的进度块：标题、到了哪一步、进度条、用了多久、叫停。做完以后交给 onResult(result, job)。
 *  同一块一次只跟一个任务：开始新的，旧的那个的回来的进度和结果都不要了（任务本身不叫停）。 */
export class TaskBox {
  constructor({ onResult, onEnd } = {}) {
    this.onResult = onResult;
    this.onEnd = onEnd;
    this.seq = 0;
    this.job = null;
    this.ctrl = null;
    this.el = h("div", { class: "q-task", hidden: true, "aria-live": "polite" });
  }

  get busy() { return Boolean(this.job); }

  /** starter() 发起任务，返回后端的 {job, …}。返回 Promise：做完给结果，出错、叫停给 null。 */
  async run(starter) {
    const seq = (this.seq += 1);
    if (this.ctrl) this.ctrl.abort();
    const ctrl = new AbortController();
    this.ctrl = ctrl;
    this.paint({ title: "正在提交……", state: "queued" });
    let started;
    try {
      started = await starter();
    } catch (e) {
      if (seq !== this.seq) return null;
      this.fail(e);
      return null;
    }
    if (seq !== this.seq) return null;
    this.job = started.job;
    this.paint(started.job);
    let job;
    try {
      job = await watch(started.job.id, (j) => { if (seq === this.seq) { this.job = j; this.paint(j); } }, ctrl.signal);
    } catch (e) {
      if (seq !== this.seq || (e && e.name === "AbortError")) return null;
      this.job = null;
      this.fail(e);
      return null;
    }
    if (seq !== this.seq) return null;
    this.job = null;
    if (this.onEnd) this.onEnd(job);
    if (job.state === "done") {
      this.el.hidden = true;
      fill(this.el);
      if (this.onResult) this.onResult(job.result, job);
      return job.result;
    }
    if (job.state === "cancelled") {
      this.note("叫停了，没有结果。");
      return null;
    }
    this.fail(new QuantError(job.error || "没做完", 0, { error_detail: job.error_detail }));
    return null;
  }

  async cancel() {
    if (!this.job) return;
    try {
      await qa.cancel(this.job.id);
    } catch (e) {
      toast(`没叫停：${e.message}`);
    }
  }

  /** 不再跟这个任务（换了股票池、清空了结果）。 */
  reset() {
    this.seq += 1;
    if (this.ctrl) this.ctrl.abort();
    this.job = null;
    this.el.hidden = true;
    fill(this.el);
  }

  paint(job) {
    const total = job.total || 0;
    const done = job.done || 0;
    const frac = total > 0 ? Math.max(0, Math.min(1, done / total)) : null;
    const stop = h("button", { class: "btn btn-small", type: "button", onClick: () => this.cancel() }, icon("stop"), "叫停");
    fill(this.el,
      h("div", { class: "q-task-line" }, h("span", { class: "spinner" }), h("b", {}, job.title || "任务"),
        job.elapsed_s ? h("span", { class: "num q-task-time" }, `${Math.round(job.elapsed_s)} 秒`) : null,
        job.id ? stop : null),
      h("p", { class: "q-task-msg" }, [job.stage, job.message].filter(Boolean).join("：") || (job.state === "queued" ? "排队中" : "")),
      h("div", { class: `q-progress${frac === null ? " is-indeterminate" : ""}`, role: "progressbar",
        "aria-valuemin": 0, "aria-valuemax": total || null, "aria-valuenow": frac === null ? null : done },
      h("span", { style: frac === null ? null : { width: `${(frac * 100).toFixed(1)}%` } })),
      total > 0 ? h("p", { class: "q-task-count num" }, `${done} / ${total}`) : null);
    this.el.hidden = false;
  }

  note(text) {
    fill(this.el, h("div", { class: "notice-box" }, h("p", {}, text),
      h("button", { class: "btn btn-small", type: "button", onClick: () => { this.el.hidden = true; fill(this.el); } }, "知道了")));
    this.el.hidden = false;
  }

  fail(e) {
    const view = errorView(e);
    view.append(h("div", {}, h("button", { class: "btn btn-small", type: "button", onClick: () => { this.el.hidden = true; fill(this.el); } }, "知道了")));
    fill(this.el, view);
    this.el.hidden = false;
  }
}

// ---------------------------------------------------------------- 动作 ----
/** 「在笔记本中打开」：后端给一个 .ipynb，交给运行环境导入，然后打开它。运行环境没打开时说清楚、给链接。 */
export async function openInNotebook(app, getter) {
  try {
    const { name, notebook } = await getter();
    const made = await qa.createNotebook(name, notebook);
    toast(`已经在运行环境里建好笔记本「${name}」`);
    app.go(`#/runtime/nb/${encodeURIComponent(made.id)}`);
  } catch (e) {
    const body = h("div", { class: "q-sheet" }, errorView(e),
      h("p", { class: "hint" }, "笔记本由「运行环境」模块打开；它默认关着，代码以你的用户身份运行、没有沙箱。"));
    openSheet("没能在笔记本中打开", body);
  }
}

/** 「存进成果库」：问一个名字和备注，交给后端（存之前它会查偷看未来，是个任务）。
 *  what：{kind（factor / model / strategy / result）, spec 或 run, name}。结果在成果库那一栏看。 */
export function saveToLibrary(app, what, kindNames) {
  const name = h("input", { class: "input", type: "text", maxlength: 60, value: what.name || "" });
  const note = h("textarea", { class: "input q-textarea", rows: 3, maxlength: 500 });
  const err = h("div", { class: "q-sheet-slot" });
  const task = new TaskBox();
  const go = h("button", { class: "btn btn-primary btn-small", type: "button" }, "存进去");
  const body = h("div", { class: "q-sheet" },
    h("p", {}, `存成「${(kindNames && kindNames[what.kind]) || what.kind}」。`,
      what.kind === "result" ? "钉住这次运行，不再重算。" : "存之前截短数据重算几遍，查会不会偷看未来，没过的存不进去。"),
    field("名字", name), field("备注（可以不写）", note), task.el, err,
    h("div", { class: "q-sheet-actions" }, h("button", { class: "btn btn-small", type: "button", onClick: () => close() }, "不存了"), go));
  const close = openSheet("存进成果库", body);
  go.addEventListener("click", async () => {
    fill(err);
    go.disabled = true;
    const body2 = { kind: what.kind, name: name.value.trim(), note: note.value.trim() };
    if (what.run) body2.run = what.run;
    if (what.spec) body2.spec = what.spec;
    const res = await task.run(() => qa.saveToLibrary(body2));
    go.disabled = false;
    if (!res) return;
    // 任务的结果是 {saved, item, notes}；没过偷看未来的检查时 saved 是 false，说明在 notes 里，表单留着
    if (res.saved === false) {
      fill(err, h("div", { class: "notice-box q-warn" }, ...(res.notes || ["没过偷看未来的检查，没有存进去。"]).map((t) => h("p", {}, t))));
      return;
    }
    const item = res.item || {};
    close();
    toast(`存进成果库了：${item.name || body2.name}`);
    app.go(item.id ? `#/quant/library/${encodeURIComponent(item.id)}` : "#/quant/library");
  });
  name.focus();
}

/** 导出 CSV 的菜单项：parts 是 [[部分, 文字]]。 */
export function csvLink(url, label) {
  return h("a", { class: "btn btn-small", href: url, download: "" }, icon("external"), label);
}

/** 还没有存下任何股票池时，各栏放的空状态：去数据仓下载。 */
export function noPools(go) {
  return emptyState({ title: "还没有存下的股票池", text: "先在「数据仓」里下载一个股票池的日线（或者自己列几只），这一栏才有数据可算。",
    action: { label: "去数据仓", onClick: () => go("data") } });
}

/** 成果库、运行记录：两栏叠起来的宽度（< 940）时列表 ⇄ 一项换屏，选了一项只看这一项、没选只看列表（照行情页；
 *  样式是 quant.css 的 .q-part[data-detail]）。列表的滚动位置在藏起来之前记下（一藏就被压成 0），回来时还原，进一项时回到顶上。 */
export function listDetail(part, detail, app) {
  const stage = part.el.closest(".stage");
  const was = part.el.dataset.detail === "1";
  const narrow = stage && app && app.stageWidth ? app.stageWidth(part.el) < 940 : false;
  if (narrow && !was && detail) part.listScroll = stage.scrollTop;
  part.el.dataset.detail = detail ? "1" : "0";
  if (!narrow || was === detail) return;
  stage.scrollTop = detail ? 0 : part.listScroll || 0;      // 改了属性马上写，浏览器当场重排（面板藏着、不出帧时也对）
}

/** 进来时，要是有这一类正在跑的任务（刷新以前点的、别的标签页点的），接着跟它。kinds：任务的种类（jobs 的 kind）。 */
export async function attachRunning(task, kinds) {
  if (task.busy) return;
  for (const kind of kinds) {
    try {
      const { jobs } = await qa.jobs(kind);
      const running = (jobs || []).find((j) => j.state === "running" || j.state === "queued");
      if (running && !task.busy) {
        task.run(async () => ({ job: running }));
        return;
      }
    } catch (e) { /* 拿不到就算了，任务照样在后台跑 */ }
  }
}

/** 这一类最近的一次运行（运行记录里），没有就是 null。用来"看上一次的结果"。 */
export async function lastRun(kind, pool) {
  const { runs } = await qa.runs({ kind, pool, limit: 1 });
  return runs && runs.length ? runs[0] : null;
}
