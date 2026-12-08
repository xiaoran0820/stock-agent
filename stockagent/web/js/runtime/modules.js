// 运行环境 →「模块」（#/runtime/modules）和模块自己的页面（#/runtime/m/<id>[/<参数>]）。
// 后端 server/runtime/modules.py，说明在 docs/tx-runtime-notes.md 第 7 节。
//
// 打开它的人想做的：用装好的模块（所以列表在上，每行有「打开」），装一个新的（选文件夹或 .zip），
// 看哪个没起来、为什么（原因写在那一行上），停用、重新加载、卸载。
// 模块不是沙箱：装的地方一直写着"只安装你信任的模块"。卸载只删代码，数据留着，弹框里说清数据在哪。
// 选文件夹时页面先把文件打成一个不压缩的 ZIP 再传，后端和 .zip 走同一条检查（路径、个数、大小）。

import { emptyState, errorBox, fill, h, icon, openMenu, openSheet, skeleton, toast } from "../ui.js";
import { rt } from "./api.js";

const MAX_FILES = 2000;                       // 和后端 modules.py 的一样：这里先挡一下，免得白打包
const MAX_TOTAL = 50 * 1024 * 1024;
const SKIP_DIRS = new Set(["__MACOSX", "__pycache__", ".git", ".svn", ".hg", "node_modules"]);
const SKIP_FILES = new Set([".DS_Store", "Thumbs.db", "desktop.ini"]);

function junk(path) {
  const parts = path.split("/");
  const last = parts[parts.length - 1];
  return parts.slice(0, -1).some((p) => SKIP_DIRS.has(p)) || SKIP_FILES.has(last) || last.startsWith("._")
    || /\.py[co]$/.test(last);
}

// --------------------------------------------------------- 打成 ZIP ----
// 不压缩（store）：本机传，省掉压缩库；格式照 PKWARE 的 APPNOTE（本地头 30 字节 + 中央目录 46 字节 + 结尾 22 字节）。
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();

function crc32(bytes) {
  let c = 0xFFFFFFFF;
  for (let i = 0; i < bytes.length; i += 1) c = CRC_TABLE[(c ^ bytes[i]) & 0xFF] ^ (c >>> 8);
  return (c ^ 0xFFFFFFFF) >>> 0;
}

/** [{path, file}] → 一个不压缩的 ZIP（Blob）。文件名按 UTF-8 写（标志位 0x0800），时间统一写 1980-01-01。 */
export async function zipFiles(items) {
  const enc = new TextEncoder();
  const parts = [];
  const central = [];
  let offset = 0;
  for (const { path, file } of items) {
    const name = enc.encode(path);
    const data = new Uint8Array(await file.arrayBuffer());
    const crc = crc32(data);
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true);
    local.setUint16(4, 20, true);
    local.setUint16(6, 0x0800, true);
    local.setUint16(12, 0x21, true);                    // 日期：1980-01-01
    local.setUint32(14, crc, true);
    local.setUint32(18, data.length, true);
    local.setUint32(22, data.length, true);
    local.setUint16(26, name.length, true);
    parts.push(local.buffer, name, data);
    const cd = new DataView(new ArrayBuffer(46));
    cd.setUint32(0, 0x02014b50, true);
    cd.setUint16(4, 20, true);
    cd.setUint16(6, 20, true);
    cd.setUint16(8, 0x0800, true);
    cd.setUint16(14, 0x21, true);
    cd.setUint32(16, crc, true);
    cd.setUint32(20, data.length, true);
    cd.setUint32(24, data.length, true);
    cd.setUint16(28, name.length, true);
    cd.setUint32(42, offset, true);
    central.push(cd.buffer, name);
    offset += 30 + name.length + data.length;
  }
  const size = central.reduce((n, p) => n + p.byteLength, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, items.length, true);
  end.setUint16(10, items.length, true);
  end.setUint32(12, size, true);
  end.setUint32(16, offset, true);
  return new Blob([...parts, ...central, end.buffer], { type: "application/zip" });
}

// ---------------------------------------------------------------- 列表 ----
export class ModulesPanel {
  constructor(view) {
    this.view = view;
    this.data = null;
    this.active = false;
    this.folderInput = h("input", { type: "file", hidden: true, multiple: true, webkitdirectory: true,
      onChange: (e) => this.pickedFolder(e.target) });
    this.zipInput = h("input", { type: "file", hidden: true, accept: ".zip,application/zip",
      onChange: (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) this.upload(f, f.name); } });
    this.slot = h("div", { class: "rt-mod-slot" });       // 正在装、要不要换、没装上的原因（重画列表时留着）
    this.el = h("div", { class: "rt-mod" });
  }

  async show() {
    this.active = true;
    if (!this.data) fill(this.el, skeleton("rows"));
    await this.load();
  }

  stop() {
    this.active = false;
  }

  async load() {
    let data;
    try {
      data = await rt.modules();
    } catch (e) {
      if (!this.active) return;
      fill(this.el, errorBox(`装了哪些模块没取到：${e.message}`, () => this.load()));
      return;
    }
    if (!this.active) return;
    this.data = data;
    this.render();
  }

  /** 重画整块。按钮全换成新的，键盘焦点要放回原处，不然落到页面最上面：给了 focusId（刚对哪一个模块做了事）就放到
   *  那一行的「操作」按钮，那一行没了（卸载了）就放到「选文件夹…」；没给就看焦点原来在不在这一块里。 */
  render(focusId = null) {
    const list = this.data.modules || [];
    const was = document.activeElement;
    const inside = Boolean(was && was !== document.body && this.el.contains(was));
    const rowId = focusId || (inside ? was.closest(".rt-mod-row")?.dataset.id : null);
    fill(this.el, list.length ? this.listBox(list) : null, this.installBox(list.length === 0), this.folderInput, this.zipInput);
    if (!focusId && !inside) return;
    if (!focusId && was.isConnected) { was.focus({ preventScroll: true }); return; }     // 「正在装」那一格是原样搬回来的
    const row = rowId ? this.el.querySelector(`.rt-mod-row[data-id="${CSS.escape(rowId)}"]`) : null;
    (row ? row.querySelector(".rt-mod-acts .icon-btn") : this.el.querySelector(".rt-mod-pick button"))?.focus({ preventScroll: true });
  }

  listBox(list) {
    const rows = list.map((m) => this.row(m));
    return h("section", { class: "rt-set panel" },
      h("div", { class: "rt-set-head" }, h("h2", {}, "装了的模块"), h("span", { class: "hint" }, `${list.length} 个`)),
      h("ul", { class: "rt-mod-list" }, ...rows));
  }

  row(m) {
    const users = (m.required_by || []).filter((d) => d.up);
    const usersWhy = users.length ? `${users.map((d) => `「${d.name}」`).join("、")}用到它，先停用${users.length > 1 ? "它们" : "它"}` : "";
    const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${m.name}」的操作`, "aria-haspopup": "menu",
      onClick: () => openMenu(more, [
        m.enabled
          ? { label: "停用", disabled: Boolean(usersWhy), why: usersWhy, onClick: () => this.act(m, "disable") }
          : { label: "启用", onClick: () => this.act(m, "enable") },
        { label: "重新加载", disabled: !m.enabled, why: "停用着的模块不用重新加载：启用它就是重新加载", onClick: () => this.act(m, "reload") },
        { separator: true },
        { label: "卸载…", disabled: Boolean(usersWhy), why: usersWhy, onClick: () => this.confirmUninstall(m) },
      ], "模块的操作") }, icon("more"));
    const state = m.up ? ["开着", "tag-ok"] : !m.enabled ? ["停用", ""] : !this.data.on ? ["运行环境关着", ""] : ["没起来", "tag-watch"];
    const needs = (m.requires || []).map((r) => `${r.name}${r.up ? "" : "（没起来）"}`);
    const meta = [m.backend ? "后端接口" : "", m.page ? "页面" : "", (m.tools || []).length ? `${m.tools.length} 个给助手的工具` : "",
      needs.length ? `用到：${needs.join("、")}` : ""].filter(Boolean).join(" · ");
    const open = m.up && m.page
      ? h("a", { class: "btn btn-small", href: `#/runtime/m/${encodeURIComponent(m.id)}` }, `打开${m.page.label ? `「${m.page.label}」` : ""}`)
      : null;
    return h("li", { class: "rt-mod-row", dataset: { id: m.id } },
      h("div", { class: "rt-mod-main" },
        h("div", { class: "rt-mod-title" },
          h("span", { class: "rt-mod-name", title: m.id }, m.name), h("span", { class: "rt-mod-ver" }, m.version),
          h("span", { class: `tag ${state[1]}`.trim() }, state[0])),
        m.description ? h("p", { class: "rt-mod-desc" }, m.description) : null,
        meta ? h("p", { class: "hint rt-mod-meta" }, meta) : null,
        m.error ? h("p", { class: "rt-mod-error" }, m.error) : null),
      h("div", { class: "rt-mod-acts" }, open, more));
  }

  installBox(empty) {
    const s = this.data;
    return h("section", { class: "rt-set panel" },
      h("div", { class: "rt-set-head" }, h("h2", {}, empty ? "还没装模块" : "装模块")),
      h("p", { class: "hint" }, "模块是一包写好的功能：自己的后端接口、页面，有的还给助手加几样工具。",
        "选模块的文件夹或 .zip（最外层要有 kanpan.module.json）。装上就启用，用到的别的模块要先装好。"),
      h("p", { class: "notice-box" }, s.warning),
      h("div", { class: "rt-mod-pick" },
        h("button", { class: "btn btn-small", type: "button", onClick: () => this.folderInput.click() }, "选文件夹…"),
        h("button", { class: "btn btn-small", type: "button", onClick: () => this.zipInput.click() }, "选 .zip…")),
      this.slot);
  }

  // -------------------------------------------------------------- 装 ----
  async pickedFolder(input) {
    const files = [...(input.files || [])];
    input.value = "";
    if (!files.length) return;
    const items = files.map((file) => ({ path: file.webkitRelativePath || file.name, file })).filter((it) => !junk(it.path));
    const top = (items[0] && items[0].path.split("/")[0]) || "文件夹";
    if (items.length > MAX_FILES) { this.fail(top, `文件太多（${items.length} 个），模块最多 ${MAX_FILES} 个文件。选的是模块的文件夹吗？`); return; }
    const total = items.reduce((n, it) => n + it.file.size, 0);
    if (total > MAX_TOTAL) { this.fail(top, `文件夹里有 ${(total / 1048576).toFixed(1)} MB，模块最多 ${MAX_TOTAL / 1048576} MB`); return; }
    this.busy(`正在打包「${top}」的 ${items.length} 个文件……`);
    let zip;
    try {
      zip = await zipFiles(items);
    } catch (e) {
      this.fail(top, `文件读不出来：${e.message}`);
      return;
    }
    await this.upload(zip, top);
  }

  async upload(zip, label, replace = false) {
    this.busy(replace ? `正在换成这一份「${label}」……` : `正在装「${label}」……`);
    let r;
    try {
      r = await rt.modInstall(zip, replace);
    } catch (e) {
      if (e.code === "exists" && e.data) { this.askReplace(zip, label, e.data); return; }
      if (e.code === "off" || e.code === "remote") { fill(this.slot); this.view.blocked(); return; }
      this.fail(label, e.message);
      return;
    }
    fill(this.slot);
    this.view.host.drop(r.module.id);
    this.view.backendsChanged();
    this.data = r;
    this.render(r.module.id);
    const m = r.module;
    if (m.up) toast(`装好了「${m.name}」${m.version}`);
    else toast(`「${m.name}」装上了，但没起来：原因写在它那一行上`);
    const row = this.el.querySelector(`.rt-mod-row[data-id="${CSS.escape(m.id)}"]`);
    if (row) row.scrollIntoView({ block: "nearest" });
  }

  askReplace(zip, label, data) {
    const go = h("button", { class: "btn btn-primary btn-small", type: "button", onClick: () => this.upload(zip, label, true) }, "换成这一份");
    const keep = h("button", { class: "btn btn-small", type: "button", onClick: () => fill(this.slot) }, "不换");
    fill(this.slot, h("div", { class: "notice-box rt-mod-result" },
      h("p", {}, `已经装了「${data.installed.name}」${data.installed.version}，选的这一份`
        + `${data.incoming.version === data.installed.version ? "也" : ""}是 ${data.incoming.version}。换成这一份？代码换掉，数据留着。`),
      h("div", { class: "rt-mod-result-acts" }, go, keep)));
    go.focus();
  }

  busy(text) {
    fill(this.slot, h("p", { class: "rt-mod-busy", role: "status" }, h("span", { class: "rt-dot", "aria-hidden": "true" }), text));
  }

  /** 没装上：原因留着，点「知道了」才收（下一次装也会换掉）。 */
  fail(label, reason) {
    fill(this.slot, h("div", { class: "error-box rt-mod-result", role: "alert" },
      h("strong", {}, `没装上「${label}」`), h("p", {}, reason),
      h("div", {}, h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => fill(this.slot) }, "知道了"))));
  }

  // ---------------------------------------------------------- 管 ----
  async act(m, action) {
    try {
      const r = await rt.modAction(m.id, action);
      this.view.host.drop(m.id);
      this.view.backendsChanged();
      this.data = r;
      this.render(m.id);
      const now = r.module;
      const done = { enable: "启用了", disable: "停用了", reload: "重新加载了" }[action];
      toast(now.error && action !== "disable" ? `「${now.name}」${done}，但没起来：原因写在它那一行上` : `「${now.name}」${done}`);
    } catch (e) {
      if (e.code === "off" || e.code === "remote") { this.view.blocked(); return; }
      toast(`没做成：${e.message}`);
      this.load();
    }
  }

  confirmUninstall(m) {
    const go = h("button", { class: "btn btn-small rt-danger", type: "button" }, icon("trash"), "卸载");
    const keep = h("button", { class: "btn btn-small", type: "button" }, "不卸");
    const err = h("p", { class: "rt-form-error", role: "alert", hidden: true });
    const body = h("div", { class: "rt-form" },
      h("p", {}, `卸载「${m.name}」${m.version}？代码删掉；它存的数据留在下面这个文件夹里，再装回来还在。`),
      h("p", { class: "hint rt-mod-path" }, h("code", {}, m.data_dir)),
      err,
      h("div", { class: "rt-form-actions" }, keep, go));
    const close = openSheet("卸载模块", body);
    keep.addEventListener("click", () => close());
    go.addEventListener("click", async () => {
      go.disabled = true;
      try {
        const r = await rt.modUninstall(m.id);
        close();
        this.view.host.drop(m.id);
        this.view.backendsChanged();
        this.data = r;
        this.render(m.id);
        toast(`卸载了「${m.name}」`);
      } catch (e) {
        go.disabled = false;
        err.textContent = e.message;
        err.hidden = false;
      }
    });
  }
}

// ------------------------------------------------------ 模块自己的页面 ----
function addCss(href, id) {
  return new Promise((resolve) => {
    const link = h("link", { rel: "stylesheet", href, dataset: { kanpanModule: id } });
    const done = () => resolve(link);
    link.addEventListener("load", done, { once: true });
    link.addEventListener("error", done, { once: true });
    setTimeout(done, 3000);                              // 样式载不到也接着显示，免得整页卡住
    document.head.append(link);
  });
}

/** 把装上的模块的页面放进运行环境页里：入口文件 export default 页面的类（和内置页一样：constructor(app)、el、show、hide）。
 *  文件的地址里带着模块这一次的记号（stamp）：重新加载、换版本以后地址变了，浏览器会重新取，不会用旧的。 */
export class ModuleHost {
  constructor(view) {
    this.view = view;
    this.pages = new Map();                              // id → { stamp, page, links }
    this.current = null;
  }

  async open(id, rest, seq) {
    const view = this.view;
    let data;
    try {
      data = await rt.modules();
    } catch (e) {
      if (seq === view.seq) fill(view.body, errorBox(`模块没取到：${e.message}`, () => view.show(`m/${id}`)));
      return;
    }
    if (seq !== view.seq) return;
    const m = (data.modules || []).find((x) => x.id === id);
    const back = { label: "回到全部模块", href: "#/runtime/modules" };
    if (!m) { this.show(emptyState({ title: "没有这个模块", text: "可能已经卸载了。", action: back, primary: false })); return; }
    if (!m.page) { this.show(emptyState({ title: `「${m.name}」没有页面`, text: "它只有后端接口或者给助手的工具。", action: back, primary: false })); return; }
    if (!m.up) {
      // 卡在哪就在哪给下一步：停用着 → 启用；出了错（改好代码以后）→ 重新加载
      const action = !m.enabled
        ? { label: "启用", onClick: () => this.fix(m, "enable", seq) }
        : m.error ? { label: "重新加载", onClick: () => this.fix(m, "reload", seq) } : back;
      this.show(emptyState({ title: `「${m.name}」没开着`, text: m.error || (!m.enabled ? "它停用着。" : "运行环境没打开。"),
        action, primary: action !== back }));
      return;
    }
    let entry = this.pages.get(id);
    if (!entry || entry.stamp !== m.stamp) {
      if (entry) this.drop(id);
      fill(view.body, skeleton("detail"));
      const base = `/api/runtime/modules/${encodeURIComponent(id)}/files/${m.stamp}/`;
      try {
        const links = await Promise.all((m.page.css || []).map((c) => addCss(base + c, id)));
        const mod = await import(base + m.page.entry);
        const Page = mod.default;
        if (typeof Page !== "function") throw new Error("入口文件没有 export default 页面的类");
        const page = new Page(view.app);
        if (!(page.el instanceof Element)) throw new Error("页面对象没有 el（根节点）");
        entry = { stamp: m.stamp, page, links };
        this.pages.set(id, entry);
      } catch (e) {
        if (seq !== view.seq) return;
        document.head.querySelectorAll(`link[data-kanpan-module="${CSS.escape(id)}"]`).forEach((l) => l.remove());
        this.show(h("div", { class: "error-box", role: "alert" },
          h("strong", {}, `「${m.name}」的页面没载进来`), h("p", {}, e.message),
          h("p", { class: "hint" }, "改好模块的代码以后，到「模块」里点它的「重新加载」。")), m);
        return;
      }
    }
    if (seq !== view.seq) return;
    const fresh = this.current !== entry;
    if (this.current && fresh && typeof this.current.page.hide === "function") this.current.page.hide();
    this.current = entry;
    this.show(entry.page.el, m);
    try {
      entry.page.show(rest || null, fresh);
    } catch (e) {
      toast(`「${m.name}」的页面出错了：${e.message}`);
    }
    view.app.contextChanged();
  }

  /** 在模块页上直接启用 / 重新加载，做完重新打开这一页。 */
  async fix(m, action, seq) {
    try {
      await rt.modAction(m.id, action);
    } catch (e) {
      if (e.code === "off" || e.code === "remote") { this.view.blocked(); return; }
      toast(`没做成：${e.message}`);
      return;
    }
    this.drop(m.id);
    this.view.backendsChanged();
    if (seq === this.view.seq) this.view.show(`m/${m.id}`);
  }

  /** 模块页：上面一条是回到全部模块、模块的名字和版本（给了 m 才有；空状态自己带着下一步，不再加一条）。 */
  show(content, m = null) {
    const bar = m ? h("div", { class: "rt-mod-bar" },
      h("a", { class: "icon-btn rt-back", href: "#/runtime/modules", "aria-label": "回到全部模块", title: "全部模块" }, icon("back")),
      h("span", { class: "rt-mod-bar-name" }, m.name),
      h("span", { class: "hint" }, `${m.version} · 从文件装的模块`)) : null;
    fill(this.view.body, h("div", { class: "rt-mod-host" }, bar, content));
  }

  hide() {
    if (this.current && typeof this.current.page.hide === "function") this.current.page.hide();
    this.current = null;
  }

  /** 停用、重新加载、换版本、卸载以后：扔掉造好的页面和它的样式，下次打开重新载。 */
  drop(id) {
    const entry = this.pages.get(id);
    document.head.querySelectorAll(`link[data-kanpan-module="${CSS.escape(id)}"]`).forEach((l) => l.remove());
    if (!entry) return;
    if (this.current === entry) this.hide();
    this.pages.delete(id);
  }

  context() {
    const page = this.current && this.current.page;
    return page && typeof page.context === "function" ? page.context() : null;
  }
}
