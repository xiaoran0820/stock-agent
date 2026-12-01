import XCTest
@testable import KanpanCore

/// 设置页的「读取模型列表」：真实的收发代码 + 本地模拟的模型服务。照搬 tests/test_model_list.py：
/// 两种接口格式、几家文档里和标准做法不同的地方、读不到时怎么向用户说明，以及密钥的去向。
final class AIModelListTests: XCTestCase {
    let chat = ["test-model-pro", "test-model", "test-model-mini"]          // 模拟服务里的对话模型，新发布的在前
    var all: [String] { chat + ["test-image", "test-embedding"] }

    /// 和后端一样：照表单里的内容组出一份还没有模型名称的配置
    func probe(_ fake: FakeLLM, _ provider: String = "other", format: String = "openai", path: String? = nil,
               key: String = FakeLLM.goodKey) throws -> AIProfile {
        try AIProfiles.build(provider: provider, baseURL: fake.url + (path ?? (format == "anthropic" ? "" : "/v1")), model: "",
                             apiKey: key, format: format, needModel: false)
    }

    func list(_ profile: AIProfile) async throws -> ModelList { try await WireRules.make(profile).listModels() }

    func failure(_ profile: AIProfile, file: StaticString = #filePath, line: UInt = #line) async -> WireError {
        do {
            let found = try await list(profile)
            XCTFail("应该读不到，却读到了 \(found.ids)", file: file, line: line)
        } catch let error as WireError {
            return error
        } catch {
            XCTFail("\(error)", file: file, line: line)
        }
        return WireError("")
    }

    // MARK: 标准的做法

    func testOpenAICompatibleListIsReadNewestFirst() async throws {
        let fake = try await FakeLLM.fresh()
        let found = try await list(try probe(fake))
        XCTAssertEqual(found.ids, all)                     // 服务商给的顺序很随意，按发布时间重排
        XCTAssertEqual(found.note, "")
        let requests = try await fake.requests()
        XCTAssertEqual(requests.count, 1)
        XCTAssertEqual(requests[0]["method"], "GET")
        XCTAssertEqual(requests[0]["path"], "/v1/models")
        XCTAssertEqual(requests[0]["query"], [:])
        XCTAssertEqual(requests[0]["headers"]?["authorization"], .string("Bearer \(FakeLLM.goodKey)"))
        XCTAssertEqual(requests[0]["headers"]?["accept"], "application/json")
        XCTAssertNil(requests[0]["headers"]?["content-type"])
    }

    func testAnthropicFormatListIsReadPageByPage() async throws {
        let fake = try await FakeLLM.fresh()
        try await fake.config(["page_size": 2])
        let got1 = try await list(try probe(fake, format: "anthropic")).ids
        XCTAssertEqual(got1, chat)
        var requests = try await fake.requests()
        XCTAssertEqual(requests.map { $0["path"]! }, ["/v1/models", "/v1/models"])
        XCTAssertEqual(requests[0]["query"], [:])                                        // 兼容服务：不带它可能不认识的参数
        XCTAssertEqual(requests[1]["query"], ["after_id": "test-model"])
        XCTAssertEqual(requests[0]["headers"]?["authorization"], .string("Bearer \(FakeLLM.goodKey)"))
        XCTAssertEqual(requests[0]["headers"]?["x-api-key"], .string(FakeLLM.goodKey))

        _ = try await FakeLLM.fresh()
        try await fake.config(["page_size": 2, "ignore_cursor": true])                  // 不理会翻页参数、每次都回第一页的服务
        let got2 = try await list(try probe(fake, format: "anthropic")).ids
        XCTAssertEqual(got2, Array(chat.prefix(2)))
        requests = try await fake.requests()
        XCTAssertEqual(requests.count, 2)                                                 // 发现没有新东西就停，不会一直翻下去
    }

    func testOfficialAnthropicAPIIsAskedForActiveModelsInOnePage() async throws {
        let fake = try await FakeLLM.fresh()
        let saved = AIProfiles.anthropicHost
        AIProfiles.anthropicHost = "127.0.0.1"                                            // 让模拟服务被当成官方接口
        defer { AIProfiles.anthropicHost = saved }
        let profile = AIProfile(provider: "anthropic", format: "anthropic", baseURL: fake.url, model: "", apiKey: FakeLLM.goodKey)
        XCTAssertTrue(profile.isAnthropicOfficial)
        let got3 = try await list(profile).ids
        XCTAssertEqual(got3, chat)
        let requests = try await fake.requests()
        XCTAssertEqual(requests.count, 1)
        let query = requests[0]["query"]!.objectValue!
        XCTAssertEqual(query["limit"], .string(String(WireRules.maxModels)))
        XCTAssertEqual(query.pairs.filter { $0.key.hasPrefix("lifecycle") }.map(\.value), ["active"])   // 只要对新用户开放的
    }

    // MARK: 文档里和标准做法不同的几家

    func testQwenUsesTheNativeListingWithItsFilters() async throws {
        let fake = try await FakeLLM.fresh()
        let found = try await list(try probe(fake, "qwen", path: "/compatible-mode/v1"))
        XCTAssertEqual(found.ids, ["test-model", "test-model-pro"])
        XCTAssertTrue(found.note.contains("工具调用"))
        let requests = try await fake.requests()
        XCTAssertEqual(requests.count, 1)
        XCTAssertEqual(requests[0]["path"], "/api/v1/models")                             // 同一台主机上的另一个路径
        XCTAssertEqual(requests[0]["query"], ["capabilities": "TG", "features": "function-calling", "page_size": "100",
                                              "page_no": "1"])
        XCTAssertEqual(requests[0]["headers"]?["authorization"], .string("Bearer \(FakeLLM.goodKey)"))
    }

    func testQwenListingIsPagedUntilTheTotalIsReached() async throws {
        let fake = try await FakeLLM.fresh()
        let models: [JSON] = (0..<250).map { ["id": .string(String(format: "qwen-test-%03d", $0)), "created": 0, "kind": "chat",
                                              "tools": true] }
        try await fake.config(["models": .array(models)])
        let got4 = try await list(try probe(fake, "qwen", path: "/compatible-mode/v1")).ids
        XCTAssertEqual(got4, models.map { $0["id"]!.stringValue! })
        let got5 = try await fake.requests().map { $0["query"]!["page_no"]! }
        XCTAssertEqual(got5, ["1", "2", "3"])

        _ = try await FakeLLM.fresh()
        try await fake.config(["models": .array(models), "ignore_cursor": true])        // 每次都回第一页
        let got6 = try await list(try probe(fake, "qwen", path: "/compatible-mode/v1")).ids.count
        XCTAssertEqual(got6, 100)
        let got7 = try await fake.requests().count
        XCTAssertEqual(got7, 2)
    }

    func testOtherDocumentedVariations() async throws {
        let cases: [(String, String, JSON, [String], String)] = [
            ("xai", "/v1/language-models", [:], chat, ""),
            ("siliconflow", "/v1/models", ["sub_type": "chat"], chat, "只列出对话模型"),
            ("openrouter", "/v1/models", ["supported_parameters": "tools"], Array(chat.prefix(2)), "只列出支持工具调用的模型"),
            ("deepseek", "/v1/models", [:], all, ""),
        ]
        for (provider, path, query, ids, note) in cases {
            let fake = try await FakeLLM.fresh()
            let found = try await list(try probe(fake, provider))
            XCTAssertEqual(found.ids, ids, provider)
            XCTAssertEqual(found.note, note, provider)
            let requests = try await fake.requests()
            XCTAssertEqual(requests.count, 1, provider)
            XCTAssertEqual(requests[0]["path"], .string(path), provider)
            XCTAssertEqual(requests[0]["query"], query, provider)
        }
    }

    func testGeminiNamesLoseTheirPrefix() async throws {
        let fake = try await FakeLLM.fresh()
        try await fake.config(["model_prefix": "models/"])
        let got8 = try await list(try probe(fake, "gemini")).ids
        XCTAssertEqual(got8, all)
        let got9 = try await list(try probe(fake, "other")).ids
        XCTAssertEqual(got9, all.map { "models/\($0)" })   // 别家的名称原样保留
    }

    func testStandardPathIsTriedWhenTheDocumentedOneFails() async throws {
        let fake = try await FakeLLM.fresh()
        try await fake.config(["canned": ["/api/v1/models": [404, ["code": "NotFound", "message": "no such api"]]]])
        var found = try await list(try probe(fake, "qwen"))
        XCTAssertEqual(found.ids, all)
        XCTAssertEqual(found.note, "")                                                    // 标准路径没有筛选，说明也就不带
        var requests = try await fake.requests()
        XCTAssertEqual(requests.map { $0["path"]! }, ["/api/v1/models", "/v1/models"])
        XCTAssertNil(requests[1]["query"]?["page_no"])

        _ = try await FakeLLM.fresh()
        try await fake.config(["canned": ["/v1/language-models": [200, ["models": []]]]])   // 文档里的地址回了个空列表
        found = try await list(try probe(fake, "xai"))
        XCTAssertEqual(found.ids, all)
        requests = try await fake.requests()
        XCTAssertEqual(requests.map { $0["path"]! }, ["/v1/language-models", "/v1/models"])
    }

    // MARK: 读不到的时候

    func testWrongKeyAndMissingListingAreToldApart() async throws {
        for format in ["anthropic", "openai"] {
            let fake = try await FakeLLM.fresh()
            var error = await failure(try probe(fake, format: format, key: "sk-wrong-key-000000"))
            XCTAssertTrue(error.message.contains("API Key 无效") && error.message.contains("401") && !error.message.contains("sk-wrong"))
            XCTAssertTrue(error.message.contains("可能是这家服务不提供模型列表"))       // 光凭 401 分不清是哪种情况，两种都说到

            error = await failure(try probe(fake, format: format, path: "/nowhere"))
            XCTAssertTrue(error.message.contains("不提供模型列表（HTTP 404）") && error.message.contains("手动填写"), error.message)
            XCTAssertTrue(error.message.contains("核对") && !error.config, error.message)   // 地址是自己填的：提醒核对，但不算填错

            error = await failure(try probe(fake, format: format, path: "/moved" + (format == "anthropic" ? "" : "/v1")))
            XCTAssertTrue(error.message.contains("跳转") && error.message.contains("307"), error.message)
            let paths = try await fake.requests().map { $0["path"]!.stringValue! }
            XCTAssertTrue(paths.last!.hasPrefix("/moved"))                                // 没有跟着跳转走

            _ = try await FakeLLM.fresh()
            error = await failure(try AIProfiles.build(provider: "other", baseURL: "http://127.0.0.1:9" + (format == "anthropic" ? "" : "/v1"),
                                                       model: "", apiKey: FakeLLM.goodKey, format: format, needModel: false))
            XCTAssertTrue(error.message.contains("连不上接口地址 http://127.0.0.1:9"), error.message)
            let got10 = try await fake.requests().isEmpty
            XCTAssertTrue(got10)
        }
    }

    func testPresetAddressWithoutAListingIsNotBlamedOnTheUser() {
        let preset = AIProfile(provider: "zhipu", format: "openai", baseURL: AIProfiles.preset("zhipu")!.baseURL, model: "",
                               apiKey: FakeLLM.goodKey)
        for status in [404, 405, 501] {
            let error = WireRules.listingError(status, "", preset)
            XCTAssertTrue(error.message.contains("HTTP \(status)") && !error.message.contains("核对"))
        }
        XCTAssertTrue(WireRules.listingError(401, "", preset).message.contains("401") && WireRules.listingError(401, "", preset).config)
        XCTAssertFalse(WireRules.listingError(500, "", preset).message.contains("不提供模型列表"))
    }

    func testUnexpectedAnswersAreExplained() async throws {
        for format in ["anthropic", "openai"] {
            let fake = try await FakeLLM.fresh()
            let target = try probe(fake, format: format)
            try await fake.config(["canned": ["/v1/models": [200, "<html>welcome</html>"]]])
            let got11 = await failure(target).message
            XCTAssertEqual(got11, WireRules.notAList, format)
            try await fake.config(["canned": ["/v1/models": [200, ["object": "list", "data": []]]]])
            let got12 = await failure(target).message
            XCTAssertEqual(got12, WireRules.emptyList, format)
            try await fake.config(["canned": ["/v1/models": [200, ["object": "list", "data": [["id": "has space"], ["id": 7], ["name": "x"]]]]]])
            let got13 = await failure(target).message
            XCTAssertEqual(got13, WireRules.emptyList, format)    // 没有一项像模型名称
            try await fake.config(["canned": ["/v1/models": [400, ["error": ["message": .string("bad request for \(FakeLLM.goodKey)")]]]]])
            let error = await failure(target)
            XCTAssertTrue(!error.message.contains(FakeLLM.goodKey) && error.message.contains("***") && error.message.contains("HTTP 400"),
                          error.message)
        }
    }

    func testOpenAICompatibleOddities() async throws {
        let fake = try await FakeLLM.fresh()
        let target = try probe(fake)
        try await fake.config(["canned": ["/v1/models": [200, ["error": ["message": "listing is disabled for this key"]]]]])
        let got14 = await failure(target).message
        XCTAssertEqual(got14, WireRules.notAList + "服务商的说明：listing is disabled for this key")

        let junk: JSON = [["id": "ok-1", "created": 5], ["id": "has space"], ["id": ""], ["id": 7], ["name": "no-id"], "bare-name",
                          ["id": .string(String(repeating: "x", count: 200))], ["id": "ok-1"], ["id": " padded "],
                          ["model": "by-model-key"], nil, ["id": "ok-2", "created": true]]
        try await fake.config(["canned": ["/v1/models": [200, junk]]])                  // 直接回一个数组的也认
        let got15 = try await list(target).ids
        XCTAssertEqual(got15, ["ok-1", "bare-name", "padded", "by-model-key", "ok-2"])

        let many: JSON = ["data": .array((0..<(WireRules.maxModels + 50)).map { ["id": .string("m-\($0)")] })]
        try await fake.config(["canned": ["/v1/models": [200, many]]])
        let found = try await list(target).ids
        XCTAssertEqual(found.count, WireRules.maxModels)
        XCTAssertEqual(found.first, "m-0")

        let saved = WireRules.listBytes
        WireRules.listBytes = 2000
        defer { WireRules.listBytes = saved }
        let got16 = await failure(target).message.contains("太大")
        XCTAssertTrue(got16)
    }

    func testMostSpecificReasonWinsWhenBothPathsFail() async throws {
        let fake = try await FakeLLM.fresh()
        try await fake.config(["canned": ["/api/v1/models": [401, ["code": "InvalidApiKey", "message": "Invalid API-key provided."]]]])
        let error = await failure(try probe(fake, "qwen", path: "/compatible-mode/v1"))   // 标准路径在这里是 404
        XCTAssertTrue(error.message.contains("401") && error.message.contains("Invalid API-key provided."), error.message)
        let got17 = try await fake.requests().map { $0["path"]! }
        XCTAssertEqual(got17, ["/api/v1/models", "/compatible-mode/v1/models"])

        try await fake.config(["canned": ["/api/v1/models": [404, ["message": "nope"]]]])
        let got18 = await failure(try probe(fake, "qwen", path: "/compatible-mode/v1")).message.contains("不提供模型列表")
        XCTAssertTrue(got18)
    }

    // MARK: 密钥只去它该去的地方

    func testListingNeverUsesAnotherToolsEnvironment() async throws {
        setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Gateway-Secret: other-tools-secret\nX-Team: research", 1)
        setenv("ANTHROPIC_AUTH_TOKEN", "other-tools-token", 1)
        setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9", 1)
        defer {
            for name in ["ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"] { unsetenv(name) }
        }
        let fake = try await FakeLLM.fresh()
        for format in ["anthropic", "openai"] {
            let got19 = try await list(try probe(fake, format: format)).ids.isEmpty
            XCTAssertFalse(got19)
        }
        let requests = try await fake.requests()
        XCTAssertEqual(requests.count, 2)                                                 // 都发到了填写的地址
        for request in requests {
            let headers = request["headers"]!
            XCTAssertNil(headers["x-gateway-secret"])
            XCTAssertNil(headers["x-team"])
            XCTAssertEqual(headers["authorization"], .string("Bearer \(FakeLLM.goodKey)"))
            XCTAssertFalse(headers.serialized().contains("other-tools"))
        }
    }

    func testEveryListingRequestStaysOnTheFilledInHost() async throws {
        let fake = try await FakeLLM.fresh()
        for preset in AIProfiles.presets {
            let format = preset.format.isEmpty ? "openai" : preset.format
            _ = try? await list(try probe(fake, preset.id, format: format, path: "/some/base"))   // 读没读到无所谓，只看请求发去了哪里
        }
        let requests = try await fake.requests()
        XCTAssertGreaterThanOrEqual(requests.count, AIProfiles.presets.count)
        XCTAssertEqual(Set(requests.map { $0["headers"]!["host"]!.stringValue! }), [fake.host])
    }

    func testLocalServiceWithoutAKeySendsNoAuthHeader() async throws {
        let fake = try await FakeLLM.fresh()
        let error = await failure(try probe(fake, key: ""))
        let requests = try await fake.requests()
        XCTAssertNil(requests[0]["headers"]?["authorization"])
        XCTAssertTrue(error.message.contains("401"))                                       // 这个模拟服务要密钥
    }
}
