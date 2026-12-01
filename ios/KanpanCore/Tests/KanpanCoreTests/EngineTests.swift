import XCTest
@testable import KanpanCore

/// 和 tests/conftest.py 的 make_frame 一样造一段行情：日期是 2024-01-02 起的工作日，没给的开高低按收盘价补。
func makeHistory(_ closes: [Double], opens: [Double]? = nil, highs: [Double]? = nil, lows: [Double]? = nil,
                 factor: [Double]? = nil, upOpen: [Bool]? = nil, dnOpen: [Bool]? = nil) -> History {
    let n = closes.count
    let o = opens ?? closes
    let f = factor ?? [Double](repeating: 1, count: n)
    var h = History(symbol: Symbol("600000", "SH"))
    var day = Day(iso: "2024-01-02")!
    for _ in 0..<n {
        while day.weekday >= 5 { day = day + 1 }
        h.dates.append(day.iso)
        day = day + 1
    }
    h.open = o
    h.close = closes
    h.high = highs ?? zip(o, closes).map { max($0, $1) }
    h.low = lows ?? zip(o, closes).map { min($0, $1) }
    h.volume = [Double](repeating: 1e6, count: n)
    h.factor = f
    h.rawOpen = zip(h.open, f).map { $0 / $1 }
    h.rawHigh = zip(h.high, f).map { $0 / $1 }
    h.rawLow = zip(h.low, f).map { $0 / $1 }
    h.rawClose = zip(h.close, f).map { $0 / $1 }
    let none = [Bool](repeating: false, count: n)
    h.upOpen = upOpen ?? none
    h.dnOpen = dnOpen ?? none
    h.upClose = none
    h.dnClose = none
    return h
}

/// 撮合引擎：每个场景都能手算核对（照搬 tests/test_engine.py）。
final class EngineTests: XCTestCase {
    static let free = TradingRules(market: "US", currency: "USD", lotSize: 1, tPlus1: false, commissionRate: 0,
                                   minCommission: 0, commissionPerShare: 0, stampDutyBuy: 0, stampDutySell: 0,
                                   otherFeeRate: 0, periodsPerYear: 252, hasPriceLimit: false)
    static let cn = TradingRules.defaults(Symbol("600519", "SH"))

    func run(_ h: History, _ target: [Double], rules: TradingRules = EngineTests.free, capital: Double = 1000,
             i0: Int = 0, slippage: Double = 0, execution: String = "next_open", stopLoss: Double? = nil,
             takeProfit: Double? = nil, trailingStop: Double? = nil) throws -> EngineResult {
        var cfg = EngineConfig(rules: rules)
        cfg.initialCapital = capital
        cfg.slippage = slippage
        cfg.execution = execution
        cfg.stopLoss = stopLoss
        cfg.takeProfit = takeProfit
        cfg.trailingStop = trailingStop
        return try Engine.run(h, target: target, config: cfg, i0: i0, i1: h.count - 1)
    }

    func assertClose(_ a: [Double], _ b: [Double], file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(a.count, b.count, file: file, line: line)
        for (x, y) in zip(a, b) { XCTAssertEqual(x, y, accuracy: 1e-7 * max(1, abs(y)), file: file, line: line) }
    }

    func testBuyAndHoldFillsAtNextOpen() throws {
        let df = makeHistory([10, 11, 12, 11, 13], opens: [10, 10.5, 11.5, 12, 11.5])
        let res = try run(df, [1, 1, 1, 1, 1], i0: 1)
        // 第 1 根开盘 10.5 买入 95 股，剩余现金 2.5
        XCTAssertEqual(JSON.array(res.fills.map(JSON.object)),
                       [["date": "2024-01-03", "side": "buy", "price": 10.5, "raw_price": 10.5, "shares": 95,
                         "amount": 997.5, "fee": 0.0, "reason": "信号"]])
        assertClose(res.equity, [1047.5, 1142.5, 1047.5, 1237.5])
        assertClose(res.benchmark, [11, 12, 11, 13].map { 1000 * $0 / 10.5 })
        XCTAssertEqual(res.trades[0]["open"], true)
        XCTAssertEqual(res.trades[0]["exit_reason"], "持仓中")
    }

    func testSignalExecutesOnFollowingBarOpen() throws {
        let df = makeHistory([10, 11, 12, 13, 14], opens: [10, 10, 11, 12, 13])
        let res = try run(df, [0, 1, 1, 0, 0])
        XCTAssertEqual(res.fills.map { "\($0["date"]!.stringValue!) \($0["side"]!.stringValue!) \($0["price"]!.doubleValue!)" },
                       ["2024-01-04 buy 11.0", "2024-01-08 sell 13.0"])
        assertClose(res.equity, [1000, 1000, 1090, 1180, 1180])
        let t = res.trades[0]
        XCTAssertEqual([t["pnl"], t["return_pct"], t["bars"], t["open"]], [180.0, 18.18, 2, false])
    }

    func testCloseExecutionMode() throws {
        let df = makeHistory([10, 11, 12, 13, 14], opens: [10, 10, 11, 12, 13])
        let res = try run(df, [0, 1, 1, 0, 0], execution: "close")
        XCTAssertEqual(res.fills.map { "\($0["date"]!.stringValue!) \($0["side"]!.stringValue!) \($0["price"]!.doubleValue!)" },
                       ["2024-01-03 buy 11.0", "2024-01-05 sell 13.0"])
        assertClose(res.equity, [1000, 1000, 1090, 1180, 1180])
    }

    func testAShareFeesLotsAndStampDuty() throws {
        let res = try run(makeHistory([10, 10, 10, 10]), [1, 1, 0, 0], rules: Self.cn, capital: 100_000)
        let buy = res.fills[0], sell = res.fills[1]
        // 1 万股要 100,026 元（含费）买不起，降到 9900 股：佣金 24.75 + 过户费 0.99
        XCTAssertEqual([buy["shares"], buy["fee"]], [9900, 25.74])
        // 卖出：佣金 24.75 + 印花税 49.5 + 过户费 0.99
        XCTAssertEqual([sell["shares"], sell["fee"]], [9900, 75.24])
        XCTAssertEqual(res.fees, 100.98)
        XCTAssertEqual(res.equity[res.equity.count - 1], 99_899.02, accuracy: 1e-6)
        XCTAssertEqual(res.trades[0]["pnl"], -100.98)
    }

    func testMinimumCommissionApplies() throws {
        let res = try run(makeHistory([10, 10, 10]), [1, 1, 1], rules: Self.cn, capital: 10_000)
        XCTAssertEqual([res.fills[0]["shares"], res.fills[0]["fee"]], [900, 5.09])     // 佣金不足 5 元按 5 元
    }

    func testSlippageMovesFillPricesAgainstYou() throws {
        let res = try run(makeHistory([10, 10, 10, 10]), [1, 1, 0, 0], slippage: 0.01)
        XCTAssertEqual(res.fills.map { $0["price"]! }, [10.1, 9.9])
    }

    func testLimitUpBlocksBuyUntilTradable() throws {
        let df = makeHistory([10, 11, 11.5, 12], upOpen: [false, true, false, false])
        let res = try run(df, [1, 1, 1, 1], rules: Self.cn, capital: 100_000)
        XCTAssertEqual(res.blockedBuys, 1)
        XCTAssertEqual(res.fills[0]["date"], "2024-01-04")                       // 顺延一天
    }

    func testLimitDownBlocksSellUntilTradable() throws {
        let df = makeHistory([10, 10, 9, 8.1, 8], dnOpen: [false, false, false, true, false])
        let res = try run(df, [1, 1, 0, 0, 0], rules: Self.cn, capital: 100_000)
        XCTAssertEqual(res.blockedSells, 1)
        XCTAssertEqual(res.fills.map { "\($0["side"]!.stringValue!) \($0["date"]!.stringValue!)" },
                       ["buy 2024-01-03", "sell 2024-01-08"])
    }

    func testUnaffordableLotIsReported() throws {
        let res = try run(makeHistory([1500, 1500, 1500]), [1, 1, 1], rules: Self.cn, capital: 100_000)   // 一手 15 万
        XCTAssertTrue(res.fills.isEmpty)
        XCTAssertGreaterThanOrEqual(res.unaffordable, 1)
        assertClose(res.equity, [100_000, 100_000, 100_000])
    }

    func testStopLossRespectsTPlus1() throws {
        // 第 1 根开盘 10 买入，当天最低 8；A 股当天不能卖，次日开盘 9 低开直接按开盘价止损
        let df = makeHistory([9.8, 9.0, 8.6, 8.8], opens: [10, 10, 9.0, 8.7], lows: [9.8, 8.0, 8.5, 8.6])
        let res = try run(df, [1, 1, 1, 1], rules: Self.cn, capital: 100_000, stopLoss: 0.05)
        let sell = res.fills[1]
        XCTAssertEqual([sell["date"], sell["price"], sell["reason"]], ["2024-01-04", 9.0, "止损"])
    }

    func testStopLossSameDayOnTPlus0Market() throws {
        let df = makeHistory([9.8, 9.0, 8.6, 8.8], opens: [10, 10, 9.0, 8.7], lows: [9.8, 8.0, 8.5, 8.6])
        let res = try run(df, [1, 1, 1, 1], stopLoss: 0.05)
        let sell = res.fills[1]
        XCTAssertEqual([sell["date"], sell["price"], sell["reason"]], ["2024-01-03", 9.5, "止损"])   // 开盘在止损价上方，按止损价成交
    }

    func testNoReentryAfterStopUntilSignalResets() throws {
        let closes = [10, 9, 9.5, 10, 10.5, 11, 11.5]
        let df = makeHistory(closes, opens: [10, 10, 9, 9.5, 10, 10.5, 11], lows: [10, 8.9, 9, 9.5, 10, 10.5, 11])
        let stayLong = try run(df, [Double](repeating: 1, count: 7), stopLoss: 0.05)
        XCTAssertEqual(stayLong.fills.map { $0["side"]! }, ["buy", "sell"])            // 信号一直为多：止损后不再进场
        let reset = try run(df, [1, 1, 0, 1, 1, 1, 1], stopLoss: 0.05)
        XCTAssertEqual(reset.fills.map { $0["side"]! }, ["buy", "sell", "buy"])        // 信号归零后重新给出，才再次进场
        XCTAssertEqual(reset.fills[2]["date"], "2024-01-08")
    }

    func testTakeProfitAndGapUp() throws {
        let df = makeHistory([10, 11.2, 11.3], opens: [10, 10, 11.4], highs: [10, 11.5, 11.5])
        let res = try run(df, [1, 1, 1], takeProfit: 0.10)
        XCTAssertEqual([res.fills[1]["price"], res.fills[1]["reason"]], [11.0, "止盈"])
        let gap = makeHistory([10, 10.5, 11.6], opens: [10, 10, 11.4], highs: [10, 10.6, 11.7])
        let res2 = try run(gap, [1, 1, 1], takeProfit: 0.10)
        XCTAssertEqual(res2.fills[1]["price"], 11.4)                                    // 高开越过止盈价，按开盘价
    }

    func testTrailingStopUsesPeakUpToPreviousBar() throws {
        let df = makeHistory([10.4, 11.8, 10.6, 10.5], opens: [10, 10, 10.6, 11.5], highs: [10.5, 10.5, 12, 11.6],
                             lows: [10, 10, 10.5, 10.5])
        let res = try run(df, [1, 1, 1, 1], trailingStop: 0.10)
        // 第 2 根的高点 12 要到第 3 根才生效：止损线 12 × 0.9 = 10.8
        XCTAssertEqual([res.fills[1]["date"], res.fills[1]["price"], res.fills[1]["reason"]], ["2024-01-05", 10.8, "移动止损"])
    }

    func testLotRoundingUsesRealSharePrice() throws {
        // 复权因子 0.5：复权价 5 元对应当时真实股价 10 元，一手 100 股要 1000 元
        let df = makeHistory([5, 5, 6], factor: [0.5, 0.5, 0.5])
        let res = try run(df, [1, 1, 1], rules: Self.cn, capital: 1_050)
        let buy = res.fills[0]
        XCTAssertEqual([buy["shares"], buy["raw_price"], buy["amount"]], [100, 10.0, 1000.0])
        XCTAssertEqual(res.equity[2], 1_050 - 1000 - buy["fee"]!.doubleValue! + 200 * 6, accuracy: 1e-6)   // 200 个复权单位 × 6
    }

    func testPartialTargetsRebalanceInSteps() throws {
        let res = try run(makeHistory([Double](repeating: 10, count: 6)), [0.5, 0.5, 1.0, 1.0, 0.0, 0.0])
        XCTAssertEqual(res.fills.map { "\($0["side"]!.stringValue!) \($0["shares"]!.doubleValue!)" },
                       ["buy 50.0", "buy 50.0", "sell 100.0"])
        assertClose(res.position, [0, 0.5, 0.5, 1.0, 1.0, 0.0])
        XCTAssertEqual(res.trades.count, 1)
        XCTAssertEqual(res.trades[0]["pnl"], 0.0)
    }

    func testMetricsOnKnownCurve() {
        let dates = ["2024-01-02", "2024-01-03", "2024-01-04"]
        let stats = Metrics.curveStats(dates, [110.0, 99.0, 121.0], 100.0, 252)
        XCTAssertEqual(stats["total_return_pct"], 21.0)
        XCTAssertEqual(stats["max_drawdown_pct"], -10.0)
        XCTAssertEqual([stats["max_drawdown_peak"], stats["max_drawdown_trough"], stats["max_drawdown_recovered"]],
                       ["2024-01-02", "2024-01-03", "2024-01-04"])
        XCTAssertEqual(stats["annual_return_pct"], .null)                                // 样本太短不做年化
        XCTAssertEqual(stats["sharpe"], .null)
        assertClose(Metrics.drawdownSeries([110.0, 99.0, 121.0], 100.0), [0, -0.1, 0])
    }

    func testTradeStats() {
        let trades: [JSONObject] = [["pnl": 100, "return_pct": 10.0, "bars": 5, "open": false],
                                    ["pnl": -50, "return_pct": -5.0, "bars": 3, "open": false],
                                    ["pnl": -20, "return_pct": -2.0, "bars": 2, "open": false],
                                    ["pnl": 30, "return_pct": 3.0, "bars": 4, "open": true]]
        let s = Metrics.tradeStats(trades)
        XCTAssertEqual([s["trades"], s["closed_trades"], s["open_position"]], [4, 3, true])
        XCTAssertEqual(s["win_rate_pct"], 33.3)
        XCTAssertEqual([s["avg_win_pct"], s["avg_loss_pct"], s["payoff_ratio"]], [10.0, -3.5, 2.86])
        XCTAssertEqual(s["profit_factor"], 1.43)
        XCTAssertEqual(s["max_consecutive_losses"], 2)
    }

    func testYearlyReturnsSplitByCalendarYear() {
        let out = Metrics.yearlyReturns(["2023-12-28", "2023-12-29", "2024-01-02", "2024-01-03"],
                                        [100, 110, 121, 133.1], [100, 100, 90, 99.0], 100.0)
        XCTAssertEqual(JSON.array(out), [["year": "2023", "strategy_pct": 10.0, "benchmark_pct": 0.0],
                                         ["year": "2024", "strategy_pct": 21.0, "benchmark_pct": -1.0]])
    }
}
