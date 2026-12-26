import SQLite3
import XCTest
@testable import KanpanCore

/// 回测结果的实验记录（Records.swift）：「试过几组」的账、旧库、行情摘要、以前存的结果、程序版本。
/// 和 Python 版逐项一样的部分（行情摘要、两种键、矩、折算的数、几句话）在 Stage2ParityTests、Stage3ParityTests 里对照。
final class RecordsTests: XCTestCase {
    func trial(_ key: String, symbol: String = "600000.SH", strategyKey: String = "s1", sharpe: Double? = 1.0) -> JSONObject {
        ["try_key": .string(key), "strategy_key": .string(strategyKey), "symbol": .string(symbol), "strategy": "ma_cross",
         "sharpe": sharpe.map(JSON.double) ?? .null]
    }

    func testLedgerCountsEachGroupOnceAndSurvivesArtifactCleanup() throws {
        let store = try Store(path: ":memory:")
        XCTAssertNil(try store.triesSince())
        XCTAssertEqual(try store.saveTries([trial("a"), trial("b"), trial("c", strategyKey: "s2")]), 3)
        XCTAssertEqual(try store.saveTries([trial("a", sharpe: nil), trial("b", sharpe: 2.0)]), 0)      // 重复算不重复记
        XCTAssertEqual(try store.triesCount(strategyKey: "s1"), 2)
        XCTAssertEqual(try store.triesCount(symbol: "600000.SH"), 3)
        XCTAssertEqual(try store.triesSharpes("600000.SH").sorted(), [1.0, 1.0, 2.0])                    // 没夏普的不盖掉旧的
        XCTAssertEqual(try store.triesKnown(["a", "x", "a"]), ["a"])
        XCTAssertNotNil(try store.triesSince())
        for k in 0..<(Store.maxArtifacts + 5) { try store.saveArtifact(kind: "backtest", title: "t\(k)", payload: ["k": .int(k)]) }
        XCTAssertEqual(try store.listArtifacts(kind: nil, limit: 1000).count, Store.maxArtifacts)
        XCTAssertEqual(try store.triesCount(symbol: "600000.SH"), 3)
    }

    func testOldDatabaseGetsTheLedger() throws {
        let dir = TempDir("kanpan-old-db")
        let path = dir.url.appendingPathComponent("stockagent.db").path
        var db: OpaquePointer?
        XCTAssertEqual(sqlite3_open(path, &db), SQLITE_OK)
        XCTAssertEqual(sqlite3_exec(db, "CREATE TABLE artifacts (id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, "
                                    + "created_at REAL NOT NULL, payload TEXT NOT NULL); INSERT INTO artifacts VALUES "
                                    + "('old1', 'backtest', '旧的', 1.0, '{\"name\": \"x\"}');", nil, nil, nil), SQLITE_OK)
        sqlite3_close(db)
        let store = try Store(path: path)
        XCTAssertEqual(try store.getArtifact("old1")?.payload, ["name": "x"])
        XCTAssertEqual(try store.saveTries([trial("a")]), 1)
        XCTAssertEqual(try store.triesCount(symbol: "600000.SH"), 1)
    }

    func prepared(_ h: History) -> Runner.Prepared {
        Runner.Prepared(sym: h.symbol, name: "测试股份", hist: h, frame: Frame(h), i0: 5, i1: h.count - 1,
                        cfg: EngineConfig(rules: TradingRules.defaults(h.symbol, lotSize: 100)), capitalAuto: true, notes: [])
    }

    func testFingerprintSameDataSameDigestAndChangesShow() throws {
        let fixture = Fixture.load("expected/backtest")
        let base = OfflineData(fixture, now: Date()).hist
        let digest = { (h: History) in Records.fingerprint(self.prepared(h))["digest"]!.stringValue! }
        let first = digest(base)
        XCTAssertEqual(digest(base), first)
        var raw = base
        raw.rawClose[100] += 0.01                                      // 数据源改了历史上的一个数
        XCTAssertNotEqual(digest(raw), first)
        var later = base
        later.factor = later.factor.map { $0 * 0.98 }                  // 后来分红：前复权的因子整体变了
        XCTAssertNotEqual(digest(later), first)
        var tiny = base
        tiny.factor = tiny.factor.map { $0 * (1 + 4e-16) }             // 浮点末位的差别不算变了
        XCTAssertEqual(digest(tiny), first)
        var warm = base
        warm.rawClose[2] += 1                                          // 预热用的更早几根不算在内
        XCTAssertEqual(digest(warm), first)
        var short = base
        short.rawOpen = []                                             // 缺一列也不崩
        XCTAssertNotEqual(digest(short), first)
    }

    func testKeysTreat5And5Point0Alike() {
        XCTAssertEqual(Records.digest(["a": 5, "b": [1.0, true]]), Records.digest(["b": [1, true], "a": 5.0]))
        XCTAssertNotEqual(Records.digest(["a": true]), Records.digest(["a": 1]))
        var spec = BacktestSpec(symbol: "600000")
        spec.start = "20240102"
        spec.stopLossPct = 0
        var same = BacktestSpec(symbol: "600000")
        same.start = "2024-01-02"
        XCTAssertEqual(JSON.object(Records.settingsKey(spec)), JSON.object(Records.settingsKey(same)))
    }

    func testOldResultsSayNoRecordAndNewOnesCarryTheBlock() async throws {
        let fixture = Fixture.load("expected/backtest")
        let dir = TempDir("kanpan-records")
        var config = KanpanConfig(dataDirectory: dir.url, webDirectory: dir.url)
        config.backtestData = OfflineData(fixture, now: Date())
        config.warmUp = false
        let service = try KanpanService(config: config)
        let store = try Store(path: dir.url.appendingPathComponent("stockagent.db").path)
        for kind in ["backtest", "compare", "optimize", "rl"] {
            let id = try store.saveArtifact(kind: kind, title: "以前的", payload: ["type": .string(kind), "name": "x"])
            let (status, got) = await callAPI(service, "GET", "/api/artifacts/\(id)")
            XCTAssertEqual(status, 200)
            XCTAssertEqual(got?["provenance"], Records.missing())
            XCTAssertTrue(got?["provenance"]?["lines"]?[0]?.stringValue?.contains("没有记录") ?? false)
        }
        let start = fixture["frame"]!["dates"]![100]!
        let (_, one) = await callAPI(service, "POST", "/api/backtest", body: ["symbol": "600000", "strategy": "macd", "start": start])
        let prov = one?["provenance"]
        XCTAssertEqual(prov?["program"]?["source"], "app")
        XCTAssertEqual(prov?["program"]?["version"], .string(KanpanInfo.version))
        XCTAssertNil(prov?["program"]?["app_version"])                 // swift test 不是 App
        XCTAssertEqual(prov?["tries"]?["items"]?[0]?["same_strategy"], 1)
        XCTAssertEqual(prov?["tries"]?["recorded"], true)
        XCTAssertNil(prov?["trials"])
        let (_, again) = await callAPI(service, "POST", "/api/backtest", body: ["symbol": "600000", "strategy": "macd", "start": start])
        XCTAssertEqual(again?["provenance"]?["tries"]?["items"]?[0]?["added"], 0)
        let (_, reopened) = await callAPI(service, "GET", "/api/artifacts/\(one!["id"]!.stringValue!)")
        XCTAssertEqual(reopened?["provenance"], prov)
    }

    func testIPhoneProgramLine() {
        XCTAssertEqual(Records.describe(["source": "app", "version": "0.2.0", "app_version": "0.3", "build": "7"]),
                       "QPan金融终端 iPhone 版 0.3（构建 7），后端版本 0.2.0")
        XCTAssertEqual(Records.describe(["source": "app", "version": "0.2.0"]), "QPan金融终端 iPhone 版，后端版本 0.2.0")
    }

    func testNormalQuantilesMatchPythonsStatistics() {
        // Python 3.13：NormalDist().inv_cdf(p)、NormalDist().cdf(x)
        XCTAssertEqual(Deflate.normalInvCDF(0.975), 1.9599639845400534, accuracy: 1e-15)
        XCTAssertEqual(Deflate.normalInvCDF(0.5), 0.0, accuracy: 1e-15)
        XCTAssertEqual(Deflate.normalInvCDF(1 - 1 / (40 * M_E)), 2.3575904817978413, accuracy: 1e-14)
        XCTAssertEqual(Deflate.normalInvCDF(1e-9), -5.997807015007685, accuracy: 1e-13)
        XCTAssertEqual(Deflate.normalCDF(1.0), 0.8413447460685429, accuracy: 1e-15)
    }
}
