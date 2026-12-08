// 工作区的布局树（方案 8.5）：只有数据、没有页面元素，dock.js 照它画。和后端 server/workspace/store.py 的格式一样：
//   { type: "split", dir: "row" | "col", sizes: [比例…], children: [节点…] }   左右分（row）或上下分（col）
//   { type: "group", id: "g1", tabs: [模块 id…], active: 模块 id }             一组标签，显示其中一个
// 同一个模块在整个布局里只出现一次（页面对象只有一个）。所有操作都返回一棵新树，不改传进来的那棵。
//
// 做法照 TalyxTerminal（Apache-2.0）用户手册"面板"一节：拖动标签停到另一面板旁边、拆分区域或并入一组标签；
// 标签菜单有关闭、关闭其他、最大化、还原、在此添加模块。它用的是 dockview 库，这里不加第三方库，自己写。

export const MIN_SIZE = 0.05;           // 一块最少占 5%（后端同一个数）
export const MAX_GROUPS = 16;
export const MAX_DEPTH = 6;
export const MAX_TABS = 30;
const EDGE = { left: ["row", 0], right: ["row", 1], top: ["col", 0], bottom: ["col", 1] };

export const clone = (node) => (node ? JSON.parse(JSON.stringify(node)) : null);

/** 一组 / 一个面板组成的最简单的布局。 */
export function defaultLayout(modules) {
  return { type: "group", id: "g1", tabs: [...modules], active: modules[0] };
}

/** 所有的组，从左上到右下。 */
export function groups(node) {
  if (!node) return [];
  return node.type === "group" ? [node] : node.children.flatMap(groups);
}

export const modulesIn = (node) => groups(node).flatMap((g) => g.tabs);
export const groupOf = (node, moduleId) => groups(node).find((g) => g.tabs.includes(moduleId)) || null;
export const findGroup = (node, gid) => groups(node).find((g) => g.id === gid) || null;

function depthOf(node) {
  return !node || node.type === "group" ? 1 : 1 + Math.max(...node.children.map(depthOf));
}

export function newGroupId(node) {
  const taken = new Set(groups(node).map((g) => g.id));
  let n = taken.size + 1;
  while (taken.has(`g${n}`)) n += 1;
  return `g${n}`;
}

/** 比例归一，每块至少 MIN_SIZE。 */
export function normalize(sizes) {
  const total = sizes.reduce((a, b) => a + b, 0) || 1;
  let out = sizes.map((s) => s / total);
  for (let k = 0; k < out.length; k += 1) {
    const small = out.map((s, i) => (s < MIN_SIZE ? i : -1)).filter((i) => i >= 0);
    if (!small.length) break;
    const lift = small.reduce((a, i) => a + (MIN_SIZE - out[i]), 0);
    const room = out.reduce((a, s) => a + (s > MIN_SIZE ? s - MIN_SIZE : 0), 0);
    out = out.map((s, i) => (small.includes(i) ? MIN_SIZE : s > MIN_SIZE && room ? s - (lift * (s - MIN_SIZE)) / room : s));
  }
  return out;
}

/** 整理：去掉空的组、只剩一块的拆分、和上一层同方向的拆分并进上一层（树保持扁平），比例归一。
 *  认不出的模块 id 留着（用户装的模块可能还没装回来），由页面在那个面板里说明。 */
export function tidy(node) {
  if (!node) return null;
  if (node.type === "group") {
    const tabs = [...new Set(node.tabs)];
    if (!tabs.length) return null;
    return { type: "group", id: node.id, tabs, active: tabs.includes(node.active) ? node.active : tabs[0] };
  }
  const kids = [];
  const sizes = [];
  node.children.forEach((c, i) => {
    const t = tidy(c);
    if (!t) return;
    const s = node.sizes[i] ?? 1 / node.children.length;
    if (t.type === "split" && t.dir === node.dir) {          // 同方向的并上来：按它在这一块里占的比例分
      t.children.forEach((cc, j) => { kids.push(cc); sizes.push(s * t.sizes[j]); });
    } else {
      kids.push(t);
      sizes.push(s);
    }
  });
  if (!kids.length) return null;
  if (kids.length === 1) return kids[0];
  return { type: "split", dir: node.dir, sizes: normalize(sizes), children: kids };
}

/** 改一组：fn 拿到这一组的副本，返回改过的（或 null 表示删掉这一组）。 */
function mapGroups(node, fn) {
  if (!node) return null;
  if (node.type === "group") return fn({ ...node, tabs: [...node.tabs] });
  return { ...node, sizes: [...node.sizes], children: node.children.map((c) => mapGroups(c, fn)).filter(Boolean) };
}

/** 把模块从布局里拿掉（关闭面板）。 */
export function removeTab(node, moduleId) {
  return tidy(mapGroups(node, (g) => {
    if (!g.tabs.includes(moduleId)) return g;
    const i = g.tabs.indexOf(moduleId);
    g.tabs.splice(i, 1);
    if (g.active === moduleId) g.active = g.tabs[Math.min(i, g.tabs.length - 1)];
    return g.tabs.length ? g : null;
  }));
}

/** 只留这一个面板所在组里的它（关闭其他面板：Talyx 的"关闭其他"关的是同一组里的其他标签）。 */
export function closeOthers(node, moduleId) {
  return tidy(mapGroups(node, (g) => (g.tabs.includes(moduleId) ? { ...g, tabs: [moduleId], active: moduleId } : g)));
}

/** 把一组里显示的换成 moduleId。 */
export function activate(node, moduleId) {
  return mapGroups(node, (g) => (g.tabs.includes(moduleId) ? { ...g, active: moduleId } : g));
}

/** 放进 gid 那一组（index 是插在第几个标签前面，不给就放最后），并显示它。原来在别处的先拿掉。 */
export function addTab(node, gid, moduleId, index = null) {
  if (!node) return defaultLayout([moduleId]);
  const target = findGroup(node, gid) || groups(node)[0];
  const from = groupOf(node, moduleId);
  if (target.tabs.length >= MAX_TABS && (!from || from.id !== target.id)) return node;
  let at = index;
  if (from && from.id === target.id && at !== null) {      // 同一组里挪位置：拿掉以后后面的标签往前移了一格
    const old = from.tabs.indexOf(moduleId);
    if (old < at) at -= 1;
  }
  const without = from ? removeTab(node, moduleId) : node;
  if (!without) return defaultLayout([moduleId]);
  const still = findGroup(without, target.id) ? target.id : groups(without)[0].id;
  return mapGroups(without, (g) => {
    if (g.id !== still) return g;
    const i = at === null ? g.tabs.length : Math.max(0, Math.min(at, g.tabs.length));
    g.tabs.splice(i, 0, moduleId);
    g.active = moduleId;
    return g;
  });
}

/** 能不能把 moduleId 停到 gid 那一组的 zone 那一边（拆出新的一组）：自己一个人的组拆不出东西；拆完超过
 *  层数、组数的上限也不行（后端同样的上限）。 */
export function canSplit(node, moduleId, gid, zone = "right") {
  return dock(node, moduleId, gid, zone) !== node;
}

/** 拖到 gid 那一组的哪里：zone 是 center（并进这一组）或 left / right / top / bottom（拆开，放在那一边）。
 *  做不了的（见 canSplit）原样返回传进来的那棵树。 */
export function dock(node, moduleId, gid, zone, index = null) {
  if (zone === "center") return addTab(node, gid, moduleId, index);
  if (!EDGE[zone]) return node;
  const from = groupOf(node, moduleId);
  if (from && from.id === gid && from.tabs.length === 1) return node;
  const [dir, side] = EDGE[zone];
  const without = from ? removeTab(node, moduleId) : node;
  if (!without || !findGroup(without, gid)) return node;
  const fresh = { type: "group", id: newGroupId(without), tabs: [moduleId], active: moduleId };
  const place = (n) => {
    if (n.type === "group") {
      if (n.id !== gid) return n;
      const pair = side === 0 ? [fresh, n] : [n, fresh];
      return { type: "split", dir, sizes: [0.5, 0.5], children: pair };
    }
    // 目标是这一层拆分的直接子项、而且方向一样：并排插进来，分走它一半，不再套一层
    const i = n.children.findIndex((c) => c.type === "group" && c.id === gid);
    if (i >= 0 && n.dir === dir) {
      const kids = [...n.children];
      const sizes = [...n.sizes];
      const half = sizes[i] / 2;
      sizes.splice(i, 1, half, half);
      kids.splice(side === 0 ? i : i + 1, 0, fresh);
      return { ...n, sizes, children: kids };
    }
    return { ...n, children: n.children.map(place) };
  };
  const out = tidy(place(without));
  return depthOf(out) > MAX_DEPTH || groups(out).length > MAX_GROUPS ? node : out;
}

/** 改一层拆分的比例：path 是从根往下每层第几个子项。 */
export function setSizes(node, path, sizes) {
  if (!path.length) return node.type === "split" ? { ...node, sizes: normalize(sizes) } : node;
  const [i, ...rest] = path;
  const kids = [...node.children];
  kids[i] = setSizes(kids[i], rest, sizes);
  return { ...node, children: kids };
}

export function nodeAt(node, path) {
  return path.reduce((n, i) => (n && n.children ? n.children[i] : null), node);
}

/** 两棵布局一样不一样（判断有没有没保存的改动）。比例差不到千分之一算一样（拖动分隔线的取整误差不算改动）；
 *  每组显示着哪个标签不算（换着看几个标签是在用，不是在改布局，不该让工作区一直挂着"没保存"）。 */
export function sameLayout(a, b) {
  if (!a || !b) return a === b;
  if (a.type !== b.type) return false;
  if (a.type === "group") return a.id === b.id && a.tabs.join() === b.tabs.join();
  return a.dir === b.dir && a.children.length === b.children.length
    && a.sizes.every((s, i) => Math.abs(s - b.sizes[i]) < 1e-3) && a.children.every((c, i) => sameLayout(c, b.children[i]));
}

/** 读进来的布局（本机存的、后端给的）先过一遍：格式不对就当没有。 */
export function parse(raw) {
  const ok = (n, depth) => {
    if (!n || typeof n !== "object" || depth > MAX_DEPTH) return false;
    if (n.type === "group") return typeof n.id === "string" && Array.isArray(n.tabs) && n.tabs.length > 0
      && n.tabs.every((t) => typeof t === "string" && /^[a-z][a-z0-9_]{0,39}$/.test(t));
    if (n.type === "split") return (n.dir === "row" || n.dir === "col") && Array.isArray(n.children) && n.children.length >= 2
      && Array.isArray(n.sizes) && n.sizes.length === n.children.length && n.sizes.every((s) => Number.isFinite(s) && s > 0)
      && n.children.every((c) => ok(c, depth + 1));
    return false;
  };
  if (!ok(raw, 1)) return null;
  // 同一个模块出现两次：留第一次的
  const seen = new Set();
  return tidy(mapGroups(clone(raw), (g) => {
    g.tabs = g.tabs.filter((t) => (seen.has(t) ? false : (seen.add(t), true)));
    return g.tabs.length ? g : null;
  }));
}
