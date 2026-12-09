// 三栏共用的小件。标签、来源、结果的名字和说明都取后端（GET /api/tools 的 labels，server/agent_api/catalog.py 的 labels()），
// 页面上不另写一份；这里只管怎么画。

import { h } from "../ui.js";

/** labels 里某一类（effects / access / origins / states）按 id 查，得 {id, name, note}；查不到时名字就用 id。 */
export function label(labels, kind, id) {
  const hit = ((labels && labels[kind]) || []).find((x) => x.id === id);
  return hit || { id, name: id, note: "" };
}

/** 副作用标签：一律中性色（颜色留给「外部 AI 能不能直接调」那一个标签，一个工具只有一处琥珀）。鼠标放上去是说明。 */
export function effectTag(labels, id) {
  const l = label(labels, "effects", id);
  return h("span", { class: "tag", title: l.note || null }, l.name);
}

/** 外部 AI 能不能直接调：直接能调 = 中性色加深一档；调用前要批准 = 琥珀（留意）；不对外 = 中性色。和设置页一样。 */
export function accessTag(labels, id) {
  const l = label(labels, "access", id);
  return h("span", { class: `tag${{ open: " tag-ok", approval: " tag-watch" }[id] || ""}`, title: l.note || null }, l.name);
}

/** 一次调用的结果：成功、没执行用第二级文字（没执行的原因写在结果摘要里）；出错用琥珀（留意），和设置页一样。 */
export function stateText(labels, id) {
  const l = label(labels, "states", id);
  return h("span", { class: `tc-state is-${id}`, title: l.note || null }, l.name);
}

/** 一条记录的结果：12-09 以前的后端没有 state，按 ok 推。 */
export const stateOf = (row) => row.state || (row.ok ? "ok" : "error");

/** 「助手调」「外部 AI 调」：谁调的接一个「调」字。名字以西文、数字结尾时中间空一格（中文和西文之间留空格）。 */
export function whoCalled(labels, origin) {
  const name = label(labels, "origins", origin).name;
  return `${name}${/[A-Za-z0-9]$/.test(name) ? " " : ""}调`;
}

/** 外部 AI 的客户端是请求的 User-Agent（比如 claude-code/2.1.0 (cli)）：列表里只放第一段，全文在鼠标提示和展开的详情里。 */
export function shortClient(ua) {
  const first = String(ua || "").trim().split(/\s+/)[0] || "";
  return first.length > 32 ? `${first.slice(0, 31)}…` : first;
}

const pad = (n) => String(n).padStart(2, "0");

export function parseAt(iso) {
  const t = Date.parse(iso);
  return Number.isFinite(t) ? new Date(t) : null;
}

export const dayKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
export const clock = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
const WEEK = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

/** 按天分组的小标题：今天、昨天写出来，再往前写日期和星期（记录只留 30 天，不用写年份）。 */
export function dayLabel(d, now = new Date()) {
  const md = `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
  if (dayKey(d) === dayKey(now)) return `今天 · ${md}`;
  const y = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (dayKey(d) === dayKey(y)) return `昨天 · ${md}`;
  return `${md} · ${WEEK[d.getDay()]}`;
}

export const fullTime = (d) => `${dayKey(d)} ${clock(d)}`;

/** 用时：1 秒以内写毫秒，再长写到 0.1 秒。 */
export function fmtMs(ms) {
  if (!Number.isFinite(ms)) return "";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} 秒`;
}

export const catalogHref = (name) => `#/tools/catalog/${encodeURIComponent(name)}`;
export const callsHref = (name) => (name ? `#/tools/calls/${encodeURIComponent(name)}` : "#/tools/calls");

/** 面板：头上一行（标题、一句说明、右边的工具），下面是内容。和研究页的面板一个样子。 */
export function panel({ title, aside = null, tools = [], cls = "" }, ...body) {
  return h("section", { class: `panel tc-panel${cls ? ` ${cls}` : ""}` },
    title || aside || tools.length ? h("div", { class: "tc-panel-head" },
      title ? h("h2", {}, title) : null,
      aside ? h("p", { class: "tc-aside" }, aside) : null,
      tools.length ? h("div", { class: "tc-tools" }, ...tools) : null) : null,
    h("div", { class: "tc-panel-body" }, ...body));
}
