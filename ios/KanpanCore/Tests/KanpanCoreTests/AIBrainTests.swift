import XCTest
@testable import KanpanCore

/// 直连自己的 API：真实的收发代码 + 本地模拟的模型服务，把一轮对话的各种情形端到端跑一遍（两种接口格式）。
/// 照搬 tests/test_brain_direct.py。
final class AIBrainTests: XCTestCase {
    let formats = ["anthropic", "openai"]

    override func setUp() {
        WireRules.pause = { _ in }                  // 重试不用真的等
    }

    func json(_ value: JSON) -> String { value.serialized() }

    // MARK: 正常的一轮

    func testFullTurnStreamsTextAndRoundTripsTools() async throws {
        for format in formats {
            let fake = try await FakeLLM.fresh()
            let rig = try Rig(fake, format)
            let rec = try await rig.ask("茅台怎么样")
            XCTAssertEqual(rec.names(), ["delta", "usage", "message", "tool_start", "tool_end", "tool_start", "tool_end",
                                         "delta", "usage", "message"], format)
            XCTAssertEqual(rec.texts("delta").joined(), FakeLLM.m1 + FakeLLM.m2, format)    // 流式片段拼起来就是完整文字
            XCTAssertEqual(rec.texts("message"), [FakeLLM.m1, FakeLLM.m2], format)
            XCTAssertEqual(rec.of("tool_start").map(\.name), ["get_quotes", "get_technical_indicators"])
            XCTAssertEqual(rec.of("tool_start").map(\.args), [["symbols": ["600519"]], ["symbol": "600519"]])
            XCTAssertEqual(rec.of("tool_end").map { $0.result!.isError }, [false, true])
            XCTAssertTrue(rec.of("usage").allSatisfy { $0.usage == (1200, 50) } && rec.of("usage").count == 2, format)
            XCTAssertTrue(rec.of("error").isEmpty, format)

            let requests = try await fake.requests()
            let bodies = requests.map { $0["body"]! }
            XCTAssertEqual(bodies.count, 2)
            XCTAssertEqual(bodies[0]["model"], "test-model")
            XCTAssertEqual(bodies[0]["stream"], true)
            XCTAssertEqual(bodies[0]["tools"]?.arrayValue?.count, 16)              // 第二阶段加了选股、策略信号两个工具
            let asked = Rig.userText(bodies[0])
            XCTAssertTrue(asked.hasPrefix("茅台怎么样") && asked.contains("【应用环境信息，非用户输入】"), asked)
            XCTAssertEqual(requests[0]["headers"]?["authorization"], .string("Bearer \(FakeLLM.goodKey)"))
            XCTAssertTrue(json(bodies[1]["messages"]!).contains("1485.75"))                     // 工具结果回传给了模型
            XCTAssertTrue(json(bodies[1]["messages"]!).contains("数据源超时"))

            // 这一轮完整走完：原始历史存进本机数据库，下一轮接着用
            let saved = try XCTUnwrap(rig.state)
            XCTAssertEqual(saved["carry"], "")
            XCTAssertEqual(saved["messages"]?.arrayValue?.first?["role"], "user")
            XCTAssertEqual(saved["messages"]?.arrayValue?.last?["role"], "assistant")
            XCTAssertFalse(json(.object(saved)).contains(FakeLLM.goodKey))
        }
    }

    func testAnthropicRequestShape() async throws {
        let fake = try await FakeLLM.fresh()
        _ = try await Rig(fake, "anthropic").ask("茅台怎么样")
        let requests = try await fake.requests()
        let first = requests[0]["body"]!, second = requests[1]["body"]!
        XCTAssertEqual(requests[0]["path"], "/v1/messages")
        XCTAssertEqual(first["system"], .string(Prompts.system))
        XCTAssertEqual(first["max_tokens"], .int(WireRules.maxTokens))
        XCTAssertTrue(first["tools"]!.arrayValue!.allSatisfy { Set($0.objectValue!.keys) == ["name", "description", "input_schema"] })
        XCTAssertFalse(json(.array(requests.map { $0["body"]! })).contains("cache_control"))   // 兼容服务不一定支持缓存标记
        XCTAssertEqual(requests[0]["headers"]?["x-api-key"], .string(FakeLLM.goodKey))       // 非官方地址：两种带密钥的头都给

        let messages = second["messages"]!.arrayValue!
        let assistant = messages[1], results = messages[2]
        XCTAssertEqual(assistant["content"]!.arrayValue!.map { $0["type"]! }, ["thinking", "text", "tool_use", "tool_use"])
        XCTAssertTrue(assistant["content"]![0]!["signature"]!.stringValue!.hasPrefix("sig-"))   // 思考块原样带回
        XCTAssertEqual(results["content"]!.arrayValue!.map { $0["type"]! }, ["tool_result", "tool_result"])
        XCTAssertEqual(results["content"]!.arrayValue!.map { $0["tool_use_id"]! },
                       Array(assistant["content"]!.arrayValue![2...]).map { $0["id"]! })
        XCTAssertNil(results["content"]![0]!["is_error"])
        XCTAssertEqual(results["content"]![1]!["is_error"], true)
    }

    func testCacheMarksGoOnlyToTheOfficialAnthropicAPI() {
        let official = AnthropicWire(AIProfile(provider: "anthropic", format: "anthropic", baseURL: "https://api.anthropic.com",
                                               model: "claude-opus-5-5", apiKey: FakeLLM.goodKey))
        let history: [JSON] = [["role": "user", "content": [["type": "text", "text": "问"], ["type": "text", "text": "环境"]]]]
        let (system, messages) = official.prompt("提示词", history)
        XCTAssertEqual(system, [["type": "text", "text": "提示词", "cache_control": ["type": "ephemeral"]]])
        XCTAssertEqual(messages[0]["content"]!.arrayValue!.map { $0["cache_control"] != nil }, [false, true])
        XCTAssertFalse(JSON.array(history).serialized().contains("cache_control"))          // 只加在发出去的副本上
        let relay = AnthropicWire(AIProfile(provider: "minimax", format: "anthropic", baseURL: "https://api.minimax.cn/anthropic",
                                            model: "MiniMax-M3", apiKey: FakeLLM.goodKey))
        let plain = relay.prompt("提示词", history)
        XCTAssertEqual(plain.0, "提示词")
        XCTAssertEqual(plain.1, history)
    }

    func testOpenAIRequestShape() async throws {
        let fake = try await FakeLLM.fresh()
        _ = try await Rig(fake, "openai").ask("茅台怎么样")
        let requests = try await fake.requests()
        let first = requests[0]["body"]!, second = requests[1]["body"]!
        XCTAssertEqual(requests[0]["path"], "/v1/chat/completions")
        XCTAssertEqual(first["messages"]![0], ["role": "system", "content": .string(Prompts.system)])
        XCTAssertEqual(first["stream_options"], ["include_usage": true])
        XCTAssertNil(first["max_tokens"])
        XCTAssertEqual(first["tools"]![0]!["type"], "function")
        XCTAssertEqual(Set(first["tools"]![0]!["function"]!.objectValue!.keys), ["name", "description", "parameters"])
        XCTAssertNil(requests[0]["headers"]?["x-api-key"])

        let tail = Array(second["messages"]!.arrayValue!.dropFirst(2))
        let assistant = tail[0]
        XCTAssertEqual(assistant["content"], .string(FakeLLM.m1))
        XCTAssertEqual(assistant["reasoning_content"], "先想想")                            // 思考内容原样带回
        XCTAssertEqual(assistant["tool_calls"]!.arrayValue!.map { $0["function"]!["name"]! }, ["get_quotes", "get_technical_indicators"])
        XCTAssertEqual(try JSON.parse(assistant["tool_calls"]![0]!["function"]!["arguments"]!.stringValue!), ["symbols": ["600519"]])
        XCTAssertEqual(tail[1...].map { $0["role"]! }, ["tool", "tool"])
        XCTAssertEqual(tail[1...].map { $0["tool_call_id"]! }, assistant["tool_calls"]!.arrayValue!.map { $0["id"]! })
    }

    func testHistoryIsReplayedOnTheNextTurn() async throws {
        for format in formats {
            let fake = try await FakeLLM.fresh()
            let rig = try Rig(fake, format)
            _ = try await rig.ask("茅台怎么样")
            let before = rig.state!["messages"]!.arrayValue!.count
            let rec = try await rig.ask("PLAIN 那估值呢")
            // 模拟服务会检查：历史里的助手消息缺了思考内容就返回 400 —— 没报错说明原样带回了
            XCTAssertTrue(rec.of("error").isEmpty, "\(format) \(rec.texts("error"))")
            XCTAssertEqual(rec.texts("message"), [FakeLLM.m2])
            let third = try await fake.bodies()[2]
            XCTAssertTrue(Rig.userText(third, 0).hasPrefix("茅台怎么样") && Rig.userText(third).hasPrefix("PLAIN 那估值呢"))
            XCTAssertEqual(rig.state!["messages"]!.arrayValue!.count, before + 2)
        }
    }

    func testConnectionIsReusedWhileSettingsStayTheSame() async throws {
        let fake = try await FakeLLM.fresh()
        let rig = try Rig(fake, "openai")
        let w1 = rig.brain.wire(for: rig.profiles.get()!)
        XCTAssertTrue(rig.brain.wire(for: rig.profiles.get()!) === w1)
        try rig.profiles.save(AIProfile(provider: "other", format: "openai", baseURL: fake.url + "/v1", model: "another-model",
                                        apiKey: FakeLLM.goodKey))
        XCTAssertFalse(rig.brain.wire(for: rig.profiles.get()!) === w1)
    }

    // MARK: 出错时

    func testWrongKeyIsExplained() async throws {
        for format in formats {
            let fake = try await FakeLLM.fresh()
            let rig = try Rig(fake, format, apiKey: "sk-wrong-key-000000")
            let errors = try await rig.ask("你好").texts("error")
            XCTAssertEqual(errors.count, 1)
            XCTAssertTrue(errors[0].contains("API Key 无效") && errors[0].contains("401") && !errors[0].contains("sk-wrong"))
            XCTAssertTrue(errors[0].hasSuffix("可以到「设置」的「AI 接口」里检查或更换。"))      // 设置的问题：告诉用户去哪里改
            XCTAssertTrue(rig.executed.isEmpty)
        }
    }

    func testProviderMessageIsShownButNeverTheKey() async throws {
        for format in formats {
            let rig = try Rig(try await FakeLLM.fresh(), format)
            let balance = try await rig.ask("BALANCE").texts("error")
            XCTAssertTrue(balance[0].contains("余额不足") && balance[0].hasSuffix("Insufficient Balance"), balance[0])
            let echo = try await rig.ask("ECHOKEY").texts("error")
            XCTAssertTrue(!echo[0].contains(FakeLLM.goodKey) && echo[0].contains("***") && echo[0].contains("HTTP 400"), echo[0])
        }
    }

    func testFailedTurnLeavesNoHalfHistoryButIsRemembered() async throws {
        for format in formats {
            let fake = try await FakeLLM.fresh()
            let rig = try Rig(fake, format)
            _ = try await rig.ask("茅台怎么样")
            let kept = rig.state!["messages"]!
            _ = try await rig.ask("BALANCE 再来")
            let state = rig.state!
            XCTAssertEqual(state["messages"], kept)                                       // 出错的一轮不留半截历史
            let carry = state["carry"]!.stringValue!
            XCTAssertTrue(carry.contains("上一轮对话没有完成") && carry.contains("用户：BALANCE 再来"), carry)
            let rec = try await rig.ask("PLAIN 重试一下")
            let text = Rig.userText(try await fake.bodies().last!)
            XCTAssertTrue(text.hasPrefix("【应用记录，非用户输入】") && text.contains("用户：BALANCE 再来") && text.contains("PLAIN 重试一下"))
            XCTAssertTrue(rec.of("error").isEmpty)
            XCTAssertEqual(rig.state!["carry"], "")                                        // 带给模型一次就清掉
        }
    }

    func testUnreachableAddressIsExplained() async throws {
        for format in formats {
            let rig = try Rig(try await FakeLLM.fresh(), format, baseURL: "http://127.0.0.1:9")    // 没有服务在听的端口
            let errors = try await rig.ask("你好").texts("error")
            XCTAssertTrue(errors.count == 1 && errors[0].contains("连不上接口地址 http://127.0.0.1:9"), "\(errors)")
        }
    }

    func testRedirectsAreNotFollowed() async throws {
        let fake = try await FakeLLM.fresh()
        for format in formats {
            let base = fake.url + "/moved" + (format == "anthropic" ? "" : "/v1")
            let errors = try await Rig(fake, format, baseURL: base).ask("你好").texts("error")
            XCTAssertTrue(errors.count == 1 && errors[0].contains("跳转") && errors[0].contains("307"), "\(errors)")
        }
        let requests = try await fake.requests()
        XCTAssertEqual(requests.count, 2)
        XCTAssertTrue(requests.allSatisfy { $0["path"]!.stringValue!.hasPrefix("/moved") })   // 没有跟着去 127.0.0.1:9
    }

    func testTruncatedToolCallIsNotExecuted() async throws {
        for format in formats {
            let rig = try Rig(try await FakeLLM.fresh(), format)
            let rec = try await rig.ask("TRUNCATED")
            XCTAssertTrue(rig.executed.isEmpty && rec.of("tool_start").isEmpty, format)
            XCTAssertEqual(rec.of("error").count, 1, format)
            XCTAssertEqual(rig.state!["messages"], .array([]), format)
        }
    }

    func testLengthEmptyAndRefusal() async throws {
        for format in formats {
            let rig = try Rig(try await FakeLLM.fresh(), format)
            var rec = try await rig.ask("LENGTH")
            XCTAssertEqual(rec.texts("message"), ["说到一半"], format)
            XCTAssertTrue(rec.texts("notice")[0].contains("长度上限"))
            XCTAssertTrue(rec.of("error").isEmpty)
            XCTAssertEqual(rig.state!["messages"]!.arrayValue!.count, 2)
            rec = try await rig.ask("EMPTY")
            XCTAssertTrue(rec.texts("error")[0].contains("没有返回任何内容"), format)
            let kept = rig.state!
            rec = try await rig.ask("REFUSE")
            XCTAssertEqual(rec.texts("notice"), ["模型没有回应这个请求。"], format)
            XCTAssertTrue(rec.of("error").isEmpty)
            XCTAssertEqual(rig.state!, kept)                                              // 被拒绝的那句话不带进后面的上下文
        }
    }

    func testRunawayToolLoopIsCutOff() async throws {
        for format in formats {
            let fake = try await FakeLLM.fresh()
            let rig = try Rig(fake, format)
            rig.brain.maxSteps = 3
            let rec = try await rig.ask("LOOP")
            let count = try await fake.requests().count
            XCTAssertEqual(count, 3, format)
            XCTAssertEqual(rig.executed.count, 3, format)
            XCTAssertTrue(rec.texts("error")[0].contains("往返了 3 次"))
            XCTAssertEqual(rig.state!["messages"], .array([]))
            XCTAssertTrue(rig.state!["carry"]!.stringValue!.contains("（调用了工具：查询实时行情：600519）"))
        }
    }

    func testInvalidToolArguments() async throws {
        // OpenAI 格式：参数是坏的 JSON —— 不执行工具，把问题告诉模型让它重来
        var fake = try await FakeLLM.fresh()
        var rig = try Rig(fake, "openai")
        var rec = try await rig.ask("BADARGS")
        XCTAssertTrue(rig.executed.isEmpty && rec.of("tool_end")[0].result!.isError)
        let toolMessage = try await fake.bodies()[1]["messages"]!.arrayValue!.last!
        XCTAssertEqual(toolMessage["role"], "tool")
        XCTAssertTrue(toolMessage["content"]!.stringValue!.contains("不是合法的 JSON"))
        XCTAssertEqual(rec.texts("message"), [FakeLLM.m2])
        XCTAssertTrue(rec.of("error").isEmpty)
        // Anthropic 格式：读流时就发现了，这一轮直接作废
        fake = try await FakeLLM.fresh()
        rig = try Rig(fake, "anthropic")
        rec = try await rig.ask("BADARGS")
        XCTAssertTrue(rec.texts("error")[0].contains("无法解析") && rig.executed.isEmpty)
    }

    // MARK: 停止

    func testStopCutsASlowStreamAtOnce() async throws {
        for format in formats {
            let rig = try Rig(try await FakeLLM.fresh(), format)
            let stop = StopFlag()
            let rec = Recorder()
            _ = try rig.store.addMessage(rig.cid, role: "user", kind: "text", content: ["text": "SLOW 问题"])
            let worker = Task { try await rig.brain.runTurn(["id": .string(rig.cid), "title": "t"], "SLOW 问题", rec, stop) }
            for _ in 0..<500 where rec.of("delta").isEmpty { try await Task.sleep(nanoseconds: 10_000_000) }
            XCTAssertEqual(rec.texts("delta").joined(), "稍等，", format)                       // 已经在等模型往下说
            let started = Date()
            stop.set()
            rig.brain.interrupt(rig.cid)
            try await worker.value
            XCTAssertLessThan(Date().timeIntervalSince(started), 2, format)                    // 立刻停下，不等读超时
            XCTAssertEqual(rec.texts("notice"), ["已停止。"], format)
            XCTAssertTrue(rec.of("error").isEmpty && rec.of("message").isEmpty, format)
            XCTAssertEqual(rig.state!["messages"], .array([]))
            XCTAssertTrue(rig.state!["carry"]!.stringValue!.contains("助手（没说完）：稍等，"))
        }
    }

    // MARK: OpenAI 兼容服务的差异

    func testWorksWhenStreamOptionsIsNotSupported() async throws {
        let fake = try await FakeLLM.fresh()
        try await fake.config(["reject_stream_options": true])
        let rec = try await Rig(fake, "openai").ask("茅台怎么样")
        XCTAssertEqual(rec.texts("message"), [FakeLLM.m1, FakeLLM.m2])
        XCTAssertTrue(rec.of("error").isEmpty)
        XCTAssertTrue(rec.of("usage").allSatisfy { $0.usage == (0, 0) })                    // 这样的服务拿不到用量
        let withOptions = try await fake.bodies().map { $0["stream_options"] != nil }
        XCTAssertEqual(withOptions, [true, false, false])                                    // 只试一次，之后不再带
    }

    func testAcceptsAWholeJSONReplyInsteadOfAStream() async throws {
        let fake = try await FakeLLM.fresh()
        try await fake.config(["plain_json": true])
        let rec = try await Rig(fake, "openai").ask("茅台怎么样")
        XCTAssertEqual(rec.texts("message"), [FakeLLM.m1, FakeLLM.m2])
        XCTAssertEqual(rec.of("tool_start").count, 2)
        XCTAssertTrue(rec.of("usage").count == 2 && rec.of("usage").allSatisfy { $0.usage == (1200, 50) })
    }

    func testRetriesABusyServer() async throws {
        let fake = try await FakeLLM.fresh()
        let rec = try await Rig(fake, "openai").ask("PLAIN FLAKY")
        XCTAssertEqual(rec.texts("message"), [FakeLLM.m2])
        let count = try await fake.requests().count
        XCTAssertEqual(count, 2)
    }

    func testARealBadRequestIsReportedAfterOneTryWithoutStreamOptions() async throws {
        let fake = try await FakeLLM.fresh()
        let rig = try Rig(fake, "openai")
        let errors = try await rig.ask("ECHOKEY").texts("error")
        XCTAssertTrue(errors[0].contains("HTTP 400"))
        let withOptions = try await fake.bodies().map { $0["stream_options"] != nil }
        XCTAssertEqual(withOptions, [true, false])                                           // 不确定是不是这个字段惹的，去掉再试一次
        _ = try await rig.ask("PLAIN 再来")
        let last = try await fake.bodies().last!
        XCTAssertNotNil(last["stream_options"])                                              // 那次失败与它无关，之后照常带
    }

    func testThoughtSignaturesOnToolCallsAreSentBack() async throws {
        let fake = try await FakeLLM.fresh()
        let rec = try await Rig(fake, "openai", provider: "gemini").ask("SIGNED 茅台怎么样")
        XCTAssertTrue(rec.of("error").isEmpty, "\(rec.texts("error"))")                    // 模拟服务缺签名会返回 400
        XCTAssertEqual(rec.texts("message"), [FakeLLM.m1, FakeLLM.m2])
        let calls = try await fake.bodies()[1]["messages"]![2]!["tool_calls"]!.arrayValue!
        XCTAssertEqual(calls[0]["extra_content"], ["google": ["thought_signature": .string(FakeLLM.signature)]])
        XCTAssertNil(calls[1]["extra_content"])
    }

    func testReasoningDetailsAndEncryptedReasoningAreSentBack() async throws {
        var fake = try await FakeLLM.fresh()
        var rec = try await Rig(fake, "openai", provider: "openrouter").ask("DETAILS 茅台怎么样")
        XCTAssertTrue(rec.of("error").isEmpty, "\(rec.texts("error"))")
        XCTAssertEqual(rec.texts("message"), [FakeLLM.m1, FakeLLM.m2])
        var bodies = try await fake.bodies()
        XCTAssertEqual(bodies[1]["messages"]![2]!["reasoning_details"], FakeLLM.detailsMerged)   // 分片合成一条，签名补上
        XCTAssertEqual(bodies[0]["provider"], ["require_parameters": true])                       // 这一家预设的附加参数

        fake = try await FakeLLM.fresh()
        rec = try await Rig(fake, "openai", provider: "doubao").ask("ENCRYPTED 茅台怎么样")
        XCTAssertTrue(rec.of("error").isEmpty, "\(rec.texts("error"))")
        bodies = try await fake.bodies()
        XCTAssertEqual(bodies.last!["messages"]![2]!["encrypted_content"], "enc-part1-part2")
    }

    func testToolCallsWithoutIndexOrID() async throws {
        let fake = try await FakeLLM.fresh()
        let rec = try await Rig(fake, "openai").ask("NOINDEX 茅台怎么样")
        XCTAssertEqual(rec.of("tool_start").map(\.name), ["get_quotes", "get_technical_indicators"])
        XCTAssertEqual(rec.of("tool_start").map(\.args), [["symbols": ["600519"]], ["symbol": "600519"]])
        XCTAssertTrue(rec.of("error").isEmpty)
        XCTAssertEqual(rec.texts("message"), [FakeLLM.m1, FakeLLM.m2])
        let ids = try await fake.bodies()[1]["messages"]![2]!["tool_calls"]!.arrayValue!.map { $0["id"]!.stringValue! }
        XCTAssertTrue(Set(ids).count == 2 && ids.allSatisfy { !$0.isEmpty })               // 服务商没给编号时自己补上，前后一致
    }

    func testErrorInTheMiddleOfAStream() async throws {
        let rig = try Rig(try await FakeLLM.fresh(), "openai")
        let errors = try await rig.ask("ERRCHUNK").texts("error")
        XCTAssertTrue(errors.count == 1 && errors[0].contains("模型服务返回了错误") && errors[0].contains("upstream exploded"))
        XCTAssertEqual(rig.state!["messages"], .array([]))
        XCTAssertTrue(rig.state!["carry"]!.stringValue!.contains("助手（没说完）：说到一"))
    }

    func testPresetQuirksAreApplied() async throws {
        XCTAssertEqual(AIProfiles.preset("openai")!.extra, ["reasoning_effort": "none"])
        var fake = try await FakeLLM.fresh()
        _ = try await Rig(fake, "openai", provider: "openai").ask("PLAIN 你好")
        let last = try await fake.bodies().last!
        XCTAssertEqual(last["reasoning_effort"], "none")
        XCTAssertEqual(last["model"], "test-model")

        fake = try await FakeLLM.fresh()
        let xai = try Rig(fake, "openai", provider: "xai")                                 // 这一家不需要带回思考内容
        _ = try await xai.ask("PLAIN 你好")
        XCTAssertNil(xai.state!["messages"]!.arrayValue!.last!["reasoning_content"])
        let deepseek = try Rig(fake, "openai", provider: "deepseek")
        _ = try await deepseek.ask("PLAIN 你好")
        XCTAssertEqual(deepseek.state!["messages"]!.arrayValue!.last!["reasoning_content"], "不用查数据")
        let body = try await fake.bodies().last!
        XCTAssertNil(body["reasoning_effort"])
        XCTAssertNil(body["provider"])
    }

    func testLocalServiceWithoutAKeySendsNoAuthHeader() async throws {
        let fake = try await FakeLLM.fresh()
        let errors = try await Rig(fake, "openai", apiKey: "").ask("你好").texts("error")
        let first = try await fake.requests()[0]
        XCTAssertNil(first["headers"]?["authorization"])
        XCTAssertTrue(errors[0].contains("401"))                                            // 这个模拟服务要密钥，所以照常报错
    }

    // MARK: 密钥只去它该去的地方

    func testOtherToolsEnvironmentIsNotUsed() async throws {
        setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Gateway-Secret: other-tools-secret\nX-Team: research", 1)
        setenv("ANTHROPIC_AUTH_TOKEN", "other-tools-token", 1)
        setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9", 1)
        defer {
            for name in ["ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"] { unsetenv(name) }
        }
        let fake = try await FakeLLM.fresh()
        let rec = try await Rig(fake, "anthropic").ask("PLAIN 你好")
        let requests = try await fake.requests()
        XCTAssertTrue(rec.of("error").isEmpty && requests.count == 1)                       // 发到了填写的地址，而不是环境变量里的
        let headers = requests[0]["headers"]!
        XCTAssertNil(headers["x-gateway-secret"])
        XCTAssertNil(headers["x-team"])
        XCTAssertEqual(headers["authorization"], .string("Bearer \(FakeLLM.goodKey)"))
        XCTAssertFalse(headers.serialized().contains("other-tools"))
    }

    func testOfficialAnthropicAddressGetsOnlyTheStandardHeader() {
        let official = AnthropicWire(AIProfile(provider: "anthropic", format: "anthropic", baseURL: "https://api.anthropic.com",
                                               model: "claude-opus-5-5", apiKey: FakeLLM.goodKey))
        let relay = AnthropicWire(AIProfile(provider: "other", format: "anthropic", baseURL: "https://relay.example", model: "m",
                                            apiKey: FakeLLM.goodKey))
        XCTAssertFalse(official.headers().contains { $0.0.lowercased() == "x-api-key" })
        XCTAssertTrue(relay.headers().contains { $0.0 == "X-Api-Key" && $0.1 == FakeLLM.goodKey })
        XCTAssertTrue(official.headers().contains { $0.0 == "Authorization" && $0.1 == "Bearer \(FakeLLM.goodKey)" })
    }

    // MARK: 上下文的重建

    func testChangingTheModelRebuildsContextFromTheVisibleTranscript() async throws {
        for format in formats {
            let fake = try await FakeLLM.fresh()
            let rig = try Rig(fake, format)
            _ = try rig.store.addMessage(rig.cid, role: "user", kind: "text", content: ["text": "第一问"])
            _ = try rig.store.addMessage(rig.cid, role: "assistant", kind: "tool",
                                         content: ["name": "get_quotes", "title": "查询实时行情：600519", "status": "ok"])
            _ = try rig.store.addMessage(rig.cid, role: "assistant", kind: "text", content: ["text": "第一答"])
            _ = try rig.store.addMessage(rig.cid, role: "assistant", kind: "error", content: ["text": "某次出错"])
            rig.store.setBrainState(rig.cid, ["fingerprint": "别的模型", "carry": "",
                                              "messages": [["role": "user", "content": "只有旧模型认得的原始历史"]]])
            let rec = try await rig.ask("PLAIN 第二问")
            XCTAssertTrue(rec.of("error").isEmpty, format)
            let body = try await fake.bodies()[0]
            XCTAssertEqual(body["messages"]!.arrayValue!.filter { $0["role"] != "system" }.count, 1)   // 旧的原始历史没有发给新模型
            let text = Rig.userText(body)
            let parts = text.components(separatedBy: "【记录结束】")
            let digest = parts[0], rest = parts.dropFirst().joined(separator: "【记录结束】")
            XCTAssertTrue(digest.contains("用户：第一问") && digest.contains("助手：第一答") && digest.contains("（调用了工具：查询实时行情：600519）"))
            XCTAssertTrue(!digest.contains("第二问") && !digest.contains("某次出错") && rest.contains("PLAIN 第二问"))
            XCTAssertEqual(rig.state!["fingerprint"]?.stringValue, rig.profiles.get()!.fingerprint)
        }
    }

    // MARK: 连接测试、默认不接

    func testConnectionCheck() async throws {
        for format in formats {
            let fake = try await FakeLLM.fresh()
            let base = format == "anthropic" ? fake.url : fake.url + "/v1"
            func profile(_ url: String = base, key: String = FakeLLM.goodKey) -> AIProfile {
                AIProfile(provider: "other", format: format, baseURL: url, model: "test-model", apiKey: key)
            }
            try await WireRules.make(profile()).ping()
            let bodies = try await fake.bodies()
            XCTAssertEqual(bodies.count, 1)
            XCTAssertEqual(bodies[0]["tools"]?.arrayValue?.count, Tools.definitions.count)     // 带上真实的工具定义
            XCTAssertEqual(bodies[0]["messages"]?.arrayValue?.count, 1)
            XCTAssertEqual(bodies[0]["stream"], true)
            for (target, hint, config) in [(profile(key: "sk-wrong-key-000000"), "401", true),
                                           (profile(fake.url + "/nowhere"), "404", true),
                                           (profile("http://127.0.0.1:9"), "连不上", true)] {
                do {
                    try await WireRules.make(target).ping()
                    XCTFail("\(format) \(hint) 应该连不上")
                } catch let error as WireError {
                    XCTAssertTrue(error.message.contains(hint), error.message)
                    XCTAssertEqual(error.config, config, error.message)
                    if hint == "404" { XCTAssertTrue(error.message.contains("「服务」")) }
                }
            }
        }
    }

    func testNothingIsConnectedByDefault() async throws {
        let fake = try await FakeLLM.fresh()
        let dir = TempDir("kanpan-ai-empty")
        let store = try Store(path: ":memory:")
        let data = DataService(transport: ReplayTransport(.object([:])), clock: Date.init)
        let brain = DirectBrain(ctx: ToolContext(store: store, data: data, backtest: data), profiles: AIProfileStore(directory: dir.url))
        let rec = Recorder()
        try await brain.runTurn(["id": "c1", "title": "t"], "你好", rec, StopFlag())
        XCTAssertEqual(rec.names(), ["error"])
        XCTAssertEqual(rec.texts("error"), [DirectBrain.notConnected])
        let requests = try await fake.requests()
        XCTAssertTrue(requests.isEmpty)
    }
}
