import Foundation

/// 填写的内容不合要求；message 可直接展示给用户。
public struct ProfileError: Error, CustomStringConvertible {
    public let message: String
    init(_ message: String) { self.message = message }
    public var description: String { message }
}

/// 一家 AI 服务的预设：接口地址、建议的模型、这一家的特殊要求。数据来自共用数据表（Python 版 aiprofile.PRESETS 导出），
/// 2026-11-22 对照各家官方文档核对。
public struct AIPreset {
    public let id: String
    public let name: String
    /// anthropic / openai；空表示由用户选（「其他服务」）
    public let format: String
    public let baseURL: String
    public let models: [String]
    public let note: String
    /// 这一家的请求里要额外带上的参数
    public let extra: JSONObject
    /// 思考内容是否随历史原样带回
    public let echoReasoning: Bool
    /// 读取模型列表时和标准做法不一样的地方：url、query、paged、strip、note
    public let listing: JSONObject

    init(_ j: JSON) {
        id = j["id"]?.stringValue ?? ""
        name = j["name"]?.stringValue ?? ""
        format = j["format"]?.stringValue ?? ""
        baseURL = j["base_url"]?.stringValue ?? ""
        models = j["models"]?.arrayValue?.compactMap(\.stringValue) ?? []
        note = j["note"]?.stringValue ?? ""
        extra = j["extra"]?.objectValue ?? JSONObject()
        echoReasoning = j["echo_reasoning"]?.boolValue ?? true
        listing = j["listing"]?.objectValue ?? JSONObject()
    }

    /// 给网页看的（不含特殊要求）
    var publicJSON: JSON {
        ["id": .string(id), "name": .string(name), "format": .string(format), "base_url": .string(baseURL),
         "models": .array(models.map(JSON.string)), "note": .string(note)]
    }
}

/// 用户在设置页里接入的「自己的 API」。对应 Python 版 stockagent/aiprofile.py：校验规则、提示文字、
/// 保存的文件（数据目录下的 ai_api.json，仅本人可读写）都一样，覆盖安装后原来的设置接着用。
public enum AIProfiles {
    static let shared = Shared.data["ai"] ?? .null
    public static let presets: [AIPreset] = (shared["presets"]?.arrayValue ?? []).map(AIPreset.init)
    /// Anthropic 官方接口的主机（测试里临时换成模拟服务的地址）
    nonisolated(unsafe) static var anthropicHost = shared["anthropic_host"]?.stringValue ?? "api.anthropic.com"
    static let maxURL = shared["limits"]?["url"]?.intValue ?? 300
    static let maxModel = shared["limits"]?["model"]?.intValue ?? 120
    static let maxKey = shared["limits"]?["key"]?.intValue ?? 2000
    static let formats = ["anthropic", "openai"]
    static let other = "other"
    public static let fileName = "ai_api.json"

    static func preset(_ id: String) -> AIPreset? { presets.first { $0.id == id } }

    /// 用户常把完整的请求地址贴进来；这些结尾由程序自己拼，先去掉
    static let endpointSuffixes = ["openai": ["/chat/completions"], "anthropic": ["/v1/messages", "/messages", "/v1"]]

    /// 本机或局域网里的主机：只有这类地址允许用 http://，也允许不填密钥（本地模型服务通常不需要）。
    public static func isLocalHost(_ raw: String) -> Bool {
        var host = raw.trimmingCharacters(in: CharacterSet(charactersIn: "[]")).lowercased()
        while host.hasSuffix(".") { host.removeLast() }
        if host.isEmpty { return false }
        if host == "localhost" || (!host.contains(".") && !host.contains(":")) { return true }   // 不带点的主机名只在本地网络里能解析
        for suffix in [".localhost", ".local", ".lan", ".internal", ".home.arpa"] where host.hasSuffix(suffix) { return true }
        guard let ip = IPAddress(host) else { return false }
        return ip.isLoopback || ip.isPrivate || ip.isLinkLocal
    }

    static let badFormat = "接口地址的格式不对，请照服务商文档里的 Base URL 填写。"

    /// 把用户填的接口地址整理成 scheme://host[:port][/path]，不合要求时抛 ProfileError。
    public static func normalizeBaseURL(_ raw: String, _ format: String) throws -> String {
        var text = Py.strip(raw)
        if text.isEmpty { return "" }
        if Py.len(text) > maxURL || text.unicodeScalars.contains(where: { Py.isSpace($0) || $0.value < 32 }) {
            throw ProfileError(badFormat)
        }
        if !text.contains("://") { text = "https://" + text }
        let parts: URLParts, port: Int?
        do {
            parts = try URLParts(text)
            port = try parts.port()
        } catch {
            throw ProfileError(badFormat)
        }
        let host = parts.hostname
        if !["http", "https"].contains(parts.scheme) || host.isEmpty {
            throw ProfileError("接口地址要以 https:// 开头，例如 https://api.deepseek.com")
        }
        if parts.hasUserInfo { throw ProfileError("接口地址里不要带用户名或密码，密钥请填在 API Key 一栏。") }
        if !parts.query.isEmpty || !parts.fragment.isEmpty { throw ProfileError("接口地址不要带 ? 或 # 后面的内容。") }
        if parts.scheme == "http" && !isLocalHost(host) {
            throw ProfileError("这个地址要用 https://。只有本机或局域网里的服务可以用 http://，否则密钥会以明文在网络上传输。")
        }
        var path = parts.path
        while path.hasSuffix("/") { path.removeLast() }
        for suffix in endpointSuffixes[format] ?? [] where path.lowercased().hasSuffix(suffix) {
            path = String(path.dropLast(suffix.count))
            while path.hasSuffix("/") { path.removeLast() }
            break
        }
        var netloc = host.contains(":") ? "[\(host)]" : host
        if let port { netloc += ":\(port)" }
        return "\(parts.scheme)://\(netloc)\(path)"
    }

    /// (协议, 主机, 端口)：判断「是不是同一个地址」用。
    static func origin(_ url: String) -> (String, String, Int) {
        guard let parts = try? URLParts(url) else { return ("", "", 0) }
        let port = (try? parts.port()) ?? nil
        return (parts.scheme, parts.hostname, port ?? (parts.scheme == "https" ? 443 : 80))
    }

    static func cleanToken(_ value: String, _ label: String, _ limit: Int) throws -> String {
        let text = Py.strip(value)
        if Py.len(text) > limit || text.unicodeScalars.contains(where: { Py.isSpace($0) || $0.value < 32 }) {
            throw ProfileError("\(label)里不能有空格或换行，请检查是否多复制了内容。")
        }
        return text
    }

    /// 校验用户提交的内容并组装成配置。密钥留空表示沿用已保存的那一个——但仅限接口地址没换的情况。
    /// format 只对「其他服务」有意义；needModel 为假用在「读取模型列表」上，其余规则（尤其是密钥的几条）完全一样。
    public static func build(provider: String, baseURL: String, model: String, apiKey: String, current: AIProfile? = nil,
                             format: String = "", needModel: Bool = true) throws -> AIProfile {
        guard let preset = preset(Py.strip(provider)) else { throw ProfileError("请先选择要接入的服务。") }
        let fmt = preset.format.isEmpty ? (format.isEmpty ? "openai" : Py.strip(format)) : preset.format
        if !formats.contains(fmt) { throw ProfileError("接口格式只能选 OpenAI 兼容或 Anthropic。") }
        var url = try normalizeBaseURL(baseURL, fmt)
        if url.isEmpty { url = preset.baseURL }
        if url.isEmpty { throw ProfileError("请填写接口地址（服务商文档里的 Base URL）。") }
        let name = try cleanToken(model, "模型名称", maxModel)
        if name.isEmpty && needModel { throw ProfileError("请填写模型名称。") }
        var key = try cleanToken(apiKey, "API Key ", maxKey)
        if key.isEmpty {
            let local = isLocalHost(origin(url).1)
            if let current, !current.apiKey.isEmpty, origin(current.baseURL) == origin(url) {
                key = current.apiKey
            } else if let current, !current.apiKey.isEmpty, !local {
                throw ProfileError("换了接口地址，需要重新填写 API Key：已保存的密钥只会发给原来的地址。")
            } else if !local {
                throw ProfileError("请填写 API Key。")
            }
        }
        return AIProfile(provider: preset.id, format: fmt, baseURL: url, model: name, apiKey: key)
    }

    static func presetsPublic() -> JSON { .array(presets.map(\.publicJSON)) }
}

/// 当前接入的 API。
public struct AIProfile: Equatable {
    public let provider: String
    public let format: String
    public let baseURL: String
    public let model: String
    public let apiKey: String
    public var savedAt = 0.0

    public init(provider: String, format: String, baseURL: String, model: String, apiKey: String, savedAt: Double = 0) {
        self.provider = provider
        self.format = format
        self.baseURL = baseURL
        self.model = model
        self.apiKey = apiKey
        self.savedAt = savedAt
    }

    /// 认不出的（旧版本存的）都当作「其他」
    var preset: AIPreset { AIProfiles.preset(provider) ?? AIProfiles.preset(AIProfiles.other)! }
    var providerName: String { preset.name }
    var host: String { AIProfiles.origin(baseURL).1 }
    var isAnthropicOfficial: Bool { host == AIProfiles.anthropicHost }

    /// 换了接口格式、地址或模型，之前攒下的模型上下文就不能原样接着用了（密钥轮换不算）。
    var fingerprint: String { "\(format)|\(baseURL)|\(model)" }

    /// 给网页看的信息：没有密钥本身，只有末四位用来辨认。
    var publicJSON: JSON {
        let hint = Py.len(apiKey) >= 12 ? "····" + String(apiKey.suffix(4)) : (apiKey.isEmpty ? "未填写" : "已保存")
        return ["provider": .string(preset.id), "provider_name": .string(providerName), "format": .string(format),
                "base_url": .string(baseURL), "model": .string(model), "key_hint": .string(hint), "saved_at": .double(savedAt)]
    }

    func with(savedAt: Double) -> AIProfile {
        AIProfile(provider: provider, format: format, baseURL: baseURL, model: model, apiKey: apiKey, savedAt: savedAt)
    }

    /// 文件里的写法（和 Python 版 asdict 的字段一样）
    var fileJSON: JSON {
        ["provider": .string(provider), "format": .string(format), "base_url": .string(baseURL), "model": .string(model),
         "api_key": .string(apiKey), "saved_at": .double(savedAt)]
    }
}

/// 当前接入的 API（最多一个），存在数据目录的 ai_api.json。读取有内存缓存；保存是「写临时文件再改名」，
/// 不会留下写了一半的文件，权限是仅本人可读写。
public final class AIProfileStore {
    public let url: URL
    private let lock = NSLock()
    private var loaded = false
    private var profile: AIProfile?

    public init(directory: URL) {
        url = directory.appendingPathComponent(AIProfiles.fileName)
    }

    private func read() -> AIProfile? {
        guard let data = try? Data(contentsOf: url), let raw = try? JSON.parse(String(decoding: data, as: UTF8.self)),
              let obj = raw.objectValue else { return nil }      // 没有文件，或文件被改坏了：都当作没有接入
        guard let provider = obj["provider"], let format = obj["format"], let base = obj["base_url"], let model = obj["model"]
        else { return nil }
        let key = obj["api_key"].map { Py.falsy($0) ? "" : Py.str($0) } ?? ""
        var saved = 0.0
        if let s = obj["saved_at"], !Py.falsy(s) {
            guard let v = Py.float(s) else { return nil }
            saved = v
        }
        let profile = AIProfile(provider: Py.str(provider), format: Py.str(format), baseURL: Py.str(base), model: Py.str(model),
                                apiKey: key, savedAt: saved)
        if !AIProfiles.formats.contains(profile.format) || profile.baseURL.isEmpty || profile.model.isEmpty { return nil }
        return profile
    }

    public func get() -> AIProfile? {
        lock.lock()
        defer { lock.unlock() }
        if !loaded {
            profile = read()
            loaded = true
        }
        return profile
    }

    @discardableResult
    public func save(_ new: AIProfile) throws -> AIProfile {
        let stamped = new.with(savedAt: Date().timeIntervalSince1970)
        lock.lock()
        defer { lock.unlock() }
        let dir = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let tmp = dir.appendingPathComponent(url.lastPathComponent + ".tmp")
        let text = stamped.fileJSON.serialized(spaced: true) + "\n"
        let fd = open(tmp.path, O_WRONLY | O_CREAT | O_TRUNC, 0o600)
        guard fd >= 0 else { throw ProfileError("保存 AI 接口设置失败：无法写入 \(tmp.path)") }
        let bytes = Array(text.utf8)
        let written = bytes.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
        fchmod(fd, 0o600)                   // 临时文件若早已存在，创建时给的权限不会生效
        close(fd)
        guard written == bytes.count, rename(tmp.path, url.path) == 0 else {
            throw ProfileError("保存 AI 接口设置失败：无法写入 \(url.path)")
        }
        profile = stamped
        loaded = true
        return stamped
    }

    @discardableResult
    public func clear() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        let existed = FileManager.default.fileExists(atPath: url.path)
        try? FileManager.default.removeItem(at: url)
        profile = nil
        loaded = true
        return existed
    }
}

// MARK: - 和 Python 一样拆网址、认 IP 地址

/// Python 的 urllib.parse.urlsplit 的同款（只做这里用得到的部分，出错的情形和它一样）。
struct URLParts {
    let scheme: String
    let netloc: String
    let path: String
    let query: String
    let fragment: String

    struct Invalid: Error {}

    init(_ text: String) throws {
        var url = Substring(text)
        var scheme = ""
        if let colon = url.firstIndex(of: ":"), colon > url.startIndex, let first = url.first, first.isASCII, first.isLetter,
           url[..<colon].allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || "+-.".contains($0)) }) {
            scheme = url[..<colon].lowercased()
            url = url[url.index(after: colon)...]
        }
        var netloc = ""
        if url.hasPrefix("//") {
            let rest = url.dropFirst(2)
            let end = rest.firstIndex(where: { "/?#".contains($0) }) ?? rest.endIndex
            netloc = String(rest[..<end])
            url = rest[end...]
            let open = netloc.contains("["), close = netloc.contains("]")
            if open != close { throw Invalid() }
            if open {
                let inner = netloc.split(separator: "[", maxSplits: 1, omittingEmptySubsequences: false)[1]
                    .split(separator: "]", maxSplits: 1, omittingEmptySubsequences: false)[0]
                if inner.hasPrefix("v") {
                    if inner.range(of: "^v[a-fA-F0-9]+\\..+$", options: .regularExpression) == nil { throw Invalid() }
                } else {
                    guard let ip = IPAddress(String(inner)), ip.isV6 else { throw Invalid() }
                }
            }
        }
        var fragment = ""
        if let hash = url.firstIndex(of: "#") {
            fragment = String(url[url.index(after: hash)...])
            url = url[..<hash]
        }
        var query = ""
        if let q = url.firstIndex(of: "?") {
            query = String(url[url.index(after: q)...])
            url = url[..<q]
        }
        self.scheme = scheme
        self.netloc = netloc
        path = String(url)
        self.query = query
        self.fragment = fragment
    }

    var hasUserInfo: Bool {
        guard netloc.contains("@") else { return false }
        let info = netloc[..<netloc.lastIndex(of: "@")!]
        let parts = info.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false)
        return !parts[0].isEmpty || (parts.count > 1 && !parts[1].isEmpty)
    }

    private var hostinfo: (host: String, port: String?) {
        let info = netloc.contains("@") ? String(netloc[netloc.index(after: netloc.lastIndex(of: "@")!)...]) : netloc
        var host: String, port: String
        if let open = info.firstIndex(of: "[") {
            let bracketed = info[info.index(after: open)...]
            if let close = bracketed.firstIndex(of: "]") {
                host = String(bracketed[..<close])
                let after = bracketed[bracketed.index(after: close)...]
                port = after.firstIndex(of: ":").map { String(after[after.index(after: $0)...]) } ?? ""
            } else {
                host = String(bracketed)
                port = ""
            }
        } else if let colon = info.firstIndex(of: ":") {
            host = String(info[..<colon])
            port = String(info[info.index(after: colon)...])
        } else {
            host = info
            port = ""
        }
        return (host, port.isEmpty ? nil : port)
    }

    /// 主机名（小写）；没有时是空串
    var hostname: String { hostinfo.host.lowercased() }

    /// 端口；写了但不是 0~65535 的整数时抛错（和 Python 的 SplitResult.port 一样）
    func port() throws -> Int? {
        guard let text = hostinfo.port else { return nil }
        guard text.allSatisfy({ $0.isASCII && $0.isNumber }), let value = Int(text), value <= 65535 else { throw Invalid() }
        return value
    }
}

/// IP 地址和它属于哪一类（Python 3.13 ipaddress 模块的 is_loopback / is_private / is_link_local）。
struct IPAddress {
    let bytes: [UInt8]
    var isV6: Bool { bytes.count == 16 }

    init?(_ text: String) {
        if text.contains(":") {
            let address = text.split(separator: "%", maxSplits: 1).first.map(String.init) ?? text   // 去掉作用域（fe80::1%en0）
            var raw = in6_addr()
            guard inet_pton(AF_INET6, address, &raw) == 1 else { return nil }
            bytes = withUnsafeBytes(of: raw) { Array($0) }
        } else {
            // 只认四段十进制，每段 0~255，不许有前导零（和 Python 一样）
            let parts = text.split(separator: ".", omittingEmptySubsequences: false)
            guard parts.count == 4 else { return nil }
            var out: [UInt8] = []
            for p in parts {
                guard !p.isEmpty, p.count <= 3, p.allSatisfy({ $0.isASCII && $0.isNumber }), let v = Int(p), v <= 255,
                      !(p.count > 1 && p.hasPrefix("0")) else { return nil }
                out.append(UInt8(v))
            }
            bytes = out
        }
    }

    private init(bytes: [UInt8]) { self.bytes = bytes }

    private func inNet(_ net: [UInt8], _ prefix: Int) -> Bool {
        guard net.count == bytes.count else { return false }
        var bits = prefix
        for i in 0..<bytes.count where bits > 0 {
            let take = min(8, bits)
            let mask = UInt8(truncatingIfNeeded: 0xFF << (8 - take))
            if bytes[i] & mask != net[i] & mask { return false }
            bits -= take
        }
        return true
    }

    private static func v4(_ a: UInt8, _ b: UInt8, _ c: UInt8, _ d: UInt8) -> [UInt8] { [a, b, c, d] }

    private static func v6(_ groups: [UInt16]) -> [UInt8] {
        var out: [UInt8] = []
        for g in groups + [UInt16](repeating: 0, count: 8 - groups.count) { out += [UInt8(g >> 8), UInt8(g & 0xFF)] }
        return out
    }

    /// ::ffff:a.b.c.d 里的 IPv4 地址
    private var mappedV4: IPAddress? {
        guard isV6, bytes[0..<10].allSatisfy({ $0 == 0 }), bytes[10] == 0xFF, bytes[11] == 0xFF else { return nil }
        return IPAddress(bytes: Array(bytes[12..<16]))
    }

    var isLoopback: Bool {
        if !isV6 { return bytes[0] == 127 }
        if let v4 = mappedV4 { return v4.isLoopback }
        return bytes == IPAddress.v6([0, 0, 0, 0, 0, 0, 0, 1])
    }

    var isLinkLocal: Bool {
        if !isV6 { return inNet(IPAddress.v4(169, 254, 0, 0), 16) }
        if let v4 = mappedV4 { return v4.isLinkLocal }
        return inNet(IPAddress.v6([0xFE80]), 10)
    }

    var isPrivate: Bool {
        if !isV6 {
            let nets: [([UInt8], Int)] = [
                (IPAddress.v4(0, 0, 0, 0), 8), (IPAddress.v4(10, 0, 0, 0), 8), (IPAddress.v4(127, 0, 0, 0), 8),
                (IPAddress.v4(169, 254, 0, 0), 16), (IPAddress.v4(172, 16, 0, 0), 12), (IPAddress.v4(192, 0, 0, 0), 24),
                (IPAddress.v4(192, 0, 0, 170), 31), (IPAddress.v4(192, 0, 2, 0), 24), (IPAddress.v4(192, 168, 0, 0), 16),
                (IPAddress.v4(198, 18, 0, 0), 15), (IPAddress.v4(198, 51, 100, 0), 24), (IPAddress.v4(203, 0, 113, 0), 24),
                (IPAddress.v4(240, 0, 0, 0), 4), (IPAddress.v4(255, 255, 255, 255), 32),
            ]
            let exceptions: [([UInt8], Int)] = [(IPAddress.v4(192, 0, 0, 9), 32), (IPAddress.v4(192, 0, 0, 10), 32)]
            return nets.contains { inNet($0.0, $0.1) } && !exceptions.contains { inNet($0.0, $0.1) }
        }
        if let v4 = mappedV4 { return v4.isPrivate }
        let nets: [([UInt16], Int)] = [
            ([0, 0, 0, 0, 0, 0, 0, 1], 128), ([], 128), ([0, 0, 0, 0, 0, 0xFFFF], 96), ([0x64, 0xFF9B, 1], 48),
            ([0x100], 64), ([0x2001], 23), ([0x2001, 0xDB8], 32), ([0x2002], 16), ([0x3FFF], 20), ([0xFC00], 7),
            ([0xFE80], 10),
        ]
        let exceptions: [([UInt16], Int)] = [
            ([0x2001, 1, 0, 0, 0, 0, 0, 1], 128), ([0x2001, 1, 0, 0, 0, 0, 0, 2], 128), ([0x2001, 3], 32),
            ([0x2001, 4, 0x112], 48), ([0x2001, 0x20], 28), ([0x2001, 0x30], 28),
        ]
        return nets.contains { inNet(IPAddress.v6($0.0), $0.1) } && !exceptions.contains { inNet(IPAddress.v6($0.0), $0.1) }
    }
}
