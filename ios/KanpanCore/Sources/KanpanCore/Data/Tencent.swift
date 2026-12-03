import Foundation

/// 腾讯财经数据源：实时行情、K 线（未复权 + 前复权）、代码搜索、个股新闻、分时。对应 Python 版 data/tencent.py。
/// 三个市场共用同一套接口，代码格式 sh600519 / hk00700 / usAAPL(.OQ)。
public final class Tencent {
    static let quoteURL = "https://qt.gtimg.cn/q="
    static let klineBase = "https://web.ifzq.gtimg.cn/appstock/app/"
    static let searchURL = "https://proxy.finance.qq.com/cgi/cgi-bin/smartbox/search"
    static let searchURLLegacy = "https://smartbox.gtimg.cn/s3/"
    static let newsURL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/news/info/search"
    static let minuteURL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"

    static let rawPage = 2000                                   // 未复权接口单页上限
    static let qfqPage = ["CN": 800, "HK": 640, "US": 800]
    static let qfqPath = ["CN": "fqkline/get", "HK": "hkfqkline/get", "US": "usfqkline/get"]

    let http: DataHTTP
    /// 美股 K 线要带交易所后缀的完整代码（AAPL -> AAPL.OQ），从行情接口学到后记下
    let usFullCode = LockedDictionary<String, String>()

    init(http: DataHTTP) { self.http = http }

    // MARK: - 行情

    private static let reQuote = RE("v_([^=]+)=\"([^\"]*)\"")

    /// 批量实时行情，返回 [统一代码: 行情]（按数据源返回的顺序）；查不到的代码不在结果里。
    func quotes(_ symbols: [Symbol]) async throws -> [(String, JSONObject)] {
        var out: [(String, JSONObject)] = []
        guard !symbols.isEmpty else { return out }
        let codes = symbols.map(\.tencent)
        for start in stride(from: 0, to: codes.count, by: 60) {
            let chunk = codes[start..<min(start + 60, codes.count)]
            let resp = try await http.get(Self.quoteURL + chunk.joined(separator: ","))
            for groups in Self.reQuote.findAll(resp.text(encoding: "gbk")) {
                if let q = parseQuote(groups[0], groups[1]) {
                    let symbol = q["symbol"]!.stringValue!
                    if let i = out.firstIndex(where: { $0.0 == symbol }) { out[i].1 = q } else { out.append((symbol, q)) }
                }
            }
        }
        return out
    }

    static func number(_ fields: [String], _ i: Int) -> Double? {
        guard i < fields.count else { return nil }
        let v = fields[i]
        if v == "" || v == "-" || v == "--" { return nil }
        return Py.float(v)
    }

    /// 行情里的 0 通常表示「无数据」（如指数的市盈率）
    static func nonZero(_ v: Double?) -> Double? {
        guard let v, v != 0 else { return nil }
        return v
    }

    private static let reTimeCN = RE("^(\\d{4})(\\d{2})(\\d{2})(\\d{2})(\\d{2})(\\d{2})$")
    private static let reTimeHK = RE("^(\\d{4})/(\\d{1,2})/(\\d{1,2}) (\\d{1,2}):(\\d{1,2}):(\\d{1,2})$")
    private static let reTimeUS = RE("^(\\d{4})-(\\d{1,2})-(\\d{1,2}) (\\d{1,2}):(\\d{1,2}):(\\d{1,2})$")

    /// 行情时间统一成带时区的 ISO 字符串。
    static func parseTime(_ market: String, _ text: String) -> String? {
        let t = Py.strip(text)
        guard !t.isEmpty else { return nil }
        let pattern: RE
        let source: String
        switch market {
        case "CN":
            pattern = reTimeCN
            source = Py.prefix(t, 14)
        case "HK":
            pattern = reTimeHK
            source = t
        default:
            pattern = reTimeUS
            source = t
        }
        guard let g = pattern.groups(source) else { return nil }
        let n = g.dropFirst().map { Int($0) ?? -1 }
        guard (1...12).contains(n[1]), (1...31).contains(n[2]), (0...23).contains(n[3]), (0...59).contains(n[4]),
              (0...61).contains(n[5]) else { return nil }
        return wallClockISO(n[0], n[1], n[2], n[3], n[4], n[5], Markets.timeZone(market))
    }

    /// 某时区的当地时间写成 ISO 格式并带上当时的时差（和 Python 的 datetime(..., tzinfo=ZoneInfo).isoformat() 一样）。
    static func wallClockISO(_ y: Int, _ mo: Int, _ d: Int, _ h: Int, _ mi: Int, _ s: Int, _ zone: TimeZone) -> String? {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        guard let date = calendar.date(from: DateComponents(year: y, month: mo, day: d, hour: h, minute: mi, second: s))
        else { return nil }
        let off = zone.secondsFromGMT(for: date)
        let a = abs(off)
        return String(format: "%04d-%02d-%02dT%02d:%02d:%02d%@%02d:%02d", y, mo, d, h, mi, s, off < 0 ? "-" : "+",
                      a / 3600, (a % 3600) / 60)
    }

    /// 行情、日 K、分时里的成交量换成"股"要乘的数。
    ///
    /// A 股多数是"手"（×100），科创板（688 / 689）本来就是"股"：2026-12-03 拿新浪的日线（2022-09 起逐日）
    /// 和周线（上市起逐周）核对过金山办公、中芯国际、九号公司、天合光能，上市以来一直是股，当天的行情和分时也是
    /// （成交额 ÷ 成交量 ≈ 价格）。港股、美股是股。排行榜接口另算：科创板在那里也是手（见 parseRankRow）。
    static func volumeMult(_ sym: Symbol) -> Double {
        guard sym.market == "CN" else { return 1.0 }
        return sym.code.hasPrefix("688") || sym.code.hasPrefix("689") ? 1.0 : 100.0
    }

    func parseQuote(_ variable: String, _ body: String) -> JSONObject? {
        let f = body.components(separatedBy: "~")
        guard f.count >= 40 else { return nil }
        let prefix = String(variable.prefix(2)).lowercased()
        let sym: Symbol
        do {
            switch prefix {
            case "sh", "sz", "bj":
                sym = Symbol(f[2], prefix.uppercased())
            case "hk":
                let code = f[2].uppercased()
                sym = Symbol(Py.isDigit(code) ? Py.zfill(code, 5) : code, "HK")
            case "us":
                sym = try Symbol.fromTencent("us" + f[2])
                usFullCode[sym.code] = f[2]
            default:
                return nil
            }
        } catch {
            return nil
        }
        func num(_ i: Int) -> Double? { Self.number(f, i) }
        func nz(_ i: Int) -> Double? { Self.nonZero(num(i)) }
        func big(_ i: Int) -> Double? {                      // (_f(f, i) or 0) * 1e8 or None
            let v = (num(i) ?? 0) * 1e8
            return v != 0 ? v : nil
        }
        let market = sym.market
        var q: JSONObject = [
            "symbol": .string(sym.canonical), "name": .string(f[1]), "market": .string(market), "kind": .string(sym.kind),
            "price": JSON(num(3)), "prev_close": JSON(num(4)), "open": JSON(nz(5)), "high": JSON(nz(33)),
            "low": JSON(nz(34)), "change": JSON(num(31)), "change_pct": JSON(num(32)),
            "time": JSON(Self.parseTime(market, f[30])), "amplitude_pct": JSON(nz(43)),
        ]
        if market == "CN" {
            let vol = num(36), amt = num(37)
            let lu = num(47), ld = num(48)
            q["currency"] = "CNY"
            q["volume"] = JSON(vol.map { $0 * Self.volumeMult(sym) })   // 统一成股（科创板本来就是股）
            q["amount"] = JSON(amt.map { $0 * 1e4 })                // 万元 -> 元
            q["turnover_pct"] = JSON(nz(38))
            q["pe_ttm"] = JSON(nz(39))
            q["pb"] = JSON(nz(46))
            q["market_cap"] = JSON(big(45))
            q["float_market_cap"] = JSON(big(44))
            q["limit_up"] = JSON((lu ?? 0) > 0 ? lu : nil)
            q["limit_down"] = JSON((ld ?? 0) > 0 ? ld : nil)
            q["volume_ratio"] = JSON(nz(49))
            q["high_52w"] = JSON(nz(67))
            q["low_52w"] = JSON(nz(68))
            q["lot_size"] = 100
        } else if market == "HK" {
            let lot = num(60)
            q["currency"] = "HKD"
            q["name_en"] = JSON(f.count > 46 ? f[46] : nil)
            q["volume"] = JSON(num(36))
            q["amount"] = JSON(num(37))
            q["pe_ttm"] = JSON(nz(39))
            q["pb"] = JSON(nz(58))
            q["dividend_yield_pct"] = JSON(nz(47))
            q["market_cap"] = JSON(big(45))
            q["float_market_cap"] = JSON(big(44))
            q["high_52w"] = JSON(nz(48))
            q["low_52w"] = JSON(nz(49))
            q["lot_size"] = JSON(lot.flatMap { $0 != 0 && $0.isFinite ? Int($0) : nil })
        } else {
            q["currency"] = .string(f[35].isEmpty ? "USD" : f[35])
            q["name_en"] = JSON(f.count > 46 ? f[46] : nil)
            q["volume"] = JSON(num(36))
            q["amount"] = JSON(num(37))
            q["turnover_pct"] = JSON(nz(38))
            q["pe_ttm"] = JSON(nz(39))
            q["pb"] = JSON(nz(51))
            q["market_cap"] = JSON(big(45))
            q["float_market_cap"] = JSON(big(44))
            q["high_52w"] = JSON(nz(48))
            q["low_52w"] = JSON(nz(49))
            q["lot_size"] = 1
        }
        return q
    }

    // MARK: - K 线

    func klineCode(_ sym: Symbol) async throws -> String {
        guard sym.market == "US" else { return sym.tencent }
        if let full = usFullCode[sym.code] { return "us" + full }
        _ = try await quotes([sym])
        guard let full = usFullCode[sym.code] else { throw DataError("找不到美股代码 \(sym.code)，请确认代码是否正确") }
        return "us" + full
    }

    static func decimals(_ text: String) -> Int {
        guard let dot = text.firstIndex(of: ".") else { return 0 }
        return text[text.index(after: dot)...].split(separator: ".", omittingEmptySubsequences: false).first.map { $0.count } ?? 0
    }

    private func klinePage(_ path: String, _ code: String, _ end: Day?, _ count: Int, _ fq: String?) async throws -> [JSON] {
        var parts = [code, "day", "", end?.iso ?? "", String(count)]
        if let fq { parts.append(fq) }
        let data = try await http.getJSON(Self.klineBase + path, params: [("param", parts.joined(separator: ","))], timeout: 7)
        guard case let .object(obj) = data, obj["code"] == .int(0) || obj["code"] == .string("0") else {
            let msg: String
            if case let .object(obj) = data { msg = Py.str(obj["msg"] ?? .null) } else { msg = Py.str(data) }
            throw DataError("腾讯 K 线接口返回错误：\(msg)")
        }
        guard case let .object(payload)? = obj["data"], !payload.isEmpty else { return [] }
        var node = payload[code]
        if node == nil || Py.falsy(node!) { node = payload.values.first }
        guard case let .object(nodeObj)? = node else { return [] }
        for key in ["qfqday", "day"] {
            if case let .array(rows)? = nodeObj[key], !rows.isEmpty { return rows }
        }
        return []
    }

    /// 从今天往前翻页，直到覆盖 start 或没有更早的数据。返回 (行, 是否已到最早一根)。
    func collect(_ path: String, _ code: String, _ start: Day, _ page: Int, _ fq: String?) async throws -> ([[JSON]], Bool) {
        var rows: [[JSON]] = []
        var cursor: Day?
        var exhausted = false
        for _ in 0..<12 {                         // 最多 12 页，日线约可回溯 25~90 年
            var pageRows = try await klinePage(path, code, cursor, page, fq)
                .compactMap { row -> [JSON]? in
                    guard case let .array(items) = row, items.count >= 6 else { return nil }
                    return items
                }
            if pageRows.isEmpty {
                exhausted = true
                break
            }
            guard let firstText = pageRows[0][0].stringValue, let first = Day(iso: firstText) else {
                throw DataError("腾讯 K 线接口返回的日期无法识别")
            }
            let fullPage = pageRows.count >= page - 5
            if let oldest = rows.first?[0].stringValue {
                pageRows = pageRows.filter { ($0[0].stringValue ?? "") < oldest }
            }
            rows = pageRows + rows
            if !fullPage {
                exhausted = true
                break
            }
            if first <= start { break }
            cursor = first - 1
        }
        return (rows, exhausted)
    }

    /// 取 start 至今的日线：未复权 OHLCV + 数据源前复权 OHLC + 除权除息标注。volume 统一为「股」。
    /// vendor 为数据源自己的前复权价（加减法口径），只用来推导复权因子。
    struct DailyBars {
        var dates: [String] = []
        var raw: [[Double]] = []                 // 开高低收
        var vendor: [[Double]?]?
        var volume: [Double] = []
        var events: [String: String] = [:]
        var vendorDecimals = 3
        var vendorError: String?
        var exhausted = false
    }

    func dailyBars(_ sym: Symbol, start: Day) async throws -> DailyBars {
        let code = try await klineCode(sym)
        var (rawRows, exhausted) = try await collect("kline/kline", code, start, Self.rawPage, nil)
        if rawRows.isEmpty { throw DataError("没有取到 \(sym.canonical) 的 K 线数据") }
        // 一页就是 8 年，通常远多于需要的；裁掉 start 之前的，后面的复权价也就不用多取
        let wanted = rawRows.filter { ($0[0].stringValue ?? "") >= start.iso }
        if !wanted.isEmpty && wanted.count < rawRows.count {
            rawRows = wanted
            exhausted = false
        }
        let volMult = Self.volumeMult(sym)
        var bars = DailyBars()
        bars.exhausted = exhausted
        for r in rawRows {
            guard let o = Py.float(r[1]), let c = Py.float(r[2]), let h = Py.float(r[3]), let l = Py.float(r[4]),
                  let v0 = Py.float(r[5]) else { continue }
            let v = v0 * volMult
            if Py.min([o, c, h, l]) <= 0 { continue }
            let day = r[0].stringValue ?? Py.str(r[0])
            bars.dates.append(day)
            bars.raw.append([o, h, l, c])
            bars.volume.append(v)
            if r.count > 6, case let .object(info) = r[6] {
                let text = Self.actionText(info)
                if !text.isEmpty { bars.events[day] = text }
            }
        }
        if sym.kind != "index" && !bars.dates.isEmpty {
            var fqRows: [[JSON]] = []
            do {
                (fqRows, _) = try await collect(Self.qfqPath[sym.market]!, code, Day(iso: bars.dates[0])!,
                                                Self.qfqPage[sym.market]!, "qfq")
            } catch let error as DataError {
                fqRows = []
                bars.vendorError = error.message      // 临时故障：上层据此缩短缓存时间，稍后重试
            }
            var fqMap: [String: [Double]] = [:]
            for r in fqRows {
                guard let o = Py.float(r[1]), let h = Py.float(r[3]), let l = Py.float(r[4]), let c = Py.float(r[2]),
                      let d = r[0].stringValue else { continue }
                fqMap[d] = [o, h, l, c]
            }
            if let last = fqRows.last {
                bars.vendorDecimals = last[1...4].map { Self.decimals(Py.str($0)) }.max() ?? 0
            }
            if !fqMap.isEmpty { bars.vendor = bars.dates.map { fqMap[$0] } }
        }
        return bars
    }

    /// 日 K 上的除权标注里算数的几项：分红送转、拆股合股、配股；回购（HGcontent）不改价格，不算
    static let actionKeys = ["FHcontent", "hgcgContent", "ggContent"]

    static func actionText(_ info: JSONObject) -> String {
        Py.strip(actionKeys.map { key -> String in
            let value = info[key] ?? .null
            return Py.strip(Py.falsy(value) ? "" : Py.str(value))
        }.joined(separator: " "))
    }

    /// start 以后（不含 start 那天）不复权日 K 上标注的除权除息：分红、送转、拆股合股、配股。对应 Python 版
    /// tencent.corporate_actions。
    ///
    /// 只用不复权的 K 线接口（复权接口取得密了会被封，这个不会），取一页，页长按需要的天数算（自然日数不会少于交易日数）；
    /// today 是本机的日期（Python 版用 date.today()）。标注的样子：A 股「10派25.2元转8股」，港股「末期息1.2港元」
    /// 「每1股拆分成5股」，美股「每股分配0.01美元」。
    func corporateActions(_ sym: Symbol, start: Day, today: Day) async throws -> [JSONObject] {
        let count = min(Self.rawPage, max(10, (today - start) + 10))
        let rows = try await klinePage("kline/kline", try await klineCode(sym), nil, count, nil)
        var out: [JSONObject] = []
        for row in rows {
            guard case let .array(r) = row, r.count > 6, case let .object(info) = r[6] else { continue }
            let day = Py.str(r[0])
            guard day > start.iso else { continue }
            let text = Self.actionText(info)
            if !text.isEmpty { out.append(["date": .string(day), "text": .string(text)]) }
        }
        return out
    }

    // MARK: - 搜索

    static func kindFromType(_ t: String) -> String? {
        let u = t.uppercased()
        if u.hasPrefix("ZS") { return "index" }
        if u.contains("ETF") || u.contains("LOF") || u.hasPrefix("FJ") { return "etf" }
        if u.hasPrefix("GP") { return "stock" }
        return nil
    }

    private static let reHint = RE("v_hint=\"(.*)\"")

    /// 按名称 / 代码 / 拼音搜索股票、ETF、指数（三个市场）。
    func search(_ text: String, limit: Int = 10) async throws -> [JSONObject] {
        let query = Py.strip(text)
        guard !query.isEmpty else { return [] }
        var items: [(String, String, String)] = []           // (腾讯代码, 名称, 类型)
        var firstError: DataError?
        do {                                                 // 老接口响应快而稳定，优先用
            let resp = try await http.get(Self.searchURLLegacy, params: [("v", "2"), ("q", query), ("t", "all"), ("c", "1")],
                                          timeout: 4, retries: 0)
            var hint = Self.reHint.search(resp.text())?[1] ?? ""
            if hint.contains("\\u"), let decoded = try? JSON.parse("\"" + hint + "\"").stringValue {
                hint = decoded
            }
            for part in hint.components(separatedBy: "^") {
                let seg = part.components(separatedBy: "~")
                if seg.count >= 5, ["sh", "sz", "bj", "hk", "us"].contains(seg[0]) {
                    items.append((seg[0] + seg[1], seg[2], seg[4]))
                }
            }
        } catch let error as DataError {
            firstError = error
        }
        if !items.contains(where: { Self.kindFromType($0.2) != nil }) {
            do {
                let data = try await http.getJSON(Self.searchURL, params: [("stockFlag", "1"), ("fundFlag", "0"),
                                                                            ("app", "official_website"), ("query", query)],
                                                  timeout: 3.5, retries: 0)  // 这个接口偶尔很慢，不值得久等
                if case let .object(obj) = data, case let .array(stocks)? = obj["stock"] {
                    for it in stocks {
                        items.append((it["code"]?.stringValue ?? "", it["name"]?.stringValue ?? "",
                                      it["type"]?.stringValue ?? ""))
                    }
                }
            } catch let error as DataError {
                if firstError != nil { throw error }
            }
        }
        var results: [JSONObject] = []
        var seen = Set<String>()
        for (code, name, type) in items {
            guard let kind = Self.kindFromType(type), let sym = try? Symbol.fromTencent(code) else { continue }
            if seen.contains(sym.canonical) { continue }
            seen.insert(sym.canonical)
            let rest = String(code.dropFirst(2))
            if sym.market == "US" && rest.contains(".") && usFullCode[sym.code] == nil {
                usFullCode[sym.code] = rest.uppercased()
            }
            results.append(["symbol": .string(sym.canonical), "name": .string(name), "market": .string(sym.market),
                            "kind": .string(kind)])
            if results.count >= limit { break }
        }
        return results
    }

    // MARK: - 新闻、分时

    func stockNews(_ sym: Symbol, limit: Int = 20) async throws -> [JSONObject] {
        let code = try await klineCode(sym)
        let data = try await http.getJSON(Self.newsURL, params: [("page", "1"), ("symbol", code),
                                                                   ("n", String(min(limit, 50))), ("type", "2")])
        let rows = data["data"]?["data"]?.arrayValue ?? []
        var out: [JSONObject] = []
        for r in rows.prefix(limit) {
            let title = Py.strip(r["title"]?.stringValue ?? "")
            guard !title.isEmpty else { continue }
            let src = r["src"].flatMap { Py.falsy($0) ? nil : $0 } ?? "腾讯自选股"
            out.append(["title": .string(title), "time": r["time"] ?? .null, "source": src,
                        "summary": .string(Py.strip(r["summary"]?.stringValue ?? "")), "url": r["url"] ?? .null,
                        "provider": "tencent"])
        }
        return out
    }

    /// 当日分时：[{time:'0930', price, volume(累计,股)}]
    func minuteSeries(_ sym: Symbol) async throws -> JSONObject {
        let code = try await klineCode(sym)
        let data = try await http.getJSON(Self.minuteURL, params: [("code", code)])
        let node = data["data"]?[code] ?? .null
        let inner = node["data"].flatMap { Py.falsy($0) ? nil : $0 } ?? .object([:])
        let rows = inner["data"].flatMap { Py.falsy($0) ? nil : $0 }?.arrayValue ?? []
        let volMult = Self.volumeMult(sym)
        var points: [JSON] = []
        for line in rows {
            let seg = Py.str(line).components(separatedBy: " ")
            guard seg.count >= 3, let price = Py.float(seg[1]), let volume = Py.float(seg[2]) else { continue }
            points.append(["time": .string(seg[0]), "price": .double(price), "volume": .double(volume * volMult)])
        }
        return ["date": inner["date"] ?? .null, "points": .array(points)]
    }
}

/// 加锁的字典（多个请求同时读写）。
final class LockedDictionary<Key: Hashable, Value> {
    private var storage: [Key: Value] = [:]
    private let lock = NSLock()

    subscript(key: Key) -> Value? {
        get {
            lock.lock()
            defer { lock.unlock() }
            return storage[key]
        }
        set {
            lock.lock()
            storage[key] = newValue
            lock.unlock()
        }
    }

    func removeAll() {
        lock.lock()
        storage.removeAll()
        lock.unlock()
    }
}
