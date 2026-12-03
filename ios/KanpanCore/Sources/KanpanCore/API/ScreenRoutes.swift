import Foundation

/// 选股、选股记录和策略信号的接口，对应 Python 版 server/app.py 的同名接口（提交 b7a3b98）。
/// 请求的校验照 pydantic 的模型（ScreenBody）和 FastAPI 的 Query：字段类型不对、缺了必填的、超长时回 422「请求参数不正确：字段」。
extension KanpanAPI {
    static let noScreenRun = "没有这条选股记录（可能已经删了）"

    func screenRun(_ params: [String: String]) throws -> JSONObject {
        guard let record = try store.getScreenRun(Py.prefix(params["rid"] ?? "", 40)) else {
            throw APIError(404, Self.noScreenRun)
        }
        return record
    }

    func registerScreenRoutes() {
        // 选股的说明：字段、比较方式、剔除项、内置选股策略和它们的规则（全部由 Python 版导出在 shared.json 里）
        router.get("/api/screen/meta") { _, _ in .json(Screen.meta) }

        router.post("/api/screen") { [unowned self] request, _ in
            var p = Params(body: try request.jsonBody())
            var req = ScreenRequest(universe: p.string("universe", maxLength: 20) ?? "")
            req.preset = p.string("preset", required: false, maxLength: 30)
            req.params = p.object("params", optional: true)
            req.conditions = p.objectList("conditions", maxItems: 30).map { .array($0.map(JSON.object)) }
            req.tech = p.string("tech", required: false, maxLength: 600)
            req.sort = p.object("sort", optional: true).map(JSON.object)
            req.limit = p.int("limit", default: Screen.defaultLimit)
            req.exclude = p.stringList("exclude", maxItems: 10).map { .array($0.map(JSON.string)) }
            let save = p.bool("save", default: true)
            try p.check()
            var result = try await Screen.run(req, watchlist: try store.watchlist(), data: data)
            // 一只都没选出来的不存：没有可以跟踪的。同一天同样的选股只留一条（Screen.recordKey）
            if save, let items = result["items"]?.arrayValue, !items.isEmpty {
                result["id"] = .string(try store.saveScreenRun(result, key: Screen.recordKey(result)))
            }
            return .json(.object(result))
        }

        router.get("/api/screen/runs") { [unowned self] request, _ in
            var p = Params(request)
            let limit = p.int("limit", default: 50, ge: 1, le: 200)
            try p.check()
            return .json(["items": .array(try store.listScreenRuns(limit: limit).map(JSON.object))])
        }

        router.get("/api/screen/runs/{rid}") { [unowned self] _, params in
            .json(.object(try screenRun(params)))
        }

        router.get("/api/screen/runs/{rid}/track") { [unowned self] _, params in
            .json(.object(try await Screen.track(try screenRun(params), data: data)))
        }

        router.delete("/api/screen/runs/{rid}") { [unowned self] _, params in
            guard try store.deleteScreenRun(Py.prefix(params["rid"] ?? "", 40)) else {
                throw APIError(404, Self.noScreenRun)
            }
            return .json(["ok": true])
        }

        router.get("/api/signals") { [unowned self] request, _ in
            var p = Params(request)
            let symbol = p.string("symbol", maxLength: 40)
            if symbol == "" { p.markBad("symbol") }        // min_length=1
            let strategy = p.string("strategy", required: false, maxLength: 40)
            let params = p.string("params", required: false, maxLength: Signals.maxParamsLen)
            try p.check()
            return .json(.object(try await Signals.forSymbol(symbol!, strategy: strategy, params: try Signals.parseParams(params),
                                                             data: data)))
        }

        router.get("/api/signals/watchlist") { [unowned self] request, _ in
            var p = Params(request)
            let strategy = p.string("strategy", maxLength: 40)
            if strategy == "" { p.markBad("strategy") }    // min_length=1
            let params = p.string("params", required: false, maxLength: Signals.maxParamsLen)
            try p.check()
            let given = try Signals.parseParams(params)
            return .json(.object(try await Signals.forWatchlist(try store.watchlist(), strategy: strategy!, params: given,
                                                                data: data)))
        }
    }
}
