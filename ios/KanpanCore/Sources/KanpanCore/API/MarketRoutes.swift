import Foundation

/// 行情、新闻、自选股的接口（阶段 1），对应 Python 版 server/app.py 的同名接口，字段名和类型一样。
extension KanpanAPI {
    func registerMarketRoutes() {
        router.get("/api/overview") { [unowned self] _, _ in
            .json(.object(try await data.overview()))
        }

        router.get("/api/search") { [unowned self] request, _ in
            var p = Params(request)
            let q = p.string("q", maxLength: 40)
            let limit = p.int("limit", default: 8, ge: 1, le: 12)
            try p.check()
            let results = try await data.search(q!, limit: limit).map { r -> JSON in
                var r = r
                r["market_name"] = .string(Markets.names[r["market"]?.stringValue ?? ""] ?? "")
                return .object(r)
            }
            return .json(["results": .array(results)])
        }

        router.get("/api/quotes") { [unowned self] request, _ in
            var p = Params(request)
            let symbols = p.string("symbols", maxLength: 600)
            try p.check()
            let items = Array(symbols!.components(separatedBy: ",").filter { !Py.strip($0).isEmpty }.prefix(40))
            let quotes = items.isEmpty ? [] : try await data.quotes(items)
            return .json(["quotes": .array(quotes.map(JSON.object))])
        }

        router.get("/api/history") { [unowned self] request, _ in
            var p = Params(request)
            let symbol = p.string("symbol", maxLength: 40)
            let period = p.string("period", default: "day")!
            let count = p.int("count", default: 250, ge: 20, le: 2000)
            try p.check()
            let span: [String: Double] = ["day": 1.6, "week": 7.5, "month": 31]
            guard let factor = span[period] else { throw APIError(400, "period 只能是 day / week / month") }
            let sym = try await data.resolve(symbol!)
            let today = Day.today(data.clock(), Markets.timeZone(sym.market))
            let start = today - (Int(Double(count) * factor) + 20)
            let hist = try await data.history(sym, start: start)
            let all = try DataService.resample(hist, period: period)
            let from = max(0, all.count - count)
            var bars: [JSON] = []
            for i in from..<all.count {
                bars.append([.string(all.dates[i]), .double(Py.round(all.open[i], 4)), .double(Py.round(all.high[i], 4)),
                             .double(Py.round(all.low[i], 4)), .double(Py.round(all.close[i], 4)),
                             .int(Int(all.volume[i]))])
            }
            var name = sym.canonical
            if let q = try? await data.quote(sym), let n = q["name"], !Py.falsy(n) { name = Py.str(n) }
            let firstDate = bars.first?[0]?.stringValue
            let events = hist.events.filter { firstDate != nil && ($0["date"]?.stringValue ?? "") >= firstDate! }
            return .json(["symbol": .string(sym.canonical), "name": .string(name), "market": .string(sym.market),
                          "kind": .string(sym.kind), "period": .string(period), "quality": .string(hist.quality),
                          "note": .string(hist.note), "bars": .array(bars), "events": .array(events.map(JSON.object))])
        }

        router.get("/api/minute") { [unowned self] request, _ in
            var p = Params(request)
            let symbol = p.string("symbol", maxLength: 40)
            try p.check()
            return .json(.object(try await data.minute(try await data.resolve(symbol!))))
        }

        router.get("/api/indicators") { [unowned self] request, _ in
            var p = Params(request)
            let symbol = p.string("symbol", maxLength: 40)
            try p.check()
            let sym = try await data.resolve(symbol!)
            let today = Day.today(data.clock(), Markets.timeZone(sym.market))
            let hist = try await data.history(sym, start: today - 420, warmupDays: 260)
            if hist.count < 30 { throw APIError(400, "历史数据不足，无法计算指标") }
            var out: JSONObject = ["symbol": .string(sym.canonical), "as_of": .string(hist.dates[hist.count - 1])]
            out = out.merging(Indicators.snapshot(high: hist.high, low: hist.low, close: hist.close, volume: hist.volume))
            return .json(.object(out))
        }

        router.get("/api/news/stock") { [unowned self] request, _ in
            var p = Params(request)
            let symbol = p.string("symbol", maxLength: 40)
            let limit = p.int("limit", default: 20, ge: 1, le: 50)
            try p.check()
            return .json(.object(try await data.stockNews(try await data.resolve(symbol!), limit: limit)))
        }

        router.get("/api/news/market") { [unowned self] request, _ in
            var p = Params(request)
            let limit = p.int("limit", default: 40, ge: 1, le: 100)
            let keyword = p.string("keyword", required: false, maxLength: 40)
            let important = p.bool("important", default: false)
            try p.check()
            return .json(.object(try await data.marketNews(limit: limit, keyword: keyword, importantOnly: important)))
        }

        router.get("/api/announcements") { [unowned self] request, _ in
            var p = Params(request)
            let symbol = p.string("symbol", maxLength: 40)
            let limit = p.int("limit", default: 15, ge: 1, le: 50)
            try p.check()
            return .json(.object(try await data.announcements(try await data.resolve(symbol!), limit: limit)))
        }

        router.get("/api/watchlist") { [unowned self] _, _ in .json(try await watchlistView()) }

        router.post("/api/watchlist") { [unowned self] request, _ in
            var p = Params(body: try request.jsonBody())
            let symbol = p.string("symbol", maxLength: 40)
            try p.check()
            let sym = try await data.resolve(symbol!)
            let q = try await data.quote(sym)
            try store.watchlistAdd(symbol: sym.canonical, name: q["name"]?.stringValue ?? "", market: sym.market, kind: sym.kind)
            return .json(try await watchlistView())
        }

        router.delete("/api/watchlist/{symbol}") { [unowned self] _, params in
            let sym = try await data.resolve(Py.prefix(params["symbol"] ?? "", 40))
            try store.watchlistRemove(sym.canonical)
            return .json(try await watchlistView())
        }
    }

    func watchlistView() async throws -> JSON {
        let items = try store.watchlist()
        var quotes: [String: JSONObject] = [:]
        if !items.isEmpty {
            for q in try await data.quotes(items.map { $0["symbol"]?.stringValue ?? "" }) {
                quotes[q["symbol"]?.stringValue ?? ""] = q
            }
        }
        return ["items": .array(items.map { item in
            var out = item
            out["quote"] = quotes[item["symbol"]?.stringValue ?? ""].map(JSON.object) ?? .null
            return .object(out)
        })]
    }
}
