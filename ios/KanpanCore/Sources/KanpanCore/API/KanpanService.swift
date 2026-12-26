import Foundation

public enum KanpanInfo {
    /// 和 Python 版 stockagent/__init__.py 的 __version__ 一致
    public static let version = Shared.data["version"]?.stringValue ?? ""    // 从电脑版导出（ios/shared_data.py），和 stockagent.__version__ 一致
    /// 固定端口：页面把主题、涨跌配色存在网页视图的本地存储里，存储按「地址 + 端口」区分，端口一变设置就没了。
    /// 和 Python 版（embedded.py）用同一个端口，换成 Swift 版后这些设置还在。
    public static let preferredPort: UInt16 = 37415
    /// 给人看的名字（2026-12-19 起；以前叫「看盘助手」）
    public static let appName = "QPan金融终端"
    /// App 沙盒里放数据的目录名：还是改名以前的「看盘助手」，不跟着 appName 改——改了覆盖安装后自选股、对话、
    /// 回测记录、AI 设置就找不到了（和 Python 版的 Library/Application Support/看盘助手 是同一个目录）
    public static let dataFolderName = "看盘助手"
    /// 是哪个程序算的（回测结果的 provenance.program，对应 Python 版 stockagent/program.py）：后端版本号，
    /// 在 App 里再加 App 的版本号和构建号（Info.plist 的 CFBundleShortVersionString、CFBundleVersion）。
    /// Mac 上的 swift test、kanpan-serve 不是 App，只有后端版本号。
    public static let program: JSONObject = {
        var out: JSONObject = ["version": .string(version), "source": "app"]
        let bundle = Bundle.main
        if bundle.bundleURL.pathExtension == "app" {
            if let v = bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String { out["app_version"] = .string(v) }
            if let b = bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String { out["build"] = .string(b) }
        }
        return out
    }()
}

public struct KanpanConfig {
    /// 自选股、对话、回测记录（stockagent.db）和 AI 设置（ai_api.json）放在这里
    public var dataDirectory: URL
    /// 网页文件（stockagent/web）
    public var webDirectory: URL
    /// 只对 Claude Managed Agents 有意义，iPhone 上用不到；/api/status 照 Python 版的默认值给
    public var sessionBudgetUSD: Double = 2.0
    /// 访问数据源的方式（测试里换成回放录好的返回）
    public var transport: DataTransport?
    /// 现在的时刻（测试里冻结）
    public var clock: () -> Date = Date.init
    /// 回测、强化学习用的行情（测试里换成一段固定的行情；不给就用数据服务）
    public var backtestData: BacktestData?
    /// 对话的大脑（测试里换成可控的替身；不给就是直连用户自己接入的 API）
    var chatBrain: ChatBrain?
    /// 启动时在后台预取首页要用的数据（概览、快讯、自选股行情）
    public var warmUp = true

    public init(dataDirectory: URL, webDirectory: URL) {
        self.dataDirectory = dataDirectory
        self.webDirectory = webDirectory
    }
}

/// 整个后端：本地 HTTP 服务加上它后面的接口。App 外壳和 Mac 上的 kanpan-serve 都用它。
public final class KanpanService {
    public let config: KanpanConfig
    private let api: KanpanAPI
    private let server: HTTPServer
    private let lock = NSLock()
    private var currentURL: URL?
    private let requests = InFlight()

    public init(config: KanpanConfig) throws {
        try FileManager.default.createDirectory(at: config.dataDirectory, withIntermediateDirectories: true)
        self.config = config
        let api = try KanpanAPI(config: config)
        self.api = api
        let requests = self.requests
        server = HTTPServer { request in
            requests.begin()
            defer { requests.end() }
            return await api.handle(request)
        }
        if config.warmUp { api.warmUp() }
    }

    /// 手上有没有还没做完的事：正在处理的请求（回测、寻优、强化学习训练这些要算一会儿的都在里面），
    /// 或者正在回答的对话。实时事件的长连接不算（它的请求一回应就算处理完了，后面是推送）。
    /// App 切到后台时据此向系统多要一点时间。
    public var isBusy: Bool { requests.count > 0 || api.chat.hasActiveTurns }

    /// 数据服务（测试里用来清缓存、去掉等待）
    public var data: DataService { api.data }
    /// 直连自己的 API 的大脑（测试里换掉工具的执行）
    var brain: DirectBrain { api.brain }

    /// 页面地址（http://127.0.0.1:端口/）；服务没在运行时是 nil。
    public var url: URL? {
        lock.lock()
        defer { lock.unlock() }
        return currentURL
    }

    /// 监听出错停下了（App 在后台被挂起时，系统可能收回监听的端口）。在内部队列上调用。
    public var onStopped: ((Error) -> Void)? {
        get { server.onListenerFailure }
        set { server.onListenerFailure = newValue }
    }

    /// 启动服务。先试 preferredPort；被占用（比如 Mac 上开着电脑版，模拟器和 Mac 共用网络）时，
    /// allowFallback 为真就让系统另给一个空闲端口：页面照常能用，只是这次的显示设置是默认的。
    /// completion 在内部队列上调用。
    public func start(preferredPort: UInt16 = KanpanInfo.preferredPort, allowFallback: Bool = true,
                      completion: @escaping (Result<URL, Error>) -> Void) {
        server.start(port: preferredPort) { [weak self] result in
            guard let self else { return }
            switch result {
            case let .success(port):
                completion(.success(self.setURL(port: port)))
            case let .failure(error):
                guard allowFallback, preferredPort != 0 else {
                    completion(.failure(error))
                    return
                }
                self.server.start(port: 0) { retry in
                    completion(retry.map { self.setURL(port: $0) })
                }
            }
        }
    }

    /// App 回到前台时调：服务还在监听就直接给出地址；被系统收回了就重新开，优先用原来的端口。
    public func ensureRunning(completion: @escaping (Result<URL, Error>) -> Void) {
        if server.isListening, let url {
            completion(.success(url))
            return
        }
        let previous = url.flatMap { UInt16(exactly: $0.port ?? 0) } ?? KanpanInfo.preferredPort
        start(preferredPort: previous, completion: completion)
    }

    public func stop() {
        server.stop()
        lock.lock()
        currentURL = nil
        lock.unlock()
    }

    /// 不经过网络直接调接口（测试用）。
    public func handle(_ request: HTTPRequest) async -> HTTPResponse {
        await api.handle(request)
    }

    private func setURL(port: UInt16) -> URL {
        let url = URL(string: "http://127.0.0.1:\(port)/")!
        lock.lock()
        currentURL = url
        lock.unlock()
        return url
    }
}

/// 正在处理的请求数
private final class InFlight {
    private let lock = NSLock()
    private var value = 0

    var count: Int { lock.locked { value } }
    func begin() { lock.locked { value += 1 } }
    func end() { lock.locked { value -= 1 } }
}
