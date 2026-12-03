import Foundation

/// 自定义策略用的条件表达式：只允许指标函数、价格序列和算术 / 比较 / 逻辑运算。对应 Python 版 backtest/expr.py。
///
/// Python 版用 ast 把表达式按 Python 的语法解析成语法树，再按白名单逐个节点求值（不用 eval）。这里自己写了
/// 一个解析器，接受同样的写法、按同样的优先级组合（not 比 & | 低，a < b <= c 是连比，-x**2 是 -(x**2)），
/// 不支持的写法报同样的「不支持的写法：节点名」；求值规则照 pandas（缺失值参与比较为假，!= 为真等）。
/// 语法错误的说明是近似的（Python 的报错措辞很多），其余提示和 Python 版一字不差。
///
/// Python 的整数没有上限。超出 64 位的整数这里存成小数的近似（Scalar.big），大到转不成小数（≥ 2^1024，
/// 几百位的整数）时是 ±inf：和序列、小数一起算，或者当成函数的数字参数时，Python 会 OverflowError，
/// 这里同样报「表达式里的数字太大，算不了」。超出 64 位以后的整数运算只是近似（Python 是精确的），
/// 只在这么大的数上才看得出来。
public struct ExprError: Error, CustomStringConvertible {
    public let message: String
    init(_ message: String) { self.message = message }
    public var description: String { message }
}

public enum Expr {
    public static let maxLen = Shared.int("expression", "max_len") ?? 600
    public static let maxNodes = Shared.int("expression", "max_nodes") ?? 300
    public static let maxWindow = Shared.int("expression", "max_window") ?? 2000
    public static var help: String { Shared.data["expression"]?["help"]?.stringValue ?? "" }

    /// Python 版遇到 OverflowError（几百位的整数、int(inf) 这类）时的说法
    static let tooBig = ExprError("表达式里的数字太大，算不了")

    static let seriesNames: [String: String] = [
        "open": "open", "high": "high", "low": "low", "close": "close", "volume": "volume",
        "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume", "vol": "volume",
    ]

    /// 对整段行情求值，返回逐日的布尔序列（指标未就绪的日子为假）。
    public static func evaluate(_ text: String, _ frame: Frame) throws -> [Bool] {
        let tree = try parse(text)
        var evaluator = Evaluator(frame: frame)
        let value = try evaluator.ev(tree)
        switch value {
        case let .bools(b): return b
        case .scalar(.bool): return asBools(value, frame.count)
        default: throw ExprError("表达式的结果必须是条件（真/假），例如 close > ma(close, 20)")
        }
    }

    /// 表达式里出现的最大整数周期，用来估算要多少预热数据。
    public static func maxWindow(_ text: String) throws -> Int {
        let tree = try parse(text)
        var biggest = 0
        func walk(_ n: Node) {
            switch n {
            case let .constant(c):
                if case let .number(v, isBool) = c, !isBool, v > 1, v <= Double(maxWindow) { biggest = max(biggest, Int(v)) }
                if case let .int(v) = c, v > 1, v <= maxWindow { biggest = max(biggest, v) }
            case .name: break
            case let .call(f, args, _): walk(f); args.forEach(walk)
            case let .unary(_, x): walk(x)
            case let .binary(_, a, b): walk(a); walk(b)
            case let .boolOp(_, xs): xs.forEach(walk)
            case let .compare(a, rest): walk(a); rest.forEach { walk($0.1) }
            case let .other(_, children): children.forEach(walk)
            }
        }
        walk(tree)
        return biggest
    }

    // MARK: - 语法树

    enum Constant {
        /// 小数和 True / False（isBool）
        case number(Double, isBool: Bool)
        case int(Int)
        /// 超出 64 位的整数（近似值；大到转不成小数时是 ±inf）
        case big(Double)
        case other                       // 字符串、None、复数等：求值时报「只能出现数字」
    }

    indirect enum Node {
        case constant(Constant)
        case name(String)
        /// 函数、位置参数、有没有关键字参数
        case call(Node, [Node], Bool)
        case unary(String, Node)
        case binary(String, Node, Node)
        case boolOp(Bool, [Node])
        case compare(Node, [(String, Node)])
        /// 不支持的写法：Python ast 的节点名、子节点（只用来找周期）
        case other(String, [Node])
    }

    static func parse(_ expr: String) throws -> Node {
        if Py.strip(expr).isEmpty { throw ExprError("条件表达式不能为空") }
        if Py.len(expr) > maxLen { throw ExprError("表达式太长（上限 \(maxLen) 字符）") }
        let text = Py.strip(expr).replacingOccurrences(of: "&&", with: " and ").replacingOccurrences(of: "||", with: " or ")
            .replacingOccurrences(of: "，", with: ",").replacingOccurrences(of: "（", with: "(")
            .replacingOccurrences(of: "）", with: ")")
        var parser = Parser(tokens: try Lexer.tokenize(text))
        return try parser.parseExpression()
    }

    // MARK: - 求值

    enum Scalar {
        case int(Int)
        case float(Double)
        case bool(Bool)
        /// 超出 64 位的整数（Python 的 int 没有上限）：存小数的近似，大到转不成小数时是 ±inf
        case big(Double)

        /// 整数运算的结果：放得进 64 位的是 int，放不进的是 big
        static func integer(_ v: Double) -> Scalar {
            if let i = Int(exactly: v) { return .int(i) }
            return .big(v)
        }

        var double: Double {
            switch self {
            case let .int(v): return Double(v)
            case let .float(v): return v
            case let .bool(v): return v ? 1 : 0
            case let .big(v): return v
            }
        }

        /// 转成小数（Python 的 float(x)）：大到转不成的报「数字太大」
        func toFloat() throws -> Double {
            if case let .big(v) = self, v.isInfinite { throw Expr.tooBig }
            return double
        }

        /// 放得进 64 位的整数（含布尔）
        var exactInt: Int? {
            switch self {
            case let .int(v): return v
            case let .bool(v): return v ? 1 : 0
            case .float, .big: return nil
            }
        }

        var truthy: Bool {
            switch self {
            case let .int(v): return v != 0
            case let .float(v): return v != 0      // NaN 为真，和 Python 一样
            case let .bool(v): return v
            case .big: return true
            }
        }

        /// 比大小用的档次：-inf < 转不成小数的负整数 < 其余 < 转不成小数的正整数 < +inf（Python 的整数和小数按真实的值比）
        var tier: Int {
            switch self {
            case let .big(v) where v.isInfinite: return v > 0 ? 1 : -1
            case let .float(v) where v.isInfinite: return v > 0 ? 2 : -2
            default: return 0
            }
        }

        /// a 比 b 小（Python 的 a < b；有缺失值时为假）
        static func less(_ a: Scalar, _ b: Scalar) -> Bool {
            if a.double.isNaN || b.double.isNaN { return false }
            if a.tier != b.tier { return a.tier < b.tier }
            return a.double < b.double
        }
    }

    enum Value {
        case scalar(Scalar)
        case series([Double])
        case bools([Bool])
    }

    /// _bool：序列的缺失值当假、非零为真；标量按 Python 的真假铺满整段。
    static func asBools(_ v: Value, _ n: Int) -> [Bool] {
        switch v {
        case let .bools(b): return b
        case let .series(s): return s.map { !$0.isNaN && $0 != 0 }
        case let .scalar(x): return [Bool](repeating: x.truthy, count: n)
        }
    }

    /// 标量铺满整段（和序列一起算时 pandas 先把它转成小数：大到转不成的报「数字太大」）
    static func asSeries(_ v: Value, _ n: Int) throws -> [Double] {
        switch v {
        case let .series(s): return s
        case let .bools(b): return b.map { $0 ? 1 : 0 }
        case let .scalar(x): return [Double](repeating: try x.toFloat(), count: n)
        }
    }

    struct Evaluator {
        let frame: Frame
        var count = 0

        init(frame: Frame) { self.frame = frame }

        var n: Int { frame.count }

        mutating func ev(_ node: Node) throws -> Value {
            count += 1
            if count > Expr.maxNodes { throw ExprError("表达式过于复杂") }
            switch node {
            case let .constant(c):
                switch c {
                case let .number(v, isBool): return .scalar(isBool ? .bool(v != 0) : .float(v))
                case let .int(v): return .scalar(.int(v))
                case let .big(v): return .scalar(.big(v))
                case .other: throw ExprError("表达式里只能出现数字")
                }
            case let .name(id):
                let key = id.lowercased()
                if let column = Expr.seriesNames[key] { return .series(frame.column(column)) }
                if key == "true" || key == "false" { return .scalar(.bool(key == "true")) }
                throw ExprError("不认识的名称：\(id)")
            case let .call(f, args, hasKeywords):
                guard case let .name(fname) = f, !hasKeywords else {
                    throw ExprError("只能调用白名单里的指标函数，且不支持关键字参数")
                }
                var values: [Value] = []
                for a in args { values.append(try ev(a)) }
                return try call(fname.lowercased(), values)
            case let .unary(op, operand):
                let v = try ev(operand)
                switch op {
                case "-": return try negate(v)
                case "+": return v
                default:                                    // not、~
                    if case let .scalar(x) = v { return .scalar(.bool(!x.truthy)) }
                    return .bools(Expr.asBools(v, n).map { !$0 })
                }
            case let .binary(op, l, r):
                let x = try ev(l), y = try ev(r)
                switch op {
                case "+", "-", "*": return try arith(op, x, y)
                case "/":
                    if case let .scalar(s) = y, s.double == 0 { throw ExprError("除数不能为 0") }
                    return try arith("/", x, y)
                case "&": return logic(x, y, and: true)
                case "|": return logic(x, y, and: false)
                default: throw ExprError("不支持的运算符（只支持 + - * /）")
                }
            case let .boolOp(isAnd, values):
                var vals: [Value] = []
                for v in values { vals.append(try ev(v)) }
                var out = vals[0]
                for v in vals.dropFirst() { out = logic(out, v, and: isAnd) }
                return out
            case let .compare(first, rest):
                var left = try ev(first)
                var out: Value?
                for (op, comp) in rest {
                    let right = try ev(comp)
                    let cur = try compare(op, left, right)
                    out = out == nil ? cur : logic(out!, cur, and: true)
                    left = right
                }
                return out!
            case let .other(kind, _):
                throw ExprError("表达式里有不支持的写法：\(kind)")
            }
        }

        // -- 运算 --------------------------------------------------------------

        func negate(_ v: Value) throws -> Value {
            switch v {
            case let .scalar(.int(x)): return .scalar(x == .min ? .big(-Double(x)) : .int(-x))
            case let .scalar(.big(x)): return .scalar(.big(-x))
            case let .scalar(.float(x)): return .scalar(.float(-x))
            case let .scalar(.bool(x)): return .scalar(.int(x ? -1 : 0))
            case let .series(s): return .series(s.map { -$0 })
            case .bools: throw ExprError("表达式无法计算：The numpy boolean negative, the `-` operator, is not supported, use the `~` operator or the logical_not function instead.")
            }
        }

        func arith(_ op: String, _ x: Value, _ y: Value) throws -> Value {
            if case let .scalar(a) = x, case let .scalar(b) = y { return .scalar(try scalarArith(op, a, b)) }
            let a = try Expr.asSeries(x, n)
            var b = try Expr.asSeries(y, n)
            if op == "/", case .series = y { b = b.map { $0 == 0 ? .nan : $0 } }       // y.replace(0, nan)
            if op == "/", case .bools = y { b = b.map { $0 == 0 ? .nan : $0 } }
            var out = [Double](repeating: 0, count: n)
            for i in 0..<n {
                switch op {
                case "+": out[i] = a[i] + b[i]
                case "-": out[i] = a[i] - b[i]
                case "*": out[i] = a[i] * b[i]
                default: out[i] = a[i] / b[i]
                }
            }
            return .series(out)
        }

        /// 标量之间的加减乘除，照 Python 的数：整数（含布尔）之间加减乘还是整数（没有上限，超出 64 位的存成 big），
        /// 除法和有小数参与的是小数；整数大到转不成小数时，碰到小数、除出来太大都报「数字太大」。
        func scalarArith(_ op: String, _ a: Scalar, _ b: Scalar) throws -> Scalar {
            var hasFloat = false
            if case .float = a { hasFloat = true }
            if case .float = b { hasFloat = true }
            if !hasFloat, op != "/" {
                if let p = a.exactInt, let q = b.exactInt {
                    let r: (Int, Bool)
                    switch op {
                    case "+": r = p.addingReportingOverflow(q)
                    case "-": r = p.subtractingReportingOverflow(q)
                    default: r = p.multipliedReportingOverflow(by: q)
                    }
                    if !r.1 { return .int(r.0) }
                }
                let p = a.double, q = b.double
                if op == "*", p == 0 || q == 0 { return .int(0) }          // 乘 0 还是 0（inf × 0 不是）
                let r = op == "+" ? p + q : op == "-" ? p - q : p * q
                return r.isNaN ? .int(0) : .integer(r)                      // 两个转不成小数的数相减：近似成 0
            }
            if !hasFloat {                                                  // 整数 ÷ 整数
                if case let .big(q) = b, q.isInfinite, !(a.double.isInfinite) {
                    return .float((a.double < 0) != (q < 0) ? -0.0 : 0.0)
                }
                let r = try a.toFloat() / b.toFloat()
                if r.isInfinite || r.isNaN { throw Expr.tooBig }           // Python：结果太大，转不成小数
                return .float(r)
            }
            let p = try a.toFloat(), q = try b.toFloat()
            switch op {
            case "+": return .float(p + q)
            case "-": return .float(p - q)
            case "*": return .float(p * q)
            default: return .float(p / q)
            }
        }

        func compare(_ op: String, _ x: Value, _ y: Value) throws -> Value {
            func cmp(_ a: Double, _ b: Double) -> Bool {
                switch op {
                case ">": return a > b
                case ">=": return a >= b
                case "<": return a < b
                case "<=": return a <= b
                case "==": return a == b
                default: return a != b              // NaN != 任何数 为真
                }
            }
            guard [">", ">=", "<", "<=", "==", "!="].contains(op) else { throw ExprError("不支持的比较运算符") }
            if case let .scalar(a) = x, case let .scalar(b) = y {
                if a.tier == 0, b.tier == 0 { return .scalar(.bool(cmp(a.double, b.double))) }
                // 有无穷或转不成小数的整数：按档次比（Python 的整数和小数按真实的值比，不会溢出）
                if a.double.isNaN || b.double.isNaN { return .scalar(.bool(op == "!=")) }
                return .scalar(.bool(cmp(Double(a.tier), Double(b.tier))))
            }
            let a = try Expr.asSeries(x, n), b = try Expr.asSeries(y, n)
            return .bools((0..<n).map { cmp(a[$0], b[$0]) })
        }

        func logic(_ x: Value, _ y: Value, and isAnd: Bool) -> Value {
            let a = Expr.asBools(x, n), b = Expr.asBools(y, n)
            return .bools((0..<n).map { isAnd ? a[$0] && b[$0] : a[$0] || b[$0] })
        }

        // -- 函数表 ------------------------------------------------------------

        func period(_ v: Value, _ name: String) throws -> Int {
            guard case let .scalar(s) = v else { throw ExprError("\(name) 的周期参数必须是整数") }
            let x: Double
            switch s {
            case .bool: throw ExprError("\(name) 的周期参数必须是整数")
            case let .int(i): x = Double(i)
            case let .big(b): x = b                                      // 超出 64 位：下面报周期范围
            case let .float(f):
                if f.isNaN { throw ExprError("表达式无法计算：cannot convert float NaN to integer") }
                if f.isInfinite { throw Expr.tooBig }                    // int(inf)：OverflowError
                x = f
            }
            guard x.rounded(.towardZero) == x else { throw ExprError("\(name) 的周期参数必须是整数") }
            guard x >= 1, x <= Double(Expr.maxWindow) else {
                throw ExprError("\(name) 的周期必须在 1 到 \(Expr.maxWindow) 之间")
            }
            return Int(x)
        }

        func number(_ v: Value, _ name: String) throws -> Double {
            guard case let .scalar(s) = v else { throw ExprError("\(name) 的参数必须是数字") }
            if case .bool = s { throw ExprError("\(name) 的参数必须是数字") }
            return try s.toFloat()
        }

        func series(_ v: Value, _ name: String) throws -> [Double] {
            switch v {
            case let .series(s): return s
            case let .bools(b): return b.map { $0 ? 1 : 0 }
            case .scalar: throw ExprError("\(name) 的第一个参数必须是序列，例如 close")
            }
        }

        func call(_ name: String, _ a: [Value]) throws -> Value {
            func need(_ lo: Int, _ hi: Int? = nil) throws {
                let top = hi ?? lo
                if !(lo...top).contains(a.count) {
                    let want = lo == top ? "\(lo)" : "\(lo)~\(top)"
                    throw ExprError("\(name) 需要 \(want) 个参数，实际给了 \(a.count) 个")
                }
            }
            let c = frame.close, h = frame.high, l = frame.low
            switch name {
            case "ma", "sma":
                try need(2)
                return .series(Indicators.sma(try series(a[0], name), try period(a[1], name)))
            case "ema":
                try need(2)
                return .series(Indicators.ema(try series(a[0], name), try period(a[1], name)))
            case "std":
                try need(2)
                return .series(Indicators.std(try series(a[0], name), try period(a[1], name)))
            case "highest", "hhv":
                try need(2)
                return .series(Indicators.highest(try series(a[0], name), try period(a[1], name)))
            case "lowest", "llv":
                try need(2)
                return .series(Indicators.lowest(try series(a[0], name), try period(a[1], name)))
            case "ref":
                try need(2)
                return .series(PD.shift(try series(a[0], name), try period(a[1], name)))
            case "pct_change":
                try need(2)
                let s = try series(a[0], name), k = try period(a[1], name)
                let shifted = PD.shift(s, k)
                return .series((0..<n).map { s[$0] / shifted[$0] - 1 })
            case "rsi":
                try need(1, 2)
                if a.count == 2 { return .series(Indicators.rsi(try series(a[0], name), try period(a[1], name))) }
                return .series(Indicators.rsi(c, try period(a[0], name)))
            case "atr":
                try need(1)
                return .series(Indicators.atr(h, l, c, try period(a[0], name)))
            case "macd_dif", "macd_dea", "macd_hist":
                try need(0, 3)
                var p = try a.map { try period($0, name) }
                p += [12, 26, 9].dropFirst(a.count)
                if p[0] >= p[1] { throw ExprError("\(name) 的快线周期必须小于慢线周期") }
                let m = Indicators.macd(c, fast: p[0], slow: p[1], signal: p[2])
                return .series(name == "macd_dif" ? m.dif : name == "macd_dea" ? m.dea : m.hist)
            case "kdj_k", "kdj_d", "kdj_j":
                try need(0, 3)
                var p = try a.map { try period($0, name) }
                p += [9, 3, 3].dropFirst(a.count)
                let k = Indicators.kdj(h, l, c, n: p[0], m1: p[1], m2: p[2])
                return .series(name == "kdj_k" ? k.k : name == "kdj_d" ? k.d : k.j)
            case "boll_upper", "boll_mid", "boll_lower":
                try need(0, 2)
                let p = a.isEmpty ? 20 : try period(a[0], name)
                let k = a.count > 1 ? try number(a[1], name) : 2.0
                let b = Indicators.boll(c, p, k)
                return .series(name == "boll_upper" ? b.upper : name == "boll_mid" ? b.mid : b.lower)
            case "cross_above", "cross":
                try need(2)
                return try cross(a[0], a[1], above: true)
            case "cross_below":
                try need(2)
                return try cross(a[0], a[1], above: false)
            case "abs":
                try need(1)
                switch a[0] {
                case let .scalar(.int(v)): return .scalar(v == .min ? .big(-Double(v)) : .int(abs(v)))
                case let .scalar(.big(v)): return .scalar(.big(abs(v)))
                case let .scalar(.float(v)): return .scalar(.float(abs(v)))
                case let .scalar(.bool(v)): return .scalar(.int(v ? 1 : 0))
                case let .series(s): return .series(s.map { abs($0) })
                case .bools: return a[0]
                }
            case "max", "min":
                try need(2)
                let x = a[0], y = a[1]
                if case let .scalar(p) = x, case let .scalar(q) = y {
                    // Python 的 max(a, b)：b 更大才换成 b
                    if name == "max" { return .scalar(Scalar.less(p, q) ? q : p) }
                    return .scalar(Scalar.less(q, p) ? q : p)
                }
                let p = try Expr.asSeries(x, n), q = try Expr.asSeries(y, n)
                return .series((0..<n).map { i in
                    if p[i].isNaN || q[i].isNaN { return .nan }               // np.maximum 遇缺失值得缺失值
                    return name == "max" ? Swift.max(p[i], q[i]) : Swift.min(p[i], q[i])
                })
            default:
                throw ExprError("不支持的函数：\(name)")
            }
        }

        func cross(_ x: Value, _ y: Value, above: Bool) throws -> Value {
            if case .scalar = x, case .scalar = y { throw ExprError("cross_above / cross_below 至少要有一个参数是序列") }
            let a = try Expr.asSeries(x, n), b = try Expr.asSeries(y, n)
            return .bools(above ? Indicators.crossAbove(a, b) : Indicators.crossBelow(a, b))
        }
    }
}

/// 回测和表达式用的一段行情（列都是等长数组）。
public struct Frame {
    public var dates: [String]
    public var open: [Double], high: [Double], low: [Double], close: [Double], volume: [Double]
    public var count: Int { close.count }

    public init(dates: [String], open: [Double], high: [Double], low: [Double], close: [Double], volume: [Double]) {
        self.dates = dates
        self.open = open
        self.high = high
        self.low = low
        self.close = close
        self.volume = volume
    }

    public init(_ h: History) {
        self.init(dates: h.dates, open: h.open, high: h.high, low: h.low, close: h.close, volume: h.volume)
    }

    func column(_ name: String) -> [Double] {
        switch name {
        case "open": return open
        case "high": return high
        case "low": return low
        case "volume": return volume
        default: return close
        }
    }
}

// MARK: - 词法

private struct Token {
    enum Kind { case name, number, string, op, keyword, end }
    let kind: Kind
    let text: String
    /// 数字的值（number）
    var constant: Expr.Constant = .other
}

private enum Lexer {
    static let keywords: Set<String> = ["False", "None", "True", "and", "as", "assert", "async", "await", "break",
                                        "class", "continue", "def", "del", "elif", "else", "except", "finally", "for",
                                        "from", "global", "if", "import", "in", "is", "lambda", "nonlocal", "not", "or",
                                        "pass", "raise", "return", "try", "while", "with", "yield"]
    static let ops3 = ["**=", "//=", ">>=", "<<=", "..."]
    static let ops2 = ["**", "//", "<<", ">>", "<=", ">=", "==", "!=", ":=", "->", "+=", "-=", "*=", "/=", "%=", "&=",
                       "|=", "^=", "@="]
    static let ops1: Set<Character> = ["+", "-", "*", "/", "%", "@", "&", "|", "^", "~", "<", ">", "(", ")", "[", "]",
                                       "{", "}", ",", ":", ".", ";", "="]

    static func syntax(_ message: String) -> ExprError { ExprError("表达式语法错误：\(message)") }

    static func tokenize(_ text: String) throws -> [Token] {
        let chars = Array(text)
        var i = 0
        var tokens: [Token] = []
        var depth = 0
        var openers: [Character] = []
        while i < chars.count {
            let ch = chars[i]
            if ch == " " || ch == "\t" || ch == "\u{0C}" { i += 1; continue }
            if ch == "\n" || ch == "\r" {
                if depth == 0 {
                    // 括号外换行：后面只能是空白
                    let rest = chars[i...].filter { !$0.isWhitespace }
                    if !rest.isEmpty { throw syntax("invalid syntax") }
                }
                i += 1
                continue
            }
            if ch == "#" {
                while i < chars.count, chars[i] != "\n" { i += 1 }
                continue
            }
            if ch == "\\", i + 1 < chars.count, chars[i + 1] == "\n" { i += 2; continue }
            // 字符串（可带前缀 r b u f）
            if let (token, next) = try string(chars, i) {
                tokens.append(token)
                i = next
                continue
            }
            if isIdentifierStart(ch) {
                var j = i + 1
                while j < chars.count, isIdentifierContinue(chars[j]) { j += 1 }
                let word = String(chars[i..<j]).precomposedStringWithCompatibilityMapping     // Python 会 NFKC 规范化标识符
                tokens.append(Token(kind: keywords.contains(word) ? .keyword : .name, text: word))
                i = j
                continue
            }
            if ch.isASCII, ch.isNumber || (ch == "." && i + 1 < chars.count && chars[i + 1].isASCII && chars[i + 1].isNumber) {
                let (token, next) = try number(chars, i)
                tokens.append(token)
                i = next
                continue
            }
            let rest3 = String(chars[i..<min(i + 3, chars.count)])
            if let op = ops3.first(where: { rest3.hasPrefix($0) }) {
                tokens.append(Token(kind: .op, text: op))
                i += 3
                continue
            }
            let rest2 = String(chars[i..<min(i + 2, chars.count)])
            if let op = ops2.first(where: { rest2 == $0 }) {
                tokens.append(Token(kind: .op, text: op))
                i += 2
                continue
            }
            if ops1.contains(ch) {
                if "([{".contains(ch) {
                    depth += 1
                    openers.append(ch)
                } else if ")]}".contains(ch) {
                    guard let open = openers.popLast() else { throw syntax("unmatched '\(ch)'") }
                    let pairs: [Character: Character] = ["(": ")", "[": "]", "{": "}"]
                    if pairs[open] != ch {
                        throw syntax("closing parenthesis '\(ch)' does not match opening parenthesis '\(open)'")
                    }
                    depth -= 1
                }
                tokens.append(Token(kind: .op, text: String(ch)))
                i += 1
                continue
            }
            if ch == "!" { throw syntax("invalid syntax") }
            let code = ch.unicodeScalars.first!.value
            throw syntax("invalid character '\(ch)' (U+\(String(format: "%04X", code)))")
        }
        if let open = openers.last { throw syntax("'\(open)' was never closed") }
        tokens.append(Token(kind: .end, text: ""))
        return tokens
    }

    static func isIdentifierStart(_ c: Character) -> Bool {
        c == "_" || c.unicodeScalars.first.map { $0.properties.isXIDStart } == true
    }

    static func isIdentifierContinue(_ c: Character) -> Bool {
        c == "_" || c.unicodeScalars.allSatisfy { $0.properties.isXIDContinue }
    }

    static func number(_ chars: [Character], _ start: Int) throws -> (Token, Int) {
        var j = start
        var text = ""
        func take(_ ok: (Character) -> Bool) {
            while j < chars.count, ok(chars[j]) || (chars[j] == "_" && j + 1 < chars.count && ok(chars[j + 1])) {
                if chars[j] != "_" { text.append(chars[j]) }
                j += 1
            }
        }
        let digit: (Character) -> Bool = { $0.isASCII && $0.isNumber }
        if chars[j] == "0", j + 1 < chars.count, "xXoObB".contains(chars[j + 1]) {
            let radixChar = chars[j + 1].lowercased()
            let radix = radixChar == "x" ? 16 : radixChar == "o" ? 8 : 2
            j += 2
            if j < chars.count, chars[j] == "_" { j += 1 }
            take { $0.isHexDigit && Int(String($0), radix: radix) != nil }
            guard !text.isEmpty else { throw syntax("invalid \(radix == 16 ? "hexadecimal" : radix == 8 ? "octal" : "binary") literal") }
            if j < chars.count, isIdentifierContinue(chars[j]) { throw syntax("invalid syntax") }
            if let value = Int(text, radix: radix) { return (Token(kind: .number, text: text, constant: .int(value)), j) }
            var big = 0.0                                               // 超出 64 位：小数的近似，太大时是 inf
            for ch in text { big = big * Double(radix) + Double(Int(String(ch), radix: radix) ?? 0) }
            return (Token(kind: .number, text: text, constant: .big(big)), j)
        }
        var isFloat = false
        take(digit)
        if j < chars.count, chars[j] == "." {
            isFloat = true
            text.append(".")
            j += 1
            take(digit)
        }
        if j < chars.count, "eE".contains(chars[j]) {
            var k = j + 1
            if k < chars.count, "+-".contains(chars[k]) { k += 1 }
            if k < chars.count, digit(chars[k]) {
                isFloat = true
                text.append("e")
                if "+-".contains(chars[j + 1]) { text.append(chars[j + 1]) }
                j = k
                take(digit)
            }
        }
        if j < chars.count, "jJ".contains(chars[j]) {
            return (Token(kind: .number, text: text + "j", constant: .other), j + 1)     // 复数
        }
        if j < chars.count, isIdentifierContinue(chars[j]) { throw syntax("invalid decimal literal") }
        if !isFloat, text.count > 1, text.hasPrefix("0"), text.contains(where: { $0 != "0" }) {
            throw syntax("leading zeros in decimal integer literals are not permitted; use an 0o prefix for octal integers")
        }
        if isFloat { return (Token(kind: .number, text: text, constant: .number(Double(text) ?? .infinity, isBool: false)), j) }
        if let v = Int(text) { return (Token(kind: .number, text: text, constant: .int(v)), j) }
        return (Token(kind: .number, text: text, constant: .big(Double(text) ?? .infinity)), j)   // 超出 64 位的整数
    }

    static func string(_ chars: [Character], _ start: Int) throws -> (Token, Int)? {
        var j = start
        var prefix = ""
        while j < chars.count, prefix.count < 2, "rRbBuUfF".contains(chars[j]) {
            prefix.append(chars[j])
            j += 1
        }
        guard j < chars.count, chars[j] == "'" || chars[j] == "\"" else { return nil }
        if !prefix.isEmpty, start > 0, isIdentifierContinue(chars[start - 1]) { return nil }
        let quote = chars[j]
        let triple = j + 2 < chars.count && chars[j + 1] == quote && chars[j + 2] == quote
        j += triple ? 3 : 1
        while j < chars.count {
            if chars[j] == "\\" { j += 2; continue }
            if triple {
                if j + 2 < chars.count, chars[j] == quote, chars[j + 1] == quote, chars[j + 2] == quote {
                    return (Token(kind: .string, text: prefix.lowercased()), j + 3)
                }
            } else if chars[j] == quote {
                return (Token(kind: .string, text: prefix.lowercased()), j + 1)
            } else if chars[j] == "\n" {
                break
            }
            j += 1
        }
        throw syntax("unterminated string literal")
    }
}

// MARK: - 语法分析（Python 表达式的优先级）

private struct Parser {
    let tokens: [Token]
    var pos = 0

    init(tokens: [Token]) { self.tokens = tokens }

    var peek: Token { tokens[pos] }

    func error() -> ExprError { ExprError("表达式语法错误：invalid syntax") }

    mutating func next() -> Token {
        let t = tokens[pos]
        pos += 1
        return t
    }

    func isOp(_ s: String) -> Bool { peek.kind == .op && peek.text == s }
    func isKeyword(_ s: String) -> Bool { peek.kind == .keyword && peek.text == s }

    mutating func expect(_ s: String) throws {
        guard isOp(s) else { throw error() }
        pos += 1
    }

    /// 整个输入：一个表达式（顶层带逗号就是元组）
    mutating func parseExpression() throws -> Expr.Node {
        let first = try test()
        var node = first
        if isOp(",") {
            var items = [first]
            while isOp(",") {
                pos += 1
                if peek.kind == .end { break }
                items.append(try test())
            }
            node = .other("Tuple", items)
        }
        guard peek.kind == .end else { throw error() }
        return node
    }

    /// test: lambda | or_test ['if' or_test 'else' test] ；也接住海象运算符 :=
    mutating func test() throws -> Expr.Node {
        if isKeyword("lambda") {
            pos += 1
            while !(isOp(":")) {
                if peek.kind == .end { throw error() }
                pos += 1
            }
            pos += 1
            return .other("Lambda", [try test()])
        }
        let body = try orTest()
        if isKeyword("if") {
            pos += 1
            let cond = try orTest()
            guard isKeyword("else") else { throw ExprError("表达式语法错误：expected 'else' after 'if' expression") }
            pos += 1
            let other = try test()
            return .other("IfExp", [body, cond, other])
        }
        if isOp(":=") {
            pos += 1
            return .other("NamedExpr", [body, try test()])
        }
        return body
    }

    mutating func orTest() throws -> Expr.Node {
        var values = [try andTest()]
        while isKeyword("or") {
            pos += 1
            values.append(try andTest())
        }
        return values.count == 1 ? values[0] : .boolOp(false, values)
    }

    mutating func andTest() throws -> Expr.Node {
        var values = [try notTest()]
        while isKeyword("and") {
            pos += 1
            values.append(try notTest())
        }
        return values.count == 1 ? values[0] : .boolOp(true, values)
    }

    mutating func notTest() throws -> Expr.Node {
        if isKeyword("not") {
            pos += 1
            return .unary("not", try notTest())
        }
        return try comparison()
    }

    mutating func comparison() throws -> Expr.Node {
        let first = try bitOr()
        var rest: [(String, Expr.Node)] = []
        while true {
            var op: String?
            if peek.kind == .op, ["<", ">", "==", ">=", "<=", "!="].contains(peek.text) {
                op = next().text
            } else if isKeyword("in") {
                pos += 1
                op = "in"
            } else if isKeyword("not"), pos + 1 < tokens.count, tokens[pos + 1].kind == .keyword, tokens[pos + 1].text == "in" {
                pos += 2
                op = "not in"
            } else if isKeyword("is") {
                pos += 1
                if isKeyword("not") {
                    pos += 1
                    op = "is not"
                } else {
                    op = "is"
                }
            }
            guard let op else { break }
            rest.append((op, try bitOr()))
        }
        return rest.isEmpty ? first : .compare(first, rest)
    }

    mutating func binaryLevel(_ ops: [String], _ lower: (inout Parser) throws -> Expr.Node) throws -> Expr.Node {
        var node = try lower(&self)
        while peek.kind == .op, ops.contains(peek.text) {
            let op = next().text
            node = .binary(op, node, try lower(&self))
        }
        return node
    }

    mutating func bitOr() throws -> Expr.Node { try binaryLevel(["|"]) { try $0.bitXor() } }
    mutating func bitXor() throws -> Expr.Node { try binaryLevel(["^"]) { try $0.bitAnd() } }
    mutating func bitAnd() throws -> Expr.Node { try binaryLevel(["&"]) { try $0.shift() } }
    mutating func shift() throws -> Expr.Node { try binaryLevel(["<<", ">>"]) { try $0.arith() } }
    mutating func arith() throws -> Expr.Node { try binaryLevel(["+", "-"]) { try $0.term() } }
    mutating func term() throws -> Expr.Node { try binaryLevel(["*", "/", "//", "%", "@"]) { try $0.factor() } }

    mutating func factor() throws -> Expr.Node {
        if peek.kind == .op, ["+", "-", "~"].contains(peek.text) {
            let op = next().text
            return .unary(op, try factor())
        }
        return try power()
    }

    mutating func power() throws -> Expr.Node {
        var base: Expr.Node
        if isKeyword("await") {
            pos += 1
            base = .other("Await", [try primary()])
        } else {
            base = try primary()
        }
        if isOp("**") {
            pos += 1
            base = .binary("**", base, try factor())
        }
        return base
    }

    mutating func primary() throws -> Expr.Node {
        var node = try atom()
        while true {
            if isOp("(") {
                pos += 1
                var args: [Expr.Node] = []
                var keywords = false
                while !isOp(")") {
                    if isOp("*") || isOp("**") {
                        let star = next().text
                        let value = try test()
                        if star == "**" { keywords = true } else { args.append(.other("Starred", [value])) }
                    } else if peek.kind == .name, pos + 1 < tokens.count, tokens[pos + 1].kind == .op,
                              tokens[pos + 1].text == "=" {
                        pos += 2
                        _ = try test()
                        keywords = true
                    } else {
                        let arg = try test()
                        if isKeyword("for") { throw error() }             // 生成器参数：不支持
                        args.append(arg)
                    }
                    if isOp(",") { pos += 1 } else { break }
                }
                try expect(")")
                node = .call(node, args, keywords)
            } else if isOp("[") {
                pos += 1
                var depth = 1
                while depth > 0 {
                    if peek.kind == .end { throw error() }
                    if isOp("[") { depth += 1 }
                    if isOp("]") { depth -= 1 }
                    pos += 1
                }
                node = .other("Subscript", [node])
            } else if isOp(".") {
                pos += 1
                guard peek.kind == .name || peek.kind == .keyword else { throw error() }
                pos += 1
                node = .other("Attribute", [node])
            } else {
                return node
            }
        }
    }

    mutating func atom() throws -> Expr.Node {
        let t = peek
        switch t.kind {
        case .number:
            pos += 1
            return .constant(t.constant)
        case .string:
            pos += 1
            var isF = t.text.contains("f")
            while peek.kind == .string {                           // 相邻字符串会拼成一个
                isF = isF || peek.text.contains("f")
                pos += 1
            }
            return isF ? .other("JoinedStr", []) : .constant(.other)
        case .name:
            pos += 1
            return .name(t.text)
        case .keyword:
            switch t.text {
            case "True", "False":
                pos += 1
                return .constant(.number(t.text == "True" ? 1 : 0, isBool: true))
            case "None":
                pos += 1
                return .constant(.other)
            default:
                throw error()
            }
        case .op:
            switch t.text {
            case "(":
                pos += 1
                if isOp(")") {
                    pos += 1
                    return .other("Tuple", [])
                }
                let first = try test()
                if isKeyword("for") { throw error() }              // 生成器表达式：不支持
                if isOp(",") {
                    var items = [first]
                    while isOp(",") {
                        pos += 1
                        if isOp(")") { break }
                        items.append(try test())
                    }
                    try expect(")")
                    return .other("Tuple", items)
                }
                try expect(")")
                return first
            case "[", "{":
                let close = t.text == "[" ? "]" : "}"
                pos += 1
                var items: [Expr.Node] = []
                var kind = t.text == "[" ? "List" : "Set"
                if isOp(close) {
                    pos += 1
                    return .other(t.text == "[" ? "List" : "Dict", [])
                }
                while !isOp(close) {
                    if peek.kind == .end { throw error() }
                    if isKeyword("for") {
                        kind = t.text == "[" ? "ListComp" : "SetComp"
                        while !isOp(close) {
                            if peek.kind == .end { throw error() }
                            pos += 1
                        }
                        break
                    }
                    items.append(try test())
                    if isOp(":") {
                        kind = "Dict"
                        pos += 1
                        items.append(try test())
                    }
                    if isOp(",") { pos += 1 } else if !isOp(close) && !isKeyword("for") { throw error() }
                }
                try expect(close)
                return .other(kind, items)
            case "...":
                pos += 1
                return .constant(.other)
            default:
                throw error()
            }
        case .end:
            throw error()
        }
    }
}
