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
            let shown = Py.repr(v)
            let bad = StrategyError("参数 \(pname)（\(label)）应为 \(type) 类型，收到 "
                                    + (shown.unicodeScalars.count <= 40 ? shown : Py.prefix(shown, 37) + "..."))
            var value: JSON
            switch type {
            case "int", "float":
                if case .bool = v { throw bad }
                // "inf"、1e999 在这里变成无穷大（几百位的整数在读 JSON 时也已经是无穷大：Python 那边报"类型不对"，这里报"不是有效数字"）
                guard let f = Py.float(v) else { throw bad }
                if !f.isFinite { throw StrategyError("参数 \(pname) 不是有效数字") }
                if type == "int" {
                    guard f.rounded(.towardZero) == f else { throw bad }
                    // 超出 Int 范围的整数（1e300、20 位数字）不能直接 Int(f)，会闪退（A8）。先留着小数，
                    // 交给下面的范围检查报"应在 … 之间，收到 1e+300"（Python 的大整数也是这样报）
                    value = Int(exactly: f).map(JSON.int) ?? .double(f)
                } else {
                    value = .double(f)
                }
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
                do {                            // 先解析一遍：语法错在这里报，不然要到算预热（warmupBars）时才漏出来
                    _ = try Expr.maxWindow(s)
                } catch let error as ExprError {
                    throw StrategyError("\(label)：\(error.message)")
                }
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

    /// 新加的三个策略按实际用到的窗口算预热（指数加权取 3 倍质心；每月调整的再留一个月），
    /// 不套下面"每个数字参数都当周期、乘 3"的通用算法：252 日的窗口按通用算法要预热 761 根，取数多出两年。
    /// 吊灯止损带状态（持有以来的最高价）：窗口 + 1 根只够指标，区间开头"是不是持有"还取决于预热给了几根
    /// （Python 版 R7 量过：默认参数 61 根时，40 条随机行情 2000 个起点里 6.5% 开头状态和给全部历史时不一样），
    /// 所以按 3 倍窗口留，量过是 0。
    static let ownWarmup: [String: (JSONObject) -> Int] = [
        "chandelier": { p in 3 * max(whole(p, "entry"), whole(p, "atr_period")) },
        "vol_target": { p in max(whole(p, "lookback") + 1, 3 * whole(p, "vol_com")) + 25 },
        "trend_vote": { p in whole(p, "long") + 1 + 25 },
    ]

    private static func whole(_ p: JSONObject, _ key: String) -> Int { p[key]?.intValue ?? 0 }

    /// 指标需要的预热 K 线数（指数平滑类取 3 倍周期）。
    public static func warmupBars(_ name: String, _ params: JSONObject) throws -> Int {
        if let rule = ownWarmup[name] {
            var full = JSONObject()
            for p in spec(name)?["params"]?.arrayValue ?? [] {
                if let key = p["name"]?.stringValue { full[key] = p["default"] ?? .null }
            }
            for (key, value) in params.pairs { full[key] = value }
            return min(max(60, rule(full) + 5), 1600)
        }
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

    /// 每月第一个交易日收盘后按 raw 调整一次，月中不变（第一根也算一次调整）。只看当天和前一天的日期，不用未来数据。
    static func monthly(_ raw: [Double], _ dates: [String]) -> [Double] {
        var out = raw
        var last = 0
        for i in raw.indices {
            if i == 0 || dates[i].prefix(7) != dates[i - 1].prefix(7) { last = i }
            out[i] = raw[last]
        }
        return out
    }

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
                // 离基准价走满了几整格，向上向下都往 0 的方向取整（1e-9 抵消浮点误差：正好 -5% 要算跌满 1 格）
                let x = (v / base - 1.0) / step
                let k = x >= 0 ? (x + 1e-9).rounded(.down) : (x - 1e-9).rounded(.up)
                return min(max(0.5 - k / (2.0 * levels), 0.0), 1.0)
            }
        // 下面三个是这个项目自己加的（docs/strategy-plan.md 第 5.2 节），参数取文献里的常用值，没有在任何股票上调过。
        case "chandelier":
            // 海龟的突破入场 + LeBeau 的吊灯止损：收盘价突破前 N 日最高价转为持有；
            // 持有期间收盘价跌破「持有以来的最高价 − k × ATR」转为空仓。同一天既突破又跌破止损线，按空仓算。
            let hi = PD.shift(Indicators.highest(df.high, int("entry")), 1)
            let atr = Indicators.atr(df.high, df.low, c, int("atr_period"))
            let k = num("atr_mult")
            var out = [Double](repeating: 0, count: n)
            var holding = false, peak = 0.0
            for i in 0..<n {
                if holding {
                    peak = max(peak, df.high[i])
                    holding = !(c[i] < peak - k * atr[i])
                } else if hi[i].isFinite && atr[i].isFinite && c[i] > hi[i] {
                    peak = df.high[i]
                    holding = !(c[i] < peak - k * atr[i])
                }
                out[i] = holding ? 1.0 : 0.0
            }
            return out
        case "vol_target":
            // Moskowitz、Ooi、Pedersen（2012）的时间序列动量，只做多：每月调整一次，过去 N 日涨了就持有，
            // 仓位 = min(1, 目标波动 ÷ 近期年化波动)，四舍五入到 10%；没涨空仓。近期波动按日收益的指数加权标准差估。
            let prev = PD.shift(c, int("lookback"))
            let sigma = PD.ewmStd(PD.pctChange(c), com: Double(int("vol_com")), minPeriods: int("vol_com"))
            let targetVol = num("target_vol_pct") / 100.0, annual = 252.0.squareRoot()
            let raw = c.indices.map { i -> Double in
                let mom = c[i] / prev[i] - 1.0
                var size = targetVol / (sigma[i] * annual)       // 波动是 0 时是无穷大，下面取 1
                if !size.isNaN { size = min(1.0, size) }         // np.minimum 遇到 NaN 得 NaN
                size = (size * 10 + 0.5).rounded(.down) / 10     // 四舍五入到 10%（np.round 遇到 .5 取偶，所以不用它）
                return !mom.isNaN && size.isFinite && mom > 0 ? size : 0.0
            }
            return monthly(raw, df.dates)
        case "trend_vote":
            // Hurst、Ooi、Pedersen（2017）把 1、3、12 个月的时间序列动量合在一起；这里做成只做多的多数表决：
            // 每月调整一次，短、中、长三个周期里至少 need 个是涨的就持有。
            guard int("short") < int("mid"), int("mid") < int("long") else {
                throw StrategyError("三个周期要从短到长：短周期 < 中周期 < 长周期")
            }
            var votes = [Int](repeating: 0, count: n)
            for key in ["short", "mid", "long"] {
                let prev = PD.shift(c, int(key))
                for i in 0..<n where c[i] / prev[i] - 1.0 > 0 { votes[i] += 1 }
            }
            let ready = PD.shift(c, int("long")).map { !$0.isNaN }
            return monthly(flag((0..<n).map { votes[$0] >= int("need") && ready[$0] }), df.dates)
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
        case "chandelier": return "\(s("entry"))日突破 + 吊灯止损(\(s("atr_period"))日ATR×\(g("atr_mult")))"
        case "vol_target": return "\(s("lookback"))日动量 + 波动率定仓(目标\(g("target_vol_pct"))%)"
        case "trend_vote": return "\(s("short"))/\(s("mid"))/\(s("long"))日涨跌表决(至少\(s("need"))票)"
        case "custom": return "自定义条件"
        default: return name
        }
    }
}
