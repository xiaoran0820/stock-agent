import Foundation

/// 腾讯网页版行情中心用的排行榜接口（选股的股票池）。对应 Python 版 data/tencent.py 的「排行榜」一节。
///
/// 没有公开文档，下面是 Python 版 2026-12-03 实测出来的规矩（照搬，不要自己重新试接口）：
/// - A 股：getBoardRankList?board_code=aStock（全部 A 股）/ 指数代码（sh000300 等，返回成分股）。
///   aStock 一页最多 200 只；指数代码只返回 10 个基本字段，只能用来取成分股名单。
///   sort_type 用 marketValue（全部 A 股）或 price（指数）：翻页期间排名变动小，不容易漏或重。
/// - 港股：getList?board_type=main，一页最多 20 只；要得更多时只给 20 只、total 也变成 20（不报错）。
/// - 美股：不支持。
/// 单位：A 股成交量是手、成交额和主力资金是万元；港股成交量是股、成交额是港元；市值都是亿。
/// 近 N 日、年初至今、52 周涨跌幅是含分红的复权口径，结束于最新价（盘中就是现价）。
extension Tencent {
    static let rankURL = ["CN": "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList",
                          "HK": "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hk/getList"]
    static let rankPageSize = ["CN": 200, "HK": 20]
    /// 接口字段 -> (内部名, 乘数)，顺序和 Python 版的 RANK_FIELDS 一样
    static let rankFields: [(String, String, Double)] = [
        ("zxj", "price", 1), ("zd", "change", 1), ("zdf", "change_pct", 1), ("zf", "amplitude_pct", 1),
        ("hsl", "turnover_pct", 1), ("lb", "volume_ratio", 1), ("pe_ttm", "pe_ttm", 1), ("pn", "pb", 1),
        ("zsz", "market_cap", 1e8), ("ltsz", "float_market_cap", 1e8), ("speed", "speed_pct", 1),
        ("zdf_d5", "chg_5d_pct", 1), ("zdf_d10", "chg_10d_pct", 1), ("zdf_d20", "chg_20d_pct", 1),
        ("zdf_d60", "chg_60d_pct", 1), ("zdf_y", "chg_ytd_pct", 1), ("zdf_w52", "chg_52w_pct", 1),
    ]
    static let cnMoney: [(String, String)] = [("turnover", "amount"), ("zljlr", "main_net_inflow"),
                                              ("zllr", "main_inflow"), ("zllc", "main_outflow")]
    static let cnBoard = ["GP-A": "主板", "GP-A-CYB": "创业板", "GP-A-KCB": "科创板"]

    /// 排行榜的一页，返回 (原始行, 接口说的总数)。接口报错或格式不对时抛 DataError，不自动重试。
    func rankPage(_ market: String, _ board: String, offset: Int, count: Int, sort: String) async throws -> ([JSONObject], Int) {
        var params: [(String, String)]
        switch market {
        case "CN": params = [("_appver", "11.17.0"), ("board_code", board)]
        case "HK": params = [("board_type", board)]
        default: throw DataError("\(market) 没有排行榜接口")
        }
        params += [("sort_type", sort), ("direct", "down"), ("offset", String(offset)), ("count", String(count))]
        let data = try await http.getJSON(Self.rankURL[market]!, params: params, timeout: 8, retries: 0)
        guard case let .object(body) = data, Self.isZero(body["code"]) else {
            let msg = data.objectValue.map { Py.str($0["msg"] ?? .null) } ?? ""
            let shown = Py.prefix(msg, 80)
            throw DataError("腾讯排行榜接口返回错误：\(shown.isEmpty ? "格式不对" : shown)")
        }
        guard case let .object(payload)? = body["data"], case let .array(list)? = payload["rank_list"] else {
            throw DataError("腾讯排行榜接口返回的格式不对")
        }
        guard let total = Self.pyInt(payload["total"] ?? .null) else { throw DataError("腾讯排行榜接口返回的总数不对") }
        return (list.compactMap(\.objectValue), total)
    }

    /// data.get("code") in (0, "0")（Python 里 0.0 和 False 也等于 0）
    private static func isZero(_ v: JSON?) -> Bool {
        switch v {
        case let .int(x)?: return x == 0
        case let .double(x)?: return x == 0
        case let .bool(x)?: return !x
        case let .string(s)?: return s == "0"
        default: return false
        }
    }

    /// int(payload.get("total") or 0)：假值当 0；小数向零取整；字符串要是整数写法。认不出的返回 nil。
    /// （Python 能读的大得离谱的数这里也当认不出：拿它翻页本来也翻不完）
    private static func pyInt(_ v: JSON) -> Int? {
        if Py.falsy(v) { return 0 }
        switch v {
        case let .int(x): return x
        case let .bool(x): return x ? 1 : 0
        case let .double(x): return x.isFinite ? Int(exactly: x.rounded(.towardZero)) : nil
        case let .string(s): return Int(Py.strip(s))
        default: return nil
        }
    }

    /// 排行榜里的数：空、"-"、"--"、读不出来的、NaN、无穷大都当没有。
    static func rankNum(_ row: JSONObject, _ key: String) -> Double? {
        guard let v = row[key] else { return nil }
        switch v {
        case .null: return nil
        case let .string(s) where s == "" || s == "-" || s == "--": return nil
        default: break
        }
        guard let x = Py.float(v), x.isFinite else { return nil }
        return x
    }

    /// 排行榜的一行 -> 统一字段（金额：元，成交量：股，百分比：百分数）。认不出代码的返回 nil。
    static func parseRankRow(_ market: String, _ row: JSONObject) -> JSONObject? {
        let code = row["code"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""
        guard let sym = try? Symbol.fromTencent(code), sym.market == market else { return nil }
        let name = row["name"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""
        let state = row["state"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""
        var out: JSONObject = ["symbol": .string(sym.canonical), "name": .string(Py.strip(name)), "market": .string(market),
                               "kind": .string(sym.kind), "suspended": .bool(state.uppercased() == "S")]
        for (src, key, mult) in rankFields {
            out[key] = JSON(rankNum(row, src).map { $0 * mult })
        }
        let vol = rankNum(row, "volume")
        if market == "CN" {
            out["volume"] = JSON(vol.map { $0 * 100 })                     // 手 -> 股
            for (src, key) in cnMoney {
                out[key] = JSON(rankNum(row, src).map { $0 * 1e4 })        // 万元 -> 元
            }
            let in5 = rankNum(row, "zllr_d5"), out5 = rankNum(row, "zllc_d5")
            out["main_net_inflow_5d"] = JSON(in5.flatMap { a in out5.map { (a - $0) * 1e4 } })
            let amount = out["amount"]?.doubleValue, net = out["main_net_inflow"]?.doubleValue
            out["main_net_ratio_pct"] = JSON(amount.flatMap { a in a != 0 ? net.map { $0 / a * 100 } : nil })
            out["board"] = .string(sym.exchange == "BJ" ? "北交所" : cnBoard[row["stock_type"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""] ?? "主板")
        } else {
            out["volume"] = JSON(vol)
            out["amount"] = JSON(rankNum(row, "turnover"))
            for key in ["main_net_inflow", "main_inflow", "main_outflow", "main_net_inflow_5d", "main_net_ratio_pct"] {
                out[key] = .null                                            // 港股的排行榜没有资金流向
            }
            out["board"] = "主板"
        }
        if out["volume"]?.doubleValue == 0 {
            out["suspended"] = true                       // 没有成交量：停牌，或者当天一笔都没成交
        }
        return out
    }
}
