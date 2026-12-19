import Foundation
import XCTest
@testable import KanpanCore

/// 本地服务：网页文件、接口、访问控制、保持连接、实时推送、端口被占用时换端口。
final class ServerTests: XCTestCase {
    func testDataFolderKeepsTheNameFromBeforeTheRename() {
        // 2026-12-19 改名为「QPan金融终端」：App 外壳（LocalServer.dataDirectory）放数据的目录还是「看盘助手」，
        // 覆盖安装后自选股、对话、回测记录、AI 设置才都在。给人看的名字（appName）和它分开。
        XCTAssertEqual(KanpanInfo.dataFolderName, "看盘助手")
        XCTAssertEqual(KanpanInfo.appName, "QPan金融终端")
    }

    func testStatusMatchesPythonShape() throws {
        let running = try RunningService()
        let response = try RawHTTP.get(port: running.port, "/api/status")
        XCTAssertEqual(response.status, 200)
        XCTAssertEqual(response.headers["content-type"], "application/json")
        XCTAssertEqual(response.headers["cache-control"], "no-store")
        XCTAssertNotNil(response.headers["content-security-policy"])
        XCTAssertEqual(response.headers["x-content-type-options"], "nosniff")
        let json = try XCTUnwrap(response.json)
        // 和 Python 版 /api/status 的字段、类型一一对应
        XCTAssertEqual(json["version"]?.stringValue, KanpanInfo.version)      // 版本号和电脑版一致由 tests/test_desktop.py 查
        XCTAssertFalse(KanpanInfo.version.isEmpty)
        XCTAssertEqual(json["auth_required"], false)
        XCTAssertEqual(json["authenticated"], true)
        XCTAssertEqual(json["agent"], ["ready": false, "mode": "off", "missing": ["api"], "ignored_env": []])
        XCTAssertEqual(json["session_budget_usd"], .double(2.0))
        XCTAssertEqual(json["features"], ["screen", "signals"])           // 页面据此显示选股、策略信号
    }

    func testStaticFiles() throws {
        let running = try RunningService()
        let index = try RawHTTP.get(port: running.port, "/")
        XCTAssertEqual(index.status, 200)
        XCTAssertEqual(index.headers["content-type"], "text/html; charset=utf-8")
        XCTAssertEqual(index.headers["cache-control"], "no-cache")
        XCTAssertTrue(index.text.contains("QPan金融终端"))

        let script = try RawHTTP.get(port: running.port, "/js/main.js")
        XCTAssertEqual(script.headers["content-type"], "text/javascript; charset=utf-8")   // 模块脚本要求 JS 类型
        XCTAssertEqual(script.text, "console.log('hi')")
        XCTAssertEqual(try RawHTTP.get(port: running.port, "/css/app.css").headers["content-type"],
                       "text/css; charset=utf-8")
        XCTAssertNil(try RawHTTP.get(port: running.port, "/third_party/lib.js").headers["cache-control"])

        // 没改过的文件回 304
        let etag = try XCTUnwrap(script.headers["etag"])
        let again = try RawHTTP.get(port: running.port, "/js/main.js", headers: ["If-None-Match: \(etag)"])
        XCTAssertEqual(again.status, 304)
        XCTAssertTrue(again.body.isEmpty)

        XCTAssertEqual(try RawHTTP.get(port: running.port, "/nope.js").status, 404)
        XCTAssertEqual(try RawHTTP.request(port: running.port, "POST", "/index.html").status, 405)
    }

    func testCannotEscapeWebDirectory() throws {
        let running = try RunningService()
        running.data.write("secret.txt", "secret")
        let name = running.data.url.lastPathComponent
        for path in ["/../\(name)/secret.txt", "/%2e%2e/\(name)/secret.txt", "/js/../../\(name)/secret.txt",
                     "/..%2f\(name)%2fsecret.txt"] {
            let response = try RawHTTP.get(port: running.port, path)
            XCTAssertEqual(response.status, 404, path)
            XCTAssertFalse(response.text.contains("secret"), path)
        }
    }

    func testWritesNeedCustomHeader() throws {
        let running = try RunningService()
        let denied = try RawHTTP.request(port: running.port, "POST", "/api/watchlist", body: #"{"symbol":"AAPL"}"#,
                                         headers: ["Content-Type: application/json"])
        XCTAssertEqual(denied.status, 403)
        XCTAssertEqual(denied.json?["error"], "请求缺少必要的请求头")
        let allowed = try RawHTTP.request(port: running.port, "POST", "/api/watchlist", body: #"{"symbol":"AAPL"}"#,
                                          headers: ["Content-Type: application/json", "X-Requested-With: stockagent"])
        XCTAssertNotEqual(allowed.status, 403)
    }

    func testRejectsForeignHostName() throws {
        // DNS 重绑定：外部域名解析到 127.0.0.1，Host 是那个域名
        let running = try RunningService()
        let status = try RawHTTP.get(port: running.port, "/api/status", headers: ["Host: evil.example:\(running.port)"])
        XCTAssertEqual(status.json?["authenticated"], false)
        XCTAssertNil(status.json?["agent"])
        let blocked = try RawHTTP.get(port: running.port, "/api/watchlist", headers: ["Host: evil.example"])
        XCTAssertEqual(blocked.status, 403)
        for host in ["localhost", "127.0.0.1", "[::1]:1234", "app.localhost"] {
            XCTAssertEqual(try RawHTTP.get(port: running.port, "/api/status", headers: ["Host: \(host)"]).json?["authenticated"],
                           true, host)
        }
    }

    func testOutsideNamesThatLookLocalAreRefused() {
        // A3：DNS 重绑定用的是攻击者自己的域名，名字开头写成 127. 也一样是外部域名（nip.io 这类服务谁都能用）。
        // 两组地址和 Python 版 tests/test_auth.py 的一样
        func request(_ host: String) -> HTTPRequest {
            HTTPRequest(method: "GET", target: "/api/conversations", headers: HTTPHeaders([("host", host)]))
        }
        for host in ["evil.example:8000", "127.0.0.1.evil.example:8000", "127.0.0.1.nip.io:8000", "127.evil.example:8000"] {
            XCTAssertFalse(Guard.isAuthenticated(request(host)), host)
            XCTAssertEqual(Guard.check(request(host))?.status, 403, host)
            XCTAssertEqual(Guard.check(request(host))?.message.contains("本机地址"), true, host)
        }
        for host in ["localhost:8000", "127.0.0.1:8000", "127.0.0.2:8000", "[::1]:8000", "kanpan.localhost:8000"] {
            XCTAssertTrue(Guard.isAuthenticated(request(host)), host)
            XCTAssertNil(Guard.check(request(host)), host)
        }
    }

    func testPendingAndUnknownEndpoints() throws {
        let running = try RunningService()
        // 第二阶段把选股记录也搬完了，没有「还没做」的接口
        XCTAssertTrue(KanpanAPI.pending.isEmpty)
        let runs = try RawHTTP.get(port: running.port, "/api/screen/runs")
        XCTAssertEqual(runs.status, 200)
        XCTAssertEqual(runs.json?["items"], .array([]))
        for (method, path) in [("GET", "/api/screen/runs/abc"), ("GET", "/api/screen/runs/abc/track"),
                               ("DELETE", "/api/screen/runs/abc")] {
            let missing = try RawHTTP.request(port: running.port, method, path, headers: ["X-Requested-With: stockagent"])
            XCTAssertEqual(missing.status, 404, path)
            XCTAssertEqual(missing.json?["error"], "没有这条选股记录（可能已经删了）", path)
        }
        let models = try RawHTTP.request(port: running.port, "POST", "/api/ai/models", body: "{}",
                                         headers: ["X-Requested-With: stockagent"])
        XCTAssertEqual(models.status, 422)
        XCTAssertEqual(models.json?["error"], "请求参数不正确：provider")
        let withParam = try RawHTTP.request(port: running.port, "DELETE", "/api/conversations/abc",
                                            headers: ["X-Requested-With: stockagent"])
        XCTAssertEqual(withParam.status, 404)
        XCTAssertEqual(withParam.json?["error"], "对话不存在")
        // 数据源连不上时：502 和一句说明（这里的数据源是空的回放，什么都取不到）
        let offline = try RawHTTP.get(port: running.port, "/api/quotes?symbols=600519")
        XCTAssertEqual(offline.status, 502)
        XCTAssertEqual(offline.json?["error"], "无法连接数据源 qt.gtimg.cn：ConnectionError")
        let unknown = try RawHTTP.get(port: running.port, "/api/no/such/thing")
        XCTAssertEqual(unknown.status, 404)
        XCTAssertEqual(unknown.json?["error"], "接口不存在")
        let login = try RawHTTP.request(port: running.port, "POST", "/api/login", body: #"{"password":""}"#,
                                        headers: ["X-Requested-With: stockagent"])
        XCTAssertEqual(login.json, ["ok": true])
    }

    func testKeepAliveAndPipelining() throws {
        let running = try RunningService()
        let port = running.port
        let text = "GET /api/status HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
            + "GET /js/main.js HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
            + "POST /api/logout HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Requested-With: stockagent\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        let responses = RawHTTP.parse(try RawHTTP.exchange(port: port, text))
        XCTAssertEqual(responses.map(\.status), [200, 200, 200])
        XCTAssertEqual(responses[0].headers["connection"], "keep-alive")
        XCTAssertEqual(responses[1].text, "console.log('hi')")
        XCTAssertEqual(responses[2].json, ["ok": true])
        XCTAssertEqual(responses[2].headers["connection"], "close")
    }

    func testBadRequests() throws {
        let running = try RunningService()
        let garbage = RawHTTP.parse(try RawHTTP.exchange(port: running.port, "HELLO\r\n\r\n"))
        XCTAssertEqual(garbage.first?.status, 400)
        let twoHosts = try RawHTTP.get(port: running.port, "/api/status",
                                       headers: ["Host: 127.0.0.1", "Host: evil.example"])
        XCTAssertEqual(twoHosts.status, 400)
        let huge = RawHTTP.parse(try RawHTTP.exchange(
            port: running.port, "POST /api/login HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 99999999\r\n\r\n"))
        XCTAssertEqual(huge.first?.status, 413)
        let badJSON = try RawHTTP.request(port: running.port, "POST", "/api/login", body: "{oops",
                                          headers: ["X-Requested-With: stockagent"])
        XCTAssertEqual(badJSON.status, 422)
    }

    func testFallsBackWhenPortIsTaken() throws {
        let first = try RunningService()
        // 同一个端口再起一个：换到别的端口，不和前一个共用
        let second = try RunningService(preferredPort: first.port)
        XCTAssertNotEqual(second.port, first.port)
        XCTAssertEqual(try RawHTTP.get(port: second.port, "/api/status").status, 200)

        // 不许换端口时直接报错
        let web = TempDir(), data = TempDir()
        var config = KanpanConfig(dataDirectory: data.url, webDirectory: web.url)
        config.transport = ReplayTransport(.object([:]))
        config.warmUp = false
        let service = try KanpanService(config: config)
        let done = expectation(description: "start")
        service.start(preferredPort: first.port, allowFallback: false) { result in
            if case .success = result { XCTFail("端口被占用时不该启动成功") }
            done.fulfill()
        }
        wait(for: [done], timeout: 5)
    }

    func testRestartAfterStop() throws {
        let running = try RunningService()
        let port = running.port
        running.service.stop()
        XCTAssertNil(running.service.url)
        let done = expectation(description: "restart")
        running.service.ensureRunning { result in
            XCTAssertNotNil(try? result.get())
            done.fulfill()
        }
        wait(for: [done], timeout: 5)
        let url = try XCTUnwrap(running.service.url)
        XCTAssertEqual(try RawHTTP.get(port: UInt16(url.port!), "/api/status").status, 200)
        _ = port
    }
}

/// 实时推送（SSE）：事件按顺序到、空闲时有保活、对方断开后推送任务会停下。
final class SSETests: XCTestCase {
    private func startServer(_ handler: @escaping HTTPServer.Handler) throws -> (HTTPServer, UInt16) {
        let server = HTTPServer(handler: handler)
        let done = DispatchSemaphore(value: 0)
        var port: UInt16 = 0
        server.start(port: 0) { result in
            port = (try? result.get()) ?? 0
            done.signal()
        }
        _ = done.wait(timeout: .now() + 5)
        guard port != 0 else { throw StreamClosed() }
        return (server, port)
    }

    func testEventsAndKeepAlivePings() throws {
        let (server, port) = try startServer { _ in
            SSE.response(ping: 0.3) { send in
                try await send(["type": "delta", "text": "你好", "seq": 1])
                try await Task.sleep(nanoseconds: 800_000_000)          // 空闲一阵：中间应该有保活
                try await send(["type": "done", "state": "idle", "seq": 2])
            }
        }
        defer { server.stop() }
        let raw = try RawHTTP.exchange(port: port, "GET /events HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        let response = try XCTUnwrap(RawHTTP.parse(raw).first)
        XCTAssertEqual(response.status, 200)
        XCTAssertEqual(response.headers["content-type"], "text/event-stream; charset=utf-8")
        XCTAssertEqual(response.headers["transfer-encoding"], "chunked")
        let text = response.text
        XCTAssertTrue(text.hasPrefix("id: 1\ndata: {\"type\":\"delta\",\"text\":\"你好\",\"seq\":1}\n\n"), text)
        XCTAssertTrue(text.contains(": ping\n\n"), text)
        XCTAssertTrue(text.hasSuffix("id: 2\ndata: {\"type\":\"done\",\"state\":\"idle\",\"seq\":2}\n\n"), text)
    }

    func testStreamStopsWhenClientLeaves() throws {
        let stopped = expectation(description: "推送任务停下")
        let (server, port) = try startServer { _ in
            SSE.response(ping: 0.2) { send in
                defer { stopped.fulfill() }
                var seq = 0
                while true {                                            // 不会自己结束，只能靠对方断开
                    seq += 1
                    try await send(["type": "delta", "seq": .int(seq)])
                    try await Task.sleep(nanoseconds: 100_000_000)
                }
            }
        }
        defer { server.stop() }
        // 读一会儿就断开
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        _ = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        let request = Array("GET /events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".utf8)
        _ = request.withUnsafeBufferPointer { send(fd, $0.baseAddress, $0.count, 0) }
        var buffer = [UInt8](repeating: 0, count: 4096)
        XCTAssertGreaterThan(recv(fd, &buffer, buffer.count, 0), 0)
        close(fd)
        wait(for: [stopped], timeout: 5)
    }
}
