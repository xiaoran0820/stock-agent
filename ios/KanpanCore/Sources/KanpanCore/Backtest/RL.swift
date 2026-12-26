import Foundation

/// 强化学习实验：「猴子学炒股」。对应 Python 版 backtest/rl.py：算法、提示和说明文字一字不差，
/// 训练方案的数值和说明来自共用数据表 shared.json（由 Python 版导出）。
///
/// 在一只股票的历史日线上训练几只智能体（「猴子」），让它们靠奖惩自己学会什么时候持有、什么时候空仓，
/// 再拿一段它们没见过的行情检验。算法是表格 Q-learning。随机数用和 numpy 一样的发生器（NumpyRandom），
/// 同样的种子练出同样的猴子；浮点运算的先后顺序照抄 Python 版，结果逐位一致。
/// - 猴子看到的（状态）：20 日涨跌、5 日涨跌、量能（成交量 ÷ 20 日均量）各分三档，加上自己的持仓状态
///   （空仓 / 持仓赚钱 / 持仓小亏 / 持仓亏损超过 4%）。分档界限只用训练期的数据确定。
/// - 两个按钮（动作）：持有 / 空仓。收盘后决定，按回测设置的成交方式执行。
/// - 检验：几只猴子多数表决出最终策略，交给回测引擎按真实规则撮合；再和 50 只随机按键的猴子比。
public enum RL {
    // 和 Python 版 rl.py 开头的常数一样
    static let trendDays = 20, shortDays = 5, volumeDays = 20
    static let warmupBars = 30                  // 特征需要的预热 K 线
    static let levelCount = 3
    static let nMarket = 27                     // 27 种行情
    static let posStates = ["空仓", "持仓·赚钱", "持仓·小亏", "持仓·亏超4%"]
    static let nPos = 4
    static let nStates = nMarket * nPos
    static let redLine = 0.04                   // 持仓亏损的「红线」
    static let defaultGamma = 0.9               // 对未来奖惩的看重程度（Python 版的 GAMMA）
    static let sharpeEta = 0.01
    static let sharpeFloor = 0.25
    static let alphaPower = 0.7                 // 学习率：某个状态下某个键第 n 次更新时用 1/n^0.7
    static let alphaMin = 0.001
    static let rateTable = 20_000
    static let epsEnd = 0.05, epsDecay = 0.7    // 随机乱按的概率从 1 线性降到 0.05，用掉前 70% 的训练轮数
    static let minTrainBars = 250, minTestBars = 60
    public static let maxSteps = 4_000_000      // 训练总步数上限（轮数 × 训练天数 × 猴子数）
    static let checkpoints = 30                 // 学习曲线取多少个点
    static let randomMonkeys = 50
    static let randomCap = 0.995                // 随机猴子的持仓比例最多按 99.5% 算
    static let defaultYears = 10
    static let overfitGap = 10.0                // 训练期每年的超额收益比测试期高出多少个百分点，就提示过拟合

    struct Feature {
        let key: String, name: String, short: String, levels: [String], pct: Bool
    }

    static let features = [
        Feature(key: "trend", name: "20 日涨跌", short: "20日", levels: ["低", "中", "高"], pct: true),
        Feature(key: "short", name: "5 日涨跌", short: "5日", levels: ["低", "中", "高"], pct: true),
        Feature(key: "volume", name: "量能（成交量 ÷ 20 日均量）", short: "", levels: ["缩量", "平量", "放量"], pct: false),
    ]

    // MARK: - 训练方案

    /// 一套奖惩规则。旋钮（sharpe、loss_mult……）的含义见共用数据表里 custom.knobs 的说明。
    public struct Preset {
        public let id: String, title: String, summary: String, lesson: String
        public let realized: Bool               // 只在卖出时按这笔交易的盈亏奖惩
        let knobs: [String: Double]

        var sharpe: Double { knobs["sharpe"] ?? 0 }
        var lossMult: Double { knobs["loss_mult"] ?? 1 }
        var redMult: Double { knobs["red_mult"] ?? 1 }
        var costMult: Double { knobs["cost_mult"] ?? 1 }
        var risk: Double { knobs["risk"] ?? 0 }
        var miss: Double { knobs["miss"] ?? 0 }
        var gamma: Double { knobs["gamma"] ?? RL.defaultGamma }

        /// knob_values：按旋钮的顺序
        func knobValues() -> JSONObject {
            var out = JSONObject()
            for key in RL.knobKeys { out[key] = .double(knobs[key] ?? 0) }
            return out
        }
    }

    static let shared = Shared.data["rl"] ?? .null
    public static let defaultPresetID = shared["default_preset"]?.stringValue ?? "steady"
    static let knobs: [JSON] = shared["custom"]?["knobs"]?.arrayValue ?? []
    static let knobKeys: [String] = knobs.compactMap { $0["key"]?.stringValue }
    static let customTitle = shared["custom"]?["title"]?.stringValue ?? "自定义奖惩"
    static let customLesson = shared["custom"]?["lesson"]?.stringValue ?? ""
    static let presetList: [Preset] = (shared["presets"]?.arrayValue ?? []).map { p in
        var knobs: [String: Double] = [:]
        for key in knobKeys { knobs[key] = p["reward"]?[key]?.doubleValue }
        return Preset(id: p["id"]?.stringValue ?? "", title: p["title"]?.stringValue ?? "",
                      summary: p["summary"]?.stringValue ?? "", lesson: p["lesson"]?.stringValue ?? "",
                      realized: p["realized"]?.boolValue ?? false, knobs: knobs)
    }

    static func preset(_ id: String) -> Preset? { presetList.first { $0.id == id } }

    /// 把一组旋钮写成一句人话。
    static func rewardText(_ p: Preset) -> String {
        if p.realized {
            return "卖出时这笔交易赚了奖 1 分、亏了罚 \(Py.general(p.lossMult)) 分；没卖出去的浮亏不算。"
        }
        var parts: [String]
        if p.sharpe != 0 {
            parts = ["每天看这一天让账户的夏普比率（收益 ÷ 波动）变好还是变差来奖惩"
                + (p.lossMult != 1 ? "，变差时罚 \(Py.general(p.lossMult)) 倍" : "")]
        } else {
            parts = ["每天按账户涨跌给奖惩：赚 1% 奖 1 分，亏 1% 罚 \(Py.general(p.lossMult)) 分"]
        }
        if p.costMult == 0 {
            parts.append("训练时假装买卖不花钱")
        } else if p.costMult == 1 {
            parts.append("买卖扣手续费和滑点")
        } else {
            parts.append("买卖按 \(Py.general(p.costMult)) 倍的手续费和滑点罚")
        }
        if p.redMult > 1 { parts.append("持仓亏损超过 4% 还不卖，再亏时罚 \(Py.general(p.redMult)) 倍") }
        if p.risk > 0 { parts.append("持仓时按波动扣分（涨跌 3% 的一天扣 \(String(format: "%.2g", p.risk * 0.09)) 分）") }
        if p.miss > 0 { parts.append("空仓时股票涨了也罚（涨 1% 罚 \(Py.general(p.miss)) 分）") }
        if p.gamma != defaultGamma {
            parts.append("对以后奖惩的看重程度 \(Py.general(p.gamma))（默认 \(Py.general(defaultGamma))）")
        }
        return parts.joined(separator: "；") + "。"
    }

    /// 自定义奖惩：从默认方案出发，改给出的旋钮。reward 是 null 时就是默认方案的数值。
    static func customPreset(_ reward: JSON) throws -> Preset {
        if !reward.isNull && reward.objectValue == nil {
            throw BacktestError("自定义奖惩 reward 应为对象，例如 {\"loss_mult\": 1.2}")
        }
        var values = preset(defaultPresetID)?.knobs ?? [:]
        for (key, v) in (reward.objectValue ?? JSONObject()).pairs {
            guard let knob = knobs.first(where: { $0["key"]?.stringValue == key }) else {
                throw BacktestError("不认识的奖惩旋钮 \(key)，只能是 \(knobKeys.joined(separator: "、"))")
            }
            let name = knob["name"]?.stringValue ?? key
            var x: Double?
            if case .bool = v { x = nil } else { x = Py.float(v) }
            guard let x, x.isFinite else { throw BacktestError("\(name)（\(key)）应为数字") }
            let lo = knob["min"]?.doubleValue ?? 0, hi = knob["max"]?.doubleValue ?? 0
            if !(lo <= x && x <= hi) {
                throw BacktestError("\(name)（\(key)）应在 \(Py.general(lo)) ~ \(Py.general(hi)) 之间")
            }
            if let choices = knob["choices"]?.arrayValue, !choices.contains(where: { $0[0]?.doubleValue == x }) {
                let listed = choices.map { "\(Py.general($0[0]?.doubleValue ?? 0))（\(Py.str($0[1] ?? .null))）" }
                throw BacktestError("\(name)（\(key)）只能是 " + listed.joined(separator: "、"))
            }
            values[key] = x
        }
        let draft = Preset(id: "custom", title: customTitle, summary: "", lesson: customLesson, realized: false, knobs: values)
        return Preset(id: "custom", title: customTitle, summary: rewardText(draft), lesson: customLesson, realized: false,
                      knobs: values)
    }

    // MARK: - 参数

    /// 一次实验的设置（Python 版的 RLSpec）。数值类字段保留原样，用到时才检查（提示和 Python 版一样）。
    public struct Spec {
        public var symbol: String
        public var preset: JSON = .string(RL.defaultPresetID)
        public var reward: JSON = .null
        public var start: JSON = .null              // 默认 10 年前：强化学习需要尽量长的训练样本
        public var end: JSON = .null
        public var trainRatio: JSON = 0.7
        public var episodes: JSON = 150
        public var monkeys: JSON = 5
        public var seed: JSON = 7
        public var initialCapital: JSON = .null
        public var execution: JSON = "next_open"
        public var slippagePct: JSON = 0.05
        public var commissionRatePct: JSON = .null

        public init(symbol: String) { self.symbol = symbol }

        /// 按字段名赋值（对照测试和助手工具用）。和 Python 的 RLSpec(**kwargs) 一样：给了 null 就是 None，
        /// 默认值本来就是 None 的字段（日期、资金、佣金、奖惩）等于没给，其余字段到检查时报错。
        public mutating func set(_ key: String, _ value: JSON) throws {
            switch key {
            case "symbol": symbol = Py.str(value)
            case "preset": preset = value
            case "reward": reward = value
            case "start": start = value
            case "end": end = value
            case "train_ratio": trainRatio = value
            case "episodes": episodes = value
            case "monkeys": monkeys = value
            case "seed": seed = value
            case "initial_capital": initialCapital = value
            case "execution": execution = value
            case "slippage_pct": slippagePct = value
            case "commission_rate_pct": commissionRatePct = value
            default: throw BacktestError("RLSpec.__init__() got an unexpected keyword argument '\(key)'")
            }
        }
    }

    static func intArg(_ v: JSON, _ name: String, _ lo: Int, _ hi: Int) throws -> Int {
        var x: Double?
        if case .bool = v { x = nil } else { x = Py.float(v) }
        guard let x, x.isFinite, x.rounded(.towardZero) == x else { throw BacktestError("\(name) 应为整数") }
        if !(Double(lo) <= x && x <= Double(hi)) { throw BacktestError("\(name) 应在 \(lo) ~ \(hi) 之间") }
        return Int(x)
    }

    static func check(_ spec: Spec) throws -> (preset: Preset, episodes: Int, monkeys: Int, seed: Int, ratio: Double) {
        let name = Py.strip(Py.falsy(spec.preset) ? "" : Py.str(spec.preset))
        let chosen = name == "custom" ? try customPreset(spec.reward) : preset(name)
        guard let chosen else {
            throw BacktestError("训练方案只能是 \(presetList.map(\.id).joined(separator: "、"))，或 custom（自定义奖惩）")
        }
        let episodes = try intArg(spec.episodes, "训练轮数", 10, 1000)
        let monkeys = try intArg(spec.monkeys, "猴子数量", 1, 15)
        let seed = try intArg(spec.seed, "随机种子", 0, 1_000_000_000)
        guard let ratio = Py.float(spec.trainRatio), 0.5 <= ratio && ratio <= 0.9 else {
            throw BacktestError("训练期占比应为 0.5 ~ 0.9 之间的小数")
        }
        return (chosen, episodes, monkeys, seed, ratio)
    }

    /// 回测引擎用的设置：默认从结束日期（没给就是今天）往前 10 年。
    static func backtestSpec(_ spec: Spec, clock: () -> Date) throws -> BacktestSpec {
        let end = try Runner.asDate(spec.end)
        let years = Int((365.25 * Double(defaultYears)).rounded(.toNearestOrEven))
        let start = try Runner.asDate(spec.start) ?? ((end ?? Day.today(clock(), TimeZone.current)) - years)
        var bt = BacktestSpec(symbol: spec.symbol)
        bt.strategy = "buy_hold"
        bt.start = .string(start.iso)
        bt.end = end.map { .string($0.iso) } ?? .null
        bt.initialCapital = spec.initialCapital
        bt.execution = spec.execution
        bt.slippagePct = spec.slippagePct
        bt.commissionRatePct = spec.commissionRatePct
        return bt
    }

    // MARK: - 环境

    struct Env {
        let market: [Int]           // 每根 K 线收盘时的行情状态（0~26），只用到当根及之前的数据
        let close: [Double]         // 复权收盘价：算持仓盈亏用
        let execPx: [Double]        // 第 t 根收盘后做的决定在哪个价成交（次日开盘或当日收盘）
        let ret: [Double]           // 第 t 根做的决定，从成交到下一次成交之间的收益
        let buyCost: Double         // 买入一次的成本（占成交额的比例）
        let sellCost: Double
    }

    /// 每根 K 线的三个特征（只用当根及之前的数据），预热期为 NaN。返回三列：20 日涨跌、5 日涨跌、量能。
    static func features(close c: [Double], volume v: [Double]) -> [[Double]] {
        let n = c.count
        var trend = [Double](repeating: .nan, count: n), short = trend, ratio = trend
        if n > trendDays { for t in trendDays..<n { trend[t] = c[t] / c[t - trendDays] - 1.0 } }
        if n > shortDays { for t in shortDays..<n { short[t] = c[t] / c[t - shortDays] - 1.0 } }
        let avg = PD.rollingMean(v, volumeDays, minPeriods: volumeDays)
        for t in 0..<n {
            let r = avg[t] > 0 ? v[t] / avg[t] : .nan
            ratio[t] = r.isFinite ? r : .nan
        }
        return [trend, short, ratio]
    }

    /// 三等分的分界（只用训练期的数据）。数据太少或没有区分度时返回 nil，全部归到中间一档。
    static func edges<C: Collection>(_ x: C) -> (Double, Double)? where C.Element == Double {
        let finite = x.filter { $0.isFinite }
        if finite.count < 30 { return nil }
        let sorted = finite.sorted()
        let lo = NP.quantile(sorted: sorted, 1.0 / 3.0), hi = NP.quantile(sorted: sorted, 2.0 / 3.0)
        return hi > lo ? (lo, hi) : nil
    }

    static func levels(_ x: [Double], _ e: (Double, Double)?) -> [Int] {
        guard let e else { return [Int](repeating: 1, count: x.count) }
        return x.map { v in v.isFinite ? (v > e.0 ? 1 : 0) + (v > e.1 ? 1 : 0) : 1 }
    }

    static func sideCosts(_ rules: TradingRules, _ slippage: Double) -> (Double, Double) {
        let common = rules.commissionRate + rules.otherFeeRate + slippage
        return (common + rules.stampDutyBuy, common + rules.stampDutySell)
    }

    static func buildEnv(_ h: History, _ feats: [[Double]], train: (Int, Int), execution: String,
                         costs: (Double, Double)) -> (Env, [(Double, Double)?]) {
        let (lo, hi) = train
        let edgeList = (0..<3).map { edges(feats[$0][lo...hi]) }
        let lv = (0..<3).map { levels(feats[$0], edgeList[$0]) }
        let n = h.close.count
        let market = (0..<n).map { lv[0][$0] * levelCount * levelCount + lv[1][$0] * levelCount + lv[2][$0] }
        var xp = [Double](repeating: .nan, count: n)
        if execution == "next_open" {
            for t in 0..<(n - 1) { xp[t] = h.open[t + 1] }
        } else {
            xp = h.close
        }
        var ret = [Double](repeating: .nan, count: n)
        for t in 0..<(n - 1) { ret[t] = xp[t + 1] / xp[t] - 1.0 }
        return (Env(market: market, close: h.close, execPx: xp, ret: ret, buyCost: costs.0, sellCost: costs.1), edgeList)
    }

    @inline(__always)
    static func posState(_ holding: Int, _ close: Double, _ entry: Double) -> Int {
        if holding == 0 { return 0 }
        let g = close / entry - 1.0
        return g >= 0.0 ? 1 : (g > -redLine ? 2 : 3)
    }

    // MARK: - 训练

    /// Q 表 → 每个状态按哪个键。两个键分不出高下（比如没见过的状态）时选空仓。
    static func greedy(_ q: [Double]) -> [Int] {
        (0..<nStates).map { q[2 * $0 + 1] > q[2 * $0] ? 1 : 0 }
    }

    /// 按一张策略表在 span 上操作（从空仓开始），扣真实费用后的累计收益（%）。
    static func policyReturn(_ env: Env, _ policy: [Int], _ span: (Int, Int)) -> Double {
        var holding = 0, entry = 0.0, value = 1.0
        for t in stride(from: span.0, through: span.1, by: 1) {
            let a = policy[env.market[t] * nPos + posState(holding, env.close[t], entry)]
            if a != 0 {
                if holding == 0 {
                    value *= 1.0 - env.buyCost
                    entry = env.execPx[t]
                }
                value *= 1.0 + env.ret[t]
            } else if holding != 0 {
                value *= 1.0 - env.sellCost
            }
            holding = a
        }
        return (value - 1.0) * 100.0
    }

    static let rates: [Double] = (0..<rateTable).map { n in
        let r = pow(Double(n + 1), -alphaPower)
        return r > alphaMin ? r : alphaMin
    }

    /// 训练一只猴子（表格 Q-learning + ε-greedy 探索）。返回 Q 表，以及学习曲线上的点：(轮数, 训练期收益%, 测试期收益%)。
    static func train(_ env: Env, _ preset: Preset, span: (Int, Int), episodes: Int, seed: UInt64,
                      checkpoints: Set<Int>, testSpan: (Int, Int)) -> (q: [Double], curve: [(Int, Double, Double)]) {
        var rng = NumpyRandom(seed: seed)
        var q = [Double](repeating: 0, count: nStates * 2)
        var count = [Int](repeating: 0, count: nStates * 2)
        let rates = RL.rates
        let nRates = rates.count, floor = rates[nRates - 1], gamma = preset.gamma
        let market = env.market, close = env.close, xp = env.execPx, ret = env.ret
        let (t0, t1) = span
        let steps = t1 - t0 + 1
        let buyC = env.buyCost * preset.costMult
        let sellC = env.sellCost * preset.costMult
        let realized = preset.realized, lossMult = preset.lossMult, redMult = preset.redMult
        let risk100 = preset.risk * 100.0, miss100 = preset.miss * 100.0
        let sharpe = preset.sharpe != 0
        var b0 = 0.0, floorVar = 0.0, scale = 0.0, eta = 0.0
        if sharpe {                     // 夏普式奖惩的尺度：训练期里股票每天涨跌的波动（只用训练期）
            let seg = ret[t0...t1].filter { $0 == $0 }
            var sig = seg.count > 1 ? Metrics.npStd(seg, ddof: 0) : 0.0
            sig = sig > 1e-9 ? sig : 0.01
            (b0, floorVar, scale, eta) = (sig * sig, pow(sharpeFloor * sig, 2.0), 100.0 * sig, sharpeEta)
        }
        let decay = Swift.max(1.0, Double(episodes) * epsDecay)
        var curve: [(Int, Double, Double)] = []
        for ep in 0..<episodes {
            let e = 1.0 - (1.0 - epsEnd) * Double(ep) / decay
            let eps = e > epsEnd ? e : epsEnd
            let explore = rng.random(count: steps)
            let coin = rng.integers(0, 2, count: steps)
            var holding = 0, entry = 0.0, p = 0
            var meanR = 0.0, meanR2 = b0              // 账户收益的滚动均值、平方均值（夏普式奖惩用）
            var s = market[t0] * nPos
            for k in 0..<steps {
                let t = t0 + k
                let i = 2 * s
                let a: Int
                if explore[k] < eps {
                    a = coin[k]
                } else {
                    a = q[i + 1] > q[i] ? 1 : 0
                }
                // ---- 奖惩（香蕉或电击）
                var x: Double
                if realized {
                    if holding != 0 && a == 0 {        // 卖出：这笔交易赚没赚
                        let gain = xp[t] / entry * (1.0 - sellC) / (1.0 + buyC) - 1.0
                        x = gain > 0.0 ? 1.0 : -lossMult
                    } else {
                        x = 0.0                        // 没卖出就不结算——这正是漏洞所在
                    }
                } else {
                    let r = ret[t]
                    if a != 0 {
                        x = r - (holding != 0 ? 0.0 : buyC)
                    } else {
                        x = holding != 0 ? -sellC : 0.0
                    }
                    if sharpe {                        // 微分夏普比率：这一天让账户的夏普比率变好还是变差
                        let da = x - meanR, db = x * x - meanR2
                        var variance = meanR2 - meanR * meanR
                        if variance < floorVar { variance = floorVar }
                        let d = (meanR2 * da - 0.5 * meanR * db) / (variance * variance.squareRoot())
                        meanR += eta * da
                        meanR2 += eta * db
                        x = d * scale
                    } else {
                        x *= 100.0
                    }
                    if x < 0.0 {
                        x *= lossMult
                        if p == 3 && a != 0 { x *= redMult }       // 亏过红线还拿着
                    }
                    if a != 0 {
                        if risk100 != 0 { x -= risk100 * r * r }    // 波动惩罚：大起大落都扣分
                    } else if miss100 != 0 && r > 0.0 {             // 踏空惩罚：空仓时涨了
                        x -= miss100 * r
                    }
                }
                if a != 0 && holding == 0 { entry = xp[t] }
                holding = a
                // ---- 更新 Q 表
                let idx = i + a
                let c = count[idx]
                count[idx] = c + 1
                let lr = c < nRates ? rates[c] : floor
                if k + 1 < steps {
                    let t2 = t + 1
                    if holding != 0 {
                        let g = close[t2] / entry - 1.0
                        p = g >= 0.0 ? 1 : (g > -redLine ? 2 : 3)
                    } else {
                        p = 0
                    }
                    let s2 = market[t2] * nPos + p
                    let j = 2 * s2
                    let best = q[j] > q[j + 1] ? q[j] : q[j + 1]
                    q[idx] += lr * (x + gamma * best - q[idx])
                    s = s2
                } else {
                    q[idx] += lr * (x - q[idx])
                }
            }
            if checkpoints.contains(ep + 1) {
                let policy = greedy(q)
                curve.append((ep + 1, policyReturn(env, policy, span), policyReturn(env, policy, testSpan)))
            }
        }
        return (q, curve)
    }

    /// 按策略表从空仓开始，在 [t0, t1] 每根收盘后给出目标仓位（交给回测引擎撮合）。
    static func targets(_ env: Env, _ policy: [Int], _ t0: Int, _ t1: Int, _ n: Int) -> [Double] {
        var target = [Double](repeating: 0, count: n)
        var holding = 0, entry = 0.0
        for t in stride(from: t0, through: t1, by: 1) {
            let a = policy[env.market[t] * nPos + posState(holding, env.close[t], entry)]
            target[t] = Double(a)
            if a != 0 && holding == 0 {
                entry = env.execPx[t]
                if !entry.isFinite { break }        // 最后一根：没有下一次成交了
            }
            holding = a
        }
        return target
    }

    /// 随机按键的猴子：平均持仓时间和买卖频率跟对照对象差不多，但时机全凭运气。
    /// 开局时按同样的持仓比例决定已经在场内还是场外；持仓比例最高按 99.5% 算。
    static func randomTargets(_ rng: inout NumpyRandom, _ n: Int, _ t0: Int, _ t1: Int, _ exposure: Double,
                              _ switches: Double) -> [Double] {
        let e = Swift.min(Swift.max(exposure, 1 - randomCap), randomCap)
        let s = Swift.min(Swift.max(switches, 1.0 / 250), 0.5)
        let pOn = Swift.min(1.0, s / (2 * (1 - e))), pOff = Swift.min(1.0, s / (2 * e))
        var pos = rng.random() < e ? 1 : 0
        let draws = rng.random(count: t1 - t0 + 1)
        var target = [Double](repeating: 0, count: n)
        for (k, u) in draws.enumerated() {
            if pos != 0 {
                pos = u < pOff ? 0 : 1
            } else {
                pos = u < pOn ? 1 : 0
            }
            target[t0 + k] = Double(pos)
        }
        return target
    }

    // MARK: - 主流程

    /// 训练、检验，返回网页和工具共用的完整结果。provenance 里的 trials、targets 由 Records.attach 记账时换掉。
    public static func run(_ spec: Spec, data: BacktestData, maxSteps: Int = RL.maxSteps) async throws -> JSONObject {
        let checked = try check(spec)
        let bt = try backtestSpec(spec, clock: data.clock)
        let prep = try await Runner.prepare(bt, warmup: warmupBars, data: data)
        return try await runPrepared(prep, bt, checked.preset, episodes: checked.episodes, monkeys: checked.monkeys,
                                     seed: checked.seed, ratio: checked.ratio, maxSteps: maxSteps, request: spec)
    }

    /// 这次训练算「试过一组」：奖惩（方案和各旋钮的值）、轮数、猴子数、种子、训练期占比、请求里的区间、资金和费用。
    /// 区间用请求里写的：没填开始日期时 backtestSpec 按今天往前推 10 年，用推出来的日子的话每天重跑都成了新的一组。
    static func trial(_ prep: Runner.Prepared, _ bt: BacktestSpec, _ request: Spec, _ preset: Preset, episodes: Int, monkeys: Int,
                      seed: Int, ratio: Double, sharpe: Double?) -> JSONObject {
        var settings = Records.settingsKey(bt)
        settings["start"] = Records.isoDay(request.start)
        settings["end"] = Records.isoDay(request.end)
        let params: JSONObject = ["preset": .string(preset.id), "reward": .object(preset.knobValues()), "episodes": .int(episodes),
                                  "monkeys": .int(monkeys), "seed": .int(seed), "train_ratio": .double(ratio)]
        return Records.trial(symbol: prep.sym.canonical, name: prep.name, strategy: "rl", title: Records.rlTitle, texts: [:],
                             params: params, settings: settings, sharpe: sharpe)
    }

    /// 测试期从哪一根开始。
    static func splitIndex(_ prep: Runner.Prepared, _ ratio: Double) -> Int {
        prep.i0 + Int(Double(prep.i1 - prep.i0 + 1) * ratio)
    }

    private static let queue = DispatchQueue(label: "kanpan.rl", qos: .userInitiated)

    /// 训练很吃 CPU，同一时间只跑一个（Python 版的 _LOCK）；排队超过 2 分钟就不等了。
    /// 放在自己的队列上跑，不占着 Swift 并发的线程，别的请求照常响应。
    static func exclusive<T>(_ work: @escaping () throws -> T) async throws -> T {
        let queued = Date()
        return try await withCheckedThrowingContinuation { continuation in
            queue.async {
                if Date().timeIntervalSince(queued) > 120 {
                    continuation.resume(throwing: BacktestError("正在进行另一个强化学习训练，请稍后再试。"))
                    return
                }
                continuation.resume(with: Result { try work() })
            }
        }
    }

    struct Trained {
        var policies: [[Int]] = []
        var vote: [Int] = []
        var curves: [[(Int, Double, Double)]] = []
        var trainRes: EngineResult?, trainM = JSONObject()
        var testRes: EngineResult?, testM = JSONObject()
        var monkeyRows: [JSONObject] = []
        var exposure = 0.0, switches = 0.0
        var rand: [(Double, EngineResult)] = []
    }

    /// 在已经取好的行情上训练、检验。request 是网页、助手的请求：给了才带 provenance。
    static func runPrepared(_ prep: Runner.Prepared, _ bt: BacktestSpec, _ preset: Preset, episodes requested: Int,
                            monkeys: Int, seed: Int, ratio: Double, maxSteps: Int, request: Spec? = nil) async throws -> JSONObject {
        let h = prep.hist
        let n = h.count
        let i0 = prep.i0, i1 = prep.i1
        let split = splitIndex(prep, ratio)
        if split - i0 < minTrainBars || i1 - split + 1 < minTestBars {
            throw BacktestError("区间太短：训练期至少要 \(minTrainBars) 个交易日（约 1 年）、测试期至少 \(minTestBars) 个，"
                                + "现在共有 \(i1 - i0 + 1) 个。请把回测区间拉长到 5 年以上。")
        }
        let cfg = prep.cfg
        let horizon = cfg.execution == "next_open" ? 2 : 1
        let costs = sideCosts(cfg.rules, cfg.slippage)
        let feats = features(close: h.close, volume: h.volume)
        let (env, edgeList) = buildEnv(h, feats, train: (i0, split - 1), execution: cfg.execution, costs: costs)

        let ta = (i0..<split).first { feats[0][$0].isFinite && feats[1][$0].isFinite } ?? split
        let trainSpan = (ta, split - 1 - horizon)            // 训练用到的价格都在训练期以内
        let testSpan = (split, i1 - horizon)
        let steps = trainSpan.1 - trainSpan.0 + 1
        if steps < minTrainBars - 40 {
            throw BacktestError("训练期里可用的数据太少（该标的上市不久，或停牌太多），请换一段更长的区间。")
        }
        var notesExtra: [String] = []
        var episodes = requested
        if episodes * steps * monkeys > maxSteps {
            episodes = Swift.max(10, maxSteps / (steps * monkeys))
            notesExtra.append("区间较长，为了控制训练时间，训练轮数降到了 \(episodes) 轮。")
        }
        let finalEpisodes = episodes
        let marks = Set((1...checkpoints).map { k in
            Swift.max(1, Int((Double(finalEpisodes * k) / Double(checkpoints)).rounded(.toNearestOrEven)))
        })
        let rf = (Py.float(bt.riskFreePct) ?? 2.0) / 100.0

        let trained = try await exclusive { () throws -> Trained in
            var out = Trained()
            var qs: [[Double]] = []
            for k in 0..<monkeys {
                let (q, curve) = train(env, preset, span: trainSpan, episodes: finalEpisodes, seed: UInt64(seed * 1000 + k),
                                       checkpoints: marks, testSpan: testSpan)
                qs.append(q)
                out.curves.append(curve)
            }
            out.policies = qs.map(greedy)
            out.vote = (0..<nStates).map { s in out.policies.reduce(0) { $0 + $1[s] } * 2 > monkeys ? 1 : 0 }

            func evaluate(_ policy: [Int], _ lo: Int, _ hi: Int) throws -> (EngineResult, JSONObject) {
                let res = try Engine.run(h, target: targets(env, policy, lo, hi, n), config: cfg, i0: lo, i1: hi)
                return (res, metrics(prep, res, rf))
            }

            let (trainRes, trainM) = try evaluate(out.vote, i0, split - 1)
            let (testRes, testM) = try evaluate(out.vote, split, i1)
            (out.trainRes, out.trainM, out.testRes, out.testM) = (trainRes, trainM, testRes, testM)
            for (k, pol) in out.policies.enumerated() {
                let (_, mIn) = try evaluate(pol, i0, split - 1)
                let (_, mOut) = try evaluate(pol, split, i1)
                out.monkeyRows.append([
                    "name": .string(String(format: "猴%03d", k + 1)), "train_return_pct": mIn["total_return_pct"] ?? .null,
                    "test_return_pct": mOut["total_return_pct"] ?? .null, "test_trades": mOut["trades"] ?? .null,
                    "test_exposure_pct": mOut["exposure_pct"] ?? .null,
                ])
            }

            let testTarget = Array(targets(env, out.vote, split, i1, n)[split...i1])
            out.exposure = NP.mean(testTarget)
            var changes = 0.0, previous = 0.0
            for v in testTarget {
                changes += abs(v - previous)
                previous = v
            }
            out.switches = changes / Double(testTarget.count)
            var rng = NumpyRandom(seed: UInt64(seed + 99_991))
            for _ in 0..<randomMonkeys {
                let res = try Engine.run(h, target: randomTargets(&rng, n, split, i1, out.exposure, out.switches),
                                         config: cfg, i0: split, i1: i1)
                out.rand.append(((res.equity[res.equity.count - 1] / cfg.initialCapital - 1) * 100, res))
            }
            return out
        }
        guard let trainRes = trained.trainRes, let testRes = trained.testRes else {
            throw BacktestError("训练没有完成")
        }
        let trainM = trained.trainM, testM = trained.testM, exposure = trained.exposure, switches = trained.switches

        // 按收益排序（相同的保持原来的先后，和 Python 的 sort 一样）
        let rand = trained.rand.enumerated().sorted { a, b in
            a.element.0 != b.element.0 ? a.element.0 < b.element.0 : a.offset < b.offset
        }.map(\.element)
        let randReturns = rand.map(\.0)
        let voteReturn = testM["total_return_pct"]?.doubleValue
        var randomInfo: JSONObject = [
            "count": .int(randomMonkeys),
            "p10_pct": .double(Py.round(NP.percentile(randReturns, 10), 2)),
            "median_pct": .double(Py.round(NP.median(randReturns), 2)),
            "p90_pct": .double(Py.round(NP.percentile(randReturns, 90), 2)),
        ]
        // 一笔不买时，跟随机猴子比没有意义（网页上显示 --）
        if let voteReturn, exposure * 100 >= 1 {
            let beaten = Double(randReturns.filter { $0 < voteReturn }.count)
            randomInfo["beat_pct"] = .double(Py.round(beaten / Double(randReturns.count) * 100, 1))
        } else {
            randomInfo["beat_pct"] = .null
        }
        randomInfo["exposure_pct"] = .double(Py.round(exposure * 100, 1))
        randomInfo["switches_per_100_days"] = .double(Py.round(switches * 100, 2))
        let medianMonkey = rand[rand.count / 2].1

        let curves = trained.curves
        let points = curves[0].count
        let curve: JSONObject = [
            "episodes": .array((0..<points).map { .int(curves[0][$0].0) }),
            "train_return_pct": .array((0..<points).map { i in .double(Py.round(NP.mean(curves.map { $0[i].1 }), 2)) }),
            "test_return_pct": .array((0..<points).map { i in .double(Py.round(NP.mean(curves.map { $0[i].2 }), 2)) }),
        ]

        let currency = cfg.rules.currency
        let cur = ["CNY": "元", "HKD": "港元", "USD": "美元"][currency] ?? currency
        let capital = cfg.initialCapital
        let label = "强化学习·\(preset.title)"
        var params: JSONObject = ["preset": .string(preset.id), "episodes": .int(finalEpisodes), "monkeys": .int(monkeys),
                                  "seed": .int(seed), "train_ratio": .double(ratio)]
        if preset.id == "custom" { params["reward"] = .object(preset.knobValues()) }
        let strategy: JSONObject = ["name": "rl", "title": "强化学习", "params": .object(params), "description": .string(label)]
        let loDate = testRes.dates[0], hiDate = testRes.dates[testRes.dates.count - 1]
        let testEvents = h.events.filter { e in
            let d = e["date"]?.stringValue ?? ""
            return loDate <= d && d <= hiDate
        }
        let test = Runner.package(prep, bt, testRes, testM, strategy, .string(label), events: testEvents)
        let notes = prep.notes + notesExtra + makeNotes(preset, trainM, testM, trainRes, testRes, randomInfo,
                                                        trained.monkeyRows, cur, capital)
        var days = [Int](repeating: 0, count: nMarket)
        for t in stride(from: trainSpan.0, through: trainSpan.1, by: 1) { days[env.market[t]] += 1 }
        func ratios(_ values: [Double]) -> JSON { .array(values.map { .double(Py.round($0 / capital, 4)) }) }

        var out = JSONObject()
        out["type"] = "rl"
        out["symbol"] = .string(prep.sym.canonical)
        out["name"] = .string(prep.name)
        out["market"] = .string(prep.sym.market)
        out["market_name"] = test["market_name"] ?? .null
        out["kind"] = .string(prep.sym.kind)
        out["label"] = .string(label)
        out["preset"] = ["id": .string(preset.id), "title": .string(preset.title), "summary": .string(preset.summary),
                         "lesson": .string(preset.lesson), "reward": .object(preset.knobValues())]
        out["params"] = .object(params)
        out["train_period"] = ["start": .string(trainRes.dates[0]), "end": .string(trainRes.dates[trainRes.dates.count - 1]),
                               "bars": .int(trainRes.dates.count)]
        out["test_period"] = ["start": .string(loDate), "end": .string(hiDate), "bars": .int(testRes.dates.count)]
        out["settings"] = test["settings"] ?? .null
        out["features"] = .array(featureInfo(edgeList).map(JSON.object))
        out["vote"] = ["train": .object(headline(trainM)), "test": .object(headline(testM))]
        out["monkeys"] = .array(trained.monkeyRows.map(JSON.object))
        out["random"] = .object(randomInfo)
        out["curve"] = .object(curve)
        out["policy"] = .object(policyTable(trained.policies, trained.vote, days))
        out["series"] = ["dates": .array(testRes.dates.map(JSON.string)), "curves": [
            ["label": "猴群（多数表决）", "values": ratios(testRes.equity)],
            ["label": "随机猴子（中等运气的一只）", "values": ratios(medianMonkey.equity)],
            ["label": "买入持有（不计费用）", "benchmark": true, "values": ratios(testRes.benchmark)],
        ]]
        out["test"] = .object(test)
        out["notes"] = .array(notes.map(JSON.string))
        if let request {
            let t = trial(prep, bt, request, preset, episodes: requested, monkeys: monkeys, seed: seed, ratio: ratio,
                          sharpe: testM["sharpe"]?.doubleValue)
            out["provenance"] = ["data": [Records.fingerprint(prep)], "trials": [.object(t)],
                                 "targets": [.object(Records.target(t, label: "猴群在测试期的", equity: testRes.equity, initial: capital,
                                                                    ppy: cfg.rules.periodsPerYear, riskFree: rf))]]
        }
        return out
    }

    // MARK: - 结果整理

    static func metrics(_ prep: Runner.Prepared, _ res: EngineResult, _ rf: Double) -> JSONObject {
        var m = Metrics.compute(res.dates, res.equity, res.benchmark, res.position, res.trades, prep.cfg.initialCapital,
                                prep.cfg.rules.periodsPerYear, riskFree: rf)
        m["orders"] = .int(res.fills.count)
        return m
    }

    static func headline(_ m: JSONObject) -> JSONObject {
        var out = JSONObject()
        for key in ["total_return_pct", "annual_return_pct", "max_drawdown_pct", "sharpe", "trades", "win_rate_pct",
                    "exposure_pct", "orders"] {
            out[key] = m[key] ?? .null
        }
        let benchmark = m["benchmark"]
        out["benchmark_return_pct"] = benchmark?["total_return_pct"] ?? .null
        out["benchmark_max_drawdown_pct"] = benchmark?["max_drawdown_pct"] ?? .null
        out["benchmark_sharpe"] = benchmark?["sharpe"] ?? .null
        return out
    }

    static func formatEdge(_ v: Double, pct: Bool) -> String {
        pct ? Py.fixed(v * 100, 1, sign: true) + "%" : Py.fixed(v, 2) + " 倍"
    }

    static func featureInfo(_ edgeList: [(Double, Double)?]) -> [JSONObject] {
        zip(features, edgeList).map { f, e in
            var item: JSONObject = ["key": .string(f.key), "name": .string(f.name), "levels": .array(f.levels.map(JSON.string))]
            if let e {
                let a = formatEdge(e.0, pct: f.pct), b = formatEdge(e.1, pct: f.pct)
                item["text"] = .string("\(f.name)：\(f.levels[0]) < \(a) ≤ \(f.levels[1]) ≤ \(b) < \(f.levels[2])")
            } else {
                item["text"] = .string("\(f.name)：训练期数据不足以分档，全部算作「\(f.levels[1])」")
            }
            return item
        }
    }

    /// 策略表：27 种行情 × 4 种持仓状态下按哪个键（days：每种行情在训练期出现的天数）。
    static func policyTable(_ policies: [[Int]], _ vote: [Int], _ days: [Int]) -> JSONObject {
        var rows: [(days: Int, actions: [Int], row: JSONObject)] = []
        for m in 0..<nMarket {
            let lv = [m / (levelCount * levelCount), (m / levelCount) % levelCount, m % levelCount]
            let label = zip(features, lv).map { "\($0.short)\($0.levels[$1])" }.joined(separator: "·")
            let actions = (0..<nPos).map { vote[m * nPos + $0] }
            let votes = (0..<nPos).map { p in policies.reduce(0) { $0 + $1[m * nPos + p] } }
            rows.append((days[m], actions, [
                "market": .int(m), "label": .string(label), "levels": .array(lv.map(JSON.int)), "train_days": .int(days[m]),
                "actions": .array(actions.map(JSON.int)), "votes": .array(votes.map(JSON.int)),
            ]))
        }
        let common = rows.filter { $0.days >= 5 }
        func count(_ col: Int, _ act: Int) -> Int { common.filter { $0.actions[col] == act }.count }
        let summary = [
            "空仓时：训练期里常见的 \(common.count) 种行情中，有 \(count(0, 1)) 种会买入。",
            "持仓赚钱时：\(count(1, 0)) 种行情下会卖出落袋，其余继续拿着。",
            "持仓小亏时：\(count(2, 0)) 种行情下会卖出。",
            "持仓亏损超过 4% 时：\(count(3, 0)) 种行情下会卖出（止损），\(count(3, 1)) 种继续扛着。",
        ]
        // 按训练期出现的天数从多到少（天数一样的保持原来的先后，和 Python 的 sort 一样）
        let sorted = rows.enumerated().sorted { a, b in
            a.element.days != b.element.days ? a.element.days > b.element.days : a.offset < b.offset
        }.map { JSON.object($0.element.row) }
        return ["pos_states": .array(posStates.map(JSON.string)), "rows": .array(sorted),
                "summary": .array(summary.map(JSON.string)),
                "note": "表里是多数表决后的选择；训练期里出现不到 5 天的行情，猴子基本没练过，遇到时默认空仓（持仓时则卖出）。"]
    }

    /// 年化收益比同期买入持有高多少个百分点。
    static func yearlyEdge(_ m: JSONObject) -> Double? {
        guard let a = m["annual_return_pct"]?.doubleValue, let b = m["benchmark"]?["annual_return_pct"]?.doubleValue else {
            return nil
        }
        return a - b
    }

    static func moreLess(_ edge: Double) -> String {
        "\(edge >= 0 ? "多赚" : "少赚") \(Py.fixed(abs(edge), 1)) 个百分点"
    }

    static func makeNotes(_ preset: Preset, _ voteTrain: JSONObject, _ voteTest: JSONObject, _ trainRes: EngineResult,
                          _ testRes: EngineResult, _ randomInfo: JSONObject, _ monkeys: [JSONObject], _ cur: String,
                          _ capital: Double) -> [String] {
        var notes: [String] = []
        let tr = voteTrain["total_return_pct"]?.doubleValue, te = voteTest["total_return_pct"]?.doubleValue
        let bh = voteTest["benchmark"]?["total_return_pct"]?.doubleValue
        // 两段长短不同、牛熊也不同：比"每年比买入持有多赚多少"，而不是直接比总收益
        let edgeTrain = yearlyEdge(voteTrain), edgeTest = yearlyEdge(voteTest)
        if let edgeTrain, let edgeTest, edgeTrain - edgeTest > overfitGap {
            notes.append("训练期每年比买入持有\(moreLess(edgeTrain))，测试期\(moreLess(edgeTest))：在见过的行情上表现好、"
                         + "换到没见过的行情就变差，这是过拟合（把偶然的波动当成了规律）。请以测试期为准。")
        } else if let tr, let te {
            notes.append("训练期收益 \(Py.fixed(tr, 1, sign: true))%，测试期 \(Py.fixed(te, 1, sign: true))%（两段长短不同，不能直接比总收益）。"
                         + "请以测试期（猴子没见过的行情）为准。")
        }
        if let te, let bh {
            notes.append("测试期同期买入持有 \(Py.fixed(bh, 1, sign: true))%（不计费用）；猴群\(te > bh ? "跑赢了" : "没有跑赢")买入持有。")
        }
        let beat = randomInfo["beat_pct"]?.doubleValue
        let exposureValue = voteTest["exposure_pct"] ?? .null
        let exposure = exposureValue.doubleValue
        if let beat, (exposure ?? 0) >= 1 {           // 一笔不买时，跟随机猴子比没有意义
            let verdict: String
            if beat < 50 {
                verdict = "比一半的随机猴子还差，学到的东西很可能不比运气强。"
            } else if beat < 70 {
                verdict = "跟随机按键差不多，看不出学到了真本事。"
            } else {
                verdict = "跑赢多数随机猴子也只说明这段历史，样本有限，不代表以后。"
            }
            notes.append("在 \(Py.str(randomInfo["count"] ?? .null)) 只随机按键的猴子里（持仓时间和买卖频率跟猴群差不多），"
                         + "猴群跑赢了 \(Py.fixed(beat, 0))%。\(verdict)")
        }
        if let exposure, exposure < 5 {
            notes.append("猴群在测试期几乎没有持仓（持仓时间 \(Py.str(exposureValue))%）：它学会了「只要不买，就不会亏」。")
        }
        if preset.realized {
            let closed = (trainRes.trades + testRes.trades).filter { !($0["open"]?.boolValue ?? false) }
            let pnl: (JSONObject) -> Double = { $0["pnl"]?.doubleValue ?? 0 }
            let bars: (JSONObject) -> Double = { $0["bars"]?.doubleValue ?? 0 }
            let lose = closed.filter { pnl($0) <= 0 }.map(bars)
            let win = closed.filter { pnl($0) > 0 }.map(bars)
            if !lose.isEmpty && !win.isEmpty {
                let meanLose = NP.mean(lose), meanWin = NP.mean(win)
                notes.append("训练期和测试期里，亏损的交易平均拿了 \(Py.fixed(meanLose, 1)) 天才卖，赚钱的平均只拿 \(Py.fixed(meanWin, 1)) 天"
                             + (meanLose > meanWin ? "——赚一点就跑、亏了死扛，正是这套奖励规则教出来的。" : "。"))
            } else if !win.isEmpty {
                notes.append("卖出的 \(win.count) 笔交易全是赚钱的：猴子只在赚钱时卖，亏了就一直拿着——正是这套奖励规则教出来的。")
            }
            if testRes.trades.contains(where: { ($0["open"]?.boolValue ?? false) && pnl($0) < 0 }) {
                notes.append("测试期结束时还扛着一笔浮亏没卖——按这套规则，不卖就不算亏。")
            }
        }
        if preset.costMult > 1 {
            notes.append("训练时把手续费和滑点按 \(Py.general(preset.costMult)) 倍算，只是为了逼猴子少买卖；"
                         + "上面的成绩都按真实费用算（测试期手续费 \(Py.thousands(testRes.fees)) \(cur)）。")
        }
        if preset.costMult == 0 && testRes.fees != 0 {
            notes.append("训练时没算交易成本；测试期按真实规则成交 \(testRes.fills.count) 笔，手续费 \(Py.thousands(testRes.fees)) \(cur)"
                         + "（约占初始资金的 \(Py.fixed(testRes.fees / capital * 100, 1))%），还没算滑点。")
        }
        let rets = monkeys.compactMap { $0["test_return_pct"]?.doubleValue }
        if rets.count > 1, Py.max(rets) - Py.min(rets) >= 5 {
            notes.append("\(rets.count) 只猴子各自的测试期收益从 \(Py.fixed(Py.min(rets), 1, sign: true))% 到 "
                         + "\(Py.fixed(Py.max(rets), 1, sign: true))%：同样的数据、只换随机种子，结果就能差这么多。")
        }
        notes.append("以上都是对历史的模拟，不代表未来，也不是买卖建议。")
        return notes
    }

    /// 给大模型看的精简版：去掉逐日序列和完整的策略表。
    public static func summarize(_ result: JSONObject) -> JSONObject {
        var out = JSONObject()
        for key in ["symbol", "name", "market_name", "label", "params", "train_period", "test_period", "vote", "monkeys",
                    "random", "notes"] {
            out[key] = result[key] ?? .null
        }
        let preset = result["preset"]
        out["preset"] = .object(JSONObject(["id", "title", "summary", "lesson"].map { ($0, preset?[$0] ?? .null) }))
        out["features"] = .array((result["features"]?.arrayValue ?? []).map { $0["text"] ?? .null })
        out["learned"] = result["policy"]?["summary"] ?? .null
        let settings = result["settings"]
        out["settings"] = .object(JSONObject(["initial_capital", "currency", "execution_text", "slippage_pct", "rules"]
            .map { ($0, settings?[$0] ?? .null) }))
        let c = result["curve"]
        let episodes = c?["episodes"]?.arrayValue ?? []
        if !episodes.isEmpty {
            func point(_ i: Int) -> JSON {
                ["episode": episodes[i], "train_return_pct": c?["train_return_pct"]?[i] ?? .null,
                 "test_return_pct": c?["test_return_pct"]?[i] ?? .null]
            }
            out["learning_curve"] = ["first": point(0), "last": point(episodes.count - 1)]
        }
        return out
    }
}
