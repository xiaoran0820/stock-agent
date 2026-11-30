// Service Worker：只缓存应用外壳（页面、脚本、样式、图标），让"添加到主屏幕"后能秒开。
// 行情、新闻、对话等接口一律走网络，从不缓存——过期的行情比没有行情更危险。
const CACHE = "kanpan-shell-v2";
const SHELL = ["/", "/css/app.css", "/js/main.js", "/manifest.webmanifest", "/icons/icon-192.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  // 网络优先：拿得到新版本就用新版本并更新缓存；断网时退回缓存里的外壳
  event.respondWith(
    fetch(event.request).then((resp) => {
      if (resp.ok) {
        const copy = resp.clone();
        caches.open(CACHE).then((c) => c.put(event.request, copy));
      }
      return resp;
    }).catch(async () => {
      const hit = await caches.match(event.request);
      if (hit) return hit;
      // 只有打开页面本身才退回缓存的外壳；脚本、样式等取不到就如实失败，不能拿页面 HTML 冒充
      const shell = event.request.mode === "navigate" ? await caches.match("/") : null;
      return shell || Response.error();
    }),
  );
});
