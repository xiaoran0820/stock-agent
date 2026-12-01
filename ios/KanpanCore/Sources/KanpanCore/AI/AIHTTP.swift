import Foundation

/// 发往模型服务的一次 HTTP 请求，边收边读。
///
/// 密钥只能去用户填的那个地址，所以：不跟随跳转（3xx 原样交回，由上层报「接口地址发生了跳转」）、不存也不带 Cookie、
/// 不用缓存，请求头只有调用方给的那几个（Swift 版不读任何环境变量）。
/// 停止按钮要能立刻生效：cancel() 从别的线程直接取消底层的任务，正在等数据的读取马上结束
/// （Python 版要对 socket 做 shutdown 才叫得醒阻塞的读取，见 wire._cutter；URLSession 取消任务就够了）。
final class AIRequest: NSObject, URLSessionDataDelegate {
    static let session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.httpCookieStorage = nil
        c.httpCookieAcceptPolicy = .never
        c.httpShouldSetCookies = false
        c.urlCache = nil
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        c.httpMaximumConnectionsPerHost = 4
        c.timeoutIntervalForResource = 3600
        return URLSession(configuration: c)
    }()

    struct Head {
        let status: Int
        /// 名字都是小写
        let headers: [String: String]
        var contentType: String { headers["content-type"] ?? "" }
    }

    private let request: URLRequest
    private let lock = NSLock()
    private var task: URLSessionDataTask?
    private var head: CheckedContinuation<Head, Error>?
    private var gotHead = false
    private var cancelled = false
    private var continuation: AsyncThrowingStream<Data, Error>.Continuation?
    let body: AsyncThrowingStream<Data, Error>

    /// timeout：两段数据之间最长等多久（也包括等对方开始回应）
    init(url: URL, method: String, headers: [(String, String)], body data: Data?, timeout: TimeInterval) {
        var r = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        r.httpMethod = method
        r.httpShouldHandleCookies = false
        for (name, value) in headers { r.setValue(value, forHTTPHeaderField: name) }
        r.httpBody = data
        request = r
        var saved: AsyncThrowingStream<Data, Error>.Continuation?
        body = AsyncThrowingStream(bufferingPolicy: .unbounded) { saved = $0 }
        super.init()
        continuation = saved
    }

    /// 发出请求，等响应头回来。连不上、超时、被取消时抛 URLError。
    func start() async throws -> Head {
        try await withCheckedThrowingContinuation { cont in
            lock.lock()
            if cancelled {
                lock.unlock()
                cont.resume(throwing: URLError(.cancelled))
                return
            }
            head = cont
            let task = AIRequest.session.dataTask(with: request)
            task.delegate = self
            self.task = task
            lock.unlock()
            task.resume()
        }
    }

    /// 立刻掐断（任何线程都可以调；还没发出去的话就不发了）。
    func cancel() {
        lock.lock()
        cancelled = true
        let task = self.task
        lock.unlock()
        task?.cancel()
    }

    /// 把剩下的正文读完（最多 limit 字节，超过时抛 tooLarge）。
    func readAll(limit: Int = .max) async throws -> Data {
        var out = Data()
        for try await chunk in body {
            out.append(chunk)
            if out.count > limit { throw TooLarge() }
        }
        return out
    }

    struct TooLarge: Error {}

    // MARK: URLSession 回调

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)                       // 不跟随跳转：这个 3xx 就是最终的响应
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        var headers: [String: String] = [:]
        let http = response as? HTTPURLResponse
        for (key, value) in http?.allHeaderFields ?? [:] {
            if let k = key as? String, let v = value as? String { headers[k.lowercased()] = v }
        }
        lock.lock()
        let cont = head
        head = nil
        gotHead = true
        lock.unlock()
        cont?.resume(returning: Head(status: http?.statusCode ?? 0, headers: headers))
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        continuation?.yield(data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        lock.lock()
        let cont = head
        head = nil
        lock.unlock()
        if let error {
            cont?.resume(throwing: error)
            continuation?.finish(throwing: error)
        } else {
            cont?.resume(throwing: URLError(.badServerResponse))
            continuation?.finish()
        }
    }
}

/// 把收到的字节按行切开（\n、\r\n、\r 都算换行，和 Python 的 bytes.splitlines 一样），一行可以跨好几段数据。
struct LineSplitter {
    private var buffer: [UInt8] = []
    private var pendingCR = false

    /// 喂进一段数据，返回其中已经完整的行（不含换行符）。
    mutating func feed(_ data: Data) -> [String] {
        var lines: [String] = []
        for byte in data {
            if pendingCR {
                pendingCR = false
                if byte == 0x0A { continue }          // \r\n 算一个换行
            }
            if byte == 0x0A || byte == 0x0D {
                lines.append(String(decoding: buffer, as: UTF8.self))
                buffer.removeAll(keepingCapacity: true)
                pendingCR = byte == 0x0D
            } else {
                buffer.append(byte)
            }
        }
        return lines
    }

    /// 流结束时剩下的半行
    mutating func finish() -> String? {
        defer { buffer.removeAll() }
        return buffer.isEmpty ? nil : String(decoding: buffer, as: UTF8.self)
    }
}

/// 服务器推送事件的解析（和 Anthropic 官方 SDK 的 SSEDecoder 一样：遇到空行才算一个事件结束，
/// 多行 data 用换行连起来，冒号开头的是注释）。
struct SSEDecoder {
    struct Event {
        let event: String?
        let data: String
    }

    private var event: String?
    private var data: [String] = []
    private var lastID: String?
    private var retry: Int?

    mutating func decode(_ line: String) -> Event? {
        if line.isEmpty {
            if event == nil && data.isEmpty && lastID == nil && retry == nil { return nil }
            let out = Event(event: event, data: data.joined(separator: "\n"))
            event = nil
            data = []
            retry = nil
            return out
        }
        if line.hasPrefix(":") { return nil }
        let field: Substring, rawValue: Substring
        if let colon = line.firstIndex(of: ":") {
            field = line[..<colon]
            rawValue = line[line.index(after: colon)...]
        } else {
            field = Substring(line)
            rawValue = ""
        }
        let value = rawValue.hasPrefix(" ") ? String(rawValue.dropFirst()) : String(rawValue)
        switch field {
        case "event": event = value
        case "data": data.append(value)
        case "id": if !value.contains("\0") { lastID = value }
        case "retry": retry = Int(value) ?? retry
        default: break
        }
        return nil
    }
}

/// 一段文字是不是合法的 JSON（或合法 JSON 的开头）。工具参数是一片片收到的：Anthropic 的 SDK 每收到一片就试着解析，
/// 一旦发现写坏了（不只是还没写完）就报错，这里照做。
enum JSONPrefix {
    case complete, incomplete, invalid

    static func check(_ text: String) -> JSONPrefix {
        let bytes = Array(text.utf8)
        var i = 0
        func skipSpace() { while i < bytes.count, [0x20, 0x09, 0x0A, 0x0D].contains(bytes[i]) { i += 1 } }
        // 返回 nil 表示到头了还没写完；false 表示写坏了
        func value() -> Bool? {
            skipSpace()
            guard i < bytes.count else { return nil }
            switch bytes[i] {
            case UInt8(ascii: "{"):
                i += 1
                skipSpace()
                guard i < bytes.count else { return nil }
                if bytes[i] == UInt8(ascii: "}") { i += 1; return true }
                while true {
                    skipSpace()
                    guard i < bytes.count else { return nil }
                    guard bytes[i] == UInt8(ascii: "\"") else { return false }
                    guard let key = string() else { return nil }
                    if !key { return false }
                    skipSpace()
                    guard i < bytes.count else { return nil }
                    guard bytes[i] == UInt8(ascii: ":") else { return false }
                    i += 1
                    guard let v = value() else { return nil }
                    if !v { return false }
                    skipSpace()
                    guard i < bytes.count else { return nil }
                    if bytes[i] == UInt8(ascii: ",") { i += 1; continue }
                    if bytes[i] == UInt8(ascii: "}") { i += 1; return true }
                    return false
                }
            case UInt8(ascii: "["):
                i += 1
                skipSpace()
                guard i < bytes.count else { return nil }
                if bytes[i] == UInt8(ascii: "]") { i += 1; return true }
                while true {
                    guard let v = value() else { return nil }
                    if !v { return false }
                    skipSpace()
                    guard i < bytes.count else { return nil }
                    if bytes[i] == UInt8(ascii: ",") { i += 1; continue }
                    if bytes[i] == UInt8(ascii: "]") { i += 1; return true }
                    return false
                }
            case UInt8(ascii: "\""):
                return string()
            case UInt8(ascii: "t"): return literal("true")
            case UInt8(ascii: "f"): return literal("false")
            case UInt8(ascii: "n"): return literal("null")
            case UInt8(ascii: "-"), UInt8(ascii: "0")...UInt8(ascii: "9"):
                let start = i
                while i < bytes.count, "+-.eE0123456789".utf8.contains(bytes[i]) { i += 1 }
                if i == bytes.count { return nil }             // 数字写到头了：后面可能还有
                return Double(String(decoding: bytes[start..<i], as: UTF8.self)) != nil
            default:
                return false
            }
        }
        func string() -> Bool? {
            i += 1
            while i < bytes.count {
                switch bytes[i] {
                case UInt8(ascii: "\""): i += 1; return true
                case UInt8(ascii: "\\"): i += 2
                case 0..<0x20: return false
                default: i += 1
                }
            }
            return nil
        }
        func literal(_ word: String) -> Bool? {
            for c in word.utf8 {
                guard i < bytes.count else { return nil }
                if bytes[i] != c { return false }
                i += 1
            }
            return true
        }
        guard let ok = value() else { return .incomplete }
        if !ok { return .invalid }
        skipSpace()
        return i == bytes.count ? .complete : .invalid
    }
}
