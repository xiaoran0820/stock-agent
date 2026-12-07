import Foundation

/// 选股的请求不合法（提示直接给用户看，接口回 400）。
public struct ScreenError: Error, CustomStringConvertible {
    public let message: String
    init(_ message: String) { self.message = message }
    public var description: String { message }
}

/// 一次选股的请求（字段的类型已经由接口按 pydantic 的规矩校验过）。
public struct ScreenRequest {
    public var universe: String
    public var preset: String?
    public var params: JSONObject?
    /// 自己搭的条件：[{field, op, value}]；nil 是没给
    public var conditions: JSON?
    public var tech: String?
    public var sort: JSON?
    public var limit: Int = Screen.defaultLimit
    /// 剔除项的 id 列表；nil 用默认的
    public var exclude: JSON?

    public init(universe: String) { self.universe = universe }
}

/// 选股：在一个股票池里按写明的条件筛，列出此刻符合条件的股票，以及每只凭哪几个数字入选。对应 Python 版 screen.py。
///
/// 这是按规则机械地算出来的结果，不是投资建议，也不预测涨跌。说明文字（字段、股票池、内置选股策略的规则、逻辑、局限、
/// 免责说明）都在共用数据表 shared.json 的 screen.meta 里，由 Python 版导出；这里只有算法和动态拼出来的句子。
///
/// 两段式，对数据源克制：
/// 1. 快照：把股票池的排行榜整池取回来，在内存里筛（DataService.board，有缓存）。指数池只取成分股名单，
///    数据从全部 A 股的快照里对。
/// 2. 补充：要用到快照里没有的数时，只对第一段排在前面的若干只去补：52 周高低点（批量行情，最多 quoteLimit 只）；
///    技术条件（逐只顺序取日 K，最多 techLimit 只，按最近一根完整的日 K 判断）。
public enum Screen {
    static let shared: JSON = Shared.data["screen"] ?? .null
    /// GET /api/screen/meta 的全部内容
    public static let meta: JSON = shared["meta"] ?? .null

    static func limit(_ key: String) -> Int { meta["limits"]?[key]?.intValue ?? 0 }
    public static let defaultLimit = limit("default_limit")
    static let maxLimit = limit("max_limit")
    static let maxConditions = limit("max_conditions")
    static let quoteLimit = limit("quote_limit")
    static let techLimit = limit("tech_limit")
    static let disclaimer = meta["disclaimer"]?.stringValue ?? ""

    // MARK: - 字段、股票池、剔除项、内置策略（来自 shared.json）

    struct Field {
        let key: String, label: String, unit: String, kind: String
        let markets: [String]
        let digits: Int
        let json: JSON
    }

    struct Universe {
        let id: String, name: String, market: String
        /// 基准指数（自选股是空的：按每只股票所在的市场取）
        let benchmark: String, benchmarkName: String
        let board: String, index: String, segment: String
        let minTotal: Int
    }

    struct ParamDef {
        let name: String, label: String
        let defaultValue: JSON
        let min: Double?, max: Double?
    }

    struct Preset {
        let id: String, title: String, logic: String
        let limitations: [JSON]
        let params: [ParamDef]
        let columns: [String], markets: [String]
    }

    static let fields: [Field] = (meta["fields"]?.arrayValue ?? []).map { f in
        Field(key: f["key"]?.stringValue ?? "", label: f["label"]?.stringValue ?? "", unit: f["unit"]?.stringValue ?? "",
              kind: f["kind"]?.stringValue ?? "", markets: (f["markets"]?.arrayValue ?? []).compactMap(\.stringValue),
              digits: f["digits"]?.intValue ?? 2, json: f)
    }
    static let fieldByKey: [String: Field] = Dictionary(fields.map { ($0.key, $0) }, uniquingKeysWith: { a, _ in a })

    static let universes: [Universe] = {
        let inner = (shared["universes"]?.arrayValue ?? []).compactMap(\.objectValue)
        return (meta["universes"]?.arrayValue ?? []).map { u in
            let id = u["id"]?.stringValue ?? ""
            let more = inner.first { $0["id"]?.stringValue == id } ?? [:]
            let market = u["market"]?.stringValue ?? ""
            let bench = market == "MIXED" ? nil : u["benchmark"]
            return Universe(id: id, name: u["name"]?.stringValue ?? "", market: market,
                            benchmark: bench?["symbol"]?.stringValue ?? "", benchmarkName: bench?["name"]?.stringValue ?? "",
                            board: more["board"]?.stringValue ?? "", index: more["index"]?.stringValue ?? "",
                            segment: more["segment"]?.stringValue ?? "", minTotal: more["min_total"]?.intValue ?? 1)
        }
    }()
    static func universe(_ id: String) -> Universe? { universes.first { $0.id == id } }

    /// 各市场的基准指数（自选股按每只股票所在的市场取）：市场 -> (代码, 名字)
    static let benchmarks: [(String, String, String)] = {
        let watch = (meta["universes"]?.arrayValue ?? []).first { $0["market"]?.stringValue == "MIXED" }
        return (watch?["benchmark"]?.objectValue?.pairs ?? []).map {
            ($0.key, $0.value["symbol"]?.stringValue ?? "", $0.value["name"]?.stringValue ?? "")
        }
    }()

    static let presets: [Preset] = (meta["presets"]?.arrayValue ?? []).map { p in
        Preset(id: p["id"]?.stringValue ?? "", title: p["title"]?.stringValue ?? "", logic: p["logic"]?.stringValue ?? "",
               limitations: p["limitations"]?.arrayValue ?? [],
               params: (p["params"]?.arrayValue ?? []).map { d in
                   ParamDef(name: d["name"]?.stringValue ?? "", label: d["label"]?.stringValue ?? "",
                            defaultValue: d["default"] ?? .null, min: d["min"]?.doubleValue, max: d["max"]?.doubleValue)
               },
               columns: (p["columns"]?.arrayValue ?? []).compactMap(\.stringValue),
               markets: (p["markets"]?.arrayValue ?? []).compactMap(\.stringValue))
    }
    static func preset(_ id: String) -> Preset? { presets.first { $0.id == id } }

    static let ops: [(String, String)] = (meta["ops"]?.arrayValue ?? []).map {
        ($0["op"]?.stringValue ?? "", $0["label"]?.stringValue ?? "")
    }
    static let directions: [(String, String)] = (meta["directions"]?.arrayValue ?? []).map {
        ($0["direction"]?.stringValue ?? "", $0["label"]?.stringValue ?? "")
    }
    static let exclusions: [(id: String, label: String, isDefault: Bool)] = (meta["exclusions"]?.arrayValue ?? []).map {
        ($0["id"]?.stringValue ?? "", $0["label"]?.stringValue ?? "", $0["default"]?.boolValue ?? false)
    }
    static let exclusionIDs: [String] = exclusions.map(\.id)

    // MARK: - 条件和排序

    struct Condition {
        let field: String
        let op: String
        /// 数值（Python 那边是 int 的这里也是 .int）；between 时是 [下限, 上限]
        let value: JSON
        var note = ""

        init(_ field: String, _ op: String, _ value: JSON, _ note: String = "") {
            self.field = field
            self.op = op
            self.value = value
            self.note = note
        }

        /// 符合返回 true，不符合 false，缺数据 nil。
        func check(_ row: JSONObject) -> Bool? {
            guard let v = Screen.number(row, field) else { return nil }
            if op == "between" {
                let lo = value[0]?.doubleValue ?? .nan, hi = value[1]?.doubleValue ?? .nan
                return lo <= v && v <= hi
            }
            let x = value.doubleValue ?? .nan
            switch op {
            case ">": return v > x
            case ">=": return v >= x
            case "<": return v < x
            default: return v <= x
            }
        }

        func text(_ market: String) -> String {
            let f = Screen.fieldByKey[field]!
            let body: String
            if op == "between" {
                body = "\(f.label) 在 \(Screen.fmt(f, value[0]?.doubleValue ?? 0, market)) ~ \(Screen.fmt(f, value[1]?.doubleValue ?? 0, market)) 之间"
            } else {
                let opLabel = Screen.ops.first { $0.0 == op }?.1 ?? op
                body = "\(f.label) \(opLabel) \(Screen.fmt(f, value.doubleValue ?? 0, market))"
            }
            return body + (note.isEmpty ? "" : "（\(note)）")
        }

        var json: JSON { ["field": .string(field), "op": .string(op), "value": value] }
    }

    struct Sort: Equatable {
        let field: String
        var direction = "desc"

        init(_ field: String, _ direction: String = "desc") {
            self.field = field
            self.direction = direction
        }

        func text() -> String {
            "按「\(Screen.fieldByKey[field]!.label)」\(Screen.directions.first { $0.0 == direction }?.1 ?? direction)排"
        }

        var json: JSON { ["field": .string(field), "direction": .string(direction)] }
    }

    /// 行里的数：没有、不是数、NaN、无穷大都当缺数据
    static func number(_ row: JSONObject, _ key: String) -> Double? {
        guard let v = row[key]?.doubleValue, v.isFinite else { return nil }
        return v
    }

    static func fmt(_ f: Field, _ v: Double, _ market: String) -> String {
        if f.kind == "money" {
            let unit = ["CN": "亿元", "HK": "亿港元"][market] ?? "亿（本币）"
            return "\(Py.general(v / 1e8)) \(unit)"
        }
        if f.unit == "%" { return "\(Py.general(v))%" }
        if f.unit == "倍" { return "\(Py.general(v)) 倍" }
        if f.kind == "price" {
            return Py.strip("\(Py.general(v)) \(market == "HK" ? "港元" : market == "CN" ? "元" : "")")
        }
        return Py.general(v)
    }

    /// 数值参数：布尔、列表这些不行；字符串要能读成数；NaN、无穷大不行。
    static func number(_ v: JSON, _ what: String) throws -> Double {
        switch v {
        case .int, .double, .string: break
        default: throw ScreenError("\(what) 应为数字")
        }
        guard let x = Py.float(v) else {
            throw ScreenError("\(what) 应为数字，收到 \(Py.repr(.string(Py.prefix(Py.str(v), 20))))")
        }
        if !x.isFinite { throw ScreenError("\(what) 不是有效数字") }
        return x
    }

    /// 校验页面 / 助手给的条件：[{field, op, value}]，value 在 op 为 between 时是 [下限, 上限]。
    static func parseConditions(_ items: JSON) throws -> [Condition] {
        guard case let .array(list) = items else {
            throw ScreenError("conditions 应为条件列表，例如 [{\"field\": \"pe_ttm\", \"op\": \"<\", \"value\": 15}]")
        }
        if list.isEmpty { throw ScreenError("至少要有一个条件") }
        if list.count > maxConditions { throw ScreenError("条件最多 \(maxConditions) 个") }
        var out: [Condition] = []
        for (n, item) in list.enumerated() {
            let i = n + 1
            guard case let .object(it) = item else { throw ScreenError("第 \(i) 个条件应为对象：{field, op, value}") }
            let key = Py.prefix(pyStr(it["field"]), 40), op = Py.prefix(pyStr(it["op"]), 10)
            guard let f = fieldByKey[key] else {
                throw ScreenError("第 \(i) 个条件的字段 \(Py.repr(.string(key))) 不认识，可用：\(fields.map(\.key).joined(separator: "、"))")
            }
            guard ops.contains(where: { $0.0 == op }) else {
                throw ScreenError("第 \(i) 个条件的比较符 \(Py.repr(.string(op))) 不认识，可用：\(ops.map(\.0).joined(separator: "、"))")
            }
            let label = "第 \(i) 个条件（\(f.label)）的数值"
            if op == "between" {
                guard case let .array(pair)? = it["value"], pair.count == 2 else { throw ScreenError("\(label)应为 [下限, 上限]") }
                let lo = try number(pair[0], label), hi = try number(pair[1], label)
                if lo > hi { throw ScreenError("\(label)的下限大于上限") }
                out.append(Condition(key, op, [.double(lo), .double(hi)]))
            } else {
                out.append(Condition(key, op, .double(try number(it["value"] ?? .null, label))))
            }
        }
        return out
    }

    /// str(x or "")
    static func pyStr(_ v: JSON?) -> String {
        guard let v, !Py.falsy(v) else { return "" }
        return Py.str(v)
    }

    static func parseSort(_ spec: JSON?) throws -> Sort? {
        guard let spec else { return nil }
        switch spec {
        case .null: return nil
        case let .object(o) where o.isEmpty: return nil
        case let .string(s) where s.isEmpty: return nil
        case .object: break
        default: throw ScreenError("sort 应为对象：{field, direction}")
        }
        let key = Py.prefix(pyStr(spec["field"]), 40)
        let given = spec["direction"].flatMap { Py.falsy($0) ? nil : Py.str($0) } ?? "desc"
        let direction = Py.prefix(given.lowercased(), 10)
        if fieldByKey[key] == nil { throw ScreenError("排序字段 \(Py.repr(.string(key))) 不认识") }
        if !directions.contains(where: { $0.0 == direction }) {
            throw ScreenError("排序方向只能是 asc（从低到高）或 desc（从高到低）")
        }
        return Sort(key, direction)
    }

    // MARK: - 内置策略

    struct Plan {
        var conditions: [Condition]
        var sort: Sort
        /// 排序字段要到第二段才有时，第一段先按这个排
        var preSort: Sort?
    }

    /// 内置策略在给定参数下的条件和排序（规则的文字在 shared.json 的 plans 里也有一份，测试核对两边一样）。
    static func build(_ id: String, _ p: [String: Double], _ market: String) -> Plan {
        func v(_ name: String) -> Double { p[name] ?? 0 }
        switch id {
        case "value":
            var conds = [Condition("pe_ttm", ">", 0, "排除亏损股"), Condition("pe_ttm", "<=", .double(v("pe_max"))),
                         Condition("pb", ">", 0), Condition("pb", "<=", .double(v("pb_max")))]
            if v("cap_min_yi") > 0 { conds.append(Condition("market_cap", ">=", .double(v("cap_min_yi") * 1e8))) }
            return Plan(conditions: conds, sort: Sort("pe_ttm", "asc"))
        case "momentum":
            return Plan(conditions: [Condition("chg_60d_pct", ">=", .double(v("d60_min"))), Condition("chg_20d_pct", ">", 0),
                                     Condition("chg_5d_pct", "<=", .double(v("d5_max")), "最近一周没有过热")],
                        sort: Sort("chg_60d_pct", "desc"))
        case "volume_surge":
            return Plan(conditions: [Condition("change_pct", ">=", .double(v("change_min"))),
                                     Condition("volume_ratio", ">=", .double(v("vr_min"))),
                                     Condition("turnover_pct", "between", [.double(v("turnover_min")), .double(v("turnover_max"))])],
                        sort: Sort("volume_ratio", "desc"))
        case "oversold":
            return Plan(conditions: [Condition("chg_60d_pct", "<=", .double(v("d60_max"))),
                                     Condition("chg_5d_pct", ">", .double(v("d5_min")), "开始回升"),
                                     Condition("pe_ttm", ">", 0, "排除亏损股")],
                        sort: Sort("chg_60d_pct", "asc"))
        case "money_flow":
            return Plan(conditions: [Condition("main_net_ratio_pct", ">=", .double(v("ratio_min"))), Condition("change_pct", ">", 0),
                                     Condition("amount", ">=", .double(v("amount_min_yi") * 1e8), "成交太少的不算")],
                        sort: Sort("main_net_ratio_pct", "desc"))
        case "small_cap":
            return Plan(conditions: [Condition("float_market_cap", "<=", .double(v("cap_max_yi") * 1e8)),
                                     Condition("pe_ttm", ">", 0, "排除亏损股")],
                        sort: Sort("float_market_cap", "asc"))
        case "reversal":
            return Plan(conditions: [Condition("chg_20d_pct", "<=", .double(v("d20_max"))),
                                     Condition("volume_ratio", "<=", .double(v("vr_max")), "没有放量")],
                        sort: Sort("chg_20d_pct", "asc"))
        default:            // near_high
            var conds = market == "CN" ? [Condition("chg_60d_pct", ">", 0, "近一个季度在涨")] : []
            conds.append(Condition("pct_from_high_52w", ">=", .double(-v("within_pct"))))
            return Plan(conditions: conds, sort: Sort("pct_from_high_52w", "desc"),
                        preSort: market == "CN" ? Sort("chg_52w_pct", "desc") : Sort("market_cap", "desc"))
        }
    }

    static func normalize(_ preset: Preset, _ given: JSONObject?) throws -> [String: Double] {
        let params = given ?? [:]
        let known = preset.params.map(\.name)
        let unknown = params.keys.filter { !known.contains($0) }
        if !unknown.isEmpty {
            throw ScreenError("选股策略「\(preset.title)」没有参数 \(Py.repr(.array(unknown.map(JSON.string))))，"
                              + "可用：\(Py.repr(.array(known.sorted().map(JSON.string))))")
        }
        var out: [String: Double] = [:]
        for p in preset.params {
            let x = try number(params[p.name] ?? p.defaultValue, "参数 \(p.name)（\(p.label)）")
            if (p.min != nil && x < p.min!) || (p.max != nil && x > p.max!) {
                throw ScreenError("参数 \(p.name)（\(p.label)）应在 \(Py.general(p.min ?? 0)) ~ \(Py.general(p.max ?? 0)) 之间，收到 \(Py.general(x))")
            }
            out[p.name] = x
        }
        if preset.id == "volume_surge", out["turnover_min"]! > out["turnover_max"]! {
            throw ScreenError("换手率下限不能大于上限")
        }
        return out
    }

    /// 规范化后的参数，按定义的顺序（接口返回里 preset.params 的样子）
    static func paramsJSON(_ preset: Preset, _ p: [String: Double]) -> JSON {
        .object(JSONObject(preset.params.map { ($0.name, .double(p[$0.name]!)) }))
    }

    /// 字段在这个池里第几段才有：1 快照里就有；2 要逐只查批量行情；0 这个池没有。
    static func stage(_ u: Universe, _ key: String) -> Int {
        let markets = fieldByKey[key]?.markets ?? []
        if u.market == "MIXED" { return markets.contains("QUOTE") ? 1 : 0 }
        if markets.contains(u.market) { return 1 }
        return markets.contains("QUOTE") ? 2 : 0
    }

    // MARK: - 取数

    /// 批量行情 -> 和排行榜一样的字段。
    static func quoteRow(_ q: JSONObject) -> JSONObject {
        var row = JSONObject()
        for k in ["symbol", "name", "market", "kind", "price", "change", "change_pct", "amplitude_pct", "turnover_pct",
                  "volume_ratio", "amount", "market_cap", "float_market_cap", "pe_ttm", "pb", "volume"] {
            row[k] = q[k] ?? .null
        }
        row = row.merging(from52w(q))
        row["suspended"] = .bool(q["volume"]?.doubleValue == 0)
        row["board"] = .string(Markets.names[q["market"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""] ?? "")
        return row
    }

    static func from52w(_ q: JSONObject) -> JSONObject {
        func truthy(_ key: String) -> Double? {
            guard let v = q[key]?.doubleValue, v != 0 else { return nil }
            return v
        }
        let price = truthy("price"), hi = truthy("high_52w"), lo = truthy("low_52w")
        return ["pct_from_high_52w": JSON(price.flatMap { p in hi.map { (p / $0 - 1) * 100 } }),
                "pct_from_low_52w": JSON(price.flatMap { p in lo.map { (p / $0 - 1) * 100 } })]
    }

    struct Pool {
        var rows: [JSONObject]
        var size: Int
        var fetchedAt: Double?
        var intraday = false
        var notes: [String] = []
    }

    static func loadPool(_ u: Universe, _ watchlist: [JSONObject], _ data: DataService) async throws -> Pool {
        if u.id == "watchlist" {
            let items = watchlist.filter { $0["kind"]?.stringValue != "index" }
            let skipped = watchlist.count - items.count
            let quotes = items.isEmpty ? [] : try await data.quotes(items.map { Py.str($0["symbol"] ?? .null) })
            func failed(_ q: JSONObject) -> Bool { q["error"].map { !Py.falsy($0) } ?? false }
            let rows = quotes.filter { !failed($0) }.map(quoteRow)
            var notes: [String] = []
            if skipped > 0 { notes.append("自选股里有 \(skipped) 个指数，不参加选股") }
            let bad = quotes.filter(failed).map { Py.str($0["symbol"] ?? .null) }
            if !bad.isEmpty { notes.append("\(bad.count) 只没有取到行情：\(bad.prefix(5).joined(separator: "、"))") }
            if rows.isEmpty {
                throw ScreenError(items.isEmpty ? "自选股里没有可以参加选股的股票" : "自选股的行情都没有取到，请稍后再试")
            }
            let now = data.clock()
            // 和排行榜那条路一样，含午休
            let pending = Set(rows.compactMap { $0["market"]?.stringValue }).contains { MarketHours.dayBarPending($0, now: now) }
            return Pool(rows: rows, size: items.count, fetchedAt: Date().timeIntervalSince1970, intraday: pending, notes: notes)
        }
        let snap = try await data.board(u.market, u.board,
                                        minTotal: u.market == "CN" ? (universe("a_all")?.minTotal ?? 1) : u.minTotal)
        var rows = snap.rows
        var notes: [String] = []
        var size = snap.total
        // 翻页时漏掉的股票，要说清是哪一份名单里的。快照漏的是全部 A 股（或港股主板）里的，不一定在这个池里：
        // 整池就是快照的，照实说；按板块分出来的说不准，写「可能有」；指数池逐只对过成分股，一只不缺就和它无关，
        // 不提（盘中选沪深300 时出过「股票池里有 1 只没有取到」，其实 300 只都在），缺了才提一句可能的原因。
        // 指数池自己的名单漏了，另说一条。
        if !u.index.isEmpty {
            let members = try await data.indexMembers(u.index, minTotal: u.minTotal)
            var bySymbol: [String: JSONObject] = [:]
            for r in rows { bySymbol[r["symbol"]?.stringValue ?? ""] = r }
            rows = members.symbols.compactMap { bySymbol[$0] }
            let lost = members.symbols.count - rows.count
            if members.missing > 0 { notes.append("翻页期间排名有变动，成分股名单里有 \(members.missing) 只没有取到") }
            if lost > 0 {
                notes.append("成分股里有 \(lost) 只在全部 A 股的快照里没有找到，没有参加筛选")
                if snap.missing > 0 {
                    notes.append("翻页期间排名有变动，全部 A 股里有 \(snap.missing) 只没有取到，缺的成分股可能就在其中")
                }
            }
            size = members.symbols.count
        } else if !u.segment.isEmpty {
            rows = rows.filter { $0["board"]?.stringValue == u.segment }
            size = rows.count
            if snap.missing > 0 {
                notes.append("翻页期间排名有变动，全部 A 股里有 \(snap.missing) 只没有取到，其中可能有\(u.segment)的股票")
            }
        } else if snap.missing > 0 {
            notes.append("翻页期间排名有变动，股票池里有 \(snap.missing) 只没有取到")
        }
        return Pool(rows: rows, size: size, fetchedAt: snap.fetchedAt, intraday: snap.intraday, notes: notes)
    }

    /// 各市场基准指数此刻的点位和行情时间（也用作「数据时间」）。取不到不影响选股。
    /// 市场按 A 股、港股、美股的顺序（Python 版从集合里取，顺序每次运行可能不同，自选股池的 as_of 跟着变）。
    static func fetchBenchmarks(_ markets: Set<String>, _ u: Universe, _ data: DataService) async throws -> JSONObject {
        let wanted: [(String, String, String)] = benchmarks.compactMap { m, sym, name in
            guard markets.contains(m) else { return nil }
            return u.benchmark.isEmpty ? (m, sym, name) : (m, u.benchmark, u.benchmarkName)
        }
        var out = JSONObject()
        let quotes: [JSONObject]
        do {
            quotes = try await data.quotes(wanted.map(\.1))
        } catch is DataError {
            return out
        }
        for ((m, sym, name), q) in zip(wanted, quotes) {
            let failed = q["error"].map { !Py.falsy($0) } ?? false
            guard !failed, let price = q["price"], !Py.falsy(price) else { continue }
            let shown = q["name"].flatMap { Py.falsy($0) ? nil : $0 } ?? .string(name)
            out[m] = ["symbol": .string(sym), "name": shown, "price": price, "time": q["time"] ?? .null]
        }
        return out
    }

    // MARK: - 运行

    /// Python 的 list.sort(key=_sort_key(...))：稳定排序，缺数据的排最后。
    static func sorted(_ rows: [JSONObject], by sort: Sort) -> [JSONObject] {
        let asc = sort.direction == "asc"
        let keyed = rows.enumerated().map { (i, r) -> (Int, Double, Int) in
            guard let v = number(r, sort.field) else { return (1, 0, i) }
            return (0, asc ? v : -v, i)
        }
        return keyed.sorted { a, b in (a.0, a.1, a.2) < (b.0, b.1, b.2) }.map { rows[$0.2] }
    }

    /// 技术条件写得对不对：拿一段假行情算一遍（和回测页「自定义条件」同一套表达式）。
    static func validateTech(_ text: String) throws -> String {
        let text = Py.strip(text)
        if text.isEmpty { return "" }
        var dates: [String] = []
        var day = Day(year: 2024, month: 1, day: 2)
        while dates.count < 40 {                              // pd.bdate_range("2024-01-02", periods=40)
            if day.weekday < 5 { dates.append(day.iso) }
            day = day + 1
        }
        var close = (0..<40).map { Double($0) * (2.0 / 39.0) + 9.0 }      // np.linspace(9.0, 11.0, 40)
        close[39] = 11.0
        let probe = Frame(dates: dates, open: Array(repeating: 10, count: 40), high: Array(repeating: 10.5, count: 40),
                          low: Array(repeating: 9.5, count: 40), close: close, volume: Array(repeating: 1e6, count: 40))
        do {
            _ = try Expr.evaluate(text, probe)
        } catch let error as ExprError {
            throw ScreenError("技术条件有误：\(error.message)")
        }
        return text
    }

    /// 跑一次选股。请求不合法抛 ScreenError（400），数据源出问题抛 DataError（502）。
    public static func run(_ req: ScreenRequest, watchlist: [JSONObject], data: DataService) async throws -> JSONObject {
        let started = Date()
        guard let u = universe(req.universe) else {
            throw ScreenError("没有名为 \(Py.repr(.string(req.universe))) 的股票池，可用：\(universes.map(\.id).joined(separator: "、"))")
        }
        let market = u.market
        let conditionsGiven = req.conditions.map { !$0.isNull } ?? false
        if (req.preset == nil) == !conditionsGiven {
            throw ScreenError("preset（内置选股策略）和 conditions（自己搭的条件）要给一个，而且只能给一个")
        }
        var preset: Preset?
        var params: [String: Double] = [:]
        let plan: Plan
        let sort: Sort
        var preSort: Sort?
        if let name = req.preset {
            guard let found = Self.preset(name) else {
                throw ScreenError("没有名为 \(Py.repr(.string(name))) 的选股策略，可用：\(presets.map(\.id).joined(separator: "、"))")
            }
            preset = found
            if !found.markets.contains(market) {
                throw ScreenError("「\(found.title)」要用到\(u.name)没有的数据，可以用在："
                                  + universes.filter { found.markets.contains($0.market) }.map(\.name).joined(separator: "、"))
            }
            params = try normalize(found, req.params)
            plan = build(found.id, params, market)
            sort = plan.sort
            preSort = plan.preSort
            if let s = req.sort, !Py.falsy(s) {
                throw ScreenError("内置选股策略的排序是规则的一部分，不能改；要换排序请用自己搭的条件")
            }
        } else {
            if let p = req.params, !p.isEmpty {
                throw ScreenError("params 只用于内置选股策略；自己搭条件时请直接写在 conditions 里")
            }
            let conds = try parseConditions(req.conditions ?? .null)
            sort = try parseSort(req.sort) ?? Sort("market_cap", "desc")
            plan = Plan(conditions: conds, sort: sort)
        }
        for key in plan.conditions.map(\.field) + [sort.field] where stage(u, key) == 0 {
            throw ScreenError("\(u.name)没有「\(fieldByKey[key]!.label)」这个数据")
        }
        let limit = req.limit
        if !(1 <= limit && limit <= maxLimit) { throw ScreenError("limit 应在 1 ~ \(maxLimit) 之间") }
        let exclude: Set<String>
        if let given = req.exclude, !given.isNull {
            guard case let .array(list) = given, list.allSatisfy({ exclusionIDs.contains(Py.str($0)) }) else {
                throw ScreenError("exclude 只能从这些里选：\(exclusionIDs.joined(separator: "、"))")
            }
            exclude = Set(list.map { Py.str($0) })
        } else {
            exclude = Set(exclusions.filter(\.isDefault).map(\.id))
        }
        let tech = try req.tech.map { $0.isEmpty ? "" : try validateTech($0) } ?? ""

        let pool = try await loadPool(u, watchlist, data)
        var notes = pool.notes
        // 开盘前（集合竞价时）成交量都还是 0，看起来像全部停牌：这时不按停牌剔除
        let suspended = pool.rows.filter { $0["suspended"].map { !Py.falsy($0) } ?? false }.count
        let ignoreSuspended = exclude.contains("suspended") && Double(suspended) > Double(pool.rows.count) * 0.5
        if ignoreSuspended { notes.append("现在多数股票的成交量还是 0（多半是开盘前），这次没有按停牌剔除") }
        var excluded = JSONObject()
        var kept: [JSONObject] = []
        for r in pool.rows {
            if let why = excludedBy(r, exclude, ignoreSuspended) {
                excluded[why] = .int((excluded[why]?.intValue ?? 0) + 1)
            } else {
                kept.append(r)
            }
        }

        let first = plan.conditions.filter { stage(u, $0.field) == 1 }
        let second = plan.conditions.filter { stage(u, $0.field) == 2 }
        var lacking: [(String, Int)] = []                     // 按第一次出现的顺序
        func lack(_ key: String) {
            if let i = lacking.firstIndex(where: { $0.0 == key }) { lacking[i].1 += 1 } else { lacking.append((key, 1)) }
        }
        var matched: [JSONObject] = []
        for r in kept {
            var ok = true
            for c in first {
                let res = c.check(r)
                if res == nil { lack(c.field) }
                if res != true {
                    ok = false
                    break
                }
            }
            if ok { matched.append(r) }
        }
        let stage1Count = matched.count

        let sortIsFirstStage = stage(u, sort.field) == 1
        let order = sortIsFirstStage ? sort : (preSort ?? Sort("market_cap", "desc"))
        matched = sorted(matched, by: order)
        var checkedQuotes: Int?
        if !second.isEmpty || stage(u, sort.field) == 2 {
            let head = Array(matched.prefix(quoteLimit))
            if matched.count > quoteLimit {
                notes.append("第一段符合的有 \(matched.count) 只，52 周高低点只查了\(order.text())的前 \(quoteLimit) 只")
            }
            var quotes: [String: JSONObject] = [:]
            for q in try await data.quotes(head.map { Py.str($0["symbol"] ?? .null) })
            where !(q["error"].map { !Py.falsy($0) } ?? false) {
                quotes[Py.str(q["symbol"] ?? .null)] = q
            }
            var enriched: [JSONObject] = []
            for r0 in head {
                var r = r0
                if let q = quotes[Py.str(r0["symbol"] ?? .null)] {
                    var withPrice = q
                    let own = r0["price"].flatMap { Py.falsy($0) ? nil : $0 }
                    withPrice["price"] = own ?? q["price"] ?? .null
                    r = r.merging(from52w(withPrice))
                } else {
                    r = r.merging(["pct_from_high_52w": .null, "pct_from_low_52w": .null])
                }
                let res = second.map { $0.check(r) }
                for (c, x) in zip(second, res) where x == nil { lack(c.field) }
                if res.allSatisfy({ $0 == true }) { enriched.append(r) }
            }
            matched = sorted(enriched, by: sort)
            checkedQuotes = head.count
        } else if order != sort {
            matched = sorted(matched, by: sort)
        }

        var techInfo: JSON = .null
        if !tech.isEmpty {
            let (passed, info, techNotes) = try await applyTech(matched, tech, data)
            matched = passed
            techInfo = info
            notes += techNotes
        }

        for (key, n) in lacking { notes.append("\(n) 只缺少「\(fieldByKey[key]!.label)」的数据，按不符合处理") }
        var markets = Set(pool.rows.compactMap { $0["market"]?.stringValue })
        if markets.isEmpty { markets = [market] }
        let bench = try await fetchBenchmarks(markets, u, data)
        if pool.intraday { notes.insert("今天的数据还没定下来（交易时段、午休，或者刚收盘、收盘价和成交量还在更新时取的），之后还会变", at: 0) }
        notes.append("数据来自腾讯财经的排行榜和行情接口（没有公开文档，可能延迟、改版或限流）；近 N 日涨跌幅是含分红的复权口径。")
        let columns = columnKeys(preset, plan, u)
        let items = matched.prefix(limit).map { item($0, columns) }
        let rules = ruleTexts(u, pool.size, exclude, plan, sort, preSort, limit, tech, checkedQuotes, market)
        let asOf = bench.values.first { $0["time"].map { !Py.falsy($0) } ?? false }?["time"] ?? .null
        let now = data.clock()
        let fetched = LocalTime(Date(timeIntervalSince1970: (pool.fetchedAt ?? 0) != 0 ? pool.fetchedAt! : Date().timeIntervalSince1970),
                                Markets.cnTimeZone).isoSeconds
        let statusMarkets = markets.sorted().filter { Markets.all.contains($0) }
        let presetJSON: JSON = preset.map {
            ["id": .string($0.id), "title": .string($0.title), "params": paramsJSON($0, params)]
        } ?? .null
        let limitations: JSON = preset.map { .array($0.limitations) }
            ?? ["自己搭的条件没有经过任何检验；同一段行情上反复调条件、挑结果最好看的那组，等于事后挑选。"]
        return [
            "type": "screen",
            "id": .null,
            "title": .string("\(u.name) · \(preset?.title ?? "自定义条件")"),
            "universe": ["id": .string(u.id), "name": .string(u.name), "market": .string(market), "size": .int(pool.size)],
            "preset": presetJSON,
            "conditions": .array(plan.conditions.map(\.json)),
            "sort": sort.json,
            "tech": tech.isEmpty ? .null : .string(tech),
            "exclude": .array(exclude.sorted().map(JSON.string)),
            "limit": .int(limit),
            "rules": .array(rules.map(JSON.string)),
            "columns": .array(columns.map { fieldByKey[$0]!.json }),
            "items": .array(items.map(JSON.object)),
            "counts": ["pool": .int(pool.size), "scanned": .int(kept.count), "excluded": .object(excluded),
                       "matched_first_stage": .int(stage1Count), "checked_quotes": JSON(checkedQuotes),
                       "checked_tech": techInfo, "matched": .int(matched.count), "shown": .int(items.count)],
            "as_of": asOf,
            "fetched_at": .string(fetched),
            "intraday": .bool(pool.intraday),
            "market_status": .array(statusMarkets.map { MarketHours.status($0, now: now) }),
            "benchmarks": .object(bench),
            "logic": preset.map { .string($0.logic) } ?? .null,
            "limitations": limitations,
            "notes": .array(notes.map(JSON.string)),
            "disclaimer": .string(disclaimer),
            "elapsed_ms": .int(Int(Date().timeIntervalSince(started) * 1000)),
        ]
    }

    static func excludedBy(_ row: JSONObject, _ which: Set<String>, _ ignoreSuspended: Bool) -> String? {
        let name = row["name"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""
        // 只有 A 股有 ST 标记；港股、美股的名字里带 ST 是别的意思
        if which.contains("st"), row["market"]?.stringValue == "CN", name.uppercased().contains("ST") || name.contains("退") {
            return "st"
        }
        if which.contains("suspended"), row["suspended"].map({ !Py.falsy($0) }) ?? false, !ignoreSuspended { return "suspended" }
        if which.contains("new"), row["market"]?.stringValue == "CN",
           let head = name.unicodeScalars.first, head == "N" || head == "C" {
            return "new"
        }
        if which.contains("bj"), Py.str(row["symbol"] ?? .string("")).hasSuffix(".BJ") { return "bj" }
        return nil
    }

    /// 技术条件：只对前 techLimit 只逐只取日 K（顺序，不并发），按最近一根完整的日 K 判断。
    static func applyTech(_ rows: [JSONObject], _ tech: String, _ data: DataService) async throws -> ([JSONObject], JSON, [String]) {
        let need = min(max(60, try Expr.maxWindow(tech) * 3 + 5), 1600)
        let head = rows.prefix(techLimit)
        var kept: [JSONObject] = [], failed: [String] = [], notesSeen: [String] = []
        var intradayDropped = false
        for r in head {
            let name = Py.str(r["name"] ?? .null)
            let hist: History, bars: History, ok: Bool
            do {
                let sym = try Symbol.parse(Py.str(r["symbol"] ?? .null))
                let today = Day.today(data.clock(), Markets.timeZone(sym.market))
                hist = try await data.history(sym, start: today - 10, end: nil, warmupDays: need)
                let (complete, dropped) = data.completeBars(hist, market: sym.market)
                bars = complete
                intradayDropped = intradayDropped || dropped
                if bars.count < 2 { throw DataError("K 线太少") }
                ok = try Expr.evaluate(tech, Frame(bars)).last ?? false
            } catch let error as DataError {
                failed.append("\(name)（\(error.message)）")
                continue
            } catch is SymbolError, is ExprError, is StrategyError, is BacktestError {
                failed.append(name)                           // Python 那边的 ValueError
                continue
            }
            if !hist.note.isEmpty && !notesSeen.contains(hist.note) { notesSeen.append(hist.note) }
            if ok {
                var row = r
                row["tech_as_of"] = .string(bars.dates[bars.count - 1])
                kept.append(row)
            }
        }
        var notes: [String] = []
        if rows.count > techLimit {
            notes.append("技术条件只检查了排在前面的 \(techLimit) 只（共 \(rows.count) 只符合前面的条件），后面的没有检查")
        }
        if intradayDropped { notes.append("技术条件按上一个交易日收盘的日 K 判断（今天的日 K 还没定下来）") }
        if !failed.isEmpty {
            notes.append("\(failed.count) 只没取到日 K，没有判断技术条件：\(failed.prefix(3).joined(separator: "、"))")
        }
        notes += notesSeen.map { "技术条件：\($0)" }
        return (kept, ["checked": .int(head.count), "passed": .int(kept.count), "failed": .int(failed.count)], notes)
    }

    static func columnKeys(_ preset: Preset?, _ plan: Plan, _ u: Universe) -> [String] {
        let keys = (preset?.columns ?? []) + plan.conditions.map(\.field) + [plan.sort.field]
        var out: [String] = []
        for k in keys where k != "price" && k != "change_pct" && !out.contains(k) && stage(u, k) != 0 {
            out.append(k)
        }
        return Array(out.prefix(6))
    }

    /// 按字段的小数位数取整：0 位的是整数（Python 的 round(x) 给 int）
    static func rounded(_ key: String, _ v: JSON?) -> JSON {
        guard let x = v?.doubleValue, x.isFinite else { return .null }
        let digits = fieldByKey[key]?.digits ?? 2
        if digits == 0 {
            let r = Py.round(x, 0)
            return Int(exactly: r).map(JSON.int) ?? .double(r)
        }
        return .double(Py.round(x, digits))
    }

    static func item(_ r: JSONObject, _ columns: [String]) -> JSONObject {
        let market = r["market"]?.stringValue ?? ""
        var out: JSONObject = [
            "symbol": r["symbol"] ?? .null, "name": r["name"] ?? .null, "market": r["market"] ?? .null,
            "board": r["board"] ?? .null, "currency": JSON(Markets.currency[market]),
            "price": rounded("price", r["price"]), "change_pct": rounded("change_pct", r["change_pct"]),
            "values": .object(JSONObject(columns.map { ($0, rounded($0, r[$0])) })),
        ]
        if let asOf = r["tech_as_of"], !Py.falsy(asOf) { out["tech_as_of"] = asOf }
        return out
    }

    static func ruleTexts(_ u: Universe, _ size: Int, _ exclude: Set<String>, _ plan: Plan, _ sort: Sort, _ preSort: Sort?,
                          _ limit: Int, _ tech: String, _ checkedQuotes: Int?, _ market: String) -> [String] {
        var out = ["股票池：\(u.name)（\(size) 只）"]
        if !exclude.isEmpty {
            out.append("剔除：" + exclusions.filter { exclude.contains($0.id) }.map(\.label).joined(separator: "、"))
        }
        out += plan.conditions.map { $0.text(market) }
        if !tech.isEmpty { out.append("技术条件（按最近一根完整的日 K）：\(tech)") }
        if checkedQuotes != nil, let pre = preSort {
            out.append("52 周高低点要逐只查：先\(pre.text())，只查前 \(quoteLimit) 只")
        }
        out.append("\(sort.text())，取前 \(limit) 只")
        return out
    }
}
