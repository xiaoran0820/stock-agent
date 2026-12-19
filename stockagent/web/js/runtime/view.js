// 运行环境页（#/runtime）：笔记本、装包、模块、设置。后端是 server/runtime，接口表在 docs/tx-runtime-notes.md 第 8 节。
//
// 地址：#/runtime（笔记本列表）、#/runtime/nb/<id>（打开一个笔记本）、#/runtime/packages（装包）、
// #/runtime/modules（从文件装的模块）、#/runtime/m/<id>[/<参数>]（模块自己的页面）、#/runtime/settings（开关）。
// 默认关着：没打开时"笔记本"这一栏就是开关本身——说清代码以你的身份运行、没有沙箱，给一个「打开运行环境」。
// 开关只能在运行服务的这台电脑上改；别的设备要用，得在这台电脑上打开「允许别的设备使用」（它们照样要登录）。

import { emptyState, errorBox, fill, fmtAgo, h, icon, openMenu, openSheet, pageHead, skeleton, tabRow, toast } from "../ui.js";
import { download, rt } from "./api.js";
import { colabSection, importColabResult } from "./colab.js";
import { ModuleHost, ModulesPanel } from "./modules.js";
import { NotebookEditor } from "./notebook.js";
import { PackagesPanel } from "./packages.js";

const TABS = [["notebooks", "笔记本"], ["packages", "装包"], ["modules", "模块"], ["settings", "设置"]];
const SUB_TABS = new Set(["packages", "modules", "settings"]);     // 地址就是 #/runtime/<它>
const KERNEL_BRIEF = { starting: "内核启动中", idle: "内核空闲", busy: "正在跑", restarting: "重启中", dead: "内核退出了" };

export default class RuntimeView {
  constructor(app) {
    this.app = app;
    this.status = null;
    this.tab = "notebooks";
    this.editor = null;
    this.notebooks = null;
    this.seq = 0;
    this.nbHash = "#/runtime";              // 「笔记本」这一栏现在对应的地址（开着哪个笔记本）
    this.tabs = tabRow(TABS, this.tab, (t) => this.app.go(t === "notebooks" ? this.nbHash : `#/runtime/${t}`), "运行环境");
    this.head = pageHead({ title: "运行环境", tabs: this.tabs.el });
    this.body = h("div", { class: "rt-body" });
    this.el = h("section", { class: "view view-runtime" }, this.head.bar, this.body);
    this.fileInput = h("input", { type: "file", accept: ".ipynb,application/x-ipynb+json,application/json", hidden: true,
      onChange: (e) => this.importFile(e.target) });
    this.zipInput = h("input", { type: "file", accept: ".zip,application/zip", hidden: true,
      onChange: (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) importColabResult(this, f, this.colabSlot); } });
    this.colabSlot = h("div", { class: "rt-colab-slot" });   // 导回的进度和不收的原因（重画列表时留着）
    this.packages = new PackagesPanel(this);
    this.modules = new ModulesPanel(this);
    this.host = new ModuleHost(this);                   // 模块自己的页面放在这一页里（#/runtime/m/<id>）
    this.arg = "";
    this.el.append(this.fileInput, this.zipInput);
  }

  // ---------------------------------------------------------------- 路由 ----
  async show(arg) {
    const seq = (this.seq += 1);
    const a = arg || "";
    const tab = SUB_TABS.has(a) ? a : a.startsWith("m/") ? "modules" : "notebooks";
    this.tab = tab;
    this.arg = a;
    this.tabs.set(tab);
    if (tab === "notebooks") this.nbHash = a.startsWith("nb/") ? `#/runtime/${a}` : "#/runtime";
    if (!a.startsWith("nb/") && this.editor) this.editor.pause();
    if (tab !== "packages") this.packages.stop();
    if (a !== "modules") this.modules.stop();
    if (!a.startsWith("m/")) this.host.hide();
    if (!this.status) fill(this.body, skeleton("rows"));
    if (!(await this.refreshStatus()) || seq !== this.seq) return;
    if (tab === "settings") { this.renderSettings(); return; }
    const block = this.blockedState();
    if (block) { fill(this.body, block); return; }
    if (tab === "packages") { fill(this.body, this.packages.el); this.packages.show(); return; }
    if (a.startsWith("m/")) {
      const [id, ...rest] = a.slice(2).split("/");
      this.host.open(id, rest.join("/") || null, seq);
      return;
    }
    if (tab === "modules") { fill(this.body, this.modules.el); this.modules.show(); return; }
    if (a.startsWith("nb/")) { this.openNotebook(a.slice(3), seq); return; }
    this.renderList(seq);
  }

  hide() {
    if (this.editor) this.editor.pause();
    this.packages.stop();
    this.modules.stop();
    this.host.hide();
  }

  context() {
    if (this.arg.startsWith("m/")) return this.host.context();
    const ed = this.editor;
    if (!ed || !ed.nb || this.tab !== "notebooks" || !this.nbHash.startsWith("#/runtime/nb/")) return null;
    const label = `笔记本：${ed.name}`;
    return { label, text: `${label}；id ${ed.id}；${ed.cells.length} 格；${KERNEL_BRIEF[ed.kernel.state] || "内核没启动"}` };
  }

  async refreshStatus() {
    try {
      this.status = await rt.status();
    } catch (e) {
      fill(this.body, errorBox(`运行环境的状态没取到：${e.message}`, () => this.show(this.currentArg())));
      return false;
    }
    this.paintStatus();
    return true;
  }

  currentArg() {
    if (this.arg.startsWith("m/")) return this.arg;
    if (SUB_TABS.has(this.tab)) return this.tab;
    return this.nbHash.replace(/^#\/runtime\/?/, "") || null;
  }

  paintStatus() {
    const s = this.status;
    if (!s.enabled) { this.head.setStatus("没有打开"); return; }
    const busy = (s.kernels || []).filter((k) => k.state === "busy").length;
    const live = (s.kernels || []).filter((k) => k.state !== "none").length;
    this.head.setStatus([`Python ${s.python}`, live ? `${live} 个内核开着` : "", busy ? `${busy} 个在跑` : ""].filter(Boolean).join(" · "));
  }

  /** 现在用不了的原因和下一步；能用时返回 null。 */
  blockedState() {
    const s = this.status;
    if (!s.enabled) return this.offState();
    if (s.local === false && !s.allow_remote) {
      return emptyState({ title: "只能在运行服务的那台电脑上用",
        text: "跑代码、装包、装模块只能在这台电脑上用。要让别的设备也能用，请在运行服务的那台电脑上打开「运行环境 → 设置 → 允许别的设备使用」。" });
    }
    if (!s.available && s.why) return emptyState({ title: "现在跑不了 Python", text: s.why });
    return null;
  }

  offState() {
    const s = this.status;
    const box = h("div", { class: "rt-off" },
      h("h2", {}, "运行环境没有打开"),
      h("p", { class: "rt-off-what" }, "打开以后可以在笔记本里写 Python、一格一格地跑，变量留在内核里接着用；文件是标准的 .ipynb，Jupyter 和 Colab 都能打开。"),
      h("p", { class: "notice-box" }, s.warning));
    if (s.local === false) {
      box.append(h("p", { class: "hint" }, "开关只能在运行服务的那台电脑上改。"));
    } else {
      box.append(h("div", { class: "rt-off-actions" },
        h("button", { class: "btn btn-primary", type: "button", onClick: (e) => this.setEnabled(true, e.currentTarget) }, "打开运行环境")));
    }
    return box;
  }

  async setEnabled(on, btn) {
    if (btn) btn.disabled = true;
    try {
      await rt.settings({ enabled: on });
      toast(on ? "运行环境打开了" : "运行环境关了，开着的内核都停了");
    } catch (e) {
      toast(`没改成：${e.message}`);
    }
    if (btn) btn.disabled = false;
    this.backendsChanged();                              // 开关带着从文件装的模块一起起、停
    this.show(this.currentArg());
  }

  /** 从文件装的模块起了、停了、坏了、修好了：让外壳重新问一次 /api/modules，齿轮上的点和设置页的「需要处理」马上跟上
   *  （外壳平时只在打开页面、回到页面时问）。iPhone 版、旧的外壳没有这个方法，就不管。 */
  backendsChanged() {
    if (typeof this.app.refreshBackends === "function") this.app.refreshBackends();
  }

  /** 编辑器那边碰到开关关了、别的设备不让用：刷新状态，换成对应的说明。 */
  blocked() {
    this.show(this.currentArg());
  }

  gone(editor) {
    if (editor === this.editor) { this.editor.close(); this.editor = null; }
    toast("这个笔记本已经不在了（别处删掉了）");
    this.app.go("#/runtime");
  }

  renamed() {
    this.app.contextChanged();
  }

  openCopy(id) {
    if (this.editor) { this.editor.close(); this.editor = null; }
    this.app.go(`#/runtime/nb/${id}`);
  }

  // ---------------------------------------------------------------- 列表 ----
  async renderList(seq) {
    if (!this.notebooks) fill(this.body, skeleton("rows"));
    let data;
    let exports = [];
    try {
      [data, exports] = await Promise.all([rt.notebooks(), rt.colabList().then((r) => r.exports).catch(() => [])]);
    } catch (e) {
      if (seq !== this.seq) return;
      if (e.code === "off" || e.code === "remote") { this.blocked(); return; }
      fill(this.body, errorBox(`笔记本列表没取到：${e.message}`, () => this.renderList(this.seq)));
      return;
    }
    if (seq !== this.seq) return;
    this.notebooks = data.notebooks;
    const kernels = new Map((data.kernels || []).map((k) => [k.id, k]));
    if (!this.notebooks.length) {
      const empty = emptyState({ title: "还没有笔记本",
        text: "笔记本里一格一格地写 Python、跑、看结果；变量留在内核里，下一格接着用。也可以导入别处的 .ipynb。",
        action: { label: "新建笔记本", onClick: (e) => this.create(e.currentTarget) } });
      empty.append(h("button", { class: "btn btn-small", type: "button", onClick: () => this.fileInput.click() }, "导入 .ipynb"));
      if (exports.length) empty.append(this.colabImportBtn());
      fill(this.body, this.colabSlot, empty, colabSection(this, exports));
      return;
    }
    const bar = h("div", { class: "rt-list-bar" },
      h("button", { class: "btn btn-primary btn-small", type: "button", onClick: (e) => this.create(e.currentTarget) }, icon("plus"), "新建笔记本"),
      h("button", { class: "btn btn-small", type: "button", onClick: () => this.fileInput.click() }, "导入 .ipynb"),
      exports.length ? this.colabImportBtn() : null);
    const rows = this.notebooks.map((nb) => {
      const k = kernels.get(nb.id);
      const state = k && k.state !== "none" ? k.state : "";
      const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${nb.name}」的操作`, "aria-haspopup": "menu",
        onClick: () => openMenu(more, [
          { label: "改名…", onClick: () => this.renameDialog(nb) },
          { label: "下载 .ipynb", onClick: () => this.downloadFile(nb) },
          { separator: true },
          { label: "删掉…", onClick: () => this.confirmDelete(nb) },                 // 弹框确认
        ], "笔记本的操作") }, icon("more"));
      return h("li", { class: "rt-nb-row" },
        h("a", { class: "rt-nb-link", href: `#/runtime/nb/${nb.id}` },
          h("span", { class: "rt-nb-row-name" }, nb.name),
          h("span", { class: "rt-nb-row-meta" }, `${nb.cells} 格 · ${fmtAgo(nb.updated)}`),
          state ? h("span", { class: "rt-kernel rt-kernel-sm", dataset: { state } }, h("i", { class: "rt-dot", "aria-hidden": "true" }),
            h("span", {}, KERNEL_BRIEF[state] || state)) : null),
        more);
    });
    fill(this.body, this.colabSlot, bar, h("ul", { class: "rt-nb-list panel" }, ...rows), colabSection(this, exports));
  }

  /** 「导回 Colab 的结果」：导出过任务才有（没有可导回的就不放这个按钮）。 */
  colabImportBtn() {
    return h("button", { class: "btn btn-small", type: "button", onClick: () => this.zipInput.click() }, "导回 Colab 的结果");
  }

  async create(btn) {
    if (btn) btn.disabled = true;
    const names = new Set((this.notebooks || []).map((n) => n.name));
    let name = "未命名";
    for (let i = 2; names.has(name); i += 1) name = `未命名 ${i}`;
    try {
      const r = await rt.create(name);
      this.app.go(`#/runtime/nb/${r.id}`);
    } catch (e) {
      toast(`没建成：${e.message}`);
      if (e.code === "off" || e.code === "remote") this.blocked();
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async importFile(input) {
    const file = input.files && input.files[0];
    input.value = "";
    if (!file) return;
    let nb;
    try {
      nb = JSON.parse(await file.text());
    } catch (e) {
      toast("这个文件读不出来：.ipynb 应该是 JSON");
      return;
    }
    const name = file.name.replace(/\.ipynb$/i, "").trim().slice(0, 60) || "导入的笔记本";
    try {
      const r = await rt.create(name, nb);
      toast(`导入了「${name}」`);
      this.app.go(`#/runtime/nb/${r.id}`);
    } catch (e) {
      toast(`没导入成：${e.message}`);
    }
  }

  renameDialog(nb) {
    const field = h("input", { class: "input", value: nb.name, maxlength: "60", "aria-label": "新名字" });
    const err = h("p", { class: "rt-form-error", hidden: true });
    const form = h("form", { class: "rt-form" }, field, err,
      h("div", { class: "rt-form-actions" }, h("button", { class: "btn btn-primary btn-small", type: "submit" }, "改名")));
    const close = openSheet("改名", form);
    field.select();
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await rt.rename(nb.id, field.value);
        close();
        this.renderList(this.seq);
      } catch (ex) {
        err.textContent = ex.message;
        err.hidden = false;
      }
    });
  }

  async downloadFile(nb) {
    try {
      await download(await rt.file(nb.id), `${nb.name}.ipynb`);
    } catch (e) {
      toast(`没下载成：${e.message}`);
    }
  }

  confirmDelete(nb) {
    const del = h("button", { class: "btn btn-small rt-danger", type: "button" }, icon("trash"), "删掉");
    const keep = h("button", { class: "btn btn-small", type: "button" }, "不删");
    const body = h("div", { class: "rt-form" },
      h("p", {}, `删掉「${nb.name}」？文件会删掉，内核也会停掉，这一步撤销不了。要留一份的话，先下载 .ipynb。`),
      h("div", { class: "rt-form-actions" }, keep, del));
    const close = openSheet("删掉笔记本", body);
    keep.addEventListener("click", () => close());
    del.addEventListener("click", async () => {
      del.disabled = true;
      try {
        await rt.remove(nb.id);
        close();
        toast(`删掉了「${nb.name}」`);
        if (this.editor && this.editor.id === nb.id) { this.editor.close(); this.editor = null; }
        if (this.nbHash === `#/runtime/nb/${nb.id}`) this.nbHash = "#/runtime";
        if (location.hash === `#/runtime/nb/${nb.id}`) this.app.go("#/runtime");
        else if (this.tab === "notebooks") this.renderList(this.seq);
      } catch (e) {
        del.disabled = false;
        toast(`没删成：${e.message}`);
      }
    });
  }

  // -------------------------------------------------------------- 笔记本 ----
  async openNotebook(id, seq) {
    if (this.editor && this.editor.id === id && this.editor.nb) {
      // 外壳在窗口跨过断点时会再路由一次：已经显示着就别重新放进去（会丢掉输入框的焦点和光标位置）
      if (this.body.firstChild !== this.editor.el || this.body.childNodes.length !== 1) fill(this.body, this.editor.el);
      this.editor.start();
      this.app.contextChanged();
      return;
    }
    if (this.editor) { this.editor.close(); this.editor = null; }
    const ed = new NotebookEditor(this, id);
    this.editor = ed;
    fill(this.body, skeleton("detail"));
    try {
      await ed.load();
    } catch (e) {
      if (seq !== this.seq || ed !== this.editor) return;
      this.editor = null;
      ed.close();
      if (e.status === 404) {
        fill(this.body, emptyState({ title: "没有这个笔记本", text: "可能已经删掉了。", action: { label: "回到全部笔记本", href: "#/runtime" }, primary: false }));
      } else if (e.code === "off" || e.code === "remote") {
        this.blocked();
      } else {
        fill(this.body, errorBox(`笔记本没打开：${e.message}`, () => this.show(`nb/${id}`)));
      }
      return;
    }
    if (seq !== this.seq || ed !== this.editor) return;
    fill(this.body, ed.el);
    ed.start();
    const first = ed.cells[0];
    if (first && ed.cells.length === 1 && !first.source) first.focus();
    this.app.contextChanged();
  }

  // ---------------------------------------------------------------- 设置 ----
  renderSettings() {
    const s = this.status;
    const local = s.local !== false;
    const sections = [];

    const switchBtn = s.enabled
      ? h("button", { class: "btn btn-small", type: "button", disabled: !local, onClick: (e) => this.turnOff(e.currentTarget) }, "关掉运行环境")
      : h("button", { class: "btn btn-primary btn-small", type: "button", disabled: !local, onClick: (e) => this.setEnabled(true, e.currentTarget) }, "打开运行环境");
    sections.push(h("section", { class: "rt-set panel" },
      h("div", { class: "rt-set-head" }, h("h2", {}, "运行环境"), h("span", { class: `tag${s.enabled ? " tag-ok" : ""}` }, s.enabled ? "已打开" : "没有打开")),
      h("p", { class: "notice-box" }, s.warning),
      s.enabled && !s.available && s.why ? h("p", { class: "hint" }, s.why) : null,
      h("div", { class: "rt-set-actions" }, switchBtn, !local ? h("span", { class: "hint" }, "开关只能在运行服务的那台电脑上改。") : null)));

    const remote = h("input", { type: "checkbox", checked: Boolean(s.allow_remote), disabled: !local,
      onChange: async (e) => {
        const box = e.currentTarget;
        box.disabled = true;
        try {
          await rt.settings({ allow_remote: box.checked });
          toast(box.checked ? "别的设备登录以后也能用运行环境了" : "运行环境只能在这台电脑上用了");
        } catch (ex) {
          box.checked = !box.checked;
          toast(`没改成：${ex.message}`);
        }
        box.disabled = !local;
        await this.refreshStatus();
      } });
    sections.push(h("section", { class: "rt-set panel" },
      h("div", { class: "rt-set-head" }, h("h2", {}, "别的设备")),
      h("label", { class: "check" }, remote, "允许别的设备使用"),
      h("p", { class: "hint" }, "开了以后，用手机、别的电脑打开 QPan金融终端（要先用口令登录）也能跑代码、装包、装模块。代码都在这台电脑上跑。")));

    const kernels = (s.kernels || []).filter((k) => k.state !== "none");
    const rows = [
      ...kernels.map((k) => h("tr", {},
        h("td", {}, h("a", { class: "text-btn", href: `#/runtime/nb/${k.id}` }, k.name)),
        h("td", { class: "text" }, KERNEL_BRIEF[k.state] || k.state),
        h("td", { class: "text" }, k.queued ? `${k.queued} 格排队` : ""))),
      ...(s.running || []).map((p) => h("tr", {},
        h("td", {}, p.label || "一次性运行"), h("td", { class: "text" }, `正在跑 ${Math.round(p.seconds)} 秒`), h("td", { class: "text" }, `进程 ${p.pid}`))),
    ];
    sections.push(h("section", { class: "rt-set panel" },
      h("div", { class: "rt-set-head" }, h("h2", {}, "现在开着的"),
        h("span", { class: "hint" }, `Python ${s.python}${s.frozen ? "（安装包里带的）" : ""}`)),
      rows.length ? h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("tbody", {}, ...rows)))
        : h("p", { class: "hint" }, s.enabled ? "没有开着的内核。打开笔记本跑一格，内核就起来了。" : "运行环境没有打开。")));
    fill(this.body, h("div", { class: "rt-settings" }, ...sections));
  }

  /** 关掉会停掉所有开着的内核（变量没了）：有开着的内核时要点两下。 */
  async turnOff(btn) {
    const live = (this.status.kernels || []).filter((k) => k.state !== "none").length + (this.status.running || []).length;
    if (live && btn.dataset.armed !== "1") {
      btn.dataset.armed = "1";
      btn.textContent = `再点一下：停掉开着的 ${live} 个`;
      setTimeout(() => { if (btn.isConnected) { btn.dataset.armed = ""; btn.textContent = "关掉运行环境"; } }, 3000);
      return;
    }
    if (this.editor) { this.editor.close(); this.editor = null; }
    await this.setEnabled(false, btn);
  }
}
