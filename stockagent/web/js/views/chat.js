// 助手对话。一轮对话在服务器后台运行：这里先读已保存的消息，再订阅实时事件；
// 断线或换设备打开时，按序号续上即可。
// 宽屏时它在右侧的助手面板里（main.js），窄屏时是单独一页。
//
// 后端有助手模块（app.has("agent")，iPhone 版的后端没有）时多出这些，都在 ../agent/chat-parts.js：批准卡片、计划卡片、
// Bot 醒来的那一行、每一轮的改动和撤销、从这里改 / 分叉、附件、@ 引用、/ 命令、这段对话的权限档和计划模式，
// 以及外部 AI（MCP）等你批准的请求（对话上方一条）。发消息走 /api/agent/conversations/{id}/send；没有助手模块时照旧。
//
// 当前页面的上下文（registry.js 里说的 context()）：输入框上方一个小签显示它（可以点 × 去掉），
// 发消息时作为最后一行带上：「（当前页面：<text>）」。后端的消息接口只有一段文字，放在末尾是因为
// 对话的标题取第一条消息的前 24 个字。显示历史消息时把这一行拆出来，变回气泡上方的小签。

import { api, subscribe } from "../api.js";
import { renderCard } from "../cards.js";
import { renderMarkdown } from "../md.js";
import { agentApi } from "../agent/api.js";
import { AgentKit, approvalCard, ExternalAsks, planCard, sentExtras, turnBar, wakeLine } from "../agent/chat-parts.js";
import { brandMark, fmtAgo, fill, h, icon, loading, openSheet, toast } from "../ui.js";

const CTX_MARK = "（当前页面：";
const CTX_RE = /\n\n（当前页面：([^\n]{1,600})）$/;

/** 把发出去的一段话拆成问题和上下文。 */
export function splitContext(text) {
  const m = CTX_RE.exec(text || "");
  return m ? { question: text.slice(0, m.index), context: m[1] } : { question: text || "", context: null };
}
/** 上下文的小签只显示第一段（「；」之前），完整的一段在鼠标提示里。 */
const ctxLabel = (text) => text.split("；")[0];

const SUGGESTIONS = [
  "回测一下贵州茅台近三年的 5/20 日双均线策略",
  "腾讯控股最近有什么值得注意的新闻？",
  "对比英伟达的买入持有、MACD 和唐奇安通道突破",
  "我的自选股今天表现怎么样",
];

// 启动时发现并忽略了从别的工具继承来的模型凭据环境变量：告诉用户一声，免得以为"已经登录过了"
function ignoredEnvNote(agent) {
  const names = agent.ignored_env || [];
  if (!names.length) return null;
  return h("p", { class: "hint", style: { marginTop: "8px" } },
    `环境里有别的工具的模型凭据设置（${names.join("、")}），本应用没有使用它们。`);
}

export class ChatView {
  constructor(app) {
    this.app = app;
    this.convId = null;
    this.items = new Map();          // 消息 id -> 节点
    this.msgs = new Map();           // 消息 id -> 消息（重画每一轮下面那一条时用）
    this.asked = new Map();          // 工具调用的编号 -> 那一步批准卡片的状态（有卡片的那一步，没批准时不画工具行）
    this.running = false;
    this.partialText = "";
    this.partialEl = null;
    this.waitEl = null;              // "正在思考"的占位：这一轮在进行、但眼下既没有文字在输出也没有工具在跑
    this.unsub = null;
    this.seq = 0;
    this.pinned = true;
    this.loaded = false;
    this.ctx = null;                 // 当前页面的上下文 { label, text }
    this.ctxDropped = null;          // 点了 × 去掉的那一段（按小签上的字认，价格刷新不算换了）：换了内容、换了页才再出现

    this.title = h("h1", {}, "助手");
    this.inner = h("div", { class: "chat-inner" });
    let height = 0;                 // 对话区上次的高度
    this.scroll = h("div", { class: "chat-scroll", onScroll: () => {
      const s = this.scroll;
      // 对话区变了高度时浏览器也会发一次 scroll（比下面的 ResizeObserver 早），那不是人在滚，不算离开底部
      if (s.clientHeight !== height) { height = s.clientHeight; return; }
      this.pinned = s.scrollHeight - s.scrollTop - s.clientHeight < 80;
    } }, this.inner);
    // 对话区变矮变高（手机上弹出、收起键盘，转屏，输入框变高）：原来停在最新一条的，还停在最新一条
    new ResizeObserver(() => { height = this.scroll.clientHeight; this.toBottom(); }).observe(this.scroll);
    // 提示要在一行里放下：360 宽的安卓上输入框里大约 16 个字（16px）
    const asks = [app.has("screen") ? "选股" : null, app.has("signals") ? "看信号" : null].filter(Boolean);
    this.placeholder = asks.length ? `问行情新闻，或${asks.join("、")}、回测` : "问行情、新闻，或让它回测策略";
    this.input = h("textarea", { rows: "1", "aria-label": "输入消息", placeholder: this.placeholder,
      enterkeyhint: "send", onInput: () => { this.fitInput(); if (this.kit) this.kit.onInput(); }, onKeydown: (e) => {
        if (this.kit && this.kit.onKey(e)) return;          // / 和 @ 的候选开着：上下键、回车、Esc 归候选
        // 输入法还在组字时按回车是确认输入，不是发送（Safari 这时 isComposing 是 false，要看 keyCode 229）
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); this.submit(); }
      },
      onPaste: (e) => { if (this.kit && this.kit.takePaste(e.clipboardData)) e.preventDefault(); },
      onBlur: () => { if (this.kit) this.kit.closePop(); } });
    this.sendBtn = h("button", { class: "send", type: "button", "aria-label": "发送", dataset: { mode: "send" },
      onClick: () => this.submit() }, icon("send", { width: "2" }));
    this.ctxText = h("span", {});
    this.ctxChip = h("div", { class: "ctx-chip", hidden: true },
      icon("link"), this.ctxText,
      h("button", { type: "button", "aria-label": "这条消息不带上当前页面", title: "不带上当前页面",
        onClick: () => { this.ctxDropped = this.ctx && this.ctx.label; this.syncContext(); this.input.focus(); } }, icon("close", { width: "2" })));
    this.kit = app.has("agent") ? new AgentKit(this) : null;
    this.asks = this.kit && app.has("tools") ? new ExternalAsks(this) : null;      // 外部 AI 等你批准的请求
    // 别的页面要打开某段对话（助手设置里的 Bot、运行记录、用量）：发 agent:open-conversation 事件（agent/forms.js），不经 main.js
    window.addEventListener("agent:open-conversation", (e) => {
      const id = e.detail && e.detail.id;
      if (!id) return;
      this.loaded = true;                      // 别让 ensureLoaded 再去打开最近的那段
      this.open(id);
      app.openAssist({ focus: false });
    });
    this.el = h("section", { class: "chat",
      onDragover: (e) => { if (this.kit && [...(e.dataTransfer?.types || [])].includes("Files")) { e.preventDefault(); this.el.dataset.drop = "true"; } },
      onDragleave: (e) => { if (!this.el.contains(e.relatedTarget)) delete this.el.dataset.drop; },
      onDrop: (e) => { delete this.el.dataset.drop; if (this.kit && this.kit.takeTransfer(e.dataTransfer)) e.preventDefault(); } },
      h("header", { class: "chat-head" },
        h("button", { class: "icon-btn", type: "button", "aria-label": "历史对话", title: "历史对话", onClick: () => this.openList() }, icon("list")),
        this.title,
        h("button", { class: "icon-btn", type: "button", "aria-label": "新对话", title: "新对话", onClick: () => this.newConversation() }, icon("plus")),
        h("button", { class: "icon-btn chat-close", type: "button", "aria-label": "收起助手", title: "收起助手",
          onClick: () => this.app.closeAssist() }, icon("close"))),
      this.asks ? this.asks.el : null,
      this.scroll,
      h("footer", { class: "composer" },
        this.kit ? this.kit.popEl : null,
        h("div", { class: "composer-box" }, this.ctxChip, this.kit ? this.kit.chips : null, this.input, this.sendBtn,
          this.kit ? this.kit.tools : null),
        h("p", { class: "composer-hint" }, "内容仅供研究参考，不构成投资建议")));
  }

  // -------------------------------------------------------------- 上下文 ----
  /** 当前页面的上下文变了（main.js 在换页、页面内容变了时调）。 */
  setContext(ctx) {
    const next = ctx && ctx.text ? { label: ctx.label || ctxLabel(ctx.text), text: String(ctx.text).replace(/\s*\n\s*/g, " ").slice(0, 600) } : null;
    if (this.ctxDropped && (!next || next.label !== this.ctxDropped)) this.ctxDropped = null;
    this.ctx = next;
    this.syncContext();
  }

  /** 这次发消息会带上的上下文（被 × 去掉的不算）。 */
  activeContext() {
    return this.ctx && this.ctx.label !== this.ctxDropped ? this.ctx : null;
  }

  syncContext() {
    const ctx = this.activeContext();
    this.ctxChip.hidden = !ctx;
    if (ctx) {
      this.ctxText.textContent = ctx.label;
      this.ctxChip.title = `发消息时带上：${ctx.text}`;
    }
  }

  focus() {
    this.input.focus({ preventScroll: true });
  }

  // ---------------------------------------------------------------- 加载 ----
  async ensureLoaded() {
    if (this.loaded) return;
    this.loaded = true;
    try {
      const { items } = await api.conversations();
      if (items.length) await this.open(items[0].id);
      else this.renderEmpty();
    } catch (e) {
      fill(this.inner, h("div", { class: "error-box" }, e.message));
    }
  }

  async open(id) {
    this.detach();
    this.convId = id;
    this.items.clear();
    this.msgs.clear();
    this.asked.clear();
    this.lastAsk = null;
    if (this.kit) { this.kit.reset(); this.kit.load(id); }
    fill(this.inner, loading("读取对话"));
    let view;
    try {
      view = await api.conversation(id);
    } catch (e) {
      if (this.convId !== id) return;          // 读的时候已经打开了别的对话：别拿这一个的出错提示盖掉那一个（A11）
      if (e.status === 404) { this.convId = null; this.renderEmpty(); return; }
      fill(this.inner, h("div", { class: "error-box" }, e.message));
      return;
    }
    if (this.convId !== id) return;
    this.title.textContent = view.conversation.title;
    fill(this.inner, );
    if (!view.messages.length) this.renderEmpty();
    for (const m of view.messages) this.upsert(m);
    this.setRunning(view.turn.active);
    if (view.turn.active) {
      if (view.turn.partial) this.addDelta(view.turn.partial);
      this.attach(view.turn.seq);
    }
    this.pinned = true;
    this.toBottom();
  }

  renderEmpty() {
    const agent = this.app.status.agent || { ready: false, missing: [] };
    const blocks = [brandMark(), h("h2", {}, "想研究哪只股票？"),
      h("p", {}, "可以问行情和新闻，也可以直接描述一个交易策略，让它用历史数据回测。")];
    if (agent.mode === "demo") {
      blocks.push(h("div", { class: "notice-box", style: { marginBottom: "14px" } },
        "当前是演示模式：没有连接大模型，回复由固定脚本生成，用来预览界面。"));
    }
    if (agent.ready) {
      blocks.push(h("div", { class: "suggest" }, ...SUGGESTIONS.map((s) =>
        h("button", { type: "button", onClick: () => this.submit(s) }, s))));
    } else {
      blocks.push(h("div", { class: "panel setup" },
        h("h3", {}, "还没有接入 AI 模型"),
        h("p", {}, "助手对话默认是关闭的。在设置里填上你自己的 API（Claude、DeepSeek、通义千问、智谱等都可以），就可以开始提问。"),
        h("a", { class: "btn btn-primary btn-small", href: "#/settings/ai" }, "去设置里接入"),
        ignoredEnvNote(agent),
        h("p", { class: "hint", style: { marginTop: "10px" } }, "行情、回测、快讯三个页面不需要这一步，现在就能用。")));
    }
    fill(this.inner, h("div", { class: "chat-empty" }, ...blocks));
  }

  /** 在设置页接上或断开了 AI 接口：空白页上的提示要跟着换。 */
  onAgentChange() {
    if (this.inner.querySelector(".chat-empty")) this.renderEmpty();
    if (this.kit) this.kit.syncControls();
  }

  // ---------------------------------------------------------------- 渲染 ----
  /** live：这一轮刚到的消息（不是打开对话时读出来的历史），新出现的要浮上来。 */
  upsert(msg, live) {
    this.inner.querySelector(".chat-empty")?.remove();
    const node = this.build(msg);
    const old = this.items.get(msg.id);
    // 正在打字的那段换成定稿时不再动一次；工具从"运行中"变成"完成"时，只让新出现的结果卡片浮上来
    const settled = msg.kind === "text" && msg.role === "assistant" && this.partialEl;
    if (live && !settled) {
      if (!old) node.classList.add("msg-in");
      else if (!old.querySelector(".card")) node.querySelector(".card")?.classList.add("card-in");
    }
    const tail = this.partialEl || (this.waitEl && this.waitEl.isConnected ? this.waitEl : null);
    if (old) old.replaceWith(node);
    else if (tail && msg.role !== "user") this.inner.insertBefore(node, tail);
    else this.inner.append(node);
    this.items.set(msg.id, node);
    this.msgs.set(msg.id, msg);
    if (msg.kind === "approval" && msg.content && msg.content.tool_id) this.syncAsked(msg.content);
    if (msg.kind === "text" && msg.role === "assistant") this.clearPartial();
    this.syncWaiting();
    this.toBottom();
  }

  /**
   * 有批准卡片的那一步，同一件事不说两遍：等批准、拒绝、过期、停止时不画上面那行工具（卡片上已经写了；等批准时那行会转圈，
   * 可其实什么都没在跑；拒绝时那行是写给模型的第三人称，还是琥珀色的"留意"）。批准以后照旧画，工具的结果在那一行下面。
   */
  syncAsked(card) {
    if (this.asked.get(card.tool_id) === card.state) return;
    this.asked.set(card.tool_id, card.state);
    for (const m of this.msgs.values()) {
      if (m.kind === "tool" && m.content && m.content.tool_id === card.tool_id) { this.upsert(m, false); break; }
    }
  }

  /** 有的模型开口前要想上十几秒：这段时间给个提示，免得看起来像卡住了。 */
  syncWaiting() {
    const want = this.running && !this.partialEl && !this.inner.querySelector('.msg-tool[data-status="running"]');
    if (!want) {
      this.waitEl?.remove();
      this.waitEl = null;
      return;
    }
    if (!this.waitEl) {
      this.waitEl = h("div", { class: "msg msg-wait msg-in", role: "status" },
        h("span", { class: "dots", "aria-hidden": "true" }, h("i"), h("i"), h("i")), "模型正在思考");
    }
    if (this.inner.lastElementChild !== this.waitEl) this.inner.append(this.waitEl);
  }

  build(msg) {
    const c = msg.content || {};
    if (msg.role === "user" && c.wake) {                 // Bot 醒来时发的那条：一行说明，不是"你说的话"
      this.lastAsk = null;
      const line = wakeLine(msg);
      if (this.kit) line.append(turnBar(msg, this, "", { menu: false }));
      return line;
    }
    if (msg.role === "user") {
      this.lastAsk = c.text;
      const { question, context } = splitContext(c.text);
      const node = h("article", { class: "msg msg-user" },
        context ? h("div", { class: "msg-ctx", title: `带上的页面：${context}` }, icon("link"), h("span", {}, ctxLabel(context))) : null,
        this.kit ? sentExtras(c) : null,
        h("div", { class: "bubble" }, question));
      if (this.kit && msg.kind === "text") node.append(turnBar(msg, this, question));
      return node;
    }
    if (msg.kind === "approval") return approvalCard(msg, this);
    if (msg.kind === "plan") return planCard(msg, this);
    if (msg.kind === "text") return h("article", { class: "msg msg-ai" }, renderMarkdown(c.text));
    if (msg.kind === "tool") {
      const asked = this.asked.get(c.tool_id);
      if (asked && asked !== "allowed") {                 // 见 syncAsked：留着节点（等批准时仍算"在跑"），批准了再露出来
        return h("article", { class: "msg msg-tool", hidden: true, dataset: { status: c.status } });
      }
      const mark = c.status === "running" ? h("span", { class: "spinner" }) : icon(c.status === "error" ? "alert" : "check");
      const line = h("div", { class: "tool-line" }, mark,
        h("span", {}, c.title || c.name, c.status === "error" && c.error ? `：${c.error}` : ""));
      const card = c.status === "ok" ? renderCard(c.card) : null;
      return h("article", { class: "msg msg-tool", dataset: { status: c.status } }, line, card);
    }
    return h("article", { class: `msg msg-note ${msg.kind === "error" ? "error" : ""}`, role: msg.kind === "error" ? "alert" : null }, c.text);
  }

  addDelta(text) {
    this.partialText += text;
    if (!this.partialEl) {
      this.partialEl = h("article", { class: "msg msg-ai msg-in" });
      this.inner.append(this.partialEl);
      this.syncWaiting();
    }
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {           // 一帧最多重排一次
      this.frame = 0;
      if (!this.partialEl) return;
      const md = renderMarkdown(this.partialText);
      (md.lastElementChild || md).classList.add("cursor");
      fill(this.partialEl, md);
      this.toBottom();
    });
  }

  clearPartial() {
    this.partialText = "";
    if (this.frame) { cancelAnimationFrame(this.frame); this.frame = 0; }
    this.partialEl?.remove();
    this.partialEl = null;
    this.syncWaiting();
  }

  toBottom() {
    if (this.pinned) this.scroll.scrollTop = this.scroll.scrollHeight;
  }

  fitInput() {
    this.input.style.height = "auto";
    this.input.style.height = Math.min(this.input.scrollHeight, 132) + "px";
  }

  setRunning(on) {
    const changed = this.running !== on;
    this.running = on;
    if (changed && this.kit) this.renderTurnBars();      // 一轮在跑时不给撤销、从这里改
    const mode = on ? "stop" : "send";
    if (this.sendBtn.dataset.mode !== mode) {             // 发送 ⇄ 停止：换图标时转一下（样式里输入框空着时发送键会淡下去）
      const glyph = icon(mode, { width: "2" });
      glyph.classList.add("swap");
      fill(this.sendBtn, glyph);
      this.sendBtn.dataset.mode = mode;
    }
    this.sendBtn.setAttribute("aria-label", on ? "停止" : "发送");
    this.syncWaiting();
    this.syncRetry();
  }

  /** 最近一轮（最后一句问题之后）出了错、现在又没在回答时，在这一轮的末尾给「再问一次」，把那句问题原样再发一次
   *  （iPhone 上切到后台被系统打断、网络抖了一下、服务商临时出错，都用得上）。主动点了停止的不给。 */
  syncRetry() {
    this.inner.querySelector(".retry-ask")?.remove();
    if (this.running || !this.lastAsk) return;
    let failed = false;
    for (let el = this.inner.lastElementChild; el && !el.matches(".msg-user"); el = el.previousElementSibling) {
      if (el.matches(".msg-note.error")) failed = true;
    }
    if (!failed) return;
    const ask = this.lastAsk;
    this.inner.append(h("div", { class: "retry-ask" },
      h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => this.submit(ask) }, "再问一次")));
  }

  // ------------------------------------------------------------ 实时事件 ----
  attach(after) {
    this.detach();
    this.seq = after;
    const id = this.convId;
    this.unsub = subscribe(id, after, (ev) => this.onEvent(id, ev), () => this.onDrop(id));
  }

  detach() {
    if (this.unsub) this.unsub();
    this.unsub = null;
    clearTimeout(this.retry);
    this.clearPartial();
  }

  onEvent(id, ev) {
    if (id !== this.convId) return;
    if (typeof ev.seq === "number") this.seq = Math.max(this.seq, ev.seq);
    if (ev.type === "message") this.upsert(ev.message, true);
    else if (ev.type === "delta") this.addDelta(ev.text);
    else if (ev.type === "done") {
      this.clearPartial();
      this.setRunning(false);
      this.unsub = null;
      if (this.kit) this.kit.load(id);                  // 这一轮改了什么、计划模式变了没有
      const u = ev.usage;
      if (u && (u.input_tokens || u.output_tokens)) {
        this.inner.append(h("div", { class: "usage msg-in" }, `本轮用量：输入 ${u.input_tokens.toLocaleString()}、输出 ${u.output_tokens.toLocaleString()} tokens`));
        this.syncRetry();                     // 「再问一次」放在这一轮的最后
        this.toBottom();
      }
    }
  }

  onDrop(id) {
    if (id !== this.convId) return;
    // 连接断了（手机切后台、网络抖动）：稍后重新读取对话并从最新位置续上
    this.retry = setTimeout(() => { if (id === this.convId) this.open(id); }, 1200);
  }

  // ------------------------------------------------- 助手模块（chat-parts） ----
  /** 每条用户消息下面的那一条（改了几处、撤销、⋯）：各轮的改动、在不在跑变了时重画。 */
  renderTurnBars() {
    if (!this.kit) return;
    for (const [id, node] of this.items) {
      const msg = this.msgs.get(id);
      if (!msg || msg.role !== "user" || msg.kind !== "text" || node.classList.contains("editing")) continue;
      const wake = Boolean(msg.content && msg.content.wake);
      const bar = turnBar(msg, this, wake ? "" : splitContext(msg.content.text).question, { menu: !wake });
      const old = node.querySelector(":scope > .turn-bar");
      if (old) old.replaceWith(bar);
      else node.append(bar);
    }
  }

  /** 一条用户消息带着的当前页面（从这里改时照样带上）。 */
  contextOf(msg) {
    return splitContext((msg.content || {}).text).context;
  }

  /** 从这里改：那条消息和它后面的都从页面上去掉（后端已经删了）。 */
  dropFrom(id) {
    const node = this.items.get(id);
    if (!node) return;
    for (let el = node; el;) { const next = el.nextElementSibling; el.remove(); el = next; }
    for (const mid of [...this.items.keys()]) if (mid >= id) { this.items.delete(mid); this.msgs.delete(mid); }
  }

  /** 开始了新的一轮（发消息、从这里改、照计划做）：显示那条消息，订阅这一轮的事件。 */
  afterSend(sent) {
    this.pinned = true;
    this.setRunning(true);
    this.upsert(sent.message, true);
    this.attach(sent.seq);
  }

  /** / 命令就地执行完：设置跟上；/help 列出来，别的说一句。 */
  onCommand(res) {
    if (res.settings) this.kit.applySettings(res.settings);
    if (res.command === "undo") this.kit.load(this.convId);
    if (res.command !== "help") { toast(res.message); return; }
    openSheet("可用的命令", h("div", { class: "ag-rows" }, ...(res.commands || []).map((c) => h("div", { class: "ag-row" },
      h("div", { class: "ag-row-main" }, h("b", { class: "num" }, c.name, c.args ? h("span", { class: "ag-dim" }, ` ${c.args}`) : null),
        h("small", {}, c.text)),
      h("button", { class: "btn btn-small", type: "button", onClick: (e) => { e.currentTarget.closest(".overlay")?.querySelector(".sheet-head .icon-btn")?.click(); this.ask(`${c.name} `); } }, "填进输入框")))));
  }

  // ---------------------------------------------------------------- 操作 ----
  async submit(preset) {
    if (this.running && !preset) {
      try { await api.stop(this.convId); } catch (e) { toast(e.message); }
      return;
    }
    const text = (preset ?? this.input.value).trim();
    const kit = preset === undefined ? this.kit : null;   // 「再问一次」、建议的问题不带附件和引用
    if ((!text && !(kit && kit.hasInputs())) || this.running || this.sending) return;
    const agent = this.app.status.agent;
    if (!agent || !agent.ready) { toast("还没有接入 AI 模型，请先到设置里填写你的 API"); return; }
    if (kit && !kit.ready()) return;
    // 软件自己的 / 命令就地执行，不带当前页面（带了就认不出是命令）
    const command = Boolean(kit) && !kit.hasInputs() && kit.isCommand(text);
    // 带上当前页面（「再问一次」原样重发的那句已经带着，不再加）。发之前再取一次：价格这类会变的取发的那一刻的
    this.setContext(this.app.pageContext());
    const ctx = command || !text || splitContext(text).context ? null : this.activeContext();
    const body = ctx ? `${text}\n\n${CTX_MARK}${ctx.text}）` : text;
    this.sending = true;
    try {
      if (!this.convId) {
        const conv = await api.createConversation();
        this.convId = conv.id;
        this.items.clear();
        this.msgs.clear();
        this.asked.clear();
        fill(this.inner, );
        if (this.kit) await this.kit.flushPending(conv.id);
      }
      if (this.kit) {
        const ids = kit ? await kit.upload(this.convId) : [];
        const res = await agentApi.send(this.convId, body, ids, kit ? kit.refsForSend() : []);
        if (!preset || this.input.value.trim() === text) { this.input.value = ""; this.fitInput(); }
        if (res.command) { this.onCommand(res); return; }
        if (kit) kit.clearInputs();
        if (this.title.textContent === "助手" || this.title.textContent === "新对话") this.title.textContent = (splitContext(text).question || "附件").slice(0, 24);
        this.afterSend(res.sent);
        return;
      }
      this.setRunning(true);
      const res = await api.sendMessage(this.convId, body);
      if (!preset || this.input.value.trim() === text) { this.input.value = ""; this.fitInput(); }
      this.pinned = true;
      this.upsert(res.message, true);
      if (this.title.textContent === "助手" || this.title.textContent === "新对话") this.title.textContent = splitContext(text).question.slice(0, 24);
      this.attach(res.seq);
    } catch (e) {
      this.setRunning(false);
      toast(e.message);
    } finally {
      this.sending = false;
    }
  }

  /** 从其他页面带一句话过来（先放进输入框，由用户确认发送）。 */
  ask(text) {
    this.input.value = text;
    this.fitInput();
    this.input.focus({ preventScroll: true });
  }

  async newConversation() {
    if (this.running) { toast("上一条消息还在处理中"); return; }
    this.detach();
    this.convId = null;
    this.items.clear();
    this.msgs.clear();
    this.asked.clear();
    if (this.kit) this.kit.reset();
    this.title.textContent = "新对话";
    this.renderEmpty();
    this.input.focus();
  }

  async openList() {
    if (this.listOpening) return;
    this.listOpening = true;
    const got = api.conversations().catch((e) => ({ error: e }));
    // 列表先等一会儿：本机几十毫秒就回来，回来了再开，浮层按最终的高度滑上来。先开着转圈的话，列表在半路读到时
    // 浮层一帧长高，上沿往上跳（25 个对话时 144 → 692px，跳 270~550px，无界面 Edge 里量的）。150 毫秒还没回来就先开着转圈
    const early = await Promise.race([got, new Promise((r) => setTimeout(r, 150))]);
    this.listOpening = false;
    const body = h("div", { class: "conv-list" }, early ? null : loading());
    const close = openSheet("历史对话", body);
    try {
      const res = early || await got;
      if (res.error) throw res.error;
      const { items } = res;
      if (!items.length) { fill(body, h("div", { class: "empty" }, "还没有对话")); return; }
      fill(body, ...items.map((c) => {
        const row = h("div", { class: "conv-row" },
          h("button", { class: "conv", type: "button", "aria-current": String(c.id === this.convId), onClick: () => { close(); this.open(c.id); } },
            h("span", { class: "t" }, c.title), h("span", { class: "w" }, fmtAgo(c.updated_at))),
          h("button", { class: "icon-btn", type: "button", "aria-label": `删除对话：${c.title}`, onClick: async () => {
            if (!window.confirm(`删除「${c.title}」？删除后无法恢复。`)) return;
            try {
              await api.deleteConversation(c.id);
              row.remove();
              if (c.id === this.convId) this.newConversation();
            } catch (e) { toast(e.message); }
          } }, icon("trash")));
        return row;
      }));
    } catch (e) {
      fill(body, h("div", { class: "error-box" }, e.message));
    }
  }
}
