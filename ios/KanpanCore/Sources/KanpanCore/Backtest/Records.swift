import CryptoKit
import Foundation

/// 回测页的实验记录：对应 Python 版 server/quant/records.py（做法和理由在 docs/qpan-records-notes.md）。每次计算的结果都带一段
/// provenance：program（是哪个程序算的：App 的版本号和构建号）、data（用的是哪份行情，每只一份）、tries（这只股票这个策略
/// 到现在试过几组、这只股票上各种策略一共试过几组）、deflated（按组数折算以后的夏普）、lines / notes（给人看的几句）。
///
/// 计算的那一步（Runner、RL）只算不存：在 provenance 里放 data、trials、targets；接口和助手的工具拿到结果以后调 attach
/// 记账、补齐其余几项。固定的说明文字由 Python 版导出在 shared.json 的 records 里，这里只拼带数字的句子。
/// 行情摘要、两种键、矩和折算的数要和 Python 版逐项一样（expected/backtest.json、rl.json、stage2.json、stage3.json 核对）。
enum Records {
    static let shared: JSON = Shared.data["records"] ?? .null
    static let source = shared["source"]?.stringValue ?? "tencent_day"
    static let fingerprintTag = shared["fingerprint_tag"]?.stringValue ?? "kanpan-bars-v1"
    static let kinds = Set(shared["kinds"]?.arrayValue?.compactMap(\.stringValue) ?? [])
    static let rlTitle = shared["rl_title"]?.stringValue ?? "强化学习"
    static let appName = shared["app_name"]?.stringValue ?? KanpanInfo.appName

    static func text(_ key: String) -> String { shared["texts"]?[key]?.stringValue ?? "" }

    // MARK: - 摘要

    /// 整数值的小数写成整数（5.0 和 5 是同一组），和 Python 版的 canon 一样。
    static func canon(_ value: JSON) -> JSON {
        switch value {
        case let .double(x) where x.isFinite && x.rounded() == x && abs(x) < 1e15: return .int(Int(x))
        case let .array(items): return .array(items.map(canon))
        case let .object(object): return .object(JSONObject(object.pairs.map { ($0.key, canon($0.value)) }))
        default: return value
        }
    }

    /// 键排序后的 JSON（json.dumps(sort_keys=True, ensure_ascii=False)）的 sha1 前 16 位。
    static func digest(_ value: JSON) -> String {
        let text = Screen.sortedKeys(canon(value)).serialized(spaced: true)
        return String(Insecure.SHA1.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined().prefix(16))
    }

    static func round12(_ x: Double) -> Double { Double(String(format: "%.12g", x)) ?? x }

    /// 这次用的行情：回测区间 [i0, i1] 里每一根的日期（距 1970-01-01 的天数）、未复权开高低收、成交量、复权因子（12 位有效数字）
    /// 按 float64 小端排好取 SHA-256，前面加上代码和复权办法。
    static func fingerprint(_ prep: Runner.Prepared, i0: Int? = nil, i1: Int? = nil) -> JSON {
        let a = i0 ?? prep.i0, b = i1 ?? prep.i1
        let h = prep.hist
        var hasher = SHA256()
        hasher.update(data: Data("\(fingerprintTag)\n\(prep.sym.canonical)\n\(h.quality)\n".utf8))
        var bytes = Data()
        bytes.reserveCapacity((b - a + 1) * 56)
        func put(_ x: Double) {
            var bits = (x.isFinite ? x + 0.0 : -1.0).bitPattern.littleEndian
            withUnsafeBytes(of: &bits) { bytes.append(contentsOf: $0) }
        }
        func at(_ column: [Double], _ i: Int) -> Double { i < column.count ? column[i] : .nan }   // 缺的列当缺的值算
        for i in a...b {
            put(Double(Day(iso: h.dates[i])?.ordinal ?? 0))
            put(at(h.rawOpen, i)); put(at(h.rawHigh, i)); put(at(h.rawLow, i)); put(at(h.rawClose, i)); put(at(h.volume, i))
            put(round12(at(h.factor, i)))
        }
        hasher.update(data: bytes)
        let hex = hasher.finalize().map { String(format: "%02x", $0) }.joined()
        return ["symbol": .string(prep.sym.canonical), "source": .string(source), "adjust": .string(h.quality),
                "first": .string(h.dates[a]), "last": .string(h.dates[b]), "bars": .int(b - a + 1),
                "digest": .string(String(hex.prefix(16)))]
    }

    // MARK: - 一组

    static func isoDay(_ v: JSON) -> JSON {
        guard let d = (try? Runner.asDate(v)) ?? nil else { return .null }
        return .string(d.iso)
    }

    static func num(_ v: JSON) -> JSON {
        if v.isNull { return .null }
        if case let .string(s) = v, s.isEmpty { return .null }
        return Py.float(v).map(JSON.double) ?? .null
    }

    /// 0 和不填一样：不设（Runner.pctArg）
    static func pct(_ v: JSON) -> JSON {
        if case let .double(x) = num(v), x != 0 { return .double(x) }
        return .null
    }

    /// 一次回测请求里除了策略和参数以外影响结果的设置（请求里写的，没填的就是 null）。
    static func settingsKey(_ spec: BacktestSpec) -> JSONObject {
        ["start": isoDay(spec.start), "end": isoDay(spec.end), "execution": .string(Py.str(spec.execution)),
         "initial_capital": num(spec.initialCapital), "stop_loss_pct": pct(spec.stopLossPct),
         "take_profit_pct": pct(spec.takeProfitPct), "trailing_stop_pct": pct(spec.trailingStopPct),
         "slippage_pct": .double(Py.falsy(spec.slippagePct) ? 0 : Py.float(spec.slippagePct) ?? 0),
         "commission_rate_pct": num(spec.commissionRatePct), "lot_size": num(spec.lotSize),
         "risk_free_pct": .double(Py.float(spec.riskFreePct) ?? 2.0)]
    }

    static func strategyKey(symbol: String, strategy: String, execution: JSON, texts: JSONObject) -> String {
        digest(["symbol": .string(symbol), "strategy": .string(strategy), "execution": execution, "texts": .object(texts)])
    }

    /// 算过的一组。texts：算策略本身的那几个参数（自定义条件的表达式）。
    static func trial(symbol: String, name: String, strategy: String, title: String, texts: JSONObject, params: JSONObject,
                      settings: JSONObject, sharpe: Double?, part: String? = nil, ratio: Double? = nil) -> JSONObject {
        var key: JSONObject = ["symbol": .string(symbol), "strategy": .string(strategy), "params": .object(params)]
        for (k, v) in settings.pairs { key[k] = v }
        key["part"] = part.map(JSON.string) ?? .null
        key["train_ratio"] = ratio.map(JSON.double) ?? .null
        return ["symbol": .string(symbol), "name": .string(name), "strategy": .string(strategy), "title": .string(title),
                "strategy_key": .string(strategyKey(symbol: symbol, strategy: strategy, execution: settings["execution"] ?? .null,
                                                    texts: texts)),
                "try_key": .string(digest(.object(key))),
                "sharpe": sharpe.flatMap { $0.isFinite ? JSON.double($0) : nil } ?? .null]
    }

    /// 每天的超额收益（扣掉无风险利率，和页面上的夏普同一个口径）的矩。
    static func excessMoments(_ equity: [Double], initial: Double, ppy: Int, riskFree: Double) -> Deflate.Moments {
        let full = [initial] + equity
        let daily = riskFree / Double(ppy)
        return Deflate.moments((1..<full.count).map { full[$0] / full[$0 - 1] - 1.0 - daily })
    }

    static func optional(_ x: Double?) -> JSON { x.map(JSON.double) ?? .null }

    /// 要折算夏普的一组：t 是 trial 的结果，label 是给人看的主语（单次回测是空的）。
    static func target(_ t: JSONObject, label: String, equity: [Double], initial: Double, ppy: Int, riskFree: Double) -> JSONObject {
        let m = excessMoments(equity, initial: initial, ppy: ppy, riskFree: riskFree)
        return ["label": .string(label), "symbol": t["symbol"] ?? .null, "try_key": t["try_key"] ?? .null,
                "sharpe": t["sharpe"] ?? .null, "ppy": .int(ppy), "observations": .int(m.observations),
                "per_period": optional(m.perPeriod), "skew": optional(m.skew), "kurtosis": optional(m.kurtosis)]
    }

    // MARK: - 记账

    static func rounded(_ x: Double?, _ digits: Int) -> JSON {
        guard let x, x.isFinite else { return .null }
        return .double(Py.round(x, digits))
    }

    /// 记账、补齐 provenance。iPhone 上没有外部 AI 的只读调用，账总是记的（recorded 为 true）。
    static func attach(_ input: JSONObject, store: Store, program: JSONObject = KanpanInfo.program) throws -> JSONObject {
        var result = input
        var prov = result["provenance"]?.objectValue ?? JSONObject()
        let trials = (prov["trials"]?.arrayValue ?? []).compactMap(\.objectValue)
        let targets = (prov["targets"]?.arrayValue ?? []).compactMap(\.objectValue)
        var order: [String] = []
        var uniq: [String: JSONObject] = [:]
        for t in trials {
            let key = t["try_key"]?.stringValue ?? ""
            if uniq[key] == nil {
                uniq[key] = t
                order.append(key)
            }
        }
        let unique = order.map { uniq[$0]! }
        let known = try store.triesKnown(order)
        if !unique.isEmpty { try store.saveTries(unique) }
        var groupOrder: [String] = []
        var groups: [String: JSONObject] = [:]
        for t in unique {
            let sym = t["symbol"]?.stringValue ?? "", skey = t["strategy_key"]?.stringValue ?? ""
            let id = sym + "\u{0}" + skey
            var g = groups[id] ?? ["symbol": .string(sym), "name": t["name"] ?? "", "strategy": t["strategy"] ?? "",
                                   "title": t["title"] ?? "", "this_run": 0, "added": 0]
            if groups[id] == nil { groupOrder.append(id) }
            g["this_run"] = .int((g["this_run"]?.intValue ?? 0) + 1)
            g["added"] = .int((g["added"]?.intValue ?? 0) + (known.contains(t["try_key"]?.stringValue ?? "") ? 0 : 1))
            groups[id] = g
        }
        var totals: [String: Int] = [:]
        func total(_ sym: String) throws -> Int {
            if let n = totals[sym] { return n }
            let n = try store.triesCount(symbol: sym)
            totals[sym] = n
            return n
        }
        var items: [JSON] = []
        for id in groupOrder {
            var g = groups[id]!
            let parts = id.components(separatedBy: "\u{0}")
            let symbolTotal = try total(parts[0])
            g["same_strategy"] = .int(try store.triesCount(strategyKey: parts[1]))
            g["same_symbol"] = .int(symbolTotal)
            items.append(.object(g))
        }
        var deflated: [JSON] = []
        for tg in targets {
            let sym = tg["symbol"]?.stringValue ?? ""
            let tries = try total(sym)
            let sharpes = try store.triesSharpes(sym)
            let ppy = tg["ppy"]?.intValue ?? 244
            let variance = Deflate.triesVariance(sharpes, ppy: ppy)
            let m = Deflate.Moments(observations: tg["observations"]?.intValue ?? 0, perPeriod: tg["per_period"]?.doubleValue,
                                    skew: tg["skew"]?.doubleValue, kurtosis: tg["kurtosis"]?.doubleValue)
            let ds = Deflate.deflatedSharpe(m, tries: tries, variance: variance)
            deflated.append(["label": tg["label"] ?? "", "symbol": .string(sym), "sharpe": tg["sharpe"] ?? .null,
                             "tries": .int(tries), "sharpes": .int(sharpes.count), "variance": rounded(variance, 10),
                             "probability": rounded(ds.probability, 4), "expected_max": rounded(ds.expectedMax, 6),
                             "observations": .int(m.observations), "per_period": rounded(m.perPeriod, 6),
                             "skew": rounded(m.skew, 4), "kurtosis": rounded(m.kurtosis, 4)])
        }
        prov["trials"] = nil
        prov["targets"] = nil
        prov["program"] = .object(program)
        prov["tries"] = ["recorded": true, "since": try store.triesSince().map(JSON.string) ?? .null, "items": .array(items)]
        prov["deflated"] = .array(deflated)
        prov["lines"] = .array(lines(prov).map(JSON.string))
        prov["notes"] = .array(notes(prov).map(JSON.string))
        result["provenance"] = .object(prov)
        return result
    }

    /// 以前存的结果没有这一段：重新打开时给页面的。
    static func missing() -> JSON { ["missing": true, "lines": [.string(text("missing"))], "notes": []] }

    // MARK: - 几句话

    static func describe(_ p: JSONObject) -> String {
        let version = p["version"]?.stringValue ?? ""
        guard p["source"]?.stringValue == "app" else { return "\(appName) \(version)" }
        var head = "\(appName) iPhone 版"
        if let app = p["app_version"]?.stringValue, !app.isEmpty {
            head += " \(app)"
            if let build = p["build"]?.stringValue, !build.isEmpty { head += "（构建 \(build)）" }
        }
        return version.isEmpty ? head : "\(head)，后端版本 \(version)"
    }

    static func percent(_ p: JSON?) -> String {
        guard let p = p?.doubleValue else { return text("no_deflate") }
        return String(format: "%.0f%%", p * 100)
    }

    static func sharpeText(_ s: JSON?) -> String {
        guard let s = s?.doubleValue else { return "夏普没算出来" }
        return "夏普 " + String(format: "%.2f", s)
    }

    static func dataText(_ d: JSON) -> String {
        let sourceName = shared["source_names"]?[Py.str(d["source"] ?? "")]?.stringValue ?? Py.str(d["source"] ?? "")
        let adjust = Py.str(d["adjust"] ?? "")
        let adjustName = shared["adjust_names"]?[adjust]?.stringValue ?? adjust
        return "\(Py.str(d["symbol"] ?? ""))，\(sourceName)（\(adjustName)），\(Py.str(d["first"] ?? "")) ~ \(Py.str(d["last"] ?? ""))，"
            + "\(d["bars"]?.intValue ?? 0) 根，摘要 \(Py.str(d["digest"] ?? ""))"
    }

    /// 这次结果的几句（程序、行情、试过几组、折算夏普），照 Python 版的 lines 拼。
    static func lines(_ prov: JSONObject) -> [String] {
        var out = ["程序：" + describe(prov["program"]?.objectValue ?? JSONObject())]
        let data = prov["data"]?.arrayValue ?? []
        if !data.isEmpty { out.append("行情：" + data.map(dataText).joined(separator: "；")) }
        var symbols: [String] = []
        var bySymbol: [String: [JSON]] = [:]
        for it in prov["tries"]?["items"]?.arrayValue ?? [] {
            let sym = Py.str(it["symbol"] ?? "")
            if bySymbol[sym] == nil { symbols.append(sym) }
            bySymbol[sym, default: []].append(it)
        }
        for sym in symbols {
            let group = bySymbol[sym]!
            let added = group.reduce(0) { $0 + ($1["added"]?.intValue ?? 0) }
            let tail = added > 0 ? "这次新添了 \(added) 组" : "这次算的以前都算过，没有新添"
            let first = group[0]
            let total = first["same_symbol"]?.intValue ?? 0
            if group.count == 1 {
                out.append("试过几组：\(Py.str(first["name"] ?? ""))的「\(Py.str(first["title"] ?? ""))」到现在试过 "
                           + "\(first["same_strategy"]?.intValue ?? 0) 组，这只股票上各种策略一共试过 \(total) 组（\(tail)）")
            } else {
                let each = group.map { "「\(Py.str($0["title"] ?? ""))」\($0["same_strategy"]?.intValue ?? 0) 组" }.joined(separator: "、")
                out.append("试过几组：\(Py.str(first["name"] ?? ""))上各种策略一共试过 \(total) 组；这次的几个策略各自到现在试过：\(each)（\(tail)）")
            }
        }
        let deflated = prov["deflated"]?.arrayValue ?? []
        if deflated.count == 1 {
            let ds = deflated[0]
            let label = Py.str(ds["label"] ?? "")
            if ds["probability"]?.doubleValue == nil {
                out.append("折算夏普：\(label)\(sharpeText(ds["sharpe"]))，\(text("no_deflate"))")
            } else {
                out.append("折算夏普：\(label)\(sharpeText(ds["sharpe"]))，按这只股票上试过的 \(ds["tries"]?.intValue ?? 0) 组折算以后，"
                           + "真实夏普大于 0 的概率 \(percent(ds["probability"]))")
            }
        } else if !deflated.isEmpty {
            out.append("折算夏普（按各自那只股票上试过的组数折算以后，真实夏普大于 0 的概率）："
                       + deflated.map { "\(Py.str($0["label"] ?? "")) \(percent($0["probability"]))" }.joined(separator: "、"))
        }
        return out
    }

    static func notes(_ prov: JSONObject) -> [String] {
        let tries = prov["tries"]
        let since: String
        if let day = tries?["since"]?.stringValue {
            since = text("since").replacingOccurrences(of: "{since}", with: day)
        } else {
            since = text("since_none")
        }
        var out = [text("data"), text("tries") + since, text("deflate")]
        if tries?["recorded"]?.boolValue == false { out.append(text("readonly")) }
        return out
    }

    /// 给大模型看的那一小段：试过几组、折算夏普、记没记账（不带程序和行情的细节）。
    static func brief(_ result: JSONObject) -> JSONObject {
        let prov = result["provenance"]
        let pick = { (value: JSON, keys: [String]) -> JSON in .object(JSONObject(keys.map { ($0, value[$0] ?? .null) })) }
        var out: JSONObject = [
            "tries": .array((prov?["tries"]?["items"]?.arrayValue ?? []).map {
                pick($0, ["symbol", "strategy", "same_strategy", "same_symbol", "added"]) }),
            "deflated_sharpe": .array((prov?["deflated"]?.arrayValue ?? []).map {
                pick($0, ["label", "symbol", "sharpe", "tries", "probability"]) }),
            "recorded": .bool(prov?["tries"]?["recorded"]?.boolValue ?? false),
        ]
        if out["recorded"]?.boolValue != true { out["note"] = .string(text("readonly")) }
        return out
    }
}
