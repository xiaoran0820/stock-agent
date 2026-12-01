import Foundation

/// 技术指标。口径尽量和国内行情软件（通达信 / 同花顺）一致。对应 Python 版 stockagent/indicators.py；
/// 底层的滚动均值、指数平均和 pandas 逐位一致（见 Numerics.swift），所以指标值也一致。
public enum Indicators {
    public static func sma(_ x: [Double], _ n: Int) -> [Double] { PD.rollingMean(x, n, minPeriods: n) }

    /// 通达信 EMA：Y = (2·X + (N-1)·Y') / (N+1)，首值取第一根
    public static func ema(_ x: [Double], _ n: Int) -> [Double] { PD.ewmSpan(x, span: Double(n)) }

    /// 通达信 SMA(X, N, M)：Y = (M·X + (N-M)·Y') / N
    public static func smoothed(_ x: [Double], _ n: Int, _ m: Int = 1) -> [Double] {
        PD.ewmAlpha(x, alpha: Double(m) / Double(n))
    }

    public static func std(_ x: [Double], _ n: Int) -> [Double] { PD.rollingStd(x, n, minPeriods: n) }

    public static func rsi(_ close: [Double], _ n: Int = 14) -> [Double] {
        let diff = PD.diff(close)
        let up = smoothed(diff.map { $0.isNaN ? .nan : ($0 < 0 ? 0 : $0) }, n)
        let total = smoothed(diff.map { abs($0) }, n)
        var out = zip(up, total).map { u, t -> Double in t == 0 ? .nan : 100 * u / t }
        for i in 0..<min(n, out.count) { out[i] = .nan }
        return out
    }

    /// 返回 (DIF, DEA, MACD 柱)。柱 = 2 × (DIF - DEA)。
    public static func macd(_ close: [Double], fast: Int = 12, slow: Int = 26, signal: Int = 9)
        -> (dif: [Double], dea: [Double], hist: [Double]) {
        let dif = zip(ema(close, fast), ema(close, slow)).map { $0 - $1 }
        let dea = ema(dif, signal)
        return (dif, dea, zip(dif, dea).map { 2 * ($0 - $1) })
    }

    public static func kdj(_ high: [Double], _ low: [Double], _ close: [Double], n: Int = 9, m1: Int = 3, m2: Int = 3)
        -> (k: [Double], d: [Double], j: [Double]) {
        let llv = PD.rollingMin(low, n, minPeriods: 1)
        let hhv = PD.rollingMax(high, n, minPeriods: 1)
        let rsv = close.indices.map { i -> Double in
            let span = hhv[i] - llv[i]
            let v = span == 0 ? .nan : (close[i] - llv[i]) / span * 100
            return v.isNaN ? 50.0 : v
        }
        let k = smoothed(rsv, m1)
        let d = smoothed(k, m2)
        return (k, d, zip(k, d).map { 3 * $0 - 2 * $1 })
    }

    /// 返回 (上轨, 中轨, 下轨)。
    public static func boll(_ close: [Double], _ n: Int = 20, _ k: Double = 2.0) -> (upper: [Double], mid: [Double], lower: [Double]) {
        let mid = sma(close, n)
        let sd = std(close, n)
        return (zip(mid, sd).map { $0 + k * $1 }, mid, zip(mid, sd).map { $0 - k * $1 })
    }

    public static func atr(_ high: [Double], _ low: [Double], _ close: [Double], _ n: Int = 14) -> [Double] {
        let prev = PD.shift(close, 1)
        let tr = high.indices.map { i -> Double in
            let values = [high[i] - low[i], abs(high[i] - prev[i]), abs(low[i] - prev[i])].filter { !$0.isNaN }
            return values.isEmpty ? .nan : values.max()!
        }
        return PD.rollingMean(tr, n, minPeriods: n)
    }

    public static func highest(_ x: [Double], _ n: Int) -> [Double] { PD.rollingMax(x, n, minPeriods: n) }
    public static func lowest(_ x: [Double], _ n: Int) -> [Double] { PD.rollingMin(x, n, minPeriods: n) }

    /// a 上穿 b：今天 a > b，昨天 a <= b
    public static func crossAbove(_ a: [Double], _ b: [Double]) -> [Bool] {
        a.indices.map { i in i > 0 && a[i] > b[i] && a[i - 1] <= b[i - 1] }
    }

    public static func crossBelow(_ a: [Double], _ b: [Double]) -> [Bool] {
        a.indices.map { i in i > 0 && a[i] < b[i] && a[i - 1] >= b[i - 1] }
    }

    /// 最新一根 K 线上的常用指标值 + 客观状态描述（不含买卖建议）。字段和 Python 版的 snapshot 一样。
    public static func snapshot(high h: [Double], low l: [Double], close c: [Double], volume v: [Double]) -> JSONObject {
        let n = c.count
        func last(_ s: [Double], _ digits: Int = 3) -> JSON {
            guard let value = s.last, !value.isNaN else { return .null }
            return .double(Py.round(value, digits))
        }
        var out: JSONObject = ["bars": .int(n), "close": last(c)]
        var mas = JSONObject()
        for p in [5, 10, 20, 60, 120, 250] where n >= p { mas["ma\(p)"] = last(sma(c, p)) }
        out["ma"] = .object(mas)
        let (dif, dea, hist) = macd(c)
        out["macd"] = ["dif": last(dif), "dea": last(dea), "hist": last(hist)]
        var rsis = JSONObject()
        for p in [6, 12, 24] where n > p { rsis["rsi\(p)"] = last(rsi(c, p), 2) }
        out["rsi"] = .object(rsis)
        let (k, d, j) = kdj(h, l, c)
        out["kdj"] = ["k": last(k, 2), "d": last(d, 2), "j": last(j, 2)]
        if n >= 20 {
            let (up, mid, lowBand) = boll(c)
            out["boll"] = ["upper": last(up), "mid": last(mid), "lower": last(lowBand)]
            out["atr14"] = last(atr(h, l, c, 14))
            let volMA5 = PD.shift(PD.rollingMean(v, 5), 1).last ?? .nan
            out["volume_vs_5d_avg"] = volMA5 != 0 ? .double(Py.round(v[n - 1] / volMA5, 2)) : .null
        }

        var states: [String] = []
        let price = c[n - 1]
        for p in [20, 60, 250] {
            if let m = mas["ma\(p)"]?.doubleValue, m != 0 {
                states.append("收盘价在\(p)日均线\(price >= m ? "上方" : "下方")（偏离\(Py.fixed((price / m - 1) * 100, 1, sign: true))%）")
            }
        }
        let keys = ["ma5", "ma10", "ma20", "ma60"]
        if keys.allSatisfy({ mas.has($0) }) {
            let seq = keys.map { mas[$0]?.doubleValue ?? .nan }
            if seq == seq.sorted(by: >) {
                states.append("5/10/20/60日均线多头排列")
            } else if seq == seq.sorted() {
                states.append("5/10/20/60日均线空头排列")
            }
        }
        if n >= 35 {
            if crossAbove(dif, dea).last == true {
                states.append("MACD 当日金叉")
            } else if crossBelow(dif, dea).last == true {
                states.append("MACD 当日死叉")
            } else {
                states.append("MACD：DIF \(dif[n - 1] > dea[n - 1] ? "高于" : "低于") DEA，DIF 在零轴\(dif[n - 1] > 0 ? "上方" : "下方")")
            }
        }
        let r14 = n > 14 ? rsi(c, 14)[n - 1] : .nan
        if !r14.isNaN {
            let zone = r14 > 70 ? "超买区(>70)" : r14 < 30 ? "超卖区(<30)" : "中性区间"
            states.append("RSI14=\(Py.fixed(r14, 1))，处于\(zone)")
        }
        if let b = out["boll"], let upper = b["upper"]?.doubleValue {
            if price > upper {
                states.append("收盘价在布林上轨之上")
            } else if let lower = b["lower"]?.doubleValue, price < lower {
                states.append("收盘价在布林下轨之下")
            }
        }
        var returns = JSONObject()
        for days in [5, 20, 60, 120, 250] where n > days {
            returns["\(days)d"] = .double(Py.round((c[n - 1] / c[n - 1 - days] - 1) * 100, 2))
        }
        if !returns.isEmpty { out["returns_pct"] = .object(returns) }
        if n >= 250 {
            let hi = Py.max(Array(h.suffix(250))), lo = Py.min(Array(l.suffix(250)))
            out["range_250d"] = ["high": .double(Py.round(hi, 3)), "low": .double(Py.round(lo, 3)),
                                 "position_pct": hi > lo ? .double(Py.round((price - lo) / (hi - lo) * 100, 1)) : .null]
        }
        if n > 21 {
            let rets = Array(PD.pctChange(c).suffix(20))
            out["volatility_20d_annualized_pct"] = .double(Py.round(PD.std(rets) * (250.0).squareRoot() * 100, 1))
        }
        out["states"] = .array(states.map(JSON.string))
        return out
    }
}
