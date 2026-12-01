import Foundation
import XCTest
@testable import KanpanCore

/// 本地模拟的模型服务：起一个 tests/fake_llm.py 的进程（只在本机监听，不联网），测试通过它的 /_fake/ 控制接口
/// 读请求记录、改设置。和 Python 那边的测试用的是同一个模拟服务：各家接口的规矩（思考内容要原样带回、
/// content 必须是字符串、工具定义不能带 type……）只写在那一处，Swift 版过得了它才算对。
/// 找不到 Python 时，用到它的测试会跳过。
final class FakeLLM {
    static let goodKey = "sk-test-not-a-real-key-1234"     // 测试专用，不是任何真实服务的密钥
    static let m1 = "我先查一下行情和技术指标。"
    static let m2 = "根据工具返回的数据，这里是分析结论。"
    static let signature = "sig-thought-0001"
    static let detailsMerged: JSON = [["type": "reasoning.text", "text": "先想想", "index": 0, "format": "fake-v1",
                                       "signature": "sig-details"]]

    private static let shared: Result<FakeLLM, Error> = Result { try FakeLLM() }

    /// 拿到模拟服务（第一次调用时启动），并清空记录、恢复默认设置。
    static func fresh() async throws -> FakeLLM {
        switch shared {
        case let .success(fake):
            try await fake.control("/_fake/reset", [:])
            return fake
        case let .failure(error):
            throw XCTSkip("起不来本地模拟的模型服务（tests/fake_llm.py），跳过：\(error)")
        }
    }

    let url: String
    private let process: Process

    private init() throws {
        // 本文件在 <仓库>/ios/KanpanCore/Tests/KanpanCoreTests/ 下
        var repo = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { repo.deleteLastPathComponent() }
        let script = repo.appendingPathComponent("tests/fake_llm.py")
        guard FileManager.default.fileExists(atPath: script.path) else { throw POSIXError(.ENOENT) }
        process = Process()
        process.executableURL = URL(fileURLWithPath: FakeLLM.python(near: repo))
        process.arguments = ["-u", script.path, "0"]
        var env = ProcessInfo.processInfo.environment
        for name in ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_API_KEY"] {
            env[name] = nil
        }
        process.environment = env
        let out = Pipe()
        process.standardOutput = out
        process.standardError = FileHandle.nullDevice
        try process.run()
        atexit { FakeLLM.stopShared() }
        // 等它打印出地址：「OpenAI 兼容格式的接口地址：http://127.0.0.1:端口/v1」
        var text = ""
        let deadline = Date().addingTimeInterval(15)
        var found: String?
        while found == nil && Date() < deadline {
            let chunk = out.fileHandleForReading.availableData
            if chunk.isEmpty { break }
            text += String(decoding: chunk, as: UTF8.self)
            if let r = text.range(of: "http://127.0.0.1:[0-9]+", options: .regularExpression) { found = String(text[r]) }
        }
        guard let found else {
            process.terminate()
            throw POSIXError(.ETIMEDOUT)
        }
        url = found
    }

    private static func stopShared() {
        if case let .success(fake) = shared, fake.process.isRunning { fake.process.terminate() }
    }

    /// KANPAN_PYTHON；否则往上找 .venv/bin/python（worktree 里虚拟环境在主仓库）；再不行用系统的 python3
    private static func python(near repo: URL) -> String {
        if let given = ProcessInfo.processInfo.environment["KANPAN_PYTHON"], !given.isEmpty { return given }
        var dir = repo
        for _ in 0..<6 {
            let candidate = dir.appendingPathComponent(".venv/bin/python").path
            if FileManager.default.isExecutableFile(atPath: candidate) { return candidate }
            dir.deleteLastPathComponent()
        }
        return "/usr/bin/python3"
    }

    // MARK: 控制接口

    @discardableResult
    func control(_ path: String, _ body: JSON? = nil) async throws -> JSON {
        var request = URLRequest(url: URL(string: url + path)!)
        request.httpMethod = body == nil ? "GET" : "POST"
        if let body {
            request.httpBody = body.data()
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, _) = try await URLSession.shared.data(for: request)
        return try JSON.parse(data)
    }

    func config(_ settings: JSONObject) async throws { try await control("/_fake/config", .object(settings)) }

    func release() async throws { try await control("/_fake/release", [:]) }

    /// 收到过的请求：method、path、headers（小写键）、body、query
    func requests() async throws -> [JSON] { try await control("/_fake/requests")["requests"]?.arrayValue ?? [] }

    func bodies() async throws -> [JSON] { try await requests().map { $0["body"] ?? .null } }

    /// 能直接拿来做接口地址的形式（主机 + 端口）
    var host: String { String(url.dropFirst("http://".count)) }
}

/// 顶替 TurnSink：把对话后端的每次回调记下来，供断言。
final class Recorder: TurnSink {
    struct Call {
        let kind: String
        var text = ""
        var name = ""
        var args: JSON = .null
        var result: ToolResult?
        var usage = (0, 0)
    }

    private let lock = NSLock()
    private var list: [Call] = []

    var calls: [Call] { lock.locked { list } }

    private func add(_ call: Call) { lock.locked { list.append(call) } }

    func delta(_ text: String) { add(Call(kind: "delta", text: text)) }
    func message(_ text: String) { add(Call(kind: "message", text: text)) }
    func toolStart(_ id: String, _ name: String, _ args: JSON) { add(Call(kind: "tool_start", text: id, name: name, args: args)) }
    func toolEnd(_ id: String, _ result: ToolResult) { add(Call(kind: "tool_end", text: id, result: result)) }
    func notice(_ text: String) { add(Call(kind: "notice", text: text)) }
    func error(_ text: String) { add(Call(kind: "error", text: text)) }
    func usage(_ input: Int, _ output: Int) { add(Call(kind: "usage", usage: (input, output))) }

    func of(_ kind: String) -> [Call] { calls.filter { $0.kind == kind } }
    func texts(_ kind: String) -> [String] { of(kind).map(\.text) }

    /// 回调的种类，连续的文字片段合并成一个
    func names() -> [String] {
        var out: [String] = []
        for c in calls where !(out.last == "delta" && c.kind == "delta") { out.append(c.kind) }
        return out
    }
}

/// 一套直连自己 API 的对话后端：内存里的数据库、临时目录里的接入设置、替身工具（不取真实行情）。
final class Rig {
    let fake: FakeLLM
    let format: String
    let dir = TempDir("kanpan-ai")
    let store: Store
    let profiles: AIProfileStore
    let brain: DirectBrain
    let cid: String
    private let lock = NSLock()
    private var calls: [(String, JSON)] = []

    var executed: [(String, JSON)] { lock.locked { calls } }

    init(_ fake: FakeLLM, _ format: String, provider: String = "other", baseURL: String? = nil, model: String = "test-model",
         apiKey: String = FakeLLM.goodKey) throws {
        self.fake = fake
        self.format = format
        store = try Store(path: ":memory:")
        profiles = AIProfileStore(directory: dir.url)
        try profiles.save(AIProfile(provider: provider, format: format,
                                    baseURL: baseURL ?? (format == "anthropic" ? fake.url : fake.url + "/v1"),
                                    model: model, apiKey: apiKey))
        let data = DataService(transport: ReplayTransport(.object([:])), clock: Date.init)
        brain = DirectBrain(ctx: ToolContext(store: store, data: data, backtest: data), profiles: profiles)
        cid = try store.createConversation()["id"]!.stringValue!
        brain.execute = { [unowned self] name, args, _ in
            lock.locked { calls.append((name, args ?? .null)) }
            if name == "get_technical_indicators" { return ToolResult(["error": "数据源超时"], isError: true) }
            return ToolResult(["quotes": [["symbol": "600519.SH", "price": 1485.75]]], ["type": "quotes", "items": []])
        }
    }

    /// 和 ChatService 一样：先把用户的话落库，再交给大脑
    func ask(_ text: String, stop: StopFlag = StopFlag()) async throws -> Recorder {
        _ = try store.addMessage(cid, role: "user", kind: "text", content: ["text": .string(text)])
        let rec = Recorder()
        try await brain.runTurn(["id": .string(cid), "title": "t"], text, rec, stop)
        return rec
    }

    var state: JSONObject? { store.getBrainState(cid) }

    /// 请求里某条用户消息的全部文字（两种格式的形状不同）
    static func userText(_ body: JSON, _ index: Int = -1) -> String {
        let users = (body["messages"]?.arrayValue ?? []).filter { $0["role"] == "user" }
        let content = users[index >= 0 ? index : users.count + index]["content"]!
        if case let .string(s) = content { return s }
        return (content.arrayValue ?? []).map { $0["text"]?.stringValue ?? "" }.joined(separator: "\n\n")
    }
}
