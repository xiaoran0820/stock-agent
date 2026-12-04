import Foundation

/// 一个股票池的快照（排行榜整池取回来）。对应 Python 版 data/service.py 的 Board。
public struct Board {
    public let market: String
    public let board: String
    /// Tencent.parseRankRow 的结果
    public let rows: [JSONObject]
    /// 接口说的总只数
    public let total: Int
    /// 取数时的时间戳（真实时间，和缓存过期用的是同一个钟）
    public let fetchedAt: Double
    /// 取数时今天的数还没定下来（开盘以后到 MarketHours.dayBarFinal 之前，含午休），之后还会变
    public let intraday: Bool
    /// 翻页期间排名变动漏掉的只数
    public let missing: Int
}

/// 一个指数的成分股名单。对应 Python 版 data/service.py 的 Members。
public struct IndexMembers {
    /// 统一代码
    public let symbols: [String]
    /// 翻页期间排名变动、名单里漏掉的只数（接口说的总只数 − 取到的）
    public let missing: Int
}

/// 按腾讯代码索引、保持第一次出现的位置的原始行（Python 的 dict：同一个键后来的值覆盖前面的，位置不变）。
struct RankRows {
    private(set) var codes: [String] = []
    private var rows: [String: JSONObject] = [:]

    var count: Int { codes.count }
    var values: [JSONObject] { codes.map { rows[$0]! } }

    mutating func add(_ page: [JSONObject]) {
        for row in page {
            let code = Py.str(row["code"] ?? .null)          // str(r.get("code"))：没有代码的是 "None"
            if rows.updateValue(row, forKey: code) == nil { codes.append(code) }
        }
    }

    /// {**self, **other}
    mutating func merge(_ other: RankRows) {
        for code in other.codes {
            if rows.updateValue(other.rows[code]!, forKey: code) == nil { codes.append(code) }
        }
    }
}

/// 股票池：排行榜整池翻页取回，缓存一会儿；取不全时报错，不拿残缺的池接着筛。对应 Python 版 data/service.py 的「股票池」一节。
extension DataService {
    /// 翻页的并发数（对数据源克制一点）
    static let rankWorkers = 4
    /// 指数成分股一年只调两次，名单缓存半天
    static let membersTTL = 12.0 * 3600
    /// 翻页期间排名变动漏掉的只数，超过总数的这个比例就算没取全
    static let rankTolerance = 0.005

    /// 数据还在变（交易时段、刚收盘还没定下来）时大约 1 分钟（港股一整池要翻 100 多页，放宽到 3 分钟）；
    /// 休市时缓存到下一段开盘，最多半小时。
    func rankTTL(_ market: String) -> Double {
        let now = clock()
        if MarketHours.pricesMoving(market, now: now) { return market == "CN" ? 60 : 180 }
        guard let wait = MarketHours.secondsToNextSession(market, now: now) else { return 1800 }
        return max(60, min(1800, wait))
    }

    /// 取一页，失败重试一次；仍然失败就报错，不拿残缺的池继续用。
    private func rankPageRetrying(_ market: String, _ board: String, _ offset: Int, _ count: Int, _ sort: String) async throws -> ([JSONObject], Int) {
        do {
            return try await tencent.rankPage(market, board, offset: offset, count: count, sort: sort)
        } catch is DataError {
            await http.sleep(0.5)
        }
        do {
            return try await tencent.rankPage(market, board, offset: offset, count: count, sort: sort)
        } catch let error as DataError {
            throw DataError("取股票池时第 \(offset / count + 1) 页失败（\(error.message)），没有用不完整的数据")
        }
    }

    /// 整池翻页取回，返回 (按腾讯代码的原始行, 总数)。第一页拿到总数后，其余各页最多 rankWorkers 个一起取。
    ///
    /// 出错时报按页码排第一个的错（和 Python 版 pool.map 按顺序取结果一样）；已经发出去的页等它们结束，
    /// 还没开始的不再取。Python 版也是这样：pool.map 的结果迭代器停下时会取消排队的页
    /// （docs/team-2026-12-03.md 的 R4 怀疑会全部取完，复查时没复现）。
    func rankAll(_ market: String, _ board: String, _ sort: String) async throws -> (RankRows, Int) {
        let size = Tencent.rankPageSize[market] ?? 20
        let (first, total) = try await rankPageRetrying(market, board, 0, size, sort)
        var rows = RankRows()
        rows.add(first)
        let offsets = Array(stride(from: size, to: total, by: size))
        guard !offsets.isEmpty else { return (rows, total) }
        try await withThrowingTaskGroup(of: (Int, Result<([JSONObject], Int), Error>).self) { group in
            var next = 0                                         // 下一个要发出去的页
            var running = 0                                      // 正在取的页数
            var done: [Int: Result<([JSONObject], Int), Error>] = [:]
            var merged = 0                                       // 按页码顺序已经并进来的页数
            while merged < offsets.count {
                while running < Self.rankWorkers, next < offsets.count {
                    let i = next, offset = offsets[i]
                    next += 1
                    running += 1
                    group.addTask {
                        do {
                            return (i, .success(try await self.rankPageRetrying(market, board, offset, size, sort)))
                        } catch {
                            return (i, .failure(error))
                        }
                    }
                }
                guard let item = try await group.next() else { break }
                running -= 1
                done[item.0] = item.1
                while let result = done.removeValue(forKey: merged) {
                    let (page, pageTotal) = try result.get()
                    if pageTotal != total { throw DataError("取股票池时总数前后对不上，数据源可能正在更新，请稍后再试") }
                    rows.add(page)
                    merged += 1
                }
            }
            group.cancelAll()
        }
        return (rows, total)
    }

    /// 取整池；只数少于总数（翻页期间排名变了）就再取一遍合起来。返回 (行, 总数, 漏掉的只数)。
    ///
    /// minTotal 是这个池起码该有的只数：接口改了分页规矩时（比如港股多要就只给 20 只、总数也变成 20），
    /// 宁可报错也不拿一小部分当整池。
    func loadBoard(_ market: String, _ board: String, _ sort: String, minTotal: Int) async throws -> (RankRows, Int, Int) {
        var (rows, total) = try await rankAll(market, board, sort)
        if total < minTotal || rows.count == 0 {
            throw DataError("股票池只取到 \(total) 只，少于应有的 \(minTotal) 只，数据源可能改版了")
        }
        if rows.count < total {
            let (again, total2) = try await rankAll(market, board, sort)
            rows.merge(again)
            total = max(total, total2)
        }
        let missing = max(0, total - rows.count)
        if Double(missing) > max(2, Double(total) * Self.rankTolerance) {
            throw DataError("股票池没有取全（\(rows.count)/\(total) 只），请稍后再试")
        }
        return (rows, total, missing)
    }

    /// 股票池快照：A 股 board 用 aStock（全部 A 股），港股用 main（主板）。同一个池并发只取一次。
    public func board(_ market: String, _ board: String, minTotal: Int = 1) async throws -> Board {
        let key = "board|\(market)|\(board)"
        return try await locks.with(key) {
            if let hit = self.cache.get(key) as? Board { return hit }
            // 交易时段、午休，或者刚收盘、收盘价和成交量还在更新（缓存时间另算，见 rankTTL）
            let intraday = MarketHours.dayBarPending(market, now: self.clock())
            let (raw, total, missing) = try await self.loadBoard(market, board, "marketValue", minTotal: minTotal)
            let rows = raw.values.compactMap { Tencent.parseRankRow(market, $0) }
            let snap = Board(market: market, board: board, rows: rows, total: total,
                             fetchedAt: Date().timeIntervalSince1970, intraday: intraday, missing: missing)
            self.cache.set(key, snap, ttl: self.rankTTL(market))
            return snap
        }
    }

    /// A 股指数的成分股名单。排行榜按指数取只有基本字段，所以只拿名单，数据从全部 A 股的快照里对。
    ///
    /// 名单翻页时也可能漏一两只（容许范围和整池一样）：漏了的只数带在结果里，选股据此说明；这样的名单只留 10 分钟。
    public func indexMembers(_ board: String, minTotal: Int = 1) async throws -> IndexMembers {
        let key = "members|\(board)"
        return try await locks.with(key) {
            if let hit = self.cache.get(key) as? IndexMembers { return hit }
            let (raw, _, missing) = try await self.loadBoard("CN", board, "price", minTotal: minTotal)
            let members = IndexMembers(symbols: raw.codes.compactMap { try? Symbol.fromTencent($0).canonical },
                                       missing: missing)
            self.cache.set(key, members, ttl: missing == 0 ? Self.membersTTL : 600)
            return members
        }
    }

    /// 去掉今天还没定下来的那根日 K，返回 (行情, 是否去掉了)。
    ///
    /// 腾讯的日线在交易时段（以及午间休市、开盘前的集合竞价）会带上当天这根，拿它算信号，盘中会来回跳；
    /// 收盘以后也要再过一段才定下来（港股的收市竞价、A 股的盘后固定价格交易、数据源更新，见 MarketHours.dayBarFinal）。
    /// 不识别节假日：节假日没有当天这根，自然也不会去掉什么。
    public func completeBars(_ h: History, market: String) -> (History, Bool) {
        let now = clock()
        let today = Day.today(now, Markets.timeZone(market))
        if let last = h.dates.last, let day = Day(iso: last), !(day < today), !MarketHours.isDayBarFinal(market, now: now) {
            return (h.subset(Array(0..<(h.count - 1))), true)
        }
        return (h, false)
    }
}
