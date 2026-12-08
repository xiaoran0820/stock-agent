// 在页面渲染前定好主题和涨跌配色，避免闪一下。偏好只存在本机浏览器里（全局的；工作区单独设的见下面 workspaceLook）。
// 默认深色（终端版，2026-12-08 起；以前选过的照旧）、红涨绿跌。根元素上的 data-theme、data-up-color 由 app.css 读。
(function () {
  var root = document.documentElement;
  function read(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  // 宽屏时内容区是工作区：当前工作区单独设的外观、涨跌颜色优先（main.js 存在 sa-ws-look，见 js/workspace/settings.js）。
  // 窄屏一页一页地显示时没有工作区，只用全局的。"窄" 和 main.js 的 pageQuery 是同一条（max-width: 899px），
  // 不写成 min-width: 900px：缩放后宽度带小数（899.5）时两条都不成立，两边会对不上
  function workspaceLook() {
    try {
      if (window.matchMedia("(max-width: 899px)").matches) return {};
      var v = JSON.parse(read("sa-ws-look") || "{}");
      return v && typeof v === "object" ? v : {};
    } catch (e) {
      return {};
    }
  }
  function apply() {
    var ws = workspaceLook();
    var mine = read("sa-theme");
    // 认不出的值按默认（深色）：和 main.js 用的 workspace/settings.js 的 globalValue 一样
    var pref = ws.theme === "dark" || ws.theme === "light" || ws.theme === "auto" ? ws.theme
      : mine === "light" || mine === "auto" ? mine : "dark";
    var up = ws.updown === "red-up" || ws.updown === "green-up" ? ws.updown : read("sa-updown");
    var dark = pref === "dark" || (pref === "auto" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    root.dataset.theme = dark ? "dark" : "light";
    root.dataset.upColor = up === "green-up" ? "green-up" : "red-up";
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#050506" : "#F3F1ED");      // 页面底色（app.css 的 --bg）
    // iPhone 版 App：告诉外壳这里选的外观，状态栏的字、键盘、弹窗跟着一致（见 ios/App/PageController.swift）
    try { window.webkit.messageHandlers.kanpan.postMessage({ theme: pref }); } catch (e) { /* 不在 App 里 */ }
  }
  apply();
  window.__applyTheme = apply;
  try {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
      var before = root.dataset.theme;
      apply();
      if (before !== root.dataset.theme) window.dispatchEvent(new Event("themechange"));
    });
  } catch (e) { /* 旧浏览器不支持监听，忽略 */ }
})();
