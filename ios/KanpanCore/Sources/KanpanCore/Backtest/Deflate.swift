import Foundation

/// 折算夏普（Bailey 和 López de Prado 的 Deflated Sharpe）。对应 Python 版 server/quant/deflate.py（那份又和研究页
/// research/robust.py 的同一个算法逐字一样）：求和、标准差照 numpy 的算法（NP.sum 的成对求和），正态分布的 cdf 照 Python 3.13
/// 的 statistics.NormalDist（0.5 × (1 + erf(x / √2))），inv_cdf 是同一个 Wichura AS241，常数逐位抄的。
enum Deflate {
    static let euler = 0.5772156649015329

    struct Moments {
        let observations: Int
        let perPeriod: Double?
        let skew: Double?
        let kurtosis: Double?
    }

    /// 每期夏普（均值 / 样本标准差）、偏度、峰度（不减 3）：三阶、四阶中心矩（除以 n）除以样本标准差的三次、四次方。
    static func moments(_ values: [Double]) -> Moments {
        let r = values.filter { $0.isFinite }
        guard r.count >= 3 else { return Moments(observations: r.count, perPeriod: nil, skew: nil, kurtosis: nil) }
        let mean = NP.mean(r)
        let sd = PD.std(r, ddof: 1)              // 两遍法，和 numpy 的 ndarray.std(ddof=1) 一样
        guard sd != 0 else { return Moments(observations: r.count, perPeriod: nil, skew: nil, kurtosis: nil) }
        let c = r.map { $0 - mean }
        return Moments(observations: r.count, perPeriod: mean / sd,
                       skew: NP.mean(c.map { pow($0, 3) }) / pow(sd, 3),
                       kurtosis: NP.mean(c.map { pow($0, 4) }) / pow(sd, 4))
    }

    static func normalCDF(_ x: Double) -> Double { 0.5 * (1.0 + erf(x / 2.0.squareRoot())) }

    /// statistics._normal_dist_inv_cdf(p, 0, 1)
    static func normalInvCDF(_ p: Double) -> Double {
        let q = p - 0.5
        var num: Double, den: Double
        if abs(q) <= 0.425 {
            let r = 0.180625 - q * q
            num = (((((((2.5090809287301226727e+3 * r + 3.3430575583588128105e+4) * r + 6.7265770927008700853e+4) * r
                + 4.5921953931549871457e+4) * r + 1.3731693765509461125e+4) * r + 1.9715909503065514427e+3) * r
                + 1.3314166789178437745e+2) * r + 3.3871328727963666080e+0) * q
            den = (((((((5.2264952788528545610e+3 * r + 2.8729085735721942674e+4) * r + 3.9307895800092710610e+4) * r
                + 2.1213794301586595867e+4) * r + 5.3941960214247511077e+3) * r + 6.8718700749205790830e+2) * r
                + 4.2313330701600911252e+1) * r + 1.0)
            return num / den
        }
        var r = q <= 0.0 ? p : 1.0 - p
        r = (-log(r)).squareRoot()
        if r <= 5.0 {
            r = r - 1.6
            num = (((((((7.7454501427834140764e-4 * r + 2.2723844989269184583e-2) * r + 2.4178072517745061177e-1) * r
                + 1.2704582524523683826e+0) * r + 3.6478483247632045960e+0) * r + 5.7694972214606914055e+0) * r
                + 4.6303378461565452959e+0) * r + 1.4234371107496835773e+0)
            den = (((((((1.0507500716444168432e-9 * r + 5.4759380849953449460e-4) * r + 1.5198666563616457197e-2) * r
                + 1.4810397642748007459e-1) * r + 6.8976733498510000455e-1) * r + 1.6763848301838038494e+0) * r
                + 2.0531916266377588219e+0) * r + 1.0)
        } else {
            r = r - 5.0
            num = (((((((2.0103343992922881326e-7 * r + 2.7115555687434875781e-5) * r + 1.2426609473880784386e-3) * r
                + 2.6532189526576123093e-2) * r + 2.9656057182850489123e-1) * r + 1.7848265399172913358e+0) * r
                + 5.4637849111641143699e+0) * r + 6.6579046435011037772e+0)
            den = (((((((2.0442631033899397856e-15 * r + 1.4215117583164458887e-7) * r + 1.8463183175100546818e-5) * r
                + 7.8686913114561325910e-4) * r + 1.4875361290850614852e-2) * r + 1.3692988092273580531e-1) * r
                + 5.9983220655588793769e-1) * r + 1.0)
        }
        let x = num / den
        return q < 0.0 ? -x : x
    }

    /// 真实的每期夏普大于 benchmark 的概率（2012）。
    static func probabilisticSharpe(_ m: Moments, benchmark: Double = 0) -> Double? {
        guard let sr = m.perPeriod, let skew = m.skew, let kurt = m.kurtosis, m.observations >= 3 else { return nil }
        let variance = 1 - skew * sr + (kurt - 1) / 4 * (sr * sr)       // Python：(kurt - 1) / 4 * per_period ** 2
        guard variance > 0 else { return nil }
        return normalCDF((sr - benchmark) * Double(m.observations - 1).squareRoot() / variance.squareRoot())
    }

    /// 试 tries 次、各次每期夏普的方差是 variance 时，碰巧最好的那次的期望（2014）。
    static func expectedMaxSharpe(_ tries: Int, _ variance: Double) -> Double {
        let n = Double(tries)
        return variance.squareRoot() * ((1 - euler) * normalInvCDF(1 - 1 / n) + euler * normalInvCDF(1 - 1 / (n * M_E)))
    }

    /// (probability, expectedMax)。variance 是各组每期夏普的方差；没有时用一次估计自己的方差 1/n。
    static func deflatedSharpe(_ m: Moments, tries: Int, variance: Double?) -> (probability: Double?, expectedMax: Double?) {
        let tries = max(tries, 1)
        guard m.perPeriod != nil, m.observations >= 3 else { return (nil, nil) }
        if tries == 1 { return (probabilisticSharpe(m), 0.0) }
        let v = (variance ?? 0) != 0 ? variance! : 1 / Double(m.observations)
        let bar = expectedMaxSharpe(tries, v)
        return (probabilisticSharpe(m, benchmark: bar), bar)
    }

    /// 各组（年化）夏普换成每期的，算样本方差；少于两组时没有。
    static func triesVariance(_ sharpes: [Double], ppy: Int) -> Double? {
        let each = sharpes.filter { $0.isFinite }.map { $0 / Double(ppy).squareRoot() }
        guard each.count >= 2 else { return nil }
        let mean = NP.mean(each)
        return NP.sum(each.map { ($0 - mean) * ($0 - mean) }) / Double(each.count - 1)
    }
}
