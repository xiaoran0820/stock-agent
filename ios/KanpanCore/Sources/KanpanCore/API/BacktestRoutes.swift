import Foundation

/// 回测和强化学习的接口（阶段 2、3），对应 Python 版 server/app.py 的同名接口。请求体的校验照 pydantic 的模型：
/// 字段类型不对、缺了必填字段时回 422「请求参数不正确：字段」。
extension KanpanAPI {
    func registerBacktestRoutes() {
        router.get("/api/strategies") { _, _ in
            let rl = Shared.data["rl"]
            return .json(["strategies": .array(Strategies.specs), "expression_help": .string(Expr.help),
                          "rl_presets": rl?["presets"] ?? [], "rl_custom": rl?["custom"] ?? .null])
        }

        router.post("/api/backtest") { [unowned self] request, _ in
            var p = Params(body: try request.jsonBody())
            var spec = BacktestSpec(symbol: p.string("symbol", maxLength: 40) ?? "")
            spec.strategy = p.string("strategy", maxLength: 40, default: "ma_cross")!
            spec.params = .object(p.object("params") ?? [:])
            readCommon(&p, into: &spec)
            spec.label = p.string("label", required: false, maxLength: 40).map(JSON.string) ?? .null
            try p.check()
            // 四种结果都先记「试过几组」、补上程序版本和行情摘要（Records.attach），再存成可以再打开的记录
            let result = try Records.attach(try await Runner.runBacktest(spec, data: backtestData), store: store)
            let title = "\(Py.str(result["name"] ?? "")) \(Py.str(result["label"] ?? ""))"
            let id = try store.saveArtifact(kind: "backtest", title: title, payload: result)
            return .json(.object(JSONObject([("id", .string(id))]).merging(result)))
        }

        router.post("/api/backtest/compare") { [unowned self] request, _ in
            var p = Params(body: try request.jsonBody())
            var holder = BacktestSpec(symbol: "")
            let common = readCommon(&p, into: &holder)
            let symbols = p.array("symbols", maxItems: 6)
            let variants = p.array("variants", maxItems: 12)
            if let symbols, symbols.contains(where: { $0.stringValue == nil }) { p.markBad("symbols") }
            if let variants, variants.contains(where: { $0.objectValue == nil }) { p.markBad("variants") }
            try p.check()
            let result = try Records.attach(try await Runner.compare(symbols!.compactMap { $0.stringValue },
                                                                     variants!.compactMap { $0.objectValue }, common,
                                                                     data: backtestData), store: store)
            var names: [String] = []
            for row in result["rows"]?.arrayValue ?? [] {
                let name = Py.str(row["name"] ?? "")
                if !names.contains(name) { names.append(name) }
            }
            let id = try store.saveArtifact(kind: "compare", title: Py.prefix("\(names.joined(separator: "、")) 策略对比", 80),
                                            payload: result)
            return .json(.object(JSONObject([("id", .string(id))]).merging(result)))
        }

        router.post("/api/backtest/optimize") { [unowned self] request, _ in
            var p = Params(body: try request.jsonBody())
            var holder = BacktestSpec(symbol: "")
            let common = readCommon(&p, into: &holder)
            let symbol = p.string("symbol", maxLength: 40)
            let strategy = p.string("strategy", maxLength: 40)
            let grid = p.object("grid", required: true)
            if let grid, grid.values.contains(where: { $0.arrayValue == nil }) { p.markBad("grid") }
            let fixed = p.object("fixed_params", optional: true)
            let objective = p.string("objective", default: "sharpe")!
            let trainRatio = p.float("train_ratio", default: 0.7)!
            let topN = p.int("top_n", default: 5)
            try p.check()
            let result = try Records.attach(try await Runner.optimize(symbol: symbol!, strategy: strategy!, grid: grid!,
                                                                      fixedParams: fixed, objective: objective,
                                                                      trainRatio: trainRatio, topN: max(1, min(topN, 10)),
                                                                      common: common, data: backtestData), store: store)
            let id = try store.saveArtifact(kind: "optimize", title: "\(Py.str(result["name"] ?? "")) 参数寻优", payload: result)
            return .json(.object(JSONObject([("id", .string(id))]).merging(result)))
        }

        // 强化学习实验：训练几秒，结果和其它回测一样存成可以再打开的记录
        router.post("/api/backtest/rl") { [unowned self] request, _ in
            var p = Params(body: try request.jsonBody())
            var spec = RL.Spec(symbol: p.string("symbol", maxLength: 40) ?? "")
            spec.preset = .string(p.string("preset", maxLength: 20, default: RL.defaultPresetID)!)
            spec.reward = p.object("reward", optional: true).map(JSON.object) ?? .null
            spec.start = p.string("start", required: false).map(JSON.string) ?? .null
            spec.end = p.string("end", required: false).map(JSON.string) ?? .null
            spec.trainRatio = .double(p.float("train_ratio", default: 0.7)!)
            spec.episodes = .int(p.int("episodes", default: 150))
            spec.monkeys = .int(p.int("monkeys", default: 5))
            spec.seed = .int(p.int("seed", default: 7))
            spec.initialCapital = p.float("initial_capital", default: nil, optional: true).map(JSON.double) ?? .null
            spec.execution = .string(p.string("execution", default: "next_open")!)
            spec.slippagePct = .double(p.float("slippage_pct", default: 0.05)!)
            spec.commissionRatePct = p.float("commission_rate_pct", default: nil, optional: true).map(JSON.double) ?? .null
            try p.check()
            let result = try Records.attach(try await RL.run(spec, data: backtestData), store: store)
            let id = try store.saveArtifact(kind: "rl", title: "\(Py.str(result["name"] ?? "")) \(Py.str(result["label"] ?? ""))",
                                            payload: result)
            return .json(.object(JSONObject([("id", .string(id))]).merging(result)))
        }

        router.get("/api/artifacts") { [unowned self] request, _ in
            var p = Params(request)
            let kind = p.string("kind", required: false, maxLength: 20)
            let limit = p.int("limit", default: 30, ge: 1, le: 100)
            try p.check()
            return .json(["items": .array(try store.listArtifacts(kind: kind, limit: limit).map(JSON.object))])
        }

        router.get("/api/artifacts/{aid}") { [unowned self] _, params in
            guard let item = try store.getArtifact(Py.prefix(params["aid"] ?? "", 40)) else {
                throw APIError(404, "结果不存在或已被清理")
            }
            // 结果本身也有 kind（标的类型）等字段，这里的元信息用不会冲突的名字
            var out = item.payload.objectValue ?? JSONObject()
            if Records.kinds.contains(item.kind), out["provenance"]?.objectValue == nil {
                out["provenance"] = Records.missing()          // 加上这一段以前存的：页面上写「没有记录」
            }
            out["id"] = .string(item.id)
            out["artifact_kind"] = .string(item.kind)
            out["artifact_title"] = .string(item.title)
            out["created_at"] = item.createdAt
            return .json(.object(out))
        }
    }

    /// 回测、对比、寻优共用的字段（Python 版的 CommonBody），返回其中填了的（相当于 body.common()）。
    @discardableResult
    func readCommon(_ p: inout Params, into spec: inout BacktestSpec) -> JSONObject {
        var common = JSONObject()
        func put(_ key: String, _ value: JSON?) {
            guard let value, !value.isNull else { return }
            common[key] = value
            try? spec.set(key, value)
        }
        put("start", p.string("start", required: false).map(JSON.string))
        put("end", p.string("end", required: false).map(JSON.string))
        put("initial_capital", p.float("initial_capital", default: nil, optional: true).map(JSON.double))
        put("execution", p.string("execution", default: "next_open").map(JSON.string))
        put("stop_loss_pct", p.float("stop_loss_pct", default: nil, optional: true).map(JSON.double))
        put("take_profit_pct", p.float("take_profit_pct", default: nil, optional: true).map(JSON.double))
        put("trailing_stop_pct", p.float("trailing_stop_pct", default: nil, optional: true).map(JSON.double))
        put("slippage_pct", p.float("slippage_pct", default: 0.05).map(JSON.double))
        put("commission_rate_pct", p.float("commission_rate_pct", default: nil, optional: true).map(JSON.double))
        return common
    }
}
