import XCTest
@testable import KanpanCore

/// 市场规则：代码解析、涨跌停、交易规则、交易时段，和 Python 版（素材 expected/markets.json）逐项一致。
final class MarketsTests: XCTestCase {
    let fixture = Fixture.load("expected/markets")

    func testParseSymbolLikePython() {
        for case_ in fixture["parse"]?.arrayValue ?? [] {
            let text = case_["text"]!.stringValue!
            do {
                let s = try Symbol.parse(text)
                XCTAssertNil(case_["error"], "「\(text)」Python 版认不出，Swift 版却解析成了 \(s)")
                XCTAssertEqual(s.canonical, case_["canonical"]?.stringValue, text)
                XCTAssertEqual(s.market, case_["market"]?.stringValue, text)
                XCTAssertEqual(s.kind, case_["kind"]?.stringValue, text)
                XCTAssertEqual(s.tencent, case_["tencent"]?.stringValue, text)
            } catch let error as SymbolError {
                XCTAssertEqual(error.message, case_["error"]?.stringValue, "「\(text)」")
            } catch {
                XCTFail("\(error)")
            }
        }
        for case_ in fixture["from_tencent"]?.arrayValue ?? [] {
            let code = case_["code"]!.stringValue!
            do {
                let s = try Symbol.fromTencent(code)
                XCTAssertEqual(s.canonical, case_["canonical"]?.stringValue, code)
            } catch let error as SymbolError {
                XCTAssertEqual(error.message, case_["error"]?.stringValue, code)
            } catch {
                XCTFail("\(error)")
            }
        }
    }

    func testPriceLimitsAndRounding() throws {
        for case_ in fixture["price_limit"]?.arrayValue ?? [] {
            let sym = try Symbol.parse(case_["symbol"]!.stringValue!)
            XCTAssertEqual(PriceLimits.pct(sym, case_["date"]!.stringValue!), case_["pct"]?.doubleValue,
                           "\(sym) \(case_["date"]!)")
        }
        for case_ in fixture["round_price"]?.arrayValue ?? [] {
            XCTAssertEqual(PriceLimits.roundPrice(case_["x"]!.doubleValue!, case_["digits"]!.intValue!),
                           case_["output"]!.doubleValue!, "\(case_["x"]!)")
        }
    }

    func testDefaultRules() throws {
        for case_ in fixture["rules"]?.arrayValue ?? [] {
            let sym = try Symbol.parse(case_["symbol"]!.stringValue!)
            let rules = TradingRules.defaults(sym, lotSize: case_["lot_size_arg"]?.intValue)
            XCTAssertJSONClose(rules.json, case_["rules"], "\(sym)")
            XCTAssertEqual(rules.describe(), case_["describe"]?.stringValue, "\(sym)")
        }
    }

    /// ETF 以行情里今天的涨跌幅为准（涨停价 ÷ 昨收 − 1）；没取到行情时按代码（588 / 589 开头 20%）
    func testETFLimitsFollowTodaysQuote() throws {
        let cases = fixture["price_limit_etf"]?.arrayValue ?? []
        XCTAssertGreaterThan(cases.count, 10)
        for case_ in cases {
            let sym = try Symbol.parse(case_["symbol"]!.stringValue!)
            let today = case_["etf_today_pct"]?.doubleValue
            XCTAssertEqual(PriceLimits.pct(sym, case_["date"]!.stringValue!, etfTodayPct: today), case_["pct"]?.doubleValue,
                           "\(sym) \(case_["date"]!) \(String(describing: today))")
        }
    }

    /// 今天的日 K 定下来没有、数据还在不在变、选股结果要不要提示"还会变"（含午休，R8）
    func testDayBarTimingLikePython() {
        let formatter = ISO8601DateFormatter()
        let cases = fixture["day_bars"]?.arrayValue ?? []
        XCTAssertGreaterThan(cases.count, 50)
        for case_ in cases {
            let now = formatter.date(from: case_["now"]!.stringValue!)!
            let market = case_["market"]!.stringValue!
            let label = "\(market) @ \(case_["now"]!)"
            XCTAssertEqual(MarketHours.isDayBarFinal(market, now: now), case_["final"]?.boolValue, label)
            XCTAssertEqual(MarketHours.dayBarPending(market, now: now), case_["pending"]?.boolValue, label)
            XCTAssertEqual(MarketHours.pricesMoving(market, now: now), case_["moving"]?.boolValue, label)
        }
    }

    func testMarketStatusAcrossTimeZonesAndDaylightSaving() {
        let formatter = ISO8601DateFormatter()
        for case_ in fixture["market_status"]?.arrayValue ?? [] {
            let now = formatter.date(from: case_["now"]!.stringValue!)!
            let market = case_["market"]!.stringValue!
            XCTAssertJSONClose(MarketHours.status(market, now: now), case_["status"], "\(market) @ \(case_["now"]!)")
        }
    }

    func testDayArithmeticAndISOWeeks() {
        XCTAssertEqual(Day(iso: "2026-12-01")!.weekday, 1)                    // 星期二
        XCTAssertEqual(Day(iso: "2020-12-31")!.isoWeek.week, 53)
        XCTAssertEqual(Day(iso: "2021-01-03")!.isoWeek.year, 2020)
        XCTAssertEqual(Day(iso: "2021-01-04")!.isoWeek.week, 1)
        XCTAssertEqual((Day(iso: "2024-03-01")! - 1).iso, "2024-02-29")
        XCTAssertEqual((Day(iso: "1999-12-31")! + 1).iso, "2000-01-01")
        XCTAssertNil(Day(iso: "2024-13-01"))
    }
}
