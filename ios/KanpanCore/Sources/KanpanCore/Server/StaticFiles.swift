import Foundation

/// 提供网页文件（index.html、js、css、图标），和 Python 版的 StaticFiles(html=True) 一样：
/// 路径是目录时给里面的 index.html；带 ETag，页面再次请求没改过的文件时回 304。
public struct StaticFiles {
    public let root: URL

    public init(root: URL) {
        self.root = root.standardizedFileURL
    }

    public func serve(_ request: HTTPRequest) -> HTTPResponse {
        guard request.method == "GET" || request.method == "HEAD" else {
            return .text("Method Not Allowed", status: 405)
        }
        let parts = request.path.split(separator: "/").map(String.init)
        // 不许跳出网页目录
        guard !parts.contains(where: { $0 == ".." || $0.contains("\0") || $0.contains("\\") }) else {
            return .text("Not Found", status: 404)
        }
        var url = parts.reduce(root) { $0.appendingPathComponent($1) }
        var isDirectory: ObjCBool = false
        if FileManager.default.fileExists(atPath: url.path, isDirectory: &isDirectory), isDirectory.boolValue {
            url.appendPathComponent("index.html")
        }
        guard url.standardizedFileURL.path.hasPrefix(root.path),
              let attributes = try? FileManager.default.attributesOfItem(atPath: url.path),
              (attributes[.type] as? FileAttributeType) == .typeRegular else {
            return .text("Not Found", status: 404)
        }
        let size = (attributes[.size] as? NSNumber)?.intValue ?? 0
        let modified = (attributes[.modificationDate] as? Date) ?? Date(timeIntervalSince1970: 0)
        let etag = "\"\(String(Int(modified.timeIntervalSince1970 * 1000), radix: 16))-\(String(size, radix: 16))\""
        var headers = HTTPHeaders()
        headers.add("etag", etag)
        headers.add("last-modified", StaticFiles.httpDate(modified))
        if let match = request.headers["if-none-match"],
           match.split(separator: ",").contains(where: { $0.trimmingCharacters(in: .whitespaces) == etag }) {
            return HTTPResponse(status: 304, headers: headers)
        }
        guard let data = try? Data(contentsOf: url) else { return .text("Not Found", status: 404) }
        headers.add("content-type", StaticFiles.contentType(for: url))
        return HTTPResponse(status: 200, headers: headers, body: .data(data))
    }

    static func contentType(for url: URL) -> String {
        switch url.pathExtension.lowercased() {
        case "html", "htm": return "text/html; charset=utf-8"
        case "js", "mjs": return "text/javascript; charset=utf-8"
        case "css": return "text/css; charset=utf-8"
        case "json", "map": return "application/json"
        case "webmanifest": return "application/manifest+json"
        case "png": return "image/png"
        case "jpg", "jpeg": return "image/jpeg"
        case "gif": return "image/gif"
        case "svg": return "image/svg+xml"
        case "ico": return "image/vnd.microsoft.icon"
        case "woff2": return "font/woff2"
        case "woff": return "font/woff"
        case "txt", "md", "license": return "text/plain; charset=utf-8"
        default: return "application/octet-stream"
        }
    }

    private static let dateFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "GMT")
        f.dateFormat = "EEE, dd MMM yyyy HH:mm:ss 'GMT'"
        return f
    }()

    static func httpDate(_ date: Date) -> String { dateFormatter.string(from: date) }
}
