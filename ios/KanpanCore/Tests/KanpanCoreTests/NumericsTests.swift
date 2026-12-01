import XCTest
@testable import KanpanCore

/// numpy / pandas 基础函数：和 Python 版逐位一致（素材里的期望值是 Python 算的）。
final class NumericsTests: XCTestCase {
    let fixture = Fixture.load("expected/numerics")

    private func series(_ name: String) -> [Double] { fixture["series_inputs"]?[name]?.doubles ?? [] }

    /// 逐位相等（NaN 和 NaN 算相等）。
    private func assertSame(_ actual: [Double], _ expected: JSON?, _ label: String,
                            file: StaticString = #filePath, line: UInt = #line) {
        let want = expected?.doubles ?? []
        XCTAssertEqual(actual.count, want.count, label, file: file, line: line)
        for (i, (a, b)) in zip(actual, want).enumerated() where !(a == b || (a.isNaN && b.isNaN)) {
            XCTFail("\(label)[\(i)]：\(a) ≠ \(b)", file: file, line: line)
            return
        }
    }

    func testSumMeanMedianMatchNumpyBitForBit() {
        for (name, fn) in [("sum", NP.sum as ([Double]) -> Double), ("mean", NP.mean), ("median", NP.median)] {
            for (i, case_) in (fixture[name]?.arrayValue ?? []).enumerated() {
                let got = fn(case_["input"]?.doubles ?? [])
                XCTAssertEqual(got, case_["output"]?.doubleValue, "\(name) 第 \(i) 组（\(case_["input"]?.arrayValue?.count ?? 0) 个数）")
            }
        }
    }

    func testRollingMatchesPandasBitForBit() {
        for case_ in fixture["rolling_mean"]?.arrayValue ?? [] {
            let n = case_["n"]!.intValue!
            assertSame(PD.rollingMean(series(case_["input"]!.stringValue!), n), case_["output"],
                       "rolling_mean \(case_["input"]!) n=\(n)")
        }
        for case_ in fixture["rolling_std"]?.arrayValue ?? [] {
            let n = case_["n"]!.intValue!
            assertSame(PD.rollingStd(series(case_["input"]!.stringValue!), n), case_["output"],
                       "rolling_std \(case_["input"]!) n=\(n)")
        }
        for (key, fn) in [("rolling_min", PD.rollingMin), ("rolling_max", PD.rollingMax)] {
            for case_ in fixture[key]?.arrayValue ?? [] {
                let n = case_["n"]!.intValue!, mp = case_["min_periods"]!.intValue!
                assertSame(fn(series(case_["input"]!.stringValue!), n, mp), case_["output"],
                           "\(key) \(case_["input"]!) n=\(n) min_periods=\(mp)")
            }
        }
    }

    func testEwmMatchesPandasBitForBit() {
        for case_ in fixture["ewm_span"]?.arrayValue ?? [] {
            let span = case_["span"]!.doubleValue!
            assertSame(PD.ewmSpan(series(case_["input"]!.stringValue!), span: span), case_["output"],
                       "ewm span=\(span) \(case_["input"]!)")
        }
        for case_ in fixture["ewm_alpha"]?.arrayValue ?? [] {
            let n = case_["n"]!.doubleValue!, m = case_["m"]!.doubleValue!
            assertSame(PD.ewmAlpha(series(case_["input"]!.stringValue!), alpha: m / n), case_["output"],
                       "ewm alpha=\(m)/\(n) \(case_["input"]!)")
        }
    }

    func testStdAndPctChangeMatchPandas() {
        for case_ in fixture["series_std"]?.arrayValue ?? [] {
            let got = PD.std(series(case_["input"]!.stringValue!))
            let want = case_["output"]?.doubleValue ?? .nan
            XCTAssertTrue(got == want || (got.isNaN && want.isNaN), "std \(case_["input"]!)：\(got) ≠ \(want)")
        }
        for case_ in fixture["pct_change"]?.arrayValue ?? [] {
            assertSame(PD.pctChange(series(case_["input"]!.stringValue!)), case_["output"], "pct_change \(case_["input"]!)")
        }
    }

    func testPythonRound() {
        for case_ in fixture["py_round"]?.arrayValue ?? [] {
            let x = case_["x"]!.doubleValue!, d = case_["digits"]!.intValue!
            XCTAssertEqual(Py.round(x, d), case_["output"]!.doubleValue!, "round(\(x), \(d))")
        }
    }
}
