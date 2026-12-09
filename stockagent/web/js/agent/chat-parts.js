// 助手模块在对话里加的东西。后端是 server/agent（iPhone 版的后端没有），ChatView 只在 app.has("agent") 时用这里：
// · 批准卡片、计划卡片、Bot 醒来的那一行
// · 每一轮下面的那一条：这一轮改了几处、撤销 / 恢复，「从这里改」「从这里分叉」「复制」
// · 输入框：附件（文本、CSV、图片）、@ 引用（股票、回测类记录、选股记录）、/ 命令，和这段对话的权限档、计划模式
// 接口和规则见 docs/tx-agent-notes.md 第 2、3 节。文字一律当文字放进页面（h() 的字符串子节点是文本节点）。
//
// 几个数的来处
// · 图片上传前缩到长边 1568：Claude 较早的模型长边处理到 1568 像素、4.7 以后 2576，超了由接口缩小（第 3 节，12-08 读的
//   build-with-claude/vision）；先在这里缩，省流量，也不会因为原图超过 2 MB 被拒。GIF 可能是动图，不缩
// · 一条消息最多 6 个附件、其中 4 张图，一个不超过 2 MB；最多 6 条引用：和后端 inputs.py 的上限一样，在这里先拦，免得传完才报错
// · @ 候选：股票最多 6 只、记录最多 6 条；打字停 200 毫秒再查（和命令面板的股票搜索一样不逐字发请求）

import { api } from "../api.js";
import { copyText, fill, fmtAgo, h, icon, openMenu, openSheet, toast } from "../ui.js";
import { agentApi, fileBase64 } from "./api.js";

const MAX_FILES = 6;
const MAX_IMAGES = 4;
const MAX_BYTES = 2_000_000;
const MAX_REFS = 6;
const MAX_SIDE = 1568;
const IMAGE_TYPES = /^image\/(png|jpeg|gif|webp)$/;

// 图标里没有的几样：照 ui.js 的 ICONS 画（24 网格、1.7 线宽、圆头圆角）
const GLYPHS = {
  clip: "M15.5 7.5l-6.8 6.8a1.9 1.9 0 0 0 2.7 2.7l7-7a3.6 3.6 0 0 0-5.1-5.1l-7.2 7.2a5.3 5.3 0 0 0 7.5 7.5l6.2-6.2",
  shield: "M12 3.5l7 2.6v5.4c0 4.1-2.8 7.5-7 9-4.2-1.5-7-4.9-7-9V6.1z",
  undo: "M9 7.5L5 11.5l4 4M5.5 11.5H14a4.5 4.5 0 0 1 0 9h-2",
  redo: "M15 7.5l4 4-4 4M18.5 11.5H10a4.5 4.5 0 0 0 0 9h2",
  branch: "M7 4.5v15M7 9.5c0 3 10 2 10 6v4M17 4.5v3",
  at: "M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0zM15.5 12v1.5a2.5 2.5 0 0 0 5 0V12a8.5 8.5 0 1 0-3.3 6.7",
};
export function glyph(name, extra = {}) {
  const svg = icon("__none__", extra);
  svg.firstChild.setAttribute("d", GLYPHS[name] || "");
  return svg;
}

const fmtSize = (n) => (n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)} MB` : n >= 1000 ? `${Math.round(n / 1000)} KB` : `${n} 字节`);

// ------------------------------------------------------------ 批准卡片 ----
const DECIDED = {
  allowed: "批准了，已经执行",
  denied: "拒绝了，没有执行",
  expired: "没人点，过期了，没有执行",
  interrupted: "这一轮停止了，没有执行",
};

/**
 * 用键盘在卡片上点了按钮：按钮随即被换掉，焦点会掉回 body，下一次 Tab 得从页面最上面走起。交给对话的输入框。
 * 只在 :focus-visible（键盘过来的）时这样做：鼠标、触屏点的不动，免得手机上弹出键盘。
 */
function byKeys(btn) {
  return btn.matches(":focus-visible");
}

/** 批准卡片（kind "approval"）：要先问的那一步停在这里，点了才接着走。代码全文照样给人看，写明没有沙箱。 */
export function approvalCard(msg, chat) {
  const c = msg.content || {};
  const waiting = c.state === "waiting";
  // 等批准时用盾牌：是权限档在问你，和输入框下面的权限档按钮同一个图标；警告三角说重了，这一步做什么风险那行写着
  const head = h("div", { class: "ap-head" }, waiting ? glyph("shield") : icon(c.state === "allowed" ? "check" : "close"),
    h("span", { class: "ap-title" }, waiting ? "要你批准：" : "", c.title || c.tool));
  const risk = h("p", { class: "ap-risk" }, `这一步会：${c.risk_text || "改动本机数据"}`);
  const body = c.code
    ? [h("pre", { class: "ap-code", tabindex: "0", "aria-label": "要运行的代码" }, h("code", {}, c.code)),
      h("p", { class: "ap-note" }, c.code_note || "")]
    : c.args && c.args !== "{}" ? [h("pre", { class: "ap-args", tabindex: "0", "aria-label": "参数" }, c.args)] : [];
  const foot = h("div", { class: "ap-foot" });
  const el = h("article", { class: "msg msg-approval", dataset: { state: c.state || "waiting" },
    role: waiting ? "group" : null, "aria-label": waiting ? `要你批准：${c.title || c.tool}` : null }, head, risk, ...body, foot);
  if (!waiting) {
    const remembered = c.state === "allowed" && c.decision === "allow_conversation";
    fill(foot, h("p", { class: "ap-done" }, remembered ? "批准了，这段对话里同样的操作以后不再问" : DECIDED[c.state] || c.state));
    return el;
  }
  const buttons = [];
  const decide = async (decision, btn) => {
    const keys = byKeys(btn);
    buttons.forEach((b) => { b.disabled = true; });
    btn.dataset.busy = "true";
    try {
      await agentApi.decide(c.approval_id, decision);
      // 结果随这一轮的事件推回来（卡片换成批准后的样子）；推回来之前先写一句
      fill(foot, h("p", { class: "ap-done" }, decision === "deny" ? "拒绝了，没有执行" : "批准了，正在执行"));
      if (keys && chat) chat.input.focus({ preventScroll: true });
    } catch (e) {
      buttons.forEach((b) => { b.disabled = false; });
      delete btn.dataset.busy;
      if (keys) btn.focus();
      toast(e.message);
    }
  };
  const add = (label, decision, cls) => {
    const b = h("button", { class: `btn btn-small ${cls}`, type: "button", onClick: () => decide(decision, b) }, label);
    buttons.push(b);
    return b;
  };
  const minutes = Math.round((c.timeout || 600) / 60);
  fill(foot, h("div", { class: "ap-actions" },
    add("批准", "allow", "btn-primary"),
    c.rememberable ? add("这段对话都批准", "allow_conversation", "") : null,
    add("拒绝", "deny", "btn-quiet")),
  h("p", { class: "ap-time" }, `${minutes} 分钟内没点就不做`));
  return el;
}

// ------------------------------------------------------------ 计划卡片 ----
const PLAN_DONE = { accepted: "同意了，照计划做", revised: "提了修改意见，重新出计划", dismissed: "收起了，没有照做" };

/** 计划卡片（kind "plan"）：计划模式下一轮写完计划以后，在这里决定照不照做。 */
export function planCard(msg, chat) {
  const c = msg.content || {};
  const el = h("article", { class: "msg msg-plan", dataset: { state: c.state || "waiting" } });
  if (c.state !== "waiting") {
    fill(el, h("p", { class: "plan-done" }, icon("flag"), PLAN_DONE[c.state] || c.state));
    return el;
  }
  const answer = async (accept, instruction, buttons, from) => {
    if (chat.running) { toast("等这一轮做完再决定"); return; }
    const keys = byKeys(from);
    buttons.forEach((b) => { b.disabled = true; });
    try {
      const res = await agentApi.plan(chat.convId, accept, instruction);
      chat.upsert({ ...msg, content: { ...c, state: res.state } });
      if (keys) chat.input.focus({ preventScroll: true });
      if (res.state === "accepted") chat.kit.setSettings({ plan_mode: false });
      if (res.sent) chat.afterSend(res.sent);
    } catch (e) {
      buttons.forEach((b) => { b.disabled = false; });
      if (keys) from.focus();
      toast(e.message);
    }
  };
  const go = h("button", { class: "btn btn-primary btn-small", type: "button" }, "照计划做");
  const change = h("button", { class: "btn btn-small", type: "button" }, "提修改意见");
  const later = h("button", { class: "btn btn-quiet btn-small", type: "button" }, "先不做");
  const all = [go, change, later];
  go.addEventListener("click", () => answer(true, "", all, go));
  later.addEventListener("click", () => answer(false, "", all, later));
  const box = h("textarea", { class: "textarea", rows: "2", maxlength: "8000", "aria-label": "修改意见",
    placeholder: "哪里要改？比如：先别动自选股，只列出来" });
  const send = h("button", { class: "btn btn-primary btn-small", type: "button" }, "发出修改意见");
  const cancel = h("button", { class: "btn btn-quiet btn-small", type: "button" }, "取消");
  const revise = h("div", { class: "plan-revise", hidden: true }, box, h("div", { class: "plan-actions" }, send, cancel));
  const actions = h("div", { class: "plan-actions" }, ...all);
  change.addEventListener("click", () => { actions.hidden = true; revise.hidden = false; box.focus(); });
  cancel.addEventListener("click", () => { revise.hidden = true; actions.hidden = false; change.focus(); });
  send.addEventListener("click", () => {
    const text = box.value.trim();
    if (!text) { box.focus(); return; }
    answer(false, text, [send, cancel], send);
  });
  fill(el, h("p", { class: "plan-head" }, icon("flag"), "计划写好了，照着做吗？"),
    h("p", { class: "plan-hint" }, "照着做会关掉计划模式；动手时仍按这段对话的权限档，该问的照样问。"),
    actions, revise);
  return el;
}

// ------------------------------------------------------- Bot 醒来的那一行 ----
/** Bot 每次醒来在自己那段对话里发的那条（content.wake）：画成一行说明，不画成"你说的话"的气泡。 */
export function wakeLine(msg) {
  const c = msg.content || {};
  const w = c.wake || {};
  const rest = String(c.text || "").split("\n").slice(1).filter((s) => s.trim());
  return h("article", { class: "msg msg-wake" },
    h("p", { class: "wake-head" }, icon("spark"),
      h("span", {}, `${w.bot ? `Bot「${w.bot}」` : "Bot "}醒来：${w.cause || ""}${w.detail ? `·${w.detail}` : ""}`),
      msg.created_at ? h("time", { class: "wake-time" }, fmtAgo(msg.created_at)) : null),
    rest.length ? h("p", { class: "wake-more" }, rest.join("\n")) : null);
}

// -------------------------------------------------------- 附件和引用的小签 ----
/** 用户消息带的附件和引用（发出去以后显示在气泡上方）。股票的引用点了去行情页。 */
export function sentExtras(content) {
  const files = content.attachments || [];
  const refs = content.refs || [];
  if (!files.length && !refs.length && !content.skill) return null;
  return h("div", { class: "msg-extras" },
    content.skill ? h("span", { class: "x-chip", title: "这一轮带上了这个技能的全文" }, icon("spark"), h("span", {}, `技能 ${content.skill}`)) : null,
    ...files.map((f) => (f.kind === "image"
      ? h("a", { class: "x-chip", href: agentApi.attachmentUrl(f.id), target: "_blank", rel: "noopener", title: `${f.name}（${fmtSize(f.size)}）` },
        glyph("clip"), h("span", {}, f.name))
      : h("span", { class: "x-chip", title: `${f.name}（${fmtSize(f.size)}${f.lines ? `，${f.lines} 行` : ""}）` }, glyph("clip"), h("span", {}, f.name)))),
    ...refs.map((r) => (r.kind === "stock"
      ? h("a", { class: "x-chip", href: `#/market/${encodeURIComponent(r.id)}`, title: r.id }, glyph("at"), h("span", {}, r.label || r.id))
      : h("span", { class: "x-chip", title: r.kind === "screen" ? "选股记录" : "回测类记录" }, glyph("at"), h("span", {}, r.label || r.id)))));
}

// ------------------------------------------------------- 每一轮下面的那一条 ----
/** 用户消息下面：这一轮改了几处和撤销 / 恢复，加一个「⋯」菜单（从这里改、从这里分叉、复制）。
 *  Bot 醒来的那一行只有前一半（menu: false）：那条不是你说的话，不能从那里改。 */
export function turnBar(msg, chat, question, { menu = true } = {}) {
  const turn = chat.kit.turns[String(msg.id)];
  const bar = h("div", { class: "turn-bar" });
  if (turn && turn.count) {
    const parts = [];
    if (turn.undoable) parts.push(`这一轮改了 ${turn.undoable} 处`);
    else if (turn.undone) parts.push(`撤销了 ${turn.undone} 处`);
    if (turn.not_undoable) parts.push(`${turn.not_undoable} 处撤不回`);
    bar.append(h("span", { class: "turn-sum", title: turn.not_undoable ? "往外发出去的内容收不回来；有的模块的操作没有提供撤销" : null }, parts.join("，")));
    if (!chat.running && turn.undoable) {
      bar.append(h("button", { class: "text-btn turn-act", type: "button", onClick: (e) => chat.kit.undo(msg.id, "undo", e.currentTarget) },
        glyph("undo"), "撤销"));
    } else if (!chat.running && turn.undone) {
      bar.append(h("button", { class: "text-btn turn-act", type: "button", onClick: (e) => chat.kit.undo(msg.id, "redo", e.currentTarget) },
        glyph("redo"), "恢复"));
    }
  }
  if (!menu) return bar;
  const more = h("button", { class: "icon-btn turn-more", type: "button", "aria-label": "这条消息的操作", "aria-haspopup": "menu",
    title: "从这里改、分叉、复制", onClick: () => openMenu(more, [
      { label: "从这里改", icon: "pencil", disabled: chat.running, why: "等这一轮做完再改", onClick: () => chat.kit.startEdit(msg, question) },
      { label: "从这里分叉", icon: "forward", disabled: chat.running, why: "等这一轮做完再分叉", onClick: () => chat.kit.fork(msg) },
      { label: "复制这条", icon: "copy", onClick: () => copyText(question) },
    ], "消息的操作") }, icon("more"));
  bar.append(more);
  return bar;
}

// ---------------------------------------------------------------- 输入框 ----
/** 输入框里助手模块的部分：小签（附件、引用）、工具条（附件、计划模式、权限档）、/ 和 @ 的候选。
 *  这段对话的设置（权限档、计划模式、模型）在还没有对话时先记着，建好对话、发第一条之前补上。 */
export class AgentKit {
  constructor(chat) {
    this.chat = chat;
    this.app = chat.app;
    this.files = [];                 // { key, name, size, kind, data, error }
    this.refs = [];                  // { kind, id, label }
    this.meta = null;                // /api/agent/meta
    this.settings = null;            // 这段对话的设置（没有对话时是默认的，加上还没发出去的 pending）
    this.pending = {};               // 还没有对话时改的设置
    this.turns = {};                 // { turn_id: { count, undoable, undone, not_undoable } }
    this.allowances = [];
    this.commands = null;            // / 命令（含开着的技能），第一次打 / 时取
    this.pop = null;                 // { type: "slash" | "at", items, active, query }
    this.popSeq = 0;
    this.nextKey = 1;

    this.picker = h("input", { type: "file", multiple: true, hidden: true,
      onChange: (e) => { const list = [...e.target.files]; e.target.value = ""; this.addFiles(list); } });
    this.attachBtn = h("button", { class: "icon-btn", type: "button", "aria-label": "加附件", title: "加附件：文本、CSV、图片（也可以粘贴或拖进来）",
      onClick: () => this.picker.click() }, glyph("clip"));
    this.atBtn = h("button", { class: "icon-btn", type: "button", "aria-label": "引用股票或记录", title: "引用股票、回测或选股记录（也可以直接打 @）",
      onClick: () => this.insertAt() }, glyph("at"));
    this.planBtn = h("button", { class: "cmp-pill cmp-plan", type: "button", "aria-pressed": "false",
      title: "计划模式：先查清楚、给出计划，你同意后才改动", onClick: () => this.setSettings({ plan_mode: !this.settings?.plan_mode }, true) },
    icon("flag"), h("span", {}, "计划"));
    this.permText = h("span", {}, "自动");
    this.permBtn = h("button", { class: "cmp-pill cmp-perm", type: "button", "aria-haspopup": "menu",
      onClick: () => this.openPermMenu() }, glyph("shield"), this.permText, icon("chevron"));
    this.chips = h("div", { class: "cmp-chips", hidden: true });
    this.tools = h("div", { class: "cmp-tools" }, this.attachBtn, this.atBtn, this.picker, h("span", { class: "cmp-gap" }), this.planBtn, this.permBtn);
    this.popEl = h("div", { class: "cmp-pop", role: "listbox", id: "cmp-pop", hidden: true, "aria-label": "候选" });
    this.loadMeta();
    this.syncControls();
  }

  /** 权限档、计划模式只在"接入自己的 API"这条路上起作用（Managed Agents、演示模式不经过这些钩子），别的路上不显示。 */
  controlsApply() {
    const mode = (this.app.status.agent || {}).mode;
    return mode === "custom" || mode === "off" || !mode;
  }

  async loadMeta() {
    try {
      this.meta = await agentApi.meta();
      if (!this.chat.convId) this.useDefaults();
    } catch (e) { /* 读不到就按出厂的「自动」显示 */ }
  }

  useDefaults() {
    this.settings = { permission: (this.meta && this.meta.default_permission) || "auto", plan_mode: false, model: "", ...this.pending };
    this.turns = {};
    this.allowances = [];
    this.syncControls();
  }

  levelLabel(id) {
    const lv = this.meta && this.meta.levels.find((l) => l.id === id);
    return lv ? lv.label : { read_only: "只读", auto: "自动", full: "完全" }[id] || id;
  }

  syncControls() {
    const show = this.controlsApply();
    this.planBtn.hidden = !show;
    this.permBtn.hidden = !show;
    const s = this.settings || { permission: "auto", plan_mode: false };
    this.permText.textContent = this.levelLabel(s.permission);
    this.permBtn.dataset.level = s.permission;
    this.permBtn.title = `这段对话的权限档：${this.levelLabel(s.permission)}${s.model ? `；模型 ${s.model}` : ""}`;
    this.permBtn.setAttribute("aria-label", this.permBtn.title);
    this.planBtn.setAttribute("aria-pressed", String(Boolean(s.plan_mode)));
    this.chat.input.placeholder = s.plan_mode ? "说说要做什么，它先查清楚、写出计划" : this.chat.placeholder;
  }

  /** 打开一段对话时：读它的设置、各轮的改动。 */
  async load(cid) {
    try {
      const v = await agentApi.view(cid);
      if (cid !== this.chat.convId) return;
      this.applyView(v);
    } catch (e) {
      if (cid === this.chat.convId) { this.turns = {}; this.chat.renderTurnBars(); }
    }
  }

  /** / 命令改了设置（/plan、/permission、/model）：只换设置，各轮的改动不动。 */
  applySettings(settings) {
    this.settings = settings;
    this.syncControls();
  }

  applyView(v) {
    if (v.settings) this.settings = v.settings;
    this.turns = v.turns || {};
    this.allowances = v.allowances || [];
    this.syncControls();
    this.chat.renderTurnBars();
  }

  /** 改这段对话的设置。还没有对话时先记着（发第一条之前补上）。 */
  async setSettings(changes, fromUser = false) {
    const before = this.settings;
    this.settings = { ...(this.settings || {}), ...changes };
    this.syncControls();
    if (!this.chat.convId) { this.pending = { ...this.pending, ...changes }; return; }
    if (!fromUser) return;                            // 后端已经改过（同意计划时关掉了计划模式），这里只是跟上
    try {
      this.applyView(await agentApi.patch(this.chat.convId, changes));
      if ("plan_mode" in changes) toast(changes.plan_mode ? "计划模式开了：先查清楚、写出计划，你同意后才改动" : "计划模式关了");
    } catch (e) {
      this.settings = before;
      this.syncControls();
      toast(e.message);
    }
  }

  /** 建好对话以后、发第一条之前：把先记着的设置补上。 */
  async flushPending(cid) {
    if (!Object.keys(this.pending).length) return;
    const changes = this.pending;
    this.pending = {};
    try { this.applyView(await agentApi.patch(cid, changes)); } catch (e) { toast(e.message); }
  }

  /** 新对话、打开别的对话：附件、引用、候选清掉，设置回到默认（打开的对话随后读自己的）。 */
  reset() {
    this.files = [];
    this.refs = [];
    this.pending = {};
    this.closePop();
    this.renderChips();
    this.useDefaults();
  }

  openPermMenu() {
    const s = this.settings || {};
    const levels = (this.meta && this.meta.levels) || [{ id: "read_only", label: "只读" }, { id: "auto", label: "自动" }, { id: "full", label: "完全" }];
    const short = { read_only: "改动前都先问", auto: "跑代码、删除前先问", full: "什么都不问" };
    openMenu(this.permBtn, [
      ...levels.map((l) => ({ label: `${l.label} · ${short[l.id] || ""}`, current: s.permission === l.id,
        onClick: () => { if (s.permission !== l.id) this.setSettings({ permission: l.id }, true); } })),
      { separator: true },
      { label: s.model ? `这段对话的模型：${s.model}` : "这段对话换个模型…", icon: "pencil", onClick: () => this.editModel() },
      this.allowances.length ? { label: `已经放行的 ${this.allowances.length} 项…`, icon: "check", onClick: () => this.showAllowances() } : null,
      { label: "默认的权限档和助手的设置", icon: "settings", onClick: () => this.app.go("#/agent") },
    ], "这段对话怎么做事");
  }

  editModel() {
    const s = this.settings || {};
    const agent = this.app.status.agent || {};
    const input = h("input", { class: "input", value: s.model || "", maxlength: "120", spellcheck: "false", autocapitalize: "off",
      placeholder: agent.model || "模型名", "aria-label": "模型名" });
    const save = async (model) => {
      close();
      await this.setSettings({ model }, true);
    };
    const close = openSheet("这段对话用的模型", h("div", { class: "ag-sheet-form" },
      h("p", { class: "hint" }, `同一个接口、同一个密钥，只换模型名。空着就跟设置页一样${agent.model ? `（${agent.model}）` : ""}。`),
      input,
      h("div", { class: "ag-actions" },
        h("button", { class: "btn btn-primary btn-small", type: "button", onClick: () => save(input.value.trim()) }, "用这个模型"),
        s.model ? h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => save("") }, "改回设置页的") : null)));
    input.focus();
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) save(input.value.trim()); });
  }

  showAllowances() {
    const tools = (this.meta && this.meta.risks) || {};
    const list = h("div", { class: "ag-rows" });
    const render = () => fill(list, ...(this.allowances.length ? this.allowances.map((a) => h("div", { class: "ag-row" },
      h("div", { class: "ag-row-main" }, h("b", {}, a.tool), h("small", {}, `${(a.risks || []).map((r) => tools[r] || r).join("、")} · ${fmtAgo(a.created_at)}`)),
      h("button", { class: "btn btn-small", type: "button", onClick: async () => {
        try { this.applyView(await agentApi.revoke(this.chat.convId, a.id)); render(); } catch (e) { toast(e.message); }
      } }, "收回"))) : [h("p", { class: "hint" }, "都收回了。")]));
    render();
    openSheet("这段对话里已经放行的", h("div", {}, h("p", { class: "hint" }, "点过「这段对话都批准」的操作，在这段对话里不再问。收回以后照权限档问。"), list));
  }

  // ------------------------------------------------------------ 撤销等 ----
  async undo(turnId, way, btn) {
    btn.disabled = true;
    try {
      const fn = way === "undo" ? agentApi.undo : agentApi.redo;
      const res = await fn(this.chat.convId, String(turnId));
      const verb = way === "undo" ? "撤销" : "恢复";
      const n = (way === "undo" ? res.undone : res.redone) || 0;
      const later = way === "undo" && res.also_later ? `（含之后几轮对同样东西的 ${res.also_later} 处）` : "";
      toast(`${verb}了 ${n} 处改动${later}`);
      this.applyView(res);
      const failed = res.failed || [];
      if (failed.length) {                               // 没撤成的留在那一轮下面，不随提示条消失
        const node = this.chat.items.get(Number(turnId));
        const bar = node && node.querySelector(":scope > .turn-bar");
        if (bar) bar.after(h("p", { class: "turn-err", role: "alert" },
          `${failed.length} 处没${verb}成：${failed.map((f) => `「${f.title}」${f.error}`).join("；")}`));
      }
    } catch (e) {
      btn.disabled = false;
      toast(e.message);
    }
  }

  startEdit(msg, question) {
    const node = this.chat.items.get(msg.id);
    if (!node) return;
    const later = Object.entries(this.turns).filter(([tid, t]) => Number(tid) >= msg.id && t.undoable).reduce((n, [, t]) => n + t.undoable, 0);
    const box = h("textarea", { class: "textarea", rows: "3", maxlength: "8000", "aria-label": "改这条消息" });
    box.value = question;
    const undo = h("input", { type: "checkbox", checked: true });
    const send = h("button", { class: "btn btn-primary btn-small", type: "button" }, "重新问");
    const cancel = h("button", { class: "btn btn-quiet btn-small", type: "button" }, "取消");
    const editor = h("div", { class: "msg-edit" }, box,
      later ? h("label", { class: "check" }, undo, `同时撤销这一轮和之后各轮的 ${later} 处改动`) : null,
      h("p", { class: "hint" }, "这条和它后面的消息会去掉，换成改过的这条重新问。"),
      h("div", { class: "plan-actions" }, send, cancel));
    const bubble = node.querySelector(".bubble");
    const bar = node.querySelector(".turn-bar");
    bubble.hidden = true;
    if (bar) bar.hidden = true;
    node.append(editor);
    node.classList.add("editing");
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
    const restore = () => { editor.remove(); bubble.hidden = false; if (bar) bar.hidden = false; node.classList.remove("editing"); };
    cancel.addEventListener("click", restore);
    // Esc 只收起这个编辑框：拦住，不让它冒到 main.js 去把整个助手抽屉也关了
    box.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); restore(); } });
    send.addEventListener("click", async () => {
      const text = box.value.trim();
      if (!text) { box.focus(); return; }
      if (this.chat.running) { toast("等这一轮做完再改"); return; }
      send.disabled = true;
      cancel.disabled = true;
      const ctx = this.chat.contextOf(msg);
      try {
        const res = await agentApi.edit(this.chat.convId, msg.id, ctx ? `${text}\n\n（当前页面：${ctx}）` : text, !later || undo.checked);
        this.chat.dropFrom(msg.id);
        if (res.undo && res.undo.undone) toast(`撤销了 ${res.undo.undone} 处改动`);
        this.chat.afterSend(res.sent);
      } catch (e) {
        send.disabled = false;
        cancel.disabled = false;
        toast(e.message);
      }
    });
  }

  async fork(msg) {
    try {
      const made = await agentApi.fork(this.chat.convId, msg.id);
      await this.chat.open(made.id);
      toast(`分叉成了新对话「${made.title}」，原来的那段没动`);
    } catch (e) {
      toast(e.message);
    }
  }

  // --------------------------------------------------------------- 附件 ----
  async addFiles(list) {
    for (const file of list) {
      if (this.files.length >= MAX_FILES) { toast(`一条消息最多带 ${MAX_FILES} 个附件`); break; }
      const isImage = file.type.startsWith("image/");
      if (isImage && !IMAGE_TYPES.test(file.type)) { toast(`「${file.name}」：图片只收 PNG、JPEG、GIF、WebP`); continue; }
      if (isImage && this.files.filter((f) => f.kind === "image").length >= MAX_IMAGES) { toast(`一条消息最多带 ${MAX_IMAGES} 张图`); continue; }
      const item = { key: this.nextKey++, name: file.name || (isImage ? "粘贴的图片.png" : "附件.txt"), size: file.size, kind: isImage ? "image" : "text", data: null };
      this.files.push(item);
      this.renderChips();
      try {
        const blob = isImage ? await shrinkImage(file) : file;
        if (blob.size > MAX_BYTES) throw new Error(`「${item.name}」有 ${fmtSize(blob.size)}，超过 2 MB`);
        item.size = blob.size;
        item.data = await fileBase64(blob);
      } catch (e) {
        this.files = this.files.filter((f) => f !== item);
        toast(e.message);
      }
      this.renderChips();
    }
  }

  /** 粘贴：只有文件、没有文字时才当附件（从 Excel 复制几格会同时给文字和一张截图，那时要的是文字）。 */
  takePaste(dt) {
    if (!dt || [...(dt.types || [])].includes("text/plain")) return false;
    return this.takeTransfer(dt);
  }

  /** 粘贴的图片、拖进来的文件。返回 true 表示这一下是附件、不要再当文字处理。 */
  takeTransfer(dt) {
    const files = [...((dt && dt.files) || [])];
    if (!files.length) return false;
    this.addFiles(files);
    return true;
  }

  renderChips() {
    const chips = [
      ...this.files.map((f) => h("span", { class: "x-chip", dataset: { busy: f.data ? null : "true" }, title: `${f.name}（${fmtSize(f.size)}）` },
        f.data ? glyph("clip") : h("span", { class: "spinner" }), h("span", {}, f.name),
        h("button", { type: "button", "aria-label": `去掉附件 ${f.name}`, onClick: () => { this.files = this.files.filter((x) => x !== f); this.renderChips(); this.chat.focus(); } },
          icon("close", { width: "2" })))),
      ...this.refs.map((r) => h("span", { class: "x-chip", title: r.kind === "stock" ? r.id : r.sub || "" }, glyph("at"), h("span", {}, r.label),
        h("button", { type: "button", "aria-label": `去掉引用 ${r.label}`, onClick: () => { this.refs = this.refs.filter((x) => x !== r); this.renderChips(); this.chat.focus(); } },
          icon("close", { width: "2" })))),
    ];
    fill(this.chips, ...chips);
    this.chips.hidden = !chips.length;
  }

  hasInputs() { return this.files.length > 0 || this.refs.length > 0; }

  /** 发出去之前：附件都读完了没有。 */
  ready() {
    if (this.files.some((f) => !f.data)) { toast("附件还在读，稍等一下"); return false; }
    return true;
  }

  /** 把附件传上去（要先有对话），返回编号。传不上就抛错，附件和输入框都留着。 */
  async upload(cid) {
    const ids = [];
    for (const f of this.files) {
      if (!f.id) f.id = (await agentApi.upload(cid, f.name, f.data)).id;
      ids.push(f.id);
    }
    return ids;
  }

  refsForSend() { return this.refs.map((r) => ({ kind: r.kind, id: r.id, label: r.label.slice(0, 80) })); }

  clearInputs() {
    this.files = [];
    this.refs = [];
    this.renderChips();
  }

  // --------------------------------------------------------- / 和 @ 候选 ----
  /** 是不是软件自己的 / 命令（不是技能）：命令就地执行、不带当前页面。 */
  isCommand(text) {
    const head = text.trim().split(/\s/)[0].toLowerCase();
    const names = new Set(["/plan", "/计划", "/model", "/模型", "/think", "/思考", "/permission", "/perm", "/权限", "/undo", "/撤销", "/help", "/帮助", "/?"]);
    return names.has(head);
  }

  insertAt() {
    const input = this.chat.input;
    const at = input.selectionStart ?? input.value.length;
    const before = input.value.slice(0, at);
    const pad = before && !/\s$/.test(before) ? " " : "";
    input.setRangeText(`${pad}@`, at, input.selectionEnd ?? at, "end");
    input.focus();
    this.onInput();
  }

  onInput() {
    const input = this.chat.input;
    const value = input.value;
    if (/^\/\S*$/.test(value)) { this.showSlash(value.slice(1).toLowerCase()); return; }
    const caret = input.selectionStart ?? value.length;
    const m = /(^|\s)@([^\s@]{0,20})$/.exec(value.slice(0, caret));
    if (m) { this.showAt(m[2], caret - m[2].length - 1); return; }
    this.closePop();
  }

  async showSlash(q) {
    const seq = ++this.popSeq;
    if (!this.commands) {
      try { this.commands = (await agentApi.commands()).commands; } catch (e) { this.commands = []; }
      setTimeout(() => { this.commands = null; }, 60_000);       // 技能开关变了，过一分钟再取
    }
    if (seq !== this.popSeq) return;
    const items = (this.commands || []).filter((c) => !q || c.name.slice(1).toLowerCase().includes(q))
      .map((c) => ({ label: c.name, sub: c.text, args: c.args, pick: () => this.pickSlash(c) }));
    this.openPop("slash", items, "没有这个命令。打 /help 看全部");
  }

  pickSlash(c) {
    const input = this.chat.input;
    input.value = `${c.name} `;
    input.setSelectionRange(input.value.length, input.value.length);
    this.chat.fitInput();
    this.closePop();
    input.focus();
  }

  showAt(q, start) {
    const seq = ++this.popSeq;
    clearTimeout(this.atTimer);
    if (this.refs.length >= MAX_REFS) { this.openPop("at", [], `一条消息最多引用 ${MAX_REFS} 样`); return; }
    this.atTimer = setTimeout(async () => {
      const [stocks, records] = await Promise.all([
        q ? api.search(q).then((r) => r.results || []).catch(() => []) : Promise.resolve([]),
        agentApi.refs(q).then((r) => r.items || []).catch(() => []),
      ]);
      if (seq !== this.popSeq) return;
      const items = [
        ...stocks.slice(0, 6).map((s) => ({ group: "股票", label: s.name, sub: s.symbol, ref: { kind: "stock", id: s.symbol, label: s.name } })),
        ...records.slice(0, 6).map((r) => ({ group: "记录", label: r.label, sub: r.sub, ref: { kind: r.kind, id: r.id, label: r.label, sub: r.sub } })),
      ].map((it) => ({ ...it, pick: () => this.pickAt(it.ref, start) }));
      this.openPop("at", items, q ? "没找到。股票打代码或名字，记录打标题里的字" : "打代码、名字或记录标题里的字");
    }, q ? 200 : 0);
  }

  pickAt(ref, start) {
    const input = this.chat.input;
    const caret = input.selectionStart ?? input.value.length;
    input.setRangeText("", start, caret, "end");
    if (!this.refs.some((r) => r.kind === ref.kind && r.id === ref.id)) this.refs.push(ref);
    this.renderChips();
    this.closePop();
    this.chat.fitInput();
    input.focus();
  }

  openPop(type, items, empty) {
    this.pop = { type, items, active: 0 };
    const list = items.length ? items.map((it, i) => {
      const row = h("div", { class: "cmp-opt", role: "option", id: `cmp-opt-${i}`, "aria-selected": String(i === 0),
        onPointerdown: (e) => { e.preventDefault(); it.pick(); } },
      h("span", { class: "cmp-opt-label" }, it.label, it.args ? h("span", { class: "cmp-opt-args" }, ` ${it.args}`) : null),
      it.sub ? h("span", { class: "cmp-opt-sub" }, it.sub) : null);
      return [it.group && (i === 0 || items[i - 1].group !== it.group) ? h("div", { class: "cmp-group", role: "presentation" }, it.group) : null, row];
    }).flat() : [h("div", { class: "cmp-empty" }, empty)];
    fill(this.popEl, ...list);
    this.popEl.hidden = false;
    this.chat.input.setAttribute("aria-expanded", "true");
    this.chat.input.setAttribute("aria-controls", "cmp-pop");
    this.syncActive();
  }

  syncActive() {
    if (!this.pop) return;
    const rows = [...this.popEl.querySelectorAll(".cmp-opt")];
    rows.forEach((r, i) => r.setAttribute("aria-selected", String(i === this.pop.active)));
    const cur = rows[this.pop.active];
    if (cur) { cur.scrollIntoView({ block: "nearest" }); this.chat.input.setAttribute("aria-activedescendant", cur.id); }
  }

  closePop() {
    this.popSeq += 1;
    clearTimeout(this.atTimer);
    if (!this.pop && this.popEl.hidden) return;
    this.pop = null;
    this.popEl.hidden = true;
    this.chat.input.setAttribute("aria-expanded", "false");
    this.chat.input.removeAttribute("aria-activedescendant");
  }

  /** 输入框的按键：候选开着时，上下键选、回车 / Tab 选中、Esc 收起。返回 true 表示这一下已经处理了。 */
  onKey(e) {
    if (!this.pop) return false;
    const n = this.pop.items.length;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); this.closePop(); return true; }   // 只收起候选，别让 main.js 连抽屉一起关
    if (!n) return false;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      this.pop.active = (this.pop.active + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
      this.syncActive();
      return true;
    }
    if ((e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) || e.key === "Tab") {
      e.preventDefault();
      this.pop.items[this.pop.active].pick();
      return true;
    }
    return false;
  }
}

// ------------------------------------------------- 外部 AI 等你批准的请求 ----
/** 外部 AI（MCP）要调会改东西的工具时，后端记一张卡片等你点（10 分钟没人点算过期，只能批准或拒绝这一次）。
 *  它不在哪段对话里，所以放在对话上方一条，一次给一个；页面在前台时每 5 秒查一次（MCP 那边一直在等，查得太慢它就超时）。 */
export class ExternalAsks {
  constructor(chat) {
    this.chat = chat;
    this.el = h("div", { class: "ext-asks", hidden: true, role: "region", "aria-label": "外部 AI 的请求" });
    this.key = "";
    this.risks = null;
    this.poll = this.poll.bind(this);
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") this.poll(); });
    this.poll();
  }

  async poll() {
    clearTimeout(this.timer);
    if (document.visibilityState === "visible") {
      try {
        const res = await agentApi.approvals("external");
        if (!this.risks && res.waiting.length) this.risks = (await agentApi.meta()).risks;
        this.render(res.waiting);
      } catch (e) { /* 查不到就等下一次 */ }
    }
    this.timer = setTimeout(this.poll, 5000);
  }

  render(list) {
    const key = list.map((a) => a.id).join(",");
    if (key === this.key) return;
    this.key = key;
    this.el.hidden = !list.length;
    if (!list.length) { fill(this.el); return; }
    const a = list[0];
    const risks = (a.risks || []).map((r) => (this.risks && this.risks[r]) || r).join("、");
    const args = JSON.stringify(a.args || {});
    const buttons = [];
    const decide = async (decision, btn) => {
      const keys = byKeys(btn);
      buttons.forEach((b) => { b.disabled = true; });
      try {
        await agentApi.decide(a.id, decision);
        toast(decision === "deny" ? "拒绝了，外部 AI 那边会收到「没有批准」" : "批准了这一次");
      } catch (e) { toast(e.message); }
      this.key = "";
      await this.poll();
      // 用键盘点的：还有下一个就停在它的第一个按钮上，没有了就回输入框
      if (keys) (this.el.hidden ? this.chat.input : this.el.querySelector(".ap-actions button:not(:disabled)") || this.chat.input).focus({ preventScroll: true });
    };
    const add = (label, decision, cls) => {
      const b = h("button", { class: `btn btn-small ${cls}`, type: "button", onClick: () => decide(decision, b) }, label);
      buttons.push(b);
      return b;
    };
    fill(this.el, h("div", { class: "msg-approval ext-ask", dataset: { state: "waiting" } },
      h("div", { class: "ap-head" }, icon("plug"), h("span", { class: "ap-title" }, `外部 AI 要你批准：${a.title || a.tool}`),
        list.length > 1 ? h("span", { class: "ext-more" }, `还有 ${list.length - 1} 个`) : null),
      h("p", { class: "ap-risk" }, `这一步会：${risks || "改动本机数据"}`),
      a.code ? h("pre", { class: "ap-code", tabindex: "0", "aria-label": "要运行的代码" }, h("code", {}, a.code))
        : args !== "{}" ? h("pre", { class: "ap-args", tabindex: "0", "aria-label": "参数" }, args.length > 600 ? `${args.slice(0, 600)}…` : args) : null,
      h("div", { class: "ap-foot" }, h("div", { class: "ap-actions" }, add("批准这一次", "allow", "btn-primary"), add("拒绝", "deny", "btn-quiet")),
        h("p", { class: "ap-time" }, `${fmtAgo(a.created_at)}发来的，10 分钟内没点就不做`))));
  }
}

/** 图片缩到长边 MAX_SIDE（PNG 仍是 PNG，其余转 JPEG 0.9）。读不了的、本来就不大的、GIF 原样返回。 */
async function shrinkImage(file) {
  if (!/^image\/(png|jpeg|webp)$/.test(file.type) || typeof createImageBitmap !== "function") return file;
  let bmp;
  try { bmp = await createImageBitmap(file); } catch (e) { return file; }
  const side = Math.max(bmp.width, bmp.height);
  if (side <= MAX_SIDE) { if (bmp.close) bmp.close(); return file; }
  const k = MAX_SIDE / side;
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bmp.width * k);
  canvas.height = Math.round(bmp.height * k);
  canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
  if (bmp.close) bmp.close();
  const type = file.type === "image/png" ? "image/png" : "image/jpeg";
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, type, 0.9));
  return blob || file;
}
