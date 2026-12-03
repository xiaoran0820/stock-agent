import Foundation

/// 和 numpy 一样算的基础函数。求和顺序都照抄（numpy 用分块的成对求和），结果和 Python 版逐位一致；
/// 对照素材在 Tests/…/Fixtures/expected/numerics.json。
public enum NP {
    /// numpy 的 sum（float64）：从 0 开始，加上整段的成对求和。
    public static func sum(_ a: [Double]) -> Double {
        a.withUnsafeBufferPointer { 0.0 + pairwise($0, 0, $0.count) }
    }

    public static func sum(_ a: ArraySlice<Double>) -> Double {
        a.withUnsafeBufferPointer { 0.0 + pairwise($0, 0, $0.count) }
    }

    /// numpy 的 mean：sum / 个数。
    public static func mean(_ a: [Double]) -> Double { sum(a) / Double(a.count) }
    public static func mean(_ a: ArraySlice<Double>) -> Double { sum(a) / Double(a.count) }

    /// numpy 的成对求和（loops_utils.h 里的 pairwise_sum）：不到 8 个顺序加；128 个以内用 8 路累加；
    /// 再多就对半分（分点取 8 的倍数）递归。
    static func pairwise(_ a: UnsafeBufferPointer<Double>, _ start: Int, _ n: Int) -> Double {
        if n < 8 {
            var res = -0.0
            for i in 0..<n { res += a[start + i] }
            return res
        } else if n <= 128 {
            var r0 = a[start], r1 = a[start + 1], r2 = a[start + 2], r3 = a[start + 3]
            var r4 = a[start + 4], r5 = a[start + 5], r6 = a[start + 6], r7 = a[start + 7]
            var i = 8
            let end = n - n % 8
            while i < end {
                let p = start + i
                r0 += a[p]; r1 += a[p + 1]; r2 += a[p + 2]; r3 += a[p + 3]
                r4 += a[p + 4]; r5 += a[p + 5]; r6 += a[p + 6]; r7 += a[p + 7]
                i += 8
            }
            var res = ((r0 + r1) + (r2 + r3)) + ((r4 + r5) + (r6 + r7))
            while i < n {
                res += a[start + i]
                i += 1
            }
            return res
        } else {
            var n2 = n / 2
            n2 -= n2 % 8
            return pairwise(a, start, n2) + pairwise(a, start + n2, n - n2)
        }
    }

    /// numpy 的 median：有 NaN 时是 NaN；偶数个取中间两个的平均。
    public static func median(_ a: [Double]) -> Double {
        guard !a.isEmpty else { return .nan }
        if a.contains(where: { $0.isNaN }) { return .nan }
        let sorted = a.sorted()
        let n = sorted.count
        if n % 2 == 1 { return sorted[n / 2] }
        return (-0.0 + sorted[n / 2 - 1] + sorted[n / 2]) / 2
    }

    /// numpy 的 quantile（默认的 linear 插值）：排好序后在 (n-1)·q 处线性插值。a 不能有 NaN。
    public static func quantile(_ a: [Double], _ q: Double) -> Double {
        quantile(sorted: a.sorted(), q)
    }

    /// numpy 的 percentile：先把百分数除以 100，再同 quantile。
    public static func percentile(_ a: [Double], _ p: Double) -> Double {
        quantile(sorted: a.sorted(), p / 100)
    }

    /// 已排好序的数组上的 quantile。插值照 numpy 的 _lerp 写：t ≥ 0.5 时从右端点往回算（b - (b-a)·(1-t)），
    /// 否则从左端点往前算（a + (b-a)·t），结果才和 numpy 逐位一样。
    public static func quantile(sorted s: [Double], _ q: Double) -> Double {
        let n = s.count
        guard n > 0 else { return .nan }
        let virtual = Double(n - 1) * q
        var previous = virtual.rounded(.down)
        var left = 0, right = 0
        if virtual >= Double(n - 1) {
            (left, right, previous) = (n - 1, n - 1, -1)        // numpy 这时两边都取最后一个（下标 -1）
        } else if virtual < 0 {
            (left, right, previous) = (0, 0, 0)
        } else {
            left = Int(previous)
            right = left + 1
        }
        let t = virtual - previous
        let a = s[left], b = s[right]
        let diff = b - a
        return t >= 0.5 ? b - diff * (1 - t) : a + diff * t
    }

    /// numpy 的 cumsum：顺序累加。
    public static func cumsum(_ a: [Double]) -> [Double] {
        var out = [Double](repeating: 0, count: a.count)
        var acc = 0.0
        for i in a.indices {
            acc = i == 0 ? a[0] : acc + a[i]
            out[i] = acc
        }
        return out
    }
}

/// 和 pandas 一样算的序列函数。缺失值是 NaN。滚动均值、方差、指数平均照抄 pandas 3.1 的写法
/// （pandas/_libs/window/aggregations.pyx：带补偿的累加、连续相同值时直接给出该值、数值不稳定时整窗重算），
/// 结果和 Python 版逐位一致。pandas 是 BSD 3-Clause 许可。
///
/// 注意乘加：pandas 在 Apple 芯片上编译时，形如 a * b + c 的表达式被合成了一条乘加指令（只舍入一次），
/// 这里用 addingProduct 照做。对照素材是在 Apple 芯片的 Mac 上生成的；别的平台上的 pandas 可能没有合成，
/// 末位会有差别（远小于对照的容差 1e-9）。
public enum PD {
    // MARK: 滚动窗口

    /// rolling(n, min_periods).mean()
    public static func rollingMean(_ values: [Double], _ window: Int, minPeriods: Int? = nil) -> [Double] {
        let minp = minPeriods ?? window
        let n = values.count
        var out = [Double](repeating: .nan, count: n)
        var sum = 0.0, compAdd = 0.0, compRemove = 0.0
        var nobs = 0, negCount = 0, sameCount = 0
        var prev = 0.0

        func add(_ v: Double) {
            guard !v.isNaN else { return }
            nobs += 1
            let y = v - compAdd
            let t = sum + y
            compAdd = t - sum - y
            sum = t
            if v.sign == .minus { negCount += 1 }
            if v == prev { sameCount += 1 } else { sameCount = 1 }
            prev = v
        }
        func remove(_ v: Double) {
            guard !v.isNaN else { return }
            nobs -= 1
            let y = -v - compRemove
            let t = sum + y
            compRemove = t - sum - y
            sum = t
            if v.sign == .minus { negCount -= 1 }
        }

        for i in 0..<n {
            let s = max(0, i - window + 1), e = i + 1
            if i == 0 || s >= i {                       // 新窗口和上一个不重叠：重新开始
                prev = values[s]
                sameCount = 0
                sum = 0; compAdd = 0; compRemove = 0
                nobs = 0; negCount = 0
                for j in s..<e { add(values[j]) }
            } else {
                let prevStart = max(0, i - window)
                for j in prevStart..<s { remove(values[j]) }
                add(values[i])
            }
            if nobs >= minp && nobs > 0 {
                var result = sum / Double(nobs)
                if sameCount >= nobs {
                    result = prev
                } else if negCount == 0 && result < 0 {
                    result = 0
                } else if negCount == nobs && result > 0 {
                    result = 0
                }
                out[i] = result
            }
        }
        return out
    }

    /// rolling(n, min_periods).var(ddof)：Welford 算法加补偿累加，照抄 pandas 3.1 的 roll_var。
    /// 增删一个值后离差平方和骤减（可能是相减抵消掉了有效数字）时，这个窗口从头重算。
    /// 离差平方和的更新在 pandas 编译出来的代码里是乘加指令（FMA），这里同样用 addingProduct。
    public static func rollingVar(_ values: [Double], _ window: Int, minPeriods: Int? = nil, ddof: Int = 1) -> [Double] {
        let minp = max(minPeriods ?? window, 1)
        let invCondTol = Double.ulpOfOne * 1e3
        let n = values.count
        var out = [Double](repeating: .nan, count: n)
        var mean = 0.0, ssqdm = 0.0, nobs = 0.0, compAdd = 0.0, compRemove = 0.0
        var unstable = false

        func add(_ v: Double) {
            guard !v.isNaN else { return }
            let prevM2 = ssqdm
            nobs += 1
            let prevMean = mean - compAdd
            let y = v - compAdd
            let t = y - mean
            compAdd = t + mean - y
            mean = nobs != 0 ? mean + t / nobs : 0
            ssqdm = ssqdm.addingProduct(v - prevMean, v - mean)
            if prevM2 * invCondTol > ssqdm { unstable = true }
        }
        func remove(_ v: Double) {
            guard !v.isNaN else { return }
            let prevM2 = ssqdm
            nobs -= 1
            if nobs != 0 {
                let prevMean = mean - compRemove
                let y = v - compRemove
                let t = y - mean
                compRemove = t + mean - y
                mean = mean - t / nobs
                ssqdm = ssqdm.addingProduct(-(v - prevMean), v - mean)
                if prevM2 * invCondTol > ssqdm { unstable = true }
            } else {
                mean = 0
                ssqdm = 0
                unstable = false
            }
        }

        for i in 0..<n {
            let s = max(0, i - window + 1), e = i + 1
            let recompute = i == 0 || s >= i
            if !recompute {
                for j in max(0, i - window)..<s { remove(values[j]) }
                add(values[i])
            }
            if recompute || unstable {
                mean = 0; ssqdm = 0; nobs = 0; compAdd = 0; compRemove = 0
                for j in s..<e { add(values[j]) }
                unstable = false
            }
            if nobs >= Double(minp) && nobs > Double(ddof) {
                out[i] = ssqdm / (nobs - Double(ddof))
            }
        }
        return out
    }

    /// rolling(n, min_periods).std(ddof)：方差开根号，负数（舍入误差）当 0。
    public static func rollingStd(_ values: [Double], _ window: Int, minPeriods: Int? = nil, ddof: Int = 1) -> [Double] {
        rollingVar(values, window, minPeriods: minPeriods, ddof: ddof).map { $0.isNaN ? .nan : ($0 < 0 ? 0 : $0.squareRoot()) }
    }

    public static func rollingMin(_ values: [Double], _ window: Int, minPeriods: Int? = nil) -> [Double] {
        rollingExtreme(values, window, minPeriods: minPeriods ?? window, pickMax: false)
    }

    public static func rollingMax(_ values: [Double], _ window: Int, minPeriods: Int? = nil) -> [Double] {
        rollingExtreme(values, window, minPeriods: minPeriods ?? window, pickMax: true)
    }

    private static func rollingExtreme(_ values: [Double], _ window: Int, minPeriods: Int, pickMax: Bool) -> [Double] {
        let n = values.count
        var out = [Double](repeating: .nan, count: n)
        for i in 0..<n {
            var best = Double.nan
            var count = 0
            for j in max(0, i - window + 1)...i {
                let v = values[j]
                guard !v.isNaN else { continue }
                count += 1
                if best.isNaN || (pickMax ? v > best : v < best) { best = v }
            }
            if count >= max(minPeriods, 1) { out[i] = best }
        }
        return out
    }

    // MARK: 指数平均

    /// ewm(span=n, adjust=False).mean()
    public static func ewmSpan(_ values: [Double], span: Double) -> [Double] {
        ewm(values, com: (span - 1) / 2)
    }

    /// ewm(alpha=a, adjust=False).mean()：pandas 先换算成 com = (1 - a) / a，再用 1 / (1 + com)。
    public static func ewmAlpha(_ values: [Double], alpha: Double) -> [Double] {
        ewm(values, com: (1 - alpha) / alpha)
    }

    /// pandas 的 ewm（adjust=False，ignore_na=False，min_periods=1）。
    static func ewm(_ values: [Double], com: Double) -> [Double] {
        let n = values.count
        guard n > 0 else { return [] }
        let alpha = 1.0 / (1.0 + com)
        let oldWtFactor = 1.0 - alpha
        let newWt = alpha
        var out = [Double](repeating: .nan, count: n)
        var weighted = values[0]
        var nobs = weighted.isNaN ? 0 : 1
        out[0] = nobs >= 1 ? weighted : .nan
        var oldWt = 1.0
        for i in 1..<n {
            let cur = values[i]
            let isObservation = !cur.isNaN
            if isObservation { nobs += 1 }
            if !weighted.isNaN {
                oldWt *= oldWtFactor
                if isObservation {
                    if weighted != cur {
                        // pandas 在 Apple 芯片上编译时，这一行被合成了乘加指令（FMA）：old_wt * weighted 不单独舍入
                        weighted = (newWt * cur).addingProduct(oldWt, weighted)
                        weighted /= (oldWt + newWt)
                    }
                    oldWt = 1
                }
            } else if isObservation {
                weighted = cur
            }
            out[i] = nobs >= 1 ? weighted : .nan
        }
        return out
    }

    /// ewm(com=c, min_periods=m).std()：pandas 默认的 adjust=True、ignore_na=False、带偏差修正（bias=False）的
    /// 指数加权标准差（pandas 的 ewmcov 逐行照抄，x、y 是同一列）。缺失值不算观测，但权重照样衰减；
    /// 方差是负数（浮点误差）时取 0。和 pandas 3.1 比，相对误差在 1e-15 以内（编译器合成乘加指令的差别），不是逐位一致。
    public static func ewmStd(_ values: [Double], com: Double, minPeriods: Int) -> [Double] {
        let n = values.count
        guard n > 0 else { return [] }
        let alpha = 1.0 / (1.0 + com)
        let oldWtFactor = 1.0 - alpha
        let newWt = 1.0
        var out = [Double](repeating: .nan, count: n)
        var mean = values[0]
        var nobs = mean.isNaN ? 0 : 1
        var cov = 0.0, sumWt = 1.0, sumWt2 = 1.0, oldWt = 1.0
        for i in 1..<n {
            let cur = values[i]
            let isObservation = !cur.isNaN
            if isObservation { nobs += 1 }
            if !mean.isNaN {
                sumWt *= oldWtFactor
                sumWt2 *= oldWtFactor * oldWtFactor
                oldWt *= oldWtFactor
                if isObservation {
                    let oldMean = mean
                    if mean != cur { mean = (oldWt * oldMean + newWt * cur) / (oldWt + newWt) }
                    cov = (oldWt * (cov + (oldMean - mean) * (oldMean - mean)) + newWt * ((cur - mean) * (cur - mean)))
                        / (oldWt + newWt)
                    sumWt += newWt
                    sumWt2 += newWt * newWt
                    oldWt += newWt
                }
            } else if isObservation {
                mean = cur
            }
            if nobs >= minPeriods {
                let numerator = sumWt * sumWt
                let denominator = numerator - sumWt2
                if denominator > 0 {
                    let variance = numerator / denominator * cov
                    out[i] = variance < 0 ? 0 : variance.squareRoot()
                }
            }
        }
        return out
    }

    // MARK: 其他

    /// Series.std(ddof=1)：两遍法（先求平均，再求离差平方和），缺失值不算。
    public static func std(_ values: [Double], ddof: Int = 1) -> Double {
        let mask = values.map { $0.isNaN }
        let count = Double(mask.filter { !$0 }.count)
        let d = count - Double(ddof)
        guard d > 0 else { return .nan }
        let filled = zip(values, mask).map { $1 ? 0 : $0 }
        let avg = NP.sum(filled) / count
        let sqr = zip(filled, mask).map { $1 ? 0 : (avg - $0) * (avg - $0) }
        return (NP.sum(sqr) / d).squareRoot()
    }

    /// pct_change()：x[i] / x[i-1] - 1，第一个是 NaN。
    public static func pctChange(_ values: [Double]) -> [Double] {
        values.indices.map { $0 == 0 ? .nan : values[$0] / values[$0 - 1] - 1 }
    }

    /// diff()：x[i] - x[i-1]，第一个是 NaN。
    public static func diff(_ values: [Double]) -> [Double] {
        values.indices.map { $0 == 0 ? .nan : values[$0] - values[$0 - 1] }
    }

    /// shift(k)：往后挪 k 个，前面补 NaN。
    public static func shift(_ values: [Double], _ k: Int = 1) -> [Double] {
        values.indices.map { $0 - k >= 0 && $0 - k < values.count ? values[$0 - k] : .nan }
    }
}

/// Python 内置函数的同款。
public enum Py {
    /// round(x, digits)：对小数的精确值四舍六入、正好一半时取偶数（和 Python 一样，2.675 → 2.67）。
    public static func round(_ x: Double, _ digits: Int) -> Double {
        guard x.isFinite else { return x }
        if digits >= 0 {
            return Double(String(format: "%.\(digits)f", x)) ?? x
        }
        let k = pow(10.0, Double(-digits))
        return (x / k).rounded(.toNearestOrEven) * k
    }

    /// round(x, digits)，x 是 NaN 时给 nil（Python 那边先判断了缺失值）。
    public static func roundOrNil(_ x: Double, _ digits: Int) -> Double? {
        x.isNaN ? nil : round(x, digits)
    }

    /// f"{x:.Nf}" / f"{x:+.Nf}"
    public static func fixed(_ x: Double, _ digits: Int, sign: Bool = false) -> String {
        String(format: sign ? "%+.\(digits)f" : "%.\(digits)f", x)
    }

    /// f"{x:g}"：6 位有效数字，去掉末尾的 0。
    public static func general(_ x: Double) -> String {
        String(format: "%g", x)
    }
}
