import Foundation

/// 从「未复权价 + 数据源前复权价」推导涨跌幅复权因子。对应 Python 版 stockagent/data/adjust.py，逐步照抄
/// （包括 numpy 的求和顺序），结果逐位一致；对照素材是 expected/adjust.json 和真实行情的回放。
///
/// 为什么不直接用数据源的前复权价：腾讯、东方财富的前复权是「加减法」口径（历史价直接减去之后的累计分红），
/// 分红多的股票越早的价格被压得越低，日涨跌幅被放大，甚至出现负价。
///
/// 做法：两次除权除息之间，数据源复权价 q 与未复权价 r 是同一条直线 q = a·r + b。把整段历史切成若干直线段，
/// 段与段的交界就是除权除息日；由相邻两段的 (a, b) 算出该日的除权参考价，得到乘法因子 g = 参考价 / 前收盘价。
/// 因子连乘后，复权价 = 未复权价 × 因子，日收益率和交易所公布的涨跌幅一致（含分红再投资）。
///
/// 坏点：腾讯的前复权价偶尔有几天的个别价位算错（2009 年 5~6 月、2011 年 12 月中旬尤其多）。切分时要求每个点
/// 都在直线上（切出来的段不会跨过真除权）；合并相邻段时只要求每天至少 minGood 个价位在线上；整天都错的，
/// 前后两段同一条直线就跳过（最多 glitchDays 天）。详见 Python 版文件开头和 CLAUDE.md。
public struct AdjustResult {
    /// 每根 K 线的乘法因子，最新一根为 1
    public var factor: [Double]
    /// 除权日的下标和当天的折算比例
    public var events: [(index: Int, ratio: Double)] = []
    /// total_return | vendor | raw
    public var quality = "total_return"
    public var note = ""
}

public enum Adjust {
    /// 一天的开高低收里至少这么多个在直线上，就算这天属于这条直线
    public static let minGood = 2
    /// 整天都对不上的坏点：前后两段是同一条直线时，中间最多跳过这么多天
    public static let glitchDays = 20

    typealias Segment = (lo: Int, hi: Int, a: Double?, b: Double)

    /// raw、vendor：每行开高低收 4 个价；vendor 里缺失的行是 NaN。
    public static func deriveFactors(raw: [[Double]], vendor: [[Double]]?, decimals: Int = 3) -> AdjustResult {
        let n = raw.count
        var factor = [Double](repeating: 1, count: n)
        guard let vendor, n > 0 else {
            return AdjustResult(factor: factor, quality: "raw", note: "数据源没有提供复权价，使用未复权价格")
        }
        let valid = vendor.map { row in !row.contains { $0.isNaN } }
        let validCount = valid.filter { $0 }.count
        if validCount < max(2, Int(0.9 * Double(n))) {
            return AdjustResult(factor: factor, quality: "raw", note: "复权价缺失较多，使用未复权价格")
        }
        let idx = valid.indices.filter { valid[$0] }
        let r = Rows(idx.map { raw[$0] })
        let q = Rows(idx.map { vendor[$0] })

        let segs = segments(r, q, decimals)
        if segs.count > max(8, idx.count / 12) {
            // 切得过碎说明数据源复权价不是分段线性的（或精度太低），不强行推导
            if q.flat.allSatisfy({ $0 > 0 }) {
                let f = (0..<r.count).map { q[$0, 3] / r[$0, 3] }
                let last = f[f.count - 1]
                for (k, i) in idx.enumerated() { factor[i] = f[k] / last }
                return AdjustResult(factor: fill(factor, valid), quality: "vendor", note: "复权因子推导不稳定，退回数据源前复权价")
            }
            return AdjustResult(factor: [Double](repeating: 1, count: n), quality: "raw", note: "复权因子推导失败，使用未复权价格")
        }

        // 从最新一段往回连乘
        var events: [(index: Int, ratio: Double)] = []
        var segFactor = [Double](repeating: 1, count: segs.count)
        var aNew = segs[segs.count - 1].a
        var bNew = segs[segs.count - 1].b
        if aNew == nil {
            let lo = segs[segs.count - 1].lo
            aNew = 1.0
            bNew = NP.mean(q.rowsFlat(lo, q.count - 1)) - NP.mean(r.rowsFlat(lo, r.count - 1))
        }
        var i = segs.count - 2
        while i >= 0 {
            let (lo, hi, aOldMaybe, bOld0) = segs[i]
            var aOld = aOldMaybe
            var bOld = bOld0
            if aOld == nil {                    // 没有价格波动的小段：假定只有现金分红（斜率不变）
                aOld = aNew
                bOld = NP.mean(q.rowsFlat(lo, hi)) - aOld! * NP.mean(r.rowsFlat(lo, hi))
            }
            let p = r[hi, 3]                    // 除权日前一交易日的未复权收盘价
            var g: Double
            if let an = aNew, an != 0, p != 0 {
                g = (aOld! * p + bOld - bNew) / (an * p)
            } else {
                g = 1.0
            }
            if !g.isFinite || g <= 1e-4 || g > 1e4 {
                return AdjustResult(factor: [Double](repeating: 1, count: n), quality: "raw",
                                    note: "复权因子出现异常值，使用未复权价格")
            }
            if abs(g - 1.0) < 1e-6 { g = 1.0 }
            segFactor[i] = segFactor[i + 1] * g
            if g != 1.0 { events.append((idx[segs[i + 1].lo], g)) }
            aNew = aOld
            bNew = bOld
            i -= 1
        }
        for (k, seg) in segs.enumerated() {
            for j in idx[seg.lo]...idx[seg.hi] { factor[j] = segFactor[k] }
        }
        events.sort { $0.index < $1.index }
        return AdjustResult(factor: fill(factor, valid), events: events, quality: "total_return")
    }

    /// 复权价缺失的日子沿用下一个有效交易日的因子。
    static func fill(_ factor: [Double], _ valid: [Bool]) -> [Double] {
        guard valid.contains(false) else { return factor }
        var out = factor
        var next: Double?
        for i in stride(from: out.count - 1, through: 0, by: -1) {
            if valid[i] {
                next = out[i]
            } else if let next {
                out[i] = next
            }
        }
        return out
    }

    // MARK: - 直线拟合

    /// 最小二乘拟合 q = a·r + b；价格没有波动时 a 不可辨识，返回 (nil, 均值差)。r、q 是摊平的一维数组。
    static func fit(_ r: [Double], _ q: [Double]) -> (Double?, Double) {
        let rm = NP.mean(r), qm = NP.mean(q)
        let variance = NP.sum(r.map { ($0 - rm) * ($0 - rm) })
        if variance < 1e-12 * max(1.0, rm * rm) * Double(r.count) {
            return (nil, qm - rm)
        }
        var cross = [Double](repeating: 0, count: r.count)
        for i in r.indices { cross[i] = (r[i] - rm) * (q[i] - qm) }
        let a = NP.sum(cross) / variance
        return (a, qm - a * rm)
    }

    /// 四舍五入误差 + 相对容差；小于万分之二的差异对回测没有意义
    static func tolerance(_ x: Double, _ decimals: Int) -> Double {
        1.2 * pow(10.0, Double(-decimals)) + 2e-4 * abs(x)
    }

    /// 每个点是否在直线 a·r + b 上（a 为 nil 时按 1 算）。
    static func onLine(_ r: [Double], _ q: [Double], _ a: Double?, _ b: Double, _ decimals: Int) -> [Bool] {
        let slope = a ?? 1.0
        let base = 1.2 * pow(10.0, Double(-decimals))
        return r.indices.map { abs(q[$0] - (slope * r[$0] + b)) <= base + 2e-4 * abs(r[$0]) }
    }

    /// r、q 是若干天摊平的开高低收（每天 4 个）。允许个别价位对不上：每天至少 minGood 个价位在直线上；
    /// 直线只用对得上的点拟合。
    static func robustLine(_ rf: [Double], _ qf: [Double], _ decimals: Int) -> (Bool, Double?, Double) {
        let days = rf.count / 4
        var (a, b) = fit(rf, qf)
        var good = onLine(rf, qf, a, b, decimals)
        if !good.contains(false) || days < 2 { return (!good.contains(false), a, b) }
        // 坏点会把最小二乘拉偏，初值用不怕坏点的估计：抽样两两连线斜率的中位数，截距取中位数
        let step = max(1, rf.count / 120)
        let rs = stride(from: 0, to: rf.count, by: step).map { rf[$0] }
        let qs = stride(from: 0, to: qf.count, by: step).map { qf[$0] }
        var slopes: [Double] = []
        var used = 0
        for i in 0..<rs.count {
            for j in (i + 1)..<max(i + 1, rs.count) {
                let dr = rs[j] - rs[i]
                if abs(dr) > 1e-9 {
                    used += 1
                    slopes.append((qs[j] - qs[i]) / dr)
                }
            }
        }
        let a0: Double? = used >= 3 ? NP.median(slopes) : nil
        let slope0 = a0 ?? 1.0
        b = NP.median(rf.indices.map { qf[$0] - slope0 * rf[$0] })
        a = a0
        good = onLine(rf, qf, a, b, decimals)
        for _ in 0..<3 {
            if good.filter({ $0 }).count < 2 { break }
            let rg = rf.indices.filter { good[$0] }.map { rf[$0] }
            let qg = qf.indices.filter { good[$0] }.map { qf[$0] }
            (a, b) = fit(rg, qg)
            if a == nil { a = a0 }
            let new = onLine(rf, qf, a, b, decimals)
            if new == good { break }
            good = new
        }
        var minPerDay = Int.max
        for d in 0..<days {
            var count = 0
            for k in 0..<4 where good[d * 4 + k] { count += 1 }
            minPerDay = min(minPerDay, count)
        }
        return (minPerDay >= minGood, a, b)
    }

    // MARK: - 切分与合并

    /// 递归切分：返回按时间升序的 (起, 止, a, b)，起止为含端点的下标。
    static func segments(_ raw: Rows, _ ven: Rows, _ decimals: Int) -> [Segment] {
        let n = raw.count
        // 以「天」为单位的前缀和，每天 4 个点（开高低收）
        func prefix(_ value: (Int) -> Double) -> [Double] {
            var out = [Double](repeating: 0, count: n + 1)
            var acc = 0.0
            for i in 0..<n {
                acc = i == 0 ? value(0) : acc + value(i)
                out[i + 1] = acc
            }
            return out
        }
        func rowSum(_ f: (Int) -> Double) -> Double { ((f(0) + f(1)) + f(2)) + f(3) }
        let sr = prefix { i in rowSum { raw[i, $0] } }
        let sq = prefix { i in rowSum { ven[i, $0] } }
        let srr = prefix { i in rowSum { raw[i, $0] * raw[i, $0] } }
        let sqq = prefix { i in rowSum { ven[i, $0] * ven[i, $0] } }
        let srq = prefix { i in rowSum { raw[i, $0] * ven[i, $0] } }

        /// 区间 [lo, hi)（按天）的直线拟合残差平方和
        func sse(_ lo: Int, _ hi: Int) -> Double {
            var cnt = Double(hi - lo) * 4.0
            if cnt <= 0 { cnt = 1.0 }
            let r1 = sr[hi] - sr[lo], q1 = sq[hi] - sq[lo]
            let crr = (srr[hi] - srr[lo]) - r1 * r1 / cnt
            let cqq = (sqq[hi] - sqq[lo]) - q1 * q1 / cnt
            let crq = (srq[hi] - srq[lo]) - r1 * q1 / cnt
            let res = cqq - (crr > 1e-9 ? crq * crq / crr : 0.0)
            return res.isNaN ? res : max(res, 0.0)
        }

        /// [lo, hi] 这些天能否用同一条直线解释（每个点的误差都在舍入容差内）
        func check(_ lo: Int, _ hi: Int) -> (Bool, Double?, Double) {
            let r = raw.rowsFlat(lo, hi), q = ven.rowsFlat(lo, hi)
            let (a, b) = fit(r, q)
            return (!onLine(r, q, a, b, decimals).contains(false), a, b)
        }

        var out: [Segment] = []
        var stack = [(0, n - 1)]
        while let (lo, hi) = stack.popLast() {
            let (ok, a, b) = check(lo, hi)
            if ok || lo == hi {
                out.append((lo, hi, a, b))
                continue
            }
            // 新段从第 k 天开始：取两边残差平方和最小的 k（并列取最早的；有 NaN 时取第一个 NaN，和 numpy 一样）
            var bestK = lo + 1
            var best = Double.infinity
            for k in (lo + 1)...hi {
                let cost = sse(lo, k) + sse(k, hi + 1)
                if cost.isNaN {
                    bestK = k
                    break
                }
                if cost < best {
                    best = cost
                    bestK = k
                }
            }
            stack.append((lo, bestK - 1))
            stack.append((bestK, hi))
        }
        out.sort { $0.lo < $1.lo }

        // 贪心二分不保证每一刀都切在真正的除权日上，坏点也会被切成小段：把其实同属一条直线的相邻段并回去。
        // 反复合并到不再变化。
        var merged = out
        var changed = true
        while changed {
            changed = false
            var i = 0
            while i < merged.count - 1 {
                let lo = merged[i].lo, hi = merged[i + 1].hi
                let (ok, a, b) = robustLine(raw.rowsFlat(lo, hi), ven.rowsFlat(lo, hi), decimals)
                if ok {
                    merged.replaceSubrange(i...(i + 1), with: [(lo, hi, a, b)])
                    changed = true
                } else {
                    i += 1
                }
            }
        }
        return skipGlitchDays(merged, raw, ven, decimals)
    }

    /// 整天都对不上的坏点：夹在两段之间、合计不超过 glitchDays 天的几小段，如果去掉它们后前后两段能用同一条直线
    /// 解释（真正的除权会让前后两段换线，不可能做到），就并成一段，这几天的复权价不参与拟合。
    static func skipGlitchDays(_ input: [Segment], _ raw: Rows, _ ven: Rows, _ decimals: Int) -> [Segment] {
        var segs = input
        var skipped = [Bool](repeating: false, count: raw.count)
        var i = 1
        while i < segs.count - 1 {
            var merged = false
            for j in i..<(segs.count - 1) {
                if segs[j].hi - segs[i].lo + 1 > glitchDays { break }
                let left = segs[i - 1], right = segs[j + 1]
                let days = (Array(left.lo...left.hi) + Array(right.lo...right.hi)).filter { !skipped[$0] }
                let (ok, a, b) = robustLine(raw.select(days), ven.select(days), decimals)
                if ok {
                    for d in segs[i].lo...segs[j].hi { skipped[d] = true }
                    segs.replaceSubrange((i - 1)...(j + 1), with: [(left.lo, right.hi, a, b)])
                    merged = true
                    break
                }
            }
            if !merged { i += 1 }
        }
        return segs
    }
}

/// 若干天的开高低收，按行摊平存放（第 i 天的第 k 个价在 flat[i * 4 + k]）。
struct Rows {
    let flat: [Double]
    var count: Int { flat.count / 4 }

    init(_ rows: [[Double]]) {
        var flat: [Double] = []
        flat.reserveCapacity(rows.count * 4)
        for row in rows { flat.append(contentsOf: row.prefix(4)) }
        self.flat = flat
    }

    subscript(i: Int, k: Int) -> Double { flat[i * 4 + k] }

    /// 第 lo 到 hi 天（含）摊平
    func rowsFlat(_ lo: Int, _ hi: Int) -> [Double] { Array(flat[(lo * 4)..<((hi + 1) * 4)]) }

    /// 挑出这些天，摊平
    func select(_ days: [Int]) -> [Double] {
        var out: [Double] = []
        out.reserveCapacity(days.count * 4)
        for d in days { out.append(contentsOf: flat[(d * 4)..<(d * 4 + 4)]) }
        return out
    }
}
