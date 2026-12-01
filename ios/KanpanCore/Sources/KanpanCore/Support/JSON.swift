import Foundation

/// JSON 值。对象保持键的插入顺序（和 Python 的 dict 一样），接口的输出能和 Python 版逐项对照。
///
/// 数字分整数和小数两种，和 Python 的 int / float 对应：输出时整数不带小数点，小数按 Python 的 repr
/// 格式（最短的、能原样读回的写法，比如 0.1、1e-05、1e+16）。比较时 1 和 1.0 相等，和 Python 一样。
public enum JSON {
    case null
    case bool(Bool)
    case int(Int)
    case double(Double)
    case string(String)
    case array([JSON])
    case object(JSONObject)
}

/// 保持插入顺序的 JSON 对象。比较相等时不看顺序（和 Python 的 dict 一样）。
public struct JSONObject: Equatable {
    public private(set) var keys: [String] = []
    private var storage: [String: JSON] = [:]

    public init() {}

    public init(_ pairs: [(String, JSON)]) {
        for (key, value) in pairs { self[key] = value }
    }

    public subscript(key: String) -> JSON? {
        get { storage[key] }
        set {
            if let newValue {
                if storage.updateValue(newValue, forKey: key) == nil { keys.append(key) }
            } else if storage.removeValue(forKey: key) != nil {
                keys.removeAll { $0 == key }
            }
        }
    }

    public var count: Int { keys.count }
    public var isEmpty: Bool { keys.isEmpty }
    public var pairs: [(key: String, value: JSON)] { keys.map { ($0, storage[$0]!) } }
    public var values: [JSON] { keys.map { storage[$0]! } }

    public func has(_ key: String) -> Bool { storage[key] != nil }

    /// 相当于 Python 的 {**self, **other}：已有的键原地更新，新键排在后面。
    public func merging(_ other: JSONObject) -> JSONObject {
        var out = self
        for (key, value) in other.pairs { out[key] = value }
        return out
    }

    public static func == (lhs: JSONObject, rhs: JSONObject) -> Bool { lhs.storage == rhs.storage }
}

extension JSONObject: ExpressibleByDictionaryLiteral {
    public init(dictionaryLiteral elements: (String, JSON)...) { self.init(elements) }
}

extension JSON: Equatable {
    public static func == (lhs: JSON, rhs: JSON) -> Bool {
        switch (lhs, rhs) {
        case (.null, .null): return true
        case let (.bool(a), .bool(b)): return a == b
        case let (.int(a), .int(b)): return a == b
        case let (.double(a), .double(b)): return a == b
        case let (.int(a), .double(b)), let (.double(b), .int(a)): return Double(a) == b
        case let (.string(a), .string(b)): return a == b
        case let (.array(a), .array(b)): return a == b
        case let (.object(a), .object(b)): return a == b
        default: return false
        }
    }
}

// MARK: - 取值

public extension JSON {
    var isNull: Bool { if case .null = self { return true } else { return false } }

    var boolValue: Bool? { if case let .bool(v) = self { return v } else { return nil } }

    /// 整数；整数值的小数（比如 3.0）也算。
    var intValue: Int? {
        switch self {
        case let .int(v): return v
        case let .double(v) where v.isFinite && v.rounded() == v && abs(v) < 9.2e18: return Int(v)
        default: return nil
        }
    }

    var doubleValue: Double? {
        switch self {
        case let .int(v): return Double(v)
        case let .double(v): return v
        default: return nil
        }
    }

    var stringValue: String? { if case let .string(v) = self { return v } else { return nil } }
    var arrayValue: [JSON]? { if case let .array(v) = self { return v } else { return nil } }
    var objectValue: JSONObject? { if case let .object(v) = self { return v } else { return nil } }

    subscript(key: String) -> JSON? { objectValue?[key] }

    subscript(index: Int) -> JSON? {
        guard case let .array(items) = self, items.indices.contains(index) else { return nil }
        return items[index]
    }
}

// MARK: - 数组和数

public extension JSON {
    /// 数组里的数（null 当 NaN）
    var doubles: [Double] { arrayValue?.map { $0.doubleValue ?? .nan } ?? [] }

    /// 一串数写成数组（NaN、无穷大写成 null）
    static func doubles(_ values: [Double]) -> JSON {
        .array(values.map { $0.isNaN || $0.isInfinite ? .null : .double($0) })
    }
}

// MARK: - 构造

public extension JSON {
    init(_ value: String?) { self = value.map(JSON.string) ?? .null }
    init(_ value: Int?) { self = value.map(JSON.int) ?? .null }
    init(_ value: Double?) { self = value.map(JSON.double) ?? .null }
    init(_ value: Bool?) { self = value.map(JSON.bool) ?? .null }
    init(_ value: [JSON]) { self = .array(value) }
    init(_ value: JSONObject) { self = .object(value) }
    init(_ pairs: [(String, JSON)]) { self = .object(JSONObject(pairs)) }
}

extension JSON: ExpressibleByStringLiteral, ExpressibleByIntegerLiteral, ExpressibleByFloatLiteral,
    ExpressibleByBooleanLiteral, ExpressibleByArrayLiteral, ExpressibleByDictionaryLiteral, ExpressibleByNilLiteral {
    public init(stringLiteral value: String) { self = .string(value) }
    public init(integerLiteral value: Int) { self = .int(value) }
    public init(floatLiteral value: Double) { self = .double(value) }
    public init(booleanLiteral value: Bool) { self = .bool(value) }
    public init(arrayLiteral elements: JSON...) { self = .array(elements) }
    public init(dictionaryLiteral elements: (String, JSON)...) { self = .object(JSONObject(elements)) }
    public init(nilLiteral: ()) { self = .null }
}

// MARK: - 输出

public extension JSON {
    /// 紧凑格式，非 ASCII 字符原样输出：和 FastAPI 的 JSONResponse 一样
    /// （json.dumps(ensure_ascii=False, separators=(",", ":"))）。
    /// NaN 和无穷大输出成 null（Python 那边会直接报错，页面也读不了这两个值）。
    ///
    /// spaced 为真时用 Python json.dumps 的默认分隔符（", " 和 ": "），也就是 json.dumps(x, ensure_ascii=False) 的写法。
    func serialized(spaced: Bool = false) -> String {
        var out = ""
        out.reserveCapacity(256)
        JSON.write(self, into: &out, spaced: spaced)
        return out
    }

    func data() -> Data { Data(serialized().utf8) }

    private static func write(_ value: JSON, into out: inout String, spaced: Bool) {
        switch value {
        case .null: out += "null"
        case let .bool(v): out += v ? "true" : "false"
        case let .int(v): out += String(v)
        case let .double(v): out += formatDouble(v)
        case let .string(v): writeString(v, into: &out)
        case let .array(items):
            out += "["
            for (i, item) in items.enumerated() {
                if i > 0 { out += spaced ? ", " : "," }
                write(item, into: &out, spaced: spaced)
            }
            out += "]"
        case let .object(object):
            out += "{"
            for (i, pair) in object.pairs.enumerated() {
                if i > 0 { out += spaced ? ", " : "," }
                writeString(pair.key, into: &out)
                out += spaced ? ": " : ":"
                write(pair.value, into: &out, spaced: spaced)
            }
            out += "}"
        }
    }

    /// 和 Python 的 repr(float) 一样：最短的、能原样读回的写法（Swift 的 description 用的是同一种规则）。
    static func formatDouble(_ v: Double) -> String {
        v.isFinite ? v.description : "null"
    }

    private static func writeString(_ s: String, into out: inout String) {
        out += "\""
        for scalar in s.unicodeScalars {
            switch scalar {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            case "\u{08}": out += "\\b"
            case "\u{0C}": out += "\\f"
            default:
                if scalar.value < 0x20 {
                    out += "\\u00" + String(format: "%02x", scalar.value)
                } else {
                    out.unicodeScalars.append(scalar)
                }
            }
        }
        out += "\""
    }
}

extension JSON: CustomStringConvertible {
    public var description: String { serialized() }
}

// MARK: - 解析

public struct JSONParseError: Error, CustomStringConvertible {
    public let message: String
    public let offset: Int
    public var description: String { "JSON 格式不对（第 \(offset) 个字节）：\(message)" }
}

public extension JSON {
    /// 解析 JSON。和 Python 的 json.loads 一样接受 NaN、Infinity、-Infinity；整数超出范围时按小数读。
    static func parse(_ data: Data) throws -> JSON {
        try data.withUnsafeBytes { raw -> JSON in
            var parser = JSONParser(bytes: raw.bindMemory(to: UInt8.self))
            return try parser.parseDocument()
        }
    }

    static func parse(_ text: String) throws -> JSON { try parse(Data(text.utf8)) }
}

private struct JSONParser {
    let bytes: UnsafeBufferPointer<UInt8>
    var pos = 0
    var depth = 0
    static let maxDepth = 512

    init(bytes: UnsafeBufferPointer<UInt8>) { self.bytes = bytes }

    mutating func parseDocument() throws -> JSON {
        // 跳过 UTF-8 的 BOM
        if bytes.count >= 3, bytes[0] == 0xEF, bytes[1] == 0xBB, bytes[2] == 0xBF { pos = 3 }
        skipSpace()
        let value = try parseValue()
        skipSpace()
        if pos != bytes.count { throw fail("后面多出了内容") }
        return value
    }

    func fail(_ message: String) -> JSONParseError { JSONParseError(message: message, offset: pos) }

    mutating func skipSpace() {
        while pos < bytes.count {
            switch bytes[pos] {
            case 0x20, 0x09, 0x0A, 0x0D: pos += 1
            default: return
            }
        }
    }

    mutating func parseValue() throws -> JSON {
        guard pos < bytes.count else { throw fail("内容不完整") }
        switch bytes[pos] {
        case UInt8(ascii: "{"): return try parseObject()
        case UInt8(ascii: "["): return try parseArray()
        case UInt8(ascii: "\""): return .string(try parseString())
        case UInt8(ascii: "t"): try expect("true"); return .bool(true)
        case UInt8(ascii: "f"): try expect("false"); return .bool(false)
        case UInt8(ascii: "n"): try expect("null"); return .null
        case UInt8(ascii: "N"): try expect("NaN"); return .double(.nan)
        case UInt8(ascii: "I"): try expect("Infinity"); return .double(.infinity)
        default: return try parseNumber()
        }
    }

    mutating func expect(_ word: StaticString) throws {
        let count = word.utf8CodeUnitCount
        guard pos + count <= bytes.count else { throw fail("内容不完整") }
        let ok = word.withUTF8Buffer { expected in
            (0..<count).allSatisfy { bytes[pos + $0] == expected[$0] }
        }
        guard ok else { throw fail("无法识别的内容") }
        pos += count
    }

    mutating func enter() throws {
        depth += 1
        if depth > JSONParser.maxDepth { throw fail("嵌套太深") }
    }

    mutating func parseObject() throws -> JSON {
        try enter()
        defer { depth -= 1 }
        pos += 1
        var object = JSONObject()
        skipSpace()
        if pos < bytes.count, bytes[pos] == UInt8(ascii: "}") {
            pos += 1
            return .object(object)
        }
        while true {
            skipSpace()
            guard pos < bytes.count, bytes[pos] == UInt8(ascii: "\"") else { throw fail("对象的键要用双引号") }
            let key = try parseString()
            skipSpace()
            guard pos < bytes.count, bytes[pos] == UInt8(ascii: ":") else { throw fail("缺少冒号") }
            pos += 1
            skipSpace()
            object[key] = try parseValue()
            skipSpace()
            guard pos < bytes.count else { throw fail("内容不完整") }
            if bytes[pos] == UInt8(ascii: ",") { pos += 1; continue }
            if bytes[pos] == UInt8(ascii: "}") { pos += 1; return .object(object) }
            throw fail("缺少逗号或右花括号")
        }
    }

    mutating func parseArray() throws -> JSON {
        try enter()
        defer { depth -= 1 }
        pos += 1
        var items: [JSON] = []
        skipSpace()
        if pos < bytes.count, bytes[pos] == UInt8(ascii: "]") {
            pos += 1
            return .array(items)
        }
        while true {
            skipSpace()
            items.append(try parseValue())
            skipSpace()
            guard pos < bytes.count else { throw fail("内容不完整") }
            if bytes[pos] == UInt8(ascii: ",") { pos += 1; continue }
            if bytes[pos] == UInt8(ascii: "]") { pos += 1; return .array(items) }
            throw fail("缺少逗号或右方括号")
        }
    }

    mutating func parseString() throws -> String {
        pos += 1                                   // 开头的引号
        let start = pos
        // 没有转义的字符串（绝大多数）直接整段解码
        while pos < bytes.count {
            let b = bytes[pos]
            if b == UInt8(ascii: "\"") {
                let s = String(decoding: UnsafeBufferPointer(rebasing: bytes[start..<pos]), as: UTF8.self)
                pos += 1
                return s
            }
            if b == UInt8(ascii: "\\") { break }
            if b < 0x20 { throw fail("字符串里有控制字符") }
            pos += 1
        }
        var buffer = Array(UnsafeBufferPointer(rebasing: bytes[start..<pos]))
        while pos < bytes.count {
            let b = bytes[pos]
            if b == UInt8(ascii: "\"") {
                pos += 1
                return String(decoding: buffer, as: UTF8.self)
            }
            if b < 0x20 { throw fail("字符串里有控制字符") }
            if b != UInt8(ascii: "\\") {
                buffer.append(b)
                pos += 1
                continue
            }
            pos += 1
            guard pos < bytes.count else { break }
            let e = bytes[pos]
            pos += 1
            switch e {
            case UInt8(ascii: "\""): buffer.append(0x22)
            case UInt8(ascii: "\\"): buffer.append(0x5C)
            case UInt8(ascii: "/"): buffer.append(0x2F)
            case UInt8(ascii: "b"): buffer.append(0x08)
            case UInt8(ascii: "f"): buffer.append(0x0C)
            case UInt8(ascii: "n"): buffer.append(0x0A)
            case UInt8(ascii: "r"): buffer.append(0x0D)
            case UInt8(ascii: "t"): buffer.append(0x09)
            case UInt8(ascii: "u"):
                var code = try readHex4()
                if (0xD800..<0xDC00).contains(code), pos + 1 < bytes.count,
                   bytes[pos] == UInt8(ascii: "\\"), bytes[pos + 1] == UInt8(ascii: "u") {
                    let save = pos
                    pos += 2
                    let low = try readHex4()
                    if (0xDC00..<0xE000).contains(low) {
                        code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                    } else {
                        pos = save                 // 不成对的代理项，下一个 \u 单独处理
                    }
                }
                let scalar = Unicode.Scalar(code) ?? "\u{FFFD}"
                buffer.append(contentsOf: Array(String(Character(scalar)).utf8))
            default:
                throw fail("无法识别的转义")
            }
        }
        throw fail("字符串没有结束")
    }

    mutating func readHex4() throws -> UInt32 {
        guard pos + 4 <= bytes.count else { throw fail("\\u 后面要有 4 位十六进制数") }
        var value: UInt32 = 0
        for _ in 0..<4 {
            let b = bytes[pos]
            let digit: UInt32
            switch b {
            case 0x30...0x39: digit = UInt32(b - 0x30)
            case 0x41...0x46: digit = UInt32(b - 0x41 + 10)
            case 0x61...0x66: digit = UInt32(b - 0x61 + 10)
            default: throw fail("\\u 后面要有 4 位十六进制数")
            }
            value = value * 16 + digit
            pos += 1
        }
        return value
    }

    mutating func parseNumber() throws -> JSON {
        let start = pos
        var isInteger = true
        if pos < bytes.count, bytes[pos] == UInt8(ascii: "-") {
            pos += 1
            if pos < bytes.count, bytes[pos] == UInt8(ascii: "I") {
                try expect("Infinity")
                return .double(-.infinity)
            }
        }
        let digitsStart = pos
        while pos < bytes.count, (0x30...0x39).contains(bytes[pos]) { pos += 1 }
        guard pos > digitsStart else { throw fail("无法识别的内容") }
        if bytes[digitsStart] == 0x30, pos - digitsStart > 1 { throw fail("数字不能以 0 开头") }
        if pos < bytes.count, bytes[pos] == UInt8(ascii: ".") {
            isInteger = false
            pos += 1
            let fracStart = pos
            while pos < bytes.count, (0x30...0x39).contains(bytes[pos]) { pos += 1 }
            guard pos > fracStart else { throw fail("小数点后面要有数字") }
        }
        if pos < bytes.count, bytes[pos] == UInt8(ascii: "e") || bytes[pos] == UInt8(ascii: "E") {
            isInteger = false
            pos += 1
            if pos < bytes.count, bytes[pos] == UInt8(ascii: "+") || bytes[pos] == UInt8(ascii: "-") { pos += 1 }
            let expStart = pos
            while pos < bytes.count, (0x30...0x39).contains(bytes[pos]) { pos += 1 }
            guard pos > expStart else { throw fail("指数部分要有数字") }
        }
        let text = String(decoding: UnsafeBufferPointer(rebasing: bytes[start..<pos]), as: UTF8.self)
        if isInteger, let v = Int(text) { return .int(v) }
        guard let v = Double(text) else { throw fail("无法识别的数字") }
        return .double(v)
    }
}

extension NSLocking {
    /// 在锁里做一件事（异步函数里不能直接调 lock / unlock，改用这个同步的小函数）
    @discardableResult
    func locked<T>(_ body: () throws -> T) rethrows -> T {
        lock()
        defer { unlock() }
        return try body()
    }
}
