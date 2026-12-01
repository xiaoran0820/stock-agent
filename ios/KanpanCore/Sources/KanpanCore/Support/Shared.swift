import Foundation

/// 和电脑版共用的数据表（Resources/shared.json）：版本号、内置策略的说明和参数、表达式说明等。
/// 由 ios/shared_data.py 从 Python 版导出，两边只留一份；tests/test_ios_shared_data.py 检查它没过期。
public enum Shared {
    public static let data: JSON = {
        guard let url = Bundle.module.url(forResource: "shared", withExtension: "json"),
              let bytes = try? Data(contentsOf: url), let value = try? JSON.parse(bytes) else {
            fatalError("App 里缺少 shared.json（Resources 没有打进包里）")
        }
        return value
    }()

    static func int(_ section: String, _ key: String) -> Int? { data[section]?[key]?.intValue }
}
