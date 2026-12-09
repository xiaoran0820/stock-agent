// 看板 · 自选表（#/board/lists[/<表>]）：多个自选表，表里再分组；能拖动排序、在组之间挪（照 Talyx 的自选表）。
// 「默认自选」就是行情页左边那份自选（同一份数据），不能改名、不能删；别的表最多 30 个，每个最多 200 只。
//
// 排法：拖一行放到另一行的上半截 / 下半截，或者放到分组的标题上（放进那一组的最后）；放下就把整个表的排法发给后端
// （PUT layout），先在页面上按新排法画好，后端不认（比如别处删了这只）就提示并按后端的重画。触屏上拖不了（HTML5 的拖放
// 只认鼠标），用每行的「⋯」菜单：上移、下移、移到某个分组。行情 60 秒刷新一次（这一栏开着、窗口在前台时）。

import { symbolSearch } from "../cards.js";
import { dirClass, emptyState, errorBox, fill, fmtPct, fmtPrice, h, haptic, icon, openMenu, openSheet, skeleton, toast } from "../ui.js";
import { around, m2, stockHref } from "./api.js";

const REFRESH = 60000;
const UNGROUPED = "none";        // 未分组在排法里的标记

export class ListsPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.lists = null;
    this.listId = 0;
    this.view = null;
    this.quotes = {};
    this.quoteError = null;
    this.seq = 0;
    this.timer = 0;
    this.visible = false;
    this.drag = null;              // 正在拖的股票代码
    this.side = h("nav", { class: "m2-lists-side", "aria-label": "自选表" });
    this.main = h("div", { class: "m2-lists-main" });
    this.el = h("div", { class: "m2-part m2-lists" }, this.side, this.main);
    document.addEventListener("visibilitychange", () => { if (!document.hidden && this.visible) this.schedule(0); });
  }

  show(sub) {
    const id = Number(sub);
    const want = sub && Number.isInteger(id) && id >= 0 ? id : this.listId;
    this.visible = true;
    if (want !== this.listId || !this.view) {
      this.listId = want;
      this.load();
    } else {
      this.paintStatus();
      this.schedule();
    }
  }

  hide() {
    this.visible = false;
    clearTimeout(this.timer);
  }

  context() {
    if (!this.view) return null;
    const all = this.allItems();
    const lines = all.slice(0, 60).map((x) => {
      const q = this.quotes[x.symbol];
      return `${x.name}（${x.symbol}）${q && !q.error ? ` ${fmtPrice(q.price)} ${fmtPct(q.change_pct)}` : ""}`;
    });
    return { label: `自选表：${this.view.list.name}`, text: `我的自选表「${this.view.list.name}」里有 ${all.length} 只：${lines.join("；")}` };
  }

  allItems() {
    const v = this.view;
    return v ? [...v.groups.flatMap((g) => g.items), ...v.ungrouped] : [];
  }

  paintStatus() {
    if (!this.view) { this.ctx.setStatus("多个自选表，表里可以分组"); return; }
    const l = this.view.list;
    this.ctx.setStatus(`${l.name} · ${l.count} / ${l.max} 只`, l.default ? " · 和行情页的自选是同一份" : "",
      this.quoteError ? ` · 行情这次没取到（${this.quoteError}），一分钟后再取` : "");
  }

  schedule(delay = REFRESH) {
    clearTimeout(this.timer);
    if (!this.visible) return;
    this.timer = setTimeout(async () => {
      if (!document.hidden && this.visible && this.el.isConnected && this.view && this.allItems().length) await this.load(true);
      this.schedule();
    }, delay);
  }

  // ---------------------------------------------------------------- 取数 ----
  async load(quiet = false) {
    const seq = ++this.seq;
    if (!quiet) {
      if (!this.lists) fill(this.side, skeleton("rows"));
      fill(this.main, skeleton("rows"));
    }
    try {
      const [ls, v] = await Promise.all([m2.lists(), m2.list(this.listId, true)]);
      if (seq !== this.seq) return;
      this.lists = ls.lists;
      this.apply(v);
      this.paintSide();
      this.paint();
      this.ctx.changed();
    } catch (e) {
      if (seq !== this.seq) return;
      if (quiet) return;
      if (e.status === 404 && this.listId !== 0) {
        toast("这个自选表不在了（可能已经删了），换成默认自选");
        this.ctx.go("lists/0");
        return;
      }
      fill(this.main, errorBox(`自选表没有取到：${e.message}`, () => this.load()));
    } finally {
      if (seq === this.seq && !quiet) this.schedule();
    }
  }

  /** 后端给的表（view）换上来；带着行情的话一起更新。 */
  apply(v) {
    // 带了行情这一项的才更新行情：取不到时后端给 quote_error，留着上一次的价格不清掉
    if ("quotes" in v) {
      this.quoteError = v.quote_error || null;
      if (!v.quote_error) this.quotes = v.quotes;
    }
    this.view = { list: v.list, groups: v.groups, ungrouped: v.ungrouped };
    if (this.lists) {
      const i = this.lists.findIndex((x) => x.id === v.list.id);
      if (i >= 0) this.lists[i] = v.list;
    }
  }

  /** 改动（加、删、分组、排法）：后端返回新的表，画上；出错提示一句、按后端的重新取。 */
  async act(promise, done) {
    try {
      const v = await promise;
      const view = v.view || v;
      this.apply(view);
      this.paintSide();
      this.paint();
      this.ctx.changed();
      if (done) done(v);
      return v;
    } catch (e) {
      toast(e.message);
      this.load(true);
      return null;
    }
  }

  // ---------------------------------------------------------------- 左边：表 ----
  paintSide() {
    const creating = h("div", { class: "m2-newlist" });
    const startCreate = () => {
      const input = h("input", { class: "input", maxlength: "30", placeholder: "新表的名字", "aria-label": "新自选表的名字" });
      const save = async () => {
        const name = input.value.trim();
        if (!name) { input.focus(); return; }
        try {
          const made = await m2.createList(name);
          toast(`已新建「${made.name}」`);
          this.ctx.go(`lists/${made.id}`);
        } catch (e) { toast(e.message); }
      };
      input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) save(); if (e.key === "Escape") this.paintSide(); });
      fill(creating, input, h("div", { class: "m2-row-btns" },
        h("button", { class: "btn btn-small btn-primary", type: "button", onClick: save }, "新建"),
        h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => this.paintSide() }, "取消")));
      input.focus();
    };
    fill(creating, h("button", { class: "btn btn-small btn-quiet m2-newlist-btn", type: "button", onClick: startCreate }, icon("plus"), "新建自选表"));
    fill(this.side,
      // 外面是 nav（"自选表"），里面就是一串链接；别给 a 加 role="listitem"，那样读屏就不当它是链接了
      h("div", { class: "m2-side-list" }, ...(this.lists || []).map((l) => h("a", {
        class: "m2-side-item", href: `#/board/lists/${l.id}`, "aria-current": l.id === this.listId ? "page" : null,
        "aria-label": `${l.name}，${l.count} 只` },
        h("span", { class: "nm" }, l.name), h("span", { class: "ct num", "aria-hidden": "true" }, String(l.count))))),
      creating);
  }

  // ---------------------------------------------------------------- 右边：表的内容 ----
  paint() {
    const v = this.view;
    const l = v.list;
    this.paintStatus();
    const search = symbolSearch({ placeholder: "加股票：名称、代码或拼音", onPick: (r, input) => {
      this.act(m2.addItems(l.id, [r.symbol]), (res) => {
        input.value = "";
        haptic("light");
        if (res.added.length) toast(around("已加入", r.name || r.symbol));
        else if (res.skipped.length) toast(res.skipped[0].reason);
      });
    } });
    const more = h("button", { class: "icon-btn", type: "button", "aria-label": "这个表的更多操作", "aria-haspopup": "menu",
      onClick: () => openMenu(more, [
        { label: "批量添加", icon: "list", onClick: () => this.batchAdd() },
        { label: "新建分组", icon: "plus", onClick: () => this.addGroup() },
        { label: "看这些股票的事件", icon: "flag", onClick: () => this.ctx.go(`events/watch/${l.id}`) },
        { label: "在这个表里用公式选股", icon: "screen", onClick: () => this.ctx.go(`formula/list/${l.id}`) },
        ...(l.default ? [] : [
          { label: "改名", onClick: () => this.renameList() },
          { label: "删除这个表", icon: "trash", onClick: () => this.deleteList() },
        ]),
      ], "自选表的操作") }, icon("more"));
    const head = h("div", { class: "m2-list-head" },
      h("div", { class: "m2-list-title" }, h("h2", {}, l.name), h("span", { class: "m2-aside" }, `${l.count} / ${l.max} 只`),
        l.default ? h("span", { class: "tag" }, "默认") : null),
      h("div", { class: "m2-list-tools" }, search.el,
        h("button", { class: "btn btn-small", type: "button", onClick: () => this.addGroup() }, icon("plus"), "分组"), more));
    const total = this.allItems().length;
    if (!total && !v.groups.length) {
      fill(this.main, head, emptyState({ title: "这个表还是空的",
        text: "在上面的框里搜股票加进来；一次加很多只用「⋯ → 批量添加」，可以直接粘贴一串代码或名称。",
        action: { label: "批量添加", onClick: () => this.batchAdd() }, primary: false }));
      return;
    }
    fill(this.main, head,
      ...v.groups.map((g) => this.groupBlock(g)),
      this.groupBlock({ id: UNGROUPED, name: v.groups.length ? "未分组" : "", items: v.ungrouped, collapsed: false }));
  }

  groupBlock(g) {
    const real = g.id !== UNGROUPED;
    const items = g.items;
    const rows = h("div", { class: "m2-li-rows", role: "list", dataset: { group: String(g.id) } }, ...items.map((it) => this.row(it, g)));
    if (!items.length) rows.append(h("div", { class: "m2-li-empty" }, real ? "空的：把股票拖到这里，或用每行的「⋯ → 移到」" : "没有未分组的股票"));
    this.dropZone(rows, g);
    if (!real && !g.name) return h("section", { class: "panel m2-group" }, rows);
    let head;
    if (real) {
      const menu = h("button", { class: "icon-btn", type: "button", "aria-label": `分组「${g.name}」的操作`, "aria-haspopup": "menu",
        onClick: () => openMenu(menu, [
          { label: "改名", onClick: () => this.renameGroup(g) },
          { label: "删除分组（股票留在表里）", icon: "trash", onClick: () => this.deleteGroup(g) },
        ], "分组的操作") }, icon("more"));
      head = h("div", { class: "m2-group-head" },
        h("button", { class: "m2-group-toggle", type: "button", "aria-expanded": String(!g.collapsed),
          onClick: () => this.act(m2.updateGroup(this.listId, g.id, { collapsed: !g.collapsed })) },
          icon("chevron"), h("b", {}, g.name), h("span", { class: "m2-aside" }, `${items.length} 只`)),
        menu);
    } else {
      head = h("div", { class: "m2-group-head" }, h("span", { class: "m2-group-toggle is-static" }, h("b", {}, g.name), h("span", { class: "m2-aside" }, `${items.length} 只`)));
    }
    this.dropZone(head, g, true);
    return h("section", { class: `panel m2-group${g.collapsed ? " is-collapsed" : ""}` }, head, g.collapsed ? null : rows);
  }

  row(it, g) {
    const q = this.quotes[it.symbol];
    const ok = q && !q.error && typeof q.price === "number";
    const dir = ok ? dirClass(q.change_pct) : "flat";
    const menu = h("button", { class: "icon-btn m2-li-menu", type: "button", "aria-label": around("", it.name, "的操作"), "aria-haspopup": "menu",
      onClick: () => openMenu(menu, this.rowMenu(it, g), "这一只的操作") }, icon("more"));
    const el = h("div", { class: "m2-li", role: "listitem", draggable: "true", dataset: { symbol: it.symbol } },
      h("span", { class: "m2-grip", "aria-hidden": "true" }),
      h("a", { class: "m2-li-name", href: stockHref(it.symbol) }, h("b", {}, it.name), h("span", {}, it.symbol)),
      h("span", { class: `m2-li-price num ${dir}` }, ok ? fmtPrice(q.price) : "--"),
      h("span", { class: `pct ${dir}` }, ok ? fmtPct(q.change_pct) : (q && q.error ? "没取到" : "--")),
      menu);
    el.addEventListener("dragstart", (e) => {
      this.drag = it.symbol;
      el.classList.add("is-dragging");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", it.symbol);
    });
    el.addEventListener("dragend", () => { this.drag = null; el.classList.remove("is-dragging"); this.clearMarks(); });
    return el;
  }

  rowMenu(it, g) {
    const v = this.view;
    const where = this.locate(it.symbol);
    const list = where ? where.list : [];
    const i = where ? where.index : -1;
    const items = [];
    if (i > 0) items.push({ label: "上移", onClick: () => this.move(it.symbol, g.id, i - 1) });
    if (i >= 0 && i < list.length - 1) items.push({ label: "下移", onClick: () => this.move(it.symbol, g.id, i + 2) });
    for (const other of v.groups) {
      if (other.id !== g.id) items.push({ label: `移到「${other.name}」`, onClick: () => this.move(it.symbol, other.id, Infinity) });
    }
    if (g.id !== UNGROUPED && v.groups.length) items.push({ label: "移出分组", onClick: () => this.move(it.symbol, UNGROUPED, Infinity) });
    items.push({ label: "打开行情页", icon: "external", onClick: () => this.ctx.app.go(stockHref(it.symbol)) });
    items.push({ label: "从这个表里移除", icon: "trash", onClick: () => this.remove(it) });
    return items;
  }

  // ---------------------------------------------------------------- 排法 ----
  locate(symbol) {
    const v = this.view;
    for (const g of v.groups) {
      const k = g.items.findIndex((x) => x.symbol === symbol);
      if (k >= 0) return { group: g.id, list: g.items, index: k };
    }
    const k = v.ungrouped.findIndex((x) => x.symbol === symbol);
    return k >= 0 ? { group: UNGROUPED, list: v.ungrouped, index: k } : null;
  }

  /** 把 symbol 挪到 group 的第 at 个位置（at 按挪之前的位置算；Infinity = 最后），先画上，再发给后端。 */
  move(symbol, group, at) {
    const v = this.view;
    const from = this.locate(symbol);
    if (!from) return;
    const target = group === UNGROUPED ? v.ungrouped : (v.groups.find((x) => x.id === group) || {}).items;
    if (!target) return;
    const [item] = from.list.splice(from.index, 1);
    let pos = at === Infinity ? target.length : at;
    if (from.list === target && from.index < pos) pos -= 1;
    target.splice(Math.max(0, Math.min(pos, target.length)), 0, item);
    this.paint();
    this.act(m2.layout(this.listId, v.groups.map((x) => ({ id: x.id, symbols: x.items.map((y) => y.symbol) })), v.ungrouped.map((y) => y.symbol)));
  }

  clearMarks() {
    for (const el of this.main.querySelectorAll(".drop-before, .drop-after, .drop-into")) el.classList.remove("drop-before", "drop-after", "drop-into");
  }

  /** 拖放的落点：行的上半截 = 放在它前面，下半截 = 后面；分组标题和空白处 = 放进这一组的最后。 */
  dropZone(el, g, isHead = false) {
    el.addEventListener("dragover", (e) => {
      if (!this.drag) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      this.clearMarks();
      const row = isHead ? null : e.target.closest(".m2-li");
      if (row && row.dataset.symbol !== this.drag) {
        const r = row.getBoundingClientRect();
        row.classList.add(e.clientY < r.top + r.height / 2 ? "drop-before" : "drop-after");
      } else if (!row) el.classList.add("drop-into");
    });
    el.addEventListener("dragleave", (e) => { if (!el.contains(e.relatedTarget)) this.clearMarks(); });
    el.addEventListener("drop", (e) => {
      if (!this.drag) return;
      e.preventDefault();
      const symbol = this.drag;
      const row = isHead ? null : e.target.closest(".m2-li");
      this.clearMarks();
      if (row && row.dataset.symbol === symbol) return;
      if (row) {
        const target = this.locate(row.dataset.symbol);
        const r = row.getBoundingClientRect();
        this.move(symbol, target.group, target.index + (e.clientY < r.top + r.height / 2 ? 0 : 1));
      } else {
        this.move(symbol, g.id, Infinity);
      }
    });
  }

  // ---------------------------------------------------------------- 操作 ----
  remove(it) {
    this.act(m2.removeItem(this.listId, it.symbol), () => { haptic("light"); toast(`已从「${this.view.list.name}」${around("移除", it.name)}`); });
  }

  /** 输入一个名字的小浮层（新建分组、改名）：回车或点按钮提交，onSave 返回 Promise；出错把原因写在框下面。 */
  askName(title, value, label, onSave) {
    const input = h("input", { class: "input", maxlength: "30", value: value || "", "aria-label": title });
    const err = h("p", { class: "m2-form-err", role: "alert" });
    let close = null;
    const save = async () => {
      const name = input.value.trim();
      if (!name) { input.focus(); return; }
      try { await onSave(name); close(); } catch (e) { err.textContent = e.message; }
    };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) save(); });
    close = openSheet(title, h("div", { class: "m2-form" }, input, err,
      h("div", { class: "m2-row-btns" }, h("button", { class: "btn btn-primary", type: "button", onClick: save }, label))));
    input.focus();
    input.select();
  }

  addGroup() {
    this.askName("新建分组", "", "新建", async (name) => {
      const v = await m2.addGroup(this.listId, name);
      this.apply(v); this.paintSide(); this.paint();
    });
  }

  renameGroup(g) {
    this.askName("分组改名", g.name, "改名", async (name) => {
      const v = await m2.updateGroup(this.listId, g.id, { name });
      this.apply(v); this.paint();
    });
  }

  deleteGroup(g) {
    this.act(m2.deleteGroup(this.listId, g.id), () => toast(`已删除分组「${g.name}」，里面的股票移到了未分组`));
  }

  renameList() {
    const l = this.view.list;
    this.askName("自选表改名", l.name, "改名", async (name) => {
      await m2.renameList(l.id, name);
      await this.load(true);
    });
  }

  /** 删表回不了头：浮层里说清删掉什么，再点一下按钮才删。 */
  deleteList() {
    const l = this.view.list;
    let close = null;
    const go = async () => {
      try {
        await m2.deleteList(l.id);
        close();
        toast(`已删除「${l.name}」`);
        this.view = null;
        this.ctx.go("lists/0");
      } catch (e) { toast(e.message); }
    };
    close = openSheet(`删除「${l.name}」`, h("div", { class: "m2-form" },
      h("p", {}, `表里的 ${l.count} 只股票和分组会一起删掉，删了找不回来。别的自选表、行情页的默认自选不受影响。`),
      h("div", { class: "m2-row-btns" },
        h("button", { class: "btn btn-primary", type: "button", onClick: go }, "删除这个表"),
        h("button", { class: "btn btn-quiet", type: "button", onClick: () => close() }, "不删了"))));
  }

  /** 批量添加：粘贴一串代码或名称（空格、逗号、换行隔开都行），可以直接放进某个分组。 */
  batchAdd() {
    const v = this.view;
    const area = h("textarea", { class: "textarea", rows: "6", placeholder: "600519 000858 腾讯控股 AAPL.US\n一行一个也行", "aria-label": "要添加的股票" });
    const group = v.groups.length ? h("select", { class: "select", "aria-label": "放进哪个分组" },
      h("option", { value: "" }, "不分组"), ...v.groups.map((g) => h("option", { value: String(g.id) }, g.name))) : null;
    const result = h("div", { class: "m2-batch-result", "aria-live": "polite" });
    let close = null;
    const go = async (e) => {
      const texts = area.value.split(/[\s,，、;；]+/).map((x) => x.trim()).filter(Boolean);
      if (!texts.length) { area.focus(); return; }
      const btn = e.currentTarget;
      btn.disabled = true;
      fill(result, h("p", { class: "hint" }, `正在查 ${texts.length} 项…`));
      try {
        const res = await m2.addItems(v.list.id, texts, group && group.value ? Number(group.value) : null);
        this.apply(res.view); this.paintSide(); this.paint(); this.ctx.changed();
        if (!res.skipped.length) { close(); toast(`已加入 ${res.added.length} 只`); return; }
        fill(result, h("p", {}, `加入了 ${res.added.length} 只；下面 ${res.skipped.length} 项没加：`),
          h("ul", { class: "m2-errs" }, ...res.skipped.map((s) => h("li", {}, `${s.input || s.symbol}：${s.reason}`))));
      } catch (err) {
        fill(result, errorBox(err.message));
      } finally {
        btn.disabled = false;
      }
    };
    close = openSheet(`批量添加到「${v.list.name}」`, h("div", { class: "m2-form" }, area,
      group ? h("label", { class: "m2-inline" }, h("span", {}, "放进"), group) : null,
      h("div", { class: "m2-row-btns" }, h("button", { class: "btn btn-primary", type: "button", onClick: go }, "加进去")), result));
    area.focus();
  }
}
