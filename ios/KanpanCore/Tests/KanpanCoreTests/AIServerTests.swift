import XCTest
@testable import KanpanCore

/// 可控的「大脑」：先调一个工具、流式输出两段文字，然后等放行。照搬 tests/test_server.py 的 StubBrain。
final class StubBrain: ChatBrain {
    private let lock = NSLock()
    private var open = true
    private(set) var interrupted: [String] = []
    private(set) var seen: [(String, String)] = []

    struct Boom: Error {
        let detail = "unexpected"
    }

    func close() { lock.locked { open = false } }
    func release() { lock.locked { open = true } }

    func runTurn(_ conversation: JSONObject, _ text: String, _ sink: TurnSink, _ stop: StopFlag) async throws {
        lock.locked { seen.append((conversation["id"]?.stringValue ?? "", text)) }
        if text == "boom" { throw Boom() }
        sink.toolStart("t1", "get_quotes", ["symbols": ["600519"]])
        sink.toolEnd("t1", ToolResult(["quotes": []], ["type": "quotes", "items": []]))
        sink.toolStart("t2", "get_stock_news", ["symbol": "nope"])
        sink.toolEnd("t2", ToolResult(["error": "没有找到这只股票"], isError: true))
        sink.delta("你好")
        sink.delta("，世界")
        for _ in 0..<500 where !lock.locked({ open }) { try await Task.sleep(nanoseconds: 10_000_000) }
        if stop.isSet {
            sink.notice("已停止。")
            return
        }
        sink.message("你好，世界")
        sink.usage(120, 8)
    }

    func interrupt(_ cid: String) {
        lock.locked { interrupted.append(cid) }
        release()
    }
}

/// 把推送的事件收下来。
private final class Collector: StreamWriter {
    private let lock = NSLock()
    private var buffer = Data()
    func write(_ data: Data) async throws { lock.locked { buffer.append(data) } }
    var text: String { lock.locked { String(decoding: buffer, as: UTF8.self) } }
}

/// 网页后端的对话和 AI 接口设置（不联网，大模型用替身或本地模拟服务）。照搬 tests/test_server.py 里对应的几条。
final class AIServerTests: XCTestCase {
    struct Env {
        let service: KanpanService
        let dir: TempDir
        var dataDir: URL { service.config.dataDirectory }
    }

    func env(brain: ChatBrain? = nil) throws -> Env {
        let dir = TempDir("kanpan-ai-server")
        var config = KanpanConfig(dataDirectory: dir.url, webDirectory: dir.url)
        config.transport = ReplayTransport(.object([:]))
        config.warmUp = false
        config.chatBrain = brain
        let service = try KanpanService(config: config)
        service.data.disableWaiting()
        // 真实大脑的工具换成替身（不去取行情）
        service.brain.execute = { _, _, _ in ToolResult(["quotes": [["symbol": "600519.SH", "price": 1485.75]]], ["type": "quotes", "items": []]) }
        return Env(service: service, dir: dir)
    }

    func call(_ env: Env, _ method: String, _ path: String, _ body: JSON? = nil) async -> (Int, JSON) {
        let (status, json) = await callAPI(env.service, method, path, body: body)
        return (status, json ?? .null)
    }

    /// 推送的事件（GET …/events，推完这一轮就结束）
    func events(_ env: Env, _ path: String) async -> (String, [JSON]) {
        let response = await env.service.handle(HTTPRequest(method: "GET", target: path,
                                                            headers: HTTPHeaders([("host", "127.0.0.1:37415")]), body: Data()))
        let type = response.headers["content-type"] ?? ""
        guard case let .stream(producer) = response.body else { return (type, []) }
        let collector = Collector()
        await producer(collector)
        let events = collector.text.split(separator: "\n").filter { $0.hasPrefix("data: ") }
            .compactMap { try? JSON.parse(String($0.dropFirst(6))) }
        return (type, events)
    }

    func waitIdle(_ env: Env, _ cid: String, timeout: TimeInterval = 5) async throws -> JSON {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            let view = await call(env, "GET", "/api/conversations/\(cid)").1
            if view["turn"]?["active"] == false { return view }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("这一轮对话没有按时结束")
        return .null
    }

    func newConversation(_ env: Env) async -> String {
        await call(env, "POST", "/api/conversations").1["id"]!.stringValue!
    }

    // MARK: 对话

    func testChatTurnIsPersistedAndReplayable() async throws {
        let e = try env(brain: StubBrain())
        let cid = await newConversation(e)
        let sent = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "茅台怎么样"])
        XCTAssertEqual(sent.0, 200)
        XCTAssertEqual(sent.1["message"]?["content"], ["text": "茅台怎么样"])

        let view = try await waitIdle(e, cid)
        XCTAssertEqual(view["conversation"]?["title"], "茅台怎么样")                     // 标题取第一句话
        let messages = view["messages"]!.arrayValue!
        XCTAssertEqual(messages.map { "\($0["role"]!.stringValue!)/\($0["kind"]!.stringValue!)/\($0["content"]?["status"]?.stringValue ?? "")" },
                       ["user/text/", "assistant/tool/ok", "assistant/tool/error", "assistant/text/"])
        XCTAssertEqual(messages[1]["content"]?["title"], "查询实时行情：600519")
        XCTAssertEqual(messages[1]["content"]?["card"], ["type": "quotes", "items": []])
        XCTAssertEqual(messages[2]["content"]?["error"], "没有找到这只股票")
        XCTAssertNil(messages[2]["content"]?["card"])
        XCTAssertEqual(messages[3]["content"]?["text"], "你好，世界")

        let (type, events) = await events(e, "/api/conversations/\(cid)/events?after=0")      // 事后重放整轮事件
        XCTAssertTrue(type.hasPrefix("text/event-stream"))
        XCTAssertEqual(events.map { $0["seq"]!.intValue! }, Array(1...events.count))
        XCTAssertEqual(events.filter { $0["type"] == "delta" }.map { $0["text"]!.stringValue! }.joined(), "你好，世界")
        XCTAssertEqual(events.last!, ["type": "done", "state": "idle", "usage": ["input_tokens": 120, "output_tokens": 8],
                                      "seq": events.last!["seq"]!])
        let resumed = await self.events(e, "/api/conversations/\(cid)/events?after=\(events[events.count - 3]["seq"]!.intValue!)")
        XCTAssertEqual(resumed.1.map { $0["seq"]! }, [events[events.count - 2]["seq"]!, events[events.count - 1]["seq"]!])   // 断点续传
    }

    func testSecondDeviceCanJoinARunningTurn() async throws {
        let brain = StubBrain()
        brain.close()                                                                      // 让这一轮停在「生成中」
        let e = try env(brain: brain)
        let cid = await newConversation(e)
        _ = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "你好"])
        var view: JSON = .null
        for _ in 0..<150 {
            view = await call(e, "GET", "/api/conversations/\(cid)").1
            if view["turn"]?["partial"] == "你好，世界" { break }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertEqual(view["turn"]?["active"], true)
        XCTAssertEqual(view["turn"]?["partial"], "你好，世界")                             // 新设备先拿到已生成的半句话

        let busy = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "再问一句"])
        XCTAssertEqual(busy.0, 409)
        let deleting = await call(e, "DELETE", "/api/conversations/\(cid)")
        XCTAssertEqual(deleting.0, 409)

        Task {
            try await Task.sleep(nanoseconds: 200_000_000)
            brain.release()
        }
        let (_, events) = await events(e, "/api/conversations/\(cid)/events?after=\(view["turn"]!["seq"]!.intValue!)")
        XCTAssertEqual(events.map { $0["type"]! }, ["message", "done"])                     // 订阅后才发生的事件也能收到
        XCTAssertEqual(events[0]["message"]?["content"]?["text"], "你好，世界")
    }

    func testStopInterruptsAndKeepsPartialText() async throws {
        let brain = StubBrain()
        brain.close()
        let e = try env(brain: brain)
        let cid = await newConversation(e)
        _ = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "你好"])
        try await Task.sleep(nanoseconds: 200_000_000)
        let stopped = await call(e, "POST", "/api/conversations/\(cid)/stop")
        XCTAssertEqual(stopped.1, ["stopped": true])
        let view = try await waitIdle(e, cid)
        XCTAssertEqual(brain.interrupted, [cid])
        let texts = view["messages"]!.arrayValue!.map { $0["content"]?["text"]?.stringValue ?? "" }
        XCTAssertTrue(texts.contains("已停止。"))
        XCTAssertTrue(texts.contains { $0.hasPrefix("你好，世界") && $0.contains("回复未完成") })   // 已显示的半截回复不丢
        let again = await call(e, "POST", "/api/conversations/\(cid)/stop")
        XCTAssertEqual(again.1, ["stopped": false])
    }

    func testInternalErrorsBecomeVisibleMessages() async throws {
        let e = try env(brain: StubBrain())
        let cid = await newConversation(e)
        _ = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "boom"])
        let last = try await waitIdle(e, cid)["messages"]!.arrayValue!.last!
        XCTAssertEqual(last["kind"], "error")
        XCTAssertTrue(last["content"]!["text"]!.stringValue!.contains("内部错误"))
        XCTAssertFalse(last["content"]!["text"]!.stringValue!.contains("unexpected"))     // 不把内部异常细节透给页面
    }

    func testChatValidationAndDelete() async throws {
        let e = try env(brain: StubBrain())
        let missing = await call(e, "GET", "/api/conversations/nope")
        XCTAssertEqual(missing.0, 404)
        let missingSend = await call(e, "POST", "/api/conversations/nope/messages", ["text": "hi"])
        XCTAssertEqual(missingSend.0, 404)
        let cid = await newConversation(e)
        let blank = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "   "])
        XCTAssertEqual(blank.0, 400)
        let long = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": .string(String(repeating: "字", count: 4001))])
        XCTAssertEqual(long.0, 400)
        let tooLong = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": .string(String(repeating: "字", count: 8001))])
        XCTAssertEqual(tooLong.0, 422)
        let idle = await events(e, "/api/conversations/\(cid)/events")
        XCTAssertEqual(idle.1, [["type": "done", "state": "idle", "seq": 0]])              // 没有进行中的对话

        _ = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "你好"])
        _ = try await waitIdle(e, cid)
        let got1 = await call(e, "GET", "/api/conversations").1["items"]!.arrayValue!.map { $0["id"]! }
        XCTAssertEqual(got1, [.string(cid)])
        let got2 = await call(e, "DELETE", "/api/conversations/\(cid)").1
        XCTAssertEqual(got2, ["ok": true])
        let got3 = await call(e, "GET", "/api/conversations").1["items"]
        XCTAssertEqual(got3, .array([]))
        let gone = await events(e, "/api/conversations/\(cid)/events")
        XCTAssertTrue(gone.1.isEmpty)
    }

    // MARK: 接入自己的 API

    func aiBody(_ fake: FakeLLM, _ format: String = "openai", _ over: JSONObject = [:]) -> JSON {
        var body: JSONObject = ["provider": "other", "format": .string(format),
                                "base_url": .string(fake.url + (format == "openai" ? "/v1" : "")), "model": "test-model",
                                "api_key": .string(FakeLLM.goodKey)]
        for (k, v) in over.pairs { body[k] = v }
        return .object(body)
    }

    func modelsBody(_ fake: FakeLLM, _ format: String = "openai", _ over: JSONObject = [:]) -> JSON {
        var body = aiBody(fake, format, over).objectValue!
        body["model"] = nil
        return .object(body)
    }

    func testNoAPIIsConnectedByDefault() async throws {
        let e = try env()
        let view = await call(e, "GET", "/api/ai").1
        XCTAssertEqual(view["profile"], .null)
        XCTAssertEqual(view["agent"]?["mode"], "off")
        let ids = view["presets"]!.arrayValue!.map { $0["id"]!.stringValue! }
        XCTAssertEqual(Array(ids.prefix(4)), ["anthropic", "deepseek", "qwen", "zhipu"])
        XCTAssertEqual(ids.last, "other")
        XCTAssertEqual(ids.count, 17)
        XCTAssertEqual(Array(ids.suffix(3)), ["ollama", "lmstudio", "other"])   // 本机的两个在"其他"前面
        XCTAssertTrue(view["presets"]!.arrayValue!.allSatisfy { Set($0.objectValue!.keys) == ["id", "name", "format", "base_url", "models", "note"] })
        XCTAssertFalse(FileManager.default.fileExists(atPath: e.dataDir.appendingPathComponent("ai_api.json").path))

        let cid = await newConversation(e)                                                   // 没接入时发消息：明确告诉用户去哪里接
        _ = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "你好"])
        let last = try await waitIdle(e, cid)["messages"]!.arrayValue!.last!
        XCTAssertEqual(last["kind"], "error")
        XCTAssertEqual(last["content"]?["text"], .string(DirectBrain.notConnected))
    }

    func testConnectChatAndDisconnect() async throws {
        for format in ["openai", "anthropic"] {
            let fake = try await FakeLLM.fresh()
            let e = try env()
            let saved = await call(e, "PUT", "/api/ai", aiBody(fake, format))
            XCTAssertEqual(saved.0, 200, saved.1.description)
            let profile = saved.1["profile"]!
            XCTAssertEqual(profile["key_hint"], "····1234")
            XCTAssertEqual(profile["model"], "test-model")
            XCTAssertEqual(profile["provider"], "other")
            XCTAssertEqual(profile["format"], .string(format))
            XCTAssertEqual(saved.1["agent"]?["mode"], "custom")
            XCTAssertEqual(saved.1["agent"]?["ready"], true)
            XCTAssertFalse(saved.1.serialized().contains(FakeLLM.goodKey))                  // 密钥不会再回到页面
            let got4 = await call(e, "GET", "/api/ai").1.serialized().contains(FakeLLM.goodKey)
            XCTAssertFalse(got4)
            let got5 = await call(e, "GET", "/api/status").1["agent"]?["model"]
            XCTAssertEqual(got5, "test-model")
            let path = e.dataDir.appendingPathComponent("ai_api.json").path
            let file = try JSON.parse(try Data(contentsOf: URL(fileURLWithPath: path)))
            XCTAssertEqual(file["api_key"], .string(FakeLLM.goodKey))
            let mode = try FileManager.default.attributesOfItem(atPath: path)[.posixPermissions] as? Int
            XCTAssertEqual(mode, 0o600)                                                      // 只有本人可读写
            let got6 = try await fake.requests().count
            XCTAssertEqual(got6, 1)                               // 保存前实际连了一次

            let cid = await newConversation(e)                                               // 不用重启，马上能对话
            _ = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "茅台怎么样"])
            let view = try await waitIdle(e, cid)
            let messages = view["messages"]!.arrayValue!
            XCTAssertEqual(messages.map { "\($0["kind"]!.stringValue!)/\($0["content"]?["status"]?.stringValue ?? "")" },
                           ["text/", "text/", "tool/ok", "tool/ok", "text/"], format)
            XCTAssertEqual(messages.filter { $0["role"] == "assistant" && $0["kind"] == "text" }.map { $0["content"]!["text"]! },
                           [.string(FakeLLM.m1), .string(FakeLLM.m2)])
            XCTAssertEqual(messages[2]["content"]?["card"], ["type": "quotes", "items": []])

            let cleared = await call(e, "DELETE", "/api/ai").1
            XCTAssertEqual(cleared["profile"], .null)
            XCTAssertEqual(cleared["agent"]?["mode"], "off")
            XCTAssertFalse(FileManager.default.fileExists(atPath: path))
            _ = await call(e, "POST", "/api/conversations/\(cid)/messages", ["text": "还在吗"])
            let lastText = try await waitIdle(e, cid)["messages"]!.arrayValue!.last!["content"]?["text"]
            XCTAssertEqual(lastText, .string(DirectBrain.notConnected))
        }
    }

    func testSettingsAreSavedOnlyIfTheConnectionWorks() async throws {
        let fake = try await FakeLLM.fresh()
        let e = try env()
        let bad = await call(e, "PUT", "/api/ai", aiBody(fake, "openai", ["api_key": "sk-wrong-key-000000"]))
        XCTAssertEqual(bad.0, 502)
        let message = bad.1["error"]!.stringValue!
        XCTAssertTrue(message.contains("没有连上，设置没有保存") && message.contains("401") && !bad.1.serialized().contains("sk-wrong"))
        let got7 = await call(e, "GET", "/api/ai").1["profile"]
        XCTAssertEqual(got7, .null)

        _ = await call(e, "PUT", "/api/ai", aiBody(fake))                                   // 先接上一个能用的
        let worse = await call(e, "PUT", "/api/ai", aiBody(fake, "openai", ["model": "test-model-2", "base_url": .string(fake.url + "/nowhere")]))
        XCTAssertEqual(worse.0, 502)
        XCTAssertTrue(worse.1["error"]!.stringValue!.contains("404"))
        let got8 = await call(e, "GET", "/api/ai").1["profile"]?["model"]
        XCTAssertEqual(got8, "test-model")    // 新的没连上，原来的不动
    }

    func testAISettingsAreValidatedBeforeAnythingIsSent() async throws {
        let fake = try await FakeLLM.fresh()
        let e = try env()
        let cases: [(JSONObject, String)] = [(["base_url": "http://api.example.com/v1"], "https://"), (["api_key": ""], "401"),
                                             (["provider": "nope"], "选择要接入的服务"), (["model": " "], "模型名称"),
                                             (["base_url": "https://user:pw@api.example.com"], "用户名或密码")]
        for (change, hint) in cases {
            let resp = await call(e, "PUT", "/api/ai", aiBody(fake, "openai", change))
            XCTAssertTrue([400, 502].contains(resp.0) && resp.1["error"]!.stringValue!.contains(hint), "\(change) \(resp.1)")
        }
        let tooLong = await call(e, "PUT", "/api/ai", ["provider": "deepseek", "model": .string(String(repeating: "m", count: 500)), "api_key": "k"])
        XCTAssertEqual(tooLong.0, 422)
        let got9 = await call(e, "GET", "/api/ai").1["profile"]
        XCTAssertEqual(got9, .null)
        let got10 = try await fake.requests().map { $0["path"]! }
        XCTAssertEqual(got10, ["/v1/chat/completions"])   // 只有「本机服务不填密钥」那一次发了请求
    }

    func testSavedKeyFollowsTheAddressItWasSavedFor() async throws {
        let fake = try await FakeLLM.fresh()
        let e = try env()
        _ = await call(e, "PUT", "/api/ai", aiBody(fake))
        let again = await call(e, "PUT", "/api/ai", aiBody(fake, "openai", ["model": "test-model-2", "api_key": ""]))
        XCTAssertEqual(again.0, 200)
        XCTAssertEqual(again.1["profile"]?["model"], "test-model-2")                        // 地址没换：密钥留空即沿用
        let got11 = try await fake.requests().last?["headers"]?["authorization"]
        XCTAssertEqual(got11, .string("Bearer \(FakeLLM.goodKey)"))

        // 换了地址（同一个模拟服务，换成用 localhost 访问）且没填密钥：旧密钥不能跟着发过去
        _ = try await FakeLLM.fresh()
        let moved = await call(e, "PUT", "/api/ai", ["provider": "other", "format": "openai", "model": "test-model", "api_key": "",
                                                     "base_url": .string("http://localhost:\(fake.url.split(separator: ":").last!)/v1")])
        XCTAssertEqual(moved.0, 502)
        let got12 = try await fake.requests().map { $0["headers"]?["authorization"] ?? .null }
        XCTAssertEqual(got12, [.null])
        let got13 = await call(e, "GET", "/api/ai").1["profile"]?["base_url"]
        XCTAssertEqual(got13, .string(fake.url + "/v1"))
    }

    func testAISettingsNeedTheSameAccessAsEverythingElse() async throws {
        let fake = try await FakeLLM.fresh()
        let e = try env()
        var headers = HTTPHeaders([("host", "127.0.0.1:37415"), ("content-type", "application/json")])
        let put = await e.service.handle(HTTPRequest(method: "PUT", target: "/api/ai", headers: headers, body: aiBody(fake).data()))
        XCTAssertEqual(put.status, 403)                                                     // 缺防伪造请求头
        let models = await e.service.handle(HTTPRequest(method: "POST", target: "/api/ai/models", headers: headers,
                                                        body: modelsBody(fake).data()))
        XCTAssertEqual(models.status, 403)
        headers = HTTPHeaders([("host", "127.0.0.1:37415")])
        let delete = await e.service.handle(HTTPRequest(method: "DELETE", target: "/api/ai", headers: headers, body: Data()))
        XCTAssertEqual(delete.status, 403)
        let got14 = try await fake.requests().isEmpty
        XCTAssertTrue(got14)
    }

    func testModelListIsReadWithWhatIsInTheForm() async throws {
        for format in ["openai", "anthropic"] {
            let fake = try await FakeLLM.fresh()
            let e = try env()
            let got = await call(e, "POST", "/api/ai/models", modelsBody(fake, format))
            XCTAssertEqual(got.0, 200)
            XCTAssertEqual(got.1["note"], "")
            XCTAssertEqual(Array(got.1["models"]!.arrayValue!.prefix(3)), ["test-model-pro", "test-model", "test-model-mini"])
            XCTAssertFalse(got.1.serialized().contains(FakeLLM.goodKey))
            let got15 = try await fake.requests().map { "\($0["method"]!.stringValue!) \($0["path"]!.stringValue!)" }
            XCTAssertEqual(got15, ["GET /v1/models"])
            let got16 = await call(e, "GET", "/api/ai").1["profile"]
            XCTAssertEqual(got16, .null)             // 只是读列表：什么都没保存
            XCTAssertFalse(FileManager.default.fileExists(atPath: e.dataDir.appendingPathComponent("ai_api.json").path))

            let bad = await call(e, "POST", "/api/ai/models", modelsBody(fake, format, ["api_key": "sk-wrong-key-000000"]))
            XCTAssertEqual(bad.0, 502)
            XCTAssertFalse(bad.1.serialized().contains("sk-wrong"))
            XCTAssertTrue(bad.1["error"]!.stringValue!.hasPrefix("没有读到模型列表。") && bad.1["error"]!.stringValue!.contains("401"))
        }
    }

    func testModelListFollowsTheSameRulesAsSaving() async throws {
        let fake = try await FakeLLM.fresh()
        let e = try env()
        let cases: [(JSONObject, String)] = [(["base_url": "http://api.example.com/v1"], "https://"),
                                             (["provider": "nope"], "选择要接入的服务"),
                                             (["base_url": "https://user:pw@api.example.com"], "用户名或密码"),
                                             (["format": "telnet"], "接口格式"),
                                             (["base_url": "https://api.example.com/v1", "api_key": ""], "请填写 API Key")]
        for (change, hint) in cases {
            let resp = await call(e, "POST", "/api/ai/models", modelsBody(fake, "openai", change))
            XCTAssertEqual(resp.0, 400, "\(change)")
            XCTAssertTrue(resp.1["error"]!.stringValue!.contains(hint), "\(change) \(resp.1)")
        }
        let got17 = try await fake.requests().isEmpty
        XCTAssertTrue(got17)                                    // 不合要求的，一个请求都没发出去
        let tooLong = await call(e, "POST", "/api/ai/models", ["provider": "deepseek", "api_key": .string(String(repeating: "k", count: 5000))])
        XCTAssertEqual(tooLong.0, 422)

        let preset = await call(e, "POST", "/api/ai/models", modelsBody(fake, "openai", ["provider": "siliconflow"]))
        XCTAssertEqual(preset.1, ["models": ["test-model-pro", "test-model", "test-model-mini"], "note": "只列出对话模型"])
        let got18 = try await fake.requests().last?["query"]
        XCTAssertEqual(got18, ["sub_type": "chat"])
    }

    func testModelListReusesTheSavedKeyOnlyForItsOwnAddress() async throws {
        let fake = try await FakeLLM.fresh()
        let e = try env()
        _ = await call(e, "PUT", "/api/ai", aiBody(fake))
        let again = await call(e, "POST", "/api/ai/models", modelsBody(fake, "openai", ["api_key": ""]))
        XCTAssertEqual(again.0, 200)                                                         // 地址没换：密钥留空即沿用
        let got19 = try await fake.requests().last?["headers"]?["authorization"]
        XCTAssertEqual(got19, .string("Bearer \(FakeLLM.goodKey)"))

        _ = try await FakeLLM.fresh()
        let port = fake.url.split(separator: ":").last!
        let moved = await call(e, "POST", "/api/ai/models", ["provider": "other", "format": "openai", "api_key": "",
                                                             "base_url": .string("http://localhost:\(port)/v1")])
        XCTAssertEqual(moved.0, 502)
        let got20 = try await fake.requests().map { $0["headers"]?["authorization"] ?? .null }
        XCTAssertEqual(got20, [.null])   // 旧密钥没有被发到新地址
        let got21 = await call(e, "GET", "/api/ai").1["profile"]?["model"]
        XCTAssertEqual(got21, "test-model")    // 读列表不会动已保存的设置
    }
}
