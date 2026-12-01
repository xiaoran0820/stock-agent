import Foundation

/// AI 接口设置和对话的接口（阶段 4），对应 Python 版 server/app.py 的同名接口。
extension KanpanAPI {
    func registerAIRoutes() {
        // ---------------------------------------------------------------- AI 接口设置
        router.get("/api/ai") { [unowned self] _, _ in .json(aiView()) }

        /// 先用填的内容实际连一次，连通了才保存；连不通时原来的设置不动。
        router.put("/api/ai") { [unowned self] request, _ in
            var p = Params(body: try request.jsonBody())
            let form = readEndpoint(&p)
            let model = p.string("model", maxLength: AIProfiles.maxModel)
            try p.check()
            let profile: AIProfile
            do {
                profile = try AIProfiles.build(provider: form.provider, baseURL: form.baseURL, model: model ?? "",
                                               apiKey: form.apiKey, current: profiles.get(), format: form.format)
            } catch let error as ProfileError {
                throw APIError(400, error.message)
            }
            do {
                try await WireRules.make(profile).ping()
            } catch let error as WireError {
                throw APIError(502, "没有连上，设置没有保存。\(error.message)")
            }
            try profiles.save(profile)
            return .json(aiView())
        }

        router.delete("/api/ai") { [unowned self] _, _ in
            profiles.clear()
            return .json(aiView())
        }

        /// 照表单里现填的内容（不必先保存）去问服务商有哪些模型。只读，不保存任何东西。
        router.post("/api/ai/models") { [unowned self] request, _ in
            var p = Params(body: try request.jsonBody())
            let form = readEndpoint(&p)
            try p.check()
            let probe: AIProfile
            do {
                probe = try AIProfiles.build(provider: form.provider, baseURL: form.baseURL, model: "", apiKey: form.apiKey,
                                             current: profiles.get(), format: form.format, needModel: false)
            } catch let error as ProfileError {
                throw APIError(400, error.message)
            }
            do {
                let found = try await WireRules.make(probe).listModels()
                return .json(["models": .array(found.ids.map(JSON.string)), "note": .string(found.note)])
            } catch let error as WireError {
                throw APIError(502, "没有读到模型列表。\(error.message)")
            }
        }

        // ---------------------------------------------------------------- 对话
        router.get("/api/conversations") { [unowned self] _, _ in
            .json(["items": .array(try store.listConversations().map(JSON.object))])
        }

        router.post("/api/conversations") { [unowned self] _, _ in
            .json(ChatService.publicConversation(try store.createConversation()))
        }

        router.get("/api/conversations/{cid}") { [unowned self] _, params in
            .json(try chat.view(Py.prefix(params["cid"] ?? "", 40)))
        }

        router.delete("/api/conversations/{cid}") { [unowned self] _, params in
            try chat.delete(Py.prefix(params["cid"] ?? "", 40))
            return .json(["ok": true])
        }

        router.post("/api/conversations/{cid}/messages") { [unowned self] request, params in
            var p = Params(body: try request.jsonBody())
            let text = p.string("text", maxLength: 8000)
            try p.check()
            return .json(try chat.send(Py.prefix(params["cid"] ?? "", 40), text ?? ""))
        }

        router.post("/api/conversations/{cid}/stop") { [unowned self] _, params in
            .json(["stopped": .bool(chat.stop(Py.prefix(params["cid"] ?? "", 40)))])
        }

        router.get("/api/conversations/{cid}/events") { [unowned self] request, params in
            var p = Params(request)
            let after = p.int("after", default: 0, ge: 0)
            try p.check()
            let cid = Py.prefix(params["cid"] ?? "", 40)
            if try store.getConversation(cid) == nil { throw APIError(404, "对话不存在") }
            return chat.stream(cid, after: after)
        }
    }

    /// 读取模型列表和保存设置共用的几栏（Python 版的 AiEndpointBody）
    private func readEndpoint(_ p: inout Params) -> (provider: String, baseURL: String, apiKey: String, format: String) {
        let provider = p.string("provider", maxLength: 40) ?? ""
        let base = p.string("base_url", maxLength: AIProfiles.maxURL, default: "") ?? ""
        let key = p.string("api_key", maxLength: AIProfiles.maxKey, default: "") ?? ""
        let format = p.string("format", maxLength: 20, default: "") ?? ""
        return (provider, base, key, format)
    }

    func aiView() -> JSON {
        ["profile": profiles.get()?.publicJSON ?? .null, "presets": AIProfiles.presetsPublic(), "agent": agentStatus()]
    }
}
