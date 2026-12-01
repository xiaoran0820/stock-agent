import XCTest
@testable import KanpanCore

/// 强化学习的性质（对应 tests/test_rl.py 里不靠对照素材的几条）：训练没有偷看测试期、同样的设置结果一样、
/// 训练轮数有上限、随机猴子开局就按持仓比例在场内、策略表的形状、给模型看的精简版够小、两个训练同时来时排队。
/// 行情用 expected/rl.json 里的两段合成行情（1600 根，从 2016-01-04 起；测试期从第 1120 根开始）。
final class RLTests: XCTestCase {
    static let frames = Fixture.load("expected/rl")["frames"]!
    static let split = 1120

    func offline(_ frame: String, change: ((inout History) -> Void)? = nil) -> OfflineData {
        var h = OfflineData(frame: Self.frames[frame]!, events: [], now: Date()).hist
        change?(&h)
        return OfflineData(hist: h, now: Date())
    }

    /// 默认按赛博猴练 60 轮、3 只猴子（和 tests/test_rl.py 的 train 一样）。
    func train(_ data: OfflineData, _ over: JSONObject = [:], maxSteps: Int = RL.maxSteps) async throws -> JSONObject {
        var settings: JSONObject = ["start": "2016-01-01", "end": "2030-01-01", "episodes": 60, "monkeys": 3, "preset": "cyber"]
        for (k, v) in over.pairs { settings[k] = v }
        var spec = RL.Spec(symbol: "600000")
        for (k, v) in settings.pairs { try spec.set(k, v) }
        return try await RL.run(spec, data: data, maxSteps: maxSteps)
    }

    /// 把测试期的行情整个改掉：价格乘一段起伏的走势，成交量倒过来（和 Python 那边用的数不一样，只要变了就行）。
    static func rewriteTestPeriod(_ h: inout History) {
        var level = 0.0
        for t in split..<h.count {
            level += 0.01 + 0.05 * sin(Double(t))
            let k = exp(level)
            h.open[t] *= k; h.high[t] *= k; h.low[t] *= k; h.close[t] *= k
            h.rawOpen[t] *= k; h.rawHigh[t] *= k; h.rawLow[t] *= k; h.rawClose[t] *= k
        }
        h.volume.replaceSubrange(split..., with: Array(h.volume[split...].reversed()))
    }

    func same(_ a: JSON?, _ b: JSON?) -> Bool { jsonDifferences(a, b, tolerance: 0).isEmpty }

    func testTrainingNeverSeesTheTestPeriod() async throws {
        for execution in ["next_open", "close"] {
            let over: JSONObject = ["initial_capital": 200_000, "execution": .string(execution)]   // 资金自动取时会看整段的最高价
            let first = try await train(offline("regime"), over)
            let second = try await train(offline("regime", change: Self.rewriteTestPeriod), over)
            XCTAssertTrue(same(second["test_period"], first["test_period"]), execution)
            XCTAssertEqual(first["test_period"]?["bars"]?.intValue, 1600 - Self.split, execution)
            XCTAssertTrue(same(second["policy"], first["policy"]), execution)
            XCTAssertTrue(same(second["features"], first["features"]), execution)
            XCTAssertTrue(same(second["vote"]?["train"], first["vote"]?["train"]), execution)
            XCTAssertTrue(same(second["curve"]?["train_return_pct"], first["curve"]?["train_return_pct"]), execution)
            XCTAssertEqual(second["monkeys"]?.arrayValue?.map { $0["train_return_pct"]! },
                           first["monkeys"]?.arrayValue?.map { $0["train_return_pct"]! }, execution)
            XCTAssertFalse(same(second["vote"]?["test"], first["vote"]?["test"]), "测试期确实换了：\(execution)")
        }
    }

    func testSharpeRewardNeverSeesTheTestPeriod() async throws {
        let over: JSONObject = ["preset": "custom", "reward": ["sharpe": 1], "initial_capital": 200_000]
        let first = try await train(offline("regime"), over)
        let second = try await train(offline("regime", change: Self.rewriteTestPeriod), over)   // 奖惩的尺度也只用训练期的数据定
        XCTAssertTrue(same(second["policy"], first["policy"]))
        XCTAssertTrue(same(second["vote"]?["train"], first["vote"]?["train"]))
        XCTAssertFalse(same(second["vote"]?["test"], first["vote"]?["test"]))
        let plain = try await train(offline("regime"), ["preset": "custom", "reward": ["sharpe": 0], "initial_capital": 200_000])
        XCTAssertFalse(same(plain["policy"], first["policy"]))                                // 换了奖惩依据，学到的东西就不一样
    }

    func testIsReproducible() async throws {
        let a = try await train(offline("regime"))
        let b = try await train(offline("regime"))
        XCTAssertTrue(same(.object(a), .object(b)))
        let c = try await train(offline("regime"), ["seed": 8])
        XCTAssertFalse(same(c["monkeys"], a["monkeys"]))                                      // 换个种子，猴子就不一样
    }

    func testLongRunsAreCapped() async throws {
        let r = try await train(offline("regime"), ["episodes": 100], maxSteps: 50_000)
        XCTAssertLessThan(try XCTUnwrap(r["params"]?["episodes"]?.intValue), 100)
        XCTAssertTrue(r["notes"]!.arrayValue!.contains { $0.stringValue!.contains("训练轮数降到了") })
    }

    func testPolicyTableAndSummary() async throws {
        let r = try await train(offline("regime"))
        let policy = r["policy"]!
        let rows = policy["rows"]!.arrayValue!
        XCTAssertEqual(rows.count, RL.nMarket)
        XCTAssertEqual(policy["pos_states"]!.arrayValue!.map { $0.stringValue! }, RL.posStates)
        XCTAssertGreaterThan(rows.map { $0["train_days"]!.intValue! }.reduce(0, +), 1000)
        XCTAssertTrue(rows.allSatisfy { $0["actions"]!.arrayValue!.count == RL.nPos && $0["votes"]!.arrayValue!.count == RL.nPos })
        XCTAssertTrue(rows.allSatisfy { $0["votes"]!.arrayValue!.allSatisfy { $0.intValue! <= 3 } })
        let days = rows.map { $0["train_days"]!.intValue! }
        XCTAssertEqual(days, days.sorted(by: >))                                                 // 常见的行情排在前面
        XCTAssertEqual(r["features"]!.arrayValue!.map { $0["key"]!.stringValue! }, ["trend", "short", "volume"])
        XCTAssertTrue(r["features"]![0]!["text"]!.stringValue!.contains("≤"))
        XCTAssertEqual(policy["summary"]!.arrayValue!.count, 4)

        let s = RL.summarize(r)
        XCTAssertNil(s["series"])
        XCTAssertNil(s["test"])
        XCTAssertNil(s["policy"])
        XCTAssertEqual(s["learned"], policy["summary"])
        XCTAssertEqual(s["learning_curve"]?["last"]?["episode"]?.intValue, 60)
        XCTAssertLessThan(Py.repr(.object(s)).count, 6000)
    }

    func testRandomMonkeysStartWhereTheyUsuallyAre() {
        func monkeys(_ exposure: Double, _ switches: Double) -> [[Double]] {
            (0..<400).map { seed in
                var rng = NumpyRandom(seed: UInt64(seed))
                return RL.randomTargets(&rng, 300, 0, 299, exposure, switches)
            }
        }
        func mean(_ a: [Double]) -> Double { a.reduce(0, +) / Double(a.count) }
        let held = monkeys(0.999, 0.002)                    // 几乎一直拿着：随机猴子开局就在场内，也几乎一直拿着
        XCTAssertGreaterThan(mean(held.map { $0[0] }), 0.98)
        XCTAssertGreaterThan(mean(held.flatMap { $0 }), 0.98)
        let half = monkeys(0.5, 0.05)
        XCTAssertLessThan(abs(mean(half.map { $0[0] }) - 0.5), 0.08)
        XCTAssertLessThan(abs(mean(half.flatMap { $0 }) - 0.5), 0.04)
    }

    /// 两个训练同时来：排队一个个跑（Python 版的锁），结果和单独跑一样。
    func testConcurrentRunsWaitForEachOther() async throws {
        let over: JSONObject = ["episodes": 20, "monkeys": 2]
        async let a = train(offline("regime"), over)
        async let b = train(offline("walk"), over)
        let (ra, rb) = try await (a, b)
        let alone = try await train(offline("walk"), over)
        XCTAssertEqual(ra["type"], "rl")
        XCTAssertTrue(same(.object(rb), .object(alone)))
    }
}
