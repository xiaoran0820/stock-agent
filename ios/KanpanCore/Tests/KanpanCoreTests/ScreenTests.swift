import XCTest
@testable import KanpanCore

/// 选股、策略信号的零碎规矩（接口的整体结果由 ScreenParityTests 和 Python 版逐项对照）。
final class ScreenTests: XCTestCase {
    /// 整数参数的写法和 pydantic 2 一样（2026-12-03 用 .venv 里的 pydantic 2.14 逐个试过）
    func testIntegerStringsFollowPydantic() {
        let good: [(String, Int)] = [
            ("5", 5), (" 7 ", 7), ("+5", 5), ("-5", -5), ("+0", 0), ("-0", 0), ("00", 0), ("007", 7),
            ("5.0", 5), ("5.00", 5), ("-5.0", -5), ("1_000", 1000), ("+1_0", 10), ("0_0", 0), ("1_000.0", 1000),
            ("\u{2008}5", 5), ("5\u{2003}", 5), ("\t5\n", 5), ("9223372036854775807", Int.max),
        ]
        for (text, value) in good { XCTAssertEqual(Params.pydanticInt(text), value, text) }
        let bad = ["", " ", "abc", "5.", "5..0", "5.1", "5.0_0", ".0", "5e0", "1.0e0", "0x10", "٥", "1__000", "_1000",
                   "1000_", "-_1", "+ 5", "+-5", "--5", "5 0",
                   "9223372036854775808"]               // pydantic 能读（Python 的整数没有上限）；这里按"参数不正确"报
        for text in bad { XCTAssertNil(Params.pydanticInt(text), text) }
    }

    /// 休市时距离今天下一段开盘的秒数（和 Python 版 markets.seconds_to_next_session 一样，不识别节假日）
    func testSecondsToNextSession() {
        func at(_ iso: String) -> Date { ISO8601DateFormatter().date(from: iso)! }
        XCTAssertEqual(MarketHours.secondsToNextSession("CN", now: at("2026-12-01T08:00:00+08:00")), 5400)
        XCTAssertNil(MarketHours.secondsToNextSession("CN", now: at("2026-12-01T10:00:00+08:00")))     // 正在交易
        XCTAssertEqual(MarketHours.secondsToNextSession("CN", now: at("2026-12-01T11:45:00+08:00")), 4500)
        XCTAssertEqual(MarketHours.secondsToNextSession("CN", now: at("2026-12-01T12:59:30+08:00")), 30)
        XCTAssertNil(MarketHours.secondsToNextSession("CN", now: at("2026-12-01T15:30:00+08:00")))     // 今天不再开盘
        XCTAssertNil(MarketHours.secondsToNextSession("CN", now: at("2026-12-05T08:00:00+08:00")))     // 周六
        XCTAssertEqual(MarketHours.secondsToNextSession("HK", now: at("2026-12-01T12:30:00+08:00")), 1800)
        XCTAssertEqual(MarketHours.secondsToNextSession("US", now: at("2026-12-01T14:00:00Z")), 1800)  // 美东 9:00
    }

    /// 股票池的缓存时间：交易时段 1 分钟（港股 3 分钟）；休市时到下一段开盘，夹在 1 分钟到半小时之间
    func testBoardCacheLifetime() {
        func ttl(_ market: String, _ iso: String) -> Double {
            let moment = ISO8601DateFormatter().date(from: iso)!
            return DataService(transport: ReplayTransport(.object([:])), clock: { moment }).rankTTL(market)
        }
        XCTAssertEqual(ttl("CN", "2026-12-01T10:00:00+08:00"), 60)
        XCTAssertEqual(ttl("HK", "2026-12-01T10:00:00+08:00"), 180)
        XCTAssertEqual(ttl("CN", "2026-12-01T12:00:00+08:00"), 1800)
        XCTAssertEqual(ttl("CN", "2026-12-01T12:59:30+08:00"), 60)
        XCTAssertEqual(ttl("CN", "2026-12-01T09:20:00+08:00"), 600)
        XCTAssertEqual(ttl("CN", "2026-12-01T20:00:00+08:00"), 1800)
    }

    /// 内置选股策略：Swift 版按参数拼出来的条件、排序和规则文字，和 Python 版导出的（默认参数下的）一样
    func testPresetPlansMatchExportedRules() throws {
        let presets = try XCTUnwrap(Screen.meta["presets"]?.arrayValue)
        XCTAssertEqual(presets.count, 8)
        for p in presets {
            let id = p["id"]!.stringValue!
            var defaults: [String: Double] = [:]
            for param in p["params"]?.arrayValue ?? [] { defaults[param["name"]!.stringValue!] = param["default"]?.doubleValue }
            for (market, expected) in p["plans"]?.objectValue?.pairs ?? [] {
                let plan = Screen.build(id, defaults, market)
                let got: JSON = ["conditions": .array(plan.conditions.map(\.json)), "sort": plan.sort.json,
                                 "rules": .array((plan.conditions.map { $0.text(market) } + [plan.sort.text()]).map(JSON.string))]
                XCTAssertJSONClose(got, expected, "\(id) / \(market)", tolerance: 0)
            }
        }
    }

    /// 自定义条件的表达式写错时回 400 并说清楚（和回测一样）。Python 版 d58e547 漏成 500「服务内部出错」，R6（70e02d5）以后也回 400，
    /// 对照素材 closed/signals_errors 里有一条
    func testCustomSignalWithBadExpressionIsABadRequest() async throws {
        let (service, _, dir) = try replayService(Fixture.load("recorded/stage1"))
        defer { withExtendedLifetime(dir) {} }
        let params = #"{"buy_when": "close >", "sell_when": "close < 1"}"#
            .addingPercentEncoding(withAllowedCharacters: .alphanumerics)!
        let (status, json) = await callAPI(service, "GET", "/api/signals?symbol=600519&strategy=custom&params=\(params)")
        XCTAssertEqual(status, 400)
        XCTAssertEqual(json?["error"]?.stringValue?.contains("语法错误"), true, "\(String(describing: json))")
    }
}
