import Foundation

/// numpy 的随机数发生器 np.random.default_rng(seed)：SeedSequence 把种子摊成 256 位，喂给 PCG64
/// （128 位线性同余，XSL-RR 输出）。同一个种子出来的数和 Python 版逐位一样，强化学习的猴子才练得一模一样。
///
/// 照 numpy 2.x 的实现写：bit_generator.pyx 的 SeedSequence（池子 4 个 32 位字）、_pcg64.pyx 和 pcg64.h
/// （先走一步再输出；32 位的数从一个 64 位数里拆两半，剩下的高半截留到下一次要 32 位数时用）、
/// distributions.c 的 random_standard_uniform（取高 53 位）和有界整数（Lemire 的乘法拒绝采样）。
/// numpy 是 BSD 3-Clause 许可；PCG 算法出自 Melissa O'Neill，Apache 2.0 / MIT 双许可。
public struct NumpyRandom {
    private var hi: UInt64, lo: UInt64              // 128 位状态
    private let incHi: UInt64, incLo: UInt64        // 128 位增量（奇数）
    private var hasUInt32 = false
    private var uinteger: UInt32 = 0

    private static let multHi: UInt64 = 0x2360_ED05_1FC6_5DA4
    private static let multLo: UInt64 = 0x4385_DF64_9FCC_F645

    /// np.random.default_rng(seed)，seed 是非负整数。
    public init(seed: UInt64) {
        // SeedSequence 先把整数拆成 32 位的字（低位在前；0 也算一个字）
        let entropy: [UInt32] = seed >> 32 == 0 ? [UInt32(seed)] : [UInt32(truncatingIfNeeded: seed), UInt32(seed >> 32)]
        let words = NumpyRandom.generateState(NumpyRandom.mixEntropy(entropy), count: 8)
        // 8 个 32 位字按小端拼成 4 个 64 位数：前两个是初始状态（高、低），后两个是序列号
        func u64(_ i: Int) -> UInt64 { UInt64(words[2 * i]) | UInt64(words[2 * i + 1]) << 32 }
        let (stateHi, stateLo, seqHi, seqLo) = (u64(0), u64(1), u64(2), u64(3))
        // pcg64_srandom_r：inc = (seq << 1) | 1；state = 0，走一步，加上初始状态，再走一步
        incHi = seqHi << 1 | seqLo >> 63
        incLo = seqLo << 1 | 1
        hi = 0
        lo = 0
        step()
        let (sum, carry) = lo.addingReportingOverflow(stateLo)
        lo = sum
        hi = hi &+ stateHi &+ (carry ? 1 : 0)
        step()
    }

    // MARK: - SeedSequence

    static func mixEntropy(_ entropy: [UInt32]) -> [UInt32] {
        var hashConst: UInt32 = 0x43B0_D7E5
        func hashmix(_ value: UInt32) -> UInt32 {
            var v = value ^ hashConst
            hashConst = hashConst &* 0x931E_8875
            v = v &* hashConst
            return v ^ (v >> 16)
        }
        func mix(_ x: UInt32, _ y: UInt32) -> UInt32 {
            let r = 0xCA01_F9DD &* x &- 0x4973_F715 &* y
            return r ^ (r >> 16)
        }
        let poolSize = 4
        var pool = [UInt32](repeating: 0, count: poolSize)
        for i in 0..<poolSize {
            pool[i] = hashmix(i < entropy.count ? entropy[i] : 0)
        }
        for src in 0..<poolSize {
            for dst in 0..<poolSize where src != dst {
                pool[dst] = mix(pool[dst], hashmix(pool[src]))
            }
        }
        for src in stride(from: poolSize, to: entropy.count, by: 1) {
            for dst in 0..<poolSize {
                pool[dst] = mix(pool[dst], hashmix(entropy[src]))
            }
        }
        return pool
    }

    static func generateState(_ pool: [UInt32], count: Int) -> [UInt32] {
        var hashConst: UInt32 = 0x8B51_F9DD
        var out = [UInt32](repeating: 0, count: count)
        for i in 0..<count {
            var v = pool[i % pool.count] ^ hashConst
            hashConst = hashConst &* 0x58F3_8DED
            v = v &* hashConst
            out[i] = v ^ (v >> 16)
        }
        return out
    }

    // MARK: - PCG64

    /// state = state * 乘数 + inc（模 2^128）
    @inline(__always)
    private mutating func step() {
        let (h, l) = lo.multipliedFullWidth(by: NumpyRandom.multLo)
        let high = h &+ hi &* NumpyRandom.multLo &+ lo &* NumpyRandom.multHi
        let (sum, carry) = l.addingReportingOverflow(incLo)
        lo = sum
        hi = high &+ incHi &+ (carry ? 1 : 0)
    }

    /// 下一个 64 位数：先走一步，再把新状态的高低两半异或，按最高 6 位循环右移。
    @inline(__always)
    public mutating func nextUInt64() -> UInt64 {
        step()
        let rot = hi &>> 58
        let x = hi ^ lo
        return x &>> rot | x &<< ((64 &- rot) & 63)
    }

    /// 下一个 32 位数：取一个 64 位数的低半截，高半截留着下次用。
    @inline(__always)
    public mutating func nextUInt32() -> UInt32 {
        if hasUInt32 {
            hasUInt32 = false
            return uinteger
        }
        let next = nextUInt64()
        hasUInt32 = true
        uinteger = UInt32(next >> 32)
        return UInt32(truncatingIfNeeded: next)
    }

    /// Generator.random()：[0, 1) 里的小数（64 位数的高 53 位）。
    @inline(__always)
    public mutating func random() -> Double {
        Double(nextUInt64() >> 11) * (1.0 / 9_007_199_254_740_992.0)
    }

    /// Generator.random(count)
    public mutating func random(count: Int) -> [Double] {
        var out = [Double](repeating: 0, count: Swift.max(count, 0))
        for i in out.indices { out[i] = random() }
        return out
    }

    /// Generator.integers(low, high, count)：[low, high) 里的整数，high - low 不超过 2^32
    /// （numpy 这时用 32 位数和 Lemire 的拒绝采样）。
    public mutating func integers(_ low: Int, _ high: Int, count: Int) -> [Int] {
        precondition(high > low && UInt64(high - low) <= 1 << 32, "只支持跨度不超过 2^32 的区间")
        var out = [Int](repeating: low, count: Swift.max(count, 0))
        let range = UInt64(high - low - 1)          // numpy 内部用闭区间
        if range == 0 { return out }                // 只有一个值：不消耗随机数
        if range == 0xFFFF_FFFF {
            for i in out.indices { out[i] = low + Int(nextUInt32()) }
            return out
        }
        let span = UInt32(range + 1)
        let threshold = (UInt32.max - UInt32(range)) % span
        for i in out.indices {
            var m = UInt64(nextUInt32()) * UInt64(span)
            var leftover = UInt32(truncatingIfNeeded: m)
            if leftover < span {
                while leftover < threshold {
                    m = UInt64(nextUInt32()) * UInt64(span)
                    leftover = UInt32(truncatingIfNeeded: m)
                }
            }
            out[i] = low + Int(m >> 32)
        }
        return out
    }
}
