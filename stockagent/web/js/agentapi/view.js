// 工具和调用记录（终端版方案 5.8 给人看的那一页）：调用记录、工具目录、外部 AI 接入（MCP）。
// 后端是 server/agent_api：GET /api/tools（工具目录、标签的说明、MCP 的接法）、GET /api/calls（调用记录，留 30 天）、
// GET /api/calls/summary（30 天的计数）。前后端都归后端会话（terminal-server），记录在 docs/terminal-server-notes.md「工具和调用记录页」。
// 登记在 js/registry.js（id "tools"，要后端有 "tools" 这个功能；iPhone 版的后端没有）。约定见 docs/terminal-ui-notes.md 第 1 节。
//
// 地址：#/tools[/calls[/<工具名>]]、#/tools/catalog[/<工具名>]、#/tools/mcp。页内的位置写进地址，能直接链接、刷新后还在。
// 先放调用记录（这一页打开多半是想看助手、外部 AI 刚才做了什么），工具目录是查的，接入是一次性的设置，放最后。
// 三栏共用：工具目录和 30 天的计数，进这一页时取一次，点「刷新」再取；面板头的状态句是这 30 天的计数。

import { edgeFade, enter, errorBox, fill, fmtAgo, h, pageHead, tabRow } from "../ui.js";
import { tc } from "./api.js";
import { CallsPart } from "./calls.js";
import { CatalogPart } from "./catalog.js";
import { parseAt } from "./common.js";
import { ConnectPart } from "./connect.js";

const TABS = [["calls", "调用记录"], ["catalog", "工具目录"], ["mcp", "外部 AI 接入"]];
const PARTS = { calls: CallsPart, catalog: CatalogPart, mcp: ConnectPart };

export default class ToolsView {
  constructor(app) {
    this.app = app;
    this.cat = null;                 // GET /api/tools
    this.summary = null;             // GET /api/calls/summary（取不到时是 null，页面照常）
    this.byName = new Map();
    this.stats = new Map();
    this.parts = {};
    this.tab = null;
    this.seq = 0;
    this.tabs = tabRow(TABS, "calls", (v) => this.app.go(`#/tools/${v}`), "工具和调用记录里的几栏");
    edgeFade(this.tabs.el);
    this.refreshBtn = h("button", { class: "btn btn-small", type: "button", onClick: () => this.refresh() }, "刷新");
    this.head = pageHead({ title: "工具和调用记录", tools: [this.refreshBtn], tabs: this.tabs.el });
    this.body = h("div", { class: "tc-body" });
    this.el = h("section", { class: "view view-tools" }, this.head.bar, this.head.intro, this.body);
    // 焦点从某一栏里掉出去（没有落到这一栏里别的地方）的时间，换栏时用（见 show）
    this.focusLeftAt = 0;
    this.body.addEventListener("focusout", (e) => {
      if (!e.relatedTarget || !this.body.contains(e.relatedTarget)) this.focusLeftAt = performance.now();
    });
  }

  ctx(id) {
    return {
      app: this.app,
      view: this,
      cat: () => this.cat,
      byName: () => this.byName,
      stats: () => this.stats,
      go: (path) => this.app.go(`#/tools/${path}`),
      changed: () => { if (this.tab === id) this.app.contextChanged(); },
    };
  }

  part(id) {
    if (!this.parts[id]) this.parts[id] = new PARTS[id](this.ctx(id));
    return this.parts[id];
  }

  async loadShared() {
    const [cat, summary] = await Promise.all([tc.tools(), tc.summary().catch(() => null)]);
    this.cat = cat;
    this.summary = summary;
    this.byName = new Map((cat.tools || []).map((t) => [t.name, t]));
    this.stats = new Map(((summary && summary.tools) || []).map((t) => [t.tool, t]));
  }

  async show(arg, fresh) {
    const [first = "", ...rest] = (arg || "").split("/");
    const tab = PARTS[first] ? first : "calls";
    const sub = rest.join("/") || null;
    const seq = (this.seq += 1);
    this.tabs.set(tab);
    let stale = "";
    if (!this.cat || fresh) {
      if (!this.cat) fill(this.body, h("div", { class: "tc-loading" }, h("span", { class: "spinner" }), "正在读工具目录……"));
      try {
        await this.loadShared();
      } catch (e) {
        if (seq !== this.seq) return;
        if (!this.cat) {
          this.head.setStatus("");
          fill(this.body, errorBox(`工具目录没取到：${e.message}`, () => this.show(arg, true)));
          return;
        }
        stale = e.message;               // 已经有一份了：接着用旧的，状态句里说一声
      }
      if (seq !== this.seq) return;
    }
    const part = this.part(tab);
    const switched = this.tab !== tab || part.el.parentNode !== this.body;
    if (switched) {
      if (this.tab && this.parts[this.tab] && this.parts[this.tab] !== part && this.parts[this.tab].hide) this.parts[this.tab].hide();
      // 在一栏里点链接、按钮换到另一栏（「看调用记录」「看是哪些」）：焦点在被换下去的那一栏里，换完会掉到 body 上，
      // 下一次 Tab 得从页头重新走。交给现在这一栏的标签，键盘接着往下走就进到这一栏的内容。
      // 宽屏的工作区里换地址时会先把面板重新挂一遍（workspace/dock.js 的 render），焦点在走到这里之前就掉了，所以也认"刚刚从这一栏掉出去、现在在 body 上"
      const lost = !document.activeElement || document.activeElement === document.body;
      const focusWasHere = this.body.contains(document.activeElement) || (lost && performance.now() - this.focusLeftAt < 1500);
      fill(this.body, part.el);
      if (this.tab) enter(part.el);
      if (focusWasHere && !this.el.contains(document.activeElement)) {
        const current = this.tabs.el.querySelector('[aria-selected="true"]');
        if (current) current.focus({ preventScroll: true });
      }
    }
    this.tab = tab;
    if (stale) this.head.setStatus(`没取到最新的（${stale}），下面是上一次取到的`);
    else this.paintStatus();
    part.show(sub, fresh || switched);
    this.app.contextChanged();
  }

  hide() {
    const part = this.tab && this.parts[this.tab];
    if (part && part.hide) part.hide();
  }

  /** 面板头的状态句：几个工具、这 30 天调了几次，出错、没执行的各几次，最近一次是什么时候。 */
  paintStatus() {
    const n = (this.cat.tools || []).length;
    const s = this.summary;
    if (!s) { this.head.setStatus(`${n} 个工具`); return; }
    const bad = [s.by_state && s.by_state.error ? `出错 ${s.by_state.error} 次` : "",
      s.by_state && s.by_state.not_run ? `没执行 ${s.by_state.not_run} 次` : ""].filter(Boolean).join("，");
    const last = s.last ? parseAt(s.last) : null;
    this.head.setStatus(`${n} 个工具 · ${s.total ? `30 天里调用 ${s.total} 次${bad ? `：${bad}` : ""}` : "30 天里没有调用"}`
      + `${last ? ` · 最近一次 ${fmtAgo(last.getTime() / 1000)}` : ""}`);
  }

  async refresh() {
    if (this.refreshBtn.disabled) return;
    this.refreshBtn.disabled = true;
    try {
      await this.loadShared();
      this.paintStatus();
      // 正在看的那一栏马上重画；别的几栏下次切过去时会按新的目录重画（切栏时 show 的 fresh 为真）
      const part = this.parts[this.tab];
      if (part && part.refresh) part.refresh();
    } catch (e) {
      this.head.setStatus(`刷新没成功：${e.message}`);
    } finally {
      this.refreshBtn.disabled = false;
    }
  }

  /** 去调用记录，带着谁调的、结果两样筛选（外部 AI 接入里「看全部」）。地址没变时（已经在那一栏）直接重取。 */
  goCalls({ origin = "", state = "", tool = "" } = {}) {
    this.part("calls").setFilter({ origin, state });
    const hash = `#/tools/${tool ? `calls/${encodeURIComponent(tool)}` : "calls"}`;
    if (location.hash === hash) this.show(hash.slice(8), false);
    else this.app.go(hash);
  }

  /** 去工具目录，带着「外部 AI 能不能调」的筛选（外部 AI 接入里「看是哪些」）。 */
  goCatalog({ access = "", effect = "" } = {}) {
    this.part("catalog").setFilter({ access, effect });
    const hash = "#/tools/catalog";
    if (location.hash === hash) this.show("catalog", false);
    else this.app.go(hash);
  }

  context() {
    const part = this.tab && this.parts[this.tab];
    return part && part.context ? part.context() : null;
  }
}
