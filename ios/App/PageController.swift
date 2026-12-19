import SafariServices
import UIKit
import WebKit

/// 唯一的界面：一个铺满全屏的网页视图。刘海、底部横条处的留白由页面自己用 env(safe-area-inset-*) 处理。
/// 外壳另外做几件网页自己做不到的事（理由和依据见 docs/mobile-ux.md）：
/// - 键盘弹出时把网页视图的底边移到键盘上沿，页面真的变矮（和安卓一样，main.js 据此收起底部导航）；
/// - 点状态栏回到顶部（网页里滚动的是内容区，不是整页）；
/// - 外部链接在 App 里用 Safari 视图打开；
/// - 页面选了浅色或深色时，状态栏、键盘、弹窗跟着一致；页面要求时播放触感反馈。
final class PageController: UIViewController, WKNavigationDelegate, WKUIDelegate, UIScrollViewDelegate {
    private var webView: WKWebView!
    private var pageURL: URL?
    private var firstLoad = true
    /// 键盘（连同它上面的工具条）盖住屏幕底部的高度；没有键盘时是 0
    private var keyboardOverlap: CGFloat = 0
    /// 键盘升降时的一小段时间里，把整页的滚动位置钉在 0（见 pinPageScroll）
    private var pinPageUntil = Date.distantPast
    private var pageOffsetWatch: NSKeyValueObservation?
    /// 只用来接「点状态栏回到顶部」的滚动视图，垫在网页下面，看不见
    private let statusBarCatcher = UIScrollView()

    /// 和页面的纸面同色（浅色 #EEF1F5、深色 #0E131B，跟着外观切换），启动画面也用它：页面出来之前不闪白
    private static let paper = UIColor(named: "LaunchBackground") ?? .systemBackground

    private static func makeWebView(messages: WKScriptMessageHandler) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()          // 页面的本地设置（主题、涨跌配色）要留着
        // 页面载入前放一个标记：页面据此知道自己在 App 里（设置页的说法、连接断了时的提示，见 web/js/ui.js 的 inApp）
        configuration.userContentController.addUserScript(WKUserScript(
            source: "window.kanpanShell = { platform: 'ios' };", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        configuration.userContentController.add(messages, name: "kanpan")   // 页面发来的：触感反馈、选了哪种外观
        let webView = WKWebView(frame: UIScreen.main.bounds, configuration: configuration)
        webView.scrollView.contentInsetAdjustmentBehavior = .never   // 铺满全屏，安全区由页面自己处理
        webView.scrollView.bounces = false                   // 页面本身不滚动，滚的是里面的内容区
        webView.scrollView.scrollsToTop = false              // 点状态栏回到顶部由 statusBarCatcher 接，只能有一个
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
        // 键盘的通知要比网页视图先登记：系统按登记的先后通知，我们先把网页视图缩到键盘上沿，WebKit 再看时键盘
        // 已经不压着它，就不会去推整页。反过来的话，WebKit 先把整页往上推，我们再缩，画面会上下跳一下（逐帧录屏看到过）。
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(keyboardWillChangeFrame(_:)),
                           name: UIResponder.keyboardWillChangeFrameNotification, object: nil)
        center.addObserver(self, selector: #selector(keyboardWillHide(_:)), name: UIResponder.keyboardWillHideNotification, object: nil)
        let root = UIView(frame: UIScreen.main.bounds)
        root.backgroundColor = PageController.paper          // 键盘升起的那一瞬，网页视图下面露出来的也是纸面色
        let webView = PageController.makeWebView(messages: WeakMessageHandler(self))
        webView.navigationDelegate = self
        webView.uiDelegate = self
        setUpStatusBarCatcher(in: root)
        root.addSubview(webView)
        self.webView = webView
        view = root
        pageOffsetWatch = webView.scrollView.observe(\.contentOffset) { [weak self] scrollView, _ in
            self?.pinPageScroll(scrollView)
        }
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        Launch.mark("网页视图已建好")
        LocalServer.shared.whenReady { [weak self] state in self?.show(state) }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        let bounds = view.bounds
        let frame = CGRect(x: 0, y: 0, width: bounds.width, height: max(0, bounds.height - keyboardOverlap))
        if webView.frame != frame { webView.frame = frame }
    }

    // MARK: - 键盘

    /// 键盘弹出、换高度（中英文、表情）、转屏时：网页视图的底边移到键盘上沿。WKWebView 自己的做法是保持页面高度、
    /// 把整页往上推，标题栏会被推出屏幕；页面变矮以后它就不用推了（docs/mobile-ux.md 第 1 条）。
    @objc private func keyboardWillChangeFrame(_ note: Notification) {
        guard isViewLoaded, let end = (note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? NSValue)?.cgRectValue,
              let screen = view.window?.screen else { return }
        pinPageUntil = Date().addingTimeInterval(1)
        let frame = view.convert(end, from: screen.coordinateSpace)
        let bottom = view.bounds.maxY
        // 贴着屏幕底边的才让位：iPad 上浮动的小键盘、拆开的键盘不让位
        let docked = frame.maxY >= bottom - 1 && frame.minY < bottom
        setKeyboardOverlap(docked ? bottom - frame.minY : 0)
    }

    /// 收键盘时也按通知里键盘最后的位置算：接了实体键盘时软键盘收起，上面那条工具条还留在屏幕底部，也要让开。
    @objc private func keyboardWillHide(_ note: Notification) {
        keyboardWillChangeFrame(note)
    }

    private func setKeyboardOverlap(_ overlap: CGFloat) {
        let value = max(0, overlap.rounded())
        guard value != keyboardOverlap else { return }
        keyboardOverlap = value
        // 立刻换到新高度，不跟着键盘的动画走：网页视图改尺寸时页面是一次排好的，动画只会把旧画面拉伸
        UIView.performWithoutAnimation {
            view.setNeedsLayout()
            view.layoutIfNeeded()
        }
    }

    /// 网页视图刚缩完的那一下，WebKit 还按旧的尺寸以为输入框被键盘挡着，把整页往上推了一个键盘的高度，
    /// 随后又动画着推回来：逐帧录屏看到整页掉下半屏再滑回去（记录的滚动位置先是 380 再回到 0）。
    /// 页面本身从不滚动（滚的是里面的内容区），所以键盘升降后的 1 秒里，整页的滚动位置一变就放回 0；
    /// 双指把页面放大了的时候不管（那时得能挪动）。
    private func pinPageScroll(_ scrollView: UIScrollView) {
        guard Date() < pinPageUntil, scrollView.contentOffset != .zero,
              scrollView.zoomScale <= scrollView.minimumZoomScale + 0.001 else { return }
        scrollView.contentOffset = .zero
    }

    // MARK: - 点状态栏回到顶部

    /// 系统把「点状态栏」交给屏幕上唯一一个 scrollsToTop 的滚动视图，还要它不在最顶上才会来问。
    /// 网页里滚动的是内容区，所以放一个自己的：比自己高一点、停在 1 的位置，被问到时转告页面，自己不动。
    private func setUpStatusBarCatcher(in root: UIView) {
        let catcher = statusBarCatcher
        catcher.frame = CGRect(x: 0, y: 0, width: root.bounds.width, height: 1)
        catcher.autoresizingMask = [.flexibleWidth]
        catcher.contentSize = CGSize(width: 1, height: 3)
        catcher.contentOffset = CGPoint(x: 0, y: 1)
        catcher.showsVerticalScrollIndicator = false
        catcher.scrollsToTop = true
        catcher.delegate = self
        root.addSubview(catcher)          // 先加，网页视图后加、盖在它上面
    }

    func scrollViewShouldScrollToTop(_ scrollView: UIScrollView) -> Bool {
        guard scrollView === statusBarCatcher else { return true }
        webView.evaluateJavaScript("window.dispatchEvent(new Event('kanpan:scrolltop'))")   // 见 web/js/main.js
        return false
    }

    // MARK: - 页面发来的消息

    /// 只认自己页面发来的：{haptic: 种类} 播放触感反馈；{theme: auto/light/dark} 是设置页里选的外观。
    fileprivate func received(_ message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, let url = message.frameInfo.request.url, isOwnPage(url),
              let body = message.body as? [String: Any] else { return }
        if let kind = body["haptic"] as? String { Haptics.play(kind) }
        if let theme = body["theme"] as? String { follow(theme: theme) }
    }

    /// 页面选了浅色或深色（不跟随系统）时，状态栏的字、键盘、弹窗、Safari 视图都按它来，
    /// 不然系统是深色、页面是浅色时，状态栏的白字落在浅色的纸面上就看不见了。
    private func follow(theme: String) {
        let style: UIUserInterfaceStyle = theme == "light" ? .light : theme == "dark" ? .dark : .unspecified
        // 设在窗口上：弹出来的（提示框、Safari 视图）和状态栏都在窗口里
        if let window = view.window {
            if window.overrideUserInterfaceStyle != style { window.overrideUserInterfaceStyle = style }
        } else {
            overrideUserInterfaceStyle = style
        }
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
            webView.loadHTMLString(PageController.messagePage("QPan金融终端没能启动：<br>" + PageController.escape(message)),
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

    /// 新闻原文等外部链接：在 App 里用 Safari 视图打开，系统默认样式，看完点「关闭」或从左边缘划回来
    /// （docs/mobile-ux.md 第 4 条）。不是网页的链接交给系统。
    private func openOutside(_ url: URL) {
        let scheme = url.scheme?.lowercased() ?? ""
        guard scheme == "http" || scheme == "https" else {
            UIApplication.shared.open(url)
            return
        }
        guard presentedViewController == nil else { return }      // 已经开着一个（连点了两下）
        let safari = SFSafariViewController(url: url)
        safari.dismissButtonStyle = .close
        present(safari, animated: true)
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
            NSLog("QPan金融终端启动 页面导航开始于 +%d ms", Int(base))
            for row in rows {
                guard let name = row.first as? String, row.count >= 3,
                      let begin = row[1] as? Double, let end = row[2] as? Double else { continue }
                var line = String(format: "QPan金融终端启动 文件 %@：+%d → +%d ms", name, Int(base + begin), Int(base + end))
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
        // target="_blank" 的链接：App 里没有「新窗口」，用 Safari 视图打开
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

/// 页面要求的触感反馈（docs/mobile-ux.md 第 5 条）：加减自选是轻的碰撞类；回测类的事做完 / 失败是通知类的成功 / 出错
/// （指南「Playing haptics」：通知类报告一件事的结果）。系统设置里关了「系统触感反馈」时不会震。
enum Haptics {
    static func play(_ kind: String) {
        switch kind {
        case "light": UIImpactFeedbackGenerator(style: .light).impactOccurred()
        case "success": UINotificationFeedbackGenerator().notificationOccurred(.success)
        case "error": UINotificationFeedbackGenerator().notificationOccurred(.error)
        default: break
        }
    }
}

/// WKUserContentController 会一直拉着收消息的对象：中间隔一层弱引用，免得网页视图和控制器互相拉住。
private final class WeakMessageHandler: NSObject, WKScriptMessageHandler {
    weak var target: PageController?

    init(_ target: PageController) { self.target = target }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.received(message)
    }
}
