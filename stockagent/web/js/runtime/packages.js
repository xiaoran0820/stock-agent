// 运行环境 →「装包」（#/runtime/packages）。后端 server/runtime/packages.py，说明在 docs/tx-runtime-notes.md 第 6 节。
//
// 打开它的人想做的是"装上一个包、马上在笔记本里用"，所以从上往下：装的地方 → 正在装的进度（pip 的输出原样、能停）
// → 结果（装上了什么；哪些笔记本的内核要重启才用得上，给按钮）→ 装了的 → 软件自带的（不用装、版本不能换）。
// pip 要联网、会跑别人的代码：只有点了「装上」才跑。安装包版装不了，直接说为什么、去哪里能做。
// 失败的说明留着直到点「知道了」或者下一次装；成功的提示过几秒自己走（ui.js 的 toast）。

import { fill, h, icon, openMenu, openSheet, toast } from "../ui.js";
import { rt } from "./api.js";

const POLL_MS = 800;
const canonical = (name) => String(name).toLowerCase().replace(/[-_.]+/g, "-");

function seconds(n) {
  const s = Math.max(0, Math.round(n));
  return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
}

export class PackagesPanel {
  constructor(view) {
    this.view = view;
    this.state = null;
    this.timer = 0;
    this.active = false;
    this.dismissed = null;                  // 点过「知道了」的那一次（started 时间）
    this.run = null;                        // 正在装的那一块（runBox）
    this.input = h("input", { class: "input rt-pk-input", type: "text", spellcheck: "false", autocomplete: "off",
      autocapitalize: "off", placeholder: "polars duckdb==1.1", "aria-label": "要装的包" });
    this.go = h("button", { class: "btn btn-primary", type: "submit" }, "装上");
    this.form = h("form", { class: "rt-pk-form", onSubmit: (e) => { e.preventDefault(); this.install(); } }, this.input, this.go);
    this.formError = h("p", { class: "rt-form-error", role: "alert", hidden: true });
    this.jobSlot = h("div", { class: "rt-pk-job" });
    this.listSlot = h("div", { class: "rt-pk-lists" });
    this.el = h("div", { class: "rt-pk" });
  }

  async show() {
    this.active = true;
    if (!this.state) fill(this.el, h("p", { class: "hint" }, "正在读装了哪些包……"));
    await this.load();
  }

  stop() {
    this.active = false;
    clearTimeout(this.timer);
  }

  async load() {
    clearTimeout(this.timer);
    let state;
    try {
      state = await rt.packages();
    } catch (e) {
      if (!this.active) return;
      fill(this.el, h("div", { class: "error-box", role: "alert" }, `装包的情况没取到：${e.message}`,
        h("div", {}, h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => this.load() }, "再试一次"))));
      return;
    }
    if (!this.active) return;
    const was = this.state && this.state.job;
    this.state = state;
    const running = state.job && state.job.state === "running";
    // 正在装的时候只换进度那一块（输入框里的字、列表的滚动都别动）；装完了整页重画（装了的列表变了）
    if (running && was && was.state === "running" && this.el.contains(this.jobSlot)) this.paintJob();
    else this.render();
    if (running) this.timer = setTimeout(() => this.load(), POLL_MS);
    else if (was && was.state === "running") this.announce(state.job);
  }

  render() {
    const s = this.state;
    const parts = [this.installBox(), this.installedBox(), this.bundledBox(),
      h("p", { class: "hint rt-pk-where" }, "装过的包记在 ", h("code", {}, s.requirements),
        "（pip 的写法，一行一个），装在单独的环境 ", h("code", {}, s.env.path), " 里。")];
    fill(this.el, ...parts);
    this.paintJob();
  }

  installBox() {
    const s = this.state;
    if (!s.can) {
      return h("section", { class: "rt-set panel" },
        h("div", { class: "rt-set-head" }, h("h2", {}, "装第三方包")),
        h("p", { class: "notice-box" }, s.why));
    }
    const running = s.job && s.job.state === "running";
    this.input.disabled = running;
    this.go.disabled = running;
    return h("section", { class: "rt-set panel" },
      h("div", { class: "rt-set-head" }, h("h2", {}, "装第三方包")),
      h("p", { class: "hint" }, "给笔记本和 Python 指标、策略用。写包名，空格隔开；要指定版本就紧跟在名字后面（polars==1.2）。",
        "点了「装上」才联网下载（从 PyPI，或者你在 pip 设置里配的镜像）。软件自带的包不用装，版本也不能换。"),
      h("p", { class: "notice-box" }, s.warning),
      this.form, this.formError, this.jobSlot);
  }

  installedBox() {
    const s = this.state;
    if (!s.can && !s.installed.length) return null;
    const stale = s.env.exists && s.env.stale;
    const rows = s.installed.map((d) => {
      const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${d.name}」的操作`, "aria-haspopup": "menu",
        onClick: () => openMenu(more, [{ label: "卸掉…", onClick: () => this.confirmUninstall(d) }], "装了的包的操作") }, icon("more"));
      return h("li", { class: "rt-pk-row" },
        h("div", { class: "rt-pk-main" },
          h("span", { class: "rt-pk-name" }, d.name), h("span", { class: "rt-pk-ver" }, d.version),
          h("span", { class: "tag" }, d.requested ? "你装的" : "跟着装的"),
          d.summary ? h("span", { class: "hint rt-pk-summary" }, d.summary) : null),
        s.can && !stale ? more : null);
    });
    return h("section", { class: "rt-set panel" },
      h("div", { class: "rt-set-head" }, h("h2", {}, "装了的"), s.installed.length ? h("span", { class: "hint" }, `${s.installed.length} 个`) : null),
      stale ? h("p", { class: "notice-box" }, `装包用的环境是 Python ${s.env.python || "?"} 建的，软件现在用的是 ${s.python}：`
        + "这些包现在用不上。下次装包时会重建环境，照记录把你装的一起装回。") : null,
      rows.length ? h("ul", { class: "rt-pk-list" }, ...rows)
        : h("p", { class: "hint" }, "还没装过。装上的包和跟着装上的依赖都会列在这里。"));
  }

  bundledBox() {
    const list = this.state.bundled || [];
    if (!list.length) return null;
    return h("section", { class: "rt-set panel" },
      h("details", { class: "rt-pk-bundled" },
        h("summary", {}, h("span", {}, `软件自带的 ${list.length} 个包`), h("span", { class: "hint" }, "不用装，版本不能换")),
        h("p", { class: "rt-pk-bundled-list" }, list.map((d) => `${d.name} ${d.version}`).join(" · "))));
  }

  // ------------------------------------------------------------ 正在装、装完 ----
  paintJob() {
    const job = this.state.job;
    if (!job || (job.state !== "running" && this.dismissed === job.started)) { this.run = null; fill(this.jobSlot); return; }
    const what = job.action === "install" ? "装" : "卸";
    const text = job.log.join("\n") || "（还没有输出）";
    if (job.state === "running") {
      // 每 0.8 秒轮询一次：只改字，不换元素。换掉的话「停下」按到一半会丢（按下和松开落在两个元素上），键盘焦点也会丢
      if (!this.run || this.run.started !== job.started || !this.jobSlot.contains(this.run.box)) this.run = this.runBox(job);
      const r = this.run;
      const phase = job.phase ? job.phase.replace(/^正在(装|卸)：/, `正在${what}：`) : `正在${what}：${job.packages.join("、")}`;
      if (r.phase.textContent !== phase) r.phase.textContent = phase;
      r.elapsed.textContent = seconds(Date.now() / 1000 - job.started);
      if (r.log.textContent !== text) {
        const stick = r.log.scrollTop + r.log.clientHeight >= r.log.scrollHeight - 8;   // 看着最后一行的才跟着滚
        r.log.textContent = text;
        if (stick) r.log.scrollTop = r.log.scrollHeight;
      }
      return;
    }
    this.run = null;
    const log = h("pre", { class: "rt-pk-log", tabindex: "0", "aria-label": "pip 的输出" }, text);
    const output = h("details", { class: "rt-pk-output" }, h("summary", {}, "pip 的输出"), log);
    const close = h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => { this.dismissed = job.started; fill(this.jobSlot); } }, "知道了");
    if (job.state === "failed") {
      fill(this.jobSlot, h("div", { class: "error-box rt-pk-result", role: "alert" },
        h("strong", {}, job.action === "install" ? `没装上：${job.packages.join("、")}` : `没卸掉：${job.packages.join("、")}`),
        h("p", {}, job.error),
        job.conflict && job.conflict.length ? h("ul", { class: "rt-pk-conflict" }, ...job.conflict.map((c) => h("li", {}, c))) : null,
        output, h("div", {}, close)));
      return;
    }
    if (job.state === "cancelled") {
      fill(this.jobSlot, h("div", { class: "notice-box rt-pk-result" }, h("p", {}, job.error || "停下了"), output, h("div", {}, close)));
      return;
    }
    fill(this.jobSlot, h("div", { class: "rt-pk-done rt-pk-result" }, ...this.doneLines(job), this.restartBlock(), output, h("div", {}, close)));
  }

  /** 正在装的那一块：建一次，之后轮询只改里面的字。读屏只念阶段（耗时每秒都变，念出来太吵）。 */
  runBox(job) {
    const phase = h("span", { role: "status" });
    const elapsed = h("span", { class: "hint" });
    const stop = h("button", { class: "btn btn-small", type: "button", onClick: (e) => this.cancel(e.currentTarget) }, "停下");
    const log = h("pre", { class: "rt-pk-log", tabindex: "0", "aria-label": "pip 的输出" });
    const box = h("div", { class: "rt-pk-run" }, h("div", { class: "rt-pk-run-head" }, phase, elapsed, stop), log);
    fill(this.jobSlot, box);
    return { started: job.started, phase, elapsed, stop, log, box };
  }

  doneLines(job) {
    const r = job.result || {};
    if (job.action === "uninstall") {
      const gone = (r.uninstalled || []).map((d) => `${d.name} ${d.version}`);
      return [h("p", {}, gone.length ? `卸掉了：${gone.join("、")}` : "卸掉了")];
    }
    const asked = new Set(job.packages.map((p) => canonical(p.match(/^[A-Za-z0-9._-]+/)[0])));
    const mine = (r.installed || []).filter((d) => asked.has(canonical(d.name)));
    const deps = (r.installed || []).filter((d) => !asked.has(canonical(d.name)));
    const out = [];
    if (mine.length || deps.length) {
      out.push(h("p", {}, "装好了：", mine.map((d) => `${d.name} ${d.version}`).join("、") || "（你要的都已经有了）",
        deps.length ? h("span", { class: "hint" }, `　跟着装上的：${deps.map((d) => `${d.name} ${d.version}`).join("、")}`) : null));
    }
    if ((r.bundled || []).length) out.push(h("p", {}, `${r.bundled.join("、")} 是软件自带的，不用装。`));
    if ((r.already || []).length) out.push(h("p", {}, `${r.already.join("、")} 以前装过了。`));
    if (!out.length) out.push(h("p", {}, "装好了。"));
    return out;
  }

  /** 装、卸以前就开着的内核：重启以后才跟上。给按钮，不用跑到笔记本里去点。 */
  restartBlock() {
    const s = this.state;
    const list = s.restart || [];
    const others = s.other_sessions || [];
    if (!list.length && !others.length) return null;
    return h("div", { class: "rt-pk-restart" },
      list.length ? h("p", {}, "这些笔记本的内核是这次装、卸以前起的，重启以后才跟上（变量会清空）：") : null,
      list.length ? h("ul", {}, ...list.map((k) => h("li", {},
        h("a", { class: "text-btn", href: `#/runtime/nb/${k.id}` }, k.name),
        h("button", { class: "btn btn-small", type: "button", onClick: (e) => this.restart(k, e.currentTarget) }, "重启")))) : null,
      others.length ? h("p", { class: "hint" }, `另有 ${others.length} 个别处开着的 Python（${others.slice(0, 3).join("、")}${others.length > 3 ? "……" : ""}）`
        + "也是这次装、卸以前起的，下次重新打开时才跟上。") : null);
  }

  announce(job) {
    if (job.state === "ok") toast(job.action === "install" ? "装好了" : "卸掉了");
  }

  // ---------------------------------------------------------------- 操作 ----
  async install() {
    const items = this.input.value.split(/[\s,，、]+/).filter(Boolean);
    this.formError.hidden = true;
    if (!items.length) { this.input.focus(); return; }
    this.go.disabled = true;
    try {
      this.dismissed = null;
      await rt.pkgInstall(items);
      this.input.value = "";
    } catch (e) {
      this.formError.textContent = e.message;
      this.formError.hidden = false;
      this.go.disabled = false;
      return;
    }
    await this.load();
  }

  async cancel(btn) {
    btn.disabled = true;
    btn.textContent = "正在停……";
    try {
      await rt.pkgCancel();
    } catch (e) {
      toast(`没停下：${e.message}`);
    }
    await this.load();
  }

  confirmUninstall(d) {
    const body = h("div", { class: "rt-form" });
    const close = openSheet("卸掉这个包", body);
    const go = h("button", { class: "btn btn-small", type: "button", onClick: async () => {
      go.disabled = true;
      try {
        this.dismissed = null;
        await rt.pkgUninstall([d.name]);
        close();
        await this.load();
      } catch (e) {
        go.disabled = false;
        error.textContent = e.message;
        error.hidden = false;
      }
    } }, icon("trash"), "卸掉");
    const error = h("p", { class: "rt-form-error", role: "alert", hidden: true });
    fill(body,
      h("p", {}, `卸掉「${d.name} ${d.version}」？只卸它自己，跟着它装上的依赖留着。用到它的笔记本要重启内核。`),
      error,
      h("div", { class: "rt-form-actions" }, h("button", { class: "btn btn-small", type: "button", onClick: close }, "不卸"), go));
  }

  async restart(k, btn) {
    btn.disabled = true;
    btn.textContent = "正在重启……";
    try {
      await rt.restart(k.id);
      toast(`「${k.name}」的内核重启了`);
    } catch (e) {
      toast(`没重启成：${e.message}`);
    }
    await this.load();
  }
}
