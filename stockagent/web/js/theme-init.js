// 在页面渲染前定好主题和涨跌配色，避免闪一下。偏好只存在本机浏览器里。
// 默认深色（终端版，2026-12-08 起；以前选过的照旧）、红涨绿跌。根元素上的 data-theme、data-up-color 由 app.css 读。
(function () {
  var root = document.documentElement;
  function read(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function apply() {
    var pref = read("sa-theme") || "dark";
    var dark = pref === "dark" || (pref === "auto" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    root.dataset.theme = dark ? "dark" : "light";
    root.dataset.upColor = read("sa-updown") === "green-up" ? "green-up" : "red-up";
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
