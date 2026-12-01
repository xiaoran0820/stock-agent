import Foundation

/// 一轮对话中的输出回调。
protocol TurnSink: AnyObject {
    func delta(_ text: String)                       // 正在生成的文字片段
    func message(_ text: String)                     // 一段完整的助手文字
    func toolStart(_ id: String, _ name: String, _ args: JSON)
    func toolEnd(_ id: String, _ result: ToolResult)
    func notice(_ text: String)                      // 提示信息（不算出错）
    func error(_ text: String)
    func usage(_ input: Int, _ output: Int)
}

/// 对话的「大脑」：处理一轮对话、打断正在进行的一轮。iPhone 上只有直连自己的 API 这一种（DirectBrain）；
/// 测试里换成可控的替身。
protocol ChatBrain: AnyObject {
    func runTurn(_ conversation: JSONObject, _ text: String, _ sink: TurnSink, _ stop: StopFlag) async throws
    func interrupt(_ cid: String)
}

/// 停止按钮（多个线程会看它）。
final class StopFlag {
    private let lock = NSLock()
    private var value = false

    var isSet: Bool {
        lock.lock()
        defer { lock.unlock() }
        return value
    }

    func set() {
        lock.lock()
        value = true
        lock.unlock()
    }
}

/// 系统提示词和每轮附带给模型的环境信息。提示词来自共用数据表（Python 版 brain/prompts.py 导出）。
enum Prompts {
    static let system = Shared.data["system_prompt"]?.stringValue ?? ""

    /// 附在每条用户消息后面的环境信息（当前时间 + 各市场交易状态）。
    static func contextNote(_ now: Date) -> String {
        let local = LocalTime(now, Markets.cnTimeZone)
        var parts: [String] = []
        for m in ["CN", "HK", "US"] {
            let st = MarketHours.status(m, now: now)
            let localTime = st["local_time"]?.stringValue ?? ""
            let extra = m == "US" ? "（当地 \(String(localTime.dropFirst(5)))）" : ""
            parts.append("\(st["name"]?.stringValue ?? "")\(st["phase"]?.stringValue ?? "")\(extra)")
        }
        let weekday = Array("一二三四五六日")[local.weekday]
        return "【应用环境信息，非用户输入】当前北京时间 \(local.format("%Y-%m-%d %H:%M")) 周\(weekday)；"
            + parts.joined(separator: "，") + "。交易状态未识别节假日。"
    }
}

/// 直连用户自己接入的 API：agent 循环在手机上运行。对应 Python 版 brain/direct.py。
///
/// 模型推理在用户填的服务商那里，而「想一步、调工具、再想一步」的循环、对话历史、工具执行全在本机。
/// 发给模型的消息历史按服务商返回的原始形状存进本地数据库，下一轮原样发回去（带思考内容的模型要求这样做）；
/// 这一轮没走完（被打断、出错）时不留半截历史，只记一段文字说明，随下一条用户消息带给模型。
final class DirectBrain: ChatBrain {
    static let maxStepsDefault = 12                 // 一轮里最多向模型发几次请求（每次工具往返算一次）
    static let turnTimeout: TimeInterval = 600      // 一轮最长用时（秒）
    static let maxHistoryChars = 160_000            // 发给模型的历史太长时，从最早的一轮开始丢
    static let carryChars = 6000                    // 文字说明的长度上限
    static let notConnected = "还没有接入 AI 模型。请打开「设置」，在「AI 接口」里填写你自己的 API。"
    static let fixInSettings = "可以到「设置」的「AI 接口」里检查或更换。"
    static let stopped = "已停止。"

    let ctx: ToolContext
    let profiles: AIProfileStore
    var maxSteps = DirectBrain.maxStepsDefault
    /// 执行工具（测试里换成替身，不去取真实行情）
    var execute: (String, JSON?, ToolContext) async -> ToolResult = { await Tools.execute($0, $1, $2) }
    private let lock = NSLock()
    private var closers: [String: AIRequest] = [:]
    private var wireCache: (AIProfile, Wire)?

    init(ctx: ToolContext, profiles: AIProfileStore) {
        self.ctx = ctx
        self.profiles = profiles
    }

    /// 设置没变就沿用同一个客户端
    func wire(for profile: AIProfile) -> Wire {
        lock.lock()
        defer { lock.unlock() }
        if let cached = wireCache, cached.0 == profile { return cached.1 }
        let wire = WireRules.make(profile)
        wireCache = (profile, wire)
        return wire
    }

    /// 掐断正在读的流，后台的这一轮会立刻从等待中出来。
    func interrupt(_ cid: String) {
        lock.lock()
        let request = closers[cid]
        lock.unlock()
        request?.cancel()
    }

    // MARK: 历史的整理

    /// 保留最后 limit 个字，从整行处截断。
    static func clipTail(_ text: String, _ limit: Int) -> String {
        let scalars = Array(text.unicodeScalars)
        if scalars.count <= limit { return text }
        let tail = Array(scalars[(scalars.count - limit)...])
        let cut = tail.firstIndex(of: "\n")
        var kept = String(String.UnicodeScalarView(tail))
        if let cut, cut < tail.count - 1 { kept = String(String.UnicodeScalarView(tail[(cut + 1)...])) }
        return "……\n" + kept
    }

    /// 把页面上已有的对话记录整理成一段文字。用在没有可沿用的原始历史时：这段对话之前是用别的模型或别的方式进行的，
    /// 或者中途换了接口设置。
    static func transcriptDigest(_ messages: [JSONObject]) -> String {
        var lines: [String] = []
        for m in messages {
            let content = m["content"]?.objectValue ?? JSONObject()
            if m["kind"] == "text", let text = content["text"], !Py.falsy(text) {
                let who = m["role"] == "user" ? "用户" : "助手"
                lines.append("\(who)：\(Py.prefix(Py.str(text), 1500))")
            } else if m["kind"] == "tool", content["status"] == "ok" {
                let title = content["title"].flatMap { Py.falsy($0) ? nil : $0 } ?? content["name"] ?? .null
                lines.append("（调用了工具：\(Py.str(title))）")
            }
        }
        if lines.isEmpty { return "" }
        return "【应用记录，非用户输入】这段对话此前的内容如下。当时工具取回的原始数据没有保留，需要数据时请重新调用工具。\n"
            + clipTail(lines.joined(separator: "\n"), carryChars) + "\n【记录结束】"
    }

    static func unfinishedDigest(_ log: [String]) -> String {
        "【应用记录，非用户输入】上一轮对话没有完成（被打断或出错），当时的内容如下。\n"
            + clipTail(log.joined(separator: "\n"), carryChars / 2) + "\n【记录结束】"
    }

    /// 是不是一条「用户说的话」（而不是工具结果）。裁剪历史只能从这样的位置下刀。
    static func startsTurn(_ message: JSON) -> Bool {
        guard message["role"] == "user" else { return false }
        if case let .array(blocks)? = message["content"] {
            return !blocks.contains { $0["type"] == "tool_result" }
        }
        return true
    }

    /// 历史超长时丢掉最早的几轮（按整轮丢，保证剩下的仍以用户消息开头），至少保留最近一轮。
    static func trimHistory(_ messages: [JSON], limit: Int = maxHistoryChars) -> [JSON] {
        func size(_ items: ArraySlice<JSON>) -> Int { Py.len(JSON.array(Array(items)).serialized(spaced: true)) }
        let starts = messages.indices.filter { startsTurn(messages[$0]) }
        for start in starts where size(messages[start...]) <= limit { return Array(messages[start...]) }
        return starts.last.map { Array(messages[$0...]) } ?? messages
    }

    // MARK: 一轮

    func runTurn(_ conversation: JSONObject, _ text: String, _ sink: TurnSink, _ stop: StopFlag) async throws {
        guard let profile = profiles.get() else {
            sink.error(DirectBrain.notConnected)
            return
        }
        let cid = Py.str(conversation["id"] ?? .null)
        let store = ctx.store
        let state = store.getBrainState(cid) ?? JSONObject()
        let fingerprint = profile.fingerprint
        var history: [JSON]
        var carry: String
        if state["fingerprint"]?.stringValue == fingerprint, case let .array(saved)? = state["messages"] {
            history = saved
            carry = state["carry"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""
        } else {
            // 没有能沿用的历史：把页面上的对话记录整理成文字带上（最后一条是刚发的这句，不算）
            history = []
            carry = DirectBrain.transcriptDigest(Array(((try? store.messages(cid)) ?? []).dropLast()))
        }
        let wire = self.wire(for: profile)
        var turn = [wire.userMessage(text, note: Prompts.contextNote(ctx.data.clock()), carry: carry)]
        var log = ["用户：\(text)"]

        let hold: Hold = { [weak self] request in
            guard let self else { return }
            self.lock.lock()
            if let request { self.closers[cid] = request } else { self.closers[cid] = nil }
            self.lock.unlock()
            if let request, stop.isSet { request.cancel() }      // 停止按钮按在了连接建立之前：现在补上
        }

        var outcome: String
        do {
            outcome = try await loop(wire, history, &turn, &log, sink, stop, hold)
        } catch let error as WireError {
            outcome = stop.isSet ? "stopped" : "failed"
            if stop.isSet {
                sink.notice(DirectBrain.stopped)
            } else {
                sink.error(error.message + (error.config ? DirectBrain.fixInSettings : ""))
            }
        } catch {
            hold(nil)
            if !(stop.isSet || error is TurnStopped) { throw error }
            outcome = "stopped"                       // 停止时连接是从另一个线程掐断的
            sink.notice(DirectBrain.stopped)
        }
        hold(nil)

        let saved: JSONObject
        switch outcome {
        case "done":
            saved = ["fingerprint": .string(fingerprint), "messages": .array(DirectBrain.trimHistory(history + turn)), "carry": ""]
        case "refused":                                // 被拒绝的那句话不带进后面的上下文
            saved = ["fingerprint": .string(fingerprint), "messages": .array(history), "carry": .string(carry)]
        default:
            let note = DirectBrain.clipTail((carry.isEmpty ? "" : carry + "\n") + DirectBrain.unfinishedDigest(log),
                                            DirectBrain.carryChars)
            saved = ["fingerprint": .string(fingerprint), "messages": .array(history), "carry": .string(note)]
        }
        store.setBrainState(cid, saved)
    }

    /// 返回这一轮的结局：done / stopped / refused / failed。turn 里攒着这一轮新增的消息。
    private func loop(_ wire: Wire, _ history: [JSON], _ turn: inout [JSON], _ log: inout [String], _ sink: TurnSink,
                      _ stop: StopFlag, _ hold: @escaping Hold) async throws -> String {
        let deadline = Date().addingTimeInterval(DirectBrain.turnTimeout)
        for step in 0..<maxSteps {
            if stop.isSet {
                sink.notice(DirectBrain.stopped)
                return "stopped"
            }
            if Date() > deadline {
                sink.error("这一轮用时过长，已中止。可以把问题拆小一点再试。")
                return "failed"
            }
            let partial = Partial()
            let reply: Reply
            do {
                reply = try await wire.send(system: Prompts.system, tools: Tools.definitions, messages: history + turn,
                                            onText: { piece in
                                                if stop.isSet { throw TurnStopped() }
                                                partial.append(piece)
                                                sink.delta(piece)
                                            }, hold: hold)
            } catch {
                if !partial.text.isEmpty { log.append("助手（没说完）：" + partial.text) }
                throw error
            }
            sink.usage(reply.usage.0, reply.usage.1)
            if stop.isSet {
                if !partial.text.isEmpty { log.append("助手（没说完）：" + partial.text) }
                sink.notice(DirectBrain.stopped)
                return "stopped"
            }
            if !Py.strip(reply.text).isEmpty {
                sink.message(reply.text)
                log.append("助手：" + reply.text)
            }
            if reply.stop == "refusal" {
                sink.notice("模型没有回应这个请求。")
                return "refused"
            }
            guard let message = reply.message else {
                sink.error("模型这一步没有返回任何内容，这一轮没有完成。可以重试，或到设置里换一个模型。")
                return "failed"
            }
            if reply.stop == "length" {
                if !reply.calls.isEmpty {
                    sink.error("模型的回复超出了长度上限，工具调用不完整，这一轮没有完成。可以把问题拆小一点再试。")
                    return "failed"
                }
                turn.append(message)
                sink.notice("回复达到了长度上限，可能没有说完。")
                return "done"
            }
            turn.append(message)
            if reply.calls.isEmpty { return "done" }

            var results: [(ToolCall, ToolResult)] = []
            for (n, call) in reply.calls.enumerated() {
                if stop.isSet {
                    sink.notice(DirectBrain.stopped)
                    return "stopped"
                }
                let toolID = "step\(step)-\(n)"          // 页面上用的编号；服务商给的 id 不保证各步之间不重复
                let args: JSON = call.args.map(JSON.object) ?? .object([:])
                sink.toolStart(toolID, call.name, args)
                let result: ToolResult
                if call.args == nil {
                    result = ToolResult(["error": "工具参数不是合法的 JSON 对象，请重新给出参数",
                                         "received": .string(Py.prefix(call.raw, 300))], isError: true)
                } else {
                    result = await execute(call.name, args, ctx)
                }
                sink.toolEnd(toolID, result)
                log.append("（调用了工具：\(Tools.describeCall(call.name, args))）")
                results.append((call, result))
            }
            turn.append(contentsOf: wire.toolResults(results))
        }
        sink.error("这一轮已经和模型往返了 \(maxSteps) 次还没有结束，先停在这里。可以把问题拆小一点再问。")
        return "failed"
    }

    /// 这一步已经收到的文字（流式回调在别的线程上，用锁保护）。
    private final class Partial {
        private let lock = NSLock()
        private var pieces: [String] = []
        func append(_ s: String) {
            lock.lock()
            pieces.append(s)
            lock.unlock()
        }
        var text: String {
            lock.lock()
            defer { lock.unlock() }
            return pieces.joined()
        }
    }
}
