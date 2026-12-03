import XCTest
@testable import KanpanCore

/// 阶段 4：AI 助手里不联网的部分，和 Python 版（expected/ai.json）逐项一致：接口地址的整理、哪些主机算本机、
/// 填写内容的校验和密钥的沿用、报错说明、流式增量的合并、历史的裁剪和整理、工具调用的说明、每轮附带的环境信息。
final class AIParityTests: XCTestCase {
    static let fixture = Fixture.load("expected/ai")
    var fixture: JSON { Self.fixture }
    static let key = "sk-test-not-a-real-key-1234"          // tests/fake_llm.py 的测试专用密钥

    func same(_ actual: JSON?, _ expected: JSON?, _ label: String, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertJSONClose(actual, expected, label, tolerance: 0, file: file, line: line)
    }

    func testBaseURLsAreNormalizedLikePython() {
        for c in fixture["normalize"]!.arrayValue! {
            let raw = c["raw"]!.stringValue!, format = c["format"]!.stringValue!
            do {
                let url = try AIProfiles.normalizeBaseURL(raw, format)
                XCTAssertEqual(url, c["url"]?.stringValue, "\(raw) [\(format)] 应该报错：\(c["error"] ?? .null)")
            } catch let error as ProfileError {
                XCTAssertEqual(error.message, c["error"]?.stringValue, "\(raw) [\(format)] 应该是 \(c["url"] ?? .null)")
            } catch {
                XCTFail("\(raw)：\(error)")
            }
        }
    }

    func testLocalHostsAreRecognizedLikePython() {
        for c in fixture["local"]!.arrayValue! {
            XCTAssertEqual(AIProfiles.isLocalHost(c["host"]!.stringValue!), c["local"]!.boolValue!, c["host"]!.stringValue!)
        }
    }

    func testFilledInFormsAreCheckedLikePython() throws {
        let current = try AIProfiles.build(provider: "deepseek", baseURL: "", model: "deepseek-v4-pro", apiKey: Self.key)
        for c in fixture["builds"]!.arrayValue! {
            let label = c.description
            do {
                let p = try AIProfiles.build(provider: c["provider"]!.stringValue!, baseURL: c["base_url"]!.stringValue!,
                                             model: c["model"]!.stringValue!, apiKey: c["api_key"]!.stringValue!,
                                             current: c["current"]!.boolValue! ? current : nil, format: c["format"]!.stringValue!,
                                             needModel: c["need_model"]!.boolValue!)
                XCTAssertNil(c["error"], label)
                same(["provider": .string(p.provider), "format": .string(p.format), "base_url": .string(p.baseURL),
                      "model": .string(p.model), "api_key": .string(p.apiKey)], c["profile"], label)
                same(p.publicJSON, c["public"], label)
                XCTAssertEqual(p.fingerprint, c["fingerprint"]?.stringValue, label)
                XCTAssertEqual(p.isAnthropicOfficial, c["official"]?.boolValue, label)
                XCTAssertEqual(p.host, c["host"]?.stringValue, label)
            } catch let error as ProfileError {
                XCTAssertEqual(error.message, c["error"]?.stringValue, label)
            }
        }
        let old = AIProfile(provider: "openai-compatible", format: "openai", baseURL: "https://api.example.com/v1", model: "m",
                            apiKey: Self.key)
        same(old.publicJSON, fixture["old_profile_public"], "旧版本存的服务名当作「其他」")
    }

    func testProviderErrorsAreExplainedLikePython() {
        for c in fixture["details"]!.arrayValue! {
            let body = c["body"]!
            XCTAssertEqual(WireRules.detail(body), c["detail"]!.stringValue!, body.description)
        }
        for c in fixture["statuses"]!.arrayValue! {
            let e = WireRules.statusError(c["status"]!.intValue!, c["detail"]!.stringValue!, c["key"]!.stringValue!)
            XCTAssertEqual(e.message, c["message"]!.stringValue!)
            XCTAssertEqual(e.config, c["config"]!.boolValue!, c["message"]!.stringValue!)
        }
        let zhipu = AIProfile(provider: "zhipu", format: "openai", baseURL: "https://open.bigmodel.cn/api/paas/v4", model: "",
                              apiKey: Self.key)
        let mine = AIProfile(provider: "other", format: "openai", baseURL: "https://relay.example/v1", model: "", apiKey: Self.key)
        for c in fixture["listing_errors"]!.arrayValue! {
            let e = WireRules.listingError(c["status"]!.intValue!, "said", c["profile"] == "preset" ? zhipu : mine)
            XCTAssertEqual(e.message, c["message"]!.stringValue!)
            XCTAssertEqual(e.config, c["config"]!.boolValue!, e.message)
            XCTAssertEqual(e.noListing, c["no_listing"]!.boolValue!, e.message)
        }
    }

    func testModelListsAreReadLikePython() {
        for c in fixture["model_ids"]!.arrayValue! {
            XCTAssertEqual(WireRules.modelID(c["item"]!, strip: c["strip"]!.stringValue!), c["id"]!.stringValue!,
                           c.description)
        }
        for c in fixture["list_items"]!.arrayValue! {
            same(WireRules.listItems(c["body"]!).map(JSON.array) ?? .null, c["items"], c["body"]!.description)
        }
    }

    func testStreamedPiecesAreMergedLikePython() {
        for c in fixture["tool_calls"]!.arrayValue! {
            var slots: [OpenAIWire.ToolSlot] = []
            for item in c["items"]!.arrayValue! { OpenAIWire.mergeToolCall(&slots, item) }
            let actual: [JSON] = slots.map { s in
                var o: JSONObject = ["id": .string(s.id), "name": .string(s.name), "arguments": .string(s.arguments)]
                if !s.extra.isEmpty { o["extra"] = .object(s.extra) }
                return .object(o)
            }
            same(.array(actual), c["slots"], c["items"]!.description)
        }
        for c in fixture["extras"]!.arrayValue! {
            var acc = JSONObject()
            for delta in c["deltas"]!.arrayValue! { OpenAIWire.collectExtras(&acc, delta.objectValue ?? JSONObject()) }
            same(.object(acc), c["extras"], c["deltas"]!.description)
        }
        for c in fixture["cache_marks"]!.arrayValue! {
            same(.array(AnthropicWire.withCacheMark(c["messages"]!.arrayValue!)), c["marked"], c["messages"]!.description)
        }
    }

    func testHistoryIsTrimmedAndSummarizedLikePython() {
        let history = fixture["trim"]!["history"]!.arrayValue!
        for c in fixture["trim"]!["cases"]!.arrayValue! {
            XCTAssertEqual(DirectBrain.trimHistory(history, limit: c["limit"]!.intValue!).count, c["kept"]!.intValue!,
                           "limit \(c["limit"]!)")
        }
        for c in fixture["digests"]!.arrayValue! {
            XCTAssertEqual(DirectBrain.transcriptDigest(c["messages"]!.arrayValue!.map { $0.objectValue! }),
                           c["digest"]!.stringValue!)
        }
        for c in fixture["clips"]!.arrayValue! {
            XCTAssertEqual(DirectBrain.clipTail(c["text"]!.stringValue!, c["limit"]!.intValue!), c["clipped"]!.stringValue!,
                           c.description)
        }
    }

    func testToolCallsAndContextAreDescribedLikePython() {
        for c in fixture["described"]!.arrayValue! {
            XCTAssertEqual(Tools.describeCall(c["name"]!.stringValue!, c["args"]), c["text"]!.stringValue!, c.description)
        }
        let parser = ISO8601DateFormatter()
        for c in fixture["context_notes"]!.arrayValue! {
            XCTAssertEqual(Prompts.contextNote(parser.date(from: c["now"]!.stringValue!)!), c["note"]!.stringValue!)
        }
        XCTAssertEqual(Tools.definitions.count, 16)                                // 和 Python 版的 TOOLS 一样多
        XCTAssertFalse(Prompts.system.isEmpty)
    }

    func testMessagesAreShapedLikePython() {
        let results = [ToolResult(["quotes": [["symbol": "600519.SH", "price": 1485.75, "name": "贵州茅台"]]]),
                       ToolResult(["error": "数据源超时"], isError: true)]
        let calls = [ToolCall(id: "c1", name: "get_quotes", args: [:]), ToolCall(id: "c2", name: "get_technical_indicators", args: [:])]
        for format in ["anthropic", "openai"] {
            let wire = WireRules.make(AIProfile(provider: "other", format: format, baseURL: "http://127.0.0.1:9", model: "m",
                                                apiKey: Self.key))
            let expected = fixture["wire_shapes"]![format]!
            same(.array(["", "记录"].map { wire.userMessage("问题", note: "环境", carry: $0) }), expected["user"], format)
            same(.array(wire.toolResults(Array(zip(calls, results)))), expected["results"], format)
        }
    }
}
