// 研究页里和 Colab 有关的两样：导出以后的那张卡片（下载笔记本和数据压缩包、怎么在 Colab 里打开、指纹），导回结果的按钮。
// 说明（怎么打开、还没在真的 Colab 上跑过、这次导出带了什么）都取后端：GET /api/research/colab 的 what，导出结果的 describe、warnings。
// 下载、导回走运行环境的接口（docs/tx-runtime-notes.md 9.1），要带运行环境的口令（api.js 自动带）。

import { fill, h, icon, toast } from "../ui.js";
import { qa, saveResponse } from "./api.js";
import { bytes, errorView, notes, panel, when } from "./common.js";

let whatCache = null;
/** GET colab 的 what（怎么打开、哪些能导、还没在真的 Colab 上跑过、强化学习调参的轮次），读一次就记住。 */
export function colabWhat() {
  if (!whatCache) whatCache = qa.colab().then((r) => r.what || {}).catch((e) => { whatCache = null; throw e; });
  return whatCache;
}

/** 导出结果的卡片。exp：导出接口的返回（job_id、title、files、downloads、describe、warnings、fingerprints、imported）。 */
export function exportCard(ctx, exp, { onImported = null } = {}) {
  const how = h("div", { class: "q-slot" });
  colabWhat().then((w) => {
    fill(how, w.how && w.how.length ? h("ol", { class: "q-steps" }, ...w.how.map((s) => h("li", {}, s))) : null,
      w.not_run_on_colab ? h("p", { class: "hint" }, w.not_run_on_colab) : null);
  }).catch(() => {});
  const files = (exp.downloads || []).map((f) => downloadButton(exp.job_id, f));
  const fp = exp.fingerprints || {};
  const imported = exp.imported;
  const imp = importButton(ctx, onImported);
  return panel(exp.title || `放到 Colab 上：${exp.job_id}`, { aside: `任务号 ${exp.job_id}${exp.created ? ` · ${when(exp.created)} 导出` : ""}`,
    tools: imported ? [h("span", { class: "tag tag-ok" }, "已经导回")] : [] },
  h("div", { class: "q-pad q-colab" },
    h("div", { class: "q-row" }, ...files, imp.el),
    imp.out,
    how,
    exp.warnings && exp.warnings.length ? h("div", { class: "notice-box" }, ...exp.warnings.map((w) => h("p", {}, w))) : null,
    exp.describe && exp.describe.length ? notes(exp.describe) : null,
    h("p", { class: "hint q-mono-line" }, `指纹：代码 ${fp.code || "—"} · 参数 ${fp.params || "—"} · 数据 ${fp.data || "—"}（导回时逐个核对，对不上就拒收）`),
    imported && imported.summary ? importedLine(ctx, imported.summary) : null));
}

/** 下载导出的一个文件（笔记本、数据压缩包）：带口令取，再存成文件。 */
export function downloadButton(jobId, f) {
  return h("button", { class: "btn btn-small", type: "button", onClick: async () => {
    try {
      await saveResponse(await qa.colabFile(jobId, f.name), f.name);
    } catch (e) {
      toast(`没下载下来：${e.message}`);
    }
  } }, icon("external"), `下载${f.what || f.name}（${bytes(f.size)}）`);
}

/** 导回以后的一句话（后端的 summary.text）和"看这次运行"。偷看未来的检查没过时用提示框。 */
export function importedLine(ctx, summary) {
  return h("div", { class: summary.lookahead_ok === false ? "notice-box" : "q-done" },
    h("p", {}, summary.text || "导回了"),
    summary.run_id ? h("button", { class: "btn btn-small", type: "button", onClick: () => ctx.go(`runs/${encodeURIComponent(summary.run_id)}`) },
      icon("history"), "看这次运行") : null);
}

/** 「导回结果」：选 Colab 上下载的结果压缩包，交给运行环境核对指纹，再由研究模块算评估或回测、记成一次运行。
 *  返回 { el（按钮）, out（导回的结果、出错的提示，放在按钮那一行下面）}。 */
export function importButton(ctx, onDone) {
  const input = h("input", { type: "file", accept: ".zip,application/zip", hidden: true });
  const btn = h("button", { class: "btn btn-small", type: "button", onClick: () => input.click() }, icon("history"), "导回结果");
  const out = h("div", { class: "q-import-out" });
  input.addEventListener("change", async () => {
    const file = input.files && input.files[0];
    input.value = "";
    if (!file) return;
    btn.disabled = true;
    fill(out, h("span", { class: "hint" }, `正在核对、导回 ${file.name}……`));
    try {
      const res = await qa.colabImport(file);
      const summary = (res.imported && res.imported.summary) || {};
      fill(out, h("div", { class: summary.lookahead_ok === false ? "notice-box" : "q-done" },
        h("p", {}, res.again ? "这份结果以前导回过，没有再记一次。" : "", summary.text || res.text || "导回了", res.ran_in ? `（在${res.ran_in}跑的）` : ""),
        summary.run_id ? h("button", { class: "btn btn-small", type: "button", onClick: () => ctx.go(`runs/${encodeURIComponent(summary.run_id)}`) },
          icon("history"), "看这次运行") : null));
      toast("导回了");
      if (onDone) onDone(res);
    } catch (e) {
      fill(out, errorView(e));
    }
    btn.disabled = false;
  });
  return { el: h("span", { class: "q-import" }, btn, input), out };
}
