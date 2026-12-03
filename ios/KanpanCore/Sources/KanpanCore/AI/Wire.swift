import Foundation

/// 请求失败；message 是给用户看的说明。config 表示问题出在接口设置上（地址、密钥、模型），改设置才能解决。
public struct WireError: Error, CustomStringConvertible {
    public let message: String
    public let config: Bool
    /// 连不上或等超时了：读模型列表时，同一台主机上换个路径再试也没有意义
    var offline = false
    /// 这个地址不提供模型列表（不少服务确实没有这个接口）
    var noListing = false

    init(_ message: String, config: Bool = false, offline: Bool = false, noListing: Bool = false) {
        self.message = message
        self.config = config
        self.offline = offline
        self.noListing = noListing
    }

    public var description: String { message }
}

struct ToolCall {
    let id: String
    let name: String
    /// nil：模型给的参数不是合法的 JSON 对象
    let args: JSONObject?
    var raw = ""
}

struct Reply {
    /// 要追加进历史的助手消息；nil 表示这一步什么内容都没有
    var message: JSON?
    var text = ""
    var calls: [ToolCall] = []
    /// end / tools / length / refusal
    var stop = "end"
    var usage = (0, 0)
}

struct ModelList {
    /// 模型名称，可以直接填进「模型」一栏
    let ids: [String]
    /// 这份列表筛过什么；没筛过就是空的
    var note = ""
}

/// 用户点了停止：从流式读取里跳出来。
struct TurnStopped: Error {}

/// 登记「怎么掐断当前请求」，供停止按钮用；nil 表示这一次请求结束了。
typealias Hold = (AIRequest?) -> Void

/// 两种接口格式（Anthropic Messages、OpenAI 兼容的 Chat Completions）的收发。对应 Python 版 brain/wire.py：
/// 对上层抹平差异，发一次请求、边收边把文字片段交出去，最后给出这一步的结果——要追加进历史的助手消息
/// （保持服务商自己的原始形状，之后原样发回去）、文字、工具调用、结束原因和用量。
///
/// 密钥只会发往用户填写的那个接口地址：两种格式都不跟随跳转，也不使用任何环境变量里的凭据或请求头。
protocol Wire: AnyObject {
    var profile: AIProfile { get }
    func userMessage(_ text: String, note: String, carry: String) -> JSON
    func toolResults(_ results: [(ToolCall, ToolResult)]) -> [JSON]
    func send(system: String, tools: [JSON], messages: [JSON], onText: @escaping (String) throws -> Void,
              hold: @escaping Hold) async throws -> Reply
    func ping() async throws
    func listModels() async throws -> ModelList
}

enum WireRules {
    static let maxTokens = 32000            // Anthropic 格式必须给输出上限（思考也算在内）；OpenAI 兼容格式不传
    static let readTimeout: TimeInterval = 180
    static let pingTimeout: TimeInterval = 30
    static let retryStatus: Set<Int> = [429, 500, 502, 503, 504, 529]
    static let maxRetries = 2
    static let maxToolCalls = 32            // 一步里最多接受多少个工具调用
    static let maxModels = 1000
    static let listPages = 10
    nonisolated(unsafe) static var listBytes = 16 * 1024 * 1024
    static let pingText = "这是一次连接测试，回复「好」即可。"
    static let notAList = "接口有回应，但内容不是模型列表。模型名称请照服务商的文档手动填写。"
    static let emptyList = "服务商返回的模型列表是空的。模型名称请照它的文档手动填写。"
    static let interrupted = "和模型服务的连接中断了，这一轮没有完成，请重试。"
    static let timedOut = "等模型服务回应超时了，请稍后再试。"
    static let anthropicVersion = "2026-10-21"
    /// 重试前等几秒（测试里换成不等）
    nonisolated(unsafe) static var pause: (Double) async -> Void = { seconds in
        try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
    }

    static var userAgent: String { "stockagent/\(KanpanInfo.version)" }

    static func make(_ profile: AIProfile) -> Wire {
        profile.format == "anthropic" ? AnthropicWire(profile) : OpenAIWire(profile)
    }

    // MARK: 报错说明

    /// 有的服务会在报错里回显密钥，展示前去掉。
    static func scrub(_ text: String, _ key: String) -> String {
        Py.len(key) >= 6 ? text.replacingOccurrences(of: key, with: "***") : text
    }

    /// " ".join(text.split())[:300]
    static func squash(_ text: String, _ limit: Int = 300) -> String {
        var words: [String] = []
        var current = ""
        for scalar in text.unicodeScalars {
            if Py.isSpace(scalar) {
                if !current.isEmpty { words.append(current); current = "" }
            } else {
                current.unicodeScalars.append(scalar)
            }
        }
        if !current.isEmpty { words.append(current) }
        return Py.prefix(words.joined(separator: " "), limit)
    }

    /// 从服务商的报错正文里取出一句人能看懂的话。
    static func detail(_ body: JSON) -> String {
        var value = body
        if case let .string(raw) = body {
            let text = Py.strip(raw)
            if text.isEmpty || text.hasPrefix("<") { return "" }       // 空的，或是一张 HTML 错误页
            guard let parsed = try? JSON.parse(text) else { return squash(text) }
            value = parsed
        }
        guard case let .object(obj) = value else { return "" }
        let message: JSON
        switch obj["error"] {
        case let .object(err)?:
            message = [err["message"], err["type"]].compactMap { $0 }.first { !Py.falsy($0) } ?? ""
        case let .string(err)?:
            message = .string(err)
        default:
            message = [obj["message"], obj["msg"], obj["detail"]].compactMap { $0 }.first { !Py.falsy($0) } ?? ""
        }
        return squash(Py.str(message))
    }

    static func detail(_ data: Data) -> String { detail(.string(String(decoding: data, as: UTF8.self))) }

    /// 把服务商返回的 HTTP 状态码说成人话，附上它自己的说明。
    static func statusError(_ status: Int, _ detailText: String, _ key: String) -> WireError {
        var config = false
        let head: String
        switch status {
        case 401: (head, config) = ("API Key 无效或已过期（HTTP 401）。", true)
        case 402: head = "账户余额不足，或这个模型还没有开通（HTTP 402）。"
        case 403: (head, config) = ("这个密钥没有权限使用该模型或接口（HTTP 403）。", true)
        case 404: (head, config) = ("接口地址或模型名称不对，也可能是「服务」一栏选得不对（HTTP 404）。", true)
        case 429: head = "请求太频繁，或额度用完了（HTTP 429），请稍后再试。"
        case 300..<400: (head, config) = ("接口地址发生了跳转（HTTP \(status)），请改成服务商文档里的最终地址。", true)
        case 500...: head = "模型服务暂时不可用（HTTP \(status)），请稍后再试。"
        default: head = "请求被服务商拒绝（HTTP \(status)）。"
        }
        let said = scrub(detailText, key)
        return WireError(said.isEmpty ? head : "\(head)服务商的说明：\(said)", config: config)
    }

    static func unreachable(_ profile: AIProfile) -> WireError {
        WireError("连不上接口地址 \(profile.baseURL)，请检查网络（或代理）以及地址是否正确。", config: true)
    }

    /// 读模型列表时的 HTTP 错误。404 这一类说明这个地址不提供列表，不算填错了什么。
    static func listingError(_ status: Int, _ detailText: String, _ profile: AIProfile) -> WireError {
        if [404, 405, 501].contains(status) {
            var text = "这个接口地址不提供模型列表（HTTP \(status)），模型名称请照服务商的文档手动填写。"
            if profile.baseURL != profile.preset.baseURL { text += "接口地址是自己填的话，也请核对一下。" }
            return WireError(text, noListing: true)
        }
        let error = statusError(status, detailText, profile.apiKey)
        if status == 401 || status == 403 {
            // 有的服务对它没有的路径也回 401/403，和密钥不对分不出来；保存时的连接测试才是准的
            return WireError("\(error.message)（密钥确认没错的话，可能是这家服务不提供模型列表：手动填写模型名称，"
                             + "再点「保存并测试连接」试试。）", config: error.config)
        }
        return error
    }

    /// 列表里的一项 → 模型名称。不像模型名称的（空的、带空白的、过长的）返回空串，调用方会跳过。
    static func modelID(_ item: JSON, strip: String = "") -> String {
        let raw: JSON?
        switch item {
        case let .object(o): raw = [o["id"], o["model"]].compactMap { $0 }.first { !Py.falsy($0) }  // 百炼把名称放在 model 字段
        case .string: raw = item
        default: raw = nil
        }
        guard case let .string(text)? = raw else { return "" }
        var name = Py.strip(text)
        if !strip.isEmpty && name.hasPrefix(strip) { name = String(name.dropFirst(strip.count)) }
        if name.isEmpty || Py.len(name) > AIProfiles.maxModel
            || name.unicodeScalars.contains(where: { Py.isSpace($0) || $0.value < 32 }) { return "" }
        return name
    }

    /// 从响应里找出模型列表。标准形状是 {"data": [...]}；另外认得 xAI 的 {"models": [...]}
    /// 和百炼的 {"output": {"models": [...]}}。认不出来返回 nil。
    static func listItems(_ body: JSON) -> [JSON]? {
        if case let .array(items) = body { return items }
        guard case let .object(o) = body else { return nil }
        for key in ["data", "models"] { if case let .array(items)? = o[key] { return items } }
        if case let .array(items)? = o["output"]?["models"] { return items }
        return nil
    }

    /// 把 URLSession 的错误归类：超时、被掐断（停止按钮）、连不上。
    static func classify(_ error: Error) -> URLError.Code {
        (error as? URLError)?.code ?? .unknown
    }

    /// 服务商给的 token 数（int(x or 0)）。认不出来的当 0；大得不可能（超过 2^53）的也当 0：
    /// 不能直接 Int(x)，超出 Int 范围会闪退（A8），太大的整数累加时也会溢出闪退。
    static func intValue(_ v: JSON?) -> Int {
        let n: Int?
        switch v {
        case let .int(x)?: n = x
        case let .double(x)?: n = Int(exactly: x.rounded(.towardZero))
        case let .bool(x)?: n = x ? 1 : 0
        case let .string(s)?: n = Int(Py.strip(s))
        default: n = nil
        }
        guard let n, n.magnitude <= 1 << 53 else { return 0 }
        return n
    }

    /// 发一个 GET，读完正文（最多 listBytes）。和对话请求一样不跟随跳转、密钥只放在请求头里。
    static func get(_ url: URL, headers: [(String, String)], profile: AIProfile) async throws -> (Int, Data) {
        let req = AIRequest(url: url, method: "GET", headers: headers, body: nil, timeout: pingTimeout)
        let head: AIRequest.Head
        do {
            head = try await req.start()
        } catch {
            if classify(error) == .timedOut { throw WireError(timedOut, offline: true) }
            throw WireError(unreachable(profile).message, config: true, offline: true)
        }
        do {
            return (head.status, try await req.readAll(limit: listBytes))
        } catch is AIRequest.TooLarge {
            req.cancel()
            throw WireError("服务商返回的模型列表太大，读不下来。模型名称请照它的文档手动填写。")
        } catch {
            if classify(error) == .timedOut { throw WireError(timedOut, offline: true) }
            throw WireError("和模型服务的连接中断了，请重试。", offline: true)
        }
    }

    /// 地址加上查询参数（按给定的先后，和 requests 一样编码）
    static func url(_ base: String, _ query: [(String, String)]) -> URL? {
        guard !query.isEmpty else { return URL(string: base) }
        let allowed = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        func enc(_ s: String) -> String {
            s.addingPercentEncoding(withAllowedCharacters: allowed)?.replacingOccurrences(of: "%20", with: "+") ?? s
        }
        return URL(string: base + "?" + query.map { "\(enc($0.0))=\(enc($0.1))" }.joined(separator: "&"))
    }
}

// MARK: - OpenAI 兼容格式

final class OpenAIWire: Wire {
    let profile: AIProfile
    private let url: URL?
    private let lock = NSLock()
    /// 请求里带 stream_options 以拿到用量；个别服务不认这个字段，会去掉后重试，之后都不带
    private var usageInStream = true

    init(_ profile: AIProfile) {
        self.profile = profile
        url = URL(string: OpenAIWire.trimSlash(profile.baseURL) + "/chat/completions")
    }

    static func trimSlash(_ s: String) -> String {
        var out = s
        while out.hasSuffix("/") { out.removeLast() }
        return out
    }

    private func headers(accept: String = "text/event-stream", json: Bool = true) -> [(String, String)] {
        var out: [(String, String)] = []
        if json { out.append(("Content-Type", "application/json")) }
        out += [("Accept", accept), ("User-Agent", WireRules.userAgent)]
        if !profile.apiKey.isEmpty { out.append(("Authorization", "Bearer \(profile.apiKey)")) }
        return out
    }

    static func toolsJSON(_ tools: [JSON]) -> [JSON] {
        tools.map { t in
            ["type": "function", "function": ["name": t["name"] ?? "", "description": t["description"] ?? "",
                                              "parameters": t["input_schema"] ?? [:]]]
        }
    }

    func userMessage(_ text: String, note: String, carry: String) -> JSON {
        ["role": "user", "content": .string([carry, text, note].filter { !$0.isEmpty }.joined(separator: "\n\n"))]
    }

    func toolResults(_ results: [(ToolCall, ToolResult)]) -> [JSON] {
        results.map { call, result in ["role": "tool", "tool_call_id": .string(call.id), "content": .string(result.text())] }
    }

    private func body(_ messages: [JSON], _ tools: [JSON]) -> JSONObject {
        var body = profile.preset.extra
        body["model"] = .string(profile.model)
        body["messages"] = .array(messages)
        body["stream"] = true
        if !tools.isEmpty { body["tools"] = .array(OpenAIWire.toolsJSON(tools)) }
        return body
    }

    /// 发请求，返回已确认成功的响应（还没读正文）；失败时抛 WireError。
    private func open(_ body: JSONObject, timeout: TimeInterval, retries: Int, hold: Hold?) async throws -> (AIRequest, AIRequest.Head) {
        guard let url else { throw WireRules.unreachable(profile) }
        var attempt = 0
        var withUsage = lock.locked { usageInStream }
        while true {
            var payload = body
            if withUsage { payload["stream_options"] = ["include_usage": true] }
            let req = AIRequest(url: url, method: "POST", headers: headers(), body: JSON.object(payload).data(), timeout: timeout)
            hold?(req)
            let head: AIRequest.Head
            do {
                head = try await req.start()
            } catch {
                let code = WireRules.classify(error)
                if code == .cancelled { throw TurnStopped() }
                if code == .timedOut { throw WireError(WireRules.timedOut) }
                if attempt < retries {
                    attempt += 1
                    await WireRules.pause(Double(attempt))
                    continue
                }
                throw WireRules.unreachable(profile)
            }
            if head.status == 200 {
                let used = withUsage
                lock.locked { usageInStream = used }      // 去掉 stream_options 才成功的话，以后都不带
                return (req, head)
            }
            let raw = (try? await req.readAll(limit: 1 << 20)) ?? Data()
            req.cancel()
            let text = Py.prefix(String(decoding: raw, as: UTF8.self), 4000)
            if (head.status == 400 || head.status == 422) && withUsage {
                withUsage = false                          // 可能是这家不认 stream_options：去掉再试一次
                continue
            }
            if WireRules.retryStatus.contains(head.status) && attempt < retries {
                attempt += 1
                await WireRules.pause(Double(attempt))
                continue
            }
            throw WireRules.statusError(head.status, WireRules.detail(.string(text)), profile.apiKey)
        }
    }

    /// 把响应拆成一个个增量交给 handle。正常是 SSE；有的中转服务不理会 stream 参数、直接回一整段 JSON，也接住。
    private func chunks(_ req: AIRequest, _ head: AIRequest.Head, _ handle: (JSONObject) throws -> Bool) async throws {
        if head.contentType.lowercased().contains("application/json") {
            let raw = try await req.readAll()
            guard case let .object(data)? = try? JSON.parse(String(decoding: raw, as: UTF8.self)) else { return }
            var chunk = data
            let choices: [JSON] = (data["choices"]?.arrayValue ?? []).compactMap { c in
                guard case var .object(o) = c else { return nil }
                let message = o["message"]
                o["delta"] = message.map { Py.falsy($0) ? .object([:]) : $0 } ?? .object([:])
                return .object(o)
            }
            chunk["choices"] = .array(choices)
            _ = try handle(chunk)
            return
        }
        var lines = LineSplitter()
        func process(_ raw: String) throws -> Bool {
            let line = Py.strip(raw)
            guard line.hasPrefix("data:") else { return true }
            let data = Py.strip(String(line.dropFirst(5)))
            if data == "[DONE]" { return false }
            guard case let .object(chunk)? = try? JSON.parse(data) else { return true }
            return try handle(chunk)
        }
        for try await piece in req.body {
            for line in lines.feed(piece) where try !process(line) { return }
        }
        if let rest = lines.finish() { _ = try process(rest) }
    }

    private func streamError(_ chunk: JSONObject) -> WireError? {
        guard let error = chunk["error"], !Py.falsy(error) else { return nil }   // 有的服务出错时仍带着 choices
        let said = WireRules.scrub(WireRules.detail(.object(chunk)), profile.apiKey)
        return WireError("模型服务返回了错误。" + (said.isEmpty ? "" : "服务商的说明：\(said)"))
    }

    func send(system: String, tools: [JSON], messages: [JSON], onText: @escaping (String) throws -> Void,
              hold: @escaping Hold) async throws -> Reply {
        let body = self.body([["role": "system", "content": .string(system)]] + messages, tools)
        let (req, head) = try await open(body, timeout: WireRules.readTimeout, retries: WireRules.maxRetries, hold: hold)
        hold(req)
        defer {
            hold(nil)
            req.cancel()
        }
        var text: [String] = []
        var extras = JSONObject()
        var slots: [ToolSlot] = []
        var finish: JSON = ""
        var usage = (0, 0)
        do {
            try await chunks(req, head) { chunk in
                if let error = streamError(chunk) { throw error }
                if case let .object(used)? = chunk["usage"] {
                    usage = (WireRules.intValue(used["prompt_tokens"]), WireRules.intValue(used["completion_tokens"]))
                }
                guard let choices = chunk["choices"]?.arrayValue, !choices.isEmpty, case let .object(first) = choices[0]
                else { return true }
                let delta = first["delta"]?.objectValue ?? JSONObject()
                OpenAIWire.collectExtras(&extras, delta)
                if case let .string(piece)? = delta["content"], !piece.isEmpty {
                    text.append(piece)
                    try onText(piece)
                }
                for item in delta["tool_calls"]?.arrayValue ?? [] { OpenAIWire.mergeToolCall(&slots, item) }
                if let f = first["finish_reason"], !Py.falsy(f) { finish = f }
                return true
            }
        } catch let error as WireError {
            throw error
        } catch let error as TurnStopped {
            throw error
        } catch {
            if WireRules.classify(error) == .cancelled { throw TurnStopped() }
            throw WireError(WireRules.interrupted)
        }

        let content = text.joined()
        var calls: [ToolCall] = []
        var echoed: [JSON] = []
        for (n, slot) in slots.enumerated() where !slot.name.isEmpty {
            let callID = slot.id.isEmpty ? "call_\(Int(Date().timeIntervalSince1970 * 1000))_\(n)" : slot.id
            var raw = Py.strip(slot.arguments)
            if raw.isEmpty { raw = "{}" }
            let args = (try? JSON.parse(raw))?.objectValue
            calls.append(ToolCall(id: callID, name: slot.name, args: args, raw: raw))
            // 服务商附在这个调用上的其它字段（如 Gemini 的思考签名）原样带回，缺了会被拒绝
            var call = slot.extra
            call["id"] = .string(callID)
            call["type"] = "function"
            call["function"] = ["name": .string(slot.name), "arguments": .string(args != nil ? raw : "{}")]
            echoed.append(.object(call))
        }
        let stop = finish == "length" ? "length" : (!calls.isEmpty ? "tools" : (finish == "content_filter" ? "refusal" : "end"))
        let visible = Py.strip(content).isEmpty ? "" : content
        if visible.isEmpty && calls.isEmpty { return Reply(message: nil, text: "", calls: [], stop: stop, usage: usage) }
        // 没有文字时用空字符串而不是 null：好几家的文档都要求这个字段是字符串
        var message: JSONObject = ["role": "assistant", "content": .string(visible)]
        if profile.preset.echoReasoning {
            for (k, v) in extras.pairs { message[k] = v }
        }
        if !echoed.isEmpty { message["tool_calls"] = .array(echoed) }
        return Reply(message: .object(message), text: visible, calls: Array(calls), stop: stop, usage: usage)
    }

    /// 实际发一次请求，确认：地址通、密钥有效、模型存在、接口接受助手要用的全部工具定义和流式输出。
    func ping() async throws {
        let body = self.body([["role": "user", "content": .string(WireRules.pingText)]], Tools.definitions)
        let (req, head) = try await open(body, timeout: WireRules.pingTimeout, retries: 0, hold: nil)
        defer { req.cancel() }
        var got = false
        do {
            try await chunks(req, head) { chunk in
                if let error = streamError(chunk) { throw error }
                got = true
                return false                           // 收到第一段数据就够了，不必等它说完
            }
        } catch let error as WireError {
            throw error
        } catch {
            throw WireRules.unreachable(profile)
        }
        if !got { throw WireError("接口有回应，但内容不是预期的格式。请确认接口地址和所选的服务是否对得上。", config: true) }
    }

    // MARK: 模型列表

    private func getJSON(_ base: String, _ query: [(String, String)]) async throws -> JSON {
        guard let url = WireRules.url(base, query) else { throw WireRules.unreachable(profile) }
        let (status, raw) = try await WireRules.get(url, headers: headers(accept: "application/json", json: false),
                                                     profile: profile)
        if !(200..<300).contains(status) {
            throw WireRules.listingError(status, WireRules.detail(raw.prefix(4000)), profile)
        }
        guard let json = try? JSON.parse(String(decoding: raw, as: UTF8.self)) else { throw WireError(WireRules.notAList) }
        return json
    }

    /// 从一个地址读出模型名称；paged 时按 page_no / page_size 一页页取完（百炼的写法）。
    private func readList(_ url: String, _ query: [(String, String)], paged: Bool, strip: String) async throws -> [String] {
        var found: [(String, Double)] = []        // 名称、发布时间（没有就是 0），保留先后顺序
        var seen = 0
        for page in 1...WireRules.listPages {
            let body = try await getJSON(url, paged ? query + [("page_no", String(page))] : query)
            guard let items = WireRules.listItems(body) else {
                let said = WireRules.scrub(WireRules.detail(body), profile.apiKey)
                throw WireError(WireRules.notAList + (said.isEmpty ? "" : "服务商的说明：\(said)"))
            }
            let before = found.count
            for item in items {
                let name = WireRules.modelID(item, strip: strip)
                guard !name.isEmpty, !found.contains(where: { $0.0 == name }), found.count < WireRules.maxModels else { continue }
                var created = 0.0
                switch item["created"] {
                case let .int(v)?: created = Double(v)
                case let .double(v)?: created = v
                default: break
                }
                found.append((name, created))
            }
            seen += items.count
            // 取完了就停：总数到了，或者这一页没有新东西（防止对方不理会翻页参数时原地打转）
            var total: Int?
            if case let .int(t)? = body["output"]?["total"] { total = t }
            if !paged || found.count == before || found.count >= WireRules.maxModels || (total.map { seen >= $0 } ?? false) {
                break
            }
        }
        if found.isEmpty { throw WireError(WireRules.emptyList) }
        // 有发布时间的话新的排前面（各家给的顺序很随意）；排序是稳定的，没有时间的保持服务商给的顺序
        return found.enumerated().sorted { a, b in
            a.element.1 != b.element.1 ? a.element.1 > b.element.1 : a.offset < b.offset
        }.map(\.element.0)
    }

    /// 问服务商有哪些模型。先按这一家文档里的做法（见预设的 listing），不行再试标准的 GET {接口地址}/models；
    /// 两个地址都在用户填的那台主机上。
    func listModels() async throws -> ModelList {
        let base = OpenAIWire.trimSlash(profile.baseURL)
        let parts = try? URLParts(base)
        let listing = profile.preset.listing
        let plain = ("\(base)/models", [(String, String)](), "")
        var sources = [plain]
        let urlRule = listing["url"].flatMap { Py.falsy($0) ? nil : Py.str($0) }
        let queryRule = listing["query"]?.objectValue ?? JSONObject()
        if urlRule != nil || !queryRule.isEmpty {
            let url = (urlRule ?? "{base}/models").replacingOccurrences(of: "{base}", with: base)
                .replacingOccurrences(of: "{origin}", with: "\(parts?.scheme ?? "https")://\(parts?.netloc ?? "")")
            let query = queryRule.pairs.map { ($0.key, Py.str($0.value)) }
            let note = listing["note"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""
            sources.insert((url, query, note), at: 0)
        }
        let paged = listing["paged"].map { !Py.falsy($0) } ?? false
        let strip = listing["strip"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""
        var errors: [WireError] = []
        for (url, query, note) in sources {
            let isPlain = url == plain.0 && query.isEmpty
            do {
                let ids = try await readList(url, query, paged: paged && !isPlain, strip: strip)
                return ModelList(ids: ids, note: note)
            } catch let error as WireError {
                if error.offline { throw error }
                errors.append(error)                      // 这个地址没读到，试下一个
            }
        }
        // 都没读到：优先报说得出具体原因的那个（比如密钥不对），而不是「这个地址不提供列表」
        throw errors.first { !$0.noListing } ?? errors[errors.count - 1]
    }

    // MARK: 各家附带的字段

    struct ToolSlot {
        var id = ""
        var name = ""
        var arguments = ""
        var extra = JSONObject()
    }

    static let echoText = ["reasoning_content", "reasoning", "encrypted_content"]     // 分片到达的字符串，按顺序拼接
    static let detailText: Set<String> = ["text", "summary", "data"]

    static func deepMerge(_ base: JSONObject, _ new: JSONObject) -> JSONObject {
        var out = base
        for (key, value) in new.pairs {
            if case let .object(v) = value, case let .object(old)? = out[key] {
                out[key] = .object(deepMerge(old, v))
            } else {
                out[key] = value
            }
        }
        return out
    }

    /// reasoning_details（OpenRouter 的写法）是带类型的片段列表：同一个 index 的片段拼成一条，签名等字段后到后补。
    static func mergeDetails(_ acc: inout [JSONObject], _ items: [JSON]) {
        for item in items {
            guard case let .object(o) = item else { continue }
            let index = o["index"]
            var isInt = false
            if case .int? = index { isInt = true }
            guard isInt, let target = acc.firstIndex(where: { $0["index"] == index && $0["type"] == o["type"] }) else {
                acc.append(o)
                continue
            }
            for (key, value) in o.pairs {
                if detailText.contains(key), case let .string(piece) = value, case let .string(old)? = acc[target][key] {
                    acc[target][key] = .string(old + piece)
                } else if !value.isNull {
                    acc[target][key] = value
                }
            }
        }
    }

    /// 收下服务商在标准字段之外给的「思考」类内容：思考正文、加密原文、签名。它们不显示给用户，
    /// 但带思考的模型大多要求在后续请求里原样带回，不带回轻则效果变差，重则请求被拒绝。
    static func collectExtras(_ extras: inout JSONObject, _ delta: JSONObject) {
        for key in echoText {
            if case let .string(piece)? = delta[key], !piece.isEmpty {
                extras[key] = .string((extras[key]?.stringValue ?? "") + piece)
            }
        }
        if case let .array(details)? = delta["reasoning_details"] {
            var acc = (extras["reasoning_details"]?.arrayValue ?? []).compactMap(\.objectValue)
            mergeDetails(&acc, details)
            extras["reasoning_details"] = .array(acc.map(JSON.object))
        }
        if case let .object(extra)? = delta["extra_content"] {
            extras["extra_content"] = .object(deepMerge(extras["extra_content"]?.objectValue ?? JSONObject(), extra))
        }
    }

    /// 把一段工具调用增量并进去：第一段带 id 和函数名，后面的只有参数片段。
    static func mergeToolCall(_ slots: inout [ToolSlot], _ item: JSON) {
        guard case let .object(o) = item else { return }
        let fn = o["function"]?.objectValue ?? JSONObject()
        var index: Int
        switch o["index"] {
        case let .int(v)?: index = v
        case let .bool(v)?: index = v ? 1 : 0
        default:
            // 有的服务不给 index：带着新 id 或函数名的是新的一个调用，否则是上一个调用的参数片段
            let id = o["id"]
            let hasID = id.map { !Py.falsy($0) } ?? false
            let same = !slots.isEmpty && hasID && slots[slots.count - 1].id == Py.str(id!)
            let named = fn["name"].map { !Py.falsy($0) } ?? false
            let fresh = slots.isEmpty || (!same && (hasID || named))
            index = fresh ? slots.count : slots.count - 1
        }
        guard index >= 0, index < WireRules.maxToolCalls else { return }
        while slots.count <= index { slots.append(ToolSlot()) }
        if let id = o["id"], !Py.falsy(id) { slots[index].id = Py.str(id) }
        if let name = fn["name"], !Py.falsy(name) { slots[index].name = Py.str(name) }
        switch fn["arguments"] {
        case let .string(piece)?: slots[index].arguments += piece
        case let .object(args)?: slots[index].arguments = JSON.object(args).serialized(spaced: true)   // 不规范但见得到
        default: break
        }
        for (key, value) in o.pairs where !["index", "id", "type", "function"].contains(key) && !value.isNull {
            // 标准字段之外的（如思考签名）留着，回传时带上
            if case let .object(v) = value, case let .object(old)? = slots[index].extra[key] {
                slots[index].extra[key] = .object(deepMerge(old, v))
            } else {
                slots[index].extra[key] = value
            }
        }
    }
}

// MARK: - Anthropic 格式

final class AnthropicWire: Wire {
    let profile: AIProfile

    init(_ profile: AIProfile) {
        self.profile = profile
    }

    private func endpoint(_ path: String) -> String { OpenAIWire.trimSlash(profile.baseURL) + path }

    /// 和官方 SDK 一样用 Authorization 头送密钥；非官方地址再加一个 X-Api-Key（有的兼容服务只认这个头）。
    func headers(json: Bool = true) -> [(String, String)] {
        var out: [(String, String)] = [("Accept", "application/json")]
        if json { out.append(("Content-Type", "application/json")) }
        out += [("anthropic-version", WireRules.anthropicVersion), ("User-Agent", WireRules.userAgent),
                ("Authorization", "Bearer \(profile.apiKey.isEmpty ? "none" : profile.apiKey)")]
        if !profile.isAnthropicOfficial && !profile.apiKey.isEmpty { out.append(("X-Api-Key", profile.apiKey)) }
        return out
    }

    static func toolsJSON(_ tools: [JSON]) -> [JSON] {
        // 不带 type 字段：Messages 接口的自定义工具就是这个形状，兼容服务也按这个形状实现
        tools.map { ["name": $0["name"] ?? "", "description": $0["description"] ?? "", "input_schema": $0["input_schema"] ?? [:]] }
    }

    func userMessage(_ text: String, note: String, carry: String) -> JSON {
        ["role": "user", "content": .array([carry, text, note].filter { !$0.isEmpty }.map { ["type": "text", "text": .string($0)] })]
    }

    func toolResults(_ results: [(ToolCall, ToolResult)]) -> [JSON] {
        [["role": "user", "content": .array(results.map { call, result in
            var block: JSONObject = ["type": "tool_result", "tool_use_id": .string(call.id), "content": .string(result.text())]
            if result.isError { block["is_error"] = true }
            return .object(block)
        })]]
    }

    /// 在最后一条消息的最后一个内容块上放缓存断点（复制后再改，不动历史本身）。
    static func withCacheMark(_ messages: [JSON]) -> [JSON] {
        guard case var .object(last)? = messages.last, case var .array(content)? = last["content"], !content.isEmpty,
              case var .object(block) = content[content.count - 1] else { return messages }
        block["cache_control"] = ["type": "ephemeral"]
        content[content.count - 1] = .object(block)
        last["content"] = .array(content)
        return Array(messages.dropLast()) + [.object(last)]
    }

    /// 系统提示词和消息发出去时的形状。缓存断点只加给 Anthropic 官方接口：它要显式标记才缓存；
    /// 兼容服务大多自动缓存，有的明确不支持这个字段。
    func prompt(_ system: String, _ messages: [JSON]) -> (JSON, [JSON]) {
        if !profile.isAnthropicOfficial { return (.string(system), messages) }
        return ([["type": "text", "text": .string(system), "cache_control": ["type": "ephemeral"]]], AnthropicWire.withCacheMark(messages))
    }

    /// 服务商报错时的说明（和官方 SDK 一样：正文能当 JSON 读就读，读出来没有说明时用「Error code: 状态码 - 正文」）。
    static func errorDetail(_ status: Int, _ raw: Data) -> String {
        let text = Py.strip(String(decoding: raw, as: UTF8.self))
        if !text.isEmpty, let body = try? JSON.parse(text) {
            let said = WireRules.detail(body)
            return said.isEmpty ? WireRules.detail(.string("Error code: \(status) - \(Py.repr(body))")) : said
        }
        let said = WireRules.detail(.string(text))
        return said.isEmpty ? WireRules.detail(.string(text.isEmpty ? "Error code: \(status)" : text)) : said
    }

    private static func shouldRetry(_ head: AIRequest.Head) -> Bool {
        if let flag = head.headers["x-should-retry"] { return flag == "true" }
        return [408, 409, 429].contains(head.status) || head.status >= 500
    }

    /// 发请求（官方 SDK 的重试规矩：连不上、超时、408/409/429/5xx 最多重试 retries 次，等待按 0.5 秒翻倍）。
    private func open(_ url: URL, _ method: String, _ body: Data?, timeout: TimeInterval, retries: Int, listing: Bool,
                      hold: Hold?) async throws -> (AIRequest, AIRequest.Head) {
        var attempt = 0
        while true {
            let req = AIRequest(url: url, method: method, headers: headers(json: body != nil), body: body, timeout: timeout)
            hold?(req)
            do {
                let head = try await req.start()
                if (200..<300).contains(head.status) { return (req, head) }
                if AnthropicWire.shouldRetry(head) && attempt < retries {
                    req.cancel()
                    attempt += 1
                    await WireRules.pause(min(0.5 * pow(2, Double(attempt - 1)), 8) * (1 - 0.25 * Double.random(in: 0...1)))
                    continue
                }
                let raw = (try? await req.readAll(limit: 1 << 20)) ?? Data()
                req.cancel()
                let said = AnthropicWire.errorDetail(head.status, raw)
                if listing { throw WireRules.listingError(head.status, said, profile) }
                throw WireRules.statusError(head.status, said, profile.apiKey)
            } catch let error as WireError {
                throw error
            } catch {
                let code = WireRules.classify(error)
                if code == .cancelled { throw TurnStopped() }
                if attempt < retries {
                    attempt += 1
                    await WireRules.pause(min(0.5 * pow(2, Double(attempt - 1)), 8) * (1 - 0.25 * Double.random(in: 0...1)))
                    continue
                }
                if code == .timedOut { throw WireError(WireRules.timedOut, offline: true) }
                throw WireError(WireRules.unreachable(profile).message, config: true, offline: true)
            }
        }
    }

    /// 流式读一条消息，像官方 SDK 那样把事件攒成最终的消息（content、stop_reason、usage）。
    private func stream(_ req: AIRequest, onText: ((String) throws -> Void)?, firstEventOnly: Bool = false) async throws -> JSONObject? {
        var lines = LineSplitter()
        var decoder = SSEDecoder()
        var snapshot: JSONObject?
        var content: [JSONObject] = []
        var buffers: [Int: String] = [:]          // 工具参数的原文，按内容块编号

        // 返回 false 表示可以停了
        func handle(_ sse: SSEDecoder.Event) throws -> Bool {
            switch sse.event {
            case "message_start", "message_delta", "message_stop", "content_block_start", "content_block_delta",
                 "content_block_stop":
                guard case var .object(data) = try JSON.parse(sse.data) else { return true }
                if data["type"] == nil { data["type"] = .string(sse.event!) }
                try apply(data)
                return !firstEventOnly
            case "error":
                let body = (try? JSON.parse(sse.data)) ?? .string(sse.data)
                var said = WireRules.detail(body)
                if said.isEmpty { said = WireRules.detail(.string(Py.str(body))) }
                throw WireRules.statusError(200, said, profile.apiKey)
            default:
                return true
            }
        }

        func apply(_ event: JSONObject) throws {
            let type = event["type"]?.stringValue ?? ""
            if type == "message_start" {
                snapshot = event["message"]?.objectValue ?? JSONObject()
                content = (snapshot?["content"]?.arrayValue ?? []).compactMap(\.objectValue)
                return
            }
            guard snapshot != nil else { throw WireError(WireRules.interrupted) }     // 没有 message_start 就来了别的事件
            switch type {
            case "content_block_start":
                content.append(event["content_block"]?.objectValue ?? JSONObject())
            case "content_block_delta":
                guard let index = event["index"]?.intValue, index >= 0, index < content.count,
                      let delta = event["delta"]?.objectValue else { return }
                let kind = content[index]["type"]?.stringValue ?? ""
                switch delta["type"]?.stringValue ?? "" {
                case "text_delta":
                    if kind == "text", let piece = delta["text"]?.stringValue {
                        content[index]["text"] = .string((content[index]["text"]?.stringValue ?? "") + piece)
                        try onText?(piece)
                    }
                case "input_json_delta":
                    if kind == "tool_use" || kind == "server_tool_use", let piece = delta["partial_json"]?.stringValue {
                        let buffer = (buffers[index] ?? "") + piece
                        buffers[index] = buffer
                        if !buffer.isEmpty {
                            switch JSONPrefix.check(buffer) {
                            case .complete: content[index]["input"] = try JSON.parse(buffer)
                            case .incomplete: break
                            case .invalid:
                                throw WireError("模型服务返回的内容无法解析（可能是工具参数不完整），这一轮没有完成，可以重试。")
                            }
                        }
                    }
                case "citations_delta":
                    if kind == "text", let citation = delta["citation"] {
                        var list = content[index]["citations"]?.arrayValue ?? []
                        list.append(citation)
                        content[index]["citations"] = .array(list)
                    }
                case "thinking_delta":
                    if kind == "thinking", let piece = delta["thinking"]?.stringValue {
                        content[index]["thinking"] = .string((content[index]["thinking"]?.stringValue ?? "") + piece)
                    }
                case "signature_delta":
                    if kind == "thinking", let signature = delta["signature"] { content[index]["signature"] = signature }
                default:
                    break
                }
            case "message_delta":
                if let delta = event["delta"]?.objectValue {
                    snapshot?["stop_reason"] = delta["stop_reason"] ?? .null
                    snapshot?["stop_sequence"] = delta["stop_sequence"] ?? .null
                }
                if let usage = event["usage"]?.objectValue {
                    var current = snapshot?["usage"]?.objectValue ?? JSONObject()
                    for (key, value) in usage.pairs where !value.isNull { current[key] = value }
                    snapshot?["usage"] = .object(current)
                }
            default:
                break
            }
        }

        for try await piece in req.body {
            for line in lines.feed(piece) {
                if let sse = decoder.decode(line), try !handle(sse) {
                    snapshot?["content"] = .array(content.map(JSON.object))
                    return snapshot
                }
            }
        }
        if let rest = lines.finish(), let sse = decoder.decode(rest) { _ = try handle(sse) }
        snapshot?["content"] = .array(content.map(JSON.object))
        return snapshot
    }

    func send(system: String, tools: [JSON], messages: [JSON], onText: @escaping (String) throws -> Void,
              hold: @escaping Hold) async throws -> Reply {
        guard let url = URL(string: endpoint("/v1/messages")) else { throw WireRules.unreachable(profile) }
        let (systemParam, messagesParam) = prompt(system, messages)
        let body: JSON = ["max_tokens": .int(WireRules.maxTokens), "messages": .array(messagesParam),
                          "model": .string(profile.model), "system": systemParam,
                          "tools": .array(AnthropicWire.toolsJSON(tools)), "stream": true]
        let (req, _) = try await open(url, "POST", body.data(), timeout: WireRules.readTimeout,
                                      retries: WireRules.maxRetries, listing: false, hold: hold)
        hold(req)
        defer {
            hold(nil)
            req.cancel()
        }
        let final: JSONObject
        do {
            guard let message = try await stream(req, onText: onText) else { throw WireError(WireRules.interrupted) }
            final = message
        } catch let error as WireError {
            throw error
        } catch let error as TurnStopped {
            throw error
        } catch is JSONParseError {
            throw WireError("模型服务返回的内容无法解析（可能是工具参数不完整），这一轮没有完成，可以重试。")
        } catch {
            if WireRules.classify(error) == .cancelled { throw TurnStopped() }
            throw WireError(WireRules.interrupted)
        }

        // 空的文字块原样发回去会被接口拒绝
        let blocks = (final["content"]?.arrayValue ?? []).compactMap(\.objectValue).filter { b in
            !(b["type"] == "text" && Py.strip(b["text"].map { Py.falsy($0) ? "" : Py.str($0) } ?? "").isEmpty)
        }
        let text = blocks.filter { $0["type"] == "text" }.map { b in b["text"].map { Py.falsy($0) ? "" : Py.str($0) } ?? "" }.joined()
        let calls = blocks.filter { $0["type"] == "tool_use" }.prefix(WireRules.maxToolCalls).map { b -> ToolCall in
            ToolCall(id: b["id"].map { Py.falsy($0) ? "" : Py.str($0) } ?? "", name: b["name"].map { Py.falsy($0) ? "" : Py.str($0) } ?? "",
                     args: b["input"]?.objectValue, raw: (b["input"] ?? .null).serialized(spaced: true))
        }
        var stop = ["max_tokens": "length", "refusal": "refusal", "tool_use": "tools"][final["stop_reason"]?.stringValue ?? ""] ?? "end"
        if !calls.isEmpty && stop == "end" { stop = "tools" }       // 个别兼容服务调了工具却不改 stop_reason
        let usage = final["usage"]?.objectValue ?? JSONObject()
        let used = ["input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"]
            .map { WireRules.intValue(usage[$0]) }.reduce(0, +)
        let message: JSON? = blocks.isEmpty ? nil : ["role": "assistant", "content": .array(blocks.map(JSON.object))]
        return Reply(message: message, text: text, calls: Array(calls), stop: stop,
                     usage: (used, WireRules.intValue(usage["output_tokens"])))
    }

    func ping() async throws {
        guard let url = URL(string: endpoint("/v1/messages")) else { throw WireRules.unreachable(profile) }
        let body: JSON = ["max_tokens": 16, "messages": [["role": "user", "content": .string(WireRules.pingText)]],
                          "model": .string(profile.model), "tools": .array(AnthropicWire.toolsJSON(Tools.definitions)),
                          "stream": true]
        let (req, _) = try await open(url, "POST", body.data(), timeout: WireRules.pingTimeout, retries: 0, listing: false,
                                      hold: nil)
        defer { req.cancel() }
        do {
            _ = try await stream(req, onText: nil, firstEventOnly: true)    // 收到第一个事件就够了
        } catch let error as WireError {
            throw error
        } catch is JSONParseError {
            throw WireError("模型服务返回的内容无法解析（可能是工具参数不完整），这一轮没有完成，可以重试。")
        } catch {
            throw WireError(WireRules.interrupted)
        }
    }

    /// 问服务商有哪些模型（GET {接口地址}/v1/models），一页页翻。官方接口一次取完，只要对新用户开放的（active）；
    /// 兼容服务不一定认识这两个参数，就不带。
    func listModels() async throws -> ModelList {
        var params: [(String, String)] = profile.isAnthropicOfficial
            ? [("limit", String(WireRules.maxModels)), ("lifecycle[]", "active")] : []
        var ids: [String] = []
        for _ in 0..<WireRules.listPages {
            guard let url = WireRules.url(endpoint("/v1/models"), params) else { throw WireRules.unreachable(profile) }
            let (req, _) = try await open(url, "GET", nil, timeout: WireRules.pingTimeout, retries: 0, listing: true, hold: nil)
            let raw: Data
            do {
                raw = try await req.readAll(limit: WireRules.listBytes)
            } catch is AIRequest.TooLarge {
                req.cancel()
                throw WireError("服务商返回的模型列表太大，读不下来。模型名称请照它的文档手动填写。")
            } catch {
                throw WireError("和模型服务的连接中断了，请重试。", offline: true)
            }
            guard let page = try? JSON.parse(String(decoding: raw, as: UTF8.self)), case let .object(body) = page else {
                throw WireError(WireRules.notAList)
            }
            let before = ids.count
            for item in body["data"]?.arrayValue ?? [] {
                let name = WireRules.modelID(item)
                if !name.isEmpty && !ids.contains(name) { ids.append(name) }
            }
            // 这一页没有新东西就停：有的兼容服务不理会翻页参数，每次都回同一页
            let hasMore = body["has_more"].map { $0 != false } ?? true
            guard let last = body["last_id"]?.stringValue, !last.isEmpty, hasMore, ids.count > before,
                  ids.count < WireRules.maxModels, !(body["data"]?.arrayValue ?? []).isEmpty else { break }
            params = params.filter { $0.0 != "after_id" } + [("after_id", last)]
        }
        if ids.isEmpty { throw WireError(WireRules.emptyList) }
        return ModelList(ids: Array(ids.prefix(WireRules.maxModels)))
    }
}
