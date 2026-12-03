import Foundation

/// 查询参数和请求体字段的校验，说法和 FastAPI 一样：所有不合格的字段一起报，
/// 「请求参数不正确：字段1、字段2」（字段名排好序），状态码 422。
struct Params {
    private let query: (String) -> String?
    private let body: JSONObject?
    private(set) var bad: Set<String> = []

    init(_ request: HTTPRequest) {
        query = { request.query($0) }
        body = nil
    }

    init(body: JSONObject) {
        query = { _ in nil }
        self.body = body
    }

    /// 字符串参数；required 为真时缺了就报错。maxLength 按字符（码位）数。
    mutating func string(_ name: String, required: Bool = true, maxLength: Int? = nil, default fallback: String? = nil) -> String? {
        let value: String?
        if let body {
            switch body[name] {
            case nil: value = nil
            case let .string(s)?: value = s
            case .null? where !required: value = nil
            default:
                bad.insert(name)
                return fallback
            }
        } else {
            value = query(name)
        }
        guard let value else {
            if required && fallback == nil { bad.insert(name) }
            return fallback
        }
        if let maxLength, Py.len(value) > maxLength {
            bad.insert(name)
            return fallback
        }
        return value
    }

    /// 整数参数（写法和 pydantic 一样，见 pydanticInt）；ge / le 是闭区间。
    mutating func int(_ name: String, default fallback: Int, ge: Int? = nil, le: Int? = nil) -> Int {
        let parsed: Int?
        if let body {
            guard let raw = body[name] else { return fallback }
            switch raw {
            case let .int(v): parsed = v
            case let .bool(v): parsed = v ? 1 : 0           // pydantic（1 和 2 都是）把布尔值当 1 / 0
            case let .double(v) where v.rounded() == v: parsed = Int(exactly: v)   // 超出 Int 范围的（1e20）照"参数不正确"报，不能 Int(v)：会闪退（A8）
            case let .string(s): parsed = Params.pydanticInt(s)
            default: parsed = nil
            }
        } else {
            guard let raw = query(name) else { return fallback }
            parsed = Params.pydanticInt(raw)
        }
        guard let value = parsed, ge.map({ value >= $0 }) ?? true, le.map({ value <= $0 }) ?? true else {
            bad.insert(name)
            return fallback
        }
        return value
    }

    /// 布尔参数：true/1/yes/on/t/y 和 false/0/no/off/f/n（不分大小写，不去空白）；
    /// 请求体里还认 true / false 和数 0、1（null 不行）。和 pydantic 一样。
    mutating func bool(_ name: String, default fallback: Bool) -> Bool {
        let raw: JSON?
        if let body { raw = body[name] } else { raw = query(name).map(JSON.string) }
        guard let raw else { return fallback }
        switch raw {
        case let .bool(v): return v
        case let .int(v) where v == 0 || v == 1: return v == 1
        case let .double(v) where v == 0 || v == 1: return v == 1
        case let .string(s):
            switch s.lowercased() {
            case "true", "1", "yes", "on", "t", "y": return true
            case "false", "0", "no", "off", "f", "n": return false
            default: break
            }
        default: break
        }
        bad.insert(name)
        return fallback
    }

    /// 小数参数（数或数字写法的字符串）；optional 为真时 null 和缺省都是 nil。
    mutating func float(_ name: String, default fallback: Double?, optional: Bool = false) -> Double? {
        let raw: JSON?
        if let body { raw = body[name] } else { raw = query(name).map(JSON.string) }
        guard let raw else { return fallback }
        if case .null = raw {
            if optional { return nil }
            bad.insert(name)
            return fallback
        }
        if case let .bool(v) = raw { return v ? 1 : 0 }   // pydantic（1 和 2 都是）把布尔值当 1.0 / 0.0
        guard let v = Py.float(raw), v.isFinite else {
            bad.insert(name)
            return fallback
        }
        return v
    }

    /// 对象参数（请求体里）；optional 为真时 null 是 nil。
    mutating func object(_ name: String, required: Bool = false, optional: Bool = false) -> JSONObject? {
        guard let raw = body?[name] else {
            if required { bad.insert(name) }
            return nil
        }
        if case let .object(o) = raw { return o }
        if case .null = raw, optional { return nil }
        bad.insert(name)
        return nil
    }

    /// 数组参数（请求体里），最多 maxItems 项。
    mutating func array(_ name: String, maxItems: Int? = nil) -> [JSON]? {
        guard let raw = body?[name] else {
            bad.insert(name)
            return nil
        }
        guard case let .array(a) = raw, maxItems.map({ a.count <= $0 }) ?? true else {
            bad.insert(name)
            return nil
        }
        return a
    }

    /// 可以不填的对象列表（请求体里，pydantic 的 list[dict] | None），最多 maxItems 项。
    /// 太长时只报字段名；不是对象的项按下标报（「请求参数不正确：0、2」），和 pydantic 一样。
    mutating func objectList(_ name: String, maxItems: Int) -> [JSONObject]? {
        guard let a = optionalList(name, maxItems: maxItems) else { return nil }
        var out: [JSONObject] = []
        for (i, item) in a.enumerated() {
            if case let .object(o) = item { out.append(o) } else { bad.insert(String(i)) }
        }
        return out
    }

    /// 可以不填的字符串列表（请求体里，list[str] | None），最多 maxItems 项；规矩同 objectList。
    mutating func stringList(_ name: String, maxItems: Int) -> [String]? {
        guard let a = optionalList(name, maxItems: maxItems) else { return nil }
        var out: [String] = []
        for (i, item) in a.enumerated() {
            if case let .string(s) = item { out.append(s) } else { bad.insert(String(i)) }
        }
        return out
    }

    private mutating func optionalList(_ name: String, maxItems: Int) -> [JSON]? {
        guard let raw = body?[name] else { return nil }
        switch raw {
        case .null: return nil
        case let .array(a) where a.count <= maxItems: return a
        default:
            bad.insert(name)
            return nil
        }
    }

    mutating func markBad(_ name: String) { bad.insert(name) }

    /// pydantic 2 认的整数写法（查询参数和请求体里的字符串都按这个读）：去掉前后空白，可带正负号，
    /// 数字之间可以有单个下划线（"1_000"），末尾可以带全是 0 的小数部分（"5.0"，不能只有点）。
    /// 超出 Int 范围的返回 nil（pydantic 能读，这里按"参数不正确"报）。
    static func pydanticInt(_ raw: String) -> Int? {
        var s = Substring(Py.strip(raw))
        if let dot = s.firstIndex(of: ".") {
            let fraction = s[s.index(after: dot)...]
            guard !fraction.isEmpty, fraction.allSatisfy({ $0 == "0" }) else { return nil }
            s = s[..<dot]
        }
        var sign = ""
        if let first = s.first, first == "+" || first == "-" {
            sign = first == "-" ? "-" : ""
            s = s.dropFirst()
        }
        var digits = ""
        var previous: Character = "_"                  // 开头不能是下划线
        for c in s {
            if c == "_" {
                guard previous != "_" else { return nil }
            } else {
                guard c.isASCII, c.isWholeNumber else { return nil }
                digits.append(c)
            }
            previous = c
        }
        guard !digits.isEmpty, previous != "_" else { return nil }
        return Int(sign + digits)
    }

    func check() throws {
        if !bad.isEmpty { throw APIError(422, "请求参数不正确：" + bad.sorted().joined(separator: "、")) }
    }
}
