import Foundation

/// 数据服务：给接口、回测、AI 工具提供统一入口，负责缓存和容错。对应 Python 版 data/service.py。
public final class DataService {
    public static let overviewIndexes: [(String, [String])] = [
        ("CN", ["000001.SH", "399001.SZ", "399006.SZ", "000300.SH", "000688.SH", "899050.BJ"]),
        ("HK", ["HSI.HK", "HSTECH.HK"]),
        ("US", ["DJI.US", "IXIC.US", "INX.US"]),
    ]

    let http: DataHTTP
    let tencent: Tencent
    let news: NewsSource
    /// 现在的时刻（市场时间、K 线取多长都按它算）；对照测试里冻结在录制的时刻
    public let clock: () -> Date
    let cache = TTLCache()
    let locks = KeyedLocks()
    private let refreshing = LockedDictionary<String, Bool>()

    public init(transport: DataTransport = URLSessionTransport(), clock: @escaping () -> Date = Date.init) {
        http = DataHTTP(transport: transport)
        tencent = Tencent(http: http)
        news = NewsSource(http: http)
        self.clock = clock
    }

    /// 测试用：不等（限速、重试前的等待都跳过）
    public func disableWaiting() {
        http.sleep = { _ in }
    }

    /// 清掉所有缓存（测试里每个场景从头开始）
    public func reset() {
        cache.clear()
        tencent.usFullCode.removeAll()
    }

    private func isOpen(_ market: String) -> Bool { MarketHours.isOpen(market, now: clock()) }

    // MARK: - 缓存

    /// 缓存新鲜就直接用；刚过期不久的先返回旧值、后台刷新；没有或太旧才同步去取。
    /// 新闻类接口从国内外访问都可能要几秒，这样除了第一次，打开页面都是秒回。
    func swr<T>(_ key: String, ttl: Double, maxStale: Double, _ loader: @escaping () async throws -> T) async throws -> T {
        let (value, expiredFor) = cache.peek(key)
        if let value = value as? T, expiredFor <= maxStale {
            if expiredFor > 0 && refreshing[key] == nil {
                refreshing[key] = true
                Task.detached { [cache, refreshing] in
                    if let fresh = try? await loader() { cache.set(key, fresh, ttl: ttl) }
                    refreshing[key] = nil
                }
            }
            return value
        }
        return try await locks.with(key) {
            let (value, expiredFor) = self.cache.peek(key)
            if let value = value as? T, expiredFor <= 0 { return value }
            let fresh = try await loader()
            self.cache.set(key, fresh, ttl: ttl)
            return fresh
        }
    }

    // MARK: - 代码、搜索、行情

    /// 代码或名称 -> Symbol。名称走搜索并取第一个结果（名称完全一致的优先；否则优先个股 / ETF）。
    public func resolve(_ text: String) async throws -> Symbol {
        do {
            return try Symbol.parse(text)
        } catch is SymbolError {
            let query = Py.strip(text)
            let results = try await search(query, limit: 6)
            if !results.isEmpty {
                let exact = results.filter { ($0["name"]?.stringValue ?? "").lowercased() == query.lowercased() }
                let tradable = results.filter { $0["kind"]?.stringValue != "index" }
                let pick = !exact.isEmpty ? exact[0] : (!tradable.isEmpty ? tradable[0] : results[0])
                return try Symbol.parse(pick["symbol"]!.stringValue!)
            }
            throw SymbolError("没有找到「\(Py.prefix(query, 30))」对应的股票，请换个名称或直接给代码")
        }
    }

    public func search(_ query: String, limit: Int = 10) async throws -> [JSONObject] {
        let key = "search|\(Py.strip(query).lowercased())|\(limit)"
        if let hit = cache.get(key) as? [JSONObject] { return hit }
        let result = try await tencent.search(query, limit: limit)
        cache.set(key, result, ttl: 600)
        return result
    }

    /// 批量实时行情。保持入参顺序；查不到的代码返回带 error 的占位。
    public func quotes(_ inputs: [String]) async throws -> [JSONObject] {
        var syms: [Symbol?] = []
        var errors: [Int: String] = [:]
        for (i, text) in inputs.enumerated() {
            do {
                syms.append(try await resolve(text))
            } catch let error as SymbolError {
                errors[i] = error.message
                syms.append(nil)
            } catch let error as DataError {
                errors[i] = error.message
                syms.append(nil)
            }
        }
        var need: [Symbol] = []
        for s in syms.compactMap({ $0 }) where cache.get("quote|" + s.canonical) == nil {
            if !need.contains(where: { $0.canonical == s.canonical }) { need.append(s) }
        }
        if !need.isEmpty {
            for (canonical, q) in try await tencent.quotes(need) {
                let ttl: Double = isOpen(q["market"]?.stringValue ?? "CN") ? 3 : 20
                cache.set("quote|" + canonical, q, ttl: ttl)
            }
        }
        return syms.enumerated().map { i, s in
            guard let s else { return ["symbol": .string(inputs[i]), "error": .string(errors[i] ?? "")] }
            if let q = cache.get("quote|" + s.canonical) as? JSONObject { return q }
            return ["symbol": .string(s.canonical), "error": "没有查到该代码的行情"]
        }
    }

    public func quote(_ text: String) async throws -> JSONObject {
        let q = try await quotes([text])[0]
        if let error = q["error"], !Py.falsy(error) { throw DataError(Py.str(error)) }
        return q
    }

    public func quote(_ sym: Symbol) async throws -> JSONObject { try await quote(sym.canonical) }

    // MARK: - K 线

    /// 日线历史（涨跌幅复权）。返回的覆盖 [start - warmup, end]，可能更长。
    /// 总是取到最新一个交易日再截取，这样复权因子始终以「今天」为基准。
    public func history(_ sym: Symbol, start: Day? = nil, end: Day? = nil, warmupDays: Int = 0) async throws -> History {
        let today = Day.today(clock(), Markets.timeZone(sym.market))
        let from = start ?? (today - 365 * 3)
        let needFrom = from - (Int(Double(warmupDays) * 1.6) + 10)
        let key = "hist|" + sym.canonical
        let hist: History = try await locks.with(key) {
            if let hit = self.cache.get(key) as? History {
                let first = Day(iso: hit.dates[0])!
                if !(first > needFrom && !hit.exhausted) { return hit }
            }
            // 多取半年余量：相近的请求（看图、算指标、短回测）就能共用同一份缓存
            let built = try await self.buildHistory(sym, start: needFrom - 180)
            self.cache.set(key, built, ttl: built.degraded ? 45 : self.historyTTL(sym.market))
            return built
        }
        var keep = hist.dates.indices.filter { hist.dates[$0] >= needFrom.iso }
        if let end { keep = keep.filter { hist.dates[$0] <= end.iso } }
        var out = hist.subset(keep)
        let lo = out.dates.first ?? "9999"
        out.events = hist.events.filter {
            let d = $0["date"]?.stringValue ?? ""
            return d >= lo && (end == nil || d <= end!.iso)
        }
        return out
    }

    /// 日 K 的缓存时间：数据还在变（交易时段、刚收盘还没定下来）时 90 秒；休市时缓存到下一段开盘（开盘前、午休），
    /// 最多 3 小时。以前休市一律 3 小时：收盘后几分钟里取到的还会变的日 K、开盘前和午休取到的，会一直用到 3 小时以后。
    func historyTTL(_ market: String) -> Double {
        let now = clock()
        if MarketHours.pricesMoving(market, now: now) { return 90 }
        guard let wait = MarketHours.secondsToNextSession(market, now: now) else { return 3 * 3600 }
        return max(60, min(3 * 3600, wait))
    }

    /// since 以后的除权除息（分红、送转、拆股），见 Tencent.corporateActions。指数没有。缓存时间和日 K 一样。
    public func corporateActions(_ text: String, since: Day) async throws -> [JSONObject] {
        let sym = try await resolve(text)
        if sym.kind == "index" { return [] }
        let key = "actions|\(sym.canonical)|\(since.iso)"
        return try await locks.with(key) {
            if let hit = self.cache.get(key) as? [JSONObject] { return hit }
            let today = Day.today(self.clock(), TimeZone.current)          // Python 版是 date.today()：本机的日期
            let found = try await self.tencent.corporateActions(sym, start: since, today: today)
            self.cache.set(key, found, ttl: self.historyTTL(sym.market))
            return found
        }
    }

    /// ETF 今天的涨跌幅限制：行情里的涨停价 ÷ 昨收 − 1（ETF 是 10% 还是 20% 光看代码分不全，见 PriceLimits.pct）。
    /// 行情没取到、没有涨停价（停牌等）时返回 nil，退回按代码判断。
    func etfLimitToday(_ sym: Symbol) async throws -> Double? {
        let q: JSONObject
        do {
            q = try await quote(sym)
        } catch is DataError {
            return nil
        }
        guard let up = q["limit_up"]?.doubleValue, up != 0, let prev = q["prev_close"]?.doubleValue, prev != 0 else {
            return nil
        }
        return up / prev - 1
    }

    func buildHistory(_ sym: Symbol, start: Day) async throws -> History {
        let bars = try await tencent.dailyBars(sym, start: start)
        let n = bars.dates.count
        var factor = [Double](repeating: 1, count: n)
        var quality = "raw", note = ""
        var adjustEvents: [(index: Int, ratio: Double)] = []
        if sym.kind != "index" {
            let vendor = bars.vendor.map { rows in rows.map { $0 ?? [.nan, .nan, .nan, .nan] } }
            let res = Adjust.deriveFactors(raw: bars.raw, vendor: vendor, decimals: bars.vendorDecimals)
            factor = res.factor
            quality = res.quality
            note = res.note
            adjustEvents = res.events
        }
        var h = History(symbol: sym)
        h.dates = bars.dates
        h.volume = bars.volume
        h.rawOpen = bars.raw.map { $0[0] }
        h.rawHigh = bars.raw.map { $0[1] }
        h.rawLow = bars.raw.map { $0[2] }
        h.rawClose = bars.raw.map { $0[3] }
        h.factor = factor
        h.open = zip(h.rawOpen, factor).map { $0 * $1 }
        h.high = zip(h.rawHigh, factor).map { $0 * $1 }
        h.low = zip(h.rawLow, factor).map { $0 * $1 }
        h.close = zip(h.rawClose, factor).map { $0 * $1 }
        h.upOpen = [Bool](repeating: false, count: n)
        h.dnOpen = h.upOpen
        h.upClose = h.upOpen
        h.dnClose = h.upOpen
        if sym.market == "CN" && sym.kind != "index" && n > 1 {
            let etfPct = sym.kind == "etf" ? try await etfLimitToday(sym) : nil
            let digits = sym.kind == "etf" ? 3.0 : 2.0
            let k = pow(10.0, digits)
            func roundHalfUp(_ x: Double) -> Double { ((x * k + 0.5) + 1e-9).rounded(.down) / k }
            for i in 1..<n {
                let limit = PriceLimits.pct(sym, bars.dates[i], etfTodayPct: etfPct) ?? 0.0
                let step = factor[i - 1] / factor[i]                // 除权日当天的折算比例，平时为 1
                let prevRef = h.rawClose[i - 1] * step              // 除权参考价（交易所据此算涨跌停）
                let lu = roundHalfUp(prevRef * (1 + limit)), ld = roundHalfUp(prevRef * (1 - limit))
                h.upOpen[i] = h.rawOpen[i] >= lu - 1e-6
                h.dnOpen[i] = h.rawOpen[i] <= ld + 1e-6
                h.upClose[i] = h.rawClose[i] >= lu - 1e-6
                h.dnClose[i] = h.rawClose[i] <= ld + 1e-6
            }
        }
        h.events = adjustEvents.map { e in
            ["date": .string(bars.dates[e.index]), "ratio": .double(Py.round(e.ratio, 6)),
             "text": .string(bars.events[bars.dates[e.index]] ?? "")]
        }
        h.quality = quality
        h.note = note
        h.fetchedAt = Date().timeIntervalSince1970
        h.exhausted = bars.exhausted
        h.degraded = bars.vendorError != nil || (quality != "total_return" && sym.kind != "index")
        if bars.vendorError != nil { h.note = "复权数据暂时没取到，当前为未复权价格（稍后会自动重试）" }
        return h
    }

    /// 日线合成周线 / 月线（日期取该周期最后一个交易日）。
    public static func resample(_ h: History, period: String) throws -> Bars {
        let day = Bars(dates: h.dates, open: h.open, high: h.high, low: h.low, close: h.close, volume: h.volume,
                       rawClose: h.rawClose)
        switch period {
        case "day", "daily", "d": return day
        case "week", "w", "month", "m":
            let weekly = period.hasPrefix("w")
            let keys = h.dates.map { d -> Int in
                let day = Day(iso: d)!
                if weekly {
                    let w = day.isoWeek
                    return w.year * 100 + w.week
                }
                return day.year * 100 + day.month
            }
            var groups: [Int: [Int]] = [:]
            for (i, key) in keys.enumerated() { groups[key, default: []].append(i) }
            var out = Bars()
            for key in groups.keys.sorted() {
                let idx = groups[key]!
                out.dates.append(h.dates[idx.last!])
                out.open.append(h.open[idx.first!])
                out.high.append(Py.max(idx.map { h.high[$0] }))
                out.low.append(Py.min(idx.map { h.low[$0] }))
                out.close.append(h.close[idx.last!])
                out.volume.append(PD.groupSum(idx.map { h.volume[$0] }))
                out.rawClose.append(h.rawClose[idx.last!])
            }
            return out
        default:
            throw APIError(400, "不支持的周期：\(period)")
        }
    }

    // MARK: - 新闻

    public func stockNews(_ sym: Symbol, limit: Int = 15) async throws -> JSONObject {
        try await swr("news|\(sym.canonical)|\(limit)", ttl: 120, maxStale: 1800) {
            try await self.loadStockNews(sym, limit)
        }
    }

    private func loadStockNews(_ sym: Symbol, _ limit: Int) async throws -> JSONObject {
        var items: [JSONObject] = []
        var errors: [String] = []
        var full: String?
        if sym.market == "US" {
            full = (try? await tencent.klineCode(sym)).map { String($0.dropFirst(2)) }
        }
        do {
            items = try await news.stockNews(sym, limit: limit, usFullCode: full)
        } catch let error as DataError {
            errors.append("东方财富：\(error.message)")
        }
        if items.count < min(5, limit) {
            do {
                let seen = Set(items.map { $0["title"]?.stringValue ?? "" })
                items += try await tencent.stockNews(sym, limit: limit).filter { !seen.contains($0["title"]?.stringValue ?? "") }
            } catch let error as DataError {
                errors.append("腾讯：\(error.message)")
            }
        }
        items = Self.sortedByTimeDescending(items).prefix(limit).map { $0 }
        if items.isEmpty && !errors.isEmpty { throw DataError("新闻源暂时连不上：" + errors.joined(separator: "；")) }
        return ["symbol": .string(sym.canonical), "items": .array(items.map(JSON.object)),
                "errors": .array(errors.map(JSON.string))]
    }

    /// 按时间倒序；时间相同的保持原来的先后（和 Python 的 sorted(reverse=True) 一样）。
    static func sortedByTimeDescending(_ items: [JSONObject]) -> [JSONObject] {
        items.enumerated().sorted { a, b in
            let ta = NewsSource.sortTime(a.element), tb = NewsSource.sortTime(b.element)
            return ta != tb ? ta > tb : a.offset < b.offset
        }.map(\.element)
    }

    public func marketNews(limit: Int = 30, keyword: String? = nil, importantOnly: Bool = false) async throws -> JSONObject {
        let cached: JSONObject = try await swr("flash", ttl: 45, maxStale: 600) {
            let (got, failed) = await self.news.marketFlash(limit: 100)
            if got.isEmpty { throw DataError("财经快讯的几个来源暂时都连不上，请稍后再试") }
            return ["items": .array(got.map(JSON.object)), "failed": .array(failed.map(JSON.string))]
        }
        var items = cached["items"]?.arrayValue ?? []
        if let keyword, !keyword.isEmpty {
            let kws = keyword.replacingOccurrences(of: "，", with: ",").replacingOccurrences(of: " ", with: ",")
                .components(separatedBy: ",").filter { !$0.isEmpty }
            items = items.filter { item in
                let text = ((item["title"]?.stringValue ?? "") + (item["summary"]?.stringValue ?? "")).lowercased()
                return kws.contains { text.contains($0.lowercased()) }
            }
        }
        if importantOnly { items = items.filter { !Py.falsy($0["important"] ?? .null) } }
        return ["items": .array(Array(items.prefix(limit))), "failed_sources": cached["failed"] ?? []]
    }

    public func announcements(_ sym: Symbol, limit: Int = 15) async throws -> JSONObject {
        guard sym.market == "CN", sym.kind == "stock" else {
            return ["symbol": .string(sym.canonical), "items": [], "note": "公告查询目前只支持 A 股个股"]
        }
        return try await swr("ann|\(sym.canonical)|\(limit)", ttl: 600, maxStale: 6 * 3600) {
            ["symbol": .string(sym.canonical),
             "items": .array(try await self.news.announcements(sym, limit: limit).map(JSON.object))] as JSONObject
        }
    }

    public func readArticle(_ url: String) async throws -> JSONObject {
        let key = "article|" + url
        if let hit = cache.get(key) as? JSONObject { return hit }
        let article = try await news.readArticle(url)
        cache.set(key, article, ttl: 3600)
        return article
    }

    // MARK: - 概览、分时

    public func overview(markets: [String]? = nil) async throws -> JSONObject {
        let wanted = (markets ?? ["CN", "HK", "US"]).filter { m in Self.overviewIndexes.contains { $0.0 == m } }
        let codes = wanted.flatMap { m in Self.overviewIndexes.first { $0.0 == m }!.1 }
        var quotes: [String: JSONObject] = [:]
        for q in try await self.quotes(codes) where q["error"].map(Py.falsy) ?? true {
            quotes[q["symbol"]?.stringValue ?? ""] = q
        }
        let now = clock()
        let local = LocalTime(now, Markets.cnTimeZone)
        let weekdays = Array("一二三四五六日")
        return [
            "now": .string(local.format("%Y-%m-%d %H:%M:%S")), "weekday": .string(String(weekdays[local.weekday])),
            "timezone": "北京时间",
            "markets": .array(wanted.map { m in
                var status = MarketHours.status(m, now: now).objectValue!
                let list = Self.overviewIndexes.first { $0.0 == m }!.1
                status["indexes"] = .array(list.compactMap { quotes[$0].map(JSON.object) })
                return .object(status)
            }),
        ]
    }

    public func minute(_ sym: Symbol) async throws -> JSONObject {
        let key = "minute|" + sym.canonical
        if let hit = cache.get(key) as? JSONObject { return hit }
        var hit = try await tencent.minuteSeries(sym)
        hit["symbol"] = .string(sym.canonical)
        cache.set(key, hit, ttl: isOpen(sym.market) ? 15 : 300)
        return hit
    }

    /// 服务启动时在后台预取首页要用的数据，第一次打开页面就不用等。失败无所谓。
    public func warmUp(_ symbols: [String]) {
        Task.detached {
            _ = try? await self.overview()
            _ = try? await self.marketNews(limit: 60)
            _ = try? await self.quotes(symbols)
        }
    }
}

/// 一只股票的日线历史（复权价、未复权价、复权因子、涨跌停标记）。
public struct History {
    public let symbol: Symbol
    public var dates: [String] = []
    public var open: [Double] = [], high: [Double] = [], low: [Double] = [], close: [Double] = [], volume: [Double] = []
    public var rawOpen: [Double] = [], rawHigh: [Double] = [], rawLow: [Double] = [], rawClose: [Double] = []
    public var factor: [Double] = []
    public var upOpen: [Bool] = [], dnOpen: [Bool] = [], upClose: [Bool] = [], dnClose: [Bool] = []
    /// total_return | vendor | raw
    public var quality = "raw"
    public var note = ""
    /// 区间内的除权除息：date、ratio、text
    public var events: [JSONObject] = []
    public var fetchedAt = 0.0
    /// 已取到上市首日
    public var exhausted = false
    /// 复权没做成（临时故障等），不要长时间缓存
    public var degraded = false

    public init(symbol: Symbol) { self.symbol = symbol }

    public var count: Int { dates.count }

    func subset(_ idx: [Int]) -> History {
        var h = self
        func pick<T>(_ a: [T]) -> [T] { idx.map { a[$0] } }
        h.dates = pick(dates)
        h.open = pick(open); h.high = pick(high); h.low = pick(low); h.close = pick(close); h.volume = pick(volume)
        h.rawOpen = pick(rawOpen); h.rawHigh = pick(rawHigh); h.rawLow = pick(rawLow); h.rawClose = pick(rawClose)
        h.factor = pick(factor)
        h.upOpen = pick(upOpen); h.dnOpen = pick(dnOpen); h.upClose = pick(upClose); h.dnClose = pick(dnClose)
        return h
    }
}

/// 合成后的 K 线（日 / 周 / 月）。
public struct Bars {
    public var dates: [String] = []
    public var open: [Double] = [], high: [Double] = [], low: [Double] = [], close: [Double] = [], volume: [Double] = []
    public var rawClose: [Double] = []
    public var count: Int { dates.count }

    /// 从第 from 根到最后
    func slice(_ from: Int) -> Bars {
        Bars(dates: Array(dates[from...]), open: Array(open[from...]), high: Array(high[from...]), low: Array(low[from...]),
             close: Array(close[from...]), volume: Array(volume[from...]), rawClose: Array(rawClose[from...]))
    }
}

/// 带过期时间的内存缓存（Python 版 _Cache）。
final class TTLCache {
    private var data: [String: (expires: Double, value: Any)] = [:]
    private let lock = NSLock()

    func get(_ key: String) -> Any? {
        lock.lock()
        defer { lock.unlock() }
        guard let item = data[key], item.expires > Date().timeIntervalSince1970 else { return nil }
        return item.value
    }

    /// (值, 已过期秒数)；没有缓存时值为 nil。过期秒数 <= 0 表示还新鲜。
    func peek(_ key: String) -> (Any?, Double) {
        lock.lock()
        defer { lock.unlock() }
        guard let item = data[key] else { return (nil, 0) }
        return (item.value, Date().timeIntervalSince1970 - item.expires)
    }

    func set(_ key: String, _ value: Any, ttl: Double) {
        lock.lock()
        defer { lock.unlock() }
        data[key] = (Date().timeIntervalSince1970 + ttl, value)
        if data.count > 600 {
            let now = Date().timeIntervalSince1970
            data = data.filter { $0.value.expires >= now }
        }
    }

    func clear() {
        lock.lock()
        data.removeAll()
        lock.unlock()
    }
}

/// 按 key 加锁（同一份数据并发只取一次，后来的等前面的取完再看缓存）。
actor KeyedLocks {
    private var held: Set<String> = []
    private var waiters: [String: [CheckedContinuation<Void, Never>]] = [:]

    func lock(_ key: String) async {
        if held.contains(key) {
            await withCheckedContinuation { waiters[key, default: []].append($0) }
        } else {
            held.insert(key)
        }
    }

    func unlock(_ key: String) {
        if var list = waiters[key], !list.isEmpty {
            let next = list.removeFirst()
            waiters[key] = list.isEmpty ? nil : list
            next.resume()                                   // 锁直接交给下一个
        } else {
            held.remove(key)
        }
    }

    nonisolated func with<T>(_ key: String, _ body: () async throws -> T) async throws -> T {
        await lock(key)
        do {
            let value = try await body()
            await unlock(key)
            return value
        } catch {
            await unlock(key)
            throw error
        }
    }
}

extension PD {
    /// 按时间排好的分组求和（groupby(...).sum()）。pandas 3.1 这时用的是 numpy 的 add.reduceat：
    /// 第一个值加上其余值的成对求和（和整段求和 NP.sum 的顺序不同）。缺失值当 0。
    static func groupSum(_ values: [Double]) -> Double {
        guard let first = values.first else { return 0 }
        let rest = values.dropFirst().map { $0.isNaN ? 0 : $0 }
        let head = first.isNaN ? 0 : first
        return rest.withUnsafeBufferPointer { head + NP.pairwise($0, 0, $0.count) }
    }
}
