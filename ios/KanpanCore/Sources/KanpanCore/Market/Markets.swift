import Foundation

/// 市场与代码规则：代码解析、交易规则（费用 / 手数 / T+1 / 涨跌停）、交易时段。对应 Python 版 stockagent/markets.py。
///
/// 统一代码格式（后缀式）：600519.SH  000001.SZ  920819.BJ  00700.HK  AAPL.US  BRK.B.US；
/// 指数：000300.SH  399001.SZ  HSI.HK  DJI.US
public enum Markets {
    public static let names: [String: String] = ["CN": "A股", "HK": "港股", "US": "美股"]
    public static let timeZoneNames: [String: String] = ["CN": "Asia/Shanghai", "HK": "Asia/Hong_Kong",
                                                         "US": "America/New_York"]
    public static let currency: [String: String] = ["CN": "CNY", "HK": "HKD", "US": "USD"]
    public static let all = ["CN", "HK", "US"]

    public static func timeZone(_ market: String) -> TimeZone {
        TimeZone(identifier: timeZoneNames[market] ?? "Asia/Shanghai")!
    }

    public static let cnTimeZone = timeZone("CN")

    static let usIndexCodes: Set<String> = ["DJI", "IXIC", "INX", "NDX", "SPX"]
    /// 腾讯美股代码里的交易所后缀（AAPL.OQ / BABA.N / SPY.AM / TCEHY.PS）
    static let tencentUSSuffix: Set<String> = ["OQ", "N", "AM", "PS"]
}

/// 无法识别的股票代码（接口回 400）。
public struct SymbolError: Error, CustomStringConvertible {
    public let message: String
    public init(_ message: String) { self.message = message }
    public var description: String { message }
}

public struct Symbol: Hashable, CustomStringConvertible {
    /// 600519 / 00700 / AAPL / BRK.B / HSI
    public let code: String
    /// SH SZ BJ HK US
    public let exchange: String

    public init(_ code: String, _ exchange: String) {
        self.code = code
        self.exchange = exchange
    }

    public var market: String { ["SH", "SZ", "BJ"].contains(exchange) ? "CN" : exchange }
    public var canonical: String { "\(code).\(exchange)" }
    public var description: String { canonical }

    /// 腾讯行情代码（美股不带交易所后缀，K 线接口要另外查）。
    public var tencent: String {
        switch market {
        case "CN": return exchange.lowercased() + code
        case "HK": return "hk" + code
        default: return "us" + code
        }
    }

    /// stock / etf / index
    public var kind: String {
        let c = code
        switch market {
        case "CN":
            if (exchange == "SH" && c.hasPrefix("000")) || (exchange == "SZ" && c.hasPrefix("399"))
                || (exchange == "BJ" && c.hasPrefix("899")) {
                return "index"
            }
            if (exchange == "SH" && c.hasPrefix("5")) || (exchange == "SZ" && c.hasPrefix("1")) { return "etf" }
            return "stock"
        case "HK":
            return Py.isDigit(c) ? "stock" : "index"
        default:
            return Markets.usIndexCodes.contains(c) ? "index" : "stock"
        }
    }

    // MARK: - 解析

    private static let reCNPrefix = RE("^(SH|SZ|BJ)(\\d{6})$")
    private static let reCNSuffix = RE("^(\\d{6})\\.(SH|SS|SZ|BJ)$")
    private static let reHKPrefix = RE("^HK(\\d{1,5}|[A-Z]{2,8})$")
    /// "HK" 后面跟字母的写法只认这几个恒生系列指数（恒生指数、国企指数、红筹指数、恒生科技指数）：
    /// HKIT（纳斯达克）、HKXCY 这类不带后缀的美股代码也是 HK 开头。别的港股指数用 XXX.HK 的写法。
    private static let hkPrefixIndexes: Set<String> = ["HSI", "HSCEI", "HSCCI", "HSTECH"]
    private static let reHKSuffix = RE("^(\\d{1,5}|[A-Z]{2,8})\\.HK$")
    private static let reUSTicker = RE("^[A-Z][A-Z0-9]{0,6}([.\\-][A-Z]{1,2})?$")
    private static let reTencentUS = RE("^us\\.?[A-Z]")

    /// 把各种常见写法解析成统一代码：600519 / sh600519 / 600519.SH / 00700 / 700.HK / hk00700 /
    /// AAPL / AAPL.US / usAAPL / AAPL.OQ / BRK.B。中文名称要先用搜索。
    public static func parse(_ text: String) throws -> Symbol {
        let raw = Py.strip(text)
        if raw.isEmpty { throw SymbolError("股票代码为空") }
        if raw.unicodeScalars.count > 20 {
            throw SymbolError("无法识别的代码：\(Py.prefix(raw, 20))…")
        }
        // 腾讯风格美股前缀：小写 us + 大写代码（区分 USB 这类真实代码）
        if reTencentUS.matches(raw) {
            var body = String(raw.dropFirst(2))
            while body.hasPrefix(".") { body.removeFirst() }
            return try usSymbol(body)
        }
        let s = raw.uppercased().replacingOccurrences(of: " ", with: "")
        if let m = reCNPrefix.groups(s) { return Symbol(m[2], m[1]) }
        if let m = reCNSuffix.groups(s) { return Symbol(m[1], m[2] == "SS" ? "SH" : m[2]) }
        var hk = reHKSuffix.groups(s)
        if hk == nil, let m = reHKPrefix.groups(s), Py.isDigit(m[1]) || hkPrefixIndexes.contains(m[1]) {
            hk = m                                         // 别的字母交给美股（HKIT 这类）
        }
        if let m = hk {
            let body = m[1]
            return Symbol(Py.isDigit(body) ? Py.zfill(body, 5) : body, "HK")
        }
        if s.hasSuffix(".US") { return try usSymbol(String(s.dropLast(3))) }
        if Py.isDigit(s) {
            let n = s.unicodeScalars.count
            if n == 6 { return Symbol(s, try cnExchange(s)) }
            if n <= 5 { return Symbol(Py.zfill(s, 5), "HK") }
            throw SymbolError("无法识别的代码：\(raw)")
        }
        return try usSymbol(s)
    }

    /// 按代码段推断 A 股交易所（纯 6 位数字时用）。
    static func cnExchange(_ code: String) throws -> String {
        let first = code.first.map(String.init) ?? ""
        if code.hasPrefix("92") || "48".contains(first) && !first.isEmpty { return "BJ" }
        if code.hasPrefix("399") || ("0123".contains(first) && !first.isEmpty) { return "SZ" }
        if code.hasPrefix("899") { return "BJ" }
        if "569".contains(first) && !first.isEmpty { return "SH" }
        throw SymbolError("无法判断 \(code) 属于哪个交易所")
    }

    static func usSymbol(_ text: String) throws -> Symbol {
        var body = text.uppercased()
        while body.hasPrefix(".") { body.removeFirst() }
        let parts = body.components(separatedBy: ".")
        // AAPL.OQ / BRK.B.N -> 去掉腾讯的交易所后缀；BRK.B 的 .B 是股份类别，保留
        if parts.count >= 2, Markets.tencentUSSuffix.contains(parts[parts.count - 1]) {
            body = parts.dropLast().joined(separator: ".")
        }
        guard reUSTicker.matches(body) else { throw SymbolError("无法识别的代码：\(body)（中文名称请先搜索）") }
        return Symbol(body, "US")
    }

    /// 腾讯代码（sh600519 / hk00700 / usAAPL.OQ）转统一代码。
    public static func fromTencent(_ code: String) throws -> Symbol {
        let c = Py.strip(code)
        let low = String(c.prefix(2)).lowercased()
        let rest = String(c.dropFirst(2))
        if ["sh", "sz", "bj"].contains(low), Py.isDigit(rest) { return Symbol(rest, low.uppercased()) }
        if low == "hk" {
            let body = rest.uppercased()
            return Symbol(Py.isDigit(body) ? Py.zfill(body, 5) : body, "HK")
        }
        if low == "us" { return try usSymbol(rest) }
        throw SymbolError("无法识别的腾讯代码：\(code)")
    }
}

// MARK: - 涨跌停

public enum PriceLimits {
    /// 创业板注册制改革：创业板股票和跟踪创业板指数的基金从这天起 ±20%
    public static let chinextReform = "2020-08-24"

    /// A 股涨跌幅限制比例；不适用返回 nil。没有识别 ST 和新股前 5 日。day 是 "YYYY-MM-DD"。
    /// （主板 ST 在 2026-07-06 以前是 5%，这天起和普通股票一样是 10%；所以只有更早的 ST 会被当成 10%。）
    ///
    /// ETF 光看代码分不全：深交所 159 开头的里，跟踪创业板、科创创业指数的是 20%，沪深 300、芯片、纳指这些是 10%
    /// （2026-12-03 行情里核对过）。所以 ETF 以行情里今天的幅度为准（etfTodayPct = 涨停价 ÷ 昨收 − 1，
    /// DataService 取了传进来）：超过 15% 的从创业板改革那天起按 20%、之前 10%，其余按 10%。没取到行情时按代码：
    /// 上交所 588 / 589 开头的是科创板 ETF，20%（2026-12-03 行情里这一段 153 只全是 ±20%），其余 10%。
    public static func pct(_ sym: Symbol, _ day: String, etfTodayPct: Double? = nil) -> Double? {
        guard sym.market == "CN", sym.kind != "index" else { return nil }
        let c = sym.code
        if sym.exchange == "BJ" { return 0.30 }
        if sym.kind == "etf", let today = etfTodayPct { return today > 0.15 && day >= chinextReform ? 0.20 : 0.10 }
        if c.hasPrefix("688") || c.hasPrefix("689") { return 0.20 }
        if sym.exchange == "SH" && (c.hasPrefix("588") || c.hasPrefix("589")) { return 0.20 }
        if c.hasPrefix("300") || c.hasPrefix("301") { return day >= chinextReform ? 0.20 : 0.10 }
        return 0.10
    }

    /// 四舍五入到分（交易所算涨跌停价的办法）。
    public static func roundPrice(_ x: Double, _ digits: Int = 2) -> Double {
        let k = pow(10.0, Double(digits))
        return ((x * k + 0.5 + 1e-9).rounded(.down)) / k
    }
}

// MARK: - 交易规则

public struct TradingRules: Equatable {
    public let market: String
    public let currency: String
    public let lotSize: Int                 // 每手股数（买入须为整数手）
    public let tPlus1: Bool                 // 当日买入次日才能卖
    public let commissionRate: Double       // 佣金比例（双向）
    public let minCommission: Double        // 每笔最低佣金
    public let commissionPerShare: Double   // 按股计佣（美股常见）
    public let stampDutyBuy: Double
    public let stampDutySell: Double
    public let otherFeeRate: Double         // 过户费、交易征费等（双向）
    public let periodsPerYear: Int          // 年化用的交易日数
    public let hasPriceLimit: Bool

    public func describe() -> String {
        var parts = ["\(lotSize)股/手", tPlus1 ? "T+1" : "T+0"]
        if commissionRate != 0 {
            parts.append("佣金\(Py.general(commissionRate * 1e4))‱(最低\(Py.general(minCommission)))")
        }
        if commissionPerShare != 0 {
            parts.append("佣金\(Py.general(commissionPerShare))/股(最低\(Py.general(minCommission)))")
        }
        if stampDutySell != 0 || stampDutyBuy != 0 {
            if stampDutyBuy == stampDutySell {
                parts.append("印花税双向\(Py.general(stampDutySell * 100))%")
            } else {
                parts.append("印花税卖出\(Py.general(stampDutySell * 100))%")
            }
        }
        if otherFeeRate != 0 { parts.append("其他规费\(Py.general(otherFeeRate * 1e4))‱") }
        if hasPriceLimit { parts.append("涨跌停无法成交") }
        return parts.joined(separator: "，")
    }

    /// 和 Python 版 dataclass 的字段名一样（给对照和结果记录用）。
    public var json: JSON {
        ["market": .string(market), "currency": .string(currency), "lot_size": .int(lotSize), "t_plus_1": .bool(tPlus1),
         "commission_rate": .double(commissionRate), "min_commission": .double(minCommission),
         "commission_per_share": .double(commissionPerShare), "stamp_duty_buy": .double(stampDutyBuy),
         "stamp_duty_sell": .double(stampDutySell), "other_fee_rate": .double(otherFeeRate),
         "periods_per_year": .int(periodsPerYear), "has_price_limit": .bool(hasPriceLimit)]
    }

    /// 各市场默认交易规则（按当前规则回溯全部历史；回测参数里可以改）。
    public static func defaults(_ sym: Symbol, lotSize: Int? = nil) -> TradingRules {
        switch sym.market {
        case "CN":
            let etf = sym.kind == "etf"
            return TradingRules(market: "CN", currency: "CNY", lotSize: lotSize ?? 100, tPlus1: true,
                                commissionRate: 0.00025, minCommission: 5.0, commissionPerShare: 0.0,
                                stampDutyBuy: 0.0, stampDutySell: etf ? 0.0 : 0.0005, otherFeeRate: etf ? 0.0 : 0.00001,
                                periodsPerYear: 244, hasPriceLimit: true)
        case "HK":
            return TradingRules(market: "HK", currency: "HKD", lotSize: lotSize ?? 100, tPlus1: false,
                                commissionRate: 0.0003, minCommission: 3.0, commissionPerShare: 0.0,
                                stampDutyBuy: 0.001, stampDutySell: 0.001, otherFeeRate: 0.000105,
                                periodsPerYear: 246, hasPriceLimit: false)
        default:
            return TradingRules(market: "US", currency: "USD", lotSize: lotSize ?? 1, tPlus1: false,
                                commissionRate: 0.0, minCommission: 1.0, commissionPerShare: 0.005,
                                stampDutyBuy: 0.0, stampDutySell: 0.0, otherFeeRate: 0.0,
                                periodsPerYear: 252, hasPriceLimit: false)
        }
    }
}

// MARK: - 交易时段

public enum MarketHours {
    /// 每个市场的交易时段（当地时间，从零点起的秒数）
    static let sessions: [String: [(Double, Double)]] = [
        "CN": [(9.5 * 3600, 11.5 * 3600), (13 * 3600, 15 * 3600)],
        "HK": [(9.5 * 3600, 12 * 3600), (13 * 3600, 16 * 3600)],
        "US": [(9.5 * 3600, 16 * 3600)],
    ]

    /// 按当地时间粗略判断交易状态（不识别节假日，以行情时间戳为准）。和 Python 版 market_status 的字段一样。
    public static func status(_ market: String, now: Date) -> JSON {
        let local = LocalTime(now, Markets.timeZone(market))
        let t = local.secondsOfDay
        let list = sessions[market] ?? []
        let phase: String
        let open: Bool
        if local.weekday >= 5 {
            (phase, open) = ("周末休市", false)
        } else if t < list[0].0 {
            (phase, open) = ("未开盘", false)
        } else if t >= list[list.count - 1].1 {
            (phase, open) = ("已收盘", false)
        } else if list.contains(where: { $0.0 <= t && t < $0.1 }) {
            (phase, open) = ("交易中", true)
        } else {
            (phase, open) = ("午间休市", false)
        }
        return ["market": .string(market), "name": .string(Markets.names[market] ?? market), "is_open": .bool(open),
                "phase": .string(phase), "local_time": .string(local.format("%Y-%m-%d %H:%M")),
                "timezone": .string(Markets.timeZoneNames[market] ?? "")]
    }

    public static func isOpen(_ market: String, now: Date) -> Bool {
        status(market, now: now)["is_open"]?.boolValue ?? false
    }

    /// 收盘以后，今天这根日 K 要到几点才算定下来（当地时间，从零点起的秒数）。Python 版 DAY_BAR_FINAL，2026-12-03 查过的依据：
    /// - A 股：14:57~15:00 收盘集合竞价，收盘价 15:00 就定了；但 2026-07-06 起全部 A 股和沪深 ETF 都有 15:05~15:30 的
    ///   盘后固定价格交易（按收盘价成交，成交量、成交额会加进当天），等它结束，再留 5 分钟给数据源。
    /// - 港股：16:00 起是收市竞价，16:08~16:10 之间随机收市，收盘价这时才定；再留 10 分钟。
    /// - 美股：16:00 收盘竞价定出收盘价；没查到数据源什么时候更新完，留 20 分钟。
    /// 不识别节假日（那天没有当天这根，无所谓）；港股半日市 12:10 就收市了，这里也按 16:20 算，只是多等一会儿。
    static let dayBarFinal: [String: Double] = ["CN": 15 * 3600 + 35 * 60, "HK": 16 * 3600 + 20 * 60, "US": 16 * 3600 + 20 * 60]

    /// 当地今天这根日 K 是不是已经定下来了（收盘后再过一段，见 dayBarFinal）。周末没有当天这根，返回 false。
    public static func isDayBarFinal(_ market: String, now: Date) -> Bool {
        let local = LocalTime(now, Markets.timeZone(market))
        return local.weekday < 5 && local.secondsOfDay >= (dayBarFinal[market] ?? 0)
    }

    /// 今天的数还没定下来：开盘以后、dayBarFinal 之前，含午休（午休时拿到的是上午的数，下午还会变）。
    /// 开盘前、周末拿到的是上一个交易日定下来的数，返回 false。选股结果"还会变"的提示用它；
    /// 缓存时间看的是"此刻是不是正在变"（pricesMoving），午休时不变，两件事不一样。Python 版 day_bar_pending。
    public static func dayBarPending(_ market: String, now: Date) -> Bool {
        let local = LocalTime(now, Markets.timeZone(market))
        guard local.weekday < 5, let first = sessions[market]?.first else { return false }
        return first.0 <= local.secondsOfDay && local.secondsOfDay < (dayBarFinal[market] ?? 0)
    }

    /// 数据还在变：交易时段，或者已经收盘、但今天的收盘价和成交量还没定下来（收市竞价、盘后交易、数据源更新）。
    public static func pricesMoving(_ market: String, now: Date) -> Bool {
        let st = status(market, now: now)
        return st["is_open"]?.boolValue == true || (st["phase"]?.stringValue == "已收盘" && !isDayBarFinal(market, now: now))
    }

    public static func anyOpen(_ markets: [String] = Markets.all, now: Date) -> Bool {
        markets.contains { isOpen($0, now: now) }
    }

    /// 休市时距离今天下一段交易开始还有多少秒；今天不再开盘（已收盘、周末）或正在交易时返回 nil。不识别节假日。
    /// （Python 版 seconds_to_next_session；按当地的钟点算，和它对同一时区的两个时刻相减一样）
    public static func secondsToNextSession(_ market: String, now: Date) -> Double? {
        let local = LocalTime(now, Markets.timeZone(market))
        if local.weekday >= 5 { return nil }
        let t = local.secondsOfDay
        for (start, end) in sessions[market] ?? [] {
            if t < start { return start - t }
            if t < end { return nil }
        }
        return nil
    }
}
