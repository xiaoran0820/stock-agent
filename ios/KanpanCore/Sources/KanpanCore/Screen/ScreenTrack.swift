import CryptoKit
import Foundation

/// 选股记录：去重键和事后跟踪。对应 Python 版 screen.py 的 record_key 和「事后跟踪」一节（提交 b7a3b98）。
/// 固定的说明文字由 Python 版导出在 shared.json 的 screen.track 里，这里只拼带数字的句子。
extension Screen {
    // MARK: - 去重键

    /// 选股记录的去重键：同一个数据日期、同样的请求（股票池、选股策略和参数或者条件、排序、技术条件、剔除项、只数）
    /// 算同一条记录，反复跑只更新那一条。数据日期取基准指数的行情时间，取不到就用取数的时间。
    ///
    /// 和 Python 版的写法一样：sha1(json.dumps(请求, sort_keys=True, ensure_ascii=False)) 的前 20 位。
    public static func recordKey(_ result: JSONObject) -> String {
        var req = JSONObject()
        req["universe"] = result["universe"]?.objectValue?["id"] ?? .null
        req["preset"] = result["preset"] ?? .null
        for key in ["conditions", "sort", "tech", "exclude", "limit"] { req[key] = result[key] ?? .null }
        let when = [result["as_of"], result["fetched_at"]].compactMap { $0 }.first { !Py.falsy($0) }
        let day = Py.prefix(when.map { Py.str($0) } ?? "", 10)
        let text = sortedKeys(.object(req)).serialized(spaced: true)
        let digest = Insecure.SHA1.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
        return "\(day)/\(digest.prefix(20))"
    }

    /// 各层对象的键按 Python 的 sort_keys 排（按 Unicode 码位）
    static func sortedKeys(_ value: JSON) -> JSON {
        switch value {
        case let .object(object):
            let keys = object.keys.sorted { $0.unicodeScalars.lexicographicallyPrecedes($1.unicodeScalars) }
            return .object(JSONObject(keys.map { ($0, sortedKeys(object[$0]!)) }))
        case let .array(items):
            return .array(items.map(sortedKeys))
        default:
            return value
        }
    }

    // MARK: - 事后跟踪

    static let trackTexts: JSON = shared["track"] ?? .null
    static let trackPriceNote = trackTexts["price_note"]?.stringValue ?? ""
    static let trackWeightNote = trackTexts["weight_note"]?.stringValue ?? ""
    static let trackSampleNote = trackTexts["sample_note"]?.stringValue ?? ""
    /// 一次跟踪最多给几只按复权修正：每只要取一次复权日 K，腾讯的复权接口取得密了会被封
    static let maxAdjusted = trackTexts["max_adjusted"]?.intValue ?? 20
    /// 核对除权除息（不复权的 K 线接口，不受限流）的并发数
    static let actionWorkers = trackTexts["action_workers"]?.intValue ?? 4

    /// Python 的 datetime.fromisoformat(str(x)).date()：日期、日期加时间（空格或 T 隔开，可以带时区），读不了的给 nil
    static func isoDay(_ value: JSON?) -> Day? {
        guard let value, case let .string(text) = value else { return nil }
        let pattern = #"^\d{4}-\d{2}-\d{2}([T ]\d{2}(:\d{2}(:\d{2}(\.\d{1,6})?)?)?(Z|[+-]\d{2}:?\d{2})?)?$"#
        guard text.range(of: pattern, options: .regularExpression) != nil else { return nil }
        return Day(iso: text)
    }

    /// (现在 ÷ 当时 − 1) × 100，保留 2 位；缺数、当时是 0、不是有限的数时给 nil
    static func changePct(_ then: Double?, _ now: Double?) -> Double? {
        guard let then, then != 0, let now, then.isFinite, now.isFinite else { return nil }
        return Py.round((now / then - 1) * 100, 2)
    }

    static func changePct(_ then: JSON?, _ now: JSON?) -> Double? {
        guard let then, !Py.falsy(then), let now, now != .null else { return nil }
        return changePct(then.doubleValue ?? .nan, now.doubleValue ?? .nan)
    }

    /// 复权口径（分红再投入）的涨跌：现价 × 现在的复权因子 ÷（记录时的价格 × 记录那天的复权因子）。取不到复权数据返回 nil。
    static func adjustedChange(_ symbol: String, _ dayThen: Day, _ priceThen: JSON?, _ priceNow: JSON?,
                               _ data: DataService) async throws -> Double? {
        let hist = try await data.history(try await data.resolve(symbol), start: dayThen)
        guard !hist.degraded, let priceThen, !Py.falsy(priceThen), let priceNow, priceNow != .null,
              let then = priceThen.doubleValue, let now = priceNow.doubleValue,
              let i = hist.dates.lastIndex(where: { $0 <= dayThen.iso }) else { return nil }
        return changePct(then * hist.factor[i], now * hist.factor[hist.count - 1])
    }

    static func names(_ list: [String]) -> String {
        list.prefix(5).joined(separator: "、") + (list.count > 5 ? "等" : "")
    }

    /// 记录以后有除权除息的，改用复权口径的涨跌；有除权、但取不到复权数据的不算进平均。返回要写进 notes 的话。
    ///
    /// 先用不复权的 K 线接口逐只看有没有除权标注（不受限流，最多 actionWorkers 只一起），只给有的那几只取复权日 K
    /// （顺序取，最多 maxAdjusted 只）。
    static func applyActions(_ rows: inout [JSONObject], _ byMarket: [String: JSONObject],
                             _ data: DataService) async throws -> [String] {
        let todo = rows.indices.filter { rows[$0]["raw_change_pct"] != .null }
        if todo.isEmpty { return [] }
        func since(_ row: JSONObject) -> Day? {
            isoDay(byMarket[Py.str(row["market"] ?? .null)]?["data_date_then"])
        }
        let jobs = todo.map { (Py.str(rows[$0]["symbol"] ?? .null), since(rows[$0])) }
        var found = [[JSONObject]?](repeating: nil, count: jobs.count)
        try await withThrowingTaskGroup(of: (Int, [JSONObject]?).self) { group in
            var next = 0
            var running = 0
            while next < jobs.count || running > 0 {
                while running < actionWorkers, next < jobs.count {
                    let k = next, (symbol, day) = jobs[k]
                    next += 1
                    running += 1
                    group.addTask {
                        guard let day else { return (k, nil) }
                        do {
                            return (k, try await data.corporateActions(symbol, since: day))
                        } catch is DataError {
                            return (k, nil)
                        } catch is SymbolError {
                            return (k, nil)
                        }
                    }
                }
                guard let (k, acts) = try await group.next() else { break }
                running -= 1
                found[k] = acts
            }
        }
        var unchecked: [String] = [], leftOut: [String] = []
        var budget = maxAdjusted
        for (k, i) in todo.enumerated() {
            let name = Py.str(rows[i]["name"] ?? .null)
            guard let acts = found[k] else {
                rows[i]["actions"] = .null
                unchecked.append(name)                   // 没核对成：照旧按不复权的价格算，在 notes 里说
                continue
            }
            rows[i]["actions"] = .array(acts.map(JSON.object))
            if acts.isEmpty { continue }
            var chg: Double?
            if budget > 0 {
                budget -= 1
                if let day = since(rows[i]) {
                    do {
                        chg = try await adjustedChange(jobs[k].0, day, rows[i]["price_then"], rows[i]["price_now"], data)
                    } catch is DataError {
                        chg = nil
                    } catch is SymbolError {
                        chg = nil
                    }
                }
            }
            rows[i]["change_pct"] = chg.map(JSON.double) ?? .null
            rows[i]["adjusted"] = .bool(chg != nil)
            if chg == nil { leftOut.append(name) }
        }
        var notes: [String] = []
        let adjusted = todo.filter { rows[$0]["adjusted"] == .bool(true) }.map { Py.str(rows[$0]["name"] ?? .null) }
        if !adjusted.isEmpty {
            notes.append("\(adjusted.count) 只在记录以后有除权除息（分红、送转、拆股），涨跌按复权口径算：" + names(adjusted))
        }
        if !leftOut.isEmpty {
            notes.append("\(leftOut.count) 只在记录以后有除权除息，但没取到复权数据（一次最多修正 \(maxAdjusted) 只），"
                         + "不知道真实的涨跌，没有算进平均：" + names(leftOut))
        }
        if !unchecked.isEmpty {
            notes.append("\(unchecked.count) 只没能核对记录以后有没有除权除息，按不复权的价格算（有送转、拆股的话会显示成大跌）："
                         + names(unchecked))
        }
        return notes
    }

    /// 一条选股记录的事后跟踪：这批股票现在的价格、各自的涨跌、等权平均，和同期基准指数比。
    ///
    /// 每个市场分开算：记录时的数据日期（基准指数的行情时间）和现在是同一天，就是"还没有可比的数据"。
    /// 记录以后有除权除息的，涨跌按复权口径算（见 applyActions）。
    public static func track(_ record: JSONObject, data: DataService) async throws -> JSONObject {
        let started = Date()
        let items = (record["items"]?.arrayValue ?? []).compactMap(\.objectValue)
        let benches = record["benchmarks"]?.objectValue ?? JSONObject()
        func str(_ v: JSON?) -> String { Py.str(v ?? .null) }
        var wanted: [String] = []
        for symbol in items.map({ str($0["symbol"]) }) + benches.values.map({ str($0["symbol"]) })
        where !wanted.contains(symbol) {
            wanted.append(symbol)
        }
        var quotes: [String: JSONObject] = [:]
        if !wanted.isEmpty {
            for q in try await data.quotes(wanted) { quotes[str(q["symbol"])] = q }
        }
        func price(_ symbol: String) -> (JSON, JSON) {
            let q = quotes[symbol] ?? JSONObject()
            let error = q["error"] ?? .null
            if !Py.falsy(error) || (q["price"] ?? .null) == .null { return (.null, error) }
            return (q["price"]!, .null)
        }

        let thenDay = isoDay(record["fetched_at"])
        var markets: [String] = []
        for m in items.map({ str($0["market"]) }) + benches.keys where !markets.contains(m) { markets.append(m) }
        var byMarket: [String: JSONObject] = [:]
        for m in markets {
            let b = benches[m]?.objectValue.flatMap { $0.isEmpty ? nil : $0 }
            let q = b.flatMap { quotes[str($0["symbol"])] }
            var dayNow: Day?
            if let q, !q.isEmpty, Py.falsy(q["error"] ?? .null) { dayNow = isoDay(q["time"]) }
            if dayNow == nil {                     // 基准取不到时，看这个市场里随便一只股票的行情时间
                let first = items.first { item in
                    guard str(item["market"]) == m, let q = quotes[str(item["symbol"])] else { return false }
                    return !Py.falsy(q["time"] ?? .null)
                }
                dayNow = first.flatMap { isoDay(quotes[str($0["symbol"])]?["time"]) }
            }
            let dayThen = b.flatMap { isoDay($0["time"]) } ?? thenDay
            let comparable = dayThen != nil && dayNow != nil && dayNow! > dayThen!
            var bench: JSON = .null
            if let b {
                let (now, _) = price(str(b["symbol"]))
                bench = ["symbol": b["symbol"] ?? .null, "name": b["name"] ?? .null, "price_then": b["price"] ?? .null,
                         "price_now": now,
                         "change_pct": comparable ? (changePct(b["price"], now).map(JSON.double) ?? .null) : .null]
            }
            byMarket[m] = ["market": .string(m), "name": .string(Markets.names[m] ?? m), "comparable": .bool(comparable),
                           "data_date_then": dayThen.map { .string($0.iso) } ?? .null,
                           "data_date_now": dayNow.map { .string($0.iso) } ?? .null, "benchmark": bench]
        }

        var rows: [JSONObject] = [], missing: [String] = []
        for it in items {
            let (now, error) = price(str(it["symbol"]))
            let comparable = byMarket[str(it["market"])]?["comparable"] == .bool(true)
            let chg: JSON = comparable ? (changePct(it["price"], now).map(JSON.double) ?? .null) : .null
            rows.append(["symbol": it["symbol"] ?? .null, "name": it["name"] ?? .null, "market": it["market"] ?? .null,
                         "currency": it["currency"] ?? .null, "price_then": it["price"] ?? .null, "price_now": now,
                         "change_pct": chg, "raw_change_pct": chg, "actions": .null, "adjusted": false,
                         "beat_benchmark": .null, "error": error])
            if !Py.falsy(error) { missing.append(str(it["name"])) }
        }
        let actionNotes = try await applyActions(&rows, byMarket, data)
        for i in rows.indices {
            let benchChange = byMarket[str(rows[i]["market"])]?["benchmark"]?.objectValue?["change_pct"]?.doubleValue
            if let chg = rows[i]["change_pct"]?.doubleValue, let benchChange {
                rows[i]["beat_benchmark"] = .bool(chg > benchChange)
            }
        }

        var summary: [JSONObject] = []
        for m in markets {
            guard let g = byMarket[m] else { continue }
            let mine = rows.filter { str($0["market"]) == m }
            if mine.isEmpty { continue }
            let values = mine.compactMap { $0["change_pct"]?.doubleValue }
            let benchChange = g["benchmark"]?.objectValue?["change_pct"]?.doubleValue
            let avg = values.isEmpty ? nil : Py.round(NP.mean(values), 2)
            var row = g
            row["count"] = .int(values.count)
            row["adjusted"] = .int(mine.filter { $0["adjusted"] == .bool(true) }.count)
            row["left_out"] = .int(mine.filter { $0["raw_change_pct"] != .null && $0["change_pct"] == .null }.count)
            row["avg_change_pct"] = avg.map(JSON.double) ?? .null
            row["median_change_pct"] = values.isEmpty ? .null : .double(Py.round(NP.median(values), 2))
            row["up"] = .int(values.filter { $0 > 0 }.count)
            row["down"] = .int(values.filter { $0 < 0 }.count)
            row["beat"] = .int(mine.filter { $0["beat_benchmark"] == .bool(true) }.count)
            row["excess_pct"] = avg.flatMap { a in benchChange.map { .double(Py.round(a - $0, 2)) } } ?? .null
            summary.append(row)
        }

        let comparable = summary.contains { $0["comparable"] == .bool(true) }
        var notes: [String] = []
        if !comparable {
            notes.append("这条记录和现在还是同一个交易日的数据，还没有可比的数据；过一个交易日以后再来看。")
        } else if !summary.allSatisfy({ $0["comparable"] == .bool(true) }) {
            notes.append("有的市场和记录时还是同一个交易日，那部分还没有可比的数据。")
        }
        if !missing.isEmpty {
            notes.append("\(missing.count) 只取不到现在的价格（可能停牌、退市或者代码变了），没有算进去："
                         + missing.prefix(5).joined(separator: "、"))
        }
        notes += actionNotes + [trackPriceNote, trackWeightNote, trackSampleNote]
        let created = record["created_at"] ?? .null
        var days: JSON = .null
        if case .int = created, let c = created.doubleValue {
            days = .int(Int(((Date().timeIntervalSince1970 - c) / 86400).rounded(.down)))
        } else if case let .double(c) = created, c.isFinite {
            days = .int(Int(((Date().timeIntervalSince1970 - c) / 86400).rounded(.down)))
        }
        return [
            "type": "screen_track",
            "id": record["id"] ?? .null,
            "title": record["title"] ?? .null,
            "created_at": created,
            "as_of": record["as_of"] ?? .null,
            "days": days,
            "comparable": .bool(comparable),
            "items": .array(rows.map(JSON.object)),
            "summary": .array(summary.map(JSON.object)),
            "notes": .array(notes.map(JSON.string)),
            "disclaimer": .string(disclaimer),
            "elapsed_ms": .int(Int(Date().timeIntervalSince(started) * 1000)),
        ]
    }
}
