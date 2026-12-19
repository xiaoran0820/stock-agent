import KanpanCore
import UIKit

/// App 里的本地服务（Swift 版后端）。只监听手机自己的 127.0.0.1，别的设备连不上。
final class LocalServer {
    static let shared = LocalServer()

    enum State {
        case starting
        case ready(URL)
        case failed(String)
    }

    private(set) var state: State = .starting
    private var service: KanpanService?
    private var waiters: [(State) -> Void] = []
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid

    /// App 沙盒里的 Library/Application Support/看盘助手：不会出现在「文件」App 里，会随 iCloud / 电脑备份。
    /// 和 Python 版是同一个目录、同样的文件（stockagent.db、ai_api.json），覆盖安装后数据都还在。
    static var dataDirectory: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent(KanpanInfo.dataFolderName, isDirectory: true)
    }

    /// 网页文件：打包时把仓库里的 stockagent/web 整个复制进 App（Xcode 工程里的 web 文件夹引用）
    static var webDirectory: URL {
        Bundle.main.resourceURL!.appendingPathComponent("web", isDirectory: true)
    }

    /// 启动服务（主线程调用）。
    func start() {
        Launch.mark("开始启动本地服务")
        do {
            let service = try KanpanService(config: KanpanConfig(dataDirectory: LocalServer.dataDirectory,
                                                                 webDirectory: LocalServer.webDirectory))
            self.service = service
            service.start { result in
                DispatchQueue.main.async { self.finish(result) }
            }
        } catch {
            finish(.failure(error))
        }
    }

    /// 服务好了（或者失败了）时在主线程上回调；已经有结果就立刻回调。
    func whenReady(_ callback: @escaping (State) -> Void) {
        if case .starting = state {
            waiters.append(callback)
        } else {
            callback(state)
        }
    }

    /// App 回到前台时调：服务还在就原样回调地址；被系统收回了就重新开（优先原来的端口）。
    func ensureRunning(_ callback: @escaping (URL?) -> Void) {
        guard let service else {
            callback(nil)
            return
        }
        service.ensureRunning { result in
            DispatchQueue.main.async {
                switch result {
                case let .success(url):
                    self.state = .ready(url)
                    callback(url)
                case let .failure(error):
                    self.state = .failed("\(error)")
                    callback(nil)
                }
            }
        }
    }

    /// App 切到后台时调（主线程）：手上还有事（回测类的计算、AI 正在回答）就向系统多要一点时间把它做完，
    /// 每秒看一次，做完马上还给系统；时间到了也马上还，不然系统会杀掉 App（docs/mobile-ux.md 第 6 条）。
    func finishWorkInBackground() {
        guard let service, service.isBusy, backgroundTask == .invalid else { return }
        backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "QPan金融终端：把手上的事做完") { [weak self] in
            self?.endBackgroundTask("时间到了")
        }
        NSLog("QPan金融终端 后台：手上还有事，向系统多要了时间")
        waitUntilIdle()
    }

    /// 回到前台、事情做完、时间到了时调（主线程）。
    func endBackgroundTask(_ why: String = "回到前台") {
        guard backgroundTask != .invalid else { return }
        UIApplication.shared.endBackgroundTask(backgroundTask)
        backgroundTask = .invalid
        NSLog("QPan金融终端 后台：%@，把时间还给系统", why)
    }

    private func waitUntilIdle() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
            guard let self, self.backgroundTask != .invalid else { return }
            if self.service?.isBusy == true { self.waitUntilIdle() } else { self.endBackgroundTask("事情做完了") }
        }
    }

    private func finish(_ result: Result<URL, Error>) {
        switch result {
        case let .success(url):
            state = .ready(url)
            Launch.mark("本地服务已就绪：\(url.absoluteString)")
        case let .failure(error):
            state = .failed("\(error)")
            Launch.mark("本地服务没能启动：\(error)")
        }
        let callbacks = waiters
        waiters.removeAll()
        for callback in callbacks { callback(state) }
    }
}

/// 启动耗时的记录：从进程启动算起，写进系统日志（Xcode 控制台、`xcrun simctl launch --console` 都看得到）。
/// 设了环境变量 KANPAN_LAUNCH_TIMING 时记得更细（页面内容什么时候出来、每个文件什么时候取到），
/// 量启动速度用：SIMCTL_CHILD_KANPAN_LAUNCH_TIMING=1 xcrun simctl launch <模拟器> com.kanpanassistant.kanpan
enum Launch {
    static let detailed = ProcessInfo.processInfo.environment["KANPAN_LAUNCH_TIMING"] != nil

    /// 进程启动的时刻（距 1970 年的毫秒数），和页面里的 performance.timeOrigin 是同一把尺子
    static var startEpochMs: Double { start.timeIntervalSince1970 * 1000 }

    private static let start: Date = {
        var info = kinfo_proc()
        var size = MemoryLayout<kinfo_proc>.stride
        var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]
        guard sysctl(&mib, u_int(mib.count), &info, &size, nil, 0) == 0 else { return Date() }
        let tv = info.kp_proc.p_un.__p_starttime
        return Date(timeIntervalSince1970: Double(tv.tv_sec) + Double(tv.tv_usec) / 1_000_000)
    }()

    static func mark(_ what: String) {
        let ms = Int(Date().timeIntervalSince(start) * 1000)
        NSLog("QPan金融终端启动 +%d ms：%@", ms, what)
    }
}
