import XCTest
@testable import KanpanCore

/// 阶段 4：助手的 14 个工具，和 Python 版（expected/tools.json）逐项一致：给模型看的 data、给网页的卡片、是不是出错。
/// 要联网的工具回放 recorded/stage4.json（ios/fixtures.py record-tools 录的）；回测、对比、寻优用阶段 2 的合成行情，
/// 强化学习用阶段 3 的。每次调用前清掉缓存（Python 那边也是），两边发出的请求才一样。
final class ToolParityTests: XCTestCase {
    func normalized(_ value: JSON?) -> JSON {
        switch value {
        case let .object(o)?:
            var out = JSONObject()
            for (k, v) in o.pairs {
                if (k == "result_id" || k == "artifact_id"), case .string = v { out[k] = "<id>" } else { out[k] = normalized(v) }
            }
            return .object(out)
        case let .array(a)?:
            return .array(a.map { normalized($0) })
        case let v?:
            return v
        case nil:
            return .null
        }
    }

    func check(_ cases: JSON, _ ctx: ToolContext, reset: (() -> Void)? = nil) async {
        for c in cases.arrayValue! {
            reset?()
            let name = c["name"]!.stringValue!
            let label = "\(name) \(c["args"] ?? .null)"
            let result = await Tools.execute(name, c["args"].flatMap { $0.isNull ? nil : $0 }, ctx)
            XCTAssertEqual(result.isError, c["is_error"]?.boolValue, "\(label) \(result.data)")
            XCTAssertJSONClose(normalized(.object(result.data)), c["data"], label)
            XCTAssertJSONClose(normalized(result.card), c["card"], label)
            XCTAssertEqual(Py.len(result.text()), c["text_length"]?.intValue, label)
        }
    }

    func testToolsMatchPython() async throws {
        let expected = Fixture.load("expected/tools")
        let recording = Fixture.load("recorded/stage4")
        let now = ISO8601DateFormatter().date(from: recording["now"]!.stringValue!)!
        let transport = ReplayTransport(recording)
        let data = DataService(transport: transport, clock: { now })
        data.disableWaiting()
        await check(expected["online"]!, ToolContext(store: try Store(path: ":memory:"), data: data, backtest: data),
                    reset: { data.reset() })
        XCTAssertEqual(transport.missing, [])

        let offline = OfflineData(Fixture.load("expected/backtest"), now: now)
        await check(expected["offline"]!, ToolContext(store: try Store(path: ":memory:"), data: data, backtest: offline))

        let rl = Fixture.load("expected/rl")
        let regime = OfflineData(frame: rl["frames"]!["regime"]!, events: rl["events"]!, now: now)
        await check(expected["rl"]!, ToolContext(store: try Store(path: ":memory:"), data: data, backtest: regime))
    }
}
