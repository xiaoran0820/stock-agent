import CryptoKit
import Foundation

/// 新闻数据源：个股新闻（东方财富）、7x24 快讯（财联社 / 东方财富 / 新浪）、公告、正文读取。对应 Python 版 data/news.py。
public final class NewsSource {
    static let emStockNews = "https://np-listapi.eastmoney.com/comm/wap/getListInfo"
    static let emFlash = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
    static let emNotice = "https://np-anotice-stock.eastmoney.com/api/security/ann"
    static let clsRoll = "https://www.cls.cn/v1/roll/get_roll_list"
    static let sinaFlash = "https://zhibo.sina.com.cn/api/zhibo/feed"

    /// 允许读取正文的站点（工具入参来自模型，必须白名单，防止被诱导去抓任意地址）
    static let articleHosts: Set<String> = ["finance.eastmoney.com", "stock.eastmoney.com", "hk.eastmoney.com",
                                            "global.eastmoney.com", "fund.eastmoney.com", "wap.eastmoney.com"]
    static let usEMMarket = ["OQ": "105", "N": "106", "AM": "107"]

    let http: DataHTTP
    /// 现在的时刻（只用来生成每次都变的请求参数，和数据无关）
    var wallClock: () -> Date = Date.init

    init(http: DataHTTP) { self.http = http }

    /// 东方财富的 secid（市场号.代码）。美股交易所不确定时返回多个候选。
    static func eastmoneySecids(_ sym: Symbol, usFullCode: String?) -> [String] {
        if sym.market == "CN" { return [(sym.exchange == "SH" ? "1." : "0.") + sym.code] }
        if sym.market == "HK" { return Py.isDigit(sym.code) ? ["116." + sym.code] : ["100." + sym.code] }
        let code = sym.code.replacingOccurrences(of: ".", with: "_")
        var suffix = ""
        if let full = usFullCode, full.contains(".") {
            suffix = full.components(separatedBy: ".").last!.uppercased()
        }
        let first: String? = usEMMarket[suffix]
        var order: [String] = []
        if let first { order.append(first) }
        order += ["105", "106", "107"].filter { $0 != first }
        return order.map { "\($0).\(code)" }
    }

    /// 去掉标签、还原 HTML 实体、全角空格换成空格、连续空白并成一个、去掉两头空白。
    static func clean(_ value: JSON?) -> String {
        guard let value, !Py.falsy(value) else { return "" }
        return clean(Py.str(value))
    }

    private static let reTag = RE("<[^>]+>")

    static func clean(_ text: String) -> String {
        let unescaped = HTMLEntities.unescape(reTag.sub("", text))
        var out = ""
        var pendingSpace = false
        for c in unescaped.replacingOccurrences(of: "\u{3000}", with: " ").unicodeScalars {
            if Py.isSpace(c) {
                pendingSpace = true
            } else {
                if pendingSpace { out += " " }
                pendingSpace = false
                out.unicodeScalars.append(c)
            }
        }
        if pendingSpace { out += " " }
        return Py.strip(out)
    }

    private var traceID: String { String(Int(wallClock().timeIntervalSince1970 * 1000)) }

    // MARK: - 个股新闻

    /// 东方财富个股资讯列表（标题、时间、来源、链接）。
    func stockNews(_ sym: Symbol, limit: Int = 20, usFullCode: String?) async throws -> [JSONObject] {
        for secid in Self.eastmoneySecids(sym, usFullCode: usFullCode) {
            let data = try await http.getJSON(Self.emStockNews, params: [
                ("client", "wap"), ("type", "1"), ("mTypeAndCode", secid), ("pageSize", String(min(limit, 50))),
                ("pageIndex", "1"), ("cfh", "1"), ("req_trace", traceID)])
            let rows = data["data"]?["list"].flatMap { Py.falsy($0) ? nil : $0 }?.arrayValue ?? []
            if rows.isEmpty { continue }
            var out: [JSONObject] = []
            for r in rows.prefix(limit) {
                let title = Self.clean(r["Art_Title"])
                guard !title.isEmpty else { continue }
                let rawURL = r["Art_Url"].flatMap { Py.falsy($0) ? nil : Py.str($0) } ?? ""
                let media = r["Art_MediaName"].flatMap { Py.falsy($0) ? nil : $0 } ?? "东方财富"
                out.append(["title": .string(title), "time": r["Art_ShowTime"] ?? .null, "source": media, "summary": "",
                            "url": .string(rawURL.replacingOccurrences(of: "http://", with: "https://")),
                            "provider": "eastmoney"])
            }
            return out
        }
        return []
    }

    // MARK: - 快讯

    func flashEastmoney(_ limit: Int) async throws -> [JSONObject] {
        let data = try await http.getJSON(Self.emFlash, params: [
            ("client", "web"), ("biz", "web_724"), ("fastColumn", "102"), ("sortEnd", ""),
            ("pageSize", String(min(limit, 100))), ("req_trace", traceID)], timeout: 6, retries: 0)
        let rows = data["data"]?["fastNewsList"].flatMap { Py.falsy($0) ? nil : $0 }?.arrayValue ?? []
        var out: [JSONObject] = []
        for r in rows {
            let title = Self.clean(r["title"]), summary = Self.clean(r["summary"])
            guard !(title.isEmpty && summary.isEmpty) else { continue }
            let code = r["code"] ?? .null
            out.append(["title": .string(title), "summary": .string(summary), "time": r["showTime"] ?? .null,
                        "source": "东方财富",
                        "url": Py.falsy(code) ? .null : .string("https://finance.eastmoney.com/a/\(Py.str(code)).html"),
                        "important": .bool(!Py.falsy(r["titleColor"] ?? .null)), "provider": "eastmoney"])
        }
        return out
    }

    func flashCLS(_ limit: Int) async throws -> [JSONObject] {
        var params: [(String, String)] = [("app", "CailianpressWeb"), ("category", ""),
                                          ("last_time", String(Int(wallClock().timeIntervalSince1970))), ("os", "web"),
                                          ("refresh_type", "1"), ("rn", String(min(limit, 50))), ("sv", "8.4.6")]
        let sha1 = Insecure.SHA1.hash(data: Data(DataHTTP.urlencode(params).utf8)).map { String(format: "%02x", $0) }.joined()
        let sign = Insecure.MD5.hash(data: Data(sha1.utf8)).map { String(format: "%02x", $0) }.joined()
        params.append(("sign", sign))
        let data = try await http.getJSON(Self.clsRoll, params: params, headers: ["Referer": "https://www.cls.cn/telegraph"],
                                          timeout: 6, retries: 0)
        let rows = data["data"]?["roll_data"].flatMap { Py.falsy($0) ? nil : $0 }?.arrayValue ?? []
        var out: [JSONObject] = []
        for r in rows {
            let content = Self.clean(r["content"])
            let cleanedTitle = Self.clean(r["title"])
            let title = cleanedTitle.isEmpty ? Py.prefix(content, 40) : cleanedTitle
            guard !content.isEmpty else { continue }
            var time: JSON = .null
            if let ctime = r["ctime"], let seconds = Self.pyInt(ctime), Self.datetimeSeconds.contains(seconds) {
                time = .string(LocalTime(Date(timeIntervalSince1970: Double(seconds)), Markets.cnTimeZone)
                    .format("%Y-%m-%d %H:%M:%S"))
            }
            let level = r["level"]?.stringValue
            out.append(["title": .string(title), "summary": .string(content), "time": time, "source": "财联社",
                        "url": r["shareurl"] ?? .null, "important": .bool(level == "A" || level == "B"), "provider": "cls"])
        }
        return out
    }

    /// Python 的 datetime.fromtimestamp(t, 北京时间) 认得的范围（公元 1 年到 9999 年）；超出的时间留空，
    /// 和 Python 一样不显示，也免得日历算出离谱的年份
    static let datetimeSeconds = -62_135_596_800...253_402_271_999

    /// int(x)：整数、小数（取整）、整数写法的字符串。超出 Int 范围的返回 nil（不能 Int(v)：会闪退，A8）
    static func pyInt(_ value: JSON) -> Int? {
        switch value {
        case let .int(v): return v
        case let .double(v): return Int(exactly: v.rounded(.towardZero))
        case let .bool(v): return v ? 1 : 0
        case let .string(s): return Int(Py.strip(s))
        default: return nil
        }
    }

    private static let reSinaTitle = RE("^【(.+?)】")

    func flashSina(_ limit: Int) async throws -> [JSONObject] {
        let n = String(min(limit, 50))
        let data = try await http.getJSON(Self.sinaFlash, params: [
            ("page", "1"), ("page_size", n), ("zhibo_id", "152"), ("tag_id", "0"), ("dire", "f"), ("dpc", "1"),
            ("pagesize", n), ("type", "1")], timeout: 6, retries: 0)
        let rows = data["result"]?["data"]?["feed"]?["list"]?.arrayValue ?? []
        var out: [JSONObject] = []
        for r in rows {
            let text = Self.clean(r["rich_text"])
            guard !text.isEmpty else { continue }
            let title = Self.reSinaTitle.groups(text)?[1] ?? Py.prefix(text, 40)
            out.append(["title": .string(title), "summary": .string(text), "time": r["create_time"] ?? .null,
                        "source": "新浪财经", "url": r["docurl"] ?? .null,
                        "important": .bool(!Py.falsy(r["is_focus"] ?? .null)), "provider": "sina"])
        }
        return out
    }

    /// 合并多路 7x24 快讯，按时间倒序、标题去重。返回 (条目, 失败的来源)。几个来源同时取，谁慢都不拖累别人。
    func marketFlash(limit: Int = 30, sources: [String] = ["cls", "eastmoney"]) async -> ([JSONObject], [String]) {
        var results: [String: Result<[JSONObject], Error>] = [:]
        await withTaskGroup(of: (String, Result<[JSONObject], Error>).self) { group in
            for name in sources {
                group.addTask {
                    do { return (name, .success(try await self.flash(name, limit))) } catch { return (name, .failure(error)) }
                }
            }
            for await (name, result) in group { results[name] = result }
        }
        var items: [JSONObject] = []
        var failed: [String] = []
        for name in sources {
            switch results[name] {
            case let .success(list)?: items += list
            default: failed.append(name)
            }
        }
        if items.isEmpty && !sources.contains("sina") {
            do { items = try await flashSina(limit) } catch { failed.append("sina") }
        }
        var seen = Set<String>()
        var out: [JSONObject] = []
        let ordered = items.enumerated().sorted { a, b in
            let ta = Self.sortTime(a.element), tb = Self.sortTime(b.element)
            return ta != tb ? ta > tb : a.offset < b.offset           // 时间相同的保持原来的先后（和 Python 的 sorted 一样）
        }
        for (_, it) in ordered {
            let key = Py.prefix(Self.stripNonWord(it["title"]?.stringValue ?? ""), 18)
            if seen.contains(key) { continue }
            seen.insert(key)
            out.append(it)
        }
        return (Array(out.prefix(limit)), failed)
    }

    private func flash(_ name: String, _ limit: Int) async throws -> [JSONObject] {
        switch name {
        case "cls": return try await flashCLS(limit)
        case "eastmoney": return try await flashEastmoney(limit)
        default: return try await flashSina(limit)
        }
    }

    static func sortTime(_ item: JSONObject) -> String {
        guard let t = item["time"], !Py.falsy(t) else { return "" }
        return Py.str(t)
    }

    /// re.sub(r"\W+", "", s)：只留下 Python 认为是「单词字符」的（字母、数字、下划线）。
    static func stripNonWord(_ s: String) -> String {
        var out = ""
        for c in s.unicodeScalars where isWordChar(c) { out.unicodeScalars.append(c) }
        return out
    }

    static func isWordChar(_ c: Unicode.Scalar) -> Bool {
        if c == "_" { return true }
        switch c.properties.generalCategory {
        case .uppercaseLetter, .lowercaseLetter, .titlecaseLetter, .modifierLetter, .otherLetter: return true
        default: return c.properties.numericType != nil
        }
    }

    // MARK: - 公告

    /// A 股公司公告（东方财富）。
    func announcements(_ sym: Symbol, limit: Int = 15) async throws -> [JSONObject] {
        guard sym.market == "CN", sym.kind == "stock" else { return [] }
        let data = try await http.getJSON(Self.emNotice, params: [
            ("sr", "-1"), ("page_size", String(min(limit, 50))), ("page_index", "1"), ("ann_type", "A"),
            ("client_source", "web"), ("stock_list", sym.code), ("f_node", "0"), ("s_node", "0")])
        let rows = data["data"]?["list"].flatMap { Py.falsy($0) ? nil : $0 }?.arrayValue ?? []
        var out: [JSONObject] = []
        for r in rows.prefix(limit) {
            let art = r["art_code"] ?? .null
            let columns = r["columns"].flatMap { Py.falsy($0) ? nil : $0 }?.arrayValue ?? []
            let names = columns.compactMap { c -> String? in
                guard let name = c["column_name"], !Py.falsy(name) else { return nil }
                return Py.str(name)
            }
            let notice = r["notice_date"].flatMap { Py.falsy($0) ? nil : Py.str($0) } ?? ""
            out.append(["title": .string(Self.clean(r["title"])), "time": .string(Py.prefix(notice, 10)),
                        "category": .string(names.joined(separator: "、")),
                        "url": Py.falsy(art) ? .null
                            : .string("https://data.eastmoney.com/notices/detail/\(sym.code)/\(Py.str(art)).html")])
        }
        return out
    }

    // MARK: - 正文

    /// 白名单内的链接规范化成 https://主机/路径（去掉查询串和端口）；不在白名单返回 nil。
    static func articleTarget(_ url: String) -> String? {
        guard let parts = PyURL.split(url) else { return nil }
        guard parts.scheme == "http" || parts.scheme == "https", articleHosts.contains(parts.hostname) else { return nil }
        return "https://" + parts.hostname + parts.path
    }

    private static let reBody = RE("<div[^>]+id=\"ContentBody\"[^>]*>(.*?)<div[^>]+class=\"[^\"]*(?:zwothers|em_xuangu|tgl|b-foot)",
                                   [.dotMatchesLineSeparators])
    private static let reBodyFallback = RE("id=\"ContentBody\"[^>]*>(.*)", [.dotMatchesLineSeparators])
    private static let reTitle = RE("<title>(.*?)</title>", [.dotMatchesLineSeparators])
    private static let reScripts = RE("<(script|style)[^>]*>.*?</\\1>", [.dotMatchesLineSeparators])
    private static let reParagraph = RE("<p[^>]*>(.*?)</p>", [.dotMatchesLineSeparators])

    /// 抓取正文页。跳转不交给系统自动跟随：每一跳都要重新过白名单，否则白名单站点上的一个跳转链接
    /// 就能把请求带到任意地址（包括本机和内网）。
    private func fetchArticle(_ start: String) async throws -> FetchedResponse {
        var target = start
        for _ in 0..<4 {
            let resp = try await http.get(target, timeout: 10, allowRedirects: false)
            guard [301, 302, 303, 307, 308].contains(resp.status) else { return resp }
            let location = resp.headers["location"] ?? ""
            guard let next = Self.articleTarget(PyURL.join(target, location)) else {
                throw DataError("这条新闻的链接跳转到了允许范围之外的站点，已停止读取")
            }
            target = next
        }
        throw DataError("这条新闻的链接跳转次数过多，已停止读取")
    }

    /// 读取新闻正文（仅限白名单站点）。
    func readArticle(_ url: String, maxChars: Int = 6000) async throws -> JSONObject {
        guard let target = Self.articleTarget(url) else {
            throw DataError("只能读取东方财富资讯站点（finance.eastmoney.com 等）的新闻正文")
        }
        let resp = try await fetchArticle(target)
        let declared = resp.declaredEncoding
        let page: String
        if declared == nil || declared == "iso-8859-1" {
            // requests 在没写编码时猜编码：先试 UTF-8，不行按 GB18030
            page = String(data: resp.body, encoding: .utf8) ?? FetchedResponse.decode(resp.body, "gb18030")
        } else {
            page = resp.text()
        }
        let title = Self.clean(.string(Self.reTitle.search(page)?[1] ?? "")).components(separatedBy: "_")[0]
        var bodyHTML = Self.reBody.search(page)?[1] ?? ""
        if bodyHTML.isEmpty {
            bodyHTML = Py.prefix(Self.reBodyFallback.search(page)?[1] ?? "", 60000)
        }
        bodyHTML = Self.reScripts.sub("", bodyHTML)
        let paragraphs = Self.reParagraph.findAll(bodyHTML).map { Self.clean($0[0]) }
            .filter { Py.len($0) > 1 && !$0.contains("郑重声明") && !Py.prefix($0, 6).contains("文章来源") }
        let text = paragraphs.joined(separator: "\n")
        guard !text.isEmpty else { throw DataError("没有解析出正文，请直接打开链接查看") }
        return ["title": .string(title), "url": .string(url), "text": .string(Py.prefix(text, maxChars)),
                "truncated": .bool(Py.len(text) > maxChars)]
    }
}

/// Python 的 urllib.parse 里用到的两样：urlsplit（取协议、主机、路径）和 urljoin（拼跳转地址）。
enum PyURL {
    struct Parts {
        let scheme: String
        /// 小写，不带端口
        let hostname: String
        let path: String
    }

    /// 和 urlsplit 一样拆：协议（小写）、主机名（小写、去掉端口和用户名）、路径；畸形地址（如 http://[::1）返回 nil。
    static func split(_ url: String) -> Parts? {
        var rest = Substring(url)
        var scheme = ""
        if let colon = rest.firstIndex(of: ":"), rest[..<colon].range(of: "^[A-Za-z][A-Za-z0-9+.-]*$",
                                                                       options: .regularExpression) != nil {
            scheme = rest[..<colon].lowercased()
            rest = rest[rest.index(after: colon)...]
        }
        var netloc = Substring("")
        if rest.hasPrefix("//") {
            rest = rest.dropFirst(2)
            let end = rest.firstIndex(where: { "/?#".contains($0) }) ?? rest.endIndex
            netloc = rest[..<end]
            rest = rest[end...]
        }
        if netloc.contains("[") != netloc.contains("]") { return nil }      // 方括号不成对：ValueError
        let path = rest.prefix { $0 != "?" && $0 != "#" }
        var host = netloc
        if let at = host.lastIndex(of: "@") { host = host[host.index(after: at)...] }
        if host.hasPrefix("[") {
            guard let end = host.firstIndex(of: "]") else { return nil }
            host = host[host.index(after: host.startIndex)..<end]
        } else if let colon = host.firstIndex(of: ":") {
            host = host[..<colon]
        }
        return Parts(scheme: scheme, hostname: host.lowercased(), path: String(path))
    }

    /// urljoin(base, ref)：ref 是完整地址就用它；// 开头沿用 base 的协议；/ 开头换路径；其他按相对路径。
    static func join(_ base: String, _ ref: String) -> String {
        if ref.isEmpty { return base }
        if ref.range(of: "^[A-Za-z][A-Za-z0-9+.-]*:", options: .regularExpression) != nil { return ref }
        guard let baseURL = URL(string: base) else { return ref }
        if ref.hasPrefix("//") { return (baseURL.scheme ?? "https") + ":" + ref }
        return URL(string: ref, relativeTo: baseURL)?.absoluteString ?? ref
    }
}
