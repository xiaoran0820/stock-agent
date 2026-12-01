import XCTest
@testable import KanpanCore

final class JSONTests: XCTestCase {
    func testSerializeMatchesPythonCompactDumps() {
        // 期望值来自 Python：json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        let value: JSON = ["a": 1, "b": 1.0, "c": 0.1, "d": "中文\"\\\n\t\u{01}", "e": [true, false, nil],
                           "f": 1e-05, "g": 1e16, "h": -0.0, "i": 123.456, "j": [:], "k": []]
        XCTAssertEqual(value.serialized(),
                       #"{"a":1,"b":1.0,"c":0.1,"d":"中文\"\\\n\t\u0001","e":[true,false,null],"f":1e-05,"g":1e+16,"h":-0.0,"i":123.456,"j":{},"k":[]}"#)
    }

    func testKeysKeepInsertionOrder() {
        var object = JSONObject()
        object["z"] = 1
        object["a"] = 2
        object["m"] = 3
        object["a"] = 4                   // 改已有的键不改变位置
        XCTAssertEqual(JSON.object(object).serialized(), #"{"z":1,"a":4,"m":3}"#)
        object["z"] = nil
        XCTAssertEqual(object.keys, ["a", "m"])
        XCTAssertEqual(object.merging(["m": 9, "n": 1]).keys, ["a", "m", "n"])
    }

    func testParseRoundTrip() throws {
        let text = #"{"name":"贵州茅台","price":1688.5,"volume":123456,"list":[1,-2.5e3,"x"],"nested":{"ok":true,"none":null}}"#
        let value = try JSON.parse(text)
        XCTAssertEqual(value["name"]?.stringValue, "贵州茅台")
        XCTAssertEqual(value["price"]?.doubleValue, 1688.5)
        XCTAssertEqual(value["volume"], .int(123456))
        XCTAssertEqual(value["list"]?[1]?.doubleValue, -2500)
        XCTAssertEqual(value["nested"]?["none"], .null)
        XCTAssertEqual(value.serialized(), #"{"name":"贵州茅台","price":1688.5,"volume":123456,"list":[1,-2500.0,"x"],"nested":{"ok":true,"none":null}}"#)
    }

    func testParseEscapesAndSurrogates() throws {
        let value = try JSON.parse(#"["中文", "😀", "a\/b", "\b\f\n\r\t", "\ud800x"]"#)
        XCTAssertEqual(value[0]?.stringValue, "中文")
        XCTAssertEqual(value[1]?.stringValue, "😀")
        XCTAssertEqual(value[2]?.stringValue, "a/b")
        XCTAssertEqual(value[3]?.stringValue, "\u{08}\u{0C}\n\r\t")
        XCTAssertEqual(value[4]?.stringValue, "\u{FFFD}x")
    }

    func testParseLikePython() throws {
        // Python 的 json.loads 认 NaN / Infinity；整数和小数分开；1 == 1.0
        let value = try JSON.parse("[NaN, Infinity, -Infinity, 3, 3.0, 12345678901234567890]")
        XCTAssertTrue(value[0]?.doubleValue?.isNaN ?? false)
        XCTAssertEqual(value[1]?.doubleValue, .infinity)
        XCTAssertEqual(value[2]?.doubleValue, -.infinity)
        XCTAssertEqual(value[3], .int(3))
        XCTAssertEqual(value[4], .double(3))
        XCTAssertEqual(value[3], value[4])
        XCTAssertEqual(value[5]?.doubleValue, 12345678901234567890.0)
        XCTAssertEqual(JSON.double(.nan).serialized(), "null")
    }

    func testRejectsBrokenInput() {
        for text in ["", "{", "[1,]", "{\"a\" 1}", "01", "1.", "\"abc", "[1] x", "tru", "{'a':1}", "\"\u{01}\""] {
            XCTAssertThrowsError(try JSON.parse(text), text)
        }
        let deep = String(repeating: "[", count: 600) + String(repeating: "]", count: 600)
        XCTAssertThrowsError(try JSON.parse(deep))
    }
}
