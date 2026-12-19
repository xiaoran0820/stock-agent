// 图表工作台的面板（都用 ui.js 的 openSheet：窄屏从底部滑上来，宽屏是居中的对话框）：
// 指标（目录、改参数）、用公式或 Python 写指标、对比、模板、警报和触发记录、按条件扫一遍、笔记、策略信号、
// 订单流的设置、砖形图这类的格子、右边的盘口梯，以及一个问一句话的小框（askText）。
// 给人看的文字只说"符合条件 / 按规则 / 信号 / 提醒"；警报到了条件只是提醒，这里没有任何下单的能力。

import { symbolSearch } from "../cards.js";
import { dirClass, emptyState, fill, fmtPrice, h, icon, isNum, openSheet, segmented, tabRow, toast } from "../ui.js";
import { chartApi, isCrypto, recordable } from "./api.js";
import { alertLines, LINE_KINDS, newId } from "./drawings.js";
import { fmtQty } from "./layers.js";

// 运行环境的统一说法（docs/tx-runtime-notes.md），一字不改
const PY_WARNING = "代码以你的用户身份和权限运行，没有沙箱：它能读写你能读写的文件、能联网。只运行你信任的代码，只安装你信任的模块。";
const FORMULA_EXAMPLE = "DIF := EMA(CLOSE, N1) - EMA(CLOSE, N2);\nDEA := EMA(DIF, M);\n差值: (DIF - DEA) * 2, COLORSTICK;\n";
const FORMULA_PARAMS = { N1: 12, N2: 26, M: 9 };
const STATUS = { active: "生效中", paused: "已暂停", triggered: "提醒过了，已停用", expired: "已到期" };
const EXPIRY = [["", "一直有效"], ["1d", "1 天"], ["7d", "1 周"], ["30d", "1 个月"], ["90d", "3 个月"], ["date", "到某一天"]];
const LEFT_KINDS = ["price", "indicator", "formula", "python", "change_pct", "volume", "volume_ratio", "footprint"];
const RIGHT_KINDS = ["value", "drawing", "indicator", "formula", "python", "price"];
/** 条件里有没有 Python 指标（有的话要带运行口令、只能按 K 线收盘判断）。 */
const condsUsePython = (conds) => (conds || []).some((c) => [c.left, c.right, c.right2].some((o) => o && o.kind === "python"));
const MOVING = new Set(["moving_up", "moving_down", "moving_up_pct", "moving_down_pct"]);
const CHANNEL = new Set(["entering_channel", "exiting_channel", "inside_channel", "outside_channel"]);
const BRICK_FIELDS = { renko: ["source", "box"], range: ["source", "box"], kagi: ["source", "box"],
                       point_figure: ["source", "box", "reversal"], line_break: ["lines"] };

export const uid = () => newId().slice(0, 10);
const pad = (n) => String(n).padStart(2, "0");
const labelOf = (label, params) => String(label || "").replace(/\{(\w+)\}/g, (_, k) => (params && params[k] !== undefined ? params[k] : k));

function fmtTime(ts) {
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function isoDay(ts) {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

// ------------------------------------------------------------ 小部件 ----
/** openSheet 加上"关上时通知"（Esc、点遮罩、点 × 都算）。宽的面板（指标目录、公式、警报）在宽屏上放宽一些。 */
function sheet(title, body, { onClose, wide = false } = {}) {
  const close = openSheet(title, body);
  const overlay = body.closest(".overlay");
  const box = overlay && overlay.querySelector(".sheet");
  if (box) box.classList.add("ct-sheet", ...(wide ? ["ct-sheet-wide"] : []));
  if (overlay && onClose) {
    let fired = false;
    const mo = new MutationObserver(() => {
      if (fired || (overlay.isConnected && !overlay.classList.contains("closing"))) return;
      fired = true;
      mo.disconnect();
      onClose();
    });
    mo.observe(overlay, { attributes: true, attributeFilter: ["class"] });
  }
  return close;
}

const field = (label, control, hint) => h("label", { class: "field ct-field" }, h("span", {}, label), control,
  hint ? h("small", { class: "ct-hint" }, hint) : null);
const group = (label, ...children) => h("div", { class: "field ct-field", role: "group", "aria-label": label }, h("span", {}, label), ...children);

// 表单都带 novalidate：范围、整数这些由各自的 apply 用中文说清楚（浏览器自带的校验在 WKWebView 里可能一声不吭地拦下提交，
// 步长和最小值对不齐时连默认值都提交不了，比如 min 1.01、step 0.5 时的 3）
function numInput(value, { min, max, step = "any", placeholder } = {}) {
  return h("input", { class: "input", type: "number", inputmode: "decimal", value: value ?? "", min: min ?? null, max: max ?? null,
    step, placeholder: placeholder || null });
}

function selectEl(options, value, label) {
  return h("select", { class: "select", "aria-label": label || null },
    ...options.map(([v, t, off]) => h("option", { value: String(v), selected: String(v) === String(value), disabled: Boolean(off) }, t)));
}

const msgEl = () => h("p", { class: "form-msg", role: "status", "aria-live": "polite" });
function showErr(el, text) { el.className = "form-msg error"; el.setAttribute("role", "alert"); fill(el, text); }
function showOk(el, text) { el.className = "form-msg"; el.setAttribute("role", "status"); fill(el, text); }

/** 回不了头的操作（删除）：点一下变成"再点一下删"，3 秒内再点才做。 */
function twoStep(label, onConfirm, cls = "btn btn-small btn-quiet") {
  let armed = 0, timer = 0;
  const b = h("button", { class: cls, type: "button", onClick: () => {
    if (Date.now() - armed > 3000) {
      armed = Date.now();
      fill(b, `再点一下${label}`);
      b.classList.add("is-armed");
      clearTimeout(timer);
      timer = setTimeout(() => { fill(b, label); b.classList.remove("is-armed"); }, 3000);
      return;
    }
    armed = 0;
    clearTimeout(timer);
    fill(b, label);
    b.classList.remove("is-armed");
    onConfirm();
  } }, label);
  return b;
}

const row = (title, sub, actions, cls = "") => h("div", { class: `ct-row${cls ? ` ${cls}` : ""}` },
  h("div", { class: "ct-row-main" }, h("div", { class: "ct-row-title" }, ...title), sub ? h("p", { class: "ct-row-sub" }, sub) : null),
  actions && actions.length ? h("div", { class: "ct-row-acts" }, ...actions) : null);

// ------------------------------------------------------------ 问一句话 ----
/** 一个输入框的小对话框：返回填的文字，取消或关掉时是 null。 */
export function askText(title, initial = "", { multiline = false, max = 500, okLabel = "好" } = {}) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    const input = multiline ? h("textarea", { class: "textarea ct-textarea", rows: 4, maxlength: max, "aria-label": title })
      : h("input", { class: "input", type: "text", maxlength: max, "aria-label": title });
    input.value = initial || "";
    let close = null;
    const ok = () => { finish(input.value.trim() || null); close(); };
    if (multiline) input.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); ok(); } });
    const body = h("form", { novalidate: true, class: "ct-panel ct-form", onSubmit: (e) => { e.preventDefault(); ok(); } }, input,
      h("div", { class: "ct-actions" }, h("span", { class: "grow" }),
        h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => close() }, "取消"),
        h("button", { class: "btn btn-small btn-primary", type: "submit" }, okLabel)));
    close = sheet(title, body, { onClose: () => finish(null) });
    input.focus();
    if (input.select) input.select();
  });
}

// ------------------------------------------------------------ 指标 ----
function addIndicator(view, cell, entry, name) {
  const max = view.meta.limits.indicators;
  if (cell.spec.indicators.length >= max) { toast(`一格图最多 ${max} 个指标：先去掉几个（图例上的 ×）`); return false; }
  cell.spec.indicators = [...cell.spec.indicators, { uid: uid(), ...entry }];
  cell.load();
  view.saveLayout();
  toast(`加上了「${name}」：点图例上的名字改参数，× 去掉`);
  return true;
}

async function deleteFormula(view, f) {
  try {
    await chartApi.deleteFormula(f.id);
    view.setFormulas(view.formulas.filter((x) => x.id !== f.id));
    for (const c of view.cells) {
      if (!c.spec.indicators.some((x) => x.formula_id === f.id)) continue;
      c.spec.indicators = c.spec.indicators.filter((x) => x.formula_id !== f.id);
      c.load();
    }
    view.saveLayout();
    toast(`删掉了「${f.name}」`);
    return true;
  } catch (e) {
    toast(`没删掉：${e.message}`);
    return false;
  }
}

/** 指标：editUid 给了就改那个指标的参数，没给就是目录（搜索、分类、自己写的）。 */
export function indicatorSheet(view, cell, editUid) {
  if (!cell) return;
  if (editUid) { paramSheet(view, cell, editUid); return; }
  const meta = view.meta;
  const cats = ["全部", ...meta.categories, "自己写的"];
  let cat = "全部";
  let close = null;
  const used = new Set(cell.spec.indicators.map((x) => x.id || x.formula_id).filter(Boolean));
  const search = h("input", { class: "input", type: "search", placeholder: "搜指标：名字或缩写，比如 MACD、布林", "aria-label": "搜指标",
    autocomplete: "off", spellcheck: "false" });
  const chips = h("div", { class: "chips ct-cats", role: "group", "aria-label": "分类" });
  const list = h("div", { class: "ct-list ct-list-scroll" });
  const onChartTag = (k) => (used.has(k) ? h("span", { class: "tag" }, "图上有") : null);
  const add = (entry, name) => { if (addIndicator(view, cell, entry, name)) close(); };

  const formulaRow = (f) => row(
    [h("b", {}, f.name), h("span", { class: "tag" }, f.lang === "python" ? "Python" : "公式"), onChartTag(f.id)],
    f.lang === "python" ? "用 Python 写的指标" : `画出：${(f.outputs || []).join("、") || "—"}`,
    [h("button", { class: "btn btn-small", type: "button", onClick: () => add({ formula_id: f.id }, f.name) }, icon("plus"), "加上"),
     h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => { close(); formulaEditor(view, f, cell); } }, "改"),
     twoStep("删", async () => { if (await deleteFormula(view, f)) paint(); })]);

  const paint = () => {
    const q = search.value.trim().toLowerCase();
    if (cat === "自己写的") {
      const items = view.formulas.filter((f) => !q || f.name.toLowerCase().includes(q));
      fill(list, items.length ? items.map(formulaRow) : emptyState({ title: q ? "没有找到" : "还没有自己写的指标",
        text: "用公式（通达信那种写法）或 Python 写一个，存下来以后，每格图都能加。" }));
      return;
    }
    const items = meta.indicators.filter((x) => (cat === "全部" || x.category === cat)
      && (!q || `${x.name} ${x.short} ${x.id} ${x.category}`.toLowerCase().includes(q)));
    const mine = q ? view.formulas.filter((f) => f.name.toLowerCase().includes(q)) : [];
    if (!items.length && !mine.length) {
      fill(list, h("p", { class: "ct-empty" }, "没有找到这个指标。可以用下面的按钮，自己用公式或 Python 写一个。"));
      return;
    }
    fill(list, ...items.map((x) => row(
      [h("b", {}, x.name), h("span", { class: "code" }, x.short), h("span", { class: "ct-row-meta" }, x.category), onChartTag(x.id)],
      x.description,
      [h("button", { class: "btn btn-small", type: "button", onClick: () => add({ id: x.id }, x.name) }, icon("plus"), "加上")])),
    ...mine.map(formulaRow));
  };
  const paintChips = () => fill(chips, ...cats.map((c) => h("button", { class: "chip", type: "button", "aria-pressed": String(c === cat),
    onClick: () => { cat = c; paintChips(); paint(); } }, c)));
  search.addEventListener("input", paint);

  const pyOk = view.app.has("runtime");
  const foot = h("div", { class: "ct-actions" },
    h("button", { class: "btn btn-small", type: "button", onClick: () => { close(); formulaEditor(view, null, cell, "formula"); } },
      icon("plus"), "用公式写一个"),
    h("button", { class: "btn btn-small", type: "button", "aria-disabled": pyOk ? null : "true",
      title: pyOk ? null : "运行环境模块没起来，跑不了 Python",
      onClick: () => {
        if (!pyOk) { toast("运行环境模块没起来，跑不了 Python 指标（「设置 → 模块」里看原因）"); return; }
        close();
        formulaEditor(view, null, cell, "python");
      } }, icon("plus"), "用 Python 写一个"));
  const notDone = meta.not_done.length
    ? h("p", { class: "ct-hint" }, `还没做的：${meta.not_done.map((x) => `${x.name}（${x.why}）`).join("；")}`) : null;
  close = sheet("加指标", h("div", { class: "ct-panel" }, search, chips, list, foot, notDone), { wide: true });
  paintChips();
  paint();
  search.focus();
}

/** 改一个指标的参数（内置的按目录里的参数表；自己写的按存下来的参数）。 */
function paramSheet(view, cell, id) {
  const meta = view.meta;
  const ind = cell.spec.indicators.find((x) => x.uid === id);
  if (!ind) return;
  const msg = msgEl();
  let close = null;
  const remove = h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => { view.removeIndicator(cell, id); close(); } },
    icon("trash"), "从图上去掉");

  if (ind.id) {
    const spec = meta.indicators.find((x) => x.id === ind.id);
    if (!spec) { toast("这个指标不在目录里了"); return; }
    const cur = { ...Object.fromEntries(spec.params.map((p) => [p.key, p.default])), ...(ind.params || {}) };
    const ctl = new Map();
    const fields = spec.params.map((p) => {
      const el = p.kind === "choice" ? selectEl(p.choices.map((c) => [c.value, c.label]), cur[p.key], p.label)
        : numInput(cur[p.key], { min: p.min, max: p.max, step: p.step });
      ctl.set(p.key, el);
      return field(p.label, el, p.kind === "choice" || p.min === null ? null : `${p.min} ~ ${p.max}`);
    });
    const apply = () => {
      const params = {};
      for (const p of spec.params) {
        const el = ctl.get(p.key);
        if (p.kind === "choice") { if (el.value !== String(p.default)) params[p.key] = el.value; continue; }
        const v = Number(el.value);
        if (el.value.trim() === "" || !Number.isFinite(v)) { showErr(msg, `「${p.label}」要填数字`); el.focus(); return; }
        if (p.kind === "int" && !Number.isInteger(v)) { showErr(msg, `「${p.label}」要是整数`); el.focus(); return; }
        if ((p.min !== null && v < p.min) || (p.max !== null && v > p.max)) {
          showErr(msg, `「${p.label}」要在 ${p.min} 到 ${p.max} 之间`);
          el.focus();
          return;
        }
        if (v !== p.default) params[p.key] = v;        // 和默认值一样的不存，以后默认值改了跟着变
      }
      ind.params = params;
      cell.load();
      view.saveLayout();
      close();
    };
    const body = h("form", { novalidate: true, class: "ct-panel ct-form", onSubmit: (e) => { e.preventDefault(); apply(); } },
      h("p", { class: "ct-desc" }, spec.description),
      fields.length ? h("div", { class: "ct-fields" }, ...fields) : h("p", { class: "ct-hint" }, "这个指标没有参数。"),
      msg,
      h("p", { class: "ct-hint" }, `依据：${spec.basis}`),
      spec.caveats ? h("p", { class: "ct-hint" }, `局限：${spec.caveats}`) : null,
      h("div", { class: "ct-actions" }, remove, h("span", { class: "grow" }),
        fields.length ? h("button", { class: "btn btn-small", type: "button",
          onClick: () => { for (const p of spec.params) ctl.get(p.key).value = String(p.default); } }, "恢复默认") : null,
        fields.length ? h("button", { class: "btn btn-small btn-primary", type: "submit" }, "改好了") : null));
    close = sheet(`${spec.name}（${spec.short}）`, body);
    return;
  }

  const f = view.formulaMap.get(ind.formula_id);
  if (!f) {
    close = sheet("这个指标", h("div", { class: "ct-panel" }, h("p", { class: "ct-desc" }, "存下来的公式已经删掉了，图上的这一项算不出来。"),
      h("div", { class: "ct-actions" }, remove)));
    return;
  }
  const base = f.params || {};
  const cur = { ...base, ...(ind.params || {}) };
  const ctl = new Map(Object.keys(cur).map((k) => [k, typeof base[k] === "number" ? numInput(cur[k])
    : h("input", { class: "input", type: "text", value: String(cur[k]) })]));
  const apply = () => {
    const params = {};
    for (const [k, el] of ctl) {
      if (typeof base[k] === "number") {
        const v = Number(el.value);
        if (el.value.trim() === "" || !Number.isFinite(v)) { showErr(msg, `参数 ${k} 要填数字`); el.focus(); return; }
        if (v !== base[k]) params[k] = v;
      } else if (el.value !== String(base[k])) params[k] = el.value;
    }
    ind.params = params;
    cell.load();
    view.saveLayout();
    close();
  };
  const body = h("form", { novalidate: true, class: "ct-panel ct-form", onSubmit: (e) => { e.preventDefault(); apply(); } },
    h("p", { class: "ct-desc" }, f.lang === "python" ? "用 Python 写的指标。" : `自己写的公式，画出：${(f.outputs || []).join("、")}。`,
      " 这里改的参数只用在这格图上，存下来的公式不变。"),
    ctl.size ? h("div", { class: "ct-fields" }, ...[...ctl].map(([k, el]) => field(k, el))) : h("p", { class: "ct-hint" }, "这个公式没有参数。"),
    msg,
    h("div", { class: "ct-actions" }, remove, h("span", { class: "grow" }),
      h("button", { class: "btn btn-small", type: "button", onClick: () => { close(); formulaEditor(view, f, cell); } }, "改公式"),
      ctl.size ? h("button", { class: "btn btn-small btn-primary", type: "submit" }, "改好了") : null));
  close = sheet(f.name, body);
}

/** 用公式或 Python 写一个指标（f 给了就是改那一个）。cell 给了，存好可以直接加到那格图上。 */
export function formulaEditor(view, f = null, cell = null, lang = "formula") {
  const meta = view.meta;
  const py = f ? f.lang === "python" : lang === "python";
  let placement = f?.placement || "pane";
  let close = null;
  const name = h("input", { class: "input", type: "text", maxlength: 30, value: f?.name || "",
    placeholder: py ? "比如：离均差" : "比如：MACD 柱" });
  const code = h("textarea", { class: "textarea ct-code", rows: py ? 12 : 8, spellcheck: "false", autocapitalize: "off",
    autocomplete: "off", maxlength: py ? meta.python.max_len : meta.formula.max_len, "aria-label": py ? "Python 代码" : "公式" });
  code.value = f ? f.code : py ? meta.python.example : FORMULA_EXAMPLE;
  const params = h("div", { class: "ct-params" });
  const addParam = (k = "", v = "") => {
    const kEl = h("input", { class: "input", type: "text", value: k, maxlength: 20, "aria-label": "参数名",
      placeholder: py ? "名字，比如 n" : "名字，比如 N" });
    const vEl = h("input", { class: "input", type: py ? "text" : "number", value: v, step: "any", "aria-label": "参数值",
      inputmode: py ? null : "decimal" });
    const r = h("div", { class: "ct-param" }, kEl, vEl,
      h("button", { class: "icon-btn", type: "button", "aria-label": "去掉这个参数", onClick: () => r.remove() }, icon("close")));
    params.append(r);
    return kEl;
  };
  for (const [k, v] of Object.entries(f ? f.params || {} : py ? { n: 20 } : FORMULA_PARAMS)) addParam(k, String(v));
  const readParams = () => {
    const out = {};
    for (const r of params.children) {
      const [kEl, vEl] = r.querySelectorAll("input");
      const k = kEl.value.trim(), raw = vEl.value.trim();
      if (!k) continue;
      const n = Number(raw);
      if (!py && (raw === "" || !Number.isFinite(n))) throw new Error(`参数 ${k} 要填数字`);
      out[k] = raw !== "" && Number.isFinite(n) ? n : raw;
    }
    return out;
  };
  const seg = segmented([["pane", "单独一栏"], ["price", "叠在价格上"]], placement, (v) => { placement = v; }, "画在哪");
  const msg = msgEl();
  const payload = () => ({ id: f?.id, name: name.value.trim(), lang: py ? "python" : undefined, code: code.value,
                           params: readParams(), placement });
  const check = async () => {
    let body;
    try { body = payload(); } catch (e) { showErr(msg, e.message); return; }
    try {
      const res = await chartApi.checkFormula(body);
      showOk(msg, py ? "代码能读通。画出几条线要真正跑了才知道（在运行环境的工作进程里跑，一次最多 30 秒）。"
        : `写得没问题，画出 ${res.outputs.length} 条线：${res.outputs.join("、")}`);
    } catch (e) {
      showErr(msg, e.message);
    }
  };
  const onChart = Boolean(cell && f && cell.spec.indicators.some((x) => x.formula_id === f.id));
  const save = async (toChart) => {
    let body;
    try { body = payload(); } catch (e) { showErr(msg, e.message); return; }
    if (!body.name) { showErr(msg, "起个名字（图例上显示这个名字）"); name.focus(); return; }
    try {
      const saved = await chartApi.saveFormula(body);
      view.setFormulas((await chartApi.formulas()).items || []);
      for (const c of view.cells) if (c.spec.indicators.some((x) => x.formula_id === saved.id)) c.load();
      close();
      if (toChart && cell) addIndicator(view, cell, { formula_id: saved.id }, saved.name);
      else toast(f ? `改好了「${saved.name}」` : `存好了「${saved.name}」：在「指标 → 自己写的」里加到图上`);
    } catch (e) {
      showErr(msg, e.message);
    }
  };
  const canAdd = Boolean(cell) && !onChart;
  const body = h("form", { novalidate: true, class: "ct-panel ct-form", onSubmit: (e) => { e.preventDefault(); save(canAdd); } },
    py ? h("p", { class: "ct-warn", role: "note" }, icon("alert"), h("span", {}, PY_WARNING)) : null,
    h("div", { class: "ct-fields ct-fields-2" }, field("名字", name), group("画在哪", seg.el)),
    field(py ? "代码" : "公式", code),
    group("参数", params,
      h("button", { class: "btn btn-small btn-quiet ct-add-param", type: "button", onClick: () => addParam().focus() }, icon("plus"), "加一个参数"),
      h("small", { class: "ct-hint" }, py ? "代码里用 params['名字'] 取；改参数不用改代码。" : "公式里直接写参数名（比如 N1）；改参数不用改公式。")),
    h("details", { class: "ct-doc" }, h("summary", {}, py ? "怎么写（Python）" : "怎么写（函数和画法）"),
      h("pre", {}, py ? meta.python.doc : meta.formula.doc)),
    msg,
    h("div", { class: "ct-actions" },
      h("button", { class: "btn btn-small", type: "button", onClick: check }, "检查"),
      h("span", { class: "grow" }),
      canAdd ? h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => save(false) }, "只存下来") : null,
      h("button", { class: "btn btn-small btn-primary", type: "submit" }, canAdd ? "存下来并加到图上" : "存下来")));
  close = sheet(f ? `改「${f.name}」` : py ? "用 Python 写指标" : "用公式写指标", body, { wide: true });
  name.focus();
}

// ------------------------------------------------------------ 对比 ----
export function compareSheet(view, cell) {
  if (!cell) return;
  if (cell.bricks) { toast("砖形图、卡吉图这类横轴不是时间，不能叠加对比：先换回按时间的图"); return; }
  const max = view.meta.limits.compare;
  const names = new Map((cell.compareNames || []).map((c) => [c.symbol, c.name]));
  const before = JSON.stringify(cell.spec.compare);
  const list = h("div", { class: "ct-list" });
  const paint = () => {
    const items = cell.spec.compare;
    fill(list, items.length ? items.map((sym) => row([h("b", {}, names.get(sym) || sym), h("span", { class: "code" }, sym)], null,
      [h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => {
        cell.spec.compare = cell.spec.compare.filter((x) => x !== sym);
        paint();
      } }, "不比了")]))
      : h("p", { class: "ct-empty" }, `还没有对比的股票。最多加 ${max} 只，和这格图上的股票画在一起。`));
  };
  const search = symbolSearch({ placeholder: "加一只来对比：名称、代码或拼音", onPick: (r, input) => {
    input.value = "";
    if (r.symbol === cell.spec.symbol) { toast("这就是这格图上的股票"); return; }
    if (cell.spec.compare.includes(r.symbol)) { toast("已经在对比了"); return; }
    if (cell.spec.compare.length >= max) { toast(`最多对比 ${max} 只`); return; }
    names.set(r.symbol, r.name);
    cell.spec.compare = [...cell.spec.compare, r.symbol];
    paint();
  } });
  const body = h("div", { class: "ct-panel" }, search.el, list,
    h("p", { class: "ct-hint" }, "对比时纵轴换成百分比：每条线都从看到的第一根算起，涨跌了多少。按收盘价、同一种复权；对不上日期的（停牌、休市）空着。"));
  sheet("对比", body, { onClose: () => {
    if (JSON.stringify(cell.spec.compare) === before) return;
    cell.load({ keep: false });
    view.saveLayout();
  } });
  paint();
  search.input.focus();
}

// ------------------------------------------------------------ 模板 ----
export async function templatesSheet(view, cell) {
  if (!cell) return;
  const meta = view.meta;
  let items = [];
  let close = null;
  const list = h("div", { class: "ct-list" }, h("p", { class: "ct-empty" }, "正在读模板…"));
  const name = h("input", { class: "input", type: "text", maxlength: 40, placeholder: "模板名，比如：日线看趋势" });
  const msg = msgEl();
  const indNames = (t) => (t.indicators || []).map((x) => (x.id ? (meta.indicators.find((i) => i.id === x.id) || {}).short || x.id
    : (view.formulaMap.get(x.formula_id) || {}).name || "自己写的")).join("、");
  const apply = (t) => {
    if (t.chart_type === "footprint" && !meta.orderflow.footprint_periods.includes(cell.spec.period)) {
      toast("足迹图只有日线和分钟线：这格先换到日线或分钟线，再用这个模板");
      return;
    }
    cell.spec.indicators = (t.indicators || []).slice(0, meta.limits.indicators).map((x) => ({ ...x, uid: uid() }));
    if (t.chart_type) { cell.spec.chart_type = t.chart_type; cell.fpStep = null; }
    if (t.chart_options) cell.spec.chart_options = t.chart_options;
    cell.load({ keep: false });
    view.paintToolbar();
    view.saveLayout();
    close();
    toast(`用上了模板「${t.name}」`);
  };
  const paint = () => {
    fill(list, items.length ? items.map((t) => row(
      [h("b", {}, t.name), h("span", { class: "ct-row-meta" },
        [`${(t.indicators || []).length} 个指标`, t.chart_type ? view.typeName(t.chart_type) : null].filter(Boolean).join(" · "))],
      indNames(t) || "没有指标",
      [h("button", { class: "btn btn-small", type: "button", onClick: () => apply(t) }, "用到这一格"),
       twoStep("删", async () => {
         try { await chartApi.deleteTemplate(t.id); items = items.filter((x) => x.id !== t.id); paint(); } catch (e) { toast(`没删掉：${e.message}`); }
       })]))
      : h("p", { class: "ct-empty" }, "还没有模板。把这一格的指标和图表类型存下来，别的格子、别的股票一下就能用上。"));
  };
  const save = async () => {
    const n = name.value.trim();
    if (!n) { showErr(msg, "给模板起个名字"); name.focus(); return; }
    const same = items.find((t) => t.name === n);
    try {
      const saved = await chartApi.saveTemplate(n, { indicators: cell.spec.indicators.map(({ uid: _u, ...rest }) => rest),
        chart_type: cell.spec.chart_type, chart_options: cell.spec.chart_options }, same?.id);
      items = same ? items.map((t) => (t.id === saved.id ? saved : t)) : [...items, saved];
      name.value = "";
      showOk(msg, same ? `换成了这一格现在的样子：「${n}」` : `存好了「${n}」`);
      paint();
    } catch (e) {
      showErr(msg, e.message);
    }
  };
  const body = h("div", { class: "ct-panel" }, list,
    h("form", { novalidate: true, class: "ct-inline-form", onSubmit: (e) => { e.preventDefault(); save(); } },
      field("把这一格存成模板（指标、参数和图表类型；同名的会被换掉）", name),
      h("button", { class: "btn btn-small btn-primary", type: "submit" }, "存成模板")),
    msg);
  close = sheet("模板", body);
  try {
    items = (await chartApi.templates()).items || [];
    paint();
  } catch (e) {
    fill(list, h("p", { class: "ct-empty" }, `模板没读到：${e.message}`));
  }
}

// ------------------------------------------------------------ 条件（警报和扫一遍共用） ----
/** 一个操作数（条件的左边或右边）：先选是什么，再填它要的东西。返回 { el, read(), kind(), onKind(fn), refresh() }。 */
function operandPicker(ctx, side, init) {
  const meta = ctx.view.meta;
  const kinds = (side === "left" ? LEFT_KINDS : RIGHT_KINDS)
    .filter((k) => (k !== "drawing" || ctx.drawing) && (k !== "footprint" || ctx.footprint));
  const first = init && kinds.includes(init.kind) ? init.kind : kinds[0];
  // 足迹图连续失衡：后台拿不到录下来的分笔（行情模块没起来）时变灰，字面上说为什么（警报和扫描都在后台算）
  const fpOff = !meta.orderflow.alert_trades && init?.kind !== "footprint";
  // Python 指标：要运行环境（模块没起来时变灰，字面上说为什么）
  const pyOff = !ctx.view.app.has("runtime") && init?.kind !== "python";
  const kindSel = selectEl(kinds.map((k) => (k === "footprint" && fpOff
    ? [k, `${meta.alerts.operands[k]}（用不了：行情模块没起来，拿不到录的分笔）`, true]
    : k === "python" && pyOff ? [k, `${meta.alerts.operands[k]}（用不了：运行环境模块没起来）`, true]
      : [k, meta.alerts.operands[k]])), first, side === "left" ? "左边是什么" : "右边是什么");
  const extra = h("span", { class: "ct-operand-extra" });
  const listeners = [];
  let read = () => ({ kind: kindSel.value });
  let last = init || null;

  const paint = (o) => {
    const k = o.kind;
    read = () => ({ kind: k });
    fill(extra);
    if (k === "value") {
      const v = numInput(isNum(o.value) ? o.value : ctx.lastPrice, { step: "any", placeholder: "数值" });
      v.setAttribute("aria-label", "数值");
      extra.append(v);
      read = () => {
        const n = Number(v.value);
        if (v.value.trim() === "" || !Number.isFinite(n)) throw new Error("数值要填数字");
        return { kind: "value", value: n };
      };
    } else if (k === "indicator") {
      const cat = meta.indicators.filter((x) => !x.profile);
      const mine = (ctx.cell && ctx.cell.spec.symbol === ctx.symbol ? ctx.cell.spec.indicators : [])
        .filter((x) => x.id && cat.some((c) => c.id === x.id));
      const fullParams = (id, p) => ({ ...Object.fromEntries((cat.find((c) => c.id === id)?.params || []).map((q) => [q.key, q.default])), ...(p || {}) });
      let custom = o.id ? { id: o.id, params: fullParams(o.id, o.params) } : null;
      const opts = [
        ...mine.map((x) => {
          const c = cat.find((i) => i.id === x.id);
          const vals = Object.values(fullParams(x.id, x.params)).filter((v) => typeof v === "number");
          return [`u:${x.uid}`, `${c.short} ${vals.slice(0, 4).join(" ")}（图上的）`];
        }),
        ...cat.map((c) => [`i:${c.id}`, `${c.name}（${c.short}）`]),
      ];
      let pick = custom ? `i:${custom.id}` : opts[0][0];
      if (custom) {
        const same = mine.find((x) => x.id === custom.id && JSON.stringify(fullParams(x.id, x.params)) === JSON.stringify(custom.params));
        if (same) pick = `u:${same.uid}`;
      }
      const sel = selectEl(opts, pick, "哪个指标");
      const outSel = h("select", { class: "select", "aria-label": "哪条线" });
      const current = () => {
        const v = sel.value;
        if (v.startsWith("u:")) {
          const x = mine.find((m) => `u:${m.uid}` === v);
          return { id: x.id, params: fullParams(x.id, x.params) };
        }
        const id = v.slice(2);
        return custom && custom.id === id ? custom : { id, params: fullParams(id, null) };
      };
      const paintOut = (keep) => {
        const { id, params } = current();
        const spec = cat.find((c) => c.id === id);
        const outs = spec.outputs.filter((x) => x.style !== "hidden" || spec.outputs.length === 1);
        fill(outSel, ...outs.map((x) => h("option", { value: x.key, selected: x.key === keep }, labelOf(x.label, params))));
        outSel.hidden = outs.length < 2;
      };
      sel.addEventListener("change", () => paintOut(null));
      paintOut(o.output);
      extra.append(sel, outSel);
      read = () => ({ kind: "indicator", ...current(), output: outSel.value });
    } else if (k === "formula") {
      const saved = ctx.view.formulas.filter((f) => f.lang !== "python");
      const kept = o.code && !(o.formula_id && saved.some((f) => f.id === o.formula_id)) ? o : null;   // 警报里存着的那一份
      if (!saved.length && !kept) {
        extra.append(h("span", { class: "ct-cond-word" }, "还没有存下来的公式（在「指标 → 用公式写一个」里写）"));
        read = () => { throw new Error("还没有存下来的公式：先在「指标」里用公式写一个"); };
      } else {
        const opts = [...(kept ? [["kept", "警报里存着的那份公式"]] : []), ...saved.map((f) => [f.id, f.name])];
        const sel = selectEl(opts, kept ? "kept" : o.formula_id || opts[0][0], "哪个公式");
        const outSel = h("select", { class: "select", "aria-label": "哪条输出" });
        const paintOut = (keep) => {
          const outs = sel.value === "kept" ? [kept.output] : (saved.find((f) => f.id === sel.value)?.outputs || []);
          fill(outSel, ...outs.map((x) => h("option", { value: x, selected: x === keep }, x)));
          outSel.hidden = outs.length < 2;
        };
        sel.addEventListener("change", () => paintOut(null));
        paintOut(o.output);
        extra.append(sel, outSel);
        read = () => (sel.value === "kept" ? { kind: "formula", code: kept.code, params: kept.params, output: outSel.value }
          : { kind: "formula", formula_id: sel.value, output: outSel.value });
      }
    } else if (k === "python") {
      const saved = ctx.view.formulas.filter((f) => f.lang === "python");
      const kept = o.code && !(o.formula_id && saved.some((f) => f.id === o.formula_id)) ? o : null;   // 警报里存着的那一份
      if (!saved.length && !kept) {
        extra.append(h("span", { class: "ct-cond-word" }, "还没有存下来的 Python 指标（在「指标 → 用 Python 写一个」里写）"));
        read = () => { throw new Error("还没有存下来的 Python 指标：先在「指标」里用 Python 写一个"); };
      } else {
        const opts = [...(kept ? [["kept", `警报里存着的那份（${kept.name || "Python 指标"}）`]] : []), ...saved.map((f) => [f.id, f.name])];
        const sel = selectEl(opts, kept ? "kept" : o.formula_id || opts[0][0], "哪个 Python 指标");
        // 线的名字：result 是 dict 或 DataFrame 时有几条线，填名字；不填就用第一条
        const line = h("input", { class: "input ct-cond-name", type: "text", maxlength: 20, value: o.output || "",
          placeholder: "第一条线", "aria-label": "哪条线（result 里的名字，不填就用第一条）" });
        line.title = "result 是 dict 或 DataFrame 时，填要比的那条线的名字；不填就用第一条";
        extra.append(sel, line);
        read = () => {
          const output = line.value.trim() || undefined;
          return sel.value === "kept" ? { kind: "python", code: kept.code, params: kept.params, name: kept.name, output }
            : { kind: "python", formula_id: sel.value, output };
        };
      }
    } else if (k === "drawing") {
      const lines = (ctx.drawings || []).filter((d) => LINE_KINDS.has(d.kind));
      if (!lines.length) {
        extra.append(h("span", { class: "ct-cond-word" }, "这只股票这个周期的图上还没画能当条件的线（趋势线、水平线、通道、矩形、斐波那契）"));
        read = () => { throw new Error("图上还没画能当条件的线：先在这只股票这个周期的图上画一条"); };
      } else {
        const kindName = (d) => ctx.view.kinds.get(d.kind)?.name || d.kind;
        const sel = selectEl(lines.map((d, i) => [d.id, `${kindName(d)} ${i + 1}（${d.points[0].t.slice(0, 10)} 起）`]),
          o.id && lines.some((d) => d.id === o.id) ? o.id : lines[0].id, "哪条线");
        const lineSel = h("select", { class: "select", "aria-label": "哪一条边" });
        const paintLine = (keep) => {
          const d = lines.find((x) => x.id === sel.value);
          const names = alertLines(d);
          fill(lineSel, ...names.map((n, i) => h("option", { value: String(i), selected: i === keep }, n)));
          lineSel.hidden = names.length < 2;
        };
        sel.addEventListener("change", () => paintLine(0));
        paintLine(o.line || 0);
        extra.append(sel, lineSel);
        read = () => ({ kind: "drawing", id: sel.value, line: Number(lineSel.value) || 0 });
      }
    } else if (k === "volume_ratio") {
      const n = numInput(o.n ?? 5, { min: 1, max: 250, step: 1 });
      n.setAttribute("aria-label", "和前几根的平均量比");
      extra.append(h("span", { class: "ct-cond-word" }, "和前"), n, h("span", { class: "ct-cond-word" }, "根平均比"));
      read = () => {
        const v = Number(n.value);
        if (!Number.isInteger(v) || v < 1 || v > 250) throw new Error("量比的根数要是 1 到 250 的整数");
        return { kind: "volume_ratio", n: v };
      };
    } else if (k === "footprint") {
      const of = meta.orderflow;
      const sideSel = selectEl([["buy", "主动买"], ["sell", "主动卖"]], o.side || "buy", "哪一边");
      const ratio = numInput(o.ratio ?? of.ratio, { min: 1.01, max: 100 });
      const run = numInput(o.run ?? of.run, { min: 1, max: 20, step: 1 });
      // 价位步长：图上正画着同一只、同一周期的足迹图时带上图上当时的步长，算出来的段数和图上一样；
      // 不填按图上同样的办法自动取（图上显示的范围不一样时可能差一档）
      const fp = ctx.cell?.data?.footprint;
      const chartStep = fp?.available && ctx.cell.spec.symbol === ctx.symbol && ctx.cell.spec.period === ctx.period ? fp.step : undefined;
      const stepIn = numInput(o.step ?? chartStep, { min: 0, placeholder: "自动" });
      ratio.setAttribute("aria-label", "失衡倍数");
      run.setAttribute("aria-label", "连续几格");
      stepIn.setAttribute("aria-label", "价位步长（不填就和图上一样自动取）");
      stepIn.title = "价位步长：几分钱算一格。不填就和图上一样自动取";
      // 每个数和它的字连在一起，窄屏上整组换行，不把"连续"和它的输入框拆到两行
      const pair = (...kids) => h("span", { class: "ct-cond-pair" }, ...kids.map((k) => (typeof k === "string" ? h("span", { class: "ct-cond-word" }, k) : k)));
      extra.append(sideSel, pair("倍数", ratio), pair("连续", run, "格"), pair("步长", stepIn));
      read = () => {
        const r = Number(ratio.value), n = Number(run.value);
        const st = stepIn.value.trim() === "" ? null : Number(stepIn.value);
        if (!(r >= 1.01 && r <= 100)) throw new Error("失衡倍数要在 1.01 到 100 之间");
        if (!Number.isInteger(n) || n < 1 || n > 20) throw new Error("连续格数要是 1 到 20 的整数");
        if (st !== null && !(st > 0 && st <= 1000)) throw new Error("价位步长要大于 0（不填就和图上一样自动取）");
        return { kind: "footprint", side: sideSel.value, ratio: r, run: n, ...(st !== null ? { step: st } : {}) };
      };
    }
  };
  kindSel.addEventListener("change", () => { paint({ kind: kindSel.value }); listeners.forEach((fn) => fn()); });
  paint(init && init.kind === first ? init : { kind: first });
  return {
    el: h("span", { class: "ct-operand" }, kindSel, extra),
    read: () => (last = read()),
    kind: () => kindSel.value,
    onKind: (fn) => listeners.push(fn),
    /** 周期换了：画的线要重新列（线是按股票 × 周期存的）。 */
    refresh: () => { if (kindSel.value === "drawing") paint({ kind: "drawing" }); },
    /** 是"数值"时换一个数。 */
    setValue: (v) => { if (kindSel.value === "value") paint({ kind: "value", value: v }); },
    peek: () => last,
  };
}

function conditionRow(ctx, c, onRemove) {
  const meta = ctx.view.meta;
  const left = operandPicker(ctx, "left", c.left);
  const opSel = selectEl(Object.entries(meta.alerts.ops), c.op || "crossing", "怎么比");
  const right = operandPicker(ctx, "right", c.right || { kind: "value" });
  const right2 = operandPicker(ctx, "right", c.right2 || { kind: "value" });
  const amount = numInput(c.amount ?? 3, { min: 0, step: "any" });
  const bars = numInput(c.bars ?? 5, { min: 1, max: 500, step: 1 });
  amount.setAttribute("aria-label", "幅度");
  bars.setAttribute("aria-label", "最近几根");
  const unit = h("span", { class: "ct-cond-word" }, "");
  const moving = h("span", { class: "ct-cond-moving" }, amount, unit, h("span", { class: "ct-cond-word" }, "，最近"), bars,
    h("span", { class: "ct-cond-word" }, "根里"));
  const r2 = h("span", { class: "ct-cond-right2" }, h("span", { class: "ct-cond-word" }, "到"), right2.el);
  const no = h("span", { class: "ct-cond-no" }, "");
  const del = h("button", { class: "icon-btn", type: "button", "aria-label": "去掉这个条件", onClick: onRemove }, icon("close"));
  const layout = () => {
    const op = opSel.value;
    const mv = MOVING.has(op);
    right.el.hidden = mv;
    moving.hidden = !mv;
    unit.textContent = op.endsWith("_pct") ? "%" : "";
    r2.hidden = mv || !(CHANNEL.has(op) && right.kind() !== "drawing");
  };
  const changed = () => ctx.changed && ctx.changed();
  opSel.addEventListener("change", () => { layout(); changed(); });
  right.onKind(() => { layout(); changed(); });
  left.onKind(changed);
  right2.onKind(changed);
  // 左边换成足迹图（数的是段数）：右边还是股价、"上穿"都没有意义，先换成"大于 0"
  left.onKind(() => {
    if (left.kind() !== "footprint") return;
    if (right.kind() === "value") right.setValue(0);
    if (!MOVING.has(opSel.value) && !["greater", "less"].includes(opSel.value)) opSel.value = "greater";
    layout();
  });
  layout();
  const el = h("div", { class: "ct-cond" }, no, h("div", { class: "ct-cond-body" }, left.el, opSel, right.el, moving, r2), del);
  return {
    el,
    setIndex(i, n) { no.textContent = n > 1 ? `${i + 1}` : ""; del.hidden = n < 2; },
    refresh() { left.refresh(); right.refresh(); right2.refresh(); },
    /** 用到 Python 指标没有（只算看得见的那几个操作数）。 */
    usesPython() {
      return left.kind() === "python" || (!right.el.hidden && right.kind() === "python")
        || (!r2.hidden && right2.kind() === "python");
    },
    read() {
      const op = opSel.value;
      const out = { left: left.read(), op };
      if (MOVING.has(op)) {
        const a = Number(amount.value), b = Number(bars.value);
        if (!(a > 0)) throw new Error("涨跌的幅度要大于 0");
        if (!Number.isInteger(b) || b < 1 || b > 500) throw new Error("根数要是 1 到 500 的整数");
        return { ...out, amount: a, bars: b };
      }
      out.right = right.read();
      if (CHANNEL.has(op)) {
        if (out.right.kind === "drawing") {
          const d = (ctx.drawings || []).find((x) => x.id === out.right.id);
          if (d && alertLines(d).length < 2) throw new Error("通道类的条件要选平行通道或矩形（有两条边），或者右边分别填两条边");
        } else out.right2 = right2.read();
      }
      if (JSON.stringify(out.left) === JSON.stringify(out.right)) throw new Error("左右两边一样，条件没有意义");
      return out;
    },
  };
}

/** 一组条件（同时满足才算）。ctx：{ view, symbol, period, cell, drawings, drawing（能不能用画的线）, footprint, lastPrice }。 */
function conditionsEditor(ctx, initial) {
  const max = ctx.view.meta.alerts.max_conditions;
  const box = h("div", { class: "ct-conds" });
  const rows = [];
  const add = h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => { push({}); sync(); } },
    icon("plus"), "再加一个条件（都满足才算）");
  const sync = () => {
    add.hidden = rows.length >= max;
    rows.forEach((r, i) => r.setIndex(i, rows.length));
    if (ctx.changed) ctx.changed();
  };
  function push(c) {
    const r = conditionRow(ctx, c, () => { rows.splice(rows.indexOf(r), 1); r.el.remove(); sync(); });
    rows.push(r);
    box.append(r.el);
  }
  for (const c of initial && initial.length ? initial : [{}]) push(c);
  sync();
  return { el: h("div", { class: "ct-conds-wrap" }, box, add), read: () => rows.map((r) => r.read()),
    refresh: () => rows.forEach((r) => r.refresh()), usesPython: () => rows.some((r) => r.usesPython()) };
}

function lastClose(view, symbol) {
  const c = view.cells.find((x) => x.spec.symbol === symbol && x.bars && x.bars.c.length && !x.bricks);
  if (!c) return undefined;
  const v = c.bars.c[c.bars.c.length - 1];
  return isNum(v) ? Number(v.toFixed(c.digits)) : undefined;
}

// ------------------------------------------------------------ 警报 ----
/** 新建或改一个警报。preset：{ symbol, period, drawing（选中的线）, lines }；onDone(saved) 存好以后调。 */
export async function alertEditor(view, alert, preset = {}, onDone) {
  const meta = view.meta;
  const cell = view.active;
  const symbol = alert?.symbol || preset.symbol || cell?.spec.symbol;
  if (!symbol) { toast("先在图上选一只股票"); return; }
  const owner = view.cells.find((c) => c.spec.symbol === symbol && c.data);
  const stock = owner?.data?.name || symbol;
  const ctx = { view, symbol, period: alert?.period || preset.period || cell?.spec.period || "day", cell: owner || cell,
                drawing: true, footprint: true, lastPrice: lastClose(view, symbol), drawings: [] };
  if (!meta.periods.some((p) => p.id === ctx.period)) ctx.period = "day";
  const loadDrawings = async () => {
    const c = view.cells.find((x) => x.spec.symbol === symbol && x.layerName() === ctx.period && x.drawings.key === `${symbol}|${ctx.period}`);
    if (c) { ctx.drawings = c.drawings.items; return; }
    try { ctx.drawings = (await chartApi.drawings(symbol, ctx.period)).items || []; } catch (e) { ctx.drawings = []; }
  };
  await loadDrawings();
  let initial = alert ? alert.conditions : null;
  if (!initial && preset.drawing) initial = [{ left: { kind: "price" }, op: "crossing", right: { kind: "drawing", id: preset.drawing.id, line: 0 } }];
  if (!initial) initial = [{ left: { kind: "price" }, op: "crossing_up", right: { kind: "value", value: ctx.lastPrice } }];

  const periodSel = selectEl(meta.periods.map((p) => [p.id, p.minute && !meta.minutes_ready ? `${p.name}（分钟 K 线还没接进来）` : p.name,
    p.minute && !meta.minutes_ready]), ctx.period, "周期");
  const conds = conditionsEditor(ctx, initial);
  periodSel.addEventListener("change", async () => { ctx.period = periodSel.value; await loadDrawings(); conds.refresh(); });
  const freqSel = selectEl(Object.entries(meta.alerts.frequencies), alert?.frequency || "once", "频率");
  // 用了 Python 指标：只能按 K 线收盘判断（每根一次，docs/tx-runtime-notes.md 9.2），别的频率变灰；去掉以后换回原来选的
  const pyMeta = meta.alerts.python;
  const pyHint = h("p", { class: "ct-hint", hidden: true },
    `用了 Python 指标：每根 K 线收盘时在运行环境里算一次，每次最多 ${pyMeta.timeout} 秒，超时或出错算这根没判断；运行环境关着时不判断。`);
  let freqBefore = null;
  const syncFreq = () => {
    const py = conds.usesPython();
    for (const opt of freqSel.options) opt.disabled = py && opt.value !== pyMeta.frequency;
    if (py && freqSel.value !== pyMeta.frequency) { freqBefore = freqSel.value; freqSel.value = pyMeta.frequency; }
    if (!py && freqBefore) { freqSel.value = freqBefore; freqBefore = null; }
    pyHint.hidden = !py;
  };
  ctx.changed = syncFreq;
  syncFreq();
  const expSel = selectEl(EXPIRY, alert?.expires_at ? "date" : "", "到期");
  const expDate = h("input", { class: "input", type: "date", "aria-label": "到哪一天", hidden: !alert?.expires_at,
    value: alert?.expires_at ? isoDay(alert.expires_at) : "" });
  expSel.addEventListener("change", () => {
    expDate.hidden = expSel.value !== "date";
    if (!expDate.hidden && !expDate.value) expDate.value = isoDay(Date.now() / 1000 + 7 * 86400);
  });
  const nameIn = h("input", { class: "input", type: "text", maxlength: 40, value: alert?.name || "", placeholder: "不填也行" });
  const msgIn = h("input", { class: "input", type: "text", maxlength: 200, value: alert?.message || "",
    placeholder: "不填就显示条件本身" });
  const sound = h("input", { type: "checkbox", checked: alert ? alert.sound !== false : true });
  const msg = msgEl();
  let close = null;
  const submit = async () => {
    let conditions;
    try { conditions = conds.read(); } catch (e) { showErr(msg, e.message); return; }
    let expires = null;
    if (expSel.value === "date") {
      if (!expDate.value) { showErr(msg, "选一个到期的日子"); return; }
      expires = new Date(`${expDate.value}T23:59:59`).getTime() / 1000;
    } else if (expSel.value) expires = Date.now() / 1000 + Number(expSel.value.slice(0, -1)) * 86400;
    const body = { symbol, period: ctx.period, adjust: owner ? owner.spec.adjust : "qfq", conditions, frequency: freqSel.value,
                   expires_at: expires, name: nameIn.value.trim(), message: msgIn.value.trim(), sound: sound.checked };
    const python = condsUsePython(conditions);
    try {
      const saved = alert ? await chartApi.updateAlert(alert.id, body, python) : await chartApi.createAlert(body, python);
      close();
      const done = `${alert ? "改好了" : "建好了"}：${(saved.texts || []).join("，且 ")}。到了条件会弹出来提醒，不会下单`;
      // 用到分笔的条件、这只又没在录；用了 Python 指标、运行环境现在跑不了：说清会怎样，留到用户关掉
      if (saved.warnings?.length || saved.python_notice) {
        flowNotice(view, done, saved.warnings || [], () => onDone && onDone(saved), saved.python_notice);
      }
      else {
        toast(done);
        if (onDone) onDone(saved);
      }
      view.refreshAlertCount();
    } catch (e) {
      showErr(msg, e.message);
    }
  };
  const body = h("form", { novalidate: true, class: "ct-panel ct-form", onSubmit: (e) => { e.preventDefault(); submit(); } },
    h("p", { class: "ct-desc" }, h("b", {}, stock), ` ${symbol}`),
    field("按哪个周期的 K 线判断", periodSel),
    group("条件", conds.el),
    h("div", { class: "ct-fields ct-fields-2" }, field("多久提醒一次", freqSel), group("到期", h("div", { class: "ct-inline" }, expSel, expDate))),
    pyHint,
    h("div", { class: "ct-fields ct-fields-2" }, field("名字", nameIn), field("提醒的话", msgIn)),
    h("label", { class: "check" }, sound, "触发时响一声"),
    msg,
    h("p", { class: "ct-hint" }, `每 ${meta.alerts.check_seconds} 秒查一次，只在软件开着的时候查；"穿过"要先记下一次的值，建好后的第一次检查不提醒。只是提醒，不会下单。`),
    h("div", { class: "ct-actions" }, h("span", { class: "grow" }),
      h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => close() }, "取消"),
      h("button", { class: "btn btn-small btn-primary", type: "submit" }, alert ? "改好了" : "建好警报")));
  close = sheet(alert ? "改警报" : "新建警报", body, { wide: true });
}

/** 建好了警报，但它要的分笔没在录：说清楚，给去录制的入口。onClose：关掉以后（比如回到警报列表）。 */
function flowNotice(view, done, warnings, onClose, pyNotice) {
  let close = null;
  const go = warnings.length && view.app.has("market")
    ? h("a", { class: "btn btn-small", href: "#/board/sources", onClick: () => close() }, "去录制") : null;
  const pyGo = pyNotice?.link
    ? h("a", { class: "btn btn-small", href: pyNotice.link, onClick: () => close() }, "去打开运行 Python") : null;
  const body = h("div", { class: "ct-panel" },
    h("p", { class: "ct-desc" }, `${done}。`),
    ...warnings.map((w) => h("p", { class: "ct-row-warn" }, w)),
    pyNotice ? h("p", { class: "ct-row-warn" }, pyNotice.text) : null,
    h("div", { class: "ct-actions" }, h("span", { class: "grow" }), go, pyGo,
      h("button", { class: "btn btn-small btn-primary", type: "button", onClick: () => close() }, "知道了")));
  close = sheet("警报建好了", body, { onClose });
}

/** 警报列表和触发记录。 */
export async function alertsSheet(view) {
  const meta = view.meta;
  let tab = "alerts";
  let alerts = [], log = [], lastCheck = null, live = true;
  let close = null;
  const list = h("div", { class: "ct-list" }, h("p", { class: "ct-empty" }, "正在读…"));
  const tabs = tabRow([["alerts", "警报"], ["log", "触发记录"]], tab, (v) => { tab = v; paint(); }, "警报");
  const hint = h("p", { class: "ct-hint" });
  const stockOf = (sym) => view.cells.find((c) => c.spec.symbol === sym && c.data)?.data.name || log.find((x) => x.symbol === sym)?.stock || "";
  const openChart = (sym) => { close(); view.setSymbol(sym); };
  const reopen = () => alertsSheet(view);
  const act = (label, fn) => h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: async () => {
    try {
      const s = await fn();
      alerts = alerts.map((x) => (x.id === s.id ? s : x));
      paint();
      view.refreshAlertCount();
    } catch (e) {
      toast(`${label}没成功：${e.message}`);
    }
  } }, label);
  const alertRow = (a) => {
    const texts = (a.texts || []).join("，且 ");
    // 判断出错、线没了被停掉的：在这一行里说出来（不然只是不响，看不出为什么）
    const trouble = a.status === "paused" && a.state?.reason ? `停了：${a.state.reason}`
      : a.status === "active" && a.state?.error ? `上次没判断成：${a.state.error}` : "";
    return row(
      [h("b", {}, a.name || texts), h("span", { class: `tag${a.status === "active" ? " tag-ok" : ""}` }, STATUS[a.status] || a.status)],
      [a.name ? `${texts} · ` : "",
       h("button", { class: "text-btn", type: "button", onClick: () => openChart(a.symbol) }, `${stockOf(a.symbol)} ${a.symbol}`.trim()),
       ` · ${view.periodName(a.period)} · ${meta.alerts.frequencies[a.frequency] || a.frequency}`,
       a.expires_at ? ` · ${isoDay(a.expires_at)} 到期` : "",
       trouble ? h("span", { class: "ct-row-warn" }, trouble) : ""],
      [a.status === "active" ? act("暂停", () => chartApi.pauseAlert(a.id))
        : a.status === "expired" ? null : act(a.status === "paused" ? "恢复" : "再开", () => chartApi.resumeAlert(a.id, condsUsePython(a.conditions))),
       h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => { close(); alertEditor(view, a, {}, reopen); } }, "改"),
       twoStep("删", async () => {
         try {
           await chartApi.deleteAlert(a.id);
           alerts = alerts.filter((x) => x.id !== a.id);
           paint();
           view.refreshAlertCount();
         } catch (e) {
           toast(`没删掉：${e.message}`);
         }
       })].filter(Boolean));
  };
  const paint = () => {
    if (tab === "log") {
      fill(list, log.length ? log.map((x) => row(
        [h("button", { class: "text-btn", type: "button", onClick: () => openChart(x.symbol) }, h("b", {}, x.stock || x.symbol)),
         h("span", { class: "code" }, x.symbol), h("span", { class: "ct-row-meta" }, fmtTime(x.fired_at))],
        [`${x.message}${isNum(x.price) ? `；当时 ${fmtPrice(x.price)}` : ""}${x.alert ? ` · ${x.alert}` : ""}`,
         x.notes?.length ? h("span", { class: "ct-row-note" }, x.notes.join("；")) : ""]))
        : emptyState({ title: "还没有触发过", text: "警报到了条件会记在这里（留 90 天），页面上也会弹出来、响一声。" }));
      return;
    }
    // 「新建警报」在面板顶上一直有，空的时候不再放第二个
    fill(list, alerts.length ? alerts.map(alertRow) : emptyState({ title: "还没有警报",
      text: "价格穿过一条线、涨跌幅、成交量、指标到了某个值……到了条件会在页面上弹出来、响一声，并记在触发记录里。也可以在图上选中一条画的线，点「设警报」。" }));
  };
  const head = h("div", { class: "ct-sheet-bar" }, tabs.el, h("span", { class: "grow" }),
    h("button", { class: "btn btn-small btn-primary", type: "button", onClick: () => { close(); alertEditor(view, null, {}, reopen); } },
      icon("plus"), "新建警报"));
  close = sheet("警报", h("div", { class: "ct-panel" }, head, list, hint), { wide: true });
  try {
    const [a, l] = await Promise.all([chartApi.alerts(), chartApi.alertLog(0, 200)]);
    alerts = a.alerts || [];
    lastCheck = a.last_check && isNum(a.last_check.at) ? a.last_check : null;      // {at, alerts, fired, errors | error}
    live = a.live !== false;
    log = l.items || [];
    paint();
  } catch (e) {
    fill(list, h("p", { class: "ct-empty" }, `警报没读到：${e.message}`));
  }
  const last = !lastCheck ? "" : lastCheck.error ? `（上次 ${fmtTime(lastCheck.at).slice(-8)} 没查成：${lastCheck.error}）`
    : `（上次 ${fmtTime(lastCheck.at).slice(-8)}${lastCheck.errors ? `，${lastCheck.errors} 个没判断成` : ""}）`;
  fill(hint, `每 ${meta.alerts.check_seconds} 秒查一次${last}，只在软件开着的时候查，关着的那段不补。`,
    live ? "" : "这个实例没有开定时任务，警报不会自动查。", "只是提醒，不会下单。");
}

// ------------------------------------------------------------ 扫一遍 ----
export function scanSheet(view) {
  const meta = view.meta;
  const ctx = { view, symbol: null, period: "day", cell: view.active, drawing: false, footprint: false, drawings: [] };
  const periodSel = selectEl(meta.periods.filter((p) => !p.minute).map((p) => [p.id, p.name]), "day", "周期");
  periodSel.addEventListener("change", () => { ctx.period = periodSel.value; });
  const conds = conditionsEditor(ctx, [{ left: { kind: "price" }, op: "greater",
    right: { kind: "indicator", id: "ma", params: { n1: 20 }, output: "ma1" } }]);
  const pyMeta = meta.alerts.python;
  const pyHint = h("p", { class: "ct-hint", hidden: true },
    `用了 Python 指标：每只在运行环境里算一次，每次最多 ${pyMeta.timeout} 秒，这一遍合起来最多 ${pyMeta.scan_seconds} 秒；运行环境要开着。`);
  ctx.changed = () => { pyHint.hidden = !conds.usesPython(); };
  ctx.changed();
  const msg = msgEl();
  const out = h("div", { class: "ct-scan-out" });
  let close = null;
  const go = h("button", { class: "btn btn-small btn-primary", type: "submit" }, "扫一遍");
  const paint = (res) => {
    const table = h("table", { class: "data ct-scan-table" },
      h("thead", {}, h("tr", {}, h("th", {}, "股票"), h("th", {}, "最新一根"), h("th", {}, "收盘"), h("th", {}, "条件"))),
      h("tbody", {}, ...res.rows.map((r) => h("tr", { class: r.ok ? "is-current" : null },
        h("td", {}, h("button", { class: "text-btn", type: "button", onClick: () => { close(); view.setSymbol(r.symbol, r.name); } }, r.name),
          " ", h("span", { class: "code" }, r.symbol)),
        h("td", {}, r.bar), h("td", {}, fmtPrice(r.close)),
        h("td", { class: "text" }, r.ok ? "都成立" : `${r.conditions.filter((c) => c.ok).length} / ${r.conditions.length} 条成立`)))));
    fill(out,
      h("p", { class: "ct-scan-sum" }, h("b", {}, `${res.matched} / ${res.total}`), ` 只符合：${res.conditions.join("，且 ")}`),
      res.rows.length ? h("div", { class: "table-wrap" }, table) : null,
      res.errors.length ? h("p", { class: "ct-hint" }, `没扫成的：${res.errors.map((e) => `${e.symbol}（${e.error}）`).join("；")}`) : null,
      res.skipped.length ? h("p", { class: "ct-hint" }, `一次最多扫 ${meta.limits.scan} 只，没扫到的：${res.skipped.join("、")}`) : null,
      h("p", { class: "ct-hint" }, res.note));
  };
  const run = async () => {
    let conditions;
    try { conditions = conds.read(); } catch (e) { showErr(msg, e.message); return; }
    showOk(msg, "");
    fill(out, h("p", { class: "ct-empty ct-busy" }, h("span", { class: "spinner" }), "正在扫：每只取一次 K 线，自选股多的时候要几秒"));
    go.disabled = true;
    try {
      paint(await chartApi.scan({ period: periodSel.value, conditions }, condsUsePython(conditions)));
    } catch (e) {
      fill(out);
      showErr(msg, /空的/.test(e.message) ? "自选股是空的：先在「行情」页加几只自选股，再来扫。" : e.message);
    } finally {
      go.disabled = false;
    }
  };
  const body = h("form", { novalidate: true, class: "ct-panel ct-form", onSubmit: (e) => { e.preventDefault(); run(); } },
    h("p", { class: "ct-desc" }, `在自选股（最多 ${meta.limits.scan} 只）最新一根定下来的 K 线上，看这几个条件是不是都成立。`),
    field("周期", periodSel),
    group("条件", conds.el),
    pyHint,
    msg,
    h("div", { class: "ct-actions" }, h("span", { class: "grow" }), go),
    out);
  close = sheet("按条件扫一遍", body, { wide: true });
}

// ------------------------------------------------------------ 笔记 ----
export async function notesSheet(view, cell) {
  if (!cell) return;
  const sym = cell.spec.symbol;
  let items = [];
  let close = null;
  const list = h("div", { class: "ct-list" }, h("p", { class: "ct-empty" }, "正在读笔记…"));
  const reload = () => { cell.markerKey = null; cell.loadMarkers(cell.seq); };
  const goTo = (t) => {
    const i = cell.indexOf(t);
    if (i === null || !cell.chart) return;
    const r = cell.chart.timeScale().getVisibleLogicalRange();
    const w = r ? r.to - r.from : 80;
    cell.chart.timeScale().setVisibleLogicalRange({ from: i - w / 2, to: i + w / 2 });
    close();
  };
  const paint = () => {
    fill(list, items.length ? items.map((n) => row(
      [h("button", { class: "text-btn", type: "button", title: "在图上看这一根", onClick: () => goTo(n.t) }, h("b", {}, n.t))],
      n.text,
      [h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: async () => {
        const text = await askText(`改 ${n.t} 的笔记`, n.text, { multiline: true });
        if (!text) return;
        try {
          const saved = await chartApi.saveNote(sym, n.t, text, n.id);
          items = items.map((x) => (x.id === saved.id ? saved : x));
          paint();
          reload();
        } catch (e) {
          toast(`没改上：${e.message}`);
        }
      } }, "改"),
       twoStep("删", async () => {
         try { await chartApi.deleteNote(n.id); items = items.filter((x) => x.id !== n.id); paint(); reload(); } catch (e) { toast(`没删掉：${e.message}`); }
       })]))
      : h("p", { class: "ct-empty" }, "还没有笔记。在图上双击一根 K 线就能给它记一笔，那一根上会标一个「记」。"));
  };
  const add = h("button", { class: "btn btn-small", type: "button", onClick: () => {
    close();
    view.noteAt(cell, cell.hoverIndex ?? (cell.bars ? cell.bars.t.length - 1 : 0));
  } }, icon("plus"), "给最新一根记一笔");
  close = sheet(`${cell.data?.name || sym} 的笔记`, h("div", { class: "ct-panel" }, list, h("div", { class: "ct-actions" }, add)));
  try {
    items = (await chartApi.notes(sym)).items || [];
    paint();
  } catch (e) {
    fill(list, h("p", { class: "ct-empty" }, `笔记没读到：${e.message}`));
  }
}

// ------------------------------------------------------------ 策略信号 ----
export function signalSheet(view, cell) {
  const meta = view.meta;
  const s = cell.spec;
  let close = null;
  const pick = (id) => {
    s.signal = id;
    cell.markerKey = null;
    cell.loadMarkers(cell.seq);
    view.saveLayout();
    close();
    if (id) toast("图上标出了按这个策略的规则算出的仓位变化（信号），不是推荐");
  };
  const opts = [{ id: null, name: "不显示" }, ...meta.markers.strategies];
  const body = h("div", { class: "ct-panel" },
    h("p", { class: "ct-desc" }, "按回测里那几个策略写明的规则，在图上标出每次仓位变化的那一根：箭头朝上是按规则持有，朝下是按规则空仓。"),
    h("div", { class: "ct-list" }, ...opts.map((o) => row([h("b", {}, o.name), o.id === s.signal ? h("span", { class: "tag tag-ok" }, "现在用的") : null], null,
      [h("button", { class: "btn btn-small", type: "button", onClick: () => pick(o.id) }, o.id === s.signal ? "用着" : "用这个")]))),
    h("p", { class: "ct-hint" }, meta.markers.signal_disclaimer));
  close = sheet("策略信号", body);
}

// ------------------------------------------------------------ 订单流 ----
function marketOf(cell) {
  if (cell.data?.market) return cell.data.market;
  const sym = cell.spec.symbol || "";
  if (/\.(SH|SZ|BJ)$/i.test(sym)) return "CN";
  if (/\.HK$/i.test(sym)) return "HK";
  if (isCrypto(sym)) return "CRYPTO";
  return "US";
}

export function orderflowSheet(view, cell) {
  const meta = view.meta, of = meta.orderflow, s = cell.spec;
  const market = marketOf(cell);
  const fpPeriod = of.footprint_periods.includes(s.period);
  const isFp = s.chart_type === "footprint";
  const cluster = selectEl(Object.entries(of.clusters), s.footprint.cluster, "格子里显示什么");
  const ratio = numInput(s.footprint.ratio ?? of.ratio, { min: 1.01, max: 100 });
  const run = numInput(s.footprint.run ?? of.run, { min: 1, max: 20, step: 1 });
  const noHeat = market === "CN" || market === "HK";
  const heat = h("input", { type: "checkbox", checked: s.heatmap && !noHeat, disabled: noHeat });
  const sample = h("input", { type: "checkbox", checked: s.sample });
  const msg = msgEl();
  let close = null;
  const apply = (type) => {
    const r = Number(ratio.value), n = Number(run.value);
    if (!(r >= 1.01 && r <= 100)) { showErr(msg, "失衡倍数要在 1.01 到 100 之间"); return; }
    if (!Number.isInteger(n) || n < 1 || n > 20) { showErr(msg, "连续格数要是 1 到 20 的整数"); return; }
    s.footprint = { ...s.footprint, cluster: cluster.value, ratio: r, run: n };
    s.heatmap = heat.checked && !noHeat;
    s.sample = sample.checked;
    if (type) { s.chart_type = type; cell.fpStep = null; }
    cell.load({ keep: !type });
    view.paintToolbar();
    view.paintNotes();
    view.saveLayout();
    close();
    if (type === "footprint") footprintHint(view, cell);
  };
  const addInd = (id) => {
    if (s.indicators.some((x) => x.id === id)) { toast("图上已经有了"); return; }
    const spec = meta.indicators.find((x) => x.id === id);
    if (addIndicator(view, cell, { id }, spec ? spec.name : id)) close();
  };
  const switchBtn = isFp
    ? h("button", { class: "btn btn-small", type: "button", onClick: () => apply("candles") }, "换回蜡烛图")
    : h("button", { class: "btn btn-small", type: "button", "aria-disabled": fpPeriod ? null : "true",
      title: fpPeriod ? null : "足迹图只有日线和分钟线",
      onClick: () => { if (!fpPeriod) { toast("足迹图只有日线和分钟线（周线、月线一根里的成交太多）：先换周期"); return; } apply("footprint"); } },
      "换成足迹图");
  const body = h("form", { novalidate: true, class: "ct-panel ct-form", onSubmit: (e) => { e.preventDefault(); apply(null); } },
    h("section", { class: "ct-sec" }, h("h3", {}, "足迹图"),
      h("p", { class: "ct-desc" }, `把每根 K 线按价位分成格，格里是主动买、主动卖的量（A 股是外盘 × 内盘）；`
        + `一格里一边是另一边的几倍算失衡，连续几格失衡标出来。放大到每根够宽时才画格子，窄了按蜡烛画。`),
      h("div", { class: "ct-fields ct-fields-3" }, field("格子里显示", cluster), field("失衡倍数", ratio), field("连续几格", run)),
      h("div", { class: "ct-actions" }, switchBtn)),
    h("section", { class: "ct-sec" }, h("h3", {}, "Delta 和 CVD"),
      h("p", { class: "ct-desc" }, "每根的主动买减主动卖（Delta），和它的累计（CVD）。没有逐笔时由更小周期的 K 线推算，推算的那几根颜色淡一些。"),
      h("div", { class: "ct-actions" },
        h("button", { class: "btn btn-small", type: "button", onClick: () => addInd("delta") }, icon("plus"), "加上 Delta"),
        h("button", { class: "btn btn-small", type: "button", onClick: () => addInd("cvd") }, icon("plus"), "加上 CVD"))),
    h("section", { class: "ct-sec" }, h("h3", {}, "流动性热力图"),
      h("label", { class: "check" }, heat, "在价格背后画挂单的厚薄"),
      h("p", { class: "ct-hint" }, noHeat ? of.heatmap_cn_hk
        : market === "CRYPTO" && view.app.has("market") ? "用行情模块录的币安盘口快照（前 50 档，每分钟一张），录到的那段才有；录的时候「加密货币连盘口一起录」要开着。"
          : of.has_book ? "用行情模块录下来的盘口快照。" : "要行情模块录下来的盘口快照，现在还没有，开了也是空的。")),
    h("section", { class: "ct-sec" }, h("h3", {}, "数据"),
      recordable(s.symbol) && view.app.has("market")
        ? h("p", { class: "ct-desc" }, `${market === "CRYPTO" ? "币安的归集成交" : "A 股的分笔"}用行情模块录下来的（看板的数据源页里开始录），录到的那段才有；`
          + "别的 K 线按蜡烛画，Delta 按推算。", " ", h("a", { class: "text-btn", href: "#/board/sources", onClick: () => close() }, "去录制"))
        : h("p", { class: "ct-desc" }, of.has_trades ? "逐笔成交：行情模块录下来的那段才有。" : of.no_trades),
      h("label", { class: "check" }, sample, "用示例数据看看样子"),
      h("p", { class: "ct-hint" }, of.sample_note)),
    msg,
    h("div", { class: "ct-actions" }, h("span", { class: "grow" }),
      h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => close() }, "取消"),
      h("button", { class: "btn btn-small btn-primary", type: "submit" }, "用这些设置")));
  close = sheet("订单流", body, { wide: true });
}

/** 导出 Parquet 卡住了（哪里都 import 不到 pyarrow）：说清原因，给一步过去的地方（去装包 / 去打开运行环境），或者改导 CSV。
 *  text、link 是后端回的（server/chart/api.py 的 parquet_writer）。 */
export function parquetHelp(view, text, link) {
  let close = null;
  const go = link ? h("a", { class: "btn btn-small btn-primary", href: link, onClick: () => close() },
    link.endsWith("/packages") ? "去装 pyarrow" : "去打开运行 Python") : null;
  const body = h("div", { class: "ct-panel" },
    h("p", { class: "ct-desc" }, text),
    h("div", { class: "ct-actions" }, h("span", { class: "grow" }),
      h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => close() }, "关上"),
      h("button", { class: "btn btn-small", type: "button", onClick: () => { close(); view.exportData("csv"); } }, "改成导出 CSV"),
      go));
  close = sheet("导出 Parquet 要 pyarrow", body);
}

/** 刚换成足迹图：没有逐笔成交时说一声（图按普通蜡烛画，免得以为坏了）。 */
export function footprintHint(view, cell) {
  const of = view.meta.orderflow;
  // A 股有行情模块录的分笔：录没录到、为什么退回蜡烛，取图以后写在图下，这里不先说
  if (view.app.has("market") && recordable(cell.spec.symbol)) return;
  if (!of.has_trades && !cell.spec.sample) toast(`${of.no_trades}想先看看样子，可以在这格的菜单「订单流」里打开示例数据。`);
}

// ------------------------------------------------------------ 砖形图这类的格子 ----
export function brickSheet(view, cell) {
  const s = cell.spec, type = s.chart_type, d = cell.data;
  const keys = BRICK_FIELDS[type];
  if (!keys) return;
  const o = s.chart_options || {};
  const auto = d?.box?.size;
  const source = selectEl([["close", "收盘价"], ["ohlc", "最高价、最低价"]], o.source || "close", "按什么价格");
  const box = numInput(o.box ?? "", { min: 0, step: "any", placeholder: auto && !o.box ? `自动（现在 ${fmtPrice(auto)}）` : "自动" });
  const reversal = numInput(o.reversal ?? 3, { min: 1, max: 20, step: 1 });
  const lines = numInput(o.lines ?? 3, { min: 1, max: 10, step: 1 });
  const msg = msgEl();
  let close = null;
  const apply = () => {
    const next = {};
    if (keys.includes("source")) next.source = source.value;
    if (keys.includes("box") && box.value.trim()) {
      const v = Number(box.value);
      if (!(v > 0)) { showErr(msg, "格子大小要是正数；空着就是自动"); return; }
      next.box = v;
    }
    if (keys.includes("reversal")) {
      const v = Number(reversal.value);
      if (!Number.isInteger(v) || v < 1 || v > 20) { showErr(msg, "转向格数要是 1 到 20 的整数"); return; }
      next.reversal = v;
    }
    if (keys.includes("lines")) {
      const v = Number(lines.value);
      if (!Number.isInteger(v) || v < 1 || v > 10) { showErr(msg, "新价线根数要是 1 到 10 的整数"); return; }
      next.lines = v;
    }
    s.chart_options = next;
    cell.load({ keep: false });
    view.saveLayout();
    close();
  };
  const boxLabel = type === "kagi" ? "转向幅度（价格）" : "格子大小（价格）";
  const body = h("form", { novalidate: true, class: "ct-panel ct-form", onSubmit: (e) => { e.preventDefault(); apply(); } },
    h("div", { class: "ct-fields" },
      keys.includes("source") ? field("按什么价格", source) : null,
      keys.includes("box") ? field(boxLabel, box, "空着就是自动：取窗口里最后一根的 ATR(14)，取整到最小变动价位。") : null,
      keys.includes("reversal") ? field("转向要走几格", reversal) : null,
      keys.includes("lines") ? field("看最近几根", lines) : null),
    msg,
    h("div", { class: "ct-actions" }, h("span", { class: "grow" }),
      h("button", { class: "btn btn-small btn-primary", type: "submit" }, "改好了")));
  close = sheet(view.typeName(type), body);
}

// ------------------------------------------------------------ 盘口梯 ----
/** 右边的盘口梯：卖五到买五，条的长短是这一档的量（只用 transform 缩放），旁边是累计量。
 *  价格按比昨收高低上涨跌色（涨跌色只表示涨跌），量条是中性灰。只是看，不能在这里下单。 */
export function paintDom(side, res, cell) {
  const name = cell.data?.name || res.symbol;
  const head = h("div", { class: "ct-side-head" }, h("b", {}, "盘口"), h("span", { class: "ct-side-sub" }, name));
  if (!res.rows || !res.rows.length) {
    fill(side, head, h("p", { class: "ct-side-note" }, res.note || "没有盘口"));
    return;
  }
  const digits = cell.digits;
  const max = res.max || 1;
  const asks = res.rows.filter((r) => r.ask !== undefined);
  const bids = res.rows.filter((r) => r.bid !== undefined);
  const line = (r, ask) => {
    const v = ask ? r.ask : r.bid;
    return h("div", { class: `ct-dom-row ${ask ? "is-ask" : "is-bid"}` },
      h("span", { class: "ct-dom-bar", style: { "--w": String(Math.max(0, Math.min(1, v / max))) }, "aria-hidden": "true" }),
      h("span", { class: `ct-dom-p ${isNum(res.prev_close) ? dirClass(r.price - res.prev_close) : ""}` }, fmtPrice(r.price, digits)),
      h("span", { class: "ct-dom-v" }, fmtQty(v)),
      h("span", { class: "ct-dom-c" }, fmtQty(ask ? r.ask_cum : r.bid_cum)));
  };
  const bestAsk = asks.length ? asks[asks.length - 1].price : null;
  const bestBid = bids.length ? bids[0].price : null;
  const spread = isNum(bestAsk) && isNum(bestBid) ? bestAsk - bestBid : null;
  const outer = isNum(res.outer) && isNum(res.inner)
    ? h("p", { class: "ct-dom-sum" }, `外盘 ${fmtQty(res.outer)} · 内盘 ${fmtQty(res.inner)}`,
      isNum(res.outer_pct) ? h("span", {}, `（外盘占 ${res.outer_pct}%）`) : null) : null;
  fill(side, head,
    h("div", { class: "ct-dom-cols", "aria-hidden": "true" }, h("span", {}, "价格"), h("span", {}, "量"), h("span", {}, "累计")),
    h("div", { class: "ct-dom", role: "table", "aria-label": "五档盘口" },
      ...asks.map((r) => line(r, true)),
      h("div", { class: "ct-dom-spread" }, spread === null ? "—" : `价差 ${fmtPrice(spread, digits)}`),
      ...bids.map((r) => line(r, false))),
    outer,
    h("p", { class: "ct-side-note" }, res.note || ""),
    res.at ? h("p", { class: "ct-side-note" }, `${fmtTime(res.at).slice(-8)} 的快照，几秒刷新一次`) : null);
}
