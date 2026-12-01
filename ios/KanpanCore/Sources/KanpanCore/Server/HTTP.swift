import Foundation

/// 请求头 / 响应头：名字不分大小写，保留原来的顺序。
public struct HTTPHeaders: Sequence {
    public private(set) var items: [(name: String, value: String)] = []

    public init() {}

    public init(_ items: [(String, String)]) {
        for (name, value) in items { add(name, value) }
    }

    public subscript(name: String) -> String? {
        get { items.first { $0.name.caseInsensitiveCompare(name) == .orderedSame }?.value }
        set {
            items.removeAll { $0.name.caseInsensitiveCompare(name) == .orderedSame }
            if let newValue { add(name, newValue) }
        }
    }

    public mutating func add(_ name: String, _ value: String) {
        // 响应头里不能有换行，否则可以伪造出别的头
        let clean = value.replacingOccurrences(of: "\r", with: "").replacingOccurrences(of: "\n", with: "")
        items.append((name, clean))
    }

    /// 没有这个头时才加（和 Starlette 的 headers.setdefault 一样）。
    public mutating func setDefault(_ name: String, _ value: String) {
        if self[name] == nil { add(name, value) }
    }

    public func makeIterator() -> IndexingIterator<[(name: String, value: String)]> { items.makeIterator() }
}

public struct HTTPRequest {
    public let method: String
    /// 请求行里的原始地址（路径加查询串）
    public let target: String
    /// 解码后的路径（%xx 已还原），和 Starlette 的 request.url.path 一样
    public let path: String
    public let query: [(name: String, value: String)]
    public let headers: HTTPHeaders
    public let body: Data
    /// 对方的地址（本机连接是 127.0.0.1）
    public let remoteHost: String?

    public init(method: String, target: String, headers: HTTPHeaders = HTTPHeaders(), body: Data = Data(),
                remoteHost: String? = "127.0.0.1") {
        self.method = method.uppercased()
        self.target = target
        self.headers = headers
        self.body = body
        self.remoteHost = remoteHost
        let parts = target.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        let rawPath = parts.first.map(String.init) ?? "/"
        path = rawPath.removingPercentEncoding ?? rawPath
        query = parts.count > 1 ? HTTPRequest.parseQuery(String(parts[1])) : []
    }

    /// 查询参数；同名的有多个时取最后一个（和 Starlette 一样）。
    public func query(_ name: String) -> String? {
        query.last { $0.name == name }?.value
    }

    /// 解析 a=1&b=x+y 这样的查询串：加号是空格，%xx 解码（和 Python 的 parse_qsl 一样，保留空值）。
    static func parseQuery(_ text: String) -> [(name: String, value: String)] {
        text.split(separator: "&").compactMap { pair in
            guard !pair.isEmpty else { return nil }
            let kv = pair.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
            func decode(_ s: Substring) -> String {
                let plus = s.replacingOccurrences(of: "+", with: " ")
                return plus.removingPercentEncoding ?? plus
            }
            return (decode(kv[0]), kv.count > 1 ? decode(kv[1]) : "")
        }
    }

    /// 请求体按 JSON 读（对象）。读不出来时抛出 422，说法和 FastAPI 一样：没有请求体或不是对象报 body，
    /// JSON 格式不对报出错的位置。
    public func jsonBody() throws -> JSONObject {
        guard !body.isEmpty else { throw APIError(422, "请求参数不正确：body") }
        let value: JSON
        do {
            value = try JSON.parse(body)
        } catch let error as JSONParseError {
            throw APIError(422, "请求参数不正确：\(error.offset)")
        }
        guard case let .object(object) = value else { throw APIError(422, "请求参数不正确：body") }
        return object
    }
}

/// 推送式响应（SSE）往外写数据用。连接断了以后 write 会抛错。
public protocol StreamWriter: AnyObject {
    func write(_ data: Data) async throws
}

public extension StreamWriter {
    func write(_ text: String) async throws { try await write(Data(text.utf8)) }
}

public struct HTTPResponse {
    public enum Body {
        case data(Data)
        /// 边算边发（分块传输）。函数返回即结束；对方断开时所在的任务会被取消。
        case stream((StreamWriter) async -> Void)
    }

    public var status: Int
    public var headers: HTTPHeaders
    public var body: Body

    public init(status: Int = 200, headers: HTTPHeaders = HTTPHeaders(), body: Body = .data(Data())) {
        self.status = status
        self.headers = headers
        self.body = body
    }

    public static func json(_ value: JSON, status: Int = 200) -> HTTPResponse {
        HTTPResponse(status: status, headers: HTTPHeaders([("content-type", "application/json")]),
                     body: .data(value.data()))
    }

    /// 出错时的统一格式：{"error": "给用户看的说明"}，页面直接显示 error。
    public static func error(_ message: String, status: Int) -> HTTPResponse {
        json(["error": .string(message)], status: status)
    }

    public static func text(_ text: String, status: Int = 200,
                            contentType: String = "text/plain; charset=utf-8") -> HTTPResponse {
        HTTPResponse(status: status, headers: HTTPHeaders([("content-type", contentType)]),
                     body: .data(Data(text.utf8)))
    }

    public static func stream(headers: HTTPHeaders, _ producer: @escaping (StreamWriter) async -> Void) -> HTTPResponse {
        HTTPResponse(status: 200, headers: headers, body: .stream(producer))
    }

    public var bodyData: Data? {
        if case let .data(data) = body { return data }
        return nil
    }

    static func reason(_ status: Int) -> String {
        switch status {
        case 200: return "OK"
        case 204: return "No Content"
        case 304: return "Not Modified"
        case 400: return "Bad Request"
        case 401: return "Unauthorized"
        case 403: return "Forbidden"
        case 404: return "Not Found"
        case 405: return "Method Not Allowed"
        case 409: return "Conflict"
        case 413: return "Content Too Large"
        case 422: return "Unprocessable Content"
        case 429: return "Too Many Requests"
        case 431: return "Request Header Fields Too Large"
        case 500: return "Internal Server Error"
        case 501: return "Not Implemented"
        case 502: return "Bad Gateway"
        case 503: return "Service Unavailable"
        default: return "Status \(status)"
        }
    }
}

/// 接口里出的、要告诉用户的错：变成 {"error": message} 和对应的状态码。
public struct APIError: Error, CustomStringConvertible {
    public let status: Int
    public let message: String

    public init(_ status: Int, _ message: String) {
        self.status = status
        self.message = message
    }

    public var description: String { "\(status) \(message)" }
}
