import Foundation

/// 日线撮合引擎（单标的、只做多）。对应 Python 版 backtest/engine.py，逐行照抄，结果逐位一致。
///
/// 规则：目标仓位在 T 日收盘后确定，默认 T+1 日开盘价成交（next_open），也可以当日收盘价成交（close）；
/// 买入数量按「手」取整；佣金（含最低收费）、印花税、过户费 / 规费、滑点全部计入；A 股涨停买不进、跌停卖不出
/// （顺延）、T+1；止损 / 止盈 / 移动止损按盘中最高最低价触发，跳空时按开盘价成交，触发后等信号归零再重新入场；
/// A 股 T+1：只要有当天能卖的持仓就检查，触发时当天买入的那部分卖不了，下一个交易日开盘卖出（成交原因用触发的
/// 那一个，开盘跌停就顺延），卖完之前不再买入；
/// 价格用涨跌幅复权价，下单数量和按股计费按当时的真实股价折算。详见 README「回测是怎么算的」。
public struct EngineConfig {
    public var rules: TradingRules
    public var initialCapital = 100_000.0
    /// next_open | close
    public var execution = "next_open"
    /// 单边滑点比例
    public var slippage = 0.0005
    /// 0.08 表示 -8% 止损
    public var stopLoss: Double?
    public var takeProfit: Double?
    /// 从持仓期间最高价回撤多少止损
    public var trailingStop: Double?

    public init(rules: TradingRules) { self.rules = rules }
}

public struct EngineResult {
    public var dates: [String]
    public var equity: [Double]
    /// 每日收盘时的仓位占比
    public var position: [Double]
    /// 买入持有（不计费用）
    public var benchmark: [Double]
    /// 复权收盘价
    public var close: [Double]
    public var fills: [JSONObject] = []
    public var trades: [JSONObject] = []
    public var fees = 0.0
    /// 因涨停没买进的次数
    public var blockedBuys = 0
    /// 因跌停没卖出的次数
    public var blockedSells = 0
    /// 资金不够买一手的次数
    public var unaffordable = 0
}

public enum Engine {
    static func fee(_ rules: TradingRules, _ side: String, _ rawPrice: Double, _ rawShares: Double) -> Double {
        let value = rawPrice * rawShares
        var commission = value * rules.commissionRate + rawShares * rules.commissionPerShare
        commission = value > 0 ? max(commission, rules.minCommission) : 0.0
        let duty = value * (side == "buy" ? rules.stampDutyBuy : rules.stampDutySell)
        return commission + duty + value * rules.otherFeeRate
    }

    /// 在 h 的 [i0, i1] 区间内模拟。target[j] 是第 j 根收盘后想要的仓位。
    public static func run(_ h: History, target: [Double], config cfg: EngineConfig, i0: Int, i1: Int) throws -> EngineResult {
        guard cfg.execution == "next_open" || cfg.execution == "close" else {
            throw APIError(400, "execution 只能是 next_open 或 close")
        }
        let rules = cfg.rules
        let o = h.open, hi = h.high, lo = h.low, c = h.close, f = h.factor
        let upO = h.upOpen, dnO = h.dnOpen, upC = h.upClose, dnC = h.dnClose
        let dates = h.dates
        let lot = Double(max(1, rules.lotSize))
        let slip = max(0.0, cfg.slippage)
        let limit = rules.hasPriceLimit

        let n = i1 - i0 + 1
        var res = EngineResult(dates: Array(dates[i0...i1]), equity: [Double](repeating: 0, count: n),
                               position: [Double](repeating: 0, count: n), benchmark: [Double](repeating: 0, count: n),
                               close: Array(c[i0...i1]))

        var cash = cfg.initialCapital
        var units = 0.0            // 持仓（复权后的股数单位）
        var entryPx = 0.0          // 持仓均价（复权价，含滑点）
        var peak = 0.0             // 持仓以来的最高价（到前一日为止）
        var current = 0.0          // 已经执行到位的目标仓位
        var stopped = false        // 止损 / 止盈离场后，等待信号归零
        var pendingExit = ""       // 止损 / 止盈当天买入的部分（T+1 卖不了）等下一个交易日开盘卖出；值是触发的原因
        var trade: (entryDate: String, entryIndex: Int, cost: Double, proceeds: Double, entryPrice: Double, buyUnits: Double)?
        var boughtToday = 0.0

        func desired(_ j: Int) -> Double {
            let t = j >= 0 ? target[j] : 0.0
            if stopped {
                if t <= 1e-9 { stopped = false }
                return 0.0
            }
            return t
        }

        func buy(_ i: Int, _ px: Double, _ want: Double) {
            let valueNow = units * px
            let addValue = want * (cash + valueNow) - valueNow
            if addValue <= 0 {
                current = want
                return
            }
            let execPx = px * (1 + slip)
            let rawPx = execPx / f[i]
            var shares = ((min(addValue, cash) / rawPx / lot + 1e-9).rounded(.down)) * lot
            while shares > 0 && shares * rawPx + fee(rules, "buy", rawPx, shares) > cash + 1e-9 {
                shares -= lot
            }
            if shares <= 0 {
                res.unaffordable += 1
                return
            }
            let thisFee = fee(rules, "buy", rawPx, shares)
            let addUnits = shares / f[i]
            let cost = shares * rawPx
            cash -= cost + thisFee
            res.fees += thisFee
            if units <= 1e-12 {
                trade = (dates[i], i, 0.0, 0.0, 0.0, 0.0)
                peak = execPx
                entryPx = execPx
            } else {
                entryPx = (entryPx * units + execPx * addUnits) / (units + addUnits)
            }
            units += addUnits
            boughtToday += addUnits
            trade!.cost += cost + thisFee
            trade!.buyUnits += addUnits
            trade!.entryPrice = entryPx
            current = want
            res.fills.append(["date": .string(dates[i]), "side": "buy", "price": .double(Py.round(execPx, 4)),
                              "raw_price": .double(Py.round(rawPx, 4)), "shares": .int(Int(shares)),
                              "amount": .double(Py.round(cost, 2)), "fee": .double(Py.round(thisFee, 2)), "reason": "信号"])
        }

        func sell(_ i: Int, _ px: Double, _ want: Double, _ reason: String) -> Bool {
            let sellable = units - (rules.tPlus1 ? boughtToday : 0.0)
            if sellable <= 1e-12 { return false }
            var sellUnits: Double
            if want <= 1e-9 {
                sellUnits = sellable
            } else {
                let reduceValue = units * px - want * (cash + units * px)
                let rawN = ((reduceValue / (px / f[i]) / lot + 1e-9).rounded(.down)) * lot
                sellUnits = min(sellable, rawN / f[i])
                if sellUnits <= 1e-12 {
                    current = want
                    return false
                }
            }
            let execPx = px * (1 - slip)
            let rawPx = execPx / f[i]
            let rawShares = sellUnits * f[i]
            let proceeds = sellUnits * execPx
            let thisFee = fee(rules, "sell", rawPx, rawShares)
            cash += proceeds - thisFee
            res.fees += thisFee
            units -= sellUnits
            trade!.proceeds += proceeds - thisFee
            res.fills.append(["date": .string(dates[i]), "side": "sell", "price": .double(Py.round(execPx, 4)),
                              "raw_price": .double(Py.round(rawPx, 4)), "shares": .double(Py.round(rawShares, 2)),
                              "amount": .double(Py.round(proceeds, 2)), "fee": .double(Py.round(thisFee, 2)),
                              "reason": .string(reason)])
            if units <= 1e-9 {
                units = 0.0
                let t = trade!
                let pnl = t.proceeds - t.cost
                res.trades.append([
                    "entry_date": .string(t.entryDate), "exit_date": .string(dates[i]),
                    "entry_price": .double(Py.round(t.entryPrice, 4)), "exit_price": .double(Py.round(execPx, 4)),
                    "bars": .int(i - t.entryIndex), "pnl": .double(Py.round(pnl, 2)),
                    "return_pct": .double(t.cost != 0 ? Py.round(pnl / t.cost * 100, 2) : 0.0),
                    "exit_reason": .string(reason), "open": false,
                ])
                trade = nil
                entryPx = 0.0
            }
            if sellable >= units + sellUnits - 1e-12 {      // 全部可卖部分已处理
                current = want
            }
            return true
        }

        func rebalance(_ i: Int, _ want: Double, _ px: Double, _ atOpen: Bool) {
            if abs(want - current) < 1e-9 { return }
            if want > current {
                if !pendingExit.isEmpty { return }       // 止损后还有没卖完的，卖完之前不买
                if limit && (atOpen ? upO[i] : upC[i]) {
                    res.blockedBuys += 1
                    return
                }
                buy(i, px, want)
            } else {
                if units <= 1e-12 {
                    current = want
                    return
                }
                if limit && (atOpen ? dnO[i] : dnC[i]) {
                    res.blockedSells += 1
                    return
                }
                _ = sell(i, px, want, "信号")
            }
        }

        let hasStops = (cfg.stopLoss ?? 0) != 0 || (cfg.takeProfit ?? 0) != 0 || (cfg.trailingStop ?? 0) != 0
        let benchBase = o[i0]
        for (k, i) in (i0...i1).enumerated() {
            boughtToday = 0.0
            if !pendingExit.isEmpty && units > 0 {      // 前一天止损时卖不了的部分，今天开盘卖
                if limit && dnO[i] {
                    res.blockedSells += 1
                } else {
                    _ = sell(i, o[i], 0.0, pendingExit)
                }
            }
            if units <= 1e-12 { pendingExit = "" }
            if cfg.execution == "next_open" { rebalance(i, desired(i - 1), o[i], true) }

            let sellable = units - (rules.tPlus1 ? boughtToday : 0.0)
            if hasStops && pendingExit.isEmpty && sellable > 1e-12 {
                var stopPx: Double?
                var stopReason = ""
                if let sl = cfg.stopLoss, sl != 0 {
                    stopPx = entryPx * (1 - sl)
                    stopReason = "止损"
                }
                if let ts = cfg.trailingStop, ts != 0 {
                    let trail = peak * (1 - ts)
                    if stopPx == nil || trail > stopPx! {
                        stopPx = trail
                        stopReason = "移动止损"
                    }
                }
                var fillPx: Double?
                var reason = ""
                if let sp = stopPx, lo[i] <= sp {
                    fillPx = min(o[i], sp)
                    reason = stopReason
                } else if let tp = cfg.takeProfit, tp != 0, hi[i] >= entryPx * (1 + tp) {
                    fillPx = max(o[i], entryPx * (1 + tp))
                    reason = "止盈"
                }
                if let fp = fillPx {
                    let locked = limit && dnC[i] && hi[i] <= lo[i] + 1e-12     // 一字跌停，全天卖不出
                    if locked {
                        res.blockedSells += 1
                    } else if sell(i, fp, 0.0, reason) {
                        stopped = true
                        current = 0.0
                        if units > 1e-12 { pendingExit = reason }   // 当天买入的部分（T+1）留到下一个交易日开盘卖
                    }
                }
            }
            if units > 0 { peak = max(peak, hi[i]) }

            if cfg.execution == "close" { rebalance(i, desired(i), c[i], false) }

            let value = units * c[i]
            let total = cash + value
            res.equity[k] = total
            res.position[k] = total > 0 ? value / total : 0.0
            res.benchmark[k] = cfg.initialCapital * c[i] / benchBase
        }

        if let t = trade, units > 0 {     // 期末仍持仓：按最后收盘价估值，记为未平仓
            let value = units * c[i1]
            let pnl = t.proceeds + value - t.cost
            res.trades.append([
                "entry_date": .string(t.entryDate), "exit_date": .string(dates[i1]),
                "entry_price": .double(Py.round(t.entryPrice, 4)), "exit_price": .double(Py.round(c[i1], 4)),
                "bars": .int(i1 - t.entryIndex), "pnl": .double(Py.round(pnl, 2)),
                "return_pct": .double(t.cost != 0 ? Py.round(pnl / t.cost * 100, 2) : 0.0),
                "exit_reason": "持仓中", "open": true,
            ])
        }
        res.fees = Py.round(res.fees, 2)
        return res
    }
}
