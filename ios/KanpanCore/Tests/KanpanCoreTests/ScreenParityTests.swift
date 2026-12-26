import XCTest
@testable import KanpanCore

/// 选股和策略信号（iPhone 版第一阶段搬，第二阶段补齐到 Python 提交 b7a3b98）：同一份数据源返回、同一个「现在」，
/// Swift 版和 Python 版的接口返回逐项一致（浮点差不超过 1e-9），没录到的请求也一样。
///
/// 期望结果是 ios/fixtures.py 用 Python 版的 FastAPI 应用算的（expected/screen.json）。排行榜是合成的
/// （recorded/screen.json，按固定种子生成：整池的真实素材太大），K 线和个股行情是阶段 1 录到的真实返回。
/// 分几组，各有各的「现在」和故障：收盘后、盘中、开盘前、午休、两组数据源出错；还有两组合成的行情
/// （rules：科创板的成交量、ETF 的涨跌幅；track：直接跟踪几条手工记录，除权核对的日 K 从录到的那页切）。
/// 收盘后那组另外直接调助手的选股、策略信号工具；选股记录的去重键单独对一遍。
final class ScreenParityTests: XCTestCase {
    let stage1 = Fixture.load("recorded/stage1")
    let synthetic = Fixture.load("recorded/screen")
    let expected = Fixture.load("expected/screen")

    /// 这一组的数据源：阶段 1 的返回 + 这一组用到的合成返回 + 这一组的故障（后面的盖掉前面的）
    private func recording(_ set: String) throws -> JSON {
        let info = try XCTUnwrap(synthetic["sets"]?[set], "素材里没有 \(set) 这一组")
        var pool: [String: JSON] = [:]
        for item in synthetic["responses"]?.arrayValue ?? [] {
            if let key = item["key"]?.stringValue { pool[key] = item }
        }
        var responses = stage1["responses"]?.arrayValue ?? []
        for key in info["keys"]?.arrayValue ?? [] {
            responses.append(try XCTUnwrap(pool[key.stringValue ?? ""], "合成的返回里没有 \(key)"))
        }
        responses += info["overrides"]?.arrayValue ?? []
        return ["now": info["now"] ?? .null, "responses": .array(responses)]
    }

    static let runTypes: Set<String> = ["screen", "screen_track", "backtest", "compare", "optimize"]

    /// 和 ios/fixtures.py 的 normalize_run 一样：取数时间、耗时随真实时间变；存下的记录（选股结果、跟踪、回测、对比、寻优、
    /// 记录列表的一项）的编号是随机的、存的时间是当时的，助手工具返回的 run_id 也是：都换成固定的占位
    static func normalize(_ value: JSON) -> JSON {
        switch value {
        case let .object(object):
            let record = runTypes.contains(object["type"]?.stringValue ?? "")
                || (object["created_at"] != nil && object["universe"] != nil)
            return .object(JSONObject(object.pairs.map { key, v in
                if key == "fetched_at", v.stringValue != nil { return (key, "<time>") }
                if key == "elapsed_ms" { return (key, 0) }
                if key == "run_id" || (record && key == "id"), v.stringValue != nil { return (key, "<id>") }
                if record, key == "created_at" {
                    switch v {
                    case .int, .double: return (key, 0)
                    default: break
                    }
                }
                if key == "provenance", v.objectValue != nil { return (key, normalizeProvenance(normalize(v))) }
                return (key, normalize(v))
            }))
        case let .array(items):
            return .array(items.map(normalize))
        default:
            return value
        }
    }

    private func run(_ set: String, _ scenario: String, file: StaticString = #filePath, line: UInt = #line) async throws {
        let info = try XCTUnwrap(expected["sets"]?[set], "素材里没有 \(set) 这一组")
        let steps = try XCTUnwrap(info["scenarios"]?[scenario]?.arrayValue, "素材里没有场景 \(set)/\(scenario)")
        let (service, transport, dir) = try replayService(try recording(set))
        defer { withExtendedLifetime(dir) {} }                 // 数据目录（里面有数据库）要活到场景结束
        var lastID = ""                                         // 和 ios/fixtures.py 一样：{last_id} 换成上一个带 id 的返回里的编号
        for step in steps {
            let method = step["method"]!.stringValue!, path = step["path"]!.stringValue!
            let body = step["body"].flatMap { $0.isNull ? nil : $0 }
            let (status, json) = await callAPI(service, method, path.replacingOccurrences(of: "{last_id}", with: lastID),
                                               body: body)
            if let id = json?["id"]?.stringValue { lastID = id }
            let label = "\(set)/\(scenario)：\(method) \(path) \(body.map { String(describing: $0) } ?? "")"
            XCTAssertEqual(status, step["status"]?.intValue, label, file: file, line: line)
            XCTAssertJSONClose(json.map(Self.normalize), step["response"], label, file: file, line: line)
        }
        let missing = (info["missing_requests"]?[scenario]?.arrayValue ?? []).compactMap(\.stringValue)
        XCTAssertEqual(Set(transport.missing).sorted(), missing, "\(set)/\(scenario)：没录到的请求和 Python 版不一样",
                       file: file, line: line)
    }

    // 收盘后（阶段 1 录制的时刻）
    func testMeta() async throws { try await run("closed", "meta") }
    func testIndexPools() async throws { try await run("closed", "index_pools") }
    func testAllAShares() async throws { try await run("closed", "all_a") }
    func testSegments() async throws { try await run("closed", "segments") }
    func testHongKong() async throws { try await run("closed", "hk") }
    func testWatchlistPool() async throws { try await run("closed", "watchlist") }
    func testBodyValidation() async throws { try await run("closed", "body_errors") }
    func testRequestErrors() async throws { try await run("closed", "request_errors") }
    func testSignals() async throws { try await run("closed", "signals") }
    func testSignalErrors() async throws { try await run("closed", "signals_errors") }
    func testWatchlistSignals() async throws { try await run("closed", "signals_watchlist") }
    // 盘中、开盘前
    func testOpenScreen() async throws { try await run("open", "screen") }
    func testOpenWatchlistTech() async throws { try await run("open", "watchlist") }
    func testOpenSignals() async throws { try await run("open", "signals") }
    /// 回测和信号一个规矩：今天这根日 K 没定下来就不算（单次、按收盘价成交、对比、寻优）
    func testOpenBacktests() async throws { try await run("open", "backtest") }
    func testPreopenScreen() async throws { try await run("preopen", "screen") }
    func testPreopenSignals() async throws { try await run("preopen", "signals") }
    // 选股记录：存、列表、单条、跟踪（同一天，不可比）、删除
    func testScreenRuns() async throws { try await run("closed", "runs") }
    // 午休（R8）：今天的数还没定下来，要提示"还会变"
    func testLunchScreen() async throws { try await run("lunch", "screen") }
    func testLunchWatchlist() async throws { try await run("lunch", "watchlist") }
    // 合成的行情：科创板的成交量本来就是股；ETF 的涨跌幅看行情里的涨停价，没取到行情时按代码
    func testStarMarketVolume() async throws { try await run("rules", "star") }
    func testETFPriceLimits() async throws { try await run("rules", "etf") }
    // 数据源出错
    func testFaultyPools() async throws { try await run("faults_a", "pools") }
    func testFaultyPoolsAndQuotes() async throws { try await run("faults_b", "pools") }
    func testWatchlistSignalsWithoutQuotes() async throws { try await run("faults_b", "signals") }

    /// 这一组的数据源，直接给数据服务用（不走接口）
    private func dataService(_ set: String) throws -> (DataService, ReplayTransport) {
        let recording = try recording(set)
        let now = ISO8601DateFormatter().date(from: recording["now"]!.stringValue!)!
        let transport = ReplayTransport(recording)
        let data = DataService(transport: transport, clock: { now })
        data.disableWaiting()
        return (data, transport)
    }

    /// 事后跟踪：几条手工记录（几个月以前记的），有除权的按复权算、核对不了的、取不到复权数据的、和记录时同一天的
    func testTrackRecords() async throws {
        let info = try XCTUnwrap(expected["sets"]?["track"])
        let cases = try XCTUnwrap(info["cases"]?.arrayValue)
        XCTAssertEqual(cases.count, 4)
        let (data, transport) = try dataService("track")
        for c in cases {
            data.reset()                                        // Python 那边每条记录之前也清掉缓存
            let record = try XCTUnwrap(c["record"]?.objectValue)
            let result = try await Screen.track(record, data: data)
            XCTAssertJSONClose(Self.normalize(.object(result)), c["result"], "track \(record["id"] ?? .null)")
        }
        let missing = (info["missing_requests"]?["cases"]?.arrayValue ?? []).compactMap(\.stringValue)
        XCTAssertEqual(Set(transport.missing).sorted(), missing)
    }

    /// 助手的选股、策略信号工具：同一个对话（前面存的选股记录后面看得到），每次调用前清掉缓存
    func testAssistantTools() async throws {
        let info = try XCTUnwrap(expected["sets"]?["closed"])
        let calls = try XCTUnwrap(info["tools"]?.arrayValue)
        XCTAssertGreaterThan(calls.count, 15)
        let (data, transport) = try dataService("closed")
        let ctx = ToolContext(store: try Store(path: ":memory:"), data: data, backtest: data)
        for c in calls {
            data.reset()
            let name = c["name"]!.stringValue!
            let label = "\(name) \(c["args"] ?? .null)"
            let result = await Tools.execute(name, c["args"].flatMap { $0.isNull ? nil : $0 }, ctx)
            XCTAssertEqual(result.isError, c["is_error"]?.boolValue, "\(label) \(result.data)")
            XCTAssertJSONClose(Self.normalize(.object(result.data)), c["data"], label)
            XCTAssertJSONClose(Self.normalize(result.card ?? .null), c["card"], label)
            XCTAssertEqual(Py.len(result.text()), c["text_length"]?.intValue, label)
        }
        let missing = (info["missing_requests"]?["tools"]?.arrayValue ?? []).compactMap(\.stringValue)
        XCTAssertEqual(Set(transport.missing).sorted(), missing)
    }

    /// 选股记录的去重键：数据日期 + 请求的 JSON（键排好序）的 SHA-1，要和 Python 版逐字一致
    func testRecordKeys() throws {
        let cases = try XCTUnwrap(expected["record_keys"]?.arrayValue)
        XCTAssertEqual(cases.count, 3)
        for c in cases {
            XCTAssertEqual(Screen.recordKey(try XCTUnwrap(c["result"]?.objectValue)), c["key"]?.stringValue)
        }
    }

    /// 素材里的每个场景都有上面的测试跑到（Python 那边加了场景，这里要跟着加）
    func testEveryScenarioIsCovered() {
        let covered: Set<String> = [
            "closed/meta", "closed/index_pools", "closed/all_a", "closed/segments", "closed/hk", "closed/watchlist",
            "closed/body_errors", "closed/request_errors", "closed/signals", "closed/signals_errors",
            "closed/signals_watchlist", "open/screen", "open/watchlist", "open/signals", "open/backtest",
            "preopen/screen", "preopen/signals",
            "faults_a/pools", "faults_b/pools", "faults_b/signals", "closed/runs", "lunch/screen", "lunch/watchlist",
            "rules/star", "rules/etf",
        ]
        var found: Set<String> = []
        for (set, info) in expected["sets"]?.objectValue?.pairs ?? [] {
            for (scenario, _) in info["scenarios"]?.objectValue?.pairs ?? [] { found.insert("\(set)/\(scenario)") }
        }
        XCTAssertEqual(found, covered)
    }
}
