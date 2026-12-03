import Foundation

/// 策略名或参数不合法（提示直接给用户看）。
public struct StrategyError: Error, CustomStringConvertible {
    public let message: String
    init(_ message: String) { self.message = message }
    public var description: String { message }
}

/// 策略库：每个策略把行情变成「目标仓位」序列（0~1），由引擎撮合。对应 Python 版 backtest/strategies.py。
/// 策略的名字、说明、参数（类型、默认值、范围）来自共用数据表 shared.json（由 Python 版导出），这里只实现算法。
/// 目标仓位在每根 K 线收盘后确定，只用到当根及之前的数据（没有未来函数）。
public enum Strategies {
    public static let specs: [JSON] = Shared.data["strategies"]?.arrayValue ?? []
    public static let names: [String] = specs.compactMap { $0["name"]?.stringValue }

    static func spec(_ name: String) -> JSON? { specs.first { $0["name"]?.stringValue == name } }

    /// 补默认值、做类型转换和范围检查。提示和 Python 版一字不差。
    public static func normalize(_ name: String, _ params: JSONObject?) throws -> JSONObject {
        guard let spec = spec(name) else {
            throw StrategyError("没有名为 \(name) 的策略，可用：\(names.joined(separator: "、"))")
        }
        let given = params ?? JSONObject()
        let defs = spec["params"]?.arrayValue ?? []
        let known = defs.compactMap { $0["name"]?.stringValue }
        let unknown = given.keys.filter { !known.contains($0) }
        if !unknown.isEmpty {
            let available = known.isEmpty ? "无" : Py.repr(.array(known.sorted().map(JSON.string)))
            throw StrategyError("策略 \(name) 没有参数 \(Py.repr(.array(unknown.map(JSON.string))))，可用参数：\(available)")
        }
        var out = JSONObject()
        for p in defs {
            let pname = p["name"]!.stringValue!, label = p["label"]?.stringValue ?? "", type = p["type"]!.stringValue!
            let v = given[pname] ?? p["default"] ?? .null
            let bad = StrategyError("参数 \(pname)（\(label)）应为 \(type) 类型，收到 \(Py.repr(v))")
            var value: JSON
            switch type {
            case "int":
                if case .bool = v { throw bad }
                guard let f = Py.float(v), !f.isNaN else { throw bad }
                if f.isInfinite { throw StrategyError("参数 \(pname) 不是有效数字") }
                guard f.rounded(.towardZero) == f else { throw bad }
                // 超出 Int 范围的整数（1e300、20 位数字）不能直接 Int(f)，会闪退（A8）。先留着小数，
                // 交给下面的范围检查报"应在 … 之间，收到 1e+300"（Python 的大整数也是这样报）
                value = Int(exactly: f).map(JSON.int) ?? .double(f)
            case "float":
                if case .bool = v { throw bad }
                guard let f = Py.float(v) else { throw bad }
                value = .double(f)
            case "bool":
                if case let .string(s) = v {
                    value = .bool(["1", "true", "yes", "是"].contains(Py.strip(s).lowercased()))
                } else {
                    value = .bool(!Py.falsy(v))
                }
            case "choice":
                let s = Py.str(v).lowercased()
                let choices = p["choices"]?.arrayValue?.compactMap { $0.stringValue } ?? []
                guard choices.contains(s) else {
                    throw StrategyError("参数 \(pname) 只能取 \(Py.repr(.array(choices.map(JSON.string))))")
                }
                value = .string(s)
            case "expr":
                let s = Py.strip(Py.falsy(v) ? "" : Py.str(v))
                if s.isEmpty { throw StrategyError("自定义策略必须提供 \(pname)（\(label)）") }
                value = .string(s)
            default:
                value = v
            }
            if type == "int" || type == "float", let x = value.doubleValue {
                if !x.isFinite { throw StrategyError("参数 \(pname) 不是有效数字") }
                let lo = p["min"]?.doubleValue, hi = p["max"]?.doubleValue
                if (lo != nil && x < lo!) || (hi != nil && x > hi!) {
                    throw StrategyError("参数 \(pname)（\(label)）应在 \(Py.general(lo ?? 0)) ~ \(Py.general(hi ?? 0)) 之间，收到 \(Py.general(x))")
                }
            }
            if type == "int", case .double = value { throw bad }       // 没有范围、又转不成 Int 的（现有的策略都有范围）
            out[pname] = value
        }
        return out
    }

    /// 指标需要的预热 K 线数（指数平滑类取 3 倍周期）。
    public static func warmupBars(_ name: String, _ params: JSONObject) throws -> Int {
        var windows: [Int] = []
        if name == "custom" {
            windows = [try Expr.maxWindow(params["buy_when"]?.stringValue ?? ""),
                       try Expr.maxWindow(params["sell_when"]?.stringValue ?? "")]
        } else {
            for (key, value) in params.pairs where key != "levels" {
                switch value {
                case let .int(v): windows.append(v)
                case let .double(v): windows.append(Int(v))
                default: break
                }
            }
        }
        let biggest = windows.filter { $0 > 0 }.max() ?? 1
        return min(max(60, biggest * 3 + 5), 1600)
    }

    /// 目标仓位：缺失值当 0，截在 0~1。
    public static func computeTarget(_ name: String, _ params: JSONObject, _ frame: Frame, i0: Int) throws -> [Double] {
        let raw = try target(name, params, frame, i0)
        guard raw.count == frame.count else { throw StrategyError("策略输出长度与行情不一致") }
        return raw.map { v in
            let x = v.isNaN ? 0.0 : (v.isInfinite ? (v > 0 ? Double.greatestFiniteMagnitude : -Double.greatestFiniteMagnitude) : v)
            return min(max(x, 0.0), 1.0)
        }
    }

    /// 入场 / 出场信号 -> 持仓状态（0/1）。同一天两者都触发时按出场处理。
    static func holdState(_ entry: [Bool], _ exit: [Bool]) -> [Double] {
        var out = [Double](repeating: 0, count: entry.count)
        var holding = false
        for i in entry.indices {
            if holding && exit[i] {
                holding = false
            } else if !holding && entry[i] && !exit[i] {
                holding = true
            }
            out[i] = holding ? 1.0 : 0.0
        }
        return out
    }

    static func flag(_ cond: [Bool]) -> [Double] { cond.map { $0 ? 1.0 : 0.0 } }

    static func ma(_ x: [Double], _ n: Int, _ kind: String) -> [Double] {
        kind == "ema" ? Indicators.ema(x, n) : Indicators.sma(x, n)
    }

    private static func target(_ name: String, _ p: JSONObject, _ df: Frame, _ i0: Int) throws -> [Double] {
        func int(_ k: String) -> Int { p[k]?.intValue ?? 0 }
        func num(_ k: String) -> Double { p[k]?.doubleValue ?? 0 }
        func str(_ k: String) -> String { p[k]?.stringValue ?? "" }
        let c = df.close, n = df.count
        let gt: ([Double], [Double]) -> [Bool] = { a, b in a.indices.map { a[$0] > b[$0] } }
        let lt: ([Double], [Double]) -> [Bool] = { a, b in a.indices.map { a[$0] < b[$0] } }
        switch name {
        case "buy_hold":
            return [Double](repeating: 1, count: n)
        case "ma_cross":
            if int("fast") >= int("slow") { throw StrategyError("双均线策略要求 快线周期 < 慢线周期") }
            let fast = ma(c, int("fast"), str("ma_type")), slow = ma(c, int("slow"), str("ma_type"))
            let plain = Indicators.sma(c, int("slow"))
            return flag(c.indices.map { fast[$0] > slow[$0] && !slow[$0].isNaN && !plain[$0].isNaN })
        case "ma_trend":
            let m = ma(c, int("period"), str("ma_type")), plain = Indicators.sma(c, int("period"))
            return flag(c.indices.map { c[$0] > m[$0] && !plain[$0].isNaN })
        case "macd":
            if int("fast") >= int("slow") { throw StrategyError("MACD 要求 快线周期 < 慢线周期") }
            let m = Indicators.macd(c, fast: int("fast"), slow: int("slow"), signal: int("signal"))
            let aboveZero = p["above_zero"]?.boolValue ?? false
            let ready = int("slow") + int("signal")
            return flag(c.indices.map { i in m.dif[i] > m.dea[i] && (!aboveZero || m.dif[i] > 0) && i >= ready })
        case "rsi":
            if num("buy_below") >= num("sell_above") { throw StrategyError("RSI 策略要求 买入阈值 < 卖出阈值") }
            let r = Indicators.rsi(c, int("period"))
            return holdState(r.map { $0 < num("buy_below") }, r.map { $0 > num("sell_above") })
        case "kdj":
            let k = Indicators.kdj(df.high, df.low, c, n: int("n"), m1: int("m1"), m2: int("m2"))
            var entry = Indicators.crossAbove(k.k, k.d)
            if num("buy_below") < 100 { entry = entry.indices.map { entry[$0] && k.k[$0] < num("buy_below") } }
            let ready = int("n") * 3
            entry = entry.indices.map { entry[$0] && $0 >= ready }
            return holdState(entry, Indicators.crossBelow(k.k, k.d))
        case "bollinger":
            let b = Indicators.boll(c, int("period"), num("k"))
            if str("mode") == "breakout" { return holdState(gt(c, b.upper), lt(c, b.mid)) }
            return holdState(lt(c, b.lower), gt(c, str("exit_at") == "upper" ? b.upper : b.mid))
        case "donchian":
            let hi = PD.shift(Indicators.highest(df.high, int("entry")), 1)
            let lo = PD.shift(Indicators.lowest(df.low, int("exit")), 1)
            return holdState(gt(c, hi), lt(c, lo))
        case "momentum":
            let k = int("lookback")
            let prev = PD.shift(c, k)
            let threshold = num("threshold_pct") / 100.0
            return flag(c.indices.map { c[$0] / prev[$0] - 1 > threshold })
        case "grid":
            let base = c[max(i0 - 1, 0)]
            let step = num("step_pct") / 100.0, levels = Double(int("levels"))
            return c.map { v in
                let k = ((v / base - 1.0) / step + 1e-9).rounded(.down)
                return min(max(0.5 - k / (2.0 * levels), 0.0), 1.0)
            }
        case "custom":
            do {
                let entry = try Expr.evaluate(str("buy_when"), df)
                let exit = try Expr.evaluate(str("sell_when"), df)
                return holdState(entry, exit)
            } catch let error as ExprError {
                throw StrategyError(error.message)
            }
        default:
            throw StrategyError("没有名为 \(name) 的策略，可用：\(names.joined(separator: "、"))")
        }
    }

    /// 人能读懂的一行策略说明。
    public static func describe(_ name: String, _ p: JSONObject) -> String {
        func s(_ k: String) -> String { Py.str(p[k] ?? .null) }
        func g(_ k: String) -> String { Py.general(p[k]?.doubleValue ?? 0) }
        switch name {
        case "buy_hold": return "买入持有"
        case "ma_cross": return "\(s("fast"))/\(s("slow"))日\(s("ma_type") == "ema" ? "EMA" : "")双均线"
        case "ma_trend": return "站上\(s("period"))日\(s("ma_type") == "ema" ? "EMA" : "均")线持有"
        case "macd":
            return "MACD(\(s("fast")),\(s("slow")),\(s("signal")))" + ((p["above_zero"]?.boolValue ?? false) ? "零轴上方" : "")
        case "rsi": return "RSI\(s("period")) <\(g("buy_below"))买 >\(g("sell_above"))卖"
        case "kdj":
            let limit = (p["buy_below"]?.doubleValue ?? 100) < 100 ? "(K<\(g("buy_below")))" : ""
            return "KDJ(\(s("n")),\(s("m1")),\(s("m2")))金叉" + limit
        case "bollinger": return "布林带(\(s("period")),\(g("k")))\(s("mode") == "breakout" ? "突破" : "回归")"
        case "donchian": return "唐奇安通道(\(s("entry"))/\(s("exit")))"
        case "momentum": return "\(s("lookback"))日动量>\(g("threshold_pct"))%"
        case "grid": return "网格(格距\(g("step_pct"))% ×\(s("levels"))格)"
        case "custom": return "自定义条件"
        default: return name
        }
    }
}
