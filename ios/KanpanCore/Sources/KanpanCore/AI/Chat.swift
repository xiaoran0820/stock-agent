import Foundation

/// 正在进行的一轮对话：事件按序号存着，正在看的设备都能收到；换一台设备、或者页面重新连上来，
/// 先读已保存的消息，再从某个序号开始续看实时事件。
final class ChatTurn {
    let cid: String
    let lock = NSLock()
    private(set) var events: [JSON] = []
    private(set) var seq = 0
    var partial = ""
    var done = false
    var state = "running"
    let stop = StopFlag()
    var subscribers: [UUID: AsyncStream<JSON>.Continuation] = [:]
    var tokens = (0, 0)

    init(cid: String) { self.cid = cid }

    /// finishing：这是最后一个事件（「结束」），和标记结束放在同一把锁里，
    /// 正在连上来的设备要么在补发的事件里看到它，要么订阅后实时收到它。
    func emit(_ event: JSONObject, finishing: Bool = false) {
        lock.lock()
        if finishing { done = true }
        seq += 1
        var e = event
        e["seq"] = .int(seq)
        let json = JSON.object(e)
        events.append(json)
        let subs = Array(subscribers.values)
        lock.unlock()
        for sub in subs { sub.yield(json) }
    }
}

/// 把大脑的回调变成：写库 + 广播事件。
private final class ChatSink: TurnSink {
    let turn: ChatTurn
    let store: Store
    private let lock = NSLock()
    private(set) var toolMessages: [(String, JSONObject)] = []

    init(_ turn: ChatTurn, _ store: Store) {
        self.turn = turn
        self.store = store
    }

    func delta(_ text: String) {
        turn.lock.lock()
        turn.partial += text
        turn.lock.unlock()
        turn.emit(["type": "delta", "text": .string(text)])
    }

    func message(_ text: String) {
        guard let msg = try? store.addMessage(turn.cid, role: "assistant", kind: "text", content: ["text": .string(text)]) else {
            return
        }
        turn.lock.lock()
        turn.partial = ""
        turn.lock.unlock()
        turn.emit(["type": "message", "message": .object(msg)])
    }

    func toolStart(_ id: String, _ name: String, _ args: JSON) {
        let content: JSONObject = ["tool_id": .string(id), "name": .string(name), "title": .string(Tools.describeCall(name, args)),
                                   "status": "running"]
        guard let msg = try? store.addMessage(turn.cid, role: "assistant", kind: "tool", content: content) else { return }
        lock.lock()
        toolMessages.append((id, msg))
        lock.unlock()
        turn.emit(["type": "message", "message": .object(msg)])
    }

    func toolEnd(_ id: String, _ result: ToolResult) {
        lock.lock()
        guard let index = toolMessages.firstIndex(where: { $0.0 == id }) else {
            lock.unlock()
            return
        }
        var msg = toolMessages[index].1
        var content = msg["content"]?.objectValue ?? JSONObject()
        content["status"] = .string(result.isError ? "error" : "ok")
        if result.isError {
            content["error"] = .string(Py.prefix(Py.str(result.data["error"] ?? ""), 300))
        } else if let card = result.card, !Py.falsy(card) {
            content["card"] = card
        }
        msg["content"] = .object(content)
        toolMessages[index].1 = msg
        lock.unlock()
        try? store.updateMessage(msg["id"]?.intValue ?? 0, content)
        turn.emit(["type": "message", "message": .object(msg)])
    }

    func notice(_ text: String) {
        guard let msg = try? store.addMessage(turn.cid, role: "assistant", kind: "notice", content: ["text": .string(text)]) else {
            return
        }
        turn.emit(["type": "message", "message": .object(msg)])
    }

    func error(_ text: String) {
        turn.lock.lock()
        turn.state = "error"
        turn.lock.unlock()
        guard let msg = try? store.addMessage(turn.cid, role: "assistant", kind: "error", content: ["text": .string(text)]) else {
            return
        }
        turn.emit(["type": "message", "message": .object(msg)])
    }

    func usage(_ input: Int, _ output: Int) {
        turn.lock.lock()
        turn.tokens.0 += input
        turn.tokens.1 += output
        turn.lock.unlock()
    }

    /// 还标着「进行中」的工具调用（这一轮结束时要改成「未完成」）
    func finishRunningTools() {
        lock.lock()
        var changed: [JSONObject] = []
        for i in toolMessages.indices {
            var content = toolMessages[i].1["content"]?.objectValue ?? JSONObject()
            guard content["status"] == "running" else { continue }
            content["status"] = "error"
            content["error"] = "未完成"
            toolMessages[i].1["content"] = .object(content)
            changed.append(toolMessages[i].1)
        }
        lock.unlock()
        for msg in changed {
            try? store.updateMessage(msg["id"]?.intValue ?? 0, msg["content"]?.objectValue ?? JSONObject())
            turn.emit(["type": "message", "message": .object(msg)])
        }
    }
}

/// 对话编排：一轮对话在后台跑，事件写库并广播给所有正在看的设备。对应 Python 版 stockagent/chat.py。
final class ChatService {
    static let maxActiveTurns = 4
    static let maxMessageChars = 4000

    let store: Store
    let brain: ChatBrain
    private let lock = NSLock()
    private var turns: [String: ChatTurn] = [:]

    init(store: Store, brain: ChatBrain) {
        self.store = store
        self.brain = brain
    }

    /// 有没有正在回答的对话（App 切到后台时，据此决定要不要向系统多要一点时间把它答完）
    var hasActiveTurns: Bool { lock.locked { turns.values.contains { !$0.isDone } } }

    private func turn(_ cid: String) -> ChatTurn? {
        lock.lock()
        defer { lock.unlock() }
        return turns[cid]
    }

    static func publicConversation(_ conv: JSONObject) -> JSON {
        .object(JSONObject(Store.publicConversationColumns.map { ($0, conv[$0] ?? .null) }))
    }

    func view(_ cid: String) throws -> JSON {
        guard let conv = try store.getConversation(cid) else { throw APIError(404, "对话不存在") }
        guard let turn = turn(cid) else {
            return ["conversation": ChatService.publicConversation(conv), "messages": .array(try store.messages(cid).map(JSON.object)),
                    "turn": ["active": false, "seq": 0, "partial": ""]]
        }
        turn.lock.lock()            // 消息列表、未完成的文字、序号三者要取同一时刻的
        defer { turn.lock.unlock() }
        return ["conversation": ChatService.publicConversation(conv), "messages": .array(try store.messages(cid).map(JSON.object)),
                "turn": ["active": .bool(!turn.done), "seq": .int(turn.seq), "partial": .string(turn.partial)]]
    }

    func send(_ cid: String, _ raw: String) throws -> JSON {
        let text = Py.strip(raw)
        if text.isEmpty { throw APIError(400, "消息不能为空") }
        if Py.len(text) > ChatService.maxMessageChars { throw APIError(400, "消息太长（上限 \(ChatService.maxMessageChars) 字）") }
        guard var conv = try store.getConversation(cid) else { throw APIError(404, "对话不存在") }
        lock.lock()
        if let current = turns[cid], !current.isDone {
            lock.unlock()
            throw APIError(409, "上一条消息还在处理中，请等它完成或先点停止")
        }
        if turns.values.filter({ !$0.isDone }).count >= ChatService.maxActiveTurns {
            lock.unlock()
            throw APIError(429, "同时进行的对话太多，请稍后再试")
        }
        let turn = ChatTurn(cid: cid)
        turns[cid] = turn
        lock.unlock()
        if conv["title"] == "新对话" {
            let title = Py.prefix(text.replacingOccurrences(of: "\n", with: " "), 24)
            try store.updateConversation(cid, title: title)
            conv["title"] = .string(title)
        }
        let msg = try store.addMessage(cid, role: "user", kind: "text", content: ["text": .string(text)])
        turn.emit(["type": "message", "message": .object(msg)])
        let conversation = conv
        Task.detached { [self] in await self.run(turn, conversation, text) }
        return ["message": .object(msg), "seq": 0]
    }

    private func run(_ turn: ChatTurn, _ conv: JSONObject, _ text: String) async {
        let sink = ChatSink(turn, store)
        do {
            try await brain.runTurn(conv, text, sink, turn.stop)
        } catch {
            // 后台的任何异常都要变成用户看得到的错误（不把内部细节透给页面）
            sink.error("处理这条消息时出了内部错误（\(type(of: error))）。")
        }
        let leftover = turn.lock.locked { Py.strip(turn.partial) }
        if !leftover.isEmpty {                // 被打断时模型没给出完整消息：把已经显示的文字存下来
            sink.message(leftover + "\n\n*（回复未完成）*")
        }
        sink.finishRunningTools()
        let done: JSONObject = turn.lock.locked {
            let state = turn.stop.isSet && turn.state != "error" ? "stopped" : turn.state
            turn.state = state == "running" ? "idle" : state
            return ["type": "done", "state": .string(turn.state),
                    "usage": ["input_tokens": .int(turn.tokens.0), "output_tokens": .int(turn.tokens.1)]]
        }
        turn.emit(done, finishing: true)
    }

    func stop(_ cid: String) -> Bool {
        guard let turn = turn(cid), !turn.isDone else { return false }
        turn.stop.set()
        brain.interrupt(cid)
        return true
    }

    func delete(_ cid: String) throws {
        guard try store.getConversation(cid) != nil else { throw APIError(404, "对话不存在") }
        lock.lock()
        if let turn = turns[cid], !turn.isDone {
            lock.unlock()
            throw APIError(409, "这段对话还在生成中，请先停止")
        }
        turns[cid] = nil
        lock.unlock()
        try store.deleteConversation(cid)
    }

    /// SSE：先补发 seq > after 的事件，再推实时事件，直到这一轮结束。
    func stream(_ cid: String, after: Int) -> HTTPResponse {
        SSE.response { [self] send in
            guard let turn = turn(cid) else {
                try await send(["type": "done", "state": "idle", "seq": .int(after)])
                return
            }
            var continuation: AsyncStream<JSON>.Continuation!
            let live = AsyncStream<JSON>(bufferingPolicy: .unbounded) { continuation = $0 }
            let key = UUID()
            let subscriber = continuation!
            let (backlog, finished) = turn.lock.locked { () -> ([JSON], Bool) in
                let backlog = turn.events.filter { ($0["seq"]?.intValue ?? 0) > after }
                if !turn.done { turn.subscribers[key] = subscriber }
                return (backlog, turn.done)
            }
            defer {
                turn.lock.locked { turn.subscribers[key] = nil }
                subscriber.finish()
            }
            var last = after
            for event in backlog {
                last = event["seq"]?.intValue ?? last
                try await send(event)
            }
            if finished { return }
            for await event in live {
                let seq = event["seq"]?.intValue ?? 0
                if seq <= last { continue }
                last = seq
                try await send(event)
                if event["type"] == "done" { return }
            }
        }
    }
}

extension ChatTurn {
    var isDone: Bool {
        lock.lock()
        defer { lock.unlock() }
        return done
    }
}
