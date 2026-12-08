// 工作区（方案 8.5）：几套存好的面板布局。顶栏上一个工作区一个标签（这台设备上打开着的），"+" 新建或打开关掉的；
// 每个工作区记着布局、各面板的地址（看的哪只股票）、自己的显示设置（settings.js）。
// 照 TalyxTerminal（Apache-2.0）用户手册"工作区"一节：工作区菜单里有添加模块…、保存（Ctrl+S）、重命名…、
// 关闭（有没保存的改动时先问）、创建副本、删除；关掉的工作区还在，可以再打开。
//
// 存在哪：
// - 工作区本身存在后端（server/workspace，几台设备共用）；后端没有这个功能时（iPhone 版的后端、旧版）存在本机（LocalStore）。
// - 这台设备打开了哪几个、正看哪一个、每个还没保存的改动，存在本机 localStorage 的 sa-ws：
//   改了没保存就关掉页面，下次打开还在（标签上一个橙点）。
//
// 什么算"没保存的改动"：布局变了（加、关、拖、拆、改比例），或者工作区自己的显示设置变了。换着看几个标签、面板里换了股票
// 不算：那是在用，不是在改布局；地址照样记在本机，保存时一起存。

import { ApiError, request } from "../api.js";
import * as L from "./layout.js";

const SESSION_KEY = "sa-ws";            // 这台设备：{ open: [id…], active: id, live: { id: { rev, saved, layout, args, settings } } }
const LOCAL_KEY = "sa-ws-local";        // 后端没有工作区功能时，工作区本身存这里
export const NAME_MAX = 40;             // 和后端 server/workspace/store.py 同一组数
export const LIMIT = 50;
const CONTROL = /[\u0000-\u001f\u007f]/;

/** 别处先存过（版本号对不上）：current 是别处存的那一份。 */
export class Conflict extends Error {
  constructor(current) {
    super("这个工作区在别处改过了");
    this.current = current;
  }
}

// ------------------------------------------------------------ 存在哪 ----
/** 存在后端（server/workspace/api.py）。 */
export class ServerStore {
  constructor() { this.where = "server"; }
  list() { return request("GET", "/api/workspace/workspaces"); }
  create(body) { return request("POST", "/api/workspace/workspaces", body); }
  update(id, body) { return request("PUT", `/api/workspace/workspaces/${encodeURIComponent(id)}`, body); }
  duplicate(id, body) { return request("POST", `/api/workspace/workspaces/${encodeURIComponent(id)}/duplicate`, body); }
  remove(id) { return request("DELETE", `/api/workspace/workspaces/${encodeURIComponent(id)}`); }
}

/** 名字：空白合成一个，1~40 个字，不能有控制字符（后端 clean_name 同样的规矩）。不合规矩抛出一句话。 */
export function cleanName(value) {
  const name = String(value ?? "").split(/\s+/).filter(Boolean).join(" ");
  if (!name) throw new ApiError("工作区的名字不能是空的", 400);
  if (name.length > NAME_MAX) throw new ApiError(`工作区的名字最多 ${NAME_MAX} 个字`, 400);
  if (CONTROL.test(name)) throw new ApiError("工作区的名字里有控制字符", 400);
  return name;
}

/** 「名字 副本」「名字 副本 2」……；太长时截短前面的名字，后缀留着（后端 _copy_name 同样的算法）。 */
export function copyName(name, taken) {
  for (let n = 1; n < 100; n += 1) {
    const suffix = n === 1 ? " 副本" : ` 副本 ${n}`;
    const cand = name.slice(0, NAME_MAX - suffix.length).trimEnd() + suffix;
    if (!taken.has(cand)) return cand;
  }
  return `${name.slice(0, NAME_MAX - 3).trimEnd()} 副本`;
}

/** 新工作区的名字：工作区 1、工作区 2……挑第一个没用过的。 */
export function freshName(taken) {
  for (let n = 1; ; n += 1) if (!taken.has(`工作区 ${n}`)) return `工作区 ${n}`;
}

const cleanArgs = (args, layout) => {
  const keep = new Set(L.modulesIn(layout));
  const out = {};
  for (const [k, v] of Object.entries(args || {})) if (keep.has(k) && typeof v === "string" && v.length <= 300) out[k] = v;
  return out;
};

/** 存在本机（后端没有工作区功能时）。规矩和后端一样：名字、上限、版本号。 */
export class LocalStore {
  constructor() { this.where = "local"; }
  read() {
    try {
      const v = JSON.parse(localStorage.getItem(LOCAL_KEY) || "[]");
      return Array.isArray(v) ? v.filter((w) => w && typeof w.id === "string" && (w.layout === null || L.parse(w.layout))) : [];
    } catch (e) {
      return [];
    }
  }
  write(items) {
    try { localStorage.setItem(LOCAL_KEY, JSON.stringify(items)); } catch (e) {
      throw new ApiError("这台设备存不了工作区（浏览器不让存本地数据，比如隐私模式）", 0);
    }
  }
  async list() { return { workspaces: this.read(), limit: LIMIT, notice: null }; }
  make(body, items) {
    const layout = body.layout == null ? null : L.parse(body.layout);       // null：空的工作区
    if (body.layout != null && !layout) throw new ApiError("布局的格式不对", 400);
    if (items.length >= LIMIT) throw new ApiError(`最多存 ${LIMIT} 个工作区，先删掉不用的`, 400);
    const now = Date.now() / 1000;
    let id;
    do { id = `w_${Math.random().toString(16).slice(2, 14).padEnd(12, "0")}`; } while (items.some((w) => w.id === id));
    return { id, name: cleanName(body.name), layout, args: cleanArgs(body.args, layout), settings: { ...(body.settings || {}) },
      rev: 1, created_at: now, updated_at: now };
  }
  async create(body) {
    const items = this.read();
    const w = this.make(body, items);
    this.write([...items, w]);
    return w;
  }
  async update(id, body) {
    const items = this.read();
    const i = items.findIndex((w) => w.id === id);
    if (i < 0) throw new ApiError("没有这个工作区（可能已经在别处删掉了）", 404);
    if (body.rev !== items[i].rev) throw new ApiError("这个工作区在别处改过了", 409, { current: items[i] });
    const next = { ...items[i] };
    if (body.name !== undefined) next.name = cleanName(body.name);
    if (body.layout !== undefined) {
      next.layout = body.layout === null ? null : L.parse(body.layout);
      if (body.layout !== null && !next.layout) throw new ApiError("布局的格式不对", 400);
      next.args = cleanArgs(next.args, next.layout);
    }
    if (body.args !== undefined) next.args = cleanArgs(body.args, next.layout);
    if (body.settings !== undefined) next.settings = { ...(body.settings || {}) };
    next.rev += 1;
    next.updated_at = Date.now() / 1000;
    items[i] = next;
    this.write(items);
    return next;
  }
  async duplicate(id, body = {}) {
    const items = this.read();
    const src = items.find((w) => w.id === id);
    if (!src) throw new ApiError("没有这个工作区（可能已经在别处删掉了）", 404);
    const w = this.make({
      name: body.name ?? copyName(src.name, new Set(items.map((x) => x.name))),
      layout: "layout" in body ? body.layout : src.layout, args: "args" in body ? body.args : src.args,
      settings: "settings" in body ? body.settings : src.settings,
    }, items);
    this.write([...items, w]);
    return w;
  }
  async remove(id) {
    const items = this.read();
    if (!items.some((w) => w.id === id)) throw new ApiError("没有这个工作区（可能已经在别处删掉了）", 404);
    this.write(items.filter((w) => w.id !== id));
    return { deleted: id };
  }
}

// ------------------------------------------------------------ 这台设备 ----
const sameSettings = (a, b) => JSON.stringify(sortKeys(a || {})) === JSON.stringify(sortKeys(b || {}));
const sortKeys = (o) => Object.fromEntries(Object.entries(o).sort(([x], [y]) => (x < y ? -1 : x > y ? 1 : 0)));

/** 打开着的一个工作区：存着的那份（saved、rev）和眼前的样子（layout、args、settings）。 */
class Live {
  constructor(saved, mine = null) {
    this.id = saved.id;
    this.name = saved.name;
    this.rev = saved.rev;
    this.saved = { layout: saved.layout, args: saved.args || {}, settings: saved.settings || {} };
    // 本机记着的眼前的样子；null 是面板都关掉了（也要留着，不能当成"没记"）
    this.layout = mine && mine.layout === null ? null : (mine && L.parse(mine.layout)) || L.clone(saved.layout);
    this.args = { ...(saved.args || {}), ...((mine && mine.args) || {}) };
    this.settings = mine && mine.settings ? { ...mine.settings } : { ...(saved.settings || {}) };
  }
  /** 有没有没保存的改动（标签上的橙点、关闭时要不要问）。 */
  get dirty() { return !L.sameLayout(this.layout, this.saved.layout) || !sameSettings(this.settings, this.saved.settings); }
  /** 有没有可以保存的东西：上面那些，加上各面板的地址（看的股票）变了。 */
  get changed() { return this.dirty || !sameSettings(this.args, this.saved.args); }
  /** 存进本机的那一份。 */
  toJSON() { return { rev: this.rev, saved: this.saved, layout: this.layout, args: this.args, settings: this.settings }; }
  /** 换成存着的那份（保存成功后、或者用别处存的那份时）。keepView：各组显示着的标签和面板的地址留着。 */
  adopt(saved, keepView = true) {
    const active = keepView ? new Map(L.groups(this.layout).map((g) => [g.id, g.active])) : new Map();
    this.name = saved.name;
    this.rev = saved.rev;
    this.saved = { layout: saved.layout, args: saved.args || {}, settings: saved.settings || {} };
    let layout = L.clone(saved.layout);
    for (const g of L.groups(layout)) {
      const want = active.get(g.id);
      if (want && g.tabs.includes(want)) layout = L.activate(layout, want);
    }
    this.layout = layout;
    this.args = keepView ? { ...(saved.args || {}), ...cleanArgs(this.args, layout) } : { ...(saved.args || {}) };
    this.settings = { ...(saved.settings || {}) };
  }
}

/** 这台设备上的工作区：打开着哪几个、正看哪一个、各自眼前的样子。改了什么都马上记进本机（sa-ws），保存才写到 store。
 *  onChange(why) 在打开的列表、正看的那个、名字、有没有改动、工作区单独的设置变了时调用，顶栏据此重画、外观据此重定。 */
export class WorkspaceSession {
  constructor(store, { defaultLayout, onChange }) {
    this.store = store;
    this.defaultLayout = defaultLayout;     // () => 新工作区的布局
    this.onChange = onChange || (() => {});
    this.all = [];                          // 存着的全部 [{ id, name, rev, layout, args, settings, … }]
    this.open = [];                         // 打开着的 Live，按标签的顺序
    this.activeId = null;
    this.notice = null;                     // 后端读工作区文件时的说明（文件坏了另存过之类）
    this.limit = LIMIT;
  }

  /** 第一次：读存着的、恢复这台设备上次打开的；一个都没有时建一个（名字「默认」，布局由调用方给）。 */
  async load() {
    const data = await this.store.list();
    this.all = data.workspaces || [];
    this.notice = data.notice || null;
    this.limit = data.limit || LIMIT;
    const mine = this.readSession();
    for (const id of mine.open || []) {
      const saved = this.all.find((w) => w.id === id);
      if (saved && !this.open.some((x) => x.id === id)) this.open.push(this.revive(saved, (mine.live || {})[id]));
    }
    if (!this.open.length && this.all.length) this.open.push(new Live(this.all[0]));
    if (!this.open.length) {
      const w = await this.store.create({ name: "默认", layout: this.defaultLayout() });
      this.all.push(w);
      this.open.push(new Live(w));
    }
    this.activeId = this.open.some((x) => x.id === mine.active) ? mine.active : this.open[0].id;
    this.persist();
  }

  /** 本机记着的那份：存着的版本没变就接着用；别处存过新版本，而这里没改过布局，就换成新的；这里也改过，留着这里的
   *  （带着它原来的版本号，保存时会碰上冲突，由用户决定）。 */
  revive(saved, mine) {
    if (!mine || typeof mine !== "object") return new Live(saved);
    const base = { ...saved, rev: mine.rev, layout: (mine.saved && L.parse(mine.saved.layout)) || saved.layout,
      args: (mine.saved && mine.saved.args) || saved.args, settings: (mine.saved && mine.saved.settings) || saved.settings };
    const live = new Live(base, mine);
    if (mine.rev === saved.rev) return live;
    if (!live.dirty) { live.adopt(saved); return live; }
    return live;
  }

  readSession() {
    try {
      const v = JSON.parse(localStorage.getItem(SESSION_KEY) || "{}");
      return v && typeof v === "object" ? v : {};
    } catch (e) {
      return {};
    }
  }

  persist() {
    const live = Object.fromEntries(this.open.map((x) => [x.id, x.toJSON()]));
    try {
      localStorage.setItem(SESSION_KEY, JSON.stringify({ open: this.open.map((x) => x.id), active: this.activeId, live }));
    } catch (e) { /* 存不了（隐私模式）：这次打开期间照样能用 */ }
  }

  get active() { return this.open.find((x) => x.id === this.activeId) || this.open[0]; }
  get(id) { return this.open.find((x) => x.id === id) || null; }
  /** 存着、但这台设备上没打开的。 */
  closed() { return this.all.filter((w) => !this.open.some((x) => x.id === w.id)); }
  names() { return new Set(this.all.map((w) => w.name)); }

  changed(why) {
    this.persist();
    this.onChange(why);
  }

  // ---- 眼前的样子（只记在本机） ----
  setLayout(layout) {
    const a = this.active;
    const was = a.dirty;
    a.layout = layout;
    a.args = cleanArgs(a.args, layout);
    this.persist();
    if (a.dirty !== was) this.onChange("dirty");
  }

  setArg(moduleId, arg) {
    const a = this.active;
    if (arg === null || arg === undefined || arg === "") delete a.args[moduleId];
    else a.args[moduleId] = String(arg).slice(0, 300);
    this.persist();
  }

  /** 当前工作区单独设的那几项（workspace/settings.js 的 SCOPED）。外观跟着变，所以每次都告诉调用方（"settings"）。 */
  setSettings(settings) {
    const a = this.active;
    a.settings = { ...settings };
    this.persist();
    this.onChange("settings");
  }

  // ---- 打开、换、关 ----
  switchTo(id) {
    if (id === this.activeId) return;
    if (!this.get(id)) {
      const saved = this.all.find((w) => w.id === id);
      if (!saved) return;
      this.open.push(new Live(saved));
    }
    this.activeId = id;
    this.changed("switch");
  }

  /** 关掉（不删除）：从顶栏拿掉，没保存的改动丢掉（要不要先保存由调用方问）。关的是最后一个时，换成别的或新建一个。 */
  async close(id) {
    const i = this.open.findIndex((x) => x.id === id);
    if (i < 0) return;
    this.open.splice(i, 1);
    if (!this.open.length) {
      const other = this.all.find((w) => w.id !== id);
      if (other) this.open.push(new Live(other));
      else {
        const w = await this.store.create({ name: "默认", layout: this.defaultLayout() });
        this.all.push(w);
        this.open.push(new Live(w));
      }
    }
    if (this.activeId === id) this.activeId = this.open[Math.min(i, this.open.length - 1)].id;
    this.changed("close");
  }

  /** 新建一个并打开。layout 不给是空的（Talyx 的新工作区也是空的，从"添加模块"开始）。 */
  async create(name = null, layout = null) {
    const w = await this.store.create({ name: name || freshName(this.names()), layout });
    this.all.push(w);
    this.open.push(new Live(w));
    this.activeId = w.id;
    this.changed("create");
    return w;
  }

  // ---- 写到 store ----
  /** 保存眼前的样子。别处先存过时抛 Conflict（带着别处那份）。 */
  async save(id = this.activeId) {
    const a = this.get(id);
    if (!a) return null;
    const sent = a.layout;
    try {
      const w = await this.store.update(id, { rev: a.rev, layout: a.layout, args: a.args, settings: a.settings });
      this.remember(w);
      if (a.layout === sent) a.adopt(w);
      else {                        // 等回音的时候又改了布局：存好的记下，眼前的新改动留着
        a.name = w.name;
        a.rev = w.rev;
        a.saved = { layout: w.layout, args: w.args || {}, settings: w.settings || {} };
      }
      this.changed("save");
      return w;
    } catch (e) {
      throw this.translate(e, id);
    }
  }

  /** 冲突时选"用我这边的"：照别处那份的版本号再存一次。 */
  async overwrite(id, current) {
    const a = this.get(id);
    if (!a) return null;
    a.rev = current.rev;
    return this.save(id);
  }

  /** 冲突时选"用那边的"：眼前的换成别处存的那份。 */
  takeTheirs(id, current) {
    const a = this.get(id);
    if (!a) return;
    this.remember(current);
    a.adopt(current, false);
    this.changed("theirs");
  }

  /** 改名只动名字，不会盖掉别处存的布局：别处先存过（版本号对不上）就照那边的版本号再改一次。这时这里没保存的改动
   *  还按原来的版本号算，保存时照样会问用哪一份；这里没改过的，换成那边存的样子。 */
  async rename(id, name) {
    const a = this.get(id);
    const saved = this.all.find((w) => w.id === id);
    if (!saved) return null;
    const clean = cleanName(name);
    let w;
    let behind = false;
    try {
      w = await this.store.update(id, { rev: a ? a.rev : saved.rev, name: clean });
    } catch (e) {
      const t = this.translate(e, id);
      if (!(t instanceof Conflict)) throw t;
      behind = true;
      try {
        w = await this.store.update(id, { rev: t.current.rev, name: clean });
      } catch (e2) {
        throw this.translate(e2, id);
      }
    }
    this.remember(w);
    if (a && !behind) {             // 存着的布局没变，只是名字和版本号：眼前没保存的改动照样留着
      a.name = w.name;
      a.rev = w.rev;
      a.saved = { layout: w.layout, args: w.args || {}, settings: w.settings || {} };
    } else if (a && !a.dirty) a.adopt(w);
    else if (a) a.name = w.name;
    this.changed("rename");
    return w;
  }

  /** 创建副本（照眼前的样子：有没保存的改动也一起带过去）并打开它。 */
  async duplicate(id) {
    const a = this.get(id);
    const body = a ? { layout: a.layout, args: a.args, settings: a.settings } : {};
    const w = await this.store.duplicate(id, body);
    this.all.push(w);
    const i = this.open.findIndex((x) => x.id === id);
    this.open.splice(i < 0 ? this.open.length : i + 1, 0, new Live(w));
    this.activeId = w.id;
    this.changed("duplicate");
    return w;
  }

  /** 删除（存着的那份也删掉）。 */
  async remove(id) {
    try {
      await this.store.remove(id);
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 404)) throw e;      // 别处已经删了：这里照样收起来
    }
    this.all = this.all.filter((w) => w.id !== id);
    await this.close(id);
  }

  /** 后端最新的那份记进 all。 */
  remember(w) {
    const i = this.all.findIndex((x) => x.id === w.id);
    if (i < 0) this.all.push(w); else this.all[i] = w;
  }

  /** 后端的错误换成这里的：409 → Conflict；404（别处删掉了）→ 一句话。 */
  translate(e, id) {
    if (e instanceof ApiError && e.status === 409 && e.data && e.data.current) {
      this.remember(e.data.current);
      return new Conflict(e.data.current);
    }
    if (e instanceof ApiError && e.status === 404) {
      this.all = this.all.filter((w) => w.id !== id);
      return new ApiError("这个工作区已经在别处删掉了：要留着眼前的样子，用「创建副本」另存一份", 404);
    }
    return e;
  }

  /** 重新读一遍存着的列表（"+" 菜单打开时：别的设备可能新建、删除、改名过）。打开着的不动。 */
  async refresh() {
    try {
      const data = await this.store.list();
      this.all = data.workspaces || [];
      for (const a of this.open) {
        const w = this.all.find((x) => x.id === a.id);
        if (w && w.name !== a.name && w.rev === a.rev) a.name = w.name;
      }
      this.onChange("refresh");
    } catch (e) { /* 读不到就用手上的 */ }
  }
}
