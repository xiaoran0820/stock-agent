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

    /// 整数参数（和 pydantic 一样接受前后空白和正负号）；ge / le 是闭区间。
    mutating func int(_ name: String, default fallback: Int, ge: Int? = nil, le: Int? = nil) -> Int {
        let parsed: Int?
        if let body {
            guard let raw = body[name] else { return fallback }
            switch raw {
            case let .int(v): parsed = v
            case let .bool(v): parsed = v ? 1 : 0           // pydantic（1 和 2 都是）把布尔值当 1 / 0
            case let .double(v) where v.rounded() == v: parsed = Int(exactly: v)   // 超出 Int 范围的（1e20）照"参数不正确"报，不能 Int(v)：会闪退（A8）
            case let .string(s): parsed = Int(Py.strip(s))
            default: parsed = nil
            }
        } else {
            guard let raw = query(name) else { return fallback }
            parsed = Int(Py.strip(raw))
        }
        guard let value = parsed, ge.map({ value >= $0 }) ?? true, le.map({ value <= $0 }) ?? true else {
            bad.insert(name)
            return fallback
        }
        return value
    }

    /// 布尔参数：true/1/yes/on/t/y 和 false/0/no/off/f/n（不分大小写）。
    mutating func bool(_ name: String, default fallback: Bool) -> Bool {
        guard let raw = query(name) else { return fallback }
        switch raw.lowercased() {
        case "true", "1", "yes", "on", "t", "y": return true
        case "false", "0", "no", "off", "f", "n": return false
        default:
            bad.insert(name)
            return fallback
        }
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

    mutating func markBad(_ name: String) { bad.insert(name) }

    func check() throws {
        if !bad.isEmpty { throw APIError(422, "请求参数不正确：" + bad.sorted().joined(separator: "、")) }
    }
}
