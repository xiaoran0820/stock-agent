import Foundation
import Network

/// 只监听 127.0.0.1 的 HTTP/1.1 服务（Network 框架）。页面、接口和实时推送（SSE）都走它。
///
/// 支持保持连接（一个连接上连续处理多个请求）和分块传输的推送响应。请求体只认 Content-Length
/// （页面的 fetch 都是这样发的）。别的设备连不上：只绑定在本机回环地址上。
public final class HTTPServer {
    public typealias Handler = (HTTPRequest) async -> HTTPResponse

    public struct Limits {
        public var maxHeaderBytes = 32 * 1024
        public var maxBodyBytes = 2 * 1024 * 1024
        /// 保持着但没有请求的连接，过这么久关掉
        public var idleTimeout: TimeInterval = 120
        public init() {}
    }

    public enum ServerError: Error, CustomStringConvertible {
        case cannotListen(port: UInt16, underlying: Error)
        public var description: String {
            switch self {
            case let .cannotListen(port, error): return "无法在端口 \(port) 上启动本地服务：\(error)"
            }
        }
    }

    private let handler: Handler
    private let limits: Limits
    private let queue = DispatchQueue(label: "kanpan.http.listener")
    private var listener: NWListener?
    private var connections: [ObjectIdentifier: HTTPConnection] = [:]
    private var _port: UInt16?
    /// 监听出错停下了（比如 App 在后台被挂起时系统收回了端口）。在内部队列上调用。
    public var onListenerFailure: ((Error) -> Void)?

    public init(limits: Limits = Limits(), handler: @escaping Handler) {
        self.limits = limits
        self.handler = handler
    }

    /// 正在监听的端口；没在监听时是 nil。
    public var port: UInt16? { queue.sync { _port } }

    public var isListening: Bool { queue.sync { listener?.state == .ready } }

    /// 在 127.0.0.1 的 port 上开始监听（0 表示让系统挑一个空闲端口）。completion 在内部队列上调用，
    /// 给出实际的端口。端口被占用时报错，不会和别的程序共用端口。
    public func start(port: UInt16, completion: @escaping (Result<UInt16, Error>) -> Void) {
        queue.async { self.startOnQueue(port: port, completion: completion) }
    }

    private func startOnQueue(port: UInt16, completion: @escaping (Result<UInt16, Error>) -> Void) {
        listener?.cancel()
        listener = nil
        _port = nil
        let parameters = NWParameters.tcp
        if let tcp = parameters.defaultProtocolStack.transportProtocol as? NWProtocolTCP.Options {
            tcp.noDelay = true
        }
        parameters.allowLocalEndpointReuse = false
        parameters.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: NWEndpoint.Port(rawValue: port) ?? .any)
        let listener: NWListener
        do {
            listener = try NWListener(using: parameters)
        } catch {
            completion(.failure(ServerError.cannotListen(port: port, underlying: error)))
            return
        }
        var reported = false
        listener.stateUpdateHandler = { [weak self, weak listener] state in
            guard let self, let listener else { return }
            switch state {
            case .ready:
                guard !reported else { return }
                reported = true
                self._port = listener.port?.rawValue
                completion(.success(listener.port?.rawValue ?? port))
            case let .failed(error), let .waiting(error):
                // 端口被占用之类的问题不会自己好起来，直接当失败处理
                listener.cancel()
                if self.listener === listener {
                    self.listener = nil
                    self._port = nil
                }
                if !reported {
                    reported = true
                    completion(.failure(ServerError.cannotListen(port: port, underlying: error)))
                } else {
                    self.onListenerFailure?(error)
                }
            default:
                break
            }
        }
        listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
        self.listener = listener
        listener.start(queue: queue)
    }

    /// 停止监听并断开所有连接。
    public func stop() {
        queue.sync {
            listener?.cancel()
            listener = nil
            _port = nil
            for connection in connections.values { connection.close() }
            connections.removeAll()
        }
    }

    private func accept(_ nw: NWConnection) {
        let connection = HTTPConnection(connection: nw, limits: limits, handler: handler)
        let key = ObjectIdentifier(connection)
        connections[key] = connection
        connection.onClose = { [weak self] in
            self?.queue.async { self?.connections[key] = nil }
        }
        connection.start()
    }
}

/// 一个 TCP 连接：按顺序读请求、交给处理函数、写回响应。状态都只在自己的队列上改。
final class HTTPConnection {
    private let nw: NWConnection
    private let limits: HTTPServer.Limits
    private let handler: HTTPServer.Handler
    let queue = DispatchQueue(label: "kanpan.http.connection")
    private var buffer = Data()
    private var busy = false            // 正在处理一个请求（包括推送中）
    private var receiving = false
    private var peerClosed = false
    private(set) var closed = false
    private var streamTask: Task<Void, Never>?
    private var idleTimer: DispatchWorkItem?
    private let remoteHost: String?
    var onClose: (() -> Void)?

    init(connection: NWConnection, limits: HTTPServer.Limits, handler: @escaping HTTPServer.Handler) {
        nw = connection
        self.limits = limits
        self.handler = handler
        if case let .hostPort(host, _) = connection.endpoint {
            var text = "\(host)"
            if let percent = text.firstIndex(of: "%") { text = String(text[..<percent]) }   // 去掉 IPv6 的网卡后缀
            remoteHost = text
        } else {
            remoteHost = nil
        }
    }

    func start() {
        queue.async {
            self.nw.stateUpdateHandler = { [weak self] state in
                switch state {
                case .failed, .cancelled: self?.close()
                default: break
                }
            }
            self.nw.start(queue: self.queue)
            self.armIdleTimer()
            self.receiveMore()
        }
    }

    /// 关掉连接（可以从任何线程调）。
    func close() {
        queue.async { self.closeOnQueue() }
    }

    private func closeOnQueue() {
        guard !closed else { return }
        closed = true
        idleTimer?.cancel()
        streamTask?.cancel()
        streamTask = nil
        nw.cancel()
        onClose?()
        onClose = nil
    }

    private func armIdleTimer() {
        idleTimer?.cancel()
        let item = DispatchWorkItem { [weak self] in
            guard let self, !self.busy else { return }
            self.closeOnQueue()
        }
        idleTimer = item
        queue.asyncAfter(deadline: .now() + limits.idleTimeout, execute: item)
    }

    // MARK: 读请求

    private func receiveMore() {
        guard !receiving, !peerClosed, !closed else { return }
        // 推送中或处理中也一直挂着一个读：对方断开时能马上知道。缓冲太多就先不读了。
        guard buffer.count < limits.maxHeaderBytes + limits.maxBodyBytes else { return }
        receiving = true
        nw.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) { [weak self] data, _, isComplete, error in
            guard let self else { return }
            self.receiving = false
            if let data, !data.isEmpty { self.buffer.append(data) }
            if isComplete || error != nil {
                self.peerClosed = true
                self.streamTask?.cancel()          // 推送中的话，让推送的任务停下
                if !self.busy { self.processBuffer() }
                return
            }
            if self.busy {
                self.receiveMore()
            } else {
                self.processBuffer()
            }
        }
    }

    private enum Parsed {
        case needMore
        case failure(Int, String)
        case request(HTTPRequest, keepAlive: Bool)
    }

    private func processBuffer() {
        guard !busy, !closed else { return }
        switch parse() {
        case .needMore:
            if peerClosed { closeOnQueue() } else { receiveMore() }
        case let .failure(status, message):
            busy = true
            let request = HTTPRequest(method: "GET", target: "/", remoteHost: remoteHost)
            send(HTTPResponse.error(message, status: status), for: request, keepAlive: false)
        case let .request(request, keepAlive):
            busy = true
            idleTimer?.cancel()
            receiveMore()
            let handler = self.handler
            Task {
                let response = await handler(request)
                self.queue.async { self.send(response, for: request, keepAlive: keepAlive) }
            }
        }
    }

    private func parse() -> Parsed {
        let separator = Data([13, 10, 13, 10])
        guard let headEnd = buffer.range(of: separator) else {
            return buffer.count > limits.maxHeaderBytes ? .failure(431, "请求头太大") : .needMore
        }
        let headLength = headEnd.lowerBound - buffer.startIndex
        guard headLength <= limits.maxHeaderBytes else { return .failure(431, "请求头太大") }
        let headData = buffer.subdata(in: buffer.startIndex..<headEnd.lowerBound)
        let head = String(data: headData, encoding: .utf8) ?? String(decoding: headData, as: UTF8.self)
        var lines = head.components(separatedBy: "\r\n")
        let requestLine = lines.removeFirst()
        let parts = requestLine.split(separator: " ", omittingEmptySubsequences: true)
        guard parts.count == 3, parts[2].hasPrefix("HTTP/1."), parts[1].hasPrefix("/") else {
            return .failure(400, "请求格式不对")
        }
        var headers = HTTPHeaders()
        for line in lines where !line.isEmpty {
            guard let colon = line.firstIndex(of: ":") else { return .failure(400, "请求头格式不对") }
            headers.add(line[..<colon].trimmingCharacters(in: .whitespaces),
                        line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces))
        }
        // 两个 Host 头的请求不知道该信哪个，直接拒绝（RFC 9112 的要求）
        if headers.items.filter({ $0.name.lowercased() == "host" }).count > 1 { return .failure(400, "请求头格式不对") }
        if headers["transfer-encoding"] != nil { return .failure(501, "不支持分块上传的请求") }
        var length = 0
        if let text = headers["content-length"] {
            guard let n = Int(text), n >= 0 else { return .failure(400, "请求头格式不对") }
            length = n
        }
        guard length <= limits.maxBodyBytes else { return .failure(413, "请求内容太大") }
        let bodyStart = headEnd.upperBound
        guard buffer.endIndex - bodyStart >= length else { return .needMore }
        let body = buffer.subdata(in: bodyStart..<(bodyStart + length))
        buffer = buffer.subdata(in: (bodyStart + length)..<buffer.endIndex)
        let version = String(parts[2])
        let connection = headers["connection"]?.lowercased() ?? ""
        let keepAlive = version == "HTTP/1.1" ? !connection.contains("close") : connection.contains("keep-alive")
        let request = HTTPRequest(method: String(parts[0]), target: String(parts[1]), headers: headers, body: body,
                                  remoteHost: remoteHost)
        return .request(request, keepAlive: keepAlive)
    }

    // MARK: 写响应

    private func head(_ response: HTTPResponse, extra: [(String, String)]) -> Data {
        var text = "HTTP/1.1 \(response.status) \(HTTPResponse.reason(response.status))\r\n"
        for (name, value) in response.headers { text += "\(name): \(value)\r\n" }
        for (name, value) in extra { text += "\(name): \(value)\r\n" }
        text += "\r\n"
        return Data(text.utf8)
    }

    private func send(_ response: HTTPResponse, for request: HTTPRequest, keepAlive: Bool) {
        guard !closed else { return }
        let keep = keepAlive && !peerClosed
        switch response.body {
        case let .data(body):
            var extra = [("connection", keep ? "keep-alive" : "close")]
            if response.status != 304 { extra.insert(("content-length", String(body.count)), at: 0) }
            var payload = head(response, extra: extra)
            if request.method != "HEAD", response.status != 304 { payload.append(body) }
            nw.send(content: payload, completion: .contentProcessed { [weak self] error in
                guard let self else { return }
                self.finishResponse(ok: error == nil, keepAlive: keep)
            })
        case let .stream(producer):
            let payload = head(response, extra: [("transfer-encoding", "chunked"),
                                                 ("connection", keep ? "keep-alive" : "close")])
            nw.send(content: payload, completion: .contentProcessed { _ in })
            let writer = ChunkWriter(connection: self)
            streamTask = Task {
                await producer(writer)
                let finished = (try? await writer.finish()) != nil
                self.queue.async {
                    self.streamTask = nil
                    self.finishResponse(ok: finished, keepAlive: keep)
                }
            }
        }
    }

    private func finishResponse(ok: Bool, keepAlive: Bool) {
        busy = false
        guard ok, keepAlive, !peerClosed else {
            closeOnQueue()
            return
        }
        armIdleTimer()
        processBuffer()
    }

    /// 推送时写一块数据（分块传输编码）。连接已断时抛错。
    fileprivate func sendChunk(_ data: Data) async throws {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            queue.async {
                guard !self.closed, !self.peerClosed else {
                    continuation.resume(throwing: StreamClosed())
                    return
                }
                self.nw.send(content: data, completion: .contentProcessed { error in
                    if let error {
                        continuation.resume(throwing: error)
                    } else {
                        continuation.resume()
                    }
                })
            }
        }
    }
}

/// 推送时对方已经断开。
public struct StreamClosed: Error {}

private final class ChunkWriter: StreamWriter {
    private weak var connection: HTTPConnection?

    init(connection: HTTPConnection) { self.connection = connection }

    func write(_ data: Data) async throws {
        guard !data.isEmpty else { return }
        guard let connection else { throw StreamClosed() }
        var chunk = Data(String(data.count, radix: 16).utf8)
        chunk.append(contentsOf: [13, 10])
        chunk.append(data)
        chunk.append(contentsOf: [13, 10])
        try await connection.sendChunk(chunk)
    }

    func finish() async throws {
        guard let connection else { throw StreamClosed() }
        try await connection.sendChunk(Data("0\r\n\r\n".utf8))
    }
}

// 连接的状态只在它自己的队列上改；请求、响应是处理完就交出去的值。
extension HTTPConnection: @unchecked Sendable {}
extension HTTPRequest: @unchecked Sendable {}
extension HTTPResponse: @unchecked Sendable {}
