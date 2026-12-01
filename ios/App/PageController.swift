import UIKit
import WebKit

/// 唯一的界面：一个铺满全屏的网页视图。刘海、底部横条处的留白由页面自己用 env(safe-area-inset-*) 处理。
final class PageController: UIViewController, WKNavigationDelegate, WKUIDelegate {
    private var webView: WKWebView!
    private var pageURL: URL?
    private var firstLoad = true

    /// 和页面的纸面同色（浅色 #EEF1F5、深色 #0E131B，跟着系统切换），启动画面也用它：页面出来之前不闪白
    private static let paper = UIColor(named: "LaunchBackground") ?? .systemBackground

    private static func makeWebView() -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()          // 页面的本地设置（主题、涨跌配色）要留着
        let webView = WKWebView(frame: UIScreen.main.bounds, configuration: configuration)
        webView.scrollView.contentInsetAdjustmentBehavior = .never   // 铺满全屏，安全区由页面自己处理
        webView.scrollView.bounces = false                   // 页面本身不滚动，滚的是里面的内容区
        webView.allowsBackForwardNavigationGestures = true
        webView.allowsLinkPreview = false
        webView.isOpaque = false
        webView.backgroundColor = paper
        webView.scrollView.backgroundColor = paper
        #if DEBUG
        if #available(iOS 16.4, *) { webView.isInspectable = true }   // 调试版可以用 Mac 上的 Safari 检查页面
        #endif
        return webView
    }

    override func loadView() {
        let webView = PageController.makeWebView()
        webView.navigationDelegate = self
        webView.uiDelegate = self
        self.webView = webView
        view = webView
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        Launch.mark("网页视图已建好")
        LocalServer.shared.whenReady { [weak self] state in self?.show(state) }
    }

    private func show(_ state: LocalServer.State) {
        switch state {
        case .starting:
            break
        case let .ready(url):
            pageURL = url
            webView.load(URLRequest(url: url))
            if Launch.detailed { watchForContent(deadline: Date().addingTimeInterval(5)) }
        case let .failed(message):
            webView.loadHTMLString(PageController.messagePage("看盘助手没能启动：<br>" + PageController.escape(message)),
                                   baseURL: nil)
        }
    }

    /// 回到前台后服务的地址可能变了（原来的端口被占了）：变了就重新打开页面。
    func serverMayHaveMoved(to url: URL?) {
        guard let url, url != pageURL else { return }
        pageURL = url
        webView.load(URLRequest(url: url))
    }

    private func isOwnPage(_ url: URL) -> Bool {
        guard let pageURL else { return false }
        return url.scheme == pageURL.scheme && url.host == pageURL.host && url.port == pageURL.port
    }

    /// 新闻原文等外部链接交给 Safari 打开，不在 App 里跳走。
    private func openOutside(_ url: URL) {
        UIApplication.shared.open(url)
    }

    // MARK: - WKNavigationDelegate

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.allow)
            return
        }
        let scheme = url.scheme?.lowercased() ?? ""
        if (scheme == "http" || scheme == "https") && !isOwnPage(url) {
            openOutside(url)
            decisionHandler(.cancel)
        } else {
            decisionHandler(.allow)                     // 自己的页面、about:blank（出错提示页）
        }
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        if Launch.detailed { Launch.mark("开始显示 \(webView.url?.absoluteString ?? "空白页")") }
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        if Launch.detailed { Launch.mark("开始载入 \(webView.url?.absoluteString ?? "空白页")") }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if Launch.detailed { Launch.mark("载入完成 \(webView.url?.absoluteString ?? "空白页")") }
        if firstLoad, let url = webView.url, isOwnPage(url) {
            firstLoad = false
            Launch.mark("页面载入完成")
            if Launch.detailed { logPageTimings() }
        }
    }

    // MARK: - 启动耗时（只在设了 KANPAN_LAUNCH_TIMING 时）

    /// 每 10 毫秒看一次页面的 #app 里有没有内容（页面拿到 /api/status 后才画出外壳），有了就记一笔。
    private func watchForContent(deadline: Date) {
        webView.evaluateJavaScript("(document.getElementById('app')||{}).childElementCount||0") { [weak self] value, _ in
            guard let self else { return }
            if let count = value as? Int, count > 0 {
                Launch.mark("页面内容已出现")
            } else if Date() < deadline {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.01) { self.watchForContent(deadline: deadline) }
            }
        }
    }

    /// 页面自己记的时间线：导航从什么时候开始、每个文件什么时候取完（都换算成距进程启动的毫秒数）。
    private func logPageTimings() {
        let script = """
        (function(){var o=performance.timeOrigin,r=[];
        var n=performance.getEntriesByType('navigation')[0];
        if(n)r.push(['页面 HTML',n.startTime,n.responseEnd,n.domContentLoadedEventEnd]);
        performance.getEntriesByType('resource').forEach(function(e){r.push([e.name.replace(location.origin,''),e.startTime,e.responseEnd])});
        performance.getEntriesByType('paint').forEach(function(e){r.push([e.name,e.startTime,e.startTime])});
        return JSON.stringify({origin:o,rows:r});})()
        """
        webView.evaluateJavaScript(script) { value, _ in
            guard let text = value as? String, let data = text.data(using: .utf8),
                  let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let origin = object["origin"] as? Double, let rows = object["rows"] as? [[Any]] else { return }
            let base = origin - Launch.startEpochMs
            NSLog("看盘助手启动 页面导航开始于 +%d ms", Int(base))
            for row in rows {
                guard let name = row.first as? String, row.count >= 3,
                      let begin = row[1] as? Double, let end = row[2] as? Double else { continue }
                var line = String(format: "看盘助手启动 文件 %@：+%d → +%d ms", name, Int(base + begin), Int(base + end))
                if row.count > 3, let dcl = row[3] as? Double { line += String(format: "（DOMContentLoaded +%d ms）", Int(base + dcl)) }
                NSLog("%@", line)
            }
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        // 连不上自己的服务（比如刚从后台回来、端口被收回）：确认服务在跑，再打开一次。
        // 别的失败不管：被新的载入顶掉（-999）、外部链接被我们拦下交给 Safari（WebKit 的 102）等。
        let nsError = error as NSError
        let unreachable: Set<Int> = [NSURLErrorCannotConnectToHost, NSURLErrorNetworkConnectionLost, NSURLErrorTimedOut,
                                     NSURLErrorNotConnectedToInternet]
        guard nsError.domain == NSURLErrorDomain, unreachable.contains(nsError.code),
              let failed = nsError.userInfo[NSURLErrorFailingURLErrorKey] as? URL, isOwnPage(failed) else { return }
        LocalServer.shared.ensureRunning { [weak self] url in
            guard let self, let url else { return }
            self.pageURL = url
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.webView.load(URLRequest(url: url)) }
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        // 在后台待久了，系统可能回收网页进程，回来时是一片白：重新打开
        if let pageURL { webView.load(URLRequest(url: pageURL)) }
    }

    // MARK: - WKUIDelegate

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        // target="_blank" 的链接：App 里没有「新窗口」，交给 Safari
        if let url = navigationAction.request.url { openOutside(url) }
        return nil
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "好", style: .default) { _ in completionHandler() })
        present(alert, animated: true)
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in completionHandler(false) })
        alert.addAction(UIAlertAction(title: "确定", style: .default) { _ in completionHandler(true) })
        present(alert, animated: true)
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let alert = UIAlertController(title: nil, message: prompt, preferredStyle: .alert)
        alert.addTextField { $0.text = defaultText }
        alert.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in completionHandler(nil) })
        alert.addAction(UIAlertAction(title: "确定", style: .default) { [weak alert] _ in
            completionHandler(alert?.textFields?.first?.text)
        })
        present(alert, animated: true)
    }

    // MARK: - 出错时的提示页

    private static func messagePage(_ body: String) -> String {
        """
        <!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>
        <style>body{margin:0;height:100vh;display:grid;place-items:center;padding:24px;box-sizing:border-box;
        font:15px/1.7 -apple-system,'PingFang SC',sans-serif;background:#EEF1F5;color:#4D5B74}
        @media (prefers-color-scheme: dark){body{background:#0E131B;color:#AAB4C3}}</style>
        <body><div>\(body)</div></body>
        """
    }

    private static func escape(_ text: String) -> String {
        text.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
    }
}
