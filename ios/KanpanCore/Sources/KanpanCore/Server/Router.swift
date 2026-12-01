import Foundation

/// 按「方法 + 路径」找处理函数。路径里 {name} 匹配一段，{name:path} 匹配剩下的所有段（和 FastAPI 一样）。
public final class Router {
    public typealias Handler = (HTTPRequest, [String: String]) async throws -> HTTPResponse

    private enum Segment {
        case literal(String)
        case param(String)
        case rest(String)
    }

    private struct Route {
        let methods: Set<String>
        let segments: [Segment]
        let handler: Handler
    }

    private var routes: [Route] = []

    public init() {}

    public func add(_ methods: [String], _ pattern: String, _ handler: @escaping Handler) {
        let segments: [Segment] = Router.split(pattern).map { part in
            guard part.hasPrefix("{"), part.hasSuffix("}") else { return .literal(part) }
            let inner = part.dropFirst().dropLast()
            if inner.hasSuffix(":path") { return .rest(String(inner.dropLast(5))) }
            return .param(String(inner))
        }
        routes.append(Route(methods: Set(methods.map { $0.uppercased() }), segments: segments, handler: handler))
    }

    public func get(_ pattern: String, _ handler: @escaping Handler) { add(["GET"], pattern, handler) }
    public func post(_ pattern: String, _ handler: @escaping Handler) { add(["POST"], pattern, handler) }
    public func put(_ pattern: String, _ handler: @escaping Handler) { add(["PUT"], pattern, handler) }
    public func delete(_ pattern: String, _ handler: @escaping Handler) { add(["DELETE"], pattern, handler) }

    /// 先注册的先匹配。
    public func match(_ request: HTTPRequest) -> (Handler, [String: String])? {
        let parts = Router.split(request.path)
        for route in routes where route.methods.contains(request.method) {
            if let params = Router.match(route.segments, parts) { return (route.handler, params) }
        }
        return nil
    }

    private static func split(_ path: String) -> [String] {
        path.split(separator: "/", omittingEmptySubsequences: false).dropFirst().map(String.init)
    }

    private static func match(_ segments: [Segment], _ parts: [String]) -> [String: String]? {
        var params: [String: String] = [:]
        for (i, segment) in segments.enumerated() {
            switch segment {
            case let .rest(name):
                guard i <= parts.count else { return nil }
                params[name] = parts[i...].joined(separator: "/")
                return params
            case let .literal(text):
                guard i < parts.count, parts[i] == text else { return nil }
            case let .param(name):
                guard i < parts.count, !parts[i].isEmpty else { return nil }
                params[name] = parts[i]
            }
        }
        return parts.count == segments.count ? params : nil
    }
}
