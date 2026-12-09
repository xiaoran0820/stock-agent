// 把布局树（layout.js）画成面板：一组一行标签，下面是正在显示的那一页；组和组之间一条 1px 的分隔线，拖动改比例；
// 拖动标签停到别的组的旁边（拆开）、中间或标签行里（并进去）。样式在 css/workspace.css。
//
// 照 TalyxTerminal（Apache-2.0）的 web/src/shell/ExperienceDockview.css 取的样子和数：组和组之间只有 1px 的线、
// 没有标题栏、间隙、圆角和阴影；标签行 30 高、标签和名字一样宽（最宽 220）、当前面板在得到焦点的那一组里下面一条 2px 的橙线；
// 关闭按钮在当前标签和鼠标下的标签上出现、位置一直留着（标签不跳）；"+" 在鼠标移到标签行上时出现；整个工作区只有一个面板时
// 没有标签行；拖动时落点是一块橙色的淡底加细橙边、比落点的范围往里缩 4，插在两个标签之间时是一条 2px 的橙线；刚停好的那一组
// 边上亮一下。它用 dockview 库，这里没有加第三方库，交互自己写（为什么、和它不一样的地方见 docs/terminal-ui-notes.md）。
//
// 这里只管画和收用户的操作；布局存在哪、哪个模块的页面怎么载入，由调用的一方（main.js）通过 opts 的回调决定：
//   label(id) / icon(id) / mark(id)   标签上的名字、图标、标记（"broken" 后端没起来、"missing" 没有这个模块）
//   mount(id, stage) / unmount(id)    这个面板开始 / 不再显示（mount 把页面放进 stage，unmount 调页面的 hide）
//   change(next, why)                 用户改了布局（拖、关、拆、改比例），调用方存下来再调 render
//   activate(id)                      点了一个标签（调用方去那个地址）
//   focus(id)                         焦点换到了另一组（调用方改地址栏、助手的上下文）
//   addable()                         还能加进来的模块 [{ id, label, icon, title?, go? }]；带 go 的是从文件装的模块
//                                     （页面在运行环境页里），点了不加标签，去 go 那个地址
//   go(hash)                          去一个地址（调用方改地址栏；地址里的模块不在工作区里时，路由把它加进得到焦点的那一组）

import { h, icon, openMenu, reducedMotion, toast } from "../ui.js";
import * as L from "./layout.js";

const DRAG_START = 4;           // 按下以后挪动超过 4 像素才算拖（和系统的拖动阈值差不多），否则是点
const EDGE_BAND = 0.25;         // 离边 1/4 以内算停到那一边（拆开），中间算并进这一组
const MIN_PX = { row: 240, col: 140 };   // 拖分隔线时每块至少留多宽 / 多高（再窄页面就排不开了）
const KEY_STEP = 0.02;          // 键盘调分隔线一步 2%
const LONG_PRESS = 550;         // 触屏长按多久出标签菜单（iOS 的浏览器长按不发 contextmenu；安卓发，约 500，先到的那个算）

export class Dock {
  constructor(host, opts) {
    this.host = host;
    this.opts = opts;
    this.layout = null;
    this.focused = null;        // 得到焦点的组
    this.maximized = null;      // 最大化的组（只是这次看的状态，不存）
    this.groupEls = new Map();  // gid -> { el, head, tabs, stage, add, restore, shown }
    this.drag = null;
    host.classList.add("dock");
    host.addEventListener("pointerdown", (e) => this.focusFrom(e.target), true);
    host.addEventListener("focusin", (e) => this.focusFrom(e.target));
    window.addEventListener("keydown", (e) => this.onKey(e));
  }

  // ------------------------------------------------------------ 画 ----
  /** 照 layout 画出来。组的元素按编号留着重复用（页面不用重新造、滚动位置还在）。 */
  render(layout) {
    this.layout = layout;
    const gs = L.groups(layout);
    if (this.maximized && !gs.some((g) => g.id === this.maximized)) this.maximized = null;
    if (!this.focused || !gs.some((g) => g.id === this.focused)) this.focused = gs[0] ? gs[0].id : null;
    const scrolls = new Map([...this.groupEls].map(([gid, g]) => [gid, g.stage.scrollTop]));
    for (const [gid, g] of this.groupEls) {
      if (!gs.some((x) => x.id === gid)) {           // 这一组没了：它显示着的页面收起来
        if (g.shown) this.opts.unmount(g.shown);
        this.groupEls.delete(gid);
      }
    }
    const single = gs.length === 1 && gs[0].tabs.length === 1;
    this.host.toggleAttribute("data-single", single);
    this.host.toggleAttribute("data-maximized", Boolean(this.maximized));
    const root = this.maximized ? L.findGroup(layout, this.maximized) : layout;
    this.host.replaceChildren(root ? this.build(root, []) : this.empty());
    for (const [gid, top] of scrolls) {
      const g = this.groupEls.get(gid);
      if (g && g.stage.scrollTop !== top) g.stage.scrollTop = top;
    }
    // 哪些面板该显示：每组显示着的那一个（最大化时只有那一组）。先把不再显示的都收起来，再放上新的：
    // 一个面板从一组挪到另一组时，要是先放后收，它刚在新的地方放上就会被当成旧的收起来
    const want = new Map(gs.map((grp) => [grp.id, !this.maximized || this.maximized === grp.id ? grp.active : null]));
    for (const grp of gs) {
      const g = this.groupEls.get(grp.id);
      if (g.shown && g.shown !== want.get(grp.id)) { this.opts.unmount(g.shown); g.shown = null; }
    }
    for (const grp of gs) {
      const g = this.groupEls.get(grp.id);
      const id = want.get(grp.id);
      if (id && g.shown !== id) {
        g.shown = id;
        g.stage.dataset.view = id;
        this.opts.mount(id, g.stage);
      }
    }
    this.markFocus();
  }

  /** 不再显示面板（窗口变窄、换成一页一页地显示时）：显示着的都收起来；下次 render 重新放上。 */
  suspend() {
    for (const g of this.groupEls.values()) if (g.shown) { this.opts.unmount(g.shown); g.shown = null; }
    this.groupEls.clear();
    this.host.replaceChildren();
    this.layout = null;
  }

  /** 换了一个工作区：上一个的最大化、焦点不带过来。 */
  reset() {
    this.maximized = null;
    this.focused = null;
  }

  /** 重新放一次这个面板（它的页面没载入成功，点了重试）。 */
  remount(id) {
    for (const g of this.groupEls.values()) {
      if (g.shown === id) {
        this.opts.unmount(id);
        g.shown = null;
      }
    }
    this.render(this.layout);
  }

  /** moduleId 显示在哪一块里（没显示就是 null）。 */
  stageOf(moduleId) {
    for (const g of this.groupEls.values()) if (g.shown === moduleId && g.el.isConnected) return g.stage;
    return null;
  }

  /** 得到焦点的那一组里显示着的那一块。 */
  focusedStage() {
    const g = this.groupEls.get(this.focused);
    return g && g.el.isConnected ? g.stage : null;
  }

  empty() {
    return h("div", { class: "dock-empty" }, h("p", {}, "这个工作区里还没有面板。"),
      h("button", { class: "btn btn-line btn-small", type: "button", onClick: (e) => this.addMenu(e.currentTarget, null) },
        icon("plus"), "添加模块"));
  }

  build(node, path) {
    if (node.type === "group") return this.groupEl(node).el;
    const el = h("div", { class: "dock-split", dataset: { dir: node.dir } });
    node.children.forEach((c, i) => {
      if (i) el.append(this.sash(node, path, i));
      const child = this.build(c, [...path, i]);
      child.style.flex = `${node.sizes[i]} 1 0px`;
      el.append(child);
    });
    return el;
  }

  groupEl(grp) {
    let g = this.groupEls.get(grp.id);
    if (!g) {
      const tabs = h("div", { class: "dock-tabs", role: "tablist", "aria-label": "面板" });
      const add = h("button", { class: "dock-act dock-add", type: "button", "aria-label": "在这一组添加模块", title: "添加模块",
        "aria-haspopup": "menu", "aria-expanded": "false", onClick: (e) => this.addMenu(e.currentTarget, grp.id) }, icon("plus"));
      const restore = h("button", { class: "dock-act dock-restore", type: "button", title: "还原（退出最大化）",
        "aria-label": "还原面板大小", onClick: () => this.setMax(null) }, icon("restore"));
      const head = h("div", { class: "dock-head" }, tabs, add, restore);
      const stage = h("main", { class: "stage dock-stage", role: "tabpanel", tabindex: "-1" });
      const el = h("section", { class: "dock-group", dataset: { gid: grp.id } }, head, stage);
      g = { el, head, tabs, stage, add, restore, shown: null, id: grp.id };
      this.groupEls.set(grp.id, g);
      tabs.addEventListener("keydown", (e) => this.tabKeys(e, g));
      tabs.addEventListener("wheel", (e) => {            // 标签放不下时横着滑（竖着的滚轮也算）
        if (Math.abs(e.deltaY) > Math.abs(e.deltaX) && tabs.scrollWidth > tabs.clientWidth) {
          tabs.scrollLeft += e.deltaY;
          e.preventDefault();
        }
      }, { passive: false });
    }
    g.el.style.flex = "";
    g.restore.hidden = this.maximized !== grp.id;
    g.add.hidden = !this.opts.addable().length;
    const tabsNow = grp.tabs.map((id) => this.tabEl(grp, id));
    g.tabs.replaceChildren(...tabsNow);
    const panelId = `dock-panel-${grp.id}`;
    g.stage.id = panelId;
    for (const t of tabsNow) t.setAttribute("aria-controls", panelId);
    const on = tabsNow.find((t) => t.dataset.id === grp.active);
    if (on) {
      g.stage.setAttribute("aria-labelledby", on.id);
      requestAnimationFrame(() => {                      // 当前标签滚进看得见的地方
        if (on.offsetLeft < g.tabs.scrollLeft) g.tabs.scrollLeft = on.offsetLeft;
        else if (on.offsetLeft + on.offsetWidth > g.tabs.scrollLeft + g.tabs.clientWidth) {
          g.tabs.scrollLeft = on.offsetLeft + on.offsetWidth - g.tabs.clientWidth;
        }
      });
    }
    return g;
  }

  tabEl(grp, id) {
    const on = id === grp.active;
    const mark = this.opts.mark(id);
    const close = h("button", { class: "dock-tab-close", type: "button", tabindex: "-1", "aria-hidden": "true", title: "关闭",
      onClick: (e) => { e.stopPropagation(); this.close(id); } }, icon("close"));
    const tab = h("div", { class: "dock-tab", role: "tab", id: `dock-tab-${grp.id}-${id}`, tabindex: on ? "0" : "-1",
      "aria-selected": String(on), "aria-keyshortcuts": "Delete", dataset: { id },
      title: mark === "broken" ? `${this.opts.label(id)}：后端没起来` : mark === "missing" ? `${this.opts.label(id)}：这个模块现在没有` : null },
      icon(this.opts.icon(id)), h("span", { class: "dock-tab-title" }, this.opts.label(id)),
      mark ? h("i", { class: "mod-warn", "aria-hidden": "true" }) : null, close);
    tab.addEventListener("pointerdown", (e) => this.pressTab(e, grp.id, id));
    tab.addEventListener("click", (e) => { if (!e.target.closest(".dock-tab-close")) this.opts.activate(id); });
    tab.addEventListener("auxclick", (e) => { if (e.button === 1) { e.preventDefault(); this.close(id); } });   // 中键关闭
    tab.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      if (this.pressTimer) { clearTimeout(this.pressTimer); this.pressTimer = null; }
      this.tabMenu(tab, grp.id, id);
    });
    return tab;
  }

  /** 分隔线：1px，手柄只在悬停、拖动、键盘聚焦时亮。拖动时直接改两边的 flex，松手才交给 change 存下来。 */
  sash(node, path, i) {
    const dir = node.dir;
    const el = h("div", { class: "dock-sash", role: "separator", tabindex: "0",
      "aria-orientation": dir === "row" ? "vertical" : "horizontal",
      "aria-label": dir === "row" ? "左右两块的分界：左右方向键调整，Home 两边一样大" : "上下两块的分界：上下方向键调整，Home 两边一样大",
      "aria-valuemin": "5", "aria-valuemax": "95", "aria-valuenow": String(Math.round(node.sizes[i - 1] / (node.sizes[i - 1] + node.sizes[i]) * 100)) });
    const commit = (sizes) => this.opts.change(L.setSizes(this.layout, path, sizes), "resize");
    el.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      const split = el.parentElement;
      const kids = [...split.children].filter((c) => !c.classList.contains("dock-sash"));
      const box = split.getBoundingClientRect();
      const along = dir === "row" ? box.width : box.height;
      const sashes = split.children.length - kids.length;
      const usable = along - sashes;
      const start = dir === "row" ? e.clientX : e.clientY;
      const sizes = [...node.sizes];
      const pair = sizes[i - 1] + sizes[i];
      const minFrac = Math.max(L.MIN_SIZE, MIN_PX[dir] / usable);
      let next = sizes;
      el.setPointerCapture(e.pointerId);
      this.host.classList.add("is-resizing");
      this.host.dataset.resizing = dir;
      const move = (ev) => {
        const d = ((dir === "row" ? ev.clientX : ev.clientY) - start) / usable;
        const a = Math.max(minFrac, Math.min(pair - minFrac, sizes[i - 1] + d));
        next = [...sizes];
        next[i - 1] = a;
        next[i] = pair - a;
        kids[i - 1].style.flex = `${next[i - 1]} 1 0px`;
        kids[i].style.flex = `${next[i]} 1 0px`;
        el.setAttribute("aria-valuenow", String(Math.round((a / pair) * 100)));
      };
      const end = () => {
        el.removeEventListener("pointermove", move);
        el.removeEventListener("pointerup", end);
        el.removeEventListener("pointercancel", end);
        this.host.classList.remove("is-resizing");
        delete this.host.dataset.resizing;
        if (next !== sizes) commit(next);
      };
      el.addEventListener("pointermove", move);
      el.addEventListener("pointerup", end);
      el.addEventListener("pointercancel", end);
    });
    el.addEventListener("dblclick", () => {
      const sizes = [...node.sizes];
      const pair = sizes[i - 1] + sizes[i];
      sizes[i - 1] = sizes[i] = pair / 2;
      commit(sizes);
    });
    el.addEventListener("keydown", (e) => {
      const back = dir === "row" ? "ArrowLeft" : "ArrowUp";
      const fwd = dir === "row" ? "ArrowRight" : "ArrowDown";
      const sizes = [...node.sizes];
      const pair = sizes[i - 1] + sizes[i];
      if (e.key === back || e.key === fwd) {
        const a = Math.max(L.MIN_SIZE, Math.min(pair - L.MIN_SIZE, sizes[i - 1] + (e.key === fwd ? KEY_STEP : -KEY_STEP)));
        sizes[i - 1] = a;
        sizes[i] = pair - a;
      } else if (e.key === "Home") {
        sizes[i - 1] = sizes[i] = pair / 2;
      } else return;
      e.preventDefault();
      commit(sizes);
      requestAnimationFrame(() => this.host.querySelector(`.dock-sash[data-key="${path.join(".")}:${i}"]`)?.focus());
    });
    el.dataset.key = `${path.join(".")}:${i}`;
    return el;
  }

  // ------------------------------------------------------------ 焦点 ----
  focusFrom(target) {
    const el = target && target.closest ? target.closest(".dock-group") : null;
    if (!el || this.drag) return;
    const gid = el.dataset.gid;
    if (gid === this.focused) return;
    this.focused = gid;
    this.markFocus();
    const grp = L.findGroup(this.layout, gid);
    if (grp) this.opts.focus(grp.active);
  }

  markFocus() {
    for (const [gid, g] of this.groupEls) g.el.toggleAttribute("data-focused", gid === this.focused);
  }

  /** 让 moduleId 所在的那一组得到焦点（地址栏换到它时）。 */
  focusModule(moduleId) {
    const grp = L.groupOf(this.layout, moduleId);
    if (grp && grp.id !== this.focused) { this.focused = grp.id; this.markFocus(); }
  }

  focusedGroup() { return this.focused; }

  // ------------------------------------------------------------ 操作 ----
  close(id) {
    this.opts.change(L.removeTab(this.layout, id), "close");
  }

  setMax(gid) {
    this.maximized = gid;
    this.render(this.layout);
    const g = gid && this.groupEls.get(gid);
    (g ? g.tabs.querySelector('[aria-selected="true"]') : null)?.focus({ preventScroll: true });
  }

  /** 标签的右键菜单（Talyx 的标签菜单：关闭、关闭其他面板、最大化、还原、在此添加模块；另加拆到右边 / 下面，给不方便拖的时候用）。 */
  tabMenu(anchor, gid, id) {
    const grp = L.findGroup(this.layout, gid);
    if (!grp) return;
    const many = L.groups(this.layout).length > 1;
    const items = [
      { label: "关闭", icon: "close", hint: "Delete", onClick: () => this.close(id) },
      { label: "关闭其他面板", icon: "close", disabled: grp.tabs.length < 2, why: "这一组只有它一个",
        onClick: () => this.opts.change(L.closeOthers(this.layout, id), "close") },
      { separator: true },
      this.maximized === gid
        ? { label: "还原", icon: "restore", onClick: () => this.setMax(null) }
        : { label: "最大化", icon: "maximize", disabled: !many, why: "只有一组面板，已经是最大的了",
          onClick: () => { this.opts.activate(id); this.setMax(gid); } },
      this.splitItem("拆到右边", "split-right", grp, id, "right"),
      this.splitItem("拆到下面", "split-down", grp, id, "bottom"),
      { separator: true },
      { label: "在此添加模块…", icon: "plus", disabled: !this.opts.addable().length, why: "模块都已经在这个工作区里了",
        onClick: () => this.addMenu(anchor, gid) },
    ];
    openMenu(anchor, items, `面板「${this.opts.label(id)}」`);
  }

  splitItem(label, ic, grp, id, zone) {
    const can = L.canSplit(this.layout, id, grp.id, zone);
    const room = this.roomFor(grp.id, zone);
    return { label, icon: ic, disabled: !can || !room,
      why: grp.tabs.length < 2 ? "这一组只有它一个，拖到别的组旁边试试" : !can ? "面板分得太多了" : "这一组太小了，再拆开就排不下了",
      onClick: () => {
        this.maximized = null;
        this.opts.change(L.dock(this.layout, id, grp.id, zone), "dock");
        this.landed(id, false);
      } };
  }

  /** 这一组还拆得开吗：拆开以后每一块不能比拖分隔线时的下限（MIN_PX）还小。最大化着的时候按还原以后的大小算不出来，只当拆得开。 */
  roomFor(gid, zone) {
    const g = this.groupEls.get(gid);
    if (!g || !g.el.isConnected || this.maximized) return true;
    const r = g.el.getBoundingClientRect();
    return zone === "left" || zone === "right" ? r.width >= MIN_PX.row * 2 + 1 : r.height >= MIN_PX.col * 2 + 1;
  }

  /** 还能加的模块（不在这个工作区里的），点了放进 gid 那一组（null：放进得到焦点的那一组）。 */
  addMenu(anchor, gid) {
    const list = this.opts.addable();
    if (!list.length) { toast("模块都已经在这个工作区里了"); return; }
    openMenu(anchor, list.map((m) => ({ label: m.label, icon: m.icon, title: m.title, clip: true,
      onClick: () => (m.go ? this.go(m.go, gid) : this.add(m.id, gid)) })), "添加模块");
  }

  /** 去一个地址（从文件装的模块：#/runtime/m/<id>）。运行环境不在这个工作区里时，路由把它加进得到焦点的那一组，所以先把焦点给 gid。 */
  go(hash, gid = null) {
    if (gid) this.focused = gid;
    this.opts.go(hash);
  }

  add(id, gid = null) {
    const target = gid || this.focused || (L.groups(this.layout)[0] || {}).id;
    this.focused = target || this.focused;
    this.opts.change(L.addTab(this.layout, target, id), "add");
    this.opts.activate(id);
  }

  tabKeys(e, g) {
    const tabs = [...g.tabs.querySelectorAll(".dock-tab")];
    const i = tabs.indexOf(document.activeElement);
    if (i < 0) return;
    let to = null;
    if (e.key === "ArrowRight") to = tabs[(i + 1) % tabs.length];
    else if (e.key === "ArrowLeft") to = tabs[(i - 1 + tabs.length) % tabs.length];
    else if (e.key === "Home") to = tabs[0];
    else if (e.key === "End") to = tabs[tabs.length - 1];
    else if (e.key === "Delete") { e.preventDefault(); this.close(tabs[i].dataset.id); return; }
    else if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
      e.preventDefault();
      this.tabMenu(tabs[i], g.id, tabs[i].dataset.id);
      return;
    } else return;
    e.preventDefault();
    to.focus();
    this.opts.activate(to.dataset.id);
  }

  /** Ctrl+Tab / Ctrl+Shift+Tab：在得到焦点的那一组里换下一个 / 上一个标签（浏览器自己占着这个键的时候收不到，
   *  电脑版的窗口里能用）；Ctrl+PageDown / PageUp 同样。 */
  onKey(e) {
    if (!this.host.isConnected || this.host.hidden || !e.ctrlKey || e.altKey || e.metaKey) return;
    const next = (e.key === "Tab" && !e.shiftKey) || e.key === "PageDown";
    const prev = (e.key === "Tab" && e.shiftKey) || e.key === "PageUp";
    if (!next && !prev) return;
    const grp = L.findGroup(this.layout, this.focused);
    if (!grp || grp.tabs.length < 2) return;
    e.preventDefault();
    const i = grp.tabs.indexOf(grp.active);
    this.opts.activate(grp.tabs[(i + (next ? 1 : -1) + grp.tabs.length) % grp.tabs.length]);
  }

  // ------------------------------------------------------------ 拖 ----
  pressTab(e, gid, id) {
    if (e.button !== 0 || e.target.closest(".dock-tab-close")) return;
    if (e.pointerType === "touch") { this.longPress(e, gid, id); return; }   // 触屏不拖：长按出标签菜单，用里面的拆到右边 / 下面
    const start = { x: e.clientX, y: e.clientY };
    const tab = e.currentTarget;
    const move = (ev) => {
      if (!this.drag) {
        if (Math.hypot(ev.clientX - start.x, ev.clientY - start.y) < DRAG_START) return;
        this.beginDrag(tab, gid, id, ev);
      }
      this.dragTo(ev.clientX, ev.clientY);
    };
    const up = (ev) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
      if (this.drag) { ev.preventDefault(); this.endDrag(true); }
    };
    const cancel = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
      if (this.drag) this.endDrag(false);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", cancel);
  }

  longPress(e, gid, id) {
    const tab = e.currentTarget;
    const start = { x: e.clientX, y: e.clientY };
    const done = () => {
      if (this.pressTimer) clearTimeout(this.pressTimer);
      this.pressTimer = null;
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", done);
      window.removeEventListener("pointercancel", done);
    };
    const move = (ev) => { if (Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > DRAG_START * 2) done(); };   // 是在横着滑标签行
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", done);
    window.addEventListener("pointercancel", done);
    this.pressTimer = setTimeout(() => { done(); this.tabMenu(tab, gid, id); }, LONG_PRESS);
  }

  beginDrag(tab, gid, id, ev) {
    const ghost = h("div", { class: "dock-ghost", "aria-hidden": "true" }, icon(this.opts.icon(id)), this.opts.label(id));
    const hint = h("div", { class: "dock-hint", "aria-hidden": "true", hidden: true });
    document.body.append(ghost);
    this.host.append(hint);
    const onKey = (k) => { if (k.key === "Escape") { k.preventDefault(); k.stopPropagation(); this.endDrag(false); } };
    window.addEventListener("keydown", onKey, true);
    this.drag = { id, from: gid, ghost, hint, target: null, onKey, suppressClick: true };
    this.host.classList.add("is-dragging");
    const src = this.groupEls.get(gid);
    if (src) src.el.classList.add("is-drag-source");
    tab.classList.add("is-dragged");
    this.drag.tab = tab;
  }

  dragTo(x, y) {
    const d = this.drag;
    d.ghost.style.transform = `translate(${x + 12}px, ${y + 14}px)`;
    d.target = this.dropAt(x, y);
    const host = this.host.getBoundingClientRect();
    if (!d.target) { d.hint.hidden = true; return; }
    const r = d.target.rect;
    d.hint.hidden = false;
    d.hint.toggleAttribute("data-line", d.target.line);
    Object.assign(d.hint.style, { left: `${r.left - host.left}px`, top: `${r.top - host.top}px`, width: `${r.width}px`, height: `${r.height}px` });
  }

  /** 指针下面是哪一组的哪一块。返回 { gid, zone, index, rect, line } 或 null（放下也不会变的地方算没有）。 */
  dropAt(x, y) {
    const d = this.drag;
    for (const [gid, g] of this.groupEls) {
      if (!g.el.isConnected) continue;
      const box = g.el.getBoundingClientRect();
      if (x < box.left || x > box.right || y < box.top || y > box.bottom) continue;
      const head = g.head.getBoundingClientRect();
      const grp = L.findGroup(this.layout, gid);
      if (!this.host.hasAttribute("data-single") && y <= head.bottom) {
        // 标签行里：插在哪两个标签之间
        const tabs = [...g.tabs.querySelectorAll(".dock-tab")];
        let index = tabs.length;
        for (let k = 0; k < tabs.length; k += 1) {
          const t = tabs[k].getBoundingClientRect();
          if (x < t.left + t.width / 2) { index = k; break; }
        }
        const same = grp.tabs.indexOf(d.id);
        if (same >= 0 && (index === same || index === same + 1)) return null;      // 放回原地
        const at = index < tabs.length ? tabs[index].getBoundingClientRect().left
          : (tabs.length ? tabs[tabs.length - 1].getBoundingClientRect().right : head.left);
        return { gid, zone: "center", index, line: true, rect: { left: at, top: head.top + 4, width: 2, height: head.height - 8 } };
      }
      const body = g.stage.getBoundingClientRect();
      const fx = (x - body.left) / body.width;
      const fy = (y - body.top) / body.height;
      const near = Math.min(fx, 1 - fx, fy, 1 - fy);
      let zone = "center";
      if (near < EDGE_BAND) zone = near === fx ? "left" : near === 1 - fx ? "right" : near === fy ? "top" : "bottom";
      if (zone !== "center" && (!L.canSplit(this.layout, d.id, gid, zone) || !this.roomFor(gid, zone))) zone = "center";
      if (zone === "center" && grp.tabs.includes(d.id)) return null;               // 本来就在这一组
      const inset = 4;
      let rect = { left: body.left, top: body.top, width: body.width, height: body.height };
      if (zone === "left" || zone === "right") rect.width = body.width / 2;
      if (zone === "right") rect.left = body.left + body.width / 2;
      if (zone === "top" || zone === "bottom") rect.height = body.height / 2;
      if (zone === "bottom") rect.top = body.top + body.height / 2;
      rect = { left: rect.left + inset, top: rect.top + inset, width: rect.width - inset * 2, height: rect.height - inset * 2 };
      return { gid, zone, index: null, line: false, rect };
    }
    return null;
  }

  endDrag(drop) {
    const d = this.drag;
    if (!d) return;
    this.drag = null;
    window.removeEventListener("keydown", d.onKey, true);
    d.ghost.remove();
    d.hint.remove();
    d.tab.classList.remove("is-dragged");
    this.host.classList.remove("is-dragging");
    for (const g of this.groupEls.values()) g.el.classList.remove("is-drag-source");
    // 拖完以后浏览器还会补发一次 click：别让它当成点标签
    const swallow = (e) => { e.stopPropagation(); e.preventDefault(); };
    window.addEventListener("click", swallow, { capture: true, once: true });
    setTimeout(() => window.removeEventListener("click", swallow, { capture: true }), 0);
    if (!drop || !d.target) return;
    const t = d.target;
    const next = L.dock(this.layout, d.id, t.gid, t.zone, t.index);
    if (next === this.layout) return;
    this.focused = t.zone === "center" ? t.gid : null;
    if (t.zone !== "center") this.maximized = null;        // 最大化着拆开：新的那一组要看得见
    this.opts.change(next, "dock");
    this.landed(d.id, true);
  }

  /** 挪过去的面板（拖过去、或者从菜单拆过去）得到焦点；拖过去的那一组边上亮一下。 */
  landed(id, glow) {
    const at = L.groupOf(this.layout, id);
    if (!at) return;
    this.focused = at.id;
    this.markFocus();
    this.opts.activate(id);
    const g = this.groupEls.get(at.id);
    if (glow && g && !reducedMotion()) {
      g.el.classList.remove("just-docked");
      void g.el.offsetWidth;                              // 重新触发动画
      g.el.classList.add("just-docked");
      setTimeout(() => g.el.classList.remove("just-docked"), 400);
    }
  }
}
