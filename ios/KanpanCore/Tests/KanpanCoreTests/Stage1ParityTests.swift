import XCTest
@testable import KanpanCore

/// 阶段 1 的接口：同一份录好的数据源返回、同一个「现在」，Swift 版和 Python 版的返回逐项一致（浮点差不超过 1e-9）。
/// 期望结果是 ios/fixtures.py 用 Python 版的 FastAPI 应用算的（expected/stage1.json）。
final class Stage1ParityTests: XCTestCase {
    let recording = Fixture.load("recorded/stage1")
    let expected = Fixture.load("expected/stage1")

    private func runScenario(_ name: String, file: StaticString = #filePath, line: UInt = #line) async throws {
        let steps = try XCTUnwrap(expected["scenarios"]?[name]?.arrayValue, "素材里没有场景 \(name)")
        let (service, transport, dir) = try replayService(recording)
        defer { withExtendedLifetime(dir) {} }                 // 数据目录（里面有数据库）要活到场景结束
        for step in steps {
            let method = step["method"]!.stringValue!, path = step["path"]!.stringValue!
            let body = step["body"].flatMap { $0.isNull ? nil : $0 }
            let (status, json) = await callAPI(service, method, path, body: body)
            let label = "\(name)：\(method) \(path)"
            XCTAssertEqual(status, step["status"]?.intValue, label, file: file, line: line)
            XCTAssertJSONClose(json, step["response"], label, file: file, line: line)
        }
        XCTAssertEqual(transport.missing, [], "\(name)：Swift 版发出了 Python 版没发过的请求", file: file, line: line)
    }

    func testOverview() async throws { try await runScenario("overview") }
    func testQuotes() async throws { try await runScenario("quotes") }
    func testSearch() async throws { try await runScenario("search") }
    func testHistory600519DayWeekMonth() async throws { try await runScenario("history_600519") }
    func testHistoryOtherMarkets() async throws { try await runScenario("history_others") }
    func testIndicators() async throws { try await runScenario("indicators") }
    func testMinute() async throws { try await runScenario("minute") }
    func testStockNews() async throws { try await runScenario("news_stock") }
    func testMarketNews() async throws { try await runScenario("news_market") }
    func testAnnouncements() async throws { try await runScenario("announcements") }
    func testWatchlist() async throws { try await runScenario("watchlist") }
    func testErrors() async throws { try await runScenario("errors") }
}

/// 指标、周线月线、新闻正文的辅助函数：和 Python 版（expected/indicators.json 等）逐项一致。
final class IndicatorParityTests: XCTestCase {
    func testSnapshotMatchesPython() {
        for case_ in Fixture.load("expected/indicators").arrayValue ?? [] {
            let got = Indicators.snapshot(high: case_["high"]!.doubles, low: case_["low"]!.doubles,
                                          close: case_["close"]!.doubles, volume: case_["volume"]!.doubles)
            XCTAssertJSONClose(.object(got), case_["snapshot"], case_["name"]!.stringValue!, tolerance: 0)
        }
    }

    func testResampleMatchesPandas() throws {
        let case_ = Fixture.load("expected/resample")[0]!
        var h = History(symbol: Symbol("600519", "SH"))
        h.dates = case_["dates"]!.arrayValue!.map { $0.stringValue! }
        h.open = case_["open"]!.doubles
        h.high = case_["high"]!.doubles
        h.low = case_["low"]!.doubles
        h.close = case_["close"]!.doubles
        h.volume = case_["volume"]!.doubles
        h.rawClose = case_["raw_close"]!.doubles
        for result in case_["results"]!.arrayValue! {
            let period = result["period"]!.stringValue!
            let bars = try DataService.resample(h, period: period)
            let got: JSON = ["period": .string(period), "dates": .array(bars.dates.map(JSON.string)),
                             "open": .doubles(bars.open), "high": .doubles(bars.high), "low": .doubles(bars.low),
                             "close": .doubles(bars.close), "volume": .doubles(bars.volume),
                             "raw_close": .doubles(bars.rawClose)]
            XCTAssertJSONClose(got, result, period, tolerance: 0)
        }
    }

    func testNewsHelpersMatchPython() {
        let fixture = Fixture.load("expected/news")
        for case_ in fixture["article_targets"]?.arrayValue ?? [] {
            let url = case_["url"]!.stringValue!
            XCTAssertEqual(NewsSource.articleTarget(url), case_["target"]?.stringValue, url)
        }
        for case_ in fixture["clean"]?.arrayValue ?? [] {
            XCTAssertEqual(NewsSource.clean(case_["input"]), case_["output"]!.stringValue!, "\(case_["input"]!)")
        }
    }
}
