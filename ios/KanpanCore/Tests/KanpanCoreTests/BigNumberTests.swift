import Foundation
import XCTest
@testable import KanpanCore

/// A8：Int 装不下的数（1e300、1e20、20 位数字）。以前 Int(Double) 直接闪退，整个 App 退出；
/// 现在参数照"参数不正确"或范围不对报，数据源、服务商给的怪数当作没有。
final class BigNumberTests: XCTestCase {
    func testStrategyParamTooBigForIntIsARangeError() {
        // 说法和 Python 版 normalize_params 的一样（1e18 这一行 Python 现在就是这么报的）
        let cases: [(JSON, String)] = [(.double(1e18), "1e+18"), (.double(1e300), "1e+300"), (.string("1e300"), "1e+300"),
                                       (.double(12345678901234567890), "1.23457e+19"), (.double(-1e300), "-1e+300")]
        for (raw, shown) in cases {
            XCTAssertThrowsError(try Strategies.normalize("ma_cross", ["fast": raw])) { error in
                XCTAssertEqual((error as? StrategyError)?.message, "参数 fast（快线周期）应在 2 ~ 250 之间，收到 \(shown)")
            }
        }
        XCTAssertEqual(try Strategies.normalize("ma_cross", ["fast": .double(10)])["fast"], .int(10))
    }

    /// A6：策略参数给几百位的整数（JSON 里原样写的，读成无穷大）、1e999、"inf"，回 400 和中文提示，不再 500。
    /// 几百位的整数 Python 版说"应为 int 类型"，这里说"不是有效数字"（Swift 读 JSON 时就成了无穷大），都是 400。
    func testHugeStrategyParamsAreReadable400s() async throws {
        let (service, transport, dir) = try replayService(["now": "2026-12-03T04:00:00Z", "responses": []])
        defer { withExtendedLifetime(dir) {} }
        for params in [#"{"fast": 1"# + String(repeating: "0", count: 400) + "}", #"{"slow": 1e999}"#, #"{"fast": "inf"}"#] {
            let body = #"{"symbol": "600000", "strategy": "ma_cross", "params": "# + params + "}"
            let raw = HTTPRequest(method: "POST", target: "/api/backtest",
                                  headers: HTTPHeaders([("host", "127.0.0.1:37415"), ("x-requested-with", "stockagent"),
                                                        ("content-type", "application/json")]),
                                  body: Data(body.utf8))
            let response = await service.handle(raw)
            XCTAssertEqual(response.status, 400, params)
            let error = response.bodyData.flatMap { try? JSON.parse($0) }?["error"]?.stringValue ?? ""
            XCTAssertTrue(error.hasSuffix("不是有效数字"), error)
        }
        XCTAssertEqual(transport.requested, [])                    // 参数不对，不去取数
    }

    func testIntegerFieldsTooBigForIntAreBadParams() async throws {
        let (service, transport, _) = try replayService(["now": "2026-12-03T04:00:00Z", "responses": []])
        // 页面的随机种子只查 Number.isInteger，1e20 拦不住
        let (status, body) = await callAPI(service, "POST", "/api/backtest/rl", body: ["symbol": "600519", "seed": .double(1e20)])
        XCTAssertEqual(status, 422)
        XCTAssertEqual(body?["error"], "请求参数不正确：seed")
        // 原样写的 20 位整数（JSON 里读成小数）
        let raw = HTTPRequest(method: "POST", target: "/api/backtest/rl",
                              headers: HTTPHeaders([("host", "127.0.0.1:37415"), ("x-requested-with", "stockagent"),
                                                    ("content-type", "application/json")]),
                              body: Data(#"{"symbol": "600519", "episodes": 12345678901234567890, "monkeys": -1e300}"#.utf8))
        let response = await service.handle(raw)
        XCTAssertEqual(response.status, 422)
        XCTAssertEqual(response.bodyData.flatMap { try? JSON.parse($0) }?["error"], "请求参数不正确：episodes、monkeys")
        XCTAssertEqual(transport.requested, [])                    // 参数不对，不去取数
        let (topStatus, topBody) = await callAPI(service, "POST", "/api/backtest/optimize",
                                                 body: ["symbol": "600519", "strategy": "ma_cross", "grid": ["fast": [5, 10]],
                                                        "top_n": .double(1e300)])
        XCTAssertEqual(topStatus, 422)
        XCTAssertEqual(topBody?["error"], "请求参数不正确：top_n")
    }

    func testProviderTokenCountsThatMakeNoSenseCountAsZero() {
        XCTAssertEqual(WireRules.intValue(.double(1e300)), 0)
        XCTAssertEqual(WireRules.intValue(.double(-1e20)), 0)
        XCTAssertEqual(WireRules.intValue(.double(.infinity)), 0)
        XCTAssertEqual(WireRules.intValue(.int(Int.max)), 0)          // 再累加就溢出
        XCTAssertEqual(WireRules.intValue(.int(Int.min)), 0)
        XCTAssertEqual(WireRules.intValue(.double(12.9)), 12)         // 和 Python 的 int() 一样向零取整
        XCTAssertEqual(WireRules.intValue(.double(-3.5)), -3)
        XCTAssertEqual(WireRules.intValue(.string(" 42 ")), 42)
        XCTAssertEqual(WireRules.intValue(.int(1_234_567)), 1_234_567)
        XCTAssertEqual(WireRules.intValue(nil), 0)
    }

    /// 快讯接口：任何网址都回同一份财联社的数据
    final class FixedFeed: DataTransport {
        let body: String
        init(_ body: String) { self.body = body }
        func fetch(_ request: URLRequest, followRedirects: Bool) async throws -> FetchedResponse {
            FetchedResponse(status: 200, headers: ["content-type": "application/json"], body: Data(body.utf8), url: request.url!)
        }
    }

    func testFlashTimesThatAreNotDatesAreLeftEmpty() async throws {
        let rows = [("甲", "1764763200"), ("乙", "1e20"), ("丙", "9000000000000000000"), ("丁", "253402271999"),
                    ("戊", "253402272000"), ("己", #""12345678901234567890""#), ("庚", "-1e300")]
        let body = #"{"data": {"roll_data": ["# + rows.map { #"{"content": "\#($0.0)", "ctime": \#($0.1)}"# }
            .joined(separator: ", ") + "]}}"
        let http = DataHTTP(transport: FixedFeed(body))
        http.sleep = { _ in }
        let items = try await NewsSource(http: http).flashCLS(10)
        XCTAssertEqual(items.map { $0["summary"]?.stringValue ?? "" }, rows.map { $0.0 })
        // Python 的 datetime.fromtimestamp 认得的才有时间（公元 1 年到 9999 年）
        XCTAssertEqual(items.map { $0["time"] }, ["2025-12-03 20:00:00", .null, .null, "9999-12-31 23:59:59", .null, .null, .null])
    }
}
