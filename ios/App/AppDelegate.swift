import UIKit

/// QPan金融终端 iPhone 版的入口。整个后端（Swift 写的，在 KanpanCore 包里）跑在 App 自己的本地服务上，
/// 界面是一个铺满全屏的网页视图，打开 http://127.0.0.1:37415/ ——和电脑版是同一套网页。
@main
final class AppDelegate: UIResponder, UIApplicationDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        LocalServer.shared.start()            // 几毫秒就好，页面等它好了再打开
        return true
    }

    func application(_ application: UIApplication, configurationForConnecting connectingSceneSession: UISceneSession,
                     options: UIScene.ConnectionOptions) -> UISceneConfiguration {
        let configuration = UISceneConfiguration(name: "Default Configuration", sessionRole: connectingSceneSession.role)
        configuration.delegateClass = SceneDelegate.self
        return configuration
    }
}

final class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?
    private var page: PageController?

    func scene(_ scene: UIScene, willConnectTo session: UISceneSession, options connectionOptions: UIScene.ConnectionOptions) {
        guard let windowScene = scene as? UIWindowScene else { return }
        let window = UIWindow(windowScene: windowScene)
        let page = PageController()
        window.rootViewController = page
        window.makeKeyAndVisible()
        self.window = window
        self.page = page
    }

    func sceneWillEnterForeground(_ scene: UIScene) {
        LocalServer.shared.endBackgroundTask()
        // 在后台待久了，系统可能收回了本地服务监听的端口：没在监听就重新开，地址变了让页面重新打开
        LocalServer.shared.ensureRunning { [weak self] url in self?.page?.serverMayHaveMoved(to: url) }
    }

    func sceneDidEnterBackground(_ scene: UIScene) {
        // 回测算到一半、AI 答到一半时切走：向系统多要一点时间把它做完（行情、快讯回来再刷就是了）
        LocalServer.shared.finishWorkInBackground()
    }
}
