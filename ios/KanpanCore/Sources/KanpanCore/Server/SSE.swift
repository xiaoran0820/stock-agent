import Foundation

/// 服务器推送（Server-Sent Events），页面用 EventSource 接收 AI 的实时输出。
///
/// 和 Python 版（chat.py 的 stream）一样：每个事件写成「id: 序号 / data: JSON」；超过 15 秒没有事件时
/// 写一行注释「: ping」保活，免得空闲的连接被掐断。
public enum SSE {
    public static let defaultPingInterval: TimeInterval = 15

    public static var headers: HTTPHeaders {
        HTTPHeaders([("content-type", "text/event-stream; charset=utf-8"), ("cache-control", "no-store"),
                     ("x-accel-buffering", "no")])
    }

    /// 一个事件的写法。和 Python 版的 _sse 一致：id 取事件里的 seq（没有时是 0）。
    public static func format(_ event: JSON) -> String {
        "id: \(event["seq"]?.intValue ?? 0)\ndata: \(event.serialized())\n\n"
    }

    /// 推送响应：body 拿到一个 send 函数往外发事件；body 返回即结束推送。
    /// 连续 ping 秒什么都没发过，就补一行「: ping」（每隔三分之一个 ping 检查一次）。
    /// 对方断开后 send 会抛错，body 所在的任务也会被取消。
    public static func response(ping: TimeInterval = defaultPingInterval,
                                _ body: @escaping (_ send: @escaping (JSON) async throws -> Void) async throws -> Void)
        -> HTTPResponse {
        HTTPResponse.stream(headers: headers) { writer in
            let clock = LastWrite()
            let pinger = Task {
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: UInt64(ping / 3 * 1_000_000_000))
                    if Task.isCancelled { break }
                    if clock.idle(for: ping) {
                        clock.touch()
                        do { try await writer.write(": ping\n\n") } catch { break }
                    }
                }
            }
            defer { pinger.cancel() }
            do {
                try await body { event in
                    clock.touch()
                    try await writer.write(format(event))
                }
            } catch {
                // 对方断开、或者 body 自己出错：推送就此结束
            }
        }
    }
}

/// 最近一次往外写的时间（推送任务和保活任务都会碰，用锁保护）。
private final class LastWrite {
    private let lock = NSLock()
    private var last = Date()

    func touch() {
        lock.lock()
        last = Date()
        lock.unlock()
    }

    func idle(for seconds: TimeInterval) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return Date().timeIntervalSince(last) >= seconds
    }
}
