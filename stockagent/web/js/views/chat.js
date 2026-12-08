// 助手对话。一轮对话在服务器后台运行：这里先读已保存的消息，再订阅实时事件；
// 断线或换设备打开时，按序号续上即可。
// 宽屏时它在右侧的助手面板里（main.js），窄屏时是单独一页。
//
// 当前页面的上下文（registry.js 里说的 context()）：输入框上方一个小签显示它（可以点 × 去掉），
// 发消息时作为最后一行带上：「（当前页面：<text>）」。后端的消息接口只有一段文字，放在末尾是因为
// 对话的标题取第一条消息的前 24 个字。显示历史消息时把这一行拆出来，变回气泡上方的小签。

import { api, subscribe } from "../api.js";
import { renderCard } from "../cards.js";
import { renderMarkdown } from "../md.js";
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
    this.input = h("textarea", { rows: "1", "aria-label": "输入消息",
      placeholder: asks.length ? `问行情新闻，或${asks.join("、")}、回测` : "问行情、新闻，或让它回测策略",
      enterkeyhint: "send", onInput: () => this.fitInput(), onKeydown: (e) => {
        // 输入法还在组字时按回车是确认输入，不是发送（Safari 这时 isComposing 是 false，要看 keyCode 229）
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); this.submit(); }
      } });
    this.sendBtn = h("button", { class: "send", type: "button", "aria-label": "发送", dataset: { mode: "send" },
      onClick: () => this.submit() }, icon("send", { width: "2" }));
    this.ctxText = h("span", {});
    this.ctxChip = h("div", { class: "ctx-chip", hidden: true },
      icon("link"), this.ctxText,
      h("button", { type: "button", "aria-label": "这条消息不带上当前页面", title: "不带上当前页面",
        onClick: () => { this.ctxDropped = this.ctx && this.ctx.label; this.syncContext(); this.input.focus(); } }, icon("close", { width: "2" })));
    this.el = h("section", { class: "chat" },
      h("header", { class: "chat-head" },
        h("button", { class: "icon-btn", type: "button", "aria-label": "历史对话", title: "历史对话", onClick: () => this.openList() }, icon("list")),
        this.title,
        h("button", { class: "icon-btn", type: "button", "aria-label": "新对话", title: "新对话", onClick: () => this.newConversation() }, icon("plus")),
        h("button", { class: "icon-btn chat-close", type: "button", "aria-label": "收起助手", title: "收起助手",
          onClick: () => this.app.closeAssist() }, icon("close"))),
      this.scroll,
      h("footer", { class: "composer" },
        h("div", { class: "composer-box" }, this.ctxChip, this.input, this.sendBtn),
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
    this.lastAsk = null;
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
    if (msg.kind === "text" && msg.role === "assistant") this.clearPartial();
    this.syncWaiting();
    this.toBottom();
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
    if (msg.role === "user") {
      this.lastAsk = c.text;
      const { question, context } = splitContext(c.text);
      return h("article", { class: "msg msg-user" },
        context ? h("div", { class: "msg-ctx", title: `带上的页面：${context}` }, icon("link"), h("span", {}, ctxLabel(context))) : null,
        h("div", { class: "bubble" }, question));
    }
    if (msg.kind === "text") return h("article", { class: "msg msg-ai" }, renderMarkdown(c.text));
    if (msg.kind === "tool") {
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
    this.running = on;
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

  // ---------------------------------------------------------------- 操作 ----
  async submit(preset) {
    if (this.running && !preset) {
      try { await api.stop(this.convId); } catch (e) { toast(e.message); }
      return;
    }
    const text = (preset ?? this.input.value).trim();
    if (!text || this.running) return;
    const agent = this.app.status.agent;
    if (!agent || !agent.ready) { toast("还没有接入 AI 模型，请先到设置里填写你的 API"); return; }
    // 带上当前页面（「再问一次」原样重发的那句已经带着，不再加）。发之前再取一次：价格这类会变的取发的那一刻的
    this.setContext(this.app.pageContext());
    const ctx = splitContext(text).context ? null : this.activeContext();
    const body = ctx ? `${text}\n\n${CTX_MARK}${ctx.text}）` : text;
    try {
      if (!this.convId) {
        const conv = await api.createConversation();
        this.convId = conv.id;
        this.items.clear();
        fill(this.inner, );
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
