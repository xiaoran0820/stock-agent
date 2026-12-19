// 导出到 Colab、导回结果（后端 server/runtime/colab.py，说明在 docs/tx-runtime-notes.md 9.1）。
//
// 导出：笔记本「…」菜单 →「导出到 Colab…」弹框。先说清带上去什么（几格代码、选的数据文件、辅助代码；不带密钥），
// 用到 q、像是写了密钥的先提醒；导出以后给下载按钮和在 Colab 里怎么跑。
// 导回：列表页「导回 Colab 的结果」选压缩包；核对不过的说清是哪一样对不上，提示留着直到关掉。
// Colab 的入口只写官方 FAQ 里有的（File 菜单里的 Upload notebook）。没有在真的 Colab 上跑过，弹框里如实写。

import { fill, fmtAgo, h, icon, openMenu, openSheet, toast } from "../ui.js";
import { download, rt } from "./api.js";

function fmtBytes(n) {
  if (typeof n !== "number" || !(n >= 0)) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

const seconds = (iso) => Date.parse(iso) / 1000;

async function fetchFile(jobId, file) {
  try {
    download(await rt.colabFile(jobId, file.name), file.name);
  } catch (e) {
    toast(`没下载下来：${e.message}`);
  }
}

function warningBox(lines) {
  if (!lines || !lines.length) return null;
  return h("div", { class: "notice-box rt-colab-warn" }, ...lines.map((t) => h("p", {}, t)));
}

function steps(exp) {
  const nb = exp.files.find((f) => f.name.endsWith(".ipynb"));
  const data = exp.files.find((f) => f.name.endsWith("-data.zip"));
  return h("ol", { class: "rt-colab-steps" },
    h("li", {}, "打开 Colab（colab.research.google.com），在 File 菜单里选 Upload notebook，选下载的 ",
      h("code", {}, nb ? nb.name : ".ipynb"), "。"),
    h("li", {}, "从上到下一格一格跑。", data ? h("span", {}, "跑到「上传数据」那一格，选下载的 ", h("code", {}, data.name), "。") : null),
    h("li", {}, "最后一格会下载 ", h("code", {}, `${exp.job_id}-result.zip`),
      "。回到这里的笔记本列表，点「导回 Colab 的结果」选它。"));
}

/** 「导出到 Colab…」弹框。editor 是正在开着的 NotebookEditor（导出前先把没存的存上）。 */
export async function openColabExport(editor) {
  const body = h("div", { class: "rt-form rt-colab" }, h("p", {}, "正在看要带上去的东西……"));
  const close = openSheet("导出到 Colab", body);
  if (editor.dirty) await editor.save();
  if (editor.conflict || editor.dirty) {
    fill(body, h("p", {}, "这个笔记本还有改动没存上（上面有提示），存好了再导出。"),
      h("div", { class: "rt-form-actions" }, h("button", { class: "btn btn-small", type: "button", onClick: close }, "知道了")));
    return;
  }
  let plan;
  try {
    plan = await rt.colabPlan(editor.id);
  } catch (e) {
    fill(body, h("p", { class: "rt-form-error", role: "alert" }, `没取到：${e.message}`));
    return;
  }
  const picks = new Set();
  const fileList = plan.files.length
    ? h("ul", { class: "rt-colab-files" }, ...plan.files.map((f) => {
      const box = h("input", { type: "checkbox", onChange: (e) => { if (e.target.checked) picks.add(f.name); else picks.delete(f.name); } });
      // 名字和大小放在复选框右边的同一栏里，长路径在这一栏里折行，不掉到复选框底下（390 宽时出过）；
      // 两段之间的空格给读屏用（标签的名字是把文字连起来念的）
      return h("li", {}, h("label", { class: "check rt-colab-check" }, box,
        h("span", {}, h("span", { class: "rt-colab-file" }, f.name), " ",
          h("span", { class: "hint" }, `${fmtBytes(f.size)} · ${f.embed ? "打进笔记本" : "另给压缩包，在 Colab 里上传"}`))));
    }))
    : h("p", { class: "hint" }, "工作目录里还没有文件。");
  const warn = [...plan.warnings];
  if (plan.uses_q) warn.unshift("这个笔记本用到了 q（QPan金融终端的研究接口）：它读的是这台电脑上的数据仓，Colab 上没有，用到 q 的格子在 Colab 上会报错。");
  const error = h("p", { class: "rt-form-error", role: "alert", hidden: true });
  const go = h("button", { class: "btn btn-primary btn-small", type: "button" }, "导出");
  go.addEventListener("click", async () => {
    go.disabled = true;
    go.textContent = "正在导出……";
    error.hidden = true;
    try {
      const exp = await rt.colabExport(editor.id, [...picks]);
      done(exp);
    } catch (e) {
      error.textContent = e.message;
      error.hidden = false;
      go.disabled = false;
      go.textContent = "导出";
    }
  });
  fill(body,
    h("p", {}, `导出一个 Colab 能直接打开的 .ipynb：这个笔记本的 ${plan.code_cells} 格代码`,
      plan.text_cells ? `、${plan.text_cells} 格文字` : "", "原样带过去（输出清掉），前面加一格 QPan金融终端的辅助代码（全文看得到）。",
      "在 Colab 上跑完，最后一格会下载一个结果压缩包，拿回这里导回：格子新写的文件会放到工作目录的 colab 文件夹下。"),
    h("div", { class: "rt-colab-group" }, h("h3", {}, "一起带上的数据文件"),
      h("p", { class: "hint" }, "格子里用相对路径读的文件。小的打进笔记本，大的另给一个压缩包。"), fileList),
    warningBox(warn),
    h("p", { class: "hint" }, "不带任何密钥：AI 接口、数据源、通知渠道的设置都不会放进去；格子或数据里有你存在 QPan金融终端里的密钥，会拒绝导出。"),
    h("p", { class: "hint" }, plan.not_on_real_colab),
    error,
    h("div", { class: "rt-form-actions" }, h("button", { class: "btn btn-small", type: "button", onClick: close }, "不导了"), go));

  function done(exp) {
    fill(body,
      h("p", {}, "导出好了。先把下面的文件下载下来："),
      h("div", { class: "rt-colab-downloads" }, ...exp.files.map((f) =>
        h("button", { class: "btn btn-small", type: "button", onClick: () => fetchFile(exp.job_id, f) },
          `下载${f.what}（${fmtBytes(f.size)}）`))),
      steps(exp),
      warningBox(exp.warnings),
      h("p", { class: "hint" }, `任务号 ${exp.job_id}；导回时核对代码和数据的指纹：在 Colab 上改了格子、多跑了别的代码，结果就导不回来。`),
      h("p", { class: "hint" }, exp.not_on_real_colab),
      h("div", { class: "rt-form-actions" }, h("button", { class: "btn btn-primary btn-small", type: "button", onClick: close }, "好了")));
  }
}

/** 列表页底下「放到 Colab 上跑的」：导出过的任务和导回的情况。没有导出过就不显示。 */
export function colabSection(view, exports) {
  if (!exports || !exports.length) return null;
  const rows = exports.map((exp) => {
    const got = exp.imported;
    const status = got
      ? h("span", { class: "rt-colab-state is-back" }, `导回了 · ${fmtAgo(seconds(got.imported))}`)
      : h("span", { class: "rt-colab-state" }, "等结果");
    const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${exp.title}」的操作`, "aria-haspopup": "menu",
      onClick: () => openMenu(more, [
        ...exp.files.map((f) => ({ label: `下载${f.what}`, onClick: () => fetchFile(exp.job_id, f) })),
        { separator: true },
        { label: "删掉这条记录…", onClick: () => confirmForget(view, exp) },        // 弹框里说清删了会怎样
      ], "导出的任务的操作") }, icon("more"));
    const summary = got && got.summary && got.summary.text;
    return h("li", { class: "rt-colab-row" },
      h("div", { class: "rt-colab-main" },
        h("span", { class: "rt-nb-row-name" }, exp.title),
        h("span", { class: "rt-nb-row-meta" }, `导出于 ${fmtAgo(seconds(exp.created))}`),
        status,
        summary ? h("span", { class: "hint rt-colab-summary" }, summary) : null),
      more);
  });
  return h("section", { class: "rt-colab-list" },
    h("h2", { class: "rt-colab-title" }, "放到 Colab 上跑的"),
    h("ul", { class: "rt-nb-list panel" }, ...rows));
}

function confirmForget(view, exp) {
  const body = h("div", { class: "rt-form" });
  const close = openSheet("删掉这条记录", body);
  fill(body,
    h("p", {}, `删掉「${exp.title}」的导出记录和文件？删了以后，这个任务在 Colab 上跑出来的结果就导不回来了`,
      exp.imported ? "（已经导回的文件不受影响）。" : "。"),
    h("div", { class: "rt-form-actions" },
      h("button", { class: "btn btn-small", type: "button", onClick: close }, "不删"),
      h("button", { class: "btn btn-small", type: "button", onClick: async () => {
        close();
        try {
          await rt.colabDelete(exp.job_id);
          toast("删掉了");
        } catch (e) {
          toast(`没删掉：${e.message}`);
        }
        view.renderList(view.seq);
      } }, icon("trash"), "删掉")));
}

/** 导回：选好的压缩包交给后端核对。成功了提示一句；不收的说清原因，留在页面上直到关掉。 */
export async function importColabResult(view, file, slot) {
  const status = h("p", { class: "hint", role: "status" }, `正在导回「${file.name}」（${fmtBytes(file.size)}）……`);
  fill(slot, status);
  try {
    const res = await rt.colabImport(file);
    fill(slot);
    toast(res.again ? "这个结果之前已经导回过了" : `导回了：${res.text}`);
    view.renderList(view.seq);
  } catch (e) {
    const box = h("div", { class: "error-box", role: "alert" },
      h("strong", {}, `没有导回「${file.name}」`), h("p", {}, e.message),
      h("div", {}, h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => fill(slot) }, "知道了")));
    fill(slot, box);
  }
}
