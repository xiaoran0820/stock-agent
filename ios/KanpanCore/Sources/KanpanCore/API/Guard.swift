import Foundation

/// 访问控制和统一加的响应头，对应 Python 版的 server/auth.py（不设口令的情形）和 app.py 里的 guard 中间件。
///
/// - 会改数据或花钱的请求（非 GET）必须带 X-Requested-With: stockagent，跨站网页伪造不了（防 CSRF）。
/// - 只接受本机发来、并且用本机地址（127.0.0.1、localhost）打开的请求：别的网页把自己的域名解析到
///   127.0.0.1（DNS 重绑定）借浏览器来访问时，Host 是那个外部域名，据此拒掉。
/// iPhone 上不设访问口令，所以没有登录这一步（auth_required 恒为 false）。
enum Guard {
    static let csp = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        + "connect-src 'self'; font-src 'self' data:; object-src 'none'; base-uri 'self'; "
        + "form-action 'self'; frame-ancestors 'none'"
    static let openPaths: Set<String> = ["/api/status", "/api/login", "/api/logout"]
    static let loopbackHosts: Set<String> = ["127.0.0.1", "localhost", "::1"]

    /// 返回 nil 表示放行。
    static func check(_ request: HTTPRequest) -> APIError? {
        guard request.path.hasPrefix("/api/") else { return nil }
        if !["GET", "HEAD", "OPTIONS"].contains(request.method),
           request.headers["x-requested-with"]?.lowercased() != "stockagent" {
            return APIError(403, "请求缺少必要的请求头")
        }
        if openPaths.contains(request.path) { return nil }
        if !isLoopback(request) { return APIError(403, "只允许本机访问。") }
        if !isLocalAddress(request) {
            return APIError(403, "未设置访问口令时，只能用 localhost 或 127.0.0.1 这样的本机地址打开。")
        }
        return nil
    }

    static func isAuthenticated(_ request: HTTPRequest) -> Bool {
        isLoopback(request) && isLocalAddress(request)
    }

    static func isLoopback(_ request: HTTPRequest) -> Bool {
        let host = request.remoteHost ?? ""
        return loopbackHosts.contains(host) || host.hasPrefix("127.")
    }

    /// 请求里的 Host 是不是本机地址（没有 Host 的不是浏览器发的，放行）。
    static func isLocalAddress(_ request: HTTPRequest) -> Bool {
        let host = (request.headers["host"] ?? "").trimmingCharacters(in: .whitespaces).lowercased()
        if host.isEmpty { return true }
        let name: String
        if host.hasPrefix("["), let end = host.firstIndex(of: "]") {
            name = String(host[host.index(after: host.startIndex)..<end])
        } else if let colon = host.lastIndex(of: ":") {
            name = String(host[..<colon])
        } else {
            name = host
        }
        if loopbackHosts.contains(name) || name.hasSuffix(".localhost") { return true }   // *.localhost 浏览器直接解析到本机
        // 127.x 只认 IP 写法：127.0.0.1.evil.example 这样的名字是别人的域名，DNS 重绑定正好可以用它
        return IPAddress(name)?.isLoopback ?? false
    }

    /// 所有响应都加的安全头；接口不缓存，网页文件每次校验（改了立即生效），第三方库可以缓存。
    static func decorate(_ response: inout HTTPResponse, path: String) {
        response.headers.setDefault("content-security-policy", csp)
        response.headers.setDefault("x-content-type-options", "nosniff")
        response.headers.setDefault("referrer-policy", "no-referrer")
        response.headers.setDefault("x-frame-options", "DENY")
        if path.hasPrefix("/api/") {
            response.headers.setDefault("cache-control", "no-store")
        } else if !path.hasPrefix("/third_party/") {
            response.headers["cache-control"] = "no-cache"
        }
    }
}
