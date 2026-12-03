import Foundation

/// 选股和策略信号的接口，对应 Python 版 server/app.py 的同名接口（提交 d58e547）。
/// 请求的校验照 pydantic 的模型（ScreenBody）和 FastAPI 的 Query：字段类型不对、缺了必填的、超长时回 422「请求参数不正确：字段」。
extension KanpanAPI {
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
            _ = p.bool("save", default: true)              // 存选股记录是第二阶段的事，这里只校验
            try p.check()
            return .json(.object(try await Screen.run(req, watchlist: try store.watchlist(), data: data)))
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
