import XCTest
@testable import KanpanCore

/// 选股和策略信号（iPhone 版第一阶段，对照 Python 提交 d58e547）：同一份数据源返回、同一个「现在」，
/// Swift 版和 Python 版的接口返回逐项一致（浮点差不超过 1e-9），没录到的请求也一样。
///
/// 期望结果是 ios/fixtures.py 用 Python 版的 FastAPI 应用算的（expected/screen.json）。排行榜是合成的
/// （recorded/screen.json，按固定种子生成：整池的真实素材太大），K 线和个股行情是阶段 1 录到的真实返回。
/// 分五组，各有各的「现在」和故障：收盘后、盘中、开盘前、两组数据源出错。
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

    /// 和 ios/fixtures.py 的 normalize_run 一样：取数时间、耗时随真实时间变，换成固定的占位
    static func normalize(_ value: JSON) -> JSON {
        switch value {
        case let .object(object):
            return .object(JSONObject(object.pairs.map { key, v in
                if key == "fetched_at", v.stringValue != nil { return (key, "<time>") }
                if key == "elapsed_ms" { return (key, 0) }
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
        for step in steps {
            let method = step["method"]!.stringValue!, path = step["path"]!.stringValue!
            let body = step["body"].flatMap { $0.isNull ? nil : $0 }
            let (status, json) = await callAPI(service, method, path, body: body)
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
    func testPreopenScreen() async throws { try await run("preopen", "screen") }
    func testPreopenSignals() async throws { try await run("preopen", "signals") }
    // 数据源出错
    func testFaultyPools() async throws { try await run("faults_a", "pools") }
    func testFaultyPoolsAndQuotes() async throws { try await run("faults_b", "pools") }
    func testWatchlistSignalsWithoutQuotes() async throws { try await run("faults_b", "signals") }

    /// 素材里的每个场景都有上面的测试跑到（Python 那边加了场景，这里要跟着加）
    func testEveryScenarioIsCovered() {
        let covered: Set<String> = [
            "closed/meta", "closed/index_pools", "closed/all_a", "closed/segments", "closed/hk", "closed/watchlist",
            "closed/body_errors", "closed/request_errors", "closed/signals", "closed/signals_errors",
            "closed/signals_watchlist", "open/screen", "open/watchlist", "open/signals", "preopen/screen", "preopen/signals",
            "faults_a/pools", "faults_b/pools", "faults_b/signals",
        ]
        var found: Set<String> = []
        for (set, info) in expected["sets"]?.objectValue?.pairs ?? [] {
            for (scenario, _) in info["scenarios"]?.objectValue?.pairs ?? [] { found.insert("\(set)/\(scenario)") }
        }
        XCTAssertEqual(found, covered)
    }
}
