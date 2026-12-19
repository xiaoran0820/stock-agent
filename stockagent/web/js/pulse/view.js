// 占位：真正的页面由做这个模块的会话写（docs/qfin-plan.md 3.2）。后端没有 "pulse" 这个功能时入口不显示，这一页不会被打开。
export default class PulseView {
  constructor(app) {
    this.app = app;
    this.el = document.createElement("section");
    this.el.className = "view view-pulse";
  }

  show() {}
}
