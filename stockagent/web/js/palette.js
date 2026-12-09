// 命令面板（Ctrl / ⌘ + K，或点顶栏的搜索框）：上面一个输入框，下面分组列出能找的股票、能去的地方、能做的事。
// 样子照 TalyxTerminal 的搜索对话框（Apache-2.0）：宽 680、离顶 12%、玻璃；菜单行 32 高、圆角 6；底下一行按键说明。
//   股票  输入名称、代码或拼音首字母，查 /api/search（和行情页的搜索框同一个接口），回车打开行情详情
//   去哪儿 模块（registry.js）、设置、新功能、从这里开始、助手
//   操作  换主题、换涨跌颜色、打开 / 收起助手、新对话……；模块可以在 registry.js 的 actions 里加自己的
// 键盘：↑↓ 选，回车执行，Esc 关；输入法正在组字时的回车不执行。鼠标停在哪一项就选中哪一项。

import { api } from "./api.js";
import { debounce, fill, h, icon, leave } from "./ui.js";

const MAX_STOCKS = 8;
const CODE_LIKE = /^[A-Za-z0-9.]{2,12}$/;
/** 一项的身份：组 + 名字 + 代码（命令每次 render 都重新生成，不能按对象比）。 */
const itemKey = (it) => `${it.group}|${it.label}|${it.code || ""}`;

/** commands()：每次打开、每次输入时调用，返回 [{ group: "去哪儿" | "操作", label, hint, icon, keywords, run }]。
 *  openStock(result)：选了一只股票。 */
export class Palette {
  constructor({ commands, openStock }) {
    this.commands = commands;
    this.openStock = openStock;
    this.overlay = null;
    this.seq = 0;
  }

  get isOpen() { return Boolean(this.overlay); }

  toggle(text) { if (this.isOpen) this.close(); else this.open(text); }

  open(text = "") {
    if (this.overlay) { this.input.focus(); return; }
    this.opener = document.activeElement;
    this.stocks = [];
    this.active = 0;
    this.moved = false;
    this.input = h("input", { type: "text", role: "combobox", "aria-expanded": "true", "aria-controls": "palette-list",
      "aria-autocomplete": "list", "aria-label": "搜索股票、功能和操作", placeholder: "搜索股票、功能和操作",
      autocomplete: "off", autocorrect: "off", autocapitalize: "off", spellcheck: "false", enterkeyhint: "go",
      onInput: () => { this.active = 0; this.moved = false; this.render(); this.searchSoon(); },
      onKeydown: (e) => this.onKey(e) });
    this.input.value = text;
    this.list = h("div", { class: "palette-list", id: "palette-list", role: "listbox", "aria-label": "结果" });
    const box = h("div", { class: "palette", role: "dialog", "aria-modal": "true", "aria-label": "命令面板" },
      h("div", { class: "palette-search" }, icon("search"), this.input),
      this.list,
      h("div", { class: "palette-foot", "aria-hidden": "true" },
        h("span", {}, h("kbd", {}, "↑"), h("kbd", {}, "↓"), "选择"),
        h("span", {}, h("kbd", {}, "↵"), "打开"),
        h("span", {}, h("kbd", {}, "Esc"), "关闭")));
    this.overlay = h("div", { class: "overlay palette-overlay", onPointerdown: (e) => { if (e.target === this.overlay) this.close(); } }, box);
    document.body.append(this.overlay);
    this.render();
    this.input.focus();
    if (text) { this.input.select(); this.search(); }
  }

  /** run：关了以后要做的事（跳转、换主题）。焦点还给打开面板之前的元素，除非 run 把人带去了别处。 */
  close(run) {
    if (!this.overlay) return;
    const overlay = this.overlay;
    this.overlay = null;
    this.seq += 1;                          // 还在路上的搜索结果不要了
    leave(overlay, "closing", 160);
    const opener = this.opener;
    if (run) run();
    else if (opener && opener.isConnected && opener.focus) opener.focus({ preventScroll: true });
  }

  // ------------------------------------------------------------ 搜股票 ----
  searchSoon = debounce(() => this.search(), 140);

  async search() {
    const q = this.input.value.trim();
    const seq = (this.seq += 1);
    if (!q) { this.stocks = []; this.render(); return; }
    let results = [];
    try {
      results = (await api.search(q)).results || [];
    } catch (e) {
      results = [];
    }
    if (seq !== this.seq || !this.overlay) return;          // 已经输了别的、或者面板关了
    this.stocks = results.slice(0, MAX_STOCKS);
    if (!this.stocks.length && CODE_LIKE.test(q)) this.stocks = [{ symbol: q.toUpperCase(), name: q.toUpperCase(), typed: true }];
    this.render();
  }

  // ---------------------------------------------------------------- 列表 ----
  items() {
    const q = this.input.value.trim().toLowerCase();
    const match = (c) => !q || `${c.label} ${c.keywords || ""} ${c.hint || ""}`.toLowerCase().includes(q);
    const stocks = this.stocks.map((r) => ({
      group: "股票", label: r.typed ? `打开代码 ${r.symbol}` : r.name, code: r.typed ? null : r.symbol,
      hint: r.typed ? "" : (r.kind === "index" ? "指数" : r.kind === "etf" ? "ETF" : r.market_name || ""), icon: "market",
      run: () => this.openStock(r),
    }));
    const commands = this.commands().filter(match);
    return [...stocks, ...commands];
  }

  render() {
    if (!this.overlay) return;
    // 用方向键或鼠标挪过选中项以后，选中的跟着那一项走，不跟着下标：搜股票的结果晚到、插在最前面时（输入「mcp」会先列命令，
    // 再插进一只名字里带 MCP 的 ETF 和「打开代码 MCP」），只认下标的话，按 ↓ 选好的命令会悄悄换成上面那一项，回车跑的是别的。
    // 没挪过的照旧停在第一项（最先匹配的）
    const was = this.moved && this.shown ? this.shown[this.active] : null;
    this.shown = this.items();
    if (was) {
      const i = this.shown.findIndex((it) => itemKey(it) === itemKey(was));
      if (i >= 0) this.active = i;
    }
    if (this.active >= this.shown.length) this.active = Math.max(0, this.shown.length - 1);
    const rows = [];
    let group = null;
    this.shown.forEach((it, i) => {
      if (it.group !== group) {
        group = it.group;
        rows.push(h("div", { class: "palette-group", role: "presentation" }, group));
      }
      rows.push(h("button", { class: "palette-item", type: "button", role: "option", id: `palette-opt-${i}`, tabindex: "-1",
        "aria-selected": String(i === this.active),
        onPointermove: () => { if (this.active !== i) { this.active = i; this.moved = true; this.mark(); } },
        onClick: () => this.run(i) },
        icon(it.icon || "forward"),
        h("span", { class: "pi-label" }, it.label),
        it.code ? h("span", { class: "pi-code" }, it.code) : null,
        it.hint ? h("span", { class: "pi-hint" }, it.hint) : null));
    });
    if (!this.shown.length) rows.push(h("div", { class: "palette-empty" }, this.input.value.trim() ? "没有找到。换个说法，或者输入股票代码试试" : ""));
    fill(this.list, ...rows);
    this.mark();
  }

  mark() {
    const opts = this.list.querySelectorAll(".palette-item");
    opts.forEach((b, i) => b.setAttribute("aria-selected", String(i === this.active)));
    const on = opts[this.active];
    if (on) {
      this.input.setAttribute("aria-activedescendant", on.id);
      on.scrollIntoView({ block: "nearest" });
    } else this.input.removeAttribute("aria-activedescendant");
  }

  run(i) {
    const it = this.shown && this.shown[i];
    if (it) this.close(it.run);
  }

  onKey(e) {
    if (e.isComposing || e.keyCode === 229) return;        // 输入法还在组字
    const n = this.shown ? this.shown.length : 0;
    if (e.key === "ArrowDown") { e.preventDefault(); if (n) { this.active = (this.active + 1) % n; this.moved = true; this.mark(); } }
    else if (e.key === "ArrowUp") { e.preventDefault(); if (n) { this.active = (this.active - 1 + n) % n; this.moved = true; this.mark(); } }
    else if (e.key === "Enter") { e.preventDefault(); this.run(this.active); }
    else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); this.close(); }
    else if (e.key === "Tab") e.preventDefault();          // 焦点留在输入框里（面板是模态的）
  }
}
