import Foundation

/// 回测参数或数据有问题（提示直接给用户看，接口回 400）。
public struct BacktestError: Error, CustomStringConvertible {
    public let message: String
    public init(_ message: String) { self.message = message }
    public var description: String { message }
}

/// 回测要用的数据（真实情况是 DataService；测试里换成固定的一段行情）。
public protocol BacktestData: AnyObject {
    var clock: () -> Date { get }
    func resolve(_ text: String) async throws -> Symbol
    func history(_ sym: Symbol, start: Day?, end: Day?, warmupDays: Int) async throws -> History
    func quote(_ sym: Symbol) async throws -> JSONObject
}

extension DataService: BacktestData {}

extension BacktestData {
    /// 去掉今天还没定下来的那根日 K，返回 (行情, 是否去掉了)。对应 Python 版 data/service.py 的 complete_bars。
    ///
    /// 腾讯的日线在交易时段（以及午间休市、开盘前的集合竞价）会带上当天这根，拿它算信号，盘中会来回跳；
    /// 收盘以后也要再过一段才定下来（港股的收市竞价、A 股的盘后固定价格交易、数据源更新，见 MarketHours.dayBarFinal）。
    /// 不识别节假日：节假日没有当天这根，自然也不会去掉什么。
    /// 信号、选股的技术条件、回测都用它，所以放在回测数据的协议上（只要一个时钟）。
    public func completeBars(_ h: History, market: String) -> (History, Bool) {
        let now = clock()
        let today = Day.today(now, Markets.timeZone(market))
        if let last = h.dates.last, let day = Day(iso: last), !(day < today), !MarketHours.isDayBarFinal(market, now: now) {
            return (h.subset(Array(0..<(h.count - 1))), true)
        }
        return (h, false)
    }
}

/// 一次回测的参数。数值类字段保留请求里的原样（Python 版在用到时才转换、报错），所以是 JSON。
public struct BacktestSpec {
    public var symbol: String
    public var strategy = "ma_cross"
    public var params: JSON = .object([:])
    public var start: JSON = .null
    public var end: JSON = .null
    public var initialCapital: JSON = .null          // 不填则按「约 10 手」自动取整
    public var execution: JSON = "next_open"
    public var stopLossPct: JSON = .null
    public var takeProfitPct: JSON = .null
    public var trailingStopPct: JSON = .null
    public var slippagePct: JSON = 0.05
    public var commissionRatePct: JSON = .null       // 覆盖默认佣金比例（百分数，0.025 表示万 2.5）
    public var lotSize: JSON = .null
    public var riskFreePct: JSON = 2.0
    public var label: JSON = .null

    public init(symbol: String) { self.symbol = symbol }

    static let fieldNames = ["symbol", "strategy", "params", "start", "end", "initial_capital", "execution",
                             "stop_loss_pct", "take_profit_pct", "trailing_stop_pct", "slippage_pct",
                             "commission_rate_pct", "lot_size", "risk_free_pct", "label"]

    /// 按字段名赋值；不认识的字段报和 Python 的 dataclass 一样的错（对比时会记进 errors）。
    mutating func set(_ key: String, _ value: JSON) throws {
        switch key {
        case "symbol": symbol = Py.str(value)
        case "strategy": strategy = Py.str(value)
        case "params": params = value
        case "start": start = value
        case "end": end = value
        case "initial_capital": initialCapital = value
        case "execution": execution = value
        case "stop_loss_pct": stopLossPct = value
        case "take_profit_pct": takeProfitPct = value
        case "trailing_stop_pct": trailingStopPct = value
        case "slippage_pct": slippagePct = value
        case "commission_rate_pct": commissionRatePct = value
        case "lot_size": lotSize = value
        case "risk_free_pct": riskFreePct = value
        case "label": label = value
        default: throw BacktestError("BacktestSpec.__init__() got an unexpected keyword argument '\(key)'")
        }
    }
}

/// 回测入口：单次回测、多策略 / 多标的对比、参数寻优（含样本外检验）。对应 Python 版 backtest/runner.py。
public enum Runner {
    public static let maxVariants = 12
    public static let maxGrid = 240
    static let keyMetrics = ["total_return_pct", "annual_return_pct", "max_drawdown_pct", "sharpe", "annual_volatility_pct",
                             "trades", "orders", "win_rate_pct", "exposure_pct", "excess_return_pct"]

    struct Prepared {
        let sym: Symbol
        let name: String
        let hist: History
        let frame: Frame
        let i0: Int
        let i1: Int
        let cfg: EngineConfig
        let capitalAuto: Bool
        let notes: [String]
    }

    /// Python 的 date.fromisoformat(str(v)[:10])：YYYY-MM-DD 或 YYYYMMDD，日期本身要合法；空着返回 nil。
    static func asDate(_ v: JSON) throws -> Day? {
        if v.isNull { return nil }
        if case let .string(s) = v, s.isEmpty { return nil }
        var text = Py.prefix(Py.str(v), 10)
        if text.range(of: "^\\d{8}$", options: .regularExpression) != nil {
            text = "\(text.prefix(4))-\(text.dropFirst(4).prefix(2))-\(text.suffix(2))"
        }
        if text.range(of: "^\\d{4}-\\d{2}-\\d{2}$", options: .regularExpression) != nil, let d = Day(iso: text),
           d.iso == text {
            return d
        }
        throw BacktestError("日期格式应为 YYYY-MM-DD，收到 \(Py.repr(v))")
    }

    static func pctArg(_ v: JSON, _ name: String, _ lo: Double, _ hi: Double) throws -> Double? {
        if case .null = v { return nil }
        if case let .string(s) = v, s.isEmpty { return nil }
        guard let x = Py.float(v) else { throw BacktestError("\(name) 应为数字") }
        if x == 0 { return nil }
        if !(lo <= x && x <= hi) { throw BacktestError("\(name) 应在 \(Py.general(lo))% ~ \(Py.general(hi))% 之间") }
        return x / 100.0
    }

    static func niceCapital(_ x: Double) -> Double {
        if x <= 0 { return 100_000.0 }
        let e = Int(log10(x).rounded(.down)) - 1
        let k = e >= 0 ? Double(Int(pow(10.0, Double(e)).rounded())) : pow(10.0, Double(e))
        return (x / k).rounded(.up) * k
    }

    static func prepare(_ spec: BacktestSpec, warmup: Int, data: BacktestData) async throws -> Prepared {
        let sym: Symbol
        do {
            sym = try await data.resolve(spec.symbol)
        } catch let error as SymbolError {
            throw BacktestError(error.message)
        } catch let error as DataError {
            throw BacktestError(error.message)
        }
        let today = Day.today(data.clock(), Markets.timeZone(sym.market))
        let end = try asDate(spec.end) ?? today
        let start = try asDate(spec.start) ?? (end - 365 * 3)
        if start >= end { throw BacktestError("开始日期必须早于结束日期") }
        let execution = Py.str(spec.execution)
        if execution != "next_open" && execution != "close" {
            throw BacktestError("execution 只能是 next_open（次日开盘成交）或 close（当日收盘成交）")
        }
        var hist: History
        do {
            hist = try await data.history(sym, start: start, end: end, warmupDays: warmup)
        } catch let error as DataError {
            throw BacktestError(error.message)
        }
        // 只用定下来的日 K，和策略信号、选股的技术条件一个规矩（completeBars）：今天这根还没定下来
        // （交易时段、午休，或者刚收盘、收盘价和成交量还在更新）就不算，回测截至上一个交易日收盘。
        // 以前盘中跑回测会把这一根算进去：终点按现价算，收盘前再跑数就变了；和信号页同一时刻说的状态对不上；
        // 按收盘价成交时，还可能多出一笔到收盘就不成立的成交。
        let (kept, dropped) = data.completeBars(hist, market: sym.market)
        var lastFinal: String?
        if dropped, let last = kept.dates.last {         // 除权除息也截到这一天，和 history 按 end 截的结果一样
            lastFinal = last
            hist = kept
            hist.events = hist.events.filter { Py.str($0["date"] ?? .null) <= last }
        }
        guard let i0 = hist.dates.firstIndex(where: { $0 >= start.iso }) else {
            throw BacktestError("\(sym.canonical) 在 \(start.iso) 之后没有行情数据")
        }
        let i1 = hist.count - 1
        if i1 - i0 + 1 < 20 { throw BacktestError("回测区间内只有 \(i1 - i0 + 1) 个交易日，至少需要 20 个") }

        var name = sym.canonical
        var lot: Int? = spec.lotSize.intValue
        if let q = try? await data.quote(sym) {
            if let n = q["name"], !Py.falsy(n) { name = Py.str(n) }
            if lot == nil || lot == 0, let l = q["lot_size"]?.intValue, l != 0 { lot = l }
        }
        if sym.kind == "index" { lot = (spec.lotSize.intValue).flatMap { $0 != 0 ? $0 : nil } ?? 1 }
        var rules = TradingRules.defaults(sym, lotSize: (lot ?? 0) != 0 ? lot : nil)
        if !spec.commissionRatePct.isNull {
            guard let pct = Py.float(spec.commissionRatePct) else { throw BacktestError("佣金比例应在 0% ~ 1% 之间（0.025 表示万分之 2.5）") }
            let rate = pct / 100.0
            if !(0 <= rate && rate <= 0.01) { throw BacktestError("佣金比例应在 0% ~ 1% 之间（0.025 表示万分之 2.5）") }
            rules = rules.with(commissionRate: rate)
        }
        if sym.kind == "index" { rules = rules.with(hasPriceLimit: false) }

        var notes: [String] = []
        if let last = lastFinal {
            notes.append("今天的日 K 还没定下来（交易时段，或者刚收盘、收盘价和成交量还在更新），不算；"
                         + "回测截至 \(last) 收盘，今天这根定下来以后再跑才会算进去。")
        }
        let capitalAuto = spec.initialCapital.isNull
        let capital: Double
        if capitalAuto {
            let oneLot = Py.max(Array(hist.rawClose[i0...i1])) * Double(rules.lotSize)
            capital = max(100_000.0, niceCapital(oneLot * 10))
        } else {
            guard let c = Py.float(spec.initialCapital) else { throw BacktestError("初始资金应为数字") }
            if !(1_000 <= c && c <= 1e11) { throw BacktestError("初始资金应在 1 千 到 1000 亿之间") }
            capital = c
        }
        let slipValue = Py.falsy(spec.slippagePct) ? 0.0 : Py.float(spec.slippagePct)
        guard let slipPct = slipValue else { throw BacktestError("滑点应在 0% ~ 5% 之间") }
        let slip = slipPct / 100.0
        if !(0 <= slip && slip <= 0.05) { throw BacktestError("滑点应在 0% ~ 5% 之间") }
        var cfg = EngineConfig(rules: rules)
        cfg.initialCapital = capital
        cfg.execution = execution
        cfg.slippage = slip
        cfg.stopLoss = try pctArg(spec.stopLossPct, "止损比例", 0.1, 90)
        cfg.takeProfit = try pctArg(spec.takeProfitPct, "止盈比例", 0.1, 1000)
        cfg.trailingStop = try pctArg(spec.trailingStopPct, "移动止损比例", 0.1, 90)
        let first = Day(iso: hist.dates[i0])!
        if first - start > 10 { notes.append("该标的最早的行情从 \(first.iso) 开始，回测区间已相应缩短") }
        if hist.quality == "vendor" {
            notes.append("复权因子推导不稳定，本次使用数据源的前复权价，早期收益可能有偏差")
        } else if hist.quality == "raw" && sym.kind != "index" {
            notes.append("未取到复权数据，使用未复权价格；区间内若有分红/拆股，结果会失真")
        }
        if sym.kind == "index" { notes.append("指数不能直接交易，结果仅作为走势参考") }
        return Prepared(sym: sym, name: name, hist: hist, frame: Frame(hist), i0: i0, i1: i1, cfg: cfg,
                        capitalAuto: capitalAuto, notes: notes)
    }

    static func simulate(_ prep: Prepared, _ strategy: String, _ params: JSONObject, i0: Int? = nil, i1: Int? = nil,
                         riskFree: Double = 0.02) throws -> (EngineResult, JSONObject) {
        let a = i0 ?? prep.i0, b = i1 ?? prep.i1
        let target = try Strategies.computeTarget(strategy, params, prep.frame, i0: a)
        let res = try Engine.run(prep.hist, target: target, config: prep.cfg, i0: a, i1: b)
        var m = Metrics.compute(res.dates, res.equity, res.benchmark, res.position, res.trades, prep.cfg.initialCapital,
                                prep.cfg.rules.periodsPerYear, riskFree: riskFree)
        m["orders"] = .int(res.fills.count)      // 成交笔数（网格这类一直有仓位的策略，「交易」只算 1 笔）
        return (res, m)
    }

    static func settings(_ prep: Prepared, _ spec: BacktestSpec) -> JSONObject {
        let cfg = prep.cfg
        func pct(_ v: Double?) -> JSON { v.map { $0 != 0 ? JSON.double(Py.round($0 * 100, 2)) : .null } ?? .null }
        return [
            "initial_capital": .double(cfg.initialCapital), "capital_auto": .bool(prep.capitalAuto),
            "currency": .string(Markets.currency[prep.sym.market] ?? ""), "execution": .string(cfg.execution),
            "execution_text": .string(cfg.execution == "next_open" ? "信号次日开盘价成交" : "信号当日收盘价成交"),
            "slippage_pct": .double(Py.round(cfg.slippage * 100, 4)), "stop_loss_pct": pct(cfg.stopLoss),
            "take_profit_pct": pct(cfg.takeProfit), "trailing_stop_pct": pct(cfg.trailingStop),
            "risk_free_pct": spec.riskFreePct, "rules": .string(cfg.rules.describe()),
        ]
    }

    static func runNotes(_ prep: Prepared, _ res: EngineResult, _ m: JSONObject) -> [String] {
        var notes = prep.notes
        let cur = Markets.currency[prep.sym.market] ?? ""
        if res.fills.isEmpty && res.unaffordable > 0 {
            notes.append("初始资金 \(Py.thousands(prep.cfg.initialCapital)) \(cur) 不够买入一手（\(prep.cfg.rules.lotSize) 股），"
                         + "整个区间没有成交，请调高初始资金")
        } else if res.fills.isEmpty {
            notes.append("回测区间内策略没有发出过买入信号")
        }
        if res.blockedBuys > 0 { notes.append("有 \(res.blockedBuys) 次因涨停无法买入，已顺延") }
        if res.blockedSells > 0 { notes.append("有 \(res.blockedSells) 次因跌停无法卖出，已顺延") }
        if let closed = m["closed_trades"]?.intValue, closed > 0, closed < 5 {
            notes.append("只完成了 \(closed) 笔交易，样本太少，胜率等统计不具代表性")
        }
        if prep.capitalAuto && prep.cfg.initialCapital > 100_000 {
            notes.append("未指定初始资金，按约 10 手的规模取 \(Py.thousands(prep.cfg.initialCapital)) \(cur)")
        }
        return notes
    }

    /// 把一次撮合的结果整理成网页和工具共用的形状（含逐日净值，供画图）。
    /// events：区间内的除权除息（不给就是取到的全部，强化学习只给测试期的）。
    static func package(_ prep: Prepared, _ spec: BacktestSpec, _ res: EngineResult, _ m: JSONObject,
                        _ strategy: JSONObject, _ label: JSON, events: [JSONObject]? = nil) -> JSONObject {
        let dd = Metrics.drawdownSeries(res.equity, prep.cfg.initialCapital)
        func rounded(_ a: [Double], _ d: Int) -> JSON { .array(a.map { .double(NP.round($0, d)) }) }
        return [
            "type": "backtest", "symbol": .string(prep.sym.canonical), "name": .string(prep.name),
            "market": .string(prep.sym.market), "market_name": .string(Markets.names[prep.sym.market] ?? ""),
            "kind": .string(prep.sym.kind), "label": label, "strategy": .object(strategy),
            "period": ["start": .string(res.dates[0]), "end": .string(res.dates[res.dates.count - 1]), "bars": .int(res.dates.count)],
            "settings": .object(settings(prep, spec)), "metrics": .object(m),
            "yearly": .array(Metrics.yearlyReturns(res.dates, res.equity, res.benchmark, prep.cfg.initialCapital)),
            "trades": .array(res.trades.map(JSON.object)), "fills": .array(res.fills.map(JSON.object)),
            "fees": .double(res.fees), "events": .array((events ?? prep.hist.events).map(JSON.object)),
            "notes": .array(runNotes(prep, res, m).map(JSON.string)),
            "series": [
                "dates": .array(res.dates.map(JSON.string)), "equity": rounded(res.equity, 2),
                "benchmark": rounded(res.benchmark, 2), "drawdown_pct": rounded(dd.map { $0 * 100 }, 2),
                "position_pct": rounded(res.position.map { $0 * 100 }, 1), "close": rounded(res.close, 4),
            ],
        ]
    }

    /// 算过的一组（Records.trial）：自定义条件的表达式算策略本身，别的参数是可调的数。
    static func trial(_ prep: Prepared, _ spec: BacktestSpec, _ strategy: String, _ params: JSONObject, sharpe: Double?,
                      part: String? = nil, ratio: Double? = nil) -> JSONObject {
        let spec0 = Strategies.spec(strategy)
        var texts = JSONObject()
        for p in spec0?["params"]?.arrayValue ?? [] where p["type"]?.stringValue == "expr" {
            if let name = p["name"]?.stringValue { texts[name] = params[name] ?? .null }
        }
        return Records.trial(symbol: prep.sym.canonical, name: prep.name, strategy: strategy,
                             title: spec0?["title"]?.stringValue ?? strategy, texts: texts, params: params,
                             settings: Records.settingsKey(spec), sharpe: sharpe, part: part, ratio: ratio)
    }

    /// 单次回测，返回完整结果（含逐日净值，供画图）。provenance 里的 trials、targets 由 Records.attach 记账时换掉。
    public static func runBacktest(_ spec: BacktestSpec, data: BacktestData) async throws -> JSONObject {
        do {
            guard case let .object(given) = spec.params else { throw BacktestError("params 应为对象") }
            let params = try Strategies.normalize(spec.strategy, given)
            let warmup: Int
            do {
                warmup = try Strategies.warmupBars(spec.strategy, params)
            } catch let error as ExprError {
                // Python 版这里会漏成 500（见 docs/ios-swift-plan.md 的「进度」），iPhone 版直接说清楚
                throw BacktestError(error.message)
            }
            let prep = try await prepare(spec, warmup: warmup, data: data)
            let riskFree = (Py.float(spec.riskFreePct) ?? 2.0) / 100.0
            let (res, m) = try simulate(prep, spec.strategy, params, riskFree: riskFree)
            let spec0 = Strategies.spec(spec.strategy)!
            let description = Strategies.describe(spec.strategy, params)
            let strategy: JSONObject = ["name": .string(spec.strategy), "title": spec0["title"] ?? "",
                                        "params": .object(params), "description": .string(description)]
            let label: JSON = Py.falsy(spec.label) ? .string(description) : spec.label
            var out = package(prep, spec, res, m, strategy, label)
            let t = trial(prep, spec, spec.strategy, params, sharpe: m["sharpe"]?.doubleValue)
            out["provenance"] = ["data": [Records.fingerprint(prep)], "trials": [.object(t)],
                                 "targets": [.object(Records.target(t, label: "", equity: res.equity, initial: prep.cfg.initialCapital,
                                                                    ppy: prep.cfg.rules.periodsPerYear, riskFree: riskFree))]]
            return out
        } catch let error as StrategyError {
            throw BacktestError(error.message)
        }
    }

    /// 多策略 × 多标的对比。variants: [{strategy, params?, label?, stop_loss_pct?...}]
    public static func compare(_ symbolsIn: [String], _ variants: [JSONObject], _ commonIn: JSONObject,
                               data: BacktestData) async throws -> JSONObject {
        let symbols = symbolsIn.filter { !$0.isEmpty }
        if symbols.isEmpty { throw BacktestError("至少需要一个股票代码") }
        if variants.isEmpty { throw BacktestError("至少需要一个策略方案") }
        if symbols.count * variants.count > maxVariants { throw BacktestError("一次最多对比 \(maxVariants) 个组合（股票数 × 策略数）") }
        // 方案里已经有「买入持有」时，它本身就是参照线，不再另画一条不计费用的基准
        let hasBuyHold = variants.contains { $0["strategy"]?.stringValue == "buy_hold" }
        var rows: [JSON] = [], curves: [JSON] = [], errors: [JSON] = []
        var fingerprints: [JSON] = [], trials: [JSON] = [], targets: [JSONObject] = []
        var targetNames: [String] = []
        var dates: [String]?
        for s in symbols {
            var capital: JSON = commonIn["initial_capital"] ?? .null
            for v in variants {
                var fields = commonIn
                for (k, value) in v.pairs where !["strategy", "params", "label"].contains(k) { fields[k] = value }
                if (fields["initial_capital"] ?? .null).isNull { fields["initial_capital"] = capital }
                let result: JSONObject
                do {
                    var spec = BacktestSpec(symbol: s)
                    spec.strategy = Py.str(v["strategy"] ?? "")
                    spec.params = v["params"].flatMap { Py.falsy($0) ? nil : $0 } ?? .object([:])
                    spec.label = v["label"] ?? .null
                    for (k, value) in fields.pairs {
                        if k == "symbol" {
                            throw BacktestError("BacktestSpec.__init__() got multiple values for keyword argument 'symbol'")
                        }
                        try spec.set(k, value)
                    }
                    result = try await runBacktest(spec, data: data)
                } catch let error as BacktestError {
                    errors.append(["symbol": .string(s), "strategy": v["strategy"] ?? .null, "error": .string(error.message)])
                    continue
                }
                if Py.falsy(capital) { capital = result["settings"]?["initial_capital"] ?? .null }  // 同一标的各方案同样的资金
                let prov = result["provenance"]
                for d in prov?["data"]?.arrayValue ?? [] where !fingerprints.contains(d) { fingerprints.append(d) }   // 每只一份
                trials += prov?["trials"]?.arrayValue ?? []
                for tg in prov?["targets"]?.arrayValue ?? [] {
                    var t = tg.objectValue ?? JSONObject()
                    t["label"] = result["label"] ?? ""
                    targets.append(t)
                    targetNames.append(Py.str(result["name"] ?? ""))
                }
                let m = result["metrics"]!.objectValue!
                var row: JSONObject = ["symbol": result["symbol"]!, "name": result["name"]!, "label": result["label"]!,
                                       "strategy": result["strategy"]!["name"]!, "params": result["strategy"]!["params"]!]
                for k in keyMetrics { row[k] = m[k] ?? .null }
                row["benchmark_return_pct"] = m["benchmark"]?["total_return_pct"] ?? .null
                row["notes"] = result["notes"]!
                rows.append(.object(row))
                if symbols.count == 1 {
                    let initial = result["settings"]!["initial_capital"]!.doubleValue!
                    let series = result["series"]!
                    let theseDates = series["dates"]!.arrayValue!.map { $0.stringValue! }
                    if dates == nil {
                        dates = theseDates
                        if !hasBuyHold {
                            curves.append(["label": "买入持有（不计费用）", "benchmark": true,
                                           "values": .array(series["benchmark"]!.doubles.map { .double(Py.round($0 / initial, 4)) })])
                        }
                    }
                    if theseDates == dates {
                        var curve: JSONObject = ["label": result["label"]!,
                                                 "values": .array(series["equity"]!.doubles.map { .double(Py.round($0 / initial, 4)) })]
                        if result["strategy"]!["name"]!.stringValue == "buy_hold" { curve["benchmark"] = true }
                        curves.append(.object(curve))
                    }
                }
            }
        }
        if rows.isEmpty {
            throw BacktestError("所有组合都运行失败：" + errors.prefix(3).map { $0["error"]!.stringValue! }.joined(separator: "；"))
        }
        var out: JSONObject = ["type": "compare", "rows": .array(rows), "errors": .array(errors)]
        if let dates {
            out["series"] = ["dates": .array(dates.map(JSON.string)), "curves": .array(curves)]
            out["period"] = ["start": .string(dates[0]), "end": .string(dates[dates.count - 1])]
        } else {
            out["series"] = .null
            out["period"] = .null
        }
        let many = Set(rows.map { Py.str($0["symbol"] ?? "") }).count > 1     // 几只股票一起比时，折算夏普那句带上股票名
        for k in targets.indices where many { targets[k]["label"] = .string("\(targetNames[k]) \(Py.str(targets[k]["label"] ?? ""))") }
        out["provenance"] = ["data": .array(fingerprints), "trials": .array(trials), "targets": .array(targets.map(JSON.object))]
        return out
    }

    /// 网格寻优：在前一段（样本内）选参数，在后一段（样本外）检验，提示过拟合风险。
    public static func optimize(symbol: String, strategy: String, grid: JSONObject, fixedParams: JSONObject?,
                                objective: String, trainRatio: Double, topN: Int, common: JSONObject,
                                data: BacktestData) async throws -> JSONObject {
        let objectives = ["sharpe": "sharpe", "return": "total_return_pct", "calmar": "calmar"]
        guard let key = objectives[objective] else {
            throw BacktestError("objective 只能是 ['sharpe', 'return', 'calmar']")
        }
        if !(0.4 <= trainRatio && trainRatio <= 0.9) { throw BacktestError("train_ratio 应在 0.4 ~ 0.9 之间") }
        if grid.isEmpty {
            throw BacktestError("请给出要搜索的参数及候选值，例如 {\"fast\": [5, 10], \"slow\": [20, 30, 60]}")
        }
        let names = grid.keys
        var lists: [[JSON]] = []
        for k in names {
            guard let list = grid[k]?.arrayValue, !list.isEmpty else { throw BacktestError("参数 \(k) 的候选值应为非空列表") }
            lists.append(list)
        }
        var combos: [[JSON]] = [[]]
        for list in lists { combos = combos.flatMap { prefix in list.map { prefix + [$0] } } }
        if combos.count > maxGrid { throw BacktestError("参数组合有 \(combos.count) 个，超过上限 \(maxGrid)，请缩小搜索范围") }
        let fixed = fixedParams ?? JSONObject()
        var candidates: [JSONObject] = []
        var skipped = 0
        for combo in combos {
            var given = fixed
            for (k, v) in zip(names, combo) { given[k] = v }
            do {
                candidates.append(try Strategies.normalize(strategy, given))
            } catch let error as StrategyError {
                if !Strategies.names.contains(strategy) || combos.count == 1 { throw BacktestError(error.message) }
                skipped += 1
            }
        }
        if candidates.isEmpty { throw BacktestError("没有合法的参数组合，请检查候选值") }
        var spec = BacktestSpec(symbol: symbol)
        spec.strategy = strategy
        for (k, v) in common.pairs { try spec.set(k, v) }
        let warmup: Int
        do {
            warmup = try candidates.map { try Strategies.warmupBars(strategy, $0) }.max() ?? 60
        } catch let error as ExprError {
            throw BacktestError(error.message)
        }
        let prep: Prepared
        do {
            prep = try await prepare(spec, warmup: warmup, data: data)
        } catch let error as StrategyError {
            throw BacktestError(error.message)
        }
        let n = prep.i1 - prep.i0 + 1
        let split = prep.i0 + Int(Double(n) * trainRatio)
        if split - prep.i0 < 60 || prep.i1 - split + 1 < 20 {
            throw BacktestError("区间太短，无法切分出足够长的样本内/样本外，请拉长回测区间")
        }
        let rf = (Py.float(spec.riskFreePct) ?? 2.0) / 100.0
        var scored: [(Double, JSONObject, JSONObject, EngineResult, JSONObject)] = []
        var trials: [JSON] = []
        for p in candidates {
            let res: EngineResult, m: JSONObject
            do {
                (res, m) = try simulate(prep, strategy, p, i0: prep.i0, i1: split - 1, riskFree: rf)
            } catch is StrategyError {
                skipped += 1
                continue
            }
            let t = trial(prep, spec, strategy, p, sharpe: m["sharpe"]?.doubleValue, part: "in", ratio: trainRatio)
            trials.append(.object(t))                         // 算过就算试过一组（没成交、没排上的也算）
            guard let score = m[key]?.doubleValue, !res.fills.isEmpty else { continue }
            scored.append((score, p, m, res, t))
        }
        if scored.isEmpty { throw BacktestError("所有参数组合在样本内都没有产生交易，无法寻优") }
        // Python 的 sort(reverse=True) 是稳定排序：分数相同的保持原来的先后
        scored = scored.enumerated().sorted { a, b in a.element.0 != b.element.0 ? a.element.0 > b.element.0 : a.offset < b.offset }
            .map(\.element)
        let dates = prep.hist.dates
        // 排序用的指标（卡玛不在 keyMetrics 里）也放进结果行：页面看得到排序依据，下面的过拟合提醒也要用它
        let metricsShown = keyMetrics.contains(key) ? keyMetrics : keyMetrics + [key]
        var rows: [JSON] = []
        for (_, p, mIn, _, _) in scored.prefix(max(1, min(topN, 10))) {
            let (_, mOut) = try simulate(prep, strategy, p, i0: split, i1: prep.i1, riskFree: rf)
            trials.append(.object(trial(prep, spec, strategy, p, sharpe: mOut["sharpe"]?.doubleValue, part: "out", ratio: trainRatio)))
            var shown = JSONObject()
            for k in names { shown[k] = p[k] }
            var inSample = JSONObject(), outSample = JSONObject()
            for k in metricsShown {
                inSample[k] = mIn[k] ?? .null
                outSample[k] = mOut[k] ?? .null
            }
            rows.append(["params": .object(shown), "label": .string(Strategies.describe(strategy, p)),
                         "in_sample": .object(inSample), "out_of_sample": .object(outSample)])
        }
        let (_, bhIn) = try simulate(prep, "buy_hold", [:], i0: prep.i0, i1: split - 1, riskFree: rf)
        let (_, bhOut) = try simulate(prep, "buy_hold", [:], i0: split, i1: prep.i1, riskFree: rf)
        let best = rows[0]
        let oos = best["out_of_sample"]?[key]
        let objectiveName = ["sharpe": "夏普比率", "return": "总收益", "calmar": "卡玛比率"][objective]!
        let warning = (oos != nil && !oos!.isNull && scoreDrop(best, key))
            ? "本次最优参数在样本外明显变差，过拟合迹象较强。" : "即使样本外表现尚可，也只代表历史，不代表未来。"
        let bestTarget = Records.target(scored[0].4, label: "样本内排第一的那组", equity: scored[0].3.equity,
                                        initial: prep.cfg.initialCapital, ppy: prep.cfg.rules.periodsPerYear, riskFree: rf)
        return [
            "type": "optimize", "symbol": .string(prep.sym.canonical), "name": .string(prep.name),
            "strategy": .string(strategy), "objective": .string(objective),
            "in_sample_period": ["start": .string(dates[prep.i0]), "end": .string(dates[split - 1])],
            "out_of_sample_period": ["start": .string(dates[split]), "end": .string(dates[prep.i1])],
            "tested": .int(scored.count), "skipped_invalid": .int(skipped), "top": .array(rows),
            "buy_hold": ["in_sample_return_pct": bhIn["benchmark"]?["total_return_pct"] ?? .null,
                         "out_of_sample_return_pct": bhOut["benchmark"]?["total_return_pct"] ?? .null],
            "settings": .object(settings(prep, spec)),
            "notes": .array((prep.notes + ["共测试 \(scored.count) 组参数，按样本内\(objectiveName)排序。",
                                           "样本内最优往往带有过拟合成分，请以样本外表现为准；" + warning]).map(JSON.string)),
            "provenance": ["data": [Records.fingerprint(prep)], "trials": .array(trials), "targets": [.object(bestTarget)]],
        ]
    }

    static func scoreDrop(_ row: JSON, _ key: String) -> Bool {
        guard let a = row["in_sample"]?[key]?.doubleValue, let b = row["out_of_sample"]?[key]?.doubleValue else { return false }
        return a > 0 ? b < a * 0.5 : b < a
    }
}

extension TradingRules {
    func with(commissionRate: Double) -> TradingRules {
        TradingRules(market: market, currency: currency, lotSize: lotSize, tPlus1: tPlus1, commissionRate: commissionRate,
                     minCommission: minCommission, commissionPerShare: commissionPerShare, stampDutyBuy: stampDutyBuy,
                     stampDutySell: stampDutySell, otherFeeRate: otherFeeRate, periodsPerYear: periodsPerYear,
                     hasPriceLimit: hasPriceLimit)
    }

    func with(hasPriceLimit: Bool) -> TradingRules {
        TradingRules(market: market, currency: currency, lotSize: lotSize, tPlus1: tPlus1, commissionRate: commissionRate,
                     minCommission: minCommission, commissionPerShare: commissionPerShare, stampDutyBuy: stampDutyBuy,
                     stampDutySell: stampDutySell, otherFeeRate: otherFeeRate, periodsPerYear: periodsPerYear,
                     hasPriceLimit: hasPriceLimit)
    }
}

extension NP {
    /// numpy 的 round：乘上 10^d、按「一半取偶」取整、再除回去（和 Python 的 round 不完全一样）。
    public static func round(_ x: Double, _ digits: Int) -> Double {
        let f = pow(10.0, Double(digits))
        return (x * f).rounded(.toNearestOrEven) / f
    }
}

extension Py {
    /// f"{x:,.0f}"：取整到个位，千分位加逗号。
    static func thousands(_ x: Double) -> String {
        let s = String(format: "%.0f", x)
        let negative = s.hasPrefix("-")
        let digits = Array(negative ? String(s.dropFirst()) : s)
        var out = ""
        for (i, ch) in digits.enumerated() {
            if i > 0 && (digits.count - i) % 3 == 0 { out.append(",") }
            out.append(ch)
        }
        return (negative ? "-" : "") + out
    }
}
