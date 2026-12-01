import XCTest
@testable import KanpanCore

/// 两组小数逐位相同（NaN 对 null）。
func assertSameDoubles(_ actual: [Double], _ expected: JSON?, _ label: String, file: StaticString = #filePath, line: UInt = #line) {
    let want = expected?.arrayValue?.map { $0.isNull ? Double.nan : $0.doubleValue! } ?? []
    guard actual.count == want.count else {
        XCTFail("\(label)：长度 \(actual.count) != \(want.count)", file: file, line: line)
        return
    }
    for (i, (a, b)) in zip(actual, want).enumerated() where !(a == b || (a.isNaN && b.isNaN)) {
        XCTFail("\(label)[\(i)]：\(a) != \(b)", file: file, line: line)
        return
    }
}

/// 阶段 3：强化学习。随机数发生器、分位数、训练环境、单只猴子的 Q 表、完整的训练结果、参数校验和接口，
/// 和 Python 版（expected/rl.json、expected/stage3.json）逐项一致。随机数、分位数、Q 表要求逐位相同。
final class Stage3ParityTests: XCTestCase {
    static let fixture = Fixture.load("expected/rl")
    var fixture: JSON { Self.fixture }
    let now = ISO8601DateFormatter().date(from: Fixture.load("recorded/stage1")["now"]!.stringValue!)!

    func data(_ frame: String, bars: Int? = nil) -> OfflineData {
        OfflineData(frame: fixture["frames"]![frame]!, events: fixture["events"]!, now: now, bars: bars)
    }

    /// 和 ios/fixtures.py 的 rl_env 一样准备训练环境。
    func environment(_ frame: String, _ execution: String) async throws
        -> (env: RL.Env, edges: [(Double, Double)?], feats: [[Double]], train: (Int, Int), test: (Int, Int)) {
        let d = data(frame)
        var spec = RL.Spec(symbol: "600000")
        spec.start = "2016-01-01"
        spec.end = "2030-01-01"
        spec.execution = .string(execution)
        let prep = try await Runner.prepare(try RL.backtestSpec(spec, clock: d.clock), warmup: RL.warmupBars, data: d)
        let split = RL.splitIndex(prep, 0.7)
        let horizon = execution == "next_open" ? 2 : 1
        let feats = RL.features(close: prep.hist.close, volume: prep.hist.volume)
        let (env, edges) = RL.buildEnv(prep.hist, feats, train: (prep.i0, split - 1), execution: execution,
                                       costs: RL.sideCosts(prep.cfg.rules, prep.cfg.slippage))
        let ta = (prep.i0..<split).first { feats[0][$0].isFinite && feats[1][$0].isFinite } ?? split
        return (env, edges, feats, (ta, split - 1 - horizon), (split, prep.i1 - horizon))
    }

    func testRandomNumbersMatchNumpy() {
        for c in fixture["rng"]!.arrayValue! {
            let seed = UInt64(c["seed"]!.stringValue!)!
            var raw = NumpyRandom(seed: seed)
            XCTAssertEqual((0..<3).map { _ in String(format: "%016llx", raw.nextUInt64()) },
                           c["raw"]!.arrayValue!.map { $0.stringValue! }, "种子 \(seed)")
            var rng = NumpyRandom(seed: seed)
            assertSameDoubles(rng.random(count: 5), c["random5"], "种子 \(seed) random(5)")
            XCTAssertEqual(rng.integers(0, 2, count: 7), c["bits7"]!.arrayValue!.map { $0.intValue! }, "种子 \(seed)")
            assertSameDoubles(rng.random(count: 3), c["random3"], "种子 \(seed) random(3)")
            XCTAssertEqual(rng.integers(0, 2, count: 4), c["bits4"]!.arrayValue!.map { $0.intValue! }, "种子 \(seed)")
            XCTAssertEqual(rng.random(), c["scalar"]!.doubleValue!, "种子 \(seed)")
        }
    }

    func testQuantilesMatchNumpy() {
        for c in fixture["quantiles"]!.arrayValue! {
            let x = c["x"]!.doubles
            assertSameDoubles([NP.quantile(x, 1.0 / 3.0), NP.quantile(x, 2.0 / 3.0)], c["q"], "quantile n=\(x.count)")
            XCTAssertEqual(NP.percentile(x, 10), c["p10"]!.doubleValue!, "p10 n=\(x.count)")
            XCTAssertEqual(NP.percentile(x, 90), c["p90"]!.doubleValue!, "p90 n=\(x.count)")
            XCTAssertEqual(NP.median(x), c["median"]!.doubleValue!, "median n=\(x.count)")
        }
        for c in fixture["edges"]!.arrayValue! {
            let x = c["x"]!.arrayValue!.map { $0.isNull ? Double.nan : $0.doubleValue! }
            let e = RL.edges(x)
            if c["edges"]!.isNull {
                XCTAssertNil(e, "\(x.prefix(8))")
            } else {
                assertSameDoubles(e.map { [$0.0, $0.1] } ?? [], c["edges"], "edges")
            }
        }
    }

    func testEnvironmentMatchesPython() async throws {
        let expected = fixture["environment"]!
        let (env, edges, feats, train, test) = try await environment("regime", "next_open")
        for (offset, key) in [(0, "features_head"), (700, "features_mid")] {
            for (i, row) in expected[key]!.arrayValue!.enumerated() {
                assertSameDoubles((0..<3).map { feats[$0][offset + i] }, row, "\(key)[\(i)]")
            }
        }
        for (k, e) in expected["edges"]!.arrayValue!.enumerated() {
            if e.isNull { XCTAssertNil(edges[k]) } else { assertSameDoubles(edges[k].map { [$0.0, $0.1] } ?? [], e, "edges[\(k)]") }
        }
        XCTAssertEqual(env.market, expected["market"]!.arrayValue!.map { $0.intValue! })
        XCTAssertEqual(env.buyCost, expected["buy_cost"]!.doubleValue!)
        XCTAssertEqual(env.sellCost, expected["sell_cost"]!.doubleValue!)
        assertSameDoubles(Array(env.execPx.suffix(3)), expected["exec_px_tail"], "exec_px")
        assertSameDoubles(Array(env.ret.suffix(3)), expected["ret_tail"], "ret")
        XCTAssertEqual([train.0, train.1, test.0, test.1],
                       (expected["train_span"]!.arrayValue! + expected["test_span"]!.arrayValue!).map { $0.intValue! })
        let index = expected["rates"]!["index"]!.arrayValue!.map { $0.intValue! }
        assertSameDoubles(index.map { RL.rates[$0] }, expected["rates"]!["value"], "学习率")
    }

    func testSingleMonkeyMatchesPython() async throws {
        for c in fixture["trains"]!.arrayValue! {
            let id = c["preset"]!.stringValue!, execution = c["execution"]!.stringValue!
            let label = "\(id) \(c["reward"]!) \(execution)"
            let (env, _, _, train, test) = try await environment("regime", execution)
            XCTAssertEqual([train.0, train.1, test.0, test.1],
                           (c["train_span"]!.arrayValue! + c["test_span"]!.arrayValue!).map { $0.intValue! }, label)
            let preset = id == "custom" ? try RL.customPreset(c["reward"]!) : RL.preset(id)!
            let (q, curve) = RL.train(env, preset, span: train, episodes: 15, seed: 7001, checkpoints: [5, 10, 15], testSpan: test)
            assertSameDoubles(q, c["q"], "\(label) Q 表")
            let want = c["curve"]!.arrayValue!
            XCTAssertEqual(curve.map { $0.0 }, want.map { $0[0]!.intValue! }, label)
            assertSameDoubles(curve.map { $0.1 }, .array(want.map { $0[1]! }), "\(label) 训练期收益")
            assertSameDoubles(curve.map { $0.2 }, .array(want.map { $0[2]! }), "\(label) 测试期收益")
        }
    }

    func testRandomMonkeysMatchPython() {
        for c in fixture["random_targets"]!.arrayValue! {
            var rng = NumpyRandom(seed: UInt64(c["seed"]!.intValue!))
            let target = RL.randomTargets(&rng, 40, 5, 34, c["exposure"]!.doubleValue!, c["switches"]!.doubleValue!)
            assertSameDoubles(target, c["target"], "随机猴子 \(c["seed"]!)")
        }
    }

    func testRewardTextsMatchPython() throws {
        for c in fixture["rewards"]!.arrayValue! {
            let preset = try RL.customPreset(c["reward"]!)
            XCTAssertEqual(preset.summary, c["summary"]!.stringValue!, c["reward"]!.description)
            XCTAssertJSONClose(.object(preset.knobValues()), c["values"], c["reward"]!.description, tolerance: 0)
        }
    }

    func testFullRunsMatchPython() async throws {
        var first: JSONObject?
        for c in fixture["runs"]!.arrayValue! {
            let label = "\(c["frame"]!) \(c["spec"]!)"
            var spec = RL.Spec(symbol: "")
            for (k, v) in c["spec"]!.objectValue!.pairs { try spec.set(k, v) }
            do {
                let result = try await RL.run(spec, data: data(c["frame"]!.stringValue!, bars: c["bars"]?.intValue))
                XCTAssertNil(c["error"], label)
                XCTAssertJSONClose(.object(result), c["result"], label, tolerance: 0)
                if first == nil { first = result }
            } catch let error as BacktestError {
                XCTAssertEqual(error.message, c["error"]?.stringValue, label)
            }
        }
        XCTAssertJSONClose(.object(RL.summarize(try XCTUnwrap(first))), fixture["summary"], "给模型看的精简版")
    }

    /// 走接口：参数校验（422 / 400）、训练结果、存成记录。
    func testAPIMatchesPython() async throws {
        let expected = Fixture.load("expected/stage3")
        let offline = data("regime")
        for (name, steps) in expected["scenarios"]!.objectValue!.pairs {
            let (service, _, dir) = try replayService(Fixture.load("recorded/stage1"), backtestData: offline)
            defer { withExtendedLifetime(dir) {} }
            for step in steps.arrayValue! {
                let method = step["method"]!.stringValue!, path = step["path"]!.stringValue!
                let body = step["body"].flatMap { $0.isNull ? nil : $0 }
                let (status, json) = await callAPI(service, method, path, body: body)
                let label = "\(name)：\(method) \(path) \(body?.description.prefix(80) ?? "")"
                XCTAssertEqual(status, step["status"]?.intValue, label)
                XCTAssertJSONClose(json.map(normalizeIDs), step["response"], label)
            }
        }
    }
}
