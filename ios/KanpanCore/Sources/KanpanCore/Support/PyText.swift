import Foundation

/// Python 字符串函数的同款（按 Unicode 码位算，和 Python 一样）。
public extension Py {
    /// str.strip()：去掉两头的空白（含全角空格）。
    static func strip(_ s: String) -> String {
        let scalars = s.unicodeScalars
        var start = scalars.startIndex, end = scalars.endIndex
        while start < end, isSpace(scalars[start]) { start = scalars.index(after: start) }
        while end > start, isSpace(scalars[scalars.index(before: end)]) { end = scalars.index(before: end) }
        return String(scalars[start..<end])
    }

    /// str.isspace() 认的空白
    static func isSpace(_ c: Unicode.Scalar) -> Bool {
        switch c.value {
        case 0x09...0x0D, 0x1C...0x20, 0x85, 0xA0, 0x1680, 0x2000...0x200A, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000:
            return true
        default:
            return false
        }
    }

    /// str.isdigit()：非空，每个字符都是数字（含全角数字等 Unicode 数字）。
    static func isDigit(_ s: String) -> Bool {
        !s.isEmpty && s.unicodeScalars.allSatisfy {
            $0.properties.numericType == .decimal || $0.properties.numericType == .digit
        }
    }

    /// str.zfill(n)
    static func zfill(_ s: String, _ width: Int) -> String {
        let n = s.unicodeScalars.count
        guard n < width else { return s }
        let pad = String(repeating: "0", count: width - n)
        if let first = s.unicodeScalars.first, first == "+" || first == "-" {
            return String(first) + pad + String(s.unicodeScalars.dropFirst())
        }
        return pad + s
    }

    /// s[:n]（按码位）
    static func prefix(_ s: String, _ n: Int) -> String {
        String(String.UnicodeScalarView(s.unicodeScalars.prefix(Swift.max(0, n))))
    }

    /// len(s)（按码位）
    static func len(_ s: String) -> Int { s.unicodeScalars.count }
}

/// NSRegularExpression 的简单包装。写法和 Python 的 re 基本一样（\d 认的是 Unicode 数字，两边相同）。
public struct RE {
    public let regex: NSRegularExpression

    public init(_ pattern: String, _ options: NSRegularExpression.Options = []) {
        regex = try! NSRegularExpression(pattern: pattern, options: options)
    }

    private func range(_ s: String) -> NSRange { NSRange(s.startIndex..<s.endIndex, in: s) }

    /// 整个字符串匹配（re.match + $，或 fullmatch）——用于带 ^…$ 的模式；不带也只看开头。
    public func matches(_ s: String) -> Bool {
        regex.firstMatch(in: s, options: [.anchored], range: range(s)) != nil
    }

    /// 从开头匹配，返回各组（第 0 组是整体；没匹配上的组是空字符串）。
    public func groups(_ s: String) -> [String]? {
        guard let m = regex.firstMatch(in: s, options: [.anchored], range: range(s)) else { return nil }
        return (0..<m.numberOfRanges).map { i in
            let r = m.range(at: i)
            guard r.location != NSNotFound, let rr = Range(r, in: s) else { return "" }
            return String(s[rr])
        }
    }

    /// re.search：任意位置的第一个匹配的各组。
    public func search(_ s: String) -> [String]? {
        guard let m = regex.firstMatch(in: s, options: [], range: range(s)) else { return nil }
        return (0..<m.numberOfRanges).map { i in
            let r = m.range(at: i)
            guard r.location != NSNotFound, let rr = Range(r, in: s) else { return "" }
            return String(s[rr])
        }
    }

    /// re.findall：每个匹配的各组（不含第 0 组；没有分组时是整体）。
    public func findAll(_ s: String) -> [[String]] {
        regex.matches(in: s, options: [], range: range(s)).map { m in
            let indices = m.numberOfRanges > 1 ? Array(1..<m.numberOfRanges) : [0]
            return indices.map { i in
                let r = m.range(at: i)
                guard r.location != NSNotFound, let rr = Range(r, in: s) else { return "" }
                return String(s[rr])
            }
        }
    }

    /// re.sub
    public func sub(_ template: String, _ s: String) -> String {
        regex.stringByReplacingMatches(in: s, options: [], range: range(s), withTemplate: template)
    }
}

/// 某个时区里的当地时间（年月日、星期、时分秒）。星期一是 0，和 Python 的 weekday() 一样。
public struct LocalTime {
    public let year: Int, month: Int, day: Int, hour: Int, minute: Int, second: Int
    public let nanosecond: Int
    public let weekday: Int
    public let utcOffsetSeconds: Int

    public init(_ date: Date, _ zone: TimeZone) {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let c = calendar.dateComponents([.year, .month, .day, .hour, .minute, .second, .nanosecond, .weekday], from: date)
        year = c.year!; month = c.month!; day = c.day!
        hour = c.hour!; minute = c.minute!; second = c.second!; nanosecond = c.nanosecond ?? 0
        weekday = (c.weekday! + 5) % 7                  // Calendar：星期日是 1
        utcOffsetSeconds = zone.secondsFromGMT(for: date)
    }

    public var secondsOfDay: Double {
        Double(hour * 3600 + minute * 60 + second) + Double(nanosecond) / 1e9
    }

    public var date: Day { Day(year: year, month: month, day: day) }

    /// strftime 的常用几项：%Y %m %d %H %M %S
    public func format(_ pattern: String) -> String {
        pattern.replacingOccurrences(of: "%Y", with: String(format: "%04d", year))
            .replacingOccurrences(of: "%m", with: String(format: "%02d", month))
            .replacingOccurrences(of: "%d", with: String(format: "%02d", day))
            .replacingOccurrences(of: "%H", with: String(format: "%02d", hour))
            .replacingOccurrences(of: "%M", with: String(format: "%02d", minute))
            .replacingOccurrences(of: "%S", with: String(format: "%02d", second))
    }

    /// datetime.isoformat(timespec="seconds")：2026-12-01T16:14:28+08:00
    public var isoSeconds: String {
        let off = utcOffsetSeconds
        let sign = off < 0 ? "-" : "+"
        let a = abs(off)
        return format("%Y-%m-%dT%H:%M:%S") + String(format: "%@%02d:%02d", sign, a / 3600, (a % 3600) / 60)
    }
}

/// 公历日期（没有时区）。日期在接口里都写成 YYYY-MM-DD，按字符串比大小就是按时间先后。
public struct Day: Comparable, Hashable, CustomStringConvertible {
    /// 距 1970-01-01 的天数
    public let ordinal: Int

    public init(ordinal: Int) { self.ordinal = ordinal }

    public init(year: Int, month: Int, day: Int) {
        // 按 Howard Hinnant 的 days_from_civil
        let y = month <= 2 ? year - 1 : year
        let era = (y >= 0 ? y : y - 399) / 400
        let yoe = y - era * 400
        let mp = (month + 9) % 12
        let doy = (153 * mp + 2) / 5 + day - 1
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy
        ordinal = era * 146097 + doe - 719468
    }

    /// 读 "YYYY-MM-DD"（只看前 10 个字符）
    public init?(iso: String) {
        let parts = iso.prefix(10).split(separator: "-")
        guard parts.count == 3, let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]),
              (1...12).contains(m), (1...31).contains(d) else { return nil }
        self.init(year: y, month: m, day: d)
    }

    public var components: (year: Int, month: Int, day: Int) {
        let z = ordinal + 719468
        let era = (z >= 0 ? z : z - 146096) / 146097
        let doe = z - era * 146097
        let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365
        let y = yoe + era * 400
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100)
        let mp = (5 * doy + 2) / 153
        let d = doy - (153 * mp + 2) / 5 + 1
        let m = mp < 10 ? mp + 3 : mp - 9
        return (m <= 2 ? y + 1 : y, m, d)
    }

    public var year: Int { components.year }
    public var month: Int { components.month }

    /// 星期一是 0
    public var weekday: Int { ((ordinal % 7) + 7 + 3) % 7 }

    public var iso: String {
        let c = components
        return String(format: "%04d-%02d-%02d", c.year, c.month, c.day)
    }

    public var description: String { iso }

    /// ISO 周（年，第几周），和 Python 的 isocalendar() 一样
    public var isoWeek: (year: Int, week: Int) {
        let thursday = Day(ordinal: ordinal - weekday + 3)      // 本周的星期四决定属于哪一年
        let y = thursday.year
        let jan1 = Day(year: y, month: 1, day: 1)
        return (y, (thursday.ordinal - jan1.ordinal) / 7 + 1)
    }

    public static func + (d: Day, n: Int) -> Day { Day(ordinal: d.ordinal + n) }
    public static func - (d: Day, n: Int) -> Day { Day(ordinal: d.ordinal - n) }
    public static func - (a: Day, b: Day) -> Int { a.ordinal - b.ordinal }
    public static func < (a: Day, b: Day) -> Bool { a.ordinal < b.ordinal }

    /// 某个时区里「今天」
    public static func today(_ now: Date, _ zone: TimeZone) -> Day { LocalTime(now, zone).date }
}
