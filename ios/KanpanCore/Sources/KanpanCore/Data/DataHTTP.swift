import Foundation

/// 数据源请求失败或返回了无法解析的内容（接口回 502，message 直接给用户看）。
public struct DataError: Error, CustomStringConvertible {
    public let message: String
    public init(_ message: String) { self.message = message }
    public var description: String { message }
}

/// 数据源的一次返回。
public struct FetchedResponse {
    public let status: Int
    /// 名字都是小写
    public let headers: [String: String]
    public let body: Data
    public let url: URL

    public init(status: Int, headers: [String: String], body: Data, url: URL) {
        self.status = status
        self.headers = Dictionary(headers.map { ($0.key.lowercased(), $0.value) }, uniquingKeysWith: { a, _ in a })
        self.body = body
        self.url = url
    }

    public var contentType: String { headers["content-type"] ?? "" }

    /// 和 requests 一样从 Content-Type 里取编码：有 charset 用它；text/* 没写时是 ISO-8859-1；JSON 是 UTF-8。
    public var declaredEncoding: String? {
        let lower = contentType.lowercased()
        for part in lower.split(separator: ";").dropFirst() {
            let kv = part.split(separator: "=", maxSplits: 1).map { $0.trimmingCharacters(in: .whitespaces) }
            if kv.count == 2, kv[0] == "charset" { return kv[1].trimmingCharacters(in: CharacterSet(charactersIn: "'\"")) }
        }
        if lower.contains("text") { return "iso-8859-1" }
        if lower.contains("application/json") { return "utf-8" }
        return nil
    }

    /// requests 的 resp.text：按给定或声明的编码解码，解不了的字节换成替换字符。
    public func text(encoding: String? = nil) -> String {
        Self.decode(body, encoding ?? declaredEncoding ?? "utf-8")
    }

    /// requests 的 resp.json()：声明了编码就按它解码再解析；没声明按 UTF-8。
    public func json() throws -> JSON {
        try JSON.parse(text())
    }

    static func decode(_ data: Data, _ encoding: String) -> String {
        switch encoding.lowercased() {
        case "gbk", "gb2312", "gb18030", "x-gbk":
            let cf = CFStringConvertEncodingToNSStringEncoding(CFStringEncoding(CFStringEncodings.GB_18030_2000.rawValue))
            if let s = String(data: data, encoding: String.Encoding(rawValue: cf)) { return s }
            return String(decoding: data, as: UTF8.self)
        case "iso-8859-1", "latin-1", "latin1":
            return String(data: data, encoding: .isoLatin1) ?? ""
        default:
            return String(decoding: data, as: UTF8.self)
        }
    }
}

/// 真正发请求的那一层（测试里换成回放录好的返回）。
public protocol DataTransport: AnyObject {
    func fetch(_ request: URLRequest, followRedirects: Bool) async throws -> FetchedResponse
}

/// 连不上（对应 requests 的各种异常；name 用 requests 的异常名，出现在给用户看的提示里）。
public struct TransportError: Error {
    public let name: String
    public init(_ name: String) { self.name = name }
}

/// 用系统的 URLSession 发请求。和 requests 的会话一样保存 Cookie。
public final class URLSessionTransport: DataTransport {
    private let session: URLSession

    public init() {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpCookieAcceptPolicy = .always
        configuration.httpShouldSetCookies = true
        configuration.urlCache = nil
        configuration.httpMaximumConnectionsPerHost = 8
        session = URLSession(configuration: configuration)
    }

    public func fetch(_ request: URLRequest, followRedirects: Bool) async throws -> FetchedResponse {
        do {
            let (data, response) = try await session.data(for: request, delegate: followRedirects ? nil : NoRedirect())
            guard let http = response as? HTTPURLResponse else { throw TransportError("ConnectionError") }
            var headers: [String: String] = [:]
            for (key, value) in http.allHeaderFields {
                if let k = key as? String, let v = value as? String { headers[k] = v }
            }
            return FetchedResponse(status: http.statusCode, headers: headers, body: data, url: http.url ?? request.url!)
        } catch let error as URLError {
            switch error.code {
            case .timedOut: throw TransportError("ReadTimeout")
            case .secureConnectionFailed, .serverCertificateUntrusted, .serverCertificateHasBadDate,
                 .serverCertificateNotYetValid, .serverCertificateHasUnknownRoot:
                throw TransportError("SSLError")
            default: throw TransportError("ConnectionError")
            }
        }
    }

    /// 不跟随跳转：3xx 原样返回，由调用方决定（读新闻正文时每一跳都要重新过白名单）。
    private final class NoRedirect: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }
}

/// 统一的出口：浏览器 UA、超时、一次重试、按主机限速。对应 Python 版 stockagent/data/http.py。
public final class DataHTTP {
    public static let userAgent = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        + "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    /// 同一主机两次请求的最小间隔（秒），避免瞬时并发过高
    public static let minInterval = 0.06

    public let transport: DataTransport
    /// 等待（限速、重试前）；测试里换成不等
    public var sleep: (Double) async -> Void = { seconds in
        try? await Task.sleep(nanoseconds: UInt64(max(0, seconds) * 1_000_000_000))
    }
    private let throttle = HostThrottle()

    public init(transport: DataTransport = URLSessionTransport()) {
        self.transport = transport
    }

    /// allowRedirects 为 false 时 3xx 原样返回，由调用方决定是否跟随。
    public func get(_ url: String, params: [(String, String)] = [], headers: [String: String] = [:],
                    timeout: Double = 8, retries: Int = 1, allowRedirects: Bool = true) async throws -> FetchedResponse {
        let full = params.isEmpty ? url : url + (url.contains("?") ? "&" : "?") + Self.urlencode(params)
        guard let target = URL(string: full) else { throw DataError("无法连接数据源 \(Self.host(url))：InvalidURL") }
        let host = target.host ?? ""
        var request = URLRequest(url: target, timeoutInterval: timeout)
        request.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        request.setValue("zh-CN,zh;q=0.9,en;q=0.8", forHTTPHeaderField: "Accept-Language")
        request.setValue("*/*", forHTTPHeaderField: "Accept")
        for (name, value) in headers { request.setValue(value, forHTTPHeaderField: name) }
        var lastName = "ConnectionError"
        for attempt in 0...retries {
            let wait = await throttle.reserve(host)
            if wait > 0 { await sleep(wait) }
            let response: FetchedResponse
            do {
                response = try await transport.fetch(request, followRedirects: allowRedirects)
            } catch let error as TransportError {
                lastName = error.name
                if attempt < retries {
                    await sleep(0.4 * Double(attempt + 1))
                    continue
                }
                throw DataError("无法连接数据源 \(host)：\(error.name)")
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                lastName = "ConnectionError"
                if attempt < retries {
                    await sleep(0.4 * Double(attempt + 1))
                    continue
                }
                throw DataError("无法连接数据源 \(host)：ConnectionError")
            }
            if [429, 500, 502, 503, 504].contains(response.status) && attempt < retries {
                await sleep(0.6 * Double(attempt + 1))
                continue
            }
            if response.status >= 400 { throw DataError("数据源 \(host) 返回 HTTP \(response.status)") }
            return response
        }
        throw DataError("无法连接数据源 \(host)：\(lastName)")
    }

    public func getJSON(_ url: String, params: [(String, String)] = [], headers: [String: String] = [:],
                        timeout: Double = 8, retries: Int = 1) async throws -> JSON {
        let response = try await get(url, params: params, headers: headers, timeout: timeout, retries: retries)
        do {
            return try response.json()
        } catch {
            throw DataError("数据源 \(Self.host(url)) 返回的不是 JSON")
        }
    }

    static func host(_ url: String) -> String { URL(string: url)?.host ?? "" }

    /// Python 的 urlencode（quote_plus）：字母数字和 _.-~ 原样，空格变 +，其余 %XX。
    public static func urlencode(_ params: [(String, String)]) -> String {
        params.map { quotePlus($0.0) + "=" + quotePlus($0.1) }.joined(separator: "&")
    }

    public static func quotePlus(_ s: String) -> String {
        var out = ""
        for byte in s.utf8 {
            switch byte {
            case UInt8(ascii: "a")...UInt8(ascii: "z"), UInt8(ascii: "A")...UInt8(ascii: "Z"),
                 UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "_"), UInt8(ascii: "."), UInt8(ascii: "-"),
                 UInt8(ascii: "~"):
                out.unicodeScalars.append(Unicode.Scalar(byte))
            case UInt8(ascii: " "):
                out += "+"
            default:
                out += String(format: "%%%02X", byte)
            }
        }
        return out
    }

    /// 请求的索引：地址 + 按名字排好的参数（解码后的值），去掉每次都变的参数。和 ios/fixtures.py 的 request_key 一样。
    public static func requestKey(_ url: URL) -> String {
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return url.absoluteString }
        let volatile: Set<String> = ["req_trace", "last_time", "sign", "_"]
        let query = components.percentEncodedQuery ?? ""
        components.query = nil
        let pairs = HTTPRequest.parseQuery(query).filter { !volatile.contains($0.name) }
            .sorted { $0.name == $1.name ? $0.value < $1.value : $0.name < $1.name }
        let base = "\(components.scheme ?? "")://\(components.host ?? "")\(components.port.map { ":\($0)" } ?? "")"
            + (components.percentEncodedPath.removingPercentEncoding ?? components.percentEncodedPath)
        return base + (pairs.isEmpty ? "" : "?" + pairs.map { "\($0.name)=\($0.value)" }.joined(separator: "&"))
    }
}

/// 按主机限速：同一主机两次请求至少隔 minInterval 秒。返回这次要等多久。
actor HostThrottle {
    private var last: [String: Double] = [:]

    func reserve(_ host: String) -> Double {
        let now = ProcessInfo.processInfo.systemUptime
        let wait = (last[host] ?? 0) + DataHTTP.minInterval - now
        last[host] = wait > 0 ? now + wait : now
        return wait
    }
}
