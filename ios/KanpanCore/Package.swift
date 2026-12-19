// swift-tools-version:5.9
// QPan金融终端 iPhone 版的核心逻辑：本地服务、行情、回测、强化学习、AI 助手、存储。
// 只用系统自带的框架（Foundation、Network、SQLite3），在 Mac 上 `swift test` 就能跑全部测试。
// App 外壳在 ../App，Xcode 工程 ../Kanpan.xcodeproj 把这个包当作本地依赖。

import PackageDescription

let package = Package(
    name: "KanpanCore",
    platforms: [.iOS(.v15), .macOS(.v13)],
    products: [
        .library(name: "KanpanCore", targets: ["KanpanCore"]),
        // 开发用：在 Mac 上起 Swift 版的服务，用浏览器打开，或者和 Python 版的接口对照
        .executable(name: "kanpan-serve", targets: ["kanpan-serve"]),
    ],
    targets: [
        // Resources/shared.json：和电脑版共用的数据表（策略说明和参数等），由 ios/shared_data.py 从 Python 版导出
        // （只复制这一个文件：iOS 的签名工具会把资源包里名叫 Resources 的文件夹当成特殊目录而报错）
        .target(name: "KanpanCore", resources: [.copy("Resources/shared.json")]),
        .executableTarget(name: "kanpan-serve", dependencies: ["KanpanCore"]),
        .testTarget(name: "KanpanCoreTests", dependencies: ["KanpanCore"]),
    ]
)
