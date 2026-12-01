import XCTest
@testable import KanpanCore

/// 复权因子推导：和 Python 版（素材 expected/adjust.json，含 tests/test_markets_and_adjust.py 里的坏点用例）逐位一致。
final class AdjustTests: XCTestCase {
    func testDeriveFactorsMatchesPython() {
        for case_ in Fixture.load("expected/adjust").arrayValue ?? [] {
            let name = case_["name"]!.stringValue!
            let raw = case_["raw"]!.arrayValue!.map { $0.doubles }
            let vendor = case_["vendor"]?.arrayValue?.map { $0.doubles }
            let res = Adjust.deriveFactors(raw: raw, vendor: vendor, decimals: case_["decimals"]!.intValue!)
            XCTAssertEqual(res.quality, case_["quality"]?.stringValue, name)
            XCTAssertEqual(res.note, case_["note"]?.stringValue, name)
            let events: JSON = .array(res.events.map { ["index": .int($0.index), "ratio": .double($0.ratio)] })
            XCTAssertJSONClose(events, case_["events"], "\(name) 除权日", tolerance: 0)
            XCTAssertJSONClose(.doubles(res.factor), case_["factor"], "\(name) 因子", tolerance: 0)
        }
    }
}
