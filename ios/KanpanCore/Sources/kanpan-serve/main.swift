// 开发用：在 Mac 上起 Swift 版的服务，用浏览器打开，或者和 Python 版的接口对照。
//
//   swift run --package-path ios/KanpanCore kanpan-serve [--port 8100] [--data 目录] [--web 目录]
//
// 不给 --data 时用一个新的临时目录，开发时不会碰到任何正式数据（项目的 data/、App 里的数据）。

import Foundation
import KanpanCore

var port: UInt16 = 8100
var dataDirectory: URL?
// 本文件在 ios/KanpanCore/Sources/kanpan-serve/ 下，网页在仓库的 stockagent/web
var webDirectory = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    .deletingLastPathComponent().deletingLastPathComponent()
    .appendingPathComponent("stockagent/web")

var args = CommandLine.arguments.dropFirst()
while let arg = args.popFirst() {
    switch arg {
    case "--port":
        guard let value = args.popFirst(), let n = UInt16(value) else { fatalError("--port 后面要跟端口号") }
        port = n
    case "--data":
        guard let value = args.popFirst() else { fatalError("--data 后面要跟目录") }
        dataDirectory = URL(fileURLWithPath: value)
    case "--web":
        guard let value = args.popFirst() else { fatalError("--web 后面要跟目录") }
        webDirectory = URL(fileURLWithPath: value)
    default:
        FileHandle.standardError.write(Data("用法：kanpan-serve [--port 8100] [--data 目录] [--web 目录]\n".utf8))
        exit(2)
    }
}

let data = dataDirectory ?? FileManager.default.temporaryDirectory
    .appendingPathComponent("kanpan-serve-\(ProcessInfo.processInfo.processIdentifier)")
var config = KanpanConfig(dataDirectory: data, webDirectory: webDirectory)
let service: KanpanService
do {
    service = try KanpanService(config: config)
} catch {
    FileHandle.standardError.write(Data("没能准备数据目录 \(data.path)：\(error)\n".utf8))
    exit(1)
}
service.start(preferredPort: port, allowFallback: false) { result in
    switch result {
    case let .success(url):
        print("QPan金融终端（Swift 版）已启动：\(url)")
        print("数据目录：\(data.path)")
        print("网页目录：\(webDirectory.path)")
        fflush(stdout)
    case let .failure(error):
        FileHandle.standardError.write(Data("\(error)\n".utf8))
        exit(1)
    }
}
dispatchMain()
