import XCTest
@testable import KanpanCore

/// 新闻正文读取：只允许白名单站点，跳转的每一跳都要重新过白名单。不访问网络。
/// 对应 Python 版 tests/test_news.py。
final class NewsTests: XCTestCase {
    static let article = """
        <html><head><title>公司发布三季报_财经频道_东方财富网</title></head><body>
        <div class="txtinfos" id="ContentBody"><p>公司前三季度营收同比增长 12%。</p>
        <p>净利润同比增长 8%。</p><script>track()</script><p>郑重声明：本文不构成建议。</p></div>
        <div class="zwothers">其他</div></body></html>
        """

    /// 用一张 {网址: 响应} 的表代替网络；记录实际请求过的网址；要求不自动跟随跳转。
    final class FakeWeb: DataTransport {
        var pages: [String: (Int, String, String?)] = [:]      // 状态码、正文、Location
        var seen: [String] = []

        func fetch(_ request: URLRequest, followRedirects: Bool) async throws -> FetchedResponse {
            XCTAssertFalse(followRedirects, "正文读取不能让系统自动跟随跳转")
            let url = request.url!.absoluteString
            seen.append(url)
            guard let (status, body, location) = pages[url] else { throw TransportError("ConnectionError") }
            var headers = ["content-type": "text/html; charset=utf-8"]
            if let location { headers["location"] = location }
            return FetchedResponse(status: status, headers: headers, body: Data(body.utf8), url: request.url!)
        }
    }

    private func source(_ web: FakeWeb) -> NewsSource {
        let http = DataHTTP(transport: web)
        http.sleep = { _ in }
        return NewsSource(http: http)
    }

    func testReadsArticleBodyAndDropsBoilerplate() async throws {
        let web = FakeWeb()
        web.pages["https://finance.eastmoney.com/a/1.html"] = (200, Self.article, nil)
        let art = try await source(web).readArticle("http://finance.eastmoney.com/a/1.html?from=list")
        XCTAssertEqual(art["title"]?.stringValue, "公司发布三季报")
        XCTAssertEqual(art["text"]?.stringValue, "公司前三季度营收同比增长 12%。\n净利润同比增长 8%。")
        XCTAssertEqual(art["truncated"], false)
        XCTAssertEqual(web.seen, ["https://finance.eastmoney.com/a/1.html"])     // 升级为 https，丢掉查询串
    }

    func testRejectsURLsOutsideTheAllowlistWithoutFetching() async {
        for url in ["https://example.com/a/1.html", "https://finance.eastmoney.com.evil.example/a/1.html",
                    "https://evil.example/finance.eastmoney.com/a/1.html", "http://127.0.0.1:8000/api/status",
                    "file:///etc/passwd", "ftp://finance.eastmoney.com/a/1.html"] {
            let web = FakeWeb()
            do {
                _ = try await source(web).readArticle(url)
                XCTFail("不该读：\(url)")
            } catch {
                XCTAssertTrue(error is DataError, url)
            }
            XCTAssertEqual(web.seen, [], url)
        }
    }

    func testFollowsRedirectWithinTheAllowlist() async throws {
        let web = FakeWeb()
        web.pages["https://finance.eastmoney.com/a/1.html"] = (302, "", "//wap.eastmoney.com/a/1.html")
        web.pages["https://wap.eastmoney.com/a/1.html"] = (200, Self.article, nil)
        let art = try await source(web).readArticle("https://finance.eastmoney.com/a/1.html")
        XCTAssertEqual(art["title"]?.stringValue, "公司发布三季报")
        XCTAssertEqual(web.seen, ["https://finance.eastmoney.com/a/1.html", "https://wap.eastmoney.com/a/1.html"])
    }

    func testRefusesRedirectThatLeavesTheAllowlist() async {
        for location in ["http://127.0.0.1:8000/api/conversations", "http://192.168.1.1/", "https://evil.example/steal",
                         "file:///etc/passwd"] {
            let web = FakeWeb()
            web.pages["https://finance.eastmoney.com/a/1.html"] = (302, "", location)
            do {
                _ = try await source(web).readArticle("https://finance.eastmoney.com/a/1.html")
                XCTFail("不该跟过去：\(location)")
            } catch let error as DataError {
                XCTAssertTrue(error.message.contains("允许范围之外"), location)
            } catch {
                XCTFail("\(error)")
            }
            XCTAssertEqual(web.seen, ["https://finance.eastmoney.com/a/1.html"], location)   // 没有向跳转目标发出请求
        }
    }

    func testGivesUpOnRedirectLoops() async {
        let web = FakeWeb()
        web.pages["https://finance.eastmoney.com/a/1.html"] = (301, "", "/a/2.html")
        web.pages["https://finance.eastmoney.com/a/2.html"] = (301, "", "/a/1.html")
        do {
            _ = try await source(web).readArticle("https://finance.eastmoney.com/a/1.html")
            XCTFail("应该放弃")
        } catch let error as DataError {
            XCTAssertTrue(error.message.contains("次数过多"))
        } catch {
            XCTFail("\(error)")
        }
        XCTAssertEqual(web.seen.count, 4)
    }

    func testFlashMergeDedupesByTitleAndKeepsOrderOfEqualTimes() {
        // 标题去掉标点后前 18 个字相同的算同一条；时间相同的保持来源的先后
        XCTAssertEqual(NewsSource.stripNonWord("【快讯】A股：沪指涨1%！"), "快讯A股沪指涨1")
        XCTAssertEqual(NewsSource.stripNonWord("①②③ test_x"), "①②③test_x")
        let items: [JSONObject] = [["title": "a", "time": "2026-12-01 10:00:00"], ["title": "b", "time": "2026-12-01 10:00:00"],
                                   ["title": "c", "time": "2026-12-01 11:00:00"], ["title": "d", "time": .null]]
        XCTAssertEqual(DataService.sortedByTimeDescending(items).map { $0["title"]!.stringValue! }, ["c", "a", "b", "d"])
    }
}
