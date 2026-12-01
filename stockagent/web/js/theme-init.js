// 在页面渲染前定好主题和涨跌配色，避免闪一下。偏好只存在本机浏览器里。
(function () {
  var root = document.documentElement;
  function read(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function apply() {
    var pref = read("sa-theme") || "auto";
    var dark = pref === "dark" || (pref === "auto" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    root.dataset.theme = dark ? "dark" : "light";
    root.dataset.updown = read("sa-updown") === "green-up" ? "green-up" : "red-up";
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#0E131B" : "#EEF1F5");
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
