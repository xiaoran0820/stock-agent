import XCTest
@testable import KanpanCore

/// 测试用的回测数据：一段固定的行情（ios/fixtures.py 造的，和 tests/conftest.py 的 random_frame 一样），
/// 代码一律当 600000.SH、名称「测试股份」、一手 100 股；和 Python 那边打桩的方式一样。
final class OfflineData: BacktestData {
    let hist: History
    let clock: () -> Date

    convenience init(_ fixture: JSON, now: Date) {
        self.init(frame: fixture["frame"]!, events: fixture["events"]!, now: now)
    }

    /// bars：只用前几根。frame 里没写最高、最低价时（ios/fixtures.py 的 frame_json(derived=True)），
    /// 和 tests/conftest.py 的 make_frame 一样取开盘收盘的较大、较小者，复权因子全是 1，没有涨跌停。
    convenience init(frame f: JSON, events: JSON, now: Date, bars: Int? = nil) {
        let count = bars ?? f["dates"]!.arrayValue!.count
        func column(_ k: String) -> [Double]? { f[k].map { Array($0.doubles.prefix(count)) } }
        func flags(_ k: String) -> [Bool] {
            f[k].map { Array($0.arrayValue!.prefix(count).map { $0.boolValue! }) } ?? [Bool](repeating: false, count: count)
        }
        var h = History(symbol: Symbol("600000", "SH"))
        h.dates = Array(f["dates"]!.arrayValue!.prefix(count).map { $0.stringValue! })
        h.open = column("open")!
        h.close = column("close")!
        h.high = column("high") ?? zip(h.open, h.close).map { max($0, $1) }
        h.low = column("low") ?? zip(h.open, h.close).map { min($0, $1) }
        h.volume = column("volume")!
        h.factor = column("factor") ?? [Double](repeating: 1, count: count)
        h.rawOpen = zip(h.open, h.factor).map { $0 / $1 }
        h.rawHigh = zip(h.high, h.factor).map { $0 / $1 }
        h.rawLow = zip(h.low, h.factor).map { $0 / $1 }
        h.rawClose = zip(h.close, h.factor).map { $0 / $1 }
        h.upOpen = flags("up_open")
        h.dnOpen = flags("dn_open")
        h.upClose = flags("up_close")
        h.dnClose = flags("dn_close")
        h.quality = "total_return"
        h.events = events.arrayValue!.map { $0.objectValue! }
        self.init(hist: h, now: now)
    }

    init(hist: History, now: Date) {
        self.hist = hist
        clock = { now }
    }

    func resolve(_ text: String) async throws -> Symbol { Symbol("600000", "SH") }
    func history(_ sym: Symbol, start: Day?, end: Day?, warmupDays: Int) async throws -> History { hist }
    func quote(_ sym: Symbol) async throws -> JSONObject { ["name": "测试股份", "lot_size": 100] }
}

/// 回测结果的 provenance 里随机器和日子变的（是哪个程序算的、这本账从哪天起记）换成固定的占位，
/// 和 ios/fixtures.py 的 normalize_provenance 一样。
func normalizeProvenance(_ value: JSON) -> JSON {
    guard var prov = value.objectValue else { return value }
    let since = prov["tries"]?["since"]?.stringValue
    if prov.has("program") { prov["program"] = "<program>" }
    if let since, var tries = prov["tries"]?.objectValue {
        tries["since"] = "<since>"
        prov["tries"] = .object(tries)
    }
    prov["lines"] = .array((prov["lines"]?.arrayValue ?? []).map { line in
        (line.stringValue ?? "").hasPrefix("程序：") ? "程序：<program>" : line
    })
    prov["notes"] = .array((prov["notes"]?.arrayValue ?? []).map { note in
        guard let since, let text = note.stringValue else { return note }
        return .string(text.replacingOccurrences(of: since, with: "<since>"))
    })
    return .object(prov)
}

/// 把结果记录的编号、创建时间换成固定的占位（和 ios/fixtures.py 的 normalize_ids 一样）。
func normalizeIDs(_ value: JSON) -> JSON {
    switch value {
    case let .object(o):
        var out = JSONObject()
        for (k, v) in o.pairs {
            if k == "id", case .string = v {
                out[k] = "<id>"
            } else if k == "created_at" {
                out[k] = 0
            } else if k == "provenance", v.objectValue != nil {
                out[k] = normalizeProvenance(normalizeIDs(v))
            } else {
                out[k] = normalizeIDs(v)
            }
        }
        return .object(out)
    case let .array(a):
        return .array(a.map(normalizeIDs))
    default:
        return value
    }
}

/// 阶段 2：回测。合成行情上的每种策略和各种设置、参数校验、表达式、对比、寻优，以及用录好的茅台行情走接口，
/// 和 Python 版（expected/backtest.json、expected/stage2.json）逐项一致。
final class Stage2ParityTests: XCTestCase {
    let fixture = Fixture.load("expected/backtest")
    let now = ISO8601DateFormatter().date(from: Fixture.load("recorded/stage1")["now"]!.stringValue!)!

    func spec(_ given: JSON) throws -> BacktestSpec {
        var spec = BacktestSpec(symbol: "600000")
        for (k, v) in given.objectValue!.pairs { try spec.set(k, v) }
        return spec
    }

    func testOfflineBacktestsMatchPython() async throws {
        let data = OfflineData(fixture, now: now)
        for case_ in fixture["backtests"]!.arrayValue! {
            let label = case_["spec"]!.description
            do {
                let result = try await Runner.runBacktest(try spec(case_["spec"]!), data: data)
                XCTAssertNil(case_["error"], "\(label)：Python 版报错了，Swift 版没报")
                XCTAssertJSONClose(.object(result), case_["result"], label)
            } catch let error as BacktestError {
                XCTAssertEqual(error.message, case_["error"]?.stringValue, label)
            }
        }
    }

    func testOfflineCompareAndOptimizeMatchPython() async throws {
        let data = OfflineData(fixture, now: now)
        let start = fixture["frame"]!["dates"]![100]!
        let compare = try await Runner.compare(["600000"], [["strategy": "buy_hold"], ["strategy": "ma_cross", "params": ["fast": 5, "slow": 20]],
                                                            ["strategy": "rsi", "label": "RSI 反弹"], ["strategy": "bogus"],
                                                            ["strategy": "macd", "foo": 1]],
                                               ["start": start], data: data)
        XCTAssertJSONClose(.object(compare), fixture["compare"], "compare")
        let noBH = try await Runner.compare(["600000"], [["strategy": "ma_cross"], ["strategy": "macd"]], ["start": start], data: data)
        XCTAssertJSONClose(.object(noBH), fixture["compare_no_buy_hold"], "compare 没有买入持有")
        let opt = try await Runner.optimize(symbol: "600000", strategy: "ma_cross", grid: ["fast": [3, 5, 10, 30], "slow": [20, 30]],
                                            fixedParams: nil, objective: "sharpe", trainRatio: 0.7, topN: 5,
                                            common: ["start": start], data: data)
        XCTAssertJSONClose(.object(opt), fixture["optimize"], "optimize")
        let optRSI = try await Runner.optimize(symbol: "600000", strategy: "rsi",
                                               grid: ["buy_below": [20, 25, 30], "sell_above": [70, 80]],
                                               fixedParams: ["period": 10], objective: "return", trainRatio: 0.5, topN: 4,
                                               common: ["start": start, "stop_loss_pct": 5], data: data)
        XCTAssertJSONClose(.object(optRSI), fixture["optimize_rsi"], "optimize rsi")
    }

    func testParamsNormalizationMatchesPython() throws {
        for case_ in fixture["params"]!.arrayValue! {
            let name = case_["name"]!.stringValue!
            let label = "\(name) \(case_["params"]!)"
            do {
                let given = case_["params"]!.isNull ? (name == "custom" ? Fixture.customRule : JSONObject()) : case_["params"]!.objectValue!
                let out = try Strategies.normalize(name, given)
                XCTAssertNil(case_["error"], "\(label)：Python 版报错了")
                XCTAssertJSONClose(.object(out), case_["output"], label)
                XCTAssertEqual(try Strategies.warmupBars(name, out), case_["warmup"]?.intValue, label)
                XCTAssertEqual(Strategies.describe(name, out), case_["describe"]?.stringValue, label)
            } catch let error as StrategyError {
                XCTAssertEqual(error.message, case_["error"]?.stringValue, label)
            }
        }
    }

    func testExpressionsMatchPython() throws {
        let frame = Frame(OfflineData(fixture, now: now).hist)
        for case_ in fixture["expressions"]!.arrayValue! {
            let text = case_["text"]!.stringValue!
            do {
                let bits = String(try Expr.evaluate(text, frame).map { $0 ? "1" : "0" })
                XCTAssertNil(case_["error"], "「\(text)」：Python 版报错 \(case_["error"]!)，Swift 版没报")
                XCTAssertEqual(bits, case_["bits"]?.stringValue, text)
            } catch let error as ExprError {
                XCTAssertEqual(error.message, case_["error"]?.stringValue, text)
            }
        }
        for case_ in fixture["windows"]!.arrayValue! {
            XCTAssertEqual(try Expr.maxWindow(case_["text"]!.stringValue!), case_["max_window"]?.intValue)
        }
    }

    func testAPIScenariosMatchPython() async throws {
        let expected = Fixture.load("expected/stage2")
        for (name, stepsJSON) in expected["scenarios"]!.objectValue!.pairs {
            let (service, transport, dir) = try replayService(Fixture.load("recorded/stage1"))
            defer { withExtendedLifetime(dir) {} }
            var lastID = ""
            for step in stepsJSON.arrayValue! {
                let method = step["method"]!.stringValue!, path = step["path"]!.stringValue!
                let body = step["body"].flatMap { $0.isNull ? nil : $0 }
                let (status, json) = await callAPI(service, method, path.replacingOccurrences(of: "{last_id}", with: lastID),
                                                   body: body)
                if let id = json?["id"]?.stringValue { lastID = id }
                let label = "\(name)：\(method) \(path) \(body?.description.prefix(80) ?? "")"
                XCTAssertEqual(status, step["status"]?.intValue, label)
                XCTAssertJSONClose(json.map(normalizeIDs), step["response"], label)
            }
            XCTAssertEqual(transport.missing, [], name)
        }
    }
}

extension Fixture {
    static let customRule: JSONObject = ["buy_when": "cross_above(ma(close, 5), ma(close, 20)) and volume > 0.5 * ma(volume, 20)",
                                         "sell_when": "close < ma(close, 20) or rsi(14) > 80"]
}
