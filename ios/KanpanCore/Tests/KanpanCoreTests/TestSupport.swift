import Foundation
import XCTest
@testable import KanpanCore

/// 测试用的临时目录，测试结束删掉。
final class TempDir {
    let url: URL

    init(_ name: String = "kanpan-test") {
        url = FileManager.default.temporaryDirectory.appendingPathComponent("\(name)-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    }

    func write(_ relative: String, _ text: String) {
        let file = url.appendingPathComponent(relative)
        try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? Data(text.utf8).write(to: file)
    }

    deinit { try? FileManager.default.removeItem(at: url) }
}

/// 起一个 Swift 版的服务（端口让系统挑），网页目录里放几个假文件。
final class RunningService {
    let web = TempDir("kanpan-web")
    let data = TempDir("kanpan-data")
    let service: KanpanService
    let url: URL
    var port: UInt16 { UInt16(url.port!) }

    init(preferredPort: UInt16 = 0) throws {
        web.write("index.html", "<!doctype html><title>看盘助手</title>")
        web.write("js/main.js", "console.log('hi')")
        web.write("css/app.css", "body{}")
        web.write("third_party/lib.js", "var lib")
        service = try KanpanService(config: KanpanConfig(dataDirectory: data.url, webDirectory: web.url))
        let done = DispatchSemaphore(value: 0)
        var result: Result<URL, Error>?
        service.start(preferredPort: preferredPort) { r in
            result = r
            done.signal()
        }
        guard done.wait(timeout: .now() + 5) == .success, let result else { throw StreamClosed() }
        url = try result.get()
    }

    deinit { service.stop() }
}

struct RawResponse {
    let status: Int
    let headers: [String: String]
    let body: Data
    var text: String { String(decoding: body, as: UTF8.self) }
    var json: JSON? { try? JSON.parse(body) }
}

/// 不经过 URLSession、直接在 TCP 上收发 HTTP：可以随意写 Host 头、一次发多个请求。
enum RawHTTP {
    /// 发出 text，读到对方关闭连接（或超时）为止，返回收到的全部字节。
    static func exchange(port: UInt16, _ text: String, timeout: Int = 5) throws -> Data {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { throw POSIXError(.EIO) }
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        let connected = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard connected == 0 else { throw POSIXError(.ECONNREFUSED) }
        var tv = timeval(tv_sec: timeout, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        let bytes = Array(text.utf8)
        var sent = 0
        while sent < bytes.count {
            let n = bytes[sent...].withUnsafeBufferPointer { send(fd, $0.baseAddress, $0.count, 0) }
            guard n > 0 else { throw POSIXError(.EPIPE) }
            sent += n
        }
        var received = Data()
        var chunk = [UInt8](repeating: 0, count: 65536)
        while true {
            let n = recv(fd, &chunk, chunk.count, 0)
            if n <= 0 { break }
            received.append(contentsOf: chunk[0..<n])
        }
        return received
    }

    /// 把收到的字节按顺序拆成一个个响应（认 content-length 和分块传输）。
    static func parse(_ data: Data) -> [RawResponse] {
        var out: [RawResponse] = []
        var rest = data
        let separator = Data([13, 10, 13, 10])
        while let headEnd = rest.range(of: separator) {
            let head = String(decoding: rest[rest.startIndex..<headEnd.lowerBound], as: UTF8.self)
            var lines = head.components(separatedBy: "\r\n")
            let status = Int(lines.removeFirst().split(separator: " ")[1]) ?? 0
            var headers: [String: String] = [:]
            for line in lines {
                guard let colon = line.firstIndex(of: ":") else { continue }
                headers[line[..<colon].lowercased()] = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            }
            var cursor = headEnd.upperBound
            var body = Data()
            if headers["transfer-encoding"] == "chunked" {
                while let lineEnd = rest[cursor...].range(of: Data([13, 10])) {
                    let size = Int(String(decoding: rest[cursor..<lineEnd.lowerBound], as: UTF8.self), radix: 16) ?? 0
                    cursor = lineEnd.upperBound
                    if size == 0 {
                        cursor = min(cursor + 2, rest.endIndex)
                        break
                    }
                    let end = min(cursor + size, rest.endIndex)
                    body.append(rest[cursor..<end])
                    cursor = min(end + 2, rest.endIndex)
                }
            } else {
                let length = Int(headers["content-length"] ?? "0") ?? 0
                let end = min(cursor + length, rest.endIndex)
                body = rest.subdata(in: cursor..<end)
                cursor = end
            }
            out.append(RawResponse(status: status, headers: headers, body: body))
            rest = rest.subdata(in: cursor..<rest.endIndex)
        }
        return out
    }

    /// 默认的 Host 是 127.0.0.1:端口；headers 里写了 Host 就用写的那个。
    private static func defaultHost(_ port: UInt16, _ headers: [String]) -> [String] {
        headers.contains { $0.lowercased().hasPrefix("host:") } ? [] : ["Host: 127.0.0.1:\(port)"]
    }

    static func get(port: UInt16, _ path: String, headers: [String] = []) throws -> RawResponse {
        let lines = ["GET \(path) HTTP/1.1"] + defaultHost(port, headers) + ["Connection: close"] + headers
        let data = try exchange(port: port, lines.joined(separator: "\r\n") + "\r\n\r\n")
        guard let first = parse(data).first else { throw POSIXError(.EBADMSG) }
        return first
    }

    static func request(port: UInt16, _ method: String, _ path: String, body: String = "",
                        headers: [String] = []) throws -> RawResponse {
        var lines = ["\(method) \(path) HTTP/1.1"] + defaultHost(port, headers) + ["Connection: close"] + headers
        if !body.isEmpty || method != "GET" { lines.append("Content-Length: \(body.utf8.count)") }
        let data = try exchange(port: port, lines.joined(separator: "\r\n") + "\r\n\r\n" + body)
        guard let first = parse(data).first else { throw POSIXError(.EBADMSG) }
        return first
    }
}
