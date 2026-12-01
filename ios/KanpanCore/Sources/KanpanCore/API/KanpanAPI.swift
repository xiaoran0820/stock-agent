import Foundation

/// 页面用到的全部接口，对应 Python 版的 stockagent/server/app.py。字段名和类型要和 Python 版一样。
///
/// 还没搬过来的接口回 501 和一句「还没做」，页面会把这句话显示在原来放数据的地方。
final class KanpanAPI {
    let config: KanpanConfig
    let router = Router()
    let files: StaticFiles
    let store: Store
    let data: DataService

    init(config: KanpanConfig) throws {
        self.config = config
        files = StaticFiles(root: config.webDirectory)
        store = try Store(path: config.dataDirectory.appendingPathComponent("stockagent.db").path)
        data = DataService(transport: config.transport ?? URLSessionTransport(), clock: config.clock)
        registerRoutes()
    }

    /// 回测、强化学习用的行情
    var backtestData: BacktestData { config.backtestData ?? data }

    func warmUp() {
        data.warmUp(((try? store.watchlist()) ?? []).compactMap { $0["symbol"]?.stringValue })
    }

    func handle(_ request: HTTPRequest) async -> HTTPResponse {
        var response: HTTPResponse
        if let denied = Guard.check(request) {
            response = .error(denied.message, status: denied.status)
        } else if request.path.hasPrefix("/api/") {
            response = await route(request)
        } else {
            response = files.serve(request)
        }
        Guard.decorate(&response, path: request.path)
        return response
    }

    private func route(_ request: HTTPRequest) async -> HTTPResponse {
        guard let (handler, params) = router.match(request) else {
            return .error("接口不存在", status: 404)
        }
        do {
            return try await handler(request, params)
        } catch let error as APIError {
            return .error(error.message, status: error.status)
        } catch let error as DataError {
            return .error(error.message, status: 502)
        } catch let error as SymbolError {
            return .error(error.message, status: 400)
        } catch let error as BacktestError {
            return .error(error.message, status: 400)
        } catch let error as StrategyError {
            return .error(error.message, status: 400)
        } catch {
            return .error("服务内部出错（\(type(of: error))）", status: 500)
        }
    }

    // MARK: - 路由

    /// 还没搬到 Swift 的接口：方法、路径、给用户看的功能名。搬好一个就从这里删掉一个。
    static let pending: [(String, String, String)] = [
        ("GET", "/api/ai", "AI 接口设置"), ("PUT", "/api/ai", "AI 接口设置"), ("DELETE", "/api/ai", "AI 接口设置"),
        ("POST", "/api/ai/models", "读取模型列表"),
        ("GET", "/api/conversations", "AI 对话"), ("POST", "/api/conversations", "AI 对话"),
        ("GET", "/api/conversations/{cid}", "AI 对话"), ("DELETE", "/api/conversations/{cid}", "AI 对话"),
        ("POST", "/api/conversations/{cid}/messages", "AI 对话"), ("POST", "/api/conversations/{cid}/stop", "AI 对话"),
        ("GET", "/api/conversations/{cid}/events", "AI 对话"),
    ]

    private func registerRoutes() {
        router.get("/api/status") { [unowned self] request, _ in .json(self.status(request)) }
        // iPhone 上不设访问口令：登录直接算成功（和 Python 版不设口令时一样），也就没有 Cookie 要清
        router.post("/api/login") { request, _ in
            let body = try request.jsonBody()
            guard let password = body["password"]?.stringValue, password.count <= 200 else {
                throw APIError(422, "请求参数不正确：password")
            }
            _ = password
            return .json(["ok": true])
        }
        router.post("/api/logout") { _, _ in .json(["ok": true]) }

        registerMarketRoutes()
        registerBacktestRoutes()

        for (method, pattern, feature) in KanpanAPI.pending {
            router.add([method], pattern) { _, _ in
                throw APIError(501, "iPhone 版还没做好这项功能（\(feature)）")
            }
        }
        router.add(["GET", "POST", "PUT", "DELETE", "PATCH"], "/api/{rest:path}") { _, _ in
            throw APIError(404, "接口不存在")
        }
    }

    // MARK: - 状态

    func status(_ request: HTTPRequest) -> JSON {
        let authed = Guard.isAuthenticated(request)
        var out: JSONObject = ["version": .string(KanpanInfo.version), "auth_required": false,
                               "authenticated": .bool(authed)]
        if authed {
            out["agent"] = agentStatus()
            out["session_budget_usd"] = .double(config.sessionBudgetUSD)
        }
        return .object(out)
    }

    /// 对话功能现在能不能用。和 Python 版的 brain.agent_status 一样；iPhone 上只有「自己填的 API」这一条路。
    func agentStatus() -> JSON {
        ["ready": false, "mode": "off", "missing": ["api"], "ignored_env": []]
    }
}
