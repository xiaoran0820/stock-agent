import Foundation

/// 请求或数据不够算信号（提示直接给用户看，接口回 400）。
public struct SignalError: Error, CustomStringConvertible {
    public let message: String
    init(_ message: String) { self.message = message }
    public var description: String { message }
}

/// 策略信号：按内置买卖策略的规则，一只股票（或自选股）现在处在什么状态。对应 Python 版 backtest/signals.py。
///
/// 和回测走同一条代码路径：Runner.prepare 取数、定区间和成本，Strategies.computeTarget 算目标仓位，
/// 回测摘要用 Runner.simulate。所以「现在的状态」就是回测页上同一只股票、同一组参数、截止到同一天的目标仓位序列的最后一个值。
///
/// - 只用完整的日 K：交易时段（以及午休、开盘前）去掉今天还没走完的那根（DataService.completeBars），结果里 intraday 为真。
/// - 状态是「收盘后按规则应有的仓位」，不是成交：「转为持有」的日期是出信号的那天，不是买入的那天。
/// - 区间和回测页的默认一样：最近一根完整日 K 往前 3 年，默认成本和成交方式。
/// - K 线不够预热的不出信号；网格、买入持有不出信号；自定义条件要带上买卖条件才能算。
/// 固定的提示文字在共用数据表 shared.json 的 signals 里，由 Python 版导出。
public enum Signals {
    static let shared: JSON = Shared.data["signals"] ?? .null
    static let years = shared["years"]?.intValue ?? 3
    public static let maxParamsLen = shared["max_params_len"]?.intValue ?? 2000
    static let watchlistMax = shared["watchlist_max"]?.intValue ?? 60
    /// 不出信号的策略 -> 为什么（按 Python 版 dict 的顺序）
    static let noSignal: [(String, String)] = (shared["no_signal"]?.objectValue?.pairs ?? []).map { ($0.key, $0.value.stringValue ?? "") }
    /// 要带参数才能算的策略 -> 说明
    static let needsParams: [(String, String)] = (shared["needs_params"]?.objectValue?.pairs ?? []).map { ($0.key, $0.value.stringValue ?? "") }
    static let disclaimer = shared["disclaimer"]?.stringValue ?? ""
    static let signalDayNote = shared["signal_day_note"]?.stringValue ?? ""
    static let smallSample = shared["small_sample"]?.stringValue ?? ""
    static let eps = 1e-6

    // MARK: - 参数

    /// 查询参数里的 params：JSON 对象，比如 {"fast": 5, "slow": 20}。
    public static func parseParams(_ text: String?) throws -> JSONObject? {
        guard let text, !Py.strip(text).isEmpty else { return nil }
        if Py.len(text) > maxParamsLen { throw SignalError("params 太长（最多 \(maxParamsLen) 个字符）") }
        guard case let .object(value)? = try? JSON.parse(text) else {
            throw SignalError(#"params 应为 JSON 对象，例如 {"fast": 5, "slow": 20}"#)
        }
        return value
    }

    /// 看「全部策略」时出信号的那些（不含买入持有、网格、自定义条件）。
    static func signalStrategies() -> [String] {
        Strategies.names.filter { n in !noSignal.contains { $0.0 == n } && !needsParams.contains { $0.0 == n } }
    }

    static func title(_ name: String) -> String { Strategies.spec(name)?["title"]?.stringValue ?? name }

    static func checkStrategy(_ given: String) throws -> String {
        let name = Py.strip(given)
        guard Strategies.names.contains(name) else {
            throw SignalError("没有名为 \(Py.repr(.string(name))) 的策略，可以看信号的有："
                              + (signalStrategies() + needsParams.map(\.0)).joined(separator: "、"))
        }
        if let why = noSignal.first(where: { $0.0 == name })?.1 { throw SignalError(why) }
        return name
    }

    static func normalize(_ name: String, _ params: JSONObject?) throws -> JSONObject {
        do {
            return try Strategies.normalize(name, params)
        } catch let error as StrategyError {
            // 整数参数给了无穷大：Python 版的 normalize_params 在 int(float("inf")) 上漏出 OverflowError，信号这里接住了
            let ints = (Strategies.spec(name)?["params"]?.arrayValue ?? [])
                .filter { $0["type"]?.stringValue == "int" }.compactMap { $0["name"]?.stringValue }
            if ints.contains(where: { error.message == "参数 \($0) 不是有效数字" }) {
                throw SignalError("参数里有不是有效数字的值")
            }
            throw SignalError(error.message)
        }
    }

    /// 预热要几根 K 线。自定义条件的表达式写错时 Python 版这里会漏成 500，iPhone 版直接说清楚（和回测一样）。
    static func warmup(_ name: String, _ params: JSONObject) throws -> Int {
        do {
            return try Strategies.warmupBars(name, params)
        } catch let error as ExprError {
            throw SignalError(error.message)
        }
    }

    // MARK: - 计算

    /// 取一次日 K（之后各策略都走缓存），返回最近一根完整日 K 的日期，以及是否去掉了今天没走完的那根。
    static func lastComplete(_ sym: Symbol, _ warmup: Int, _ data: DataService) async throws -> (Day, Bool) {
        let today = Day.today(data.clock(), Markets.timeZone(sym.market))
        let hist = try await data.history(sym, start: today - (365 * years + 30), end: nil, warmupDays: warmup)
        let (bars, dropped) = data.completeBars(hist, market: sym.market)
        guard let last = bars.dates.last, let day = Day(iso: last) else {
            throw SignalError("\(sym.canonical) 还没有一根完整的日 K")
        }
        return (day, dropped)
    }

    static func kind(_ pos: Double) -> String {
        pos < eps ? "flat" : pos > 1 - eps ? "hold" : "partial"
    }

    static let stateText = ["flat": "空仓", "hold": "持有", "partial": "部分持有"]

    static func direction(_ before: Double, _ after: Double) -> (String, String) {
        if before < eps { return ("enter", "转为持有") }
        if after < eps { return ("exit", "转为空仓") }
        return after > before ? ("increase", "加仓") : ("decrease", "减仓")
    }

    /// 从目标仓位序列读出现在的状态。只看下标 lo 及以后（lo 之前是预热、或者在回测区间之外）。
    static func readState(_ target: [Double], _ dates: [String], _ lo0: Int) -> JSONObject {
        let t = target.map { NP.round($0, 6) }
        let last = t.count - 1
        let lo = min(max(lo0, 0), last)
        let cur = t[last]
        let k = kind(cur)
        let window = Array(t[lo...])
        let moves = (0..<max(window.count - 1, 0)).filter { abs(window[$0 + 1] - window[$0]) > eps }
        let kinds = window.map(kind)
        let flips = (0..<max(kinds.count - 1, 0)).filter { kinds[$0 + 1] != kinds[$0] }
        let sinceAt = flips.last.map { lo + $0 + 1 } ?? lo
        var out: JSONObject = [
            "state": .string(k), "state_text": .string(stateText[k]!), "position_pct": .double(Py.round(cur * 100, 1)),
            "since": .string(dates[sinceAt]), "since_known": .bool(!flips.isEmpty),
            "bars": .int(last - sinceAt),               // 从那天收盘到最近一根完整日 K，过了几个交易日（0 = 就是最近这根）
            "last_change": .null, "changed_on_last_bar": false,
        ]
        if let m = moves.last {
            let j = lo + m + 1
            let (code, text) = direction(t[j - 1], t[j])
            out["last_change"] = ["date": .string(dates[j]), "direction": .string(code), "direction_text": .string(text),
                                  "from_pct": .double(Py.round(t[j - 1] * 100, 1)), "to_pct": .double(Py.round(t[j] * 100, 1)),
                                  "bars_ago": .int(last - j)]
            out["changed_on_last_bar"] = .bool(j == last)
        }
        return out
    }

    static func sentence(_ label: String, _ st: JSONObject, _ asOf: String) -> String {
        let rule = "按「\(label)」"
        let state = st["state"]?.stringValue ?? "", stateText = st["state_text"]?.stringValue ?? ""
        let since = st["since"]?.stringValue ?? "", bars = st["bars"]?.intValue ?? 0
        let now = state == "partial" ? "现在是部分持有（\(Py.general(st["position_pct"]?.doubleValue ?? 0))% 仓位）" : "现在是\(stateText)"
        var text: String
        if st["since_known"]?.boolValue != true {
            text = "\(rule)，\(now)，至少从 \(since)（回测区间的开头）起一直是\(stateText)"
        } else if bars == 0 {
            text = "\(rule)，\(since)（最近一根完整日 K）收盘后转为\(stateText)"
        } else {
            text = "\(rule)，\(now)：\(since) 收盘后转为\(stateText)，到 \(asOf) 已经 \(bars) 个交易日"
        }
        if state == "partial", case let .object(ch)? = st["last_change"], ch["date"]?.stringValue != since {
            text += "；最近一次变化是 \(ch["date"]?.stringValue ?? "") \(ch["direction_text"]?.stringValue ?? "")"
                + "（\(Py.general(ch["from_pct"]?.doubleValue ?? 0))% → \(Py.general(ch["to_pct"]?.doubleValue ?? 0))%）"
        }
        return text + "。"
    }

    static func backtestSummary(_ m: JSONObject) -> JSONObject {
        let b = m["benchmark"]?.objectValue ?? [:]
        func pick(_ o: JSONObject, _ keys: [String]) -> JSONObject { JSONObject(keys.map { ($0, o[$0] ?? .null) }) }
        var out = pick(m, ["total_return_pct", "annual_return_pct", "max_drawdown_pct", "sharpe", "trades", "closed_trades",
                           "win_rate_pct", "exposure_pct", "excess_return_pct"])
        out["buy_hold"] = .object(pick(b, ["total_return_pct", "annual_return_pct", "max_drawdown_pct", "sharpe"]))
        return out
    }

    /// 一只股票、一个策略：和回测页同样的取数和区间，算出状态（和回测摘要）。
    static func evaluate(_ sym: Symbol, _ name: String, _ params: JSONObject, _ asOf: Day, withBacktest: Bool,
                         _ data: DataService) async throws -> (JSONObject, Runner.Prepared) {
        let warm = try warmup(name, params)
        var spec = BacktestSpec(symbol: sym.canonical)
        spec.strategy = name
        spec.params = .object(params)
        spec.start = .string((asOf - 365 * years).iso)
        spec.end = .string(asOf.iso)
        let prep: Runner.Prepared, target: [Double]
        var sim: (EngineResult, JSONObject)?
        do {
            prep = try await Runner.prepare(spec, warmup: warm, data: data)
            if prep.hist.count <= warm {
                throw SignalError("只有 \(prep.hist.count) 根完整的日 K，不够这个策略预热（按回测的规矩要 \(warm) 根以上），没有给出信号")
            }
            target = try Strategies.computeTarget(name, params, prep.frame, i0: prep.i0)
            if withBacktest { sim = try Runner.simulate(prep, name, params, riskFree: 2.0 / 100.0) }
        } catch let error as StrategyError {
            throw SignalError(error.message)
        } catch let error as BacktestError {
            throw SignalError(error.message)
        }
        let dates = prep.hist.dates
        let label = Strategies.describe(name, params)
        let st = readState(target, dates, max(prep.i0, warm))
        var out: JSONObject = ["name": .string(name), "title": .string(title(name)), "description": .string(label),
                               "params": .object(params)]
        out = out.merging(st)
        out["text"] = .string(sentence(label, st, dates[dates.count - 1]))
        if let sim {
            let (res, m) = sim
            out["backtest"] = .object(backtestSummary(m))
            let own = Runner.runNotes(prep, res, m).dropFirst(prep.notes.count)
            out["notes"] = .array(own.filter { !$0.hasPrefix("未指定初始资金") }.map(JSON.string))
        }
        return (out, prep)
    }

    static func topNotes(_ prep: Runner.Prepared, _ intraday: Bool, _ asOf: String) -> [String] {
        var notes: [String] = []
        if intraday { notes.append("今天的日 K 还没走完，不算；下面的状态截至 \(asOf) 收盘，收盘以后才会更新。") }
        notes += prep.notes
        if !prep.hist.note.isEmpty { notes.append(prep.hist.note) }
        return notes
    }

    /// 一只股票：全部能出信号的内置策略（或者指定的一个）现在的状态，加上近 3 年的历史回测摘要。
    public static func forSymbol(_ symbol: String, strategy: String?, params: JSONObject?, data: DataService) async throws -> JSONObject {
        let started = Date()
        var chosen: [(String, JSONObject)]
        var skipped: [JSON] = []
        let single = strategy.map { !$0.isEmpty } ?? false
        if single {
            let name = try checkStrategy(strategy!)
            chosen = [(name, try normalize(name, params))]
        } else {
            if let params, !params.isEmpty { throw SignalError("params 要和 strategy 一起给") }
            chosen = try signalStrategies().map { ($0, try normalize($0, nil)) }
            for (n, why) in noSignal + needsParams {
                skipped.append(["name": .string(n), "title": .string(title(n)), "reason": .string(why)])
            }
        }
        let sym = try await data.resolve(symbol)
        let warm = try chosen.map { try warmup($0.0, $0.1) }.max() ?? 60
        let (asOf, intraday) = try await lastComplete(sym, warm, data)
        var rows: [JSON] = [], errors: [JSON] = []
        var prep: Runner.Prepared?
        for (n, p) in chosen {
            let row: JSONObject, prepN: Runner.Prepared
            do {
                (row, prepN) = try await evaluate(sym, n, p, asOf, withBacktest: true, data)
            } catch let error as SignalError {
                if single { throw error }                    // 只查一个策略时，出错就是整个请求出错
                errors.append(["name": .string(n), "title": .string(title(n)), "error": .string(error.message)])
                continue
            }
            if prep == nil { prep = prepN }
            rows.append(.object(row))
        }
        guard let prep else {
            throw SignalError(errors.first?["error"]?.stringValue ?? "没有算出任何信号")
        }
        let h = prep.hist
        let i0 = prep.i0, i1 = h.count - 1
        let close = h.rawClose[i1]
        return [
            "type": "signals",
            "symbol": .string(sym.canonical), "name": .string(prep.name), "market": .string(sym.market), "kind": .string(sym.kind),
            "currency": JSON(Markets.currency[sym.market]), "tradable": .bool(sym.kind != "index"),
            "as_of": .string(asOf.iso),
            "close": close.isFinite ? .double(Py.round(close, 4)) : .null,
            "intraday": .bool(intraday),
            "market_status": MarketHours.status(sym.market, now: data.clock()),
            "period": ["start": .string(h.dates[i0]), "end": .string(asOf.iso), "bars": .int(i1 - i0 + 1)],
            "settings": .object(Runner.settings(prep, BacktestSpec(symbol: sym.canonical))),
            "strategies": .array(rows),
            "skipped": .array(skipped),
            "errors": .array(errors),
            "notes": .array((topNotes(prep, intraday, asOf.iso) + [signalDayNote, smallSample]).map(JSON.string)),
            "disclaimer": .string(disclaimer),
            "elapsed_ms": .int(Int(Date().timeIntervalSince(started) * 1000)),
        ]
    }

    /// 自选股总览：一个策略下每只现在的状态、从哪天开始、最近一根日 K 有没有变化，附上行情。
    public static func forWatchlist(_ watchlist: [JSONObject], strategy: String, params given: JSONObject?,
                                    data: DataService) async throws -> JSONObject {
        let started = Date()
        let name = try checkStrategy(strategy)
        let params = try normalize(name, given)
        var itemsIn = watchlist
        var notes: [String] = []
        if itemsIn.count > watchlistMax {
            notes.append("自选股有 \(itemsIn.count) 只，只算了前 \(watchlistMax) 只")
            itemsIn = Array(itemsIn.prefix(watchlistMax))
        }
        var quotes: [String: JSONObject] = [:]
        if !itemsIn.isEmpty {
            do {
                for q in try await data.quotes(itemsIn.map { Py.str($0["symbol"] ?? .null) }) {
                    quotes[Py.str(q["symbol"] ?? .null)] = q
                }
            } catch is DataError {
                quotes = [:]
                notes.append("行情没有取到，下面只有信号")
            }
        }
        let warm = try warmup(name, params)
        var items: [JSONObject] = [], errors: [JSON] = []
        var intradayAny = false
        for w in itemsIn {
            let symbolText = Py.str(w["symbol"] ?? .null)
            let sym: Symbol, asOf: Day, intraday: Bool, row: JSONObject
            do {
                sym = try await data.resolve(symbolText)
                (asOf, intraday) = try await lastComplete(sym, warm, data)
                (row, _) = try await evaluate(sym, name, params, asOf, withBacktest: false, data)
            } catch {
                let message: String
                switch error {
                case let e as SignalError: message = e.message
                case let e as SymbolError: message = e.message
                case let e as DataError: message = e.message
                default: throw error
                }
                let shown = w["name"].flatMap { Py.falsy($0) ? nil : $0 } ?? .string(symbolText)
                errors.append(["symbol": w["symbol"] ?? .null, "name": shown, "error": .string(message)])
                continue
            }
            intradayAny = intradayAny || intraday
            var q = quotes[sym.canonical] ?? [:]
            if let e = q["error"], !Py.falsy(e) { q = [:] }
            func pick(_ v: JSON?) -> JSON? { v.flatMap { Py.falsy($0) ? nil : $0 } }
            var item: JSONObject = [
                "symbol": .string(sym.canonical), "name": pick(q["name"]) ?? pick(w["name"]) ?? .string(sym.canonical),
                "market": .string(sym.market), "kind": .string(sym.kind), "tradable": .bool(sym.kind != "index"),
                "currency": JSON(Markets.currency[sym.market]), "price": q["price"] ?? .null, "change_pct": q["change_pct"] ?? .null,
                "quote_time": q["time"] ?? .null,
                "as_of": .string(asOf.iso), "intraday": .bool(intraday),
            ]
            for k in ["state", "state_text", "position_pct", "since", "since_known", "bars", "last_change", "changed_on_last_bar", "text"] {
                item[k] = row[k] ?? .null
            }
            items.append(item)
        }
        if intradayAny { notes.insert("交易时段里今天的日 K 还没走完，不算；状态截至各自上一个交易日收盘。", at: 0) }
        if items.contains(where: { $0["tradable"]?.boolValue == false }) { notes.append("指数不能直接交易，它的信号只作走势参考。") }
        var counts = JSONObject()
        for k in ["hold", "partial", "flat"] { counts[k] = .int(items.filter { $0["state"]?.stringValue == k }.count) }
        counts["total"] = .int(itemsIn.count)
        counts["changed_on_last_bar"] = .int(items.filter { $0["changed_on_last_bar"]?.boolValue == true }.count)
        counts["errors"] = .int(errors.count)
        return [
            "type": "signal_overview",
            "strategy": ["name": .string(name), "title": .string(title(name)), "description": .string(Strategies.describe(name, params)),
                         "params": .object(params)],
            "items": .array(items.map(JSON.object)),
            "errors": .array(errors),
            "counts": .object(counts),
            "notes": .array((notes + [signalDayNote]).map(JSON.string)),
            "disclaimer": .string(disclaimer),
            "elapsed_ms": .int(Int(Date().timeIntervalSince(started) * 1000)),
        ]
    }
}
