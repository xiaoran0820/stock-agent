import Foundation

/// 绩效指标。百分比类指标统一以「百分数」表示（12.3 表示 12.3%）。对应 Python 版 backtest/metrics.py。
public enum Metrics {
    static func pct(_ x: Double?, _ digits: Int = 2) -> JSON {
        guard let x, x.isFinite else { return .null }
        return .double(Py.round(x * 100, digits))
    }

    static func num(_ x: Double?, _ digits: Int = 2) -> JSON {
        guard let x, x.isFinite else { return .null }
        return .double(Py.round(x, digits))
    }

    /// numpy 的 std（两遍法：均值用成对求和，再对离差平方成对求和）
    static func npStd(_ a: [Double], ddof: Int) -> Double {
        let mean = NP.sum(a) / Double(a.count)
        let sq = a.map { ($0 - mean) * ($0 - mean) }
        return (NP.sum(sq) / Double(max(a.count - ddof, 0))).squareRoot()
    }

    /// 逐日回撤（小数，<=0）。以初始资金为第一个高点。
    public static func drawdownSeries(_ equity: [Double], _ initial: Double) -> [Double] {
        var peak = initial
        return equity.map { e in
            peak = Py.max([peak, e])
            return e / peak - 1.0
        }
    }

    /// 一条净值曲线的收益 / 风险指标。
    public static func curveStats(_ dates: [String], _ equity: [Double], _ initial: Double, _ periodsPerYear: Int,
                                  riskFree: Double = 0.02) -> JSONObject {
        let n = equity.count
        let full = [initial] + equity
        let rets = (1..<full.count).map { full[$0] / full[$0 - 1] - 1.0 }
        let total = equity[n - 1] / initial - 1.0
        let days = max(Day(iso: dates[n - 1])! - Day(iso: dates[0])!, 1)
        let years = Double(days) / 365.25
        let cagr: Double? = n >= 20 && equity[n - 1] > 0 ? pow(equity[n - 1] / initial, 1 / years) - 1 : nil
        let sd = n > 2 ? npStd(rets, ddof: 1) : 0.0
        let ppy = Double(periodsPerYear)
        let vol = sd * ppy.squareRoot()
        let rfDaily = riskFree / ppy
        let meanRet = NP.mean(rets)
        let sharpe: Double? = sd > 1e-12 && n >= 20 ? (meanRet - rfDaily) / sd * ppy.squareRoot() : nil
        let downside = rets.map { min($0 - rfDaily, 0.0) }
        let ddDev = n > 2 ? NP.mean(downside.map { $0 * $0 }).squareRoot() : 0.0
        let sortino: Double? = ddDev > 1e-12 && n >= 20 ? (meanRet - rfDaily) / ddDev * ppy.squareRoot() : nil

        let dd = drawdownSeries(equity, initial)
        var trough = 0
        for i in dd.indices where dd[i] < dd[trough] { trough = i }
        let mdd = dd[trough]
        var peakIdx = 0                                 // full 里的下标；减 1 后 -1 表示起点（初始资金）
        for i in 0..<(trough + 2) where full[i] > full[peakIdx] { peakIdx = i }
        peakIdx -= 1
        var recover: JSON = .null
        if mdd < 0 {
            let peakVal = full[peakIdx + 1]
            if let after = (trough..<n).first(where: { equity[$0] >= peakVal - 1e-9 }) { recover = .string(dates[after]) }
        }
        let calmar: Double? = cagr != nil && mdd < -1e-9 ? cagr! / abs(mdd) : nil
        return [
            "total_return_pct": pct(total), "annual_return_pct": pct(cagr), "annual_volatility_pct": pct(vol),
            "sharpe": num(sharpe), "sortino": num(sortino), "max_drawdown_pct": pct(mdd),
            "max_drawdown_peak": .string(peakIdx >= 0 ? dates[peakIdx] : dates[0]),
            "max_drawdown_trough": .string(dates[trough]), "max_drawdown_recovered": recover,
            "calmar": num(calmar), "final_equity": num(equity[n - 1]),
        ]
    }

    public static func tradeStats(_ trades: [JSONObject]) -> JSONObject {
        let closed = trades.filter { Py.falsy($0["open"] ?? .null) }
        let wins = closed.filter { ($0["pnl"]?.doubleValue ?? 0) > 0 }
        let losses = closed.filter { ($0["pnl"]?.doubleValue ?? 0) <= 0 }
        let grossWin = wins.reduce(0.0) { $0 + ($1["pnl"]?.doubleValue ?? 0) }
        let grossLoss = -losses.reduce(0.0) { $0 + ($1["pnl"]?.doubleValue ?? 0) }
        let avgWin: Double? = wins.isEmpty ? nil : NP.mean(wins.map { $0["return_pct"]?.doubleValue ?? 0 })
        let avgLoss: Double? = losses.isEmpty ? nil : NP.mean(losses.map { $0["return_pct"]?.doubleValue ?? 0 })
        var streak = 0, worst = 0
        for t in closed {
            streak = (t["pnl"]?.doubleValue ?? 0) <= 0 ? streak + 1 : 0
            worst = max(worst, streak)
        }
        let returns = closed.map { $0["return_pct"]?.doubleValue ?? 0 }
        var payoff: JSON = .null
        if let w = avgWin, let l = avgLoss, w != 0, l != 0 { payoff = num(w / abs(l)) }
        return [
            "trades": .int(trades.count),
            "closed_trades": .int(closed.count),
            "open_position": .bool(trades.contains { !Py.falsy($0["open"] ?? .null) }),
            "win_rate_pct": closed.isEmpty ? .null : .double(Py.round(Double(wins.count) / Double(closed.count) * 100, 1)),
            "avg_win_pct": num(avgWin),
            "avg_loss_pct": num(avgLoss),
            "payoff_ratio": payoff,
            "profit_factor": grossLoss > 1e-9 ? num(grossWin / grossLoss) : .null,
            "avg_bars_held": closed.isEmpty ? .null : num(NP.mean(closed.map { $0["bars"]?.doubleValue ?? 0 }), 1),
            "best_trade_pct": closed.isEmpty ? .null : num(Py.max(returns)),
            "worst_trade_pct": closed.isEmpty ? .null : num(Py.min(returns)),
            "max_consecutive_losses": .int(worst),
        ]
    }

    public static func yearlyReturns(_ dates: [String], _ equity: [Double], _ benchmark: [Double], _ initial: Double) -> [JSON] {
        var out: [JSON] = []
        var prevE = initial, prevB = initial
        var year = String(dates[0].prefix(4))
        for i in dates.indices {
            let last = i == dates.count - 1
            if last || String(dates[i + 1].prefix(4)) != year {
                out.append(["year": .string(year), "strategy_pct": pct(equity[i] / prevE - 1),
                            "benchmark_pct": pct(benchmark[i] / prevB - 1)])
                prevE = equity[i]
                prevB = benchmark[i]
                if !last { year = String(dates[i + 1].prefix(4)) }
            }
        }
        return out
    }

    public static func compute(_ dates: [String], _ equity: [Double], _ benchmark: [Double], _ position: [Double],
                               _ trades: [JSONObject], _ initial: Double, _ periodsPerYear: Int,
                               riskFree: Double = 0.02) -> JSONObject {
        let strat = curveStats(dates, equity, initial, periodsPerYear, riskFree: riskFree)
        let bench = curveStats(dates, benchmark, initial, periodsPerYear, riskFree: riskFree)
        var out = strat.merging(tradeStats(trades))
        let exposure = NP.mean(position.map { $0 > 0.01 ? 1.0 : 0.0 })
        out["exposure_pct"] = .double(Py.round(exposure * 100, 1))
        var b = JSONObject()
        for key in ["total_return_pct", "annual_return_pct", "annual_volatility_pct", "sharpe", "max_drawdown_pct"] {
            b[key] = bench[key]
        }
        out["benchmark"] = .object(b)
        if let s = strat["total_return_pct"]?.doubleValue, let bt = bench["total_return_pct"]?.doubleValue {
            out["excess_return_pct"] = .double(Py.round(s - bt, 2))
        }
        return out
    }
}
