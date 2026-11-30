"""看盘助手 iPhone App 的原生外壳。

整个后端（行情、新闻、回测、强化学习、AI 对话）都在 App 里：启动时在后台线程起 stockagent 的服务（只监听 127.0.0.1，
见 stockagent/embedded.py），再用一个铺满全屏的 WKWebView 打开页面。

没有用 Toga：它的窗口自带一条原生标题栏，网页控件也按安全区排版；这里要页面铺满整个屏幕，刘海、底部横条处的留白
由页面自己用 env(safe-area-inset-*) 处理（网页版本来就这样适配了手机）。所以直接用 rubicon-objc 调 UIKit 和 WebKit。

Briefcase 的 iOS 模板（main.m）先运行这个模块，再调用 UIApplicationMain(..., "PythonAppDelegate")，
所以这里要定义名叫 PythonAppDelegate 的类，并把 asyncio 的事件循环接到 iOS 的主循环上。
"""

from __future__ import annotations

import ctypes
import os
import threading
import traceback
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from rubicon.objc import (Block, NSInteger, NSObject, ObjCBlock, ObjCClass, ObjCProtocol, ns_from_py, objc_const, objc_id,
                          objc_method)
from rubicon.objc.eventloop import RubiconEventLoop, iOSLifecycle
from rubicon.objc.runtime import load_library

uikit = load_library("UIKit")
load_library("WebKit")

NSURL = ObjCClass("NSURL")
NSURLRequest = ObjCClass("NSURLRequest")
UIAlertAction = ObjCClass("UIAlertAction")
UIAlertController = ObjCClass("UIAlertController")
UIApplication = ObjCClass("UIApplication")
UIColor = ObjCClass("UIColor")
UIResponder = ObjCClass("UIResponder")
UISceneConfiguration = ObjCClass("UISceneConfiguration")
UIScreen = ObjCClass("UIScreen")
UIViewController = ObjCClass("UIViewController")
UIWindow = ObjCClass("UIWindow")
WKWebView = ObjCClass("WKWebView")
WKWebViewConfiguration = ObjCClass("WKWebViewConfiguration")
WKWebsiteDataStore = ObjCClass("WKWebsiteDataStore")
WKNavigationDelegate = ObjCProtocol("WKNavigationDelegate")
WKUIDelegate = ObjCProtocol("WKUIDelegate")
UIWindowSceneDelegate = ObjCProtocol("UIWindowSceneDelegate")
UIWindowSceneSessionRoleApplication = objc_const(uikit, "UIWindowSceneSessionRoleApplication")

ALLOW, CANCEL = 1, 0                     # WKNavigationActionPolicy
ALERT_STYLE = 1                          # UIAlertControllerStyleAlert
ACTION_DEFAULT, ACTION_CANCEL = 0, 1     # UIAlertActionStyle
INSET_NEVER = 2                          # UIScrollViewContentInsetAdjustmentNever

PAGE_STYLE = ("margin:0;height:100vh;display:grid;place-items:center;padding:24px;box-sizing:border-box;"
              "font:15px/1.7 -apple-system,'PingFang SC',sans-serif;background:#0E131B;color:#AAB4C3")
LIGHT_STYLE = "@media (prefers-color-scheme: light){body{background:#EEF1F5!important;color:#4D5B74!important}}"


def _page(body: str) -> str:
    return (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<style>{LIGHT_STYLE}</style><body style=\"{PAGE_STYLE}\"><div>{body}</div></body>")


class _State:
    """整个 App 共用的东西（ObjC 对象要有 Python 这边的引用拉着，否则会被释放）。"""
    loop = None
    server = None
    url: str | None = None
    error: str | None = None
    webview = None
    delegate = None
    window = None
    controller = None


STATE = _State()


def data_dir() -> Path:
    # App 沙盒里的 Library/Application Support：不会出现在"文件"App 里，会随 iCloud/电脑备份
    return Path.home() / "Library" / "Application Support" / "看盘助手"


def start_server() -> None:
    """后台线程：起服务。pandas 等在手机上第一次导入要几秒，不能放在主线程里卡住界面。"""
    try:
        from stockagent.embedded import EmbeddedServer

        STATE.server = EmbeddedServer(data_dir())
        STATE.url = STATE.server.start()
        print(f"看盘助手服务已启动：{STATE.url}", flush=True)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        STATE.error = f"{type(exc).__name__}: {exc}"
    STATE.loop.call_soon_threadsafe(show_page)


def show_page() -> None:
    """主线程：服务好了就打开页面；启动失败就把原因显示出来。"""
    if STATE.webview is None:
        return                                   # 界面还没建好；建好时会再调一次
    if STATE.url:
        STATE.webview.loadRequest(NSURLRequest.requestWithURL(NSURL.URLWithString(STATE.url)))
    elif STATE.error:
        STATE.webview.loadHTMLString(_page(f"看盘助手没能启动：<br>{escape(STATE.error)}"), baseURL=None)


def is_own_page(url: str) -> bool:
    if not STATE.url:
        return False
    a, b = urlsplit(url), urlsplit(STATE.url)
    return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port)


def open_outside(url) -> None:
    """新闻原文等外部链接交给 Safari 打开，不在 App 里跳走。"""
    UIApplication.sharedApplication.openURL(url, options={}, completionHandler=None)


class WebDelegate(NSObject, protocols=[WKUIDelegate, WKNavigationDelegate]):
    """WKWebView 的两个代理：决定哪些链接在 App 里打开，以及显示 JS 的 alert / confirm。"""

    @objc_method
    def webView_decidePolicyForNavigationAction_decisionHandler_(self, webview, action, handler) -> None:
        decide = ObjCBlock(handler, None, NSInteger)
        url = str(action.request.URL.absoluteString)
        scheme = urlsplit(url).scheme
        if scheme in ("http", "https") and not is_own_page(url):
            open_outside(action.request.URL)
            decide(CANCEL)
        else:
            decide(ALLOW)                       # 自己的页面、about:blank（启动中的提示页）

    @objc_method
    def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
            self, webview, configuration, action, features) -> objc_id:
        # target="_blank" 的链接：App 里没有"新窗口"，交给 Safari
        if action.request.URL is not None:
            open_outside(action.request.URL)
        return None

    @objc_method
    def webViewWebContentProcessDidTerminate_(self, webview) -> None:
        # 在后台待久了，系统可能回收网页进程，回来时是一片白：重新加载
        show_page()

    @objc_method
    def webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(
            self, webview, message, frame, handler) -> None:
        done = ObjCBlock(handler, None)
        alert = UIAlertController.alertControllerWithTitle(None, message=message, preferredStyle=ALERT_STYLE)
        alert.addAction(UIAlertAction.actionWithTitle("好", style=ACTION_DEFAULT,
                                                      handler=Block(lambda _a: done(), None, objc_id)))
        STATE.controller.presentViewController(alert, animated=True, completion=None)

    @objc_method
    def webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(
            self, webview, message, frame, handler) -> None:
        answer = ObjCBlock(handler, None, bool)
        alert = UIAlertController.alertControllerWithTitle(None, message=message, preferredStyle=ALERT_STYLE)
        alert.addAction(UIAlertAction.actionWithTitle("取消", style=ACTION_CANCEL,
                                                      handler=Block(lambda _a: answer(False), None, objc_id)))
        alert.addAction(UIAlertAction.actionWithTitle("确定", style=ACTION_DEFAULT,
                                                      handler=Block(lambda _a: answer(True), None, objc_id)))
        STATE.controller.presentViewController(alert, animated=True, completion=None)


class PageController(UIViewController):
    """唯一的界面：一个铺满全屏的 WKWebView。"""

    @objc_method
    def loadView(self) -> None:
        config = WKWebViewConfiguration.alloc().init()
        config.websiteDataStore = WKWebsiteDataStore.defaultDataStore()     # 页面的本地设置（主题等）要留着
        webview = WKWebView.alloc().initWithFrame(UIScreen.mainScreen.bounds, configuration=config)
        webview.scrollView.contentInsetAdjustmentBehavior = INSET_NEVER     # 铺满全屏，安全区由页面自己处理
        webview.scrollView.bounces = False                                  # 页面本身不滚动，滚的是里面的内容区
        webview.allowsBackForwardNavigationGestures = True                  # 允许 WebKit 自带的左边缘右滑返回（模拟器里没验证出来）
        webview.allowsLinkPreview = False
        webview.opaque = False
        webview.backgroundColor = UIColor.systemBackgroundColor()     # rubicon 把这个类属性当方法，要调用一下
        STATE.delegate = WebDelegate.alloc().init()
        webview.navigationDelegate = STATE.delegate
        webview.UIDelegate = STATE.delegate
        STATE.webview = webview
        self.view = webview
        webview.loadHTMLString(_page("正在启动看盘助手…"), baseURL=None)
        if STATE.url or STATE.error:
            show_page()


class PythonSceneDelegate(UIResponder, protocols=[UIWindowSceneDelegate]):
    @objc_method
    def scene_willConnectToSession_options_(self, scene, session, options) -> None:
        window = UIWindow.alloc().initWithWindowScene(scene)
        STATE.controller = PageController.alloc().init()
        window.rootViewController = STATE.controller
        STATE.window = window
        window.makeKeyAndVisible()


class PythonAppDelegate(UIResponder):
    @objc_method
    def application_didFinishLaunchingWithOptions_(self, application, options) -> bool:
        return True

    @objc_method
    def application_configurationForConnectingSceneSession_options_(self, application, session, options):
        configuration = UISceneConfiguration.alloc().initWithName("Default Configuration",
                                                                  sessionRole=UIWindowSceneSessionRoleApplication)
        configuration.delegateClass = PythonSceneDelegate
        return configuration


def main() -> None:
    import certifi

    # Python 在 iOS 上找不到系统的根证书：requests 自带 certifi，anthropic SDK 用的 httpx2 要靠这个变量
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    os.environ.setdefault("STOCKAGENT_DATA_DIR", str(data_dir()))
    STATE.loop = RubiconEventLoop()
    threading.Thread(target=start_server, name="kanpan-start", daemon=True).start()
    STATE.loop.run_forever_cooperatively(lifecycle=iOSLifecycle())      # 把 asyncio 接到 iOS 的主循环上
    # 自己进入 UIKit 的主循环，不回到 main.m：main.m 是握着 Python 的全局锁（GIL）调用 UIApplicationMain 的，
    # 主线程停在 UIKit 的循环里不执行 Python、也不让出锁，后台线程（服务、AI 对话、取数据）就一直跑不起来。
    # 通过 ctypes 调用期间 GIL 是释放的；UIKit 回调到 Python（rubicon 的回调）时会自动重新拿锁。不会返回。
    uikit.UIApplicationMain.restype = ctypes.c_int
    uikit.UIApplicationMain.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    uikit.UIApplicationMain(0, None, None, ns_from_py("PythonAppDelegate").ptr)
