// 助手设置页（js/agent/view.js 和它的各栏）共用的小件：分组卡片、一行一项、输入框、两步删除、等按钮做完、
// 定时规则的编辑、运行记录的一行。
// 样子照「设置」页（app.css 的 .set-group / .set-row / .panel / .set-notes），新加的样式在 agent.css「设置页」那一段。

import { fmtAgo, h, icon, openSheet, toast } from "../ui.js";

export const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];
export const WORKDAYS = [0, 1, 2, 3, 4];

/** 一组：小标题（右边可以放一个按钮）+ 一张卡片，卡片里一行一项。 */
export function group(title, opts, ...rows) {
  const { action = null, hint = null, id = null } = opts || {};
  return h("div", { class: "set-group ag-group", id },
    action ? h("div", { class: "set-group-head" }, h("h2", {}, title), action) : h("h2", {}, title),
    hint ? h("p", { class: "hint" }, hint) : null,
    h("div", { class: "panel" }, ...rows));
}

/** 一行：左边是名字和一句说明（可以是节点），右边是状态和按钮。 */
export function row(label, sub, ...right) {
  return h("div", { class: "set-row" },
    h("div", { class: "label" }, label, sub ? h("small", {}, sub) : null), ...right);
}

/** 卡片里没有东西时的那一行：说清这里会放什么、怎么加。 */
export function emptyRow(text) {
  return h("div", { class: "set-row ag-empty" }, h("p", { class: "hint" }, text));
}

/** 卡片底下的几条说明（口径、局限、没验证过的）。 */
export function notes(list) {
  const items = (list || []).filter(Boolean);
  return items.length ? h("ul", { class: "set-notes" }, ...items.map((t) => h("li", {}, t))) : null;
}

/** 有颜色的状态点 + 文字（接上了是实心点，同设置页的 .state）。 */
export function state(text, on) {
  return h("span", { class: "state", dataset: { on: String(Boolean(on)) } }, text);
}

/** 按钮按下后等它做完：期间变灰；出错弹一条说明。返回 fn 的结果，出错返回 undefined。 */
export async function busy(btn, fn, okText) {
  if (btn) btn.disabled = true;
  try {
    const out = await fn();
    if (okText) toast(typeof okText === "function" ? okText(out) : okText);
    return out;
  } catch (e) {
    toast(`没做成：${e.message}`);
    return undefined;
  } finally {
    if (btn && btn.isConnected) btn.disabled = false;
  }
}

/** 删除这类回不了头的：第一下变成「再点一下…」，3 秒内再点才做（同运行环境页「关掉运行环境」）。 */
export function twoStep(label, armed, fn, cls = "btn btn-quiet btn-small") {
  const btn = h("button", { class: cls, type: "button" }, label);
  let timer = 0;
  btn.addEventListener("click", async () => {
    if (btn.dataset.armed !== "1") {
      btn.dataset.armed = "1";
      btn.textContent = armed;
      timer = setTimeout(() => { if (btn.isConnected) { btn.dataset.armed = ""; btn.textContent = label; } }, 3000);
      return;
    }
    clearTimeout(timer);
    btn.dataset.armed = "";
    btn.textContent = label;
    await busy(btn, fn);
  });
  return btn;
}

/** 开关：一个勾选框。改了马上存；没存成就退回去。 */
export function toggle(on, label, save) {
  const box = h("input", { type: "checkbox", checked: Boolean(on) });
  box.addEventListener("change", async () => {
    box.disabled = true;
    try {
      await save(box.checked);
    } catch (e) {
      box.checked = !box.checked;
      toast(`没改成：${e.message}`);
    }
    if (box.isConnected) box.disabled = false;
  });
  return h("label", { class: "check ag-toggle" }, box, label);
}

export function input(value = "", attrs = {}) {
  const el = h("input", { class: "input", type: "text", ...attrs });
  el.value = value ?? "";
  return el;
}

export function textarea(value = "", attrs = {}) {
  const el = h("textarea", { class: "textarea", ...attrs });
  el.value = value ?? "";
  return el;
}

export function select(options, value, attrs = {}) {
  const el = h("select", { class: "select", ...attrs }, ...options.map(([v, t]) => h("option", { value: v }, t)));
  el.value = value ?? "";
  return el;
}

/** 表单里的一项：上面是名字，下面是控件和一句说明。 */
export function field(label, control, help) {
  return h("label", { class: "field ag-field" }, h("span", {}, label), control, help ? h("small", { class: "ag-help" }, help) : null);
}

/** 浮层里的表单：字段、出错的那一句（留着，不自己消失）、保存和取消。onSave 返回 true 就关浮层。 */
export function sheetForm(title, fields, onSave, saveLabel = "保存") {
  const msg = h("p", { class: "form-msg error ag-form-msg", role: "alert", hidden: true });
  const save = h("button", { class: "btn btn-primary btn-small", type: "submit" }, saveLabel);
  const cancel = h("button", { class: "btn btn-quiet btn-small", type: "button" }, "取消");
  const form = h("form", { class: "ag-sheet-form", novalidate: true }, ...fields, msg, h("div", { class: "ag-actions" }, save, cancel));
  const close = openSheet(title, form);
  cancel.addEventListener("click", () => close());
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    save.disabled = true;
    msg.hidden = true;
    try {
      if (await onSave()) close();
    } catch (ex) {
      msg.textContent = ex.message;
      msg.hidden = false;
    }
    if (save.isConnected) save.disabled = false;
  });
  const first = form.querySelector("input:not([type=checkbox]), textarea, select");
  if (first) setTimeout(() => first.focus(), 60);
  return close;
}

/** 表单里自己查出来的错（不用去问后端）：抛出去，sheetForm 会把它写在保存按钮上面。 */
export function invalid(text) {
  throw new Error(text);
}

// ---------------------------------------------------------------- 定时 ----
/** 定时规则的编辑：一条一行（每天几点 / 每隔几分钟 + 从几点到几点），下面「加一个时间」，最多 8 条（后端的上限）。
 *  value() 给后端要的规则列表：{kind: "daily", time, weekdays} 或 {kind: "interval", minutes, start, end, weekdays}，
 *  weekdays 0 是周一，时间都是北京时间（bots.clean_rule）。 */
export function scheduleEditor(rules, minMinutes, emptyText) {
  const list = h("div", { class: "ag-scheds" });
  const add = h("button", { class: "text-btn ag-add", type: "button" }, icon("plus"), "加一个时间");
  const empty = h("p", { class: "ag-help" }, emptyText);
  const sync = () => {
    empty.hidden = list.children.length > 0;
    add.disabled = list.children.length >= 8;
  };
  add.addEventListener("click", () => {
    const r = ruleRow(null, minMinutes, () => { r.remove(); sync(); });
    list.append(r);
    sync();
    r.querySelector("select").focus();
  });
  for (const rule of rules || []) {
    const r = ruleRow(rule, minMinutes, () => { r.remove(); sync(); });
    list.append(r);
  }
  sync();
  return {
    el: h("div", { class: "ag-sched-edit" }, list, empty, add),
    value: () => [...list.children].map((c) => c.readRule()),
  };
}

function ruleRow(rule, minMinutes, onRemove) {
  const r = rule || { kind: "daily", time: "15:40", weekdays: WORKDAYS };
  const kind = select([["daily", "每天"], ["interval", "每隔"]], r.kind, { "aria-label": "怎么定时" });
  const time = input(r.time || "15:40", { type: "time", "aria-label": "几点（北京时间）" });
  const minutes = input(String(r.minutes || Math.max(minMinutes, 30)),
    { type: "number", min: String(minMinutes), max: "1440", step: "1", inputmode: "numeric", "aria-label": "每隔几分钟" });
  const start = input(r.start || "09:30", { type: "time", "aria-label": "从几点" });
  const end = input(r.end || "15:00", { type: "time", "aria-label": "到几点" });
  const days = new Set(r.weekdays || [0, 1, 2, 3, 4, 5, 6]);
  const dayBtns = WEEKDAYS.map((t, i) => {
    const b = h("button", { class: "chip ag-day", type: "button", "aria-pressed": String(days.has(i)), "aria-label": `周${t}` }, t);
    b.addEventListener("click", () => {
      if (days.has(i)) days.delete(i); else days.add(i);
      b.setAttribute("aria-pressed", String(days.has(i)));
    });
    return b;
  });
  const daily = h("span", { class: "ag-sched-part" }, time);
  const interval = h("span", { class: "ag-sched-part" }, minutes, h("span", {}, "分钟，从"), start, h("span", {}, "到"), end);
  const show = () => { daily.hidden = kind.value !== "daily"; interval.hidden = kind.value !== "interval"; };
  kind.addEventListener("change", show);
  show();
  const remove = h("button", { class: "icon-btn ag-sched-x", type: "button", "aria-label": "去掉这个时间", title: "去掉这个时间",
    onClick: onRemove }, icon("close"));
  const el = h("div", { class: "ag-sched" },
    h("div", { class: "ag-sched-when" }, kind, daily, interval),
    h("div", { class: "chips ag-days", role: "group", "aria-label": "哪几天" }, ...dayBtns), remove);
  el.readRule = () => {
    const weekdays = [...days].sort((a, b) => a - b);
    if (!weekdays.length) invalid("每个时间至少要选一天");
    if (kind.value === "daily") {
      if (!time.value) invalid("填上几点");
      return { kind: "daily", time: time.value, weekdays };
    }
    const n = Number(minutes.value);
    if (!Number.isInteger(n) || n < minMinutes || n > 1440) invalid(`每隔几分钟要填 ${minMinutes} 到 1440 之间的整数`);
    if (!start.value || !end.value || start.value >= end.value) invalid("「从几点」要早于「到几点」");
    return { kind: "interval", minutes: n, start: start.value, end: end.value, weekdays };
  };
  return el;
}

/** 定时的说法：「周一到周五 08:45（北京时间）· 下一次 12-10 08:45」。 */
export function scheduleText(schedules, enabled = true) {
  if (!schedules || !schedules.length) return "没有定时";
  const next = schedules.map((s) => s.next_due).filter(Boolean).sort((a, b) => a - b)[0];
  const rules = schedules.map((s) => s.text).join("；");
  return enabled && next ? `${rules} · 下一次 ${stamp(next)}` : rules;
}

/** 北京时间的「12-10 08:45」（后端存的是时间戳，定时也按北京时间说）。 */
export function stamp(ts) {
  const d = new Date((ts + 8 * 3600) * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
}

// ------------------------------------------------------------ 运行记录 ----
const RUN_TONE = { failed: "watch", stopped: "watch", skipped: "", done: "ok", running: "ok", merged: "" };

/** 一次运行：谁、为什么醒、结果、什么时候；点结论那一行打开它那段对话（Bot、群组有对话，定时任务没有）。 */
export function runLine(run, openConversation) {
  const tone = RUN_TONE[run.state] || "";
  const first = String(run.result || "").split("\n").find((t) => t.trim()) || "";
  const when = run.finished_at || run.started_at;
  const head = h("div", { class: "ag-run-head" },
    h("span", { class: `tag${tone ? ` tag-${tone}` : ""}` }, run.state_text || run.state),
    h("b", {}, run.owner_name || ""),
    h("span", { class: "ag-dim" }, [run.cause, run.detail].filter(Boolean).join("·")),
    h("time", { class: "ag-run-time", title: when ? stamp(when) : "" }, when ? fmtAgo(when) : ""));
  const body = first ? h("p", { class: "ag-run-text" }, first.length > 160 ? `${first.slice(0, 160)}…` : first) : null;
  if (run.conversation_id && openConversation) {
    return h("button", { class: "ag-run ag-run-link", type: "button", title: "打开这次运行的对话",
      onClick: () => openConversation(run.conversation_id) }, head, body);
  }
  return h("div", { class: "ag-run" }, head, body);
}

/** 打开某段对话（Bot 的对话、运行记录）：发给对话面板（views/chat.js 接这个事件），不经 main.js。 */
export function openConversation(id) {
  window.dispatchEvent(new CustomEvent("agent:open-conversation", { detail: { id } }));
}

/** 钱数：「12.30 元」「0.05 美元」；没填价格的记成「—」。 */
export function money(value, currency) {
  if (value === null || value === undefined) return "—";
  const unit = currency === "USD" ? "美元" : "元";
  const v = Number(value);
  return `${v >= 100 ? v.toFixed(0) : v >= 1 ? v.toFixed(2) : v.toFixed(v ? 3 : 2)} ${unit}`;
}

/** token 数：12,300 / 1.2 万 / 3.4 亿。 */
export function tokens(n) {
  const v = Number(n) || 0;
  if (v >= 1e8) return `${(v / 1e8).toFixed(1)} 亿`;
  if (v >= 1e4) return `${(v / 1e4).toFixed(1)} 万`;
  return v.toLocaleString("zh-CN");
}
