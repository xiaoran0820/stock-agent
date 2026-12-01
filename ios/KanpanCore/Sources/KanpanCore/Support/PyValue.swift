import Foundation

/// Python 对 JSON 里取出来的值的几种常见操作：float()、str()、真假判断、min()。
public extension Py {
    /// float(x)：字符串去掉两头空白后按数字读（允许数字间的下划线、inf、nan）；数字原样；布尔是 1 / 0；
    /// 其他（None、列表、对象）读不了，返回 nil（Python 那边是 TypeError / ValueError，调用处都接住了）。
    static func float(_ value: JSON) -> Double? {
        switch value {
        case let .int(v): return Double(v)
        case let .double(v): return v
        case let .bool(v): return v ? 1 : 0
        case let .string(s): return float(s)
        default: return nil
        }
    }

    static func float(_ text: String) -> Double? {
        var s = strip(text)
        guard !s.isEmpty else { return nil }
        if s.contains("_") {
            // 下划线只能夹在两个数字中间
            let chars = Array(s)
            for (i, c) in chars.enumerated() where c == "_" {
                guard i > 0, i < chars.count - 1, chars[i - 1].isASCII, chars[i - 1].isNumber,
                      chars[i + 1].isASCII, chars[i + 1].isNumber else { return nil }
            }
            s = s.replacingOccurrences(of: "_", with: "")
        }
        let lower = s.lowercased()
        let body = lower.hasPrefix("+") || lower.hasPrefix("-") ? String(lower.dropFirst()) : lower
        if ["inf", "infinity", "nan"].contains(body) {
            let v: Double = body == "nan" ? .nan : .infinity
            return lower.hasPrefix("-") ? -v : v
        }
        // Python 不认十六进制和其他写法：只允许 [+-]数字[.数字][e[+-]数字]
        guard isDecimalLiteral(s) else { return nil }
        return Double(s)
    }

    /// [+-]?(数字+[.数字*] | .数字+)([eE][+-]?数字+)?，只认 ASCII 数字
    private static func isDecimalLiteral(_ s: String) -> Bool {
        var it = s.utf8.makeIterator()
        var c = it.next()
        if c == UInt8(ascii: "+") || c == UInt8(ascii: "-") { c = it.next() }
        var digits = 0
        while let d = c, d >= 48, d <= 57 { digits += 1; c = it.next() }
        if c == UInt8(ascii: ".") {
            c = it.next()
            while let d = c, d >= 48, d <= 57 { digits += 1; c = it.next() }
        }
        guard digits > 0 else { return false }
        if c == UInt8(ascii: "e") || c == UInt8(ascii: "E") {
            c = it.next()
            if c == UInt8(ascii: "+") || c == UInt8(ascii: "-") { c = it.next() }
            var exp = 0
            while let d = c, d >= 48, d <= 57 { exp += 1; c = it.next() }
            guard exp > 0 else { return false }
        }
        return c == nil
    }

    /// str(x)：字符串原样；数字按 Python 的写法；None / True / False；列表和对象按 repr。
    static func str(_ value: JSON) -> String {
        switch value {
        case let .string(s): return s
        default: return repr(value)
        }
    }

    static func repr(_ value: JSON) -> String {
        switch value {
        case .null: return "None"
        case let .bool(v): return v ? "True" : "False"
        case let .int(v): return String(v)
        case let .double(v):
            if v.isNaN { return "nan" }
            if v.isInfinite { return v > 0 ? "inf" : "-inf" }
            return v.description
        case let .string(s):
            let quote = s.contains("'") && !s.contains("\"") ? "\"" : "'"
            var out = quote
            for c in s.unicodeScalars {
                switch c {
                case "\\": out += "\\\\"
                case "\n": out += "\\n"
                case "\r": out += "\\r"
                case "\t": out += "\\t"
                default:
                    if String(c) == quote { out += "\\" + quote } else { out.unicodeScalars.append(c) }
                }
            }
            return out + quote
        case let .array(items): return "[" + items.map(repr).joined(separator: ", ") + "]"
        case let .object(obj): return "{" + obj.pairs.map { repr(.string($0.key)) + ": " + repr($0.value) }.joined(separator: ", ") + "}"
        }
    }

    /// 在 Python 里算「假」：None、False、0、空字符串、空列表、空对象（NaN 算真）。
    static func falsy(_ value: JSON) -> Bool {
        switch value {
        case .null: return true
        case let .bool(v): return !v
        case let .int(v): return v == 0
        case let .double(v): return v == 0
        case let .string(s): return s.isEmpty
        case let .array(a): return a.isEmpty
        case let .object(o): return o.isEmpty
        }
    }

    /// min(a, b, ...)：从第一个开始，遇到更小的才换（有 NaN 时结果和顺序有关，和 Python 一样）。
    static func min(_ values: [Double]) -> Double {
        var best = values[0]
        for v in values.dropFirst() where v < best { best = v }
        return best
    }

    static func max(_ values: [Double]) -> Double {
        var best = values[0]
        for v in values.dropFirst() where v > best { best = v }
        return best
    }
}
