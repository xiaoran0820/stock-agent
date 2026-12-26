import Foundation
import SQLite3

/// 本地存储（SQLite）：自选股、对话记录、回测结果、选股记录。对应 Python 版 stockagent/store.py：
/// 同一个文件名（stockagent.db）、同样的表结构，覆盖安装 Python 版之后原来的数据接着用。单用户应用，一把锁足够。
public final class Store {
    static let schema = """
        CREATE TABLE IF NOT EXISTS watchlist (
            symbol TEXT PRIMARY KEY, name TEXT NOT NULL, market TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'stock',
            added_at REAL NOT NULL, position INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS artifacts (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, created_at REAL NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
            session_id TEXT, session_state TEXT NOT NULL DEFAULT 'none');
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, role TEXT NOT NULL,
            kind TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
        CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS brain_state (conversation_id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS screen_runs (
            id TEXT PRIMARY KEY, created_at REAL NOT NULL, title TEXT NOT NULL, universe TEXT NOT NULL,
            preset TEXT, matched INTEGER NOT NULL, shown INTEGER NOT NULL, payload TEXT NOT NULL, key TEXT);
        CREATE INDEX IF NOT EXISTS idx_screen_runs_time ON screen_runs(created_at);
        CREATE TABLE IF NOT EXISTS backtest_tries (
            try_key TEXT PRIMARY KEY, strategy_key TEXT NOT NULL, symbol TEXT NOT NULL, strategy TEXT NOT NULL,
            sharpe REAL, first_at REAL NOT NULL, last_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_backtest_tries_strategy ON backtest_tries(strategy_key);
        CREATE INDEX IF NOT EXISTS idx_backtest_tries_symbol ON backtest_tries(symbol);
        """

    public static let maxArtifacts = 400
    /// 选股记录单独一张表、单独的上限：要隔几周几个月回头看，不能被回测结果挤掉
    public static let maxScreenRuns = 500
    // 回测页「试过几组」的账（Records.swift）也单独一张表、不设上限：结果被挤掉了，试过的组数不能跟着少
    public static let defaultWatchlist: [(String, String, String, String)] = [
        ("000300.SH", "沪深300", "CN", "index"), ("600519.SH", "贵州茅台", "CN", "stock"),
        ("300750.SZ", "宁德时代", "CN", "stock"), ("00700.HK", "腾讯控股", "HK", "stock"),
        ("AAPL.US", "苹果", "US", "stock"), ("NVDA.US", "英伟达", "US", "stock"),
    ]

    public let path: String
    private var db: OpaquePointer?
    let lock = NSRecursiveLock()

    public struct StoreError: Error, CustomStringConvertible {
        public let message: String
        public var description: String { message }
    }

    /// 打开（没有就建）数据库。path 为 ":memory:" 时只在内存里。
    public init(path: String) throws {
        self.path = path
        if path != ":memory:" {
            try FileManager.default.createDirectory(at: URL(fileURLWithPath: path).deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
        }
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX, nil) == SQLITE_OK
        else {
            let message = db.map { String(cString: sqlite3_errmsg($0)) } ?? "无法打开"
            sqlite3_close(db)
            throw StoreError(message: "打不开数据库 \(path)：\(message)")
        }
        sqlite3_busy_timeout(db, 5000)
        try exec("PRAGMA journal_mode=WAL")
        try exec(Self.schema)
        let columns = try all("PRAGMA table_info(screen_runs)").compactMap { row -> String? in
            if case let .text(name)? = row["name"] { return name }
            return nil
        }
        if !columns.contains("key") {          // Python 版第一版的选股记录表没有 key（同一天同样的选股只留一条）
            try exec("ALTER TABLE screen_runs ADD COLUMN key TEXT")
        }
        try exec("CREATE INDEX IF NOT EXISTS idx_screen_runs_key ON screen_runs(key)")
        if getKV("watchlist_seeded") == nil {
            let now = Date().timeIntervalSince1970
            for (i, (sym, name, market, kind)) in Self.defaultWatchlist.enumerated() {
                try run("INSERT OR IGNORE INTO watchlist VALUES (?,?,?,?,?,?)",
                        [.text(sym), .text(name), .text(market), .text(kind), .real(now), .int(i)])
            }
            setKV("watchlist_seeded", "1")
        }
    }

    deinit { sqlite3_close(db) }

    // MARK: - 底层

    public enum Value: Equatable {
        case null
        case int(Int)
        case real(Double)
        case text(String)
    }

    private func exec(_ sql: String) throws {
        lock.lock()
        defer { lock.unlock() }
        var error: UnsafeMutablePointer<CChar>?
        if sqlite3_exec(db, sql, nil, nil, &error) != SQLITE_OK {
            let message = error.map { String(cString: $0) } ?? "未知错误"
            sqlite3_free(error)
            throw StoreError(message: message)
        }
    }

    private func prepare(_ sql: String, _ args: [Value]) throws -> OpaquePointer? {
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else {
            throw StoreError(message: String(cString: sqlite3_errmsg(db)))
        }
        let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        for (i, arg) in args.enumerated() {
            let index = Int32(i + 1)
            switch arg {
            case .null: sqlite3_bind_null(stmt, index)
            case let .int(v): sqlite3_bind_int64(stmt, index, Int64(v))
            case let .real(v): sqlite3_bind_double(stmt, index, v)
            case let .text(v): sqlite3_bind_text(stmt, index, v, -1, transient)
            }
        }
        return stmt
    }

    /// 执行一条改数据的语句，返回受影响的行数。
    @discardableResult
    func run(_ sql: String, _ args: [Value] = []) throws -> Int {
        lock.lock()
        defer { lock.unlock() }
        let stmt = try prepare(sql, args)
        defer { sqlite3_finalize(stmt) }
        let rc = sqlite3_step(stmt)
        guard rc == SQLITE_DONE || rc == SQLITE_ROW else { throw StoreError(message: String(cString: sqlite3_errmsg(db))) }
        return Int(sqlite3_changes(db))
    }

    /// 查询，每行是 列名 -> 值（和 Python 的 sqlite3.Row 转成 dict 一样）。
    func all(_ sql: String, _ args: [Value] = []) throws -> [[String: Value]] {
        lock.lock()
        defer { lock.unlock() }
        let stmt = try prepare(sql, args)
        defer { sqlite3_finalize(stmt) }
        var rows: [[String: Value]] = []
        while true {
            let rc = sqlite3_step(stmt)
            if rc == SQLITE_DONE { break }
            guard rc == SQLITE_ROW else { throw StoreError(message: String(cString: sqlite3_errmsg(db))) }
            var row: [String: Value] = [:]
            for c in 0..<sqlite3_column_count(stmt) {
                let name = String(cString: sqlite3_column_name(stmt, c))
                switch sqlite3_column_type(stmt, c) {
                case SQLITE_INTEGER: row[name] = .int(Int(sqlite3_column_int64(stmt, c)))
                case SQLITE_FLOAT: row[name] = .real(sqlite3_column_double(stmt, c))
                case SQLITE_TEXT: row[name] = .text(String(cString: sqlite3_column_text(stmt, c)))
                default: row[name] = .null
                }
            }
            rows.append(row)
        }
        return rows
    }

    func one(_ sql: String, _ args: [Value] = []) throws -> [String: Value]? { try all(sql, args).first }

    /// 刚插入的那一行的编号（调用方要和插入语句在同一把锁里）
    func lastInsertID() -> Int {
        lock.lock()
        defer { lock.unlock() }
        return Int(sqlite3_last_insert_rowid(db))
    }

    /// 把一行变成 JSON 对象（按给定的列顺序）。
    static func json(_ row: [String: Value], _ columns: [String]) -> JSONObject {
        var out = JSONObject()
        for c in columns {
            switch row[c] ?? .null {
            case .null: out[c] = .null
            case let .int(v): out[c] = .int(v)
            case let .real(v): out[c] = .double(v)
            case let .text(v): out[c] = .string(v)
            }
        }
        return out
    }

    // MARK: - kv

    public func getKV(_ key: String) -> String? {
        guard let row = try? one("SELECT value FROM kv WHERE key=?", [.text(key)]), case let .text(v)? = row["value"] else {
            return nil
        }
        return v
    }

    public func setKV(_ key: String, _ value: String) {
        _ = try? run("INSERT INTO kv(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     [.text(key), .text(value)])
    }

    // MARK: - 自选股

    public func watchlist() throws -> [JSONObject] {
        try all("SELECT symbol, name, market, kind FROM watchlist ORDER BY position, added_at").map {
            Self.json($0, ["symbol", "name", "market", "kind"])
        }
    }

    @discardableResult
    public func watchlistAdd(symbol: String, name: String, market: String, kind: String = "stock") throws -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if try one("SELECT 1 AS x FROM watchlist WHERE symbol=?", [.text(symbol)]) != nil { return false }
        let row = try one("SELECT COALESCE(MAX(position), -1) + 1 AS p FROM watchlist")
        var position = 0
        if case let .int(p)? = row?["p"] { position = p }
        try run("INSERT INTO watchlist VALUES (?,?,?,?,?,?)",
                [.text(symbol), .text(name), .text(market), .text(kind), .real(Date().timeIntervalSince1970), .int(position)])
        return true
    }

    @discardableResult
    public func watchlistRemove(_ symbol: String) throws -> Bool {
        try run("DELETE FROM watchlist WHERE symbol=?", [.text(symbol)]) > 0
    }
}

// MARK: - 回测试过几组（Records.swift，对应 Python 版 store.py 的同名方法）

extension Store {
    /// 记下算过的各组：同一组（try_key）只记一次，再算只更新夏普（新的没有夏普时留着旧的）和时间。返回新添了几组。
    @discardableResult
    public func saveTries(_ items: [JSONObject]) throws -> Int {
        let now = Date().timeIntervalSince1970
        var added = 0
        lock.lock()
        defer { lock.unlock() }
        try exec("BEGIN")
        do {
            for t in items {
                let key = t["try_key"]?.stringValue ?? ""
                let sharpe: Value = t["sharpe"]?.doubleValue.map(Value.real) ?? .null
                let inserted = try run("INSERT OR IGNORE INTO backtest_tries(try_key, strategy_key, symbol, strategy, sharpe, first_at, "
                                       + "last_at) VALUES (?,?,?,?,?,?,?)",
                                       [.text(key), .text(t["strategy_key"]?.stringValue ?? ""), .text(t["symbol"]?.stringValue ?? ""),
                                        .text(t["strategy"]?.stringValue ?? ""), sharpe, .real(now), .real(now)])
                if inserted > 0 {
                    added += 1
                } else {
                    try run("UPDATE backtest_tries SET sharpe=COALESCE(?, sharpe), last_at=? WHERE try_key=?", [sharpe, .real(now), .text(key)])
                }
            }
            try exec("COMMIT")
        } catch {
            try? exec("ROLLBACK")
            throw error
        }
        return added
    }

    /// 这些组里账上已经有的。
    public func triesKnown(_ keys: [String]) throws -> Set<String> {
        var out = Set<String>()
        var seen = Set<String>()
        let unique = keys.filter { seen.insert($0).inserted }
        for start in stride(from: 0, to: unique.count, by: 500) {
            let chunk = Array(unique[start..<min(start + 500, unique.count)])
            let marks = Array(repeating: "?", count: chunk.count).joined(separator: ",")
            for row in try all("SELECT try_key FROM backtest_tries WHERE try_key IN (\(marks))", chunk.map(Value.text)) {
                if case let .text(k)? = row["try_key"] { out.insert(k) }
            }
        }
        return out
    }

    public func triesCount(strategyKey: String) throws -> Int { try count("strategy_key", strategyKey) }
    public func triesCount(symbol: String) throws -> Int { try count("symbol", symbol) }

    private func count(_ column: String, _ value: String) throws -> Int {
        if case let .int(n)? = try one("SELECT COUNT(*) AS n FROM backtest_tries WHERE \(column)=?", [.text(value)])?["n"] { return n }
        return 0
    }

    public func triesSharpes(_ symbol: String) throws -> [Double] {
        try all("SELECT sharpe FROM backtest_tries WHERE symbol=? AND sharpe IS NOT NULL ORDER BY first_at, try_key", [.text(symbol)])
            .compactMap { row -> Double? in
                switch row["sharpe"] {
                case let .real(v)?: return v
                case let .int(v)?: return Double(v)
                default: return nil
                }
            }
    }

    /// 这本账从哪天开始记（本机日期）；还没有记录时是 nil。
    public func triesSince() throws -> String? {
        let row = try one("SELECT MIN(first_at) AS t FROM backtest_tries")
        let t: Double
        switch row?["t"] {
        case let .real(v)?: t = v
        case let .int(v)?: t = Double(v)
        default: return nil
        }
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone.current
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: Date(timeIntervalSince1970: t))
    }
}

// MARK: - 回测结果等

extension Store {
    /// 和 Python 的 secrets.token_urlsafe(8) 一样：8 个随机字节的 base64url（不带 =），11 个字符。
    public static func newID(_ bytes: Int = 8) -> String {
        var raw = [UInt8](repeating: 0, count: bytes)
        for i in raw.indices { raw[i] = UInt8.random(in: 0...255) }
        return Data(raw).base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }

    /// 存一条结果，只留最近的 maxArtifacts 条。
    @discardableResult
    public func saveArtifact(kind: String, title: String, payload: JSONObject) throws -> String {
        let id = Store.newID()
        try run("INSERT INTO artifacts VALUES (?,?,?,?,?)",
                [.text(id), .text(kind), .text(Py.prefix(title, 200)), .real(Date().timeIntervalSince1970),
                 .text(JSON.object(payload).serialized())])
        try run("DELETE FROM artifacts WHERE id NOT IN (SELECT id FROM artifacts ORDER BY created_at DESC LIMIT ?)",
                [.int(Store.maxArtifacts)])
        return id
    }

    public func getArtifact(_ id: String) throws -> (id: String, kind: String, title: String, createdAt: JSON, payload: JSON)? {
        guard let row = try one("SELECT * FROM artifacts WHERE id=?", [.text(id)]) else { return nil }
        let r = Store.json(row, ["id", "kind", "title", "created_at", "payload"])
        let payload = (r["payload"]?.stringValue).flatMap { try? JSON.parse($0) } ?? .object([:])
        return (r["id"]?.stringValue ?? id, r["kind"]?.stringValue ?? "", r["title"]?.stringValue ?? "",
                r["created_at"] ?? .null, payload)
    }

    public func listArtifacts(kind: String?, limit: Int) throws -> [JSONObject] {
        var sql = "SELECT id, kind, title, created_at FROM artifacts"
        var args: [Value] = []
        if let kind, !kind.isEmpty {
            sql += " WHERE kind=?"
            args.append(.text(kind))
        }
        return try all(sql + " ORDER BY created_at DESC LIMIT ?", args + [.int(limit)]).map {
            Store.json($0, ["id", "kind", "title", "created_at"])
        }
    }
}

// MARK: - 对话

extension Store {
    static let conversationColumns = ["id", "title", "created_at", "updated_at", "session_id", "session_state"]
    static let publicConversationColumns = ["id", "title", "created_at", "updated_at"]

    public func createConversation(title: String = "新对话") throws -> JSONObject {
        let id = Store.newID(), now = Date().timeIntervalSince1970
        try run("INSERT INTO conversations(id, title, created_at, updated_at) VALUES (?,?,?,?)",
                [.text(id), .text(title), .real(now), .real(now)])
        return try getConversation(id) ?? JSONObject()
    }

    public func getConversation(_ id: String) throws -> JSONObject? {
        try one("SELECT * FROM conversations WHERE id=?", [.text(id)]).map { Store.json($0, Store.conversationColumns) }
    }

    public func listConversations(limit: Int = 100) throws -> [JSONObject] {
        try all("SELECT id, title, created_at, updated_at FROM conversations ORDER BY updated_at DESC LIMIT ?", [.int(limit)])
            .map { Store.json($0, Store.publicConversationColumns) }
    }

    /// 改标题（顺带更新 updated_at）；不给标题时只更新时间。
    public func updateConversation(_ id: String, title: String? = nil) throws {
        if let title {
            try run("UPDATE conversations SET title=?, updated_at=? WHERE id=?",
                    [.text(title), .real(Date().timeIntervalSince1970), .text(id)])
        } else {
            try run("UPDATE conversations SET updated_at=? WHERE id=?", [.real(Date().timeIntervalSince1970), .text(id)])
        }
    }

    public func deleteConversation(_ id: String) throws {
        lock.lock()
        defer { lock.unlock() }
        try run("DELETE FROM messages WHERE conversation_id=?", [.text(id)])
        try run("DELETE FROM brain_state WHERE conversation_id=?", [.text(id)])
        try run("DELETE FROM conversations WHERE id=?", [.text(id)])
    }

    // MARK: 模型上下文（直连自己的 API 时，发给模型的原始消息历史存在本机）

    public func getBrainState(_ id: String) -> JSONObject? {
        guard let row = try? one("SELECT data FROM brain_state WHERE conversation_id=?", [.text(id)]),
              case let .text(text)? = row["data"], let data = try? JSON.parse(text) else { return nil }
        return data.objectValue
    }

    public func setBrainState(_ id: String, _ data: JSONObject) {
        _ = try? run("INSERT INTO brain_state(conversation_id, data) VALUES (?,?) "
                     + "ON CONFLICT(conversation_id) DO UPDATE SET data=excluded.data",
                     [.text(id), .text(JSON.object(data).serialized())])
    }

    // MARK: 消息

    public func addMessage(_ id: String, role: String, kind: String, content: JSONObject) throws -> JSONObject {
        let now = Date().timeIntervalSince1970
        lock.lock()
        defer { lock.unlock() }
        try run("INSERT INTO messages(conversation_id, role, kind, content, created_at) VALUES (?,?,?,?,?)",
                [.text(id), .text(role), .text(kind), .text(JSON.object(content).serialized()), .real(now)])
        let mid = lastInsertID()
        try run("UPDATE conversations SET updated_at=? WHERE id=?", [.real(now), .text(id)])
        return ["id": .int(mid), "role": .string(role), "kind": .string(kind), "content": .object(content), "created_at": .double(now)]
    }

    public func updateMessage(_ mid: Int, _ content: JSONObject) throws {
        try run("UPDATE messages SET content=? WHERE id=?", [.text(JSON.object(content).serialized()), .int(mid)])
    }

    public func messages(_ id: String) throws -> [JSONObject] {
        try all("SELECT id, role, kind, content, created_at FROM messages WHERE conversation_id=? ORDER BY id", [.text(id)])
            .map { row in
                var m = Store.json(row, ["id", "role", "kind", "content", "created_at"])
                m["content"] = (m["content"]?.stringValue).flatMap { try? JSON.parse($0) } ?? .object([:])
                return m
            }
    }
}

// MARK: - 选股记录

extension Store {
    /// 存一次选股的完整结果（和接口当时返回的一样），返回记录 id。超过上限时删掉最老的。
    ///
    /// 已经有同一个 key 的记录（同一个数据日期、同样的请求，见 Screen.recordKey）时更新那一条，
    /// id 不变、时间改成现在，不再加一条。
    @discardableResult
    public func saveScreenRun(_ result: JSONObject, key: String?) throws -> String {
        lock.lock()
        defer { lock.unlock() }
        var rid = Store.newID()
        var exists = false
        if let key, !key.isEmpty, let old = try one("SELECT id FROM screen_runs WHERE key=?", [.text(key)]),
           case let .text(id)? = old["id"] {
            rid = id
            exists = true
        }
        func text(_ value: JSON?) -> String {
            guard let value, !Py.falsy(value) else { return "" }
            return Py.str(value)
        }
        let universe = result["universe"]?.objectValue?["id"].map { Py.str($0) } ?? ""
        let preset: Value = result["preset"]?.objectValue?["id"].map { value in
            if case .null = value { return .null }
            return .text(Py.str(value))
        } ?? .null
        let matched = result["counts"]?.objectValue?["matched"].flatMap { Py.falsy($0) ? nil : $0.intValue } ?? 0
        let shown = result["items"]?.arrayValue?.count ?? 0
        var payload = result
        payload["id"] = .string(rid)
        let values: [Value] = [.real(Date().timeIntervalSince1970), .text(Py.prefix(text(result["title"]), 200)),
                               .text(universe), preset, .int(matched), .int(shown),
                               .text(JSON.object(payload).serialized(spaced: true)), key.map(Value.text) ?? .null, .text(rid)]
        if exists {
            try run("UPDATE screen_runs SET created_at=?, title=?, universe=?, preset=?, matched=?, shown=?, "
                    + "payload=?, key=? WHERE id=?", values)
        } else {
            try run("INSERT INTO screen_runs(created_at, title, universe, preset, matched, shown, payload, key, id) "
                    + "VALUES (?,?,?,?,?,?,?,?,?)", values)
        }
        try run("DELETE FROM screen_runs WHERE id NOT IN (SELECT id FROM screen_runs ORDER BY created_at DESC LIMIT ?)",
                [.int(Store.maxScreenRuns)])
        return rid
    }

    /// 一条选股记录：存的时候的完整结果，加上 id 和保存时间。
    public func getScreenRun(_ id: String) throws -> JSONObject? {
        guard let row = try one("SELECT created_at, payload FROM screen_runs WHERE id=?", [.text(id)]) else { return nil }
        let r = Store.json(row, ["created_at", "payload"])
        var out = (r["payload"]?.stringValue).flatMap { try? JSON.parse($0) }?.objectValue ?? JSONObject()
        out["id"] = .string(id)
        out["created_at"] = r["created_at"] ?? .null
        return out
    }

    public func listScreenRuns(limit: Int = 50) throws -> [JSONObject] {
        let columns = ["id", "created_at", "title", "universe", "preset", "matched", "shown"]
        return try all("SELECT id, created_at, title, universe, preset, matched, shown FROM screen_runs "
                       + "ORDER BY created_at DESC LIMIT ?", [.int(limit)]).map { Store.json($0, columns) }
    }

    @discardableResult
    public func deleteScreenRun(_ id: String) throws -> Bool {
        try run("DELETE FROM screen_runs WHERE id=?", [.text(id)]) > 0
    }
}
