// 笔记本编辑器（#/runtime/nb/<id>）：格子、输出、内核状态、自动保存、变量栏、input()。
//
// 打开它的人要做的事：写一格、跑一格、看输出。所以版面是一列格子，顶上一条吸顶的工具条（跑全部、中断、重启、变量），
// 宽屏右边一栏变量。快捷键照 Jupyter：Shift+Enter 跑完到下一格、Ctrl/⌘+Enter 跑完留在这格、Alt+Enter 跑完在下面加一格、
// Esc 离开编辑框（之后 Tab 能移到别处）。中文输入法选字时的 Enter 不拦。
//
// 内核在服务那边（server/runtime/kernels.py）：页面关了它照样跑完。页面用长轮询取事件（序号 + epoch），
// 漏了就拿一份完整快照重画。跑出来的输出由页面存进文件（停手 2 秒存一次，一直在改也最多 20 秒存一次）；
// 页面关着时跑完的格子，下次打开时从快照补上：文件的 metadata.kanpan 记着每格最后存进来的是第几次运行（runs）、
// 哪个内核（epoch），快照里更新的才补，清空过的输出不会又冒出来。
// 别处（别的窗口、助手）改过文件时保存会被拒（409）：这边只是输出变了，就直接换成最新的文件再补上输出；
// 这边改过代码，就让人选"打开最新的"还是"另存一份"。

import { renderMarkdown } from "../md.js";
import { errorBox, fill, h, icon, openMenu, openSheet, readPref, toast, writePref } from "../ui.js";
import { download, rt, saveOnUnload } from "./api.js";
import { openColabExport } from "./colab.js";
import { renderOutput, renderTable } from "./outputs.js";

const SAVE_IDLE = 2000;
const SAVE_MAX = 20000;
const POLL_WAIT = 20;
const VARS_PREF = "sa-rt-vars";
const WIDE = 1100;                     // 内容区不窄于这个宽度时，变量是右边一栏；窄了点「变量」开浮层
const PREVIEW_TYPES = new Set(["DataFrame", "Series", "ndarray"]);
const KERNEL_TEXT = {
  none: "内核没启动", starting: "内核启动中", idle: "内核空闲", busy: "正在跑", restarting: "重启中", dead: "内核退出了",
};

// 这几个图标 ui.js 的 ICONS 里没有：同一个 24 网格、1.7 线宽、圆头圆角
const GLYPH = {
  play: "M8 5.5v13l10.5-6.5z",
  restart: "M5.5 12a6.5 6.5 0 1 0 1.9-4.6M5.5 4.5v3.5H9",
  up: "M12 18.5v-13M6.5 11L12 5.5l5.5 5.5",
  down: "M12 5.5v13M6.5 13l5.5 5.5 5.5-5.5",
  vars: "M4 5h16v14H4zM14.5 5v14",
};
function glyph(name) {
  const s = icon("plus");
  s.firstChild.setAttribute("d", GLYPH[name]);
  return s;
}

const newId = () => [...crypto.getRandomValues(new Uint8Array(4))].map((b) => b.toString(16).padStart(2, "0")).join("");
const joinText = (v) => (Array.isArray(v) ? v.join("") : String(v == null ? "" : v));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function fmtSeconds(s) {
  if (!(s >= 1)) return "";
  if (s < 10) return `${s.toFixed(1)} 秒`;
  if (s < 60) return `${Math.round(s)} 秒`;
  return `${Math.floor(s / 60)} 分 ${Math.round(s % 60)} 秒`;
}

function fmtBytes(n) {
  if (typeof n !== "number" || !(n >= 0)) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

/** 往输入框里插字：尽量用 execCommand，这样 ⌘Z 能撤销；不支持时退回 setRangeText。 */
function insertText(ta, text) {
  let ok = false;
  try { ok = document.execCommand("insertText", false, text); } catch (e) { ok = false; }
  if (!ok) {
    ta.setRangeText(text, ta.selectionStart, ta.selectionEnd, "end");
    ta.dispatchEvent(new Event("input", { bubbles: true }));
  }
}

// ---------------------------------------------------------------- 一格 ----
class CellView {
  constructor(ed, cell) {
    this.ed = ed;
    this.cell = cell;
    this.run = 0;                        // 这一格最近一次运行的编号（内核给的）
    this.state = "idle";                 // idle / queued / running
    this.status = "";                    // ok / error / interrupted / cancelled
    this.outNodes = [];
    this.touched = new Set();
    this.editing = cell.cell_type !== "markdown";

    this.count = h("span", { class: "rt-count num" });
    this.time = h("span", { class: "rt-time" });
    const code = cell.cell_type === "code";
    this.runBtn = code ? h("button", { class: "icon-btn rt-run", type: "button", "aria-label": "跑这一格",
      title: "跑这一格（Shift+Enter）", onClick: () => ed.runCell(this) }, glyph("play")) : null;
    this.gutter = h("div", { class: "rt-gutter" }, this.runBtn, code ? this.count : null, code ? this.time : null);

    this.ta = h("textarea", { class: "rt-src", rows: "1", spellcheck: "false", autocapitalize: "off", autocomplete: "off",
      autocorrect: "off", "aria-label": code ? "代码" : cell.cell_type === "markdown" ? "文字（Markdown）" : "原始内容" });
    this.ta.value = joinText(cell.source);
    this.grow = h("div", { class: "rt-grow" }, this.ta);
    this.grow.dataset.value = this.ta.value;
    this.ta.addEventListener("input", () => this.onInput());
    this.ta.addEventListener("keydown", (e) => this.onKey(e));
    this.ta.addEventListener("focus", () => ed.setActive(this));
    this.md = cell.cell_type === "markdown" ? h("div", { class: "rt-md-view", onClick: (e) => this.onMdClick(e) }) : null;
    if (this.md) this.ta.addEventListener("blur", () => { if (this.editing) this.showMarkdown(); });

    this.outsEl = h("div", { class: "rt-outs" });
    this.note = h("div", { class: "rt-note", hidden: true });
    this.inputBox = h("div", { class: "rt-input-slot" });
    this.more = h("button", { class: "icon-btn rt-more", type: "button", "aria-label": "这一格的操作", "aria-haspopup": "menu",
      onClick: () => ed.cellMenu(this, this.more) }, icon("more"));
    this.main = h("div", { class: "rt-main" }, this.md, this.grow, this.outsEl, this.note, this.inputBox);
    this.el = h("div", { class: "rt-cell", tabindex: "-1", dataset: { kind: cell.cell_type } }, this.gutter, this.main, this.more);
    this.el.addEventListener("keydown", (e) => {
      if (e.target === this.el && e.key === "Enter") { e.preventDefault(); this.focus(); }
    });
    this.el.addEventListener("focusin", () => ed.setActive(this));

    if (code) {
      cell.outputs = Array.isArray(cell.outputs) ? cell.outputs : [];
      for (const out of cell.outputs) this.outNodes.push(this.outsEl.appendChild(renderOutput(out)));
      const err = cell.outputs.find((o) => o.output_type === "error");      // 存下来的：被中断的和当场看到的一样，不算出错
      if (err) this.status = err.ename === "KeyboardInterrupt" ? "interrupted" : "error";
      this.paintCount();
    }
    if (this.md) this.showMarkdown();
  }

  get id() { return this.cell.id; }
  get kind() { return this.cell.cell_type; }
  get source() { return this.ta.value; }

  onInput() {
    this.grow.dataset.value = this.ta.value;
    this.cell.source = this.ta.value;
    this.ed.markDirty("source");
  }

  onKey(e) {
    if (e.isComposing || e.keyCode === 229) return;          // 输入法正在选字
    const mod = e.ctrlKey || e.metaKey;
    if (e.key === "Enter" && (e.shiftKey || mod || e.altKey)) {
      e.preventDefault();
      if (this.kind === "markdown") {
        this.showMarkdown();
        if (e.shiftKey || e.altKey) this.ed.advance(this, e.altKey);
        return;
      }
      if (this.kind !== "code") { if (e.shiftKey) this.ed.advance(this, false); return; }
      this.ed.runCell(this, { advance: e.shiftKey && !mod, insert: e.altKey && !mod });
      return;
    }
    if (e.key === "Escape") {
      e.preventDefault();
      this.ta.blur();
      this.el.focus({ preventScroll: true });
      return;
    }
    if (e.key === "Tab" && !mod && !e.altKey) {
      e.preventDefault();
      this.indent(e.shiftKey);
      return;
    }
    if (e.key === "Enter" && !e.shiftKey && this.kind === "code" && this.ta.selectionStart === this.ta.selectionEnd) {
      // 换行时保持缩进，冒号结尾的行多缩进一级
      const v = this.ta.value;
      const pos = this.ta.selectionStart;
      const line = v.slice(v.lastIndexOf("\n", pos - 1) + 1, pos);
      let pad = line.match(/^[ \t]*/)[0];
      if (/:\s*(#.*)?$/.test(line)) pad += "    ";
      if (pad) { e.preventDefault(); insertText(this.ta, `\n${pad}`); }
    }
  }

  /** Tab：选中几行时整行缩进，否则插 4 个空格；Shift+Tab：每行去掉最多 4 个空格。 */
  indent(back) {
    const ta = this.ta;
    const v = ta.value;
    const s = ta.selectionStart;
    const e = ta.selectionEnd;
    if (!back && !v.slice(s, e).includes("\n")) { insertText(ta, "    "); return; }
    const from = v.lastIndexOf("\n", s - 1) + 1;
    const to = e > s && v[e - 1] === "\n" ? e - 1 : e;
    const lines = v.slice(from, to).split("\n");
    const out = lines.map((l) => (back ? l.replace(/^ {1,4}|^\t/, "") : `    ${l}`)).join("\n");
    ta.setSelectionRange(from, to);
    insertText(ta, out);
    ta.setSelectionRange(from, from + out.length);
  }

  focus() {
    if (this.md && !this.editing) this.editMarkdown();
    this.ta.focus({ preventScroll: false });
  }

  // 文字格：平时显示排好的样子，点一下（不是点链接）进入编辑
  showMarkdown() {
    if (!this.md) return;
    this.editing = false;
    const text = this.ta.value;
    fill(this.md, text.trim() ? renderMarkdown(text) : h("p", { class: "rt-md-empty" }, "空的文字格，点一下写点什么"));
    this.md.hidden = false;
    this.grow.hidden = true;
    this.md.tabIndex = 0;
    this.md.setAttribute("role", "button");
    this.md.setAttribute("aria-label", "编辑这一格文字");
  }

  editMarkdown() {
    this.editing = true;
    this.md.hidden = true;
    this.grow.hidden = false;
  }

  onMdClick(e) {
    if (e.target.closest("a")) return;
    this.editMarkdown();
    this.ta.focus();
  }

  // 运行状态 -----------------------------------------------------------------
  paintCount() {
    const n = this.cell.execution_count;
    this.count.textContent = this.state !== "idle" ? "[*]" : n === null || n === undefined ? "[ ]" : `[${n}]`;
    this.el.dataset.state = this.state;
    this.el.dataset.status = this.state === "idle" ? this.status : "";
    this.count.title = this.state === "queued" ? "排队等着跑" : this.state === "running" ? "正在跑" : "";
  }

  setQueued(run) {
    if (run) this.run = Math.max(this.run, run);
    this.state = "queued";
    this.hideNote();
    this.paintCount();
  }

  started(run) {
    this.run = run;
    this.state = "running";
    this.time.textContent = "";
    this.clearOutputs();
    this.paintCount();
  }

  finished(ev) {
    if (ev.run < this.run) return;
    this.run = ev.run;
    this.state = "idle";
    this.status = ev.status;
    if (ev.status === "cancelled") {
      this.showNote(ev.reason || "没有跑");
    } else {
      this.cell.execution_count = ev.count === undefined ? null : ev.count;
      this.time.textContent = fmtSeconds(ev.seconds);
      if (ev.reason) this.showNote(ev.reason);
    }
    this.paintCount();
  }

  /** 快照里这一格的情况（重画、补上页面关着时跑完的输出）。 */
  loadRun(info, apply) {
    this.run = Math.max(this.run, info.run || 0);
    if (!apply) return;
    this.clearOutputs();
    for (const out of info.outputs || []) this.addOutput(out);
    this.flush();
    if (info.status === "running") {
      this.state = "running";
    } else {
      this.state = "idle";
      this.status = info.status || "";
      if (info.status !== "cancelled") this.cell.execution_count = info.count === undefined ? null : info.count;
      this.time.textContent = fmtSeconds(info.seconds);
    }
    this.paintCount();
  }

  // 输出 ---------------------------------------------------------------------
  addOutput(out) {
    const outs = this.cell.outputs;
    const last = outs[outs.length - 1];
    if (out.output_type === "stream" && last && last.output_type === "stream" && last.name === out.name) {
      last.text = joinText(last.text) + joinText(out.text);
    } else {
      outs.push({ ...out });
    }
    this.touched.add(outs.length - 1);
  }

  flush() {
    for (const i of [...this.touched].sort((a, b) => a - b)) {
      const node = renderOutput(this.cell.outputs[i]);
      if (this.outNodes[i]) this.outNodes[i].replaceWith(node);
      else this.outsEl.append(node);
      this.outNodes[i] = node;
    }
    this.touched.clear();
  }

  clearOutputs() {
    if (this.kind !== "code") return;
    this.cell.outputs = [];
    this.outNodes = [];
    this.touched.clear();
    this.outsEl.replaceChildren();
  }

  showNote(text) { this.note.textContent = text; this.note.hidden = false; }
  hideNote() { this.note.hidden = true; }

  // input() -----------------------------------------------------------------
  askInput(prompt, password) {
    const field = h("input", { class: "input", type: password ? "password" : "text", autocomplete: "off",
      "aria-label": prompt || "输入" });
    const send = h("button", { class: "btn btn-small", type: "submit" }, "发送");
    const form = h("form", { class: "rt-input" }, prompt ? h("label", { class: "rt-input-prompt" }, prompt) : null,
      h("div", { class: "rt-input-row" }, field, send));
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      field.disabled = true;
      send.disabled = true;
      try {
        await rt.input(this.ed.id, this.id, field.value);
      } catch (err) {
        field.disabled = false;
        send.disabled = false;
        toast(`没发出去：${err.message}`);
      }
    });
    fill(this.inputBox, form);
    field.focus({ preventScroll: true });
    field.scrollIntoView({ block: "nearest" });
  }

  hideInput() { this.inputBox.replaceChildren(); }
}

// ------------------------------------------------------------- 编辑器 ----
export class NotebookEditor {
  constructor(view, id) {
    this.view = view;
    this.app = view.app;
    this.id = id;
    this.nb = null;
    this.version = null;
    this.cells = [];
    this.byId = new Map();
    this.kernel = { epoch: "", seq: 0, state: "none", message: "", python: null, q_problem: null };
    this.vars = [];
    this.dirty = false;
    this.sourceDirty = false;
    this.firstDirty = 0;
    this.saving = null;
    this.saveAgain = false;
    this.saveError = "";
    this.conflict = false;
    this.offline = "";
    this.pollToken = 0;
    this.pollAbort = null;
    this.closed = false;
    this.active = null;
    this.restartArmed = 0;
    this.undo = null;

    this.nameBtn = h("button", { class: "rt-nb-name", type: "button", title: "改名", onClick: () => this.renameDialog() });
    this.saveEl = h("span", { class: "rt-save", role: "status" });
    this.kernelEl = h("span", { class: "rt-kernel", role: "status" }, h("i", { class: "rt-dot", "aria-hidden": "true" }), h("span", {}));
    // 窄屏上中断、重启、变量只留图标（文字收起来，aria-label 照样念），见 runtime.css「工具条」
    const tool = (label, g, onClick, title) => h("button", { class: "btn btn-small rt-tool", type: "button", "aria-label": label,
      title, onClick }, g, h("span", { class: "rt-label" }, label));
    this.runAllBtn = h("button", { class: "btn btn-primary btn-small", type: "button", onClick: () => this.runAll() }, glyph("play"), "跑全部");
    this.stopBtn = tool("中断", icon("stop"), () => this.interrupt(), "中断正在跑的格子（排队的也不跑了）");
    this.restartBtn = tool("重启", glyph("restart"), () => this.restart(), "重启内核：变量全部清空");
    this.varsBtn = tool("变量", glyph("vars"), () => this.toggleVars());
    this.moreBtn = h("button", { class: "icon-btn", type: "button", "aria-label": "更多操作", "aria-haspopup": "menu",
      onClick: () => this.moreMenu() }, icon("more"));
    this.undoEl = h("span", { class: "rt-undo", hidden: true });

    this.bar = h("div", { class: "rt-nb-bar" },
      h("a", { class: "icon-btn rt-back", href: "#/runtime", "aria-label": "回到全部笔记本", title: "全部笔记本" }, icon("back")),
      this.nameBtn, this.saveEl, this.undoEl,
      h("span", { class: "rt-bar-gap", "aria-hidden": "true" }),
      this.kernelEl, this.stopBtn, this.restartBtn, this.varsBtn, this.runAllBtn, this.moreBtn);
    this.notice = h("div", { class: "rt-nb-notice" });
    this.cellsEl = h("div", { class: "rt-cells" });
    this.addBar = h("div", { class: "rt-addbar" },
      h("button", { class: "btn btn-small", type: "button", onClick: () => this.insert("code", this.cells.length) }, icon("plus"), "代码"),
      h("button", { class: "btn btn-small", type: "button", onClick: () => this.insert("markdown", this.cells.length) }, icon("plus"), "文字"));
    this.side = h("aside", { class: "rt-vars", "aria-label": "变量" });
    this.mainEl = h("div", { class: "rt-nb-main" }, h("div", { class: "rt-nb-doc" }, this.cellsEl, this.addBar), this.side);
    this.el = h("div", { class: "rt-nb" }, this.bar, this.notice, this.mainEl);

    this.onUnload = (e) => this.beforeUnload(e);
    window.addEventListener("beforeunload", this.onUnload);
    this.setVarsOpen(readPref(VARS_PREF, "1") === "1", false);
  }

  // 打开 ----------------------------------------------------------------------
  async load() {
    const data = await rt.read(this.id);
    this.nb = data.notebook;
    this.version = data.version;
    this.build();
    this.applySnapshot(data.kernel);
    this.paintAll();
    return data;
  }

  build() {
    this.cells = this.nb.cells.map((c) => new CellView(this, c));
    this.byId = new Map(this.cells.map((cv) => [cv.id, cv]));
    fill(this.cellsEl, ...this.cells.map((cv) => cv.el));
    this.nameBtn.textContent = this.name;
  }

  get name() { return ((this.nb && this.nb.metadata && this.nb.metadata.kanpan) || {}).name || "未命名"; }
  get meta() {
    const k = this.nb.metadata.kanpan || (this.nb.metadata.kanpan = {});
    if (!k.runs || typeof k.runs !== "object") k.runs = {};
    return k;
  }

  /** 进到这一页（或者回到这一页）：开始取事件。 */
  start() {
    this.closed = false;
    this.poll();
    requestAnimationFrame(() => this.renderVars());
  }

  /** 切走：停掉长轮询，没存的马上存。 */
  pause() {
    this.stopPolling();
    if (this.dirty) this.save();
  }

  close() {
    this.pause();
    this.closed = true;
    window.removeEventListener("beforeunload", this.onUnload);
  }

  beforeUnload(e) {
    if (!this.dirty || this.conflict) return;
    if (saveOnUnload(this.id, this.payload(), this.version)) return;
    e.preventDefault();
    e.returnValue = "";
  }

  // 事件 ----------------------------------------------------------------------
  stopPolling() {
    this.pollToken += 1;
    if (this.pollAbort) this.pollAbort.abort();
    this.pollAbort = null;
  }

  async poll() {
    this.stopPolling();
    const token = this.pollToken;
    let backoff = 0;
    while (token === this.pollToken && !this.closed) {
      try {
        this.pollAbort = new AbortController();
        const r = await rt.events(this.id, this.kernel.seq, this.kernel.epoch, POLL_WAIT, this.pollAbort.signal);
        if (token !== this.pollToken) return;
        backoff = 0;
        if (this.offline) { this.offline = ""; this.paintNotice(); }
        if (r.reset) {
          this.applySnapshot(r.snapshot);
        } else {
          const touched = new Set();
          for (const ev of r.events) this.apply(ev, touched);
          for (const cv of touched) cv.flush();
          this.kernel.seq = r.seq;
        }
        this.paintKernel();
      } catch (e) {
        if (token !== this.pollToken || (e && e.name === "AbortError")) return;
        if (e.code === "off" || e.code === "remote" || e.code === "origin") { this.view.blocked(e); return; }
        if (e.status === 404) { this.view.gone(this); return; }
        backoff = Math.min(10000, backoff ? backoff * 2 : 1000);
        this.offline = e.message;
        this.paintNotice();
        await sleep(backoff);
      }
    }
  }

  apply(ev, touched) {
    const cv = ev.cell ? this.byId.get(ev.cell) : null;
    switch (ev.type) {
      case "queued":
        if (cv) cv.setQueued(ev.run);
        break;
      case "started":
        if (cv) { cv.started(ev.run); this.markDirty("output"); }
        break;
      case "output":
        if (cv && ev.run === cv.run) { cv.addOutput(ev.output); touched.add(cv); this.markDirty("output"); }
        break;
      case "done":
        if (cv) {
          cv.flush();
          cv.finished(ev);
          if (ev.status !== "cancelled") { this.meta.runs[cv.id] = ev.run; this.meta.epoch = this.kernel.epoch; }
          this.markDirty("output");
        }
        break;
      case "variables":
        this.vars = ev.variables || [];
        this.renderVars();
        break;
      case "state":
        this.kernel.state = ev.state;
        this.kernel.message = ev.message || "";
        this.paintNotice();
        break;
      case "input_request":
        if (cv) cv.askInput(ev.prompt, ev.password);
        break;
      case "input_done":
        if (cv) cv.hideInput();
        break;
      default:
        break;
    }
  }

  applySnapshot(s) {
    if (!s) return;
    const meta = this.meta;
    const sameKernel = meta.epoch === s.epoch;
    Object.assign(this.kernel, { epoch: s.epoch, seq: s.seq, state: s.state, message: s.message || "",
      python: s.python, q_problem: s.q_problem });
    let changed = false;
    for (const [cell, info] of Object.entries(s.outputs || {})) {
      const cv = this.byId.get(cell);
      if (!cv || cv.kind !== "code") continue;
      // 文件里存的是不是已经是这一次的结果：同一个内核、存过的运行编号不小于它，就不再补（清空过的输出不会又冒出来）
      const apply = info.status === "running" || !sameKernel || (info.run || 0) > (meta.runs[cell] || 0);
      cv.loadRun(info, apply);
      if (apply && info.status !== "running" && info.status !== "cancelled") {
        meta.runs[cell] = info.run;
        changed = true;
      }
    }
    if (changed) { meta.epoch = s.epoch; this.markDirty("output"); }
    const running = s.running ? s.running.cell : null;
    for (const cv of this.cells) {
      if (cv.kind !== "code") continue;
      if (cv.id === running) { cv.state = "running"; cv.run = s.running.run; }
      else if (cv.state !== "idle" && !(s.queued || []).some((q) => q.cell === cv.id)) cv.state = "idle";
      cv.paintCount();
    }
    for (const q of s.queued || []) { const cv = this.byId.get(q.cell); if (cv) cv.setQueued(q.run); }
    for (const cv of this.cells) cv.hideInput();
    if (s.input) { const cv = this.byId.get(s.input.cell); if (cv) cv.askInput(s.input.prompt, s.input.password); }
    this.vars = s.variables || [];
    this.renderVars();
    this.paintKernel();
    this.paintNotice();
  }

  // 跑 ------------------------------------------------------------------------
  async runCell(cv, { advance = false, insert = false } = {}) {
    const go = cv.kind === "code" && cv.source.trim() !== "";
    const source = cv.source;
    if (go) cv.setQueued();
    // 先挪到下一格再发请求：第一次跑要先起内核，请求可能要一两秒，这期间接着打的字要落在下一格，不能落回刚跑的这一格
    if (advance || insert) this.advance(cv, insert);
    if (!go) return;
    try {
      const r = await rt.execute(this.id, cv.id, source);
      if (cv.state === "queued") cv.run = Math.max(cv.run, r.run);
    } catch (e) {
      cv.state = "idle";
      cv.paintCount();
      if (!this.handleBlocked(e)) cv.showNote(`没跑起来：${e.message}`);
    }
    if (this.dirty) this.save();
  }

  /** 跑完到下一格；最后一格（或者 insert）就在下面加一格代码。 */
  advance(cv, insert) {
    const i = this.cells.indexOf(cv);
    if (insert || i === this.cells.length - 1) { this.insert("code", i + 1); return; }
    this.cells[i + 1].focus();
  }

  async runAll() {
    for (const cv of this.cells) {
      if (cv.kind === "markdown" && cv.editing) cv.showMarkdown();
    }
    for (const cv of this.cells) {
      if (cv.kind !== "code" || !cv.source.trim()) continue;
      cv.setQueued();
      try {
        const r = await rt.execute(this.id, cv.id, cv.source);
        if (cv.state === "queued") cv.run = Math.max(cv.run, r.run);
      } catch (e) {
        cv.state = "idle";
        cv.paintCount();
        if (!this.handleBlocked(e)) toast(`没跑起来：${e.message}`);
        break;
      }
    }
    if (this.dirty) this.save();
  }

  async interrupt() {
    try { await rt.interrupt(this.id); } catch (e) { if (!this.handleBlocked(e)) toast(`没中断成：${e.message}`); }
  }

  /** 重启要点两下：变量会全部清空，第一下只把按钮换成"确认重启"，3 秒内再点才重启。 */
  async restart() {
    const label = this.restartBtn.lastChild;
    const arm = (on) => {
      label.textContent = on ? "确认重启" : "重启";
      this.restartBtn.setAttribute("aria-label", on ? "确认重启：变量会全部清空" : "重启");
      this.restartBtn.classList.toggle("is-armed", on);
    };
    if (Date.now() - this.restartArmed > 3000) {
      this.restartArmed = Date.now();
      arm(true);
      setTimeout(() => { if (Date.now() - this.restartArmed >= 3000) arm(false); }, 3100);
      return;
    }
    this.restartArmed = 0;
    arm(false);
    try {
      await rt.restart(this.id);
      toast("内核重启了，变量已清空");
    } catch (e) {
      if (!this.handleBlocked(e)) toast(`没重启成：${e.message}`);
    }
  }

  async stopKernel() {
    try {
      await rt.stop(this.id);
      toast("内核停了：变量清空，内存还回去了；下次跑格子时再起");
    } catch (e) {
      if (!this.handleBlocked(e)) toast(`没停成：${e.message}`);
    }
  }

  handleBlocked(e) {
    if (e && (e.code === "off" || e.code === "remote" || e.code === "origin")) { this.view.blocked(e); return true; }
    if (e && e.status === 404) { this.view.gone(this); return true; }
    return false;
  }

  // 改格子 --------------------------------------------------------------------
  setActive(cv) { this.active = cv; }

  insert(kind, at, source = "") {
    const cell = { cell_type: kind, id: newId(), metadata: {}, source };
    if (kind === "code") Object.assign(cell, { execution_count: null, outputs: [] });
    while (this.byId.has(cell.id)) cell.id = newId();
    const cv = new CellView(this, cell);
    this.cells.splice(at, 0, cv);
    this.byId.set(cv.id, cv);
    const after = this.cells[at + 1];
    if (after) this.cellsEl.insertBefore(cv.el, after.el);
    else this.cellsEl.append(cv.el);
    this.markDirty("source");
    cv.focus();
    cv.el.scrollIntoView({ block: "nearest" });
    return cv;
  }

  remove(cv) {
    const i = this.cells.indexOf(cv);
    if (i < 0) return;
    this.cells.splice(i, 1);
    this.byId.delete(cv.id);
    cv.el.remove();
    this.markDirty("source");
    if (cv.source.trim() || (cv.cell.outputs || []).length) this.offerUndo(cv, i);
    const next = this.cells[i] || this.cells[i - 1];
    if (next) next.el.focus({ preventScroll: true });
  }

  /** 删掉的一格可以撤回（8 秒内）：工具条上出一个「撤销」。 */
  offerUndo(cv, at) {
    clearTimeout(this.undoTimer);
    this.undo = { cv, at };
    fill(this.undoEl, "删掉了一格 · ", h("button", { class: "text-btn", type: "button", onClick: () => {
      const u = this.undo;
      this.undo = null;
      this.undoEl.hidden = true;
      if (!u) return;
      const pos = Math.min(u.at, this.cells.length);
      this.cells.splice(pos, 0, u.cv);
      this.byId.set(u.cv.id, u.cv);
      const after = this.cells[pos + 1];
      if (after) this.cellsEl.insertBefore(u.cv.el, after.el); else this.cellsEl.append(u.cv.el);
      this.markDirty("source");
      u.cv.el.focus();
    } }, "撤销"));
    this.undoEl.hidden = false;
    this.undoTimer = setTimeout(() => { this.undo = null; this.undoEl.hidden = true; }, 8000);
  }

  move(cv, dir) {
    const i = this.cells.indexOf(cv);
    const j = i + dir;
    if (i < 0 || j < 0 || j >= this.cells.length) return;
    this.cells.splice(i, 1);
    this.cells.splice(j, 0, cv);
    const after = this.cells[j + 1];
    if (after) this.cellsEl.insertBefore(cv.el, after.el); else this.cellsEl.append(cv.el);
    this.markDirty("source");
    cv.el.focus({ preventScroll: true });
    cv.el.scrollIntoView({ block: "nearest" });
  }

  switchKind(cv, kind) {
    const i = this.cells.indexOf(cv);
    if (i < 0 || cv.kind === kind) return;
    const cell = { cell_type: kind, id: cv.id, metadata: cv.cell.metadata || {}, source: cv.source };
    if (kind === "code") Object.assign(cell, { execution_count: null, outputs: [] });
    const nv = new CellView(this, cell);
    this.cells[i] = nv;
    this.byId.set(nv.id, nv);
    cv.el.replaceWith(nv.el);
    this.markDirty("source");
    nv.focus();
  }

  clearAll() {
    for (const cv of this.cells) {
      if (cv.kind !== "code") continue;
      cv.clearOutputs();
      cv.cell.execution_count = null;
      cv.status = "";
      cv.time.textContent = "";
      cv.paintCount();
    }
    this.markDirty("output");
  }

  cellMenu(cv, anchor) {
    const i = this.cells.indexOf(cv);
    const items = [];
    if (cv.kind === "code") items.push({ label: "跑这一格", onClick: () => this.runCell(cv) });
    items.push({ label: "在下面加一格代码", onClick: () => this.insert("code", i + 1) });
    items.push({ label: "在下面加一格文字", onClick: () => this.insert("markdown", i + 1) });
    if (i > 0) items.push({ label: "上移", onClick: () => this.move(cv, -1) });
    if (i < this.cells.length - 1) items.push({ label: "下移", onClick: () => this.move(cv, 1) });
    if (cv.kind !== "code") items.push({ label: "改成代码格", onClick: () => this.switchKind(cv, "code") });
    if (cv.kind !== "markdown") items.push({ label: "改成文字格", onClick: () => this.switchKind(cv, "markdown") });
    if (cv.kind === "code" && cv.cell.outputs.length) {
      items.push({ label: "清空输出", onClick: () => { cv.clearOutputs(); this.markDirty("output"); } });
    }
    items.push({ separator: true }, { label: "删掉这一格", onClick: () => this.remove(cv) });     // 删了能撤销（offerUndo）
    openMenu(anchor, items, "这一格的操作");
  }

  moreMenu() {
    openMenu(this.moreBtn, [
      { label: "下载 .ipynb", onClick: () => this.downloadFile() },
      { label: "导出到 Colab…", onClick: () => openColabExport(this) },
      { separator: true },
      { label: "清空全部输出", onClick: () => this.clearAll() },
      { label: "停掉内核", onClick: () => this.stopKernel() },
      { label: "改名…", onClick: () => this.renameDialog() },
      { separator: true },
      { label: "删掉这个笔记本…", onClick: () => this.view.confirmDelete({ id: this.id, name: this.name }) },   // 弹框确认
    ], "笔记本的操作");
  }

  async downloadFile() {
    try {
      if (this.dirty) await this.save();
      await download(await rt.file(this.id), `${this.name}.ipynb`);
    } catch (e) {
      if (!this.handleBlocked(e)) toast(`没下载成：${e.message}`);
    }
  }

  renameDialog() {
    const field = h("input", { class: "input", value: this.name, maxlength: "60", "aria-label": "新名字" });
    const err = h("p", { class: "rt-form-error", hidden: true });
    const form = h("form", { class: "rt-form" }, field, err,
      h("div", { class: "rt-form-actions" }, h("button", { class: "btn btn-primary btn-small", type: "submit" }, "改名")));
    const close = openSheet("改名", form);
    field.select();
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        if (this.dirty) await this.save();
        const r = await rt.rename(this.id, field.value);
        this.meta.name = r.name;
        this.version = r.version;
        this.nameBtn.textContent = r.name;
        this.view.renamed(this.id, r.name);
        close();
      } catch (ex) {
        if (this.handleBlocked(ex)) { close(); return; }
        err.textContent = ex.message;
        err.hidden = false;
      }
    });
  }

  // 保存 ----------------------------------------------------------------------
  payload() {
    return { ...this.nb, cells: this.cells.map((cv) => cv.cell) };
  }

  markDirty(kind) {
    if (kind === "source") this.sourceDirty = true;
    this.dirty = true;
    if (!this.firstDirty) this.firstDirty = Date.now();
    clearTimeout(this.saveTimer);
    if (this.conflict) { this.paintSave(); return; }
    const wait = Math.max(0, Math.min(SAVE_IDLE, this.firstDirty + SAVE_MAX - Date.now()));
    this.saveTimer = setTimeout(() => this.save(), wait);
    this.paintSave();
  }

  save() {
    clearTimeout(this.saveTimer);
    if (this.saving) { this.saveAgain = true; return this.saving; }
    if (!this.dirty || this.conflict) return Promise.resolve();
    const body = this.payload();
    const hadSource = this.sourceDirty;
    this.dirty = false;
    this.sourceDirty = false;
    this.firstDirty = 0;
    this.saving = rt.save(this.id, body, this.version)
      .then((r) => { this.version = r.version; this.saveError = ""; })
      .catch((e) => {
        this.dirty = true;
        if (hadSource) this.sourceDirty = true;
        if (e.code === "conflict") return this.onConflict();
        if (this.handleBlocked(e)) return undefined;
        this.saveError = e.message;
        return undefined;
      })
      .finally(() => {
        this.saving = null;
        this.paintSave();
        if (this.saveAgain) { this.saveAgain = false; if (this.dirty && !this.conflict) this.markDirty(this.sourceDirty ? "source" : "output"); }
      });
    this.paintSave();
    return this.saving;
  }

  /** 别处改过文件：这边只有输出变了，就换成最新的文件、补上输出接着用；这边改过代码，让人选。 */
  async onConflict() {
    if (!this.sourceDirty) {
      try {
        await this.reload();
        toast("这个笔记本在别处改过了，已换成最新的");
        return;
      } catch (e) { /* 退回让人选 */ }
    }
    this.conflict = true;
    this.paintNotice();
  }

  async reload() {
    this.stopPolling();
    const active = this.active ? this.cells.indexOf(this.active) : -1;
    this.conflict = false;
    this.dirty = false;
    this.sourceDirty = false;
    this.firstDirty = 0;
    clearTimeout(this.saveTimer);
    await this.load();
    this.paintNotice();
    if (active >= 0 && this.cells[active]) this.cells[active].el.focus({ preventScroll: true });
    this.poll();
  }

  async saveAsCopy() {
    try {
      const r = await rt.create(`${this.name}（副本）`.slice(0, 60), this.payload());
      toast("另存好了，这里打开的是副本");
      this.view.openCopy(r.id);
    } catch (e) {
      if (!this.handleBlocked(e)) toast(`没另存成：${e.message}`);
    }
  }

  // 画 ------------------------------------------------------------------------
  paintAll() {
    this.paintSave();
    this.paintKernel();
    this.paintNotice();
  }

  paintSave() {
    let text = "已保存";
    let cls = "";
    if (this.conflict) { text = "没保存：别处改过"; cls = "is-bad"; }
    else if (this.saveError && this.dirty) { text = `没存上：${this.saveError}`; cls = "is-bad"; }
    else if (this.saving) text = "正在保存";
    else if (this.dirty) text = "有改动";
    this.saveEl.textContent = text;
    this.saveEl.className = `rt-save ${cls}`;
  }

  paintKernel() {
    const s = this.kernel.state;
    this.kernelEl.dataset.state = s;
    this.kernelEl.lastChild.textContent = KERNEL_TEXT[s] || s;
    const bits = [];
    if (this.kernel.python) bits.push(`Python ${this.kernel.python}`);
    if (s === "none") bits.push("跑格子时会自动启动");
    if (this.kernel.q_problem) bits.push(this.kernel.q_problem);
    this.kernelEl.title = bits.join("；");
    const busy = s === "busy" || this.cells.some((cv) => cv.state !== "idle");
    this.stopBtn.disabled = !busy;
    this.restartBtn.disabled = s === "restarting" || s === "starting";
  }

  paintNotice() {
    const parts = [];
    if (this.conflict) {
      parts.push(h("div", { class: "error-box rt-conflict", role: "alert" },
        "这个笔记本在别处改过了（别的窗口或助手），这边的改动还没存。",
        h("div", { class: "rt-conflict-actions" },
          h("button", { class: "btn btn-small", type: "button", onClick: () => this.saveAsCopy() }, "把这边的另存一份"),
          h("button", { class: "btn btn-small", type: "button", onClick: () => this.reload().catch((e) => toast(e.message)) },
            "打开最新的（这边没存的改动会丢掉）"))));
    }
    if (this.offline) parts.push(h("div", { class: "notice-box", role: "status" }, `连不上服务，正在重试：${this.offline}`));
    if (this.kernel.state === "dead") {
      parts.push(h("div", { class: "notice-box rt-dead", role: "status" },
        h("div", {}, "内核退出了，变量没了；下次跑格子时会起一个新的。"),
        this.kernel.message ? h("pre", { class: "rt-dead-detail" }, this.kernel.message) : null));
    }
    fill(this.notice, ...parts);
  }

  // 变量 ----------------------------------------------------------------------
  setVarsOpen(open, remember = true) {
    this.varsOpen = open;
    this.mainEl.dataset.vars = open ? "open" : "closed";
    this.paintVarsBtn();
    if (remember) writePref(VARS_PREF, open ? "1" : "0");
  }

  /** 宽屏上「变量」是开关（右边一栏）；窄屏上它只是打开浮层，不显示成按下的样子。 */
  paintVarsBtn() {
    if (this.app.stageWidth(this.el) >= WIDE) this.varsBtn.setAttribute("aria-pressed", String(this.varsOpen));
    else this.varsBtn.removeAttribute("aria-pressed");
  }

  toggleVars() {
    if (this.app.stageWidth(this.el) < WIDE) { this.paintVarsBtn(); this.varsSheet(); return; }
    this.setVarsOpen(!this.varsOpen);
    this.renderVars();
  }

  varsList() {
    if (!this.vars.length) {
      return h("p", { class: "rt-vars-empty" }, this.kernel.state === "none" || this.kernel.state === "dead"
        ? "内核没在跑。跑过格子以后，定义的变量列在这里。" : "还没有变量。跑过的格子里定义的变量列在这里。");
    }
    return h("table", { class: "data rt-vars-table" },
      h("thead", {}, h("tr", {}, h("th", {}, "名字"), h("th", {}, "类型"), h("th", {}, "大小"))),
      h("tbody", {}, ...this.vars.map((v) => {
        const can = PREVIEW_TYPES.has(v.type);
        const name = can ? h("button", { class: "text-btn rt-var-name", type: "button", title: "看前 500 行",
          onClick: () => this.preview(v.name) }, v.name) : h("span", { class: "rt-var-name" }, v.name);
        const size = v.repr || [v.shape, fmtBytes(v.size)].filter(Boolean).join(" · ");
        return h("tr", {}, h("td", {}, name), h("td", { class: "text" }, v.type), h("td", { class: "text rt-var-size", title: size }, size));
      })));
  }

  renderVars() {
    this.paintVarsBtn();
    if (!this.varsOpen) { this.side.replaceChildren(); return; }
    fill(this.side, h("div", { class: "rt-vars-head" }, h("h2", {}, "变量"), h("span", { class: "rt-vars-count" },
      this.vars.length ? `${this.vars.length} 个` : "")), this.varsList());
  }

  varsSheet() {
    const body = h("div", { class: "rt-vars-sheet" }, this.varsList());
    openSheet("变量", body);
  }

  async preview(name) {
    const body = h("div", { class: "rt-preview" }, h("div", { class: "loading" }, h("span", { class: "spinner" }), "取数中"));
    openSheet(name, body);
    try {
      const r = await rt.variable(this.id, name);
      if (!r.table) { fill(body, h("p", { class: "hint" }, "这个变量不能当表格看。")); return; }
      fill(body, renderTable(r.table));
    } catch (e) {
      fill(body, errorBox(e.message));
    }
  }
}
