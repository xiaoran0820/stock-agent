// 助手设置的「Bot」「定时任务」两栏（#/agent/bots、#/agent/tasks）。后端是 server/agent/bots.py（docs/tx-agent-notes.md 第 10 节）。
// Bot：按你写的职责定时醒来（或在图表警报触发时醒来），在它自己那段对话里做事，要先问的操作照样出批准卡片；用模型。
// 群组：几个 Bot 按角色（出信号、看风险、复核、整理执行清单）排好，一起醒来。
// 定时任务：到点调一个只读工具，把结果发到一个通知渠道；不用模型，没接 AI 也能用。
// 每一项先说它现在的样子（定时、下一次、本月花了多少、最近一次的结果），「现在跑一次」「改」在右边，删除要点两下。

import { h, icon, openMenu, toast } from "../ui.js";
import { agentApi } from "./api.js";
import {
  busy, emptyRow, field, group, input, invalid, money, notes, openConversation, runLine, scheduleEditor, scheduleText, select,
  sheetForm, textarea, toggle,
} from "./forms.js";

// ---------------------------------------------------------------- Bot ----
export async function botsPage(view) {
  const [meta, bots, groups, runs] = await Promise.all([agentApi.botsMeta(), agentApi.bots(), agentApi.groups(),
    agentApi.runs({ limit: 20 })]);
  view.botsMeta = meta;
  const sections = [];
  if (!meta.connected) {
    sections.push(h("div", { class: "notice-box ag-notice" }, "Bot 要用模型：先在「设置 → AI 接口」接入。没接入时到点不会跑，运行记录里记成「没运行」。",
      h("a", { class: "btn btn-line btn-small", href: "#/settings" }, "去接入")));
  }
  const newBot = h("button", { class: "btn btn-small", type: "button", onClick: () => editBot(view, meta, null) }, icon("plus"), "新建 Bot");
  sections.push(group("Bot", { action: newBot },
    ...(bots.bots.length ? bots.bots.map((b) => botRow(view, meta, b))
      : [emptyRow("还没有 Bot。新建时可以从「盘前简报」「收盘复盘」「每周回顾」「警报解读」改起，也可以从空白写。")])));

  const newGroup = h("button", { class: "btn btn-small", type: "button", disabled: !bots.bots.length,
    title: bots.bots.length ? null : "先建一个 Bot", onClick: () => editGroup(view, meta, bots.bots, null) }, icon("plus"), "新建群组");
  sections.push(group("群组", { action: newGroup, hint: "几个 Bot 按角色排好一起醒来：先出信号，再看风险、复核，最后整理执行清单（只整理、发通知，不下单）。" },
    ...(groups.groups.length ? groups.groups.map((g) => groupRow(view, meta, bots.bots, g))
      : [emptyRow(bots.bots.length ? "还没有群组。" : "先建一个 Bot，才能把它放进群组。")])));

  sections.push(runsGroup(runs.runs.filter((r) => r.owner_kind !== "task"), "Bot 和群组还没有跑过。"));
  sections.push(h("div", { class: "set-group" }, h("div", { class: "panel" }, notes(meta.notes))));
  return h("div", { class: "ag-tab" }, ...sections);
}

function botRow(view, meta, b) {
  const spent = b.budget !== null && b.budget !== undefined
    ? `本月 ${money(b.spent, b.currency)} / 预算 ${money(b.budget, b.currency)}` : `本月 ${money(b.spent, b.currency)}`;
  const wake = (b.triggers || []).length ? "图表警报触发时醒来" : "";
  const last = (b.runs || [])[0];
  const level = (meta.levels || view.meta.levels || []).find((l) => l.id === b.permission);
  const when = [(b.schedules || []).length ? scheduleText(b.schedules, b.enabled) : "", wake].filter(Boolean).join(" · ");
  const sub = h("span", { class: "ag-lines" },
    h("span", {}, when || "没有定时，也不被事件叫醒"),
    h("span", {}, [b.busy ? "正在跑" : last ? `最近一次${last.state_text}` : "还没跑过", spent, level ? `权限「${level.label}」` : ""].filter(Boolean).join(" · ")));
  const run = h("button", { class: "btn btn-small", type: "button", disabled: b.busy || !meta.connected,
    title: !meta.connected ? "先接入 AI" : b.busy ? "正在跑" : null }, b.busy ? "正在跑" : "现在跑一次");
  run.addEventListener("click", () => busy(run, async () => {
    await agentApi.runBot(b.id);
    toast(`「${b.name}」开始跑了，结果在它的对话里`);
    view.refresh();
  }));
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${b.name}」的更多操作`, "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "打开它的对话", icon: "chat", onClick: () => openConversation(b.conversation_id) },
    { label: "改", icon: "pencil", onClick: () => editBot(view, meta, b) },
    { separator: true },
    { label: "删除这个 Bot", icon: "trash", confirm: "再点一下删除（它的对话留着）",
      onClick: () => busy(null, async () => { await agentApi.dropBot(b.id); toast(`删掉了「${b.name}」`); view.refresh(); }) },
  ], "Bot 的操作"));
  return h("div", { class: "set-row ag-item" },
    h("div", { class: "label" }, h("button", { class: "ag-name", type: "button", onClick: () => editBot(view, meta, b) }, b.name), h("small", {}, sub)),
    toggle(b.enabled, "开着", async (on) => { await agentApi.saveBot(b.id, { enabled: on }); view.refresh(); }), run, more);
}

/** 新建或改一个 Bot：名字、职责、定时、事件、权限档、每月预算、模型。新建时上面一排预设，点一下填进表单。 */
function editBot(view, meta, bot) {
  const b = bot || { name: "", duty: "", schedules: [], triggers: [], permission: view.meta.default_permission, budget: null, model: "" };
  const name = input(b.name, { maxlength: "40", placeholder: "比如：盘前简报" });
  const duty = textarea(b.duty, { rows: "6", maxlength: "4000", placeholder: "每次醒来要做的事：看什么、写多长、发到哪里。只说事实和出处，不荐股、不预测涨跌。" });
  let sched = scheduleEditor((b.schedules || []).map((s) => s.rule || s), meta.min_bot_minutes,
    `没有定时：只在你点「现在跑一次」或事件叫醒时跑。每隔几分钟最少 ${meta.min_bot_minutes} 分钟。`);
  const schedSlot = h("div", {}, sched.el);
  const trig = (b.triggers || [])[0];
  const onAlert = h("input", { type: "checkbox", checked: Boolean(trig) });
  const symbol = input(trig && trig.filter ? trig.filter.symbol || "" : "", { maxlength: "20", placeholder: "只看这只股票的警报，不填 = 所有警报", "aria-label": "只看这只股票的警报" });
  const syncAlert = () => { symbol.disabled = !onAlert.checked; };
  onAlert.addEventListener("change", syncAlert);
  syncAlert();
  const levels = view.meta.levels;
  const permission = select(levels.map((l) => [l.id, l.label]), b.permission || view.meta.default_permission);
  const permHint = h("small", { class: "ag-help" });
  const syncPerm = () => { permHint.textContent = (levels.find((l) => l.id === permission.value) || {}).hint || ""; };
  permission.addEventListener("change", syncPerm);
  syncPerm();
  const budget = input(b.budget ?? "", { type: "number", min: "0", step: "0.01", inputmode: "decimal", placeholder: "不填 = 不设", "aria-label": "每月预算" });
  const model = input(b.model || "", { maxlength: "100", placeholder: "不填 = 用「设置 → AI 接口」里的模型" });

  const fields = [];
  if (!bot) {
    const pick = (p) => {
      name.value = p.name;
      duty.value = p.duty;
      sched = scheduleEditor(p.schedules || [], meta.min_bot_minutes, "没有定时：只在你点「现在跑一次」或事件叫醒时跑。");
      schedSlot.replaceChildren(sched.el);
      onAlert.checked = Boolean((p.triggers || []).length);
      syncAlert();
    };
    fields.push(h("div", { class: "ag-presets" }, h("span", { class: "ag-help" }, "从这些改起："),
      h("div", { class: "chips" }, ...meta.bot_presets.map((p) => h("button", { class: "chip", type: "button", onClick: () => pick(p) }, p.name)))));
  }
  const unit = b.currency ? `（${b.currency === "USD" ? "美元" : "元"}）` : "";
  fields.push(field("名字", name), field("职责", duty, "它每次醒来读到的就是这段话，加上这次为什么醒来（几点到了、哪个警报触发了）。"),
    h("div", { class: "field ag-field", role: "group", "aria-label": "定时（北京时间）" }, h("span", {}, "定时（北京时间）"), schedSlot),
    h("div", { class: "field ag-field" }, h("span", {}, "事件"),
      h("label", { class: "check" }, onAlert, "图表警报触发时叫醒它"), symbol),
    field("权限档", permission), permHint,
    h("div", { class: "ag-form-2" }, field(`每月预算${unit}`, budget, "按「用量」里填的价格算，到了就不再叫醒它，下个月重新算。"), field("模型", model)));

  sheetForm(bot ? `改「${bot.name}」` : "新建 Bot", fields, async () => {
    if (!name.value.trim()) invalid("填一个名字");
    if (!duty.value.trim()) invalid("写一下它每次醒来要做什么");
    const body = {
      name: name.value.trim(), duty: duty.value.trim(), schedules: sched.value(), permission: permission.value,
      model: model.value.trim(), triggers: onAlert.checked ? [{ topic: "chart.alert_fired", filter: symbol.value.trim() ? { symbol: symbol.value.trim().toUpperCase() } : {} }] : [],
      budget: budget.value === "" ? null : Number(budget.value),
    };
    if (body.budget !== null && !(body.budget >= 0)) invalid("预算要填不小于 0 的数");
    if (bot) await agentApi.saveBot(bot.id, body); else await agentApi.addBot(body);
    toast(bot ? "存好了" : `建好了「${body.name}」`);
    view.refresh();
    return true;
  }, bot ? "保存" : "建好");
}

// ---------------------------------------------------------------- 群组 ----
function groupRow(view, meta, bots, g) {
  const members = g.members.map((m) => `${m.role_label}：${m.name}`).join("，");
  const last = (g.runs || [])[0];
  const run = h("button", { class: "btn btn-small", type: "button", disabled: !meta.connected, title: meta.connected ? null : "先接入 AI" }, "现在跑一次");
  run.addEventListener("click", () => busy(run, async () => {
    await agentApi.runGroup(g.id);
    toast(`「${g.name}」开始跑了`);
    view.refresh();
  }));
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${g.name}」的更多操作`, "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "改", icon: "pencil", onClick: () => editGroup(view, meta, bots, g) },
    { separator: true },
    { label: "删除这个群组", icon: "trash", confirm: "再点一下删除（里面的 Bot 不删）",
      onClick: () => busy(null, async () => { await agentApi.dropGroup(g.id); toast(`删掉了「${g.name}」`); view.refresh(); }) },
  ], "群组的操作"));
  return h("div", { class: "set-row ag-item" },
    h("div", { class: "label" }, h("button", { class: "ag-name", type: "button", onClick: () => editGroup(view, meta, bots, g) }, g.name),
      h("small", {}, h("span", { class: "ag-lines" }, h("span", {}, members || "没有成员"),
        h("span", {}, [scheduleText(g.schedules, g.enabled), last ? `最近一次${last.state_text}` : "还没跑过"].join(" · "))))),
    toggle(g.enabled, "开着", async (on) => { await agentApi.saveGroup(g.id, { enabled: on }); view.refresh(); }), run, more);
}

function editGroup(view, meta, bots, g) {
  const name = input(g ? g.name : "", { maxlength: "40", placeholder: "比如：收盘后一起看" });
  const list = h("div", { class: "ag-members" });
  const roles = meta.roles.map((r) => [r.id, r.label]);
  const addBtn = h("button", { class: "text-btn ag-add", type: "button" }, icon("plus"), "加一个成员");
  const sync = () => { addBtn.disabled = list.children.length >= 8; };
  const memberRow = (m) => {
    const bot = select(bots.map((b) => [b.id, b.name]), m ? m.bot_id : bots[0].id, { "aria-label": "哪个 Bot" });
    const role = select(roles, m ? m.role : roles[0][0], { "aria-label": "做什么" });
    const x = h("button", { class: "icon-btn", type: "button", "aria-label": "去掉这个成员" }, icon("close"));
    const el = h("div", { class: "ag-member" }, bot, role, x);
    x.addEventListener("click", () => { el.remove(); sync(); });
    el.read = () => ({ bot_id: bot.value, role: role.value });
    return el;
  };
  addBtn.addEventListener("click", () => { list.append(memberRow(null)); sync(); });
  for (const m of g ? g.members : [null]) list.append(memberRow(m));
  sync();
  const sched = scheduleEditor((g ? g.schedules : []).map((s) => s.rule || s), meta.min_bot_minutes, "没有定时：只在你点「现在跑一次」时跑。");
  const roleNotes = notes(meta.roles.map((r) => `${r.label}：${r.hint}`));
  sheetForm(g ? `改群组「${g.name}」` : "新建群组", [
    field("名字", name),
    h("div", { class: "field ag-field" }, h("span", {}, "成员（按顺序一个接一个跑，后面的看得到前面的结论）"), list, addBtn),
    roleNotes,
    h("div", { class: "field ag-field", role: "group", "aria-label": "定时（北京时间）" }, h("span", {}, "定时（北京时间）"), sched.el),
  ], async () => {
    if (!name.value.trim()) invalid("填一个名字");
    const members = [...list.children].map((c) => c.read());
    if (!members.length) invalid("至少放一个成员");
    const body = { name: name.value.trim(), members, schedules: sched.value() };
    if (g) await agentApi.saveGroup(g.id, body); else await agentApi.addGroup(body);
    toast(g ? "存好了" : `建好了群组「${body.name}」`);
    view.refresh();
    return true;
  }, g ? "保存" : "建好");
}

// ------------------------------------------------------------ 运行记录 ----
function runsGroup(runs, emptyText) {
  return group("最近的运行", { hint: runs.length ? "点一条打开那次运行的对话。" : null },
    ...(runs.length ? [h("div", { class: "ag-runs" }, ...runs.map((r) => runLine(r, openConversation)))] : [emptyRow(emptyText)]));
}

// ------------------------------------------------------------ 定时任务 ----
export async function tasksPage(view) {
  const [meta, tasks, channels, runs] = await Promise.all([agentApi.botsMeta(), agentApi.tasks(), agentApi.channels(),
    agentApi.runs({ owner_kind: "task", limit: 20 })]);
  const sections = [];
  const noChannel = !channels.channels.length;
  const add = h("button", { class: "btn btn-small", type: "button", disabled: noChannel, title: noChannel ? "先在「通知」里加一个渠道" : null,
    onClick: () => editTask(view, meta, channels.channels, null) }, icon("plus"), "新建定时任务");
  const rows = tasks.tasks.map((t) => taskRow(view, meta, channels.channels, t));
  if (!rows.length) {
    rows.push(noChannel
      ? h("div", { class: "set-row ag-empty" }, h("p", { class: "hint" }, "定时任务要把结果发到一个通知渠道：先加一个渠道。"),
        h("a", { class: "btn btn-line btn-small", href: "#/agent/notify" }, "去加渠道"))
      : emptyRow("还没有定时任务。可以从「自选股行情」「市场概览」「自选股信号」改起。"));
  }
  sections.push(group("定时任务", { action: add, hint: "到点调一个只读工具，把结果发到你选的渠道。不用模型，没接 AI 也能用。" }, ...rows));
  sections.push(group("最近的运行", null,
    ...(runs.runs.length ? [h("div", { class: "ag-runs" }, ...runs.runs.map((r) => runLine(r, null)))] : [emptyRow("定时任务还没有跑过。")])));
  sections.push(h("div", { class: "set-group" }, h("div", { class: "panel" }, notes([meta.notes[1],
    `每隔几分钟最少 ${meta.min_task_minutes} 分钟；只能选只读的工具（查行情、新闻、信号这类），不改任何东西。`]))));
  return h("div", { class: "ag-tab" }, ...sections);
}

function taskRow(view, meta, channels, t) {
  const last = (t.runs || [])[0];
  const run = h("button", { class: "btn btn-small", type: "button" }, "现在跑一次");
  run.addEventListener("click", () => busy(run, async () => {
    await agentApi.runTask(t.id);
    toast(`「${t.name}」开始跑了，结果会发到「${t.channel}」`);
    setTimeout(() => view.refresh(), 1200);
  }));
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${t.name}」的更多操作`, "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "改", icon: "pencil", onClick: () => editTask(view, meta, channels, t) },
    { separator: true },
    { label: "删除这个定时任务", icon: "trash", confirm: "再点一下删除",
      onClick: () => busy(null, async () => { await agentApi.dropTask(t.id); toast(`删掉了「${t.name}」`); view.refresh(); }) },
  ], "定时任务的操作"));
  return h("div", { class: "set-row ag-item" },
    h("div", { class: "label" }, h("button", { class: "ag-name", type: "button", onClick: () => editTask(view, meta, channels, t) }, t.name),
      h("small", {}, h("span", { class: "ag-lines" }, h("span", {}, `${t.tool_title} → ${t.channel || "渠道已删"}`),
        h("span", {}, [scheduleText(t.schedules, t.enabled), last ? `最近一次${last.state_text}` : "还没跑过"].join(" · "))))),
    toggle(t.enabled, "开着", async (on) => { await agentApi.saveTask(t.id, { enabled: on }); view.refresh(); }), run, more);
}

function editTask(view, meta, channels, t) {
  const name = input(t ? t.name : "", { maxlength: "40", placeholder: "比如：收盘后的自选股行情" });
  const tool = select(meta.task_tools.map((x) => [x.name, x.title]), t ? t.tool : meta.task_tools[0].name);
  const args = textarea(t && t.args && Object.keys(t.args).length ? JSON.stringify(t.args, null, 2) : "", { rows: "3", spellcheck: "false",
    class: "textarea ag-code", placeholder: '大多数工具不用填。要填时写成 JSON，比如 {"symbols": ["600519"]}' });
  const channel = select(channels.map((c) => [c.id, `${c.name}（${c.kind_label}）`]), t ? t.channel_id : channels[0].id);
  const emptyText = `没有定时：只在你点「现在跑一次」时跑。每隔几分钟最少 ${meta.min_task_minutes} 分钟。`;
  let sched = scheduleEditor((t ? t.schedules : []).map((s) => s.rule || s), meta.min_task_minutes, emptyText);
  const schedSlot = h("div", {}, sched.el);
  const fields = [];
  if (!t) {
    const pick = (p) => {
      name.value = p.name;
      tool.value = p.tool;
      args.value = p.args && Object.keys(p.args).length ? JSON.stringify(p.args, null, 2) : "";
      sched = scheduleEditor(p.schedules || [], meta.min_task_minutes, emptyText);
      schedSlot.replaceChildren(sched.el);
    };
    fields.push(h("div", { class: "ag-presets" }, h("span", { class: "ag-help" }, "从这些改起："),
      h("div", { class: "chips" }, ...meta.task_presets.map((p) => h("button", { class: "chip", type: "button", onClick: () => pick(p) }, p.name)))));
  }
  fields.push(field("名字", name), field("到点调哪个工具", tool, "只能选只读的工具。"), field("参数", args),
    field("结果发到", channel), h("div", { class: "field ag-field", role: "group", "aria-label": "定时（北京时间）" }, h("span", {}, "定时（北京时间）"), schedSlot));
  sheetForm(t ? `改「${t.name}」` : "新建定时任务", fields, async () => {
    if (!name.value.trim()) invalid("填一个名字");
    let parsed = {};
    if (args.value.trim()) {
      try { parsed = JSON.parse(args.value); } catch (e) { invalid("参数要写成 JSON，比如 {\"symbols\": [\"600519\"]}"); }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) invalid("参数要是一个 {…} 对象");
    }
    const body = { name: name.value.trim(), tool: tool.value, args: parsed, channel_id: channel.value, schedules: sched.value() };
    if (t) await agentApi.saveTask(t.id, body); else await agentApi.addTask(body);
    toast(t ? "存好了" : `建好了「${body.name}」`);
    view.refresh();
    return true;
  }, t ? "保存" : "建好");
}

