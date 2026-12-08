// 顶栏上的工作区：这台设备上打开着的工作区一个一个标签，后面一个 "+"（新建、或者打开关掉的）；点正看着的那个出工作区菜单。
// 样式在 css/workspace.css。
//
// 照 TalyxTerminal（Apache-2.0）的 web/src/shell/ShellTopBar.css、WorkspaceShell.css 和用户手册"工作区"一节：
// 工作区的标签在顶栏的玻璃胶囊里（和地点切换同一种胶囊），最宽 220、名字放不下时省略；没保存的改动是名字后面一个 6px 的橙点；
// "+" 是胶囊的最后一项；工作区菜单里添加模块…、保存（Ctrl+S）、重命名…、关闭（有没保存的改动时先问）、创建副本、删除。
// 和它不一样的：放不下时它横着滑、两头淡出，这里和原来的模块导航一样从后面往前收进「更多」；
// 关掉的工作区它在"工作区"那一屏里列着，这里没有那一屏，列在 "+" 的菜单里。

import { h, icon, openMenu, openSheet, slideMark, toast } from "../ui.js";
import { Conflict, NAME_MAX } from "./workspaces.js";

const MOD_S = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent) ? "⌘S" : "Ctrl+S";

export class WorkspaceBar {
  /** nav：顶栏里放工作区标签的那个胶囊；session：workspaces.js 的 WorkspaceSession；
   *  opts.addable() 还能加的模块；opts.addModule(anchor) 弹出"添加模块"的菜单；opts.tight() 顶栏挤不挤（挤就往「更多」里收）；
   *  opts.covered() 面板是不是被设置这类页盖着、opts.reveal() 回到面板（盖着时点正看着的那个工作区，是回去，不是出菜单） */
  constructor(nav, session, opts) {
    this.nav = nav;
    this.session = session;
    this.opts = opts;
    this.place = () => {};
  }

  render() {
    const s = this.session;
    const tabs = s.open.map((w) => this.tab(w, w.id === s.activeId));
    const more = h("button", { class: "mod-more", type: "button", "aria-haspopup": "menu", "aria-expanded": "false", hidden: true,
      onClick: () => openMenu(more, s.open.filter((w) => this.nav.querySelector(`.ws-tab[data-id="${w.id}"]`)?.hidden)
        .map((w) => ({ label: w.name, current: w.id === s.activeId, onClick: () => this.switchTo(w.id) })), "更多工作区") },
      "更多", icon("chevron", { width: "2" }));
    const add = h("button", { class: "ws-add", type: "button", "aria-label": "新建或打开工作区", title: "新建或打开工作区",
      "aria-haspopup": "menu", "aria-expanded": "false", onClick: () => this.addMenu(add) }, icon("plus"));
    // 镜片（slideMark）只造一次：每次重画都留着它，换工作区时它从原来的位置滑过去
    const mark = this.nav.querySelector(":scope > .sel-mark");
    this.nav.replaceChildren(...(mark ? [mark] : []), ...tabs, more, add);
    if (!mark) this.place = slideMark(this.nav, (el) => el.classList.contains("ws-tab") && el.getAttribute("aria-current") === "true" && !el.hidden);
    this.fit();
  }

  tab(w, on) {
    const b = h("button", { class: "ws-tab", type: "button", dataset: { id: w.id },
      "aria-current": on ? "true" : null, "aria-haspopup": on ? "menu" : null, "aria-expanded": on ? "false" : null,
      title: on ? `「${w.name}」：点一下打开工作区菜单（右键也行）` : `换到「${w.name}」` },
    h("span", { class: "ws-name" }, w.name),
    w.dirty ? h("i", { class: "ws-dirty", role: "img", "aria-label": "有没保存的改动" }) : null,
    on ? icon("chevron", { width: "2" }) : null);
    b.addEventListener("click", () => {
      if (!on) this.switchTo(w.id);
      else if (this.opts.covered()) this.opts.reveal();
      else this.menu(b, w.id);
    });
    b.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      if (on) { this.menu(b, w.id); return; }
      this.switchTo(w.id);
      requestAnimationFrame(() => {
        const now = this.nav.querySelector(`.ws-tab[data-id="${w.id}"]`);
        if (now) this.menu(now, w.id);
      });
    });
    b.addEventListener("auxclick", (e) => { if (e.button === 1) { e.preventDefault(); this.close(w.id); } });   // 中键关闭，同浏览器的标签
    return b;
  }

  /** 放不下时从后面往前收进「更多」（正看着的那个不收）。 */
  fit() {
    const tabs = [...this.nav.querySelectorAll(".ws-tab")];
    const more = this.nav.querySelector(".mod-more");
    if (!more) return;
    tabs.forEach((t) => { t.hidden = false; });
    more.hidden = true;
    if (this.opts.tight()) {
      more.hidden = false;
      for (let i = tabs.length - 1; i >= 0 && this.opts.tight(); i -= 1) {
        if (tabs[i].getAttribute("aria-current") !== "true") tabs[i].hidden = true;
      }
    }
    this.place();
  }

  // ------------------------------------------------------------ 菜单 ----
  addMenu(anchor) {
    const s = this.session;
    const full = s.all.length >= s.limit;
    const closed = s.closed();
    openMenu(anchor, [
      { label: "新建工作区", icon: "plus", disabled: full, why: `最多存 ${s.limit} 个工作区，先删掉不用的`, onClick: () => this.create() },
      closed.length ? { separator: true } : null,
      ...closed.map((w) => ({ label: `打开「${w.name}」`, icon: "panel", onClick: () => this.switchTo(w.id) })),
    ], "新建或打开工作区");
  }

  menu(anchor, id) {
    const s = this.session;
    const w = s.get(id);
    if (!w) return;
    openMenu(anchor, [
      { label: "添加模块…", icon: "plus", disabled: !this.opts.addable().length, why: "模块都已经在这个工作区里了",
        onClick: () => this.opts.addModule(anchor) },
      // 外观、涨跌颜色可以每个工作区不一样（workspace/settings.js）：到设置页的显示，改的是这个工作区的
      { label: "显示设置…", icon: "settings", onClick: () => { location.hash = "#/settings/look"; } },
      { separator: true },
      { label: "保存", icon: "save", hint: MOD_S, disabled: !w.changed, why: "没有要保存的改动", onClick: () => this.save(id) },
      { label: "重命名…", icon: "pencil", onClick: () => this.renameDialog(id) },
      { label: "创建副本", icon: "copy", disabled: s.all.length >= s.limit, why: `最多存 ${s.limit} 个工作区，先删掉不用的`,
        onClick: () => this.duplicate(id) },
      { separator: true },
      { label: "关闭", icon: "close", onClick: () => this.close(id) },
      { label: "删除", icon: "trash", confirm: "再点一下删除", onClick: () => this.remove(id) },
    ], `工作区「${w.name}」`);
  }

  // ------------------------------------------------------------ 操作 ----
  switchTo(id) { this.session.switchTo(id); }

  async create() {
    try {
      const w = await this.session.create();
      toast(`新建了「${w.name}」`);
    } catch (e) {
      toast(`没建成：${e.message}`);
    }
  }

  /** 保存（菜单和 Ctrl+S）。没有改动时只说一句；别处先存过时问用哪一份。 */
  async save(id = this.session.activeId) {
    const w = this.session.get(id);
    if (!w) return;
    if (!w.changed) { toast("没有要保存的改动"); return; }
    try {
      await this.session.save(id);
      toast(`已保存「${w.name}」`);
    } catch (e) {
      if (e instanceof Conflict) this.conflictDialog(id, e.current);
      else toast(`没保存成：${e.message}`);
    }
  }

  async duplicate(id) {
    try {
      const w = await this.session.duplicate(id);
      toast(`已创建「${w.name}」`);
    } catch (e) {
      toast(`没创建成：${e.message}`);
    }
  }

  async remove(id) {
    const w = this.session.get(id);
    const name = w ? w.name : "";
    try {
      await this.session.remove(id);
      toast(`删掉了「${name}」`);
    } catch (e) {
      toast(`没删成：${e.message}`);
    }
  }

  /** 关闭：没保存的改动先问（保存并关闭 / 不保存 / 取消）。 */
  close(id) {
    const w = this.session.get(id);
    if (!w) return;
    if (!w.dirty) { this.session.close(id); return; }
    const cancel = h("button", { class: "btn btn-small", type: "button" }, "取消");
    const drop = h("button", { class: "btn btn-small", type: "button" }, "不保存");
    const save = h("button", { class: "btn btn-primary btn-small", type: "button" }, "保存并关闭");
    const err = h("p", { class: "ws-form-error", role: "alert", hidden: true });
    const body = h("div", { class: "ws-form" },
      h("p", {}, `「${w.name}」里的面板改过了还没保存。不保存的话，这些改动在关掉时就没了；工作区本身还在，从顶栏的 + 能再打开。`),
      err, h("div", { class: "ws-form-actions" }, cancel, drop, save));
    const closeSheet = openSheet("关闭工作区", body);
    save.focus();
    cancel.addEventListener("click", () => closeSheet());
    drop.addEventListener("click", () => { closeSheet(); this.session.close(id); });
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        await this.session.save(id);
        closeSheet();
        this.session.close(id);
      } catch (e) {
        save.disabled = false;
        if (e instanceof Conflict) { closeSheet(); this.conflictDialog(id, e.current); return; }
        err.textContent = `没保存成：${e.message}`;
        err.hidden = false;
      }
    });
  }

  renameDialog(id) {
    const w = this.session.get(id);
    if (!w) return;
    const field = h("input", { class: "input", value: w.name, maxlength: String(NAME_MAX), autocomplete: "off",
      "aria-label": "工作区的名字", spellcheck: "false" });
    const err = h("p", { class: "ws-form-error", role: "alert", hidden: true });
    const ok = h("button", { class: "btn btn-primary btn-small", type: "submit" }, "改名");
    const form = h("form", { class: "ws-form" }, field, err,
      h("div", { class: "ws-form-actions" }, h("button", { class: "btn btn-small", type: "button", onClick: () => closeSheet() }, "取消"), ok));
    const closeSheet = openSheet("重命名工作区", form);
    field.focus();
    field.select();
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (field.value.trim() === w.name) { closeSheet(); return; }
      ok.disabled = true;
      try {
        await this.session.rename(id, field.value);
        closeSheet();
      } catch (ex) {
        ok.disabled = false;
        err.textContent = ex.message;
        err.hidden = false;
        field.focus();
      }
    });
  }

  /** 保存时碰上别处先存过：用哪一份由人定。三条路都说清后果。 */
  conflictDialog(id, current) {
    const w = this.session.get(id);
    if (!w) return;
    const when = current.updated_at ? new Date(current.updated_at * 1000) : null;
    const two = (n) => String(n).padStart(2, "0");
    const at = when ? `${two(when.getMonth() + 1)}-${two(when.getDate())} ${two(when.getHours())}:${two(when.getMinutes())} ` : "";
    const theirs = h("button", { class: "btn btn-small", type: "button" }, "换成那边的");
    const mine = h("button", { class: "btn btn-small", type: "button" }, "用这边的覆盖");
    const copy = h("button", { class: "btn btn-primary btn-small", type: "button" }, "另存为副本");
    const err = h("p", { class: "ws-form-error", role: "alert", hidden: true });
    const body = h("div", { class: "ws-form" },
      h("p", {}, `「${w.name}」${at}在别处（另一台设备或另一个窗口）存过一版，和这里还没保存的样子不一样。`),
      h("ul", { class: "ws-choices" },
        h("li", {}, h("b", {}, "换成那边的"), "：这里没保存的改动丢掉。"),
        h("li", {}, h("b", {}, "用这边的覆盖"), "：那边存的那一版就没了。"),
        h("li", {}, h("b", {}, "另存为副本"), "：这边的存成一个新的工作区，两份都留着。")),
      err, h("div", { class: "ws-form-actions" }, theirs, mine, copy));
    const closeSheet = openSheet("工作区在别处改过了", body);
    copy.focus();
    const busy = (on) => { for (const b of [theirs, mine, copy]) b.disabled = on; };
    const fail = (e) => { busy(false); err.textContent = e.message; err.hidden = false; };
    theirs.addEventListener("click", () => { closeSheet(); this.session.takeTheirs(id, current); toast(`换成了别处存的「${current.name}」`); });
    mine.addEventListener("click", async () => {
      busy(true);
      try {
        await this.session.overwrite(id, current);
        closeSheet();
        toast(`已保存「${w.name}」`);
      } catch (e) {
        if (e instanceof Conflict) { closeSheet(); this.conflictDialog(id, e.current); return; }   // 又被抢先了一次
        fail(e);
      }
    });
    copy.addEventListener("click", async () => {
      busy(true);
      try {
        const made = await this.session.duplicate(id);
        this.session.takeTheirs(id, current);       // 原来那个换成那边的（这边的样子已经在副本里了）
        this.session.switchTo(made.id);
        closeSheet();
        toast(`这边的存成了「${made.name}」`);
      } catch (e) {
        fail(e);
      }
    });
  }
}
