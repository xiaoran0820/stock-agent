// 示例模块的页面（tests/runtime_fixtures/hello_echo）：点「问一下」调它自己的后端 /api/hello_echo/ping。
// 软件自己的东西用绝对路径引用（/js/…），模块自己的文件用相对路径（./…）。
import { request } from "/js/api.js";
import { h, toast } from "/js/ui.js";

export default class HelloEchoPage {
  constructor(app) {
    this.app = app;
    this.input = h("input", { class: "input he-input", value: "你好", maxlength: "200", "aria-label": "要回的话" });
    this.out = h("p", { class: "he-out", role: "status" }, "还没问过。");
    this.el = h("section", { class: "view view-hello-echo" },
      h("p", { class: "hint" }, "这是从文件装上的示例模块：这一页和它的后端接口都是模块自己带的。"),
      h("form", { class: "he-form", onSubmit: (e) => { e.preventDefault(); this.ping(); } },
        this.input, h("button", { class: "btn btn-primary btn-small", type: "submit" }, "问一下")),
      this.out);
  }

  show() {}

  async ping() {
    try {
      const r = await request("GET", `/api/hello_echo/ping?text=${encodeURIComponent(this.input.value)}`);
      this.out.textContent = `后端回：${r.echo}（一共问了 ${r.count} 次）`;
    } catch (e) {
      toast(`没问成：${e.message}`);
    }
  }
}
